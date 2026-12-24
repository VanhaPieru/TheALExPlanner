"""Claude pushes the plan to Garmin (docs/architecture.md#push, D-W380…D-W388): the jobs behind ``/api/ai-push*``.

The push is the app's own (``garmin_sync.dry_run`` then ``execute``): the app decides what is created, updated,
scheduled, taken off and deleted, by the same rules and settings as the Sync screen's button. The AI chooses nothing but
an earlier end date. This module holds what is particular to an AI's push:

- **The limits**: today to today + ``MAX_DAYS - 1`` days; only a check the AI asked for, for ``TTL_S`` seconds; never
  a plan's first push; refused while a run was moved or removed on Garmin since the last push.
- **The job**: a check or a push runs in its own thread and the request waits at most ``WAIT_S`` for it, since AI apps
  often stop a tool after 60 s. It goes on whatever happens to the caller; ``GET /api/ai-push`` tells its state.
- **The answers** (D-W388): the plan's names and dates, never Garmin ids, the account, file names or Garmin's own error
  texts (fixed texts instead).

Memory only, per open athlete (``AppState`` clears it at a switch).
"""
from __future__ import annotations

import datetime as dt
import logging
import threading
import time
from typing import Any, Callable, Dict, List, Optional

from alex import garmin_sync as GS
from alex.ops import OpsError, issue

MAX_DAYS = 28                   # D-W383: today to today + 27 days, the Sync screen's usual range
TTL_S = 10 * 60                 # D-W386: a check of the AI's can be run for this long
WAIT_S = 45.0                   # D-W387: how long a request waits for its job
COUNTS = ("create", "update", "unchanged", "schedule", "unschedule", "already_right", "delete", "kept", "link")
DONE = ("created", "updated", "scheduled", "unscheduled", "deleted")

WHY = {
    "locked": "the Garmin login is locked with a password: the user unlocks it in the app (Sync), then ask again",
    "login_required": "the app has no working Garmin login: the user logs in again in the app (Sync), then ask again",
    "rate_limited": "Garmin is refusing requests for now (too many): wait at least 15 minutes before trying again",
    "busy": "another Garmin operation is running in the app: wait for it to finish, then ask again",
    "account_mismatch": "the Garmin login is not the account this plan was sent to: the user checks it in the app (Sync)",
    "no_athlete": "Garmin is off: no athlete is open in the app",
    "stale": "the plan, the date or the Garmin settings changed since this preview, or it was already used: call "
             "preview_push again and show the user the new list. Nothing was sent",
    "backup_failed": "the automatic backup of the Garmin account failed, so nothing was changed on Garmin",
}
WHY_ERROR = "Garmin answered with an error: try again later, or the user pushes from the Sync screen in the app"
OFF = ("pushing is off for Claude: the user can turn on 'Claude can push to Garmin' in the app (Settings, AI access); until "
       "then the user pushes from the Sync screen")
FIRST = "this plan was never pushed to Garmin: the first push is the user's, from the Sync screen in the app"
MOVED = ("{n} run(s) were moved or removed on Garmin since the last push, and this push would undo that: the user settles it in "
         "the app first (Sync, Changes on Garmin)")


def refuse(status: int, message: str, why: str) -> OpsError:
    return OpsError(status, message, [issue("error", "request", None, None, message)], {"ai_push": why})


def safe(e: BaseException) -> OpsError:
    """An error the AI may read: Garmin's by a fixed text (the original can hold an account name or an address with an
    id); the app's own (the lock, a session that can't be built) as it is; a bug says nothing of itself."""
    if isinstance(e, OpsError):
        kind = (e.detail or {}).get("garmin")
        if kind is None:
            return e
        msg = WHY.get(kind, WHY_ERROR)
        return OpsError(e.status, msg, [issue("error", "request", None, None, msg)], {"garmin": kind})
    if hasattr(e, "status") and hasattr(e, "message"):              # a StoreError: the lock, changed on disk, a switch
        return OpsError(e.status, str(e.message), [], getattr(e, "detail", None) or {})
    logging.getLogger("alex").error("Claude's push job failed", exc_info=e)
    return OpsError(500, "the app hit an unexpected error: the user looks at the Sync screen", [], {"ai_push": "error"})


class Job:
    def __init__(self, kind: str):
        self.kind = kind                                            # preview | push
        self.ended = threading.Event()
        self.result: Optional[Dict[str, Any]] = None
        self.error: Optional[OpsError] = None

    def public(self) -> Dict[str, Any]:
        """``GET /api/ai-push``: never an error status, the AI asks how it went."""
        if not self.ended.is_set():
            p = GS.progress()
            return {"job": self.kind, "state": "running", "step": p.get("done"), "steps": p.get("total")}
        if self.error is not None:
            return {"job": self.kind, "state": "failed", "why": self.error.message}
        return {"job": self.kind, "state": "done", **(self.result or {})}


class AiPush:
    """The one job of the open athlete, the check that may be run, and the last push (for the app's message)."""

    def __init__(self) -> None:
        self._mutex = threading.Lock()
        self.job: Optional[Job] = None
        self._check: Optional[Dict[str, Any]] = None                # {id, at (monotonic), can_push}
        self.last: Optional[Dict[str, Any]] = None                  # {id, at, added, removed, stopped}

    def clear(self) -> None:
        with self._mutex:
            self.job = self._check = self.last = None

    def run(self, kind: str, fn: Callable[[], Dict[str, Any]], wait: Optional[float] = None) -> Dict[str, Any]:
        """Start ``fn`` as the job and wait for it: its answer, its error, or ``{"state": "running"}``."""
        with self._mutex:
            if self.job is not None and not self.job.ended.is_set():
                raise refuse(409, f"a {self.job.kind} of yours is still running in the app: call get_push_status",
                             "running")
            job = self.job = Job(kind)

        def work() -> None:
            try:
                job.result = fn()
            except BaseException as e:                              # whatever it is, the job ends and says so
                job.error = safe(e)
            finally:
                job.ended.set()
        threading.Thread(target=work, name=f"alex-ai-{kind}", daemon=True).start()
        if job.ended.wait(WAIT_S if wait is None else wait) and job.error is not None:
            raise job.error
        return job.public()

    def remember_check(self, push_id: str, can_push: bool) -> None:
        with self._mutex:
            self._check = {"id": push_id, "at": time.monotonic(), "can_push": can_push}

    def take_check(self, push_id: str) -> None:
        """Refuse a check that isn't the AI's own latest one, is too old, or could not be pushed."""
        with self._mutex:
            c = self._check
            if c is None or c["id"] != push_id or time.monotonic() - c["at"] > TTL_S:
                raise refuse(409, "this push_id is unknown, too old or was replaced: call preview_push again and show the user "
                                  "the new list", "stale")
            if not c["can_push"]:
                raise refuse(409, "this preview can't be pushed (it says why)", "blocked")


def end_date(today: dt.date, to: Optional[dt.date]) -> dt.date:
    last = today + dt.timedelta(days=MAX_DAYS - 1)
    if to is None:
        return last
    if not today <= to <= last:
        raise refuse(422, f"'to' must be from {today} to {last}: you can push at most {MAX_DAYS} days ahead", "range")
    return to


SHARED = ("Another athlete on this PC uses this Garmin account too; the workouts their plan is linked to are left alone. Tell the "
          "user, and ask them to check the deletions before you push.")
SHARED_UNKNOWN = ("Another athlete on this PC uses this Garmin account too, and the app can't tell their workouts from this plan's: "
                  "a push may change or delete them. Tell the user, and ask them to check every change before you push.")


def preview_answer(r: Dict[str, Any]) -> Dict[str, Any]:
    """What the AI shows the user, from a dry run's answer. Every row that changes something is in it, deletes included; a
    ``left_out`` row (a session the push can't send, never counted as a change) also says why (``message``, ``code``)."""
    counts = r["counts"]
    blocked = None
    if r["account_mismatch"]:
        blocked = WHY["account_mismatch"]
    elif counts.get("garmin_changed"):
        blocked = MOVED.format(n=counts["garmin_changed"])
    out = {"push_id": r["dry_run_id"], "from": r["from"], "to": r["to"], "can_push": blocked is None and not r["nothing_to_do"],
           "nothing_to_do": r["nothing_to_do"], "counts": {k: counts[k] for k in COUNTS if k in counts},
           "backup_first": r["backup_first"],
           "changes": [{k: row[k] for k in ("op", "name", "date", "reason")
                        + (("message", "code") if row["op"] == "left_out" else ()) if row.get(k)}
                       for row in r["rows"] if row["op"] != "keep"]}
    if r.get("shared_with"):                                # without their names: the AI is told of one athlete only
        out["warning"] = SHARED if all(o["known"] for o in r["shared_with"]) else SHARED_UNKNOWN
    if blocked:
        out["why"] = blocked
    return out


def push_answer(res: Dict[str, Any], pending: int) -> Dict[str, Any]:
    failed: List[str] = []
    notes: List[str] = []                                           # the app's own words, none of Garmin's
    for e in res["errors"]:
        if getattr(e, "code", None) in ("garmin_sync.kept_old", "garmin_sync.backup.partial"):
            notes.append(str(e))
            continue
        what = (getattr(e, "params", None) or {}).get("what")       # "upload ALEX · …", without Garmin's words
        failed.append(str(what) if what else "a step of the push")
    out = {"done": {k: res["done"].get(k, 0) for k in DONE}, "failed": failed,
           "complete": not failed and res["stopped"] is None, "backup_taken": bool(res.get("backup_file")),
           "not_on_garmin_yet": pending}
    if notes:
        out["notes"] = notes
    if res["stopped"]:
        out["stopped"], out["why"] = res["stopped"], WHY.get(res["stopped"], WHY_ERROR)
    return out
