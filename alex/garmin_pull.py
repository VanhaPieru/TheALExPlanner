"""WP18a: pull from Garmin, the sessions **moved** or **removed** on Garmin (docs/sync.md#changes-on-garmin,
D-W301…D-W311).

Two steps, like a push (WP12): ``check`` reads Garmin (the ``ALEX · `` workout listing and the calendar months of the
range, nothing else) and returns a ``pull_id`` with one row per run moved or removed on Garmin, each with its choices
and a proposed action; ``apply`` runs exactly that check, once, while the sessions it was computed from are unchanged.

- **Garmin is only read** (D-W301): no upload, update, schedule, unschedule or delete, and no workout details. The plan
  changes on apply; Garmin follows at the next push.
- **Matching** (D-W303, ``classify``, pure): by calendar item id, then by workout id (an item on the pushed date first,
  then the nearest dates), the rest removed; items nobody claimed are information rows.
- **Past days are information only** (D-W304); a live session moved on Garmin onto a past day is offered the move and
  freezes there with its pushed snapshot (D-W71, Q2).
- **Apply** (D-W306): ``_busy``, the pull (409 ``stale``), the decisions (422), the If-Match check, a workspace backup,
  a system change making every link of the pull true to Garmin (and ``garmin_sync.last_pull``), then ONE undoable user
  change "Changes from Garmin (…)": the accepted moves as calendar moves (exactly a drag: ``ops.bulk`` ``move``) and the
  accepted removes as deletes. A user patch never writes ``garmin`` (D-W39), which is why the links go first.
- **A multisport session** (WP17 M8) is one row: its legs share one calendar item, or are joined here since they were sent
  one by one (``_group``). A move takes every leg. What is removed on Garmin is removed here, never a leg that wasn't
  sent (open water): it stays, a plain session when it is alone.
- **Guards** (D-W308): the account guard (409 ``account_mismatch``, no rows) and the "nothing found" guard; the check
  never records the account.

The pulls live in ``garmin_sync._pulls`` beside the dry runs (the last 8, 30 minutes, one use) so ``garmin_sync.reset``
clears them at an athlete switch. The AI never reaches these routes (``ai_access.raw_refusal``, D-W310).
"""
from __future__ import annotations

import copy
import datetime as dt
import hashlib
import json
import secrets
import time
from collections import Counter
from dataclasses import dataclass, field
from types import SimpleNamespace
from typing import Any, Callable, Dict, List, Optional, Set, Tuple

from alex import garmin as G
from alex import garmin_login as GL
from alex import garmin_sync as GS
from alex import model as M
from alex import ops
from alex import multisport as MS
from alex.engine import Engine, EngineError
from alex.freeze import local_timestamp, plan_only
from alex.messages import msg as _m        # QoL-17: coded messages (language-and-units.md#api-messages)
from alex.multisport_garmin import item_of
from alex.ops import OpsError, issue
from alex.profile import pending_changes, period_of
from alex.util import session_key

PULL_TTL_S = GS.DRY_RUN_TTL_S
KEEP_PULLS = 8
BACK_DAYS = 7                       # D-W302: from today − 7 days
AHEAD_DAYS = 28                     # … to at least today + 4 weeks
SCAN_EXTRA_DAYS = 31                # the scan reads whole months to ``to`` + 31 days
MAX_DAYS = 400
NOTHING_FOUND_MIN = 3               # the "nothing found" guard needs at least this many linked sessions
EMPTY_MONTH_MIN = 2                 # review 2: a month read that should hold this many linked runs, and holds none
BACKUP_REASON = "changes from Garmin"
LINKS_LABEL = "Garmin links (changes from Garmin)"


# ============================================================================= classify (pure)
@dataclass
class Linked:
    """A session with a Garmin link, as ``classify`` sees it."""
    id: str
    date: dt.date                  # here (A)
    pushed: dt.date                # where Garmin had it after the last push (P): ``pushed_snapshot.date``
    workout_id: int
    item_id: Optional[int]
    past: bool = False             # dated before today, or frozen: information only (D-W304)
    report: bool = True            # in the check's range (False: only claims its items)
    order: Tuple[Any, ...] = ()    # a day's order (slot, then id): doubles of one workout stay in order


@dataclass
class Item:
    id: int
    date: dt.date
    workout_id: Optional[int]
    title: str = ""


@dataclass
class Match:
    item: Optional[Item]
    by: Optional[str]              # "item" | "workout" | None (not found)
    ambiguous: bool = False        # review 5: several sessions of its workout lost their items: the pairing is a guess


@dataclass
class Classified:
    matches: Dict[str, Match]                       # session id -> its item (or none: removed)
    unclaimed: List[Item]                           # items no session claimed


def classify(links: List[Linked], items: List[Item]) -> Classified:
    """D-W303: which Garmin calendar item each linked session is now. 1) its own calendar item id; 2) for the others,
    the unclaimed items of the same Garmin workout: an item on the pushed date first (same place, new id), then the
    nearest dates (a moved run that got a new item id); 3) the rest are not found (removed). Unclaimed items are
    returned for the information rows. When two sessions or more of one workout lost their items while items of that
    workout are free, steps 2 and 3 are a guess: those matches are ``ambiguous`` (review 5)."""
    by_id = {it.id: it for it in items}
    claimed: Set[int] = set()
    matches: Dict[str, Match] = {}
    rest: List[Linked] = []
    for s in sorted(links, key=lambda s: (s.pushed, s.order, s.id)):
        it = by_id.get(s.item_id) if s.item_id is not None else None
        if it is not None and it.id not in claimed:
            claimed.add(it.id)
            matches[s.id] = Match(it, "item")
        else:
            rest.append(s)
    free: Dict[Any, List[Item]] = {}
    for it in sorted(items, key=lambda i: (i.date, i.id)):
        if it.id not in claimed:
            free.setdefault(it.workout_id, []).append(it)
    free_count = {w: len(v) for w, v in free.items()}
    left: List[Linked] = []
    for s in rest:                                   # same workout, on the pushed date: same place, new id
        cands = free.get(s.workout_id) or []
        same = next((it for it in cands if it.date == s.pushed), None)
        if same is not None:
            cands.remove(same)
            matches[s.id] = Match(same, "workout")
        else:
            left.append(s)
    pairs = []
    for k, s in enumerate(left):                     # then the nearest dates (ties: the session first in order)
        for it in free.get(s.workout_id) or []:
            pairs.append((abs((it.date - s.pushed).days), k, it.date, it.id, s, it))
    used_s: Set[str] = set()
    used_i: Set[int] = set()
    for _d, _k, _date, _iid, s, it in sorted(pairs, key=lambda p: p[:4]):
        if s.id in used_s or it.id in used_i:
            continue
        used_s.add(s.id)
        used_i.add(it.id)
        matches[s.id] = Match(it, "workout")
    for s in left:
        if s.id not in used_s:
            matches[s.id] = Match(None, None)
    # review 5: when two sessions or more of one workout lost their items and items of it are free, which went where is
    # a guess (Garmin re-ids a moved item): every one of them is marked, so none is claimed silently
    lost = Counter(s.workout_id for s in rest)
    for s in rest:
        if lost[s.workout_id] >= 2 and free_count.get(s.workout_id, 0) >= 1:
            matches[s.id].ambiguous = True
    unclaimed = [it for its in free.values() for it in its if it.id not in used_i]
    return Classified(matches=matches, unclaimed=sorted(unclaimed, key=lambda i: (i.date, i.id)))


# ============================================================================= the range
def _date(v: Optional[str], name: str) -> Optional[dt.date]:
    if not v:
        return None
    try:
        return dt.date.fromisoformat(str(v))
    except ValueError:
        raise OpsError(422, GS.MSG_DATES, [issue("error", "request", None, name, GS.MSG_DATES)]) from None


def _pushed_date(e: M.CalendarEntry) -> dt.date:
    snap = e.garmin.pushed_snapshot if e.garmin else None
    try:
        return dt.date.fromisoformat(snap.date) if snap and snap.date else dt.date.fromisoformat(e.date)
    except ValueError:
        return dt.date.fromisoformat(e.date)


def default_range(ws: M.Workspace, today: dt.date) -> Tuple[dt.date, dt.date]:
    """D-W302: today − 7 days to the later of today + 4 weeks and the last date a live session is on Garmin."""
    last = today + dt.timedelta(days=AHEAD_DAYS)
    for e in ws.calendar:
        if e.garmin and e.garmin.workout_id and not e.frozen:
            last = max(last, _pushed_date(e))
    return today - dt.timedelta(days=BACK_DAYS), last


def pull_range(ws: M.Workspace, today: dt.date, frm: Optional[str], to: Optional[str]) -> Tuple[dt.date, dt.date]:
    d_from, d_to = default_range(ws, today)
    start = _date(frm, "from") or d_from
    end = _date(to, "to") or d_to
    if end < start:
        msg = GS.end_before_start(end, start)
        raise OpsError(422, msg, [issue("error", "request", None, "to", msg)])
    if (end - start).days + 1 > MAX_DAYS:
        msg = _m("garmin_pull.too_many_days", "Check at most {days} days at a time.", days=MAX_DAYS)
        raise OpsError(422, msg, [issue("error", "request", None, "to", msg)])
    return start, end


def _month_end(d: dt.date) -> dt.date:
    nxt = dt.date(d.year + (d.month == 12), d.month % 12 + 1, 1)
    return nxt - dt.timedelta(days=1)


def scan_range(start: dt.date, end: dt.date) -> Tuple[dt.date, dt.date]:
    """Whole months from ``start`` to ``end`` + 31 days."""
    return start.replace(day=1), _month_end(end + dt.timedelta(days=SCAN_EXTRA_DAYS))


def cover_pushed(ws: M.Workspace, start: dt.date, end: dt.date, scan_start: dt.date,
                 scan_end: dt.date) -> Tuple[dt.date, dt.date]:
    """Review 1: the scan also reads the months where the sessions of the range were pushed. A session can be here
    while its run is still where it was pushed (a frozen missed run caught up, D-W88, keeps its link; a drag here before
    a push): its pushed date may lie outside the months of the range, and an item never read would look removed. The
    scan grows to cover them, nearest first, as long as it stays within ``MAX_DAYS`` (or the range's own scan when
    that is longer); a session whose pushed month still isn't read is never reported removed (``_build``)."""
    wanted = sorted({_pushed_date(e) for e in ws.calendar if e.garmin and e.garmin.workout_id
                     and start <= dt.date.fromisoformat(e.date) <= end},
                    key=lambda d: max((scan_start - d).days, (d - scan_end).days))
    limit = max(MAX_DAYS, (scan_end - scan_start).days + 1)
    lo, hi = scan_start, scan_end
    for d in wanted:
        lo2, hi2 = min(lo, d.replace(day=1)), max(hi, _month_end(d))
        if (hi2 - lo2).days + 1 <= limit:
            lo, hi = lo2, hi2
    return lo, hi


# ============================================================================= the pull kept between check and apply
@dataclass
class Pull:
    id: str
    created: float
    today: dt.date
    start: dt.date
    end: dt.date
    fingerprint: str
    sessions: List[str]                                   # the sessions the apply reads or writes
    rows: Dict[str, Dict[str, Any]]                       # key -> PullChange
    links: Dict[str, Optional[Dict[str, Any]]]            # session id -> {item, date} (moved / relinked) or None (removed)
    catch_ups: Dict[str, Dict[str, Any]] = field(default_factory=dict)   # review 3: written only when moved
    if_moved: Dict[str, Dict[str, Any]] = field(default_factory=dict)    # review 5: written only when moved
    #: WP17 M8, a row of several sessions: those a move moves (one leg is enough for a multisport session), those a
    #: remove deletes, and those whose link the row is about
    several: Dict[str, Dict[str, List[str]]] = field(default_factory=dict)
    public: Dict[str, Any] = field(default_factory=dict)

    def of_row(self, key: str, what: str) -> List[str]:
        return self.several[key][what] if key in self.several else [self.rows[key]["entry"]]


def fingerprint(ws: M.Workspace, today: dt.date, ids: List[str]) -> str:
    """today, and for each session of the pull: exists, date, frozen, version, link, its done-run link and
    whether it is the plan's final race (review 6). An edit, an undo, a push, a run linked or unlinked, an applied plan
    changed or midnight since the check makes it differ."""
    by_id = {e.id: e for e in ws.calendar}
    present = [by_id[i] for i in ids if i in by_id]
    names = ops.resolved_names(ws, present)
    finals = _final_races(ws)

    def done_run(e: M.CalendarEntry) -> Any:       # review 6: the done-run link decides defaults and notes too
        a = e.actual
        return [a.activity_id, a.match, a.shift_days] if a is not None else None
    data = {"today": today.isoformat(),
            "s": [[i, None] if i not in by_id else
                  [i, by_id[i].date, bool(by_id[i].frozen), names[i]["hash"], GS._link_key(by_id[i].garmin),
                   done_run(by_id[i]), i in finals, *([names[i]["multi"]["hash"]] if names[i].get("multi") else [])]
                  for i in sorted(ids)]}
    return hashlib.sha1(json.dumps(data, sort_keys=True, default=str).encode("utf-8")).hexdigest()


def _keep(p: Pull) -> None:
    GS._pulls[p.id] = p
    while len(GS._pulls) > KEEP_PULLS:
        GS._pulls.popitem(last=False)


def _stale(msg: Optional[str] = None) -> OpsError:
    return GS.error("stale", msg or _m("garmin_pull.unknown_check", "Check Garmin for changes again: this check is "
                                       "unknown, expired or already applied."), 409)


def take_pull(pull_id: str) -> Pull:
    p = GS._pulls.get(pull_id)
    if p is None or time.monotonic() - p.created > PULL_TTL_S:
        GS._pulls.pop(pull_id, None)
        raise _stale()
    return p


# ============================================================================= check
def _final_races(ws: M.Workspace) -> Set[str]:
    """The sessions made from an applied plan's final race day (default Keep)."""
    out: Set[str] = set()
    for inst in ws.plan_instances:
        try:
            plan = ops.instance_plan(ws, inst)
            finals = {d.id for d in plan.days if d.race == "final"}
            if finals:
                out |= {e.id for e in ops.instance_entries(ws, inst) if e.from_plan and e.from_plan.day in finals}
        except Exception:                            # a broken instance never stops a check
            continue
    return out


def _has_activity(e: M.CalendarEntry) -> bool:
    a = e.actual
    return bool(a is not None and a.activity_id and a.match != "none")


def _activity_note(e: M.CalendarEntry, to: dt.date) -> Optional[Dict[str, Any]]:
    """D-W300 beforehand: the done run linked to a moved session stays linked (within 3 days) or becomes an extra."""
    from alex.store import _moved_actual
    if not _has_activity(e):
        return None
    actual = M.to_dict(e.actual)
    moved = _moved_actual(actual, e.date, to.isoformat())
    start = actual.get("start_time")
    run_day = start[:10] if isinstance(start, str) and len(start) >= 10 else (
        dt.date.fromisoformat(e.date) + dt.timedelta(days=int(actual.get("shift_days") or 0))).isoformat()
    return {"state": "dropped" if moved is None else "kept", "date": run_day}


def _version_on(engine: Engine, e: M.CalendarEntry, date: dt.date) -> Optional[str]:
    """The session's Garmin version if it were on ``date`` (another pace period may give it other paces, D-W285)."""
    try:
        e2 = copy.deepcopy(e)
        e2.date = date.isoformat()
        _p, version, _s = engine.payload(engine.resolve_day(e2))
        return version
    except EngineError:
        return None


def _whole_name(by_id: Dict[str, M.CalendarEntry], names: Dict[str, Dict[str, Any]], ids: List[str],
                prefix: str) -> Optional[str]:
    """The name of a row of several sessions: their multisport session's, else the one they were sent under."""
    title = next((names[i]["multi"]["title"] for i in ids if names[i].get("multi")), None)
    there = next((by_id[i].garmin.multi_name for i in ids if by_id[i].garmin and by_id[i].garmin.multi_name), None)
    return title or _strip(there, prefix)


def _strip(name: Optional[str], prefix: str) -> str:
    name = name or ""
    return name[len(prefix):] if prefix and name.startswith(prefix) else name


def check(ws: M.Workspace, today: dt.date, now: dt.datetime, frm: Optional[str] = None, to: Optional[str] = None, *,
          tokens: Optional[GL.Tokens] = None,
          save: Optional[Callable[[str, Callable[[M.Workspace], List[Any]]], None]] = None) -> Dict[str, Any]:
    """Read Garmin and list the runs moved or removed there. Nothing changes in the plan; ``save(label, build)``
    records ``garmin_sync.last_pull`` as a system change (the caller skips it in a read-only window). One Garmin
    operation at a time (409 ``busy``); the account guard (409 ``account_mismatch``) before any row; 429 and errors stop
    the check, no pull is kept."""
    GS._need(tokens)
    start, end = pull_range(ws, today, frm, to)
    scan_start, scan_end = cover_pushed(ws, start, end, *scan_range(start, end))
    prefix = ws.settings.garmin_prefix or ""
    linked_entries = [e for e in ws.calendar if e.garmin and e.garmin.workout_id]
    if not GS._busy.acquire(blocking=False):
        raise GS.error("busy", GS.MSG_BUSY_OTHER)
    try:
        GS._say(_m("garmin_pull.step.read_workouts", "Reading your Garmin workouts…"))
        g = GS.client(tokens)
        bad = GS.account_mismatch(g, ws.garmin_sync.account)
        if bad:
            who = tokens.who if tokens is not None else "this athlete"
            msg = _m("garmin_pull.account_mismatch",
                     "This plan was sent to Garmin account {recorded}; {who}'s login is {current}. Log in "
                     "again with the right account: reading another account would show every run you pushed as removed. "
                     "Nothing was changed.", recorded=bad["recorded"], who=who, current=bad["current"])
            raise OpsError(409, msg, [issue("error", "request", None, None, msg)], {"garmin": "account_mismatch", **bad})
        with GS._quiet():
            try:
                existing = G.garmin_plan_workouts(g, prefix)
                GS._pause()
                months = (scan_end.year - scan_start.year) * 12 + scan_end.month - scan_start.month + 1
                GS._say(_m("garmin_pull.step.read_calendar", "Reading your Garmin calendar ({months} months)…",
                           months=months))
                plan_ids = {i for ids in existing.values() for i in ids} | {e.garmin.workout_id for e in linked_entries}
                raw = G.garmin_calendar(g, scan_start, scan_end, plan_ids, prefix)
            except OpsError:
                raise
            except Exception as e:
                raise GS._garmin_error(e, _m("garmin_pull.doing.read_calendar", "reading your Garmin calendar")) \
                    from None
        listing = {i for ids in existing.values() for i in ids}
        items = [Item(id=it["id"], date=it["date"], workout_id=it.get("workoutId"), title=it.get("title") or "")
                 for it in raw]
        pull = _build(ws, today, start, end, scan_start, scan_end, items, listing, prefix)
        pull.id = hashlib.sha1((pull.fingerprint + secrets.token_hex(8)).encode("utf-8")).hexdigest()[:20]
        stamp = local_timestamp(now)
        pull.public.update(pull_id=pull.id, checked_at=stamp)
        _keep(pull)
    finally:
        GS._progress.clear()
        GS._progress["active"] = False
        GS._busy.release()
    if save is not None:
        def build(ws_now: M.Workspace) -> List[Any]:
            from alex.store import Patch
            gs = copy.deepcopy(ws_now.garmin_sync)
            gs.last_pull = stamp
            return [Patch(("garmin_sync",), None, M.to_dict(gs))]
        save("Garmin checked for changes", build)
    return pull.public


def _group(ws: M.Workspace, sent: List[M.CalendarEntry]) -> Tuple[Dict[str, List[str]], Dict[str, List[str]]]:
    """WP17 M8, for the linked sessions ``sent``: ``shares``, the sessions of each calendar item (the first one, which stands
    for it, -> all: the legs of a multisport workout share theirs), and ``together``, the sessions one row is about (each of
    them -> all, in the day's order): those that share an item, and the legs of a multisport session."""
    shares: Dict[str, List[str]] = {}
    first: Dict[Any, str] = {}
    of_multi: Dict[str, List[str]] = {}
    for e in sorted(ws.calendar, key=session_key):
        if e.multi is not None:
            of_multi.setdefault(e.multi.id, []).append(e.id)
    together: Dict[str, List[str]] = {}
    for e in sorted(sent, key=session_key):
        key = (*item_of(e.garmin), _pushed_date(e), bool(e.frozen)) if e.garmin.multi_hash else e.id
        shares.setdefault(first.setdefault(key, e.id), []).append(e.id)
    rank = {e.id: n for n, e in enumerate(sorted(ws.calendar, key=session_key))}
    for ids in [*shares.values(), *of_multi.values()]:
        merged = {i for x in ids for i in together.get(x, [x])}
        for i in merged:
            together[i] = sorted(merged, key=rank.__getitem__)
    return shares, together


def _build(ws: M.Workspace, today: dt.date, start: dt.date, end: dt.date, scan_start: dt.date, scan_end: dt.date,
           items: List[Item], listing: Set[int], prefix: str) -> Pull:
    """The rows of a check from the workspace and what Garmin answered (no Garmin call)."""
    by_id = {e.id: e for e in ws.calendar}
    links: List[Linked] = []
    sent = [e for e in ws.calendar if e.garmin and e.garmin.workout_id]
    shares, together = _group(ws, sent)
    for e in sent:
        if e.id not in shares:                      # a leg of a multisport workout: another one stands for the item
            continue
        a, p = dt.date.fromisoformat(e.date), _pushed_date(e)
        if not (scan_start <= a <= scan_end or scan_start <= p <= scan_end):
            continue
        links.append(Linked(id=e.id, date=a, pushed=p, workout_id=e.garmin.workout_id,
                            item_id=e.garmin.calendar_item_id, past=bool(e.frozen) or a < today,
                            report=start <= a <= end or start <= p <= end, order=session_key(e)))
    cl = classify(links, items)
    engine = Engine(ws)
    names = ops.resolved_names(ws, [by_id[i] for i in dict.fromkeys(i for s in links for i in together[s.id])])
    finals = _final_races(ws)
    plans = {p.id: p.name for p in ws.plans}
    changes_profile = pending_changes(ws.profile)
    # review 1: a session whose pushed date the scan didn't read can't be told removed: never reported
    reported = [s for s in links if s.report and (cl.matches[s.id].item is not None or scan_start <= s.pushed <= scan_end)]

    # the "nothing found" guard (review 2): 3 linked sessions or more in range and not one calendar item of theirs
    # found (the workout listing alone proves nothing: a calendar month can come back empty), or a month read that
    # should hold 2 linked runs or more and holds no ALEX item at all
    found = any(cl.matches[s.id].item is not None for s in reported)
    expected: Dict[str, int] = {}
    for s in links:
        if scan_start <= s.pushed <= scan_end:
            expected[s.pushed.isoformat()[:7]] = expected.get(s.pushed.isoformat()[:7], 0) + 1
    seen_months = {it.date.isoformat()[:7] for it in items}
    empty = sorted(m for m, n in expected.items() if n >= EMPTY_MONTH_MIN and m not in seen_months)
    nothing_found: Optional[Dict[str, Any]] = None
    if len(reported) >= NOTHING_FOUND_MIN and not found:
        nothing_found = {"count": len(reported), "reason": "nothing_found", "months": empty}
    elif empty:
        nothing_found = {"count": len(reported), "reason": "empty_months", "months": empty}

    rows: Dict[str, Dict[str, Any]] = {}
    past: List[Dict[str, Any]] = []
    link_updates: Dict[str, Optional[Dict[str, Any]]] = {}
    catch_ups: Dict[str, Dict[str, Any]] = {}
    if_moved: Dict[str, Dict[str, Any]] = {}
    weeks: Set[dt.date] = set()
    several: Dict[str, Dict[str, List[str]]] = {}

    def kind_of(s: Linked) -> Optional[str]:
        it = cl.matches[s.id].item
        if it is None:
            return "removed"
        return "moved" if it.date != s.pushed and it.date != s.date else None

    def link_to(s: Linked, to: Dict[str, Optional[Dict[str, Any]]], update: Optional[Dict[str, Any]]) -> None:
        for i in shares[s.id]:
            to[i] = update

    done: Set[str] = set()
    for s in sorted(reported, key=lambda s: (s.date, s.order)):
        if s.id in done:
            continue
        ids = together[s.id]                        # one session, or all those the row is about
        rest: List[Linked] = []
        if len(ids) > 1:
            group = [x for x in reported if x.id in ids]
            done |= {x.id for x in group}
            s = min(group, key=lambda x: ({"moved": 0, "removed": 1}.get(kind_of(x), 2), x.order))
            rest = [x for x in group if x is not s]
        e = by_id[s.id]
        m = cl.matches[s.id]
        it = m.item
        gdate = it.date if it is not None else None
        kind = kind_of(s)
        name = _strip(names[s.id]["name"] or (e.garmin.pushed_snapshot.name if e.garmin.pushed_snapshot else ""), prefix)
        base = {"entry": e.id, "name": name, "km": ops._entry_km(e), "type": names[s.id]["type"],
                "date": e.date, "pushed_date": s.pushed.isoformat(),
                "garmin_date": gdate.isoformat() if gdate else None, "garmin_workout_id": e.garmin.workout_id,
                "calendar_item_id": it.id if it is not None else e.garmin.calendar_item_id,
                "matched_by": m.by, "workout_deleted": it is None and e.garmin.workout_id not in listing}
        gone = [i for x in [s, *rest] if kind_of(x) == "removed" for i in shares[x.id]]
        if len(ids) > 1:
            base.update(name=_whole_name(by_id, names, ids, prefix) or name, legs=gone if kind == "removed" else ids,
                        km=sum(ops._entry_km(by_id[i]) for i in ids))
        apart = kind == "moved" and any(kind_of(x) == "removed" or (kind_of(x) == "moved" and
                                                                    cl.matches[x.id].item.date != gdate) for x in rest)
        final = any(i in finals for i in ids)
        has_done = any(_has_activity(by_id[i]) for i in ids)
        ambiguous = m.ambiguous or any(cl.matches[x.id].ambiguous for x in rest if kind_of(x))
        # what a move moves: a multisport session follows one of its legs; sessions that only share an item each go
        movers = [i for i in ids if i == e.id or by_id[i].multi is None or by_id[i].multi.id != getattr(e.multi, "id", None)]
        if s.past and kind == "moved" and gdate >= today and not has_done and not ambiguous:
            # review 3: a missed past run moved forward on Garmin (to today or later): the catch-up move of D-W88 is
            # offered (otherwise the next push would quietly take it off Garmin); its link is written only if taken
            plan = plans.get(e.from_plan.plan, e.from_plan.plan) if e.from_plan else None
            after = M.to_dict(e)
            after.update(date=gdate.isoformat(), frozen=False)
            after.pop("frozen_snapshot", None)
            key = f"moved:{e.id}"
            notes = {"catch_up": True}
            if final:
                notes["final_race"] = True
            if apart:
                notes["legs_apart"] = True
            rows[key] = dict(base, key=key, kind="moved", plan=plan, choices=["move", "keep"],
                             proposed="keep" if final or apart else "move", notes=notes, slot=e.slot,
                             before=M.to_dict(e), after=after)
            for x in [s, *rest]:
                if kind_of(x) == "moved":
                    xi = cl.matches[x.id].item
                    link_to(x, catch_ups, {"item": xi.id, "date": xi.date.isoformat()})
            if len(ids) > 1:
                several[key] = {"move": movers, "remove": [], "links": ids}
            weeks |= {ops.monday_of(s.date), ops.monday_of(gdate)}
            continue
        if s.past:                                  # D-W304: past days are history, link untouched
            if kind is not None:
                past.append(dict(base, key=f"past:{e.id}", kind=kind))
            continue
        for x in ([s] if kind is None else []) + rest:                  # the row, if any, has the link of ``s``
            xm, xk = cl.matches[x.id], kind_of(x)
            if xk == "removed":
                link_to(x, link_updates, None)
            elif xm.ambiguous and xk is None:       # review 5: a guess is never claimed silently; the push sorts it
                continue
            elif xk == "moved" or xm.item.id != by_id[x.id].garmin.calendar_item_id or xm.item.date != x.pushed:
                link_to(x, if_moved if xm.ambiguous else link_updates,
                        {"item": xm.item.id, "date": xm.item.date.isoformat()})
        if kind is None:                            # on its pushed date or where the session is now: no row
            continue
        notes: Dict[str, Any] = {}
        lead = next((names[i]["multi"] for i in ids if names[i].get("multi")), None) if e.multi is not None else None
        version_here = lead["hash"] if lead else names[s.id]["hash"]
        if version_here is not None and version_here != e.garmin.sent_version:
            notes["changed_here"] = True
        if final:
            notes["final_race"] = True
        if has_done:
            notes["has_activity"] = True
        if ambiguous:                               # review 5: which run went where is a guess: Keep by default
            notes["ambiguous"] = True
        if apart:
            notes["legs_apart"] = True
        if kind == "moved":
            both = s.date != s.pushed
            if both:
                notes["both_moved"] = True
            if gdate < today:
                notes["past_target"] = True
            v_g = _version_on(engine, e, gdate)
            pg, pp = period_of(changes_profile, gdate.isoformat()), period_of(changes_profile, s.pushed.isoformat())
            if pg != pp and v_g is not None and v_g != e.garmin.pushed_hash:
                notes["pace_change"] = {"from": changes_profile[max(pg, pp) - 1].from_}
            acts = [a for a in (_activity_note(by_id[i], gdate) for i in ids) if a is not None]
            act = next((a for a in acts if a["state"] == "dropped"), acts[0] if acts else None)
            if act is not None:
                notes["activity"] = act
            joins = [x for x in ws.calendar if x.date == gdate.isoformat() and x.id not in ids]
            if joins:
                jn = ops.resolved_names(ws, joins)
                notes["joins"] = [_strip(jn[x.id]["name"], prefix) or x.workout for x in sorted(joins, key=session_key)]
            dropped = act is not None and act["state"] == "dropped"     # review 9: a move would unlink a done run
            proposed = "keep" if both or final or ambiguous or dropped or apart else "move"
            choices = ["move", "keep"]
            after = M.to_dict(e)
            after["date"] = gdate.isoformat()
            # a guessed pairing (review 5) links the item only if its move is taken
            link_to(s, if_moved if m.ambiguous else link_updates, {"item": it.id, "date": gdate.isoformat()})
            weeks |= {ops.monday_of(s.date), ops.monday_of(gdate)}
        else:
            proposed = "keep" if (final or has_done or nothing_found or ambiguous) else "remove"
            choices = ["remove", "keep"]
            after = None
            link_to(s, link_updates, None)
            weeks.add(ops.monday_of(s.date))
        plan = plans.get(e.from_plan.plan, e.from_plan.plan) if e.from_plan else None
        key = f"{kind}:{e.id}"
        if len(ids) > 1:
            several[key] = {"move": movers, "remove": gone, "links": ids}
        rows[key] = dict(base, key=key, kind=kind, plan=plan, choices=choices, proposed=proposed, notes=notes,
                         slot=e.slot, before=M.to_dict(e), after=after)

    # unclaimed items: information rows (today or later; a past copy is history too)
    linked_wids = {e.garmin.workout_id for e in ws.calendar if e.garmin and e.garmin.workout_id}
    twice: List[Dict[str, Any]] = []
    only: List[Dict[str, Any]] = []
    for it in cl.unclaimed:
        if not (start <= it.date <= end) or it.date < today:
            continue
        row = {"key": f"item:{it.id}", "date": it.date.isoformat(), "name": _strip(it.title, prefix),
               "garmin_workout_id": it.workout_id, "calendar_item_id": it.id}
        if it.workout_id in linked_wids:
            twice.append(dict(row, kind="twice"))
        else:
            only.append(dict(row, kind="garmin_only"))

    not_on_garmin = sum(1 for e in ws.calendar if not e.frozen and not (e.garmin and e.garmin.workout_id)
                        and not plan_only(e, engine.workouts) and e.multi is None
                        and max(start, today).isoformat() <= e.date <= end.isoformat())
    for legs in MS.legs_by_id(ws.calendar).values():         # once for the whole
        f = legs[0]
        not_on_garmin += (not f.frozen and max(start, today).isoformat() <= f.date <= end.isoformat()
                          and not any(e.garmin and e.garmin.workout_id for e in legs)
                          and not MS.stays_in_app(f.multi, [plan_only(e, engine.workouts) for e in legs]))
    week_rows = []
    for wk in sorted(weeks):
        w = ops.weeks(ws, wk, wk)
        week_rows.append({"week_start": wk.isoformat(), "km": w[0]["km"] if w else 0.0})
    changes = sorted(rows.values(), key=lambda r: (r["date"], r["entry"]))
    moved = sum(1 for r in changes if r["kind"] == "moved")
    counts = {"moved": moved, "removed": len(changes) - moved, "past": len(past), "twice": len(twice),
              "garmin_only": len(only), "not_on_garmin": not_on_garmin}
    public = {"from": start.isoformat(), "to": end.isoformat(), "scanned_from": scan_start.isoformat(),
              "scanned_to": scan_end.isoformat(), "changes": changes,
              "info": {"past": past, "twice": twice, "garmin_only": only}, "counts": counts,
              "nothing_found": nothing_found, "nothing_to_do": not changes, "weeks": week_rows}
    sessions = sorted(set(link_updates) | {r["entry"] for r in changes} | {i for x in several.values() for i in x["links"]})
    return Pull(id="", created=time.monotonic(), today=today, start=start, end=end,
                fingerprint=fingerprint(ws, today, sessions), sessions=sessions, rows=rows, links=link_updates,
                catch_ups=catch_ups, if_moved=if_moved, several=several, public=public)


# ============================================================================= apply
def _decide(p: Pull, decisions: List[Any]) -> Dict[str, str]:
    """each key a row of the pull, each action one of its choices (422); a row not sent is Keep. The
    stub's ``accept: false`` means keep, ``accept: true`` the proposed action."""
    out: Dict[str, str] = {}
    for d in decisions or []:
        key = getattr(d, "key", None) if not isinstance(d, dict) else d.get("key")
        action = getattr(d, "action", None) if not isinstance(d, dict) else d.get("action")
        accept = getattr(d, "accept", None) if not isinstance(d, dict) else d.get("accept")
        row = p.rows.get(key)
        if row is None:
            msg = _m("garmin_pull.not_a_change", "'{key}' is not a change of this check.", key=str(key))
            raise OpsError(422, msg, [issue("error", "request", None, "decisions", msg)])
        if action is None:
            action = "keep" if accept is False else row["proposed"]
        if action not in row["choices"]:
            msg = _m("garmin_pull.not_a_choice", "'{action}' is not a choice for {key} ({choices}).",
                     action=str(action), key=str(key), choices=", ".join(row["choices"]))
            raise OpsError(422, msg, [issue("error", "request", None, "decisions", msg)])
        out[key] = action
    return out


def link_patches(p: Pull, ws: M.Workspace, stamp: str, moved: Set[str] = frozenset()) -> List[Any]:
    """every link of the pull made true to Garmin (accepted or not), and ``last_pull``. Moved or relinked:
    the item id and the pushed date are Garmin's; the workout, the pushed version, name, steps and time stay (Garmin
    still has that version). Removed: no link. A past run caught up (review 3) and a guessed pairing (review 5): only
    when its move is taken (``moved``: the sessions moved); kept, a past day's link stays as it is (D-W304), and a guess
    is never written."""
    from alex.store import Patch
    patches = []
    by_id = {e.id: e for e in ws.calendar}
    links = dict(p.links)
    links.update({eid: upd for eid, upd in {**p.catch_ups, **p.if_moved}.items() if eid in moved})
    for eid, upd in links.items():
        e = by_id.get(eid)
        if e is None or e.garmin is None:
            continue
        after = copy.deepcopy(e)
        if upd is None:
            after.garmin = None
        else:
            after.garmin.calendar_item_id = upd["item"]
            if after.garmin.pushed_snapshot is None:
                after.garmin.pushed_snapshot = M.PushedSnapshot()
            after.garmin.pushed_snapshot.date = upd["date"]
        if M.to_dict(after) != M.to_dict(e):
            patches.append(Patch(("calendar", eid), None, M.to_dict(after)))
    gs = copy.deepcopy(ws.garmin_sync)
    gs.last_pull = stamp
    patches.append(Patch(("garmin_sync",), None, M.to_dict(gs)))
    return patches


def _with(ws: M.Workspace, patches: List[Any]) -> M.Workspace:
    """``ws`` with the sessions ``patches`` write (a copy)."""
    new = {p.path[1]: M.item_from_dict("calendar", p.after) for p in patches if p.path[0] == "calendar" and p.after}
    out = copy.copy(ws)
    out.calendar = [new.get(e.id, e) for e in ws.calendar]
    return out


def apply(pull_id: str, decisions: List[Any], *, ws: Callable[[], M.Workspace], today: dt.date, now: dt.datetime,
          check_writable: Callable[[], None], backup: Callable[[str], Optional[str]],
          save_links: Callable[[str, Callable[[M.Workspace], List[Any]]], None],
          write: Callable[[str, List[Any]], Any], new_id: Callable[[], str]) -> Dict[str, Any]:
    """The apply. ``ws()`` the workspace as it is now; ``check_writable`` the If-Match / lock / disk check (409 / 423);
    ``backup(reason)`` a workspace backup; ``save_links(label, build)`` the system change; ``write(label, patches)`` the
    one undoable user change (If-Match), returning its ``ChangeResult``."""
    if not GS._busy.acquire(blocking=False):
        raise GS.error("busy", GS.MSG_BUSY)
    try:
        p = take_pull(pull_id)
        now_ws = ws()
        if p.today != today or fingerprint(now_ws, today, p.sessions) != p.fingerprint:
            GS._pulls.pop(pull_id, None)
            raise _stale(_m("garmin_pull.plan_changed", "The plan changed since this check (an edit, an undo, a push "
                            "or a new day): check Garmin for changes again. Nothing was written."))
        chosen = _decide(p, decisions)
        check_writable()
        stamp = local_timestamp(now)
        moves = [k for k, a in chosen.items() if a == "move"]
        removes = [k for k, a in chosen.items() if a == "remove"]
        moved = {i for k in moves for i in p.of_row(k, "links")}
        caught_up = moved & set(p.catch_ups)
        kept = len(p.rows) - len(moves) - len(removes)

        def changes(w2: M.Workspace) -> Tuple[List[Any], bool]:
            """The user change on ``w2``, whose links are already Garmin's, and whether it unfreezes a day."""
            by_id = {e.id: e for e in w2.calendar}
            bulk_ops = []
            catch_patches = []
            for row, i in sorted(((p.rows[k], i) for k in moves for i in p.of_row(k, "move")), key=lambda x: x[1]):
                e = by_id[i]
                if e.id in caught_up:                # review 3: the catch-up move of D-W88 (unfreeze and move)
                    from alex.store import Patch
                    out = copy.deepcopy(e)
                    out.date, out.frozen, out.frozen_snapshot = row["garmin_date"], False, None
                    catch_patches.append(Patch(("calendar", e.id), None, M.to_dict(out)))
                    continue
                days = (dt.date.fromisoformat(row["garmin_date"]) - dt.date.fromisoformat(e.date)).days
                bulk_ops.append(SimpleNamespace(op="move", id=e.id, move_days=days, fields=None, entry=None))
            for i in sorted(i for k in removes for i in p.of_row(k, "remove")):
                bulk_ops.append(SimpleNamespace(op="delete", id=i, move_days=None, fields=None, entry=None))
            patches, result = ops.bulk(w2, bulk_ops, new_id, False, today=today, now=now) if bulk_ops else ([], {})
            patches = list(patches) + catch_patches
            if result.get("refused"):
                first = result["refused"][0]
                msg = first.get("message") if isinstance(first, dict) else getattr(first, "message", str(first))
                raise OpsError(409, msg, [issue("error", "request", None, None, msg)], {"garmin": "stale"})
            return patches, bool(catch_patches)

        if p.several and (moves or removes):         # a change the rules refuse is refused before anything is written
            from alex import batch
            trial = _with(now_ws, link_patches(p, now_ws, stamp, moved))
            patches, thaw = changes(trial)
            batch.prepare(trial, ops.with_legs(trial, patches, today, now, thaw=thaw), today)
        GS._pulls.pop(pull_id, None)                 # one use
        backup_name = backup(BACKUP_REASON)
        save_links(LINKS_LABEL, lambda w: link_patches(p, w, stamp, moved))
        res_change, touched = None, []
        if moves or removes:
            patches, thaw = changes(ws())
            parts = []
            if moves:
                parts.append(f"{len(moves)} moved")
            if removes:
                parts.append(f"{len(removes)} removed")
            if patches:
                label = f"Changes from Garmin ({', '.join(parts)})"
                res_change = write(label, patches, unfreeze=True) if thaw else write(label, patches)
                touched = [p_.path[1] for p_ in patches]
        return {"moved": len(moves), "removed": len(removes), "kept": kept, "links": len(p.links),
                "change_id": getattr(res_change, "change_id", None), "backup": backup_name, "touched": touched}
    finally:
        GS._busy.release()
