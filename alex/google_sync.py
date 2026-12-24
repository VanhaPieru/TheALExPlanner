"""The Google calendar sync (QoL-21 G3, docs/sync.md#comparing-and-applying, #life-of-the-calendar, #google-calendar;
D-W319, D-W321, D-W322, D-W323, D-W329).

**Preview, then apply exactly that preview, once** (as the Garmin dry run, D-W141). ``preview`` reads Google (the
calendar, the app's own events (past ones only for their ids) and the other events of the range, to count them: 3
calls) and compares them with the events the plan wants; nothing changes anywhere. ``apply`` runs that preview (its ``preview_id``: one use, 30 minutes, the last 8 kept) one call at a
time, and is refused (409 ``stale``) when the plan's events changed since the preview.

**Identity** (D-W319): an event's id is ``sha1("session:<session id>")`` (or ``sha1("week:<monday>")``) in hex, so a
moved session updates its event and a retried create can never make a duplicate. Private extended properties mark the
app's events: ``alex = "1"``, ``alex_kind``, ``alex_sid`` / ``alex_week`` and ``alex_hash`` (the hash of what the app
wrote). No per-event link in the workspace: Google holds it. When an event dated before today holds that id (a frozen
session caught up to the future, or its event dragged into the past in Google), the past event stays as history and
the session gets a new event, ``sha1("session:<id>:2")`` (``:3``…: ``free_id``, review R2).

**The diff** (sync.md#comparing-and-applying): wanted and not on Google → *Add*; on Google and not wanted any more →
*Remove*; the plan changed (``alex_hash`` ≠ the wanted hash) → *Move* (a new date) or *Change* (time, title, duration,
steps); same plan but the fields on Google differ from ``alex_hash`` → *Edited in Google*, put back (Q5, D-W323). Events
not made by the app are counted, never touched. Events dated before today are never listed, created, changed or deleted
(Q3, D-W322); the range is always today → the last session.

**Apply** (sync.md#comparing-and-applying): inserts, then updates (``If-Match``: a 412 stops,
"the calendar changed since you checked"), then deletes (404 / 410: already gone, fine). An insert answered 409 (the id
is still there as a cancelled event, sync.md#google-facts-and-sources) updates that id back to ``confirmed``
(``If-Match``); an event that is really there is never overwritten (a stop). A rate limit gets the client's one 2 s
retry, then stops; any other error stops.
What was done stays done: with fixed ids a new check and apply carry on without duplicates. A completed sync writes
``google_calendar.last_sync`` and ``synced_hash`` as a system change (saved, not undoable, D-W72).

**Guards** (sync.md#life-of-the-calendar): the plan's calendar belongs to ``google_calendar.account``; a login to
another account is refused before any call (409 ``account_mismatch``); a calendar that is gone answers 409
``calendar_gone``. One Google operation at a time (``_busy``, its own lock: Garmin and Google may run side by side); an
athlete switch clears the previews (``reset``).

Google is called only from ``preview``, ``apply``, ``create_calendar`` (and its rename), ``calendar_info`` and
``remove_calendar``; ``status`` never calls it.
"""
from __future__ import annotations

import base64
import copy
import datetime as dt
import hashlib
import json
import secrets
import threading
import time
from collections import OrderedDict
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Tuple, Union

from alex import google_cal as GC
from alex import messages
from alex import model as M
from alex.event_text import (day_event_times, event_description, event_title, google_start_end, rfc3339,
                             week_event_text)
from alex.exports import ExportError, rendered_days, week_note_events
from alex.freeze import local_timestamp
from alex.multisport import event_days
from alex.ops import OpsError, issue
from alex.store import Patch
from alex.messages import msg as _m        # QoL-17: coded messages (language-and-units.md#api-messages)

PREVIEW_TTL_S = 30 * 60
PREVIEWS_KEEP = 8
DEFAULT_NAME = "ALEX – runs"
CALENDAR_DESCRIPTION = "Made by ALEX Planner. Edits here are replaced at the next sync."
NAME_MAX = 200
WRITTEN = ("summary", "description", "start", "end", "transparency")   # what "changed" compares
KINDS = ("add", "move", "change", "edited", "remove")

MSG_BUSY = _m("google_sync.busy", "Another Google calendar operation is running: wait for it to finish.")
MSG_STALE = _m("google_sync.stale",
               "The plan changed since you checked, or this check is old or was used: check again.")
MSG_CONFLICT = _m("google_sync.conflict", "The calendar changed since you checked: check again.")
MSG_OFFLINE_PART = _m("google_sync.offline_part",
                      "Google couldn't be reached: the rest wasn't sent. What was done stays done.")
MSG_NO_CALENDAR = _m("google_sync.no_calendar", "This plan has no Google calendar yet: create the calendar first.")
MSG_NO_ATHLETE = _m("google_sync.no_athlete", "No athlete is open: Google is off.")

_busy = threading.Lock()                    # one Google operation at a time (not Garmin's lock)
_previews: "OrderedDict[str, Preview]" = OrderedDict()
_progress: Dict[str, Any] = {"active": False}
_status_cache: Dict[str, Any] = {}
_sleep: Callable[[float], None] = time.sleep   # the client's one rate-limit wait (tests replace it)
_tz: Optional[dt.tzinfo] = None             # the zone of the event times (None: this PC's; tests fix one)


def progress() -> Dict[str, Any]:
    """The running Google operation's step (``{active, step, done, total, source}``); ``{"active": False}`` idle."""
    return dict(_progress)


def _say(step: str, done: Optional[int] = None, total: Optional[int] = None) -> None:
    _progress.pop("step_code", None)
    _progress.pop("step_params", None)
    _progress.update(active=True, source="google", done=done, total=total, **messages.field("step", step))


def _idle() -> None:
    _progress.clear()
    _progress["active"] = False


def reset() -> None:
    """Forget every preview and the status cache (an athlete switch, tests). The stored logins stay."""
    _previews.clear()
    _status_cache.clear()
    _idle()


# ============================================================================= errors
_STATUS = {"busy": 409, "stale": 409, "not_set_up": 409, "not_connected": 409, "reconnect": 409, "no_store": 409,
           "no_calendar": 409, "calendar_gone": 409, "account_mismatch": 409, "athlete": 409, "bad_client": 422,
           "folder_refused": 422, "name": 422, "offline": 503, "rate_limited": 429, "http": 502, "export": 422}


def error(kind: str, message: str, status: Optional[int] = None, **detail: Any) -> OpsError:
    """A refusal in the API's ``{error, issues, detail}`` shape; ``detail.google`` names the kind for the screens."""
    msg = message or kind
    return OpsError(status or _STATUS.get(kind, 502), msg, [issue("error", "request", None, None, msg)],
                    {"google": kind, **detail})


def from_google(e: GC.GoogleError) -> OpsError:
    extra = {}
    if e.status is not None:
        extra["status"] = e.status
    if e.reason:
        extra["reason"] = e.reason
    return error(e.kind, e.message, **extra)


# ============================================================================= what the plan wants (sync.md#events)
def event_id(kind: str, key: str) -> str:
    """The fixed event id (D-W319): sha1 hex of ``session:<id>`` / ``week:<monday>`` (base32hex-safe, 40 long)."""
    return hashlib.sha1(f"{kind}:{key}".encode("utf-8")).hexdigest()


def _norm_text(v: Any) -> str:
    s = str(v or "").replace("\r\n", "\n").replace("\r", "\n")
    return "\n".join(line.rstrip() for line in s.split("\n")).strip()


def _norm_when(v: Any) -> Dict[str, str]:
    """A ``start`` / ``end`` as a UTC instant (``dateTime``) or a date, whatever offset or zone Google answers in."""
    v = v if isinstance(v, dict) else {}
    if v.get("dateTime"):
        try:
            t = dt.datetime.fromisoformat(str(v["dateTime"]).replace("Z", "+00:00"))
        except ValueError:
            return {"dateTime": str(v["dateTime"])}
        if t.tzinfo is None:
            t = t.replace(tzinfo=dt.timezone.utc)
        return {"dateTime": t.astimezone(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")}
    if v.get("date"):
        return {"date": str(v["date"])}
    return {}


def written(ev: Dict[str, Any]) -> Dict[str, Any]:
    """The fields the app writes, normalised the same way on both sides (line ends, trailing spaces, times to UTC;
    Google leaves ``transparency`` out when it is ``opaque``)."""
    return {"summary": _norm_text(ev.get("summary")), "description": _norm_text(ev.get("description")),
            "start": _norm_when(ev.get("start")), "end": _norm_when(ev.get("end")),
            "transparency": ev.get("transparency") or "opaque"}


def written_hash(ev: Dict[str, Any]) -> str:
    return hashlib.sha1(json.dumps(written(ev), sort_keys=True, ensure_ascii=False).encode("utf-8")).hexdigest()


@dataclass
class Wanted:
    id: str
    kind: str                       # session | week
    key: str                        # the session id, or the Monday
    date: dt.date
    time: Optional[str]             # "06:30–07:25", None for all-day
    body: Dict[str, Any]
    hash: str


def _time_text(start: Optional[dt.datetime], end: Optional[dt.datetime]) -> Optional[str]:
    if start is None or end is None:
        return None
    return f"{start:%H:%M}–{end:%H:%M}"


def wanted_events(ws: M.Workspace, since: dt.date, tz: Optional[dt.tzinfo] = None) -> List[Wanted]:
    """The events the plan wants from ``since`` on (sync.md#comparing-and-applying): one per session dated ``since`` or
    later (one for all the legs of a multisport session, under its first leg's id), one per week with a
    note whose Sunday is ``since`` or later (when ``week_notes`` is on). ``ExportError`` when a day can't be built."""
    gc = ws.google_calendar or M.GoogleCalendar()
    s = ws.settings
    days = event_days(d for d, _p, _v, _f in rendered_days(ws, start=since))
    strength = {p.key: p for p in ws.strength_phases}
    out: List[Wanted] = []
    for day, when in zip(days, day_event_times(days, s.event_times)):
        sid = day.entry.id
        start, end = google_start_end(when, tz)
        body = {"summary": event_title(day, s.garmin_prefix or ""),
                "description": event_description(day, strength, note=bool(gc.session_notes), layout="google",
                                                 prefix=s.garmin_prefix or ""),
                "start": start, "end": end, "transparency": "transparent" if when.all_day else "opaque",
                "reminders": {"useDefault": False}}
        h = written_hash(body)
        body["extendedProperties"] = {"private": {"alex": "1", "alex_kind": "session", "alex_sid": sid,
                                                  "alex_hash": h}}
        out.append(Wanted(event_id("session", sid), "session", sid, day.date, _time_text(when.start, when.end),
                          body, h))
    if gc.week_notes:
        for monday, label, phase, note in week_note_events(ws, start=since):
            title, text = week_event_text(label, phase, note)
            body = {"summary": title, "description": text, "start": {"date": monday.isoformat()},
                    "end": {"date": (monday + dt.timedelta(days=7)).isoformat()}, "transparency": "transparent",
                    "reminders": {"useDefault": False}}
            h = written_hash(body)
            body["extendedProperties"] = {"private": {"alex": "1", "alex_kind": "week", "alex_week": monday.isoformat(),
                                                      "alex_hash": h}}
            out.append(Wanted(event_id("week", monday.isoformat()), "week", monday.isoformat(), monday, None, body, h))
    return out


def free_id(w: Wanted, history: "set") -> Wanted:
    """R2 (review of Dec 3, 2026): the event id ``w`` gets on Google. Its fixed id (D-W319), unless an event dated
    before today holds that id: then the same id with a generation, ``sha1("session:<id>:2")``, ``:3``… the first one no
    past event holds. That past event is history (D-W322): it stays on its day as it is, and the session, moved to the
    future since (a catch-up, D-W88, or its event dragged into the past in Google), gets a new event. Deterministic:
    the next check finds the same past events, so it picks the same id, and a retried insert can't make a duplicate."""
    if w.id not in history:
        return w
    g = 2
    while True:
        nid = event_id(w.kind, f"{w.key}:{g}")
        if nid not in history:
            return replace(w, id=nid)
        g += 1


def fingerprint(wanted: List[Wanted], calendar_id: Optional[str] = None) -> str:
    """One hash of a set of events (ids and contents): the preview's staleness check."""
    rows = sorted((w.id, w.hash) for w in wanted)
    return hashlib.sha1(json.dumps([calendar_id or "", rows]).encode("utf-8")).hexdigest()


SYNCED_PREFIX = "d1:"
_EPOCH = dt.date(2000, 1, 1)


def _last_day(w: Wanted) -> dt.date:
    return w.date + dt.timedelta(days=6) if w.kind == "week" else w.date


def day_digests(wanted: List[Wanted]) -> Dict[dt.date, bytes]:
    """Per day (a session's date, a week event's Sunday): 4 bytes of the hash of that day's events (ids, contents)."""
    by_day: Dict[dt.date, List[Tuple[str, str]]] = {}
    for w in wanted:
        by_day.setdefault(_last_day(w), []).append((w.id, w.hash))
    return {d: hashlib.sha1(json.dumps(sorted(rows)).encode("utf-8")).digest()[:4] for d, rows in by_day.items()}


def synced_hash(wanted: List[Wanted]) -> str:
    """``google_calendar.synced_hash``: what the last sync left on Google, as one short digest per day (``d1:`` +
    base64url of a 2-byte day number and a 4-byte digest per day, 8 characters a day). Per day, so the days that became
    history since (a frozen day renders from its snapshot) drop out of the comparison."""
    raw = b"".join((d - _EPOCH).days.to_bytes(2, "big") + h for d, h in sorted(day_digests(wanted).items())
                   if 0 <= (d - _EPOCH).days < 65536)
    return SYNCED_PREFIX + base64.urlsafe_b64encode(raw).decode("ascii").rstrip("=")


def read_synced(text: Optional[str]) -> Optional[Dict[dt.date, bytes]]:
    """``synced_hash`` back to its per-day digests; None for none or an unknown form."""
    if not text or not text.startswith(SYNCED_PREFIX):
        return None
    body = text[len(SYNCED_PREFIX):]
    try:
        raw = base64.urlsafe_b64decode(body + "=" * (-len(body) % 4))
    except ValueError:
        return None
    if len(raw) % 6:
        return None
    return {_EPOCH + dt.timedelta(days=int.from_bytes(raw[i:i + 2], "big")): raw[i + 2:i + 6]
            for i in range(0, len(raw), 6)}


def _wanted_or_422(ws: M.Workspace, since: dt.date) -> List[Wanted]:
    try:
        return wanted_events(ws, since, _tz)
    except ExportError as e:
        msg = _m("google_sync.export", "Some sessions can't be built, so the calendar can't be checked: fix them first.")
        raise error("export", msg, problems=[str(p) for p in e.problems]) from None


# ============================================================================= status (never calls Google)
def _gc(ws: Optional[M.Workspace]) -> Optional[M.GoogleCalendar]:
    return ws.google_calendar if ws is not None else None


def out_of_date(ws: M.Workspace, today: dt.date, etag: str = "") -> Optional[bool]:
    """Whether the plan's events from today on differ from what the last sync left on Google (the Sync tab's dot), from
    the plan alone (``synced_hash``, per day: a new day alone never makes it out of date). None without a calendar, or
    when a day can't be built."""
    gc = ws.google_calendar
    if gc is None or not gc.calendar_id:
        return None
    key = json.dumps([etag, today.isoformat(), gc.calendar_id, gc.synced_hash, gc.week_notes, gc.session_notes])
    if etag and _status_cache.get("key") == key:
        return _status_cache["value"]
    try:
        wanted = wanted_events(ws, today, _tz)
    except ExportError:
        value: Optional[bool] = None
    else:
        synced = read_synced(gc.synced_hash)
        if synced is None:
            value = bool(wanted)
        else:
            value = {d: h for d, h in synced.items() if d >= today} != day_digests(wanted)
    _status_cache.clear()
    _status_cache.update(key=key, value=value)
    return value


def status(cfg_dir: Optional[Union[str, Path]], athlete_id: Optional[str], ws: Optional[M.Workspace],
           today: dt.date, etag: str = "") -> Dict[str, Any]:
    """``GET /api/google/status`` (sync.md#google-calendar): what this PC and the plan know, never a Google call."""
    out = GC.status(cfg_dir, athlete_id)
    gc = _gc(ws)
    out.update(athlete_id=athlete_id, calendar=None, last_sync=None, out_of_date=None, week_notes=True,
               session_notes=False)
    if gc is not None:
        out.update(week_notes=bool(gc.week_notes), session_notes=bool(gc.session_notes))
        if gc.calendar_id:
            out.update(calendar={"id": gc.calendar_id, "name": gc.name, "account": gc.account},
                       last_sync=gc.last_sync, out_of_date=out_of_date(ws, today, etag))
    out["account_mismatch"] = bool(gc is not None and gc.calendar_id and gc.account and out.get("account")
                                   and gc.account.lower() != str(out["account"]).lower())
    return out


# ============================================================================= Google, guarded
def _client(cfg_dir: Optional[Union[str, Path]], athlete_id: Optional[str], session: Any = None) -> GC.Client:
    if not athlete_id:
        raise error("athlete", MSG_NO_ATHLETE)
    try:
        c = GC.Client(cfg_dir, athlete_id, session=session, sleep=lambda s: _sleep(s))
        c.login()
    except GC.GoogleError as e:
        if e.kind == "not_connected" and not GC.has_client(cfg_dir):
            raise error("not_set_up", GC.MSG_NOT_SET_UP) from None
        raise from_google(e) from None
    return c


def check_account(c: GC.Client, gc: Optional[M.GoogleCalendar]) -> None:
    """sync.md#life-of-the-calendar: the plan's calendar belongs to ``google_calendar.account``; another connected
    account is refused before any Google call (nothing is written to the other account before the user picks)."""
    if gc is None or not gc.calendar_id or not gc.account:
        return
    connected = c.login().account
    if connected and connected.lower() != gc.account.lower():
        raise error("account_mismatch",
                    _m("google_sync.account_mismatch", "This plan's calendar belongs to {account}. Connect that "
                       "account, or use a new calendar in {connected}.", account=gc.account, connected=connected),
                    calendar_account=gc.account, connected_account=connected)


def _get_calendar(c: GC.Client, gc: M.GoogleCalendar) -> Dict[str, Any]:
    try:
        return c.calendar_get(gc.calendar_id)
    except GC.GoogleError as e:
        if e.kind == "http" and e.status in (404, 410):
            # R1: a calendar is seen only through the Google Cloud project that made it, so a second PC (or a replaced
            # client file) with another project gets the same 404: the first choice is the first PC's client file
            raise error("calendar_gone", _m("google_sync.calendar_gone",
                                            "The calendar \"{name}\" isn't on Google any more, or this PC's client file "
                                            "can't see it: use the client file of the PC that made it, or create it "
                                            "again.", name=gc.name or DEFAULT_NAME),
                        calendar_id=gc.calendar_id, name=gc.name) from None
        raise from_google(e) from None


def _locked(fn: Callable[[], Any]) -> Any:
    if not _busy.acquire(blocking=False):
        raise error("busy", MSG_BUSY)
    try:
        return fn()
    finally:
        _idle()
        _busy.release()


# =========================================================================== preview (sync.md#comparing-and-applying)
@dataclass
class Preview:
    id: str
    athlete_id: str
    cfg_key: str
    calendar_id: str
    today: dt.date
    fingerprint: str
    inserts: List[Wanted] = field(default_factory=list)
    updates: List[Tuple[Wanted, Optional[str]]] = field(default_factory=list)     # (wanted, the event's etag)
    deletes: List[Tuple[str, str]] = field(default_factory=list)                  # (event id, title)
    created: float = field(default_factory=time.monotonic)


def _local(v: Dict[str, Any], tz: Optional[dt.tzinfo]) -> Tuple[Optional[dt.date], Optional[dt.datetime]]:
    """A Google ``start`` / ``end`` as a local date and (for a timed one) local time."""
    if not isinstance(v, dict):
        return None, None
    if v.get("dateTime"):
        try:
            t = dt.datetime.fromisoformat(str(v["dateTime"]).replace("Z", "+00:00"))
        except ValueError:
            return None, None
        if t.tzinfo is not None:
            t = t.astimezone(tz) if tz is not None else t.astimezone()
        t = t.replace(tzinfo=None)
        return t.date(), t
    if v.get("date"):
        try:
            return dt.date.fromisoformat(str(v["date"])), None
        except ValueError:
            return None, None
    return None, None


def _found_view(ev: Dict[str, Any], tz: Optional[dt.tzinfo]) -> Dict[str, Any]:
    """date (the start's local date), last (the last day it covers), time text, title."""
    d, start = _local(ev.get("start") or {}, tz)
    e, end = _local(ev.get("end") or {}, tz)
    last = d
    if start is None and e is not None:            # all-day: the end date is exclusive
        last = e - dt.timedelta(days=1)
    return {"date": d, "last": last or d, "time": _time_text(start, end), "title": str(ev.get("summary") or "")}


def _name_part(summary: str) -> str:
    return summary.split(" · ~")[0] if " · ~" in summary else summary


def _change_reason(w: Wanted, found: Dict[str, Any], fv: Dict[str, Any]) -> Tuple[str, str]:
    """(row kind, reason) of a session or week the plan changed: ``move`` / ``date``, else ``change`` with ``time``,
    ``title``, ``duration``, ``steps`` or ``other``."""
    want, have = written(w.body), written(found)
    if fv["date"] != w.date:
        return "move", "date"
    if want["start"] != have["start"]:
        return "change", "time"
    if _name_part(want["summary"]) != _name_part(have["summary"]):
        return "change", "title"
    if want["summary"] != have["summary"] or want["end"] != have["end"]:
        return "change", "duration"
    if want["description"] != have["description"]:
        return "change", "steps"
    return "change", "other"


def diff(ws: M.Workspace, today: dt.date, found: List[Dict[str, Any]], tz: Optional[dt.tzinfo] = None,
         wanted: Optional[List[Wanted]] = None) -> Dict[str, Any]:
    """sync.md#comparing-and-applying: the rows, the planned calls and the count of events not made by the app. Pure (no
    Google)."""
    wanted = wanted_events(ws, today, tz) if wanted is None else wanted
    wanted_sids = {w.key for w in wanted if w.kind == "session"}
    sessions = {e.id: e for e in ws.calendar}
    rows: List[Dict[str, Any]] = []
    inserts: List[Wanted] = []
    updates: List[Tuple[Wanted, Optional[str]]] = []
    deletes: List[Tuple[str, str]] = []
    seen: set = set()
    foreign = 0

    def row(kind: str, key: str, what: str, date: Optional[dt.date], time_: Optional[str], title: str, reason: str,
            before: Optional[Dict[str, Any]] = None, ref: Optional[str] = None) -> None:
        r = {"kind": kind, "key": key, "what": what, "ref": ref, "date": date.isoformat() if date else None,
             "time": time_, "title": title, "reason": reason}
        if before is not None:
            r["before"] = before
        rows.append(r)

    current: List[Tuple[Dict[str, Any], Dict[str, Any]]] = []
    history: set = set()                                     # ids held by events before today
    for ev in found:
        if not isinstance(ev, dict) or ev.get("status") == "cancelled" or not ev.get("id"):
            continue
        fv = _found_view(ev, tz)
        if fv["last"] is None or fv["last"] < today:
            history.add(str(ev["id"]))                       # before today, never listed or touched
            continue
        current.append((ev, fv))
    wanted = [free_id(w, history) for w in wanted]           # R2: a past event keeps its id, the future one gets another
    by_id = {w.id: w for w in wanted}

    for ev, fv in current:
        props = ((ev.get("extendedProperties") or {}).get("private") or {})
        eid = str(ev["id"])
        w = by_id.get(eid)
        if w is None and props.get("alex") != "1":
            foreign += 1                                     # typed by hand on the app's calendar: left as it is
            continue
        before = {"date": fv["date"].isoformat() if fv["date"] else None, "time": fv["time"], "title": fv["title"]}
        what = "week" if props.get("alex_kind") == "week" else "session"
        if w is None:
            sid = props.get("alex_sid")
            if what == "session" and sid in wanted_sids:
                reason = "duplicate"
            elif what == "session" and sid in sessions:
                reason = "past"                              # moved before today
            else:
                reason = "removed"
            deletes.append((eid, fv["title"]))
            row("remove", eid, what, fv["date"], fv["time"], fv["title"], reason, ref=sid or props.get("alex_week"))
            continue
        seen.add(eid)
        have = written_hash(ev)
        if props.get("alex_hash") != w.hash:
            kind, reason = _change_reason(w, ev, fv)
        elif have != w.hash:
            kind, reason = "edited", "edited"
        else:
            continue
        updates.append((w, ev.get("etag")))
        row(kind, eid, w.kind, w.date, w.time, w.body["summary"], reason, before, ref=w.key)
    for w in wanted:
        if w.id not in seen:
            inserts.append(w)
            row("add", w.id, w.kind, w.date, w.time, w.body["summary"], "new", ref=w.key)
    order = {k: i for i, k in enumerate(KINDS)}
    rows.sort(key=lambda r: (r["date"] or "", order[r["kind"]], r["time"] or "", r["key"]))
    counts = {k: sum(1 for r in rows if r["kind"] == k) for k in KINDS}
    counts["total"] = len(rows)
    return {"rows": rows, "counts": counts, "foreign": foreign, "inserts": inserts, "updates": updates,
            "deletes": deletes}


FOREIGN_PAGE = 2500                       # events not made by the app: counted on one page at most (review m4)


def read_found(c: GC.Client, calendar_id: str, today: dt.date, wanted: List[Wanted]) -> List[Dict[str, Any]]:
    """What the diff compares with (sync.md#comparing-and-applying, review m4): the app's own events, past and future
    (``privateExtendedProperty=alex=1``: one or a few pages, a season's events; the past ones only tell which ids
    history holds, R2), plus the events not made by the app within the sync range (today → the last wanted day), one
    page at most, only to count them. A foreign recurring event with no end is expanded only up to the range's end,
    and a calendar with more than 2500 foreign events there shows a count of 2500."""
    app = c.events_list(calendar_id, None, private="alex=1")
    last = max([_last_day(w) for w in wanted] + [today])
    window = c.events_list(calendar_id, rfc3339(dt.datetime.combine(today, dt.time()), _tz),
                           time_max=rfc3339(dt.datetime.combine(last + dt.timedelta(days=1), dt.time()), _tz),
                           max_results=FOREIGN_PAGE, max_pages=1)
    ids = {e.get("id") for e in app}
    return app + [e for e in window if e.get("id") not in ids
                  and ((e.get("extendedProperties") or {}).get("private") or {}).get("alex") != "1"]


def _range(wanted: List[Wanted], today: dt.date) -> Dict[str, Optional[str]]:
    last = max((w.date for w in wanted if w.kind == "session"), default=None)
    return {"from": today.isoformat(), "to": last.isoformat() if last else None}


def preview(ws: M.Workspace, today: dt.date, cfg_dir: Optional[Union[str, Path]], athlete_id: Optional[str], *,
            session: Any = None) -> Dict[str, Any]:
    """``POST /api/google/preview``: read Google and list what *Update Google calendar* would do; changes nothing."""
    gc = ws.google_calendar
    if gc is None or not gc.calendar_id:
        raise error("no_calendar", MSG_NO_CALENDAR)
    wanted = _wanted_or_422(ws, today)

    def run() -> Dict[str, Any]:
        c = _client(cfg_dir, athlete_id, session)
        check_account(c, gc)
        _say(_m("google_sync.step.reading", "Reading the Google calendar…"))
        try:
            _get_calendar(c, gc)
            found = read_found(c, gc.calendar_id, today, wanted)
        except GC.GoogleError as e:
            raise from_google(e) from None
        d = diff(ws, today, found, _tz, wanted)
        pid = "gp_" + secrets.token_hex(8)
        _previews[pid] = Preview(pid, str(athlete_id), GC._key(cfg_dir, str(athlete_id))[0], gc.calendar_id, today,
                                 fingerprint(wanted, gc.calendar_id), d["inserts"], d["updates"], d["deletes"])
        while len(_previews) > PREVIEWS_KEEP:
            _previews.popitem(last=False)
        return {"preview_id": pid, "rows": d["rows"], "counts": d["counts"], "foreign": d["foreign"],
                "calendar": {"id": gc.calendar_id, "name": gc.name, "account": gc.account},
                "range": _range(wanted, today), "nothing_to_do": not d["rows"]}
    return _locked(run)


# ============================================================================= apply (sync.md#comparing-and-applying)
def _take(preview_id: str, athlete_id: Optional[str], cfg_dir: Optional[Union[str, Path]]) -> Preview:
    p = _previews.get(preview_id)
    if p is None or time.monotonic() - p.created > PREVIEW_TTL_S or p.athlete_id != str(athlete_id or "") \
            or p.cfg_key != GC._key(cfg_dir, str(athlete_id or ""))[0]:
        _previews.pop(preview_id, None)
        raise error("stale", MSG_STALE)
    return p


def apply(preview_id: str, ws: M.Workspace, today: dt.date, now: dt.datetime, cfg_dir: Optional[Union[str, Path]],
          athlete_id: Optional[str], check_writable: Callable[[], None],
          save: Callable[[str, Callable[[M.Workspace], List[Patch]]], None], *, session: Any = None) -> Dict[str, Any]:
    """``POST /api/google/apply``: run exactly that preview, once. Refused (409 ``stale``, nothing sent to Google) when
    the plan's events, the calendar or the day changed since. ``check_writable`` raises 423 / 409 before any call;
    ``save(label, build)`` writes ``last_sync`` and ``synced_hash`` (a system change) after a sync that completed."""
    def run() -> Dict[str, Any]:
        p = _take(preview_id, athlete_id, cfg_dir)               # under the lock: a preview can only run once
        gc = ws.google_calendar
        if gc is None or gc.calendar_id != p.calendar_id or p.today != today:
            _previews.pop(preview_id, None)
            raise error("stale", MSG_STALE)
        wanted = _wanted_or_422(ws, today)
        fp = fingerprint(wanted, gc.calendar_id)
        if fp != p.fingerprint:
            _previews.pop(preview_id, None)
            raise error("stale", MSG_STALE)
        check_writable()
        c = _client(cfg_dir, athlete_id, session)
        check_account(c, gc)
        _previews.pop(preview_id, None)
        res = _run(c, p)
        if res["stopped"] is None:
            stamp = local_timestamp(now)

            def build(ws_now: M.Workspace) -> List[Patch]:
                g = ws_now.google_calendar
                if g is None or g.calendar_id != p.calendar_id:
                    return []                                    # removed or replaced meanwhile: nothing to record
                g = copy.deepcopy(g)
                g.last_sync, g.synced_hash = stamp, synced_hash(wanted)
                return [Patch(("google_calendar",), None, M.to_dict(g))]
            _say(_m("google_sync.step.saving", "Saving the sync time in your workspace…"))
            save("Google calendar sync", build)
            res["last_sync"] = stamp
        return res
    return _locked(run)


def _back(c: GC.Client, cid: str, w: Wanted) -> None:
    """An insert answered 409: the id exists. A deleted (cancelled) event is brought back with ``If-Match``
    (sync.md#google-facts-and-sources); an event that is there (made or moved since the check, or a past one: R2) is
    never overwritten: a 412, so the apply stops with "the calendar changed since you checked"."""
    try:
        ev = c.event_get(cid, w.id)
    except GC.GoogleError as e:
        if not (e.kind == "http" and e.status in (404, 410)):
            raise
        ev = {"status": "cancelled"}                         # gone for good meanwhile: nothing to overwrite
    if ev.get("status") != "cancelled":
        raise GC.GoogleError("http", MSG_CONFLICT, 412, "conditionNotMet")
    c.event_update(cid, w.id, dict(w.body, id=w.id, status="confirmed"), etag=ev.get("etag"))


def _run(c: GC.Client, p: Preview) -> Dict[str, Any]:
    done = {"added": 0, "changed": 0, "removed": 0}
    errors: List[str] = []
    stopped: Optional[str] = None
    message: Optional[str] = None
    total = len(p.inserts) + len(p.updates) + len(p.deletes)
    step = 0
    cid = p.calendar_id

    def tick() -> None:
        nonlocal step
        step += 1
        _say(_m("google_sync.step.count", "Google calendar: {done} / {total}", done=step, total=total), step, total)

    try:
        for w in p.inserts:
            tick()
            try:
                c.event_insert(cid, dict(w.body, id=w.id))
            except GC.GoogleError as e:
                if not (e.kind == "http" and e.status == 409):
                    raise
                _back(c, cid, w)
            done["added"] += 1
        for w, etag in p.updates:
            tick()
            c.event_update(cid, w.id, dict(w.body, id=w.id, status="confirmed"), etag=etag)
            done["changed"] += 1
        for eid, _title in p.deletes:
            tick()
            try:
                c.event_delete(cid, eid)
            except GC.GoogleError as e:
                if not (e.kind == "http" and e.status in (404, 410)):
                    raise                                        # 404 / 410: already gone, fine
            done["removed"] += 1
    except GC.GoogleError as e:
        if e.kind == "http" and e.status == 412:
            stopped, message = "conflict", MSG_CONFLICT
        elif e.kind == "offline" and any(done.values()):
            stopped, message = "offline", MSG_OFFLINE_PART       # review m2: never "Nothing was changed" after a change
        elif e.kind in ("rate_limited", "offline", "reconnect", "not_connected", "not_set_up"):
            stopped, message = e.kind, e.message
        else:
            stopped, message = "error", e.message
        errors.append(message if stopped == "offline" else e.message)
    return {"counts": done, "errors": errors, "errors_codes": messages.codes(errors), "stopped": stopped,
            "message": message, **messages.payload(message), "last_sync": None}


# ============================================================================= the calendar (garmin-and-google.md)
def _clean_name(name: Optional[str], fallback: Optional[str]) -> str:
    n = " ".join(str(name or "").split())
    if not n:
        n = " ".join(str(fallback or "").split()) or DEFAULT_NAME
    if len(n) > NAME_MAX:
        raise error("name", _m("google_sync.name_too_long", "A calendar name is at most {count} characters.",
                               count=NAME_MAX))
    return n


def _calendar_unsure(name: str) -> str:
    """A calendar has no id of ours, so the app can't find one Google made without answering."""
    return _m("google_sync.calendar_unsure", "Google's answer never came, so it may have made the calendar '{name}' or not. "
              "Look in Google Calendar first: delete that calendar if it is there, then try again.", name=name)


def create_calendar(ws: M.Workspace, cfg_dir: Optional[Union[str, Path]], athlete_id: Optional[str],
                    name: Optional[str], check_writable: Callable[[], None],
                    save: Callable[[str, Callable[[M.Workspace], List[Patch]]], None], *, new: bool = False,
                    session: Any = None) -> Dict[str, Any]:
    """``POST /api/google/calendar``: create the plan's calendar in the connected account
    (garmin-and-google.md#google-calendar, *Create the calendar*), or rename the existing one (``calendars.patch``).
    ``new``: create another one even though the plan has a calendar (sync.md#life-of-the-calendar: *Create it again*
    after it was deleted in Google, or *Use a new calendar in* the connected account); the old one is left as it is on
    Google. Recorded as a system change (an undo can't lose the id of a calendar that exists on Google)."""
    gc = ws.google_calendar

    def run() -> Dict[str, Any]:
        check_writable()                     # 423 before anything is created on Google that couldn't be recorded
        c = _client(cfg_dir, athlete_id, session)
        account = c.login().account
        if gc is not None and gc.calendar_id and not new:
            check_account(c, gc)
            nm = _clean_name(name, gc.name)
            _say(_m("google_sync.step.renaming", "Renaming the Google calendar…"))
            _get_calendar(c, gc)
            try:
                c.calendar_patch(gc.calendar_id, summary=nm)
            except GC.GoogleError as e:
                raise from_google(e) from None
            cal_id, made = gc.calendar_id, False
        else:
            nm = _clean_name(name, gc.name if gc is not None else None)
            _say(_m("google_sync.step.creating", "Creating the Google calendar…"))
            try:
                c.access_token()                      # so that a lost answer below is the calendar's, not the login's
                cal = c.calendar_insert(nm, CALENDAR_DESCRIPTION)
            except GC.GoogleError as e:
                if e.maybe_done:
                    raise error("offline", _calendar_unsure(nm)) from None
                raise from_google(e) from None
            cal_id, made = str(cal.get("id") or ""), True
            if not cal_id:
                raise error("http", _calendar_unsure(nm))

        def build(ws_now: M.Workspace) -> List[Patch]:
            g = copy.deepcopy(ws_now.google_calendar) if ws_now.google_calendar is not None else M.GoogleCalendar()
            g.name = nm
            if made:
                g.calendar_id, g.account, g.last_sync, g.synced_hash = cal_id, account or None, None, None
            return [Patch(("google_calendar",), None, M.to_dict(g))]
        save("Google calendar created" if made else "Google calendar renamed", build)
        _previews.clear()
        return {"created": made, "calendar": {"id": cal_id, "name": nm, "account": account or None}}
    return _locked(run)


def calendar_info(ws: M.Workspace, cfg_dir: Optional[Union[str, Path]], athlete_id: Optional[str], *,
                  session: Any = None) -> Dict[str, Any]:
    """``GET /api/google/calendar`` (sync.md#life-of-the-calendar, review m6): the plan's calendar and how many events
    it holds on Google, for *Remove the calendar from Google…* to name them ("… and its 84 events"). Every event counts,
    the app's and the others, a recurring one once (``singleEvents=false``). A read: nothing changes."""
    gc = ws.google_calendar
    if gc is None or not gc.calendar_id:
        raise error("no_calendar", MSG_NO_CALENDAR)

    def run() -> Dict[str, Any]:
        c = _client(cfg_dir, athlete_id, session)
        check_account(c, gc)
        _say(_m("google_sync.step.reading", "Reading the Google calendar…"))
        _get_calendar(c, gc)
        try:
            n = len(c.events_list(gc.calendar_id, None, single_events=False))
        except GC.GoogleError as e:
            raise from_google(e) from None
        return {"calendar": {"id": gc.calendar_id, "name": gc.name, "account": gc.account}, "events": n}
    return _locked(run)


def remove_calendar(ws: M.Workspace, cfg_dir: Optional[Union[str, Path]], athlete_id: Optional[str],
                    check_writable: Callable[[], None],
                    save: Callable[[str, Callable[[M.Workspace], List[Patch]]], None], *,
                    session: Any = None) -> Dict[str, Any]:
    """``DELETE /api/google/calendar`` (sync.md#life-of-the-calendar): delete the plan's calendar and its events from
    Google (the screen asked first), then clear ``calendar_id`` (the name and the options stay). Needs a connection to
    the calendar's account.
    A calendar already gone counts as removed."""
    gc = ws.google_calendar
    if gc is None or not gc.calendar_id:
        raise error("no_calendar", MSG_NO_CALENDAR)

    def run() -> Dict[str, Any]:
        check_writable()
        c = _client(cfg_dir, athlete_id, session)
        check_account(c, gc)
        _say(_m("google_sync.step.removing", "Removing the Google calendar…"))
        gone = False
        try:
            c.calendar_delete(gc.calendar_id)
        except GC.GoogleError as e:
            if not (e.kind == "http" and e.status in (404, 410)):
                raise from_google(e) from None
            gone = True

        def build(ws_now: M.Workspace) -> List[Patch]:
            g = ws_now.google_calendar
            if g is None or g.calendar_id != gc.calendar_id:
                return []
            g = copy.deepcopy(g)
            g.calendar_id = g.account = g.last_sync = g.synced_hash = None
            return [Patch(("google_calendar",), None, M.to_dict(g))]
        save("Google calendar removed", build)
        _previews.clear()
        return {"removed": True, "already_gone": gone, "name": gc.name}
    return _locked(run)


def set_options(ws: M.Workspace, week_notes: Optional[bool], session_notes: Optional[bool],
                save: Callable[[str, Callable[[M.Workspace], List[Patch]]], None]) -> Dict[str, Any]:
    """``PUT /api/google/options``: the *Week notes* / *Session notes* checkboxes (sync.md#events), a system change like
    the rest of ``google_calendar`` (an undo must never bring back an old calendar id). No Google call: the next sync
    follows."""
    def build(ws_now: M.Workspace) -> List[Patch]:
        g = copy.deepcopy(ws_now.google_calendar) if ws_now.google_calendar is not None else M.GoogleCalendar()
        before = (g.week_notes, g.session_notes)
        if week_notes is not None:
            g.week_notes = bool(week_notes)
        if session_notes is not None:
            g.session_notes = bool(session_notes)
        if (g.week_notes, g.session_notes) == before and ws_now.google_calendar is not None:
            return []
        return [Patch(("google_calendar",), None, M.to_dict(g))]
    save("Google calendar options", build)
    return {"ok": True}
