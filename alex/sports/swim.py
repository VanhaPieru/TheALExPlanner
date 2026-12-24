"""The swim sport (WP17 M6, docs/sports/swim.md): a pool workout is a list of lines ("10×200 CSS / 20 s"), rounds (the
repeat block) and rests; an open-water one is a duration and a description, and stays in the app.

A line is a block of this sport's own kind (``swim``). Its length is in the unit of the workout's pool, always: "200" is
200 m in a metre pool and 200 yd in a yard pool, and nothing converts it. Zones are seconds beside the CSS (the pace per
100, stored per 100 m) and / or an effort word. Without a CSS nothing is blocked: efforts go, a zone with only a CSS sends
no target and its name in the note, and estimates count 2:00 per 100 m.

Garmin (garmin-format.md#swim): the target of a swim step is the *secondary* one; reps are a repeat of the swim and its
rest without the last rest, then an explicit rest, as Garmin's own editor writes them. The texts of a line and the
reader of typed ones are ``alex/sports/swim_lines.py``. Pure: no I/O.
"""
from __future__ import annotations

import dataclasses
from dataclasses import dataclass
from typing import Any, Callable, Dict, List, Mapping, Optional, Sequence, Tuple

from alex.messages import msg as _m, text_of
from alex.model import (Block, CssSpec, Issue, NormStep, NormTarget, Pool, Profile, ProfileSwim, Settings, Workout,
                        WorkoutTemplate, WorkoutType, Workspace, Zone)
from alex.sports import garmin_steps
from alex.sports.base import (BLOCK_FIELDS, BlockContext, Estimate, Line, NameContext, Node, RaceLeg, Repeat, ResolvedTarget,
                              SessionSize, SportModule, SportTotal, Step, StepEnd, WorkoutContext, in_block, issue, labelled,
                              workout_label, zone_label)
from alex.sports.swim_lines import (COOL_DOWN, DRILLS, EFFORTS, EQUIPMENT, LINE_TYPES, MAIN, NO_REST, NONE, OFFSET_MAX,
                                    STROKES, SWIM, TIME_UNITS, WARM_UP, LineValues, Reader, Rest, length_problem, length_text,
                                    line_text, name_reads_back, number, read_rest, reps_problem, rest_value, round_in_round,
                                    send_off_problem)
from alex.units import Units
from alex.util import excel_round, fmt_mmss, one_line, parse_hmm, parse_mmss

YARD_M = garmin_steps.YARD_M
GARMIN_SPORT = {"sportTypeId": 4, "sportTypeKey": "swimming", "displayOrder": 4}
GARMIN_STEP = {WARM_UP: (1, "warmup"), COOL_DOWN: (2, "cooldown"), SWIM: (3, "interval"), "Rest": (5, "rest"),
               MAIN: (8, "main")}
GARMIN_UNIT = {"m": {"unitId": 1, "unitKey": "meter", "factor": 100.0},
               "yd": {"unitId": 230, "unitKey": "yard", "factor": 91.44}}
FIXED_REST = {"conditionTypeId": 8, "conditionTypeKey": "fixed.rest", "displayOrder": 8, "displayable": True}
SEND_OFF = {"conditionTypeId": 9, "conditionTypeKey": "fixed.repetition", "displayOrder": 9, "displayable": True}
TARGET_PACE = {"workoutTargetTypeId": 6, "workoutTargetTypeKey": "pace.zone", "displayOrder": 6}
TARGET_EFFORT = {"workoutTargetTypeId": 18, "workoutTargetTypeKey": "swim.instruction", "displayOrder": 18}
#: The app's word -> Garmin's (id, key).
GARMIN_STROKE = {"any": (1, "any_stroke"), "back": (2, "backstroke"), "breast": (3, "breaststroke"), "fly": (5, "fly"),
                 "free": (6, "free"), "im": (7, "individual_medley"), "mixed": (8, "mixed")}
GARMIN_DRILL = {"kick": 1, "pull": 2, "drill": 3}
GARMIN_EQUIPMENT = {"fins": 1, "kickboard": 2, "paddles": 3, "pull_buoy": 4, "snorkel": 5}
GARMIN_EFFORT = {"recovery": 1, "easy": 3, "moderate": 4, "hard": 5, "very_hard": 6, "all_out": 7, "ascend": 9,
                 "descend": 10}
#: Words Garmin has and its editor doesn't offer: read, never sent.
OTHER_EFFORT = {2: "very_easy", 8: "fast"}

#: The line's fields (sports/swim.md#data).
LINE_FIELDS = ("type", "reps", "length", "unit", "stroke", "drill", "equipment", "target", "rest", "after", "note")
MAX_REPEAT_DEPTH = 2
#: Whether a repeat in a round is sent as one (garmin-format.md#swim). False writes the rounds out one after the other:
#: the answer if a watch can't run it, not a setting.
NESTED = True

ZONE_MODES = ("css", "effort")
CSS_MIN, CSS_MAX = 50, 240                       # seconds per 100 m
PACE_MIN = 25.0                                  # the fastest pace a zone gives, seconds per 100
POOL_MIN, POOL_MAX = 10, 100
DEFAULT_POOL = (25, "m")
OPEN_WATER_MIN, OPEN_WATER_MAX = 5 * 60, 10 * 3600 - 60
NOTE_MAX = 200                                   # what Garmin keeps of a step's note
#: Estimates (sports/swim.md#threshold-pace).
NO_CSS_SEC = 120.0                               # per 100 m, while there is no CSS
NO_ZONE_OFFSET = 10                              # a line without a CSS zone: this much slower than CSS, per 100
LAP_SWIM_SEC = 30
LAP_REST_SEC = 30
SHORT_REST_SEC = 5                               # a send-off that leaves less is a warning
LENGTHS_OFF = 0.02                               # this far from a whole number of lengths is a warning

#: The workouts a race day adds, by language: in open water, and in a pool.
RACE_NAMES = {"en": ("Race swim", "Race swim (pool)"), "fr": ("Natation (épreuve)", "Natation en piscine (épreuve)")}
#: key -> (English, French, seconds beside CSS, effort, what is sent) (sports/swim.md#zones; the offsets are this app's
#: choice)
ZONES = (
    ("swim_recovery", "Recovery", "Récupération", 20, "recovery", "effort"),
    ("swim_easy", "Easy", "Facile", 12, "easy", "effort"),
    ("swim_endurance", "Endurance", "Endurance", 5, "moderate", None),
    ("swim_css", "CSS", "CSS", 0, "hard", None),
    ("swim_fast", "Fast", "Rapide", -3, "very_hard", None),
    ("swim_sprint", "Sprint", "Sprint", -15, "all_out", "effort"),
)
#: key -> (English, French, colour, quality)
TYPES = (
    ("swim_technique", "Technique", "Technique", "#A9CCE8", False),
    ("swim_endurance", "Swim endurance", "Endurance (natation)", "#5B9BD0", False),
    ("swim_css", "CSS", "CSS", "#2563A8", True),
    ("swim_speed", "Swim speed", "Vitesse (natation)", "#143F73", True),
    ("swim_open_water", "Open water", "Eau libre", "#3FA7C4", False),
)


def _num(v: Any) -> bool:
    return isinstance(v, (int, float)) and not isinstance(v, bool)


# ============================================================================= pools and paces
def _of(profile: Profile) -> ProfileSwim:
    return profile.swim or ProfileSwim()


def pool_of(workout: Optional[Workout], profile: Profile) -> Pool:
    """The workout's pool: its own, else the profile's, else 25 m."""
    return (workout.pool if workout is not None else None) or _of(profile).pool or Pool(*DEFAULT_POOL)


def pool_text(pool: Pool) -> str:
    return f"{number(pool.length)} {pool.unit}"


def metres(length: float, unit: Optional[str]) -> float:
    return length * YARD_M if unit == "yd" else length


def per_100(sec: float, unit: str, to: str) -> float:
    """A pace per 100 of ``unit`` as one per 100 of ``to``."""
    if unit == to:
        return sec
    return sec * YARD_M if to == "yd" else sec / YARD_M


def css_of(profile: Profile) -> Optional[float]:
    """The CSS in seconds per 100 m; None without one, or with one that can't be read (the validator says it)."""
    try:
        return parse_mmss(_of(profile).css)
    except ValueError:
        return None


def tenths(sec: float) -> str:
    """"1:47", "1:37.8": a CSS as it is stored and typed."""
    whole, tenth = divmod(int(round(sec * 10)), 10)
    return fmt_mmss(whole) + (f".{tenth}" if tenth else "")


def css_from_test(t400: float, t200: float, unit: str) -> float:
    """The CSS per 100 of ``unit`` from the times of a 400 and a 200 swum all out (sports/swim.md#threshold-pace), to a
    tenth. Raises ``ValueError`` when the two times can't be."""
    if t400 <= 2 * t200:
        raise ValueError(_m("sport_swim.test_order", "The 400 must take more than twice the time of the 200: check the two "
                            "times"))
    css = (t400 - t200) / 2
    stored = round(per_100(css, unit, "m"), 1)
    if not CSS_MIN <= stored <= CSS_MAX:
        raise ValueError(_m("sport_swim.test_range", "These times give a CSS of {css}, outside {min} to {max} per 100 m: check "
                            "them", css=tenths(stored), min=fmt_mmss(CSS_MIN), max=fmt_mmss(CSS_MAX)))
    return round(css, 1)


def pace(profile: Profile, offset: float, unit: str) -> float:
    """Seconds per 100 of ``unit``, to a tenth, at ``offset`` from the CSS. The offset is per 100 of the profile pool's
    unit, and so is the CSS it is added to, as the athlete typed it. 2:00 per 100 m without a CSS."""
    css = css_of(profile)
    if css is None:
        return round(per_100(NO_CSS_SEC, "m", unit), 1)
    mine = pool_of(None, profile).unit
    return round(per_100(max(PACE_MIN, round(per_100(css, "m", mine), 1) + offset), mine, unit), 1)


def pace_text(sec: float, unit: str) -> str:
    return f"{fmt_mmss(excel_round(sec))} /100 {unit}"


def line_pace(zone: Optional[Zone], profile: Profile, unit: str) -> float:
    """The pace a line is estimated at: its zone's CSS pace, whatever is sent."""
    return pace(profile, zone.css.offset_s if zone is not None and zone.css is not None else NO_ZONE_OFFSET, unit)


# ============================================================================= a race's swim
def _race_duration(sec: float) -> str:
    """An open-water leg's expected time as a session's duration: whole minutes, within its limits."""
    minutes = excel_round(min(max(sec, OPEN_WATER_MIN), OPEN_WATER_MAX) / 60)
    return f"{minutes // 60}:{minutes % 60:02d}"


def _race_length(metres_: float, pool: Pool) -> float:
    """A race's distance in the pool's unit: as it is in metres, to the nearest whole length in yards."""
    if pool.unit != "yd":
        return int(metres_) if float(metres_).is_integer() else metres_
    lengths = max(1, excel_round(metres_ / YARD_M / pool.length))
    length = lengths * pool.length
    return int(length) if float(length).is_integer() else length


# ============================================================================= a line as the engine builds it
@dataclass(frozen=True)
class Built:
    """What a swim step, or the rest a line puts after it, was made from (``Step.source``)."""
    values: LineValues
    unit: str                                    # the pool's
    sec: float                                   # the step's estimate
    metres: float = 0.0
    each: Rest = NO_REST                         # after each rep but the last, and after the last one
    after: Rest = NO_REST
    target: Optional[ResolvedTarget] = None      # what the zone sends
    is_rest: bool = False


def line_values(block: Block, pool: Pool, zones: Mapping[str, Zone], default_zone: Optional[str] = None) -> LineValues:
    """``block`` with its defaults: its type's zone when it names none, the pool's unit for a distance."""
    key = block.target or default_zone
    zone = zones.get(key) if key and key != NONE else None

    def said(v: Optional[str]) -> Optional[str]:
        return None if v in (None, "", NONE) else v
    return LineValues(type=block.type or SWIM, reps=int(block.reps or 1), length=block.length,
                      unit=None if block.length is None else block.unit or pool.unit, stroke=block.stroke or "free",
                      drill=said(block.drill), equipment=said(block.equipment), zone=key if key != NONE else None,
                      zone_name=(zone.name or zone.key) if zone is not None else None, rest=block.rest or None,
                      after=block.after or None, note=one_line(block.note) or None)


def rests_of(v: LineValues, in_round: bool, last: bool, rest_next: bool) -> Tuple[Rest, Rest]:
    """What follows each rep, and the last one (sports/swim.md#rest). ``last``: the line ends the workout;
    ``rest_next``: a rest of its own comes next, so the line adds none by itself."""
    rest = read_rest(v.rest) if v.rest else None
    after = read_rest(v.after) if v.after else None
    each = (rest or Rest("lap")) if v.reps > 1 else NO_REST
    if last:
        return each, NO_REST
    if after is None and v.reps == 1:
        after = rest
    if after is None:
        after = NO_REST if rest_next or (in_round and v.reps == 1) else each if in_round else Rest("lap")
    return each, after


def lines_in(nodes: Sequence[Node]) -> List[Tuple[Built, Optional[Repeat]]]:
    """The swim lines of a day's nodes, in order, each with its round."""
    out: List[Tuple[Built, Optional[Repeat]]] = []
    for n in nodes:
        if isinstance(n, Line):
            out.append((_built(n), None))
        elif isinstance(n, Repeat):
            out += [(_built(c), n) for c in n.children if isinstance(c, Line)]
    return out


def _built(line: Line) -> Built:
    first = line.children[0]
    return (first.children[0] if isinstance(first, Repeat) else first).source


class SwimSport(SportModule):
    key = "swim"

    # ------------------------------------------------------------------ size: none in a pool, a time in open water
    def size_kinds(self) -> Tuple[str, ...]:
        return ()

    def session_fields(self, workout: Optional[Workout] = None) -> Tuple[str, ...]:
        return ("duration",) if workout is None or workout.open_water else ()

    def ignores_size(self, field: str, workout: Optional[Workout] = None) -> bool:
        return field == "duration" and workout is not None and not workout.open_water      # left from open water

    def workout_keys(self) -> Tuple[str, ...]:
        return ("pool", "open_water", "duration")

    def plan_only(self, workout: Workout) -> bool:
        return bool(workout.open_water)

    def can_be_leg(self) -> bool:
        return True

    def measures_distance(self) -> bool:
        return True

    def done_floor_km(self) -> float:
        return 0.1

    def distance_decimals(self) -> int:
        return 4                                          # 2600 yd is 2.3774 km

    def session_seconds(self, day: Any, estimated: float) -> float:
        """An open-water session's duration: its own, else the workout's. A pool swim's is what its lines add up to."""
        if day.workout.open_water:
            for value in (getattr(day.entry, "duration", None), day.workout.duration):
                try:
                    typed = parse_hmm(value)
                except ValueError:
                    typed = None
                if typed:
                    return typed
        return float(excel_round(estimated))

    # ------------------------------------------------------------------ vocabulary
    def step_types(self) -> Tuple[str, ...]:
        return ("Rest",)

    def steps_without_zone(self) -> Tuple[str, ...]:
        return ("Rest",)

    def end_kinds(self) -> Tuple[str, ...]:
        return ("Time", "Lap button")

    def closing_step_type(self) -> str:
        return COOL_DOWN

    def block_kinds(self) -> Dict[str, Tuple[str, ...]]:
        return {"swim": LINE_FIELDS}

    def block_fields(self, kind: str) -> Optional[Tuple[str, ...]]:
        if kind == "step":
            return tuple(f for f in BLOCK_FIELDS["step"] if f != "progress_to")
        return super().block_fields(kind)

    def new_workout_default(self) -> WorkoutTemplate:
        return WorkoutTemplate(type=None, name_pattern="{main}{extras} · {dist}", description="", fill_min_km=None, halfway=False,
                               blocks=[])

    # ------------------------------------------------------------------ race days
    def race_unit(self) -> str:
        return "m"

    def race_workout(self, metres: float, open_water: bool, lang: str, profile: Profile) -> Optional[Workout]:
        """In open water a duration and nothing to swim; in a pool one line of the race's length."""
        name = RACE_NAMES.get(lang, RACE_NAMES["en"])[0 if open_water else 1]
        if open_water:
            return Workout(name=name, sport=self.key, type="swim_open_water", name_pattern=name, open_water=True,
                           duration=_race_duration(metres * line_pace(None, profile, "m") / 100))
        return Workout(name=name, sport=self.key, type="swim_endurance", name_pattern=name + "{extras} · {dist}", blocks=[
            Block(id="b1", kind="swim", type=MAIN, length=_race_length(metres, pool_of(None, profile)), target=NONE)])

    def fits_race(self, workout: Workout, open_water: bool) -> bool:
        """In open water any such workout; in a pool one that is a single swim, whose length the day can set."""
        if open_water or workout.open_water:
            return open_water and bool(workout.open_water)
        block = self.race_target_block(workout)
        return (block is not None and block.kind == "swim" and block.length is not None and (block.reps or 1) == 1
                and block.unit not in TIME_UNITS)

    def race_leg(self, workout: Workout, metres: float, zone: Optional[Zone], profile: Profile) -> RaceLeg:
        """Open water has no step to send a pace with: the zone only gives the time, to the minute. In a pool the day sets
        the line's length and zone."""
        if workout.open_water:
            sec = metres * line_pace(zone, profile, "m") / 100
            return RaceLeg({"duration": _race_duration(sec)}, km=round(metres / 1000, 3))
        block = workout.blocks[0]
        change: Dict[str, Any] = {}
        length = _race_length(metres, pool_of(workout, profile))
        if length != block.length:
            change["length"] = length
        if zone is not None and zone.key != block.target:
            change["target"] = zone.key
        return RaceLeg({"overrides": {block.id: change}} if change else {})

    def target_kinds(self) -> Tuple[str, ...]:
        return ("SwimPace", "Effort", "None")

    def zone_modes(self) -> Tuple[str, ...]:
        return ZONE_MODES

    def default_zones(self) -> List[Zone]:
        return [Zone(key=key, name=name, sport=self.key, css=CssSpec(offset_s=offset), effort=effort, mode=mode)
                for key, name, _fr, offset, effort, mode in ZONES]

    def default_types(self) -> List[WorkoutType]:
        return [WorkoutType(key=key, name=name, sport=self.key, color=color, quality=quality)
                for key, name, _fr, color, quality in TYPES]

    def zone_names(self, lang: str) -> Dict[str, str]:
        return {z[0]: z[2] for z in ZONES} if lang == "fr" else {}

    def type_names(self, lang: str) -> Dict[str, str]:
        return {t[0]: t[2] for t in TYPES} if lang == "fr" else {}

    # ------------------------------------------------------------------ zones
    def _usable(self, zone: Zone, mode: str, profile: Profile) -> bool:
        if mode == "css":
            return zone.css is not None and css_of(profile) is not None
        return mode == "effort" and zone.effort in GARMIN_EFFORT

    def sent_mode(self, zone: Zone, profile: Profile) -> Tuple[Optional[str], str]:
        """As on the bike: the wanted definition when it can be sent, else the other one, else nothing."""
        wanted, why = (zone.mode, "zone") if zone.mode else (_of(profile).zone_mode or "css", "profile")
        if self._usable(zone, wanted, profile):
            return wanted, why
        other = "effort" if wanted == "css" else "css"
        if self._usable(zone, other, profile):
            return other, "only_definition" if getattr(zone, wanted, None) is None else "profile_gap"
        return None, "profile_gap" if zone.css is not None else "none"

    def resolve_definitions(self, zone: Zone, profile: Profile, settings: Settings) -> Dict[str, ResolvedTarget]:
        """The definitions that can be sent: a missing CSS is not an error. The pace is per 100 of the profile pool's unit."""
        out = {}
        if self._usable(zone, "css", profile):
            unit = pool_of(None, profile).unit
            sec = pace(profile, zone.css.offset_s, unit)
            out["css"] = ResolvedTarget(key=zone.key, kind="SwimPace", low=sec, high=sec, unit=unit)
        if self._usable(zone, "effort", profile):
            out["effort"] = ResolvedTarget(key=zone.key, kind="Effort", word=zone.effort)
        return out

    def resolve_zone(self, zone: Zone, profile: Profile, settings: Settings) -> ResolvedTarget:
        mode, why = self.sent_mode(zone, profile)
        if mode is None:
            return ResolvedTarget(key=zone.key, kind="None", mode_from=why, name=zone.name or zone.key)
        return dataclasses.replace(self.resolve_definitions(zone, profile, settings)[mode], mode_from=why)

    def value_text(self, target: ResolvedTarget, profile: Profile,
                   units: Optional[Units] = None) -> Tuple[Optional[str], Optional[str]]:
        """One value, with its unit: "1:47 /100 m", "very hard"."""
        if target.kind == "SwimPace":
            return pace_text(target.low, target.unit or "m"), None
        return (target.word.replace("_", " "), None) if target.kind == "Effort" and target.word else (None, None)

    def value_unit(self, kind: str) -> str:
        return ""

    def definition_text(self, zone: Zone) -> str:
        if zone.css is not None:
            offset = zone.css.offset_s
            return f"CSS {'+' if offset > 0 else '−'} {abs(offset)} s" if offset else "CSS"
        return (zone.effort or "").replace("_", " ")

    def zone_rank(self, zone: Zone, resolved: Dict[str, ResolvedTarget]) -> Optional[Tuple[Any, ...]]:
        """By the pace, the slowest first, then the zones with only an effort by its word."""
        if zone.css is not None:
            return (0, -float(zone.css.offset_s))
        return (1, float(EFFORTS.index(zone.effort))) if zone.effort in EFFORTS else (2, 0.0)

    def target_text(self, target: Optional[ResolvedTarget], units: Optional[Units] = None) -> str:
        if target is None or target.kind not in ("SwimPace", "Effort"):
            return ""
        text = self.value_text(target, Profile())[0] or ""
        return f"@ {text}" if target.kind == "SwimPace" else text

    # ------------------------------------------------------------------ lines
    @staticmethod
    def _values(block: Block, context: BlockContext) -> Tuple[LineValues, Pool, Optional[Zone]]:
        pool = pool_of(context.workout, context.profile)
        zones = {z.key: z for z in context.ws.zones}
        wtype = next((t for t in context.ws.types if t.key == context.workout.type), None)
        v = line_values(block, pool, zones, wtype.default_zone if wtype is not None else None)
        if v.zone is not None and v.zone not in zones:
            raise ValueError(_m("engine.unknown_zone", "unknown zone '{key}'", key=v.zone))
        for problem in (reps_problem(block.reps), length_problem(block.length, block.unit)):
            if problem:
                raise ValueError(problem)
        return v, pool, zones.get(v.zone or "")

    def expand_block(self, block: Block, context: BlockContext) -> List[Node]:
        """The swim alone, or a repeat of it and its rest without the last one; then the rest after the line."""
        v, pool, zone = self._values(block, context)
        each, after = rests_of(v, context.in_repeat, context.last, context.later[:1] == ("step",))
        problem = send_off_problem(v.length, each, after)
        if problem:
            raise ValueError(problem)
        sec, dist = self._amount(v, zone, context.profile, pool.unit)
        target = self.resolve_zone(zone, context.profile, context.ws.settings) if zone is not None else None
        made = Built(values=v, unit=pool.unit, sec=sec, metres=dist, each=each, after=after, target=target)
        swim = Step(type=v.type, end="lap", lap_km=0.0, target=v.zone, note=v.note, source=made)
        if v.is_distance:
            swim.end, swim.lap_km, swim.km, swim.value, swim.unit = "distance", None, dist / 1000, v.length, v.unit
        elif v.length is not None:
            swim.end, swim.lap_km, swim.sec, swim.value, swim.unit = "time", None, sec, v.length, v.unit
        out: List[Node] = [swim]
        if v.reps > 1:
            rest = self._rest_step(each, made)
            out = [Repeat(reps=v.reps, children=[swim] + ([rest] if rest else []), skip_last=rest is not None)]
        rest = self._rest_step(after, made)
        return out + ([rest] if rest else [])

    @staticmethod
    def _amount(v: LineValues, zone: Optional[Zone], profile: Profile, unit: str) -> Tuple[float, float]:
        """The estimate of one rep: seconds and metres."""
        if v.length is None:
            return LAP_SWIM_SEC, 0.0
        sec_100 = line_pace(zone, profile, unit)
        if v.is_distance:
            return v.length * sec_100 / 100, metres(v.length, unit)
        sec = v.length * TIME_UNITS[v.unit]
        return sec, metres(sec / sec_100 * 100, unit)

    @staticmethod
    def _rest_step(rest: Rest, swim: Built) -> Optional[Step]:
        """The step of a rest a line puts after its swim. A send-off is estimated as what it leaves after the swim."""
        if rest.kind == "none":
            return None
        left = {"lap": LAP_REST_SEC, "time": rest.sec, "send_off": max(0.0, rest.sec - swim.sec)}[rest.kind]
        made = Built(values=swim.values, unit=swim.unit, sec=left, is_rest=True)
        if rest.kind == "lap":
            return Step(type="Rest", end="lap", lap_km=0.0, source=made)
        return Step(type="Rest", end=rest.kind, sec=rest.sec, value=rest.sec, unit="s", source=made)

    def finish_step(self, step: Step, context: BlockContext) -> Step:
        """A Rest of its own knows its pool, as the rest of a line does."""
        sec = float(step.sec or 0) if step.end == "time" else LAP_REST_SEC
        step.source = Built(values=LineValues(), unit=pool_of(context.workout, context.profile).unit, sec=sec, is_rest=True)
        return step

    def block_text(self, block: Block, context: BlockContext) -> str:
        return line_text(self._values(block, context)[0])

    def read_lines(self, text: str, ws: Workspace, pool: Optional[Pool] = None,
                   lang: str = "en") -> Optional[List[Dict[str, Any]]]:
        unit = (pool or pool_of(None, ws.profile)).unit
        return Reader([z for z in ws.zones if z.sport == self.key], unit, lang, [z.key for z in ws.zones]).read(text)

    # ------------------------------------------------------------------ names, totals and texts
    @staticmethod
    def _total(nodes: Sequence[Node]) -> Tuple[float, float]:
        """The lengths as typed, in the pool's unit, and the metres of the swims that end on a time."""
        typed = timed = 0.0
        for made, rnd in lines_in(nodes):
            times = made.values.reps * (rnd.reps if rnd is not None else 1)
            if made.values.is_distance:
                typed += made.values.length * times
            else:
                timed += made.metres * times
        return typed, timed

    def total(self, nodes: Sequence[Node], pool: Pool) -> SportTotal:
        """What a workout adds up to, in its pool's unit; the swims that end on a time by their estimate, whole."""
        typed, timed = self._total(nodes)
        value = round(typed + excel_round(timed / metres(1, pool.unit)), 2)
        return SportTotal(pool.unit, value, f"{number(value)} {pool.unit}")

    def name_values(self, size: Optional[SessionSize], total: Callable[[], Estimate], units: Optional[Units] = None,
                    context: Optional[NameContext] = None) -> Dict[str, str]:
        out = super().name_values(size, total, units, context)
        if context is None or context.workout.open_water:
            return out
        got = self.total(context.nodes, pool_of(context.workout, context.profile))
        text = got.text if got.value else ""
        return {**out, "dist": text, "size": text, "main": self.main_text(context.nodes)}

    @staticmethod
    def main_text(nodes: Sequence[Node]) -> str:
        """The biggest Main line, else the biggest Swim one (a distance before a time), as a name says it: "CSS 10×200",
        "Kick 8×25", "CSS 3×(4×50 + 100)"."""
        def amount(v: LineValues) -> str:
            return (f"{v.reps}×" if v.reps > 1 else "") + length_text(v, False)
        for kind in (MAIN, SWIM):
            for by_distance in (True, False):
                found = [(made, rnd) for made, rnd in lines_in(nodes)
                         if made.values.type == kind and made.values.length is not None
                         and made.values.is_distance == by_distance]
                if not found:
                    continue
                made, rnd = max(found, key=lambda f: f[0].values.reps * (f[1].reps if f[1] is not None else 1)
                                * (f[0].values.length if by_distance else f[0].sec))
                text = amount(made.values)
                if rnd is not None:
                    inside = " + ".join(amount(_built(c).values) for c in rnd.children if isinstance(c, Line))
                    text = f"{rnd.reps}×({inside})"
                what = made.values.zone_name or (made.values.drill or "").capitalize()
                return f"{what} {text}".strip()
        return ""

    def pattern_size(self) -> str:
        return " · {dist}"

    def own_name(self, workout: Workout, extras: str) -> Optional[str]:
        """Open water has a typed name; a pool swim has a pattern."""
        return workout.name + extras if workout.open_water else None

    def week_total(self, sessions: Sequence[Estimate], units: Optional[Units] = None,
                   profile: Optional[Profile] = None) -> SportTotal:
        """In the profile pool's unit, rounded once."""
        unit = pool_of(None, profile or Profile()).unit
        value = excel_round(sum(s.km for s in sessions) * 1000 / metres(1, unit))
        return SportTotal(unit, value, f"{value} {unit}")

    def _rest_line(self, s: Step) -> str:
        return f"Rest {fmt_mmss(s.sec) if s.end == 'time' else self.lap_text()}" + (f" · {one_line(s.note)}" if s.note else "")

    def event_lines(self, day: Any) -> Optional[List[str]]:
        """The swim one line per line, rounds indented under "3 rounds:". A frozen day has the lines it kept."""
        kept = getattr(day, "lines", None)
        if kept is not None:
            return list(kept)
        nodes = getattr(day, "nodes", None)
        if nodes is None:
            nodes = getattr(getattr(day, "day", None), "nodes", None)
        if nodes is None:
            return [p for p in (getattr(day, "summary", "") or "").split(" → ") if p]
        out: List[str] = []
        for n in nodes:
            if isinstance(n, Repeat):
                out.append(_round_head(n.reps))
                out += ["  " + (c.text if isinstance(c, Line) else self._rest_line(c)) for c in n.children]
            else:
                out.append(n.text if isinstance(n, Line) else self._rest_line(n))
        return out

    def preview_extras(self, day: Any) -> Dict[str, Any]:
        """The lines as text, the total with its unit, the pool, each line's values (``rows``) and the steps as the watch
        shows them (``watch``), as data: the screens have the words of their language."""
        out: Dict[str, Any] = {"estimate_sec": day.duration_s, "lines": self.event_lines(day)}
        if day.workout.open_water:
            return {**out, "open_water": True}
        pool = pool_of(day.workout, day.profile)
        total = self.total(day.nodes, pool)
        return {**out, "total": dataclasses.asdict(total), "has_css": css_of(day.profile) is not None,
                "pool": {"length": pool.length, "unit": pool.unit, "text": pool_text(pool),
                         "own": day.workout.pool is not None},
                "rows": [self._row(n) for n in day.nodes], "watch": [w for n in day.nodes for w in self._watch(n)]}

    @staticmethod
    def _sent(made: Built) -> Dict[str, Any]:
        """What the watch aims at: ``pace`` per 100 of the workout's unit, or ``effort``; both None for nothing."""
        t = made.target
        sec = round(per_100(t.low, t.unit or "m", made.unit), 1) if t is not None and t.kind == "SwimPace" else None
        return {"pace": None if sec is None else {"sec": sec, "unit": made.unit, "text": pace_text(sec, made.unit)},
                "effort": t.word if t is not None and t.kind == "Effort" else None}

    def _row(self, n: Node) -> Dict[str, Any]:
        if isinstance(n, Repeat):
            return {"id": n.id, "kind": "repeat", "reps": n.reps, "rows": [self._row(c) for c in n.children]}
        if isinstance(n, Step):
            return {"id": n.id, "kind": "step", "type": n.type, "end": n.end, "sec": n.sec, "text": self._rest_line(n)}
        made = _built(n)
        v = made.values
        return {"id": n.id, "kind": "swim", "type": v.type, "text": n.text, "typed": line_text(v, with_unit=False),
                "zone": v.zone, "zone_name": v.zone_name, **self._sent(made),
                "rest": rest_value(made.each) if v.reps > 1 else None, "after": rest_value(made.after), "sec": made.sec,
                "distance": number(v.length * v.reps) + f" {made.unit}" if v.is_distance else None}

    def _watch(self, n: Node) -> List[Dict[str, Any]]:
        if isinstance(n, Line):
            return [w for c in n.children for w in self._watch(c)]
        if isinstance(n, Repeat):
            return [{"kind": "repeat", "reps": n.reps, "skip_last": n.skip_last,
                     "steps": [w for c in n.children for w in self._watch(c)]}]
        out = {"kind": "step", "type": n.type, "end": n.end, "value": n.value, "unit": n.unit, "note": n.note}
        if isinstance(n.source, Built) and not n.source.is_rest:
            v = n.source.values
            named = n.source.target.name if n.source.target is not None else None
            out.update(self._sent(n.source), stroke=v.stroke, drill=v.drill, equipment=v.equipment, note=n.note or named)
        return [out]

    def session_facts(self, day: Any) -> Dict[str, str]:
        """``total`` and ``pool`` with their unit; nothing for open water. A frozen day's come from what was sent."""
        nodes, live = getattr(day, "nodes", None), day
        if nodes is None:
            live = getattr(day, "day", None)
            nodes = getattr(live, "nodes", None)
        if nodes is not None:
            if live.workout.open_water:
                return {}
            pool = pool_of(live.workout, live.profile)
            return {"total": self.total(nodes, pool).text, "pool": pool_text(pool)}
        snap = getattr(getattr(day, "entry", None), "frozen_snapshot", None)
        extras = (snap.extras if snap is not None else None) or {}
        if not _num(extras.get("poolLength")):
            return {}
        unit = _pool_unit(extras)
        whole = excel_round((extras.get("estimatedDistanceInMeters") or 0) / metres(1, unit))
        return {"total": f"{whole} {unit}", "pool": pool_text(Pool(extras["poolLength"], unit))}

    # ------------------------------------------------------------------ share files (exchange/README.md)
    def shared_workout(self, workout: Workout, profile: Profile) -> Workout:
        """With its pool, so that 200 yd isn't read as 200 m by someone else."""
        if workout.open_water or workout.pool is not None:
            return workout
        return dataclasses.replace(workout, pool=dataclasses.replace(pool_of(None, profile)))

    def received_workout(self, workout: Workout, profile: Profile, mine: Optional[Workout] = None) -> Workout:
        """Without the pool when it is the one the recipient has set, or the one their own copy of the workout is read in
        (their export wrote it); with it when their copy says it too. A recipient who has neither keeps it: the pool they
        set later may be another."""
        theirs = mine is not None and mine.pool is None and not mine.open_water
        own = pool_of(None, profile) if theirs else _of(profile).pool
        if workout.pool is None or workout.pool != own or (mine is not None and mine.pool == workout.pool):
            return workout
        return dataclasses.replace(workout, pool=None)

    def share_note(self, workout: Workout, profile: Profile) -> Optional[str]:
        if workout.open_water or (workout.pool is None and _of(profile).pool is None):
            return None                                   # nobody said a pool
        return _m("sport_swim.pool_note", "{pool} pool", pool=pool_text(pool_of(workout, profile)))

    # ------------------------------------------------------------------ Garmin encoding
    def stops_the_rest(self) -> bool:
        return False                                      # as strength: a swim never blocks the other sessions

    def garmin_blocker(self, day: Any, known: Any = None) -> Optional[str]:
        if not day.workout.open_water and not lines_in(day.nodes):
            return _m("sport_swim.no_lines", "The swim has no line yet")
        return None

    def garmin_activity_types(self) -> Tuple[str, ...]:
        return ("swimming",)                              # lap_swimming, open_water_swimming

    def garmin_sport_type(self) -> Dict[str, Any]:
        return dict(GARMIN_SPORT)

    def garmin_step_type(self, step_type: str) -> Dict[str, Any]:
        if step_type not in GARMIN_STEP:
            raise ValueError(self._line_type_message())
        sid, key = GARMIN_STEP[step_type]
        return {"stepTypeId": sid, "stepTypeKey": key, "displayOrder": sid}

    @staticmethod
    def _line_type_message() -> str:
        return _m("sport_swim.type_one_of", "Type must be one of {choices}", choices=", ".join(LINE_TYPES))

    def max_repeat_depth(self) -> int:
        return MAX_REPEAT_DEPTH

    def sends_nested_repeats(self) -> bool:
        return NESTED

    def garmin_end_condition(self, end: StepEnd) -> Dict[str, Any]:
        """A distance as it was typed, in the pool's unit (never rounded to 10 m); a lap button with 0, where Garmin's own
        files keep an old value; a send-off."""
        if end.kind == "distance":
            out = super().garmin_end_condition(end)
            return {**out, "endConditionValue": float(end.value), "preferredEndConditionUnit": dict(GARMIN_UNIT[end.unit])}
        if end.kind == "send_off":
            return {"endCondition": dict(SEND_OFF), "endConditionValue": float(end.sec)}
        out = super().garmin_end_condition(end)
        return {"endConditionValue": 0.0, **out} if end.kind == "lap" else out

    def garmin_target(self, target: Optional[ResolvedTarget]) -> Dict[str, Any]:
        """The first target of a swim is always "no target": the pace (one value, m/s) or the effort is the second."""
        out = super().garmin_target(None)
        if target is not None and target.kind == "SwimPace":
            sec = round(per_100(target.low, target.unit or "m", "m"), 1)
            out.update(secondaryTargetType=dict(TARGET_PACE), secondaryTargetValueOne=round(100 / sec, 7),
                       secondaryTargetValueTwo=0.0)
        elif target is not None and target.kind == "Effort" and target.word in GARMIN_EFFORT:
            out.update(secondaryTargetType=dict(TARGET_EFFORT), secondaryTargetValueOne=float(GARMIN_EFFORT[target.word]),
                       secondaryTargetValueTwo=0.0)
        return out

    @staticmethod
    def _fields(is_rest: bool, stroke: Optional[str], drill: Optional[str], equipment: Optional[str]) -> Dict[str, Any]:
        """The stroke, drill and equipment of a step: a rest has none, and a step without a drill has no such key."""
        sid, key = (0, None) if is_rest else GARMIN_STROKE.get(stroke or "free", GARMIN_STROKE["free"])
        eid = GARMIN_EQUIPMENT.get(equipment or "", 0)
        out: Dict[str, Any] = {"strokeType": {"strokeTypeId": sid, "strokeTypeKey": key, "displayOrder": sid}}
        if drill in GARMIN_DRILL:
            did = GARMIN_DRILL[drill]
            out["drillType"] = {"drillTypeId": did, "drillTypeKey": drill, "displayOrder": did}
        out["equipmentType"] = {"equipmentTypeId": eid, "equipmentTypeKey": equipment if eid else None, "displayOrder": eid}
        return out

    def garmin_step_extras(self, step: Step) -> Dict[str, Any]:
        out: Dict[str, Any] = {}
        if step.type == "Rest" and step.end == "time":
            out["endCondition"] = dict(FIXED_REST)
        made = step.source if isinstance(step.source, Built) else None
        if made is not None:
            out["preferredEndConditionUnit"] = dict(GARMIN_UNIT[made.unit])
        if made is None or made.is_rest:
            return {**out, **self._fields(True, None, None, None)}
        return {**out, **self._fields(False, made.values.stroke, made.values.drill, made.values.equipment)}

    def garmin_workout_extras(self, day: Any) -> Dict[str, Any]:
        """The pool, and the total in metres from the lines themselves: no rest gets in."""
        if day.workout.open_water:
            return {}
        pool = pool_of(day.workout, day.profile)
        typed, timed = self._total(day.nodes)
        return {"poolLength": float(pool.length), "poolLengthUnit": dict(GARMIN_UNIT[pool.unit]),
                "estimatedDistanceInMeters": round(metres(typed, pool.unit) + timed, 2)}

    def legs_clash(self, extras: Sequence[Dict[str, Any]]) -> Optional[str]:
        """The legs of one multisport workout are in one pool: Garmin's workout has one."""
        pools: List[str] = []
        for x in extras:
            pool = pool_text(Pool(x["poolLength"], _pool_unit(x)))
            if pool not in pools:
                pools.append(pool)
        return None if len(pools) < 2 else _m("sport_swim.two_pools", "The swim legs are in two pools ({a} and {b}): a "
                                              "Garmin workout has one", a=pools[0], b=pools[1])

    # ------------------------------------------------------------------ back from Garmin
    def normalise_garmin_steps(self, payload: Dict[str, Any]) -> List[NormStep]:
        """Ours or Garmin's (garmin-format.md#reading-back), on its own or one session of a larger workout. What the app
        has no word for (a stroke of Garmin's, a CSS offset) keeps Garmin's own, so that a change of it is seen."""
        unit = _unit_key(payload.get("poolLengthUnit"))

        def step(st: Dict[str, Any]) -> NormStep:
            out = garmin_steps.read_step(st)
            out.main = True if _key(st, "stepType", "stepTypeKey") == "main" else None
            out.end, out.end_value = self._read_end(st, unit)
            out.target = self._read_target(st)
            if out.step_type == "rest":
                return out
            stroke = _key(st, "strokeType", "strokeTypeKey")
            word = next((w for w, (_, k) in GARMIN_STROKE.items() if k == stroke), stroke)
            out.stroke = word if word != "free" else None
            out.drill = _key(st, "drillType", "drillTypeKey") or None
            out.equipment = _key(st, "equipmentType", "equipmentTypeKey") or None
            return out
        return garmin_steps.walk(payload, step)

    @staticmethod
    def _read_end(st: Dict[str, Any], pool_unit: Optional[str]) -> Tuple[str, Optional[float]]:
        """The end of a step; a distance in metres to 2 decimals, an end the app never sends as "open" with its value."""
        key, value = _key(st, "endCondition", "conditionTypeKey"), st.get("endConditionValue")
        if key == "lap.button" or value is None:
            return ("lap" if key == "lap.button" else "open"), None
        if key == "distance":
            unit = _unit_key(st.get("preferredEndConditionUnit")) or pool_unit
            return "distance", round(metres(value, "yd" if unit == "yard" else "m"), 2)
        if key == "fixed.repetition":
            return "send_off", round(value)
        return (garmin_steps.ENDS[key], round(value)) if key in garmin_steps.ENDS else ("open", value)

    @staticmethod
    def _read_target(st: Dict[str, Any]) -> NormTarget:
        key, one = _key(st, "secondaryTargetType", "workoutTargetTypeKey"), st.get("secondaryTargetValueOne")
        if _key(st, "targetType", "workoutTargetTypeKey") not in (None, "no.target") or key is None or one is None:
            return garmin_steps.target(st)
        if key == "pace.zone" and one > 0:
            ends = [round(round(100 / v, 1) * 10) for v in (one, st.get("secondaryTargetValueTwo") or one)]
            return NormTarget(type="pace", low=min(ends), high=max(ends))
        if key == "swim.instruction":
            number_of = int(one)
            word = next((w for w, n in GARMIN_EFFORT.items() if n == number_of), OTHER_EFFORT.get(number_of))
            return NormTarget(type="effort", word=word or f"instruction {number_of}")
        return NormTarget(type="other", low=one, high=one, word=key)

    def step_type_from_norm(self, step_type: str) -> str:
        return {"warmup": WARM_UP, "cooldown": COOL_DOWN, "rest": "Rest", "recovery": "Rest"}.get(step_type, SWIM)

    def target_from_norm(self, step: NormStep) -> Optional[ResolvedTarget]:
        t = step.target
        if t is not None and t.type == "pace" and t.low:
            return ResolvedTarget(key="", kind="SwimPace", low=t.low / 10, high=(t.high or t.low) / 10, unit="m")
        if t is not None and t.type == "effort" and t.word in GARMIN_EFFORT:
            return ResolvedTarget(key="", kind="Effort", word=t.word)
        return None

    def end_from_norm(self, step: NormStep, extras: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
        unit = _pool_unit(extras)
        value = step.end_value or 0
        if step.end == "distance":
            return self.garmin_end_condition(StepEnd("distance", km=value / 1000, value=_in_pool(value, unit), unit=unit))
        if step.end == "send_off":
            return self.garmin_end_condition(StepEnd("send_off", sec=value))
        out = super().end_from_norm(step, extras)
        return {**out, "endCondition": dict(FIXED_REST)} if step.end == "time" and step.step_type == "rest" else out

    def step_extras_from_norm(self, step: NormStep, extras: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
        out: Dict[str, Any] = {"stepType": self.garmin_step_type(MAIN)} if step.main else {}
        out["preferredEndConditionUnit"] = dict(GARMIN_UNIT[_pool_unit(extras)])
        is_rest = self.step_type_from_norm(step.step_type or "other") == "Rest"
        return {**out, **self._fields(is_rest, step.stroke, step.drill, step.equipment)}

    # ------------------------------------------------------------------ back into lines
    def workout_from_norm(self, extras: Dict[str, Any]) -> Dict[str, Any]:
        if not _num(extras.get("poolLength")):
            return {}
        return {"pool": Pool(length=extras["poolLength"], unit=_pool_unit(extras)), "open_water": None, "duration": None}

    def blocks_from_snapshot(self, ws: Workspace, steps: Sequence[NormStep], target_key: Any,
                             extras: Optional[Dict[str, Any]] = None) -> List[Block]:
        return self._lines(steps, target_key, _pool_unit(extras))

    def lines_from_norm(self, ws: Workspace, steps: Sequence[NormStep],
                        extras: Optional[Dict[str, Any]] = None) -> Optional[List[str]]:
        """The lines the steps still tell, with the pace or effort of then in place of the zone's name."""
        unit = _pool_unit(extras)

        def aim(t: NormTarget) -> str:
            if t.type == "other":                             # Garmin's own: "swim.css.offset -5"
                return f"{t.word} {t.low:+g}"
            rt = self.target_from_norm(NormStep(target=t))
            if rt is not None and rt.kind == "SwimPace":
                rt = dataclasses.replace(rt, low=per_100(rt.low, "m", unit), unit=unit)
            return self.target_text(rt) or NONE

        def text(b: Block) -> str:
            if b.kind == "swim":
                v = line_values(b, Pool(unit=unit), {})
                return line_text(dataclasses.replace(v, zone_name=v.zone))
            return f"Rest {b.time or self.lap_text()}" + (f" · {b.note}" if b.note else "")
        out: List[str] = []
        for b in self._lines(steps, aim, unit):
            if b.kind == "repeat":
                out.append(_round_head(int(b.reps or 1)))
                out += ["  " + text(c) for c in b.blocks or []]
            else:
                out.append(text(b))
        return out

    def _lines(self, steps: Sequence[NormStep], target_key: Callable[[NormTarget], str], unit: str) -> List[Block]:
        """Normalised steps as lines, rounds and rests: a repeat of one swim (and its rest) with the rest after it is one
        line; two swims in a repeat are a round."""
        n_id = [0]

        def bid() -> str:
            n_id[0] += 1
            return f"b{n_id[0]}"

        def is_rest(n: Optional[NormStep]) -> bool:
            return n is not None and n.kind != "repeat" and self.step_type_from_norm(n.step_type or "other") == "Rest"

        def rest_of(n: NormStep) -> Rest:
            known = n.end in ("time", "send_off") and n.end_value
            return Rest(n.end, n.end_value) if known else Rest("lap")

        def one_line(n: NormStep) -> Optional[Tuple[NormStep, Optional[NormStep]]]:
            """The swim and the rest of a repeat that is one line."""
            inner = n.steps or []
            if inner and inner[0].kind != "repeat" and not is_rest(inner[0]) and (
                    len(inner) == 1 or (len(inner) == 2 and is_rest(inner[1]))):
                return inner[0], inner[1] if len(inner) == 2 else None
            return None

        def swim(n: NormStep, reps: int) -> Block:
            kind = self.step_type_from_norm(n.step_type or "other")
            b = Block(id=bid(), kind="swim", type=MAIN if n.main else kind if kind != SWIM else None, note=n.note or None,
                      reps=reps if reps > 1 else None)
            if n.end == "distance" and n.end_value:
                b.length = _in_pool(n.end_value, unit)
            elif n.end == "time" and n.end_value:
                sec = int(round(n.end_value))
                b.length, b.unit = (sec // 60, "min") if sec % 60 == 0 else (sec, "s")
            other = []                                          # Garmin's own words: said in the note
            for name, known in (("stroke", STROKES), ("drill", DRILLS), ("equipment", EQUIPMENT)):
                v = getattr(n, name)
                if v in known:
                    setattr(b, name, v)
                elif v and name == "stroke" and "medley" in v:
                    b.stroke = "im"
                    other.append(v.replace("_", " "))
                elif v:
                    other.append(v.replace("_", " "))
            t = n.target
            b.target = target_key(t) if t is not None and t.type != "none" else NONE
            b.note = " · ".join([x for x in (n.note, *other) if x]) or None
            return b

        def convert(items: Sequence[NormStep], in_round: bool, skips: bool) -> List[Block]:
            out: List[Block] = []
            i = 0
            while i < len(items):
                n = items[i]
                i += 1
                if is_rest(n):
                    out.append(self._rest_block(n, rest_of(n), bid()))
                    continue
                pair = one_line(n) if n.kind == "repeat" else (n, None)
                if pair is None:
                    b = Block(id=bid(), kind="repeat", reps=int(n.count or 1), skip_last=bool(n.skip_last) or None)
                    b.blocks = convert(n.steps or [], True, bool(n.skip_last))
                    if b.skip_last and b.blocks[-1:] and b.blocks[-1].kind != "step":
                        b.skip_last = None                       # its last rest is a send-off, its last line's own
                    out.append(b)
                    continue
                reps = int(n.count or 1) if n.kind == "repeat" else 1
                b = swim(pair[0], reps)
                each = rest_of(pair[1]) if pair[1] is not None else NO_REST
                after = each if n.kind == "repeat" and not n.skip_last else NO_REST
                following = items[i] if i < len(items) else None
                # the rest that comes next is the line's own, unless it has a note, closes the workout, or is the one a
                # round leaves out after its last pass
                closes = i == len(items) - 1 and (skips or not in_round)
                send_off = is_rest(following) and rest_of(following).kind == "send_off"        # never a pause of its own
                if after == NO_REST and is_rest(following) and not following.note and (send_off or not closes):
                    after = rest_of(following)
                    i += 1
                    if closes and not in_round:                  # the last line has no rest after it: a round has
                        self._set_rests(b, reps, each, after, True, last=False, rest_next=False)
                        out.append(Block(id=bid(), kind="repeat", reps=1, blocks=[b]))
                        continue
                self._set_rests(b, reps, each, after, in_round, last=not in_round and i == len(items),
                                rest_next=i < len(items) and is_rest(items[i]))
                out.append(b)
            return out
        return convert(steps, False, False)

    @staticmethod
    def _rest_block(n: NormStep, rest: Rest, id_: str) -> Block:
        """A rest on its own. A send-off without a swim before it is the time it says."""
        b = Block(id=id_, kind="step", type="Rest", ends="Lap button", note=n.note or None)
        if rest.kind != "lap":
            b.ends, b.time = "Time", fmt_mmss(rest.sec)
        return b

    @staticmethod
    def _set_rests(b: Block, reps: int, each: Rest, after: Rest, in_round: bool, last: bool, rest_next: bool) -> None:
        """Writes ``rest`` and ``after`` on a line, only what its defaults don't say already."""
        if reps > 1 and each.kind != "lap":
            b.rest = rest_value(each)
        v = LineValues(reps=reps, rest=b.rest)
        if rests_of(v, in_round, last, rest_next)[1] != after:
            setattr(b, "after" if reps > 1 else "rest", rest_value(after))

    def seconds_from_norm(self, steps: Sequence[NormStep], profile: Optional[Profile] = None) -> Optional[float]:
        """The estimate from the steps: a distance at the pace that was sent, else at the one of a line without a zone."""
        slow = pace(profile or Profile(), NO_ZONE_OFFSET, "m")

        def swim(n: NormStep) -> float:
            t = self.target_from_norm(n)
            return (n.end_value or 0) * (t.low if t is not None and t.kind == "SwimPace" else slow) / 100

        def of(items: Sequence[NormStep]) -> List[float]:
            out: List[float] = []
            before = 0.0
            for n in items:
                if n.kind == "repeat":
                    inner = of(n.steps or [])
                    sec = sum(inner) * int(n.count or 1) - (inner[-1] if n.skip_last and inner else 0)
                    before = inner[0] if inner else 0.0
                elif n.end == "send_off":
                    sec = max(0.0, (n.end_value or 0) - before)
                else:
                    sec = swim(n) if n.end == "distance" else float(n.end_value or 0) if n.end == "time" else LAP_REST_SEC
                    before = sec
                out.append(sec)
            return out
        return float(excel_round(sum(of(steps))))

    # ------------------------------------------------------------------ estimates and profile
    def estimate(self, step: Step, target: Optional[ResolvedTarget], profile: Profile, settings: Settings) -> Estimate:
        if isinstance(step.source, Built):
            return Estimate(sec=step.source.sec, km=step.source.metres / 1000)
        return Estimate(sec=step.sec or 0.0) if step.end == "time" else Estimate(sec=LAP_REST_SEC)

    def from_test(self, times: Sequence[str], profile: Profile, pool: Optional[Pool] = None) -> Optional[Dict[str, str]]:
        """The CSS from a 400 and a 200, in that order, swum in the profile's pool."""
        if len(times) != 2 or not all(times):
            raise ValueError(_m("sport_swim.test_times", "Give the time of the 400 and of the 200 (m:ss)"))
        unit = (pool or pool_of(None, profile)).unit
        css = css_from_test(parse_mmss(times[0]), parse_mmss(times[1]), unit)
        return {"path": "swim.css", "value": tenths(per_100(css, unit, "m")), "shown": tenths(css), "unit": unit,
                "method": "css_test"}

    def change_keys(self) -> Tuple[str, ...]:
        return ("swim.css",)

    def sample_profile(self) -> Profile:
        out = super().sample_profile()
        out.swim = ProfileSwim(css="1:47")
        return out

    # ------------------------------------------------------------------ validation extras
    def workout_refs(self, ws: Workspace) -> Any:
        return ws.profile                                 # today's, for the library (a day gives its date's)

    def checks_with_profile(self) -> bool:
        return True

    def validate_workout(self, workout: Workout, blocks: Sequence[Block], context: WorkoutContext) -> List[Issue]:
        out: List[Issue] = []
        label = workout_label(workout.name or workout.id)
        profile = context.profile or context.refs or Profile()

        def of_workout(field: str, msg: str) -> None:
            out.append(issue("error", "workout", workout.id, field, labelled(label, msg)))

        def add(severity: str, b: Block, field: Optional[str], msg: str) -> None:
            out.append(issue(severity, "workout", workout.id, f"blocks.{b.id}" + (f".{field}" if field else ""),
                             labelled(label, in_block(b.id, msg))))
        if workout.open_water:
            if workout.pool is not None:
                of_workout("pool", _m("sport_swim.open_water_pool", "open water has no pool"))
            if blocks:
                of_workout("blocks", _m("sport_swim.open_water_lines", "open water has no lines: say what to swim in the "
                                        "description"))
            bad = self._duration_problem(workout.duration)
            if bad:
                of_workout("duration", bad)
            return out
        if workout.duration is not None:
            of_workout("duration", _m("sport_swim.pool_duration", "a pool swim has no duration of its own: its lines give it"))
        bad = _pool_problem(workout.pool)
        if bad:
            of_workout("pool", bad)
            return out
        pool = pool_of(workout, profile)
        wtype = context.types.get(workout.type or "")
        default_zone = wtype.default_zone if wtype is not None else None

        def line(b: Block, in_round: bool, last: bool, rest_next: bool) -> None:
            ok = True
            if b.type is not None and b.type not in LINE_TYPES:
                add("error", b, "type", self._line_type_message())
            if b.unit is not None and b.unit not in TIME_UNITS:
                add("error", b, "unit", _m("sport_swim.unit_one_of", "the unit is s or min: a distance has none, it is in the "
                                           "pool's unit"))
                ok = False
            elif b.unit is not None and b.length is None:
                add("error", b, "length", _m("sport_swim.unit_alone", "give a length with its unit, or neither"))
            for field, problem in (("reps", reps_problem(b.reps)), ("length", length_problem(b.length, b.unit) if ok else None)):
                if problem:
                    add("error", b, field, problem)
                    ok = False
            for field, choices in (("stroke", STROKES), ("drill", (*DRILLS, NONE)), ("equipment", (*EQUIPMENT, NONE))):
                if getattr(b, field) is not None and getattr(b, field) not in choices:
                    add("error", b, field, _m("sport_swim.one_of", "must be one of {choices}", choices=", ".join(choices)))
            rests: Dict[str, Rest] = {}
            for field in ("rest", "after"):
                try:
                    if getattr(b, field) is not None:
                        rests[field] = read_rest(getattr(b, field))
                except ValueError as e:
                    add("error", b, field, text_of(e))
                    ok = False
            problem = send_off_problem(b.length, *rests.values())
            if problem:
                add("error", b, next(f for f, r in rests.items() if r.kind == "send_off"), problem)
                ok = False
            if b.note is not None and len(b.note) > NOTE_MAX:
                add("warning", b, "note", _m("sport_swim.note_long", "the watch note is longer than {max} characters and will "
                                             "be cut", max=NOTE_MAX))
            if not ok:
                return
            v = line_values(b, pool, context.zones, default_zone)
            if v.is_distance:
                lengths = v.length / pool.length
                if abs(lengths - round(lengths)) > LENGTHS_OFF:
                    add("warning", b, "length", _m("sport_swim.not_whole_lengths", "{length} in a {pool} pool is {lengths} "
                                                   "lengths", length=f"{number(v.length)} {pool.unit}", pool=pool_text(pool),
                                                   lengths=number(lengths)))
            each, after = rests_of(v, in_round, last, rest_next)
            zone = context.zones.get(v.zone or "")
            for field, rest in (("rest", each), ("after" if b.after else "rest", after)):
                if rest.kind == "send_off" and (css_of(profile) is not None or not v.is_distance):
                    tight = self._send_off_warning(v, self._amount(v, zone, profile, pool.unit)[0], rest.sec)
                    if tight:
                        add("warning", b, field, tight)
                        break

        def walk(bl: Sequence[Block], in_round: bool) -> None:
            for i, b in enumerate(bl):
                if b.kind == "repeat":
                    if in_round:
                        add("error", b, None, round_in_round())
                    if b.skip_last and not (b.blocks and b.blocks[-1].kind == "step"):
                        add("error", b, "skip_last", _m("sport_swim.skip_last_rest", "a round without its last rest must end "
                                                        "with a Rest step"))
                    walk(b.blocks or [], True)
                elif b.kind == "set":
                    add("error", b, "kind", _m("sport_swim.no_sets", "swims have lines, not sets"))
                elif b.kind == "swim":
                    line(b, in_round, not in_round and i == len(bl) - 1, i + 1 < len(bl) and bl[i + 1].kind == "step")
                elif b.kind == "step":
                    if b.type != "Rest":
                        add("error", b, "type", _m("sport_swim.step_is_rest", "the only step of a swim is a Rest: what is swum "
                                                   "is a line"))
                    elif b.ends not in self.end_kinds():
                        add("error", b, "ends", _m("sport_swim.rest_ends", "a Rest ends by Time or Lap button"))
        walk(blocks, False)
        return out

    @staticmethod
    def _send_off_warning(v: LineValues, swim: float, send_off: float) -> Optional[str]:
        left = send_off - swim
        if left >= SHORT_REST_SEC:
            return None
        length, takes, on = length_text(v, False), fmt_mmss(excel_round(swim)), fmt_mmss(send_off)
        if left < 0:
            if v.zone_name:
                return _m("sport_swim.send_off_short_zone", "{length} at {zone} takes about {swim}, the send-off is {send_off}",
                          length=length, zone=v.zone_name, swim=takes, send_off=on)
            return _m("sport_swim.send_off_short", "{length} takes about {swim}, the send-off is {send_off}", length=length,
                      swim=takes, send_off=on)
        return _m("sport_swim.send_off_tight", "the send-off ({send_off}) leaves about {seconds} s after {length}",
                  send_off=on, seconds=excel_round(left), length=length)

    @staticmethod
    def _duration_problem(value: Optional[str]) -> Optional[str]:
        try:
            sec = parse_hmm(value)
        except ValueError:
            sec = 0
        if sec is None:
            return _m("sport_swim.open_water_duration", "open water needs a duration")
        if OPEN_WATER_MIN <= sec <= OPEN_WATER_MAX:
            return None
        return _m("sport_swim.duration_range", "a duration is from 0:05 to 9:59 (h:mm), got {value}", value=str(value))

    def validate_zone(self, zone: Zone, resolved: Dict[str, ResolvedTarget], profile: Profile,
                      units: Optional[Units] = None) -> List[Issue]:
        """The zone itself: a missing CSS is never an error here (``validate_zones`` says it once)."""
        out: List[Issue] = []
        label = zone_label(zone.name or zone.key)

        def add(severity: str, field: Optional[str], msg: str) -> None:
            out.append(issue(severity, "zone", zone.key, field, labelled(label, msg)))
        if zone.css is None and zone.effort is None:
            add("error", None, _m("sport_swim.zone_empty", "a swim zone needs a pace beside CSS, an effort, or both"))
        if zone.effort is not None and zone.effort not in EFFORTS:
            add("error", "effort", _m("sport_swim.effort_one_of", "the effort must be one of {choices}",
                                      choices=", ".join(EFFORTS)))
        if zone.css is not None:
            offset = zone.css.offset_s
            css = css_of(profile)
            if not (_num(offset) and float(offset).is_integer() and abs(offset) <= OFFSET_MAX):
                add("error", "css.offset_s", _m("sport_swim.offset_value", "the seconds beside CSS must be a whole number from "
                                                "-{max} to {max}", max=OFFSET_MAX))
            elif css is not None and per_100(css, "m", pool_of(None, profile).unit) + offset < PACE_MIN:
                add("warning", "css.offset_s", _m("sport_swim.pace_too_fast", "this is faster than {pace} per 100: {pace} is "
                                                  "sent", pace=fmt_mmss(PACE_MIN)))
        if zone.mode is not None:
            if zone.mode not in ZONE_MODES:
                add("error", "mode", _m("sport_swim.mode_one_of", "mode must be one of {choices}", choices=", ".join(ZONE_MODES)))
            elif getattr(zone, zone.mode) is None:
                add("error", "mode", _m("sport_swim.mode_css_missing", "is set to send a pace but has no pace beside CSS")
                    if zone.mode == "css" else _m("sport_swim.mode_effort_missing", "is set to send an effort but has none"))
        if zone.name.strip() and not name_reads_back(zone.name):
            add("warning", "name", _m("sport_swim.zone_name_read", "a line typed with this name is read another way: choose "
                                      "another name"))
        if zone.assumed_pace not in (None, ""):
            add("error", "assumed_pace", _m("sport_swim.no_assumed_pace", "a swim zone has no assumed pace: swims are "
                                            "estimated from the CSS"))
        return out

    def validate_zones(self, zones: Sequence[Zone], profile: Profile, units: Optional[Units] = None) -> List[Issue]:
        """One warning while a zone would send a pace and there is no CSS."""
        wanted = [z for z in zones if z.css is not None and (z.mode or _of(profile).zone_mode or "css") == "css"]
        if not wanted or _of(profile).css:
            return []
        return [issue("warning", "profile", None, "swim.css", _m("sport_swim.no_css", "Swims have no pace yet: enter your CSS. "
                                                                 "Efforts, lengths and rests are sent."))]

    def validate_profile(self, profile: Profile, units: Optional[Units] = None) -> List[Issue]:
        out: List[Issue] = []
        swim = _of(profile)

        def err(field: str, msg: str) -> None:
            out.append(issue("error", "profile", None, f"swim.{field}", msg))
        if swim.css is not None and not CSS_MIN <= (css_of(profile) or 0) <= CSS_MAX:
            err("css", _m("sport_swim.css_range", "CSS must be from {min} to {max} per 100 m (m:ss), got {value}",
                          min=fmt_mmss(CSS_MIN), max=fmt_mmss(CSS_MAX), value=str(swim.css)))
        bad = _pool_problem(swim.pool)
        if bad:
            err("pool", bad)
        if swim.zone_mode is not None and swim.zone_mode not in ZONE_MODES:
            err("zone_mode", _m("sport_swim.zone_mode_one_of", "The default zone mode must be one of {choices}",
                                choices=", ".join(ZONE_MODES)))
        return out


# ============================================================================= small helpers
def _round_head(reps: int) -> str:
    return f"{reps} round" + ("" if reps == 1 else "s") + ":"


def _key(st: Dict[str, Any], field: str, name: str) -> Optional[str]:
    v = st.get(field)
    return v.get(name) if isinstance(v, dict) else None


def _unit_key(unit: Any) -> Optional[str]:
    return unit.get("unitKey") if isinstance(unit, dict) else None


def _pool_unit(extras: Optional[Dict[str, Any]]) -> str:
    """The pool's unit from the Garmin workout fields a snapshot kept."""
    return "yd" if _unit_key((extras or {}).get("poolLengthUnit")) == "yard" else "m"


def _in_pool(value: float, unit: str) -> float:
    """Metres as the length that was typed: 182.88 is 200 yd. The snapshot's 2 decimals of a metre are a bit more than
    2 of a yard, so what is that close to a whole number is one."""
    out = value / metres(1, unit)
    whole = round(out)
    return whole if abs(metres(whole, unit) - value) < 0.0051 else round(out, 2)


def _pool_problem(pool: Optional[Pool]) -> Optional[str]:
    if pool is None:
        return None
    if pool.unit not in GARMIN_UNIT:
        return _m("sport_swim.pool_unit", "a pool is in m or yd")
    if _num(pool.length) and POOL_MIN <= pool.length <= POOL_MAX and abs(pool.length * 100 - round(pool.length * 100)) < 1e-6:
        return None
    return _m("sport_swim.pool_length", "a pool is from {min} to {max} long, with at most 2 decimals", min=POOL_MIN,
              max=POOL_MAX)
