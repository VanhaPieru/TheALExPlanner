"""Garmin workout JSON -> normalised steps (``model.NormStep``), for any sport (WP17 M1a, docs/sports/README.md#in-python,
docs/garmin-format.md#steps-and-repeats).

``walk`` is the shape every Garmin workout has (segments, repeat groups, steps), given how to read one step; the run
module reads its steps its own way with it. ``read`` is the neutral reader: a workout of a sport without a module (a
ride kept in a backup, a yoga flow in the account list) is read by what its JSON says, not by running's rules, and a
module uses it until it has a reason not to (``SportModule.normalise_garmin_steps``). What a normalised step has no
word for (a heart-rate zone number, % of FTP, a power curve, an effort, an exercise) is left out, never guessed: an end
the app doesn't know is "open", a target it doesn't know is "none".

Connect keeps values from earlier edits (an ``endConditionValue`` on a lap-button step, a ``targetValueTwo`` without a
target), so only the fields the condition or the target uses are read. Pure, no I/O.
"""
from __future__ import annotations

from typing import Any, Callable, Dict, List, Optional, Sequence, Tuple

from alex.model import NormStep, NormTarget

#: Garmin step types -> the normalised ones. Swim calls its work steps "main".
STEP_TYPES = {"warmup": "warmup", "cooldown": "cooldown", "interval": "interval", "main": "interval",
              "recovery": "recovery", "rest": "rest"}
#: End conditions with a value the app has a word for -> the normalised end.
ENDS = {"distance": "distance", "time": "time", "fixed.rest": "time", "reps": "reps"}
YARD_M = 0.9144


def _key(st: Dict[str, Any], field: str, name: str) -> Optional[str]:
    v = st.get(field)
    return v.get(name) if isinstance(v, dict) else None


def step_type(st: Dict[str, Any]) -> str:
    """The normalised type of a step ("other" when Garmin gives none the app knows)."""
    key = _key(st, "stepType", "stepTypeKey")
    if not key:
        # Garmin's website saves a run's "Recover" step with no step type, as the exercise WALK (Dec 2026)
        return "recovery" if st.get("exerciseName") == "WALK" else "other"
    return STEP_TYPES.get(key, "other")


def _end(st: Dict[str, Any]) -> Tuple[str, Optional[float]]:
    key = _key(st, "endCondition", "conditionTypeKey")
    if key == "lap.button":
        return "lap", None                                   # its value is always a leftover
    val = st.get("endConditionValue")
    if key not in ENDS or val is None:
        return "open", None
    if key == "distance" and _key(st, "preferredEndConditionUnit", "unitKey") == "yard":
        val = val * YARD_M                                    # a yard pool's lengths are in yards
    return ENDS[key], round(val)


def _range(key: Optional[str], one: Optional[float], two: Optional[float], unit: Optional[str]) -> Optional[NormTarget]:
    """The target of one ``targetType`` and its values; a single value is both ends. None when there is nothing to read
    (no target, a zone number, a kind without a word)."""
    if one is None or key is None:
        return None
    two = one if two is None else two
    if key == "pace.zone":
        if not (one and two):
            return None
        name, a, b = "pace", round(1000 / one), round(1000 / two)       # m/s -> s/km
    elif key == "heart.rate.zone":
        name, a, b = "hr", round(one), round(two)
    elif key == "power.zone" and unit != "percent":
        name, a, b = "power", round(one), round(two)
    elif key == "cadence":
        name, a, b = "cadence", round(one), round(two)
    elif key == "speed.zone":
        name, a, b = "speed", round(one * 3.6, 1), round(two * 3.6, 1)  # m/s -> km/h
    else:
        return None
    return NormTarget(type=name, low=min(a, b), high=max(a, b))


def secondary_target(st: Dict[str, Any]) -> Optional[NormTarget]:
    """The step's second target (a ride's cadence beside its power), None when there is nothing to read."""
    return _range(_key(st, "secondaryTargetType", "workoutTargetTypeKey"), st.get("secondaryTargetValueOne"),
                  st.get("secondaryTargetValueTwo"), _key(st, "secondaryTargetValueUnit", "unitKey"))


def target(st: Dict[str, Any]) -> NormTarget:
    """What the step sends: its target, else the secondary one (a pool swim's target is always there)."""
    first = _key(st, "targetType", "workoutTargetTypeKey")
    if first in (None, "no.target"):
        found = secondary_target(st)
    else:
        found = _range(first, st.get("targetValueOne"), st.get("targetValueTwo"), _key(st, "targetValueUnit", "unitKey"))
    return found or NormTarget(type="none")


def read_step(st: Dict[str, Any]) -> NormStep:
    end, value = _end(st)
    return NormStep(kind="step", step_type=step_type(st), end=end, end_value=value, target=target(st),
                    note=st.get("description") or None)


def read_repeat(st: Dict[str, Any], steps: List[NormStep]) -> NormStep:
    """A repeat group. HIIT's time round has no count: it repeats until its time is over (``end`` "time")."""
    n = st.get("numberOfIterations")
    out = NormStep(kind="repeat", count=int(n) if n else None, skip_last=bool(st.get("skipLastRestStep")), steps=steps)
    if not n and _key(st, "endCondition", "conditionTypeKey") == "time":
        out.end, out.end_value = "time", round(st.get("endConditionValue") or 0)
    return out


def walk(payload: Dict[str, Any], step: Callable[[Dict[str, Any]], NormStep],
         repeat: Callable[[Dict[str, Any], List[NormStep]], NormStep] = read_repeat) -> List[NormStep]:
    """Every step of a workout, its segments one after the other, repeats nested."""
    def steps_of(items: Sequence[Dict[str, Any]]) -> List[NormStep]:
        return [repeat(st, steps_of(st.get("workoutSteps") or [])) if st.get("type") == "RepeatGroupDTO" else step(st)
                for st in items]
    out: List[NormStep] = []
    for seg in payload.get("workoutSegments") or []:
        out += steps_of(seg.get("workoutSteps") or [])
    return out


def read(payload: Dict[str, Any]) -> List[NormStep]:
    """The neutral reader (see the module docstring)."""
    return walk(payload, read_step)
