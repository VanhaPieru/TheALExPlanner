"""Multisport sessions (WP17 M8, docs/sports/multisport.md#data, #actions-on-a-group, docs/sync.md#events): two to nine
sessions of one date and one time of day, done one after the other (a brick, a triathlon). Each leg stays a session of
its own sport; the optional key ``multi`` joins them (``alex.model.Multi``), and what belongs to the whole sits on leg
1.

Pure rules over sessions and plan days, no I/O; it names no sport (``SportModule.can_be_leg`` says which can be a leg).
``alex/ops.py`` keeps them on every write (``with_legs``, ``check_multi``), ``alex/multisport_ops.py`` makes, changes and
separates one.

A session and a plan day differ here by where they are: ``date`` and ``slot``, or ``week``, ``weekday`` and ``slot``
(``ON_CALENDAR``, ``IN_PLAN``). ``start`` (a session's) and ``race`` (a plan day's) are on leg 1 only, like the keys
``FIRST_ONLY`` of ``multi``.
"""
from __future__ import annotations

import copy
import dataclasses
import datetime as dt
import re
from dataclasses import dataclass, field
from typing import Any, Callable, Dict, Iterable, List, Mapping, Optional, Sequence, Tuple

from alex import model as M
from alex.messages import msg as _m
from alex.sports import get_sport
from alex.sports.base import sport_word
from alex.util import parse_mmss

MIN_LEGS, MAX_LEGS = 2, 9
ID_PREFIX = "ms_"
NAME_MAX = 60
KM_MIN, KM_MAX = 0.05, 20
#: The keys of ``multi`` that belong to the whole: on leg 1 only.
FIRST_ONLY = ("name", "transitions", "send_rest", "race")
#: Where the legs are, all the same.
ON_CALENDAR = ("date", "slot")
IN_PLAN = ("week", "weekday", "slot")
_GAP = re.compile(r"[0-5]?\d:[0-5]\d")
_TIME = re.compile(r"(\d{1,2}):([0-5]\d):([0-5]\d)")

Key = Callable[[Any], str]


# ============================================================================= the legs
def can_be_leg(sport: Optional[str]) -> bool:
    try:
        return bool(sport) and get_sport(sport).can_be_leg()
    except KeyError:
        return False


def _sport_name(sport: Optional[str]) -> str:
    try:
        return sport_word(sport, get_sport(sport).label())
    except KeyError:
        return sport_word(sport or "")


def legs_by_id(items: Iterable[Any]) -> Dict[str, List[Any]]:
    """The multisport sessions among ``items`` (sessions, or the days of one plan): id -> its legs in order."""
    out: Dict[str, List[Any]] = {}
    for x in items:
        if x.multi is not None:
            out.setdefault(x.multi.id, []).append(x)
    for legs in out.values():
        legs.sort(key=lambda x: x.multi.leg)
    return out


def legs_of(items: Iterable[Any], id_: Optional[str]) -> List[Any]:
    return legs_by_id(x for x in items if x.multi is not None and x.multi.id == id_).get(id_, []) if id_ else []


def new_id(first: str, taken: Iterable[str]) -> str:
    """A multisport session's id, from the (random) id of its first leg."""
    used = set(taken)
    tail = first.split("_", 1)[-1] or "0"
    id_, n = ID_PREFIX + tail, 2
    while id_ in used:
        id_, n = f"{ID_PREFIX}{tail}_{n}", n + 1
    return id_


# ----------------------------------------------------------------------------- a plan's and an applied plan's id
def applied(multi: Optional[M.Multi], instance: str) -> Optional[M.Multi]:
    """A plan day's ``multi`` as the session made from it holds it: always the same for one applied plan
    (sports/multisport.md#data)."""
    if multi is None or not instance:
        return copy.deepcopy(multi)
    return dataclasses.replace(multi, id=f"{multi.id}_{instance}")


def plan_id(id_: str, instance: Optional[str]) -> str:
    """The id in the plan of a session's multisport session (unchanged for one joined on the calendar)."""
    end = f"_{instance}"
    return id_[:-len(end)] if instance and id_.endswith(end) and len(id_) > len(end) + len(ID_PREFIX) else id_


def in_plan(multi: Any, from_plan: Any) -> Any:
    """A session's ``multi`` (model or plain dict) as its plan would hold it (``from_plan``: the session's, likewise)."""
    if multi is None:
        return None
    inst = from_plan.get("instance") if isinstance(from_plan, Mapping) else getattr(from_plan, "instance", None)
    if isinstance(multi, Mapping):
        return {**multi, "id": plan_id(str(multi.get("id") or ""), inst)}
    return dataclasses.replace(multi, id=plan_id(multi.id, inst))


# ============================================================================= kept true
def well_formed(legs: Sequence[Any]) -> bool:
    """Numbered 1 to n, two or more, and no transition after the last."""
    return (len(legs) >= MIN_LEGS and [x.multi.leg for x in legs] == list(range(1, len(legs) + 1))
            and legs[-1].multi.gap is None)


def number(legs: Sequence[Any], head: Any = None) -> None:
    """Numbers ``legs`` (in their order) 1 to n in place; one alone becomes a plain session. What belongs to the whole goes
    to the new leg 1: from ``head`` (the leg that had it, even one that is gone), else from whichever leg has it."""
    if not legs:
        return
    src = head if head is not None else next((x for x in legs if x.multi.leg == 1), legs[0])
    whole = {k: getattr(src.multi, k) for k in FIRST_ONLY} if src.multi is not None else {}
    lead = {k: getattr(src, k) or next((getattr(x, k) for x in legs if getattr(x, k)), None)
            for k in ("start", "race") if hasattr(src, k)}
    for i, x in enumerate(legs):
        x.multi = copy.copy(x.multi)
        x.multi.leg = i + 1
        for k in FIRST_ONLY:
            setattr(x.multi, k, whole.get(k) if i == 0 else None)
        for k, v in lead.items():
            setattr(x, k, v if i == 0 else None)
    legs[-1].multi.gap = None
    if len(legs) < MIN_LEGS:
        legs[0].multi = None


def settle(before: Mapping[str, Any], after: Dict[str, Any], place: Sequence[str],
           stays: Callable[[Any], bool] = lambda x: True, thaw: bool = False) -> List[str]:
    """Keeps every multisport session of ``before`` whole in ``after`` (id -> session or plan day, a gone one left out;
    changed in place): sports/multisport.md#actions-on-a-group. Returns the ids of the items it changed.

    - A leg moved (``place``): the ones that weren't take its new place. Legs sent to different places stay as they are,
      and the write is refused (``problems``).
    - A leg gone, or no longer joined: the others are numbered again, and what belongs to the whole goes to the new leg 1.
      One left alone is a plain session.
    - ``thaw``: a leg unfrozen unfreezes the others.
    - A distance of its own (``multi.km``) goes when its leg doesn't stay in the app any more (``stays``)."""
    changed: List[str] = []

    def where(x: Any) -> Tuple[Any, ...]:
        return tuple(getattr(x, k) for k in place)

    old_of = {i: x for i, x in before.items() if x.multi is not None}
    was_by = legs_by_id(old_of.values())
    ids = {id(x): i for i, x in old_of.items()}
    now_by: Dict[str, List[str]] = {}
    for i, x in after.items():
        if x.multi is not None:
            now_by.setdefault(x.multi.id, []).append(i)

    def touch(i: str) -> Any:
        x = copy.copy(after[i])
        after[i] = x
        if i not in changed:
            changed.append(i)
        return x

    for mid, was in was_by.items():
        was_ids = [ids[id(x)] for x in was]
        now = sorted(now_by.get(mid, []), key=lambda i: after[i].multi.leg)
        stayed = [i for i in now if i in old_of and old_of[i].multi.id == mid]
        if thaw and any(before[i].frozen and not after[i].frozen for i in stayed):
            for i in stayed:
                if after[i].frozen:
                    x = touch(i)
                    x.frozen, x.frozen_snapshot = False, None
        moved = {where(after[i]) for i in stayed if where(after[i]) != where(before[i])}
        if len(moved) == 1:
            to = moved.pop()
            for i in stayed:
                if where(after[i]) == where(before[i]) and not getattr(after[i], "frozen", False):
                    x = touch(i)
                    for k, v in zip(place, to):
                        setattr(x, k, v)
        if len(stayed) < len(was_ids) and now and not well_formed([after[i] for i in now]):
            legs = [touch(i) for i in now]
            head = was[0] if was_ids[0] not in stayed else None
            number(legs, head)
        for i in stayed:
            m = after[i].multi
            if m is not None and m.km is not None and m.km == before[i].multi.km and not stays(after[i]):
                x = touch(i)
                x.multi = copy.copy(m)
                x.multi.km = None
    return changed


def renumber_broken(items: Iterable[Any], ids: Iterable[str]) -> List[Any]:
    """The multisport sessions ``ids`` that lack a leg, numbered again (a plan day with no session on the calendar): copies
    of the legs that change."""
    wanted, out = set(ids), []
    for mid, legs in legs_by_id(items).items():
        if mid in wanted and not well_formed(legs):
            new = [copy.copy(x) for x in legs]
            number(new)
            out += new
    return out


# ----------------------------------------------------------------------------- copies
def split_copies(items: Sequence[Any], sources: Sequence[Any], place: Sequence[str], clone: Callable[[Any], Any],
                 id_of: Key, taken: Iterable[str]) -> List[Any]:
    """Copies of legs become multisport sessions of their own (sports/multisport.md#actions-on-a-group: a copy takes
    every leg, with a new id). ``items``: the copies, their ``multi`` still the source's, changed in place. ``sources``:
    what they may be copies of. The copies of one source in one place are one session; a leg that wasn't copied is added
    with ``clone`` (returned). One leg with nothing to join is a plain session."""
    groups: List[Tuple[Tuple[Any, ...], Dict[int, Any]]] = []
    for x in items:
        key = (x.multi.id, *(getattr(x, k) for k in place))
        group = next((g for k, g in groups if k == key and x.multi.leg not in g), None)
        if group is None:
            group = {}
            groups.append((key, group))
        group[x.multi.leg] = x
    from_ = legs_by_id(sources)
    used, added = set(taken) | set(from_), []
    for (mid, *where), group in groups:
        for src in from_.get(mid, []):
            if src.multi.leg not in group:
                x = clone(src)
                x.multi = copy.copy(src.multi)
                for k, v in zip(place, where):
                    setattr(x, k, v)
                group[src.multi.leg] = x
                added.append(x)
        legs = [group[n] for n in sorted(group)]
        id_ = new_id(id_of(legs[0]), used)
        used.add(id_)
        for x in legs:
            x.multi = copy.copy(x.multi)
            x.multi.id = id_
        number(legs)
    return added


# ============================================================================= the rules (sports/multisport.md#data)
def gap_seconds(value: Optional[str]) -> float:
    """A planned transition in seconds, 0 for none."""
    return float(parse_mmss(value) or 0) if value and _GAP.fullmatch(value) else 0.0


def time_seconds(value: Optional[str]) -> Optional[float]:
    """An expected time "h:mm:ss" in seconds, None for none."""
    m = _TIME.fullmatch(value or "")
    return float(int(m[1]) * 3600 + int(m[2]) * 60 + int(m[3])) if m else None


def problems(legs: Sequence[Any], place: Sequence[str], sport_of: Key,
             stays: Callable[[Any], bool]) -> List[Tuple[Any, str, str]]:
    """What is wrong with one multisport session: ``(leg, field, coded message)``. ``sport_of``: a leg's sport; ``stays``:
    whether it stays in the app."""
    first, out = legs[0], []
    if not MIN_LEGS <= len(legs) <= MAX_LEGS:
        out.append((first, "multi", _m("multisport.count", "a multisport session has {min} to {max} legs, not {count}",
                                       min=MIN_LEGS, max=MAX_LEGS, count=len(legs))))
    elif [x.multi.leg for x in legs] != list(range(1, len(legs) + 1)):
        out.append((first, "multi.leg", _m("multisport.order", "the legs of a multisport session are numbered 1 to {count}, "
                                           "not {legs}", count=len(legs), legs=", ".join(str(x.multi.leg) for x in legs))))
    for x in legs:
        if not can_be_leg(sport_of(x)):
            out.append((x, "sport", _m("multisport.sport", "{sport} can't be part of a multisport session: separate it "
                                       "first", sport=_sport_name(sport_of(x)))))
    for k in place:
        if len({getattr(x, k) for x in legs}) > 1:
            out.append((first, k, _m("multisport.slot", "the legs of a multisport session have the same time of day: "
                                     "change it first") if k == "slot" else
                        _m("multisport.day", "the legs of a multisport session are on the same day")))
            break
    for x in legs[1:]:
        for k in FIRST_ONLY:
            if getattr(x.multi, k) is not None:
                out.append((x, f"multi.{k}", _m("multisport.first_only", "'{key}' is for the whole: only the first leg has "
                                                "it", key=k)))
        if getattr(x, "start", None) is not None:
            out.append((x, "start", _m("multisport.start", "only the first leg of a multisport session has a start time")))
        if getattr(x, "race", None) is not None:
            out.append((x, "race", _m("multisport.race_first", "a race that is a multisport session is marked on its first "
                                      "leg")))
    if len(legs) >= MIN_LEGS and legs[-1].multi.gap is not None:
        out.append((legs[-1], "multi.gap", _m("multisport.last_gap", "the last leg has no transition after it")))
    for x in legs:
        m = x.multi
        if m.gap is not None and not _GAP.fullmatch(m.gap):
            out.append((x, "multi.gap", _m("multisport.gap", "a transition is m:ss, at most 59:59, got {value}",
                                           value=f'"{m.gap}"')))
        if m.time is not None and time_seconds(m.time) is None:
            out.append((x, "multi.time", _m("multisport.time", "a leg's time is h:mm:ss, got {value}", value=f'"{m.time}"')))
        if m.km is not None and not stays(x):
            out.append((x, "multi.km", _m("multisport.km_here", "only a leg that stays in the app has a distance here: the "
                                          "others have their own")))
        elif m.km is not None and not KM_MIN <= m.km <= KM_MAX:
            out.append((x, "multi.km", _m("multisport.km", "the distance is {min} to {max} km, got {value}", min=KM_MIN,
                                          max=KM_MAX, value=m.km)))
    if first.multi.name is not None and not 0 < len(first.multi.name.strip()) <= NAME_MAX:
        out.append((first, "multi.name", _m("multisport.name", "the name has 1 to {max} characters", max=NAME_MAX)))
    return out


# ============================================================================= the whole, for the screens and calendars
def bare(name: str, prefix: str) -> str:
    """A session's name without the Garmin prefix."""
    return name[len(prefix):] if prefix and name.startswith(prefix) else name


def title(first: M.Multi, names: Sequence[str]) -> str:
    """The name of the whole: its own, else its legs' (without the Garmin prefix)."""
    return first.name or " + ".join(names)


def total_seconds(legs: Sequence[Any], estimates: Sequence[Optional[float]]) -> float:
    """How long the whole lasts: each leg's expected time, else its estimate, and the planned transitions."""
    return sum((time_seconds(x.multi.time) or float(s or 0)) + gap_seconds(x.multi.gap) for x, s in zip(legs, estimates))


def stays_in_app(first: M.Multi, stay: Sequence[bool]) -> bool:
    """Whether nothing of it goes to Garmin (sports/multisport.md#data; ``stay``: per leg, whether it stays in the app):
    with a leg in open water, unless the athlete asks for the others."""
    return all(stay) or (any(stay) and not first.send_rest)


@dataclass
class WholeDay:
    """A multisport session as one calendar event, with the attributes of a resolved day that
    ``alex/event_text.py``, ``alex/ics.py`` and ``alex/google_sync.py`` read. ``parts``: its legs' days, in order."""
    parts: List[Any] = field(default_factory=list)

    @property
    def entry(self) -> Any:
        return self.parts[0].entry

    @property
    def sport(self) -> Any:
        return self.parts[0].sport

    @property
    def date(self) -> dt.date:
        return self.parts[0].date

    @property
    def duration_s(self) -> float:
        return total_seconds([d.entry for d in self.parts], [getattr(d, "duration_s", None) for d in self.parts])


def event_days(days: Iterable[Any]) -> List[Any]:
    """The days one event each: the legs of a multisport session as one ``WholeDay``, at its first leg's place."""
    out: List[Any] = []
    whole: Dict[str, WholeDay] = {}
    for d in days:
        multi = getattr(d.entry, "multi", None)
        if multi is None:
            out.append(d)
        elif multi.id in whole:
            whole[multi.id].parts.append(d)
        else:
            whole[multi.id] = WholeDay([d])
            out.append(whole[multi.id])
    return out
