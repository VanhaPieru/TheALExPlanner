"""A multisport session on Garmin (WP17 M8, docs/sports/multisport.md#data, docs/garmin-format.md#multisport): its legs'
own payloads joined into one workout of the sport ``multi_sport``, one segment per leg, and such a workout read back leg
by leg.

Pure, no I/O; it names no sport. The engine builds each leg as a session of its own; ``whole_of`` says what goes to Garmin of
one multisport session: the joined workout, one leg alone under the whole's name (open water and one other, ``send_rest``),
nothing because it stays in the app, or nothing for a reason. ``Joined`` stands for the whole, or for that one leg, where a push,
the count of what isn't on Garmin and the export read a resolved day.
"""
from __future__ import annotations

import copy
import datetime as dt
import hashlib
import json
from dataclasses import dataclass, field
from typing import Any, Callable, Dict, Iterable, List, Mapping, Optional, Sequence, Set, Tuple

from alex import model as M
from alex import multisport as MS
from alex.engine import DESCRIPTION_MAX
from alex.messages import msg as _m
from alex.sports import get_sport
from alex.sports.base import labelled

SPORT_KEY = "multi_sport"
SPORT_TYPE = {"sportTypeId": 10, "sportTypeKey": SPORT_KEY, "displayOrder": 5}
#: What every payload has; its other fields are the sport's own (a pool): they go on the leg's segment and on the workout.
COMMON = ("workoutName", "description", "sportType", "estimatedDurationInSecs", "workoutSegments")
#: Fields of the sport's own that say something of the leg only.
OF_THE_LEG = ("estimatedDistanceInMeters",)
#: The pool of a workout read back: on the workout, and on the segment only when Garmin's website made it.
POOL = ("poolLength", "poolLengthUnit")

Built = Tuple[Any, Dict[str, Any], str]                 # (day-like, payload, version)


# ============================================================================= payloads
def _numbered(steps: Iterable[Dict[str, Any]], order: List[int], groups: List[int],
              parent: Optional[int] = None) -> List[Dict[str, Any]]:
    """Copies of ``steps`` numbered on from ``order`` (steps, repeats counted) and ``groups`` (repeats)."""
    out = []
    for step in steps:
        st = {k: v if k == "workoutSteps" else copy.deepcopy(v) for k, v in step.items()}
        order[0] += 1
        st["stepOrder"] = order[0]
        if "workoutSteps" in st:
            groups[0] += 1
            st["childStepId"] = groups[0]
            st["workoutSteps"] = _numbered(st["workoutSteps"] or [], order, groups, groups[0])
        elif parent is not None:
            st["childStepId"] = parent
        out.append(st)
    return out


def join(name: str, legs: Sequence[Tuple[Any, Dict[str, Any]]], transitions: bool, tag: str) -> Tuple[Dict[str, Any], str]:
    """One multisport workout of the legs' own payloads, in order, and its version. ``legs``: (day-like, payload); of the day,
    its sport and description are read. The planned transitions aren't in it."""
    order, groups, seconds = [0], [0], 0
    segments: List[Dict[str, Any]] = []
    extras: Dict[str, Any] = {}
    texts: List[str] = []
    for day, payload in legs:
        own = {k: copy.deepcopy(v) for k, v in payload.items() if k not in COMMON}
        for seg in payload["workoutSegments"]:
            segments.append({"segmentOrder": len(segments) + 1, "sportType": copy.deepcopy(seg["sportType"]), **own,
                             "workoutSteps": _numbered(seg["workoutSteps"], order, groups)})
        extras.update({k: v for k, v in own.items() if k not in OF_THE_LEG})
        seconds += int(payload.get("estimatedDurationInSecs") or 0)
        text = (day.description or "").strip()
        if text:
            texts.append(f"{day.sport.label()}\n{text}")
    desc = "\n\n".join(texts)
    out = {"workoutName": name, "description": desc, "sportType": dict(SPORT_TYPE), "estimatedDurationInSecs": seconds,
           "isSessionTransitionEnabled": transitions, "workoutSegments": segments, **extras}
    version = hashlib.sha1(json.dumps(out, sort_keys=True).encode()).hexdigest()[:8]        # as ``Engine.payload``
    tagline = f"[{tag}:{version}]"
    out["description"] = (desc[:DESCRIPTION_MAX - len(tagline) - 2] + "\n\n" + tagline) if desc else tagline
    return out, version


def renamed(payload: Dict[str, Any], version: str, name: str, tag: str) -> Tuple[Dict[str, Any], str]:
    """A leg's own payload and version under another name (themselves when it is the name they have)."""
    if name == payload["workoutName"]:
        return payload, version
    new = hashlib.sha1(json.dumps([name, version]).encode()).hexdigest()[:8]
    text = payload["description"].replace(f"[{tag}:{version}]", f"[{tag}:{new}]")
    return {**payload, "workoutName": name, "description": text}, new


def split(payload: Mapping[str, Any]) -> List[Dict[str, Any]]:
    """A multisport workout (ours or Garmin's) as one workout per segment, each numbered from 1: what ``join`` was given,
    but for the texts and the times."""
    out = []
    for seg in payload.get("workoutSegments") or []:
        own = {k: copy.deepcopy(v) for k, v in seg.items() if k not in ("segmentOrder", "sportType", "workoutSteps")
               and k not in COMMON and v is not None}
        out.append({"workoutName": payload.get("workoutName"), "description": None,
                    "sportType": copy.deepcopy(seg.get("sportType")),
                    "estimatedDurationInSecs": seg.get("estimatedDurationInSecs") or 0,
                    "workoutSegments": [{"segmentOrder": 1, "sportType": copy.deepcopy(seg.get("sportType")),
                                         "workoutSteps": _numbered(seg.get("workoutSteps") or [], [0], [0])}], **own})
    return out


def is_multisport(detail: Any) -> bool:
    sport = detail.get("sportType") if isinstance(detail, Mapping) else None
    return isinstance(sport, Mapping) and sport.get("sportTypeKey") == SPORT_KEY


def read_legs(detail: Mapping[str, Any], read: Callable[[Dict[str, Any]], Any]) -> List[Tuple[Optional[str], Any]]:
    """(Garmin's sport key, ``read`` of the leg) per leg of a workout read back, each leg given to ``read`` as a workout of its
    sport alone, with the pool of the whole."""
    pool = {k: detail[k] for k in POOL if detail.get(k) is not None}
    return [((part["sportType"] or {}).get("sportTypeKey"), read({**pool, **part})) for part in split(detail)]


# ============================================================================= what goes to Garmin of one session
class JoinedSport:
    """What a push asks of a sport, for the whole: it never stops the others and has nothing of its own to check."""
    key = SPORT_KEY

    def stops_the_rest(self) -> bool:
        return False

    def uses_exercises(self) -> bool:
        return False

    def garmin_blocker(self, day: Any, known: Any = None) -> Optional[str]:
        return None


@dataclass
class Joined:
    """The legs sent as one workout, with the attributes of a resolved day a push reads. Its ``entry`` is the first leg
    sent: that one stands for the whole on Garmin's calendar. One leg alone is a workout of its sport, but goes for the whole
    too: under its name, never stopping the others for it."""
    name: str
    parts: List[Built]
    sport: Any = field(default_factory=JoinedSport)

    @property
    def entry(self) -> M.CalendarEntry:
        return self.parts[0][0].entry

    @property
    def date(self) -> dt.date:
        return self.parts[0][0].date

    @property
    def period(self) -> int:
        return getattr(self.parts[0][0], "period", 0)

    @property
    def link(self) -> Optional[M.GarminLink]:
        """The link of the first leg that was sent for a multisport session."""
        return next((g for g in (d.entry.garmin for d, _p, _v in self.parts) if g is not None and g.multi_hash), None)


@dataclass
class Whole:
    """What goes to Garmin of one multisport session. ``day`` None: nothing, as it ``stays`` in the app or for the reason
    ``why`` (``stops``: a leg can't be built, and its sport stops the push of the rest)."""
    legs: List[M.CalendarEntry]
    name: str
    stays: bool = False
    why: Optional[str] = None
    stops: bool = False
    day: Any = None
    payload: Optional[Dict[str, Any]] = None
    version: Optional[str] = None
    sent: List[str] = field(default_factory=list)             # the ids of the legs that go

    @property
    def ids(self) -> List[str]:
        return [e.id for e in self.legs]


def whole_of(legs: Sequence[M.CalendarEntry], built: Mapping[str, Built], failed: Mapping[str, str],
             stays: Callable[[M.CalendarEntry], bool], blocker: Callable[[Any], Optional[str]],
             name_of: Callable[[M.CalendarEntry], str], settings: M.Settings) -> Whole:
    """The whole as Garmin gets it. ``legs``: all of them, in order; ``built`` / ``failed``: per session id, the leg as
    a session of its own, or why it can't be built; ``stays``: whether it stays in the app; ``blocker``: why its sport
    can't send it; ``name_of``:
    the name of a leg that isn't built."""
    legs = list(legs)
    prefix, first = settings.garmin_prefix or "", legs[0].multi

    def names(es: Sequence[M.CalendarEntry]) -> str:
        return prefix + MS.title(first, [MS.bare(built[e.id][0].name if e.id in built else name_of(e), prefix) for e in es])
    stay = [stays(e) for e in legs]
    if MS.stays_in_app(first, stay):
        return Whole(legs, names(legs), stays=True)
    send = [e for e, s in zip(legs, stay) if not s]
    out = Whole(legs, names(send), sent=[e.id for e in send])
    if any(e.frozen for e in legs) and not all(e.frozen for e in legs):
        out.why = _m("multisport.partly_frozen", "some of its legs are frozen and others aren't: unfreeze it first")
        return out
    for e in send:
        why = failed.get(e.id) or (None if e.frozen else blocker(built[e.id][0]))
        if why:
            out.why = labelled(MS.bare(name_of(e) if e.id in failed else built[e.id][0].name, prefix), why)
            out.stops = e.id in failed and get_sport(e.sport).stops_the_rest()
            return out
    parts = [built[e.id] for e in send]
    out.day = Joined(out.name, parts)
    if len(parts) == 1:                                         # an ordinary workout of its sport
        out.payload, out.version = renamed(*parts[0][1:], out.name, settings.garmin_tag)
        return out
    by_sport: Dict[str, List[Dict[str, Any]]] = {}
    for d, payload, _v in parts:
        by_sport.setdefault(d.sport.key, []).append({k: v for k, v in payload.items() if k not in COMMON})
    out.why = next((why for d, _p, _v in parts if (why := d.sport.legs_clash(by_sport[d.sport.key]))), None)
    if out.why:
        out.day = None
        return out
    out.payload, out.version = join(out.name, [(d, p) for d, p, _v in parts], first.transitions is not False,
                                    settings.garmin_tag)
    return out


def wholes(ws: M.Workspace, built: Mapping[str, Built], failed: Mapping[str, str],
           stays: Callable[[M.CalendarEntry], bool], blocker: Callable[[Any], Optional[str]]) -> List[Whole]:
    """``whole_of`` each multisport session of the calendar whose legs are all in ``built`` or ``failed``."""
    return [whole_of(legs, built, failed, stays, blocker, lambda e: session_name(ws, e), ws.settings)
            for legs in MS.legs_by_id(ws.calendar).values() if all(e.id in built or e.id in failed for e in legs)]


def session_name(ws: M.Workspace, e: M.CalendarEntry) -> str:
    """The name to show for a session the engine can't build: what Garmin has it under, else its workout's."""
    snap = e.garmin.pushed_snapshot if e.garmin else None
    if snap and snap.name:
        return snap.name
    return (ws.settings.garmin_prefix or "") + next((w.name for w in ws.workouts if w.id == e.workout), e.workout)


# ============================================================================= the links
def item_of(g: M.GarminLink) -> Tuple[int, Optional[int]]:
    return g.workout_id, g.calendar_item_id


def holders(calendar: Iterable[M.CalendarEntry]) -> Dict[Tuple[int, Optional[int]], Set[str]]:
    """The live sessions linked to each multisport workout on Garmin's calendar."""
    out: Dict[Tuple[int, Optional[int]], Set[str]] = {}
    for e in calendar:
        if e.garmin is not None and e.garmin.multi_hash and not e.frozen:
            out.setdefault(item_of(e.garmin), set()).add(e.id)
    return out


def links_kept(legs: Sequence[M.CalendarEntry], held: Mapping[Tuple[int, Optional[int]], Set[str]]) -> List[M.GarminLink]:
    """What Garmin has of sessions a push leaves out (a plain one, or the legs of a whole) and that stays there as it was
    sent. A multisport workout stays only for the same multisport session, never for one leg that left it."""
    ids = {e.id for e in legs}
    return [e.garmin for e in legs if e.garmin is not None and e.garmin.workout_id
            and (not e.garmin.multi_hash or (e.multi is not None and held.get(item_of(e.garmin), set()) <= ids))]


def up_to_date(day: Any, version: str, whole: Optional[Whole] = None) -> bool:
    """Whether Garmin has ``day`` as it is now: the pushed version, date and name. Of a whole: on every leg sent, the
    same calendar item, and on no other leg."""
    entries = [d.entry for d, _p, _v in day.parts] if isinstance(day, Joined) else [day.entry]
    links = [e.garmin for e in entries]
    if whole is not None and any(e.garmin is not None and e.garmin.workout_id for e in whole.legs if e.id not in whole.sent):
        return False
    return (all(g is not None and g.workout_id and g.sent_version == version and g.sent_name == day.name
                and g.pushed_snapshot and g.pushed_snapshot.date == e.date for e, g in zip(entries, links))
            and len({item_of(g) for g in links}) == 1)


def on_garmin(w: Whole) -> Tuple[Optional[str], bool]:
    """The version of what goes to Garmin of a whole (None when nothing does), and whether Garmin has it as it is now. A frozen
    one: what was sent."""
    if w.day is None:
        return None, False
    if not w.legs[0].frozen:
        return w.version, up_to_date(w.day, w.version, w)
    links = [e.garmin for e in w.legs if e.id in w.sent]
    if all(g is not None and g.workout_id for g in links) and len({item_of(g) for g in links}) == 1:
        return links[0].sent_version, True
    return w.version, False
