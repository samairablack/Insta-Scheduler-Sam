"""
Pictures and videos for Instagram, by way of Sam's scheduler app, so that this repository can be private.

Instagram fetches what it posts from a web address, and nobody can open a private repository's files. With the
repository variable PRIVATE_MODE set to "on", files go into the app's own storage first, and Instagram gets a link
to them that works for a day. Runs show the app a pass that GitHub signs for them, so there is no key to keep.

Without PRIVATE_MODE, or if the app doesn't answer, everything works as before (which needs a public repository).
"""
from __future__ import annotations

import os
import time

import requests

APP = (os.environ.get("APP_URL") or "https://scheduler-1078357960899.us-east1.run.app").strip().rstrip("/")
AUDIENCE = "sam-scheduler"
ON = (os.environ.get("PRIVATE_MODE") or "").strip().lower() in ("on", "1", "true", "yes")


class Refused(Exception):
    """The app or GitHub said no, or didn't answer."""


def _pass() -> str:
    url, key = os.environ.get("ACTIONS_ID_TOKEN_REQUEST_URL"), os.environ.get("ACTIONS_ID_TOKEN_REQUEST_TOKEN")
    if not (url and key):
        raise Refused("the workflow needs `id-token: write` under permissions")
    r = requests.get(f"{url}&audience={AUDIENCE}", headers={"Authorization": f"Bearer {key}"}, timeout=30)
    if not r.ok:
        raise Refused(f"GitHub gave no pass (HTTP {r.status_code})")
    return r.json()["value"]


def _once(data: bytes, name: str) -> str:
    r = requests.post(f"{APP}/internal/club/media", json={"name": name, "size": len(data)},
                      headers={"Authorization": f"Bearer {_pass()}"}, timeout=60)
    if not r.ok:
        raise Refused(f"the app answered {r.status_code}")
    place = r.json()
    up = requests.put(place["upload"], data=data, headers=place["headers"], timeout=300)
    if not up.ok:
        raise Refused(f"the upload was refused (HTTP {up.status_code})")
    return place["link"]


def host(data: bytes, name: str) -> str | None:
    """A link Instagram can use, or None if this is switched off or didn't work."""
    if not ON:
        return None
    problem = ""
    for wait in (0, 3, 10):
        time.sleep(wait)
        try:
            return _once(data, name)
        except (Refused, requests.RequestException, KeyError, ValueError) as e:
            # An address in a network error can hold a pass or a signed link, so only the kind of error is shown.
            problem = str(e) if isinstance(e, Refused) else type(e).__name__
    print(f"⚠️  Couldn't use the scheduler app's storage ({problem}); trying GitHub's public address", flush=True)
    return None
