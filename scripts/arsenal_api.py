#!/usr/bin/env python3
"""
Match data from arsenal.com (the club's own fixtures, live scores and league tables).

arsenal.com loads its fixture lists and tables from a data service at
afc-prd.graph.arsenal.com. It isn't an official public API, so the club can change
it without notice: every function here raises ClubError when something goes wrong,
and the bot then skips the stories that need it (men's Premier League and Champions
League keep coming from football-data.org).

Matches are converted into the same shape football-data.org uses, so the rest of
the bot treats both sources the same way.

Optional environment variables:
    CLUB_MEN_TEAM_ID     arsenal.com id of the men's team   (default 4dsgumo7d4zupm2ugsvm4zm4d)
    CLUB_WOMEN_TEAM_ID   arsenal.com id of the women's team (default 5rurqie3qt1qav9ir5mkqinn)
    CLUB_APP_VERSION     version the website reports (default 2.10.1; only change if requests start failing)
"""
from __future__ import annotations

import os
from datetime import date, datetime, timedelta, timezone

import requests

API_URL = "https://afc-prd.graph.arsenal.com/graphql"
APP_VERSION = (os.environ.get("CLUB_APP_VERSION") or "2.10.1").strip()
TEAM_IDS = {
    "men": (os.environ.get("CLUB_MEN_TEAM_ID") or "4dsgumo7d4zupm2ugsvm4zm4d").strip(),
    "women": (os.environ.get("CLUB_WOMEN_TEAM_ID") or "5rurqie3qt1qav9ir5mkqinn").strip(),
}
USER_AGENT = ("Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 "
              "(KHTML, like Gecko) Chrome/159.0.0.0 Safari/537.36")

# Competitions the rest of the bot knows by code. PL and CL also get football-data.org's
# ids, so a men's league table can still be read from there.
COMPETITIONS = {
    "premier league": ("PL", 2021, "REGULAR_SEASON"),
    "uefa champions league": ("CL", 2001, None),
    "women's super league": ("WSL", None, "REGULAR_SEASON"),
}

STATUS = {"Fixture": "TIMED", "Played": "FINISHED", "Awarded": "AWARDED", "Postponed": "POSTPONED",
          "Cancelled": "CANCELLED", "Suspended": "SUSPENDED"}
HALF_TIME_PERIOD = 10  # Opta period id for the half-time break


class ClubError(Exception):
    pass


class QueryRejected(ClubError):
    """The service answered but refused the request (e.g. a field it doesn't know)."""


# --------------------------------------------------------------------------- #
# Requests
# --------------------------------------------------------------------------- #
_SCORES = "{ home away }"
_FIXTURES = """query FixturesByIds($date: String = "", $competitions: String = "", $rangeType: String = "",
  $teamIds: String = "", $timeOffset: Float) {
  fixturesByIds(date: $date, competitions: $competitions, rangeType: $rangeType, teamIds: $teamIds,
    timeOffset: $timeOffset) {
    matches {
      matchInfo { id date time competition { id name } contestant { id name code %(position)s } venue { longName } }
      liveData { matchDetails { matchStatus %(period)s
        scores { aggregate %(s)s total %(s)s pen %(s)s et %(s)s ft %(s)s ht %(s)s } } }
    }
  }
}"""
_TABLE = """query GetLeagueTable($competitionId: String = "", $seasonId: String = "") {
  leagueTables(competitionId: $competitionId, seasonId: $seasonId) {
    competition { id }
    tournamentCalendar { id name }
    stage { division { ranking { rank points goalsFor goalsAgainst goaldifference matchesPlayed matchesWon
      matchesDrawn matchesLost contestantName contestantShortName contestantClubName contestantCode } } }
  }
}"""

# The extra fields (home/away position and the match period) make half-time detection
# exact. They aren't used by the website itself, so if the service ever rejects them
# the bot falls back to the website's own list of fields.
_extras_ok = True


def gql(operation: str, query: str, variables: dict) -> dict:
    headers = {
        "accept": "*/*", "content-type": "application/json", "user-agent": USER_AGENT,
        "origin": "https://www.arsenal.com", "referer": "https://www.arsenal.com/",
        "x-arsenal-app-version": APP_VERSION, "x-arsenal-operation-name": operation,
        "x-arsenal-request-source": "Arsenal-Web", "x-hasura-ddn-token": "",
    }
    body = {"operationName": operation, "variables": variables, "query": query}
    try:
        r = requests.post(API_URL, json=body, headers=headers, timeout=30)
    except requests.RequestException as e:
        raise ClubError(f"Network error reaching arsenal.com ({type(e).__name__})") from None
    try:
        data = r.json()
    except ValueError:
        data = None
    if isinstance(data, dict) and data.get("errors"):
        msg = "; ".join(str(e.get("message", "")) for e in data["errors"] if isinstance(e, dict))[:300]
        raise QueryRejected(f"arsenal.com data error: {msg or 'unknown'}")
    if r.status_code != 200:
        raise ClubError(f"arsenal.com data: HTTP {r.status_code}")
    if not isinstance(data, dict):
        raise ClubError("arsenal.com data: the reply wasn't data (the site may have changed)")
    return data.get("data") or {}


def _fixtures_month(team: str, month: date) -> list[dict]:
    global _extras_ok
    variables = {"date": month.replace(day=1).isoformat(), "competitions": "all", "rangeType": "month",
                 "teamIds": TEAM_IDS[team], "timeOffset": 0}
    if _extras_ok:
        try:
            q = _FIXTURES % {"s": _SCORES, "position": "position", "period": "periodId"}
            return (gql("FixturesByIds", q, variables).get("fixturesByIds") or {}).get("matches") or []
        except QueryRejected:
            _extras_ok = False  # the service didn't accept the extra fields; use the website's set
    q = _FIXTURES % {"s": _SCORES, "position": "", "period": ""}
    return (gql("FixturesByIds", q, variables).get("fixturesByIds") or {}).get("matches") or []


def _months(start: date, end: date) -> list[date]:
    out, m = [], start.replace(day=1)
    while m <= end:
        out.append(m)
        m = (m + timedelta(days=32)).replace(day=1)
    return out


def fetch_fixtures(team: str, start: date, end: date, us_id=57) -> list[dict]:
    """The team's matches with kick-off dates from start to end (inclusive), oldest first,
    in football-data.org's format. `us_id` becomes Arsenal's team id in the result."""
    raw = []
    # a day either side, so a late kick-off near midnight isn't missed at the month edge
    for month in _months(start - timedelta(days=1), end + timedelta(days=1)):
        raw.extend(_fixtures_month(team, month))
    out, seen = [], set()
    for r in raw:
        m = convert(r, team, us_id)
        if not m or m["id"] in seen:
            continue
        if not (start <= date.fromisoformat(m["utcDate"][:10]) <= end):
            continue
        seen.add(m["id"])
        out.append(m)
    return sorted(out, key=lambda m: m["utcDate"])


# --------------------------------------------------------------------------- #
# Converting to football-data.org's shape
# --------------------------------------------------------------------------- #
def _pair(scores: dict, key: str) -> dict:
    s = scores.get(key) or {}
    return {"home": s.get("home"), "away": s.get("away")}


def _known(p: dict) -> bool:
    return p.get("home") is not None and p.get("away") is not None


def convert(raw: dict, team: str, us_id=57) -> dict | None:
    info = raw.get("matchInfo") or {}
    details = (raw.get("liveData") or {}).get("matchDetails") or {}
    day = (info.get("date") or "").rstrip("Z")
    clock = (info.get("time") or "").rstrip("Z")
    sides = info.get("contestant") or []
    if not info.get("id") or not day or len(sides) < 2:
        return None
    if any(s.get("position") for s in sides):  # use the explicit home/away marker when we have it
        sides = sorted(sides[:2], key=lambda s: 0 if s.get("position") == "home" else 1)
    our_club_id = TEAM_IDS[team]
    if not any(s.get("id") == our_club_id for s in sides[:2]):
        return None

    def side(s: dict) -> dict:
        ours = s.get("id") == our_club_id
        name = s.get("name") or ""
        return {"id": us_id if ours else s.get("id"), "clubId": s.get("id"), "name": name,
                "shortName": name, "tla": s.get("code") or ""}

    home, away = side(sides[0]), side(sides[1])
    scores = details.get("scores") or {}
    ht, ft, total, pen, et = (_pair(scores, k) for k in ("ht", "ft", "total", "pen", "et"))
    status_raw = details.get("matchStatus") or "Fixture"
    period = details.get("periodId")
    status = STATUS.get(status_raw, "IN_PLAY" if status_raw == "Playing" else "UNKNOWN")
    m: dict = {}
    if status == "TIMED" and not clock:
        status = "TBC"  # kick-off time not announced yet: no preview until it is
    if status_raw == "Playing":
        if period == HALF_TIME_PERIOD:
            status = "PAUSED"
        elif period is None and _known(ht) and not _known(ft):
            # Without the period we only know the first half is over and the 90 minutes aren't.
            # The bot only treats this as half-time shortly after the break starts.
            status = "PAUSED"
            m["halftime_guess"] = True
    play = total if _known(total) else ft
    score = {"halfTime": ht, "fullTime": dict(play), "regularTime": dict(play),
             "extraTime": {"home": 0, "away": 0}, "penalties": {"home": None, "away": None},
             "duration": "EXTRA_TIME" if _known(et) else "REGULAR", "winner": None}
    if _known(pen) and _known(play):
        score.update(duration="PENALTY_SHOOTOUT", penalties=pen,
                     fullTime={"home": play["home"] + pen["home"], "away": play["away"] + pen["away"]})
    if _known(play):
        h, a = score["fullTime"]["home"], score["fullTime"]["away"]
        score["winner"] = "HOME_TEAM" if h > a else ("AWAY_TEAM" if a > h else "DRAW")
    comp = info.get("competition") or {}
    code, fd_id, stage = COMPETITIONS.get((comp.get("name") or "").strip().lower(), ("", None, None))
    hhmmss = (clock + ":00:00")[:8] if clock else "12:00:00"
    m.update({
        "id": f"afc-{info['id']}", "optaId": info["id"], "source": "club", "team": team,
        "utcDate": f"{day}T{hhmmss}Z", "status": status, "matchday": None, "goals": [],
        "competition": {"name": comp.get("name") or "", "code": code, "id": fd_id or comp.get("id"),
                        "clubId": comp.get("id")},
        "stage": stage or "OTHER",
        "homeTeam": home, "awayTeam": away,
        "venue": (info.get("venue") or {}).get("longName") or "",
        "score": score,
    })
    return m


# --------------------------------------------------------------------------- #
# News articles (the list behind arsenal.com/news, which the page loads with JavaScript)
# --------------------------------------------------------------------------- #
SITE = "https://www.arsenal.com"
_ARTICLES = """query GetArticlesByTaxonomy($taxonomy: String = "", $pageNumber: Float = 1, $pageSize: Float = 50,
  $sortField: String = "updated_at", $sort: String = "", $articleTypes: String = "", $excludedArticles: [Float!]! = [],
  $platform: String = "web") {
  getArticlesByTaxonomy(taxonomy: $taxonomy, pageNumber: $pageNumber, pageSize: $pageSize, articleTypes: $articleTypes,
    excludedArticles: $excludedArticles, sortField: $sortField, sort: $sort, platform: $platform) {
    total
    articles { articleId glideId title path taxonomies promoImage promoImageRenditions { type src } articleType }
  }
}"""
NEWS_ARTICLE_TYPES = "40,37,22,29,28"  # the set the news page asks for


def articles(page_size: int = 24, taxonomy: str = "", page: int = 0) -> list[dict]:
    """Newest arsenal.com articles first: {id, link, title, tags, team, type, image, renditions}."""
    data = gql("GetArticlesByTaxonomy", _ARTICLES, {
        "taxonomy": taxonomy, "pageNumber": page, "pageSize": page_size, "sortField": "updated_at", "sort": "",
        "articleTypes": NEWS_ARTICLE_TYPES, "excludedArticles": [], "platform": "web"})
    out = []
    for a in (data.get("getArticlesByTaxonomy") or {}).get("articles") or []:
        path = a.get("path") or ""
        if not path or not a.get("title"):
            continue
        tags = [t for t in (a.get("taxonomies") or []) if isinstance(t, str)]
        link = path if path.startswith("http") else SITE + path
        out.append({"id": link, "link": link, "title": a["title"].strip(), "tags": tags, "team": article_team(tags),
                    "type": a.get("articleType") or "", "image": a.get("promoImage") or "",
                    "renditions": {r.get("type"): r.get("src") for r in a.get("promoImageRenditions") or []
                                   if isinstance(r, dict) and r.get("src")}})
    return out


def article_team(tags: list[str]) -> str | None:
    """'men', 'women' or None (academy, club news...) from an article's tags."""
    low = {t.lower() for t in tags}
    if low & {"academy", "arsenal u18", "arsenal u21", "hale end"}:
        return None
    if "women" in low:
        return "women"
    if "men" in low:
        return "men"
    return None


# --------------------------------------------------------------------------- #
# League tables
# --------------------------------------------------------------------------- #
def season_id(when: datetime | date) -> str:
    y = when.year if when.month >= 7 else when.year - 1
    return f"{y}{y + 1}"


def season_start(when: datetime | date) -> date:
    y = when.year if when.month >= 7 else when.year - 1
    return date(y, 7, 1)


def league_table(competition_id: str, season: str) -> list[dict]:
    """Rows of the league table containing Arsenal, top first."""
    data = gql("GetLeagueTable", _TABLE, {"competitionId": competition_id, "seasonId": season})
    lt = data.get("leagueTables") or {}
    for stage in lt.get("stage") or []:
        for div in stage.get("division") or []:
            rows = div.get("ranking") or []
            if any(is_arsenal_row(r) for r in rows):
                return sorted(rows, key=lambda r: r.get("rank") or 99)
    return []


def is_arsenal_row(r: dict) -> bool:
    return (r.get("contestantCode") or "").upper() == "ARS" or "arsenal" in (r.get("contestantName") or "").lower()


def now_utc() -> datetime:
    return datetime.now(timezone.utc)
