#!/usr/bin/env python3
"""
Club logos for the opponent preview story.

For each club the first of these that works is used:
  1. a picture you uploaded to logos/, named after the club: logos/crystal-palace.png
     (PNG with a transparent background, ideally 600 px or larger; .webp and .jpg also work)
  2. the logo football-data.org sends with the match (men's league and Champions League)
  3. football-data.org's team lists, matched by name (women's and cup matches: the women's
     teams use their club's logo). Only an exact or unambiguous match counts, so a wrong
     club's logo is never shown.
If none works the story shows the club's name in a white circle instead.
"""
from __future__ import annotations

import io
import re
import unicodedata
from pathlib import Path

import requests
from PIL import Image

LOGO_DIR = Path(__file__).resolve().parent.parent / "logos"
EXTENSIONS = (".png", ".webp", ".jpg", ".jpeg")
ARSENAL_LOGO = "https://crests.football-data.org/57.png"
ENGLAND = ("PL", "ELC")
EUROPE = ("CL", "FL1", "PD", "BL1", "SA")
_DROP = {"fc", "afc", "cf", "wfc", "women", "womens", "ladies", "and", "the"}
_ALIASES = {
    "man-utd": "manchester-united", "man-united": "manchester-united", "man-city": "manchester-city",
    "spurs": "tottenham-hotspur", "tottenham": "tottenham-hotspur", "wolves": "wolverhampton-wanderers",
    "psg": "paris-saint-germain", "paris-sg": "paris-saint-germain", "inter": "internazionale-milano",
    "inter-milan": "internazionale-milano", "internazionale": "internazionale-milano",
}
_teams: dict[str, list[dict]] = {}   # competition code -> its teams (kept for this run)


def key(name: str) -> str:
    """'Brighton & Hove Albion Women' -> 'brighton-hove-albion' (also how files are named)."""
    s = unicodedata.normalize("NFKD", name or "").encode("ascii", "ignore").decode().lower().replace("'", "")
    k = "-".join(w for w in re.findall(r"[a-z0-9]+", s) if w not in _DROP)
    return _ALIASES.get(k, k)


def uploaded(names: list[str]) -> Path | None:
    want = {key(n) for n in names if key(n)}
    if LOGO_DIR.is_dir():
        for p in sorted(LOGO_DIR.iterdir()):
            if p.suffix.lower() in EXTENSIONS and key(p.stem) in want:
                return p
    return None


def download(url: str) -> Image.Image | None:
    if not (url or "").startswith("https://"):
        return None
    url = re.sub(r"\.svg$", ".png", url)  # the same logos exist as PNGs, which can be drawn
    try:
        r = requests.get(url, timeout=20)
        if r.status_code != 200:
            return None
        return Image.open(io.BytesIO(r.content)).convert("RGBA")
    except (requests.RequestException, OSError, ValueError):
        return None


def _names_of(t: dict) -> set[str]:
    return {key(t.get("name") or ""), key(t.get("shortName") or "")} - {""}


def look_up(names: list[str], fd_get) -> str:
    """The logo address of the club with this name, or ''. fd_get reads football-data.org."""
    want = {key(n) for n in names} - {""}
    if not want or not fd_get:
        return ""

    def teams(code: str) -> list[dict]:
        if code not in _teams:
            _teams[code] = fd_get(f"/competitions/{code}/teams").get("teams") or []
        return _teams[code]

    for codes in (ENGLAND, EUROPE):
        for code in codes:
            for t in teams(code):
                if want & _names_of(t):
                    return t.get("crest") or ""
        # "Brighton" for "Brighton & Hove Albion": every word must match, and only one club may fit
        close = {t.get("id"): t for code in codes for t in teams(code)
                 if any(set(w.split("-")) <= set(n.split("-")) for w in want for n in _names_of(t))}
        if len(close) == 1:
            return next(iter(close.values())).get("crest") or ""
        if close:
            return ""
    return ""


def find(names: list[str], crest: str = "", fd_get=None) -> tuple[Image.Image | None, str]:
    """(logo or None, where it came from). Never raises: a missing logo only changes the design."""
    p = uploaded(names)
    if p:
        try:
            return Image.open(p).convert("RGBA"), f"logos/{p.name}"
        except OSError as e:
            print(f"   couldn't read logos/{p.name} ({e})", flush=True)
    im = download(crest)
    if im:
        return im, "football-data.org"
    try:
        im = download(look_up(names, fd_get))
    except Exception as e:  # noqa: BLE001 - e.g. the free plan's limit; the name is shown instead
        print(f"   couldn't look up the logo ({e})", flush=True)
        im = None
    return (im, "football-data.org") if im else (None, "")


def for_match(data: dict, fd_get=None) -> dict:
    """{"arsenal": picture, "opponent": picture} for a match story (None where there's no logo)."""
    ours, _ = find(["Arsenal"], data.get("arsenal_crest") or ARSENAL_LOGO)
    names = [data.get("opponent") or "", data.get("opponent_full") or ""]
    theirs, _ = find(names, data.get("opponent_crest") or "", fd_get)
    if theirs is None:
        print(f"   no logo found for {names[0]}; showing the name. To add one, upload logos/{key(names[1] or names[0])}.png",
              flush=True)
    return {"arsenal": ours, "opponent": theirs}
