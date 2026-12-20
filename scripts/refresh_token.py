#!/usr/bin/env python3
"""
Keep the Instagram access token alive.

Unified Login tokens (Meta's setup for new apps) are business "system user" tokens.
If you chose "never expire" when creating the configuration, there is nothing to
renew: this job just checks the token still works and fails loudly (GitHub emails
you) if it doesn't. The rest of this file is for Instagram Login tokens ("IG..."):

Long-lived Instagram tokens last 60 days. Refreshing one (it must be at least
24 hours old) gives a token valid for another 60 days. This script refreshes
the token and, if Instagram returns a new token string, saves it back into
the IG_ACCESS_TOKEN repository secret using GH_PAT.

Environment variables:
    IG_ACCESS_TOKEN    current long-lived token (repository secret)
    GH_PAT             GitHub fine-grained token with "Secrets: Read and write"
                       on this repo (only needed if Instagram rotates the token)
    GITHUB_REPOSITORY  set automatically by GitHub Actions
"""
import os
import sys
from base64 import b64encode

import requests
from nacl import encoding, public

TOKEN = (os.environ.get("IG_ACCESS_TOKEN") or "").strip()
GH_PAT = (os.environ.get("GH_PAT") or "").strip()
REPO = os.environ.get("GITHUB_REPOSITORY") or ""
SECRET_NAME = "IG_ACCESS_TOKEN"


def refresh(token: str) -> tuple[str, int]:
    try:
        r = requests.get(
            "https://graph.instagram.com/refresh_access_token",
            params={"grant_type": "ig_refresh_token", "access_token": token},
            timeout=60,
        )
    except requests.RequestException as e:
        sys.exit(f"Network error refreshing token ({type(e).__name__})")
    body = r.json() if r.headers.get("content-type", "").startswith("application/json") else {}
    if r.status_code != 200 or "access_token" not in body:
        msg = (body.get("error") or {}).get("message") or r.text[:300]
        sys.exit(f"❌ Token refresh failed (HTTP {r.status_code}): {msg}\n"
                 "If the token has expired, generate a new one in the Meta App Dashboard "
                 "and update the IG_ACCESS_TOKEN secret.")
    return body["access_token"], int(body.get("expires_in", 0))


def save_secret(value: str) -> None:
    gh = requests.Session()
    gh.headers.update({
        "Authorization": f"Bearer {GH_PAT}",
        "Accept": "application/vnd.github+json",
        "X-GitHub-Api-Version": "2022-11-28",
    })
    key = gh.get(f"https://api.github.com/repos/{REPO}/actions/secrets/public-key", timeout=30)
    if key.status_code != 200:
        sys.exit(f"❌ Couldn't read the repo's secret key (HTTP {key.status_code}). "
                 "Check that GH_PAT has 'Secrets: Read and write' on this repository.")
    k = key.json()
    box = public.SealedBox(public.PublicKey(k["key"].encode(), encoding.Base64Encoder()))
    encrypted = b64encode(box.encrypt(value.encode())).decode()
    put = gh.put(
        f"https://api.github.com/repos/{REPO}/actions/secrets/{SECRET_NAME}",
        json={"encrypted_value": encrypted, "key_id": k["key_id"]},
        timeout=30,
    )
    if put.status_code not in (201, 204):
        sys.exit(f"❌ Couldn't update the {SECRET_NAME} secret (HTTP {put.status_code}).")


def check_unified() -> None:
    try:
        r = requests.get("https://graph.facebook.com/v26.0/me/assigned_instagram_accounts",
                         params={"fields": "id,username", "access_token": TOKEN}, timeout=60)
    except requests.RequestException as e:
        sys.exit(f"Network error checking the token ({type(e).__name__})")
    body = r.json() if r.headers.get("content-type", "").startswith("application/json") else {}
    if r.status_code != 200:
        msg = (body.get("error") or {}).get("message") or r.text[:300]
        sys.exit(f"❌ The Instagram token no longer works (HTTP {r.status_code}): {msg}\n"
                 "Generate a new one under API setup with Unified login (choose 'never expire') "
                 "and update the IG_ACCESS_TOKEN secret.")
    names = ", ".join("@" + (a.get("username") or a.get("id", "?")) for a in body.get("data", []))
    print(f"✅ Unified Login token works ({names or 'no accounts assigned!'}). "
          "Tokens set to 'never expire' don't need renewing.")


def main() -> None:
    if not TOKEN:
        sys.exit("IG_ACCESS_TOKEN secret is missing.")
    if not TOKEN.startswith("IG"):
        check_unified()
        return
    new_token, expires_in = refresh(TOKEN)
    print(f"::add-mask::{new_token}")  # hide the new token if anything ever prints it
    days = expires_in // 86400
    if new_token == TOKEN:
        print(f"✅ Token refreshed; valid for about {days} more days.")
        return
    if not GH_PAT:
        sys.exit("❌ Instagram issued a new token, but GH_PAT isn't set, so it can't be saved. "
                 "Add a GH_PAT secret (see README), or the current token will lapse in 60 days.")
    save_secret(new_token)
    print(f"✅ New token saved to the {SECRET_NAME} secret; valid for about {days} days.")


if __name__ == "__main__":
    main()
