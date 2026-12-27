#!/usr/bin/env python3
"""
Weekly "Fixtures this week" feed post.

Every Monday at 9:00 AM UK time (change with FEED_WEEKDAY / FEED_TIME) it posts one
carousel to the Instagram feed: a men's slide and a women's slide, each listing that
team's matches from Monday to Sunday, e.g. "DEC 16: INTER WOMEN (A)". A team with no
matches that week gets no slide; with only one slide it's a normal single-image post.

Each slide is drawn from its template (templates/feed-men.json, feed-women.json):
an Arsenal training or player photo from arsenal.com (never a match photo, which would
show another opponent), cropped to keep the face in view, a light wash over it, your frame (a transparent PNG) and the live text. Fixtures come from arsenal.com's
match data (football-data.org is the back-up for the men's team).

The caption and the short team names live in settings.json (edited in the dashboard).
feed_state.json records what was posted so nothing posts twice.

Usage:
    python scripts/feed_posts.py                # normal run (does nothing unless it's time)
    python scripts/feed_posts.py --test         # make this week's images and print their links
    python scripts/feed_posts.py --test --next  # ... for next week
    python scripts/feed_posts.py --test --post  # also publish it for real

Environment variables (besides the Instagram/GitHub ones the other scripts use):
    FEED_WEEKDAY   day to post, 0 = Monday ... 6 = Sunday (default 0)
    FEED_TIME      UK time to post, HH:MM (default 09:00)
    FEED_PHOTOS    "club" (default): each slide uses a training or player photo from arsenal.com; "off": each slide uses the photo set in its template
"""
from __future__ import annotations

import io
import json
import os
import re
import sys
import time
from datetime import date, datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

import requests

sys.path.insert(0, str(Path(__file__).resolve().parent))
import arsenal_api  # noqa: E402
import auto_stories as auto  # noqa: E402  (image hosting, football-data.org helpers)
import insights  # noqa: E402  (settings.json)
import photo_crop  # noqa: E402  (keeps faces in the picture)
import post_stories as ig  # noqa: E402
import render  # noqa: E402
import webpage_news  # noqa: E402

ROOT = Path(__file__).resolve().parent.parent
STATE_FILE = ROOT / "feed_state.json"
UK = ZoneInfo("Europe/London")
SLIDES = (("men", "feed-men"), ("women", "feed-women"))
FEED_WEEKDAY = int(os.environ.get("FEED_WEEKDAY") or 0)
FEED_TIME = (os.environ.get("FEED_TIME") or "09:00").strip()
PHOTOS = (os.environ.get("FEED_PHOTOS") or "club").strip().lower()
# Photo sizes to try, in order, until one shows a face (portrait ones crop best to 4:5)
RENDITIONS = ("portrait_large", "portrait", "large_9_16", "xxl_landscape", "landscape_1920_1080", "xl_landscape")
MAX_ATTEMPTS = 3
MAX_LINES = 4
SKIP_STATUS = ("POSTPONED", "CANCELLED", "SUSPENDED")

DEFAULT_CAPTION = "Fixtures this week 🔴⚪\n\n{fixture_text}\n\n#Arsenal #COYG #ArsenalWomen"
# arsenal.com uses official club names; these are shortened for the slide (editable in the dashboard)
DEFAULT_NAMES = {
    "Internazionale": "Inter", "Tottenham Hotspur": "Tottenham", "Manchester United": "Man United",
    "Manchester City": "Man City", "Brighton & Hove Albion": "Brighton", "Wolverhampton Wanderers": "Wolves",
    "Newcastle United": "Newcastle", "West Ham United": "West Ham", "Nottingham Forest": "Nottm Forest",
    "Paris Saint-Germain": "PSG", "Bayern München": "Bayern Munich", "Real Madrid CF": "Real Madrid",
    "London City Lionesses": "London City", "Leicester City": "Leicester", "Charlton Athletic": "Charlton",
}
# Words in image file names that mean a designed graphic rather than a photo
GRAPHIC_WORDS = re.compile(r"fixture|graphic|16x9|9x16|1x1|lineup|line-up|teamnews|team-news|matchday|crest|logo|"
                           r"badge|kit-|poster|ticket|sponsor|wallpaper|template|stats|score|result|motm|vote|"
                           r"quiz|predict|banner|promo|countdown|calendar|map|icon|placeholder", re.I)


# Which articles have a suitable photo, judged by headline (and tags)
MAX_PHOTO_TRIES = 8
TRAINING = re.compile(r"\btrain(?:ing|s|ed)?\b|\bcolney\b|\bput through (?:their|its) paces\b", re.I)
GALLERY_WORDS = re.compile(r"\bgaller(?:y|ies)\b|\b(?:shots|snaps|photos|pictures|images|pics)\b", re.I)
NOT_TRAINING = re.compile(r"\btraining (?:wear|kit|top|range|collection|jacket)\b|\bshop\b|\bopen training tickets?\b|\bcoaching\b", re.I)
PLAYER_PIECE = re.compile(r"\bsigns\b|\bcontract\b|\bnew deal\b|\bsit[- ]down\b|\binterview\b|\blong read\b", re.I)
MATCH_WORDS = re.compile(
    r"\d\s?[-–]\s?\d|\breport\b|\bhighlights\b|\bfull[- ]match\b|\breplay\b|\breact(?:s|ion)?\b|\breflects?\b|\bpreview\b|"
    r"\bwins?\b(?! (?:award|player))|\bvictory\b|\bdefeat\b|\bbeat(?:ing)?\b|\bdraw(?:n)?\b|\bgoals?\b|\bteam news\b|\bbench cam\b|\baccess all areas\b|"
    r"\bsupporters?\b|\bfans?\b|\btickets?\b|\bfpl\b|\bquiz\b|\bvault\b|\banalysed\b|\bhow to watch\b|\bpress conference\b|"
    r"\bpodcast\b|\bpost-|\bu(?:18|21)s?\b", re.I)


def log(msg: str) -> None:
    print(msg, flush=True)


def now_uk() -> datetime:
    return datetime.now(UK)


# --------------------------------------------------------------------------- #
# State and settings
# --------------------------------------------------------------------------- #
def load_state() -> dict:
    try:
        s = json.loads(STATE_FILE.read_text(encoding="utf-8") or "{}")
    except (FileNotFoundError, json.JSONDecodeError):
        s = {}
    s.setdefault("weeks", {})
    s.setdefault("posts", [])
    return s


def save_state(s: dict) -> None:
    keep = sorted(s["weeks"])[-12:]
    s["weeks"] = {k: s["weeks"][k] for k in keep}
    s["posts"] = s["posts"][-40:]
    STATE_FILE.write_text(json.dumps(s, indent=2, sort_keys=True, ensure_ascii=False) + "\n", encoding="utf-8")


def recent_photos(s: dict) -> set[str]:
    """Photos used in the last weeks' posts, so they aren't repeated."""
    return {p for w in s["weeks"].values() for p in w.get("photos") or []}


def feed_settings() -> tuple[str, dict]:
    st = insights.load_settings()
    caption = st.get("feed_caption") or DEFAULT_CAPTION
    names = dict(DEFAULT_NAMES)
    names.update({k: v for k, v in (st.get("feed_names") or {}).items() if k and v})
    return caption, names


# --------------------------------------------------------------------------- #
# Fixtures
# --------------------------------------------------------------------------- #
def week_of(day: date) -> tuple[date, date]:
    monday = day - timedelta(days=day.weekday())
    return monday, monday + timedelta(days=6)


def week_matches(team: str, monday: date, sunday: date) -> list[dict]:
    """The team's matches that week, oldest first (arsenal.com; football-data.org as men's back-up)."""
    try:
        ms = arsenal_api.fetch_fixtures(team, monday, sunday, auto.TEAM_ID)
    except arsenal_api.ClubError as e:
        if team != "men" or not auto.FD_TOKEN:
            raise
        log(f"⚠️  {e}; using football-data.org for the men's fixtures")
        data = auto.fd_get(f"/teams/{auto.TEAM_ID}/matches",
                           {"dateFrom": monday.isoformat(), "dateTo": sunday.isoformat()})
        ms = data.get("matches", [])
    return [m for m in ms if m.get("status") not in SKIP_STATUS]


def short_name(name: str, names: dict) -> str:
    return names.get(name) or names.get(name.strip()) or name


def fixture_line(m: dict, team: str, names: dict) -> str:
    home = m.get("homeTeam") or {}
    away = m.get("awayTeam") or {}
    we_are_home = home.get("id") == auto.TEAM_ID
    opp = away if we_are_home else home
    name = short_name(opp.get("shortName") or opp.get("name") or "", names)
    if team == "women" and "women" not in name.lower():
        name += " Women"
    day = auto.parse_utc(m["utcDate"]).astimezone(UK)
    return f"{day.strftime('%b')} {day.day}: {name} ({'H' if we_are_home else 'A'})"  # e.g. Dec 16: Inter Women (A)


def slide_data(team: str, matches: list[dict], monday: date, sunday: date, names: dict) -> dict:
    caption_lines = [fixture_line(m, team, names) for m in matches]
    lines = [ln.upper() for ln in caption_lines]
    if len(lines) > MAX_LINES:
        lines = lines[:MAX_LINES - 1] + [f"+{len(lines) - MAX_LINES + 1} MORE"]
    week = (f"{monday.day}–{sunday.day} {sunday.strftime('%b').upper()}" if monday.month == sunday.month
            else f"{monday.day} {monday.strftime('%b').upper()} – {sunday.day} {sunday.strftime('%b').upper()}")
    d = {"team": auto.TEAM_LABEL[team], "fixture_lines": "\n".join(lines), "fixture_count": str(len(matches)),
         "caption_lines": "\n".join(caption_lines),
         "week": week, "week_start": f"{monday.day} {monday.strftime('%b')}", "week_end": f"{sunday.day} {sunday.strftime('%b')}"}
    for i in range(1, MAX_LINES + 1):
        d[f"fixture_{i}"] = lines[i - 1] if i <= len(lines) else ""
    return d


def caption_text(template: str, slides: list[tuple[str, dict]], monday: date, sunday: date) -> str:
    parts = [f"{'Men' if team == 'men' else 'Women'}\n{d['caption_lines']}" for team, d in slides]
    week = slides[0][1]["week"] if slides else ""
    by_team = {t: d["caption_lines"] for t, d in slides}
    return render.fill(template, {"fixture_text": "\n\n".join(parts), "week": week,
                                  "men_lines": by_team.get("men", ""), "women_lines": by_team.get("women", "")}).strip()


# --------------------------------------------------------------------------- #
# Photos from arsenal.com
# --------------------------------------------------------------------------- #
def is_graphic(url: str) -> bool:
    """Designed graphics (fixture cards, ticket adverts...) rather than photos."""
    return bool(GRAPHIC_WORDS.search(url.rsplit("/", 1)[-1]))


def download_photo(url: str):
    from PIL import Image
    try:
        r = requests.get(url, headers=webpage_news.HEADERS, timeout=30)
        if r.status_code != 200:
            return None
        im = Image.open(io.BytesIO(r.content))
        im.load()
    except Exception:  # not an image, or the network failed
        return None
    return im if im.width >= 600 and im.height >= 600 else None


def photo_rank(a: dict) -> int | None:
    """How well an article's main photo suits a fixtures slide: 0 a training gallery, 1 other
    training, 2 a player piece (new contract, interview). None: not suitable. Match articles are
    never used, because their photos show whoever Arsenal played last."""
    title = a.get("title") or ""
    if MATCH_WORDS.search(title) or NOT_TRAINING.search(title):
        return None
    tags = " ".join(a.get("tags") or [])
    if TRAINING.search(f"{title} {tags}"):
        return 0 if GALLERY_WORDS.search(f"{title} {tags}") else 1
    if PLAYER_PIECE.search(title) or "/long-read/" in (a.get("link") or ""):
        return 2
    return None


def photo_key(url: str) -> str:
    return (url or "").split("?")[0].rsplit("/", 1)[-1]


def latest_articles() -> list[dict]:
    """About a week of arsenal.com articles, newest first."""
    try:
        arts = arsenal_api.articles(150)
        if arts:
            return arts
    except arsenal_api.ClubError:
        pass
    return arsenal_api.articles(50)  # the number the website itself asks for


def best_version(a: dict, w: int, h: int):
    """The article's main photo cropped to the slide: (picture, face visible, url), or None.
    The club's own crops sometimes cut heads off, so other versions are tried until a face shows."""
    first, tried = None, set()
    for kind in RENDITIONS + ("promo",):
        src = a["image"] if kind == "promo" else a["renditions"].get(kind)
        if not src or src in tried or len(tried) >= 5:
            continue
        tried.add(src)
        im = download_photo(src)
        if im is None:
            continue
        pic, face = photo_crop.crop(im, w, h)
        if face:
            return pic, True, src
        first = first or (pic, False, src)
    return first


def find_photos(teams: list[str], sizes: dict | None = None, avoid: set[str] | None = None) -> dict:
    """{team: (picture, source url)}: an Arsenal training or player photo for each team, with a
    face in view if possible, and not one used in recent weeks (avoid). Best effort."""
    found: dict = {}
    if PHOTOS != "club":
        log("   club photos are off (FEED_PHOTOS); each slide uses the photo set in its template")
        return found
    try:
        arts = latest_articles()
    except arsenal_api.ClubError as e:
        log(f"⚠️  Couldn't read arsenal.com's articles for photos ({e}); using the templates' own photos")
        return found
    used = set(avoid or ())
    for team in teams:
        w, h = (sizes or {}).get(team) or (1080, 1350)
        options = []
        for a in arts:
            rank = photo_rank(a) if a["team"] == team and a["image"] and not is_graphic(a["image"]) else None
            if rank is not None and photo_key(a["image"]) not in used:
                options.append((rank, a))
        options.sort(key=lambda o: o[0])  # keeps newest first within each kind
        log(f"   {team}: {len(options)} training or player photo(s) among {len(arts)} arsenal.com articles")
        best = None
        for rank, a in options[:MAX_PHOTO_TRIES]:
            v = best_version(a, w, h)
            if v is None:
                continue
            if v[1]:
                best = (v, a)
                break
            best = best or (v, a)
        if not best:
            log(f"   no suitable arsenal.com photo found for the {team}'s slide; using its template's photo")
            continue
        (pic, face, src), a = best
        found[team] = (pic, src, photo_key(a["image"]))
        used.add(photo_key(a["image"]))
        log(f"   photo for the {team}'s slide: {src} (from \"{a['title']}\"{'' if face else '; no clear face found'})")
    return found


# --------------------------------------------------------------------------- #
# Building and posting
# --------------------------------------------------------------------------- #
def enabled_slides(include_off: bool = False) -> list[tuple[str, str, dict]]:
    out = []
    for team, key in SLIDES:
        tpl = render.load_template(key)
        if tpl and (tpl.get("enabled") or include_off):
            out.append((team, key, tpl))
    return out


def build(monday: date, sunday: date, include_off: bool = False,
          allow_partial: bool = False, avoid: set[str] | None = None,
          photos_used: list[str] | None = None) -> tuple[list[tuple[str, bytes]], str, str]:
    """Render this week's slides. Returns ([(file name, jpeg)], caption, label).
    allow_partial: if one team's fixtures can't be read, post the other team's slide anyway."""
    caption_tpl, names = feed_settings()
    slides = []
    for team, key, tpl in enabled_slides(include_off):
        try:
            ms = week_matches(team, monday, sunday)
        except (arsenal_api.ClubError, auto.DataError) as e:
            if not allow_partial:
                raise
            log(f"   ⚠️  {team}'s fixtures unavailable ({e}); posting without that slide")
            continue
        if not ms:
            log(f"   {team}: no matches {monday:%d %b}–{sunday:%d %b}, so no slide")
            continue
        slides.append((team, key, tpl, slide_data(team, ms, monday, sunday, names)))
    if not slides:
        return [], "", ""
    photos = find_photos([t for t, *_ in slides], {t: render.size_of(tpl) for t, _, tpl, _ in slides}, avoid)
    if photos_used is not None:
        photos_used.extend(p[2] for p in photos.values())
    images = []
    for team, key, tpl, data in slides:
        log(f"   {team}'s slide: " + " | ".join(data["fixture_lines"].split("\n")))
        photo = (photos.get(team) or (None,))[0]
        images.append((f"{key}-{monday.isoformat()}-{int(time.time())}.jpg", render.render_jpeg(tpl, data, photo=photo)))
    caption = caption_text(caption_tpl, [(t, d) for t, _, _, d in slides], monday, sunday)
    label = f"Fixtures this week ({slides[0][3]['week']}): " + ", ".join(
        f"{'men' if t == 'men' else 'women'} {d['fixture_count']}" for t, _, _, d in slides)
    return images, caption, label


def publish(images: list[tuple[str, bytes]], caption: str, rec: dict) -> None:
    if auto.DRY_RUN:
        out = ROOT / "out"
        out.mkdir(exist_ok=True)
        for name, jpeg in images:
            (out / name).write_bytes(jpeg)
            log(f"   DRY RUN: saved out/{name}")
        log("   caption:\n" + caption)
        rec["state"] = "dry-run"
        return
    if not rec.get("container_id"):
        rec["image_urls"] = auto.host_images([(jpeg, name) for name, jpeg in images])
    acct = ig.get_account()
    media_id = ig.publish_feed(rec, acct["user_id"], rec["image_urls"], caption)
    rec.update(state="posted", posted_at=ig.iso(auto.now_utc()), error=None)
    rec.pop("container_id", None)
    if media_id:
        rec["media_id"] = media_id


def due_window(now: datetime) -> tuple[datetime, datetime]:
    monday, _ = week_of(now.date())
    hh, mm = (int(x) for x in FEED_TIME.split(":"))
    day = monday + timedelta(days=FEED_WEEKDAY)
    start = datetime(day.year, day.month, day.day, hh, mm, tzinfo=UK)
    end = datetime(day.year, day.month, day.day, 23, 59, tzinfo=UK)
    return start, end


def run() -> int:
    if not enabled_slides():
        return 0
    now = now_uk()
    start, end = due_window(now)
    if not (start <= now <= end):
        return 0
    monday, sunday = week_of(now.date())
    state = load_state()
    rec = state["weeks"].setdefault(monday.isoformat(), {})
    if rec.get("state") in ("posted", "failed", "nothing", "dry-run"):
        return 0
    if not auto.DRY_RUN and not ig.TOKEN:
        log("IG_ACCESS_TOKEN is not set.")
        return 1
    log(f"→ Feed post: fixtures {monday:%d %b} – {sunday:%d %b}")
    try:
        if rec.get("container_id") and rec.get("image_urls"):
            images, caption, label = [], rec["caption"], rec["label"]
        else:
            # after 3 hours of trying, post whatever slides can be made
            used: list[str] = []
            images, caption, label = build(monday, sunday, allow_partial=now >= start + timedelta(hours=3),
                                           avoid=recent_photos(state), photos_used=used)
            if not images:
                rec["state"] = "nothing"
                log("   no matches this week for the slides that are turned on; nothing to post")
                save_state(state)
                return 0
            rec.update(caption=caption, label=label, photos=used)
        publish(images, caption, rec)
    except (arsenal_api.ClubError, auto.DataError) as e:
        log(f"   ⚠️  {e}; will try again next run")
        rec["error"] = str(e)
        save_state(state)
        return 0
    except ig.StillProcessing:
        rec.update(state="processing", error="Instagram still processing; will check next run")
        save_state(state)
        return 0
    except (ig.ApiError, OSError) as e:
        rec["attempts"] = int(rec.get("attempts", 0)) + 1
        final = rec["attempts"] >= MAX_ATTEMPTS
        rec.update(state="failed" if final else "retrying", error=str(e))
        log(f"   {'FAILED' if final else 'error, will retry'}: {e}")
        if final:
            state["posts"].append({"week": monday.isoformat(), "label": rec.get("label", ""), "state": "failed",
                                   "error": str(e), "at": ig.iso(auto.now_utc())})
        save_state(state)
        return 1 if final else 0
    if rec.get("state") == "posted":
        log("   ✅ posted")
        state["posts"].append({"week": monday.isoformat(), "label": rec["label"], "state": "posted",
                               "image_urls": rec.get("image_urls"), "media_id": rec.get("media_id"),
                               "at": rec["posted_at"]})
    save_state(state)
    return 0


def test(next_week: bool, post: bool) -> int:
    day = now_uk().date() + timedelta(days=7 if next_week else 0)
    monday, sunday = week_of(day)
    log(f"Test feed post for {monday:%a %d %b} – {sunday:%a %d %b} "
        f"(templates that are off are included in the test)")
    try:
        images, caption, label = build(monday, sunday, include_off=True, avoid=recent_photos(load_state()))
    except (arsenal_api.ClubError, auto.DataError) as e:
        log(f"❌ {e}")
        return 1
    if not images:
        log("No matches that week, so there's nothing to post.")
        return 0
    log(f"Caption:\n{caption}\n")
    rec: dict = {}
    if auto.DRY_RUN:
        publish(images, caption, rec)
        return 0
    try:
        if post:
            publish(images, caption, rec)
        else:
            rec["image_urls"] = auto.host_images([(jpeg, name) for name, jpeg in images])
    except (ig.ApiError, ig.StillProcessing) as e:
        log(f"❌ {e}")
        return 1
    for u in rec.get("image_urls") or []:
        log(f"🖼  Image: {u}")
    if post and rec.get("state") == "posted":
        log("✅ Posted to Instagram")
        state = load_state()
        state["posts"].append({"week": monday.isoformat(), "label": f"TEST: {label}", "state": "posted",
                               "image_urls": rec.get("image_urls"), "media_id": rec.get("media_id"),
                               "at": rec["posted_at"]})
        save_state(state)
    return 0


if __name__ == "__main__":
    args = sys.argv[1:]
    if "--test" in args:
        sys.exit(test("--next" in args, "--post" in args))
    sys.exit(run())
