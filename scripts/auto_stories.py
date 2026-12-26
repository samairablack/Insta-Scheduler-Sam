#!/usr/bin/env python3
"""
Automatic Arsenal stories, built from templates with live data.

Every run (every ~5 minutes in GitHub Actions) this checks:
  * Arsenal's matches, men and women
      - men's Premier League and Champions League: football-data.org
      - everything else (men's cups, all women's matches): arsenal.com's own match data
        (also covers the men's league matches if football-data.org is unavailable)
      - preview  : posted PREVIEW_HOURS (default 3) before kick-off
      - halftime : posted while the match is paused at half-time
      - fulltime : posted once the match is officially finished
      - milestone: comeback / streak / big win / clean sheet (at most one), a few minutes later
      - table    : league table around Arsenal, once the table includes the result
  * news feeds (RSS/Atom)
      - headline : one story for every new article

Women's stories use their own templates: templates/<type>-women.json.

For each story it fills the matching template (templates/<type>.json), renders
a JPEG, hosts it on the repo's "auto-media" branch, and publishes it to
Instagram. auto_state.json records what was posted so nothing posts twice.

Usage:
    python scripts/auto_stories.py                 # normal run
    python scripts/auto_stories.py --check         # test data sources
    python scripts/auto_stories.py --test fulltime # render (and optionally post) one story now
                                                   # (women's: --test fulltime-women)
        add --post to actually publish it; otherwise only the image link is printed

Environment variables:
    IG_ACCESS_TOKEN       Instagram token (same as the scheduler)
    FOOTBALL_DATA_TOKEN   free API key from football-data.org
    GITHUB_TOKEN, GITHUB_REPOSITORY   provided by GitHub Actions
    TEAM_ID               football-data.org team id (default 57 = Arsenal FC)
    NEWS_FEEDS            comma-separated RSS/Atom feeds or news web pages (e.g. https://www.arsenal.com/news/all/1)
    NEWS_KEYWORD          only use articles mentioning this word (optional)
    TIMEZONE              your time zone for kick-off times (default America/Toronto)
    CLUB_MEN_TEAM_ID, CLUB_WOMEN_TEAM_ID, CLUB_APP_VERSION   see scripts/arsenal_api.py
    PREVIEW_HOURS         hours before kick-off for the preview (default 3)
    MAX_NEWS_PER_RUN      cap on headline stories per run (default 3)
    DRY_RUN               "1" = render and save to ./out instead of posting
"""
from __future__ import annotations

import base64
import html
import io
import json
import os
import re
import string
import sys
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

import requests

sys.path.insert(0, str(Path(__file__).resolve().parent))
import arsenal_api  # noqa: E402  (arsenal.com match data: cups and the women's team)
import news_filter  # noqa: E402  (which news articles become headline stories)
import insights  # noqa: E402  (learning loop: registers posted stories)
import post_stories as ig  # noqa: E402  (Instagram API helpers)
import render  # noqa: E402
import webpage_news  # noqa: E402  (news from ordinary web pages, e.g. arsenal.com)

ROOT = Path(__file__).resolve().parent.parent
STATE_FILE = ROOT / "auto_state.json"
MATCH_TYPES = ("preview", "halftime", "fulltime")
MILESTONES = ("comeback", "streak", "bigwin", "cleansheet")  # priority order: at most one per match
CLUB_TYPES = ("goal", "lineup")  # made from the club's own Instagram posts (scripts/club_posts.py)
MEN_TYPES = MATCH_TYPES + ("headline", "playerpost") + MILESTONES + ("table",) + CLUB_TYPES
# playerpost: a player's own Instagram post as a story card (scripts/player_posts.py)
WOMEN_SUFFIX = "-women"
WOMEN_TYPES = tuple(k + WOMEN_SUFFIX for k in MATCH_TYPES + MILESTONES + ("table",) + CLUB_TYPES)
TYPES = MEN_TYPES + WOMEN_TYPES
TEAMS = ("men", "women")
TEAM_LABEL = {"men": "Arsenal", "women": "Arsenal Women"}
TABLE_COMPETITIONS = ("PL", "CL")
LEAGUE_STAGES = ("REGULAR_SEASON", "LEAGUE_STAGE", "GROUP_STAGE")
FOLLOW_UP_DELAY = timedelta(minutes=5)    # milestone/table stories come after the full-time story
TABLE_WINDOW = timedelta(hours=12)        # give up on the table if it isn't updated by then

FD_TOKEN = (os.environ.get("FOOTBALL_DATA_TOKEN") or "").strip()
TEAM_ID = int(os.environ.get("TEAM_ID") or 57)
# arsenal.com first (official), then news sites; the first site to carry a story wins
DEFAULT_FEEDS = ",".join([
    "https://www.arsenal.com/news",
    "https://feeds.bbci.co.uk/sport/football/teams/arsenal/rss.xml",
    "https://www.nytimes.com/athletic/rss/football/arsenal/",
    # Sky Sports' page can't be read (no article links) and the Guardian refuses automated
    # visits (HTTP 403), so they're left out.
])
NEWS_FEEDS = [u.strip() for u in (os.environ.get("NEWS_FEEDS") or DEFAULT_FEEDS).split(",") if u.strip()]
NEWS_KEYWORD = (os.environ.get("NEWS_KEYWORD") or "").strip().lower()
TZ = ZoneInfo(os.environ.get("TIMEZONE") or "America/Toronto")
UK = ZoneInfo("Europe/London")
EASTERN = ZoneInfo("America/New_York")
PREVIEW_HOURS = float(os.environ.get("PREVIEW_HOURS") or 3)
MAX_NEWS_PER_RUN = int(os.environ.get("MAX_NEWS_PER_RUN") or 3)
NEWS_MAX_AGE = timedelta(hours=float(os.environ.get("NEWS_MAX_AGE_HOURS") or 6))
MAX_NEWS_PER_DAY = int(os.environ.get("MAX_NEWS_PER_DAY") or 8)   # with several sites, don't flood stories
GH_TOKEN = (os.environ.get("GITHUB_TOKEN") or "").strip()
REPO = os.environ.get("GITHUB_REPOSITORY") or ""
DRY_RUN = (os.environ.get("DRY_RUN") or "").lower() in ("1", "true", "yes")
MAX_ATTEMPTS = 3
MEDIA_BRANCH = "auto-media"

# Safety windows: never post a story once its moment has clearly passed.
HALFTIME_WINDOW = timedelta(minutes=90)   # after kick-off; excludes pauses before extra time
# arsenal.com data without the match period: only call it half-time in this window after kick-off
HALFTIME_GUESS = (timedelta(minutes=45), timedelta(minutes=70))
FULLTIME_WINDOW = timedelta(hours=8)      # after kick-off
# Half-time and full-time normally come from the club's Instagram posts (club_posts.py).
# Then half-time isn't made from data at all, and full-time from data is only a back-up,
# posted if the club hasn't posted full-time within this long of the match ending.
CLUB_POSTS_ON = (os.environ.get("CLUB_POSTS") or "on").strip().lower() not in ("off", "0", "false", "no")
FULLTIME_BACKUP = timedelta(minutes=30)


def log(msg: str) -> None:
    print(msg, flush=True)


def now_utc() -> datetime:
    return datetime.now(timezone.utc)


# --------------------------------------------------------------------------- #
# State
# --------------------------------------------------------------------------- #
def load_state() -> dict:
    try:
        s = json.loads(STATE_FILE.read_text(encoding="utf-8") or "{}")
    except (FileNotFoundError, json.JSONDecodeError):
        s = {}
    s.setdefault("matches", {})
    s.setdefault("news", {"initialized": False, "seen": [], "pending": {}})
    s["news"].setdefault("pending", {})  # article id -> retry record
    s["news"].setdefault("seen", [])
    s.setdefault("posts", [])
    s.setdefault("variant_counts", {})
    s.setdefault("timing_counts", {})
    return s


def save_state(s: dict) -> None:
    # keep the file small: recent matches, recent article ids, last 60 posts
    cutoff = (now_utc() - timedelta(days=21)).isoformat()
    s["matches"] = {k: v for k, v in s["matches"].items() if v.get("kickoff", "9") >= cutoff}
    s["news"]["seen"] = s["news"]["seen"][-600:]
    seen = set(s["news"]["seen"])
    s["news"]["pending"] = {k: v for k, v in s["news"]["pending"].items() if k not in seen}
    s["posts"] = s["posts"][-60:]
    STATE_FILE.write_text(json.dumps(s, indent=2, sort_keys=True, ensure_ascii=False) + "\n", encoding="utf-8")


def add_post(s: dict, entry: dict) -> None:
    entry["at"] = ig.iso(now_utc())
    s["posts"].append(entry)


# --------------------------------------------------------------------------- #
# Formatting helpers
# --------------------------------------------------------------------------- #
def fmt_time(dt: datetime) -> str:
    return dt.strftime("%I:%M %p").lstrip("0")


def fmt_date(dt: datetime) -> str:
    return f"{dt.strftime('%a')} {dt.day} {dt.strftime('%b')}"


def fmt_date_long(dt: datetime) -> str:
    return f"{dt.strftime('%A')} {dt.day} {dt.strftime('%B')}"


def parse_utc(s: str) -> datetime:
    return datetime.fromisoformat(s.replace("Z", "+00:00")).astimezone(timezone.utc)


def kind_for(base: str, team: str) -> str:
    """Template/story type for a team: 'fulltime' -> 'fulltime-women' for the women's team."""
    return base + WOMEN_SUFFIX if team == "women" else base


def split_kind(kind: str) -> tuple[str, str]:
    """'fulltime-women' -> ('fulltime', 'women'); 'fulltime' -> ('fulltime', 'men')."""
    if kind.endswith(WOMEN_SUFFIX):
        return kind[: -len(WOMEN_SUFFIX)], "women"
    return kind, "men"


def team_of(m: dict) -> str:
    return m.get("team") or "men"


def match_key(m: dict) -> str:
    """One record per team per day, whichever source the match came from, so a match
    never gets the same story twice even if the source changes mid-match."""
    return f"{team_of(m)}-{m['utcDate'][:10]}"


# --------------------------------------------------------------------------- #
# Football data (football-data.org v4)
# --------------------------------------------------------------------------- #
FD_BASE = "https://api.football-data.org/v4"


class DataError(Exception):
    pass


def fd_get(path: str, params: dict | None = None) -> dict:
    try:
        r = requests.get(FD_BASE + path, params=params, headers={"X-Auth-Token": FD_TOKEN}, timeout=30)
    except requests.RequestException as e:
        raise DataError(f"Network error reaching football-data.org ({type(e).__name__})") from None
    if r.status_code == 429:
        raise DataError("football-data.org rate limit hit; will try again next run")
    if r.status_code != 200:
        try:
            msg = r.json().get("message", "")
        except ValueError:
            msg = r.text[:200]
        raise DataError(f"football-data.org HTTP {r.status_code}: {msg}")
    return r.json()


def fetch_matches(days_back: int = 1, days_ahead: int = 2) -> list[dict]:
    today = now_utc().date()
    data = fd_get(f"/teams/{TEAM_ID}/matches", {
        "dateFrom": (today - timedelta(days=days_back)).isoformat(),
        "dateTo": (today + timedelta(days=days_ahead)).isoformat(),
    })
    return data.get("matches", [])


def team_short(t: dict) -> str:
    return t.get("shortName") or t.get("name") or t.get("tla") or ""


def goals_by_side(m: dict, side_id) -> str:
    lines = []
    for g in m.get("goals") or []:
        if (g.get("team") or {}).get("id") != side_id:
            continue
        who = (g.get("scorer") or {}).get("name") or ""
        who = who.split()[-1] if who else ""
        minute = g.get("minute")
        extra = g.get("injuryTime")
        mark = f"{minute}+{extra}'" if extra else (f"{minute}'" if minute is not None else "")
        kind = " (pen)" if g.get("type") == "PENALTY" else (" (og)" if g.get("type") == "OWN" else "")
        lines.append(f"{who} {mark}{kind}".strip())
    return "\n".join(lines)


def match_scores(m: dict, kind: str) -> tuple:
    score = m.get("score") or {}
    if kind == "halftime":
        ht = score.get("halfTime") or {}
        return ht.get("home"), ht.get("away"), ""
    ft = score.get("fullTime") or {}
    home, away = ft.get("home"), ft.get("away")
    pens = score.get("penalties") or {}
    pen_text = ""
    if score.get("duration") == "PENALTY_SHOOTOUT" and pens.get("home") is not None:
        # fullTime includes shoot-out goals in football-data.org v4; show play score + pens
        reg, et = score.get("regularTime") or {}, score.get("extraTime") or {}
        if reg.get("home") is not None:
            home = (reg.get("home") or 0) + (et.get("home") or 0)
            away = (reg.get("away") or 0) + (et.get("away") or 0)
        else:
            home, away = home - pens["home"], away - pens["away"]
        pen_text = f"Pens {pens['home']}–{pens['away']}"
    return home, away, pen_text


def match_data(m: dict, kind: str) -> dict:
    home, away = m.get("homeTeam") or {}, m.get("awayTeam") or {}
    arsenal_home = home.get("id") == TEAM_ID
    us, opp = (home, away) if arsenal_home else (away, home)
    ko = parse_utc(m["utcDate"])
    ko_local, ko_uk, ko_et = ko.astimezone(TZ), ko.astimezone(UK), ko.astimezone(EASTERN)
    comp = m.get("competition") or {}
    h, a, pens = match_scores(m, kind) if kind != "preview" else (None, None, "")
    d = {
        "competition": comp.get("name", ""),
        "home_team": home.get("name", ""), "away_team": away.get("name", ""),
        "home_short": team_short(home), "away_short": team_short(away),
        "home_tla": home.get("tla", ""), "away_tla": away.get("tla", ""),
        "opponent": team_short(opp), "opponent_full": opp.get("name", ""),
        "home_away": "HOME" if arsenal_home else "AWAY",
        "matchday": f"Matchday {m['matchday']}" if m.get("matchday") else "",
        "date": fmt_date(ko_local), "date_long": fmt_date_long(ko_local),
        "kickoff_time": fmt_time(ko_local), "tz": ko_local.tzname() or "",
        "kickoff_uk": fmt_time(ko_uk), "venue": m.get("venue") or "",
        "kickoff_utc": f"{fmt_time(ko)} UTC", "kickoff_est": f"{fmt_time(ko_et)} {ko_et.tzname()}",
        "kickoff_times": f"{fmt_time(ko)} UTC · {fmt_time(ko_et)} {ko_et.tzname()}",
        "team": TEAM_LABEL[team_of(m)],
        "home_score": "" if h is None else str(h), "away_score": "" if a is None else str(a),
        "penalties": pens,
        "home_scorers": goals_by_side(m, home.get("id")), "away_scorers": goals_by_side(m, away.get("id")),
    }
    if h is not None and a is not None:
        ours, theirs = (h, a) if arsenal_home else (a, h)
        d["arsenal_score"], d["opponent_score"] = str(ours), str(theirs)
        d["score"] = f"{h}–{a}"
        if kind == "fulltime":
            if ours == theirs and pens:
                winner = (m.get("score") or {}).get("winner")
                us_side = "HOME_TEAM" if arsenal_home else "AWAY_TEAM"
                d["result"] = "WIN" if winner == us_side else ("LOSS" if winner else "DRAW")
            else:
                d["result"] = "WIN" if ours > theirs else ("LOSS" if ours < theirs else "DRAW")
    return d


def match_label(m: dict, d: dict, kind: str, team_prefix: bool = True) -> str:
    base = f"{d['home_short']} vs {d['away_short']}"
    if kind in ("halftime", "fulltime") and d.get("score"):
        base = f"{d['home_short']} {d['score']} {d['away_short']}"
    label = f"{base} ({d['competition']})"
    return f"Women: {label}" if team_prefix and team_of(m) == "women" else label


def table_label(m: dict, tdata: dict) -> str:
    label = f"Table: {string.capwords(tdata['table_title'].lower())}, {tdata['arsenal_position']}"
    return f"Women: {label}" if team_of(m) == "women" else label


def due_match_story(m: dict, kind: str, now: datetime, preview_hours: float = PREVIEW_HOURS) -> bool:
    status = m.get("status")
    ko = parse_utc(m["utcDate"])
    if kind == "preview":
        return status in ("SCHEDULED", "TIMED") and ko - timedelta(hours=preview_hours) <= now < ko
    if kind == "halftime":
        ht = (m.get("score") or {}).get("halfTime") or {}
        if m.get("halftime_guess") and not (ko + HALFTIME_GUESS[0] <= now < ko + HALFTIME_GUESS[1]):
            return False
        return status == "PAUSED" and now < ko + HALFTIME_WINDOW and ht.get("home") is not None
    if kind == "fulltime":
        ft = (m.get("score") or {}).get("fullTime") or {}
        return status in ("FINISHED", "AWARDED") and now < ko + FULLTIME_WINDOW and ft.get("home") is not None
    return False


# --------------------------------------------------------------------------- #
# Milestones and league tables
# --------------------------------------------------------------------------- #
def ordinal(n: int) -> str:
    return f"{n}{'th' if 10 <= n % 100 <= 20 else {1: 'st', 2: 'nd', 3: 'rd'}.get(n % 10, 'th')}"


def us_them(m: dict, part: str = "fullTime") -> tuple:
    """(Arsenal goals, opponent goals) for fullTime or halfTime; play score for shoot-outs."""
    arsenal_home = (m.get("homeTeam") or {}).get("id") == TEAM_ID
    if part == "fullTime":
        h, a, _ = match_scores(m, "fulltime")
    else:
        sc = (m.get("score") or {}).get("halfTime") or {}
        h, a = sc.get("home"), sc.get("away")
    if h is None or a is None:
        return None, None
    return (h, a) if arsenal_home else (a, h)


def outcome(m: dict) -> str | None:
    us, them = us_them(m)
    if us is None:
        return None
    if us == them:
        return "D"  # includes matches decided on penalties
    return "W" if us > them else "L"


def streak_counts(current: dict, recent: list[dict]) -> tuple[int, int]:
    """Consecutive wins and unbeaten matches ending with `current` (most recent first)."""
    ms = {str(x.get("id")): x for x in recent if x.get("status") in ("FINISHED", "AWARDED")}
    ms[str(current.get("id"))] = current
    ordered = sorted(ms.values(), key=lambda x: x["utcDate"], reverse=True)
    wins = unbeaten = 0
    win_open = unbeaten_open = True
    for x in ordered:
        o = outcome(x)
        if o is None:
            continue
        if win_open and o == "W":
            wins += 1
        else:
            win_open = False
        if unbeaten_open and o in ("W", "D"):
            unbeaten += 1
        else:
            unbeaten_open = False
        if not win_open and not unbeaten_open:
            break
    return wins, unbeaten


def streak_is_milestone(n: int, kind: str) -> bool:
    if kind == "wins":
        return n in (3, 5, 7, 10) or (n > 10 and n % 5 == 0)
    return n >= 5 and n % 5 == 0


def find_milestones(m: dict, recent: list[dict]) -> list[tuple[str, dict]]:
    """All milestones this result achieves, most notable first."""
    us, them = us_them(m)
    if us is None:
        return []
    ht_us, ht_them = us_them(m, "halfTime")
    opp = match_data(m, "fulltime")["opponent"]
    found = []
    if us > them and ht_us is not None and ht_us < ht_them:
        found.append(("comeback", {"milestone_title": "COMEBACK WIN",
                                   "milestone_text": f"From {ht_us}–{ht_them} down at half-time"}))
    wins, unbeaten = streak_counts(m, recent)
    if us > them and streak_is_milestone(wins, "wins"):
        found.append(("streak", {"milestone_title": f"{wins} WINS IN A ROW", "streak_count": str(wins),
                                 "milestone_text": f"{wins} straight wins"}))
    elif us >= them and streak_is_milestone(unbeaten, "unbeaten"):
        found.append(("streak", {"milestone_title": f"{unbeaten} UNBEATEN", "streak_count": str(unbeaten),
                                 "milestone_text": f"{unbeaten} matches without defeat"}))
    if us - them >= 3:
        found.append(("bigwin", {"milestone_title": "BIG WIN", "milestone_text": f"Won by {us - them} goals"}))
    if them == 0:
        found.append(("cleansheet", {"milestone_title": "CLEAN SHEET", "milestone_text": f"{opp} kept out"}))
    order = {k: i for i, k in enumerate(MILESTONES)}
    found.sort(key=lambda kv: order[kv[0]])
    return found


def fetch_recent_finished(team: str = "men", days: int = 150) -> list[dict]:
    """Finished matches of the last `days` days (for winning/unbeaten runs), all competitions."""
    today = now_utc().date()
    out: list[dict] = []
    if team == "men" and FD_TOKEN:
        try:
            out = fd_get(f"/teams/{TEAM_ID}/matches", {"status": "FINISHED",
                                                      "dateFrom": (today - timedelta(days=days)).isoformat(),
                                                      "dateTo": today.isoformat()}).get("matches", [])
        except DataError as e:
            log(f"⚠️  {e}")
    try:
        club = arsenal_api.fetch_fixtures(team, today - timedelta(days=days), today, TEAM_ID)
    except arsenal_api.ClubError as e:
        log(f"⚠️  {e}")
        club = []
    have = {m["utcDate"][:10] for m in out}
    out += [m for m in club if m.get("status") in ("FINISHED", "AWARDED") and m["utcDate"][:10] not in have]
    return out


def gather_matches(team: str, days_back: int = 1, days_ahead: int = 2) -> list[dict]:
    """The team's matches around today from every source. Men: football-data.org first,
    arsenal.com for any day it has nothing for (cups). Women: arsenal.com."""
    today = now_utc().date()
    out: list[dict] = []
    if team == "men" and FD_TOKEN:
        try:
            out = list(fetch_matches(days_back, days_ahead))
        except DataError as e:
            log(f"⚠️  {e}; using arsenal.com for men's matches this run")
        for m in out:
            m.setdefault("team", "men")
            m.setdefault("source", "fd")
    try:
        club = arsenal_api.fetch_fixtures(team, today - timedelta(days=days_back),
                                          today + timedelta(days=days_ahead), TEAM_ID)
    except arsenal_api.ClubError as e:
        log(f"⚠️  {e} ({team}'s matches from arsenal.com skipped this run)")
        club = []
    have = {m["utcDate"][:10] for m in out}
    out += [m for m in club if m["utcDate"][:10] not in have]
    return sorted(out, key=lambda m: m["utcDate"])


def table_source(m: dict) -> str | None:
    """Where the league table for this match comes from: 'fd', 'club' or None (no table)."""
    comp = m.get("competition") or {}
    if team_of(m) == "women":
        return "club" if comp.get("code") == "WSL" and comp.get("clubId") else None
    if comp.get("code") in TABLE_COMPETITIONS and (m.get("stage") or "REGULAR_SEASON") in LEAGUE_STAGES and FD_TOKEN:
        return "fd"
    return None


def table_data(m: dict) -> dict | None:
    """League table around Arsenal, or None if the table doesn't include this match yet."""
    comp = m.get("competition") or {}
    standings = fd_get(f"/competitions/{comp.get('code') or comp.get('id')}/standings").get("standings", [])
    table = None
    for st in standings:
        if st.get("type", "TOTAL") == "TOTAL" and any((r.get("team") or {}).get("id") == TEAM_ID for r in st.get("table", [])):
            table = st["table"]
            break
    if not table:
        return None
    played = fd_get(f"/teams/{TEAM_ID}/matches", {"competitions": comp.get("id"), "status": "FINISHED"}).get("matches", [])
    ours = next(r for r in table if (r.get("team") or {}).get("id") == TEAM_ID)
    if ours.get("playedGames", 0) < len(played):
        return None  # table not updated with today's result yet
    rows = [{"pos": r.get("position"), "team": team_short(r.get("team") or {}), "played": r.get("playedGames"),
             "won": r.get("won"), "draw": r.get("draw"), "lost": r.get("lost"), "gd": r.get("goalDifference", 0) or 0,
             "pts": r.get("points"), "us": r is ours} for r in table]
    return table_fields(m, rows, comp.get("name", ""))


def table_fields(m: dict, rows: list[dict], comp_name: str) -> dict:
    """Template fields for a 5-row window of the table around Arsenal."""
    idx = next(i for i, r in enumerate(rows) if r["us"])
    ours = rows[idx]
    start = max(0, min(idx - 2, len(rows) - 5))
    d = match_data(m, "fulltime")
    d.update({"table_title": f"{comp_name} table".upper(), "arsenal_position": ordinal(int(ours["pos"] or idx + 1)),
              "arsenal_points": str(ours["pts"] if ours["pts"] is not None else ""),
              "after_match": f"After {d['home_short']} {d.get('score', '')} {d['away_short']}"})

    def gd_text(gd) -> str:
        try:
            n = int(str(gd).replace("+", ""))
        except ValueError:
            return str(gd)
        return f"+{n}" if n > 0 else str(n)

    for i, r in enumerate(rows[start:start + 5], 1):
        d.update({f"row{i}_pos": str(r["pos"] or ""), f"row{i}_team": r["team"] or "",
                  f"row{i}_played": str(r["played"] if r["played"] is not None else ""),
                  f"row{i}_won": str(r["won"] if r["won"] is not None else ""),
                  f"row{i}_draw": str(r["draw"] if r["draw"] is not None else ""),
                  f"row{i}_lost": str(r["lost"] if r["lost"] is not None else ""),
                  f"row{i}_gd": gd_text(r["gd"]), f"row{i}_pts": str(r["pts"] if r["pts"] is not None else ""),
                  f"row{i}_us": "1" if r["us"] else ""})
    return d


def club_table_data(m: dict, ms: dict) -> dict | None:
    """League table from arsenal.com (women's league), or None if it doesn't include this match yet."""
    comp = m.get("competition") or {}
    ko = parse_utc(m["utcDate"])
    if "table_expected_played" not in ms:
        # how many league matches Arsenal have finished this season, this one included
        season = arsenal_api.fetch_fixtures(team_of(m), arsenal_api.season_start(ko), now_utc().date(), TEAM_ID)
        ms["table_expected_played"] = sum(
            1 for x in season if (x.get("competition") or {}).get("clubId") == comp.get("clubId")
            and x.get("status") in ("FINISHED", "AWARDED"))
    table = arsenal_api.league_table(comp.get("clubId"), arsenal_api.season_id(ko))
    ours = next((r for r in table if arsenal_api.is_arsenal_row(r)), None)
    if not ours or (ours.get("matchesPlayed") or 0) < ms["table_expected_played"]:
        return None  # table not updated with this result yet
    rows = [{"pos": r.get("rank"), "team": r.get("contestantShortName") or r.get("contestantName"),
             "played": r.get("matchesPlayed"), "won": r.get("matchesWon"), "draw": r.get("matchesDrawn"),
             "lost": r.get("matchesLost"), "gd": r.get("goaldifference") or 0, "pts": r.get("points"),
             "us": r is ours} for r in table]
    return table_fields(m, rows, comp.get("name", ""))


SAMPLE_MILESTONES = {
    "comeback": {"milestone_title": "COMEBACK WIN", "milestone_text": "From 0–1 down at half-time"},
    "streak": {"milestone_title": "5 WINS IN A ROW", "milestone_text": "5 straight wins", "streak_count": "5"},
    "bigwin": {"milestone_title": "BIG WIN", "milestone_text": "Won by 3 goals"},
    "cleansheet": {"milestone_title": "CLEAN SHEET", "milestone_text": "Opponents kept out"},
}


def match_finished_at(ms: dict, now: datetime) -> datetime:
    ft = ms.get("fulltime") or {}
    t = ft.get("posted_at") or ms.get("finished_seen_at")
    return parse_utc(t) if t else now


# --------------------------------------------------------------------------- #
# News feeds
# --------------------------------------------------------------------------- #
TAG = re.compile(r"<[^>]+>")


def clean(s: str) -> str:
    return re.sub(r"\s+", " ", html.unescape(TAG.sub("", s or ""))).strip()


CLUB_FEED_SUFFIX = " (club data)"


def club_news_team(url: str) -> str | None | bool:
    """For an arsenal.com news page: which team it lists ('men', 'women' or None for all).
    False for any other address."""
    from urllib.parse import urlsplit
    u = urlsplit(url)
    if u.netloc.lower().removeprefix("www.") != "arsenal.com" or not u.path.startswith("/news"):
        return False
    parts = [p for p in u.path.split("/") if p]
    return parts[1] if len(parts) > 1 and parts[1] in ("men", "women") else None


GALLERY = re.compile(r"^(?:photo )?galler(?:y|ies)\b|\bgallery:|\bphoto galler|\bsnaps\b|\bin pictures\b|\bpics\b", re.I)


def club_article_wanted(a: dict) -> bool:
    """Headline stories from arsenal.com: men's and women's team articles only
    (no academy, club or foundation articles, and no photo galleries)."""
    if a.get("team") not in ("men", "women"):
        return False
    if GALLERY.search(a.get("title", "")) or any("galler" in t.lower() for t in a.get("tags", [])):
        return False
    return True


def short_summary(text: str, limit: int = 150) -> str:
    """Up to `limit` characters, cut at the end of a sentence if possible, else at a word."""
    text = " ".join((text or "").split())
    if len(text) <= limit:
        return text
    cut = text[:limit + 1]
    end = max(cut.rfind(". "), cut.rfind("! "), cut.rfind("? "), cut.rfind(".\u201d "), cut.rfind(".\" "))
    if end >= limit * 0.4:
        return cut[:end + 1].strip()
    space = cut.rfind(" ")
    return cut[:space if space > 0 else limit].rstrip(" ,;:–-") + "…"


def fetch_news(sources: list[str] | None = None) -> list[dict]:
    """Articles from every source in NEWS_FEEDS, oldest first. Each source can be an
    RSS/Atom feed or an ordinary news web page; the type is detected automatically."""
    import feedparser
    items = []
    for url in sources or NEWS_FEEDS:
        team = club_news_team(url)
        if team is not False:
            # arsenal.com builds its news list with JavaScript, so read the list it loads instead
            try:
                arts = arsenal_api.articles(24)
            except arsenal_api.ClubError as e:
                log(f"⚠️  News source unavailable: {url}: {e}")
                continue
            for a in reversed(arts):  # newest first on the site; newest last here
                if team and a["team"] != team:
                    continue
                if not club_article_wanted(a):
                    continue
                r = a["renditions"]
                items.append({"id": a["id"], "link": a["link"], "title": a["title"], "source": "Arsenal.com",
                              "published": None, "feed": url + CLUB_FEED_SUFFIX, "from_page": True, "club": True,
                              "image": r.get("portrait_1080_1920") or a["image"],
                              "image_wide": r.get("landscape_1920_1080") or r.get("xxl_landscape") or a["image"]})
            continue
        try:
            r = webpage_news.get(url)
        except webpage_news.FetchError as e:
            log(f"⚠️  News source unavailable: {url}: {e}")
            continue
        if webpage_news.looks_like_html(r.content, r.headers.get("content-type", "")):
            page = webpage_news.parse_listing(r.text, url)
            if not page:
                log(f"⚠️  No article links found on {url}")
            label = webpage_news.site_label(url)
            # page order is newest first; reverse so the newest ends up last
            for it in reversed(page):
                items.append({**it, "source": label, "published": None, "feed": url, "from_page": True})
            continue
        feed = feedparser.parse(r.content)
        source = clean(feed.feed.get("title", "")) or webpage_news.site_label(url)
        source = re.split(r"\s+[-|–]\s+", source)[0]
        for e in feed.entries:
            title = clean(e.get("title", ""))
            if not title:
                continue
            text = f"{title} {clean(e.get('summary', ''))}".lower()
            if NEWS_KEYWORD and NEWS_KEYWORD not in text:
                continue
            uid = e.get("id") or e.get("link") or title
            pub = e.get("published_parsed") or e.get("updated_parsed")
            published = datetime(*pub[:6], tzinfo=timezone.utc) if pub else None
            image = ""
            for key in ("media_content", "media_thumbnail"):
                for media in e.get(key) or []:
                    image = image or media.get("url", "")
            for enc in e.get("enclosures") or []:
                if not image and str(enc.get("type", "")).startswith("image"):
                    image = enc.get("href", "")
            items.append({"id": uid, "title": title, "link": e.get("link", ""), "source": source,
                          "published": published, "feed": url, "summary": clean(e.get("summary", "")),
                          "image": image})
    # de-duplicate by id, oldest first (articles without a date keep their page order, as newest)
    seen, out = set(), []
    for it in sorted(items, key=lambda i: i["published"] or now_utc()):
        if it["id"] not in seen:
            seen.add(it["id"])
            out.append(it)
    return out


def add_page_details(it: dict) -> None:
    """For articles found on a web page: read the proper headline and publish time."""
    if not it.get("from_page") or it.get("detailed"):
        return
    try:
        d = webpage_news.article_details(it["link"])
    except webpage_news.FetchError as e:
        log(f"   couldn't open the article page ({e}); using the headline from the news page")
        d = {}
    # the club's own article list has clean titles; for other pages the article's title is better
    it["title"] = (it.get("title") if it.get("club") else None) or d.get("title") or it.get("title") or ""
    it["published"] = d.get("published") or it.get("published")
    it["summary"] = it.get("summary") or d.get("description") or ""
    it["image"] = it.get("image") or d.get("image") or ""
    if d.get("site"):
        it["source"] = d["site"]
    if NEWS_KEYWORD and NEWS_KEYWORD not in it["title"].lower():
        it["skip"] = True
    it["detailed"] = True


def news_context() -> tuple[list[str], list[dict]]:
    """(player names, recent arsenal.com articles) for the news filter and club photos."""
    try:
        arts = arsenal_api.articles(50)
    except arsenal_api.ClubError as e:
        log(f"⚠️  arsenal.com articles (for news filtering): {e}")
        arts = []
    try:
        from club_posts import known_names
        names = known_names()
    except Exception:  # noqa: BLE001 - names only sharpen the filter
        names = []
    return names, arts


def news_data(it: dict) -> dict:
    pub = (it["published"] or now_utc()).astimezone(TZ)
    return {"headline": it["title"], "summary": short_summary(it.get("summary", "")),
            "photo_url": it.get("image") or "", "photo_url_wide": it.get("image_wide") or it.get("image") or "",
            "source": it["source"], "source_credit": f"via {it['source']}" if it.get("source") else "",
            "published": f"{pub.day} {pub.strftime('%b')}, {fmt_time(pub)}",
            "date": fmt_date(pub), "time": fmt_time(pub)}


# --------------------------------------------------------------------------- #
# Image hosting: one-file commits on an "auto-media" branch (history is replaced
# every time, so the repo doesn't grow). Instagram downloads from raw.githubusercontent.com.
# --------------------------------------------------------------------------- #
def gh(method: str, path: str, body: dict | None = None) -> requests.Response:
    return requests.request(method, f"https://api.github.com/repos/{REPO}{path}", json=body, timeout=60, headers={
        "Authorization": f"Bearer {GH_TOKEN}", "Accept": "application/vnd.github+json",
        "X-GitHub-Api-Version": "2022-11-28"})


def host_image(jpeg: bytes, name: str) -> str:
    return host_images([(jpeg, name)])[0]


def host_images(files: list[tuple[bytes, str]]) -> list[str]:
    """Upload images in one commit on the media branch; returns their public URLs."""
    if not (GH_TOKEN and REPO):
        raise ig.ApiError("GITHUB_TOKEN/GITHUB_REPOSITORY missing; can't host the image")
    entries = []
    for jpeg, name in files:
        blob = gh("POST", "/git/blobs", {"content": base64.b64encode(jpeg).decode(), "encoding": "base64"})
        if not blob.ok:
            raise ig.ApiError(f"Couldn't upload image to GitHub (HTTP {blob.status_code})")
        entries.append({"path": name, "mode": "100644", "type": "blob", "sha": blob.json().get("sha")})
    names = ", ".join(n for _, n in files)
    tree = gh("POST", "/git/trees", {"tree": entries})
    commit = gh("POST", "/git/commits", {"message": f"Auto media {names}", "tree": tree.json().get("sha"),
                                         "parents": []}) if tree.ok else tree
    if not commit.ok:
        raise ig.ApiError(f"Couldn't upload image to GitHub (HTTP {commit.status_code})")
    sha = commit.json()["sha"]
    ref = gh("PATCH", f"/git/refs/heads/{MEDIA_BRANCH}", {"sha": sha, "force": True})
    if ref.status_code in (404, 422):
        ref = gh("POST", "/git/refs", {"ref": f"refs/heads/{MEDIA_BRANCH}", "sha": sha})
    if not ref.ok:
        raise ig.ApiError(f"Couldn't update the {MEDIA_BRANCH} branch (HTTP {ref.status_code})")
    urls = [f"https://raw.githubusercontent.com/{REPO}/{sha}/{name}" for _, name in files]
    for url in urls:
        for _ in range(12):  # wait until it's downloadable
            try:
                if requests.head(url, timeout=15).status_code == 200:
                    break
            except requests.RequestException:
                pass
            time.sleep(5)
    return urls


# --------------------------------------------------------------------------- #
# Experiments: A/B template versions and preview timing
# --------------------------------------------------------------------------- #
def b_version_active(kind: str) -> bool:
    t = render.load_template(f"{kind}-b")
    return bool(t and t.get("enabled"))


def choose_variant(state: dict, kind: str) -> str:
    """Alternate between A and B while a B version is switched on."""
    if not b_version_active(kind):
        return "A"
    c = state["variant_counts"].setdefault(kind, {"A": 0, "B": 0})
    return "B" if c.get("B", 0) < c.get("A", 0) else "A"


def preview_hours_for_match(state: dict, ms: dict) -> float:
    """Each match gets one lead time; during a timing test, alternate between the two values."""
    if "preview_hours" in ms:
        return ms["preview_hours"]
    settings = insights.load_settings()
    base = float(settings.get("preview_hours") or PREVIEW_HOURS)
    test = settings.get("preview_hours_test")
    value = base
    if test:
        test = float(test)
        c = state["timing_counts"]
        value = test if c.get(f"{test:g}", 0) < c.get(f"{base:g}", 0) else base
    ms["preview_hours"] = value
    return value


# --------------------------------------------------------------------------- #
# Producing one story
# --------------------------------------------------------------------------- #
class Ctx:
    ig_id: str | None = None


def fetch_photo(url: str | None):
    """The article's picture for photo templates; None (template's own background) if unavailable."""
    if not url:
        return None
    from PIL import Image
    try:
        r = requests.get(url, headers=webpage_news.HEADERS, timeout=30)
        if r.status_code != 200:
            raise ValueError(f"HTTP {r.status_code}")
        im = Image.open(io.BytesIO(r.content))
        im.load()
        return im
    except Exception as e:  # noqa: BLE001 - fall back to the template's background
        log(f"   couldn't load the article photo ({e}); using the template's background")
        return None


def make_story(kind: str, data: dict, key: str, rec: dict, post: bool = True) -> str | None:
    """Render, host and (optionally) publish. Updates rec. Returns image URL."""
    variant = rec.get("variant", "A")
    tpl = (render.load_template(f"{kind}-b") if variant == "B" else None) or render.load_template(kind)
    if tpl is None:
        raise ig.ApiError(f"Template templates/{kind}.json is missing")
    is_motion = render.has_motion(tpl)  # a photo template made into a short video (headline version B)
    is_video = render.has_video(tpl) or is_motion
    safe = re.sub(r"[^A-Za-z0-9_-]+", "-", key)[:60]
    name = f"{kind}-{safe}-{int(time.time())}.{'mp4' if is_video else 'jpg'}"
    resuming = bool(rec.get("container_id") and rec.get("image_url"))
    if resuming:
        media = b""
    elif is_motion:
        area = render.photo_area(tpl)
        wide = bool(area) and area["w"] >= area["h"]
        photo = fetch_photo((data.get("photo_url_wide") if wide else None) or data.get("photo_url"))
        try:
            media = render.render_motion(tpl, data, photo)
        except RuntimeError as e:
            raise ig.ApiError(str(e)) from None
    elif is_video:
        try:
            media = render.render_video(tpl, data)
        except RuntimeError as e:
            raise ig.ApiError(str(e)) from None
    else:
        photo = None
        if tpl.get("card"):  # social-post card: the author's profile picture (not saved in state)
            data = {**data, "_avatar": fetch_photo(data.get("avatar_url"))}
        if tpl.get("photo"):
            # a wide photo area (e.g. a window at the top of the design) gets the landscape version
            area = render.photo_area(tpl)
            wide = bool(area) and area["w"] >= area["h"]
            photo = fetch_photo((data.get("photo_url_wide") if wide else None) or data.get("photo_url"))
        media = render.render_jpeg(tpl, data, photo=photo)
    if DRY_RUN:
        out = ROOT / "out"
        out.mkdir(exist_ok=True)
        (out / name).write_bytes(media)
        log(f"   DRY RUN: saved out/{name}")
        rec.update(state="dry-run")
        return None
    url = rec.get("image_url") if resuming else None
    url = url or host_image(media, name)
    rec["image_url"] = url
    if not post:
        return url
    if not Ctx.ig_id:
        acct = ig.get_account()
        Ctx.ig_id = acct["user_id"]
    media_id = ig.publish_story(rec, Ctx.ig_id, url, is_video=is_video or url.endswith(".mp4"))
    rec.update(state="posted", posted_at=ig.iso(now_utc()), error=None)
    rec.pop("container_id", None)
    if media_id:
        rec["media_id"] = media_id
    return url


def attempt(state: dict, kind: str, data: dict, key: str, rec: dict, label: str, meta: dict | None = None) -> bool:
    """Try to produce a story; handles retries. Returns True if an error became final."""
    rec.setdefault("variant", choose_variant(state, kind))
    log(f"→ {kind}{' (version B)' if rec['variant'] == 'B' else ''}: {label}")
    try:
        make_story(kind, data, key, rec)
    except ig.StillProcessing:
        rec.update(state="processing", error="Instagram still processing; will check next run")
        log("   still processing")
        return False
    except (ig.ApiError, DataError, OSError) as e:
        rec["attempts"] = int(rec.get("attempts", 0)) + 1
        final = rec["attempts"] >= MAX_ATTEMPTS
        rec.update(state="failed" if final else "retrying", error=str(e))
        log(f"   {'FAILED' if final else 'error, will retry'}: {e}")
        if final:
            add_post(state, {"type": kind, "key": key, "label": label, "state": "failed", "error": str(e),
                             "image_url": rec.get("image_url")})
        return final
    if rec.get("state") == "posted":
        log("   ✅ posted")
        add_post(state, {"type": kind, "key": key, "label": label, "state": "posted", "variant": rec["variant"],
                         "image_url": rec.get("image_url"), "media_id": rec.get("media_id")})
        c = state["variant_counts"].setdefault(kind, {"A": 0, "B": 0})
        c[rec["variant"]] = c.get(rec["variant"], 0) + 1
        if kind == "preview" and meta and meta.get("preview_hours") is not None:
            tc = state["timing_counts"]
            tc[f"{meta['preview_hours']:g}"] = tc.get(f"{meta['preview_hours']:g}", 0) + 1
        insights.register(rec.get("media_id"), {"source": "auto", "type": kind, "variant": rec["variant"],
                                                "label": label, "posted_at": rec.get("posted_at"), **(meta or {})})
    return False


# --------------------------------------------------------------------------- #
# Main flows
# --------------------------------------------------------------------------- #
def enabled_types() -> list[str]:
    out = []
    for k in TYPES:
        t = render.load_template(k)
        if t and t.get("enabled"):
            out.append(k)
    return out


def run_team_matches(state: dict, now: datetime, team: str, match_kinds: list[str],
                     milestone_kinds: list[str], table_on: bool) -> bool:
    """Match stories for one team. Kinds here are base names (preview, fulltime, ...)."""
    had_final_error = False
    recent: list[dict] | None = None
    for m in gather_matches(team):
        mid = match_key(m)
        ms = state["matches"].setdefault(mid, {})
        ms["kickoff"] = m.get("utcDate", "")
        ko = parse_utc(m["utcDate"])
        if m.get("status") in ("FINISHED", "AWARDED") and now < ko + FULLTIME_WINDOW:
            ms.setdefault("finished_seen_at", ig.iso(now))
        for base in match_kinds:
            rec = ms.setdefault(base, {})
            if rec.get("state") in ("posted", "failed", "processing") and rec.get("source"):
                continue  # made from the club's Instagram post
            if rec.get("state") in ("posted", "failed"):
                continue
            if CLUB_POSTS_ON and base == "halftime":
                continue  # comes from the club's Instagram post
            if CLUB_POSTS_ON and base == "fulltime" and rec.get("state") != "processing":
                seen = ms.get("finished_seen_at")
                if not seen or (now < parse_utc(seen) + FULLTIME_BACKUP and not ms.get("result_post_seen_at")):
                    continue  # give the club's own full-time post time to arrive first (unless it came
                    # without a score: club_posts.py sets result_post_seen_at, and the score comes from data)
            upcoming = m.get("status") in ("SCHEDULED", "TIMED")
            hours = PREVIEW_HOURS
            if base == "preview" and upcoming:
                # the preview-timing experiment runs on men's previews; women's use the main setting
                hours = preview_hours_for_match(state, ms) if team == "men" else \
                    ms.setdefault("preview_hours", float(insights.load_settings().get("preview_hours") or PREVIEW_HOURS))
            if not due_match_story(m, base, now, hours) and rec.get("state") != "processing":
                continue
            data = match_data(m, base)
            if base in ("halftime", "fulltime") and not data.get("score"):
                continue  # no score yet: data looks stale, wait
            meta = {"match_id": mid, "competition": data["competition"], "team": team}
            if base == "preview":
                meta["preview_hours"] = hours
            had_final_error |= attempt(state, kind_for(base, team), data, f"{mid}-{base}", rec,
                                       match_label(m, data, base), meta)
            save_state(state)

        # ---- follow-ups after full-time: one milestone, then the league table ----
        finished = m.get("status") in ("FINISHED", "AWARDED") and now < ko + FULLTIME_WINDOW
        if not finished:
            continue
        ms.setdefault("finished_seen_at", ig.iso(now))
        if "fulltime" in match_kinds and (ms.get("fulltime") or {}).get("state") not in ("posted", "failed"):
            continue  # wait for the full-time story first
        if now < match_finished_at(ms, now) + FOLLOW_UP_DELAY:
            continue
        full = match_data(m, "fulltime")
        meta = {"match_id": mid, "competition": full["competition"], "team": team}
        if milestone_kinds and (ms.get("milestone") or {}).get("state") not in ("posted", "failed", "none"):
            rec = ms.setdefault("milestone", {})
            if not rec.get("kind"):
                if recent is None:
                    recent = fetch_recent_finished(team)
                options = [(k, d) for k, d in find_milestones(m, recent) if k in milestone_kinds]
                if not options:
                    rec["state"] = "none"
                else:
                    rec["kind"], rec["fields"] = options[0]
            if rec.get("kind"):
                data = {**full, **rec["fields"]}
                label = f"{rec['fields']['milestone_title'].title()}: {match_label(m, full, 'fulltime', False)}"
                if team == "women":
                    label = f"Women: {label}"
                had_final_error |= attempt(state, kind_for(rec["kind"], team), data, f"{mid}-{rec['kind']}",
                                           rec, label, meta)
                save_state(state)
        source = table_source(m) if table_on else None
        if source:
            rec = ms.setdefault("table", {})
            if rec.get("state") in ("posted", "failed", "missed"):
                continue
            if milestone_kinds and (ms.get("milestone") or {}).get("state") not in ("posted", "failed", "none"):
                continue  # milestone goes first
            if now > ko + TABLE_WINDOW:
                rec["state"] = "missed"
                continue
            try:
                if rec.get("state") == "processing":
                    tdata = rec.get("fields")
                else:
                    tdata = club_table_data(m, ms) if source == "club" else table_data(m)
            except (DataError, arsenal_api.ClubError) as e:
                log(f"⚠️  {e}")
                continue
            if not tdata:
                rec["state"] = "waiting"
                log(f"   table for {match_label(m, full, 'fulltime')}: waiting for it to include this match")
                continue
            rec["fields"] = tdata
            had_final_error |= attempt(state, kind_for("table", team), tdata, f"{mid}-table", rec,
                                       table_label(m, tdata), meta)
            save_state(state)
    return had_final_error


def run() -> int:
    kinds = enabled_types()
    if not kinds:
        log("No auto-story templates are enabled.")
        return 0
    if not DRY_RUN and not ig.TOKEN:
        log("IG_ACCESS_TOKEN is not set.")
        return 1
    state = load_state()
    now = now_utc()
    had_final_error = False

    # ---- matches (men's and women's teams) ----
    for team in TEAMS:
        match_kinds = [b for b in MATCH_TYPES if kind_for(b, team) in kinds]
        milestone_kinds = [b for b in MILESTONES if kind_for(b, team) in kinds]
        table_on = kind_for("table", team) in kinds
        if not (match_kinds or milestone_kinds or table_on):
            continue
        if team == "men" and not FD_TOKEN:
            log("ℹ️  FOOTBALL_DATA_TOKEN is not set; all men's matches come from arsenal.com.")
        had_final_error |= run_team_matches(state, now, team, match_kinds, milestone_kinds, table_on)

    # ---- news ----
    if "headline" in kinds:
        news = state["news"]
        items = fetch_news()
        # A source seen for the first time (first run, or a new link in NEWS_FEEDS): only
        # record what's already there, so you don't get a burst of old headlines.
        known = news.setdefault("sources", [])
        for src in dict.fromkeys(i["feed"] for i in items):
            if src not in known:
                ids = [i["id"] for i in items if i["feed"] == src]
                news["seen"].extend(ids)
                known.append(src)
                log(f"News: new source {src}; marked its {len(ids)} existing articles as already seen.")
        news["initialized"] = True
        seen = set(news["seen"])
        fresh = [i for i in items if i["id"] not in seen]
        posted_now = 0
        names, club_arts = news_context() if fresh else ([], [])
        today = now.astimezone(UK).date().isoformat()
        if news.get("day") != today:
            news["day"], news["posted_today"] = today, 0
        for it in fresh:
            if posted_now >= MAX_NEWS_PER_RUN or news["posted_today"] >= MAX_NEWS_PER_DAY:
                break  # the rest wait for the next run (or tomorrow)
            add_page_details(it)
            too_old = it["published"] and now - it["published"] > NEWS_MAX_AGE
            if too_old or it.get("skip") or not it["title"]:
                news["seen"].append(it["id"])
                continue
            it["_names"] = names
            keep, why = news_filter.is_club_update(it)
            dup = news_filter.duplicate_of(it, news.setdefault("recent", []), names, now) if keep else None
            if not keep or dup:
                news["seen"].append(it["id"])
                log(f"News: skipped \"{it['title']}\" ({it['source']}): "
                    + (why if not keep else f"same story as \"{dup['title']}\" ({dup.get('source', '')})"))
                continue
            if not it.get("club"):
                if news_filter.NEWS_PHOTOS == "club":
                    it["image"], it["image_wide"] = news_filter.club_photo_for(it, club_arts)
                elif news_filter.NEWS_PHOTOS == "none":
                    it["image"] = it["image_wide"] = ""
            rec = news["pending"].setdefault(it["id"], {})
            final = attempt(state, "headline", news_data(it), it["id"], rec, it["title"])
            if rec.get("state") in ("posted", "dry-run"):
                news["recent"] = news_filter.remember(news["recent"], it, now)
                news["posted_today"] += 1
            posted_now += 1
            if rec.get("state") in ("posted", "dry-run") or final:
                news["seen"].append(it["id"])
                news["pending"].pop(it["id"], None)
            had_final_error |= final
            save_state(state)

    save_state(state)
    return 1 if had_final_error else 0


def describe_next(m: dict) -> str:
    d = match_data(m, "preview")
    when = f"{d['date']} (time to be confirmed)" if m.get("status") == "TBC" else f"{d['date']}, {d['kickoff_times']}"
    return f"{d['home_short']} vs {d['away_short']}, {d['competition']}, {when}"


def check() -> int:
    ok = True
    kinds = enabled_types()
    log(f"Enabled auto-story templates: {', '.join(kinds) or 'none'}")
    today = now_utc().date()
    if not FD_TOKEN:
        log("ℹ️  FOOTBALL_DATA_TOKEN secret is not set: men's Premier League and Champions League "
            "matches will come from arsenal.com instead.")
    else:
        try:
            team = fd_get(f"/teams/{TEAM_ID}")
            log(f"✅ football-data.org: team {TEAM_ID} = {team.get('name')}")
            ms = [m for m in fetch_matches(days_back=0, days_ahead=21)
                  if m.get("status") in ("SCHEDULED", "TIMED", "IN_PLAY", "PAUSED")]
            if ms:
                log(f"✅ Next match (football-data.org): {describe_next(ms[0])}")
            else:
                log("ℹ️  No matches in the next 3 weeks in the free competitions "
                    "(Premier League and Champions League).")
        except DataError as e:
            log(f"❌ {e}")
            ok = False
    for team in TEAMS:
        name = "men's team" if team == "men" else "women's team"
        try:
            ms = arsenal_api.fetch_fixtures(team, today, today + timedelta(days=30), TEAM_ID)
            nxt = [m for m in ms if m.get("status") in ("TIMED", "TBC", "IN_PLAY", "PAUSED")]
            if nxt:
                log(f"✅ arsenal.com, {name}: next match {describe_next(nxt[0])}")
            else:
                log(f"✅ arsenal.com, {name}: connected; no matches in the next 30 days")
        except arsenal_api.ClubError as e:
            log(f"❌ arsenal.com, {name}: {e}")
            ok = False
    try:
        wsl = next((m["competition"]["clubId"] for m in arsenal_api.fetch_fixtures(
            "women", today - timedelta(days=60), today + timedelta(days=60), TEAM_ID)
            if m["competition"].get("code") == "WSL"), None)
        if wsl:
            table = arsenal_api.league_table(wsl, arsenal_api.season_id(today))
            ours = next((r for r in table if arsenal_api.is_arsenal_row(r)), None)
            if ours:
                log(f"✅ arsenal.com, women's league table: Arsenal {ordinal(ours.get('rank') or 0)}, "
                    f"{ours.get('points')} pts from {ours.get('matchesPlayed')} games")
            else:
                log("⚠️  arsenal.com, women's league table: Arsenal not found in it")
    except arsenal_api.ClubError as e:
        log(f"❌ arsenal.com, women's league table: {e}")
        ok = False
    try:
        arts = arsenal_api.articles(50)
        for team in TEAMS:
            pick = next((x for x in arts if x["team"] == team and x["image"]
                         and not re.search(r"fixture|16x9|ticket|graphic|lineup|matchday", x["image"].rsplit("/", 1)[-1])), None)
            log(f"✅ arsenal.com photo for the {team}'s feed slide: " + (f"from \"{pick['title']}\"" if pick
                else "none among the latest articles (the template's photo will be used)"))
    except arsenal_api.ClubError as e:
        log(f"❌ arsenal.com articles: {e}")
        ok = False
    items = fetch_news()
    if items:
        add_page_details(items[-1])
        log(f"✅ News: {len(items)} article(s). Latest: {items[-1]['title']} ({items[-1]['source']})")
        names, _ = news_context()
        for src in NEWS_FEEDS:
            got = [i for i in items if i["feed"] in (src, src + CLUB_FEED_SUFFIX)]
            kept, dropped = [], []
            for i in got:
                keep, why = news_filter.is_club_update({**i, "_names": names})
                (kept if keep else dropped).append((i["title"], why))
            log(f"   {src}: {len(got)} article(s), {len(kept)} club update(s)" + ("  ⚠️ nothing found" if not got else ""))
            for t, _ in kept[-3:]:
                log(f"      ✓ {t}")
            for t, why in dropped[-3:]:
                log(f"      ✗ {t}  ({why})")
        log(f"   Photos for news sites' stories: {news_filter.NEWS_PHOTOS} (NEWS_PHOTOS)")
    else:
        log("⚠️  No news articles found. Check the NEWS_FEEDS variable.")
        ok = False
    return 0 if ok else 2


def test(kind: str, post: bool) -> int:
    if kind not in TYPES:
        log(f"Unknown type {kind}; use one of {', '.join(TYPES)}")
        return 2
    base, team = split_kind(kind)
    if base == "playerpost":
        import player_posts
        if not player_posts.ACCOUNTS:
            log("Set the PLAYER_ACCOUNTS variable first (Actions → Check player accounts helps pick them).")
            return 1
        data = label = None
        try:
            arts = arsenal_api.articles(50)
        except arsenal_api.ClubError:
            arts = []
        for u in player_posts.ACCOUNTS:
            try:
                acct = player_posts.discover(u)
            except (ig.ApiError, ig.StillProcessing) as e:
                log(f"⚠️  @{u}: {e}")
                continue
            post = next((m for m in acct["media"] if player_posts.usable(m.get("caption", ""))[0]), None)
            if post:
                data = player_posts.story_data(acct, post, arts)
                label = f"{data['author_name']}: {data['post_text'][:60]}"
                break
        if not data:
            log("None of the PLAYER_ACCOUNTS has a recent post the bot would use.")
            return 1
    elif base == "headline":
        items = fetch_news()
        if not items:
            log("No articles found.")
            return 1
        names, club_arts = news_context()
        keep = [i for i in items if news_filter.is_club_update({**i, "_names": names})[0]]
        if not keep:
            log(f"None of the {len(items)} latest articles is a news update, so there's nothing to test with. "
                "Try again after the next Arsenal news.")
            return 1
        it = keep[-1]  # the newest club update
        add_page_details(it)
        if not it.get("club") and news_filter.NEWS_PHOTOS != "article":
            it["people"] = sorted(news_filter.people_in(it["title"], names))
            it["image"], it["image_wide"] = (news_filter.club_photo_for(it, club_arts)
                                             if news_filter.NEWS_PHOTOS == "club" else ("", ""))
        data, label = news_data(it), it["title"]
    else:
        if base == "preview":
            ms = [m for m in gather_matches(team, 0, 30) if m.get("status") in ("SCHEDULED", "TIMED")]
            m = ms[0] if ms else None
        else:
            ms = [m for m in gather_matches(team, 30, 0) if m.get("status") in ("FINISHED", "AWARDED")]
            if base == "table":
                ms = [m for m in ms if table_source(m)]
            m = ms[-1] if ms else None
        if not m:
            log("No suitable match found to test with" + (" (the league table needs a league match in the "
                "last 30 days)." if base == "table" else "."))
            return 1
        try:
            if base in MILESTONES:
                data = match_data(m, "fulltime")
                real = dict(find_milestones(m, fetch_recent_finished(team)))
                data.update(real.get(base) or SAMPLE_MILESTONES[base])
                label = f"{data['milestone_title'].title()}: {match_label(m, data, 'fulltime', False)}"
                if team == "women":
                    label = f"Women: {label}"
                if base not in real:
                    log(f"(The last match wasn't a real '{base}' milestone, so example milestone text is used.)")
            elif base == "table":
                data = club_table_data(m, {}) if table_source(m) == "club" else table_data(m)
                if not data:
                    log("The league table doesn't include the latest match yet; try again later.")
                    return 1
                label = table_label(m, data)
            else:
                data = match_data(m, base)
                label = match_label(m, data, base)
        except (DataError, arsenal_api.ClubError) as e:
            log(f"❌ {e}")
            return 1
    log(f"Test {kind}: {label}")
    rec: dict = {}
    if (os.environ.get("TEST_VERSION") or "A").strip().upper() == "B":
        if not render.load_template(f"{kind}-b"):
            log(f"❌ There's no version B of {kind} yet")
            return 1
        rec["variant"] = "B"
        log("(version B)")
    try:
        url = make_story(kind, data, f"test-{kind}", rec, post=post)
    except (ig.ApiError, ig.StillProcessing, DataError) as e:
        log(f"❌ {e}")
        return 1
    if url:
        log(f"🖼  Image: {url}")
    if post and rec.get("state") == "posted":
        log("✅ Posted to Instagram")
        state = load_state()
        add_post(state, {"type": kind, "key": f"test-{kind}", "label": f"TEST: {label}", "state": "posted",
                         "image_url": url, "media_id": rec.get("media_id")})
        save_state(state)
    return 0


if __name__ == "__main__":
    args = sys.argv[1:]
    if "--check" in args:
        sys.exit(check())
    if "--test" in args:
        i = args.index("--test")
        sys.exit(test(args[i + 1] if i + 1 < len(args) else "", "--post" in args))
    sys.exit(run())
