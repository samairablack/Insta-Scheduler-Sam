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
  "motion": {"on": true, "seconds": 8, "zoom": "gentle", "text": true}
                     photo stories only: post a short video instead of an image. The photo
                     (or, without one, the background) slowly zooms in and drifts up; the
                     headline box(es) slide up and fade in at 0.3 s, the other text at 0.8 s.
                     zoom: "none", "gentle" (10%) or "strong" (20%). text: false keeps it still.
  "music": "music/goal.m4a"      stories only: a track for the story. Videos get it as their sound
                     (unless they have their own); a still picture becomes a video as long as
                     the track. If music/<name>-win.m4a exists, a win uses that one.
  "card": {...}      a social-post card (player Instagram posts): profile picture, name, tick,
                     handle and the post's text, in a rounded box that grows with the text.
                     Keys: x, w, bottom (where the card's bottom edge sits), pad, radius, fill,
                     border, border_width, avatar (picture size), name_size, handle_size,
                     text_size, min_text_size, max_lines, text_color, name_color, handle_color,
                     link_color (#hashtags and @mentions), tick (true/false), show_handle.
                     Data: author_name, author_handle, post_text, and _avatar (a picture).
Optional box keys:
  "kind": "logo", "logo": "arsenal" | "opponent"   a club logo, fitted inside the box
                   (data["_logos"], from club_logos.py; the club's name in a circle if there's none)
  "line_height"    share of the text size between lines (default 1.08)
  "shadow": {"color": "#5A5A5A", "x": 5, "y": 5}   hard shadow behind the text
  "stroke": 2      thicken the letters by this many pixels
  With a "video" background only (the box is always visible in a still image):
  "start": 4.3     the box fades in at this second
  "rise": 40       it also moves up this many pixels while fading in
  "dim": 0.35, "bright": [[0.5, 3], [8, 12]]
                   the box is faint (35%) except between these seconds, when it's at full strength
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
    "Poppins": "Poppins-Regular.ttf",
    "Gunner Grunge": "GunnerGrunge-Regular.ttf",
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
        total_h = len(lines) * size * float(box.get("line_height") or LINE_HEIGHT)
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
    if box.get("rotate"):  # tilted text (degrees, clockwise), turned around the middle of its box
        flat = Image.new("RGBA", im.size, (0, 0, 0, 0))
        draw_text(flat, {**box, "rotate": 0}, data)
        composite(im, flat.rotate(-float(box["rotate"]), Image.BICUBIC,
                                  center=(box["x"] + box["w"] / 2, box["y"] + box["h"] / 2)))
        return
    shadow = box.get("shadow")
    if shadow:
        draw_text(im, {**box, "shadow": None, "color": shadow.get("color") or "#000000",
                       "x": box["x"] + shadow.get("x", 4), "y": box["y"] + shadow.get("y", 4)}, data)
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
    lh = size * float(box.get("line_height") or LINE_HEIGHT)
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
        draw.text((lx, baseline), line, font=font, fill=color, anchor="ls", stroke_width=int(box.get("stroke") or 0))


# --------------------------------------------------------------------------- #
# Social-post card (player posts): emoji-aware text, round picture, tick
# --------------------------------------------------------------------------- #
EMOJI_FONT = FONT_DIR / "NotoColorEmoji.ttf"
_INVISIBLE = re.compile("[\u2063\u200b\u2060\u00ad]")


def _is_emoji_cp(c: str) -> bool:
    o = ord(c)
    return (0x1F000 <= o <= 0x1FAFF or 0x2600 <= o <= 0x27BF or 0x2300 <= o <= 0x23FF or 0x2B00 <= o <= 0x2BFF
            or o in (0x200D, 0xFE0F, 0x20E3, 0x00A9, 0x00AE, 0x203C, 0x2049, 0x2122, 0x2139, 0x3030, 0x303D)
            or 0xE0020 <= o <= 0xE007F or 0x2190 <= o <= 0x21FF)


def text_tokens(text: str) -> list[tuple[str, str]]:
    """[(kind, text)]: kind is 'word', 'space', 'emoji' or 'newline'. Emoji sequences stay whole."""
    text = _INVISIBLE.sub("", text or "")
    out: list[tuple[str, str]] = []
    i = 0
    while i < len(text):
        c = text[i]
        if c == "\n":
            out.append(("newline", c)); i += 1
        elif c.isspace():
            j = i
            while j < len(text) and text[j].isspace() and text[j] != "\n":
                j += 1
            out.append(("space", " ")); i = j
        elif _is_emoji_cp(c) and c not in "\u200d\ufe0f":
            j = i + 1
            while j < len(text) and (_is_emoji_cp(text[j]) and (text[j] in "\u200d\ufe0f\u20e3" or
                                     0x1F3FB <= ord(text[j]) <= 0x1F3FF or 0xE0020 <= ord(text[j]) <= 0xE007F
                                     or text[j - 1] == "\u200d" or (0x1F1E6 <= ord(c) <= 0x1F1FF and j == i + 1
                                                                    and 0x1F1E6 <= ord(text[j]) <= 0x1F1FF))):
                j += 1
            out.append(("emoji", text[i:j])); i = j
        else:
            j = i
            while j < len(text) and not text[j].isspace() and not (_is_emoji_cp(text[j]) and text[j] not in "\u200d\ufe0f"):
                j += 1
            out.append(("word", text[i:j])); i = j
    return out


@lru_cache(maxsize=512)
def emoji_image(seq: str, size: int) -> Image.Image | None:
    """A colour emoji at `size` pixels (None if the emoji font is missing)."""
    if not EMOJI_FONT.is_file():
        return None
    try:
        font = ImageFont.truetype(str(EMOJI_FONT), 109)  # a bitmap font: only this size exists
        im = Image.new("RGBA", (160, 160), (0, 0, 0, 0))
        ImageDraw.Draw(im).text((10, 10), seq, font=font, embedded_color=True)
        box = im.getbbox()
        if not box:
            return None
        im = im.crop(box)
        scale = size / max(im.width, im.height)
        return im.resize((max(1, round(im.width * scale)), max(1, round(im.height * scale))), Image.LANCZOS)
    except Exception:  # noqa: BLE001 - an emoji we can't draw is left out
        return None


def rich_lines(text: str, font, size: int, max_w: float) -> list[list[tuple[str, str]]]:
    """Word-wrap tokens to max_w. Emoji count as one character of width `size`."""
    space = font.getlength(" ")
    lines: list[list[tuple[str, str]]] = [[]]
    width = 0.0

    def tok_w(t):
        return size * 1.08 if t[0] == "emoji" else (space if t[0] == "space" else font.getlength(t[1]))
    for t in text_tokens(text):
        if t[0] == "newline":
            lines.append([]); width = 0.0; continue
        w = tok_w(t)
        if t[0] == "space":
            if lines[-1]:
                lines[-1].append(t); width += w
            continue
        if width + w > max_w and lines[-1]:
            while lines[-1] and lines[-1][-1][0] == "space":
                lines[-1].pop()
            lines.append([]); width = 0.0
        lines[-1].append(t); width += w
    while lines and not lines[-1]:
        lines.pop()
    return lines


def draw_rich_line(im: Image.Image, x: float, baseline: float, tokens, font, size: int, color, link_color) -> None:
    draw = ImageDraw.Draw(im)
    ascent, _ = font.getmetrics()
    for kind, t in tokens:
        if kind == "emoji":
            e = emoji_image(t, round(size * 0.95))
            if e is not None:
                im.paste(e, (round(x + size * 0.04), round(baseline - ascent * 0.9)), e)
            x += size * 1.08
        elif kind == "space":
            x += font.getlength(" ")
        else:
            c = link_color if link_color and (t.startswith("#") or t.startswith("@")) and len(t) > 1 else color
            draw.text((x, baseline), t, font=font, fill=c, anchor="ls")
            x += font.getlength(t)


def _smooth_mask(w: int, h: int, draw_fn, scale: int = 4) -> Image.Image:
    """An anti-aliased mask: drawn 4x larger, then scaled down (small shapes only)."""
    big = Image.new("L", (w * scale, h * scale), 0)
    draw_fn(ImageDraw.Draw(big), scale)
    return big.resize((w, h), Image.LANCZOS)


def draw_tick(im: Image.Image, x: float, y: float, d: int, color="#1D9BF0") -> None:
    """A round blue tick, d pixels across, top-left at (x, y)."""
    def shape(dr, s):
        dr.ellipse((0, 0, d * s - 1, d * s - 1), fill=255)
    mask = _smooth_mask(d, d, shape)
    im.paste(Image.new("RGB", (d, d), ImageColor.getrgb(color)), (round(x), round(y)), mask)
    def check(dr, s):
        pts = [(0.28 * d * s, 0.52 * d * s), (0.44 * d * s, 0.68 * d * s), (0.73 * d * s, 0.34 * d * s)]
        dr.line(pts, fill=255, width=max(2, round(0.11 * d * s)), joint="curve")
    m2 = _smooth_mask(d, d, check)
    im.paste(Image.new("RGB", (d, d), (255, 255, 255)), (round(x), round(y)), m2)


def round_picture(pic: Image.Image | None, d: int, fallback_text: str = "") -> tuple[Image.Image, Image.Image]:
    """(picture, round mask) d pixels across; initials on grey if there's no picture."""
    if pic is not None:
        img = cover(pic.convert("RGB"), d, d)
    else:
        img = Image.new("RGB", (d, d), (200, 200, 205))
        initials = "".join(w[0] for w in fallback_text.split()[:2]).upper()
        if initials:
            f = get_font("Inter", 700, round(d * 0.4))
            ImageDraw.Draw(img).text((d / 2, d / 2), initials, font=f, fill=(90, 90, 100), anchor="mm")
    mask = _smooth_mask(d, d, lambda dr, s: dr.ellipse((0, 0, d * s - 1, d * s - 1), fill=255))
    return img, mask


def card_layout(card: dict, data: dict) -> dict:
    """Sizes and positions of the post card for this text (shared with the dashboard preview)."""
    pad = int(card.get("pad", 36))
    w = int(card.get("w", 960))
    av = int(card.get("avatar", 104))
    text_w = w - 2 * pad
    size = int(card.get("text_size", 46))
    min_size = int(card.get("min_text_size", 30))
    max_lines = int(card.get("max_lines", 7))
    while True:
        font = get_font(card.get("text_font") or "Inter", int(card.get("text_weight", 400)), size)
        lines = rich_lines(data.get("post_text", ""), font, size, text_w)
        if len(lines) <= max_lines or size <= min_size:
            break
        size -= 2
    lh = round(size * 1.28)
    head = max(av, int(card.get("name_size", 44)) + (int(card.get("handle_size", 34)) + 6
               if card.get("show_handle", True) and data.get("author_handle") else 0))
    gap = round(pad * 0.6)
    h = pad + head + (gap + lh * len(lines) if lines else 0) + pad - round(lh - size) // 2
    return {"pad": pad, "w": w, "h": h, "av": av, "font": font, "size": size, "lines": lines, "lh": lh,
            "head": head, "gap": gap}


def draw_card(im: Image.Image, card: dict, data: dict) -> None:
    L = card_layout(card, data)
    x = int(card.get("x", 60))
    bottom = int(card.get("bottom", 1560))
    y = max(40, bottom - L["h"])
    w, h, pad = L["w"], L["h"], L["pad"]
    bw = int(card.get("border_width", 10))
    radius = int(card.get("radius", 14))
    # box: border colour, then the fill inset by the border width (anti-aliased corners)
    def outer(dr, s):
        dr.rounded_rectangle((0, 0, (w + 2 * bw) * s - 1, (h + 2 * bw) * s - 1), radius=(radius + bw) * s, fill=255)
    def inner(dr, s):
        dr.rounded_rectangle((bw * s, bw * s, (w + bw) * s - 1, (h + bw) * s - 1), radius=radius * s, fill=255)
    if bw > 0:
        im.paste(Image.new("RGB", (w + 2 * bw, h + 2 * bw), ImageColor.getrgb(card.get("border") or "#FFDE59")),
                 (x - bw, y - bw), _smooth_mask(w + 2 * bw, h + 2 * bw, outer, 2))
    im.paste(Image.new("RGB", (w + 2 * bw, h + 2 * bw), ImageColor.getrgb(card.get("fill") or "#FFFFFF")),
             (x - bw, y - bw), _smooth_mask(w + 2 * bw, h + 2 * bw, inner, 2))
    # picture, name, tick, handle
    av = L["av"]
    pic, mask = round_picture(data.get("_avatar"), av, data.get("author_name", ""))
    im.paste(pic, (x + pad, y + pad), mask)
    tx = x + pad + av + round(pad * 0.55)
    name_size, handle_size = int(card.get("name_size", 44)), int(card.get("handle_size", 34))
    show_handle = card.get("show_handle", True) and data.get("author_handle")
    nf = get_font(card.get("name_font") or "Inter", 700, name_size)
    block = name_size + (handle_size + 6 if show_handle else 0)
    top = y + pad + (L["head"] - block) / 2
    draw = ImageDraw.Draw(im)
    name = data.get("author_name", "")
    draw.text((tx, top + name_size * 0.85), name, font=nf, fill=card.get("name_color") or "#111111", anchor="ls")
    if card.get("tick", True) and name:
        d = round(name_size * 0.82)
        draw_tick(im, tx + nf.getlength(name) + name_size * 0.22, top + name_size * 0.85 - d * 0.92, d,
                  card.get("tick_color") or "#1D9BF0")
    if show_handle:
        hf = get_font(card.get("handle_font") or "Inter", 400, handle_size)
        draw.text((tx, top + name_size + 6 + handle_size * 0.85), "@" + data["author_handle"].lstrip("@"), font=hf,
                  fill=card.get("handle_color") or "#6B7280", anchor="ls")
    # the post's text
    font, size, lh = L["font"], L["size"], L["lh"]
    ascent, descent = font.getmetrics()
    ty = y + pad + L["head"] + L["gap"]
    color = card.get("text_color") or "#111111"
    link = card.get("link_color") or "#1D9BF0"
    for i, line in enumerate(L["lines"]):
        baseline = ty + i * lh + (lh - (ascent + descent)) / 2 + ascent
        draw_rich_line(im, x + pad, baseline, line, font, size, color, link)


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


def has_logos(template: dict) -> bool:
    return any(b.get("kind") == "logo" for b in template.get("boxes", []))


def draw_logo(im: Image.Image, box: dict, data: dict) -> None:
    """A club logo fitted inside its box; the club's name in a white circle if there's no logo."""
    x, y, w, h = (int(box[k]) for k in ("x", "y", "w", "h"))
    ours = box.get("logo") == "arsenal"
    logo = (data.get("_logos") or {}).get("arsenal" if ours else "opponent")
    layer = Image.new("RGBA", im.size, (0, 0, 0, 0))
    if logo is not None:
        bounds = logo.getchannel("A").getbbox()
        logo = logo.crop(bounds) if bounds else logo
        k = min(w / logo.width, h / logo.height)
        logo = logo.resize((max(1, round(logo.width * k)), max(1, round(logo.height * k))), Image.LANCZOS)
        layer.paste(logo, (x + (w - logo.width) // 2, y + (h - logo.height) // 2))
        composite(im, layer)
        return
    d = min(w, h)
    cx, cy = x + (w - d) // 2, y + (h - d) // 2
    disc = _smooth_mask(d, d, lambda dr, s: dr.ellipse((0, 0, d * s - 1, d * s - 1), fill=255), 2)
    layer.paste(Image.new("RGBA", (d, d), (255, 255, 255, 255)), (cx, cy), disc)
    composite(im, layer)
    name = "Arsenal" if ours else (data.get("opponent") or "")
    draw_text(im, {"text": "{n}", "x": cx + d * 0.13, "y": cy + d * 0.2, "w": d * 0.74, "h": d * 0.6, "font": "Bebas Neue",
                   "size": round(d * 0.3), "line_height": 0.9, "color": "#C8282B", "wrap": True, "upper": True}, {"n": name})


def draw_any(im: Image.Image, box: dict, data: dict) -> None:
    if box.get("kind") == "rect":
        draw_rect(im, box)
    elif box.get("kind") == "logo":
        draw_logo(im, box, data)
    else:
        draw_text(im, box, data)


def is_timed(box: dict) -> bool:
    return bool(box.get("start") or box.get("bright"))


def timed_layers(template: dict, data: dict) -> list[dict]:
    """For video backgrounds: the boxes that fade in or out, as {image, x, y, start, end, rise}."""
    out = []
    for box in template.get("boxes", []):
        if not is_timed(box) or not visible(box, data):
            continue
        im = Image.new("RGBA", size_of(template), (0, 0, 0, 0))
        draw_any(im, box, data)
        bounds = im.getchannel("A").getbbox()
        if not bounds:
            continue
        im, at = im.crop(bounds), {"x": bounds[0], "y": bounds[1]}
        start, windows = float(box.get("start") or 0), box.get("bright")
        if not windows:
            out.append({"image": im, **at, "start": start, "end": None, "rise": int(box.get("rise") or 0)})
            continue
        dim = max(0.0, min(1.0, float(box.get("dim", 0.35))))
        faint = im.copy()
        faint.putalpha(im.getchannel("A").point(lambda v: round(v * dim)))
        out.append({"image": faint, **at, "start": start, "end": None, "rise": 0})
        out += [{"image": im, **at, "start": float(a), "end": float(b), "rise": 0} for a, b in windows]
    return out


def render(template: dict, data: dict, photo: Image.Image | None = None, transparent: bool = False,
           timed: bool = True) -> Image.Image:
    """The story image. transparent=True: everything except the background, on a clear
    canvas (the layer laid over a video background). timed=False leaves out boxes that
    fade in or out (timed_layers)."""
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
    if template.get("card") and not transparent:
        draw_card(im, template["card"], data)
    for box in template.get("boxes", []):
        if visible(box, data) and (timed or not is_timed(box)):
            draw_any(im, box, data)
    return im


def has_video(template: dict) -> bool:
    v = template.get("video")
    return bool(v) and not template.get("photo") and (ROOT / v).is_file()


MOTION_ZOOM = {"none": 0.0, "gentle": 0.10, "strong": 0.20}
MOTION_FPS = 30


def has_motion(template: dict) -> bool:
    m = template.get("motion") or {}
    return bool(m.get("on")) and bool(template.get("photo"))


def motion_layers(template: dict, data: dict, photo: Image.Image | None) -> dict:
    """The pieces of a motion story: background, moving picture (+ where it goes), the still
    layer on top (wash, fade, frame, bars), and the two text layers that animate in."""
    w, h = size_of(template)
    area = photo_area(template)
    base = load_background(template, None)  # the design without the photo
    target = area or {"x": 0, "y": 0, "w": w, "h": h}
    if photo is not None:
        picture = cover(photo, target["w"], target["h"])
    else:
        # no photo: the part of the background in the photo window moves; the rest stays still
        picture = base.crop((target["x"], target["y"], target["x"] + target["w"], target["y"] + target["h"]))
    still = Image.new("RGBA", (w, h), (0, 0, 0, 0))
    wash = template.get("wash") or {}
    if float(wash.get("opacity") or 0) > 0:
        draw_rect(still, {**target, "color": wash.get("color") or "#FFFFFF", "opacity": wash.get("opacity")})
    draw_fade(still, template)
    draw_overlay(still, template)
    first = Image.new("RGBA", (w, h), (0, 0, 0, 0))   # the headline
    second = Image.new("RGBA", (w, h), (0, 0, 0, 0))  # everything else that's text
    animate = (template.get("motion") or {}).get("text", True)
    for box in template.get("boxes", []):
        if not visible(box, data):
            continue
        if box.get("kind") == "rect":
            draw_rect(still, box)
        elif not animate:
            draw_text(still, box, data)
        else:
            draw_text(first if "{headline}" in (box.get("text") or "") else second, box, data)
    return {"base": base, "picture": picture, "target": target, "still": still, "first": first, "second": second}


def render_motion(template: dict, data: dict, photo: Image.Image | None = None) -> bytes:
    """MP4 story from a photo template (see "motion" above): H.264, 30 fps, silent."""
    import subprocess
    import tempfile
    m = template.get("motion") or {}
    seconds = max(3.0, min(15.0, float(m.get("seconds") or 8)))
    zoom = MOTION_ZOOM.get(str(m.get("zoom") or "gentle"), 0.10)
    frames = round(seconds * MOTION_FPS)
    L = motion_layers(template, data, photo)
    t = L["target"]
    with tempfile.TemporaryDirectory() as tmp:
        tmp = Path(tmp)
        # the moving picture at 3x size, so the slow zoom stays smooth
        L["picture"].convert("RGB").resize((t["w"] * 3, t["h"] * 3), Image.LANCZOS).save(tmp / "picture.png")
        L["base"].convert("RGB").save(tmp / "base.png")
        for k in ("still", "first", "second"):
            L[k].save(tmp / f"{k}.png")
        out = tmp / "story.mp4"
        n = frames - 1
        z = f"1+{zoom}*on/{n}"
        # centred, drifting from the middle towards the upper part of the picture (faces)
        y = f"(ih-ih/zoom)*(0.5-0.2*on/{n})"
        still_in = ["-loop", "1", "-framerate", str(MOTION_FPS), "-t", f"{seconds}"]
        cmd = [ffmpeg_exe(), "-y", "-loglevel", "error",
               *still_in, "-i", str(tmp / "base.png"),
               "-i", str(tmp / "picture.png"),
               *still_in, "-i", str(tmp / "still.png"),
               *still_in, "-i", str(tmp / "first.png"),
               *still_in, "-i", str(tmp / "second.png"),
               "-filter_complex",
               f"[1:v]zoompan=z='{z}':x='(iw-iw/zoom)/2':y='{y}':d={frames}:s={t['w']}x{t['h']}:fps={MOTION_FPS},"
               f"setsar=1[pic];"
               f"[0:v][pic]overlay={t['x']}:{t['y']}:shortest=1[a];"
               f"[a][2:v]overlay=0:0[b];"
               f"[3:v]format=rgba,fade=t=in:st=0.3:d=0.6:alpha=1[t1];"
               f"[b][t1]overlay=x=0:y='if(lt(t,0.9),60*(0.9-max(t,0.3))/0.6,0)':eval=frame[c];"
               f"[4:v]format=rgba,fade=t=in:st=0.8:d=0.6:alpha=1[t2];"
               f"[c][t2]overlay=0:0,format=yuv420p[v]",
               "-map", "[v]", "-t", f"{seconds}", "-r", str(MOTION_FPS),
               "-c:v", "libx264", "-preset", "veryfast", "-crf", "20", "-profile:v", "high", "-level", "4.1",
               "-movflags", "+faststart", str(out)]
        res = subprocess.run(cmd, capture_output=True, text=True)
        if res.returncode != 0 or not out.is_file():
            raise RuntimeError(f"Couldn't make the motion story: {(res.stderr or '').strip()[-300:]}")
        return out.read_bytes()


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
        render(template, data, transparent=True, timed=False).save(layer, "PNG")
        inputs, steps, last = [], [], "[s]"
        for i, t in enumerate(timed_layers(template, data)):
            p = Path(tmp) / f"timed{i}.png"
            t["image"].save(p, "PNG")
            inputs += ["-loop", "1", "-framerate", "30", "-i", str(p)]
            fade, a = 0.5, t["start"]
            chain = f"format=rgba,fade=t=in:st={a}:d={fade}:alpha=1"
            if t["end"] is not None:
                chain += f",fade=t=out:st={max(a + fade, t['end'] - fade)}:d={fade}:alpha=1"
            y = f"{t['y']}+{t['rise']}*(1-clip((t-{a})/{fade},0,1))" if t["rise"] else str(t["y"])
            steps.append(f"[{i + 2}:v]{chain}[t{i}];{last}[t{i}]overlay=x={t['x']}:y='{y}':shortest=1[o{i}]")
            last = f"[o{i}]"
        cmd = [ffmpeg_exe(), "-y", "-loglevel", "error", "-i", str(ROOT / template["video"]), "-i", str(layer), *inputs,
               "-filter_complex",
               f"[0:v]scale={w}:{h}:force_original_aspect_ratio=increase,crop={w}:{h},fps=30,setsar=1[bg];"
               f"[bg][1:v]overlay=0:0:format=auto[s];" + "".join(s + ";" for s in steps) + f"{last}format=yuv420p[v]",
               "-map", "[v]", "-map", "0:a?", "-t", str(max_seconds),
               "-c:v", "libx264", "-preset", "veryfast", "-crf", "21", "-profile:v", "high", "-level", "4.1",
               "-c:a", "aac", "-b:a", "128k", "-ar", "48000", "-movflags", "+faststart", str(out)]
        res = subprocess.run(cmd, capture_output=True, text=True)
        if res.returncode != 0 or not out.is_file():
            raise RuntimeError(f"Couldn't make the video story: {(res.stderr or '').strip()[-300:]}")
        return out.read_bytes()


# --------------------------------------------------------------------------- #
# Music. Everything here falls back to the silent story: a story never fails because of its music.
# --------------------------------------------------------------------------- #
def music_for(template: dict, data: dict) -> Path | None:
    name = str(template.get("music") or "")
    path = ROOT / name
    if not name or not path.is_file():
        return None
    win = path.with_name(f"{path.stem}-win{path.suffix}")
    return win if data.get("result") == "WIN" and win.is_file() else path


def media_info(path: Path) -> tuple[float, bool]:
    """(length in seconds, has sound)"""
    import subprocess
    err = subprocess.run([ffmpeg_exe(), "-hide_banner", "-i", str(path)], capture_output=True, text=True).stderr or ""
    m = re.search(r"Duration: (\d+):(\d+):([\d.]+)", err)
    return (int(m[1]) * 3600 + int(m[2]) * 60 + float(m[3]) if m else 0.0), "Audio:" in err


def add_music(video: bytes, track: Path) -> bytes:
    """The video with the track as its sound (repeated or cut to fit), or unchanged if it already
    has sound or something goes wrong."""
    import subprocess
    import tempfile
    try:
        with tempfile.TemporaryDirectory() as tmp:
            src, out = Path(tmp) / "in.mp4", Path(tmp) / "out.mp4"
            src.write_bytes(video)
            seconds, sound = media_info(src)
            if sound or seconds < 1:
                return video
            fade = 0.15 if abs(seconds - media_info(track)[0]) < 0.4 else 0.8
            res = subprocess.run([ffmpeg_exe(), "-y", "-loglevel", "error", "-i", str(src), "-stream_loop", "-1", "-i", str(track),
                                  "-map", "0:v:0", "-map", "1:a:0", "-c:v", "copy", "-af", f"afade=t=out:st={seconds - fade:.3f}:d={fade}",
                                  "-c:a", "aac", "-b:a", "160k", "-ar", "48000", "-ac", "2", "-t", f"{seconds:.3f}",
                                  "-movflags", "+faststart", str(out)], capture_output=True, timeout=120)
            return out.read_bytes() if res.returncode == 0 and out.is_file() else video
    except (OSError, RuntimeError, subprocess.SubprocessError):
        return video


def still_with_music(jpeg: bytes, track: Path) -> bytes | None:
    """A still picture as a video with the track, as long as the track. None if it can't be made."""
    import subprocess
    import tempfile
    try:
        with tempfile.TemporaryDirectory() as tmp:
            pic, out = Path(tmp) / "in.jpg", Path(tmp) / "out.mp4"
            pic.write_bytes(jpeg)
            seconds = max(3.0, min(59.0, media_info(track)[0]))
            res = subprocess.run([ffmpeg_exe(), "-y", "-loglevel", "error", "-loop", "1", "-framerate", "30", "-i", str(pic), "-i", str(track),
                                  "-map", "0:v:0", "-map", "1:a:0", "-vf", "format=yuv420p", "-c:v", "libx264", "-preset", "veryfast",
                                  "-tune", "stillimage", "-crf", "16", "-profile:v", "high", "-level", "4.1",
                                  "-c:a", "aac", "-b:a", "160k", "-ar", "48000", "-ac", "2", "-t", f"{seconds:.3f}",
                                  "-movflags", "+faststart", str(out)], capture_output=True, timeout=180)
            return out.read_bytes() if res.returncode == 0 and out.is_file() else None
    except (OSError, RuntimeError, subprocess.SubprocessError):
        return None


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
