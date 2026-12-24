"""WP19b: the server side of the Garmin account tab (docs/sync.md#account-backup-delete-and-restore, D-W216…D-W225).

- **The library cache** (D-W217): ``refresh`` reads every workout's listing (paged) and the calendar month by month
  (default today ± 1 year) and writes ``<data folder>/garmin-cache/library.json`` atomically. Pages, filters and the
  "select all filtered" ids are answered from that file, never from Garmin (no Garmin call on page load).
  Rows gain ``last_scheduled`` / ``next_scheduled`` (from the app's today), ``linked_sessions`` (the open plan's
  sessions linking to the workout; 0 without one) and ``in_backup`` (an index of the ids in every
  ``garmin-backups/garmin-backup-*.json``, rebuilt for the files whose size or time changed).
- **The step preview**: one workout's normalised steps (``NormStep``, as push snapshots), from a backup when one
  holds the workout as it is now (``detail``, a GET: never a Garmin call), or read from Garmin on request
  (``read_detail``, a POST: one call through the busy lock); kept in memory.
- **Backups**: manual backups (all / ALEX / ids) and the list of backup files with their reason.
- **Bulk delete and restore**: dry run, then exactly that dry run once (one use, 30 minutes), through the same
  one-operation-at-a-time lock and progress line as push (``garmin_sync._busy``, ``_say``). The Garmin work itself is
  ``alex.garmin_tools`` (shared with the CLI); this module adds the data folder, the cache, the open plan's links and the
  HTTP errors (``garmin_sync.error``: 401 login, 409 busy / stale, 429 rate limited, 502 Garmin error).

Garmin is called only from ``refresh``, ``read_detail``, ``take_backup``, the dry runs and the executes.

Garmin-managed (D-W151, D-W226): a workout is managed when its listing row, its detail or any of its calendar items
carries a marker. The library sees the listing and the calendar (no detail per workout); the delete preview, the
backups and the step preview's Garmin read see all three and mark the cache's row when they find one.
"""
from __future__ import annotations

import contextlib
import copy
import datetime as dt
import hashlib
import json
import re
import secrets
import threading
import time
from collections import Counter, OrderedDict
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable, Dict, Iterable, List, Optional, Set, Tuple

from alex import garmin_sync as GS
from alex import garmin_tools as GT
from alex import messages
from alex import model as M
from alex.messages import msg as _m        # QoL-17: coded messages (language-and-units.md#api-messages)
from alex.ops import OpsError, issue

CACHE_DIR = "garmin-cache"
CACHE_FILE = "library.json"
CACHE_KIND = "garmin-library-cache"
CACHE_SCHEMA = 1
PAGE_SIZE = 200
DRY_RUN_TTL_S = GS.DRY_RUN_TTL_S
BACKUP_GLOB = "garmin-backup-*.json"
SORTS = ("name", "created", "updated", "last_scheduled", "next_scheduled")

_lock = threading.Lock()                              # the in-memory caches below
_runs: "OrderedDict[str, AccountRun]" = OrderedDict()
_index: Dict[str, Dict[str, Dict[str, Any]]] = {}      # backups folder -> file name -> entry
_details: Dict[Tuple[str, int], Dict[str, Any]] = {}   # (data folder, workout id) -> step preview
_cache_mem: Dict[str, Tuple[int, Dict[str, Any]]] = {}  # cache file -> (mtime_ns, data)
_files_mem: "OrderedDict[str, Tuple[int, Dict[str, Any]]]" = OrderedDict()  # backup file -> (mtime_ns, data), 2 kept


def reset() -> None:
    """Forget the dry runs and the in-memory caches (tests; a new data folder)."""
    with _lock:
        _runs.clear()
        _index.clear()
        _details.clear()
        _cache_mem.clear()
        _files_mem.clear()


def _bad(msg: str, field: Optional[str] = None, status: int = 422) -> OpsError:
    return OpsError(status, msg, [issue("error", "request", None, field, msg)])


def _check_ids(ids: Iterable[Any], field: str = "ids") -> None:
    """At most GT.MAX_IDS ids in one request (422)."""
    n = len(list(ids or []))
    if n > GT.MAX_IDS:
        raise _bad(_m("garmin_library.too_many_ids", "At most {max} workouts in one request ({count} given): pick "
                      "fewer.", max=GT.MAX_IDS, count=n), field)


def _check_range(start: dt.date, end: dt.date) -> None:
    """A calendar range from ``start`` to ``end``, at most 3 years (422)."""
    if end < start:
        raise _bad(GS.end_before_start(end, start), "calendar_to")
    if (end - start).days > GT.MAX_RANGE_DAYS:
        raise _bad(_m("garmin_library.range_too_long", "The calendar range from {start} to {end} is longer than 3 "
                      "years: choose a shorter one.", start=str(start), end=str(end)), "calendar_to")


# ============================================================================= one Garmin operation at a time
@contextlib.contextmanager
def _operation(first_step: str):
    """The push lock (one Garmin operation at a time, D-W216) and its progress line."""
    if not GS._busy.acquire(blocking=False):
        raise GS.error("busy", GS.MSG_BUSY_OTHER)
    try:
        GS._say(first_step)
        yield
    finally:
        GS._progress.clear()
        GS._progress["active"] = False
        GS._busy.release()


def _reading(doing: str, fn: Callable[[], Any]) -> Any:
    """A read of Garmin: login / 429 / any error answered like WP12 (nothing was changed)."""
    with GS._quiet():
        try:
            return fn()
        except (OpsError, GT.ToolError):
            raise
        except Exception as e:
            raise GS._garmin_error(e, doing) from None


def _backup_failed(e: GT.BackupError, why: str) -> OpsError:
    kind = GT.error_kind(e)
    if kind == "login_required":
        GS._clients.clear()
        return GS.error("login_required")
    detail = GS.MSG_RATE_LIMITED if kind == "rate_limited" else messages.text_of(e)
    err = GS.error("rate_limited" if kind == "rate_limited" else "backup_failed",
                   _m("garmin_library.backup_failed", "{why}: {detail}", why=why, detail=detail))
    return err


# ============================================================================= the cache file
def backups_dir(folder: Path) -> Path:
    return Path(folder) / GS.BACKUP_DIR


def cache_path(folder: Path) -> Path:
    return Path(folder) / CACHE_DIR / CACHE_FILE


def load_cache(folder: Path) -> Optional[Dict[str, Any]]:
    """The cache of this data folder, or None (never read, or unreadable). Kept in memory while the file is unchanged."""
    p = cache_path(folder)
    try:
        mtime = p.stat().st_mtime_ns
    except OSError:
        return None
    with _lock:
        held = _cache_mem.get(str(p))
        if held and held[0] == mtime:
            return held[1]
    try:
        data = json.loads(p.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if not isinstance(data, dict) or data.get("kind") != CACHE_KIND:
        return None
    with _lock:
        _cache_mem[str(p)] = (mtime, data)
    return data


def _write_cache(folder: Path, data: Dict[str, Any]) -> None:
    from alex.store import atomic_write
    data["counts"] = _cache_counts(data["workouts"], data.get("counts", {}).get("calendar_other", 0))
    atomic_write(cache_path(folder), (json.dumps(data, ensure_ascii=False, indent=1) + "\n").encode("utf-8"))


def _cache_counts(workouts: List[Dict[str, Any]], other: int) -> Dict[str, Any]:
    return {"workouts": len(workouts), "calendar_items": sum(len(w["scheduled"]) for w in workouts),
            "by_source": {t: sum(1 for w in workouts if w["source"] == t) for t in GT.TAGS}, "calendar_other": other}


def refresh(folder: Path, prefix: str, today: dt.date, now: dt.datetime, start: Optional[dt.date] = None,
            end: Optional[dt.date] = None, *, tokens: Any = None) -> Dict[str, Any]:
    """Read every workout's listing and the calendar from ``start`` to ``end`` (default today ± 1 year) and write the
    cache. Returns the counts and the range."""
    start = start or today - dt.timedelta(days=365)
    end = end or today + dt.timedelta(days=365)
    _check_range(start, end)
    with _operation(_m("garmin_library.step.read_workouts", "Reading your Garmin workouts…")):
        g = GS.client(tokens)

        def read():
            listing = GT.list_workouts(g, GS._pause)
            GS._say(_m("garmin_library.step.found", "Found {count} workouts; reading your Garmin calendar…",
                       count=len(listing)))
            items = GT.read_calendar(g, start, end, GS._pause,
                                     say=lambda m: GS._say(_m("garmin_library.step.read_calendar",
                                                              "Reading your Garmin calendar: {step}", step=m.strip())))
            return listing, items
        listing, items = _reading(_m("garmin_sync.doing.read_workouts_calendar", "reading the workouts and calendar"),
                                  read)
    rows: Dict[int, Dict[str, Any]] = {}
    for w in listing:
        wid = w.get("workoutId")
        if wid is None or wid in rows:
            continue
        name = str(w.get("workoutName") or "")
        rows[wid] = {"id": wid, "name": name, "source": GT.tag_for(name, prefix, w),
                     "created": GT.stamp(w.get("createdDate")), "updated": GT.stamp(w.get("updatedDate")),
                     "sport": ((w.get("sportType") or {}).get("sportTypeKey") if isinstance(w.get("sportType"), dict)
                               else None), "scheduled": []}
    other = 0
    for it in items:
        r = rows.get(it.get("workoutId"))
        if r is None:
            other += 1
            continue
        r["scheduled"].append(str(it.get("date"))[:10])
        if GT._is_managed(it):
            r["source"] = "garmin_managed"
    for r in rows.values():
        r["scheduled"].sort()
    data = {"kind": CACHE_KIND, "schema": CACHE_SCHEMA, "refreshed_at": now.isoformat(timespec="seconds")[:19],
            "calendar_range": {"from": start.isoformat(), "to": end.isoformat()}, "prefix": prefix,
            "workouts": list(rows.values()), "counts": {"calendar_other": other}}
    _write_cache(folder, data)
    with _lock:
        for k in [k for k in _details if k[0] == str(folder)]:
            del _details[k]
    c = data["counts"]
    return {"workouts": c["workouts"], "calendar_items": c["calendar_items"], "by_source": c["by_source"],
            "refreshed_at": data["refreshed_at"], "calendar_from": start.isoformat(), "calendar_to": end.isoformat()}


def _cache_update(folder: Path, removed: Iterable[int] = (), added: Iterable[Dict[str, Any]] = (),
                  managed: Iterable[int] = (), scheduled: Iterable[Tuple[int, str]] = ()) -> None:
    """After a delete or a restore: the cache follows what was done (no new Garmin read). ``managed``: ids a fresh
    read found Garmin-managed (their detail has a marker the listing hasn't, D-W226). ``scheduled``: (id, date) put on
    the calendar. No cache: nothing."""
    data = load_cache(folder)
    if data is None:
        return
    gone, marked = set(removed), set(managed)
    added = list(added)
    days: Dict[int, List[str]] = {}
    for wid, d in scheduled:
        days.setdefault(wid, []).append(d)
    if not gone and not added and not days and not any(w["id"] in marked and w["source"] != "garmin_managed"
                                          for w in data["workouts"]):
        return
    data = copy.deepcopy(data)
    data["workouts"] = [w for w in data["workouts"] if w["id"] not in gone] + added
    for w in data["workouts"]:
        if w["id"] in marked:
            w["source"] = "garmin_managed"
        w["scheduled"] = sorted(list(w.get("scheduled") or []) + days.get(w["id"], []))
    try:
        _write_cache(folder, data)
    except OSError:
        pass                                    # the next refresh writes it


# ============================================================================= the backup files' index
def _marker_name(folder: Path) -> Optional[str]:
    return GS._marker_backup(folder)


def backup_index(folder: Path, bdir: Optional[Path] = None) -> Dict[str, Dict[str, Any]]:
    """{file name: entry} for every readable ``garmin-backup-*.json`` in ``bdir`` (default the data folder's
    garmin-backups): created, counts, reason, scope, range and the set of workout ids. Only files whose size or time
    changed since the last call are read again."""
    bdir = Path(bdir) if bdir is not None else backups_dir(folder)
    first = _marker_name(folder) if folder is not None else None
    try:
        files = sorted(p for p in bdir.glob(BACKUP_GLOB) if p.is_file())
    except OSError:
        files = []
    with _lock:
        old = dict(_index.get(str(bdir), {}))
    new: Dict[str, Dict[str, Any]] = {}
    for p in files:
        try:
            st = p.stat()
        except OSError:
            continue
        sig = (st.st_mtime_ns, st.st_size)
        e = old.get(p.name)
        if e is None or e["sig"] != sig:
            e = _index_entry(p, sig)
        e = dict(e, reason=e["own_reason"] or ("first" if first and p.name == first else None))
        new[p.name] = e
    with _lock:
        _index[str(bdir)] = new
    return {k: v for k, v in new.items() if v["ok"]}


def _index_entry(p: Path, sig: Tuple[int, int]) -> Dict[str, Any]:
    e: Dict[str, Any] = {"file": p.name, "path": str(p), "sig": sig, "ok": False, "ids": set(), "updated": {},
                         "dates": {}, "own_reason": None, "size": sig[1]}
    try:
        d = GT.load(p)
    except GT.BackupError:
        return e
    meta = d.get("meta") or {}
    workouts = d.get("workouts") or []
    dates: Dict[Any, List[str]] = {}
    for c in d.get("calendar") or []:
        dates.setdefault(c.get("workoutId"), []).append(str(c.get("date"))[:10])
    created = GT.stamp(d.get("created")) or _created_from_name(p.name) or \
        dt.datetime.fromtimestamp(sig[0] / 1e9).isoformat(timespec="seconds")
    e.update(ok=True, created=created, schema=d.get("schema"), workouts=len(workouts),
             calendar_items=len(d.get("calendar") or []), own_reason=meta.get("reason"),
             scope=meta.get("scope") or ("ids" if meta.get("ids") else "all"), prefix=meta.get("prefix"),
             calendar_from=(d.get("calendar_range") or {}).get("from"),
             calendar_to=(d.get("calendar_range") or {}).get("to"),
             unreadable=len(d.get("unreadable") or []),
             ids={w.get("id") for w in workouts if isinstance(w.get("detail"), dict)},
             dates={k: sorted(v) for k, v in dates.items()},
             updated={w.get("id"): GT.stamp((w.get("listing") or {}).get("updatedDate")
                                            or (w.get("detail") or {}).get("updatedDate")) for w in workouts})
    return e


def _created_from_name(name: str) -> Optional[str]:
    m = re.match(r"garmin-backup-(\d{4})(\d{2})(\d{2})-(\d{2})(\d{2})(\d{2})", name)
    return f"{m[1]}-{m[2]}-{m[3]}T{m[4]}:{m[5]}:{m[6]}" if m else None


def list_backups(folder: Path, other: Optional[Path] = None) -> List[Dict[str, Any]]:
    """The backup files, newest first (``BackupFileRow``)."""
    idx = backup_index(folder, other)
    rows = [{"file": e["file"], "created": e["created"], "workouts": e["workouts"], "calendar_items": e["calendar_items"],
             "reason": e["reason"], "scope": e["scope"], "size": e["size"], "schema": e["schema"],
             "calendar_from": e["calendar_from"], "calendar_to": e["calendar_to"], "unreadable": e["unreadable"],
             "path": e["path"]} for e in idx.values()]
    mtime = {e["file"]: e["sig"][0] for e in idx.values()}
    return sorted(rows, key=lambda r: (r["created"], _same_second(r["file"]), mtime[r["file"]], r["file"]),
                  reverse=True)


def _same_second(name: str) -> int:
    """The ``-N`` of a backup taken in the same second as another (D-W226), as a number; 0 without one."""
    info = GT.backup_name_info(name)
    return info[0][1] if info else 0


def _load_file(path: Path) -> Dict[str, Any]:
    """A backup file's content, the two last ones kept in memory while unchanged."""
    p = Path(path)
    mtime = p.stat().st_mtime_ns
    with _lock:
        held = _files_mem.get(str(p))
        if held and held[0] == mtime:
            _files_mem.move_to_end(str(p))
            return held[1]
    data = GT.load(p)
    with _lock:
        _files_mem[str(p)] = (mtime, data)
        while len(_files_mem) > 2:
            _files_mem.popitem(last=False)
    return data


def resolve_backup(folder: Path, file: str) -> Path:
    """A backup file named by the request: a bare name in the data folder's garmin-backups/, or an absolute path."""
    raw = str(file or "").strip()
    if not raw:
        raise _bad(_m("garmin_library.name_backup", "Name the backup file."), "file")
    p = Path(raw)
    if not p.is_absolute():
        if p.name != raw or raw in (".", ".."):
            raise _bad(_m("garmin_library.backup_name_or_path",
                          "A backup file is a name in garmin-backups/ or an absolute path."), "file")
        p = backups_dir(folder) / raw
    if p.suffix.lower() != ".json" or not p.is_file():
        msg = _m("garmin_library.no_backup_file", "No backup file {file}.", file=raw)
        raise OpsError(404, msg, [issue("error", "request", None, "file", msg)])
    return p


# ============================================================================= rows, filters, pages
def linked_counts(ws: Optional[M.Workspace]) -> Counter:
    """{workout id: sessions of the open plan linking to it} (every session, frozen ones too; a multisport session once)."""
    out: Counter = Counter()
    wholes = set()
    for e in (ws.calendar if ws is not None else []):
        if e.garmin is not None and e.garmin.workout_id:
            whole = (e.garmin.workout_id, e.garmin.calendar_item_id, e.date) if e.garmin.multi_hash else None
            if whole is None or whole not in wholes:
                out[e.garmin.workout_id] += 1
                wholes.add(whole)
    return out


def _with_dates(row: Dict[str, Any], today: dt.date) -> Dict[str, Any]:
    t = today.isoformat()
    sched = list(row.get("scheduled") or [])
    past = [d for d in sched if d < t]
    fut = [d for d in sched if d >= t]
    row["last_scheduled"] = max(past) if past else None
    row["next_scheduled"] = min(fut) if fut else None
    row["future_scheduled"] = len(fut)
    row["past_scheduled"] = len(past)
    return row


def _rows(folder: Path, ws: Optional[M.Workspace], today: dt.date) -> Tuple[Optional[Dict[str, Any]], List[Dict[str, Any]]]:
    cache = load_cache(folder)
    if cache is None:
        return None, []
    linked = linked_counts(ws)
    backed = set().union(*[e["ids"] for e in backup_index(folder).values()]) if backups_dir(folder).is_dir() else set()
    rows = []
    for w in cache["workouts"]:
        r = {k: w.get(k) for k in ("id", "name", "source", "created", "updated", "scheduled")}
        r["in_backup"] = w["id"] in backed
        r["linked_sessions"] = int(linked.get(w["id"], 0))
        rows.append(_with_dates(r, today))
    return cache, rows


def _date(value: Optional[str], name: str) -> Optional[str]:
    if value in (None, ""):
        return None
    try:
        return dt.date.fromisoformat(str(value)).isoformat()
    except ValueError:
        raise _bad(_m("garmin_library.not_a_date", "'{value}' isn't a date (YYYY-MM-DD)", value=str(value)), name) \
            from None


def filter_rows(rows: List[Dict[str, Any]], *, q: Optional[str] = None, source: Optional[str] = None,
                scheduled: Optional[bool] = None, created_before: Optional[str] = None,
                used_after: Optional[str] = None, unused_since: Optional[str] = None,
                hide_garmin_managed: bool = False, sort: str = "name", desc: bool = False) -> List[Dict[str, Any]]:
    """every given filter must hold (AND). Dates are YYYY-MM-DD; "scheduled", "used after" and "unused since"
    only see the cache's calendar range. A row without a created date is never "created before".
    ``hide_garmin_managed`` drops Garmin-managed rows, unless the source filter asks for exactly those."""
    cb, ua, us = _date(created_before, "created_before"), _date(used_after, "used_after"), _date(unused_since, "unused_since")
    text = (q or "").strip().casefold()
    out = []
    for r in rows:
        if text and text not in str(r["name"]).casefold():
            continue
        if source and r["source"] != source:
            continue
        if hide_garmin_managed and r["source"] == "garmin_managed" and source != "garmin_managed":
            continue
        if scheduled is not None and bool(r["scheduled"]) != scheduled:
            continue
        if cb and not (r["created"] and r["created"][:10] < cb):
            continue
        if ua and not any(d >= ua for d in r["scheduled"]):
            continue
        if us and any(d >= us for d in r["scheduled"]):
            continue
        out.append(r)
    if sort not in SORTS:
        raise _bad(_m("garmin_library.bad_sort", "sort is one of {choices}", choices=", ".join(SORTS)), "sort")
    out.sort(key=lambda r: (str(r["name"]).casefold(), r["id"]), reverse=desc and sort == "name")
    if sort != "name":                             # ties by name; rows without the value last, whatever the direction
        have = sorted([r for r in out if r.get(sort)], key=lambda r: r[sort], reverse=desc)
        out = have + [r for r in out if not r.get(sort)]
    return out


def _header(cache: Optional[Dict[str, Any]]) -> Dict[str, Any]:
    rng = (cache or {}).get("calendar_range") or {}
    return {"refreshed_at": (cache or {}).get("refreshed_at"), "calendar_from": rng.get("from"),
            "calendar_to": rng.get("to"), "prefix": (cache or {}).get("prefix")}


def page(folder: Path, ws: Optional[M.Workspace], today: dt.date, page_no: int = 1, **filters: Any) -> Dict[str, Any]:
    """One page (200 rows) of the filtered cache (``LibraryPage``). No cache yet: no rows, ``refreshed_at`` None."""
    cache, rows = _rows(folder, ws, today)
    rows = filter_rows(rows, **filters)
    total = len(rows)
    lo = (page_no - 1) * PAGE_SIZE
    return {"rows": rows[lo:lo + PAGE_SIZE], "total": total, "page": page_no, "page_size": PAGE_SIZE,
            "pages": max(1, -(-total // PAGE_SIZE)), "cached_total": len(rows if cache is None else cache["workouts"]),
            **_header(cache)}


def all_ids(folder: Path, ws: Optional[M.Workspace], today: dt.date, include_garmin_managed: bool = False,
            **filters: Any) -> Dict[str, Any]:
    """Every id of the filter, across pages ("select all filtered", D-W218). Garmin-managed ones are left out (and
    listed apart) unless ``include_garmin_managed``: a select-all never ticks them."""
    cache, rows = _rows(folder, ws, today)
    rows = filter_rows(rows, **filters)
    keep = [r for r in rows if include_garmin_managed or r["source"] != "garmin_managed"]
    return {"ids": [r["id"] for r in keep],
            "garmin_managed_ids": [] if include_garmin_managed else [r["id"] for r in rows if r["source"] == "garmin_managed"],
            "total": len(keep),
            "rows": [{"id": r["id"], "source": r["source"], "future_scheduled": r["future_scheduled"],
                      "past_scheduled": r["past_scheduled"], "linked_sessions": r["linked_sessions"],
                      "in_backup": r["in_backup"]} for r in keep],
            **_header(cache)}


# ============================================================================= the step preview
def _from_backups(folder: Path, wid: int, updated: Optional[str]) -> Optional[Tuple[Dict[str, Any], str, bool]]:
    """The newest backup holding ``wid`` as it is now (its updated date equals the cache's, when both are known):
    (its entry, the file name, whether the file's calendar marks it Garmin-managed)."""
    if not backups_dir(folder).is_dir():
        return None
    idx = backup_index(folder)
    for e in sorted(idx.values(), key=lambda e: (e["created"], _same_second(e["file"]), e["file"]), reverse=True):
        if wid not in e["ids"]:
            continue
        b_upd = e["updated"].get(wid)
        if updated and b_upd and b_upd != updated:
            continue
        try:
            data = _load_file(Path(e["path"]))
        except (OSError, GT.BackupError):
            continue
        for w in data.get("workouts") or []:
            if w.get("id") == wid and isinstance(w.get("detail"), dict):
                return w, e["file"], wid in GT.calendar_managed(data)
    return None


def _preview(wid: int, detail: Dict[str, Any], prefix: str, frm: str, file: Optional[str],
             tag: Optional[str] = None) -> Dict[str, Any]:
    name = str(detail.get("workoutName") or "")
    sport = detail.get("sportType")
    return {"id": wid, "name": name, "source": tag or GT.tag_for(name, prefix, detail),
            "sport": sport.get("sportTypeKey") if isinstance(sport, dict) else None,
            "description": detail.get("description") or None, "steps": GT.norm_steps(detail) or [],
            "from": frm, "backup_file": file}


def _cache_row(folder: Path, wid: int) -> Optional[Dict[str, Any]]:
    cache = load_cache(folder)
    return next((w for w in (cache or {}).get("workouts", []) if w["id"] == wid), None)


def detail(folder: Path, wid: int, prefix: str) -> Dict[str, Any]:
    """One workout's normalised steps without calling Garmin (``GET``): kept in memory, else from a backup
    that holds it as it is now. Neither: ``steps`` and ``from`` are None (the tab offers "Read from Garmin", which is
    ``read_detail``)."""
    key = (str(folder), int(wid))
    with _lock:
        held = _details.get(key)
    if held is not None:
        return held
    row = _cache_row(folder, wid)
    found = _from_backups(folder, wid, (row or {}).get("updated"))
    if found is None:
        return {"id": wid, "name": str((row or {}).get("name") or ""), "source": (row or {}).get("source") or "other",
                "sport": (row or {}).get("sport"), "description": None, "steps": None, "from": None,
                "backup_file": None}
    w, file, cal_managed = found
    managed = cal_managed or (row or {}).get("source") == "garmin_managed"
    out = _preview(wid, w["detail"], prefix, "backup", file,
                   "garmin_managed" if managed else GT.backup_tag(w, prefix))
    with _lock:
        _details[key] = out
    return out


def read_detail(folder: Path, wid: int, prefix: str, *, tokens: Any = None) -> Dict[str, Any]:
    """One workout's normalised steps read from Garmin (one call through the busy lock; ``POST``), kept in memory.
    A marker in the detail the listing hadn't marks the cache's row Garmin-managed too (D-W226)."""
    key = (str(folder), int(wid))
    row = _cache_row(folder, wid)
    with _operation(_m("garmin_library.step.read_workout", "Reading the workout from Garmin…")):
        g = GS.client(tokens)

        def read():
            try:
                return g.get_workout_by_id(wid)
            finally:
                GS._pause()
        d = _reading(_m("garmin_library.doing.read_workout", "reading workout #{id}", id=str(wid)), read)
    if not isinstance(d, dict) or not d:
        msg = _m("garmin_library.not_on_garmin", "Workout #{id} isn't on Garmin.", id=str(wid))
        raise OpsError(404, msg, [issue("error", "request", None, "id", msg)])
    managed = GT._is_managed(d) or (row or {}).get("source") == "garmin_managed"
    out = _preview(wid, d, prefix, "garmin", None, "garmin_managed" if managed else None)
    if managed and row is not None and row.get("source") != "garmin_managed":
        _cache_update(folder, managed=[wid])
    with _lock:
        _details[key] = out
    return out


# ============================================================================= backups from the tab
def ids_range(folder: Path, ids: Iterable[int], today: dt.date) -> Tuple[dt.date, dt.date]:
    """The calendar range for these ids: today ± 1 year, reaching back to the oldest (and on to the latest) date the
    cache knows for them (D-W219)."""
    start, end = today - dt.timedelta(days=365), today + dt.timedelta(days=365)
    cache = load_cache(folder)
    if cache is not None:
        want = set(ids)
        dates = [d for w in cache["workouts"] if w["id"] in want for d in w["scheduled"]]
        rng = cache.get("calendar_range") or {}
        try:
            if rng.get("from"):
                start = min(start, dt.date.fromisoformat(rng["from"]))
            if rng.get("to"):
                end = max(end, dt.date.fromisoformat(rng["to"]))
        except ValueError:
            pass
        if dates:
            start = min(start, dt.date.fromisoformat(min(dates)))
            end = max(end, dt.date.fromisoformat(max(dates)))
    return start, end


def take_backup(folder: Path, prefix: str, today: dt.date, scope: str = "all", ids: Optional[List[int]] = None,
                start: Optional[dt.date] = None, end: Optional[dt.date] = None,
                out: Optional[Path] = None, *, tokens: Any = None) -> Dict[str, Any]:
    """A manual backup (reason "manual") of everything, the ALEX workouts or the given ids, into the data folder's
    garmin-backups/ or ``out``. Named by kind (D-W226): a backup of everything is a full one (kept like the daily
    ones: the 30 newest + the first-change one, D-W148, and it counts as the day's backup); ``-alex`` / ``-selected``
    are kept apart (their own 30 newest), so they never push out a full one."""
    if scope == "ids" and not ids:
        raise _bad(_m("garmin_library.pick_backup", "Pick the workouts to back up (ids)."), "ids")
    _check_ids(ids)
    asked = start is not None or end is not None
    wanted = GT._ids(ids) if scope == "ids" else None
    if wanted is not None:
        s0, e0 = ids_range(folder, wanted, today)
        start, end = start or s0, end or e0
    start = start or today - dt.timedelta(days=365)
    end = end or today + dt.timedelta(days=365)
    if asked:
        _check_range(start, end)                 # a range the request gave: at most 3 years
    elif end < start:
        raise _bad(GS.end_before_start(end, start), "calendar_to")
    target = Path(out) if out is not None else backups_dir(folder)
    with _operation(_m("garmin_library.step.backup", "Backing up your Garmin account…")):
        g = GS.client(tokens)
        try:
            with GS._quiet():
                path = GT.backup(g, target, prefix=prefix, start=start, end=end, sleep=GS._pause,
                                 progress=lambda m: GS._say(GS.backing_up(m)),
                                 ids=wanted, tag="alex" if scope == "alex" else None, reason="manual")
        except GT.BackupError as e:
            raise _backup_failed(e, _m("garmin_library.backup_failed_short", "The backup failed")) from None
    if out is None:
        GS._trim_backups(target, Path(path), _marker_name(folder))
    d = json.loads(Path(path).read_text(encoding="utf-8"))
    c = d.get("counts") or {}
    return {"path": str(path), "file": Path(path).name, "reason": "manual", "scope": scope,
            "counts": {"workouts": c.get("workouts", 0), "calendar_items": c.get("calendar_entries", 0),
                       "unreadable": c.get("unreadable", 0), **{k: v for k, v in (c.get("by_tag") or {}).items()}}}


# ============================================================================= dry runs (delete, restore)
@dataclass
class AccountRun:
    id: str
    action: str                     # delete | restore
    created: float
    folder: str
    prefix: str
    plan: Dict[str, Any]
    file: Optional[str] = None


def _keep_run(action: str, folder: Path, prefix: str, plan: Dict[str, Any], file: Optional[str] = None) -> AccountRun:
    rid = hashlib.sha1((action + str(folder) + json.dumps(plan.get("rows"), sort_keys=True, default=str)
                        + secrets.token_hex(8)).encode("utf-8")).hexdigest()[:20]
    run = AccountRun(rid, action, time.monotonic(), str(folder), prefix, plan, file)
    with _lock:
        _runs[rid] = run
        while len(_runs) > 8:
            _runs.popitem(last=False)
    return run


def _take_run(dry_run_id: str, action: str, folder: Path) -> AccountRun:
    with _lock:
        run = _runs.get(dry_run_id)
    if run is None or run.action != action or run.folder != str(folder) \
            or time.monotonic() - run.created > DRY_RUN_TTL_S:
        raise GS.error("stale", _m("garmin_library.preview_unknown", "Look at what will change again: this preview "
                                   "is unknown, expired, already used, or for another action or data folder."), 409)
    return run


def _drop_run(dry_run_id: str) -> None:
    with _lock:
        _runs.pop(dry_run_id, None)


def _drop_overlapping(run: AccountRun) -> None:
    """Once a run starts changing Garmin, the other unused previews it makes wrong are dropped (they answer 409
    stale, "look again"): every other restore preview of the same data folder after a restore; every other delete
    preview of the same data folder sharing an id after a delete."""
    ids = set(run.plan.get("delete_ids") or [])
    with _lock:
        for rid, other in list(_runs.items()):
            if rid == run.id or other.action != run.action or other.folder != run.folder:
                continue
            if run.action == "restore" or ids & set(other.plan.get("delete_ids") or []):
                del _runs[rid]


def covering_backup(folder: Path, rows: List[Dict[str, Any]], start: str, end: str) -> Optional[Dict[str, Any]]:
    """D-W219 (amended Nov 20, 2026): the newest full backup that already holds every workout of ``rows`` (the delete
    preview's rows to delete, read fresh from Garmin) as it is now: its full detail, the same updated date (both
    known), and the same calendar days: every day Garmin has in the preview's range ``start``..``end`` is inside the
    backup's range, and the backup has exactly those days there. None when there is no such backup."""
    if not rows or not backups_dir(folder).is_dir():
        return None
    idx = backup_index(folder)
    full = [e for e in idx.values() if e.get("scope") == "all" and GS._backup_kind(Path(e["path"])) == "full"]
    for e in sorted(full, key=lambda e: (e["created"], _same_second(e["file"]), e["file"]), reverse=True):
        bf, bt = e.get("calendar_from") or "", e.get("calendar_to") or ""

        def holds(r: Dict[str, Any]) -> bool:
            wid = r["id"]
            if wid not in e["ids"] or not r.get("updated") or e["updated"].get(wid) != r["updated"]:
                return False
            days = list(r.get("scheduled") or [])
            if any(not (bf <= d <= bt) for d in days):
                return False
            return sorted(d for d in e["dates"].get(wid, []) if start <= d <= end) == sorted(days)
        if all(holds(r) for r in rows):
            return {"file": e["file"], "created": e["created"], "path": e["path"]}
    return None


def delete_dry_run(folder: Path, ws: Optional[M.Workspace], today: dt.date, prefix: str, ids: List[int],
                   include_garmin_managed: Optional[List[int]] = None, *, tokens: Any = None) -> Dict[str, Any]:
    """re-read each id from Garmin (never the cache) and the calendar of those ids over the cache's range (or
    today ± 1 year) widened to their oldest known date. Nothing changes."""
    order = GT._ids(list(ids or []) + list(include_garmin_managed or []))
    if not order:
        raise _bad(_m("garmin_library.pick_delete", "Pick the workouts to delete (ids)."), "ids")
    _check_ids(order)
    start, end = ids_range(folder, order, today)
    linked = linked_counts(ws)
    with _operation(_m("garmin_library.step.read_delete", "Reading the workouts to delete…")):
        g = GS.client(tokens)
        plan = _reading(_m("garmin_library.doing.read_delete", "reading the workouts to delete"),
                        lambda: GT.delete_preview(
            g, ids, include_garmin_managed or [], prefix=prefix, start=start, end=end, today=today, sleep=GS._pause,
            progress=GS._say, linked=linked))
    backed = set().union(*[e["ids"] for e in backup_index(folder).values()]) if backups_dir(folder).is_dir() else set()
    for r in plan["rows"]:
        r["in_backup"] = r["id"] in backed
        _with_dates(r, today)
    _cache_update(folder, managed=[r["id"] for r in plan["rows"] if r["source"] == "garmin_managed"])
    cover = covering_backup(folder, [r for r in plan["rows"] if r["action"] == "delete"], plan["calendar_from"],
                            plan["calendar_to"])
    plan["covered_by"] = cover
    run = _keep_run("delete", folder, prefix, plan)
    c = plan["counts"]
    return {"dry_run_id": run.id, "rows": plan["rows"], "confirm_phrase": plan["confirm_phrase"],
            "to_delete": c["delete"], "skipped": c["skip"], "past_scheduled": c["past_scheduled"],
            "future_scheduled": c["future_scheduled"], "linked_sessions": c["linked_sessions"],
            "garmin_managed": c["garmin_managed"], "garmin_managed_deleted": c["garmin_managed_deleted"],
            "calendar_from": plan["calendar_from"], "calendar_to": plan["calendar_to"], "lines": plan["lines"],
            "nothing_to_do": c["delete"] == 0,
            "covered_by": {"file": cover["file"], "created": cover["created"]} if cover else None}


def _unlink_patches(ws: M.Workspace, deleted: Set[int], done: Counter) -> List[Any]:
    """D-W221: clear the ``garmin`` link of every session whose workout was deleted (the workspace as it is now)."""
    from alex.store import Patch
    patches = []
    for e in ws.calendar:
        if e.garmin is not None and e.garmin.workout_id in deleted:
            after = copy.deepcopy(e)
            after.garmin = None
            done["unlinked"] += 1
            patches.append(Patch(("calendar", e.id), None, M.to_dict(after)))
    return patches


def delete_execute(folder: Path, dry_run_id: str, confirm_phrase: Optional[str], today: dt.date,
                   check_writable: Optional[Callable[[], None]] = None,
                   save: Optional[Callable[[str, Callable[[M.Workspace], List[Any]]], None]] = None,
                   read_again: bool = False, *, tokens: Any = None, expect_account: Optional[str] = None,
                   who: str = "this athlete") -> Dict[str, Any]:
    """exactly the dry run's ids, once. 409 unknown / used / expired; 422 when the phrase is required and not
    typed exactly; ``check_writable`` (a plan open) refuses before any Garmin call. Then the backup of exactly those
    ids (failed: nothing deleted, the dry run stays valid), the deletes in order (stop at the first error or 429), and
    with a plan open one system change clearing the links of the deleted workouts (``save``, not undoable).
    When the preview found a full backup that already holds them unchanged (``covered_by``), the before-delete backup
    is copied from it (no Garmin reads) unless ``read_again``; an unreadable file falls back to reading Garmin."""
    with _operation(_m("garmin_library.step.deleting", "Deleting workouts on Garmin…")):
        run = _take_run(dry_run_id, "delete", folder)
        need = run.plan["confirm_phrase"]
        if need and confirm_phrase != need:                  # exactly the phrase, no trimming (D-W220)
            msg = _m("garmin_library.type_phrase", 'Type "{phrase}" exactly to delete {count} workouts.',
                     phrase=need, count=len(run.plan["delete_ids"]))
            raise OpsError(422, msg, [issue("error", "request", None, "confirm_phrase", msg)], {"confirm_phrase": need})
        if check_writable is not None:
            check_writable()
        if not run.plan["delete_ids"]:
            _drop_run(dry_run_id)
            return {"done": {"deleted": 0, "unlinked": 0}, "deleted": [], "not_deleted": [], "errors": [],
                    "errors_codes": [], "stopped": None, "backup_file": None, "backup_reason": None}
        g = GS.client(tokens)
        GS.check_account(g, expect_account, who)             # D-W248: before any Garmin change
        out = backups_dir(folder)
        copy_from = None
        cover = run.plan.get("covered_by")
        if cover and not read_again:
            try:
                copy_from = (_load_file(Path(cover["path"])), cover["file"])
            except (OSError, GT.BackupError):
                copy_from = None                      # gone or unreadable since the preview: read Garmin instead
        GS._say(_m("garmin_library.step.copying", "Copying these workouts from {file}…", file=cover["file"])
                if copy_from else _m("garmin_library.step.backup_these", "Backing up these workouts first…"))
        try:
            with GS._quiet():
                res = GT.delete_run(g, run.plan, out, prefix=run.prefix, sleep=GS._pause, today=today,
                                    progress=lambda m: GS._say(_m("garmin_library.step.backing_up_these",
                                                                  "Backing up these workouts first: {step}",
                                                                  step=m.strip())),
                                    step=GS._say, copy_from=copy_from)
        except GT.GoneError as e:                     # deleted on Garmin since the preview: look again (409)
            _drop_run(dry_run_id)
            raise GS.error("stale", messages.text_of(e), 409) from None
        except GT.BackupError as e:
            raise _backup_failed(e, _m("garmin_library.backup_failed_delete",
                                       "The backup of these workouts failed, so nothing was deleted")) from None
        finally:
            if "res" in locals():
                _drop_run(dry_run_id)
                _drop_overlapping(run)
        if res["stopped"] == "login_required":
            GS._clients.clear()
        GS._trim_backups(out, Path(res["backup_file"]), _marker_name(folder))
        done = Counter(deleted=len(res["deleted"]), unlinked=0)
        errors = list(res["errors"])
        deleted = set(res["deleted"])
        if deleted and save is not None:
            GS._say(_m("garmin_library.step.clear_links", "Clearing the links of the deleted workouts in your plan…"))
            try:
                save("Garmin delete", lambda ws_now: _unlink_patches(ws_now, deleted, done))
            except Exception as e:                    # Garmin changed: say so, never lose the report
                done["unlinked"] = 0
                errors.append(_m("garmin_library.unlink_failed", "The plan's links to the deleted workouts couldn't be "
                                 "cleared: {why}. The next push copes with them.", why=str(e)))
        _cache_update(folder, removed=deleted)
        with _lock:
            for wid in deleted:
                _details.pop((str(folder), wid), None)
        return {"done": dict(done), "deleted": res["deleted"], "not_deleted": res["not_deleted"], "errors": errors,
                "errors_codes": messages.codes(errors), "stopped": res["stopped"], "backup_file": res["backup_file"], "backup_reason": "before delete",
                "copied_from": copy_from[1] if copy_from else None}


def inspect(folder: Path, file: str, ws: Optional[M.Workspace], today: dt.date) -> Dict[str, Any]:
    """the table of a backup file (no Garmin call): source, dates, scheduled days in the file, and whether the
    account has it now (from the cache: same_id / same_content / same_name / same_name_unread / no; unknown without a
    cache). same_name only when every same-name workout's steps are known and differ; when some are not known
    (never backed up, not opened in the step preview) it is same_name_unread: the restore preview reads them."""
    path = resolve_backup(folder, file)
    try:
        data = _load_file(path)
    except GT.BackupError as e:
        raise _bad(messages.text_of(e), "file") from None
    prefix = (data.get("meta") or {}).get("prefix") or GT.DEFAULT_PREFIX
    managed = GT.calendar_managed(data)                 # the file's calendar marks it (old backups too, D-W226)
    cache = load_cache(folder)
    in_cache = {w["id"] for w in (cache or {}).get("workouts", [])}
    by_name: Dict[str, List[int]] = {}
    for w in (cache or {}).get("workouts", []):
        by_name.setdefault(w["name"], []).append(w["id"])
    linked = linked_counts(ws)
    dates: Dict[Any, List[str]] = {}
    for c in data.get("calendar") or []:
        dates.setdefault(c.get("workoutId"), []).append(str(c.get("date"))[:10])
    rows = []
    for w in data.get("workouts") or []:
        wid = w.get("id")
        if not isinstance(wid, int):
            continue
        lst, det = w.get("listing") or {}, w.get("detail") if isinstance(w.get("detail"), dict) else {}
        name = str(w.get("name") or det.get("workoutName") or "")
        if cache is None:
            now = "unknown"
        elif wid in in_cache:
            now = "same_id"
        elif by_name.get(name):
            mine = GT.norm_steps(det) if det else None
            known = [_known_steps(folder, aid) for aid in by_name[name]]
            if mine is not None and any(s == mine for s in known):
                now = "same_content"
            elif mine is None or any(s is None for s in known):
                now = "same_name_unread"
            else:
                now = "same_name"
        else:
            now = "no"
        source = GT.backup_tag(w, prefix, managed)
        r = {"id": wid, "name": name, "source": source,
             "created": GT.stamp(lst.get("createdDate") or det.get("createdDate")),
             "updated": GT.stamp(lst.get("updatedDate") or det.get("updatedDate")),
             "scheduled": sorted(dates.get(wid, [])), "in_backup": True, "linked_sessions": int(linked.get(wid, 0)),
             "in_account_now": now, "restorable": bool(det.get("workoutSegments")) and source != "garmin_managed"}
        rows.append(_with_dates(r, today))
    rows.sort(key=lambda r: (str(r["name"]).casefold(), r["id"] or 0))
    rng = data.get("calendar_range") or {}
    return {"rows": rows, "total": len(rows), "page": 1, "page_size": max(len(rows), 1), "pages": 1,
            "refreshed_at": (cache or {}).get("refreshed_at"), "file": path.name,
            "created": GT.stamp(data.get("created")), "reason": (data.get("meta") or {}).get("reason"),
            "calendar_from": rng.get("from"), "calendar_to": rng.get("to"), "prefix": prefix}


def _known_steps(folder: Path, wid: int) -> Optional[List[Dict[str, Any]]]:
    """Steps of an account workout known without calling Garmin: the step preview's memory, else a backup."""
    with _lock:
        held = _details.get((str(folder), wid))
    if held is not None:
        return held["steps"]
    cache = load_cache(folder)
    row = next((w for w in (cache or {}).get("workouts", []) if w["id"] == wid), None)
    found = _from_backups(folder, wid, (row or {}).get("updated"))
    return GT.norm_steps(found[0]["detail"]) if found else None


def restore_dry_run(folder: Path, file: str, ids: List[int], reschedule: str, today: dt.date, *,
                    tokens: Any = None) -> Dict[str, Any]:
    """what restoring these ids from the file would do (``DryRunResult`` with action "restore")."""
    if not ids:
        raise _bad(_m("garmin_library.pick_restore", "Pick the workouts to restore (ids)."), "ids")
    _check_ids(ids)
    path = resolve_backup(folder, file)
    try:
        data = GT.load(path)
    except GT.BackupError as e:
        raise _bad(str(e), "file") from None
    with _operation(_m("garmin_library.step.read_account", "Reading your Garmin account…")):
        g = GS.client(tokens)
        try:
            plan = _reading(_m("garmin_library.doing.read_compare", "reading the workouts to compare"),
                        lambda: GT.restore_preview(
                g, data, ids, reschedule, today=today, sleep=GS._pause, progress=GS._say))
        except GT.ToolError as e:
            raise _bad(str(e), "ids") from None
    prefix = (data.get("meta") or {}).get("prefix") or GT.DEFAULT_PREFIX
    run = _keep_run("restore", folder, prefix, plan, path.name)
    return {"dry_run_id": run.id, "action": "restore", "rows": plan["rows"], "counts": plan["counts"],
            "backup_first": False, "lines": plan["lines"], "from": None, "to": None,
            "nothing_to_do": not plan["uploads"] and not plan["schedules"], "file": path.name, "reschedule": reschedule}


def restore_execute(folder: Path, dry_run_id: str, now: dt.datetime, *, tokens: Any = None,
                    expect_account: Optional[str] = None, who: str = "this athlete") -> Dict[str, Any]:
    """The uploads, then the schedules on the new ids (or the account's), stopping at the first error. No backup first and
    nothing written to the plan (a restored ALEX workout is found by name at the next push, D-W161). D-W248: refused (409)
    when the login isn't the Garmin account the open plan was sent to."""
    with _operation(_m("garmin_library.step.restoring", "Restoring workouts on Garmin…")):
        run = _take_run(dry_run_id, "restore", folder)
        g = GS.client(tokens)
        GS.check_account(g, expect_account, who)
        _drop_run(dry_run_id)
        _drop_overlapping(run)          # another restore preview of this folder could upload the same workouts again
        with GS._quiet():
            res = GT.restore_run(g, run.plan, sleep=GS._pause, step=GS._say)
        if res["stopped"] == "login_required":
            GS._clients.clear()
    there = run.plan["on_account"]
    ok = [s for s in run.plan["schedules"] if s[0] in res["id_map"] or s[0] in there][:res["done"]["scheduled"]]
    stamp_now = now.isoformat(timespec="seconds")[:19]
    added = []
    for u in run.plan["uploads"]:
        new = res["id_map"].get(u["old_id"])
        if new is None:
            continue
        added.append({"id": new, "name": u["name"], "source": GT.tag_for(u["name"], run.prefix, u["payload"]),
                      "created": stamp_now, "updated": stamp_now, "sport": None,
                      "scheduled": sorted(d for old, d in ok if old == u["old_id"])})
    _cache_update(folder, added=added, scheduled=[(there[old], d) for old, d in ok if old in there])
    return {"done": res["done"], "errors": res["errors"], "errors_codes": messages.codes(res["errors"]),
            "stopped": res["stopped"], "id_map": {str(k): v for k, v in res["id_map"].items()}, "created": list(res["id_map"].values()),
            "not_restored": [u["old_id"] for u in run.plan["uploads"] if u["old_id"] not in res["id_map"]],
            "backup_file": None, "backup_reason": None}
