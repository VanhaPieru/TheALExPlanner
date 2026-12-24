"""A made-up sport that shares nothing with running (WP17 M1a, docs/sports/README.md#rules-for-every-sport): it proves
the core is sport-neutral before bike, swim or strength exist (``tests/test_wp17_core.py``).

- Its sessions are sized by a time (``duration``) and have no km; Fill steps are optional; it knows no pace at all.
- Repeats nest two deep.
- It has a block kind of its own, ``drill``: three rounds of ``reps`` reps with ``time`` rest between them (one round
  inside a repeat), whose steps end on a count.
- Garmin fields of its own on a step (``category``) and on the workout (``fakeGym``), and one zone and type on enabling.

``install(monkeypatch)`` registers it. The JSON schema lists every sport and block kind by name, so a new sport comes
with a schema change; ``install`` makes that change in the copy the store checks with. ``FakeRide`` is the same sport
sized by a time **or** km (what bike needs): one workout serves both.
"""
from __future__ import annotations

import copy

from alex.model import Block, Issue, Workout, WorkoutTemplate, WorkoutType, Zone, HrSpec
from alex.sports.base import (Estimate, Repeat, ResolvedTarget, SportModule, Step, in_block, issue, labelled,
                              workout_label)

STEPS = {"Warm-up": (1, "warmup"), "Cool-down": (2, "cooldown"), "Interval": (3, "interval"), "Recovery": (4, "recovery"),
         "Rest": (5, "rest")}
ROUNDS = 3
REP_SEC = 3                      # one rep of a drill, for the estimate


class FakeSport(SportModule):
    key = "fake"

    def size_kinds(self):
        return ("time",)

    def fill_use(self):
        return "optional"

    def step_types(self):
        return tuple(STEPS)

    def end_kinds(self):
        return ("Time", "Lap button", "Fill")

    def max_repeat_depth(self):
        return 2

    def new_workout_default(self):
        return WorkoutTemplate(type=None, name_pattern="{extras} · {size}", description="", halfway=False,
                               blocks=[Block(id="b1", kind="step", type="Interval", ends="Fill")])

    # ---- enabling
    def default_zones(self):
        return [Zone(key="fake_easy", name="Fake easy", sport="fake", hr=HrSpec("max", 60.0, 70.0))]

    def default_types(self):
        return [WorkoutType(key="fake_day", name="Fake day", sport="fake", color="#112233", quality=True,
                            default_zone="fake_easy")]

    # ---- targets
    def target_kinds(self):
        return ("HR", "None")

    def resolve_zone(self, zone, profile, settings):
        if zone.hr is None or not profile.hr.max:
            return ResolvedTarget(key=zone.key, kind="None")
        return ResolvedTarget(key=zone.key, kind="HR", low=round(zone.hr.low_pct * profile.hr.max / 100),
                              high=round(zone.hr.high_pct * profile.hr.max / 100), mode_from="only_definition")

    def target_text(self, target, units=None):
        return f"{target.low}-{target.high} bpm" if target is not None and target.kind == "HR" else ""

    # ---- its own block kind
    def block_kinds(self):
        return {"drill": ("reps", "time", "note")}

    def expand_block(self, block, context):
        one = [Step(type="Interval", end="reps", value=block.reps, target="none", note=block.note, source=block)]
        if context.in_repeat:
            return one
        rest = Step(type="Rest", end="time", sec=self._rest(block), target="none")
        return [Repeat(ROUNDS, one + [rest], skip_last=context.last)]

    @staticmethod
    def _rest(block):
        from alex.util import parse_mmss
        return parse_mmss(block.time) or 60

    def block_text(self, block, context):
        return f"{block.note or 'Drill'} " + (f"{block.reps}" if context.in_repeat else f"{ROUNDS}×{block.reps}")

    def validate_workout(self, workout, blocks, context):
        from alex.engine import iter_blocks
        out: list[Issue] = []
        for b in iter_blocks(blocks):
            if b.kind == "drill" and not b.reps:
                out.append(issue("error", "workout", workout.id, f"blocks.{b.id}.reps",
                                 labelled(workout_label(workout.name), in_block(b.id, "a drill needs reps"))))
        return out

    # ---- estimates
    def estimate(self, step, target, profile, settings):
        if step.end == "reps":
            return Estimate(sec=step.value * REP_SEC)
        return super().estimate(step, target, profile, settings)

    # ---- Garmin
    def garmin_sport_type(self):
        return {"sportTypeId": 99, "sportTypeKey": "fake_training", "displayOrder": 99}

    def garmin_step_type(self, step_type):
        i, k = STEPS[step_type]
        return {"stepTypeId": i, "stepTypeKey": k, "displayOrder": i}

    def step_type_from_norm(self, step_type):
        return next((t for t, (_, k) in STEPS.items() if k == step_type), "Interval")

    def garmin_step_extras(self, step):
        return {"category": "DRILL"} if isinstance(step.source, Block) and step.source.kind == "drill" else {}

    # ---- frozen days: only a drill ends on a count, so that is what tells its steps
    def step_extras_from_norm(self, step, extras=None):
        return {"category": "DRILL"} if step.end == "reps" else {}

    def block_from_norm(self, step, in_repeat, last):
        if step.kind == "step" and step.end == "reps":
            return Block(kind="drill", reps=int(step.end_value), note=step.note)
        kids = step.steps or []
        if step.kind == "repeat" and step.count == ROUNDS and [c.end for c in kids] == ["reps", "time"]:
            rest = int(kids[1].end_value)
            return Block(kind="drill", reps=int(kids[0].end_value), note=kids[0].note, time=f"{rest // 60}:{rest % 60:02d}")
        return None

    def garmin_workout_extras(self, day):
        return {"fakeGym": True}

    def garmin_activity_types(self):
        return ("fake_training",)


class FakeRide(FakeSport):
    """Sized by a time or by km, at 30 km/h."""

    def size_kinds(self):
        return ("time", "distance")

    def end_kinds(self):
        return ("Distance", "Time", "Lap button", "Fill")

    def estimate(self, step, target, profile, settings):
        got = super().estimate(step, target, profile, settings)
        return Estimate(sec=got.sec or got.km * 120, km=got.km or got.sec / 120)


def schema_with_fake(schema):
    """The workspace schema as the fake sport's own phase would bump it."""
    out = copy.deepcopy(schema)
    out["$defs"]["Sport"]["enum"].append("fake")
    out["$defs"]["Block"]["properties"]["kind"]["enum"].append("drill")
    return out


def install(monkeypatch, module=None):
    """Register the sport for one test; returns the module."""
    from alex import schema_check, sports
    module = module or FakeSport()
    sports._load()
    monkeypatch.setitem(sports._MODULES, module.key, module)
    schema = schema_with_fake(schema_check.load_schema())
    checker = schema_check.Checker(schema)
    monkeypatch.setattr(schema_check, "load_schema", lambda path=None: schema)
    monkeypatch.setattr(schema_check, "_checker", lambda: checker)
    return module


def drill_workout() -> Workout:
    """A warm-up that fills the time, a drill, and two rounds of (a drill and a repeat of two steps): two deep."""
    def step(id_, type_, **kw):
        return Block(id=id_, kind="step", type=type_, **kw)
    return Workout(id="wo_fake", name="Fake circuit", sport="fake", type="fake_day", name_pattern="Circuit{extras} · {size}",
                   description="{size} in the gym", halfway=False, blocks=[
                       step("b1", "Warm-up", ends="Fill"),
                       Block(id="b2", kind="drill", reps=10, time="1:30", note="Squat"),
                       Block(id="b3", kind="repeat", reps=2, blocks=[
                           Block(id="b4", kind="drill", reps=8, note="Row"),
                           Block(id="b5", kind="repeat", reps=3, blocks=[
                               step("b6", "Interval", ends="Time", time="0:30"),
                               step("b7", "Rest", ends="Time", time="0:15", target="none")])])])


class RoundSport(FakeSport):
    """What strength needs (docs/sports/strength.md#a-line): no size to give (a typed duration is allowed), one level of
    repeats, and a round, a repeat holding the sport's own lines."""

    def size_kinds(self):
        return ()

    def session_fields(self, workout=None):
        return ("duration",)

    def max_repeat_depth(self):
        return 1


def round_workout(**kw) -> Workout:
    """Three rounds of two drills."""
    return Workout(**{"id": "wo_round", "name": "Round", "sport": "fake", "type": "fake_day", "name_pattern": "Round{extras}",
                      "halfway": False, "blocks": [Block(id="b1", kind="repeat", reps=3, blocks=[
                          Block(id="b2", kind="drill", reps=10, note="Squat"),
                          Block(id="b3", kind="drill", reps=8, note="Row")])], **kw})
