"""Plans -> calendar entries and back (docs/data-model.md#plans; WP2 minimal, WP10 builds on it).

Pure: no I/O (CONTRIBUTING.md#house-rules), no sport rules. Plan weeks are always Mon-Sun internally (D-W33);
``week_starts`` only decides which week the chosen date of a ``start`` anchor falls in.

Races (D-W45): a plan day's ``race`` is ``"final"``, ``"tune_up"`` or None; a plan has at most one final race.
Anchors (D-W46): ``race`` puts the final race on the chosen date (everything moves by the same number of days; needs
exactly one final race); ``start`` puts week 1 on the Monday of the chosen date's week. Tune-up races never anchor
anything. Days after the final race are ordinary days. Day shift (D-W47): every day but the final race moves by the
shift (tune-up races and days after the final race included); a day that lands on the final race day is a conflict.

- ``plan_from_calendar``: calendar entries -> a reusable plan (WP10's "create from calendar"; the legacy import used it).
- ``layout``: where every plan day lands for an anchor date, anchor type and day shift (with conflicts).
- ``entries_for_instance``: an applied plan instance -> its calendar entries (re-applying a plan to its original
  date reproduces the entries it made, apart from their opaque ids and the system fields).

WP2 delivers what the import and its "re-applied plans reproduce the calendar" test need; conflicts with
existing calendar entries, future-only shifting, previews and save-back are WP10's.

Plan days (D-W67) carry a stable ``id`` (``pd_`` + random), their identity everywhere (``from_plan.day``, stored
decisions), an optional ``sport`` (None = the plan's) and an optional size (``km`` or ``duration``, as its sport says); a
plan may hold days of several sports.
"""
from __future__ import annotations

import copy
import dataclasses
import datetime as dt
import hashlib
import json
import random
import string
from collections import Counter
from dataclasses import dataclass, field
from typing import Callable, Dict, Iterable, List, Mapping, Optional, Sequence, Tuple

from alex import model as M
from alex import multisport as MS
from alex.messages import msg as _m          # QoL-17: coded messages (language-and-units.md#api-messages)
from alex.util import session_key, slot_rank

WEEKDAYS = ("Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun")
DAY_ID_PREFIX = "pd_"
_ALPHABET = string.digits + string.ascii_lowercase


def day_id_maker(rng: Optional[random.Random] = None, used: Iterable[str] = ()) -> Callable[[], str]:
    """A source of new plan-day ids: ``pd_`` + 8 random base-36 characters, unique among ``used`` and each other."""
    rng = rng or random.SystemRandom()
    taken = set(used)

    def make() -> str:
        while True:
            v = DAY_ID_PREFIX + "".join(rng.choice(_ALPHABET) for _ in range(8))
            if v not in taken:
                taken.add(v)
                return v
    return make


def ensure_day_ids(plan: M.Plan, rng: Optional[random.Random] = None) -> M.Plan:
    """Gives every day without an id a new one (a plan sent by a client may hold new days), and every repeat of an id
    after its first day too (an editor's "duplicate day" copies the id, and two days with one id break matching by
    identity: a shift moves one entry twice and leaves the other); returns the plan."""
    make = day_id_maker(rng, (d.id for d in plan.days if d.id))
    seen = set()
    for d in plan.days:
        if not d.id or d.id in seen:
            d.id = make()
        seen.add(d.id)
    return plan


def day_sport(plan: M.Plan, day: M.PlanDay) -> str:
    """The day's sport: its own, else the plan's."""
    return day.sport or plan.sport
MAX_DAY_SHIFT = 3
RACE_KINDS = ("final", "tune_up")       # PlanDay.race (D-W45)
ANCHORS = ("race", "start")             # Plan.anchor / PlanInstance.anchor (D-W46)
ON_RACE_DAY = "on_race_day"             # the conflict kind of a shifted day landing on the final race day


class PlanApplyError(ValueError):
    """A plan can't be laid out as asked (unknown weekday or anchor, no or several final races, shift out of range,
    unresolved conflicts)."""

    def __init__(self, message: str, conflicts: Optional[List["PlacedDay"]] = None):
        super().__init__(message)
        self.conflicts = conflicts or []


@dataclass
class PlacedDay:
    """One plan day placed on the calendar. ``date`` None = dropped by a stored decision."""
    day: M.PlanDay
    original_date: dt.date              # before the day shift
    date: Optional[dt.date]
    race: Optional[str] = None          # the day's race kind: "final" | "tune_up" | None
    fixed: bool = False                 # the final race (each of its legs): never moved by the day shift
    conflict: Optional[str] = None      # ON_RACE_DAY when unresolved


def monday(d: dt.date) -> dt.date:
    return d - dt.timedelta(days=d.weekday())


def weekday_index(weekday: str) -> int:
    try:
        return WEEKDAYS.index(weekday)
    except ValueError:
        raise PlanApplyError(_m("plans.unknown_weekday", "unknown weekday '{weekday}'", weekday=weekday)) from None


def day_offset(day: M.PlanDay) -> int:
    """Days from the Monday of week 1."""
    return (int(day.week) - 1) * 7 + weekday_index(day.weekday)


def ordered_days(days: Sequence[M.PlanDay]) -> List[M.PlanDay]:
    """Plan days in grid order: week, weekday, then slot (am, any time, pm), then their order in the plan (WP10c: a cell
    may hold several days, D-W188, D-W190); the legs of a multisport session stay together, in their order."""
    place: Dict[object, int] = {}
    for i, d in enumerate(days):
        place.setdefault(d.multi.id if d.multi else id(d), i)
    return sorted(days, key=lambda d: (int(d.week), WEEKDAYS.index(d.weekday) if d.weekday in WEEKDAYS else 9,
                                       slot_rank(d.slot), place[d.multi.id if d.multi else id(d)],
                                       d.multi.leg if d.multi else 0))


def final_race(plan: M.Plan) -> Optional[M.PlanDay]:
    """The plan's final race (the day with ``race: "final"``), None when it has none. Several -> PlanApplyError."""
    finals = [d for d in plan.days if d.race == "final"]
    if len(finals) > 1:
        raise PlanApplyError(_m("plans.several_finals", "a plan has at most one final race; this one has {count}",
                                count=len(finals)))
    return finals[0] if finals else None


def with_final_race(day: M.PlanDay, final: Optional[M.PlanDay]) -> bool:
    """Whether ``day`` is the final race, or a leg of the multisport session that is the final race: fixed on race day."""
    return final is not None and (day is final or bool(day.multi and final.multi and day.multi.id == final.multi.id))


def week1_monday(plan: M.Plan, anchor_date: dt.date, anchor: str, week_starts: str = "Mon") -> dt.date:
    """Where plan week 1's Monday lands for an anchor (docs/data-model.md#plans). With a ``race`` anchor it is
    the chosen date minus the final race's offset, so it falls on another weekday when the race date's weekday
    differs from the plan's race weekday (the whole plan moves by the same number of days)."""
    if anchor == "start":
        if week_starts == "Sun":          # the displayed Sun-Sat week of the date; its Monday is week 1's Monday
            sunday = anchor_date - dt.timedelta(days=(anchor_date.weekday() + 1) % 7)
            return sunday + dt.timedelta(days=1)
        return monday(anchor_date)
    if anchor != "race":
        raise PlanApplyError(_m("plans.unknown_anchor", "unknown anchor '{anchor}' (race or start)", anchor=anchor))
    fr = final_race(plan)
    if fr is None:
        raise PlanApplyError(_m("plans.no_final_race", "a race-anchored plan needs a final race; mark one, or anchor the "
                                "plan at its start"))
    return anchor_date - dt.timedelta(days=day_offset(fr))


def layout(plan: M.Plan, anchor_date: dt.date, anchor: Optional[str] = None, day_shift: int = 0,
           week_starts: str = "Mon", decisions: Optional[Sequence[M.InstanceOverride]] = None) -> List[PlacedDay]:
    """Every plan day with its date. Every day but the final race moves by ``day_shift`` (−3…+3): tune-up races and
    days after the final race too. A shifted day that lands on the final race day is a conflict unless ``decisions``
    (the instance's stored conflict decisions, D-W10) say keep_original_day / move_to / drop."""
    anchor = anchor or plan.anchor
    if not -MAX_DAY_SHIFT <= int(day_shift) <= MAX_DAY_SHIFT:
        raise PlanApplyError(_m("plans.day_shift_range", "day shift must be between -{max} and +{max}", max=MAX_DAY_SHIFT))
    start = week1_monday(plan, anchor_date, anchor, week_starts)
    fr = final_race(plan)
    race_date = start + dt.timedelta(days=day_offset(fr)) if fr is not None else None
    by_day = {d.day: d for d in (decisions or [])}
    out: List[PlacedDay] = []
    for d in sorted(plan.days, key=lambda x: (day_offset(x), slot_rank(x.slot))):      # a cell's days by slot (D-W190)
        orig = start + dt.timedelta(days=day_offset(d))
        p = PlacedDay(day=d, original_date=orig, date=orig, race=d.race, fixed=with_final_race(d, fr))
        if not p.fixed and day_shift:
            p.date = orig + dt.timedelta(days=int(day_shift))
            if race_date is not None and p.date == race_date:
                dec = by_day.get(d.id)
                if dec is None:
                    p.conflict = ON_RACE_DAY
                elif dec.action == "keep_original_day":
                    p.date = orig
                elif dec.action == "move_to":
                    p.date = dt.date.fromisoformat(dec.date) if dec.date else None
                    if p.date is None or p.date == race_date:
                        p.conflict = ON_RACE_DAY
                elif dec.action == "drop":
                    p.date = None
        out.append(p)
    return out


def _label(values: Optional[List[Optional[str]]], i: int) -> Optional[str]:
    return values[i] if values is not None and 0 <= i < len(values) else None


def week_label(plan: M.Plan, week: int) -> Optional[str]:
    return _label(plan.week_labels, week - 1)


def week_note(plan: M.Plan, week: int) -> Optional[str]:
    """The plan week's note (QoL-19, D-W286): copied onto the sessions on apply, as the label is."""
    return _label(plan.week_notes, week - 1) or None


def week_phase(plan: M.Plan, week: int) -> Optional[str]:
    """The week's phase: ``week_phases`` (D-W08) when it names one, else the plan's ``phase``."""
    p = _label(plan.week_phases, week - 1)
    return p if p is not None else plan.phase


def entry_from_day(plan: M.Plan, placed: PlacedDay, instance_id: str, entry_id: str) -> M.CalendarEntry:
    """A placed plan day -> a calendar entry tagged with its instance (same day format, D-W28)."""
    d = placed.day
    return M.CalendarEntry(
        id=entry_id, date=placed.date.isoformat(), slot=d.slot, sport=day_sport(plan, d), workout=d.workout, km=d.km,
        duration=d.duration, overrides=copy.deepcopy(d.overrides) or {}, removed=list(d.removed or []),
        added=copy.deepcopy(d.added) or [], local_blocks=copy.deepcopy(d.local_blocks), strength=d.strength, note=d.note, halfway=d.halfway,
        week=week_label(plan, d.week), phase=week_phase(plan, d.week), week_note=week_note(plan, d.week),
        from_plan=M.FromPlan(instance=instance_id, plan=plan.id, day=d.id, week=d.week, weekday=d.weekday),
        multi=MS.applied(d.multi, instance_id))


# ----------------------------------------------------------------------------- fingerprints (D-W185)
#: What a session gets from its plan day: the fields a fingerprint covers. ``custom_steps`` (steps taken from Garmin,
#: WP18) is never set from a plan day, so a session that has them counts as edited on the calendar.
FINGERPRINT_FIELDS = ("sport", "workout", "km", "overrides", "removed", "added", "local_blocks", "strength", "note",
                      "halfway", "week", "phase", "custom_steps", "slot",
                      "week_note", "duration", "multi")      # slot: WP10c, week_note: QoL-19, duration, multi: WP17
#                                                              (omitted = the same hash as before)
_PLACEHOLDER_DATE = dt.date(2000, 1, 3)


def _canon(v):
    """A value with the differences that mean nothing removed: empty lists and objects and nulls dropped from objects,
    whole floats as ints (10.0 == 10)."""
    if isinstance(v, dict):
        out = {k: _canon(x) for k, x in v.items()}
        return {k: x for k, x in out.items() if x is not None and x != {} and x != []}
    if isinstance(v, list):
        return [_canon(x) for x in v]
    if isinstance(v, float) and v.is_integer():
        return int(v)
    return v


def content_hash(entry: Mapping) -> str:
    """16 hex characters for what a session (as a plain dict) holds of ``FINGERPRINT_FIELDS``: equal for a session and
    the plan day it was made from until either is edited (a multisport session's id counts as the plan has it)."""
    d = _canon({**{k: entry.get(k) for k in FINGERPRINT_FIELDS},
                "multi": MS.in_plan(entry.get("multi"), entry.get("from_plan"))})
    raw = json.dumps(d, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    return hashlib.sha1(raw.encode("utf-8")).hexdigest()[:16]


def day_content(plan: M.Plan, day: M.PlanDay) -> Dict:
    """The session a plan day makes, as a plain dict without its date, id or link (week label and phase included)."""
    e = entry_from_day(plan, PlacedDay(day=day, original_date=_PLACEHOLDER_DATE, date=_PLACEHOLDER_DATE), "", "")
    return M.to_dict(e)


def day_hash(plan: M.Plan, day: M.PlanDay) -> str:
    return content_hash(day_content(plan, day))


def plan_day_hashes(plan: M.Plan) -> Dict[str, str]:
    """``PlanInstance.day_hashes`` for a plan as it is now: every day's fingerprint, by day id (D-W185)."""
    return {d.id: day_hash(plan, d) for d in plan.days if d.id}


def entries_for_instance(plan: M.Plan, instance: M.PlanInstance, new_id: Callable[[], str],
                         week_starts: str = "Mon") -> List[M.CalendarEntry]:
    """The calendar entries an applied instance makes (recalculated from the plan, never from shifted dates).
    Raises ``PlanApplyError`` when a conflict has no stored decision."""
    placed = layout(plan, dt.date.fromisoformat(instance.anchor_date), instance.anchor, instance.day_shift,
                    week_starts, instance.overrides)
    open_ = [p for p in placed if p.conflict]
    if open_:
        raise PlanApplyError(_m("plans.on_race_day", "{count} plan day(s) land on the final race day; decide each one",
                                count=len(open_)), open_)
    return [entry_from_day(plan, p, instance.id, new_id()) for p in placed if p.date is not None]


def apply_plan(plan: M.Plan, anchor_date: dt.date, *, instance_id: str, applied: dt.date, new_id: Callable[[], str],
               anchor: Optional[str] = None, day_shift: int = 0, week_starts: str = "Mon",
               decisions: Optional[List[M.InstanceOverride]] = None) -> Tuple[M.PlanInstance, List[M.CalendarEntry]]:
    """A new plan instance and its entries (no conflict handling with existing calendar entries: WP10)."""
    inst = M.PlanInstance(id=instance_id, plan=plan.id, anchor_date=anchor_date.isoformat(), anchor=anchor or plan.anchor,
                          day_shift=int(day_shift), applied=applied.isoformat(), overrides=decisions or None)
    return inst, entries_for_instance(plan, inst, new_id, week_starts)


# ----------------------------------------------------------------------------- calendar -> plan
@dataclass
class PlanFromCalendar:
    plan: M.Plan
    positions: Dict[str, Tuple[int, str]] = field(default_factory=dict)   # entry id -> (week, weekday)
    day_ids: Dict[str, str] = field(default_factory=dict)                 # entry id -> plan day id
    warnings: List[str] = field(default_factory=list)


def _most_common(values: List[str]) -> Optional[str]:
    if not values:
        return None
    counts = Counter(values)
    best = max(counts.values())
    return next(v for v in values if counts[v] == best)          # first in time among the most frequent


def plan_from_calendar(entries: Sequence[M.CalendarEntry], *, plan_id: str, name: str, sport: Optional[str] = None,
                       races: Optional[Mapping[str, str]] = None, anchor: Optional[str] = None,
                       notes: Optional[str] = None, new_day_id: Optional[Callable[[], str]] = None) -> PlanFromCalendar:
    """Calendar entries (one block of the season) -> a plan in the same day format. Week 1 is the Mon-Sun week of
    the first entry. Week labels and phases come from the entries; the phases go to ``week_phases`` only when the
    weeks differ (D-W08). ``races`` (entry id -> "final" | "tune_up") marks the race days; at most one final.
    ``anchor`` defaults to ``race`` when there is a final race, else ``start`` (D-W46). ``sport`` = the plan's sport
    (default: the most common sport of the entries); a day of another sport keeps its own (D-W67). Every day gets a
    new id from ``new_day_id`` (default: random)."""
    if not entries:
        raise PlanApplyError(_m("plans.no_entries", "no calendar entries to make a plan from"))
    new_day_id = new_day_id or day_id_maker()
    sport = sport or _most_common([e.sport for e in sorted(entries, key=lambda e: (e.date, e.id))])
    races = dict(races or {})
    bad = sorted({k for k in races.values() if k not in RACE_KINDS})
    if bad:
        raise PlanApplyError(_m("plans.unknown_race_kind", "unknown race kind(s) {kinds} (final or tune_up)",
                                kinds=str(bad)))
    if sum(1 for k in races.values() if k == "final") > 1:
        raise PlanApplyError(_m("plans.one_final", "a plan has at most one final race"))
    has_final = any(races.get(e.id) == "final" for e in entries)
    anchor = anchor or ("race" if has_final else "start")
    if anchor not in ANCHORS:
        raise PlanApplyError(_m("plans.unknown_anchor", "unknown anchor '{anchor}' (race or start)", anchor=anchor))
    if anchor == "race" and not has_final:
        raise PlanApplyError(_m("plans.no_final_among_days", "a race-anchored plan needs a final race among its days"))
    ordered = sorted(entries, key=session_key)                  # a double day keeps its slot order (D-W190)
    first = monday(dt.date.fromisoformat(ordered[0].date))
    out = PlanFromCalendar(plan=M.Plan(id=plan_id, name=name, sport=sport, anchor=anchor, notes=notes))
    multi_ids: Dict[str, str] = {}                              # multisport sessions get the plan's own ids
    labels: Dict[int, List[Optional[str]]] = {}
    phases: Dict[int, List[Optional[str]]] = {}
    notes: Dict[int, List[Optional[str]]] = {}
    for e in ordered:
        d = dt.date.fromisoformat(e.date)
        week = (monday(d) - first).days // 7 + 1
        wd = WEEKDAYS[d.weekday()]
        did = new_day_id()
        if e.multi and e.multi.id not in multi_ids:
            multi_ids[e.multi.id] = MS.new_id(did, multi_ids.values())
        out.plan.days.append(M.PlanDay(
            id=did, week=week, weekday=wd, slot=e.slot, sport=e.sport if e.sport != sport else None, workout=e.workout, km=e.km,
            duration=e.duration, overrides=copy.deepcopy(e.overrides) or None, removed=list(e.removed) or None,
            added=copy.deepcopy(e.added) or None, local_blocks=copy.deepcopy(e.local_blocks),
            strength=e.strength, note=e.note, halfway=e.halfway, race=races.get(e.id),
            multi=dataclasses.replace(e.multi, id=multi_ids[e.multi.id]) if e.multi else None))
        out.positions[e.id] = (week, wd)
        out.day_ids[e.id] = did
        labels.setdefault(week, []).append(e.week)
        phases.setdefault(week, []).append(e.phase)
        notes.setdefault(week, []).append(e.week_note)
    weeks = max(labels)
    out.plan.weeks = weeks

    def per_week(values: Dict[int, List[Optional[str]]], what: str) -> List[Optional[str]]:
        res = []
        for w in range(1, weeks + 1):
            vals = values.get(w, [])
            if len(set(vals)) > 1:
                vs, kept = str(sorted(set(map(str, vals)))), str(vals[0])
                if what == "week label":
                    out.warnings.append(_m("plans.week_differs.label", "{name}: week {week} has entries with different "
                                           "week labels {values}; the plan keeps '{kept}'", name=name, week=w,
                                           values=vs, kept=kept))
                elif what == "week note":
                    out.warnings.append(_m("plans.week_differs.note", "{name}: week {week} has entries with different "
                                           "week notes {values}; the plan keeps '{kept}'", name=name, week=w,
                                           values=vs, kept=kept))
                else:
                    out.warnings.append(_m("plans.week_differs.phase", "{name}: week {week} has entries with different "
                                           "phases {values}; the plan keeps '{kept}'", name=name, week=w,
                                           values=vs, kept=kept))
            res.append(vals[0] if vals else None)
        return res

    out.plan.week_labels = per_week(labels, "week label")
    week_notes = per_week(notes, "week note")
    out.plan.week_notes = week_notes if any(week_notes) else None            # QoL-19: left out when unused
    week_phases = per_week(phases, "phase")
    known = [p for p in week_phases if p is not None]
    if len(set(week_phases)) <= 1:
        out.plan.phase = known[0] if known else None
    else:                              # several phases: per week; the plan's phase only where a week has none
        out.plan.week_phases = week_phases
        out.plan.phase = None if None in week_phases else _most_common(known)
    return out
