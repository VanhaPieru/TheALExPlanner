"""The bike sport (WP17 M5, docs/sports/bike.md): a ride is sized by time or by km, its zones are a % of the FTP and / or
a % of a heart rate, and a step may carry a cadence.

What is sent for a zone depends on what the profile has (sports/bike.md#targets): the definition the zone or the profile
asks for when the profile has its value, else the other one, else no target and the zone's name in the step's note. A
missing FTP or LTHR is never an error on a ride: a rider without a power meter gets heart rate, with nothing to switch.

Garmin (garmin-format.md#targets): a cycling workout, watts as ``power.zone``, bpm as ``heart.rate.zone``, the cadence
as the second target (as the only one when nothing else is sent). Repeats nest two deep (``NESTED``). Pure: no I/O.
"""
from __future__ import annotations

import dataclasses
import math
from typing import Any, Dict, List, Optional, Sequence, Tuple

from alex.messages import msg as _m
from alex.model import (Block, Cadence, HrSpec, Issue, NormStep, NormTarget, PowerSpec, Profile, ProfileBike, ProfileHr,
                        Set, Settings, Workout, WorkoutTemplate, WorkoutType, Workspace, Zone)
from alex.sports import garmin_steps, heart
from alex.sports.base import (BLOCK_FIELDS, DISTANCE, FILL_OPTIONAL, TIME, Estimate, PatternChoice, ResolvedTarget,
                              SportModule, Step, StepEnd, WorkoutContext, in_block, issue, labelled, set_label,
                              workout_label, zone_label)
from alex.sports.lengths import joined_lengths, length_parts
from alex.units import MI_KM, Units, units_of
from alex.util import excel_round, fmt_hours, fmt_mmss

GARMIN_SPORT = {"sportTypeId": 2, "sportTypeKey": "cycling", "displayOrder": 2}
#: Block step type -> Garmin (stepTypeId, stepTypeKey). Ride is steady riding, Interval is work: Garmin has one word.
GARMIN_STEP = {"Warm-up": (1, "warmup"), "Ride": (3, "interval"), "Interval": (3, "interval"),
               "Recovery": (4, "recovery"), "Rest": (5, "rest"), "Cool-down": (2, "cooldown")}
STEP_TYPES = tuple(GARMIN_STEP)
END_KINDS = ("Time", "Distance", "Lap button", "Fill")
UNITS = ("min", "s", "km", "mi")
SET_KINDS = ("Tempo", "Sweet spot", "Threshold", "VO2max", "Anaerobic", "Sprints", "Cadence", "Over-unders", "Test")
#: A set of this kind goes by its own name: its lengths don't say what it is.
NAMED_KIND = "Over-unders"
RECOVERY_PARAMS = {"Time": "recovery_time", "% of rep": "recovery_pct", "Lap button": "recovery_lap_km"}
ZONE_MODES = ("power", "hr")
TARGET_POWER = {"workoutTargetTypeId": 2, "workoutTargetTypeKey": "power.zone", "displayOrder": 2}
TARGET_CADENCE = {"workoutTargetTypeId": 3, "workoutTargetTypeKey": "cadence", "displayOrder": 3}

MAX_REPEAT_DEPTH = 2
#: Whether a repeat in a repeat is sent as one (sports/bike.md#targets). False writes the outer one out, pass after
#: pass: the answer if a rider's device can't run it, not a setting.
NESTED = True

#: The average speed of the estimates while the rider has typed none, km/h.
SPEED_KMH = 28.0
#: Limits (sports/bike.md#data): the profile's values, a zone's %, a cadence.
FTP_MIN, FTP_MAX = 50, 600
HR_MIN, HR_MAX = 60, 250
SPEED_MIN, SPEED_MAX = 10, 60
POWER_PCT_MIN, POWER_PCT_MAX = 1, 300
HR_PCT_MIN, HR_PCT_MAX = 30, 130                 # above 100: a % of the LTHR
CADENCE_MIN, CADENCE_MAX = 30, 200
KM_MAX = 300.0                                   # one ride (sports/bike.md#limits)
WATTS_WARN = 1000                                # some devices may not show a target above it
NEAR_MAX_BPM = 5                                 # an HR zone that starts at the max HR is sent as max - 5 to max
CAP_ROOM_BPM = 20                                # a cap that ends at or below the settings' floor starts this much lower

#: The workout a race day adds, by language.
RACE_NAMES = {"en": "Race bike", "fr": "Vélo (épreuve)"}
#: key -> (English, French, % of FTP, % of LTHR; None as the low end = a cap, None = no definition)
#: (sports/bike.md#zones)
ZONES = (
    ("bike_recovery", "Recovery", "Récupération", (45, 55), (None, 68)),
    ("bike_endurance", "Endurance", "Endurance", (56, 75), (69, 83)),
    ("bike_tempo", "Tempo", "Tempo", (76, 90), (84, 94)),
    ("bike_sweet_spot", "Sweet spot", "Sweet spot", (88, 94), (90, 95)),
    ("bike_threshold", "Threshold", "Seuil", (91, 105), (95, 105)),
    ("bike_vo2max", "VO2max", "VO2 max", (106, 120), (106, 115)),
    ("bike_anaerobic", "Anaerobic", "Anaérobie", (121, 150), None),
    ("bike_sprint", "Sprint", "Sprint", (150, 200), None),
)
#: key -> (English, French, colour, quality, set kinds) (sports/bike.md#types)
TYPES = (
    ("bike_recovery", "Recovery ride", "Récupération", "#D3ECEA", False, ()),
    ("bike_endurance", "Endurance", "Endurance", "#A3D5D1", False, ()),
    ("bike_long", "Long ride", "Sortie longue", "#63B3AD", False, ()),
    ("bike_tempo", "Tempo", "Tempo", "#7FB8A4", True, ("Tempo",)),
    ("bike_sweet_spot", "Sweet spot", "Sweet spot", "#4C9F8B", True, ("Sweet spot",)),
    ("bike_threshold", "Threshold", "Seuil", "#2E7D6B", True, ("Threshold", "Over-unders")),
    ("bike_vo2max", "VO2max", "VO2 max", "#C77DB5", True, ("VO2max",)),
    ("bike_anaerobic", "Anaerobic", "Anaérobie", "#A8559A", True, ("Anaerobic",)),
    ("bike_sprints", "Sprints", "Sprints", "#7D3C7D", True, ("Sprints", "Cadence")),
    ("bike_test", "FTP test", "Test FTP", "#8C8C8C", True, ("Test",)),
)


def _num(v: Any) -> bool:
    return isinstance(v, (int, float)) and not isinstance(v, bool)


def _whole(v: Any, low: int, high: int) -> bool:
    return _num(v) and float(v).is_integer() and low <= v <= high


def _range(low: Any, high: Any) -> str:
    """"220-235", "90" when both ends are the same."""
    return f"{low:.0f}" if low == high else f"{low:.0f}-{high:.0f}"


def _pct(low: Any, high: Any) -> str:
    return f"{low:g}-{high:g}"


def _of(profile: Profile) -> ProfileBike:
    return profile.bike or ProfileBike()


def heart_rates(profile: Profile) -> ProfileHr:
    """The heart rates rides use: the bike's own max and LTHR, else the shared ones; the resting HR is shared."""
    own = _of(profile).hr
    hr = profile.hr
    return ProfileHr(max=own.max if own is not None and own.max is not None else hr.max, rest=hr.rest,
                     lthr=own.lthr if own is not None and own.lthr is not None else hr.lthr)


class BikeSport(SportModule):
    key = "bike"

    # ------------------------------------------------------------------ vocabulary
    def size_kinds(self) -> Tuple[str, ...]:
        return (TIME, DISTANCE)

    def fill_use(self) -> str:
        return FILL_OPTIONAL

    def step_types(self) -> Tuple[str, ...]:
        return STEP_TYPES

    def steps_without_zone(self) -> Tuple[str, ...]:
        return ("Rest",)

    def max_km(self) -> Optional[float]:
        return KM_MAX

    def end_kinds(self) -> Tuple[str, ...]:
        return END_KINDS

    def units(self) -> Tuple[str, ...]:
        return UNITS

    def set_kinds(self) -> Tuple[str, ...]:
        return SET_KINDS

    def recovery_params(self) -> Dict[str, str]:
        return dict(RECOVERY_PARAMS)

    def closing_step_type(self) -> str:
        return "Cool-down"

    def new_workout_default(self) -> WorkoutTemplate:
        """One Ride step that fills the ride, as an Endurance ride: the zone its type gives the step."""
        return WorkoutTemplate(type="bike_endurance", name_pattern="{extras} · {size}", description="", fill_min_km=None, halfway=False,
                               blocks=[Block(id="b1", kind="step", type="Ride", ends="Fill", share=1)])

    def race_workout(self, metres: float, open_water: bool, lang: str, profile: Profile) -> Optional[Workout]:
        name = RACE_NAMES.get(lang, RACE_NAMES["en"])
        return Workout(name=name, sport=self.key, type="bike_threshold", name_pattern=name + "{extras} · {size}",
                       blocks=[Block(id="b1", kind="step", type="Ride", ends="Fill", share=1, target="none")])

    def target_kinds(self) -> Tuple[str, ...]:
        return ("Power", "HR", "Cadence", "None")

    def zone_modes(self) -> Tuple[str, ...]:
        return ZONE_MODES

    def block_fields(self, kind: str) -> Optional[Tuple[str, ...]]:
        if kind == "step":
            return tuple(f for f in BLOCK_FIELDS["step"] if f != "progress_to") + ("cadence",)
        return super().block_fields(kind)

    def segment_fields(self) -> Tuple[str, ...]:
        return ("cadence",)

    def default_zones(self) -> List[Zone]:
        return [Zone(key=key, name=name, sport=self.key, power=PowerSpec(*power),
                     hr=HrSpec(basis="lthr", low_pct=hr[0], high_pct=hr[1]) if hr else None)
                for key, name, _fr, power, hr in ZONES]

    def default_types(self) -> List[WorkoutType]:
        return [WorkoutType(key=key, name=name, sport=self.key, color=color, quality=quality,
                            default_zone="bike_recovery" if key == "bike_recovery" else "bike_endurance",
                            main_kinds=list(kinds) or None)
                for key, name, _fr, color, quality, kinds in TYPES]

    def zone_names(self, lang: str) -> Dict[str, str]:
        return {z[0]: z[2] for z in ZONES} if lang == "fr" else {}

    def type_names(self, lang: str) -> Dict[str, str]:
        return {t[0]: t[2] for t in TYPES} if lang == "fr" else {}

    # ------------------------------------------------------------------ lengths and text
    def length_text(self, length: float, unit: str, thousands: bool = False) -> str:
        return "".join(length_parts(length, unit, thousands))

    def rep_end(self, length: float, unit: str) -> StepEnd:
        if unit == "min":
            return StepEnd("time", sec=length * 60)
        if unit == "s":
            return StepEnd("time", sec=length)
        if unit == "km":
            return StepEnd("distance", km=length)
        if unit == "mi":
            return StepEnd("distance", km=length * MI_KM)
        return super().rep_end(length, unit)

    def duration_text(self, sec: float) -> str:
        """"20:00", and "2h30" from an hour on."""
        return fmt_mmss(sec) if sec < 3600 else fmt_hours(sec)

    def between_sets_note(self) -> str:
        return "Easy spin between sets"

    def ics_category(self) -> str:
        return "Cycling"

    def activity_noun(self) -> str:
        return "ride"

    def can_be_leg(self) -> bool:
        return True

    # ------------------------------------------------------------------ zones
    def _usable(self, zone: Zone, mode: str, profile: Profile) -> bool:
        """Whether the profile has what the zone's ``mode`` definition is worked out from (a zone without it: no)."""
        if mode == "power":
            return zone.power is not None and _of(profile).ftp is not None
        return mode == "hr" and zone.hr is not None and heart.usable(zone.hr.basis, heart_rates(profile))

    def sent_mode(self, zone: Zone, profile: Profile) -> Tuple[Optional[str], str]:
        """sports/bike.md#targets: the wanted definition when the profile has its value, else the other one, else
        nothing."""
        wanted, why = (zone.mode, "zone") if zone.mode else (_of(profile).zone_mode or "power", "profile")
        if self._usable(zone, wanted, profile):
            return wanted, why
        other = "hr" if wanted == "power" else "power"
        if self._usable(zone, other, profile):
            return other, "only_definition" if getattr(zone, wanted, None) is None else "profile_gap"
        return None, "profile_gap" if zone.power is not None or zone.hr is not None else "none"

    def _power(self, zone: Zone, profile: Profile) -> Optional[ResolvedTarget]:
        """The zone in watts, 1 W apart at least; None when its low end is above its high one (the validator says it)."""
        ftp = _of(profile).ftp
        if zone.power.low_pct > zone.power.high_pct:
            return None
        low = excel_round(zone.power.low_pct / 100 * ftp)
        high = excel_round(zone.power.high_pct / 100 * ftp)
        return ResolvedTarget(key=zone.key, kind="Power", low=low, high=high if high > low else low + 1)

    def _hr(self, zone: Zone, profile: Profile, settings: Settings) -> Optional[ResolvedTarget]:
        """The zone in bpm, by the same rules."""
        hr = heart_rates(profile)
        spec = zone.hr
        if spec.low_pct is not None and spec.low_pct > spec.high_pct:
            return None
        high = heart.bpm(spec.high_pct, spec.basis, hr)
        cap = spec.low_pct is None
        low = settings.hr_cap_floor_bpm if cap else heart.bpm(spec.low_pct, spec.basis, hr)
        if hr.max is not None and high > hr.max:
            high = hr.max                                     # nobody rides above it: the target ends there
            if not cap and low >= high:
                low = high - NEAR_MAX_BPM
        if cap and low >= high:
            low = high - CAP_ROOM_BPM
        return ResolvedTarget(key=zone.key, kind="HR", low=low, high=high if high > low else low + 1, is_cap=cap)

    def resolve_definitions(self, zone: Zone, profile: Profile, settings: Settings) -> Dict[str, ResolvedTarget]:
        """The definitions the profile has a value for: a missing one is not an error. An inverted one is left out too."""
        out = {}
        if self._usable(zone, "power", profile):
            out["power"] = self._power(zone, profile)
        if self._usable(zone, "hr", profile):
            out["hr"] = self._hr(zone, profile, settings)
        return {k: rt for k, rt in out.items() if rt is not None}

    def resolve_zone(self, zone: Zone, profile: Profile, settings: Settings) -> ResolvedTarget:
        mode, why = self.sent_mode(zone, profile)
        rt = None
        if mode is not None:
            rt = self._power(zone, profile) if mode == "power" else self._hr(zone, profile, settings)
        if rt is None:
            return ResolvedTarget(key=zone.key, kind="None", mode_from=why, name=zone.name or zone.key)
        return dataclasses.replace(rt, mode_from=why)

    def step_target(self, step: Step, resolved: Optional[ResolvedTarget]) -> Optional[ResolvedTarget]:
        """The step's cadence beside its zone's target; alone when the zone sends nothing (the note keeps its name)."""
        c = getattr(step.source, "cadence", None)
        if c is None:
            return resolved
        cadence = ResolvedTarget(key="", kind="Cadence", low=c.low, high=c.high)
        if resolved is None or resolved.kind == "None":
            return dataclasses.replace(cadence, name=resolved.name if resolved is not None else None)
        return dataclasses.replace(resolved, secondary=cadence)

    def value_unit(self, kind: str) -> str:
        return {"Power": " W", "Cadence": " rpm"}.get(kind) or super().value_unit(kind)

    def definition_text(self, zone: Zone) -> str:
        if zone.power is not None:
            return f"{_pct(zone.power.low_pct, zone.power.high_pct)} % FTP"
        if zone.hr is not None:
            of = {"max": "max HR", "hrr": "HR reserve"}.get(zone.hr.basis, "LTHR")
            return (f"≤{zone.hr.high_pct:g} % {of}" if zone.hr.low_pct is None
                    else f"{_pct(zone.hr.low_pct, zone.hr.high_pct)} % {of}")
        return ""

    def zone_rank(self, zone: Zone, resolved: Dict[str, ResolvedTarget]) -> Optional[Tuple[Any, ...]]:
        """By the middle of the % of FTP, then the zones with only an HR by their high end, then the others."""
        if zone.power is not None:
            return (0, (zone.power.low_pct + zone.power.high_pct) / 2, zone.power.high_pct)
        if zone.hr is not None:
            hr = resolved.get("hr")
            return (1, float(hr.high) if hr is not None else 0.0, zone.hr.high_pct)
        return (2, 0.0, 0.0)

    def target_text(self, target: Optional[ResolvedTarget], units: Optional[Units] = None) -> str:
        if target is None:
            return ""
        beside = f", {_range(target.secondary.low, target.secondary.high)} rpm" if target.secondary is not None else ""
        if target.kind == "Power":
            return f"@ {_range(target.low, target.high)} W" + beside
        if target.kind == "HR":
            return (f"HR ≤{target.high:.0f}" if target.is_cap else f"HR {_range(target.low, target.high)}") + beside
        if target.kind == "Cadence":
            return f"@ {_range(target.low, target.high)} rpm"
        return ""

    # ------------------------------------------------------------------ naming
    def pattern_name(self, set_: Set, choice: PatternChoice, pattern_default_pct: Optional[float],
                     zones: Dict[str, Zone]) -> str:
        """"2×20 min", "3×8×30s"; a recovery % that isn't the pattern's own adds " (50% rec)"."""
        name = super().pattern_name(set_, choice, pattern_default_pct, zones)
        rec = set_.segments[0].recovery
        pct = choice.recovery_pct
        if rec is not None and rec.by == "% of rep" and choice.sets * choice.reps > 1 and pct != (pattern_default_pct or 0):
            name += f" ({pct:g}% rec)"
        return name

    def set_auto_name(self, set_: Set, zones: Optional[Dict[str, Zone]] = None) -> str:
        if set_.kind == NAMED_KIND and set_.name:
            return set_.name
        text = joined_lengths(set_.segments)
        count = f"{set_.sets}×" if (set_.sets or 1) > 1 else ""
        return count + (f"({text})" if count and len(set_.segments) > 1 else text)

    # ------------------------------------------------------------------ completed activities
    def garmin_activity_types(self) -> Tuple[str, ...]:
        # road_biking, mountain_biking, indoor_cycling, virtual_ride... (planned-vs-done.md#done-per-sport)
        return ("cycling", "biking", "virtual_ride", "cyclocross", "e_bike")

    def accepts_activity(self, type_key: Optional[str]) -> bool:
        return super().accepts_activity(type_key) and "motorcycling" not in type_key

    def judges_power(self) -> bool:
        return True

    # ----------------------------------------------------------------- the max HR log (planned-vs-done.md#max-hr-log)
    def max_hr_tools(self) -> Any:
        """Rides have the log, not the race-time predictor (``fitness_tools``)."""
        from alex.sports import bike_fitness
        return bike_fitness

    # ------------------------------------------------------------------ Garmin's own FTP (planned-vs-done.md)
    def garmin_value_call(self) -> Optional[Tuple[str, Tuple[Any, ...], Any]]:
        return "get_power_zones_for_sport", ("cycling",), _m("sport_bike.garmin_ftp", "the cycling FTP")

    def read_garmin_value(self, answer: Any) -> Dict[str, Any]:
        """The FTP in whole watts; the zone limits that come with it are left where they are."""
        row = next((x for x in (answer if isinstance(answer, list) else [answer]) if isinstance(x, dict)), {})
        ftp = row.get("functionalThresholdPower")
        value, message = None, None
        if not _num(ftp) or not math.isfinite(ftp) or ftp == 0:
            message = _m("sport_bike.garmin_no_ftp", "Garmin has no cycling FTP for this account.")
        elif not FTP_MIN <= round(ftp) <= FTP_MAX:
            message = _m("sport_bike.garmin_ftp_range", "Garmin answered {value} W, outside {min} to {max} W. Nothing was "
                                                        "changed.", value=round(ftp), min=FTP_MIN, max=FTP_MAX)
        else:
            value = round(ftp)
        return {"path": "bike.ftp", "unit": "W", "value": value, "message": message}

    # ------------------------------------------------------------------ Garmin encoding
    def garmin_sport_type(self) -> Dict[str, Any]:
        return dict(GARMIN_SPORT)

    def garmin_step_type(self, step_type: str) -> Dict[str, Any]:
        try:
            sid, key = GARMIN_STEP[step_type]
        except KeyError:
            raise ValueError(_m("sport_bike.step_type_one_of", "Step type must be one of {choices}",
                                choices=', '.join(STEP_TYPES))) from None
        return {"stepTypeId": sid, "stepTypeKey": key, "displayOrder": sid}

    def max_repeat_depth(self) -> int:
        return MAX_REPEAT_DEPTH

    def sends_nested_repeats(self) -> bool:
        return NESTED

    def garmin_target(self, target: Optional[ResolvedTarget]) -> Dict[str, Any]:
        if target is not None and target.kind in ("Power", "Cadence"):
            out = {"targetType": dict(TARGET_POWER if target.kind == "Power" else TARGET_CADENCE),
                   "targetValueOne": float(target.low), "targetValueTwo": float(target.high)}
        else:
            out = super().garmin_target(target)
        if target is not None and target.secondary is not None:
            out.update(secondaryTargetType=dict(TARGET_CADENCE), secondaryTargetValueOne=float(target.secondary.low),
                       secondaryTargetValueTwo=float(target.secondary.high))
        return out

    # ------------------------------------------------------------------ back from Garmin and from frozen days
    def normalise_garmin_steps(self, payload: Dict[str, Any]) -> List[NormStep]:
        """The neutral reader, with the second target kept beside the first."""
        def step(st: Dict[str, Any]) -> NormStep:
            out = garmin_steps.read_step(st)
            if (st.get("targetType") or {}).get("workoutTargetTypeKey") not in (None, "no.target"):
                out.secondary = garmin_steps.secondary_target(st)
            return out
        return garmin_steps.walk(payload, step)

    def step_type_from_norm(self, step_type: str) -> str:
        return {"warmup": "Warm-up", "cooldown": "Cool-down", "interval": "Interval", "recovery": "Recovery",
                "rest": "Rest"}.get(step_type, "Ride")

    def target_from_norm(self, step: NormStep) -> Optional[ResolvedTarget]:
        def read(t: Optional[NormTarget]) -> Optional[ResolvedTarget]:
            kind = {"power": "Power", "hr": "HR", "cadence": "Cadence"}.get(t.type) if t is not None else None
            if kind is None or t.low is None or t.high is None:
                return None
            return ResolvedTarget(key="", kind=kind, low=t.low, high=t.high)
        first, second = read(step.target), read(step.secondary)
        if first is None or second is None:
            return first or second
        return dataclasses.replace(first, secondary=second)

    def block_fields_from_norm(self, step: NormStep) -> Dict[str, Any]:
        for t in (step.secondary, step.target):
            if t is not None and t.type == "cadence" and t.low is not None and t.high is not None:
                return {"cadence": Cadence(low=int(t.low), high=int(t.high))}
        return {}

    def event_lines(self, day: Any) -> Optional[List[str]]:
        """The ride's steps, a repeat on one line. A frozen day has the lines it kept, else its summary's."""
        kept = getattr(day, "lines", None)
        if kept is None:
            kept = getattr(day, "summary_parts", None) or getattr(getattr(day, "day", None), "summary_parts", None)
        return list(kept) if kept is not None else [p for p in (getattr(day, "summary", "") or "").split(" → ") if p]

    def lines_from_norm(self, ws: Workspace, steps: Sequence[NormStep],
                        extras: Optional[Dict[str, Any]] = None) -> Optional[List[str]]:
        """The ride's steps as its summary said them, with the watts and heart rates of then."""
        units = units_of(ws.settings)

        def text(n: NormStep) -> str:
            if n.kind == "repeat":
                return (f"{n.count or 1} × [" + ", ".join(text(c) for c in n.steps or []) + "]"
                        + (" (none after the last)" if n.skip_last else ""))
            if n.end == "distance":
                label = self.distance_text(float(n.end_value or 0) / 1000, units)
            else:
                label = self.duration_text(float(n.end_value or 0)) if n.end == "time" else self.lap_text()
            target = self.target_from_norm(n)
            if target is not None and target.kind == "HR" and target.low == ws.settings.hr_cap_floor_bpm:
                target = dataclasses.replace(target, is_cap=True)
            said = [self.step_type_from_norm(n.step_type or ""), label, self.target_text(target, units)]
            return " ".join(x for x in said if x) + (f" · {n.note}" if n.note else "")
        return [text(n) for n in steps]

    def seconds_from_norm(self, steps: Sequence[NormStep], profile: Optional[Profile] = None) -> Optional[float]:
        """The times, and the distances at the average speed; a lap-button step counts for nothing."""
        speed = (_of(profile).speed_kmh if profile is not None else None) or SPEED_KMH

        def of(n: NormStep) -> float:
            if n.kind == "repeat":
                inner = n.steps or []
                return sum(of(c) for c in inner) * int(n.count or 1) - (of(inner[-1]) if n.skip_last and inner else 0)
            if n.end == "time":
                return float(n.end_value or 0)
            return float(n.end_value or 0) / 1000 / speed * 3600 if n.end == "distance" else 0.0
        return float(round(sum(of(n) for n in steps)))

    # ------------------------------------------------------------------ estimates and profile
    def estimate(self, step: Step, target: Optional[ResolvedTarget], profile: Profile, settings: Settings) -> Estimate:
        """One average speed for every step (sports/bike.md#sizes-and-names)."""
        speed = _of(profile).speed_kmh or SPEED_KMH
        own = super().estimate(step, target, profile, settings)
        if step.end == "time":
            return Estimate(sec=own.sec, km=own.sec / 3600 * speed)
        return Estimate(sec=own.km / speed * 3600, km=own.km)

    def change_keys(self) -> Tuple[str, ...]:
        return ("bike.ftp", "bike.hr.max", "bike.hr.lthr")

    def sample_profile(self) -> Profile:
        out = super().sample_profile()
        out.hr.lthr = 160
        out.bike = ProfileBike(ftp=250)
        return out

    # ------------------------------------------------------------------ validation extras
    def _cadence_problem(self, c: Optional[Cadence]) -> Optional[str]:
        if c is None:
            return None
        if not (_whole(c.low, CADENCE_MIN, CADENCE_MAX) and _whole(c.high, CADENCE_MIN, CADENCE_MAX)):
            return _m("sport_bike.cadence_range", "a cadence is two whole numbers from {min} to {max} rpm", min=CADENCE_MIN,
                      max=CADENCE_MAX)
        if c.low > c.high:
            return _m("sport_bike.cadence_order", "the low cadence ({low}) can't be above the high one ({high})", low=c.low,
                      high=c.high)
        return None

    def validate_set(self, set_: Set, zones: Dict[str, Zone]) -> List[Issue]:
        out: List[Issue] = []
        label = set_label(set_.name or set_.id)

        def err(field: str, msg: str) -> None:
            out.append(issue("error", "set", set_.id, field, labelled(label, msg)))
        if set_.kind not in SET_KINDS:
            err("kind", _m("sport_bike.kind_one_of", "Kind must be one of {choices}", choices=', '.join(SET_KINDS)))
        for i, seg in enumerate(set_.segments):
            if seg.unit not in UNITS:
                err(f"segments.{i}.unit", _m("validate.unit_one_of", "Unit must be one of {choices}",
                                             choices=', '.join(UNITS)))
            if seg.recovery is not None and seg.recovery.by == "Distance":
                err(f"segments.{i}.recovery.by", _m("sport_bike.recovery_by_one_of", "Recovery by must be one of {choices} "
                                                    "(or blank for none)", choices=', '.join(RECOVERY_PARAMS)))
            bad = self._cadence_problem(seg.cadence)
            if bad:
                err(f"segments.{i}.cadence", bad)
        return out

    def validate_workout(self, workout: Workout, blocks: Sequence[Block], context: WorkoutContext) -> List[Issue]:
        out: List[Issue] = []
        label = workout_label(workout.name or workout.id)

        def add(b: Block, field: Optional[str], msg: str) -> None:
            out.append(issue("error", "workout", workout.id, f"blocks.{b.id}" + (f".{field}" if field else ""),
                             labelled(label, in_block(b.id, msg))))

        def walk(bl: Sequence[Block], level: int) -> None:
            for b in bl:
                if b.kind in ("repeat", "set") and level + 1 > MAX_REPEAT_DEPTH:
                    add(b, None, _m("sport_bike.repeats_too_deep", "repeats nest {depth} deep (a repeat or a set inside "
                                    "a repeat); at most {max} allowed", depth=level + 1, max=MAX_REPEAT_DEPTH))
                if b.kind == "repeat":
                    walk(b.blocks or [], level + 1)
                elif b.kind == "step":
                    if b.type not in STEP_TYPES:
                        add(b, "type", _m("sport_bike.step_type_one_of", "Step type must be one of {choices}",
                                          choices=', '.join(STEP_TYPES)))
                    bad = self._cadence_problem(b.cadence)
                    if bad:
                        add(b, "cadence", bad)
        walk(blocks, 0)
        return out

    def validate_zone(self, zone: Zone, resolved: Dict[str, ResolvedTarget], profile: Profile,
                      units: Optional[Units] = None) -> List[Issue]:
        """The zone itself: what the profile lacks is never an error here (``validate_zones`` says it once)."""
        out: List[Issue] = []
        label = zone_label(zone.name or zone.key)

        def add(severity: str, field: str, msg: str) -> None:
            out.append(issue(severity, "zone", zone.key, field, labelled(label, msg)))

        def ends(field: str, low: Any, high: Any, least: int, most: int, optional_low: bool = False) -> bool:
            """Checks two % and their order."""
            ok = True
            for name, v in (("low_pct", low), ("high_pct", high)):
                if v is None and name == "low_pct" and optional_low:
                    continue                                  # no low end = a cap
                if not _num(v) or not least <= v <= most:
                    add("error", f"{field}.{name}", _m("sport_bike.pct_between_low", "the low % must be a number from {min} "
                                                       "to {max}", min=least, max=most) if name == "low_pct" else
                        _m("sport_bike.pct_between_high", "the high % must be a number from {min} to {max}", min=least,
                           max=most))
                    ok = False
            if ok and low is not None and low >= high:
                add("error", f"{field}.low_pct", _m("sport_bike.pct_order", "the low % ({low}) must be below the high % "
                                                    "({high})", low=low, high=high))
                ok = False
            return ok

        if zone.mode is not None:
            if zone.mode not in ZONE_MODES:
                add("error", "mode", _m("sport_bike.mode_one_of", "mode must be one of {choices}",
                                        choices=', '.join(ZONE_MODES)))
            elif getattr(zone, zone.mode) is None:
                add("error", "mode", _m("sport_bike.mode_power_no_definition", "is set to send power but has no power "
                                        "definition") if zone.mode == "power" else
                    _m("sport_bike.mode_hr_no_definition", "is set to send HR but has no HR definition"))
        if zone.assumed_pace not in (None, ""):
            add("error", "assumed_pace", _m("sport_bike.no_assumed_pace", "a bike zone has no assumed pace: rides are "
                                            "estimated at the profile's average speed"))
        sent = self.sent_mode(zone, profile)[0]
        if zone.power is not None and ends("power", zone.power.low_pct, zone.power.high_pct, POWER_PCT_MIN, POWER_PCT_MAX):
            power = resolved.get("power")
            if sent == "power" and power is not None and power.high > WATTS_WARN:
                add("warning", "power.high_pct", _m("sport_bike.above_1000_w", "Above {watts} W some devices may not show "
                                                    "the target", watts=WATTS_WARN))
        if zone.hr is not None:
            if zone.hr.basis not in heart.BASES:
                add("error", "hr.basis", _m("sport_bike.hr_basis_one_of", "the HR basis must be one of {choices}",
                                            choices=', '.join(heart.BASES)))
            elif ends("hr", zone.hr.low_pct, zone.hr.high_pct, HR_PCT_MIN, HR_PCT_MAX, optional_low=True):
                hr = heart_rates(profile)
                if (sent == "hr" and zone.hr.low_pct is not None and hr.max is not None
                        and heart.bpm(zone.hr.low_pct, zone.hr.basis, hr) >= hr.max):
                    add("warning", "hr", _m("sport_bike.lthr_near_max", "The LTHR is close to the max HR: check both"))
        return out

    def validate_zones(self, zones: Sequence[Zone], profile: Profile, units: Optional[Units] = None) -> List[Issue]:
        """One warning while the profile has no value any of the zones can be sent with (sports/bike.md#targets)."""
        defined = [z for z in zones if z.power is not None or z.hr is not None]
        if not defined or any(self.sent_mode(z, profile)[0] for z in defined):
            return []
        return [issue("warning", "profile", None, "bike.ftp", _m(
            "sport_bike.no_target_yet", "Bike zones have no target yet: type an FTP, or an LTHR to use heart rate. Rides "
            "are sent with their times and zone names."))]

    def validate_profile(self, profile: Profile, units: Optional[Units] = None) -> List[Issue]:
        out: List[Issue] = []
        bike = _of(profile)

        def err(field: str, msg: str) -> None:
            out.append(issue("error", "profile", None, f"bike.{field}", msg))

        if bike.ftp is not None and not _whole(bike.ftp, FTP_MIN, FTP_MAX):
            err("ftp", _m("sport_bike.ftp_range", "FTP must be a whole number from {min} to {max} W", min=FTP_MIN,
                          max=FTP_MAX))
        own = bike.hr
        if own is not None:
            fine = True
            for name, v in (("max", own.max), ("lthr", own.lthr)):
                if v is not None and not _whole(v, HR_MIN, HR_MAX):
                    err(f"hr.{name}", _m("sport_bike.max_hr_range", "The bike's max HR must be a whole number from {min} to "
                                         "{max} bpm", min=HR_MIN, max=HR_MAX) if name == "max" else
                        _m("sport_bike.lthr_range", "The bike's LTHR must be a whole number from {min} to {max} bpm",
                           min=HR_MIN, max=HR_MAX))
                    fine = False
            hr = heart_rates(profile)
            if (fine and (own.max is not None or own.lthr is not None) and _num(hr.max) and _num(hr.lthr)
                    and hr.lthr >= hr.max):
                err("hr.lthr" if own.lthr is not None else "hr.max", _m(
                    "sport_bike.lthr_below_max", "On the bike, the LTHR ({lthr}) must be below the max HR ({max})",
                    lthr=hr.lthr, max=hr.max))
        if bike.speed_kmh is not None and not (_num(bike.speed_kmh) and SPEED_MIN <= bike.speed_kmh <= SPEED_MAX
                                               and abs(bike.speed_kmh * 10 - round(bike.speed_kmh * 10)) < 1e-6):
            err("speed_kmh", _m("sport_bike.speed_range", "The average speed must be from {min} to {max} km/h, with at most "
                                "one decimal", min=SPEED_MIN, max=SPEED_MAX))
        if bike.zone_mode is not None and bike.zone_mode not in ZONE_MODES:
            err("zone_mode", _m("sport_bike.zone_mode_one_of", "The default zone mode must be one of {choices}",
                                choices=', '.join(ZONE_MODES)))
        return out
