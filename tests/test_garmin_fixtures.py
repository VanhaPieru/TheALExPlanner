"""The scrubbed Garmin workouts of fixtures/garmin/ (dev/garmin_fixtures.py, tests/README.md#shared-pieces): each
loads, holds nothing personal (the repo is meant to become public) and holds what the research says it does."""
from __future__ import annotations

import json
import re
from pathlib import Path

import pytest

FOLDER = Path(__file__).resolve().parent / "fixtures" / "garmin"

SPORTS = {
    "running": "running", "cycling": "cycling", "swimming": "swimming", "strength_training": "strength_training",
    "multi_sport": "multi_sport", "cardio_training": "cardio_training", "hiit": "hiit", "yoga": "yoga",
    "pilates": "pilates", "mobility": "mobility", "rucking": "rucking", "other": "other",
    "cycling_handbuilt": "cycling", "swimming_handbuilt": "swimming", "multi_sport_handbuilt": "multi_sport",
    "strength_training_library": "strength_training",
}
TYPES = "workout_types"

PERSONAL_KEY = re.compile(r"owner|author|profile|image|url|uuid|displayname|fullname|consumer|sharedwith", re.I)
ID_KEY = re.compile(r"(Id|Pk|ID)$|^id$")
UUID = re.compile(r"[0-9a-f]{8}-?[0-9a-f]{4}-?[0-9a-f]{4}-?[0-9a-f]{4}-?[0-9a-f]{12}", re.I)
EMAIL = re.compile(r"[^\s@]+@[^\s@]+\.[^\s@]+")

#: Every key that may hold a string, and what that string may be. A new string key fails until it is looked at.
FORMAT_WORD = re.compile(r"[a-z0-9_.]+", re.I)
STRING_KEYS = {
    **{k: FORMAT_WORD for k in (
        "sportTypeKey", "stepTypeKey", "conditionTypeKey", "workoutTargetTypeKey", "strokeTypeKey",
        "equipmentTypeKey", "drillTypeKey", "instructionTypeKey", "intensityTypeKey", "unitKey", "type",
        "subSportType", "estimateType", "endConditionCompare")},
    "category": re.compile(r"[A-Z0-9_]+"),
    "exerciseName": re.compile(r"[A-Z0-9_]*"),
    "relativeWeight": re.compile(r"[A-Z_]+"),
    "workoutProvider": re.compile(r"Garmin|null"),
    "workoutSourceId": re.compile(r"source-1|null"),
    "providerExerciseSourceId": re.compile(r"source-1|null"),
    "workoutName": re.compile(r"(Run|Bike|Swim|Strength|Multisport|Cardio|HIIT|Yoga|Pilates|Mobility|Rucking|Custom)"
                              r" test( \d)?"),
    "description": re.compile(r"(?i:test\b[\w ]{0,60})?"),
    "createdDate": re.compile(r"2026-01-01T00:00:00\.0"),
    "updatedDate": re.compile(r"2026-01-01T00:00:00\.0"),
}


def load(name: str):
    raw = (FOLDER / f"{name}.json").read_bytes()
    assert not raw.startswith(b"\xef\xbb\xbf"), "no BOM"
    return json.loads(raw.decode("utf-8"))


def walk(node, path="$", key=""):
    """(path, key, value) of every node; a list's items keep the list's key."""
    yield path, key, node
    if isinstance(node, dict):
        for k, v in node.items():
            yield from walk(v, f"{path}.{k}", k)
    elif isinstance(node, list):
        for i, v in enumerate(node):
            yield from walk(v, f"{path}[{i}]", key)


def steps(workout):
    return [v for _, k, v in walk(workout) if isinstance(v, dict) and "stepId" in v]


def values(workout, key, sub=None):
    out = [s.get(key) for s in steps(workout)]
    return {(v or {}).get(sub) if sub else v for v in out}


def test_the_folder_holds_these_files():
    assert {p.stem for p in FOLDER.iterdir()} == set(SPORTS) | {TYPES}
    assert all(p.suffix == ".json" for p in FOLDER.iterdir())


@pytest.mark.parametrize("name", [*SPORTS, TYPES])
def test_nothing_personal(name):
    for path, key, value in walk(load(name)):
        if PERSONAL_KEY.search(key):
            assert value is None, path
        if isinstance(value, (int, float)) and ID_KEY.search(key):
            assert abs(value) <= 100000, path
        if isinstance(value, str):
            assert not UUID.search(value) and not EMAIL.search(value) and "://" not in value, path
            assert key in STRING_KEYS, f"a string under a key nobody has looked at: {path}"
            assert STRING_KEYS[key].fullmatch(value), path


@pytest.mark.parametrize("name", SPORTS)
def test_speeds_are_made_up(name):
    """Garmin fills avgTrainingSpeed from the athlete's own training."""
    speeds = {v for _, k, v in walk(load(name)) if k == "avgTrainingSpeed"}
    assert speeds <= {None, 0.0, 0.8, 1.5, 3.0, 7.0}


@pytest.mark.parametrize("name", SPORTS)
def test_watts_are_made_up(name):
    """Garmin prefills a custom power range around the athlete's own FTP; a percent of FTP may stay as it is."""
    for step in steps(load(name)):
        for target, field in (("targetType", "targetValue"), ("secondaryTargetType", "secondaryTargetValue")):
            if ((step.get(target) or {}).get("workoutTargetTypeKey") == "power.zone"
                    and (step.get(f"{field}Unit") or {}).get("unitKey") != "percent"):
                assert (step.get(f"{field}One"), step.get(f"{field}Two")) in {(190.0, 210.0), (None, None)}


@pytest.mark.parametrize("name", SPORTS)
def test_workout_shape(name):
    workout = load(name)
    assert workout["sportType"]["sportTypeKey"] == SPORTS[name]
    assert workout["workoutSegments"]
    ids = [s["stepId"] for s in steps(workout)]
    assert ids == list(range(1, len(ids) + 1))


def test_bike_percent_ftp():
    bike = load("cycling")
    assert 253 in values(bike, "targetValueUnit", "unitId")
    assert 253 in values(bike, "secondaryTargetValueUnit", "unitId")
    assert "power.curve" in values(bike, "targetType", "workoutTargetTypeKey")
    assert {"gt", "lt"} <= values(bike, "endConditionCompare")


def test_stale_values_are_kept():
    lap = [s for s in steps(load("cycling"))
           if (s.get("endCondition") or {}).get("conditionTypeKey") == "lap.button"]
    assert any(s["endConditionValue"] for s in lap)


def test_swim_pool():
    for name, unit in (("swimming", "yard"), ("swimming_handbuilt", "yard"), ("multi_sport", "meter")):
        workout = load(name)
        assert workout["poolLength"] == 25.0
        assert workout["poolLengthUnit"]["unitKey"] == unit
    swim = load("swimming")
    assert {"fixed.rest", "fixed.repetition", "repetition.swim.css.offset"} <= values(
        swim, "endCondition", "conditionTypeKey")
    hand = load("swimming_handbuilt")
    assert {"swim.instruction", "swim.css.offset", "pace.zone"} <= values(
        hand, "secondaryTargetType", "workoutTargetTypeKey")
    assert {1, 2, 3, 4, 5} <= values(hand, "equipmentType", "equipmentTypeId")
    assert {1, 2, 3} <= values(hand, "drillType", "drillTypeId")


@pytest.mark.parametrize("name", ["strength_training", "strength_training_library"])
def test_strength_exercises(name):
    assert any(s.get("category") and s.get("exerciseName") for s in steps(load(name)))


def test_hiit_time_round_has_no_count():
    rounds = [s for s in steps(load("hiit")) if s["type"] == "RepeatGroupDTO"]
    assert any(r["numberOfIterations"] is None and r["endCondition"]["conditionTypeKey"] == "time" for r in rounds)


@pytest.mark.parametrize("name", ["multi_sport", "multi_sport_handbuilt"])
def test_multisport_segments(name):
    segments = load(name)["workoutSegments"]
    assert len(segments) > 1
    assert [s["segmentOrder"] for s in segments] == list(range(1, len(segments) + 1))
    assert len({s["sportType"]["sportTypeKey"] for s in segments}) > 1


def test_workout_types():
    types = load(TYPES)
    assert {"workoutStepTypes", "workoutSportTypes", "workoutConditionTypes", "workoutTargetTypes",
            "workoutStrokeTypes", "workoutEquipmentTypes", "workoutSwimInstructionTypes",
            "workoutDrillTypes"} <= set(types)
