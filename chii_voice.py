"""Chii-sama speaks her replies in voice chat (user, 2026-12-13).

When she replies in text to someone who is in the same voice channel as her, she also SAYS the reply out loud:
  reply text -> one short spoken Japanese line (Hermes; first person 私, or このちー様 when dramatic, never her own
  name in the third person) -> Fish Audio TTS in her own private voice (FISH_VOICE_ID, free model s2.1-pro-free)
  -> played in the voice channel.
She never talks over music that is playing, and in MatchBox's channel (EgaoLyrics listening) she unmutes only
while she is talking. Nothing is recorded.
"""
import asyncio
import json
import os
import re
import tempfile

import aiohttp
import discord

HERE = os.path.dirname(os.path.abspath(__file__))
FISH_KEY = os.environ.get("FISH_API_KEY", "")
FISH_VOICE = os.environ.get("FISH_VOICE_ID", "")
# one private Fish voice per mood (cloned from clips of her in that mood); missing moods use the normal voice
VOICES = {"normal": FISH_VOICE, "happy": os.environ.get("FISH_VOICE_HAPPY", ""),
          "annoyed": os.environ.get("FISH_VOICE_ANNOYED", ""), "soft": os.environ.get("FISH_VOICE_SOFT", "")}
FISH_MODEL = os.environ.get("FISH_MODEL", "s2.1-pro-free")
HERMES = "http://127.0.0.1:8642/v1/chat/completions"
MAX_CHARS = 140

_locks: dict[int, asyncio.Lock] = {}


def _hermes_key():
    try:
        for ln in open(os.path.expanduser("~/.hermes/.env"), encoding="utf-8"):
            if ln.startswith("API_SERVER_KEY="):
                return ln.split("=", 1)[1].strip().strip("\"'")
    except OSError:
        pass
    return ""


SPOKEN_RULES = (
    "You turn Chii-sama's chat reply into what she SAYS OUT LOUD in a Discord voice channel. Carry over ONLY the tone "
    "that is already in her reply (dry, sarcastic, smug, playful, whatever it is); don't add a personality of your own. "
    "She is NOT a tsundere: never add stock tsundere lines (べ、別に…, 勘違いしないでよね, あんたのためじゃない…) unless her "
    "reply literally says that. "
    "The text is HER OWN reply (she wrote it, she posted any links, she did any actions): keep her point of view and "
    "keep what she actually said; don't add new opinions or praise. "
    "Write ONE short, natural spoken line in casual Japanese (at most %d characters), keeping her attitude and the "
    "actual answer. Rules: she calls herself 私; only when she is being dramatic or showing off, このちー様. She NEVER "
    "refers to herself by name in the third person (no 千歳, 千歳ちゃん, ちーちゃん). No URLs, code, emoji, markdown or "
    "lists: say the gist instead. Example: her reply 'The live is on March 14, here's the link: https://... "
    "don't say I never help.' -> 「ライブは3月14日。リンク貼っといたから。私が手伝ってあげないなんて言わせないわよ。」 "
    "EXACT WORDS: if the person asked her to SAY specific words (usually in quotes) or to speak in a certain language, "
    "say those words EXACTLY as written, in that language (English stays English, e.g. 「じゃあ言うわよ。This is a pen.」); "
    "only the rest of the line is Japanese. "
    "MOOD: also pick the mood her line is said in: normal (dry, smug, matter-of-fact), happy (pleased, excited, praised), "
    "annoyed (complaining, scolding, exasperated) or soft (embarrassed, quiet, sincere). "
    "Her mood can CHANGE within the line, like a real anime character (annoyed, then soft, then happy): split the line "
    "into 1-3 parts, one per line, each `<mood>|<text>`. Split ONLY where a person would pause anyway (after 。！？… or a "
    "clear comma break), never mid-phrase, and only when the mood really changes; most lines are a single part.\n"
    "Example:\nannoyed|はぁ？何言ってんの。\nsoft|…でも、ありがと。\nhappy|ちょっとだけ嬉しかったかも！\n"
    "Output only the parts, nothing else." % MAX_CHARS
)


async def _to_spoken_japanese(text: str, request: str = "") -> str:
    key = _hermes_key()
    if not key:
        return ""
    body = {"model": "claude-sonnet-5-5", "provider": "anthropic", "stream": False,
            "messages": [{"role": "system", "content": SPOKEN_RULES}, {"role": "user", "content": ("The person said to her:\n<<<\n" + request[:600] + "\n>>>\n" if request else "") +
                          "Chii-sama just wrote this reply in the chat (these are HER words, "
                          "first person = her):\n<<<\n" + text[:1500] + "\n>>>\nHer spoken line:"}]}
    async with aiohttp.ClientSession() as s:
        async with s.post(HERMES, json=body, headers={"Authorization": "Bearer " + key},
                          timeout=aiohttp.ClientTimeout(total=60)) as r:
            if r.status != 200:
                return ""
            d = await r.json()
    out = (d.get("choices") or [{}])[0].get("message", {}).get("content", "").strip()
    parts = []
    for ln in out.splitlines():
        m = re.match(r"\s*(normal|happy|annoyed|soft)\s*\|\s*(.+)", ln)
        mood, txt = (m.group(1), m.group(2)) if m else ("normal", ln)
        txt = re.sub(r"https?://\S+|[`*_#>]", "", txt).strip().strip("「」\"")
        if not txt:
            continue
        if parts and parts[-1][0] == mood:          # same mood twice in a row: one part
            parts[-1] = (mood, parts[-1][1] + txt)
        else:
            parts.append((mood, txt))
    return parts[:3]


async def _join(paths):
    """Glue the mood parts into one clip: each part loudness-matched, 0.15 s pause between them."""
    if len(paths) == 1:
        return paths[0]
    fd, out = tempfile.mkstemp(prefix="chii-say-", suffix=".mp3")
    os.close(fd)
    args, chain = [], ""
    for i, pth in enumerate(paths):
        args += ["-i", pth]
    args += ["-f", "lavfi", "-t", "0.15", "-i", "anullsrc=r=44100:cl=mono"]
    sil = len(paths)
    for i in range(len(paths)):
        chain += "[%d]aresample=44100,aformat=channel_layouts=mono,loudnorm=I=-16:TP=-1.5:LRA=11[p%d];" % (i, i)
    seq = "".join("[p%d]" % i + ("[s%d]" % i if i < len(paths) - 1 else "") for i in range(len(paths)))
    chain += "[%d]asplit=%d%s;" % (sil, max(1, len(paths) - 1), "".join("[s%d]" % i for i in range(len(paths) - 1)))
    chain += "%sconcat=n=%d:v=0:a=1[o]" % (seq, 2 * len(paths) - 1)
    proc = await asyncio.create_subprocess_exec("ffmpeg", "-v", "error", "-y", *args, "-filter_complex", chain, "-map", "[o]",
                                                "-c:a", "libmp3lame", "-q:a", "2", out,
                                                stdout=asyncio.subprocess.DEVNULL, stderr=asyncio.subprocess.PIPE)
    _, err = await proc.communicate()
    if proc.returncode != 0:
        print("[voice] join failed:", err.decode()[-300:])
        os.remove(out)
        return paths[0]
    return out


async def _tts(line: str, mood: str = "normal") -> str:
    """Fish Audio -> path of an mp3 file (caller deletes it), or '' on failure."""
    voice = VOICES.get(mood) or FISH_VOICE
    if not (FISH_KEY and voice and line):
        return ""
    async with aiohttp.ClientSession() as s:
        async with s.post("https://api.fish.audio/v1/tts", json={"text": line, "reference_id": voice, "format": "mp3"},
                          headers={"Authorization": "Bearer " + FISH_KEY, "model": FISH_MODEL},
                          timeout=aiohttp.ClientTimeout(total=90)) as r:
            if r.status != 200:
                print("[voice] Fish TTS failed:", r.status, (await r.text())[:200])
                return ""
            data = await r.read()
    fd, path = tempfile.mkstemp(prefix="chii-say-", suffix=".mp3")
    with os.fdopen(fd, "wb") as f:
        f.write(data)
    return path


def should_speak(message) -> bool:
    g = message.guild
    if not g or not FISH_KEY or not FISH_VOICE:
        return False
    vc = g.voice_client
    voice = getattr(message.author, "voice", None)
    return bool(vc and vc.is_connected() and voice and voice.channel and voice.channel == vc.channel)


async def speak(guild: discord.Guild, text: str, line: str | None = None, request: str = ""):
    """Say `text` (her chat reply) in her voice channel in this guild. Never raises."""
    lock = _locks.setdefault(guild.id, asyncio.Lock())
    async with lock:
        path, pieces = "", []
        try:
            parts = [("normal", line)] if line else await _to_spoken_japanese(text, request)
            if not parts:
                return
            pieces = [p for p in await asyncio.gather(*[_tts(t, m) for m, t in parts]) if p]   # all parts at once
            if len(pieces) != len(parts):
                return
            path = await _join(pieces)
            line = " / ".join("%s:%s" % (m, t) for m, t in parts)
            mood = "+".join(m for m, _ in parts)
            vc = guild.voice_client
            if not path or not vc or not vc.is_connected():
                return
            if vc.is_playing():   # music (or something else) is playing: don't talk over it
                return
            me = guild.me.voice
            was_muted = bool(me and me.self_mute)
            if was_muted:          # EgaoLyrics keeps her muted while listening to MatchBox
                await guild.change_voice_state(channel=vc.channel, self_mute=False, self_deaf=bool(me and me.self_deaf))
            done = asyncio.get_running_loop().create_future()
            src = discord.FFmpegOpusAudio(path)
            vc.play(src, after=lambda e: done.get_loop().call_soon_threadsafe(lambda: done.done() or done.set_result(e)))
            try:
                await asyncio.wait_for(done, timeout=120)
            finally:
                if was_muted and guild.voice_client and guild.voice_client.is_connected():
                    await guild.change_voice_state(channel=guild.voice_client.channel, self_mute=True, self_deaf=False)
            print("[voice] said (%s):" % mood, line)
        except Exception as e:
            print("[voice] speak failed:", e)
        finally:
            for pth in set(pieces + ([path] if path else [])):
                try:
                    os.remove(pth)
                except OSError:
                    pass


def maybe_speak(message, reply_text: str):
    """Call right after a text reply: speaks it if the person is in her voice channel. Fire-and-forget."""
    try:
        if should_speak(message):
            asyncio.get_running_loop().create_task(speak(message.guild, reply_text, request=message.content or ""))
    except Exception as e:
        print("[voice] maybe_speak:", e)
