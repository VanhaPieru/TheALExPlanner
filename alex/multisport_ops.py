"""Making, changing, previewing and separating a multisport session (WP17 M8, docs/sports/multisport.md):
what the routes ``/api/calendar/multi`` and ``/api/preview/multi`` and the batch's ``join_sessions`` and
``separate_sessions`` do. Pure, as ``alex/ops.py``: patches for one undoable change, or ``OpsError``.

The rules, and what happens to the other legs of a session a write touches, are ``ops.with_legs``' and
``ops.check_multi``'s: every write goes through them. Moving, copying, catching up and unfreezing need nothing here.
"""
from __future__ import annotations

import copy
import dataclasses
import datetime as dt
import random
from typing import Any, Callable, Dict, List, Mapping, Optional, Sequence, Tuple

from alex import messages
from alex import model as M
from alex import multisport as MS
from alex import ops
from alex.engine import Engine, EngineError
from alex.messages import msg as _m
from alex.store import Patch

#: The keys of a leg beside its session, and of the whole on leg 1, as a body gives them.
LEG_KEYS = ("gap", "time", "km")
#: What ``fields`` of a leg may not hold: the whole has one date, time of day and start, and ``multi`` is made here.
WHOLE_FIELDS = ("id", "date", "slot", "start", "multi")


def find(ws: M.Workspace, id_: str) -> List[M.CalendarEntry]:
    """The legs of the multisport session ``id_`` on the calendar (404 without any)."""
    legs = MS.legs_of(ws.calendar, id_)
    if not legs:
        raise ops.not_found("multisport session", id_)
    return legs


def _session(ws: M.Workspace, leg: Mapping[str, Any], i: int, new_id: Callable[[], str]) -> Tuple[M.CalendarEntry, bool]:
    """The session of ``legs[i]`` and whether it is new: one there (``entry``, with ``fields`` changed when it has some) or
    a new one (``fields`` alone)."""
    where = f"body.legs[{i}]"
    fields = copy.deepcopy(leg.get("fields"))
    if leg.get("entry") is None and not isinstance(fields, dict):
        raise ops.bad_request(_m("multisport.leg_needs", "leg {leg} needs 'entry' (a session's id) or 'fields' (a new "
                                 "session's)", leg=i + 1), where)
    for k in WHOLE_FIELDS:
        (fields or {}).pop(k, None)
    cur = None
    if leg.get("entry") is not None:
        cur = ops.find_item(ws.calendar, "id", leg["entry"], "calendar entry")
        if not fields:
            return copy.deepcopy(cur), False
        data = {**M.to_dict(cur), **fields}
        if "workout" in fields and not fields.get("sport"):
            data["sport"] = ops.workout_sport(ws, fields["workout"]) or cur.sport
        sizes = [f for f in ops.SIZE_FIELDS.values() if fields.get(f) is not None]
        if len(sizes) == 1:                                     # one size replaces the other (D-W357)
            data.update({f: None for f in ops.SIZE_FIELDS.values() if f not in sizes and f not in fields})
        kept = M.to_dict(cur)
        for k in (*ops.SYSTEM_ENTRY_FIELDS, "from_plan"):       # never edited from outside
            data.pop(k, None)
            if k in kept:
                data[k] = kept[k]
    else:
        data = fields
    try:
        e = M.from_dict(M.CalendarEntry, data, f"{where}.fields")
    except ValueError as err:
        raise ops.bad_request(messages.text_of(err), f"{where}.fields") from None
    if cur is not None:
        return e, False
    return ops.clean_new_entry(e, new_id(), e.sport or ops.workout_sport(ws, e.workout) or ops.default_sport(ws)), True


def put(ws: M.Workspace, body: Mapping[str, Any], today: dt.date, now: dt.datetime, new_id: Callable[[], str],
        rng: Optional[random.Random] = None, take: bool = False) -> Tuple[List[Patch], str, List[M.CalendarEntry], str]:
    """``PUT /api/calendar/multi``: makes (no ``id``), changes or reorders a multisport session, its legs in the order of
    ``legs``. ``body`` holds only what was sent: a key of the whole (``slot``, ``start``, ``name``, ``transitions``,
    ``send_rest``, ``race``) or of a leg (``gap``, ``time``, ``km``) left out stays as it is, null clears it. A leg that
    isn't listed any more becomes a plain session. A session of another day or time of day is refused, unless it is a leg
    already: then the whole moves. ``take``: a leg of another multisport session may be taken from it.

    Returns the patches (they still go through ``ops.with_legs`` and ``ops.check_items``), the id, the legs and the change's
    label."""
    date = ops.parse_date(body.get("date"), "body.date")
    if date is None:
        raise ops.bad_request(_m("ops.entry_needs_date", "an entry needs a date"), "body.date")
    id_ = body.get("id") or None
    was = find(ws, id_) if id_ else []
    patches: List[Patch] = []
    if body.get("workouts"):
        ws = copy.copy(ws)
        ws.workouts = list(ws.workouts)
        for wo in body["workouts"]:
            made, obj, _ = ops.create_library(ws, "workout", wo, wo.sport or ops.default_sport(ws), rng)
            patches += made
            ws.workouts.append(obj)
    legs: List[M.CalendarEntry] = []
    fresh: List[bool] = []
    raw = list(body.get("legs") or [])
    for i, leg in enumerate(raw):
        e, new = _session(ws, leg, i, new_id)
        if any(x.id == e.id for x in legs):
            raise ops.bad_request(_m("multisport.twice", "{date}: the same session is there twice", date=e.date),
                                  f"body.legs[{i}].entry", "calendar", e.id)
        legs.append(e)
        fresh.append(new)
    if not MS.MIN_LEGS <= len(legs) <= MS.MAX_LEGS:
        raise ops.bad_request(_m("multisport.count", "a multisport session has {min} to {max} legs, not {count}",
                                 min=MS.MIN_LEGS, max=MS.MAX_LEGS, count=len(legs)), "body.legs")
    there = [e for e, new in zip(legs, fresh) if not new]
    slot = body["slot"] if "slot" in body else (was or there or [M.CalendarEntry()])[0].slot
    for i, (e, new) in enumerate(zip(legs, fresh)):
        if new or (e.multi is not None and e.multi.id == id_):
            continue
        if e.multi is not None and not take:
            raise ops.bad_request(_m("multisport.already", "{date}: '{name}' is already part of a multisport session: "
                                     "separate it first", date=e.date, name=_workout_name(ws, e)),
                                  f"body.legs[{i}].entry", "calendar", e.id)
        if e.date != date.isoformat():
            raise ops.bad_request(_m("multisport.day", "the legs of a multisport session are on the same day"),
                                  f"body.legs[{i}].entry", "calendar", e.id)
        if e.slot != slot:
            raise ops.bad_request(_m("multisport.slot", "the legs of a multisport session have the same time of day: "
                                     "change it first"), f"body.legs[{i}].entry", "calendar", e.id)
    head = was[0] if was else None
    whole = {k: body[k] if k in body else getattr(head.multi, k) if head else None for k in MS.FIRST_ONLY}
    whole["name"] = (whole["name"] or "").strip() or None
    whole = {k: v for k, v in whole.items() if v is not None and (k, v) not in (("transitions", True), ("send_rest", False))}
    start = body["start"] if "start" in body else head.start if head else legs[0].start
    if id_ is None:
        id_ = MS.new_id(legs[0].id, {e.multi.id for e in ws.calendar if e.multi is not None})
    stored = {e.id: e for e in ws.calendar}
    for i, (e, leg) in enumerate(zip(legs, raw)):
        own = e.multi
        e.multi = M.Multi(id=id_, leg=i + 1, **{k: leg[k] if k in leg else getattr(own, k, None) for k in LEG_KEYS},
                          **(whole if i == 0 else {}))
        if e.multi.gap is not None and MS.gap_seconds(e.multi.gap) == 0 and set(e.multi.gap) <= set("0:"):
            e.multi.gap = None                              # "0:00" is no transition planned
        if i == len(legs) - 1 and "gap" not in leg:
            e.multi.gap = None                              # it was before another one until now
        e.date, e.slot, e.start = date.isoformat(), slot, start if i == 0 else None
    after = copy.copy(ws)
    after.calendar = [e for e in ws.calendar if e.id not in {x.id for x in legs}] + legs
    for i, e in enumerate(legs):
        if e.id not in stored or stored[e.id].date != e.date:
            legs[i] = ops.freeze_if_past(after, e, today, now, stored.get(e.id))      # a past date freezes at once (D-W71)
    patches += [Patch(("calendar", e.id), None, M.to_dict(e)) for e in legs]
    kept = {e.id for e in legs}
    patches += [Patch(("calendar", e.id), None, M.to_dict(plain(e))) for e in was if e.id not in kept]
    text = f"{'Edit' if was else 'Join'} the multisport session on {date.isoformat()}"
    return patches, id_, legs, text


def _workout_name(ws: M.Workspace, e: M.CalendarEntry) -> str:
    return next((w.name for w in ws.workouts if w.id == e.workout), e.workout)


def plain(e: M.CalendarEntry) -> M.CalendarEntry:
    """The leg as a session of its own."""
    return dataclasses.replace(copy.deepcopy(e), multi=None)


def separate(ws: M.Workspace, id_: str, delete: bool = False) -> Tuple[List[Patch], Dict[str, Any], str]:
    """``DELETE /api/calendar/multi/{id}``: its legs as plain sessions of the same day, or (``delete``) all of them gone."""
    legs = find(ws, id_)
    ids = [e.id for e in legs]
    patches = [Patch(("calendar", e.id), None, None if delete else M.to_dict(plain(e))) for e in legs]
    result = {"created": [], "updated": [] if delete else ids, "deleted": ids if delete else [], "refused": []}
    return patches, result, f"{'Delete' if delete else 'Separate'} the multisport session on {legs[0].date}"


def join_body(ws: M.Workspace, ids: Sequence[str], name: Optional[str] = None,
              gaps: Optional[Sequence[Optional[str]]] = None) -> Dict[str, Any]:
    """The body of ``put`` that joins sessions already on the calendar, in the order given (the batch's
    ``join_sessions``). A session that is a leg brings the others of its multisport session, whose id is kept."""
    legs: List[M.CalendarEntry] = []
    for i in ids:
        e = ops.find_item(ws.calendar, "id", i, "calendar entry")
        if any(x.id == e.id for x in legs):
            continue
        mates = [e] if e.multi is None else [x for x in MS.legs_of(ws.calendar, e.multi.id)
                                             if x.id == e.id or x.id not in ids]
        legs += [x for x in mates if all(x.id != y.id for y in legs)]
    joined = next((e.multi.id for e in legs if e.multi is not None), None)
    body: Dict[str, Any] = {"date": legs[0].date if legs else None, "legs": [{"entry": e.id} for e in legs]}
    if joined:
        body["id"] = joined
    if name is not None:
        body["name"] = name
    for leg, gap in zip(body["legs"], gaps or []):
        leg["gap"] = gap
    return body


def preview(ws: M.Workspace, id_: str, left_out: Sequence[Mapping[str, Any]] = (), today: str = "") -> Dict[str, Any]:
    """``POST /api/preview/multi``: a multisport session as ``ws`` holds it (the caller wrote it in a working copy): its
    name, how long it lasts, its legs, and what a push would send of it and why not."""
    legs = MS.legs_of(ws.calendar, id_)
    engine = Engine(ws)
    prefix = ws.settings.garmin_prefix or ""
    names = ops.resolved_names(ws, legs)
    rows, errors = [], {}
    for e in legs:
        r = names[e.id]
        why, sec = None, None
        try:
            day = engine.resolve_day(e)
            engine.payload(day)
            sec = day.duration_s
        except EngineError as err:
            why = messages.text_of(err)
            errors[e.id] = why
        rows.append({"leg": e.multi.leg, "entry": e.id, "sport": e.sport, "workout": e.workout, "type": r["type"],
                     "name": MS.bare(r["name"], prefix) if r["name"] else None, "hash": r["hash"],
                     "seconds": round(sec) if sec else None, "gap": e.multi.gap, "time": e.multi.time, "km": e.multi.km,
                     "plan_only": bool(r.get("plan_only")), "sent": False, **messages.field("error", why)})
    whole = names[legs[0].id]["multi"]
    out_row = next((r for r in left_out if r["entry"] == legs[0].id), None)
    reason = None
    if whole["plan_only"]:
        reason = _m("multisport.stays", "One of its legs stays in the app, so nothing of it is sent to Garmin")
    elif out_row is not None:
        reason = out_row["message"]
    elif any(r["error"] and not r["plan_only"] for r in rows):       # its sport stops the push of the rest too
        reason = next(errors[r["entry"]] for r in rows if r["error"] and not r["plan_only"])
    sent = reason is None and not legs[0].frozen and legs[0].date >= today
    for r in rows:
        r["sent"] = sent and not r["plan_only"]
    return {"date": legs[0].date, "slot": legs[0].slot, "start": legs[0].start, "title": whole["title"],
            "seconds": whole["seconds"], "hash": whole["hash"], "plan_only": whole["plan_only"], "legs": rows,
            "sent": sent, **messages.field("not_sent", reason)}
