"""Make the scrubbed Garmin workout fixtures of tests/fixtures/garmin/ from a backup file (tests/README.md#shared-pieces).

    python dev/garmin_fixtures.py BACKUP.json ID[:FILE] ID[:FILE] ... [--types TYPES.json] [--out FOLDER]

BACKUP.json is a ``garmin-backup-*.json`` (alex/garmin_tools.py); each ID is a workout id in it. FILE is the fixture's
name without ``.json`` (default: the workout's sportTypeKey). ``--types`` is a file holding Garmin's ``/workout/types``
answer, as is or under a ``workout_types`` key; it becomes ``workout_types.json``. Nothing is read from Garmin and the
backup is only read. With "library" in FILE (a workout of Garmin's own library), the exercises become made-up ones too.

Each fixture is the workout's ``detail`` as Garmin answered it: same keys, same steps, stale values included. Only
what identifies someone is changed: ids become small made-up numbers, people / image / URL blocks become null, dates
become one fixed date, names and notes become plain text, and the athlete's average speeds (with the estimates Garmin
works out from them) and the watt targets (Garmin offers a range around the athlete's own FTP) become made-up ones. The repo is meant to become public: look at the files before
committing them.
"""
from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path
from typing import Any, Dict, Iterator, List, Optional

ROOT = Path(__file__).resolve().parents[1]
DEFAULT_OUT = ROOT / "tests" / "fixtures" / "garmin"

FIXED_DATE = "2026-01-01T00:00:00.0"
FIRST_WORKOUT_ID = 1001
LABELS = {"running": "Run", "cycling": "Bike", "swimming": "Swim", "strength_training": "Strength",
          "multi_sport": "Multisport", "cardio_training": "Cardio", "hiit": "HIIT", "yoga": "Yoga",
          "pilates": "Pilates", "mobility": "Mobility", "rucking": "Rucking", "other": "Custom"}

#: Blocks and fields that say who, or where to find a picture: always null.
EMPTIED = ("author", "ownerId", "sharedWithUsers", "consumer", "consumerName", "consumerImageURL",
           "consumerWebsiteURL", "workoutThumbnailUrl", "locale", "uploadTimestamp", "atpPlanId")
#: Ids of things outside the workout: a made-up value when set.
OUTSIDE_IDS = {"trainingPlanId": 1, "workoutSourceId": "source-1", "providerExerciseSourceId": "source-1"}
#: The strings that may stay as they are when they plainly are a test note.
TEST_NOTE = re.compile(r"^test\b[\w ]{0,60}$", re.IGNORECASE)
#: Made-up average speeds (m/s). Garmin fills ``avgTrainingSpeed`` from the athlete's own training.
SPEEDS = {"running": 3.0, "cycling": 7.0, "swimming": 0.8}
OTHER_SPEED = 1.5
#: Made-up watt range of a custom power target: the website prefills one around the athlete's own FTP.
WATTS = (190.0, 210.0)
#: Made-up choice of exercises for a workout of Garmin's own library: the repo keeps its form, not its content.
EXERCISES = (("BENCH_PRESS", "BARBELL_BENCH_PRESS"), ("ROW", "BARBELL_ROW"), ("SQUAT", "GOBLET_SQUAT"),
             ("PUSH_UP", "PUSH_UP"), ("PLANK", "SIDE_PLANK"), ("HIP_RAISE", "KETTLEBELL_SWING"),
             ("LUNGE", "DUMBBELL_BULGARIAN_SPLIT_SQUAT"), ("TRICEPS_EXTENSION", "TRICEPS_PRESS"))
UUID = re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}", re.IGNORECASE)
EMAIL = re.compile(r"[^\s@]+@[^\s@]+\.[^\s@]+")


def _steps(steps: List[Dict[str, Any]]) -> Iterator[Dict[str, Any]]:
    """Every step in the order Garmin lists them, a repeat before its children."""
    for step in steps:
        yield step
        yield from _steps(step.get("workoutSteps") or [])


def _note(text: Optional[str], replacement: str) -> Optional[str]:
    if not text or TEST_NOTE.match(text):
        return text
    return replacement


def _speed(node: Dict[str, Any]) -> None:
    """Replace a workout's or segment's average speed and the estimate worked out from it."""
    if not node.get("avgTrainingSpeed"):
        return
    speed = SPEEDS.get(node["sportType"]["sportTypeKey"], OTHER_SPEED)
    node["avgTrainingSpeed"] = speed
    seconds, metres = node.get("estimatedDurationInSecs"), node.get("estimatedDistanceInMeters")
    if node.get("estimateType") == "DISTANCE_ESTIMATED" and seconds:
        node["estimatedDistanceInMeters"] = round(seconds * speed, 1)
    elif node.get("estimateType") == "TIME_ESTIMATED" and seconds and metres:
        node["estimatedDurationInSecs"] = round(metres / speed)


def _watts(step: Dict[str, Any]) -> None:
    """Replace a custom range in watts (a percent of FTP and a zone number say nothing about the athlete)."""
    for target, field in (("targetType", "targetValue"), ("secondaryTargetType", "secondaryTargetValue")):
        percent = (step.get(f"{field}Unit") or {}).get("unitKey") == "percent"
        if (step.get(target) or {}).get("workoutTargetTypeKey") == "power.zone" and not percent and step.get(f"{field}One"):
            step[f"{field}One"], step[f"{field}Two"] = WATTS


def _exercises(w: Dict[str, Any]) -> None:
    """Replace each exercise of a workout by one of ``EXERCISES``, the same one wherever it comes back."""
    chosen: Dict[Any, Any] = {}
    for segment in w.get("workoutSegments") or []:
        for step in _steps(segment.get("workoutSteps") or []):
            if step.get("category") and step.get("exerciseName"):
                new = chosen.setdefault((step["category"], step["exerciseName"]), EXERCISES[len(chosen) % len(EXERCISES)])
                step["category"], step["exerciseName"] = new


def scrub(detail: Dict[str, Any], workout_id: int, name: str, library: bool = False) -> Dict[str, Any]:
    """A scrubbed copy of one workout's ``get_workout_by_id`` answer. ``library``: a workout of Garmin's own library."""
    w = json.loads(json.dumps(detail))
    w["workoutId"] = workout_id
    w["workoutName"] = name
    for key in EMPTIED:
        if key in w:
            w[key] = None
    for key in ("createdDate", "updatedDate"):
        if w.get(key):
            w[key] = FIXED_DATE
    w["description"] = _note(w.get("description"), "Test workout description")

    if library:
        _exercises(w)
    _speed(w)
    step_id = 0
    for segment in w.get("workoutSegments") or []:
        _speed(segment)
        segment["description"] = _note(segment.get("description"), "Test segment note")
        for step in _steps(segment.get("workoutSteps") or []):
            step_id += 1
            step["stepId"] = step_id
            step["description"] = _note(step.get("description"), "Test step note")
            _watts(step)

    def outside(node: Any) -> None:
        if isinstance(node, dict):
            for key, value in node.items():
                if key in OUTSIDE_IDS and value not in (None, "null", ""):
                    node[key] = OUTSIDE_IDS[key]
                else:
                    outside(value)
        elif isinstance(node, list):
            for value in node:
                outside(value)

    outside(w)
    return w


def check(node: Any, path: str = "$") -> None:
    """Stop before writing if something that looks personal is left (the tests check more)."""
    if isinstance(node, dict):
        for key, value in node.items():
            if (key.endswith(("Id", "Pk")) or key == "id") and isinstance(value, (int, float)) and value > 100000:
                raise SystemExit(f"a long id is left at {path}.{key}: not written")
            check(value, f"{path}.{key}")
    elif isinstance(node, list):
        for i, value in enumerate(node):
            check(value, f"{path}[{i}]")
    elif isinstance(node, str) and (UUID.search(node) or EMAIL.search(node) or "://" in node):
        raise SystemExit(f"a UUID, address or URL is left at {path}: not written")


def write(path: Path, data: Any) -> None:
    check(data)
    path.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8", newline="\n")
    print(f"wrote {path.name}")


def main(argv: Optional[List[str]] = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("backup", type=Path, help="a garmin-backup-*.json")
    parser.add_argument("ids", nargs="+", metavar="ID[:FILE]", help="workout ids, each with an optional file name")
    parser.add_argument("--types", type=Path, help="a file holding the /workout/types answer")
    parser.add_argument("--out", type=Path, default=DEFAULT_OUT, help="default: tests/fixtures/garmin")
    args = parser.parse_args(argv)

    backup = json.loads(args.backup.read_text(encoding="utf-8-sig"))
    details = {w["id"]: w["detail"] for w in backup["workouts"] if w.get("detail")}
    args.out.mkdir(parents=True, exist_ok=True)
    used: Dict[str, int] = {}
    for n, item in enumerate(args.ids):
        wid_text, _, stem = item.partition(":")
        wid = int(wid_text)
        if wid not in details:
            raise SystemExit(f"workout number {n + 1} of the list is not in the backup")
        detail = details[wid]
        sport = detail["sportType"]["sportTypeKey"]
        stem = stem or sport
        if not re.fullmatch(r"[a-z0-9_]+", stem):
            raise SystemExit(f"{stem!r}: a file name is lower-case letters, digits and _")
        label = LABELS.get(sport, "Workout")
        used[label] = used.get(label, 0) + 1
        name = f"{label} test" if used[label] == 1 else f"{label} test {used[label]}"
        write(args.out / f"{stem}.json", scrub(detail, FIRST_WORKOUT_ID + n, name, "library" in stem))

    if args.types:
        types = json.loads(args.types.read_text(encoding="utf-8-sig"))
        write(args.out / "workout_types.json", types.get("workout_types", types))
    return 0


if __name__ == "__main__":
    sys.exit(main())
