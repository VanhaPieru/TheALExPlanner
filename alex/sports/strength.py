"""The strength sport (WP17 M2a, docs/sports/strength.md): a workout is a list of exercise lines, written the way the
athlete writes them ("Split squat 2×10/side"), with rounds (the repeat block), rests, a warm-up and a cool-down.

A line is a block of this sport's own kind (``exercise``): it names one of the workspace's *My exercises* and says the
sets, the amount of one set, per side, the load, the rest and a note. ``expand_block`` turns it into steps the engine
builds like any others: a repeat of the exercise step and its rest, or the step alone inside a round. There is no
size, zone, target, km, Fill or halfway: the session's time is the typed duration, else an estimate from the lines.

Garmin (garmin-format.md#strength): a session is pushed like any other, as a strength workout. One with an exercise that
isn't matched with Garmin's list, or whose pair the list doesn't have (Garmin drops such an exercise without a word), is
left out of the push with the reason (``garmin_blocker``) and never stops the others (``stops_the_rest``).
Pure: no I/O.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, replace
from typing import Any, Callable, Dict, Iterator, List, Optional, Sequence, Tuple

from alex.messages import msg as _m, text_of
from alex.model import (Block, Exercise, GarminExercise, Issue, NormStep, Profile, Settings, Workout, WorkoutTemplate,
                        WorkoutType, Workspace)
from alex.sports import garmin_steps
from alex.sports.base import (Estimate, KnownExercise, Line, Node, Repeat, ResolvedTarget, SportModule, Step,
                              WorkoutContext, BlockContext, in_block, issue, labelled, workout_label)
from alex.sports import strength_done
from alex.sports.strength_match import normalise
from alex.sports.strength_paste import AMOUNT_MAX, parse
from alex.util import fmt_mmss, parse_hmm, parse_mmss, rest_message, typed_hmm, valid_rest

GARMIN_SPORT = {"sportTypeId": 5, "sportTypeKey": "strength_training", "displayOrder": 3}
#: The step type of an exercise line's steps (not one the builder offers: lines are blocks of their own kind).
EXERCISE = "Exercise"
STEP_TYPES = ("Warm-up", "Rest", "Cool-down")
GARMIN_STEP = {"Warm-up": (1, "warmup"), "Cool-down": (2, "cooldown"), EXERCISE: (3, "interval"), "Rest": (5, "rest")}
UNITS = ("reps", "s", "min", "m")
LINE_FIELDS = ("exercise", "sets", "length", "unit", "per_side", "load", "rest", "note")
KILOGRAM = {"unitId": 8, "unitKey": "kilogram", "factor": 1000.0}
POUND_KG = 0.45359237
WEIGHT_MAX_KG = 1000                             # a plain weight above this is sent as text
NOTE_MAX = 200                                   # what Garmin keeps of a step's note
#: The duration estimate (sports/strength.md#the-workout-and-the-session), in seconds.
REP_SEC = 3
SET_SEC = 30                                     # a set that ends on the lap button or a distance
LAP_REST_SEC = 45
BETWEEN_LINES_SEC = 30

_WEIGHT = re.compile(r"^\s*(\d+(?:[.,]\d+)?)\s*(kg|lbs?)\s*$", re.IGNORECASE)
_BODYWEIGHT = ("bodyweight", "body weight", "poids du corps")


@dataclass(frozen=True)
class LineValues:
    """A line with everything it takes from its exercise, its workout and the athlete's setting filled in."""
    exercise: Optional[Exercise]
    name: str
    sets: int
    length: Optional[float]
    unit: Optional[str]
    per_side: bool
    load: Optional[str]
    rest: str                                    # "m:ss" | "lap" | "none"
    note: Optional[str]


@dataclass(frozen=True)
class LineSource:
    """What an exercise step was made from (``Step.source``)."""
    exercise: Optional[Exercise]
    per_side: bool
    weight_kg: Optional[float]


def _steps(nodes: Sequence[Node]) -> Iterator[Step]:
    for n in nodes:
        if isinstance(n, Step):
            yield n
        else:
            yield from _steps(n.children)


def exercises_of(ws: Workspace) -> Dict[str, Exercise]:
    return {x.id: x for x in ws.exercises}


def line_values(block: Block, exercise: Optional[Exercise], workout: Optional[Workout] = None,
                settings: Optional[Settings] = None) -> LineValues:
    """``block`` with its defaults: one set, the exercise's per side, the rest of the line, else the workout's, else the
    athlete's, else until the lap button."""
    per_side = block.per_side if block.per_side is not None else bool(exercise and exercise.per_side)
    rest = (block.rest or (workout.rest if workout is not None else None)
            or (settings.rest_between_sets if settings is not None else None) or "lap")
    return LineValues(exercise=exercise, name=exercise.name if exercise else str(block.exercise or ""),
                      sets=int(block.sets or 1), length=block.length, unit=block.unit if block.length else None,
                      per_side=bool(per_side), load=(block.load or "").strip() or None, rest=rest,
                      note=(block.note or "").strip() or None)


def amount_text(v: LineValues) -> str:
    """"2×10/side", "2×30 s", "10 reps", "2 sets", "" (one set until the lap button)."""
    amount = ""
    if v.length is not None:
        unit = v.unit or "reps"
        if unit != "reps":
            amount = f"{v.length:g} {unit}"
        elif v.sets > 1:
            amount = f"{v.length:g}"
        else:
            amount = f"{v.length:g} rep" + ("" if v.length == 1 else "s")
    if v.sets > 1:
        amount = f"{v.sets}×{amount}" if amount else f"{v.sets} sets"
    if v.per_side:
        amount = f"{amount}/side" if amount else "each side"
    return amount


def line_text(v: LineValues) -> str:
    """The line as one text: "Split squat 2×10/side · backpack · knee over the foot · 3 sec down"."""
    head = " ".join(x for x in (v.name, amount_text(v)) if x)
    cue = v.exercise.cue if v.exercise else None
    return " · ".join(x for x in (head, v.load, cue, v.note) if x)


def weight_kg(load: Optional[str]) -> Optional[float]:
    """The kilograms of a load that is a plain weight ("20 kg", "45 lb"), else None."""
    m = _WEIGHT.match(load or "")
    if not m:
        return None
    value = float(m.group(1).replace(",", "."))
    if m.group(2).lower() != "kg":
        value *= POUND_KG
    return round(value, 3) if 0 < value <= WEIGHT_MAX_KG else None


def garmin_name(g: GarminExercise) -> str:
    """Garmin's keys as words, to tell whether the athlete's name says something else."""
    return (g.key or g.category).replace("_", " ").strip().capitalize()


def step_note(v: LineValues, side: Optional[int] = None) -> Optional[str]:
    """The note of a line's step (garmin-format.md#strength): the athlete's name of the exercise when it differs from
    Garmin's, "each side" (a timed hold per side: "side 1", "side 2"), the load as text, a distance, the cue, the line's
    note."""
    g = v.exercise.garmin if v.exercise else None
    parts: List[str] = []
    if g is None or normalise(garmin_name(g)) != normalise(v.name):
        parts.append(v.name)
    if side is not None:
        parts.append(f"side {side}")
    elif v.per_side:
        parts.append("each side")
    if v.load and weight_kg(v.load) is None and normalise(v.load) not in _BODYWEIGHT:
        parts.append(v.load)
    if v.unit == "m" and v.length is not None:
        parts.append(f"{v.length:g} m")
    if v.exercise and v.exercise.cue:
        parts.append(v.exercise.cue)
    if v.note:
        parts.append(v.note)
    return " · ".join(p for p in parts if p) or None


def _amount_problem(block: Block) -> Optional[str]:
    """Why the amount of a line can't be done or timed, None when it can: reps are whole, a time is a second or more."""
    value = block.length
    if value is None:
        return None
    if not isinstance(value, (int, float)) or not 0 < value <= AMOUNT_MAX:
        return _m("strength.length_value", "the amount must be above zero and at most {max}", max=AMOUNT_MAX)
    if block.unit == "reps" and value % 1:
        return _m("strength.reps_whole", "reps must be a whole number")
    if block.unit in ("s", "min") and value * (60 if block.unit == "min" else 1) < 1:
        return _m("strength.time_least", "a time must be at least 1 second")
    return None


class StrengthSport(SportModule):
    """Strength: exercise lines, rounds and rests; sessions are counted in time."""

    key = "strength"

    # ------------------------------------------------------------------ size: a time, never a distance
    def size_kinds(self) -> Tuple[str, ...]:
        return ()

    def session_fields(self, workout: Optional[Workout] = None) -> Tuple[str, ...]:
        return ("duration",)

    def workout_keys(self) -> Tuple[str, ...]:
        return ("duration", "rest")

    def session_seconds(self, day: Any, estimated: float) -> float:
        """A typed duration wins: the session's (or plan day's), else the workout's; else the estimate."""
        for value in (getattr(day.entry, "duration", None), day.workout.duration):
            try:
                typed = parse_hmm(value)
            except ValueError:
                typed = None
            if typed:
                return typed
        return estimated + self._between_lines(day.nodes)

    @staticmethod
    def _between_lines(nodes: Sequence[Node]) -> int:
        def count(ns: Sequence[Node], times: int) -> int:
            total = 0
            for n in ns:
                if isinstance(n, Line):
                    total += times
                elif isinstance(n, Repeat):
                    total += count(n.children, times * int(n.reps))
            return total
        return BETWEEN_LINES_SEC * max(0, count(nodes, 1) - 1)

    def estimate(self, step: Step, target: Optional[ResolvedTarget], profile: Profile, settings: Settings) -> Estimate:
        if step.end == "time":
            return Estimate(sec=step.sec or 0.0)
        if step.type == EXERCISE:
            sides = 2 if getattr(step.source, "per_side", False) else 1
            if step.end == "reps":
                return Estimate(sec=REP_SEC * float(step.value or 0) * sides)
            return Estimate(sec=SET_SEC * sides)
        return Estimate(sec=LAP_REST_SEC if step.type == "Rest" else 0.0)

    def estimate_seconds(self, day: Any) -> float:
        """The estimate of a resolved day, whatever duration is typed (the duration field's placeholder)."""
        def of(n: Node) -> float:
            if isinstance(n, Step):
                return self.estimate(n, None, None, None).sec
            if isinstance(n, Line):
                return sum(of(c) for c in n.children)
            total = sum(of(c) for c in n.children) * int(n.reps)
            return total - (of(n.children[-1]) if n.skip_last and n.children else 0)
        return float(int(sum(of(n) for n in day.nodes) + self._between_lines(day.nodes)))

    # ------------------------------------------------------------------ vocabulary
    def step_types(self) -> Tuple[str, ...]:
        return STEP_TYPES

    def end_kinds(self) -> Tuple[str, ...]:
        return ("Time", "Lap button")

    def units(self) -> Tuple[str, ...]:
        return UNITS

    def new_workout_default(self) -> WorkoutTemplate:
        return WorkoutTemplate(type=None, name_pattern="", description="", fill_min_km=None, halfway=False, blocks=[])

    def default_types(self) -> List[WorkoutType]:
        return [WorkoutType(key="strength", name="Strength", sport=self.key, color="#7A5C9E", quality=False)]

    def type_names(self, lang: str) -> Dict[str, str]:
        return {"strength": "Musculation"} if lang == "fr" else {}

    def closing_step_type(self) -> str:
        return "Cool-down"

    def activity_noun(self) -> str:
        return "strength session"

    # ------------------------------------------------------------------ lines
    def block_kinds(self) -> Dict[str, Tuple[str, ...]]:
        return {"exercise": LINE_FIELDS}

    def uses_exercises(self) -> bool:
        return True

    def paste_lines(self, text: str) -> List[Dict[str, Any]]:
        return [line.as_dict() for line in parse(text)]

    def _values(self, block: Block, context: BlockContext) -> LineValues:
        exercise = exercises_of(context.ws).get(block.exercise or "")
        if exercise is None:
            raise ValueError(_m("strength.unknown_exercise", "unknown exercise '{id}'", id=str(block.exercise)))
        problem = _amount_problem(block)
        if problem:
            raise ValueError(problem)                     # its time could not be worked out, nor written in a file
        return line_values(block, exercise, context.workout, context.ws.settings)

    def expand_block(self, block: Block, context: BlockContext) -> List[Node]:
        """One set per round inside a round; else a repeat of the set and its rest, or the set and its rest once. The
        workout's last line has no rest after its last set (a cool-down or a rest step after it is not a line)."""
        v = self._values(block, context)
        work = self._work_steps(v)
        if context.in_repeat:
            return work
        rest = self._rest_step(v.rest)
        last = context.last or (bool(context.later) and not any(k in ("exercise", "repeat") for k in context.later))
        if v.sets > 1:
            return [Repeat(reps=v.sets, children=work + ([rest] if rest else []), skip_last=bool(rest) and last)]
        return work + ([rest] if rest and not last else [])

    def _work_steps(self, v: LineValues) -> List[Node]:
        """One set: one step, or two for a timed hold per side."""
        timed = v.length is not None and v.unit in ("s", "min")
        source = LineSource(exercise=v.exercise, per_side=v.per_side and not timed, weight_kg=weight_kg(v.load))
        out: List[Node] = []
        for side in ((1, 2) if timed and v.per_side else (None,)):
            step = Step(type=EXERCISE, end="lap", lap_km=0.0, note=step_note(v, side), source=source)
            if v.length is not None and v.unit == "reps":
                step.end, step.lap_km, step.value, step.unit = "reps", None, v.length, "reps"
            elif timed:
                step.end, step.lap_km, step.value, step.unit = "time", None, v.length, v.unit
                step.sec = v.length * (60 if v.unit == "min" else 1)
            out.append(step)
        return out

    @staticmethod
    def _rest_step(rest: str) -> Optional[Step]:
        if rest == "none":
            return None
        if rest == "lap":
            return Step(type="Rest", end="lap", lap_km=0.0)
        sec = parse_mmss(rest)
        return Step(type="Rest", end="time", sec=sec, value=sec, unit="s")

    def block_text(self, block: Block, context: BlockContext) -> str:
        v = self._values(block, context)
        return line_text(replace(v, sets=1) if context.in_repeat else v)

    # ------------------------------------------------------------------ names, texts and what leaves the app
    def own_name(self, workout: Workout, extras: str) -> Optional[str]:
        return workout.name + extras

    def _step_line(self, s: Step) -> str:
        label = fmt_mmss(s.sec) if s.end == "time" else self.lap_text()
        return f"{s.type} {label}" + (f" · {s.note}" if s.note else "")

    def event_lines(self, day: Any) -> Optional[List[str]]:
        """The session one line per line, rounds indented under "3 rounds:". A frozen day has the lines it kept,
        else its summary."""
        kept = getattr(day, "lines", None)
        if kept is not None:
            return list(kept)
        nodes = getattr(day, "nodes", None) or getattr(getattr(day, "day", None), "nodes", None)
        if nodes is None:
            return [p for p in (getattr(day, "summary", "") or "").split(" → ") if p]
        out: List[str] = []
        for n in nodes:
            if isinstance(n, Line):
                out.append(n.text)
            elif isinstance(n, Repeat):
                out.append(f"{n.reps} round" + ("" if n.reps == 1 else "s") + ":")
                out += ["  " + (c.text if isinstance(c, Line) else self._step_line(c)) for c in n.children]
            else:
                out.append(self._step_line(n))
        return out

    def preview_extras(self, day: Any) -> Dict[str, Any]:
        """The estimate (the duration field's placeholder), the lines, and the exercises Garmin's list isn't matched
        with."""
        unmatched: List[Dict[str, str]] = []
        for s in _steps(day.nodes):
            x = getattr(s.source, "exercise", None)
            if x is not None and x.garmin is None and all(u["id"] != x.id for u in unmatched):
                unmatched.append({"id": x.id, "name": x.name})
        return {"estimate_sec": self.estimate_seconds(day), "lines": self.event_lines(day), "unmatched": unmatched}

    # ------------------------------------------------------------------ Garmin
    def garmin_blocker(self, day: Any, known: Optional[KnownExercise] = None) -> Optional[str]:
        """The exercises without a Garmin exercise, else those whose Garmin exercise isn't in Garmin's list."""
        pairs = [(s.source.exercise.name, s.source.exercise.garmin) for s in _steps(day.nodes)
                 if isinstance(s.source, LineSource) and s.source.exercise is not None]
        if not pairs:
            return _m("strength.no_lines", "The workout has no exercise yet")

        def names(bad: Any) -> str:
            return ", ".join(dict.fromkeys(name for name, g in pairs if bad(g)))
        missing = names(lambda g: g is None)
        if missing:
            return _m("strength.no_garmin_exercise", "No Garmin exercise is chosen for {names}: choose one in My "
                      "exercises", names=missing)
        gone = names(lambda g: not known(g.category, g.key)) if known is not None else ""
        if gone:
            return _m("strength.not_in_garmin_list", "Garmin's exercise list doesn't have the exercise chosen for "
                      "{names}: choose another one in My exercises", names=gone)
        return None

    def stops_the_rest(self) -> bool:
        return False                                      # sports/strength.md#rules: strength never blocks a run

    def replaces_phases(self) -> bool:
        return True

    def _work(self, steps: Sequence[NormStep]) -> List[NormStep]:
        """The steps that are a set of an exercise, repeats opened."""
        return [w for n in steps for w in (self._work(n.steps or []) if n.kind == "repeat" else
                                           [n] if self.step_type_from_norm(n.step_type or "other") == EXERCISE else [])]

    def garmin_lost(self, sent: Dict[str, Any], stored: Dict[str, Any]) -> List[str]:
        a, b = self._work(self.normalise_garmin_steps(sent)), self._work(self.normalise_garmin_steps(stored))
        if len(a) != len(b):
            return [_m("strength.steps_lost", "Garmin has {stored} sets where {sent} were sent: look at this workout in "
                       "Garmin Connect", stored=len(b), sent=len(a))]
        lost = [garmin_name(x.exercise) for x, y in zip(a, b) if x.exercise is not None and x.exercise != y.exercise]
        if not lost:
            return []
        return [_m("strength.exercise_lost", "Garmin didn't keep the exercise {names}: choose another one in My "
                   "exercises and push again", names=", ".join(dict.fromkeys(lost)))]

    def garmin_sport_type(self) -> Dict[str, Any]:
        return dict(GARMIN_SPORT)

    def garmin_step_type(self, step_type: str) -> Dict[str, Any]:
        if step_type not in GARMIN_STEP:
            raise ValueError(_m("strength.step_type_one_of", "Step type must be one of {choices}",
                                choices=", ".join(STEP_TYPES)))
        sid, key = GARMIN_STEP[step_type]
        return {"stepTypeId": sid, "stepTypeKey": key, "displayOrder": sid}

    @staticmethod
    def _extras(exercise: Optional[GarminExercise], kg: Optional[float]) -> Dict[str, Any]:
        out: Dict[str, Any] = {}
        if exercise is not None:
            out["category"], out["exerciseName"] = exercise.category, exercise.key
        if kg:
            out["weightValue"], out["weightUnit"] = float(kg), dict(KILOGRAM)
        return out

    def garmin_step_extras(self, step: Step) -> Dict[str, Any]:
        src = step.source
        if not isinstance(src, LineSource):
            return {}
        return self._extras(src.exercise.garmin if src.exercise else None, src.weight_kg)

    def step_extras_from_norm(self, step: NormStep, extras: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
        return self._extras(step.exercise, step.weight_kg)

    def normalise_garmin_steps(self, payload: Dict[str, Any]) -> List[NormStep]:
        """The neutral reader plus the exercise and the weight of the work steps. A warm-up, rest or cool-down has no
        exercise here, whatever Garmin's website adds to one."""
        def step(st: Dict[str, Any]) -> NormStep:
            n = garmin_steps.read_step(st)
            if n.step_type in ("warmup", "cooldown", "rest"):
                return n
            if st.get("category"):
                n.exercise = GarminExercise(category=st["category"], key=st.get("exerciseName") or None)
            value = st.get("weightValue")
            if value and value > 0:
                unit = (st.get("weightUnit") or {}).get("unitKey")
                n.weight_kg = round(value * (POUND_KG if unit == "pound" else 1), 3)
            return n
        return garmin_steps.walk(payload, step)

    def garmin_activity_types(self) -> Tuple[str, ...]:
        return ("strength_training",)

    # -------------------------------------------------------------- a done session (docs/planned-vs-done.md#strength)
    def detail_calls(self) -> Sequence[Tuple[str, str, Callable[[Any], Any]]]:
        return (("sets", "get_activity_exercise_sets", strength_done.keep),)

    def done_rows(self, plan: Optional[Dict[str, Any]], activity: Dict[str, Any]) -> Optional[Dict[str, Any]]:
        ws = (plan or {}).get("workspace")
        return strength_done.rows(plan, activity, lambda steps: self._planned_line(ws, steps))

    def _planned_line(self, ws: Workspace, steps: Sequence[NormStep]) -> Tuple[str, Dict[str, Any]]:
        """The name of a line and what it asked of one set: ``{reps | s | m, per_side, load, load_kg}``. A load in words is
        in the step's note, where only the lines that name one can tell it from the note's other words."""
        named = {x.id: x for x in ws.exercises}
        b = self._blocks_of(steps, list(named.values()), named)[0]
        x = named[b.exercise or ""]
        out: Dict[str, Any] = {}
        if b.length:
            unit, value = ("s", b.length * 60) if b.unit == "min" else (b.unit or "reps", b.length)
            out[unit] = int(value) if value == int(value) else value
        if b.per_side if b.per_side is not None else x.per_side:
            out["per_side"] = True
        kg, noted = steps[0].weight_kg, [normalise(p) for p in (b.note or "").split(" · ")]

        def sent(load: str) -> bool:
            return weight_kg(load) == kg if kg else weight_kg(load) is None and normalise(load) in noted
        typed = next((v for v in self._loads(ws, x.id) if sent(v)), None)
        if typed or kg:
            out["load"] = typed or f"{kg:g} kg"
        if kg:
            out["load_kg"] = kg
        return x.name, out

    @staticmethod
    def _loads(ws: Workspace, exercise: str) -> Iterator[str]:
        """Every load typed for an exercise: in a workout's lines, a day's own lines and what a day changes of them."""
        mine = set()

        def of(blocks: Sequence[Block]) -> Iterator[str]:
            for b in blocks:
                yield from of(b.blocks or [])
                if b.kind == "exercise" and b.exercise == exercise:
                    mine.add(b.id)
                    if b.load:
                        yield b.load.strip()
        for w in ws.workouts:
            yield from of(w.blocks)
        for e in ws.calendar:
            yield from of([a.block for a in e.added] + (e.local_blocks or []))
            yield from (o.load.strip() for k, o in e.overrides.items() if k in mine and o.load)

    # ------------------------------------------------------------------ frozen days back into blocks
    def step_type_from_norm(self, step_type: str) -> str:
        return {"warmup": "Warm-up", "cooldown": "Cool-down", "rest": "Rest", "recovery": "Rest"}.get(step_type, EXERCISE)

    def blocks_from_snapshot(self, ws: Workspace, steps: Sequence[NormStep], target_key: Any,
                             extras: Optional[Dict[str, Any]] = None) -> List[Block]:
        return self._blocks_of(steps, ws.exercises)

    def lines_from_norm(self, ws: Workspace, steps: Sequence[NormStep],
                        extras: Optional[Dict[str, Any]] = None) -> Optional[List[str]]:
        """The lines the steps still tell, with the names and cues of then: an exercise renamed since has Garmin's name,
        and what it was called stays in the note."""
        named = {x.id: replace(x, cue=None) for x in ws.exercises}
        blocks = self._blocks_of(steps, list(named.values()), named)

        def text(b: Block) -> str:
            if b.kind == "exercise":
                return line_text(line_values(b, named[b.exercise or ""]))
            return f"{b.type} {b.time or self.lap_text()}" + (f" · {b.note}" if b.note else "")
        out: List[str] = []
        for b in blocks:
            if b.kind == "repeat":
                out.append(f"{b.reps} round" + ("" if b.reps == 1 else "s") + ":")
                out += ["  " + text(c) for c in b.blocks or []]
            else:
                out.append(text(b))
        return out

    def seconds_from_norm(self, steps: Sequence[NormStep], profile: Optional[Profile] = None) -> Optional[float]:
        """``estimate_seconds`` from the steps."""
        def of(n: NormStep) -> float:
            if n.kind == "repeat":
                inner = n.steps or []
                return sum(of(c) for c in inner) * int(n.count or 1) - (of(inner[-1]) if n.skip_last and inner else 0)
            if n.end == "time":
                return float(n.end_value or 0)
            kind = self.step_type_from_norm(n.step_type or "other")
            if kind != EXERCISE:
                return LAP_REST_SEC if kind == "Rest" else 0
            sides = 2 if "each side" in (n.note or "").split(" · ") else 1
            return (REP_SEC * float(n.end_value or 0) if n.end == "reps" else SET_SEC) * sides

        def count(blocks: Sequence[Block], times: int) -> int:
            return sum(count(b.blocks or [], times * int(b.reps or 1)) if b.kind == "repeat" else
                       times if b.kind == "exercise" else 0 for b in blocks)
        lines = count(self._blocks_of(steps, [], {}), 1)
        return float(int(sum(of(n) for n in steps) + BETWEEN_LINES_SEC * max(0, lines - 1)))

    def _blocks_of(self, steps: Sequence[NormStep], exercises: Sequence[Exercise],
                   made: Optional[Dict[str, Exercise]] = None) -> List[Block]:
        """A frozen day's steps as lines again: the exercise is found by the name at the head of the note, else by its
        Garmin pair. A text load isn't told apart from the line's note any more: it stays in the note. One that isn't
        there raises ``ValueError``; with ``made``, it is added there under Garmin's name, and so is one found by its
        pair that has a name of its own now."""
        by_name = {normalise(x.name): x for x in exercises}
        by_pair: Dict[Tuple[str, Optional[str]], Exercise] = {}
        for x in exercises:
            if x.garmin is not None:
                by_pair.setdefault((x.garmin.category, x.garmin.key), x)
        n_id = [0]

        def bid() -> str:
            n_id[0] += 1
            return f"b{n_id[0]}"

        def is_work(n: NormStep) -> bool:
            return n.kind == "step" and self.step_type_from_norm(n.step_type or "other") == EXERCISE

        def rest_of(n: Optional[NormStep]) -> str:
            if n is None:
                return "none"
            sec = int(round(n.end_value or 0))
            return fmt_mmss(sec) if n.end == "time" and sec else "lap"

        def line(n: NormStep, sides: bool) -> Block:
            parts = [p for p in (n.note or "").split(" · ") if p]
            x = by_name.get(normalise(parts[0])) if parts else None
            if x is not None:
                parts = parts[1:]
            elif n.exercise is not None:
                x = by_pair.get((n.exercise.category, n.exercise.key))
                if made is not None and x is not None and normalise(x.name) != normalise(garmin_name(n.exercise)):
                    x = None
            if x is None and made is not None:
                name = garmin_name(n.exercise) if n.exercise is not None else parts.pop(0) if parts else "?"
                x = Exercise(id=f"?{len(made)}", name=name, sport=self.key)
                made[x.id] = x
            if x is None:
                raise ValueError(_m("strength.snapshot_exercise", "an exercise of this day isn't in My exercises any "
                                    "more ({name})", name=(n.note or "") or (n.exercise.category if n.exercise else "?")))
            b = Block(id=bid(), kind="exercise", exercise=x.id)
            per_side = sides or "each side" in parts
            parts = [p for p in parts if p not in ("each side", "side 1", "side 2", x.cue)]
            if n.end == "reps" and n.end_value:
                b.length, b.unit = n.end_value, "reps"
            elif n.end == "time" and n.end_value:
                sec = int(round(n.end_value))
                b.length, b.unit = (sec // 60, "min") if sec >= 60 and sec % 60 == 0 else (sec, "s")
            else:
                for p in list(parts):
                    m = re.fullmatch(r"(\d+(?:\.\d+)?) m", p)
                    if m:
                        b.length, b.unit = float(m.group(1)), "m"
                        parts.remove(p)
                        break
            if per_side != bool(x.per_side):
                b.per_side = per_side
            if n.weight_kg:
                b.load = f"{n.weight_kg:g} kg"
            b.note = " · ".join(parts) or None
            return b

        def group(items: Sequence[NormStep]) -> Optional[Tuple[NormStep, bool, Optional[NormStep]]]:
            """``items`` as one set of one line: (its step, timed per side, its rest), else None."""
            rest = items[-1] if len(items) > 1 and items[-1].kind == "step" and items[-1].step_type == "rest" else None
            work = items[:-1] if rest is not None else items
            if len(work) == 1 and is_work(work[0]):
                return work[0], False, rest
            if (len(work) == 2 and all(is_work(w) for w in work) and "side 1" in (work[0].note or "")
                    and "side 2" in (work[1].note or "")):
                return work[0], True, rest
            return None

        def plain(n: NormStep) -> Block:
            b = Block(id=bid(), kind="step", type=self.step_type_from_norm(n.step_type or "other"), note=n.note or None)
            sec = int(round(n.end_value or 0))
            if n.end == "time" and sec:
                b.ends, b.time = "Time", fmt_mmss(sec)
            else:
                b.ends = "Lap button"
            return b

        def convert(items: Sequence[NormStep], in_round: bool) -> List[Block]:
            out: List[Block] = []
            i = 0
            while i < len(items):
                n = items[i]
                if n.kind == "repeat":
                    g = None if in_round else group(n.steps or [])
                    if g is not None:
                        b = line(g[0], g[1])
                        b.sets, b.rest = int(n.count or 1), rest_of(g[2])
                        out.append(b)
                    else:
                        b = Block(id=bid(), kind="repeat", reps=int(n.count or 1),
                                  skip_last=bool(n.skip_last) or None)
                        b.blocks = convert(n.steps or [], True)
                        out.append(b)
                    i += 1
                    continue
                if not is_work(n):
                    out.append(plain(n))
                    i += 1
                    continue
                sides = (i + 1 < len(items) and "side 1" in (n.note or "") and is_work(items[i + 1])
                         and "side 2" in (items[i + 1].note or ""))
                b = line(n, sides)
                i += 2 if sides else 1
                if not in_round:
                    after = items[i] if i < len(items) else None
                    if after is not None and after.kind == "step" and after.step_type == "rest":
                        b.rest = rest_of(after)
                        i += 1
                    elif after is not None:
                        b.rest = "none"
                out.append(b)
            return out
        return convert(steps, False)

    # ------------------------------------------------------------------ validation
    def workout_refs(self, ws: Workspace) -> Any:
        return exercises_of(ws)

    def validate_workout(self, workout: Workout, blocks: Sequence[Block], context: WorkoutContext) -> List[Issue]:
        out: List[Issue] = []
        exercises: Dict[str, Exercise] = context.refs or {}
        label = workout_label(workout.name or workout.id)

        def add(severity: str, b: Block, field: Optional[str], msg: str) -> None:
            out.append(issue(severity, "workout", workout.id, f"blocks.{b.id}" + (f".{field}" if field else ""),
                             labelled(label, in_block(b.id, msg))))

        if workout.duration is not None:
            try:
                typed_hmm(workout.duration)
            except ValueError as e:
                out.append(issue("error", "workout", workout.id, "duration", labelled(label, text_of(e))))
        if workout.rest is not None and not valid_rest(workout.rest):
            out.append(issue("error", "workout", workout.id, "rest", labelled(label, rest_message(workout.rest))))

        def line(b: Block, in_round: bool) -> None:
            x = exercises.get(b.exercise or "")
            if x is None:
                add("error", b, "exercise", _m("strength.unknown_exercise", "unknown exercise '{id}'",
                                               id=str(b.exercise or "")))
            if b.sets is not None and (not isinstance(b.sets, int) or isinstance(b.sets, bool) or b.sets < 1):
                add("error", b, "sets", _m("strength.sets_value", "Sets must be a whole number of at least 1"))
            elif in_round and (b.sets or 1) > 1:
                add("error", b, "sets", _m("strength.sets_in_round", "a line in a round is one set per round: change the "
                                           "rounds instead"))
            ok = True
            problem = _amount_problem(b)
            if problem:
                add("error", b, "length", problem)
                ok = False
            if b.unit is not None and b.unit not in UNITS:
                add("error", b, "unit", _m("strength.unit_one_of", "Unit must be one of {choices}",
                                           choices=", ".join(UNITS)))
                ok = False
            elif (b.length is None) != (b.unit is None):
                add("error", b, "unit" if b.unit is None else "length",
                    _m("strength.amount_and_unit", "give both an amount and its unit, or neither"))
                ok = False
            if b.rest is not None and not valid_rest(b.rest, none=True):
                add("error", b, "rest", rest_message(b.rest, none=True))
                ok = False
            elif b.rest is not None and in_round:
                add("warning", b, "rest", _m("strength.rest_in_round", "a line's own rest isn't used in a round: add a "
                                             "Rest step to the round"))
            if x is not None and ok:
                note = step_note(line_values(b, x))
                if note and len(note) > NOTE_MAX:
                    add("warning", b, "note", _m("strength.note_long", "the watch note is longer than {max} characters "
                                                 "and will be cut", max=NOTE_MAX))

        def walk(bl: Sequence[Block], level: int) -> None:
            for b in bl:
                if b.kind == "repeat":
                    if level + 1 > self.max_repeat_depth():
                        add("error", b, None, _m("strength.round_in_round", "a round can't be inside a round"))
                    walk(b.blocks or [], level + 1)
                elif b.kind == "set":
                    add("error", b, "kind", _m("strength.no_sets", "strength workouts have exercise lines, not sets"))
                elif b.kind == "exercise":
                    line(b, level > 0)
                elif b.kind == "step":
                    if b.type not in STEP_TYPES:
                        add("error", b, "type", _m("strength.step_type_one_of", "Step type must be one of {choices}",
                                                   choices=", ".join(STEP_TYPES)))
                    elif level > 0 and b.type != "Rest":
                        add("error", b, "type", _m("strength.round_holds", "a round holds exercise lines and rests only"))
        walk(blocks, 0)
        return out
