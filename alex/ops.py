"""Operations behind the API (docs/architecture.md#the-api, WP4): pure functions over a ``Workspace``, no I/O
(CONTRIBUTING.md#house-rules).

``alex/api.py`` is the thin HTTP layer; everything that decides something lives here, so it can be tested without a
server and reused (the Excel round trip, the share files). Functions either answer (dicts shaped like the API's
response models) or raise ``OpsError`` (``status`` 404/409/422 with an ``issues`` list in the API's shape). Writes are
returned as ``Patch`` lists; ``alex/store.py`` applies them as one undoable change (``Store.apply_change``).

Sections: ids, references (where-used and delete blocking), impact (QoL-6), previews, weeks, calendar bulk edits,
plan application (preview, apply, shift, remove: anchor, day shift, conflicts, future-only rules), saving days as
workouts, plan <-> instance round trips.
"""
from __future__ import annotations

import copy
import dataclasses
import datetime as dt
import random
import re
import string
from collections import Counter
from dataclasses import dataclass, field
from types import SimpleNamespace
from typing import Any, Callable, Dict, Iterable, List, Mapping, Optional, Sequence, Set as PySet, Tuple

from alex import messages
from alex.messages import msg as _m
from alex import model as M
from alex import multisport as MS
from alex import plans as P
from alex import workout_template as WT
from alex.engine import (Day, Engine, EngineError, Repeat, Step, find_block, iter_blocks, pattern_defaults,
                         repeat_depth, zones_of)
from alex.profile import change_paths, change_values, is_pace_change
from alex.sports import DEFAULT_SPORTS, counts_km, enabled_keys, get_sport, installed_sports
from alex.sports.base import (FILL_NONE, SIZE_FIELDS, TIME, BlockContext, Estimate, Line, SportModule, labelled,
                              sport_word, workout_label)
from alex.store import Patch
from alex.units import units_of
from alex.util import fold_name, one_line, parse_hmm, session_key, typed_hmm
from alex.validate import (Validator, has_errors, missing_fields, plan_day_label, size_problems, validate_day,
                           validate_workout)

WEEKDAYS = P.WEEKDAYS
_ALPHABET = string.digits + string.ascii_lowercase
LIBRARY_ID = {"set": ("set_", "sets"), "workout": ("wo_", "workouts"), "plan": ("plan_", "plans")}
KEY_RE = re.compile(r"^[a-z0-9][a-z0-9_]*$")
ID_RE = re.compile(r"^[a-z0-9][a-z0-9_]*$")


class OpsError(Exception):
    """A refused request: ``status`` is the HTTP status, ``issues`` the API's issue dicts, ``detail`` extra context."""

    def __init__(self, status: int, message: str, issues: Optional[List[Dict[str, Any]]] = None,
                 detail: Optional[Dict[str, Any]] = None):
        super().__init__(message)
        self.status, self.message, self.issues, self.detail = status, message, issues or [], detail or {}


def issue(severity: str, kind: str, id_: Optional[str], field_: Optional[str], message: str) -> Dict[str, Any]:
    """An issue dict; a :class:`alex.messages.Msg` message adds its ``code`` and ``params`` (QoL-17)."""
    return {"severity": severity, "where": {"kind": kind, "id": id_, "field": field_}, "message": message,
            **messages.payload(message)}


def bad_request(message: str, field_: Optional[str] = None, kind: str = "request", id_: Optional[str] = None,
                status: int = 422) -> OpsError:
    return OpsError(status, message, [issue("error", kind, id_, field_, message)])


def kind_word(kind: str) -> str:
    """QoL-17: the word for a kind of item in a message (a coded message for the known ones, so the UI translates it)."""
    words = {
        "set": _m("ops.kind.set", "set"), "workout": _m("ops.kind.workout", "workout"),
        "plan": _m("ops.kind.plan", "plan"), "zone": _m("ops.kind.zone", "zone"), "type": _m("ops.kind.type", "type"),
        "calendar entry": _m("ops.kind.calendar_entry", "calendar entry"),
        "plan instance": _m("ops.kind.plan_instance", "plan instance"), "sport": _m("ops.kind.sport", "sport"),
        "activity": _m("ops.kind.activity", "activity"), "key": _m("ops.kind.key", "key"),
        "exercise": _m("ops.kind.exercise", "exercise"), "exercise id": _m("ops.kind.exercise_id", "exercise id"),
        "set id": _m("ops.kind.set_id", "set id"), "workout id": _m("ops.kind.workout_id", "workout id"),
        "plan id": _m("ops.kind.plan_id", "plan id"), "zone id": _m("ops.kind.zone_id", "zone id"),
        "type id": _m("ops.kind.type_id", "type id"), "zone key": _m("ops.kind.zone_key", "zone key"),
        "type key": _m("ops.kind.type_key", "type key"),
    }
    return words.get(kind, kind)


def not_found(kind: str, id_: str) -> OpsError:
    text = _m("ops.not_found", "no {kind} '{id}'", kind=kind_word(kind), id=id_)
    return OpsError(404, text, [issue("error", "request", id_, None, text)])


def issues_of(items: Iterable[M.Issue]) -> List[Dict[str, Any]]:
    return [M.to_dict(i) for i in items]


# ============================================================================= ids
def random_id(prefix: str, used: Iterable[str], rng: Optional[random.Random] = None, n: int = 8) -> str:
    """``prefix`` + n random base-36 characters (D-W14: calendar ``c_``, instances ``pi_``), unique among ``used``."""
    rng = rng or random.SystemRandom()
    taken = set(used)
    while True:
        v = prefix + "".join(rng.choice(_ALPHABET) for _ in range(n))
        if v not in taken:
            return v


def slug(text: str) -> str:
    s = re.sub(r"[^a-z0-9]+", "_", str(text or "").lower().replace("×", "x")).strip("_")
    return s or "x"


#: The schema's maximum lengths (docs/schema/workspace.schema.json: SetId / WorkoutId / PlanId 60, Key 40).
ID_MAX = 60
KEY_MAX = 40


def slug_id(prefix: str, name: str, used: Iterable[str], max_len: int = ID_MAX) -> str:
    """Library ids: ``set_`` / ``wo_`` / ``plan_`` + a slug of the name, ``_2``, ``_3`` on a clash (D-W14). The slug is
    cut so the id, suffix included, fits the schema's maximum length (D-W70)."""
    taken = set(used)
    base = (prefix + slug(name))[:max_len].rstrip("_")
    key, n = base, 2
    while key in taken:
        suffix = f"_{n}"
        key, n = base[:max_len - len(suffix)].rstrip("_") + suffix, n + 1
    return key


def slug_key(name: str, used: Iterable[str]) -> str:
    """A new zone / type key from a name: lower_snake, at most 40 characters, unique (``_2`` …), never "none"."""
    key = slug_id("", name, list(used) + ["none"], KEY_MAX)
    return key if key[:1].isalnum() else ("k" + key)[:KEY_MAX]


def default_sport(ws: M.Workspace) -> str:
    """The sport of a new item sent without one (D-W66): ``settings.default_sport`` while it is enabled, else the first
    enabled sport (D-W354). The core model names no sport."""
    enabled = enabled_keys(ws.profile)
    return ws.settings.default_sport if ws.settings.default_sport in enabled else enabled[0]


def check_new_id(value: str, used: Iterable[str], what: str, field_: str = "id") -> None:
    if not ID_RE.match(value):
        raise bad_request(_m("ops.id_chars", "the {what} '{value}' must be lower case letters, digits and underscores",
                             what=kind_word(what), value=value), f"body.{field_}")
    if value in set(used):
        text = _m("ops.id_exists", "the {what} '{value}' already exists", what=kind_word(what), value=value)
        raise OpsError(409, text, [issue("error", "request", value, f"body.{field_}", text)])


def parse_date(value: Optional[str], field_: str) -> Optional[dt.date]:
    if value is None or value == "":
        return None
    try:
        return dt.date.fromisoformat(value)
    except ValueError:
        raise bad_request(_m("ops.not_a_date", "'{value}' isn't a date (YYYY-MM-DD)", value=value), field_) from None


def monday_of(d: dt.date) -> dt.date:
    return P.monday(d)


# ============================================================================= references (where-used)
def _ref(key: Optional[str]) -> Optional[str]:
    return key if key and key != "none" else None


def block_sets(blocks: Optional[Sequence[M.Block]]) -> PySet[str]:
    return {b.set for b in iter_blocks(blocks or []) if b.kind == "set" and b.set}


def block_exercises(blocks: Optional[Sequence[M.Block]]) -> PySet[str]:
    return {b.exercise for b in iter_blocks(blocks or []) if b.exercise}


def block_zones(blocks: Optional[Sequence[M.Block]]) -> PySet[str]:
    """The zones a block tree names, in its steps and in the lines of the sport's own."""
    return {k for b in iter_blocks(blocks or []) for k in zones_of(b)}


def _day_roots(day: Any) -> List[M.Block]:
    roots = [ab.block for ab in (getattr(day, "added", None) or [])]
    roots += list(getattr(day, "local_blocks", None) or [])
    return roots


def day_exercises(day: Any) -> PySet[str]:
    return block_exercises(_day_roots(day))


def day_sets(day: Any) -> PySet[str]:
    out = {ov.set for ov in (getattr(day, "overrides", None) or {}).values() if ov.set}
    return out | block_sets(_day_roots(day))


def day_zones(day: Any) -> PySet[str]:
    out: PySet[str] = set()
    for ov in (getattr(day, "overrides", None) or {}).values():
        out.update(k for k in (_ref(ov.target), _ref(ov.progress_to)) if k)
    return out | block_zones(_day_roots(day))


def set_zones(s: M.Set) -> PySet[str]:
    out: PySet[str] = set()
    for seg in s.segments:
        if _ref(seg.target):
            out.add(seg.target)
        if seg.recovery and _ref(seg.recovery.target):
            out.add(seg.recovery.target)
    return out


@dataclass
class Refs:
    """What an item is used by. ``sets`` / ``types`` / ``workouts`` / ``plans`` are library objects; ``entries`` are the
    calendar entries (frozen ones included, they count as past)."""
    sets: List[str] = field(default_factory=list)
    types: List[str] = field(default_factory=list)
    workouts: List[str] = field(default_factory=list)
    plans: List[str] = field(default_factory=list)
    entries: List[M.CalendarEntry] = field(default_factory=list)
    instances: List[str] = field(default_factory=list)
    templates: List[str] = field(default_factory=list)   # QoL-20 (D-W289): sports whose new workout template uses it (never blocks)
    # zone only: how each workout uses it, "step" (a step's target), "set" (through a set), "type" (its type's default)
    workout_via: Dict[str, List[str]] = field(default_factory=dict)

    def future(self) -> List[M.CalendarEntry]:
        return [e for e in self.entries if not e.frozen]

    def as_where_used(self) -> Dict[str, Any]:
        fut = self.future()
        return {"workouts": sorted(self.workouts), "plans": sorted(self.plans), "sets": sorted(self.sets),
                "types": sorted(self.types), "templates": sorted(self.templates), "calendar_future": len(fut),
                "calendar_past": len(self.entries) - len(fut),
                "calendar_on_garmin": sum(1 for e in fut if e.garmin is not None),
                "workout_via": {k: list(v) for k, v in sorted(self.workout_via.items())}}

    def in_use(self) -> bool:
        """Blocks a delete: a library object uses it, or a day that can still change (frozen days are history,
        architecture.md#frozen-past-days: deleting something used only by frozen days is allowed)."""
        return bool(self.sets or self.types or self.workouts or self.plans or self.instances or self.future())


def where_used(ws: M.Workspace, kind: str, id_: str) -> Refs:
    r = Refs()
    if kind == "strength":
        r.entries = [e for e in ws.calendar if e.strength == id_]
        r.plans = [p.id for p in ws.plans if any(d.strength == id_ for d in p.days)]
        return r
    if kind == "plan":
        r.entries = [e for e in ws.calendar if e.from_plan is not None and e.from_plan.plan == id_]
        r.instances = [i.id for i in ws.plan_instances if i.plan == id_]
        return r
    if kind == "exercise":
        named = {w.id for w in ws.workouts if id_ in block_exercises(w.blocks)}

        def names_it(day: Any) -> bool:
            own = [a.block for a in day.added or []] + list(getattr(day, "local_blocks", None) or [])
            return day.workout in named or id_ in block_exercises(own)

        r.workouts = sorted(named)
        r.entries = [e for e in ws.calendar if names_it(e)]
        r.plans = sorted({p.id for p in ws.plans if any(names_it(d) for d in p.days)})
        r.templates = WT.used_by(ws, kind, id_)
        return r
    sets: PySet[str] = set()
    workouts: PySet[str] = set()
    zones: PySet[str] = set()
    if kind == "set":
        sets = {id_}
        workouts = {w.id for w in ws.workouts if id_ in block_sets(w.blocks)}
    elif kind == "workout":
        workouts = {id_}
    elif kind == "zone":
        zones = {id_}
        r.sets = sorted(s.id for s in ws.sets if id_ in set_zones(s))
        r.types = sorted(t.key for t in ws.types if t.default_zone == id_)
        sets = set(r.sets)
        for w in ws.workouts:
            via = [k for k, hit in (("step", id_ in block_zones(w.blocks)), ("set", bool(block_sets(w.blocks) & sets)),
                                    ("type", w.type in r.types)) if hit]
            if via:
                r.workout_via[w.id] = via
        workouts = set(r.workout_via)
    elif kind == "type":
        r.types = sorted(t.key for t in ws.types if t.speed_type == id_)
        workouts = {w.id for w in ws.workouts if w.type == id_}
    else:
        raise bad_request(_m("ops.unknown_kind", "unknown kind '{kind}'", kind=kind), "kind")
    r.workouts = sorted(workouts)
    if kind in ("set", "zone", "type"):
        r.templates = WT.used_by(ws, kind, id_)

    def touches(day: Any) -> bool:
        return day.workout in workouts or bool(day_sets(day) & sets) or bool(day_zones(day) & zones)

    r.entries = [e for e in ws.calendar if touches(e)]
    r.plans = sorted({p.id for p in ws.plans if any(touches(d) for d in p.days)})
    if kind == "workout":
        r.workouts = []
    return r


def check_deletable(ws: M.Workspace, kind: str, id_: str) -> None:
    """409 with ``detail.where_used`` while the item is used (D-W20: frozen days don't block). A plan is in use while
    any instance refers to it, a removed one kept as history included (D-W68): it can be archived instead
    (``detail.can_archive``)."""
    refs = where_used(ws, kind, id_)
    if kind == "plan" and (refs.instances or refs.entries):
        msg = _m("ops.plan_applied_archive", "the plan '{id}' was applied to the calendar, and those days still refer "
                 "to it: archive it instead (it leaves the library list and can be restored)", id=id_)
        raise OpsError(409, msg, [issue("error", kind, id_, None, msg)],
                       {"where_used": refs.as_where_used(), "can_archive": True})
    if refs.in_use():
        what = {"set": "set", "workout": "workout", "zone": "zone", "plan": "plan", "type": "type",
                "exercise": "exercise"}[kind]
        msg = _m("ops.still_in_use", "the {what} '{id}' is still in use", what=kind_word(what), id=id_)
        raise OpsError(409, msg, [issue("error", kind, id_, None, msg)], {"where_used": refs.as_where_used()})


# ============================================================================= pace history (QoL-16)
def _change_content(c: M.ProfileChange) -> Dict[str, Any]:
    d = M.to_dict(c)
    d.pop("applied", None)
    return d


def _drop_empty(obj: Any, names: Iterable[str]) -> None:
    """Sets the parts ``names`` of ``obj`` that hold no value (nor does any part of theirs) to None."""
    for name in names:
        part = getattr(obj, name, None)
        if not dataclasses.is_dataclass(part):
            continue
        fields = [f.name for f in dataclasses.fields(part)]
        _drop_empty(part, fields)
        if all(getattr(part, f) in (None, {}) for f in fields):
            setattr(obj, name, None)


def _drop_sources(obj: Any) -> None:
    """Leaves out the sources of values that aren't there, of a profile or a change, for the sports whose part of the
    profile is optional (what a run's sources say stays as the client sent it)."""
    here = change_values(obj)
    gone = [p for p in obj.sources or {} if p not in here and _optional_part(p.split(".")[0])]
    if gone:
        obj.sources = {p: s for p, s in obj.sources.items() if p not in gone} or None


def _optional_part(key: str) -> bool:
    """Whether ``key`` is a sport's part of the profile that the file leaves out when it is empty."""
    return key in {s.key for s in installed_sports()} and any(
        f.name == key and f.default is None for f in dataclasses.fields(M.Profile))


def _less_a_sport(old: M.ProfileChange, new: M.ProfileChange) -> bool:
    """Whether ``new`` is ``old`` (both tidy) with the values of one or more sports deleted, and nothing else changed: a
    change of several sports is deleted from one sport's side. The shared heart rates may go with a sport's."""
    sports = [s.key for s in installed_sports() if getattr(old, s.key, None) is not None]
    gone = [k for k in sports if getattr(new, k) is None]
    if len(sports) < 2 or not gone:
        return False
    kept = copy.deepcopy(old)
    for k in [*gone, *(["hr"] if new.hr is None else [])]:
        setattr(kept, k, None)
    left = change_values(kept)
    kept.sources = {p: s for p, s in (old.sources or {}).items() if p in left} or None
    given = copy.deepcopy(new)
    given.sources = {p: s for p, s in (new.sources or {}).items() if p in left} or None
    return bool(left) and _change_content(kept) == _change_content(given)


def _tidy_change(c: M.ProfileChange) -> M.ProfileChange:
    """Empty parts left out: a sport's or the hr without values, no sources, a blank note."""
    out = copy.deepcopy(c)
    _drop_empty(out, {path.split(".")[0] for path in change_paths()})
    _drop_sources(out)
    if not out.sources:
        out.sources = None
    if out.note is not None and not out.note.strip():
        out.note = None
    return out


def _sports_for_write(ws: M.Workspace, sports: Optional[List[str]], today: dt.date, strict: bool) -> Optional[List[str]]:
    """The enabled sports a profile write saves: left out (null) keeps the stored ones, as ``history``. Refused: no sport
    at all, a sport the app has no module for (422), and switching off a sport that still has sessions from today on
    (409, ``detail`` = the sport and how many): nothing would show them. Its past sessions, workouts, zones and plans
    stay whatever happens. The default list is saved as "left out", so a run-only file never gains the key."""
    if sports is None:
        return copy.deepcopy(ws.profile.sports)
    out = list(dict.fromkeys(sports))
    if strict:
        if not out:
            raise bad_request(_m("ops.sports.none", "Keep at least one sport"), "sports", kind="profile")
        for key in out:
            try:
                get_sport(key)
            except KeyError as e:
                raise bad_request(messages.text_of(e.args[0]), "sports", kind="profile") from None
        for key in enabled_keys(ws.profile):
            left = 0 if key in out else sum(1 for e in ws.calendar if e.sport == key and e.date >= today.isoformat())
            if left:
                msg = _m("ops.sports.has_sessions", "{sport} has {count} session(s) from today on: delete them before "
                         "switching it off", sport=sport_label(key), count=left)
                raise OpsError(409, msg, [issue("error", "profile", None, "sports", msg)],
                               {"sport": key, "sessions": left})
    return None if out == list(DEFAULT_SPORTS) or not out else out


def sport_label(key: str) -> str:
    """A sport's name for a message or a label (the screens show their own word for it, ``sport_word``)."""
    try:
        return sport_word(key, get_sport(key).label())
    except KeyError:
        return sport_word(key)


def sport_defaults(ws: M.Workspace, sports: Iterable[str], lang: str = "en") -> List[Patch]:
    """The default zones and types of ``sports`` (D-W355), for the ones not enabled yet: added when the workspace has no
    zone and no type of that sport (the first time it is enabled); a key already taken is left alone. Part of the same
    change as the profile's, so one undo takes them back. They get the names of ``lang``, where the sport has some:
    from then on they are the athlete's."""
    out: List[Patch] = []
    before = enabled_keys(ws.profile)
    for key in dict.fromkeys(sports):
        if key in before or any(x.sport == key for x in [*ws.zones, *ws.types]):
            continue
        try:
            sport = get_sport(key)
        except KeyError:
            continue
        types = sport.default_types()
        for x in types:
            x.name = sport.type_names(lang).get(x.key, x.name)
        zones = sport.default_zones()
        for z in zones:
            z.name = sport.zone_names(lang).get(z.key, z.name)
        for coll, items in (("zones", zones), ("types", types)):
            taken = {x.key for x in getattr(ws, coll)}
            out += [Patch((coll, x.key), None, M.to_dict(x)) for x in items if x.key not in taken]
    return out


#: The collections whose items have a sport.
SPORT_COLLECTIONS = ("zones", "types", "sets", "workouts", "plans", "calendar", "exercises")


def enable_sports(ws: M.Workspace, sports: Iterable[str], patches: Sequence[Patch] = (), lang: str = "en") -> List[Patch]:
    """What enabling ``sports`` too adds to a write that needs them (an import, D-W354): the profile with them after the
    ones already enabled, and their default zones and types, except the keys ``patches`` write themselves."""
    enabled = enabled_keys(ws.profile)
    new = [k for k in dict.fromkeys(sports) if k not in enabled]
    if not new:
        return []
    profile = copy.deepcopy(ws.profile)
    profile.sports = enabled + new
    taken = {tuple(p.path) for p in patches}
    return [Patch(("profile",), None, M.to_dict(profile)),
            *(p for p in sport_defaults(ws, new, lang) if tuple(p.path) not in taken)]


def item_sports(top: str, obj: Any) -> PySet[str]:
    """The sports an item is of: its own, and for a plan those of its days."""
    return {s for s in [obj.sport, *(d.sport for d in (obj.days if top == "plans" else ()))] if s}


def check_items(ws: M.Workspace, patches: Sequence[Patch], today: dt.date) -> None:
    """The rules every user write keeps beside the store's own (``alex.api.Ctx.write``, ``alex.batch.prepare``), in this
    order: enabled sports, a day's sport is its workout's, nesting, the duration of workouts, the size of sessions and
    plan days, and the legs of multisport sessions."""
    check_enabled(ws, patches, today)
    check_day_sports(ws, patches)
    check_nesting(ws, patches)
    check_workout_durations(patches)
    check_mandatory(ws, patches)
    check_multi(ws, patches)


def check_enabled(ws: M.Workspace, patches: Sequence[Patch], today: dt.date) -> None:
    """422 when a write would create an item of a sport the athlete hasn't enabled, or give an existing item (or a plan's
    day) such a sport (D-W354), or put a session of such a sport on ``today`` or later (a past one moved or caught up:
    disabling a sport is refused while it has sessions ahead, so none may come back). What is already there can still be
    edited or deleted. A profile written in the same change counts (an import that enables the sport)."""
    profile = ws.profile
    for p in patches:
        if tuple(p.path) == ("profile",) and p.after is not None:
            try:
                profile = p.after if isinstance(p.after, M.Profile) else M.from_dict(M.Profile, p.after, "$.profile")
            except ValueError:
                return                                      # the store refuses it (structure)
    enabled = set(enabled_keys(profile))
    problems: List[Dict[str, Any]] = []
    for p in patches:
        top = p.path[0]
        if top not in SPORT_COLLECTIONS or p.after is None or len(p.path) != 2:
            continue
        try:
            obj = M.item_from_dict(top, p.after if isinstance(p.after, dict) else M.to_dict(p.after))
        except ValueError:
            continue
        off = item_sports(top, obj) - enabled
        if not off:
            continue
        key = M.COLLECTIONS[top][0]
        old = next((x for x in getattr(ws, top) if getattr(x, key) == p.path[1]), None)
        if top == "calendar" and _ahead(obj, today) and not (old is not None and _ahead(old, today)):
            old = None                                      # it wasn't among the sessions ahead: as good as new
        for sport in sorted(off - (item_sports(top, old) if old is not None else set())):
            problems.append(issue("error", top if top == "calendar" else top[:-1], p.path[1], "sport", _m(
                "ops.sport_not_enabled", "{sport} isn't one of your sports: tick it in Profile > Sports first",
                sport=sport_label(sport))))
    if problems:
        raise OpsError(422, problems[0]["message"], problems)


def need_enabled(ws: M.Workspace, sport: str) -> None:
    """422 for a sport the athlete hasn't enabled: nothing of it is read or shown."""
    if sport not in enabled_keys(ws.profile):
        raise bad_request(_m("ops.sport_not_enabled", "{sport} isn't one of your sports: tick it in Profile > Sports first",
                             sport=sport_label(sport)), "sport")


# ----------------------------------------------------------------------------- multisport sessions (WP17 M8)
def _stays_in_app(sport: Optional[str], workout: Optional[M.Workout]) -> bool:
    try:
        return workout is not None and get_sport(sport or "").plan_only(workout)
    except KeyError:
        return False


def _calendar_after(ws: M.Workspace, patches: Sequence[Patch]) -> Dict[str, M.CalendarEntry]:
    """The sessions by id as they are once ``patches`` are written."""
    out = {e.id: e for e in ws.calendar}
    for p in patches:
        if p.path[0] == "calendar" and len(p.path) == 2 and p.after is None:
            out.pop(p.path[1], None)
    out.update((e.id, e) for _, e in _written(patches, "calendar"))
    return out


def _joined_in(ws: M.Workspace, patches: Sequence[Patch], after: Mapping[str, M.CalendarEntry]) -> PySet[str]:
    """The multisport sessions the calendar patches touch, as they were or as they become."""
    ids = {p.path[1] for p in patches if p.path[0] == "calendar" and len(p.path) == 2}
    found = [e for e in ws.calendar if e.id in ids] + [after[i] for i in ids if i in after]
    return {e.multi.id for e in found if e.multi is not None}


def with_legs(ws: M.Workspace, patches: Sequence[Patch], today: dt.date, now: Optional[dt.datetime] = None,
              thaw: bool = False, rng: Optional[random.Random] = None) -> List[Patch]:
    """WP17 M8 (sports/multisport.md#actions-on-a-group): ``patches`` with what they do to the other legs of the
    multisport sessions they touch, in the same change (``multisport.settle``): the legs travel together (one put on a
    past date freezes, as any day), the ones that stay when one goes are numbered again, and ``thaw`` (an unfreeze, a
    catch-up) takes all. In a plan too, where a copied leg brings the others. A write that touches none comes back as it
    is."""
    out = list(patches)
    last = {tuple(p.path): i for i, p in enumerate(out)}

    def put(path: Tuple[str, str], after: Any) -> None:
        if path in last:
            out[last[path]] = Patch(path, out[last[path]].before, after)
        else:
            last[path] = len(out)
            out.append(Patch(path, None, after))

    after = _calendar_after(ws, patches)
    workouts = _workouts_after(ws, patches)
    if _joined_in(ws, patches, after):
        before = {e.id: e for e in ws.calendar}
        changed = MS.settle(before, after, MS.ON_CALENDAR, lambda e: _stays_in_app(e.sport, workouts.get(e.workout)), thaw)
        final = copy.copy(ws)
        final.calendar, final.workouts = list(after.values()), list(workouts.values())
        for i in changed:
            e = after[i]
            if e.date != before[i].date:
                e = freeze_if_past(final, e, today, now or dt.datetime.combine(today, dt.time()))
            put(("calendar", i), M.to_dict(e))
    old_plans = {p.id: p for p in ws.plans}
    for _, plan in _written(patches, "plans"):
        old = old_plans.get(plan.id)
        if not any(d.multi for d in plan.days) and not any(d.multi for d in (old.days if old else ())):
            continue
        was = {d.id: d for d in (old.days if old else ())}
        _split_plan_copies(plan, was, rng)
        days = {d.id: d for d in plan.days}
        MS.settle(was, days, MS.IN_PLAN, lambda d: _stays_in_app(P.day_sport(plan, d), workouts.get(d.workout)))
        plan.days = [days[d.id] for d in plan.days]
        for legs in MS.legs_by_id(plan.days).values():          # the race is the whole's: on leg 1
            named = [x for x in legs if x.race]
            if len(named) == 1 and named[0] is not legs[0]:
                legs[0].race, named[0].race = named[0].race, None
        put(("plans", plan.id), M.to_dict(plan))
    return out


def _split_plan_copies(plan: M.Plan, was: Mapping[str, M.PlanDay], rng: Optional[random.Random]) -> None:
    """The plan's new days that copy a leg (its cell or its week copied: the same multisport session, somewhere else) become
    multisport sessions of their own, with every leg."""
    def where(d: M.PlanDay) -> Tuple[Any, ...]:
        return tuple(getattr(d, k) for k in MS.IN_PLAN)
    by_id: Dict[str, List[M.PlanDay]] = {}
    for d in plan.days:
        if d.multi is not None:
            by_id.setdefault(d.multi.id, []).append(d)
    copies: List[M.PlanDay] = []
    sources: List[M.PlanDay] = []
    for days in by_id.values():
        kept = [d for d in days if d.id in was] or days[:1]
        places = {where(d) for d in kept}
        for d in days:
            if any(d is k for k in kept):
                continue
            if where(d) in places and all(d.multi.leg != k.multi.leg for k in kept):
                kept.append(d)
            else:
                copies.append(d)
        sources += kept
    if not copies:
        return
    make = P.day_id_maker(rng, (d.id for d in plan.days))

    def clone(d: M.PlanDay) -> M.PlanDay:
        return dataclasses.replace(copy.deepcopy(d), id=make(), race=None)
    plan.days += MS.split_copies(copies, sources, MS.IN_PLAN, clone, lambda d: d.id, by_id)


def check_multi(ws: M.Workspace, patches: Sequence[Patch]) -> None:
    """422 when a write would break a multisport session it touches (``multisport.problems``), or make one while the athlete
    has fewer than two enabled sports that can be a leg (sports/multisport.md#data, #limits)."""
    after = _calendar_after(ws, patches)
    workouts = _workouts_after(ws, patches)
    found: List[Dict[str, Any]] = []
    made: List[Tuple[str, Any, str, Any]] = []             # new ones: (kind, id, field, label)
    joined = MS.legs_by_id(ws.calendar)
    touched = _joined_in(ws, patches, after)
    for mid, legs in MS.legs_by_id(after.values()).items() if touched else ():
        if mid not in touched:
            continue
        label = _day_label(legs[0].date)
        for x, field_, msg in MS.problems(legs, MS.ON_CALENDAR, lambda e: e.sport,
                                          lambda e: _stays_in_app(e.sport, workouts.get(e.workout))):
            found.append(issue("error", "calendar", x.id, field_, labelled(label, msg)))
        if mid not in joined:
            made.append(("calendar", legs[0].id, "multi", lambda m, label=label: labelled(label, m)))
    old_plans = {p.id: p for p in ws.plans}
    for _, plan in _written(patches, "plans"):
        known = MS.legs_by_id(old_plans[plan.id].days) if plan.id in old_plans else {}
        for mid, legs in MS.legs_by_id(plan.days).items():
            for x, field_, msg in MS.problems(legs, MS.IN_PLAN, lambda d: P.day_sport(plan, d), lambda d: _stays_in_app(
                    P.day_sport(plan, d), workouts.get(d.workout))):
                found.append(issue("error", "plan", plan.id, f"days.{x.id}.{field_}", _plan_day_problem(plan, x, msg)))
            if mid not in known:
                made.append(("plan", plan.id, f"days.{legs[0].id}.multi",
                             lambda m, plan=plan, day=legs[0]: _plan_day_problem(plan, day, m)))
    if made and not found and sum(MS.can_be_leg(k) for k in _enabled_after(ws, patches)) < 2:
        kind, id_, field_, label = made[0]
        found.append(issue("error", kind, id_, field_, label(_m(
            "multisport.two_sports", "a multisport session needs two of your sports that can be joined: tick them in "
            "Profile > Sports first"))))
    if found:
        raise _refusal(found)


def _enabled_after(ws: M.Workspace, patches: Sequence[Patch]) -> List[str]:
    """The enabled sports once ``patches`` are written."""
    profile = ws.profile
    for p in patches:
        if tuple(p.path) == ("profile",) and p.after is not None:
            try:
                profile = p.after if isinstance(p.after, M.Profile) else M.from_dict(M.Profile, p.after, "$.profile")
            except ValueError:                              # the store refuses it (structure)
                pass
    return enabled_keys(profile)


def _ahead(e: M.CalendarEntry, today: dt.date) -> bool:
    return not e.frozen and (e.date or "") >= today.isoformat()


def _written(patches: Sequence[Patch], *tops: str) -> Iterable[Tuple[str, Any]]:
    """The items of the collections ``tops`` that ``patches`` write, as ``(collection, model)`` (one the store will refuse
    for its structure is left out)."""
    for p in patches:
        if p.after is None or p.path[0] not in tops or len(p.path) != 2:
            continue
        try:
            yield p.path[0], M.item_from_dict(p.path[0], p.after if isinstance(p.after, dict) else M.to_dict(p.after))
        except ValueError:
            continue


def _workouts_after(ws: M.Workspace, patches: Sequence[Patch]) -> Dict[str, M.Workout]:
    """The workouts as they are once ``patches`` are written."""
    return {**{w.id: w for w in ws.workouts}, **{w.id: w for _, w in _written(patches, "workouts")}}


def check_day_sports(ws: M.Workspace, patches: Sequence[Patch]) -> None:
    """422 when a write would save a session, or a plan day, with a workout of another sport than its own (a plan day
    without a sport has its plan's)."""
    workouts = _workouts_after(ws, patches)
    problems: List[Dict[str, Any]] = []
    for top, obj in _written(patches, "calendar", "plans"):
        if top == "calendar":
            wo = workouts.get(obj.workout)
            if wo is not None and not obj.frozen and obj.sport and wo.sport != obj.sport:
                problems.append(issue("error", "calendar", obj.id, "workout", labelled(_day_label(obj.date), _m(
                    "validate.workout_sport", "workout '{workout}' is for {sport}, not {day_sport}", workout=str(wo.name),
                    sport=sport_word(wo.sport), day_sport=sport_word(obj.sport)))))
            continue
        for d in obj.days:
            wo, sport = workouts.get(d.workout), d.sport or obj.sport
            if wo is not None and wo.sport != sport:
                problems.append(issue("error", "plan", obj.id, f"days.{d.id}.workout", _plan_day_problem(obj, d, _m(
                    "validate.day_workout_sport", "workout '{workout}' is for {sport}, the plan for {plan_sport}",
                    workout=str(wo.name), sport=sport_word(wo.sport), plan_sport=sport_word(sport)))))
    if problems:
        raise _refusal(problems)


def check_workout_durations(patches: Sequence[Patch]) -> None:
    """422 when a write would save a workout with a duration above 24:00 (what isn't a duration at all, the store refuses)."""
    problems: List[Dict[str, Any]] = []
    for _, w in _written(patches, "workouts"):
        try:
            parse_hmm(w.duration)
        except ValueError:
            continue
        try:
            typed_hmm(w.duration)
        except ValueError as e:
            problems.append(issue("error", "workout", w.id, "duration",
                                  labelled(workout_label(w.name or w.id), messages.text_of(e))))
    if problems:
        raise _refusal(problems)


def _plan_day_problem(plan: M.Plan, day: M.PlanDay, message: Any) -> Any:
    """"Plan 'X': Week 2 Tue: ..."."""
    return _m("ops.plan_field_missing", "Plan '{name}': {problem}", name=plan.name or plan.id, problem=labelled(
        plan_day_label(day.week, day.weekday), message))


def _refusal(problems: List[Dict[str, Any]]) -> OpsError:
    """422 with ``problems``: the first one's text, and how many more there are."""
    text = problems[0]["message"]
    if len(problems) > 1:
        text = _m("ops.with_more", "{message}{more}", message=text,
                  more=_m("ops.more", " (+{count} more)", count=len(problems) - 1))
    return OpsError(422, text, problems)


def _drop_optional(profile: M.Profile, key: str) -> None:
    """A sport's part of the profile without empty parts, where the file leaves them out (``run`` is always there)."""
    if _optional_part(key):
        _drop_empty(profile, [key])


def profile_rebased(body: M.Profile, seen: Dict[str, Any], now: M.Profile) -> M.Profile:
    """The profile ``body``, edited from ``seen``, on the one there is ``now``: a value the edit left as it was takes the
    present one, so a window open past midnight doesn't undo the pace change that took effect meanwhile. The history
    stays the body's (``profile_for_write`` settles what is applied)."""
    def merge(mine: Any, was: Any, there: Any) -> Any:
        if isinstance(mine, dict) and isinstance(there, dict):
            was = was if isinstance(was, dict) else {}
            out = {k: merge(mine.get(k), was.get(k), there.get(k)) for k in [*mine, *(k for k in there if k not in mine)]}
            return {k: v for k, v in out.items() if v is not None or k in mine}
        return there if mine == was else mine
    mine = M.to_dict(body)
    out = merge(mine, seen, M.to_dict(now))
    out.pop("history", None)
    if "history" in mine:
        out["history"] = mine["history"]
    return M.from_dict(M.Profile, out)


def profile_for_write(ws: M.Workspace, body: M.Profile, today: dt.date, strict: bool = True) -> M.Profile:
    """The profile ``PUT /api/profile`` saves (D-W284). ``history`` left out (null) keeps the stored one, so a client
    that doesn't know it never drops a planned change; ``[]`` removes every change. ``applied`` is the server's: the
    stored value is kept whatever the body says (as ``frozen``, D-W79). Refused (422): two changes on one date; a past
    change (``applied``) edited (it is history: delete it, or one sport's values of it, or type the paces); a planned
    change added or edited with a date before today; a planned change that sets nothing; a race result on a day that
    doesn't exist. ``strict`` False (the impact preview): the same result without the refusals. ``sports`` (D-W354): see
    ``_sports_for_write``. A sport's own part (``bike``) left out keeps the stored one too; ``{}`` clears it."""
    out = copy.deepcopy(body)
    out.sports = _sports_for_write(ws, out.sports, today, strict)
    for sport in installed_sports():
        if getattr(out, sport.key, True) is None:
            setattr(out, sport.key, copy.deepcopy(getattr(ws.profile, sport.key)))
        else:
            _drop_optional(out, sport.key)
        for i, race in enumerate(sport.race_results(out) if strict else ()):
            try:
                dt.date.fromisoformat(race.date or "2000-01-01")
            except (TypeError, ValueError):
                raise bad_request(_m("ops.race_no_such_date", "Race result {row} ({time}): there is no such date as {date}",
                                     row=i + 1, time=str(race.time), date=str(race.date)),
                                  f"{sport.key}.race_results.{i}.date", kind="profile") from None
    _drop_sources(out)
    stored = ws.profile.history or []
    if out.history is None:
        out.history = copy.deepcopy(stored)
        return out
    past = {c.from_: c for c in stored if c.applied}
    planned = {c.from_: c for c in stored if not c.applied}
    seen: PySet[str] = set()
    changes: List[M.ProfileChange] = []
    for i, raw in enumerate(out.history):
        c = _tidy_change(raw)
        paces = is_pace_change(c if change_values(c) else raw)
        where = f"history.{i}"

        def refuse(msg: str, field_: str = "from") -> None:
            if strict:
                raise bad_request(msg, f"{where}.{field_}", kind="profile")
        try:
            dt.date.fromisoformat(c.from_)
        except (TypeError, ValueError):
            refuse(_m("ops.pace_change.no_date", "A pace change needs a date (YYYY-MM-DD), got {value}", value=repr(c.from_))
                   if paces else _m("ops.new_values.no_date", "New values need a date (YYYY-MM-DD), got {value}",
                                    value=repr(c.from_)))
            continue
        if c.from_ in seen:
            refuse(_m("ops.pace_change.two_on_date", "Two pace changes on {date}: one change per date (edit the one there)",
                      date=c.from_) if paces else
                   _m("ops.new_values.two_on_date", "Two sets of new values on {date}: one per date (edit the one there)",
                      date=c.from_))
            continue
        seen.add(c.from_)
        if c.from_ in past:
            old = past[c.from_]
            c.applied = True
            was = _tidy_change(old)
            if _less_a_sport(was, c):                       # deleted from one sport's side: the others keep theirs
                there = change_values(c)
                c.sources = {p: s for p, s in (c.sources or {}).items() if p in there} or None
            elif _change_content(c) != _change_content(was):
                refuse(_m("ops.pace_change.history", "The pace change from {date} has taken effect: it is history and "
                          "can't be edited (delete it, or type the paces in the profile)", date=c.from_) if paces else
                       _m("ops.new_values.history", "The new values from {date} have taken effect: they are history and "
                          "can't be edited (delete them, or type the values in the profile)", date=c.from_), "")
                c = copy.deepcopy(old)
            changes.append(c)
            continue
        c.applied = False
        kept = c.from_ in planned and _change_content(c) == _change_content(_tidy_change(planned[c.from_]))
        if c.from_ < today.isoformat() and not kept:
            refuse(_m("ops.pace_change.past", "A planned pace change starts today ({today}) or later: days before today "
                      "are frozen", today=today.isoformat()) if paces else
                   _m("ops.new_values.past", "New values start today ({today}) or later: days before today are frozen",
                      today=today.isoformat()))
        if not change_values(c) and not kept:
            refuse(_m("ops.pace_change.empty", "This pace change sets no value: give at least one pace or heart rate")
                   if paces else _m("ops.new_values.empty", "Give at least one new value"), "")
        changes.append(c)
    changes.sort(key=lambda x: x.from_)
    out.history = changes or None
    return out


# ============================================================================= impact (QoL-6)
def with_edit(ws: M.Workspace, kind: str, id_: Optional[str], after: Dict[str, Any]) -> M.Workspace:
    """A copy of ``ws`` with one item replaced (or added) by ``after`` (a plain dict, as the API gets it)."""
    out = copy.deepcopy(ws)
    cls_of = {"set": (M.Set, "sets", "id"), "workout": (M.Workout, "workouts", "id"),
              "zone": (M.Zone, "zones", "key"), "type": (M.WorkoutType, "types", "key")}
    try:
        if kind == "profile":
            out.profile = M.from_dict(M.Profile, after, "$.after")
        elif kind == "settings":
            out.settings = M.from_dict(M.Settings, after, "$.after")
        elif kind in cls_of:
            cls, coll, kf = cls_of[kind]
            obj = M.from_dict(cls, after, "$.after")
            key = id_ or getattr(obj, kf)
            setattr(obj, kf, getattr(obj, kf) or key)
            items = getattr(out, coll)
            idx = next((i for i, it in enumerate(items) if getattr(it, kf) == key), None)
            if idx is None:
                items.append(obj)
            else:
                items[idx] = obj
        else:
            raise bad_request(_m("ops.unknown_kind", "unknown kind '{kind}'", kind=kind), "body.kind")
    except ValueError as e:
        raise bad_request(messages.text_of(e), "body.after") from None
    return out


def _fingerprint(engine: Engine, entry: M.CalendarEntry) -> Tuple[str, str]:
    try:
        day = engine.resolve_day(entry)
        _, version, _ = engine.payload(day)
        return day.name, version
    except EngineError as e:
        return "", f"error: {e}"


def _top_index(blocks: Sequence[M.Block], bid: str) -> Optional[Tuple[int, bool]]:
    """(index of the top-level block holding ``bid``, whether ``bid`` is inside a repeat), or None."""
    for i, b in enumerate(blocks):
        if b.id == bid:
            return i, False
        if b.kind == "repeat" and any(c.id == bid for c in iter_blocks(b.blocks or [])):
            return i, True
    return None


def _carry_anchor(old: M.Workout, new_top: PySet[str], bid: str) -> Optional[str]:
    """Where a block of the old library list goes in the new one: the id of the nearest block before it that is still a
    top-level block (the repeat holding it, when that survives), else None (= first)."""
    hit = _top_index(old.blocks, bid)
    if hit is None:
        return None
    i, nested = hit
    if nested and old.blocks[i].id in new_top:
        return old.blocks[i].id
    for j in range(i - 1, -1, -1):
        if old.blocks[j].id in new_top:
            return old.blocks[j].id
    return None


def _has_change(ov: M.BlockOverride) -> bool:
    return any(getattr(ov, f.name) is not None for f in dataclasses.fields(M.BlockOverride))


def _carry_day(day: Any, old: M.Workout, new: M.Workout, rng: random.Random) -> List[Dict[str, Any]]:
    """D-W98, on one day (a session or a plan day; changed in place). The library edit removed some blocks of ``old``:
    a block the day had changed becomes a block added to that day only (resolved with the day's overrides, placed where
    it was); the day's overrides, ``removed`` ids and ``added`` positions that name a removed block are cleaned up so
    the day still builds. Returns the carried blocks (``{"block", "after"}``)."""
    new_ids = {b.id for b in iter_blocks(new.blocks)}
    new_top = {b.id for b in new.blocks}
    gone = {b.id for b in iter_blocks(old.blocks)} - new_ids
    if not gone:
        return []
    roots: List[M.Block] = []

    def walk(blocks: Sequence[M.Block], parent_gone: bool) -> None:
        for b in blocks:
            g = b.id in gone
            if g and not parent_gone:
                roots.append(b)
            if b.kind == "repeat" and b.blocks:
                walk(b.blocks, g or parent_gone)
    walk(old.blocks, False)
    overrides = dict(day.overrides or {})
    removed = list(day.removed or [])
    added = list(day.added or [])
    used = {b.id for b in iter_blocks(new.blocks)} | {b.id for b in iter_blocks(old.blocks)}
    used |= {b.id for ab in added for b in iter_blocks([ab.block])}
    carried: List[Dict[str, Any]] = []
    new_added: List[M.AddedBlock] = []
    for ab in added:                         # an added block placed after a block that is gone
        if ab.after is not None and ab.after in gone:
            ab = M.AddedBlock(after=_carry_anchor(old, new_top, ab.after), block=ab.block)
        new_added.append(ab)
    for r in roots:
        sub = list(iter_blocks([r]))
        if r.id in removed or not any(b.id in overrides and _has_change(overrides[b.id]) for b in sub):
            continue
        blk = copy.deepcopy(r)
        for b in iter_blocks([blk]):
            if b.id in overrides and _has_change(overrides[b.id]):
                try:
                    Engine._apply_override(b, overrides[b.id])
                except EngineError:
                    pass                     # an override that never applied to this block changes nothing
        if blk.kind == "repeat":
            blk.blocks = [c for c in (blk.blocks or []) if c.id not in removed]
        for b in iter_blocks([blk]):
            b.id = random_id("d", used, rng, 5)
            used.add(b.id)
            if b.kind == "set":
                b.main = None                # a session never gets a second main set
        after = _carry_anchor(old, new_top, r.id)
        new_added.append(M.AddedBlock(after=after, block=blk))
        carried.append({"block": M.to_dict(blk), "after": after})
    day.overrides = {k: v for k, v in overrides.items() if k not in gone}
    day.removed = [k for k in removed if k not in gone]
    day.added = new_added
    return carried


def carry_removed_blocks(ws: M.Workspace, old: M.Workout, new: M.Workout, rng: random.Random
                         ) -> Tuple[List[Patch], List[Dict[str, Any]]]:
    """D-W98: patches for the sessions (and plan days) of workout ``old.id`` that a library edit to ``new`` would break
    or change (see ``_carry_day``), and the list of carried blocks for the impact preview. Frozen sessions never
    change; a day with its own block order isn't touched (library block edits don't reach it, D-W29)."""
    patches: List[Patch] = []
    report: List[Dict[str, Any]] = []
    for e in ws.calendar:
        if e.workout != old.id or e.frozen or e.local_blocks is not None:
            continue
        e2 = copy.deepcopy(e)
        carried = _carry_day(e2, old, new, rng)
        if M.to_dict(e2) != M.to_dict(e):
            patches.append(Patch(("calendar", e.id), None, M.to_dict(e2)))
        report += [{"kind": "session", "id": e.id, "date": e.date, "plan": e.from_plan.plan if e.from_plan else None,
                    **c} for c in carried]
    for p in ws.plans:
        if not any(d.workout == old.id and d.local_blocks is None for d in p.days):
            continue
        p2 = copy.deepcopy(p)
        for d in p2.days:
            if d.workout != old.id or d.local_blocks is not None:
                continue
            carried = _carry_day(d, old, new, rng)
            report += [{"kind": "plan_day", "id": d.id, "plan": p.id, "week": d.week, "weekday": d.weekday, **c}
                       for c in carried]
        if M.to_dict(p2) != M.to_dict(p):
            patches.append(Patch(("plans", p.id), None, M.to_dict(p2)))
    return patches, report


def without_lost_sizes(ws: M.Workspace, old: M.Workout, new: M.Workout, patches: List[Patch]) -> List[Patch]:
    """``patches`` (``carry_removed_blocks``'), with the sizes the sessions and plan days of ``old`` had and can't have
    with ``new`` taken off (an open-water swim made a pool swim: their duration). Frozen sessions never change."""
    try:
        sport = get_sport(new.sport)
    except KeyError:
        return patches
    gone = [f for f in sport.session_fields(old) if f not in sport.session_fields(new)]
    if not gone:
        return patches
    out = {p.path: p for p in patches}

    def clear(rows: Iterable[Dict[str, Any]]) -> bool:
        found = [(r, f) for r in rows if r.get("workout") == old.id for f in gone if r.get(f) is not None]
        for r, f in found:
            del r[f]
        return bool(found)
    for top, items in (("calendar", [e for e in ws.calendar if e.workout == old.id and not e.frozen]), ("plans", ws.plans)):
        for x in items:
            path = (top, x.id)
            row = copy.deepcopy(out[path].after) if path in out else M.to_dict(x)
            if clear([row] if top == "calendar" else row["days"]):
                out[path] = Patch(path, None, row)
    return list(out.values())


def without_unused_sizes(ws: M.Workspace, patches: Sequence[Patch]) -> List[Patch]:
    """A session or plan day given another workout in this write loses, in the same change, the size it had for the old one
    when the new one can't have any (``SportModule.ignores_size``: the duration of an open-water swim made a pool swim).
    Another size than it had is left to ``check_mandatory``, and so is a frozen session."""
    workouts = _workouts_after(ws, patches)
    entries = {e.id: e for e in ws.calendar}
    plans = {p.id: p for p in ws.plans}

    def clear(day: Any, old: Any, sport_key: str) -> bool:
        if old is None or day.workout == old.workout or getattr(day, "frozen", False):
            return False
        try:
            sport = get_sport(day.sport or sport_key)
        except KeyError:
            return False
        gone = [f for f in SIZE_FIELDS.values() if getattr(day, f) is not None and getattr(day, f) == getattr(old, f)
                and sport.ignores_size(f, workouts.get(day.workout))]
        for f in gone:
            setattr(day, f, None)
        return bool(gone)
    out: List[Patch] = []
    for p in patches:
        top = p.path[0]
        old = {"calendar": entries, "plans": plans}.get(top, {}).get(p.path[1]) if len(p.path) == 2 and p.after is not None else None
        if old is None:
            out.append(p)
            continue
        try:
            obj = M.item_from_dict(top, p.after if isinstance(p.after, dict) else M.to_dict(p.after))
        except ValueError:
            out.append(p)                                   # the store refuses it (structure)
            continue
        if top == "calendar":
            changed = clear(obj, old, "")
        else:
            before = {d.id: d for d in old.days}
            changed = any([clear(d, before.get(d.id), obj.sport) for d in obj.days])
        out.append(Patch(p.path, p.before, M.to_dict(obj)) if changed else p)
    return out


def _own_changes(e: M.CalendarEntry) -> bool:
    return bool(e.overrides or e.removed or e.added or e.local_blocks is not None)


def impact(ws: M.Workspace, kind: str, id_: Optional[str], after: Dict[str, Any],
           today: Optional[dt.date] = None) -> Dict[str, Any]:
    """What saving ``after`` would change: the days that can still change (not frozen) whose Garmin workout (name
    or content) differs once the edit is in, how many are on Garmin already, and how many would be renamed. Also
    (D-W89): the changed days per applied plan / placed by hand, how many carry their own changes (``edited``), and for
    a workout the sessions with their own block order (``own_order``: block edits don't reach them); for a workout
    edit that removes a block a session had changed, the blocks those sessions keep (D-W98, ``carried``).

    QoL-16: both sides are built date-aware (a session uses the profile of its date), so a pace change dated later
    counts only the sessions from its date on; ``first_date`` / ``last_date`` give the range of the changed days. A
    profile is read as ``PUT /api/profile`` would save it (``profile_for_write``, given ``today``)."""
    ws2 = with_edit(ws, kind, id_, after)
    if kind == "profile" and today is not None:
        ws2.profile = profile_for_write(ws, ws2.profile, today, strict=False)
    carried: List[Dict[str, Any]] = []
    if kind == "workout":
        wid = id_ or after.get("id")
        old = next((w for w in ws.workouts if w.id == wid), None)
        new = next((w for w in ws2.workouts if w.id == wid), None)
        if old is not None and new is not None:
            patches, carried = carry_removed_blocks(ws, old, new, random.Random(0))
            if patches:
                for p in patches:
                    coll = ws2.calendar if p.path[0] == "calendar" else ws2.plans
                    obj = M.item_from_dict(p.path[0], p.after)
                    for i, x in enumerate(coll):
                        if x.id == p.path[1]:
                            coll[i] = obj
    before_engine, after_engine = Engine(ws), Engine(ws2)
    changed: List[M.CalendarEntry] = []
    renamed = 0
    for e in sorted(ws.calendar, key=lambda x: (x.date, x.id)):
        if e.frozen:
            continue
        b, a = _fingerprint(before_engine, e), _fingerprint(after_engine, e)
        if a != b:
            changed.append(e)
            if a[0] != b[0] and a[0] and b[0]:
                renamed += 1
    names = {p.id: p.name for p in ws.plans}
    per_plan = Counter(e.from_plan.plan for e in changed if e.from_plan is not None)
    own_order = 0
    if kind == "workout":
        own_order = sum(1 for e in ws.calendar if e.workout == id_ and not e.frozen and e.local_blocks is not None)
    return {"future_days": len(changed), "on_garmin": sum(1 for e in changed if e.garmin is not None),
            "first_date": changed[0].date if changed else None, "last_date": changed[-1].date if changed else None,
            "renamed": renamed, "sample": [e.id for e in changed[:5]],
            "by_plan": [{"plan": k, "name": names.get(k, k), "days": n} for k, n in sorted(per_plan.items())],
            "by_hand": sum(1 for e in changed if e.from_plan is None),
            "edited": sum(1 for e in changed if _own_changes(e)),
            "own_order": own_order, "carried": carried}


# ============================================================================= previews
class PreviewError(OpsError):
    def __init__(self, message: str, issues: List[Dict[str, Any]]):
        super().__init__(422, message, issues)


def _replace_item(items: List[Any], obj: Any, key_field: str) -> None:
    idx = next((i for i, it in enumerate(items) if getattr(it, key_field) == getattr(obj, key_field)), None)
    if idx is None:
        items.append(obj)
    else:
        items[idx] = obj


def preview_rows(sport: Any, payload: Dict[str, Any], trace: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    norm = sport.normalise_garmin_steps(payload)
    rows = []
    for t in trace:
        if t["first"] < len(norm):
            rows.append({"text": t["text"], "km": float(t["km"]), "sec": float(t["sec"]), "norm": norm[t["first"]]})
    return rows


def preview_set(ws: M.Workspace, set_: M.Set, params: Optional[M.Params]) -> Dict[str, Any]:
    """``POST /api/preview/set``: the set (saved or an unsaved draft) with sample params -> name, km, steps."""
    draft = copy.deepcopy(set_)
    draft.id = draft.id or "set_draft"
    ws2 = copy.deepcopy(ws)
    _replace_item(ws2.sets, draft, "id")
    v = Validator(ws2)
    try:
        v.set_(draft, set())
    except Exception as e:           # a validator bug never hides the preview
        v.add("error", "set", draft.id, None, _m("ops.internal_check", "internal: could not check this ({type}: {text})",
                                               type=type(e).__name__, text=str(e)))
    problems = list(v.issues)
    if has_errors(problems):
        raise PreviewError(next(i.message for i in problems if i.severity == "error"), issues_of(problems))
    engine = Engine(ws2)
    try:
        sport = get_sport(draft.sport)
        use = engine.set_use(draft.id, params, sport)
        wo = M.Workout(id="wo_preview", name=use.name, sport=draft.sport, type="")
        day = Day(entry=None, workout=wo, sport=sport, date=None, km=use.km, name=use.name, main_name="", extras="",
                  edited=False, type_key="", blocks=[], uses=[use], nodes=use.nodes, fills=[])
        trace: List[Dict[str, Any]] = []
        payload, _, _ = engine.payload(day, trace)
    except (EngineError, KeyError) as e:
        msg = messages.text_of(e.args[0]) if isinstance(e, KeyError) else messages.text_of(e)
        raise PreviewError(msg, issues_of(problems) + [issue("error", "set", draft.id, None, msg)]) from None
    warnings = [issue("warning", "set", draft.id, None, w) for w in use.warnings]
    return {"name": use.name, "km": use.km, "steps": preview_rows(sport, payload, trace),
            "issues": issues_of(problems) + warnings}


def _block_origin(local: bool, bid: str, removed: PySet[str], added: PySet[str], overridden: PySet[str]) -> str:
    if bid in removed:
        return "removed"
    if bid in added:
        return "added"
    if local:
        return "local"
    return "changed" if bid in overridden else "library"


def _day_tree_with_removed(wo: M.Workout, entry: Any) -> Tuple[List[M.Block], PySet[str]]:
    """The day's tree as the engine builds it up to (but not including) the removal step: added blocks placed,
    overrides applied. Returns it with the ids of the added blocks."""
    local = getattr(entry, "local_blocks", None)
    tree = copy.deepcopy(local if local is not None else wo.blocks)
    added_ids: PySet[str] = set()
    placed: Dict[Optional[str], int] = {}
    for ab in getattr(entry, "added", None) or []:
        blk = copy.deepcopy(ab.block)
        if ab.after is None:
            lst, idx = tree, -1
        else:
            hit = find_block(tree, ab.after)
            if hit is None:
                continue
            lst, idx = hit
        n = placed.get(ab.after, 0)
        lst.insert(idx + 1 + n, blk)
        placed[ab.after] = n + 1
        added_ids.update(b.id for b in iter_blocks([blk]))
    for bid, ov in (getattr(entry, "overrides", None) or {}).items():
        hit = find_block(tree, bid)
        if hit is not None:
            try:
                Engine._apply_override(hit[0][hit[1]], ov)
            except EngineError:
                pass
    return tree, added_ids


def day_block_rows(engine: Engine, wo: M.Workout, entry: Any, day: Day) -> List[Dict[str, Any]]:
    """The day editor's block list (``DayBlock``): every block of the day, library rows, the day's changes, added
    blocks, and removed rows (greyed, with 'restore')."""
    sport = day.sport
    tree, added_ids = _day_tree_with_removed(wo, entry)
    removed = set(getattr(entry, "removed", None) or [])
    overridden = set((getattr(entry, "overrides", None) or {}).keys())
    local = getattr(entry, "local_blocks", None) is not None
    fills = {s.id: v for s, v in day.fills if s.id}
    uses = {u.block_id: u for u in day.uses if u.block_id}
    nodes: Dict[str, Any] = {}

    def collect(ns: Sequence[Any]) -> None:
        for n in ns:
            if n.id:
                nodes[n.id] = n
            if isinstance(n, Repeat):
                collect(n.children)
    collect(day.nodes)
    rows: List[Dict[str, Any]] = []
    timed = sport.size_kind() == TIME and sport.fill_use() != FILL_NONE       # its Fill is a time: every block says one

    def node_of(b: M.Block) -> Optional[Any]:
        node = nodes.get(b.id)
        if isinstance(node, Step) and node.end == "fill":
            return engine.filled(node, day.size.kind, fills[b.id])
        return node

    def km_of(b: M.Block, origin: str) -> Optional[float]:
        if origin == "removed":
            return None
        if b.kind == "set":
            u = uses.get(b.id)
            return u.km if u else None
        node = node_of(b)
        return engine.node_km(node, sport) if isinstance(node, (Step, Repeat, Line)) else None

    def time_of(b: M.Block, origin: str) -> Dict[str, float]:
        if origin == "removed" or not timed:
            return {}
        if b.kind == "set":
            u = uses.get(b.id)
            return {"sec": sum(engine.node_sec(n, sport) for n in u.nodes)} if u else {}
        node = node_of(b)
        return {"sec": engine.node_sec(node, sport)} if isinstance(node, (Step, Repeat, Line)) else {}

    def name_of(b: M.Block) -> Optional[str]:
        if b.kind == "set":
            return uses[b.id].name if b.id in uses else None
        node = nodes.get(b.id)
        return node.text if isinstance(node, Line) else None        # a sport's own block, as its text

    def walk(blocks: Sequence[M.Block], depth: int) -> None:
        for b in blocks:
            origin = _block_origin(local, b.id, removed, added_ids, overridden)
            rows.append({"block": b, "origin": origin, "depth": depth, "name": name_of(b), "km": km_of(b, origin),
                         **time_of(b, origin)})
            if b.kind == "repeat" and b.blocks:
                walk(b.blocks, depth + 1)
    walk(tree, 0)
    return rows


def preview_workout(ws: M.Workspace, *, workout: Optional[str], definition: Optional[M.Workout], date: Optional[str],
                    km: Optional[float], overrides: Dict[str, M.BlockOverride], removed: List[str],
                    added: List[M.AddedBlock], local_blocks: Optional[List[M.Block]], halfway: Optional[bool],
                    duration: Optional[str] = None, new_exercises: Sequence[M.Exercise] = (),
                    leg: bool = False) -> Dict[str, Any]:
    """``POST /api/preview/workout``: a day (a library workout or an unsaved definition + the day's fields) as the
    engine builds it: name, type, extras, blocks, fills, steps, summary, Garmin payload, issues. ``leg``: as a leg of a
    multisport session."""
    if new_exercises:
        sport = definition.sport if definition is not None else next((w.sport for w in ws.workouts if w.id == workout), "")
        ws = with_exercises(ws, new_exercises, sport or default_sport(ws))
    if definition is not None:
        wo = copy.deepcopy(definition)
        wo.id = wo.id or "wo_draft"
        ws2 = copy.deepcopy(ws)
        _replace_item(ws2.workouts, wo, "id")
    elif workout:
        ws2 = ws
        wo = next((w for w in ws.workouts if w.id == workout), None)
        if wo is None:
            raise not_found("workout", workout)
    else:
        raise bad_request(_m("ops.send_workout", "send a workout id or a definition"), "body.workout")
    entry = M.CalendarEntry(id="", date=date or "", sport=wo.sport, workout=wo.id, km=km, duration=duration,
                            overrides=copy.deepcopy(overrides), removed=list(removed), added=copy.deepcopy(added),
                            local_blocks=copy.deepcopy(local_blocks), halfway=halfway,
                            multi=M.Multi(id="ms_preview") if leg else None)
    problems: List[M.Issue] = []
    if definition is not None:
        problems += validate_workout(ws2, wo)
    problems += validate_day(ws2, entry, "calendar", None, date or "Day")
    seen, uniq = set(), []
    for i in problems:
        k = (i.severity, i.where.kind, i.where.id, i.where.field, i.message)
        if k not in seen:
            seen.add(k)
            uniq.append(i)
    if has_errors(uniq):
        raise PreviewError(next(i.message for i in uniq if i.severity == "error"), issues_of(uniq))
    engine = Engine(ws2)
    try:
        day = engine.resolve_day(entry)
        trace: List[Dict[str, Any]] = []
        payload, version, summary = engine.payload(day, trace)
    except EngineError as e:
        text = messages.text_of(e)
        raise PreviewError(text, issues_of(uniq) + [issue("error", "calendar", None, None, text)]) from None
    sport = day.sport
    filled = {s.id: engine.filled(s, day.size.kind, v) for s, v in day.fills if s.id}
    top = []
    for b in day.blocks:
        if b.kind == "step":
            node = next((n for n in day.nodes if isinstance(n, Step) and n.id == b.id), None)
            if node is None:
                continue
            if node.end == "fill":
                node = filled[b.id]
            top.append((b.type or "", engine.est_km(node, sport)))
    return {"name": day.name, "type": day.type_key, "extras": day.extras, "edited": day.edited,
            "blocks": day_block_rows(engine, wo, entry, day),
            "fills": [{"block_id": i, "km": engine.est_km(s, sport), "sec": engine.est_sec(s, sport)}
                      for i, s in filled.items()],
            "wu_cd_text": sport.wu_cd_text(top, engine.units), "halfway": day.halfway,
            "steps": preview_rows(sport, payload, trace), "summary": summary,
            "est_duration_sec": float(payload.get("estimatedDurationInSecs") or 0), "garmin_payload": payload,
            "hash": version, "issues": issues_of(uniq), **sport.preview_extras(day)}


# ============================================================================= weeks
def _entry_km(e: M.CalendarEntry) -> float:
    if e.frozen and e.frozen_snapshot is not None:
        return float(e.frozen_snapshot.km or 0.0)
    return float(e.km or 0.0)


def _shift_of(ws: M.Workspace) -> Callable[[M.CalendarEntry], int]:
    shifts = {i.id: int(i.day_shift or 0) for i in ws.plan_instances}
    return lambda e: shifts.get(e.from_plan.instance, 0) if e.from_plan is not None else 0


def _week_text(entries: Sequence[M.CalendarEntry], wk: dt.date, shift_of: Callable[[M.CalendarEntry], int],
               attr: str) -> Optional[str]:
    """A week's label or phase from its sessions (D-W176 amended, wave 2b fix pack): the first one (by date) of the
    sessions that belong to this week in their plan, i.e. whose date before their applied plan's day shift falls in
    this week (a +1 shift puts a Sunday run of plan week 2 on the Monday of calendar week 3: it doesn't name week 3);
    else the first one of any session of the week."""
    own = [e for e in entries if monday_of(dt.date.fromisoformat(e.date) - dt.timedelta(days=shift_of(e))) == wk]
    for group in (own, entries):
        v = next((getattr(e, attr) for e in group if getattr(e, attr)), None)
        if v is not None:
            return v
    return None


def weeks(ws: M.Workspace, start: Optional[dt.date], end: Optional[dt.date]) -> List[Dict[str, Any]]:
    """``GET /api/weeks``: per Mon-Sun week, totals and labels. Weeks are always whole: ``from`` / ``to`` in the middle
    of a week take the whole week (Phase 1 fix pack). Every week of the range is listed when both ends are given;
    otherwise the weeks from the first to the last entry or label. Frozen days count from their snapshot (km, time,
    quality, type: D-W69), never from the current library. ``time_sec`` is the engine's estimate (0 for a day that
    can't be built); ``quality`` counts sessions whose type is a quality type (D-W92; a speed variant takes its base
    type's value, main set or not); ``by_type_km`` uses the calendar type (a speed type when
    the day has speed sets). ``km`` and ``by_type_km`` count the sports sized by distance only (D-W358): hours on a bike
    aren't running km. ``sports`` has one row per sport with sessions that week (``sport_rows``). A label typed on
    the calendar (``calendar_weeks``) wins over the entries' own ``week`` / ``phase`` and its note (QoL-19) the same way, a typed note over the sessions' ``week_note``."""
    from alex.freeze import frozen_view
    if start is not None:
        start = monday_of(start)
    if end is not None:
        end = monday_of(end) + dt.timedelta(days=6)
    by_week: Dict[dt.date, List[M.CalendarEntry]] = {}
    for e in ws.calendar:
        d = dt.date.fromisoformat(e.date)
        if (start is None or d >= start) and (end is None or d <= end):
            by_week.setdefault(monday_of(d), []).append(e)
    labels = {w.week_start: w for w in ws.calendar_weeks}
    keys = set(by_week)
    for ws_ in labels:
        try:
            d = dt.date.fromisoformat(ws_)
        except ValueError:
            continue
        if (start is None or d >= monday_of(start)) and (end is None or d <= end):
            keys.add(d)
    if start is not None and end is not None:
        d = monday_of(start)
        while d <= end:
            keys.add(d)
            d += dt.timedelta(days=7)
    engine = Engine(ws)
    types = {w.id: w.type for w in ws.workouts}
    shift_of = _shift_of(ws)
    out = []
    for wk in sorted(keys):
        entries = sorted(by_week.get(wk, []), key=session_key)       # every session counts, doubles too (D-W188)
        km = time = 0.0
        quality = 0
        per_sport: Dict[str, float] = {}
        by_type: Dict[str, float] = {}
        rows: Dict[str, Dict[str, Any]] = {}
        for e in entries:
            k = _entry_km(e)
            per_sport[e.sport] = per_sport.get(e.sport, 0.0) + k
            row = rows.setdefault(e.sport, {"workouts": 0, "quality": 0, "km": 0.0, "time_sec": 0.0})
            row["workouts"] += 1
            by_km = counts_km(e.sport)
            if by_km:
                km += k
                row["km"] += k
            type_key = types.get(e.workout) or "unknown"
            fv = frozen_view(engine, e) if e.frozen else None
            if fv is not None:
                time += fv.duration_s
                quality += 1 if fv.quality else 0
                row["time_sec"] += fv.duration_s
                row["quality"] += 1 if fv.quality else 0
                type_key = fv.type_key or type_key
                if by_km:
                    by_type[type_key] = by_type.get(type_key, 0.0) + k
                else:
                    row["km"] += k or fv.est_km
                continue
            try:
                day = engine.resolve_day(e)
                payload, _, _ = engine.payload(day)
                sec = float(payload.get("estimatedDurationInSecs") or 0)
                time += sec
                row["time_sec"] += sec
                type_key = day.type_key
                if not by_km:
                    row["km"] += engine.totals(day).km
            except EngineError:
                pass
            hard = 1 if engine.is_quality(types.get(e.workout)) else 0
            quality += hard
            row["quality"] += hard
            if by_km:
                by_type[type_key] = by_type.get(type_key, 0.0) + k
        typed = labels.get(wk.isoformat())
        label = typed.label if typed and typed.label is not None else _week_text(entries, wk, shift_of, "week")
        phase = typed.phase if typed and typed.phase is not None else _week_text(entries, wk, shift_of, "phase")
        note = typed.note if typed and typed.note is not None else _week_text(entries, wk, shift_of, "week_note")
        out.append({"week_start": wk.isoformat(), "label": label, "phase": phase, "note": note, "km": km, "time_sec": time,
                    "workouts": len(entries), "quality": quality, "per_sport": per_sport, "by_type_km": by_type,
                    "sports": sport_rows(ws, rows)})
    return out


def sport_total(ws: M.Workspace, sport_key: str, sec: float, km: float) -> Optional[Dict[str, Any]]:
    """The sport's own total (``SportModule.week_total``) as ``{unit, value, text}``; None without a module."""
    try:
        return dataclasses.asdict(get_sport(sport_key).week_total([Estimate(sec=sec, km=km)], units_of(ws),
                                                                       ws.profile))
    except KeyError:
        return None


def sport_rows(ws: M.Workspace, rows: Dict[str, Dict[str, Any]]) -> List[Dict[str, Any]]:
    """Per-sport sums (``{sport: {workouts, quality, km, time_sec}}``) as the API lists them: the enabled sports in the
    profile's order, then the others, each with its own total. ``km`` and ``time_sec`` are estimates where the sport's
    sessions don't give them."""
    order = [k for k in enabled_keys(ws.profile) if k in rows]
    order += [k for k in rows if k not in order]
    return [{"sport": k, **rows[k], "total": sport_total(ws, k, rows[k]["time_sec"], rows[k]["km"])} for k in order]


def week_texts_cheap(ws: M.Workspace) -> Dict[dt.date, Dict[str, Optional[str]]]:
    """Each Mon-Sun week that has a session or a typed row -> its ``label``, ``phase`` and ``note``, by the rule ``weeks``
    uses (typed wins, else the first session's), without building any session (the .ics week events, QoL-19)."""
    by_week: Dict[dt.date, List[M.CalendarEntry]] = {}
    for e in ws.calendar:
        by_week.setdefault(monday_of(dt.date.fromisoformat(e.date)), []).append(e)
    typed: Dict[dt.date, M.CalendarWeek] = {}
    for w in ws.calendar_weeks:
        try:
            typed[dt.date.fromisoformat(w.week_start)] = w
        except ValueError:
            continue
    shift_of = _shift_of(ws)
    out: Dict[dt.date, Dict[str, Optional[str]]] = {}
    for wk in set(by_week) | set(typed):
        t = typed.get(wk)
        entries = sorted(by_week.get(wk, []), key=session_key)
        out[wk] = {a: (getattr(t, b) if t is not None and getattr(t, b) is not None else _week_text(entries, wk, shift_of, c))
                   for a, b, c in (("label", "label", "week"), ("phase", "phase", "phase"), ("note", "note", "week_note"))}
    return out


def _week_phases_cheap(ws: M.Workspace) -> Dict[dt.date, Optional[str]]:
    """Each Mon-Sun week that has a session or a typed label -> its phase, by the rule ``weeks`` uses (a typed phase
    wins, else the first session's), without building any session."""
    by_week: Dict[dt.date, List[M.CalendarEntry]] = {}
    for e in ws.calendar:
        by_week.setdefault(monday_of(dt.date.fromisoformat(e.date)), []).append(e)
    typed: Dict[dt.date, M.CalendarWeek] = {}
    for w in ws.calendar_weeks:
        try:
            typed[dt.date.fromisoformat(w.week_start)] = w
        except ValueError:
            continue
    out: Dict[dt.date, Optional[str]] = {}
    shift_of = _shift_of(ws)
    for wk in set(by_week) | set(typed):
        t = typed.get(wk)
        entries = sorted(by_week.get(wk, []), key=session_key)
        out[wk] = t.phase if t is not None and t.phase is not None else _week_text(entries, wk, shift_of, "phase")
    return out


def phase_totals(ws: M.Workspace, start: Optional[dt.date], end: Optional[dt.date]) -> List[Dict[str, Any]]:
    """``GET /api/weeks/phases`` (WP11, D-W176): the calendar's phase runs, each a stretch of consecutive Mon-Sun weeks
    with the same phase (a week with no phase, or with no session and no label, ends a run), with the totals of the
    whole run (km, time, sessions, quality sessions: the sums of ``weeks``, so frozen days count from their
    snapshot). ``from`` / ``to`` keep the runs that overlap them; each run is always whole."""
    phases = _week_phases_cheap(ws)
    runs: List[List[dt.date]] = []
    current: Optional[str] = None
    for wk in sorted(phases):
        ph = phases[wk]
        if ph is not None and runs and current == ph and runs[-1][-1] + dt.timedelta(days=7) == wk:
            runs[-1].append(wk)
        elif ph is not None:
            runs.append([wk])
        current = ph
    lo = monday_of(start) if start is not None else None
    hi = end
    out: List[Dict[str, Any]] = []
    for run in runs:
        first, last = run[0], run[-1]
        if (lo is not None and last < lo) or (hi is not None and first > hi):
            continue
        rows = weeks(ws, first, last)
        by_sport: Dict[str, Dict[str, Any]] = {}
        for r in rows:
            for s in r["sports"]:
                add = by_sport.setdefault(s["sport"], {"workouts": 0, "quality": 0, "km": 0.0, "time_sec": 0.0})
                for k in add:
                    add[k] += s[k]
        out.append({"phase": phases[first], "from": first.isoformat(), "to": (last + dt.timedelta(days=6)).isoformat(),
                    "weeks": len(run), "km": sum(r["km"] for r in rows), "time_sec": sum(r["time_sec"] for r in rows),
                    "workouts": sum(r["workouts"] for r in rows), "quality": sum(r["quality"] for r in rows),
                    "week_starts": [w.isoformat() for w in run], "sports": sport_rows(ws, by_sport)})
    return out


# ============================================================================= entries
SYSTEM_ENTRY_FIELDS = ("garmin", "actual", "frozen", "frozen_snapshot", "corrected")


def entry_dict(e: M.CalendarEntry) -> Dict[str, Any]:
    return M.to_dict(e)


def resolved_names(ws: M.Workspace, entries: Sequence[M.CalendarEntry]) -> Dict[str, Dict[str, Any]]:
    """D-W99: per session id, ``{name, type, hash}`` as the engine sends it to Garmin (``name`` carries the Garmin
    prefix and the km, like the workout on the watch; ``type`` is the calendar type, a speed variant when the day has
    speed sets; ``hash`` is the content version the push compares). A frozen session answers from its snapshot (D-W69);
    a session that can't be built has no name or hash (its type is its workout's). A sport whose sessions read one
    line per line (``SportModule.event_lines``) also gets ``duration_s`` and ``lines`` (and its ``session_facts``); a
    session that is never sent (``SportModule.plan_only``) gets ``plan_only: true``. Leg 1 of a multisport session gets
    its ``multi`` with what the whole is: ``title``, ``seconds``, ``hash``, ``on_garmin`` and ``plan_only``."""
    from alex import multisport_garmin as MG
    from alex.freeze import frozen_view, plan_only
    engine = Engine(ws)
    types = {w.id: w.type for w in ws.workouts}
    out: Dict[str, Dict[str, Any]] = {}
    built: Dict[str, Any] = {}                               # the legs of multisport sessions
    failed: Dict[str, str] = {}
    firsts = {e.multi.id: e.id for e in entries if e.multi is not None and e.multi.leg == 1}
    asked = {e.id for e in entries}
    others = [e for e in ws.calendar if e.multi is not None and e.multi.id in firsts and e.id not in asked] if firsts else []
    for e in [*entries, *others]:
        fv = frozen_view(engine, e) if e.frozen else None
        if fv is not None:
            out[e.id] = {"name": fv.name, "type": fv.type_key or types.get(e.workout), "hash": fv.version,
                         **_lines_of(fv)}
            built[e.id] = (fv, fv.payload, fv.version)
            continue
        try:
            day = engine.resolve_day(e)
            payload, version, _ = engine.payload(day)
            out[e.id] = {"name": day.name, "type": day.type_key, "hash": version, **_lines_of(day)}
            built[e.id] = (day, payload, version)
        except EngineError as err:
            out[e.id] = {"name": None, "type": types.get(e.workout), "hash": None}
            failed[e.id] = messages.text_of(err)
    for e in [*entries, *others]:
        if plan_only(e, engine.workouts):
            out[e.id]["plan_only"] = True
    for w in MG.wholes(ws, built, failed, lambda e: plan_only(e, engine.workouts),
                       lambda d: d.sport.garmin_blocker(d)) if firsts else ():
        first = w.legs[0]
        if firsts.get(first.multi.id) != first.id:
            continue
        version, there = MG.on_garmin(w)
        names = [_leg_name(ws, e.workout, out[e.id]["name"]) for e in w.legs]
        out[first.id]["multi"] = {
            **M.to_dict(first.multi), "title": MS.title(first.multi, names),
            "seconds": round(MS.total_seconds(w.legs, [built[e.id][0].duration_s if e.id in built else None
                                                       for e in w.legs])),
            "hash": version, "on_garmin": there, "plan_only": w.stays}
    for e in others:
        del out[e.id]
    return out


def _leg_name(ws: M.Workspace, workout: str, name: Optional[str]) -> str:
    """A leg's name without the Garmin prefix; its workout's when the leg can't be built."""
    if name is None:
        return next((w.name for w in ws.workouts if w.id == workout), workout)
    return MS.bare(name, ws.settings.garmin_prefix or "")


def _lines_of(day: Any) -> Dict[str, Any]:
    lines = day.sport.event_lines(day)
    return {} if lines is None else {"duration_s": day.duration_s or 0.0, "lines": lines, **day.sport.session_facts(day)}


def clean_new_entry(e: M.CalendarEntry, new_id: str, sport: Optional[str] = None) -> M.CalendarEntry:
    """A new entry: server-assigned id, no system fields (a copy never inherits the Garmin link or a freeze), and no
    link to a plan: a pasted or bulk-created day is the user's own, not a day of an applied plan (D-W71). It is no leg of
    the multisport session it may be a copy of (``bulk`` joins the copies). ``sport`` fills an entry sent without one."""
    out = copy.deepcopy(e)
    out.id = new_id
    out.garmin = None
    out.actual = None
    out.frozen = False
    out.frozen_snapshot = None
    out.corrected = None
    out.from_plan = None
    out.multi = None
    if not out.sport and sport:
        out.sport = sport
    return out


def workout_sport(ws: M.Workspace, workout: Any) -> str:
    """The sport of a library workout ("" for an unknown one): what a session sent without a sport gets."""
    return next((w.sport for w in ws.workouts if w.id == workout), "")


def freeze_if_past(ws: M.Workspace, entry: M.CalendarEntry, today: dt.date, now: dt.datetime,
                   was: Optional[M.CalendarEntry] = None) -> M.CalendarEntry:
    """D-W71: a day created on, or moved onto, a date before today is frozen at once, with its snapshot, like any past
    day. ``was``: the session before the change (one corrected in it keeps the correction). 422 when it can't be built (a
    past day has to be complete: its snapshot is what stays)."""
    from alex.freeze import corrected, freeze
    if entry.frozen or dt.date.fromisoformat(entry.date) >= today:
        return entry
    if was is not None and corrected(entry_dict(was), entry_dict(entry), today):
        entry = dataclasses.replace(entry, corrected=True)
    ws2 = copy.deepcopy(ws)
    _replace_item(ws2.calendar, entry, "id")
    try:
        return freeze(Engine(ws2), entry, now)
    except EngineError as e:
        msg = _m("ops.past_day_unbuildable", "{date} is in the past, so the day freezes at once, but it can't be built: "
                 "{reason}", date=entry.date, reason=messages.text_of(e))
        raise OpsError(422, msg, [issue("error", "calendar", entry.id or None, None, msg)]) from None


def check_entry_dates(entries: Iterable[M.CalendarEntry]) -> None:
    """Every entry has a valid date (422 otherwise). A day may hold any number of sessions, of any sport (doubles,
    WP10c, D-W188: the "one workout per day per sport" rule and its 409 are gone)."""
    for e in entries:
        parse_date(e.date, "body.date")
        if not e.date:
            raise bad_request(_m("ops.entry_needs_date", "an entry needs a date"), "body.date")


def sessions_on(ws: M.Workspace, date: str, sport: Optional[str] = None,
                but: Optional[str] = None) -> List[M.CalendarEntry]:
    """The sessions on ``date`` (of ``sport`` when given; ``but`` left out), in the day's order (slot, then id)."""
    return sorted((o for o in ws.calendar if o.date == date and o.id != but and (sport is None or o.sport == sport)),
                  key=session_key)


def bulk(ws: M.Workspace, ops: Sequence[Any], new_id: Callable[[], str], dry_run: bool,
         today: Optional[dt.date] = None, now: Optional[dt.datetime] = None,
         sport: Optional[str] = None) -> Tuple[List[Patch], Dict[str, Any]]:
    """``POST /api/calendar/bulk``: many creates / updates / deletes / moves as one change. Frozen entries are skipped
    and reported in ``refused`` (architecture.md#frozen-past-days). A day may end up with any number of sessions
    (D-W188). Created days are unlinked from any plan; a day created on, or moved onto, a date before ``today`` freezes
    at once (D-W71). A move takes every leg of a multisport session, a copy (``create`` with the ``multi`` of the
    session it copies) makes a new one with every leg, a delete takes the leg named (WP17 M8, ``with_legs``); an update
    can't change ``multi`` itself."""
    work: Dict[str, Optional[M.CalendarEntry]] = {e.id: copy.deepcopy(e) for e in ws.calendar}
    orig = {e.id: e for e in ws.calendar}
    created: List[str] = []
    updated: List[str] = []
    deleted: List[str] = []
    refused: List[Dict[str, Any]] = []
    copies: Dict[str, M.Multi] = {}                    # created session -> the ``multi`` of the one it copies

    def target(op: Any) -> Optional[M.CalendarEntry]:
        cur = work.get(op.id) if op.id else None
        if cur is None:
            refused.append(issue("error", "calendar", op.id, None, _m("ops.bulk.no_entry", "{op}: no calendar entry '{id}'",
                                                                      op=op.op, id=op.id)))
            return None
        if cur.frozen:
            refused.append(issue("error", "calendar", op.id, None,
                                 _m("ops.bulk.frozen", "{date}: past days are frozen: {op} skipped (unfreeze the day to "
                                    "change it)", date=cur.date, op=op.op)))
            return None
        return cur

    for op in ops:
        if op.op == "create":
            if op.entry is None:
                refused.append(issue("error", "request", None, "entry", _m("ops.bulk.create_needs_entry",
                                                                          "create needs an entry")))
                continue
            e = clean_new_entry(op.entry, new_id(), op.entry.sport or workout_sport(ws, op.entry.workout) or sport)
            work[e.id] = e
            created.append(e.id)
            if op.entry.multi is not None:
                copies[e.id] = copy.deepcopy(op.entry.multi)
        elif op.op == "delete":
            cur = target(op)
            if cur is not None:
                if op.id in created:
                    created.remove(op.id)
                else:
                    deleted.append(op.id)
                work[op.id] = None
        elif op.op in ("update", "move"):
            cur = target(op)
            if cur is None:
                continue
            data = entry_dict(cur)
            if op.op == "move":
                if op.move_days is None:
                    refused.append(issue("error", "request", op.id, "move_days", _m("ops.bulk.move_needs_days",
                                                                                     "move needs move_days")))
                    continue
                d = parse_date(cur.date, "date")
                data["date"] = (d + dt.timedelta(days=int(op.move_days))).isoformat()
            else:
                before = entry_dict(cur)
                fields = op.fields or {}
                data.update(copy.deepcopy(fields))
                data["id"] = cur.id
                sizes = [f for f in SIZE_FIELDS.values() if fields.get(f) is not None]
                if len(sizes) == 1:                           # one size replaces the other (D-W357)
                    data.update({f: None for f in SIZE_FIELDS.values() if f not in sizes and f not in fields})
                if fields.get("workout") and not fields.get("sport"):         # the session's sport is its workout's
                    data["sport"] = workout_sport(ws, fields["workout"]) or cur.sport
                for k in (*SYSTEM_ENTRY_FIELDS, "multi"):     # the system fields are never edited from outside
                    if k in before:
                        data[k] = before[k]
                    else:
                        data.pop(k, None)
            try:
                work[op.id] = M.from_dict(M.CalendarEntry, data, "$.fields")
            except ValueError as e:
                refused.append(issue("error", "request", op.id, "fields", messages.text_of(e)))
                continue
            if op.id not in created and op.id not in updated:
                updated.append(op.id)
    if copies:
        copied = [work[i] for i in created if i in copies]
        for e in copied:
            e.multi = copies[e.id]

        def clone(e: M.CalendarEntry) -> M.CalendarEntry:
            return clean_new_entry(e, new_id())
        for e in MS.split_copies(copied, ws.calendar, MS.ON_CALENDAR, clone, lambda e: e.id,
                                 {e.multi.id for e in ws.calendar if e.multi is not None}):
            work[e.id] = e
            created.append(e.id)
    now_there = {i: e for i, e in work.items() if e is not None}
    workouts = {w.id: w for w in ws.workouts}
    for i in MS.settle(orig, now_there, MS.ON_CALENDAR, lambda e: _stays_in_app(e.sport, workouts.get(e.workout))):
        work[i] = now_there[i]
        if i not in updated:
            updated.append(i)
    live = [e for e in work.values() if e is not None]
    check_entry_dates(live)                            # dates only: a day may hold any number of sessions (D-W188)
    if today is not None:                              # days put on a past date freeze at once (D-W71)
        final = copy.deepcopy(ws)
        final.calendar = live
        for eid in created + updated:
            e = work.get(eid)
            if e is not None and not e.frozen and dt.date.fromisoformat(e.date) < today and \
                    (eid in created or e.date != orig[eid].date):
                work[eid] = freeze_if_past(final, e, today, now or dt.datetime.combine(today, dt.time()), orig.get(eid))
    patches: List[Patch] = []
    for eid, e in work.items():
        before = orig.get(eid)
        if e is None:
            if before is not None:
                patches.append(Patch(("calendar", eid), None, None))
        elif before is None or entry_dict(e) != entry_dict(before):
            patches.append(Patch(("calendar", eid), None, entry_dict(e)))
    updated = [i for i in updated if work.get(i) is not None and entry_dict(work[i]) != entry_dict(orig[i])]
    result: Dict[str, Any] = {"created": created, "updated": updated, "deleted": deleted, "refused": refused}
    if dry_run:
        result["preview"] = [_entry_diff(orig.get(p.path[1]), work.get(p.path[1])) for p in patches]
        return [], result
    return patches, result


def _entry_diff(before: Optional[M.CalendarEntry], after: Optional[M.CalendarEntry]) -> Dict[str, Any]:
    eid = (after or before).id
    if before is None:
        return {"kind": "calendar", "id": eid, "change": "added", "fields": {}}
    if after is None:
        return {"kind": "calendar", "id": eid, "change": "removed", "fields": {}}
    a, b = entry_dict(before), entry_dict(after)
    return {"kind": "calendar", "id": eid, "change": "changed",
            "fields": {k: [a.get(k), b.get(k)] for k in sorted(set(a) | set(b)) if a.get(k) != b.get(k)}}


# ============================================================================= days as workouts
def default_name_pattern(source: str, name: str) -> str:
    """The source workout's name pattern with its first word replaced by the new name (D-W29)."""
    m = re.match(r"[^\s{]+", source or "")          # the leading literal word: "GA" in "GA{extras} · {km} km"
    if m is None:                                    # the pattern starts with a placeholder: keep it all
        return f"{name} {source}".strip()
    return name + source[m.end():]


def _fresh_block_ids(blocks: List[M.Block], used: PySet[str], rng: random.Random) -> None:
    """Blocks added on a day carry ``d…`` ids; in the library they are ``b…`` (D-W25). Renames them in place."""
    for b in blocks:
        if b.id.startswith("d") or not b.id:
            b.id = random_id("b", used, rng, 5)
        used.add(b.id)
        if b.kind == "repeat" and b.blocks:
            _fresh_block_ids(b.blocks, used, rng)


def day_as_workout(ws: M.Workspace, day_like: Any, *, name: str, wid: Optional[str], name_pattern: Optional[str],
                   rng: random.Random) -> M.Workout:
    """The day's resolved block list as a new library workout (``Engine.resolve_day``: library blocks + overrides +
    added - removed, or the day-local order)."""
    if not name.strip():
        raise bad_request(_m("ops.name_new_workout", "name the new workout"), "body.name")
    engine = Engine(ws)
    used_ids = [w.id for w in ws.workouts]
    if wid:
        check_new_id(wid, used_ids, "workout id")
    else:
        wid = slug_id("wo_", name, used_ids)
    from alex.freeze import frozen_view
    fv = frozen_view(engine, day_like) if isinstance(day_like, M.CalendarEntry) and day_like.frozen else None
    if fv is not None and fv.day is None:
        return _snapshot_as_workout(ws, engine, day_like, fv, wid, name.strip(), name_pattern)
    try:
        day = fv.day if fv is not None else engine.resolve_day(day_like)
    except EngineError as e:
        text = messages.text_of(e)
        raise OpsError(422, text, [issue("error", "calendar", getattr(day_like, "id", None), None, text)]) from None
    src = day.workout
    blocks = copy.deepcopy(day.blocks)
    _fresh_block_ids(blocks, {b.id for b in iter_blocks(blocks) if not b.id.startswith("d")}, rng)
    if day.sport.own_name(src, "") is not None:          # a sport without name patterns (strength)
        pattern = ""
    else:
        pattern = name_pattern or default_name_pattern(src.name_pattern, name.strip())
    return M.Workout(id=wid, name=name.strip(), sport=src.sport, type=src.type, name_pattern=pattern,
                     description=src.description, fill_min_km=src.fill_min_km, halfway=src.halfway, blocks=blocks,
                     **_own_keys(day.sport, src))


def _own_keys(sport: SportModule, src: M.Workout) -> Dict[str, Any]:
    """The workout fields of the sport's own (``SportModule.workout_keys``) a copy of ``src`` keeps."""
    return {k: copy.deepcopy(getattr(src, k)) for k in sport.workout_keys()}


def _snapshot_as_workout(ws: M.Workspace, engine: Engine, entry: M.CalendarEntry, fv: Any, wid: str, name: str,
                         name_pattern: Optional[str]) -> M.Workout:
    """A frozen day whose workout changed (or was deleted) since it froze, saved as a workout from its snapshot (D-W69):
    the snapshot's steps become step blocks; each target becomes the zone that sends exactly that target today, else
    "none" (the step's note says what it was)."""
    sport, snap = fv.sport, fv.entry.frozen_snapshot
    norm_of: Dict[Any, str] = {}
    for t in ws.zones:
        if t.sport != entry.sport:
            continue
        try:
            rt = engine.resolved(t.key, sport)
            probe = sport.garmin_target(rt)
            got = sport.normalise_garmin_steps({"workoutSegments": [{"workoutSteps": [dict(
                {"type": "ExecutableStepDTO", "stepType": {"stepTypeKey": "interval"}}, **probe)]}]})
            nt = got[0].target if got else None
        except Exception:                                    # a zone that can't be resolved matches nothing
            continue
        if nt is not None and nt.type != "none":
            norm_of.setdefault(json_key(nt), t.key)

    def target_key(nt: M.NormTarget) -> str:
        return norm_of.get(json_key(nt), "none")
    try:
        blocks = sport.blocks_from_snapshot(ws, snap.steps, target_key, snap.extras)
    except ValueError as e:
        text = messages.text_of(e)
        raise OpsError(422, text, [issue("error", "calendar", entry.id, None, text)]) from None
    src = next((w for w in ws.workouts if w.id == entry.workout), None)
    wtype = fv.type_key if any(t.key == fv.type_key for t in ws.types) else (src.type if src else "")
    pattern = name_pattern or (default_name_pattern(src.name_pattern, name) if src else f"{name}{{extras}}{sport.pattern_size()}")
    own = {**(_own_keys(sport, src) if src else {}), **sport.workout_from_norm(snap.extras or {})}   # what was sent wins
    if sport.own_name(M.Workout(name=name), "") is not None:
        pattern = ""
    return M.Workout(id=wid, name=name, sport=entry.sport, type=wtype or "", name_pattern=pattern,
                     description=src.description if src else (fv.description or ""),
                     fill_min_km=None, halfway=False, blocks=blocks, **own)


def json_key(nt: Any) -> Tuple[Any, ...]:
    """What tells a normalised target from another."""
    return (nt.type, nt.low, nt.high, nt.word)


def reverted(e: M.CalendarEntry) -> M.CalendarEntry:
    out = copy.deepcopy(e)
    out.overrides, out.removed, out.added, out.local_blocks = {}, [], [], None
    return out


def relinked(day: Any, workout_id: str) -> Any:
    out = copy.deepcopy(day)
    out.workout = workout_id
    if isinstance(out, M.CalendarEntry):
        out.overrides, out.removed, out.added, out.local_blocks = {}, [], [], None
    else:                                                    # a plan day: keys omitted when empty
        out.overrides = out.removed = out.added = out.local_blocks = None
    return out


# ============================================================================= plan application
#: The choices of each conflict kind. ``add`` (WP10c, D-W189): put the plan's day on that date beside the session(s)
#: already there (a day may hold any number of sessions, D-W188); it is listed first because it is the dialogs' default.
CONFLICT_CHOICES = {
    "on_race_day": ["keep_original_day", "move_to", "drop"],
    "existing_entry": ["add", "replace", "skip", "move_to"],
    "today_or_past": ["skip", "move_to"],
    "frozen": ["add", "skip", "move_to"],
}
SHIFT_CHOICES = {
    "on_race_day": ["keep_original_day", "move_to", "drop"],
    "existing_entry": ["add", "replace", "skip", "move_to"],
    "today_or_past": ["keep_original_day", "drop"],
    "frozen": ["add", "keep_original_day", "move_to"],
}
RACE_DECISIONS = ("keep_original_day", "move_to", "drop")
#: ``on_conflict`` values: the default for conflicts without a decision (``ask`` refuses with 422).
POLICIES = ("add", "replace", "skip", "ask")


def slot_key(day: M.PlanDay) -> str:
    """A conflict's key: the plan day's id (D-W67; it was ``w{week}-{weekday}``, which a multi-sport plan can't use)."""
    return day.id


@dataclass
class Slot:
    """One plan day being placed on the calendar (apply) or one applied entry being moved (shift). (Not the time-of-day
    ``slot`` of a session: that one is ``day.slot``.)"""
    day: M.PlanDay
    key: str
    original: dt.date                  # the layout date before the day shift
    date: Optional[dt.date]            # where it lands now (None = not placed / dropped)
    sport: str = ""                    # the day's sport: an occupied date is one with a session of this sport
    offset: int = 0                    # shift: days the entry was moved by hand from its plan date (kept, D-W71)
    race: Optional[str] = None
    fixed: bool = False                # the final race: never moved by the day shift
    entry: Optional[M.CalendarEntry] = None      # shift: the applied entry
    current: Optional[dt.date] = None            # shift: the entry's current date
    immovable: bool = False            # shift: past, today or frozen: stays
    kind: Optional[str] = None         # the (last) conflict kind it hit
    existing: Optional[M.CalendarEntry] = None   # the first session already on that date (day order)
    existing_all: List[M.CalendarEntry] = field(default_factory=list)   # every session of its sport already there
    action: Optional[str] = None       # the decision that settled it
    replaces: List[str] = field(default_factory=list)   # ids of the sessions this day replaces (WP10c: all of that date)
    suggested: Optional[dt.date] = None
    unresolved: bool = False
    skipped: bool = False
    past: bool = False                 # it hit the future-only rule
    race_decision: Optional[Any] = None   # the decision applied to a race-day conflict (stored with the instance)
    clash: Optional[str] = None        # kept for the contract: plan days never clash with each other since WP10c
    hit: Optional[dt.date] = None      # WP10c: the first occupied date it landed on (listed with its choice, D-W189)
    hit_existing: List[M.CalendarEntry] = field(default_factory=list)   # the sessions on that first occupied date
    hit_action: Optional[str] = None   # what settled it there (a later date it was moved to has its own outcome)
    group: Optional[str] = None        # WP17 M8: the multisport session it is a leg of ("": none; None: its plan day's)
    mates: List["Slot"] = field(default_factory=list)   # its other legs: they follow what is settled for this one
    follows: bool = False              # a leg that follows another: no conflict of its own

    def keys(self) -> List[str]:
        return [self.key, *(m.key for m in self.mates)]

    def sports(self) -> List[str]:
        return list(dict.fromkeys([self.sport, *(m.sport for m in self.mates)]))


def stored_decisions(overrides: Optional[Sequence[M.InstanceOverride]]) -> Dict[str, Any]:
    return {o.day: SimpleNamespace(conflict=o.day, action=o.action, date=o.date, stored=True) for o in overrides or []}


def decision_map(decisions: Sequence[Any], plan: Optional[M.Plan] = None) -> Dict[str, Any]:
    """Decisions by conflict key (a plan day id). A key that names no day of ``plan`` is refused (422)."""
    ids = {d.id for d in plan.days} if plan is not None else None
    out: Dict[str, Any] = {}
    for d in decisions:
        if ids is not None and d.conflict not in ids:
            raise bad_request(_m("ops.conflict.bad_key", "'{key}' isn't a conflict key of this plan (the key is the plan "
                                 "day's id)", key=d.conflict), "body.decisions")
        out[d.conflict] = d
    return out


def _free_near(date: dt.date, *, blocked: PySet[dt.date], earliest: dt.date,
               race_date: Optional[dt.date]) -> Optional[dt.date]:
    """The nearest day to ``date`` (earlier first) that is free, not the final race day and not before ``earliest``."""
    for dist in range(1, 15):
        for cand in (date - dt.timedelta(days=dist), date + dt.timedelta(days=dist)):
            if cand >= earliest and cand not in blocked and cand != race_date:
                return cand
    return None


Static = Dict[Tuple[dt.date, str], List[M.CalendarEntry]]       # (date, sport) -> the sessions already there


def static_map(entries: Iterable[M.CalendarEntry]) -> Static:
    """The sessions that stay put, by (date, sport), each list in the day's order (slot, then id)."""
    out: Static = {}
    for e in sorted(entries, key=session_key):
        out.setdefault((dt.date.fromisoformat(e.date), e.sport), []).append(e)
    return out


def _join_slots(slots: Sequence[Slot]) -> None:
    """The legs of one multisport session are placed as one: a conflict is asked once, for the first leg (one that has a
    session already, when a leg is new), and its answer goes for all (sports/multisport.md#data)."""
    groups: Dict[str, List[Slot]] = {}
    for s in slots:
        s.mates, s.follows = [], False
        group = s.group if s.group is not None or s.day.multi is None else s.day.multi.id
        if group and not s.immovable:
            groups.setdefault(group, []).append(s)
    for legs in groups.values():
        legs.sort(key=lambda s: (s.entry is None and any(x.entry is not None for x in legs),
                                 s.day.multi.leg if s.day.multi is not None else 0))
        legs[0].mates = legs[1:]
        for s in legs[1:]:
            s.follows = True


def _follow(lead: Slot) -> None:
    """What was settled for a slot, for the other legs of its multisport session."""
    for m in lead.mates:
        m.kind = m.existing = m.suggested = m.clash = m.hit = m.hit_action = None
        m.existing_all, m.replaces, m.hit_existing = [], [], []
        m.date, m.action, m.unresolved, m.past, m.race_decision = (lead.date, lead.action, lead.unresolved, lead.past,
                                                                  lead.race_decision)
        m.skipped = lead.skipped and (m.entry is not None or lead.entry is None)     # (a new leg joins one that stays)


def resolve_slots(slots: List[Slot], *, static: Static, today: dt.date, shifting: bool,
                  decisions: Dict[str, Any], policy: str, race_date: Optional[dt.date],
                  choices: Optional[Dict[str, List[str]]] = None) -> None:
    """Settle every movable slot's date. A slot is classified by what it lands on: the final race day (a day the plan
    itself puts there, beside the final race, is not a conflict: a double, D-W188), a day the future-only rule protects
    (apply: before today; shift: today or before), or a date that already has a session of its sport (an *occupied*
    date: ``existing_entry``, or ``frozen`` when they are all frozen). The plan's own days never conflict with each
    other: several may land on one date (doubles, WP10c). Then the explicit decision for its key applies (once), else
    the default ``policy``: ``add`` (an occupied date: the day goes beside the sessions there; anything else is
    skipped), ``skip`` (leave the plan's day out; while shifting, the entry stays where it is), ``replace`` (the unfrozen
    sessions of its sport on that date go; anything else is skipped) or ``ask`` (left unresolved). A day on the final
    race day is never settled by a default. A decision must be one of its conflict's ``choices`` (422 otherwise).
    Fills in ``kind``, ``existing``, ``existing_all``, ``action``, ``replaces``, ``suggested``, ``unresolved``,
    ``skipped``, ``past`` and ``race_decision``. The legs of a multisport session are one (``_join_slots``)."""
    choices = choices or (SHIFT_CHOICES if shifting else CONFLICT_CHOICES)
    earliest = today + dt.timedelta(days=1) if shifting else today
    placed: PySet[Tuple[dt.date, str]] = {(s.date, s.sport) for s in slots if s.immovable and s.date is not None}
    _join_slots(slots)
    movable = [s for s in slots if not s.immovable and not s.follows]
    tentative = {k: (s.date, sp) for s in movable if s.date is not None for k, sp in _legs(s)}
    gone: PySet[str] = set()                                    # sessions a replace already took

    def classify(s: Slot, cand: dt.date, decided: bool = False) -> Tuple[Optional[str], List[M.CalendarEntry]]:
        if race_date is not None and cand == race_date and not s.fixed and s.original != race_date:
            return "on_race_day", []
        if (shifting and cand <= today) or (not shifting and cand < today):
            return "today_or_past", []
        was = [e for sp in s.sports() for e in static.get((cand, sp), [])]
        there = [e for e in was if e.id not in gone]
        if there:
            live = [e for e in there if not e.frozen]
            return ("existing_entry" if live else "frozen"), there
        if was and decided:
            # another day of the plan replaced the sessions that were here: this day's own choice for that date (skip
            # it, move it...) still stands, and it stays listed, instead of being placed silently
            return "existing_entry", []
        return None, []

    def decision(s: Slot) -> Optional[Any]:
        """The decision for it: one for any of its legs, a stored one last."""
        given = [decisions[k] for k in s.keys() if k in decisions]
        return next((d for d in given if not getattr(d, "stored", False)), given[0] if given else None)

    def explicit(s: Slot) -> bool:
        d = decision(s)
        return (d is not None and not getattr(d, "stored", False)
                and d.action in ("add", "replace", "skip", "move_to"))

    for s in movable:
        s.kind = s.existing = s.action = s.suggested = s.race_decision = s.clash = None
        s.existing_all, s.replaces = [], []
        s.unresolved = s.skipped = s.past = False
        s.hit, s.hit_existing, s.hit_action = None, [], None
        cand = s.date
        used = False
        moved = False                                   # a move_to decision chose the date it is on now
        for _round in range(6):
            if cand is None:
                s.date = None
                break
            kind, there = classify(s, cand, decided=not used and explicit(s))
            if kind is None:
                s.date = cand
                break
            s.kind, s.existing_all = kind, there
            s.existing = there[0] if there else None
            hit_now = kind in ("existing_entry", "frozen") and s.hit is None
            if hit_now:
                s.hit, s.hit_existing = cand, there
            s.past = s.past or kind == "today_or_past"
            mine, own = s.sports(), s.keys()
            blocked = {d for (d, sp), es in static.items() if sp in mine and any(e.id not in gone for e in es)}
            blocked |= {d for (d, sp) in placed if sp in mine}
            blocked |= {d for k, (d, sp) in tentative.items() if k not in own and sp in mine}
            s.suggested = _free_near(cand, blocked=blocked, earliest=earliest, race_date=race_date)
            dec = None if used else decision(s)
            action = dec.action if dec is not None else None
            if dec is not None and action not in choices[kind] and getattr(dec, "stored", False):
                dec = action = None                # a stored race-day decision doesn't answer another conflict
            if dec is not None:
                if action not in choices[kind]:
                    raise bad_request(_m("ops.conflict.bad_choice", "{key}: '{action}' isn't a choice for this conflict "
                                         "({kind}: {choices})", key=s.key, action=str(action), kind=kind,
                                         choices=", ".join(choices[kind])), "body.decisions")
                used = True
                if kind == "on_race_day":
                    s.race_decision = dec
            if action is None:
                # a day on the final race day, or a day a race-day decision sent into another conflict (keeping the
                # shakeout on its Saturday where a session of yours is), is never settled by the default (D-W172)
                if kind == "on_race_day" or policy == "ask" or (used and s.race_decision is not None):
                    s.unresolved, s.date = True, cand
                    break
                occupied = kind in ("existing_entry", "frozen")
                if occupied and (policy == "add" or moved):
                    # a date chosen by a move_to that also has a session: the day goes beside it, as the choice said
                    # (never skipped or replacing there by the default of the other days)
                    action = "add"
                elif policy == "replace" and kind == "existing_entry":
                    action = "replace"
                else:
                    action = "skip"
            s.action = action
            if hit_now:
                s.hit_action = action
            if action == "move_to":
                if dec is None or not dec.date:
                    raise bad_request(_m("ops.conflict.move_needs_date", "{key}: move_to needs a date", key=s.key),
                                      "body.decisions")
                cand = parse_date(dec.date, "body.decisions")
                moved = True
                tentative.update((k, (cand, sp)) for k, sp in _legs(s))
                continue
            if action == "keep_original_day":
                cand = s.current if (shifting and kind != "on_race_day" and s.current) else s.original
                tentative.update((k, (cand, sp)) for k, sp in _legs(s))
                continue
            if action == "add":
                if kind not in ("existing_entry", "frozen"):
                    raise bad_request(_m("ops.conflict.add_needs_session", "{key}: 'add' only answers a date that "
                                         "already has a session", key=s.key), "body.decisions")
                s.date = cand                                     # beside the sessions there (D-W188)
                break
            if action == "replace":
                if kind == "frozen":
                    raise bad_request(_m("ops.conflict.frozen_replace", "{key}: a frozen day can't be replaced",
                                         key=s.key), "body.decisions")
                if kind == "existing_entry":
                    s.replaces = [e.id for e in there if not e.frozen]
                    gone.update(s.replaces)
                    s.date = cand
                    break
                action = s.action = "skip"
            if action == "drop":
                s.skipped, s.date = True, None
            else:                                                 # skip
                s.skipped = True
                s.date = s.current if shifting else None
            break
        else:
            s.unresolved = True
        if s.date is not None and not s.unresolved:           # an undecided day claims nothing
            placed.update((s.date, sp) for sp in s.sports())
        _follow(s)


def _legs(s: Slot) -> List[Tuple[str, str]]:
    """The key and sport of a slot, and of the legs that follow it."""
    return [(s.key, s.sport), *((m.key, m.sport) for m in s.mates)]


def weekday_mapping(slots: Sequence[Slot]) -> Dict[str, str]:
    votes: Dict[str, Counter] = {}
    for s in slots:
        if s.fixed or s.date is None or s.unresolved or s.immovable or s.skipped:
            continue
        votes.setdefault(s.day.weekday, Counter())[WEEKDAYS[s.date.weekday()]] += 1
    out = {}
    for wd in WEEKDAYS:
        if wd in votes:
            landing = votes[wd].most_common(1)[0][0]
            if landing != wd:
                out[wd] = landing
    return out


def _normalise_shift(delta: int) -> int:
    return ((delta + 3) % 7) - 3


def conflict_rows(slots: Sequence[Slot], choices: Dict[str, List[str]]) -> List[Dict[str, Any]]:
    rows = []
    for s in slots:
        if not s.unresolved or s.kind is None:
            continue
        rows.append({"key": s.key, "kind": s.kind, "week": s.day.week, "weekday": s.day.weekday,
                     "date": (s.date or s.original).isoformat(), "existing": s.existing,
                     "existing_ids": [e.id for e in s.existing_all],
                     "clashes_with": s.clash if s.existing is None and s.kind == "existing_entry" else None,
                     "after_decision": s.race_decision is not None,
                     "choices": choices[s.kind], "suggested_date": s.suggested.isoformat() if s.suggested else None})
    return rows


def occupied_rows(slots: Sequence[Slot], choices: Dict[str, List[str]]) -> List[Dict[str, Any]]:
    """WP10c (D-W189): the days that landed on a date which already has a session of their sport and were settled (by
    a decision or the default: add alongside, replace, skip, move), each with what settled it, so a dialog can list
    them with their choice (Add alongside pre-selected) instead of hiding them. Undecided ones are ``conflict_rows``."""
    rows = []
    for s in slots:
        if s.hit is None or s.unresolved or s.immovable:
            continue
        there = s.hit_existing                          # the sessions of the date it first landed on
        kind = "frozen" if there and all(e.frozen for e in there) else "existing_entry"
        rows.append({"key": s.key, "kind": kind, "week": s.day.week, "weekday": s.day.weekday, "date": s.hit.isoformat(),
                     "existing": there[0] if there else None, "existing_ids": [e.id for e in there],
                     "action": s.hit_action or s.action, "lands": s.date.isoformat() if s.date is not None else None,
                     "choices": choices[kind], "suggested_date": s.suggested.isoformat() if s.suggested else None})
    return rows


def conflict_error(rows: List[Dict[str, Any]], what: str, kind: str, id_: str) -> OpsError:
    if what == "plan day(s)":
        text = _m("ops.conflict.plan_days", "{count} plan day(s) have a conflict: decide each one (preview first)",
                  count=len(rows))
    elif what == "day(s)":
        text = _m("ops.conflict.days", "{count} day(s) have a conflict: decide each one (preview first)", count=len(rows))
    else:
        text = f"{len(rows)} {what} have a conflict: decide each one (preview first)"
    return OpsError(422, text,
                    [issue("error", kind, id_, "decisions", _m("ops.conflict.row", "{key} ({date}): {kind}", key=r["key"],
                                                              date=r["date"], kind=r["kind"])) for r in rows],
                    {"conflicts": [{k: v for k, v in r.items() if k != "existing"} for r in rows]})


def _name_of(engine: Engine, entry: M.CalendarEntry) -> Optional[str]:
    try:
        return engine.resolve_day(entry).name
    except EngineError:
        return None


def race_overrides(slots: Sequence[Slot], keep: Optional[Sequence[M.InstanceOverride]] = None) -> List[M.InstanceOverride]:
    """The race-day decisions to store with an instance (D-W10, D-W47): the existing ones, plus the decisions that
    settled a day landing on the final race day in this pass."""
    out: Dict[str, M.InstanceOverride] = {o.day: o for o in (keep or [])}
    for s in slots:
        d = s.race_decision
        if d is not None and d.action in RACE_DECISIONS:
            out[s.day.id] = M.InstanceOverride(day=s.day.id, action=d.action,
                                               date=d.date if d.action == "move_to" else None)
    return list(out.values())


def apply_layout(ws: M.Workspace, plan: M.Plan, *, anchor_date: dt.date, anchor: Optional[str], day_shift: int,
                 decisions: Sequence[Any], policy: str, today: dt.date) -> Tuple[List[Slot], Dict[str, Any]]:
    """Lay a plan out on the calendar for an anchor date and day shift, and settle the conflicts the explicit
    ``decisions`` / ``policy`` settle (shared by the preview and the apply). Returns the slots and ``info``: the
    whole-plan shift of a race anchor, the note, the final race date and the race decisions to store."""
    anchor = anchor or plan.anchor
    try:
        placed = P.layout(plan, anchor_date, anchor, day_shift, ws.settings.week_starts, None)
    except P.PlanApplyError as e:
        raise bad_request(messages.text_of(e), "body.anchor" if "anchor" in str(e) or "final race" in str(e) else "body.day_shift",
                          "plan", plan.id) from None
    final = P.final_race(plan)
    race_date = next((p.date for p in placed if p.fixed), None)
    anchor_shift, note = 0, None
    if anchor == "race" and final is not None:
        anchor_shift = _normalise_shift(anchor_date.weekday() - P.weekday_index(final.weekday))
        if anchor_shift:
            note = (f"shifted {anchor_shift:+d} day{'s' if abs(anchor_shift) > 1 else ''}: the plan's final race is on "
                    f"{final.weekday}, your race is {WEEKDAYS[anchor_date.weekday()]}")
    elif anchor == "start":
        w1 = P.week1_monday(plan, anchor_date, "start", ws.settings.week_starts)
        note = f"week 1 starts on {w1:%a} {w1.isoformat()}"
    slots = [Slot(day=p.day, key=slot_key(p.day), original=p.original_date, date=p.date,
                  sport=P.day_sport(plan, p.day), race=p.race, fixed=p.fixed) for p in placed]
    static = static_map(ws.calendar)
    resolve_slots(slots, static=static, today=today, shifting=False, decisions=decision_map(decisions, plan),
                  policy=policy, race_date=race_date, choices=CONFLICT_CHOICES)
    return slots, {"anchor_shift_days": anchor_shift, "note": note, "race_date": race_date, "anchor": anchor,
                   "static": static, "week1_monday": P.week1_monday(plan, anchor_date, anchor, ws.settings.week_starts)}


def preview_apply(ws: M.Workspace, plan: M.Plan, *, anchor_date: dt.date, anchor: Optional[str], day_shift: int,
                  today: dt.date, on_conflict: str = "ask", decisions: Sequence[Any] = ()) -> Dict[str, Any]:
    """``POST /api/plans/{id}/preview-apply``: where every plan day would land, the weekday mapping and the conflicts
    still open. ``on_conflict`` and ``decisions`` (WP10, additive; default ``ask`` and none) are those the apply would
    get, so the apply dialog shows their result before anything is written: a skipped day is left out (``skipped``), a
    replaced entry is named on the day that replaces it (``replaces``), and a decision that runs into another conflict
    (keeping the shakeout on its Saturday where Friday's run now is) shows that conflict instead (D-W172)."""
    slots, info = apply_layout(ws, plan, anchor_date=anchor_date, anchor=anchor, day_shift=day_shift,
                               decisions=decisions, policy=on_conflict, today=today)
    engine = Engine(ws)
    entries = []
    for s in slots:
        if s.date is None:
            continue
        e = P.entry_from_day(plan, P.PlacedDay(day=s.day, original_date=s.original, date=s.date), "", "")
        entries.append({"entry": e, "plan_weekday": s.day.weekday,
                        "shifted": bool(day_shift) and not s.fixed and s.date != s.original,
                        "race": s.race, "fixed": s.fixed, "name": _name_of(engine, e),
                        "replaces": s.replaces[0] if s.replaces else None, "replaces_all": list(s.replaces),
                        "alongside": [x.id for x in s.existing_all] if s.action == "add" else []})
    moved_out = lambda s: s.past and s.action == "move_to" and s.date is not None
    return {"entries": entries, "weekday_mapping": weekday_mapping(slots), "anchor_shift_days": info["anchor_shift_days"],
            "note": info["note"], "conflicts": conflict_rows(slots, CONFLICT_CHOICES),
            "occupied": occupied_rows(slots, CONFLICT_CHOICES),
            "future_days_move": sum(1 for s in slots if s.date is not None and (not s.past or moved_out(s))),
            "past_days_unchanged": sum(1 for s in slots if s.past and not moved_out(s)),
            "skipped": [s.key for s in slots if s.skipped or (s.date is None and not s.unresolved)],
            "week1_monday": info["week1_monday"].isoformat(),
            "replaced": sum(len(s.replaces) for s in slots),
            "added_alongside": sum(1 for s in slots if s.action == "add" and s.date is not None)}


def apply_plan(ws: M.Workspace, plan: M.Plan, *, anchor_date: dt.date, anchor: Optional[str], day_shift: int,
               on_conflict: str, decisions: Sequence[Any], today: dt.date,
               rng: random.Random) -> Tuple[List[Patch], Dict[str, Any]]:
    """``POST /api/plans/{id}/apply``: the instance and its calendar entries as one change. Conflicts: the explicit
    ``decisions`` first, else ``on_conflict`` (``skip``: leave the plan's day out; ``replace``: replace an existing
    entry, other conflicts are skipped; ``ask``: refuse with 422 while any conflict is undecided). A day on the final
    race day always needs a decision, which is stored with the instance so a later shift re-applies it (D-W10). A draft
    plan, or one with a day that lacks its sport's mandatory fields, is refused (422, D-W93, D-W95)."""
    if plan.draft:
        raise bad_request(_m("ops.plan_draft_apply", "the plan '{name}' is a draft: complete it before applying it",
                             name=plan.name or plan.id), "draft", "plan", plan.id)
    missing = mandatory_issues(plan, units_of(ws), ws.workouts)
    if missing:
        raise OpsError(422, _incomplete(plan, missing), missing)
    slots, info = apply_layout(ws, plan, anchor_date=anchor_date, anchor=anchor, day_shift=day_shift,
                               decisions=decisions, policy=on_conflict, today=today)
    rows = conflict_rows(slots, CONFLICT_CHOICES)
    if rows:
        raise conflict_error(rows, "plan day(s)", "plan", plan.id)
    inst_id = random_id("pi_", [i.id for i in ws.plan_instances], rng)
    inst = M.PlanInstance(id=inst_id, plan=plan.id, anchor_date=anchor_date.isoformat(), anchor=info["anchor"],
                          day_shift=int(day_shift), applied=today.isoformat(), overrides=race_overrides(slots) or None,
                          day_hashes=P.plan_day_hashes(plan) or None)
    patches: List[Patch] = [Patch(("plan_instances", inst_id), None, M.to_dict(inst))]
    used = {e.id for e in ws.calendar}
    entries: List[M.CalendarEntry] = []
    skipped: List[str] = []
    for s in slots:
        if s.date is None or s.skipped:
            skipped.append(s.key)
            continue
        for rid in s.replaces:
            patches.append(Patch(("calendar", rid), None, None))
        cid = random_id("c_", used, rng)
        used.add(cid)
        e = P.entry_from_day(plan, P.PlacedDay(day=s.day, original_date=s.original, date=s.date), inst_id, cid)
        entries.append(e)
        patches.append(Patch(("calendar", cid), None, M.to_dict(e)))
    return patches, {"instance": inst, "entries": entries, "skipped": skipped}


# ----------------------------------------------------------------------------- applied plans (instances)
def instance_entries(ws: M.Workspace, inst: M.PlanInstance) -> List[M.CalendarEntry]:
    return sorted((e for e in ws.calendar if e.from_plan is not None and e.from_plan.instance == inst.id),
                  key=lambda e: (e.date, e.id))


def instance_plan(ws: M.Workspace, inst: M.PlanInstance) -> M.Plan:
    """An applied plan as its own sessions describe it (D-W179): one plan day per session of the instance, at the plan
    week and weekday it was applied from (``from_plan``), never the library plan's current days, so editing the plan
    after applying it changes nothing for a shift or a move of the applied one (the plan's edits reach the calendar
    only through "Update from plan", ``plan_update``, which also moves ``from_plan`` to the plan's new positions). A race-anchored instance's final race is the session on its anchor date (the
    final race never moves with a day shift, and a move moves the anchor with it); else the library plan's final race
    day when one of the sessions comes from it (the race session was moved by hand); else, when the race session is
    gone, the library plan's final race day placed where the plan has it (it anchors the others but moves nothing)."""
    entries = instance_entries(ws, inst)
    lib = next((p for p in ws.plans if p.id == inst.plan), None)
    days: List[M.PlanDay] = []
    seen: PySet[str] = set()
    for e in entries:
        fp = e.from_plan
        if fp.day in seen:
            continue
        seen.add(fp.day)
        days.append(M.PlanDay(id=fp.day, week=int(fp.week), weekday=fp.weekday, slot=e.slot, sport=e.sport,
                              workout=e.workout, km=e.km, duration=e.duration, multi=copy.deepcopy(e.multi)))
    final_id: Optional[str] = None
    if inst.anchor == "race":
        try:
            lf = P.final_race(lib) if lib is not None else None
        except P.PlanApplyError:
            lf = None
        at = sorted((e for e in entries if e.date == inst.anchor_date), key=session_key)
        if at:
            # a double on the race day (WP10c): the session made from the plan's final race when it is there, else the
            # first of the day (the others are days the plan itself puts beside the race: they don't conflict with it)
            mine = [e for e in at if lf is not None and e.from_plan.day == lf.id]
            final_id = (mine or at)[0].from_plan.day
        else:
            if lf is not None:
                final_id = lf.id
                if lf.id not in seen:
                    days.append(M.PlanDay(id=lf.id, week=lf.week, weekday=lf.weekday, sport=lf.sport, workout=lf.workout,
                                          km=lf.km, duration=lf.duration))
    for d in days:
        if d.id == final_id:
            d.race = "final"
    sport = lib.sport if lib is not None else (days[0].sport if days else "")
    return M.Plan(id=inst.plan, name=lib.name if lib is not None else inst.plan, sport=sport or "",
                  weeks=max((d.week for d in days), default=1), anchor=inst.anchor, days=days)


def instance_row(ws: M.Workspace, inst: M.PlanInstance, today: dt.date) -> Dict[str, Any]:
    lib = next((p for p in ws.plans if p.id == inst.plan), None)
    entries = instance_entries(ws, inst)
    final_date: Optional[str] = None
    plan = instance_plan(ws, inst)
    if plan.days:
        try:
            placed = P.layout(plan, dt.date.fromisoformat(inst.anchor_date), inst.anchor, inst.day_shift,
                              ws.settings.week_starts, inst.overrides)
            fixed = next((p for p in placed if p.fixed), None)
            final_date = fixed.date.isoformat() if fixed is not None and fixed.date else None
        except (P.PlanApplyError, ValueError):
            final_date = None
    return {"instance": inst, "plan_name": lib.name if lib else inst.plan, "entries": len(entries),
            "future_entries": sum(1 for e in entries if not e.frozen and dt.date.fromisoformat(e.date) >= today),
            "first_date": entries[0].date if entries else None, "final_race_date": final_date,
            "plan_changed": plan_changed(ws, inst, today)}


def _rebased(overrides: Optional[Sequence[M.InstanceOverride]], move_days: Optional[int]) -> List[M.InstanceOverride]:
    """The stored race-day decisions after the whole plan moved by ``move_days``: a ``move_to`` date is absolute, and the
    final race moves with the plan, so it moves by the same number of days (D-W82). Keep-original-day and drop are
    relative to the plan and need nothing. A day shift (race fixed) leaves every decision as it is."""
    out: List[M.InstanceOverride] = []
    for o in overrides or []:
        if move_days and o.action == "move_to" and o.date:
            try:
                o = dataclasses.replace(o, date=(dt.date.fromisoformat(o.date) + dt.timedelta(days=int(move_days))).isoformat())
            except ValueError:
                pass                              # a malformed date stays as it is (validation reports it)
        out.append(o)
    return out


def shift_instance(ws: M.Workspace, inst: M.PlanInstance, *, move_days: Optional[int], day_shift: Optional[int],
                   decisions: Sequence[Any], today: dt.date, execute: bool,
                   on_conflict: str = "ask") -> Tuple[List[Patch], Dict[str, Any]]:
    """Preview or execute moving (``move_days``: the whole plan incl. the final race) or day-shifting (``day_shift``,
    -3..+3: everything but the final race, tune-up races too) an applied plan. Future, unfrozen days only: today, past
    days and frozen entries stay (counted in ``past_days_unchanged``). Recomputed from the instance's own layout (its
    sessions' plan weeks and weekdays, anchor and stored decisions, D-W179; never the library plan as edited since,
    nor the already shifted dates), re-applying the stored race-day decisions (D-W47)."""
    if (move_days is None) == (day_shift is None):
        raise bad_request(_m("ops.move_or_shift", "send either move_days or day_shift"), "body")
    if inst.removed:
        msg = _m("ops.instance_removed", "this applied plan was removed from the calendar on {date}: only its past days "
                 "are left", date=inst.removed)
        raise OpsError(409, msg, [issue("error", "instance", inst.id, None, msg)])
    plan = instance_plan(ws, inst)
    anchor_date = dt.date.fromisoformat(inst.anchor_date)
    new_shift = inst.day_shift
    if move_days is not None:
        if inst.anchor == "start":
            if move_days % 7:
                raise bad_request(_m("ops.whole_weeks", "a start-anchored plan moves by whole weeks"), "body.move_days")
            anchor_date = P.week1_monday(plan, anchor_date, "start", ws.settings.week_starts)
        anchor_date += dt.timedelta(days=int(move_days))
    else:
        new_shift = int(day_shift)
    try:
        placed = P.layout(plan, anchor_date, inst.anchor, new_shift, ws.settings.week_starts, None)
    except P.PlanApplyError as e:
        raise bad_request(messages.text_of(e), "body", "instance", inst.id) from None
    race_date = next((p.date for p in placed if p.fixed), None)
    # where each day is now according to the plan (current anchor, shift and stored decisions): a day moved by hand
    # keeps its own offset from that date when the plan moves (D-W71)
    try:
        planned_now = {q.day.id: q.date for q in P.layout(plan, dt.date.fromisoformat(inst.anchor_date), inst.anchor,
                                                           inst.day_shift, ws.settings.week_starts, inst.overrides)}
    except P.PlanApplyError:
        planned_now = {}
    by_day = {e.from_plan.day: e for e in instance_entries(ws, inst)}
    slots: List[Slot] = []
    matched: PySet[str] = set()
    for p in placed:
        e = by_day.get(p.day.id)
        if e is None:
            continue
        matched.add(e.id)
        cur = dt.date.fromisoformat(e.date)
        immovable = e.frozen or cur <= today
        was = planned_now.get(p.day.id)
        offset = (cur - was).days if was is not None else 0
        target = p.date + dt.timedelta(days=offset) if p.date is not None else None
        slots.append(Slot(day=p.day, key=slot_key(p.day), original=p.original_date + dt.timedelta(days=offset),
                          date=cur if immovable else target, sport=e.sport, offset=offset, race=p.race, fixed=p.fixed,
                          entry=e, current=cur, immovable=immovable))
    mine = {s.entry.id for s in slots}
    static = static_map([e for e in ws.calendar if e.id not in mine] + [s.entry for s in slots if s.immovable])
    stored = _rebased(inst.overrides, move_days)
    merged = stored_decisions(stored)
    merged.update(decision_map(decisions, plan))
    movable = [s for s in slots if not s.immovable]
    resolve_slots(movable, static=static, today=today, shifting=True, decisions=merged, policy=on_conflict,
                  race_date=race_date, choices=SHIFT_CHOICES)
    rows = conflict_rows(slots, SHIFT_CHOICES)
    engine = Engine(ws)
    moves, patches, updated, deleted = [], [], [], []
    for s in movable:
        e = s.entry
        if s.action == "drop" and s.date is None:
            deleted.append(e.id)
            patches.append(Patch(("calendar", e.id), None, None))
            continue
        if s.date is None:
            continue
        moved = copy.deepcopy(e)
        moved.date = s.date.isoformat()
        changed = s.date != s.current
        if changed or s.unresolved or s.offset:
            moves.append({"entry": moved, "plan_weekday": s.day.weekday, "shifted": changed, "race": s.race,
                          "fixed": s.fixed, "name": _name_of(engine, moved), "own_offset": s.offset})
        if s.unresolved:
            continue
        for rid in s.replaces:
            patches.append(Patch(("calendar", rid), None, None))
            deleted.append(rid)
        if changed:
            patches.append(Patch(("calendar", e.id), None, entry_dict(moved)))
            updated.append(e.id)
    n_move = len(updated) + sum(1 for s in movable if s.action == "drop" and s.date is None)
    unmatched = len(instance_entries(ws, inst)) - len(matched)
    out = {"moves": moves, "weekday_mapping": weekday_mapping(slots), "conflicts": rows, "future_days_move": n_move,
           "occupied": occupied_rows(movable, SHIFT_CHOICES),
           "past_days_unchanged": sum(1 for s in slots if s.immovable) + unmatched +
           sum(1 for s in movable if s.past or (s.skipped and s.action in ("keep_original_day", "drop", "skip")))}
    if not execute:
        return [], out
    if rows:
        raise conflict_error(rows, "day(s)", "instance", inst.id)
    new_inst = dataclasses.replace(inst, anchor_date=anchor_date.isoformat(), day_shift=new_shift,
                                   overrides=race_overrides(movable, stored) or None)
    if M.to_dict(new_inst) != M.to_dict(inst):
        patches.append(Patch(("plan_instances", inst.id), None, M.to_dict(new_inst)))
    return patches, {"created": [], "updated": updated, "deleted": deleted, "refused": []}


def remove_instance(ws: M.Workspace, inst: M.PlanInstance, today: dt.date) -> Tuple[List[Patch], Dict[str, Any]]:
    """``DELETE /api/calendar/instances/{id}``: the unfrozen days from today on go (today's day is not history yet: the
    freeze pass only freezes days strictly before today, so a plan applied starting today is removed completely and
    leaves no instance behind, D-W81). When past or frozen days remain, the instance stays as their history, marked
    ``removed`` with today's date (D-W68: it can't be shifted any more, and its plan can then be archived, not
    deleted); otherwise the instance record goes too. Removing an instance that was already removed changes nothing.
    (Shifting keeps its own rule: only days after today move, D-W47.)"""
    entries = instance_entries(ws, inst)
    gone = [e for e in entries if not e.frozen and dt.date.fromisoformat(e.date) >= today]
    keep = len(entries) - len(gone)
    patches = [Patch(("calendar", e.id), None, None) for e in gone]
    refused = []
    if keep:
        refused.append(issue("warning", "instance", inst.id, None,
                             _m("ops.history_days_stay", "{count} past or frozen day(s) stay on the calendar as history",
                                count=keep)))
        if not inst.removed:
            patches.append(Patch(("plan_instances", inst.id), None,
                                 M.to_dict(dataclasses.replace(inst, removed=today.isoformat()))))
    else:
        patches.append(Patch(("plan_instances", inst.id), None, None))
    return patches, {"created": [], "updated": [], "deleted": [e.id for e in gone], "refused": refused}


# ----------------------------------------------------------------------------- update an applied plan from its plan
#: The session fields an update from the plan compares and shows (before / after), D-W185.
UPDATE_FIELDS = ("workout", "km", "overrides", "removed", "added", "local_blocks", "strength", "note", "halfway",
                 "week", "phase", "sport", "slot", "week_note", "duration", "multi")
UPDATE_CHANGES = ("changed", "moved", "added", "removed")


def _field_diff(before: Dict[str, Any], after: Dict[str, Any]) -> Dict[str, List[Any]]:
    before, after = ({**x, "multi": MS.in_plan(x.get("multi"), x.get("from_plan"))} for x in (before, after))
    b, a = P._canon({k: before.get(k) for k in UPDATE_FIELDS}), P._canon({k: after.get(k) for k in UPDATE_FIELDS})
    return {k: [before.get(k), after.get(k)] for k in UPDATE_FIELDS if b.get(k) != a.get(k)}


def _with_plan_content(e: M.CalendarEntry, plan: M.Plan, day: M.PlanDay) -> M.CalendarEntry:
    """The session ``e`` with what its plan day holds now (``FINGERPRINT_FIELDS``); id, date, Garmin link and the
    rest stay. Steps taken from Garmin (``custom_steps``) go: the plan's version is a plain session."""
    content = P.day_content(plan, day)
    d = M.to_dict(e)
    for k in P.FINGERPRINT_FIELDS:
        d[k] = content.get(k)
    out = M.item_from_dict("calendar", d)
    if out.multi is not None and out.from_plan is not None:
        out.multi = MS.applied(out.multi, out.from_plan.instance)
    return out


@dataclass
class _Together:
    """Sessions and plan days of one multisport session in an update from the plan: the whole takes the plan's version, or
    none of it does (sports/multisport.md#data)."""
    edited: bool                       # one of them was edited (or deleted) on the calendar since
    taking: bool                       # the whole takes the plan's version


def _whole_updates(lib: M.Plan, by_day: Mapping[str, M.CalendarEntry], base: Optional[Mapping[str, str]],
                   theirs: Mapping[str, str], take: PySet[str], today: dt.date) -> Dict[str, _Together]:
    """Per plan day that is a leg in the plan or on the calendar, and whose multisport session the plan changed (a leg
    changed, new or gone): what the whole does. A day that isn't in it is updated by itself."""
    groups: List[PySet[str]] = []
    for legs in [*([d.id for d in x] for x in MS.legs_by_id(lib.days).values()),
                 *([e.from_plan.day for e in x] for x in MS.legs_by_id(by_day.values()).values())]:
        joined = set(legs).union(*(g for g in groups if g & set(legs)))
        groups = [g for g in groups if not g & joined] + [joined]
    out: Dict[str, _Together] = {}
    for group in groups:
        there = {k: by_day[k] for k in group if k in by_day}
        if len(group) < 2 or any(e.frozen or e.date <= today.isoformat() for e in there.values()):
            continue
        mine = {k: P.content_hash(M.to_dict(e)) for k, e in there.items()}
        if base is None:
            edited = changed = any(theirs.get(k) != h for k, h in mine.items())
        else:
            edited = any(k in base and (k not in mine or mine[k] != base[k]) for k in group)
            changed = any(theirs.get(k) != base.get(k) for k in group if k in mine or k not in base)
        if changed:
            out.update((k, _Together(edited, not edited or bool(group & take))) for k in group)
    return out


def plan_update(ws: M.Workspace, inst: M.PlanInstance, *, today: dt.date, take_plan: Sequence[str] = (),
                decisions: Sequence[Any] = (), on_conflict: str = "ask", execute: bool = False, names: bool = True,
                rng: Optional[random.Random] = None) -> Tuple[List[Patch], Dict[str, Any]]:
    """Preview or execute "Update from plan" (D-W185): the library plan as it is now laid out with the applied plan's
    own anchor, anchor date, day shift and stored race-day decisions, compared with its **future, unfrozen** sessions
    (after today, the shift rule). Past, today's and frozen sessions never change: counted, not listed.

    Per plan day, against the fingerprints stored when the plan was applied or last updated (``day_hashes``):
    - the plan changed the day and the session is as it was made -> ``changed`` (the session takes the plan's version);
    - the plan changed the day and the session was edited on the calendar since -> ``edited``: kept unless its key is in
      ``take_plan`` ("take the plan's");
    - the plan didn't change the day -> the session keeps whatever it holds (a calendar edit is not a plan change);
    - the day lands on another date (weeks inserted or deleted, weekday changed, final race moved) -> ``moved``; a day
      moved by hand keeps its own offset (D-W71);
    - a plan day that wasn't in the plan then -> ``added`` (a new session; a day dated today or before isn't added);
    - a plan day that was in the plan then and is gone -> ``removed`` (an edited session is kept unless taken).
    A plan day that was in the plan with no session (skipped when applied, or deleted on the calendar) stays off.
    Without ``day_hashes`` (applied before D-W185, D-W186) nothing is known about what the plan was: a session that
    differs from its plan day is ``edited`` with ``base_unknown`` (kept by default), a session whose plan day is gone is
    a ``removed`` + ``base_unknown`` row (kept by default), and plan days without a session are never added; the dates
    still follow the plan. Conflicts (a new or moved day on a taken date or on the final race day, a moved day onto
    today or before) are decided as for a shift; ``on_conflict`` is the default for the rest (``ask`` refuses)."""
    if inst.removed:
        msg = _m("ops.instance_removed", "this applied plan was removed from the calendar on {date}: only its past days "
                 "are left", date=inst.removed)
        raise OpsError(409, msg, [issue("error", "instance", inst.id, None, msg)])
    lib = next((p for p in ws.plans if p.id == inst.plan), None)
    if lib is None:
        raise not_found("plan", inst.plan)
    base = inst.day_hashes
    theirs = P.plan_day_hashes(lib)
    lib_days = {d.id: d for d in lib.days}
    take = set(take_plan or ())
    anchor_date = dt.date.fromisoformat(inst.anchor_date)
    try:
        placed = P.layout(lib, anchor_date, inst.anchor, inst.day_shift, ws.settings.week_starts, None)
    except P.PlanApplyError as e:
        msg = (_m("ops.update.layout", "the plan can't be laid out the way this applied plan is anchored: {reason}",
                  reason=messages.text_of(e)) if inst.anchor != "race" or P.final_race(lib) is not None else
               _m("ops.update.no_final_race", "this applied plan is anchored on its final race, and the plan has no final "
                  "race any more: mark one in the plan to update the calendar from it"))
        raise OpsError(422, msg, [issue("error", "instance", inst.id, "anchor", msg)]) from None
    race_date = next((p.date for p in placed if p.fixed), None)
    try:
        planned_now = {q.day.id: q.date for q in P.layout(instance_plan(ws, inst), anchor_date, inst.anchor,
                                                           inst.day_shift, ws.settings.week_starts, inst.overrides)}
    except P.PlanApplyError:
        planned_now = {}
    entries = instance_entries(ws, inst)
    by_day: Dict[str, M.CalendarEntry] = {}
    for e in entries:
        by_day.setdefault(e.from_plan.day, e)
    whole = _whole_updates(lib, by_day, base, theirs, take, today)
    engine = Engine(ws) if names else None
    slots: List[Slot] = []
    meta: Dict[str, Dict[str, Any]] = {}            # slot key -> what the content does
    past = differ = not_added = 0
    left: List[Slot] = []                           # new legs that aren't added
    for p in placed:
        did = p.day.id
        e = by_day.get(did)
        if e is None:
            if base is None or did in base or p.date is None:
                continue                            # skipped when applied, deleted on the calendar, or not known
            if p.date <= today:
                not_added += 1
                continue
            slots.append(Slot(day=p.day, key=did, original=p.original_date, date=p.date, sport=P.day_sport(lib, p.day),
                              race=p.race, fixed=p.fixed))
            meta[did] = {"change": "added", "content": None, "base_unknown": False}
            if did in whole and not whole[did].taking:      # a new leg of a session that keeps what it holds
                left.append(slots.pop())
            continue
        cur = dt.date.fromisoformat(e.date)
        immovable = e.frozen or cur <= today
        was = planned_now.get(did)
        offset = (cur - was).days if was is not None else 0
        target = p.date + dt.timedelta(days=offset)
        mine, th = P.content_hash(M.to_dict(e)), theirs[did]
        b = base.get(did) if base is not None else None
        content: Optional[str] = None
        if mine != th:
            if b is None:
                content = "edited"
            elif th != b:
                content = "changed" if mine == b else "edited"
        if did in whole and mine != th:
            content = "edited" if whole[did].edited else "changed"
        if immovable:
            past += 1
            differ += 1 if (content is not None and b is not None) or target != cur else 0
        slots.append(Slot(day=p.day, key=did, original=p.original_date + dt.timedelta(days=offset),
                          date=cur if immovable else target, sport=e.sport, offset=offset, race=p.race, fixed=p.fixed,
                          entry=e, current=cur, immovable=immovable))
        if not (did in whole and whole[did].taking):
            slots[-1].group = e.multi.id if e.multi is not None else ""
        meta[did] = {"change": None, "content": content, "base_unknown": content == "edited" and b is None}
    for legs in MS.legs_by_id(e for k, e in by_day.items() if not (k in whole and whole[k].taking)).values():
        kept = [s for s in slots if s.entry is not None and any(s.entry is e for e in legs)]
        if len({s.date for s in kept}) > 1:         # the plan has them on several days now, and they stay joined
            for s in kept:
                s.date = s.original = s.current
    removed: List[Tuple[M.CalendarEntry, bool, bool, bool]] = []     # (session, edited, base unknown, taken)
    for did, e in by_day.items():
        if did in lib_days or (base is not None and did not in base):
            continue                                # still in the plan, or not from a plan version we know: left alone
        cur = dt.date.fromisoformat(e.date)
        if e.frozen or cur <= today:
            past += 1
            differ += 1
            continue
        b = base.get(did) if base is not None else None
        edited = b is None or P.content_hash(M.to_dict(e)) != b
        taking = (not edited) or did in take
        if did in whole:
            edited, taking = whole[did].edited, whole[did].taking
        removed.append((e, edited, b is None, taking))
    movable = [s for s in slots if not s.immovable]
    leaving = {s.entry.id for s in movable if s.entry is not None} | {e.id for e, _, _, gone in removed if gone}
    static = static_map(e for e in ws.calendar if e.id not in leaving)
    stored = [o for o in (inst.overrides or []) if o.day in lib_days]
    merged = stored_decisions(stored)
    merged.update(decision_map(decisions, lib))
    resolve_slots(movable, static=static, today=today, shifting=True, decisions=merged, policy=on_conflict,
                  race_date=race_date, choices=SHIFT_CHOICES)
    conflicts = conflict_rows(movable, SHIFT_CHOICES)

    rows: List[Dict[str, Any]] = []
    patches: List[Patch] = []
    created: List[str] = []
    updated: List[str] = []
    deleted: List[str] = []
    used = {e.id for e in ws.calendar}
    name = (lambda x: _name_of(engine, x)) if engine is not None else (lambda x: None)
    for s in movable:
        m = meta[s.key]
        e = s.entry
        unresolved = s.unresolved
        lands = s.date if (s.date is not None) else None
        if e is None:                                              # a new plan day
            new = P.entry_from_day(lib, P.PlacedDay(day=s.day, original_date=s.original, date=lands or s.original),
                                   inst.id, "")
            rows.append(_update_row(s, "added", s.key in whole and whole[s.key].edited, False, True, None,
                                    new if lands else None, unresolved, name, {}))
            if lands is not None and not s.skipped and not unresolved:
                cid = random_id("c_", used, rng)
                used.add(cid)
                new.id = cid
                for rid in s.replaces:
                    patches.append(Patch(("calendar", rid), None, None))
                    deleted.append(rid)
                patches.append(Patch(("calendar", cid), None, M.to_dict(new)))
                created.append(cid)
            continue
        content = m["content"]
        taking = content == "changed" or (content == "edited" and s.key in take)
        if s.key in whole:
            taking = whole[s.key].taking
        new = _with_plan_content(e, lib, s.day) if taking else copy.deepcopy(e)
        new.from_plan = dataclasses.replace(e.from_plan, week=int(s.day.week), weekday=s.day.weekday)
        dropped = s.date is None and s.action == "drop"
        if lands is not None:
            new.date = lands.isoformat()
        moved = lands is not None and lands != s.current
        if content is not None or moved or dropped or unresolved:
            change = "removed" if dropped else ("changed" if content is not None else "moved")
            shown = new                                 # what the row shows "from the plan": the plan's version
            if content is not None and not taking:
                shown = _with_plan_content(e, lib, s.day)
                shown.date = new.date
            rows.append(_update_row(s, change, content == "edited", m["base_unknown"], taking, e,
                                    None if dropped else shown, unresolved, name,
                                    _field_diff(M.to_dict(e), M.to_dict(_with_plan_content(e, lib, s.day)))
                                    if content is not None else {}))
        if unresolved:
            continue
        if dropped:
            patches.append(Patch(("calendar", e.id), None, None))
            deleted.append(e.id)
            continue
        for rid in s.replaces:
            patches.append(Patch(("calendar", rid), None, None))
            deleted.append(rid)
        if M.to_dict(new) != M.to_dict(e):
            patches.append(Patch(("calendar", e.id), None, M.to_dict(new)))
            updated.append(e.id)
    for e, edited, unknown, gone in removed:
        rows.append({"key": e.from_plan.day, "entry_id": e.id, "change": "removed", "edited": edited,
                     "base_unknown": unknown, "take": gone, "week": None, "weekday": None,
                     "week_before": e.from_plan.week, "weekday_before": e.from_plan.weekday, "date_before": e.date,
                     "date_after": None, "name_before": name(e), "name_after": None, "workout_before": e.workout,
                     "workout_after": None, "km_before": e.km, "km_after": None, "duration_before": e.duration,
                     "duration_after": None, "fields": {}, "race": None,
                     "conflict": False, "own_offset": 0, "skipped": False})
        if gone:
            patches.append(Patch(("calendar", e.id), None, None))
            deleted.append(e.id)
    for s in left:
        new = P.entry_from_day(lib, P.PlacedDay(day=s.day, original_date=s.original, date=s.date), inst.id, "")
        rows.append(_update_row(s, "added", True, False, False, None, new, False, name, {}))
    rows.sort(key=lambda r: (r["date_after"] or r["date_before"] or "", r["key"]))
    counts = {c: sum(1 for r in rows if r["change"] == c and not r["edited"]) for c in UPDATE_CHANGES}
    counts["edited"] = sum(1 for r in rows if r["edited"])
    error = None
    if lib.draft:
        error = _m("ops.plan_draft_update", "the plan '{name}' is a draft: complete it before updating the calendar "
                   "from it", name=lib.name or lib.id)
    else:
        missing = mandatory_issues(lib, units_of(ws), ws.workouts)
        if missing:
            error = _incomplete(lib, missing)
    out = {"instance": inst.id, "plan": lib.id, "plan_name": lib.name or lib.id, "rows": rows, "counts": counts,
           "conflicts": conflicts, "occupied": occupied_rows(movable, SHIFT_CHOICES), "plan_changed": any(not r["base_unknown"] for r in rows),
           "up_to_date": not rows, "past_days_unchanged": past, "past_days_differ": differ,
           "past_days_not_added": not_added, **messages.field("error", error)}
    if not execute:
        return [], out
    if error:
        raise OpsError(422, error, [issue("error", "plan", lib.id, "draft" if lib.draft else "days", error)])
    if conflicts:
        raise conflict_error(conflicts, "day(s)", "instance", inst.id)
    new_inst = dataclasses.replace(inst, day_hashes=theirs or None, overrides=race_overrides(movable, stored) or None)
    if M.to_dict(new_inst) != M.to_dict(inst):
        patches.append(Patch(("plan_instances", inst.id), None, M.to_dict(new_inst)))
    if any(w.taking for w in whole.values()):                  # a leg deleted on the calendar stays off
        after = _calendar_after(ws, patches)
        ids = {e.multi.id for e in after.values() if e.multi is not None and e.from_plan is not None
               and e.from_plan.instance == inst.id}
        for e in MS.renumber_broken(after.values(), ids):
            patches.append(Patch(("calendar", e.id), None, M.to_dict(e)))
    return patches, {"created": created, "updated": updated, "deleted": deleted, "refused": []}


def _update_row(s: Slot, change: str, edited: bool, unknown: bool, take: bool, before: Optional[M.CalendarEntry],
                after: Optional[M.CalendarEntry], unresolved: bool, name: Callable[[Any], Optional[str]],
                fields: Dict[str, List[Any]]) -> Dict[str, Any]:
    fp = before.from_plan if before is not None else None
    return {"key": s.key, "entry_id": before.id if before is not None else None, "change": change, "edited": edited,
            "base_unknown": unknown, "take": take, "week": int(s.day.week), "weekday": s.day.weekday,
            "week_before": fp.week if fp else None, "weekday_before": fp.weekday if fp else None,
            "date_before": before.date if before is not None else None,
            "date_after": after.date if after is not None else None,
            "name_before": name(before) if before is not None else None,
            "name_after": name(after) if after is not None else None,
            "workout_before": before.workout if before is not None else None,
            "workout_after": after.workout if after is not None else None,
            "km_before": before.km if before is not None else None, "km_after": after.km if after is not None else None,
            "duration_before": before.duration if before is not None else None,
            "duration_after": after.duration if after is not None else None,
            "fields": fields, "race": s.race, "conflict": unresolved, "own_offset": s.offset,
            "skipped": bool(s.skipped) and change == "added"}


def plan_changed(ws: M.Workspace, inst: M.PlanInstance, today: dt.date) -> bool:
    """``InstanceRow.plan_changed``: the plan has changes that aren't on this applied plan's future days (D-W185). A
    difference nothing can say came from the plan (no fingerprints yet, D-W186) doesn't count."""
    if inst.removed:
        return False
    try:
        _, out = plan_update(ws, inst, today=today, names=False)
    except (OpsError, P.PlanApplyError, ValueError):
        return False
    return bool(out["plan_changed"])


def with_instance_baselines(ws: M.Workspace, patches: Sequence[Patch]) -> List[Patch]:
    """D-W186: a plan written while one of its applied plans has no fingerprints yet (applied before D-W185) gives that
    instance the fingerprints of the plan as it was just before this write, in the same change: from then on "Update
    from plan" knows which plan days this write changed. Sessions are never touched. An instance the change already
    writes is left to it."""
    out = list(patches)
    written = {p.path[1] for p in patches if p.path[0] == "plan_instances" and len(p.path) > 1}
    old_plans = {p.id: p for p in ws.plans}
    for p in patches:
        if p.path[0] != "plans" or p.after is None or p.path[1] not in old_plans:
            continue
        old = old_plans[p.path[1]]
        for inst in ws.plan_instances:
            if inst.plan != old.id or inst.day_hashes is not None or inst.removed or inst.id in written:
                continue
            written.add(inst.id)
            out.append(Patch(("plan_instances", inst.id), None,
                             M.to_dict(dataclasses.replace(inst, day_hashes=P.plan_day_hashes(old) or None))))
    return out


# ============================================================================= plan <-> calendar
def _length_key(e: M.CalendarEntry) -> Tuple[float, int]:
    try:
        return float(e.km or 0), parse_hmm(e.duration) or 0
    except ValueError:
        return float(e.km or 0), 0


def plan_from_range(ws: M.Workspace, *, start: dt.date, end: dt.date, name: str, races: Dict[str, str],
                    anchor: Optional[str], rng: Optional[random.Random] = None) -> M.Plan:
    """``POST /api/plans/from-calendar``: the entries of a date range (frozen past days included: it is a copy) -> a
    new plan; ``races`` marks race days by date (at most one final). A double day gives several plan days on one week
    and weekday, each with its slot (WP10c); when a race date holds several sessions, the race is the longest one (the
    first of the day on a tie, D-W192)."""
    if end < start:
        raise bad_request(_m("ops.range.to_before_from", "'to' is before 'from'"), "body.to")
    entries = sorted((e for e in ws.calendar if start <= dt.date.fromisoformat(e.date) <= end), key=session_key)
    if not entries:
        raise bad_request(_m("ops.range.empty", "no calendar entries between {start} and {end}", start=str(start),
                             end=str(end)), "body.from")
    by_date: Dict[str, M.CalendarEntry] = {}
    joined = MS.legs_by_id(entries)                     # a multisport session counts as one: the race is its first leg

    def length(e: M.CalendarEntry) -> Tuple[float, int]:
        km, sec = zip(*(_length_key(x) for x in (joined[e.multi.id] if e.multi else [e])))
        return sum(km), sum(sec)
    for e in entries:                                   # the longest session of the date (first on a tie)
        cur = by_date.get(e.date)
        if cur is None or length(e) > length(cur):
            by_date[e.date] = e
    kinds: Dict[str, str] = {}
    for d, kind in races.items():
        e = by_date.get(d)
        if e is None:
            raise bad_request(_m("ops.range.race_no_entry", "{date} has no calendar entry in the range, so it can't be "
                                 "a race", date=d), "body.races")
        kinds[(joined[e.multi.id][0] if e.multi else e).id] = kind
    if not name.strip():
        raise bad_request(_m("ops.name_the_plan", "name the plan"), "body.name")
    pid = slug_id("plan_", name, [p.id for p in ws.plans])
    try:
        made = P.plan_from_calendar(entries, plan_id=pid, name=name.strip(), races=kinds, anchor=anchor,
                                    new_day_id=P.day_id_maker(rng))
    except P.PlanApplyError as e:
        raise bad_request(messages.text_of(e), "body.races" if "race" in str(e) else "body.anchor", "plan") from None
    return made.plan


DAY_FIELDS = ("workout", "km", "overrides", "removed", "added", "local_blocks", "strength", "note", "halfway", "slot",
              "duration", "multi")
#: Save back rows (D-W175 amended by WP10c, D-W193): whether each kind of row is ticked by default.
SAVE_BACK_DEFAULTS = {"changed": True, "removed": False, "added": False}


def _day_content(day: Any) -> Dict[str, Any]:
    d = M.to_dict(day)
    d["multi"] = MS.in_plan(d.get("multi"), d.get("from_plan"))
    return {k: (d.get(k) or None) if k in ("overrides", "removed", "added", "local_blocks") else d.get(k) for k in DAY_FIELDS}


def _copy_content(plan: M.Plan, day: M.PlanDay, e: M.CalendarEntry) -> None:
    day.workout, day.km, day.duration = e.workout, e.km, e.duration
    day.sport = e.sport if e.sport != plan.sport else None
    day.overrides = copy.deepcopy(e.overrides) or None
    day.removed = list(e.removed) or None
    day.added = copy.deepcopy(e.added) or None
    day.local_blocks = copy.deepcopy(e.local_blocks)
    day.strength, day.note, day.halfway, day.slot = e.strength, e.note, e.halfway, e.slot
    day.multi = MS.in_plan(e.multi, e.from_plan)


def save_back_hashes(inst: M.PlanInstance, plan: M.Plan, new: M.Plan) -> Optional[Dict[str, str]]:
    """The applied plan's fingerprints after a save back into ``plan`` (which becomes ``new``, D-W185): of the days the
    save wrote, added or took out, those of the new plan, so "Update from plan" doesn't offer to undo it. Every other
    day keeps the one it had: what the plan changed there since is still to be offered. An applied plan without
    fingerprints gets those of the plan before the save (as ``with_instance_baselines``)."""
    was, now = P.plan_day_hashes(plan), P.plan_day_hashes(new)
    base = dict(was if inst.day_hashes is None else inst.day_hashes)
    for did in was.keys() - now.keys():
        base.pop(did, None)
    base.update((did, h) for did, h in now.items() if was.get(did) != h)
    return base or None


def _instance_week1(ws: M.Workspace, inst: M.PlanInstance, plan: M.Plan) -> Optional[dt.date]:
    """Where the applied plan's week 1 starts (its own layout first, D-W179; else the library plan's)."""
    anchor_date = dt.date.fromisoformat(inst.anchor_date)
    for source in (lambda: instance_plan(ws, inst), lambda: plan):
        try:
            return P.week1_monday(source(), anchor_date, inst.anchor, ws.settings.week_starts)
        except (P.PlanApplyError, ValueError):
            continue
    return None


def save_from_instance(ws: M.Workspace, plan: M.Plan, inst: M.PlanInstance, *, mode: str, name: Optional[str],
                       include: Optional[Sequence[str]] = None, rng: Optional[random.Random] = None
                       ) -> Tuple[List[Dict[str, Any]], M.Plan, List[M.CalendarEntry]]:
    """``_save_back``, a multisport session (in the plan or on the calendar) whole or not at all (WP17 M8): the rows of its
    legs name each other (``together``) and are written only when all of them are ticked; by default when each would be."""
    ids: Dict[str, str] = {}                            # session -> the key its row has
    for e in ws.calendar:
        if e.from_plan is None:
            ids[e.id] = e.id
        elif e.from_plan.instance == inst.id:
            ids[e.id] = e.from_plan.day
    groups: List[PySet[str]] = []
    for legs in [*([d.id for d in x] for x in MS.legs_by_id(plan.days).values()),
                 *([ids[e.id] for e in x if e.id in ids] for x in MS.legs_by_id(ws.calendar).values())]:
        joined = set(legs).union(*(g for g in groups if g & set(legs)))
        groups = [g for g in groups if not g & joined] + [joined]
    if not groups:
        return _save_back(ws, plan, inst, mode=mode, name=name, include=include, rng=rng)
    rows, _, _ = _save_back(ws, plan, inst, mode=mode, name=name, include=(), rng=rng)
    rows = [r for r in rows if r.get("key") is not None]
    wanted = {r["key"] for r in rows if r["default"]} if include is None else set(include)
    whole: Dict[str, Tuple[List[str], bool]] = {}       # key -> (the rows of its multisport session, all by default)
    for group in groups:
        mine = [r for r in rows if r["key"] in group]
        if len(mine) > 1:
            keys, default = [r["key"] for r in mine], all(r["default"] for r in mine)
            whole.update((k, (keys, default)) for k in keys)
            if not set(keys) <= wanted:
                wanted -= set(keys)
    rows, new, relink = _save_back(ws, plan, inst, mode=mode, name=name, include=sorted(wanted), rng=rng)
    for r in rows:
        if r.get("key") in whole:
            keys, r["default"] = whole[r["key"]]
            r["together"] = [k for k in keys if k != r["key"]]
    for days in MS.legs_by_id(new.days).values():       # a leg left out when the plan was applied
        if not MS.well_formed(days):
            MS.number(days)
    return rows, new, relink


def _save_back(ws: M.Workspace, plan: M.Plan, inst: M.PlanInstance, *, mode: str, name: Optional[str],
               include: Optional[Sequence[str]] = None, rng: Optional[random.Random] = None
               ) -> Tuple[List[Dict[str, Any]], M.Plan, List[M.CalendarEntry]]:
    """``POST /api/plans/{id}/save-from-instance`` (D-W175, amended by WP10c, D-W193): the applied plan's calendar
    written back into the plan, row by row. Returns the rows (the diff), the resulting plan (not saved) and the
    sessions to link to the plan days they became (overwrite only). Three kinds of rows, each with a ``key``:
    - ``changed`` (key = plan day id): a session of the applied plan still on the calendar differs from its plan day
      (workout, km, overrides, removed, added, own order, strength, note, halfway, slot; dates are ignored); ticked by
      default;
    - ``removed`` (key = plan day id): a plan day of the applied plan with no session on the calendar (deleted, or left
      out when the plan was applied; a day added to the plan after it was applied isn't listed): the plan day goes;
      unticked by default;
    - ``added`` (key = the session's id): a session added by hand (no plan link; another plan's sessions aren't
      offered) inside the applied plan's weeks: a new plan day at its week, weekday (before the day shift) and slot;
      unticked by default. With *overwrite*, the session is then linked to that plan day.
    Only the rows whose key is in ``include`` are written (``None`` = the default ticks). Several days on one week and
    weekday are fine (doubles, D-W188)."""
    if inst.plan != plan.id:
        raise bad_request(_m("ops.instance_other_plan", "instance '{id}' belongs to plan '{plan}', not '{other}'",
                             id=inst.id, plan=inst.plan, other=plan.id), "body.instance")
    new = copy.deepcopy(plan)
    if mode == "new":
        if not (name or "").strip():
            raise bad_request(_m("ops.name_new_plan", "name the new plan"), "body.name")
        new.id = slug_id("plan_", name, [p.id for p in ws.plans])
        new.name = name.strip()
    by_id = {d.id: d for d in new.days}
    rows: List[Dict[str, Any]] = []
    wanted = None if include is None else set(include)

    def row(change: str, key: str, day: Optional[M.PlanDay], e: Optional[M.CalendarEntry],
            fields: Dict[str, List[Any]], week: Optional[int] = None, weekday: Optional[str] = None) -> Dict[str, Any]:
        src = e if e is not None else day
        return {"kind": "plan_day", "id": f"{new.id}:{day.id if day is not None else key}", "change": change,
                "fields": fields, "key": key,
                "ticked": SAVE_BACK_DEFAULTS[change] if wanted is None else key in wanted,
                "default": SAVE_BACK_DEFAULTS[change],
                "entry_id": e.id if e is not None else None, "date": e.date if e is not None else None,
                "week": week if week is not None else (day.week if day is not None else None),
                "weekday": weekday or (day.weekday if day is not None else None),
                "slot": getattr(src, "slot", None), "workout": getattr(src, "workout", None),
                "km": getattr(src, "km", None), "duration": getattr(src, "duration", None)}

    entries = instance_entries(ws, inst)
    linked = {e.from_plan.day for e in entries}
    for e in sorted(entries, key=session_key):
        day = by_id.get(e.from_plan.day)
        if day is None:
            continue
        before, after = _day_content(day), _day_content(e)
        changes = {k: [before[k], after[k]] for k in DAY_FIELDS if before[k] != after[k]}
        if not changes:
            continue
        r = row("changed", day.id, day, e, changes)
        rows.append(r)
        if r["ticked"]:
            _copy_content(new, day, e)
    base = inst.day_hashes
    for day in P.ordered_days(plan.days):
        if day.id in linked or (base is not None and day.id not in base):
            continue                        # on the calendar, or added to the plan after it was applied
        r = row("removed", day.id, day, None, {})
        rows.append(r)
        if r["ticked"]:
            new.days = [d for d in new.days if d.id != day.id]
    relink: List[M.CalendarEntry] = []
    start = _instance_week1(ws, inst, plan)
    if start is not None:
        weeks = max([int(plan.weeks)] + [int(e.from_plan.week) for e in entries])
        make = P.day_id_maker(rng, (d.id for d in plan.days))
        for e in sorted(ws.calendar, key=session_key):
            if e.from_plan is not None:
                continue
            off = (dt.date.fromisoformat(e.date) - start).days - int(inst.day_shift or 0)
            if not 0 <= off < weeks * 7:
                continue
            week, weekday = off // 7 + 1, WEEKDAYS[off % 7]
            r = row("added", e.id, None, e, {}, week, weekday)
            rows.append(r)
            if not r["ticked"]:
                continue
            did = make()
            day = M.PlanDay(id=did, week=week, weekday=weekday, sport=e.sport if e.sport != new.sport else None,
                            workout=e.workout)
            _copy_content(new, day, e)
            new.days.append(day)
            new.weeks = max(int(new.weeks), week)
            if mode == "overwrite":
                moved = copy.deepcopy(e)
                moved.from_plan = M.FromPlan(instance=inst.id, plan=new.id, day=did, week=week, weekday=weekday)
                relink.append(moved)
    order = {"changed": 0, "removed": 1, "added": 2}
    rows.sort(key=lambda r: (order[r["change"]], r["week"] or 0,
                             WEEKDAYS.index(r["weekday"]) if r["weekday"] in WEEKDAYS else 9, r["date"] or ""))
    if mode == "new":                                   # a plan of its own; a draft only while a day lacks its size
        new.archived = new.draft = None
        if mandatory_issues(new, workouts=ws.workouts):
            new.draft = plan.draft
        rows.insert(0, {"kind": "plan", "id": new.id, "change": "added", "fields": {}})
    return rows, new, relink


def plan_day_names(ws: M.Workspace, plan: M.Plan) -> List[Dict[str, Any]]:
    """``GET /api/plans/{id}/resolved`` (WP10): per plan day, the name and calendar type the engine gives it, as a
    session made from it would have (D-W99). A plan is never dated, so the day is built on a placeholder date; a day
    that can't be built has no name and says why. A sport read line by line also gets ``duration_s`` and ``lines``; the
    first leg of a multisport session, the whole's ``multi: {title, seconds}``."""
    engine = Engine(ws)
    types = {w.id: w.type for w in ws.workouts}
    out: List[Dict[str, Any]] = []
    seconds: Dict[str, float] = {}
    for d in P.ordered_days(plan.days):                          # a cell's days by slot (D-W190)
        e = P.entry_from_day(plan, P.PlacedDay(day=d, original_date=_PLACEHOLDER, date=_PLACEHOLDER), "", "")
        try:
            day = engine.resolve_day(e)
            engine.payload(day)
            out.append({"day": d.id, "name": day.name, "type": day.type_key, "error": None, **_lines_of(day)})
            seconds[d.id] = day.duration_s or 0.0
        except (EngineError, ValueError, KeyError) as ex:
            why = str(ex) if isinstance(ex, KeyError) else messages.text_of(ex)
            out.append({"day": d.id, "name": None, "type": types.get(d.workout),
                        **messages.field("error", why or type(ex).__name__)})
    rows = {r["day"]: r for r in out}
    for legs in MS.legs_by_id(plan.days).values():
        names = [_leg_name(ws, d.workout, rows[d.id]["name"]) for d in legs]
        rows[legs[0].id]["multi"] = {"title": MS.title(legs[0].multi, names),
                                     "seconds": round(MS.total_seconds(legs, [seconds.get(d.id) for d in legs]))}
    return out


_PLACEHOLDER = dt.date(2000, 1, 3)


def find_plan_day(plan: M.Plan, day_id: str) -> Tuple[int, M.PlanDay]:
    for i, d in enumerate(plan.days):
        if d.id == day_id:
            return i, d
    raise OpsError(404, _m("ops.no_plan_day", "plan '{plan}' has no day '{day}'", plan=plan.id, day=day_id),
                   [issue("error", "plan", plan.id, f"days.{day_id}", _m("ops.no_such_day", "no such day"))])


# ======================================================================== My exercises (WP17 M2a, sports/strength.md)
def exercise_id(name: str, used: Iterable[str]) -> str:
    """An exercise's id from its name, accents folded ("Fente bulgare" -> "fente_bulgare")."""
    return slug_id("", fold_name(name), used)


def same_exercise(ws: M.Workspace, name: str, sport: str, but: Optional[str] = None) -> Optional[M.Exercise]:
    """The exercise of ``sport`` with this name (case, accents and punctuation aside), other than ``but``."""
    wanted = fold_name(name)
    return next((x for x in ws.exercises if x.id != but and x.sport == sport and fold_name(x.name) == wanted), None)


def exercise_sport(ws: M.Workspace, value: Optional[str]) -> str:
    """The sport of an exercise sent without one: the first enabled sport whose workouts name exercises. 422 for a sport
    that has none."""
    sports = [value] if value else [k for k in enabled_keys(ws.profile) if get_sport(k).uses_exercises()]
    for key in sports:
        try:
            if get_sport(key).uses_exercises():
                return key
        except KeyError as e:
            raise bad_request(messages.text_of(e.args[0]), "sport") from None
    raise bad_request(_m("ops.exercise.sport", "none of your sports has exercises: tick one in Profile > Sports"),
                      "sport")


def _tidy_exercise(ws: M.Workspace, body: M.Exercise, sport: str, id_: Optional[str]) -> M.Exercise:
    obj = copy.deepcopy(body)
    obj.sport = sport
    obj.name = one_line(obj.name)
    obj.cue = one_line(obj.cue) or None
    obj.per_side = True if obj.per_side else None
    if not fold_name(obj.name):
        raise bad_request(_m("ops.exercise.name", "an exercise needs a name"), "body.name", "exercise", id_)
    # (one that is longer already keeps its name: its match or cue can still change)
    if len(obj.name) > M.EXERCISE_NAME_MAX and not any(x.id == id_ and x.name == obj.name for x in ws.exercises):
        raise bad_request(_m("ops.exercise.name_long", "an exercise's name has at most {max} characters",
                             max=M.EXERCISE_NAME_MAX), "body.name", "exercise", id_)
    if same_exercise(ws, obj.name, sport, but=id_) is not None:
        raise bad_request(_m("ops.exercise.name_taken", "you already have an exercise named '{name}'", name=obj.name),
                          "body.name", "exercise", id_, status=409)
    return obj


def create_exercise(ws: M.Workspace, body: M.Exercise, sport: str) -> Tuple[List[Patch], M.Exercise, str]:
    """``POST /api/exercises``: the id is the body's (checked) or a slug of the name."""
    obj = _tidy_exercise(ws, body, sport, None)
    used = [x.id for x in ws.exercises]
    if obj.id:
        check_new_id(obj.id, used, "exercise id")
    else:
        obj.id = exercise_id(obj.name, used)
    return [Patch(("exercises", obj.id), None, M.to_dict(obj))], obj, f"Create exercise '{obj.name}'"


#: WP17 M2b: how a workout being saved names an exercise that comes with it ("new:1"); the server makes the real id
NEW_EXERCISE = "new:"


def with_exercises(ws: M.Workspace, new: Sequence[M.Exercise], sport: str) -> M.Workspace:
    """``ws`` with the exercises a workout being edited brings with it, under the ids its blocks name them by: what a
    preview, a check or an impact looks at before anything is saved."""
    if not new:
        return ws
    seen: PySet[str] = set()
    for x in new:
        if not (x.id or "").startswith(NEW_EXERCISE):
            raise bad_request(_m("ops.exercise.new_id", "a new exercise's id starts with '{prefix}'; its real id is "
                                 "made from its name when it is saved", prefix=NEW_EXERCISE), "body.new_exercises")
        if x.id in seen:                                # the blocks that name it could mean either
            raise bad_request(_m("ops.exercise.new_twice", "two new exercises have the id '{id}'", id=x.id),
                              "body.new_exercises")
        seen.add(x.id)
    ws2 = copy.copy(ws)
    ws2.exercises = list(ws.exercises) + [dataclasses.replace(x, sport=x.sport or sport) for x in new]
    return ws2


def create_new_exercises(ws: M.Workspace, new: Sequence[M.Exercise],
                         sport: str) -> Tuple[M.Workspace, List[Patch], Dict[str, str]]:
    """The ``new_exercises`` of a write, each created as ``POST /api/exercises`` would (so a taken name is refused):
    ``ws`` with them, their patches (they go before the write's own: one undoable change), and placeholder -> real id."""
    with_exercises(ws, new, sport)                      # the ids are placeholders
    ws2, patches, ids = copy.copy(ws), [], {}
    ws2.exercises = list(ws.exercises)
    for x in new:
        made, obj, _ = create_exercise(ws2, dataclasses.replace(x, id=""), exercise_sport(ws2, x.sport or sport))
        ws2.exercises.append(obj)
        patches += made
        ids[x.id] = obj.id
    return ws2, patches, ids


def use_exercises(blocks: Sequence[M.Block], ids: Mapping[str, str]) -> List[M.Block]:
    """A copy of ``blocks`` that names the exercises by their real ids."""
    blocks = copy.deepcopy(list(blocks))
    for b in iter_blocks(blocks):
        if b.exercise in ids:
            b.exercise = ids[b.exercise]
    return blocks


def create_with_exercises(ws: M.Workspace, new: Sequence[M.Exercise], sport: str,
                          blocks: Sequence[M.Block]) -> Tuple[List[Patch], List[M.Block]]:
    """``new_exercises`` of ``POST``/``PUT /api/workouts``: the exercises' patches and the blocks that name them."""
    _, patches, ids = create_new_exercises(ws, new, sport)
    return patches, use_exercises(blocks, ids)


def put_exercise(ws: M.Workspace, id_: str, body: M.Exercise) -> Tuple[List[Patch], M.Exercise, str]:
    """``PUT /api/exercises/{id}``: replace one (rename, another Garmin match, per side, cue); the id stays."""
    old = find_item(ws.exercises, "id", id_, "exercise")
    if body.id not in ("", id_):
        raise bad_request(_m("ops.id_stable", "the {kind} id can't change ('{new}' vs '{id}'): ids are stable",
                             kind=kind_word("exercise"), new=body.id, id=id_), "body.id")
    obj = _tidy_exercise(ws, body, body.sport or old.sport, id_)
    obj.id = id_
    return [Patch(("exercises", id_), None, M.to_dict(obj))], obj, f"Edit exercise '{obj.name}'"


def delete_exercise(ws: M.Workspace, id_: str) -> Tuple[List[Patch], str]:
    """``DELETE /api/exercises/{id}``: 409 with ``where_used`` while a workout or a day names it."""
    obj = find_item(ws.exercises, "id", id_, "exercise")
    check_deletable(ws, "exercise", id_)
    return [Patch(("exercises", id_), None, None)], f"Delete exercise '{obj.name}'"


# ============================================================================= item diffs (imports)
def workspace_diff(before: Dict[str, Any], after: Dict[str, Any]) -> List[Dict[str, Any]]:
    """Item-level differences between two canonical workspace dicts, for import previews (``ItemDiff``)."""
    out: List[Dict[str, Any]] = []
    for top in M.SINGLETONS:
        if before.get(top) != after.get(top):
            b, a = before.get(top) or {}, after.get(top) or {}
            out.append({"kind": top, "id": top, "change": "changed",
                        "fields": {k: [b.get(k), a.get(k)] for k in sorted(set(a) | set(b)) if a.get(k) != b.get(k)}})
    for top, (kf, _) in M.COLLECTIONS.items():
        old = {it[kf]: it for it in before.get(top) or []}
        new = {it[kf]: it for it in after.get(top) or []}
        for k in sorted(set(old) | set(new)):
            if old.get(k) == new.get(k):
                continue
            if k not in old:
                out.append({"kind": top, "id": k, "change": "added", "fields": {}})
            elif k not in new:
                out.append({"kind": top, "id": k, "change": "removed", "fields": {}})
            else:
                o, n = old[k], new[k]
                out.append({"kind": top, "id": k, "change": "changed",
                            "fields": {f: [o.get(f), n.get(f)] for f in sorted(set(o) | set(n)) if o.get(f) != n.get(f)}})
    return out


# ============================================================================= nesting (D-W36) on the write path
def nest_depth(blocks: Optional[Sequence[M.Block]], sport: Optional[SportModule] = None,
               context: Optional[BlockContext] = None) -> int:
    """How deep repeat groups nest in a block tree once built: a repeat adds a level, and so does a set block (its reps
    become a repeat group), so a set inside a repeat is two levels (D-W36). A block of the sport's own kind counts what
    the sport builds of it there (``expand_block``): a line of a round is one step, so it adds none. One that can't be
    built adds none either: the validator says why."""
    d = 0
    for i, b in enumerate(blocks or []):
        if b.kind == "repeat":
            inside = dataclasses.replace(context, in_repeat=True) if context is not None else None
            d = max(d, 1 + nest_depth(b.blocks, sport, inside))
        elif b.kind == "set":
            d = max(d, 1)
        elif b.kind != "step" and sport is not None and context is not None and b.kind in sport.block_kinds():
            last = not context.in_repeat and i == len(blocks) - 1
            try:
                d = max(d, repeat_depth(sport.expand_block(b, dataclasses.replace(context, last=last))))
            except (ValueError, TypeError):
                pass
    return d


def check_nesting(ws: M.Workspace, patches: Sequence[Patch]) -> None:
    """422 when a write would save a block tree nested deeper than its sport allows (run: one level, no repeat inside a
    repeat and no set inside a repeat; D-W36): a library workout, or a day's tree (added blocks placed, own order) of a
    calendar entry or plan day."""
    workouts = _workouts_after(ws, patches)
    problems: List[Dict[str, Any]] = []

    def check(blocks: Optional[Sequence[M.Block]], sport_key: str, wo: Optional[M.Workout], kind: str, id_: str,
              field_: str, label: Any) -> None:
        try:
            sport = get_sport(sport_key)
        except KeyError:
            return
        limit = sport.max_repeat_depth()
        depth = nest_depth(blocks, sport, BlockContext(ws=ws, profile=ws.profile, workout=wo or M.Workout(),
                                                       units=units_of(ws)))
        if depth > limit:
            msg = _m("ops.nest_too_deep", "{label}: repeats nest {depth} deep (a repeat or a set inside a repeat); at "
                     "most {limit} allowed (Garmin's web editor can't edit nested repeats)", label=label, depth=depth,
                     limit=limit)
            problems.append(issue("error", kind, id_, field_, msg))

    def day_tree(day: Any) -> Optional[List[M.Block]]:
        wo = workouts.get(day.workout)
        if wo is None and getattr(day, "local_blocks", None) is None:
            return list(getattr(day, "local_blocks", None) or []) + [ab.block for ab in (day.added or [])]
        return _day_tree_with_removed(wo or M.Workout(), day)[0]

    for top, obj in _written(patches, "workouts", "calendar", "plans"):
        if top == "workouts":
            check(obj.blocks, obj.sport, obj, "workout", obj.id, "blocks",
                  _m("ops.label.workout", "Workout '{name}'", name=obj.name or obj.id))
        elif top == "calendar":
            sport_key = obj.sport or (workouts[obj.workout].sport if obj.workout in workouts else "")
            check(day_tree(obj), sport_key, workouts.get(obj.workout), "calendar", obj.id, "blocks",
                  _day_label(obj.date))
        else:
            for d in obj.days:
                sport_key = d.sport or obj.sport
                check(day_tree(d), sport_key, workouts.get(d.workout), "plan", obj.id, f"days.{d.id}.blocks",
                      _m("ops.label.plan_day", "Plan '{name}': Week {week} {weekday}", name=obj.name or obj.id,
                         week=d.week, weekday=d.weekday))
    if problems:
        raise OpsError(422, problems[0]["message"], problems)


def _day_label(date: Optional[str]) -> Any:
    """A session's label in a message: its date, else "Day" (coded, QoL-17)."""
    return date or _m("ops.label.day", "Day")


def _incomplete(plan: M.Plan, missing: List[Dict[str, Any]]) -> Any:
    """"the plan 'X' is incomplete: Week 2 Tue: Total km missing (+n more)" from ``mandatory_issues``."""
    first = missing[0]["message"]
    problem = first.params.get("problem", first) if isinstance(first, messages.Msg) else first.split(": ", 1)[-1]
    more = _m("ops.more", " (+{count} more)", count=len(missing) - 1) if len(missing) > 1 else ""
    return _m("ops.plan_incomplete", "the plan '{name}' is incomplete: {problem}{more}", name=plan.name or plan.id,
              problem=problem, more=more)


# ============================================================================= mandatory fields on the write path (D-W93)
def days_of(ws: M.Workspace) -> List[Any]:
    """Every session and plan day."""
    return [*ws.calendar, *(d for p in ws.plans for d in p.days)]


def unused_sizes(day: Any, sport: SportModule, units: Any, workout: Optional[M.Workout],
                 before: Sequence[Any]) -> List[Tuple[str, Any]]:
    """The sizes ``day`` is given now that nothing would use (``SportModule.ignores_size``), as (field, message). One left
    from before, or copied from such a day, is none: ``before`` holds the days as they are (``days_of``)."""
    return [(f, _m("validate.size_not_for_sport", "{field} doesn't apply to {sport}", field=sport.field_label(f, units),
                   sport=sport_word(sport.key, sport.label())))
            for f in SIZE_FIELDS.values() for value in [getattr(day, f)]
            if value is not None and sport.ignores_size(f, workout) and not any(
                getattr(d, f) == value and (d.id == day.id or d.workout == day.workout) for d in before)]


def mandatory_issues(plan: M.Plan, units: Any = None, workouts: Iterable[M.Workout] = (),
                     before: Optional[Sequence[Any]] = None) -> List[Dict[str, Any]]:
    """The size problems of a plan's days as issues: a day without its size (D-W93; not in a draft, which may lack it,
    D-W95), and one with two sizes, a size its sport doesn't have or a duration that isn't one (D-W357). ``units``
    (QoL-15): the workspace's display units, for the field's name ("Total distance" in miles).
    ``workouts``: the library, for a sport that needs a size only when the workout has a Fill step (D-W357). ``before``,
    for a plan being written: the days there are (``days_of``), and a size that nothing uses is one too (``unused_sizes``)."""
    by_id = {w.id: w for w in workouts}
    out: List[Dict[str, Any]] = []
    for d in plan.days:
        try:
            sport = get_sport(d.sport or plan.sport)
        except KeyError:
            continue
        for f, problem in size_problems(d, sport, units, by_id.get(d.workout)):
            out.append(issue("error", "plan", plan.id, f"days.{d.id}.{f}", _plan_day_problem(plan, d, problem)))
        for f, problem in unused_sizes(d, sport, units, by_id.get(d.workout), before) if before is not None else ():
            out.append(issue("error", "plan", plan.id, f"days.{d.id}.{f}", _plan_day_problem(plan, d, problem)))
        if plan.draft:
            continue
        required = sport.mandatory_day_fields(by_id.get(d.workout))
        for f in missing_fields(d, required):
            problem = _m("ops.week_day_field_missing", "Week {week} {weekday}: {field} missing", week=d.week,
                         weekday=d.weekday, field=sport.size_label(required, units))
            out.append(issue("error", "plan", plan.id, f"days.{d.id}.{f}",
                             _m("ops.plan_field_missing", "Plan '{name}': {problem}", name=plan.name or plan.id,
                                problem=problem)))
    return out


def check_mandatory(ws: M.Workspace, patches: Sequence[Patch]) -> None:
    """422 (with one issue per field) when a write would save a session, or a day of a plan that isn't a draft, without its
    sport's mandatory fields (run: km; D-W93, D-W95), or any of them with two sizes, a size its sport doesn't have or a
    duration that isn't one (D-W357): a calendar entry (create, update, bulk, apply) or a plan (create, update). Days
    already frozen keep what they have."""
    workouts = _workouts_after(ws, patches)
    kept = {e.id for e in ws.calendar if e.frozen}
    before = days_of(ws)
    problems: List[Dict[str, Any]] = []
    for top, obj in _written(patches, "calendar", "plans"):
        if top == "plans":
            problems += mandatory_issues(obj, units_of(ws), workouts.values(), before)
            continue
        if obj.frozen and obj.id in kept:
            continue
        sport_key = obj.sport or (workouts[obj.workout].sport if obj.workout in workouts else "")
        try:
            sport = get_sport(sport_key)
        except KeyError:
            continue
        for f, problem in size_problems(obj, sport, units_of(ws), workouts.get(obj.workout)):
            problems.append(issue("error", "calendar", obj.id, f, labelled(_day_label(obj.date), problem)))
        for f, problem in unused_sizes(obj, sport, units_of(ws), workouts.get(obj.workout), before):
            problems.append(issue("error", "calendar", obj.id, f, labelled(_day_label(obj.date), problem)))
        if obj.frozen:                                      # put on a past date by this write: it was built
            continue
        required = sport.mandatory_session_fields(workouts.get(obj.workout))
        for f in missing_fields(obj, required):
            problems.append(issue("error", "calendar", obj.id, f, _m("ops.day_field_missing", "{label}: {field} missing",
                                                                     label=_day_label(obj.date),
                                                                     field=sport.size_label(required, units_of(ws)))))
    if problems:
        raise _refusal(problems)


# ============================================================================= set defaults on the write path (D-W97)
def _no_params(p: Optional[M.Params]) -> bool:
    return p is None or all(getattr(p, f.name) is None for f in dataclasses.fields(M.Params))


def _fill_blocks(blocks: Optional[Sequence[M.Block]], kept: PySet[Tuple[str, str]], sets: Dict[str, M.Set]) -> bool:
    changed = False
    for b in iter_blocks(blocks or []):
        if b.kind != "set" or not b.set or (b.id, b.set) in kept or not _no_params(b.params) or b.set not in sets:
            continue
        d = pattern_defaults(sets[b.set])
        if d is not None:
            b.params, changed = d, True
    return changed


def fill_set_defaults(ws: M.Workspace, blocks: Optional[Sequence[M.Block]]) -> bool:
    """D-W97 for a block list that isn't a stored item (the new workout template): a set block without params gets the
    set's current defaults. Returns whether anything was filled."""
    return _fill_blocks(blocks, set(), {s.id: s for s in ws.sets})


def _fill_day(day: Any, stored: Any, sets: Dict[str, M.Set]) -> bool:
    """Fills the set blocks a day carries (added, own order, a swapped set) that have no params and that the stored
    version of the day didn't already have as they are."""
    kept: PySet[Tuple[str, str]] = set()
    kept_ov: PySet[Tuple[str, str]] = set()
    if stored is not None:
        kept = {(b.id, b.set) for b in iter_blocks(_day_roots(stored)) if b.kind == "set" and _no_params(b.params)}
        kept_ov = {(bid, ov.set) for bid, ov in (getattr(stored, "overrides", None) or {}).items()
                   if ov.set and _no_params(ov.params)}
    changed = _fill_blocks(_day_roots(day), kept, sets)
    for bid, ov in (getattr(day, "overrides", None) or {}).items():
        if ov.set and ov.set in sets and _no_params(ov.params) and (bid, ov.set) not in kept_ov:
            d = pattern_defaults(sets[ov.set])
            if d is not None:                         # a swapped set's params stand alone: start from its defaults
                ov.params, changed = d, True
    return changed


def with_set_defaults(ws: M.Workspace, patches: Sequence[Patch]) -> List[Patch]:
    """D-W97: a set block written without params (in a workout, a plan day or a session) gets the set's current defaults
    copied into it, so changing a default later never changes an existing use. Blocks the stored item already had
    without params are left as they are (nothing was added). Returns the patches, changed where it filled something."""
    sets = {s.id: s for s in ws.sets}
    for p in patches:
        if p.path[0] == "sets" and p.after is not None:
            try:
                s = M.item_from_dict("sets", p.after if isinstance(p.after, dict) else M.to_dict(p.after))
            except ValueError:
                continue
            sets[s.id] = s
    stored = {"workouts": {w.id: w for w in ws.workouts}, "plans": {x.id: x for x in ws.plans},
              "calendar": {e.id: e for e in ws.calendar}}
    out: List[Patch] = []
    for p in patches:
        top = p.path[0]
        if p.after is None or top not in stored:
            out.append(p)
            continue
        try:
            obj = M.item_from_dict(top, p.after if isinstance(p.after, dict) else M.to_dict(p.after))
        except ValueError:
            out.append(p)                                   # the store refuses it (structure)
            continue
        old = stored[top].get(p.path[1])
        if top == "workouts":
            kept = {(b.id, b.set) for b in iter_blocks(old.blocks) if b.kind == "set" and _no_params(b.params)} if old else set()
            changed = _fill_blocks(obj.blocks, kept, sets)
        elif top == "calendar":
            changed = _fill_day(obj, old, sets)
        else:
            old_days = {d.id: d for d in old.days} if old else {}
            changed = False
            for d in obj.days:
                changed = _fill_day(d, old_days.get(d.id), sets) or changed
        out.append(Patch(p.path, p.before, M.to_dict(obj)) if changed else p)
    return out


# ============================================================================= single writes shared by the routes and the batch (QoL-22 B1)
# The route handlers of alex/api.py used to decide these themselves; the batch (alex/batch.py) needs the same decisions,
# so they live here and both call them (docs/architecture.md#ai-access). Behaviour unchanged: each returns the patches
# the route writes and the label of its change.
def find_item(items: Sequence[Any], key: str, value: str, kind: str) -> Any:
    """The item of ``items`` whose ``key`` is ``value`` (404 ``no <kind> '<value>'`` otherwise)."""
    for it in items:
        if getattr(it, key) == value:
            return it
    raise not_found(kind, value)


def create_library(ws: M.Workspace, kind: str, body: Any, sport: str,
                   rng: Optional[random.Random]) -> Tuple[List[Patch], Any, str]:
    """``POST /api/sets|workouts|plans``: a new library item. ``sport`` is the item's sport (the body's, else the
    workspace default); a plan's days get ids; the id is the body's (checked: format, unused) or a slug of the name."""
    prefix, collection = LIBRARY_ID[kind]
    obj = copy.deepcopy(body)
    obj.sport = sport
    if kind == "plan":
        P.ensure_day_ids(obj, rng)
    used = [x.id for x in getattr(ws, collection)]
    if obj.id:
        check_new_id(obj.id, used, f"{kind} id")
    else:
        obj.id = slug_id(prefix, obj.name, used)
    return [Patch((collection, obj.id), None, M.to_dict(obj))], obj, f"Create {kind} '{obj.name or obj.id}'"


def put_library(ws: M.Workspace, kind: str, id_: str, body: Any,
                rng: random.Random) -> Tuple[List[Patch], Any, str]:
    """``PUT /api/sets|workouts|plans/{id}``: replace a library item (ids are stable; the sport stays when the body has
    none; a plan's new days get ids). A workout edit carries the sessions' own changes to blocks it removes (D-W98,
    ``carry_removed_blocks``) in the same change."""
    collection = LIBRARY_ID[kind][1]
    old = find_item(getattr(ws, collection), "id", id_, kind)
    if body.id not in ("", id_):
        raise bad_request(_m("ops.id_stable", "the {kind} id can't change ('{new}' vs '{id}'): ids are stable",
                             kind=kind_word(kind), new=body.id, id=id_), "body.id")
    obj = copy.deepcopy(body)
    obj.id = id_
    obj.sport = obj.sport or getattr(old, "sport", "")
    if kind == "plan":
        P.ensure_day_ids(obj, rng)
    patches = [Patch((collection, id_), None, M.to_dict(obj))]
    if kind == "workout":
        patches += without_lost_sizes(ws, old, obj, carry_removed_blocks(ws, old, obj, rng)[0])
    return patches, obj, f"Edit {kind} '{obj.name or id_}'"


def delete_library(ws: M.Workspace, kind: str, id_: str) -> Tuple[List[Patch], str]:
    """``DELETE /api/sets|workouts|plans/{id}``: 409 with ``where_used`` while in use (``check_deletable``)."""
    collection = LIBRARY_ID[kind][1]
    obj = find_item(getattr(ws, collection), "id", id_, kind)
    check_deletable(ws, kind, id_)
    return [Patch((collection, id_), None, None)], f"Delete {kind} '{obj.name or id_}'"


def set_archived(ws: M.Workspace, id_: str, value: bool) -> Tuple[List[Patch], str]:
    """``POST /api/plans/{id}/archive`` / ``unarchive`` (D-W68)."""
    plan = copy.deepcopy(find_item(ws.plans, "id", id_, "plan"))
    plan.archived = True if value else None
    return ([Patch(("plans", id_), None, M.to_dict(plan))],
            f"{'Archive' if value else 'Restore'} plan '{plan.name or id_}'")


def check_free_date(entry: M.CalendarEntry) -> None:
    """A valid date. A day may hold any number of sessions of any sport (doubles, WP10c, D-W188: no 409 any more)."""
    parse_date(entry.date, "body.date")
    if not entry.date:
        raise bad_request(_m("ops.entry_needs_date", "an entry needs a date"), "body.date")


def create_entry(ws: M.Workspace, body: M.CalendarEntry, new_id: str, today: dt.date,
                 now: dt.datetime) -> Tuple[List[Patch], M.CalendarEntry, str]:
    """``POST /api/calendar``: a new session (server id, no system fields, no plan link), of its workout's sport when it is
    sent without one; on a past date it freezes at once (D-W71)."""
    e = clean_new_entry(body, new_id, body.sport or workout_sport(ws, body.workout) or default_sport(ws))
    check_free_date(e)
    e = freeze_if_past(ws, e, today, now)
    return [Patch(("calendar", e.id), None, M.to_dict(e))], e, f"Add workout on {e.date}"


def week_write(ws: M.Workspace, monday: str, label: Optional[str], phase: Optional[str], note: Optional[str],
               note_sent: bool) -> Tuple[List[Patch], str, dt.date]:
    """``PUT /api/weeks/{monday}`` (D-W94, QoL-19): a typed label, phase and/or note. Blank clears; all blank removes the
    row. ``note_sent`` False (a caller that doesn't know notes) keeps the week's note. Returns the patches (none when
    there is nothing to clear), the change's label and the Monday."""
    d = parse_date(monday, "monday")
    if d is None or d.weekday() != 0:
        raise bad_request(_m("ops.not_monday", "{date} isn't a Monday (weeks are Mon-Sun)", date=monday), "monday")
    label = (label or "").strip() or None
    phase = (phase or "").strip() or None
    existing = next((w for w in ws.calendar_weeks if w.week_start == monday), None)
    if note_sent:
        note = (note or "").strip() or None
    else:
        note = existing.note if existing is not None else None
    if label is None and phase is None and note is None:
        patches = [Patch(("calendar_weeks", monday), None, None)] if existing is not None else []
    else:
        patches = [Patch(("calendar_weeks", monday), None,
                         {k: v for k, v in (("week_start", monday), ("label", label), ("phase", phase), ("note", note))
                          if v is not None})]
    text = f"Edit the week of {monday}" if label or phase or note else f"Clear the week of {monday}"
    return patches, text, d