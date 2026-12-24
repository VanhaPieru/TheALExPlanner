"""QoL-18 B3 (docs/planned-vs-done.md#the-record, D-W267, D-W270, garmin-format.md#activities): the planned-vs-done
record, built on request from the workspace and the activity cache, never stored. It is the contract with QoL-22
(``docs/architecture.md#ai-access``). Pure functions apart from ``load`` (which reads the cache): B4 serves them as
``GET /api/planned-vs-done``, ``/api/calendar/{id}/planned-vs-done`` and ``/api/activities/{id}/series``.

- **The plan side is what the watch had** (D-W267, planned-vs-done.md#the-record): the steps, size, time and type push
  stored (``garmin.pushed_snapshot``), else the frozen snapshot's, else (today and later) what the engine builds now.
  Repeats are unrolled: one row per step the watch ran (a repeat that skips its last rest step skips it on the last
  round).
- **Steps aligned** (garmin-format.md#activities): the laps of a structured run carry ``wktStepIndex``: each lap goes to
its
  unrolled step (``"from": "lap_step"``; several laps of one step are summed; fix pack 2 R7: of every reading that fits,
  the one whose step kinds best match the laps' ``intensityType``, then passing over the fewest steps, see ``align``);
  else, when no lap carries it (fix pack 2
  m12), when the lap count equals the unrolled step count, lap k is step k (``"lap"``); else, when the plan is ONE step,
  every lap is that step's (``"single_step"``, a "6 km easy" run with 1 km auto-laps: the step row sums them and the laps
  are listed under it too); else the laps are listed alone (``alignment: "laps_only"``). Laps without ``wktStepIndex``
  in a run aligned by it (a jog home after the workout ended) are listed under the steps (``laps``, fix pack 2 m15).
- ``in_target`` uses the step's target range only (no tolerance): pace in s/km, HR in bpm ("stay under" has no low).
  Watts are told, and a power target (``low_w``, ``high_w``) judged by them, only for a sport that says so
  (``SportModule.judges_power``) and an activity that has them; a run never shows any.
- A sport may tell its done sessions its own way (``SportModule.done_rows``, docs/planned-vs-done.md#done-per-sport):
its rows
  are then the record's ``lines``.
- Metric units, named in the keys; paces in seconds per km; times local. The display units (QoL-15) change no number.
- Weather is the cache's, in °C and km/h (``activities.weather_metric`` is the one conversion); location level ``none``.
"""
from __future__ import annotations

import datetime as dt
import statistics
from typing import Any, Callable, Dict, Iterable, List, Optional, Sequence, Tuple

from alex import activities as A
from alex import matching as MA
from alex import model as M
from alex.engine import Engine, EngineError
from alex.freeze import frozen_view, sent_snapshot
from alex.sports import counts_km, enabled_keys, get_sport

KIND = "planned-vs-done"
SCHEMA = 1


def _num(v: Any) -> Optional[float]:
    return float(v) if isinstance(v, (int, float)) and not isinstance(v, bool) else None


def _int(v: Any) -> Optional[int]:
    x = _num(v)
    return int(round(x)) if x is not None else None


def _r1(v: Any) -> Optional[float]:
    x = _num(v)
    if x is None:
        return None
    x = round(x, 1)
    return int(x) if x == int(x) else x


def pace(seconds: Any, metres: Any) -> Optional[int]:
    """Seconds per km, whole seconds; None without a distance."""
    s, m = _num(seconds), _num(metres)
    return int(round(s / (m / 1000))) if s and m and m > 0 else None


# ============================================================================= the plan side (D-W267)
def _engine_day(engine: Engine, entry: M.CalendarEntry) -> Optional[Dict[str, Any]]:
    try:
        day = engine.resolve_day(entry)
        payload, version, _summary = engine.payload(day)
    except (EngineError, KeyError, ValueError):
        return None
    return {"name": day.name, "type": day.type_key or None, "quality": engine.is_quality(day.type_key),
            "duration_s": _num(payload.get("estimatedDurationInSecs")),
            "est_km": engine.totals(day).km if MA.compares_estimate(entry) else None,
            "steps": day.sport.normalise_garmin_steps(payload), "version": version}


def plan_side(engine: Engine, entry: M.CalendarEntry) -> Dict[str, Any]:
    """What the session's plan was, as the watch had it: ``{source: pushed | frozen | current, name, type, quality,
    distance_km, duration_s_estimate, norm_steps}``. ``norm_steps`` are the normalised steps (``model.NormStep``);
    ``distance_km`` is the one a status compares (``matching.compared_km``)."""
    snap = entry.frozen_snapshot if entry.frozen else None
    pushed = sent_snapshot(engine.ws, entry)
    if snap is not None:
        base = {"name": snap.name, "type": snap.type, "quality": snap.quality, "duration_s": snap.duration_s,
                "steps": snap.steps}
        if snap.type is None or snap.quality is None or snap.duration_s is None:      # an older snapshot: fill the gaps
            cur = _engine_day(engine, entry) or {}
            for k in ("type", "quality", "duration_s"):
                if base[k] is None:
                    base[k] = cur.get(k)
            if snap.duration_s is None and not counts_km(entry.sport):               # the day's own, not today's workout
                fv = frozen_view(engine, entry)
                base["duration_s"] = (fv.duration_s if fv is not None else None) or base["duration_s"]
    else:
        base = _engine_day(engine, entry) or {"name": None, "type": None, "quality": None, "duration_s": None,
                                              "steps": []}
        if pushed is not None and base.get("version") != entry.garmin.pushed_hash:       # edited since it was sent
            for k in ("type", "quality", "duration_s", "est_km"):
                if getattr(pushed, k) is not None:
                    base[k] = getattr(pushed, k)
    if pushed is not None:
        source, name, steps = "pushed", pushed.name or base["name"], pushed.steps
    elif snap is not None:
        source, name, steps = "frozen", snap.name, snap.steps
    else:
        source, name, steps = "current", base["name"], base["steps"]
    return {"source": source, "name": name, "type": base["type"], "quality": bool(base["quality"]),
            "distance_km": MA.compared_km(entry, base.get("est_km")), "duration_s_estimate": _int(base["duration_s"]),
            "norm_steps": list(steps or [])}


def estimates(ws: M.Workspace) -> Callable[[M.CalendarEntry], Tuple[Optional[float], Optional[float]]]:
    """``(seconds, km)`` a session's steps add up to, for ``matching.match`` (an engine is made on the first call)."""
    engine: List[Engine] = []

    def of(entry: M.CalendarEntry) -> Tuple[Optional[float], Optional[float]]:
        if not engine:
            engine.append(Engine(ws))
        plan = plan_side(engine[0], entry)
        return plan["duration_s_estimate"], plan["distance_km"]
    return of


def _end(n: M.NormStep) -> Dict[str, Any]:
    if n.end == "distance":
        return {"by": "distance", "m": _int(n.end_value)}
    if n.end == "time":
        return {"by": "time", "s": _int(n.end_value)}
    if n.end == "reps":
        return {"by": "reps", "count": _int(n.end_value)}
    if n.end == "send_off":                  # a rest: the next rep starts this long after the last one did
        return {"by": "send_off", "s": _int(n.end_value)}
    return {"by": n.end or "open"}


def _target(t: Optional[M.NormTarget]) -> Dict[str, Any]:
    if t is not None and t.type == "effort" and t.word:
        return {"by": "effort", "word": t.word}
    if t is None or t.low is None or t.high is None:
        return {"by": "none"}
    if t.type == "pace":
        return {"by": "pace", "low_s_per_km": _int(t.low), "high_s_per_km": _int(t.high)}
    if t.type == "hr":
        return {"by": "hr", "low_bpm": _int(t.low), "high_bpm": _int(t.high)}
    if t.type == "power":
        return {"by": "power", "low_w": _int(t.low), "high_w": _int(t.high)}
    return {"by": "none"}


def _step_target(s: M.NormStep) -> Dict[str, Any]:
    """The step's target, with the cadence asked for beside it or alone (``low_rpm``, ``high_rpm``: told, never judged)."""
    out = _target(s.target)
    c = next((t for t in (s.secondary, s.target) if t is not None and t.type == "cadence"), None)
    if c is not None and c.low is not None and c.high is not None:
        out.update(low_rpm=_int(c.low), high_rpm=_int(c.high))
    return out


def _per_100(steps: List[Dict[str, Any]], sport: str) -> None:
    """A pool sport keeps a step's pace in tenths of a second per 100 m, not in seconds per km: say it as that (and judge
    nothing by it: what was swum is not compared line by line yet)."""
    try:
        if "SwimPace" not in get_sport(sport).target_kinds():
            return
    except KeyError:
        return
    for st in steps:
        t = st["target"]
        if t.get("by") == "pace":
            st["target"] = {"by": "pace_per_100", "low_s_per_100m": t["low_s_per_km"] / 10,
                            "high_s_per_100m": t["high_s_per_km"] / 10}


def _numbering(steps: Sequence[M.NormStep]) -> Dict[str, Dict[int, int]]:
    """Two ways a workout's steps may be numbered (``wktStepIndex`` refers to a step *definition*, not a round, in Garmin's
    FIT files): ``fit`` (a repeat's children first, then the repeat itself) and ``connect`` (Garmin Connect's
    ``stepOrder`` - 1: the repeat group first, then its children). Keyed by ``id()`` of each step."""
    out: Dict[str, Dict[int, int]] = {"fit": {}, "connect": {}}
    n = {"fit": 0, "connect": 0}

    def walk(nodes: Sequence[M.NormStep]) -> None:
        for s in nodes:
            if s.kind == "repeat":
                out["connect"][id(s)] = n["connect"]
                n["connect"] += 1
                walk(s.steps or [])
                out["fit"][id(s)] = n["fit"]
                n["fit"] += 1
            else:
                for k in n:
                    out[k][id(s)] = n[k]
                    n[k] += 1
    walk(steps)
    return out


def unroll(steps: Sequence[M.NormStep]) -> Tuple[List[Dict[str, Any]], List[Dict[str, int]]]:
    """The steps the watch ran, repeats unrolled: ``[{i, kind, repeat: {n, of} | None, end, target, note}]``, and for
    each the index of its definition in both numberings (``_numbering``), for the lap alignment."""
    nums = _numbering(steps)
    out: List[Dict[str, Any]] = []
    defs: List[Dict[str, int]] = []

    def walk(nodes: Sequence[M.NormStep], rep: Optional[Dict[str, int]]) -> None:
        for s in nodes:
            if s.kind == "repeat":
                count = max(1, int(s.count or 1))
                kids = list(s.steps or [])
                for k in range(count):
                    seq = kids
                    if (k == count - 1 and s.skip_last and kids and kids[-1].kind != "repeat"
                            and kids[-1].step_type in ("rest", "recovery")):
                        seq = kids[:-1]
                    walk(seq, {"n": k + 1, "of": count})
                continue
            out.append({"i": len(out), "kind": s.step_type or "other", "repeat": rep, "end": _end(s),
                        "target": _step_target(s), "note": s.note or None})
            defs.append({k: nums[k][id(s)] for k in nums})
    walk(steps, None)
    return out, defs


# ============================================================================= lap alignment (garmin-format.md)
def _wkt(lap: Dict[str, Any]) -> Optional[int]:
    v = lap.get("wktStepIndex")
    return v if isinstance(v, int) and not isinstance(v, bool) else None


#: The lap ``intensityType`` values (lower case) that agree with a step kind: Garmin may mark a run step ACTIVE and a
#: rest step RECOVERY or the other way round, so those count as agreeing.
_KIND_INTENSITY = {"warmup": {"warmup"}, "cooldown": {"cooldown"}, "interval": {"interval", "active"},
                   "recovery": {"recovery", "rest"}, "rest": {"rest", "recovery"}, "other": {"other", "active"}}
_INTENSITIES = frozenset(x for v in _KIND_INTENSITY.values() for x in v)

Cost = Tuple[int, int]                        # (laps whose intensity contradicts their step's kind, planned steps skipped)


def _paths(idx: List[int], defs: List[int], kinds: List[str], intens: List[Optional[str]]
           ) -> Tuple[Optional[Cost], List[Tuple[int, ...]]]:
    """Every cheapest way to put the laps on the unrolled steps under one numbering (``defs``: each step's index): lap k
    goes to a step j whose index is ``idx[k]``, never before the step of the lap before (the same step again is a step
    split in two laps; a one-step repeat gives several laps of one index, one per round). Cost: laps whose
    ``intensity`` contradicts the step's kind, then the planned steps passed over (before the first lap and between
    laps; the steps after the last lap are a run stopped early, not counted). Answers ``(cost, paths)``, at most two
    paths (two are enough to know a reading is ambiguous); ``(None, [])`` when no way fits."""
    by_idx: Dict[int, List[int]] = {}
    for j, d in enumerate(defs):
        by_idx.setdefault(d, []).append(j)

    def miss(k: int, j: int) -> int:
        fam = _KIND_INTENSITY.get(kinds[j])
        return 1 if intens[k] is not None and fam is not None and intens[k] not in fam else 0

    # state: the lap's step j -> (cost, up to two paths ending there)
    cur: Dict[int, Tuple[Cost, List[Tuple[int, ...]]]] = {j: ((miss(0, j), j), [(j,)]) for j in by_idx.get(idx[0], [])}
    for k in range(1, len(idx)):
        if not cur:
            break
        nxt: Dict[int, Tuple[Cost, List[Tuple[int, ...]]]] = {}
        for j, ((m, s), ps) in cur.items():
            for j2 in by_idx.get(idx[k], []):
                if j2 < j:
                    continue
                c = (m + miss(k, j2), s + max(0, j2 - j - 1))
                got = nxt.get(j2)
                if got is None or c < got[0]:
                    nxt[j2] = (c, [p + (j2,) for p in ps][:2])
                elif c == got[0] and len(got[1]) < 2:
                    nxt[j2] = (c, (got[1] + [p + (j2,) for p in ps])[:2])
        cur = nxt
    if not cur:
        return None, []
    best = min(c for c, _ in cur.values())
    paths = [p for c, ps in cur.values() if c == best for p in ps]
    return best, paths[:2]


def align(laps: List[Dict[str, Any]], steps: List[Dict[str, Any]], defs: List[Dict[str, int]]
          ) -> Tuple[str, Dict[int, List[int]]]:
    """``(how, {step i: [lap positions]})``. ``how``: ``lap_step`` (laps carrying ``wktStepIndex``), ``lap`` (as many laps
    as steps), ``single_step`` (a plan of ONE step run with several laps, e.g. auto-laps: all of them are that step's) or
    ``laps_only`` (no alignment; ``none`` when there are no laps). ``lap`` and ``single_step`` only when no lap carries
    ``wktStepIndex`` (fix pack 2 m12): laps of a workout that don't fit this plan are listed alone.

    ``wktStepIndex`` may be numbered three ways and which one Garmin sends is not known yet (the probe gave names, not
    values): the unrolled step's index (garmin-format.md#activities, the fake's structured run), or the index of the
    step's *definition* (several rounds of a repeat share it) in Garmin's FIT numbering or Garmin Connect's
    ``stepOrder`` (``_numbering``).
    Fix pack 2 R7 (amending "the first numbering that places every lap"): every way of placing the laps under each
    numbering is weighed (``_paths``), and the cheapest wins: first the laps whose ``intensityType`` contradicts the
    step's kind (used only when the laps carry at least two different intensities: a watch that marks every lap ACTIVE
    says nothing), then the planned steps passed over. A run stopped early inside a repeat and a step split in two
    laps (summed) are placed right whatever the numbering; a complete run aligns as before. When two different
    placements are equally cheap, the complete run (one lap per step, in order) wins if it is one of them; otherwise
    (e.g. three laps of a one-step repeat: three rounds, or a split round and the next) the laps are listed alone
    (``laps_only``) rather than guessed. Laps without ``wktStepIndex`` (run after the workout
    ended) are left out of the steps (the record lists them under the steps, fix pack 2 m15)."""
    if not laps:
        return "none", {}
    marked = [(k, _wkt(lap)) for k, lap in enumerate(laps) if _wkt(lap) is not None]
    if marked and steps:
        idx = [x for _, x in marked]
        raw = [laps[k].get("intensityType") for k, _ in marked]
        intens = [x.lower() if isinstance(x, str) and x.lower() in _INTENSITIES else None for x in raw]
        if len({x for x in intens if x is not None}) < 2:
            intens = [None] * len(intens)
        kinds = [st["kind"] for st in steps]
        best: Optional[Cost] = None
        found: List[Tuple[int, ...]] = []
        for numbering in ([list(range(len(steps)))] + [[d[s] for d in defs] for s in ("fit", "connect")]):
            cost, paths = _paths(idx, numbering, kinds, intens)
            if cost is None or (best is not None and cost > best):
                continue
            if best is None or cost < best:
                best, found = cost, []
            found += [p for p in paths if p not in found]
        complete = tuple(range(len(steps)))
        if len(found) > 1 and complete in found:   # a tie that includes the complete run, one lap per step: that one
            found = [complete]
        if len(found) == 1:
            groups: Dict[int, List[int]] = {}
            for (k, _), j in zip(marked, found[0]):
                groups.setdefault(j, []).append(k)
            return "lap_step", groups
    if marked:                                # laps of a workout that don't fit this plan: never placed by count
        return "laps_only", {}
    if steps and len(laps) == len(steps):
        return "lap", {k: [k] for k in range(len(laps))}
    if len(steps) == 1:                       # "6 km easy" as one step, run with 1 km auto-laps: every lap is that step's
        return "single_step", {0: list(range(len(laps)))}
    return "laps_only", {}


def _module(sport: Optional[str]) -> Any:
    try:
        return get_sport(sport) if sport else None
    except KeyError:
        return None


def _judges_power(sport: Optional[str]) -> bool:
    module = _module(sport)
    return module is not None and module.judges_power()


def tells_watts(sport: Optional[str], laps: Sequence[Dict[str, Any]]) -> bool:
    """Whether the laps' watts are told: the sport judges power and the activity has some (all at 0 is no power meter)."""
    return _judges_power(sport) and any((_num(x.get("averagePower")) or 0) > 0 for x in laps)


def lap_metrics(laps: Sequence[Dict[str, Any]], watts: bool = False) -> Dict[str, Any]:
    """One step's (or one lap's) numbers from its laps: sums, duration-weighted averages, maxima. ``watts``
    (``tells_watts``) adds ``avg_power_w``."""
    dist = sum(_num(x.get("distance")) or 0 for x in laps)
    dur = sum(_num(x.get("duration")) or 0 for x in laps)

    def weighted(key: str) -> Optional[float]:
        pairs = [(_num(x.get(key)), _num(x.get("duration")) or 0) for x in laps]
        pairs = [(v, w) for v, w in pairs if v is not None]
        if not pairs:
            return None
        tot = sum(w for _, w in pairs)
        return sum(v * w for v, w in pairs) / tot if tot else sum(v for v, _ in pairs) / len(pairs)

    maxes = [_num(x.get("maxHR")) for x in laps if _num(x.get("maxHR")) is not None]
    gains = [_num(x.get("elevationGain")) for x in laps if _num(x.get("elevationGain")) is not None]
    intens = next((x.get("intensityType") for x in laps if isinstance(x.get("intensityType"), str)), None)
    return {"distance_m": _r1(dist) if dist else None, "duration_s": _r1(dur) if dur else None,
            "avg_s_per_km": pace(dur, dist), "avg_hr": _int(weighted("averageHR")),
            "max_hr": _int(max(maxes)) if maxes else None, "avg_cadence_spm": _int(weighted("averageRunCadence")),
            "elev_gain_m": _r1(sum(gains)) if gains else None,
            "intensity_type": intens.lower() if intens else None,
            "compliance_score": _int(weighted("directWorkoutComplianceScore")),
            **({"avg_power_w": _int(weighted("averagePower"))} if watts else {})}


def in_target(target: Dict[str, Any], m: Dict[str, Any], watts: bool = False, hr_floor: Optional[int] = None) -> Dict[str, Any]:
    """``in_target`` (True / False; None without a target or a value) and how far off: ``off_by_s_per_km`` (+ slower,
    - faster than the pace range) or ``off_by_bpm`` (+ above, - below the HR range); 0 inside, None when n/a. ``watts``
    (``tells_watts``) judges a power target too: ``off_by_w``; without it a power target isn't judged. ``hr_floor``
    (``settings.hr_cap_floor_bpm``): the low Garmin is sent for "stay under", which has none, so nothing is below it."""
    out = {"in_target": None, "off_by_s_per_km": None, "off_by_bpm": None, **({"off_by_w": None} if watts else {})}
    if target.get("by") == "pace":
        v, lo, hi, key = m.get("avg_s_per_km"), target["low_s_per_km"], target["high_s_per_km"], "off_by_s_per_km"
    elif target.get("by") == "hr":
        v, lo, hi, key = m.get("avg_hr"), target["low_bpm"], target["high_bpm"], "off_by_bpm"
    elif target.get("by") == "power" and watts:
        v, lo, hi, key = m.get("avg_power_w"), target["low_w"], target["high_w"], "off_by_w"
    else:
        return out
    if v is None or lo is None or hi is None:
        return out
    if target["by"] == "hr" and lo == hr_floor:
        lo = min(lo, v)
    out["in_target"] = lo <= v <= hi
    out[key] = v - hi if v > hi else v - lo if v < lo else 0
    return out


# ============================================================================= the done side
def done_summary(entry: M.CalendarEntry, row: Optional[Dict[str, Any]], activity: Optional[Dict[str, Any]]
                 ) -> Optional[Dict[str, Any]]:
    """The activity linked to the session, from the cached full activity, else its index row, else ``actual``'s
    headline. None when the session has no link. ``feel`` and ``rpe`` are Garmin's own numbers as it gives them
    (``directWorkoutFeel`` 0-100: 0 very weak … 100 very strong; ``directWorkoutRpe`` 10-100: RPE 1-10 × 10)."""
    a = entry.actual
    if not MA.is_linked(a):
        return None
    return activity_summary(row, activity, a)


def activity_summary(row: Optional[Dict[str, Any]], activity: Optional[Dict[str, Any]],
                     a: Optional[M.Actual] = None, activity_id: Optional[int] = None) -> Dict[str, Any]:
    """The ``done`` block of planned-vs-done.md#the-record for one activity: from the cached full activity, else its
    index row, else the headline of a session's ``actual`` (``a``, when there is one). ``done_summary`` is this for a
    linked session; QoL-22's ``get_activity`` uses it for any activity of the index."""
    s = (activity or {}).get("summary") or {}
    row = row or {}

    def first(*vals: Any) -> Any:
        return next((v for v in vals if v is not None), None)

    dist = first(_num(s.get("distance")), _num(row.get("distance_m")),
                 a.distance_km * 1000 if a is not None and a.distance_km is not None else None)
    dur = first(_num(s.get("duration")), _num(row.get("duration_s")), _num(a.duration_s if a is not None else None))
    counts = {k: v for k in ("sets", "reps") if (v := first(row.get(k), getattr(a, k, None)))}      # WP17: strength
    zones = sorted((z for z in (activity or {}).get("hr_zones") or [] if isinstance(z.get("zoneNumber"), int)),
                   key=lambda z: z["zoneNumber"])
    return {
        "activity_id": a.activity_id if a is not None else (activity_id if activity_id is not None else row.get("id")),
        "name": first(s.get("activityName"), row.get("name")),
        "type": first(s.get("typeKey"), row.get("type"), a.type if a is not None else None),
        "start_local": first(s.get("startTimeLocal"), row.get("start_local"), a.start_time if a is not None else None),
        "detail": row.get("detail") or ("full" if activity else "none"),
        "distance_m": _r1(dist), "duration_s": _r1(dur), "moving_s": _r1(first(s.get("movingDuration"), row.get("moving_s"))),
        "elapsed_s": _r1(s.get("elapsedDuration")), "avg_s_per_km": pace(dur, dist),
        "avg_hr": _int(first(s.get("averageHR"), row.get("avg_hr"), a.avg_hr if a is not None else None)),
        "max_hr": _int(first(s.get("maxHR"), row.get("max_hr"))),
        "avg_cadence_spm": _int(first(s.get("averageRunCadence"), s.get("averageRunningCadenceInStepsPerMinute"))),
        "elev_gain_m": _r1(first(s.get("elevationGain"), row.get("elev_gain_m"))), "elev_loss_m": _r1(s.get("elevationLoss")),
        "avg_power_w": _int(first(s.get("averagePower"), s.get("avgPower"))),
        "training_effect": {"aerobic": first(s.get("trainingEffect"), s.get("aerobicTrainingEffect")),
                            "anaerobic": s.get("anaerobicTrainingEffect")},
        "load": _r1(s.get("activityTrainingLoad")),
        "compliance_score": _int(s.get("directWorkoutComplianceScore")),
        "feel": _int(s.get("directWorkoutFeel")), "rpe": _int(s.get("directWorkoutRpe")),
        "hr_zones_s": [_r1(z.get("secsInZone")) for z in zones] or None,
        "hr_zones_low_bpm": [_int(z.get("zoneLowBoundary")) for z in zones] or None,
        "weather": A.stored_weather((activity or {}).get("weather")) or None,
        "location": {"level": A.activity_location()},
        **counts,
    }


# ============================================================================= the series
def interval_s(t: Sequence[Any]) -> Optional[float]:
    """Seconds between samples, from the ``t`` column (elapsed time, not a sample count): the median step, so a pause
    doesn't change it; one decimal."""
    vals = [float(x) for x in t if isinstance(x, (int, float)) and not isinstance(x, bool)]
    steps = [b - a for a, b in zip(vals, vals[1:]) if b > a]
    return _r1(statistics.median(steps)) if steps else None


def series_link(activity_id: int, activity: Optional[Dict[str, Any]]) -> Optional[Dict[str, Any]]:
    """Where the series is (not inline, planned-vs-done.md#the-record): the columns there are, the sample count,
    ``interval_s`` and the href. None when the activity has no cached series."""
    ser = (activity or {}).get("series") or {}
    t = ser.get("t")
    if not t:
        return None
    return {"available": [k for k in A.SERIES_KEYS if k in ser], "samples": len(t), "interval_s": interval_s(t),
            "href": f"/api/activities/{int(activity_id)}/series"}


_DIGITS = {name: digits for name, _keys, digits in A.SERIES_CHANNELS}
_CUMULATIVE = ("dist_m",)


def series_view(series: Dict[str, List[Any]], channels: Optional[Iterable[str]] = None,
                every: Optional[float] = None) -> Dict[str, Any]:
    """The columns of a cached series (``t`` always first), the ``channels`` asked for (unknown or absent ones left
    out; None = all), optionally averaged over ``every`` seconds: one row per window of ``t`` (``t`` = the window's
    start), each channel the mean of its values there (``dist_m``, cumulative, the last). Answers ``{columns: {...},
    samples, interval_s}``."""
    t = series.get("t") or []
    names = [k for k in A.SERIES_KEYS if k != "t" and k in series and (channels is None or k in set(channels))]
    if not every or every <= 0 or not t:
        cols = {"t": list(t), **{k: list(series[k]) for k in names}}
        return {"columns": cols, "samples": len(t), "interval_s": interval_s(t)}
    buckets: Dict[int, List[int]] = {}
    for i, x in enumerate(t):
        if isinstance(x, (int, float)) and not isinstance(x, bool):
            buckets.setdefault(int(x // every), []).append(i)
    keys = sorted(buckets)
    cols: Dict[str, List[Any]] = {"t": [_r1(k * every) for k in keys]}
    for name in names:
        col = series[name]
        out = []
        for k in keys:
            vals = [col[i] for i in buckets[k] if i < len(col) and isinstance(col[i], (int, float))]
            if not vals:
                out.append(None)
                continue
            v = vals[-1] if name in _CUMULATIVE else sum(vals) / len(vals)
            r = round(float(v), _DIGITS.get(name, 1))
            out.append(int(r) if r == int(r) else r)
        cols[name] = out
    return {"columns": cols, "samples": len(keys), "interval_s": _r1(every)}


# ============================================================================= the record
def _session(entry: M.CalendarEntry, today: dt.date, plan_s: Optional[float],
             read_range: MA.ReadRange = None, plan_km: Optional[float] = None, whole: bool = False) -> Dict[str, Any]:
    a = entry.actual
    return {"id": entry.id, "date": entry.date, "slot": entry.slot, "sport": entry.sport,
            "status": MA.session_status(entry, today, plan_s, read_range, plan_km, whole),
            "match": a.match if a is not None else None,
            "shift_days": a.shift_days if MA.is_linked(a) else None,
            "frozen": bool(entry.frozen), "note": entry.note}


def _span(laps: Sequence[Dict[str, Any]], ks: Sequence[int]) -> Dict[str, Any]:
    """Where a step's laps are on the activity's own clock (stops included): ``{start_s, end_s}``."""
    at = [0.0]
    for x in laps:
        at.append(at[-1] + (_num(x.get("elapsedDuration")) or _num(x.get("duration")) or 0))
    return {"start_s": _r1(at[ks[0]]), "end_s": _r1(at[ks[-1] + 1])}


def own_rows(sport: Optional[str], plan: Optional[Dict[str, Any]], activity: Dict[str, Any]) -> Dict[str, Any]:
    """What a sport with rows of its own (``SportModule.done_rows``) puts in the record in place of the steps and laps;
    ``{}`` for one without."""
    module = _module(sport)
    own = module.done_rows(plan, activity) if module is not None else None
    if own is None:
        return {}
    return {"alignment": "lines", "steps": [], "laps": [],
            **{k: own[k] for k in ("alignment", "lines", "steps", "laps") if k in own}}


def planned_vs_done(ws: M.Workspace, entry: M.CalendarEntry, today: dt.date, *, row: Optional[Dict[str, Any]] = None,
                    activity: Optional[Dict[str, Any]] = None, engine: Optional[Engine] = None,
                    steps: bool = True, read_range: MA.ReadRange = None, whole: bool = False) -> Dict[str, Any]:
    """The planned-vs-done.md#the-record record of one session. ``row`` is the linked activity's index row and
    ``activity`` its cached full activity (``load``), either may be None. ``steps=False`` leaves the step rows out
    (``planned.steps``, ``steps``, ``laps``), as a week or block answer does unless asked. ``read_range``: the days read
    (a past session outside it has no status, not "missed"). ``whole``: it is a leg the watch recorded as one activity
    with the others (``matching.recorded_whole``). A sport that judges power has ``start_s`` and ``end_s`` on its step
    rows (where the step is on the chart, whose time runs on during a stop) and, with watts, ``avg_power_w`` and
    ``off_by_w``."""
    engine = engine or Engine(ws)
    plan = plan_side(engine, entry)
    norm_steps = plan.pop("norm_steps")
    unrolled, defs = unroll(norm_steps)
    _per_100(unrolled, entry.sport)
    done = done_summary(entry, row, activity)
    laps = list((activity or {}).get("laps") or []) if done is not None else []
    how, groups = align(laps, unrolled, defs) if done is not None else ("none", {})
    watts, placed = tells_watts(entry.sport, laps), _judges_power(entry.sport)
    step_rows: List[Dict[str, Any]] = []
    if how in ("lap_step", "lap", "single_step"):
        for st in unrolled:
            ks = groups.get(st["i"], [])
            m = lap_metrics([laps[k] for k in ks], watts) if ks else {}
            step_rows.append({"i": st["i"], "from": how if ks else "none", "laps": ks or None,
                              "distance_m": m.get("distance_m"), "duration_s": m.get("duration_s"),
                              "avg_s_per_km": m.get("avg_s_per_km"), "avg_hr": m.get("avg_hr"),
                              "max_hr": m.get("max_hr"), "avg_cadence_spm": m.get("avg_cadence_spm"),
                              "elev_gain_m": m.get("elev_gain_m"), "intensity_type": m.get("intensity_type"),
                              "compliance_score": m.get("compliance_score"),
                              **in_target(st["target"], m, watts, ws.settings.hr_cap_floor_bpm),
                              **({"avg_power_w": m.get("avg_power_w")} if watts else {}),
                              **(_span(laps, ks) if placed and ks else {})})
    alignment = "steps" if how in ("lap_step", "lap", "single_step") else how
    if alignment == "laps_only" or how == "single_step":
        listed = range(len(laps))
    elif how == "lap_step":                  # fix pack 2 m15: laps outside the workout (a jog home) under the steps
        listed = [k for k, x in enumerate(laps) if _wkt(x) is None]
    else:
        listed = []
    planned = dict(plan)
    planned["steps"] = unrolled
    plan_pace = pace(plan["duration_s_estimate"], (plan["distance_km"] or 0) * 1000)
    diffs = {"distance_m": None, "duration_s": None, "avg_s_per_km": None}
    if done is not None:
        if done["distance_m"] is not None and plan["distance_km"]:
            diffs["distance_m"] = _r1(done["distance_m"] - plan["distance_km"] * 1000)
        if done["duration_s"] is not None and plan["duration_s_estimate"]:
            diffs["duration_s"] = _r1(done["duration_s"] - plan["duration_s_estimate"])
        if done["avg_s_per_km"] is not None and plan_pace is not None:
            diffs["avg_s_per_km"] = done["avg_s_per_km"] - plan_pace
    rec: Dict[str, Any] = {
        "kind": KIND, "schema": SCHEMA,
        "session": _session(entry, today, plan["duration_s_estimate"], read_range, plan["distance_km"], whole),
        "planned": planned, "done": done, "steps": step_rows, "alignment": alignment,
        "laps": [dict(lap_metrics([laps[k]], watts), i=k) for k in listed],
        "differences": diffs,
        "series": series_link(done["activity_id"], activity) if done is not None else None,
    }
    if done is not None and activity is not None:
        rec.update(own_rows(entry.sport, {**plan, "norm_steps": norm_steps, "steps": unrolled, "numbers": defs, "workspace": ws},
                             activity))
    if not steps:
        for k in ("steps", "laps", "lines"):
            rec.pop(k, None)
        rec["planned"].pop("steps")
    return rec


def activity_record(row: Optional[Dict[str, Any]], activity: Optional[Dict[str, Any]], activity_id: int,
                    sport: Optional[str] = None) -> Dict[str, Any]:
    """The record of one activity that no session took (Fix pack 1: the popup of a dashed "extra" chip): the same blocks
    as a session's record, without a plan: ``done`` (``activity_summary``), every lap listed (``alignment`` ``laps_only``,
    ``none`` without laps), no steps, no differences, the series link. Pure; ``row`` / ``activity`` as ``load`` gives them.
    ``sport``: the one that takes the activity (``matching.activity_sport``), None without."""
    laps = list((activity or {}).get("laps") or [])
    watts = tells_watts(sport, laps)
    return {"kind": "activity-record", "schema": SCHEMA, "done": activity_summary(row, activity, activity_id=activity_id),
            "planned": None, "steps": [], "alignment": "laps_only" if laps else "none",
            "laps": [dict(lap_metrics([x], watts), i=k) for k, x in enumerate(laps)], "differences": None,
            "series": series_link(activity_id, activity) if activity else None,
            **(own_rows(sport, None, activity) if activity else {})}


# ============================================================================= the cache, and a week or a block
def load(folder: Any, activity_id: int, index: Optional[Dict[str, Any]] = None
         ) -> Tuple[Optional[Dict[str, Any]], Optional[Dict[str, Any]]]:
    """The index row and the cached full activity of ``activity_id`` (either None when absent or unreadable: the cache
    is disposable). ``index`` saves reading the index again for each session."""
    try:
        idx = index if index is not None else A.read_index(folder)
    except A.CacheError:
        idx = None
    row = next((r for r in (idx or {}).get("activities", []) if r.get("id") == activity_id), None)
    try:
        activity = A.read_activity(folder, activity_id) if folder is not None else None
    except A.CacheError:
        activity = None
    return row, activity


def planned_vs_done_range(ws: M.Workspace, frm: dt.date, to: dt.date, today: dt.date,
                          rows: Sequence[Dict[str, Any]],
                          load_activity: Optional[Callable[[int], Optional[Dict[str, Any]]]] = None,
                          steps: bool = False, read_range: MA.ReadRange = None) -> Dict[str, Any]:
    """A week or a block (planned-vs-done.md#the-record): ``{records: [...], weeks: [...], extras: [...]}`` for the
    sessions dated ``frm``..``to`` and the index ``rows``. ``load_activity(id)`` gives a cached full activity (None:
    records from the index and the headline only). Records leave the steps out unless ``steps``. ``read_range``: the
    days read (``missed`` only inside it)."""
    engine = Engine(ws)
    by_id = {r.get("id"): r for r in rows}
    place, whole = MA.day_places(ws.calendar), MA.recorded_whole(ws.calendar, rows, today)
    entries = sorted((e for e in ws.calendar if frm.isoformat() <= e.date[:10] <= to.isoformat()),
                     key=lambda e: (e.date, MA.SLOT_ORDER.get(e.slot, 1), place[e.id]))
    records, plan_s, plan_km = [], {}, {}
    sports = enabled_keys(ws.profile)
    for e in entries:
        a = e.actual
        aid = a.activity_id if MA.is_linked(a) else None
        rec = planned_vs_done(ws, e, today, row=by_id.get(aid) if aid else None,
                              activity=load_activity(aid) if aid and load_activity else None, engine=engine, steps=steps,
                              read_range=read_range, whole=e.id in whole)
        plan_s[e.id], plan_km[e.id] = rec["planned"]["duration_s_estimate"], rec["planned"]["distance_km"]
        records.append(rec)
    weeks = MA.week_totals(ws.calendar, rows, frm, to, today, plan_s=lambda e: plan_s.get(e.id), read_range=read_range,
                           sports=sports, plan_km=lambda e: plan_km.get(e.id))
    for w in weeks:
        w.pop("by_sport")
    linked = MA.linked_ids(ws.calendar)
    extras = [{**{k: r.get(k) for k in ("id", "name", "type", "start_local", "distance_m", "duration_s", "avg_hr",
                                        "detail")}, **{k: r[k] for k in ("sets", "reps") if k in r}}
              for r in rows if frm.isoformat() <= (MA.activity_day(r) or "") <= to.isoformat()
              and MA.activity_status(r, linked, sports) == "extra"]
    return {"records": records, "weeks": weeks, "extras": extras}
