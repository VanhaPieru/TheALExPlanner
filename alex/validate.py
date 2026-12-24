"""Validation (docs/data-model.md#blocks, docs/architecture.md#the-api, WP3): every check as structured issues,
sport-agnostic, no I/O.

``validate(ws)`` returns a list of ``alex.model.Issue``: ``{severity: "error" | "warning", where: {kind, id,
field}, message}`` (docs/architecture.md#the-api, D-W13). ``where.kind`` is ``settings | profile | zone | type | set |
workout | plan | calendar | instance | week | strength``; ``field`` may point into blocks (``blocks.b3.ends``,
``overrides.b3.reps``, ``added.d1.after``, ``days.pd_x7k2m9q1.overrides.b3``: plan days by their id, D-W67).

What it covers (the workbook's Check columns and plan.py's checks, now on the block model, plus the v8 rules):

- **settings / profile:** Garmin prefix and tag, fill rounding, default pace; HR max/rest/LTHR ranges and order;
  the sport modules add their own profile checks (paces, race results, default zone mode). Pace history (QoL-16):
  a date per change, one change per date, a planned change that sets nothing (warning), and the profile a planned
  change gives from its date checked like the profile (``history.<i>.<field>``).
- **zones (data-model.md#zones-and-types) / types:** keys, the reserved key ``none``, mode, resolved pace and HR ranges,
tolerances,
  references to profile paces and HR values (sport module: ``validate_zone``); a type's default zone and speed type.
- **sets:** segments, pattern shape, recoveries, referenced zones (+ the sport module's ``validate_set``).
- **workouts (and a day's resolved blocks):** unique block ids, block fields per kind, referenced sets and zones, at
  most one main set, one or two fills, no fill inside a repeat; step types, Progression and repeat depth are the
  sport module's (``validate_workout``).
- **days (calendar entries and plan days):** unknown workout, total km, strength key, overrides / removed / ``after``
  name existing block ids, an override fits its block's kind, ``local_blocks`` with empty overrides; then the engine
  builds the day (value errors, fill minimum, ``{extras}``), its warnings (halfway in the sets or on a progression,
  VO2 % outside 50-90, names over 60 characters) are reported, and two different workouts under one name stay an error
  inside one pace period (QoL-16, D-W285: across a pace change one name may hold two versions).
- **plans / instances / weeks / strength phases:** day ids (present, unique), unknown workout, a day out of range,
  (several days on one week and weekday are fine: doubles, WP10c D-W188), a day's km (required by its sport), race kinds
  (``final`` / ``tune_up``, at most one final race), a race anchor without a final race (plan and instance; days after
  the final race are fine, D-W46); instance, week-label and key checks.

Frozen calendar entries (QoL-1, D-W20) keep only their own checks (id, date, sport, plan links; a day may hold any number
of sessions, D-W188):
they are never rebuilt or pushed, so a library edit that no longer fits them isn't their problem and their names
don't take part in the name check (a past and a future day may carry two versions of one name, D-W11).

Days that use a workout, set or zone with an error of its own are not built again: the error is reported once,
where it lives. The validator never raises: an unexpected failure becomes an ``internal`` error issue.
"""
from __future__ import annotations

import dataclasses
import datetime as dt
import re
from typing import Any, Callable, Dict, List, Optional, Sequence, Set as PySet, Tuple

from alex import model as M
from alex.messages import Msg, text_of, msg as _m
from alex.engine import (END_OF, MAX_FILLS, NAME_WARN_LENGTH, NO_TARGET, PATTERN_RECOVERIES, REC_DISTANCE, REC_LAP,
                         REC_PCT, REC_TIME, Day, Engine, EngineError, iter_blocks, names_kept, zones_of)
from alex import workout_template as WT
from alex.freeze import plan_only
from alex import multisport_garmin as MG
from alex.plans import ANCHORS, RACE_KINDS
from alex.profile import change_values, foreign_definitions, is_pace_change, profile_on
from alex.sports import enabled_sports, get_sport, installed_sports
from alex.sports.base import (BLOCK_FIELDS, DISTANCE, FILL_NONE, FILL_REQUIRED, SIZE_FIELDS, SessionSize, SportModule,
                              WorkoutContext, in_block, issue, labelled, set_label, sport_word, unlabelled, workout_label,
                              zone_label)
from alex.units import units_of
from alex.util import fold_name, parse_mmss, session_key, typed_hmm

WEEKDAYS = ("Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun")
KEY_RE = re.compile(r"[a-z0-9][a-z0-9_]*")
TAG_RE = re.compile(r"[A-Za-z0-9_-]+")
RECOVERY_BY = (REC_PCT, REC_TIME, REC_DISTANCE, REC_LAP)
#: Every field a block and a day's change to one may have: the model's. Which ones a kind has, the sport says
#: (``SportModule.block_fields``).
ALL_BLOCK_FIELDS = tuple(f.name for f in dataclasses.fields(M.Block) if f.name not in ("id", "kind"))
#: The fields of a set's segment every sport with sets has; the others are a sport's own (``SportModule.segment_fields``).
SEGMENT_FIELDS = ("reps", "length", "unit", "target", "note", "recovery")
OWN_SEGMENT_FIELDS = tuple(f.name for f in dataclasses.fields(M.Segment) if f.name not in SEGMENT_FIELDS)
OVERRIDE_FIELDS = tuple(f.name for f in dataclasses.fields(M.BlockOverride))
PARAM_FIELDS = ("sets", "reps", "length", "unit", "recovery_pct", "recovery_km", "recovery_time", "recovery_lap_km",
                "between_sets")
MAX_DAY_SHIFT = 3
WEEK_NOTE_MAX = 500                  # QoL-19 (D-W286): a week note's length

#: ``report(severity, block or None, field or None, message)``: where a block rule's issue goes (the context
#: turns the block id and field into the issue's ``where.field``).
Report = Callable[[str, Optional[M.Block], Optional[str], str], None]


def _num(v: Any) -> bool:
    return isinstance(v, (int, float)) and not isinstance(v, bool)


def _whole(v: Any, least: int = 1) -> bool:
    return isinstance(v, int) and not isinstance(v, bool) and v >= least


def _date(v: Any) -> Optional[dt.date]:
    try:
        return dt.date.fromisoformat(v)
    except (TypeError, ValueError):
        return None


def _tree(blocks: Optional[Sequence[M.Block]]) -> List[M.Block]:
    return list(iter_blocks(blocks or []))


# ----------------------------------------------------------------------------- coded labels (QoL-17)
_WEEKDAY = {"Mon": _m("validate.weekday.mon", "Mon"), "Tue": _m("validate.weekday.tue", "Tue"),
            "Wed": _m("validate.weekday.wed", "Wed"), "Thu": _m("validate.weekday.thu", "Thu"),
            "Fri": _m("validate.weekday.fri", "Fri"), "Sat": _m("validate.weekday.sat", "Sat"),
            "Sun": _m("validate.weekday.sun", "Sun")}
_KIND = {"step": _m("validate.kind.step", "step"), "set": _m("validate.kind.set", "set"),
         "repeat": _m("validate.kind.repeat", "repeat")}
#: a pattern's recovery fields (engine.PATTERN_RECOVERIES[1:]): (what the recovery is, the field's label)
_REC = {"recovery_km": (_m("validate.rec_what.distance", "a distance"), _m("validate.rec_label.km", "Recovery km")),
        "recovery_time": (_m("validate.rec_what.time", "a time"), _m("validate.rec_label.time", "Recovery time")),
        "recovery_lap_km": (_m("validate.rec_what.lap", "the lap button"),
                            _m("validate.rec_label.lap_km", "Recovery est. km (lap)"))}


#: A zone's definitions as the messages name them (``alex.profile.definition_names``).
_DEFINITION = {"hr": _m("validate.definition.hr", "a heart-rate definition"),
               "pace": _m("validate.definition.pace", "a pace definition"),
               "power": _m("validate.definition.power", "a power definition"),
               "css": _m("validate.definition.css", "a pace from the CSS"),
               "effort": _m("validate.definition.effort", "an effort")}


def plan_day_label(week: Any, weekday: Any) -> Msg:
    """A plan day as the messages name it: "Week 3 Tue"."""
    return _m("validate.label.plan_day", "Week {week} {weekday}", week=str(week),
              weekday=_WEEKDAY.get(weekday, str(weekday)) if isinstance(weekday, str) else str(weekday))


def _internal(e: BaseException) -> Msg:
    return _m("validate.internal", "internal: could not check this ({type}: {text})", type=type(e).__name__, text=str(e))


def template_message(message: Any) -> Any:
    """QoL-20: a message about the new workout template (checked as the workout ``WT.TEMPLATE_NAME``) as Settings says
    it: "Workout '<template name>'" becomes "The new workout template" (the code kept, QoL-17)."""
    old = f"Workout '{WT.TEMPLATE_NAME}'"
    if isinstance(message, Msg) and message.code == "validate.in" and str(message.params.get("label")) == old:
        return labelled(_m("validate.label.template", "The new workout template"), message.params.get("message"))
    return message.replace(old, "The new workout template", 1) if isinstance(message, str) else message


def missing_fields(day: Any, fields: Sequence[str]) -> List[str]:
    """What a calendar entry or plan day lacks of its sport's mandatory ``fields`` (D-W93, D-W357): one of them is
    enough, so [] when any has a value, else the first (the field an error points at; its text names them all,
    ``SportModule.size_label``)."""
    return [] if any(getattr(day, f, None) not in (None, "") for f in fields) else list(fields[:1])


def size_problems(day: Any, sport: SportModule, units: Any = None,
                  workout: Optional[M.Workout] = None) -> List[Tuple[str, Any]]:
    """What is wrong with the size a calendar entry or plan day has, as (field, message): a duration that isn't one or is
    above 24:00, a distance above its sport's limit, a size its sport doesn't have, or two (D-W357). A missing one is
    ``missing_fields``'. ``workout``: the day's, for a sport where only some workouts have a size; one its days still have
    from before is no problem where the sport says so (``ignores_size``)."""
    out: List[Tuple[str, Any]] = []
    left = [f for f in SIZE_FIELDS.values() if sport.ignores_size(f, workout)]
    if day.duration is not None and "duration" not in left:
        try:
            typed_hmm(day.duration)
        except ValueError as e:
            out.append(("duration", text_of(e)))
    most = sport.max_km()
    if most is not None and _num(day.km) and day.km > most:
        out.append(("km", _m("validate.distance_max", "a distance is at most {max} for {sport}, got {value}",
                             max=sport.size_text(SessionSize(DISTANCE, most), units), sport=sport_word(sport.key, sport.label()),
                             value=sport.size_text(SessionSize(DISTANCE, day.km), units))))
    given = [f for f in SIZE_FIELDS.values() if getattr(day, f) is not None and f not in left]
    fields = sport.session_fields(workout)
    for f in given:
        if f not in fields:
            out.append((f, _m("validate.size_not_for_sport", "{field} doesn't apply to {sport}",
                              field=sport.field_label(f, units), sport=sport_word(sport.key, sport.label()))))
    if len(given) > 1 and all(f in fields for f in given):
        out.append((given[-1], _m("engine.two_sizes", "give a duration or a distance, not both")))
    return out


# ----------------------------------------------------------------------------- public API
def validate(ws: M.Workspace, today: Optional[dt.date] = None) -> List[M.Issue]:
    """Every issue of a workspace: errors and warnings, in the order settings, profile, zones, types, sets,
    workouts, plans, instances, weeks, strength phases, calendar (by date). ``today`` (the app's day) adds the checks
    that depend on it (a planned pace change dated before today that hasn't taken effect)."""
    return Validator(ws, today).run()


def validate_workout(ws: M.Workspace, workout: M.Workout) -> List[M.Issue]:
    """The issues of one workout definition (library or an unsaved builder draft), against the workspace's sets,
    zones and types."""
    v = Validator(ws)
    v.check_workout(workout)
    return v.issues


def validate_template(ws: M.Workspace, sport: str) -> List[M.Issue]:
    """The warnings of the saved new workout template of ``sport`` (QoL-20); none while there is no saved template."""
    tpl = WT.stored(ws, sport)
    if tpl is None:
        return []
    v = Validator(ws)
    v.template(sport, tpl)
    return v.issues


def validate_day(ws: M.Workspace, day: Any, kind: str = "calendar", id_: Optional[str] = None,
                 label: Optional[str] = None) -> List[M.Issue]:
    """The issues of one day (a calendar entry or a plan day), without the cross-day checks (two workouts under one
    name)."""
    v = Validator(ws)
    d = getattr(day, "date", None)
    v.check_day(day, kind, id_ if id_ is not None else getattr(day, "id", None),
                label or (d if d else _m("validate.label.day", "Day")), "")
    return v.issues


def errors_of(issues: Sequence[M.Issue]) -> List[M.Issue]:
    return [i for i in issues if i.severity == "error"]


def has_errors(issues: Sequence[M.Issue]) -> bool:
    return any(i.severity == "error" for i in issues)


def issues_to_dicts(issues: Sequence[M.Issue]) -> List[Dict[str, Any]]:
    """JSON-ready ``{"severity", "where": {"kind", "id", "field"}, "message"}`` dicts (the API shape)."""
    return [M.to_dict(i) for i in issues]


# ----------------------------------------------------------------------------- the validator
class Validator:
    """One validation run over a workspace (read-only: nothing in ``ws`` is changed)."""

    def __init__(self, ws: M.Workspace, today: Optional[dt.date] = None):
        self.ws = ws
        self.today = today
        self.issues: List[M.Issue] = []
        self._contexts: Dict[str, WorkoutContext] = {}
        self.zones: Dict[str, M.Zone] = {}
        for t in ws.zones:
            self.zones.setdefault(t.key, t)
        self.types: Dict[str, M.WorkoutType] = {}
        for t in ws.types:
            self.types.setdefault(t.key, t)
        self.sets: Dict[str, M.Set] = {}
        for s in ws.sets:
            self.sets.setdefault(s.id, s)
        self.workouts: Dict[str, M.Workout] = {}
        for w in ws.workouts:
            self.workouts.setdefault(w.id, w)
        self.strength = {p.key for p in ws.strength_phases}
        self.instances = {i.id for i in ws.plan_instances}
        self.engine = Engine(ws)
        self.bad: Dict[str, PySet[str]] = {"zone": set(), "type": set(), "set": set(), "workout": set()}

    # ------------------------------------------------------------------ plumbing
    def add(self, severity: str, kind: str, id_: Optional[str], field: Optional[str], message: str) -> None:
        self.issues.append(issue(severity, kind, id_, field, message))

    def extend(self, issues: Sequence[M.Issue]) -> None:
        self.issues.extend(issues)

    def _errors_since(self, start: int) -> int:
        return sum(1 for i in self.issues[start:] if i.severity == "error")

    def _guard(self, kind: str, id_: Optional[str], fn: Callable[..., Any], *args: Any) -> None:
        """Run one entity's checks; remember it as broken when it got an error; never raise."""
        start = len(self.issues)
        try:
            fn(*args)
        except Exception as e:                                           # a validator bug must not hide the rest
            self.add("error", kind, id_, None, _internal(e))
        if kind in self.bad and self._errors_since(start):
            self.bad[kind].add(id_ or "")

    def _sport(self, kind: str, id_: Optional[str], key: str, label: str) -> Optional[SportModule]:
        try:
            return get_sport(key)
        except KeyError:
            self.add("error", kind, id_, "sport", labelled(label, _m("validate.no_sport_module",
                                                                    "no sport module for '{key}'", key=str(key))))
            return None

    def _context(self, sport: SportModule) -> WorkoutContext:
        """What ``sport`` checks its workouts with (its own references are picked once per run)."""
        if sport.key not in self._contexts:
            self._contexts[sport.key] = WorkoutContext(self.types, self.zones, sport.workout_refs(self.ws))
        return self._contexts[sport.key]

    def _id_checks(self, kind: str, id_: str, seen: PySet[str], label: str) -> None:
        if not id_:
            self.add("error", kind, id_, "id", labelled(label, _m("validate.id_required", "an id is required")))
        elif id_ in seen:
            self.add("error", kind, id_, "id", labelled(label, _m("validate.id_twice", "the id '{id}' is used twice",
                                                                  id=str(id_))))
        seen.add(id_)

    def run(self) -> List[M.Issue]:
        ws = self.ws
        self._guard("settings", None, self.settings)
        self._guard("profile", None, self.profile)
        seen: PySet[str] = set()
        for t in ws.zones:
            self._guard("zone", t.key, self.zone, t, seen)
        seen = set()
        for t in ws.types:
            self._guard("type", t.key, self.type, t, seen)
        seen = set()
        for s in ws.sets:
            self._guard("set", s.id, self.set_, s, seen)
        seen = set()
        names: Dict[Tuple[str, str], str] = {}
        for x in ws.exercises:
            self._guard("exercise", x.id, self.exercise, x, seen, names)
        seen = set()
        for w in ws.workouts:
            self._guard("workout", w.id, self.workout, w, seen)
        seen = set()
        for p in ws.plans:
            self._guard("plan", p.id, self.plan, p, seen)
        seen = set()
        for i in ws.plan_instances:
            self._guard("instance", i.id, self.instance, i, seen)
        self._guard("week", None, self.weeks)
        self._guard("strength", None, self.strength_phases)
        self._guard("calendar", None, self.calendar)
        return self.issues

    # ------------------------------------------------------------------ settings and profile
    def settings(self) -> None:
        s = self.ws.settings

        def err(field: str, msg: str) -> None:
            self.add("error", "settings", None, field, msg)

        if not str(s.garmin_prefix or "").strip():
            err("garmin_prefix", _m("validate.settings.prefix_empty", "Garmin name prefix must not be empty (it's how "
                                    "the tool finds its workouts)"))
        if not TAG_RE.fullmatch(str(s.garmin_tag or "")):
            err("garmin_tag", _m("validate.settings.tag", "Garmin tag must be letters, digits, '_' or '-'"))
        du = units_of(s).dist_unit                            # QoL-15: the messages say the display unit
        if not (_num(s.fill_round_km) and s.fill_round_km > 0):
            err("fill_round_km", _m("validate.settings.fill_round", "Fill rounding must be above 0 {unit}", unit=du))
        if not (_num(s.fill_min_km) and s.fill_min_km >= 0):
            err("fill_min_km", _m("validate.fill_min_negative", "Fill minimum can't be negative"))
        if not (_num(s.progression_stage_km) and s.progression_stage_km > 0):
            err("progression_stage_km", _m("validate.settings.progression_stage", "Progression stage must be above 0 "
                                           "{unit}", unit=du))
        if not (_num(s.hr_cap_floor_bpm) and s.hr_cap_floor_bpm >= 0):
            err("hr_cap_floor_bpm", _m("validate.settings.hr_cap_floor", "The HR cap floor can't be negative"))
        try:
            if not parse_mmss(s.default_pace):
                raise ValueError
        except ValueError:
            err("default_pace", _m("validate.settings.default_pace", "Default pace for timed steps must be m:ss, got "
                                   "{value}", value=repr(s.default_pace)))
        tol = s.default_pace_tolerance
        if tol is None or (tol.s is None) == (tol.pct is None):
            err("default_pace_tolerance", _m("validate.settings.tolerance_one", "The default pace tolerance needs seconds "
                                             "or a %, not both and not neither"))
        elif not _num(tol.s if tol.s is not None else tol.pct) or (tol.s if tol.s is not None else tol.pct) < 0:
            err("default_pace_tolerance", _m("validate.settings.tolerance_negative",
                                             "The default pace tolerance can't be negative"))
        if s.week_starts not in ("Mon", "Sun"):
            err("week_starts", _m("validate.settings.week_starts", "The week starts on Mon or Sun"))
        if s.units not in ("metric", "imperial"):
            err("units", _m("validate.settings.units", "Units must be metric or imperial"))
        g = s.garmin_cleanup_grace_days
        if g is not None and not (isinstance(g, int) and not isinstance(g, bool) and 0 <= g <= 30):
            err("garmin_cleanup_grace_days", _m("validate.settings.grace_days", "The cleanup grace period must be a whole "
                                                "number of days from 0 to 30"))
        rest = s.rest_between_sets
        if rest is not None and rest != "lap":
            try:
                ok = parse_mmss(rest) > 0
            except (ValueError, TypeError, AttributeError):
                ok = False
            if not ok:
                err("rest_between_sets", _m("validate.settings.rest_between_sets", "The rest between sets must be m:ss "
                                            "above 0:00, or \"lap\", got {value}", value=repr(rest)))
        for sport_key, tpl in sorted((s.new_workout or {}).items()):
            self.template(sport_key, tpl)

    def template(self, sport_key: str, tpl: M.WorkoutTemplate) -> None:
        """QoL-20 (D-W289): the saved new workout template checked as a workout, every finding a *warning* on Settings
        (``new_workout.<sport>[.blocks.<id>...]``): a template is not a session and never goes to Garmin, so a set, zone
        or type deleted since (allowed) only warns, and *New workout* leaves it out. A type left unset is the most used
        one, so it is never a finding."""
        start = len(self.issues)
        self.check_workout(WT.as_workout(self.ws, sport_key, tpl))
        found = self.issues[start:]
        del self.issues[start:]
        base = f"new_workout.{sport_key}"
        for f in found:
            field = f.where.field or ""
            if field == "type" and not tpl.type:
                continue
            self.add("warning", "settings", None, base + (f".{field}" if field else ""), template_message(f.message))

    def profile(self) -> None:
        p = self.ws.profile
        hr = p.hr

        def err(field: str, msg: str) -> None:
            self.add("error", "profile", None, field, msg)

        for k, (lo, hi, name) in {"max": (60, 250, _m("validate.hr.max", "Max HR")),
                                  "rest": (20, 150, _m("validate.hr.rest", "Rest HR")),
                                  "lthr": (60, 250, _m("validate.hr.lthr", "LTHR"))}.items():
            v = getattr(hr, k)
            if v is not None and not (_num(v) and lo <= v <= hi):
                err(f"hr.{k}", _m("validate.hr.range", "{name} must be between {low} and {high} bpm", name=name, low=lo,
                                  high=hi))
        mx, rest, lthr = (v if _num(v) else None for v in (hr.max, hr.rest, hr.lthr))
        if mx is not None and rest is not None and rest >= mx:
            err("hr.rest", _m("validate.hr.rest_below_max", "Rest HR ({rest}) must be below max HR ({max})", rest=rest,
                              max=mx))
        if lthr is not None and ((rest is not None and lthr <= rest) or (mx is not None and lthr >= mx)):
            err("hr.lthr", _m("validate.hr.lthr_between", "LTHR ({lthr}) must be between rest HR and max HR", lthr=lthr))
        installed = {m.key for m in installed_sports()}
        listed: PySet[str] = set()
        for key in p.sports or []:
            if key not in installed:
                err("sports", _m("validate.no_sport_module", "no sport module for '{key}'", key=str(key)))
            elif key in listed:
                err("sports", _m("validate.sport_twice", "the sport '{key}' is listed twice", key=str(key)))
            listed.add(key)
        for sport in enabled_sports(p):                       # an athlete who never swims is never asked for a CSS
            self.extend(sport.validate_profile(p, units_of(self.ws.settings)))
            self.extend(sport.validate_zones([z for z in self.ws.zones if z.sport == sport.key], p,
                                             units_of(self.ws.settings)))
        self.history()

    def history(self) -> None:
        """QoL-16 (D-W282, D-W284): each dated change has a date, at most one per date, sets something; a planned one
        is checked as the profile it gives from its date (paces, HR ranges and order), its issues pointing at the
        change (``history.<i>.<field>``)."""
        p = self.ws.profile
        seen: PySet[str] = set()
        for i, c in enumerate(p.history or []):
            where = f"history.{i}"

            def err(field: str, msg: str, severity: str = "error") -> None:
                self.add(severity, "profile", None, f"{where}.{field}" if field else where, msg)
            d = _date(c.from_)
            paces = is_pace_change(c)                       # else the texts say "new values" (a sport without paces)
            if d is None:
                err("from", _m("validate.history.invalid_date", "Pace change: invalid date {value}", value=repr(c.from_))
                    if paces else _m("validate.new_values.invalid_date", "New values: invalid date {value}",
                                     value=repr(c.from_)))
                continue
            if c.from_ in seen:
                err("from", _m("validate.history.two_on_date", "Pace change from {date}: two changes on one date",
                               date=str(c.from_)) if paces else
                    _m("validate.new_values.two_on_date", "New values from {date}: two changes on one date",
                       date=str(c.from_)))
            seen.add(c.from_)
            if c.applied:
                continue                                    # history: it changes nothing any more
            if self.today is not None and d < self.today:
                # Fix pack 2 m9: the fold applies a change on its date; one still pending after its date (e.g. put back
                # by an undo across midnight) can't be edited and waits for the next freeze pass
                err("from", _m("validate.history.not_applied", "Pace change from {date} is dated before today but hasn't "
                               "taken effect: delete it and add it again from today", date=str(c.from_)) if paces else
                    _m("validate.new_values.not_applied", "New values from {date} are dated before today but haven't taken "
                       "effect: delete them and add them again from today", date=str(c.from_)), "warning")
            if not change_values(c):
                err("", _m("validate.history.no_value", "Pace change from {date} sets no value", date=str(c.from_)) if paces else
                    _m("validate.new_values.no_value", "New values from {date}: none is given", date=str(c.from_)), "warning")
                continue
            on = profile_on(p, c.from_)
            sub = Validator(dataclasses.replace(self.ws, profile=dataclasses.replace(on, history=None)))
            sub.profile()
            own = set(change_values(c))                     # "<group>.<field>" paths the change sets
            hr_groups = {g for g, _, _k in (o.rpartition(".") for o in own) if g.split(".")[-1] == "hr"}
            for found in sub.issues:
                f = found.where.field or ""
                group = f.rpartition(".")[0]                # an HR is checked against the others of its group, and a
                if f in own or any(group == g or group.endswith(f".{g}") for g in hr_groups):  # sport's against the shared
                    msg = _m("validate.history.in", "Pace change from {date}: {message}", date=str(c.from_),
                             message=found.message) if paces else _m(
                        "validate.new_values.in", "New values from {date}: {message}", date=str(c.from_), message=found.message)
                    self.add(found.severity, "profile", None, f"{where}.{f}", msg)

    # ------------------------------------------------------------------ zones and types
    def zone(self, t: M.Zone, seen: PySet[str]) -> None:
        label = zone_label(t.name or t.key)
        if not t.key:
            self.add("error", "zone", t.key, "key", labelled(label, _m("validate.zone_needs_key", "a zone needs a key")))
        elif not KEY_RE.fullmatch(t.key):
            self.add("error", "zone", t.key, "key", labelled(label, _m(
                "validate.key_form", "the key must be lower case letters, digits and '_'")))
        if t.key == NO_TARGET:
            self.add("error", "zone", t.key, "key", labelled(label, _m(
                "validate.key_reserved", "the key '{key}' is reserved (it means 'no target')", key=NO_TARGET)))
        if t.key in seen:
            self.add("error", "zone", t.key, "key", labelled(label, _m("validate.key_twice", "the key '{key}' is used twice",
                                                                       key=str(t.key))))
        seen.add(t.key)
        sport = self._sport("zone", t.key, t.sport, label)
        if sport is None:
            return
        for name in foreign_definitions(t, sport):
            self.add("error", "zone", t.key, name, labelled(label, _m(
                "validate.definition_not_for_sport", "{field} doesn't apply to {sport}", field=_DEFINITION.get(name, name),
                sport=sport_word(sport.key, sport.label()))))
        resolved: Dict[str, Any] = {}
        failure: Optional[str] = None
        try:
            resolved = sport.resolve_definitions(t, self.ws.profile, self.ws.settings)
        except ValueError as e:
            failure = text_of(e)
        except Exception as e:                                # malformed definition: reported below if nothing names it
            failure = _m("validate.error_text", "{type}: {text}", type=type(e).__name__, text=str(e))
        found = sport.validate_zone(t, resolved, self.ws.profile, units_of(self.ws.settings))
        self.extend(found)
        if failure and not errors_of(found):                 # a problem the sport module didn't name
            self.add("error", "zone", t.key, None, labelled(label, failure))

    def type(self, t: M.WorkoutType, seen: PySet[str]) -> None:
        label = _m("validate.label.type", "Type '{name}'", name=t.name or t.key)
        if not t.key:
            self.add("error", "type", t.key, "key", labelled(label, _m("validate.type_needs_key", "a type needs a key")))
        elif not KEY_RE.fullmatch(t.key):
            self.add("error", "type", t.key, "key", labelled(label, _m(
                "validate.key_form", "the key must be lower case letters, digits and '_'")))
        if t.key in seen:
            self.add("error", "type", t.key, "key", labelled(label, _m("validate.key_twice", "the key '{key}' is used twice",
                                                                       key=str(t.key))))
        seen.add(t.key)
        sport = self._sport("type", t.key, t.sport, label)
        if t.default_zone is not None and t.default_zone not in self.zones:
            self.add("error", "type", t.key, "default_zone", labelled(label, _m(
                "validate.type_default_zone_none", "its default zone '{zone}' doesn't exist (use no zone, not 'none')",
                zone=str(t.default_zone)) if t.default_zone == NO_TARGET else _m(
                "validate.type_default_zone", "its default zone '{zone}' doesn't exist", zone=str(t.default_zone))))
        elif t.default_zone is not None and self.zones[t.default_zone].sport != t.sport:
            self.add("error", "type", t.key, "default_zone", labelled(label, self._zone_problem(t.default_zone, t.sport)))
        if t.speed_type is not None:
            if t.speed_type == t.key:
                self.add("error", "type", t.key, "speed_type", labelled(label, _m(
                    "validate.speed_type_itself", "its speed type can't be itself")))
            elif t.speed_type not in self.types:
                self.add("error", "type", t.key, "speed_type", labelled(label, _m(
                    "validate.speed_type_unknown", "its speed type '{type}' doesn't exist", type=str(t.speed_type))))
            elif self.types[t.speed_type].sport != t.sport:
                self.add("error", "type", t.key, "speed_type", labelled(label, _m(
                    "validate.type_other_sport", "type '{type}' is for another sport",
                    type=str(self.types[t.speed_type].name))))
        if sport is not None:
            for k in t.main_kinds or []:
                if k not in sport.set_kinds():
                    self.add("error", "type", t.key, "main_kinds", labelled(label, _m(
                        "validate.main_kind_one_of", "main set kind '{kind}' must be one of {choices}", kind=str(k),
                        choices=', '.join(sport.set_kinds()))))

    # ------------------------------------------------------------------ sets
    def _zone_problem(self, key: Optional[str], sport: Optional[str]) -> Optional[Msg]:
        """What is wrong with a zone a step, a rep or a type of ``sport`` names (None = nothing)."""
        if key in (None, "", NO_TARGET):
            return None
        z = self.zones.get(key)
        if z is None:
            return _m("validate.unknown_zone", "unknown zone '{zone}'", zone=str(key))
        if sport is not None and z.sport != sport:
            return _m("validate.zone_other_sport", "zone '{zone}' is for another sport", zone=str(z.name or z.key))
        return None

    def set_(self, s: M.Set, seen: PySet[str]) -> None:
        label = set_label(s.name or s.id)

        def err(field: Optional[str], msg: str) -> None:
            self.add("error", "set", s.id, field, labelled(label, msg))

        self._id_checks("set", s.id, seen, label)
        sport = self._sport("set", s.id, s.sport, label)
        if not _whole(s.sets):
            err("sets", _m("validate.sets_whole", "Sets must be a whole number of at least 1"))
        try:
            parse_mmss(s.between_sets)
        except ValueError:
            err("between_sets", _m("validate.between_sets_mmss", "Between sets must be mm:ss, got {value}",
                                   value=repr(s.between_sets)))
        if not s.segments:
            err("segments", _m("validate.set_needs_segment", "a set needs at least one segment"))
        if s.pattern:
            if len(s.segments) > 1:
                err("segments", _m("validate.pattern_one_segment", "a pattern (no Length) must be a single segment"))
        for i, seg in enumerate(s.segments):
            f = f"segments.{i}"
            # a pattern's reps and length are its defaults (D-W96): optional, valid when given
            if not s.pattern or seg.reps is not None:
                if not _whole(seg.reps):
                    err(f"{f}.reps", _m("validate.reps_whole", "Reps must be a whole number of at least 1"))
            if not s.pattern or seg.length is not None:
                if not (_num(seg.length) and seg.length > 0):
                    err(f"{f}.length", _m("validate.length_positive", "Length must be a number above 0"))
            bad = self._zone_problem(seg.target, s.sport)
            if bad:
                err(f"{f}.target", bad)
            for own in OWN_SEGMENT_FIELDS:
                if sport is not None and own not in sport.segment_fields() and getattr(seg, own) is not None:
                    err(f"{f}.{own}", _m("validate.field_not_for_sport", "'{field}' doesn't apply to {sport}", field=own,
                                         sport=sport_word(sport.key, sport.label())))
            r = seg.recovery
            if r is None:
                continue
            if r.by not in RECOVERY_BY:
                err(f"{f}.recovery.by", _m("validate.recovery_by_one_of", "Recovery by must be one of {choices} (or blank "
                                           "for none)", choices=', '.join(RECOVERY_BY)))
            elif not s.pattern:
                what = {REC_PCT: _m("validate.rec_field.pct", "Recovery %"),
                        REC_TIME: _m("validate.rec_field.time", "Recovery time mm:ss"),
                        REC_DISTANCE: _m("validate.rec_field.km", "Recovery km")}.get(
                    r.by, _m("validate.rec_field.lap_km", "Recovery est. km (lap)"))
                field = {REC_PCT: "pct", REC_TIME: "time", REC_DISTANCE: "km"}.get(r.by, "lap_km")
                ok = True
                if r.by == REC_PCT:
                    ok = _num(r.pct) and r.pct > 0
                elif r.by == REC_TIME:
                    try:
                        ok = bool(parse_mmss(r.time))
                    except ValueError:
                        ok = False
                elif r.by == REC_DISTANCE:
                    ok = _num(r.km) and r.km > 0
                elif r.lap_km is not None:
                    ok = _num(r.lap_km) and r.lap_km >= 0
                if not ok:
                    err(f"{f}.recovery.{field}", _m("validate.missing_or_invalid", "{what} missing or invalid", what=what))
            bad = self._zone_problem(r.target, s.sport)
            if bad:
                err(f"{f}.recovery.target", bad)
        if sport is not None:
            self.extend(sport.validate_set(s, self.zones))

    # ------------------------------------------------------------------ blocks
    def _params_problems(self, p: Optional[M.Params], set_: Optional[M.Set],
                         sport: Optional[SportModule]) -> List[Tuple[str, str]]:
        """(sub-field, message) for a block's or an override's pattern params against the set they go with."""
        out: List[Tuple[str, str]] = []
        if p is None or all(getattr(p, k) is None for k in PARAM_FIELDS):
            return out
        if set_ is not None and not set_.pattern:
            return [("params", _m("validate.params_pattern_only", "Sets/Reps/Length/Unit/Recovery % only apply to a "
                                  "pattern set"))]
        for k in ("sets", "reps"):
            v = getattr(p, k)
            if v is not None and not _whole(v):
                out.append((f"params.{k}", _m("validate.sets_whole", "Sets must be a whole number of at least 1") if k == "sets" else _m("validate.reps_whole", "Reps must be a whole number of at least 1")))
        if p.length is not None and not (_num(p.length) and p.length > 0):
            out.append(("params.length", _m("validate.length_positive", "Length must be a number above 0")))
        if p.unit is not None and sport is not None and p.unit not in sport.units():
            out.append(("params.unit", _m("validate.unit_one_of", "Unit must be one of {choices}",
                                          choices=', '.join(sport.units()))))
        if p.recovery_pct is not None:
            if not (_num(p.recovery_pct) and p.recovery_pct > 0):
                out.append(("params.recovery_pct", _m("validate.recovery_pct_positive",
                                                      "Recovery % must be a number above 0")))
            elif set_ is not None and set_.segments:
                rec = set_.segments[0].recovery
                if not (rec and rec.by == REC_PCT):
                    out.append(("params.recovery_pct", _m("validate.recovery_not_pct", "{set}'s recovery isn't a %; leave "
                                                          "Recovery % blank", set=str(set_.name))))
        # the recovery of the set's own kind, and the rest between sets (D-W96)
        for by, pfield, _what, _label, _ in PATTERN_RECOVERIES[1:]:
            what, label = _REC[pfield]
            v = getattr(p, pfield)
            if v is None:
                continue
            if pfield == "recovery_time":
                try:
                    ok = bool(parse_mmss(v))
                except ValueError:
                    ok = False
            else:
                ok = _num(v) and (v >= 0 if pfield == "recovery_lap_km" else v > 0)
            if not ok:
                out.append((f"params.{pfield}", _m("validate.valid_value", "{label} must be a valid value", label=label)))
            elif set_ is not None and set_.segments:
                rec = set_.segments[0].recovery
                if not (rec and rec.by == by):
                    out.append((f"params.{pfield}", _m("validate.recovery_not_kind", "{set}'s recovery isn't {what}; leave "
                                                       "{label} blank", set=str(set_.name), what=what, label=label)))
        if p.between_sets is not None:
            try:
                parse_mmss(p.between_sets)
            except ValueError:
                out.append(("params.between_sets", _m("validate.between_sets_mmss", "Between sets must be mm:ss, got "
                                                      "{value}", value=repr(p.between_sets))))
        return out

    def _check_block(self, b: M.Block, rep: Report, sport: Optional[SportModule]) -> None:
        """Reference, field and value checks of one block and, for a repeat, its children."""
        if not b.id:
            rep("error", b, None, _m("validate.block_needs_id", "a block needs an id"))
        fields = sport.block_fields(b.kind) if sport is not None else BLOCK_FIELDS.get(b.kind)
        if fields is None:
            rep("error", b, "kind", _m("validate.block_kind_unknown", "unknown block kind '{kind}'", kind=str(b.kind)))
            return
        for f in ALL_BLOCK_FIELDS:
            if f not in fields and getattr(b, f) is not None:
                rep("error", b, f, _m("validate.field_not_for_kind", "is a {kind}: '{field}' doesn't apply",
                                      kind=_KIND.get(b.kind, b.kind), field=f))
        if b.kind not in BLOCK_FIELDS:                      # the sport's own kind: its values are the sport's to check
            bad = self._zone_problem(b.target, sport.key if sport is not None else None) if "target" in fields else None
            if bad:                                         # (``validate_workout``), but for its zone
                rep("error", b, "target", bad)
            return
        if b.kind == "step":
            if b.ends not in END_OF:
                rep("error", b, "ends", _m("validate.ends_by", "Ends by must be Distance, Time, Lap button or Fill"))
            else:
                ok, field = True, {"Distance": "km", "Time": "time", "Lap button": "lap_km", "Fill": "share"}[b.ends]
                if b.ends == "Distance":
                    ok = _num(b.km) and b.km > 0
                elif b.ends == "Time":
                    try:
                        ok = bool(parse_mmss(b.time))
                    except ValueError:
                        ok = False
                elif b.ends == "Lap button":
                    ok = b.lap_km is None or (_num(b.lap_km) and b.lap_km >= 0)
                else:
                    ok = b.share is None or (_num(b.share) and b.share > 0)
                if not ok:
                    rep("error", b, field, _m("validate.ends_value", "missing or invalid value for '{ends}'",
                                              ends=str(b.ends)))
                if sport is not None and b.ends != "Fill" and b.ends not in sport.end_kinds():
                    rep("error", b, "ends", _m("validate.ends_one_of", "Ends by must be one of {choices}",
                                               choices=", ".join(sport.end_kinds())))
            for f in ("target", "progress_to"):
                bad = self._zone_problem(getattr(b, f), sport.key if sport is not None else None)
                if bad:
                    rep("error", b, f, bad)
        elif b.kind == "set":
            s = self.sets.get(b.set) if b.set else None
            if not b.set:
                rep("error", b, "set", _m("validate.set_block_needs_set", "a set block needs a set"))
            elif s is None:
                rep("error", b, "set", _m("validate.unknown_set", "unknown set '{set}'", set=str(b.set)))
            elif sport is not None and s.sport != sport.key:
                rep("error", b, "set", _m("validate.set_other_sport", "set '{set}' is for another sport",
                                          set=str(s.name or s.id)))
            for sub, msg in self._params_problems(b.params, s, sport):
                rep("error", b, sub, msg)
        else:
            if not _whole(b.reps):
                rep("error", b, "reps", _m("validate.repeat_needs_reps", "a repeat needs Reps (a whole number of at least 1)"))
            if not b.blocks:
                rep("error", b, "blocks", _m("validate.repeat_needs_block", "a repeat needs at least one block"))
            for c in b.blocks or []:
                self._check_block(c, rep, sport)
            if sport is not None and self.engine.skips_nothing(b, sport):
                rep("warning", b, "skip_last", _m("validate.repeat_skips_nothing", "there is no last recovery to skip: the set "
                                                  "or repeat at its end doesn't end with one"))

    def _check_structure(self, blocks: Sequence[M.Block], rep: Report, sport: Optional[SportModule]) -> None:
        """Rules over a whole block tree: unique ids, at most one main set, one or two fills (none or up to two, or none
        at all, where the sport says so: ``fill_use``), no fill in a repeat."""
        use = sport.fill_use() if sport is not None else FILL_REQUIRED
        ids: PySet[str] = set()
        mains = 0
        for b in iter_blocks(blocks):
            if b.id in ids:
                rep("error", b, "id", _m("validate.block_id_twice", "the block id '{id}' is used twice (ids are unique in a "
                                         "workout)", id=str(b.id)))
            ids.add(b.id)
            if b.kind == "set" and b.main:
                mains += 1
                if mains > 1:
                    rep("error", b, "main", _m("validate.one_main_set", "at most one set block can be the main set"))
        fills = 0

        def walk(bl: Sequence[M.Block], inside: bool) -> None:
            nonlocal fills
            for b in bl:
                if b.kind == "step" and b.ends == "Fill":
                    fills += 1
                    if use == FILL_NONE:
                        rep("error", b, "ends", _m("validate.no_fill_here", "this sport has no Fill step"))
                    elif inside:
                        rep("error", b, "ends", _m("validate.fill_in_repeat", "a Fill step can't be inside a repeat group"))
                elif b.kind == "repeat":
                    walk(b.blocks or [], True)
        walk(blocks, False)
        if use == FILL_NONE:
            return
        if fills == 0 and use == FILL_REQUIRED:
            rep("error", None, None, _m("validate.needs_fill", "needs at least one Fill step"))
        elif fills > MAX_FILLS:
            rep("error", None, None, _m("validate.two_fills", "at most two Fill steps"))

    def exercise(self, x: M.Exercise, seen: PySet[str], names: Dict[Tuple[str, str], str]) -> None:
        """One of *My exercises*: an id once, a sport that has them, a name; two of one name is a warning."""
        label = _m("validate.label.exercise", "Exercise '{name}'", name=str(x.name or x.id))

        def err(field: str, msg: str) -> None:
            self.add("error", "exercise", x.id, field, labelled(label, msg))

        self._id_checks("exercise", x.id, seen, label)
        sport = self._sport("exercise", x.id, x.sport, label)
        if sport is not None and not sport.uses_exercises():
            err("sport", _m("validate.exercise.sport", "this sport has no exercises"))
        if not str(x.name or "").strip():
            err("name", _m("validate.exercise.name", "a name is required"))
        else:
            key = (x.sport, fold_name(x.name))
            if key in names:
                self.add("warning", "exercise", x.id, "name", labelled(label, _m(
                    "validate.exercise.name_twice", "the exercise '{other}' has the same name", other=names[key])))
            else:
                names[key] = x.id
        if x.garmin is not None and not str(x.garmin.category or "").strip():
            err("garmin", _m("validate.exercise.category", "a match on Garmin needs its category"))

    def check_workout(self, w: M.Workout, seen: Optional[PySet[str]] = None) -> None:
        label = workout_label(w.name or w.id)

        def err(field: Optional[str], msg: str) -> None:
            self.add("error", "workout", w.id, field, labelled(label, msg))

        self._id_checks("workout", w.id, seen if seen is not None else set(), label)
        sport = self._sport("workout", w.id, w.sport, label)
        t = self.types.get(w.type)
        if not w.type:
            err("type", _m("validate.pick_type", "pick a workout type"))
        elif t is None:
            err("type", _m("validate.unknown_type", "unknown workout type '{type}'", type=str(w.type)))
        elif t.sport != w.sport:
            err("type", _m("validate.type_other_sport", "type '{type}' is for another sport", type=str(t.name)))
        if w.fill_min_km is not None and not (_num(w.fill_min_km) and w.fill_min_km >= 0):
            err("fill_min_km", _m("validate.fill_min_negative", "Fill minimum can't be negative"))

        def rep(sev: str, b: Optional[M.Block], field: Optional[str], msg: str) -> None:
            path = "blocks" if b is None else f"blocks.{b.id}" + (f".{field}" if field else "")
            self.add(sev, "workout", w.id, path, labelled(label, in_block(b.id, msg) if b is not None else msg))

        for b in w.blocks:
            self._check_block(b, rep, sport)
        self._check_structure(w.blocks, rep, sport)
        if sport is not None:
            self.extend(sport.validate_workout(w, w.blocks, self._context(sport)))

    workout = check_workout

    # ------------------------------------------------------------------ days (calendar entries and plan days)
    def _bad_dependency(self, wo: M.Workout, trees: Sequence[Sequence[M.Block]], extra_sets: Sequence[str],
                        extra_zones: Sequence[str]) -> bool:
        """True when the day uses a type, set or zone that has an error of its own (reported there)."""
        if wo.type in self.bad["type"]:
            return True
        set_ids = set(extra_sets)
        zone_keys = set(extra_zones)
        t = self.types.get(wo.type)
        if t is not None and t.default_zone:
            zone_keys.add(t.default_zone)
        for tree in trees:
            for b in iter_blocks(tree):
                if b.kind == "set" and b.set:
                    set_ids.add(b.set)
                else:
                    zone_keys.update(zones_of(b))
        for sid in set_ids:
            s = self.sets.get(sid)
            if sid in self.bad["set"]:
                return True
            for seg in (s.segments if s else []):
                zone_keys.update(k for k in (seg.target, seg.recovery.target if seg.recovery else None) if k)
        return any(k in self.bad["zone"] for k in zone_keys)

    def check_day(self, day: Any, kind: str, id_: Optional[str], label: str, fp: str = "",
                  draft: bool = False) -> Optional[Tuple[Day, str]]:
        """Check one day. Returns it built, with the version of its Garmin workout, when it could be built (the caller
        compares names across days), else ``None``. ``draft``: a day of a draft plan, whose missing mandatory fields
        are warnings (D-W95)."""
        errs = [0]

        def add(sev: str, field: Optional[str], msg: str) -> None:
            if sev == "error":
                errs[0] += 1
            where_field = (fp + field) if field else (fp.rstrip(".") or None)
            self.add(sev, kind, id_, where_field, labelled(label, msg))

        wo = self.workouts.get(day.workout)
        if wo is None:
            add("error", "workout", _m("validate.unknown_workout", "unknown workout '{workout}'", workout=str(day.workout)))
            return None
        sport_key = getattr(day, "sport", None) or wo.sport
        sport = self._sport(kind, id_, sport_key, label)
        if sport is None:
            errs[0] += 1
        if getattr(day, "sport", None) and day.sport != wo.sport:
            add("error", "workout", _m("validate.workout_sport", "workout '{workout}' is for {sport}, not {day_sport}",
                                       workout=str(wo.name), sport=sport_word(wo.sport), day_sport=sport_word(day.sport)))
        # the sport's mandatory fields (D-W93, one of them: D-W357): an error, except in a draft plan (D-W95), which may
        # lack them
        incomplete = False
        required = ((sport.mandatory_day_fields(wo) if kind == "plan" else sport.mandatory_session_fields(wo))
                    if sport is not None else ())
        for f in missing_fields(day, required):
            what = sport.size_label(required, units_of(self.ws.settings))
            add("warning" if draft else "error", f,
                _m("validate.field_missing_draft", "{field} missing (draft plan)", field=what) if draft
                else _m("validate.field_missing", "{field} missing", field=what))
            incomplete = incomplete or draft
        if day.km is not None and not (_num(day.km) and day.km > 0):
            add("error", "km", _m("validate.total_distance_missing", "Total distance missing")
                if units_of(self.ws.settings).imperial else _m("validate.total_km_missing", "Total km missing"))
        for f, problem in (size_problems(day, sport, units_of(self.ws.settings), wo) if sport is not None else ()):
            add("error", f, problem)
        st = getattr(day, "strength", None)
        if st and st not in self.strength:
            add("warning", "strength", _m("validate.strength_key", "strength key '{key}' not on the Strength tab",
                                          key=str(st)))

        overrides = day.overrides or {}
        removed = list(day.removed or [])
        added = list(day.added or [])
        local = getattr(day, "local_blocks", None)

        def rep_in(prefix: str) -> Report:
            def rep(sev: str, b: Optional[M.Block], field: Optional[str], msg: str) -> None:
                path = prefix if b is None else f"{prefix}.{b.id}" + (f".{field}" if field else "")
                add(sev, path, in_block(b.id, msg) if b is not None else msg)
            return rep

        if local is not None:
            if overrides or removed or added:
                add("error", "local_blocks", _m("validate.local_blocks_only", "has its own block order, so overrides, "
                                                "removed and added blocks must be empty (they are folded into the "
                                                "order)"))
            rep = rep_in("local_blocks")
            for b in local:
                self._check_block(b, rep, sport)
            self._check_structure(local, rep, sport)
        else:
            lib = {b.id: b for b in _tree(wo.blocks)}
            dup: PySet[str] = set()
            for bid in removed:
                if bid in dup:
                    add("error", "removed", _m("validate.removed_twice", "block '{id}' is listed twice in removed",
                                               id=str(bid)))
                elif bid not in lib:
                    add("error", "removed", _m("validate.removed_unknown", "block '{id}' is removed but the workout "
                                               "doesn't have it", id=str(bid)))
                dup.add(bid)
            earlier: PySet[str] = set()
            universe = dict(lib)
            for ab in added:
                rep = rep_in("added")
                b = ab.block
                if b.id in lib or b.id in earlier:
                    add("error", f"added.{b.id}", _m("validate.added_id_used", "the block id '{id}' is already used in "
                                                     "this workout", id=str(b.id)))
                elif b.id and not b.id.startswith("d"):
                    add("error", f"added.{b.id}", _m("validate.added_id_form", "ids of blocks added on a day start with "
                                                     "'d', got '{id}'", id=str(b.id)))
                if ab.after is not None and ab.after not in lib and ab.after not in earlier:
                    add("error", f"added.{b.id}.after",
                        _m("validate.added_after_unknown", "an added block goes after block '{id}', which the workout "
                           "doesn't have", id=str(ab.after)))
                self._check_block(b, rep, sport)
                for nb in iter_blocks([b]):
                    earlier.add(nb.id)
                    universe[nb.id] = nb
            for bid, ov in overrides.items():
                target = universe.get(bid)
                if target is None:
                    add("error", f"overrides.{bid}", _m("validate.override_unknown", "an override names block '{id}', "
                                                        "which the workout doesn't have", id=str(bid)))
                    continue
                self._check_override(bid, ov, target, sport, add)
                if bid in removed:
                    add("warning", f"overrides.{bid}", _m("validate.override_and_removed", "block '{id}' is overridden "
                                                          "and removed the same day", id=str(bid)))
        if errs[0] or incomplete:
            return None

        # the day's own set and zone references, to skip days that use something broken (reported where it lives)
        trees = [local if local is not None else wo.blocks] + [[ab.block] for ab in added]
        ov_sets = [ov.set for ov in overrides.values() if ov.set]
        ov_zones = [k for ov in overrides.values() for k in (ov.target, ov.progress_to) if k]
        if self._bad_dependency(wo, trees, ov_sets, ov_zones) or (local is None and wo.id in self.bad["workout"]):
            return None
        try:
            rd = self.engine.resolve_day(day)
        except EngineError as e:
            for w in e.warnings:
                add("warning", None, w)
            add("error", None, text_of(e))
            return None
        except Exception as e:
            add("error", None, _m("validate.cant_build", "can't be built ({type}: {text})", type=type(e).__name__,
                                  text=str(e)))
            return None
        if local is not None or overrides or removed or added:   # re-check what the day's edits made of the tree
            rep = rep_in("blocks")
            before = errs[0]
            self._check_structure(rd.blocks, rep, sport)
            wlabel = workout_label(wo.name or wo.id)
            for i in sport.validate_workout(wo, rd.blocks, dataclasses.replace(self._context(sport), profile=rd.profile)):
                add(i.severity, i.where.field, unlabelled(i.message, wlabel))
            if errs[0] != before:
                return None
        elif rd.period and sport.checks_with_profile():          # a date with its own values: what only they say
            context = self._context(sport)
            known = {i.message for i in sport.validate_workout(wo, rd.blocks, context)}
            for i in sport.validate_workout(wo, rd.blocks, dataclasses.replace(context, profile=rd.profile)):
                if i.message not in known:
                    add(i.severity, i.where.field, unlabelled(i.message, workout_label(wo.name or wo.id)))
        try:
            _, version, _ = self.engine.payload(rd)
        except EngineError as e:
            add("error", None, text_of(e))
            return None
        except Exception as e:
            add("error", None, _m("validate.cant_build", "can't be built ({type}: {text})", type=type(e).__name__,
                                  text=str(e)))
            return None
        for w in rd.warnings:
            add("warning", "halfway" if "halfway" in w else None, w)
        if len(rd.name) > NAME_WARN_LENGTH:
            add("warning", None, _m("validate.name_long", "name longer than {max} characters may be cut on the watch: "
                                    "{name}", max=NAME_WARN_LENGTH, name=rd.name))
        return rd, version

    def _check_override(self, bid: str, ov: M.BlockOverride, target: M.Block, sport: Optional[SportModule],
                        add: Callable[[str, Optional[str], str], None]) -> None:
        p = f"overrides.{bid}"
        given = [f for f in OVERRIDE_FIELDS if getattr(ov, f) is not None]
        if not given:
            add("warning", p, _m("validate.override_nothing", "the override of block '{id}' changes nothing", id=str(bid)))
        if target.kind == "set":
            wrong = [f for f in given if f not in ("set", "params")]
            if wrong:
                add("error", p, _m("validate.override_set_only", "block {id} is a set: only its set and params can change",
                                   id=str(bid)))
        elif target.kind == "repeat":
            wrong = [f for f in given if f != "reps"]
            if wrong:
                add("error", p, _m("validate.override_repeat_only", "block {id} is a repeat: only its reps can change",
                                   id=str(bid)))
        elif target.kind != "step":
            own = (sport.block_fields(target.kind) if sport is not None else None) or ()
            for f in given:
                if f not in own:
                    add("error", f"{p}.{f}", in_block(bid, _m("validate.field_not_for_kind",
                                                              "is a {kind}: '{field}' doesn't apply",
                                                              kind=target.kind, field=f)))
        else:
            wrong = [f for f in given if f in ("set", "params", "reps")]
            if wrong:
                add("error", p, _m("validate.override_step_only", "block {id} is a step: set, params and reps don't apply",
                                   id=str(bid)))
            own = (sport.block_fields("step") if sport is not None else None) or BLOCK_FIELDS["step"]
            for f in given:                                 # (a line's type may change on a day, a step's never)
                if (f not in own or f == "type") and f not in wrong:
                    add("error", f"{p}.{f}", in_block(bid, _m("validate.field_not_for_kind",
                                                              "is a {kind}: '{field}' doesn't apply",
                                                              kind=_KIND["step"], field=f)))
        if "km" in given and not (_num(ov.km) and ov.km > 0):
            add("error", f"{p}.km", _m("validate.override_distance", "the distance must be above 0"))
        if "time" in given:
            try:
                ok = bool(parse_mmss(ov.time))
            except ValueError:
                ok = False
            if not ok:
                add("error", f"{p}.time", _m("validate.override_time", "the time must be mm:ss, got {value}",
                                             value=repr(ov.time)))
        if "lap_km" in given and not (_num(ov.lap_km) and ov.lap_km >= 0):
            add("error", f"{p}.lap_km", _m("validate.override_lap", "the lap distance can't be negative"))
        if "share" in given and not (_num(ov.share) and ov.share > 0):
            add("error", f"{p}.share", _m("validate.override_share", "the fill share must be above 0"))
        if "reps" in given and not _whole(ov.reps):
            add("error", f"{p}.reps", _m("validate.reps_whole", "Reps must be a whole number of at least 1"))
        for f in ("target", "progress_to"):
            bad = self._zone_problem(getattr(ov, f), sport.key if sport is not None else None) if f in given else None
            if bad:
                add("error", f"{p}.{f}", bad)
        new_set = self.sets.get(ov.set) if ov.set is not None else (self.sets.get(target.set) if target.kind == "set" else None)
        if ov.set is not None and new_set is None:
            add("error", f"{p}.set", _m("validate.unknown_set", "unknown set '{set}'", set=str(ov.set)))
        elif ov.set is not None and sport is not None and new_set.sport != sport.key:
            add("error", f"{p}.set", _m("validate.set_other_sport", "set '{set}' is for another sport",
                                        set=str(new_set.name or new_set.id)))
        elif target.kind == "set":
            for sub, msg in self._params_problems(ov.params, new_set, sport):
                add("error", f"{p}.{sub}", msg)

    # ------------------------------------------------------------------ plans, instances, weeks, strength
    def plan(self, p: M.Plan, seen: PySet[str]) -> None:
        label = _m("validate.label.plan", "Plan '{name}'", name=p.name or p.id)

        def err(field: Optional[str], msg: str) -> None:
            self.add("error", "plan", p.id, field, labelled(label, msg))

        def warn(field: Optional[str], msg: str) -> None:
            self.add("warning", "plan", p.id, field, labelled(label, msg))

        self._id_checks("plan", p.id, seen, label)
        self._sport("plan", p.id, p.sport, label)
        if not _whole(p.weeks):
            err("weeks", _m("validate.plan_weeks", "the plan needs a number of weeks (at least 1)"))
        if p.anchor not in ANCHORS:
            err("anchor", _m("validate.anchor_form", "the anchor must be race or start"))
        day_ids: PySet[str] = set()
        for n, d in enumerate(p.days):
            fp = f"days.{d.id or n}"                       # plan days are identified by their id (D-W67)
            dlabel = labelled(label, plan_day_label(d.week, d.weekday))
            if not d.id:
                self.add("error", "plan", p.id, f"{fp}.id", labelled(dlabel, _m("validate.day_no_id", "the day has no id")))
            elif d.id in day_ids:
                self.add("error", "plan", p.id, f"{fp}.id", labelled(dlabel, _m(
                    "validate.day_id_twice", "the day id '{id}' is used twice", id=str(d.id))))
            day_ids.add(d.id)
            if not _whole(d.week) or (_whole(p.weeks) and d.week > p.weeks):
                self.add("error", "plan", p.id, f"{fp}.week", labelled(dlabel, _m(
                    "validate.day_week_outside", "week {week} is outside the plan's {weeks} weeks", week=str(d.week),
                    weeks=str(p.weeks))))
            if d.weekday not in WEEKDAYS:
                self.add("error", "plan", p.id, f"{fp}.weekday", labelled(dlabel, _m(
                    "validate.day_weekday", "unknown weekday '{weekday}'", weekday=str(d.weekday))))
            day_sport = d.sport or p.sport
            if d.sport:
                self._sport("plan", p.id, d.sport, dlabel)
            wo = self.workouts.get(d.workout)
            if wo is not None and wo.sport != day_sport:
                self.add("error", "plan", p.id, f"{fp}.workout", labelled(dlabel, _m(
                    "validate.day_workout_sport", "workout '{workout}' is for {sport}, the plan for {plan_sport}",
                    workout=str(wo.name), sport=sport_word(wo.sport), plan_sport=sport_word(day_sport))))
            self.check_day(d, "plan", p.id, dlabel, fp + ".", draft=bool(p.draft))
        # races (D-W45, D-W46): "final" or "tune_up"; at most one final; a race anchor needs one. Days after the
        # final race are ordinary days (no warning).
        for n, d in enumerate(p.days):
            if d.race is not None and d.race not in RACE_KINDS:
                self.add("error", "plan", p.id, f"days.{d.id or n}.race", labelled(labelled(label, plan_day_label(
                    d.week, d.weekday)), _m("validate.race_kind", "race must be final or tune_up, got {value}",
                                            value=repr(d.race))))
        finals = [d for d in p.days if d.race == "final"]
        for d in finals[1:]:
            self.add("error", "plan", p.id, f"days.{d.id}.race", labelled(labelled(label, plan_day_label(
                d.week, d.weekday)), _m("validate.one_final_race", "a plan has at most one final race")))
        if p.anchor == "race" and not finals:
            err("anchor", _m("validate.race_anchor_needs_final", "a race-anchored plan needs a final race (mark one, or "
                             "anchor the plan at its start)"))
        if len(p.week_labels or []) > (p.weeks if _whole(p.weeks) else 0):
            warn("week_labels", _m("validate.too_many_week_labels", "{count} week labels for {weeks} weeks",
                                   count=len(p.week_labels), weeks=str(p.weeks)))
        if len(p.week_phases or []) > (p.weeks if _whole(p.weeks) else 0):
            warn("week_phases", _m("validate.too_many_week_phases", "{count} week phases for {weeks} weeks",
                                   count=len(p.week_phases), weeks=str(p.weeks)))
        if len(p.week_notes or []) > (p.weeks if _whole(p.weeks) else 0):
            warn("week_notes", _m("validate.too_many_week_notes", "{count} week notes for {weeks} weeks",
                                  count=len(p.week_notes), weeks=str(p.weeks)))
        for n, text in enumerate(p.week_notes or []):
            if text is not None and (not isinstance(text, str) or len(text) > WEEK_NOTE_MAX):
                err(f"week_notes.{n}", _m("validate.plan_week_note_long", "week {week}: a week note is text of at most "
                                          "{max} characters", week=n + 1, max=WEEK_NOTE_MAX))

    def instance(self, i: M.PlanInstance, seen: PySet[str]) -> None:
        label = _m("validate.label.instance", "Plan instance '{id}'", id=str(i.id))

        def err(field: Optional[str], msg: str) -> None:
            self.add("error", "instance", i.id, field, labelled(label, msg))

        self._id_checks("instance", i.id, seen, label)
        plan = next((p for p in self.ws.plans if p.id == i.plan), None)
        if plan is None:
            err("plan", _m("validate.instance_plan_unknown", "it refers to plan '{plan}', which doesn't exist",
                           plan=str(i.plan)))
        if _date(i.anchor_date) is None:
            err("anchor_date", _m("validate.instance_anchor_date", "the anchor date must be YYYY-MM-DD, got {value}",
                                  value=repr(i.anchor_date)))
        if i.applied and _date(i.applied) is None:
            err("applied", _m("validate.instance_applied_date", "the applied date must be YYYY-MM-DD, got {value}",
                              value=repr(i.applied)))
        if i.anchor not in ANCHORS:
            err("anchor", _m("validate.anchor_form", "the anchor must be race or start"))
        elif i.anchor == "race" and plan is not None and sum(1 for d in plan.days if d.race == "final") != 1:
            err("anchor", _m("validate.instance_no_final", "it is race-anchored but plan '{plan}' has no single final "
                             "race", plan=plan.name or plan.id))
        if not (_whole(i.day_shift, -MAX_DAY_SHIFT) and i.day_shift <= MAX_DAY_SHIFT):
            err("day_shift", _m("validate.instance_day_shift", "the day shift must be between -{max} and {max}",
                                max=MAX_DAY_SHIFT))
        if i.removed is not None and _date(i.removed) is None:
            err("removed", _m("validate.instance_removed_date", "the removal date must be YYYY-MM-DD, got {value}",
                              value=repr(i.removed)))
        plan_days = {d.id for d in plan.days} if plan is not None else None
        for n, o in enumerate(i.overrides or []):
            f = f"overrides.{n}"
            if plan_days is not None and o.day not in plan_days:
                err(f"{f}.day", _m("validate.decision_day_unknown", "the decision names plan day '{day}', which the plan "
                                   "doesn't have", day=str(o.day)))
            if o.action not in ("keep_original_day", "move_to", "drop"):
                err(f"{f}.action", _m("validate.decision_action", "unknown action '{action}'", action=str(o.action)))
            if o.action == "move_to" and _date(o.date) is None:
                err(f"{f}.date", _m("validate.decision_move_date", "move_to needs a date (YYYY-MM-DD)"))

    def weeks(self) -> None:
        seen: PySet[str] = set()
        for w in self.ws.calendar_weeks:
            d = _date(w.week_start)
            if d is None:
                self.add("error", "week", w.week_start, "week_start", _m(
                    "validate.week_label_date", "Week label: '{week}' isn't a date", week=str(w.week_start)))
            elif d.weekday() != 0:
                self.add("error", "week", w.week_start, "week_start", _m(
                    "validate.week_label_monday", "Week label: {week} isn't a Monday (weeks are Mon-Sun)",
                    week=str(w.week_start)))
            if w.week_start in seen:
                self.add("error", "week", w.week_start, "week_start", _m(
                    "validate.week_label_twice", "Week label: {week} has two labels", week=str(w.week_start)))
            seen.add(w.week_start)
            if w.note is not None and (not isinstance(w.note, str) or len(w.note) > WEEK_NOTE_MAX):
                self.add("error", "week", w.week_start, "note", _m(
                    "validate.week_note_long", "Week {week}: the note is text of at most {max} characters",
                    week=str(w.week_start), max=WEEK_NOTE_MAX))

    def strength_phases(self) -> None:
        seen: PySet[str] = set()
        for p in self.ws.strength_phases:
            if not p.key:
                self.add("error", "strength", p.key, "key", _m("validate.strength_needs_key", "A strength phase needs a key"))
            elif p.key in seen:
                self.add("error", "strength", p.key, "key", _m("validate.strength_twice", "Strength phase '{key}' is listed "
                                                               "twice", key=str(p.key)))
            seen.add(p.key)

    # ------------------------------------------------------------------ calendar
    def calendar(self) -> None:
        ids: PySet[str] = set()
        dated: List[Tuple[dt.date, int, M.CalendarEntry]] = []
        for n, e in enumerate(self.ws.calendar):
            d = _date(e.date)
            if d is None:
                self.add("error", "calendar", e.id, "date", labelled(e.date or _m("validate.label.day", "Day"), _m(
                    "validate.invalid_date", "invalid date {value}", value=repr(e.date))))
                self._id_checks("calendar", e.id, ids, str(e.date))
                continue
            dated.append((d, n, e))
        names: Dict[Tuple[str, int], str] = {}
        sent: List[Tuple[Any, str]] = []
        legs: Dict[str, MG.Built] = {}                           # of multisport sessions: they take no name of their own
        for d, _, e in sorted(dated, key=lambda x: (x[0], x[1])):
            label = e.date
            self._id_checks("calendar", e.id, ids, label)
            if e.week_note is not None and (not isinstance(e.week_note, str) or len(e.week_note) > WEEK_NOTE_MAX):
                self.add("error", "calendar", e.id, "week_note", labelled(label, _m(
                    "validate.entry_week_note_long", "the week note is text of at most {max} characters",
                    max=WEEK_NOTE_MAX)))
            if e.from_plan is not None:
                if e.from_plan.instance not in self.instances:
                    self.add("error", "calendar", e.id, "from_plan", labelled(label, _m(
                        "validate.entry_instance_unknown", "it comes from plan instance '{instance}', which doesn't exist",
                        instance=str(e.from_plan.instance))))
                if not any(p.id == e.from_plan.plan for p in self.ws.plans):
                    self.add("error", "calendar", e.id, "from_plan", labelled(label, _m(
                        "validate.entry_plan_unknown", "it comes from plan '{plan}', which doesn't exist",
                        plan=str(e.from_plan.plan))))
            if e.frozen:
                self._sport("calendar", e.id, e.sport, label)
                continue
            try:
                built = self.check_day(e, "calendar", e.id, label)
            except Exception as ex:
                self.add("error", "calendar", e.id, None, labelled(label, _internal(ex)))
                continue
            if built is None:
                continue
            day, version = built
            if e.multi is not None:
                legs[e.id] = (day, self.engine.payload(day)[0], version)
                continue
            if plan_only(e, self.workouts) or day.sport.garmin_blocker(day):   # not sent: takes no name
                continue
            sent.append(built)
            if not day.sport.stops_the_rest():
                continue
            # QoL-16 (D-W285): one name may hold two versions across a pace change (one Garmin workout each); inside
            # one pace period it stays an error
            key = (day.name, day.period)
            if names.setdefault(key, version) != version:
                self.add("error", "calendar", e.id, None, labelled(label, _m(
                    "validate.two_workouts_one_name", "Two different workouts are both named '{name}'. Make the name "
                    "patterns unique.", name=day.name)))
        for w in MG.wholes(self.ws, legs, {}, lambda e: plan_only(e, self.workouts),
                           lambda d: d.sport.garmin_blocker(d)) if legs else ():
            if w.day is None:
                continue
            sent.append((w.day, w.version))
            if len(w.name) > NAME_WARN_LENGTH:
                self.add("warning", "calendar", w.legs[0].id, None, labelled(w.legs[0].date, _m(
                    "validate.name_long", "name longer than {max} characters may be cut on the watch: {name}",
                    max=NAME_WARN_LENGTH, name=w.name)))
        if legs:
            sent.sort(key=lambda x: session_key(x[0].entry))
        kept = names_kept(sent)
        for day, version in sent:                                # the others: a push leaves out what isn't kept
            if kept[(day.name, day.period)] != version and not day.sport.stops_the_rest():
                self.add("warning", "calendar", day.entry.id, None, labelled(day.entry.date, _m(
                    "validate.left_out_same_name", "Another workout is also named '{name}': a push to Garmin leaves this "
                    "session out. Make the name patterns unique.", name=day.name)))
