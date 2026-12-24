"""Garmin account tools: backup (WP19a), bulk delete and restore (WP19b) of the whole workout library, ALEX or not.

Needs only the Garmin tokens, not the workspace or a workbook (docs/garmin-and-google.md#garmin-account-tools, D-W224).

    python -m alex.garmin_tools backup [--ids 1,2,3] [--out DIR] [--start YYYY-MM-DD] [--end YYYY-MM-DD] [--prefix "ALEX · "]
    python -m alex.garmin_tools list FILE
    python -m alex.garmin_tools delete --ids 1,2,3 [--include-managed 4]            preview only
    python -m alex.garmin_tools delete --ids 1,2,3 --execute [--confirm "DELETE 12"]
    python -m alex.garmin_tools restore FILE --ids 1,2 [--reschedule future|all|none]  preview only
    python -m alex.garmin_tools restore FILE --ids 1,2 --execute

Every Garmin command takes ``--athlete NAME|ID`` (QoL-23, D-W245; default: the athlete the app opens): the Garmin login **and** the default backup folder come from that one athlete, and the first line printed says
whose they are. ``--tokenstore DIR`` (a plain development token folder) is refused with ``--athlete``, and without
``--out`` for a command that writes a backup (exit 2). The old home token folder is never used.
Backups go to ``--out``, else ``garmin-backups/`` in the athlete's data folder (D-W184), else the command stops.
A delete always backs up exactly the workouts it deletes first; a failed backup deletes nothing. More than 10 deletes
need ``--confirm "DELETE <n>"`` (exit 2 prints the phrase). The CLI never writes a workspace: the app's links to deleted
workouts clear at its next push.

The functions take a python-garminconnect ``Garmin`` object (or the fake in tests/fakes.py): ``backup`` only ever
calls read methods and writes one JSON file atomically (temp file, then rename); ``delete_preview`` /
``restore_preview`` only read; ``delete_run`` / ``restore_run`` change Garmin, one call at a time, throttled, and stop
at the first error (an HTTP 429 included), reporting what was done and what was not.
"""
from __future__ import annotations

import argparse
import copy
import datetime as dt
import json
import os
import re
import sys
import time
from collections import Counter, defaultdict
from pathlib import Path

from alex.garmin import error_kind

SCHEMA = 2                      # 1 = plan.py garmin-backup (field "source"); 2 adds "tag" and "meta"
KIND = "garmin-workout-backup"
DEFAULT_PREFIX = "ALEX · "
PAGE = 100
PAUSE = 0.5
TAGS = ("alex", "other", "garmin_managed")
TOKENSTORE_ENV = "ALEX_GARMIN_TOKENSTORE"   # a plain development token folder (alex.garmin_login, architecture.md)
APP_FOLDER = Path(__file__).resolve().parent.parent
DEFAULT_OUT = APP_FOLDER / "garmin-backups"          # WP19a's old default; backups no longer go there (D-W184)
BACKUP_DIR = "garmin-backups"
CONFIRM_OVER = 10               # D-W220: more deletes than this need the typed phrase "DELETE <n>"
REASONS = ("first", "daily", "before delete", "manual")
RESCHEDULE = ("future", "all", "none")

# Fields that mark a workout as created/owned by Garmin itself (Garmin Coach, adaptive plans).
_MANAGED_KEYS = ("trainingPlanId", "atpPlanId", "adaptiveCoachingPlanId", "coachPlanId")

#: sync.md#account-backup-delete-and-restore: removed at every level of a backed-up workout before it is uploaded again
#: (plus any key starting with "consumer"). Confirmed on the real account (sync.md#account-backup-delete-and-restore,
#: Nov 20, 2026); the restore reports any field Garmin refuses.
STRIP_KEYS = frozenset({"workoutId", "ownerId", "author", "createdDate", "updatedDate", "uploadTimestamp", "shared",
                        "sharedWithUsers", "workoutProvider", "workoutSourceId", "stepId", *_MANAGED_KEYS})


MAX_IDS = 2000                  # ids in one delete / backup / restore request
MAX_RANGE_DAYS = 3 * 365 + 1    # a refresh / backup calendar range of at most 3 years

#: Backup file names (D-W226): ``garmin-backup-YYYYMMDD-HHMMSS[-N][-kind].json``; ``-N`` = the N-th file of the same
#: second; no kind = a full backup (scope all), else ``-delete`` (taken before a delete), ``-selected`` (chosen ids),
#: ``-alex`` (the ALEX workouts). Only full backups count as the day's backup (D-W148).
BACKUP_NAME = re.compile(r"^garmin-backup-(\d{8})-(\d{6})(?:-(\d+))?(?:-(delete|selected|alex))?\.json$")
BACKUP_KINDS = ("full", "delete", "selected", "alex")


class BackupError(Exception):
    pass


class GoneError(BackupError):
    """A workout of a delete preview is not on Garmin any more: nothing was backed up or deleted; look again."""

    def __init__(self, ids):
        self.ids = list(ids)
        super().__init__(
            ("Workout " if len(self.ids) == 1 else "Workouts ") + ", ".join(f"#{i}" for i in self.ids[:10])
            + (" is" if len(self.ids) == 1 else " are") + " not on Garmin any more (deleted since the preview): look "
            "at what will change again. Nothing was backed up or deleted.")


class ToolError(Exception):
    """A refused delete / restore (bad file, nothing to do); the CLI prints it, the app answers 422."""


def backup_name_info(name):
    """(sort key, kind) of a backup file name, or None for a name outside the pattern. The sort key orders files by
    the time in their name, the same-second number compared as a number (``-2`` before ``-10``)."""
    m = BACKUP_NAME.match(str(name))
    if not m:
        return None
    return (m[1] + m[2], int(m[3] or 0)), (m[4] or "full")


def backup_suffix(ids=None, tag=None, reason=None):
    """The kind part of a new backup's name: ``-delete``, ``-selected``, ``-alex`` or "" (full)."""
    if reason == "before delete":
        return "-delete"
    if ids is not None:
        return "-selected"
    if tag:
        return f"-{tag}"
    return ""


def _gentle(seconds=PAUSE):
    time.sleep(seconds)


def _short(e: BaseException) -> str:
    text = str(e).strip().splitlines()[0] if str(e).strip() else type(e).__name__
    return text[:300]


def _is_managed(*dicts):
    for d in dicts:
        if not isinstance(d, dict):
            continue
        if any(d.get(k) for k in _MANAGED_KEYS):
            return True
        if str(d.get("workoutSourceId") or d.get("workoutProvider") or "").upper() in ("GARMIN_COACH", "GARMIN_COACH_PLAN"):
            return True
    return False


def tag_for(name, prefix, *dicts):
    """'garmin_managed' beats 'alex' beats 'other'."""
    if _is_managed(*dicts):
        return "garmin_managed"
    if prefix and str(name or "").startswith(prefix):
        return "alex"
    return "other"


def managed_by_calendar(items):
    """The workout ids that a calendar item marks Garmin-managed (its own marker, or a backup's ``tag``)."""
    return {it.get("workoutId") for it in items or []
            if isinstance(it, dict) and (_is_managed(it) or it.get("tag") == "garmin_managed")}


def calendar_managed(data):
    """The workout ids a backup file's calendar marks Garmin-managed (old backups too, D-W226)."""
    return managed_by_calendar((data or {}).get("calendar"))


def backup_tag(w, prefix=DEFAULT_PREFIX, managed_ids=()):
    """The tag of a workout in a backup file: schema 2 has it; schema 1 (plan.py) had ``source`` + a managed hint.
    ``managed_ids``: the ids the file's calendar marks Garmin-managed (``calendar_managed``), which wins (D-W226)."""
    if w.get("id") in managed_ids:
        return "garmin_managed"
    if w.get("tag") in TAGS:
        return w["tag"]
    if w.get("possibly_garmin_managed") or _is_managed(w.get("listing"), w.get("detail")):
        return "garmin_managed"
    if str(w.get("source", "")).startswith("plan"):
        return "alex"
    return tag_for(w.get("name"), prefix)


def stamp(value):
    """A Garmin date-time ("2026-10-01T08:00:00.0", "2026-10-01 08:00:00") as YYYY-MM-DDTHH:MM:SS, else None."""
    if not value:
        return None
    s = str(value)[:19].replace(" ", "T")
    try:
        dt.datetime.strptime(s, "%Y-%m-%dT%H:%M:%S")
    except ValueError:
        try:
            return dt.date.fromisoformat(s[:10]).isoformat() + "T00:00:00"
        except ValueError:
            return None
    return s


def _month_span(start, end):
    y, m = start.year, start.month
    while (y, m) <= (end.year, end.month):
        yield y, m
        y, m = (y + 1, 1) if m == 12 else (y, m + 1)


def list_workouts(client, sleep=_gentle):
    """Every workout's listing (paged ``get_workouts``)."""
    listing, pos = [], 0
    while True:
        batch = client.get_workouts(pos, PAGE) or []
        listing += batch
        if len(batch) < PAGE:
            return listing
        pos += PAGE
        sleep()


_list_workouts = list_workouts


def read_calendar(client, start, end, sleep=_gentle, say=None, ids=None, months=None):
    """The workout calendar items from ``start`` to ``end`` (dates), month by month (or only ``months``: (y, m) pairs),
    each item once: Garmin's month view returns whole weeks, so the days around a month boundary come back twice with
    the same id. ``ids``: only the items of these workouts."""
    items, seen = [], set()
    lo, hi = start.isoformat(), end.isoformat()
    for y, m in (months if months is not None else _month_span(start, end)):
        if say:
            say(f"  calendar {y}-{m:02d}")
        data = client.get_scheduled_workouts(y, m) or {}
        for it in data.get("calendarItems") or []:
            if it.get("itemType", "workout") != "workout" or it.get("id") in seen:
                continue
            d = str(it.get("date", ""))[:10]
            if not (lo <= d <= hi):
                continue
            if ids is not None and it.get("workoutId") not in ids:
                continue
            seen.add(it.get("id"))
            items.append(it)
        sleep()
    return items


# ============================================================================= backup (WP19a; ids, reason: WP19b)
def backup(client, out_dir, *, prefix=DEFAULT_PREFIX, start=None, end=None, sleep=_gentle, progress=None,
           ids=None, tag=None, reason=None, require_all=False):
    """Read everything into one JSON file in `out_dir`; return its path. Raises BackupError on failure (no partial file).

    ``ids``: only those workouts (listing + detail) and their calendar items; ``tag`` ("alex"): only the workouts
    whose listing has that tag. ``reason`` ("before delete", "manual", ...) is kept in ``meta``. A workout Garmin can't
    give is listed in ``unreadable``; a 429 or a lost login stops the backup and fails it. ``require_all``: a
    workout that can't be read in full fails the backup (a delete must be restorable); one that is neither listed nor
    readable any more raises ``GoneError``. A workout is Garmin-managed when its listing, its detail or any of its
    calendar items carries a marker (D-W151, D-W226). The file is named by its kind (``backup_suffix``, D-W226)."""
    today = dt.date.today()
    start = start or today - dt.timedelta(days=365)
    end = end or today + dt.timedelta(days=365)
    if start > end:
        raise BackupError(f"The start date {start} is after the end date {end}.")
    say = progress or (lambda msg: None)
    out_dir = Path(out_dir)
    tmp = None
    try:
        listing = list_workouts(client, sleep)
        wanted, have = None, set()
        if ids is not None:
            wanted = list(dict.fromkeys(int(i) for i in ids))
            have = {w.get("workoutId") for w in listing}
            listing = [w for w in listing if w.get("workoutId") in set(wanted)]
            listing += [{"workoutId": i} for i in wanted if i not in have]   # not listed: the detail call decides
        if tag is not None:
            listing = [w for w in listing if tag_for(w.get("workoutName"), prefix, w) == tag]
        say(f"Found {len(listing)} workouts; reading each one in full.")
        workouts, unreadable = [], []
        for k, w in enumerate(listing, 1):
            wid, name = w.get("workoutId"), w.get("workoutName")
            detail = None
            try:
                detail = client.get_workout_by_id(wid)
            except Exception as e:  # list it, don't abort; a 429 or a lost login would fail every read after it
                if error_kind(e) != "error":
                    raise
                unreadable.append({"id": wid, "name": name, "error": str(e) or type(e).__name__})
            if name is None and isinstance(detail, dict):
                name = detail.get("workoutName")
                w = {"workoutId": wid, "workoutName": name}
            workouts.append({"id": wid, "name": name, "tag": tag_for(name, prefix, w, detail),
                             "listing": w, "detail": detail})
            if k % 5 == 0 or k == len(listing):
                say(f"  workout {k}/{len(listing)}")
            sleep()
        if require_all and (unreadable or any(not isinstance(w["detail"], dict) for w in workouts)):
            gone = [w["id"] for w in workouts if w["id"] not in have and not w["detail"]]   # not listed, no detail
            if wanted is not None and gone:
                raise GoneError(gone)
            bad = unreadable or [{"id": w["id"], "name": w["name"], "error": "empty answer"}
                                 for w in workouts if not isinstance(w["detail"], dict)]
            raise BackupError(f"{len(bad)} workouts couldn't be read in full (" + ", ".join(
                f"{b.get('name') or '?'} #{b.get('id')}: {b.get('error')}" for b in bad[:5]) + ")")
        by_id = {w["id"]: w for w in workouts}
        only = set(by_id) if (wanted is not None or tag is not None) else None
        items = read_calendar(client, start, end, sleep, say, ids=only)
        for wid in managed_by_calendar(items):        # a Garmin Coach calendar item marks its workout (D-W226)
            if wid in by_id:
                by_id[wid]["tag"] = "garmin_managed"
        managed_ids = {w["id"] for w in workouts if w["tag"] == "garmin_managed"}
        calendar = []
        for it in items:
            wid = it.get("workoutId")
            if wid in managed_ids or _is_managed(it):
                t = "garmin_managed"
            elif wid in by_id:
                t = by_id[wid]["tag"]
            else:
                t = tag_for(it.get("title"), prefix, it)
            calendar.append({**it, "tag": t})
        created = dt.datetime.now()
        meta = {"prefix": prefix, "tags": list(TAGS), "read_only": True,
                "scope": "ids" if wanted is not None else (tag or "all")}
        if reason:
            meta["reason"] = reason
        if wanted is not None:
            meta["ids"] = wanted
        data = {
            "schema": SCHEMA, "kind": KIND, "created": created.isoformat(timespec="seconds"),
            "meta": meta,
            "calendar_range": {"from": start.isoformat(), "to": end.isoformat()},
            "counts": {"workouts": len(workouts), "calendar_entries": len(calendar), "unreadable": len(unreadable),
                       "by_tag": {t: sum(1 for w in workouts if w["tag"] == t) for t in TAGS},
                       "calendar_by_tag": {t: sum(1 for c in calendar if c["tag"] == t) for t in TAGS}},
            "workouts": workouts, "calendar": calendar, "unreadable": unreadable,
        }
        return _write_backup(out_dir, data, created, backup_suffix(wanted, tag, reason))
    except BackupError as e:
        if isinstance(e, GoneError) or "nothing was saved" in str(e):
            raise
        raise BackupError(f"Garmin backup failed, nothing was saved: {e}") from e
    except Exception as e:
        raise BackupError(f"Garmin backup failed, nothing was saved: {e}") from e
    finally:
        if tmp is not None and Path(tmp).exists():
            try:
                Path(tmp).unlink()
            except OSError:
                pass


def _write_backup(out_dir, data, created, kind):
    """Write ``data`` as ``garmin-backup-YYYYMMDD-HHMMSS[-N]<kind>.json`` (atomically: a .tmp then a rename)."""
    out_dir = Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    path = out_dir / f"garmin-backup-{created:%Y%m%d-%H%M%S}{kind}.json"
    n = 1
    while path.exists():                          # two backups in the same second
        path = out_dir / f"garmin-backup-{created:%Y%m%d-%H%M%S}-{n}{kind}.json"
        n += 1
    tmp = path.with_name(path.name + ".tmp")
    try:
        with open(tmp, "w", encoding="utf-8", newline="\n") as f:
            json.dump(data, f, ensure_ascii=False, indent=1)
        os.replace(tmp, path)
    finally:
        if tmp.exists():
            try:
                tmp.unlink()
            except OSError:
                pass
    return path


def unread(data):
    """The workouts a backup (``load()``'s answer) holds without their content (Garmin couldn't give it): {id: name}."""
    return {w.get("id"): str(w.get("name") or "") for w in data.get("workouts") or []
            if isinstance(w, dict) and not isinstance(w.get("detail"), dict)}


def is_good(data):
    """Can this backup count as the first or the day's one? One workout Garmin can't give is accepted (some never open),
    or one in ten of a large account; a backup without more than that, or without any content, is not a backup."""
    bad, n = len(unread(data)), len(data.get("workouts") or [])
    return bad == 0 or (bad < n and bad <= max(1, n // 10))


def backup_copy(source, ids, out_dir, *, source_file, reason="before delete"):
    """A backup of exactly ``ids`` copied from an earlier backup (``source``: ``load()``'s answer), no Garmin call
    (D-W219 as amended Nov 20, 2026): their workouts and calendar items, the source's calendar range, and
    ``meta.copied_from`` naming the file. Named like a Garmin-read backup of those ids (``-delete`` for a delete), so it
    is never trimmed. Raises BackupError when the source lacks the full detail of any of them."""
    wanted = list(dict.fromkeys(int(i) for i in ids))
    by_id = {w.get("id"): w for w in source.get("workouts") or [] if isinstance(w.get("detail"), dict)}
    missing = [i for i in wanted if i not in by_id]
    if missing:
        raise BackupError(f"{source_file} doesn't hold {len(missing)} of these workouts in full")
    workouts = [copy.deepcopy(by_id[i]) for i in wanted]
    keep = set(wanted)
    calendar = [copy.deepcopy(c) for c in source.get("calendar") or [] if c.get("workoutId") in keep]
    smeta = source.get("meta") or {}
    created = dt.datetime.now()
    meta = {"prefix": smeta.get("prefix", DEFAULT_PREFIX), "tags": list(TAGS), "read_only": True, "scope": "ids",
            "ids": wanted, "reason": reason, "copied_from": source_file,
            "copied_from_created": source.get("created")}
    data = {
        "schema": source.get("schema", SCHEMA), "kind": KIND, "created": created.isoformat(timespec="seconds"),
        "meta": meta, "calendar_range": dict(source.get("calendar_range") or {}),
        "counts": {"workouts": len(workouts), "calendar_entries": len(calendar), "unreadable": 0,
                   "by_tag": {t: sum(1 for w in workouts if w.get("tag") == t) for t in TAGS},
                   "calendar_by_tag": {t: sum(1 for c in calendar if c.get("tag") == t) for t in TAGS}},
        "workouts": workouts, "calendar": calendar, "unreadable": [],
    }
    try:
        return _write_backup(out_dir, data, created, backup_suffix(wanted, None, reason))
    except OSError as e:
        raise BackupError(f"Garmin backup failed, nothing was saved: {e}") from e


def load(path):
    try:
        data = json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError) as e:
        raise BackupError(f"Can't read {path}: {e}") from e
    if not isinstance(data, dict) or data.get("kind") != KIND:
        raise BackupError(f"{path} is not a Garmin workout backup.")
    return data


def summarise(path):
    d = load(path)
    c, r = d.get("counts", {}), d.get("calendar_range", {})
    if "by_tag" in c:
        tags = c["by_tag"]
    else:   # schema 1 used "source" ("plan (ALEX)", "other")
        tags = dict(Counter(("alex" if str(w.get("source", "")).startswith("plan") else "other") for w in d.get("workouts", [])))
    lines = [f"Backup {Path(path).name}  (schema {d.get('schema')}, created {d.get('created')})",
             f"  {c.get('workouts', len(d.get('workouts', [])))} workouts: " + (", ".join(f"{k} {v}" for k, v in tags.items()) or "none"),
             f"  {c.get('calendar_entries', len(d.get('calendar', [])))} calendar entries from {r.get('from')} to {r.get('to')}"]
    meta = d.get("meta") or {}
    if meta.get("prefix") is not None:
        lines.append(f"  ALEX prefix: {meta['prefix']!r}")
    if meta.get("reason"):
        lines.append(f"  taken: {meta['reason']}")
    bad = d.get("unreadable") or []
    if bad:
        lines.append(f"  {len(bad)} workouts could not be read in full: " + ", ".join(f"{b.get('name')} ({b.get('id')})" for b in bad[:10]))
    return "\n".join(lines)


# ============================================================================= restore payload (sync.md)
def strip_payload(detail):
    """A backed-up workout detail as an upload payload: the ids, owner, dates, sharing fields and Garmin-managed markers
    removed at every level (``STRIP_KEYS`` and any ``consumer*`` key), each step's ``stepId`` too. Everything else
    (name, description, sport, segments, steps) is kept as saved. Returns a new dict."""
    def walk(x):
        if isinstance(x, dict):
            return {k: walk(v) for k, v in x.items() if k not in STRIP_KEYS and not str(k).startswith("consumer")}
        if isinstance(x, list):
            return [walk(v) for v in x]
        return copy.deepcopy(x)
    return walk(detail)


def norm_steps(detail):
    """A workout's steps normalised as push snapshots compare them (``NormStep`` dicts; ids, order and display fields
    ignored), by the sport module of the workout's ``sportType``; one of a sport without a module by the neutral reader
    (``alex/sports/garmin_steps.py``), never by another sport's rules. A multisport workout: each leg's by its own sport's,
    one after the other, each with its Garmin ``sport``."""
    from alex import model as M
    from alex import multisport_garmin
    from alex.sports import garmin_steps
    if not isinstance(detail, dict):
        return None
    if multisport_garmin.is_multisport(detail):
        return [{"sport": sport, **s} for sport, steps in multisport_garmin.read_legs(detail, norm_steps) for s in steps]
    mod = _sport_module(detail)
    return [M.to_dict(s) for s in (mod.normalise_garmin_steps(detail) if mod is not None else garmin_steps.read(detail))]


def steps_diff(mine, theirs):
    """The first difference between two ``norm_steps`` lists, in words ("step 3 (in repeat 2), target: … in the
    backup, … on Garmin"), so a "same name, other steps" warning says what differs. None when they are equal."""
    if theirs is None:
        return "Garmin's steps couldn't be read"
    if mine == theirs:
        return None

    def walk(a, b, where):
        if len(a) != len(b):
            return f"{where or 'the workout'}: {len(a)} steps in the backup, {len(b)} on Garmin"
        for i, (x, y) in enumerate(zip(a, b), 1):
            at = f"{where + ', ' if where else ''}step {i}"
            for key in sorted(set(x) | set(y)):
                if key == "steps":
                    continue
                if x.get(key) != y.get(key):
                    return f"{at}, {key}: {x.get(key)!r} in the backup, {y.get(key)!r} on Garmin"
            if x.get("steps") is not None or y.get("steps") is not None:
                found = walk(x.get("steps") or [], y.get("steps") or [], at)
                if found:
                    return found
        return None
    return walk(mine, theirs, "") or "the steps differ"


def _sport_module(detail):
    """The installed sport module whose Garmin ``sportTypeKey`` is the workout's, or None."""
    from alex.sports import installed_sports
    sport = detail.get("sportType") if isinstance(detail, dict) else None
    key = sport.get("sportTypeKey") if isinstance(sport, dict) else None
    if key:
        for mod in installed_sports():
            try:
                if (mod.garmin_sport_type() or {}).get("sportTypeKey") == key:
                    return mod
            except Exception:  # a module without a Garmin sport: not this one
                continue
    return None


# ============================================================================= bulk delete (sync.md)
def phrase_for(n):
    """The typed confirmation a delete of ``n`` workouts needs (None up to CONFIRM_OVER)."""
    return f"DELETE {n}" if n > CONFIRM_OVER else None


def _ids(values):
    return list(dict.fromkeys(int(v) for v in (values or [])))


def delete_preview(client, ids, include_managed=(), *, prefix=DEFAULT_PREFIX, start=None, end=None, today=None,
                   sleep=_gentle, progress=None, linked=None):
    """What a delete of ``ids`` would do, read fresh from Garmin (the listing once, one detail call per id, then the
    calendar of those ids from ``start`` to ``end``). Nothing changes. A workout is Garmin-managed when its listing
    row, its detail or any of its calendar items carries a marker (D-W151, D-W226), as in the library and the backups.
    A Garmin-managed workout is deleted only when its id is in
    ``include_managed`` (ticked by itself); the list deleted is ``ids`` then any ``include_managed`` id not in it, in
    that order. ``linked``: {workout id: sessions linking to it} (the app's open plan). Raises on 429 / login errors.

    Returns {"rows", "delete_ids", "counts", "confirm_phrase", "calendar_from", "calendar_to", "lines"}."""
    today = today or dt.date.today()
    start = start or today - dt.timedelta(days=365)
    end = end or today + dt.timedelta(days=365)
    step = progress or (lambda *a: None)
    allow = set(_ids(include_managed))
    order = _ids(list(ids or []) + list(include_managed or []))
    rows = []
    step("Reading your Garmin workouts…", 0, len(order))
    listed = {}
    for w in list_workouts(client, sleep):
        listed.setdefault(w.get("workoutId"), w)
    sleep()
    for k, wid in enumerate(order, 1):
        step(f"Reading workout {k} of {len(order)}…", k - 1, len(order))
        try:
            detail = client.get_workout_by_id(wid)
        except Exception as e:
            if error_kind(e) != "error":
                raise
            detail, why = None, _short(e)
        else:
            why = "empty answer"
        finally:
            sleep()
        if not isinstance(detail, dict) or not detail:
            rows.append({"id": wid, "name": "", "source": "other", "created": None, "updated": None, "scheduled": [],
                         "action": "skip", "reason": "gone", "message": f"Not on Garmin any more ({why}): nothing to do"})
            continue
        name = str(detail.get("workoutName") or (listed.get(wid) or {}).get("workoutName") or "")
        source = tag_for(name, prefix, listed.get(wid), detail)
        lst = listed.get(wid) or {}
        row = {"id": wid, "name": name, "source": source,
               "created": stamp(detail.get("createdDate") or lst.get("createdDate")),
               "updated": stamp(detail.get("updatedDate") or lst.get("updatedDate")), "scheduled": [],
               "action": "delete", "reason": None,
               "message": None}
        if source == "garmin_managed" and wid not in allow:
            row.update(action="skip", reason="garmin_managed",
                       message="Garmin-managed (Garmin Coach, adaptive plan): tick it by itself to delete it")
        rows.append(row)
    known = {r["id"] for r in rows if r["reason"] != "gone"}
    if known:
        step("Reading their calendar…", len(order), len(order))
        for it in read_calendar(client, start, end, sleep, ids=known):
            for r in rows:
                if r["id"] == it.get("workoutId"):
                    r["scheduled"].append(str(it.get("date"))[:10])
                    # a Garmin Coach item marks its workout managed even when the detail doesn't (as the library does)
                    if _is_managed(it) and r["source"] != "garmin_managed":
                        r["source"] = "garmin_managed"
                        if r["id"] not in allow and r["action"] == "delete":
                            r.update(action="skip", reason="garmin_managed",
                                     message="Garmin-managed (Garmin Coach, adaptive plan): tick it by itself to delete it")
    t = today.isoformat()
    for r in rows:
        r["scheduled"] = sorted(r["scheduled"])
        r["future_scheduled"] = sum(1 for d in r["scheduled"] if d >= t)
        r["past_scheduled"] = sum(1 for d in r["scheduled"] if d < t)
        r["linked_sessions"] = int((linked or {}).get(r["id"], 0))
    dels = [r for r in rows if r["action"] == "delete"]
    counts = {"delete": len(dels), "skip": len(rows) - len(dels),
              "future_scheduled": sum(r["future_scheduled"] for r in dels),
              "past_scheduled": sum(r["past_scheduled"] for r in dels),
              "linked_sessions": sum(r["linked_sessions"] for r in dels),
              "garmin_managed": sum(1 for r in rows if r["source"] == "garmin_managed"),
              "garmin_managed_deleted": sum(1 for r in dels if r["source"] == "garmin_managed"),
              "gone": sum(1 for r in rows if r["reason"] == "gone")}
    lines = [f"Delete {len(dels)} workouts from Garmin" + (f", skip {counts['skip']}" if counts["skip"] else "") + ":",
             f"  calendar from {start} to {end}: {counts['future_scheduled']} future days and "
             f"{counts['past_scheduled']} past days come off the calendar with them"]
    if counts["linked_sessions"]:
        lines.append(f"  {counts['linked_sessions']} sessions of the open plan will show as not on Garmin")
    for r in rows:
        extra = []
        if r["future_scheduled"]:
            extra.append(f"{r['future_scheduled']} future")
        if r["past_scheduled"]:
            extra.append(f"{r['past_scheduled']} past: also removes it from past calendar days")
        if r["action"] == "delete":
            lines.append(f"   x delete  {r['name']} (#{r['id']})" + (f"  [{'; '.join(extra)}]" if extra else ""))
        else:
            lines.append(f"   - skip    {r['name'] or '?'} (#{r['id']}): {r['message']}")
    return {"rows": rows, "delete_ids": [r["id"] for r in dels], "counts": counts,
            "confirm_phrase": phrase_for(len(dels)), "calendar_from": start.isoformat(), "calendar_to": end.isoformat(),
            "lines": lines}


def delete_run(client, plan, out_dir, *, prefix=DEFAULT_PREFIX, sleep=_gentle, progress=None, step=None, today=None,
               copy_from=None):
    """Run a ``delete_preview`` result: first a backup of exactly its ids (reason "before delete", calendar back to the
    preview's start and at least a year) into ``out_dir`` (BackupError: nothing deleted), then ``delete_workout`` one
    by one in the preview's order, stopping at the first error or 429. Never an id outside ``plan["delete_ids"]``.
    ``copy_from`` (data, file name): a full backup that already holds them unchanged; the before-delete backup is
    copied from it (``backup_copy``, no Garmin reads) instead of read again (D-W219, Nov 20).

    Returns {"deleted", "not_deleted", "backup_file", "errors", "stopped"}."""
    ids = list(plan["delete_ids"])
    say = step or (lambda *a: None)
    out = {"deleted": [], "not_deleted": list(ids), "backup_file": None, "errors": [], "stopped": None}
    if not ids:
        return out
    today = today or dt.date.today()
    start = min(dt.date.fromisoformat(plan["calendar_from"]), today - dt.timedelta(days=365))
    end = max(dt.date.fromisoformat(plan["calendar_to"]), today + dt.timedelta(days=365))
    if copy_from is not None:
        path = backup_copy(copy_from[0], ids, out_dir, source_file=copy_from[1])
    else:
        path = backup(client, out_dir, prefix=prefix, start=start, end=end, sleep=sleep, progress=progress, ids=ids,
                      reason="before delete", require_all=True)
    out["backup_file"] = str(path)
    names = {r["id"]: r["name"] for r in plan["rows"]}
    for k, wid in enumerate(ids, 1):
        say(f"Deleting {k} of {len(ids)}…", k - 1, len(ids))
        try:
            client.delete_workout(wid)
        except Exception as e:
            out["errors"].append(f"delete {names.get(wid) or ''} (#{wid}): {_short(e)}")
            out["stopped"] = error_kind(e)
            break
        finally:
            sleep()
        out["deleted"].append(wid)
    out["not_deleted"] = [i for i in ids if i not in set(out["deleted"])]
    return out


# ============================================================================= restore (sync.md)
def restore_preview(client, data, ids, reschedule="future", *, prefix=None, today=None, sleep=_gentle, progress=None):
    """What restoring ``ids`` from the backup ``data`` (``load()``'s answer) would do. Reads the account's listing, the
    detail of its workouts with the same name (to compare normalised steps) and the calendar months of the dates to
    schedule. Nothing changes. Garmin-managed workouts are skipped; those the account already has (same name, same steps)
    aren't uploaded again; the others are (stripped, sync.md#account-backup-delete-and-restore). The calendar items from
    the file of both are scheduled again (so a restore that stopped can be finished): ``future`` (from today), ``all`` or
    ``none``; a date where the account already has that name is skipped.

    Returns {"uploads": [{old_id, name, payload}], "on_account": {old_id: the account's id}, "schedules": [[old_id, date]],
    "rows", "counts", "lines"}."""
    if reschedule not in RESCHEDULE:
        raise ToolError(f"reschedule is one of {', '.join(RESCHEDULE)}")
    today = today or dt.date.today()
    prefix = prefix if prefix is not None else ((data.get("meta") or {}).get("prefix") or DEFAULT_PREFIX)
    step = progress or (lambda *a: None)
    by_id = {w.get("id"): w for w in data.get("workouts") or []}
    order = _ids(ids)
    if not order:
        raise ToolError("Pick the workouts to restore (their ids).")
    step("Reading your Garmin workouts…")
    names = defaultdict(list)
    for w in list_workouts(client, sleep):
        names[w.get("workoutName")].append(w.get("workoutId"))
    account_steps = {}

    def steps_of(aid):
        if aid not in account_steps:
            try:
                account_steps[aid] = norm_steps(client.get_workout_by_id(aid))
            except Exception as e:
                if error_kind(e) != "error":
                    raise
                account_steps[aid] = None
            finally:
                sleep()
        return account_steps[aid]

    uploads, rows, wanted, on_account = [], [], [], {}

    def days_of(wid, name):
        if reschedule == "none":
            return []
        dates = sorted({str(c.get("date"))[:10] for c in data.get("calendar") or [] if c.get("workoutId") == wid})
        return [(wid, name, d) for d in dates if reschedule == "all" or d >= t]
    t = today.isoformat()
    managed = calendar_managed(data)
    for k, wid in enumerate(order, 1):
        step(f"Comparing workout {k} of {len(order)}…", k - 1, len(order))
        w = by_id.get(wid)
        if w is None:
            rows.append({"op": "keep", "name": "", "workout_id": wid, "reason": "not_in_backup"})
            continue
        name = str(w.get("name") or (w.get("detail") or {}).get("workoutName") or "")
        if backup_tag(w, prefix, managed) == "garmin_managed":
            rows.append({"op": "keep", "name": name, "workout_id": wid, "reason": "garmin_managed"})
            continue
        detail = w.get("detail")
        if not isinstance(detail, dict) or not detail.get("workoutSegments"):
            rows.append({"op": "keep", "name": name, "workout_id": wid, "reason": "no_detail"})
            continue
        mine = norm_steps(detail)
        same = next((aid for aid in names.get(name, []) if steps_of(aid) == mine), None)
        if same is not None:
            rows.append({"op": "keep", "name": name, "workout_id": wid, "account_id": same, "reason": "same_content"})
            on_account[wid] = same
            wanted += days_of(wid, name)
            continue
        payload = strip_payload(detail)
        payload["workoutName"] = payload.get("workoutName") or name
        uploads.append({"old_id": wid, "name": name, "payload": payload})
        row = {"op": "create", "name": name, "workout_id": wid}
        if names.get(name):                       # same name, other steps: the next push picks one by name (D-W161)
            why = steps_diff(mine, steps_of(names[name][0]))
            row.update(warning="same_name", diff=why,
                       message=f"Garmin already has a workout named {name} with other steps ({why}); the next push "
                               "would pick one of them by name")
        rows.append(row)
        wanted += days_of(wid, name)
    schedules = []
    if wanted:
        step("Reading the calendar days to schedule…")
        months = sorted({(int(d[:4]), int(d[5:7])) for _w, _n, d in wanted})
        lo = dt.date.fromisoformat(min(d for _w, _n, d in wanted))
        hi = dt.date.fromisoformat(max(d for _w, _n, d in wanted))
        taken = {(str(it.get("date"))[:10], it.get("title")) for it in read_calendar(client, lo, hi, sleep, months=months)}
        for wid, name, d in sorted(wanted, key=lambda x: (x[2], x[1])):
            if (d, name) in taken:
                rows.append({"op": "keep", "name": name, "date": d, "workout_id": wid, "reason": "already_scheduled"})
            else:
                schedules.append([wid, d])
                rows.append({"op": "schedule", "name": name, "date": d, "workout_id": wid})
    skip = Counter(r["reason"] for r in rows if r["op"] == "keep")
    counts = {"create": len(uploads), "schedule": len(schedules), "skip": sum(skip.values()), **dict(skip)}
    why = {"garmin_managed": "Garmin creates these; it can't be restored", "not_in_backup": "not in this backup",
           "no_detail": "the backup has no steps for it", "already_scheduled": "already on the calendar that day"}
    lines = [f"Restore {len(uploads)} workouts, schedule {len(schedules)} days"
             + (f" (reschedule: {reschedule})" if reschedule != "future" else "") + ":"]
    for r in rows:
        if r["op"] == "create":
            lines.append(f"   + upload   {r['name']} (was #{r['workout_id']})"
                         + (f"  [warning: {r['message']}]" if r.get("warning") else ""))
        elif r["op"] == "schedule":
            lines.append(f"   + schedule {r['date']} {r['name']}")
        elif r.get("reason") == "same_content":
            lines.append(f"   - skip     {r['name']}: already on Garmin as #{r['account_id']}")
        else:
            lines.append(f"   - skip     {(r.get('date') or '') + ' ' if r.get('date') else ''}{r['name'] or '#' + str(r['workout_id'])}: "
                         f"{why.get(r['reason'], r['reason'])}")
    return {"uploads": uploads, "on_account": on_account, "schedules": schedules, "rows": rows, "counts": counts, "lines": lines,
            "reschedule": reschedule}


def restore_run(client, plan, *, sleep=_gentle, step=None):
    """Run a ``restore_preview`` result: the uploads, then the schedules on the new ids (or the account's), throttled,
    stopping at the first error or 429. Returns {"done": {created, scheduled}, "id_map": {old id: new id}, "errors",
    "stopped"}."""
    say = step or (lambda *a: None)
    done, id_map, errors, stopped = Counter(), {}, [], None
    total = len(plan["uploads"]) + len(plan["schedules"])
    k = 0
    try:
        for u in plan["uploads"]:
            k += 1
            say(f"Uploading {u['name']} ({k} of {total})…", k - 1, total)
            try:
                r = client.upload_workout(copy.deepcopy(u["payload"]))
                new = r.get("workoutId") if isinstance(r, dict) else None
                if not new:
                    raise RuntimeError(f"Garmin answered without a workout id: {str(r)[:200]}")
            except Exception as e:
                errors.append(f"upload {u['name']}: {_short(e)}")
                stopped = error_kind(e)
                raise StopIteration from None
            finally:
                sleep()
            id_map[u["old_id"]] = new
            done["created"] += 1
        for old, d in plan["schedules"]:
            k += 1
            wid = id_map.get(old) or (plan.get("on_account") or {}).get(old)
            if wid is None:
                continue
            say(f"Scheduling {d} ({k} of {total})…", k - 1, total)
            try:
                client.schedule_workout(wid, d)
            except Exception as e:
                errors.append(f"schedule {d} (#{wid}): {_short(e)}")
                stopped = error_kind(e)
                raise StopIteration from None
            finally:
                sleep()
            done["scheduled"] += 1
    except StopIteration:
        pass
    return {"done": {"created": done["created"], "scheduled": done["scheduled"]}, "id_map": id_map,
            "errors": errors, "stopped": stopped}


# ============================================================================= CLI
class CliStop(Exception):
    """A refusal of the command line (``code`` is the exit code), printed as it is."""

    def __init__(self, message, code=1):
        super().__init__(message)
        self.code = code


def resolve_athlete(key=None):
    """``--athlete NAME|ID`` (default: the athlete the app opens) from this user's athletes (QoL-23, D-W245); None when
    there is none. Raises ``CliStop`` for an unknown name."""
    from alex import athletes
    lst = athletes.load()
    if key:
        a = athletes.find(key, lst=lst)
        if a is None:
            names = ", ".join(x.name for x in lst.athletes) or "none yet"
            raise CliStop(f"No athlete '{key}' on this PC (athletes: {names}).", 2)
        return a
    return lst.current_athlete() or (lst.athletes[0] if lst.athletes else None)


def resolve_tokens(athlete, tokenstore=None, out=None, needs_out=True):
    """architecture.md#athletes-and-logins / user-guide.md#command-line: an explicit ``--tokenstore`` (a plain token
    folder; refused with ``--athlete``, and without ``--out`` when a backup is written, so one account's backup never
    lands in another person's folder), else ``ALEX_GARMIN_TOKENSTORE``, else the athlete's encrypted login. The old home
    token folder is never used."""
    from alex import athletes
    from alex import garmin_login as GL
    if tokenstore:
        if needs_out and not out:
            raise CliStop("--tokenstore needs --out: a backup made with another token folder never goes into an "
                          "athlete's data folder. Nothing was done.", 2)
        return GL.Tokens(Path(tokenstore).expanduser(), None, "", encrypted=False)
    tokens = athletes.tokens_for(athlete)
    if tokens is None:
        raise CliStop("No athlete on this PC yet: start the app (Start ALEX Planner.bat, or python app.py), add an "
                      "athlete and log in to Garmin there, then run this again.")
    return tokens


def athlete_line(athlete, tokens):
    """The first line printed (user-guide.md#command-line): whose data folder and whose Garmin login this command
    uses."""
    from alex import garmin_sync as GS
    login = {"saved": "saved", "locked": "saved, with a password", "none": "not logged in", "off": "off"}
    state = login.get(GS.login_state(tokens), "?")
    if athlete is None:
        return f"Garmin login: {tokens.folder} ({state})" if tokens is not None else "No athlete"
    return f"Athlete: {athlete.name} · data folder {athlete.data_folder} · Garmin login: {state}"


def login_cli(tokens):
    """The athlete's saved login (a password-locked one asks at the prompt). No new login flow: a missing or refused
    login stops with a message."""
    import getpass
    from alex import garmin_sync as GS
    from alex.ops import OpsError
    try:
        return GS.cli_client(tokens, ask=getpass.getpass, say=lambda m: print(m, file=sys.stderr))
    except OpsError as e:
        raise CliStop(e.message + ("" if e.detail.get("garmin") != "login_required" else
                                   " Log in once in the app (Sync screen), then run this again.")) from None


def default_backup_dir(athlete=None):
    """``garmin-backups/`` in the athlete's data folder (D-W184, D-W245), or None. Only reads the per-user config."""
    return Path(athlete.data_folder) / BACKUP_DIR if athlete is not None else None


NO_BACKUP_FOLDER = ("No folder for the Garmin backup: the ALEX Planner app has no athlete set up yet. "
                    "Give one with --out, for example:  --out \"C:\\Users\\you\\Documents\\Garmin backups\"")


_LONG_PREFIX = re.compile(r"^[\\/]{2}[?.][\\/](?:(UNC)[\\/])?", re.IGNORECASE)


def plain_path(value):
    """``value`` as an ordinary absolute path: the Windows ``\\\\?\\`` / ``\\\\.\\`` prefixes removed (``\\\\?\\UNC\\``
    becomes ``\\\\``), ``~`` expanded, then ``os.path.realpath`` (case, ``..``, links and junctions resolved)."""
    text = os.path.expanduser(os.fspath(value))
    m = _LONG_PREFIX.match(text)
    if m:
        text = ("\\\\" if m[1] else "") + text[m.end():]
    return Path(os.path.realpath(text))


def inside_folder(path, folder=APP_FOLDER):
    """True when ``path`` is ``folder`` or inside it, however it is spelled (D-W184): prefixes, case, ``..``, links,
    and a UNC path to the same disk (``\\\\localhost\\C$\\…``): the nearest existing ancestor of the path and each of
    its parents are compared with ``folder`` by file identity."""
    p = plain_path(path)
    base = plain_path(folder)
    a, b = os.path.normcase(str(p)), os.path.normcase(str(base))
    if a == b or a.startswith(b.rstrip("\\/") + os.sep):
        return True
    try:
        base_st = os.stat(base)
    except OSError:
        return False
    probe = str(p)
    while True:
        try:
            if os.path.samestat(os.stat(probe), base_st):
                return True
        except OSError:
            pass
        parent = os.path.dirname(probe)
        if not parent or parent == probe:
            return False
        probe = parent


def _out_dir(arg, athlete=None):
    """--out (never inside the app folder), else the athlete's data folder's garmin-backups/; None = stop."""
    if arg:
        folder = plain_path(arg)
        if not inside_folder(folder):
            return folder
        raise ToolError(f"{folder} is inside the app folder. Garmin backups never go there: choose another --out.")
    return default_backup_dir(athlete)


def _id_list(text):
    out = []
    for part in str(text or "").replace(";", ",").split(","):
        part = part.strip().lstrip("#")
        if part:
            try:
                out.append(int(part))
            except ValueError:
                raise argparse.ArgumentTypeError(f"'{part}' isn't a workout id") from None
    return out


def _who_args(p):
    p.add_argument("--athlete", dest="athlete", metavar="NAME",
                   help="the athlete whose Garmin login and data folder to use (name or id; default: the one the app "
                        "opens)")
    p.add_argument("--tokenstore", help="a plain token folder instead of the athlete's login (development; needs --out, "
                                        "not with --athlete)")


def _session(a, client, needs_out):
    """(athlete, client) for a command: one athlete gives both the Garmin login and the default backup folder."""
    if a.tokenstore and a.athlete:
        raise CliStop("Give --athlete or --tokenstore, not both: the login and the backup folder come from one "
                      "athlete. Nothing was done.", 2)
    athlete = None if a.tokenstore else resolve_athlete(a.athlete)
    if client is not None:
        return athlete, client
    tokens = resolve_tokens(athlete, a.tokenstore, getattr(a, "out", None), needs_out)
    print(athlete_line(athlete, tokens))
    return athlete, login_cli(tokens)


def main(argv=None, client=None):
    ap = argparse.ArgumentParser(prog="python -m alex.garmin_tools", description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    b = sub.add_parser("backup", help="save every Garmin workout + calendar entries to one JSON file (read-only)")
    b.add_argument("--out", help="folder for the backup file (default: the athlete's data folder, garmin-backups/)")
    b.add_argument("--ids", type=_id_list, help="only these workout ids (and their calendar entries), e.g. 1,2,3")
    b.add_argument("--start", type=dt.date.fromisoformat, help="first calendar date (default: today - 1 year)")
    b.add_argument("--end", type=dt.date.fromisoformat, help="last calendar date (default: today + 1 year)")
    b.add_argument("--prefix", default=DEFAULT_PREFIX, help='ALEX workout name prefix (default "ALEX · ")')
    _who_args(b)
    ls = sub.add_parser("list", help="summarise a backup file")
    ls.add_argument("file")
    d = sub.add_parser("delete", help="delete workouts by id (preview unless --execute; a backup of them first)")
    d.add_argument("--ids", type=_id_list, required=True, help="the workout ids to delete, e.g. 1,2,3")
    d.add_argument("--include-managed", type=_id_list, default=[], help="Garmin-managed ids to delete too (each one)")
    d.add_argument("--execute", action="store_true", help="really delete (default: only show what would change)")
    d.add_argument("--confirm", help='the phrase "DELETE <n>" when more than 10 are deleted')
    d.add_argument("--out", help="folder for the backup taken first (default: the athlete's data folder, garmin-backups/)")
    d.add_argument("--prefix", default=DEFAULT_PREFIX)
    _who_args(d)
    r = sub.add_parser("restore", help="upload workouts from a backup file again (preview unless --execute)")
    r.add_argument("file")
    r.add_argument("--ids", type=_id_list, required=True, help="the workout ids in the file to restore, e.g. 1,2")
    r.add_argument("--reschedule", choices=RESCHEDULE, default="future",
                   help="calendar entries from the file to schedule again (default: future)")
    r.add_argument("--execute", action="store_true", help="really restore (default: only show what would change)")
    _who_args(r)
    a = ap.parse_args(argv)
    try:
        if a.cmd == "list":
            print(summarise(a.file))
            return 0
        if a.cmd == "backup":
            if a.tokenstore and a.athlete:
                raise CliStop("Give --athlete or --tokenstore, not both. Nothing was done.", 2)
            if a.tokenstore and not a.out and client is None:
                raise CliStop("--tokenstore needs --out: a backup made with another token folder never goes into an "
                              "athlete's data folder. Nothing was done.", 2)
            athlete = None if a.tokenstore else resolve_athlete(a.athlete)
            out = _out_dir(a.out, athlete)
            if out is None:
                print(NO_BACKUP_FOLDER, file=sys.stderr)
                return 1
            _athlete, g = _session(a, client, needs_out=True)
            path = backup(g, out, prefix=a.prefix, start=a.start, end=a.end, progress=print, ids=a.ids,
                          reason="manual")
            print(f"Saved {path}")
            print(summarise(path))
            print("Nothing was changed on Garmin.")
            return 0
        if a.cmd == "delete":
            return _cli_delete(a, client)
        return _cli_restore(a, client)
    except CliStop as e:
        print(str(e), file=sys.stderr)
        return e.code
    except (BackupError, ToolError) as e:
        kind = error_kind(e.__cause__) if isinstance(e, BackupError) and e.__cause__ is not None else "error"
        print(f"Error: {e}" if kind == "error" else _cli_garmin_message(e.__cause__), file=sys.stderr)
        return 1
    except Exception as e:  # a Garmin error in a preview or a read: a short message, no traceback
        print(_cli_garmin_message(e), file=sys.stderr)
        return 1


MSG_CLI_RATE_LIMITED = ("Garmin is refusing requests from this computer for now (too many requests, HTTP 429). "
                        "Try again later (in an hour or two); nothing more was changed on Garmin.")
MSG_CLI_LOGIN = ("Garmin no longer accepts the saved login. Log in again once (the app's Sync screen, or "
                 "`python plan.py garmin-backup`), then run this again. Nothing more was changed on Garmin.")


def _cli_garmin_message(e):
    kind = error_kind(e)
    if kind == "rate_limited":
        return MSG_CLI_RATE_LIMITED
    if kind == "login_required":
        return MSG_CLI_LOGIN
    return f"Garmin answered with an error: {_short(e)}. Nothing more was changed on Garmin."


def _cli_delete(a, client):
    if a.tokenstore and a.athlete:
        raise CliStop("Give --athlete or --tokenstore, not both. Nothing was done.", 2)
    if a.tokenstore and not a.out and client is None:
        raise CliStop("--tokenstore needs --out: the backup taken before a delete never goes into an athlete's data "
                      "folder from another token folder. Nothing was done.", 2)
    out = _out_dir(a.out, None if a.tokenstore else resolve_athlete(a.athlete))
    if a.execute and out is None:
        print(NO_BACKUP_FOLDER, file=sys.stderr)
        return 1
    _athlete, g = _session(a, client, needs_out=True)
    plan = delete_preview(g, a.ids, a.include_managed, prefix=a.prefix,
                          progress=lambda msg, *_: None)
    for line in plan["lines"]:
        print(line)
    n = len(plan["delete_ids"])
    if not a.execute:
        print("Preview only: nothing was changed on Garmin. Add --execute"
              + (f' --confirm "{plan["confirm_phrase"]}"' if plan["confirm_phrase"] else "") + " to delete.")
        return 0
    if n == 0:
        print("Nothing to delete.")
        return 0
    phrase = plan["confirm_phrase"]
    if phrase and a.confirm != phrase:                    # exactly the phrase (D-W220)
        print(f'{n} workouts would be deleted: type the phrase to confirm, exactly:  --confirm "{phrase}"',
              file=sys.stderr)
        print("Nothing was changed on Garmin.", file=sys.stderr)
        return 2
    print(f"Backing up these {n} workouts first, into {out}…")
    res = delete_run(g, plan, out, prefix=a.prefix, progress=None,     # GoneError / BackupError: main says so
                     step=lambda msg, *_: print("  " + msg))
    print(f"Backup: {res['backup_file']}")
    print(f"Deleted {len(res['deleted'])} of {n} workouts.")
    if res["not_deleted"]:
        print(f"Not deleted ({res['stopped']}): " + ", ".join(f"#{i}" for i in res["not_deleted"]))
        for e in res["errors"]:
            print("  " + e)
    print("No workspace was changed: the app's links to these workouts clear at its next push.")
    return 0 if not res["not_deleted"] else 1


def _cli_restore(a, client):
    data = load(a.file)
    _athlete, g = _session(a, client, needs_out=False)
    plan = restore_preview(g, data, a.ids, a.reschedule)
    for line in plan["lines"]:
        print(line)
    if not a.execute:
        print("Preview only: nothing was changed on Garmin. Add --execute to restore.")
        return 0
    if not plan["uploads"] and not plan["schedules"]:
        print("Nothing to restore.")
        return 0
    res = restore_run(g, plan, step=lambda msg, *_: print("  " + msg))
    print(f"Restored {res['done']['created']} workouts, scheduled {res['done']['scheduled']} days.")
    for old, new in res["id_map"].items():
        print(f"   #{old} -> #{new}")
    for e in res["errors"]:
        print("  " + e)
    if res["stopped"]:
        print(f"Stopped early ({res['stopped']}): the rest was not restored.")
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
