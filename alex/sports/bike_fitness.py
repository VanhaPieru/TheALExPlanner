"""Max HR log for rides (docs/planned-vs-done.md#max-hr-log): the checks of ``alex/hr_readings.py`` with a ride's words.

A sudden rise is judged on the heart rate alone (``JUMP_BPM``), and there is no check against the steps or against an easy
pace: a ride has neither. The log compares with the max rides use (the bike's own, else the shared one) and writes the
bike's own only. The race-time predictor is running's.
"""
from __future__ import annotations

from typing import Any, Dict, Optional

from alex import hr_readings as HR
from alex.hr_readings import CLOSE_BPM, HARD_AVG_PCT, HELD_PEAK_S, SHOW_PCT, context_of, headline  # noqa: F401
from alex.messages import msg as _m
from alex.sports.bike import heart_rates

MAX_PATHS = ("bike.hr.max", "hr.max")        # the max rides use: the first one set; the first is what the log writes
MAX_LABEL = "Bike max HR"
RACE_SET_KIND = None                         # no kind of set makes a ride a race


def profile_inputs(profile: Any) -> Dict[str, Optional[float]]:
    return {"max": HR.num(heart_rates(profile).max)}


def reading_inputs(prof: Dict[str, Any]) -> Dict[str, Any]:
    return {}


def spike_flag(series: Optional[Dict[str, Any]], max_hr: Optional[float], *, profile_max: Optional[float],
               context: str) -> Optional[Dict[str, Any]]:
    """The first check that fires: a jump, a peak held too short, a value far above the max in use; None for a clean ride."""
    raw = HR.num(max_hr)
    if not HR.has_hr_series(series):
        return _above(raw, profile_max) if HR.far_above(raw, profile_max, context) else HR.no_detail()
    peak = HR.raw_peak(series)
    top = max(x for x in (raw, peak["bpm"]) if x is not None)
    hit = HR.jump(HR.samples(series, "hr"), peak["i"]) or HR.short(series, top)
    return hit or (_above(top, profile_max) if HR.far_above(top, profile_max, context) else None)


def _above(bpm: float, profile_max: float) -> Dict[str, Any]:
    return HR.flag("above", _m("fitness.flag_above_ride", "Far above your max on an easy ride ({bpm} vs {max}): check it was "
                                                          "a real effort before you use it",
                               bpm=int(round(bpm)), max=int(round(profile_max))))


def max_hr_reading(series: Optional[Dict[str, Any]], max_hr: Optional[float], *, profile_max: Optional[float],
                   context: str, mark: Optional[str] = None) -> Dict[str, Any]:
    """One ride's reading for the log, as ``run_fitness.max_hr_reading`` gives a run's."""
    return HR.reading(series, max_hr, spike_flag(series, max_hr, profile_max=profile_max, context=context), mark)
