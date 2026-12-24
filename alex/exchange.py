"""Share files (WP14, docs/data-model.md#share-files, D-W200 ... D-W204): export a bundle of library items, read one
back (hand-written files included), preview an import against a workspace and build the patches that write it.

Pure functions over ``alex.model`` objects: no FastAPI, no I/O except the command line at the bottom
(``python -m alex.exchange check FILE``), which only reads.

- ``export_bundle``: the file's dict, with the items' dependencies (plans -> workouts -> sets -> zones, types).
- ``parse_bundle``: the file's dict -> ``Bundle`` (relaxed fields filled, assumptions stripped, items parsed) and the
  problems found on the way (``ShareFileError`` when it is not a share file at all, or too new).
- ``preview_import``: rows (add / same / yours / clash with a decision), the validator's issues on the imported items,
  the assumptions, and what the items give at the recipient's paces; plus the patches that write it, as one change.
"""
from __future__ import annotations

import argparse
import copy
import dataclasses
import datetime as dt
import json
import math
import random
import sys
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Sequence, Set as PySet, Tuple

from alex import SCHEMA_VERSION, __version__
from alex import messages
from alex import model as M
from alex import ops
from alex import plans as P
from alex.engine import Engine, EngineError, iter_blocks
from alex.sports import DEFAULT_SPORTS, counts_km, enabled_keys, get_sport, installed_sports
from alex.sports.base import DISTANCE, SIZE_FIELDS
from alex.store import WORKSPACE_FILE, Patch
from alex.units import units_of
from alex.util import one_line
from alex.validate import Validator
from alex.messages import msg as _m        # QoL-17: coded messages (language-and-units.md#api-messages)

FORMAT = "alex-share"
#: The API refuses a file above this size.
MAX_BYTES = 5 * 1024 * 1024
MAX_PLAN_WEEKS = 104          # two years: a plan longer than that is a typo

#: In the order an import settles them: what an item refers to comes before it.
KINDS = ("zone", "type", "set", "exercise", "workout", "plan")
COLLECTION = {"zone": "zones", "type": "types", "set": "sets", "exercise": "exercises", "workout": "workouts",
              "plan": "plans"}
KEY_FIELD = {"zone": "key", "type": "key", "set": "id", "exercise": "id", "workout": "id", "plan": "id"}
CLASSES = {"zone": M.Zone, "type": M.WorkoutType, "set": M.Set, "exercise": M.Exercise, "workout": M.Workout,
           "plan": M.Plan}
TOP_KEYS = ("format", "schema", "name", "description", "sport", "app_version", "exported",
            "zones", "types", "sets", "exercises", "workouts", "plans")
#: Lists a file (and a preview's counts) leaves out when empty: a file without them reads as it did before them.
OMIT_EMPTY = ("exercise",)
#: What a share file never carries (exchange/README.md#1-what-a-share-file-is): named in the message when one is found.
PERSONAL_KEYS = ("settings", "profile", "calendar", "calendar_weeks", "plan_instances", "strength_phases",
                 "garmin_sync", "google_calendar")

#: A Monday: the date a plan day is built on when it has none yet (as ``ops.plan_day_names`` does).
_PLACEHOLDER = dt.date(2000, 1, 3)
_WEEKDAY_LABEL = "Week {week} {weekday}"


def _week_day(week: Any, weekday: Any) -> str:
    """"Week 3 Tue" (a plan day's label in messages; the weekday token as stored)."""
    return _m("exchange.week_day", "Week {week} {weekday}", week=week, weekday=weekday)


class ShareFileError(ValueError):
    """The file is not a share file this version can read (not an object, wrong ``format``, no or newer ``schema``)."""


@dataclass
class Bundle:
    """A parsed share file: the items as model objects, with the relaxed fields filled."""
    schema: int = SCHEMA_VERSION
    name: str = ""
    description: str = ""
    sport: str = ""
    app_version: str = ""
    exported: str = ""
    zones: List[M.Zone] = field(default_factory=list)
    types: List[M.WorkoutType] = field(default_factory=list)
    sets: List[M.Set] = field(default_factory=list)
    exercises: List[M.Exercise] = field(default_factory=list)
    workouts: List[M.Workout] = field(default_factory=list)
    plans: List[M.Plan] = field(default_factory=list)
    #: ``{kind, id, name, where, text}`` for every assumption, in file order (never stored in the workspace).
    assumptions: List[Dict[str, Any]] = field(default_factory=list)

    def items(self, kind: str) -> List[Any]:
        return getattr(self, COLLECTION[kind])

    def counts(self) -> Dict[str, int]:
        return {COLLECTION[k]: len(self.items(k)) for k in KINDS if k not in OMIT_EMPTY or self.items(k)}

    @property
    def size(self) -> int:
        return sum(len(self.items(k)) for k in KINDS)


# ============================================================================= reference profile (exchange/README.md)
#: The neutral profile ``python -m alex.exchange check`` uses: every run pace from a 50:00 10K (Riegel), max HR 185,
#: rest HR 50, LTHR 168, and what the other sports need of their own (an FTP of 250 W). A file that passes against an
#: empty workspace with it is self-contained.
REFERENCE_PROFILE: M.Profile = get_sport(DEFAULT_SPORTS[0]).sample_profile()
for _sport in installed_sports():
    if getattr(REFERENCE_PROFILE, _sport.key, True) is None:
        setattr(REFERENCE_PROFILE, _sport.key, getattr(_sport.sample_profile(), _sport.key))


def reference_workspace() -> M.Workspace:
    """An empty workspace with the reference profile (what ``check`` imports into by default)."""
    return M.Workspace(settings=M.Settings(workspace_name="Reference"), profile=copy.deepcopy(REFERENCE_PROFILE))


# ============================================================================= export
#: Item keys that only a reader of that workspace schema or later knows (share items are refused with an unknown key by
#: an older app). An export writes the lowest schema that holds its items (D-W281, Q8), so a file without them still
#: opens in an older copy. Schema 4 adds ``plans[].week_notes`` (QoL-19); its other keys never travel (D-W290).
SCHEMA_KEYS: Dict[int, Dict[str, Tuple[str, ...]]] = {4: {"plan": ("week_notes",)}, 5: {"plan_day": ("duration",)},
                                                       6: {"workout": ("duration", "rest")}, 7: {"zone": ("power",)},
                                                       8: {"zone": ("css", "effort"), "workout": ("pool", "open_water")},
                                                       9: {"plan_day": ("multi",)}}
#: The keys a plan day's override of a block got with schema 6 (a strength line changed for one day).
SCHEMA_6_OVERRIDES = ("sets", "length", "unit", "per_side", "load", "rest")
#: The step type, the zone mode and the key of a step, a day's change or a segment that came with schema 7 (rides).
SCHEMA_7_STEP, SCHEMA_7_MODE, SCHEMA_7_KEY = "Ride", "power", "cadence"
#: The block kind, the zone modes and the keys of a day's change of a line that came with schema 8 (swims).
SCHEMA_8_BLOCK, SCHEMA_8_MODES = "swim", ("css", "effort")
SCHEMA_8_OVERRIDES = ("type", "stroke", "drill", "equipment", "after")
#: The oldest schema an export writes: its items have had their present shape since the review gate (schema 3).
OLDEST_EXPORT_SCHEMA = 3


def lowest_schema(lists: Dict[str, List[Dict[str, Any]]]) -> int:
    """The lowest workspace schema whose reader knows every key of these dumped items (``kind`` -> item dicts)."""
    need = OLDEST_EXPORT_SCHEMA
    lists = {**lists, "plan_day": [d for p in lists.get("plan", ()) for d in p.get("days") or ()]}
    for version, keys in SCHEMA_KEYS.items():
        if any(k in item for kind, names in keys.items() for item in lists.get(kind, ()) for k in names):
            need = max(need, version)
    if lists.get("exercise") or _has_schema_6_blocks(lists):
        need = max(need, 6)
    if _has_schema_7_values(lists):
        need = max(need, 7)
    if _has_schema_8_values(lists):
        need = max(need, 8)
    return min(need, SCHEMA_VERSION)


def _has_schema_6_blocks(lists: Dict[str, Any]) -> bool:
    """An exercise block in a dumped workout or plan day, or a plan day's override with a schema 6 key."""
    return (any(b.get("kind") == "exercise" for b in _all_blocks(lists))
            or any(k in ov for ov in _all_overrides(lists) for k in SCHEMA_6_OVERRIDES))


def _has_schema_7_values(lists: Dict[str, Any]) -> bool:
    """A ride's step or cadence in a dumped workout, plan day or set, or a zone that says it sends its power."""
    return (any(b.get("type") == SCHEMA_7_STEP or SCHEMA_7_KEY in b for b in _all_blocks(lists))
            or any(SCHEMA_7_KEY in ov for ov in _all_overrides(lists))
            or any(SCHEMA_7_KEY in seg for s in lists.get("set") or () for seg in s.get("segments") or ())
            or any(z.get("mode") == SCHEMA_7_MODE for z in lists.get("zone") or ()))


def _has_schema_8_values(lists: Dict[str, Any]) -> bool:
    """A swim line in a dumped workout or plan day, a day's change of one, or a zone that says it sends one of its two."""
    return (any(b.get("kind") == SCHEMA_8_BLOCK for b in _all_blocks(lists))
            or any(k in ov for ov in _all_overrides(lists) for k in SCHEMA_8_OVERRIDES)
            or any(z.get("mode") in SCHEMA_8_MODES for z in lists.get("zone") or ()))


def _all_blocks(lists: Dict[str, Any]) -> Iterable[Dict[str, Any]]:
    """Every block of the dumped workouts and plan days (``plan_day``), at any depth."""
    roots: List[Any] = [w.get("blocks") for w in lists.get("workout") or []]
    for d in lists.get("plan_day") or []:
        roots.append([a.get("block") for a in d.get("added") or []])
        roots.append(d.get("local_blocks"))
    return (b for r in roots for b in _walk_raw(r))


def _all_overrides(lists: Dict[str, Any]) -> Iterable[Dict[str, Any]]:
    return (ov for d in lists.get("plan_day") or [] for ov in (d.get("overrides") or {}).values())


def _dump(obj: Any, kind: str) -> Dict[str, Any]:
    d = M.to_dict(obj)
    if kind == "plan":
        d.pop("archived", None)                   # a library detail of the sender's, never shared
    return d


def _by_sport(workout: M.Workout, how: str, *args: Any) -> M.Workout:
    """``workout`` as its sport shares or receives it (``shared_workout``, ``received_workout``)."""
    try:
        return getattr(get_sport(workout.sport), how)(workout, *args)
    except KeyError:
        return workout


def export_bundle(ws: M.Workspace, sets: Iterable[str], workouts: Iterable[str], plans: Iterable[str],
                  include_dependencies: bool, now: dt.datetime, name: Optional[str] = None) -> Dict[str, Any]:
    """The share file for the chosen sets, workouts and plans. With ``include_dependencies`` it closes over
    references: plans -> the workouts their days name, plus the sets, zones and exercises of their overrides and added
    blocks; workouts -> sets, zones, type and exercises; sets -> zones; types -> default zone and speed type. Items are
    written in the workspace's order. Never carries the profile, settings, calendar, Garmin data or ``archived``. Unknown ids: 404."""
    have = {"set": {s.id for s in ws.sets}, "workout": {w.id for w in ws.workouts}, "plan": {p.id for p in ws.plans}}
    want: Dict[str, PySet[str]] = {"set": set(sets), "workout": set(workouts), "plan": set(plans), "zone": set(),
                                   "type": set(), "exercise": set()}
    for kind in ("set", "workout", "plan"):
        for id_ in sorted(want[kind]):
            if id_ not in have[kind]:
                raise ops.not_found(kind, id_)
    zone_keys, type_keys = {z.key for z in ws.zones}, {t.key for t in ws.types}
    if include_dependencies:
        wo_by = {w.id: w for w in ws.workouts}
        set_by = {s.id: s for s in ws.sets}
        type_by = {t.key: t for t in ws.types}
        for p in ws.plans:
            if p.id in want["plan"]:
                for d in p.days:
                    if d.workout in wo_by:
                        want["workout"].add(d.workout)
                    want["set"] |= ops.day_sets(d)
                    want["zone"] |= ops.day_zones(d)
                    want["exercise"] |= ops.day_exercises(d)
        for w in ws.workouts:
            if w.id in want["workout"]:
                want["set"] |= ops.block_sets(w.blocks)
                want["zone"] |= ops.block_zones(w.blocks)
                want["exercise"] |= ops.block_exercises(w.blocks)
                if w.type:
                    want["type"].add(w.type)
        for s in list(want["set"]):
            if s in set_by:
                want["zone"] |= ops.set_zones(set_by[s])
        todo = list(want["type"])
        while todo:                                                 # a type brings its default zone and speed type
            t = type_by.get(todo.pop())
            if t is None:
                continue
            if t.default_zone and t.default_zone != "none":
                want["zone"].add(t.default_zone)
            if t.speed_type and t.speed_type not in want["type"]:
                want["type"].add(t.speed_type)
                todo.append(t.speed_type)
            for base in type_by.values():       # and a speed type its base type (its quality comes from it, D-W92)
                if base.speed_type == t.key and base.key not in want["type"]:
                    want["type"].add(base.key)
                    todo.append(base.key)
        want["set"] &= set(set_by)
        want["zone"] &= zone_keys
        want["type"] &= type_keys
    lists = {k: [_dump(_by_sport(x, "shared_workout", ws.profile) if k == "workout" else x, k)
                 for x in getattr(ws, COLLECTION[k]) if getattr(x, KEY_FIELD[k]) in want[k]] for k in KINDS}
    out: Dict[str, Any] = {"format": FORMAT, "schema": lowest_schema(lists)}
    title = (name or "").strip()
    if not title:
        for k in ("plan", "workout", "set"):
            if lists[k]:
                title = lists[k][0].get("name") or ""
                break
    if not any(lists[k] for k in KINDS):
        raise ops.bad_request(_m("exchange.choose_items", "choose at least one set, workout or plan to share"), "body")
    if title:
        out["name"] = title
    out["app_version"] = __version__
    out["exported"] = now.strftime("%Y-%m-%dT%H:%M:%S")
    for k in KINDS:
        if lists[k] or k not in OMIT_EMPTY:
            out[COLLECTION[k]] = lists[k]
    return out


# ============================================================================= parse
def _walk_raw(blocks: Any) -> Iterable[Dict[str, Any]]:
    if isinstance(blocks, list):
        for b in blocks:
            if isinstance(b, dict):
                yield b
                yield from _walk_raw(b.get("blocks"))


def _number_blocks(roots: Sequence[Any], used: PySet[str], prefix: str) -> PySet[str]:
    """Gives every block without an id ``<prefix>1``, ``<prefix>2``, ... in tree order (parents before children),
    skipping ids in ``used``; returns the ids it made."""
    made: PySet[str] = set()
    n = 0
    for root in roots:
        for b in _walk_raw(root if isinstance(root, list) else [root]):
            if b.get("id"):
                continue
            while True:
                n += 1
                cand = f"{prefix}{n}"
                if cand not in used:
                    break
            b["id"] = cand
            used.add(cand)
            made.add(cand)
    return made


def _ids_in(roots: Sequence[Any]) -> PySet[str]:
    out: PySet[str] = set()
    for root in roots:
        for b in _walk_raw(root if isinstance(root, list) else [root]):
            if isinstance(b.get("id"), str) and b["id"]:
                out.add(b["id"])
    return out


def _workout_default_pattern(w: Dict[str, Any], sport: str) -> str:
    has_main = any(b.get("kind") == "set" and b.get("main") for b in _walk_raw(w.get("blocks")))
    try:
        size = get_sport(str(w.get("sport") or sport)).pattern_size()               # QoL-15 (D-W254): run's " · {dist}"
    except KeyError:
        size = " · {dist}"
    source = ("X {main}{extras}" if has_main else "X{extras}") + size
    return ops.default_name_pattern(source, str(w.get("name") or w.get("id") or ""))


def _own_names(sport: str, workout: Optional[M.Workout] = None) -> bool:
    """A sport whose workouts have no name pattern (``SportModule.own_name``), or ``workout`` when it alone has none."""
    try:
        return get_sport(sport).own_name(workout or M.Workout(), "") is not None
    except KeyError:
        return False


def parse_bundle(data: Any, default_sport: str) -> Tuple[Bundle, List[Dict[str, Any]]]:
    """A share file's parsed JSON -> (``Bundle``, problems). Problems are ``ops.issue`` dicts, all errors. Raises
    ``ShareFileError`` for a file that isn't a share file or comes from a newer app.

    Older schemas go through the workspace migrations (the items are wrapped in a workspace dict). Fills the relaxed
    fields of exchange/README.md#1-what-a-share-file-is: ``sport``, block ids (``b1`` ... in tree order, skipping used
    ids), plan day ids, name pattern, plan weeks and anchor, zone and type names. ``assumptions`` are removed from the
    items and kept in ``Bundle.assumptions``; a plan's ``archived`` is dropped. An item that can't be parsed is reported
    and left out."""
    if not isinstance(data, dict):
        raise ShareFileError(_m("exchange.not_object", "not a share file: expected a JSON object"))
    if data.get("format") != FORMAT:
        raise ShareFileError(_m("exchange.bad_format", "not a share file: \"format\" must be \"{format}\"", format=FORMAT))
    schema = data.get("schema")
    if not isinstance(schema, int) or isinstance(schema, bool) or schema < 1:
        raise ShareFileError(_m("exchange.bad_schema", "not a share file: \"schema\" must be the workspace schema number "
                                "the items are written in (now {version})", version=SCHEMA_VERSION))
    if schema > SCHEMA_VERSION:
        raise ShareFileError(_m("exchange.newer_schema", "made by a newer ALEX Planner (schema {schema}; this one reads "
                                "{version}): update the app", schema=schema, version=SCHEMA_VERSION))
    problems: List[Dict[str, Any]] = []

    def err(kind: str, id_: Optional[str], field_: Optional[str], msg: str) -> None:
        problems.append(ops.issue("error", kind, id_, field_, msg))

    allowed = set(TOP_KEYS) | ({"targets"} if schema < 3 else set())
    for k in data:
        if k in allowed:
            continue
        if k in PERSONAL_KEYS:
            err("request", None, k, _m("exchange.personal_key", "share files don't carry '{key}'", key=k))
        else:
            err("request", None, k, _m("exchange.unknown_key", "unknown top-level key '{key}'", key=k))
    out = Bundle(schema=schema)
    for k in ("name", "description", "app_version", "exported"):
        v = data.get(k)
        if v is not None and not isinstance(v, str):
            err("request", None, k, _m("exchange.must_be_text", "'{key}' must be text", key=k))
        elif isinstance(v, str):
            setattr(out, k, v)
    file_sport = data.get("sport")
    if file_sport is not None and not isinstance(file_sport, str):
        err("request", None, "sport", _m("exchange.must_be_text", "'{key}' must be text", key="sport"))
        file_sport = None
    out.sport = file_sport or default_sport or ""

    wrapper: Dict[str, Any] = {"schema": schema}
    for coll in list(COLLECTION.values()) + (["targets"] if schema < 3 else []):
        if coll not in data:
            continue
        if not isinstance(data[coll], list):
            err("request", None, coll, _m("exchange.must_be_list", "'{key}' must be a list", key=coll))
            continue
        wrapper[coll] = copy.deepcopy(data[coll])
    try:
        migrated, _steps = M.migrate(wrapper)
    except (M.SchemaVersionError, ValueError, TypeError, AttributeError, KeyError) as e:
        raise ShareFileError(_m("exchange.migrate_failed", "the items can't be brought up to schema {version}: {text}",
                                version=SCHEMA_VERSION, text=messages.text_of(e))) from None

    raw: Dict[str, List[Any]] = {k: list(migrated.get(COLLECTION[k]) or []) for k in KINDS}
    generated: Dict[str, PySet[str]] = {}
    lib_ids: Dict[str, PySet[str]] = {}
    seen: Dict[str, PySet[str]] = {k: set() for k in KINDS}
    limits = {"zone": ops.KEY_MAX, "type": ops.KEY_MAX, "set": ops.ID_MAX, "exercise": ops.ID_MAX,
              "workout": ops.ID_MAX, "plan": ops.ID_MAX}

    def take_assumptions(item: Dict[str, Any], kind: str, id_: str, name: str, where: Optional[str]) -> None:
        val = item.pop("assumptions", None)
        if val is None:
            return
        if not isinstance(val, list) or not all(isinstance(t, str) for t in val):
            err(kind, id_, "assumptions", _m("exchange.assumptions_list", "assumptions must be a list of short texts"))
            return
        for t in val:
            if t.strip():
                out.assumptions.append({"kind": kind, "id": id_, "name": name, **messages.field("where", where),
                                        "text": t.strip()})

    parsed: Dict[str, List[Any]] = {k: [] for k in KINDS}
    for kind in KINDS:
        for n, it in enumerate(raw[kind]):
            if not isinstance(it, dict):
                err(kind, None, None, _m("exchange.item_not_object", "{list}[{n}] must be an object",
                                         list=COLLECTION[kind], n=n))
                continue
            key = it.get(KEY_FIELD[kind])
            if not isinstance(key, str) or not ops.ID_RE.match(key):
                err(kind, key if isinstance(key, str) else None, KEY_FIELD[kind],
                    _m("exchange.item_needs_key", "{list}[{n}]: a {kind} needs its '{key}' "
                       "(lower case letters, digits and underscores)", list=COLLECTION[kind], n=n,
                       kind=_kind_word(kind), key=KEY_FIELD[kind]))
                continue
            if len(key) > limits[kind]:
                err(kind, key, KEY_FIELD[kind], _m("exchange.id_too_long", "the {kind} id '{id}' is longer than {count} "
                                                   "characters", kind=_kind_word(kind), id=key, count=limits[kind]))
                continue
            if key in seen[kind]:
                err(kind, key, KEY_FIELD[kind], _m("exchange.twice", "the {kind} '{id}' is in the file twice",
                                                   kind=_kind_word(kind), id=key))
                continue
            seen[kind].add(key)
            if not it.get("sport"):
                it["sport"] = out.sport
            if kind in ("zone", "type", "exercise") and not it.get("name"):
                it["name"] = key
            if kind == "exercise" and len(one_line(str(it["name"]))) > M.EXERCISE_NAME_MAX:
                err(kind, key, "name", _m("ops.exercise.name_long", "an exercise's name has at most {max} characters",
                                          max=M.EXERCISE_NAME_MAX))
            if kind == "plan":
                it.pop("archived", None)
            if kind != "zone" and kind != "type":
                take_assumptions(it, kind, key, str(it.get("name") or key), None)
            if kind == "workout":
                if not it.get("name_pattern"):
                    it["name_pattern"] = "" if _own_names(str(it.get("sport"))) else _workout_default_pattern(it, out.sport)
                if isinstance(it.get("blocks"), list):
                    used = _ids_in([it["blocks"]])
                    generated[key] = _number_blocks([it["blocks"]], used, "b")
                    lib_ids[key] = used
            if kind == "plan":
                _prepare_plan(it, out, err, lib_ids, take_assumptions)
            parsed[kind].append(it)

    for kind in KINDS:
        for it in parsed[kind]:
            bad = _type_problems(CLASSES[kind], it, f"{COLLECTION[kind]}[{it[KEY_FIELD[kind]]}]")
            if bad:     # a wrong kind of value: reported here, never a crash further on (WP16 3a)
                err(kind, it[KEY_FIELD[kind]], None, _joined(bad))
                continue
            try:
                obj = M.from_dict(CLASSES[kind], it, f"$.{COLLECTION[kind]}[{it[KEY_FIELD[kind]]}]")
            except ValueError as e:
                err(kind, it[KEY_FIELD[kind]], None, messages.text_of(e))
                continue
            if kind == "plan":      # a huge week number would make the preview (built under the write lock) endless
                wk = [obj.weeks] + [d.week for d in obj.days]
                if any(not 1 <= w <= MAX_PLAN_WEEKS for w in wk):
                    err(kind, obj.id, "weeks", _m("exchange.plan_weeks", "Plan '{name}': weeks must be between 1 and {max}",
                                                  name=obj.name or obj.id, max=MAX_PLAN_WEEKS))
                    continue
            out.items(kind).append(obj)
    for p in out.plans:
        P.ensure_day_ids(p, random.Random(p.id))
    # a plan day that changes a block the workout has no id for in the file (exchange/README.md#1-what-a-share-file-is)
    for p in out.plans:
        for d in p.days:
            made = generated.get(d.workout)
            if not made:
                continue
            refs = set((d.overrides or {}).keys()) | set(d.removed or []) | {a.after for a in (d.added or []) if a.after}
            for bid in sorted(refs & made):
                err("plan", p.id, f"days.{d.id}",
                    _m("exchange.block_no_id", "Plan '{name}': {day}: it changes block '{block}' of workout '{workout}', "
                       "which has no id in the file: give that block an id", name=p.name or p.id,
                       day=_week_day(d.week, d.weekday), block=bid, workout=d.workout))
    return out, problems


_SCALAR_NAMES = {str: _m("exchange.scalar.text", "text"), int: _m("exchange.scalar.int", "a whole number"),
                 float: _m("exchange.scalar.float", "a number"), bool: _m("exchange.scalar.bool", "true or false")}


def _kind_word(kind: str) -> str:
    """The item kind as a word in a message ("set", "workout", ...)."""
    return {"zone": _m("exchange.kind.zone", "zone"), "type": _m("exchange.kind.type", "type"),
            "set": _m("exchange.kind.set", "set"), "exercise": _m("exchange.kind.exercise", "exercise"),
            "workout": _m("exchange.kind.workout", "workout"), "plan": _m("exchange.kind.plan", "plan")}.get(kind, kind)


def _joined(bad: Sequence[str]) -> str:
    """The first three problems, "; "-joined, then "(and N more)" (each part keeps its code)."""
    text: str = bad[0]
    for b in bad[1:3]:
        text = _m("exchange.join", "{first}; {next}", first=text, next=b)
    if len(bad) > 3:
        text = _m("exchange.and_more", "{text} (and {count} more)", text=text, count=len(bad) - 3)
    return text


def _type_problems(tp: Any, v: Any, where: str) -> List[str]:
    """The values of a file item that are the wrong kind for the model (``"week": "1"``, a list as a name): the model's
    loader passes scalars through unchecked, and the workspace file never needs this, but a share file is typed by
    hand or by an AI."""
    import typing
    origin = typing.get_origin(tp)
    if tp is Any:
        return []
    if origin is typing.Literal:
        return [] if v in typing.get_args(tp) else [_m("exchange.type.not_one_of", "{where}: {value} is not one of {choices}",
                                                       where=where, value=repr(v),
                                                       choices=", ".join(map(repr, typing.get_args(tp))))]
    if origin is typing.Union or type(tp).__name__ == "UnionType":
        args = [a for a in typing.get_args(tp) if a is not type(None)]
        if v is None:
            return []
        found = [_type_problems(a, v, where) for a in args]
        return [] if any(not f for f in found) else min(found, key=len)
    if origin in (list, List):
        if not isinstance(v, list):
            return [_m("exchange.type.list", "{where}: must be a list", where=where)]
        (item,) = typing.get_args(tp)
        return [p for i, x in enumerate(v) for p in _type_problems(item, x, f"{where}[{i}]")]
    if origin in (dict, Dict):
        if not isinstance(v, dict):
            return [_m("exchange.type.object", "{where}: must be an object", where=where)]
        _, val = typing.get_args(tp)
        return [p for k, x in v.items() for p in _type_problems(val, x, f"{where}.{k}")]
    if dataclasses.is_dataclass(tp):
        if not isinstance(v, dict):
            return [_m("exchange.type.object", "{where}: must be an object", where=where)]
        hints = M._hints(tp)
        return [p for k, x in v.items() if k in hints for p in _type_problems(hints[k], x, f"{where}.{k}")]
    if tp in _SCALAR_NAMES:
        ok = (isinstance(v, bool) if tp is bool else (isinstance(v, (int, float)) and not isinstance(v, bool)) if tp is float
              else (isinstance(v, int) and not isinstance(v, bool)) if tp is int else isinstance(v, str))
        return [] if ok else [_m("exchange.type.scalar", "{where}: {value} must be {kind}", where=where, value=repr(v),
                                 kind=_SCALAR_NAMES[tp])]
    return []


def _prepare_plan(it: Dict[str, Any], out: Bundle, err: Any, lib_ids: Dict[str, PySet[str]], take_assumptions: Any) -> None:
    days = it.get("days")
    if not isinstance(days, list):
        return
    weeks = [d.get("week") for d in days if isinstance(d, dict) and isinstance(d.get("week"), int)]
    if not it.get("weeks"):
        it["weeks"] = max(weeks) if weeks else 1
    if not it.get("anchor"):
        it["anchor"] = "race" if any(isinstance(d, dict) and d.get("race") == "final" for d in days) else "start"
    pid = str(it.get("id"))
    for d in days:
        if not isinstance(d, dict):
            continue
        take_assumptions(d, "plan", pid, str(it.get("name") or pid),
                         _week_day(d.get("week", 1), d.get("weekday", "Mon")))
        roots: List[Any] = [a["block"] for a in (d.get("added") or []) if isinstance(a, dict) and isinstance(a.get("block"), dict)]
        if isinstance(d.get("local_blocks"), list):
            roots.append(d["local_blocks"])
        if roots:
            used = _ids_in(roots) | lib_ids.get(str(d.get("workout")), set())
            _number_blocks(roots, used, "d")


# ============================================================================= import preview
def _plain_numbers(o: Any) -> Any:
    """1.0 -> 1: a browser reads a file with JSON.parse, which cannot tell 1.0 from 1, so the file's numbers must not
    make an item differ from the recipient's (a false clash)."""
    if isinstance(o, float) and o.is_integer():
        return int(o)
    if isinstance(o, dict):
        return {k: _plain_numbers(v) for k, v in o.items()}
    if isinstance(o, list):
        return [_plain_numbers(v) for v in o]
    return o


def _canon(obj: Any, kind: str) -> str:
    return json.dumps(_plain_numbers(_dump(obj, kind)), sort_keys=True, ensure_ascii=False)


def _field(x: Any, name: str) -> Any:
    return x.get(name) if isinstance(x, dict) else getattr(x, name, None)


def _rewrite_set_refs(blocks: Optional[Sequence[M.Block]], mapping: Dict[str, str]) -> None:
    for b in iter_blocks(blocks or []):
        if b.kind == "set" and b.set in mapping:
            b.set = mapping[b.set]


def _rewrite_exercise_refs(blocks: Optional[Sequence[M.Block]], mapping: Dict[str, str]) -> None:
    for b in iter_blocks(blocks or []):
        if b.exercise in mapping:
            b.exercise = mapping[b.exercise]


def _rewrite(workouts: Sequence[M.Workout], plans: Sequence[M.Plan], maps: Dict[str, Dict[str, str]]) -> None:
    """Rewrites the references inside the items to be written after renames: workouts' sets and exercises, plan days'
    workouts, their overrides' sets and their added blocks' sets and exercises."""
    for w in workouts:
        _rewrite_set_refs(w.blocks, maps["set"])
        _rewrite_exercise_refs(w.blocks, maps["exercise"])
    for p in plans:
        for d in p.days:
            if d.workout in maps["workout"]:
                d.workout = maps["workout"][d.workout]
            for ov in (d.overrides or {}).values():
                if ov.set in maps["set"]:
                    ov.set = maps["set"][ov.set]
            for ab in d.added or []:
                _rewrite_set_refs([ab.block], maps["set"])
                _rewrite_exercise_refs([ab.block], maps["exercise"])
            _rewrite_set_refs(d.local_blocks, maps["set"])
            _rewrite_exercise_refs(d.local_blocks, maps["exercise"])


def _zone_text(zone: M.Zone, ws: M.Workspace) -> str:
    """A zone in the recipient's own values ("4:20 - 4:30/km", "220 - 235 W"), else what it is ("88-94 % FTP")."""
    r = zone_row_of(zone, ws).get("resolved")
    if not r or r.get("kind") == "None":
        text = get_sport(zone.sport).definition_text(zone) if r else ""
        return text or _m("exchange.zone.no_target", "no target")
    lo, hi = r.get("low_text"), r.get("high_text")
    unit = get_sport(zone.sport).value_unit(r.get("kind"))
    if r.get("is_cap") or lo is None:
        return _m("exchange.zone.up_to", "up to {high}{unit}", high=hi, unit=unit)
    if hi is None:                                              # one value (an effort, a pace per 100)
        return f"{lo}{unit}"
    return f"{lo} - {hi}{unit}"


def _upsert(tmp: M.Workspace, patch: Patch) -> None:
    coll = patch.path[0]
    items = getattr(tmp, coll)
    kf = M.COLLECTIONS[coll][0]
    obj = M.item_from_dict(coll, patch.after if isinstance(patch.after, dict) else M.to_dict(patch.after))
    for i, it in enumerate(items):
        if getattr(it, kf) == getattr(obj, kf):
            items[i] = obj
            return
    items.append(obj)


def _decisions(raw: Optional[Sequence[Any]]) -> Dict[Tuple[str, str], Dict[str, Any]]:
    out: Dict[Tuple[str, str], Dict[str, Any]] = {}
    for d in raw or []:
        kind, id_, action, new_id = _field(d, "kind"), _field(d, "id"), _field(d, "action"), _field(d, "new_id")
        if kind not in KINDS or not isinstance(id_, str):
            raise ops.bad_request(_m("exchange.decision.unknown", "a decision names an unknown item ({kind} {id})",
                                     kind=repr(kind), id=repr(id_)), "body.decisions")
        if action not in ("rename", "replace", "skip"):
            raise ops.bad_request(_m("exchange.decision.action", "the decision for {kind} '{id}' must be rename, replace "
                                     "or skip", kind=_kind_word(kind), id=id_), "body.decisions")
        if new_id and action != "rename":
            raise ops.bad_request(_m("exchange.decision.new_id", "a new id only goes with rename ({kind} '{id}')",
                                     kind=_kind_word(kind), id=id_), "body.decisions")
        out[(kind, id_)] = {"action": action, "new_id": new_id or None}
    return out


def _gap(sport_key: Optional[str], issue: M.Issue) -> bool:
    try:
        return bool(sport_key) and get_sport(sport_key).profile_gap(issue)
    except KeyError:
        return False


def _fmt_issue(i: M.Issue, sport_key: Optional[str]) -> Dict[str, Any]:
    d = M.to_dict(i)
    gap = i.severity == "error" and _gap(sport_key, i)
    d["profile_gap"] = gap
    d["blocking"] = i.severity == "error" and not gap
    return d


def preview_import(ws: M.Workspace, bundle: Bundle, decisions: Optional[Sequence[Any]], today: dt.date,
                   rng: random.Random, parse_problems: Sequence[Dict[str, Any]] = ()) -> Tuple[Dict[str, Any], List[Patch]]:
    """The import preview and the patches that write it. Never writes. ``decisions`` are the user's
    ``{kind, id, action, new_id}`` for clashing set / workout / plan items (a clash without one is ``rename``); a
    decision on an item that isn't a clash raises ``OpsError`` 422. ``parse_problems`` are ``parse_bundle``'s, shown
    first, as blocking errors.

    The result: ``rows``, ``issues`` (the validator's, on the imported items only), ``assumptions``, ``preview``
    (workouts and plan weeks at the recipient's profile), ``file``, ``blocking`` (errors that stop an apply), ``items``
    (how many items an apply writes), ``imported`` and ``first`` (what the UI opens), ``sports_to_enable`` (the sports of
    the written items the recipient hasn't enabled: an apply is refused until they are, D-W354; one the app has no module
    for is an issue instead). ``patches`` carry the
    replace carry-over of sessions with their own changes (D-W98) on top of the items."""
    asked = _decisions(decisions)
    have = {k: {getattr(x, KEY_FIELD[k]): x for x in getattr(ws, COLLECTION[k])} for k in KINDS}
    incoming = {k: {getattr(x, KEY_FIELD[k]): copy.deepcopy(x) for x in bundle.items(k)} for k in KINDS}
    for p in incoming["plan"].values():
        p.archived = None
    incoming["workout"] = {i: _by_sport(w, "received_workout", ws.profile, have["workout"].get(i))
                           for i, w in incoming["workout"].items()}

    status: Dict[Tuple[str, str], str] = {}
    action: Dict[Tuple[str, str], str] = {}
    new_ids: Dict[Tuple[str, str], str] = {}
    maps: Dict[str, Dict[str, str]] = {"set": {}, "exercise": {}, "workout": {}, "plan": {}}
    matched: Dict[str, M.Exercise] = {}              # the file's exercise id -> the recipient's of the same name
    taken = {k: set(have[k]) | set(incoming[k]) for k in KINDS}       # the recipient's, the file's and the ids given out
    written_sets: Dict[str, M.Set] = {}                               # final id -> the set an apply writes

    def fill(k: str) -> None:
        """The set defaults a write would add (D-W97), so "same" compares what would be stored."""
        if k not in ("workout", "plan") or not incoming[k]:
            return
        cands = [Patch(("sets", i), None, _dump(s, "set")) for i, s in written_sets.items()]
        cands += [Patch((COLLECTION[k], i), None, _dump(x, k)) for i, x in incoming[k].items()]
        done = {p.path: p.after for p in ops.with_set_defaults(ws, cands)}
        for i in list(incoming[k]):
            obj = M.item_from_dict(COLLECTION[k], done[(COLLECTION[k], i)])
            incoming[k][i] = obj

    def stage_exercises() -> None:
        """An exercise is the recipient's when the name is (same sport; case, accents and punctuation aside), whatever
        its id: theirs is used and the file's lines point to it. Else it is added, under another id when the file's is
        taken. Never a clash."""
        if any(kind == "exercise" for kind, _ in asked):
            raise ops.bad_request(_m("exchange.decision.exercise", "an exercise takes no decision: your own of the same "
                                     "name is always used"), "body.decisions")
        for i, x in incoming["exercise"].items():
            x.name, x.cue = one_line(x.name), one_line(x.cue) or None            # as the exercise routes save them
            mine = ops.same_exercise(ws, x.name, x.sport)
            if mine is None:
                status[("exercise", i)] = "add"
                if i in have["exercise"]:
                    nid = ops.exercise_id(x.name or i, taken["exercise"])
                    taken["exercise"].add(nid)
                    maps["exercise"][i] = new_ids[("exercise", i)] = nid
                continue
            matched[i] = mine
            status[("exercise", i)] = "same" if mine.id == i and _canon(mine, "exercise") == _canon(x, "exercise") else "yours"
            if mine.id != i:
                maps["exercise"][i] = mine.id

    def stage(k: str) -> None:
        """Classify the file's items of one kind, then take the user's decisions on its clashes."""
        for i, x in incoming[k].items():
            mine = have[k].get(i)
            if mine is None:
                status[(k, i)] = "add"
            elif k in ("zone", "type"):
                status[(k, i)] = "yours"
            elif _canon(mine, k) == _canon(x, k):
                status[(k, i)] = "same"
            else:
                status[(k, i)] = "clash"
        for (dk, di), d in asked.items():
            if dk != k:
                continue
            if di not in incoming[k]:
                raise ops.bad_request(_m("exchange.decision.no_item", "the file has no {kind} '{id}'",
                                         kind=_kind_word(k), id=di), "body.decisions")
            if status[(k, di)] != "clash":
                why = {"add": _m("exchange.why.add", "it is new, so it is simply added"),
                       "same": _m("exchange.why.same", "you already have exactly this"),
                       "yours": _m("exchange.why.yours", "your own is always used")}[status[(k, di)]]
                raise ops.bad_request(_m("exchange.decision.not_clash", "the {kind} '{id}' isn't a clash ({why}): no "
                                         "decision applies", kind=_kind_word(k), id=di, why=why), "body.decisions")
            if d["new_id"]:
                try:
                    ops.check_new_id(d["new_id"], taken[k], f"{k} id", "new_id")
                except ops.OpsError as e:
                    raise ops.bad_request(e.message, "body.decisions") from None
                taken[k].add(d["new_id"])
                new_ids[(k, di)] = d["new_id"]
        for i, x in incoming[k].items():
            if status[(k, i)] != "clash":
                continue
            action[(k, i)] = asked.get((k, i), {}).get("action", "rename")
            if (k, i) not in new_ids:
                nid = ops.slug_id(ops.LIBRARY_ID[k][0], x.name or i, taken[k])
                taken[k].add(nid)
                new_ids[(k, i)] = nid
            if action[(k, i)] == "rename":
                maps[k][i] = new_ids[(k, i)]
        if k == "set":
            for i, x in incoming[k].items():
                st = status[(k, i)]
                if st == "add" or (st == "clash" and action[(k, i)] != "skip"):
                    s = copy.deepcopy(x)
                    s.id = maps["set"].get(i, i)
                    written_sets[s.id] = s

    # sets -> workouts -> plans: what a workout or plan refers to is settled before it is compared with yours, so a
    # renamed set makes the workouts that use it different from yours too (they are kept beside yours as well)
    stage("zone")
    stage("type")
    stage("set")
    stage_exercises()
    _rewrite(list(incoming["workout"].values()), [], maps)
    fill("workout")
    stage("workout")
    _rewrite([], list(incoming["plan"].values()), maps)
    fill("plan")
    stage("plan")

    # what is written
    writes: Dict[str, List[Any]] = {k: [] for k in KINDS}
    modes: Dict[Tuple[str, str], str] = {}          # (kind, final id) -> add | replace
    for k in KINDS:
        for i, x in incoming[k].items():
            st = status[(k, i)]
            if st == "add" or (st == "clash" and action[(k, i)] in ("rename", "replace")):
                obj = copy.deepcopy(x)
                if (st == "clash" and action[(k, i)] == "rename") or (k == "exercise" and (k, i) in new_ids):
                    setattr(obj, KEY_FIELD[k], new_ids[(k, i)])
                writes[k].append(obj)
                modes[(k, getattr(obj, KEY_FIELD[k]))] = "replace" if st == "clash" and action[(k, i)] == "replace" else "add"

    item_patches = [Patch((COLLECTION[k], getattr(x, KEY_FIELD[k])), None, _dump(x, k)) for k in KINDS for x in writes[k]]
    written = {(p.path[0], p.path[1]): p.after for p in item_patches}
    patches: List[Patch] = list(item_patches)
    # a replaced workout: sessions with their own changes keep them (D-W98); a replaced plan carries its own days
    # Each carry starts from the previous ones (a plan or day used by two replaced workouts keeps both carries).
    plan_paths = {p.path for p in item_patches if p.path[0] == "plans"}
    carried: Dict[Tuple[str, str], Patch] = {}
    cur = None
    for w in writes["workout"]:
        if modes[("workout", w.id)] == "replace":
            cur = cur or copy.deepcopy(ws)
            new = M.item_from_dict("workouts", written[("workouts", w.id)])
            for cp in ops.carry_removed_blocks(cur, have["workout"][w.id], new, rng)[0]:
                if cp.path in plan_paths:
                    continue
                carried[cp.path] = cp
                coll = getattr(cur, cp.path[0])
                obj = M.item_from_dict(cp.path[0], cp.after)
                idx = next(i for i, x in enumerate(coll) if getattr(x, "id", None) == cp.path[1])
                coll[idx] = obj
    patches += list(carried.values())

    # rows
    rows: List[Dict[str, Any]] = []
    today_s = today.isoformat()
    for k in KINDS:
        for i, x in incoming[k].items():
            st = status[(k, i)]
            row: Dict[str, Any] = {"kind": k, "id": i, "name": getattr(x, "name", "") or i, "status": st, "action": None,
                                   "new_id": None, "used_by": None, "note": None}
            if st == "add":
                row["action"], row["new_id"] = "add", new_ids.get((k, i))
            elif st == "same":
                row["action"], row["note"] = "none", _m("exchange.note.same", "you already have this {kind}",
                                                        kind=_kind_word(k))
                if k == "plan" and getattr(have[k].get(i), "archived", False):
                    row["note"] = _m("exchange.note.archived", "{note} (in your archive: restore it to see it)",
                                     note=row["note"])
            elif st == "yours":
                row["action"] = "use_yours"
                mine = matched[i] if k == "exercise" else have[k][i]
                differs = _canon(dataclasses.replace(mine, id=i) if k == "exercise" else mine, k) != _canon(x, k)
                row["note"] = _m("exchange.note.yours", "uses your '{id}' {kind}", id=getattr(mine, KEY_FIELD[k]),
                                 kind=_kind_word(k))
                row["differs"] = differs
                if k == "zone" and differs:
                    mine_t, file_t = _zone_text(mine, ws), _zone_text(x, ws)
                    row["yours"], row["file"] = mine_t, file_t
                    row["note"] = _m("exchange.note.zone_differs", "{note} (yours: {yours}; the file's: {file})",
                                     note=row["note"], yours=mine_t, file=file_t)
            else:
                refs = ops.where_used(ws, k, i)
                sessions = [e for e in refs.entries if e.date >= today_s and not e.frozen]
                row["used_by"] = {"sessions": len(sessions), "plans": sorted(refs.plans), "workouts": sorted(refs.workouts)}
                row["action"], row["new_id"] = action[(k, i)], new_ids[(k, i)]
                if row["action"] == "replace":
                    if k == "plan":
                        row["note"] = _m("exchange.note.replace_plan",
                                         "replaces your plan; calendars it was applied to are not changed")
                    elif sessions:
                        row["note"] = _m("exchange.note.changes_sessions", "changes {count} of your sessions",
                                         count=len(sessions))
                    else:
                        row["note"] = _m("exchange.note.replace", "replaces your {kind}", kind=_kind_word(k))
                elif row["action"] == "skip":
                    row["note"] = _m("exchange.note.skip", "keeps your {kind}; the file's other items use it",
                                     kind=_kind_word(k))
                else:
                    row["note"] = _m("exchange.note.rename", "keeps both: the file's is added as '{id}'", id=row["new_id"])
            row.update(messages.field("note", row["note"]))
            rows.append(row)

    # the temporary workspace: the recipient's library plus what is written (no calendar: not needed here)
    tmp = copy.deepcopy(dataclasses.replace(ws, calendar=[], calendar_weeks=[], plan_instances=[]))
    for p in item_patches:
        _upsert(tmp, p)
    imported_keys = {(k, getattr(x, KEY_FIELD[k])) for k in KINDS for x in writes[k]}
    sport_of = {(k, getattr(x, KEY_FIELD[k])): getattr(x, "sport", None) for k in KINDS for x in getattr(tmp, COLLECTION[k])}
    issues: List[Dict[str, Any]] = [dict(i, profile_gap=False, blocking=True) for i in parse_problems]
    wanted = {s for k in KINDS for x in writes[k] for s in ops.item_sports(COLLECTION[k], x)}
    installed = {sp.key for sp in installed_sports()}
    for s in sorted(wanted - installed):                    # said once, before what it breaks in each item
        issues.append(_fmt_issue(M.Issue(severity="error", where=M.IssueWhere(kind="request", id=None, field="file"),
                                         message=_m("exchange.sport_not_available", "The file has items for {sport}, which "
                                                    "this version of the app doesn't have: they can't be imported",
                                                    sport=ops.sport_label(s))), None))
    found: List[M.Issue] = [i for i in Validator(tmp).run() if (i.where.kind, i.where.id) in imported_keys]
    for p in writes["plan"]:
        for d in ops.mandatory_issues(p, workouts=tmp.workouts, before=ops.days_of(ws)):
            found.append(M.Issue(severity="error", where=M.IssueWhere(**d["where"]), message=d["message"]))
    found += _garmin_name_issues(tmp, writes["workout"])
    seen_issue: PySet[Tuple[Any, ...]] = set()
    for i in found:
        key = (i.severity, i.where.kind, i.where.id, i.where.field, i.message)
        if key in seen_issue:
            continue
        seen_issue.add(key)
        issues.append(_fmt_issue(i, sport_of.get((i.where.kind, i.where.id))))
    for s in sorted(wanted & installed):                    # zones the profile has no value for: a note, never a refusal
        issues += [{**_fmt_issue(i, None), "profile_gap": True} for i in get_sport(s).validate_zones(
            [z for z in tmp.zones if z.sport == s], tmp.profile, units_of(tmp.settings))]
    blocking = sum(1 for i in issues if i["blocking"])

    imported = [{"kind": k, "id": getattr(x, KEY_FIELD[k]), "name": getattr(x, "name", "")}
                for k in ("plan", "workout", "set", "exercise", "type", "zone") for x in writes[k]]
    enabled = enabled_keys(ws.profile)
    first = next((it for k in ("plan", "workout", "set") for it in imported if it["kind"] == k), None)
    result = {
        "file": {"name": bundle.name, "description": bundle.description, "app_version": bundle.app_version,
                 "exported": bundle.exported, "schema": bundle.schema, "sport": bundle.sport, "counts": bundle.counts()},
        "rows": rows, "issues": issues, "assumptions": list(bundle.assumptions),
        "preview": _preview(tmp, writes), "blocking": blocking,
        "error_count": sum(1 for i in issues if i["severity"] == "error"),
        "warning_count": sum(1 for i in issues if i["severity"] == "warning"),
        "items": sum(len(v) for v in writes.values()), "imported": imported, "first": first,
        "sports_to_enable": sorted((wanted & installed) - set(enabled)),
    }
    return result, patches


def zone_row_of(zone: M.Zone, ws: M.Workspace) -> Dict[str, Any]:
    from alex.profile import zone_row
    return zone_row(zone, ws.profile, ws.settings)


def _main_set(w: M.Workout) -> Optional[str]:
    return next((b.set for b in iter_blocks(w.blocks) if b.kind == "set" and b.main), None)


def _main_text(tmp: M.Workspace, w: M.Workout) -> Optional[str]:
    """What ``{main}`` says in the name of a workout without a main set (a swim's biggest line), None when it says nothing
    or can't be known without a session. One with lines of its sport's own that can't be built is like no other."""
    if "{main}" not in w.name_pattern or _main_set(w) is not None:
        return None
    try:
        day = Engine(tmp).resolve_day(M.CalendarEntry(id="", date="", sport=w.sport, workout=w.id))
        return day.name if day.sport.block_kinds() else None
    except EngineError:
        return f"?{w.id}" if get_sport(w.sport).block_kinds() else None
    except KeyError:
        return None


def _garmin_name_issues(tmp: M.Workspace, imported: Sequence[M.Workout]) -> List[M.Issue]:
    """Two different workouts with the same name pattern (and main set) give one Garmin name for sessions of the same km:
    the validator calls that an error for the sessions themselves. Before any session exists it is only a warning, so
    the default Rename of a clash (and importing the starter beside your own library) is never blocked by it. A workout
    without a name pattern is named by its own name."""
    out: List[M.Issue] = []

    def named(w: M.Workout) -> Tuple[Any, ...]:
        if _own_names(w.sport, w):
            return ("name", w.sport, w.name.strip().lower())
        return (w.name_pattern.strip().lower(), _main_set(w) or _main_text(tmp, w))
    names = {v.id: named(v) for v in tmp.workouts} if imported else {}
    for w in imported:
        key = named(w)
        for v in tmp.workouts:
            if v.id != w.id and names[v.id] == key and _own_names(w.sport, w):
                out.append(M.Issue(severity="warning", where=M.IssueWhere(kind="workout", id=w.id, field="name"),
                                   message=_m("exchange.same_workout_name", "Workout '{name}': your workout {other_id} "
                                              "has the same name. Choose Replace or Skip for it, or rename one later.",
                                              name=w.name, other_id=v.id)))
                break
            if v.id != w.id and names[v.id] == key:
                out.append(M.Issue(severity="warning", where=M.IssueWhere(kind="workout", id=w.id, field="name_pattern"),
                                   message=_m("exchange.same_garmin_name", "Workout '{name}': its name pattern is the "
                                              "same as your workout '{other}' ({other_id}), so two sessions of the same "
                                              "distance would get one Garmin name. Choose Replace or Skip for it, or change "
                                              "one name pattern later.", name=w.name, other=v.name, other_id=v.id)))
                break
    return out


# ----------------------------------------------------------------------------- what the items give at the recipient's paces
def _strip_prefix(tmp: M.Workspace, name: str) -> str:
    p = tmp.settings.garmin_prefix or ""
    return name[len(p):] if p and name.startswith(p) else name


def _duration(engine: Engine, day: Any) -> float:
    payload, _, _ = engine.payload(day)
    return float(payload.get("estimatedDurationInSecs") or 0)


def _workout_preview(tmp: M.Workspace, engine: Engine, w: M.Workout) -> Dict[str, Any]:
    """A workout has no size of its own: it is shown at its shortest total, the least that leaves every fill its
    minimum (a workout without fills is built at its fixed distance), in its sport's usual size. One that needs no size is
    built as it is."""
    row: Dict[str, Any] = {"id": w.id, "name": w.name, "km": None, "duration": None, "duration_s": None}
    try:
        sport = get_sport(w.sport)
        note = sport.share_note(w, tmp.profile)
        if note:
            row.update(messages.field("note", note))
        entry = M.CalendarEntry(id="", date="", sport=w.sport, workout=w.id)
        if not sport.mandatory_session_fields(w):
            row["duration_s"] = _duration(engine, engine.resolve_day(entry))
            return row
        kind = sport.size_kind()
        by_km = kind == DISTANCE
        field_ = SIZE_FIELDS[kind]
        rules = sport.fill_rules(kind, tmp.settings)

        def sized(v: float) -> Any:                        # the entry's value for a size in km or seconds
            return round(v, 3) if by_km else f"{int(v) // 3600}:{math.ceil(int(v) % 3600 / 60):02d}"
        most = 1000.0 if by_km else 99 * 3600.0
        setattr(entry, field_, sized(most))
        probe = engine.resolve_day(entry)
        fixed = most - sum(v for _s, v in probe.fills)
        fmin = w.fill_min_km if by_km and w.fill_min_km is not None else rules.minimum
        step = rules.round_to or (0.5 if by_km else 300)
        total = math.ceil((fixed + len(probe.fills) * fmin) / step - 1e-9) * step
        last: Optional[EngineError] = None
        for _ in range(8):
            setattr(entry, field_, sized(total))
            try:
                day = engine.resolve_day(entry)
            except EngineError as e:
                last, total = e, total + step
                continue
            row[field_], row["duration_s"] = round(entry.km, 2) if by_km else entry.duration, _duration(engine, day)
            return row
        raise last or EngineError(_m("exchange.cannot_build", "can't be built"))
    except (EngineError, ValueError, KeyError, ZeroDivisionError) as e:
        row.update(messages.field("issue", str(e.args[0]) if isinstance(e, KeyError)
                                  else (messages.text_of(e) or type(e).__name__)))
    return row


def _plan_preview(tmp: M.Workspace, engine: Engine, p: M.Plan) -> Dict[str, Any]:
    by_week: Dict[int, List[Dict[str, Any]]] = {}
    km: Dict[int, float] = {}
    for d in P.ordered_days(p.days):
        row: Dict[str, Any] = {"day": d.id, "weekday": d.weekday, "name": None, "km": d.km, "duration": d.duration,
                               "duration_s": None}
        if d.race:
            row["race"] = d.race
        e = P.entry_from_day(p, P.PlacedDay(day=d, original_date=_PLACEHOLDER, date=_PLACEHOLDER), "", "")
        try:
            day = engine.resolve_day(e)
            row["name"], row["duration_s"] = _strip_prefix(tmp, day.name), _duration(engine, day)
        except (EngineError, ValueError, KeyError) as ex:
            row.update(messages.field("issue", str(ex.args[0]) if isinstance(ex, KeyError)
                                      else (messages.text_of(ex) or type(ex).__name__)))
        by_week.setdefault(d.week, []).append(row)
        if counts_km(P.day_sport(p, d)):
            km[d.week] = km.get(d.week, 0) + (d.km or 0)
    weeks = []
    for w in sorted(set(by_week) | set(range(1, (p.weeks if isinstance(p.weeks, int) else 0) + 1))):
        days = by_week.get(w, [])
        weeks.append({"week": w, "km": round(km.get(w, 0), 2),
                      "duration_s": round(sum(r["duration_s"] or 0 for r in days)), "days": days})
    return {"id": p.id, "name": p.name, "weeks": weeks}


def _preview(tmp: M.Workspace, writes: Dict[str, List[Any]]) -> Dict[str, Any]:
    engine = Engine(tmp)
    return {"workouts": [_workout_preview(tmp, engine, w) for w in writes["workout"]],
            "plans": [_plan_preview(tmp, engine, p) for p in writes["plan"]]}


# ============================================================================= command line (exchange/README.md)
def _fmt_duration(s: Optional[float]) -> str:
    if not s:
        return "-"
    s = int(round(s))
    return f"{s // 3600}:{s % 3600 // 60:02d}:{s % 60:02d}"


def render_report(result: Dict[str, Any], against: str) -> str:
    """The text ``check`` prints."""
    f = result["file"]
    c = f["counts"]
    lines = [f"Share file: {f['name'] or '(no name)'}  (schema {f['schema']}"
             + "".join(f", {n} {k[:-1] if n == 1 else k}" for k, n in c.items() if n) + ")"]
    if f["description"]:
        lines.append(f"  {f['description']}")
    lines.append(f"Checked against {against}")
    lines.append("")
    lines.append("Items")
    for r in result["rows"]:
        lines.append(f"  {r['status']:<6} {r['kind']:<8} {r['id']:<34} {r['name']}" + (f"  [{r['note']}]" if r["note"] and r["status"] != "add" else ""))
    if not result["rows"]:
        lines.append("  (nothing)")
    lines.append("")
    lines.append("Issues")
    for i in result["issues"]:
        w = i["where"]
        where = f"{w['kind']} {w['id']}" + (f" {w['field']}" if w.get("field") else "") if w.get("id") else w["kind"] + (f" {w['field']}" if w.get("field") else "")
        tag = "ERROR" if i["blocking"] else ("note " if i["profile_gap"] else "warn ")
        lines.append(f"  {tag} {where}: {i['message']}")
    if not result["issues"]:
        lines.append("  (none)")
    lines.append("")
    lines.append("Assumptions")
    for a in result["assumptions"]:
        lines.append(f"  {a['kind']} {a['id']}" + (f" ({a['where']})" if a["where"] else "") + f": {a['text']}")
    if not result["assumptions"]:
        lines.append("  (none)")
    pv = result["preview"]
    if pv["workouts"]:
        lines.append("")
        lines.append("Workouts at the recipient's paces (shortest total)")
        for w in pv["workouts"]:
            lines.append(f"  {w['id']:<34} " + (f"cannot be built: {w['issue']}" if w.get("issue") else
                                                (f"{w['km']:g} km  " if w["km"] is not None else "")
                                                + _fmt_duration(w["duration_s"])
                                                + (f"  ({w['note']})" if w.get("note") else "")))
    for p in pv["plans"]:
        lines.append("")
        lines.append(f"Weekly km, {p['name']}")
        for w in p["weeks"]:
            bad = [d for d in w["days"] if d.get("issue")]
            lines.append(f"  week {w['week']:<3} {w['km']:>6.1f} km  {_fmt_duration(w['duration_s'])}"
                         + (f"  ({len(bad)} day(s) can't be built)" if bad else ""))
        for w in p["weeks"]:
            for d in w["days"]:
                if d.get("issue"):
                    lines.append(f"  week {w['week']} {d['weekday']}: {d['issue']}")
    lines.append("")
    n = result["blocking"]
    lines.append("OK" if n == 0 else (f"{n} error" + ("s" if n != 1 else "")))
    return "\n".join(lines)


def preview_file(ws: M.Workspace, file: Any, decisions: Optional[Sequence[Any]], today: dt.date,
                 rng: random.Random) -> Tuple[Dict[str, Any], List[Patch], Bundle]:
    """``POST /api/exchange/import`` and the batch's ``import_share`` (QoL-22 B1): the size check (413 over 5 MB), the
    parse (422 when it isn't a share file) and ``preview_import``. Returns the preview, the patches and the bundle."""
    if len(json.dumps(file, ensure_ascii=False).encode("utf-8")) > MAX_BYTES:
        why = _m("exchange.too_large", "the share file is larger than 5 MB")
        raise ops.OpsError(413, why, [ops.issue("error", "request", None, "body.file", why)])
    try:
        sport = ops.default_sport(ws)
    except ops.OpsError:
        sport = ""
    try:
        bundle, problems = parse_bundle(file, sport)
    except ShareFileError as e:
        raise ops.bad_request(messages.text_of(e), "body.file") from None
    result, patches = preview_import(ws, bundle, decisions, today, rng, problems)
    return result, patches, bundle


def import_label(bundle: Bundle, items: int) -> str:
    """The undo label of an applied import: Import '<name>' (N items) (D-W203)."""
    return f"Import '{bundle.name or 'share file'}' ({items} item{'s' if items != 1 else ''})"


def check_file(path: Path, folder: Optional[Path], as_json: bool, out: Any, today: Optional[dt.date] = None) -> int:
    """``check``: exit 0 = importable, 1 = blocking errors, 2 = not a share file or unreadable."""
    try:
        data = json.loads(Path(path).read_bytes().decode("utf-8-sig"))
    except (OSError, ValueError) as e:
        print(f"{path}: can't be read as JSON ({e})", file=sys.stderr)
        return 2
    if folder is None:
        ws, against = reference_workspace(), "an empty workspace with the reference profile (10K in 50:00, max HR 185)"
    else:
        wfile = Path(folder) / WORKSPACE_FILE
        try:
            ws, _data, _steps = M.parse_workspace(wfile.read_bytes())       # in memory: no store, no lock, no write
        except (OSError, ValueError) as e:
            print(f"{wfile}: can't be read ({e})", file=sys.stderr)
            return 2
        against = f"the workspace in {folder}"
    try:
        sport = ops.default_sport(ws)
    except ops.OpsError:
        sport = ""
    try:
        bundle, problems = parse_bundle(data, sport)
    except ShareFileError as e:
        print(f"{path}: {e}", file=sys.stderr)
        return 2
    result, _patches = preview_import(ws, bundle, [], today or dt.date.today(), random.Random(1), problems)
    if as_json:
        out.write(json.dumps(result, ensure_ascii=False, indent=1) + "\n")
    else:
        out.write(render_report(result, against) + "\n")
    return 1 if result["blocking"] else 0


def main(argv: Optional[Sequence[str]] = None) -> int:
    ap = argparse.ArgumentParser(prog="python -m alex.exchange", description="Check a share file without writing anything.")
    sub = ap.add_subparsers(dest="cmd", required=True)
    chk = sub.add_parser("check", help="run the import preview on FILE: rows, issues, assumptions, weekly km; no write")
    chk.add_argument("file")
    chk.add_argument("--folder", help="check against this data folder's workspace.json (read only) instead of an empty "
                                      "workspace with the reference profile")
    chk.add_argument("--json", action="store_true", help="print the preview body as JSON")
    args = ap.parse_args(argv)
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8", errors="replace")           # type: ignore[attr-defined]
        except (AttributeError, ValueError):
            pass
    return check_file(Path(args.file), Path(args.folder) if args.folder else None, args.json, sys.stdout)


if __name__ == "__main__":
    sys.exit(main())
