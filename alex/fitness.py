"""Max HR log and race-time predictor: the data side (docs/planned-vs-done.md#fitness-tools, #max-hr-log,
#race-time-predictor; D-W340…D-W352).

Reads only (D-W340): the open athlete's workspace (profile, calendar links, ``garmin_sync.hr_marks``) and activity cache
(``alex/activities.py read_index`` / ``read_activity``). No Garmin call, no file written. The rules are the sport's
(``SportModule.fitness_tools()``: ``alex/sports/run_fitness.py`` for running, D-W342; the log also has rides, WP17 M7:
``SportModule.max_hr_tools()``); this module joins the data.

What writes, and only on a click (``alex/api.py``): ``use_max_hr_profile`` (*Use as max HR*, D-W344: never lower, source
``{method: "max_hr_log", date}``, from today or as a QoL-16 dated change), ``add_race_profile`` (*Add to recent races*,
D-W350) and ``marks_after`` (a ``real`` / ``spike`` mark, D-W345). Each returns the new value; the API writes it as one
undoable change.

Reading every detail file of a year is ~220 gzip reads: each run's result is kept in memory, keyed by the athlete's
folder, the activity and its detail file's signature, and the profile values and links it depends on.
"""
from __future__ import annotations

import copy
import datetime as dt
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from alex import activities as A
from alex import matching
from alex import model as M
from alex import ops
from alex.messages import msg as _m
from alex.profile import overlay, pending_changes, period_of, put_value
from alex.sports import enabled_keys, get_sport

SOURCE_METHOD = "max_hr_log"            # D-W344: the method of an applied max in profile.sources
WINDOWS = {"12m": 365, "8w": 56, "all": None}
MARKS = ("real", "spike")

_memo: Dict[Tuple[str, int], Tuple[Any, Any, Dict[str, Any]]] = {}


def reset() -> None:
    """Forget the in-memory results (a test; an athlete switch needs none: the folder is in the key)."""
    _memo.clear()


# ============================================================================= the inputs
def tools_for(ws: M.Workspace, sport: Optional[str] = None) -> Tuple[str, Any]:
    """The sport the tools work for (the one asked, else the workspace default) and its rules module. 422 for a sport
    without them."""
    key = sport or ops.default_sport(ws)
    try:
        mod = get_sport(key).fitness_tools()
    except KeyError:
        mod = None
    if mod is None:
        raise ops.bad_request(_m("fitness.no_tools", "the race-time predictor is for runs only (not for '{sport}')",
                                 sport=str(key)), "sport")
    return key, mod


def log_tools_for(ws: M.Workspace, sport: Optional[str] = None) -> Tuple[str, Any]:
    """The same for the max HR log. 422 for a sport without one, or one asked for that the athlete hasn't enabled."""
    key = sport or ops.default_sport(ws)
    if sport:
        ops.need_enabled(ws, sport)
    tools = get_sport(key).max_hr_tools()
    if tools is None:
        raise ops.bad_request(_m("fitness.no_max_hr_log", "there is no max HR log for {sport}", sport=ops.sport_label(key)),
                              "sport")
    return key, tools


def has_predictor(sport: str) -> bool:
    return get_sport(sport).fitness_tools() is not None


def max_label(sport: str) -> str:
    """What *Use as max HR* sets, for the change's label."""
    return get_sport(sport).max_hr_tools().MAX_LABEL


def _index_rows(folder: Any) -> Optional[List[Dict[str, Any]]]:
    """The cache's index rows, None when nothing was read yet (or the cache can't be read: it is disposable)."""
    if folder is None:
        return None
    try:
        idx = A.read_index(folder)
    except A.CacheError:
        return None
    return None if idx is None else list(idx.get("activities") or [])


def _signature(folder: Any, aid: int) -> Optional[Tuple[int, int]]:
    try:
        st = A.activity_path(folder, aid).stat()
    except OSError:
        return None
    return st.st_mtime_ns, st.st_size


def _record(folder: Any, aid: int) -> Optional[Dict[str, Any]]:
    try:
        return A.read_activity(folder, aid)
    except A.CacheError:
        return None


class _Links:
    """What the plan says about each linked activity: the session, its name, race or not, its race distance, quality."""

    def __init__(self, ws: M.Workspace, tools: Any):
        self.by_activity: Dict[int, M.CalendarEntry] = {e.actual.activity_id: e for e in ws.calendar
                                                          if matching.is_linked(e.actual)}
        self._ws, self._tools = ws, tools
        self._eng: Any = None
        self._race_days = self._plan_race_entries(ws)
        self._races = {e.multi.id for e in ws.calendar if e.multi is not None and (e.multi.race or e.id in self._race_days)}
        self._cache: Dict[str, Dict[str, Any]] = {}

    @property
    def _engine(self) -> Any:
        if self._eng is None:
            from alex.engine import Engine
            self._eng = Engine(self._ws)
        return self._eng

    @staticmethod
    def _plan_race_entries(ws: M.Workspace) -> Dict[str, str]:
        """Session id -> "final" | "tune_up" for the sessions made from a plan's race day."""
        out: Dict[str, str] = {}
        for inst in ws.plan_instances:
            try:
                plan = ops.instance_plan(ws, inst)
            except Exception:                                   # a broken instance never stops a read
                continue
            races = {d.id: d.race for d in plan.days if d.race in ("final", "tune_up")}
            for e in ops.instance_entries(ws, inst):
                if e.from_plan and e.from_plan.day in races:
                    out[e.id] = races[e.from_plan.day]
        return out

    def info(self, entry: M.CalendarEntry) -> Dict[str, Any]:
        """``{entry, name, race (bool), race_km, quality, leg, race_leg}`` of a session; ``leg``: of a multisport session,
        ``race_leg``: of one that is a race."""
        if entry.id in self._cache:
            return self._cache[entry.id]
        name, race_km, has_race_set, quality = None, None, False, False
        snap = entry.frozen_snapshot
        if snap is not None:
            name, quality = snap.name or None, bool(snap.quality)
        try:
            day = self._engine.resolve_day(entry)
            name = name or day.name
            quality = quality or self._engine.is_quality(day.type_key)
            for use in day.uses:
                if self._tools.RACE_SET_KIND and use.kind == self._tools.RACE_SET_KIND:
                    has_race_set = True
                    race_km = race_km or (use.km or None)
        except Exception:                                       # a session the engine can't build: no plan facts
            pass
        out = {"entry": entry.id, "name": name, "race": has_race_set or entry.id in self._race_days,
               "race_km": race_km, "quality": quality, "leg": entry.multi is not None,
               "race_leg": entry.multi is not None and entry.multi.id in self._races}
        self._cache[entry.id] = out
        return out

    def of(self, aid: int) -> Optional[Dict[str, Any]]:
        e = self.by_activity.get(aid)
        return self.info(e) if e is not None else None


def _day(row: Dict[str, Any]) -> Optional[str]:
    return matching.activity_day(row)


def _runs(ws: M.Workspace, rows: List[Dict[str, Any]], sport: str, since: Optional[str]) -> List[Dict[str, Any]]:
    return [r for r in rows if matching.activity_sport(r, [sport]) == sport and _day(r)
            and (since is None or _day(r) >= since)]


def _analysis(folder: Any, row: Dict[str, Any], link: Optional[Dict[str, Any]], prof: Dict[str, Any], mark: Optional[str],
              tools: Any, imperial: bool) -> Dict[str, Any]:
    """One activity's max HR reading and, for a run, its efforts (kept in memory while nothing it depends on changes)."""
    aid = int(row["id"])
    sig = _signature(folder, aid) if row.get("detail") == "full" else None
    params = (sig, row.get("max_hr"), row.get("avg_hr"), row.get("distance_m"), row.get("duration_s"),
              tuple(sorted(prof.items())), mark, tuple(sorted((link or {}).items())), imperial)
    key = (str(Path(folder)), aid)
    hit = _memo.get(key)
    if hit is not None and hit[0] == sig and hit[1] == params:
        return hit[2]
    rec = _record(folder, aid) if sig is not None else None
    summary = (rec or {}).get("summary") or {}
    series = (rec or {}).get("series") or None
    laps = (rec or {}).get("laps") or []
    event = summary.get("eventTypeKey")
    context = tools.context_of(event_type=event, race_link=bool(link and link["race"]),
                               quality=bool(link and link["quality"]), avg_hr=row.get("avg_hr"),
                               profile_max=prof["max"])
    reading = tools.max_hr_reading(series, row.get("max_hr"), profile_max=prof["max"],
                                   context=context, mark=mark, **tools.reading_inputs(prof))
    # one leg of a multisport race says little of a race of its own: no effort of it is told
    leg = bool(link and (link["race_leg"] or (link["leg"] and context == "race")))
    efforts = [] if leg or not hasattr(tools, "activity_efforts") else tools.activity_efforts(
        {"id": aid, "date": _day(row), "distance_m": row.get("distance_m"), "duration_s": row.get("duration_s"),
         "avg_hr": row.get("avg_hr"), "is_race": context == "race", "race_km": link["race_km"] if link else None,
         "series": series, "laps": laps},
        profile_max=prof["max"], lthr=prof["lthr"], pace_10k=prof["pace_10k"], imperial=imperial)
    out = {"context": context, "event_type": event, "reading": reading, "efforts": efforts}
    _memo[key] = (sig, params, out)
    return out


def _since(today: dt.date, days: Optional[int]) -> Optional[str]:
    return None if days is None else (today - dt.timedelta(days=days)).isoformat()


def _marks(ws: M.Workspace) -> Dict[str, str]:
    return dict(ws.garmin_sync.hr_marks or {})


# ============================================================================= the max HR log
def max_hr_log(ws: M.Workspace, folder: Any, today: dt.date, window: str = "12m",
               sport: Optional[str] = None) -> Dict[str, Any]:
    """``GET /api/fitness/max-hr``: every run (or ride) of the window, newest first, with its reading; the headline; the
    profile's value; the offer (only above the profile max, D-W344). A sport with a max of its own that isn't set is
    compared with the shared one: ``profile.shared`` is then true."""
    if window not in WINDOWS:
        raise ops.bad_request(_m("fitness.bad_window", "window is one of {choices}, not {value}",
                                 choices=", ".join(WINDOWS), value=str(window)), "window")
    sport, tools = log_tools_for(ws, sport)
    prof = tools.profile_inputs(ws.profile)
    path, current = _max_in_use(ws.profile, tools)
    src = (ws.profile.sources or {}).get(path)
    profile = {"max": current, "source": M.to_dict(src) if src else None}
    if path != tools.MAX_PATHS[0]:
        profile["shared"] = True
    rows_in = _index_rows(folder)
    base = {"sport": sport, "window": window, "since": _since(today, WINDOWS[window]), "profile": profile,
            "read": rows_in is not None, "rows": [], "shown": 0, "hidden": 0,
            "headline": {"best": None, "unchecked": None, "offer": None, "close": None, "below_by": None},
            "offer": None, "constants": _constants(tools)}
    if not rows_in:
        return base
    links = _Links(ws, tools)
    marks = _marks(ws)
    imperial = ws.settings.units == "imperial"
    out_rows = []
    for r in sorted(_runs(ws, rows_in, sport, base["since"]), key=lambda x: (x.get("start_local") or "", x["id"]),
                    reverse=True):
        link = links.of(int(r["id"]))
        a = _analysis(folder, r, link, prof, marks.get(str(r["id"])), tools, imperial)
        rd = a["reading"]
        shown = bool(prof["max"] is None or (rd["max_hr"] is not None and rd["max_hr"] >= tools.SHOW_PCT * prof["max"]))
        out_rows.append({
            "id": int(r["id"]), "date": _day(r), "start_local": r.get("start_local"),
            "name": (link or {}).get("name") or r.get("name"), "entry": (link or {}).get("entry"),
            "distance_m": r.get("distance_m"), "duration_s": r.get("duration_s"), "avg_hr": r.get("avg_hr"),
            "max_hr": rd["max_hr"], "held_peak": rd["held_peak"], "context": a["context"], "detail": rd["detail"],
            "flag": rd["flag"], **_text("flag_text", rd["flag_text"]), "mark": rd["mark"], "clean": rd["clean"],
            "value": rd["value"],
            "can_use": bool(rd["value"] is not None and (prof["max"] is None or rd["value"] > prof["max"])),
            "shown": shown})
    head = tools.headline(out_rows, prof["max"])
    base.update(rows=out_rows, shown=sum(1 for x in out_rows if x["shown"]),
                hidden=sum(1 for x in out_rows if not x["shown"]),
                headline={"best": _brief(head["best"]), "unchecked": _brief(head["unchecked"]), "offer": head["offer"],
                          "close": head["close"], "below_by": head["below_by"]})
    if head["offer"] is not None:
        best = head["best"]
        base["offer"] = _offer(best["held_peak"], best["date"], best["id"], today, tools.MAX_PATHS[0])
    return base


def _text(name: str, value: Any) -> Dict[str, Any]:
    from alex.messages import field
    return field(name, value)


def _brief(row: Optional[Dict[str, Any]]) -> Optional[Dict[str, Any]]:
    if row is None:
        return None
    return {k: row.get(k) for k in ("id", "date", "name", "context", "max_hr", "held_peak", "detail", "flag")}


def _offer(value: int, date: str, aid: int, today: dt.date, path: str) -> Dict[str, Any]:
    """What *Use as max HR* sends: the value, its source, and the QoL-16 change dialog's ``preset`` (``from`` today)."""
    source = {"method": SOURCE_METHOD, "date": date}
    part: Any = int(value)
    for key in reversed(path.split(".")):
        part = {key: part}
    return {"value": int(value), "activity_id": aid, "date": date, "source": source,
            "preset": {"from": today.isoformat(), **part, "sources": {path: source}}}


def _constants(tools: Any) -> Dict[str, Any]:
    return {"held_peak_s": tools.HELD_PEAK_S, "show_pct": tools.SHOW_PCT, "close_bpm": tools.CLOSE_BPM,
            "hard_avg_pct": tools.HARD_AVG_PCT}


# ============================================================================= Use as max HR (D-W344)
def _max_in_use(profile: M.Profile, tools: Any) -> Tuple[str, Optional[int]]:
    """The max HR the sport uses and its path: the first of ``tools.MAX_PATHS`` with a value."""
    for path in tools.MAX_PATHS:
        value: Any = profile
        for key in path.split("."):
            value = getattr(value, key, None)
        if value is not None:
            return path, value
    return tools.MAX_PATHS[0], None


def max_in_force(profile: M.Profile, on: str, tools: Any) -> Optional[int]:
    """The max HR the sport uses on ``on`` (today's value with the planned changes dated on or before it)."""
    changes = pending_changes(profile)
    return _max_in_use(overlay(profile, changes[:period_of(changes, on)]), tools)[1]


def use_max_hr_profile(ws: M.Workspace, folder: Any, today: dt.date, activity_id: int, from_: Optional[str],
                       sport: Optional[str] = None) -> Tuple[M.Profile, int, Optional[str]]:
    """*Use as max HR* of one run of the log: ``(new profile, value, from)``. ``from_`` None or today: ``hr.max`` and
    ``sources["hr.max"] = {method: "max_hr_log", date: <the run's day>}`` now; a later date: a QoL-16 change on that
    date (merged into the change already there) setting the same. A sport with a max of its own sets that one
    (``tools.MAX_PATHS[0]``), never the shared one. Refused (422): a run not in the log, a run whose reading is not
    offered (flagged, marked spike, no detail), a value not above the max in force on that date (D-W344: never lower), a
    date before today (days before today are frozen)."""
    log = max_hr_log(ws, folder, today, "all", sport)
    tools = log_tools_for(ws, sport)[1]
    path = tools.MAX_PATHS[0]
    row = next((r for r in log["rows"] if r["id"] == activity_id), None)
    if row is None:
        raise ops.not_found("activity", str(activity_id))
    if row["value"] is None:
        raise ops.bad_request(_m("fitness.not_offered", "the max HR of activity {id} is not offered: {why}",
                                 id=str(activity_id), why=row["flag_text"] or _m("fitness.marked_spike",
                                                                                 "marked as a spike")), "activity_id")
    day = from_ or today.isoformat()
    try:
        when = dt.date.fromisoformat(day)
    except ValueError:
        raise ops.bad_request(_m("fitness.bad_from", "'from' is a date (YYYY-MM-DD), not {value}", value=str(day)),
                              "from") from None
    if when < today:
        raise ops.bad_request(_m("fitness.from_past", "a max HR applies from today ({today}) or later: days before today "
                                 "are frozen", today=today.isoformat()), "from")
    value = int(row["value"])
    current = max_in_force(ws.profile, day, tools)
    if current is not None and value <= current:
        raise ops.bad_request(_m("fitness.not_higher", "{value} bpm is not above the max HR in force on {date} ({max} "
                                 "bpm): the max HR log never lowers it", value=value, date=day, max=current),
                              "activity_id")
    source = M.ProfileSource(method=SOURCE_METHOD, date=row["date"])
    prof = copy.deepcopy(ws.profile)
    if when == today:
        put_value(prof, path, value)
        prof.sources = dict(prof.sources or {}, **{path: source})
        return prof, value, None
    history = list(prof.history or [])
    hit = next((c for c in history if c.from_ == day and not c.applied), None)
    if hit is None:
        hit = M.ProfileChange(from_=day)
        history.append(hit)
    put_value(hit, path, value)
    hit.sources = dict(hit.sources or {}, **{path: source})
    prof.history = history
    return prof, value, day


# ============================================================================= the race-time predictor
def _efforts(ws: M.Workspace, folder: Any, today: dt.date, sport: str, tools: Any) -> List[Dict[str, Any]]:
    prof = tools.profile_inputs(ws.profile)
    since = _since(today, 365)
    typed = [e for e in tools.typed_efforts([M.to_dict(r) for r in _races(ws.profile, sport)], tools.race_seconds)
             if not e.get("date") or e["date"] >= since]
    found: List[Dict[str, Any]] = []
    rows = _index_rows(folder) or []
    if rows:
        links = _Links(ws, tools)
        marks = _marks(ws)
        imperial = ws.settings.units == "imperial"
        for r in _runs(ws, rows, sport, since):
            link = links.of(int(r["id"]))
            a = _analysis(folder, r, link, prof, marks.get(str(r["id"])), tools, imperial)
            for e in a["efforts"]:
                found.append(dict(e, name=(link or {}).get("name") or r.get("name"), entry=(link or {}).get("entry")))
    out = tools.dedupe(typed + found)
    out.sort(key=lambda e: (-e["vdot"], e.get("date") or ""))
    for e in out:
        e["addable"] = e["kind"] in tools.ADDABLE_KINDS and not _in_races(ws, e, sport, tools)
    return out


def _races(profile: M.Profile, sport: str) -> List[M.RaceResult]:
    return get_sport(sport).race_results(profile)


def _in_races(ws: M.Workspace, effort: Dict[str, Any], sport: str, tools: Any) -> bool:
    for r in _races(ws.profile, sport):
        if r.date == effort.get("date") and r.distance_km and abs(r.distance_km - effort["distance_km"]) <= (
                effort["distance_km"] * tools.RACE_DISTANCE_TOL):
            return True
    return False


def next_race(ws: M.Workspace, today: dt.date, tools: Any, sport: str) -> Optional[Dict[str, Any]]:
    """The next final race of ``sport`` in an applied race-anchored plan (planned-vs-done.md#race-time-predictor), never
    one leg of a multisport race: ``{date, entry, distance_km, distance_key}``."""
    links = None
    best = None
    for inst in ws.plan_instances:
        if inst.anchor != "race" or inst.removed or not inst.anchor_date or inst.anchor_date < today.isoformat():
            continue
        try:
            plan = ops.instance_plan(ws, inst)
        except Exception:
            continue
        finals = {d.id for d in plan.days if d.race == "final"}
        for e in ops.instance_entries(ws, inst):
            if (e.from_plan and e.from_plan.day in finals and e.date >= today.isoformat() and e.sport == sport
                    and e.multi is None):
                if best is None or e.date < best[0].date:
                    best = (e, inst)
    if best is None:
        return None
    e = best[0]
    links = links or _Links(ws, tools)
    km = links.info(e)["race_km"] or e.km
    std = tools.standard_distance(km) if km else None
    return {"date": e.date, "entry": e.id, "distance_km": std[1] if std else km,
            "distance_key": std[0] if std else None}


def _row_paces(table: Dict[str, Dict[str, Any]]) -> Dict[str, Dict[str, Any]]:
    for row in table.values():
        row["s_per_km"] = round(row["daniels"] / row["distance_km"], 1)
    return table


def predict(ws: M.Workspace, folder: Any, today: dt.date, effort: Any = None, average: Optional[List[str]] = None,
            goal: Optional[Dict[str, Any]] = None, sport: Optional[str] = None) -> Dict[str, Any]:
    """``POST /api/fitness/predict``: the efforts (sorted by VDOT), the one used (``effort``: an effort id of the list,
    or a typed race ``{distance_km, time, date?}``; default D-W347), or the average of two (``average``: two ids), the
    prediction table, the next final race, and the goal column (``goal``: ``{distance_km?, time}``; the distance
    defaults to the next final race's)."""
    sport, tools = tools_for(ws, sport)
    efforts = _efforts(ws, folder, today, sport, tools)
    recent_from = _since(today, tools.RECENT_DAYS)
    default = tools.default_effort(efforts, recent_from)
    by_id = {e["id"]: e for e in efforts}

    def find(eid: Any) -> Dict[str, Any]:
        e = by_id.get(str(eid))
        if e is None:
            raise ops.bad_request(_m("fitness.unknown_effort", "unknown effort {id}: use an id of the efforts list",
                                     id=str(eid)), "effort")
        return e

    used: List[Dict[str, Any]]
    if average:
        if len(average) != 2 or len(set(map(str, average))) != 2:
            raise ops.bad_request(_m("fitness.average_two", "average takes two different effort ids"), "average")
        used = [find(x) for x in average]
    elif isinstance(effort, dict):
        sec = tools.race_seconds(effort.get("time"))
        km = effort.get("distance_km")
        if not sec or not isinstance(km, (int, float)) or km <= 0 or not tools.race_possible(km, sec):
            raise ops.bad_request(_m("fitness.bad_effort", "a typed effort needs a distance above 0 km and a time that fits "
                                                           "it (m:ss or h:mm:ss)"),
                                  "effort")
        used = [dict(tools.typed_efforts([{"distance_km": km, "time": effort.get("time"), "date": effort.get("date")}],
                                         tools.race_seconds)[0], id="typed:body")]
    elif effort is not None:
        used = [find(effort)]
    else:
        used = [default] if default else []
    table = _table(used, tools, recent_from) if used else None
    nxt = next_race(ws, today, tools, sport)
    return {"sport": sport, "efforts": efforts, "default": default["id"] if default else None,
            "used": [u["id"] for u in used], "based_on": used[0] if len(used) == 1 else None,
            "table": table, "order": list(tools.TARGETS), "next_race": nxt,
            "goal": _goal(goal, nxt, table, tools) if goal else None,
            "read": _index_rows(folder) is not None}


def _table(used: List[Dict[str, Any]], tools: Any, recent_from: str) -> Dict[str, Dict[str, Any]]:
    tables = [tools.predict(u["distance_km"], u["seconds"], segment=u["kind"] in tools.SEGMENT_KINDS,
                            old=bool(u.get("date") and u["date"] < recent_from)) for u in used]
    if len(tables) == 1:
        out = tables[0]
    else:
        out = {}
        for key in tables[0]:
            rows = [t[key] for t in tables]
            out[key] = {"distance_km": rows[0]["distance_km"],
                        **{c: round(sum(r[c] for r in rows) / len(rows), 1) for c in ("daniels", "riegel", "cameron")},
                        "low": min(r["low"] for r in rows), "high": max(r["high"] for r in rows),
                        "own": all(r["own"] for r in rows), "marathon_note": any(r["marathon_note"] for r in rows)}
    return _row_paces(out)


def _goal(goal: Dict[str, Any], nxt: Optional[Dict[str, Any]], table: Optional[Dict[str, Dict[str, Any]]],
          tools: Any) -> Dict[str, Any]:
    sec = tools.race_seconds(goal.get("time"))
    km = goal.get("distance_km") or (nxt or {}).get("distance_km")
    if not sec or not isinstance(km, (int, float)) or km <= 0 or not tools.race_possible(km, sec):
        raise ops.bad_request(_m("fitness.bad_goal", "a goal needs a distance above 0 km (default: the next final race's) "
                                 "and a time that fits it (m:ss or h:mm:ss)"), "goal")
    g = tools.goal_table(float(km), sec)
    std = tools.standard_distance(float(km))
    predicted = None
    if table:
        if std and std[0] in table:
            predicted = table[std[0]]["daniels"]
    return {"distance_km": float(km), "distance_key": std[0] if std else None, "seconds": sec,
            "time": tools.fmt_time(sec), "vdot": g["vdot"], "times": g["times"], "predicted": predicted,
            "gap_s": round(predicted - sec, 1) if predicted is not None else None}


# ============================================================================= Add to recent races (D-W350)
def add_race_profile(ws: M.Workspace, folder: Any, today: dt.date, effort_id: str,
                     sport: Optional[str] = None) -> Tuple[M.Profile, Dict[str, Any]]:
    """The profile with the effort appended to *Recent races* (``{distance_km, time, date}``). Refused (422): an unknown
    effort, a segment or lap (only races and time trials), one already in the list (same date and distance)."""
    sport, tools = tools_for(ws, sport)
    e = next((x for x in _efforts(ws, folder, today, sport, tools) if x["id"] == str(effort_id)), None)
    if e is None:
        raise ops.bad_request(_m("fitness.unknown_effort", "unknown effort {id}: use an id of the efforts list",
                                 id=str(effort_id)), "effort")
    if e["kind"] not in tools.ADDABLE_KINDS:
        raise ops.bad_request(_m("fitness.not_addable", "only a race or a time trial goes to recent races, not a {kind}",
                                 kind=e["kind"]), "effort")
    if _in_races(ws, e, sport, tools):
        raise ops.bad_request(_m("fitness.already_in_races", "recent races already have a {distance} km race on {date}",
                                 distance=round(e["distance_km"], 2), date=str(e.get("date"))), "effort")
    prof = copy.deepcopy(ws.profile)
    race = M.RaceResult(distance_km=round(e["distance_km"], 3), time=tools.fmt_time(e["seconds"]), date=e.get("date"))
    _races(prof, sport).append(race)
    return prof, M.to_dict(race)


# ============================================================================= marks (D-W345)
def marks_after(ws: M.Workspace, folder: Any, activity_id: int, mark: Optional[str]) -> M.GarminSync:
    """``garmin_sync`` with the mark of one run or ride set (``real`` / ``spike``) or cleared (None). 404 for an activity not
    in the cache, 422 for one of a sport that is not enabled."""
    if mark is not None and mark not in MARKS:
        raise ops.bad_request(_m("fitness.bad_mark", "mark is real, spike or null, not {value}", value=str(mark)), "mark")
    row = next((r for r in _index_rows(folder) or [] if r.get("id") == activity_id), None)
    if row is None:
        raise ops.not_found("activity", str(activity_id))
    if matching.activity_sport(row, enabled_keys(ws.profile)) is None:
        raise ops.bad_request(_m("fitness.not_a_run", "activity {id} is not of a sport you use, so its max HR can't be marked",
                                 id=str(activity_id)), "activity_id")
    gs = copy.deepcopy(ws.garmin_sync)
    marks = dict(gs.hr_marks or {})
    if mark is None:
        marks.pop(str(activity_id), None)
    else:
        marks[str(activity_id)] = mark
    gs.hr_marks = dict(sorted(marks.items())) or None
    return gs
