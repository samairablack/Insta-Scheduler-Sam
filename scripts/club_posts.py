#!/usr/bin/env python3
"""
Stories from the club's own Instagram posts.

During a match the bot watches the public feed of @arsenal (men's matches) or
@arsenalwfc (women's matches) through Instagram's Business Discovery API. When they post
a goal, half-time, full-time or team line-up update, it reads the caption (score, scorer,
minute, names) and posts a story on YOUR templates:

    goal / goal-women          a goal: {scorer}, {scorer_surname}, {minute}, {score}
    halftime / halftime-women  half-time score (match data is the back-up if no half-time
                               post is recognised within 2 minutes of the break)
    fulltime / fulltime-women  full-time score (arsenal.com data is the back-up if no
                               full-time post appears within 30 minutes of the end)
    lineup / lineup-women      team line-up: {lineup}, {bench}, or "Team news is in"

Instagram can't show another account's stories to any app, only feed posts and reels, so
updates the club only posts to its stories aren't seen. Posts whose caption can't be
understood are skipped and listed in the dashboard's "Club posts" list with the reason.

Live mode (--live) is also the bot's match-day "stay awake" mode. GitHub doesn't reliably
run the every-5-minutes schedule (on busy days it can skip hours), so as soon as any run
sees a match coming up (its preview is due within LIVE_LOOKAHEAD_HOURS, default 5), that
run stays on: it runs the bot's normal jobs (auto stories, scheduled stories, feed post,
insights) every 5 minutes, checks the club's Instagram every minute from 90 minutes before
kick-off until 2 h 45 min after, and saves the status files as it goes. Before GitHub's
time limit it starts a fresh run to take over, until the match day is done.

Usage:
    python scripts/club_posts.py --live
    python scripts/club_posts.py --test arsenal [LINK] [--post]   # LINK: a post's address; default: latest post
    python scripts/club_posts.py --check

Environment variables: the Instagram/GitHub ones the other scripts use, plus
    CLUB_POSTS        "on" (default) or "off" (back to arsenal.com data for half/full-time)
    CLUB_IG_MEN       account for the men's team (default arsenal)
    CLUB_IG_WOMEN     account for the women's team (default arsenalwfc)
"""
from __future__ import annotations

import os
import re
import subprocess
import sys
import time
import unicodedata
from datetime import datetime, timedelta
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import arsenal_api  # noqa: E402
import auto_stories as auto  # noqa: E402
import post_stories as ig  # noqa: E402

ROOT = Path(__file__).resolve().parent.parent
ENABLED = (os.environ.get("CLUB_POSTS") or "on").strip().lower() not in ("off", "0", "false", "no")
ACCOUNTS = {"men": (os.environ.get("CLUB_IG_MEN") or "arsenal").strip().lstrip("@").lower(),
            "women": (os.environ.get("CLUB_IG_WOMEN") or "arsenalwfc").strip().lstrip("@").lower()}
WINDOW = (timedelta(minutes=90), timedelta(minutes=165))  # before / after kick-off
POST_MIN_AGE = timedelta(minutes=120)                     # ignore posts from before KO - 2h
# A post the bot can't read, from this long after kick-off on, is most likely the result
# ("THREE POINTS ON THE ROAD 👊"): the full-time story then goes out as soon as arsenal.com
# has the final score, instead of waiting 30 minutes for a post with the score in it.
RESULT_POST_AFTER = timedelta(minutes=100)
# Goals from arsenal.com's live score, checked every minute in live mode: when Arsenal's score
# goes up, the bot waits this long for the club's own post (it names the scorer and minute),
# then posts the goal story from the score alone. Set CLUB_GOAL_WAIT_SECONDS=0 for fastest.
# The club's half-time post often doesn't say "HT" or the score ("All to play for in the second
# half 👊"). Once the match data says it's half-time, wait this long for a post, then use the data.
HALFTIME_WAIT = timedelta(minutes=2)
HALFTIME_LATEST = timedelta(minutes=75)   # after kick-off: too late for a half-time story
GOAL_WAIT = timedelta(seconds=float(os.environ.get("CLUB_GOAL_WAIT_SECONDS") or 300))
LIVE_SCORE_ON = (os.environ.get("LIVE_SCORE_GOALS") or "on").strip().lower() not in ("off", "0", "false", "no")
CHECK_EVERY = 60          # seconds between Instagram checks in live mode
FULL_PASS_EVERY = 300     # seconds between the bot's normal jobs in live mode
# How long one run stays awake. Small one-processor machines stop after 15 minutes, whatever they are doing,
# so there the runs hand over to each other more often (MATCH_RUN_MINUTES, set in the workflow).
MAX_LIVE = timedelta(minutes=float(os.environ.get("MATCH_RUN_MINUTES") or 320))
SHORT_RUNS = MAX_LIVE < timedelta(minutes=60)
LAST_PASS = timedelta(minutes=2, seconds=30)              # in short runs: no new round of normal jobs this close to the end
LOOKAHEAD = timedelta(hours=float(os.environ.get("LIVE_LOOKAHEAD_HOURS") or 5))  # stay awake this early
PREVIEW_MARGIN = timedelta(minutes=10)                    # be running a little before the preview is due
STATUS_FILES = ["status.json", "auto_state.json", "insights.json", "feed_state.json"]
LOG_KEEP = 80

log = auto.log
KIND_NAMES = {"goal": "Goal", "halftime": "Half-time score", "fulltime": "Full-time result", "lineup": "Team line-up"}


# --------------------------------------------------------------------------- #
# Reading the club's posts
# --------------------------------------------------------------------------- #
_account: dict | None = None


def plain(caption: str) -> str:
    """Fancy letters as ordinary ones ("𝗧𝗘𝗔𝗠𝙉𝙀𝙒𝙎" -> "TEAMNEWS"), without invisible characters."""
    return re.sub("[\u200b\u2060-\u2064\ufeff]", "", unicodedata.normalize("NFKC", caption or ""))


def club_media(username: str, limit: int = 10) -> list[dict]:
    """Newest-first public posts of another business account (Business Discovery)."""
    if ig.LOGIN_TYPE != "Unified Login":
        raise ig.ApiError("Reading other accounts' posts needs a Unified Login (Facebook) token, "
                          "not an Instagram Login token")
    global _account
    if _account is None:
        _account = ig.get_account()
    acct = _account
    fields = (f"business_discovery.username({username})"
              f"{{media.limit({limit}){{id,caption,media_type,permalink,timestamp}}}}")
    data = ig.api("GET", acct["user_id"], {"fields": fields})
    media = ((data.get("business_discovery") or {}).get("media") or {}).get("data") or []
    return [{**x, "caption": plain(x.get("caption"))} for x in media]


# --------------------------------------------------------------------------- #
# Understanding a caption
# --------------------------------------------------------------------------- #
RX = {
    "fulltime": re.compile(r"FULL[\s-]?TIME|\bFT\b|FINAL WHISTLE", re.I),
    "halftime": re.compile(r"HALF[\s-]?TIME|\bHT\b|AT THE BREAK|\bTHE INTERVAL\b|HALF[\s-]?WAY", re.I),
    "lineup": re.compile(r"TEAM\s*NEWS|LINE[\s-]?UPS?\b|STARTING (?:XI|ELEVEN|LINE)|HOW WE LINE UP|\bOUR XI\b", re.I),
    "goal": re.compile(r"\bGO+A+L+S?\b|⚽", re.I),
}
SCORE = re.compile(r"(?<![\d+:])(\d{1,2})\s?[-–—]\s?(\d{1,2})(?![\d'’′:-])")
MINUTE = re.compile(r"(?<![\d-])(\d{1,3})(?:\s?\+\s?(\d{1,2}))?\s?['’′]")
# The club writes the minute in brackets after the score line: "🔴 2-0 🔵 (32)" or "(90+3)"
MINUTE_BRACKETS = re.compile(r"\((\d{1,3})(?:\s?\+\s?(\d{1,2}))?\s?['’′]?\)")
ARSENAL_MARK = "🔴"   # the club puts its red emoji on Arsenal's side of the score
NAME = re.compile(r"[A-ZÀ-ÖØ-Þ][a-zà-öø-ÿ'’.-]+(?:[ -](?:van|de|da|dos|der|den|di|le|la|[A-ZÀ-ÖØ-Þ][a-zà-öø-ÿ'’.-]+)){0,3}")
STOP = {"Goal", "Goals", "Arsenal", "Gunners", "Gooners", "Half", "Time", "Full", "Team", "News", "Here", "What",
        "We", "Our", "The", "It", "Its", "Get", "Come", "On", "Let", "Lets", "Yes", "Wow", "Into", "Over", "Back",
        "Subs", "Substitutes", "Bench", "Starting", "Line", "Up", "Lineup", "Coyg", "Women", "Men", "Champions",
        "League", "Premier", "Cup", "Super", "And", "For", "With", "Is", "Are", "That", "This", "From", "Kick",
        "Off", "Captain", "Skipper", "What", "Two", "One", "Three", "Him", "Her", "She", "He", "Game", "Match", "Today", "Tonight", "Final"}


def known_names() -> list[str]:
    """Player names, taken from recent arsenal.com article tags (best effort)."""
    try:
        arts = arsenal_api.articles(50)
    except arsenal_api.ClubError:
        return []
    bad = re.compile(r"league|cup|arsenal|women|article|news|main|know|hygiene|feature|press|training|gallery|"
                     r"ticket|information|contract|behind|analysis|interview|compilation|stats|bench|united|city|"
                     r"milan|inter|club|foundation|academy|hub|understand|young gun|shorthand|preview|report|"
                     r"how to|fixture|update|win|draw|loss|\d", re.I)
    out = []
    for a in arts:
        for t in a["tags"]:
            words = t.split()
            if 2 <= len(words) <= 4 and not bad.search(t) and all(w[:1].isupper() for w in words if len(w) > 3):
                out.append(t)
    return list(dict.fromkeys(out))


# Who scored, from sentences like "Odegaard with a superb pass to find Havertz who slots it in!":
# the words around each name say whether that player scored or made the goal.
_ADJ = r"(?:[\w-]+ ){0,3}"
_BEFORE = [  # text just before the name -> points
    (re.compile(r"(?:finish|header|strike|goal|effort|volley|penalty|scored|headed (?:in|home)|slotted (?:in|home)|converted|finished(?: off)?)"
                r"\s+(?:by|from|for)\s+$", re.I), 3),
    (re.compile(r"(?:\bfinds?|\bfound|\bfeeds?|\bfed|\bto|\bfor|\bsets? up|\bpick(?:s|ed)? out|\breleases?d?|\bteed? up|\btees up|"
                r"\bplay(?:s|ed)? in)\s+$", re.I), 2),
    (re.compile(r"(?:assist\w*|set up|teed up|created|supplied|provided|cross|pass|corner|ball|delivery|work)\s*(?:by|from|:|-)?\s*$|"
                r"\b(?:thanks to|courtesy of|from|after)\s+$|🅰️?\s*:?\s*$", re.I), -4),
]
_AFTER = [  # text just after the name -> points
    (re.compile(rf"[ ,]{{0,3}}(?:who |then |and )?(?:deliver|cross|finds?\b|found|feeds?\b|sets? up|tees? up|pick(?:s|ed)? out|squares?\b|"
                rf"releases?\b|plays?\b|pass|assists|assisted|turns? provider|cuts? it back|slides? (?:in|it to)|whips? in|"
                rf"with (?:a|an|the|his|her|another) {_ADJ}(?:pass|cross|assist|ball|corner|delivery|cut-?back|flick-?on))", re.I), -4),
    (re.compile(rf"\W{{0,3}}(?:who |to |then |and |\w+ly |is there to |rises to |steps up to )*(?:scor|slot|finish|heads?\b|nods?\b|nets?\b|strikes?\b|"
                rf"fires?\b|taps?\b|convert|restor|doubl|makes? (?:it|no mistake)|thump|rifl|curl|smash|volley|power|bur(?:y|ies)|puts?\b|"
                rf"gives?\b|gets?\b|grabs?\b|bags?\b|pok(?:e|es)\b|prod|sweep|drill|lash|steer|guid|strok|rolls?\b|blast|dink|chip|lifts?\b|"
                rf"turns? (?:it|home|in)|equalis|levels?\b|seals?\b|adds?\b|opens?\b|breaks?\b|extends?\b|wins? it|pounc|is on target|"
                rf"with (?:a|an|the|his|her|another) {_ADJ}(?:finish|header|strike|goal|volley|penalty|free[- ]kick|effort|shot|opener|winner|equaliser))",
                re.I), 3),
    (re.compile(r"\s*(?:!|\(\d|\d{1,3}['’′]|$|\n|⚽)"), 1),
]
_OWN_MAKING = re.compile(r"\s+(?:cross|pass|ball|corner|delivery|assist|flick|lay-?off|cut-?back|through ball|knock-?down)", re.I)
_OWN_GOAL = re.compile(r"\bown[- ]goal\b", re.I)


def fold(text: str) -> str:
    """'Ødegaard', 'Gyökeres' -> 'Odegaard', 'Gyokeres', so a name matches however it's typed."""
    text = text.translate(str.maketrans("ØøĐđŁłß", "OoDdLls")).replace("’", "'")
    return "".join(c for c in unicodedata.normalize("NFD", text) if not unicodedata.combining(c))


def find_scorer(caption: str, names: list[str]) -> str:
    """The goalscorer named in a caption, or "" when it isn't clear (better no name than the wrong one)."""
    text = fold(plain(caption))
    if _OWN_GOAL.search(text):
        return "Own goal"
    capitals = not any(c.islower() for c in text)                    # "SAKA MAKES IT TWO!"
    if capitals:
        text = re.sub(r"^(\W*)(\w)(.*)", lambda m: m[1] + m[2] + m[3].lower(), text, count=1, flags=re.S)
    by_surname = {}
    for n in names:
        by_surname.setdefault(fold(n).split()[-1].lower(), n)
    found: list[tuple[int, int, str]] = []          # start, end, name
    for m in NAME.finditer(text):
        name, start = re.sub(r"['’.-]+$", "", re.sub(r"'s\b.*$", "", m.group(0))), m.start()
        while name and name.split()[0].split("-")[0] in STOP:       # "Captain Odegaard", "The White"
            first = name.split()[0]
            name, start = name[len(first):].lstrip(), start + len(first) + 1
        if name:
            found.append((start, start + len(name), name))
    for surname in by_surname:                                       # known players, also in CAPITALS
        for m in re.finditer(rf"\b{re.escape(surname)}\b", text, re.I) if len(surname) > 2 else ():
            if ((capitals or m.group(0)[0].isupper()) and not any(a <= m.start() < b for a, b, _ in found)):
                found.append((m.start(), m.end(), m.group(0).title()))
    points: dict[str, int] = {}
    shown: dict[str, str] = {}
    for start, end, name in sorted(found):
        before, after = text[max(0, start - 45):start], text[end:end + 70]
        key = name.split()[-1].lower()
        if after.startswith("'s"):
            rest = after[2:]
            if _OWN_MAKING.match(rest) or re.search(r"\b(?:home|from|onto|after|to|meets?|converts?|in)\s+$", before, re.I):
                p = -4
            else:
                p = 2
        else:
            p = next((v for rx, v in _BEFORE if rx.search(before)), 0) + next((v for rx, v in _AFTER if rx.match(after)), 0)
            if RX["goal"].search(before[-12:]):
                p += 1                                               # "GOAL! Saka ..."
        points[key] = points.get(key, 0) + p
        if len(name) > len(shown.get(key, "")):
            shown[key] = name
    best = sorted(points.items(), key=lambda x: -x[1])
    if best and best[0][1] <= 0:                                     # nothing says who scored: only a known,
        best = [b for b in best if b[0] in by_surname and b[1] == 0]  # lone player is safe to name
        if len(best) != 1 or len([k for k in points if k in by_surname]) != 1:
            return ""
    if not best or (len(best) > 1 and best[0][1] == best[1][1]):
        return ""
    return by_surname.get(best[0][0]) or shown[best[0][0]]


def find_lineup(caption: str, names: list[str]) -> tuple[list[str], list[str]]:
    parts = re.split(r"\b(?:SUBS|SUBSTITUTES|BENCH)\b\s*[:\-–]?", caption, maxsplit=1, flags=re.I)

    def people(text: str) -> list[str]:
        out = []
        for chunk in re.split(r"[,;\n•|/]+", text):
            chunk = re.sub(r"\((?:c|C|GK|gk|vc|VC)\)", "", chunk)             # captain / keeper marks
            chunk = re.sub(r"^[^A-Za-zÀ-ÿ]+|[^A-Za-zÀ-ÿ.'’]+$", "", chunk).strip()  # numbers, emoji, punctuation
            if not chunk or len(chunk) > 30 or len(chunk.split()) > 3 or RX["lineup"].search(chunk):
                continue
            if not re.fullmatch(r"[A-Za-zÀ-ÿ'’. -]+", chunk):
                continue
            words = chunk.split()
            if words[0] in STOP or not chunk[:1].isupper():
                continue
            out.append(chunk.title() if chunk.isupper() else chunk)
        return out

    xi = people(parts[0])
    bench = people(parts[1]) if len(parts) > 1 else []
    return (xi, bench) if len(xi) >= 8 else ([], [])


def classify(caption: str) -> tuple[str | None, dict, str]:
    """(kind, fields, reason). kind is goal/halftime/fulltime/lineup or None."""
    cap = plain(caption).strip()
    if not cap:
        return None, {}, "no caption"
    score = SCORE.search(cap)
    minute = MINUTE.search(cap) or MINUTE_BRACKETS.search(cap)
    fields: dict = {}
    if score:
        fields["home_goals"], fields["away_goals"] = int(score.group(1)), int(score.group(2))
        before, after = cap[max(0, score.start() - 4):score.start()], cap[score.end():score.end() + 4]
        if ARSENAL_MARK in before and ARSENAL_MARK not in after:
            fields["arsenal_first"] = True
        elif ARSENAL_MARK in after and ARSENAL_MARK not in before:
            fields["arsenal_first"] = False
    if minute:
        fields["minute"] = f"{minute.group(1)}+{minute.group(2)}'" if minute.group(2) else f"{minute.group(1)}'"
    for kind in ("fulltime", "halftime"):
        if RX[kind].search(cap):
            if not score:
                if kind == "halftime":
                    fields["needs_score"] = True  # check_club_posts fills in the running score
                    return kind, fields, ""
                return None, fields, f"looks like {'full' if kind == 'fulltime' else 'half'}-time, but no score in the caption"
            return kind, fields, ""
    if RX["lineup"].search(cap):
        return "lineup", fields, ""
    if RX["goal"].search(cap):
        if "⚽" in cap and not re.search(r"\bGO+A+L", cap, re.I) and not minute:
            return None, fields, "a ⚽ without 'GOAL' or a minute"
        return "goal", fields, ""
    if score and minute:
        # "IT'S TWO! … 🔴 2-0 🔵 (32)": a score line with a minute is how the club posts goals.
        # check_club_posts only treats it as one if Arsenal's score went up.
        fields["score_line_goal"] = True
        return "goal", fields, ""
    return None, fields, "not a goal, half-time, full-time or line-up post"


# --------------------------------------------------------------------------- #
# Turning a post into a story
# --------------------------------------------------------------------------- #
def story_data(m: dict, kind: str, fields: dict, caption: str, names: list[str]) -> dict:
    d = auto.match_data(m, "fulltime" if kind in ("goal", "lineup") else kind)
    # the score always comes from the club's caption, never from (possibly stale) match data
    for k in ("result", "score", "arsenal_score", "opponent_score"):
        d.pop(k, None)
    d.update(home_score="", away_score="", penalties="")
    if "home_goals" in fields:
        h, a = fields["home_goals"], fields["away_goals"]
        arsenal_home = (m.get("homeTeam") or {}).get("id") == auto.TEAM_ID
        ours, theirs = (h, a) if arsenal_home else (a, h)
        d.update(home_score=str(h), away_score=str(a), score=f"{h}–{a}",
                 arsenal_score=str(ours), opponent_score=str(theirs))
        if kind == "fulltime":
            d["result"] = "WIN" if ours > theirs else ("LOSS" if ours < theirs else "DRAW")
    d["minute"] = fields.get("minute", "")
    if kind == "goal":
        scorer = find_scorer(caption, names)
        surname = scorer if scorer == "Own goal" else (scorer.split() or [""])[-1]
        d.update(scorer=scorer or "GOAL", scorer_surname=surname)
        d["score_line"] = f"{d['home_short']} {d['score']} {d['away_short']}" if d.get("score") else ""
    if kind == "lineup":
        xi, bench = find_lineup(caption, names)
        d.update(lineup=", ".join(xi), bench=", ".join(bench), lineup_count=str(len(xi)),
                 lineup_or_teaser=", ".join(xi) if xi else "Team news is in")
        for i in range(1, 12):
            d[f"player_{i}"] = xi[i - 1] if i <= len(xi) else ""
    return d


def preview_hours_for(m: dict, state: dict | None = None) -> float:
    """The longest preview lead time this match might use (A/B tests can move it)."""
    hours = [auto.PREVIEW_HOURS]
    try:
        hours.append(float((state or {}).get("matches", {}).get(auto.match_key(m), {}).get("preview_hours") or 0))
    except (TypeError, ValueError):
        pass
    try:
        import insights
        s = insights.load_settings()
        hours += [float(s.get(k) or 0) for k in ("preview_hours", "preview_hours_test")]
    except Exception:  # noqa: BLE001 - settings are optional
        pass
    return max(hours)


def busy_span(m: dict, state: dict | None = None) -> tuple[datetime, datetime]:
    """From just before the preview is due until the end of the live window. Short runs cost money in a private
    repository, so there it is only the live window, until the full-time story is out. The app starts a run every
    half hour, which posts the preview."""
    ko = auto.parse_utc(m["utcDate"])
    if SHORT_RUNS:
        done = (((state or {}).get("matches") or {}).get(auto.match_key(m)) or {}).get("fulltime") or {}
        end = auto.parse_utc(done["posted_at"]) if done.get("state") == "posted" and done.get("posted_at") else ko + WINDOW[1]
        return ko - WINDOW[0], min(end, ko + WINDOW[1])
    start = min(ko - timedelta(hours=preview_hours_for(m, state)) - PREVIEW_MARGIN, ko - WINDOW[0])
    return start, ko + WINDOW[1]


def in_live_window(m: dict, now: datetime) -> bool:
    """Close enough to kick-off to watch the club's Instagram every minute."""
    ko = auto.parse_utc(m["utcDate"])
    return ko - WINDOW[0] <= now <= ko + WINDOW[1]


def live_matches(now: datetime, lookahead: timedelta = LOOKAHEAD) -> list[dict]:
    """Matches (both teams) the bot should stay awake for: their busy span (preview time
    until the end of the live window) starts within `lookahead` and hasn't ended."""
    state = auto.load_state()
    out = []
    for team in auto.TEAMS:
        try:
            ms = auto.gather_matches(team, 1, 1)
        except Exception as e:  # noqa: BLE001 - a data problem shouldn't stop the bot
            log(f"⚠️  {team}'s matches: {e}")
            continue
        for m in ms:
            if m.get("status") in ("POSTPONED", "CANCELLED", "TBC"):
                continue
            start, end = busy_span(m, state)
            if start - lookahead <= now <= end:
                out.append(m)
    return out


def start_next_run() -> bool:
    """Queue a fresh run of this workflow to carry on (it starts when this one ends).
    Allowed with the built-in GITHUB_TOKEN; needs `actions: write` in the workflow."""
    if not (auto.GH_TOKEN and auto.REPO):
        log("⚠️  Can't start the next run: GITHUB_TOKEN/GITHUB_REPOSITORY missing")
        return False
    ref = os.environ.get("GITHUB_REF_NAME") or "main"
    try:
        r = auto.gh("POST", "/actions/workflows/post-stories.yml/dispatches", {"ref": ref})
    except Exception as e:  # noqa: BLE001
        log(f"⚠️  Couldn't start the next run: {e}")
        return False
    if r.status_code == 204:
        log("⏭️  Started a fresh run to carry on with match day")
        return True
    log(f"⚠️  Couldn't start the next run (GitHub said {r.status_code}: {r.text[:200]}). "
        "Check that post-stories.yml has `actions: write` under permissions.")
    return False


def add_log(state: dict, entry: dict) -> None:
    cp = state.setdefault("club_posts", {})
    entry["at"] = ig.iso(auto.now_utc())
    cp.setdefault("log", []).append(entry)
    cp["log"] = cp["log"][-LOG_KEEP:]


def ours_theirs(m: dict, fields: dict) -> tuple[int, int] | None:
    """(Arsenal goals, opponent goals) from a caption's score, or None if it has none.
    Also rewrites fields' home_goals/away_goals in home-away order, which story_data expects."""
    if "home_goals" not in fields:
        return None
    first, second = fields["home_goals"], fields["away_goals"]
    arsenal_home = (m.get("homeTeam") or {}).get("id") == auto.TEAM_ID
    first_is_ours = fields.get("arsenal_first")
    if first_is_ours is None:
        first_is_ours = arsenal_home  # no 🔴: assume the usual home-away order
    ours, theirs = (first, second) if first_is_ours else (second, first)
    fields["home_goals"], fields["away_goals"] = (ours, theirs) if arsenal_home else (theirs, ours)
    return ours, theirs


def check_club_posts(state: dict, matches: list[dict], names: list[str] | None = None) -> bool:
    """One look at the club accounts for the live matches. Returns True if a final error happened."""
    cp = state.setdefault("club_posts", {})
    seen = cp.setdefault("seen", {})
    had_final_error = False
    for m in matches:
        team = auto.team_of(m)
        account = ACCOUNTS[team]
        kinds = {k: auto.kind_for(k, team) for k in ("goal", "halftime", "fulltime", "lineup")}
        on = auto.enabled_types()
        if not any(v in on for v in kinds.values()):
            continue
        try:
            media = club_media(account)
        except (ig.ApiError, ig.StillProcessing) as e:
            log(f"⚠️  Couldn't read @{account}'s posts: {e}")
            cp["last_error"] = f"@{account}: {e}"
            continue
        cp["last_ok"] = ig.iso(auto.now_utc())
        cp.pop("last_error", None)
        ids = [x["id"] for x in media]
        if account not in seen:  # first look at this account: don't repost what's already there
            seen[account] = ids
            add_log(state, {"account": account, "result": f"started watching @{account}", "state": "info"})
            continue
        ko = auto.parse_utc(m["utcDate"])
        mid = auto.match_key(m)
        ms = state["matches"].setdefault(mid, {})
        ms["kickoff"] = m.get("utcDate", "")
        for post in reversed(media):  # oldest first
            if post["id"] in seen[account]:
                continue
            seen[account].append(post["id"])
            seen[account] = seen[account][-200:]
            entry = {"account": account, "link": post.get("permalink", ""), "posted": post.get("timestamp", ""),
                     "caption": (post.get("caption") or "")[:140]}
            try:
                when = auto.parse_utc(post.get("timestamp", "").replace("+0000", "+00:00"))
            except ValueError:
                when = auto.now_utc()
            if when < ko - POST_MIN_AGE:
                continue
            kind, fields, reason = classify(post.get("caption") or "")
            if not kind:
                ft_rec = ms.get("fulltime") or {}
                if (when >= ko + RESULT_POST_AFTER and kinds["fulltime"] in on
                        and ft_rec.get("state") not in ("posted", "processing", "failed")
                        and not ms.get("result_post_seen_at")):
                    ms["result_post_seen_at"] = ig.iso(when)
                    add_log(state, {**entry, "state": "info", "kind": kinds["fulltime"],
                                    "result": "looks like the full-time post: the full-time story goes out with "
                                              "arsenal.com's score as soon as the result is in"})
                    continue
                add_log(state, {**entry, "state": "skipped", "result": f"skipped: {reason}"})
                continue
            # Keep a running score from the club's own posts, so replays and "another angle" posts
            # aren't mistaken for new goals, and a half-time post without a score still gets one.
            run = ms.setdefault("club_score", {"ours": 0, "theirs": 0})
            score = ours_theirs(m, fields)
            if kind == "goal" and fields.get("score_line_goal") and when < ko:
                add_log(state, {**entry, "state": "skipped", "result": "skipped: a score from before kick-off"})
                continue
            if kind == "goal" and score:
                ours, theirs = score
                if ours <= run["ours"]:
                    if theirs > run["theirs"]:
                        msg = f"skipped: opponent goal ({ours}-{theirs} to us)"
                        run["theirs"] = theirs
                    else:
                        msg = (f"skipped: Arsenal's score is still {run['ours']}, so this looks like a replay "
                               "of a goal already posted")
                    add_log(state, {**entry, "state": "skipped", "result": msg})
                    continue
                run.update(ours=ours, theirs=max(theirs, run["theirs"]))
            elif kind == "goal":
                run["ours"] += 1  # "GOAL! ⚽" without a score: count it, so the live score doesn't post it again
            elif kind in ("halftime", "fulltime") and score:
                run.update(ours=score[0], theirs=score[1])
            if kind == "halftime" and fields.get("needs_score"):
                if not (ko + timedelta(minutes=40) <= when <= ko + timedelta(minutes=75)):
                    add_log(state, {**entry, "state": "skipped",
                                    "result": "skipped: mentions the break, but isn't from half-time"})
                    continue
                arsenal_home = (m.get("homeTeam") or {}).get("id") == auto.TEAM_ID
                fields["home_goals"], fields["away_goals"] = ((run["ours"], run["theirs"]) if arsenal_home
                                                              else (run["theirs"], run["ours"]))
            story = kinds[kind]
            if story not in on:
                add_log(state, {**entry, "state": "skipped", "result": f"{kind}: template is off"})
                continue
            if names is None:
                names = known_names()
            data = story_data(m, kind, fields, post.get("caption") or "", names)
            if kind in ("halftime", "fulltime", "lineup"):
                rec = ms.setdefault(kind, {})
                if rec.get("state") in ("posted", "processing"):
                    add_log(state, {**entry, "state": "skipped", "result": f"{kind}: already posted for this match"})
                    continue
                rec.clear()
            else:
                rec = ms.setdefault("goals", {}).setdefault(post["id"], {})
            rec["source"] = f"@{account}"
            label = auto.match_label(m, data, "fulltime" if kind in ("halftime", "fulltime") else "preview")
            if kind == "goal":
                label = f"Goal{': ' + data['scorer'] if data.get('scorer_surname') else ''}{' ' + data['minute'] if data.get('minute') else ''}, {label}"
            elif kind == "lineup":
                label = f"Team line-up: {label}"
            meta = {"match_id": mid, "competition": data["competition"], "team": team, "source": "instagram"}
            had_final_error |= auto.attempt(state, story, data, f"{mid}-{kind}-{post['id']}", rec, label, meta)
            cp.setdefault("pending", {})
            if rec.get("state") in ("retrying", "processing"):
                cp["pending"][post["id"]] = {"story": story, "kind": kind, "mid": mid, "data": data, "label": label,
                                             "meta": meta}
            add_log(state, {**entry, "state": rec.get("state", ""), "kind": story,
                            "result": f"{'posted' if rec.get('state') == 'posted' else rec.get('state', '')} as "
                                      f"{KIND_NAMES[kind]}{' (women)' if team == 'women' else ''}"
                                      + (f": {rec.get('error')}" if rec.get("error") else "")})
            auto.save_state(state)
    # retry stories that failed for a temporary reason
    for pid, p in list(cp.get("pending", {}).items()):
        ms = state["matches"].get(p["mid"], {})
        rec = ms.get(p["kind"], {}) if p["kind"] != "goal" else ms.get("goals", {}).get(pid, {})
        if rec.get("state") in ("posted", "failed") or not rec:
            cp["pending"].pop(pid, None)
            continue
        had_final_error |= auto.attempt(state, p["story"], p["data"], f"{p['mid']}-{p['kind']}-{pid}", rec,
                                        p["label"], p["meta"])
        if rec.get("state") in ("posted", "failed"):
            cp["pending"].pop(pid, None)
        auto.save_state(state)
    return had_final_error


# --------------------------------------------------------------------------- #
# Goals from arsenal.com's live score
# --------------------------------------------------------------------------- #
_LIVE_CACHE: dict[str, tuple[float, dict | None]] = {}


def live_club_match(m: dict) -> dict | None:
    """The same match as arsenal.com reports it right now (its score is live; football-data.org's
    free plan is delayed). Cached for 30 seconds: one request a minute per match in live mode."""
    key = auto.match_key(m)
    hit = _LIVE_CACHE.get(key)
    if hit and time.monotonic() - hit[0] < 30:
        return hit[1]
    found = _live_club_match(m)
    _LIVE_CACHE[key] = (time.monotonic(), found)
    return found


def _live_club_match(m: dict) -> dict | None:
    team = auto.team_of(m)
    ko = auto.parse_utc(m["utcDate"])
    try:
        found = arsenal_api.fetch_fixtures(team, ko.date(), ko.date(), auto.TEAM_ID)
    except arsenal_api.ClubError as e:
        log(f"⚠️  arsenal.com live score: {e}")
        return None
    for c in found:
        if abs(auto.parse_utc(c["utcDate"]) - ko) <= timedelta(hours=3):
            return c
    return None


def check_live_score(state: dict, matches: list[dict], names: list[str] | None = None, post: bool = True) -> bool:
    """Post a goal story when arsenal.com's live score shows Arsenal scoring, unless the club's
    own post covers it first. post=False only notes the score, so the club's posts can be read
    before deciding. Returns True if a final error happened."""
    had_final_error = False
    if not LIVE_SCORE_ON:
        return False
    on = auto.enabled_types()
    now = auto.now_utc()
    for m in matches:
        team = auto.team_of(m)
        story = auto.kind_for("goal", team)
        ko = auto.parse_utc(m["utcDate"])
        if story not in on or not (ko <= now <= ko + WINDOW[1]):
            continue
        live = live_club_match(m)
        if not live or live.get("status") not in ("IN_PLAY", "PAUSED", "FINISHED"):
            continue
        play = (live.get("score") or {}).get("fullTime") or {}
        if play.get("home") is None or play.get("away") is None:
            continue
        arsenal_home = (live.get("homeTeam") or {}).get("id") == auto.TEAM_ID
        ours, theirs = (play["home"], play["away"]) if arsenal_home else (play["away"], play["home"])
        mid = auto.match_key(m)
        ms = state["matches"].setdefault(mid, {})
        if "club_score" not in ms:
            ms["club_score"] = {"ours": 0, "theirs": 0}
            if now > ko + timedelta(minutes=3) and (ours or theirs):
                # started watching mid-match: don't post goals that happened before
                ms["club_score"] = {"ours": ours, "theirs": theirs}
                add_log(state, {"account": "arsenal.com", "state": "info",
                                "result": f"following arsenal.com's live score from {ours}-{theirs}"})
                continue
        run = ms["club_score"]
        if theirs > run["theirs"]:
            run["theirs"] = theirs
        pending = ms.get("live_goal_pending")
        if pending and run["ours"] >= pending["ours"]:
            ms.pop("live_goal_pending", None)  # the club's post covered it
            pending = None
        if ours > run["ours"] and not pending:
            pending = ms["live_goal_pending"] = {"ours": ours, "theirs": theirs, "seen_at": ig.iso(now)}
            if GOAL_WAIT.total_seconds() > 0:
                add_log(state, {"account": "arsenal.com", "state": "info",
                                "result": f"Arsenal scored ({ours}-{theirs}): waiting up to "
                                          f"{int(GOAL_WAIT.total_seconds())}s for the club's post with the scorer"})
                continue
        if not post or not pending or now < auto.parse_utc(pending["seen_at"]) + GOAL_WAIT:
            continue
        # the club hasn't posted (or the bot can't read it): post from the score alone
        ours, theirs = max(ours, pending["ours"]), theirs
        fields = {"home_goals": ours if arsenal_home else theirs, "away_goals": theirs if arsenal_home else ours}
        if names is None:
            names = known_names()
        data = story_data(m, "goal", fields, "", names)
        # no club post, so no scorer or minute: the template's boxes show "GOAL" and the score instead
        data["scorer"] = data.get("scorer") or "GOAL"
        data["minute"] = data.get("minute") or data.get("score", "")
        rec = ms.setdefault("goals", {}).setdefault(f"live-{ours}-{theirs}", {})
        rec["source"] = "arsenal.com"
        label = f"Goal, {auto.match_label(m, data, 'preview')}"
        meta = {"match_id": mid, "competition": data["competition"], "team": team, "source": "live score"}
        had_final_error |= auto.attempt(state, story, data, f"{mid}-goal-live-{ours}-{theirs}", rec, label, meta)
        run["ours"] = ours
        ms.pop("live_goal_pending", None)
        add_log(state, {"account": "arsenal.com", "state": rec.get("state", ""), "kind": story,
                        "result": f"{'posted' if rec.get('state') == 'posted' else rec.get('state', '')} as "
                                  f"{KIND_NAMES['goal']}{' (women)' if team == 'women' else ''} from the live score "
                                  f"({ours}-{theirs})" + (f": {rec.get('error')}" if rec.get("error") else "")})
        auto.save_state(state)
    return had_final_error


# --------------------------------------------------------------------------- #
# Half-time from the match data (back-up)
# --------------------------------------------------------------------------- #
def check_half_time(state: dict, matches: list[dict]) -> bool:
    """Post the half-time story from the match data (arsenal.com, else football-data.org) if the
    club's own post hasn't made it. Returns True if a final error happened."""
    had_final_error = False
    on = auto.enabled_types()
    now = auto.now_utc()
    for m in matches:
        team = auto.team_of(m)
        story = auto.kind_for("halftime", team)
        ko = auto.parse_utc(m["utcDate"])
        if story not in on or not (ko + timedelta(minutes=40) <= now <= ko + HALFTIME_LATEST):
            continue
        mid = auto.match_key(m)
        ms = state["matches"].setdefault(mid, {})
        rec = ms.setdefault("halftime", {})
        if rec.get("state") in ("posted", "failed") or str(rec.get("source", "")).startswith("@"):
            continue  # done, or being made from the club's post
        saved = ms.get("halftime_score")
        if not saved:
            src = next((x for x in (live_club_match(m), m) if x and auto.due_match_story(x, "halftime", now)), None)
            if not src:
                continue
            home, away, _ = auto.match_scores(src, "halftime")
            if home is None or away is None:
                continue
            # kept, so a retry still works once the second half is under way
            saved = ms["halftime_score"] = {"home": home, "away": away, "seen_at": ig.iso(now)}
        if now < auto.parse_utc(saved["seen_at"]) + HALFTIME_WAIT:
            continue
        data = story_data(m, "halftime", {"home_goals": saved["home"], "away_goals": saved["away"]}, "", [])
        rec["source"] = "match data"
        meta = {"match_id": mid, "competition": data["competition"], "team": team, "source": "match data"}
        had_final_error |= auto.attempt(state, story, data, f"{mid}-halftime", rec,
                                        auto.match_label(m, data, "fulltime"), meta)
        add_log(state, {"account": "match data", "state": rec.get("state", ""), "kind": story,
                        "result": f"{'posted' if rec.get('state') == 'posted' else rec.get('state', '')} as "
                                  f"{KIND_NAMES['halftime']}{' (women)' if team == 'women' else ''} "
                                  f"({saved['home']}-{saved['away']}): no half-time post recognised"
                                  + (f": {rec.get('error')}" if rec.get("error") else "")})
        auto.save_state(state)
    return had_final_error


# --------------------------------------------------------------------------- #
# Live mode
# --------------------------------------------------------------------------- #
def git(*args: str) -> bool:
    return subprocess.run(["git", *args], cwd=ROOT, capture_output=True, text=True).returncode == 0


def save_and_sync() -> None:
    """Commit the status files and pick up dashboard changes (templates turned on, etc.)."""
    files = [f for f in STATUS_FILES if (ROOT / f).exists()]
    if not git("diff", "--quiet", "--", *files):
        git("add", *files)
        git("commit", "-q", "-m", "Update story status (match live)")
    for i in range(4):
        if git("pull", "--rebase", "-q") and git("push", "-q"):
            return
        time.sleep(3 * (i + 1))
    log("⚠️  Couldn't sync with GitHub this time; will try again in 5 minutes")


def full_pass() -> None:
    """The bot's normal 5-minute jobs."""
    import birthday_posts
    import feed_posts
    import insights
    import player_posts
    for name, fn in (("auto stories", auto.run), ("player posts", player_posts.run), ("feed post", feed_posts.run),
                     ("birthday posts", birthday_posts.run),
                     ("scheduled stories", ig.run), ("insights", insights.collect)):
        try:
            fn()
        except Exception as e:  # noqa: BLE001 - keep the match loop alive
            log(f"⚠️  {name}: {e}")


def awaiting_result(matches: list[dict]) -> bool:
    """The club has posted what looks like the result, and the full-time story hasn't gone out:
    run the normal jobs every minute so it posts as soon as arsenal.com has the final score."""
    state = auto.load_state()
    for m in matches:
        ms = state.get("matches", {}).get(auto.match_key(m), {})
        if ms.get("result_post_seen_at") and (ms.get("fulltime") or {}).get("state") not in ("posted", "failed"):
            return auto.now_utc() < auto.parse_utc(m["utcDate"]) + WINDOW[1]
    return False


def live() -> int:
    start = auto.now_utc()
    matches = live_matches(start)
    if not matches:
        return 0
    log("⚽ Match day mode (staying awake so nothing is missed): "
        + ", ".join(f"{'Women: ' if auto.team_of(m) == 'women' else ''}"
                    f"{auto.match_label(m, auto.match_data(m, 'preview'), 'preview', False)}"
                    for m in matches))
    git("config", "user.name", "story-scheduler[bot]")
    git("config", "user.email", "41898282+github-actions[bot]@users.noreply.github.com")
    names = None
    last_full = time.monotonic()
    timed_out = False
    last_post = auto.load_state().get("posts", [])[-1:]
    while True:
        now = auto.now_utc()
        watching = [m for m in matches if in_live_window(m, now)] if ENABLED else []
        if watching:
            if names is None:
                names = known_names()
            state = auto.load_state()
            check_live_score(state, watching, names, post=False)   # first: notes the score (and where we joined)
            check_club_posts(state, watching, names)
            check_live_score(state, watching, names)   # again: posts from the score if the club hasn't
            check_half_time(state, watching)           # the same for half-time
            auto.save_state(state)
            if SHORT_RUNS and state.get("posts", [])[-1:] != last_post:
                save_and_sync()  # a story just went out: record it now, so a run that is cut short can't post it twice
            last_post = state.get("posts", [])[-1:]
        ending = SHORT_RUNS and now - start > MAX_LIVE - LAST_PASS
        if not ending and time.monotonic() - last_full >= (CHECK_EVERY if awaiting_result(matches) else FULL_PASS_EVERY):
            save_and_sync()
            full_pass()
            save_and_sync()
            last_full = time.monotonic()
            fresh = live_matches(now)
            known = {auto.match_key(m) for m in fresh}
            matches = fresh + [m for m in matches if auto.match_key(m) not in known]
        state = auto.load_state()
        matches = [m for m in matches if now <= busy_span(m, state)[1]]
        if not matches:
            break
        if now - start > MAX_LIVE:
            timed_out = True
            break
        time.sleep(CHECK_EVERY)
    if timed_out:
        save_and_sync()
        if not SHORT_RUNS:  # otherwise the next run, which begins with the normal jobs, does this
            full_pass()
            save_and_sync()
        start_next_run()
        log("⚽ Match day mode: handing over to the next run (GitHub's time limit)")
    else:
        log("⚽ Match day mode finished")
    return 0


# --------------------------------------------------------------------------- #
# Test and check
# --------------------------------------------------------------------------- #
def test(account: str, link: str, post: bool) -> int:
    account = account.strip().lstrip("@").lower()
    team = next((t for t, a in ACCOUNTS.items() if a == account), "men")
    try:
        media = club_media(account, 50 if link else 1)
    except (ig.ApiError, ig.StillProcessing) as e:
        log(f"❌ Couldn't read @{account}'s posts: {e}")
        return 1
    code = re.search(r"/(?:p|reel|tv)/([^/?#]+)", link or "")
    pick = next((x for x in media if code and code.group(1) in (x.get("permalink") or "")), None) if link else \
        (media[0] if media else None)
    if not pick:
        log("❌ Post not found among their latest 50 posts" if link else "❌ No posts found")
        return 1
    caption = pick.get("caption") or ""
    log(f"Post: {pick.get('permalink')}  ({pick.get('timestamp')})\nCaption: {caption[:400]}\n")
    kind, fields, reason = classify(caption)
    if not kind:
        log(f"The bot would skip this post: {reason}")
        return 0
    when = auto.parse_utc(pick["timestamp"].replace("+0000", "+00:00"))
    try:
        ms = arsenal_api.fetch_fixtures(team, (when - timedelta(days=2)).date(), (when + timedelta(days=2)).date(),
                                        auto.TEAM_ID)
    except arsenal_api.ClubError as e:
        log(f"❌ {e}")
        return 1
    if not ms:
        log("❌ No match found around the time of this post, so there's nothing to fill the template with")
        return 1
    m = min(ms, key=lambda x: abs(auto.parse_utc(x["utcDate"]) - when))
    data = story_data(m, kind, fields, caption, known_names())
    story = auto.kind_for(kind, team)
    log(f"Read as: {kind}  →  story type {story}")
    for k in ("score", "minute", "scorer", "lineup_or_teaser", "bench", "result"):
        if data.get(k):
            log(f"   {{{k}}} = {data[k]}")
    rec: dict = {}
    try:
        url = auto.make_story(story, data, f"test-club-{kind}", rec, post=post)
    except (ig.ApiError, ig.StillProcessing, auto.DataError) as e:
        log(f"❌ {e}")
        return 1
    if url:
        log(f"🖼  Image: {url}")
    if post and rec.get("state") == "posted":
        log("✅ Posted to Instagram")
    return 0


def check() -> int:
    ok = True
    for team, account in ACCOUNTS.items():
        try:
            media = club_media(account, 1)
            latest = media[0] if media else {}
            log(f"✅ Instagram @{account} ({team}): latest post {latest.get('timestamp', 'none')}")
        except (ig.ApiError, ig.StillProcessing) as e:
            log(f"❌ Instagram @{account}: {e}")
            ok = False
    return 0 if ok else 2


if __name__ == "__main__":
    a = sys.argv[1:]
    if "--live" in a:
        sys.exit(live())
    if "--check" in a:
        sys.exit(check())
    if "--test" in a:
        rest = [x for x in a if not x.startswith("--")]
        sys.exit(test(rest[0] if rest else "arsenal", rest[1] if len(rest) > 1 else "", "--post" in a))
    print(__doc__)
