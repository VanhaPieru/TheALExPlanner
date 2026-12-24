"""Find and replace over a range of calendar sessions (Tier B, QoL-10; DECISIONS D-W233). Pure: no I/O.

Scope (what the sensible reach of "replace" is, not a free-text editor):

* **Where**: a date range and / or an applied plan's sessions.
* **Find**: sessions of a library *workout* and / or sessions that use a library *set* (optionally only at given
  ``reps`` and ``length``, e.g. "VO2 reps 5 x 1000").
* **Change**: the session's workout (it then drops the block changes of the old workout, only with ``reset_own`` when
  it has some); a set of the sessions found (swap the set, or change its sets / reps / length / unit / recovery %,
  written as the day's own override of that block); the size (km or a duration: one clears the other); and the day
  options that already exist: halfway (default / on / off), strength, time of day.

Days dated before today and frozen days never change (architecture.md#frozen-past-days): they are listed as skipped. A
day the result can't be built for, or that fails the day's own validation, is skipped with the reason. Nothing is
written here: ``plan`` answers the preview and the patches; ``alex/api.py`` writes them as ONE undoable change
(``Ctx.write``)."""
from __future__ import annotations

import copy
import dataclasses
import datetime as dt
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional, Sequence, Tuple

from alex import messages
from alex import model as M
from alex import ops
from alex.messages import msg as _m          # QoL-17: coded messages (language-and-units.md#api-messages)
from alex.engine import Engine, EngineError, find_block, iter_blocks
from alex.store import Patch
from alex.util import session_key, typed_hmm
from alex.validate import has_errors, validate_day

SET_PARAMS = ("sets", "reps", "length", "unit", "recovery_pct")
HALFWAY = {"default": None, "on": True, "off": False}
SLOTS = {"none": None, "am": "am", "pm": "pm"}


@dataclass
class Find:
    workout: Optional[str] = None
    set: Optional[str] = None
    reps: Optional[int] = None
    length: Optional[float] = None


@dataclass
class Change:
    workout: Optional[str] = None
    set: Optional[str] = None
    params: Dict[str, Any] = field(default_factory=dict)        # sets / reps / length / unit / recovery_pct
    halfway: Optional[str] = None                               # default | on | off
    strength: Optional[str] = None                              # "" clears
    slot: Optional[str] = None                                  # am | pm | none
    km: Optional[float] = None
    duration: Optional[str] = None                              # h:mm

    @property
    def set_change(self) -> bool:
        return self.set is not None or bool(self.params)


def _check(ws: M.Workspace, find: Find, change: Change, start: Optional[dt.date], end: Optional[dt.date],
           instance: Optional[str]) -> None:
    if instance is None and (start is None or end is None):
        raise ops.bad_request(_m("find_replace.where", "choose a date range or an applied plan"), "body.from")
    if start is not None and end is not None and end < start:
        raise ops.bad_request(_m("find_replace.to_before_from", "'to' is before 'from'"), "body.to")
    if instance is not None and not any(i.id == instance for i in ws.plan_instances):
        raise ops.not_found("plan instance", instance)
    if not find.workout and not find.set:
        raise ops.bad_request(_m("find_replace.find_what", "say which sessions to look for: a workout, a set, or both"),
                              "body.find")
    if find.workout and not any(w.id == find.workout for w in ws.workouts):
        raise ops.bad_request(_m("find_replace.no_workout", "no workout '{id}'", id=find.workout), "body.find.workout")
    if find.set and not any(s.id == find.set for s in ws.sets):
        raise ops.bad_request(_m("find_replace.no_set", "no set '{id}'", id=find.set), "body.find.set")
    if (find.reps is not None or find.length is not None) and not find.set:
        raise ops.bad_request(_m("find_replace.reps_need_set", "reps and length belong to a set: choose the set too"),
                              "body.find.set")
    if change.workout is None and not change.set_change and change.halfway is None and change.strength is None \
            and change.slot is None and change.km is None and change.duration is None:
        raise ops.bad_request(_m("find_replace.change_what", "say what to change"), "body.change")
    if change.workout is not None and (change.set_change):
        raise ops.bad_request(_m("find_replace.not_both", "change the workout, or a set of it, not both at once"),
                              "body.change")
    if change.workout is not None and not any(w.id == change.workout for w in ws.workouts):
        raise ops.bad_request(_m("find_replace.no_workout", "no workout '{id}'", id=change.workout), "body.change.workout")
    if change.set is not None and not any(s.id == change.set for s in ws.sets):
        raise ops.bad_request(_m("find_replace.no_set", "no set '{id}'", id=change.set), "body.change.set")
    if change.set_change and not find.set and not find.workout:
        raise ops.bad_request(_m("find_replace.set_change_find", "to change a set, find the sessions by its set (or by "
                                 "a workout and its main set)"), "body.find")
    if change.km is not None and change.duration is not None:
        raise ops.bad_request(_m("engine.two_sizes", "give a duration or a distance, not both"), "body.change.duration")
    if change.km is not None and not change.km > 0:
        raise ops.bad_request(_m("validate.total_km_missing", "Total km missing"), "body.change.km")
    if change.duration is not None:
        try:
            ok = typed_hmm(change.duration)
        except ValueError as e:
            raise ops.bad_request(messages.text_of(e), "body.change.duration") from None
        if ok is None:
            raise ops.bad_request(_m("find_replace.change_what", "say what to change"), "body.change")
    if change.halfway is not None and change.halfway not in HALFWAY:
        raise ops.bad_request(_m("find_replace.halfway", "halfway is default, on or off"), "body.change.halfway")
    if change.slot is not None and change.slot not in SLOTS:
        raise ops.bad_request(_m("find_replace.slot", "time of day is am, pm or none"), "body.change.slot")
    if change.strength:
        keys = {p.key for p in ws.strength_phases}
        if change.strength not in keys:
            raise ops.bad_request(_m("find_replace.no_strength", "no strength phase '{key}'", key=change.strength),
                                  "body.change.strength")
    bad = [k for k in change.params if k not in SET_PARAMS]
    if bad:
        raise ops.bad_request(_m("find_replace.cant_change", "can't change {name} here", name=bad[0]), "body.change")


def _own_changes(e: M.CalendarEntry) -> bool:
    return bool(e.overrides or e.removed or e.added or e.local_blocks is not None)


def _built(engine: Engine, e: M.CalendarEntry) -> Tuple[Optional[Any], Optional[str]]:
    """(the resolved day, None) or (None, why it can't be built)."""
    try:
        day = engine.resolve_day(e)
        engine.payload(day)
        return day, None
    except EngineError as err:
        return None, messages.text_of(err)


def _find_added(e: M.CalendarEntry, bid: str) -> Optional[M.Block]:
    for ab in e.added or []:
        for b in iter_blocks([ab.block]):
            if b.id == bid:
                return b
    return None


def _edit_block(e: M.CalendarEntry, bid: str, change: Change) -> None:
    """Apply a set change to block ``bid`` of this one day (``e`` is a private copy): an own-order or added block is
    edited in place, a library block gets (or amends) the day's override."""
    given = {k: v for k, v in change.params.items() if v is not None}
    blk: Optional[M.Block] = None
    if e.local_blocks is not None:
        hit = find_block(e.local_blocks, bid)
        blk = hit[0][hit[1]] if hit else None
    if blk is None:
        blk = _find_added(e, bid)
    if blk is not None:                                   # the day's own block: change it directly
        if change.set is not None:
            blk.set, blk.params = change.set, (M.Params(**given) if given else None)
        else:
            blk.params = dataclasses.replace(blk.params or M.Params(), **given)
        return
    ov = e.overrides.get(bid) or M.BlockOverride()
    if change.set is not None:                            # a set swap: the params stand alone (D-W29 set swap rule)
        ov.set, ov.params = change.set, (M.Params(**given) if given else None)
    else:
        ov.params = dataclasses.replace(ov.params or M.Params(), **given)
    e.overrides[bid] = ov


def _trim_override(e: M.CalendarEntry, wo: Optional[M.Workout], bid: str) -> None:
    """Fix pack 2 R13: the day's override of library block ``bid`` keeps only what differs from the block itself: a set
    swap to the block's own set is no swap, and (without a swap) params equal to the block's own are dropped. An
    override left with nothing is removed, so a change to what the block already is writes nothing."""
    ov = e.overrides.get(bid)
    hit = find_block(wo.blocks, bid) if wo is not None and ov is not None else None
    if hit is None:
        return
    blk = hit[0][hit[1]]
    if ov.set is not None and ov.set == blk.set:
        ov.set = None
    if ov.set is None and ov.params is not None and blk.params is not None:
        own = {f.name: getattr(blk.params, f.name) for f in dataclasses.fields(M.Params)}
        left = {k: v for k, v in dataclasses.asdict(ov.params).items() if v is not None and v != own.get(k)}
        ov.params = M.Params(**left) if left else None
    if all(getattr(ov, f.name) is None for f in dataclasses.fields(M.BlockOverride)):
        del e.overrides[bid]


def _same_day(engine: Engine, a: M.CalendarEntry, b: M.CalendarEntry) -> bool:
    """Do the two versions of a day resolve to the same session (name and Garmin content)?"""
    try:
        da, db = engine.resolve_day(a), engine.resolve_day(b)
        return da.name == db.name and engine.payload(da)[1] == engine.payload(db)[1]
    except EngineError:
        return False


def _matches(engine: Engine, e: M.CalendarEntry, find: Find) -> Tuple[bool, Optional[Any]]:
    """Does the session answer the find? Returns (matched, its resolved day when the set was needed)."""
    if find.workout and e.workout != find.workout:
        return False, None
    if not find.set:
        return True, None
    try:
        day = engine.resolve_day(e)
    except EngineError:
        return False, None
    for u in day.uses:
        if u.set_id != find.set:
            continue
        if find.reps is not None and not (u.choice and u.choice.reps == find.reps):
            continue
        if find.length is not None and not (u.choice and abs(u.choice.length - float(find.length)) < 1e-9):
            continue
        return True, day
    return False, None


def _targets(day: Any, find: Find) -> List[Any]:
    """The set uses a set change goes to: the found set's uses (with the reps / length asked), else the main set."""
    out = []
    for u in day.uses:
        if not u.block_id:
            continue
        if find.set:
            if u.set_id != find.set:
                continue
            if find.reps is not None and not (u.choice and u.choice.reps == find.reps):
                continue
            if find.length is not None and not (u.choice and abs(u.choice.length - float(find.length)) < 1e-9):
                continue
            out.append(u)
        elif u.main:
            out.append(u)
    return out


def plan(ws: M.Workspace, *, start: Optional[dt.date], end: Optional[dt.date], instance: Optional[str], find: Find,
         change: Change, reset_own: bool, only: Optional[Sequence[str]], today: dt.date
         ) -> Tuple[List[Patch], Dict[str, Any]]:
    """The preview and the patches of one find and replace. ``only`` keeps just those session ids among the rows (the
    ticked ones); the preview answers every row. Raises ``ops.OpsError`` (422 / 404) for a request that asks nothing
    sensible."""
    _check(ws, find, change, start, end, instance)
    engine = Engine(ws)
    workouts = {w.id: w for w in ws.workouts}
    plans = {p.id: p for p in ws.plans}
    rows: List[Dict[str, Any]] = []
    skipped: List[Dict[str, Any]] = []
    patches: Dict[str, Patch] = {}
    matched = 0
    unchanged = 0

    def skip(e: M.CalendarEntry, reason: str, message: Optional[str] = None) -> None:
        skipped.append({"id": e.id, "date": e.date, "slot": e.slot, "reason": reason, "message": message,
                        **messages.payload(message)})

    for e in sorted(ws.calendar, key=session_key):
        d = dt.date.fromisoformat(e.date)
        if start is not None and end is not None and not (start <= d <= end):
            continue
        if instance is not None and not (e.from_plan and e.from_plan.instance == instance):
            continue
        ok, day = _matches(engine, e, find)
        if not ok:
            continue
        matched += 1
        if e.frozen:
            skip(e, "frozen")
            continue
        if d < today:
            skip(e, "past")
            continue
        e2 = copy.deepcopy(e)
        changes: List[Dict[str, Any]] = []
        before_day = day
        target_ids: set = set()
        if change.workout is not None:
            if e.workout != change.workout:
                new_wo = workouts[change.workout]
                if e.sport and new_wo.sport != e.sport:
                    skip(e, "other_sport", new_wo.name)
                    continue
                if _own_changes(e) and not reset_own:
                    skip(e, "own_changes")
                    continue
                e2.workout = change.workout
                e2.overrides, e2.removed, e2.added, e2.local_blocks = {}, [], [], None
                changes.append({"field": "workout", "before": e.workout, "after": change.workout})
        if change.set_change:
            if before_day is None:
                try:
                    before_day = engine.resolve_day(e)
                except EngineError as err:
                    skip(e, "cannot_build", messages.text_of(err))
                    continue
            targets = _targets(before_day, find)
            if not targets:
                skip(e, "no_set")
                continue
            for u in targets:
                _edit_block(e2, u.block_id, change)
                _trim_override(e2, workouts.get(e2.workout), u.block_id)
                target_ids.add(u.block_id)
            if _same_day(engine, e, e2):                  # already as asked (D-W233): the day keeps its blocks as they are
                e2.overrides, e2.added, e2.local_blocks = copy.deepcopy((e.overrides, e.added, e.local_blocks))
                target_ids.clear()
        if change.km is not None or change.duration is not None:
            e2.km, e2.duration = change.km, change.duration
            sizes = ("km", "duration") if change.km is not None else ("duration", "km")
            changes += [{"field": k, "before": getattr(e, k), "after": getattr(e2, k)} for k in sizes
                        if getattr(e, k) != getattr(e2, k)]
        if change.halfway is not None:
            e2.halfway = HALFWAY[change.halfway]
            if e2.halfway != e.halfway:
                changes.append({"field": "halfway", "before": e.halfway, "after": e2.halfway})
        if change.strength is not None:
            e2.strength = change.strength or None
            if e2.strength != e.strength:
                changes.append({"field": "strength", "before": e.strength, "after": e2.strength})
        if change.slot is not None:
            e2.slot = SLOTS[change.slot]
            if e2.slot != e.slot:
                changes.append({"field": "slot", "before": e.slot, "after": e2.slot})
        if ops.entry_dict(e2) == ops.entry_dict(e):
            unchanged += 1
            continue
        after_day, why = _built(engine, e2)
        if after_day is None:
            skip(e, "cannot_build", why)
            continue
        problems = validate_day(ws, e2, "calendar", e2.id, e2.date)
        if has_errors(problems):
            skip(e, "cannot_build", next(i.message for i in problems if i.severity == "error"))
            continue
        if change.set_change:
            old_uses = {u.block_id: u for u in before_day.uses}
            for u in after_day.uses:
                if u.block_id in target_ids and u.block_id in old_uses:
                    changes.append({"field": "set", "before": old_uses[u.block_id].name, "after": u.name})
        before_name = None
        try:
            before_name = (before_day or engine.resolve_day(e)).name
        except EngineError:
            pass
        pid = e.from_plan.plan if e.from_plan else None
        rows.append({"id": e.id, "date": e.date, "slot": e.slot, "workout": e.workout, "km": e.km,
                     "duration": e.duration,
                     "plan": (plans[pid].name if pid in plans else pid) if pid else None,
                     "before": before_name, "after": after_day.name, "changes": changes})
        patches[e.id] = Patch(("calendar", e.id), None, ops.entry_dict(e2))
    keep = None if only is None else set(only)
    if keep is not None:                                  # an apply answers the rows that did change (fix pack 2 m17)
        rows = [r for r in rows if r["id"] in keep]
    out_patches = [patches[r["id"]] for r in rows]
    reasons: Dict[str, int] = {}
    for s in skipped:
        reasons[s["reason"]] = reasons.get(s["reason"], 0) + 1
    result = {"matched": matched, "rows": rows, "skipped": skipped, "unchanged": unchanged, "reasons": reasons,
              "frozen_skipped": reasons.get("frozen", 0) + reasons.get("past", 0),
              "changed": [r["id"] for r in rows]}
    return out_patches, result


def plan_request(ws: M.Workspace, req: Any, write: bool, today: dt.date) -> Tuple[List[Patch], Dict[str, Any]]:
    """``plan`` for a request shaped like ``FindReplaceRequest`` (attributes ``from_``, ``to``, ``instance``, ``find``,
    ``change``, ``reset_own``, ``only``): the preview / apply routes and the batch's ``replace`` (QoL-22 B1). ``write``
    False ignores ``only`` (the preview answers every row)."""
    ch = req.change
    params = {k: getattr(ch, k) for k in SET_PARAMS if getattr(ch, k, None) is not None}
    return plan(
        ws, start=ops.parse_date(req.from_, "body.from"), end=ops.parse_date(req.to, "body.to"), instance=req.instance,
        find=Find(workout=req.find.workout, set=req.find.set, reps=req.find.reps, length=req.find.length),
        change=Change(workout=ch.workout, set=ch.set, params=params, halfway=ch.halfway, strength=ch.strength,
                      slot=ch.slot, km=getattr(ch, "km", None), duration=getattr(ch, "duration", None)),
        reset_own=req.reset_own, only=req.only if write else None, today=today)
