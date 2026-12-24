"""A done strength session, set by set (WP17 M7 D4, docs/planned-vs-done.md#strength): what is kept of the sets of an
activity, which line of the plan each set belongs to, and the rows the record gets (``SportModule.done_rows``).

**Nobody has read a real answer's values yet** (only its field names, docs/garmin-format.md): everything here
takes any shape. What isn't sure is one constant or one function: the unit of a weight (``GARMIN_WEIGHT_KG``), the unit of
a duration (``_seconds_in``), how the sets number the steps of the workout (``_place``).

A row is one exercise line, never judged: ``{i, name, planned: {sets, reps | s | m, per_side, load, load_kg}, of, sets:
[{reps, s, kg}]}``. ``of`` counts the sets the watch had (a hold per side is two), ``reps`` None is a set the watch didn't
count. ``{i, other: true, sets}``: the sets of no line. When the sets don't fit the plan, or without one, each is a row of
its own (``{i, sets: [one]}``) and the alignment is ``sets_only``. ``load_unknown``: the watch kept a weight whose unit isn't
known, so it isn't given. Pure: no I/O.
"""
from __future__ import annotations

from typing import Any, Callable, Dict, List, Optional, Sequence, Tuple

from alex import activities as A
from alex.model import NormStep

#: What the cache keeps of a set, as Garmin gives it: never its start time, never the watch's guesses of the exercise.
SET_KEYS = ("setType", "duration", "repetitionCount", "weight", "wktStepIndex")
#: The kilograms in one unit of a set's ``weight``: 0.001 if it is in grams, 1 if in kg. None: not known until a real answer
#: has been looked at (``dev/garmin_probe.py --type strength``), and no done weight is shown.
GARMIN_WEIGHT_KG: Optional[float] = None
#: The planned steps that aren't a set of an exercise. A set can be done on the first two, never on a rest.
RESTS = ("rest", "recovery")
NOT_LINES = ("warmup", "cooldown") + RESTS

#: What a line of the plan says of its step (or its two steps, a hold per side): ``(name, planned)``.
Describe = Callable[[Sequence[NormStep]], Tuple[str, Dict[str, Any]]]


def keep(answer: Any) -> Optional[List[Dict[str, Any]]]:
    """The sets of Garmin's ``exerciseSets`` answer through the whitelist; ``[]`` when it says there are none, None (never
    read) for an answer of another shape."""
    if not isinstance(answer, dict) or "exerciseSets" not in answer:
        return None
    sets = answer["exerciseSets"]
    if sets is None:
        return []
    return A.pick(sets, SET_KEYS) if isinstance(sets, list) else None


def _num(v: Any) -> Optional[float]:
    return float(v) if isinstance(v, (int, float)) and not isinstance(v, bool) and v == v and abs(v) < 1e9 else None


def _whole(v: Any) -> Optional[int]:
    n = _num(v)
    return int(n) if n is not None and n == int(n) and n >= 0 else None


def _seconds_in(rows: Sequence[Dict[str, Any]], activity: Dict[str, Any]) -> float:
    """The seconds in one unit of a set's ``duration``: Garmin gives seconds elsewhere, but thousandths for the sets of the
    list row. All the sets together can't last ten times the activity."""
    summary = activity.get("summary") if isinstance(activity.get("summary"), dict) else {}
    whole = max((_num(summary.get(k)) or 0) for k in ("elapsedDuration", "duration"))
    return 0.001 if whole and sum(_num(x.get("duration")) or 0 for x in rows) > 10 * whole else 1


def _sets(activity: Dict[str, Any]) -> Optional[List[Dict[str, Any]]]:
    """The sets done, in the answer's order, None when they were never read: ``{step, reps, s, kg?, load_unknown?}``."""
    raw = activity.get("sets")
    if not isinstance(raw, list):
        return None
    rows = [x for x in raw if isinstance(x, dict)]
    unit = _seconds_in(rows, activity)
    out = []
    for x in rows:
        if str(x.get("setType") or "").upper() == "REST":
            continue
        secs, weight = _num(x.get("duration")), _num(x.get("weight"))
        one: Dict[str, Any] = {"step": _whole(x.get("wktStepIndex")), "reps": _whole(x.get("repetitionCount")) or None,
                               "s": int(round(secs * unit)) if secs and secs > 0 else None}
        if weight and weight > 0:
            one.update({"load_unknown": True} if GARMIN_WEIGHT_KG is None else {"kg": round(weight * GARMIN_WEIGHT_KG, 2)})
        out.append(one)
    return out


def _lines(steps: Sequence[NormStep]) -> List[List[NormStep]]:
    """The exercise lines of the plan in order, each its step, or the two of a hold done on side 1 then side 2."""
    out: List[List[NormStep]] = []

    def walk(nodes: Sequence[NormStep]) -> None:
        before: Optional[NormStep] = None
        for n in nodes:
            if n.kind == "repeat":
                walk(n.steps or [])
            elif (n.step_type or "other") not in NOT_LINES:
                if before is not None and "side 1" in (before.note or "") and "side 2" in (n.note or ""):
                    out[-1].append(n)
                    before = None
                    continue
                out.append([n])
                before = n
                continue
            before = None
    walk(steps)
    return out


def _place(steps: Sequence[Dict[str, Any]], numbers: Sequence[Dict[str, int]], line_of: Dict[int, int],
           sets: Sequence[Dict[str, Any]]) -> Optional[List[Optional[int]]]:
    """The line of each set (None: of no line), None when the sets don't fit the plan or fit it in two ways. The numbers of
    the sets are those of the workout's steps, a round's sets sharing one (the two numberings of ``planned_done``), or, when
    none comes twice, those of the steps laid out. ``line_of``: a step's ``fit`` number -> its line."""
    seen = [s["step"] for s in sets if s["step"] is not None]
    if not seen:
        return None
    readings = [{n[key]: k for k, n in enumerate(numbers)} for key in ("fit", "connect")]
    if len(set(seen)) == len(seen):
        readings.append({k: k for k in range(len(steps))})
    found: List[List[Optional[int]]] = []
    for at in readings:
        if any(x not in at or steps[at[x]]["kind"] in RESTS for x in seen):
            continue
        lines = [None if s["step"] is None else line_of.get(numbers[at[s["step"]]]["fit"]) for s in sets]
        if lines not in found:
            found.append(lines)
    return found[0] if len(found) == 1 else None


def _said(sets: Sequence[Dict[str, Any]]) -> Dict[str, Any]:
    """The sets of a row as the record gives them."""
    return {"sets": [{k: s[k] for k in ("reps", "s", "kg") if k in s} for s in sets],
            **({"load_unknown": True} if any(s.get("load_unknown") for s in sets) else {})}


def rows(plan: Optional[Dict[str, Any]], activity: Dict[str, Any], describe: Describe) -> Optional[Dict[str, Any]]:
    """``SportModule.done_rows`` of strength: None when the sets were never read, no line when there are none."""
    sets = _sets(activity)
    if sets is None:
        return None
    if not sets:
        return {"lines": []}
    lines = _lines((plan or {}).get("norm_steps") or [])
    steps, numbers = (plan or {}).get("steps") or [], (plan or {}).get("numbers") or []
    # the plan's steps in order, once each: the same steps as those of ``lines``
    own = list(dict.fromkeys(n["fit"] for st, n in zip(steps, numbers) if st["kind"] not in NOT_LINES))
    each = [k for k, line in enumerate(lines) for _ in line]
    placed = _place(steps, numbers, dict(zip(own, each)), sets) if lines and len(own) == len(each) else None
    if placed is None:
        return {"alignment": "sets_only", "lines": [{"i": k, **_said([s])} for k, s in enumerate(sets)]}
    times = [n["fit"] for n in numbers]
    out: List[Dict[str, Any]] = []
    for k, line in enumerate(lines):
        first = each.index(k)
        name, planned = describe(line)
        out.append({"i": k, "name": name, "planned": {"sets": times.count(own[first]), **planned},
                    "of": sum(times.count(x) for x in own[first:first + len(line)]),
                    **_said([s for s, at in zip(sets, placed) if at == k])})
    rest = [s for s, at in zip(sets, placed) if at is None]
    if rest:
        out.append({"i": len(out), "other": True, **_said(rest)})
    return {"lines": out}
