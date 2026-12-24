"""QoL-18 B2 (docs/planned-vs-done.md#what-is-read-and-kept, D-W262, D-W269, D-W291, D-W292, D-W293): reading completed
activities from Garmin into the athlete's cache, then the auto links (B3, ``alex.matching``). No record (B3, B4), no
screens (B5).

A read covers the days from ``from`` to ``to`` (default: the last read day and the ``OVERLAP_DAYS`` before it, to today,
both included: a watch may sync late; the first read starts 28 days back) and is one Garmin operation: the open
athlete's saved login (``garmin_sync.client``), the one-operation lock (``garmin_sync._busy``), the progress line
(``GET /api/garmin/progress``: "12 of 40 activities"), the account guard (D-W248) and ``_pause`` between requests. It
never starts by itself and never asks for a password (a locked login answers 423 like every other Garmin action).

What it does, in order:
1. lists the activities of the range (one list call, pages of 20 inside the library);
2. brings the index (``garmin-cache/activities.json``) in line with the list: **Garmin is the truth inside the range**. A
   new activity is added, a changed one updated, and the link of any session to a vanished one is cleared (a system
   change at the end); the vanished one leaves the index and its detail file is deleted once that change is saved (Fix
   pack 2 R4: a failed save leaves it for the next read to find gone again);
3. fetches the full activity of every **run** that needs it (new, changed, without detail, or failed before) **dated in
   the last 28 days** (D-W292; older runs stay ``detail: "none"`` and wait for a backfill, except one whose numbers
   changed), oldest first: five requests each (summary, laps, details with ``maxpoly=0`` and ``maxchart=10000``, weather,
   HR zones; garmin-format.md#activities), and those its sport adds (``SportModule.detail_calls``). Other sports keep
   their summary row only (Q6);
4. saves ``garmin_sync.last_activities_read``, the link clearing and (B3) the auto links of ``alex.matching``
   (planned-vs-done.md#matching, over the whole index against the calendar as it is then) as one system change: saved, not
   undoable.

``last_activities_read`` moves only to **the last day read completely**: a Cancel, a 429, a lost login or an activity that
failed leaves the day of the first activity not read as the day to resume from (the next read starts before it), and what
was read stays. A backfill (``details="backfill"``) reads the list of the range it is given, fetches the detail of every
run lacking it (oldest first, failed ones last; all in one run), with the same progress, Cancel and stops as a read,
reports how many remain (after a stop) and never moves ``last_activities_read``.

Only location level ``none`` exists (D-W291): ``alex.activities`` whitelists everything that is kept. No track endpoint is
ever called.
"""
from __future__ import annotations

import datetime as dt
import shutil
import threading
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Set, Tuple

from alex import activities as A
from alex import garmin_sync as GS
from alex import matching as MA
from alex import messages
from alex import model as M
from alex import planned_done
from alex.freeze import local_timestamp
from alex.messages import msg as _m        # QoL-17: coded messages (language-and-units.md#api-messages)
from alex.ops import OpsError, bad_request
from alex.sports import enabled_keys, get_sport, sport_for_activity

FIRST_READ_DAYS = 28            # D-W269: the first read starts this many days back unless a date is given
OVERLAP_DAYS = 3                # a run whose watch synced late can be dated before the last read day: look back this far
DETAIL_WINDOW_DAYS = 28         # D-W292: a read fetches full detail only for runs this many days back (and today); older ones by backfill
MAX_FAILS_IN_A_ROW = 3          # a systemic Garmin or network error stops the run instead of trying every activity

_cancel = threading.Event()     # Cancel was asked: the run stops after the current activity
_active = False                 # a read is running (set while the Garmin lock is held)
_index_cache: Dict[str, Tuple[Tuple[int, int], bool]] = {}   # index path -> ((mtime_ns, size), it can be read)
_count_cache: Dict[str, Tuple[Tuple[int, int], int]] = {}   # index path -> ((mtime_ns, size), runs without full detail)


def reset() -> None:
    """An athlete switch or a test: forget the in-memory cancel flag and counts. The cache files stay (they are the
    athlete's, in the athlete's folder)."""
    _cancel.clear()
    _count_cache.clear()
    _index_cache.clear()


def cancel() -> Dict[str, Any]:
    """Ask the running read to stop after the activity it is on. ``cancelling`` is False when no read is running."""
    if not _active:
        return {"cancelling": False}
    _cancel.set()
    return {"cancelling": True}


def accepted(type_key: Optional[str], sports: Sequence[str]) -> bool:
    """planned-vs-done.md#matching: one of the athlete's enabled ``sports`` accepts this Garmin activity type
    (``SportModule.garmin_activity_types``; run: any type key containing "running"). Such an activity gets its full
    detail and can be linked; any other is an "other"."""
    return sport_for_activity(type_key, sports) is not None


# ============================================================================= what the screen needs at app start
def _signature(path: Path) -> Optional[Tuple[int, int]]:
    try:
        st = path.stat()
    except OSError:
        return None
    return st.st_mtime_ns, st.st_size


def without_detail(folder: Any, sports: Sequence[str]) -> int:
    """Activities of ``sports`` in the index that have no full detail (never fetched, failed, or forgotten). No Garmin
    call; the count is kept until the index file changes."""
    if folder is None:
        return 0
    path = A.index_path(folder)
    sig = _signature(path)
    if sig is None:
        return 0
    hit = _count_cache.get(str(path))
    key = (sig, tuple(sports))
    if hit is not None and hit[0] == key:
        return hit[1]
    try:
        idx = A.read_index(folder)
    except A.CacheError:
        idx = None
    n = sum(1 for r in (idx or {}).get("activities", []) if accepted(r.get("type"), sports) and r.get("detail") != "full")
    _count_cache[str(path)] = (key, n)
    return n


def next_from(last: Optional[dt.date], end: dt.date) -> dt.date:
    """The day a read to ``end`` starts from when none is given: ``OVERLAP_DAYS`` before the last read day ``last``, or 28
    days back when nothing was read yet."""
    if last is None:
        return end - dt.timedelta(days=FIRST_READ_DAYS)
    return min(last, end) - dt.timedelta(days=OVERLAP_DAYS)


def list_lost(ws: M.Workspace, folder: Any) -> bool:
    """Activities were read before, but their list (the index) is damaged or gone: another PC, a file cut short. The next
    read starts ``FIRST_READ_DAYS`` back again, or the days before it would stay empty with no word. Kept until the index
    file changes."""
    if folder is None or not ws.garmin_sync.last_activities_read:
        return False
    path = A.index_path(folder)
    sig = _signature(path)
    if sig is None:
        return True
    hit = _index_cache.get(str(path))
    if hit is None or hit[0] != sig:
        try:
            hit = (sig, A.read_index(folder) is not None)
        except A.CacheError:
            hit = (sig, False)
        _index_cache[str(path)] = hit
    return not hit[1]


def _start_after_loss(start: dt.date, today: dt.date) -> dt.date:
    return min(start, today - dt.timedelta(days=FIRST_READ_DAYS))


def _last_read(ws: M.Workspace) -> Optional[dt.date]:
    last = ws.garmin_sync.last_activities_read
    return dt.date.fromisoformat(last) if last else None


def status_fields(ws: M.Workspace, today: dt.date, folder: Any, login_present: bool) -> Dict[str, Any]:
    """What ``GET /api/garmin/status`` adds for the start prompt (D-W269): the last read day, whether a read is due
    (a saved login, locked or not, and the last read before today or never), the day a read would start from, and the
    runs without full detail. No Garmin call."""
    last = ws.garmin_sync.last_activities_read
    lost = list_lost(ws, folder)
    start = next_from(_last_read(ws), today)
    return {"last_activities_read": last,
            "activities_read_due": bool(login_present and (not last or last < today.isoformat() or lost)),
            "activities_read_from": (_start_after_loss(start, today) if lost else start).isoformat(),
            "activities_without_detail": without_detail(folder, enabled_keys(ws.profile))}


# ============================================================================= one Garmin operation
class _Operation:
    """The lock of ``garmin_sync`` (one Garmin operation at a time) and the progress line, like every other one."""

    def __enter__(self):
        global _active
        if not GS._busy.acquire(blocking=False):
            raise GS.error("busy", GS.MSG_BUSY_OTHER)
        _active = True
        _cancel.clear()
        return self

    def __exit__(self, *exc):
        global _active
        _active = False
        _cancel.clear()
        GS._progress.clear()
        GS._progress["active"] = False
        GS._busy.release()
        return False


def _day(row: Dict[str, Any]) -> str:
    return (row.get("start_local") or "")[:10]


def _same(a: Dict[str, Any], b: Dict[str, Any]) -> bool:
    """Two index rows say the same thing about the activity (the detail state apart)."""
    return {k: v for k, v in a.items() if k != "detail"} == {k: v for k, v in b.items() if k != "detail"}


def _same_detail(a: Dict[str, Any], b: Dict[str, Any], sports: Sequence[str]) -> bool:
    """Only the name, or the type within one sport, changed on Garmin: the full activity kept here is still right."""
    def rest(row: Dict[str, Any]) -> Dict[str, Any]:
        return {k: v for k, v in row.items() if k not in ("name", "type")}
    return _same(rest(a), rest(b)) and sport_for_activity(a.get("type"), sports) == sport_for_activity(b.get("type"), sports)


def _rename(folder: Any, row: Dict[str, Any]) -> bool:
    """Give the kept full activity the name and type of its new row. False when its file can't be read."""
    try:
        rec = A.read_activity(folder, row["id"])
    except A.CacheError:
        rec = None
    if rec is None:
        return False
    rec["summary"] = {**(rec.get("summary") or {}), "activityName": row["name"], "typeKey": row["type"]}
    A.write_activity(folder, row["id"], rec)
    return True


# ============================================================================= the detail fetch (5 requests, more for a sport)
def _fetch(g: Any, raw: Dict[str, Any], fetched_at: str, sports: Sequence[str]) -> Tuple[Dict[str, Any], int]:
    """The five answers of one activity (garmin-format.md#activities), each followed by the pause, built into the cache
    record. The summary, laps and details must answer (any error raised); the weather and the HR zones are optional (an
    activity indoors has no weather): their failure leaves that part empty, except a 429 or a lost login, which stop the
    run.
    The parts the activity's sport adds (``SportModule.detail_calls``) are optional too. Answers the record and how many
    requests it took."""
    aid = int(raw["activityId"])
    key = sport_for_activity((raw.get("activityType") or {}).get("typeKey"), sports)
    made = 0

    def call(fn, *args, **kw):
        nonlocal made
        made += 1
        try:
            return fn(*args, **kw)
        finally:
            GS._pause()

    def optional(fn, *args):
        try:
            return call(fn, *args)
        except Exception as e:
            if GS._kind(e) in ("rate_limited", "login_required"):
                raise
            return None

    activity = call(g.get_activity, aid)
    laps = call(g.get_activity_laps, aid)
    details = call(g.get_activity_details, aid, maxchart=A.DETAILS_MAXCHART, maxpoly=A.DETAILS_MAXPOLY)
    weather = optional(g.get_activity_weather, aid)
    zones = optional(g.get_activity_hr_in_timezones, aid)
    more = {name: (optional(lambda i, m=method: getattr(g, m)(i), aid), keep)
            for name, method, keep in (get_sport(key).detail_calls() if key else ())}
    return A.build_activity(raw, activity, laps, details, weather, zones, fetched_at=fetched_at, more=more), made


def _stop_message(stopped: str, kept: int, why: Optional[str] = None) -> str:
    if stopped == "cancelled":
        reason = _m("activities.stop.cancelled", "Cancelled.")
    elif stopped == "rate_limited":
        reason = GS.MSG_RATE_LIMITED
    elif stopped == "login_required":
        reason = GS.MSG_LOGIN
    elif why:
        reason = _m("activities.stop.errors_why", "Garmin kept answering with errors: {why}.", why=why)
    else:
        reason = _m("activities.stop.errors", "Garmin kept answering with errors.")
    if not kept:
        return reason
    return _m("activities.stop.kept", "{reason} What was read ({count} activities) is kept.", reason=reason, count=kept)


# ============================================================================= read
def read(ws: M.Workspace, today: dt.date, now: dt.datetime, folder: Any, *, frm: Optional[dt.date] = None,
         to: Optional[dt.date] = None, details: str = "new", tokens: Any = None, check_writable: Any = None,
         save: Any = None) -> Dict[str, Any]:
    """Read the activities of a range into ``folder``'s cache. ``details``: ``new`` (the days from ``frm``, default
    ``next_from``, to ``to``, default today: every run needing it gets its full activity) or
    ``backfill`` (``frm`` required; every run of the range without detail, in one run). ``check_writable()`` raises when the
    workspace can't be written (lock 423, changed on disk 409) and runs before any Garmin call; ``save(label, build)``
    writes the workspace changes as one system change on the workspace as it is then.

    When the list of a former read is lost (``list_lost``), the range becomes at least the last ``FIRST_READ_DAYS`` days
    to today, whatever was asked, and the answer says so.

    Errors before anything was written: 422 (bad dates), 409 no athlete / busy / account mismatch, 423 locked login, 401
    no login, 429, 502 (also a list answer that is not a list: an empty list is a real answer, anything else is not). After the listing, a stop (Cancel, 429, lost login, errors in a row) is an answer, not an error:
    ``stopped`` says why and what was read is kept."""
    GS._need(tokens)
    end = to or today
    if end > today:
        raise bad_request(_m("activities.end_in_future", "The end date {end} is in the future.", end=str(end)), "to")
    if details == "backfill":
        if frm is None:
            raise bad_request(_m("activities.backfill_needs_start", "A backfill needs the day to start from."), "from")
        start = frm
    else:
        last = _last_read(ws)
        start = frm or next_from(last, end)
        if last is not None and start > last + dt.timedelta(days=1):
            # Fix pack 2 R6: a read that starts after the day following the last read day would skip days never read; the
            # range and the last read day would then cover them, and their sessions would show as missed
            raise bad_request(_m("activities.gap", "Read from {next} or earlier: the days after the last read "
                                 "({last}) haven't been read yet, so a read can't start on {start}.",
                                 next=str(last + dt.timedelta(days=1)), last=str(last), start=str(start)), "from")
    if start > end:
        raise bad_request(_m("activities.start_after_end", "The start date {start} is after the end date {end}.",
                             start=str(start), end=str(end)), "from")
    if check_writable is not None:
        check_writable()
    lost = list_lost(ws, folder)
    if lost:                                              # the new list must not look whole with the past left out
        start, end = _start_after_loss(start, today), today
    stamp = local_timestamp(now)
    sports = enabled_keys(ws.profile)
    backfill = details == "backfill"
    with _Operation():
        g = GS.client(tokens)
        GS.check_account(g, ws.garmin_sync.account, tokens.who)
        GS._say(_m("activities.step.listing", "Listing your activities…"))
        with GS._quiet():
            try:
                listed = g.get_activities_by_date(start.isoformat(), end.isoformat())
            except Exception as e:
                raise GS._garmin_error(e, _m("activities.doing.listing", "listing the activities")) from None
            finally:
                GS._pause()
        if not isinstance(listed, list):       # an empty list is an answer; anything else is not one: write nothing
            raise GS.error("error", _m("activities.not_a_list", "Garmin's list of activities was not a list, so it "
                                   "can't be trusted. Nothing was changed."))
        try:
            idx = A.read_index(folder)
        except A.CacheError:
            idx = None                                    # a damaged cache is disposable: read again
        idx = idx or A.new_index(stamp, start.isoformat(), end.isoformat())
        old = {r["id"]: r for r in idx["activities"]}

        # ---- 2. the index follows the list (Garmin is the truth inside the range)
        raws: Dict[int, Dict[str, Any]] = {}
        for r in listed:
            if isinstance(r, dict) and isinstance(r.get("activityId"), int) and not isinstance(r["activityId"], bool):
                raws.setdefault(r["activityId"], r)
        in_range = {i for i, r in old.items() if start.isoformat() <= _day(r) <= end.isoformat()}
        vanished = sorted(in_range - set(raws))
        rows: List[Dict[str, Any]] = []
        added = 0
        changed_rows: Dict[int, Dict[str, Any]] = {}
        stale: Set[int] = set()                          # those whose full activity kept here is no longer right
        need: List[Dict[str, Any]] = []                  # list rows whose full activity must be fetched
        for i, raw in raws.items():
            fresh = A.index_row(raw)
            prev = old.get(i)
            if prev is None:
                added += 1
            elif not _same(prev, fresh):
                changed_rows[i] = fresh
            state = prev.get("detail", "none") if prev is not None else "none"
            if state == "full" and not A.activity_path(folder, i).is_file():
                state = "none"                            # the file was forgotten or lost
            if i in changed_rows and not (_same_detail(prev, fresh, sports) and (state != "full" or _rename(folder, fresh))):
                if state == "full":
                    stale.add(i)
                state = "none"
            fresh["detail"] = state if accepted(fresh["type"], sports) else "none"
            rows.append(fresh)
            if accepted(fresh["type"], sports) and fresh["detail"] != "full":
                need.append(raw)
        runs_listed = sum(1 for r in rows if accepted(r["type"], sports))
        # Fix pack 2 R4: a vanished run stays in the index (and keeps its file) until the workspace change that clears
        # its links is saved (step 4): when that save fails (423, 409), the next read still finds it gone from Garmin
        idx = A.merge_rows(idx, rows, read_at=stamp)
        idx["range"] = _union(idx.get("range"), start, end)
        for r in rows:
            if r["id"] in changed_rows and r["detail"] != "full":     # its file, if any, shows the old numbers: delete it
                A.delete_activity(folder, r["id"])                     # (fetched again just below, whatever its day)
        A.write_index(folder, idx)
        by_id = {r["id"]: r for r in idx["activities"]}

        # ---- 3. the full activity of every run that needs it, oldest first
        failed_before = {i for i in raws if (old.get(i) or {}).get("detail") == "failed"}
        key = (lambda r: (r["activityId"] in failed_before, str(r.get("startTimeLocal")), r["activityId"])) if backfill \
            else (lambda r: (str(r.get("startTimeLocal")), r["activityId"]))
        need.sort(key=key)
        cutoff = (today - dt.timedelta(days=DETAIL_WINDOW_DAYS)).isoformat()      # D-W292
        in_window = [r for r in need if str(r.get("startTimeLocal"))[:10] >= cutoff]
        # a backfill: all that is left, paced as a read; a read: also what it just deleted
        batch = need if backfill else [r for r in need if r in in_window or r["activityId"] in stale]
        total = len(batch)
        fetched = 0
        failed: List[int] = []
        stopped: Optional[str] = None
        why: Optional[str] = None
        in_a_row = 0
        for raw in batch:
            if _cancel.is_set():
                stopped = "cancelled"
                break
            i = raw["activityId"]
            name = A.index_row(raw)["name"] or ""                # D-W294: never Garmin's place, on screen either
            GS._say(_m("activities.step.reading", "Reading activities: {what}",
                       what=f"{str(raw.get('startTimeLocal'))[:10]} {name}".rstrip()), fetched + len(failed), total)
            try:
                with GS._quiet():
                    rec, _requests = _fetch(g, raw, stamp, sports)
            except Exception as e:
                kind = GS._kind(e)
                if kind == "rate_limited":
                    stopped = "rate_limited"
                    break
                if kind == "login_required":
                    GS._clients.clear()
                    stopped = "login_required"
                    break
                failed.append(i)
                by_id[i]["detail"] = "failed"
                A.write_index(folder, idx)
                in_a_row += 1
                why = GS._short(e)
                if in_a_row >= MAX_FAILS_IN_A_ROW:
                    stopped = "error"
                    break
                continue
            in_a_row = 0
            A.write_activity(folder, i, rec)
            by_id[i]["detail"] = "full"
            A.write_index(folder, idx)
            fetched += 1
        GS._say(_m("activities.step.saving", "Saving…"), total, total)

        # ---- 4. the workspace: last read day, links to vanished activities, the headline of a changed one
        remaining_ids = [r["activityId"] for r in need if by_id[r["activityId"]]["detail"] != "full"]
        last_read = None
        if not backfill:
            incomplete = [raw for raw in in_window if by_id[raw["activityId"]]["detail"] != "full"]   # older runs wait for a backfill
            first_open = min((str(r.get("startTimeLocal"))[:10] for r in incomplete), default=None)
            through = end if first_open is None else dt.date.fromisoformat(first_open) - dt.timedelta(days=1)
            old_last = ws.garmin_sync.last_activities_read
            touches = not old_last or start <= dt.date.fromisoformat(old_last) + dt.timedelta(days=1)   # R6: no gap
            if touches and through >= start and (not old_last or through.isoformat() > old_last):
                last_read = through.isoformat()
        gone = set(vanished)

        outcome = {"unlinked": 0, "headlines": 0, "linked": 0}
        account = getattr(g, "display_name", None)            # D-W293: the first read records it when no push has
        index_rows = list(idx["activities"])

        def build(ws_now: M.Workspace) -> List[Any]:
            outcome.update(unlinked=0, headlines=0, linked=0)
            return _patches(ws_now, gone, changed_rows, last_read, outcome, account, rows=index_rows, today=today,
                            linked_at=stamp)
        if save is not None and build(ws):                    # B3: the auto links ride in the same system change
            save("Read Garmin activities", build)             # raises (423, 409): the vanished rows stay for next time
        if vanished:                                          # R4: saved, so the vanished runs leave the cache now
            idx = A.merge_rows(idx, [], remove_ids=vanished)
            A.write_index(folder, idx)
            for i in vanished:
                A.delete_activity(folder, i)
        out: Dict[str, Any] = {
            "from": start.isoformat(), "to": end.isoformat(), "mode": details, "read_at": stamp,
            "listed": len(raws), "runs": runs_listed, "others": len(raws) - runs_listed,
            "added": added, "updated": len(changed_rows), "removed": len(vanished), "unlinked": outcome["unlinked"],
            "linked": outcome["linked"],
            "detail_fetched": fetched, "detail_failed": len(failed),
            "remaining": len(remaining_ids), "without_detail": 0, "stopped": stopped, "message": None,
            "last_activities_read": last_read or ws.garmin_sync.last_activities_read, "list_lost": lost}
        if stopped:
            out["message"] = _stop_message(stopped, fetched, why)
            out.update(messages.payload(out["message"]))      # QoL-17: code + params beside the message
    out["without_detail"] = without_detail(folder, enabled_keys(ws.profile))
    return out


def _union(rng: Any, start: dt.date, end: dt.date) -> Dict[str, Optional[str]]:
    """The index's ``range`` (the days read: a session in it with no run is missed) joined with ``start``..``end``. Fix pack
    2 R6: two ranges that don't touch are never joined (the days between were never read): the one that ends later is
    kept (the recent days, where "missed" matters)."""
    rng = rng if isinstance(rng, dict) else {}
    if rng.get("from") and rng.get("to"):
        old_lo, old_hi = dt.date.fromisoformat(rng["from"]), dt.date.fromisoformat(rng["to"])
        if start > old_hi + dt.timedelta(days=1) or end < old_lo - dt.timedelta(days=1):
            if end > old_hi:
                return {"from": start.isoformat(), "to": end.isoformat()}
            return {"from": rng["from"], "to": rng["to"]}
    lo = min([d for d in (rng.get("from"), start.isoformat()) if d])
    hi = max([d for d in (rng.get("to"), end.isoformat()) if d])
    return {"from": lo, "to": hi}


def _patches(ws: M.Workspace, gone: Set[int], changed: Dict[int, Dict[str, Any]], last_read: Optional[str],
             counts: Optional[Dict[str, int]] = None, account: Optional[str] = None,
             rows: Optional[List[Dict[str, Any]]] = None, today: Optional[dt.date] = None,
             linked_at: Optional[str] = None) -> List[Any]:
    """Patches against ``ws`` (the workspace as it is when they are saved): the link of every session to a vanished
    activity is cleared, the headline of a linked, changed activity is refreshed (the link itself never moves,
    planned-vs-done.md#matching), the auto links of ``alex.matching`` are added (B3: ``rows`` = the index rows, matched
    against the calendar as it is after the clearing; only ``actual`` is written, also on a frozen session),
    ``garmin_sync.last_activities_read`` is set and vanished ids leave ``activities_unlinked``."""
    import copy
    from alex.store import Patch
    afters: Dict[str, M.CalendarEntry] = {}
    for e in ws.calendar:
        a = e.actual
        if a is None or not a.activity_id:
            continue
        if a.activity_id in gone:
            after = copy.deepcopy(e)
            after.actual = None
            if counts is not None:
                counts["unlinked"] += 1
        elif a.activity_id in changed:
            fresh = MA.headline(changed[a.activity_id], e.sport)
            if all(getattr(a, k) == v for k, v in fresh.items()):
                continue
            after = copy.deepcopy(e)
            for k, v in fresh.items():
                setattr(after.actual, k, v)
            if counts is not None:
                counts["headlines"] += 1
        else:
            continue
        afters[e.id] = after
    if rows is not None and today is not None:
        view = [afters.get(e.id, e) for e in ws.calendar]
        unlinked = set(ws.garmin_sync.activities_unlinked or []) - gone
        by_id = {r["id"]: r for r in rows}
        for ln in MA.match(view, [r for r in rows if r["id"] not in gone], today=today, unlinked=unlinked,
                           sports=enabled_keys(ws.profile), estimate=planned_done.estimates(ws)):
            after = afters.get(ln.entry_id) or copy.deepcopy(next(e for e in ws.calendar if e.id == ln.entry_id))
            after.actual = MA.actual_for(ln, by_id[ln.activity_id], linked_at or "", after.sport)
            afters[ln.entry_id] = after
            if counts is not None:
                counts["linked"] = counts.get("linked", 0) + 1
    out: List[Any] = [Patch(("calendar", e.id), None, M.to_dict(afters[e.id])) for e in ws.calendar if e.id in afters]
    gs = copy.deepcopy(ws.garmin_sync)
    touched = False
    if last_read and last_read != gs.last_activities_read:
        gs.last_activities_read = last_read
        touched = True
    if account and not gs.account:                       # as a push does (garmin_sync._link_patches, D-W248)
        gs.account = account
        touched = True
    if gs.activities_unlinked and gone & set(gs.activities_unlinked):
        left = [i for i in gs.activities_unlinked if i not in gone]
        gs.activities_unlinked = left or None
        touched = True
    if touched:
        out.append(Patch(("garmin_sync",), None, M.to_dict(gs)))
    return out


# =========================================================================== one activity's detail (garmin-format.md)
def fetch_one(ws: M.Workspace, now: dt.datetime, folder: Any, activity_id: int, *, tokens: Any = None) -> Dict[str, Any]:
    """``POST /api/activities/{id}/fetch``: the full activity of one cached run (five requests,
    garmin-format.md#activities), through the same plumbing as a read (login, lock, progress, ``_pause``, errors,
    account guard). Writes the cache only (the file and the index row's ``detail``), never the workspace. 404 an
    activity not in the index; 422 one no sport accepts (summary only, Q6); 409 busy / no athlete / account mismatch;
    423 locked; 401, 429, 502 as a read. A failure leaves the cache as it was."""
    from alex.ops import not_found
    GS._need(tokens)
    try:
        idx = A.read_index(folder)
    except A.CacheError:
        idx = None
    row = next((r for r in (idx or {}).get("activities", []) if r.get("id") == activity_id), None)
    if row is None:
        raise not_found("activity", str(activity_id))
    if not accepted(row.get("type"), enabled_keys(ws.profile)):
        raise bad_request(_m("activities.not_a_run", "activity {id} is not a run: only its summary is kept",
                             id=str(activity_id)), "id")
    raw: Dict[str, Any] = {"activityId": activity_id, "activityName": row.get("name"), "startTimeLocal": row.get("start_local"),
                           "distance": row.get("distance_m"), "duration": row.get("duration_s"),
                           "movingDuration": row.get("moving_s"), "averageHR": row.get("avg_hr"), "maxHR": row.get("max_hr"),
                           "elevationGain": row.get("elev_gain_m"), "activityType": {"typeKey": row.get("type")}}
    if row.get("workout_id"):
        raw["workoutId"] = row["workout_id"]
    with _Operation():
        g = GS.client(tokens)
        GS.check_account(g, ws.garmin_sync.account, tokens.who)
        GS._say(_m("activities.step.reading_one", "Reading activity: {what}",
                   what=f"{(row.get('start_local') or '')[:10]} {row.get('name') or ''}".rstrip()), 0, 1)
        try:
            with GS._quiet():
                rec, requests = _fetch(g, raw, local_timestamp(now), enabled_keys(ws.profile))
        except Exception as e:
            raise GS._garmin_error(e, _m("activities.doing.reading", "reading the activity")) from None
        A.write_activity(folder, activity_id, rec)
        try:
            idx = A.read_index(folder) or idx
        except A.CacheError:
            pass
        for r in idx["activities"]:
            if r.get("id") == activity_id:
                r["detail"] = "full"
        A.write_index(folder, idx)
    _count_cache.clear()
    return {"id": activity_id, "detail": "full", "fetched_at": rec.get("fetched_at"), "requests": requests,
            "samples": len((rec.get("series") or {}).get("t") or []),
            "without_detail": without_detail(folder, enabled_keys(ws.profile))}


# ============================================================================= Forget activity details
def forget_details(folder: Any) -> Dict[str, Any]:
    """Settings, *Forget activity details* (per athlete): delete ``garmin-cache/activities/`` (the full activities). The
    index and its summary rows, the links and the headline fields stay; every row says ``detail: "none"`` again, so a read
    or a backfill fetches them anew. Takes the Garmin lock (409 while a read runs). Returns the files and bytes deleted."""
    if not GS._busy.acquire(blocking=False):
        raise GS.error("busy", GS.MSG_BUSY)
    try:
        directory = A.cache_dir(folder) / A.ACTIVITY_DIR
        files = size = 0
        if directory.is_dir():
            for p in directory.iterdir():
                if p.is_file():
                    files += p.name.endswith(".json.gz")
                    try:
                        size += p.stat().st_size
                    except OSError:
                        pass
            try:
                shutil.rmtree(directory)
            except OSError as e:
                raise bad_request(_m("activities.forget_failed", "The activity details couldn't be deleted ({why}).",
                                     why=str(e)), status=500) from None
        try:
            idx = A.read_index(folder)
        except A.CacheError:
            idx = None
        if idx is not None and any(r.get("detail") != "none" for r in idx["activities"]):
            for r in idx["activities"]:
                r["detail"] = "none"
            A.write_index(folder, idx)
        _count_cache.clear()
        return {"deleted": files, "bytes": size}
    finally:
        GS._busy.release()
