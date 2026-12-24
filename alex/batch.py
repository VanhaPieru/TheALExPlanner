"""The batch: many edits by intent, previewed as one combined diff, applied as ONE undoable change (QoL-22).

docs/architecture.md#ai-access (D-W272, D-W273, D-W274). Pure: no I/O. ``alex/api.py`` serves it as
``POST /api/batch/preview`` (a read) and ``POST /api/batch/apply``; the MCP server (``alex/mcp_server.py``) is its
caller, but any client may use it.

How a batch runs (``run``):

* The operations run **in order on a working copy** of the workspace: each one sees what the ones before it did (import
  a share file, then apply its plan). Each operation is decided by the same code as the screen that does it
  (``alex.ops``, ``alex.find_replace``, ``alex.exchange``, ``alex.quick_add``), then goes through the same write steps
  as a browser write (set defaults, instance baselines, nesting, mandatory fields: ``alex.api.Ctx.write``; then the
  store's own steps: structure, the frozen guard, the schema: ``alex.store.compute_change``).
* An operation that fails (unknown id, still in use, a frozen or past day, a rule) is listed in ``refused`` with its
  index; the others still run. ``strict`` (the MCP default) makes any refusal block the apply.
* A new item may carry a ``ref`` ("$vo2"): later operations may name it by that ref instead of its id (an id given out
  only at preview time). ``import_share`` takes ``refs`` ({"$plan": "<the file's id>"}) since an import may rename.
* The patches of every operation are merged per path (the first ``before``, the last ``after``) into one change.
* An exercise line (WP17 M2c, exchange/README.md#strength-sessions-sport-strength) names one of *My exercises* by its id
or its name; an unknown name adds
  the exercise in the same operation, matched with Garmin's list only when the cached copy has that very name. A Garmin
  pair that isn't in the cached copy is never written.

The vocabulary is ``OPS``. Not in it, on purpose: profile, zones, types, strength phases, settings, athletes,
unfreeze, catch-up, backups and anything Garmin (D-W278). Limits (D-W274): ``MAX_OPS`` operations, ``MAX_PATCHES``
patches, calendar dates from today to today + ``MAX_DAYS_AHEAD`` days.
"""
from __future__ import annotations

import copy
import datetime as dt
import random
import secrets
import threading
from collections import OrderedDict
from dataclasses import dataclass, field
from types import SimpleNamespace
from typing import Any, Callable, Dict, List, Optional, Sequence, Tuple

from alex import exchange, find_replace, garmin_exercises, ops, quick_add
from alex import model as M
from alex import multisport_ops
from alex.messages import msg as _m
from alex.engine import Engine, EngineError
from alex.sports import counts_km, enabled_keys, get_sport, installed_sports
from alex.store import ChangeOp, Patch, StoreError, compute_change
from alex.util import fold_name, session_key
from alex.validate import validate

MAX_OPS = 100
MAX_PATCHES = 1000
MAX_DAYS_AHEAD = 731                  # today + 2 years
PREVIEWS_KEPT = 5
PREVIEW_TTL = dt.timedelta(minutes=15)
LABEL_PREFIX = "Claude: "
ON_CONFLICT = ("add", "replace", "skip")       # never "ask": a batch can't stop to ask
LIBRARY = {"workout": ("workouts", M.Workout), "set": ("sets", M.Set), "plan": ("plans", M.Plan)}
ENTRY_FIELDS = ("workout", "km", "slot", "start", "note", "sport", "overrides", "removed", "added", "local_blocks",
                "strength", "halfway", "duration")          # start: QoL-21 (D-W320), the event's own start, set like slot


class BatchLimit(ops.OpsError):
    """A batch over one of the limits (422 with ``detail.limit``)."""

    def __init__(self, limit: str, message: str):
        super().__init__(422, message, [ops.issue("error", "request", None, "body.ops", message)], {"limit": limit})


class Refused(Exception):
    """One operation refused (its message and issues go to ``refused``)."""

    def __init__(self, message: str, issues: Optional[List[Dict[str, Any]]] = None):
        super().__init__(message)
        self.message, self.issues = message, issues or []


class Work:
    """The working copy: canonical data and its model, plus what the operations need."""

    def __init__(self, data: Dict[str, Any], ws: M.Workspace, today: dt.date, now: dt.datetime, rng: random.Random,
                 catalogue: Optional[Callable[[], List[Dict[str, Any]]]] = None):
        self.data, self.ws, self.today, self.now, self.rng = data, ws, today, now, rng
        self.refs: Dict[str, str] = {}
        self._catalogue = catalogue
        self._entries: Optional[List[Dict[str, Any]]] = None
        self.early: List[Patch] = []                  # what the running operation already wrote (new exercises)
        self.last = today + dt.timedelta(days=MAX_DAYS_AHEAD)

    def entries(self) -> List[Dict[str, Any]]:
        """The cached copy of Garmin's list (empty without one); nothing here ever reads it from Garmin."""
        if self._entries is None:
            self._entries = self._catalogue() if self._catalogue is not None else []
        return self._entries

    def in_list(self, category: str, key: Optional[str]) -> bool:
        return any(e["category"] == category and (e["key"] == key or (key is None and e["general"]))
                   for e in self.entries())

    def write_now(self, patches: List[Patch]) -> None:
        """``patches`` into the working copy before the operation's own, which refer to them (undone when it is
        refused)."""
        patches = prepare(self.ws, patches, self.today)
        new, new_ws, applied = compute_change(self.data, ChangeOp("exercise", patches), origin="user", today=self.today)
        if applied:
            self.data, self.ws = new, new_ws
            self.early += applied


# ----------------------------------------------------------------------------- helpers
def _need(op: Dict[str, Any], name: str) -> Any:
    v = op.get(name)
    if v is None or v == "":
        raise Refused(f"{op.get('op')} needs '{name}'")
    return v


def _date(value: Any, name: str) -> dt.date:
    try:
        return dt.date.fromisoformat(str(value))
    except ValueError:
        raise Refused(f"'{value}' isn't a date (YYYY-MM-DD) ({name})") from None


def _int(value: Any, name: str, lo: Optional[int] = None, hi: Optional[int] = None) -> int:
    if isinstance(value, bool) or not isinstance(value, (int, float)) or int(value) != value:
        raise Refused(f"'{name}' must be a whole number")
    v = int(value)
    if (lo is not None and v < lo) or (hi is not None and v > hi):
        raise Refused(f"'{name}' must be between {lo} and {hi}")
    return v


def _resolve_refs(value: Any, refs: Dict[str, str]) -> Any:
    """Every string that is a known ``ref`` becomes the id it stands for (deep)."""
    if isinstance(value, str):
        return refs.get(value, value)
    if isinstance(value, list):
        return [_resolve_refs(v, refs) for v in value]
    if isinstance(value, dict):
        return {k: _resolve_refs(v, refs) for k, v in value.items()}
    return value


def _set_ref(w: Work, op: Dict[str, Any], new_id: str) -> None:
    ref = op.get("ref")
    if ref is None:
        return
    if not isinstance(ref, str) or not ref.startswith("$") or len(ref) < 2:
        raise Refused("a ref starts with $, e.g. \"$vo2\"")
    if ref in w.refs:
        raise Refused(f"the ref {ref} is already used in this batch")
    w.refs[ref] = new_id


def _decisions(raw: Any) -> List[SimpleNamespace]:
    out = []
    for d in raw or []:
        if not isinstance(d, dict) or not isinstance(d.get("conflict"), str) or not isinstance(d.get("action"), str):
            raise Refused("a decision is {conflict: <plan day id>, action, date?}")
        if d.get("date") is not None:
            _date(d["date"], "decisions.date")
        out.append(SimpleNamespace(conflict=d["conflict"], action=d["action"], date=d.get("date")))
    return out


def _on_conflict(op: Dict[str, Any]) -> str:
    v = op.get("on_conflict") or "add"
    if v not in ON_CONFLICT:
        raise Refused(f"on_conflict is one of {', '.join(ON_CONFLICT)} (a batch can't stop to ask)")
    return v


def _instance(w: Work, op: Dict[str, Any]) -> M.PlanInstance:
    return ops.find_item(w.ws.plan_instances, "id", _need(op, "instance"), "plan instance")


def _bulk(w: Work, items: Sequence[SimpleNamespace]) -> Tuple[List[Patch], Dict[str, Any]]:
    """``ops.bulk`` as the calendar's bulk route calls it; any refused item refuses the operation."""
    used = {e.id for e in w.ws.calendar}

    def new_id() -> str:
        v = ops.random_id("c_", used, w.rng)
        used.add(v)
        return v
    patches, result = ops.bulk(w.ws, items, new_id, False, today=w.today, now=w.now, sport=None)
    if result["refused"]:
        raise Refused(result["refused"][0]["message"], result["refused"])
    return patches, result


def _bulk_item(op: str, id_: str, fields: Optional[Dict[str, Any]] = None,
               move_days: Optional[int] = None) -> SimpleNamespace:
    return SimpleNamespace(op=op, id=id_, entry=None, fields=fields, move_days=move_days)


def _entry(w: Work, id_: str) -> M.CalendarEntry:
    return ops.find_item(w.ws.calendar, "id", id_, "calendar entry")


def _range(w: Work, op: Dict[str, Any]) -> Tuple[dt.date, dt.date]:
    start, end = _date(_need(op, "from"), "from"), _date(_need(op, "to"), "to")
    if end < start:
        raise Refused("'to' is before 'from'")
    return max(start, w.today), end


def _in_range(w: Work, op: Dict[str, Any]) -> List[M.CalendarEntry]:
    """The sessions of ``from``..``to`` from today on, not frozen, of the ``types`` asked (all when none)."""
    start, end = _range(w, op)
    types = op.get("types")
    if types is not None and not (isinstance(types, list) and all(isinstance(t, str) for t in types)):
        raise Refused("'types' is a list of workout type keys")
    wtype = {x.id: x.type for x in w.ws.workouts}
    return sorted((e for e in w.ws.calendar if start.isoformat() <= e.date <= end.isoformat() and not e.frozen
                   and (types is None or wtype.get(e.workout) in types)), key=session_key)


# ----------------------------------------------------------------------------- exercise lines (WP17 M2c)
def _uses_exercises(sport: str) -> bool:
    try:
        return bool(sport) and get_sport(sport).uses_exercises()
    except KeyError:
        return False


def _line_sport(kind: Any) -> Optional[str]:
    """The sport a block kind of its own belongs to (``SportModule.block_kinds``), None for a shared or unknown kind."""
    return next((s.key for s in installed_sports() if kind in s.block_kinds()), None) if isinstance(kind, str) else None


def _has_lines(blocks: Any) -> bool:
    return isinstance(blocks, list) and any(
        isinstance(b, dict) and (b.get("exercise") is not None or _line_sport(b.get("kind")) is not None
                                 or _has_lines(b.get("blocks"))) for b in blocks)


def _sport_of_lines(blocks: Any) -> Optional[str]:
    """The sport the lines of ``blocks`` say by their kind, None when they are exercises or say none."""
    for b in blocks if isinstance(blocks, list) else ():
        if isinstance(b, dict):
            found = _line_sport(b.get("kind")) or _sport_of_lines(b.get("blocks"))
            if found and b.get("exercise") is None:
                return found
    return None


def _new_exercise(w: Work, name: str, sport: str) -> str:
    """A name nobody has yet: the exercise is added, matched only when the cached list has that very name."""
    exact, _ = garmin_exercises.suggest(name, w.entries())
    garmin = M.GarminExercise(category=exact["category"], key=exact["key"]) if exact else None
    patches, obj, _ = ops.create_exercise(w.ws, M.Exercise(name=name, garmin=garmin), sport)
    w.write_now(patches)
    return obj.id


def _lines(w: Work, blocks: Any, sport: str, used: set) -> Any:
    """``blocks`` (as sent) with every line's ``exercise`` as an id, ``kind`` and block id filled when left out."""
    if not isinstance(blocks, list):
        return blocks
    out = []
    for b in blocks:
        if not isinstance(b, dict):
            out.append(b)
            continue
        b = dict(b)
        if b.get("exercise") is not None:
            b.setdefault("kind", "exercise")
            name = b["exercise"]
            if not isinstance(name, str) or not fold_name(name) or name.startswith("$"):
                raise Refused(f"'exercise' is the id or the name of an exercise, not {name!r}")
            if not any(x.id == name for x in w.ws.exercises):
                mine = ops.same_exercise(w.ws, name, ops.exercise_sport(w.ws, sport))
                b["exercise"] = mine.id if mine else _new_exercise(w, name, ops.exercise_sport(w.ws, sport))
        if not b.get("id"):
            n = 1
            while f"b{n}" in used:
                n += 1
            b["id"] = f"b{n}"
            used.add(b["id"])
        if b.get("blocks") is not None:
            b["blocks"] = _lines(w, b["blocks"], sport, used)
        out.append(b)
    return out


def _block_ids(blocks: Any) -> set:
    if not isinstance(blocks, list):
        return set()
    out: set = set()
    for b in blocks:
        if isinstance(b, dict):
            out |= {b.get("id")} | _block_ids(b.get("blocks"))
    return out


def _day_lines(w: Work, day: Dict[str, Any], workout: Any) -> Dict[str, Any]:
    """The added and local blocks of a session or plan day of a sport of lines, their lines resolved."""
    added = day.get("added") if isinstance(day.get("added"), list) else []
    local = day.get("local_blocks")
    blocks = [a.get("block") for a in added if isinstance(a, dict)]
    if not (_has_lines(blocks) or _has_lines(local)):
        return day
    wo = next((x for x in w.ws.workouts if x.id == workout), None)
    sport = wo.sport if wo is not None and _uses_exercises(wo.sport) else ""
    used = _block_ids([M.to_dict(b) for b in wo.blocks] if wo is not None else []) | _block_ids(blocks) \
        | _block_ids(local)
    out = dict(day)
    if added:
        out["added"] = [dict(a, block=_lines(w, [a["block"]], sport, used)[0])
                        if isinstance(a, dict) and isinstance(a.get("block"), dict) else a for a in added]
    if local is not None:
        out["local_blocks"] = _lines(w, local, sport, used)
    return out


def _library_lines(w: Work, kind: str, raw: Dict[str, Any]) -> Dict[str, Any]:
    """``save_workout`` / ``save_plan`` as sent, with exercise names turned into ids. A workout with lines and no sport
    is of the sport they belong to (exercises: the athlete's sport with exercises); a plan day without a sport takes its
    workout's when that differs."""
    old = next((x for x in getattr(w.ws, LIBRARY[kind][0]) if x.id == raw.get("id")), None)
    if kind == "workout":
        if not _has_lines(raw.get("blocks")):
            return raw
        sport = (raw.get("sport") or (old.sport if old is not None else None) or _sport_of_lines(raw["blocks"])
                 or ops.exercise_sport(w.ws, None))
        return dict(raw, sport=sport, blocks=_lines(w, raw["blocks"], sport, _block_ids(raw["blocks"])))
    if kind == "plan" and isinstance(raw.get("days"), list):
        sport = raw.get("sport") or (old.sport if old is not None else None) or ops.default_sport(w.ws)
        workouts = {x.id: x for x in w.ws.workouts}
        days = []
        for d in raw["days"]:
            if isinstance(d, dict):
                d = _day_lines(w, d, d.get("workout"))
                wo = workouts.get(d.get("workout"))
                if wo is not None and not d.get("sport") and wo.sport != sport:
                    d = dict(d, sport=wo.sport)
            days.append(d)
        return dict(raw, days=days)
    return raw


def op_save_exercise(w: Work, op: Dict[str, Any]) -> Tuple[List[Patch], Dict[str, Any]]:
    """One of *My exercises*: a known id changes the keys given, else a new one. ``garmin`` only as a pair of the cached
    copy of Garmin's list (``find_exercise``); null takes the match off."""
    raw = op.get("exercise")
    if not isinstance(raw, dict):
        raise Refused("save_exercise needs 'exercise': {name, id?, per_side?, cue?, garmin?}")
    old = next((x for x in w.ws.exercises if x.id == raw.get("id")), None)
    merged = dict(M.to_dict(old), **raw) if old is not None else dict(raw)
    merged = {k: v for k, v in merged.items() if v is not None}
    try:
        body = M.from_dict(M.Exercise, merged, "$.exercise")
    except ValueError as e:
        raise Refused(str(e)) from None
    pair = body.garmin
    if pair is not None and (old is None or old.garmin != pair) and not w.in_list(pair.category, pair.key):
        message = _m("batch.garmin_pair", "{pair} isn't in the copy of Garmin's exercise list: use a pair find_exercise "
                     "returned", pair=f"{pair.category}/{pair.key or '-'}")
        raise Refused(message, [ops.issue("error", "exercise", body.id or None, "garmin", message)])
    sport = body.sport or (old.sport if old is not None else None)
    if old is not None:
        patches, obj, _ = ops.put_exercise(w.ws, old.id, body)
    else:
        if body.garmin is None and "garmin" not in raw:
            exact, _ = garmin_exercises.suggest(body.name, w.entries())
            if exact:
                body.garmin = M.GarminExercise(category=exact["category"], key=exact["key"])
        patches, obj, _ = ops.create_exercise(w.ws, body, ops.exercise_sport(w.ws, sport))
    _set_ref(w, op, obj.id)
    return patches, {"id": obj.id, "created": old is None}


def _unchecked_pairs(w: Work, patches: List[Patch]) -> List[Patch]:
    """A share file's new exercises keep a Garmin pair only when the cached copy of the list has it."""
    out = []
    for p in patches:
        g = (p.after or {}).get("garmin") if p.path[0] == "exercises" and p.before is None else None
        if g and not w.in_list(g.get("category"), g.get("key")):
            p = Patch(p.path, p.before, {k: v for k, v in p.after.items() if k != "garmin"})
        out.append(p)
    return out


# ----------------------------------------------------------------------------- the operations
def op_add_session(w: Work, op: Dict[str, Any]) -> Tuple[List[Patch], Dict[str, Any]]:
    date = _date(_need(op, "date"), "date").isoformat()
    if op.get("text"):
        q = quick_add.parse(w.ws, str(op["text"]), date=date)
        if q["legs"]:
            raise Refused(f"the quick add '{op['text']}' is several sessions: add each one with its own add_session, then "
                          "join them with join_sessions")
        if q["fill"] is None:
            errors = [i for i in q["issues"] if i.get("severity") == "error"] or q["issues"]
            raise Refused(f"the quick add '{op['text']}' can't be read: "
                          + (errors[0]["message"] if errors else "it names no workout and distance"), errors)
        fill = q["fill"]
        raw = {"date": date, "workout": fill["workout"], "km": q["km"], "duration": q["duration"],
               "overrides": fill["overrides"],
               "removed": fill["removed"], "added": fill["added"], "slot": fill["slot"]}
        for k in ("slot", "start", "note"):
            if op.get(k) is not None:
                raw[k] = op[k]
    else:
        _need(op, "workout")
        raw = {"date": date, **{k: op[k] for k in ENTRY_FIELDS if op.get(k) is not None}}
        raw = _day_lines(w, raw, raw.get("workout"))
    try:
        body = M.from_dict(M.CalendarEntry, raw, "$.op")
    except ValueError as e:
        raise Refused(str(e)) from None
    patches, e, _ = ops.create_entry(w.ws, body, ops.random_id("c_", [x.id for x in w.ws.calendar], w.rng), w.today,
                                     w.now)
    _set_ref(w, op, e.id)
    return patches, {"id": e.id, "date": e.date}


def op_edit_session(w: Work, op: Dict[str, Any]) -> Tuple[List[Patch], Dict[str, Any]]:
    id_ = _need(op, "id")
    fields = op.get("fields")
    if not isinstance(fields, dict) or not fields:
        raise Refused("edit_session needs 'fields' (the session's fields to change)")
    bad = sorted(set(fields) - set(ENTRY_FIELDS) - {"date", "week", "phase", "week_note"})
    if bad:
        raise Refused(f"edit_session can't change {', '.join(bad)}")
    cur = _entry(w, id_)
    fields = _day_lines(w, fields, fields.get("workout") or cur.workout)
    patches, _ = _bulk(w, [_bulk_item("update", id_, fields=fields)])
    return patches, {"id": id_}


def op_move_session(w: Work, op: Dict[str, Any]) -> Tuple[List[Patch], Dict[str, Any]]:
    e = _entry(w, _need(op, "id"))
    if op.get("to") is not None:
        days = (_date(op["to"], "to") - dt.date.fromisoformat(e.date)).days
    else:
        days = _int(_need(op, "days"), "days", -MAX_DAYS_AHEAD, MAX_DAYS_AHEAD)
    patches, _ = _bulk(w, [_bulk_item("move", e.id, move_days=days)])
    return patches, {"id": e.id, "to": (dt.date.fromisoformat(e.date) + dt.timedelta(days=days)).isoformat(),
                     **_moved_with(w, e)}


def _moved_with(w: Work, e: M.CalendarEntry) -> Dict[str, Any]:
    """The other legs of the multisport session a moved session is in: they moved too."""
    return {"moved_with": [x.id for x in multisport_ops.find(w.ws, e.multi.id) if x.id != e.id]} if e.multi else {}


def op_delete_session(w: Work, op: Dict[str, Any]) -> Tuple[List[Patch], Dict[str, Any]]:
    e = _entry(w, _need(op, "id"))
    patches, _ = _bulk(w, [_bulk_item("delete", e.id)])
    return patches, {"id": e.id}


def op_join_sessions(w: Work, op: Dict[str, Any]) -> Tuple[List[Patch], Dict[str, Any]]:
    """Sessions of one day joined into one multisport session, in the order given (WP17 M8)."""
    ids = _need(op, "sessions")
    if not isinstance(ids, list) or not all(isinstance(i, str) for i in ids):
        raise Refused("'sessions' is a list of session ids (or refs), in the order they are done")
    name, gaps = op.get("name"), op.get("gaps")
    if name is not None and not isinstance(name, str):
        raise Refused("'name' is a text")
    if gaps is not None and not (isinstance(gaps, list) and all(g is None or isinstance(g, str) for g in gaps)):
        raise Refused("'gaps' is a list of transitions (m:ss, or null for none), the first one after the first leg")
    body = multisport_ops.join_body(w.ws, ids, name, gaps)
    if not body["legs"]:
        raise Refused("join_sessions needs 'sessions' (two or more)")
    patches, id_, legs, _ = multisport_ops.put(w.ws, body, w.today, w.now, lambda: "", w.rng, take=True)
    _set_ref(w, op, id_)
    return patches, {"id": id_, "sessions": [e.id for e in legs], "date": legs[0].date}


def op_separate_sessions(w: Work, op: Dict[str, Any]) -> Tuple[List[Patch], Dict[str, Any]]:
    """A multisport session (its id, or one of its sessions) back to plain sessions of the same day."""
    v = _need(op, "session")
    e = next((x for x in w.ws.calendar if x.id == v), None)
    if e is not None and e.multi is None:
        raise Refused(f"the session {v} isn't part of a multisport session")
    patches, out, _ = multisport_ops.separate(w.ws, e.multi.id if e is not None else v)
    return patches, {"sessions": out["updated"]}


def op_shift_range(w: Work, op: Dict[str, Any]) -> Tuple[List[Patch], Dict[str, Any]]:
    days = _int(_need(op, "days"), "days", -MAX_DAYS_AHEAD, MAX_DAYS_AHEAD)
    found = _in_range(w, op)
    if not found:
        return [], {"sessions": 0}
    patches, _ = _bulk(w, [_bulk_item("move", e.id, move_days=days) for e in found])
    return patches, {"sessions": len(found)}


def op_scale_km(w: Work, op: Dict[str, Any]) -> Tuple[List[Patch], Dict[str, Any]]:
    factor, add = op.get("factor"), op.get("add_km")
    if (factor is None) == (add is None):
        raise Refused("scale_km needs 'factor' or 'add_km' (one of them)")
    for name, v in (("factor", factor), ("add_km", add)):
        if v is not None and (isinstance(v, bool) or not isinstance(v, (int, float))):
            raise Refused(f"'{name}' must be a number")
    if factor is not None and not 0 < factor <= 3:
        raise Refused("'factor' must be above 0 and at most 3")
    sport = op.get("sport")
    if sport is not None and sport not in {s for s in enabled_keys(w.ws.profile) if "km" in get_sport(s).session_fields()}:
        raise Refused(f"'sport' must be one of the athlete's sports with a distance, not {sport!r}")
    items = []
    found = _in_range(w, op)
    scaled: Dict[str, int] = {}
    for e in found:
        if not e.km or (e.sport != sport if sport is not None else not counts_km(e.sport)):
            continue
        km = e.km * factor if factor is not None else e.km + add
        km = max(0.5, round(km * 2) / 2)                       # rounded to 0.5 km
        if km != e.km:
            items.append(_bulk_item("update", e.id, fields={"km": km}))
            scaled[e.sport] = scaled.get(e.sport, 0) + 1
    patches = _bulk(w, items)[0] if items else []
    return patches, {"sessions": len(items), **_scale_told(found, scaled, sport)}


def _scale_told(found: Sequence[M.CalendarEntry], scaled: Dict[str, int], sport: Optional[str]) -> Dict[str, Any]:
    """What ``scale_km`` says when the range holds sessions a scaling by km doesn't cover (a ride sized by time): the
    sessions scaled and the ones left alone, by sport. Nothing for the sports counted in km."""
    skipped: List[Dict[str, Any]] = []

    def skip(key: str, n: int, reason: str) -> None:
        if n:
            skipped.append({"sport": key, "sessions": n, "reason": reason})
    for key in dict.fromkeys(e.sport for e in found):
        try:
            sized = "km" in get_sport(key).session_fields()
        except KeyError:
            continue
        if not sized or (sport is None and counts_km(key)) or (sport is not None and key != sport):
            continue
        mine = [e for e in found if e.sport == key]
        if sport is None:
            skip(key, sum(1 for e in mine if e.km), f'sized by km, but {key} isn\'t counted in km: give "sport": "{key}" to '
                 "scale them")
        skip(key, sum(1 for e in mine if not e.km), "no km: sized by a duration, or by their steps")
    return {"scaled": scaled, "skipped": skipped} if skipped or sport is not None else {}


_FIND = ("workout", "set", "reps", "length")
_CHANGE = ("workout", "set", "sets", "reps", "length", "unit", "recovery_pct", "halfway", "strength", "slot", "km",
           "duration")


def op_replace(w: Work, op: Dict[str, Any]) -> Tuple[List[Patch], Dict[str, Any]]:
    find, change = op.get("find") or {}, op.get("change") or {}
    if not isinstance(find, dict) or not isinstance(change, dict):
        raise Refused("replace needs 'find' and 'change' objects (as the find-and-replace request)")
    for name, obj, keys in (("find", find, _FIND), ("change", change, _CHANGE)):
        bad = sorted(set(obj) - set(keys))
        if bad:
            raise Refused(f"'{name}' has no field {', '.join(bad)}")
    if op.get("from") is not None and _date(op["from"], "from") < w.today:
        op = dict(op, **{"from": w.today.isoformat()})
    req = SimpleNamespace(from_=op.get("from"), to=op.get("to"), instance=op.get("instance"),
                          find=SimpleNamespace(**{k: find.get(k) for k in _FIND}),
                          change=SimpleNamespace(**{k: change.get(k) for k in _CHANGE}),
                          reset_own=bool(op.get("reset_own")), only=op.get("only"))
    patches, result = find_replace.plan_request(w.ws, req, True, w.today)
    return patches, {"changed": result["changed"], "skipped": len(result["skipped"]),
                     "unchanged": result["unchanged"]}


def op_set_week(w: Work, op: Dict[str, Any]) -> Tuple[List[Patch], Dict[str, Any]]:
    monday = str(_need(op, "monday"))
    for k in ("label", "phase", "note"):
        if op.get(k) is not None and not isinstance(op[k], str):
            raise Refused(f"'{k}' is a text")
    if len(op.get("label") or "") > 80 or len(op.get("phase") or "") > 80 or len(op.get("note") or "") > 500:
        raise Refused("a week label or phase is at most 80 characters, a note 500")
    # Fix pack 2 (R9): a key left out keeps the week's value (as the note already did); "" or null clears it
    cur = next((x for x in w.ws.calendar_weeks if x.week_start == monday), None)
    label = op["label"] if "label" in op else (cur.label if cur else None)
    phase = op["phase"] if "phase" in op else (cur.phase if cur else None)
    patches, _, _ = ops.week_write(w.ws, monday, label, phase, op.get("note"), "note" in op)
    return patches, {"monday": monday}


def _save(kind: str) -> Callable[[Work, Dict[str, Any]], Tuple[List[Patch], Dict[str, Any]]]:
    collection, cls = LIBRARY[kind]

    def run(w: Work, op: Dict[str, Any]) -> Tuple[List[Patch], Dict[str, Any]]:
        raw = op.get(kind)
        if not isinstance(raw, dict):
            raise Refused(f"save_{kind} needs '{kind}': the whole {kind} object")
        raw = _library_lines(w, kind, raw)
        try:
            body = M.from_dict(cls, raw, f"$.{kind}")
        except ValueError as e:
            raise Refused(str(e)) from None
        known = {x.id for x in getattr(w.ws, collection)}
        if body.id and body.id in known:
            patches, obj, _ = ops.put_library(w.ws, kind, body.id, body, w.rng)
            created = False
        else:
            patches, obj, _ = ops.create_library(w.ws, kind, body, body.sport or ops.default_sport(w.ws), w.rng)
            created = True
        _set_ref(w, op, obj.id)
        return patches, {"id": obj.id, "created": created}
    return run


def _delete(kind: str) -> Callable[[Work, Dict[str, Any]], Tuple[List[Patch], Dict[str, Any]]]:
    def run(w: Work, op: Dict[str, Any]) -> Tuple[List[Patch], Dict[str, Any]]:
        id_ = _need(op, "id")
        patches, _ = ops.delete_library(w.ws, kind, id_)
        return patches, {"id": id_}
    return run


def op_archive_plan(w: Work, op: Dict[str, Any]) -> Tuple[List[Patch], Dict[str, Any]]:
    id_ = _need(op, "id")
    patches, _ = ops.set_archived(w.ws, id_, True)
    return patches, {"id": id_}


def op_apply_plan(w: Work, op: Dict[str, Any]) -> Tuple[List[Patch], Dict[str, Any]]:
    plan = ops.find_item(w.ws.plans, "id", _need(op, "plan"), "plan")
    anchor = op.get("anchor")
    if anchor not in (None, "race", "start"):
        raise Refused("anchor is race or start")
    patches, res = ops.apply_plan(w.ws, plan, anchor_date=_date(_need(op, "anchor_date"), "anchor_date"), anchor=anchor,
                                  day_shift=_int(op.get("day_shift") or 0, "day_shift", -3, 3),
                                  on_conflict=_on_conflict(op), decisions=_decisions(op.get("decisions")),
                                  today=w.today, rng=w.rng)
    _set_ref(w, op, res["instance"].id)
    return patches, {"instance": res["instance"].id, "sessions": len(res["entries"]), "skipped": res["skipped"]}


def op_shift_plan(w: Work, op: Dict[str, Any]) -> Tuple[List[Patch], Dict[str, Any]]:
    inst = _instance(w, op)
    move = op.get("move_days")
    shift = op.get("day_shift")
    patches, out = ops.shift_instance(
        w.ws, inst, move_days=None if move is None else _int(move, "move_days", -MAX_DAYS_AHEAD, MAX_DAYS_AHEAD),
        day_shift=None if shift is None else _int(shift, "day_shift", -3, 3), decisions=_decisions(op.get("decisions")),
        today=w.today, execute=True, on_conflict=_on_conflict(op))
    return patches, {"instance": inst.id, "moved": len(out.get("updated") or []), "removed": len(out.get("deleted") or [])}


def op_update_from_plan(w: Work, op: Dict[str, Any]) -> Tuple[List[Patch], Dict[str, Any]]:
    inst = _instance(w, op)
    take = op.get("take_plan") or []
    if not (isinstance(take, list) and all(isinstance(t, str) for t in take)):
        raise Refused("'take_plan' is a list of plan day ids")
    patches, out = ops.plan_update(w.ws, inst, today=w.today, take_plan=take, decisions=_decisions(op.get("decisions")),
                                   on_conflict=_on_conflict(op), execute=True, names=False, rng=w.rng)
    return patches, {"instance": inst.id, "added": len(out.get("created") or []), "changed": len(out.get("updated") or []),
                     "removed": len(out.get("deleted") or [])}


def op_remove_plan(w: Work, op: Dict[str, Any]) -> Tuple[List[Patch], Dict[str, Any]]:
    inst = _instance(w, op)
    patches, out = ops.remove_instance(w.ws, inst, w.today)
    return patches, {"instance": inst.id, "deleted": len(out.get("deleted") or [])}


def op_import_share(w: Work, op: Dict[str, Any]) -> Tuple[List[Patch], Dict[str, Any]]:
    file = _need(op, "file")
    refs = op.get("refs") or {}
    if not isinstance(refs, dict) or not all(isinstance(k, str) and k.startswith("$") and isinstance(v, str)
                                             for k, v in refs.items()):
        raise Refused("'refs' maps a ref (\"$plan\") to the id an item has in the file")
    result, patches, bundle = exchange.preview_file(w.ws, file, op.get("decisions"), w.today, w.rng)
    if result["blocking"]:
        bad = [i for i in result["issues"] if i.get("blocking")]
        raise Refused(f"the share file has {result['blocking']} problem(s) that stop the import: "
                      + (bad[0]["message"] if bad else ""), [{k: i[k] for k in ("severity", "where", "message")}
                                                              for i in bad])
    final = {}
    for r in result["rows"]:
        final[r["id"]] = r["new_id"] if r.get("action") == "rename" and r.get("new_id") else r["id"]
    for ref, fid in refs.items():
        if fid not in final:
            raise Refused(f"the file has no item '{fid}' (refs)")
        if ref in w.refs:
            raise Refused(f"the ref {ref} is already used in this batch")
        w.refs[ref] = final[fid]
    patches = _unchecked_pairs(w, patches)
    return patches, {"items": result["items"], "imported": result["imported"],
                     "assumptions": result["assumptions"], "name": bundle.name,
                     "renamed": {k: v for k, v in final.items() if k != v}}


OPS: Dict[str, Callable[[Work, Dict[str, Any]], Tuple[List[Patch], Dict[str, Any]]]] = {
    "add_session": op_add_session, "edit_session": op_edit_session, "move_session": op_move_session,
    "delete_session": op_delete_session, "join_sessions": op_join_sessions,
    "separate_sessions": op_separate_sessions, "shift_range": op_shift_range, "scale_km": op_scale_km,
    "replace": op_replace, "set_week": op_set_week,
    "save_exercise": op_save_exercise, "save_workout": _save("workout"), "save_set": _save("set"), "save_plan": _save("plan"),
    "delete_workout": _delete("workout"), "delete_set": _delete("set"), "delete_plan": _delete("plan"),
    "archive_plan": op_archive_plan,
    "apply_plan": op_apply_plan, "shift_plan": op_shift_plan, "update_from_plan": op_update_from_plan,
    "remove_plan": op_remove_plan, "import_share": op_import_share,
}


# ----------------------------------------------------------------------------- running a batch
def prepare(ws: M.Workspace, patches: List[Patch], today: dt.date) -> List[Patch]:
    """The user-side write steps of ``alex.api.Ctx.write`` (the other legs of a multisport session, set defaults D-W97, the
    size another workout can't have, instance baselines D-W186, the rules of ``ops.check_items``): the batch's patches go
    through them exactly as a browser write's."""
    patches = ops.with_legs(ws, patches, today)
    patches = ops.with_set_defaults(ws, patches)
    patches = ops.without_unused_sizes(ws, patches)
    patches = ops.with_instance_baselines(ws, patches)
    ops.check_items(ws, patches, today)
    return patches


def _check_dates(w: Work, patches: Sequence[Patch]) -> None:
    """No past dates, nothing past today + 2 years (D-W274): every calendar patch's date before and after, and every
    week row's week (a week that ends before today is past)."""
    first, last = w.today.isoformat(), w.last.isoformat()
    for p in patches:
        if p.path[0] == "calendar":
            cur = next((e for e in w.ws.calendar if e.id == p.path[1]), None)
            dates = [d for d in ((cur.date if cur else None), (p.after or {}).get("date")) if d]
            for d in dates:
                if d < first:
                    raise Refused(f"{d} is in the past: a batch never changes a day before today",
                                  [ops.issue("error", "calendar", p.path[1], "date", f"{d} is before today")])
                if d > last:
                    raise Refused(f"{d} is more than two years ahead (a batch reaches up to {last})",
                                  [ops.issue("error", "calendar", p.path[1], "date", f"{d} is after {last}")])
        elif p.path[0] == "calendar_weeks":
            monday = dt.date.fromisoformat(p.path[1])
            if monday + dt.timedelta(days=6) < w.today or monday > w.last:
                raise Refused(f"the week of {p.path[1]} is outside today .. today + 2 years")


def past_days(ws: M.Workspace, patches: Sequence[Patch], today: dt.date) -> List[str]:
    """Fix pack 2 (m6): the days before ``today`` that ``patches`` would touch, by the batch's own rule (a calendar
    entry's date as it is now and as written; the Monday of a week row whose week ended), sorted. An AI client's undo
    refuses them as a batch would: an undo after midnight could otherwise put a session on yesterday."""
    first = today.isoformat()
    dates = {e.id: e.date for e in ws.calendar}
    out: set = set()
    for p in patches:
        if p.path[0] == "calendar" and len(p.path) > 1:
            for d in (dates.get(p.path[1]), (p.after or {}).get("date")):
                if d and d < first:
                    out.add(d)
        elif p.path[0] == "calendar_weeks" and len(p.path) > 1:
            if dt.date.fromisoformat(p.path[1]) + dt.timedelta(days=6) < today:
                out.add(p.path[1])
    return sorted(out)


def _merge(patches: Sequence[Patch]) -> List[Patch]:
    """Per path, the first ``before`` and the last ``after``; paths that end where they started are dropped."""
    out: Dict[Tuple[str, ...], Patch] = {}
    for p in patches:
        if p.path in out:
            out[p.path] = Patch(p.path, out[p.path].before, copy.deepcopy(p.after))
        else:
            out[p.path] = Patch(p.path, copy.deepcopy(p.before), copy.deepcopy(p.after))
    return [p for p in out.values() if p.before != p.after]


def run(data: Dict[str, Any], ws: M.Workspace, ops_in: Sequence[Any], *, today: dt.date, now: dt.datetime,
        rng: random.Random, catalogue: Optional[Callable[[], List[Dict[str, Any]]]] = None) -> Dict[str, Any]:
    """Run ``ops_in`` in order on a working copy of ``data`` / ``ws`` (the store's canonical data and model). Returns
    ``patches`` (merged, ``before`` filled), ``results`` (one per operation: ``ok`` + its own result, or the
    refusal), ``refused`` (the refusals with their index), ``data`` / ``workspace`` (the result). Raises ``BatchLimit``
    (422) past the limits."""
    if not isinstance(ops_in, (list, tuple)):
        raise BatchLimit("operations", "ops is a list of operations")
    if len(ops_in) > MAX_OPS:
        raise BatchLimit("operations", f"a batch holds at most {MAX_OPS} operations ({len(ops_in)} sent)")
    w = Work(copy.deepcopy(data), copy.deepcopy(ws), today, now, rng, catalogue)
    done: List[Patch] = []
    results: List[Dict[str, Any]] = []
    refused: List[Dict[str, Any]] = []
    for i, raw in enumerate(ops_in):
        name = raw.get("op") if isinstance(raw, dict) else None
        before, w.early = (w.data, w.ws), []
        try:
            if name not in OPS:
                raise Refused(f"unknown operation {name!r}: one of {', '.join(OPS)} (the profile, sports, zones, types "
                              "and settings are changed in the app, by the athlete)")
            op = _resolve_refs(raw, w.refs)
            patches, out = OPS[name](w, op)
            patches = prepare(w.ws, patches, today)
            _check_dates(w, patches)
            new, new_ws, applied = compute_change(w.data, ChangeOp(name, patches), origin="user", today=today)
            if applied:
                w.data, w.ws = new, new_ws
            done += w.early + applied
            results.append({"index": i, "op": name, "ok": True, "patches": len(w.early + applied), **out})
        except Refused as e:
            row = {"index": i, "op": name, "error": e.message, "issues": e.issues}
        except ops.OpsError as e:
            row = {"index": i, "op": name, "error": e.message, "issues": e.issues}
        except StoreError as e:
            row = {"index": i, "op": name, "error": e.message, "issues": e.issues}
        except ValueError as e:                    # a model or plan rule (e.g. plans.PlanApplyError)
            row = {"index": i, "op": name, "error": str(e), "issues": []}
        except (TypeError, AttributeError, LookupError, ArithmeticError) as e:      # a list where a text goes, ...
            row = {"index": i, "op": name, "error": f"a value of this operation isn't of the kind it takes ({e})",
                   "issues": []}
        else:
            continue
        w.data, w.ws = before
        refused.append(row)
        results.append(dict(row, ok=False))
    merged = _merge(done)
    if len(merged) > MAX_PATCHES:
        raise BatchLimit("patches", f"a batch writes at most {MAX_PATCHES} items ({len(merged)} here): split it")
    return {"patches": merged, "results": results, "refused": refused, "data": w.data, "workspace": w.ws,
            "refs": dict(w.refs)}


def label_of(label: Any, actor_ai: bool) -> str:
    """The change's label: the caller's, prefixed "Claude: " when the AI applies it (D-W276)."""
    text = " ".join(str(label or "").split())[:120] or "Batch edit"
    if actor_ai and not text.startswith(LABEL_PREFIX):
        text = LABEL_PREFIX + text
    return text


# ----------------------------------------------------------------------------- the preview's readable parts
def _week(d: str) -> str:
    return ops.monday_of(dt.date.fromisoformat(d)).isoformat()


def summary(before: M.Workspace, after: M.Workspace, patches: Sequence[Patch]) -> Dict[str, Any]:
    """Counts per kind (sessions added / changed / moved / removed; library, applied plans, week rows (label, phase,
    note), zones and types added / changed / removed, and any other part a batch touches) and the km of every week the
    batch touches, before and after. Fix pack 2 (R9): every patch is counted somewhere, so the user sees it."""
    def counts() -> Dict[str, int]:
        return {"added": 0, "changed": 0, "removed": 0}
    sessions = {"added": 0, "changed": 0, "moved": 0, "removed": 0}
    library, plans, week_rows, zones, types = counts(), counts(), counts(), counts(), counts()
    other: Dict[str, Dict[str, int]] = {}
    weeks: set = set()
    for p in patches:
        top = p.path[0]
        kind = "added" if p.before is None else "removed" if p.after is None else "changed"
        if top == "calendar":
            if kind == "changed" and p.before.get("date") != p.after.get("date"):
                kind = "moved"
            sessions[kind] += 1
            for x in (p.before, p.after):
                if x and x.get("date"):
                    weeks.add(_week(x["date"]))
        elif top in ("workouts", "sets", "plans"):
            library[kind] += 1
        elif top == "plan_instances":
            plans[kind] += 1
        elif top == "calendar_weeks":
            weeks.add(p.path[1])
            week_rows[kind] += 1
        elif top == "zones":
            zones[kind] += 1
        elif top == "types":
            types[kind] += 1
        else:                                         # e.g. strength phases an import adds
            other.setdefault(top, counts())[kind] += 1

    def km(ws: M.Workspace) -> Dict[str, float]:
        out: Dict[str, float] = {}
        for e in ws.calendar:
            wk = _week(e.date)
            if wk in weeks and counts_km(e.sport):
                out[wk] = out.get(wk, 0.0) + ops._entry_km(e)
        return out
    kb, ka = km(before), km(after)
    return {"sessions": sessions, "library": library, "plans": plans, "week_rows": week_rows, "zones": zones,
            "types": types, **({"other": other} if other else {}),
            "km_by_week": [{"week_start": wk, "km_before": round(kb.get(wk, 0.0), 2), "km_after": round(ka.get(wk, 0.0), 2)}
                           for wk in sorted(weeks)]}


def exercise_report(after: M.Workspace, patches: Sequence[Patch]) -> Dict[str, Any]:
    """WP17 M2c: what a batch does with exercise lines, for the athlete to see before saying yes: the workouts it writes
    as their lines, the exercises it adds (with their Garmin match), and those its items use that have none. Empty when
    nothing it writes has a line."""
    workouts = {x.id: x for x in after.workouts}
    used: set = set()
    written: List[M.Workout] = []
    new: List[str] = []
    for p in patches:
        top, obj = p.path[0], p.after
        if obj is None or top not in ("exercises", "workouts", "plans", "calendar"):
            continue
        if top == "exercises":
            if p.before is None:
                new.append(p.path[1])
            used.add(p.path[1])
            continue
        item = next((x for x in getattr(after, top) if x.id == p.path[1]), None)
        if item is None:
            continue
        if top == "workouts":
            used |= ops.block_exercises(item.blocks)
            if _uses_exercises(item.sport):
                written.append(item)
            continue
        for day in item.days if top == "plans" else [item]:
            wo = workouts.get(day.workout)
            gone = set(day.removed or [])
            if day.local_blocks is None and wo is not None:
                used |= ops.block_exercises([b for b in wo.blocks if b.id not in gone])
            used |= ops.day_exercises(day)
    mine = {x.id: x for x in after.exercises}
    out: Dict[str, Any] = {}
    if written:
        out["workouts"] = []
        for wo in written:
            row: Dict[str, Any] = {"id": wo.id, "name": wo.name}
            try:
                pv = ops.preview_workout(after, workout=wo.id, definition=None, date=None, km=None, overrides={},
                                         removed=[], added=[], local_blocks=None, halfway=None)
                row.update(lines=pv.get("lines"), duration=wo.duration, estimate_sec=pv.get("estimate_sec"))
            except ops.OpsError:                        # a workout that can't be built: its issues are listed
                pass
            out["workouts"].append(row)

    def brief(i: str) -> Dict[str, Any]:
        x = mine[i]
        return {"id": x.id, "name": x.name, "garmin": M.to_dict(x.garmin) if x.garmin else None}
    if new:
        out["new"] = [brief(i) for i in new if i in mine]
    bare = [brief(i) for i in sorted(used) if i in mine and mine[i].garmin is None]
    if bare:
        out["no_garmin_exercise"] = bare
    return out


def line_report(after: M.Workspace, patches: Sequence[Patch]) -> List[Dict[str, Any]]:
    """The workouts a batch writes in a sport of typed lines without exercises (a swim), as the athlete reads them:
    ``{id, name, lines, estimate_sec, total, pool}``."""
    out: List[Dict[str, Any]] = []
    for wo in after.workouts:
        if not any(p.path[:2] == ("workouts", wo.id) and p.after is not None for p in patches):
            continue
        sport = get_sport(wo.sport) if wo.sport in {s.key for s in installed_sports()} else None
        if sport is None or not sport.block_kinds() or sport.uses_exercises():
            continue
        row: Dict[str, Any] = {"id": wo.id, "name": wo.name}
        engine = Engine(after)
        try:
            day = engine.resolve_day(M.CalendarEntry(id="", date="", sport=wo.sport, workout=wo.id))
            engine.payload(day)
            row.update(lines=sport.event_lines(day), estimate_sec=day.duration_s, **sport.session_facts(day))
        except EngineError:                                 # one that can't be built: its issues are listed
            pass
        out.append(row)
    return out


def diff_rows(before: M.Workspace, after: M.Workspace, before_data: Dict[str, Any],
              after_data: Dict[str, Any]) -> List[Dict[str, Any]]:
    """``ops.workspace_diff`` (ItemDiff rows), with each calendar row made readable: the date, the name sent to Garmin
    and the km, before and after."""
    rows = ops.workspace_diff(before_data, after_data)
    ids = {r["id"] for r in rows if r["kind"] == "calendar"}
    if not ids:
        return rows
    nb = ops.resolved_names(before, [e for e in before.calendar if e.id in ids])
    na = ops.resolved_names(after, [e for e in after.calendar if e.id in ids])
    eb = {e.id: e for e in before.calendar if e.id in ids}
    ea = {e.id: e for e in after.calendar if e.id in ids}
    for r in rows:
        if r["kind"] != "calendar":
            continue
        b, a = eb.get(r["id"]), ea.get(r["id"])
        r["session"] = {"date_before": b.date if b else None, "date_after": a.date if a else None,
                        "name_before": (nb.get(r["id"]) or {}).get("name"), "name_after": (na.get(r["id"]) or {}).get("name"),
                        "km_before": b.km if b else None, "km_after": a.km if a else None}
        for key, names, e in (("lines_before", nb, b), ("lines_after", na, a)):
            if e is not None and "lines" in (names.get(r["id"]) or {}):
                r["session"][key] = names[r["id"]]["lines"]
        if (b and b.multi) or (a and a.multi):             # what the multisport session is called, and which leg this is
            for side, e in (("before", b), ("after", a)):
                r["session"][f"multi_{side}"] = {"id": e.multi.id, "leg": e.multi.leg} if e and e.multi else None
        if (b and b.duration) or (a and a.duration):
            r["session"].update(duration_before=b.duration if b else None, duration_after=a.duration if a else None)
    rows.sort(key=lambda r: (r["kind"] != "calendar", ((r.get("session") or {}).get("date_after")
                                                       or (r.get("session") or {}).get("date_before") or ""), r["id"]))
    return rows


def new_issues(before: Sequence[Any], after: Sequence[Any]) -> List[Dict[str, Any]]:
    """The validation issues of the result that weren't there before."""
    def key(i: Dict[str, Any]) -> Tuple[Any, ...]:
        w = i.get("where") or {}
        return (i.get("severity"), w.get("kind"), w.get("id"), w.get("field"), i.get("message"))
    old = {key(M.to_dict(i) if not isinstance(i, dict) else i) for i in before}
    out = []
    for i in after:
        d = M.to_dict(i) if not isinstance(i, dict) else i
        if key(d) not in old:
            out.append(d)
    return out


# ----------------------------------------------------------------------------- previews (D-W273)
@dataclass
class Preview:
    """A preview kept in memory: only exactly this can be applied (like Garmin's dry run, D-W141)."""
    id: str
    etag: str
    athlete: Optional[str]
    date: str
    created: dt.datetime
    label: str
    patches: List[Patch]
    strict: bool
    refused: int
    issues: List[Dict[str, Any]] = field(default_factory=list)
    actor: str = "app"                    # "ai" when an AI client made the preview: its apply is logged as the AI's

    @property
    def can_apply(self) -> bool:
        return bool(self.patches) and not (self.strict and self.refused)


class Previews:
    """The last ``PREVIEWS_KEPT`` previews, each for ``PREVIEW_TTL``. Cleared when the app restarts (memory only) and
    when the open athlete changes (``AppState.open_folder``)."""

    def __init__(self) -> None:
        self._items: "OrderedDict[str, Preview]" = OrderedDict()
        self._lock = threading.Lock()

    def _expire(self, now: dt.datetime) -> None:
        for k in [k for k, p in self._items.items() if now - p.created > PREVIEW_TTL]:
            del self._items[k]

    def add(self, p: Preview) -> None:
        with self._lock:
            self._expire(p.created)
            self._items[p.id] = p
            while len(self._items) > PREVIEWS_KEPT:
                self._items.popitem(last=False)

    def get(self, preview_id: str, now: dt.datetime) -> Optional[Preview]:
        with self._lock:
            self._expire(now)
            return self._items.get(preview_id)

    def drop(self, preview_id: str) -> None:
        with self._lock:
            self._items.pop(preview_id, None)

    def clear(self) -> None:
        with self._lock:
            self._items.clear()


def build_preview(store: Any, ops_in: Sequence[Any], *, label: Any, actor_ai: bool, strict: bool, today: dt.date,
                  now: dt.datetime, rng: random.Random, athlete: Optional[Dict[str, Any]],
                  catalogue: Optional[Callable[[], List[Dict[str, Any]]]] = None) -> Tuple[Dict[str, Any], Preview]:
    """``POST /api/batch/preview``: run the batch on a working copy, then check the merged change with
    ``Store.check_change`` (the same steps ``apply_change`` takes): the patches it gives are what apply writes, and
    the workspace it gives is the one the diff, the week km and the new issues describe. Writes nothing."""
    data, before = store.data(), store.workspace()
    etag = store.etag
    out = run(data, before, ops_in, today=today, now=now, rng=rng, catalogue=catalogue)
    text = label_of(label, actor_ai)
    patches = prepare(before, out["patches"], today) if out["patches"] else []
    if patches:
        chk = store.check_change(ChangeOp(text, patches))
        patches, after, after_data = chk.patches, chk.workspace, chk.data
    else:
        after, after_data = before, data
    if len(patches) > MAX_PATCHES:
        raise BatchLimit("patches", f"a batch writes at most {MAX_PATCHES} items ({len(patches)} here): split it")
    issues = new_issues(validate(before), validate(after)) if patches else []
    p = Preview(id="bp_" + secrets.token_hex(8), etag=etag, athlete=(athlete or {}).get("id"), date=today.isoformat(),
                created=now, label=text, patches=patches, strict=strict, refused=len(out["refused"]), issues=issues,
                actor="ai" if actor_ai else "app")
    counts = summary(before, after, patches)
    lines = exercise_report(after, patches)
    if lines:
        counts["exercises"] = lines
    written = line_report(after, patches)
    if written:
        counts["workouts"] = written
    body = {"preview_id": p.id, "etag": etag, "expires": (now + PREVIEW_TTL).replace(microsecond=0).isoformat(),
            "athlete": athlete, "label": text, "strict": strict, "can_apply": p.can_apply,
            "summary": counts,
            "diff": diff_rows(before, after, data, after_data), "issues": issues, "refused": out["refused"],
            "ops": out["results"], "refs": out["refs"]}
    return body, p
