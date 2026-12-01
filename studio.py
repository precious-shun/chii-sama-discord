"""Chii-sama's image studio: general building blocks her chat tools chain together.

- Shelf: every picture a tool touches (search results, chat attachments,
  AI-generated art, her own compositions) gets a short id per channel
  (img1, img2, ...), so later tool calls can refer to it.
- inspect(): size + anime/face boxes for shelf items, to plan a layout.
- compose(): render a layered JSON spec (images, grids, text, shapes, glows)
  into one finished picture, which goes back on the shelf.
"""
import hashlib
import io
import json
import math
import os
import random
import threading
import time
import urllib.error
import urllib.request
from concurrent.futures import ThreadPoolExecutor

from PIL import Image, ImageDraw, ImageFilter, ImageFont, ImageOps

BASE = os.path.dirname(os.path.abspath(__file__))
FONT_DIR = os.path.join(BASE, "fonts")
STORE = os.path.join(BASE, "studio")
FONTS = {
    "cute": "MochiyPopOne-Regular.ttf",       # chunky pop, JP + Latin
    "rounded": "MPLUSRounded1c-ExtraBold.ttf",  # soft clean rounded, JP + Latin
    "bold": "DelaGothicOne-Regular.ttf",        # heavy poster, JP + Latin
    "hand": "Yomogi-Regular.ttf",               # handwritten, JP + Latin
}
SIZES = {
    "twitter_header": (1500, 500), "twitter_post": (1600, 900),
    "discord_banner": (960, 540), "youtube_banner": (2560, 1440),
    "youtube_thumbnail": (1280, 720), "square": (1080, 1080),
    "icon": (1024, 1024), "phone_wallpaper": (1080, 1920),
    "desktop_wallpaper": (1920, 1080), "poster": (1240, 1754),
}
MAX_SIDE = 4096
MAX_LAYERS = 40
MAX_BYTES = 7_500_000  # stay under Discord's upload limit
SHELF_KEEP = 60
UA = {"User-Agent": "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 Chrome/124 Safari/537.36"}

_lock = threading.Lock()
_cache: dict[str, Image.Image] = {}
_cascade = None


# ---------------- shelf ----------------

def _shelf_path(channel_id) -> str:
    return os.path.join(STORE, str(channel_id), "shelf.json")


def _load(channel_id) -> dict:
    try:
        with open(_shelf_path(channel_id), encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return {"next": 1, "items": {}}


def _save(channel_id, shelf: dict):
    os.makedirs(os.path.dirname(_shelf_path(channel_id)), exist_ok=True)
    items = shelf["items"]
    if len(items) > SHELF_KEEP:
        for k in sorted(items, key=lambda k: items[k].get("at", 0))[: len(items) - SHELF_KEEP]:
            f = items[k].get("file")
            if f:
                try:
                    os.remove(os.path.join(STORE, str(channel_id), f))
                except OSError:
                    pass
            del items[k]
    tmp = _shelf_path(channel_id) + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(shelf, f, ensure_ascii=False)
    os.replace(tmp, _shelf_path(channel_id))


def add(channel_id, *, url: str = "", data: bytes = b"", ext: str = "png",
        source: str = "", note: str = "", spec: str = "") -> str:
    """Put a picture on the channel's shelf; returns its id. Same URL → same id."""
    with _lock:
        shelf = _load(channel_id)
        if url:
            for k, v in shelf["items"].items():
                if v.get("url") == url:
                    return k
        sid = f"img{shelf['next']}"
        shelf["next"] += 1
        item = {"source": source, "note": note[:200], "at": time.time()}
        if url:
            item["url"] = url
        if data:
            os.makedirs(os.path.join(STORE, str(channel_id)), exist_ok=True)
            item["file"] = f"{sid}.{ext}"
            with open(os.path.join(STORE, str(channel_id), item["file"]), "wb") as f:
                f.write(data)
        if spec:
            item["spec"] = spec[:6000]
        shelf["items"][sid] = item
        _save(channel_id, shelf)
        return sid


def listing(channel_id, limit: int = 25) -> str:
    items = _load(channel_id)["items"]
    if not items:
        return "The shelf is empty."
    rows = sorted(items.items(), key=lambda kv: kv[1].get("at", 0))[-limit:]
    return "\n".join(f"{k} [{v.get('source', '')}] {v.get('note', '')}".rstrip() for k, v in rows)


def get_spec(channel_id, sid: str) -> str:
    return _load(channel_id)["items"].get(sid, {}).get("spec", "")


def file_bytes(channel_id, sid: str) -> tuple[bytes, str]:
    item = _load(channel_id)["items"].get(sid)
    if not item:
        raise KeyError(sid)
    if item.get("file"):
        p = os.path.join(STORE, str(channel_id), item["file"])
        with open(p, "rb") as f:
            return f.read(), item["file"].rsplit(".", 1)[-1]
    im = open_image(channel_id, sid)
    buf = io.BytesIO()
    im.save(buf, "PNG")
    return buf.getvalue(), "png"


def _download(url: str) -> bytes:
    from urllib.parse import urlsplit
    origin = "{0.scheme}://{0.netloc}/".format(urlsplit(url))
    last = None
    for extra in ({}, {"Referer": origin, "Accept": "image/avif,image/webp,image/png,image/*;q=0.8,*/*;q=0.5"}):
        try:
            req = urllib.request.Request(url, headers={**UA, **extra})
            with urllib.request.urlopen(req, timeout=20) as r:
                return r.read(30_000_000)
        except urllib.error.HTTPError as e:
            last = e
            if e.code not in (401, 403):
                raise
    raise last


def open_image(channel_id, ref: str) -> Image.Image:
    """ref = shelf id (img3) or a direct http(s) URL."""
    ref = (ref or "").strip()
    item = None
    if not ref.startswith("http"):
        item = _load(channel_id)["items"].get(ref)
        if not item:
            raise KeyError(f"{ref} is not on the shelf")
    key = f"{channel_id}:{ref}"
    if key in _cache:
        return _cache[key].copy()
    if item and item.get("file"):
        with open(os.path.join(STORE, str(channel_id), item["file"]), "rb") as f:
            raw = f.read()
    else:
        raw = _download(item["url"] if item else ref)
    im = Image.open(io.BytesIO(raw))
    im.load()
    im = ImageOps.exif_transpose(im)
    if im.mode not in ("RGB", "RGBA"):
        im = im.convert("RGBA")
    if len(_cache) > 40:
        _cache.clear()
    _cache[key] = im
    return im.copy()


# ---------------- inspect ----------------

def faces(im: Image.Image) -> list[tuple[int, int, int, int]]:
    """Anime-style face boxes (x, y, w, h), largest first; [] when none / no OpenCV."""
    global _cascade
    try:
        import cv2
        import numpy as np
        if not hasattr(cv2, "CascadeClassifier"):
            return []
    except ImportError:
        return []
    if _cascade is None:
        _cascade = cv2.CascadeClassifier(os.path.join(FONT_DIR, "lbpcascade_animeface.xml"))
    if im.mode == "RGBA":
        flat = Image.new("RGB", im.size, (255, 255, 255))
        flat.paste(im, mask=im.getchannel("A"))
        g = flat.convert("L")
    else:
        g = im.convert("L")
    s = min(1.0, 1200 / max(g.size))
    if s < 1:
        g = g.resize((round(g.width * s), round(g.height * s)))
    arr = cv2.equalizeHist(np.asarray(g))
    try:
        found = _cascade.detectMultiScale(arr, scaleFactor=1.1, minNeighbors=5,
                                          minSize=(max(24, min(g.size) // 25),) * 2)
    except Exception:
        return []
    out = [tuple(int(v / s) for v in f) for f in found]
    return sorted(out, key=lambda b: -b[2] * b[3])


def inspect(channel_id, refs: list[str]) -> str:
    def one(ref):
        try:
            im = open_image(channel_id, ref)
            fs = faces(im)
            fdesc = ", ".join(f"[{x},{y},{w},{h}]" for x, y, w, h in fs[:4]) or "none found"
            return (f"{ref}: {im.width}x{im.height} ({'portrait' if im.height > im.width * 1.1 else 'landscape' if im.width > im.height * 1.1 else 'square'}"
                    f"{', transparent background' if im.mode == 'RGBA' and im.getextrema()[3][0] < 250 else ''}); faces: {fdesc}")
        except Exception as e:
            return f"{ref}: couldn't open ({e})"
    with ThreadPoolExecutor(6) as ex:
        return "\n".join(ex.map(one, refs[:16]))


# ---------------- compose ----------------

def _color(c, alpha=1.0, default=(255, 255, 255)):
    c = str(c or "").strip().lstrip("#")
    if len(c) == 3:
        c = "".join(ch * 2 for ch in c)
    try:
        rgb = tuple(int(c[i:i + 2], 16) for i in (0, 2, 4))
        a = int(c[6:8], 16) if len(c) == 8 else 255
    except ValueError:
        rgb, a = default, 255
    return rgb + (max(0, min(255, round(a * float(alpha)))),)


def _num(v, total: int, default=0.0) -> float:
    if v is None:
        return default
    if isinstance(v, str) and v.strip().endswith("%"):
        return float(v.strip()[:-1]) / 100 * total
    return float(v)


def _box(b, W, H, default=None):
    if not b:
        return default or (0, 0, W, H)
    x, y, w, h = b
    return (_num(x, W), _num(y, H), max(1.0, _num(w, W)), max(1.0, _num(h, H)))


def _fit(im: Image.Image, w: int, h: int, fit: str, focus) -> Image.Image:
    if fit == "contain":
        s = min(w / im.width, h / im.height)
        return im.resize((max(1, round(im.width * s)), max(1, round(im.height * s))), Image.LANCZOS)
    if fit == "stretch":
        return im.resize((w, h), Image.LANCZOS)
    s = max(w / im.width, h / im.height)
    nw, nh = max(w, round(im.width * s)), max(h, round(im.height * s))
    # focal point in source pixels
    if focus == "face" or focus is None:
        fs = faces(im)
        if fs:
            x, y, fw, fh = fs[0]
            fx, fy = x + fw / 2, y + fh * 0.9  # a bit below the face, so hair + shoulders fit
        else:
            fx, fy = im.width / 2, im.height * 0.35
    elif focus == "top":
        fx, fy = im.width / 2, 0
    elif focus == "bottom":
        fx, fy = im.width / 2, im.height
    elif isinstance(focus, (list, tuple)) and len(focus) == 2:
        fx, fy = float(focus[0]), float(focus[1])
    else:
        fx, fy = im.width / 2, im.height / 2
    im = im.resize((nw, nh), Image.LANCZOS)
    cx = min(max(fx * s - w / 2, 0), nw - w)
    cy = min(max(fy * s - h / 2, 0), nh - h)
    return im.crop((round(cx), round(cy), round(cx) + w, round(cy) + h))


def _round_mask(size, radius) -> Image.Image:
    m = Image.new("L", size, 0)
    ImageDraw.Draw(m).rounded_rectangle((0, 0, size[0] - 1, size[1] - 1), radius=radius, fill=255)
    return m


def _place(canvas: Image.Image, im: Image.Image, box, L: dict):
    x, y, w, h = (round(v) for v in box)
    fit = L.get("fit", "cover")
    tile = _fit(im.convert("RGBA"), w, h, fit, L.get("focus", "face"))
    if fit == "contain":
        x += (w - tile.width) // 2
        y += (h - tile.height) // 2
    if L.get("flip"):
        tile = ImageOps.mirror(tile)
    r = int(_num(L.get("radius", 0), min(tile.size)))
    if L.get("circle"):
        m = Image.new("L", tile.size, 0)
        ImageDraw.Draw(m).ellipse((0, 0, tile.width - 1, tile.height - 1), fill=255)
        tile.putalpha(Image.composite(tile.getchannel("A"), m, m))
    elif r:
        m = _round_mask(tile.size, r)
        tile.putalpha(Image.composite(tile.getchannel("A"), m, m))
    border = L.get("border")
    if border:
        bw = int(border.get("width", 6))
        ring = Image.new("RGBA", (tile.width + bw * 2, tile.height + bw * 2), (0, 0, 0, 0))
        d = ImageDraw.Draw(ring)
        col = _color(border.get("color", "#ffffff"))
        if L.get("circle"):
            d.ellipse((0, 0, ring.width - 1, ring.height - 1), fill=col)
        else:
            d.rounded_rectangle((0, 0, ring.width - 1, ring.height - 1), radius=r + bw if r else 0, fill=col)
        ring.alpha_composite(tile, (bw, bw))
        tile, x, y = ring, x - bw, y - bw
    op = float(L.get("opacity", 1))
    if op < 1:
        tile.putalpha(tile.getchannel("A").point(lambda a: round(a * op)))
    rot = float(L.get("rotate", 0))
    if rot:
        cx, cy = x + tile.width / 2, y + tile.height / 2
        tile = tile.rotate(rot, resample=Image.BICUBIC, expand=True)
        x, y = round(cx - tile.width / 2), round(cy - tile.height / 2)
    if L.get("shadow"):
        sh = Image.new("RGBA", canvas.size, (0, 0, 0, 0))
        sh.paste((0, 0, 0, 110), (x + 6, y + 10), tile.getchannel("A"))
        canvas.alpha_composite(sh.filter(ImageFilter.GaussianBlur(12)))
    canvas.alpha_composite(tile, (x, y)) if x >= 0 and y >= 0 and x + tile.width <= canvas.width and y + tile.height <= canvas.height else _paste_clipped(canvas, tile, x, y)


def _paste_clipped(canvas, tile, x, y):
    layer = Image.new("RGBA", canvas.size, (0, 0, 0, 0))
    layer.paste(tile, (x, y), tile)
    canvas.alpha_composite(layer)


def _font(name, size):
    return ImageFont.truetype(os.path.join(FONT_DIR, FONTS.get(name, FONTS["cute"])), max(8, int(size)))


def _wrap(d, text, f, sw, max_w):
    out = []
    for para in text.split("\n"):
        words, line = (para.split(" ") if " " in para else list(para)), ""
        joiner = " " if " " in para else ""
        for w in words:
            t = (line + joiner + w) if line else w
            if max_w and d.textlength(t, font=f) + sw * 2 > max_w and line:
                out.append(line)
                line = w
            else:
                line = t
        out.append(line)
    return "\n".join(out)


def _text(canvas: Image.Image, L: dict, W, H):
    text = str(L.get("text", ""))
    if not text:
        return
    size = _num(L.get("size", H * 0.12), H)
    max_w = _num(L.get("max_width"), W, 0) or None
    font = L.get("font", "cute")
    d = ImageDraw.Draw(canvas)
    stroke = L.get("stroke") or {}
    sw_ratio = (int(stroke.get("width", 0)) / size) if stroke and size else 0

    def measure(sz, txt):
        f = _font(font, sz)
        sw = round(sw_ratio * sz) if stroke else 0
        bb = d.multiline_textbbox((0, 0), txt, font=f, stroke_width=sw, align=L.get("align", "center"))
        return f, sw, bb[2] - bb[0]

    orig = size
    f, sw, tw = measure(size, text)
    # 1) shrink on one line (down to 70%); 2) then wrap and keep shrinking
    while max_w and tw > max_w and size > orig * 0.7:
        size *= 0.94
        f, sw, tw = measure(size, text)
    wrapped = text
    if max_w and tw > max_w and L.get("wrap", True):
        size = orig
        for _ in range(40):
            f, sw, _w = measure(size, "x")
            wrapped = _wrap(d, text, f, sw, max_w)
            f, sw, tw = measure(size, wrapped)
            if tw <= max_w or size <= 12:
                break
            size *= 0.93
    elif max_w:
        while tw > max_w and size > 12:
            size *= 0.93
            f, sw, tw = measure(size, text)
    x, y = _num(L.get("x", "50%"), W), _num(L.get("y", "50%"), H)
    anchor = L.get("anchor", "mm")
    layer = Image.new("RGBA", canvas.size, (0, 0, 0, 0))
    ld = ImageDraw.Draw(layer)
    kw = dict(font=f, anchor=anchor, align=L.get("align", "center"), spacing=int(size * 0.15))
    if L.get("shadow"):
        sh = Image.new("RGBA", canvas.size, (0, 0, 0, 0))
        ImageDraw.Draw(sh).multiline_text((x + size * 0.04, y + size * 0.06), wrapped,
                                          fill=_color(L.get("shadow_color", "#000000"), 0.45),
                                          stroke_width=sw, stroke_fill=_color(L.get("shadow_color", "#000000"), 0.45), **kw)
        layer.alpha_composite(sh.filter(ImageFilter.GaussianBlur(max(2, size * 0.06))))
    ld.multiline_text((x, y), wrapped, fill=_color(L.get("color", "#ffffff"), L.get("opacity", 1)),
                      stroke_width=sw, stroke_fill=_color(stroke.get("color", "#000000")) if sw else None, **kw)
    canvas.alpha_composite(layer)


def _star(cx, cy, r, points=5, inner=0.45, rot=-90):
    pts = []
    for i in range(points * 2):
        a = math.radians(rot + 180 / points * i)
        rr = r if i % 2 == 0 else r * inner
        pts.append((cx + rr * math.cos(a), cy + rr * math.sin(a)))
    return pts


def _heart(x, y, w, h):
    pts = []
    for i in range(80):
        t = math.pi * 2 * i / 80
        hx = 16 * math.sin(t) ** 3
        hy = -(13 * math.cos(t) - 5 * math.cos(2 * t) - 2 * math.cos(3 * t) - math.cos(4 * t))
        pts.append((x + w / 2 + hx / 34 * w, y + h / 2 + (hy + 2) / 34 * h))
    return pts


def _shape(canvas: Image.Image, L: dict, W, H):
    x, y, w, h = _box(L.get("box"), W, H)
    shape = L.get("shape", "rect")
    layer = Image.new("RGBA", canvas.size, (0, 0, 0, 0))
    d = ImageDraw.Draw(layer)
    fill = _color(L["fill"], L.get("opacity", 1)) if L.get("fill") else None
    outline = _color(L["outline"], L.get("opacity", 1)) if L.get("outline") else None
    ow = int(L.get("outline_width", 4)) if outline else 0
    xy = (x, y, x + w, y + h)
    if shape in ("rect", "rounded", "pill"):
        r = min(w, h) / 2 if shape == "pill" else _num(L.get("radius", 0 if shape == "rect" else 24), min(w, h))
        d.rounded_rectangle(xy, radius=r, fill=fill, outline=outline, width=ow)
    elif shape in ("ellipse", "circle"):
        d.ellipse(xy, fill=fill, outline=outline, width=ow)
    elif shape in ("star", "sparkle"):
        pts = _star(x + w / 2, y + h / 2, min(w, h) / 2, 5 if shape == "star" else 4, 0.45 if shape == "star" else 0.25,
                    -90 + float(L.get("rotate", 0)))
        d.polygon(pts, fill=fill, outline=outline, width=ow)
    elif shape == "heart":
        d.polygon(_heart(x, y, w, h), fill=fill, outline=outline, width=ow)
    elif shape == "line":
        d.line((x, y, x + w, y + h), fill=outline or fill, width=max(1, int(L.get("width", 4))))
    elif shape == "glow":  # soft blurred blob, e.g. behind text so it reads over busy art
        d.ellipse(xy, fill=fill or (255, 255, 255, 170))
        layer = layer.filter(ImageFilter.GaussianBlur(_num(L.get("soft", min(w, h) * 0.25), min(W, H))))
    elif shape == "gradient":
        c1, c2 = _color(L.get("from", "#ffffff"), L.get("opacity", 1)), _color(L.get("to", "#ffffff00"), L.get("opacity", 1))
        g = _gradient(int(w), int(h), c1, c2, float(L.get("angle", 90)))
        layer.paste(g, (int(x), int(y)), g)
    if L.get("blur"):
        layer = layer.filter(ImageFilter.GaussianBlur(float(L["blur"])))
    canvas.alpha_composite(layer)


def _gradient(w, h, c1, c2, angle):
    a = math.radians(angle)
    dx, dy = math.cos(a), math.sin(a)
    n = 256
    strip = Image.new("RGBA", (n, 1))
    for i in range(n):
        t = i / (n - 1)
        strip.putpixel((i, 0), tuple(round(c1[k] + (c2[k] - c1[k]) * t) for k in range(4)))
    diag = int(math.hypot(w, h)) + 2
    g = strip.resize((diag, diag)).rotate(-angle, expand=False)
    left, top = (diag - w) // 2, (diag - h) // 2
    return g.crop((left, top, left + w, top + h))


def _grid(canvas, channel_id, L, W, H, warn):
    x0, y0, bw, bh = _box(L.get("box"), W, H)
    srcs = [s for s in (L.get("srcs") or []) if s][:24]
    n = len(srcs)
    if not n:
        return
    cols = int(L.get("cols") or 0)
    rows = int(L.get("rows") or 0)
    if not cols and not rows:
        rows = 1 if bw / bh >= 1.9 else (2 if n >= 4 else 1)
    if rows and not cols:
        cols = math.ceil(n / rows)
    if cols and not rows:
        rows = math.ceil(n / cols)
    gap = _num(L.get("gap", 6), W)
    cw, ch = (bw - gap * (cols - 1)) / cols, (bh - gap * (rows - 1)) / rows
    imgs = _open_many(channel_id, srcs, warn)
    sub = {k: L[k] for k in ("fit", "focus", "radius", "border", "shadow", "opacity") if k in L}
    for i, im in enumerate(imgs):
        if im is None:
            continue
        r, c = divmod(i, cols)
        in_row = n - r * cols if r == rows - 1 else cols  # centre a short last row
        off = (cols - min(in_row, cols)) * (cw + gap) / 2
        _place(canvas, im, (x0 + off + c * (cw + gap), y0 + r * (ch + gap), cw, ch), sub)


def _open_many(channel_id, refs, warn):
    def one(r):
        try:
            return open_image(channel_id, r)
        except Exception as e:
            warn.append(f"{r}: {e}")
            return None
    with ThreadPoolExecutor(6) as ex:
        return list(ex.map(one, refs))


def compose(channel_id, spec: dict) -> tuple[bytes, str, list[str]]:
    """Render a spec; returns (bytes, ext, warnings)."""
    warn: list[str] = []
    size = spec.get("size", "square")
    W, H = SIZES[size] if isinstance(size, str) and size in SIZES else (int(size[0]), int(size[1])) if isinstance(size, (list, tuple)) else SIZES["square"]
    W, H = max(16, min(MAX_SIDE, W)), max(16, min(MAX_SIDE, H))
    bg = spec.get("background", "#ffffff")
    if isinstance(bg, dict) and bg.get("gradient"):
        c = bg["gradient"]
        canvas = _gradient(W, H, _color(c[0]), _color(c[-1]), float(bg.get("angle", 90)))
    else:
        canvas = Image.new("RGBA", (W, H), _color(bg))
    layers = (spec.get("layers") or [])[:MAX_LAYERS]
    for L in layers:
        t = L.get("type")
        try:
            if t == "image":
                im = open_image(channel_id, L.get("src", ""))
                _place(canvas, im, _box(L.get("box"), W, H), L)
            elif t == "grid":
                _grid(canvas, channel_id, L, W, H, warn)
            elif t == "text":
                _text(canvas, L, W, H)
            elif t == "shape":
                _shape(canvas, L, W, H)
            else:
                warn.append(f"unknown layer type {t!r}")
        except Exception as e:
            warn.append(f"{t} layer failed: {e}")
    out = canvas.convert("RGB") if spec.get("format") != "png_transparent" else canvas
    buf = io.BytesIO()
    out.save(buf, "PNG", optimize=True)
    if buf.tell() <= MAX_BYTES:
        return buf.getvalue(), "png", warn
    for q in (93, 88, 82):
        buf = io.BytesIO()
        out.convert("RGB").save(buf, "JPEG", quality=q, subsampling=0)
        if buf.tell() <= MAX_BYTES:
            break
    return buf.getvalue(), "jpg", warn


SPEC_HELP = (
    "spec is a JSON object: {\"size\": preset name or [w,h], \"background\": \"#hex\" or "
    "{\"gradient\":[\"#a\",\"#b\"],\"angle\":90}, \"layers\": [...]} drawn in order (later on top). "
    f"Presets: {', '.join(f'{k} {w}x{h}' for k, (w, h) in SIZES.items())}. "
    "Positions/sizes are pixels or \"50%\" strings; box = [x,y,w,h]. Layer types: "
    "{\"type\":\"image\",\"src\":\"img3\",\"box\":[..],\"fit\":\"cover|contain|stretch\",\"focus\":\"face|center|top|bottom\","
    "\"radius\":20,\"circle\":true,\"border\":{\"color\":\"#fff\",\"width\":6},\"shadow\":true,\"rotate\":-5,\"opacity\":1,\"flip\":true}; "
    "{\"type\":\"grid\",\"srcs\":[\"img1\",\"img2\"],\"box\":[..],\"cols\":5,\"rows\":1,\"gap\":6,\"focus\":\"face\",\"radius\":0} (collage, auto-crops on faces); "
    "{\"type\":\"text\",\"text\":\"...\",\"x\":\"50%\",\"y\":\"50%\",\"anchor\":\"mm\",\"font\":\"cute|rounded|bold|hand\",\"size\":90,"
    "\"color\":\"#hex\",\"stroke\":{\"color\":\"#fff\",\"width\":8},\"shadow\":true,\"max_width\":900,\"align\":\"center\"}; "
    "{\"type\":\"shape\",\"shape\":\"rect|rounded|pill|ellipse|star|sparkle|heart|line|glow|gradient\",\"box\":[..],\"fill\":\"#hex or #rrggbbaa\","
    "\"outline\":\"#hex\",\"outline_width\":4,\"opacity\":0.9,\"radius\":24,\"from\":\"#hex\",\"to\":\"#hex00\",\"angle\":90}. "
    "Tips: put a glow or pill shape behind text over busy art; sparkles/hearts as small accents; "
    "keep the main text inside the middle 70% (Twitter headers hide the bottom-left for the avatar)."
)
