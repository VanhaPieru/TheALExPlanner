"""Profile -> resolved zones (docs/data-model.md#zones-and-types, D-W31): both definitions of every zone, the one sent
and why.

Sport-agnostic and pure (no I/O). Every rule (bpm formulas, pace centre and tolerances, which definition is sent:
the zone's own ``mode``, else the profile default, else the only definition) lives in the zone's sport module
(``alex/sports/run.py``: ``sent_mode``, ``resolve_definitions``, ``resolve_zone``); this module only puts the
answers together in the shape of the API's ``ZoneRow`` (``alex/api.py``) for the zones table (WP6) and
``GET /api/zones`` (WP4). ``zone_order`` / ``type_order`` give the display order (by intensity, D-W49; the file
keeps both sorted by key, D-W38). The pace estimate (``estimate_paces``) is WP6's.
"""
from __future__ import annotations

import copy
import dataclasses
import datetime as dt
from typing import Any, Dict, Iterable, List, Optional, Tuple

from alex import model as M
from alex.messages import payload, text_of
from alex.sports import get_sport, installed_sports
from alex.sports.base import ResolvedTarget, SportModule
from alex.units import Units, units_of


def definition_names() -> List[str]:
    """Every definition a zone may have in one of the app's sports ("hr", "pace", "power"): the ``Zone`` fields named by
    ``SportModule.zone_modes``."""
    return list(dict.fromkeys(m for s in installed_sports() for m in s.zone_modes()))


def foreign_definitions(zone: M.Zone, sport: SportModule) -> List[str]:
    """The definitions ``zone`` has that its sport doesn't take (a pace on a bike zone); [] for a sport without any."""
    known = sport.zone_modes()
    return [m for m in definition_names() if known and m not in known and getattr(zone, m) is not None]


def resolved_value(rt: Optional[ResolvedTarget], sport: SportModule, profile: M.Profile,
                   units: Optional[Units] = None) -> Optional[Dict[str, Any]]:
    """A resolved definition -> the API's ``ResolvedValue`` (pace in sec/km with the fast end low, HR in bpm, power in
    W). The texts are the sport's (``value_text``) and follow the workspace's units (QoL-15: per mile in imperial); the
    numbers stay per km. ``word`` and ``unit`` only when the definition has them (an effort, a pace per 100)."""
    if rt is None:
        return None
    u = units if units is not None and units.imperial else None
    low, high = sport.value_text(rt, profile, u)
    return {"kind": rt.kind, "low": rt.low, "high": rt.high, "low_text": low, "high_text": high,
            "assumed_pace": sport.pace_text(rt.assumed_sec_per_km, u) if rt.assumed_sec_per_km else None,
            "is_cap": rt.is_cap, **{k: v for k, v in (("word", rt.word), ("unit", rt.unit)) if v is not None}}


def zone_row(zone: M.Zone, profile: M.Profile, settings: M.Settings) -> Dict[str, Any]:
    """One zone as the zones table shows it: ``{zone, resolved, sent_mode, mode_from, issues}`` and one key
    per definition a zone may have (``definition_names``: hr, pace, power; null when this one doesn't).
    A definition that can't be resolved (the profile lacks a value) becomes an error issue on the zone."""
    row: Dict[str, Any] = {"zone": M.to_dict(zone), "resolved": None, **dict.fromkeys(definition_names()),
                           "sent_mode": None, "mode_from": "none", "issues": []}

    def issue(msg: str) -> None:
        row["issues"].append({"severity": "error", "where": {"kind": "zone", "id": zone.key, "field": None},
                              "message": msg, **payload(msg)})
    try:
        sport = get_sport(zone.sport)
    except KeyError as e:
        issue(text_of(e.args[0]))
        return row
    mode, why = sport.sent_mode(zone, profile)
    row["sent_mode"], row["mode_from"] = mode, why
    try:
        defs = sport.resolve_definitions(zone, profile, settings)
    except ValueError as e:
        issue(text_of(e))
        defs = {}
        for m in sport.zone_modes():          # resolve what can be, one definition at a time
            try:
                one = sport.resolve_definitions(_only(zone, m), profile, settings)
                defs.update(one)
            except ValueError:
                pass
    units = units_of(settings)
    for m, rt in defs.items():
        row[m] = resolved_value(rt, sport, profile, units)
    try:
        row["resolved"] = resolved_value(sport.resolve_zone(zone, profile, settings), sport, profile, units)
    except ValueError as e:
        if not row["issues"]:
            issue(text_of(e))
    return row


def _only(zone: M.Zone, mode: str) -> M.Zone:
    """The zone with only its ``mode`` definition (to resolve the other one when one fails)."""
    keep = {k: (getattr(zone, k) if k == mode else None) for k in definition_names()}
    return dataclasses.replace(zone, mode=None, **keep)


def zone_rows(ws: M.Workspace) -> List[Dict[str, Any]]:
    """Every zone of the workspace, in display order (``zone_order``: by intensity, slowest first)."""
    by_key = {t.key: t for t in ws.zones}
    return [zone_row(by_key[k], ws.profile, ws.settings) for k in zone_order(ws)]


# ----------------------------------------------------------------------------- display order (D-W49)
def zone_order(ws: M.Workspace) -> List[str]:
    """Zone keys in display order: by intensity, slowest -> fastest, computed from the definitions (D-W49).
    The file keeps zones sorted by key (D-W38); this is the order the zones table, pickers and
    ``GET /api/zones`` show. Per sport (sport key order), then by the sport's own ranking (``SportModule.zone_rank``),
    or, for a sport without one:

    1. the zone's assumed pace, slowest first: the pace centre when it has a pace definition, else its own assumed
       pace, so zones with only an HR definition, only a pace definition or neither sit on one scale;
    2. on a tie, the HR definition's high bpm, lowest first (a zone without one first);
    3. then name and key.

    Zones without any pace to sort by (no pace definition and no assumed pace) and zones that can't be resolved
    (unknown sport, a profile value missing) come last in their sport, by key."""
    def sort_key(t: M.Zone) -> Tuple:
        sport = None
        try:
            sport = get_sport(t.sport)
            defs = sport.resolve_definitions(t, ws.profile, ws.settings)
            assumed = sport.resolve_zone(t, ws.profile, ws.settings).assumed_sec_per_km
        except (KeyError, ValueError):
            assumed = None
            defs = {}
        rank = sport.zone_rank(t, defs) if sport is not None else None
        if rank is not None:                                  # one sport's zones all have one, or none has
            return (t.sport, 0, *rank, t.name or "", t.key)
        if not assumed:
            return (t.sport, 1, 0.0, 0.0, "", t.key)
        hr = next((r for r in defs.values() if r is not None and r.kind == "HR"), None)
        high = hr.high if hr is not None and hr.high is not None else -1.0
        return (t.sport, 0, -float(assumed), float(high), t.name or "", t.key)
    return [t.key for t in sorted(ws.zones, key=sort_key)]


def _set_blocks(blocks: Optional[List[M.Block]]):
    for b in blocks or []:
        if b.kind == "set":
            yield b
        yield from _set_blocks(b.blocks)


def type_order(ws: M.Workspace) -> List[str]:
    """Workout type keys in display order, by the intensity of the work they hold (D-W49), using ``zone_order``:

    1. a type's rank is the most intense zone used by the main set of any of its library workouts; a type whose
       workouts have no main set ranks by its default zone;
    2. a type with neither (a speed type such as "GA + speed") comes right after the type that names it as its
       ``speed_type``;
    3. ties by name, then key; types with no rank at all come last in their sport.

    Like zones, types stay sorted by key in the file (D-W38)."""
    zrank = {k: i for i, k in enumerate(zone_order(ws))}
    sets = {s.id: s for s in ws.sets}
    unranked = len(zrank) + 1

    def main_rank(w: M.Workout) -> Optional[int]:
        ranks = [zrank[seg.target] for b in _set_blocks(w.blocks) if b.main and b.set in sets
                 for seg in sets[b.set].segments if seg.target in zrank]
        return max(ranks) if ranks else None

    own: Dict[str, Optional[int]] = {}
    for t in ws.types:
        ranks = [r for r in (main_rank(w) for w in ws.workouts if w.type == t.key) if r is not None]
        own[t.key] = max(ranks) if ranks else zrank.get(t.default_zone or "")
    base = {t.speed_type: t for t in ws.types if t.speed_type}

    def sort_key(t: M.WorkoutType) -> Tuple:
        r = own.get(t.key)
        if r is not None:
            return (t.sport, r, t.name or "", t.key, 0, "", "")
        b = base.get(t.key)
        if b is not None and own.get(b.key) is not None and b.key != t.key:
            return (t.sport, own[b.key], b.name or "", b.key, 1, t.name or "", t.key)
        return (t.sport, unranked, t.name or "", t.key, 0, "", "")
    return [t.key for t in sorted(ws.types, key=sort_key)]


def sent_targets(ws: M.Workspace) -> Dict[str, ResolvedTarget]:
    """Zone key -> what is sent to Garmin (zones that can't be resolved are left out)."""
    out: Dict[str, ResolvedTarget] = {}
    for t in ws.zones:
        try:
            out[t.key] = get_sport(t.sport).resolve_zone(t, ws.profile, ws.settings)
        except (KeyError, ValueError):
            continue
    return out


# ----------------------------------------------------------------------------- pace history (QoL-16, D-W282, D-W283)
#: The heart-rate values a dated change may set (D-W282, Q1: the same rule as the paces): ``ProfileChangeHr``'s fields.
CHANGE_HR_KEYS = tuple(f.name for f in dataclasses.fields(M.ProfileChangeHr))


def pending_changes(profile: M.Profile) -> List[M.ProfileChange]:
    """The dated changes not folded yet (``applied`` false), oldest first (D-W282)."""
    return sorted((c for c in profile.history or [] if not c.applied), key=lambda c: c.from_)


def _iso(date: Any) -> Optional[str]:
    if date is None or date == "":
        return None
    return date if isinstance(date, str) else date.isoformat()


def period_of(changes: List[M.ProfileChange], date: Any) -> int:
    """How many of ``changes`` (``pending_changes``, oldest first) are dated on or before ``date`` (a date or ISO text):
    the pace period of that day. No date (a plan day, a preview without one) = 0, today's profile."""
    d = _iso(date)
    if d is None:
        return 0
    return sum(1 for c in changes if c.from_ <= d)


def overlay(profile: M.Profile, changes: List[M.ProfileChange]) -> M.Profile:
    """``profile`` with ``changes`` laid over it, oldest first: each change only sets values (never clears one), and
    its ``sources`` replace those of the values it sets. ``profile`` itself when there is nothing to lay over."""
    if not changes:
        return profile
    out = copy.deepcopy(profile)
    for c in changes:
        _set_values(out, c)
    return out


def change_paths() -> List[str]:
    """What a dated change may set, as paths in ``ProfileChange`` and in the profile alike, in the change's own order:
    the shared heart rates, and what each sport adds (``SportModule.change_keys``: "run.paces", "bike.ftp"). A path to a
    table stands for each of its values."""
    own: Dict[str, Dict[str, None]] = {"hr": dict.fromkeys(f"hr.{k}" for k in CHANGE_HR_KEYS)}
    for s in installed_sports():
        for path in s.change_keys():
            own.setdefault(path.split(".")[0], {})[path] = None
    return [p for f in dataclasses.fields(M.ProfileChange) for p in own.get(f.name, ())]


def put_value(obj: Any, path: str, value: Any) -> None:
    """Sets ``path`` below ``obj``; an optional part that isn't there yet is made."""
    head, _, rest = path.partition(".")
    if isinstance(obj, dict):
        obj[path] = value                       # a table's key is the rest of the path
    elif not rest:
        setattr(obj, head, value)
    else:
        if getattr(obj, head) is None:
            setattr(obj, head, M.new_part(type(obj), head))
        put_value(getattr(obj, head), rest, value)


def _set_values(p: M.Profile, c: M.ProfileChange) -> None:
    values = change_values(c)
    for path, v in values.items():
        put_value(p, path, v)
    paths: Iterable[str] = values.keys()
    if values:
        src = dict(p.sources or {})
        for path in paths:                      # a value the change sets is typed unless the change gives its source
            src.pop(path, None)
        src.update({k: copy.deepcopy(v) for k, v in (c.sources or {}).items() if k in paths})
        p.sources = src or None


def profile_on(profile: M.Profile, date: Any) -> M.Profile:
    """The profile a day uses (D-W282): today's values with every not-yet-applied change dated on or before ``date``
    laid over them, oldest first. Pure; ``profile`` itself when no change reaches that date (or there is no date)."""
    changes = pending_changes(profile)
    return overlay(profile, changes[:period_of(changes, date)])


def fold(profile: M.Profile, today: dt.date) -> Optional[M.Profile]:
    """The fold (D-W283): every change dated ``today`` or earlier that isn't applied yet is copied into the profile's
    own values (its ``sources`` into the profile's) and marked ``applied``. None when there is nothing to fold."""
    due = [c for c in pending_changes(profile) if c.from_ <= today.isoformat()]
    if not due:
        return None
    out = copy.deepcopy(profile)
    for c in due:
        _set_values(out, c)
    keys = {c.from_ for c in due}
    for c in out.history or []:
        if not c.applied and c.from_ in keys:
            c.applied = True
    return out


def change_values(c: M.ProfileChange) -> Dict[str, Any]:
    """What a change sets, as ``{"run.paces.<key>": "4:20", "hr.max": 182}`` (empty: it sets nothing)."""
    out: Dict[str, Any] = {}
    for path in change_paths():
        v: Any = c
        for part in path.split("."):
            v = getattr(v, part, None)
        if isinstance(v, dict):
            out.update({f"{path}.{k}": x for k, x in v.items()})
        elif v is not None:
            out[path] = v
    return out


def is_pace_change(c: M.ProfileChange) -> bool:
    """Whether the texts call ``c`` a pace change (QoL-16's words): yes, unless what it sets is another sport's (a new
    FTP), which they call new values."""
    own = [s for s in installed_sports() if getattr(c, s.key, None) is not None]
    return not own or any(s.profile_pace_keys() for s in own)
