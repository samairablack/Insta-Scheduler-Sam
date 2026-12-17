"""
Render a story template (background image + text boxes) into a 1080x1920 JPEG.

A template is a JSON file in templates/, for example:

{
  "name": "Full-time result",
  "enabled": true,
  "background": "templates/fulltime.jpg",
  "boxes": [
    {"text": "{home_score} – {away_score}", "x": 90, "y": 820, "w": 900, "h": 260,
     "font": "Anton", "weight": 400, "size": 240, "color": "#FFFFFF",
     "align": "center", "valign": "middle", "wrap": false, "upper": false}
  ]
}

Coordinates are pixels on the 1080x1920 canvas. Text in {braces} is replaced
with live data; unknown placeholders become empty. Text shrinks until it fits
its box. The dashboard's preview uses the same layout rules (index.html).

Optional template keys (feed posts):
  "width", "height"  canvas size (default 1080x1920; feed posts use 1080x1350)
  "photo": "club"    the background is a photo supplied at render time (the
                     "background" image is the fallback and the editor's example)
  "wash": {"color": "#FFFFFF", "opacity": 0.35}   tint laid over that photo
  "photo_area": {"x": 0, "y": 0, "w": 1080, "h": 910}
                     fit the photo into this area only (e.g. the window of a frame); the rest
                     of the canvas shows the template's background
  "overlay": "templates/x.png"   transparent PNG frame drawn over the background
  "fade": {"color": "#000000", "opacity": 0.85, "height": 0.55}
                     gradient from clear to colour over the bottom part (height = share of the canvas)
  "video": "templates/x.mp4"     animated background (stories only; not with "photo"): the
                     story is made by laying the text over the video (render_video)
Optional box keys:
  "kind": "rect"   draw a filled rectangle (uses "color" and "opacity" 0-1) instead of text
  "when": "field"  only draw this box if data[field] is non-empty (e.g. highlight Arsenal's row)
"""
from __future__ import annotations

import io
import json
import re
from functools import lru_cache
from pathlib import Path

from PIL import Image, ImageColor, ImageDraw, ImageFont

ROOT = Path(__file__).resolve().parent.parent
FONT_DIR = ROOT / "fonts"
W, H = 1080, 1920
LINE_HEIGHT = 1.08
MIN_SIZE = 14

FONTS = {
    "Anton": "Anton-Regular.ttf",
    "Bebas Neue": "BebasNeue-Regular.ttf",
    "Archivo Black": "ArchivoBlack-Regular.ttf",
    "Oswald": "Oswald-Variable.ttf",
    "Montserrat": "Montserrat-Variable.ttf",
    "Inter": "Inter-Variable.ttf",
}
DEFAULT_FONT = "Inter"
PLACEHOLDER = re.compile(r"\{(\w+)\}")


def fill(text: str, data: dict) -> str:
    return PLACEHOLDER.sub(lambda m: str(data.get(m.group(1), "") or ""), text or "")


@lru_cache(maxsize=256)
def get_font(name: str, weight: int, size: int) -> ImageFont.FreeTypeFont:
    path = FONT_DIR / FONTS.get(name, FONTS[DEFAULT_FONT])
    font = ImageFont.truetype(str(path), size)
    try:
        axes = font.get_variation_axes()
    except Exception:  # static font
        return font
    values = []
    for ax in axes:
        label = (ax.get("name") or b"").decode() if isinstance(ax.get("name"), bytes) else str(ax.get("name"))
        if label.lower().startswith("weight"):
            v = weight
        elif label.lower().startswith("optical"):
            v = size  # same as the browser's automatic optical sizing
        else:
            v = ax["default"]
        values.append(max(ax["minimum"], min(ax["maximum"], v)))
    font.set_variation_by_axes(values)
    return font


def text_width(font, s: str) -> float:
    return font.getlength(s)


def wrap_lines(font, text: str, max_w: float) -> list[str]:
    lines: list[str] = []
    for para in text.split("\n"):
        words = para.split()
        if not words:
            lines.append("")
            continue
        line = words[0]
        for w in words[1:]:
            trial = f"{line} {w}"
            if text_width(font, trial) <= max_w:
                line = trial
            else:
                lines.append(line)
                line = w
        lines.append(line)
    return lines


def layout(box: dict, text: str):
    """Return (font, lines, size) for the largest size that fits the box."""
    name = box.get("font") or DEFAULT_FONT
    weight = int(box.get("weight") or 400)
    size = max(MIN_SIZE, int(box.get("size") or 80))
    bw, bh = float(box["w"]), float(box["h"])
    while True:
        font = get_font(name, weight, size)
        lines = wrap_lines(font, text, bw) if box.get("wrap") else text.split("\n")
        widest = max((text_width(font, ln) for ln in lines), default=0)
        total_h = len(lines) * size * LINE_HEIGHT
        if (widest <= bw and total_h <= bh) or size <= MIN_SIZE:
            return font, lines, size
        size = max(MIN_SIZE, size - max(1, round(size * 0.04)))


def visible(box: dict, data: dict) -> bool:
    cond = (box.get("when") or "").strip().strip("{}")
    return not cond or bool(str(data.get(cond, "") or "").strip())


def composite(im: Image.Image, layer: Image.Image) -> None:
    """Lay an RGBA layer over im (RGB or RGBA) in place."""
    if im.mode == "RGBA":
        im.alpha_composite(layer)
    else:
        im.paste(Image.alpha_composite(im.convert("RGBA"), layer).convert("RGB"))


def draw_rect(im: Image.Image, box: dict) -> None:
    x, y, w, h = (round(float(box[k])) for k in ("x", "y", "w", "h"))
    r, g, b = ImageColor.getrgb(box.get("color") or "#FFFFFF")[:3]
    a = round(255 * max(0.0, min(1.0, float(box.get("opacity", 1)))))
    overlay = Image.new("RGBA", im.size, (0, 0, 0, 0))
    ImageDraw.Draw(overlay).rectangle((x, y, x + w - 1, y + h - 1), fill=(r, g, b, a))
    composite(im, overlay)


def draw_fade(im: Image.Image, template: dict) -> None:
    fade = template.get("fade") or {}
    opacity = max(0.0, min(1.0, float(fade.get("opacity") or 0)))
    if opacity <= 0:
        return
    w, h = im.size
    fh = max(1, round(h * max(0.05, min(1.0, float(fade.get("height") or 0.5)))))
    r, g, b = ImageColor.getrgb(fade.get("color") or "#000000")[:3]
    # clear at the top of the fade, full strength from 60% of the way down
    alpha = Image.linear_gradient("L").resize((w, fh)).point(lambda v: round(min(255, v / 0.6) * opacity))
    layer = Image.new("RGBA", (w, h), (r, g, b, 0))
    strip = Image.new("RGBA", (w, fh), (r, g, b, 255))
    strip.putalpha(alpha)
    layer.paste(strip, (0, h - fh))
    composite(im, layer)


def draw_text(im: Image.Image, box: dict, data: dict) -> None:
    """Text box on RGB images directly; on transparent (RGBA) images through a mask,
    so the letter edges stay clean when the layer is put over a video."""
    if im.mode != "RGBA":
        draw_box(ImageDraw.Draw(im), box, data)
        return
    mask = Image.new("L", im.size, 0)
    draw_box(ImageDraw.Draw(mask), {**box, "color": "#FFFFFF"}, data)
    r, g, b = ImageColor.getrgb(box.get("color") or "#FFFFFF")[:3]
    layer = Image.new("RGBA", im.size, (r, g, b, 0))
    layer.putalpha(mask)
    composite(im, layer)


def draw_box(draw: ImageDraw.ImageDraw, box: dict, data: dict) -> None:
    text = fill(box.get("text", ""), data).strip()
    if box.get("upper"):
        text = text.upper()
    if not text:
        return
    font, lines, size = layout(box, text)
    ascent, descent = font.getmetrics()
    lh = size * LINE_HEIGHT
    block_h = lh * len(lines)
    x, y, bw, bh = (float(box[k]) for k in ("x", "y", "w", "h"))
    valign = box.get("valign", "middle")
    top = y if valign == "top" else (y + bh - block_h if valign == "bottom" else y + (bh - block_h) / 2)
    color = ImageColor.getrgb(box.get("color") or "#FFFFFF")
    if draw.mode == "L":
        color = 255
    align = box.get("align", "center")
    for i, line in enumerate(lines):
        baseline = top + i * lh + (lh - (ascent + descent)) / 2 + ascent
        lw = text_width(font, line)
        lx = x if align == "left" else (x + bw - lw if align == "right" else x + (bw - lw) / 2)
        draw.text((lx, baseline), line, font=font, fill=color, anchor="ls")


def size_of(template: dict) -> tuple[int, int]:
    return int(template.get("width") or W), int(template.get("height") or H)


def cover(im: Image.Image, w: int, h: int) -> Image.Image:
    """Scale and centre-crop an image to exactly w x h."""
    im = im.convert("RGB")
    if im.size == (w, h):
        return im
    k = max(w / im.width, h / im.height)
    im = im.resize((max(w, round(im.width * k)), max(h, round(im.height * k))), Image.LANCZOS)
    left, top = (im.width - w) // 2, (im.height - h) // 2
    return im.crop((left, top, left + w, top + h))


def load_background(template: dict, photo: Image.Image | None = None) -> Image.Image:
    w, h = size_of(template)
    bg_path = template.get("background")
    area = photo_area(template)
    if bg_path and (ROOT / bg_path).is_file() and (photo is None or area):
        im = cover(Image.open(ROOT / bg_path), w, h)
    else:
        im = Image.new("RGB", (w, h), (20, 20, 20))
    target = {"x": 0, "y": 0, "w": w, "h": h}
    if photo is not None:
        if area:
            im.paste(cover(photo, area["w"], area["h"]), (area["x"], area["y"]))
            target = area
        else:
            im = cover(photo, w, h)
    wash = template.get("wash") or {}
    if template.get("photo") and float(wash.get("opacity") or 0) > 0:
        # tint over the photo (or over the background standing in for it), as in the dashboard
        draw_rect(im, {**target, "color": wash.get("color") or "#FFFFFF", "opacity": wash.get("opacity")})
    return im


def photo_area(template: dict) -> dict | None:
    """The template's photo area, clipped to the canvas, or None (photo fills the canvas)."""
    a = template.get("photo_area")
    if not a:
        return None
    w, h = size_of(template)
    x, y = max(0, round(float(a.get("x", 0)))), max(0, round(float(a.get("y", 0))))
    aw, ah = min(w - x, round(float(a.get("w", w)))), min(h - y, round(float(a.get("h", h))))
    return {"x": x, "y": y, "w": aw, "h": ah} if aw >= 10 and ah >= 10 else None


def draw_overlay(im: Image.Image, template: dict) -> None:
    path = template.get("overlay")
    if not path or not (ROOT / path).is_file():
        return
    ov = Image.open(ROOT / path).convert("RGBA")
    if ov.size != im.size:
        ov = ov.resize(im.size, Image.LANCZOS)
    composite(im, ov)


def render(template: dict, data: dict, photo: Image.Image | None = None, transparent: bool = False) -> Image.Image:
    """The story image. transparent=True: everything except the background, on a clear
    canvas (the layer laid over a video background)."""
    if transparent:
        im = Image.new("RGBA", size_of(template), (0, 0, 0, 0))
        wash = template.get("wash") or {}
        if float(wash.get("opacity") or 0) > 0:
            draw_rect(im, {"x": 0, "y": 0, "w": im.width, "h": im.height, "color": wash.get("color") or "#FFFFFF",
                           "opacity": wash.get("opacity")})
    else:
        im = load_background(template, photo if template.get("photo") else None)
    draw_fade(im, template)
    draw_overlay(im, template)
    for box in template.get("boxes", []):
        if not visible(box, data):
            continue
        if box.get("kind") == "rect":
            draw_rect(im, box)
        else:
            draw_text(im, box, data)
    return im


def has_video(template: dict) -> bool:
    v = template.get("video")
    return bool(v) and not template.get("photo") and (ROOT / v).is_file()


def ffmpeg_exe() -> str:
    import shutil
    try:
        import imageio_ffmpeg  # bundled ffmpeg (requirements.txt)
        return imageio_ffmpeg.get_ffmpeg_exe()
    except Exception:  # noqa: BLE001 - fall back to a system ffmpeg
        exe = shutil.which("ffmpeg")
        if not exe:
            raise RuntimeError("ffmpeg isn't available, so video backgrounds can't be used") from None
        return exe


def render_video(template: dict, data: dict, max_seconds: int = 60) -> bytes:
    """MP4 story: the template's video background with the text layer on top.
    Instagram-friendly: H.264, yuv420p, 30 fps, AAC audio kept if the video has any."""
    import subprocess
    import tempfile
    w, h = size_of(template)
    with tempfile.TemporaryDirectory() as tmp:
        layer = Path(tmp) / "layer.png"
        out = Path(tmp) / "story.mp4"
        render(template, data, transparent=True).save(layer, "PNG")
        cmd = [ffmpeg_exe(), "-y", "-loglevel", "error", "-i", str(ROOT / template["video"]), "-i", str(layer),
               "-filter_complex",
               f"[0:v]scale={w}:{h}:force_original_aspect_ratio=increase,crop={w}:{h},fps=30,setsar=1[bg];"
               f"[bg][1:v]overlay=0:0:format=auto,format=yuv420p[v]",
               "-map", "[v]", "-map", "0:a?", "-t", str(max_seconds),
               "-c:v", "libx264", "-preset", "veryfast", "-crf", "21", "-profile:v", "high", "-level", "4.1",
               "-c:a", "aac", "-b:a", "128k", "-ar", "48000", "-movflags", "+faststart", str(out)]
        res = subprocess.run(cmd, capture_output=True, text=True)
        if res.returncode != 0 or not out.is_file():
            raise RuntimeError(f"Couldn't make the video story: {(res.stderr or '').strip()[-300:]}")
        return out.read_bytes()


def render_jpeg(template: dict, data: dict, quality: int = 90, photo: Image.Image | None = None) -> bytes:
    buf = io.BytesIO()
    render(template, data, photo).save(buf, "JPEG", quality=quality, optimize=False, progressive=False)
    return buf.getvalue()


def load_template(kind: str) -> dict | None:
    """kind is e.g. "fulltime" (version A) or "fulltime-b" (version B)."""
    p = ROOT / "templates" / f"{kind}.json"
    if not p.is_file():
        return None
    return json.loads(p.read_text(encoding="utf-8"))
