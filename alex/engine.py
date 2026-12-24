"""The engine on the block model (docs/data-model.md#blocks, WP1): sport-agnostic, no I/O.

A day (calendar entry or plan day) references a library workout and may carry ``overrides``, ``removed``,
``added`` and ``local_blocks``. ``Engine.resolve_day`` turns it into the day's resolved block tree, expands the
set blocks (patterns, recoveries, sets, skip-last-recovery), computes the fills, the halfway split and the name
(``{km}``, ``{dist}``, ``{main}``, ``{extras}``, " (edited)", " ½"). ``Engine.payload`` encodes the resolved day as a Garmin
workout with its version hash and one-line summary; ``Engine.build`` does it for many days.

Everything sport-specific (units, texts, zones, Garmin step/target encoding, set names) goes through the day's
``SportModule`` (``alex.sports``); this module never names a sport. The rules and their floating-point order are
those of ``plan.py`` before WP1: the goldens in ``tests/golden/`` hold them.

QoL-15 (D-W250, D-W255): the engine reads ``settings.units`` once and hands it to the sport module's text methods; only
text follows it (``{dist}``, step summaries, progression notes, messages). Every number stays metric.

QoL-16 (D-W282): a dated day (a calendar entry, a preview with a date) is built with the profile of its date: today's
values with every pending pace change dated on or before it laid over them (``alex.profile.profile_on``). The engine
keeps one profile per pace period (the zone cache is keyed by it); ``Day.period`` says which one a day used. Without
pending changes there is one period, today's profile, and nothing changes.

WP17 (docs/sports/README.md#the-sport-module): a session's size is what its sport says, a distance or a time, or none
(``Day.size``); the Fill steps share what the size leaves in that unit, by one arithmetic. What a step takes in seconds
and km is the sport's ``estimate``. A sport may bring block kinds of its own, which it expands into steps and repeats
(``Line``). The payload is built from the day's legs, one Garmin segment each (one leg today,
garmin-format.md#multisport).
"""
from __future__ import annotations

import copy
import dataclasses
import datetime as dt
import hashlib
import json
import math
from dataclasses import dataclass, field
from typing import Any, Callable, Dict, Iterable, List, Optional, Sequence, Tuple

from alex import messages
from alex import model as M
from alex.messages import msg as _m          # QoL-17: coded messages (language-and-units.md#api-messages)
from alex.profile import overlay, pending_changes, period_of
from alex.sports import get_sport
from alex.sports.base import (DISTANCE, FILL_REQUIRED, SIZE_FIELDS, TIME, BlockContext, Estimate, Line, NameContext, Node,
                              PatternChoice, Repeat, ResolvedTarget, SessionSize, SportModule, Step, StepEnd)
from alex.units import METRIC, MI_KM, Units, trim, units_of
from alex.util import excel_round, fmt_number, parse_hmm, parse_mmss


class EngineError(Exception):
    """A day or workout the engine can't build; the message is user-facing. ``warnings`` holds the warnings the
    day had already produced when it failed (pattern parameter warnings)."""
    warnings: List[str] = []


# Rule constants (docs/data-model.md#blocks; sport-agnostic, distances in km, times in seconds)
NO_TARGET = "none"                 # TargetRef: explicitly no target
HALFWAY_EDGE_KM = 0.1              # a halfway point this close to a step boundary is already marked
HALFWAY_SUFFIX = " ½"
ZERO_FILL_KM, ZERO_FILL_SEC = 0.005, 1.0        # fills shorter than this are left out of the payload
FILL_MIN_SLACK_KM, FILL_MIN_SLACK_SEC = 0.001, 0.5
ARRIVAL_MIN_SEC = 60                            # a shorter step after a Progression (a stride) is no finish at its target
PROGRESSION_SPLIT_M = 200                       # from here on, a Progression that ends at its target has two stages
MAX_FILLS = 2
NAME_WARN_LENGTH = 60              # longer names may be cut on the watch
DESCRIPTION_MAX = 500              # Garmin description limit (incl. the [tag:version] line)
STEP_NOTE_MAX = 200
#: Block / schema tokens (docs/schema/workspace.schema.json); not tied to a sport.
END_OF = {"Distance": "distance", "Time": "time", "Lap button": "lap", "Fill": "fill"}
REP_STEP_TYPE = "Interval"         # a set's rep step
RECOVERY_STEP_TYPE = "Recovery"    # a set's recovery and between-sets rest
REC_PCT, REC_TIME, REC_DISTANCE, REC_LAP = "% of rep", "Time", "Distance", "Lap button"
#: A pattern's recovery as one use gives it (D-W96): (recovery kind, ``Params`` field, what it is, its label, the
#: ``Recovery`` field it overrides). The first is the % of the rep; the others replace a distance, a time or a lap estimate.
PATTERN_RECOVERIES = ((REC_PCT, "recovery_pct", "a %", "Recovery %", "pct"),
                      (REC_DISTANCE, "recovery_km", "a distance", "Recovery km", "km"),
                      (REC_TIME, "recovery_time", "a time", "Recovery time", "time"),
                      (REC_LAP, "recovery_lap_km", "the lap button", "Recovery est. km (lap)", "lap_km"))
#: What a pattern's recovery is and its label, by recovery kind, for the messages (QoL-17: coded).
_REC_WHAT = {REC_PCT: _m("engine.rec_what.pct", "a %"), REC_DISTANCE: _m("engine.rec_what.distance", "a distance"),
             REC_TIME: _m("engine.rec_what.time", "a time"), REC_LAP: _m("engine.rec_what.lap", "the lap button")}
_REC_LABEL = {REC_PCT: _m("engine.rec_label.pct", "Recovery %"), REC_DISTANCE: _m("engine.rec_label.km", "Recovery km"),
              REC_TIME: _m("engine.rec_label.time", "Recovery time"),
              REC_LAP: _m("engine.rec_label.lap", "Recovery est. km (lap)")}
#: Garmin repeat-group encoding (the same for every Garmin sport).
GARMIN_REST_KEYS = ("recovery", "rest")     # steps Garmin's skipLastRestStep can skip


def fmt_km(x: float) -> str:
    return fmt_number(x)


# ----------------------------------------------------------------------------- a resolved day
@dataclass
class SetUse:
    """A set block resolved on one day."""
    block_id: Optional[str]
    set_id: str
    kind: str
    name: str
    km: float
    nodes: List[Node]
    main: bool = False
    pattern: bool = False
    choice: Optional[PatternChoice] = None
    warnings: List[str] = field(default_factory=list)


@dataclass
class Leg:
    """One part of a Garmin workout with its sport: a Garmin segment. A session has one (multisport: one per sport,
    garmin-format.md#multisport)."""
    sport: SportModule
    nodes: List[Node]


@dataclass
class Day:
    """A resolved day: what the engine needs to build the Garmin payload, the summary and the .ics event."""
    entry: Any
    workout: M.Workout
    sport: SportModule
    date: Optional[dt.date]
    km: float                               # the total km of a session sized by distance, else 0
    name: str
    main_name: str
    extras: str
    edited: bool
    type_key: str                           # the workout type, or its speed_type when the day has speed sets
    blocks: List[M.Block]
    uses: List[SetUse]
    nodes: List[Node]
    fills: List[Tuple[Step, float]]
    split: Optional[Tuple[Step, float]] = None
    halfway: str = "off"                    # off | split1 | split2 | edge | none | prog
    warnings: List[str] = field(default_factory=list)
    summary: Optional[str] = None
    units: Units = METRIC                   # QoL-15: the workspace's display units (text only)
    period: int = 0                         # QoL-16: the pace period of the day's date (0 = today's profile)
    # QoL-21 (sync.md#events): set by ``Engine.payload`` with ``summary``, for the calendar events' text only
    summary_parts: Optional[List[str]] = None   # the summary's pieces (the steps, one per line in a Google event)
    duration_s: Optional[float] = None          # the payload's estimatedDurationInSecs (the same number, never another)
    size: Optional[SessionSize] = None          # WP17: what the session is sized by; ``fills`` are in its unit
    texts: Dict[str, str] = field(default_factory=dict)   # {km}, {dist}, {size} (``SportModule.name_values``)
    profile: Optional[M.Profile] = None         # WP17: the profile of the day's date, for the sport's hooks (a swim's pool)

    @property
    def description(self) -> str:
        """The workout description with {km}, {dist} and {size} filled in (the .ics uses it as is; the payload strips
        it)."""
        return fill_texts(self.workout.description, self.texts)

    @property
    def legs(self) -> List[Leg]:
        return [Leg(self.sport, self.nodes)]

    @property
    def link(self) -> Optional[M.GarminLink]:
        return self.entry.garmin


def fill_texts(pattern: str, texts: Dict[str, str]) -> str:
    """``pattern`` with its placeholders filled in; one with nothing to say (a session without a size) goes with its
    " · "."""
    for k, v in texts.items():
        if not v:
            pattern = pattern.replace(" · {" + k + "}", "")
        pattern = pattern.replace("{" + k + "}", v)
    return pattern


# ----------------------------------------------------------------------------- block-tree helpers
def zones_of(b: M.Block) -> List[str]:
    """The zones one block names: a step's target and progression end, the target of a line of the sport's own (a set or
    a repeat has none)."""
    return [k for k in (b.target, b.progress_to) if k and k != NO_TARGET]


def iter_blocks(blocks: Sequence[M.Block]) -> Iterable[M.Block]:
    """Every block of a tree, depth first, in order."""
    for b in blocks:
        yield b
        if b.kind == "repeat" and b.blocks:
            yield from iter_blocks(b.blocks)


def find_block(blocks: List[M.Block], bid: str) -> Optional[Tuple[List[M.Block], int]]:
    for i, b in enumerate(blocks):
        if b.id == bid:
            return blocks, i
        if b.kind == "repeat" and b.blocks:
            hit = find_block(b.blocks, bid)
            if hit:
                return hit
    return None


def pattern_defaults(s: M.Set) -> Optional[M.Params]:
    """The params a new use of pattern set ``s`` starts with: its current defaults (sets, count, length, unit, the
    recovery of its own kind, rest between sets). None for a set that isn't a pattern (D-W96, D-W97). The server
    copies them into a set block written without params (the legacy workbook import, removed by D-W261, wrote them
    for each fixed set it merged into a pattern)."""
    if not s.pattern or not s.segments:
        return None
    seg = s.segments[0]
    p = M.Params(sets=s.sets or 1, reps=seg.reps, length=seg.length, unit=seg.unit or None, between_sets=s.between_sets)
    r = seg.recovery
    if r is not None:
        for by, pfield, _, _, rfield in PATTERN_RECOVERIES:
            if r.by == by and getattr(r, rfield) is not None:
                setattr(p, pfield, getattr(r, rfield))
    return p


def names_kept(days: Iterable[Tuple[Day, str]]) -> Dict[Tuple[str, int], str]:
    """Which workout has each Garmin name when two of one pace period want it: (name, period) -> version, for the live
    ``days`` (day, version), given by date. The first one, but a sport that never stops the others gives way to one that
    does (``SportModule.stops_the_rest``), and among its own sessions the one Garmin has under that name keeps it: as it
    was sent before one changed since."""
    def rank(row: Tuple[Day, str]) -> int:
        day, version = row
        g = day.link
        if day.sport.stops_the_rest():
            return 0
        if not (g and g.workout_id and g.sent_name == day.name):
            return 3
        return 1 if g.sent_version == version else 2
    out: Dict[Tuple[str, int], str] = {}
    for day, version in sorted(days, key=rank):
        out.setdefault((day.name, day.period), version)
    return out


def repeat_depth(nodes: Sequence[Node]) -> int:
    return max((repeat_depth(n.children) + isinstance(n, Repeat) for n in nodes if not isinstance(n, Step)), default=0)


def last_pass(n: Repeat) -> List[Node]:
    """The nodes of the last pass of a repeat "none after the last" (``Engine._left_out`` says there is something to leave
    out): all but the last one; when that is a repeat (a set's reps, or a repeat in a repeat), all but its last recovery."""
    last = n.children[-1]
    return [*n.children[:-1], dataclasses.replace(last, skip_last=True)] if isinstance(last, Repeat) else n.children[:-1]


class Engine:
    """Engine over one workspace. Stateless apart from caches; safe to reuse for many days."""

    def __init__(self, ws: M.Workspace):
        self.ws = ws
        self.settings = ws.settings
        self.profile = ws.profile                       # the profile of the day being built (see ``use_date``)
        self.zones: Dict[str, M.Zone] = {t.key: t for t in ws.zones}
        self.types: Dict[str, M.WorkoutType] = {t.key: t for t in ws.types}
        self._speed_base: Dict[str, M.WorkoutType] = {t.speed_type: t for t in ws.types if t.speed_type}
        self.sets: Dict[str, M.Set] = {s.id: s for s in ws.sets}
        self.workouts: Dict[str, M.Workout] = {w.id: w for w in ws.workouts}
        self._resolved: Dict[Tuple[str, str, int], ResolvedTarget] = {}
        self.units: Units = units_of(ws.settings)      # QoL-15: text only
        # QoL-16 (D-W282): a dated day uses today's profile with the pending changes dated on or before it laid over
        # it. Period n = the first n pending changes; period 0 is today's profile (and every day without a date).
        self._changes: List[M.ProfileChange] = pending_changes(ws.profile)
        self._profiles: Dict[int, M.Profile] = {0: ws.profile}
        self.period = 0

    # ------------------------------------------------------------------ the profile of a day (QoL-16)
    def period_of(self, date: Any) -> int:
        """The pace period of a date (a ``dt.date`` or ISO text; None or "" = 0, today's profile)."""
        return period_of(self._changes, date) if self._changes else 0

    def use_period(self, period: int) -> None:
        """Build what follows with the profile of pace period ``period``. The engine stays on it until the next day
        is resolved, so a caller that asks about a resolved day's steps (``est_km``, the previews) gets that day's
        paces."""
        if period not in self._profiles:
            self._profiles[period] = overlay(self.ws.profile, self._changes[:period])
        self.period = period
        self.profile = self._profiles[period]

    def use_date(self, date: Any) -> int:
        """``use_period`` for the period of ``date``; returns it."""
        p = self.period_of(date)
        if p != self.period:
            self.use_period(p)
        return p

    # ------------------------------------------------------------------ zones
    def resolved(self, key: Optional[str], sport: SportModule) -> Optional[ResolvedTarget]:
        """The zone ``key`` as sent to Garmin (None for no target), with the profile of the current period."""
        if not key or key == NO_TARGET:
            return None
        ck = (sport.key, key, self.period)
        if ck not in self._resolved:
            z = self.zones.get(key)
            if z is None:
                raise EngineError(_m("engine.unknown_zone", "unknown zone '{key}'", key=key))
            try:
                self._resolved[ck] = sport.resolve_zone(z, self.profile, self.settings)
            except ValueError as e:
                raise EngineError(messages.text_of(e))
        return self._resolved[ck]

    def is_quality(self, type_key: Optional[str]) -> bool:
        """Whether a session of this type is a quality session (D-W92): its type's ``quality``; a speed variant ("GA +
        speed") takes its base type's value, the type whose ``speed_type`` names it. No type, or an unknown one: no."""
        t = self._speed_base.get(type_key or "") or self.types.get(type_key or "")
        return bool(t and t.quality)

    def estimate(self, s: Step, sport: SportModule) -> Estimate:
        """Seconds and km of one step (a Fill step has none until it got its share: ``filled``)."""
        return Estimate() if s.end == "fill" else sport.estimate(s, self.resolved(s.target, sport), self.profile,
                                                                 self.settings)

    def est_km(self, s: Step, sport: SportModule) -> float:
        if s.end == "distance":
            return s.km
        if s.end == "lap":
            return s.lap_km
        return self.estimate(s, sport).km

    def est_sec(self, s: Step, sport: SportModule) -> float:
        return s.sec if s.end == "time" else self.estimate(s, sport).sec

    def _node_sum(self, n: Node, of: Callable[[Step], float]) -> float:
        if isinstance(n, Step):
            return of(n)
        one = sum(self._node_sum(c, of) for c in n.children)
        if isinstance(n, Line):
            return one
        last = n.children[-1]
        return one * n.reps - (self._node_sum(last.children[-1] if isinstance(last, Repeat) else last, of) if n.skip_last else 0)

    def node_km(self, n: Node, sport: SportModule) -> float:
        return self._node_sum(n, lambda s: self.est_km(s, sport))

    def node_sec(self, n: Node, sport: SportModule) -> float:
        return self._node_sum(n, lambda s: self.est_sec(s, sport))

    def _total(self, nodes: Sequence[Node], fills: Sequence[Tuple[Step, float]], size: Optional[SessionSize],
               sport: SportModule) -> Estimate:
        got = {id(s): self.filled(s, size.kind, v) for s, v in fills}
        return Estimate(sec=sum(self._node_sum(n, lambda s: self.est_sec(got.get(id(s), s), sport)) for n in nodes),
                        km=sum(self._node_sum(n, lambda s: self.est_km(got.get(id(s), s), sport)) for n in nodes))

    def totals(self, day: Day) -> Estimate:
        """What the steps of a resolved day add up to, its Fill steps included, by the sport's estimates."""
        if day.period != self.period:
            self.use_period(day.period)
        return self._total(day.nodes, day.fills, day.size, day.sport)

    @staticmethod
    def filled(s: Step, kind: str, value: float) -> Step:
        """A Fill step as the step it becomes: ``value`` km or seconds, by the kind of the session's size."""
        by_km = kind == DISTANCE
        return dataclasses.replace(s, end=kind, km=value if by_km else None, sec=None if by_km else value, value=value,
                                   unit="km" if by_km else "s")

    # ------------------------------------------------------------------ sets
    def _segment_steps(self, seg: M.Segment, length: float, unit: str, pct: Optional[float],
                       sport: SportModule) -> Tuple[Step, Optional[Step]]:
        try:
            end = sport.rep_end(length, unit)
        except ValueError as e:
            raise EngineError(messages.text_of(e))
        note = seg.note.replace("{length}", sport.length_text(length, unit, thousands=True)) if seg.note else None
        rep = Step(type=REP_STEP_TYPE, end=end.kind, km=end.km, sec=end.sec, target=seg.target or None, note=note,
                   value=end.value, unit=end.unit, source=seg)
        if end.kind == "distance" and (self.units.imperial or unit == "mi"):
            # D-W252: a rep keeps its own unit in the step text ("Interval 1000 m @ …/mi", "Interval 1 mi");
            # a metric workspace's km and m reps keep their text unchanged ("Interval 1.0 km")
            rep.label = sport.length_text(length, unit)
        r = seg.recovery
        if r is None or not r.by:
            return rep, None
        st = Step(type=RECOVERY_STEP_TYPE, end="time", target=r.target or None, note=r.note or None, recovery=True,
                  source=r)
        try:
            if r.by == REC_PCT:
                pct = float(pct)
                assert pct > 0
                st.sec = excel_round(pct / 100 * self.est_sec(rep, sport) / 5) * 5
            elif r.by == REC_TIME:
                st.sec = parse_mmss(r.time)
                assert st.sec
            elif r.by == REC_DISTANCE:
                st.end, st.km = "distance", float(r.km)
                assert st.km > 0
                if self.units.imperial:          # like a rep, a recovery distance keeps metric ("Recovery 100 m")
                    st.label = sport.distance_text(st.km)
            elif r.by == REC_LAP:
                st.end, st.lap_km = "lap", float(r.lap_km or 0)
            else:
                raise EngineError(_m("engine.recovery_by", "Recovery by must be one of {pct}, {time}, {distance}, {lap} "
                                     "(or blank for none)", pct=REC_PCT, time=REC_TIME, distance=REC_DISTANCE, lap=REC_LAP))
        except (TypeError, ValueError, AssertionError):
            if r.by == REC_PCT:
                raise EngineError(_m("engine.recovery_invalid.pct", "Recovery % missing or invalid"))
            if r.by == REC_TIME:
                raise EngineError(_m("engine.recovery_invalid.time", "Recovery time mm:ss missing or invalid"))
            if r.by == REC_DISTANCE:
                raise EngineError(_m("engine.recovery_invalid.km", "Recovery km missing or invalid"))
            raise EngineError(_m("engine.recovery_invalid.lap", "Recovery est. km (lap) missing or invalid"))
        return rep, st

    def _assemble(self, nsets: int, skip: bool, between: Optional[float],
                  segs: List[Tuple[int, Step, Optional[Step]]], sport: SportModule) -> Tuple[List[Node], float]:
        """Repeats, between-set rests and skip-last-recovery for a list of (reps, rep, recovery) segments."""
        def seg_items(reps: int, rep: Step, rec: Optional[Step]) -> List[Node]:
            steps: List[Node] = [rep] + ([rec] if rec else [])
            if reps > 1:
                return [Repeat(reps=reps, children=steps)]
            return list(steps)

        rest = None
        if between and nsets > 1:
            rest = Step(type=RECOVERY_STEP_TYPE, end="time", sec=between,
                        target=segs[0][2].target if segs[0][2] else None, note=sport.between_sets_note(), recovery=True)
        items: List[Node] = []
        if len(segs) == 1 and not rest:
            reps, rep, rec = segs[0]
            items = seg_items(reps * nsets, rep, rec)
        elif len(segs) > 1 and all(sg[0] == 1 for sg in segs) and not rest and nsets > 1:
            steps = [x for _, rep, rec in segs for x in ([rep] + ([rec] if rec else []))]
            items = [Repeat(reps=nsets, children=steps)]
        else:
            for i in range(nsets):
                for sg in segs:
                    items += seg_items(*sg)
                if rest and i < nsets - 1:
                    items.append(rest)
        if skip and items:
            last = items[-1]
            tail = last.children[-1] if isinstance(last, Repeat) else last
            if isinstance(tail, Step) and tail.recovery:
                if isinstance(last, Repeat):
                    items[-1] = Repeat(reps=last.reps, children=last.children, skip_last=True)
                else:
                    items.pop()
        km = 0.0
        for it in items:
            km += self.node_km(it, sport)
        return items, km

    def set_use(self, set_id: str, params: Optional[M.Params], sport: SportModule,
                block_id: Optional[str] = None, main: bool = False) -> SetUse:
        """A library set with a block's (and day's) params: its name, km and executable nodes."""
        s = self.sets.get(set_id)
        if s is None:
            raise EngineError(_m("engine.unknown_set", "unknown set '{id}'", id=set_id))
        p = params or M.Params()
        warnings: List[str] = []
        choice = None
        if s.pattern:
            seg = s.segments[0]
            rec_by = seg.recovery.by if seg.recovery else ""
            nsets = p.sets if p.sets is not None else (s.sets or 1)
            # the definition holds the defaults (D-W96): a block gives the count where the set is used
            reps = p.reps if p.reps is not None else (seg.reps if seg.reps is not None else 1)
            length = p.length if p.length is not None else seg.length
            if length is None:
                raise EngineError(_m("engine.enter_length", "enter a Length for {name}", name=s.name))
            unit = p.unit or seg.unit
            for by, pfield, what, label, _ in PATTERN_RECOVERIES:
                if getattr(p, pfield) is not None and rec_by != by:
                    raise EngineError(_m("engine.recovery_not_kind", "{name}'s recovery isn't {what}; leave {label} blank",
                                         name=s.name, what=_REC_WHAT[by], label=_REC_LABEL[by]))
            if p.recovery_pct is not None:
                pct = float(p.recovery_pct)
                if not pct > 0:
                    raise EngineError(_m("engine.recovery_pct_number", "Recovery % must be a number"))
            elif rec_by == REC_PCT:
                pct = seg.recovery.pct
                if not pct:
                    raise EngineError(_m("engine.enter_recovery_pct", "enter a Recovery % (the {name} pattern has no default)",
                                         name=s.name))
            else:
                pct = None
            length = float(length)
            choice = PatternChoice(sets=nsets, reps=reps, length=length, unit=unit, recovery_pct=pct)
            if p.recovery_pct is not None:
                warnings = sport.pattern_choice_warnings(s, choice)
            given = {rfield: getattr(p, pfield) for _, pfield, _, _, rfield in PATTERN_RECOVERIES[1:]
                     if getattr(p, pfield) is not None}
            used = dataclasses.replace(seg, recovery=dataclasses.replace(seg.recovery, **given)) if given else seg
            segs = [(reps,) + self._segment_steps(used, length, unit, pct, sport)]
            name = sport.pattern_name(s, choice, seg.recovery.pct if seg.recovery else None, self.zones)
            between_text = p.between_sets if p.between_sets is not None else s.between_sets
        else:
            if any(getattr(p, f_.name) is not None for f_ in dataclasses.fields(M.Params)):
                raise EngineError(_m("engine.params_pattern_only", "Sets/Reps/Length/Unit/Recovery % only apply to a pattern set"))
            between_text = s.between_sets
            nsets = s.sets or 1
            segs = []
            for seg in s.segments:
                pct = seg.recovery.pct if seg.recovery else None
                segs.append((int(seg.reps),) + self._segment_steps(seg, float(seg.length), seg.unit, pct, sport))
            name = s.name_override or sport.set_auto_name(s, self.zones)
        try:
            between = parse_mmss(between_text)
        except ValueError as e:
            raise EngineError(messages.text_of(e))
        nodes, km = self._assemble(nsets, s.skip_last_recovery, between, segs, sport)
        return SetUse(block_id=block_id, set_id=set_id, kind=s.kind, name=name, km=km, nodes=nodes, main=main,
                      pattern=s.pattern, choice=choice, warnings=warnings)

    # ------------------------------------------------------------------ days
    @staticmethod
    def _apply_override(b: M.Block, ov: M.BlockOverride) -> None:
        given = {f.name: getattr(ov, f.name) for f in dataclasses.fields(M.BlockOverride)
                 if getattr(ov, f.name) is not None}
        if b.kind == "set":
            if set(given) - {"set", "params"}:
                raise EngineError(_m("engine.override_set", "block {id} is a set: only its set and params can change", id=b.id))
            if ov.set is not None:                      # set swap: params stand alone
                b.set, b.params = ov.set, copy.deepcopy(ov.params)
            elif ov.params is not None:                 # params merge over the block's
                base = b.params or M.Params()
                b.params = M.Params(**{f.name: (getattr(ov.params, f.name) if getattr(ov.params, f.name) is not None
                                                else getattr(base, f.name)) for f in dataclasses.fields(M.Params)})
        elif b.kind == "repeat":
            if set(given) - {"reps"}:
                raise EngineError(_m("engine.override_repeat", "block {id} is a repeat: only its reps can change", id=b.id))
            if ov.reps is not None:
                b.reps = ov.reps
        else:                                           # a step, or a sport's own kind: the sport says which fields it
            if b.kind == "step" and set(given) & {"set", "params", "reps"}:                      # has (validated)
                raise EngineError(_m("engine.override_step", "block {id} is a step: set, params and reps don't apply",
                                     id=b.id))
            for k, v in given.items():
                if k != "type" or b.kind != "step":         # a step's type never changes on a day (validated)
                    setattr(b, k, copy.deepcopy(v))

    def _own_target(self, b: M.Block, wtype: Optional[M.WorkoutType], sport: SportModule) -> Optional[str]:
        """The zone a step has: its own, else its type's default one; None for no target."""
        if b.target is None:
            return wtype.default_zone if wtype and b.type not in sport.steps_without_zone() else None
        return None if b.target == NO_TARGET else b.target

    def _step(self, b: M.Block, wtype: Optional[M.WorkoutType], sport: SportModule) -> Step:
        if b.ends not in END_OF:
            raise EngineError(_m("engine.ends_by", "block {id}: Ends by must be Distance, Time, Lap button or Fill", id=b.id))
        end = END_OF[b.ends]
        s = Step(type=b.type, end=end, target=self._own_target(b, wtype, sport), progress_to=b.progress_to, note=b.note, id=b.id, source=b)
        try:
            if end == "fill":
                s.share = 1.0 if b.share is None else float(b.share)
            else:
                e = sport.step_end(b)
                s.value, s.unit = e.value, e.unit
                if end == "distance":
                    s.km = e.km
                    assert s.km > 0
                elif end == "time":
                    s.sec = e.sec
                    assert s.sec
                else:
                    s.lap_km = e.km
        except (TypeError, ValueError, AssertionError):
            raise EngineError(_m("engine.end_value", "block {id}: missing or invalid value for '{ends}'", id=b.id,
                                 ends=b.ends))
        return s

    @staticmethod
    def _left_out(block: M.Block, last: Node, sport: SportModule) -> bool:
        """Whether a repeat "none after the last" leaves something out of its last pass, when it ends with ``block``, whose
        last node is ``last``. A step (or a line) is left out as it is; of a set or a repeat, only the recovery it ends
        with, so nothing when it ends with a rep (``SportModule.skips_a_last_rep`` apart)."""
        def rest(n: Node) -> bool:
            try:
                return isinstance(n, Step) and (n.recovery or sport.garmin_step_type(n.type)["stepTypeKey"] in GARMIN_REST_KEYS)
            except ValueError:
                return False
        if isinstance(last, Repeat):
            return not last.skip_last and rest(last.children[-1])
        return block.kind != "set" or sport.skips_a_last_rep() or rest(last)

    def skips_nothing(self, b: M.Block, sport: SportModule) -> bool:
        """A repeat block "none after the last" that ends with no recovery to leave out (the validator says so)."""
        if not b.skip_last or not b.blocks:
            return False
        last = b.blocks[-1]
        try:
            if last.kind == "set":
                return not self._left_out(last, self.set_use(last.set, last.params, sport).nodes[-1], sport)
        except EngineError:                             # said where the set is checked
            return False
        if last.kind != "repeat" or not last.blocks or last.blocks[-1].kind != "step":
            return False
        inner = Repeat(reps=last.reps or 1, children=[Step(type=last.blocks[-1].type, end="time")], skip_last=bool(last.skip_last))
        return not self._left_out(last, inner, sport)

    def _nodes(self, blocks: Sequence[M.Block], uses: Dict[str, SetUse], wtype: Optional[M.WorkoutType],
               sport: SportModule, ctx: BlockContext) -> List[Node]:
        out: List[Node] = []
        for i, b in enumerate(blocks):
            if b.kind == "step":
                out.append(sport.finish_step(self._step(b, wtype, sport), ctx))
            elif b.kind == "set":
                out += uses[b.id].nodes
            elif b.kind == "repeat":
                if not b.blocks:
                    raise EngineError(_m("engine.repeat_empty", "repeat {id} has no blocks", id=b.id))
                if not b.reps or b.reps < 1:
                    raise EngineError(_m("engine.repeat_reps", "repeat {id} needs Reps", id=b.id))
                inside = self._nodes(b.blocks, uses, wtype, sport, dataclasses.replace(ctx, in_repeat=True))
                skip = bool(b.skip_last) and self._left_out(b.blocks[-1], inside[-1], sport)
                out.append(Repeat(reps=int(b.reps), children=inside, skip_last=skip, id=b.id))
            elif b.kind in sport.block_kinds():
                own = dataclasses.replace(ctx, last=not ctx.in_repeat and i == len(blocks) - 1,
                                          later=tuple(x.kind for x in blocks[i + 1:]))
                try:
                    out.append(Line(text=sport.block_text(b, own), children=sport.expand_block(b, own), id=b.id))
                except ValueError as e:
                    raise EngineError(messages.text_of(e))
            else:
                raise EngineError(_m("engine.unknown_kind", "block {id}: unknown kind '{kind}'", id=b.id, kind=b.kind))
        return out

    def _fixed(self, blocks: Sequence[M.Block], nodes: Sequence[Node], nodes_by_id: Dict[str, Node],
               uses: Dict[str, SetUse], sport: SportModule, kind: str) -> float:
        """Estimated km (or seconds, by the session's size ``kind``) of everything but the fills: the steps (each step x
        the times it runs, in block order), then the sets (in block order), as plan.py added them.

        A repeat without its last recovery that ends with a set leaves out the set's last step only, as the payload does
        (D-W432; plan.py left the whole set out, so the Fill came out too long). A sport sized by time first, or whose
        repeats nest, counts ``nodes``, what the payload sends; the others keep plan.py's order of adding, so that every
        other session stays the same to the last digit."""
        amount = self.node_km if kind == DISTANCE else self.node_sec
        if sport.size_kind() == TIME or sport.max_repeat_depth() > 1:
            return sum(amount(n, sport) for n in nodes if not (isinstance(n, Step) and n.end == "fill"))
        steps_fixed = [0.0]
        sets_fixed: List[float] = []

        def walk(bl: Sequence[M.Block], times: int) -> None:
            for i, b in enumerate(bl):
                if b.kind == "set":
                    u = uses[b.id]
                    sets_fixed.append((u.km if kind == DISTANCE else sum(self.node_sec(n, sport) for n in u.nodes)) * times)
                elif b.kind != "repeat":
                    steps_fixed[0] += amount(nodes_by_id[b.id], sport) * times
                else:
                    reps = int(b.reps)
                    n = len(b.blocks)
                    for j, c in enumerate(b.blocks):
                        short = j == n - 1 and b.skip_last
                        walk([c], times * (reps - 1 if short else reps))
                        if short and c.kind == "set" and len(uses[c.id].nodes) > 1:     # the last pass: all but its end
                            sets_fixed.append(sum(amount(x, sport) for x in uses[c.id].nodes[:-1]) * times)
        walk(blocks, 1)
        return steps_fixed[0] + sum(sets_fixed)

    def _size(self, day: Any, sport: SportModule) -> Optional[SessionSize]:
        """The session's size, by the field its sport reads it from (``km``, ``duration``); None when it has none."""
        given = [(k, getattr(day, SIZE_FIELDS[k], None)) for k in sport.size_kinds()]
        given = [(k, v) for k, v in given if v not in (None, "")]
        if len(given) > 1:
            raise EngineError(_m("engine.two_sizes", "give a duration or a distance, not both"))
        if not given:
            return None
        kind, v = given[0]
        try:
            return SessionSize(kind, float(v) if kind == DISTANCE else float(parse_hmm(v)))
        except ValueError as e:
            raise EngineError(messages.text_of(e))

    def _size_missing(self, sport: SportModule, wo: M.Workout) -> EngineError:
        return EngineError(_m("engine.km_missing", "{label} missing", label=sport.size_label(sport.session_fields(wo),
                                                                                             self.units)))

    def fill_shares(self, wo: M.Workout, sport: SportModule, fills: List[Step], fixed: float,
                    size: SessionSize) -> List[Tuple[Step, float]]:
        """What each Fill step gets of the size once the fixed steps are taken off, in the size's unit (km, or whole
        seconds: Garmin takes no other)."""
        rules = sport.fill_rules(size.kind, self.settings)
        total = size.value
        by_km = size.kind == DISTANCE
        parts = [s.share for s in fills] if len(fills) > 1 else [1.0]
        fr = rules.round_to

        def split(of: float) -> List[float]:
            rem = of - fixed if by_km else float(excel_round(of - fixed))
            if len(fills) == 1:
                return [rem]
            first = excel_round(rem * parts[0] / sum(parts) / fr) * fr
            return [first, rem - first]
        vals = split(total)
        fmin = wo.fill_min_km if by_km and wo.fill_min_km is not None else rules.minimum
        slack = FILL_MIN_SLACK_KM if by_km else FILL_MIN_SLACK_SEC

        def least(unit: float) -> float:
            """The smallest size, in whole ``unit``s, from which every Fill gets its minimum: the shares and the rounding
            of the first one count, so down from a size that is surely enough to the last one that still is."""
            n = math.ceil((fixed + (fmin + fr / 2) * sum(parts) / min(parts)) / unit) + 1
            while n > 1 and min(split(round((n - 1) * unit, 6))) >= fmin - slack:
                n -= 1
            return round(n * unit, 6)
        for s, v in zip(fills, vals):
            if v < fmin - slack:
                u = self.units
                if not by_km:           # the same message in the size's own texts, the need rounded up to a minute
                    def text(sec: float) -> str:
                        return sport.size_text(SessionSize(size.kind, sec), u)
                    raise EngineError(_m("engine.fill_short_units", "{name} at {total} leaves {left} for the {step} "
                                         "(minimum {min}); use at least {need}", name=wo.name, total=text(total),
                                         left=text(v), step=s.type.lower(), min=text(fmin),
                                         need=text(least(60))))
                if u.imperial:          # QoL-15: the same message in miles
                    raise EngineError(_m("engine.fill_short_units", "{name} at {total} leaves {left} for the {step} "
                                         "(minimum {min}); use at least {need}", name=wo.name, total=u.dist(total, 2),
                                         left=u.dist(v, 2), step=s.type.lower(), min=u.dist(fmin, 2),
                                         need=u.dist(least(MI_KM / 100), 2)))
                raise EngineError(_m("engine.fill_short", "{name} at {total} km leaves {left} km for the {step} "
                                     "(minimum {min}); use at least {need} km", name=wo.name, total=fmt_km(total),
                                     left=trim(v, 2), step=s.type.lower(), min=f"{fmin:g}", need=f"{least(0.1):.1f}"))
        return list(zip(fills, vals))

    def _halfway(self, day: Day) -> str:
        """Find the Fill step that contains the day's halfway point and mark it for a split.
        Within HALFWAY_EDGE_KM of a step boundary the existing step change marks it already."""
        if any(b.kind == "step" and b.progress_to for b in iter_blocks(day.blocks)):
            return "prog"
        fills = {id(s): (i, v) for i, (s, v) in enumerate(day.fills, start=1)}
        spans, cum = {}, 0.0
        for n in day.nodes:
            if isinstance(n, Step) and n.end == "fill":
                i, v = fills[id(n)]
                spans[i] = (n, cum, v)
                cum += v
            else:
                cum += self.node_km(n, day.sport)
        h = day.km / 2
        edges = []
        for i in (1, 2):
            if i in spans:
                s, a, v = spans[i]
                if a + HALFWAY_EDGE_KM < h < a + v - HALFWAY_EDGE_KM:
                    day.split = (s, h - a)
                    return f"split{i}"
                edges += [a, a + v]
        return "edge" if any(abs(h - e) <= HALFWAY_EDGE_KM for e in edges) else "none"

    def resolve_day(self, day: Any, halfway: Optional[bool] = None) -> Day:
        """A calendar entry or plan day -> ``Day``. ``halfway`` overrides the day's own setting when given.
        Raises ``EngineError`` (user-facing message) when the day can't be built. A dated day is built with the
        profile of its date (QoL-16, D-W282); a plan day (no date) with today's."""
        self.use_date(getattr(day, "date", None))
        wo = self.workouts.get(day.workout)
        if wo is None:
            raise EngineError(_m("engine.unknown_workout", "unknown workout '{id}'", id=day.workout))
        try:
            sport = get_sport(getattr(day, "sport", None) or wo.sport)
        except KeyError as e:
            raise EngineError(e.args[0] if isinstance(e.args[0], str) else str(e.args[0]))
        wtype = self.types.get(wo.type)
        size = self._size(day, sport)
        if size is None and sport.fill_use() == FILL_REQUIRED:      # optional on a plan day (D-W67); building it needs it
            raise self._size_missing(sport, wo)
        overrides: Dict[str, M.BlockOverride] = dict(day.overrides or {})
        removed: List[str] = list(day.removed or [])
        added: List[M.AddedBlock] = list(day.added or [])
        local = getattr(day, "local_blocks", None)
        lib_index = {b.id: b for b in iter_blocks(wo.blocks)}
        tree: List[M.Block] = copy.deepcopy(local if local is not None else wo.blocks)
        edited = local is not None
        filled_in = self._fills_in_target(day, wo, wtype, sport)

        # 1. added blocks, right after their 'after' block (several with one 'after' keep their order)
        placed: Dict[Optional[str], int] = {}
        for ab in added:
            blk = copy.deepcopy(ab.block)
            if ab.after is None:
                lst, idx = tree, -1
            else:
                hit = find_block(tree, ab.after)
                if hit is None:
                    raise EngineError(_m("engine.added_after", "an added block goes after block '{id}', which the workout "
                                         "doesn't have", id=ab.after))
                lst, idx = hit
            n = placed.get(ab.after, 0)
            lst.insert(idx + 1 + n, blk)
            placed[ab.after] = n + 1
            if blk.kind != "set":
                edited = True
        # 2. overrides
        for bid, ov in overrides.items():
            hit = find_block(tree, bid)
            if hit is None:
                raise EngineError(_m("engine.override_missing", "an override names block '{id}', which the workout "
                                     "doesn't have", id=bid))
            b = hit[0][hit[1]]
            if b.kind != "set" and not filled_in:
                edited = True
            self._apply_override(b, ov)
        # 3. extras: what the day changes in the non-main set blocks, in block order (removed ones included)
        uses: Dict[str, SetUse] = {}
        lib_names: Dict[str, Optional[str]] = {}

        def lib_name(bid: str) -> Optional[str]:
            if bid not in lib_names:
                lb = lib_index[bid]
                try:
                    lib_names[bid] = self.set_use(lb.set, lb.params, sport).name
                except EngineError:
                    lib_names[bid] = None
            return lib_names[bid]

        def use_of(b: M.Block) -> SetUse:
            if b.id not in uses:
                uses[b.id] = self.set_use(b.set, b.params, sport, block_id=b.id, main=bool(b.main))
            return uses[b.id]

        removed_set = set(removed)
        for bid in removed:
            hit = find_block(tree, bid)
            if hit is None:
                raise EngineError(_m("engine.removed_missing", "block '{id}' is removed but the workout doesn't have it",
                                     id=bid))
            b = hit[0][hit[1]]
            if b.kind != "set" or b.main:
                edited = True
        extras = ""
        tree_ids = set()
        for b in iter_blocks(tree):
            tree_ids.add(b.id)
            if b.kind != "set" or b.main:
                continue
            if b.id in removed_set:
                lb = lib_index.get(b.id, b)
                ls = self.sets.get(lb.set)
                extras += sport.extras_removed_text(ls.kind if ls else "")
            elif b.id not in lib_index:
                extras += sport.extras_added_text(use_of(b).name)
            elif use_of(b).name != lib_name(b.id):
                extras += sport.extras_added_text(use_of(b).name)
        if local is not None:          # library sets the day-local copy left out
            for lb in iter_blocks(wo.blocks):
                if lb.kind == "set" and not lb.main and lb.id not in tree_ids:
                    ls = self.sets.get(lb.set)
                    extras += sport.extras_removed_text(ls.kind if ls else "")
        # 4. removal
        for bid in removed:
            lst, i = find_block(tree, bid)
            del lst[i]
        # 5. set uses (main first in error order is not guaranteed; first error wins)
        main_use = None
        set_uses: List[SetUse] = []
        for b in iter_blocks(tree):
            if b.kind == "set":
                u = use_of(b)
                set_uses.append(u)
                if b.main and main_use is None:
                    main_use = u
        if edited:
            extras += sport.edited_text()
        pending = [w for u in set_uses for w in u.warnings]
        try:
            return self._finish(day, wo, sport, wtype, size, tree, uses, set_uses, main_use, extras, edited, pending,
                                halfway)
        except EngineError as e:
            e.warnings = pending          # plan.py had already recorded them when a later rule failed
            raise

    def _fills_in_target(self, day: Any, wo: M.Workout, wtype: Optional[M.WorkoutType], sport: SportModule) -> bool:
        """WP17 M8: whether all a leg of a multisport session changes is the target of a one-step workout that has none
        (``SportModule.race_target_block``): the zone of a race, which the workout left to the day. Its name then doesn't
        say it was edited. Never for a session of its own."""
        overrides = day.overrides or {}
        if getattr(day, "multi", None) is None or len(overrides) != 1 or day.removed or day.added \
                or getattr(day, "local_blocks", None) is not None:
            return False
        block = sport.race_target_block(wo)
        ov = overrides.get(block.id) if block is not None else None
        if ov is None or [f.name for f in dataclasses.fields(ov) if getattr(ov, f.name) is not None] != ["target"]:
            return False
        return self._own_target(block, wtype, sport) is None

    def _finish(self, day: Any, wo: M.Workout, sport: SportModule, wtype: Optional[M.WorkoutType],
                size: Optional[SessionSize], tree: List[M.Block], uses: Dict[str, SetUse], set_uses: List[SetUse],
                main_use: Optional[SetUse], extras: str, edited: bool, pending: List[str],
                halfway: Optional[bool]) -> Day:
        own_name = sport.own_name(wo, extras)
        if extras and own_name is None and "{extras}" not in wo.name_pattern:
            raise EngineError(_m("engine.add_extras", "add {extras} to the name pattern of {name}", extras="{extras}",
                                 name=wo.name))
        # 6. executable nodes, fills
        nodes = self._nodes(tree, uses, wtype, sport,
                            BlockContext(ws=self.ws, profile=self.profile, workout=wo, units=self.units))
        if repeat_depth(nodes) > sport.max_repeat_depth():
            raise EngineError(_m("engine.repeat_depth", "repeats nest {depth} deep (a repeat or a set inside a repeat); "
                                 "at most {max} allowed", depth=repeat_depth(nodes), max=sport.max_repeat_depth()))

        def nested_fill(ns: Sequence[Node]) -> bool:
            return any(n.end == "fill" if isinstance(n, Step) else nested_fill(n.children) for n in ns)
        if any(not isinstance(n, Step) and nested_fill(n.children) for n in nodes):
            raise EngineError(_m("engine.fill_in_repeat", "a Fill step can't be inside a repeat group"))
        fills = [n for n in nodes if isinstance(n, Step) and n.end == "fill"]
        if len(fills) > MAX_FILLS:
            raise EngineError(_m("engine.two_fills", "template {name}: at most two Fill steps", name=wo.name))
        for n in nodes:
            if isinstance(n, Step) and n.progress_to and n.end != "fill":
                raise EngineError(_m("engine.progression_fill", "block {id}: a Progression step must end by Fill", id=n.id))
        nodes_by_id: Dict[str, Node] = {}

        def collect(ns: Sequence[Node]) -> None:
            for n in ns:
                if isinstance(n, Repeat):
                    collect(n.children)
                elif n.id:
                    nodes_by_id[n.id] = n
        collect(nodes)
        if not fills and sport.fill_use() == FILL_REQUIRED:
            raise EngineError(_m("engine.no_fill", "template {name} has no Fill step", name=wo.name))
        if fills and size is None:
            raise self._size_missing(sport, wo)
        fill_vals = (self.fill_shares(wo, sport, fills, self._fixed(tree, nodes, nodes_by_id, uses, sport, size.kind), size)
                     if fills else [])

        main_name = main_use.name if main_use else ""
        texts = sport.name_values(size, lambda: self._total(nodes, fill_vals, size, sport), self.units,
                                  NameContext(self.ws, self.profile, dataclasses.replace(wo, blocks=tree), nodes))
        name = self.settings.garmin_prefix + (own_name if own_name is not None else sport.joined_name(fill_texts(
            wo.name_pattern, texts).replace("{main}", main_name).replace("{extras}", extras)))
        km = size.value if size is not None and size.kind == DISTANCE else 0.0
        type_key = wo.type
        if wtype and wtype.speed_type and any(u.kind in sport.speed_kinds() for u in set_uses):
            type_key = wtype.speed_type
        date = getattr(day, "date", None)
        if isinstance(date, str) and date:
            date = dt.date.fromisoformat(date)
        out = Day(entry=day, workout=wo, sport=sport, date=date, km=km, name=name, main_name=main_name,
                  extras=extras, edited=edited, type_key=type_key, blocks=tree, uses=set_uses, nodes=nodes,
                  fills=fill_vals, warnings=list(pending), units=self.units, period=self.period, size=size, texts=texts,
                  profile=self.profile)
        hv = halfway if halfway is not None else getattr(day, "halfway", None)
        asked = hv is not None                  # the day turns halfway on itself (not the workout's default)
        if hv is None:
            hv = wo.halfway
        if hv and sport.halfway_split() and km:
            out.halfway = self._halfway(out)
            # D-W198: no split possible is only worth a warning when the day asked for one; with the workout's default
            # (on for every workout since D-W160) an interval day simply isn't split
            if out.halfway == "none" and asked:
                out.warnings.append(_m("engine.halfway_in_sets", "halfway falls in the sets, so there's nothing to split"))
            elif out.halfway == "prog" and asked:
                out.warnings.append(_m("engine.halfway_progression", "no halfway split on a progression run"))
            elif out.split:
                out.name += HALFWAY_SUFFIX
        return out

    def _arrives_next(self, day: Day, s: Step, nodes: Sequence[Node], goal: float, sport: SportModule) -> bool:
        """Whether what comes right after the Progression ``s`` (``nodes``: the rest of its leg, as it is on that day) is the
        arrival at its target: the first step sent has a pace at ``goal`` (s/km) or faster, whatever its zone is sent as,
        and lasts ``ARRIVAL_MIN_SEC`` or more (strides are faster, but no finish)."""
        fills = {id(f): self.filled(f, day.size.kind, v) for f, v in day.fills}

        def first(ns: Sequence[Node]) -> Optional[Step]:
            for n in ns:
                if not isinstance(n, Step):
                    hit = first(last_pass(n) if isinstance(n, Repeat) and n.skip_last and n.reps == 1 else n.children)
                    if hit is not None:
                        return hit
                elif n.end != "fill" or fills[id(n)].value >= ZERO_FILL_KM:
                    return n
            return None
        nxt = first(nodes)
        if nxt is None or not nxt.target or nxt.target == NO_TARGET:
            return False
        try:
            pace = sport.progression_definition(self.zones[nxt.target], self.profile, self.settings).centre
        except (KeyError, ValueError):                  # a zone without a pace
            return False
        return pace <= goal + 0.05 and self.est_sec(fills.get(id(nxt), nxt), sport) >= ARRIVAL_MIN_SEC

    # ------------------------------------------------------------------ Garmin payload
    def payload(self, day: Day, trace: Optional[List[Dict[str, Any]]] = None) -> Tuple[Dict[str, Any], str, str]:
        """Garmin payload, its version hash and a one-line summary for one resolved day (also sets day.summary, and
        for the calendar events day.summary_parts and day.duration_s, QoL-21).

        ``trace`` (WP4, the preview endpoints): when a list is given, one dict per summary piece is appended to it:
        ``{"text", "km", "sec", "first", "last"}`` where ``out[first:last]`` are the top-level Garmin steps that piece
        produced (a halfway split gives two pieces, a progression one piece for its stages). Nothing else changes.
        The payload uses the profile of the day's pace period (QoL-16)."""
        if day.period != self.period:
            self.use_period(day.period)
        sport = day.sport
        fill_vals = {id(s): v for s, v in day.fills}
        by_km = day.size is None or day.size.kind == DISTANCE
        got = {id(s): self.filled(s, day.size.kind, v) for s, v in day.fills}
        order, groups, secs = [0], [0], [0.0]
        summary: List[str] = []

        units = self.units if self.units.imperial else None      # None: the metric text, byte for byte

        def step_text(s: Step) -> str:
            s = got.get(id(s), s)
            if s.label is not None:
                label = s.label
            elif s.end == "distance":
                label = sport.distance_text(s.km, units)
            elif s.end == "time":
                label = sport.duration_text(s.sec)
            elif s.end == "reps":
                label = sport.reps_text(s.value)
            else:
                label = sport.lap_text()
            rt = self.resolved(s.target, sport)
            tt = sport.target_text(sport.step_target(s, rt), units)
            who = self.zones[s.target].name if s.target and rt is not None and rt.kind == "None" else s.type
            return f"{who} {label}" + (f" {tt}" if tt else "")

        def node_text(n: Node) -> str:
            if isinstance(n, Step):
                return step_text(n)
            if isinstance(n, Line):
                return n.text
            return (f"{n.reps} × [" + ", ".join(node_text(c) for c in n.children) + "]"
                    + (" (none after the last)" if n.skip_last else ""))

        def step_json(s: Step, child: Optional[int] = None) -> Dict[str, Any]:
            s = got.get(id(s), s)
            order[0] += 1
            try:
                st = sport.garmin_step_type(s.type)
            except ValueError as e:
                raise EngineError(messages.text_of(e))
            j: Dict[str, Any] = {"type": "ExecutableStepDTO", "stepOrder": order[0], "stepType": st}
            secs[0] += self.estimate(s, sport).sec
            try:
                j.update(sport.garmin_end_condition(s.step_end()))
                rt = sport.step_target(s, self.resolved(s.target, sport))
                j.update(sport.garmin_target(rt))
                j.update(sport.garmin_step_extras(s))
            except ValueError as e:
                raise EngineError(messages.text_of(e))
            note = s.note or (rt.name if rt is not None else None)      # a zone that sends nothing: its name, where
            if note:                                                    # the sport wants it on the watch
                j["description"] = note[:STEP_NOTE_MAX]
            if child is not None:
                j["childStepId"] = child
            return j

        def group_json(count: int, children: List[Node], skip_last: bool) -> Dict[str, Any]:
            order[0] += 1
            groups[0] += 1
            gid = groups[0]
            g = {"type": "RepeatGroupDTO", "stepOrder": order[0],
                 "stepType": {"stepTypeId": 6, "stepTypeKey": "repeat", "displayOrder": 6},
                 "childStepId": gid, "numberOfIterations": count,
                 "endCondition": {"conditionTypeId": 7, "conditionTypeKey": "iterations", "displayOrder": 7, "displayable": False},
                 "endConditionValue": float(count), "smartRepeat": False, "workoutSteps": []}
            if skip_last:
                g["skipLastRestStep"] = True      # Garmin's own "skip last recovery" switch
            before = secs[0]
            for c in children[:-1]:
                g["workoutSteps"] += emit(c, gid)
            mid = secs[0]
            g["workoutSteps"] += emit(children[-1], gid)
            per, last = secs[0] - before, secs[0] - mid
            secs[0] = before + per * count - (last if skip_last else 0)
            return g

        def emit(n: Node, child: Optional[int]) -> List[Dict[str, Any]]:
            if isinstance(n, Step):
                return [step_json(n, child)]
            if isinstance(n, Line):
                return [j for c in n.children for j in emit(c, child)]
            reps, skip, last = n.reps, n.skip_last, n.children[-1]
            if repeat_depth(n.children) and not sport.sends_nested_repeats():
                return [j for i in range(reps) for c in (last_pass(n) if skip and i == reps - 1 else n.children)
                        for j in emit(c, child)]
            native = (skip and isinstance(last, Step)
                      and sport.garmin_step_type(last.type)["stepTypeKey"] in GARMIN_REST_KEYS)
            if reps >= 2 and (native or not skip):
                return [group_json(reps, n.children, native)]   # e.g. 8 × [1000 m, jog], skip last recovery
            out: List[Dict[str, Any]] = []
            full = reps - 1 if skip else reps        # fallback: complete passes, then a last pass without its last step
            if full >= 2:
                out.append(group_json(full, n.children, False))
            elif full == 1:
                for c in n.children:
                    out += emit(c, child)
            if skip:
                for c in last_pass(n):
                    out += emit(c, child)
            return out

        def progression(s: Step, km: float, after: Sequence[Node]) -> Tuple[List[Dict[str, Any]], str]:
            """The stages of a Progression and its summary. It always gets the run to its target: when the next step runs
            there (``_arrives_next``), the stages lead up to it; otherwise the last stage is at the target."""
            try:
                a = sport.progression_definition(self.zones[s.target], self.profile, self.settings)
                b = sport.progression_definition(self.zones[s.progress_to], self.profile, self.settings)
            except (KeyError, ValueError) as e:
                raise EngineError(_m("engine.progression_zones", "a Progression step needs two zones with a pace definition "
                                     "({detail})", detail=str(e) if isinstance(e, KeyError) else messages.text_of(e)))
            n = max(1, int(excel_round(km / self.settings.progression_stage_km)))
            total_m = int(round(km * 100) * 10)
            whole = n                                     # stage i of n is i / whole of the way
            if not self._arrives_next(day, s, after, b.centre, sport):
                n = max(n, 2) if total_m >= PROGRESSION_SPLIT_M else 1
                whole = n - 1
            each = int(round(total_m / n / 10) * 10)
            steps, centres = [], []
            for i in range(n):
                t = b if i == whole or not whole else sport.interpolate_targets(a, b, i, whole)
                meters = each if i < n - 1 else total_m - each * (n - 1)
                order[0] += 1
                j = {"type": "ExecutableStepDTO", "stepOrder": order[0], "stepType": sport.garmin_step_type(s.type)}
                j.update(sport.garmin_end_condition(StepEnd("distance", km=meters / 1000)))
                j.update(sport.garmin_target(t))
                j["description"] = sport.progression_stage_note(i, n, t.centre, units)
                steps.append(j)
                secs[0] += meters / 1000 * t.centre
                centres.append(t.centre)
            return steps, sport.progression_summary(km, n, centres[0], centres[-1], units)

        segments: List[Dict[str, Any]] = []
        out: List[Dict[str, Any]] = []             # the steps of the leg being built; ``done`` = those of the legs before
        done = 0

        def mark(text: str, km: float, first: int, sec0: float) -> None:
            if trace is not None:
                trace.append({"text": text, "km": km, "sec": secs[0] - sec0, "first": done + first,
                              "last": done + len(out)})

        for leg in day.legs:
            sport, out = leg.sport, []
            for at, n in enumerate(leg.nodes, start=1):
                first, sec0 = len(out), secs[0]
                if not isinstance(n, Step):
                    out += emit(n, None)
                    summary.append(node_text(n))
                    mark(summary[-1], self.node_km(n, sport), first, sec0)
                    continue
                if n.end == "fill" and fill_vals[id(n)] < (ZERO_FILL_KM if by_km else ZERO_FILL_SEC):
                    continue  # zero-length warm-up/cool-down (fill minimum 0)
                if day.split and day.split[0] is n:      # halfway: the same step twice, split at the half
                    a = day.split[1]
                    for part in (a, fill_vals[id(n)] - a):
                        first, sec0 = len(out), secs[0]
                        half = self.filled(n, DISTANCE, part)
                        out.append(step_json(half))
                        summary.append(step_text(half))
                        mark(summary[-1], part, first, sec0)
                    continue
                if n.progress_to:
                    js, txt = progression(n, fill_vals[id(n)], leg.nodes[at:])
                    out += js
                    summary.append(txt)
                    mark(txt, fill_vals[id(n)], first, sec0)
                    continue
                out.append(step_json(n))
                summary.append(step_text(n))
                mark(summary[-1], self.est_km(got.get(id(n), n), sport), first, sec0)
            segments.append({"segmentOrder": len(segments) + 1, "sportType": sport.garmin_sport_type(), "workoutSteps": out})
            done += len(out)

        desc = day.description.strip()
        payload = {
            "workoutName": day.name,
            "description": desc,
            "sportType": day.sport.garmin_sport_type(),
            "estimatedDurationInSecs": int(day.sport.session_seconds(day, secs[0])),
            "workoutSegments": segments,
            **day.sport.garmin_workout_extras(day),
        }
        version = hashlib.sha1(json.dumps(payload, sort_keys=True).encode()).hexdigest()[:8]
        tagline = f"[{self.settings.garmin_tag}:{version}]"
        room = DESCRIPTION_MAX - len(tagline) - 2
        payload["description"] = (desc[:room] + "\n\n" + tagline) if desc else tagline
        day.summary = " → ".join(summary)
        day.summary_parts = list(summary)
        day.duration_s = float(payload["estimatedDurationInSecs"])
        return payload, version, day.summary

    def build(self, days: Sequence[Day], start: Optional[dt.date] = None, end: Optional[dt.date] = None):
        """{name: (payload, version)}, schedule [(date, name)] within start..end, summaries {name: text}, warnings.
        Days are taken in the given order (callers sort by date)."""
        workouts: Dict[str, Tuple[Dict[str, Any], str]] = {}
        summaries: Dict[str, str] = {}
        sched: List[Tuple[dt.date, str]] = []
        warnings: List[str] = []
        for d in days:
            payload, version, summ = self.payload(d)
            if d.name in workouts and workouts[d.name][1] != version:
                raise EngineError(_m("engine.same_name", "Two different workouts are both named '{name}'. Make the name "
                                     "patterns unique.", name=d.name))
            workouts[d.name] = (payload, version)
            summaries[d.name] = summ
            if len(d.name) > NAME_WARN_LENGTH:
                warnings.append(_m("engine.name_long", "{date}: name longer than {max} characters may be cut on the watch: "
                                   "{name}", date=str(d.date), max=NAME_WARN_LENGTH, name=d.name))
            if d.date is not None and (start is None or d.date >= start) and (end is None or d.date <= end):
                sched.append((d.date, d.name))
        return workouts, sched, summaries, warnings
