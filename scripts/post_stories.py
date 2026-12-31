#!/usr/bin/env python3
"""
Publish Instagram stories that are due, based on schedule.csv.

Runs inside GitHub Actions every ~5 minutes. For each row whose post_at time
has passed, it asks Instagram to fetch the media from its public URL (your
GitHub Pages site), waits for processing, then publishes it as a story.

Progress is recorded in status.json (keyed by row id), so a story is never
published twice, failed attempts are retried a few times, and the dashboard
can show what happened.

Usage:
    python scripts/post_stories.py           # post everything that is due
    python scripts/post_stories.py --check   # verify token/account/setup only

Environment variables:
    IG_ACCESS_TOKEN   (required) long-lived Instagram user access token
    MEDIA_BASE_URL    public URL where the repo's files are served
                      (default: derived from GITHUB_REPOSITORY -> GitHub Pages)
    TIMEZONE          used for post_at values without a UTC offset
                      (default America/Toronto)
    LATE_LIMIT_HOURS  skip stories more than this many hours overdue (default 12)
    IG_ACCOUNT        optional: Instagram username to post as, if the token covers several accounts
    IG_API_HOST       normally automatic: graph.instagram.com for Instagram Login tokens
                      (they start with "IG"), graph.facebook.com for Unified Login tokens
    IG_API_VERSION    default v26.0
    DRY_RUN           "1" to log what would happen without posting
"""
from __future__ import annotations

import csv
import json
import os
import sys
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from urllib.parse import quote
from zoneinfo import ZoneInfo

import requests

sys.path.insert(0, str(Path(__file__).resolve().parent))
import app_media  # noqa: E402

ROOT = Path(__file__).resolve().parent.parent
SCHEDULE_FILE = ROOT / "schedule.csv"
STATUS_FILE = ROOT / "status.json"

TOKEN = (os.environ.get("IG_ACCESS_TOKEN") or "").strip()
# Two kinds of token work:
#  * Unified Login (Meta's setup for new apps): a business "system user" token, used on graph.facebook.com
#  * Instagram Login (older apps): an Instagram user token starting with "IG", used on graph.instagram.com
API_HOST = (os.environ.get("IG_API_HOST")
            or ("https://graph.instagram.com" if TOKEN.startswith("IG") else "https://graph.facebook.com")).rstrip("/")
LOGIN_TYPE = "Instagram Login" if "graph.instagram.com" in API_HOST else "Unified Login"
API_VERSION = os.environ.get("IG_API_VERSION") or "v26.0"
IG_ACCOUNT = (os.environ.get("IG_ACCOUNT") or "").strip().lstrip("@").lower()
TZ = ZoneInfo(os.environ.get("TIMEZONE") or "America/Toronto")
LATE_LIMIT = timedelta(hours=float(os.environ.get("LATE_LIMIT_HOURS") or 12))
DRY_RUN = (os.environ.get("DRY_RUN") or "").lower() in ("1", "true", "yes")

MAX_ATTEMPTS = 3
IMAGE_EXT = {".jpg", ".jpeg"}
VIDEO_EXT = {".mp4", ".mov"}
FINAL_STATES = {"posted", "failed", "missed", "invalid"}

# Polling for container processing (Meta suggests checking about once a minute,
# for up to ~5 minutes). Images are usually ready almost immediately.
POLL_INTERVAL = int(os.environ.get("POLL_INTERVAL_SECONDS") or 15)
POLL_TIMEOUT_IMAGE = 120
POLL_TIMEOUT_VIDEO = 300


class ApiError(Exception):
    pass


class StillProcessing(Exception):
    pass


# --------------------------------------------------------------------------- #
# Helpers
# --------------------------------------------------------------------------- #
def log(msg: str) -> None:
    print(msg, flush=True)


def now_utc() -> datetime:
    return datetime.now(timezone.utc)


def iso(dt: datetime) -> str:
    return dt.astimezone(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")


def media_base_url() -> str:
    base = (os.environ.get("MEDIA_BASE_URL") or "").strip()
    if base:
        return base.rstrip("/") + "/"
    repo = os.environ.get("GITHUB_REPOSITORY") or ""
    if "/" not in repo:
        raise SystemExit("Set MEDIA_BASE_URL (or run inside GitHub Actions).")
    owner, name = repo.split("/", 1)
    owner = owner.lower()
    if name.lower() == f"{owner}.github.io":
        return f"https://{owner}.github.io/"
    return f"https://{owner}.github.io/{name}/"


def parse_time(value: str) -> datetime:
    value = (value or "").strip()
    if not value:
        raise ValueError("post_at is empty")
    dt = datetime.fromisoformat(value.replace("Z", "+00:00"))
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=TZ)
    return dt.astimezone(timezone.utc)


def row_key(row: dict) -> str:
    rid = (row.get("id") or "").strip()
    return rid or f"{(row.get('post_at') or '').strip()}|{(row.get('media') or '').strip()}"


def load_schedule() -> list[dict]:
    if not SCHEDULE_FILE.exists():
        return []
    with SCHEDULE_FILE.open(newline="", encoding="utf-8-sig") as f:
        rows = []
        for raw in csv.DictReader(f):
            row = {(k or "").strip().lower(): (v or "").strip() for k, v in raw.items()}
            if row.get("media"):
                rows.append(row)
        return rows


def load_status() -> dict:
    try:
        return json.loads(STATUS_FILE.read_text(encoding="utf-8") or "{}")
    except (FileNotFoundError, json.JSONDecodeError):
        return {}


def save_status(status: dict) -> None:
    STATUS_FILE.write_text(json.dumps(status, indent=2, sort_keys=True) + "\n", encoding="utf-8")


# --------------------------------------------------------------------------- #
# Instagram API
# --------------------------------------------------------------------------- #
def api(method: str, path: str, params: dict | None = None) -> dict:
    url = f"{API_HOST}/{API_VERSION}/{path.lstrip('/')}"
    payload = dict(params or {})
    payload["access_token"] = TOKEN
    try:
        if method == "GET":
            r = requests.get(url, params=payload, timeout=60)
        else:
            r = requests.post(url, data=payload, timeout=120)
    except requests.RequestException as e:
        # Don't echo the exception text: it can contain the URL with the token.
        raise ApiError(f"Network error calling Instagram ({type(e).__name__})") from None
    try:
        body = r.json()
    except ValueError:
        body = {"error": {"message": r.text[:300]}}
    if r.status_code >= 400 or "error" in body:
        err = body.get("error", body)
        if isinstance(err, dict):
            msg = err.get("error_user_msg") or err.get("message") or json.dumps(err)
            code = err.get("code")
            if code:
                msg = f"{msg} (code {code})"
        else:
            msg = str(err)
        raise ApiError(f"Instagram API error, HTTP {r.status_code}: {msg}")
    return body


def list_accounts() -> list[dict]:
    """Instagram accounts this token can post to, as [{user_id, username, account_type}]."""
    if LOGIN_TYPE == "Instagram Login":
        a = api("GET", "me", {"fields": "user_id,username,account_type"})
        return [{"user_id": str(a.get("user_id") or a.get("id")), "username": a.get("username"),
                 "account_type": a.get("account_type")}]
    # Unified Login: /me is the business's system user, so ask which Instagram accounts it was given
    res = api("GET", "me/assigned_instagram_accounts", {"fields": "id,username", "limit": 50})
    return [{"user_id": str(a["id"]), "username": a.get("username"), "account_type": None}
            for a in res.get("data", []) if a.get("id")]


def get_account() -> dict:
    accounts = list_accounts()
    if not accounts:
        raise ApiError("This token has no Instagram account assigned. Generate the token again and "
                       "tick your Instagram account when Meta asks which accounts to share.")
    if IG_ACCOUNT:
        for a in accounts:
            if IG_ACCOUNT in ((a.get("username") or "").lower(), a["user_id"]):
                return a
        raise ApiError(f"The IG_ACCOUNT variable is @{IG_ACCOUNT}, but the token only covers: "
                       + ", ".join("@" + (a.get("username") or a["user_id"]) for a in accounts))
    return accounts[0]


def container_info(cid: str) -> dict:
    try:
        return api("GET", cid, {"fields": "status_code,status"})
    except ApiError:
        return api("GET", cid, {"fields": "status_code"})


def wait_until_ready(cid: str, is_video: bool) -> dict:
    deadline = time.monotonic() + (POLL_TIMEOUT_VIDEO if is_video else POLL_TIMEOUT_IMAGE)
    while True:
        info = container_info(cid)
        if info.get("status_code") != "IN_PROGRESS":
            return info
        if time.monotonic() >= deadline:
            raise StillProcessing()
        time.sleep(POLL_INTERVAL)


def publish_story(st: dict, ig_id: str, url: str, is_video: bool) -> str | None:
    """Create (or resume) a container and publish it. Returns the media id
    (None if it turned out to be published already)."""
    cid = st.get("container_id")
    if cid:
        code = container_info(cid).get("status_code")
        if code == "PUBLISHED":
            return None
        if code in ("ERROR", "EXPIRED") or not code:
            cid = None
            st.pop("container_id", None)

    if not cid:
        params = {"media_type": "STORIES", ("video_url" if is_video else "image_url"): url}
        cid = api("POST", f"{ig_id}/media", params)["id"]
        st["container_id"] = cid

    return finish_publish(st, ig_id, cid, is_video)


def finish_publish(st: dict, ig_id: str, cid: str, is_video: bool = False) -> str | None:
    info = wait_until_ready(cid, is_video)
    code = info.get("status_code")
    if code == "PUBLISHED":
        return None
    if code != "FINISHED":
        st.pop("container_id", None)
        detail = info.get("status") or code
        raise ApiError(f"Instagram couldn't process the media ({detail})")

    res = api("POST", f"{ig_id}/media_publish", {"creation_id": cid})
    return res.get("id")


def publish_feed(st: dict, ig_id: str, urls: list[str], caption: str) -> str | None:
    """Publish a feed post: one image, or a carousel of 2-10 images. Images must be JPEG.
    Resumes a container saved in st. Returns the media id (None if already published)."""
    cid = st.get("container_id")
    if cid:
        code = container_info(cid).get("status_code")
        if code == "PUBLISHED":
            return None
        if code in ("ERROR", "EXPIRED") or not code:
            cid = None
            st.pop("container_id", None)
    if not cid:
        if len(urls) == 1:
            cid = api("POST", f"{ig_id}/media", {"image_url": urls[0], "caption": caption})["id"]
        else:
            children = []
            for u in urls[:10]:
                child = api("POST", f"{ig_id}/media", {"image_url": u, "is_carousel_item": "true"})["id"]
                info = wait_until_ready(child, False)
                if info.get("status_code") != "FINISHED":
                    raise ApiError(f"Instagram couldn't process a carousel image ({info.get('status') or info.get('status_code')})")
                children.append(child)
            cid = api("POST", f"{ig_id}/media", {"media_type": "CAROUSEL", "children": ",".join(children),
                                                  "caption": caption})["id"]
        st["container_id"] = cid
    return finish_publish(st, ig_id, cid)


# --------------------------------------------------------------------------- #
# Main flows
# --------------------------------------------------------------------------- #
def check_setup() -> int:
    ok = True
    log(f"Token type: {LOGIN_TYPE} · API host: {API_HOST}/{API_VERSION}")
    log(f"Media base URL: {media_base_url()}")
    if not TOKEN:
        log("❌ IG_ACCESS_TOKEN secret is missing.")
        return 1
    try:
        acct = get_account()
        others = [a for a in list_accounts() if a["user_id"] != acct["user_id"]]
    except ApiError as e:
        log(f"❌ Token check failed: {e}")
        return 1
    log(f"✅ Connected to @{acct.get('username')} (id {acct.get('user_id')})"
        + (f", account type: {acct['account_type']}" if acct.get("account_type") else ""))
    if others:
        log("ℹ️  The token also covers " + ", ".join("@" + (a.get("username") or a["user_id"]) for a in others)
            + ". To post as a different one, set the IG_ACCOUNT variable to its username.")
    if acct.get("account_type") is None:
        log("ℹ️  Make sure this is a Business account: Instagram only allows story publishing "
            "through the API for Business accounts.")
    if acct.get("account_type") not in (None, "BUSINESS"):
        ok = False
        log("⚠️  Instagram only allows story publishing through the API for Business "
            "accounts. Switch in the Instagram app: Settings > Account type and tools.")
    try:
        lim = api("GET", f"{acct.get('user_id')}/content_publishing_limit",
                  {"fields": "quota_usage,config"})
        log(f"✅ Publishing quota: {json.dumps(lim.get('data', lim))}")
    except ApiError as e:
        log(f"⚠️  Couldn't read publishing limit: {e}")
    rows = load_schedule()
    status = load_status()
    pending = [r for r in rows if status.get(row_key(r), {}).get("state") not in FINAL_STATES]
    log(f"Schedule: {len(rows)} rows, {len(pending)} not yet posted.")
    for r in rows:
        p = ROOT / r["media"].lstrip("/")
        if not p.is_file():
            ok = False
            log(f"⚠️  Missing media file for row {row_key(r)}: {r['media']}")
    return 0 if ok else 2


def run() -> int:
    if not TOKEN:
        log("IG_ACCESS_TOKEN is not set; add it as a repository secret.")
        return 1

    rows = load_schedule()
    status = load_status()
    keys = {row_key(r) for r in rows}
    for k in list(status):  # forget rows deleted from the schedule
        if k not in keys:
            del status[k]

    now = now_utc()
    due = []
    for row in rows:
        key = row_key(row)
        st = status.setdefault(key, {"state": "pending", "attempts": 0})
        if st.get("state") in FINAL_STATES:
            continue
        try:
            when = parse_time(row.get("post_at", ""))
        except ValueError as e:
            st.update(state="invalid", error=f"Bad post_at value: {e}")
            continue
        if when <= now:
            due.append((when, key, row))
    due.sort(key=lambda t: t[0])

    if not due:
        log("Nothing due right now.")
        save_status(status)
        return 0

    base = media_base_url()
    try:
        acct = get_account()
    except ApiError as e:
        log(f"Could not reach the Instagram account: {e}")
        save_status(status)
        return 1
    ig_id = acct["user_id"]
    log(f"Posting as @{acct.get('username')} ({len(due)} due)")

    had_error = False
    for when, key, row in due:
        st = status[key]
        media = row["media"].lstrip("/")
        ext = Path(media).suffix.lower()
        label = f"[{key}] {media}"

        if ext not in IMAGE_EXT | VIDEO_EXT:
            st.update(state="invalid", error="Use .jpg/.jpeg images or .mp4/.mov videos")
            log(f"{label}: invalid file type")
            continue
        if not (ROOT / media).is_file():
            st.update(state="invalid", error=f"File not found in repo: {media}")
            log(f"{label}: file missing")
            continue
        if now - when > LATE_LIMIT and not st.get("container_id"):
            st.update(state="missed",
                      error=f"More than {LATE_LIMIT.total_seconds() / 3600:g}h overdue; skipped")
            log(f"{label}: too late, marked missed")
            continue

        link = None if DRY_RUN else app_media.host((ROOT / media).read_bytes(), Path(media).name)
        url = link or base + quote(media)
        try:
            # A link from the app comes straight from the upload, and is signed for GET, so HEAD can't try it.
            reachable = bool(link) or requests.head(url, allow_redirects=True, timeout=30).status_code == 200
        except requests.RequestException:
            reachable = False
        if not reachable:
            st.update(state="waiting",
                      error="Media isn't live on GitHub Pages yet; will retry next run")
            log(f"{label}: not reachable at {url} yet")
            continue

        if DRY_RUN:
            log(f"{label}: DRY RUN, would publish {url}")
            continue

        is_video = ext in VIDEO_EXT
        try:
            media_id = publish_story(st, ig_id, url, is_video)
        except StillProcessing:
            st.update(state="processing", error="Instagram is still processing; will check next run")
            log(f"{label}: still processing")
            save_status(status)
            continue
        except ApiError as e:
            st["attempts"] = int(st.get("attempts", 0)) + 1
            final = st["attempts"] >= MAX_ATTEMPTS
            st.update(state="failed" if final else "retrying", error=str(e))
            log(f"{label}: {'FAILED' if final else 'error, will retry'}: {e}")
            had_error = had_error or final
            save_status(status)
            continue

        st.update(state="posted", posted_at=iso(now_utc()), error=None)
        st.pop("container_id", None)
        if media_id:
            st["media_id"] = media_id
        log(f"{label}: ✅ posted")
        save_status(status)

    save_status(status)
    return 1 if had_error else 0


if __name__ == "__main__":
    sys.exit(check_setup() if "--check" in sys.argv else run())
