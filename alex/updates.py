"""The update check (docs/user-guide.md#new-versions, D-W545): asks GitHub for the number of the latest release, at most
once a day when a page of the app opens, or on the user's button. It only tells: nothing is downloaded or installed.

One GET over HTTPS to one address, without a login, a cookie or anything about the user, the plan or the version they
have. Only the version number is taken from the answer: the address of the release is made here, never read from it. A
failed check says nothing on its own. The choice is ``update_check: "off"`` in ``config.json`` (omitted = on), and the
last answer is in ``update_check.json`` beside it.
"""
from __future__ import annotations

import datetime as dt
import json
import os
import re
import threading
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any, Callable, Dict, Optional, Tuple

from alex import __version__
from alex.store import atomic_write, check_config, config_problem, read_config, write_config

REPOSITORY = "VanhaPieru/TheALEXPlanner"
HOST = "api.github.com"
LATEST_URL = f"https://{HOST}/repos/{REPOSITORY}/releases/latest"          # drafts and pre-releases are left out
RELEASE_URL = f"https://github.com/{REPOSITORY}/releases/tag/v{{version}}"
KEY = "update_check"
OFF = "off"
CACHE_FILE = "update_check.json"
MAX_BYTES = 1_000_000
TIMEOUT_SEC = 10
EVERY = dt.timedelta(days=1)
USER_AGENT = "update-check/1.0"          # names nobody
NO_CHECK_ENV = "ALEX_PLANNER_NO_UPDATE_CHECK"        # set by the tests: no real request, ever
_VERSION = re.compile(r"v?(\d{1,4})\.(\d{1,4})\.(\d{1,4})")
_one = threading.Lock()                  # two windows opened together ask once

#: The answer's bytes for an address; None when there is no release (404). Anything else that goes wrong: ``OSError``.
Fetch = Callable[[str], Optional[bytes]]


class _SameHost(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req: Any, fp: Any, code: int, msg: str, headers: Any, newurl: str) -> Any:
        u = urllib.parse.urlsplit(newurl)                # (GitHub redirects a renamed repository to its number)
        if u.scheme != "https" or u.hostname != HOST:
            raise urllib.error.HTTPError(req.full_url, code, "redirect to another address refused", headers, fp)
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def http_fetch(url: str) -> Optional[bytes]:
    if os.environ.get(NO_CHECK_ENV):
        raise OSError("the update check is switched off")
    request = urllib.request.Request(url, headers={"User-Agent": USER_AGENT, "Accept": "application/vnd.github+json"})
    try:
        with urllib.request.build_opener(_SameHost()).open(request, timeout=TIMEOUT_SEC) as response:
            body = response.read(MAX_BYTES + 1)
    except urllib.error.HTTPError as e:                  # an OSError too
        if e.code == 404:
            return None
        raise
    if len(body) > MAX_BYTES:
        raise OSError("the answer is too long")
    return body


def parse(version: Any) -> Optional[Tuple[int, int, int]]:
    """(0, 9, 0) for "v0.9.0" or "0.9.0"; None for anything else."""
    m = _VERSION.fullmatch(version) if isinstance(version, str) else None
    return (int(m[1]), int(m[2]), int(m[3])) if m else None


def _latest(body: Optional[bytes]) -> Optional[str]:
    """The version of GitHub's answer, "0.10.0" (None: no release). ``ValueError`` when it isn't one."""
    if body is None:
        return None
    try:
        found = parse(json.loads(body.decode("utf-8"))["tag_name"])
    except (KeyError, TypeError, RecursionError):
        found = None
    if found is None:
        raise ValueError("no version number in the answer")
    return ".".join(map(str, found))


# ----------------------------------------------------------------------------- the choice and the last answer
def enabled(cfg: Path) -> bool:
    """Off too while ``config.json`` can't be read: it may say so."""
    return config_problem(cfg) is None and read_config(cfg).get(KEY) != OFF


def set_enabled(on: bool, cfg: Path) -> None:
    check_config(cfg)
    data = read_config(cfg)
    if on:
        data.pop(KEY, None)
    else:
        data[KEY] = OFF
    write_config(cfg, data)


def _when(value: Any) -> Optional[dt.datetime]:
    try:
        return dt.datetime.fromisoformat(value).replace(tzinfo=None)
    except (TypeError, ValueError):
        return None


def _load(cfg: Path) -> Dict[str, Any]:
    try:
        data = json.loads((cfg / CACHE_FILE).read_text(encoding="utf-8"))
    except (OSError, ValueError, RecursionError):
        return {}
    return data if isinstance(data, dict) else {}


def state(cfg: Path, now: dt.datetime) -> Dict[str, Any]:
    """What the app knows, without asking anyone."""
    data = _load(cfg)
    tried, checked = _when(data.get("tried_at")), _when(data.get("checked_at"))
    latest, on = parse(data.get("latest")), enabled(cfg)
    mine = parse(__version__)
    text = ".".join(map(str, latest)) if latest else None
    return {"enabled": on, "version": __version__, "latest": text, "newer": bool(latest and mine and latest > mine),
            "url": RELEASE_URL.format(version=text) if text else None,
            "checked_at": checked.isoformat(timespec="seconds") if checked else None,
            "failed": data.get("failed") is True,
            "due": on and (tried is None or not dt.timedelta(0) <= now - tried < EVERY)}


def check(cfg: Path, now: dt.datetime, fetch: Optional[Fetch] = None, if_due: bool = False) -> Dict[str, Any]:
    """Ask GitHub (``if_due``: only when it is on and a day has passed since the last try). A check that fails keeps the
    last answer, and counts as today's."""
    with _one:
        if if_due and not state(cfg, now)["due"]:
            return state(cfg, now)
        data = {k: v for k, v in _load(cfg).items() if k in ("checked_at", "latest")}
        data["tried_at"] = now.replace(tzinfo=None).isoformat(timespec="seconds")
        try:
            data.update(latest=_latest((fetch or http_fetch)(LATEST_URL)), checked_at=data["tried_at"], failed=False)
        except (OSError, ValueError):
            data["failed"] = True
        try:
            atomic_write(cfg / CACHE_FILE, (json.dumps(data, indent=1) + "\n").encode("utf-8"))
        except OSError:                                  # it is asked again at the next start
            pass
        return {**state(cfg, now), "failed": data["failed"]}
