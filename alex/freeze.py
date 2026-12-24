"""Frozen past days (QoL-1, docs/architecture.md#frozen-past-days): the snapshot a past entry keeps, the freeze pass,
and how a frozen day is rendered from its snapshot.

Pure (no I/O, no clock): the caller passes today's date and the time; ``alex/store.py`` saves the result through
``apply_change(origin="system")``. Used by the app's freeze pass (WP4; the legacy import of WP2 too) and the calendar writes
that put a day on a past date (D-W71).

Rendering (D-W69): a frozen day is shown from its ``frozen_snapshot`` (name, km, summary, description, calendar type,
time estimate, quality flag, lines, normalised steps), never from the current library. Only when the current definitions
still build exactly the snapshot's Garmin workout (same version hash: the hash is the sha1 of the whole payload) is the
engine's payload used, because it is the same workout at full precision; otherwise the payload is rebuilt from the
snapshot's steps by the sport module. A frozen day whose workout was deleted still renders.
"""
from __future__ import annotations

import copy
import datetime as dt
from dataclasses import dataclass
from typing import Any, Dict, Iterable, List, Mapping, Optional

from alex import model as M
from alex.engine import Day, Engine, EngineError
from alex.profile import fold
from alex.sports import counts_km, get_sport
from alex.util import parse_hmm


def local_timestamp(now: dt.datetime) -> str:
    """D-W12: local wall-clock ISO 8601 without offset, to the second."""
    return now.replace(microsecond=0, tzinfo=None).isoformat(timespec="seconds")


def sent_snapshot(ws: M.Workspace, entry: M.CalendarEntry) -> Optional[M.PushedSnapshot]:
    """What the watch had for the session, when that is what it was (None: never sent, or ``corrected`` after Unfreeze). A
    session that was given another sport since is no longer what was sent: None too (known by the type kept at the push)."""
    snap = entry.garmin.pushed_snapshot if entry.garmin is not None and not entry.corrected else None
    if snap is None or not (snap.name or snap.steps):
        return None
    sport = next((t.sport for t in ws.types if t.key == snap.type), None) if snap.type else None
    return None if sport is not None and sport != entry.sport else snap


#: What a session is (the rest is where it stands, notes, and what the app keeps): a change of these corrects a past day.
CONTENT = ("sport", "workout", "km", "duration", "overrides", "removed", "added", "local_blocks", "halfway", "custom_steps")


def corrected(before: Mapping[str, Any], after: Mapping[str, Any], today: Optional[dt.date]) -> bool:
    """Whether a session (the file's form) is a past day the user corrected once a user change made it ``after``: its
    ``CONTENT`` changed while it was unfrozen, or had before (D-W535). Only a past day that was sent: every other one
    freezes as it is anyway. A day that isn't past any more is an ordinary one."""
    if today is None or not before.get("garmin") or max(str(before.get("date")), str(after.get("date"))) >= today.isoformat():
        return False
    return bool(before.get("corrected")) or (
        not before.get("frozen") and any(before.get(k) != after.get(k) for k in CONTENT))


def snapshot(engine: Engine, entry: M.CalendarEntry, now: dt.datetime) -> M.FrozenSnapshot:
    """What the day is now: its pushed snapshot when it has one (that is what the watch had: its name, steps, km and
    ``WORDS``, also when the session was edited since, but not when it was ``corrected`` after Unfreeze), else what the
    engine resolves with the current library and the profile of the day's date (QoL-16: a pace change dated after it
    doesn't reach it). Raises ``EngineError`` for a day that can't be built."""
    sent = sent_snapshot(engine.ws, entry)
    if sent is not None and sent.name:
        snap = M.FrozenSnapshot(frozen_at=local_timestamp(now), name=sent.name, km=entry.km or 0.0,
                                hash=entry.garmin.pushed_hash, steps=copy.deepcopy(sent.steps),
                                extras=copy.deepcopy(sent.extras))
        return _with_pushed_words(engine, entry, snap, sent)
    day = engine.resolve_day(entry)
    payload, version, summary = engine.payload(day)
    return M.FrozenSnapshot(frozen_at=local_timestamp(now), name=day.name, km=entry.km or 0.0, hash=version,
                            summary=summary, description=day.description, type=day.type_key or None,
                            duration_s=float(payload.get("estimatedDurationInSecs") or 0),
                            quality=engine.is_quality(day.type_key),
                            steps=day.sport.normalise_garmin_steps(payload),
                            est_km=None if entry.km else _est_km(engine, day),
                            extras=copy.deepcopy(day.sport.garmin_workout_extras(day)) or None,
                            lines=day.sport.event_lines(day))


#: What a day is beside its steps, which don't give it back: kept at the push and when the day freezes.
WORDS = ("summary", "description", "type", "duration_s", "quality", "est_km", "lines")


def pushed_words(engine: Engine, day: Day) -> Dict[str, Any]:
    """``WORDS`` of a day the engine built (``Engine.payload`` called), for its ``PushedSnapshot``: a change made between
    the push and the day (a pace, a zone, the workout) can't lose them. ``est_km`` is the day's km here, its own or the
    estimated one: a pushed snapshot has no other km."""
    return {"summary": day.summary, "description": day.description, "type": day.type_key or None,
            "duration_s": float(day.duration_s or 0), "quality": engine.is_quality(day.type_key),
            "est_km": day.entry.km or _est_km(engine, day), "lines": day.sport.event_lines(day)}


def _words_of(engine: Engine, entry: M.CalendarEntry, version: str) -> Optional[Dict[str, Any]]:
    """``pushed_words`` of the session as it is, while that still builds ``version``; else None."""
    try:
        day = engine.resolve_day(entry)
        return pushed_words(engine, day) if engine.payload(day)[1] == version else None
    except EngineError:
        return None


def _with_pushed_words(engine: Engine, entry: M.CalendarEntry, snap: M.FrozenSnapshot,
                       sent: M.PushedSnapshot) -> M.FrozenSnapshot:
    """A pushed day also keeps ``WORDS``: today's while the library still builds what was pushed, else those of the push
    (none in a link made before they were kept)."""
    words = _words_of(engine, entry, snap.hash) or {k: copy.deepcopy(getattr(sent, k)) for k in WORDS}
    km = words.pop("est_km")
    for k, v in words.items():
        setattr(snap, k, v)
    if entry.km:                          # sized by km: the watch's, not the one typed since
        snap.km = km or snap.km
    else:
        snap.est_km = km
    return snap


def complete_words(ws: M.Workspace, engine: Engine) -> List[str]:
    """Fills in, in ``ws``, the ``WORDS`` that a session pushed or frozen by an older version of the app lacks, while the
    library still builds what was sent: the next change of a pace or a workout can't lose them any more. Returns the ids
    of the sessions completed. The others stay as they are (nothing says what they were)."""
    done = []
    for e in ws.calendar:
        link = e.garmin.pushed_snapshot if e.garmin is not None else None
        parts = []
        if link is not None and link.name and (link.duration_s is None or (link.est_km is None and e.km)):
            parts.append((link, e.garmin.pushed_hash))
        if e.frozen and e.frozen_snapshot is not None and None in (
                e.frozen_snapshot.type, e.frozen_snapshot.duration_s, e.frozen_snapshot.quality):
            parts.append((e.frozen_snapshot, e.frozen_snapshot.hash))
        changed = False
        for part, version in parts:
            words = _words_of(engine, e, version)
            if words is None:
                continue
            if part is e.frozen_snapshot and e.km:
                words.pop("est_km")
            for k, v in words.items():
                if getattr(part, k) is None and v is not None:
                    setattr(part, k, copy.deepcopy(v))
                    changed = True
        if changed:
            done.append(e.id)
    return done


def _est_km(engine: Engine, day: Day) -> Optional[float]:
    """The estimated km of a day that isn't sized by km (None when its sport estimates none)."""
    return round(engine.totals(day).km, max(3, day.sport.distance_decimals())) or None


def plan_only(entry: M.CalendarEntry, workouts: Mapping[str, M.Workout]) -> bool:
    """Whether a session stays in the app: Garmin has nothing for its workout (``SportModule.plan_only``; ``workouts``: the
    library by id). A past day that was sent did go there, whatever its workout is now."""
    workout = workouts.get(entry.workout)
    if workout is None or (entry.frozen and entry.garmin is not None):
        return False
    try:
        return get_sport(entry.sport).plan_only(workout)
    except KeyError:
        return False


def freeze(engine: Engine, entry: M.CalendarEntry, now: dt.datetime) -> M.CalendarEntry:
    """A frozen copy of ``entry``."""
    out = copy.deepcopy(entry)
    out.frozen_snapshot = snapshot(engine, entry, now)
    out.frozen = True
    return out


def freeze_patches(ws: M.Workspace, today: dt.date, now: dt.datetime, engine: Optional[Engine] = None,
                   only: Optional[Iterable[str]] = None) -> List[Dict[str, Any]]:
    """The freeze pass as change patches (for ``Store.apply_change(origin="system")``): every entry dated before
    ``today`` that isn't frozen yet (``only``: just the entries with these ids). An entry the engine can't build is
    left unfrozen (validation reports it)."""
    engine = engine or Engine(ws)
    wanted = None if only is None else set(only)
    patches = []
    for e in ws.calendar:
        if e.frozen or dt.date.fromisoformat(e.date) >= today or (wanted is not None and e.id not in wanted):
            continue
        try:
            after = freeze(engine, e, now)
        except EngineError:               # keep the day editable; validation reports it
            continue
        patches.append({"path": ["calendar", e.id], "after": M.to_dict(after)})
    return patches


def pass_patches(ws: M.Workspace, today: dt.date, now: dt.datetime) -> List[Dict[str, Any]]:
    """The freeze pass of the app: the days of an older version completed (``complete_words``: before a pace change takes
    effect), then ``freeze_patches``. ``ws`` is the caller's own copy: it is changed."""
    engine = Engine(ws)
    completed = complete_words(ws, engine)
    patches = freeze_patches(ws, today, now, engine)
    frozen = {p["path"][1] for p in patches}
    entries = {e.id: e for e in ws.calendar}
    return patches + [{"path": ["calendar", i], "after": M.to_dict(entries[i])} for i in completed if i not in frozen]


def fold_patches(ws: M.Workspace, today: dt.date) -> List[Dict[str, Any]]:
    """QoL-16's fold (D-W283) as a change patch: every pace change dated ``today`` or earlier that isn't applied is
    copied into the profile and marked ``applied``. The freeze pass applies it with its freeze patches, which are
    computed first (each past day with the profile of its date, ``Engine``), in one system change."""
    folded = fold(ws.profile, today)
    return [] if folded is None else [{"path": ["profile"], "after": M.to_dict(folded)}]


# ----------------------------------------------------------------------------- rendering a frozen day (D-W69)
@dataclass
class FrozenDay:
    """A frozen calendar entry as exports and weekly totals see it (the attributes ``alex.ics.build_ics`` reads, like
    ``alex.engine.Day``). ``day`` is the engine's day when the current definitions still give the snapshot's workout
    (same hash), else None."""
    entry: M.CalendarEntry
    sport: Any
    date: dt.date
    name: str
    description: str
    summary: str
    km: float
    type_key: Optional[str]
    duration_s: float
    quality: bool
    version: str
    payload: Dict[str, Any]
    day: Optional[Day] = None
    est_km: float = 0.0                 # the estimated km of a day not sized by km
    lines: Optional[List[str]] = None   # the day one line per line, None when only ``day`` or ``summary`` has it


def _seconds(engine: Engine, entry: M.CalendarEntry, sport: Any, snap: M.FrozenSnapshot) -> Optional[float]:
    """The time of a day whose snapshot has none: the session's typed one, else what the sport estimates from the
    steps. None for a sport sized by distance."""
    if counts_km(entry.sport):
        return None
    try:
        typed = parse_hmm(entry.duration)
    except ValueError:
        typed = None
    return typed or sport.seconds_from_norm(snap.steps, engine.profile)


def frozen_view(engine: Engine, entry: M.CalendarEntry) -> Optional[FrozenDay]:
    """The frozen ``entry`` rendered from its snapshot (None when it has none: the caller then builds it as usual)."""
    snap = entry.frozen_snapshot
    if not entry.frozen or snap is None:
        return None
    try:
        sport = get_sport(entry.sport)
    except KeyError:
        return None
    day: Optional[Day] = None
    now: Optional[Day] = None                 # the session as the library has it today
    payload: Optional[Dict[str, Any]] = None
    try:
        d = now = engine.resolve_day(entry)
        p, version, _ = engine.payload(d)
        if version == snap.hash and d.name == snap.name:
            day, payload = d, p
    except EngineError:
        pass
    lines, seconds = snap.lines, snap.duration_s
    if payload is None:
        if seconds is None:
            seconds = _seconds(engine, entry, sport, snap)
        if seconds is None and now is not None:
            seconds = now.duration_s
        if lines is None and snap.summary is None:
            lines = sport.lines_from_norm(engine.ws, snap.steps, snap.extras)
        payload = sport.payload_from_norm(snap.name, snap.description or "", snap.steps, seconds or 0,
                                          engine.settings.garmin_tag, snap.hash, extras=snap.extras)
    # a day frozen before the type was kept, that the library builds otherwise by now: today's stands for it
    type_key = snap.type if snap.type is not None else (now.type_key if now else None)
    return FrozenDay(
        entry=entry, sport=sport, date=dt.date.fromisoformat(entry.date), name=snap.name,
        description=snap.description if snap.description is not None else (day.description if day else ""),
        summary=snap.summary if snap.summary is not None else (day.summary or "" if day else ""),
        km=float(snap.km or 0.0),
        type_key=type_key,
        duration_s=float(seconds if seconds is not None else (payload.get("estimatedDurationInSecs") or 0)),
        quality=bool(snap.quality) if snap.quality is not None else engine.is_quality(type_key),
        version=snap.hash, payload=payload, day=day, est_km=float(snap.est_km or 0.0),
        lines=lines)
