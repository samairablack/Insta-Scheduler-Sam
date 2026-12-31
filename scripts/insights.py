#!/usr/bin/env python3
"""
The learning loop: collect story performance, compare experiments, write a weekly summary.

    python scripts/insights.py collect   # every run: save story numbers before they expire
    python scripts/insights.py analyze   # weekly: statistics + AI summary with recommendations

How it works
  * Every posted story (scheduled or automatic) is registered in insights.json.
  * Instagram keeps story numbers for only 24 hours, so "collect" saves snapshots
    about 1, 6 and 23 hours after posting. The 23-hour snapshot is the final one.
  * Feed posts and Reels are read 1, 3, 7 and 28 days after posting, and followers are
    counted once a day. Trouble here never stops the stories or anything else.
  * Experiments: a template can have a "B" version (templates/<type>-b.json), and
    the preview story can test two lead times (settings.json). The bot alternates,
    and "analyze" compares them with a permutation test. A winner is only named
    once both sides have at least MIN_SAMPLES stories and the confidence is high.
  * "analyze" builds a list of safe, pre-defined actions from the statistics
    (e.g. "make version B the default"). If ANTHROPIC_API_KEY is set, Claude
    writes a plain-English summary and picks which of those actions to
    recommend; it cannot invent new actions or numbers. Nothing is applied
    automatically: you click Apply in the dashboard.

Environment: IG_ACCESS_TOKEN (needs the instagram_manage_insights permission with
Unified Login, or instagram_business_manage_insights with Instagram Login), ANTHROPIC_API_KEY (optional), AI_MODEL (default claude-haiku-5-5).
"""
from __future__ import annotations

import json
import os
import random
import re
import sys
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from statistics import mean

import requests

sys.path.insert(0, str(Path(__file__).resolve().parent))
import post_stories as ig  # noqa: E402

ROOT = Path(__file__).resolve().parent.parent
INSIGHTS_FILE = ROOT / "insights.json"
SETTINGS_FILE = ROOT / "settings.json"
STATUS_FILE = ROOT / "status.json"
SCHEDULE_FILE = ROOT / "schedule.csv"

SNAPSHOTS = (("1h", 1.0), ("6h", 6.0), ("23h", 22.5))
EXPIRES = timedelta(hours=24)
KEEP_DAYS = 180
WINDOW_DAYS = 28          # analysis looks at the last 4 weeks
MIN_SAMPLES = 5           # per side, before naming a winner
CONFIDENCE_NEEDED = 0.90
AI_MODEL = os.environ.get("AI_MODEL") or "claude-haiku-5-5"
AI_KEY = (os.environ.get("ANTHROPIC_API_KEY") or "").strip()

TYPE_NAMES = {
    "preview": "Matchday preview", "halftime": "Half-time score", "fulltime": "Full-time result",
    "branches1": "Branch List 1", "branches2": "Branch List 2",
    "opponent": "Opponent preview", "headline": "News headline", "table": "League table",
    "scheduled": "Scheduled story",
    "goal": "Goal",
    "lineup": "Team line-up",
}
TYPE_NAMES.update({f"{k}-women": f"Women: {v}" for k, v in list(TYPE_NAMES.items())
                   if k not in ("headline", "scheduled")})


def log(msg: str) -> None:
    print(msg, flush=True)


def now_utc() -> datetime:
    return datetime.now(timezone.utc)


def parse(ts: str) -> datetime:
    return datetime.fromisoformat(ts.replace("Z", "+00:00"))


# --------------------------------------------------------------------------- #
# Files
# --------------------------------------------------------------------------- #
def load() -> dict:
    try:
        d = json.loads(INSIGHTS_FILE.read_text(encoding="utf-8") or "{}")
    except (FileNotFoundError, json.JSONDecodeError):
        d = {}
    d.setdefault("stories", {})
    return d


def save(d: dict) -> None:
    cutoff = now_utc() - timedelta(days=KEEP_DAYS)
    d["stories"] = {k: v for k, v in d["stories"].items() if parse(v["posted_at"]) >= cutoff}
    INSIGHTS_FILE.write_text(json.dumps(d, indent=1, sort_keys=True, ensure_ascii=False) + "\n", encoding="utf-8")


def load_settings() -> dict:
    try:
        return json.loads(SETTINGS_FILE.read_text(encoding="utf-8") or "{}")
    except (FileNotFoundError, json.JSONDecodeError):
        return {}


def register(media_id: str | None, meta: dict) -> None:
    """Called by the posting scripts right after a story goes live."""
    if not media_id:
        return
    d = load()
    if media_id in d["stories"]:
        return
    entry = {"status": "collecting", "snapshots": {}, "posted_at": meta.get("posted_at") or ig.iso(now_utc())}
    entry.update({k: v for k, v in meta.items() if v not in (None, "")})
    d["stories"][media_id] = entry
    save(d)


def sync_scheduled(d: dict) -> int:
    """Register stories posted by the scheduler (status.json) that aren't tracked yet."""
    try:
        status = json.loads(STATUS_FILE.read_text(encoding="utf-8") or "{}")
    except (FileNotFoundError, json.JSONDecodeError):
        return 0
    notes = {}
    try:
        import csv
        with SCHEDULE_FILE.open(newline="", encoding="utf-8-sig") as f:
            for row in csv.DictReader(f):
                rid = (row.get("id") or "").strip()
                if rid:
                    notes[rid] = (row.get("note") or "").strip()
    except FileNotFoundError:
        pass
    added = 0
    for key, st in status.items():
        mid = st.get("media_id")
        if st.get("state") != "posted" or not mid or mid in d["stories"] or not st.get("posted_at"):
            continue
        if now_utc() - parse(st["posted_at"]) > EXPIRES:
            continue  # too late to collect anything
        d["stories"][mid] = {"status": "collecting", "snapshots": {}, "source": "scheduled", "type": "scheduled",
                             "variant": "A", "posted_at": st["posted_at"], "label": notes.get(key) or key}
        added += 1
    return added


# --------------------------------------------------------------------------- #
# Instagram insights
# --------------------------------------------------------------------------- #
BASIC_METRICS = ("reach", "views", "replies", "shares", "total_interactions")


def _value(item: dict):
    if "total_value" in item:
        return (item["total_value"] or {}).get("value")
    vals = item.get("values") or []
    return vals[0].get("value") if vals else None


class TooFewViewers(Exception):
    pass


def _get(media_id: str, params: dict) -> dict:
    try:
        return ig.api("GET", f"{media_id}/insights", params)
    except ig.ApiError as e:
        if "Not enough viewers" in str(e) or "(code 10)" in str(e) and "viewer" in str(e).lower():
            raise TooFewViewers() from None
        raise


def fetch_story_metrics(media_id: str) -> dict:
    out: dict = {}
    try:
        res = _get(media_id, {"metric": ",".join(BASIC_METRICS)})
        for item in res.get("data", []):
            out[item["name"]] = _value(item)
    except ig.ApiError:
        for m in BASIC_METRICS:  # one unsupported metric fails the whole request; try one by one
            try:
                for item in _get(media_id, {"metric": m}).get("data", []):
                    out[item["name"]] = _value(item)
            except ig.ApiError:
                pass
    try:
        res = _get(media_id, {"metric": "navigation", "breakdown": "story_navigation_action_type"})
        for item in res.get("data", []):
            out["navigation"] = _value(item)
            for bd in ((item.get("total_value") or {}).get("breakdowns") or []):
                for r in bd.get("results", []):
                    key = (r.get("dimension_values") or [""])[0].lower()
                    if key:
                        out[key] = r.get("value")
    except ig.ApiError:
        pass
    if not out:
        raise ig.ApiError("No insights returned (does the token have the instagram_manage_insights permission?)")
    return out


def collect() -> int:
    d = load()
    added = sync_scheduled(d)
    if added:
        log(f"Tracking {added} newly posted scheduled stor{'y' if added == 1 else 'ies'}.")
    now = now_utc()
    work = 0
    for mid, s in d["stories"].items():
        if s.get("status") != "collecting":
            continue
        age = now - parse(s["posted_at"])
        if age >= EXPIRES:
            s["status"] = "done" if s.get("final") else ("too_few_viewers" if s.get("too_few") else "missed")
            continue
        for name, hours in SNAPSHOTS:
            if age >= timedelta(hours=hours) and name not in s["snapshots"]:
                if not ig.TOKEN:
                    log("IG_ACCESS_TOKEN missing; can't collect insights.")
                    save(d)
                    return 1
                try:
                    metrics = fetch_story_metrics(mid)
                except TooFewViewers:
                    s["too_few"] = True
                    s["snapshots"][name] = {"at": ig.iso(now), "too_few_viewers": True}
                    log(f"[{mid}] {name}: not enough viewers for Instagram to report numbers")
                except ig.ApiError as e:
                    s["snapshots"][name] = {"at": ig.iso(now), "error": str(e)[:200]}
                    log(f"[{mid}] {name}: {e}")
                else:
                    metrics["at"] = ig.iso(now)
                    s["snapshots"][name] = metrics
                    s["final"] = {k: v for k, v in metrics.items() if k != "at"}
                    s.pop("too_few", None)
                    log(f"[{mid}] {name}: reach {metrics.get('reach')}, exits {metrics.get('tap_exit')}")
                work += 1
                if name == "23h":
                    s["status"] = "done" if s.get("final") else ("too_few_viewers" if s.get("too_few") else "missed")
                break  # at most one snapshot per story per run
    save(d)
    if not work:
        log("No insights due.")
    return 0


# --------------------------------------------------------------------------- #
# Feed posts, Reels and followers
# --------------------------------------------------------------------------- #
FEED_AGES = (("1d", 24), ("3d", 72), ("7d", 168), ("28d", 672))  # hours after posting
FEED_KEEP_DAYS = 365
FEED_FIELDS = "id,caption,media_type,media_product_type,timestamp,permalink"
FEED_METRICS = {
    "REEL": ("reach", "views", "likes", "comments", "saved", "shares", "total_interactions",
             "ig_reels_avg_watch_time", "reels_skip_rate"),
    "FEED": ("reach", "views", "likes", "comments", "saved", "shares", "total_interactions",
             "follows", "profile_visits"),
}
FEED_BUDGET = 60          # seconds per run
FEED_AT_ONCE = 10         # posts read per run
FEED_PAGE = 25


def _feed_values(media_id: str, metrics) -> dict:
    """Numbers Instagram gives. One it leaves out is left out here too, never written as 0."""
    data = ig.api("GET", f"{media_id}/insights", {"metric": ",".join(metrics)}).get("data", [])
    return {i["name"]: _value(i) for i in data if isinstance(_value(i), (int, float))}


def fetch_feed_metrics(media_id: str, kind: str) -> dict:
    try:
        return _feed_values(media_id, FEED_METRICS[kind])
    except ig.ApiError as e:
        if "(code 100)" not in str(e):
            raise
    out: dict = {}
    for i, m in enumerate(FEED_METRICS[kind]):  # one unsupported metric fails the whole request
        try:
            out.update(_feed_values(media_id, (m,)))
        except ig.ApiError as e:
            if "(code 100)" not in str(e):
                raise
        if i == 2 and not out:
            break  # it's the post, not the metric: for example from before the account was a business one
    return out


def feed_due(post: dict, now: datetime) -> tuple[bool, str | None]:
    """Whether an age has passed since the last reading, and which age a reading now stands for.
    A reading more than a quarter late stands for none, so posts are only compared like with like."""
    posted = parse(post["posted_at"])
    last = parse(post["readings"][-1]["at"]) if post["readings"] else None
    passed = [(name, h) for name, h in FEED_AGES if now >= posted + timedelta(hours=h)]
    due = any(last is None or last < posted + timedelta(hours=h) for _, h in passed)
    if not due:
        return False, None
    name, hours = passed[-1]
    return True, name if now <= posted + timedelta(hours=hours * 1.25) else None


def _add_feed(d: dict, items: list[dict], oldest: datetime) -> bool:
    """Remember posts we haven't seen. False once they are too old to keep."""
    for m in items:
        at = datetime.strptime(m["timestamp"], "%Y-%m-%dT%H:%M:%S%z")
        if at < oldest:
            return False
        if m["id"] in d["feed"]:
            continue
        caption = (m.get("caption") or "").strip()
        d["feed"][m["id"]] = {"kind": "REEL" if m.get("media_product_type") == "REELS" else "FEED",
                              "video": m.get("media_type") == "VIDEO", "posted_at": ig.iso(at),
                              "label": caption.splitlines()[0][:120] if caption else "",
                              "link": m.get("permalink"), "readings": []}
    return True


def collect_feed() -> None:
    if not ig.TOKEN:
        return
    stop = time.monotonic() + FEED_BUDGET
    d, now = load(), now_utc()
    d.setdefault("feed", {})
    followers = d.setdefault("followers", {})
    oldest = now - timedelta(days=FEED_KEEP_DAYS)
    try:
        user = ig.get_account()["user_id"]
        today = now.astimezone(ig.TZ).date().isoformat()
        if today not in followers:
            count = ig.api("GET", user, {"fields": "followers_count"}).get("followers_count")
            if isinstance(count, int):
                followers[today] = count
        _add_feed(d, ig.api("GET", f"{user}/media", {"fields": FEED_FIELDS, "limit": FEED_PAGE}).get("data", []), oldest)
        if not d.get("feed_older_done"):  # one page of older posts per run
            ask = {"fields": FEED_FIELDS, "limit": FEED_PAGE}
            if d.get("feed_older_from"):
                ask["after"] = d["feed_older_from"]
            page = ig.api("GET", f"{user}/media", ask)
            more = _add_feed(d, page.get("data", []), oldest)
            paging = page.get("paging") or {}
            d["feed_older_from"] = (paging.get("cursors") or {}).get("after")
            if not more or not paging.get("next") or not d["feed_older_from"]:
                d["feed_older_done"] = True
                d.pop("feed_older_from", None)
        read = 0
        for mid, p in sorted(d["feed"].items(), key=lambda kv: kv[1]["posted_at"], reverse=True):
            due, age = feed_due(p, now)
            if not due:
                continue
            if read >= FEED_AT_ONCE or time.monotonic() > stop:
                break
            p["readings"].append({"age": age, "at": ig.iso(now), "values": fetch_feed_metrics(mid, p["kind"])})
            read += 1
        log(f"Feed posts: {len(d['feed'])} known, {read} read.")
    finally:
        d["feed"] = {k: v for k, v in d["feed"].items() if parse(v["posted_at"]) >= oldest}
        save(d)


# --------------------------------------------------------------------------- #
# Statistics
# --------------------------------------------------------------------------- #
def derived(final: dict) -> dict:
    reach = final.get("reach") or 0
    exits = final.get("tap_exit") or 0
    fwd = final.get("tap_forward") or 0
    out = {"reach": reach, "views": final.get("views"), "replies": final.get("replies") or 0,
           "shares": final.get("shares") or 0}
    out["exit_rate"] = round(exits / reach, 4) if reach else None
    out["skip_rate"] = round(fwd / reach, 4) if reach else None
    out["engagement_rate"] = round(((final.get("replies") or 0) + (final.get("shares") or 0)) / reach, 4) if reach else None
    return out


def permutation_p(a: list[float], b: list[float], rounds: int = 4000, seed: int = 7) -> float:
    """Two-sided p-value for a difference in means, by shuffling group labels."""
    if not a or not b:
        return 1.0
    observed = abs(mean(a) - mean(b))
    pooled, n = a + b, len(a)
    rng = random.Random(seed)
    hits = 0
    for _ in range(rounds):
        rng.shuffle(pooled)
        if abs(mean(pooled[:n]) - mean(pooled[n:])) >= observed - 1e-12:
            hits += 1
    return (hits + 1) / (rounds + 1)


def compare(label_a: str, a: list[dict], label_b: str, b: list[dict]) -> dict:
    """Compare two groups of stories on reach (higher is better) and exit rate (lower is better)."""
    res = {"a": label_a, "b": label_b, "n_a": len(a), "n_b": len(b)}
    for metric, better in (("reach", "higher"), ("exit_rate", "lower")):
        va = [x[metric] for x in a if x.get(metric) is not None]
        vb = [x[metric] for x in b if x.get(metric) is not None]
        if not va or not vb:
            continue
        p = permutation_p(va, vb)
        ma, mb = mean(va), mean(vb)
        winner = None
        if len(va) >= MIN_SAMPLES and len(vb) >= MIN_SAMPLES and 1 - p >= CONFIDENCE_NEEDED:
            winner = label_b if ((mb > ma) if better == "higher" else (mb < ma)) else label_a
        res[metric] = {"mean_a": round(ma, 4), "mean_b": round(mb, 4), "confidence": round(1 - p, 3),
                       "better": better, "winner": winner}
    enough = len(a) >= MIN_SAMPLES and len(b) >= MIN_SAMPLES
    reach_w = (res.get("reach") or {}).get("winner")
    exit_w = (res.get("exit_rate") or {}).get("winner")
    if not enough:
        res["verdict"] = f"Collecting data ({len(a)} vs {len(b)} stories; need {MIN_SAMPLES} each)"
        res["winner"] = None
    elif reach_w and exit_w and reach_w != exit_w:
        res["verdict"] = "Mixed: one wins on reach, the other on keeping viewers"
        res["winner"] = None
    elif reach_w or exit_w:
        res["winner"] = reach_w or exit_w
        res["verdict"] = f"{res['winner']} performs better"
    else:
        res["verdict"] = "No clear difference yet"
        res["winner"] = None
    return res


def build_stats(d: dict, settings: dict) -> dict:
    cutoff = now_utc() - timedelta(days=WINDOW_DAYS)
    rows = []
    for mid, s in d["stories"].items():
        if parse(s["posted_at"]) < cutoff:
            continue
        row = {"media_id": mid, "type": s.get("type", "scheduled"), "variant": s.get("variant", "A"),
               "posted_at": s["posted_at"], "label": s.get("label", ""), "status": s.get("status"),
               "preview_hours": s.get("preview_hours")}
        if s.get("final"):
            row.update(derived(s["final"]))
        rows.append(row)
    measured = [r for r in rows if r.get("reach") is not None]
    by_type = {}
    for r in measured:
        by_type.setdefault(r["type"], []).append(r)
    types = {}
    for t, rs in sorted(by_type.items()):
        er = [r["exit_rate"] for r in rs if r.get("exit_rate") is not None]
        types[t] = {"name": TYPE_NAMES.get(t, t), "stories": len(rs), "avg_reach": round(mean(r["reach"] for r in rs), 1),
                    "avg_exit_rate": round(mean(er), 4) if er else None,
                    "avg_replies": round(mean(r["replies"] for r in rs), 2)}
    experiments = []
    for t in sorted({r["type"] for r in rows}):
        rs = [r for r in measured if r["type"] == t]
        if any(r["variant"] == "B" for r in rows if r["type"] == t) or (ROOT / "templates" / f"{t}-b.json").is_file():
            c = compare("A", [r for r in rs if r["variant"] == "A"], "B", [r for r in rs if r["variant"] == "B"])
            c.update(kind="variant", type=t, name=TYPE_NAMES.get(t, t))
            experiments.append(c)
    base, test = settings.get("preview_hours"), settings.get("preview_hours_test")
    if test:
        rs = [r for r in measured if r["type"] == "preview"]
        c = compare(f"{base:g}h", [r for r in rs if r.get("preview_hours") == base],
                    f"{test:g}h", [r for r in rs if r.get("preview_hours") == test])
        c.update(kind="timing", type="preview", name="Preview timing", values=[base, test])
        experiments.append(c)
    overall_er = [r["exit_rate"] for r in measured if r.get("exit_rate") is not None]
    return {
        "window_days": WINDOW_DAYS, "generated_at": ig.iso(now_utc()),
        "stories_posted": len(rows), "stories_measured": len(measured),
        "stories_too_few_viewers": sum(1 for r in rows if r["status"] == "too_few_viewers"),
        "avg_reach": round(mean(r["reach"] for r in measured), 1) if measured else None,
        "avg_exit_rate": round(mean(overall_er), 4) if overall_er else None,
        "by_type": types, "experiments": experiments,
        "top_stories": sorted(({k: r[k] for k in ("label", "type", "reach", "posted_at")} for r in measured),
                              key=lambda r: -r["reach"])[:5],
    }


def candidate_actions(stats: dict) -> list[dict]:
    """The only changes a recommendation may propose. The dashboard knows how to apply each."""
    acts = []
    for e in stats["experiments"]:
        if e["kind"] == "variant" and e.get("winner") == "B":
            acts.append({"id": f"use-b-{e['type']}", "kind": "make_variant_default", "type": e["type"],
                         "label": f"Make version B the main {e['name']} design and end the test"})
        elif e["kind"] == "variant" and e.get("winner") == "A":
            acts.append({"id": f"keep-a-{e['type']}", "kind": "end_test", "type": e["type"],
                         "label": f"Keep version A of {e['name']} and end the test"})
        elif e["kind"] == "timing" and e.get("winner"):
            value = e["values"][0] if e["winner"] == e["a"] else e["values"][1]
            acts.append({"id": f"preview-{value:g}h", "kind": "set_preview_hours", "value": value,
                         "label": f"Post previews {value:g} hours before kick-off and end the timing test"})
    return acts


def fallback_summary(stats: dict, actions: list[dict]) -> dict:
    if not stats["stories_measured"]:
        return {"summary": "No story numbers yet. Insights appear once stories have been live for an hour "
                           "(and Instagram has enough viewers to report them).", "recommendations": []}
    best = max(stats["by_type"].items(), key=lambda kv: kv[1]["avg_reach"])
    parts = [f"In the last {stats['window_days']} days, {stats['stories_measured']} stories were measured "
             f"with an average reach of {stats['avg_reach']:g}.",
             f"{best[1]['name']} stories reached the most people on average ({best[1]['avg_reach']:g})."]
    for e in stats["experiments"]:
        parts.append(f"{e['name']} test: {e['verdict']}.")
    recs = [{"title": a["label"], "detail": "The statistics show a clear winner in this test.", "action": a}
            for a in actions]
    return {"summary": " ".join(parts), "recommendations": recs}


AI_SYSTEM = """You analyse Instagram story performance for a football fan account and write a short weekly summary.
Rules:
- Use only the numbers in the data provided. Never invent or estimate numbers.
- Be honest about small samples. If an experiment has no winner yet, say it needs more data.
- Reach = unique accounts that saw a story. Exit rate = share of viewers who left the stories at that story (lower is better).
- You may recommend at most 3 things. A recommendation can reference one action_id from the allowed list, or none.
  Never propose an action that is not in the list.
- Output only JSON: {"summary": "<3-5 plain sentences>", "recommendations": [{"title": "<short>", "detail": "<1-2 sentences why>", "action_id": "<id or null>"}]}"""


def ai_summary(stats: dict, actions: list[dict]) -> dict:
    payload = {"stats": stats, "allowed_actions": [{"action_id": a["id"], "does": a["label"]} for a in actions]}
    r = requests.post("https://api.anthropic.com/v1/messages", timeout=90, headers={
        "x-api-key": AI_KEY, "anthropic-version": "2023-06-01", "content-type": "application/json"},
        json={"model": AI_MODEL, "max_tokens": 1200, "system": AI_SYSTEM,
              "messages": [{"role": "user", "content": json.dumps(payload, ensure_ascii=False)}]})
    if r.status_code != 200:
        try:
            msg = r.json().get("error", {}).get("message", "")
        except ValueError:
            msg = r.text[:200]
        raise RuntimeError(f"Claude API HTTP {r.status_code}: {msg}")
    text = "".join(b.get("text", "") for b in r.json().get("content", []) if b.get("type") == "text")
    m = re.search(r"\{.*\}", text, re.S)
    if not m:
        raise RuntimeError("Claude didn't return JSON")
    out = json.loads(m.group(0))
    by_id = {a["id"]: a for a in actions}
    recs = []
    for rec in (out.get("recommendations") or [])[:3]:
        aid = rec.get("action_id")
        if aid and aid not in by_id:
            continue  # the AI pointed at an action that doesn't exist: drop the whole recommendation
        recs.append({"title": str(rec.get("title", ""))[:120], "detail": str(rec.get("detail", ""))[:400],
                     "action": by_id.get(aid) if aid else None})
    return {"summary": str(out.get("summary", ""))[:1500], "recommendations": recs}


def analyze() -> int:
    d = load()
    settings = load_settings()
    stats = build_stats(d, settings)
    actions = candidate_actions(stats)
    source = "statistics"
    if AI_KEY and stats["stories_measured"]:
        try:
            result = ai_summary(stats, actions)
            source = f"Claude ({AI_MODEL})"
        except (RuntimeError, requests.RequestException, ValueError) as e:
            log(f"⚠️  AI summary failed, using the statistics summary instead: {e}")
            result = fallback_summary(stats, actions)
    else:
        if not AI_KEY:
            log("ANTHROPIC_API_KEY not set: writing the statistics-only summary.")
        result = fallback_summary(stats, actions)
    for i, rec in enumerate(result["recommendations"]):
        rec["id"] = f"{stats['generated_at']}-{i}"
    d["analysis"] = {"generated_at": stats["generated_at"], "source": source, "stats": stats, **result}
    save(d)
    log(f"Summary ({source}): {result['summary']}")
    for r in result["recommendations"]:
        log(f" • {r['title']}" + (f"  [action: {r['action']['id']}]" if r.get("action") else ""))
    return 0


if __name__ == "__main__":
    cmd = sys.argv[1] if len(sys.argv) > 1 else "collect"
    if cmd == "analyze":
        sys.exit(analyze())
    code = collect()
    try:
        collect_feed()
    except Exception as e:  # noqa: BLE001 - extra numbers must never fail the run
        log(f"⚠️  Feed numbers: {e}")
    sys.exit(code)
