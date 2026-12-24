"""The text phases of a day ("+ strength", ``strength_phases``) become sessions (WP17 M3b,
docs/data-model.md#sessions-days-and-weeks).

The athlete picks a workout for each phase key in use. Each session from today on that has the key gets a
session of that workout right after it, on its date, and loses the key; the days of the plans they tick get the same.
Frozen and past sessions keep their text, and the phases themselves stay. Which workouts can take a phase's place is the
sport's to say (``SportModule.replaces_phases``).

Pure (no I/O, no clock): the routes write the patches as one undoable change.
"""
from __future__ import annotations

import copy
import datetime as dt
from typing import Any, Callable, Dict, Iterable, List, Mapping, Optional, Sequence, Tuple

from alex import model as M
from alex import plans as P
from alex.messages import msg as _m
from alex.ops import bad_request, not_found, resolved_names
from alex.sports import enabled_keys, get_sport
from alex.store import Patch
from alex.util import session_key


def _sports(ws: M.Workspace) -> List[str]:
    """The enabled sports whose sessions can take the place of a phase."""
    return [k for k in enabled_keys(ws.profile) if get_sport(k).replaces_phases()]


def _sessions(ws: M.Workspace, today: dt.date) -> List[M.CalendarEntry]:
    return sorted((e for e in ws.calendar if e.strength and not e.frozen and e.date >= today.isoformat()),
                  key=session_key)


def preview(ws: M.Workspace, today: dt.date) -> Dict[str, Any]:
    """What can be converted: the phase keys in use from today on (or in a plan), the sessions, the plan days per plan,
    and the workouts to choose from."""
    sports = _sports(ws)
    sessions = _sessions(ws, today)
    names = resolved_names(ws, sessions)
    workout_names = {w.id: w.name for w in ws.workouts}
    applied = {i.plan for i in ws.plan_instances if not i.removed}
    plans = [{"id": p.id, "name": p.name, "archived": bool(p.archived), "applied": p.id in applied,
              "days": [{"id": d.id, "week": d.week, "weekday": d.weekday, "key": d.strength,
                        "name": workout_names.get(d.workout, d.workout)} for d in p.days if d.strength]}
             for p in ws.plans if any(d.strength for d in p.days)]
    in_use = {e.strength for e in sessions} | {d["key"] for p in plans for d in p["days"]}
    known = {p.key: p for p in ws.strength_phases}

    def phase(key: str) -> Dict[str, Any]:
        ph = known.get(key) or M.StrengthPhase(key=key)
        return {**M.to_dict(ph), "sessions": sum(1 for e in sessions if e.strength == key),
                "plan_days": sum(1 for p in plans for d in p["days"] if d["key"] == key)}
    return {
        "available": bool(sports),
        "sports": sports,                                  # whose workouts these are (the screens offer it there)
        "workouts": [{"id": w.id, "name": w.name} for w in ws.workouts if w.sport in sports],
        "phases": [phase(k) for k in [*(k for k in known if k in in_use), *sorted(in_use - set(known))]],
        "sessions": [{"id": e.id, "date": e.date, "slot": e.slot, "key": e.strength,
                      "name": names[e.id]["name"] or workout_names.get(e.workout, e.workout)} for e in sessions],
        "plans": plans,
    }


def _id_after(entry_id: str, used: set) -> str:
    """An id for a session right after another one of its date and slot: a day's sessions are in id order."""
    n = 0
    while f"{entry_id}{n}" in used:
        n += 1
    used.add(f"{entry_id}{n}")
    return f"{entry_id}{n}"


def _checked(ws: M.Workspace, workouts: Mapping[str, Optional[str]], plans: Sequence[str],
             today: dt.date) -> Dict[str, M.Workout]:
    sports = _sports(ws)
    if not sports:
        raise bad_request(_m("phases.not_enabled", "Tick strength in Profile > Sports first"), "workouts")
    by_id = {w.id: w for w in ws.workouts}
    out: Dict[str, M.Workout] = {}
    for key, wid in workouts.items():
        if wid is None:                                         # this phase stays a text
            continue
        if wid not in by_id:
            raise not_found("workout", wid)
        if by_id[wid].sport not in sports:
            raise bad_request(_m("phases.not_strength", "'{name}' isn't a strength workout", name=by_id[wid].name),
                              f"workouts.{key}")
        out[key] = by_id[wid]
    for pid in plans:
        if all(p.id != pid for p in ws.plans):
            raise not_found("plan", pid)
    if not (any(e.strength in out for e in _sessions(ws, today))
            or any(d.strength in out for p in ws.plans if p.id in plans for d in p.days)):
        raise bad_request(_m("phases.nothing", "No session from today on and no chosen plan has one of these phases"),
                          "workouts")
    return out


def _convert_plan(plan: M.Plan, chosen: Mapping[str, M.Workout],
                  new_day_id: Callable[[], str]) -> Tuple[M.Plan, Dict[str, M.PlanDay]]:
    """The plan with its phases as days of their own, and the new day by the id of the day that had the phase."""
    out = copy.deepcopy(plan)
    out.days, made = [], {}
    for d in copy.deepcopy(plan.days):
        out.days.append(d)
        wo = chosen.get(d.strength or "")
        if wo is None:
            continue
        d.strength = None
        made[d.id] = M.PlanDay(id=new_day_id(), week=d.week, weekday=d.weekday, slot=d.slot,
                               sport=wo.sport if wo.sport != plan.sport else None, workout=wo.id)
        out.days.append(made[d.id])
    return out, made


def convert(ws: M.Workspace, workouts: Mapping[str, Optional[str]], plans: Sequence[str], today: dt.date,
            rng: Any = None) -> Tuple[List[Patch], Dict[str, Any]]:
    """The patches and what they do. ``workouts``: phase key -> workout id (None or left out: the phase stays a text).

    An applied plan that is converted too keeps its link: the new sessions belong to the plan's new days, and the
    applied plan's fingerprints follow, so that "Update from plan" has nothing to offer for this change."""
    chosen = _checked(ws, workouts, plans, today)
    patches: List[Patch] = []
    made: Dict[str, Dict[str, M.PlanDay]] = {}                  # plan id -> day id -> the new day
    converted: Dict[str, M.Plan] = {}
    new_day_id = P.day_id_maker(rng, (d.id for p in ws.plans for d in p.days))
    for p in ws.plans:
        if p.id in plans and any(d.strength in chosen for d in p.days):
            converted[p.id], made[p.id] = _convert_plan(p, chosen, new_day_id)
            patches.append(Patch(("plans", p.id), None, M.to_dict(converted[p.id])))

    # the final race stays on its date when a plan is applied with a day shift, its new day would move: a session there
    # belongs to no plan day
    fixed = {i.id: {d.id for p in ws.plans if p.id == i.plan for d in p.days if d.race == "final"}
             for i in ws.plan_instances if i.day_shift}
    used = {e.id for e in ws.calendar}
    after: Dict[str, M.CalendarEntry] = {}
    for e in _sessions(ws, today):
        wo = chosen.get(e.strength)
        if wo is None:
            continue
        run = copy.deepcopy(e)
        run.strength = None
        after[e.id] = run
        link = None
        day = made.get(e.from_plan.plan, {}).get(e.from_plan.day) if e.from_plan else None
        if day is not None and e.from_plan.day not in fixed.get(e.from_plan.instance, ()):
            link = M.FromPlan(instance=e.from_plan.instance, plan=e.from_plan.plan, day=day.id, week=day.week,
                              weekday=day.weekday)
        new = M.CalendarEntry(id=_id_after(e.id, used), date=e.date, slot=e.slot, sport=wo.sport, workout=wo.id,
                              week=e.week, phase=e.phase, week_note=e.week_note, from_plan=link)
        patches += [Patch(("calendar", x.id), None, M.to_dict(x)) for x in (run, new)]
    patches += _fingerprints(ws, converted, made, after)
    return patches, {"sessions": len(after), "plans": list(converted),
                     "plan_days": sum(len(days) for days in made.values())}


def _fingerprints(ws: M.Workspace, converted: Mapping[str, M.Plan], made: Mapping[str, Mapping[str, M.PlanDay]],
                  after: Mapping[str, M.CalendarEntry]) -> Iterable[Patch]:
    """The applied plans of the converted plans, with the fingerprints of what their days are now. A day the plan had
    changed since it was applied keeps being offered: only the phase is taken out of what its session was made from."""
    for inst in ws.plan_instances:
        plan = converted.get(inst.plan)
        if plan is None or inst.removed:
            continue
        before = P.plan_day_hashes(next(p for p in ws.plans if p.id == inst.plan))
        now = P.plan_day_hashes(plan)
        hashes = dict(before if inst.day_hashes is None else inst.day_hashes)
        sessions = {e.from_plan.day: e for e in ws.calendar if e.from_plan and e.from_plan.instance == inst.id}
        for did, day in made[plan.id].items():
            if did not in hashes:                       # a day the plan got since: still offered, with its new one
                continue
            hashes[day.id] = now[day.id]
            e = sessions.get(did)
            if hashes[did] == before[did]:
                hashes[did] = now[did]
            elif e is not None and e.id in after and P.content_hash(M.to_dict(e)) == hashes[did]:
                hashes[did] = P.content_hash(M.to_dict(after[e.id]))
        inst2 = copy.deepcopy(inst)
        inst2.day_hashes = hashes
        yield Patch(("plan_instances", inst.id), None, M.to_dict(inst2))
