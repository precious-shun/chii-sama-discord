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
SHELF_KEEP = 250
LOAD_MAX_SIDE = 2400
UA = {"User-Agent": "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 Chrome/124 Safari/537.36"}

_lock = threading.Lock()
_cache: dict[str, Image.Image] = {}
_cascade = None
_cv_lock = threading.Lock()  # OpenCV cascades are not thread-safe: parallel detectMultiScale segfaults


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
            item["spec"] = spec[:80000]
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
    orig = im.size
    if max(orig) > LOAD_MAX_SIDE:  # huge card art: shrink once so renders and the cache stay small
        im.thumbnail((LOAD_MAX_SIDE, LOAD_MAX_SIDE), Image.LANCZOS)
    im.info["orig_size"] = orig
    if len(_cache) > 12:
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
    with _cv_lock:
        if _cascade is None:
            cv2.setNumThreads(1)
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
        with _cv_lock:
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
            ow, oh = im.info.get("orig_size", im.size)
            k = ow / im.width
            fs = [tuple(round(v * k) for v in f) for f in faces(im)]
            fdesc = ", ".join(f"[{x},{y},{w},{h}]" for x, y, w, h in fs[:4]) or "none found"
            return (f"{ref}: {ow}x{oh} ({'portrait' if oh > ow * 1.1 else 'landscape' if ow > oh * 1.1 else 'square'}"
                    f"{', transparent background' if im.mode == 'RGBA' and im.getextrema()[3][0] < 250 else ''}); faces: {fdesc}")
        except Exception as e:
            return f"{ref}: couldn't open ({e})"
    with ThreadPoolExecutor(6) as ex:
        return "\n".join(ex.map(one, refs[:16]))


# ---------------- marked-up screenshots of her designs ----------------

MARK_COLORS = {  # hue ranges on PIL's 0-255 HSV scale
    "red": [(0, 12), (238, 255)], "orange": [(13, 26)], "yellow": [(27, 48)],
    "green": [(49, 120)], "blue": [(121, 190)], "purple": [(191, 237)], "any": [(0, 255)],
}


def _spec_wh(spec: dict) -> tuple[int, int]:
    size = spec.get("size", "square")
    W, H = SIZES[size] if isinstance(size, str) and size in SIZES else (int(size[0]), int(size[1])) if isinstance(size, (list, tuple)) else SIZES["square"]
    return max(16, min(MAX_SIDE, W)), max(16, min(MAX_SIDE, H))


def frames(spec: dict) -> list[dict]:
    """Where every picture of a rendered spec landed, in draw order (later = on top).
    id is the 1-based layer number ("5"), or layer.cell for collage grids ("7.2");
    box = [x0, y0, x1, y1] canvas pixels, the axis-aligned outline incl. tilt/border."""
    W, H = _spec_wh(spec)
    out = []
    for i, L in enumerate((spec.get("layers") or [])[:MAX_LAYERS], 1):
        try:
            if L.get("type") == "image":
                cells = [(str(i), L.get("src", ""), _box(L.get("box"), W, H))]
            elif L.get("type") == "grid":
                cells = [(f"{i}.{k}", s, b) for k, (s, b) in enumerate(_grid_cells(L, W, H), 1)]
            else:
                continue
        except (TypeError, ValueError, ZeroDivisionError):
            continue
        bw = int(L["border"].get("width", 6)) if isinstance(L.get("border"), dict) else 0
        rot = math.radians(float(L.get("rotate", 0) or 0)) if L.get("type") == "image" else 0.0
        for fid, src, (x, y, w, h) in cells:
            cx, cy = x + w / 2, y + h / 2
            w, h = w + 2 * bw, h + 2 * bw
            rw = abs(w * math.cos(rot)) + abs(h * math.sin(rot))
            rh = abs(w * math.sin(rot)) + abs(h * math.cos(rot))
            out.append({"id": fid, "src": str(src),
                        "box": [cx - rw / 2, cy - rh / 2, cx + rw / 2, cy + rh / 2]})
    return out


def swap_sources(spec: dict, swaps: dict) -> dict:
    """Replace the pictures of some frames (ids from frames(): "5" or "7.2") with
    other shelf ids, keeping everything else of the design exactly as it was."""
    import copy
    spec = copy.deepcopy(spec)
    layers = spec.get("layers") or []
    for fid, src in (swaps or {}).items():
        part = str(fid).strip().lstrip("#").split(".")
        try:
            L = layers[int(part[0]) - 1]
            if int(part[0]) < 1:
                raise IndexError
        except (ValueError, IndexError):
            raise ValueError(f"frame {fid!r} doesn't exist (the design has {len(layers)} layers)")
        if len(part) == 1 and L.get("type") == "image":
            L["src"] = str(src)
        elif len(part) == 2 and L.get("type") == "grid" and part[1].isdigit():
            srcs = [s for s in (L.get("srcs") or []) if s]
            k = int(part[1]) - 1
            if not 0 <= k < len(srcs):
                raise ValueError(f"frame {fid!r}: that collage has {len(srcs)} cells")
            srcs[k] = str(src)
            L["srcs"] = srcs
        else:
            raise ValueError(f"frame {fid!r} isn't a picture (layer {part[0]} is a {L.get('type')!r} layer)")
    return spec


def _color_mask(im: Image.Image, color: str):
    import numpy as np
    hsv = np.asarray(im.convert("RGB").convert("HSV"))
    h = hsv[..., 0].astype(int)
    m = np.zeros(h.shape, bool)
    for lo, hi in MARK_COLORS.get(color, MARK_COLORS["red"]):
        m |= (h >= lo) & (h <= hi)
    return m & (hsv[..., 1] >= 110) & (hsv[..., 2] >= 90)


def find_marks(im: Image.Image, color: str = "red", ignore=None) -> list[list[int]]:
    """Boxes [x0, y0, x1, y1] of hand-drawn marks (rectangles, circles, scribbles,
    arrows) in one strong colour. ignore: bool mask of pixels that aren't marks."""
    import cv2
    import numpy as np
    m = _color_mask(im, color)
    if ignore is not None:
        m &= ~ignore
    W, H = im.size
    k = max(3, round(min(W, H) / 150)) | 1
    m8 = cv2.morphologyEx(m.astype(np.uint8) * 255, cv2.MORPH_CLOSE, np.ones((k, k), np.uint8))
    _, _, stats, _ = cv2.connectedComponentsWithStats(m8, connectivity=8)
    min_side = max(8, min(W, H) * 0.02)
    boxes = [[int(x), int(y), int(x + w), int(y + h)] for x, y, w, h, area in stats[1:]
             if w >= min_side and h >= min_side and area >= 3 * min_side]
    inside = lambda a, b: a is not b and a[0] >= b[0] and a[1] >= b[1] and a[2] <= b[2] and a[3] <= b[3]
    boxes = [b for b in boxes if not any(inside(b, o) for o in boxes)]
    return sorted(boxes, key=lambda b: (b[1] // max(1, H // 10), b[0]))


def _locate(shot: Image.Image, design: Image.Image) -> tuple[float, float, float, float]:
    """Where a design appears in a screenshot (scaled, maybe with chat UI around it
    or cropped): returns (k, ox, oy, score), shot px = design px * k + (ox, oy)."""
    import cv2
    import numpy as np
    g = min(1.0, 400 / max(shot.size))
    S = np.asarray(shot.convert("L").resize((max(1, round(shot.width * g)), max(1, round(shot.height * g))), Image.BILINEAR), np.float32)
    sh, sw = S.shape
    D = design.convert("L")
    W, H = D.size
    fit = min(sw / W, sh / H)

    def at(kk):
        tw, th = round(W * kk), round(H * kk)
        if min(tw, th) < 16:
            return None
        T = np.asarray(D.resize((tw, th), Image.BILINEAR), np.float32)
        if tw <= sw and th <= sh:
            _, sc, _, (lx, ly) = cv2.minMaxLoc(cv2.matchTemplate(S, T, cv2.TM_CCOEFF_NORMED))
            return sc, kk, lx, ly
        if tw >= sw and th >= sh:  # screenshot shows only part of the design
            _, sc, _, (lx, ly) = cv2.minMaxLoc(cv2.matchTemplate(T, S, cv2.TM_CCOEFF_NORMED))
            return sc, kk, -lx, -ly
        return None

    tries = [r for r in (at(fit * 0.3 * (1.6 / 0.3) ** (i / 35)) for i in range(36)) if r]
    if not tries:
        return fit / g, 0.0, 0.0, -1.0
    best = max(tries, key=lambda r: r[0])
    fine = [r for r in (at(best[1] * (0.95 + 0.01 * i)) for i in range(11)) if r]
    sc, kk, lx, ly = max(fine + [best], key=lambda r: r[0])
    return kk / g, lx / g, ly / g, float(sc)


def map_marks(shot: Image.Image, design: Image.Image, spec: dict, color: str = "red") -> dict:
    """Line a marked-up screenshot up with the design it shows and work out which
    frames (see frames()) each coloured mark points at."""
    import cv2
    import numpy as np
    g = min(1.0, 1000 / max(shot.size))
    small = shot.convert("RGB")
    if g < 1:
        small = small.resize((round(shot.width * g), round(shot.height * g)), Image.LANCZOS)
    k, ox, oy, score = _locate(small, design)
    aligned = score >= 0.45
    ignore = None
    if aligned:  # the design's own coloured bits (titles, stickers) aren't marks
        placed = Image.new("RGB", small.size, (128, 128, 128))
        placed.paste(design.convert("RGB").resize((max(1, round(design.width * k)), max(1, round(design.height * k)))),
                     (round(ox), round(oy)))
        d = max(5, round(min(small.size) / 60)) | 1  # generous: alignment is only good to a few px
        ignore = cv2.dilate(_color_mask(placed, color).astype(np.uint8), np.ones((d, d), np.uint8)).astype(bool)
        kx = ky = k
    else:  # couldn't line it up: assume the screenshot is the whole design
        kx, ky, ox, oy = small.width / design.width, small.height / design.height, 0.0, 0.0
    W, H = _spec_wh(spec)
    sx, sy = design.width / W, design.height / H  # rendered picture px per spec px
    frs = frames(spec)
    out, outside = [], 0
    for x0, y0, x1, y1 in find_marks(small, color, ignore):
        b = [max(0.0, (x0 - ox) / kx / sx), max(0.0, (y0 - oy) / ky / sy),
             min(float(W), (x1 - ox) / kx / sx), min(float(H), (y1 - oy) / ky / sy)]
        if b[2] - b[0] < 2 or b[3] - b[1] < 2:
            outside += 1
            continue
        hits = []
        for f in frs:
            fx0, fy0, fx1, fy1 = f["box"]
            area = max(1.0, (fx1 - fx0) * (fy1 - fy0))
            inter = max(0.0, min(fx1, b[2]) - max(fx0, b[0])) * max(0.0, min(fy1, b[3]) - max(fy0, b[1]))
            if inter > 0:
                hits.append((inter / area, f))
        chosen = [(c, f) for c, f in hits if c >= 0.6]
        sure = bool(chosen)
        if not chosen and hits:  # small mark / scribble: the topmost frame under its centre
            mx, my = (b[0] + b[2]) / 2, (b[1] + b[3]) / 2
            under = [(c, f) for c, f in hits if f["box"][0] <= mx <= f["box"][2] and f["box"][1] <= my <= f["box"][3]]
            chosen = under[-1:] or [max(hits, key=lambda h: h[0])]
        out.append({"box": [round(v) for v in b], "sure": sure,
                    "frames": [{"id": f["id"], "src": f["src"], "cover": round(c * 100)} for c, f in chosen]})
    return {"aligned": aligned, "score": round(score, 2), "marks": out, "outside": outside}


def marks_preview(design: Image.Image, spec: dict, ids: set) -> Image.Image:
    """The design with the given frames outlined in green and numbered."""
    W, H = _spec_wh(spec)
    sx, sy = design.width / W, design.height / H
    im = design.convert("RGB")
    d = ImageDraw.Draw(im)
    lw = max(3, round(min(im.size) / 120))
    f = _font("rounded", max(16, min(im.size) / 14))
    for fr in frames(spec):
        if fr["id"] in ids:
            x0, y0, x1, y1 = fr["box"]
            box = (x0 * sx, y0 * sy, x1 * sx, y1 * sy)
            d.rectangle(box, outline=(0, 210, 60), width=lw)
            d.text(((box[0] + box[2]) / 2, (box[1] + box[3]) / 2), fr["id"], font=f, anchor="mm",
                   fill=(0, 210, 60), stroke_width=max(2, lw // 2), stroke_fill=(255, 255, 255))
    return im


def read_marks(channel_id, shot_ref: str, design_ref: str = "", color: str = "red") -> str:
    """inspect_images marks=...: which frames of which of her designs a marked
    screenshot points at, plus a preview put on the shelf."""
    color = color if color in MARK_COLORS else "red"
    shot = open_image(channel_id, shot_ref)
    if design_ref:
        cands = [design_ref]
    else:
        items = _load(channel_id)["items"]
        cands = [k for k, v in sorted(items.items(), key=lambda kv: -kv[1].get("at", 0))
                 if v.get("spec") and k != shot_ref][:6]
    if not cands:
        return f"{shot_ref}: no design of yours on this shelf to compare it with; give design_id."
    best = None
    for sid in cands:
        try:
            spec = json.loads(get_spec(channel_id, sid))
            design = open_image(channel_id, sid)
            res = map_marks(shot, design, spec, color)
        except Exception:
            continue
        if best is None or res["score"] > best[0]["score"]:
            best = (res, sid, spec, design)
    if best is None:
        return f"{shot_ref}: couldn't read {', '.join(cands)} as designs with a saved spec."
    res, sid, spec, design = best
    head = (f"{shot_ref} shows your design {sid} (lined up, match {res['score']})" if res["aligned"] else
            f"{shot_ref}: couldn't line it up with {sid} for sure (match {res['score']}), so I assumed the screenshot is the whole design")
    if not res["marks"]:
        return head + f". No {color} marks found on the design" + (f" ({res['outside']} outside it)" if res["outside"] else "") + "."
    lines = []
    for n, m in enumerate(res["marks"], 1):
        fr = ", ".join(f"frame {f['id']} ({f['src']}, {f['cover']}% inside)" for f in m["frames"]) or "no picture frame (text/background)"
        lines.append(f"mark {n} at {m['box']}: {fr}" + ("" if m["sure"] else " - unsure, it only touches it"))
    ids = {f["id"] for m in res["marks"] for f in m["frames"]}
    buf = io.BytesIO()
    marks_preview(design, spec, ids).save(buf, "PNG")
    pid = add(channel_id, data=buf.getvalue(), ext="png", source="marks-preview",
              note=f"frames {', '.join(sorted(ids))} of {sid} outlined")
    return (head + f". {len(res['marks'])} {color} mark(s):\n" + "\n".join(lines)
            + f"\nPreview with those frames outlined in green: {pid} (post_image it to double-check if anything is unsure)."
            + f"\nTo change only those pictures: compose_image from_id={sid} swap={{\"<frame>\": \"<new img id>\", ...}}.")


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


def _face_zoom(im: Image.Image, w: int, h: int, zoom: float):
    """Crop tightly around the main face: the crop is `zoom` face-heights tall
    (2 = head and a bit of shoulders, 3-4 = upper body). None if no face."""
    fs = faces(im)
    if not fs:
        return None
    x, y, fw, fh = fs[0]
    ch = min(im.height, fh * max(1.1, zoom))
    cw = ch * w / h
    if cw > im.width:
        cw = im.width
        ch = cw * h / w
    cx = x + fw / 2
    cy = y + fh * 0.62  # face slightly above centre
    left = min(max(cx - cw / 2, 0), im.width - cw)
    top = min(max(cy - ch / 2, 0), im.height - ch)
    return im.crop((round(left), round(top), round(left + cw), round(top + ch))).resize((w, h), Image.LANCZOS)


def _fit(im: Image.Image, w: int, h: int, fit: str, focus, zoom=None) -> Image.Image:
    if zoom and fit == "cover" and (focus == "face" or focus is None):
        z = _face_zoom(im, w, h, float(zoom))
        if z is not None:
            return z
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
    pol = L.get("polaroid")
    if pol:  # white photo frame: box is the outer frame, the picture sits inside
        pol = pol if isinstance(pol, dict) else {}
        pad, bottom = int(pol.get("pad", max(5, w * 0.05))), int(pol.get("bottom", max(12, h * 0.16)))
        inner = _fit(im.convert("RGBA"), max(4, w - 2 * pad), max(4, h - pad - bottom), "cover", L.get("focus", "face"), L.get("zoom"))
        tile = Image.new("RGBA", (w, h), _color(pol.get("color", "#ffffff")))
        tile.alpha_composite(inner, (pad, pad))
        fit = "stretch"
    else:
        tile = _fit(im.convert("RGBA"), w, h, fit, L.get("focus", "face"), L.get("zoom"))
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
        s = L.get("shadow")
        alpha = round(255 * s) if isinstance(s, float) and 0 < s < 1 else 110
        col = _color(L.get("shadow_color", "#000000"))[:3]
        sh.paste(col + (alpha,), (x + 4, y + 6), tile.getchannel("A"))
        canvas.alpha_composite(sh.filter(ImageFilter.GaussianBlur(10)))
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
    elif shape == "rays":  # sunburst: alternating wedges around a centre, clipped to the box
        cx = x + _num(L.get("cx", "50%"), w)
        cy = y + _num(L.get("cy", "50%"), h)
        step = float(L.get("step", 7.5))
        c2 = _color(L.get("fill2", "#ffffff00"), L.get("opacity", 1))
        R = math.hypot(W, H) * 1.5
        a, i = 0.0, 0
        while a < 360:
            p = [(cx, cy)] + [(cx + R * math.cos(math.radians(t)), cy + R * math.sin(math.radians(t)))
                              for t in (a, a + step / 2, a + step)]
            d.polygon(p, fill=fill if i % 2 == 0 else c2)
            a += step
            i += 1
        clip = Image.new("L", canvas.size, 0)
        ImageDraw.Draw(clip).rectangle(xy, fill=255)
        layer.putalpha(Image.composite(layer.getchannel("A"), clip, clip))
    elif shape == "flower":  # five round petals + centre
        cx, cy, r = x + w / 2, y + h / 2, min(w, h) / 2
        pr = r * 11 / 30
        for k in range(5):
            t = math.radians(-90 + 72 * k)
            px, py = cx + r * 0.53 * math.cos(t), cy + r * 0.53 * math.sin(t)
            d.ellipse((px - pr, py - pr, px + pr, py + pr), fill=fill)
        cr = r * 8 / 30
        d.ellipse((cx - cr, cy - cr, cx + cr, cy + cr), fill=_color(L.get("center", "#FFD84D")))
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


def _grid_cells(L, W, H) -> list[tuple[str, tuple]]:
    """(src, (x, y, w, h)) of every collage cell in a grid layer."""
    x0, y0, bw, bh = _box(L.get("box"), W, H)
    srcs = [s for s in (L.get("srcs") or []) if s][:24]
    n = len(srcs)
    if not n:
        return []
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
    out = []
    for i, s in enumerate(srcs):
        r, c = divmod(i, cols)
        in_row = n - r * cols if r == rows - 1 else cols  # centre a short last row
        off = (cols - min(in_row, cols)) * (cw + gap) / 2
        out.append((s, (x0 + off + c * (cw + gap), y0 + r * (ch + gap), cw, ch)))
    return out


def _grid(canvas, channel_id, L, W, H, warn):
    cells = _grid_cells(L, W, H)
    if not cells:
        return
    imgs = _open_many(channel_id, [s for s, _ in cells], warn)
    sub = {k: L[k] for k in ("fit", "focus", "radius", "border", "shadow", "opacity") if k in L}
    for im, (_, box) in zip(imgs, cells):
        if im is None:
            continue
        _place(canvas, im, box, sub)


def _open_many(channel_id, refs, warn):
    def one(r):
        try:
            return open_image(channel_id, r)
        except Exception as e:
            warn.append(f"{r}: {e}")
            return None
    with ThreadPoolExecutor(6) as ex:
        return list(ex.map(one, refs))


def _badge(canvas: Image.Image, L: dict, W, H):
    x, y, w, h = (round(v) for v in _box(L.get("box"), W, H))
    tile = Image.new("RGBA", (max(4, w), max(4, h)), (0, 0, 0, 0))
    d = ImageDraw.Draw(tile)
    bw = int(L.get("outline_width", 0)) if L.get("outline") else 0
    shape = L.get("shape", "circle")
    if shape in ("circle", "ellipse"):
        if bw:
            d.ellipse((0, 0, w - 1, h - 1), fill=_color(L["outline"]))
        d.ellipse((bw, bw, w - 1 - bw, h - 1 - bw), fill=_color(L.get("fill", "#ffd84d")))
    else:
        r = min(w, h) / 2 if shape == "pill" else _num(L.get("radius", 12), min(w, h))
        if bw:
            d.rounded_rectangle((0, 0, w - 1, h - 1), radius=r, fill=_color(L["outline"]))
        d.rounded_rectangle((bw, bw, w - 1 - bw, h - 1 - bw), radius=max(0, r - bw), fill=_color(L.get("fill", "#ffd84d")))
    size = _num(L.get("size", h * 0.45), h)
    f = _font(L.get("font", "rounded"), size)
    text = str(L.get("text", ""))
    while size > 8 and d.textlength(text, font=f) > w - 2 * bw - 6:
        size *= 0.92
        f = _font(L.get("font", "rounded"), size)
    d.text((w / 2, h / 2), text, font=f, anchor="mm", fill=_color(L.get("color", "#5a2e00")))
    _place(canvas, tile, (x, y, w, h), {"fit": "stretch", "rotate": L.get("rotate", 0),
                                        "shadow": L.get("shadow"), "shadow_color": L.get("shadow_color", "#000000")})


TEMPLATE_DIR = os.path.join(BASE, "templates")


def templates() -> dict:
    out = {}
    for fn in sorted(os.listdir(TEMPLATE_DIR)) if os.path.isdir(TEMPLATE_DIR) else []:
        if fn.endswith(".json"):
            try:
                t = json.load(open(os.path.join(TEMPLATE_DIR, fn), encoding="utf-8"))
                out[fn[:-5]] = t
            except Exception:
                pass
    return out


def fill_template(name: str, images: list, options: dict | None = None) -> dict:
    """Template spec with its photo slots filled. Slots are image layers whose
    src is "{n}"; images fill them in order (repeating if there are fewer).
    options override the template's "options" (e.g. colours) via {{key}}."""
    t = templates().get(name)
    if not t:
        raise ValueError(f"no template {name!r}; have: {', '.join(templates()) or 'none'}")
    if not images:
        raise ValueError("give at least one image id")
    opts = {k: v.get("default") for k, v in (t.get("options") or {}).items()}
    opts.update({k: v for k, v in (options or {}).items() if v})
    raw = json.dumps(t["spec"])
    for k, v in opts.items():
        raw = raw.replace("{{" + k + "}}", str(v))
    spec = json.loads(raw)
    zoom = (options or {}).get("face_zoom")
    for L in spec.get("layers", []):
        s = str(L.get("src", ""))
        if L.get("type") == "image" and s.startswith("{") and s.endswith("}"):
            L["src"] = images[(int(s[1:-1]) - 1) % len(images)]
            if zoom:
                L["zoom"] = float(zoom)
    return spec


def _canvas_size(size):
    if isinstance(size, str) and size in SIZES:
        return SIZES[size]
    if isinstance(size, (list, tuple)) and len(size) == 2:
        return int(size[0]), int(size[1])
    raise ValueError(f"size must be a preset ({', '.join(SIZES)}) or [w,h]")


def relayout(spec: dict, size, mode: str = "spread", scale=None) -> dict:
    """Rebuild a spec for another canvas size, keeping its design.
    mode 'spread': every element keeps its relative position on the new canvas
    (centres move with the canvas width/height) while its own size grows by
    ONE factor, so nothing gets stretched; 'fit': the whole design is scaled
    uniformly and centred (letterboxed). Layers covering the whole canvas
    (backgrounds, sunbursts) always stretch to the new canvas.
    scale overrides the element size factor."""
    import copy
    spec = copy.deepcopy(spec)
    W, H = _canvas_size(spec.get("size", "square"))
    W2, H2 = _canvas_size(size)
    sx, sy = W2 / W, H2 / H
    if mode == "fit":
        k = float(scale) if scale else min(sx, sy)
        ox, oy = (W2 - W * k) / 2, (H2 - H * k) / 2
        pt = lambda x, y: (x * k + ox, y * k + oy)
    else:
        k = float(scale) if scale else math.sqrt(sx * sy) if max(sx, sy) / min(sx, sy) < 1.6 else min(sx, sy) * 1.15
        pt = lambda x, y: (x * sx, y * sy)
    px = lambda v, tot: _num(v, tot)

    def sz(L, key, tot):
        if key in L and not isinstance(L[key], bool):
            try:
                L[key] = round(px(L[key], tot) * k, 1)
            except (TypeError, ValueError):
                pass

    for L in spec.get("layers") or []:
        t = L.get("type")
        if t == "text":
            x, y = pt(px(L.get("x", "50%"), W), px(L.get("y", "50%"), H))
            L["x"], L["y"] = round(x, 1), round(y, 1)
            if "size" not in L:
                L["size"] = H * 0.12
            sz(L, "size", H)
            sz(L, "max_width", W)
            if isinstance(L.get("stroke"), dict):
                sz(L["stroke"], "width", 1)
            continue
        if "box" not in L and t != "shape":
            continue
        x, y, w, h = _box(L.get("box"), W, H)
        full = x <= W * 0.02 and y <= H * 0.02 and w >= W * 0.96 and h >= H * 0.96
        if full:
            nx, ny, nw, nh = 0, 0, W2, H2
        else:
            cx, cy = pt(x + w / 2, y + h / 2)
            nw, nh = w * k, h * k
            nx, ny = cx - nw / 2, cy - nh / 2
        if t == "shape" and L.get("shape") == "rays":  # keep the burst centre on the same spot
            ax, ay = x + px(L.get("cx", "50%"), w), y + px(L.get("cy", "50%"), h)
            bx, by = pt(ax, ay)
            L["cx"], L["cy"] = round(bx - nx, 1), round(by - ny, 1)
        L["box"] = [round(nx, 1), round(ny, 1), round(nw, 1), round(nh, 1)]
        for key in ("outline_width", "gap", "width", "soft"):
            sz(L, key, min(W, H))
        if "radius" in L and not str(L["radius"]).endswith("%"):
            sz(L, "radius", min(W, H))
        if t == "badge":
            sz(L, "size", h)
        if isinstance(L.get("border"), dict):
            sz(L["border"], "width", 1)
        if isinstance(L.get("polaroid"), dict):
            for key in ("pad", "bottom"):
                sz(L["polaroid"], key, 1)
    spec["size"] = [W2, H2]
    return spec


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
            elif t == "badge":
                _badge(canvas, L, W, H)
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
    "\"outline\":\"#hex\",\"outline_width\":4,\"opacity\":0.9,\"radius\":24,\"from\":\"#hex\",\"to\":\"#hex00\",\"angle\":90}; "
    "extra shapes: rays (sunburst: fill + fill2, cx/cy, step degrees), flower (fill = petals, center colour); "
    "image extras: \"polaroid\":{\"pad\":12,\"bottom\":40} (white photo frame; box = outer frame), \"shadow\":0.25 (softer); "
    "{\"type\":\"badge\",\"shape\":\"circle|pill|rounded\",\"box\":[..],\"fill\":\"#hex\",\"outline\":\"#fff\",\"outline_width\":3,"
    "\"text\":\"HANA!\",\"font\":\"rounded\",\"size\":16,\"color\":\"#hex\",\"rotate\":10,\"shadow\":0.25} (tilted sticker with text). "
    "Any spec can be rebuilt for another size (e.g. a Twitter header as a YouTube banner) with resize, no hand-editing. "
    "Tips: put a glow or pill shape behind text over busy art; sparkles/hearts as small accents; "
    "keep the main text inside the middle 70% (Twitter headers hide the bottom-left for the avatar)."
)
