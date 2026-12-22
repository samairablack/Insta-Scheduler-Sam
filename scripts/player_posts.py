#!/usr/bin/env python3
"""
Player post stories: when an Arsenal player posts on Instagram, a story with their words.

The story (template "playerpost") shows a recent arsenal.com photo of the player with a card
like the ones fans share: the player's profile picture, name, tick, handle and the caption
they wrote, exactly as they wrote it. The bot never writes or changes what a player says.

Which players: the repository variable PLAYER_ACCOUNTS, comma-separated Instagram usernames.
Only public professional (creator/business) accounts can be read, through the same
Business Discovery API the bot uses for @arsenal. To find the right accounts, run
Actions → Check player accounts: it confirms each username and ranks them by how often they post.

Left out: paid partnerships and adverts (#ad, #sponsored, discount codes...), posts with no
words (only emoji or tags), captions too long for a card (over CAPTION_MAX characters; the
bot never shortens someone's words), and posts more than PLAYER_POST_MAX_AGE_HOURS old.

Quote stories share a daily limit, MAX_QUOTES_PER_DAY (default 4).

    python scripts/player_posts.py              # normal run (called from the workflow)
    python scripts/player_posts.py --rank a,b,c # check usernames and rank them by posting
"""
from __future__ import annotations

import io
import os
import re
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import arsenal_api  # noqa: E402
import auto_stories as auto  # noqa: E402
import news_filter  # noqa: E402
import post_stories as ig  # noqa: E402

KIND = "playerpost"
ACCOUNTS = [a.strip().lstrip("@").lower() for a in (os.environ.get("PLAYER_ACCOUNTS") or "").split(",") if a.strip()]
MAX_PER_DAY = int(os.environ.get("MAX_QUOTES_PER_DAY") or 4)
CHECK_EVERY = timedelta(minutes=float(os.environ.get("PLAYER_CHECK_MINUTES") or 15))
MAX_AGE = timedelta(hours=float(os.environ.get("PLAYER_POST_MAX_AGE_HOURS") or 12))
CAPTION_MAX = int(os.environ.get("CAPTION_MAX") or 280)
MIN_WORDS = 2

ADVERT = re.compile(r"#(?:ad|advert|advertisement|sponsored|spon|gifted|partner|paidpartnership|collab)\b|"
                    r"\bpaid partnership\b|\buse (?:my )?code\b|\bdiscount code\b|\blink in (?:my )?bio\b|"
                    r"\bshop now\b|\b\d{1,2}% off\b|\bpromo\b|\bgiveaway\b", re.I)
TAGS_ONLY = re.compile(r"(?:[#@][\w.]+|\s)+")


def log(msg: str) -> None:
    print(msg, flush=True)


# --------------------------------------------------------------------------- #
# Reading accounts (Business Discovery: public professional accounts only)
# --------------------------------------------------------------------------- #
_me: dict | None = None


def discover(username: str, media: int = 6) -> dict:
    """{username, name, profile_picture_url, followers_count, media_count, media: [...]}"""
    global _me
    if ig.LOGIN_TYPE != "Unified Login":
        raise ig.ApiError("Reading other accounts needs a Unified Login (Facebook) token, not an Instagram Login token")
    if _me is None:
        _me = ig.get_account()
    fields = (f"business_discovery.username({username}){{username,name,profile_picture_url,followers_count,"
              f"media_count,media.limit({media}){{id,caption,media_type,permalink,timestamp}}}}")
    data = ig.api("GET", _me["user_id"], {"fields": fields})
    bd = data.get("business_discovery") or {}
    bd["media"] = (bd.get("media") or {}).get("data") or []
    return bd


def parse_time(s: str) -> datetime | None:
    try:
        return datetime.strptime(s, "%Y-%m-%dT%H:%M:%S%z")
    except (TypeError, ValueError):
        return None


# --------------------------------------------------------------------------- #
# Which posts become stories
# --------------------------------------------------------------------------- #
def usable(caption: str) -> tuple[bool, str]:
    """(ok, reason it's left out). The caption itself is never changed."""
    cap = (caption or "").strip()
    if not cap:
        return False, "no caption"
    if ADVERT.search(cap):
        return False, "an advert or paid partnership"
    words = [w for w in re.findall(r"[^\W\d_][\w'’-]*", TAGS_ONLY.sub(" ", cap)) if len(w) > 1]
    if len(words) < MIN_WORDS:
        return False, "no words (only emoji, tags or mentions)"
    if len(cap) > CAPTION_MAX:
        return False, f"too long for a card ({len(cap)} characters; the bot doesn't shorten people's words)"
    return True, ""


def fetch_picture(url: str):
    if not url:
        return None
    from PIL import Image
    try:
        r = auto.requests.get(url, timeout=30)
        if r.status_code != 200:
            return None
        im = Image.open(io.BytesIO(r.content))
        im.load()
        return im
    except Exception:  # noqa: BLE001 - initials stand in for the picture
        return None


def story_data(acct: dict, post: dict, club_arts: list[dict]) -> dict:
    name = acct.get("name") or acct.get("username") or ""
    it = {"title": name, "people": [name.lower()] + ([name.split()[-1].lower()] if len(name.split()) > 1 else [])}
    photo, photo_wide = news_filter.club_photo_for(it, club_arts)
    return {"author_name": name, "author_handle": acct.get("username", ""), "post_text": (post.get("caption") or "").strip(),
            "avatar_url": acct.get("profile_picture_url", ""), "photo_url": photo, "photo_url_wide": photo_wide,
            "link": post.get("permalink", "")}


def run() -> int:
    if not ACCOUNTS:
        return 0
    if KIND not in auto.enabled_types():
        return 0
    state = auto.load_state()
    pp = state.setdefault("player_posts", {"seen": {}, "log": []})
    now = auto.now_utc()
    last = pp.get("last_check")
    if last and now - auto.parse_utc(last) < CHECK_EVERY:
        return 0
    pp["last_check"] = ig.iso(now)
    q = state.setdefault("quotes", {})
    today = now.astimezone(auto.UK).date().isoformat()
    if q.get("day") != today:
        q["day"], q["posted_today"] = today, 0
    club_arts = None
    had_final_error = False
    for username in ACCOUNTS:
        try:
            acct = discover(username)
        except (ig.ApiError, ig.StillProcessing) as e:
            log(f"⚠️  Player posts: couldn't read @{username}: {e}")
            continue
        media = acct.get("media") or []
        seen = pp["seen"].get(username)
        if seen is None:  # first look: don't post what's already there
            pp["seen"][username] = [m["id"] for m in media]
            log(f"Player posts: started watching @{username} ({acct.get('name', '')})")
            continue
        for post in reversed(media):  # oldest first
            if post["id"] in seen:
                continue
            seen.append(post["id"])
            pp["seen"][username] = seen[-50:]
            when = parse_time(post.get("timestamp", ""))
            entry = {"account": username, "link": post.get("permalink", ""), "caption": (post.get("caption") or "")[:140],
                     "at": ig.iso(now)}
            if when and now - when > MAX_AGE:
                pp["log"].append({**entry, "state": "skipped", "result": "older than 12 hours"})
                continue
            ok, why = usable(post.get("caption", ""))
            if not ok:
                pp["log"].append({**entry, "state": "skipped", "result": f"skipped: {why}"})
                log(f"Player posts: @{username} skipped ({why})")
                continue
            if q["posted_today"] >= MAX_PER_DAY:
                pp["log"].append({**entry, "state": "skipped", "result": f"skipped: today's {MAX_PER_DAY} quote stories are done"})
                continue
            if club_arts is None:
                try:
                    club_arts = arsenal_api.articles(50)
                except arsenal_api.ClubError:
                    club_arts = []
            data = story_data(acct, post, club_arts)
            rec = pp.setdefault("stories", {}).setdefault(post["id"], {})
            label = f"{data['author_name']}: {data['post_text'][:60]}"
            had_final_error |= auto.attempt(state, KIND, data, f"player-{post['id']}", rec, label,
                                            {"source": f"@{username}", "team": "men"})
            if rec.get("state") == "posted":
                q["posted_today"] += 1
            pp["log"].append({**entry, "state": rec.get("state", ""),
                              "result": "posted as a player post story" if rec.get("state") == "posted"
                              else (rec.get("error") or rec.get("state", ""))})
            auto.save_state(state)
    pp["log"] = pp["log"][-60:]
    auto.save_state(state)
    return 1 if had_final_error else 0


# --------------------------------------------------------------------------- #
# Ranking candidate accounts
# --------------------------------------------------------------------------- #
def rank(usernames: list[str]) -> int:
    """Confirm each username and rank by posts in the last 30 days (prints a table)."""
    if not ig.TOKEN:
        log("❌ IG_ACCESS_TOKEN is missing")
        return 1
    now = auto.now_utc()
    rows = []
    for u in usernames:
        u = u.strip().lstrip("@").lower()
        if not u:
            continue
        try:
            a = discover(u, media=30)
        except (ig.ApiError, ig.StillProcessing) as e:
            rows.append((u, None, str(e)[:90]))
            continue
        times = [t for t in (parse_time(m.get("timestamp", "")) for m in a.get("media", [])) if t]
        recent = sum(1 for t in times if now - t <= timedelta(days=30))
        usable_n = sum(1 for m in a.get("media", []) if usable(m.get("caption", ""))[0]
                       and (t := parse_time(m.get("timestamp", ""))) and now - t <= timedelta(days=30))
        rows.append((u, {"name": a.get("name", ""), "followers": a.get("followers_count") or 0, "recent": recent,
                         "usable": usable_n, "last": max(times).strftime("%d %b") if times else "never"}, ""))
    found = sorted([r for r in rows if r[1]], key=lambda r: (r[1]["usable"], r[1]["recent"]), reverse=True)
    log("Rank  Username                Name                         Followers   Posts (30 days)  Usable  Last post")
    for i, (u, d, _) in enumerate(found, 1):
        flag = "  ⚠️ few followers: is this the real account?" if d["followers"] < 50000 else ""
        log(f"{i:>4}  @{u:<22} {d['name'][:28]:<28} {d['followers']:>10,}   {d['recent']:>15}  {d['usable']:>6}  {d['last']}{flag}")
    for u, _, err in (r for r in rows if not r[1]):
        log(f"   –  @{u:<22} not readable: {err or 'not found'} (private, personal or misspelt)")
    top = [u for u, d, _ in found if d["followers"] >= 50000 and d["usable"] > 0][:5]
    if top:
        log(f"\nSuggested PLAYER_ACCOUNTS (most active, real-looking accounts): {','.join(top)}")
    log("Usable = posts with a caption the bot would turn into a story (not adverts, not just emoji).")
    return 0


if __name__ == "__main__":
    args = sys.argv[1:]
    if "--rank" in args:
        i = args.index("--rank")
        names = args[i + 1] if len(args) > i + 1 else ",".join(ACCOUNTS)
        sys.exit(rank(names.split(",")))
    sys.exit(run())
