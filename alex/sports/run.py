"""Running: the v1 ``SportModule`` (docs/architecture.md#the-parts, docs/data-model.md#zones-and-types; WP1).

Everything running-specific lives here: units and length text, zone resolution (HR and pace definitions, which
one is sent), Garmin encoding (sport type, step types, end conditions, targets with the pace fast end first),
set naming (pattern names, custom set auto names, the extras), speed kinds and the nested-repeat limit.
The formulas are the ones ``plan.py`` used before WP1; the golden tests in
``tests/golden/`` hold them to the byte.

No I/O (CONTRIBUTING.md#house-rules).
"""
from __future__ import annotations

import dataclasses
import datetime as dt
import re
from typing import Any, Dict, List, Optional, Sequence, Tuple

from alex.model import (Block, HrSpec, Issue, NormStep, NormTarget, PaceRef, PaceSpec, Profile, ProfileRun, RaceResult,
                        Set, Settings,
                        Zone, Tolerance, Workout, WorkoutTemplate, WorkoutType)
from alex.sports import garmin_steps, heart, run_paces
from alex.messages import msg as _m
from alex.sports.base import (Estimate, PatternChoice, ResolvedTarget, SportModule, Step, StepEnd, WorkoutContext,
                              in_block, issue, labelled, set_label, workout_label, zone_label)
from alex.sports.lengths import joined_lengths, length_parts
from alex.units import MI_KM, Units, or_metric, trim
from alex.util import fmt_mmss, parse_mmss

#: QoL-15 (D-W253): "mi" is a rep unit too ("2×1 mi"); a rep length keeps its own unit whatever settings.units says.
UNITS = ("m", "km", "mi", "min", "s")
SET_KINDS = ("Hill sprints", "Strides", "VO2max", "Tempo", "Hill repeats", "Race pace", "Race")
SPEED_KINDS = ("Strides", "Hill sprints")
STEP_TYPES = ("Warm-up", "Run", "Interval", "Recovery", "Rest", "Cool-down", "Progression")
END_KINDS = ("Distance", "Time", "Lap button", "Fill")
RECOVERY_PARAMS = {"% of rep": "recovery_pct", "Time": "recovery_time", "Distance": "recovery_km",
                   "Lap button": "recovery_lap_km"}
PROFILE_PACES = ("easy", "mp", "hmp", "lt", "10k", "5k", "3k", "vo2", "mile")
#: D-W170: the race paces, slowest to fastest; they must stay in this order. lt and vo2 aren't race distances: where
#: they fall depends on the runner (lt is about one-hour race pace), so each only gets wide bounds (slower, faster).
RACE_PACE_CHAIN = ("easy", "mp", "hmp", "10k", "5k", "3k", "mile")
PACE_BOUNDS = {"lt": ("mp", "5k"), "vo2": ("5k", "mile")}

#: Block step type -> Garmin (stepTypeKey, stepTypeId).
GARMIN_STEPS = {"Warm-up": ("warmup", 1), "Run": ("interval", 3), "Interval": ("interval", 3),
                "Recovery": ("recovery", 4), "Rest": ("rest", 5), "Cool-down": ("cooldown", 2),
                "Progression": ("interval", 3)}
GARMIN_SPORT = {"sportTypeId": 1, "sportTypeKey": "running", "displayOrder": 1}

#: No nested repeats: the watch accepts them, but the Garmin Connect web editor can't edit them. See DECISIONS.md D-W36.
MAX_REPEAT_DEPTH = 1

REMOVED_TEXT = {"Strides": " (no strides)", "Hill sprints": " (no hill sprints)"}

#: Validation limits (docs/data-model.md#zones-and-types; the workbook's Check columns for the pace range).
PACE_MIN, PACE_MAX = 150, 600                     # sane pace, s/km (2:30-10:00)
TOLERANCE_MAX_S, TOLERANCE_MAX_PCT = 60, 15       # each side of a pace tolerance
HR_PCT_MIN, HR_PCT_MAX = 30, 110                  # an HR definition's low / high %
HR_BASES = heart.BASES
VO2_REC_MIN, VO2_REC_MAX = 50, 90                 # the usual VO2max recovery % (a warning outside)
RECORD_PACE, RECORD_PACE_SHORT = 130, 90          # s/km, a little faster than any record from 1 km up, and under it
RACE_PACE_MAX = 1800                              # s/km, slower than a race someone walks
#: The workout a race day adds, by language.
RACE_NAMES = {"en": "Race run", "fr": "Course à pied (épreuve)"}
RACE_TIME = re.compile(r"(?:\d{1,2}:[0-5]\d|\d{1,3}):[0-5]\d")      # "48:00" or "3:29:30" (D-W16)


def fmt_dist(km: float, units: Optional[Units] = None) -> str:
    """A distance in step summaries: metric "400 m" below 1 km, else "6.0 km"; imperial (QoL-15, D-W252) "0.25 mi"
    below 1 mi (2 decimals), else "6.2 mi" (1 decimal), trailing zeros dropped."""
    if units is not None and units.imperial:
        mi = km / MI_KM
        return f"{trim(mi, 2 if round(mi, 2) < 1 else 1)} mi"
    return f"{round(km * 1000):d} m" if km < 1 else f"{km:.1f} km"


def pace_range_text(units: Optional[Units] = None) -> str:
    """The sane pace range of the validation messages, in the display unit: "2:30-10:00 /km" or "4:01-16:06 /mi"."""
    u = or_metric(units)
    return f"{u.pace(PACE_MIN)}-{u.pace(PACE_MAX)} {u.pace_unit}"


RIEGEL_EXP = 1.06


def race_seconds(text: str) -> Optional[int]:
    """"48:00" -> 2880, "1:45:10" -> 6310; None when unreadable."""
    parts = str(text or "").strip().split(":")
    try:
        nums = [int(x) for x in parts]
    except ValueError:
        return None
    if len(nums) not in (2, 3) or any(n < 0 for n in nums):
        return None
    sec = nums[-1] + 60 * nums[-2] + (3600 * nums[0] if len(nums) == 3 else 0)
    return sec or None


def race_possible(km: float, sec: float) -> bool:
    """Whether someone can have run ``km`` in ``sec``: not faster than any record, nor slower than 30:00/km. "3:45" typed
    for a marathon of 3 h 45 is 3 min 45 s: such a result is said (``validate_profile``) and never used."""
    return (RECORD_PACE if km >= 1 else RECORD_PACE_SHORT) <= sec / km <= RACE_PACE_MAX


def choose_race(race_results: Sequence[Dict[str, Any]]) -> Optional[Dict[str, Any]]:
    """The race the estimate is based on: the most recent dated one, else the last listed (readable ones only, and
    possible ones: ``race_possible``)."""
    ok = []
    for i, r in enumerate(race_results):
        sec = race_seconds(r.get("time"))
        km = float(r.get("distance_km") or 0)
        if sec and km > 0 and race_possible(km, sec):
            ok.append((str(r.get("date") or ""), i, {**r, "_sec": sec}))
    return max(ok, key=lambda x: (x[0], x[1]))[2] if ok else None


class RunSport(SportModule):
    key = "run"

    # ------------------------------------------------------------------ vocabulary
    def units(self) -> Tuple[str, ...]:
        return UNITS

    def set_kinds(self) -> Tuple[str, ...]:
        return SET_KINDS

    def speed_kinds(self) -> Tuple[str, ...]:
        return SPEED_KINDS

    def step_types(self) -> Tuple[str, ...]:
        return STEP_TYPES

    def end_kinds(self) -> Tuple[str, ...]:
        return END_KINDS

    def recovery_params(self) -> Dict[str, str]:
        return dict(RECOVERY_PARAMS)

    def closing_step_type(self) -> str:
        return "Cool-down"

    def new_workout_default(self) -> WorkoutTemplate:
        """One Run step that fills the distance, the halfway split on (D-W160), the global fill minimum, the most used
        type: what the builder's *New workout* has always started from."""
        return WorkoutTemplate(type=None, name_pattern="{extras} · {dist}", description="", fill_min_km=None, halfway=True,
                               blocks=[Block(id="b1", kind="step", type="Run", ends="Fill", share=1)])

    def race_workout(self, metres: float, open_water: bool, lang: str, profile: Profile) -> Optional[Workout]:
        """Without a target: an athlete's zones are their own, and the type's default one is an easy one."""
        name = RACE_NAMES.get(lang, RACE_NAMES["en"])
        return Workout(name=name, sport=self.key, type="race", name_pattern=name + "{extras} · {dist}",
                       blocks=[Block(id="b1", kind="step", type="Run", ends="Fill", share=1, target="none")])

    def joined_name(self, name: str) -> str:
        """As the pattern gives it, an empty part included: plan.py's names, which the watch already has."""
        return name

    def estimate_formula(self) -> str:
        return "Riegel: T2 = T1 x (D2/D1)^1.06; easy = marathon pace x 1.20; lt = pace of one hour; vo2 = 3 km pace"

    def target_kinds(self) -> Tuple[str, ...]:
        return ("Pace", "HR", "None")

    def zone_modes(self) -> Tuple[str, ...]:
        return ("hr", "pace")

    def profile_pace_keys(self) -> Tuple[str, ...]:
        return PROFILE_PACES

    def change_keys(self) -> Tuple[str, ...]:
        return ("run.paces",)

    # ------------------------------------------------------------------ lengths and text
    def length_text(self, length: float, unit: str, thousands: bool = False) -> str:
        return "".join(length_parts(length, unit, thousands))

    def rep_end(self, length: float, unit: str) -> StepEnd:
        if unit == "m":
            return StepEnd("distance", km=length / 1000)
        if unit == "km":
            return StepEnd("distance", km=length)
        if unit == "mi":
            return StepEnd("distance", km=length * MI_KM)
        if unit == "min":
            return StepEnd("time", sec=length * 60)
        if unit == "s":
            return StepEnd("time", sec=length)
        raise ValueError(_m("sport_run.unit_one_of", "Unit must be one of {choices}", choices=', '.join(UNITS)))

    def pace_text(self, sec_per_km: float, units: Optional[Units] = None) -> str:
        return or_metric(units).pace(sec_per_km) if units is not None else fmt_mmss(sec_per_km)

    def distance_text(self, km: float, units: Optional[Units] = None) -> str:
        return fmt_dist(km, units)

    def duration_text(self, sec: float) -> str:
        return fmt_mmss(sec)

    def lap_text(self) -> str:
        return "until lap"

    def between_sets_note(self) -> str:
        return "Easy jog between sets"

    def progression_stage_note(self, i: int, n: int, centre: float, units: Optional[Units] = None) -> str:
        if units is not None and units.imperial:
            return f"Progression stage {i + 1}/{n}: {units.pace_text(centre)}"
        return f"Progression stage {i + 1}/{n}: {fmt_mmss(centre)}/km"

    def progression_summary(self, km: float, n: int, first_centre: float, last_centre: float,
                            units: Optional[Units] = None) -> str:
        if units is not None and units.imperial:
            return (f"Progression {fmt_dist(km, units)}: {n} × {units.dist(km / n)}, "
                    f"{units.pace(first_centre)} → {units.pace(last_centre)}")
        return f"Progression {fmt_dist(km)}: {n} × {km / n:.1f} km, {fmt_mmss(first_centre)} → {fmt_mmss(last_centre)}"

    def ics_category(self) -> str:
        return "Running"

    def activity_noun(self) -> str:
        return "run"

    def can_be_leg(self) -> bool:
        return True

    def halfway_split(self) -> bool:
        return True

    # ------------------------------------------------------------------ zones
    def sent_mode(self, zone: Zone, profile: Profile) -> Tuple[Optional[str], str]:
        have = {"hr": zone.hr is not None, "pace": zone.pace is not None}
        if zone.mode:
            mode, why = zone.mode, "zone"
        else:
            mode, why = (profile.run.zone_mode or "pace"), "profile"
        if have.get(mode):
            return mode, why
        other = "pace" if mode == "hr" else "hr"
        if have.get(other):
            return other, "only_definition"
        return None, "none"

    def _profile_pace(self, key: str, profile: Profile) -> float:
        v = profile.run.paces.get(key)
        if v is None:
            raise ValueError(_m("sport_run.no_profile_pace", "the profile has no '{key}' pace", key=key))
        return parse_mmss(v)

    def _assumed(self, zone: Zone, profile: Profile, settings: Settings) -> Optional[float]:
        if zone.pace is not None:
            return self._centre(zone.pace, profile)
        a = zone.assumed_pace
        if a is None or a == "":
            return None
        if isinstance(a, PaceRef):
            return self._profile_pace(a.from_profile, profile) + (a.offset_s or 0)
        if isinstance(a, dict):
            return self._profile_pace(a["from_profile"], profile) + (a.get("offset_s") or 0)
        return parse_mmss(a)

    def _centre(self, spec: PaceSpec, profile: Profile) -> float:
        c = spec.centre
        if c.from_profile:
            base = self._profile_pace(c.from_profile, profile)
            return base + c.offset_s if c.offset_s else base
        if c.pct_of:
            return self._profile_pace(c.pct_of, profile) * c.pct / 100
        if c.pace:
            return parse_mmss(c.pace)
        raise ValueError(_m("sport_run.pace_needs_centre", "a pace definition needs a centre"))

    @staticmethod
    def _side(tol: Optional[Tolerance], centre: float, settings: Settings) -> float:
        tol = tol or settings.default_pace_tolerance
        if tol.s is not None:
            return tol.s
        if tol.pct is not None:
            return centre * tol.pct / 100
        return 0

    def _resolve_pace(self, zone: Zone, profile: Profile, settings: Settings) -> ResolvedTarget:
        if zone.pace is None:
            raise ValueError(_m("sport_run.zone_no_pace", "zone '{name}' has no pace definition", name=str(zone.name)))
        c = self._centre(zone.pace, profile)
        f = self._side(zone.pace.faster, c, settings)
        s = self._side(zone.pace.slower, c, settings)
        return ResolvedTarget(key=zone.key, kind="Pace", low=c - f, high=c + s, centre=c, faster=f, slower=s,
                              assumed_sec_per_km=c)

    def _bpm(self, pct: float, basis: str, profile: Profile, name: str) -> int:
        if basis not in HR_BASES:
            raise ValueError(_m("sport_run.zone_unknown_hr_basis", "zone '{name}': unknown HR basis '{basis}'",
                                name=str(name), basis=str(basis)))
        if not heart.usable(basis, profile.hr):
            if basis == "max":
                raise ValueError(_m("sport_run.zone_needs_max_hr", "zone '{name}' needs the profile's max HR", name=str(name)))
            if basis == "hrr":
                raise ValueError(_m("sport_run.zone_needs_max_rest_hr", "zone '{name}' needs the profile's max and rest HR",
                                    name=str(name)))
            raise ValueError(_m("sport_run.zone_needs_lthr", "zone '{name}' needs the profile's LTHR", name=str(name)))
        return heart.bpm(pct, basis, profile.hr)

    def _resolve_hr(self, zone: Zone, profile: Profile, settings: Settings) -> ResolvedTarget:
        spec: HrSpec = zone.hr
        high = self._bpm(spec.high_pct, spec.basis, profile, zone.name)
        cap = spec.low_pct is None
        low = settings.hr_cap_floor_bpm if cap else self._bpm(spec.low_pct, spec.basis, profile, zone.name)
        return ResolvedTarget(key=zone.key, kind="HR", low=low, high=high, is_cap=cap,
                              assumed_sec_per_km=self._assumed(zone, profile, settings))

    def resolve_definitions(self, zone: Zone, profile: Profile, settings: Settings) -> Dict[str, ResolvedTarget]:
        out = {}
        if zone.hr is not None:
            out["hr"] = self._resolve_hr(zone, profile, settings)
        if zone.pace is not None:
            out["pace"] = self._resolve_pace(zone, profile, settings)
        return out

    def resolve_zone(self, zone: Zone, profile: Profile, settings: Settings) -> ResolvedTarget:
        mode, why = self.sent_mode(zone, profile)
        if mode == "hr":
            rt = self._resolve_hr(zone, profile, settings)
        elif mode == "pace":
            rt = self._resolve_pace(zone, profile, settings)
        else:
            return ResolvedTarget(key=zone.key, kind="None",
                                  assumed_sec_per_km=self._assumed(zone, profile, settings), mode_from="none")
        return dataclasses.replace(rt, mode_from=why)

    def progression_definition(self, zone: Zone, profile: Profile, settings: Settings) -> ResolvedTarget:
        return self._resolve_pace(zone, profile, settings)

    def assumed_pace(self, target: Optional[ResolvedTarget], settings: Settings) -> float:
        """sec/km used to estimate km for timed steps and seconds for the others and for % recoveries: the target's
        assumed pace, or settings.default_pace when there is no target or it has none."""
        if target is not None and target.assumed_sec_per_km:
            return target.assumed_sec_per_km
        return parse_mmss(settings.default_pace)

    def interpolate_targets(self, start: ResolvedTarget, end: ResolvedTarget, i: int, n: int) -> ResolvedTarget:
        c = start.centre + (end.centre - start.centre) * i / n
        f = start.faster + (end.faster - start.faster) * i / n
        s = start.slower + (end.slower - start.slower) * i / n
        return ResolvedTarget(key=start.key, kind="Pace", low=c - f, high=c + s, centre=c, faster=f, slower=s,
                              assumed_sec_per_km=c, mode_from="profile")

    def target_text(self, target: Optional[ResolvedTarget], units: Optional[Units] = None) -> str:
        if target is None or target.kind == "None":
            return ""
        if target.kind == "HR":
            return f"HR ≤{target.high:.0f}" if target.is_cap else f"HR {target.low:.0f}-{target.high:.0f}"
        if units is not None and units.imperial:
            return f"@ {units.pace(target.low)}-{units.pace(target.high)}{units.pace_unit}"
        return f"@ {fmt_mmss(target.low)}-{fmt_mmss(target.high)}/km"

    # ------------------------------------------------------------------ naming
    def pattern_name(self, set_: Set, choice: PatternChoice, pattern_default_pct: Optional[float],
                     zones: Dict[str, Zone]) -> str:
        nsets, reps, length, unit, pct = choice.sets, choice.reps, choice.length, choice.unit, choice.recovery_pct
        num, ut = length_parts(length, unit)
        kind = set_.kind
        seg = set_.segments[0]
        if kind == "Race":
            kmv = length if unit == "km" else length / 1000 if unit == "m" else None
            if unit == "mi":       # QoL-15: 13.1 mi = 21.08 km and 26.2 mi = 42.16 km keep their race names; others "10 mi"
                miv = round(length * MI_KM, 1)
                core = "half marathon" if miv == 21.1 else "marathon" if miv == 42.2 else num + ut
            else:
                core = (num + ut if kmv is None else "half marathon" if round(kmv, 1) == 21.1
                        else "marathon" if round(kmv, 1) == 42.2 else f"{kmv:g}K")
        elif kind in SPEED_KINDS:      # named like the custom sets: "6 strides", "6×10s hills"
            setsp = f"{nsets}×" if nsets > 1 else ""
            if kind == "Strides":
                is100 = (unit == "m" and length == 100) or (unit == "km" and length == 0.1)
                core = setsp + (f"{reps} strides" if is100 else f"{reps}×{num}{ut} strides")
            else:
                core = setsp + f"{reps}×{num}{ut} hills"
        else:
            core = (f"{nsets}×" if nsets > 1 else "") + (f"{reps}×" if reps > 1 else "") + num + ut
        if kind == "Race pace":
            t = zones.get(seg.target) if seg.target else None
            core += " @ " + (t.name.strip() if t else "")
        rec_by = seg.recovery.by if seg.recovery else ""
        if rec_by == "% of rep" and nsets * reps > 1 and pct != (pattern_default_pct or 0):
            core += f" ({pct:g}% rec)"
        return core

    def set_auto_name(self, set_: Set, zones: Optional[Dict[str, Zone]] = None) -> str:
        """The workbook's Sets "Auto name" formula, segment by segment."""
        segs = set_.segments
        nsets = max(1, set_.sets or 1)
        setsp = f"{nsets}×" if nsets > 1 else ""
        joined_all = joined_lengths(segs)
        first = segs[0]
        reps0 = int(first.reps or 0)
        num0, ut0 = length_parts(float(first.length), first.unit)
        if len(segs) == 1:
            base = setsp + (f"{reps0}×" if reps0 > 1 else "") + num0 + ut0
        else:
            base = joined_all if not setsp else setsp + "(" + joined_all + ")"
        if set_.kind == "Strides":
            is100 = (first.unit == "m" and float(first.length) == 100) or (first.unit == "km" and float(first.length) == 0.1)
            if len(segs) == 1:
                return setsp + (f"{reps0} strides" if is100 else f"{reps0}×{num0}{ut0} strides")
            return setsp + joined_all + " strides"
        if set_.kind == "Hill sprints":
            return setsp + (f"{reps0}×{num0}{ut0}" if len(segs) == 1 else joined_all) + " hills"
        if set_.kind == "Race pace":
            t = (zones or {}).get(first.target) if first.target else None
            return base + " @ " + (t.name if t else "")
        return base

    def pattern_choice_warnings(self, set_: Set, choice: PatternChoice) -> List[str]:
        pct = choice.recovery_pct
        if set_.kind == "VO2max" and pct is not None and not 50 <= pct <= 90:
            return [_m("sport_run.vo2_recovery_usual", "VO2 recovery {pct}% is outside the usual 50-90%", pct=pct)]
        return []

    def extras_added_text(self, set_name: str) -> str:
        return " + " + set_name

    def extras_removed_text(self, set_kind: str) -> str:
        return REMOVED_TEXT.get(set_kind, f" (no {set_kind.lower()})")

    def edited_text(self) -> str:
        return " (edited)"

    def wu_cd_text(self, steps: Sequence[Tuple[str, float]], units: Optional[Units] = None) -> str:
        short = {"Warm-up": "WU", "Cool-down": "CD"}
        if units is not None and units.imperial:
            return " · ".join(f"{short[t]} {units.dist(km)}" for t, km in steps if t in short and km)
        return " · ".join(f"{short[t]} {round(km, 1):g} km" for t, km in steps if t in short and km)

    # -------------------------------------------------------------- completed activities (QoL-18, planned-vs-done.md)
    def garmin_activity_types(self) -> Tuple[str, ...]:
        # planned-vs-done.md#matching: any type key containing "running" (running, treadmill_running, trail_running,
        # track_running, indoor_running, street_running), and Garmin's virtual run, whose key is "virtual_run"
        return ("running", "virtual_run")

    # ------------------------------------------------------------------ Garmin encoding
    def garmin_sport_type(self) -> Dict[str, Any]:
        return dict(GARMIN_SPORT)

    def garmin_step_type(self, step_type: str) -> Dict[str, Any]:
        try:
            key, sid = GARMIN_STEPS[step_type]
        except KeyError:
            raise ValueError(_m("sport_run.step_type_one_of", "Step type must be one of {choices}",
                                choices=', '.join(STEP_TYPES)))
        return {"stepTypeId": sid, "stepTypeKey": key, "displayOrder": sid}

    def skips_a_last_rep(self) -> bool:
        return True

    def max_repeat_depth(self) -> int:
        return MAX_REPEAT_DEPTH

    def step_type_from_norm(self, step_type: str) -> str:
        return {"warmup": "Warm-up", "cooldown": "Cool-down", "interval": "Interval", "recovery": "Recovery",
                "rest": "Rest"}.get(step_type, "Run")

    def garmin_target(self, target: Optional[ResolvedTarget]) -> Dict[str, Any]:
        if target is None or target.kind != "Pace":
            return super().garmin_target(target)
        # Garmin wants the FAST end first (higher m/s in value one), despite python-garminconnect's docstring.
        # Sending slow first shows the range backwards in Garmin Connect until the workout is edited there.
        return {"targetType": {"workoutTargetTypeId": 6, "workoutTargetTypeKey": "pace.zone", "displayOrder": 6},
                "targetValueOne": round(1000 / target.low, 4), "targetValueTwo": round(1000 / target.high, 4)}

    def normalise_garmin_steps(self, payload: Dict[str, Any]) -> List[NormStep]:
        def target(st: Dict[str, Any]) -> NormTarget:
            key = (st.get("targetType") or {}).get("workoutTargetTypeKey") or "no.target"
            one, two = st.get("targetValueOne"), st.get("targetValueTwo")
            if key == "pace.zone" and one and two:
                a, b = sorted((round(1000 / one), round(1000 / two)))
                return NormTarget(type="pace", low=a, high=b)
            if key == "heart.rate.zone" and one is not None and two is not None:
                a, b = sorted((round(one), round(two)))
                return NormTarget(type="hr", low=a, high=b)
            return NormTarget(type="none")

        def step(st: Dict[str, Any]) -> NormStep:
            stype = garmin_steps.step_type(st)
            ckey = (st.get("endCondition") or {}).get("conditionTypeKey")
            val = st.get("endConditionValue")
            if ckey == "distance":
                end, value = "distance", round(val or 0)
            elif ckey == "time":
                end, value = "time", round(val or 0)
            elif ckey == "lap.button":
                end, value = "lap", None
            else:
                end, value = "open", None
            return NormStep(kind="step", step_type=stype, end=end, end_value=value, target=target(st),
                            note=st.get("description") or None)

        def repeat(st: Dict[str, Any], steps: List[NormStep]) -> NormStep:
            return NormStep(kind="repeat", count=int(st.get("numberOfIterations") or 0),
                            skip_last=bool(st.get("skipLastRestStep")), steps=steps)
        return garmin_steps.walk(payload, step, repeat)

    # ------------------------------------------------------------------ estimates and profile
    def estimate(self, step: Step, target: Optional[ResolvedTarget], profile: Profile, settings: Settings) -> Estimate:
        """A step's seconds and km at its zone's assumed pace (sec/km), or the default pace."""
        pace = self.assumed_pace(target, settings)
        if step.end == "time":
            return Estimate(sec=step.sec, km=step.sec / pace)
        km = (step.km if step.end == "distance" else step.lap_km) or 0.0
        return Estimate(sec=km * pace, km=km)

    def best_race(self, race_results: Sequence[Dict[str, Any]]) -> Optional[Dict[str, Any]]:
        return choose_race(race_results)

    def race_results(self, profile: Profile) -> List[RaceResult]:
        return profile.run.race_results

    def sample_profile(self) -> Profile:
        """Every pace from a 50:00 10K (Riegel)."""
        out = super().sample_profile()
        out.run = ProfileRun(paces=dict(self.estimate_profile([{"distance_km": 10, "time": "50:00"}])),
                             race_results=[RaceResult(distance_km=10, time="50:00")])
        return out

    def estimate_profile(self, race_results: Sequence[Dict[str, Any]]) -> Dict[str, str]:
        """Suggested paces from the most recent race (the last one listed when none has a date). Riegel (1977):
        T2 = T1 x (D2 / D1)^1.06. mile, 3k, 5k, 10k, hmp and mp are the predicted paces over those distances; lt is the
        pace of the distance run in one hour; vo2 is the 3 km pace; easy is the marathon pace x 1.20. Whole seconds
        (``run_paces.riegel_values``, the comparison's Riegel column)."""
        best = choose_race(race_results)
        if best is None:
            return {}
        vals = run_paces.riegel_values(float(best["distance_km"]), float(best["_sec"]))   # also 10k, 3k, mile (D-W170)
        return {k: v["value"] for k, v in vals.items()}

    def pace_methods(self, race_results: Sequence[Dict[str, Any]], garmin: Optional[Dict[str, Any]]) -> List[Dict[str, Any]]:
        """WP6b (D-W167): Garmin, Riegel, Daniels from the race, Daniels from Garmin's VO2max (alex/sports/run_paces.py)."""
        return run_paces.pace_methods(choose_race(race_results), garmin)

    def fitness_tools(self) -> Any:
        """The max HR log and race-time predictor (docs/planned-vs-done.md#fitness-tools,
        ``alex/sports/run_fitness.py``)."""
        from alex.sports import run_fitness
        return run_fitness

    #: The messages of a missing profile value (``_profile_pace``, ``validate_zone``): what an import treats as a gap.
    #: A missing pace is a gap only for a known pace key: any other key is a typo in the file (WP16 3a), not a gap.
    _PROFILE_GAP = re.compile(r"the profile has no '([^']+)' pace|profile has no LTHR|profile has no max HR|"
                              r"profile lacks max or rest HR")

    def profile_gap(self, issue: Issue) -> bool:
        m = self._PROFILE_GAP.search(issue.message or "")
        return bool(m) and (m.group(1) is None or m.group(1) in PROFILE_PACES)

    # ------------------------------------------------------------------ validation extras (WP3)
    def validate_set(self, set_: Set, zones: Dict[str, Zone]) -> List[Issue]:
        out: List[Issue] = []
        label = set_label(set_.name or set_.id)
        if set_.kind not in SET_KINDS:
            out.append(issue("error", "set", set_.id, "kind", labelled(label, _m(
                "sport_run.kind_one_of", "Kind must be one of {choices}", choices=', '.join(SET_KINDS)))))
        for i, seg in enumerate(set_.segments):
            if seg.unit not in UNITS:
                out.append(issue("error", "set", set_.id, f"segments.{i}.unit", labelled(label, _m(
                    "sport_run.unit_one_of", "Unit must be one of {choices}", choices=', '.join(UNITS)))))
            r = seg.recovery
            if (set_.kind == "VO2max" and r is not None and r.by == "% of rep" and isinstance(r.pct, (int, float))
                    and not VO2_REC_MIN <= r.pct <= VO2_REC_MAX):
                out.append(issue("warning", "set", set_.id, f"segments.{i}.recovery.pct", labelled(label, _m(
                    "sport_run.vo2_recovery_range", "VO2 recovery {pct}% is outside the usual {low}-{high}%",
                    pct=r.pct, low=VO2_REC_MIN, high=VO2_REC_MAX))))
        return out

    def validate_workout(self, workout: Workout, blocks: Sequence[Block], context: WorkoutContext) -> List[Issue]:
        out: List[Issue] = []
        types, zones = context.types, context.zones
        label = workout_label(workout.name or workout.id)
        wtype = types.get(workout.type)
        default_zone = wtype.default_zone if wtype else None
        max_depth = self.max_repeat_depth()

        def add(b: Block, field: Optional[str], msg: str) -> None:
            out.append(issue("error", "workout", workout.id, f"blocks.{b.id}" + (f".{field}" if field else ""),
                             labelled(label, in_block(b.id, msg))))

        def zone_problem(b: Block, key: Optional[str], what: str) -> None:
            if not key or key == "none":
                add(b, "target" if what == "start" else "progress_to",
                    _m("sport_run.progression_zone_missing", "a Progression step needs two zones with a pace definition "
                       "(its zone is missing)") if what == "start" else
                    _m("sport_run.progression_to_missing", "a Progression step needs two zones with a pace definition "
                       "(its Progress to zone is missing)"))
            elif key in zones and zones[key].pace is None:
                add(b, "target" if what == "start" else "progress_to",
                    _m("sport_run.progression_zone_no_pace", "a Progression step needs two zones with a pace definition: "
                       "zone '{name}' has none", name=str(zones[key].name)))

        def walk(bl: Sequence[Block], level: int) -> None:
            for b in bl:
                if b.kind == "repeat":
                    if level + 1 > max_depth:
                        add(b, None, _m("sport_run.repeats_too_deep", "repeats nest {depth} deep (a repeat or a set inside "
                                        "a repeat); at most {max} allowed", depth=level + 1, max=max_depth))
                    walk(b.blocks or [], level + 1)
                elif b.kind == "set":
                    if level + 1 > max_depth:
                        add(b, None, _m("sport_run.set_in_repeat_too_deep", "a set inside a repeat adds another repeat "
                                        "level; at most {max} allowed", max=max_depth))
                elif b.kind == "step":
                    if b.type not in STEP_TYPES:
                        add(b, "type", _m("sport_run.step_type_one_of", "Step type must be one of {choices}",
                                          choices=', '.join(STEP_TYPES)))
                    if b.type == "Progression":
                        if b.ends != "Fill":
                            add(b, "ends", _m("sport_run.progression_ends_fill", "a Progression step must end by Fill"))
                        zone_problem(b, b.target if b.target is not None else default_zone, "start")
                        zone_problem(b, b.progress_to, "end")
                    elif b.progress_to:
                        add(b, "progress_to", _m("sport_run.progress_to_only_progression",
                                                 "Progress to only applies to a Progression step"))
        walk(blocks, 0)
        return out

    def validate_zone(self, zone: Zone, resolved: Dict[str, ResolvedTarget], profile: Profile,
                      units: Optional[Units] = None) -> List[Issue]:
        out: List[Issue] = []
        u = or_metric(units)
        key = zone.key
        label = zone_label(zone.name or key)
        paces = profile.run.paces or {}

        def err(field: str, msg: str) -> None:
            out.append(issue("error", "zone", key, field, labelled(label, msg)))

        def known(pace_key: str, field: str) -> bool:
            if pace_key in paces:
                return True
            err(field, _m("sport_run.no_profile_pace", "the profile has no '{key}' pace", key=str(pace_key)))
            return False

        # which definition is sent
        if zone.mode is not None:
            if zone.mode not in self.zone_modes():
                err("mode", _m("sport_run.mode_one_of", "mode must be one of {choices}",
                               choices=', '.join(self.zone_modes())))
            elif zone.mode == "hr" and zone.hr is None:
                err("mode", _m("sport_run.mode_hr_no_definition", "is set to send HR but has no hr definition"))
            elif zone.mode == "pace" and zone.pace is None:
                err("mode", _m("sport_run.mode_pace_no_definition", "is set to send pace but has no pace definition"))
        # pace definition
        if zone.pace is not None:
            spec, c = zone.pace, zone.pace.centre
            ok = True
            given = [n for n in ("from_profile", "pct_of", "pace") if getattr(c, n) not in (None, "")]
            if len(given) != 1:
                err("pace.centre", _m("sport_run.pace_one_centre", "a pace definition needs exactly one centre: a "
                                      "profile pace, a % of a profile pace, or an absolute pace"))
                ok = False
            elif given[0] == "from_profile":
                ok = known(c.from_profile, "pace.centre.from_profile")
            elif given[0] == "pct_of":
                ok = known(c.pct_of, "pace.centre.pct_of")
                if not isinstance(c.pct, (int, float)) or not c.pct > 0:
                    err("pace.centre.pct", _m("sport_run.pace_pct_above_zero", "a % of a pace must be above 0"))
                    ok = False
            else:
                try:
                    parse_mmss(c.pace)
                except ValueError:
                    err("pace.centre.pace", _m("sport_run.pace_mmss", "the pace must be m:ss, got {value}",
                                               value=repr(c.pace)))
                    ok = False
            for side in ("faster", "slower"):
                tol: Optional[Tolerance] = getattr(spec, side)
                if tol is None:
                    continue                                   # the settings' default tolerance
                f = f"pace.{side}"
                if (tol.s is None) == (tol.pct is None):
                    err(f, _m("sport_run.tolerance_seconds_or_pct_faster", "the faster tolerance needs seconds or a "
                              "%, not both and not neither") if side == "faster" else
                        _m("sport_run.tolerance_seconds_or_pct_slower", "the slower tolerance needs seconds or a %, not "
                           "both and not neither"))
                    ok = False
                    continue
                unit, v, top = ("s", tol.s, TOLERANCE_MAX_S) if tol.s is not None else ("pct", tol.pct, TOLERANCE_MAX_PCT)
                if unit == "s" and u.imperial and isinstance(v, (int, float)):     # stored per km, shown per mile
                    shown = f"{trim(u.per_dist(v), 0)} s{u.pace_unit}"
                else:
                    shown = f"{v:g} s" if unit == "s" else f"{v:g}%"
                if not isinstance(v, (int, float)) or v < 0:
                    err(f"{f}.{unit}", _m("sport_run.tolerance_negative_faster", "the faster tolerance can't be "
                                          "negative") if side == "faster" else
                        _m("sport_run.tolerance_negative_slower", "the slower tolerance can't be negative"))
                    ok = False
                elif v > top:
                    limit = (f"{trim(u.per_dist(top), 0)} s{u.pace_unit}" if unit == "s" and u.imperial
                             else f"{top:g}{' s' if unit == 's' else '%'}")
                    err(f"{f}.{unit}", _m("sport_run.tolerance_above_limit_faster", "the faster tolerance {shown} is "
                                          "above the limit of {limit}", shown=shown, limit=limit) if side == "faster"
                        else _m("sport_run.tolerance_above_limit_slower", "the slower tolerance {shown} is above the "
                                "limit of {limit}", shown=shown, limit=limit))
                    ok = False
            rp = resolved.get("pace")
            if ok and rp is not None:
                if not (PACE_MIN <= rp.low and rp.high <= PACE_MAX):
                    err("pace", _m("sport_run.pace_outside", "pace {low}-{high} is outside {range}", low=u.pace(rp.low),
                                   high=u.pace(rp.high), range=pace_range_text(u)))
                elif rp.high - rp.low <= 0:
                    err("pace", _m("sport_run.pace_no_width", "the pace range has no width (both tolerances are 0)"))
        # HR definition
        if zone.hr is not None:
            h, hp = zone.hr, profile.hr
            ok = True
            if h.basis not in HR_BASES:
                err("hr.basis", _m("sport_run.hr_basis_one_of", "the HR basis must be one of {choices}",
                                   choices=', '.join(HR_BASES)))
                ok = False
            for fld, v in (("low_pct", h.low_pct), ("high_pct", h.high_pct)):
                if v is None:
                    if fld == "high_pct":
                        err("hr.high_pct", _m("sport_run.hr_needs_high", "an HR definition needs a high %"))
                        ok = False
                    continue                                   # no low = a cap
                if not isinstance(v, (int, float)) or not HR_PCT_MIN <= v <= HR_PCT_MAX:
                    side = fld.split('_')[0]
                    if isinstance(v, (int, float)):
                        err(f"hr.{fld}", _m("sport_run.hr_pct_between_low", "HR low % {value} must be between "
                                            "{min}% and {max}%", value=v, min=HR_PCT_MIN, max=HR_PCT_MAX)
                            if side == "low" else
                            _m("sport_run.hr_pct_between_high", "HR high % {value} must be between {min}% and {max}%",
                               value=v, min=HR_PCT_MIN, max=HR_PCT_MAX))
                    else:
                        err(f"hr.{fld}", _m("sport_run.hr_pct_number_low", "HR low % must be a number") if side == "low"
                            else _m("sport_run.hr_pct_number_high", "HR high % must be a number"))
                    ok = False
            if (isinstance(h.low_pct, (int, float)) and isinstance(h.high_pct, (int, float))
                    and h.low_pct >= h.high_pct):
                err("hr.low_pct", _m("sport_run.hr_low_below_high_pct", "HR low % ({low}) must be below the high % "
                                     "({high})", low=h.low_pct, high=h.high_pct))
                ok = False
            if h.basis == "lthr" and hp.lthr is None:
                err("hr.basis", _m("sport_run.hr_basis_no_lthr", "uses % of LTHR but the profile has no LTHR"))
            elif h.basis == "max" and hp.max is None:
                err("hr.basis", _m("sport_run.hr_basis_no_max", "uses % of max HR but the profile has no max HR"))
            elif h.basis == "hrr" and (hp.max is None or hp.rest is None):
                err("hr.basis", _m("sport_run.hr_basis_no_reserve", "uses % of HR reserve but the profile lacks max or "
                                   "rest HR"))
            rh = resolved.get("hr")
            if ok and rh is not None:
                if rh.low >= rh.high:
                    err("hr", _m("sport_run.hr_low_below_high", "HR Low ({low}) must be below High ({high})",
                                 low=rh.low, high=rh.high))
                elif hp.max is not None and rh.high > hp.max:
                    err("hr.high_pct", _m("sport_run.hr_high_above_max", "HR High ({high}) is above Max HR ({max})",
                                          high=rh.high, max=str(hp.max)))
        # assumed pace (only used without a pace definition)
        a = zone.assumed_pace
        if zone.pace is None and a not in (None, ""):
            sec: Optional[float] = None
            if isinstance(a, PaceRef):
                if known(a.from_profile, "assumed_pace.from_profile"):
                    try:
                        sec = parse_mmss(paces[a.from_profile]) + (a.offset_s or 0)
                    except (ValueError, TypeError):
                        pass                                   # reported by validate_profile
            elif isinstance(a, str):
                try:
                    sec = parse_mmss(a)
                except ValueError:
                    err("assumed_pace", _m("sport_run.assumed_pace_mmss", "the assumed pace must be m:ss, got {value}",
                                           value=repr(a)))
            if sec is not None and not PACE_MIN <= sec <= PACE_MAX:
                err("assumed_pace", _m("sport_run.assumed_pace_outside", "assumed pace outside {range}",
                                       range=pace_range_text(u)))
        return out

    def validate_profile(self, profile: Profile, units: Optional[Units] = None) -> List[Issue]:
        out: List[Issue] = []
        u = or_metric(units)

        def add(severity: str, field: str, msg: str) -> None:
            out.append(issue(severity, "profile", None, field, msg))

        run = profile.run
        secs: Dict[str, int] = {}
        for k, v in (run.paces or {}).items():
            try:
                s = parse_mmss(v)
            except ValueError:
                s = None
            if s is None:
                add("error", f"run.paces.{k}", _m("sport_run.profile_pace_mmss", "Pace '{key}' must be m:ss, got {value}",
                                                  key=str(k), value=repr(v)))
            elif not PACE_MIN <= s <= PACE_MAX:
                add("error", f"run.paces.{k}", _m("sport_run.profile_pace_outside", "Pace '{key}' ({pace}) is outside "
                                                  "{range}", key=str(k), pace=str(u.pace(s) if u.imperial else v),
                                                  range=pace_range_text(u)))
            else:
                secs[k] = s
        present = [(k, secs[k]) for k in RACE_PACE_CHAIN if k in secs]
        for (a, sa), (b, sb) in zip(present, present[1:]):
            if sb > sa:                                        # slowest to fastest: a later pace can't be slower
                add("warning", f"run.paces.{b}", _m("sport_run.race_pace_order", "Pace '{key}' ({pace}) is slower than "
                                                    "'{other}' ({other_pace}); expected {chain}, slowest to fastest",
                                                    key=b, pace=u.pace(sb), other=a, other_pace=u.pace(sa),
                                                    chain=' → '.join(RACE_PACE_CHAIN)))
        for k, (slow, fast) in PACE_BOUNDS.items():            # D-W170: lt and vo2 between two race paces
            if k not in secs:
                continue
            if slow in secs and secs[k] > secs[slow]:
                add("warning", f"run.paces.{k}", _m("sport_run.pace_slower_than", "Pace '{key}' ({pace}) is slower than "
                                                    "'{slow}' ({slow_pace}); expected between '{slow}' and '{fast}'",
                                                    key=k, pace=u.pace(secs[k]), slow=slow,
                                                    slow_pace=u.pace(secs[slow]), fast=fast))
            if fast in secs and secs[k] < secs[fast]:
                add("warning", f"run.paces.{k}", _m("sport_run.pace_faster_than", "Pace '{key}' ({pace}) is faster than "
                                                    "'{fast}' ({fast_pace}); expected between '{slow}' and '{fast}'",
                                                    key=k, pace=u.pace(secs[k]), fast=fast,
                                                    fast_pace=u.pace(secs[fast]), slow=slow))
        for i, rr in enumerate(run.race_results or []):
            f = f"run.race_results.{i}"
            if not RACE_TIME.fullmatch(str(rr.time or "")):
                add("error", f"{f}.time", _m("sport_run.race_time", "Race result time must be mm:ss or h:mm:ss, got "
                                             "{value}", value=repr(rr.time)))
            if not isinstance(rr.distance_km, (int, float)) or not rr.distance_km > 0:
                add("error", f"{f}.distance_km", _m("sport_run.race_distance", "Race result distance must be above 0 km"))
            elif RACE_TIME.fullmatch(str(rr.time or "")) and race_seconds(rr.time):
                pace = race_seconds(rr.time) / rr.distance_km
                if not race_possible(rr.distance_km, race_seconds(rr.time)):
                    add("warning", f"{f}.time", _m("sport_run.race_impossible", "{dist} in {time} can't be right "
                                                   "({pace}), so the app doesn't use this race. Hours are typed h:mm:ss",
                                                   dist=fmt_dist(rr.distance_km, u), time=rr.time, pace=u.pace_text(pace)))
                elif not PACE_MIN <= pace <= PACE_MAX:
                    add("warning", f"{f}.time", _m("sport_run.race_pace_outside", "{dist} in {time} is {pace}, outside "
                                                   "{range}: check the distance and the time",
                                                   dist=fmt_dist(rr.distance_km, u), time=rr.time, pace=u.pace_text(pace),
                                                   range=pace_range_text(u)))
            if rr.date is not None:
                try:
                    dt.date.fromisoformat(rr.date)
                except (TypeError, ValueError):
                    add("error", f"{f}.date", _m("sport_run.race_date", "Race result date must be YYYY-MM-DD, got {value}",
                                                 value=repr(rr.date)))
        if run.zone_mode not in self.zone_modes():
            add("error", "run.zone_mode", _m("sport_run.zone_mode_one_of", "The default zone mode must be one of {choices}",
                                             choices=', '.join(self.zone_modes())))
        return out
