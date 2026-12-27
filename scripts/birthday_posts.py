#!/usr/bin/env python3
"""
Birthday and career-milestone feed posts.

    python scripts/birthday_posts.py                    # post what's due (called by the schedule)
    python scripts/birthday_posts.py --test             # images for the next 5 birthdays, not posted
    python scripts/birthday_posts.py --test "Bukayo Saka" [--post]
    python scripts/birthday_posts.py --test-milestone "Frida Maanum" ["200 appearances"]

Birthdays: birthdays.csv has one line per person (name, name_on_post, birthday, group, message).
Each post goes out once, at 9:00 AM in TIMEZONE on the day; if several people share a day, the
posts are two hours apart. Turn it on with templates/birthday.json ("enabled").

Milestones: a new arsenal.com headline about ONE current player reaching a round number of
appearances, goals, assists or clean sheets. Turn it on with templates/milestone.json.

Photos: player-photos/<name>.jpg always wins. Otherwise current players get a recent arsenal.com
photo from an article about them. No photo, no post (and the log says so).

Optional keys in settings.json: birthday_hour (default 9), birthday_caption, milestone_caption.
"""
from __future__ import annotations

import csv
import io
import json
import re
import sys
import unicodedata
from datetime import date, datetime, timedelta
from pathlib import Path

import requests
from PIL import Image, ImageOps

sys.path.insert(0, str(Path(__file__).resolve().parent))
import arsenal_api  # noqa: E402
import auto_stories as auto  # noqa: E402
import feed_posts  # noqa: E402
import photo_crop  # noqa: E402
import post_stories as ig  # noqa: E402
import render  # noqa: E402

ROOT = Path(__file__).resolve().parent.parent
LIST_FILE = ROOT / "birthdays.csv"
PHOTO_DIR = ROOT / "player-photos"
SETTINGS_FILE = ROOT / "settings.json"
GAP_HOURS = 2            # between two posts on the same day
LAST_HOUR = 22           # nothing goes out after this
MAX_ATTEMPTS = 3
PAGES = 6                # how far back to look for a photo (about a week of articles per page)
FRESH = timedelta(hours=24)  # after a longer pause, headlines already on the site aren't posted

BIRTHDAY_CAPTION = "Happy birthday, {full_name}! 🎂🔴⚪\n\n{message}\n\n{tags}"
MILESTONE_CAPTION = "{milestone} for {full_name}! 👏🔴⚪\n\n{message}\n\n{tags}"


def log(msg: str) -> None:
    print(msg, flush=True)


def plain(s: str) -> str:
    """No accents: "Ødegaard" -> "Odegaard", "Saka’s" -> "Saka's"."""
    s = (s or "").translate(str.maketrans({"Ø": "O", "ø": "o", "ł": "l", "ß": "ss", "’": "'", "‘": "'"}))
    return "".join(c for c in unicodedata.normalize("NFKD", s) if not unicodedata.combining(c))


def slug(s: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", plain(s).lower().replace("'", "")).strip("-")


def settings() -> dict:
    try:
        return json.loads(SETTINGS_FILE.read_text(encoding="utf-8") or "{}")
    except (FileNotFoundError, json.JSONDecodeError):
        return {}


# --------------------------------------------------------------------------- #
# The list
# --------------------------------------------------------------------------- #
def parse_day(s: str) -> date | None:
    s = " ".join((s or "").replace(",", " ").split())
    for f in ("%d %b %Y", "%d %B %Y", "%Y-%m-%d", "%d-%b-%Y", "%b %d %Y", "%B %d %Y", "%d-%b-%y"):
        try:
            d = datetime.strptime(s, f).date()
        except ValueError:
            continue
        return d.replace(year=d.year - 100) if d.year > date.today().year - 10 else d
    return None


def people() -> list[dict]:
    try:
        raw = LIST_FILE.read_bytes()
    except FileNotFoundError:
        return []
    try:
        text = raw.decode("utf-8-sig")
    except UnicodeDecodeError:  # saved by an older Excel
        text = raw.decode("cp1252", "replace")
    out = []
    for r in csv.DictReader(io.StringIO(text)):
        r = {(k or "").strip().lower(): (v or "").strip() for k, v in r.items() if isinstance(v, str)}
        if not r.get("name"):
            continue
        day = parse_day(r.get("birthday", ""))
        if not day:
            log(f"⚠️  birthdays.csv: can't read the birthday \"{r.get('birthday', '')}\" for {r['name']} "
                "(write it like 19 Dec 1988)")
            continue
        out.append({"name": r["name"], "post_name": r.get("name_on_post") or r["name"], "day": day,
                    "group": (r.get("group") or "legend").lower(), "message": r.get("message", "")})
    return out


def born_on(day: date, everyone: list[dict]) -> list[dict]:
    leap = day.month == 2 and day.day == 28 and (day + timedelta(days=1)).month == 3
    return [p for p in everyone if (p["day"].month, p["day"].day) == (day.month, day.day)
            or (leap and (p["day"].month, p["day"].day) == (2, 29))]


def coming(today: date, everyone: list[dict], n: int) -> list[tuple[date, dict]]:
    out = []
    for i in range(366):
        day = today + timedelta(days=i)
        out += [(day, p) for p in born_on(day, everyone)]
        if len(out) >= n:
            break
    return out[:n]


def has_died(p: dict) -> bool:
    """Wikipedia says this person has died. Only trusted if the page is about someone born in the
    same year; if Wikipedia can't be reached, the answer is no."""
    try:
        r = requests.get("https://en.wikipedia.org/w/api.php", timeout=15, headers={"User-Agent": "insta-scheduler/1.0"},
                         params={"action": "query", "format": "json", "redirects": 1, "prop": "categories",
                                 "cllimit": "max", "titles": p["name"]})
        cats = " | ".join(c["title"] for pg in r.json()["query"]["pages"].values() for c in pg.get("categories", []))
    except (requests.RequestException, ValueError, KeyError, TypeError, AttributeError):
        return False
    return f":{p['day'].year} births" in cats and bool(re.search(r":\d{4} deaths", cats))


# --------------------------------------------------------------------------- #
# Who is a headline about?
# --------------------------------------------------------------------------- #
# Surnames that are also everyday words (or other people's names): the full name is needed,
# or a headline that opens with the surname, like "White: We kept going"
COMMON = {"white", "little", "fox", "smith", "kelly", "rice", "reid", "earl"}


def short(p: dict) -> str:
    """The name headlines use: Saka, Lewis-Skelly, van Domselaar, Gabriel."""
    words = plain(p["name"]).split()
    if words[0] == "Gabriel":
        return "Gabriel"
    if words[0] == "Misa":
        return "Misa"
    if words[0] == "Mariona":
        return "Mariona"
    return " ".join(words[1:]) if len(words) > 1 else words[0]


def named_in(title: str, players: list[dict]) -> list[dict]:
    t, out = plain(title), []
    for p in players:
        s, full = short(p), plain(p["name"])
        hit = re.search(rf"(?<![\w-]){re.escape(full)}(?![\w-])", t)
        if not hit and s.lower() in COMMON:
            hit = re.match(rf"{re.escape(s)}(?:'s\b|:| (?:on|reaches|makes|signs|hits|scores)\b)", t)
        elif not hit:
            hit = re.search(rf"(?<![\w-]){re.escape(s)}(?![\w-])", t, re.I)
        if hit:
            out.append(p)
    return out


def others_too(title: str, who: list[dict], players: list[dict]) -> bool:
    """Someone else may be in it as well: "Saka and Rice ..."."""
    return any(p not in who and short(p).lower() in COMMON and re.search(rf"\b{re.escape(short(p))}\b", plain(title))
               for p in players)


def current(everyone: list[dict]) -> list[dict]:
    return [p for p in everyone if p["group"] in ("men", "women")]


# --------------------------------------------------------------------------- #
# Photos
# --------------------------------------------------------------------------- #
MANY_PEOPLE = re.compile(r"\bteam news\b|\bline-?up\b|\bsquad\b|\bevery\b|\bgaller|\bwatch\b|\bu(?:18|21)s?\b|\bacademy\b|"
                         r"\btickets?\b|\bv\b|\bquiz\b|\bfpl\b|\bloan|\bplayers\b", re.I)


def own_photo(p: dict) -> Path | None:
    want = slug(p["name"])
    try:
        files = sorted(f for f in PHOTO_DIR.iterdir() if f.suffix.lower() in (".jpg", ".jpeg", ".png", ".webp"))
    except FileNotFoundError:
        return None
    return next((f for f in files if slug(f.stem) == want), None) \
        or next((f for f in files if re.fullmatch(rf"{re.escape(want)}-\d+", slug(f.stem))), None)


def open_photo(path: Path) -> Image.Image | None:
    try:
        return ImageOps.exif_transpose(Image.open(path)).convert("RGB")
    except Exception as e:  # noqa: BLE001 - a broken picture shouldn't stop the bot
        log(f"⚠️  can't open player-photos/{path.name}: {e}")
        return None


def club_photo(p: dict, players: list[dict], w: int, h: int) -> tuple[Image.Image, str] | None:
    """A recent arsenal.com photo from an article about this player and nobody else, face in view."""
    if p["group"] not in ("men", "women"):
        return None
    size, tries = 150, 0
    for page in range(PAGES):
        try:
            arts = arsenal_api.articles(size, page=page)
            if not arts and page == 0:
                size = 50
                arts = arsenal_api.articles(size, page=page)
        except arsenal_api.ClubError as e:
            if page or size == 50:
                log(f"   arsenal.com: {e}")
                return None
            size = 50
            try:
                arts = arsenal_api.articles(size, page=page)
            except arsenal_api.ClubError as e2:
                log(f"   arsenal.com: {e2}")
                return None
        if not arts:
            return None
        for a in arts:
            if not a["image"] or feed_posts.is_graphic(a["image"]) or a["team"] not in (None, p["group"]) \
                    or MANY_PEOPLE.search(a["title"]):
                continue
            who = named_in(a["title"], players)
            if len(who) != 1 or who[0]["name"] != p["name"] or others_too(a["title"], who, players):
                continue
            tries += 1
            if tries > feed_posts.MAX_PHOTO_TRIES:
                return None
            v = feed_posts.best_version(a, w, h)
            if v and v[1]:
                return v[0], f"arsenal.com, \"{a['title']}\""
    return None


def find_photo(p: dict, players: list[dict], tpl: dict, article: dict | None = None):
    """(picture cropped to the frame, where it came from) or None."""
    area = render.photo_area(tpl) or {"w": render.size_of(tpl)[0], "h": render.size_of(tpl)[1]}
    w, h = area["w"], area["h"]
    if article and article.get("image") and not feed_posts.is_graphic(article["image"]) \
            and not MANY_PEOPLE.search(article["title"]):
        v = feed_posts.best_version(article, w, h)
        if v and v[1]:
            return v[0], "the article's photo"
    path = own_photo(p)
    im = open_photo(path) if path else None
    if im is not None:
        return photo_crop.crop(im, w, h)[0], f"player-photos/{path.name}"
    return club_photo(p, players, w, h)


# --------------------------------------------------------------------------- #
# Making and posting
# --------------------------------------------------------------------------- #
def text_data(p: dict, year: int) -> dict:
    message = re.sub(r"\{since (\d{4})\}", lambda m: str(year - int(m.group(1))), p["message"])
    return {"name": p["post_name"], "full_name": p["name"], "message": message, "age": str(year - p["day"].year),
            "tags": "#Arsenal #ArsenalWomen #COYG" if p["group"] == "women" else "#Arsenal #COYG"}


def make(kind: str, p: dict, data: dict, players: list[dict], article: dict | None = None):
    """(jpeg, caption, where the photo came from), or None if there's no photo."""
    tpl = render.load_template(kind)
    found = find_photo(p, players, tpl, article)
    if not found:
        return None
    default = BIRTHDAY_CAPTION if kind == "birthday" else MILESTONE_CAPTION
    caption = render.fill(settings().get(f"{kind}_caption") or default, data).strip()
    return render.render_jpeg(tpl, data, quality=92, photo=found[0]), caption, found[1]


def attempt(state: dict, rec: dict, kind: str, label: str, name: str, build) -> bool:
    """Make and publish one post, remembering everything in rec. False if something failed for good."""
    try:
        if rec.get("container_id") and rec.get("image_urls"):
            images, caption = [], rec["caption"]
        else:
            made = build()
            if made is None:
                log(f"   no photo for {label} yet: add player-photos/{name}.jpg")
                rec.update(state="no photo", looked_at=ig.iso(auto.now_utc()), error=f"No photo: add player-photos/{name}.jpg")
                feed_posts.save_state(state)
                return True
            log(f"→ {label} (photo: {made[2]})")
            images, caption = [(f"{kind}-{name}-{int(auto.now_utc().timestamp())}.jpg", made[0])], made[1]
            rec.update(caption=caption, error=None)
        feed_posts.publish(images, caption, rec)
    except ig.StillProcessing:
        rec.update(state="processing", error="Instagram still processing; will check next run")
    except (ig.ApiError, OSError) as e:
        rec["attempts"] = int(rec.get("attempts", 0)) + 1
        final = rec["attempts"] >= MAX_ATTEMPTS
        rec.update(state="failed" if final else "retrying", error=str(e))
        log(f"   {'FAILED' if final else 'error, will retry'}: {e}")
        if final:
            state["posts"].append({"label": label, "state": "failed", "error": str(e), "at": ig.iso(auto.now_utc())})
        feed_posts.save_state(state)
        return not final
    if rec.get("state") == "posted":
        log("   ✅ posted")
        state["posts"].append({"label": label, "state": "posted", "image_urls": rec.get("image_urls"),
                               "media_id": rec.get("media_id"), "at": rec["posted_at"]})
    feed_posts.save_state(state)
    return True


def waiting_for_photo(p: dict, rec: dict) -> bool:
    """No photo last time: look again once an hour, or as soon as one is added to the folder."""
    return rec.get("state") == "no photo" and not own_photo(p) \
        and auto.now_utc() - auto.parse_utc(rec["looked_at"]) < timedelta(minutes=55)


DONE = ("posted", "failed", "skipped", "dry-run")


def is_on(kind: str) -> bool:
    return bool((render.load_template(kind) or {}).get("enabled"))


def run_birthdays(now: datetime) -> bool:
    everyone, ok = people(), True
    today = born_on(now.date(), everyone)
    hour = int(settings().get("birthday_hour") or 9)
    if not today or not (hour <= now.hour < LAST_HOUR):
        return ok
    state = feed_posts.load_state()
    recs = state.setdefault("birthdays", {})
    for old in sorted(recs)[:-60]:
        del recs[old]
    for i, p in enumerate(today):
        key = f"{now.date().isoformat()}:{slug(p['name'])}"
        rec = recs.get(key) or {}
        if rec.get("state") in DONE or now.hour < min(hour + GAP_HOURS * i, LAST_HOUR - 1):
            continue
        if waiting_for_photo(p, rec):
            continue
        recs[key] = rec
        if p["group"] == "legend" and not rec.get("container_id") and has_died(p):
            log(f"   {p['name']}: Wikipedia lists a date of death, so no birthday post")
            rec["state"] = "skipped"
            feed_posts.save_state(state)
            continue
        ok &= attempt(state, rec, "birthday", f"Birthday: {p['name']}", slug(p["name"]),
                      lambda p=p: make("birthday", p, text_data(p, now.year), current(everyone)))
        if rec.get("state") == "posted":
            break  # one at a time
    return ok


# --------------------------------------------------------------------------- #
# Career milestones
# --------------------------------------------------------------------------- #
WHAT = {"appearance": "appearances", "game": "games", "match": "games", "matche": "games", "outing": "appearances",
        "goal": "goals", "assist": "assists", "clean sheet": "clean sheets", "strike": "goals"}
LEAGUE = r"(?:(?:Arsenal|Gunners|WSL|Premier League|Champions League|league|career|club|competitive|senior|first-team)\s+)*"
NUMBER = re.compile(rf"\b(\d{{2,3}})(?:st|nd|rd|th)?\s+({LEAGUE})(appearance|game|matche|match|outing|goal|assist|clean sheet|strike)s?\b", re.I)
WORDS = re.compile(rf"\b(century|centenary|half-century|double century)\s+of\s+({LEAGUE})(appearance|game|matche|match|goal|assist|clean sheet)s?\b", re.I)
WORD_VALUE = {"century": 100, "centenary": 100, "half-century": 50, "double century": 200}
# Not there yet, looking back, or about someone's rival
NOT_NOW = re.compile(r"\?|\b(?:clos(?:e|es|ing) in|near(?:s|ing)?|approach\w*|chas(?:e|es|ing)|away from|short of|shy of|set to|could|"
                     r"needs?|ahead of|before|eye(?:s|ing)|target\w*|aims?|on course|await\w*|on this day|years? ago|anniversary|"
                     r"england|ireland|norway|germany|brazil|sweden|international|caps?|country|season|against|in \d+)\b", re.I)


def find_milestone(title: str, players: list[dict]) -> tuple[dict, int, str, str] | None:
    """(player, number, what, league) if the headline says one current player reached a round number."""
    t = plain(title)
    if NOT_NOW.search(t):
        return None
    m, w = NUMBER.search(t), WORDS.search(t)
    if w:
        n, league, what = WORD_VALUE[w.group(1).lower()], w.group(2), w.group(3)
    elif m:
        n, league, what = int(m.group(1)), m.group(2), m.group(3)
    else:
        return None
    what = WHAT[what.lower()]
    if n < 50 or n % (25 if what == "goals" else 50):
        return None
    who = [p for p in named_in(title, players) if p["name"] != "Mikel Arteta"]
    if not who:  # "Stina's 100 WSL matches": a first name only one player has
        firsts = [p for p in players if re.search(rf"\b{re.escape(plain(p['name']).split()[0])}\b", t)]
        who = firsts if len(firsts) == 1 and firsts[0]["name"] != "Mikel Arteta" else []
        if who and sum(plain(p["name"]).split()[0] == plain(who[0]["name"]).split()[0] for p in players) > 1:
            who = []
    if len(who) != 1 or others_too(title, who, players):
        return None
    comp = re.search(r"WSL|Premier League|Champions League", league, re.I)
    return who[0], n, what, {"wsl": "WSL", "premier league": "Premier League",
                             "champions league": "Champions League"}[comp.group(0).lower()] if comp else ""


def milestone_data(p: dict, n: int, what: str, comp: str, year: int) -> dict:
    title = f"{n} {comp + ' ' if comp else ''}{what}"
    first = p["name"].split()[0]
    message = {
        "goals": f"{title} for The Arsenal! What a player, what a moment. Congratulations, {first}, here's to the next one!",
        "assists": f"{title} for The Arsenal! Always looking for a teammate. Congratulations, {first}!",
        "clean sheets": f"{title} for The Arsenal! Nothing gets past you. Congratulations, {first}!",
    }.get(what, f"{title} in Arsenal colours! Thank you for every single one of them. Congratulations, {first}, here's to many more!")
    # the white label is short, so "APPEARANCES" becomes "GAMES" there
    label = f"{n} {comp + ' ' if comp else ''}{'games' if what == 'appearances' else what}"
    return {**text_data(p, year), "milestone": label, "message": message}


def run_milestones(now: datetime) -> bool:
    players = current(people())
    state = feed_posts.load_state()
    ms = state.setdefault("milestones", {})
    seen, recs = ms.setdefault("seen", []), ms.setdefault("posts", {})
    arts = arsenal_api.articles(50)
    last = auto.parse_utc(ms["checked"]) if ms.get("checked") else None
    first_look = not last or auto.now_utc() - last > FRESH
    if first_look or auto.now_utc() - last > timedelta(hours=6):
        ms["checked"] = ig.iso(auto.now_utc())
        feed_posts.save_state(state)
    ok = True
    for a in reversed(arts):  # oldest first
        found = find_milestone(a["title"], players) if a["id"] not in seen else None
        if not found:
            continue
        p, n, what, comp = found
        same = "games" if what == "appearances" else what
        key = f"{slug(p['name'])}:{n}:{same}{':' + comp if comp else ''}"
        rec = recs.get(key) or {}
        if first_look or rec.get("state") in DONE or a["team"] not in (None, p["group"]):
            seen.append(a["id"])
            ms["seen"] = seen[-60:]
            feed_posts.save_state(state)
            continue
        if waiting_for_photo(p, rec):
            continue
        recs[key] = rec
        data = milestone_data(p, n, what, comp, now.year)
        ok &= attempt(state, rec, "milestone", f"Milestone: {p['name']}, {data['milestone']}", f"{slug(p['name'])}",
                      lambda: make("milestone", p, data, players, a))
        if rec.get("state") != "no photo":
            break  # one at a time
    return ok


def run() -> int:
    now, ok = auto.now_utc().astimezone(auto.TZ), True
    if not auto.DRY_RUN and not ig.TOKEN:
        return 0
    if is_on("birthday"):
        ok &= run_birthdays(now)
    if is_on("milestone"):
        try:
            ok &= run_milestones(now)
        except arsenal_api.ClubError as e:
            log(f"⚠️  milestones: {e}; will try again next run")
    return 0 if ok else 1


# --------------------------------------------------------------------------- #
# Checks and tests
# --------------------------------------------------------------------------- #
def check() -> None:
    """Lines for "Check setup"."""
    everyone = people()
    log(f"{'✅' if everyone else '⚠️ '} Birthday posts: {len(everyone)} people in birthdays.csv, "
        f"{'on' if is_on('birthday') else 'off'}; milestone posts {'on' if is_on('milestone') else 'off'}")
    for day, p in coming(auto.now_utc().astimezone(auto.TZ).date(), everyone, 5):
        path = own_photo(p)
        log(f"   {day:%a %d %b}: {p['name']}, " + (f"photo player-photos/{path.name}" if path else
            "photo from arsenal.com" if p["group"] != "legend" else f"⚠️  needs player-photos/{slug(p['name'])}.jpg"))


def test(names: str, post: bool, milestone: str | None = None) -> int:
    everyone = people()
    today = auto.now_utc().astimezone(auto.TZ).date()
    kind = "milestone" if milestone else "birthday"
    if names:
        want = slug(names)
        chosen = [(today, p) for p in everyone if slug(p["name"]) == want] \
            or [(today, p) for p in everyone if want in slug(p["name"])]
        if len(chosen) != 1:
            log(f"❌ {len(chosen)} people in birthdays.csv match \"{names}\"" + (": " + ", ".join(p["name"] for _, p in chosen)
                if chosen else ""))
            return 1
    else:
        chosen, post = coming(today, everyone, 5), False
    files, bad = [], 0
    for day, p in chosen:
        if milestone:
            found = find_milestone(f"{p['name']} makes {milestone}", current(everyone))
            if not found:
                log(f"❌ \"{milestone}\" isn't a milestone the bot knows; write it like 200 appearances, 50 goals or 100 clean sheets")
                return 1
            data = milestone_data(*found, day.year)
        else:
            data = text_data(p, day.year)
        made = make(kind, p, data, current(everyone))
        if not made:
            log(f"⚠️  {day:%d %b}, {p['name']}: no photo found. Add player-photos/{slug(p['name'])}.jpg")
            bad += 1
            continue
        log(f"✅ {day:%d %b}, {p['name']} (photo: {made[2]})\n{made[1]}\n")
        files.append((f"{kind}-{slug(p['name'])}-{int(auto.now_utc().timestamp())}.jpg", made[0], made[1], p))
    if not files:
        return 1 if bad else 0
    if auto.DRY_RUN:
        for name, jpeg, caption, _ in files:
            feed_posts.publish([(name, jpeg)], caption, {})
        return 0
    try:
        if post:
            name, jpeg, caption, p = files[0]
            rec: dict = {}
            feed_posts.publish([(name, jpeg)], caption, rec)
            log("✅ Posted to Instagram")
            state = feed_posts.load_state()
            state["posts"].append({"label": f"TEST: {kind}, {p['name']}", "state": "posted", "image_urls": rec.get("image_urls"),
                                   "media_id": rec.get("media_id"), "at": rec["posted_at"]})
            if kind == "birthday" and p in born_on(today, everyone):  # posted by hand on the day: don't post it again
                state.setdefault("birthdays", {})[f"{today.isoformat()}:{slug(p['name'])}"] = {"state": "posted"}
            feed_posts.save_state(state)
        else:
            for u in auto.host_images([(jpeg, name) for name, jpeg, _, _ in files]):
                log(f"🖼  Image: {u}")
    except (ig.ApiError, ig.StillProcessing) as e:
        log(f"❌ {e}")
        return 1
    return 0


if __name__ == "__main__":
    args = [a for a in sys.argv[1:] if a != "--post"]
    if args[:1] == ["--test"]:
        sys.exit(test(args[1] if len(args) > 1 else "", "--post" in sys.argv))
    if args[:1] == ["--test-milestone"] and len(args) > 1:
        sys.exit(test(args[1], "--post" in sys.argv, args[2] if len(args) > 2 and args[2] else "200 appearances"))
    sys.exit(run())
