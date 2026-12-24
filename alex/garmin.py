"""Garmin Connect helpers (python-garminconnect), moved from the old ``plan.py`` in WP1: the plan-workout listing and
the calendar scan the app's sync uses (``alex.garmin_sync``). Plan workouts are found by name prefix; the calendar scan
keeps each Garmin item once. The interactive ``connect`` (whose ``login(None)`` fell back to ``GARMINTOKENS``) and the
old ``cmd_garmin_backup`` were removed in fix pack 2 (m5): every login goes through ``alex.garmin_sync`` (D-W244) and
``plan.py garmin-backup`` uses ``alex.garmin_tools.backup``.

The workbook CLI's push / prune / remove (``cmd_push`` and its helpers) went with the Excel import (D-W261); the app's
sync (WP12, with the past/future fork of D-W11) replaced them.
"""
from __future__ import annotations

import datetime as dt
import re
import time

PAUSE = 0.5

#: Class names (requests', curl_cffi's and Python's own) of "no answer came back"
_NO_ANSWER = {"ConnectionError", "Timeout", "TimeoutError", "gaierror"}


def _chain(e):
    """The error and its causes, the outermost first (python-garminconnect wraps what it got: ``raise ... from``)."""
    out = []
    while e is not None and e not in out:
        out.append(e)
        e = e.__cause__
    return out


def _class_names(e):
    return {k.__name__ for k in type(e).__mro__}


def _status(e):
    """The HTTP status of an error, from its response or the library's text ("API Error 503 - ..."); None when unknown."""
    code = getattr(getattr(e, "response", None), "status_code", None)
    m = re.match(r"API Error (\d{3})\b", str(e))
    return code if isinstance(code, int) else int(m[1]) if m else None


def error_kind(e):
    """``rate_limited`` (HTTP 429), ``login_required`` or ``error``. The library says "authentication" for any failure to
    load the profile at login, so the cause decides: a login is over when Garmin says so (401, 403) or nothing else is
    known, never because Garmin didn't answer, answered 5xx or is refusing requests for now."""
    chain = _chain(e)
    if any("GarminConnectTooManyRequestsError" in _class_names(x) or _status(x) == 429
           or re.search(r"(?<!\d)429(?!\d)", str(x)) for x in chain):
        return "rate_limited"
    if any(_status(x) == 401 for x in chain):
        return "login_required"
    if not any("GarminConnectAuthenticationError" in _class_names(x) for x in chain):
        return "error"
    if any((_status(x) or 0) >= 500 or _class_names(x) & _NO_ANSWER for x in chain):
        return "error"
    for x in chain:                       # the library's own "communication ended in error", unless its text is about the login
        if "GarminConnectConnectionError" in _class_names(x) and _status(x) != 403 and \
                not re.search(r"401|unauthori[sz]ed|authenticat|token", str(x), re.I):
            return "error"
    return "login_required"


def reason(e):
    """The error whose text says what happened: what the library got, rather than its "Failed to retrieve social profile"."""
    return e.__cause__ if e.__cause__ is not None and "GarminConnectAuthenticationError" in _class_names(e) else e


def unreachable(e):
    """No answer from Garmin at all (offline, a timeout, a name that isn't found)."""
    return any(_class_names(x) & _NO_ANSWER or re.search(r"connection error|getaddrinfo|resolve host|timed out", str(x), re.I)
               for x in _chain(e)) and error_kind(e) == "error"


def garmin_plan_workouts(g, prefix):
    found, start = {}, 0
    while True:
        batch = g.get_workouts(start, 100) or []
        for w in batch:
            if str(w.get("workoutName", "")).startswith(prefix):
                found.setdefault(w["workoutName"], []).append(w["workoutId"])
        if len(batch) < 100:
            return found
        start += 100
        time.sleep(PAUSE)


def garmin_calendar(g, d1, d2, plan_ids, prefix):
    # Garmin's month view returns whole weeks, so the days around a month boundary come back twice with the same
    # item id: keep each id once, or a push would "unschedule" the duplicate, i.e. the real entry.
    items, seen, y, m = [], set(), d1.year, d1.month
    while (y, m) <= (d2.year, d2.month):
        data = g.get_scheduled_workouts(y, m) or {}
        for it in data.get("calendarItems") or []:
            if it.get("itemType") != "workout" or it.get("id") in seen:
                continue
            try:
                d = dt.date.fromisoformat(str(it.get("date"))[:10])
            except ValueError:
                continue
            if not (d1 <= d <= d2):
                continue
            if it.get("workoutId") in plan_ids or str(it.get("title", "")).startswith(prefix):
                seen.add(it.get("id"))
                items.append({"id": it.get("id"), "date": d, "workoutId": it.get("workoutId"), "title": it.get("title")})
        m += 1
        if m == 13:
            y, m = y + 1, 1
        time.sleep(PAUSE)
    return items
