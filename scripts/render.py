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


def draw_rect(im: Image.Image, box: dict) -> None:
    x, y, w, h = (round(float(box[k])) for k in ("x", "y", "w", "h"))
    r, g, b = ImageColor.getrgb(box.get("color") or "#FFFFFF")[:3]
    a = round(255 * max(0.0, min(1.0, float(box.get("opacity", 1)))))
    overlay = Image.new("RGBA", im.size, (0, 0, 0, 0))
    ImageDraw.Draw(overlay).rectangle((x, y, x + w - 1, y + h - 1), fill=(r, g, b, a))
    im.paste(Image.alpha_composite(im.convert("RGBA"), overlay).convert("RGB"))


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
    align = box.get("align", "center")
    for i, line in enumerate(lines):
        baseline = top + i * lh + (lh - (ascent + descent)) / 2 + ascent
        lw = text_width(font, line)
        lx = x if align == "left" else (x + bw - lw if align == "right" else x + (bw - lw) / 2)
        draw.text((lx, baseline), line, font=font, fill=color, anchor="ls")


def load_background(template: dict) -> Image.Image:
    bg_path = template.get("background")
    if bg_path and (ROOT / bg_path).is_file():
        im = Image.open(ROOT / bg_path).convert("RGB")
        if im.size != (W, H):  # cover-crop to 9:16
            k = max(W / im.width, H / im.height)
            im = im.resize((round(im.width * k), round(im.height * k)), Image.LANCZOS)
            left, top = (im.width - W) // 2, (im.height - H) // 2
            im = im.crop((left, top, left + W, top + H))
        return im
    return Image.new("RGB", (W, H), (20, 20, 20))


def render(template: dict, data: dict) -> Image.Image:
    im = load_background(template)
    for box in template.get("boxes", []):
        if not visible(box, data):
            continue
        if box.get("kind") == "rect":
            draw_rect(im, box)
        else:
            draw_box(ImageDraw.Draw(im), box, data)
    return im


def render_jpeg(template: dict, data: dict, quality: int = 90) -> bytes:
    buf = io.BytesIO()
    render(template, data).save(buf, "JPEG", quality=quality, optimize=False, progressive=False)
    return buf.getvalue()


def load_template(kind: str) -> dict | None:
    """kind is e.g. "fulltime" (version A) or "fulltime-b" (version B)."""
    p = ROOT / "templates" / f"{kind}.json"
    if not p.is_file():
        return None
    return json.loads(p.read_text(encoding="utf-8"))
