"""
Crop a photo to a slide so that the player's face stays in the picture.

Faces are found with OpenCV's built-in detector, which only says where a face is, never whose it
is. If OpenCV isn't installed or finds no face, the crop keeps the upper part of the photo, because
that's where heads usually are.
"""
from __future__ import annotations

from PIL import Image

# Where a face should sit on the slide, and the part of it not covered by the frame's red strip
# (right) or the fixture lines (bottom), as shares of the slide's width and height
FOCUS = (0.44, 0.34)
CLEAR = (0.0, 0.0, 0.88, 0.70)
MIN_FACE = 0.06          # smaller than this share of the slide's width: a face in the crowd
_detectors = None


def _load():
    global _detectors
    if _detectors is None:
        try:
            import cv2
            _detectors = [cv2.CascadeClassifier(cv2.data.haarcascades + f) for f in
                          ("haarcascade_frontalface_alt2.xml", "haarcascade_profileface.xml")]
        except Exception:  # noqa: BLE001 - optional: without it the crop just favours the top
            _detectors = []
    return _detectors


def faces(im: Image.Image) -> list[tuple[float, float, float, float]]:
    """(x, y, w, h) of each face in the photo's own pixels, largest first."""
    detectors = _load()
    if not detectors:
        return []
    import cv2
    import numpy as np
    k = min(1.0, 1100 / max(im.size))
    small = im.convert("L").resize((max(1, round(im.width * k)), max(1, round(im.height * k))))
    grey = cv2.equalizeHist(np.asarray(small))
    least = max(24, round(min(small.size) * 0.05))
    found = []
    for i, d in enumerate(detectors):
        for flip in ((False,) if i == 0 else (False, True)):  # the profile detector only knows one side
            g = grey[:, ::-1].copy() if flip else grey
            for x, y, w, h in d.detectMultiScale(g, 1.08, 6, minSize=(least, least)):
                x = small.width - x - w if flip else x
                found.append((x / k, y / k, w / k, h / k))
    out = []
    for f in sorted(found, key=lambda f: -f[2]):
        cx, cy = f[0] + f[2] / 2, f[1] + f[3] / 2
        if not any(o[0] <= cx <= o[0] + o[2] and o[1] <= cy <= o[1] + o[3] for o in out):
            out.append(f)
    return out


def crop(im: Image.Image, w: int, h: int) -> tuple[Image.Image, bool]:
    """(the photo at exactly w x h, whether a player's face is clearly visible)."""
    im = im.convert("RGB")
    k = max(w / im.width, h / im.height)
    sw, sh = max(w, round(im.width * k)), max(h, round(im.height * k))
    found = [tuple(v * k for v in f) for f in faces(im)]
    found = [f for f in found if f[2] >= MIN_FACE * w]
    main = [f for f in found if f[2] >= 0.6 * found[0][2]] if found else []
    # keep a group together if it fits in the clear part of the slide; otherwise the biggest face
    if main and max(f[0] + f[2] for f in main) - min(f[0] for f in main) > (CLEAR[2] - CLEAR[0]) * w:
        main = main[:1]
    if main:
        cx = (min(f[0] for f in main) + max(f[0] + f[2] for f in main)) / 2
        cy = (min(f[1] for f in main) + max(f[1] + f[3] for f in main)) / 2
        left, top = cx - FOCUS[0] * w, cy - FOCUS[1] * h
    else:
        left, top = (sw - w) / 2, (sh - h) * 0.2
    left, top = round(max(0, min(sw - w, left))), round(max(0, min(sh - h, top)))
    out = im.resize((sw, sh), Image.LANCZOS).crop((left, top, left + w, top + h))
    x, y, fw, fh = main[0] if main else (0, 0, 0, 0)
    clear = bool(main) and (x - left >= CLEAR[0] * w and x + fw - left <= CLEAR[2] * w
                            and y - top >= CLEAR[1] * h and y + fh - top <= CLEAR[3] * h)
    return out, clear
