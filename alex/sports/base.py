"""The ``SportModule`` interface (docs/architecture.md#the-parts, CONTRIBUTING.md#house-rules;
docs/sports/README.md#in-python) and the plain values it speaks in.

Everything sport-specific goes through one of these methods: units and length text, zone definitions and their
resolution (which definition is sent), Garmin encoding (sport type, step types, end conditions, targets), naming
rules (pattern names, set names, the "extras" a day adds), the set kinds and step types the sport offers, the
speed kinds behind "GA + speed", and validation extras. The engine (``alex/engine.py``), plans
(``alex/plans.py``) and validation (``alex/validate.py``) stay sport-agnostic and call this interface.

A workout is an ordered list of blocks (``alex.model.Block``: run steps, sets, nested repeats); there are
no slots any more. Flattening blocks, fills, halfway and day overrides are engine rules (sport-agnostic); this
module only answers the sport-specific questions below.

A sport overrides what makes it different (WP17, M1a): every method that has an answer true for any sport, or for a sport
without that notion (no zones, no sets, no progression), has it here. Running's sec/km, its progressions and its
halfway split are running's: the core asks for a step's ``estimate`` in seconds and km, never for a pace.

What a session is sized by is the sport's too (sports/README.md#sizes-and-week-totals, D-W357): ``size_kinds`` (a
distance in ``km``, a time in ``duration``, both, or none), ``fill_use`` and ``fill_rules``. The engine's Fill
arithmetic is the same for all.

Purity: implementations do no I/O. They receive model objects (``alex.model``) and plain values,
and return plain values; times are seconds and distances km inside the engine.

Units used in signatures:
- ``sec_per_km``: pace in seconds per km (float)
- ``km``: kilometres (float)
- ``sec``: seconds (float)

QoL-15 (D-W255): the text methods take an optional ``units`` (``alex.units.Units``, the workspace's display units;
None = metric, exactly the text they always wrote). Only the text follows the setting; numbers stay metric.
"""
from __future__ import annotations

import abc
from dataclasses import dataclass, field
from typing import Any, Callable, Dict, List, Optional, Sequence, Tuple, Union

from alex.messages import Msg, msg as _m, word
from alex.model import (Block, Issue, IssueWhere, NormStep, Pool, Profile, ProfileHr, RaceResult, Settings, Set, Workout,
                        WorkoutTemplate, WorkoutType, Workspace, Zone)
from alex.sports import garmin_steps
from alex.units import Units, or_metric
from alex.util import fmt_hours, fmt_mmss, fmt_number, parse_mmss

#: The kinds of session size and the field of a session or plan day that holds each (D-W357).
DISTANCE, TIME = "distance", "time"
SIZE_FIELDS = {DISTANCE: "km", TIME: "duration"}
#: ``SportModule.fill_use``: every workout needs a Fill step, may have one, or can't.
FILL_REQUIRED, FILL_OPTIONAL, FILL_NONE = "required", "optional", "none"
#: The ``Block`` fields of the kinds every sport has (``SportModule.block_fields``).
BLOCK_FIELDS = {"step": ("type", "ends", "km", "time", "lap_km", "share", "target", "progress_to", "note"),
                "set": ("set", "params", "main"), "repeat": ("reps", "skip_last", "blocks")}
#: Garmin's end conditions the app writes (the same for every sport): end kind -> (id, key).
GARMIN_END = {"lap": (1, "lap.button"), "time": (2, "time"), "distance": (3, "distance"), "reps": (10, "reps")}


#: Whether Garmin's exercise list has a pair (category, key; key None = the category's general entry).
KnownExercise = Callable[[str, Optional[str]], bool]


def issue(severity: str, kind: str, id_: Optional[str], field: Optional[str], message: str) -> Issue:
    """A validation issue {severity, where{kind, id, field}, message} (docs/architecture.md#the-api, D-W13). Shared by
    ``alex/validate.py`` and the sport modules' ``validate_*`` methods. A coded message (``alex.messages``) gives the
    issue its code and params (QoL-17)."""
    return Issue(severity=severity, where=IssueWhere(kind=kind, id=id_, field=field), message=message)


# ----------------------------------------------------------------------------- issue labels (QoL-17)
# The validation messages say what they are about first ("Set 'Tempo': ..."). The label and the message stay two coded
# messages, nested in ``validate.in``, so the UI translates both (language-and-units.md#api-messages).
def labelled(label: Any, message: Any) -> Msg:
    """``"<label>: <message>"``."""
    return _m("validate.in", "{label}: {message}", label=label, message=message)


def in_block(block_id: Any, message: Any) -> Msg:
    """``"block <id>: <message>"``."""
    return _m("validate.in_block", "block {id}: {message}", id=block_id, message=message)


def sport_word(key: Any, english: Optional[str] = None) -> Msg:
    """A sport as a param of a message: ``english`` (default: its key), and the screens' own word for it
    (``enum.sport.<key>``) in the UI's language."""
    return word(f"enum.sport.{key}", str(key) if english is None else english)


def set_label(name: Any) -> Msg:
    return _m("validate.label.set", "Set '{name}'", name=name)


def workout_label(name: Any) -> Msg:
    return _m("validate.label.workout", "Workout '{name}'", name=name)


def zone_label(name: Any) -> Msg:
    return _m("validate.label.zone", "Zone '{name}'", name=name)


def unlabelled(message: Any, label: Any) -> Any:
    """``message`` without its leading ``label`` (``labelled(label, x)`` gives ``x``, code kept); plain text loses a
    leading ``"<label>: "``; anything else is returned as it is."""
    if isinstance(message, Msg) and message.code == "validate.in" and str(message.params.get("label")) == str(label):
        return message.params.get("message")
    prefix = f"{label}: "
    return message[len(prefix):] if isinstance(message, str) and message.startswith(prefix) else message


@dataclass(frozen=True)
class ResolvedTarget:
    """One definition of a zone resolved against the profile and settings (docs/data-model.md#zones-and-types).

    kind: "Pace", "HR", "Power", "Speed", "Cadence", "SwimPace", "Effort" or "None" (what each sport
    sends: ``target_kinds``). For the definition that is sent, this is what Garmin receives; "None" = the
    zone sends nothing (no definition).
    low / high: Pace in sec/km with low = the fast end (smaller number); HR in bpm (low = the cap floor for
    caps); Power in watts, Speed in km/h, Cadence in rpm, SwimPace in sec/100. None for a None target.
    centre / faster / slower: Pace only, in sec/km (tolerances as resolved seconds, never %), so progression
    runs can interpolate centre and both sides.
    assumed_sec_per_km: pace used for distance/time estimates and % recoveries: the pace centre when the zone
    has a pace definition (whatever is sent), else the zone's assumed_pace, else None (= settings.default_pace).
    mode_from: why this definition is sent: "zone" (the zone's mode), "profile" (profile zone_mode),
    "only_definition" (the chosen mode's definition is missing, the other is used), "profile_gap" (the profile lacks
    the value the chosen one needs, the other is used), "none" (no definition).
    secondary: a second target sent beside this one (bike: a cadence with a power), None without.
    name: the zone's name, for a sport that puts it in the note of a step whose zone sends nothing (None: no note).
    word: Effort only, the word that is sent ("very_hard"). unit: what ``low`` / ``high`` are per, for a sport with more
    than one (SwimPace: "m" or "yd", per 100 of it); None otherwise.
    """
    key: str
    kind: str
    low: Optional[float] = None
    high: Optional[float] = None
    centre: Optional[float] = None
    faster: Optional[float] = None
    slower: Optional[float] = None
    assumed_sec_per_km: Optional[float] = None
    is_cap: bool = False
    mode_from: str = "none"
    secondary: Optional["ResolvedTarget"] = None
    name: Optional[str] = None
    word: Optional[str] = None
    unit: Optional[str] = None


@dataclass(frozen=True)
class StepEnd:
    """How one rep or step ends, in engine units: kind in {"distance", "time", "lap", "reps", "open"} (and those a sport
    encodes itself: a swim's rest and send-off). ``value`` +
    ``unit``: the length as it was given, for a sport km or seconds don't say it all to (a count of reps; a pool length
    in m or yd)."""
    kind: str
    km: Optional[float] = None
    sec: Optional[float] = None
    value: Optional[float] = None
    unit: Optional[str] = None


@dataclass(frozen=True)
class SessionSize:
    """The size of one session (D-W357): ``kind`` "distance" (``value`` in km) or "time" (seconds)."""
    kind: str
    value: float


@dataclass(frozen=True)
class FillRules:
    """How Fill steps share what a session's size leaves, in the size's unit (km or seconds): the first of two shares
    is rounded to ``round_to``, and a share below ``minimum`` is refused."""
    round_to: float
    minimum: float


@dataclass(frozen=True)
class Estimate:
    """What one step, or a whole session, is expected to take: seconds and km (0 where the sport can't tell)."""
    sec: float = 0.0
    km: float = 0.0


@dataclass
class RaceLeg:
    """One leg of a race day as a session of its sport (``SportModule.race_leg``)."""
    fields: Dict[str, Any]                  # the session's own: its size, and what the day changes in the workout
    km: Optional[float] = None              # its distance when the session has none: a leg that stays in the app


@dataclass(frozen=True)
class SportTotal:
    """A sport's own total over some sessions, in its own unit (D-W358): ``unit`` "km" or "time" (``value`` in km or
    seconds), or a unit of the sport's own; ``text`` is the value as a short text ("42.5 km", "3h15")."""
    unit: str
    value: float
    text: str


# ----------------------------------------------------------------------------- executable nodes
@dataclass(eq=False)
class Step:
    """One executable step (identity matters: fills and the halfway split point at Step objects)."""
    type: str
    end: str                                # "distance" | "time" | "lap" | "reps" | "fill"
    km: Optional[float] = None
    sec: Optional[float] = None
    lap_km: Optional[float] = None
    share: float = 1.0
    target: Optional[str] = None            # zone key, None = no target
    progress_to: Optional[str] = None
    note: Optional[str] = None
    recovery: bool = False                  # a set's recovery/rest (skip-last-recovery applies to it)
    id: Optional[str] = None                # block id for run steps, None inside sets
    label: Optional[str] = None             # QoL-15: a rep's own length text ("1000 m", "1 mi") for the step summary
    value: Optional[float] = None           # WP17: ``StepEnd.value`` / ``unit`` (a count of reps, a length as given)
    unit: Optional[str] = None
    source: Any = None                      # WP17: what the step was made from (a block, a set's segment, a recovery, or
    #                                         what ``expand_block`` put there), for ``garmin_step_extras``; the engine never reads it

    def step_end(self) -> StepEnd:
        """The end as the sport encodes it (a Fill step has none before the engine gives it its share)."""
        return StepEnd(self.end, km=self.lap_km if self.end == "lap" else self.km, sec=self.sec, value=self.value,
                       unit=self.unit)


@dataclass(eq=False)
class Repeat:
    reps: int
    children: List["Node"]
    skip_last: bool = False
    id: Optional[str] = None


@dataclass(eq=False)
class Line:
    """A block of a sport's own kind once expanded (``SportModule.expand_block``): its steps and repeats, shown as one
    text (``block_text``)."""
    text: str
    children: List["Node"]
    id: Optional[str] = None


Node = Union[Step, Repeat, Line]


@dataclass(frozen=True)
class BlockContext:
    """What a sport's own block is expanded in: the workspace, the profile of the day's date, the workout, whether the
    block sits inside a repeat, whether it is the workout's last block, and the kinds of the blocks after it."""
    ws: Workspace
    profile: Profile
    workout: Workout
    in_repeat: bool = False
    last: bool = False
    units: Optional[Units] = None
    later: Tuple[str, ...] = ()


@dataclass(frozen=True)
class NameContext:
    """What a session's name may be made from beside its size (``SportModule.name_values``): the workspace, the profile of
    the day's date, the workout with the day's blocks, and those blocks built (a Fill step has its share)."""
    ws: Workspace
    profile: Profile
    workout: Workout
    nodes: Sequence[Node] = ()


@dataclass
class PatternChoice:
    """The resolved parameters of a pattern set on one day (after defaults)."""
    sets: int
    reps: int
    length: float
    unit: str
    recovery_pct: Optional[float]
    extra: Dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class WorkoutContext:
    """What ``validate_workout`` may look at beside the blocks: the workspace's types and zones, ``refs``, what the
    sport itself picked from the workspace (``SportModule.workout_refs``), and on a day the profile of its date."""
    types: Dict[str, WorkoutType]
    zones: Dict[str, Zone]
    refs: Any = None
    profile: Optional[Profile] = None


def has_fill(blocks: Optional[Sequence[Block]]) -> bool:
    """Whether a block tree has a Fill step (at any depth; one inside a repeat is refused elsewhere)."""
    return any((b.kind == "step" and b.ends == "Fill") or (b.kind == "repeat" and has_fill(b.blocks))
               for b in blocks or [])


class SportModule(abc.ABC):
    """One sport. Registered under ``key`` (equal to the ``sport`` field in the data)."""

    #: The value of the ``sport`` field this module serves ("run").
    key: str = ""

    # ------------------------------------------------------------------ the size of a session (WP17, D-W357)
    def size_kinds(self) -> Tuple[str, ...]:
        """What a session of this sport may be sized by, the usual one first: "distance" (``km``) and / or "time"
        (``duration``); () = no size (the steps say it all). With two, one workout serves both and the session says
        which it uses, never both. Default: a distance."""
        return (DISTANCE,)

    def size_kind(self) -> Optional[str]:
        """The usual size kind: the unit this sport's totals count in. A sport whose usual size is a distance is one the
        week's km counts (D-W358)."""
        return next(iter(self.size_kinds()), None)

    def fill_use(self) -> str:
        """Whether a workout has Fill steps: "required" (every one needs one or two), "optional", or "none"."""
        return FILL_REQUIRED if self.size_kinds() else FILL_NONE

    def fill_rules(self, kind: str, settings: Settings) -> FillRules:
        """The rounding and minimum of the Fill steps of a session sized by ``kind``: km from the settings; a time to
        5 minutes, at least 5 minutes each. (A workout's own ``fill_min_km`` wins for a distance.)"""
        if kind == TIME:
            return FillRules(round_to=300, minimum=300)
        return FillRules(round_to=settings.fill_round_km, minimum=settings.fill_min_km)

    def size_text(self, size: SessionSize, units: Optional[Units] = None) -> str:
        """A size as names (``{size}``) and messages show it: "10 km", "6.2 mi", "1h15"."""
        return fmt_hours(size.value) if size.kind == TIME else or_metric(units).name_dist(size.value)

    def name_values(self, size: Optional[SessionSize], total: Callable[[], Estimate], units: Optional[Units] = None,
                    context: Optional[NameContext] = None) -> Dict[str, str]:
        """What the placeholders of name patterns and descriptions give, without the braces: ``km`` and ``dist`` for a
        session sized by distance (else empty), ``size`` for any size. ``total()`` is the session's estimate, for a
        sport that names a session by its steps' total; ``context``: what else a name may say (a pool's unit). A key given
        here wins over the core's own (``main``, ``extras``)."""
        by_km = size is not None and size.kind == DISTANCE
        return {"km": fmt_number(size.value) if by_km else "",
                "dist": or_metric(units).name_dist(size.value) if by_km else "",
                "size": self.size_text(size, units) if size is not None else ""}

    def pattern_size(self) -> str:
        """How a new workout's name pattern ends: the size the sport's sessions show ("" when they have none)."""
        kinds = self.size_kinds()
        return "" if not kinds else " · {dist}" if kinds == (DISTANCE,) else " · {size}"

    def halfway_split(self) -> bool:
        """Whether the halfway split (one Fill step cut in two at the session's half) is offered. Default: no."""
        return False

    # ------------------------------------------------------------------ vocabulary
    def label(self) -> str:
        """The sport's English name ("Run"); the screens have their own word per language (``enum.sport.<key>``)."""
        return self.key.capitalize()

    @abc.abstractmethod
    def step_types(self) -> Tuple[str, ...]:
        """Step block types offered by the workout builder
        (run: Warm-up, Run, Interval, Recovery, Rest, Cool-down, Progression)."""

    def steps_without_zone(self) -> Tuple[str, ...]:
        """Step types that don't take their workout type's default zone: one of them without a target has none (a ride's
        Rest). Default: none."""
        return ()

    def max_km(self) -> Optional[float]:
        """The longest session this sport takes, km. Default: None, not checked."""
        return None

    @abc.abstractmethod
    def end_kinds(self) -> Tuple[str, ...]:
        """How a step can end, as the ``ends`` field names them (run: Distance, Time, Lap button, Fill)."""

    @abc.abstractmethod
    def new_workout_default(self) -> WorkoutTemplate:
        """QoL-20 (D-W288): what *New workout* starts from while the athlete has saved no template: a fresh object each
        call (the caller may change it). ``type`` None = the type most of the library's workouts use."""

    def default_zones(self) -> List[Zone]:
        """The zones added the first time the sport is enabled (D-W355), fresh objects. Keys are unique across the
        workspace, so they carry the sport's name ("bike_endurance"). Default: none."""
        return []

    def default_types(self) -> List[WorkoutType]:
        """The workout types added the first time the sport is enabled (D-W355), as ``default_zones``."""
        return []

    def type_names(self, lang: str) -> Dict[str, str]:
        """``default_types``' names in another language of the screens ("fr"), by key. Default: none, so theirs."""
        return {}

    def zone_names(self, lang: str) -> Dict[str, str]:
        """The same for ``default_zones``."""
        return {}

    def units(self) -> Tuple[str, ...]:
        """Length units a rep/segment may use, in display order (run: "m", "km", "min", "s").
        Distance units end a step by distance; time units by time (see ``rep_end``). Default: none (a sport without sets)."""
        return ()

    def set_kinds(self) -> Tuple[str, ...]:
        """Set kinds offered by the set builder (run: Hill sprints, Strides, VO2max, Tempo, Hill repeats,
        Race pace, Race). Every kind is an ordinary set: any number of set blocks of any kind, in any order,
        and any one of them may be flagged as the main set. Default: none."""
        return ()

    def speed_kinds(self) -> Tuple[str, ...]:
        """Set kinds that turn a day's type into its type's ``speed_type`` on the calendar ("GA" ->
        "GA + speed"), whether main or not (run: Strides, Hill sprints). Default: none."""
        return ()

    def recovery_params(self) -> Dict[str, str]:
        """Recovery kind (``Recovery.by``) -> the per-use param that sets it (run: "% of rep" -> recovery_pct). Default:
        none."""
        return {}

    def closing_step_type(self) -> str:
        """The step type that closes a workout (run: Cool-down): a new block is added before the trailing ones.
        Default: "" (none: added last)."""
        return ""

    def estimate_formula(self) -> str:
        """The formula behind ``estimate_profile``, in words, for the screen that shows the suggestions. Default:
        nothing to explain."""
        return ""

    def target_kinds(self) -> Tuple[str, ...]:
        """Kinds a resolved zone can send (run: "Pace", "HR", "None"). Default: no target."""
        return ("None",)

    def zone_modes(self) -> Tuple[str, ...]:
        """Zone definitions this sport supports, i.e. the values of ``Zone.mode`` and of the profile's
        ``zone_mode`` (run: "hr", "pace"). Later sports add e.g. "power". Default: none (a sport without zones)."""
        return ()

    def profile_pace_keys(self) -> Tuple[str, ...]:
        """Profile paces this sport offers, in display order, all optional (run: easy, mp, hmp, lt, 10k, 5k, 3k, vo2,
        mile). Used by the profile form, the pace comparison and the pace estimate; the sport's validation owns the
        ordering warning. Default: none."""
        return ()

    # ------------------------------------------------------------------ lengths and text
    def length_text(self, length: float, unit: str, thousands: bool = False) -> str:
        """Rep length as shown in names and notes: "1000 m", "13 km", "20 min", "12s", "75 sec", "2 min".
        ``thousands`` adds a thousands separator ("1,000 m") for watch notes. Must match today's
        ``plan.length_text`` exactly (golden tests)."""
        return f"{length:,g} {unit}" if thousands else f"{length:g} {unit}"

    def rep_end(self, length: float, unit: str) -> StepEnd:
        """How a rep of ``length`` ``unit`` ends: distance (km) for m/km, time (sec) for min/s."""
        raise ValueError(_m("validate.unit_one_of", "Unit must be one of {choices}", choices=', '.join(self.units())))

    def pace_text(self, sec_per_km: float, units: Optional[Units] = None) -> str:
        """Pace as text for names, summaries and previews ("4:25"; per mile in imperial)."""
        return or_metric(units).pace(sec_per_km)

    # ------------------------------------------------------------------ zones and targets
    def sent_mode(self, zone: Zone, profile: Profile) -> Tuple[Optional[str], str]:
        """Which definition of the zone is sent to Garmin, and why: ``(mode, mode_from)``.

        mode = ``zone.mode`` if set ("zone"), else the profile's default for this sport ("profile",
        run: ``profile.run.zone_mode``). If the zone has no definition for that mode, the other definition is
        used ("only_definition"). With no definition at all: ``(None, "none")``, nothing is sent. Default:
        nothing is sent."""
        return None, "none"

    def resolve_definitions(self, zone: Zone, profile: Profile, settings: Settings) -> Dict[str, ResolvedTarget]:
        """Every definition the zone has, resolved (keys from ``zone_modes()``: run "hr" and/or "pace"), for
        the zones table and the zone editor, which show both. Same formulas as ``resolve_zone``. Default: none."""
        return {}

    def resolve_zone(self, zone: Zone, profile: Profile, settings: Settings) -> ResolvedTarget:
        """Resolve the definition that is sent (``sent_mode``) against the profile (docs/data-model.md#zones-and-types).

        Pace: centre from the profile (± offset_s), % of a profile pace, or absolute; low = centre - faster,
        high = centre + slower, each side in s or % (missing side: settings.default_pace_tolerance).
        HR: bpm = ROUND(pct/100 x max) | ROUND(rest + pct/100 x (max - rest)) | ROUND(pct/100 x LTHR),
        rounding half away from zero like Excel; a cap (low_pct null) gets settings.hr_cap_floor_bpm as low.
        No definition: kind "None". In every case ``assumed_sec_per_km`` = the pace centre when the zone has a
        pace definition, else its assumed_pace (None when it has none).
        Raises ``ValueError`` with a user-facing message when the profile lacks a referenced value
        (validation reports it as an issue first). Default: no target."""
        return ResolvedTarget(key=zone.key, kind="None")

    def progression_definition(self, zone: Zone, profile: Profile, settings: Settings) -> ResolvedTarget:
        """The definition a progression step interpolates, whatever the zone's send mode (run: the pace
        definition, resolved as in ``resolve_zone``). Raises ``ValueError`` when the zone has none. Default:
        this sport has no progressions."""
        raise ValueError(_m("engine.no_progression", "this sport has no Progression step"))

    def interpolate_targets(self, start: ResolvedTarget, end: ResolvedTarget, i: int, n: int) -> ResolvedTarget:
        """``i`` / ``n`` of the way of a progression: centre and both tolerances interpolated linearly
        from ``start`` to ``end`` (equal to today's centre/half-width rule for symmetric targets). Progressions
        always use the zones' pace definitions, whatever their send mode (validation requires both)."""
        raise ValueError(_m("engine.no_progression", "this sport has no Progression step"))

    def step_target(self, step: "Step", resolved: Optional[ResolvedTarget]) -> Optional[ResolvedTarget]:
        """What a step sends, from its zone's ``resolved`` target (None: no zone) and what the step itself carries
        (``step.source``: a cadence beside the power). Default: the zone's target as it is."""
        return resolved

    def value_text(self, target: ResolvedTarget, profile: Profile,
                   units: Optional[Units] = None) -> Tuple[Optional[str], Optional[str]]:
        """The two ends of a resolved definition as the zones table shows them, without a unit ("4:20", "150"); None for
        an end it doesn't have. Default: a pace as ``pace_text``, anything else as a whole number."""
        def text(v: Optional[float]) -> Optional[str]:
            if v is None:
                return None
            return self.pace_text(v, units) if target.kind == "Pace" else f"{v:.0f}"
        return text(target.low), text(target.high)

    def value_unit(self, kind: str) -> str:
        """The unit that goes after ``value_text``, where a zone is one text (an import's preview)."""
        return {"Pace": "/km", "HR": " bpm"}.get(kind, "")

    def definition_text(self, zone: Zone) -> str:
        """What a zone is before any profile ("88-94 % FTP"), for a sport whose zones can't be shown in values while
        the profile lacks theirs. Default: "" (nothing to say)."""
        return ""

    def zone_rank(self, zone: Zone, resolved: Dict[str, ResolvedTarget]) -> Optional[Tuple[Any, ...]]:
        """Where a zone stands among its sport's, for the display order (lowest first; tuples of one shape), from its
        own definitions and ``resolved`` (``resolve_definitions``; {} when that failed). Default: None, the order by
        assumed pace of ``alex.profile.zone_order``."""
        return None

    def target_text(self, target: Optional[ResolvedTarget], units: Optional[Units] = None) -> str:
        """Short text for summaries and the .ics: "HR ≤152", "HR 155-163", "@ 4:20-4:30/km" ("@ 6:58-7:15/mi"),
        or "". Default: nothing."""
        return ""

    # ------------------------------------------------------------------ naming
    def pattern_name(self, set_: Set, choice: PatternChoice, pattern_default_pct: Optional[float],
                     zones: Dict[str, Zone]) -> str:
        """Name of a pattern set filled in by a block (+ a day's override): [sets×][reps×]length+unit; Race pace
        adds " @ target"; Race turns km into "5K" / "half marathon" / "marathon"; a recovery % that differs from
        the pattern default adds " (X% rec)". Strides and hill sprints patterns are named like their custom
        sets ("6 strides", "6×10s hills"). Must match today's ``plan.pattern_name`` exactly. Default: the
        count and the length."""
        count = "".join(f"{n}×" for n in (choice.sets, choice.reps) if n and n > 1)
        return count + self.length_text(choice.length, choice.unit)

    def set_auto_name(self, set_: Set, zones: Optional[Dict[str, Zone]] = None) -> str:
        """Auto name of a custom set: "5×1000 m", "2×(1200-800-800 m)", "14+12 min", "6×12s hills",
        "2×5 strides", "13 km @ MP". ``name_override`` wins when set (handled by the engine).
        ``zones`` (key -> zone) gives zone names for names that show one (run: Race pace " @ MP"); WP1 added
        it (docs/DECISIONS.md D-W35)."""
        parts = [(f"{seg.reps}×" if (seg.reps or 1) > 1 else "") + self.length_text(seg.length, seg.unit) for seg in set_.segments]
        text = ", ".join(parts)
        return (f"{set_.sets}×" if (set_.sets or 1) > 1 else "") + (f"({text})" if len(parts) > 1 else text)

    def pattern_choice_warnings(self, set_: Set, choice: PatternChoice) -> List[str]:
        """Warnings for pattern parameters a block or a day sets explicitly (run: a VO2max recovery % outside
        50-90%). Only called when the recovery % is given in ``params``, as the Excel calendar did. Default: none."""
        return []

    def extras_added_text(self, set_name: str) -> str:
        """Name part for a non-main set block a day adds, or whose resolved name differs from the library
        block's (a swapped set): run " + {set_name}" (" + 6 strides")."""
        return " + " + set_name

    def extras_removed_text(self, set_kind: str) -> str:
        """Name part for a non-main library set block a day removes: run " (no strides)",
        " (no hill sprints)"; other kinds " (no <kind in lower case>)"."""
        return f" (no {set_kind.lower()})"

    def distance_text(self, km: float, units: Optional[Units] = None) -> str:
        """A distance in step summaries and the .ics (run: "400 m" below 1 km, else "6.0 km"; imperial "0.25 mi",
        "6.2 mi")."""
        return or_metric(units).dist(km)

    def duration_text(self, sec: float) -> str:
        """A duration in step summaries (run: "3:05")."""
        return fmt_mmss(sec)

    def lap_text(self) -> str:
        """A step that ends with the lap button, in summaries (run: "until lap")."""
        return "until lap"

    def between_sets_note(self) -> str:
        """Watch note of the rest a set puts between its sets (run: "Easy jog between sets")."""
        return "Rest between sets"

    def progression_stage_note(self, i: int, n: int, centre: float, units: Optional[Units] = None) -> str:
        """Watch note of progression stage ``i`` (0-based) of ``n`` at ``centre`` sec/km
        (run: "Progression stage 2/4: 5:40/km")."""
        return ""

    def progression_summary(self, km: float, n: int, first_centre: float, last_centre: float,
                            units: Optional[Units] = None) -> str:
        """Summary of a whole progression step (run: "Progression 12.0 km: 4 × 3.0 km, 6:10 → 5:13")."""
        return ""

    def ics_category(self) -> str:
        """CATEGORIES value of the .ics events (run: "Running")."""
        return self.label()

    def activity_noun(self) -> str:
        """What one workout is called in calendar texts (run: "run", as in "after the run")."""
        return self.key

    def edited_text(self) -> str:
        """Name part for a day whose run steps or block order differ from the library workout (step overrides,
        added or removed run steps, a day-local block order): run " (edited)". Two different payloads under
        one name stay an error (today's rule); "save this day as a new workout" is the way out."""
        return " (edited)"

    def own_name(self, workout: Workout, extras: str) -> Optional[str]:
        """A session's name without the prefix, for a sport whose workouts have no name pattern (strength: the workout's
        name and what the day changes). Default: None, the name pattern."""
        return None

    def joined_name(self, name: str) -> str:
        """A name pattern filled in, without the parts between its " · " that say nothing (a workout without a name yet:
        "1h", not " · 1h")."""
        return " · ".join(p for p in name.split(" · ") if p.strip()).strip()

    def event_lines(self, day: Any) -> Optional[List[str]]:
        """The steps one line per line, for a sport whose events, print and calendar rows show them so (a day of the
        engine's with its payload built, or a frozen one). Default: None, the summary."""
        return None

    def lines_from_norm(self, ws: Workspace, steps: Sequence[NormStep],
                        extras: Optional[Dict[str, Any]] = None) -> Optional[List[str]]:
        """``event_lines`` of a frozen day known by its steps only (``extras``: its snapshot's Garmin workout fields).
        Default: None."""
        return None

    def seconds_from_norm(self, steps: Sequence[NormStep], profile: Optional[Profile] = None) -> Optional[float]:
        """The time estimate of a frozen day known by its steps only (``profile``: what an estimate may need, a speed).
        Default: None (no estimate)."""
        return None

    def preview_extras(self, day: Any) -> Dict[str, Any]:
        """More keys of the preview of a day (engine ``Day``, its payload built). Default: none."""
        return {}

    def uses_exercises(self) -> bool:
        """Whether this sport's workouts name exercises (the workspace's *My exercises*). Default: no."""
        return False

    def paste_lines(self, text: str) -> List[Dict[str, Any]]:
        """A pasted text read into lines (``{text, read, name, sets, length, unit, per_side, load, note}``), for a sport
        of exercise lines. Default: none."""
        return []

    def read_lines(self, text: str, ws: Workspace, pool: Optional[Pool] = None,
                   lang: str = "en") -> Optional[List[Dict[str, Any]]]:
        """A typed or pasted text read into this sport's own lines (``POST /api/sports/{sport}/read-lines``), one row per
        line of the text: ``{text, read, blocks, messages, zone}``. ``blocks``: the ``Block``s it gives, without ids ([]
        for a line that only sets the type of the ones below); ``messages``: what wasn't understood (coded); ``zone``: a
        ``Zone`` that would make it readable, or None. ``pool``: the workout's own (None: the profile's); ``lang``: the
        language of the screens, whose words are read beside the English ones. Default: None, not offered."""
        return None

    def wu_cd_text(self, steps: Sequence[Tuple[str, float]], units: Optional[Units] = None) -> str:
        """The short text under a day's name on the calendar for its lead-in and lead-out steps (WP4,
        ``/api/preview/workout`` ``wu_cd_text``). ``steps`` are the day's top-level run steps as (step type, km), in
        order. Run: "WU 3 km · CD 2.5 km" for the warm-up and cool-down steps. Default: nothing."""
        return ""

    # ------------------------------------------------------------------ Garmin encoding
    def garmin_blocker(self, day: Any, known: Optional[KnownExercise] = None) -> Optional[str]:
        """Why a session of this sport can't be sent to Garmin (a coded message for the athlete), else None. A blocked
        session is left out of a push with that reason; the rest of the push goes on. ``known``: whether Garmin's own
        exercise list has a pair (None: there is no copy of the list to ask). Default: none."""
        return None

    def plan_only(self, workout: Workout) -> bool:
        """Whether the sessions of ``workout`` stay in the app: Garmin has nothing for them (an open-water swim). A push
        and the Garmin export pass over them without a reason, unlike a blocked one, and what a push sent before is
        removed like a deleted session's. Default: no."""
        return False

    def legs_clash(self, extras: Sequence[Dict[str, Any]]) -> Optional[str]:
        """Why legs of this sport can't be in one multisport workout (a coded message), from the Garmin workout fields of
        each (``garmin_workout_extras``), else None: a workout has one pool. Default: none."""
        return None

    def can_be_leg(self) -> bool:
        """Whether a session of this sport can be a leg of a multisport session (``alex/multisport.py``). Default: no."""
        return False

    # ------------------------------------------------------------------ race days (sports/multisport.md#race-days)
    def race_unit(self) -> str:
        """The unit a race's distance is typed in, "km" or "m". Default: km."""
        return "km"

    def race_workout(self, metres: float, open_water: bool, lang: str, profile: Profile) -> Optional[Workout]:
        """The workout a race day adds to the library while the athlete has none for this sport: one step long, without a
        target of its own (the day gives it one). ``type``: the default type it would be, used when the athlete has it.
        No id. Default: none (such a sport is never in a race)."""
        return None

    def fits_race(self, workout: Workout, open_water: bool) -> bool:
        """Whether a leg of a race can be a session of ``workout``. Default: one that takes a distance."""
        return SIZE_FIELDS[DISTANCE] in self.session_fields(workout)

    def race_target_block(self, workout: Workout) -> Optional[Block]:
        """The step whose target a race day may choose: the only one of a one-step workout. None: the workout has more
        than one, and keeps its own targets."""
        only = workout.blocks[0] if len(workout.blocks) == 1 else None
        return only if only is not None and only.kind not in ("set", "repeat") else None

    def race_leg(self, workout: Workout, metres: float, zone: Optional[Zone], profile: Profile) -> RaceLeg:
        """``metres`` of ``workout`` (one that fits, ``fits_race``) as a session, at ``zone`` (None = the workout's own
        target). Default: the distance is the session's size, the zone its only step's for the day."""
        block = self.race_target_block(workout)
        fields: Dict[str, Any] = {SIZE_FIELDS[DISTANCE]: round(metres / 1000, 3)}
        if zone is not None and block is not None and block.target != zone.key:
            fields["overrides"] = {block.id: {"target": zone.key}}
        return RaceLeg(fields)

    def stops_the_rest(self) -> bool:
        """Whether a session of this sport that can't be built, or whose name another workout already has, stops a whole
        push and export until it is fixed (default: yes). No: that session alone is left out, with the reason."""
        return True

    def garmin_lost(self, sent: Dict[str, Any], stored: Dict[str, Any]) -> List[str]:
        """What Garmin didn't keep of a workout it accepted (coded messages), from the payload sent and the workout as
        Garmin has it. Only asked for a sport whose workouts name exercises (``uses_exercises``). Default: nothing."""
        return []

    def replaces_phases(self) -> bool:
        """Whether the text phases of a day (``strength_phases``, "+ strength") can become sessions of this sport
        (``alex/phases.py``). Default: no."""
        return False

    @abc.abstractmethod
    def garmin_sport_type(self) -> Dict[str, Any]:
        """The ``sportType`` object for payloads and segments (run: id 1, key "running")."""

    @abc.abstractmethod
    def garmin_step_type(self, step_type: str) -> Dict[str, Any]:
        """``stepType`` for a run-step block type (run: warm-up 1, cool-down 2, run/interval/progression 3,
        recovery 4, rest 5). Repeat (6) is encoded by the engine; nesting is limited by max_repeat_depth()."""

    def max_repeat_depth(self) -> int:
        """How deep repeat groups may nest in one Garmin workout (a set inside a repeat block adds its own
        level). Run: 1, no nesting (D-W36, decided Oct 22, 2026: Garmin's web editor can't edit nested repeats).
        The engine refuses deeper trees when it builds a payload; ``validate_workout`` reports them first. Default: 1."""
        return 1

    def sends_nested_repeats(self) -> bool:
        """Whether a repeat inside a repeat goes to Garmin as one. No: the outer one is written out pass after pass when
        the payload is built (its blocks, texts and names stay what they are). Default: yes."""
        return True

    def skips_a_last_rep(self) -> bool:
        """Whether a repeat "none after the last" that ends with a set ending with a rep leaves that rep out of its last
        pass (D-W432, run). Default: no, only a recovery is left out; without one the last pass is like the others."""
        return False

    def garmin_end_condition(self, end: StepEnd) -> Dict[str, Any]:
        """``endCondition`` + ``endConditionValue`` (lap 1, time 2 in s, distance 3 in m rounded to 10 m, reps 10 with
        the count)."""
        cid, ckey = GARMIN_END.get(end.kind, GARMIN_END["lap"])
        out: Dict[str, Any] = {"endCondition": {"conditionTypeId": cid, "conditionTypeKey": ckey,
                                                "displayOrder": cid, "displayable": True}}
        if end.kind == "distance":
            out["endConditionValue"] = float(round(end.km * 100) * 10)     # metres, rounded to 10 m
        elif end.kind == "time":
            out["endConditionValue"] = float(end.sec)
        elif end.kind == "reps":
            out["endConditionValue"] = float(end.value)
        return out

    def garmin_target(self, target: Optional[ResolvedTarget]) -> Dict[str, Any]:
        """``targetType`` + values (and the secondary target's, where the sport has one). None = no.target (1); HR =
        heart.rate.zone (4) in bpm low/high; a sport adds its own kinds (run: pace.zone (6) in m/s with **value one =
        the fast end**)."""
        if target is None or target.kind == "None":
            return {"targetType": {"workoutTargetTypeId": 1, "workoutTargetTypeKey": "no.target", "displayOrder": 1}}
        if target.kind == "HR":
            return {"targetType": {"workoutTargetTypeId": 4, "workoutTargetTypeKey": "heart.rate.zone", "displayOrder": 4},
                    "targetValueOne": float(target.low), "targetValueTwo": float(target.high)}
        raise ValueError(_m("engine.target_kind", "a {kind} target can't be sent for this sport", kind=target.kind))

    def garmin_step_extras(self, step: Step) -> Dict[str, Any]:
        """More fields of one Garmin step (a stroke, a piece of equipment, an exercise and its weight), read from
        ``step.source``. Default: none."""
        return {}

    def garmin_workout_extras(self, day: Any) -> Dict[str, Any]:
        """More fields of the Garmin workout of a resolved day (engine ``Day``), such as a pool's length. They are part of
        its version. Default: none."""
        return {}

    def session_seconds(self, day: Any, estimated: float) -> float:
        """The session's duration as Garmin, the calendars and the week totals use it: the time that sizes the session (its
        Fill steps make the steps add up to it, to the second; without one it is the athlete's own figure, and it wins),
        else the steps' total."""
        return day.size.value if day.size is not None and day.size.kind == TIME else estimated

    def normalise_garmin_steps(self, payload: Dict[str, Any]) -> List[NormStep]:
        """A Garmin workout payload (ours or read back from Garmin) -> normalised steps
        (docs/sync.md#what-a-push-stores): no ids/orders/display fields; pace in sec/km rounded to 1 s with
        low = fast end whatever order Garmin returns; HR bpm; distance m; time s; reps the count; repeats nested.
        Default: the neutral reader (``alex/sports/garmin_steps.py``), which knows every type Garmin's editor offers."""
        return garmin_steps.read(payload)

    # -------------------------------------------------------------- completed activities (QoL-18, planned-vs-done.md)
    def garmin_activity_types(self) -> Tuple[str, ...]:
        """The Garmin activity types (``activityType.typeKey``) this sport accepts, as words a type key contains (run:
        "running", so road, treadmill, trail, track, indoor and virtual running all match). An activity no installed
        sport accepts (a walk, a ride) is never linked to a session: it is an "other" activity. Default: none."""
        return ()

    def accepts_activity(self, type_key: Optional[str]) -> bool:
        """Whether a completed Garmin activity of type ``type_key`` can be one of this sport's sessions."""
        return isinstance(type_key, str) and any(w in type_key for w in self.garmin_activity_types())

    def measures_distance(self) -> bool:
        """Whether a done session is compared with its plan by distance (and the week shows one), not by time. A sport not
        sized by a distance that says yes is compared with the plan's estimated km. Default: a sport whose usual size is
        a distance."""
        return self.size_kind() == DISTANCE

    # The done side of a session (docs/planned-vs-done.md#done-per-sport). The defaults are a run's: five requests, its
    # laps put on the plan's steps, paces and heart rates judged.
    def detail_calls(self) -> Sequence[Tuple[str, str, Callable[[Any], Any]]]:
        """More parts to read for the details of an activity of this sport, after the five of ``activities_read``: ``(name,
        the library's method, keep)``. The method gets the activity id, one request each; ``keep`` is the part's whitelist
        (``activities.pick``), given Garmin's answer, whatever its shape, and never raises. What it keeps is
        ``activity[name]`` in the cache. A call that fails leaves the name out: the part was never read. Default: none."""
        return ()

    def done_rows(self, plan: Optional[Dict[str, Any]], activity: Dict[str, Any]) -> Optional[Dict[str, Any]]:
        """The rows of a done session, for a sport that isn't told step by step. ``plan``: what the watch had
        (``planned_done.plan_side``: ``norm_steps`` with their repeats, ``steps``, the same laid out, and ``numbers``, the
        numbers a watch may give each of these, ``planned_done.unroll``) and its ``workspace``, None for an activity no
        session took. ``activity``: the cached details. Answers what the record takes: ``lines`` (rows of the
        sport's own) and / or ``steps`` and ``laps`` (the shared shapes), and ``alignment`` (default ``lines``). Default:
        None, the laps put on the steps (``planned_done.align``)."""
        return None

    def judges_power(self) -> bool:
        """Whether done sessions show their watts and a power target is judged by them. Default: no, even with watts."""
        return False

    def done_floor_km(self) -> float:
        """The least difference from the planned distance that makes a session shorter or longer than planned, km, when
        the percentage gives less. Default: 0.5."""
        return 0.5

    def distance_decimals(self) -> int:
        """The decimals of the km kept of a done activity (``CalendarEntry.actual.distance_km``). Default: 2."""
        return 2

    # ------------------------------------------------------------------ profile gaps (WP14, D-W203)
    def profile_gap(self, issue: Issue) -> bool:
        """Whether a validation issue is only caused by the recipient's profile lacking a value (run: "the profile has no
        'lt' pace", no LTHR, no max HR). An import preview shows such an issue as a note with a link to the Profile and
        doesn't let it block the import: the user fills the profile afterwards. Default: no issue is a profile gap."""
        return False

    # ------------------------------------------------------------------ mandatory fields (D-W93, D-W357)
    def session_fields(self, workout: Optional[Workout] = None) -> Tuple[str, ...]:
        """The size fields a session or plan day of ``workout`` may have (``km``, ``duration``); without a workout, those
        any session of this sport may have. Default: those of ``size_kinds``."""
        return tuple(SIZE_FIELDS[k] for k in self.size_kinds())

    def ignores_size(self, field: str, workout: Optional[Workout] = None) -> bool:
        """Whether a size a session of ``workout`` can't have (``session_fields``) is left alone when it is still there,
        because the workout had it once: nothing uses it, so it is no error. Default: no."""
        return False

    def mandatory_session_fields(self, workout: Optional[Workout] = None) -> Tuple[str, ...]:
        """The fields of a calendar entry (session) of ``workout`` that this sport can't do without, by their name on the
        entry: **one of them** must have a value (run: ``km``; a sport sized by time or distance: ``duration`` or
        ``km``); () = none is needed (strength). A write that leaves a session without it is refused (422). Default: the
        size, when the workout has a Fill step to give it to (``fill_use`` "required": always)."""
        use = self.fill_use()
        if use == FILL_REQUIRED or (use == FILL_OPTIONAL and workout is not None and has_fill(workout.blocks)):
            return tuple(SIZE_FIELDS[k] for k in self.size_kinds())
        return ()

    def mandatory_day_fields(self, workout: Optional[Workout] = None) -> Tuple[str, ...]:
        """The same for a plan day. A plan that isn't a draft is refused on save without them, so applying a plan never
        meets a run without distance; a draft may lack them (D-W95)."""
        return self.mandatory_session_fields(workout)

    def field_label(self, field: str, units: Optional[Units] = None) -> str:
        """A mandatory field as messages call it (``km`` -> "Total km"; "Total distance" in imperial)."""
        if field == "km" and units is not None and units.imperial:
            return _m("validate.field.total_distance", "Total distance")
        if field == "km":
            return _m("validate.field.total_km", "Total km")
        if field == "duration":
            return _m("validate.field.duration", "Duration")
        return field.replace("_", " ").capitalize()

    def size_label(self, fields: Sequence[str], units: Optional[Units] = None) -> str:
        """What a session without its size lacks ("Total km", "Duration or Total km")."""
        out = self.field_label(fields[0], units)
        for f in fields[1:]:
            out = _m("validate.field.either", "{a} or {b}", a=out, b=self.field_label(f, units))
        return out

    # ----------------------------------------------------------- the sport's own block kinds (WP17, sports/README.md)
    def block_kinds(self) -> Dict[str, Tuple[str, ...]]:
        """Block kinds of this sport's own beside step, set and repeat -> the ``Block`` fields each uses (a day may
        override those ``BlockOverride`` has too). Its ``validate_workout`` checks them. Default: none."""
        return {}

    def block_fields(self, kind: str) -> Optional[Tuple[str, ...]]:
        """The ``Block`` fields a block of ``kind`` may have in this sport (None: a kind it doesn't have). A sport with a
        field of its own on a step (a stroke) adds it here, and its ``validate_workout`` checks its value. Default: the
        shared ones for step, set and repeat, ``block_kinds``' for the others."""
        return BLOCK_FIELDS.get(kind) or self.block_kinds().get(kind)

    def segment_fields(self) -> Tuple[str, ...]:
        """The ``Segment`` fields of this sport's own beside the shared ones (bike: cadence); its ``validate_set`` checks
        their values. Default: none."""
        return ()

    def step_end(self, block: Block) -> StepEnd:
        """How a plain step (not a Fill) ends, from its block. Raises ``ValueError`` or ``TypeError`` when its value is
        missing. Default: ``km``, ``time`` or ``lap_km``, by ``ends``; ``value`` and ``unit`` say the length as given."""
        if block.ends == "Distance":
            return StepEnd("distance", km=float(block.km), value=float(block.km), unit="km")
        if block.ends == "Time":
            sec = parse_mmss(block.time)
            return StepEnd("time", sec=sec, value=sec, unit="s")
        return StepEnd("lap", km=float(block.lap_km or 0))

    def expand_block(self, block: Block, context: BlockContext) -> List[Node]:
        """A block of one of ``block_kinds`` as steps and repeats. Raises ``ValueError`` (user-facing) when it can't be
        built."""
        raise ValueError(_m("engine.unknown_kind", "block {id}: unknown kind '{kind}'", id=block.id, kind=block.kind))

    def finish_step(self, step: Step, context: BlockContext) -> Step:
        """A step block (not a set's or a line's step) once it is built: a sport that needs more of its workout in
        ``garmin_step_extras`` puts it in ``step.source``. Default: the step as it is."""
        return step

    def block_text(self, block: Block, context: BlockContext) -> str:
        """The same block as one text, for summaries, calendar events and print ("Split squat 2×10/side")."""
        return block.kind

    def reps_text(self, value: float) -> str:
        """A step that ends on a count, in summaries ("10 reps")."""
        return f"{value:g} rep" + ("" if value == 1 else "s")

    def workout_keys(self) -> Tuple[str, ...]:
        """The optional ``Workout`` fields of this sport's own (a typed duration, a pool), which a copy made from a day
        keeps. Default: none."""
        return ()

    # ------------------------------------------------------------------ share files, and what a session's row says
    def shared_workout(self, workout: Workout, profile: Profile) -> Workout:
        """The workout as a share file carries it: with what it takes from the sender's profile and can't be read without
        (a pool's length and unit). Default: as it is."""
        return workout

    def received_workout(self, workout: Workout, profile: Profile, mine: Optional[Workout] = None) -> Workout:
        """The same on the way in: without what the recipient's profile says already. ``mine``: the recipient's workout of
        that id. Default: as it is."""
        return workout

    def share_note(self, workout: Workout, profile: Profile) -> Optional[str]:
        """What an import's preview says of a workout beside its size (coded: the pool it is for). Default: nothing."""
        return None

    def session_facts(self, day: Any) -> Dict[str, str]:
        """More keys of a session's row on the calendar and of a plan day's (the total and the pool of a swim, as texts),
        from a resolved day or a frozen one. Default: none."""
        return {}

    # ------------------------------------------------------------------ frozen days: back from normalised steps (D-W69)

    @abc.abstractmethod
    def step_type_from_norm(self, step_type: str) -> str:
        """A normalised step type (warmup, cooldown, interval, recovery, rest, other) -> this sport's block step type.
        Used to render a frozen day from its snapshot and to save a frozen day as a workout."""
        raise NotImplementedError

    def target_from_norm(self, step: NormStep) -> Optional[ResolvedTarget]:
        """The target of a normalised step as ``garmin_target`` takes it (a pace or a heart rate; a sport with other
        kinds adds them: an effort is ``t.type`` "effort" with ``t.word``)."""
        t = step.target
        if t is None or t.low is None or t.high is None or t.type not in ("pace", "hr"):
            return None
        return ResolvedTarget(key="", kind="Pace" if t.type == "pace" else "HR", low=t.low, high=t.high)

    def end_from_norm(self, step: NormStep, extras: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
        """The Garmin end of a normalised step (``endCondition`` and what goes with it), for a sport with ends of its own
        (a send-off) or a unit on them; ``extras``: the snapshot's Garmin workout fields (a pool's unit). Default: a
        distance, a time or a count as ``garmin_end_condition`` writes them, anything else the lap button."""
        if step.end == "distance":
            return self.garmin_end_condition(StepEnd("distance", km=(step.end_value or 0) / 1000))
        if step.end == "time":
            return self.garmin_end_condition(StepEnd("time", sec=step.end_value or 0))
        if step.end == "reps":
            return self.garmin_end_condition(StepEnd("reps", value=step.end_value or 0))
        return self.garmin_end_condition(StepEnd("lap"))

    def step_extras_from_norm(self, step: NormStep, extras: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
        """``garmin_step_extras`` of a normalised step: the same Garmin fields, read from what the sport's
        ``normalise_garmin_steps`` kept of them on the step (an exercise, a weight). They are written over the step's
        other fields. Default: none. (The workout's own fields need no hook: a snapshot keeps ``garmin_workout_extras``
        as it was, ``extras``, given here too.)"""
        return {}

    def block_fields_from_norm(self, step: NormStep) -> Dict[str, Any]:
        """The fields of this sport's own that a normalised step gives back to a step block ({field: value}: a
        cadence). Default: none."""
        return {}

    def block_from_norm(self, step: NormStep, in_repeat: bool, last: bool) -> Optional[Block]:
        """A normalised step, or a whole repeat, as a block of the sport's own (its kind and fields; the caller gives the
        id): what ``expand_block`` made of it, read back. None: a plain step or repeat, as for any sport (default)."""
        return None

    def workout_from_norm(self, extras: Dict[str, Any]) -> Dict[str, Any]:
        """The ``Workout`` fields of the sport's own (a pool's length) that a frozen day saved as a workout gets, from the
        Garmin workout fields its snapshot kept (``extras``). Default: none."""
        return {}

    def payload_from_norm(self, name: str, description: str, steps: Sequence[NormStep], duration_s: float, tag: str,
                          version: str, extras: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
        """A Garmin payload rebuilt from a frozen day's normalised steps (its snapshot is the truth, D-W69): same
        layout as the engine's (repeat groups, ``[tag:version]`` line), values as the snapshot stores them (pace to
        1 s), with the sport's own fields (``step_extras_from_norm`` per step, ``extras`` on the workout). Only used when
        the current definitions no longer give the snapshot's workout."""
        order, groups = [0], [0]

        def target(n: NormStep) -> Optional[ResolvedTarget]:
            return self.target_from_norm(n)

        def step(n: NormStep, child: Optional[int]) -> Dict[str, Any]:
            order[0] += 1
            j: Dict[str, Any] = {"type": "ExecutableStepDTO", "stepOrder": order[0],
                                 "stepType": self.garmin_step_type(self.step_type_from_norm(n.step_type or "other"))}
            j.update(self.end_from_norm(n, extras))
            j.update(self.garmin_target(target(n)))
            j.update(self.step_extras_from_norm(n, extras))
            if n.note:
                j["description"] = n.note
            if child is not None:
                j["childStepId"] = child
            return j

        def emit(n: NormStep, child: Optional[int]) -> Dict[str, Any]:
            if n.kind != "repeat":
                return step(n, child)
            order[0] += 1
            groups[0] += 1
            gid, count = groups[0], int(n.count or 1)
            g: Dict[str, Any] = {"type": "RepeatGroupDTO", "stepOrder": order[0],
                                 "stepType": {"stepTypeId": 6, "stepTypeKey": "repeat", "displayOrder": 6},
                                 "childStepId": gid, "numberOfIterations": count,
                                 "endCondition": {"conditionTypeId": 7, "conditionTypeKey": "iterations",
                                                  "displayOrder": 7, "displayable": False},
                                 "endConditionValue": float(count), "smartRepeat": False, "workoutSteps": []}
            if n.skip_last:
                g["skipLastRestStep"] = True
            g["workoutSteps"] = [emit(c, gid) for c in n.steps or []]
            return g

        desc = (description or "").strip()
        tagline = f"[{tag}:{version}]"
        return {"workoutName": name, "description": (desc + "\n\n" + tagline) if desc else tagline,
                "sportType": self.garmin_sport_type(), "estimatedDurationInSecs": int(duration_s or 0),
                "workoutSegments": [{"segmentOrder": 1, "sportType": self.garmin_sport_type(),
                                     "workoutSteps": [emit(n, None) for n in steps]}],
                **(extras or {})}

    def blocks_from_snapshot(self, ws: Workspace, steps: Sequence[NormStep], target_key: Any,
                             extras: Optional[Dict[str, Any]] = None) -> List[Block]:
        """``blocks_from_norm`` for a sport whose blocks name things of the workspace (an exercise), or need the
        snapshot's Garmin workout fields (``extras``: a pool's unit). Raises ``ValueError`` when one isn't there any
        more."""
        return self.blocks_from_norm(steps, target_key)

    def blocks_from_norm(self, steps: Sequence[NormStep], target_key: Any) -> List[Block]:
        """A frozen day's normalised steps -> library blocks (``save as workout`` on a frozen day whose workout changed
        since it froze, D-W69): the sport's own blocks (``block_from_norm``), step blocks ending by distance, time or
        lap button (a count of reps, which a plain step can't end on, goes in its note), repeats with their count.
        ``target_key(NormTarget) -> key`` names the zone that gives the same target ("none" when none does)."""
        n_id = [0]

        def bid() -> str:
            n_id[0] += 1
            return f"b{n_id[0]}"

        def conv(n: NormStep, in_repeat: bool, last: bool) -> Block:
            own = self.block_from_norm(n, in_repeat, last)
            if own is not None:
                own.id = bid()
                return own
            if n.kind == "repeat":
                return Block(id=bid(), kind="repeat", reps=int(n.count or 1), skip_last=bool(n.skip_last) or None,
                             blocks=[conv(c, True, False) for c in n.steps or []])
            b = Block(id=bid(), kind="step", type=self.step_type_from_norm(n.step_type or "other"), note=n.note or None)
            if n.end == "distance" and n.end_value:
                b.ends, b.km = "Distance", round(n.end_value / 1000, 3)
            elif n.end == "time" and n.end_value:
                sec = int(round(n.end_value))
                b.ends, b.time = "Time", f"{sec // 60}:{sec % 60:02d}"
            else:
                b.ends = "Lap button"
                if n.end == "reps" and n.end_value:
                    b.note = " · ".join(x for x in (self.reps_text(n.end_value), n.note) if x)
            b.target = target_key(n.target) if n.target is not None and n.target.type != "none" else "none"
            for k, v in self.block_fields_from_norm(n).items():
                setattr(b, k, v)
            return b
        blocks = [conv(n, False, i == len(steps) - 1) for i, n in enumerate(steps)]
        # a workout fills the day's distance: the longest top-level distance step (not a warm-up or cool-down when
        # there is another one) becomes the Fill step, so the same day km gives the same distances
        cands = [(n, b) for n, b in zip(steps, blocks) if n.kind != "repeat" and b.ends == "Distance"]
        main = [(n, b) for n, b in cands if n.step_type not in ("warmup", "cooldown")] or cands
        if main and self.fill_use() == FILL_REQUIRED:
            _, fill = max(main, key=lambda nb: nb[1].km or 0)
            fill.ends, fill.km = "Fill", None
        return blocks

    # ------------------------------------------------------------------ estimates and profile
    def estimate(self, step: Step, target: Optional[ResolvedTarget], profile: Profile, settings: Settings) -> Estimate:
        """What one step takes (never a Fill: the engine gives it its share as a distance or a time first). ``target`` is
        its resolved zone. Used for the fill, week totals, % recoveries and the duration sent to Garmin. Default: a
        time is its seconds, a distance its km, anything else nothing; a sport with a pace or a speed fills in the
        other half (run: sec/km)."""
        if step.end == "time":
            return Estimate(sec=step.sec or 0.0)
        return Estimate(km=(step.km if step.end == "distance" else step.lap_km) or 0.0)

    def week_total(self, sessions: Sequence[Estimate], units: Optional[Units] = None,
                   profile: Optional[Profile] = None) -> SportTotal:
        """The sport's own line over some sessions, planned or done (D-W358), in the unit of its usual size: the km, else
        the time. ``profile``: the athlete's, for a unit of the sport's own (the pool's)."""
        if self.size_kind() == DISTANCE:
            km = 0.0
            for s in sessions:
                km += s.km
            return SportTotal("km", km, or_metric(units).dist(km))
        sec = sum(s.sec for s in sessions)
        return SportTotal("time", sec, fmt_hours(sec))

    # ------------------------------------------------------------------ dated changes (QoL-16)
    def change_keys(self) -> Tuple[str, ...]:
        """The profile values of this sport a dated change may set, as paths in the profile and in ``ProfileChange``
        alike ("bike.ftp"); a path to a table means every value in it (run: "run.paces"). The shared heart rates are the
        core's (``alex.profile``). Default: none."""
        return ()

    def best_race(self, race_results: Sequence[Dict[str, Any]]) -> Optional[Dict[str, Any]]:
        """The race result ``estimate_profile`` bases its suggestions on (None when none is usable). Default: none."""
        return None

    def race_results(self, profile: Profile) -> List[RaceResult]:
        """The profile's own list of recent races for this sport (the caller may append to it). Default: none."""
        return []

    def sample_profile(self) -> Profile:
        """A made-up profile that resolves every ordinary zone of this sport: what ``python -m alex.exchange check``
        checks a share file with. Default: heart rates only."""
        return Profile(name="Reference", hr=ProfileHr(max=185, rest=50, lthr=168))

    def estimate_profile(self, race_results: Sequence[Dict[str, Any]]) -> Dict[str, str]:
        """Suggested profile paces ("m:ss") from recent race results (WP6, Riegel-based; documented formula).
        Suggestions only: the caller never overwrites the profile silently. Default: none."""
        return {}

    def pace_methods(self, race_results: Sequence[Dict[str, Any]], garmin: Optional[Dict[str, Any]]) -> List[Dict[str, Any]]:
        """WP6b (D-W167): the profile paces worked out by each method this sport knows, one column per method
        (``{key, date, based_on, note, missing, values: {pace: {value, note?}}, hr}``). ``garmin`` is Garmin's own
        estimates (``garmin_sync.read_estimates``) or None when not read. Default: no methods."""
        return []

    def from_test(self, times: Sequence[str], profile: Profile, pool: Optional[Pool] = None) -> Optional[Dict[str, str]]:
        """A value of the profile worked out from the times of a test (``POST /api/sports/{sport}/from-test``): ``{path,
        value, shown, unit, method}``: the profile's path, the value as it is stored, as the athlete reads it and per 100 of
        what, and the word for its source. ``pool``: one being typed (None: the profile's). Nothing is saved. Raises
        ``ValueError`` when the times can't be. Default: None, not offered."""
        return None

    def garmin_value_call(self) -> Optional[Tuple[str, Tuple[Any, ...], Any]]:
        """A value of the profile Garmin keeps too, read when the athlete asks (``GET /api/garmin/profile-value``): the
        library's read-only call, its arguments and what it reads, for the progress line and the errors. One request.
        Default: None, not offered."""
        return None

    def read_garmin_value(self, answer: Any) -> Dict[str, Any]:
        """What Garmin's answer to ``garmin_value_call`` gives: ``{path, unit, value, message}``: the profile's path, and
        the value, or None and why. Nothing is saved."""
        raise NotImplementedError

    def fitness_tools(self) -> Any:
        """docs/planned-vs-done.md#fitness-tools: the module with this sport's max HR log and race-time predictor rules
        (``alex/sports/run_fitness.py`` for running), or None for a sport without them (WP17 adds others)."""
        return None

    def max_hr_tools(self) -> Any:
        """The module with this sport's max HR log rules (docs/planned-vs-done.md#max-hr-log), or None for a sport
        without the log. Default: ``fitness_tools``'."""
        return self.fitness_tools()

    # ------------------------------------------------------------------ validation extras
    # WP3 (``alex/validate.py``) calls these; each returns issues (``issue()`` above) and never raises. The
    # sport-agnostic rules (ids, references, block structure, fills, days, plans) are validate.py's.
    def validate_set(self, set_: Set, zones: Dict[str, Zone]) -> List[Issue]:
        """Sport-specific checks on a set (run: kind and unit lists, a VO2max recovery % outside 50-90 as a
        warning). ``where`` = ``{kind: "set", id: set.id, field: ...}``. Default: no check of its own."""
        return []

    def workout_refs(self, ws: Workspace) -> Any:
        """What this sport's ``validate_workout`` needs of the workspace beside types and zones, to check the references of
        its own blocks (the ids of the exercises that exist): picked once per validation run, given back as
        ``WorkoutContext.refs``. Default: nothing."""
        return None

    def checks_with_profile(self) -> bool:
        """Whether ``validate_workout`` says something else with another profile (a send-off too short for the pace): a
        session on a date with its own values is then checked again. Default: no."""
        return False

    def validate_workout(self, workout: Workout, blocks: Sequence[Block], context: WorkoutContext) -> List[Issue]:
        """Sport-specific checks on a workout's (or a day's resolved) block tree: step types, a Progression
        ends by Fill and both its zones have a pace definition (the zone is the step's target, or the type's
        default zone when it has none; hence the context's ``types`` and ``zones``), repeat depth
        (``max_repeat_depth()``, a set inside a repeat counts as a level), the blocks and fields of its own (their
        references by the context's ``refs``). ``where`` = ``{kind: "workout", id: workout.id, field:
        "blocks.<block id>[.<key>]"}``; the caller re-targets it for a day.
        The sport-agnostic structure rules (unique block ids, at most one main set, one or two fills, no fill
        inside a repeat) and reference checks are ``alex/validate.py``'s. Default: no check of its own."""
        return []

    def validate_zone(self, zone: Zone, resolved: Dict[str, ResolvedTarget], profile: Profile,
                      units: Optional[Units] = None) -> List[Issue]:
        """Zone checks on each definition (run: resolved pace within 2:30-10:00/km, tolerances >= 0 and each
        side <= 60 s or <= 15%, HR % within 30-110 and low < high, lthr basis without a profile LTHR, unknown
        profile pace) and on the mode (``mode`` names a missing definition). ``resolved`` = the zone's
        ``resolve_definitions`` (empty when resolving failed: the missing profile values are reported here).
        Default: no check of its own."""
        return []

    def validate_zones(self, zones: Sequence[Zone], profile: Profile, units: Optional[Units] = None) -> List[Issue]:
        """Checks on this sport's zones together (a profile none of them can be sent with), where ``validate_zone`` sees
        one. The issues are the Profile's. Default: none."""
        return []

    def validate_profile(self, profile: Profile, units: Optional[Units] = None) -> List[Issue]:
        """Profile checks for this sport (run: paces parse and sit in range, ordered easy -> mp -> hmp -> lt ->
        5k -> vo2 as a warning, race results, ``zone_mode``). The sport-agnostic HR checks are validate.py's. Default:
        no check of its own."""
        return []
