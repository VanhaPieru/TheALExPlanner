"""QoL-18 B3 (docs/planned-vs-done.md#matching, #status, D-W265, D-W266, D-W268): which completed activity is which
planned session, and the statuses and totals computed from the links. Pure: no I/O, no clock (the caller passes today),
no Garmin. ``alex/activities_read.py`` calls ``match`` at the end of a read and writes the links it returns as part of
the read's one system change.

Rules (planned-vs-done.md#matching), in order, over the **open** sessions (no ``actual`` at all) and the **free**
activities (an installed sport accepts their type, planned-vs-done.md#matching; not linked to any session; not in
``garmin_sync.activities_unlinked``):

1. **Same Garmin workout**: the activity's ``workout_id`` (the list row's ``workoutId``, garmin-format.md#activities) is
   the ``garmin.workout_id`` push stored on the session. Same day first (for every activity), then ±1 day; one Garmin
   workout serves several days, so the date still counts. A day early: only once the session's day is over, as in rule 3
   (``_too_soon``).
2. **Same day, same sport.** One and one: linked. Doubles (D-W190): sessions in slot order (am, none, pm) paired with
   activities in start order when the counts are equal and a slot is set; otherwise the pairing with the smallest total
   distance gap (a 6 km shakeout and a 16 km run are never crossed). Extra activities stay free; extra sessions stay open.
3. **A day off**: a free activity on a day with no open session of its sport links to an open session the day before or
   after when its distance is within 30 % of the plan ("a day early / late", ``shift_days``). Only to a session whose day
   is over (dated before today): a run on a rest day is not taken for tomorrow's session before tomorrow has had its
   chance (a choice of B3). Never to a leg recorded as one (below).
4. The rest: **extra** (an accepted sport) or **other** (``activity_status``), computed, never stored.

Never auto-linked: an activity in ``activities_unlinked``; a session with any ``actual`` (a manual link, "not done", or an
earlier auto link: a re-read never moves a link). Frozen sessions are matched like the others: a link writes ``actual``
only, never the workout, ``frozen`` or ``frozen_snapshot`` (architecture.md#frozen-past-days, D-W266).

**A multisport session** (WP17 M8, docs/planned-vs-done.md#multisport) links leg by leg, by the same rules; its legs
are done one after the other, so the activities they get are given to them in that order. The watch may instead record the
whole as one activity (``WHOLE_ACTIVITY``), which no sport accepts: nothing links to it, and its legs without a link are
"recorded_as_one", never "missed" (``recorded_whole``). What such an activity holds is not read yet (step T5).
"""
from __future__ import annotations

import datetime as dt
import itertools
import math
from dataclasses import dataclass
from typing import Any, Callable, Dict, Iterable, List, Optional, Sequence, Set, Tuple

from alex import model as M
from alex.messages import msg as _m          # QoL-17: coded messages (language-and-units.md#api-messages)
from alex.sports import counts_km, get_sport, sport_for_activity
from alex.util import parse_hmm

#: D-W268 / Q3: a linked session is "done" when its distance is within ±10 % of the plan or 0.5 km (the larger).
DONE_PCT = 0.10
DONE_KM = 0.5
#: Rule 3 (Q4): a run a day early or late links when its distance is within 30 % of the plan.
DAY_OFF_PCT = 0.30
#: D-W190: the order of a day's sessions.
SLOT_ORDER = {"am": 0, None: 1, "pm": 2}
#: Above this many pairings a day's sessions and activities are paired greedily (never in practice: 2-3 a day).
MAX_PAIRINGS = 5040

#: The type of an activity that is a whole multisport session, from the name of its workouts' sport: nobody has seen a real
#: one yet. If ``dev/garmin_probe.py --type multi_sport`` says another word, this is the only place to change.
WHOLE_ACTIVITY = "multi_sport"

#: The athlete's enabled sports (``alex.sports.enabled_keys(ws.profile)``, D-W356); None = the default sports.
Sports = Optional[Sequence[str]]

STATUSES = ("done", "short", "long", "missed", "recorded_as_one", "extra", "other")


@dataclass(frozen=True)
class Link:
    """One auto link: ``shift_days`` = the activity's day - the session's day (-1 a day early, +1 a day late)."""
    entry_id: str
    activity_id: int
    shift_days: int
    rule: int


# ============================================================================= small helpers
def activity_day(row: Dict[str, Any]) -> Optional[str]:
    """The activity's day: the local date of its start (planned-vs-done.md#matching)."""
    s = row.get("start_local")
    return s[:10] if isinstance(s, str) and len(s) >= 10 else None


def activity_sport(row: Dict[str, Any], sports: Sports = None) -> Optional[str]:
    """The one of ``sports`` (the athlete's enabled ones) that accepts the activity's type
    (planned-vs-done.md#matching), or None (an "other" activity)."""
    return sport_for_activity(row.get("type"), sports)


def activity_km(row: Dict[str, Any]) -> Optional[float]:
    m = row.get("distance_m")
    return m / 1000 if isinstance(m, (int, float)) and not isinstance(m, bool) else None


def planned_km(entry: M.CalendarEntry) -> Optional[float]:
    """The session's planned distance: the frozen snapshot's on a frozen day (what the plan said then), else ``km``."""
    snap = entry.frozen_snapshot
    if entry.frozen and snap is not None and snap.km:
        return float(snap.km)
    return float(entry.km) if entry.km else None


def _module(key: str) -> Any:
    """The sport's module, None for a sport the app doesn't have."""
    try:
        return get_sport(key)
    except KeyError:
        return None


def compares_estimate(entry: M.CalendarEntry) -> bool:
    """Whether the session is compared by a distance that only its steps give (a sport that ``measures_distance`` without
    being sized by one)."""
    sport = _module(entry.sport)
    return sport is not None and sport.measures_distance() and not counts_km(entry.sport) and not planned_km(entry)


def compared_km(entry: M.CalendarEntry, est_km: Optional[float] = None) -> Optional[float]:
    """The planned distance a done session is compared with: ``planned_km`` (what was sent to Garmin, for a session
    edited since: the watch had that), else, when ``compares_estimate``, what its steps add up to: the frozen
    snapshot's, or ``est_km``, the caller's (None: unknown). None: by time."""
    if not compares_estimate(entry):
        km, sent = planned_km(entry), None if entry.frozen else _kept(entry)
        return float(sent.est_km) if km and sent is not None and sent.est_km else km
    snap = entry.frozen_snapshot
    return (snap.est_km if entry.frozen and snap is not None and snap.est_km else est_km) or None


def _kept(entry: M.CalendarEntry) -> Any:
    """What the session was when it froze, or when it was sent to Garmin (None: neither, or corrected since)."""
    if entry.frozen and entry.frozen_snapshot is not None:
        return entry.frozen_snapshot
    return entry.garmin.pushed_snapshot if entry.garmin is not None and not entry.corrected else None


def planned_s(entry: M.CalendarEntry) -> Optional[float]:
    """The planned seconds of a session sized by a time (``duration``; as it was sent, when it was edited since), else
    None."""
    try:
        typed, kept = parse_hmm(entry.duration), _kept(entry)
    except ValueError:
        return None
    return kept.duration_s if typed and kept is not None and kept.duration_s else typed


def is_linked(actual: Optional[M.Actual]) -> bool:
    """A link to an activity (auto or manual); "not done" (``match: none``, id 0) is not one."""
    return actual is not None and bool(actual.activity_id) and actual.match != "none"


def _date(s: Any) -> Optional[dt.date]:
    try:
        return dt.date.fromisoformat(str(s)[:10])
    except ValueError:
        return None


def _shift(entry: M.CalendarEntry, row: Dict[str, Any]) -> int:
    return (_date(activity_day(row)) - _date(entry.date)).days


def _too_soon(entry: M.CalendarEntry, row: Dict[str, Any], today: dt.date) -> bool:
    """The activity is of a day before the session's, and that day isn't over: the session still has its chance."""
    return _shift(entry, row) < 0 and _date(entry.date) >= today


def day_places(entries: Sequence[M.CalendarEntry]) -> Dict[str, Tuple[int, int]]:
    """Each session's place among those of its day and slot: its own in the file; the legs of a multisport session in their
    order, at the place of the first of them."""
    at: Dict[str, int] = {}
    for k, e in enumerate(entries):
        if e.multi is not None:
            at.setdefault(e.multi.id, k)
    return {e.id: (k, 0) if e.multi is None else (at[e.multi.id], e.multi.leg) for k, e in enumerate(entries)}


def recorded_whole(entries: Iterable[M.CalendarEntry], rows: Iterable[Dict[str, Any]], today: dt.date) -> Set[str]:
    """The sessions that are a leg of a multisport session the watch recorded as one activity (``WHOLE_ACTIVITY``): those of
    the activity's day; with none that day, those of the day before or after with the same Garmin workout, when the
    activity says which it was (the day after, only once it is over on ``today``). Two multisport sessions on that day: both, as nothing tells them apart."""
    legs = [e for e in entries if e.multi is not None and _date(e.date)]
    out: Set[str] = set()
    for r in rows if legs else ():
        if r.get("type") != WHOLE_ACTIVITY or not _date(activity_day(r)):
            continue
        wid = r.get("workout_id")
        out |= ({e.id for e in legs if _shift(e, r) == 0}
                or {e.id for e in legs if wid and abs(_shift(e, r)) == 1 and e.garmin is not None
                    and e.garmin.workout_id == wid and not _too_soon(e, r, today)})
    return out


#: What the steps of a session add up to, ``(seconds, km)``, for one that ``compares_estimate``.
Estimates = Optional[Callable[[M.CalendarEntry], Tuple[Optional[float], Optional[float]]]]


def _planned(entry: M.CalendarEntry, estimate: Estimates = None) -> Tuple[Optional[float], Optional[float]]:
    """``(seconds, km)`` the session was planned for: one of them, or none. One that ``compares_estimate`` is what its
    steps add up to, whatever ``duration`` it still has (``SportModule.ignores_size``)."""
    sec = planned_s(entry)
    if estimate is not None and compares_estimate(entry):
        est, km = estimate(entry)
        km = compared_km(entry, km)
        return (None, km) if km else (est or sec, None)
    return (sec, None) if sec else (None, compared_km(entry))


def _gap(entry: M.CalendarEntry, row: Dict[str, Any], estimate: Estimates = None) -> float:
    """How far the activity is from the plan: in km, or in hours for a session sized by a time."""
    sec, km = _planned(entry, estimate)
    if sec:
        return abs(sec - (row.get("duration_s") or 0.0)) / 3600
    return abs((km or 0.0) - (activity_km(row) or 0.0))


# ============================================================================= matching
def match(entries: Sequence[M.CalendarEntry], rows: Iterable[Dict[str, Any]], *, today: dt.date,
          unlinked: Iterable[int] = (), sports: Sports = None, estimate: Estimates = None) -> List[Link]:
    """The auto links to add (planned-vs-done.md#matching) for ``entries`` (the calendar as it is) and ``rows`` (index
    rows: ``id``, ``type``, ``start_local``, ``distance_m``, ``duration_s``, ``workout_id``), among the activities of
    ``sports``. ``estimate``: see ``Estimates``. Deterministic; an empty list when nothing new links."""
    rows = list(rows)
    order = day_places(entries)
    whole = recorded_whole(entries, rows, today)
    taken = {e.actual.activity_id for e in entries if e.actual is not None and e.actual.activity_id}
    skip = {int(i) for i in unlinked} | taken
    acts = sorted((r for r in rows if isinstance(r.get("id"), int) and r["id"] not in skip and activity_day(r)
                   and _date(activity_day(r)) and activity_sport(r, sports)),
                  key=lambda r: (r.get("start_local") or "", r["id"]))
    sessions = [e for e in entries if e.actual is None and _date(e.date) and _module(e.sport) is not None]
    used_a: Set[int] = set()
    used_e: Set[str] = set()
    links: List[Link] = []

    def link(e: M.CalendarEntry, r: Dict[str, Any], rule: int) -> None:
        links.append(Link(e.id, r["id"], _shift(e, r), rule))
        used_a.add(r["id"])
        used_e.add(e.id)

    def free_acts() -> List[Dict[str, Any]]:
        return [r for r in acts if r["id"] not in used_a]

    def open_sessions() -> List[M.CalendarEntry]:
        return [e for e in sessions if e.id not in used_e]

    def day_key(e: M.CalendarEntry) -> Tuple[int, Tuple[int, int]]:
        return SLOT_ORDER.get(e.slot, 1), order[e.id]

    # ---- rule 1: the Garmin workout push stored on the session, same day first, then one day off
    for max_shift in (0, 1):
        for r in free_acts():
            wid = r.get("workout_id")
            if not wid:
                continue
            cands = [e for e in open_sessions() if e.garmin is not None and e.garmin.workout_id == wid
                     and e.sport == activity_sport(r, sports) and abs(_shift(e, r)) <= max_shift
                     and not _too_soon(e, r, today)]
            if cands:
                # a day late (the session before) before a day early; then the closest distance, then the day's order
                link(min(cands, key=lambda e: (abs(_shift(e, r)), _shift(e, r) < 0, _gap(e, r, estimate), e.date,
                                               day_key(e))), r, 1)

    # ---- rule 2: same day, same sport
    by_day: Dict[Tuple[str, str], List[M.CalendarEntry]] = {}
    for e in open_sessions():
        by_day.setdefault((e.date[:10], e.sport), []).append(e)
    acts_by_day: Dict[Tuple[str, str], List[Dict[str, Any]]] = {}
    for r in free_acts():
        acts_by_day.setdefault((activity_day(r), activity_sport(r, sports)), []).append(r)
    for key in sorted(set(by_day) & set(acts_by_day)):
        ss = sorted(by_day[key], key=day_key)
        for e, r in _pair(ss, acts_by_day[key], estimate):
            link(e, r, 2)

    # ---- rule 3: a day early or late, within 30 % of the plan, to a session whose day is over
    open_days = {(e.date[:10], e.sport) for e in open_sessions()}
    cands3 = []
    for r in free_acts():
        d, sport = _date(activity_day(r)), activity_sport(r, sports)
        if (d.isoformat(), sport) in open_days:
            continue
        for e in open_sessions():
            sd = _date(e.date)
            if e.sport != sport or e.id in whole:             # recorded as one: this activity isn't that leg
                continue
            by_time, plan = _planned(e, estimate)
            done = activity_km(r)
            if by_time:                                      # sized by a time: compare that
                plan, done = by_time, r.get("duration_s")
            if abs((d - sd).days) != 1 or sd >= today or not plan or done is None:
                continue
            rel = abs(done - plan) / plan
            if rel <= DAY_OFF_PCT + 1e-9:
                cands3.append((rel, (d - sd).days < 0, r.get("start_local") or "", order[e.id], e, r))
    for rel, _, _, _, e, r in sorted(cands3, key=lambda c: c[:4]):
        if e.id not in used_e and r["id"] not in used_a:
            link(e, r, 3)
    return _legs_in_order(links, sessions, acts)


def _legs_in_order(links: List[Link], sessions: Sequence[M.CalendarEntry], acts: Sequence[Dict[str, Any]]) -> List[Link]:
    """``links`` with the activities of a multisport session's legs of one sport given to them in the order they were done
    (the two runs of a duathlon), whatever their distances; the other links as they are."""
    entry, row = {e.id: e for e in sessions}, {r["id"]: r for r in acts}          # acts: in start order
    started = {i: k for k, i in enumerate(row)}
    groups: Dict[Tuple[str, str], List[int]] = {}
    for k, ln in enumerate(links):
        e = entry[ln.entry_id]
        if e.multi is not None:
            groups.setdefault((e.multi.id, e.sport), []).append(k)
    out = list(links)
    for ks in groups.values():
        legs = sorted((entry[links[k].entry_id] for k in ks), key=lambda e: e.multi.leg)
        for e, ln in zip(legs, sorted((links[k] for k in ks), key=lambda x: started[x.activity_id])):
            out[next(k for k in ks if links[k].entry_id == e.id)] = Link(e.id, ln.activity_id, _shift(e, row[ln.activity_id]),
                                                                         ln.rule)
    return out


def _pair(ss: List[M.CalendarEntry], acts: List[Dict[str, Any]],
          estimate: Estimates = None) -> List[Tuple[M.CalendarEntry, Dict[str, Any]]]:
    """A day's open sessions (in slot order) and free activities (in start order) of one sport, paired (rule 2)."""
    if len(ss) == 1 and len(acts) == 1:
        return [(ss[0], acts[0])]
    slotted = len(ss) == len(acts) and any(e.slot in ("am", "pm") for e in ss)
    n, k = (len(acts), len(ss)) if len(ss) <= len(acts) else (len(ss), len(acts))
    if math.perm(n, k) > MAX_PAIRINGS:                         # greedy: the smallest gap first
        out, used_s, used_a = [], set(), set()
        for g, i, j in sorted((_gap(e, r, estimate), i, j) for i, e in enumerate(ss) for j, r in enumerate(acts)):
            if i not in used_s and j not in used_a:
                out.append((i, j))
                used_s.add(i)
                used_a.add(j)
        return [(ss[i], acts[j]) for i, j in sorted(out)]
    best: Optional[Tuple[Any, List[Tuple[int, int]]]] = None
    for combo in itertools.permutations(range(n), k):
        pairs = sorted(((i, combo[i]) for i in range(k)) if len(ss) <= len(acts) else ((combo[j], j) for j in range(k)))
        gap = round(sum(_gap(ss[i], acts[j], estimate) for i, j in pairs), 6)
        crossed = sum(1 for (i1, j1), (i2, j2) in itertools.combinations(pairs, 2) if (i1 < i2) != (j1 < j2))
        cost = (crossed, gap) if slotted else (gap, crossed)
        if best is None or cost < best[0]:
            best = (cost, pairs)
    return [(ss[i], acts[j]) for i, j in best[1]] if best else []


def km_decimals(sport: Optional[str]) -> int:
    """How precisely a sport's done km are kept (``SportModule.distance_decimals``)."""
    module = _module(sport) if sport else None
    return 2 if module is None else module.distance_decimals()


def headline(row: Dict[str, Any], sport: Optional[str] = None) -> Dict[str, Any]:
    """The headline fields of ``actual`` an index row gives (planned-vs-done.md#matching): start, type, km, time,
    average HR, and the sets and reps of an activity that counts them (WP17), which then has a distance only when there
    is one. ``sport``: the session's, for the decimals of the km."""
    km, dur, hr = row.get("distance_m"), row.get("duration_s"), row.get("avg_hr")
    if not km and row.get("sets"):
        km = None
    return {"start_time": row.get("start_local"), "type": row.get("type"),
            "distance_km": round(km / 1000, km_decimals(sport)) if isinstance(km, (int, float)) else None,
            "duration_s": round(dur) if isinstance(dur, (int, float)) else None,
            "avg_hr": int(round(hr)) if isinstance(hr, (int, float)) else None,
            "sets": row.get("sets"), "reps": row.get("reps")}


def actual_for(link: Link, row: Dict[str, Any], linked_at: str, sport: Optional[str] = None) -> M.Actual:
    """The ``actual`` an auto link writes (planned-vs-done.md#matching): the link, how it was made, and the headline of
    the index row."""
    return M.Actual(activity_id=int(link.activity_id), match="auto", linked_at=linked_at, **headline(row, sport),
                    shift_days=int(link.shift_days))


# ============================================================================= statuses (D-W268), computed
def compare(done_km: Optional[float], plan_km: Optional[float], done_s: Optional[float] = None,
            plan_s: Optional[float] = None, floor_km: float = DONE_KM) -> str:
    """``done`` | ``short`` | ``long`` for a linked session: distance within ±10 % or ``floor_km`` (the larger) of the plan;
    a session without a planned distance compares time with its estimate (±10 %); with neither, ``done``."""
    if plan_km and done_km is not None:
        tol = max(DONE_PCT * plan_km, floor_km)
        diff = round(done_km - plan_km, 6)
    elif plan_s and done_s is not None:
        tol = DONE_PCT * plan_s
        diff = round(done_s - plan_s, 6)
    else:
        return "done"
    tol = round(tol, 6)
    return "short" if diff < -tol else "long" if diff > tol else "done"


ReadRange = Optional[Tuple[str, str]]


def read_range_of(index: Optional[Dict[str, Any]]) -> ReadRange:
    """The days activities were actually read (the index's ``range``, ``from``..``to`` inclusive); None = never read."""
    rng = (index or {}).get("range")
    if isinstance(rng, dict) and isinstance(rng.get("from"), str) and isinstance(rng.get("to"), str):
        return rng["from"][:10], rng["to"][:10]
    return None


def session_status(entry: M.CalendarEntry, today: dt.date, plan_s: Optional[float] = None,
                   read_range: ReadRange = None, plan_km: Optional[float] = None, whole: bool = False) -> Optional[str]:
    """A session's status (planned-vs-done.md#status): linked -> ``done`` / ``short`` / ``long``; "not done" ->
    ``missed``; a past day without a link -> ``missed`` only when the day lies inside ``read_range`` (the days actually
    read; before that the answer is None, "not read"); today or later without a link -> None (nothing shown:
    "today, not yet"). ``plan_s`` and ``plan_km``:
    what the session's steps add up to, for one without a distance of its own (``compared_km``). ``whole``: it is in
    ``recorded_whole``: without a link, ``recorded_as_one`` on any day."""
    a = entry.actual
    if a is not None and a.match == "none":
        return "missed"
    if is_linked(a):
        sport = _module(entry.sport)
        return compare(a.distance_km, compared_km(entry, plan_km), a.duration_s, plan_s,
                       DONE_KM if sport is None else sport.done_floor_km())
    if whole:
        return "recorded_as_one"
    day = entry.date[:10]
    return "missed" if day < today.isoformat() and read_range is not None and read_range[0] <= day <= read_range[1] else None


def linked_ids(entries: Iterable[M.CalendarEntry]) -> Set[int]:
    return {e.actual.activity_id for e in entries if is_linked(e.actual)}


def activity_status(row: Dict[str, Any], linked: Set[int], sports: Sports = None) -> str:
    """``linked`` (a session took it), ``extra`` (one of ``sports`` no session took) or ``other`` (none of them accepts
    its type: never linked, never in the totals)."""
    if row.get("id") in linked:
        return "linked"
    return "extra" if activity_sport(row, sports) else "other"


# ============================================================================= totals (Q5)
def monday_of(d: dt.date) -> dt.date:
    return d - dt.timedelta(days=d.weekday())


def _r(x: float, digits: int = 2) -> float:
    return round(x, digits)


def week_totals(entries: Sequence[M.CalendarEntry], rows: Iterable[Dict[str, Any]], frm: dt.date, to: dt.date,
                today: dt.date, plan_s: Optional[Callable[[M.CalendarEntry], Optional[float]]] = None,
                read_range: ReadRange = None, sports: Sports = None,
                plan_km: Optional[Callable[[M.CalendarEntry], Optional[float]]] = None) -> List[Dict[str, Any]]:
    """One row per Mon-Sun week touching ``frm``..``to``: ``{week_start, planned_km, done_km, planned_time_s,
    done_time_s, sessions, done_sessions, done, short, long, missed, extras, extra_km}``, counting the sessions and the
    activities dated ``frm``..``to`` (whole weeks when the range is). Sessions count in their own week; **done km is
    every activity of an accepted sport** (a run, linked or extra; Q5) in the week of its start, from the index (a
    linked activity no longer in the index counts with its headline). ``plan_s(entry)`` gives a session's time
    estimate (None: ``planned_time_s`` is None), ``plan_km(entry)`` its estimated km, for its status. ``read_range``:
    see ``session_status`` (a past session outside the days read is not "missed"); a leg recorded as one with the others
    counts in ``sessions`` only, and that activity in nothing. The km count the sports sized by
    distance only (D-W358); times and counts, all of ``sports``. ``by_sport``: ``{sport: {done_km, done_time_s,
    done_sessions, extras, extra_km}}`` for the sports with something done that week."""
    lo, hi = frm.isoformat(), to.isoformat()
    linked = {e.actual.activity_id: e.sport for e in entries if is_linked(e.actual)}
    all_rows = list(rows)
    by_id = {r.get("id"): r for r in all_rows}
    whole = recorded_whole(entries, all_rows, today)
    rows = [r for r in all_rows if lo <= (activity_day(r) or "") <= hi]
    entries = [e for e in entries if lo <= e.date[:10] <= hi]
    weeks: Dict[str, Dict[str, Any]] = {}
    mon = monday_of(frm)
    while mon <= to:
        weeks[mon.isoformat()] = {"week_start": mon.isoformat(), "planned_km": 0.0, "done_km": 0.0,
                                  "planned_time_s": 0.0 if plan_s else None, "done_time_s": 0.0, "sessions": 0,
                                  "done_sessions": 0, "done": 0, "short": 0, "long": 0, "missed": 0, "extras": 0,
                                  "extra_km": 0.0, "by_sport": {}}
        mon += dt.timedelta(days=7)

    def week(day: Optional[str]) -> Optional[Dict[str, Any]]:
        d = _date(day) if day else None
        return weeks.get(monday_of(d).isoformat()) if d else None

    def mine(w: Dict[str, Any], sport: str) -> Dict[str, Any]:
        return w["by_sport"].setdefault(sport, {"done_km": 0.0, "done_time_s": 0.0, "done_sessions": 0, "extras": 0,
                                                "extra_km": 0.0})

    def add_done(w: Dict[str, Any], sport: str, km: float, sec: float) -> None:
        if counts_km(sport):
            w["done_km"] += km
        w["done_time_s"] += sec
        own = mine(w, sport)
        own["done_km"] += km
        own["done_time_s"] += sec

    for e in entries:
        w = week(e.date)
        if w is None:
            continue
        w["sessions"] += 1
        if counts_km(e.sport):
            w["planned_km"] += planned_km(e) or 0.0
        est = plan_s(e) if plan_s else None
        if plan_s and est:
            w["planned_time_s"] += est
        st = session_status(e, today, est, read_range, plan_km(e) if plan_km else None, e.id in whole)
        if st in ("done", "short", "long", "missed"):
            w[st] += 1
        if st in ("done", "short", "long"):
            w["done_sessions"] += 1
            mine(w, e.sport)["done_sessions"] += 1
        a = e.actual
        if is_linked(a) and a.activity_id not in by_id:          # linked, but not (or no longer) in the index
            day2 = (a.start_time or e.date)[:10]
            w2 = week(day2) if lo <= day2 <= hi else None
            if w2 is not None:
                add_done(w2, e.sport, a.distance_km or 0.0, a.duration_s or 0.0)
    for r in rows:
        # a linked one counts under its session's sport, enabled or not; other sports' never do (Q6)
        sport = linked.get(r.get("id")) or activity_sport(r, sports)
        if not sport:
            continue
        w = week(activity_day(r))
        if w is None:
            continue
        km = activity_km(r) or 0.0
        add_done(w, sport, km, r.get("duration_s") or 0.0)
        if r.get("id") not in linked:
            w["extras"] += 1
            w["extra_km"] += km if counts_km(sport) else 0.0
            mine(w, sport)["extras"] += 1
            mine(w, sport)["extra_km"] += km
    for w in weeks.values():
        for k in ("planned_km", "done_km", "extra_km"):
            w[k] = _r(w[k])
        for k in ("planned_time_s", "done_time_s"):
            if w[k] is not None:
                w[k] = round(w[k])
        for key, own in w["by_sport"].items():
            digits = km_decimals(key)
            own.update(done_km=_r(own["done_km"], digits), extra_km=_r(own["extra_km"], digits),
                       done_time_s=round(own["done_time_s"]))
    return list(weeks.values())


# ============================================================================= the user's own link edits (D-W266)
MANUAL_SHIFT = 3        # planned-vs-done.md#matching: a manual link may be up to 3 days from the session's day


class LinkError(ValueError):
    """A manual link that can't be made; ``field`` names the request field."""

    def __init__(self, message: str, field: str = "activity_id"):
        super().__init__(message)
        self.field = field


def _entry_patch(entry: M.CalendarEntry, actual: Optional[M.Actual]) -> Any:
    import copy
    from alex.store import Patch
    after = copy.deepcopy(entry)
    after.actual = actual
    return Patch(("calendar", entry.id), None, M.to_dict(after))


def _unlinked_patch(ws: M.Workspace, add: Iterable[int] = (), remove: Iterable[int] = ()) -> Optional[Any]:
    import copy
    from alex.store import Patch
    gs = copy.deepcopy(ws.garmin_sync)
    cur = list(gs.activities_unlinked or [])
    new = [i for i in cur if i not in set(remove)]
    new += [int(i) for i in add if int(i) not in new]
    if new == cur:
        return None
    gs.activities_unlinked = new or None
    return Patch(("garmin_sync",), None, M.to_dict(gs))


def link_patches(ws: M.Workspace, entry: M.CalendarEntry, row: Dict[str, Any], linked_at: str) -> List[Any]:
    """Link ``entry`` to the cached activity ``row`` by hand (``match: "manual"``): a run of the session's sport, at most
    3 days from its day. The session that held the activity loses it; the activity leaves ``activities_unlinked``; the
    activity the session held until now (a replaced link, "Change…") joins it. The patches are one change (undo puts
    every part back)."""
    if activity_sport(row, [entry.sport]) != entry.sport:
        raise LinkError(_m("matching.other_sport", "activity {id} ({type}) is not a {sport} activity: only an activity "
                           "of the session's sport can be linked", id=str(row.get('id')),
                           type=row.get('type') or _m("matching.unknown_type", "unknown type"), sport=entry.sport))
    day, edate = _date(activity_day(row)), _date(entry.date)
    if day is None or edate is None:
        raise LinkError(_m("matching.no_start", "activity {id} has no start date", id=str(row.get('id'))))
    shift = (day - edate).days
    if abs(shift) > MANUAL_SHIFT:
        raise LinkError(_m("matching.too_far", "activity {id} is {days} days from {date}: a manual link can be up to "
                           "{max} days away", id=str(row.get('id')), days=abs(shift), date=entry.date, max=MANUAL_SHIFT))
    actual = M.Actual(activity_id=int(row["id"]), match="manual", linked_at=linked_at,
                      **headline(row, entry.sport), shift_days=shift)
    out = [_entry_patch(entry, actual)]
    for e in ws.calendar:
        if e.id != entry.id and e.actual is not None and e.actual.activity_id == row["id"]:
            out.append(_entry_patch(e, None))
    # the activity this link replaces joins ``activities_unlinked`` as an Unlink would put it: auto matching never links it
    # to another session by itself (an auto link is never "undone" by a read, so the user's Change is final)
    old = entry.actual.activity_id if is_linked(entry.actual) and entry.actual.activity_id != row["id"] else None
    unl = _unlinked_patch(ws, add=[old] if old else (), remove=[row["id"]])
    return out + ([unl] if unl else [])


def not_done_patches(ws: M.Workspace, entry: M.CalendarEntry, linked_at: str) -> List[Any]:
    """"Not done": ``actual = {match: "none", activity_id: 0}``: missed, never auto-linked. An activity the session held
    joins ``activities_unlinked`` in the same change (Fix pack 2 R5), as Unlink and Change… put it: otherwise the next read
    could link that run to another session by itself (rule 3, a day off), reversing the user's call."""
    out = [_entry_patch(entry, M.Actual(activity_id=0, match="none", linked_at=linked_at))]
    held = entry.actual.activity_id if is_linked(entry.actual) else None
    unl = _unlinked_patch(ws, add=[held]) if held else None
    return out + ([unl] if unl else [])


def unlink_patches(ws: M.Workspace, entry: M.CalendarEntry) -> List[Any]:
    """Unlink: the session's ``actual`` is cleared. A linked activity joins ``activities_unlinked`` (it becomes an extra
    that auto matching never links again); clearing "not done" only reopens the session. [] when there is nothing."""
    a = entry.actual
    if a is None:
        return []
    out = [_entry_patch(entry, None)]
    if a.activity_id:
        unl = _unlinked_patch(ws, add=[a.activity_id])
        if unl:
            out.append(unl)
    return out
