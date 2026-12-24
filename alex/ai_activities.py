"""QoL-22 add-on (docs/planned-vs-done.md#privacy, D-W280 as amended; docs/planned-vs-done.md#the-record): what an AI
may see of the planned-vs-done record and of completed activities. The app builds this itself (``GET
/api/activities/ai``), so the MCP server never receives a field that is stripped here. Pure functions: the route reads
the workspace and the cache and calls them.

**Every field is picked from a list** (a whitelist), never copied and then cleaned: a field nobody listed here cannot
reach an AI. The lists hold numbers, units and a few short words (a step's kind, a status, the weather's condition).

Never returned, at either level: coordinates (the app stores none, D-W291), the weather station, the place, activity
titles (Garmin's hold the city), free-text notes (the session's, a step's), device names or serials, Garmin activity /
workout / user ids, the Garmin account, links. An activity's id is replaced by ``act_N``, numbered in time order within
each list answer (``Numbering``) from a counter that never restarts (``ActivityIds``, Fix pack 2 R11): ``get_activity``
takes the ids of the last few list answers, and an id never names another activity.

Two levels (Level 1, with an area, is not offered: no location is stored):

- **Level 2, training only** (the default): the real date and the start *hour*; the planned session's name; the
  session's id (so the AI can edit that session with a previewed batch); altitude in metres in the series.
- **Level 3, less detail** (not anonymous: who asks for days knows which day 0 is): day numbers counted from ``from``
  (day 0) with the weekday instead of dates; no time of day; no names (the planned type and its steps only) and no
  session id; elevation relative to the start (start = 0 m).

Both: the summary, laps matched to the planned steps, the series by distance every 100 m (elapsed time, pace, heart rate,
cadence, power, temperature, elevation), the weather's numbers and its condition word.
"""
from __future__ import annotations

import datetime as dt
import re
import threading
from typing import Any, Callable, Dict, Iterable, List, Mapping, Optional, Sequence, Tuple

from alex import activities as A
from alex import matching as MA
from alex import model as M
from alex import planned_done as PD
from alex.sports import enabled_keys

KIND = "ai-activities"
LEVELS = (2, 3)
DEFAULT_LEVEL = 2
EVERY_M = 100                                   # the series is resampled by distance (planned-vs-done.md#privacy)
MAX_WEEKS = 53
WEEKDAYS = ("Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun")

LEVEL_TEXT = {
    2: "Level 2, training only: real dates and the start hour, the planned session's name; no activity titles, no "
       "place, no names of devices or people.",
    3: "Level 3, less detail: day numbers (day 0 = the first day asked for) with the weekday instead of dates, no time of "
       "day, no names, elevation relative to the start. Not anonymous: the dates follow from the days asked for.",
}
NEVER = "never shared at any level: GPS or place, activity titles, notes, device names or serials, Garmin ids"

#: What each part of an answer may hold.
DONE_KEYS = ("type", "detail", "distance_m", "duration_s", "moving_s", "elapsed_s", "avg_s_per_km", "avg_hr", "max_hr",
             "avg_cadence_spm", "elev_gain_m", "elev_loss_m", "avg_power_w", "load", "compliance_score", "feel", "rpe",
             "hr_zones_s", "hr_zones_low_bpm", "sets", "reps")     # sets, reps: two counts, never the exercises
STEP_ROW_KEYS = ("i", "from", "laps", "distance_m", "duration_s", "avg_s_per_km", "avg_hr", "max_hr", "avg_cadence_spm",
                 "avg_power_w", "elev_gain_m", "intensity_type", "compliance_score", "in_target", "off_by_s_per_km",
                 "off_by_bpm", "off_by_w")      # the watts: a sport that judges power only (planned_done.tells_watts)
LAP_KEYS = ("i", "distance_m", "duration_s", "avg_s_per_km", "avg_hr", "max_hr", "avg_cadence_spm", "avg_power_w",
            "elev_gain_m", "intensity_type", "compliance_score")
#: A sport's own rows (``planned_done``'s ``lines``: today the exercises of a strength session): numbers, and at Level 2 the
#: name the plan has for the line and its load as typed. At Level 3 it is "line 1", "line 2".
LINE_KEYS = ("i", "of", "other", "load_unknown")
LINE_PLANNED_KEYS = ("sets", "reps", "s", "m", "per_side", "load_kg")
LINE_SET_KEYS = ("reps", "s", "kg")
DIFF_KEYS = ("distance_m", "duration_s", "avg_s_per_km")
ROW_KEYS = ("type", "detail", "distance_m", "duration_s", "moving_s", "avg_hr", "max_hr", "elev_gain_m", "sets", "reps")
PLANNED_KEYS = ("source", "type", "quality", "distance_km", "duration_s_estimate")
SESSION_KEYS = ("slot", "sport", "status", "match", "shift_days", "frozen")


class AiLevelError(ValueError):
    """An activity level that isn't offered (only 2 and 3)."""


# ============================================================================= the level
def setting_level(ws: M.Workspace) -> int:
    """The athlete's level (``settings.ai_activity_level``; omitted = 2)."""
    return 3 if ws.settings.ai_activity_level == 3 else DEFAULT_LEVEL


def effective_level(setting: int, asked: Optional[int]) -> int:
    """The level an answer is built at: the setting, or a **stricter** one the tool asked for, never a looser one
    (a tool asking for 2 while the setting says 3 gets 3). ``AiLevelError`` for a level that isn't offered."""
    if asked is None:
        return setting
    if isinstance(asked, bool) or asked not in LEVELS:
        raise AiLevelError("the activity levels are 2 (training only) and 3 (less detail)")
    return max(setting, asked)


# ============================================================================= ids and dates of one answer
class Numbering:
    """``act_1``, ``act_2``…: one number per Garmin activity id in the answer that assigned them. ``resolve`` is how
    ``get_activity`` turns an id of that answer back into the app's own. With ``ids`` (the app's ``ActivityIds``) the
    numbers come from a counter that never restarts, so no two answers give the same id (Fix pack 2, R11); alone (a
    pure test) they start at 1."""

    def __init__(self, origin: Optional[dt.date] = None, folder: Any = None,
                 ids: Optional["ActivityIds"] = None) -> None:
        self.origin, self.folder, self.ids = origin, folder, ids
        self.to_real: Dict[str, int] = {}
        self._from_real: Dict[int, str] = {}

    def alias(self, real: int) -> str:
        name = self._from_real.get(real)
        if name is None:
            n = self.ids.take() if self.ids is not None else len(self._from_real) + 1
            name = f"act_{n}"
            self._from_real[real], self.to_real[name] = name, real
        return name

    def assign(self, ids: Iterable[int], start_of: Callable[[int], str]) -> None:
        """Number ``ids`` in time order (then by id), so the numbering says nothing but the order."""
        for i in sorted(set(ids), key=lambda x: (start_of(x) or "", x)):
            self.alias(i)

    def resolve(self, name: Any) -> Optional[int]:
        return self.to_real.get(str(name).strip().lower())


KEEP_ANSWERS = 5                                # list answers whose ids get_activity still takes
_ACT_ID = re.compile(r"act_(\d+)")


class ActivityIds:
    """The ``act_N`` ids an AI was given (memory only; Fix pack 2, R11). ``N`` never restarts while the app runs, so an
    id names one activity of the answer that gave it and never silently another (a later list, another AI client).
    The ids of the last ``KEEP_ANSWERS`` list answers (of the open athlete) resolve; an older one is ``stale``, one
    that was never given ``unknown``. An athlete switch forgets the answers but not the counter."""

    def __init__(self) -> None:
        self._next = 1
        self._answers: List[Numbering] = []
        self._lock = threading.Lock()

    def take(self) -> int:
        with self._lock:
            n, self._next = self._next, self._next + 1
            return n

    def answer(self, origin: dt.date, folder: Any) -> Numbering:
        """The numbering of a new list answer (``keep`` it once the answer is built)."""
        return Numbering(origin=origin, folder=folder, ids=self)

    def keep(self, num: Numbering) -> None:
        if not num.to_real:                     # an answer without ids doesn't push older ones out
            return
        with self._lock:
            self._answers.append(num)
            del self._answers[:-KEEP_ANSWERS]

    def forget(self) -> None:
        """An athlete switch: the ids given so far no longer resolve (``stale``); new ones go on counting."""
        with self._lock:
            self._answers.clear()

    def find(self, name: Any, folder: Any) -> Tuple[Optional[Numbering], Optional[int], str]:
        """``(numbering, real id, "ok")``, or ``(None, None, "stale" | "unknown")``."""
        key = str(name if name is not None else "").strip().lower()
        with self._lock:
            answers, issued = list(self._answers), self._next
        for num in reversed(answers):
            real = num.resolve(key)
            if real is not None:
                return (num, real, "ok") if num.folder == folder else (None, None, "stale")
        m = _ACT_ID.fullmatch(key)
        return None, None, "stale" if m and 1 <= int(m.group(1)) < issued else "unknown"


class When:
    """Dates at a level: Level 2 the real date (and the start hour); Level 3 the day number from ``origin`` and the
    weekday, never a time of day."""

    def __init__(self, level: int, origin: dt.date) -> None:
        self.level, self.origin = level, origin

    def _day(self, iso: Any) -> Optional[dt.date]:
        try:
            return dt.date.fromisoformat(str(iso)[:10])
        except (TypeError, ValueError):
            return None

    def date(self, iso: Any, key: str = "date") -> Dict[str, Any]:
        d = self._day(iso)
        if d is None:
            return {}
        if self.level == 2:
            return {key: d.isoformat()}
        out: Dict[str, Any] = {("day" if key == "date" else f"{key}_day"): (d - self.origin).days}
        if key == "date":
            out["weekday"] = WEEKDAYS[d.weekday()]
        return out

    def start(self, iso: Any) -> Dict[str, Any]:
        """A start time: Level 2 the date and the hour (not the minutes); Level 3 the day and the weekday."""
        out = self.date(iso)
        if self.level == 2 and out and isinstance(iso, str) and len(iso) >= 13 and iso[10] in "T ":
            try:
                out["hour"] = int(iso[11:13])
            except ValueError:
                pass
        return out

    def range(self, frm: dt.date, to: dt.date) -> Dict[str, Any]:
        if self.level == 2:
            return {"from": frm.isoformat(), "to": to.isoformat()}
        return {"from_day": 0, "to_day": (to - frm).days, "day_0_weekday": WEEKDAYS[frm.weekday()]}


def _pick(src: Mapping[str, Any], keys: Sequence[str]) -> Dict[str, Any]:
    return {k: src[k] for k in keys if k in src}


def _weather(w: Any) -> Optional[Dict[str, Any]]:
    """The numbers of the weather and its condition word; never a station or a position (the cache has none)."""
    out = _pick(A.stored_weather(w) if isinstance(w, dict) else {}, A.WEATHER_KEYS)
    return out or None


# ============================================================================= one activity
def done_block(d: Mapping[str, Any], level: int, when: When, num: Numbering) -> Dict[str, Any]:
    """The ``done`` block of the planned-vs-done record, as an AI may see it."""
    out: Dict[str, Any] = {"id": num.alias(d["activity_id"]), **when.start(d.get("start_local"))}
    out.update(_pick(d, DONE_KEYS))
    te = d.get("training_effect")
    if isinstance(te, dict) and any(v is not None for v in te.values()):
        out["training_effect"] = {k: te.get(k) for k in ("aerobic", "anaerobic")}
    wx = _weather(d.get("weather"))
    if wx:
        out["weather"] = wx
    return {k: v for k, v in out.items() if v is not None}


def lap_rows(laps: Sequence[Mapping[str, Any]], sport: Optional[str] = None) -> List[Dict[str, Any]]:
    watts = PD.tells_watts(sport, laps)
    return [_pick({"i": k, **PD.lap_metrics([lap], watts)}, LAP_KEYS) for k, lap in enumerate(laps)]


def line_rows(lines: Sequence[Mapping[str, Any]], level: int) -> List[Dict[str, Any]]:
    out = []
    for x in lines:
        row = _pick(x, LINE_KEYS)
        if "planned" in x:
            names = level == 2
            row["name"] = x["name"] if names else f"line {x['i'] + 1}"
            row["planned"] = _pick(x["planned"], LINE_PLANNED_KEYS + (("load",) if names else ()))
        if "sets" in x:
            row["sets"] = [_pick(s, LINE_SET_KEYS) for s in x["sets"]]
        out.append(row)
    return out


def _num(v: Any) -> bool:
    return isinstance(v, (int, float)) and not isinstance(v, bool)


def _mean(vals: Sequence[Any], digits: int) -> Optional[float]:
    xs = [float(v) for v in vals if _num(v)]
    if not xs:
        return None
    r = round(sum(xs) / len(xs), digits)
    return int(r) if r == int(r) else r


def series_by_distance(series: Mapping[str, Sequence[Any]], level: int, every_m: int = EVERY_M) -> Optional[Dict[str, Any]]:
    """The cached series resampled every ``every_m`` metres (planned-vs-done.md#privacy): one row per distance window
    (0-100 m, 100-200 m…, the last one shorter) as columns: ``dist_m`` (the window's end), ``t_s`` (elapsed seconds
    there), ``pace_s_per_km`` (the window's own), ``hr``, ``cadence``, ``power_w``, ``temp_c`` (means over the window)
    and the elevation: ``elev_m`` (altitude) at Level 2, ``elev_rel_m`` (the first sample = 0) at Level 3. A channel the
    device didn't record has no column. None when the activity has no distance or time channel (no way to resample by
    distance)."""
    t, d = series.get("t") or [], series.get("dist_m") or []
    n = min(len(t), len(d))
    pts: List[tuple] = []                                         # (elapsed s, distance m (never going back), index)
    dmax = 0.0
    for i in range(n):
        if _num(t[i]) and _num(d[i]):
            dmax = max(dmax, float(d[i]))
            pts.append((float(t[i]), dmax, i))
    if len(pts) < 2:
        return None
    windows: Dict[int, List[int]] = {}                            # window -> positions in pts
    for pos, (_tt, dd, _i) in enumerate(pts):
        windows.setdefault(max(0, int(-(-dd // every_m)) - 1), []).append(pos)       # (0, 100] is window 0
    keys = sorted(windows)
    elev_col = series.get("elev_m") or []
    base = next((float(v) for v in elev_col if _num(v)), 0.0) if level == 3 else 0.0
    cols: Dict[str, List[Any]] = {"dist_m": [], "t_s": [], "pace_s_per_km": []}
    chans = (("hr", "hr", 0), ("cadence", "cadence", 0), ("power_w", "power", 0), ("temp_c", "temp_c", 1))
    for name, _src, _dg in chans:
        cols[name] = []
    elev_name = "elev_rel_m" if level == 3 else "elev_m"
    cols[elev_name] = []
    prev_t, prev_d = pts[0][0], pts[0][1]
    for n_row, k in enumerate(keys):
        pos = windows[k]
        t1, d1, _ = pts[pos[-1]]
        if n_row == len(keys) - 1:                                # the last window ends where the run does
            t_end, d_end = t1, d1
        else:                                                     # the time the run crossed the mark, between two samples
            mark = (k + 1) * every_m
            t2, d2, _ = pts[pos[-1] + 1]
            t_end, d_end = (t1 + (t2 - t1) * (mark - d1) / (d2 - d1) if d2 > d1 else t1), float(mark)
        cols["dist_m"].append(int(round(d_end)))
        cols["t_s"].append(int(round(t_end)))
        cols["pace_s_per_km"].append(int(round((t_end - prev_t) / ((d_end - prev_d) / 1000))) if d_end > prev_d else None)
        prev_t, prev_d = t_end, d_end
        idx = [pts[x][2] for x in pos]
        for name, src, digits in chans:
            col = series.get(src) or []
            cols[name].append(_mean([col[i] for i in idx if i < len(col)], digits))
        e = _mean([elev_col[i] for i in idx if i < len(elev_col)], 1)
        cols[elev_name].append(None if e is None else round(e - base, 1) if level == 3 else e)
    cols = {k: v for k, v in cols.items() if any(x is not None for x in v)}
    return {"every_m": every_m, "rows": len(keys), "columns": cols,
            "elevation": "relative to the start (start = 0 m)" if level == 3 else "altitude in metres"}


# ============================================================================= the planned-vs-done record
def record(rec: Mapping[str, Any], level: int, when: When, num: Numbering) -> Dict[str, Any]:
    """One planned-vs-done record as an AI may see it (see the module text for what goes). ``rec`` is
    ``planned_done.planned_vs_done``."""
    s, pl = rec["session"], rec["planned"]
    session = {**({"id": s["id"]} if level == 2 else {}), **when.date(s.get("date")), **_pick(s, SESSION_KEYS)}
    planned = {**({"name": pl["name"]} if level == 2 and pl.get("name") else {}), **_pick(pl, PLANNED_KEYS)}
    if "steps" in pl:                                   # a step's free-text note is not shared
        planned["steps"] = [{"i": st["i"], "kind": st["kind"], "repeat": st.get("repeat"), "end": st.get("end"),
                             "target": st.get("target")} for st in pl["steps"]]
    out: Dict[str, Any] = {"session": session, "planned": planned,
                           "done": done_block(rec["done"], level, when, num) if rec.get("done") else None}
    if "steps" in rec:
        out["steps"] = [_pick(r, STEP_ROW_KEYS) for r in rec["steps"]]
    out["alignment"] = rec.get("alignment")
    if "laps" in rec:
        out["laps"] = [_pick(r, LAP_KEYS) for r in rec["laps"]]
    if "lines" in rec:
        out["lines"] = line_rows(rec["lines"], level)
    out["differences"] = _pick(rec.get("differences") or {}, DIFF_KEYS)
    ser = rec.get("series")
    if ser:                                              # what there is; the series itself is get_activity's, never a link
        out["series"] = {"available": [k for k in ser.get("available") or []], "samples": ser.get("samples"),
                         "interval_s": ser.get("interval_s")}
    else:
        out["series"] = None
    return out


def _week(w: Mapping[str, Any], when: When) -> Dict[str, Any]:
    out = {**when.date(w.get("week_start"), "week_start")}
    out.update({k: v for k, v in w.items() if k != "week_start" and (_num(v) or v is None)})
    return out


def _row(row: Mapping[str, Any], level: int, when: When, num: Numbering) -> Dict[str, Any]:
    """An index row without its title (``name``), its Garmin id (``id`` -> ``act_N``) or its exact start time."""
    out: Dict[str, Any] = {"id": num.alias(row["id"]), **when.start(row.get("start_local")), **_pick(row, ROW_KEYS)}
    pace = PD.pace(row.get("duration_s"), row.get("distance_m"))
    if pace is not None:
        out["avg_s_per_km"] = pace
    return {k: v for k, v in out.items() if v is not None}


def _start_of(rows: Mapping[int, Mapping[str, Any]]) -> Callable[[int], str]:
    return lambda i: str((rows.get(i) or {}).get("start_local") or "")


def head(view: str, level: int, when: When, frm: Optional[dt.date], to: Optional[dt.date],
         note: Optional[str] = None) -> Dict[str, Any]:
    out: Dict[str, Any] = {"kind": KIND, "view": view, "level": level, "level_text": LEVEL_TEXT[level], "never": NEVER}
    if note:
        out["level_note"] = note
    if frm is not None and to is not None:
        out["range"] = when.range(frm, to)
    return out


def planned_vs_done(ws: M.Workspace, frm: dt.date, to: dt.date, today: dt.date, rows: Sequence[Dict[str, Any]],
                    load_activity: Optional[Callable[[int], Optional[Dict[str, Any]]]], *, level: int, steps: bool,
                    read_range: MA.ReadRange, num: Numbering, note: Optional[str] = None) -> Dict[str, Any]:
    """``get_planned_vs_done``: per session the plan beside what was done (summary, laps matched to the steps, in
    target), the weeks' planned vs done km, and the activities no session took; no series."""
    when = When(level, frm)
    raw = PD.planned_vs_done_range(ws, frm, to, today, rows, load_activity=load_activity, steps=steps,
                                   read_range=read_range)
    by_id = {r.get("id"): r for r in rows}
    ids = [r["done"]["activity_id"] for r in raw["records"] if r.get("done")] + [x["id"] for x in raw["extras"]]
    num.assign(ids, _start_of(by_id))
    out = head("planned_vs_done", level, when, frm, to, note)
    out["sessions"] = [record(r, level, when, num) for r in raw["records"]]
    out["weeks"] = [_week(w, when) for w in raw["weeks"]]
    out["extras"] = [_row(by_id.get(x["id"]) or x, level, when, num) for x in raw["extras"]]
    out["steps_included"] = bool(steps)
    return out


def activities(ws: M.Workspace, frm: dt.date, to: dt.date, rows: Sequence[Dict[str, Any]], *, level: int,
               num: Numbering, note: Optional[str] = None) -> Dict[str, Any]:
    """``get_activities``: a summary of every activity read for the days ``frm``..``to`` (runs and other sports, on the
    plan or not), oldest first."""
    when = When(level, frm)
    linked = {e.actual.activity_id: e.id for e in ws.calendar if MA.is_linked(e.actual)}
    inside = [r for r in rows if frm.isoformat() <= (MA.activity_day(r) or "") <= to.isoformat()]
    num.assign([r["id"] for r in inside], _start_of({r["id"]: r for r in inside}))
    items = []
    for r in sorted(inside, key=lambda r: (r.get("start_local") or "", r["id"])):
        item = _row(r, level, when, num)
        item["status"] = MA.activity_status(r, set(linked), enabled_keys(ws.profile))
        if level == 2 and r["id"] in linked:
            item["session"] = linked[r["id"]]
        items.append(item)
    out = head("activities", level, when, frm, to, note)
    out["activities"] = items
    return out


def activity(ws: M.Workspace, real_id: int, row: Optional[Dict[str, Any]], rec: Optional[Dict[str, Any]], *, level: int,
             when: When, num: Numbering, with_series: bool, note: Optional[str] = None) -> Dict[str, Any]:
    """``get_activity``: one activity (summary, laps, the heart-rate zones, weather) and, with ``with_series``, the
    series every 100 m. Without a cached detail only the index row's numbers are there."""
    summary = PD.activity_summary(row, rec, None, real_id)
    out = head("activity", level, when, None, None, note)
    out["activity"] = done_block(summary, level, when, num)
    linked = next((e for e in ws.calendar if MA.is_linked(e.actual) and e.actual.activity_id == real_id), None)
    sport = linked.sport if linked is not None else MA.activity_sport(row or {}, enabled_keys(ws.profile))
    out["laps"] = lap_rows((rec or {}).get("laps") or [], sport)
    own = PD.own_rows(sport, None, rec).get("lines") if rec else None        # without the plan: each on its own
    if own:
        out["lines"] = line_rows(own, level)
    out["linked"] = linked is not None
    if linked is not None and level == 2:
        out["session"] = linked.id
    series = (rec or {}).get("series") or {}
    if with_series:
        res = series_by_distance(series, level)
        out["series"] = res
        if res is None:
            out["series_note"] = "no time series is kept for this activity" if not rec else "this activity has no distance channel"
    else:
        out["series"] = None
        out["series_available"] = bool(series.get("t"))
    if rec is None:
        out["detail_note"] = "only the summary is kept for this activity (no laps or series); the athlete can fetch its detail in the app"
    return out


# ============================================================================= fitness estimates (tools T4, D-W351)
LOG_ROW_KEYS = ("distance_m", "duration_s", "avg_hr", "max_hr", "held_peak", "context", "detail", "flag", "mark", "clean",
                "value")
EFFORT_KEYS = ("kind", "distance_key", "distance_km", "seconds", "time", "s_per_km", "avg_hr", "vdot", "whole", "lap")
TABLE_KEYS = ("distance_km", "daniels", "riegel", "cameron", "low", "high", "own", "marathon_note", "s_per_km")
HEADLINE_KEYS = ("context", "max_hr", "held_peak", "detail", "flag")


def _brief(row: Optional[Mapping[str, Any]], when: When, num: Numbering) -> Optional[Dict[str, Any]]:
    """A headline row: its ``act_N`` id, when, and numbers; never its name."""
    if not row:
        return None
    return {"id": num.alias(row["id"]), **when.date(row.get("date")), **_pick(row, HEADLINE_KEYS)}


def fitness_estimates(log: Mapping[str, Any], pred: Optional[Mapping[str, Any]], *, level: int, when: When, num: Numbering,
                      note: Optional[str] = None, sport: Optional[str] = None) -> Dict[str, Any]:
    """``get_fitness_estimates`` (D-W351): the max HR log and the race-time predictor as an AI may see them. Every field is
    picked from a list: no activity or session names, no Garmin ids (an activity is ``act_N``, an effort id carries it),
    no profile preset, no write route's body. Level 2 has the real dates; Level 3 day numbers from today (day 0; negative
    = days ago) with the weekday, no session ids. The flag is its code and numbers, never the text. Reads only.
    ``pred`` None: a sport with the log only (its rows are then ``activities``). ``sport``: named in the answer when given."""
    with_pred, pred = pred is not None, pred or {}
    rows = [r for r in log.get("rows") or [] if r.get("shown")]
    start: Dict[int, str] = {r["id"]: str(r.get("start_local") or "") for r in log.get("rows") or []}
    efforts = list(pred.get("efforts") or [])
    for e in efforts:
        if e.get("activity_id"):
            start.setdefault(e["activity_id"], str(e.get("date") or ""))
    num.assign(list(start), lambda i: start.get(i, ""))

    def eid(x: Any) -> Any:
        a, _, rest = str(x).partition(":")
        if a.isdigit():
            return f"{num.alias(int(a))}:{rest}"
        return x

    def effort(e: Mapping[str, Any]) -> Dict[str, Any]:
        return {"id": eid(e["id"]), **when.date(e.get("date")), **_pick(e, EFFORT_KEYS)}

    out_rows = []
    for r in rows:
        row = {"id": num.alias(r["id"]), **when.start(r.get("start_local")), **_pick(r, LOG_ROW_KEYS)}
        if r.get("flag_text_params"):
            row["flag_numbers"] = {k: v for k, v in r["flag_text_params"].items() if _num(v)}
        if level == 2 and r.get("entry"):
            row["session"] = r["entry"]
        out_rows.append({k: v for k, v in row.items() if v is not None})
    hl = log.get("headline") or {}
    prof = log.get("profile") or {}
    src = prof.get("source") or None
    offer = log.get("offer")
    max_hr = {
        "window": log.get("window"), "read": log.get("read"),
        "profile": {"max": prof.get("max"), **({"shared": True} if prof.get("shared") else {}),
                    **({"source": {"method": src.get("method"), **when.date(src.get("date"))}} if src else {})},
        "headline": {"best": _brief(hl.get("best"), when, num), "unchecked": _brief(hl.get("unchecked"), when, num),
                     "close": hl.get("close"), "below_by": hl.get("below_by")},
        "offer": ({"value": offer["value"], "activity": num.alias(offer["activity_id"]), **when.date(offer.get("date"))}
                  if offer else None),
        **({"runs": out_rows, "runs_hidden": log.get("hidden")} if with_pred else
           {"activities": out_rows, "activities_hidden": log.get("hidden")}),
        "rules": _pick(log.get("constants") or {}, ("held_peak_s", "show_pct", "close_bpm", "hard_avg_pct")),
    }
    table = pred.get("table")
    nxt = pred.get("next_race")
    predictor = {
        "read": pred.get("read"), "default": eid(pred["default"]) if pred.get("default") else None,
        "used": [eid(x) for x in pred.get("used") or []],
        "efforts": [effort(e) for e in efforts],
        "table": {k: _pick(v, TABLE_KEYS) for k, v in table.items()} if table else None, "order": pred.get("order"),
        "next_race": ({**when.date(nxt.get("date")), "distance_km": nxt.get("distance_km"),
                       "distance_key": nxt.get("distance_key")} if nxt else None),
    }
    out = head("fitness", level, when, None, None, note)
    if level == 3:
        out["days"] = "day numbers: day 0 = today, a negative number = that many days ago"
    if sport:
        out["sport"] = sport
    out["max_hr"] = max_hr
    if not with_pred:
        out["notes"] = ("a reading is an activity's own maximum or its 5-second held peak; a flagged one (jump, short, above) "
                        "may be a sensor spike; profile.shared: this sport has no max of its own and uses the shared one; only "
                        "the user can use a value, in Profile")
        return out
    out["predictor"] = predictor
    out["notes"] = ("a reading is a run's own maximum or its 5-second held peak; a flagged one (jump, short, cadence, early, "
                    "above) may be a sensor spike; only the user can use a value, in Profile; times are seconds, paces seconds "
                    "per km; the Daniels (VDOT) column is the headline, Riegel and Cameron are checks, low-high the range")
    return out
