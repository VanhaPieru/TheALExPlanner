"""Pace methods for running (WP6b, D-W167): the same profile paces worked out several ways, side by side.

Pure functions: no Garmin call, no workspace. ``pace_methods`` answers one column per method; the screen shows them
next to the profile's current values and the user picks per pace (nothing is applied here).

Methods
- ``garmin``: Garmin's own estimates, read by ``alex/garmin_sync.py read_estimates`` (lactate threshold pace and HR,
  race predictions for 5k, 10k, half and marathon). Garmin gives no easy pace; its 3k, mile and VO2 paces are worked
  out from its 5k prediction (Riegel).
- ``riegel``: Riegel (1977) from the most recent race, as WP6 (``RunSport.estimate_profile``).
- ``daniels_race``: Jack Daniels' VDOT from the same race (Daniels-Gilbert equations), then race equivalents for
  mile, 3k, 5k, 10k, half and marathon, T pace for lt, I pace for vo2 and the E range for easy.
- ``daniels_vo2max``: the same, with Garmin's VO2max used as the VDOT (an approximation: a lab or watch VO2max is
  not the same thing as a VDOT, which comes from race performance).

Daniels-Gilbert (Daniels, "Daniels' Running Formula"):
  VO2(v) = -4.60 + 0.182258 v + 0.000104 v^2                     (ml/kg/min; v in m/min)
  %max(t) = 0.8 + 0.1894393 e^(-0.012778 t) + 0.2989558 e^(-0.1932605 t)   (t in minutes)
  VDOT = VO2(d / t) / %max(t)
Training intensities as a fraction of VDOT, fitted to the published tables (VDOT 50: T 4:15/km, I 3:55/km):
  T (lt) 88 %, I (vo2) 97.5 %, E (easy) 62 % to 70 % (easy = the middle of that pace range).
"""
from __future__ import annotations

import math
from typing import Any, Dict, List, Optional, Sequence

from alex.util import fmt_mmss

RIEGEL_EXP = 1.06
KM = {"mile": 1.609344, "3k": 3.0, "5k": 5.0, "10k": 10.0, "hmp": 21.0975, "mp": 42.195}
RACE_KEYS = ("mp", "hmp", "10k", "5k", "3k", "mile")      # D-W170: race-distance paces every race method gives
T_PCT, I_PCT, E_SLOW_PCT, E_FAST_PCT = 0.88, 0.975, 0.62, 0.70
METHOD_ORDER = ("garmin", "riegel", "daniels_race", "daniels_vo2max")


# ----------------------------------------------------------------------------- Daniels-Gilbert
def vo2_of_speed(v_m_per_min: float) -> float:
    return -4.60 + 0.182258 * v_m_per_min + 0.000104 * v_m_per_min ** 2


def pct_max(t_min: float) -> float:
    return 0.8 + 0.1894393 * math.exp(-0.012778 * t_min) + 0.2989558 * math.exp(-0.1932605 * t_min)


def vdot(distance_km: float, seconds: float) -> float:
    t = seconds / 60.0
    return vo2_of_speed(distance_km * 1000.0 / t) / pct_max(t)


def speed_at_vo2(vo2: float) -> float:
    """m/min whose VO2 cost is ``vo2`` (the positive root of the quadratic above)."""
    a, b, c = 0.000104, 0.182258, -4.60 - vo2
    return (-b + math.sqrt(b * b - 4 * a * c)) / (2 * a)


def pace_at(vdot_value: float, fraction: float) -> float:
    """Seconds per km at ``fraction`` of VDOT."""
    return 60000.0 / speed_at_vo2(vdot_value * fraction)


def equivalent_seconds(vdot_value: float, distance_km: float) -> float:
    """Race time over ``distance_km`` that gives ``vdot_value`` (bisection; VDOT falls as the time grows)."""
    d = distance_km * 1000.0
    lo, hi = d / 600.0, d / 50.0                     # 10 m/s .. 0.83 m/s, in minutes
    for _ in range(100):
        mid = (lo + hi) / 2
        if vo2_of_speed(d / mid) / pct_max(mid) > vdot_value:
            lo = mid
        else:
            hi = mid
    return (lo + hi) / 2 * 60.0


def daniels_values(vdot_value: float) -> Dict[str, Dict[str, Any]]:
    slow, fast = pace_at(vdot_value, E_SLOW_PCT), pace_at(vdot_value, E_FAST_PCT)
    out: Dict[str, Dict[str, Any]] = {
        "easy": {"value": fmt_mmss((slow + fast) / 2), "note": f"E range {fmt_mmss(fast)}–{fmt_mmss(slow)}"},
    }
    for key in RACE_KEYS:
        out[key] = {"value": fmt_mmss(equivalent_seconds(vdot_value, KM[key]) / KM[key])}
    out["lt"] = {"value": fmt_mmss(pace_at(vdot_value, T_PCT)), "note": "T pace"}
    out["vo2"] = {"value": fmt_mmss(pace_at(vdot_value, I_PCT)), "note": "I pace"}
    return out


# ----------------------------------------------------------------------------- Riegel
def riegel_values(distance_km: float, seconds: float) -> Dict[str, Dict[str, Any]]:
    def pace(d2: float) -> float:
        return seconds * (d2 / distance_km) ** RIEGEL_EXP / d2

    lt_km = distance_km * (3600.0 / seconds) ** (1.0 / RIEGEL_EXP)
    mp = pace(42.195)
    out: Dict[str, Dict[str, Any]] = {"easy": {"value": fmt_mmss(mp * 1.20), "note": "marathon pace × 1.20"}}
    for key in RACE_KEYS:
        out[key] = {"value": fmt_mmss(pace(KM[key]))}
    out["lt"] = {"value": fmt_mmss(3600.0 / lt_km), "note": "one-hour pace"}
    out["vo2"] = {"value": out["3k"]["value"], "note": "3 km pace"}
    return out


# ----------------------------------------------------------------------------- Garmin
def garmin_values(est: Dict[str, Any]) -> Dict[str, Dict[str, Any]]:
    out: Dict[str, Dict[str, Any]] = {}
    lt = est.get("lt_sec_per_km")
    if lt:
        out["lt"] = {"value": fmt_mmss(lt)}
    pred = est.get("predictions") or {}
    for key, name in (("10k", "10k"), ("5k", "5k"), ("hmp", "hm"), ("mp", "m")):
        if pred.get(name):
            out[key] = {"value": fmt_mmss(pred[name] / KM[key])}
    if pred.get("5k"):                                  # Garmin predicts no 3k or mile: Riegel from its 5k (D-W170)
        for key in ("3k", "mile"):
            t = pred["5k"] * (KM[key] / 5.0) ** RIEGEL_EXP
            out[key] = {"value": fmt_mmss(t / KM[key]), "note": "derived from Garmin's 5k prediction"}
        out["vo2"] = {"value": out["3k"]["value"], "note": "derived: 3 km pace from Garmin's 5k prediction"}
    return out


# ----------------------------------------------------------------------------- the columns
def _race_text(race: Dict[str, Any]) -> str:
    d = float(race["distance_km"])
    return f"{d:g} km in {race['time']}" + (f" ({race['date']})" if race.get("date") else "")


def pace_methods(best_race: Optional[Dict[str, Any]], garmin: Optional[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """One column per method: ``{key, date, based_on, note, missing, values: {pace: {value, note?}}, hr}``.
    ``best_race`` has ``distance_km``, ``time``, ``date`` and ``_sec`` (``choose_race``); ``garmin`` is
    ``read_estimates``' answer or None (not read yet). A method that can't be worked out has ``missing`` and no values."""
    cols: Dict[str, Dict[str, Any]] = {}

    def col(key: str, **kw: Any) -> Dict[str, Any]:
        c = {"key": key, "date": None, "based_on": None, "note": None, "missing": None, "values": {}, "hr": {}}
        c.update(kw)
        cols[key] = c
        return c

    if garmin is None:
        col("garmin", missing="Not read yet: click Get from Garmin.")
        col("daniels_vo2max", missing="Needs Garmin's VO2max: click Get from Garmin.")
    else:
        g = col("garmin", values=garmin_values(garmin), date=garmin.get("lt_date") or garmin.get("predictions_date"),
                based_on="Garmin's lactate threshold and race predictions",
                note="No easy pace from Garmin; these estimates move as your training changes.")
        if garmin.get("lt_hr"):
            g["hr"]["lthr"] = int(garmin["lt_hr"])
        if not g["values"] and not g["hr"]:
            g["missing"] = "Garmin has no threshold or race prediction for this account."
        v = garmin.get("vo2max")
        if v:
            col("daniels_vo2max", values=daniels_values(float(v)), date=garmin.get("vo2max_date"),
                based_on=f"Garmin VO2max {float(v):g}", note="VO2max used as VDOT: an approximation.")
        else:
            col("daniels_vo2max", missing="Garmin has no running VO2max for this account.")
    if best_race is None:
        col("riegel", missing="Add a race result first.")
        col("daniels_race", missing="Add a race result first.")
    else:
        d, sec = float(best_race["distance_km"]), float(best_race["_sec"])
        col("riegel", values=riegel_values(d, sec), date=best_race.get("date"), based_on=_race_text(best_race),
            note="T2 = T1 × (D2/D1)^1.06")
        vd = vdot(d, sec)
        col("daniels_race", values=daniels_values(vd), date=best_race.get("date"),
            based_on=f"{_race_text(best_race)}: VDOT {vd:.1f}", note="Daniels-Gilbert equations")
    return [cols[k] for k in METHOD_ORDER]
