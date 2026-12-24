"""The new workout template (QoL-20, ``docs/data-model.md#workouts-and-sets``, D-W288..D-W290).

*New workout* starts from ``settings.new_workout.<sport>`` when the athlete saved one, else from the sport module's
built-in (``SportModule.new_workout_default()``). Only *New workout* uses it (D-W289).

A template is not a session, so a set, zone or type it uses may be deleted later: nothing blocks the delete; the
validator warns (``alex.validate``, kind ``settings``), where-used lists the template, and :func:`start_draft` leaves
the missing reference out and says what it left out. Pure: no I/O, no import of ``alex.ops`` or ``alex.api``.
"""
from __future__ import annotations

import copy
from collections import Counter
from typing import Any, Dict, List, Optional, Sequence, Set as PySet, Tuple

from alex import model as M
from alex.engine import iter_blocks, zones_of
from alex.profile import type_order
from alex.sports import get_sport

#: The id and name the validator gives a template when it checks it as a workout.
TEMPLATE_ID = "new_workout_template"
TEMPLATE_NAME = "New workout template"


def _ref(key: Optional[str]) -> Optional[str]:
    return key if key and key != "none" else None


def stored(ws: M.Workspace, sport: str) -> Optional[M.WorkoutTemplate]:
    return (ws.settings.new_workout or {}).get(sport)


def effective(ws: M.Workspace, sport: str) -> Tuple[M.WorkoutTemplate, bool]:
    """``(template, builtin)``: a copy of the saved template, else of the sport's built-in. ``KeyError`` for a sport
    without a module. The built-in's type is left out when the athlete no longer has it."""
    t = stored(ws, sport)
    if t is not None:
        return copy.deepcopy(t), False
    t = get_sport(sport).new_workout_default()
    if t.type and not any(x.key == t.type and x.sport == sport for x in ws.types):
        t.type = None
    return t, True


def common_type(ws: M.Workspace, sport: str) -> str:
    """The type most of the library's workouts of ``sport`` use (the first one on a tie), else the first type of the
    sport in display order, else ""."""
    uses = Counter(w.type for w in ws.workouts if w.sport == sport and w.type)
    if uses:
        return uses.most_common(1)[0][0]
    by_key = {t.key: t for t in ws.types}
    return next((k for k in type_order(ws) if by_key[k].sport == sport), "")


def refs(t: M.WorkoutTemplate) -> Dict[str, PySet[str]]:
    """What a template points at: ``sets``, ``zones`` (targets of its steps and of the sport's own lines, progression ends)
    and ``types`` (its own)."""
    sets: PySet[str] = set()
    zones: PySet[str] = set()
    exercises: PySet[str] = set()
    for b in iter_blocks(t.blocks or []):
        if b.exercise:
            exercises.add(b.exercise)
        if b.kind == "set" and b.set:
            sets.add(b.set)
        else:
            zones.update(zones_of(b))
    return {"sets": sets, "zones": zones, "types": {t.type} if t.type else set(), "exercises": exercises}


def used_by(ws: M.Workspace, kind: str, id_: str) -> List[str]:
    """The sports whose *saved* template uses a set (``kind="set"``), a zone (``"zone"``: directly, through a set or as
    its type's default zone) or a type (``"type"``). The built-in uses nothing."""
    out: List[str] = []
    sets = {s.id: s for s in ws.sets}
    types = {t.key: t for t in ws.types}
    for sport, t in sorted((ws.settings.new_workout or {}).items()):
        r = refs(t)
        if kind == "set":
            hit = id_ in r["sets"]
        elif kind == "type":
            hit = id_ in r["types"]
        elif kind == "exercise":
            hit = id_ in r["exercises"]
        elif kind == "zone":
            via_set = any(id_ in {seg.target for seg in sets[s].segments}
                          | {seg.recovery.target for seg in sets[s].segments if seg.recovery} for s in r["sets"] if s in sets)
            ty = types.get(t.type or "")
            hit = id_ in r["zones"] or via_set or bool(ty and ty.default_zone == id_)
        else:
            hit = False
        if hit:
            out.append(sport)
    return out


def as_workout(ws: M.Workspace, sport: str, t: M.WorkoutTemplate) -> M.Workout:
    """The template as a workout the validator can check: a template with no type gets the type *New workout* would
    pick, and the name and id of the template."""
    return M.Workout(id=TEMPLATE_ID, name=TEMPLATE_NAME, sport=sport, type=t.type or common_type(ws, sport),
                     name_pattern=t.name_pattern, description=t.description, fill_min_km=t.fill_min_km,
                     halfway=t.halfway, blocks=copy.deepcopy(t.blocks), duration=t.duration, rest=t.rest,
                     pool=copy.copy(t.pool))


def _clean(blocks: Sequence[M.Block], sets: PySet[str], zones: PySet[str], exercises: PySet[str],
           gone: List[Dict[str, str]]) -> List[M.Block]:
    """The blocks without the ones that use a set or an exercise that no longer exists; a step or a line that names a
    missing zone stays and loses that target (it falls back to its type's zone); a repeat left empty goes too."""
    def note(kind: str, id_: str) -> None:
        if {"kind": kind, "id": id_} not in gone:
            gone.append({"kind": kind, "id": id_})
    out: List[M.Block] = []
    for b in blocks:
        if b.exercise and b.exercise not in exercises:
            note("exercise", b.exercise)
            continue
        if b.kind == "set":
            if b.set and b.set not in sets:
                note("set", b.set)
                continue
        elif b.kind != "repeat":
            if _ref(b.target) and b.target not in zones:
                note("zone", b.target)
                b.target = None
            if _ref(b.progress_to) and b.progress_to not in zones:
                note("zone", b.progress_to)
                b.progress_to = None
        else:
            b.blocks = _clean(b.blocks or [], sets, zones, exercises, gone)
            if not b.blocks:
                continue
        out.append(b)
    return out


def start_draft(ws: M.Workspace, sport: str) -> Tuple[M.WorkoutTemplate, bool, List[Dict[str, str]]]:
    """What *New workout* starts from: ``(draft, builtin, left_out)``. ``draft`` is the template (else the built-in)
    with a real type (a missing or unset type becomes the most used one) and without what no longer exists;
    ``left_out`` = ``[{kind: "set" | "zone" | "type" | "exercise", id}]``."""
    t, builtin = effective(ws, sport)
    gone: List[Dict[str, str]] = []
    types = {x.key: x for x in ws.types}
    if t.type and (t.type not in types or types[t.type].sport != sport):
        gone.append({"kind": "type", "id": t.type})
        t.type = None
    t.type = t.type or common_type(ws, sport) or None
    t.blocks = _clean(t.blocks or [], {s.id for s in ws.sets}, {z.key for z in ws.zones},
                      {x.id for x in ws.exercises}, gone)
    return t, builtin, gone
