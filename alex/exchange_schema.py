"""``docs/schema/exchange.schema.json``, generated from ``docs/schema/workspace.schema.json`` (WP14,
exchange/README.md#1-what-a-share-file-is).

The share file's items are the workspace's own item shapes, so the schema is built from the workspace schema and
can't drift: the ``$defs`` the bundle needs are copied (zones, workout types, sets, workouts, plans and what they
reference), ``required`` is cut down to what the importer can't fill in itself (``REQUIRED``), every field that may
be left out says so and what it gets instead (``LEFT_OUT``), items gain ``assumptions``, and the top level gets the
file's own fields (``format``, ``schema``, ``name`` ...).

    python -m alex.exchange_schema            write docs/schema/exchange.schema.json
    python -m alex.exchange_schema --check    exit 1 when the committed file is out of date

A test regenerates it and compares (tests/test_wp14_exchange.py).
"""
from __future__ import annotations

import copy
import json
import sys
from pathlib import Path
from typing import Any, Dict, Optional, Set

from alex import SCHEMA_VERSION

ROOT = Path(__file__).resolve().parent.parent
SOURCE = ROOT / "docs" / "schema" / "workspace.schema.json"
TARGET = ROOT / "docs" / "schema" / "exchange.schema.json"

#: The item definitions the share file's lists hold (everything they reference is copied too).
ITEM_DEFS = ("Zone", "WorkoutType", "Set", "Exercise", "Workout", "Plan")

#: What an item in a share file must give; every other field of these definitions may be left out (the importer fills
#: it, see ``alex/exchange.py parse_bundle``). Definitions not listed keep the workspace schema's ``required``.
REQUIRED: Dict[str, list] = {
    "Zone": ["key"],
    "WorkoutType": ["key"],
    "Set": ["id", "name", "kind", "segments"],
    "Segment": ["length"],
    "Recovery": ["by"],
    "Exercise": ["id", "name"],
    "Workout": ["id", "name", "type", "blocks"],
    "Block": ["kind"],
    "AddedBlock": ["block"],
    "PlanDay": ["week", "weekday", "workout"],
    "Plan": ["id", "name", "days"],
}

SPORT = "the file's sport, else the recipient's default sport"
#: (definition, field) -> what a field gets when a share file leaves it out. Appended to the field's description.
LEFT_OUT: Dict[tuple, str] = {
    ("Zone", "name"): "the key", ("Zone", "sport"): SPORT,
    ("WorkoutType", "name"): "the key", ("WorkoutType", "sport"): SPORT, ("WorkoutType", "color"): "grey #CCCCCC",
    ("WorkoutType", "quality"): "false", ("WorkoutType", "default_zone"): "no default zone",
    ("Set", "sport"): SPORT, ("Set", "pattern"): "false", ("Set", "sets"): "1", ("Set", "skip_last_recovery"): "false",
    ("Set", "between_sets"): "none", ("Set", "name_override"): "none",
    ("Segment", "reps"): "none", ("Segment", "unit"): "m", ("Segment", "target"): "no target", ("Segment", "note"): "none",
    ("Segment", "recovery"): "no recovery",
    ("Exercise", "sport"): SPORT,
    ("Workout", "sport"): SPORT,
    ("Workout", "name_pattern"): "the workout's name followed by '{extras} · {dist}' ('{main}' is added before "
                                 "'{extras}' when the workout has a main set)",
    ("Workout", "description"): "empty", ("Workout", "fill_min_km"): "null (the recipient's setting)",
    ("Workout", "halfway"): "false",
    ("Block", "id"): "numbered b1, b2, ... in tree order, skipping ids already used in the workout. A block that a "
                     "plan day changes (overrides, removed, added.after) must have an id in the file",
    ("AddedBlock", "after"): "null (added first)",
    ("PlanDay", "id"): "a new pd_ id", ("Plan", "sport"): SPORT,
    ("Plan", "weeks"): "the highest week of its days",
    ("Plan", "anchor"): "'race' when a day is the final race, else 'start'", ("Plan", "week_labels"): "no labels",
    ("Plan", "week_notes"): "no notes",
    ("Plan", "phase"): "none", ("Plan", "notes"): "none",
}

ASSUMPTIONS = {
    "type": "array",
    "items": {"type": "string", "minLength": 1},
    "description": "Short texts, one per guess made while writing the item (for example 'recovery not given: 400 m "
                   "jog'). The import preview lists all of them; they are never stored in the workspace.",
}


def _refs(node: Any, found: Set[str]) -> None:
    if isinstance(node, dict):
        ref = node.get("$ref")
        if isinstance(ref, str) and ref.startswith("#/$defs/"):
            found.add(ref[len("#/$defs/"):])
        for v in node.values():
            _refs(v, found)
    elif isinstance(node, list):
        for v in node:
            _refs(v, found)


def _closure(defs: Dict[str, Any], roots) -> Set[str]:
    need: Set[str] = set()
    todo = list(roots)
    while todo:
        name = todo.pop()
        if name in need:
            continue
        need.add(name)
        found: Set[str] = set()
        _refs(defs[name], found)
        todo += sorted(found - need)
    return need


def _append(prop: Dict[str, Any], text: str) -> None:
    base = prop.get("description")
    prop["description"] = (base.rstrip() + " " if base else "") + text


def generate(source: Optional[Path] = None) -> Dict[str, Any]:
    """The exchange schema as a dict (the committed file is this, written by ``python -m alex.exchange_schema``)."""
    ws = json.loads((source or SOURCE).read_text(encoding="utf-8"))
    src_defs = ws["$defs"]
    need = _closure(src_defs, ITEM_DEFS + ("Sport", "LocalDateTime"))
    defs = {name: copy.deepcopy(d) for name, d in src_defs.items() if name in need}
    for name, req in REQUIRED.items():
        if name in defs:
            defs[name]["required"] = list(req)
    for (name, field), text in LEFT_OUT.items():
        prop = defs[name]["properties"][field]
        _append(prop, f"Optional in a share file; left out = {text}.")
    for name in ("Set", "Exercise", "Workout", "Plan", "PlanDay"):
        defs[name]["properties"]["assumptions"] = copy.deepcopy(ASSUMPTIONS)
    _append(defs["Plan"]["properties"]["archived"], "Ignored on import (a share file never archives).")
    items = lambda ref, text: {"type": "array", "items": {"$ref": f"#/$defs/{ref}"}, "description": text}  # noqa: E731
    return {
        "$schema": ws["$schema"],
        "$id": "https://alex-planner.local/schema/exchange.schema.json",
        "title": f"The ALEX Planner share file (.alex.json), workspace schema version {SCHEMA_VERSION}",
        "description": "Generated from workspace.schema.json by alex/exchange_schema.py: do not edit. A share file carries "
                       "library items (zones, workout types, sets, exercises, workouts, plans) in the workspace's own shapes, "
                       "with the relaxations that make it easy to write by hand or by an AI. It never carries the "
                       "profile, settings, calendar, calendar weeks, plan instances, strength phases or Garmin data. "
                       "Check one with: python -m alex.exchange check FILE.",
        "type": "object",
        "additionalProperties": False,
        "required": ["format", "schema"],
        "properties": {
            "format": {"const": "alex-share", "description": "Always 'alex-share'."},
            "schema": {"type": "integer", "minimum": 1, "maximum": SCHEMA_VERSION,
                       "description": "The workspace schema the items are written in (now "
                                      f"{SCHEMA_VERSION}). Export writes the lowest schema that holds its items (D-W281): "
                                      "3, 4 when a plan has week_notes, 5 when a plan day has a duration, 6 when it holds "
                                      "exercises, 7 when it holds rides (a zone's power, a cadence, a Ride step), "
                                      "8 when it holds swims, 9 when a plan has days joined into a multisport session, so a "
                                      "file without them still opens in an older copy. An older number runs the items "
                                      "through the workspace migrations on import; a "
                                      "newer one is refused (made by a newer ALEX Planner)."},
            "name": {"type": "string", "description": "Optional title shown in the import preview. Export fills it from "
                                                      "the first plan, else the first workout or set."},
            "description": {"type": "string", "description": "Optional text shown under the title in the import preview."},
            "sport": {"$ref": "#/$defs/Sport",
                      "description": "Optional: the sport of every item that doesn't name its own. Left out = the "
                                     "recipient's default sport."},
            "app_version": {"type": "string", "description": "Written by export, shown in the preview, never checked."},
            "exported": {"$ref": "#/$defs/LocalDateTime",
                         "description": "Written by export, shown in the preview, never checked."},
            "zones": items("Zone", "Zones the items use, by key. A zone the recipient already has is not replaced: their "
                                   "own is used, so a shared plan runs at their paces."),
            "types": items("WorkoutType", "Workout types the workouts use, by key. A type the recipient already has is "
                                          "not replaced."),
            "sets": items("Set", "Sets the workouts use. An id the recipient has with other content is a clash they "
                                 "decide (rename, replace or skip)."),
            "exercises": items("Exercise", "Exercises the workouts name. One the recipient has under the same name is "
                                           "theirs; else it is added. Left out of a file that has none."),
            "workouts": items("Workout", "Workouts the plans use. Library ids are required: they are how a plan day names "
                                         "its workout."),
            "plans": items("Plan", "Plans."),
        },
        "$defs": defs,
    }


def render(source: Optional[Path] = None) -> str:
    return json.dumps(generate(source), ensure_ascii=False, indent=1) + "\n"


def main(argv: Optional[list] = None) -> int:
    args = list(sys.argv[1:] if argv is None else argv)
    text = render()
    if "--check" in args:
        current = TARGET.read_text(encoding="utf-8") if TARGET.is_file() else ""
        if current != text:
            print(f"{TARGET} is out of date: run python -m alex.exchange_schema", file=sys.stderr)
            return 1
        return 0
    TARGET.write_text(text, encoding="utf-8", newline="\n")
    print(f"wrote {TARGET}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
