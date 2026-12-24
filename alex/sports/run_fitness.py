"""Max HR log and race-time predictor for running (docs/planned-vs-done.md#max-hr-log, #race-time-predictor,
D-W343…D-W349): pure functions.

No I/O, no clock, no workspace: ``alex/fitness.py`` reads the activity cache and the workspace and passes plain values in.
Everything here works on the cache's shapes: an activity's ``series`` (equal-length columns ``t`` in seconds from the
start, ``dist_m``, ``hr``, ``speed`` in m/s, ``cadence`` in steps a minute, or per foot as Garmin's raw channel is:
``steps_a_minute`` tells; any value may be None) and its ``laps``
(Garmin's lap rows: ``distance`` m, ``duration`` s, ``averageHR``, ``maxHR``).

**The constants** of both tools are the module-level names below (one place, planned-vs-done.md#max-hr-log,
#race-time-predictor). They are the values first chosen; more people's runs may change them (docs/ROADMAP.md).

Formulas (planned-vs-done.md#race-time-predictor, the sources of planned-vs-done.md#sources):
- **Daniels-Gilbert VDOT** (Daniels & Gilbert 1979, *Oxygen Power*; the equations of ``run_paces``): the effort's VDOT,
  then the time at another distance with the same VDOT. It matches Daniels' published VDOT table (Daniels' Running
  Formula, table "VDOT values associated with times raced over popular distances") within 3 s at 5K and 10K and within
  0.1 % at the half and the marathon (tests/test_tools_fitness.py).
- **Riegel** (Riegel 1981, *American Scientist* 69: 285-290): T2 = T1 × (D2/D1)^1.06; 1.08 for the slow end of a
  marathon predicted from a shorter effort (Vickers & Vertosick 2016: the marathon is run slower than the formulas say).
- **Cameron**: T2 = T1 × (D2/D1) × a(D1)/a(D2), a(d) = 13.49681 − 0.000030363·d + 835.7114/d^0.7905, d in metres.
"""
from __future__ import annotations

import math
from typing import Any, Dict, Iterable, List, Optional, Sequence, Tuple

from alex import hr_readings as HR
from alex.hr_readings import (ABOVE_BPM, CLOSE_BPM, HARD_AVG_PCT, HELD_PEAK_S, JUMP_BPM, JUMP_WINDOW_S,  # noqa: F401
                              MAX_SAMPLE_GAP_S, MIN_HELD_SAMPLES, SHORT_GAP_BPM, SHOW_PCT, SPARSE_GAP_S, context_of,
                              has_hr_series, headline, held_peak, is_sparse, median_gap, raw_peak)
from alex.hr_readings import num as _num, samples as _samples
from alex.messages import msg as _m
from alex.sports.run_paces import equivalent_seconds, vdot

# ============================================================================= the constants
# --- max HR log (planned-vs-done.md#max-hr-log); what every sport shares is alex/hr_readings.py's
MAX_PATHS = ("hr.max",)      # the max HR the log compares with and writes: the profile's shared one
MAX_LABEL = "Max HR"         # in the name of the change
JUMP_SPEED_PCT = 10          # a jump: with a speed change under this many % (no matching effort)
CADENCE_LOCK_S = 60          # cadence: for at least this long up to the peak ...
CADENCE_LOCK_BPM = 3         # ... HR within ± this of the cadence (spm) ...
CADENCE_MIN_SPM = 140        # ... and the cadence at least this (a run, not a walk)
CADENCE_PER_FOOT_BELOW = 120  # review R5: a run's median cadence under this is per foot (Garmin's raw
                              # directRunCadence, ~80-90): doubled to steps a minute before the cadence rule
RUNNING_SPEED_MS = 1.5       # ... the median is taken over samples at least this fast (running, not standing)
EARLY_S = 8 * 60             # early: the peak in the first 8 minutes ...
EARLY_PACE_WINDOW_S = 30     # ... and the pace over the 30 s up to it slower than the profile's easy pace
FLAG_ORDER = ("jump", "short", "cadence", "early", "above")

# --- predictor (planned-vs-done.md#race-time-predictor)
RIEGEL_EXP = 1.06
RIEGEL_MARATHON_SLOW_EXP = 1.08
EFFORT_HR_PCT = 0.90         # a segment or lap counts when its avg HR is at least this share of the profile max ...
EFFORT_PACE_SLACK = 0.05     # ... (or at least the LTHR) and its pace is at most the profile's 10K pace + 5 %
RACE_DISTANCE_TOL = 0.03     # a whole activity / lap counts as a standard distance within 3 %
RACE_GPS_TOL = 0.05          # a race whose watch distance is within 5 % of its race distance ran that distance (R1, R2)
RANGE_PER_DOUBLING = 0.01    # ± 1 % per doubling of distance away from the effort
RANGE_SEGMENT = 0.01         # + 1 % for a segment inside a run (or a lap)
RANGE_OLD = 0.01             # + 1 % for an effort older than ...
RECENT_DAYS = 56             # ... 8 weeks; also the window of the default effort
MAX_RUN_SPEED_MS = 10.0      # a distance step faster than this is a GPS jump, not running (review m3): dropped
TIME_TRIAL_MIN_KM = 2.9      # a watch lap this long or longer at a standard distance is a time trial (not auto-laps)

#: The predictor's distances (D-W349), km, shortest first.
TARGETS: Dict[str, float] = {"mile": 1.609344, "3k": 3.0, "5k": 5.0, "10k": 10.0, "half": 21.0975, "marathon": 42.195}
#: The best efforts looked for inside a run (planned-vs-done.md#race-time-predictor, #fitness-tools): the predictor's
#: short distances plus 1 km (metric) or 2 mi (imperial).
SEGMENTS_METRIC: Dict[str, float] = {"1k": 1.0, "mile": 1.609344, "3k": 3.0, "5k": 5.0, "10k": 10.0}
SEGMENTS_IMPERIAL: Dict[str, float] = {"mile": 1.609344, "2mi": 3.218688, "3k": 3.0, "5k": 5.0, "10k": 10.0}
#: Laps the watch marked that count as efforts (planned-vs-done.md#race-time-predictor), when the activity has no
#: series.
LAPS_METRIC: Dict[str, float] = {"1k": 1.0, "3k": 3.0, "5k": 5.0}
LAPS_IMPERIAL: Dict[str, float] = {"mile": 1.609344, "2mi": 3.218688}
#: Distances a race activity may be (the predictor's).
RACE_DISTANCES: Dict[str, float] = dict(TARGETS)
KIND_RANK = {"typed": 0, "race": 1, "time_trial": 2, "segment": 3, "lap": 4}   # dedupe: the first kind wins
#: The kinds *Add to recent races* takes (D-W350: races and time trials, not segments).
ADDABLE_KINDS = ("race", "time_trial")
#: The kinds the default effort is chosen from (D-W347 as changed by review R3: not segments or laps of training runs).
DEFAULT_KINDS = ("typed", "race", "time_trial")
#: The kinds whose range is widened as "a segment inside a run" (planned-vs-done.md#race-time-predictor).
SEGMENT_KINDS = ("segment", "lap", "time_trial")
RACE_SET_KIND = "Race"       # a session with a set of this kind is a race (``alex/sports/run.py SET_KINDS``)


def profile_inputs(profile: Any) -> Dict[str, Optional[float]]:
    """What the rules read of the profile: ``{max, lthr, easy_s_per_km, pace_10k}`` (None when not set)."""
    from alex.util import parse_mmss
    hr = getattr(profile, "hr", None)
    paces = getattr(getattr(profile, "run", None), "paces", None) or {}
    return {"max": _num(getattr(hr, "max", None)), "lthr": _num(getattr(hr, "lthr", None)),
            "easy_s_per_km": parse_mmss(paces.get("easy")), "pace_10k": parse_mmss(paces.get("10k"))}


def race_seconds(text: Any) -> Optional[int]:
    """A typed race time ("23:00", "1:50:19") in seconds (the profile's own reading, ``alex/sports/run.py``)."""
    from alex.sports.run import race_seconds as read
    return read(text)


def race_possible(km: float, seconds: float) -> bool:
    """Whether someone can have run this (the profile's own rule, ``alex/sports/run.py``)."""
    from alex.sports.run import race_possible as possible
    return possible(km, seconds)


# ============================================================================= small helpers
def fmt_time(seconds: float) -> str:
    """Whole seconds as ``m:ss`` or ``h:mm:ss`` (the profile's race-result form)."""
    s = int(round(seconds))
    h, rest = divmod(s, 3600)
    m, s = divmod(rest, 60)
    return f"{h}:{m:02d}:{s:02d}" if h else f"{m}:{s:02d}"


# ============================================================================= max HR: the spike flags
def _sped_up(low: Tuple[float, ...], peak: Tuple[float, ...]) -> bool:
    """The runner sped up as much: a real rise. Rows ``(t, hr, speed, ...)``."""
    return bool(low[2] is not None and peak[2] is not None and low[2] > 0
                and abs(peak[2] - low[2]) / low[2] * 100 >= JUMP_SPEED_PCT)


def steps_a_minute(rows: List[Tuple[float, ...]]) -> List[Tuple[float, ...]]:
    """Rows ``(t, hr, speed, cadence)`` with the cadence in steps a minute (review R5): Garmin's raw running cadence is
    per foot (strides a minute, the app shows it doubled); when the run's median cadence while running (speed at least
    ``RUNNING_SPEED_MS``, or unknown) is under ``CADENCE_PER_FOOT_BELOW``, every cadence is doubled."""
    running = sorted(r[3] for r in rows if r[3] is not None and r[3] > 0
                     and (r[2] is None or r[2] >= RUNNING_SPEED_MS))
    if not running or running[len(running) // 2] >= CADENCE_PER_FOOT_BELOW:
        return rows
    return [r[:3] + (None if r[3] is None else r[3] * 2,) for r in rows]


def _cadence_lock(rows: List[Tuple[float, ...]], p: int) -> bool:
    t_p = rows[p][0]
    if t_p - rows[0][0] < CADENCE_LOCK_S:
        return False
    seen = 0
    for k in range(p, -1, -1):
        t_k, hr_k, _sp, cad = rows[k]
        if t_p - t_k > CADENCE_LOCK_S:
            break
        if hr_k is None or cad is None:
            continue
        if cad < CADENCE_MIN_SPM or abs(hr_k - cad) > CADENCE_LOCK_BPM:
            return False
        seen += 1
    return seen >= CADENCE_LOCK_S * 0.5                  # at least one sample every 2 s over the minute


def _early(rows: List[Tuple[float, ...]], p: int, easy_s_per_km: Optional[float]) -> bool:
    t_p = rows[p][0]
    if easy_s_per_km is None or t_p - rows[0][0] > EARLY_S:
        return False
    speeds = [r[2] for r in rows[: p + 1] if t_p - r[0] <= EARLY_PACE_WINDOW_S and r[2] is not None]
    if not speeds:
        return False
    v = sum(speeds) / len(speeds)
    return v <= 0 or 1000.0 / v > easy_s_per_km


def spike_flag(series: Optional[Dict[str, Any]], max_hr: Optional[float], *, profile_max: Optional[float],
               easy_s_per_km: Optional[float], context: str) -> Optional[Dict[str, Any]]:
    """The first spike rule that fires (planned-vs-done.md#max-hr-log, in ``FLAG_ORDER``), as ``{code, text}`` (``text``
    a coded message), or None for a clean run. ``max_hr`` is Garmin's own maximum (the index's); the series' highest
    sample is used when it is higher or Garmin gave none. Without an HR series only ``above`` can be checked; otherwise
    the answer is ``no_detail`` ("not checked"). ``context`` is ``race`` | ``hard`` | ``easy``."""
    raw = _num(max_hr)
    if not has_hr_series(series):
        return _above(raw, profile_max) if HR.far_above(raw, profile_max, context) else HR.no_detail()
    rows = _samples(series, "hr", "speed", "cadence")
    peak = raw_peak(series)
    top = max(x for x in (raw, peak["bpm"] if peak else None) if x is not None)
    p = peak["i"] if peak else 0
    hit = HR.jump(rows, p, _sped_up) or HR.short(series, top)
    if hit:
        return hit
    if _cadence_lock(steps_a_minute(rows), p):
        return HR.flag("cadence", _m("fitness.flag_cadence", "HR followed your cadence"))
    if _early(rows, p, easy_s_per_km):
        return HR.flag("early", _m("fitness.flag_early", "Peak early in an easy start"))
    return _above(top, profile_max) if HR.far_above(top, profile_max, context) else None


def _above(bpm: float, profile_max: float) -> Dict[str, Any]:
    return HR.flag("above", _m("fitness.flag_above", "Far above your max on an easy run ({bpm} vs {max}): check it was a "
                                                     "real effort before you use it",
                               bpm=int(round(bpm)), max=int(round(profile_max))))


def reading_inputs(prof: Dict[str, Any]) -> Dict[str, Any]:
    """What ``max_hr_reading`` reads of ``profile_inputs`` beside the max."""
    return {"easy_s_per_km": prof["easy_s_per_km"]}


def max_hr_reading(series: Optional[Dict[str, Any]], max_hr: Optional[float], *, profile_max: Optional[float],
                   easy_s_per_km: Optional[float], context: str, mark: Optional[str] = None) -> Dict[str, Any]:
    """One run's reading for the log (planned-vs-done.md#max-hr-log): ``{max_hr, held_peak, detail, flag, flag_text,
    mark, clean, value}``. ``mark`` is the user's ``real`` / ``spike`` (``garmin_sync.hr_marks``): ``real`` overrides
    any flag, ``spike`` makes the run not clean. ``clean`` = detail available, and not flagged or marked real. ``value``
    is what *Use as max HR* would offer: the held peak, only when no flag but ``short`` or ``above`` fired (or marked
    real), else None."""
    f = spike_flag(series, max_hr, profile_max=profile_max, easy_s_per_km=easy_s_per_km, context=context)
    return HR.reading(series, max_hr, f, mark)


# ============================================================================= predictor: the fastest segments
def _track(series: Optional[Dict[str, Any]]) -> List[Tuple[float, float, Optional[float]]]:
    """``(t, dist_m, hr)`` with both ``t`` and ``dist_m`` known, time order, distance never going back. A step of the
    distance faster than ``MAX_RUN_SPEED_MS`` since the previous sample (a GPS jump in a tunnel or a city) is dropped: the
    distance after it is shifted back by the jump (review m3), so no best segment runs through it faster than possible."""
    out: List[Tuple[float, float, Optional[float]]] = []
    top, t_prev, dropped = -math.inf, None, 0.0
    for t, d, hr in _samples(series, "dist_m", "hr"):
        if d is None:
            continue
        if d > top:
            if t_prev is not None and d - top > MAX_RUN_SPEED_MS * max(t - t_prev, 1.0):
                dropped += d - top
            top = d
        t_prev = t
        out.append((t, top - dropped, hr))
    return out


def best_segments(series: Optional[Dict[str, Any]], distances: Dict[str, float]) -> Dict[str, Dict[str, Any]]:
    """The fastest contiguous stretch of each distance (``key -> km``) in the series (two pointers over ``dist_m`` and
    ``t``; the start is interpolated between two samples so the stretch is exactly the distance). A pause counts as
    time (``t`` is elapsed time); a GPS gap is crossed in a straight line. A distance longer than the run is left out.
    ``key -> {distance_km, seconds, start_s, end_s, avg_hr}`` (``avg_hr`` the time-weighted mean, None without HR)."""
    tr = _track(series)
    out: Dict[str, Dict[str, Any]] = {}
    if len(tr) < 2:
        return out
    for key, km in distances.items():
        need = km * 1000.0
        if tr[-1][1] - tr[0][1] < need - 1e-6:
            continue
        best: Optional[Tuple[float, float, float]] = None
        i = 0
        for j in range(1, len(tr)):
            target = tr[j][1] - need                     # the start must be at or before this distance
            if target < tr[0][1] - 1e-9:
                continue
            while i + 1 < j and tr[i + 1][1] <= target:
                i += 1
            (t0, d0, _), (t1, d1, _) = tr[i], tr[i + 1]
            start = t0 if d1 <= d0 else t0 + (t1 - t0) * min(1.0, max(0.0, (target - d0) / (d1 - d0)))
            secs = tr[j][0] - start
            if secs > 0 and (best is None or secs < best[0]):
                best = (secs, start, tr[j][0])
        if best:
            out[key] = {"distance_km": km, "seconds": round(best[0], 1), "start_s": round(best[1], 1),
                        "end_s": round(best[2], 1), "avg_hr": _mean_hr(tr, best[1], best[2])}
    return out


def _mean_hr(tr: List[Tuple[float, float, Optional[float]]], start: float, end: float) -> Optional[float]:
    total = weight = 0.0
    for k in range(len(tr) - 1):
        a, b = max(tr[k][0], start), min(tr[k + 1][0], end)
        if b > a and tr[k][2] is not None:
            total += tr[k][2] * (b - a)
            weight += b - a
    return round(total / weight, 1) if weight > 0 else None


# ============================================================================= predictor: the efforts
def hard_enough(avg_hr: Optional[float], s_per_km: float, *, profile_max: Optional[float], lthr: Optional[float],
                pace_10k: Optional[float]) -> bool:
    """planned-vs-done.md#race-time-predictor's HR rule: avg HR at least ``EFFORT_HR_PCT`` of the profile max, or at
    least the LTHR when set; and the pace at least as fast as the profile's 10K pace + ``EFFORT_PACE_SLACK`` (no 10K
    pace: the HR alone decides)."""
    if avg_hr is None:
        return False
    hr_ok = bool((profile_max and avg_hr >= EFFORT_HR_PCT * profile_max) or (lthr and avg_hr >= lthr))
    pace_ok = pace_10k is None or s_per_km <= pace_10k * (1 + EFFORT_PACE_SLACK)
    return hr_ok and pace_ok


def standard_distance(km: float, distances: Dict[str, float] = RACE_DISTANCES) -> Optional[Tuple[str, float]]:
    """The standard distance ``km`` is within ``RACE_DISTANCE_TOL`` of, or None."""
    for key, d in distances.items():
        if abs(km - d) <= d * RACE_DISTANCE_TOL:
            return key, d
    return None


def longest_within(km: float, distances: Dict[str, float] = RACE_DISTANCES) -> Optional[Tuple[str, float]]:
    """The longest standard distance the activity covers (``km`` + ``RACE_DISTANCE_TOL``), or None."""
    fit = [(k, d) for k, d in distances.items() if d <= km * (1 + RACE_DISTANCE_TOL)]
    return max(fit, key=lambda x: x[1]) if fit else None


def _effort(kind: str, key: str, km: float, seconds: float, *, date: Optional[str], activity_id: Optional[int],
            avg_hr: Optional[float], **extra: Any) -> Dict[str, Any]:
    e = {"id": f"{activity_id}:{kind}:{key}" if activity_id is not None else extra.pop("id_", f"typed:{key}"),
         "kind": kind, "distance_key": key, "distance_km": round(km, 4), "seconds": round(seconds, 1),
         "time": fmt_time(seconds), "s_per_km": round(seconds / km, 1), "avg_hr": None if avg_hr is None else
         int(round(avg_hr)), "date": date, "activity_id": activity_id, "vdot": round(vdot(km, seconds), 1)}
    e.update(extra)
    return e


def activity_efforts(activity: Dict[str, Any], *, profile_max: Optional[float], lthr: Optional[float],
                     pace_10k: Optional[float], imperial: bool = False) -> List[Dict[str, Any]]:
    """The efforts of one run (planned-vs-done.md#race-time-predictor). ``activity``: ``{id, date, distance_m,
    duration_s, avg_hr, is_race, race_km, series, laps}`` (``is_race``: Garmin's event type ``race`` or a link to a race
    session; ``race_km``: the planned race distance when the plan says it). A race gives one effort ``race``
    (``race_effort``): its official distance and finish time when the watch measured about that distance, else the
    fastest stretch of the race distance in the series (an activity with a warm-up or cool-down in it). Every run also
    gives its best segments (``segment``) and, without a series, its watch laps of a standard distance (``lap``) that
    pass ``hard_enough``; a lap of at least ``TIME_TRIAL_MIN_KM`` (and a segment that is such a lap) is a
    ``time_trial``."""
    aid = activity.get("id")
    date = activity.get("date")
    series = activity.get("series") or {}
    laps = activity.get("laps") or []
    out: List[Dict[str, Any]] = []
    dist_km = (_num(activity.get("distance_m")) or 0.0) / 1000.0
    dur = _num(activity.get("duration_s"))
    has_track = len(_track(series)) >= 2

    def rule(avg_hr: Optional[float], s_per_km: float) -> bool:
        return hard_enough(avg_hr, s_per_km, profile_max=profile_max, lthr=lthr, pace_10k=pace_10k)

    if activity.get("is_race"):
        race = race_effort(activity, dist_km, dur, series, has_track)
        if race:
            out.append(race)
    seg_dists = SEGMENTS_IMPERIAL if imperial else SEGMENTS_METRIC
    # Review m1: a watch lap at any time-trial distance of the segments (3K, 5K, 10K, and 2 mi in imperial) counts in
    # both unit systems; the 1 km / 1 mi auto-lap distances only add the "lap" efforts of a run without a series.
    lap_dists = dict(LAPS_IMPERIAL if imperial else LAPS_METRIC,
                     **{k: d for k, d in seg_dists.items() if d >= TIME_TRIAL_MIN_KM})
    tt_laps = _lap_efforts(laps, lap_dists, min_km=0)
    if has_track:
        segs = best_segments(series, seg_dists)
        for key, seg in segs.items():
            if not rule(seg["avg_hr"], seg["seconds"] / seg["distance_km"]):
                continue
            tt = any(lp["distance_km"] >= TIME_TRIAL_MIN_KM and lp["key"] == key and lp["start_s"] is not None
                     and abs(lp["start_s"] - seg["start_s"]) <= max(10.0, 0.05 * seg["seconds"]) for lp in tt_laps)
            out.append(_effort("time_trial" if tt else "segment", key, seg["distance_km"], seg["seconds"], date=date,
                               activity_id=aid, avg_hr=seg["avg_hr"]))
    else:
        for lp in tt_laps:
            if not rule(lp["avg_hr"], lp["seconds"] / lp["distance_km"]):
                continue
            kind = "time_trial" if lp["distance_km"] >= TIME_TRIAL_MIN_KM else "lap"
            out.append(_effort(kind, lp["key"], lp["distance_km"], lp["seconds"], date=date, activity_id=aid,
                               avg_hr=lp["avg_hr"], lap=lp["index"]))
    return dedupe(out)


def nearest_standard(km: float, tol: float = RACE_GPS_TOL,
                     distances: Dict[str, float] = RACE_DISTANCES) -> Optional[Tuple[str, float]]:
    """The standard distance nearest to ``km`` when within ``tol`` of it, or None."""
    near = [(abs(km - d) / d, k, d) for k, d in distances.items() if abs(km - d) <= d * tol]
    return (min(near)[1], min(near)[2]) if near else None


def race_effort(activity: Dict[str, Any], dist_km: float, dur: Optional[float], series: Dict[str, Any],
                has_track: bool) -> Optional[Dict[str, Any]]:
    """A race activity's effort (review R1, R2). The race distance is official: the plan race's distance, else the
    standard distance nearest to the watch's when within ``RACE_GPS_TOL``. When the watch measured about that distance
    (within ``RACE_GPS_TOL``: GPS under- and over-measures a certified course), the time is the activity's finish time
    (``whole``). Only an activity clearly longer than the race (a warm-up or cool-down recorded with it) uses the
    fastest stretch of the race distance in the series. None when neither applies."""
    aid, date = activity.get("id"), activity.get("date")
    planned = _num(activity.get("race_km"))
    if planned:
        pick = standard_distance(planned) or (f"{planned:g}km", planned)
    else:
        pick = nearest_standard(dist_km) if dist_km else None
    if pick and dur and dist_km and abs(dist_km - pick[1]) <= pick[1] * RACE_GPS_TOL:
        return _effort("race", pick[0], pick[1], dur, date=date, activity_id=aid,
                       avg_hr=_num(activity.get("avg_hr")), whole=True)
    if not has_track:
        return None
    if not planned:
        pick = longest_within(dist_km)
    if not pick or dist_km < pick[1] * (1 + RACE_GPS_TOL):
        return None                                     # shorter than the race: the watch stopped early
    seg = best_segments(series, {pick[0]: pick[1]}).get(pick[0])
    if not seg:
        return None
    return _effort("race", pick[0], pick[1], seg["seconds"], date=date, activity_id=aid, avg_hr=seg["avg_hr"],
                   whole=False)


def _lap_efforts(laps: Sequence[Dict[str, Any]], distances: Dict[str, float], min_km: float) -> List[Dict[str, Any]]:
    """The watch laps at one of ``distances`` (within ``RACE_DISTANCE_TOL``): ``{key, distance_km, seconds, avg_hr,
    index, start_s}``. ``seconds`` is the lap's timer ``duration`` scaled to the standard distance; ``start_s`` is the
    sum of the previous laps' ``elapsedDuration`` (review m2: the series' ``t`` is elapsed time, pauses included; the
    timer ``duration`` when Garmin gave no elapsed time)."""
    out = []
    start = 0.0
    for i, lp in enumerate(laps):
        if not isinstance(lp, dict):
            continue
        d, t = _num(lp.get("distance")), _num(lp.get("duration"))
        elapsed = _num(lp.get("elapsedDuration"))
        this_start = start
        start += elapsed if elapsed is not None else (t or 0.0)
        if not d or not t:
            continue
        std = standard_distance(d / 1000.0, distances)
        if std and std[1] >= min_km:
            out.append({"key": std[0], "distance_km": std[1], "seconds": t * std[1] / (d / 1000.0),
                        "avg_hr": _num(lp.get("averageHR")), "index": i, "start_s": this_start})
    return out


def typed_efforts(race_results: Sequence[Dict[str, Any]], race_seconds) -> List[Dict[str, Any]]:
    """The profile's *Recent races* as efforts (``typed``; ``id`` = ``typed:<index>``). ``race_seconds`` reads a time. One
    nobody can have run (``race_possible``) is left out."""
    out = []
    for i, r in enumerate(race_results):
        km, sec = _num(r.get("distance_km")), race_seconds(r.get("time"))
        if not km or km <= 0 or not sec or not race_possible(km, sec):
            continue
        std = standard_distance(km)
        out.append(_effort("typed", std[0] if std else f"{km:g}km", km, sec, date=r.get("date"), activity_id=None,
                           avg_hr=None, id_=f"typed:{i}"))
    return out


def dedupe(efforts: Iterable[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """One effort per (date, distance within 3 %): the first of ``KIND_RANK`` wins (a typed race over the same race read
    from Garmin, a race over a segment of it), then the faster."""
    kept: List[Dict[str, Any]] = []
    for e in sorted(efforts, key=lambda x: (KIND_RANK.get(x["kind"], 9), x["seconds"] / x["distance_km"])):
        if any(k["date"] == e["date"] and e["date"] is not None
               and abs(k["distance_km"] - e["distance_km"]) <= k["distance_km"] * RACE_DISTANCE_TOL for k in kept):
            continue
        kept.append(e)
    return kept


def default_effort(efforts: Sequence[Dict[str, Any]], recent_from: str) -> Optional[Dict[str, Any]]:
    """D-W347: the default is chosen only from races (typed or read) and
    time trials (``DEFAULT_KINDS``): the highest-VDOT one dated ``recent_from`` or later, else the newest one (an undated
    typed race counts as the oldest). Segments and laps found in training runs (a tempo run passes the HR rule) stay
    in the list for the user to tick, never the default. None when there is no race or time trial."""
    races = [e for e in efforts if e["kind"] in DEFAULT_KINDS]
    recent = [e for e in races if e.get("date") and e["date"] >= recent_from]
    if recent:
        return max(recent, key=lambda e: (e["vdot"], e.get("date") or ""))
    if races:
        return max(races, key=lambda e: (e.get("date") or "", e["vdot"]))
    return None


# ============================================================================= predictor: the formulas
def riegel_seconds(d1_km: float, t1: float, d2_km: float, exponent: float = RIEGEL_EXP) -> float:
    """Riegel (1981): T2 = T1 × (D2/D1)^exponent."""
    return t1 * (d2_km / d1_km) ** exponent


def cameron_a(d_m: float) -> float:
    return 13.49681 - 0.000030363 * d_m + 835.7114 / d_m ** 0.7905


def cameron_seconds(d1_km: float, t1: float, d2_km: float) -> float:
    """Cameron: T2 = T1 × (D2/D1) × a(D1)/a(D2), a(d) = 13.49681 − 0.000030363·d + 835.7114/d^0.7905 (d in metres)."""
    d1, d2 = d1_km * 1000.0, d2_km * 1000.0
    return t1 * (d2 / d1) * cameron_a(d1) / cameron_a(d2)


def daniels_seconds(d1_km: float, t1: float, d2_km: float) -> float:
    """The time over ``d2_km`` with the VDOT of ``t1`` over ``d1_km`` (Daniels-Gilbert)."""
    return equivalent_seconds(vdot(d1_km, t1), d2_km)


def range_pct(d1_km: float, d2_km: float, *, segment: bool = False, old: bool = False) -> float:
    """D-W348: the widening share: ``RANGE_PER_DOUBLING`` per doubling of distance away from the effort, plus
    ``RANGE_SEGMENT`` for a segment inside a run, plus ``RANGE_OLD`` for an effort older than 8 weeks."""
    return (RANGE_PER_DOUBLING * abs(math.log2(d2_km / d1_km)) + (RANGE_SEGMENT if segment else 0.0)
            + (RANGE_OLD if old else 0.0))


def predict(d1_km: float, t1: float, targets: Optional[Dict[str, float]] = None, *, segment: bool = False,
            old: bool = False) -> Dict[str, Dict[str, Any]]:
    """The prediction table (planned-vs-done.md#race-time-predictor): ``key -> {distance_km, daniels, riegel, cameron,
    low, high, own, marathon_note}`` in seconds. ``daniels`` is the headline (D-W346). ``low`` / ``high``: the lowest
    and highest of the three, the slow end of a marathon from an effort shorter than the half taken at Riegel 1.08 when
    slower, then widened by ``range_pct``. The effort's own distance (within 3 %) is ``own``: its time, not a
    prediction."""
    out: Dict[str, Dict[str, Any]] = {}
    for key, d2 in (targets or TARGETS).items():
        if abs(d2 - d1_km) <= d2 * RACE_DISTANCE_TOL:
            out[key] = {"distance_km": d2, "daniels": round(t1, 1), "riegel": round(t1, 1), "cameron": round(t1, 1),
                        "low": round(t1, 1), "high": round(t1, 1), "own": True, "marathon_note": False}
            continue
        dan, rie, cam = daniels_seconds(d1_km, t1, d2), riegel_seconds(d1_km, t1, d2), cameron_seconds(d1_km, t1, d2)
        lo, hi = min(dan, rie, cam), max(dan, rie, cam)
        note = key == "marathon" and d1_km < TARGETS["half"] - 1e-9
        if note:
            hi = max(hi, riegel_seconds(d1_km, t1, d2, RIEGEL_MARATHON_SLOW_EXP))
        pct = range_pct(d1_km, d2, segment=segment, old=old)
        out[key] = {"distance_km": d2, "daniels": round(dan, 1), "riegel": round(rie, 1), "cameron": round(cam, 1),
                    "low": round(lo * (1 - pct), 1), "high": round(hi * (1 + pct), 1), "own": False,
                    "marathon_note": note}
    return out


def goal_table(distance_km: float, seconds: float, targets: Optional[Dict[str, float]] = None) -> Dict[str, Any]:
    """The goal column (planned-vs-done.md#race-time-predictor): the goal's VDOT and the time at each target distance
    with that VDOT (Daniels), e.g. a 23:00 5K -> 3K in about 13:22. ``{vdot, times: {key: seconds}}``."""
    v = vdot(distance_km, seconds)
    times = {key: round(seconds if abs(d - distance_km) <= d * RACE_DISTANCE_TOL else equivalent_seconds(v, d), 1)
             for key, d in (targets or TARGETS).items()}
    return {"vdot": round(v, 1), "times": times}
