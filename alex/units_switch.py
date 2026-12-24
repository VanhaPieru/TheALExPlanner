"""Switching a workspace between kilometres and miles (QoL-15, ``docs/language-and-units.md#units``, D-W258).

``POST /api/settings/units`` calls :func:`switch`: with ``apply: false`` it answers a preview, with ``apply: true`` the
route writes the patches as **one undoable change** (settings and workouts together, the usual lock and etag).

The switch writes ``settings.units`` and, when ticked:

1. *round fill values*: fill rounding, fill minimum and progression stage become round values in the new unit
   (0.5 / 1.5 / 3 km <-> 0.25 / 1 / 2 mi; any other value goes to the nearest step of the new unit). Stored in km as
   always (0.25 mi = 0.402 km). Default pace and tolerance need no change: they convert exactly.
2. *show the new unit in Garmin names*: the name patterns that end exactly in `` · {km} km`` become `` · {dist}``
   (D-W254; in metric ``{dist}`` is exactly ``{km} km``, so the rewrite changes no metric name).

The preview counts the future sessions whose Garmin workout (name or content) changes with the switch and how many of
them are on Garmin already: they go at the next push (D-W256). Past and frozen sessions keep their snapshot.

Pure apart from building the engine twice (no I/O).
"""
from __future__ import annotations

import copy
from typing import Any, Dict, List, Optional, Tuple

from alex import model as M
from alex.engine import Engine, EngineError
from alex.messages import msg as _m          # QoL-17: coded messages (language-and-units.md#api-messages)
from alex.units import IMPERIAL_SYSTEM, METRIC_SYSTEM, MI_KM, SYSTEMS, km_from_mi

#: The name pattern ending a switch offers to rewrite, and what it becomes.
KM_SUFFIX, DIST_SUFFIX = " · {km} km", " · {dist}"
#: The fill settings and their round steps in each unit (in that unit).
FILL_FIELDS = ("fill_round_km", "fill_min_km", "progression_stage_km")
STEPS = {METRIC_SYSTEM: {"fill_round_km": 0.5, "fill_min_km": 0.5, "progression_stage_km": 0.5},
         IMPERIAL_SYSTEM: {"fill_round_km": 0.25, "fill_min_km": 0.5, "progression_stage_km": 0.5}}


def round_fill(field: str, km: float, to: str) -> float:
    """A fill setting as the nearest round value of unit ``to``, stored in km (0.5 km -> 0.25 mi = 0.402 km,
    1.5 km -> 1 mi, 3 km -> 2 mi; back 0.402 -> 0.5, 1.609 -> 1.5, 3.219 -> 3). A fill minimum of 0 stays 0; the other
    two never go below one step."""
    step = STEPS[to][field]
    value = km / MI_KM if to == IMPERIAL_SYSTEM else km
    n = round(value / step)
    if field != "fill_min_km" or value > 0:
        n = max(1, n)
    rounded = n * step
    return km_from_mi(rounded) if to == IMPERIAL_SYSTEM else round(rounded, 3)


def rewritten_pattern(pattern: str) -> Optional[str]:
    """The pattern with its trailing `` · {km} km`` as `` · {dist}``, or None when it doesn't end that way."""
    if pattern.endswith(KM_SUFFIX):
        return pattern[: -len(KM_SUFFIX)] + DIST_SUFFIX
    return None


def _fingerprint(engine: Engine, entry: M.CalendarEntry) -> Tuple[str, str]:
    try:
        day = engine.resolve_day(entry)
        _, version, _ = engine.payload(day)
        return day.name, version
    except EngineError as e:
        return "", f"error: {e}"


def switch(ws: M.Workspace, units: str, round_fills: bool = True, rewrite_patterns: bool = True
           ) -> Tuple[Dict[str, Any], M.Workspace, List[M.Workout]]:
    """The preview of switching ``ws`` to ``units``, the switched workspace and the workouts the switch rewrites.
    Raises ``ValueError`` for an unknown units value."""
    if units not in SYSTEMS:
        raise ValueError(_m("units_switch.unknown", "units must be one of {units}", units=', '.join(SYSTEMS)))
    ws2 = copy.deepcopy(ws)
    s = ws2.settings
    s.units = units
    fills: Dict[str, List[float]] = {}
    if round_fills:
        for f in FILL_FIELDS:
            before = getattr(ws.settings, f)
            after = round_fill(f, float(before), units) if isinstance(before, (int, float)) else before
            if after != before:
                fills[f] = [before, after]
                setattr(s, f, after)
    patterns: List[Dict[str, Any]] = []
    rewritten: List[M.Workout] = []
    for w in ws2.workouts:
        new = rewritten_pattern(w.name_pattern or "")
        if new is None:
            continue
        patterns.append({"id": w.id, "name": w.name, "before": w.name_pattern, "after": new})
        if rewrite_patterns:
            w.name_pattern = new
            rewritten.append(w)
    before_engine, after_engine = Engine(ws), Engine(ws2)
    changed = [e for e in sorted(ws.calendar, key=lambda x: (x.date, x.id))
               if not e.frozen and _fingerprint(before_engine, e) != _fingerprint(after_engine, e)]
    preview = {"units": units, "current": ws.settings.units, "future_days": len(changed),
               "on_garmin": sum(1 for e in changed if e.garmin is not None),
               "patterns": patterns, "fills": fills}
    return preview, ws2, rewritten
