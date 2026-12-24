"""FastAPI app: the API of docs/architecture.md#the-api (``/docs`` is the browsable contract).

WP4 replaced the stub bodies of the core endpoints with real implementations: workspace, lock, undo, profile,
settings, zones, types, strength phases, sets, workouts, plans (CRUD, from-calendar, preview-apply, apply,
save-from-instance, save-day-as-workout), calendar (CRUD, bulk, revert, save-as-workout, applied plans: list, shift,
remove), previews, validate, weeks, exports (.ics, garmin.json), where-used / impact and backups. Garmin sync (WP12),
the Garmin account tools (WP19b: library cache, backups, bulk delete, restore) and share files (WP14) came later; pull
from Garmin came with WP18a (moved and removed runs, ``alex/garmin_pull.py``; no route is a stub any more, ``_todo``
stays for a future one). The legacy workbook import
and the Excel round-trip stubs (WP13, closed by D-W239) were removed after the switch-over (D-W261).

Contract rules that apply to every endpoint (see docs/DECISIONS.md):
- JSON everywhere; errors are ``{"error", "issues", "detail"?}`` (validation errors too: 422 is mapped to that shape;
  404 unknown id; 409 stale ``If-Match`` / frozen day / still in use / day taken; 423 read-only; 501 not built yet).
- ``GET /api/workspace`` returns an ``etag``. Workspace writes accept ``If-Match: <etag>``; a stale etag
  answers 409 ("changed elsewhere", QoL-3). Successful writes return the new etag in the ``ETag`` header
  and the change-log id in ``X-Change-Id`` (QoL-2 undo). Every write is one ``Store.apply_change`` (one undoable change).
- Writes to frozen (past) calendar entries answer 409 with an issue (QoL-1, docs/architecture.md#frozen-past-days).
- While the workspace is open read-only (lock held elsewhere), every write answers 423 Locked.

Entities reuse the dataclasses of ``alex.model`` (schema 3); envelopes are pydantic models below. The decisions
live in ``alex/ops.py`` (pure) and ``alex/appstate.py`` (data folder, lock, freeze pass); this module is the HTTP layer.

Workouts and sets (docs/data-model.md#workouts-and-sets): previews take a day as library workout + overrides / removed /
added / local_blocks; zones come back with both definitions and the one sent; a day can be reverted to its library
workout or saved as a new workout (``/api/calendar/{id}/revert-workout``, ``/save-as-workout``,
``/api/plans/{id}/save-day-as-workout``).
"""
import copy
import dataclasses
import datetime as dt
import json
import mimetypes
import random
import re
import time
from collections import Counter
from contextlib import asynccontextmanager
from pathlib import Path as FsPath
from typing import Annotated, Any, Callable, Dict, List, Literal, Optional, Sequence, Tuple, Union

from fastapi import APIRouter, Depends, FastAPI, Header, Path, Query, Request, Response
from fastapi.encoders import jsonable_encoder
from fastapi.exceptions import RequestValidationError
from fastapi.responses import HTMLResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, ConfigDict, Field, TypeAdapter
from starlette.exceptions import HTTPException as StarletteHTTPException

from alex import APP_NAME, SCHEMA_VERSION, SHARE_FILE_SUFFIX, __version__
from alex import ai_access, ai_activities, ai_push, batch, exchange, exports, find_replace, fitness, messages, ops
from alex import garmin_exercises            # WP17: Garmin's exercise list
from alex.messages import msg as _m        # QoL-17: coded messages (language-and-units.md#api-messages)
from alex import athletes as athletes_mod      # QoL-23
from alex import activities as activities_cache      # QoL-18
from alex import activities_read, garmin_library, garmin_login, garmin_sync, garmin_tools
from alex import google_cal, google_sync    # QoL-21
from alex import garmin_pull as garmin_pull_mod     # WP18a
from alex import matching, planned_done        # QoL-18 B3
from alex import race_day                       # WP17 M8: the race day form
from alex import multisport_ops                 # WP17 M8: several sessions joined into one
from alex import ui_language                    # QoL-17
from alex import updates
from alex import phases                         # WP17 M3b
from alex import quick_add                      # QoL-11 (Tier B)
from alex import workout_template as wtemplate  # QoL-20
from alex import model as m
from alex import model as M
from alex.sports import enabled_keys
from alex.appstate import AppState
from alex.engine import Engine
from alex.exports import ExportError
from alex.freeze import fold_patches, freeze_patches, local_timestamp
from alex.profile import is_pace_change, profile_on, type_order, zone_row, zone_rows
from alex.store import (ACTOR_AI, ACTOR_APP, APP_DIR, REASON_APPLY_PLAN, WORKSPACE_FILE, ChangeConflictError,
                        ChangeOp, LockedError, Patch, Store, StoreError, check_config, compute_change, config_problem,
                        prepare_data_folder)
from alex.util import session_key
from alex.validate import validate, validate_template, validate_workout

WEB_DIR = APP_DIR / "web"
EXAMPLES_DIR = APP_DIR / "examples"
#: The browsable API contract, offline (no CDN at runtime): a local page over /openapi.json (D-W76).
DOCS_PAGE = WEB_DIR / "api-docs.html"
REASON_SHIFT_PLAN = "shift plan"
REASON_REMOVE_PLAN = "remove plan"
REASON_UPDATE_PLAN = "update plan"
REASON_AI_CHANGE = "ai change"          # QoL-22 (D-W273): every AI apply is backed up first, whatever its size
AI_CONVERSION_FILE = "ai-conversion.md"  # the athlete's own conversion answers (D-W171), read only for the AI (D-W278)

DateStr = Annotated[str, Field(pattern=r"^\d{4}-\d{2}-\d{2}$", examples=["2026-11-20"])]
DateTimeStr = Annotated[str, Field(pattern=r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}$")]
Mmss = Annotated[str, Field(pattern=r"^\d{1,3}:[0-5]\d$", examples=["4:25"])]
Weekday = Literal["Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"]
Anchor = Literal["race", "start"]       # D-W46: race = the final race on the chosen date; start = week 1 that week
RaceKind = Literal["final", "tune_up"]  # D-W45
DayShift = Annotated[int, Field(ge=-3, le=3)]
#: The default for conflicts without a decision (WP10c, D-W189: ``add`` puts the day beside the sessions already on an
#: occupied date; the API's default stays ``ask``, the dialogs send ``add``).
OnConflict = Literal["add", "replace", "skip", "ask"]
DecisionAction = Literal["add", "replace", "skip", "keep_original_day", "move_to", "drop"]


# ============================================================================= errors and stubs
class NotImplementedYet(Exception):
    def __init__(self, wp: str):
        super().__init__(wp)
        self.wp = wp


class ApiModel(BaseModel):
    model_config = ConfigDict(extra="forbid", populate_by_name=True)


class OutModel(ApiModel):
    """A response model holding texts a user may see (QoL-17, language-and-units.md#api-messages): it also lets through
    the ``code`` / ``params`` of a coded message, ``<field>_code`` / ``<field>_params`` of a coded field and
    ``<field>_codes`` of a list of texts (``alex/messages.py``), which appear only when a text is coded. Never a request
    body (requests keep ``extra="forbid"``)."""
    model_config = ConfigDict(extra="allow", populate_by_name=True)


class ErrorBody(ApiModel):
    error: str
    code: Optional[str] = Field(None, description="QoL-17: the stable code of the error text (web/i18n api.<code>)")
    params: Optional[Dict[str, Any]] = Field(None, description="QoL-17: the values of the code's placeholders")
    issues: List[m.Issue] = []
    detail: Optional[Dict[str, Any]] = Field(None, description="Extra context, e.g. where_used on a blocked DELETE, "
                                                              "the work package on a 501, lock holder on a 423.")


ERRORS = {
    404: {"model": ErrorBody, "description": "Unknown id, or no data folder / workspace yet (detail.setup)"},
    409: {"model": ErrorBody, "description": "Conflict: stale If-Match, frozen entry, or still in use"},
    422: {"model": ErrorBody, "description": "Invalid request (issues list the fields)"},
    423: {"model": ErrorBody, "description": "Workspace open read-only (lock held elsewhere)"},
    501: {"model": ErrorBody, "description": "Not implemented yet (detail.wp names the work package)"},
}


def _todo(wp: str):
    raise NotImplementedYet(wp)


IfMatchHeader = Annotated[Optional[str], Header(alias="If-Match", description="etag from GET /api/workspace")]


def if_match(if_match: IfMatchHeader = None):
    """Optimistic concurrency on workspace writes: a stale etag answers 409 (``Store.apply_change``)."""
    return if_match


WRITE = [Depends(if_match)]


# ============================================================================= shared envelopes
class WhereUsed(OutModel):
    """What uses an item. ``workouts`` / ``plans`` / ``sets`` / ``types`` are library objects (a zone used through a set
    lists that set's workouts too); the calendar counts are the days that use it: ``calendar_future`` = days that can
    still change (not frozen), ``calendar_past`` = frozen days (history: they never block a delete, D-W20),
    ``calendar_on_garmin`` = of the future ones, those already pushed. ``sets`` and ``types`` were added by WP4 (D-W50)."""
    workouts: List[str] = []
    plans: List[str] = []
    sets: List[str] = []
    types: List[str] = []
    templates: List[str] = Field([], description="QoL-20 (D-W289): the sports whose saved new workout template uses a set, "
                                 "zone or type. Never blocks a delete: *New workout* leaves the missing item out")
    calendar_future: int = 0
    calendar_past: int = 0
    calendar_on_garmin: int = 0
    workout_via: Dict[str, List[Literal["step", "set", "type"]]] = Field(
        {}, description="Zones only: how each workout in ``workouts`` uses the zone: step = a step's target, set = through "
                        "a set, type = its workout type's default zone")


class DeleteResult(OutModel):
    deleted: str


class IssuesResponse(OutModel):
    issues: List[m.Issue]
    errors: int
    warnings: int


class WorkspaceResponse(OutModel):
    etag: str
    read_only: bool = False
    workspace: m.Workspace


# ----------------------------------------------------------------------------- zones
class ResolvedValue(OutModel):
    kind: Literal["Pace", "HR", "Power", "SwimPace", "Effort", "None"]
    low: Optional[float] = Field(None, description="Pace: sec/km, fast end. HR: bpm (cap floor for caps). Power: W. "
                                                   "SwimPace: seconds per 100 `unit`. Effort: null (its `word`).")
    high: Optional[float] = None
    low_text: Optional[str] = Field(None, examples=["4:20"])
    high_text: Optional[str] = Field(None, examples=["4:30"])
    assumed_pace: Optional[Mmss] = None
    is_cap: bool = False
    word: Optional[str] = Field(None, exclude_if=lambda v: v is None, description="Effort: the word that is sent "
                                "(left out for the other kinds)")
    unit: Optional[Literal["m", "yd"]] = Field(None, exclude_if=lambda v: v is None, description="SwimPace: the unit "
                                               "`low` and `high` are per 100 of (left out for the other kinds)")


class ZoneRow(OutModel):
    """A zone with each of its definitions resolved, and which one is sent to Garmin
    (docs/data-model.md#zones-and-types)."""
    zone: m.Zone
    resolved: Optional[ResolvedValue] = Field(None, description="The definition sent to Garmin (kind None = nothing sent)")
    hr: Optional[ResolvedValue] = Field(None, description="The HR definition resolved, when the zone has one")
    pace: Optional[ResolvedValue] = Field(None, description="The pace definition resolved, when the zone has one")
    power: Optional[ResolvedValue] = Field(None, description="The power definition resolved, when the zone has one and "
                                                             "the profile an FTP")
    css: Optional[ResolvedValue] = Field(None, description="A swim zone's pace from the CSS, when it has one and the "
                                                           "profile a CSS (kind SwimPace)")
    effort: Optional[ResolvedValue] = Field(None, description="A swim zone's effort, when it has one (kind Effort)")
    sent_mode: Optional[Literal["hr", "pace", "power", "css", "effort"]] = None
    mode_from: Literal["zone", "profile", "only_definition", "profile_gap", "none"] = Field(
        "none", description="zone = its own mode; profile = profile.<sport>.zone_mode; only_definition = the "
                            "chosen mode's definition is missing so the other is sent; profile_gap = the profile lacks "
                            "the value the chosen one needs, so the other is sent (or nothing: sent_mode null); none = no "
                            "definition")
    issues: List[m.Issue] = []
    where_used: Optional[WhereUsed] = None


# ----------------------------------------------------------------------------- profile
class EstimateRequest(ApiModel):
    race_results: List[m.RaceResult]
    sport: Optional[str] = Field(default=None, description="Sport module to estimate with; default: the workspace's.")


class SportInfo(OutModel):
    """What the screens need from a sport module (WP16 wave 2a): its vocabulary, read-only."""
    sport: str
    units: List[str] = Field(description="Length units of a set segment.")
    set_kinds: List[str]
    speed_kinds: List[str] = Field(description="Set kinds that are short extras (strides, hill sprints).")
    step_types: List[str]
    steps_without_zone: List[str] = Field([], exclude_if=lambda v: not v, description="Step types that don't take their "
                                          "workout type's default zone (left out when there are none)")
    end_kinds: List[str] = Field(description="How a step can end (`ends`).")
    recovery_params: Dict[str, str] = Field(description="Recovery kind (`Recovery.by`) -> per-use param name.")
    label: str = Field("", description="The sport's English name")
    size_kinds: List[Literal["distance", "time"]] = Field([], description="What a session may be sized by, the usual one "
                                                          "first (distance = `km`, time = `duration`); [] = no size")
    session_fields: List[str] = Field([], description="The size fields a session or plan day may have (km, duration)")
    fill: Literal["required", "optional", "none"] = Field(
        "required", description="Whether a workout has Fill steps. optional: a session needs a size only when its "
                                "workout has one")
    halfway: bool = Field(False, description="Whether the halfway split is offered")
    max_repeat_depth: int = Field(1, description="How deep repeats may nest (a set inside a repeat counts as one more)")
    block_kinds: Dict[str, List[str]] = Field({}, description="The sport's own block kinds beside step, set and repeat "
                                                              "-> the Block fields each uses")
    zone_modes: List[str] = Field([], description="The definitions a zone may send, by name")
    tools: bool = Field(False, description="Whether it has the max HR log and the race-time predictor")
    closing_step_type: str = Field(description="The step type that closes a workout; new blocks go before it.")
    target_kinds: List[str]
    profile_pace_keys: List[str]
    exercises: bool = Field(False, description="Its workouts name exercises (My exercises, /api/exercises)")
    measures_distance: bool = Field(False, description="Its weeks, charts and done sessions are about a distance (the "
                                    "`total` of its rows says it in the sport's own unit), not a time")
    can_be_leg: bool = Field(False, description="A session of it can be part of a multisport session "
                                                "(PUT /api/calendar/multi)")


class SportsResponse(OutModel):
    """``GET /api/sports`` (WP17, D-W354)."""
    sports: List[SportInfo] = Field(description="Every installed sport: the enabled ones first, in the athlete's order")
    enabled: List[str] = Field(description="The athlete's enabled sports (profile.sports), in display order")
    default: str = Field(description="The sport of a new item sent without one")


class EstimateResponse(OutModel):
    suggestions: Dict[str, Mmss] = Field(description="Profile pace key -> suggested pace; never applied silently.")
    formula: str
    based_on: Optional[m.RaceResult] = None


class GarminEstimates(ApiModel):
    """Garmin's own running estimates (WP6b, D-W167), read only on request; every part may be missing."""
    read_on: str
    lt_sec_per_km: Optional[float] = Field(None, description="Lactate threshold pace, seconds per km")
    lt_speed_raw: Optional[float] = Field(None, description="The speed exactly as Garmin answered it (unit check)")
    lt_hr: Optional[int] = None
    lt_date: Optional[str] = None
    predictions: Dict[str, float] = Field(default_factory=dict, description="Race predictions in seconds: 5k, 10k, hm, m")
    predictions_date: Optional[str] = None
    vo2max: Optional[float] = None
    vo2max_date: Optional[str] = None
    notes: List[str] = Field(default_factory=list, description="Parts Garmin didn't answer")
    notes_codes: Optional[List[Optional[Dict[str, Any]]]] = Field(
        None, description="QoL-17: {code, params} of each note (None for a plain text); sent back as read")


class PaceMethodsRequest(ApiModel):
    sport: Optional[str] = Field(default=None, description="Sport module; default: the workspace's.")
    race_results: Optional[List[m.RaceResult]] = Field(None, description="Default: the profile's race results.")
    garmin: Optional[GarminEstimates] = Field(None, description="GET /api/garmin/estimates' answer, when read.")


class PaceValue(OutModel):
    value: Mmss
    note: Optional[str] = None


class PaceMethod(OutModel):
    key: str = Field(description="garmin, riegel, daniels_race, daniels_vo2max (run)")
    date: Optional[str] = Field(None, description="Date of the estimate (Garmin's date, the race's date)")
    based_on: Optional[str] = None
    note: Optional[str] = None
    missing: Optional[str] = Field(None, description="Why this method has no values (then `values` is empty)")
    values: Dict[str, PaceValue] = Field(default_factory=dict, description="Profile pace key -> value")
    hr: Dict[str, int] = Field(default_factory=dict, description="HR values, e.g. lthr")


class PaceMethodsResponse(OutModel):
    methods: List[PaceMethod]


# ----------------------------------------------------------------------------- impact (QoL-6)
class ImpactRequest(ApiModel):
    kind: Literal["set", "workout", "zone", "type", "profile", "settings"]
    id: Optional[str] = None
    after: Dict[str, Any] = Field(description="The edited object as it would be saved.")


class ImpactResponse(OutModel):
    future_days: int
    on_garmin: int
    first_date: Optional[str] = Field(None, description="QoL-16: the date of the first changed day (null: none)")
    last_date: Optional[str] = Field(None, description="QoL-16: the date of the last changed day (null: none)")
    renamed: int = Field(0, description="Days whose Garmin workout name would change")
    sample: List[str] = Field([], description="A few affected calendar entry ids")
    by_plan: List[Dict[str, Any]] = Field([], description="WP8, D-W89: the changed days per applied plan "
                                                          "({plan, name, days}); by_hand = the rest (placed by hand)")
    by_hand: int = 0
    edited: int = Field(0, description="Changed days that carry their own changes (overrides, removed, added, own order)")
    own_order: int = Field(0, description="Workout edits: sessions with their own block order (library block edits "
                                          "don't reach them)")
    carried: List[Dict[str, Any]] = Field([], description="WP8, D-W98: blocks a session (or plan day) had changed that "
                                                          "the edit removes; they stay on it as a block added to that "
                                                          "day only ({kind, id, date, plan, block, after})")


# ----------------------------------------------------------------------------- plans
class FromCalendarRequest(ApiModel):
    from_: DateStr = Field(alias="from")
    to: DateStr
    name: str
    races: Dict[DateStr, RaceKind] = Field({}, description="Date in the range -> race kind of that day (D-W45); "
                                                           "at most one 'final'. Unlisted days are ordinary days.")
    anchor: Optional[Anchor] = Field(None, description="Default: 'race' when a final race is marked, else 'start' "
                                                       "(a plan without a final race can only be start-anchored)")


class PreviewApplyRequest(ApiModel):
    anchor_date: DateStr = Field(description="race anchor: the date of your final race; start anchor: a date in the "
                                             "week where week 1 starts")
    anchor: Optional[Anchor] = Field(None, description="Default: the plan's anchor. 'race' needs the plan's final "
                                                       "race (422 otherwise); tune-up races never anchor anything")
    day_shift: DayShift = Field(0, description="Every day but the final race moves by this many days (tune-up "
                                               "races and days after the final race too; D-W47)")


class ProposedEntry(OutModel):
    entry: m.CalendarEntry
    plan_weekday: Weekday
    shifted: bool = False
    race: Optional[RaceKind] = Field(None, description="The plan day's race kind (final / tune_up)")
    fixed: bool = Field(False, description="The final race: never moved by the day shift")
    name: Optional[str] = None
    own_offset: int = Field(0, description="Shift preview: the day was moved by hand this many days from its plan date; "
                                           "it keeps that offset when the plan moves (D-W71)")
    replaces: Optional[str] = Field(None, description="Apply preview: the id of the existing session this day replaces "
                                                      "(on_conflict replace, or a replace decision; WP10); the first one "
                                                      "when it replaces several (replaces_all)")
    replaces_all: List[str] = Field([], description="WP10c: every session this day replaces (all the unfrozen sessions of "
                                                    "its sport on that date)")
    alongside: List[str] = Field([], description="WP10c (D-W189): the sessions this day is added beside (add)")


class Conflict(OutModel):
    key: str = Field(description="Stable id of the conflict, used in decisions: the plan day's id (D-W67).")
    kind: Literal["existing_entry", "on_race_day", "today_or_past", "frozen"] = Field(
        description="on_race_day = a shifted day lands on the final race day (D-W47; days after the final race are "
                    "fine); existing_entry = another calendar entry is there; today_or_past / frozen = future-only rules")
    week: int
    weekday: Weekday
    date: DateStr
    existing: Optional[m.CalendarEntry] = None
    choices: List[DecisionAction]
    existing_ids: List[str] = Field([], description="WP10c: every session of the day's sport already on that date (day "
                                                    "order); 'existing' is the first one")
    suggested_date: Optional[DateStr] = Field(None, description="Nearest free day that isn't the final race day, "
                                                                "for move_to")
    clashes_with: Optional[str] = Field(None, description="existing_entry with no session: the id of the other plan "
                                                          "day that lands there (wave 2b fix pack, D-W172)")
    after_decision: bool = Field(False, description="The conflict follows a race-day decision (keep on original day "
                                                    "or move_to); only move_to or drop settle it, never a default")


class OccupiedRow(OutModel):
    """WP10c (D-W189): a day that lands on a date which already has a session of its sport, and what settled it (a
    decision, or the default on_conflict): the dialogs list these with Add alongside / Replace / Skip / Move."""
    key: str = Field(description="The plan day's id (the decision key)")
    kind: Literal["existing_entry", "frozen"]
    week: int
    weekday: Weekday
    date: DateStr = Field(description="The occupied date it landed on")
    existing: Optional[m.CalendarEntry] = None
    existing_ids: List[str] = []
    action: Optional[DecisionAction] = Field(None, description="What settled it: add, replace, skip, move_to, ...")
    lands: Optional[DateStr] = Field(None, description="Where it ends up (null: left out)")
    choices: List[DecisionAction]
    suggested_date: Optional[DateStr] = None


class ApplyPreview(OutModel):
    entries: List[ProposedEntry]
    weekday_mapping: Dict[str, str] = Field(examples=[{"Sun": "Sat"}])
    anchor_shift_days: int = Field(0, description="race anchor: the whole-plan shift so the final race lands on "
                                                  "anchor_date (its weekday may differ from the plan's)")
    note: Optional[str] = Field(None, examples=["shifted -1 day: the plan's final race is on Sun, your race is Sat"])
    conflicts: List[Conflict]
    occupied: List[OccupiedRow] = Field([], description="WP10c: days on a date that already has a session, settled")
    future_days_move: int = 0
    past_days_unchanged: int = 0
    skipped: List[str] = Field([], description="Plan day ids left out by on_conflict skip or a skip / drop decision "
                                               "(WP10, D-W172)")
    replaced: int = Field(0, description="Existing sessions the plan's days replace (WP10, D-W172)")
    added_alongside: int = Field(0, description="Plan days added beside sessions already on their date (WP10c, D-W189)")
    week1_monday: Optional[DateStr] = Field(None, description="Where plan week 1's Monday lands (a race anchor whose "
                                                              "race is on another weekday puts it on another weekday)")


class Decision(ApiModel):
    conflict: str = Field(description="Conflict.key (the plan day's id)")
    action: DecisionAction = Field(description="One of that conflict's choices (422 otherwise); add = beside the "
                                               "sessions already there (WP10c)")
    date: Optional[DateStr] = None


class ApplyRequest(PreviewApplyRequest):
    on_conflict: OnConflict = "ask"
    decisions: List[Decision] = []


class PreviewApplyWithDecisions(PreviewApplyRequest):
    """The preview takes the apply's ``on_conflict`` and ``decisions`` too (WP10, additive; D-W172): the dialog shows
    their result, and the conflicts still open, before anything is written."""
    on_conflict: OnConflict = "ask"
    decisions: List[Decision] = []


class PlanDayResolved(OutModel):
    """One plan day as the engine names it (WP10 builder cells), like ``GET /api/calendar?resolved=true`` (D-W99)."""
    day: str = Field(description="The plan day's id")
    name: Optional[str] = Field(None, description="The name sent to Garmin (prefix and km included); null when the "
                                                  "day can't be built")
    type: Optional[str] = Field(None, description="The calendar type (a speed variant when the day has speed sets)")
    error: Optional[str] = Field(None, description="Why the day can't be built")
    multi: Optional[Dict[str, Any]] = Field(None, exclude_if=lambda v: v is None, description="The first leg of a multisport "
                                            "session: the whole's {title, seconds}")


class ApplyResult(OutModel):
    instance: m.PlanInstance
    entries: List[m.CalendarEntry]
    skipped: List[str] = []


class SaveFromInstanceRequest(ApiModel):
    instance: str
    mode: Literal["new", "overwrite"]
    name: Optional[str] = Field(None, description="mode=new: name of the new plan")
    confirm: bool = Field(False, description="false = return the diff only; true = save")
    include: Optional[List[str]] = Field(None, description="WP10c (D-W193): the keys of the rows to write; null = the "
                                                           "default ticks (the changed days only)")


class ItemDiff(OutModel):
    kind: str
    id: str
    change: Literal["added", "changed", "removed"]
    fields: Dict[str, List[Any]] = Field({}, description="field -> [before, after]")


class SaveBackRow(ItemDiff):
    """A row of the save back diff (D-W175 amended by WP10c, D-W193): the ItemDiff plus what the dialog shows and ticks."""
    key: Optional[str] = Field(None, description="Save back: what 'include' names (a plan day id; an added row: the "
                                                 "session's id)")
    ticked: Optional[bool] = Field(None, description="Save back: the row is written")
    default: Optional[bool] = Field(None, description="Save back: ticked by default (changed yes; removed, added no)")
    entry_id: Optional[str] = None
    date: Optional[DateStr] = None
    week: Optional[int] = None
    weekday: Optional[Weekday] = None
    slot: Optional[Literal["am", "pm"]] = None
    workout: Optional[str] = None
    km: Optional[float] = None
    duration: Optional[str] = None
    together: Optional[List[str]] = Field(None, exclude_if=lambda v: v is None, description="A leg of a multisport session: "
                                          "the keys of the rows of its other legs. They are written together or not at all")


class SaveFromInstanceResult(OutModel):
    diff: List[SaveBackRow]
    plan: Optional[m.Plan] = None


# ----------------------------------------------------------------------------- calendar
class BulkOp(ApiModel):
    op: Literal["create", "update", "delete", "move"]
    id: Optional[str] = None
    entry: Optional[m.CalendarEntry] = None
    fields: Optional[Dict[str, Any]] = Field(None, description="update: partial fields")
    move_days: Optional[int] = None


class BulkRequest(ApiModel):
    label: str = Field(description="Undo label, e.g. 'Copy week 12'")
    ops: List[BulkOp]
    dry_run: bool = Field(False, description="true = preview only (find & replace, scale km)")


class BulkResult(OutModel):
    created: List[str] = []
    updated: List[str] = []
    deleted: List[str] = []
    refused: List[m.Issue] = []
    preview: Optional[List[ItemDiff]] = None


#: The races the app proposes (``alex/sports/races.py``).
RaceKey = Literal["tri_sprint", "tri_olympic", "tri_703", "tri_full", "du_sprint", "du_standard", "aquathlon"]


class MultiLegIn(ApiModel):
    """One leg of ``PUT /api/calendar/multi``: a session there (``entry``), a new one (``fields``), or one there with
    fields changed (both). ``gap``, ``time`` and ``km`` left out stay as they are; null clears them."""
    entry: Optional[str] = Field(None, description="The id of a session on the calendar")
    fields: Optional[Dict[str, Any]] = Field(None, description="A session's fields (workout, km, duration, overrides...); "
                                             "the date, time of day and start are the whole's")
    gap: Optional[str] = Field(None, description="The planned transition after it, m:ss (not on the last leg)")
    time: Optional[str] = Field(None, description="The time expected for it, h:mm:ss (none = its own estimate)")
    km: Optional[float] = Field(None, description="The distance of a leg that stays in the app (open water)")


class MultiRequest(ApiModel):
    """A multisport session (WP17 M8): its legs in order. What is left out stays as it is (nothing, on a new one); null
    clears it."""
    id: Optional[str] = Field(None, description="The multisport session to change (left out: a new one)")
    date: DateStr
    legs: List[MultiLegIn]
    slot: Optional[Literal["am", "pm"]] = None
    start: Optional[str] = Field(None, description="The start time, HH:MM")
    name: Optional[str] = Field(None, description="Left out or null: the legs' names")
    transitions: Optional[bool] = Field(None, description="false: the watch doesn't pause for the transitions")
    send_rest: Optional[bool] = Field(None, description="true: with a leg in open water, the others are sent anyway")
    race: Optional[RaceKey] = None
    workouts: List[m.Workout] = Field([], description="New library workouts the legs use, made in the same change")

    def sent(self) -> Dict[str, Any]:
        """Only what the request holds: a key left out isn't a key set to null."""
        return {**self.model_dump(exclude_unset=True, exclude={"workouts"}), "workouts": self.workouts}


class MultiResult(OutModel):
    id: str
    legs: List[m.CalendarEntry]


class MultiLegPreview(OutModel):
    leg: int
    entry: str = Field(description="The session's id (a made-up one when it is new)")
    sport: str
    workout: str
    type: Optional[str] = None
    name: Optional[str] = Field(None, description="Without the Garmin prefix; null when it can't be built (error)")
    hash: Optional[str] = None
    seconds: Optional[int] = Field(None, description="Its own estimate, not the time given for it")
    gap: Optional[str] = None
    time: Optional[str] = None
    km: Optional[float] = None
    plan_only: bool = Field(False, description="It stays in the app (open water)")
    sent: bool = Field(description="It goes to Garmin with the whole")
    error: Optional[str] = None


class MultiPreview(OutModel):
    date: DateStr
    slot: Optional[str] = None
    start: Optional[str] = None
    title: str
    seconds: int = Field(description="The legs' times and the transitions")
    hash: Optional[str] = Field(None, description="The version of the Garmin workout (null: none is made)")
    plan_only: bool = Field(description="Nothing of it goes to Garmin")
    legs: List[MultiLegPreview]
    sent: bool = Field(description="A push would send it")
    not_sent: Optional[str] = Field(None, description="Why a push doesn't")


class RaceLegIn(ApiModel):
    """One row of the race day form. What is left out is the race's own starting choice."""
    sport: str
    metres: float = Field(description="Its distance in metres, whatever unit the form shows")
    open_water: Optional[bool] = Field(None, description="A swim: in open water (the default) or, false, in a pool")
    workout: Optional[str] = Field(None, description="The workout picked, one of the row's `workouts`; left out, or one that "
                                                     "doesn't fit the leg any more: the usual one")
    target: Optional[str] = Field(None, description="The zone picked; null: the workout's own target; left out: the race's "
                                                    "starting zone")
    gap: Optional[str] = Field(None, description="The transition after it, m:ss")
    time: Optional[str] = Field(None, description="The time typed over the estimate, h:mm:ss")

    def sent(self) -> Dict[str, Any]:
        return self.model_dump(exclude_unset=True)


class RaceRequest(ApiModel):
    """The race day form as it stands (WP17 M8). Without `legs`: the race's own; without a race either: only the races."""
    race: Optional[RaceKey] = None
    date: Optional[DateStr] = Field(None, description="Left out in a plan: the zones are then today's profile's")
    lang: Literal["en", "fr"] = "en"
    name: Optional[str] = Field(None, description="Left out or empty: the race's name")
    start: Optional[str] = Field(None, description="The start time, HH:MM")
    send_rest: Optional[bool] = None
    legs: Optional[List[RaceLegIn]] = Field(None, max_length=20)

    def sent(self) -> Dict[str, Any]:
        """Only what the request holds: a key left out isn't a key set to null."""
        out = self.model_dump(exclude_unset=True, exclude={"legs"})
        return out if self.legs is None else {**out, "legs": [x.sent() for x in self.legs]}


class RaceDistance(OutModel):
    sport: str
    metres: float


class RaceChoice(OutModel):
    key: str
    name: str
    legs: List[RaceDistance]
    missing: List[str] = Field([], description="The sports it needs that aren't ticked in Profile > Sports")


class RaceWorkout(OutModel):
    id: str
    name: str
    new: bool = Field(False, description="Not in the library yet: saving the race day adds it")


class RaceZone(OutModel):
    key: str
    name: str
    value: str = Field("", description="What it gives on that date: '220–235 W', '1:52 /100 m'; '' without its value in "
                                       "the profile")


class RaceRow(OutModel):
    leg: int
    sport: str
    metres: float
    unit: Literal["m", "km"] = Field(description="What its distance is typed in")
    open_water: Optional[bool] = Field(None, description="null: not a question for this sport")
    workout: str
    new: bool = Field(description="The workout is added with the race day")
    workouts: List[RaceWorkout]
    target: Optional[str] = Field(None, description="The zone picked; null: the workout's own target")
    takes_target: bool = Field(description="false: the workout has several steps and keeps its own targets")
    own_target: Optional[str] = Field(None, description="The name of the workout's own zone; null: no target")
    zones: List[RaceZone]
    value: str = Field("", description="What its zone gives on that date")
    gap: Optional[str] = None
    time: Optional[str] = Field(None, description="The time typed")
    estimate: Optional[int] = Field(None, description="Seconds, the sport's own estimate; null when it can't be built")
    seconds: Optional[int] = Field(None, description="The time typed, else the estimate")
    plan_only: bool = Field(False, description="It stays in the app (open water): its zone is only shown")
    fields: Dict[str, Any] = Field({}, description="The session it makes")
    issues: List[m.Issue] = []


class RacePreview(OutModel):
    races: List[RaceChoice]
    race: Optional[str] = None
    name: Optional[str] = None
    date: Optional[DateStr] = None
    start: Optional[str] = None
    legs: List[RaceRow] = []
    seconds: int = Field(0, description="The legs' times and the transitions")
    ends: Optional[str] = Field(None, description="HH:MM, when there is a start")
    plan_only: bool = Field(False, description="Nothing of it goes to Garmin")
    can_send_rest: bool = Field(False, description="Some legs stay in the app and some don't: `send_rest` is a question")
    send_rest: bool = False
    adds: List[Dict[str, str]] = Field([], description="The workouts added to the library with it: {id, name, sport}")
    issues: List[m.Issue] = Field([], description="Of the whole; a leg's are on its row")
    valid: bool = Field(False, description="It can be saved")
    body: Optional[Dict[str, Any]] = Field(None, description="What saves it: the body of PUT /api/calendar/multi, or, with "
                                           "`week`, `weekday`, `slot` and `mark`, of POST /api/plans/{id}/race-day")


class PlanRaceDayRequest(ApiModel):
    """A race day in a plan: the `body` of POST /api/preview/race and where it goes."""
    week: int = Field(ge=1)
    weekday: Literal["Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"]
    slot: Optional[Literal["am", "pm"]] = None
    mark: Optional[Literal["final", "tune_up"]] = Field(None, description="final: the plan's final race (the plan is then "
                                                        "anchored on it)")
    name: Optional[str] = None
    transitions: Optional[bool] = None
    send_rest: Optional[bool] = None
    race: Optional[RaceKey] = None
    legs: List[MultiLegIn]
    workouts: List[m.Workout] = Field([], description="New library workouts the legs use, made in the same change")


class FindSpec(ApiModel):
    """Find and replace (QoL-10, D-W233): which sessions. At least a workout or a set; reps and length need the set."""
    workout: Optional[str] = Field(None, description="Sessions of this library workout")
    set: Optional[str] = Field(None, description="Sessions that use this library set")
    reps: Optional[int] = Field(None, description="With a set: only where it is done this many reps")
    length: Optional[float] = Field(None, description="With a set: only at this rep length (in the set's unit)")


class ChangeSpec(ApiModel):
    """What to change in the sessions found. The workout cannot be combined with a set change."""
    workout: Optional[str] = Field(None, description="Make the sessions this workout (their block changes go)")
    set: Optional[str] = Field(None, description="Swap the found set for this one")
    sets: Optional[int] = None
    reps: Optional[int] = None
    length: Optional[float] = None
    unit: Optional[str] = None
    recovery_pct: Optional[float] = None
    halfway: Optional[Literal["default", "on", "off"]] = Field(None, description="Halfway split; default = the workout's")
    strength: Optional[str] = Field(None, description="A strength phase key; an empty text clears it")
    slot: Optional[Literal["am", "pm", "none"]] = Field(None, description="Time of day; none clears it")
    km: Optional[float] = Field(None, description="The sessions' total km; clears their duration")
    duration: Optional[str] = Field(None, description="WP17: their duration (h:mm), for a sport sized by a time; clears "
                                                      "their km")


class FindReplaceRequest(ApiModel):
    from_: Optional[DateStr] = Field(None, alias="from", description="With 'to': the date range (inclusive)")
    to: Optional[DateStr] = None
    instance: Optional[str] = Field(None, description="Only the sessions of this applied plan")
    find: FindSpec
    change: ChangeSpec
    reset_own: bool = Field(False, description="A workout change also takes days with their own block changes "
                                               "(those changes are dropped); otherwise such days are skipped")
    only: Optional[List[str]] = Field(None, description="Apply: only these session ids among the rows (the ticked ones)")


class FindReplaceChange(OutModel):
    field: Literal["workout", "set", "halfway", "strength", "slot", "km", "duration"]
    before: Any = None
    after: Any = None


class FindReplaceRow(OutModel):
    id: str
    date: DateStr
    slot: Optional[Literal["am", "pm"]] = None
    workout: str
    km: Optional[float] = Field(None, description="The session's size now: km ...")
    duration: Optional[str] = Field(None, description="... or a time, h:mm (WP17)")
    plan: Optional[str] = Field(None, description="The applied plan's name, when the session came from one")
    before: Optional[str] = Field(None, description="The session's Garmin name now (prefix and km included)")
    after: Optional[str] = Field(None, description="... and after the change")
    changes: List[FindReplaceChange] = []


class FindReplaceSkipped(OutModel):
    id: str
    date: DateStr
    slot: Optional[Literal["am", "pm"]] = None
    reason: Literal["frozen", "past", "own_changes", "other_sport", "no_set", "cannot_build"]
    message: Optional[str] = None


class FindReplaceResult(OutModel):
    matched: int = Field(description="Sessions that answer the find (changed, unchanged and skipped)")
    rows: List[FindReplaceRow] = Field(description="The sessions that would change (the apply: that did), by date")
    skipped: List[FindReplaceSkipped] = Field(description="Found but left alone, each with the reason; frozen and "
                                                          "past days are never changed")
    unchanged: int = Field(description="Found and already as asked")
    reasons: Dict[str, int] = {}
    frozen_skipped: int = Field(0, description="Frozen days and days before today that were skipped")
    changed: List[str] = Field([], description="The session ids the apply writes (every row, or the 'only' ones)")


class CatchUpRequest(ApiModel):
    date: DateStr = Field(description="Today or later: where the frozen session goes")


class WeekWrite(ApiModel):
    """A week label, phase and/or note typed by hand (D-W94, QoL-19). Blank or null clears it; all blank removes the
    week's row. ``note`` (free text, line breaks kept, up to 500 characters) left out of the body keeps the week's note
    as it is, so a caller that only knows label and phase doesn't wipe it."""
    label: Optional[str] = Field(None, max_length=80)
    phase: Optional[str] = Field(None, max_length=80)
    note: Optional[str] = Field(None, max_length=500)


class SaveAsWorkoutRequest(ApiModel):
    """'Save this day as a new workout': the day's resolved block list (library blocks + overrides + added -
    removed, or its local_blocks) becomes a new library workout."""
    name: str
    id: Optional[str] = Field(None, pattern=r"^wo_[a-z0-9_]+$", description="Default: wo_ + a slug of the name")
    name_pattern: Optional[str] = Field(None, description="Default: the source workout's pattern with its first "
                                                          "word replaced by the new name")
    relink: bool = Field(True, description="true = the day then references the new workout, with no overrides")


class SaveDayAsWorkoutRequest(SaveAsWorkoutRequest):
    day: str = Field(description="The plan day's id (D-W67)")


class SaveAsWorkoutResult(OutModel):
    workout: m.Workout
    entry: Optional[m.CalendarEntry] = Field(None, description="The relinked calendar entry")
    plan: Optional[m.Plan] = Field(None, description="The plan with the relinked day")


class ShiftRequest(ApiModel):
    move_days: Optional[int] = Field(None, description="Move the whole plan incl. the final race")
    day_shift: Optional[DayShift] = Field(None, description="-3..+3, everything but the final race (tune-up races "
                                                            "and days after the final race move too)")
    decisions: List[Decision] = []
    on_conflict: OnConflict = Field("ask", description="WP10c: the default for an occupied date without a decision "
                                                       "(the dialog sends add; ask = it must be decided)")


class ShiftPreview(OutModel):
    moves: List[ProposedEntry]
    weekday_mapping: Dict[str, str] = {}
    conflicts: List[Conflict]
    occupied: List[OccupiedRow] = Field([], description="WP10c: days on a date that already has a session, settled")
    future_days_move: int
    past_days_unchanged: int


class InstanceRow(OutModel):
    instance: m.PlanInstance
    plan_name: str
    entries: int
    future_entries: int = Field(description="Unfrozen days from today on: what removing the plan takes away (D-W81)")
    first_date: Optional[DateStr] = None
    final_race_date: Optional[DateStr] = Field(None, description="The final race's date, when the plan has one")
    plan_changed: bool = Field(False, description="The library plan has changes that aren't on this applied plan's "
                                                  "future days: 'Update from plan…' would change something (D-W185)")


class UpdateFromPlanRequest(ApiModel):
    """'Update from plan' (D-W185): the choices the dialog made."""
    take_plan: List[str] = Field([], description="Plan day ids of sessions edited on the calendar for which the plan's "
                                                 "version is taken; every other edited session keeps its edit")
    on_conflict: OnConflict = Field("ask", description="Default for the conflicts without a decision (ask refuses; "
                                                       "add: beside the sessions there, WP10c)")
    decisions: List[Decision] = []


class UpdateRow(OutModel):
    key: str = Field(description="The plan day's id (the conflict key, and what take_plan lists)")
    entry_id: Optional[str] = Field(None, description="The session (none for an added day)")
    change: Literal["changed", "moved", "added", "removed"] = Field(
        description="changed: the plan changed the day (the date may change too); moved: only the date changes; "
                    "added: a new plan day; removed: the plan day is gone (or a conflict decision drops the session)")
    edited: bool = Field(False, description="Edited on the calendar since applied or last updated: kept unless taken")
    base_unknown: bool = Field(False, description="Applied before D-W185: whether the plan or a calendar edit made the "
                                                  "difference isn't known (kept by default, D-W186)")
    take: bool = Field(False, description="The session will take the plan's version (removed: will go)")
    week: Optional[int] = None
    weekday: Optional[Weekday] = None
    week_before: Optional[int] = None
    weekday_before: Optional[Weekday] = None
    date_before: Optional[DateStr] = None
    date_after: Optional[DateStr] = None
    name_before: Optional[str] = None
    name_after: Optional[str] = None
    workout_before: Optional[str] = None
    workout_after: Optional[str] = None
    km_before: Optional[float] = None
    km_after: Optional[float] = None
    duration_before: Optional[str] = None
    duration_after: Optional[str] = None
    fields: Dict[str, List[Any]] = Field({}, description="What the plan's version changes: field -> [session, plan]")
    race: Optional[RaceKind] = Field(None, description="The plan day's race kind")
    conflict: bool = False
    own_offset: int = 0
    skipped: bool = Field(False, description="An added day left out by a skip decision")


class UpdatePreview(OutModel):
    instance: str
    plan: str
    plan_name: str
    up_to_date: bool = Field(description="Nothing to change or decide")
    plan_changed: bool
    counts: Dict[str, int] = Field(description="changed, moved, added, removed (not edited ones), edited")
    rows: List[UpdateRow]
    conflicts: List[Conflict]
    occupied: List[OccupiedRow] = Field([], description="WP10c: days on a date that already has a session, settled")
    past_days_unchanged: int = Field(description="Sessions on today or before, or frozen: never changed")
    past_days_differ: int = Field(description="Of those, how many the plan would have changed")
    past_days_not_added: int = Field(description="New plan days on today or before: not added")
    error: Optional[str] = Field(None, description="Why the update can't be done (a draft or incomplete plan)")


# ----------------------------------------------------------------------------- previews
class PreviewSetRequest(ApiModel):
    set: m.Set
    params: Optional[m.Params] = None


class PreviewStep(OutModel):
    text: str = Field(examples=["Interval 1000 m @ 4:20-4:30/km"])
    km: float
    sec: float
    norm: m.NormStep


class PreviewSetResponse(OutModel):
    name: str
    km: float
    steps: List[PreviewStep]
    issues: List[m.Issue] = []


class PreviewWorkoutRequest(ApiModel):
    """A day as the engine sees it: a library workout (or an unsaved definition) + the day fields of a calendar
    entry / plan day (docs/data-model.md#blocks)."""
    workout: Optional[str] = Field(None, description="Workout id from the library; or send 'definition' to preview unsaved edits")
    definition: Optional[m.Workout] = None
    date: Optional[DateStr] = None
    km: Optional[float] = Field(None, description="The size, as the sport takes it: km ...")
    duration: Optional[str] = Field(None, description="... or a time, h:mm (WP17); neither when the workout needs none")
    overrides: Dict[str, m.BlockOverride] = Field({}, description="Block id -> change")
    removed: List[str] = Field([], description="Library block ids left out")
    added: List[m.AddedBlock] = []
    local_blocks: Optional[List[m.Block]] = Field(None, description="A day-local block list (own order)")
    halfway: Optional[bool] = None
    leg: bool = Field(False, description="It is a leg of a multisport session (WP17 M8): the zone it gives a one-step "
                                         "workout without a target doesn't make it edited")
    new_exercises: List[m.Exercise] = Field([], description="Exercises not saved yet, under the ids the blocks name "
                                                            "them by ('new:1'); nothing is saved")


class FillValue(OutModel):
    block_id: str
    km: float
    sec: float = Field(0, description="Its estimated seconds (exact when the session is sized by a time)")


class DayBlock(OutModel):
    """One block of the day's resolved list, for the day editor (library rows, the day's changes, removed rows
    shown greyed with 'restore')."""
    block: m.Block = Field(description="The block as it applies that day (override applied)")
    origin: Literal["library", "changed", "added", "removed", "local"]
    depth: int = Field(0, description="Nesting depth (0 = top level)")
    name: Optional[str] = Field(None, description="Set blocks: the resolved set name, e.g. '5×1000 m (65% rec)'; a "
                                                  "block of a sport's own kind: its text")
    km: Optional[float] = Field(None, description="Estimated km of the block that day (fills resolved)")
    sec: Optional[float] = Field(None, exclude_if=lambda v: v is None, description="Its estimated seconds, for a sport "
                                 "sized by time first with Fill steps (left out for the others and on a removed row)")


class PreviewWorkoutResponse(OutModel):
    name: str
    type: str = Field(description="Type key shown on the calendar (speed_type when the day has speed sets)")
    extras: str = Field("", description="What the name adds for this day vs the library workout")
    edited: bool = Field(False, description="Run steps or block order differ from the library (name gets ' (edited)')")
    blocks: List[DayBlock] = []
    fills: List[FillValue]
    wu_cd_text: str
    halfway: Literal["split1", "split2", "edge", "none", "prog", "off"]
    steps: List[PreviewStep]
    summary: str
    est_duration_sec: float
    garmin_payload: Optional[Dict[str, Any]] = None
    hash: Optional[str] = None
    issues: List[m.Issue] = []


# ----------------------------------------------------------------------------- QoL-11 quick add (Tier B)
class QuickAddRequest(ApiModel):
    """A day typed as shorthand ("GA 10", "VO2 5x1000 13") and the day editor's current values, used where the text
    doesn't give them (docs/user-guide.md#quick-add)."""
    text: str = Field("", max_length=quick_add.MAX_TEXT, examples=["VO2 5x1000 13 + 6 strides"])
    cursor: Optional[int] = Field(None, ge=0, description="Caret position: the suggestions are for the word there "
                                                          "(default: the end of the text)")
    workout: Optional[str] = Field(None, description="The editor's workout: kept when the text starts without one")
    km: Optional[float] = Field(None, description="The editor's total km: kept when the text gives no size")
    duration: Optional[str] = Field(None, description="The editor's duration (h:mm), for a sport sized by a time: kept "
                                                      "the same way")
    date: Optional[DateStr] = None
    halfway: Optional[bool] = Field(None, description="The editor's halfway choice, for the previewed name")


class QuickAddFill(OutModel):
    """What the day editor puts in its draft (the day's block changes are replaced; nothing is saved)."""
    workout: str
    km: Optional[float] = Field(None, description="null = no distance typed: the editor keeps its own")
    duration: Optional[str] = Field(None, description="WP17: the duration typed (h:mm), for a sport sized by a time; it "
                                                      "replaces the editor's km, as km replaces its duration")
    overrides: Dict[str, m.BlockOverride] = {}
    removed: List[str] = []
    added: List[m.AddedBlock] = []
    slot: Optional[Literal["am", "pm"]] = Field(None, description="null = not typed: the editor keeps its own")


class QuickAddPart(OutModel):
    """One thing the text was read as, for the line under the input."""
    role: Literal["workout", "km", "duration", "main_set", "extra", "removed", "slot"]
    text: str = Field(description="What it became: a workout name, '13', a set use's name ('5×1000 m'), 'pm'")
    source: str = Field("", description="The words typed for it ('' = not typed: the editor's current value)")
    via: Optional[Literal["type", "prefix", "current", "joined", "most_used"]] = Field(
        None, description="type = the only workout of the type typed; prefix = the start of a name or its initials; "
                          "current = the editor's own value, kept; a leg typed as a size alone: joined = the workout most "
                          "used in the sport's last multisport sessions, most_used = its most used one")
    detail: Optional[str] = Field(None, description="via type: the type's name")
    set: Optional[str] = Field(None, description="Set parts: the set's name")
    unchanged: bool = Field(False, description="The workout already has it like that: nothing changes")
    block: Optional[str] = Field(None, description="The workout's block it changes or leaves out")
    leg: Optional[int] = Field(None, description="WP17 M8: the leg it is part of, in a line of several (from 1)")


class QuickAddLeg(QuickAddFill):
    """WP17 M8: one leg of a line like "brick 1h + 5 km": a fill, with its size as it is read and its preview."""
    sport: str
    name: str = Field(description="The engine's name, without the Garmin prefix")
    type: Optional[str] = None
    est_duration_sec: Optional[float] = None


class QuickAddSuggestion(OutModel):
    kind: Literal["workout", "set", "shape", "km", "duration", "slot"]
    label: str
    insert: str = Field(description="The text that replaces `replace` when the suggestion is taken")
    detail: Optional[str] = Field(None, description="workout: its type's name; set: its kind")
    count: Optional[int] = Field(None, description="How many sessions use it (workouts, shapes, distances)")
    via: Optional[str] = Field(None, description="workout: the type typed; set: 'main' when it is of the main set's kind")


class TextSpan(OutModel):
    start: int
    end: int


class QuickAddResponse(OutModel):
    text: str
    fill: Optional[QuickAddFill] = Field(None, description="null while an error stands (or nothing is typed)")
    understood: List[QuickAddPart] = []
    issues: List[m.Issue] = Field([], description="Errors block the fill; warnings don't. Includes the engine's own")
    suggestions: List[QuickAddSuggestion] = []
    replace: TextSpan = Field(description="The part of the text a suggestion replaces (the word at the cursor)")
    name: Optional[str] = Field(None, description="The engine's name for the filled day")
    type: Optional[str] = Field(None, description="Its calendar type key")
    km: Optional[float] = None
    duration: Optional[str] = Field(None, description="WP17: h:mm, when a time sizes the day")
    est_duration_sec: Optional[float] = None
    legs: Optional[List[QuickAddLeg]] = Field(None, description="WP17 M8: the sessions of a line with several, in order "
                                              "('brick 1h + 5 km', 'swim > ride 1h'); `fill` is then null, `name` is the "
                                              "whole's. null while an error stands, and for a line of one session")
    examples: List[str] = Field([], description="Two quick adds made of the user's own most used workouts")


# ----------------------------------------------------------------------------- weeks
class SportTotal(OutModel):
    """A sport's total in its own unit (D-W358)."""
    unit: str = Field(description="km, time (value in seconds), or a unit of the sport's own")
    value: float
    text: str = Field(description="The value as a short text: '42.5 km', '3h15'")


class SportSums(OutModel):
    """One sport's part of a week or a phase (WP17, D-W358), planned and done."""
    sport: str
    workouts: int = 0
    quality: int = 0
    km: float = Field(0, description="Planned km (estimated for a sport not sized by distance)")
    time_sec: float = 0
    total: Optional[SportTotal] = Field(None, description="The planned total in the sport's unit (null: no module)")
    done_km: float = 0
    done_time_sec: float = 0
    done_sessions: int = 0
    extra_km: float = 0
    done_total: Optional[SportTotal] = Field(None, description="What was done, in the sport's unit; null = nothing read")


class WeekSummary(OutModel):
    week_start: DateStr
    label: Optional[str] = None
    phase: Optional[str] = None
    note: Optional[str] = None                 # QoL-19: the typed note, else the sessions' week_note
    km: float
    time_sec: float
    workouts: int
    quality: int
    per_sport: Dict[str, float] = {}
    by_type_km: Dict[str, float] = {}
    done_km: float = Field(0, description="QoL-18 (D-W268): km of every run read from Garmin that week, linked or extra "
                                           "(0 when nothing was read)")
    done_time_sec: float = Field(0, description="QoL-18: the time of those runs")
    done_sessions: int = Field(0, description="QoL-18: sessions linked to an activity (done, short or long)")
    extra_km: float = Field(0, description="QoL-18: km of the runs no session took")
    sports: List[SportSums] = Field([], description="One per sport with a session or a done activity that week, in the "
                                                    "profile's order. The week's own km counts distance sports only")


class PhaseTotal(OutModel):
    """One phase run on the calendar: consecutive Mon-Sun weeks with the same phase, with the totals of the whole run
    (WP11, D-W176)."""
    phase: str
    from_: DateStr = Field(alias="from", description="The Monday of the run's first week")
    to: DateStr = Field(description="The Sunday of the run's last week")
    weeks: int
    km: float
    time_sec: float
    workouts: int
    quality: int
    week_starts: List[DateStr] = []
    sports: List[SportSums] = Field([], description="As a week's")


# ----------------------------------------------------------------------------- exchange
class ExchangeExportRequest(ApiModel):
    sets: List[str] = []
    workouts: List[str] = []
    plans: List[str] = []
    include_dependencies: bool = Field(True, description="Close the bundle over what the chosen items use: plans -> "
                                                         "workouts -> sets, zones, types")
    name: Optional[str] = Field(None, description="The file's title; default: the first plan, else workout, else set")


class ShareFile(OutModel):
    """What export writes (the full shape). Import takes the relaxed shape too (docs/schema/exchange.schema.json)."""
    format: Literal["alex-share"] = "alex-share"
    schema_: int = Field(SCHEMA_VERSION, alias="schema")
    name: Optional[str] = None
    description: Optional[str] = None
    sport: Optional[str] = None
    app_version: str
    exported: DateTimeStr
    zones: List[m.Zone] = []
    types: List[m.WorkoutType] = []
    sets: List[m.Set] = []
    exercises: List[m.Exercise] = Field([], description="The exercises the workouts and plan days name; left out when "
                                                        "there is none")
    workouts: List[m.Workout] = []
    plans: List[m.Plan] = []


class ImportDecision(ApiModel):
    kind: Literal["set", "workout", "plan", "zone", "type"]
    id: str
    action: Literal["rename", "replace", "skip"]
    new_id: Optional[str] = Field(None, description="With rename: the id to give the file's item (default: from its name)")


class ExchangeImportRequest(ApiModel):
    file: Dict[str, Any] = Field(description="The share file as parsed JSON, in the full or the relaxed shape "
                                             "(docs/schema/exchange.schema.json); at most 5 MB")
    decisions: List[ImportDecision] = Field([], description="One per clash (a set, workout or plan the recipient has "
                                                            "with other content); none = rename. A decision on an item "
                                                            "that is not a clash is a 422")
    apply: bool = Field(False, description="false = preview clashes and diff")
    enable_sports: bool = Field(False, description="With apply: also enable the sports of `sports_to_enable`, in the "
                                                   "same change (without it such a file is refused, 422)")
    lang: Literal["en", "fr"] = Field("en", description="With enable_sports: the language of the default types' names")


class ImportUsedBy(OutModel):
    sessions: int = Field(description="Calendar sessions from today on that use the recipient's item")
    plans: List[str] = []
    workouts: List[str] = []


class ImportRow(OutModel):
    kind: Literal["set", "workout", "plan", "zone", "type", "exercise"]
    id: str
    name: str
    status: Literal["add", "same", "yours", "clash"]
    action: Optional[Literal["add", "none", "use_yours", "rename", "replace", "skip"]] = None
    new_id: Optional[str] = Field(None, description="Clash rows: the id the file's item gets with Rename")
    used_by: Optional[ImportUsedBy] = Field(None, description="Clash rows: what uses the recipient's item")
    note: Optional[str] = None
    differs: Optional[bool] = Field(None, description="'yours' rows: the file's zone or type differs from the recipient's")
    yours: Optional[str] = Field(None, description="Zone 'yours' rows that differ: the recipient's resolved target")
    file: Optional[str] = Field(None, description="Zone 'yours' rows that differ: the file's zone at the recipient's profile")


class ImportIssue(OutModel):
    severity: Literal["error", "warning"]
    where: m.IssueWhere
    message: str
    blocking: bool = Field(description="An error that stops the import (profile gaps and warnings never do)")
    profile_gap: bool = Field(False, description="Caused only by a value the recipient's profile lacks (link to Profile)")


class ImportAssumption(OutModel):
    kind: str
    id: str
    name: str
    where: Optional[str] = Field(None, description="A plan day: 'Week 3 Thu'")
    text: str


class ImportFileInfo(OutModel):
    name: str = ""
    description: str = ""
    app_version: str = ""
    exported: str = ""
    schema_: int = Field(SCHEMA_VERSION, alias="schema")
    sport: str = ""
    counts: Dict[str, int] = {}


class ImportPreviewDay(OutModel):
    day: str = Field(description="The plan day's id")
    weekday: str
    name: Optional[str] = None
    km: Optional[float] = None
    duration: Optional[str] = Field(None, description="The day's own duration (h:mm), when it is sized by a time")
    duration_s: Optional[float] = None
    race: Optional[str] = None
    issue: Optional[str] = Field(None, description="Why the day can't be built at the recipient's profile")


class ImportPreviewWeek(OutModel):
    week: int
    km: float
    duration_s: float
    days: List[ImportPreviewDay] = []


class ImportPreviewPlan(OutModel):
    id: str
    name: str
    weeks: List[ImportPreviewWeek] = []


class ImportPreviewWorkout(OutModel):
    id: str
    name: str
    km: Optional[float] = Field(None, description="The shortest total that leaves every fill its minimum")
    duration: Optional[str] = Field(None, description="The same as h:mm, for a sport sized by a time")
    duration_s: Optional[float] = None
    issue: Optional[str] = None
    note: Optional[str] = Field(None, description="What the sport says of it beside its size: a swim's pool (\"25 yd pool\"; "
                                                  "with note_code and note_params)")


class ImportPreview(OutModel):
    workouts: List[ImportPreviewWorkout] = []
    plans: List[ImportPreviewPlan] = []


class ImportedItem(OutModel):
    kind: Literal["set", "workout", "plan", "zone", "type", "exercise"]
    id: str
    name: str = ""


class ImportResult(OutModel):
    diff: List[ItemDiff] = []
    clashes: List[ItemDiff] = []
    applied: bool = False
    warnings: List[str] = Field([], description="Things the import noticed")
    # share files (WP14)
    file: Optional[ImportFileInfo] = None
    rows: List[ImportRow] = []
    issues: List[ImportIssue] = []
    assumptions: List[ImportAssumption] = []
    preview: Optional[ImportPreview] = None
    blocking: int = Field(0, description="Errors that stop an apply (422 with this same body)")
    error_count: int = 0
    warning_count: int = 0
    items: int = Field(0, description="How many items an apply writes (zones, types, sets, workouts, plans)")
    imported: List[ImportedItem] = Field([], description="The items an apply writes")
    first: Optional[ImportedItem] = Field(None, description="What to open afterwards: the first plan, else workout, else set")
    label: Optional[str] = Field(None, description="The change's label once applied: Import '<name>' (N items)")
    sports_to_enable: List[str] = Field([], description="Sports of the items it writes that aren't enabled in the "
                                                        "profile: apply with enable_sports, or it is refused")


class FileResult(OutModel):
    path: str
    counts: Dict[str, int] = {}


# ----------------------------------------------------------------------------- Garmin sync
class GarminStatus(OutModel):
    tokens_present: bool
    login: Literal["none", "saved", "locked", "off"] = Field(
        "none", description="QoL-23: the open athlete's Garmin login on this PC: none, saved, locked (saved behind a "
                            "password not typed in this run), off (no athlete open: Garmin is off)")
    athlete_id: Optional[str] = None
    athlete_name: Optional[str] = None
    account: Optional[str] = Field(None, description="The Garmin display name saved at the last login (account.json; "
                                                     "no Garmin call)")
    password: bool = Field(False, description="The login is locked with the athlete's own password")
    password_store: bool = Field(True, description="This PC has a password store; without one a password is required")
    recorded_account: Optional[str] = Field(None, description="D-W248: the Garmin account this plan was sent to")
    last_push: Optional[DateTimeStr] = None
    last_push_by_ai: bool = Field(False, description="D-W388: the last push was Claude's (known until the app restarts)")
    last_pull: Optional[DateTimeStr] = None
    pending_changes: int = Field(0, description="QoL-4: entries changed since their last push (no Garmin call)")
    next_on_garmin: Optional[DateStr] = None
    prefix: str
    on_garmin_until: Optional[DateStr] = Field(None, description="WP12: the last session that is on Garmin as it is now")
    backup_first: bool = Field(False, description="WP12: the next Garmin change takes a full account backup first")
    last_activities_read: Optional[DateStr] = Field(
        None, description="QoL-18 (D-W269): the last day whose activities were read completely; null = never read")
    activities_read_due: bool = Field(
        False, description="QoL-18 (D-W269): the start prompt is due: a saved login (locked or not) and the last read "
                           "before today, or never")
    activities_read_from: Optional[DateStr] = Field(
        None, description="QoL-18: the day a read would start from: 3 days before the last read day (a watch may "
                          "sync late), else 28 days ago (the first read asks for a date, this is its default)")
    activities_without_detail: int = Field(0, description="QoL-18: runs in the activity cache without their full detail")


class GarminLogin(ApiModel):
    email: str
    password: str = Field(json_schema_extra={"format": "password"}, description="Used once; never stored")
    mfa_code: Optional[str] = None
    new_password: Optional[str] = Field(None, json_schema_extra={"format": "password"},
                                        description="QoL-23: lock this athlete's saved login with a password of "
                                                    "their own (never stored; required without a password store)")


class GarminUnlock(ApiModel):
    password: str = Field(json_schema_extra={"format": "password"},
                          description="The athlete's Garmin password: kept in memory for this run only")


class GarminUnlockResult(OutModel):
    ok: bool
    message: Optional[str] = None


class GarminLoginResult(OutModel):
    ok: bool
    needs_mfa: bool = False
    rate_limited: bool = Field(False, description="HTTP 429: wait, no automatic retry")
    message: Optional[str] = None


class DryRunRequest(ApiModel):
    action: Literal["push", "prune", "remove"] = "push"
    from_: Optional[DateStr] = Field(None, alias="from", description="Default today")
    to: Optional[DateStr] = Field(None, description="Default all (push) / today + 4 weeks (UI default)")
    future_only: bool = Field(True, description="remove: --future-only")
    only_pending: bool = Field(False, description="QoL-4: limit to entries changed since the last push")


class DryRunRow(OutModel):
    op: Literal["create", "update", "delete", "schedule", "unschedule", "keep", "left_out"] = Field(
        description="left_out: a session this push can't send (also {message, code, params}); nothing is done with it")
    name: str
    date: Optional[DateStr] = None
    entry: Optional[str] = None
    workout_id: Optional[int] = None
    reason: Optional[str] = None
    legs: Optional[List[str]] = Field(None, exclude_if=lambda v: v is None, description="schedule, left_out: of a multisport "
                                      "session (one row), the ids of its legs that are sent; left out: of all its legs")


class SharedWith(OutModel):
    name: str
    known: bool = Field(description="Their workouts are told apart from this plan's, and left alone")
    message: str


class DryRunResult(OutModel):
    dry_run_id: str
    action: Literal["push", "prune", "remove"]
    rows: List[DryRunRow]
    counts: Dict[str, int] = Field(description="Rows per op; plan_only: the sessions in range that stay in the app (no row; "
                                               "left out when there is none), multi_plan_only: the multisport sessions that do")
    backup_first: bool = Field(False, description="WP19a/D-W148: a Garmin backup is taken before the changes run")
    backup_reason: Optional[Literal["first", "daily", "already_today", "off"]] = Field(
        None, description="D-W148: why (first change from this data folder; first of the day) or why not (already "
                          "saved today; switched off). None when nothing changes on Garmin")
    backup_existing: Optional[str] = Field(None, description="already_today: the name of today's backup file")
    lines: List[str] = Field([], description="WP12: the same lines plan.py push/prune/remove --dry-run prints")
    from_: Optional[DateStr] = Field(None, alias="from")
    to: Optional[DateStr] = None
    nothing_to_do: bool = False
    account_mismatch: Optional[Dict[str, str]] = Field(
        None, description="QoL-23 (D-W248): {recorded, current} when the login isn't the Garmin account this plan was "
                          "sent to; the execute is then refused (409 account_mismatch)")
    shared_with: List[SharedWith] = Field([], description="The other athletes on this PC with the same Garmin account")


class ExecuteRequest(ApiModel):
    dry_run_id: str


class ExecuteResult(OutModel):
    done: Dict[str, int]
    errors: List[str] = []
    backup_file: Optional[str] = None
    backup_reason: Optional[str] = None
    backup_existing: Optional[str] = Field(None, description="D-W148: no new backup, today's file is named here")
    stopped: Optional[str] = Field(None, description="WP12: rate_limited / login_required / error: stopped early")


class PullRequest(ApiModel):
    from_: Optional[DateStr] = Field(None, alias="from", description="Default today - 7 days (D-W302)")
    to: Optional[DateStr] = Field(None, description="Default the later of today + 4 weeks and the last date a live "
                                                     "session is on Garmin (D-W302); at most 400 days")


class PullChange(OutModel):
    """WP18a (D-W307): one run moved or removed on Garmin, with its choices and the proposed one. ``edited``, ``added``
    and ``conflict`` stay reserved for WP18b."""
    key: str
    kind: Literal["moved", "removed", "edited", "added", "conflict"]
    entry: Optional[str] = None
    name: Optional[str] = Field(None, description="The session's name, without the Garmin prefix")
    km: Optional[float] = None
    type: Optional[str] = None
    slot: Optional[str] = None
    legs: Optional[List[str]] = Field(None, exclude_if=lambda v: v is None, description="A multisport session (one row): the "
                                      "sessions its move, or its remove, applies to")
    date: Optional[DateStr] = Field(None, description="Where the session is here")
    pushed_date: Optional[DateStr] = Field(None, description="Where Garmin had it after the last push")
    garmin_date: Optional[DateStr] = Field(None, description="Where Garmin has it now (null: removed)")
    garmin_workout_id: Optional[int] = None
    calendar_item_id: Optional[int] = None
    matched_by: Optional[Literal["item", "workout"]] = Field(
        None, description="D-W303: found by its calendar item id, or by its workout (a new item id)")
    workout_deleted: bool = False
    plan: Optional[str] = Field(None, description="The applied plan's name, when the session comes from one")
    choices: List[Literal["move", "keep", "remove"]] = []
    proposed: Literal["move", "keep", "remove"]
    notes: Dict[str, Any] = Field({}, description="ambiguous, catch_up, both_moved, past_target, changed_here, pace_change {from}, joins "
                                                   "[names], activity {state: kept | dropped, date}, final_race, "
                                                   "has_activity, legs_apart (a multisport session whose legs aren't on one date on Garmin)")
    before: Optional[m.CalendarEntry] = None
    after: Optional[m.CalendarEntry] = None


class PullInfo(OutModel):
    """An information row (no action): a past day, a run on Garmin twice, an ALEX item no session links to."""
    key: str
    kind: Literal["moved", "removed", "twice", "garmin_only"]
    entry: Optional[str] = None
    name: Optional[str] = None
    km: Optional[float] = None
    type: Optional[str] = None
    legs: Optional[List[str]] = Field(None, exclude_if=lambda v: v is None)
    date: Optional[DateStr] = None
    pushed_date: Optional[DateStr] = None
    garmin_date: Optional[DateStr] = None
    garmin_workout_id: Optional[int] = None
    calendar_item_id: Optional[int] = None
    matched_by: Optional[str] = None
    workout_deleted: bool = False


class PullInfoLists(OutModel):
    past: List[PullInfo] = []
    twice: List[PullInfo] = []
    garmin_only: List[PullInfo] = []


class PullWeek(OutModel):
    week_start: DateStr
    km: float = Field(description="The week's km now (/api/weeks); the screen adds the chosen rows' changes")


class PullNothingFound(OutModel):
    """Why every removed run is proposed Keep (docs/sync.md#changes-on-garmin)."""
    count: int = Field(description="The linked sessions of the range")
    reason: Literal["nothing_found", "empty_months"] = Field(
        description="nothing_found: not one of their calendar items was found (another account?); empty_months: a "
                    "month read that should hold linked runs came back without any ALEX item")
    months: List[str] = Field([], description="Those months (YYYY-MM)")


class PullResult(OutModel):
    pull_id: str
    from_: DateStr = Field(alias="from")
    to: DateStr
    scanned_from: Optional[DateStr] = Field(None, description="The calendar was read from here (review 1: the months "
                                                              "where the range's sessions were pushed are read too)")
    scanned_to: DateStr = Field(description="The calendar was read to here (whole months to `to` + 31 days)")
    checked_at: DateTimeStr
    changes: List[PullChange]
    info: PullInfoLists = PullInfoLists()
    counts: Dict[str, int] = Field({}, description="moved, removed, past, twice, garmin_only, not_on_garmin")
    nothing_found: Optional[PullNothingFound] = Field(
        None, description="Set when the check can't trust a removal: then every removed run is proposed Keep")
    nothing_to_do: bool = False
    weeks: List[PullWeek] = []


class PullDecision(ApiModel):
    key: str
    action: Optional[Literal["move", "keep", "remove"]] = Field(None, description="One of the row's choices; omitted = "
                                                                                    "the proposed one")
    accept: Optional[bool] = Field(None, description="The stub's contract: false = keep (WP18a, D-W307)")


class PullApplyRequest(ApiModel):
    pull_id: str
    decisions: List[PullDecision] = Field([], description="By key; a row not sent is Keep")


class PullApplyResult(OutModel):
    moved: int
    removed: int
    kept: int
    links: int = Field(description="Sessions whose Garmin link was made true to Garmin (the system change)")
    change_id: Optional[str] = Field(None, description="The undoable change 'Changes from Garmin (...)'; null when only "
                                                       "Keep was chosen")
    backup: Optional[str] = None
    touched: List[str] = []


# ----------------------------------------------------------------------------- Garmin account tools (WP19)
Source = Literal["alex", "other", "garmin_managed"]


class LibraryRow(OutModel):
    """A workout of the Garmin account (the library cache, docs/sync.md#account-backup-delete-and-restore). The date
    fields only see the cache's calendar range."""
    id: int
    name: str
    source: Source
    created: Optional[DateTimeStr] = None
    updated: Optional[DateTimeStr] = None
    scheduled: List[DateStr] = Field([], description="Its calendar dates in the range (a date twice = two items)")
    in_backup: bool = Field(False, description="The id is in a backup file of garmin-backups/ with its steps")
    last_scheduled: Optional[DateStr] = Field(None, description="WP19b: the last calendar date before today")
    next_scheduled: Optional[DateStr] = Field(None, description="WP19b: the first calendar date from today on")
    future_scheduled: int = Field(0, description="WP19b: calendar items from today on")
    past_scheduled: int = Field(0, description="WP19b: calendar items before today")
    linked_sessions: int = Field(0, description="WP19b: sessions of the open plan linked to it (0 without a plan)")


class LibraryPage(OutModel):
    rows: List[LibraryRow]
    total: int = Field(description="Rows matching the filter (all pages)")
    page: int
    page_size: int = Field(200, description="WP19b: rows per page")
    pages: int = Field(1, description="WP19b: pages of the filter")
    cached_total: int = Field(0, description="WP19b: workouts in the cache, unfiltered")
    refreshed_at: Optional[DateTimeStr] = Field(None, description="When the cache was read from Garmin (None: never)")
    calendar_from: Optional[DateStr] = Field(None, description="WP19b: the cache's calendar range")
    calendar_to: Optional[DateStr] = None
    prefix: Optional[str] = Field(None, description="WP19b: the ALEX prefix the sources were tagged with")


class RefreshRequest(ApiModel):
    calendar_from: Optional[DateStr] = Field(None, description="Default today - 1 year")
    calendar_to: Optional[DateStr] = Field(None, description="Default today + 1 year; at most 3 years after the start")


class LibraryRefreshResult(OutModel):
    """WP19b: what the refresh read and wrote to <data folder>/garmin-cache/library.json."""
    workouts: int
    calendar_items: int
    by_source: Dict[str, int]
    refreshed_at: DateTimeStr
    calendar_from: DateStr
    calendar_to: DateStr


class LibraryIdRow(OutModel):
    id: int
    source: Source
    future_scheduled: int = 0
    past_scheduled: int = 0
    linked_sessions: int = 0
    in_backup: bool = False


class LibraryIds(OutModel):
    """WP19b: every id of a filter, across pages ("select all filtered", D-W218)."""
    ids: List[int] = Field(description="The filter's ids; Garmin-managed ones only with include_garmin_managed")
    garmin_managed_ids: List[int] = Field([], description="Garmin-managed ids the filter matched and left out")
    total: int
    rows: List[LibraryIdRow] = Field([], description="Per id, what the selection bar counts")
    refreshed_at: Optional[DateTimeStr] = None
    calendar_from: Optional[DateStr] = None
    calendar_to: Optional[DateStr] = None
    prefix: Optional[str] = None


class LibraryDetail(OutModel):
    """WP19b: one workout's steps for the side panel. The GET never calls Garmin: ``steps`` and ``from`` are
    None when neither the memory nor a backup has them (``POST /api/garmin/library/{id}/read`` reads Garmin)."""
    id: int
    name: str
    source: Source
    sport: Optional[str] = None
    description: Optional[str] = None
    steps: Optional[List[m.NormStep]] = Field(None, description="None: not known without reading Garmin")
    from_: Optional[Literal["garmin", "backup"]] = Field(
        None, alias="from", description="Read from Garmin, or from a backup (no call); None: not known yet")
    backup_file: Optional[str] = None


class GarminBackupRequest(ApiModel):
    scope: Literal["all", "alex", "ids"] = "all"
    ids: Optional[List[int]] = Field(None, max_length=garmin_tools.MAX_IDS,
                                     description="scope ids: the workouts to back up (at most 2000)")
    calendar_from: Optional[DateStr] = Field(None, description="Default today - 1 year (ids: back to their oldest "
                                                               "date the cache knows)")
    calendar_to: Optional[DateStr] = Field(None, description="At most 3 years after calendar_from")
    folder: Optional[str] = Field(None, description="An absolute folder outside the app folder; default "
                                                    "<data folder>/garmin-backups (then kept like the daily ones)")


class GarminBackupResult(FileResult):
    file: str = Field(description="The backup file's name")
    reason: str = "manual"
    scope: Literal["all", "alex", "ids"] = "all"


class BackupFileRow(OutModel):
    file: str
    created: DateTimeStr
    workouts: int
    calendar_items: int
    reason: Optional[Literal["first", "daily", "before delete", "manual"]] = Field(
        None, description="WP19b: why the app took it (first: before the first change; None: an automatic daily "
                          "backup or the command line)")
    scope: Optional[str] = Field(None, description="WP19b: all / alex / ids")
    size: int = 0
    schema_: Optional[int] = Field(None, alias="schema")
    calendar_from: Optional[DateStr] = None
    calendar_to: Optional[DateStr] = None
    unreadable: int = 0
    path: Optional[str] = None


class InspectRequest(ApiModel):
    file: str = Field(description="A file name in <data folder>/garmin-backups, or an absolute path")


class InspectRow(LibraryRow):
    in_account_now: Literal["same_id", "same_content", "same_name", "same_name_unread", "no", "unknown"] = Field(
        "unknown", description="From the cache, no Garmin call: same_id; same_content (same name and steps); "
                               "same_name (steps known and differ); same_name_unread (steps not read: the preview "
                               "compares them); no; unknown (no cache yet)")
    restorable: bool = Field(True, description="False for Garmin-managed rows and rows without steps in the file")


class InspectPage(LibraryPage):
    rows: List[InspectRow]
    file: str
    created: Optional[DateTimeStr] = None
    reason: Optional[str] = None


class RestoreRequest(ApiModel):
    file: str = Field(description="A file name in <data folder>/garmin-backups, or an absolute path")
    ids: List[int] = Field(min_length=1, max_length=garmin_tools.MAX_IDS,
                           description="Always an explicit list (D-W222), at most 2000")
    reschedule: Literal["future", "all", "none"] = "future"


class RestoreRow(DryRunRow):
    """A restore dry run row: ``create`` (upload; ``workout_id`` = its id in the file), ``schedule`` (``date``), or
    ``keep`` with ``reason`` garmin_managed / same_content / not_in_backup / no_detail / already_scheduled."""
    account_id: Optional[int] = Field(None, description="same_content: the account's workout that already has it")
    warning: Optional[Literal["same_name"]] = Field(
        None, description="create: Garmin already has a workout with this name (other steps); the next push would "
                          "pick one of them by name")
    diff: Optional[str] = Field(None, description="same_name: the first step that differs, in words")
    message: Optional[str] = Field(None, description="The warning in words")


class RestoreDryRunResult(DryRunResult):
    action: Literal["restore"] = "restore"
    rows: List[RestoreRow]
    file: str
    reschedule: Literal["future", "all", "none"] = "future"


class RestoreResult(ExecuteResult):
    id_map: Dict[str, int] = Field({}, description="Old id (in the file) -> new Garmin id")
    created: List[int] = []
    not_restored: List[int] = Field([], description="Old ids not uploaded (stopped before them)")


class DeleteDryRunRequest(ApiModel):
    ids: List[int] = Field(max_length=garmin_tools.MAX_IDS,
                           description="Always an explicit list; filters only help build it (with the next, at most "
                                       "2000 ids)")
    include_garmin_managed: List[int] = Field([], max_length=garmin_tools.MAX_IDS,
                                              description="WP19b: Garmin-managed ids ticked one by one; the only "
                                                          "way such a workout is deleted")


class DeleteRow(LibraryRow):
    action: Literal["delete", "skip"]
    reason: Optional[Literal["garmin_managed", "gone"]] = None
    message: Optional[str] = None


class CoveringBackup(OutModel):
    file: str
    created: DateTimeStr


class DeleteDryRunResult(OutModel):
    dry_run_id: str
    rows: List[DeleteRow]
    confirm_phrase: Optional[str] = Field(None, examples=["DELETE 312"], description="Required when more than 10")
    to_delete: int = 0
    skipped: int = 0
    past_scheduled: int = Field(0, description="Calendar items before today that go with the deleted workouts")
    future_scheduled: int = Field(0, description="WP19b: calendar items from today on that go with them")
    linked_sessions: int = Field(0, description="WP19b: sessions of the open plan that will show as not on Garmin")
    garmin_managed: int = Field(0, description="Garmin-managed workouts in the request (deleted or skipped)")
    garmin_managed_deleted: int = 0
    calendar_from: Optional[DateStr] = None
    calendar_to: Optional[DateStr] = None
    lines: List[str] = []
    nothing_to_do: bool = False
    covered_by: Optional[CoveringBackup] = Field(
        None, description="D-W219: the newest full backup that already holds every workout to delete unchanged; the "
                          "before-delete backup is then copied from it unless read_again")


class DeleteExecuteRequest(ApiModel):
    dry_run_id: str
    confirm_phrase: Optional[str] = None
    read_again: bool = Field(False, description="D-W219: read the workouts from Garmin for the before-delete backup "
                                                "even when a full backup already holds them unchanged")


class GarminDeleteResult(ExecuteResult):
    deleted: List[int] = []
    not_deleted: List[int] = Field([], description="Stopped before these (an error or 429)")
    copied_from: Optional[str] = Field(None, description="D-W219: the full backup the before-delete backup was "
                                                         "copied from (no Garmin reads); None when read from Garmin")


# ----------------------------------------------------------------------------- backups, undo, lock
class BackupRow(OutModel):
    name: str
    created: DateTimeStr
    size: int
    reason: Optional[str] = Field(None, examples=["before apply plan", "periodic"])


class ChangeRow(OutModel):
    id: str
    at: DateTimeStr
    label: str
    undone: bool = False
    by: Literal["app", "ai"] = Field("app", description="QoL-22 (D-W276): ai = a batch the AI applied (its label starts "
                                                       "with 'Claude: ')")


class ChangeLog(OutModel):
    changes: List[ChangeRow]
    can_undo: bool
    can_redo: bool
    undo_label: Optional[str] = None
    redo_label: Optional[str] = None


class LastChange(OutModel):
    id: str
    label: str
    by: Literal["app", "ai"]
    at: DateTimeStr
    undone: bool = False
    action: Literal["change", "undo", "redo"] = Field("change", description="Fix pack 2 (R8): the latest write was this "
                                                                           "change, or an undo / redo of it")
    action_by: Literal["app", "ai"] = Field("app", description="Who made that write (the change's author, or who "
                                                               "undid / redid it)")
    event: int = Field(0, description="Counts this session's writes: a window shows each one once")


class UndoResult(OutModel):
    change: ChangeRow
    etag: str
    touched: Dict[str, List[str]] = Field({}, description="collection -> ids changed, for the UI to refresh")


class LastAiPush(OutModel):
    id: str
    at: DateTimeStr
    added: int = Field(description="Calendar entries added on Garmin")
    removed: int = Field(description="Calendar entries taken off")
    deleted: int = Field(0, description="Unused plan workouts deleted")
    complete: bool = Field(True, description="False: it stopped early or a step failed")


class LockStatus(OutModel):
    mine: bool
    read_only: bool
    holder_host: Optional[str] = None
    holder_since: Optional[DateTimeStr] = None
    heartbeat: Optional[DateTimeStr] = None
    stale: bool = False
    changed_on_disk: bool = Field(False, description="The file changed underneath (OneDrive): show the reload banner")
    conflict_copies: List[str] = Field([], description="OneDrive conflict copies found next to workspace.json")
    athlete_id: Optional[str] = Field(None, description="QoL-23: the open athlete; a page loaded with another "
                                                        "one reloads (switched in another window)")
    etag: Optional[str] = Field(None, description="QoL-22: the workspace's etag now, so a window sees a change "
                                                  "the AI made and refreshes quietly")
    last_change: Optional[LastChange] = Field(None, description="QoL-22: the last change of this session (system "
                                                                "changes left out), with who made it")
    last_ai_push: Optional[LastAiPush] = Field(None, description="D-W388: Claude's last push to Garmin since the app "
                                                                 "started, so an open window can say so")


# ============================================================================= setup models (WP4, D-W50)
class AthleteBrief(OutModel):
    id: str
    name: str
    color: str = "blue"


class SetupAthlete(OutModel):
    id: str
    name: str
    color: str = "blue"
    data_folder: str
    exists: bool
    current: bool = False


class MissingAthlete(OutModel):
    id: str
    name: str
    color: str = "blue"
    data_folder: str


class SetupStatus(OutModel):
    """Where first run stands. ``app`` + ``version`` also identify a running instance (``app.py`` single-instance check)."""
    app: str
    version: str
    data_folder: Optional[str] = Field(None, description="The open data folder (or the remembered one that is missing)")
    needs_data_folder: bool = Field(description="No data folder is open: ask for one (POST /api/setup/data-folder)")
    needs_workspace: bool = Field(description="The folder has no workspace.json: create it (examples, a share file or an empty start)")
    has_workspace: bool
    read_only: bool = False
    load_error: Optional[str] = Field(None, description="workspace.json exists but can't be read: restore a backup")
    config_error: Optional[str] = Field(None, description="This PC's config.json (athletes, AI access) can't be read")
    suggested_folder: str
    app_folder: str
    athlete: Optional[AthleteBrief] = Field(None, description="QoL-23: the open athlete (None: no folder open, or a "
                                                              "folder that is no athlete's: Garmin is off)")
    athletes_count: int = Field(0, description="Athletes on this PC (0 = first run: the setup page asks for a name)")
    missing_athlete: Optional[MissingAthlete] = Field(
        None, description="App start: the current athlete's folder isn't there (D-W41): try again, locate it, or open "
                          "another athlete")
    athletes: List[SetupAthlete] = Field([], description="Every athlete on this PC (the setup page's other choices)")


class DataFolderRequest(ApiModel):
    path: str = Field(description="An absolute folder outside the app folder; created when missing")
    create_workspace: bool = Field(False, description="Start an empty workspace when the folder has none")
    workspace_name: Optional[str] = None
    new_folder: bool = Field(False, description="Refused (422) when the folder exists and isn't empty; starts an empty "
                                                "workspace")
    athlete_name: Optional[str] = Field(None, description="QoL-23 first run: the name of the athlete the folder "
                                                          "becomes (empty = \"Me\")")


# ============================================================================ athletes (QoL-23, docs/architecture.md)
AthleteColor = Literal["blue", "green", "orange", "purple", "red", "teal", "pink", "grey"]


class AthleteLock(OutModel):
    state: Literal["none", "free", "ours", "held", "stale"] = Field(
        description="The folder's workspace.lock, read (never taken): ours = open here, held = open on another PC")
    host: Optional[str] = None
    since: Optional[str] = None


class AthleteGarmin(OutModel):
    login: Literal["none", "saved", "locked", "off"]
    password: bool = False
    account: Optional[str] = None


class AthleteRow(OutModel):
    id: str
    name: str
    color: str
    data_folder: str
    exists: bool = Field(description="The folder is there (a OneDrive folder may not be synced yet)")
    has_workspace: bool
    current: bool = Field(description="The athlete open in this app")
    lock: AthleteLock
    garmin: AthleteGarmin


class AthleteListResponse(OutModel):
    current: Optional[str] = None
    athletes: List[AthleteRow]


class AthleteAdd(ApiModel):
    name: str = Field(description="1 to 40 characters, unique on this PC")
    path: str = Field(description="The data folder (absolute)")
    new_folder: bool = Field(False, description="True: a new empty folder (refused when it exists and isn't empty; "
                                                "an empty workspace is started in it). False: a folder that already "
                                                "has a plan (it must exist)")
    workspace_name: Optional[str] = None
    color: Optional[AthleteColor] = None


class AthleteUpdate(ApiModel):
    name: Optional[str] = None
    color: Optional[AthleteColor] = None
    data_folder: Optional[str] = Field(None, description="Locate folder… (a moved folder): refused for the open "
                                                         "athlete (409); it must exist and hold a workspace.json "
                                                         "unless use_anyway")
    use_anyway: bool = Field(False, description="Locate a folder that has no workspace.json anyway")


class AthleteDeleted(OutModel):
    deleted: str
    forgot_login: bool = False


class AthletePassword(ApiModel):
    old: Optional[str] = Field(None, json_schema_extra={"format": "password"})
    new: Optional[str] = Field(None, json_schema_extra={"format": "password"})


class AthletePasswordResult(OutModel):
    ok: bool
    password: bool = Field(description="The login now has a password")
    message: Optional[str] = None


# ============================================================================= context (state + If-Match)
class Ctx:
    """What a handler needs: the app state, the response (headers), the ``If-Match`` value of a write."""

    def __init__(self, state: AppState, response: Response, if_match: Optional[str] = None):
        self.state, self.response, self.if_match = state, response, if_match
        self._pinned: Optional[Store] = None
        self._is_pinned = False

    def pin(self) -> None:
        """Fix pack 2 R2: a handler that reads the workspace, the folder and the login, waits on Garmin and only then
        writes (outside ``write_lock``) takes the open store once; from then on ``store`` refuses (409
        ``athlete: switched``) when an athlete switch opened another one, so one athlete's results never land in
        another's plan."""
        self._pinned, self._is_pinned = self.state.store, True

    @property
    def store(self):
        if self._is_pinned and self.state.store is not self._pinned:
            msg = _m("athletes.switched_while_running",
                     "Another athlete was opened while this ran, so nothing was written to the plan open now. Open the "
                     "first athlete again and repeat it.")
            raise ChangeConflictError(msg, detail={"athlete": "switched"})
        return self.state.require_store()

    def ws(self) -> M.Workspace:
        return self.store.workspace()

    @property
    def today(self) -> dt.date:
        return self.state.today()

    def write(self, label: str, patches: List[Patch], *, backup: Optional[str] = None, origin: str = "user",
              unfreeze: bool = False, actor: str = ACTOR_APP, link: bool = False):
        """One undoable change through ``Store.apply_change`` (lock 423, etag 409, frozen 409, structure and schema
        rules 422); refuses (422, ``ops.check_items``) items of a sport that isn't enabled (D-W354), days whose workout is
        of another sport, block trees nested deeper than their sport allows (D-W36), sessions and plan days without
        their sport's mandatory fields (D-W93, D-W95) or with a size they can't have (D-W357), and broken multisport
        sessions (their other legs follow what the change does to one: ``ops.with_legs``); sets the ``ETag`` and
        ``X-Change-Id`` headers, and ``X-Alex-Warning`` when the ``.ics`` auto-export failed (D-W74). A set block written without params gets the set's current defaults (D-W97). ``unfreeze``: the change is the
        explicit Unfreeze of a day (D-W79); no other write can clear ``frozen``. ``actor``: who asked (QoL-22, D-W276: ``ai``
        for a batch the AI applied), a label in the change log, never a permission. ``link``: the user's own link, unlink or "not done" of a
        session's activity (QoL-18, D-W266): the only user change that writes ``actual``, also on a frozen day; it
        changes nothing else, so the item checks below are skipped."""
        if origin == "user" and not link:
            ws = self.ws()
            patches = ops.with_legs(ws, patches, self.today, self.state.clock(), thaw=unfreeze, rng=self.state.rng)
            patches = ops.with_set_defaults(ws, patches)
            patches = ops.without_unused_sizes(ws, patches)
            patches = ops.with_instance_baselines(ws, patches)
            ops.check_items(ws, patches, self.today)
        res = self.store.apply_change(ChangeOp(label, patches, unfreeze, link), if_match=self.if_match, origin=origin,
                                      backup=backup, actor=actor)
        self.response.headers["ETag"] = res.etag
        if res.change_id:
            self.response.headers["X-Change-Id"] = res.change_id
        self.warn()
        return res

    def warn(self) -> None:
        """``X-Alex-Warning`` when the last ``.ics`` auto-export failed (D-W74): on every write, undo, redo, reload and
        restore."""
        if self.state.export_error:
            self.response.headers.update(messages.header(self.state.export_error))

    def sport(self, value: Optional[str]) -> str:
        """The sport of a new item: the one sent, else the workspace default (D-W66)."""
        return value or ops.default_sport(self.ws())


def get_state(request: Request) -> AppState:
    state: AppState = request.app.state.alex
    state.tick()
    return state


def read_ctx(request: Request, response: Response) -> Ctx:
    return Ctx(get_state(request), response)


def write_ctx(request: Request, response: Response, if_match: IfMatchHeader = None):
    state = get_state(request)
    with state.write_lock:                  # one write request at a time (read, decide, write)
        yield Ctx(state, response, if_match)


Read = Annotated[Ctx, Depends(read_ctx)]
Write = Annotated[Ctx, Depends(write_ctx)]
router = APIRouter()
ID = Annotated[str, Path(description="Stable id")]


def _find(items: Sequence[Any], key: str, value: str, kind: str) -> Any:
    for it in items:
        if getattr(it, key) == value:
            return it
    raise ops.not_found(kind, value)


def _err_text(e: BaseException) -> str:
    """``str(e)``, but the coded message itself when the error carries one (QoL-17: ``str()`` drops the code; a
    KeyError's ``str`` is quoted, so plain errors keep ``str(e)`` exactly)."""
    t = messages.text_of(e)
    return t if isinstance(t, messages.Msg) else str(e)


def _plain(obj: Any) -> Dict[str, Any]:
    return M.to_dict(obj)


def _date_q(value: Optional[str], name: str) -> Optional[dt.date]:
    return ops.parse_date(value, name)


# ----------------------------------------------------------------------------- setup (first run)
def _setup(state: AppState) -> Dict[str, Any]:
    out = state.setup_status()
    out.update(app=APP_NAME, version=__version__, suggested_folder=str(FsPath.home() / "Documents" / "ALEX Planner data"),
               app_folder=str(APP_DIR))
    return out


@router.get("/api/setup", response_model=SetupStatus, tags=["setup (WP4)"],
            summary="First-run status: is a data folder open, does it have a workspace (also identifies the app)")
def get_setup(request: Request):
    return _setup(request.app.state.alex)


def _reveal(folder: FsPath) -> None:
    """Show a folder in the system file manager (a seam the tests replace)."""
    import os
    import subprocess
    import sys
    if sys.platform.startswith("win"):
        os.startfile(str(folder))  # type: ignore[attr-defined]
    else:
        subprocess.Popen(["open" if sys.platform == "darwin" else "xdg-open", str(folder)])


@router.post("/api/setup/open-folder", response_model=SetupStatus, tags=["setup (WP4)"],
             summary="Show the open data folder in the system file manager (Settings, WP6)")
def open_data_folder(request: Request):
    state = request.app.state.alex
    folder = state.require_folder().folder
    _reveal(FsPath(folder))
    return _setup(state)


@router.post("/api/setup/data-folder", response_model=SetupStatus, tags=["setup (WP4)"],
             summary="The setup page (D-W41, QoL-23): choose (or create) a data folder. With no workspace open, "
                     "the folder becomes an athlete (athlete_name, empty = \"Me\"; an athlete who already has it "
                     "opens) and its workspace opens, or an empty one starts with create_workspace or new_folder. With "
                     "a workspace open it switches to the athlete with that folder (its etag in If-Match, 409) or "
                     "answers 409: other folders are added from the athlete menu")
def choose_data_folder(body: DataFolderRequest, request: Request, response: Response, if_match: IfMatchHeader = None):
    state: AppState = request.app.state.alex
    with state.write_lock:
        return _choose_data_folder(state, body, if_match, response)


def _empty_folder_check(path: str, field_: str = "body.path") -> None:
    target = FsPath(path).expanduser()
    if target.is_absolute() and target.exists() and (not target.is_dir() or any(target.iterdir())):
        raise ops.bad_request(_m("setup.folder_not_empty",
                                 "this folder already exists and isn't empty: type the name of a new folder"), field_)


def _choose_data_folder(state: AppState, body: DataFolderRequest, if_match: Optional[str], response: Response):
    lst = state.athletes()
    found = athletes_mod.by_folder(body.path, lst=lst) if body.path.strip() else None
    store = state.store
    if store is not None and store.loaded:
        if found is None:
            msg = _m("setup.use_athlete_menu",
                     "a workspace is open: add another data folder from the athlete menu (Add athlete…), not here")
            raise ops.OpsError(409, msg, [ops.issue("error", "request", None, "body.path", msg)],
                               {"athlete": "use_menu"})
        warning = state.switch(found.id, if_match)
        if warning:
            response.headers.update(messages.header(warning))
        return _setup(state)
    if body.new_folder:
        _empty_folder_check(body.path)
    if found is None:
        name = athletes_mod.unique_name(body.athlete_name or athletes_mod.DEFAULT_NAME, lst)
        athletes_mod.check_name(name, lst)
        athletes_mod.check_folder(body.path, lst, state.cfg_dir)
        try:
            prepare_data_folder(body.path)
        except StoreError as e:
            raise ops.bad_request(e.message, "body.path") from None
        found = athletes_mod.add(name, body.path, cfg_dir=state.cfg_dir, now=state.clock(), rng=state.rng,
                                 make_current=True)
    try:
        if state.athlete is None or state.athlete.id != found.id or state.store is None:
            state.open_athlete(found)
        athletes_mod.set_current(found.id, state.cfg_dir)
    except StoreError as e:
        raise ops.bad_request(e.message, "body.path") from None
    if (body.create_workspace or body.new_folder) and state.store is not None and not state.store.exists():
        name = (body.workspace_name or "").strip() or "My plan"
        state.store.create(M.Workspace(settings=M.Settings(workspace_name=name)))
        state.created()
    return _setup(state)


# ----------------------------------------------------------------------------- athletes (QoL-23)
ATHLETES = ["athletes (QoL-23)"]


def _athlete_list(state: AppState) -> Dict[str, Any]:
    lst = state.athletes()
    return {"current": state.athlete.id if state.athlete is not None else None,
            "athletes": [state.athlete_row(a, lst) for a in lst.athletes]}


@router.get("/api/athletes", response_model=AthleteListResponse, tags=ATHLETES,
            summary="The athletes on this PC with their folder, lock (read, never taken) and Garmin login state")
def list_athletes(request: Request):
    return _athlete_list(request.app.state.alex)


@router.post("/api/athletes", response_model=AthleteRow, tags=ATHLETES,
             summary="Add an athlete: a new empty folder (an empty workspace is started in it) or a folder that "
                     "already has a plan. config.json only, plus the new folder; nothing is opened (open: the switch)")
def add_athlete(body: AthleteAdd, request: Request):
    state: AppState = request.app.state.alex
    with state.write_lock:
        check_config(athletes_mod.cfg_path(state.cfg_dir))          # before the folder is made
        lst = state.athletes()
        athletes_mod.check_name(body.name, lst)
        path = athletes_mod.check_folder(body.path, lst, state.cfg_dir)
        target = FsPath(path)
        if body.new_folder:
            _empty_folder_check(path)
            try:
                folder = prepare_data_folder(target)
            except StoreError as e:
                raise ops.bad_request(e.message, "body.path") from None
            if not (folder / WORKSPACE_FILE).exists():
                name = (body.workspace_name or "").strip() or "My plan"
                Store(folder).create(M.Workspace(settings=M.Settings(workspace_name=name)))
        elif not target.is_dir():
            raise ops.bad_request(_m("athletes.folder_missing_synced",
                                     "this folder isn't there: check the path (a OneDrive folder must be synced first)"),
                                  "body.path")
        a = athletes_mod.add(body.name, path, color=body.color, cfg_dir=state.cfg_dir, now=state.clock(),
                             rng=state.rng)
        return state.athlete_row(a)


@router.put("/api/athletes/{athlete_id}", response_model=AthleteRow, tags=ATHLETES,
            summary="Rename, recolour, or locate a moved folder (not for the open athlete: 409). config.json only")
def update_athlete(athlete_id: str, body: AthleteUpdate, request: Request):
    state: AppState = request.app.state.alex
    with state.write_lock:
        lst = state.athletes()
        a = athletes_mod.require(lst, athlete_id)
        if body.data_folder is not None:
            if state.athlete is not None and state.athlete.id == a.id:
                msg = _m("athletes.open_folder_fixed",
                         "the open athlete's folder can't be changed: switch to another athlete first")
                raise ops.OpsError(409, msg, [ops.issue("error", "request", None, "body.data_folder", msg)],
                                   {"athlete": "open"})
            path = athletes_mod.check_folder(body.data_folder, lst, state.cfg_dir, own_id=a.id)
            if not FsPath(path).is_dir():
                raise ops.bad_request(_m("athletes.folder_missing", "this folder isn't there: check the path"),
                                      "body.data_folder")
            if not (FsPath(path) / WORKSPACE_FILE).is_file() and not body.use_anyway:
                msg = _m("athletes.folder_has_no_plan", "this folder has no plan (no workspace.json): use it anyway?")
                raise ops.OpsError(422, msg, [ops.issue("error", "request", None, "body.data_folder", msg)],
                                   {"athlete": "no_workspace"})
        a = athletes_mod.update(a.id, name=body.name, color=body.color, data_folder=body.data_folder,
                                cfg_dir=state.cfg_dir)
        if state.athlete is not None and state.athlete.id == a.id:
            state.athlete = a
        if state.missing is not None and state.missing.id == a.id:
            state.missing = a
        return state.athlete_row(a)


@router.delete("/api/athletes/{athlete_id}", response_model=AthleteDeleted, tags=ATHLETES,
               summary="Remove from this PC's list (409 for the open athlete). The data folder is never touched; "
                       "forget_login deletes only this athlete's garmin_login.enc, account.json and password store entry, "
                       "and its Google login (revoked at Google first, best effort, as Disconnect)")
def remove_athlete(athlete_id: str, request: Request, forget_login: bool = Query(False)):
    state: AppState = request.app.state.alex
    with state.write_lock:
        a = athletes_mod.require(state.athletes(), athlete_id)
        if state.athlete is not None and state.athlete.id == a.id:
            msg = _m("athletes.open_not_removable", "the open athlete can't be removed: switch to another athlete first")
            raise ops.OpsError(409, msg, [ops.issue("error", "request", None, None, msg)], {"athlete": "open"})
        if forget_login:
            garmin_login.forget(garmin_login.Tokens(athletes_mod.token_folder(state.cfg_dir, a.id), a.id, a.name))
            try:                                    # QoL-21 review m1: the Google login goes too, revoked first
                google_cal.disconnect(state.cfg_dir, a.id)
            except google_cal.GoogleError:
                pass
        athletes_mod.remove(a.id, state.cfg_dir)
        if state.missing is not None and state.missing.id == a.id:
            state.missing = None
        return {"deleted": a.id, "forgot_login": bool(forget_login)}


@router.post("/api/athletes/{athlete_id}/open", response_model=SetupStatus, tags=ATHLETES,
             summary="The switch (D-W243): If-Match of the open workspace (409; a read-only window may switch), "
                     "409 garmin busy, 422 folder_missing (nothing changes), 404. Every in-memory Garmin state is "
                     "forgotten; the old lock released; then the page reloads")
def open_athlete(athlete_id: str, request: Request, response: Response, if_match: IfMatchHeader = None):
    state: AppState = request.app.state.alex
    with state.write_lock:
        warning = state.switch(athlete_id, if_match)
    if warning:
        response.headers.update(messages.header(warning))
    return _setup(state)


@router.post("/api/athletes/{athlete_id}/password", response_model=AthletePasswordResult, tags=ATHLETES,
             summary="Set (new), change (old + new) or remove (old) the password of this athlete's saved Garmin "
                     "login; re-encrypts it. 403 wrong password; 409 no saved login or a Garmin operation running")
def athlete_password(athlete_id: str, body: AthletePassword, request: Request):
    state: AppState = request.app.state.alex
    with state.write_lock:
        lst = state.athletes()
        a = athletes_mod.require(lst, athlete_id)
        tokens = athletes_mod.tokens_for(a, state.cfg_dir, lst)
        if tokens is None or not tokens.encrypted:
            msg = _m("athletes.login_not_kept",
                     "this Garmin login isn't kept by the app (a development token folder): no password to set")
            raise ops.OpsError(409, msg, [ops.issue("error", "request", None, None, msg)], {"garmin": "plain"})
        check_config(athletes_mod.cfg_path(state.cfg_dir))
        res = garmin_sync.change_password(tokens, body.old, body.new)
        athletes_mod.update(a.id, password=res["password"], cfg_dir=state.cfg_dir)
        return res


# ----------------------------------------------------------------------------- workspace, lock, undo
def _workspace_response(c: Ctx) -> WorkspaceResponse:
    store = c.store
    c.response.headers["ETag"] = store.etag
    return WorkspaceResponse(etag=store.etag, read_only=c.state.read_only, workspace=store.workspace())


@router.get("/api/workspace", response_model=WorkspaceResponse, tags=["workspace (WP4)"])
def get_workspace(c: Read):
    return _workspace_response(c)


@router.post("/api/workspace/reload", response_model=WorkspaceResponse, tags=["workspace (WP4)"],
             summary="Reload from disk after 'changed elsewhere' (QoL-3); clears the undo stack")
def reload_workspace(c: Read):
    c.state.require_folder().reload()
    c.state.created()
    c.warn()
    return _workspace_response(c)


def _lock_status(state: AppState) -> LockStatus:
    st = state.lock_status()
    info = st.holder
    store = state.store
    return LockStatus(mine=st.state == "ours", read_only=st.state != "ours",
                      holder_host=(info.host or None) if info else None,
                      holder_since=(info.opened_at or None) if info else None,
                      heartbeat=(info.heartbeat_at or None) if info else None,
                      stale=st.state == "stale",
                      changed_on_disk=bool(store is not None and store.loaded and store.changed_on_disk()),
                      conflict_copies=store.conflict_copies() if store is not None else [],
                      athlete_id=state.athlete.id if state.athlete is not None else None,
                      etag=store.etag if store is not None and store.loaded else None,
                      last_change=_last_change(store), last_ai_push=state.ai_push.last)


def _last_change(store: Optional[Store]) -> Optional[LastChange]:
    """The latest write of this session that isn't a system one (freeze pass, push links): a change, or an undo / redo
    of one (Fix pack 2, R8: an undo adds no row since fix 7, so the newest row isn't always the latest write), with
    who made the change and who made that write."""
    if store is None or not store.loaded:
        return None
    row = store.last_change()
    if row is None:
        return None
    return LastChange(id=row["id"], label=row["label"], by=row.get("actor") or ACTOR_APP, at=row["time"],
                      undone=bool(row.get("undone")), action=row["action"], action_by=row["action_by"],
                      event=row["event"])


@router.get("/api/lock", response_model=LockStatus, tags=["workspace (WP4)"])
def get_lock(c: Read):
    return _lock_status(c.state)


@router.post("/api/lock/take-over", response_model=LockStatus, tags=["workspace (WP4)"],
             summary="Take the lock from another PC (QoL-3); the other instance turns read-only")
def take_over_lock(c: Read):
    c.state.take_over()
    return _lock_status(c.state)


def _change_row(r: Dict[str, Any], undone: Optional[bool] = None) -> ChangeRow:
    return ChangeRow(id=r["id"], at=r["time"], label=r["label"], undone=r["undone"] if undone is None else undone,
                     by=r.get("actor") or ACTOR_APP)


@router.get("/api/changes", response_model=ChangeLog, tags=["undo (WP4)"],
            summary="This session's changes, oldest first, and what Ctrl+Z / Ctrl+Y would do")
def get_changes(c: Read, limit: int = Query(50, ge=1, le=50)):
    store = c.store
    nxt_u, nxt_r = store.next_undo(), store.next_redo()
    return ChangeLog(changes=[_change_row(r) for r in store.changes()[-limit:]], can_undo=store.can_undo(),
                     can_redo=store.can_redo(), undo_label=nxt_u["label"] if nxt_u else None,
                     redo_label=nxt_r["label"] if nxt_r else None)


def _freeze_put_back(c: Ctx, dates_before: Dict[str, str], res: Any) -> List[List[str]]:
    """D-W80: an undo or redo that puts a day on a date that has become past since (a create redone after midnight, a
    drag undone) leaves it frozen at once, like a day created or dragged there (D-W71), as a system change (saved, not
    undoable). Only the days the undo / redo created or moved: a past day the user unfroze stays unfrozen. A day that
    can't be built stays as it is (validation reports it)."""
    ids = {p[1] for p in res.touched if p[0] == "calendar" and len(p) > 1}
    with c.store.hold():                        # as AppState.tick
        ws = c.ws()
        moved = {e.id for e in ws.calendar if e.id in ids and dates_before.get(e.id) != e.date}
        patches = freeze_patches(ws, c.today, c.state.clock(), only=moved) if moved else []
        # Fix pack 2 m9: an undo / redo across midnight can put back a planned pace change dated today or before (the
        # freeze pass of today has run): the fold applies it now, as the freeze pass would have (D-W283)
        folded = fold_patches(ws, c.today) if any(p[0] == "profile" for p in res.touched) else []
        if patches or folded:
            label = "Freeze past days" if patches else "Pace change takes effect"
            c.store.apply_change({"label": label, "patches": patches + folded}, origin="system")
    return [p["path"] for p in patches + folded]


def _undo_result(c: Ctx, row: Dict[str, Any], res: Any, undone: bool, frozen: Sequence[List[str]] = ()) -> UndoResult:
    touched: Dict[str, List[str]] = {}
    for path in list(res.touched) + list(frozen):
        touched.setdefault(path[0], [])
        if len(path) > 1 and path[1] not in touched[path[0]]:
            touched[path[0]].append(path[1])
    etag = c.store.etag                                  # after the freeze, when there was one
    c.response.headers["ETag"] = etag
    if res.change_id:
        c.response.headers["X-Change-Id"] = res.change_id
    c.warn()
    return UndoResult(change=_change_row(row, undone), etag=etag, touched=touched)


@router.post("/api/undo", response_model=UndoResult, tags=["undo (WP4)"],
             summary="Undo the last change (Ctrl+Z). QoL-22: an AI client (X-Alex-Client) may only undo a change the AI "
                     "made (409 detail.undo = not_ai otherwise), and never one that would write a day before today "
                     "(409 detail.undo = past, as a batch would refuse)")
def undo(c: Write, request: Request):
    store = c.store
    row = store.next_undo()
    is_ai = bool(ai_access.client_of(request.headers))
    if is_ai and row is not None and row.get("actor") != ACTOR_AI:
        msg = f"the last change is the user's ('{row['label']}'): undo it in the app"
        raise ops.OpsError(409, msg, [ops.issue("error", "request", None, None, msg)], {"undo": "not_ai"})
    op = store.next_undo_op() if is_ai else None
    past = batch.past_days(c.ws(), op.patches, c.today) if op is not None else []
    if past:                    # Fix pack 2 (m6): after midnight, an AI undo would write a day before today
        msg = (f"undoing '{row['label']}' would change a day before today ({', '.join(past)}): past days are frozen, so "
               "it isn't undone; the user can undo it in the app")
        raise ops.OpsError(409, msg, [ops.issue("error", "request", None, "date", msg)], {"undo": "past", "days": past})
    dates = {e.id: e.date for e in c.ws().calendar}
    res = store.undo(if_match=c.if_match, actor=ACTOR_AI if is_ai else ACTOR_APP)
    return _undo_result(c, row, res, True, _freeze_put_back(c, dates, res))


@router.post("/api/redo", response_model=UndoResult, tags=["undo (WP4)"])
def redo(c: Write):
    store = c.store
    row = store.next_redo()
    dates = {e.id: e.date for e in c.ws().calendar}
    res = store.redo(if_match=c.if_match)
    return _undo_result(c, row, res, False, _freeze_put_back(c, dates, res))


# ----------------------------------------------------------------------------- profile, settings
@router.get("/api/profile", response_model=m.Profile, tags=["profile (WP4/WP6)"])
def get_profile(c: Read):
    return c.ws().profile


@router.put("/api/profile", response_model=m.Profile, tags=["profile (WP4/WP6)"],
            summary="Save the profile; QoL-16: with its pace history (planned changes today or later, one per date; "
                    "'applied' is the server's; history left out = kept as stored). WP17: `sports` = the enabled "
                    "sports in display order (left out = kept); a sport's own part (`bike`) left out = kept, {} = "
                    "cleared; enabling one the first time adds its default zones and types in the same change, named in "
                    "`lang`; disabling one with sessions from today on is a 409 (detail {sport, sessions})")
def put_profile(body: m.Profile, c: Write, lang: Literal["en", "fr"] = "en"):
    with c.store.hold():                      # no pace change takes effect between the read and the write
        ws = c.ws()
        seen = c.store.profile_seen(c.if_match)
        if seen is not None:                  # ... and one that did since the window read the profile stays
            body = ops.profile_rebased(body, seen, ws.profile)
        prof = ops.profile_for_write(ws, body, c.today)
        c.write(_profile_label(ws.profile, prof),
                [Patch(("profile",), None, _plain(prof))] + ops.sport_defaults(ws, enabled_keys(prof), lang))
        return c.ws().profile


def _profile_label(old: M.Profile, new: M.Profile) -> str:
    """The change log's label: the one sport it enables or disables (WP17), what it does to the pace history (QoL-16),
    else "Edit profile"."""
    was, now = enabled_keys(old), enabled_keys(new)
    switched = [("Enable", k) for k in now if k not in was] + [("Disable", k) for k in was if k not in now]
    if len(switched) == 1:
        return f"{switched[0][0]} {ops.sport_label(switched[0][1])}"
    before = {h.from_: M.to_dict(h) for h in old.history or []}
    after = {h.from_: M.to_dict(h) for h in new.history or []}
    added = sorted(set(after) - set(before))
    gone = sorted(set(before) - set(after))
    edited = sorted(k for k in set(after) & set(before) if after[k] != before[k])
    a, b = dict(M.to_dict(old)), dict(M.to_dict(new))
    a.pop("history", None)
    b.pop("history", None)
    if a != b or len(added) + len(gone) + len(edited) != 1:
        return "Edit profile"
    day = (added + gone + edited)[0]
    paces = all(is_pace_change(h) for p in (old, new) for h in p.history or [] if h.from_ == day)
    what = "pace change" if paces else "new values"
    return f"{'Add' if added else 'Delete' if gone else 'Edit'} {what} from {day}"


@router.post("/api/profile/estimate", response_model=EstimateResponse, tags=["profile (WP4/WP6)"])
def estimate_profile(body: EstimateRequest, c: Read):
    """Suggested paces from race results (the sport module's ``estimate_profile``); nothing is applied."""
    sport = _sport_module(c.sport(body.sport))
    rows = [{"distance_km": r.distance_km, "time": r.time, "date": r.date} for r in body.race_results]
    best = sport.best_race(rows)
    if best is None:
        raise ops.bad_request(_m("profile.estimate_needs_race",
                                 "give at least one race with a distance above 0 and a time that fits it (m:ss or h:mm:ss)"),
                              "body.race_results")
    return EstimateResponse(suggestions=sport.estimate_profile(rows), formula=sport.estimate_formula(),
                            based_on=m.RaceResult(distance_km=best["distance_km"], time=best["time"], date=best.get("date")))


@router.post("/api/profile/pace-methods", response_model=PaceMethodsResponse, tags=["profile (WP4/WP6)"],
             summary="WP6b: the profile paces by each method, side by side (D-W167); never calls Garmin, applies nothing")
def pace_methods(body: PaceMethodsRequest, c: Read):
    sport = _sport_module(c.sport(body.sport))
    races = body.race_results if body.race_results is not None else sport.race_results(c.ws().profile)
    rows = [{"distance_km": r.distance_km, "time": r.time, "date": r.date} for r in races]
    garmin = body.garmin.model_dump() if body.garmin is not None else None
    return PaceMethodsResponse(methods=sport.pace_methods(rows, garmin))


@router.get("/api/settings", response_model=m.Settings, tags=["settings (WP4/WP6)"])
def get_settings(c: Read):
    return c.ws().settings


@router.put("/api/settings", response_model=m.Settings, tags=["settings (WP4/WP6)"],
            summary="Save settings; also how the .ics auto-export is switched on or off (ics_auto_export, D-W05)")
def put_settings(body: m.Settings, c: Write):
    if body.garmin_backup_first is True:           # the defaults are left out of the file (D-W148, D-W149)
        body.garmin_backup_first = None
    if body.garmin_cleanup is False:
        body.garmin_cleanup = None
    if body.garmin_cleanup_grace_days == garmin_sync.DEFAULT_GRACE_DAYS:
        body.garmin_cleanup_grace_days = None
    if body.rest_between_sets == "lap":            # the default (until the lap button): left out too
        body.rest_between_sets = None
    if body.event_times is not None and not any(_plain(body.event_times).values()):
        body.event_times = None                    # QoL-21: no time at all = the key left out (every event all-day)
    body.new_workout = copy.deepcopy(c.ws().settings.new_workout)   # QoL-20 (D-W288): only /api/workout-template writes it
    c.write("Edit settings", [Patch(("settings",), None, _plain(body))])
    return c.ws().settings


class UnitsSwitchRequest(ApiModel):
    units: Literal["metric", "imperial"]
    apply: bool = Field(False, description="false: the preview only; true: switch (one undoable change)")
    round_fills: bool = Field(True, description="Set fill rounding, fill minimum and progression stage to round values "
                                                "in the new unit (0.5 / 1.5 / 3 km <-> 0.25 / 1 / 2 mi)")
    rewrite_patterns: bool = Field(True, description="Rewrite the name patterns ending in ' · {km} km' to ' · {dist}'")


class UnitsSwitchResult(OutModel):
    units: str
    current: str = Field(description="The workspace's units before the switch")
    future_days: int = Field(description="Future sessions whose Garmin workout changes (name or text): sent at the next push")
    on_garmin: int = Field(description="Of those, the ones already on Garmin")
    patterns: List[Dict[str, Any]] = Field([], description="Name patterns ending in ' · {km} km' ({id, name, before, after})")
    fills: Dict[str, List[float]] = Field({}, description="Fill settings that change: field -> [before km, after km]")
    applied: bool = False


@router.post("/api/settings/units", response_model=UnitsSwitchResult, tags=["settings (WP4/WP6)"],
             summary="QoL-15 (D-W258): switch between km and miles: a preview, then one undoable change")
def switch_units(body: UnitsSwitchRequest, c: Write):
    from alex import units_switch
    ws = c.ws()
    if body.apply and body.units == ws.settings.units:
        raise ops.bad_request(_m("settings.units_already", "the workspace is already in {units} units",
                                 units=body.units), "body.units")
    preview, ws2, rewritten = units_switch.switch(ws, body.units, body.round_fills, body.rewrite_patterns)
    if body.apply:
        label = "Switch units to miles" if body.units == "imperial" else "Switch units to kilometres"
        c.write(label, [Patch(("settings",), None, M.to_dict(ws2.settings))]
                + [Patch(("workouts", w.id), None, M.to_dict(w)) for w in rewritten])
    return UnitsSwitchResult(**preview, applied=body.apply)


# ----------------------------------------------------------------------------- zones, types, strength phases
def _zone_row(ws: M.Workspace, key: str) -> Dict[str, Any]:
    z = _find(ws.zones, "key", key, "zone")
    row = zone_row(z, ws.profile, ws.settings)
    row["where_used"] = ops.where_used(ws, "zone", key).as_where_used()
    return row


@router.get("/api/zones", response_model=List[ZoneRow], tags=["zones (WP4/WP6)"],
            summary="Zones in display order: by intensity, slowest -> fastest (alex.profile.zone_order, D-W49); the "
                    "file keeps them sorted by key (D-W38)")
def list_zones(c: Read, date: Annotated[Optional[str], Query(
        description="QoL-16: resolve the zones with the profile of this date (YYYY-MM-DD: today's values with the "
                    "planned pace changes dated on or before it); default today's profile")] = None):
    ws = c.ws()
    if date:
        try:
            dt.date.fromisoformat(date)
        except ValueError:
            raise ops.bad_request(_m("zones.bad_date", "date must be YYYY-MM-DD"), "date") from None
        ws = dataclasses.replace(ws, profile=profile_on(ws.profile, date))
    rows = zone_rows(ws)
    for r in rows:
        r["where_used"] = ops.where_used(ws, "zone", r["zone"]["key"]).as_where_used()
    return rows


@router.post("/api/zones", response_model=ZoneRow, status_code=201, tags=["zones (WP4/WP6)"])
def create_zone(body: m.Zone, c: Write):
    ws = c.ws()
    t = copy.deepcopy(body)
    t.sport = c.sport(t.sport)
    used = [x.key for x in ws.zones]
    if not t.key:
        t.key = ops.slug_key(t.name, used)
    if t.key == "none":
        raise ops.bad_request(_m("zones.key_none_reserved", "the key 'none' is reserved (it means: no target)"),
                              "body.key")
    ops.check_new_id(t.key, used, "zone key", "key")
    c.write(f"Create zone '{t.name or t.key}'", [Patch(("zones", t.key), None, _plain(t))])
    return _zone_row(c.ws(), t.key)


@router.post("/api/zones/preview", response_model=ZoneRow, tags=["zones (WP4/WP6)"],
             summary="A zone draft resolved against the current profile; nothing is saved (WP6 live strip)")
def preview_zone(body: m.Zone, c: Read):
    ws = c.ws()
    z = copy.deepcopy(body)
    z.sport = c.sport(z.sport)
    z.key = z.key or "draft"
    try:
        row = zone_row(z, ws.profile, ws.settings)
    except Exception as e:           # an unresolvable draft shows a message, never a 500
        raise ops.bad_request(_m("zones.cannot_resolve", "can't resolve this zone yet ({type}: {text})",
                                 type=type(e).__name__, text=_err_text(e)), "body")
    return row


@router.get("/api/zones/{key}", response_model=ZoneRow, tags=["zones (WP4/WP6)"])
def get_zone(key: ID, c: Read):
    return _zone_row(c.ws(), key)


@router.put("/api/zones/{key}", response_model=ZoneRow, tags=["zones (WP4/WP6)"])
def put_zone(key: ID, body: m.Zone, c: Write):
    ws = c.ws()
    _find(ws.zones, "key", key, "zone")
    if body.key not in ("", key):
        raise ops.bad_request(_m("zones.key_fixed", "the zone key can't change ('{sent}' vs '{key}'): keys are stable",
                                 sent=body.key, key=key), "body.key")
    t = copy.deepcopy(body)
    t.key = key
    c.write(f"Edit zone '{t.name or key}'", [Patch(("zones", key), None, _plain(t))])
    return _zone_row(c.ws(), key)


@router.delete("/api/zones/{key}", response_model=DeleteResult, tags=["zones (WP4/WP6)"],
               summary="Delete a zone (409 with detail.where_used while in use)")
def delete_zone(key: ID, c: Write):
    ws = c.ws()
    t = _find(ws.zones, "key", key, "zone")
    ops.check_deletable(ws, "zone", key)
    c.write(f"Delete zone '{t.name or key}'", [Patch(("zones", key), None, None)])
    return DeleteResult(deleted=key)


@router.get("/api/types", response_model=List[m.WorkoutType], tags=["types (WP4)"],
            summary="Workout types in display order: by the intensity of their workouts' main sets, else their default "
                    "zone; a speed type right after the type naming it (alex.profile.type_order, D-W49)")
def get_types(c: Read):
    ws = c.ws()
    by_key = {t.key: t for t in ws.types}
    return [by_key[k] for k in type_order(ws)]


def _replace_list(c: Ctx, collection: str, key_field: str, new: List[Any], label: str) -> List[Patch]:
    """Patches turning a collection into ``new`` (by key): creates, updates, deletes. Refuses duplicate keys."""
    old = {getattr(x, key_field): x for x in getattr(c.ws(), collection)}
    keys = [getattr(x, key_field) for x in new]
    dup = sorted(k for k, n in Counter(keys).items() if n > 1)
    if dup or "" in keys:
        why = (_m("types.duplicate_keys", "every item needs its own {field} ({keys} twice)", field=key_field,
                  keys=", ".join(dup)) if dup else _m("types.key_required", "every item needs its own {field}",
                                                      field=key_field))
        raise ops.bad_request(why, f"body.{key_field}")
    patches = [Patch((collection, k), None, _plain(x)) for k, x in zip(keys, new) if k not in old or _plain(old[k]) != _plain(x)]
    patches += [Patch((collection, k), None, None) for k in old if k not in keys]
    return patches


@router.put("/api/types", response_model=List[m.WorkoutType], tags=["types (WP4)"],
            summary="Replace the type list. Types are referenced by key (D-W07), so a rename rewrites nothing; "
                    "removing a type still in use answers 409 with detail.where_used")
def put_types(body: List[m.WorkoutType], c: Write):
    ws = c.ws()
    patches = _replace_list(c, "types", "key", body, "types")
    removed = {p.path[1] for p in patches if p.after is None}
    workouts = sorted(w.id for w in ws.workouts if w.type in removed)
    types = sorted(t.key for t in body if t.speed_type in removed)
    if workouts or types:
        refs = ops.Refs(workouts=workouts, types=types)
        refs.entries = [e for e in ws.calendar if e.workout in set(workouts)]
        msg = _m("types.still_in_use", "type(s) {keys} still in use", keys=", ".join(sorted(removed)))
        raise ops.OpsError(409, msg, [ops.issue("error", "type", k, None, msg) for k in sorted(removed)],
                           {"where_used": refs.as_where_used()})
    c.write("Edit workout types", patches)
    by_key = {t.key: t for t in c.ws().types}
    return [by_key[k] for k in type_order(c.ws())]


@router.get("/api/strength-phases", response_model=List[m.StrengthPhase], tags=["types (WP4)"])
def get_strength_phases(c: Read):
    return c.ws().strength_phases


@router.put("/api/strength-phases", response_model=List[m.StrengthPhase], tags=["types (WP4)"])
def put_strength_phases(body: List[m.StrengthPhase], c: Write):
    c.write("Edit strength phases", _replace_list(c, "strength_phases", "key", body, "strength phases"))
    return c.ws().strength_phases


# WP17 M3b (data-model.md#sessions-days-and-weeks): "+ strength" becomes a session of a strength workout
class ConversionPreview(ApiModel):
    available: bool = Field(description="False: no enabled sport has workouts that can take a phase's place")
    sports: List[str] = Field([], description="The enabled sports whose workouts can")
    workouts: List[Dict[str, Any]] = Field(description="The workouts to choose from: {id, name}")
    phases: List[Dict[str, Any]] = Field(
        description="The phase keys in use: the phase's own fields (key, phase, when, how_often, exercises, notes) and "
                    "{sessions, plan_days}, how many have it")
    sessions: List[Dict[str, Any]] = Field(
        description="The unfrozen sessions from today on with a phase, by date: {id, date, slot, key, name}")
    plans: List[Dict[str, Any]] = Field(
        description="The plans with one: {id, name, archived, applied, days: [{id, week, weekday, key, name}]}")


class ConversionRequest(ApiModel):
    workouts: Dict[str, Optional[str]] = Field(description="Phase key -> workout id; null or left out: stays a text")
    plans: List[str] = Field([], description="The plans whose days are converted too")


class ConversionResult(ApiModel):
    sessions: int = Field(description="Sessions added, one after each converted day's session")
    plans: List[str] = Field(description="The ids of the plans changed")
    plan_days: int = Field(description="Plan days added")


@router.get("/api/strength-phases/conversion", response_model=ConversionPreview, tags=["types (WP4)"],
            summary="What a conversion of the strength phases into sessions would touch. Changes nothing")
def strength_conversion(c: Read):
    return phases.preview(c.ws(), c.today)


@router.post("/api/strength-phases/convert", response_model=ConversionResult, tags=["types (WP4)"],
             summary="ONE undoable change: each session from today on with a chosen phase loses it and gets a session of "
                     "the chosen workout after it; so do the days of the given plans. Past sessions and the phases stay. "
                     "422 when there is nothing to convert")
def convert_strength_phases(body: ConversionRequest, c: Write):
    patches, out = phases.convert(c.ws(), body.workouts, body.plans, c.today, c.state.rng)
    c.write("Turn strength notes into sessions", patches)
    return out


@router.get("/api/where-used", response_model=WhereUsed, tags=["impact (WP4)"], summary="QoL-6 where-used")
def where_used(c: Read, kind: Literal["set", "workout", "zone", "plan", "type", "strength", "exercise"], id: str):
    return ops.where_used(c.ws(), kind, id).as_where_used()


@router.post("/api/impact", response_model=ImpactResponse, tags=["impact (WP4)"],
             summary="QoL-6 impact preview of an edit before saving it")
def impact(body: ImpactRequest, c: Read):
    ws, after = c.ws(), body.after
    if body.kind == "workout" and "new_exercises" in after:          # WP17: a workout that brings exercises
        after = dict(after)
        try:
            new = [m.from_dict(m.Exercise, x, "$.after.new_exercises") for x in after.pop("new_exercises") or []]
        except (TypeError, ValueError) as e:
            raise ops.bad_request(messages.text_of(e), "body.after") from None
        ws = ops.with_exercises(ws, new, after.get("sport") or ops.default_sport(ws))
    return ops.impact(ws, body.kind, body.id, after, today=c.state.today())


# ----------------------------------------------------------------------------- sets, workouts, plans (libraries)
def _create_library(c: Ctx, kind: str, collection: str, body: Any, label: str) -> Any:
    patches, obj, text = ops.create_library(c.ws(), kind, body, c.sport(body.sport), c.state.rng)     # QoL-22 B1
    c.write(text, patches)
    return _find(getattr(c.ws(), collection), "id", obj.id, kind)


def _put_library(c: Ctx, kind: str, collection: str, id_: str, body: Any, label: str) -> Any:
    """A workout edit carries the sessions' own changes in the same change (WP8, D-W98): ``ops.put_library``."""
    patches, obj, text = ops.put_library(c.ws(), kind, id_, body, c.state.rng)
    c.write(text, patches)
    return _find(getattr(c.ws(), collection), "id", id_, kind)


def _delete_library(c: Ctx, kind: str, collection: str, id_: str, label: str) -> DeleteResult:
    patches, text = ops.delete_library(c.ws(), kind, id_)
    c.write(text, patches)
    return DeleteResult(deleted=id_)


def _sport_module(key: str):
    from alex.sports import get_sport
    try:
        return get_sport(key)
    except KeyError:
        raise ops.not_found("sport", key) from None


@router.get("/api/sports", response_model=SportsResponse, tags=["sports (WP16)"],
            summary="WP17: every installed sport with its vocabulary, and which ones the athlete uses (profile.sports)")
def list_sports(c: Read):
    from alex.sports import installed_sports
    enabled = enabled_keys(c.ws().profile)
    keys = enabled + [sp.key for sp in installed_sports() if sp.key not in enabled]
    return SportsResponse(sports=[_sport_info(_sport_module(k)) for k in keys], enabled=enabled,
                          default=ops.default_sport(c.ws()))


@router.get("/api/sports/{sport}", response_model=SportInfo, tags=["sports (WP16)"])
def get_sport_info(sport: Annotated[str, Path(max_length=40)]):
    """The vocabulary of one sport module (step types, end kinds, set kinds, recovery params, units, session size,
    repeat depth, own block kinds), read-only, so the screens don't hard-code it. 404 for a sport without a module."""
    return _sport_info(_sport_module(sport))


def _sport_info(sp: Any) -> SportInfo:
    return SportInfo(sport=sp.key, units=list(sp.units()), set_kinds=list(sp.set_kinds()), speed_kinds=list(sp.speed_kinds()),
                     step_types=list(sp.step_types()), steps_without_zone=list(sp.steps_without_zone()),
                     end_kinds=list(sp.end_kinds()), recovery_params=sp.recovery_params(),
                     closing_step_type=sp.closing_step_type(), target_kinds=list(sp.target_kinds()),
                     profile_pace_keys=list(sp.profile_pace_keys()), label=sp.label(), size_kinds=list(sp.size_kinds()),
                     session_fields=list(sp.session_fields()), fill=sp.fill_use(), halfway=sp.halfway_split(),
                     max_repeat_depth=sp.max_repeat_depth(),
                     block_kinds={k: list(v) for k, v in sp.block_kinds().items()}, zone_modes=list(sp.zone_modes()),
                     tools=sp.fitness_tools() is not None, exercises=sp.uses_exercises(),
                     measures_distance=sp.measures_distance(), can_be_leg=sp.can_be_leg())


class ReadLinesRequest(ApiModel):
    text: str = Field(max_length=10000)
    pool: Optional[m.Pool] = Field(None, description="The workout's own pool (left out: the profile's)")
    lang: Literal["en", "fr"] = "en"


class ReadLineRow(OutModel):
    text: str = Field(description="The line as typed")
    read: bool = Field(description="false: not read (or not all of it): `messages` says why and `blocks` is empty")
    blocks: List[m.Block] = Field([], description="What it gives, without ids. [] on a line that is read: it only says what "
                                                  "the lines below are (\"Main set:\")")
    messages: List[str] = []
    messages_codes: Optional[List[Optional[Dict[str, Any]]]] = Field(None, description="{code, params} of each message")
    zone: Optional[m.Zone] = Field(None, description="A zone the athlete could add for the line to be read")


class ReadLinesResponse(OutModel):
    lines: List[ReadLineRow]


@router.post("/api/sports/{sport}/read-lines", response_model=ReadLinesResponse, tags=["sports (WP16)"],
             summary="Read typed or pasted text into lines of the sport's own (SportModule.read_lines). Nothing is saved; "
                     "404 for a sport whose lines aren't typed")
def read_lines(sport: Annotated[str, Path(max_length=40)], body: ReadLinesRequest, c: Read):
    rows = _sport_module(sport).read_lines(body.text, c.ws(), body.pool, body.lang)
    if rows is None:
        msg = _m("sports.no_typed_lines", "this sport's workouts aren't typed as lines")
        raise ops.OpsError(404, msg, [ops.issue("error", "request", None, "sport", msg)])
    return ReadLinesResponse(lines=[ReadLineRow(**{**r, "messages_codes": messages.codes(r.get("messages") or [])})
                                    for r in rows])


class FromTestRequest(ApiModel):
    times: List[str] = Field(max_length=4, description="The times of the test, m:ss, in the sport's own order (swim: the "
                                                       "400, then the 200, in the unit of the profile's pool)")
    pool: Optional[m.Pool] = Field(None, description="The pool being typed in the profile (left out: the saved one)")


class FromTestResponse(OutModel):
    path: str = Field(description="The profile's path the value is for (\"swim.css\")")
    value: str = Field(description="The value as the profile stores it")
    shown: str = Field(description="The value per 100 of `unit`")
    unit: str
    method: str = Field(description="The word for `profile.sources[path].method`")


@router.post("/api/sports/{sport}/from-test", response_model=FromTestResponse, tags=["sports (WP16)"],
             summary="A profile value worked out from the times of a test (SportModule.from_test). Nothing is saved; 404 for a "
                     "sport without one, 422 with the reason when the times can't be")
def from_test(sport: Annotated[str, Path(max_length=40)], body: FromTestRequest, c: Read):
    try:
        got = _sport_module(sport).from_test(body.times, c.ws().profile, body.pool)
    except ValueError as e:
        msg = messages.text_of(e)
        raise ops.OpsError(422, msg, [ops.issue("error", "request", None, "times", msg)])
    if got is None:
        msg = _m("sports.no_test", "this sport has no test to work a value out from")
        raise ops.OpsError(404, msg, [ops.issue("error", "request", None, "sport", msg)])
    return FromTestResponse(**got)


@router.get("/api/sets", response_model=List[m.Set], tags=["sets (WP4/WP7)"])
def list_sets(c: Read, sport: Optional[str] = None, kind: Optional[str] = None):
    return [s for s in c.ws().sets if (sport is None or s.sport == sport) and (kind is None or s.kind == kind)]


@router.post("/api/sets", response_model=m.Set, status_code=201, tags=["sets (WP4/WP7)"])
def create_set(body: m.Set, c: Write):
    return _create_library(c, "set", "sets", body, "set")


@router.get("/api/sets/{id}", response_model=m.Set, tags=["sets (WP4/WP7)"])
def get_set(id: ID, c: Read):
    return _find(c.ws().sets, "id", id, "set")


@router.put("/api/sets/{id}", response_model=m.Set, tags=["sets (WP4/WP7)"])
def put_set(id: ID, body: m.Set, c: Write):
    return _put_library(c, "set", "sets", id, body, "set")


@router.delete("/api/sets/{id}", response_model=DeleteResult, tags=["sets (WP4/WP7)"],
               summary="Delete a set (409 with detail.where_used while in use)")
def delete_set(id: ID, c: Write):
    return _delete_library(c, "set", "sets", id, "set")


@dataclasses.dataclass
class WorkoutWrite(m.Workout):
    """A workout as it is saved or checked: with the exercises it brings (WP17 M2b), which its blocks name by a
    placeholder id ("new:1")."""
    new_exercises: List[m.Exercise] = dataclasses.field(default_factory=list)


def _workout_of(body: WorkoutWrite, blocks: Optional[List[m.Block]] = None) -> m.Workout:
    """The workout itself, as the file holds it."""
    keys = {f.name: getattr(body, f.name) for f in dataclasses.fields(m.Workout)}
    if blocks is not None:
        keys["blocks"] = blocks
    return m.Workout(**keys)


@router.get("/api/workouts", response_model=List[m.Workout], tags=["workouts (WP4/WP8)"])
def list_workouts(c: Read, sport: Optional[str] = None, type: Optional[str] = None, q: Optional[str] = None):
    needle = (q or "").strip().lower()
    return [w for w in c.ws().workouts if (sport is None or w.sport == sport) and (type is None or w.type == type)
            and (not needle or needle in w.name.lower() or needle in (w.description or "").lower())]


@router.post("/api/preview/workout/check", response_model=IssuesResponse, tags=["workouts (WP4/WP8)"],
             summary="The issues of an unsaved workout definition (structure, sets, zones, types), whatever the distance; "
                     "the builder asks before saving and shows them at the fields (WP8)")
def check_workout(body: WorkoutWrite, c: Read):
    ws = ops.with_exercises(c.ws(), body.new_exercises, c.sport(body.sport))
    issues = ops.validate_workout(ws, _workout_of(body))
    return IssuesResponse(issues=issues, errors=sum(1 for i in issues if i.severity == "error"),
                          warnings=sum(1 for i in issues if i.severity == "warning"))


@router.post("/api/workouts", response_model=m.Workout, status_code=201, tags=["workouts (WP4/WP8)"])
def create_workout(body: WorkoutWrite, c: Write):
    ws = c.ws()
    sport = c.sport(body.sport)
    patches, blocks = ops.create_with_exercises(ws, body.new_exercises, sport, body.blocks)
    more, obj, text = ops.create_library(ws, "workout", _workout_of(body, blocks), sport, c.state.rng)
    c.write(text, patches + more)
    return _find(c.ws().workouts, "id", obj.id, "workout")


@router.get("/api/workouts/{id}", response_model=m.Workout, tags=["workouts (WP4/WP8)"])
def get_workout(id: ID, c: Read):
    return _find(c.ws().workouts, "id", id, "workout")


@router.put("/api/workouts/{id}", response_model=m.Workout, tags=["workouts (WP4/WP8)"])
def put_workout(id: ID, body: WorkoutWrite, c: Write):
    """A session's own change survives a library edit that removes its block (D-W98): it becomes a block added to that
    session only, in the same undoable change (``ops.carry_removed_blocks``; the impact preview lists them).
    ``new_exercises`` are added to *My exercises* in that change too (WP17)."""
    ws = c.ws()
    old = _find(ws.workouts, "id", id, "workout")
    patches, blocks = ops.create_with_exercises(ws, body.new_exercises, body.sport or old.sport, body.blocks)
    more, _, text = ops.put_library(ws, "workout", id, _workout_of(body, blocks), c.state.rng)
    c.write(text, patches + more)
    return _find(c.ws().workouts, "id", id, "workout")


@router.delete("/api/workouts/{id}", response_model=DeleteResult, tags=["workouts (WP4/WP8)"],
               summary="Delete a workout (409 with detail.where_used while a plan or a day that can still change uses it)")
def delete_workout(id: ID, c: Write):
    return _delete_library(c, "workout", "workouts", id, "workout")


# ----------------------------------------------------------------------------- My exercises (WP17 M2a)
class ExerciseRow(OutModel):
    """One of *My exercises* (every key, null when the file leaves it out)."""
    id: str
    name: str
    sport: str
    garmin: Optional[m.GarminExercise] = Field(None, description="null = not matched with Garmin's list")
    per_side: Optional[bool] = None
    cue: Optional[str] = None
    used_in_workouts: int = 0


class ExerciseListRow(ExerciseRow):
    garmin_info: Optional[Dict[str, Any]] = Field(
        None, description="Garmin's name, category_name and equipment of its match, from the copy of Garmin's list "
                          "(in 'lang'); null without one")


def _exercise_row(ws: M.Workspace, x: M.Exercise, listed: Optional[Dict[Any, Any]] = None) -> Dict[str, Any]:
    entry = (listed or {}).get((x.garmin.category, x.garmin.key)) if x.garmin else None
    out = {**dataclasses.asdict(x), "used_in_workouts": sum(x.id in ops.block_exercises(w.blocks) for w in ws.workouts)}
    if listed is not None:
        out["garmin_info"] = {k: entry[k] for k in ("name", "category_name", "equipment")} if entry else None
    return out


@router.get("/api/exercises", response_model=List[ExerciseListRow], tags=["exercises (WP17)"],
            summary="My exercises, by name")
def list_exercises(c: Read, sport: Optional[str] = None, lang: Literal["en", "fr"] = "en"):
    ws = c.ws()
    rows = [x for x in ws.exercises if sport is None or x.sport == sport]
    listed: Dict[Any, Any] = {}
    if any(x.garmin for x in rows):
        entries = garmin_exercises.entries(garmin_exercises.load(athletes_mod.cfg_path(c.state.cfg_dir)), lang)
        listed = {(e["category"], e["key"]): e for e in entries}
        listed.update({(e["category"], None): e for e in entries if e["general"]})
    return [_exercise_row(ws, x, listed) for x in sorted(rows, key=lambda x: (x.name.casefold(), x.id))]


@router.post("/api/exercises", response_model=ExerciseRow, status_code=201, tags=["exercises (WP17)"],
             summary="Add an exercise (409 when the name is taken); the id is made from the name")
def create_exercise(body: m.Exercise, c: Write):
    ws = c.ws()
    patches, obj, text = ops.create_exercise(ws, body, ops.exercise_sport(ws, body.sport))
    c.write(text, patches)
    return _exercise_row(c.ws(), _find(c.ws().exercises, "id", obj.id, "exercise"))


class PasteRequest(ApiModel):
    text: str = Field(max_length=10000)
    sport: Optional[str] = None
    lang: Literal["en", "fr"] = "en"


class PastedLineRow(OutModel):
    text: str = Field(description="The line as pasted")
    read: bool = Field(description="false: not read; the name is the whole text")
    name: str
    sets: Optional[int] = None
    length: Optional[float] = None
    unit: Optional[str] = None
    per_side: Optional[bool] = None
    load: Optional[str] = None
    note: Optional[str] = None
    exercise: Optional[str] = Field(None, description="The id of the exercise of this name in My exercises")
    suggestion: Optional[Dict[str, Any]] = Field(None, description="Garmin's exercise of this name (new exercises only)")
    candidates: List[Dict[str, Any]] = Field([], description="The five nearest of Garmin's list (new exercises only)")


class PasteResponse(OutModel):
    lines: List[PastedLineRow]
    list_read: bool = Field(description="false: there is no copy of Garmin's list, so nothing is suggested")


@router.post("/api/exercises/paste", response_model=PasteResponse, tags=["exercises (WP17)"],
             summary="Paste lines: read a text of exercise lines. Nothing is saved")
def paste_lines(body: PasteRequest, c: Read):
    ws = c.ws()
    sport = ops.exercise_sport(ws, body.sport)
    pasted = _sport_module(sport).paste_lines(body.text)
    data = garmin_exercises.load(athletes_mod.cfg_path(c.state.cfg_dir))
    entries = garmin_exercises.entries(data, body.lang)
    found: Dict[str, Tuple[Any, List[Any]]] = {}
    out = []
    for row in pasted:
        have = ops.same_exercise(ws, row["name"], sport) if row["read"] else None
        if have is not None:
            row["exercise"] = have.id
        elif row["read"] and entries:
            if row["name"] not in found:
                found[row["name"]] = garmin_exercises.suggest(row["name"], entries)
            row["suggestion"], row["candidates"] = found[row["name"]]
        out.append(row)
    return PasteResponse(lines=out, list_read=data is not None)


class NewExercisesRequest(ApiModel):
    sport: Optional[str] = None
    new_exercises: List[m.Exercise] = Field(max_length=200, description="Under placeholder ids ('new:1')")


class NewExercisesResponse(OutModel):
    ids: Dict[str, str] = Field(description="Placeholder id -> the id the exercise was given")


@router.post("/api/exercises/bulk", response_model=NewExercisesResponse, status_code=201, tags=["exercises (WP17)"],
             summary="Add several exercises to My exercises in one undoable change (a plan day's, whose plan is saved "
                     "later)")
def post_exercises(body: NewExercisesRequest, c: Write):
    ws = c.ws()
    _, patches, ids = ops.create_new_exercises(ws, body.new_exercises, ops.exercise_sport(ws, body.sport))
    if patches:
        c.write(f"Add {len(ids)} exercise{'s' if len(ids) != 1 else ''}", patches)
    return NewExercisesResponse(ids=ids)


@router.get("/api/exercises/{id}", response_model=ExerciseRow, tags=["exercises (WP17)"])
def get_exercise(id: ID, c: Read):
    return _exercise_row(c.ws(), _find(c.ws().exercises, "id", id, "exercise"))


@router.put("/api/exercises/{id}", response_model=ExerciseRow, tags=["exercises (WP17)"],
            summary="Rename an exercise, change its Garmin match, per side or cue")
def put_exercise(id: ID, body: m.Exercise, c: Write):
    patches, _, text = ops.put_exercise(c.ws(), id, body)
    c.write(text, patches)
    return _exercise_row(c.ws(), _find(c.ws().exercises, "id", id, "exercise"))


@router.delete("/api/exercises/{id}", response_model=DeleteResult, tags=["exercises (WP17)"],
               summary="Delete an exercise (409 with detail.where_used while a workout or a day names it)")
def delete_exercise(id: ID, c: Write):
    patches, text = ops.delete_exercise(c.ws(), id)
    c.write(text, patches)
    return DeleteResult(deleted=id)


# ----------------------------------------------------------------------------- Garmin's exercise list (WP17 M2a)
class CatalogueState(OutModel):
    read: bool = Field(description="There is a copy of the list")
    read_at: Optional[str] = None
    last_modified: Optional[str] = Field(None, description="Garmin's date of the list file")
    age_days: Optional[int] = None
    due: bool = Field(description="No copy, or one older than 30 days")
    categories: int = 0
    exercises: int = 0
    languages: List[str] = []
    muscle_keys: List[str] = Field([], description="The muscle groups of the copy, for the search")
    equipment_keys: List[str] = Field([], description="The equipment of the copy, for the search")
    read_now: bool = Field(False, description="POST read: whether the list was read by this request")


class CatalogueReadRequest(ApiModel):
    if_due: bool = Field(False, description="true: only when there is no copy or it is older than 30 days")


class CatalogueSearch(OutModel):
    read: bool
    results: List[Dict[str, Any]] = Field(description="{category, key, name, name_en, category_name, equipment, muscles, "
                                          "general}; key null = the category's general entry")


class CatalogueSuggestion(OutModel):
    read: bool
    exercise: Optional[str] = Field(None, description="The id of the exercise of this name in My exercises")
    exact: Optional[Dict[str, Any]] = Field(None, description="Garmin's exercise of this name, preselected")
    candidates: List[Dict[str, Any]] = Field([], description="The five nearest, best first")


def _known_exercise(c: Ctx) -> Optional[Callable[[str, Optional[str]], bool]]:
    """Whether Garmin's exercise list has a pair, from the copy on this PC (None without one)."""
    return garmin_exercises.checker(garmin_exercises.load(athletes_mod.cfg_path(c.state.cfg_dir)))


def _catalogue_state(c: Ctx, read_now: bool = False) -> CatalogueState:
    folder = athletes_mod.cfg_path(c.state.cfg_dir)
    data = garmin_exercises.load(folder)
    rows = [x for cat in (data or {}).get("categories") or [] for x in cat["exercises"]]
    return CatalogueState(**garmin_exercises.state(folder, c.state.clock()), read_now=read_now,
                          muscle_keys=sorted({v for x in rows for v in x.get("primary", []) + x.get("secondary", [])}),
                          equipment_keys=sorted({v for x in rows for v in x.get("equipment", [])}))


@router.get("/api/exercise-catalogue", response_model=CatalogueState, tags=["exercises (WP17)"],
            summary="The copy of Garmin's exercise list: when it was read, how big it is, whether it is due")
def catalogue_state(c: Read):
    return _catalogue_state(c)


@router.post("/api/exercise-catalogue/read", response_model=CatalogueState, tags=["exercises (WP17)"],
             summary="Read Garmin's exercise list (two public files of Garmin's website; no login). 502 when it can't be "
                     "read: the copy there was is kept")
def catalogue_read(body: CatalogueReadRequest, c: Read):
    folder = athletes_mod.cfg_path(c.state.cfg_dir)
    if body.if_due and not garmin_exercises.state(folder, c.state.clock())["due"]:
        return _catalogue_state(c)
    try:
        garmin_exercises.read(folder, c.state.clock(), c.state.exercise_fetch)
    except garmin_exercises.CatalogueError as e:
        raise ops.OpsError(502, e.message, [ops.issue("error", "request", None, None, e.message)]) from None
    return _catalogue_state(c, read_now=True)


@router.get("/api/exercise-catalogue/search", response_model=CatalogueSearch, tags=["exercises (WP17)"],
            summary="Search Garmin's list by name, muscle group and equipment")
def catalogue_search(c: Read, q: Annotated[str, Query(max_length=100)] = "", category: Optional[str] = None,
                     muscle: Optional[str] = None, equipment: Optional[str] = None,
                     limit: Annotated[int, Query(ge=1, le=200)] = garmin_exercises.SEARCH_LIMIT,
                     lang: Literal["en", "fr"] = "en"):
    data = garmin_exercises.load(athletes_mod.cfg_path(c.state.cfg_dir))
    return CatalogueSearch(read=data is not None, results=garmin_exercises.search(
        data, q, category=category, muscle=muscle, equipment=equipment, lang=lang, limit=limit))


@router.get("/api/exercise-catalogue/suggest", response_model=CatalogueSuggestion, tags=["exercises (WP17)"],
            summary="What a typed name could be in Garmin's list: the equal name, and the five nearest")
def catalogue_suggest(c: Read, name: Annotated[str, Query(max_length=100)], sport: Optional[str] = None,
                      lang: Literal["en", "fr"] = "en"):
    ws = c.ws()
    data = garmin_exercises.load(athletes_mod.cfg_path(c.state.cfg_dir))
    exact, candidates = garmin_exercises.suggestions(data, name, lang)
    have = ops.same_exercise(ws, name, ops.exercise_sport(ws, sport))
    return CatalogueSuggestion(read=data is not None, exercise=have.id if have else None, exact=exact,
                               candidates=candidates)


# ----------------------------------------------------------------------------- the new workout template (QoL-20)
class TemplateLeftOut(OutModel):
    kind: Literal["set", "zone", "type", "exercise"]
    id: str


@dataclasses.dataclass
class TemplateWrite(m.WorkoutTemplate):
    """A template as it is saved: with the exercises it brings (WP17), which its blocks name by a placeholder id."""
    new_exercises: List[m.Exercise] = dataclasses.field(default_factory=list)


class WorkoutTemplateResponse(OutModel):
    sport: str
    template: m.WorkoutTemplate = Field(description="What the editor shows: the saved template, else the sport's built-in "
                                        "(type null = the most used type)")
    builtin: bool = Field(description="true while no template is saved (the built-in is in use)")
    draft: m.WorkoutTemplate = Field(description="What *New workout* starts from: the template with a real type and "
                                     "without the sets, zones and type that no longer exist (``left_out``)")
    left_out: List[TemplateLeftOut] = []
    issues: List[m.Issue] = Field([], description="Warnings about the saved template (a deleted set, zone or type, ...)")


def _template_response(c: Ctx, sport: str) -> WorkoutTemplateResponse:
    ws = c.ws()
    template, builtin = wtemplate.effective(ws, sport)
    draft, _, left_out = wtemplate.start_draft(ws, sport)
    return WorkoutTemplateResponse(sport=sport, template=template, builtin=builtin, draft=draft,
                                   left_out=[TemplateLeftOut(**x) for x in left_out], issues=validate_template(ws, sport))


@router.get("/api/workout-template", response_model=WorkoutTemplateResponse, tags=["workouts (WP4/WP8)"],
            summary="QoL-20: the new workout template of a sport (default: the workspace's sport): the saved one, else the "
                    "built-in; plus the draft *New workout* starts from")
def get_workout_template(c: Read, sport: Optional[str] = None):
    key = c.sport(sport)
    _sport_module(key)
    return _template_response(c, key)


@router.put("/api/workout-template/{sport}", response_model=WorkoutTemplateResponse, tags=["workouts (WP4/WP8)"],
            summary="QoL-20: save the new workout template (one undoable change). Validated like a workout: its sets, zones "
                    "and type must exist (422 with the issues); set blocks without params get the set's defaults")
def put_workout_template(sport: Annotated[str, Path(max_length=40)], body: TemplateWrite, c: Write):
    """``new_exercises`` are added to *My exercises* in that change too (WP17)."""
    _sport_module(sport)
    stored = c.ws()
    ws, exercise_patches, ids = ops.create_new_exercises(stored, body.new_exercises, sport)
    tpl = m.WorkoutTemplate(**{f.name: copy.deepcopy(getattr(body, f.name))
                               for f in dataclasses.fields(m.WorkoutTemplate)})
    tpl.blocks = ops.use_exercises(tpl.blocks, ids)
    errors = [i for i in validate_workout(ws, wtemplate.as_workout(ws, sport, tpl))
              if i.severity == "error" and not (i.where.field == "type" and not tpl.type)]
    if errors:
        first, prefix = errors[0].message, f"Workout '{wtemplate.TEMPLATE_NAME}'"
        inner = first.params.get("message") if isinstance(first, messages.Msg) else None
        if inner is not None and str(first) == f"{prefix}: {inner}":       # QoL-17: the validator's "{label}: {message}"
            msg: Any = _m("template.invalid", "The new workout template: {message}", message=inner)
        else:
            msg = str(first).replace(prefix, "The new workout template", 1)
        if len(errors) > 1:
            msg = _m("template.invalid_more", "{message} (+{count} more)", message=msg, count=len(errors) - 1)
        raise ops.OpsError(422, msg, ops.issues_of(errors))
    ops.fill_set_defaults(ws, tpl.blocks)
    settings = copy.deepcopy(stored.settings)
    settings.new_workout = {**(settings.new_workout or {}), sport: tpl}
    c.write("Set the new workout template", exercise_patches + [Patch(("settings",), None, _plain(settings))])
    return _template_response(c, sport)


@router.delete("/api/workout-template/{sport}", response_model=WorkoutTemplateResponse, tags=["workouts (WP4/WP8)"],
               summary="QoL-20: reset to the built-in (deletes the saved template; one undoable change; nothing to do "
                       "when none is saved)")
def delete_workout_template(sport: Annotated[str, Path(max_length=40)], c: Write):
    _sport_module(sport)
    settings = copy.deepcopy(c.ws().settings)
    if wtemplate.stored(c.ws(), sport) is not None:
        rest = {k: v for k, v in (settings.new_workout or {}).items() if k != sport}
        settings.new_workout = rest or None
        c.write("Reset the new workout template to the built-in", [Patch(("settings",), None, _plain(settings))])
    return _template_response(c, sport)


@router.get("/api/plans", response_model=List[m.Plan], tags=["plans (WP4/WP10)"],
            summary="The plan library; archived plans only with archived=true (D-W68)")
def list_plans(c: Read, sport: Optional[str] = None, archived: bool = False):
    return [p for p in c.ws().plans if (sport is None or p.sport == sport) and bool(p.archived) == archived]


def _set_archived(c: Ctx, id_: str, value: bool) -> M.Plan:
    patches, text = ops.set_archived(c.ws(), id_, value)
    c.write(text, patches)
    return _find(c.ws().plans, "id", id_, "plan")


@router.post("/api/plans/{id}/archive", response_model=m.Plan, tags=["plans (WP4/WP10)"],
             summary="Archive a plan: it leaves the library list (GET /api/plans?archived=true lists it) and can be "
                     "restored; the way to put away a plan that was applied (D-W68)")
def archive_plan(id: ID, c: Write):
    return _set_archived(c, id, True)


@router.post("/api/plans/{id}/unarchive", response_model=m.Plan, tags=["plans (WP4/WP10)"],
             summary="Restore an archived plan to the library list (D-W68)")
def unarchive_plan(id: ID, c: Write):
    return _set_archived(c, id, False)


@router.post("/api/plans", response_model=m.Plan, status_code=201, tags=["plans (WP4/WP10)"])
def create_plan(body: m.Plan, c: Write):
    return _create_library(c, "plan", "plans", body, "plan")


@router.post("/api/plans/from-calendar", response_model=m.Plan, status_code=201, tags=["plans (WP4/WP10)"],
             summary="A new plan from the calendar weeks between two dates (frozen past days included: it is a copy)")
def plan_from_calendar(body: FromCalendarRequest, c: Write):
    start, end = _date_q(body.from_, "body.from"), _date_q(body.to, "body.to")
    plan = ops.plan_from_range(c.ws(), start=start, end=end, name=body.name, races=dict(body.races), anchor=body.anchor,
                               rng=c.state.rng)
    c.write(f"Create plan '{plan.name}' from the calendar", [Patch(("plans", plan.id), None, _plain(plan))])
    return _find(c.ws().plans, "id", plan.id, "plan")


@router.get("/api/plans/{id}", response_model=m.Plan, tags=["plans (WP4/WP10)"])
def get_plan(id: ID, c: Read):
    return _find(c.ws().plans, "id", id, "plan")


@router.put("/api/plans/{id}", response_model=m.Plan, tags=["plans (WP4/WP10)"],
            summary="Save a plan. Calendars it was already applied to are never changed (versioning, WP10)")
def put_plan(id: ID, body: m.Plan, c: Write):
    return _put_library(c, "plan", "plans", id, body, "plan")


@router.delete("/api/plans/{id}", response_model=DeleteResult, tags=["plans (WP4/WP10)"],
               summary="Delete a plan nothing refers to; a plan that was applied (any instance, history included) "
                       "answers 409 with detail.can_archive: archive it instead (D-W68)")
def delete_plan(id: ID, c: Write):
    return _delete_library(c, "plan", "plans", id, "plan")


@router.post("/api/plans/{id}/preview-apply", response_model=ApplyPreview, tags=["plans (WP4/WP10)"],
             summary="Preview applying a plan: race anchor (final race on the date) or start anchor (week 1 that week); "
                     "the day shift moves every day but the final race")
def preview_apply(id: ID, body: PreviewApplyWithDecisions, c: Read):
    ws = c.ws()
    plan = _find(ws.plans, "id", id, "plan")
    return ops.preview_apply(ws, plan, anchor_date=_date_q(body.anchor_date, "body.anchor_date"), anchor=body.anchor,
                             day_shift=body.day_shift, today=c.today, on_conflict=body.on_conflict,
                             decisions=body.decisions)


@router.get("/api/plans/{id}/resolved", response_model=List[PlanDayResolved], tags=["plans (WP4/WP10)"],
            summary="Each plan day's name and type as the engine resolves it (the builder's cells; WP10)")
def plan_resolved(id: ID, c: Read):
    ws = c.ws()
    return ops.plan_day_names(ws, _find(ws.plans, "id", id, "plan"))


@router.post("/api/plans/{id}/apply", response_model=ApplyResult, tags=["plans (WP4/WP10)"],
             summary="Apply a plan: an instance + its calendar entries as one undoable change (backed up first)")
def apply_plan(id: ID, body: ApplyRequest, c: Write):
    ws = c.ws()
    plan = _find(ws.plans, "id", id, "plan")
    patches, res = ops.apply_plan(ws, plan, anchor_date=_date_q(body.anchor_date, "body.anchor_date"),
                                  anchor=body.anchor, day_shift=body.day_shift, on_conflict=body.on_conflict,
                                  decisions=body.decisions, today=c.today, rng=c.state.rng)
    c.write(f"Apply plan '{plan.name}'", patches, backup=REASON_APPLY_PLAN)
    return res


@router.post("/api/plans/{id}/save-from-instance", response_model=SaveFromInstanceResult, tags=["plans (WP4/WP10)"],
             summary="Write an applied plan's calendar days back into the plan (new plan or overwrite); "
                     "confirm=false returns the diff only")
def save_from_instance(id: ID, body: SaveFromInstanceRequest, c: Write):
    ws = c.ws()
    plan = _find(ws.plans, "id", id, "plan")
    inst = _find(ws.plan_instances, "id", body.instance, "plan instance")
    diff, new, relink = ops.save_from_instance(ws, plan, inst, mode=body.mode, name=body.name, include=body.include,
                                               rng=c.state.rng)
    if not body.confirm:
        return {"diff": diff, "plan": None}
    patches = [Patch(("plans", new.id), None, _plain(new))]
    patches += [Patch(("calendar", e.id), None, _plain(e)) for e in relink]     # hand-added sessions now plan days
    if body.mode == "overwrite" and not inst.removed:
        # D-W185: "Update from plan" doesn't offer to undo the save back, and still offers the plan's other changes
        patches.append(Patch(("plan_instances", inst.id), None,
                             _plain(dataclasses.replace(inst, day_hashes=ops.save_back_hashes(inst, plan, new)))))
    c.write(f"Save calendar days into plan '{new.name}'", patches, backup=None if body.mode == "new" else "overwrite plan")
    return {"diff": diff, "plan": _find(c.ws().plans, "id", new.id, "plan")}


class PreviewSaveFromInstanceRequest(ApiModel):
    instance: str
    mode: Literal["new", "overwrite"] = "overwrite"
    name: Optional[str] = Field(None, description="mode=new: name of the new plan")
    include: Optional[List[str]] = Field(None, description="The keys of the ticked rows (null = the default ticks)")


@router.post("/api/plans/{id}/preview-save-from-instance", response_model=SaveFromInstanceResult, tags=["plans (WP4/WP10)"],
             summary="The diff of 'save back to plan' without saving: a read (works while the workspace is open "
                     "read-only elsewhere; wave 2b fix pack, D-W175)")
def preview_save_from_instance(id: ID, body: PreviewSaveFromInstanceRequest, c: Read):
    ws = c.ws()
    plan = _find(ws.plans, "id", id, "plan")
    inst = _find(ws.plan_instances, "id", body.instance, "plan instance")
    diff, _, _ = ops.save_from_instance(ws, plan, inst, mode=body.mode, include=body.include,
                                        name=body.name or ("x" if body.mode == "new" else None))
    return {"diff": diff, "plan": None}


@router.post("/api/plans/{id}/race-day", response_model=m.Plan, tags=["plans (WP4/WP10)"],
             summary="Add a race day (WP17 M8): the legs of POST /api/preview/race as joined days of one cell, with the race "
                     "workouts they add, in one undoable change")
def plan_race_day(id: ID, body: PlanRaceDayRequest, c: Write):
    ws = c.ws()
    plan = _find(ws.plans, "id", id, "plan")
    patches, _, text = race_day.add_to_plan(ws, plan, {
        **body.model_dump(exclude={"workouts", "legs"}), "legs": [x.model_dump() for x in body.legs],
        "workouts": body.workouts}, c.state.rng)
    c.write(text, patches)
    return _find(c.ws().plans, "id", id, "plan")


@router.post("/api/plans/{id}/save-day-as-workout", response_model=SaveAsWorkoutResult, status_code=201,
             tags=["plans (WP4/WP10)"],
             summary="Save one plan day (week + weekday) as a new library workout; optionally relink the day to it")
def plan_day_save_as_workout(id: ID, body: SaveDayAsWorkoutRequest, c: Write):
    ws = c.ws()
    plan = _find(ws.plans, "id", id, "plan")
    idx, day = ops.find_plan_day(plan, body.day)
    wo = ops.day_as_workout(ws, day, name=body.name, wid=body.id, name_pattern=body.name_pattern, rng=c.state.rng)
    patches = [Patch(("workouts", wo.id), None, _plain(wo))]
    if body.relink:
        new_plan = copy.deepcopy(plan)
        new_plan.days[idx] = ops.relinked(day, wo.id)
        patches.append(Patch(("plans", plan.id), None, _plain(new_plan)))
    c.write(f"Save plan day as workout '{wo.name}'", patches)
    after = c.ws()
    return {"workout": _find(after.workouts, "id", wo.id, "workout"),
            "entry": None, "plan": _find(after.plans, "id", plan.id, "plan") if body.relink else None}


# ----------------------------------------------------------------------------- calendar
@router.get("/api/calendar", response_model=List[m.CalendarEntry], tags=["calendar (WP4/WP9)"],
            summary="Sessions (`from` / `to` inclusive). resolved=true adds `{name, type, hash}` to each: the name the "
                    "engine sends to Garmin, the calendar type and the content hash (D-W99; a frozen session from its "
                    "snapshot) and `actual_status` (QoL-18, D-W268: done / short / long / missed, null for today or later "
                    "without a link; recorded_as_one for a leg without a link, when the watch recorded its multisport "
                    "session as one activity; computed from the link's headline), and `plan_only: true` to a session that "
                    "stays in the app (Garmin has nothing for it; left out otherwise). The first leg of a multisport "
                    "session also says what the whole is, in its `multi`: `title`, `seconds` (the legs and the "
                    "transitions), `hash`, `on_garmin`, `plan_only`")
def list_calendar(c: Read, from_: Annotated[Optional[str], Query(alias="from")] = None, to: Optional[str] = None,
                  resolved: bool = False):
    start, end = _date_q(from_, "from"), _date_q(to, "to")
    ws = c.ws()
    rows = [e for e in sorted(ws.calendar, key=session_key)          # a day's sessions in slot order (D-W190)
            if (start is None or e.date >= start.isoformat()) and (end is None or e.date <= end.isoformat())]
    if not resolved:
        return rows
    extra = ops.resolved_names(ws, rows)
    engine = Engine(ws)             # QoL-18 (D-W268): the status of the session's link, computed, never stored
    read_range = _read_range(c)
    whole = matching.recorded_whole(ws.calendar, _index_rows(c), c.today) if any(e.multi is not None for e in rows) else set()

    def status(e: m.CalendarEntry) -> Optional[str]:
        sec, km = _planned(engine, e)
        return matching.session_status(e, c.today, sec, read_range, km, e.id in whole)
    return JSONResponse(content=[{**_ENTRY.dump_python(e, mode="json", by_alias=True), **extra[e.id],
                                  "actual_status": status(e)} for e in rows])


#: A session as ``GET /api/calendar`` answers it: without the keys an answer leaves out when they are empty
#: (``model.opt_quiet``), which ``jsonable_encoder`` would write as null.
_ENTRY = TypeAdapter(m.CalendarEntry)


def _check_free_date(ws: M.Workspace, entry: M.CalendarEntry) -> None:
    """A valid date (``ops.check_free_date``; a day may hold any number of sessions, D-W188)."""
    ops.check_free_date(entry)


@dataclasses.dataclass
class EntryWrite(m.CalendarEntry):
    """A session as it is saved: with the exercises its own blocks bring (WP17), under placeholder ids ("new:1")."""
    new_exercises: List[m.Exercise] = dataclasses.field(default_factory=list)


def _entry_with_exercises(ws: M.Workspace, body: EntryWrite) -> Tuple[M.Workspace, List[Patch], m.CalendarEntry]:
    """The session itself, as the file holds it; ``ws`` with its new exercises, and their patches."""
    entry = m.CalendarEntry(**{f.name: copy.deepcopy(getattr(body, f.name))
                               for f in dataclasses.fields(m.CalendarEntry)})
    if not body.new_exercises:
        return ws, [], entry
    sport = entry.sport or ops.workout_sport(ws, entry.workout) or ops.default_sport(ws)
    ws2, patches, ids = ops.create_new_exercises(ws, body.new_exercises, sport)
    for added in entry.added or []:
        added.block = ops.use_exercises([added.block], ids)[0]
    if entry.local_blocks is not None:
        entry.local_blocks = ops.use_exercises(entry.local_blocks, ids)
    return ws2, patches, entry


@router.post("/api/calendar", response_model=m.CalendarEntry, status_code=201, tags=["calendar (WP4/WP9)"],
             summary="Create an entry (id assigned by the server; a day may hold several sessions, D-W188)")
def create_entry(body: EntryWrite, c: Write):
    ws, exercise_patches, entry = _entry_with_exercises(c.ws(), body)
    # a day on a past date freezes at once (D-W71)
    patches, e, text = ops.create_entry(ws, entry, ops.random_id("c_", [x.id for x in ws.calendar], c.state.rng),
                                        c.today, c.state.clock())
    c.write(text, exercise_patches + patches)
    return _find(c.ws().calendar, "id", e.id, "calendar entry")


@router.post("/api/calendar/bulk", response_model=BulkResult, tags=["calendar (WP4/WP9)"],
             summary="Many creates/updates/deletes/moves as ONE undoable change (copy week, shift range, find & replace)")
def calendar_bulk(body: BulkRequest, c: Write):
    ws = c.ws()
    used = {e.id for e in ws.calendar}

    def new_id() -> str:
        v = ops.random_id("c_", used, c.state.rng)
        used.add(v)
        return v
    patches, result = ops.bulk(ws, body.ops, new_id, body.dry_run, today=c.today, now=c.state.clock(),
                               sport=ops.default_sport(ws) if any(o.op == "create" for o in body.ops) else None)
    if patches and not body.dry_run:
        c.write(body.label or "Bulk edit", patches)
    return result


def _find_replace(c: Ctx, body: FindReplaceRequest, write: bool):
    return find_replace.plan_request(c.ws(), body, write, c.today)


@router.post("/api/preview/find-replace", response_model=FindReplaceResult, tags=["calendar (Tier B)"],
             summary="Find and replace in a range (QoL-10): the sessions that would change, before and after, and "
                     "the ones left alone (frozen and past days never change). A read: nothing is written (D-W233)")
def preview_find_replace(body: FindReplaceRequest, c: Read):
    _, result = _find_replace(c, body, False)
    return result


@router.post("/api/calendar/find-replace", response_model=FindReplaceResult, tags=["calendar (Tier B)"],
             summary="Apply a find and replace as ONE undoable change (If-Match, lock, validation like any write); "
                     "frozen and past days are skipped and listed (QoL-10, D-W233)")
def apply_find_replace(body: FindReplaceRequest, c: Write):
    patches, result = _find_replace(c, body, True)
    if patches:
        c.write(f"Find and replace on {len(patches)} session{'s' if len(patches) != 1 else ''}", patches)
    return result


@router.get("/api/calendar/instances", response_model=List[InstanceRow], tags=["calendar (WP4/WP9)"])
def list_instances(c: Read):
    ws = c.ws()
    return [ops.instance_row(ws, i, c.today) for i in sorted(ws.plan_instances, key=lambda x: (x.applied, x.id))]


@router.get("/api/calendar/instances/{id}", response_model=InstanceRow, tags=["calendar (WP4/WP9)"])
def get_instance(id: ID, c: Read):
    ws = c.ws()
    return ops.instance_row(ws, _find(ws.plan_instances, "id", id, "plan instance"), c.today)


@router.post("/api/calendar/instances/{id}/preview-shift", response_model=ShiftPreview, tags=["calendar (WP4/WP9)"],
             summary="Preview a move (move_days) or day shift (day_shift); future days only")
def preview_shift(id: ID, body: ShiftRequest, c: Read):
    ws = c.ws()
    inst = _find(ws.plan_instances, "id", id, "plan instance")
    _, out = ops.shift_instance(ws, inst, move_days=body.move_days, day_shift=body.day_shift,
                                decisions=body.decisions, today=c.today, execute=False, on_conflict=body.on_conflict)
    return out


@router.post("/api/calendar/instances/{id}/shift", response_model=BulkResult, tags=["calendar (WP4/WP9)"],
             summary="Execute the shift (backed up first); future, unfrozen days only")
def shift_instance(id: ID, body: ShiftRequest, c: Write):
    ws = c.ws()
    inst = _find(ws.plan_instances, "id", id, "plan instance")
    patches, out = ops.shift_instance(ws, inst, move_days=body.move_days, day_shift=body.day_shift,
                                      decisions=body.decisions, today=c.today, execute=True,
                                      on_conflict=body.on_conflict)
    c.write(f"Shift plan {inst.id}", patches, backup=REASON_SHIFT_PLAN)
    return out


@router.post("/api/calendar/instances/{id}/preview-update-from-plan", response_model=UpdatePreview,
             tags=["calendar (WP4/WP9)"],
             summary="What the library plan as it is now would change on this applied plan's future days: changed, "
                     "moved, added and removed sessions, sessions edited on the calendar, conflicts (a read, D-W185)")
def preview_update_from_plan(id: ID, body: UpdateFromPlanRequest, c: Read):
    ws = c.ws()
    inst = _find(ws.plan_instances, "id", id, "plan instance")
    _, out = ops.plan_update(ws, inst, today=c.today, take_plan=body.take_plan, decisions=body.decisions,
                             on_conflict=body.on_conflict)
    return out


@router.post("/api/calendar/instances/{id}/update-from-plan", response_model=BulkResult, tags=["calendar (WP4/WP9)"],
             summary="Update an applied plan's future, unfrozen days from the library plan as ONE undoable change "
                     "(backed up first; D-W185)")
def update_from_plan(id: ID, body: UpdateFromPlanRequest, c: Write):
    ws = c.ws()
    inst = _find(ws.plan_instances, "id", id, "plan instance")
    patches, out = ops.plan_update(ws, inst, today=c.today, take_plan=body.take_plan, decisions=body.decisions,
                                   on_conflict=body.on_conflict, execute=True, names=False, rng=c.state.rng)
    plan = _find(ws.plans, "id", inst.plan, "plan")
    c.write(f"Update '{plan.name or plan.id}' on the calendar from the plan", patches, backup=REASON_UPDATE_PLAN)
    return out


@router.delete("/api/calendar/instances/{id}", response_model=BulkResult, tags=["calendar (WP4/WP9)"],
               summary="Remove a whole applied plan (unfrozen days from today on; backed up first)")
def delete_instance(id: ID, c: Write):
    ws = c.ws()
    inst = _find(ws.plan_instances, "id", id, "plan instance")
    patches, out = ops.remove_instance(ws, inst, c.today)
    c.write(f"Remove applied plan {inst.id}", patches, backup=REASON_REMOVE_PLAN)
    return out


# ----------------------------------------------------------------------------- multisport sessions (WP17 M8)
def _multi_patches(ws: M.Workspace, body: MultiRequest, today: dt.date, now: dt.datetime, rng: random.Random):
    used = {e.id for e in ws.calendar}

    def new_id() -> str:
        v = ops.random_id("c_", used, rng)
        used.add(v)
        return v
    return multisport_ops.put(ws, body.sent(), today, now, new_id, rng)


@router.put("/api/calendar/multi", response_model=MultiResult, tags=["calendar (WP4/WP9)"],
            summary="Make (no `id`), change or reorder a multisport session: sessions of one day done one after the other. "
                    "The order of `legs` is theirs; a leg not listed any more becomes a plain session. ONE undoable change")
def put_multi(body: MultiRequest, c: Write):
    patches, id_, _, text = _multi_patches(c.ws(), body, c.today, c.state.clock(), c.state.rng)
    c.write(text, patches)
    return MultiResult(id=id_, legs=multisport_ops.find(c.ws(), id_))


@router.delete("/api/calendar/multi/{id}", response_model=BulkResult, tags=["calendar (WP4/WP9)"],
               summary="Separate a multisport session: its legs become plain sessions of the same day "
                       "(`sessions=delete`: they are deleted). ONE undoable change")
def delete_multi(id: ID, c: Write, sessions: Literal["keep", "delete"] = "keep"):
    patches, out, text = multisport_ops.separate(c.ws(), id, sessions == "delete")
    c.write(text, patches)
    return out


@router.post("/api/preview/multi", response_model=MultiPreview, tags=["preview (WP4)"],
             summary="A multisport session as `PUT /api/calendar/multi` would make it: its name, time and legs, and what a "
                     "push would send. The same refusals; nothing is written")
def preview_multi(body: MultiRequest, c: Read):
    ws = c.ws()
    patches, id_, _, _ = _multi_patches(ws, body, c.today, c.state.clock(), random.Random(0))
    patches = batch.prepare(ws, patches, c.today)
    _, after, _ = compute_change(c.store.data(), ChangeOp("preview", patches), origin="user", today=c.today)
    after = after or ws
    left_out = garmin_sync.pending(after, c.today, _known_exercise(c)).get("left_out", [])
    return multisport_ops.preview(after, id_, left_out, c.today.isoformat())


@router.post("/api/preview/race", response_model=RacePreview, tags=["preview (WP4)"],
             summary="The race day form (WP17 M8): the races, and for one of them a row per leg with its workouts, its zones "
                     "and their values on that date, its time, the total, and the body that saves it. Nothing is written")
def preview_race(body: RaceRequest, c: Read):
    return race_day.form(c.ws(), body.sent(), body.lang)


@router.get("/api/calendar/{id}", response_model=m.CalendarEntry, tags=["calendar (WP4/WP9)"])
def get_entry(id: ID, c: Read):
    return _find(c.ws().calendar, "id", id, "calendar entry")


@router.put("/api/calendar/{id}", response_model=m.CalendarEntry, tags=["calendar (WP4/WP9)"],
            summary="Update an entry; changing date = drag-and-drop (409 on frozen entries; a day may hold several "
                    "sessions). A leg of a multisport session takes the others along; `multi` itself is ignored here")
def put_entry(id: ID, body: EntryWrite, c: Write):
    cur = _find(c.ws().calendar, "id", id, "calendar entry")
    if body.id not in ("", id):
        raise ops.bad_request(_m("calendar.id_fixed", "the entry id can't change ('{sent}' vs '{id}')",
                                 sent=body.id, id=id), "body.id")
    ws, exercise_patches, e = _entry_with_exercises(c.ws(), body)
    e.id = id
    e.sport = e.sport or ops.workout_sport(ws, e.workout) or cur.sport
    # A write never changes the freeze (D-W79): the body's frozen / frozen_snapshot are ignored, so a stale tab can't
    # unfreeze a day that froze overnight and nobody can store a snapshot the server didn't compute. Unfreeze is
    # its own action (POST /api/calendar/{id}/unfreeze).
    e.frozen, e.frozen_snapshot, e.corrected = cur.frozen, copy.deepcopy(cur.frozen_snapshot), cur.corrected
    e.multi = copy.deepcopy(cur.multi)                   # changed by PUT /api/calendar/multi only
    if (e.date, e.sport) != (cur.date, cur.sport):
        _check_free_date(ws, e)
    if e.date != cur.date and not cur.frozen:            # dragged onto a past date: frozen at once (D-W71)
        e = ops.freeze_if_past(ws, e, c.today, c.state.clock(), cur)
    c.write(f"Edit workout on {e.date}", exercise_patches + [Patch(("calendar", id), None, _plain(e))])
    return _find(c.ws().calendar, "id", id, "calendar entry")


@router.post("/api/calendar/{id}/unfreeze", response_model=m.CalendarEntry, tags=["calendar (WP4/WP9)"],
             summary="Unfreeze a past day (the escape hatch): clears frozen and its snapshot. The only "
                     "way to unfreeze: PUT ignores those fields. Undoable (undo freezes the day again with its old "
                     "snapshot); the next freeze pass freezes it again. A day that isn't frozen is returned as it is. "
                     "The legs of a multisport session go together")
def unfreeze_entry(id: ID, c: Write):
    cur = _find(c.ws().calendar, "id", id, "calendar entry")
    if cur.frozen:
        out = copy.deepcopy(cur)
        out.frozen, out.frozen_snapshot = False, None
        c.write(f"Unfreeze workout on {cur.date}", [Patch(("calendar", id), None, _plain(out))], unfreeze=True)
    return _find(c.ws().calendar, "id", id, "calendar entry")


@router.post("/api/calendar/{id}/catch-up", response_model=m.CalendarEntry, tags=["calendar (WP4/WP9)"],
             summary="Catch-up move of a frozen session onto today or later (D-W88): unfreezes it and moves it in ONE "
                     "undoable change (linked to the current library again, sent at the next push). 409 when the "
                     "session isn't frozen or the date is in the past (a day with a session is fine, D-W188). The legs of a "
                     "multisport session move together")
def catch_up_entry(id: ID, body: CatchUpRequest, c: Write):
    ws = c.ws()
    cur = _find(ws.calendar, "id", id, "calendar entry")
    target = ops.parse_date(body.date, "body.date")
    if not cur.frozen:
        msg = _m("calendar.catch_up_not_frozen", "{date} isn't frozen: move it with PUT /api/calendar/{id}",
                 date=cur.date, id=id)
        raise ops.OpsError(409, msg, [ops.issue("error", "calendar", id, "date", msg)], {"date": cur.date})
    if target < c.today:
        msg = _m("calendar.catch_up_past",
                 "a frozen session can only move to today or later, not to {date} (unfreeze it to change it)",
                 date=body.date)
        raise ops.OpsError(409, msg, [ops.issue("error", "calendar", id, "date", msg)], {"date": body.date})
    out = copy.deepcopy(cur)
    out.date, out.frozen, out.frozen_snapshot = body.date, False, None
    _check_free_date(ws, out)
    c.write(f"Move frozen workout from {cur.date} to {body.date}", [Patch(("calendar", id), None, _plain(out))],
            unfreeze=True)
    return _find(c.ws().calendar, "id", id, "calendar entry")


@router.delete("/api/calendar/{id}", response_model=DeleteResult, tags=["calendar (WP4/WP9)"])
def delete_entry(id: ID, c: Write):
    cur = _find(c.ws().calendar, "id", id, "calendar entry")
    c.write(f"Delete workout on {cur.date}", [Patch(("calendar", id), None, None)])
    return DeleteResult(deleted=id)


@router.post("/api/calendar/{id}/revert-workout", response_model=m.CalendarEntry, tags=["calendar (WP4/WP9)"],
             summary="Revert to the library workout: clears overrides, removed, added and local_blocks (km, note, "
                     "strength, halfway stay); 409 on frozen entries")
def revert_entry_workout(id: ID, c: Write):
    cur = _find(c.ws().calendar, "id", id, "calendar entry")
    c.write(f"Revert workout on {cur.date} to the library", [Patch(("calendar", id), None, _plain(ops.reverted(cur)))])
    return _find(c.ws().calendar, "id", id, "calendar entry")


@router.post("/api/calendar/{id}/save-as-workout", response_model=SaveAsWorkoutResult, status_code=201,
             tags=["calendar (WP4/WP9)"],
             summary="Save this day as a new library workout (its resolved block list); optionally relink the day to it")
def entry_save_as_workout(id: ID, body: SaveAsWorkoutRequest, c: Write):
    ws = c.ws()
    cur = _find(ws.calendar, "id", id, "calendar entry")
    wo = ops.day_as_workout(ws, cur, name=body.name, wid=body.id, name_pattern=body.name_pattern, rng=c.state.rng)
    patches = [Patch(("workouts", wo.id), None, _plain(wo))]
    if body.relink:
        patches.append(Patch(("calendar", id), None, _plain(ops.relinked(cur, wo.id))))
    c.write(f"Save day as workout '{wo.name}'", patches)
    after = c.ws()
    return {"workout": _find(after.workouts, "id", wo.id, "workout"),
            "entry": _find(after.calendar, "id", id, "calendar entry") if body.relink else None, "plan": None}


# ----------------------------------------------------------------------------- previews, validation, weeks
@router.post("/api/preview/set", response_model=PreviewSetResponse, tags=["preview (WP4)"])
def preview_set(body: PreviewSetRequest, c: Read):
    return ops.preview_set(c.ws(), body.set, body.params)


@router.post("/api/preview/workout", response_model=PreviewWorkoutResponse, tags=["preview (WP4)"])
def preview_workout(body: PreviewWorkoutRequest, c: Read):
    return ops.preview_workout(c.ws(), workout=body.workout, definition=body.definition, date=body.date, km=body.km,
                               duration=body.duration, overrides=body.overrides, removed=body.removed, added=body.added,
                               local_blocks=body.local_blocks, halfway=body.halfway, new_exercises=body.new_exercises,
                               leg=body.leg)


@router.post("/api/preview/quick-add", response_model=QuickAddResponse, tags=["preview (WP4)"],
             summary="QoL-11 quick add: a shorthand ('VO2 5x1000 13') read into the day editor's fields, checked, "
                     "previewed and completed; never writes")
def preview_quick_add(body: QuickAddRequest, c: Read):
    return quick_add.parse(c.ws(), body.text, cursor=body.cursor, workout=body.workout, km=body.km,
                           duration=body.duration, date=body.date,
                           halfway=body.halfway)


@router.get("/api/validate", response_model=IssuesResponse, tags=["validate (WP4)"])
def validate_all(c: Read):
    issues = validate(c.ws(), c.today)
    if c.state.export_error:                                        # D-W74: a failed .ics auto-export is visible
        issues.append(m.Issue(severity="warning", where=m.IssueWhere(kind="settings", id=None, field="ics_auto_export"),
                              message=c.state.export_error))
    problem = config_problem(athletes_mod.cfg_path(c.state.cfg_dir))
    if problem:
        issues.append(m.Issue(severity="warning", where=m.IssueWhere(kind="settings", id=None, field=None), message=problem))
    return IssuesResponse(issues=issues, errors=sum(1 for i in issues if i.severity == "error"),
                          warnings=sum(1 for i in issues if i.severity == "warning"))


@router.get("/api/weeks", response_model=List[WeekSummary], tags=["weeks (WP4)"])
def weeks(c: Read, from_: Annotated[Optional[str], Query(alias="from")] = None, to: Optional[str] = None):
    ws = c.ws()                                         # once per request: each call builds the whole workspace
    return _with_done(c, ws, ops.weeks(ws, _date_q(from_, "from"), _date_q(to, "to")))


@router.get("/api/weeks/phases", response_model=List[PhaseTotal], response_model_by_alias=True, tags=["weeks (WP4)"],
            summary="Totals per phase run: consecutive weeks with the same phase, each run whole (WP11)")
def phase_totals(c: Read, from_: Annotated[Optional[str], Query(alias="from")] = None, to: Optional[str] = None):
    ws = c.ws()
    return _phases_with_done(c, ws, ops.phase_totals(ws, _date_q(from_, "from"), _date_q(to, "to")))


@router.put("/api/weeks/{monday}", response_model=WeekSummary, tags=["weeks (WP4/WP9)"],
            summary="Type a label, phase and/or note for one Mon-Sun week (D-W94, QoL-19); it wins over the applied "
                    "plan's. Blank clears; all blank removes the row. Works for empty weeks too; undoable")
def put_week(monday: Annotated[str, Path(pattern=r"^\d{4}-\d{2}-\d{2}$", description="The week's Monday")],
             body: WeekWrite, c: Write):
    # a caller that doesn't know notes (no "note" in the body): the note stays
    patches, text, d = ops.week_write(c.ws(), monday, body.label, body.phase, body.note,
                                      "note" in body.model_fields_set)
    if patches:
        c.write(text, patches)
    ws = c.ws()
    return _with_done(c, ws, ops.weeks(ws, d, d))[0]


# ----------------------------------------------------------------------------- exports, exchange
def _export_error(e: ExportError) -> ops.OpsError:
    return ops.OpsError(422, _m("export.failed", "the plan can't be exported: {text}", text=_err_text(e)),
                        [ops.issue("error", "calendar", None, None, p) for p in e.problems])


@router.get("/api/export/ics", tags=["export (WP4/WP12)"],
            responses={200: {"content": {"text/calendar": {}}, "description": "plan.ics (same file as plan.py export)"}},
            summary="Download the .ics, optionally only `from` / `to` (inclusive, D-W169). The auto-export is always "
                    "the whole calendar: settings.ics_auto_export, toggled with PUT /api/settings (D-W05)")
def export_ics(c: Read, from_: Annotated[Optional[str], Query(alias="from")] = None, to: Optional[str] = None):
    start, end = _date_q(from_, "from"), _date_q(to, "to")
    if start and end and end < start:
        raise ops.bad_request(_m("export.to_before_from", "'to' is before 'from'"), "to")
    try:
        text = exports.ics_text(c.ws(), exports.ics_stamp(dt.datetime.now(dt.timezone.utc)), start, end)
    except ExportError as e:
        raise _export_error(e) from None
    return Response(content=text.encode("utf-8"), media_type="text/calendar; charset=utf-8",
                    headers={"Content-Disposition": 'attachment; filename="plan.ics"'})


@router.get("/api/export/garmin.json", response_model=Dict[str, Any], tags=["export (WP4/WP12)"],
            summary="garmin_workouts.json (same file as plan.py export)")
def export_garmin_json(c: Read):
    try:
        data = exports.garmin_export(c.ws(), c.state.clock())
    except ExportError as e:
        raise _export_error(e) from None
    return JSONResponse(content=data, headers={"Content-Disposition": 'attachment; filename="garmin_workouts.json"'})


@router.post("/api/exchange/export", response_model=ShareFile, response_model_by_alias=True, tags=["exchange (WP14)"],
             responses={200: {"description": "The share file; Content-Disposition names <slug>.alex.json"}},
             summary="Export the chosen sets, workouts and plans (and what they use) as a share file; read only (D-W201)")
def exchange_export(body: ExchangeExportRequest, c: Read):
    data = exchange.export_bundle(c.ws(), body.sets, body.workouts, body.plans, body.include_dependencies,
                                  c.state.clock(), body.name)
    stem = ops.slug(data["name"]) if data.get("name") else "share"
    return JSONResponse(content=data, headers={"Content-Disposition": f'attachment; filename="{stem}{SHARE_FILE_SUFFIX}"'})


def _run_import(c: Ctx, body: ExchangeImportRequest):
    rng = c.state.rng if body.apply else random.Random(0)
    result, patches, bundle = exchange.preview_file(c.ws(), body.file, body.decisions, c.today, rng)
    out = ImportResult(**result)
    if not body.apply:
        return out
    if result["blocking"]:
        n = result["blocking"]
        body422 = jsonable_encoder(out, by_alias=True)
        why = (_m("share.import_blocked_one", "the file has {count} problem that stop the import", count=n) if n == 1
               else _m("share.import_blocked", "the file has {count} problems that stop the import", count=n))
        body422.update(error=why, **why.payload(), detail={"blocking": n})
        return JSONResponse(status_code=422, content=body422)
    if result["items"]:
        label = exchange.import_label(bundle, result["items"])
        if body.enable_sports:
            patches = ops.enable_sports(c.ws(), result["sports_to_enable"], patches, body.lang) + patches
        c.write(label, patches)
        out.label = label
    out.applied = bool(result["items"])
    return out


@router.post("/api/exchange/import", response_model=ImportResult, response_model_by_alias=True, tags=["exchange (WP14)"],
             responses={422: ERRORS[422], 413: {"model": ErrorBody, "description": "The file is larger than 5 MB"}},
             summary="Preview (apply=false, writes nothing) or apply (apply=true: one undoable change, label Import "
                     "'<name>' (N items)) a share file; blocking errors answer 422 with this same body (D-W202, D-W203)")
def exchange_import(body: ExchangeImportRequest, request: Request, c: Read, if_match: IfMatchHeader = None):
    if body.apply and ai_access.client_of(request.headers):      # QoL-22: the AI imports through a previewed batch
        msg = "an AI client imports a share file with a batch (import_share), not here"
        raise ops.OpsError(403, msg, [ops.issue("error", "request", None, "body.apply", msg)], {"ai_access": "batch"})
    if not body.apply:
        return _run_import(c, body)
    with c.state.write_lock:                    # one write request at a time (read, decide, write)
        c.if_match = if_match
        return _run_import(c, body)


async def _share_size_guard(request: Request, call_next):
    """WP16 3a: refuse an oversized import by its Content-Length before the body is read and parsed (the 5 MB check in
    ``_run_import`` measures the parsed file; this one stops a huge request first). 1 MB of room for the decisions."""
    if request.url.path == "/api/exchange/import":
        try:
            size = int(request.headers.get("content-length") or 0)
        except ValueError:
            size = 0
        if size > exchange.MAX_BYTES + 1024 * 1024:
            why = _m("share.too_large", "the share file is larger than 5 MB")
            return JSONResponse(status_code=413, content={"error": why, **why.payload(), "issues": [
                ops.issue("error", "request", None, "body.file", why)]})
    return await call_next(request)


# ----------------------------------------------------------------------------- workspace backups
@router.get("/api/backups", response_model=List[BackupRow], tags=["backups (WP4/WP6)"])
def list_backups(c: Read):
    return [BackupRow(name=b.name, created=b.created, size=b.size, reason=b.reason)
            for b in c.state.require_folder().list_backups()]


@router.post("/api/backups/{name}/restore", response_model=WorkspaceResponse, tags=["backups (WP4/WP6)"],
             summary="Restore a workspace backup (the current state is backed up first); clears undo")
def restore_backup(name: str, c: Write):
    store = c.state.require_folder()
    if store.loaded and not store.etag_matches(c.if_match):
        raise ChangeConflictError(_m("backups.stale", "the workspace changed since it was read (stale etag): reload"),
                                  detail={"etag": store.etag})
    store.restore_backup(name)
    c.state.created()
    c.warn()
    return _workspace_response(c)


# ----------------------------------------------------------------------------- the batch and AI access (QoL-22)
BATCH = ["batch and AI access (QoL-22)"]


class BatchRequest(ApiModel):
    """docs/architecture.md#ai-access: ``ops`` run in order on a working copy; a new item may carry a ``ref``."""
    label: str = Field("", max_length=200, description="What the batch does, in a few words (the undo label; an AI "
                                                       "client's gets the prefix 'Claude: ')")
    ops: List[Dict[str, Any]] = Field(description="The operations, each {op: <name>, ...} (add_session, edit_session, "
                                                  "move_session, delete_session, join_sessions, separate_sessions, "
                                                  "shift_range, scale_km, replace, "
                                                  "set_week, save_workout / save_set / save_plan, delete_workout / "
                                                  "delete_set / delete_plan, archive_plan, apply_plan, shift_plan, "
                                                  "update_from_plan, remove_plan, import_share)")
    strict: bool = Field(False, description="true: any refused operation blocks the apply (the MCP server's default)")


class BatchApplyRequest(ApiModel):
    preview_id: str


class BatchRefusal(OutModel):
    index: int
    op: Optional[str] = None
    error: str
    issues: List[Dict[str, Any]] = []


class BatchPreview(OutModel):
    preview_id: str
    etag: str = Field(description="Send it back as If-Match with the apply")
    expires: DateTimeStr
    athlete: Optional[AthleteBrief] = None
    label: str
    strict: bool
    can_apply: bool = Field(description="Something to write, and (strict) nothing refused")
    summary: Dict[str, Any] = Field(description="sessions / library / plans / week_rows / zones / types counts (and "
                                                "'other' when an import adds anything else) and km_by_week (before, "
                                                "after)")
    diff: List[Dict[str, Any]] = Field(description="ItemDiff rows of the whole batch; calendar rows carry 'session' "
                                                   "(date, Garmin name and km, before and after)")
    issues: List[Dict[str, Any]] = Field(description="Only the issues that are NEW after the batch")
    refused: List[BatchRefusal]
    ops: List[Dict[str, Any]] = Field(description="Each operation's own result (ok, ids made, counts) or its refusal")
    refs: Dict[str, str] = Field({}, description="ref -> the id it stands for in this preview")


class BatchApplyResult(OutModel):
    change: ChangeRow
    etag: str
    label: str
    issues: List[Dict[str, Any]] = Field([], description="The new issues the preview listed")
    backup: Optional[str] = Field(None, description="The backup written before this change")


def _athlete_brief(state: AppState) -> Optional[Dict[str, Any]]:
    a = state.athlete
    return {"id": a.id, "name": a.name, "color": a.color} if a is not None else None


@router.post("/api/batch/preview", response_model=BatchPreview, tags=BATCH,
             responses={422: {"model": ErrorBody, "description": "Over a limit (detail.limit: operations, patches)"}},
             summary="Preview a batch (a read: writes nothing, works read-only): one combined diff, per-week km, only "
                     "the new issues, refusals per operation. Kept 15 minutes (the last 5): apply it by its preview_id")
def batch_preview(body: BatchRequest, request: Request, c: Read):
    state = c.state
    with state.write_lock:                  # the data, its etag and the check describe one state of the workspace
        out, p = batch.build_preview(c.store, body.ops, label=body.label,
                                     actor_ai=bool(ai_access.client_of(request.headers)), strict=body.strict,
                                     today=c.today, now=state.clock(), rng=state.rng, athlete=_athlete_brief(state),
                                     catalogue=lambda: garmin_exercises.entries(
                                         garmin_exercises.load(athletes_mod.cfg_path(state.cfg_dir)), "fr"))
    state.batch_previews.add(p)
    return out


def _preview_gone(why: str, msg: str) -> ops.OpsError:
    return ops.OpsError(409, msg, [ops.issue("error", "request", None, "body.preview_id", msg)], {"preview": why})


@router.post("/api/batch/apply", response_model=BatchApplyResult, tags=BATCH,
             summary="Apply exactly a preview (its preview_id, and its etag in If-Match) as ONE undoable change, backed "
                     "up first. 409 preview expired / for another athlete / stale (preview again); 423 read-only")
def batch_apply(body: BatchApplyRequest, c: Write):
    state = c.state
    store = c.store
    p = state.batch_previews.get(body.preview_id, state.clock())
    if p is None:
        raise _preview_gone("expired", "this preview has expired or is unknown: preview again")
    athlete = state.athlete.id if state.athlete is not None else None
    if p.athlete != athlete:
        raise _preview_gone("athlete", "this preview was made for another athlete: preview again")
    if p.date != c.today.isoformat():
        state.batch_previews.drop(p.id)
        raise _preview_gone("expired", "the date changed since this preview (a day may have frozen): preview again")
    if not p.patches:
        raise _preview_gone("empty", "this preview changes nothing")
    if not p.can_apply:
        raise _preview_gone("refused", "this preview has refused operations (strict): fix them and preview again")
    sent = re.sub(r'^(W/)?"?|"?$', "", (c.if_match or p.etag).strip())
    if sent != p.etag or store.etag != p.etag:
        raise ChangeConflictError("the plan changed since your preview: preview again",
                                  detail={"etag": store.etag, "preview": "stale"})
    res = c.write(p.label, p.patches, backup=REASON_AI_CHANGE, actor=p.actor)
    state.batch_previews.drop(p.id)
    row = next((r for r in store.changes() if r["id"] == res.change_id), None)
    if row is None:                                       # nothing changed after all (cannot happen: same etag)
        raise _preview_gone("empty", "this preview changes nothing any more")
    return BatchApplyResult(change=_change_row(row), etag=res.etag, label=p.label, issues=p.issues, backup=res.backup)


class AiAccess(OutModel):
    mode: Literal["off", "read", "write"] = Field(description="Settings → AI access, per PC (config.json)")
    push: bool = Field(False, description="D-W382: 'Claude can push to Garmin', per PC; it only counts with mode write")
    activity_level: Literal[2, 3] = Field(2, description="The open athlete's settings.ai_activity_level (omitted = 2)")
    last_ai_change: Optional[LastChange] = None
    python: str = Field(description="This PC's Python (the venv the launcher made) for the MCP entry")
    server: str = Field(description="This PC's mcp_server.py")
    desktop_config: Dict[str, Any] = Field(description="The claude_desktop_config.json entry, with this PC's paths")
    code_command: str = Field(description="The 'claude mcp add' line for Claude Code, with this PC's paths")


class AiAccessWrite(ApiModel):
    mode: Optional[Literal["off", "read", "write"]] = Field(None, description="Omitted = unchanged")
    push: Optional[bool] = Field(None, description="Claude can push to Garmin; omitted = unchanged")


def _ai_access(state: AppState) -> AiAccess:
    import sys
    python = sys.executable
    server = str(APP_DIR / "mcp_server.py")
    level = 2
    last = None
    store = state.store
    if store is not None and store.loaded:
        level = store.workspace().settings.ai_activity_level or 2
        row = next((r for r in reversed(store.changes()) if r.get("actor") == ACTOR_AI), None)
        if row is not None:
            last = LastChange(id=row["id"], label=row["label"], by=ACTOR_AI, at=row["time"])
    q = (lambda x: f'"{x}"')
    return AiAccess(mode=ai_access.get_mode(state.cfg_dir), push=ai_access.get_push(state.cfg_dir), activity_level=3 if level == 3 else 2, last_ai_change=last,
                    python=python, server=server,
                    desktop_config={"mcpServers": {"alex-planner": {"command": python, "args": [server]}}},
                    code_command=f"claude mcp add --scope user alex-planner -- {q(python)} {q(server)}")


@router.get("/api/ai-access", response_model=AiAccess, tags=BATCH,
            summary="Settings → AI access: the mode of this PC, the setup snippets with this PC's paths, the last AI "
                    "change")
def get_ai_access(request: Request):
    return _ai_access(get_state(request))


@router.put("/api/ai-access", response_model=AiAccess, tags=BATCH,
            summary="Set AI access for this PC: off, read (read only) or write (read and write), and whether Claude can push "
                    "to Garmin. config.json only; "
                    "not undoable (a setting of this PC, like the athletes)")
def put_ai_access(body: AiAccessWrite, request: Request):
    state = get_state(request)
    with state.write_lock:
        if body.mode is not None:
            ai_access.set_mode(body.mode, state.cfg_dir)
        if body.push is not None:
            ai_access.set_push(body.push, state.cfg_dir)
    return _ai_access(state)


class UiLanguage(ApiModel):
    language: Literal["auto", "en", "fr"] = Field(description="This PC's screen language: auto (the browser decides), en or fr")


@router.get("/api/ui-language", response_model=UiLanguage, tags=["settings (WP4/WP6)"],
            summary="The screen language of this PC (config.json; auto = follow the browser)")
def get_ui_language(request: Request):
    return UiLanguage(language=ui_language.get_language(get_state(request).cfg_dir))


@router.put("/api/ui-language", response_model=UiLanguage, tags=["settings (WP4/WP6)"],
            summary="Set the screen language of this PC: auto, en or fr. config.json only, never the plan; not undoable")
def put_ui_language(body: UiLanguage, request: Request):
    state = get_state(request)
    with state.write_lock:
        ui_language.set_language(body.language, state.cfg_dir)
    return UiLanguage(language=ui_language.get_language(state.cfg_dir))


class UpdateState(OutModel):
    enabled: bool = Field(description="Look for a new version once a day (config.json, per PC)")
    version: str = Field(description="The version that is running")
    latest: Optional[str] = Field(None, description="The latest release at the last check; null = none, or never checked")
    newer: bool = Field(description="``latest`` is newer than ``version``")
    url: Optional[str] = Field(None, description="The page of that release: what changed and the download")
    checked_at: Optional[str] = Field(None, description="The last check that got an answer")
    failed: bool = Field(description="The last check got no answer")
    due: bool = Field(description="On, and a day has passed since the last try")


class UpdateChoice(ApiModel):
    enabled: bool


class UpdateCheckRequest(ApiModel):
    if_due: bool = Field(False, description="true: only when it is on and a day has passed since the last try")


@router.get("/api/updates", response_model=UpdateState, tags=["settings (WP4/WP6)"],
            summary="The update check: the choice of this PC and what the last check found. Asks nobody")
def get_updates(request: Request):
    state = get_state(request)
    return updates.state(athletes_mod.cfg_path(state.cfg_dir), state.clock())


@router.put("/api/updates", response_model=UpdateState, tags=["settings (WP4/WP6)"],
            summary="Look for a new version once a day, or not. config.json only, never the plan; not undoable")
def put_updates(body: UpdateChoice, request: Request):
    state = get_state(request)
    cfg = athletes_mod.cfg_path(state.cfg_dir)
    with state.write_lock:
        updates.set_enabled(body.enabled, cfg)
    return updates.state(cfg, state.clock())


@router.post("/api/updates/check", response_model=UpdateState, tags=["settings (WP4/WP6)"],
             summary="Ask GitHub for the number of the latest release. 200 with 'failed' when there is no answer")
def check_updates(body: UpdateCheckRequest, request: Request):
    state = get_state(request)
    return updates.check(athletes_mod.cfg_path(state.cfg_dir), state.clock(), state.update_fetch, body.if_due)


class AiConversion(OutModel):
    exists: bool
    text: str = Field("", description="The athlete's ai-conversion.md (their own answers for converting plans); "
                                      "empty when there is none")


@router.get("/api/ai-conversion", response_model=AiConversion, tags=BATCH,
            summary="The open athlete's ai-conversion.md, read only (D-W278; writing it is Q6)")
def get_ai_conversion(c: Read):
    path = c.state.require_folder().folder / AI_CONVERSION_FILE
    try:
        return AiConversion(exists=True, text=path.read_text(encoding="utf-8-sig")[:200_000])
    except FileNotFoundError:
        return AiConversion(exists=False)
    except (OSError, UnicodeDecodeError) as e:
        raise ops.bad_request(f"{AI_CONVERSION_FILE} can't be read ({e})", status=500) from None


# ----------------------------------------------------------------------------- Garmin sync (WP12, WP18)
@router.get("/api/garmin/status", response_model=GarminStatus, tags=["garmin (WP12)"],
            summary="Saved login present? Last push, sessions not on Garmin yet (QoL-4). Never calls Garmin")
def garmin_status(c: Read):
    out = garmin_sync.status(c.ws(), c.today, c.state.folder, c.state.garmin_tokens(), _known_exercise(c))
    a = c.state.athlete
    last = c.state.ai_push.last
    out.update(athlete_id=a.id if a else None, athlete_name=a.name if a else None,
               last_push_by_ai=bool(last and last["at"] == out["last_push"]))
    return out


@router.get("/api/garmin/estimates", response_model=GarminEstimates, tags=["garmin (WP12)"],
            summary="WP6b: read Garmin's lactate threshold, race predictions and VO2max (read only; login / 429 errors)")
def garmin_estimates(c: Read):
    return garmin_sync.read_estimates(c.today, c.state.garmin_tokens())


@router.get("/api/garmin/profile-value", tags=["garmin (WP12)"],
            summary="A value of a sport's profile as Garmin has it (the cycling FTP): {sport, path, unit, value, read_on}; "
                    "value null = `message` says why. One read-only request, saves nothing; 404 for a sport without one")
def garmin_profile_value(c: Read, sport: Annotated[str, Query(max_length=40)]):
    module = _sport_module(sport)
    ops.need_enabled(c.ws(), sport)
    if module.garmin_value_call() is None:
        msg = _m("sports.no_garmin_value", "there is no value to read from Garmin for this sport")
        raise ops.OpsError(404, msg, [ops.issue("error", "request", None, "sport", msg)])
    return garmin_sync.read_profile_value(module, c.today, c.state.garmin_tokens())


@router.post("/api/garmin/unlock", response_model=GarminUnlockResult, tags=["garmin (WP12)"],
             summary="QoL-23: the open athlete's Garmin password, kept in memory for this run only (forgotten at a "
                     "switch); 403 wrong password (three tries, then only a new login)")
def garmin_unlock(body: GarminUnlock, request: Request):
    return garmin_sync.unlock(request.app.state.alex.garmin_tokens(), body.password)


@router.post("/api/garmin/account/use-current", response_model=WorkspaceResponse, tags=["garmin (WP12)"],
             dependencies=WRITE,
             summary="QoL-23 D-W248, 'Use this account from now on': clears the Garmin account recorded for this plan "
                     "(a system change); the next push records the account it goes to")
def garmin_account_use_current(c: Write):
    gs = copy.deepcopy(c.ws().garmin_sync)
    if gs.account:
        gs.account = None
        c.write("Use this Garmin account from now on", [Patch(("garmin_sync",), None, M.to_dict(gs))], origin="system")
    return _workspace_response(c)


@router.get("/api/garmin/progress", tags=["garmin (WP12)"],
            summary="What the running Garmin operation is doing now ({active, step, done, total}); the Sync view polls it")
def garmin_progress():
    return garmin_sync.progress()


@router.post("/api/garmin/login", response_model=GarminLoginResult, tags=["garmin (WP12)"],
             summary="The rare re-login into the open athlete's folder (encrypted; account.json written); the "
                     "password is never stored; 429 = wait; 409 no athlete (Garmin off); 422 a refused token folder")
def garmin_login_route(body: GarminLogin, request: Request):
    state: AppState = request.app.state.alex
    a = state.athlete                           # a switch may come while Garmin answers: the login is this athlete's
    tokens = athletes_mod.tokens_for(a, state.cfg_dir)
    res = garmin_sync.login(tokens, body.email, body.password, body.mfa_code, body.new_password)
    if res.get("ok") and tokens is not None and tokens.encrypted and a is not None:
        try:
            with state.write_lock:              # config.json is read and rewritten, as by every other setting
                a = athletes_mod.update(a.id, password=bool(body.new_password), cfg_dir=state.cfg_dir)
                if state.athlete is not None and state.athlete.id == a.id:
                    state.athlete = a
        except (OSError, StoreError):
            pass                        # the file's own header says whether it has a password; this is a cache
    return res


@router.post("/api/garmin/dry-run", response_model=DryRunResult, tags=["garmin (WP12)"],
             summary="Read Garmin and list what push / prune / remove would change; changes nothing")
def garmin_dry_run(body: DryRunRequest, c: Read):
    return garmin_sync.dry_run(c.ws(), c.today, c.state.folder, body.action, body.from_, body.to, body.future_only,
                               body.only_pending, tokens=c.state.garmin_tokens(), known=_known_exercise(c))


def _garmin_execute(c: Ctx, action: str, dry_run_id: str):
    def check_writable():               # lock 423, stale etag / changed on disk 409, before any Garmin call
        c.store.apply_change(ChangeOp("check", []), if_match=c.if_match)

    def save(label, build):             # D-W143: on the workspace as it is now, no If-Match (edits made meanwhile stay)
        res = c.store.apply_built(label, build, origin="system")
        if res is not None:
            c.response.headers["ETag"] = res.etag
            c.warn()

    try:
        return garmin_sync.execute(dry_run_id, action, c.ws(), c.today, c.state.clock(), c.state.folder,
                                   check_writable, save, tokens=c.state.garmin_tokens(), known=_known_exercise(c))
    finally:
        c.store.note_garmin_write()         # WP18a review 4: an undo bringing a session back drops its old link


@router.post("/api/garmin/push", response_model=ExecuteResult, tags=["garmin (WP12)"], dependencies=WRITE,
             summary="Execute the matching push dry-run; stores garmin links + snapshots")
def garmin_push(body: ExecuteRequest, c: Write):
    return _garmin_execute(c, "push", body.dry_run_id)


# ---- D-W380 (docs/architecture.md#push): Claude's push. The same dry run and execute as above, as jobs with an AI's
# limits.
class AiPushPreviewRequest(ApiModel):
    to: Optional[DateStr] = Field(None, description="The last day; default and at most today + 27 days")


class AiPushRunRequest(ApiModel):
    push_id: str


def _ai_push_ctx(c: Ctx) -> Ctx:
    """The setting (D-W382), whoever asks, then one plan for the whole job (an athlete switch refuses its writes)."""
    if not ai_access.get_push(c.state.cfg_dir):
        raise ai_push.refuse(403, ai_push.OFF, "off")
    c.pin()
    c.ws()
    return c


@router.post("/api/ai-push/preview", tags=BATCH,
             summary="Claude's push, step 1: read Garmin and list everything a push from today to `to` would change, as the "
                     "Sync screen does (its settings, deletes of unused plan workouts included). Changes nothing. Waits at "
                     "most 45 s, then {state: running}")
def ai_push_preview(body: AiPushPreviewRequest, c: Read):
    c = _ai_push_ctx(c)
    end = ai_push.end_date(c.today, _date_q(body.to, "to"))
    jobs = c.state.ai_push

    def job() -> Dict[str, Any]:
        c.store.apply_change(ChangeOp("check", []))      # lock 423, changed on disk 409: before any Garmin call
        ws = c.ws()
        if not ws.garmin_sync.last_push:
            raise ai_push.refuse(409, ai_push.FIRST, "first_push")
        out = ai_push.preview_answer(garmin_sync.dry_run(ws, c.today, c.state.folder, "push", None, end.isoformat(),
                                                         tokens=c.state.garmin_tokens(), known=_known_exercise(c)))
        jobs.remember_check(out["push_id"], out["can_push"])
        return out
    return jobs.run("preview", job)


@router.post("/api/ai-push/run", tags=BATCH,
             summary="Claude's push, step 2: run exactly the check `push_id` (10 minutes, once). 409 when the plan changed "
                     "since. Waits at most 45 s, then {state: running}; the push goes on in the app")
def ai_push_run(body: AiPushRunRequest, c: Read):
    c = _ai_push_ctx(c)
    jobs = c.state.ai_push
    jobs.take_check(body.push_id)

    def job() -> Dict[str, Any]:
        res = _garmin_execute(c, "push", body.push_id)
        ws = c.ws()
        out = ai_push.push_answer(res, garmin_sync.pending(ws, c.today, _known_exercise(c))["pending_changes"])
        if ws.garmin_sync.last_push and any(out["done"].values()):
            jobs.last = {"id": body.push_id, "at": ws.garmin_sync.last_push, "added": out["done"]["scheduled"],
                         "removed": out["done"]["unscheduled"], "deleted": out["done"]["deleted"],
                         "complete": out["complete"]}
        return out
    return jobs.run("push", job)


@router.get("/api/ai-push", tags=BATCH,
            summary="Claude's last check or push: {job, state: running | done | failed, …}, or {state: none}. No Garmin call")
def ai_push_state(c: Read):
    job = c.state.ai_push.job
    return job.public() if job is not None else {"state": "none"}


@router.post("/api/garmin/prune", response_model=ExecuteResult, tags=["garmin (WP12)"], dependencies=WRITE)
def garmin_prune(body: ExecuteRequest, c: Write):
    return _garmin_execute(c, "prune", body.dry_run_id)


@router.post("/api/garmin/remove", response_model=ExecuteResult, tags=["garmin (WP12)"], dependencies=WRITE)
def garmin_remove(body: ExecuteRequest, c: Write):
    return _garmin_execute(c, "remove", body.dry_run_id)


@router.post("/api/garmin/pull", response_model=PullResult, tags=["garmin pull (WP18)"],
             summary="WP18a: read Garmin (the ALEX workout listing and the calendar months of the range) and list the runs "
                     "moved or removed there, each with its choices; changes nothing in the plan but last_pull. 409 busy "
                     "/ account_mismatch, 422 range, the login and 429 errors of a dry run")
def garmin_pull(body: PullRequest, c: Read):
    c.pin()                             # R2: an athlete switch from here on makes the write below refuse (409)

    def save(label, build):             # last_pull: a system change; skipped in a read-only window (D-W72)
        try:
            res = c.store.apply_built(label, build, origin="system")
        except StoreError:
            return
        if res is not None:
            c.response.headers["ETag"] = res.etag
            c.warn()
    return garmin_pull_mod.check(c.ws(), c.today, c.state.clock(), body.from_, body.to,
                                 tokens=c.state.garmin_tokens(), save=save)


@router.post("/api/garmin/pull/apply", response_model=PullApplyResult, tags=["garmin pull (WP18)"], dependencies=WRITE,
             summary="WP18a: apply exactly that check, once: backup, the Garmin links made true (a system change), then "
                     "ONE undoable change 'Changes from Garmin (...)'. Garmin is not changed. 409 busy / stale, 422 a "
                     "bad key or action, 423 read-only")
def garmin_pull_apply(body: PullApplyRequest, c: Write):
    def check_writable():               # lock 423, stale etag / changed on disk 409
        c.store.apply_change(ChangeOp("check", []), if_match=c.if_match)

    def save_links(label, build):
        res = c.store.apply_built(label, build, origin="system")
        if res is not None:
            c.response.headers["ETag"] = res.etag

    used = {e.id for e in c.ws().calendar}

    def new_id() -> str:
        v = ops.random_id("c_", used, c.state.rng)
        used.add(v)
        return v
    return garmin_pull_mod.apply(body.pull_id, body.decisions, ws=c.ws, today=c.today, now=c.state.clock(),
                                 check_writable=check_writable, backup=c.store.backup, save_links=save_links,
                                 write=c.write, new_id=new_id)


# ----------------------------------------------------------------------------- Google calendar (QoL-21 G3)
GOOGLE = ["google calendar (QoL-21)"]


class GoogleConnect(ApiModel):
    login_hint: Optional[str] = Field(None, max_length=320, description="The account to preselect at Google (default: "
                                                                       "the account that owns this plan's calendar)")


class GoogleCalendarWrite(ApiModel):
    name: Optional[str] = Field(None, max_length=1000, description="The calendar's name (blank: the current one, else "
                                                                   "\"ALEX – runs\")")
    new: bool = Field(False, description="Create a new calendar even though the plan has one (the calendar was "
                                         "deleted in Google, or use a new calendar in the connected account)")


class GoogleOptions(ApiModel):
    week_notes: Optional[bool] = None
    session_notes: Optional[bool] = None


class GoogleApplyRequest(ApiModel):
    preview_id: str


def _google_aid(state: AppState) -> Optional[str]:
    return state.athlete.id if state.athlete is not None else None


def _google_save(c: Ctx):
    def save(label, build):             # D-W72: a system change on the workspace as it is now (not undoable)
        res = c.store.apply_built(label, build, origin="system")
        if res is not None:
            c.response.headers["ETag"] = res.etag
            c.warn()
    return save


def _google_writable(c: Ctx):
    def check():                        # lock 423, stale etag / changed on disk 409, before any Google call
        c.store.apply_change(ChangeOp("check", []), if_match=c.if_match)
    return check


def _google_call(fn):
    try:
        return fn()
    except google_cal.GoogleError as e:
        raise google_sync.from_google(e) from None


def _google_status(state: AppState) -> Dict[str, Any]:
    ws = state.store.workspace() if state.store is not None and state.store.loaded else None
    etag = state.store.etag if ws is not None else ""
    return google_sync.status(state.cfg_dir, _google_aid(state), ws, state.today(), etag)


@router.get("/api/google/status", tags=GOOGLE,
            summary="{client, connected, account, calendar {id, name, account} | null, last_sync, out_of_date, "
                    "store_available, week_notes, session_notes, account_mismatch, athlete_id}. Never calls Google")
def google_status(request: Request):
    return _google_status(get_state(request))


@router.post("/api/google/client", tags=GOOGLE,
             summary="The Desktop app client JSON as Google Cloud gives it ({installed: {client_id, "
                     "client_secret, token_uri, ...}}), kept encrypted on this PC (one per PC). 422 bad_client / "
                     "folder_refused, 409 no_store. Answers the status")
def google_client_save(body: Dict[str, Any], request: Request):
    state = get_state(request)
    _google_call(lambda: google_cal.save_client(state.cfg_dir, body))
    return _google_status(state)


@router.delete("/api/google/client", tags=GOOGLE,
               summary="Forget the client file and every athlete's Google login on this PC (nothing is sent to Google; "
                       "the calendars stay). Answers the status plus forgotten: [athlete ids]")
def google_client_remove(request: Request):
    state = get_state(request)
    if not google_sync._busy.acquire(blocking=False):
        raise google_sync.error("busy", google_sync.MSG_BUSY)
    try:
        gone = google_cal.remove_client(state.cfg_dir)
        google_sync.reset()
    finally:
        google_sync._busy.release()
    out = _google_status(state)
    out["forgotten"] = gone
    return out


def _app_port(request: Request) -> int:
    """The app's own port (the loopback redirect comes back to it): the Host header's (checked local by the
    middleware), else the listening socket's."""
    if request.url.port:
        return int(request.url.port)
    server = request.scope.get("server") or ()
    if len(server) > 1 and server[1]:
        return int(server[1])
    return 443 if request.url.scheme == "https" else 80


@router.post("/api/google/connect", tags=GOOGLE,
             summary="{auth_url} for the open athlete (the front end opens it in a new tab; the redirect comes "
                     "back to this app's own port). Nothing is sent to Google. 409 not_set_up / no_store / athlete")
def google_connect(request: Request, body: Optional[GoogleConnect] = None):
    state = get_state(request)
    aid = _google_aid(state)
    if aid is None:
        raise google_sync.error("athlete", google_sync.MSG_NO_ATHLETE)
    hint = (body.login_hint if body is not None else None) or ""
    if not hint and state.store is not None and state.store.loaded:
        gc = state.store.workspace().google_calendar
        hint = (gc.account or "") if gc is not None else ""
    url = _google_call(lambda: google_cal.start_login(state.cfg_dir, aid, _app_port(request), login_hint=hint))
    return {"auth_url": url}


def _callback_language(state: AppState, request: Request) -> str:
    """The UI language setting; ``auto`` follows the browser's (French for ``fr*``), as the screens do."""
    lang = ui_language.get_language(state.cfg_dir)
    if lang in ui_language.LANGUAGES:
        return lang
    accept = (request.headers.get("accept-language") or "").strip().lower()
    return "fr" if accept.startswith("fr") else "en"


@router.get("/api/google/callback", tags=GOOGLE, response_class=HTMLResponse,
            summary="Google's loopback redirect (code, state; or error). state checked, one use, 10 minutes; a "
                    "small page in the UI language: 200 connected, 400 refused")
def google_callback(request: Request):
    state = get_state(request)
    r = google_cal.handle_callback(dict(request.query_params), lang=_callback_language(state, request),
                                   now_text=local_timestamp(state.clock()))
    return HTMLResponse(r.html, r.status_code, headers={"Cache-Control": "no-store"})


@router.post("/api/google/disconnect", tags=GOOGLE,
             summary="Revoke this athlete's Google login at Google and forget it on this PC; the calendar and "
                     "google_calendar stay. {ok, revoked, message}")
def google_disconnect(request: Request):
    state = get_state(request)
    aid = _google_aid(state)
    if aid is None:
        raise google_sync.error("athlete", google_sync.MSG_NO_ATHLETE)
    if not google_sync._busy.acquire(blocking=False):
        raise google_sync.error("busy", google_sync.MSG_BUSY)
    try:
        res = _google_call(lambda: google_cal.disconnect(state.cfg_dir, aid))
        google_sync._previews.clear()
        return res
    finally:
        google_sync._busy.release()


@router.post("/api/google/calendar", tags=GOOGLE, dependencies=WRITE,
             summary="{name, new} → create the plan's calendar in the connected account, or rename it "
                     "(an existing id and new false). A system change. 409 account_mismatch / calendar_gone / busy / "
                     "not_connected, 423 read-only. {created, calendar {id, name, account}}")
def google_calendar_create(body: GoogleCalendarWrite, c: Write):
    return google_sync.create_calendar(c.ws(), c.state.cfg_dir, _google_aid(c.state), body.name,
                                       _google_writable(c), _google_save(c), new=body.new)


@router.get("/api/google/calendar", tags=GOOGLE,
            summary="The plan's calendar and how many events it holds on Google (every event, a "
                    "recurring one once), for the remove confirm. A read. 409 no_calendar / account_mismatch / "
                    "calendar_gone / busy. {calendar {id, name, account}, events}")
def google_calendar_info(c: Read):
    return google_sync.calendar_info(c.ws(), c.state.cfg_dir, _google_aid(c.state))


@router.delete("/api/google/calendar", tags=GOOGLE, dependencies=WRITE,
               summary="Delete the plan's calendar and its events from Google (the screen confirms first), then "
                       "clear its id (a system change). 409 no_calendar / account_mismatch / busy, 423 read-only. "
                       "{removed, already_gone, name}")
def google_calendar_remove(c: Write):
    return google_sync.remove_calendar(c.ws(), c.state.cfg_dir, _google_aid(c.state), _google_writable(c),
                                       _google_save(c))


@router.put("/api/google/options", tags=GOOGLE, dependencies=WRITE,
            summary="The Week notes / Session notes checkboxes (google_calendar.week_notes, session_notes), a "
                    "system change; no Google call. 423 read-only. Answers the status")
def google_options(body: GoogleOptions, c: Write):
    _google_writable(c)()
    google_sync.set_options(c.ws(), body.week_notes, body.session_notes, _google_save(c))
    return _google_status(c.state)


@router.post("/api/google/preview", tags=GOOGLE,
             summary="Read Google and list what Update Google calendar would do; changes nothing (works "
                     "read-only). {preview_id, rows [{kind add|move|change|edited|remove, key, what session|week, ref, "
                     "date, time, title, reason, before?}], counts, foreign, calendar, range, nothing_to_do}")
def google_preview(c: Read):
    return google_sync.preview(c.ws(), c.today, c.state.cfg_dir, _google_aid(c.state))


@router.post("/api/google/apply", tags=GOOGLE, dependencies=WRITE,
             summary="Run exactly that preview, once. {counts {added, changed, removed}, errors, stopped "
                     "(null | conflict | rate_limited | offline | reconnect | error), message, last_sync}. 409 stale / "
                     "busy / account_mismatch, 423 read-only")
def google_apply(body: GoogleApplyRequest, c: Write):
    return google_sync.apply(body.preview_id, c.ws(), c.today, c.state.clock(), c.state.cfg_dir,
                             _google_aid(c.state), _google_writable(c), _google_save(c))


@router.get("/api/progress", tags=GOOGLE,
            summary="What the running Garmin or Google operation is doing ({active, source garmin|google, step, "
                    "done, total}); GET /api/garmin/progress stays for Garmin")
def any_progress():
    g = garmin_sync.progress()
    if g.get("active"):
        return dict(g, source="garmin")
    return google_sync.progress()


# ----------------------------------------------------------------------------- Garmin account tools (WP19)
ACCOUNT = ["garmin account (WP19)"]


def _account_folder(c: Ctx) -> FsPath:
    """The Garmin account tools need a data folder (backups, the cache), not an open plan."""
    if c.state.store is None or c.state.folder is None:
        msg = _m("garmin.account_needs_folder",
                 "Choose a data folder first: the Garmin account tools keep their backups and the library cache there.")
        raise ops.OpsError(409, msg, [ops.issue("error", "request", None, None, msg)], {"setup": "data_folder"})
    return FsPath(c.state.folder)


def _open_plan(c: Ctx) -> Optional[M.Workspace]:
    """The open plan (its session links), or None: no workspace in the folder, or it can't be read."""
    st = c.state.store
    return st.workspace() if st is not None and st.loaded else None


def _account_guard(c: Ctx) -> Dict[str, Any]:
    """D-W248 for the account tab's delete and restore: the Garmin account the open plan was sent to, if any."""
    ws = _open_plan(c)
    a = c.state.athlete
    return {"expect_account": ws.garmin_sync.account if ws is not None else None,
            "who": a.name if a is not None else "this athlete"}


def _garmin_prefix(c: Ctx, folder: FsPath) -> str:
    ws = _open_plan(c)
    if ws is not None and ws.settings.garmin_prefix:
        return ws.settings.garmin_prefix
    cache = garmin_library.load_cache(folder)
    return (cache or {}).get("prefix") or garmin_tools.DEFAULT_PREFIX


def _outside_app(value: str, field_: str) -> FsPath:
    """An absolute folder outside the app folder (D-W184), however it is spelled: the Windows long-path and device
    prefixes, case, "..", links and a UNC path to the same disk are all seen through (``garmin_tools.inside_folder``)."""
    p = FsPath(value).expanduser()
    if not p.is_absolute():
        raise ops.bad_request(_m("garmin.folder_not_absolute", "give an absolute folder"), field_)
    plain = garmin_tools.plain_path(p)
    if garmin_tools.inside_folder(plain, APP_DIR):
        raise ops.bad_request(_m("garmin.backup_in_app_folder",
                                 "Garmin backups never go in the app folder: choose a folder outside it"),
                              field_)
    return plain


def _library_filters(q, source, scheduled, created_before, used_after, unused_since, sort, desc,
                     hide_garmin_managed=False) -> Dict[str, Any]:
    return dict(q=q, source=source, scheduled=scheduled, created_before=created_before, used_after=used_after,
                unused_since=unused_since, hide_garmin_managed=hide_garmin_managed, sort=sort, desc=desc)


LibrarySort = Literal["name", "created", "updated", "last_scheduled", "next_scheduled"]


@router.post("/api/garmin/library/refresh", response_model=LibraryRefreshResult, tags=ACCOUNT,
             summary="Read every workout's listing and the calendar (default today ± 1 year) into the library cache")
def garmin_library_refresh(body: RefreshRequest, c: Read):
    folder = _account_folder(c)
    return garmin_library.refresh(folder, _garmin_prefix(c, folder), c.today, c.state.clock(),
                                  _date_q(body.calendar_from, "calendar_from"), _date_q(body.calendar_to, "calendar_to"),
                                  tokens=c.state.garmin_tokens())


@router.get("/api/garmin/library", response_model=LibraryPage, tags=ACCOUNT,
            summary="A page (200 rows) of the library cache, filtered (presets); never calls Garmin")
def garmin_library_page(c: Read,
                        q: Optional[str] = Query(None, description="Name contains (case-insensitive)"),
                        source: Optional[Source] = None,
                        scheduled: Optional[bool] = Query(None, description="false: no calendar date in the range"),
                        created_before: Optional[str] = Query(None, pattern=r"^\d{4}-\d{2}-\d{2}$",
                                                              description="Created before this day"),
                        used_after: Optional[str] = Query(None, pattern=r"^\d{4}-\d{2}-\d{2}$",
                                                          description="A calendar date on or after this day"),
                        unused_since: Optional[str] = Query(None, pattern=r"^\d{4}-\d{2}-\d{2}$",
                                                            description="No calendar date on or after this day"),
                        hide_garmin_managed: bool = Query(False, description="Leave Garmin-managed workouts out "
                                                          "(unless source=garmin_managed)"),
                        sort: LibrarySort = "name", desc: bool = False, page: int = Query(1, ge=1)):
    folder = _account_folder(c)
    return garmin_library.page(folder, _open_plan(c), c.today, page,
                               **_library_filters(q, source, scheduled, created_before, used_after, unused_since,
                                                  sort, desc, hide_garmin_managed))


@router.get("/api/garmin/library/ids", response_model=LibraryIds, tags=ACCOUNT,
            summary="Every id of a filter, across pages (select all filtered); Garmin-managed left out unless asked")
def garmin_library_ids(c: Read, q: Optional[str] = None, source: Optional[Source] = None,
                       scheduled: Optional[bool] = None,
                       created_before: Optional[str] = Query(None, pattern=r"^\d{4}-\d{2}-\d{2}$"),
                       used_after: Optional[str] = Query(None, pattern=r"^\d{4}-\d{2}-\d{2}$"),
                       unused_since: Optional[str] = Query(None, pattern=r"^\d{4}-\d{2}-\d{2}$"),
                       hide_garmin_managed: bool = False, include_garmin_managed: bool = False):
    folder = _account_folder(c)
    return garmin_library.all_ids(folder, _open_plan(c), c.today, include_garmin_managed,
                                  **_library_filters(q, source, scheduled, created_before, used_after, unused_since,
                                                     "name", False, hide_garmin_managed))


@router.get("/api/garmin/library/{workout_id}", response_model=LibraryDetail, tags=ACCOUNT,
            summary="One workout's normalised steps from memory or a backup; never calls Garmin (steps null: unknown)")
def garmin_library_detail(workout_id: int, c: Read, lang: Optional[Literal["en", "fr"]] = None):
    folder = _account_folder(c)
    return _exercise_names(c, garmin_library.detail(folder, workout_id, _garmin_prefix(c, folder)), lang)


def _exercise_names(c: Ctx, detail: Dict[str, Any], lang: Optional[str]) -> Dict[str, Any]:
    """``exercises`` beside the steps of a workout that has some (garmin-format.md#reading-back): ``[{category, key,
    name}]``, the names of the copy of Garmin's list in ``lang`` (default the screens' language). Other workouts get no
    such key."""
    def pairs(steps: Sequence[M.NormStep]) -> List[Tuple[str, Optional[str]]]:
        return [p for s in steps for p in ([(s.exercise.category, s.exercise.key)] if s.exercise else [])
                + pairs(s.steps or [])]
    found = pairs([s if isinstance(s, M.NormStep) else M.from_dict(M.NormStep, s) for s in detail["steps"] or []])
    if not found:
        return detail
    language = lang or ui_language.get_language(c.state.cfg_dir)
    data = garmin_exercises.load(athletes_mod.cfg_path(c.state.cfg_dir))
    return {**detail, "exercises": garmin_exercises.names_of(data, found, "fr" if language == "fr" else "en")}


@router.post("/api/garmin/library/{workout_id}/read", response_model=LibraryDetail, tags=ACCOUNT,
             summary="Read one workout's steps from Garmin (one call, through the busy lock); changes nothing")
def garmin_library_read(workout_id: int, c: Read, lang: Optional[Literal["en", "fr"]] = None):
    folder = _account_folder(c)
    return _exercise_names(c, garmin_library.read_detail(folder, workout_id, _garmin_prefix(c, folder),
                                                         tokens=c.state.garmin_tokens()), lang)


@router.post("/api/garmin/backup", response_model=GarminBackupResult, tags=ACCOUNT,
             summary="Back up everything, the ALEX workouts or the given ids (read-only; reason 'manual')")
def garmin_backup(body: GarminBackupRequest, c: Read):
    folder = _account_folder(c)
    out = _outside_app(body.folder, "body.folder") if body.folder else None
    return garmin_library.take_backup(folder, _garmin_prefix(c, folder), c.today, body.scope, body.ids,
                                      _date_q(body.calendar_from, "calendar_from"),
                                      _date_q(body.calendar_to, "calendar_to"), out, tokens=c.state.garmin_tokens())


@router.get("/api/garmin/backups", response_model=List[BackupFileRow], tags=ACCOUNT,
            summary="The Garmin backup files (garmin-backups/ or another folder), newest first, with their reason")
def garmin_backups(c: Read, folder: Optional[str] = Query(None, description="Another folder (absolute)")):
    data = _account_folder(c)
    other = None
    if folder:
        # a network or device path isn't even looked at: opening one makes Windows sign in to that computer
        if folder.strip().replace("/", "\\").startswith("\\\\"):
            raise ops.bad_request(_m("garmin.folder_on_network", "give a folder on this computer, not a network path"),
                                  "folder")
        other = FsPath(folder).expanduser()
        if not other.is_absolute() or not other.is_dir():
            raise ops.bad_request(_m("garmin.folder_not_found", "give an existing absolute folder"), "folder")
    return garmin_library.list_backups(data, other)


@router.post("/api/garmin/backups/inspect", response_model=InspectPage, tags=ACCOUNT,
             summary="The table of a backup file (all rows), with whether the account has each one now (no Garmin call)")
def garmin_backups_inspect(body: InspectRequest, c: Read):
    return garmin_library.inspect(_account_folder(c), body.file, _open_plan(c), c.today)


@router.post("/api/garmin/restore/dry-run", response_model=RestoreDryRunResult, tags=ACCOUNT,
             summary="What restoring these ids from a backup would change on Garmin; changes nothing")
def garmin_restore_dry_run(body: RestoreRequest, c: Read):
    return garmin_library.restore_dry_run(_account_folder(c), body.file, body.ids, body.reschedule, c.today,
                                          tokens=c.state.garmin_tokens())


@router.post("/api/garmin/restore", response_model=RestoreResult, tags=ACCOUNT,
             summary="Run the restore dry run once: uploads, then schedules; stops at the first error or 429")
def garmin_restore(body: ExecuteRequest, c: Read):
    return garmin_library.restore_execute(_account_folder(c), body.dry_run_id, c.state.clock(),
                                          tokens=c.state.garmin_tokens(), **_account_guard(c))


@router.post("/api/garmin/delete/dry-run", response_model=DeleteDryRunResult, tags=ACCOUNT,
             summary="Re-read these ids on Garmin and list what a delete would do; changes nothing")
def garmin_delete_dry_run(body: DeleteDryRunRequest, c: Read):
    folder = _account_folder(c)
    return garmin_library.delete_dry_run(folder, _open_plan(c), c.today, _garmin_prefix(c, folder), body.ids,
                                         body.include_garmin_managed, tokens=c.state.garmin_tokens())


@router.post("/api/garmin/delete", response_model=GarminDeleteResult, tags=ACCOUNT,
             summary="Delete exactly the dry-run's IDs; backup of those IDs first; typed phrase when > 10")
def garmin_delete(body: DeleteExecuteRequest, c: Read):
    c.pin()                             # R2: an athlete switch from here on makes the writes below refuse (409)
    folder = _account_folder(c)
    check_writable = save = None
    if _open_plan(c) is not None:
        def check_writable():           # lock 423 / changed on disk 409, before any Garmin call
            c.store.apply_change(ChangeOp("check", []))

        def save(label, build):         # D-W221: one system change on the workspace as it is now (not undoable)
            res = c.store.apply_built(label, build, origin="system")
            if res is not None:
                c.response.headers["ETag"] = res.etag
                c.warn()
    try:
        return garmin_library.delete_execute(folder, body.dry_run_id, body.confirm_phrase, c.today, check_writable,
                                             save, body.read_again, tokens=c.state.garmin_tokens(), **_account_guard(c))
    finally:
        if _open_plan(c) is not None:
            c.store.note_garmin_write()     # WP18a review 4: an undo bringing a session back drops its old link


# ----------------------------------------------------------------------------- planned vs done: reading activities (QoL-18 B2)
ACTIVITIES = ["activities (QoL-18)"]


class ActivitiesReadRequest(ApiModel):
    from_: Optional[DateStr] = Field(
        None, alias="from", description="The first day to read. Default: 3 days before the last read day, else 28 days "
                                        "ago (the first read). Required for a backfill")
    to: Optional[DateStr] = Field(None, description="The last day to read; default today (never later)")
    details: Literal["new", "backfill"] = Field(
        "new", description="new: every run in the range gets its full activity; backfill: every run of the range "
                           "without it (oldest first), the last read day does not move")


class ActivitiesReadResult(OutModel):
    """What a read did. ``stopped`` is set when it ended early (cancelled, rate_limited, login_required, error): what was
    read is kept, ``last_activities_read`` only moved to the last day read completely."""
    from_: str = Field(alias="from")
    to: str
    mode: Literal["new", "backfill"]
    read_at: DateTimeStr
    listed: int = Field(description="Activities Garmin listed in the range")
    runs: int
    others: int = Field(description="Not runs: kept as a summary row only")
    added: int
    updated: int = Field(description="Listed activities that changed on Garmin since the last read")
    removed: int = Field(description="Activities Garmin no longer has: out of the index, file deleted, link cleared")
    unlinked: int = Field(description="Sessions whose link to a removed activity was cleared")
    linked: int = Field(0, description="Sessions given an automatic link to an activity by this read")
    detail_fetched: int
    detail_failed: int
    remaining: int = Field(description="Runs of the range still without full detail (a backfill: ask again)")
    without_detail: int = Field(description="Runs of the whole cache without full detail")
    stopped: Optional[Literal["cancelled", "rate_limited", "login_required", "error"]] = None
    message: Optional[str] = None
    last_activities_read: Optional[DateStr] = None
    list_lost: bool = Field(False, description="The list of the activities read before was damaged or gone: at least the last "
                                               "28 days were read again; older ones come back with a read from an older day")


@router.post("/api/activities/read", response_model=ActivitiesReadResult, tags=ACTIVITIES,
             summary="Read the completed activities from Garmin into the cache (a range, runs get full detail); "
                     "backfill: every older run left, in one call. Progress on GET /api/garmin/progress, Cancel on "
                     "POST /api/activities/read/cancel")
def activities_read_route(body: ActivitiesReadRequest, c: Read):
    c.pin()                             # R2: an athlete switch from here on makes the writes below refuse (409)
    c.ws()                                                 # a plan must be open: the last read day lives in it
    folder = _account_folder(c)

    def check_writable():               # lock 423 / changed on disk 409, before any Garmin call
        c.store.apply_change(ChangeOp("check", []))

    def save(label, build):             # one system change on the workspace as it is now (not undoable)
        res = c.store.apply_built(label, build, origin="system")
        if res is not None:
            c.response.headers["ETag"] = res.etag
            c.warn()
    return activities_read.read(c.ws(), c.today, c.state.clock(), folder, frm=_date_q(body.from_, "from"),
                                to=_date_q(body.to, "to"), details=body.details, tokens=c.state.garmin_tokens(),
                                check_writable=check_writable, save=save)


@router.post("/api/activities/read/cancel", tags=ACTIVITIES,
             summary="Stop the running read after the activity it is on; what was read is kept. {cancelling: false} "
                     "when none is running")
def activities_read_cancel(c: Read):
    return activities_read.cancel()


@router.delete("/api/activities/details", tags=ACTIVITIES,
               summary="Forget activity details (the open athlete): deletes garmin-cache/activities/; the index, the "
                       "links and the headline fields stay. 409 while a Garmin operation runs")
def activities_forget_details(c: Read):
    return activities_read.forget_details(_account_folder(c))


# ----------------------------------------------------------------------------- planned vs done: the read routes, links (QoL-18 B4)
# None of these calls Garmin but ``POST /api/activities/{id}/fetch``: they answer from the workspace and the athlete's cache.
def _planned(engine: Engine, entry: M.CalendarEntry) -> Tuple[Optional[float], Optional[float]]:
    """The session's estimated time and km, only for one without a planned distance (the only case a status needs them)."""
    if matching.planned_km(entry):
        return None, None
    plan = planned_done.plan_side(engine, entry)
    return plan["duration_s_estimate"], plan["distance_km"]


def _index(c: Ctx) -> Optional[Dict[str, Any]]:
    """The open athlete's activity index (None when never read, or when the cache can't be read: it is disposable)."""
    folder = c.state.folder
    if folder is None:
        return None
    try:
        return activities_cache.read_index(folder)
    except activities_cache.CacheError:
        return None


def _index_rows(c: Ctx) -> List[Dict[str, Any]]:
    """The open athlete's activity index rows (none when never read, or when the cache can't be read)."""
    return list((_index(c) or {}).get("activities") or [])


def _read_range(c: Ctx) -> matching.ReadRange:
    """The days activities were actually read (the index's ``range``), None when never read: a past session with no link
    is "missed" only inside it (QoL-18 review)."""
    return matching.read_range_of(_index(c))


def _with_done(c: Ctx, ws: M.Workspace, rows: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """``GET /api/weeks``: the done fields (D-W268) from the index and the links: ``done_km`` and ``done_time_sec``
    count every run of the week (linked or extra, Q5), ``done_sessions`` the linked sessions, ``extra_km`` the runs no
    session took; and the same per sport, in ``sports``."""
    if not rows:
        return rows
    totals = _done_weeks(c, ws, [r["week_start"] for r in rows])
    for r in rows:
        t = totals.get(r["week_start"]) or {}
        r.update(done_km=t.get("done_km", 0), done_time_sec=t.get("done_time_s", 0),
                 done_sessions=t.get("done_sessions", 0), extra_km=t.get("extra_km", 0),
                 sports=_sports_with_done(ws, r["sports"], [t.get("by_sport") or {}]))
    return rows


def _done_weeks(c: Ctx, ws: M.Workspace, week_starts: Sequence[str]) -> Dict[str, Dict[str, Any]]:
    engine = Engine(ws)
    lo = dt.date.fromisoformat(min(week_starts))
    hi = dt.date.fromisoformat(max(week_starts)) + dt.timedelta(days=6)
    known: Dict[str, Tuple[Optional[float], Optional[float]]] = {}

    def planned(e: M.CalendarEntry) -> Tuple[Optional[float], Optional[float]]:
        if e.id not in known:
            known[e.id] = _planned(engine, e)
        return known[e.id]
    return {w["week_start"]: w for w in matching.week_totals(ws.calendar, _index_rows(c), lo, hi, c.today,
                                                             plan_s=lambda e: planned(e)[0],
                                                             read_range=_read_range(c), sports=enabled_keys(ws.profile),
                                                             plan_km=lambda e: planned(e)[1])}


def _sports_with_done(ws: M.Workspace, planned: List[Dict[str, Any]],
                      weeks: Sequence[Dict[str, Dict[str, Any]]]) -> List[Dict[str, Any]]:
    """The per-sport rows of a week or a phase with what was done in its ``weeks`` (``week_totals``' ``by_sport``); a sport
    done but not planned gets a row too."""
    done: Dict[str, Dict[str, Any]] = {}
    for week in weeks:
        for k, v in week.items():
            sums = done.setdefault(k, dict.fromkeys(v, 0))
            for f in sums:
                sums[f] += v[f]
    rows = {r["sport"]: {f: r[f] for f in ("workouts", "quality", "km", "time_sec")} for r in planned}
    for k in done:
        rows.setdefault(k, {"workouts": 0, "quality": 0, "km": 0.0, "time_sec": 0.0})
    out = ops.sport_rows(ws, rows)
    for r in out:
        d = done.get(r["sport"])
        if d:
            digits = matching.km_decimals(r["sport"])
            r.update(done_km=round(d["done_km"], digits), done_time_sec=d["done_time_s"], done_sessions=d["done_sessions"],
                     extra_km=round(d["extra_km"], digits),
                     done_total=ops.sport_total(ws, r["sport"], d["done_time_s"], d["done_km"]))
    return out


def _phases_with_done(c: Ctx, ws: M.Workspace, rows: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """``GET /api/weeks/phases``: what was done in each phase, per sport."""
    if rows:
        totals = _done_weeks(c, ws, [w for r in rows for w in r["week_starts"]])
        for r in rows:
            r["sports"] = _sports_with_done(ws, r["sports"], [(totals.get(w) or {}).get("by_sport") or {}
                                                             for w in r["week_starts"]])
    return rows


class ActivityRow(OutModel):
    """An index row of the activity cache with what links it to the plan."""
    id: int
    name: Optional[str] = None
    type: Optional[str] = None
    start_local: Optional[str] = None
    distance_m: Optional[float] = None
    duration_s: Optional[float] = None
    moving_s: Optional[float] = None
    avg_hr: Optional[float] = None
    max_hr: Optional[float] = None
    elev_gain_m: Optional[float] = None
    detail: Literal["none", "full", "failed"] = Field(description="Whether the full activity is in the cache")
    workout_id: Optional[int] = None
    entry: Optional[str] = Field(None, description="The id of the session linked to this activity, else null")
    status: Literal["linked", "extra", "other"] = Field(
        description="linked (a session took it), extra (a run no session took), other (not a run: never linked)")


def _activity_row(row: Dict[str, Any], linked: Dict[int, str], sports: Sequence[str]) -> Dict[str, Any]:
    out = {**row, "entry": linked.get(row["id"]), "status": matching.activity_status(row, set(linked), sports)}
    if len(sports) > 1:                  # WP17: which of the sports in use accepts its type (the screens filter by it)
        out["sport"] = matching.activity_sport(row, sports)
    return out


def _linked_entries(ws: M.Workspace) -> Dict[int, str]:
    return {e.actual.activity_id: e.id for e in ws.calendar if matching.is_linked(e.actual)}


@router.get("/api/activities", response_model=List[ActivityRow], tags=ACTIVITIES,
            summary="The activity index (from the cache, no Garmin call), the activities whose day is `from`..`to` "
                    "inclusive (default all), oldest first: each row with `entry` (the session linked to it) and `status`")
def list_activities(c: Read, from_: Annotated[Optional[str], Query(alias="from")] = None, to: Optional[str] = None):
    start, end = _date_q(from_, "from"), _date_q(to, "to")
    if start and end and start > end:
        raise ops.bad_request(_m("activities.from_after_to", "'from' {start} is after 'to' {end}", start=start.isoformat(),
                                 end=end.isoformat()), "from")
    ws = c.ws()
    linked, sports = _linked_entries(ws), enabled_keys(ws.profile)
    return [_activity_row(r, linked, sports) for r in _index_rows(c)
            if (start is None or (matching.activity_day(r) or "") >= start.isoformat())
            and (end is None or (matching.activity_day(r) or "") <= end.isoformat())]


# ---- QoL-22 (D-W280): what an AI gets of the plan's activities. Declared before ``/api/activities/{id}`` so that "ai" is
# not read as an id. The app builds the stripped answer itself (alex/ai_activities.py); no Garmin call.
AI_ACTIVITY_PER_MINUTE = 10                              # get_activity answers
AI_STEPS_DAYS = 31                                       # planned steps are in a list answer for up to this many days
AI_VIEWS = Literal["planned_vs_done", "activities", "activity", "fitness"]
AI_UNKNOWN_ID = ("unknown activity id: ids (act_1, act_2…) come from a list answer: ask for the list "
                 "(get_activities or get_planned_vs_done), then use an id from it")
AI_STALE_ID = ("{id} is from an older answer (the app keeps the ids of the last {keep} list answers of the open "
               "athlete): ask for the list again (get_activities or get_planned_vs_done), then use an id from it")


def _ai_rate(state: AppState) -> None:
    """At most ``AI_ACTIVITY_PER_MINUTE`` single-activity answers a minute (429)."""
    now = time.monotonic()
    recent = [t for t in state.ai_activity_calls if now - t < 60]
    if len(recent) >= AI_ACTIVITY_PER_MINUTE:
        state.ai_activity_calls = recent
        msg = f"at most {AI_ACTIVITY_PER_MINUTE} single activities a minute: wait a little, or ask for the list"
        raise ops.OpsError(429, msg, [ops.issue("error", "request", None, None, msg)], {"ai": "rate"})
    state.ai_activity_calls = recent + [now]


def _unknown_ai_id(why: str = "unknown", name: Optional[str] = None) -> ops.OpsError:
    """404: an id never given (``unknown_id``), or one from an answer no longer kept (``stale_id``, Fix pack 2 R11)."""
    msg = (AI_STALE_ID.format(id=str(name).strip().lower(), keep=ai_activities.KEEP_ANSWERS) if why == "stale"
           else AI_UNKNOWN_ID)
    return ops.OpsError(404, msg, [ops.issue("error", "request", None, "activity", msg)],
                        {"activity": "stale_id" if why == "stale" else "unknown_id"})


def _ai_ids(state: AppState) -> ai_activities.ActivityIds:
    if state.ai_activity_ids is None:
        state.ai_activity_ids = ai_activities.ActivityIds()
    return state.ai_activity_ids


@router.get("/api/activities/ai", tags=BATCH,
            summary="What an AI may see of the activities (QoL-22, D-W280), built here so nothing stripped ever leaves "
                    "the app: `view=planned_vs_done` (`from`, `to`, optional `steps`), `view=activities` (`from`, `to`) "
                    "`view=activity` (`activity` = an `act_N` of a recent list answer, optional `series=true`) or "
                    "`view=fitness` (D-W351: the max HR log and the race-time predictor, days counted from today at level 3, no names; "
                    "`sport` for another sport's max HR log). The "
                    "athlete's level (Settings → AI access: 2 training only, 3 less detail) applies; `level` may only be "
                    "stricter. Never coordinates, titles, notes, device or Garmin ids; ids are `act_N`, never reused, kept for the last 5 "
                    "list answers; at most 53 weeks, 10 single activities a minute. No Garmin call")
def ai_activities_route(c: Read, view: AI_VIEWS = "planned_vs_done",
                        from_: Annotated[Optional[str], Query(alias="from")] = None, to: Optional[str] = None,
                        level: Optional[int] = None, steps: Optional[bool] = None, activity: Optional[str] = None,
                        series: bool = False,
                        sport: Annotated[Optional[str], Query(max_length=40, description="view=fitness only")] = None):
    ws = c.ws()
    setting = ai_activities.setting_level(ws)
    try:
        lvl = ai_activities.effective_level(setting, level)
    except ValueError as e:
        raise ops.bad_request(str(e), "level") from None
    note = (f"you asked for level {level}, but the setting in the app is level {setting}: level {lvl} applies"
            if level is not None and level < lvl else None)
    rows = _index_rows(c)
    folder = c.state.folder
    ids = _ai_ids(c.state)
    if view == "fitness":                                # tools T4 (D-W351): reads only, the same level rules
        log = fitness.max_hr_log(ws, folder, c.today, "12m", sport)
        pred = fitness.predict(ws, folder, c.today, sport=sport) if fitness.has_predictor(log["sport"]) else None
        num = ids.answer(c.today, folder)
        out = ai_activities.fitness_estimates(log, pred, level=lvl, when=ai_activities.When(lvl, c.today), num=num, note=note,
                                              sport=log["sport"] if sport or pred is None else None)
        ids.keep(num)                                    # get_activity takes the act_N ids of this answer too
        return out
    if view == "activity":
        num, real, why = ids.find(activity, folder)
        if num is None or real is None:
            raise _unknown_ai_id(why, activity)
        _ai_rate(c.state)
        row, rec = planned_done.load(folder, real, {"activities": rows})
        if row is None:
            raise _unknown_ai_id()
        return ai_activities.activity(ws, real, row, rec, level=lvl, when=ai_activities.When(lvl, num.origin), num=num,
                                      with_series=series, note=note)
    start, end = _date_q(from_, "from"), _date_q(to, "to")
    if start is None or end is None:
        raise ops.bad_request("'from' and 'to' are both required (YYYY-MM-DD)", "from" if start is None else "to")
    if start > end:
        raise ops.bad_request(f"'from' {start} is after 'to' {end}", "from")
    if (end - start).days > ai_activities.MAX_WEEKS * 7:
        raise ops.bad_request(f"at most {ai_activities.MAX_WEEKS} weeks per call: ask for a shorter range", "to")
    num = ids.answer(start, folder)
    if view == "activities":
        out = ai_activities.activities(ws, start, end, rows, level=lvl, num=num, note=note)
    else:
        def load(aid: int) -> Optional[Dict[str, Any]]:
            return planned_done.load(folder, aid, {"activities": rows})[1]
        out = ai_activities.planned_vs_done(
            ws, start, end, c.today, rows, load, level=lvl, read_range=_read_range(c), num=num, note=note,
            steps=steps if steps is not None else (end - start).days <= AI_STEPS_DAYS)
    ids.keep(num)                                        # the ids this answer gave: get_activity takes them
    return out


#: What an AI is told when Garmin refuses or a read stops: fixed texts, because the app's own can name the Garmin
#: account or hold a Garmin address with an activity id.
AI_READ_WHY = {
    "locked": "the Garmin login is locked with a password: the user unlocks it in the app (Sync), then ask again",
    "login_required": "the app has no working Garmin login: the user logs in again in the app (Sync), then ask again",
    "rate_limited": "Garmin is refusing requests for now (too many): wait at least 15 minutes before another sync",
    "busy": "another Garmin operation is running in the app: wait for it to finish, then ask again",
    "account_mismatch": "the Garmin login is not the account this plan was used with: the user checks it in the app (Sync)",
    "no_athlete": "Garmin is off: no athlete is open in the app",
    "cancelled": "the user cancelled the read in the app",
}
AI_READ_ERROR = "Garmin answered with an error: try again later, or the user reads it in the app (Sync, Read activities)"


class AiReadRequest(ApiModel):
    level: Optional[int] = Field(None, description="2 or 3; only a stricter level than the setting has an effect")


@router.post("/api/activities/ai/read", tags=BATCH,
             summary="An AI asks for a read of the recent activities from Garmin (D-W373): the last read day and the "
                     "3 days before it, to today (28 days the first time). The same read as `POST /api/activities/read`; "
                     "the answer holds counts only: no dates, names, ids or Garmin's own error texts. Nothing is written to "
                     "Garmin")
def ai_activities_read_route(body: AiReadRequest, c: Read):
    ws = c.ws()
    try:
        lvl = ai_activities.effective_level(ai_activities.setting_level(ws), body.level)
    except ValueError as e:
        raise ops.bad_request(str(e), "level") from None
    try:
        res = activities_read_route(ActivitiesReadRequest(), c)
    except ops.OpsError as e:
        kind = (e.detail or {}).get("garmin")
        if kind is None:                                 # the lock (423), changed on disk (409): not Garmin's words
            raise
        msg = AI_READ_WHY.get(kind, AI_READ_ERROR)
        raise ops.OpsError(e.status, msg, [ops.issue("error", "request", None, None, msg)], {"garmin": kind}) from None
    stopped = res["stopped"]
    out = {"kind": ai_activities.KIND, "view": "read", "level": lvl,
           "list_up_to_date": True,                      # the listing is complete whenever the read answers at all
           "complete": stopped is None and not res["detail_failed"],
           **{k: res[k] for k in ("added", "updated", "removed", "linked", "detail_fetched", "detail_failed")}}
    if stopped:
        out["stopped"], out["why"] = stopped, AI_READ_WHY.get(stopped, AI_READ_ERROR)
    if res["list_lost"]:                                 # said only when it happened: older days may now look empty
        out["list_lost"] = True
    return out


def _cached_activity(c: Ctx, activity_id: int) -> Tuple[Dict[str, Any], Dict[str, Any]]:
    """The index row and the cached full activity; 404 for an unknown activity or one without its detail (``fetch`` it)."""
    c.ws()
    row = next((r for r in _index_rows(c) if r.get("id") == activity_id), None)
    if row is None:
        raise ops.not_found("activity", str(activity_id))
    try:
        rec = activities_cache.read_activity(c.state.folder, activity_id)
    except activities_cache.CacheError:
        rec = None
    if rec is None:
        msg = _m("activities.no_detail", "activity {id} has no cached detail (detail: {detail}): fetch it with "
                 "POST /api/activities/{id}/fetch", id=str(activity_id), detail=str(row.get("detail")))
        raise ops.OpsError(404, msg, [ops.issue("error", "request", str(activity_id), None, msg)],
                           {"activity": "no_detail", "detail": row.get("detail")})
    return row, rec


class ActivityDetail(OutModel):
    kind: str
    schema_: int = Field(alias="schema")
    id: int
    fetched_at: Optional[str] = None
    row: ActivityRow
    summary: Dict[str, Any] = Field(description="The whitelisted headline numbers of Garmin's summary (metric units)")
    laps: List[Dict[str, Any]]
    hr_zones: List[Dict[str, Any]]
    weather: Dict[str, Any] = Field(description="temp_c, feels_like_c, dew_point_c, humidity_pct, wind_kph, gust_kph, "
                                                "wind_dir_deg, condition (no position, no station)")
    series: Optional[Dict[str, Any]] = Field(
        None, description="Not the samples: {available, samples, interval_s, href}; null without a series")
    garmin_sizes: Dict[str, Any] = {}


@router.get("/api/activities/{id}", response_model=ActivityDetail, response_model_by_alias=True, tags=ACTIVITIES,
            summary="The full cached activity (summary, laps, HR zones, weather) without its time series (see "
                    "/series); 404 unknown, or no cached detail yet (fetch it). No Garmin call")
def get_activity(id: Annotated[int, Path(description="The Garmin activity id")], c: Read):
    row, rec = _cached_activity(c, id)
    linked = _linked_entries(c.ws())
    return {"kind": rec.get("kind"), "schema": rec.get("schema"), "id": id, "fetched_at": rec.get("fetched_at"),
            "row": _activity_row(row, linked, enabled_keys(c.ws().profile)), "summary": rec.get("summary") or {},
            "laps": rec.get("laps") or [], "hr_zones": rec.get("hr_zones") or [], "weather": activities_cache.stored_weather(rec.get("weather")),
            "series": planned_done.series_link(id, rec), "garmin_sizes": rec.get("garmin_sizes") or {}}


@router.get("/api/activities/{id}/record", tags=ACTIVITIES,
            summary="One activity as the Done section shows it, with no session: {done, laps, alignment, series, "
                    "planned: null}. Works without the cached detail (the headline from the index row, `detail` "
                    "none: fetch it); 404 unknown. No Garmin call")
def get_activity_record(id: Annotated[int, Path(description="The Garmin activity id")], c: Read):
    ws = c.ws()
    rows = _index_rows(c)
    if not any(r.get("id") == id for r in rows):
        raise ops.not_found("activity", str(id))
    row, rec = planned_done.load(c.state.folder, id, {"activities": rows})
    sports = enabled_keys(ws.profile)
    out = planned_done.activity_record(row, rec, id, matching.activity_sport(row or {}, sports))
    out["status"] = matching.activity_status(row, set(_linked_entries(ws)), sports) if row else None
    return out


class ActivitySeries(OutModel):
    activity_id: int
    channels: List[str] = Field(description="The channels in `columns`, after `t` (the ones asked for that the activity has)")
    absent: List[str] = Field([], description="Channels asked for that this activity didn't record")
    every: Optional[float] = Field(None, description="Seconds averaged into one row (null: every sample)")
    samples: int
    interval_s: Optional[float] = None
    columns: Dict[str, List[Any]] = Field(description="Equal-length columns: `t` (seconds from the start, always first) "
                                                      "and each channel; a window with no value is null")


MAX_EVERY_S = 3600


@router.get("/api/activities/{id}/series", response_model=ActivitySeries, tags=ACTIVITIES,
            summary="The time series as columns. `channels=hr,speed` (default all; one of t, dist_m, hr, speed, "
                    "gap_speed, cadence, elev_m, power, temp_c: another is 422) and `every=5` (average over windows of "
                    "that many seconds, 0.5 to 3600; distance takes the window's last value). No Garmin call")
def get_activity_series(id: Annotated[int, Path(description="The Garmin activity id")], c: Read,
                        channels: Annotated[Optional[str], Query(description="Comma-separated channel names")] = None,
                        every: Annotated[Optional[float], Query(description="Seconds per averaged row")] = None):
    wanted: Optional[List[str]] = None
    if channels is not None:
        wanted = [x.strip() for x in channels.split(",") if x.strip()]
        unknown = [x for x in wanted if x not in activities_cache.SERIES_KEYS]
        if not wanted or unknown:
            keys = ", ".join(activities_cache.SERIES_KEYS)
            msg = (_m("activities.unknown_channel", "unknown channel {names}: use {keys}", names=", ".join(unknown),
                      keys=keys) if unknown else _m("activities.no_channel", "no channel named: use {keys}", keys=keys))
            raise ops.bad_request(msg, "channels")
    if every is not None and not (0.5 <= every <= MAX_EVERY_S):
        raise ops.bad_request(_m("activities.bad_every", "'every' is seconds between {low} and {high}, not {every}",
                                 low=str(0.5), high=str(MAX_EVERY_S), every=str(every)), "every")
    _row, rec = _cached_activity(c, id)
    series = rec.get("series") or {}
    if not series.get("t"):
        why = _m("activities.no_series", "activity {id} has no time series", id=str(id))
        raise ops.OpsError(404, why, [ops.issue("error", "request", str(id), None, why)], {"activity": "no_series"})
    view = planned_done.series_view(series, wanted, every)
    cols = view["columns"]
    asked = [x for x in (wanted if wanted is not None else []) if x != "t"]
    return {"activity_id": id, "channels": [k for k in cols if k != "t"], "absent": [x for x in asked if x not in cols],
            "every": every, "samples": view["samples"], "interval_s": view["interval_s"], "columns": cols}


@router.post("/api/activities/{id}/fetch", tags=ACTIVITIES,
             summary="Fetch one run's full activity from Garmin into the cache (5 requests, plus those its sport adds, like a "
                     "read: the same lock, progress line, errors and account guard). Writes the cache only; 404 not in the "
                     "index, 422 not a run")
def fetch_activity(id: Annotated[int, Path(description="The Garmin activity id")], c: Read):
    ws = c.ws()                                             # a plan must be open: the account guard reads it
    folder = _account_folder(c)
    return activities_read.fetch_one(ws, c.state.clock(), folder, id, tokens=c.state.garmin_tokens())


# ---- the record (docs/planned-vs-done.md#the-record)
def _record(c: Ctx, ws: M.Workspace, e: M.CalendarEntry, rows: List[Dict[str, Any]], engine: Engine,
            steps: bool) -> Dict[str, Any]:
    aid = e.actual.activity_id if matching.is_linked(e.actual) else None
    row, rec = planned_done.load(c.state.folder, aid, {"activities": rows}) if aid else (None, None)
    return planned_done.planned_vs_done(ws, e, c.today, row=row, activity=rec, engine=engine, steps=steps,
                                        read_range=_read_range(c), whole=e.id in matching.recorded_whole(ws.calendar, rows, c.today))


@router.get("/api/calendar/{id}/planned-vs-done", tags=ACTIVITIES,
            summary="The record of one session: the plan as the watch had it (pushed, else frozen, else current), the "
                    "linked activity, the steps aligned with the laps, the differences and the series link. Works "
                    "offline and for sessions with no link (`done: null`)")
def entry_planned_vs_done(id: ID, c: Read):
    ws = c.ws()
    e = _find(ws.calendar, "id", id, "calendar entry")
    return _record(c, ws, e, _index_rows(c), Engine(ws), True)


@router.get("/api/planned-vs-done", tags=ACTIVITIES,
            summary="A week or a block (`from` and `to` required, inclusive): {records, weeks, extras}. The records leave "
                    "the planned steps, the step rows and the laps out unless `steps=true`")
def range_planned_vs_done(c: Read, from_: Annotated[Optional[str], Query(alias="from")] = None, to: Optional[str] = None,
                          steps: bool = False):
    start, end = _date_q(from_, "from"), _date_q(to, "to")
    if start is None or end is None:
        raise ops.bad_request(_m("activities.range_required", "'from' and 'to' are both required (YYYY-MM-DD)"),
                              "from" if start is None else "to")
    if start > end:
        raise ops.bad_request(_m("activities.from_after_to", "'from' {start} is after 'to' {end}", start=start.isoformat(),
                                 end=end.isoformat()), "from")
    ws = c.ws()
    rows = _index_rows(c)
    folder = c.state.folder

    def load(aid: int) -> Optional[Dict[str, Any]]:
        return planned_done.load(folder, aid, {"activities": rows})[1]
    return planned_done.planned_vs_done_range(ws, start, end, c.today, rows, load_activity=load, steps=steps,
                                              read_range=_read_range(c))


# ---- the user's own links (D-W266)
class ActualWrite(ApiModel):
    activity_id: Optional[int] = Field(None, ge=0, description="The Garmin activity to link (an activity of the "
                                                               "index, a run of the session's sport, at most 3 days "
                                                               "from its day)")
    match: Optional[Literal["manual", "none"]] = Field(
        None, description='"none" = "not done" (no activity_id): missed, never auto-linked; "manual" or omitted = link '
                          "the activity_id")


def _link_write(c: Ctx, label: str, patches: List[Patch], e: M.CalendarEntry) -> M.CalendarEntry:
    if patches:
        c.write(label, patches, link=True)
    return _find(c.ws().calendar, "id", e.id, "calendar entry")


@router.put("/api/calendar/{id}/actual", response_model=m.CalendarEntry, tags=ACTIVITIES,
            summary="Link a session to an activity by hand ({activity_id}; the session that held it loses it) or mark it "
                    "not done ({match: \"none\"}): one undoable change, `If-Match`, also on a frozen session (it changes "
                    "nothing else). 404 unknown session or activity, 422 not a run of that sport / more than 3 days away")
def put_actual(id: ID, body: ActualWrite, c: Write):
    ws = c.ws()
    e = _find(ws.calendar, "id", id, "calendar entry")
    stamp = local_timestamp(c.state.clock())
    if body.match == "none":
        if body.activity_id:
            raise ops.bad_request(_m("activities.not_done_no_id", '"not done" takes no activity_id'), "activity_id")
        return _link_write(c, f"Mark workout on {e.date} not done", matching.not_done_patches(ws, e, stamp), e)
    if not body.activity_id:
        raise ops.bad_request(_m("activities.id_required", 'activity_id is required (or {"match": "none"} for "not done")'),
                              "activity_id")
    row = next((r for r in _index_rows(c) if r.get("id") == body.activity_id), None)
    if row is None:
        raise ops.not_found("activity", str(body.activity_id))
    try:
        patches = matching.link_patches(ws, e, row, stamp)
    except matching.LinkError as err:
        raise ops.bad_request(_err_text(err), err.field) from None
    return _link_write(c, f"Link activity to workout on {e.date}", patches, e)


@router.delete("/api/calendar/{id}/actual", response_model=m.CalendarEntry, tags=ACTIVITIES,
               summary="Unlink: clears the session's `actual`. A linked activity becomes an extra and joins "
                       "`garmin_sync.activities_unlinked` (auto matching never links it again); clearing \"not done\" "
                       "reopens the session. One undoable change, also on a frozen session; a session with no `actual` "
                       "is returned as it is")
def delete_actual(id: ID, c: Write):
    ws = c.ws()
    e = _find(ws.calendar, "id", id, "calendar entry")
    return _link_write(c, f"Unlink activity from workout on {e.date}", matching.unlink_patches(ws, e), e)


# ----------------------------------------------------------------------------- max HR log and race-time predictor
# docs/planned-vs-done.md#fitness-tools (D-W340…D-W352): the two GET/POST reads answer from the open athlete's workspace
# and activity cache (no Garmin call, no file written); the three writes are one undoable change each, only on a click.
FITNESS = ["fitness tools (docs/planned-vs-done.md#fitness-tools)"]


class TypedEffort(ApiModel):
    distance_km: float = Field(gt=0)
    time: str = Field(description="m:ss or h:mm:ss")
    date: Optional[DateStr] = None


class GoalRequest(ApiModel):
    distance_km: Optional[float] = Field(None, gt=0, description="Default: the next final race's distance")
    time: str = Field(description="m:ss or h:mm:ss")


class PredictRequest(ApiModel):
    effort: Optional[Union[str, TypedEffort]] = Field(
        None, description="An effort id of the answer's `efforts` (`<activity>:<kind>:<distance>` or `typed:<n>`), or a "
                          "typed race; default (D-W347, review R3): the highest-VDOT race or time trial of the last 8 weeks, else "
                          "the newest one; none without a race or time trial (a training-run segment is never the default)")
    average: Optional[List[str]] = Field(None, description="Two effort ids: the table is their average (range: both)")
    goal: Optional[GoalRequest] = None
    sport: Optional[str] = None


class UseMaxHrRequest(ApiModel):
    activity_id: int = Field(ge=1, description="A run of the max HR log whose reading is offered (`value`)")
    from_: Optional[DateStr] = Field(None, alias="from", description="Omitted or today: the profile's max HR now; a "
                                                                     "later date: a QoL-16 dated change")
    sport: Optional[str] = None


class AddRaceRequest(ApiModel):
    effort: str = Field(description="An effort id of POST /api/fitness/predict's `efforts` (a race or a time trial)")
    sport: Optional[str] = None


class HrMarkRequest(ApiModel):
    mark: Optional[Literal["real", "spike"]] = Field(description="real (overrides a spike flag), spike, or null (clear)")


@router.get("/api/fitness/max-hr", tags=FITNESS,
            summary="The max HR log: every run of the window (12m default, 8w, all), newest first, with its "
                    "max, 5-s held peak, context, spike flag (a code and its text), mark, clean, the value Use as max HR "
                    "would offer; the headline and the offer (only above the profile max). No Garmin call, writes nothing")
def fitness_max_hr(c: Read, window: Literal["12m", "8w", "all"] = "12m", sport: Optional[str] = None):
    return fitness.max_hr_log(c.ws(), c.state.folder, c.today, window, sport)


@router.post("/api/fitness/predict", tags=FITNESS,
             summary="The race-time predictor: the efforts (typed races, race activities, best segments and "
                     "laps that pass the HR rule; last 12 months, by VDOT), the table for mile…marathon (Daniels "
                     "headline, Riegel, Cameron, range), the next final race and the goal column. A read: writes nothing")
def fitness_predict(body: PredictRequest, c: Read):
    effort = body.effort.model_dump() if isinstance(body.effort, TypedEffort) else body.effort
    goal = body.goal.model_dump() if body.goal is not None else None
    return fitness.predict(c.ws(), c.state.folder, c.today, effort, body.average, goal, body.sport)


@router.post("/api/fitness/use-max-hr", response_model=m.Profile, tags=FITNESS,
             summary="Use as max HR (D-W344): the run's held peak becomes the profile's max HR from today, or a QoL-16 "
                     "dated change (`from`); source {method: max_hr_log, date}. Never lower (422); one undoable change, "
                     "If-Match")
def fitness_use_max_hr(body: UseMaxHrRequest, c: Write):
    with c.store.hold():                      # as put_profile
        ws = c.ws()
        what = fitness.max_label(fitness.log_tools_for(ws, body.sport)[0])
        prof, value, day = fitness.use_max_hr_profile(ws, c.state.folder, c.today, body.activity_id, body.from_, body.sport)
        prof = ops.profile_for_write(ws, prof, c.today)
        label = f"{what} {value} from the max HR log" if day is None else f"{what} {value} from {day}"   # review m5
        c.write(label, [Patch(("profile",), None, _plain(prof))])
        return c.ws().profile


@router.post("/api/fitness/add-race", response_model=m.Profile, tags=FITNESS,
             summary="Add to recent races (D-W350): a race or a time trial of the predictor's efforts joins the "
                     "profile's race results; one undoable change, If-Match")
def fitness_add_race(body: AddRaceRequest, c: Write):
    with c.store.hold():                      # as put_profile
        ws = c.ws()
        prof, race = fitness.add_race_profile(ws, c.state.folder, c.today, body.effort, body.sport)
        prof = ops.profile_for_write(ws, prof, c.today)
        c.write(f"Add race {race['distance_km']:g} km on {race.get('date')}", [Patch(("profile",), None, _plain(prof))])
        return c.ws().profile


@router.put("/api/fitness/hr-marks/{activity_id}", tags=FITNESS,
            summary="Mark a run's max HR real or a spike, or clear the mark (D-W345, `garmin_sync.hr_marks`): one undoable "
                    "change that touches nothing else of garmin_sync; 404 not in the cache, 422 not of a sport in use")
def fitness_hr_mark(activity_id: Annotated[int, Path(description="The Garmin activity id")], body: HrMarkRequest,
                    c: Write):
    ws = c.ws()
    gs = fitness.marks_after(ws, c.state.folder, activity_id, body.mark)
    label = {"real": "Mark HR real", "spike": "Mark HR spike", None: "Clear HR mark"}[body.mark]
    c.write(label, [Patch(("garmin_sync",), None, _plain(gs))], link=True)
    return {"activity_id": activity_id, "mark": body.mark, "hr_marks": c.ws().garmin_sync.hr_marks or {}}


# ============================================================================= the pages and the app factory
PLACEHOLDER_PAGE = """<!doctype html>
<html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">
<title>The ALEX Planner</title>
<style>
:root{color-scheme:light dark;--bg:#fff;--fg:#1c2430;--mute:#5d6b7c;--line:#d6dce4;--acc:#1f6feb}
@media (prefers-color-scheme:dark){:root{--bg:#10151c;--fg:#e6ebf2;--mute:#9aa8b9;--line:#2a3340;--acc:#6ea8ff}}
body{margin:0;background:var(--bg);color:var(--fg);font:16px/1.5 system-ui,Segoe UI,sans-serif}
main{max-width:40rem;margin:0 auto;padding:2.5rem 16px}
h1{font-size:1.6rem;margin:0 0 .25rem}p.sub{color:var(--mute);margin:0 0 1.5rem}
.card{border:1px solid var(--line);border-radius:10px;padding:1rem 1.25rem;margin:1rem 0}
a{color:var(--acc)}code{background:color-mix(in srgb,var(--fg) 8%,transparent);padding:.1em .35em;border-radius:4px}
</style></head><body><main>
<h1>The ALEX Planner</h1><p class="sub">Athlete Logbook &amp; EXercise planner</p>
<div class="card"><strong>The app is running.</strong>
<p>The screens (calendar, workouts, sets, plans, profile) come with the front end; until then the API is ready to use.</p>
<p id="status" class="sub">Checking the workspace&hellip;</p></div>
<div class="card"><p>Browse the API: <a href="/docs">/docs</a> (interactive) or <a href="/openapi.json">/openapi.json</a>.</p>
<p>Set up or change the data folder: <a href="/setup">/setup</a>.</p></div>
<script>
fetch('/api/setup').then(r=>r.json()).then(s=>{
  const el=document.getElementById('status');
  el.textContent=s.needs_data_folder?'No data folder yet. Open /setup to choose one.'
    :s.has_workspace?'Data folder: '+s.data_folder+(s.read_only?' (open read-only: another PC holds the lock)':'')
    :'Data folder: '+s.data_folder+'. No workspace yet: open /setup to create it.';
}).catch(()=>{document.getElementById('status').textContent='Could not read the status.';});
</script></main></body></html>
"""

SETUP_PAGE = """<!doctype html>
<html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">
<title>Set up The ALEX Planner</title>
<style>
:root{color-scheme:light dark;--bg:#fff;--fg:#1c2430;--mute:#5d6b7c;--line:#d6dce4;--acc:#1f6feb;--bad:#b42318;--ok:#067647}
@media (prefers-color-scheme:dark){:root{--bg:#10151c;--fg:#e6ebf2;--mute:#9aa8b9;--line:#2a3340;--acc:#6ea8ff;--bad:#ff8a80;--ok:#5ad19a}}
body{margin:0;background:var(--bg);color:var(--fg);font:16px/1.5 system-ui,Segoe UI,sans-serif}
main{max-width:42rem;margin:0 auto;padding:2.5rem 16px}
h1{font-size:1.6rem;margin:0}h2{font-size:1.1rem;margin:0 0 .5rem}p.sub{color:var(--mute);margin:.25rem 0 1.5rem}
.card{border:1px solid var(--line);border-radius:10px;padding:1rem 1.25rem;margin:1rem 0}
label{display:block;font-weight:600;margin:.5rem 0 .25rem}
input[type=text]{width:100%;box-sizing:border-box;padding:.55rem .7rem;border:1px solid var(--line);border-radius:8px;
 background:transparent;color:inherit;font:inherit}
button{font:inherit;padding:.5rem 1rem;border-radius:8px;border:1px solid var(--acc);background:var(--acc);color:#fff;
 cursor:pointer;margin:.6rem .5rem 0 0}button.sec{background:transparent;color:var(--acc)}
button:focus-visible,input:focus-visible,a:focus-visible{outline:3px solid var(--acc);outline-offset:2px}
.msg{margin-top:.75rem;white-space:pre-wrap}.bad{color:var(--bad)}.ok{color:var(--ok)}.hide{display:none}
a{color:var(--acc)}small{color:var(--mute)}
ul.recent{list-style:none;padding:0;margin:.25rem 0 0}ul.recent li{margin:.15rem 0}
ul.recent button{margin:0 .5rem 0 0;padding:.2rem .6rem;font-size:.9rem;word-break:break-all;text-align:left}
</style></head><body><main>
<h1 data-k="setup.title">Set up The ALEX Planner</h1><p class="sub" data-k="setup.sub">Your plan lives in a folder you choose. Nothing personal is kept in the app folder.</p>
<section class="card hide" id="missing"><h2 id="missTitle"></h2><p id="missText"></p>
<button id="retry"></button>
<label for="locatePath" id="locateLabel"></label>
<input type="text" id="locatePath" autocomplete="off" spellcheck="false">
<button id="locate" class="sec"></button>
<div id="others" class="hide"><label id="othersLabel"></label><ul class="recent" id="othersList"></ul></div>
<div class="msg" id="missMsg" role="status"></div></section>
<section class="card" id="folder"><h2 data-k="setup.folder_title">1. Data folder</h2>
<div id="nameBox" class="hide"><label for="name" id="nameLabel"></label>
<input type="text" id="name" maxlength="40" autocomplete="off"><small id="nameHelp"></small></div>
<label for="path" data-k="setup.folder_label">Folder (an absolute path, outside the app folder)</label>
<input type="text" id="path" autocomplete="off" spellcheck="false">
<small data-k="setup.folder_help">It is created if it doesn't exist. A folder synced by OneDrive works; open it on one PC at a time.</small><br>
<button id="useFolder" data-k="setup.use_folder">Use this folder</button><div class="msg" id="folderMsg" role="status"></div></section>
<section class="card hide" id="start"><h2 data-k="setup.start_title">2. Your workspace</h2>
<p data-k="setup.start_text">This folder has no workspace yet. Create it, then choose what to start from: examples, a share file or an empty start.</p>
<button id="empty" data-k="setup.create">Create the workspace</button>
<div class="msg" id="startMsg" role="status"></div></section>
<section class="card hide" id="done"><h2 data-k="setup.ready">Ready</h2><p id="doneMsg"></p><p id="switchMsg"></p><a href="/" data-k="setup.open_app">Open the app</a> &middot; <a href="/docs" data-k="setup.api_docs">API docs</a></section>
<script>
const $=id=>document.getElementById(id);
function say(el,text,cls){el.textContent=text;el.className='msg '+(cls||'')}
// QoL-17 (language-and-units.md#api-messages): the API's coded messages in the page's language, else their English.
const num=v=>new Intl.NumberFormat(LOC,{maximumFractionDigits:2,useGrouping:false}).format(v);
function param(v){if(v&&typeof v==='object'&&typeof v.code==='string')return apiText(v.code,v.params,v.text);
  return typeof v==='number'?num(v):String(v==null?'':v)}
function apiText(code,params,en){if(!code||LANG==='en'||!S['api.'+code])return en==null?'':String(en);
  const p={};for(const [k,v] of Object.entries(params||{}))p[k]=param(v);return tt('api.'+code,p)}
async function call(url,opts){
  const r=await fetch(url,Object.assign({headers:{'Content-Type':'application/json'}},opts||{}));
  let body=null;try{body=await r.json()}catch(e){}
  if(!r.ok){const head=body&&body.error?apiText(body.code,body.params,body.error):r.statusText;
    const iss=(body&&body.issues||[]).map(i=>apiText(i.code,i.params,i.message)).filter(m=>m&&m!==head).join('\\n');
    const e=new Error(head+(iss?'\\n'+iss:''));
    e.status=r.status;e.detail=(body&&body.detail)||{};throw e}
  return body;
}
// Strings come from web/i18n/en.json (setup.*), with {name} placeholders, and fr.json over them in French: the
// language is this PC's choice (GET /api/ui-language), "auto" following the browser, as in the app (QoL-17).
let S={},cur=null,LANG='en',LOC='en';
function tt(k,p){let v=S[k]||k;for(const [n,x] of Object.entries(p||{}))v=v.split('{'+n+'}').join(x);return v}
async function strings(){
  let choice='auto';try{const r=await fetch('/api/ui-language',{cache:'no-store'});if(r.ok)choice=(await r.json()).language}catch(e){}
  LANG=choice==='en'||choice==='fr'?choice:(String(navigator.language||'en').toLowerCase().startsWith('fr')?'fr':'en');
  try{S=await (await fetch('/i18n/en.json',{cache:'no-cache'})).json()}catch(e){S={}}
  if(LANG==='fr'){try{const r=await fetch('/i18n/fr.json',{cache:'no-cache'});if(r.ok)S=Object.assign({},S,await r.json());else LANG='en'}catch(e){LANG='en'}}
  LOC=LANG==='fr'?'fr-CA':'en';document.documentElement.lang=LANG;
  document.querySelectorAll('[data-k]').forEach(el=>{if(S[el.dataset.k])el.textContent=tt(el.dataset.k)});
  if(S['setup.title'])document.title=tt('setup.title');
}
// QoL-23: once a workspace is open, athletes are added and switched from the app's header menu (lock + etag), not here.
function friendly(e){if(e.status===409&&e.detail&&(('etag' in e.detail)||e.detail.athlete==='use_menu'))return tt('setup.use_menu');
  return e.message}
function show(s){
  cur=s;
  if(s.data_folder&&!$('path').value&&!s.missing_athlete)$('path').value=s.data_folder;
  const open=!!s.has_workspace,miss=s.missing_athlete;
  $('folder').classList.toggle('hide',open);
  $('start').classList.toggle('hide',!(s.needs_workspace));
  $('done').classList.toggle('hide',!open);
  $('nameBox').classList.toggle('hide',!!s.athlete||open);
  $('nameLabel').textContent=tt(s.athletes_count?'setup.name_new':'setup.name_label');$('nameHelp').textContent=tt('setup.name_help');
  if(open){$('doneMsg').textContent=(s.athlete?tt('setup.done_athlete',{name:s.athlete.name})+' · ':'')+tt('setup.data_folder',{path:s.data_folder})+(s.read_only?tt('setup.read_only'):'');
    const a=document.createElement('a');a.href='/#/calendar';a.id='toApp';a.textContent=tt('setup.open_app');
    $('switchMsg').replaceChildren(tt('setup.use_menu')+' ',a);}
  $('missing').classList.toggle('hide',!miss);
  if(miss){const p={name:miss.name,path:miss.data_folder};
    $('missTitle').textContent=tt('setup.missing_title',p);$('missText').textContent=tt('setup.missing_text',p);
    $('retry').textContent=tt('setup.retry');$('locateLabel').textContent=tt('setup.locate_label',p);
    $('locate').textContent=tt('setup.locate',p);
    if(!$('locatePath').value)$('locatePath').value=miss.data_folder;}
  const rows=(s.athletes||[]).filter(r=>r.exists&&!(miss&&r.id===miss.id)&&!r.current);
  $('others').classList.toggle('hide',open||!rows.length);
  $('othersLabel').textContent=tt('setup.others');
  $('othersList').replaceChildren(...rows.map(r=>{const li=document.createElement('li'),b=document.createElement('button');
    b.type='button';b.className='sec';b.textContent=tt('setup.open_other',{name:r.name});b.dataset.athlete=r.id;
    b.onclick=()=>openAthlete(r.id);
    const note=document.createElement('small');note.textContent=r.data_folder;li.append(b,note);return li}));
  if(s.config_error)say($('folderMsg'),apiText(s.config_error_code,s.config_error_params,s.config_error),'bad');
  if(s.load_error)say($('folderMsg'),apiText(s.load_error_code,s.load_error_params,s.load_error),'bad');
}
async function openAthlete(id){try{await call('/api/athletes/'+encodeURIComponent(id)+'/open',{method:'POST',body:'{}'});
  location.assign('/#/calendar')}catch(e){say($('missMsg'),friendly(e),'bad')}}
async function load(){await strings();
  const s=await call('/api/setup');if(!$('path').value&&!s.data_folder)$('path').value=s.suggested_folder;show(s);
  document.documentElement.dataset.ready='1';}
$('retry').onclick=()=>cur&&cur.missing_athlete&&openAthlete(cur.missing_athlete.id);
$('locate').onclick=async()=>{const m=cur&&cur.missing_athlete;if(!m)return;
  const put=(anyway)=>call('/api/athletes/'+encodeURIComponent(m.id),{method:'PUT',body:JSON.stringify({data_folder:$('locatePath').value.trim(),use_anyway:anyway})});
  try{try{await put(false)}catch(e){if(!(e.detail&&e.detail.athlete==='no_workspace')||!confirm(tt('setup.locate_anyway',{name:m.name})))throw e;await put(true)}
    await openAthlete(m.id)}catch(e){say($('missMsg'),friendly(e),'bad')}};
$('useFolder').onclick=async()=>{try{show(await call('/api/setup/data-folder',{method:'POST',body:JSON.stringify({path:$('path').value.trim(),athlete_name:$('name').value.trim()||null})}));say($('folderMsg'),tt('setup.folder_ready'),'ok')}catch(e){say($('folderMsg'),friendly(e),'bad')}};
$('empty').onclick=async()=>{try{await call('/api/setup/data-folder',{method:'POST',body:JSON.stringify({path:$('path').value.trim(),create_workspace:true,athlete_name:$('name').value.trim()||null})});
  history.replaceState(null,'','/#/welcome?step=1');location.reload()}catch(e){say($('startMsg'),friendly(e),'bad')}};
load().catch(e=>say($('folderMsg'),e.message,'bad'));
</script></main></body></html>
"""


# ES modules need a JavaScript MIME type; on Windows, mimetypes reads the registry, where another program may have
# mapped .js to text/plain (the browser then refuses to run the front end's modules). WP5.
mimetypes.add_type("text/javascript", ".js")
mimetypes.add_type("text/css", ".css")
mimetypes.add_type("application/json", ".json")


class NoCacheStatic(StaticFiles):
    """The front end is served from ``web/`` as it is on disk (no build step); never cached, so an update shows at once."""

    async def get_response(self, path: str, scope: Any) -> Response:
        resp = await super().get_response(path, scope)
        resp.headers["Cache-Control"] = "no-cache"
        return resp


LOCAL_HOSTS = ("127.0.0.1", "localhost", "[::1]")


def _host_only(value: str) -> str:
    value = value.strip().lower()
    if value.startswith("["):
        return value.split("]")[0] + "]"
    return value.split(":")[0]


def _same_origin(origin: str, host: str, scheme: str) -> bool:
    """The ``Origin`` of a request must be exactly the app's own origin: scheme, host and port of the ``Host`` it was
    sent to (another local app on another port is another site; ``null`` is refused)."""
    return origin.strip().lower().rstrip("/") == f"{scheme}://{host.strip().lower()}"


#: What another site may send the browser to, as a page of its own (a link, Google's redirect after its login). None of them
#: does anything: the callback only takes the one-use answer of a login this app started.
LINKED_PAGES = ("/", "/index.html", "/docs", "/setup", "/api/google/callback")


def _from_another_site(request: Request, host: str) -> bool:
    """A request a page of another site made, whatever its method: a GET can open a folder or call Garmin too. Browsers say
    where a request comes from (``Sec-Fetch-Site``; ``none``: a bookmark, the address bar), older ones only its
    ``Origin``. A program that isn't a browser (the MCP server, the launcher, a script) sends neither and passes."""
    h = request.headers
    site = h.get("sec-fetch-site")
    if request.method == "GET" and request.url.path in LINKED_PAGES and \
            h.get("sec-fetch-mode", "navigate") == "navigate" and h.get("sec-fetch-dest", "document") == "document":
        return False
    if site is not None and site.strip().lower() not in ("same-origin", "none"):
        return True
    origin = h.get("origin")
    return origin is not None and not _same_origin(origin, host, request.url.scheme)


@asynccontextmanager
async def _lifespan(app: FastAPI):
    yield
    app.state.alex.close()


def _request_message(e: Dict[str, Any]) -> Optional[messages.Msg]:
    """QoL-17: a code for pydantic's request errors of the common kinds, only when the English is pydantic's own text
    word for word (anything else keeps pydantic's English, without a code)."""
    kind, ctx, text = e.get("type", ""), e.get("ctx") or {}, e.get("msg", "")
    num = lambda k: ctx.get(k) if isinstance(ctx.get(k), (int, float)) else str(ctx.get(k))     # noqa: E731
    made: Optional[messages.Msg] = None
    if kind == "missing":
        made = _m("request.missing", "Field required")
    elif kind == "extra_forbidden":
        made = _m("request.extra_forbidden", "Extra inputs are not permitted")
    elif kind == "greater_than_equal":
        made = _m("request.greater_than_equal", "Input should be greater than or equal to {limit}", limit=num("ge"))
    elif kind == "greater_than":
        made = _m("request.greater_than", "Input should be greater than {limit}", limit=num("gt"))
    elif kind == "less_than_equal":
        made = _m("request.less_than_equal", "Input should be less than or equal to {limit}", limit=num("le"))
    elif kind == "less_than":
        made = _m("request.less_than", "Input should be less than {limit}", limit=num("lt"))
    elif kind == "string_too_long":
        made = _m("request.string_too_long", "String should have at most {count} characters",
                   count=ctx.get("max_length"))
    elif kind == "string_too_short":
        made = _m("request.string_too_short", "String should have at least {count} characters",
                   count=ctx.get("min_length"))
    elif kind == "int_parsing":
        made = _m("request.int_parsing", "Input should be a valid integer, unable to parse string as an integer")
    elif kind == "float_parsing":
        made = _m("request.float_parsing", "Input should be a valid number, unable to parse string as a number")
    elif kind == "int_from_float":
        made = _m("request.int_from_float", "Input should be a valid integer, got a number with a fractional part")
    elif kind == "string_type":
        made = _m("request.string_type", "Input should be a valid string")
    elif kind == "bool_parsing":
        made = _m("request.bool_parsing", "Input should be a valid boolean, unable to interpret input")
    elif kind == "literal_error":
        made = _m("request.literal_error", "Input should be {expected}", expected=str(ctx.get("expected", "")))
    elif kind == "string_pattern_mismatch":
        made = _m("request.string_pattern_mismatch", "String should match pattern '{pattern}'",
                   pattern=str(ctx.get("pattern", "")))
    elif kind == "json_invalid":
        made = _m("request.json_invalid", "JSON decode error")
    return made if made is not None and str(made) == text else None


def create_app(state: Optional[AppState] = None, *, web_dir: Optional[FsPath] = None) -> FastAPI:
    """The FastAPI app over ``state`` (tests pass their own). Serves the API, the setup page, and the static front end
    from ``web_dir`` (default ``web/``; ``index.html`` if present, else a placeholder page); no CDN at runtime."""
    web = FsPath(web_dir) if web_dir is not None else WEB_DIR
    app = FastAPI(
        title=APP_NAME, version=__version__, responses=ERRORS, lifespan=_lifespan, docs_url=None, redoc_url=None,
        description=f"Local API of {APP_NAME} (workspace schema {SCHEMA_VERSION}). Rules: docs/architecture.md; decisions: "
                    "docs/DECISIONS.md. Garmin pull: WP18a (moved and removed runs) is built; WP18b is not.")
    app.state.alex = state or AppState()

    @app.middleware("http")
    async def local_only(request: Request, call_next):
        """Localhost only: refuse other Host headers (DNS rebinding) and what a page of another site asks for (in another
        tab, or with the app in a frame)."""
        host = request.headers.get("host", "")
        if _host_only(host) not in LOCAL_HOSTS:
            why = _m("request.local_only", "this app only answers on 127.0.0.1")
            return JSONResponse(status_code=400, content={"error": why, **why.payload(), "issues": []})
        if _from_another_site(request, host):
            why = _m("request.cross_site", "cross-site requests are refused")
            return JSONResponse(status_code=403, content={"error": why, **why.payload(), "issues": []})
        if ai_access.client_of(request.headers):            # QoL-22: Settings → AI access, and writes only by batch
            why = ai_access.refusal(ai_access.get_mode(request.app.state.alex.cfg_dir), request.method,
                                    request.url.path)
            if why is not None:
                return JSONResponse(status_code=403, content={"error": why, **messages.payload(why), "issues": [
                    ops.issue("error", "request", None, None, why)], "detail": {"ai_access": "refused"}})
        response = await call_next(request)
        response.headers["Content-Security-Policy"] = "frame-ancestors 'none'"      # never inside another page
        response.headers["X-Frame-Options"] = "DENY"
        return response

    app.middleware("http")(_share_size_guard)

    @app.exception_handler(NotImplementedYet)
    async def _not_implemented(_request: Request, exc: NotImplementedYet):
        why = _m("request.not_implemented", "Not implemented")
        return JSONResponse(status_code=501, content={"error": why, **why.payload(), "issues": [],
                                                      "detail": {"wp": exc.wp}})

    @app.exception_handler(RequestValidationError)
    async def _invalid(_request: Request, exc: RequestValidationError):
        issues = [{"severity": "error", "where": {"kind": "request", "id": None, "field": ".".join(str(x) for x in e.get("loc", ()))},
                   "message": e.get("msg", ""), **messages.payload(_request_message(e))} for e in exc.errors()]
        why = _m("request.invalid_request", "Invalid request")
        return JSONResponse(status_code=422, content={"error": why, **why.payload(), "issues": issues})

    @app.exception_handler(StoreError)
    async def _store_error(_request: Request, exc: StoreError):
        body: Dict[str, Any] = {"error": exc.message, **messages.payload(exc.message), "issues": exc.issues}
        if exc.detail:
            body["detail"] = exc.detail
        return JSONResponse(status_code=exc.status, content=body)

    @app.exception_handler(ops.OpsError)
    async def _ops_error(_request: Request, exc: ops.OpsError):
        body: Dict[str, Any] = {"error": exc.message, **messages.payload(exc.message), "issues": exc.issues}
        if exc.detail:
            body["detail"] = exc.detail
        return JSONResponse(status_code=exc.status, content=body)

    @app.exception_handler(StarletteHTTPException)
    async def _http_error(_request: Request, exc: StarletteHTTPException):
        return JSONResponse(status_code=exc.status_code, content={"error": str(exc.detail),
                                                                   **messages.payload(exc.detail), "issues": []})

    @app.exception_handler(Exception)
    async def _unexpected(_request: Request, exc: Exception):
        """Anything else is a bug: 500 in the same {error, issues} shape, so the UI shows it like any error."""
        why = _m("request.internal_error", "internal error ({type}: {text})", type=type(exc).__name__, text=str(exc))
        return JSONResponse(status_code=500, content={"error": why, **why.payload(), "issues": [
            {"severity": "error", "where": {"kind": "request", "id": None, "field": None}, "message": why,
             **why.payload()}]})

    app.include_router(router)

    def front_page(request: Request) -> HTMLResponse:
        st: AppState = request.app.state.alex
        if st.store is None or (not st.store.loaded and st.load_error is None):
            return HTMLResponse(SETUP_PAGE, headers={"Cache-Control": "no-cache"})
        index = web / "index.html"
        if index.is_file():
            return HTMLResponse(index.read_text(encoding="utf-8"), headers={"Cache-Control": "no-cache"})
        return HTMLResponse(PLACEHOLDER_PAGE, headers={"Cache-Control": "no-cache"})

    app.add_api_route("/", front_page, methods=["GET"], include_in_schema=False, response_class=HTMLResponse)
    app.add_api_route("/docs", lambda: HTMLResponse(DOCS_PAGE.read_text(encoding="utf-8"),
                                                    headers={"Cache-Control": "no-cache"}),
                      methods=["GET"], include_in_schema=False, response_class=HTMLResponse)
    app.add_api_route("/setup", lambda: HTMLResponse(SETUP_PAGE, headers={"Cache-Control": "no-cache"}), methods=["GET"],
                      include_in_schema=False, response_class=HTMLResponse)
    @app.get("/examples/{name}", include_in_schema=False)
    def example_file(name: str):
        """The share files of ``examples/`` (read only; the welcome page's "Examples" start): only ``*.alex.json``."""
        if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]*" + re.escape(SHARE_FILE_SUFFIX), name) or ".." in name:
            raise StarletteHTTPException(404, _m("share.no_such_example", "no such example"))
        f = EXAMPLES_DIR / name
        if not f.is_file():
            raise StarletteHTTPException(404, _m("share.no_such_example", "no such example"))
        return Response(content=f.read_bytes(), media_type="application/json", headers={"Cache-Control": "no-cache"})

    if web.is_dir():
        app.mount("/", NoCacheStatic(directory=str(web)), name="web")
    return app


app = create_app()
