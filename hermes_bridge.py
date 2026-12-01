"""Bridge: send Chii-sama's LLM calls through the local Hermes Agent API server
(127.0.0.1:8642, logged in to the user's Claude account) instead of Gemini.

Hermes's API server runs its OWN tools only and ignores a client's `tools`
array, so Chii-sama's function declarations are described in the system
prompt and the model answers a tool call with one line:
    TOOL_CALL {"name": "...", "args": {...}}
That line is turned back into a real genai FunctionCall, so the existing
Gemini tool loop / _dispatch_tool_call keep working unchanged.

Any failure (Hermes down, not logged in, rate limit) raises HermesError and the
caller falls back to Gemini. Turn the bridge off with HERMES_BRIDGE=0 in the
environment, or by creating /opt/chii-sama/notes/hermes_off.
"""
import json
import os
import re
import time
from types import SimpleNamespace

import aiohttp
import google.generativeai as genai

HERMES_URL = os.environ.get("HERMES_URL", "http://127.0.0.1:8642/v1/chat/completions")
HERMES_ENV = os.path.expanduser("~/.hermes/.env")
OFF_FLAG = os.path.join(os.path.dirname(os.path.abspath(__file__)), "notes", "hermes_off")

# Which brain Chii-sama uses; changed from chat via the switch_ai_model tool.
MODEL_FILE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "notes", "ai_model.json")
MODELS = {
    "sonnet": "claude-sonnet-5-5",
    "opus": "claude-opus-5-5",
    "haiku": "claude-haiku-5-5",
    "gemini": None,  # skip Hermes, use the Gemini keys directly
}
DEFAULT_CHOICE = "sonnet"


def current_choice() -> str:
    try:
        with open(MODEL_FILE, encoding="utf-8") as f:
            c = json.load(f).get("choice")
        if c in MODELS:
            return c
    except (OSError, ValueError, AttributeError):
        pass
    return DEFAULT_CHOICE


def set_choice(choice: str, by: str = "") -> None:
    os.makedirs(os.path.dirname(MODEL_FILE), exist_ok=True)
    tmp = MODEL_FILE + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump({"choice": choice, "by": by, "at": time.strftime("%Y-%m-%d %H:%M:%S")}, f)
    os.replace(tmp, MODEL_FILE)
    global _down_until
    _down_until = 0.0  # a fresh pick gets an immediate try


def describe(choice: str) -> str:
    m = MODELS.get(choice)
    return f"Claude {choice.capitalize()} ({m}) via Hermes" if m else "Gemini (direct)"


# After a failure, skip Hermes for a while so every message doesn't pay a timeout.
_COOLDOWN_S = 120
_down_until = 0.0


class HermesError(Exception):
    pass


def enabled() -> bool:
    if os.environ.get("HERMES_BRIDGE", "1") == "0" or os.path.exists(OFF_FLAG):
        return False
    if MODELS.get(current_choice()) is None:
        return False
    return time.time() >= _down_until


def _mark_down(reason: str):
    global _down_until
    _down_until = time.time() + _COOLDOWN_S
    print(f"[Hermes] unavailable ({reason[:200]}); using Gemini for {_COOLDOWN_S}s")


def _api_key() -> str:
    try:
        with open(HERMES_ENV, encoding="utf-8") as f:
            for line in f:
                if line.startswith("API_SERVER_KEY="):
                    return line.split("=", 1)[1].strip().strip('"').strip("'")
    except OSError:
        pass
    return ""


BASE_SYSTEM = (
    "You are the language model behind a Discord bot character. The user message "
    "contains the character's full persona, rules and the chat context: follow it "
    "exactly, including any reply-format tags it asks for (like [direct], [mention], "
    "[insult]). Do not mention Hermes, tools, or being an AI assistant unless the "
    "persona says so. You have no tools of your own; never try to run commands."
)


async def chat(messages: list[dict], timeout: int = 60, model: str | None = None) -> str:
    """One stateless chat-completions call. Returns the reply text.
    model: a MODELS key ("opus") to override the chat-chosen model for this call."""
    key = _api_key()
    if not key:
        raise HermesError("no API_SERVER_KEY in ~/.hermes/.env")
    model = (MODELS.get(model) if model else None) or MODELS.get(current_choice()) or MODELS[DEFAULT_CHOICE]
    body = {"model": model, "provider": "anthropic", "messages": messages, "stream": False}
    try:
        async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=timeout)) as s:
            async with s.post(HERMES_URL, json=body,
                              headers={"Authorization": f"Bearer {key}"}) as r:
                raw = await r.text()
                if r.status != 200:
                    raise HermesError(f"HTTP {r.status}: {raw[:300]}")
                data = json.loads(raw)
    except HermesError as e:
        _mark_down(str(e))
        raise
    except Exception as e:
        _mark_down(f"{type(e).__name__}: {e}")
        raise HermesError(str(e)) from e
    try:
        choice = data["choices"][0]
        text = choice["message"].get("content") or ""
        if choice.get("finish_reason") == "error" or not text.strip():
            raise KeyError("empty/error reply")
    except (KeyError, IndexError, TypeError) as e:
        _mark_down(f"bad reply: {str(data)[:300]}")
        raise HermesError("bad reply") from e
    return text


# ---------- Gemini tool declarations -> prompt text ----------

def _schema_str(sch, depth=0) -> str:
    t = str(sch.get("type_") or sch.get("type") or "").lower() if isinstance(sch, dict) else ""
    if t == "object":
        props = sch.get("properties") or {}
        req = set(sch.get("required") or [])
        inner = []
        for k, v in props.items():
            d = (v.get("description") or "").strip()
            inner.append(f'{k}{"" if k in req else "?"}: {_schema_str(v, depth + 1)}'
                         + (f"  // {d}" if d else ""))
        if not inner:
            return "{}"
        pad = "  " * (depth + 1)
        return "{\n" + "\n".join(pad + i for i in inner) + "\n" + "  " * depth + "}"
    if t == "array":
        return f"array of {_schema_str(sch.get('items') or {}, depth)}"
    enum = sch.get("enum") if isinstance(sch, dict) else None
    if enum:
        return " | ".join(json.dumps(e) for e in enum)
    return t or "any"


def tools_prompt(tools) -> str:
    lines = []
    for tool in tools or []:
        for fd in getattr(tool, "function_declarations", []) or []:
            try:
                params = type(fd.parameters).to_dict(fd.parameters, use_integers_for_enums=False) if fd.parameters else {}
            except Exception:
                params = {}
            lines.append(f"### {fd.name}\n{fd.description.strip()}\nargs: {_schema_str(params)}")
    if not lines:
        return ""
    return (
        "\n\n# Actions you can take\n"
        "You can trigger these bot actions. Only use one when its description says to. "
        "To use one, your ENTIRE reply must be exactly one line and nothing else:\n"
        'TOOL_CALL {"name": "<action name>", "args": {<arguments as JSON>}}\n'
        "Arguments marked ? are optional. You will then get the action's result and can "
        "reply normally (or call another action). If no action is needed, just reply "
        "normally and never write TOOL_CALL.\n\n" + "\n\n".join(lines)
    )


# ---------- Gemini contents -> OpenAI messages ----------

def _plain(v):
    if isinstance(v, dict) or hasattr(v, "items"):
        return {str(k): _plain(x) for k, x in v.items()}
    if isinstance(v, (list, tuple)) or (hasattr(v, "__iter__") and not isinstance(v, (str, bytes))):
        return [_plain(x) for x in v]
    if isinstance(v, float) and v.is_integer():
        return int(v)
    return v


def _part_text(p) -> str:
    if isinstance(p, str):
        return p
    if isinstance(p, dict):
        if "text" in p:
            return p["text"]
        return ""  # inline image dicts etc. are not forwarded
    fc = getattr(p, "function_call", None)
    if fc is not None and fc.name:
        return "TOOL_CALL " + json.dumps({"name": fc.name, "args": _plain(fc.args)}, ensure_ascii=False)
    fr = getattr(p, "function_response", None)
    if fr is not None and fr.name:
        return (f"[Result of action {fr.name}]: "
                + json.dumps(_plain(fr.response), ensure_ascii=False, default=str))
    return getattr(p, "text", "") or ""


def contents_to_messages(contents, tools=None) -> list[dict]:
    system = BASE_SYSTEM + tools_prompt(tools)
    msgs = [{"role": "system", "content": system}]
    if isinstance(contents, str):
        msgs.append({"role": "user", "content": contents})
        return msgs
    for c in contents:
        if isinstance(c, str):
            msgs.append({"role": "user", "content": c})
            continue
        role = "assistant" if c.get("role") == "model" else "user"
        text = "\n".join(t for t in (_part_text(p) for p in c.get("parts", [])) if t)
        if msgs[-1]["role"] == role and role == "user" and len(msgs) > 1:
            msgs[-1]["content"] += "\n\n" + text
        else:
            msgs.append({"role": role, "content": text})
    return msgs


# ---------- reply -> genai-like response ----------

_CALL_RE = re.compile(r"TOOL_CALL\s*(\{.*\})", re.S)


def _parse_call(text: str):
    m = _CALL_RE.search(text)
    if not m:
        return None
    blob = m.group(1)
    # trim trailing junk after the JSON object (e.g. a closing code fence)
    for end in range(len(blob), 0, -1):
        if blob[end - 1] != "}":
            continue
        try:
            obj = json.loads(blob[:end])
            break
        except json.JSONDecodeError:
            continue
    else:
        return None
    name = obj.get("name")
    args = obj.get("args") or {}
    if not isinstance(name, str) or not isinstance(args, dict):
        return None
    return genai.protos.FunctionCall(name=name, args=args)


def to_response(text: str, tool_names: set[str]):
    """A stand-in for a genai response: .text plus .candidates[0].content.parts."""
    fc = _parse_call(text)
    if fc is not None and fc.name in tool_names:
        parts = [genai.protos.Part(function_call=fc)]
        text_out = ""
    else:
        text_out = re.sub(r"^\s*TOOL_CALL.*$", "", text, flags=re.M).strip() if fc else text.strip()
        parts = [genai.protos.Part(text=text_out)]
    return SimpleNamespace(text=text_out,
                           candidates=[SimpleNamespace(content=SimpleNamespace(parts=parts))])


def tool_names(tools) -> set[str]:
    return {fd.name for t in tools or [] for fd in (getattr(t, "function_declarations", []) or [])}


async def generate_with_tools(contents, tools, timeout: int = 60):
    text = await chat(contents_to_messages(contents, tools), timeout=max(timeout, 60))
    return to_response(text, tool_names(tools))


def _image_data_url(image: dict) -> str:
    """{"mime_type", "data": bytes} -> data: URL, shrunk to fit Claude's limits
    (long side <= 1568 px, under ~3.7 MB)."""
    import base64, io
    data, mime = image["data"], (image.get("mime_type") or "image/png").split(";")[0]
    try:
        from PIL import Image
        im = Image.open(io.BytesIO(data))
        if max(im.size) > 1568 or len(data) > 3_700_000 or mime not in ("image/png", "image/jpeg", "image/gif", "image/webp"):
            im.thumbnail((1568, 1568))
            buf = io.BytesIO()
            if im.mode in ("RGBA", "LA", "P"):
                im.convert("RGBA").save(buf, "PNG", optimize=True)
                mime = "image/png"
            else:
                im.convert("RGB").save(buf, "JPEG", quality=88)
                mime = "image/jpeg"
            if buf.tell() > 3_700_000:
                buf = io.BytesIO()
                im.convert("RGB").save(buf, "JPEG", quality=75)
                mime = "image/jpeg"
            data = buf.getvalue()
    except Exception as e:
        print(f"[Hermes] image resize skipped: {e}")
    return f"data:{mime};base64," + base64.b64encode(data).decode()


async def generate(prompt: str, timeout: int = 60, image: dict | None = None) -> str:
    if image:
        user = [{"type": "text", "text": prompt},
                {"type": "image_url", "image_url": {"url": _image_data_url(image)}}]
    else:
        user = prompt
    text = await chat([{"role": "system", "content": BASE_SYSTEM},
                       {"role": "user", "content": user}], timeout=max(timeout, 90 if image else 60))
    return text.strip()
