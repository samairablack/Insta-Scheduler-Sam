#!/usr/bin/env python3
"""
Which news articles become headline stories.

The bot reads Arsenal news from several sites (NEWS_FEEDS). Only *club updates* get a
story: injuries and fitness, team news, signings and departures, contracts, the manager's
press conferences, awards and official announcements. Left out:

    photo galleries, match reports and player ratings, live blogs, videos, highlights and
    podcasts, previews, predictions, TV and betting guides, opinion, analysis and features,
    quizzes and nostalgia, gossip and rumour round-ups, and other clubs' news that only
    mentions Arsenal.

arsenal.com gets a stricter check, because most of what the club publishes is content rather
than news: only pages under arsenal.com/news/ count, and the headline must state a piece of
news (_CLUB_NEWS). Anything the bot doesn't recognise as news is left out.

The same story from several sites ("Saka out for six weeks" on BBC, Sky and the Guardian)
is posted once: the first one seen wins.

Photos: news sites' photos usually belong to picture agencies (Getty, PA, Reuters...) that
do chase Instagram reposts. NEWS_PHOTOS chooses what the headline story shows:
    club     (default) a recent arsenal.com photo of the player the story is about, else
             the template's own background
    article  the news site's photo (only if you have the rights to use it)
    none     always the template's own background
arsenal.com's own articles always use their own photo.

    python scripts/news_filter.py "Arsenal 2-0 Brentford: Rate the players"   # try a headline
"""
from __future__ import annotations

import os
import re
import sys
from datetime import datetime, timedelta, timezone

NEWS_PHOTOS = (os.environ.get("NEWS_PHOTOS") or "club").strip().lower()
DUPLICATE_WINDOW = timedelta(hours=36)

# --------------------------------------------------------------------------- #
# What isn't a club update
# --------------------------------------------------------------------------- #
_SKIP_TITLE = [
    ("a photo gallery", r"\bgaller(?:y|ies)\b|\bin pictures\b|\bphotos?\b|\bpics\b|\bsnaps\b|\bbest shots\b"),
    ("player ratings", r"\bratings?\b|\brate the players\b|\bmarks out of\b|\bwho starred\b"),
    ("a live blog", r"^\s*live\b|\blive[:!]|\blive updates\b|\blive blog\b|\bas it happened\b|\bminute[- ]by[- ]minute\b"
                    r"|\btransfer centre\b|\bfollow (?:it )?live\b"),
    ("a video or podcast", r"^\s*(?:watch|video|listen)\b|\bvideo:|\bhighlights\b|\bpodcast\b|\bin full\b|"
                           r"\bfull press conference\b|\bclips?\b"),
    ("a preview or prediction", r"\bpreview\b|\bpredict\w*|\bkey players\b|\bmemories\b|\bhow to watch\b|\btv channel\b|"
                                r"\blive stream\b|\bkick[- ]off time\b|\bwhat time\b|\bwhere to watch\b"),
    ("betting", r"\bodds\b|\bbetting\b|\bbet\b|\bbetting tips\b|\baccumulator\b|\bfree bets?\b"),
    ("opinion or analysis", r"\bopinion\b|\banalysis\b|\bverdict\b|\btalking points\b|\bthings we learned\b|"
                            r"\bkey stats\b|\bfan views\b|\bcolumn\b|\bmailbag\b|\branked\b|\branking\b|"
                            r"\btactical\b|\bwhat we learned\b|\bconclusions\b|\bwinners and losers\b"),
    ("a quiz or throwback", r"\bquiz\b|\bon this day\b|\bthrowback\b|\brewind\b|\bclassic match\b|\bremember when\b|"
                            r"\bwhere are they now\b|\bnumbers game\b"),
    ("a transfer rumour", r"\beyes?\b|\beyeing\b|\btargets?\b|\btargeting\b|\blinked (?:with|to)\b|\bmonitor(?:s|ing)?\b|"
                          r"\binterest(?:ed)? in\b|\bweigh(?:s|ing)? up\b|\bin talks\b|\bconsider(?:s|ing)\b|\bkeen on\b|\bwant(?:s|ed)?\b"),
    ("gossip", r"\bgossip\b|\brumou?rs?\b|\bpaper talk\b|\bpaper review\b|\btransfer news live\b"),
    ("a match report", r"\bmatch report\b|\breport:\s"),
    ("a study or report", r"\breport finds\b|\bstudy (?:finds|shows|reveals)\b|\bresearch (?:finds|shows)\b|"
                          r"\bdata (?:shows|reveals)\b|\bfigures show\b|\baccording to (?:a )?(?:new )?(?:study|report|data)\b"),
    ("a match moment", r"\b(?:last|late|\d{2,3}(?:st|nd|rd|th)?[- ]minute) (?:winner|equaliser)\b|\bstunner\b|"
                       r"\bscreamer\b|^\s*scenes\b|\bwatch:? .* goal\b"),
    ("a pundit's opinion", r"^\s*(?:gary )?neville\b|^\s*carragher\b|^\s*(?:roy )?keane\b|^\s*merson\b|"
                           r"^\s*shearer\b|^\s*souness\b|^\s*redknapp\b|^\s*lineker\b|^\s*sutton\b|"
                           r"^\s*(?:micah )?richards\b|^\s*(?:ian )?wright\b|\bpundit\b|\bsky sports' \w+"),
    ("a question or debate", r"\?\s*$|^\s*myth or reality\b|^\s*should\b|^\s*could\b|^\s*is it time\b"),
    ("a feature or review", r"\bwhat history says\b|\bhistory (?:says|tells|shows)\b|\breview of (?:the )?(?:year|season|\d{4})\b|"
                            r"\byear in review\b|\bseason review\b|\bcomfort zone\b|\bbenchmark\b|\bthe making of\b|"
                            r"\bin focus\b|\bdeep dive\b|\bprofile:|\bfeature\b"),
    ("club content", r"\baccess all areas\b|\bbench cam\b|\btunnel cam\b|\bin the dressing room\b|\btraditions\b|"
                     r"\bsurprises?\b|\bmeet the\b|\bday in the life\b|\bunseen\b|\bthrough the lens\b|\bbehind the\b|"
                     r"\bfan (?:of the|stories)\b|\bchristmas (?:jumper|message|video)\b|\bcompetition\b|\bwallpaper\b"),
    ("a feature or round-up", r"^\s*home truths\b|^\s*loan watch\b|\bepisode\b|\bbehind the scenes\b|"
                              r"\bthe big match\b|\bin numbers\b|\bmatchday programme\b|\btickets?\b|"
                              r"\bcompetition\b|^\s*win (?:a|an|signed)\b|\bwallpapers?\b|\bbest bits\b|"
                              r"\bweek in review\b|\bround-?up\b|\bmailbag\b"),
    ("a match result", r"^[A-Z][\w .'&-]+ \d{1,2}\s?[-–]\s?\d{1,2} [A-Z][\w .'&-]+[:|,–-]"),
]
_SKIP_TITLE = [(why, re.compile(rx, re.I)) for why, rx in _SKIP_TITLE]
_SKIP_URL = re.compile(r"/(?:live|gallery|galleries|pictures|in-pictures|photos?|video|videos|av|audio|"
                       r"podcasts?|quiz|quizzes|player-ratings|ratings|match-report|betting|tips|opinion|"
                       r"comment|commentisfree|blogs?|features)(?:/|-|$)", re.I)
_CLUB_SECTION = re.compile(r"^https?://(?:www\.)?arsenal\.com/([^/?#]+)", re.I)
# BBC titles other clubs' stories "Brighton news: …" even when they mention Arsenal
_OTHER_CLUB = re.compile(r"^\s*([A-Z][\w .'&-]{2,30}?) news:", re.I)
_ARSENAL = re.compile(r"\barsenal\b|\bgunners\b|\barteta\b|\bemirates stadium\b|\blondon colney\b|\bthe arsenal\b", re.I)

# News sites (not arsenal.com) only count when the headline is an actual update: an injury or
# return, team news, a signing, departure or contract, an award, the manager confirming
# something, or an official announcement. Features and analysis don't match any of these.
_OFFICIAL = re.compile(r"\bconfirm|\bannounce|\bofficial(?:ly)?\b|\bstatement\b|\bappoint|\bsack|\bbanned?\b|"
                       r"\bcharged?\b|\bfined?\b|\bsuspen|\bapolog|\bunveil|\blaunch|\bnamed\b|\bcaptain\b|\bcalled up\b", re.I)

# arsenal.com only: the kinds of headline that are news. A headline matching none is left out.
_CLUB_NEWS = [
    r"\bteam news\b|\bsquad (?:news|update|named|announced|confirmed|revealed)\b|\bcalled up\b|\bcall-ups?\b",
    r"\bsigns\b|\bsigned (?:for|from|by)\b|\bnew signing\b|\bsigning of\b|\bcontract\b|\bnew (?:long-term )?deal\b|\bextension\b",
    r"\bjoins\b|\bcompletes? (?:move|transfer|loan|switch)\b|\bagree(?:s|d)\b|\b(?:on|season-long|new) loan\b|\bloan (?:move|deal|spell)\b|"
    r"\brecalled\b|\bleaves\b|\bto leave\b|\bdeparts?\b|\bdeparture\b|\breleased\b|\bretires?\b|\bretirement\b",
    r"\bappoint(?:s|ed|ment)\b|\bsteps? down\b|\bconfirm(?:s|ed)?\b|\bannounce[sd]?\b|\bannouncement\b|\bstatement\b",
    r"\bpostponed\b|\brescheduled\b|\brearranged\b|\bnew date\b|\bdate change\b|\bdates? set\b|\bdraw made\b|\bdrawn (?:against|away|at home)\b|"
    r"\bsuspended\b|\bsuspension\b|\bbanned\b|\bcharged\b",
    r"\b(?:player|manager|coach|goal|save|team) of the (?:month|season|year)\b|\bnominat(?:ed|ions?)\b|\bnominees?\b|"
    r"\bshortlist(?:ed)?\b|\baward\b|\bnamed (?:as )?(?:new )?(?:captain|in)\b",
    r"^\s*[^:]{3,40}:?\s*\(?\d{4}\s*[-–]\s*\d{4}\)?\s*$|\btributes? to\b|\bpass(?:ed|es) away\b|\bhas died\b|\brest in peace\b",
]
_CLUB_INJURY = (r"\binjur(?:y|ies|ed)\b|\bfitness (?:update|news|boost|blow)\b|\bruled out\b|\bsidelined\b|\bsurgery\b|"
                r"\bback in training\b|\breturns? to (?:full )?training\b|\bhamstring\b|\bconcussion\b|"
                r"\bout (?:for|until|with)\b|\b(?:set to|will|to) miss\b")
_CLUB_NEWS = re.compile("|".join(_CLUB_NEWS + [_CLUB_INJURY]), re.I)
_CLUB_INJURY = re.compile(_CLUB_INJURY, re.I)
# arsenal.com only: content that can still contain a news word ("behind Hincapie's new contract")
_CLUB_CONTENT = re.compile(
    r"\bevery (?:word|minute|goal|touch|angle)\b|\bpress conference\b|\bfull[- ]match\b|\breplay\b|\bstream\b|\btune in|"
    r"\binside training\b|\btraining (?:shots|snaps)\b|\bfrom the vault\b|\bsaga\b|\bbest (?:moments|stats|goals|bits|saves|wins)\b|"
    r"\bstats\b|\ball of\b|\breflects?\b|\breacts?\b|\breaction\b|\bsit[- ]down\b|\binterview\b|\blong read\b|"
    r"\bchristmas (?:quiz|crackers|cracker|goals)\b|\bfestive\b|\bfpl\b|\bmatch of the week\b|\bguess the\b|"
    r"\banalysed\b|\branked\b|\bremembering\b|\bstory of\b|\bvote\b|\bpick your\b|\bpoll\b|\bstar signs\b|"
    r"\beverything you need to know\b|\bguide\b|\breveal video\b|\bsigned (?:shirts?|balls?|boots)\b|"
    r"^\s*(?:how|why|what|when|where|which|who|behind|inside|do|does|did|can|from|go|\d+|five|seven|ten) ", re.I)
# 'Raya: "We expect a very difficult game"': a player's quote, not news (unless it's about an injury)
_QUOTE = re.compile(r"^[^:]{2,40}:\s*[\"“‘']")

# What counts as the same story: the same person and the same kind of update
# In priority order: a story's main topic is the first that matches ("back in training after
# injury" is a comeback, not another injury story)
_TOPICS = {
    "comeback": r"\bback in training\b|\breturns?\b|\bfit again\b|\bback from injury\b|\bin contention\b|"
                r"\bclose to (?:a )?return\b",
    "injury": r"injur|\bruled out\b|\bblow\b|\bsetback\b|hamstring|\bknee\b|ankle|\bgroin\b|\bcalf\b|"
              r"\bsidelined\b|\bfitness\b|\bscan\b|\bsurgery\b|\bout for\b|\bout until\b|\bmiss(?:es)?\b",
    "contract": r"contract|\bextension\b|\bnew deal\b|\bsigns new\b|\bcommits? future\b",
    "signing": r"\bsign(?:s|ing|ed)?\b|\bjoins?\b|\bcompletes?\b|\bagree(?:s|d)?\b|\bbid\b|\bmove\b|"
               r"\bloan\b|\btransfer\b|\bmedical\b|\bhere we go\b",
    "departure": r"\bleaves?\b|\bexit (?:the club|arsenal)\b|\bdepart|\bsold\b|\breleased\b|\bfarewell\b|\bmoves? to\b",
    # a former player or staff member has died ("Ian Ure: 1939-2026", "Arsenal pay tribute to …")
    "tribute": r"^\s*[^:]{3,40}:\s*\d{4}\s*[-–]\s*\d{4}\s*$|\btribute\b|\bpassed away\b|\bdies\b|\bhas died\b|\brest in peace\b",
    "award": r"\baward\b|\bplayer of the month\b|\bgoal of the month\b|\bnominated\b|\bwins\b",
    "manager": r"\barteta\b.*\b(?:says|insists|reveals|admits|confirms|explains|on)\b|\bpress conference\b",
    "teamnews": r"\bteam news\b|\bsquad\b|\bcalled up\b|\bavailable\b|\bavailability\b",
}
_TOPICS = {k: re.compile(v, re.I) for k, v in _TOPICS.items()}
_STOP = set("a an and are as at be by for from has have he her his in into is it its of on or our out over "
            "says the their they this to up was we were will with after before arsenal gunners".split())


def _words(title: str) -> set[str]:
    return {w for w in re.findall(r"[a-zà-ÿ0-9']+", title.lower()) if w not in _STOP and len(w) > 2}


def is_club_update(it: dict) -> tuple[bool, str]:
    """(keep, reason it was left out)."""
    global _NAMES
    _NAMES = it.get("_names") or []
    title = it.get("title") or ""
    if not title.strip():
        return False, "no headline"
    for why, rx in _SKIP_TITLE:
        if rx.search(title):
            return False, why
    if _SKIP_URL.search(it.get("link") or ""):
        return False, "not a news article (gallery, video, live blog, opinion or similar page)"
    if it.get("club"):
        # arsenal.com: always about the club, but most of it is content (videos, behind the
        # scenes, features), so only its news pages with an actual news headline count
        section = _CLUB_SECTION.search(it.get("link") or "")
        if section and section.group(1).lower() != "news":
            return False, f"club content (arsenal.com/{section.group(1)} page, not news)"
        if _CLUB_CONTENT.search(title):
            return False, "club content, not news"
        if _QUOTE.search(title) and not _CLUB_INJURY.search(title):
            return False, "a quote, not news"
        if not _CLUB_NEWS.search(title):
            return False, "club content, not an update (no injury, team news, transfer, contract or announcement)"
        return True, ""
    other = _OTHER_CLUB.match(title)
    if other and "arsenal" not in other.group(1).lower():
        return False, f"{other.group(1)}'s news, not Arsenal's"
    names = it.get("_names") or []
    if not (_ARSENAL.search(title) or people_in(title, names)):
        return False, "not about Arsenal"
    if not (topics_in(title) or _OFFICIAL.search(title)):
        return False, "not a club update (no injury, team news, transfer, contract or announcement)"
    return True, ""


def people_in(title: str, names: list[str]) -> set[str]:
    low = title.lower()
    found = {n.lower() for n in names if n.lower() in low}
    found |= {n.split()[-1].lower() for n in names if len(n.split()[-1]) > 3
              and re.search(rf"\b{re.escape(n.split()[-1].lower())}\b", low)}
    if re.search(r"\barteta\b", low):
        found.add("arteta")
    return found


PERSONAL = {"comeback", "injury"}  # these are only news about a named player ("Saka ruled out")
_NAMES: list[str] = []            # set by is_club_update, used by topics_in


def topics_in(title: str, names: list[str] | None = None) -> list[str]:
    """The story's main topic (first match in priority order), or an empty list. Injuries and
    returns need a named person: "won the title despite most injuries" isn't injury news."""
    names = _NAMES if names is None else names
    for k, rx in _TOPICS.items():
        if rx.search(title):
            if k in PERSONAL and not (people_in(title, names) or re.search(r"team news|injury update", title, re.I)):
                continue
            return [k]
    return []


def same_story(a: dict, b: dict) -> bool:
    """Two headlines about the same update (from different sites, usually)."""
    wa, wb = _words(a["title"]), _words(b["title"])
    if wa and wb and len(wa & wb) / len(wa | wb) >= 0.5:
        return True
    pa, pb = set(a.get("people") or []), set(b.get("people") or [])
    ta, tb = set(a.get("topics") or []), set(b.get("topics") or [])
    return bool(pa & pb) and bool(ta & tb)


def duplicate_of(it: dict, recent: list[dict], names: list[str], now: datetime) -> dict | None:
    """The earlier headline this one repeats, if any. Fills it['people'] and it['topics']."""
    it["people"] = sorted(people_in(it["title"], names))
    it["topics"] = topics_in(it["title"])
    for r in recent:
        try:
            when = datetime.fromisoformat(r["at"].replace("Z", "+00:00"))
        except (KeyError, ValueError):
            continue
        if now - when <= DUPLICATE_WINDOW and same_story(it, r):
            return r
    return None


def remember(recent: list[dict], it: dict, now: datetime) -> list[dict]:
    recent.append({"title": it["title"], "source": it.get("source", ""), "people": it.get("people", []),
                   "topics": it.get("topics", []), "at": now.astimezone(timezone.utc).isoformat()})
    cutoff = now - DUPLICATE_WINDOW
    return [r for r in recent if datetime.fromisoformat(r["at"].replace("Z", "+00:00")) >= cutoff][-200:]


def club_photo_for(it: dict, club_articles: list[dict]) -> tuple[str, str]:
    """(portrait photo, wide photo) from the newest arsenal.com article about the same player,
    or ('', '') to use the template's own background."""
    people = set(it.get("people") or []) - {"arteta"} or set(it.get("people") or [])
    for a in club_articles:
        hay = (a["title"] + " " + " ".join(a.get("tags") or [])).lower()
        if any(p in hay for p in people):
            r = a.get("renditions") or {}
            return (r.get("portrait_1080_1920") or a.get("image") or "",
                    r.get("landscape_1920_1080") or r.get("xxl_landscape") or a.get("image") or "")
    return "", ""


if __name__ == "__main__":
    for t in sys.argv[1:]:
        ok, why = is_club_update({"title": t})
        print(("KEEP  " if ok else "SKIP  ") + t + ("" if ok else f"   ({why})"))
