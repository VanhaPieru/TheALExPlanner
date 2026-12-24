"""The race day form (WP17 M8, docs/sports/multisport.md#race-days): what ``POST /api/preview/race`` answers and what
``POST /api/plans/{id}/race-day`` writes. Pure, as ``alex/ops.py``: rows, patches, or ``OpsError``.

``form`` turns a race (or the rows as the athlete changed them) into one row per leg: its workout, its zone with the value
it gives on that date, its time, and a body the browser sends back as it is: ``PUT /api/calendar/multi`` on the calendar,
``POST /api/plans/{id}/race-day`` in a plan. Which sports a race has, its distances and its starting zones are
``alex/sports/races.py``'s; how a distance becomes a session is each sport's (``SportModule.race_leg``).

**The workout of a leg**, unless the athlete picked one: the one its sport had in the last race made with the form, else the
race workout added by an earlier one, else a new one, added once per sport in the same change.
"""
from __future__ import annotations

import copy
import datetime as dt
import random
import re
from typing import Any, Dict, List, Mapping, Optional, Sequence, Tuple

from alex import messages
from alex import model as M
from alex import multisport as MS
from alex import ops
from alex import plans as P
from alex import workout_template as WT
from alex.engine import Engine, EngineError
from alex.messages import msg as _m
from alex.profile import profile_on, resolved_value, zone_order
from alex.sports import enabled_keys, get_sport
from alex.sports.base import SportModule, sport_word
from alex.sports.races import RACES, Race, race_of
from alex.store import Patch
from alex.units import units_of
from alex.validate import validate_day

#: The languages a race workout's name exists in: one added in the other language is still the athlete's race workout.
LANGS = ("en", "fr")
#: The bounds of a leg's distance, metres.
METRES_MIN, METRES_MAX = 50, 300000
_CLOCK = re.compile(r"([01]?\d|2[0-3]):([0-5]\d)")


def races(ws: M.Workspace, lang: str) -> List[Dict[str, Any]]:
    """Every proposed race, with the sports it needs that the athlete hasn't ticked."""
    enabled = enabled_keys(ws.profile)
    return [{"key": r.key, "name": r.title(lang), "legs": [{"sport": s, "metres": n} for s, n in r.legs],
             "missing": [s for s in r.sports if s not in enabled]} for r in RACES]


# ============================================================================= one leg's workout and zone
def _made_by_form(ws: M.Workspace, sport: SportModule, open_water: bool, taken: Dict[str, M.Workout]) -> Optional[M.Workout]:
    """The workout this sport had in the last race made with the form: on the calendar by date, else in a plan."""
    found = sorted((legs for legs in MS.legs_by_id(ws.calendar).values() if legs[0].multi.race),
                   key=lambda legs: legs[0].date, reverse=True)
    for plan in ws.plans:
        found += [legs for legs in MS.legs_by_id(plan.days).values() if legs[0].multi.race]
    for legs in found:
        for x in legs:
            wo = taken.get(x.workout)
            if wo is not None and wo.sport == sport.key and sport.fits_race(wo, open_water):
                return wo
    return None


class _Library:
    """The workouts a race's legs can use: the athlete's, and the ones the form would add."""

    def __init__(self, ws: M.Workspace, lang: str, profile: M.Profile):
        self.ws, self.lang, self.profile = ws, lang, profile
        self.by_id = {w.id: w for w in ws.workouts}
        self.new: Dict[Tuple[str, bool], M.Workout] = {}

    def offered(self, sport: SportModule, metres: float, open_water: bool) -> List[M.Workout]:
        """The athlete's workouts a leg can be, by name, with the new one first when they have no race workout yet."""
        mine = sorted((w for w in self.ws.workouts if w.sport == sport.key and sport.fits_race(w, open_water)),
                      key=lambda w: (w.name.casefold(), w.id))
        if self._own(sport, metres, open_water, mine) is not None:
            return mine
        made = self._made(sport, metres, open_water)
        return [made, *mine] if made is not None else mine

    def _own(self, sport: SportModule, metres: float, open_water: bool, mine: Sequence[M.Workout]) -> Optional[M.Workout]:
        """The race workout an earlier race day added."""
        names = [w.name.casefold() for w in (sport.race_workout(metres, open_water, g, self.profile) for g in LANGS) if w]
        return next((w for w in mine if w.name.strip().casefold() in names), None)

    def _made(self, sport: SportModule, metres: float, open_water: bool) -> Optional[M.Workout]:
        """The workout to add, the same one for every leg of that sport."""
        key = (sport.key, open_water)
        if key not in self.new:
            wo = sport.race_workout(metres, open_water, self.lang, self.profile)
            if wo is None:
                return None
            wo.id = ops.slug_id("wo_", wo.name, [*self.by_id, *(w.id for w in self.new.values())])
            if not any(t.key == wo.type and t.sport == sport.key for t in self.ws.types):
                wo.type = WT.common_type(self.ws, sport.key)
            self.new[key] = wo
        return self.new[key]

    def pick(self, sport: SportModule, metres: float, open_water: bool, asked: Optional[str]) -> Optional[M.Workout]:
        """The workout of a leg: the one asked for when it fits, else the usual one."""
        offered = self.offered(sport, metres, open_water)
        hit = next((w for w in offered if w.id == asked), None) if asked else None
        return (hit or _made_by_form(self.ws, sport, open_water, self.by_id) or self._own(sport, metres, open_water, offered)
                or next(iter(offered), None))


def _value(zone: M.Zone, sport: SportModule, profile: M.Profile, settings: M.Settings) -> str:
    """What a zone gives on that date: "220–235 W", "1:52 /100 m", "4:55–5:05/km"; "" when the profile lacks its value."""
    units = units_of(settings)
    try:
        r = resolved_value(sport.resolve_zone(zone, profile, settings), sport, profile, units)
    except ValueError:
        return ""
    low, high = (r or {}).get("low_text"), (r or {}).get("high_text")
    if r is None or r["kind"] == "None" or (low is None and high is None):
        return ""
    unit = sport.value_unit(r["kind"])
    if unit == "/km" and units.imperial:
        unit = "/mi"
    if r["is_cap"] or low is None:
        return f"≤ {high}{unit}"
    return f"{low}{unit}" if high in (None, low) else f"{low}–{high}{unit}"


def _own_target(ws: M.Workspace, wo: M.Workout, sport: SportModule) -> Optional[M.Zone]:
    """The zone the workout's only step has by itself: its own, else its type's; None for no target."""
    block = sport.race_target_block(wo)
    if block is None:
        return None
    key = block.target or next((t.default_zone for t in ws.types if t.key == wo.type), None)
    return next((z for z in ws.zones if z.key == key), None)


# ============================================================================= the form
def _rows_asked(ws: M.Workspace, race: Optional[Race], body: Mapping[str, Any]) -> List[Dict[str, Any]]:
    """The rows to work out: the ones sent, else the race's own."""
    if body.get("legs") is not None:
        return [dict(x) for x in body["legs"]]
    return [{"sport": s, "metres": n} for s, n in race.legs] if race is not None else []


def _check(ws: M.Workspace, race: Optional[Race], rows: Sequence[Mapping[str, Any]]) -> None:
    enabled = enabled_keys(ws.profile)
    for i, row in enumerate(rows):
        key = row["sport"]
        if not MS.can_be_leg(key):
            raise ops.bad_request(_m("multisport.sport", "{sport} can't be part of a multisport session: separate it first",
                                     sport=sport_word(key)), f"body.legs[{i}].sport")
        if key not in enabled:
            raise ops.bad_request(_m("race.sport_off", "This race needs {sport}: tick it in Profile > Sports first",
                                     sport=sport_word(key, get_sport(key).label())), f"body.legs[{i}].sport")
        if not METRES_MIN <= row["metres"] <= METRES_MAX:
            raise ops.bad_request(_m("race.distance", "Leg {leg}: the distance is {min} m to {max} km", leg=i + 1,
                                     min=METRES_MIN, max=METRES_MAX // 1000), f"body.legs[{i}].metres")


def form(ws: M.Workspace, body: Mapping[str, Any], lang: str = "en") -> Dict[str, Any]:
    """``POST /api/preview/race``. ``body`` holds only what was sent: a leg's ``workout``, ``target``, ``gap`` or
    ``open_water`` left out is the race's own; ``target`` null is the workout's own. Without a race or legs: the races
    alone."""
    out: Dict[str, Any] = {"races": races(ws, lang), "race": None, "name": None, "date": None, "start": None,
                           "legs": [], "seconds": 0, "ends": None, "plan_only": False, "can_send_rest": False,
                           "send_rest": bool(body.get("send_rest")), "adds": [], "issues": [], "valid": False, "body": None}
    race = race_of(body.get("race"))
    asked = _rows_asked(ws, race, body)
    if not asked:
        return out
    _check(ws, race, asked)
    date = ops.parse_date(body.get("date"), "body.date")
    clock = _CLOCK.fullmatch(body.get("start") or "")
    start = f"{int(clock[1]):02d}:{clock[2]}" if clock else body.get("start") or None
    profile = profile_on(ws.profile, date)
    zones = {z.key: z for z in ws.zones}
    order = zone_order(ws)
    lib = _Library(ws, lang, profile)
    rows: List[Dict[str, Any]] = []
    legs: List[M.CalendarEntry] = []
    used: Dict[str, M.Workout] = {}
    for i, a in enumerate(asked):
        sport, metres, last = get_sport(a["sport"]), a["metres"], i == len(asked) - 1
        choice = "open_water" in sport.workout_keys()
        open_water = choice and a.get("open_water") is not False
        wo = lib.pick(sport, metres, open_water, a.get("workout"))
        if wo is None:
            raise ops.bad_request(_m("race.no_workout", "Leg {leg}: none of your workouts can be this leg", leg=i + 1),
                                  f"body.legs[{i}].workout")
        new = wo.id not in lib.by_id
        if new:
            used[wo.id] = wo
        takes_zone = sport.plan_only(wo) or sport.race_target_block(wo) is not None
        wanted = a["target"] if "target" in a else (race.zones.get(sport.key) if race is not None else None)
        zone = zones.get(wanted) if takes_zone and wanted else None
        if zone is not None and zone.sport != sport.key:
            zone = None
        own = _own_target(ws, wo, sport)
        made = sport.race_leg(wo, metres, zone, profile)
        gap = a["gap"] if "gap" in a else (race.gaps[i] if race is not None and i < len(race.gaps) else None)
        leg = M.CalendarEntry(id=f"leg_{i + 1}", date=date.isoformat() if date else "", sport=sport.key, workout=wo.id,
                              start=start if i == 0 else None,
                              multi=M.Multi(id="ms_race", leg=i + 1, gap=None if last else gap or None,
                                            time=a.get("time") or None, km=made.km))
        for k, v in made.fields.items():
            setattr(leg, k, {b: M.from_dict(M.BlockOverride, o) for b, o in v.items()} if k == "overrides" else v)
        legs.append(leg)
        rows.append({
            "leg": i + 1, "sport": sport.key, "metres": metres, "unit": sport.race_unit(),
            "open_water": open_water if choice else None, "workout": wo.id, "new": new,
            "workouts": [{"id": w.id, "name": w.name, "new": w.id not in lib.by_id}
                         for w in lib.offered(sport, metres, open_water)],
            "target": zone.key if zone is not None else None, "takes_target": takes_zone,
            "zones": [{"key": k, "name": zones[k].name or k, "value": _value(zones[k], sport, profile, ws.settings)}
                      for k in order if zones[k].sport == sport.key],
            "value": _value(zone or own, sport, profile, ws.settings) if zone or own else "",
            "own_target": (own.name or own.key) if own is not None else None,
            "gap": leg.multi.gap, "time": leg.multi.time, "estimate": None, "seconds": None,
            "plan_only": sport.plan_only(wo), "fields": {"workout": wo.id, "sport": sport.key, **made.fields},
            "issues": []})
    after = copy.copy(ws)
    after.workouts = [*ws.workouts, *used.values()]
    engine = Engine(after)
    for row, leg in zip(rows, legs):
        issues = ops.issues_of(validate_day(after, leg, "calendar", leg.id, _m("race.leg", "Leg {leg}", leg=row["leg"])))
        try:
            day = engine.resolve_day(leg)
            engine.payload(day)
            row["estimate"] = round(day.duration_s)
        except EngineError as e:
            text = messages.text_of(e)
            if not any(x["severity"] == "error" for x in issues):
                issues.append(ops.issue("error", "calendar", leg.id, None, text))
        row["seconds"] = round(MS.time_seconds(leg.multi.time) or row["estimate"] or 0) or None
        row["issues"] = issues
    first = legs[0].multi
    first.race, first.name = race.key if race is not None else None, _name(body, race, lang)
    first.send_rest = True if body.get("send_rest") else None
    for x, field, text in MS.problems(legs, MS.ON_CALENDAR, lambda e: e.sport,
                                      lambda e: rows[e.multi.leg - 1]["plan_only"]):
        where = out["issues"] if field in ("multi", "multi.name") else rows[x.multi.leg - 1]["issues"]
        where.append(ops.issue("error", "calendar", x.id, field, text))
    if start and clock is None:
        out["issues"].append(ops.issue("error", "calendar", legs[0].id, "start", _m(
            "race.start", "the start time is HH:MM, got {value}", value=f'"{start}"')))
    stay = [r["plan_only"] for r in rows]
    can_send = any(stay) and not all(stay)
    if not can_send:
        first.send_rest = None
    total = round(MS.total_seconds(legs, [r["estimate"] for r in rows]))
    whole = {k: v for k, v in (("name", first.name), ("race", first.race), ("send_rest", first.send_rest)) if v is not None}
    out.update(
        race=first.race, name=first.name, date=legs[0].date or None, legs=rows, seconds=total,
        start=start, ends=_clock_after(start, total), plan_only=MS.stays_in_app(first, stay), can_send_rest=can_send,
        send_rest=bool(first.send_rest), adds=[{"id": w.id, "name": w.name, "sport": w.sport} for w in used.values()],
        valid=not any(x["severity"] == "error" for x in [*out["issues"], *(x for r in rows for x in r["issues"])]),
        body={**({"date": legs[0].date} if date else {}), **({"start": legs[0].start} if legs[0].start else {}), **whole,
              "workouts": [M.to_dict(w) for w in used.values()],
              "legs": [{"fields": r["fields"], **{k: v for k, v in (("gap", x.multi.gap), ("time", x.multi.time),
                                                                    ("km", x.multi.km)) if v is not None}}
                       for r, x in zip(rows, legs)]})
    return out


def _name(body: Mapping[str, Any], race: Optional[Race], lang: str) -> Optional[str]:
    """The name typed, else the race's."""
    return (body.get("name") or "").strip() or (race.title(lang) if race is not None else None)


def _clock_after(start: Optional[str], seconds: float) -> Optional[str]:
    """The time of day it is done, to the minute; None without a readable start."""
    m = _CLOCK.fullmatch(start or "")
    if not m:
        return None
    minutes = (int(m[1]) * 60 + int(m[2]) + int(seconds / 60 + 0.5)) % 1440
    return f"{minutes // 60:02d}:{minutes % 60:02d}"


# ============================================================================= in a plan
def add_to_plan(ws: M.Workspace, plan: M.Plan, body: Mapping[str, Any],
                rng: Optional[random.Random] = None) -> Tuple[List[Patch], M.Plan, str]:
    """``POST /api/plans/{id}/race-day``: the form's ``body`` as joined days of one cell of ``plan``, its new workouts and
    the plan in one change. ``mark``: "final" (the plan is then anchored on it, as when a final race is marked in the
    builder), "tune_up", or none."""
    raw = list(body.get("legs") or [])
    if not MS.MIN_LEGS <= len(raw) <= MS.MAX_LEGS:
        raise ops.bad_request(_m("multisport.count", "a multisport session has {min} to {max} legs, not {count}",
                                 min=MS.MIN_LEGS, max=MS.MAX_LEGS, count=len(raw)), "body.legs")
    if not 1 <= body["week"] <= plan.weeks:
        raise ops.bad_request(_m("race.week", "the plan has {weeks} weeks: there is no week {week}", weeks=plan.weeks,
                                 week=body["week"]), "body.week")
    if body.get("mark") == "final" and any(d.race == "final" for d in plan.days):
        raise ops.bad_request(_m("race.has_final", "the plan already has a final race: take its mark off first"), "body.mark")
    patches: List[Patch] = []
    ws = copy.copy(ws)
    ws.workouts = list(ws.workouts)
    for wo in body.get("workouts") or []:
        made, obj, _ = ops.create_library(ws, "workout", wo, wo.sport or ops.default_sport(ws), rng)
        patches += made
        ws.workouts.append(obj)
    new = copy.deepcopy(plan)
    days: List[M.PlanDay] = []
    for i, leg in enumerate(raw):
        fields = {k: v for k, v in (leg.get("fields") or {}).items()
                  if k not in ("id", "week", "weekday", "slot", "date", "start", "race", "multi")}
        try:
            day = M.from_dict(M.PlanDay, fields, f"body.legs[{i}].fields")
        except ValueError as e:
            raise ops.bad_request(messages.text_of(e), f"body.legs[{i}].fields") from None
        day.week, day.weekday, day.slot = body["week"], body["weekday"], body.get("slot")
        sport = day.sport or ops.workout_sport(ws, day.workout)
        day.sport = sport if sport != plan.sport else None
        days.append(day)
    new.days += days
    P.ensure_day_ids(new, rng)
    id_ = MS.new_id(days[0].id, {d.multi.id for d in plan.days if d.multi is not None})
    for i, (day, leg) in enumerate(zip(days, raw)):
        day.multi = M.Multi(id=id_, leg=i + 1, **{k: leg.get(k) for k in ("gap", "time", "km")})
    for k in MS.FIRST_ONLY:
        v = body.get(k)
        setattr(days[0].multi, k, v if (k, v) not in (("transitions", True), ("send_rest", False)) else None)
    days[-1].multi.gap = None
    if body.get("mark"):
        days[0].race = body["mark"]
    if body.get("mark") == "final":
        new.anchor = "race"
    patches.append(Patch(("plans", plan.id), None, M.to_dict(new)))
    return patches, new, f"Add a race day to plan '{plan.name}'"
