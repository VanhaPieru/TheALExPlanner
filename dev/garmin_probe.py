"""Garmin activity probe (QoL-18, docs/planned-vs-done.md): what Garmin's activity answers hold.

    python dev/garmin_probe.py                      the athlete the app opens, the last 5 activities
    python dev/garmin_probe.py --athlete Jamie      another athlete's saved login (name or id)
    python dev/garmin_probe.py --count 10 --detail 1 --out probe.txt
    python dev/garmin_probe.py --type strength --count 30 --out probe.txt     the newest activity of a type

Read-only. It uses the athlete's saved Garmin login (a password-locked one asks for its password; no new login),
lists the last ``--count`` activities, then, for the newest one or two runs (``--detail``), calls the read-only calls
the app needs or could use: summary, laps, step details, splits (three kinds), weather, HR zones, and the details (time
series) with ``maxpoly=0`` (no track) at ``maxchart`` 2,000 and 10,000. About 10 requests per activity, 0.5 s apart.

It prints **field names, types and nesting only, never a value**: no dates, distances, ids, names or coordinates.
Numbers it adds are its own: list lengths, the answer's size in bytes, the sample count of the details and the seconds
per sample. Keys that aren't names (numbers, dates) are counted, not shown. It also lists the keys that look like a
workout / schedule / calendar-item / plan id (does an activity say which planned workout it came from?
garmin-format.md#activities) and the keys that look like a position (the whitelists drop them,
planned-vs-done.md#privacy). Paste the output into the conversation.

``--type WORD`` (docs/garmin-format.md#not-verified-on-a-device) takes the newest activity whose type key
contains the word (several, separated by commas: ``cycling,biking,virtual_ride``) instead of the newest runs: 7 calls, plus
the sets of a strength activity, the swim details of a swim, and 3 calls for each leg a multisport activity names (9 legs
at most). It then prints a few kinds and yes / no answers beside the names: the type keys, the step number and the type
of each lap or set, whether the weights look like grams, the unit of the sets' times, their order and whether reps were
counted, whether a lap is a whole number of pool lengths, and how the legs relate to the whole. None of them is a value of
the person's: no reps, weight, distance, time, date, id, place or title.

Nothing is written unless ``--out FILE`` is given (the same text, names only). Nothing is changed on Garmin: it never
calls an upload, delete, schedule, track, map or download call. Never run by the tests against Garmin: they use
``tests/fakes.py``.
"""
from __future__ import annotations

import argparse
import datetime as dt
import json
import re
import sys
import time
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

DEFAULT_COUNT = 5
PAUSE_S = 0.5
MAXCHARTS = (2000, 10000)
#: The calls made for each probed activity: (label, library method, keyword arguments). All read-only.
DETAIL_CALLS = (
    ("summary", "get_activity", {}),
    ("laps", "get_activity_laps", {}),
    ("step_details", "get_activity_step_details", {}),
    ("splits", "get_activity_splits", {}),
    ("typed_splits", "get_activity_typed_splits", {}),
    ("split_summaries", "get_activity_split_summaries", {}),
    ("weather", "get_activity_weather", {}),
    ("hr_zones", "get_activity_hr_in_timezones", {}),
) + tuple((f"details_maxchart_{n}", "get_activity_details", {"maxchart": n, "maxpoly": 0}) for n in MAXCHARTS)
#: The calls of ``--type``, those for some types only (a word of the type key -> the call), and those of each leg.
TYPE_CALLS = tuple(c for c in DETAIL_CALLS if c[0] in ("summary", "laps", "splits", "typed_splits", "split_summaries",
                                                       "hr_zones", "details_maxchart_2000"))
EXTRA_CALLS = (("strength", ("exercise_sets", "get_activity_exercise_sets", {})),
               ("swimming", ("swim_details", "get_activity_swim_details", {"maxchart": MAXCHARTS[0], "maxpoly": 0})))
LEG_CALLS = tuple(c for c in TYPE_CALLS if c[0] in ("summary", "laps", "details_maxchart_2000"))
MAX_LEGS = 9
MAX_STEPS_SHOWN = 200
#: Never called (a test checks): they return the track or the original file.
NEVER = ("get_activity_polyline", "get_activity_map_details", "download_activity")

_NAME = re.compile(r"^[A-Za-z_][A-Za-z0-9_]{0,63}$")
_WORDS = re.compile(r"[a-z]+|[A-Z][a-z]*|[0-9]+")
LINK_WORDS = {"workout", "workouts", "schedule", "scheduled", "calendar", "plan", "plans", "training", "event", "course",
              "coach"}
ID_WORDS = {"id", "ids", "uuid", "pk"}
POSITION_WORDS = {"lat", "latitude", "lon", "longitude", "lng", "location", "poly", "polyline", "geo", "map", "url",
                  "position", "coordinates", "coordinate", "gps", "point", "points"}


class ProbeStop(Exception):
    """Stop the probe (``code`` is the exit code); the message is printed as it is."""

    def __init__(self, message: str, code: int = 1):
        super().__init__(message)
        self.code = code


# ============================================================================= shapes (names and types, never values)
def _kind(v: Any) -> str:
    if v is None:
        return "null"
    if isinstance(v, bool):
        return "bool"
    if isinstance(v, int):
        return "int"
    if isinstance(v, float):
        return "float"
    if isinstance(v, str):
        return "str"
    if isinstance(v, list):
        return "list"
    if isinstance(v, dict):
        return "dict"
    return type(v).__name__


def _new() -> Dict[str, Any]:
    return {"types": set(), "fields": {}, "odd": None, "odd_count": 0, "item": None, "lens": []}


def merge(shape: Dict[str, Any], v: Any) -> Dict[str, Any]:
    """Adds ``v``'s structure to ``shape``: the types seen, a dict's keys (keys that aren't names are merged into one
    "other keys" entry and only counted), a list's items merged into one item shape and its lengths."""
    shape["types"].add(_kind(v))
    if isinstance(v, dict):
        for k, x in v.items():
            if isinstance(k, str) and _NAME.match(k):
                merge(shape["fields"].setdefault(k, _new()), x)
            else:
                shape["odd_count"] += 1
                shape["odd"] = merge(shape["odd"] or _new(), x)
    elif isinstance(v, list):
        shape["lens"].append(len(v))
        for x in v:
            shape["item"] = merge(shape["item"] or _new(), x)
    return shape


def shape_of(v: Any) -> Dict[str, Any]:
    return merge(_new(), v)


def _type_text(shape: Dict[str, Any]) -> str:
    parts = []
    for t in sorted(shape["types"]):
        if t == "list":
            lens = shape["lens"]
            n = f"{min(lens)}" if min(lens) == max(lens) else f"{min(lens)}..{max(lens)}"
            item = shape["item"]
            parts.append(f"list[{n}]" + (f" of {_type_text(item)}" if item is not None else ""))
        else:
            parts.append(t)
    return " | ".join(parts)


def render(shape: Dict[str, Any], indent: int = 1) -> List[str]:
    """The nested field list of a shape, one ``name: types`` line per field."""
    out: List[str] = []
    pad = "  " * indent
    target = shape
    while target["item"] is not None and not target["fields"] and target["odd"] is None:     # list of lists / of dicts
        target = target["item"]
    for name in sorted(target["fields"], key=str.lower):
        sub = target["fields"][name]
        out.append(f"{pad}{name}: {_type_text(sub)}")
        out += render(sub, indent + 1)
    if target["odd"] is not None:
        out.append(f"{pad}<{target['odd_count']} keys that are not names (numbers, dates...)>: {_type_text(target['odd'])}")
        out += render(target["odd"], indent + 1)
    return out


def walk_keys(v: Any, path: str = "") -> List[tuple]:
    """(path, key, value) for every named key at any depth (list items share their list's path)."""
    out = []
    if isinstance(v, dict):
        for k, x in v.items():
            if isinstance(k, str) and _NAME.match(k):
                p = f"{path}.{k}" if path else k
                out.append((p, k, x))
                out += walk_keys(x, p)
    elif isinstance(v, list):
        for x in v:
            out += walk_keys(x, f"{path}[]")
    return out


def _words(key: str) -> List[str]:
    return [w.lower() for w in _WORDS.findall(key)]


def link_like(key: str) -> Optional[str]:
    """"id" when the key looks like the id of a workout / schedule / calendar item / plan, "name" when it only mentions
    one of them, else None."""
    words = _words(key)
    if not LINK_WORDS & set(words):
        return None
    return "id" if words and words[-1] in ID_WORDS else "name"


def position_like(key: str) -> bool:
    return bool(POSITION_WORDS & set(_words(key)))


def _set_or_null(values: List[Any]) -> str:
    seen = {"null" if v is None or v == "" or v == [] or v == {} else "set" for v in values}
    return {frozenset({"set"}): "has a value", frozenset({"null"}): "always empty"}.get(frozenset(seen), "sometimes empty")


def flagged(answers: Dict[str, Any]) -> Dict[str, Dict[str, List[str]]]:
    """Per kind ("id", "name", "position"): ``path`` -> how filled, over every answer (paths prefixed by the label)."""
    found: Dict[str, Dict[str, List[Any]]] = {"id": {}, "name": {}, "position": {}}
    for label, answer in answers.items():
        for path, key, value in walk_keys(answer):
            where = label + ("" if path.startswith("[") else ".") + path
            kind = link_like(key)
            if kind:
                found[kind].setdefault(where, []).append(value)
            if position_like(key):
                found["position"].setdefault(where, []).append(value)
    return {k: {p: _set_or_null(vals) for p, vals in v.items()} for k, v in found.items()}


def _size(answer: Any) -> int:
    return len(json.dumps(answer, ensure_ascii=False, default=str).encode("utf-8"))


def describe(label: str, method: str, answer: Any) -> List[str]:
    lines = [f"{label}  ({method}): {_type_text(shape_of(answer))}, {_size(answer):,} bytes"]
    return lines + render(shape_of(answer))


def describe_details(answer: Any, duration_s: Optional[float]) -> List[str]:
    """The details answer's channels (the names in ``metricDescriptors``: names of data, not values) and samples."""
    if not isinstance(answer, dict):
        return []
    lines = []
    descs = answer.get("metricDescriptors")
    if isinstance(descs, list):
        chans = []
        for d in descs:
            if not isinstance(d, dict):
                continue
            key = d.get("key")
            unit = d.get("unit", {}).get("key") if isinstance(d.get("unit"), dict) else None
            name = key if isinstance(key, str) and _NAME.match(key) else "<not a name>"
            chans.append(name + (f" ({unit})" if isinstance(unit, str) and _NAME.match(unit) else ""))
        lines.append(f"  channels ({len(chans)}): " + (", ".join(chans) if chans else "none"))
    rows = answer.get("activityDetailMetrics")
    if isinstance(rows, list):
        per = f", about {duration_s / len(rows):.1f} s per sample" if duration_s and rows else ""
        lines.append(f"  samples: {len(rows):,}{per}")
    poly = answer.get("geoPolylineDTO")
    lines.append(f"  polyline: {'none' if not poly else 'PRESENT (maxpoly=0 still returned a track)'}")
    return lines


# ============================================================================= kinds and yes / no answers (--type)
STEP_KEY = "wktStepIndex"
STEP_TYPE_KEYS = ("setType", "intensityType")
GRAMS_ABOVE = 1000
YARD_M = 0.9144
_TYPE_KEY = re.compile(r"^[a-z][a-z0-9_]{0,39}$")
_STEP_TYPE = re.compile(r"^[A-Za-z][A-Za-z_]{0,29}$")


def _number(v: Any) -> Optional[float]:
    return float(v) if isinstance(v, (int, float)) and not isinstance(v, bool) else None


def _share(flags: List[bool]) -> str:
    return "all" if flags and all(flags) else "some" if any(flags) else "none"


def _yes(v: Optional[bool]) -> str:
    return "can't tell" if v is None else "yes" if v else "no"


def type_key_text(key: str) -> str:
    """A Garmin type key ("lap_swimming"), only when it looks like one."""
    return key if _TYPE_KEY.match(key) else "<not a type key>"


def step_facts(label: str, answer: Any) -> List[str]:
    """For every list whose rows have a step number or a lap / set type: the two of each row, in order."""
    lists: Dict[str, List[str]] = {}

    def walk(v: Any, path: str) -> None:
        if isinstance(v, dict):
            for k, x in v.items():
                walk(x, f"{path}.{k}" if isinstance(k, str) and _NAME.match(k) else f"{path}.<key>")
        elif isinstance(v, list):
            for x in v:
                if isinstance(x, dict) and (STEP_KEY in x or any(k in x for k in STEP_TYPE_KEYS)):
                    n = x.get(STEP_KEY)
                    word = next((x[k] for k in STEP_TYPE_KEYS if x.get(k)), None)
                    step = str(n) if isinstance(n, int) and not isinstance(n, bool) and 0 <= n < 1000 else (
                        "none" if n is None else "<not a step number>")
                    kind = "no type" if word is None else (
                        word if isinstance(word, str) and _STEP_TYPE.match(word) else "<not a type>")
                    lists.setdefault(f"{path}[]", []).append(f"{step} {kind}")
                walk(x, f"{path}[]")
    walk(answer, label)
    return [f"  step number and type of each row, {path}: " + ", ".join(rows[:MAX_STEPS_SHOWN])
            + (f" … ({len(rows) - MAX_STEPS_SHOWN} more)" if len(rows) > MAX_STEPS_SHOWN else "")
            for path, rows in lists.items()]


def weight_fact(answer: Any) -> str:
    """Whether the sets' weights look like grams, never one of them."""
    weights = [w for _p, k, v in walk_keys(answer) if k == "weight" for w in [_number(v)] if w is not None and w > 0]
    said = f"{_share([w > GRAMS_ABOVE for w in weights])} of them above {GRAMS_ABOVE}" if weights else "no set has one"
    return f"  weights of the sets (empty and 0 left out): {said}"


def set_facts(answer: Any, activity_s: Any) -> List[str]:
    """What the app must know of the sets to show them, never a rep, a time or a date: the unit of their times, whether they
    come in the order they were done, and whether the watch counted reps."""
    rows = [x for x in _rows(answer.get("exerciseSets") if isinstance(answer, dict) else answer) if isinstance(x, dict)]
    done = [x for x in rows if x.get("setType") == "ACTIVE"]
    lasted, whole = sum(_number(x.get("duration")) or 0 for x in rows), _number(activity_s)
    starts = [x.get("startTime") for x in rows]
    ordered = starts == sorted(starts) if starts and all(isinstance(s, str) and s for s in starts) else None
    counted = _share([not _number(x.get("repetitionCount")) for x in done]) if done else "no set of type ACTIVE"
    return [f"  the sets together last more than ten times the activity (times in thousandths): "
            f"{_yes(lasted > 10 * whole if lasted and whole else None)}",
            f"  the sets are in the order of their start times: {_yes(ordered)}",
            f"  ACTIVE sets without a rep counted (0 or empty): {counted}"]


def pool_facts(answers: Dict[str, Any]) -> List[str]:
    """Whether the distances of the laps are whole numbers of pool lengths, never one of them nor the pool."""
    pool = None
    rows: Dict[str, List[float]] = {}
    for label, answer in answers.items():
        for path, key, v in walk_keys(answer):
            n = _number(v)
            if n is None or n <= 0:
                continue
            words = _words(key)
            if pool is None and "pool" in words and "length" in words and "unit" not in words:
                pool = n
            if key == "distance" and "[]" in path:
                rows.setdefault(f"{label}{'' if path.startswith('[') else '.'}{path}", []).append(n)
    if pool is None:
        return ["  pool length: no key names one"]
    readings = {"centimetres": pool / 100} if pool > 200 else {"metres": pool, "yards": pool * YARD_M}

    def whole(d: float, length: float) -> bool:
        return round(d / length) >= 1 and abs(d / length - round(d / length)) <= 0.02
    out = []
    for path, ds in rows.items():
        unit, length = max(readings.items(), key=lambda r: sum(whole(d, r[1]) for d in ds))
        out.append(f"  whole numbers of pool lengths, {path} (0 left out): {_share([whole(d, length) for d in ds])}"
                   f" (the pool length read as {unit})")
    return out or ["  whole numbers of pool lengths: no row has a distance"]


def child_ids(summary: Any) -> List[int]:
    """The ids of the legs a summary names: a list of ids under a key whose words include "child"."""
    out: List[int] = []
    for _path, key, value in walk_keys(summary):
        if {"child", "children"} & set(_words(key)) and isinstance(value, list):
            out += [int(x) for x in value if not isinstance(x, bool) and (isinstance(x, int) or (
                isinstance(x, str) and x.isdigit()))]
    return list(dict.fromkeys(out))


def _duration(summary: Any) -> Optional[float]:
    dto = summary.get("summaryDTO") if isinstance(summary, dict) else None
    return _number(dto.get("duration")) if isinstance(dto, dict) else None


def _workout_ids(*answers: Any) -> set:
    return {str(v) for a in answers for _p, k, v in walk_keys(a)
            if link_like(k) == "id" and "workout" in _words(k) and v and isinstance(v, (int, str))}


def leg_facts(row: Dict[str, Any], summary: Any, legs: Dict[int, Any], rows: List[Dict[str, Any]]) -> List[str]:
    """How the legs relate to the whole: kinds and yes / no answers. ``legs``: id -> its summary (None: no answer)."""
    listed = {r.get("activityId"): r for r in rows}
    durations = [_duration(s) for s in legs.values()]
    whole = _duration(summary) or _number(row.get("duration"))
    adds = (abs(sum(durations) - whole) <= whole / 100) if whole and all(d is not None for d in durations) else None
    mine = _workout_ids(row, summary)
    theirs = [_workout_ids(s, listed.get(i)) for i, s in legs.items()]
    same = bool(set.intersection(mine, *theirs)) if mine and all(theirs) else None
    return [
        "  type keys of the legs, in order: " + ", ".join(
            type_key_text(_type_key(s)) if isinstance(s, dict) else "no answer" for s in legs.values()),
        f"  the legs are rows of the list too: {_share([i in listed for i in legs])}",
        f"  the legs' durations add up to the whole's, within 1 %: {_yes(adds)}",
        f"  a workout id on the whole: {_yes(bool(mine))}; on the legs: {_share([bool(t) for t in theirs])}; "
        f"the same one: {_yes(same)}",
    ]


# ============================================================================= the probe
def _rows(answer: Any) -> List[Dict[str, Any]]:
    """The activity rows of a list answer (the library types ``get_activities`` as a dict or a list)."""
    if isinstance(answer, list):
        return [r for r in answer if isinstance(r, dict)]
    if isinstance(answer, dict):
        for v in answer.values():
            if isinstance(v, list) and v and all(isinstance(r, dict) for r in v):
                return v
    return []


def _type_key(row: Dict[str, Any]) -> str:
    t = row.get("activityType") or row.get("activityTypeDTO") or {}
    return str(t.get("typeKey") or "") if isinstance(t, dict) else ""


def pick(rows: List[Dict[str, Any]], n: int) -> List[int]:
    """Positions (in the list) of the activities to probe: the newest runs, else the newest of any kind."""
    runs = [i for i, r in enumerate(rows) if "running" in _type_key(r) and r.get("activityId") is not None]
    other = [i for i, r in enumerate(rows) if i not in runs and r.get("activityId") is not None]
    return (runs + other)[:n]


def pick_type(rows: List[Dict[str, Any]], words: List[str], n: int) -> List[int]:
    """Positions of the newest activities whose type key contains one of ``words``."""
    return [i for i, r in enumerate(rows) if r.get("activityId") is not None
            and any(w in _type_key(r) for w in words)][:n]


def _error_text(e: BaseException) -> str:
    """The error's class and HTTP status, never its message (it may hold a URL with an id)."""
    m = re.search(r"(?<!\d)([45]\d\d)(?!\d)", str(e))
    return type(e).__name__ + (f" (HTTP {m.group(1)})" if m else "")


def run_probe(g, count: int = DEFAULT_COUNT, detail: int = 2, today: Optional[dt.date] = None,
              sleep: Callable[[float], None] = time.sleep, say: Callable[[str], None] = print,
              lines: Optional[List[str]] = None, types: Optional[List[str]] = None) -> List[str]:
    """Probe the account behind client ``g``; every line is passed to ``say`` as it comes and added to ``lines``
    (returned). A 429 or a refused login raises (the lines so far stay in ``lines``); any other error of one call is
    reported and the probe goes on. ``types`` (``--type``): the newest activities of those types instead of the runs."""
    from alex import garmin_tools as GT
    lines = [] if lines is None else lines

    def out(text: str = "") -> None:
        lines.append(text)
        say(text)

    def call(method: str, *args, **kw):
        fn = getattr(g, method, None)
        if fn is None:
            return None, "not in this version of the library"
        try:
            return fn(*args, **kw), None
        except Exception as e:                      # noqa: BLE001 - a Garmin answer, reported by kind
            if GT.error_kind(e) in ("rate_limited", "login_required"):
                raise
            return None, _error_text(e)
        finally:
            sleep(PAUSE_S)

    try:
        from importlib.metadata import version as _dist_version
        version = _dist_version("garminconnect")
    except Exception:                               # noqa: BLE001
        version = "unknown"
    today = today or dt.date.today()
    out("Garmin activity probe (read-only): field names, types and nesting; never a value.")
    if types:
        out("With --type, also: type keys, the step number and type of each lap or set, and yes / no answers.")
    out(f"python-garminconnect: {version}")
    out()
    listed, err = call("get_activities", 0, count)
    rows = _rows(listed)
    answers: Dict[str, Any] = {}
    if err:
        out(f"list  (get_activities): {err}")
    else:
        answers["list"] = listed
        out(f"Listed {len(rows)} activities (asked for {count}).")
        out(f"list  (get_activities): {_type_text(shape_of(listed))}, {_size(listed):,} bytes")
        out("  one row (all rows merged):")
        for line in render(shape_of(rows), 2):
            out(line)
    by_date, err = call("get_activities_by_date", (today - dt.timedelta(days=13)).isoformat(), today.isoformat())
    if err:
        out(f"list by date  (get_activities_by_date, last 14 days): {err}")
    else:
        answers["list_by_date"] = by_date
        mine = set(shape_of(rows)["item"]["fields"]) if rows else set()
        theirs = set(shape_of(_rows(by_date))["item"]["fields"]) if _rows(by_date) else set()
        out(f"list by date  (get_activities_by_date, last 14 days): {_type_text(shape_of(by_date))}; "
            + ("same row fields as get_activities" if mine == theirs else
               f"row fields only here: {', '.join(sorted(theirs - mine)) or 'none'}; "
               f"only in get_activities: {', '.join(sorted(mine - theirs)) or 'none'}"))
    out()
    chosen = pick_type(rows, types, max(0, detail)) if types else pick(rows, max(0, detail))
    if not chosen:
        out(f"No activity of that type among the {len(rows)} listed: try a higher --count, or another word."
            if types and detail else "No activity to look at in detail.")

    def look(label: str, aid: Any, calls, duration: Optional[float]) -> Dict[str, Any]:
        """The calls of one activity, described; what each answered, by its name."""
        got: Dict[str, Any] = {}
        for name, method, kw in calls:
            answer, err = call(method, aid, **kw)
            out()
            if err:
                out(f"{label}.{name}  ({method}): {err}")
                continue
            answers[f"{label}.{name}"] = got[name] = answer
            for line in describe(f"{label}.{name}", method, answer):
                out(line)
            if method == "get_activity_details" or (isinstance(answer, dict) and "metricDescriptors" in answer):
                for line in describe_details(answer, duration):
                    out(line)
        return got

    def facts(label: str, row: Dict[str, Any], got: Dict[str, Any]) -> None:
        """What ``--type`` says beside the names, and the legs of a multisport activity."""
        key = _type_key(row)
        said = [line for name in ("laps", "exercise_sets", "swim_details") if name in got
                for line in step_facts(f"{label}.{name}", got[name])]
        if "exercise_sets" in got:
            said.append(weight_fact(got["exercise_sets"]))
            said += set_facts(got["exercise_sets"], row.get("duration"))
        if "swimming" in key:
            said += pool_facts({"list": row, **{f"{label}.{k}": v for k, v in got.items() if k in (
                "summary", "laps", "swim_details")}})
        ids = [i for i in child_ids(got.get("summary")) if i != row["activityId"]]
        if ids:
            legs = {}
            for n, leg in enumerate(ids[:MAX_LEGS], start=1):
                summary = look(f"{label}.leg{n}", leg, LEG_CALLS, None).get("summary")
                legs[leg] = summary
            said += [f"  legs the summary names: {len(ids)}"
                     + (f" (the first {MAX_LEGS} looked at)" if len(ids) > MAX_LEGS else "")]
            said += leg_facts(row, got.get("summary"), legs, rows)
        elif "multi" in key:
            said.append("  legs the summary names: none (no list of ids under a key with \"child\")")
        out()
        out(f"{label}, kinds and answers:")
        for line in said or ["  none"]:
            out(line)
    for n, pos in enumerate(chosen, start=1):
        row = rows[pos]
        label = f"A{n}"
        out("=" * 78)
        what = f"type key {type_key_text(_type_key(row))}" if types else (
            "a run" if "running" in _type_key(row) else "not a run")
        out(f"{label}: activity #{pos + 1} of the list ({what})")
        aid = row["activityId"]
        duration = row.get("duration") if isinstance(row.get("duration"), (int, float)) else None
        if types:
            extra = tuple(c for word, c in EXTRA_CALLS if word in _type_key(row))
            facts(label, row, look(label, aid, TYPE_CALLS + extra, duration))
        else:
            look(label, aid, DETAIL_CALLS, duration)
        out()
    flags = flagged(answers)
    out("=" * 78)
    out("Keys that look like a workout / schedule / calendar / plan id (a link to the planned workout?):")
    for path, filled in sorted(flags["id"].items()) or [("none", "")]:
        out(f"  {path}" + (f"  ({filled})" if filled else ""))
    out("Other keys that mention a workout / schedule / calendar / plan:")
    for path, filled in sorted(flags["name"].items()) or [("none", "")]:
        out(f"  {path}" + (f"  ({filled})" if filled else ""))
    out("Keys that look like a position (lat, lon, location, polyline, map, url...):")
    for path, filled in sorted(flags["position"].items()) or [("none", "")]:
        out(f"  {path}" + (f"  ({filled})" if filled else ""))
    out()
    out("Nothing was changed on Garmin.")
    return lines


def main(argv: Optional[List[str]] = None, client=None, sleep: Callable[[float], None] = time.sleep,
         today: Optional[dt.date] = None) -> int:
    ap = argparse.ArgumentParser(prog="python dev/garmin_probe.py", description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--athlete", metavar="NAME", help="the athlete whose saved Garmin login to use (name or id; default: "
                                                      "the one the app opens)")
    ap.add_argument("--count", type=int, default=DEFAULT_COUNT, help=f"activities to list (default {DEFAULT_COUNT})")
    ap.add_argument("--detail", type=int, choices=(0, 1, 2),
                    help="how many of them to look at in detail (default 2: about 10 requests each; 1 with --type)")
    ap.add_argument("--type", metavar="WORD", help="the newest activity whose Garmin type key contains this word (or one of "
                                                   "several, separated by commas), instead of the newest runs: strength, "
                                                   "cycling,biking,virtual_ride, lap_swimming, multi_sport")
    ap.add_argument("--out", metavar="FILE", help="also write the output (names only) to this file")
    a = ap.parse_args(argv)
    if a.count < 1 or a.count > 100:
        print("--count is 1 to 100.", file=sys.stderr)
        return 2
    types = None
    if a.type is not None:
        types = [w.strip().lower() for w in a.type.split(",") if w.strip()]
        if not types or not all(_TYPE_KEY.match(w) for w in types):
            print("--type is a word of a Garmin type key, such as strength or lap_swimming.", file=sys.stderr)
            return 2
    detail = a.detail if a.detail is not None else 1 if types else 2
    from alex import garmin_tools as GT
    lines: List[str] = []
    code = 0
    try:
        g = client
        if g is None:
            athlete = GT.resolve_athlete(a.athlete)
            tokens = GT.resolve_tokens(athlete, needs_out=False)
            print(GT.athlete_line(athlete, tokens), file=sys.stderr)        # whose login: never in the pasted output
            g = GT.login_cli(tokens)
        run_probe(g, a.count, detail, today=today, sleep=sleep, lines=lines, types=types)
    except GT.CliStop as e:
        print(str(e), file=sys.stderr)
        return e.code
    except Exception as e:                          # noqa: BLE001 - 429 or a refused login: say so, keep what was read
        kind = GT.error_kind(e)
        msg = {"rate_limited": GT.MSG_CLI_RATE_LIMITED, "login_required": GT.MSG_CLI_LOGIN}.get(kind)
        print(msg or f"Garmin answered with an error: {_error_text(e)}. Nothing was changed on Garmin.", file=sys.stderr)
        code = 1
    if a.out:
        Path(a.out).expanduser().write_text("\n".join(lines) + "\n", encoding="utf-8")
        print(f"Wrote {a.out} (names only).", file=sys.stderr)
    return code


if __name__ == "__main__":
    sys.exit(main())
