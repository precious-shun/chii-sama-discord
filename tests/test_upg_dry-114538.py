"""Offline test: reading coloured marks on a screenshot of one of her designs,
mapping them to frame numbers, and swapping only those frames."""
import asyncio
import io
import json
import os
import shutil
import sys
import tempfile
import types

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
os.environ.setdefault("CHII_SMOKE", "1")

import numpy as np
from PIL import Image, ImageDraw

import studio
import bot

TMP = tempfile.mkdtemp(prefix="chii_marks_")
studio.STORE = TMP
studio._cache.clear()
CH = "marks_test"

SPEC = {
    "size": [600, 200], "background": "#808080",
    "layers": [
        {"type": "image", "src": "img1", "box": [20, 20, 120, 150]},
        {"type": "image", "src": "img2", "box": [170, 30, 110, 140], "rotate": 10},
        {"type": "grid", "srcs": ["img3", "img4", "img5"], "box": [320, 20, 260, 80], "cols": 3, "gap": 10},
        {"type": "shape", "shape": "rect", "box": [330, 130, 60, 40], "fill": "#ff0000"},  # red in the design itself
    ],
}


def noise_png(seed):
    rng = np.random.default_rng(seed)
    a = rng.integers(0, 256, (12, 12), dtype=np.uint8)
    im = Image.fromarray(a, "L").resize((240, 240), Image.NEAREST).convert("RGB")
    buf = io.BytesIO()
    im.save(buf, "PNG")
    return buf.getvalue()


def png(im):
    buf = io.BytesIO()
    im.save(buf, "PNG")
    return buf.getvalue()


def to_shot(x, y, k, ox, oy):
    return x * k + ox, y * k + oy


def test_frames_and_swap():
    frs = studio.frames(SPEC)
    ids = [f["id"] for f in frs]
    assert ids == ["1", "2", "3.1", "3.2", "3.3"], ids
    assert [round(v) for v in frs[0]["box"]] == [20, 20, 140, 170]
    b = frs[1]["box"]  # tilted frame: outline grows
    assert b[2] - b[0] > 110 + 15 and b[3] - b[1] > 140, b
    assert [round(v) for v in frs[3]["box"]] == [410, 20, 490, 100], frs[3]
    assert frs[3]["src"] == "img4"

    new = studio.swap_sources(SPEC, {"2": "img9", "3.2": "img8"})
    assert new["layers"][1]["src"] == "img9"
    assert new["layers"][2]["srcs"] == ["img3", "img8", "img5"]
    assert new["layers"][0]["src"] == "img1"
    assert SPEC["layers"][1]["src"] == "img2"  # original untouched
    for bad in ({"4": "img1"}, {"9": "img1"}, {"0": "img1"}, {"3.7": "img1"}, {"x": "img1"}):
        try:
            studio.swap_sources(SPEC, bad)
        except ValueError:
            pass
        else:
            raise AssertionError(f"swap {bad} should fail")


def test_find_marks_ignores():
    im = Image.new("RGB", (400, 300), (60, 60, 60))
    d = ImageDraw.Draw(im)
    d.rectangle((50, 40, 180, 200), outline=(230, 20, 30), width=4)
    d.rectangle((250, 60, 330, 120), outline=(20, 60, 230), width=4)  # blue: not red
    marks = studio.find_marks(im, "red")
    assert len(marks) == 1 and abs(marks[0][0] - 50) <= 3 and abs(marks[0][3] - 201) <= 3, marks
    assert len(studio.find_marks(im, "blue")) == 1
    ign = np.zeros((300, 400), bool)
    ign[30:210, 40:190] = True
    assert studio.find_marks(im, "red", ign) == []


def make_shot(design, k, ox, oy, size):
    shot = Image.new("RGB", size, (54, 57, 63))
    shot.paste(design.convert("RGB").resize((round(design.width * k), round(design.height * k)), Image.LANCZOS),
               (ox, oy))
    d = ImageDraw.Draw(shot)
    x0, y0 = to_shot(14, 14, k, ox, oy)
    x1, y1 = to_shot(146, 176, k, ox, oy)
    d.rectangle((x0, y0, x1, y1), outline=(235, 25, 35), width=4)   # box around frame 1
    cx, cy = to_shot(450, 60, k, ox, oy)
    d.ellipse((cx - 12, cy - 12, cx + 12, cy + 12), fill=(235, 25, 35))  # scribble on cell 3.2
    return shot


def test_map_and_tools():
    for i in range(1, 6):
        assert studio.add(CH, data=noise_png(i), source="test") == f"img{i}"
    data, ext, warn = studio.compose(CH, SPEC)
    did = studio.add(CH, data=data, ext=ext, source="composed", spec=json.dumps(SPEC))
    design = Image.open(io.BytesIO(data)).convert("RGB")

    # pure helper: screenshot with chat UI around the (scaled) design
    res = studio.map_marks(make_shot(design, 1.2, 90, 200, (900, 700)), design, SPEC, "red")
    assert res["aligned"], res
    assert len(res["marks"]) == 2, res
    m1, m2 = res["marks"]
    assert [f["id"] for f in m1["frames"]] == ["1"] and m1["sure"], res
    assert [f["id"] for f in m2["frames"]] == ["3.2"] and not m2["sure"], res

    # screenshot that is just the design, shrunk
    res = studio.map_marks(make_shot(design, 0.5, 0, 0, (300, 100)), design, SPEC, "red")
    ids = [[f["id"] for f in m["frames"]] for m in res["marks"]]
    assert ["1"] in ids and ["3.2"] in ids, res

    # through the bot's tool dispatch (auto-finds the design on the shelf)
    sid = studio.add(CH, data=png(make_shot(design, 0.8, 40, 120, (700, 500))), source="attached")
    msg = types.SimpleNamespace(
        channel=types.SimpleNamespace(id=CH), attachments=[], embeds=[], content="",
        author=types.SimpleNamespace(display_name="tester"))
    call = lambda name, args: types.SimpleNamespace(name=name, args=args)
    out = asyncio.run(bot._studio_tool(call("inspect_images", {"ids": [sid], "marks": "red"}), msg, None))
    assert did in out and "frame 1 " in out and "frame 3.2 " in out and "lined up" in out, out
    assert "frame 2 " not in out, out

    out = asyncio.run(bot._studio_tool(call("inspect_images", {"ids": [did]}), msg, None))
    assert "picture frames" in out and "3.2: img4" in out, out

    out = asyncio.run(bot._studio_tool(call("compose_image", {"from_id": did, "swap": "{\"1\": \"img5\", \"3.2\": \"img1\"}", "post": False}), msg, None))
    assert out.startswith("Rendered"), out
    newest = max(studio._load(CH)["items"].items(), key=lambda kv: kv[1]["at"])[0]
    spec2 = json.loads(studio.get_spec(CH, newest))
    assert spec2["layers"][0]["src"] == "img5" and spec2["layers"][1]["src"] == "img2"
    assert spec2["layers"][2]["srcs"] == ["img3", "img1", "img5"], spec2

    out = asyncio.run(bot._studio_tool(call("compose_image", {"from_id": did, "swap": "{\"4\": \"img5\"}", "post": False}), msg, None))
    assert out.startswith("Couldn't swap"), out


if __name__ == "__main__":
    try:
        test_frames_and_swap()
        test_find_marks_ignores()
        test_map_and_tools()
    finally:
        shutil.rmtree(TMP, ignore_errors=True)
    print("ok")
