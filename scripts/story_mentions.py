#!/usr/bin/env python3
"""
Stories that tag (mention) your account: can the bot see them?

When someone tags you in their story, Instagram puts a "mentioned you in their story"
message in your inbox. This script reads your inbox through Instagram's messaging API
and counts those messages. It's the first step towards a dashboard list of everyone who
tagged you during a match, with a button to open each one in Instagram so you can
"Add to your story" in one tap.

Usage:
    python scripts/story_mentions.py --check     # can the token read story tags? (counts only)

What it needs (see README, "Story tags"):
    * the messaging permission on your token: instagram_manage_messages (Unified Login)
      or instagram_business_manage_messages (Instagram Login)
    * in the Instagram app: Settings > Messages and story replies > Message controls >
      Connected tools > Allow access to messages

The Actions log of a public repo is public, so this never prints who tagged you:
usernames are shortened to their first letter.
"""
from __future__ import annotations

import sys
from datetime import datetime, timedelta
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import post_stories as ig  # noqa: E402

LOOKBACK = timedelta(hours=24)   # stories last 24 hours, so older tags are no use
MAX_CONVERSATIONS = 25
MAX_MESSAGES = 20


def parse_meta_time(value: str) -> datetime | None:
    try:
        return datetime.strptime(value, "%Y-%m-%dT%H:%M:%S%z")
    except (TypeError, ValueError):
        return None


def conversations(account_id: str) -> list[dict]:
    path = "me/conversations" if ig.LOGIN_TYPE == "Instagram Login" else f"{account_id}/conversations"
    res = ig.api("GET", path, {"platform": "instagram", "fields": "id,updated_time", "limit": MAX_CONVERSATIONS})
    return res.get("data", [])


def recent_messages(conversation_id: str, since: datetime) -> list[dict]:
    res = ig.api("GET", conversation_id, {"fields": f"messages.limit({MAX_MESSAGES}){{id,created_time}}"})
    out = []
    for msg in (res.get("messages") or {}).get("data", []):
        when = parse_meta_time(msg.get("created_time", ""))
        if when and when >= since:
            out.append(msg)
    return out


def story_mentions(account_id: str, since: datetime) -> list[dict]:
    """[{message_id, at, username, story_id}] for story tags received since `since`."""
    found = []
    for conv in conversations(account_id):
        updated = parse_meta_time(conv.get("updated_time", ""))
        if updated and updated < since:
            continue  # nothing new in this conversation
        for msg in recent_messages(conv["id"], since):
            detail = ig.api("GET", msg["id"], {"fields": "id,created_time,from,story"})
            mention = (detail.get("story") or {}).get("mention")
            if not mention:
                continue
            sender = detail.get("from") or {}
            if str(sender.get("id")) == str(account_id):
                continue  # your own messages
            found.append({"message_id": msg["id"], "at": detail.get("created_time", ""),
                          "username": sender.get("username") or "", "story_id": mention.get("id", "")})
    found.sort(key=lambda m: m["at"], reverse=True)
    return found


def masked(username: str) -> str:
    return f"@{username[0]}***" if username else "an account"


def explain(e: Exception) -> str:
    text = str(e)
    low = text.lower()
    if "code 10)" in low or "code 200)" in low or "permission" in low:
        perm = "instagram_business_manage_messages" if ig.LOGIN_TYPE == "Instagram Login" else "instagram_manage_messages"
        return (f"{text}\n   → The token doesn't have the messaging permission ({perm}), or Meta only allows it "
                "for people with a role on your app (Standard Access). Add the permission and generate a new "
                "token (README, 'Story tags'). If the permission is already there, Meta wants App Review "
                "(Advanced Access) for this.")
    if "code 230)" in low or "connected tools" in low or "access to messages" in low:
        return (f"{text}\n   → Turn on Instagram app > Settings > Messages and story replies > Message controls > "
                "Connected tools > Allow access to messages.")
    if "code 3)" in low or "capability" in low:
        return f"{text}\n   → Your Meta app doesn't have messaging turned on for this use case yet (README, 'Story tags')."
    return text


def check() -> int:
    if not ig.TOKEN:
        ig.log("❌ IG_ACCESS_TOKEN secret is missing.")
        return 1
    try:
        acct = ig.get_account()
    except ig.ApiError as e:
        ig.log(f"❌ Token check failed: {e}")
        return 1
    ig.log(f"Account: @{acct.get('username')} · token type: {ig.LOGIN_TYPE}")
    since = ig.now_utc() - LOOKBACK
    try:
        convs = conversations(acct["user_id"])
    except ig.ApiError as e:
        ig.log(f"❌ Can't read your messages: {explain(e)}")
        return 1
    ig.log(f"✅ The token can read your messages ({len(convs)} recent conversations).")
    try:
        found = story_mentions(acct["user_id"], since)
    except ig.ApiError as e:
        ig.log(f"❌ Couldn't read story tags: {explain(e)}")
        return 1
    if found:
        newest = parse_meta_time(found[0]["at"])
        ago = int((ig.now_utc() - newest).total_seconds() // 60) if newest else None
        ig.log(f"✅ {len(found)} story tag(s) in the last 24 hours"
               + (f"; newest {ago} min ago from {masked(found[0]['username'])}" if ago is not None else "") + ".")
        ig.log("   If any of these came from someone who has no role on your Meta app (a fan, not you or a "
               "tester), the dashboard list will work without App Review.")
    else:
        ig.log("ℹ️  No story tags in the last 24 hours that the token can see.")
        ig.log("   To test: ask a friend who isn't a tester on your Meta app to tag you in a story, wait a "
               "minute, then run this check again. If their tag still doesn't show up here (but you can see it "
               "in the Instagram app), Meta needs App Review (Advanced Access) before the bot can see fans' tags.")
    return 0


if __name__ == "__main__":
    if "--check" in sys.argv[1:]:
        sys.exit(check())
    print(__doc__)
