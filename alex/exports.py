"""The two export files of a workspace: ``garmin_workouts.json`` and ``plan.ics`` (docs/architecture.md#the-api, WP4).

Pure: text and dicts only, no I/O and no clock (the caller passes ``generated`` / ``stamp``; the API sends the files as
downloads, the post-change hook writes ``plan.ics`` to the data folder). They are the files ``plan.py export`` wrote
from the workbook: for the private plan they equal the goldens in ``tests/golden/`` (``generated`` and ``DTSTAMP``
aside).

Every unfrozen calendar entry is built by the engine; a day that can't be built is a problem and the export is refused
(``ExportError``, its ``problems`` name each day). A frozen past day (QoL-1) is rendered from its ``frozen_snapshot``,
never from the current library (D-W69, ``alex.freeze.frozen_view``): it keeps its name, summary and description even
when its workout was edited or deleted since. In ``garmin_workouts.json`` every day is in the ``schedule``; a frozen
day whose name another version holds (D-W11: past and future days may hold two versions of one name) is scheduled
under that name while the file keeps the version of the unfrozen day (or of the first frozen one) under it. Likewise a
day after a pace change (QoL-16, D-W285) whose name an earlier pace period holds in another version is scheduled under
that name, the file keeping the earlier version (the file has one workout per name). The real push from the app keeps
both versions on Garmin (``garmin_sync.build_local``); the file only lists those days under ``warnings`` (fix pack 2,
m10: kept on purpose). A frozen day without a snapshot is built like any day, and left out when it can't be.
"""
from __future__ import annotations

import datetime as dt
from typing import Any, Dict, List, Optional, Sequence, Tuple

from alex import model as M
from alex.engine import Engine, EngineError, names_kept
from alex.freeze import frozen_view, plan_only
from alex.ics import build_ics
from alex.ops import week_texts_cheap
from alex.profile import pending_changes
from alex.messages import msg as _m          # QoL-17: coded messages (language-and-units.md#api-messages)
from alex.messages import text_of
from alex import multisport as MS
from alex import multisport_garmin as MG
from alex.sports import get_sport
from alex.util import session_key


class ExportError(ValueError):
    """The workspace can't be exported; ``problems`` lists why, one line per day."""

    def __init__(self, problems: List[str]):
        super().__init__("; ".join(problems[:3]) + (f" (+{len(problems) - 3} more)" if len(problems) > 3 else ""))
        self.problems = problems


Rendered = Tuple[Any, Dict[str, Any], str, bool]          # (day-like, payload, version, frozen)


def stops_the_rest(entry: M.CalendarEntry) -> bool:
    """Whether a session that can't be built stops the whole push or export (``SportModule.stops_the_rest``)."""
    try:
        return get_sport(entry.sport).stops_the_rest()
    except KeyError:
        return True


def rendered_days(ws: M.Workspace, engine: Optional[Engine] = None, start: Optional[dt.date] = None,
                  end: Optional[dt.date] = None, left_out: Optional[List[Tuple[M.CalendarEntry, str]]] = None
                  ) -> List[Rendered]:
    """Every calendar entry, by date (only ``start`` .. ``end`` inclusive when given): frozen days from their snapshot,
    the others built by the engine (summary set). Raises ``ExportError`` for unfrozen days that can't be built, but for
    a sport that never stops the others and a session that stays in the app (``freeze.plan_only``, or a leg of a multisport
    session that does): such a day is left out, and listed in ``left_out`` with the reason."""
    engine = engine or Engine(ws)
    out: List[Rendered] = []
    problems: List[str] = []
    in_app = {e.id for legs in MS.legs_by_id(ws.calendar).values()        # a multisport session that stays in the app, whole
              if MS.stays_in_app(legs[0].multi, [plan_only(e, engine.workouts) for e in legs]) for e in legs}
    lo, hi = start.isoformat() if start else None, end.isoformat() if end else None
    for e in sorted(ws.calendar, key=session_key):          # a day's sessions in slot order (D-W190)
        if (lo and e.date < lo) or (hi and e.date > hi):
            continue
        fv = frozen_view(engine, e) if e.frozen else None
        if fv is not None:
            out.append((fv, fv.payload, fv.version, True))
            continue
        try:
            day = engine.resolve_day(e)
            payload, version, _ = engine.payload(day)
        except EngineError as err:
            if not e.frozen and stops_the_rest(e) and not plan_only(e, engine.workouts) and e.id not in in_app:
                problems.append(_m("exports.day_error", "{date}: {error}", date=e.date, error=text_of(err)))
            elif not e.frozen and left_out is not None:
                left_out.append((e, text_of(err)))
            continue
        out.append((day, payload, version, bool(e.frozen)))
    if problems:
        raise ExportError(problems)
    return out


def by_name_right(rendered: Sequence[Rendered]) -> List[Rendered]:
    """The days by date, those of a sport that never stops the others last: the order in which a name's versions are
    met. Which of two workouts of one name is sent: ``engine.names_kept``."""
    return sorted(rendered, key=lambda r: not r[0].sport.stops_the_rest())


def _with_wholes(ws: M.Workspace, rendered: List[Rendered], library: Dict[str, M.Workout]) -> List[Rendered]:
    """The days with the legs of each multisport session as the one workout sent (none when nothing of it goes)."""
    if all(r[0].entry.multi is None for r in rendered):
        return rendered
    out = [r for r in rendered if r[0].entry.multi is None]
    for w in MG.wholes(ws, {r[0].entry.id: r[:3] for r in rendered}, {}, lambda e: plan_only(e, library),
                       lambda d: d.sport.garmin_blocker(d)):
        if w.day is not None:
            out.append((w.day, w.payload, w.version, w.legs[0].frozen))
    return sorted(out, key=lambda r: session_key(r[0].entry))


def garmin_export(ws: M.Workspace, generated: dt.datetime) -> Dict[str, Any]:
    """``garmin_workouts.json``: ``{plan, prefix, generated, workouts: {name: payload}, schedule: [{date, workout}]}``,
    plus ``warnings: [{date, workout, pace_change, message}]`` only when a day after a planned pace change is scheduled
    under a name whose version in the file has another pace period's paces (QoL-16, D-W285). A session its sport can't
    send to Garmin (``SportModule.garmin_blocker``) isn't in the file, nor one whose name another workout has when its
    sport doesn't stop the others for it (``stops_the_rest``), nor one that stays in the app (``freeze.plan_only``). A
    multisport session is there once, as the one workout it is (``multisport_garmin``)."""
    library = {w.id: w for w in ws.workouts}
    workouts: Dict[str, Tuple[Dict[str, Any], str, bool]] = {}
    schedule: List[Dict[str, str]] = []
    problems: List[str] = []
    warnings: List[Dict[str, Any]] = []
    changes = pending_changes(ws.profile)
    rendered = _with_wholes(ws, rendered_days(ws), library)
    days = [r for r in by_name_right(rendered) if not plan_only(r[0].entry, library)
            and (r[3] or not r[0].sport.garmin_blocker(r[0]))]
    periods = names_kept((d, version) for d, _p, version, frozen in days if not frozen)      # QoL-16: by pace period
    for d, payload, version, frozen in days:
        held = workouts.get(d.name)
        if not frozen:
            if periods[(d.name, d.period)] != version:
                if not d.sport.stops_the_rest():
                    continue
                problems.append(_m("exports.same_name", "{date}: Two different workouts are both named '{name}'. "
                                   "Make the name patterns unique.", date=str(d.date), name=d.name))
                continue
        if held is not None and held[1] != version:
            # another version of a name a day already holds: a frozen day (D-W11), or a day after a pace change
            # (QoL-16, D-W285): scheduled under the name, the file keeps the version it holds
            if frozen or not held[2]:
                schedule.append({"date": d.date.isoformat(), "workout": d.name})
                if not frozen and 0 < d.period <= len(changes):
                    since = changes[d.period - 1].from_
                    warnings.append({"date": d.date.isoformat(), "workout": d.name, "pace_change": since,
                                     "message": f"Planned pace change from {since}: this file holds '{d.name}' with "
                                                "the earlier paces, so this day would get them. A push from the app "
                                                "sends both versions."})
                continue
        workouts[d.name] = (payload, version, frozen)
        schedule.append({"date": d.date.isoformat(), "workout": d.name})
    if problems:
        raise ExportError(problems)
    schedule.sort(key=lambda r: r["date"])
    out = {"plan": ws.settings.workspace_name, "prefix": ws.settings.garmin_prefix,
           "generated": generated.replace(microsecond=0).isoformat(),
           "workouts": {n: p for n, (p, _v, _f) in workouts.items()}, "schedule": schedule}
    if warnings:
        out["warnings"] = warnings
    return out


def ics_stamp(now_utc: dt.datetime) -> str:
    """The .ics DTSTAMP text for a UTC time (the caller reads the clock)."""
    return now_utc.strftime("%Y%m%dT%H%M%SZ")


def week_note_events(ws: M.Workspace, start: Optional[dt.date] = None,
                     end: Optional[dt.date] = None) -> List[Tuple[dt.date, Optional[str], Optional[str], str]]:
    """The weeks that have a note (QoL-19), ``(monday, label, phase, note)`` by date; with a range, the weeks that
    overlap it (a week whose Monday is before ``start`` still counts when its Sunday isn't)."""
    out = []
    for monday, t in sorted(week_texts_cheap(ws).items()):
        if not t["note"]:
            continue
        if (end and monday > end) or (start and monday + dt.timedelta(days=6) < start):
            continue
        out.append((monday, t["label"], t["phase"], t["note"]))
    return out


def ics_text(ws: M.Workspace, stamp: str, start: Optional[dt.date] = None, end: Optional[dt.date] = None) -> str:
    """``plan.ics`` (one event per session, one for all the legs of a multisport session, timed by
    ``settings.event_times``, QoL-21; ``stamp`` is the DTSTAMP, see ``ics_stamp``). ``start`` / ``end`` (inclusive, either may be None) limit it to a date range; only the days in it
    must build (D-W169)."""
    days = [d for d, _p, _v, _f in rendered_days(ws, start=start, end=end)]
    s = ws.settings
    return build_ics(s.workspace_name, s.garmin_tag, s.garmin_prefix, days,
                     {p.key: p for p in ws.strength_phases}, stamp=stamp, weeks=week_note_events(ws, start, end),
                     event_times=s.event_times)
