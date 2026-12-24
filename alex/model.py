"""Data model for ``workspace.json`` schema version 9 (docs/data-model.md#blocks, docs/schema/workspace.schema.json;
``MIGRATIONS`` reads versions 1 (before plan days had ids), 2 (before ``zones``, ``quality`` and draft plans), 3 (before
the optional keys of QoL-16/18/19/20, D-W281) and 4 (before the enabled sports and sessions sized by time, D-W364)).

Workouts are ordered lists of blocks (steps, sets, nested repeats); calendar entries and
plan days reference a library workout with per-block overrides, removed and added blocks (or a day-local block
list); zones carry an HR and/or a pace definition and a send mode; workout types have a stable key.

Dataclasses only: no rules, no I/O. Values stay as they are in the file (times as "mm:ss" strings,
distances in km); converting them to seconds is the engine's job.

Two kinds of optional keys, matching the schema's canonical form:
- **nullable** (``field(default=None)``): always written, as ``null`` when empty.
- **omitted when null** (``opt()``): left out of the file when ``None``.

``to_dict`` / ``from_dict`` are a minimal structural (de)serialiser so the model can be round-tripped and
tested. ``from_dict`` refuses unknown keys, like the schema (``additionalProperties: false``). WP2 added the
canonical file form (``canonical``, ``dumps``, ``parse_workspace``), the collection registry used by change
patches (``COLLECTIONS``, ``SINGLETONS``) and the schema-version migration hook (``MIGRATIONS``, ``migrate``);
``alex/store.py`` does the I/O (atomic save, backups, lock file, change log).

Each class names its schema definition in ``SCHEMA_DEF`` so tests can check the two stay in step.
"""
from __future__ import annotations

import copy
import dataclasses
import functools
import hashlib
import datetime as dt
import json
import re
import types
import typing
from dataclasses import dataclass, field
from typing import Any, Callable, ClassVar, Dict, List, Optional, Tuple, Union

from alex import SCHEMA_VERSION
from alex.messages import msg as _m

OMIT = {"omit_none": True}


def opt(default: Any = None) -> Any:
    """A key that is left out of the file when it is None."""
    return field(default=default, metadata=OMIT)


def opt_quiet() -> Any:
    """``opt()`` that the API leaves out too when it is None (pydantic reads ``exclude_if`` here, as it does ``alias``)."""
    return field(default=None, metadata={**OMIT, "exclude_if": lambda v: v is None})


def opt_list() -> Any:
    """A list that is left out of the file when it is empty."""
    return field(default_factory=list, metadata={"omit_empty": True})


def json_name(f: "dataclasses.Field") -> str:
    """The key a field has in the file: its name, unless the name can't be a Python identifier (``from_`` -> ``from``,
    schema 4's ``ProfileChange.from``). The field's ``metadata["alias"]`` gives it; pydantic reads the same key, so the
    API's request and response models (FastAPI uses the dataclasses) say ``from`` too."""
    return f.metadata.get("alias", f.name)


# ----------------------------------------------------------------------------- settings and profile
@dataclass
class Tolerance:
    """One side of a pace tolerance: ``s`` seconds/km or ``pct`` % of the centre (exactly one is set)."""
    SCHEMA_DEF: ClassVar[str] = "Tolerance"
    s: Optional[float] = opt()
    pct: Optional[float] = opt()


@dataclass
class Settings:
    SCHEMA_DEF: ClassVar[str] = "Settings"
    workspace_name: str = ""
    garmin_prefix: str = "ALEX · "
    garmin_tag: str = "ALEX"
    fill_round_km: float = 0.5
    fill_min_km: float = 1.5
    progression_stage_km: float = 3
    hr_cap_floor_bpm: int = 100
    default_pace_tolerance: Tolerance = field(default_factory=lambda: Tolerance(s=5))
    default_pace: str = "6:40"
    week_starts: str = "Mon"            # "Mon" | "Sun"
    units: str = "metric"               # "metric" | "imperial" (QoL-15)
    language: str = "en"
    ics_auto_export: bool = False       # D-W05
    default_sport: Optional[str] = opt()  # D-W66: sport of new items sent without one (omitted = the first enabled sport)
    garmin_backup_first: Optional[bool] = opt()        # D-W148: back up Garmin before a push (omitted = on)
    garmin_cleanup: Optional[bool] = opt()             # D-W149: a push also deletes past ALEX workouts (omitted = off)
    garmin_cleanup_grace_days: Optional[int] = opt()   # D-W149: days a workout stays after its last use (omitted = 7)
    # schema 4 (D-W281):
    new_workout: Optional[Dict[str, "WorkoutTemplate"]] = opt()  # QoL-20 (D-W288): sport -> template (omitted = built-in)
    activity_location: Optional[str] = opt()           # QoL-18 (D-W264): "none" | "area" | "track" (omitted = none)
    ai_activity_level: Optional[int] = opt()           # QoL-22 (D-W280 amended): 2 | 3 (omitted = 2)
    event_times: Optional["EventTimes"] = opt()        # QoL-21 (D-W320): default event start times (omitted = all-day)
    rest_between_sets: Optional[str] = opt()           # schema 6: "m:ss" (omitted = until the lap button)


@dataclass
class EventTimes:
    """QoL-21 (D-W320, sync.md#events): the default start (``HH:MM``, local) of a session's calendar event
    per weekday, and ``pm`` for PM sessions; null = that day's events are all-day. The .ics and the Google calendar use
    it."""
    SCHEMA_DEF: ClassVar[str] = "EventTimes"
    mon: Optional[str] = None
    tue: Optional[str] = None
    wed: Optional[str] = None
    thu: Optional[str] = None
    fri: Optional[str] = None
    sat: Optional[str] = None
    sun: Optional[str] = None
    pm: Optional[str] = None


@dataclass
class WorkoutTemplate:
    """QoL-20 (D-W288): what *New workout* starts from: a workout without ``id``, ``name`` and ``sport``; ``type``
    None = the type most of the library's workouts use."""
    SCHEMA_DEF: ClassVar[str] = "WorkoutTemplate"
    type: Optional[str] = None
    name_pattern: str = "{extras} · {dist}"
    description: str = ""
    fill_min_km: Optional[float] = None
    halfway: bool = True                # D-W160: the built-in has the halfway split on
    blocks: List["Block"] = field(default_factory=list)
    duration: Optional[str] = opt()     # schema 6, as a workout's (strength)
    rest: Optional[str] = opt()         # schema 6, as a workout's
    pool: Optional["Pool"] = opt_quiet()      # schema 8, as a workout's


@dataclass
class ProfileHr:
    SCHEMA_DEF: ClassVar[str] = "ProfileHr"
    max: Optional[int] = None
    rest: Optional[int] = None
    lthr: Optional[int] = None


@dataclass
class RaceResult:
    SCHEMA_DEF: ClassVar[str] = "RaceResult"
    distance_km: float = 0.0
    time: str = ""                      # "mm:ss" or "h:mm:ss"
    date: Optional[str] = None


@dataclass
class ProfileRun:
    SCHEMA_DEF: ClassVar[str] = "ProfileRun"
    paces: Dict[str, str] = field(default_factory=dict)       # key -> "m:ss" per km
    race_results: List[RaceResult] = field(default_factory=list)
    zone_mode: str = "pace"           # "hr" | "pace": what a zone sends to Garmin unless it says otherwise


@dataclass
class ProfileSource:
    """WP6b (D-W167): where a profile value came from, set when a method's value is applied."""
    SCHEMA_DEF: ClassVar[str] = "ProfileSource"
    method: str = ""                    # garmin | riegel | daniels_race | daniels_vo2max (run)
    date: Optional[str] = None          # the estimate's date (Garmin's, the race's)


@dataclass
class ProfileBikeHr:
    """Schema 7: a rider's own heart-rate values; one left out is the shared ``Profile.hr``'s."""
    SCHEMA_DEF: ClassVar[str] = "ProfileBikeHr"
    max: Optional[int] = opt()
    lthr: Optional[int] = opt()


@dataclass
class ProfileBike:
    """Schema 7 (sports/bike.md#data): what rides are worked out from; every value may be missing."""
    SCHEMA_DEF: ClassVar[str] = "ProfileBike"
    ftp: Optional[int] = opt()          # W
    hr: Optional[ProfileBikeHr] = opt()
    zone_mode: Optional[str] = opt()    # "power" | "hr" (omitted = power)
    speed_kmh: Optional[float] = opt()  # the average speed estimates use (omitted = the sport's)


@dataclass
class Pool:
    """Schema 8 (sports/swim.md#data): a pool's length, in its own unit."""
    SCHEMA_DEF: ClassVar[str] = "Pool"
    length: float = 0.0
    unit: str = "m"                     # "m" | "yd"


@dataclass
class ProfileSwim:
    """Schema 8 (sports/swim.md#data): what swims are worked out from; every value may be missing. The pool isn't
    dated."""
    SCHEMA_DEF: ClassVar[str] = "ProfileSwim"
    css: Optional[str] = opt_quiet()          # critical swim speed, "m:ss" or "m:ss.d" per 100 m
    pool: Optional[Pool] = opt_quiet()        # omitted = 25 m
    zone_mode: Optional[str] = opt_quiet()    # "css" | "effort" (omitted = css)


@dataclass
class Profile:
    SCHEMA_DEF: ClassVar[str] = "Profile"
    name: Optional[str] = None
    hr: ProfileHr = field(default_factory=ProfileHr)
    run: ProfileRun = field(default_factory=ProfileRun)
    sources: Optional[Dict[str, ProfileSource]] = opt()   # D-W167: "run.paces.lt" -> method and date; typed = absent
    history: Optional[List["ProfileChange"]] = opt()      # QoL-16 (D-W282): dated changes (omitted = none)
    sports: Optional[List[str]] = opt()   # schema 5 (D-W354): the enabled sports in display order (omitted = the default)
    bike: Optional[ProfileBike] = opt()   # schema 7
    swim: Optional[ProfileSwim] = opt_quiet()   # schema 8


@dataclass
class ProfileChangeRun:
    """QoL-16: the run paces a dated change sets (key -> "m:ss" per km, tenths allowed, D-W251)."""
    SCHEMA_DEF: ClassVar[str] = "ProfileChangeRun"
    paces: Dict[str, str] = field(default_factory=dict)


@dataclass
class ProfileChangeHr:
    """QoL-16: the heart-rate values a dated change sets; a value left out is unchanged (a change never clears one)."""
    SCHEMA_DEF: ClassVar[str] = "ProfileChangeHr"
    max: Optional[int] = opt()
    rest: Optional[int] = opt()
    lthr: Optional[int] = opt()


@dataclass
class ProfileChangeBike:
    """Schema 7: the values of a ride a dated change sets; one left out is unchanged."""
    SCHEMA_DEF: ClassVar[str] = "ProfileChangeBike"
    ftp: Optional[int] = opt()
    hr: Optional[ProfileBikeHr] = opt()


@dataclass
class ProfileChangeSwim:
    """Schema 8: the values of a swim a dated change sets."""
    SCHEMA_DEF: ClassVar[str] = "ProfileChangeSwim"
    css: Optional[str] = opt_quiet()


@dataclass
class ProfileChange:
    """QoL-16 (D-W282, D-W284): values that take effect from a date. ``applied`` is the server's: set when the freeze
    pass folds the change into the profile (D-W283). ``from`` in the file (``from_`` here)."""
    SCHEMA_DEF: ClassVar[str] = "ProfileChange"
    from_: str = field(default="", metadata={"alias": "from"})   # see json_name
    note: Optional[str] = opt()
    run: Optional[ProfileChangeRun] = opt()
    hr: Optional[ProfileChangeHr] = opt()
    bike: Optional[ProfileChangeBike] = opt()                    # schema 7
    swim: Optional[ProfileChangeSwim] = opt_quiet()                    # schema 8
    sources: Optional[Dict[str, ProfileSource]] = opt()
    applied: bool = False


# ----------------------------------------------------------------------------- zones
@dataclass
class PaceRef:
    """A profile pace, optionally +/- seconds (an HR/None zone's assumed pace)."""
    SCHEMA_DEF: ClassVar[str] = "PaceRef"
    from_profile: str = ""
    offset_s: Optional[float] = opt()


@dataclass
class PaceCentre:
    """Exactly one form is used: from_profile (+ offset_s), pct_of + pct, or pace."""
    SCHEMA_DEF: ClassVar[str] = "PaceCentre"
    from_profile: Optional[str] = opt()
    offset_s: Optional[float] = opt()
    pct_of: Optional[str] = opt()
    pct: Optional[float] = opt()
    pace: Optional[str] = opt()


@dataclass
class PaceSpec:
    SCHEMA_DEF: ClassVar[str] = "PaceSpec"
    centre: PaceCentre = field(default_factory=PaceCentre)
    faster: Optional[Tolerance] = opt()
    slower: Optional[Tolerance] = opt()


@dataclass
class HrSpec:
    SCHEMA_DEF: ClassVar[str] = "HrSpec"
    basis: str = "max"                  # "max" | "hrr" | "lthr"
    low_pct: Optional[float] = None     # None = cap
    high_pct: float = 0.0


@dataclass
class PowerSpec:
    """Schema 7: a power range in % of the profile's FTP."""
    SCHEMA_DEF: ClassVar[str] = "PowerSpec"
    low_pct: float = 0.0
    high_pct: float = 0.0


@dataclass
class CssSpec:
    """Schema 8: a swim pace, as seconds added to the profile's CSS per 100 of its pool's unit (+ = slower)."""
    SCHEMA_DEF: ClassVar[str] = "CssSpec"
    offset_s: int = 0


@dataclass
class Cadence:
    """Schema 7: a cadence range in rpm, a step's second target."""
    SCHEMA_DEF: ClassVar[str] = "Cadence"
    low: int = 0
    high: int = 0


@dataclass
class Zone:
    """A zone: an HR definition, a pace definition (a power one, for a sport that rides), both, or neither
    (docs/data-model.md#zones-and-types).

    Sent to Garmin: the definition named by ``mode``, else by ``profile.<sport>.zone_mode``; when the zone
    lacks it, the other one; with neither, no target (``assumed_pace`` still drives estimates). Which definitions a
    zone may have is its sport's to say (``SportModule.zone_modes``)."""
    SCHEMA_DEF: ClassVar[str] = "Zone"
    key: str = ""
    name: str = ""
    sport: str = ""                     # no default sport in the core (D-W66): the caller or the API names it
    hr: Optional[HrSpec] = opt()
    pace: Optional[PaceSpec] = opt()
    mode: Optional[str] = opt()         # "hr" | "pace" | "power" | "css" | "effort" | None = the profile default
    assumed_pace: Optional[Union[str, PaceRef]] = opt()
    power: Optional[PowerSpec] = opt()  # schema 7
    css: Optional[CssSpec] = opt_quiet()      # schema 8
    effort: Optional[str] = opt_quiet()       # schema 8: one of Garmin's effort words


@dataclass
class WorkoutType:
    """Identified by ``key`` (D-W07)."""
    SCHEMA_DEF: ClassVar[str] = "WorkoutType"
    key: str = ""
    name: str = ""
    sport: str = ""
    color: str = "#CCCCCC"
    quality: bool = False                           # D-W92: sessions of this type are quality sessions (a speed variant takes its base type's)
    default_zone: Optional[str] = None            # default zone for run steps without a target
    main_kinds: Optional[List[str]] = opt()          # builder proposes this type for a main set of these kinds
    speed_type: Optional[str] = opt()                # calendar shows this type when the day has speed sets


# ----------------------------------------------------------------------------- sets
@dataclass
class Recovery:
    SCHEMA_DEF: ClassVar[str] = "Recovery"
    by: str = "% of rep"                # "% of rep" | "Time" | "Distance" | "Lap button"
    pct: Optional[float] = opt()
    km: Optional[float] = opt()
    time: Optional[str] = opt()
    lap_km: Optional[float] = opt()
    target: Optional[str] = opt()
    note: Optional[str] = opt()


@dataclass
class Segment:
    SCHEMA_DEF: ClassVar[str] = "Segment"
    reps: Optional[int] = None
    length: Optional[float] = None
    unit: str = "m"
    target: Optional[str] = None
    note: Optional[str] = None
    recovery: Optional[Recovery] = None
    cadence: Optional[Cadence] = opt()  # schema 7


@dataclass
class Set:
    SCHEMA_DEF: ClassVar[str] = "Set"
    id: str = ""
    name: str = ""
    sport: str = ""
    kind: str = ""
    pattern: bool = False
    sets: int = 1
    skip_last_recovery: bool = False
    between_sets: Optional[str] = None
    name_override: Optional[str] = None
    segments: List[Segment] = field(default_factory=list)


# ----------------------------------------------------------------------------- workouts
@dataclass
class Params:
    """Pattern parameters; a missing value means the workout's or the pattern's default. The server copies the
    set's current defaults into a set block written without params (D-W97)."""
    SCHEMA_DEF: ClassVar[str] = "Params"
    sets: Optional[int] = opt()
    reps: Optional[int] = opt()
    length: Optional[float] = opt()
    unit: Optional[str] = opt()
    recovery_pct: Optional[float] = opt()       # the recovery of the set's own kind: % of rep ...
    recovery_km: Optional[float] = opt()        # ... or a distance ...
    recovery_time: Optional[str] = opt()        # ... or a time ("m:ss") ...
    recovery_lap_km: Optional[float] = opt()    # ... or the lap button's estimated km (D-W96)
    between_sets: Optional[str] = opt()         # "m:ss" rest between the sets of a pattern


@dataclass
class GarminExercise:
    """Schema 6: an exercise of Garmin's list as a workout names it; ``key`` omitted = the category's general entry."""
    SCHEMA_DEF: ClassVar[str] = "GarminExercise"
    category: str = ""
    key: Optional[str] = opt()


#: The longest name of an exercise: what is written past it is a sentence, and a row of the lists holds no more.
EXERCISE_NAME_MAX = 80


@dataclass
class Exercise:
    """Schema 6 (sports/strength.md#my-exercises): one of *My exercises*. ``garmin`` omitted = not matched; ``per_side``
    = the default of its lines; ``cue`` is shown with every line."""
    SCHEMA_DEF: ClassVar[str] = "Exercise"
    id: str = ""
    name: str = ""
    sport: str = ""
    garmin: Optional[GarminExercise] = opt()
    per_side: Optional[bool] = opt()
    cue: Optional[str] = opt()


@dataclass
class Block:
    """One block of a workout: a run step, a set, or a repeat of child blocks (docs/data-model.md#blocks).

    kind "step": type, ends (+ km / time / lap_km / share), target ("none" = no target, None = the type's
    default zone), progress_to, note. kind "set": set, params, main. kind "repeat": reps, skip_last, blocks.
    A sport may have kinds of its own (``SportModule.block_kinds``): it says which of these fields they use.
    """
    SCHEMA_DEF: ClassVar[str] = "Block"
    id: str = ""
    kind: str = "step"                  # "step" | "set" | "repeat" | a kind of the sport's own
    type: Optional[str] = opt()
    ends: Optional[str] = opt()
    km: Optional[float] = opt()
    time: Optional[str] = opt()
    lap_km: Optional[float] = opt()
    share: Optional[float] = opt()
    target: Optional[str] = opt()
    progress_to: Optional[str] = opt()
    note: Optional[str] = opt()
    set: Optional[str] = opt()
    params: Optional[Params] = opt()
    main: Optional[bool] = opt()
    reps: Optional[int] = opt()
    skip_last: Optional[bool] = opt()
    blocks: Optional[List["Block"]] = opt()
    # schema 6, a line of an exercise (sports/strength.md#a-line)
    exercise: Optional[str] = opt()     # the id of one of the workspace's ``exercises``
    sets: Optional[int] = opt()
    length: Optional[float] = opt()     # the amount of one set, in ``unit``
    unit: Optional[str] = opt()         # "reps" | "s" | "min" | "m"
    per_side: Optional[bool] = opt()
    load: Optional[str] = opt()
    rest: Optional[str] = opt()         # after each set: "m:ss" | "lap" | "none" (a swim line: also "@m:ss", a send-off)
    cadence: Optional[Cadence] = opt()  # schema 7, a step of a ride
    # schema 8, a line of a swim (sports/swim.md#data)
    stroke: Optional[str] = opt_quiet()
    drill: Optional[str] = opt_quiet()
    equipment: Optional[str] = opt_quiet()
    after: Optional[str] = opt_quiet()        # the rest after the last rep, in the forms of ``rest``


@dataclass
class BlockOverride:
    """A day's change to one library block (keyed by block id); only the keys given change."""
    SCHEMA_DEF: ClassVar[str] = "BlockOverride"
    set: Optional[str] = opt()
    params: Optional[Params] = opt()
    km: Optional[float] = opt()
    time: Optional[str] = opt()
    lap_km: Optional[float] = opt()
    share: Optional[float] = opt()
    target: Optional[str] = opt()
    progress_to: Optional[str] = opt()
    note: Optional[str] = opt()
    reps: Optional[int] = opt()
    sets: Optional[int] = opt()         # schema 6: the keys of an exercise line a day may change
    length: Optional[float] = opt()
    unit: Optional[str] = opt()
    per_side: Optional[bool] = opt()
    load: Optional[str] = opt()
    rest: Optional[str] = opt()
    cadence: Optional[Cadence] = opt()  # schema 7
    type: Optional[str] = opt_quiet()         # schema 8: a swim line's keys a day may change (never a step's type)
    stroke: Optional[str] = opt_quiet()
    drill: Optional[str] = opt_quiet()
    equipment: Optional[str] = opt_quiet()
    after: Optional[str] = opt_quiet()


@dataclass
class AddedBlock:
    """A block added on one day, placed right after block ``after`` (None = first)."""
    SCHEMA_DEF: ClassVar[str] = "AddedBlock"
    after: Optional[str] = None
    block: Block = field(default_factory=Block)


@dataclass
class Workout:
    SCHEMA_DEF: ClassVar[str] = "Workout"
    id: str = ""
    name: str = ""
    sport: str = ""
    type: str = ""                      # WorkoutType key
    name_pattern: str = ""
    description: str = ""
    fill_min_km: Optional[float] = None
    halfway: bool = False
    blocks: List[Block] = field(default_factory=list)
    duration: Optional[str] = opt()     # schema 6: "h:mm", a typed duration (strength)
    rest: Optional[str] = opt()         # schema 6: "m:ss" | "lap", the rest between sets of its lines
    pool: Optional[Pool] = opt_quiet()        # schema 8: the pool its lines are in (omitted = the profile's)
    open_water: Optional[bool] = opt_quiet()  # schema 8: true = swum in open water: no lines, never sent


# ----------------------------------------------------------------------------- multisport sessions
@dataclass
class Multi:
    """Schema 9 (WP17 M8, sports/multisport.md#data): what makes a session, or a plan day, one leg of a multisport
    session: the sessions with this ``id``, done one after the other. What belongs to the whole is on leg 1. The rules
    are ``alex/multisport.py``'s."""
    SCHEMA_DEF: ClassVar[str] = "Multi"
    id: str = ""                        # "ms_" + ..., the same on every leg
    leg: int = 1                        # 1 .. 9, no number left out
    gap: Optional[str] = opt_quiet()    # "m:ss", the planned transition after it (never on the last leg)
    time: Optional[str] = opt_quiet()   # "h:mm:ss", the time expected for it (omitted = its own estimate)
    km: Optional[float] = opt_quiet()   # the distance of a leg that stays in the app (open water)
    # leg 1 only:
    name: Optional[str] = opt_quiet()         # the whole's name (omitted = the legs' names)
    transitions: Optional[bool] = opt_quiet()  # false = no pause for the transitions on Garmin
    send_rest: Optional[bool] = opt_quiet()   # true = the other legs are sent when one stays in the app
    race: Optional[str] = opt_quiet()         # the race form's distance


# ----------------------------------------------------------------------------- plans
@dataclass
class PlanDay:
    """Same day format as a calendar entry; optional keys omitted when None.

    ``id`` (``pd_`` + random) is the day's identity (D-W67): ``from_plan.day``, conflict keys, shift matching,
    save-back and the instance's stored decisions use it, never (week, weekday), so a plan can hold days of several
    sports on one weekday. ``sport`` None = the plan's sport; ``km`` None = no distance (the run module requires it);
    ``duration`` = the size of a day whose sport is sized by time (D-W357)."""
    SCHEMA_DEF: ClassVar[str] = "PlanDay"
    id: str = ""
    week: int = 1
    weekday: str = "Mon"
    slot: Optional[str] = opt()         # WP10c: "am" | "pm" | omitted = any time; orders the days of one cell (D-W190)
    sport: Optional[str] = opt()
    workout: str = ""
    km: Optional[float] = opt()
    duration: Optional[str] = opt()     # schema 5: "h:mm"
    overrides: Optional[Dict[str, BlockOverride]] = opt()
    removed: Optional[List[str]] = opt()
    added: Optional[List[AddedBlock]] = opt()
    local_blocks: Optional[List[Block]] = opt()
    strength: Optional[str] = opt()
    note: Optional[str] = opt()
    halfway: Optional[bool] = opt()
    race: Optional[str] = opt()         # "final" (at most one per plan; never shifted) | "tune_up" (D-W45)
    multi: Optional[Multi] = opt_quiet()      # schema 9: a leg of a multisport session (same week, weekday and slot)


@dataclass
class Plan:
    SCHEMA_DEF: ClassVar[str] = "Plan"
    id: str = ""
    name: str = ""
    sport: str = ""
    weeks: int = 1
    anchor: str = "start"               # "race" (needs a final race) | "start" (D-W46)
    days: List[PlanDay] = field(default_factory=list)
    week_labels: List[Optional[str]] = field(default_factory=list)
    week_phases: Optional[List[Optional[str]]] = opt()    # D-W08
    phase: Optional[str] = None
    notes: Optional[str] = None
    archived: Optional[bool] = opt()    # D-W68: hidden from the library list (a plan in use can't be deleted)
    draft: Optional[bool] = opt()       # D-W95: saved incomplete (a day may lack its mandatory fields); can't be applied
    week_notes: Optional[List[Optional[str]]] = opt()     # QoL-19 (D-W286): index 0 = week 1, like week_labels


# ----------------------------------------------------------------------------- calendar
@dataclass
class FromPlan:
    """``day`` is the plan day's id (the identity, D-W67); ``week`` / ``weekday`` say where that day was in the plan
    when it was applied (display only)."""
    SCHEMA_DEF: ClassVar[str] = "FromPlan"
    instance: str = ""
    plan: str = ""
    day: str = ""
    week: int = 1
    weekday: str = "Mon"


@dataclass
class NormTarget:
    SCHEMA_DEF: ClassVar[str] = "NormTarget"
    type: str = "none"
    low: Optional[float] = opt()
    high: Optional[float] = opt()
    word: Optional[str] = opt_quiet()         # schema 8: the word of an "effort"


@dataclass
class NormStep:
    """Normalised Garmin step (docs/sync.md#what-a-push-stores)."""
    SCHEMA_DEF: ClassVar[str] = "NormStep"
    kind: str = "step"                  # "step" | "repeat"
    step_type: Optional[str] = opt()
    end: Optional[str] = opt()
    end_value: Optional[float] = opt()
    target: Optional[NormTarget] = opt()
    note: Optional[str] = opt()
    count: Optional[int] = opt()
    skip_last: Optional[bool] = opt()
    steps: Optional[List["NormStep"]] = opt()
    exercise: Optional["GarminExercise"] = opt()    # schema 6
    weight_kg: Optional[float] = opt()              # schema 6
    secondary: Optional[NormTarget] = opt()         # schema 7: a second target (a cadence beside a power)
    stroke: Optional[str] = opt_quiet()                   # schema 8: a swim's, omitted when free
    drill: Optional[str] = opt_quiet()
    equipment: Optional[str] = opt_quiet()
    main: Optional[bool] = opt_quiet()              # schema 8: Garmin's "main" step type (it reads as "interval" too)


@dataclass
class PushedSnapshot:
    SCHEMA_DEF: ClassVar[str] = "PushedSnapshot"
    date: str = ""
    name: str = ""
    steps: List[NormStep] = field(default_factory=list)
    extras: Optional[Dict[str, Any]] = opt()    # schema 5: the sport's own fields of the Garmin workout (a pool's length)
    # schema 7: what the day was when it was pushed, as FrozenSnapshot has it (est_km: its own km too)
    summary: Optional[str] = opt_quiet()
    description: Optional[str] = opt_quiet()
    type: Optional[str] = opt_quiet()
    duration_s: Optional[float] = opt_quiet()
    quality: Optional[bool] = opt_quiet()
    est_km: Optional[float] = opt_quiet()
    lines: Optional[List[str]] = opt_quiet()


@dataclass
class GarminLink:
    SCHEMA_DEF: ClassVar[str] = "GarminLink"
    workout_id: int = 0
    calendar_item_id: Optional[int] = None
    pushed_hash: str = ""
    pushed_at: str = ""
    pushed_snapshot: PushedSnapshot = field(default_factory=PushedSnapshot)
    multi_hash: Optional[str] = opt_quiet()   # schema 9: the version of what was sent for its multisport session
    multi_name: Optional[str] = opt_quiet()   # schema 9: and that workout's name on Garmin

    @property
    def sent_version(self) -> str:
        """The version of the Garmin workout it is linked to: the whole's for a leg of a multisport session."""
        return self.multi_hash or self.pushed_hash

    @property
    def sent_name(self) -> Optional[str]:
        """The name of that workout."""
        return self.multi_name if self.multi_hash else (self.pushed_snapshot.name if self.pushed_snapshot else None)


@dataclass
class FrozenSnapshot:
    SCHEMA_DEF: ClassVar[str] = "FrozenSnapshot"
    frozen_at: str = ""
    name: str = ""
    km: float = 0.0
    hash: str = ""
    summary: Optional[str] = opt()
    description: Optional[str] = opt()  # the day's description as the .ics shows it ({km} filled in)
    type: Optional[str] = opt()         # the calendar type key (a speed type when the day had speed sets)
    duration_s: Optional[float] = opt()  # the engine's time estimate
    quality: Optional[bool] = opt()     # the day's type was a quality type (the weekly "quality" count, D-W92)
    steps: List[NormStep] = field(default_factory=list)
    est_km: Optional[float] = opt()     # schema 5: the estimated km of a day not sized by km (the weeks, D-W358)
    extras: Optional[Dict[str, Any]] = opt()    # schema 5: as PushedSnapshot.extras
    lines: Optional[List[str]] = opt()  # schema 6: the day one line per line (a sport of ``event_lines``)


@dataclass
class Actual:
    """QoL-18 (D-W263): the completed Garmin activity linked to a session, and its headline. ``match`` "none" (with
    ``activity_id`` 0) = marked "not done"."""
    SCHEMA_DEF: ClassVar[str] = "Actual"
    activity_id: int = 0
    match: Optional[str] = opt()        # schema 4: "auto" | "manual" | "none"
    linked_at: Optional[str] = opt()
    start_time: Optional[str] = opt()
    type: Optional[str] = opt()         # schema 4: Garmin's activity type key ("running", "trail_running" ...)
    distance_km: Optional[float] = opt()
    duration_s: Optional[float] = opt()
    avg_hr: Optional[int] = opt()
    shift_days: Optional[int] = opt()   # schema 4: activity date - session date (a run done a day early / late)
    sets: Optional[int] = opt()         # schema 6: sets done (strength)
    reps: Optional[int] = opt()         # schema 6: reps done


@dataclass
class CalendarEntry:
    SCHEMA_DEF: ClassVar[str] = "CalendarEntry"
    id: str = ""
    date: str = ""
    slot: Optional[str] = opt()         # WP10c: "am" | "pm" | omitted = any time; orders a day's sessions (D-W190)
    start: Optional[str] = opt()        # QoL-21 (D-W320): "HH:MM", the event's own start; display only, like slot
    sport: str = ""
    workout: str = ""
    km: Optional[float] = None
    duration: Optional[str] = opt()     # schema 5 (D-W357): "h:mm", the size of a session sized by time
    overrides: Dict[str, BlockOverride] = field(default_factory=dict)   # block id -> change
    removed: List[str] = field(default_factory=list)                    # library block ids left out
    added: List[AddedBlock] = field(default_factory=list)
    local_blocks: Optional[List[Block]] = None                          # non-None = own block order
    strength: Optional[str] = None
    note: Optional[str] = None
    halfway: Optional[bool] = None
    week: Optional[str] = None
    phase: Optional[str] = None
    from_plan: Optional[FromPlan] = None
    garmin: Optional[GarminLink] = None
    frozen: bool = False
    frozen_snapshot: Optional[FrozenSnapshot] = opt()     # D-W09
    corrected: Optional[bool] = opt_quiet()   # schema 9: changed after Unfreeze: it counts, not what the watch had (D-W535)
    custom_steps: Optional[List[NormStep]] = None
    actual: Optional[Actual] = None
    week_note: Optional[str] = opt()    # QoL-19 (D-W286): the plan week's note, copied on apply like ``week``
    multi: Optional[Multi] = opt_quiet()      # schema 9: a leg of a multisport session (same date and slot)


@dataclass
class CalendarWeek:
    """A label/phase (and, schema 4, a note) typed on the calendar for one Mon-Sun week (I-15, D-W286)."""
    SCHEMA_DEF: ClassVar[str] = "CalendarWeek"
    week_start: str = ""                # the Monday
    label: Optional[str] = None
    phase: Optional[str] = None
    note: Optional[str] = opt()         # QoL-19: wins over the sessions' week_note


@dataclass
class InstanceOverride:
    SCHEMA_DEF: ClassVar[str] = "InstanceOverride"
    day: str = ""                       # the plan day's id (D-W67)
    action: str = "keep_original_day"   # "keep_original_day" | "move_to" | "drop"
    date: Optional[str] = opt()


@dataclass
class PlanInstance:
    SCHEMA_DEF: ClassVar[str] = "PlanInstance"
    id: str = ""
    plan: str = ""
    anchor_date: str = ""
    anchor: str = "start"               # "race" | "start" (D-W46)
    day_shift: int = 0
    applied: str = ""
    overrides: Optional[List[InstanceOverride]] = opt()  # D-W10
    removed: Optional[str] = opt()      # D-W68: the date it was removed from the calendar (its past days stay as history)
    # D-W185: plan day id -> fingerprint of the plan day the instance was applied (or last updated) from; None = applied
    # before D-W185 (filled from the plan as it was the next time the plan is saved, D-W186)
    day_hashes: Optional[Dict[str, str]] = opt()


@dataclass
class GarminSync:
    SCHEMA_DEF: ClassVar[str] = "GarminSync"
    last_push: Optional[str] = None
    last_pull: Optional[str] = None
    account: Optional[str] = opt()      # QoL-23 (D-W248): the Garmin display name the first push went to (omitted = none)
    last_activities_read: Optional[str] = opt()       # QoL-18 (D-W269): the last day read completely (a date)
    activities_unlinked: Optional[List[int]] = opt()  # QoL-18 (D-W266): activity ids never to link automatically
    # D-W345 (docs/planned-vs-done.md#max-hr-log): the user's own judgement of a run's max HR, activity id (text) ->
    # "real" | "spike"; additive, schema 4 unchanged (omitted when empty)
    hr_marks: Optional[Dict[str, str]] = opt()


@dataclass
class GoogleCalendar:
    """QoL-21 (D-W320, sync.md#google-calendar): the Google calendar this athlete's plan goes to. Nothing secret: the
    login lives encrypted in the per-user config folder. ``synced_hash`` = what the last sync left on Google."""
    SCHEMA_DEF: ClassVar[str] = "GoogleCalendar"
    calendar_id: Optional[str] = opt()
    name: Optional[str] = opt()
    account: Optional[str] = opt()      # the Google account's email that owns the calendar
    last_sync: Optional[str] = opt()
    synced_hash: Optional[str] = opt()
    week_notes: bool = True             # week-note events (Q4: on by default)
    session_notes: bool = False         # session notes in the events (Q4: off by default, they can be personal)


@dataclass
class StrengthPhase:
    SCHEMA_DEF: ClassVar[str] = "StrengthPhase"
    key: str = ""
    phase: Optional[str] = None
    when: Optional[str] = None
    how_often: Optional[str] = None
    exercises: Optional[str] = None
    notes: Optional[str] = None


@dataclass
class Workspace:
    SCHEMA_DEF: ClassVar[str] = ""      # the schema's root object
    schema: int = SCHEMA_VERSION
    settings: Settings = field(default_factory=Settings)
    profile: Profile = field(default_factory=Profile)
    zones: List[Zone] = field(default_factory=list)
    types: List[WorkoutType] = field(default_factory=list)
    sets: List[Set] = field(default_factory=list)
    workouts: List[Workout] = field(default_factory=list)
    plans: List[Plan] = field(default_factory=list)
    calendar: List[CalendarEntry] = field(default_factory=list)
    calendar_weeks: List[CalendarWeek] = field(default_factory=list)
    plan_instances: List[PlanInstance] = field(default_factory=list)
    garmin_sync: GarminSync = field(default_factory=GarminSync)
    strength_phases: List[StrengthPhase] = field(default_factory=list)
    google_calendar: Optional[GoogleCalendar] = opt()     # QoL-21 (D-W320): omitted until Google is set up
    exercises: List[Exercise] = opt_list()                # schema 6: *My exercises* (omitted = none)


# ----------------------------------------------------------------------------- API-level contract (architecture.md)
@dataclass
class IssueWhere:
    SCHEMA_DEF: ClassVar[str] = ""      # API only, not in workspace.json
    kind: str = "calendar"              # calendar|set|workout|plan|zone|type|profile|settings|strength|instance|week|request|exercise
    id: Optional[str] = None
    field: Optional[str] = None         # e.g. "km", "blocks.b3.params.reps", "overrides.b3.reps"


@dataclass
class Issue:
    """A validation issue (docs/architecture.md#the-api)."""
    SCHEMA_DEF: ClassVar[str] = ""
    severity: str = "error"             # "error" | "warning"
    where: IssueWhere = field(default_factory=IssueWhere)
    message: str = ""
    # QoL-17 (language-and-units.md#api-messages): the message's stable code and params, taken from ``message`` when it
    # is an ``alex.messages.Msg``; left out of the JSON when the message has none (the UI then shows the English).
    code: Optional[str] = opt()
    params: Optional[Dict[str, Any]] = opt()

    def __post_init__(self) -> None:
        if self.code is None and getattr(self.message, "code", None):
            pl = self.message.payload()
            self.code, self.params = pl["code"], pl["params"]


MODEL_CLASSES = (Tolerance, Settings, EventTimes, WorkoutTemplate, ProfileHr, RaceResult, ProfileRun, ProfileSource,
                 ProfileBikeHr, ProfileBike, Pool, ProfileSwim, ProfileChangeSwim,
                 Profile, ProfileChangeRun, ProfileChangeHr, ProfileChangeBike, ProfileChange, PaceRef, PaceCentre, PaceSpec,
                 HrSpec, PowerSpec, CssSpec, Cadence, Zone, WorkoutType, Recovery, Segment, Set, Params, GarminExercise, Exercise, Block, BlockOverride,
                 AddedBlock, Workout, Multi,
                 PlanDay, Plan, FromPlan, NormTarget, NormStep, PushedSnapshot, GarminLink, FrozenSnapshot, Actual,
                 CalendarEntry, CalendarWeek, InstanceOverride, PlanInstance, GarminSync, GoogleCalendar, StrengthPhase,
                 Workspace)


# ----------------------------------------------------------------------------- structural (de)serialisation
def to_dict(obj: Any) -> Any:
    """Dataclass tree -> plain JSON-ready values, in field order, honouring 'omitted when null'."""
    if dataclasses.is_dataclass(obj) and not isinstance(obj, type):
        out = {}
        for f in dataclasses.fields(obj):
            v = getattr(obj, f.name)
            if v is None and f.metadata.get("omit_none"):
                continue
            if f.metadata.get("omit_empty") and not v:
                continue
            out[json_name(f)] = to_dict(v)
        return out
    if isinstance(obj, list):
        return [to_dict(x) for x in obj]
    if isinstance(obj, dict):
        return {k: to_dict(v) for k, v in obj.items()}
    return obj


@functools.lru_cache(maxsize=None)
def _hints(cls: type) -> Dict[str, Any]:
    """The resolved field types of a model class (cached: resolving them for every item made each save ~0.4 s, WP4)."""
    return typing.get_type_hints(cls, globalns=globals())


def new_part(cls: type, field_name: str) -> Any:
    """An empty value for an optional part of a model class (``Profile.bike``), to set a value inside it."""
    tp = _hints(cls)[field_name]
    return next(a for a in (typing.get_args(tp) or (tp,)) if dataclasses.is_dataclass(a))()


def _convert(tp: Any, data: Any, where: str) -> Any:
    origin = typing.get_origin(tp)
    if origin is Union or (hasattr(types, "UnionType") and isinstance(tp, getattr(types, "UnionType"))):
        args = [a for a in typing.get_args(tp) if a is not type(None)]
        if data is None:
            return None
        if isinstance(data, dict):
            for a in args:
                if dataclasses.is_dataclass(a):
                    return _convert(a, data, where)
            for a in args:
                if typing.get_origin(a) in (dict, Dict):
                    return _convert(a, data, where)
        if isinstance(data, list):
            for a in args:
                if typing.get_origin(a) in (list, List):
                    return _convert(a, data, where)
        for a in args:
            if a in (str, int, float, bool) and isinstance(data, (str, int, float, bool)):
                return data
        raise ValueError(_m("model.unexpected_value", "{where}: unexpected value {value}", where=where, value=repr(data)))
    if origin in (list, List):
        if not isinstance(data, list):
            raise ValueError(_m("model.expected_list", "{where}: expected a list", where=where))
        (item,) = typing.get_args(tp)
        return [_convert(item, x, f"{where}[{i}]") for i, x in enumerate(data)]
    if origin in (dict, Dict):
        if not isinstance(data, dict):
            raise ValueError(_m("model.expected_object", "{where}: expected an object", where=where))
        _, val = typing.get_args(tp)
        return {k: _convert(val, v, f"{where}.{k}") for k, v in data.items()}
    if dataclasses.is_dataclass(tp):
        return from_dict(tp, data, where)
    return data


def from_dict(cls: type, data: Any, where: str = "$") -> Any:
    """Plain JSON values -> dataclass ``cls``. Unknown keys are refused; missing keys take the default."""
    if not isinstance(data, dict):
        raise ValueError(_m("model.expected_object_for", "{where}: expected an object for {type}", where=where,
                            type=cls.__name__))
    hints = _hints(cls)
    names = _field_names(cls)                       # file key -> field name
    unknown = set(data) - set(names)
    if unknown:
        raise ValueError(_m("model.unknown_keys", "{where}: unknown key(s) {keys} for {type}", where=where,
                            keys=str(sorted(unknown)), type=cls.__name__))
    kwargs = {names[k]: _convert(hints[names[k]], v, f"{where}.{k}") for k, v in data.items()}
    return cls(**kwargs)


@functools.lru_cache(maxsize=None)
def _field_names(cls: type) -> Dict[str, str]:
    return {json_name(f): f.name for f in dataclasses.fields(cls)}


def load_workspace(data: Dict[str, Any]) -> Workspace:
    """Parsed workspace.json -> Workspace (no migration: ``parse_workspace`` migrates first)."""
    return from_dict(Workspace, data)


def dump_workspace(ws: Workspace) -> Dict[str, Any]:
    """Workspace -> canonical JSON-ready dict."""
    return to_dict(ws)


# ----------------------------------------------------------------------------- WP2: canonical file form
#: Top-level collections: name -> (the field that identifies an item, its class). Patches address items by it
#: (docs/architecture.md#one-write-path), and the file keeps every collection sorted by it, so no op needs positions.
COLLECTIONS: Dict[str, Tuple[str, type]] = {
    "zones": ("key", Zone), "types": ("key", WorkoutType), "sets": ("id", Set), "workouts": ("id", Workout),
    "plans": ("id", Plan), "calendar": ("id", CalendarEntry), "calendar_weeks": ("week_start", CalendarWeek),
    "plan_instances": ("id", PlanInstance), "strength_phases": ("key", StrengthPhase), "exercises": ("id", Exercise),
}
#: Top-level objects that are replaced as a whole.
SINGLETONS: Dict[str, type] = {"settings": Settings, "profile": Profile, "garmin_sync": GarminSync,
                               "google_calendar": GoogleCalendar}
#: Singletons a workspace may lack (omitted when null): a patch may remove them (QoL-21).
OPTIONAL_SINGLETONS = ("google_calendar",)


def _sort_key(collection: str, item: Dict[str, Any]) -> Tuple[str, str]:
    key_field = COLLECTIONS[collection][0]
    if collection == "calendar":                  # by date, then id (D-W02 design: order carries no meaning)
        return str(item.get("date") or ""), str(item.get(key_field) or "")
    return str(item.get(key_field) or ""), ""


def canonical(data: Dict[str, Any]) -> Dict[str, Any]:
    """A workspace dict in the canonical order: top-level keys in schema order, every collection sorted by its
    id (calendar by date then id). Item contents are left as they are. Returns a new top-level dict."""
    order = [f.name for f in dataclasses.fields(Workspace)]
    out = {k: data[k] for k in order if k in data}
    out.update({k: v for k, v in data.items() if k not in out})       # unknown keys: kept, refused by from_dict
    for name in COLLECTIONS:
        if isinstance(out.get(name), list):
            out[name] = sorted(out[name], key=lambda it, n=name: _sort_key(n, it) if isinstance(it, dict) else ("", ""))
    return out


def dumps(ws: Union[Workspace, Dict[str, Any]]) -> str:
    """The text of ``workspace.json``: canonical order, UTF-8 characters kept (written without BOM), one-space
    indent, trailing newline. Saving what ``loads`` returned gives the same bytes (round trip)."""
    data = dump_workspace(ws) if isinstance(ws, Workspace) else ws
    return json.dumps(canonical(data), ensure_ascii=False, indent=1) + "\n"


def item_to_dict(obj: Any) -> Any:
    """A model object (or an already plain value) -> plain JSON values."""
    return to_dict(obj)


def item_from_dict(collection: str, data: Dict[str, Any]) -> Any:
    """Plain JSON -> the model class of a top-level collection item or singleton (structural check)."""
    cls = COLLECTIONS[collection][1] if collection in COLLECTIONS else SINGLETONS[collection]
    return from_dict(cls, data, f"$.{collection}")


# ----------------------------------------------------------------------------- WP2: schema version migration
class SchemaVersionError(ValueError):
    """The file's ``schema`` is missing, newer than this code, or has no migration path."""


class NewerSchemaError(SchemaVersionError):
    """The file was written by a newer version of the app (``found`` > ``reads``): this copy must not open it, and
    restoring an older backup over it would lose what the newer version saved (D-W281)."""

    def __init__(self, found: int, reads: int):
        super().__init__(_m("model.newer_schema", "written by a newer version of the app (schema {found}; this version "
                            "reads {reads})", found=str(found), reads=str(reads)))
        self.found, self.reads = found, reads


_PLAN_DAY_ID = re.compile(r"^pd_[0-9a-z]{2,}$")
_LEGACY_DAY_KEY = re.compile(r"^w(\d+)-([A-Za-z]{3})$")       # the old conflict key / day name: "w4-Sat"
_BASE36 = "0123456789abcdefghijklmnopqrstuvwxyz"


def _derived_day_id(plan_id: str, week: Any, weekday: Any, n: int, taken: "set") -> str:
    """A plan-day id derived from where the day was (plan, week, weekday, n-th on that slot): ``pd_`` + 8 base-36
    characters from a hash, so migrating the same file twice gives the same ids; skips ids in ``taken``."""
    while True:
        h = int.from_bytes(hashlib.sha1(f"{plan_id}|{week}|{weekday}|{n}".encode("utf-8")).digest()[:8], "big")
        v = "pd_" + "".join(_BASE36[(h >> (5 * i)) % 36] for i in range(8))
        if v not in taken:
            return v
        n += 1


def _migrate_1_to_2(data: Dict[str, Any]) -> Dict[str, Any]:
    """Schema 1 files written before plan days had ids (Phase 1 fix pack, D-W67, still "schema 1" then): a plan day
    gets an ``id`` (derived from its plan, week and weekday), ``calendar[].from_plan.day`` and
    ``plan_instances[].overrides[].day`` name that id instead of (week, weekday) (``week`` / ``weekday`` of an override
    are dropped; a ``from_plan`` keeps them for display). Anything already in the new shape stays as it is, so a
    schema-1 file written after the fix pack migrates to itself; a repeated id is given a new one (D-W83)."""
    slots: Dict[str, Dict[Tuple[Any, Any], List[str]]] = {}          # plan id -> (week, weekday) -> day ids, in order
    for p in data.get("plans") or []:
        if not isinstance(p, dict):
            continue
        pid = str(p.get("id") or "")
        taken = {d["id"] for d in p.get("days") or [] if isinstance(d, dict) and d.get("id")}
        seen: "set" = set()
        count: Dict[Tuple[Any, Any], int] = {}
        for d in p.get("days") or []:
            if not isinstance(d, dict):
                continue
            slot = (d.get("week"), d.get("weekday"))
            n = count[slot] = count.get(slot, 0) + 1
            if not d.get("id") or d["id"] in seen:
                d["id"] = _derived_day_id(pid, slot[0], slot[1], n - 1, taken | seen)
            seen.add(d["id"])
            slots.setdefault(pid, {}).setdefault(slot, []).append(d["id"])

    def day_id(plan_id: str, week: Any, weekday: Any, create: bool) -> Optional[str]:
        ids = slots.get(plan_id, {}).get((week, weekday))
        if ids:
            return ids[0]
        return _derived_day_id(plan_id, week, weekday, 0, set()) if create else None

    for e in data.get("calendar") or []:
        fp = e.get("from_plan") if isinstance(e, dict) else None
        if not isinstance(fp, dict) or _PLAN_DAY_ID.match(str(fp.get("day") or "")):
            continue
        m = _LEGACY_DAY_KEY.match(str(fp.get("day") or ""))
        week, weekday = (int(m.group(1)), m.group(2)) if m else (fp.get("week"), fp.get("weekday"))
        fp["day"] = day_id(str(fp.get("plan") or ""), week, weekday, True)
        if "week" not in fp and week is not None:
            fp["week"] = week
        if "weekday" not in fp and weekday is not None:
            fp["weekday"] = weekday
    for inst in data.get("plan_instances") or []:
        if not isinstance(inst, dict) or not inst.get("overrides"):
            continue
        kept = []
        for o in inst["overrides"]:
            if not isinstance(o, dict):
                continue
            if not _PLAN_DAY_ID.match(str(o.get("day") or "")):
                m = _LEGACY_DAY_KEY.match(str(o.get("day") or ""))
                week, weekday = (int(m.group(1)), m.group(2)) if m else (o.get("week"), o.get("weekday"))
                found = day_id(str(inst.get("plan") or ""), week, weekday, False)
                if found is None:                 # a decision about a day the plan no longer has: nothing to apply it to
                    continue
                o["day"] = found
            o.pop("week", None)
            o.pop("weekday", None)
            kept.append(o)
        if kept:
            inst["overrides"] = kept
        else:
            inst.pop("overrides")
    return data


def _migrate_2_to_3(data: Dict[str, Any]) -> Dict[str, Any]:
    """Schema 2 files from before the domain review of Nov 2, 2026 (D-W86, D-W92, D-W95): the ``targets`` collection is
    ``zones`` (the items are unchanged), every type gets ``quality`` (``bool(main_kinds)``: the old weekly rule gave a
    quality session to a day with a main set, so a type that proposes a main kind starts as a quality type), a type's
    ``default_target`` is ``default_zone`` and a sport profile's ``target_mode`` is ``zone_mode`` (D-W100), and plans
    stay as they are (``draft`` is optional: no draft). A file already in the new shape migrates to itself."""
    if "targets" in data and "zones" not in data:
        data["zones"] = data.pop("targets")
    for t in data.get("types") or []:
        if isinstance(t, dict):
            if "quality" not in t:
                t["quality"] = bool(t.get("main_kinds"))
            if "default_target" in t and "default_zone" not in t:
                t["default_zone"] = t.pop("default_target")
    for sp in (data.get("profile") or {}).values():
        if isinstance(sp, dict) and "target_mode" in sp and "zone_mode" not in sp:
            sp["zone_mode"] = sp.pop("target_mode")
    return data


def _migrate_3_to_4(data: Dict[str, Any]) -> Dict[str, Any]:
    """Schema 3 -> 4 (D-W281): schema 4 only adds optional keys (``profile.history``, ``settings.new_workout``,
    ``settings.activity_location``, ``settings.ai_activity_level``, ``plans[].week_notes``, ``calendar[].week_note``,
    ``calendar_weeks[].note``, ``actual.match`` / ``type`` / ``shift_days``, ``garmin_sync.last_activities_read`` /
    ``activities_unlinked``), so no data changes: a schema-3 file migrates to itself with ``schema: 4``. The bump is
    there so that an older copy of the app refuses a file that uses them with "written by a newer version" instead of
    an unknown-key error (or dropping a pending pace change). The store takes its backup first, as for 2 -> 3."""
    return data


def _migrate_4_to_5(data: Dict[str, Any]) -> Dict[str, Any]:
    """Schema 4 -> 5 (WP17 M1, D-W364): schema 5 only adds optional keys (``profile.sports``, ``calendar[].duration``,
    ``plans[].days[].duration``) and the step end ``reps``, so no data changes (as 3 -> 4)."""
    return data


def _migrate_5_to_6(data: Dict[str, Any]) -> Dict[str, Any]:
    """Schema 5 -> 6 (WP17 M2a, sports/strength.md#data): schema 6 only adds optional keys (``exercises``, the exercise
    block's keys and their day overrides, ``workouts[].duration`` / ``rest``, ``settings.rest_between_sets``, a
    normalised step's ``exercise`` / ``weight_kg``, ``actual.sets`` / ``reps``), so no data changes."""
    return data


def _migrate_6_to_7(data: Dict[str, Any]) -> Dict[str, Any]:
    """Schema 6 -> 7 (WP17 M5, sports/bike.md#data): schema 7 only adds optional keys (``profile.bike``, a dated
    change's ``bike``, a zone's ``power`` and its mode, ``cadence`` on a step, a day's change and a set's segment, a
    normalised step's ``secondary``) and the step type "Ride", so no data changes."""
    return data


def _migrate_7_to_8(data: Dict[str, Any]) -> Dict[str, Any]:
    """Schema 7 -> 8 (WP17 M6, sports/swim.md#data): schema 8 only adds optional keys (``profile.swim``, a dated
    change's ``swim``, a zone's ``css`` / ``effort`` and their modes, the swim line's keys and their day overrides,
    ``workouts[].pool`` / ``open_water``, a normalised step's ``stroke`` / ``drill`` / ``equipment`` / ``main`` and a
    target's ``word``), the block kind "swim" and the normalised step end ``send_off``, so no data changes."""
    return data


def _migrate_8_to_9(data: Dict[str, Any]) -> Dict[str, Any]:
    """Schema 8 -> 9 (WP17 M8, sports/multisport.md#data): schema 9 only adds optional keys (``multi`` on sessions and
    plan days, ``garmin.multi_hash``), so no data changes."""
    return data


#: Migration hook: ``MIGRATIONS[n]`` turns a parsed schema-n workspace dict into schema n+1 (pure; it gets a copy).
MIGRATIONS: Dict[int, Callable[[Dict[str, Any]], Dict[str, Any]]] = {1: _migrate_1_to_2, 2: _migrate_2_to_3,
                                                                       3: _migrate_3_to_4, 4: _migrate_4_to_5,
                                                                       5: _migrate_5_to_6, 6: _migrate_6_to_7,
                                                                       7: _migrate_7_to_8, 8: _migrate_8_to_9}


def migrate(data: Dict[str, Any]) -> Tuple[Dict[str, Any], List[int]]:
    """Bring a parsed workspace dict up to ``SCHEMA_VERSION``. Returns (data, versions migrated to); the list is
    empty when nothing changed (the dict is then returned as is). Raises ``SchemaVersionError``."""
    if not isinstance(data, dict):
        raise SchemaVersionError(_m("model.not_a_workspace", "not a workspace (expected a JSON object)"))
    v = data.get("schema")
    if not isinstance(v, int) or isinstance(v, bool) or v < 1:
        raise SchemaVersionError(_m("model.no_schema_version", "no valid schema version (got {value})", value=repr(v)))
    current = SCHEMA_VERSION
    if v > current:
        raise NewerSchemaError(v, current)
    steps: List[int] = []
    while v < current:
        step = MIGRATIONS.get(v)
        if step is None:
            raise SchemaVersionError(_m("model.no_migration", "no migration from schema {version} to {next}",
                                        version=str(v), next=str(v + 1)))
        data = step(copy.deepcopy(data))
        v += 1
        data["schema"] = v
        steps.append(v)
    return data, steps


def _check_dates(ws: Workspace) -> None:
    """``ValueError`` for a date the plan is laid out by that isn't one (2026-02-30, typed by hand or by another tool):
    the app itself never saves one, and everything that reads the plan counts on it."""
    def check(where: str, value: Optional[str]) -> None:
        try:
            dt.date.fromisoformat(value or "2000-01-01")
        except ValueError:
            raise ValueError(_m("model.no_such_date", "{where}: there is no such date as {value}", where=where,
                                value=repr(value))) from None
    for e in ws.calendar:
        check(f"calendar '{e.id}'", e.date)
    for w in ws.calendar_weeks:
        check("calendar_weeks", w.week_start)
    for i in ws.plan_instances:
        for value in (i.anchor_date, i.applied, i.removed, *(o.date for o in i.overrides or [])):
            check(f"plan_instances '{i.id}'", value)
    for c in ws.profile.history or []:
        check("profile.history", c.from_)


def parse_workspace(text: Union[str, bytes]) -> Tuple[Workspace, Dict[str, Any], List[int]]:
    """``workspace.json`` text -> (Workspace, its canonical dict, versions migrated to). Raises ``ValueError``
    (``json.JSONDecodeError``, ``SchemaVersionError`` or a structural error) for a file that can't be used."""
    if isinstance(text, bytes):
        if text.startswith(b"\xef\xbb\xbf"):
            text = text[3:]
        text = text.decode("utf-8")
    raw = json.loads(text)
    data, steps = migrate(raw)
    ws = load_workspace(data)
    _check_dates(ws)
    return ws, canonical(dump_workspace(ws)), steps
