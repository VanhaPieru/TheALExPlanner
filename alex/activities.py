"""QoL-18 B1 (docs/planned-vs-done.md#what-is-read-and-kept, #privacy, docs/garmin-format.md#activities): the data side
of "planned vs done". Pure functions that turn what Garmin answers about a completed activity into what the app keeps,
plus the cache files in ``<data folder>/garmin-cache/``. Nothing here talks to Garmin, matches an activity to a session
or builds the planned-vs-done record (B2, B3 and B4 do those).

What is kept, and what never is:
- Every Garmin answer goes through a **whitelist** (field names from the library's model and from what a probe of a real account found,
  garmin-format.md#activities): a field that is not listed is not kept. On top of that a **drop rule** removes, whatever
  a whitelist says, any key with a position word in its name (lat, lon, location, poly, geo, map, url ...) and these
  identity fields (owner*, userInfoDto, userProfileId, deviceId / deviceMetaDataDTO, userRoles, activityUUID,
  weatherStationDTO).
- The time series keeps nine channels as columns; ``directLatitude`` / ``directLongitude`` are not among them.
- D-W291: only location level ``none`` is built. ``settings.activity_location`` is read as ``none`` whatever it says
  (``activity_location``); there is no ``area`` or ``track`` code.

Files (``folder`` is the open athlete's data folder; the cache is disposable and can be read again from Garmin):
- ``garmin-cache/activities.json``: the index, one row per activity read (``index_row``);
- ``garmin-cache/activities/<id>.json.gz``: the full activity (``build_activity``), gzip JSON written atomically.
"""
from __future__ import annotations

import gzip
import json
import re
import unicodedata
from pathlib import Path
from typing import Any, Callable, Dict, Iterable, List, Optional, Tuple

from alex.store import atomic_write

CACHE_DIR = "garmin-cache"
INDEX_FILE = "activities.json"
ACTIVITY_DIR = "activities"
INDEX_KIND = "garmin-activities-cache"
ACTIVITY_KIND = "garmin-activity"
SCHEMA = 1
DETAIL_STATES = ("none", "full", "failed")

#: What the details call asks for: no polyline, and a ``maxchart`` big enough for one sample a second up to ~2 h 45.
DETAILS_MAXCHART = 10000
DETAILS_MAXPOLY = 0


class CacheError(Exception):
    """A cache file that can't be read (damaged, or written by a newer version). The cache is disposable: read again."""


# ============================================================================= location (D-W291)
def activity_location(settings: Any = None) -> str:
    """The location level in force: always ``none`` (D-W291). ``settings.activity_location`` is in schema 4 but read as
    ``none`` whatever it says, until a feature uses a position."""
    return "none"


# ============================================================================= the drop rule
_WORD = re.compile(r"[A-Z]+(?![a-z])|[A-Z]?[a-z]+|[0-9]+")
#: Whole words of a key (``startLatitude`` -> start, latitude). Words, not substrings: ``relativeHumidity`` and
#: ``verticalOscillation`` contain "lat" and are not positions.
POSITION_WORDS = frozenset({"lat", "latitude", "lon", "lng", "longitude", "location", "locations", "poly", "polyline",
                            "polylines", "polygon", "geo", "geometry", "map", "maps", "url", "urls", "uri", "gps",
                            "coordinate", "coordinates", "position"})
#: The identity fields, with the words of a key that give a person, a device or a place away.
IDENTITY_KEYS = frozenset({"userinfodto", "userprofileid", "userprofilepk", "deviceid", "devicemetadatadto", "userroles",
                           "activityuuid", "weatherstationdto", "displayname", "fullname", "profileimageurlsmall",
                           "profileimageurllarge", "profileimageurlmedium", "activityimages"})


def key_words(key: str) -> List[str]:
    return [w.lower() for w in _WORD.findall(str(key).replace("_", " "))]


def drop_key(key: Any) -> bool:
    """True for a key that is never kept: a position word in its name, or an identity field."""
    k = str(key)
    low = k.lower()
    if low in IDENTITY_KEYS or low.startswith("owner"):
        return True
    return bool(POSITION_WORDS & set(key_words(k)))


def strip(obj: Any) -> Any:
    """A copy of ``obj`` without any key the drop rule names, at every depth."""
    if isinstance(obj, dict):
        return {k: strip(v) for k, v in obj.items() if not drop_key(k)}
    if isinstance(obj, (list, tuple)):
        return [strip(v) for v in obj]
    return obj


def _scalar(v: Any) -> bool:
    return v is None or isinstance(v, (str, int, float, bool))


def pick(obj: Any, spec: Any) -> Any:
    """Keep only what ``spec`` lists. ``spec`` is a tuple of field names (scalars kept, a nested object or list dropped)
    or a dict ``{name: sub-spec}`` (a nested object, or a list of objects, picked in turn). A key the drop rule names is
    never kept, even when listed. Anything absent or of another shape is left out."""
    if isinstance(obj, list):
        return [x for x in (pick(v, spec) for v in obj) if x not in ({}, None)]
    if not isinstance(obj, dict):
        return None
    out: Dict[str, Any] = {}
    if isinstance(spec, dict):
        for name, sub in spec.items():
            if name in obj and not drop_key(name):
                v = pick(obj[name], sub)
                if v not in ({}, None, []):
                    out[name] = v
        return out
    for name in spec:
        if name in obj and not drop_key(name) and _scalar(obj[name]):
            out[name] = obj[name]
    return out


# ============================================================================ the whitelists (field names: the probe)
#: The list row (``get_activities_by_date``), and ``get_activity``'s ``summaryDTO`` merged into one flat summary.
LIST_ROW_FIELDS = (
    "activityId", "activityName", "startTimeLocal", "startTimeGMT", "distance", "duration", "movingDuration",
    "elapsedDuration", "elevationGain", "elevationLoss", "minElevation", "maxElevation", "averageSpeed", "maxSpeed",
    "calories", "averageHR", "maxHR", "averageRunningCadenceInStepsPerMinute", "maxRunningCadenceInStepsPerMinute",
    "steps", "avgPower", "maxPower", "normPower", "aerobicTrainingEffect", "anaerobicTrainingEffect",
    "activityTrainingLoad", "trainingEffectLabel", "lapCount", "vO2MaxValue", "avgStrideLength",
    "avgGroundContactTime", "avgVerticalOscillation", "avgVerticalRatio", "differenceBodyBattery", "workoutId",
    "moderateIntensityMinutes", "vigorousIntensityMinutes",
)
LIST_ROW_SPEC = {"activityType": ("typeKey",), "eventType": ("typeKey",)}

#: ``get_activity``: ``summaryDTO`` (the headline numbers; your own feel and effort, Garmin's compliance score,
#: training effect and load, performance condition, stamina).
SUMMARY_DTO = (
    "startTimeLocal", "startTimeGMT", "distance", "duration", "movingDuration", "elapsedDuration", "elevationGain",
    "elevationLoss", "minElevation", "maxElevation", "averageSpeed", "averageMovingSpeed", "maxSpeed", "calories",
    "bmrCalories", "averageHR", "maxHR", "minHR", "averageRunCadence", "maxRunCadence", "strideLength", "steps",
    "averagePower", "maxPower", "normalizedPower", "groundContactTime", "verticalOscillation", "verticalRatio",
    "trainingEffect", "anaerobicTrainingEffect", "aerobicTrainingEffectMessage", "anaerobicTrainingEffectMessage",
    "trainingEffectLabel", "activityTrainingLoad", "avgGradeAdjustedSpeed", "differenceBodyBattery",
    "moderateIntensityMinutes", "vigorousIntensityMinutes", "recoveryHeartRate", "directWorkoutComplianceScore",
    "directWorkoutFeel", "directWorkoutRpe", "directPerformanceCondition", "beginPotentialStamina",
    "endPotentialStamina", "minAvailableStamina",
)
#: ``get_activity``: ``metadataDTO`` (the link to the Garmin workout) and the type keys.
METADATA_DTO = ("associatedWorkoutId", "lapCount", "hasSplits")
SPLIT_SUMMARY = ("splitType", "noOfSplits", "distance", "duration", "movingDuration", "elevationGain", "elevationLoss",
                 "averageSpeed", "maxSpeed", "averageHR", "maxHR", "averageRunCadence", "totalAscent", "totalDescent")
#: ``get_activity_laps``: each of ``lapDTOs`` (``wktStepIndex`` / ``wktIndex`` / ``intensityType`` align a
#: structured run's laps with its steps; ``directWorkoutComplianceScore`` is Garmin's own score per lap).
LAP = (
    "lapIndex", "messageIndex", "startTimeGMT", "distance", "duration", "movingDuration", "elapsedDuration",
    "elevationGain", "elevationLoss", "minElevation", "maxElevation", "averageSpeed", "averageMovingSpeed", "maxSpeed",
    "avgGradeAdjustedSpeed", "calories", "averageHR", "maxHR", "averageRunCadence", "maxRunCadence", "averagePower",
    "maxPower", "normalizedPower", "groundContactTime", "strideLength", "verticalOscillation", "verticalRatio",
    "intensityType", "wktStepIndex", "wktIndex", "directWorkoutComplianceScore",
)
#: ``get_activity_weather``: never the station, never the position. Garmin answers in °F and mph; ``weather``
#: stores the metric form of the record (``weather_metric``, the one place the units are converted).
WEATHER = ("temp", "apparentTemp", "dewPoint", "relativeHumidity", "windSpeed", "windDirection", "windGust")
WEATHER_SPEC = {"weatherTypeDTO": ("desc",)}
#: The stored (and the record's) weather keys.
WEATHER_KEYS = ("temp_c", "feels_like_c", "dew_point_c", "humidity_pct", "wind_kph", "gust_kph", "wind_dir_deg",
                "condition")
MPH_TO_KPH = 1.609344
#: ``get_activity_hr_in_timezones``: seconds in each zone and the zone's lower bound (the boundaries Garmin used).
HR_ZONE = ("zoneNumber", "secsInZone", "zoneLowBoundary")

# ============================================================================= the time series
#: Output column -> (Garmin channel keys, first present wins; decimals). The app keeps nine of the 26 channels.
SERIES_CHANNELS = (
    ("t", ("sumElapsedDuration", "directTimestamp", "sumDuration"), 1),
    ("dist_m", ("sumDistance",), 1),
    ("hr", ("directHeartRate",), 0),
    ("speed", ("directSpeed",), 2),
    ("gap_speed", ("directGradeAdjustedSpeed",), 2),
    ("cadence", ("directRunCadence", "directDoubleCadence"), 0),
    ("elev_m", ("directElevation",), 1),
    ("power", ("directPower",), 0),
    ("temp_c", ("directAirTemperature",), 1),
)
SERIES_KEYS = tuple(c[0] for c in SERIES_CHANNELS)


def _num(v: Any, digits: int) -> Any:
    if v is None or isinstance(v, bool) or not isinstance(v, (int, float)):
        return None
    r = round(float(v), digits)
    return int(r) if r == int(r) else r


def series(details: Optional[Dict[str, Any]]) -> Dict[str, List[Any]]:
    """The columns of a ``get_activity_details`` answer (``metricDescriptors`` + ``activityDetailMetrics``, positional):
    ``{"t": [s from start], "dist_m": ..., "hr": ..., "speed" (m/s), "gap_speed", "cadence", "elev_m", "power",
    "temp_c"}``. A channel the device didn't record (absent, or empty in every sample) is absent. Latitude and
    longitude are not among the kept channels. ``{}`` when the answer holds no samples."""
    if not isinstance(details, dict):
        return {}
    index: Dict[str, int] = {}
    for d in details.get("metricDescriptors") or []:
        if isinstance(d, dict) and isinstance(d.get("key"), str) and isinstance(d.get("metricsIndex"), int):
            index[d["key"]] = d["metricsIndex"]
    rows = [r.get("metrics") if isinstance(r, dict) else None for r in details.get("activityDetailMetrics") or []]
    rows = [r if isinstance(r, list) else [] for r in rows]
    if not rows or not index:
        return {}

    def column(key: str) -> Optional[List[Any]]:
        i = index.get(key)
        if i is None:
            return None
        return [r[i] if i < len(r) else None for r in rows]

    out: Dict[str, List[Any]] = {}
    for name, keys, digits in SERIES_CHANNELS:
        for key in keys:
            col = column(key)
            if col is None:
                continue
            if key == "directTimestamp":                       # epoch ms -> s from the first sample
                first = next((v for v in col if isinstance(v, (int, float))), None)
                col = [None if first is None or not isinstance(v, (int, float)) else (v - first) / 1000 for v in col]
            col = [_num(v, digits) for v in col]
            if any(v is not None for v in col):
                out[name] = col
                break
    return out if "t" in out else {}


# ============================================================================= the pieces of a full activity
def list_row(raw: Dict[str, Any]) -> Dict[str, Any]:
    """A row of ``get_activities_by_date``, whitelisted."""
    out = pick(raw, LIST_ROW_FIELDS) or {}
    out.update(pick(raw, LIST_ROW_SPEC) or {})
    if "activityName" in out:                                  # D-W294
        out["activityName"] = place_free_name(out["activityName"], _place(raw),
                                              (out.get("activityType") or {}).get("typeKey"))
    return out


def summary(row: Optional[Dict[str, Any]], activity: Optional[Dict[str, Any]]) -> Dict[str, Any]:
    """One flat summary from the list row and ``get_activity`` (the activity's ``summaryDTO`` wins where both say the
    same field): the headline numbers, ``typeKey`` / ``eventTypeKey``, ``workoutId`` (the row's link) and
    ``associatedWorkoutId`` (the activity's link), ``splitSummaries``."""
    out: Dict[str, Any] = {}
    row = row if isinstance(row, dict) else {}
    activity = activity if isinstance(activity, dict) else {}
    out.update(pick(row, LIST_ROW_FIELDS) or {})
    out.update(pick(activity.get("summaryDTO"), SUMMARY_DTO) or {})
    out.update(pick(activity.get("metadataDTO"), METADATA_DTO) or {})
    for k in ("startTimeLocal", "startTimeGMT"):              # one form everywhere: "2026-11-20T06:41:12"
        if k in out:
            out[k] = local_iso(out[k])
    if "activityId" in activity and not drop_key("activityId"):
        out["activityId"] = activity["activityId"]
    for src, name in ((activity.get("activityTypeDTO") or row.get("activityType"), "typeKey"),
                      (activity.get("eventTypeDTO") or row.get("eventType"), "eventTypeKey")):
        if isinstance(src, dict) and isinstance(src.get("typeKey"), str):
            out[name] = src["typeKey"]
    if "activityName" not in out and isinstance(activity.get("activityName"), str):
        out["activityName"] = activity["activityName"]
    if "activityName" in out:                                  # D-W294: Garmin's place out of the name
        out["activityName"] = place_free_name(out["activityName"], _place(row, activity), out.get("typeKey"))
    splits = pick(activity.get("splitSummaries"), SPLIT_SUMMARY)
    if splits:
        out["splitSummaries"] = splits
    return out


def laps(raw: Any) -> List[Dict[str, Any]]:
    """``get_activity_laps``: the ``lapDTOs``, each whitelisted."""
    items = raw.get("lapDTOs") if isinstance(raw, dict) else raw
    return pick(items, LAP) if isinstance(items, list) else []


def weather(raw: Any) -> Dict[str, Any]:
    """``get_activity_weather``, whitelisted (no latitude, longitude or station) and in metric units: ``{temp_c,
    feels_like_c, dew_point_c, humidity_pct, wind_kph, gust_kph, wind_dir_deg, condition}`` (a value Garmin didn't give
    is left out)."""
    out = pick(raw, WEATHER) or {}
    out.update(pick(raw, WEATHER_SPEC) or {})
    return weather_metric(out)


def _f_to_c(v: Any) -> Any:
    return _num((v - 32) * 5 / 9, 1) if isinstance(v, (int, float)) and not isinstance(v, bool) else None


def _mph_to_kph(v: Any) -> Any:
    return _num(v * MPH_TO_KPH, 1) if isinstance(v, (int, float)) and not isinstance(v, bool) else None


def weather_metric(w: Any) -> Dict[str, Any]:
    """**The one place Garmin's weather units are converted** (QoL-18 B3): Garmin's whitelisted weather (``temp``,
    ``apparentTemp``, ``dewPoint`` in °F; ``windSpeed``, ``windGust`` in mph; ``relativeHumidity`` %; ``windDirection``
    degrees; ``weatherTypeDTO.desc``) -> the record's keys in °C and km/h (one decimal; the condition in lower case). A
    weather already in the metric form (``temp_c`` ...) is returned as it is, so ``stored_weather`` can read both."""
    if not isinstance(w, dict):
        return {}
    if not any(k in w for k in WEATHER + ("weatherTypeDTO",)):
        return {k: w[k] for k in WEATHER_KEYS if w.get(k) is not None}
    desc = (w.get("weatherTypeDTO") or {}).get("desc") if isinstance(w.get("weatherTypeDTO"), dict) else None
    out = {"temp_c": _f_to_c(w.get("temp")), "feels_like_c": _f_to_c(w.get("apparentTemp")),
           "dew_point_c": _f_to_c(w.get("dewPoint")), "humidity_pct": _num(w.get("relativeHumidity"), 0),
           "wind_kph": _mph_to_kph(w.get("windSpeed")), "gust_kph": _mph_to_kph(w.get("windGust")),
           "wind_dir_deg": _num(w.get("windDirection"), 0),
           "condition": desc.strip().lower() if isinstance(desc, str) and desc.strip() else None}
    return {k: v for k, v in out.items() if v is not None}


def stored_weather(w: Any) -> Dict[str, Any]:
    """The weather of a cached activity in the record's form. A file written before B3 kept Garmin's °F / mph fields:
    they go through ``weather_metric`` (the same conversion) when read."""
    return weather_metric(w)


# ============================================================================= activity names (D-W294)
#: What may sit between Garmin's place and the rest of a name ("Zéphyrie Running", "Zéphyrie - Tempo").
_NAME_SEP = r"[\s\-‐-―·:,;|/•]*"
_MARKS = "[̀-ͯ]*"          # combining accent marks (a letter's accents, in a decomposed text)


def type_label(type_key: Optional[str]) -> str:
    """A readable activity type for a name left empty: ``trail_running`` -> "Trail running"."""
    t = (type_key or "").replace("_", " ").strip()
    return t[:1].upper() + t[1:] if t else "Activity"


def place_free_name(name: Any, place: Any, type_key: Optional[str] = None) -> Optional[str]:
    """D-W294, location level ``none``: the activity name without Garmin's own place (``locationName``): every exact,
    case- and accent-insensitive, whole-word occurrence of it, with the separators and spaces around it, is taken out
    and the rest kept, accents included ("Zéphyrie Running" -> "Running", "Zephyrie - Café" -> "Café", "Zéphyrie -
    Tempo" -> "Tempo", "Tempo with Bob" unchanged). A name left
    empty becomes the activity type ("Running"). A place that isn't Garmin's ``locationName`` is kept."""
    if not isinstance(name, str):
        return None
    if not isinstance(place, str) or not place.strip() or activity_location() != "none":
        return name
    # accents are ignored when matching ("Zephyrie Run" with the place "Zéphyrie"): each base letter of the place may carry
    # any combining marks, searched in the name's decomposed form; the rest of the name keeps its own accents
    base = "".join(c for c in unicodedata.normalize("NFD", place.strip()) if not unicodedata.combining(c))
    pat = re.compile(_NAME_SEP + r"(?<!\w)" + "".join(re.escape(c) + _MARKS for c in base) + r"(?!\w)" + _NAME_SEP,
                     re.IGNORECASE)
    decomposed = unicodedata.normalize("NFD", name)
    if not pat.search(decomposed):
        return name
    out = pat.sub(" ", decomposed)
    out = re.sub(r"\s+", " ", out).strip()
    out = re.sub(r"^" + _NAME_SEP + r"|" + _NAME_SEP + r"$", "", out).strip()
    if name == unicodedata.normalize("NFC", name):
        out = unicodedata.normalize("NFC", out)
    return out or type_label(type_key)


def _place(*answers: Any) -> Optional[str]:
    """Garmin's ``locationName`` from the first answer that has one (the list row, or ``get_activity``)."""
    for a in answers:
        if isinstance(a, dict) and isinstance(a.get("locationName"), str) and a["locationName"].strip():
            return a["locationName"]
    return None


def hr_zones(raw: Any) -> List[Dict[str, Any]]:
    """``get_activity_hr_in_timezones`` (a list of zones), whitelisted."""
    if isinstance(raw, dict):
        raw = next((v for v in raw.values() if isinstance(v, list)), [])
    return pick(raw, HR_ZONE) if isinstance(raw, list) else []


def garmin_sizes(**answers: Any) -> Dict[str, int]:
    """Bytes of each Garmin answer as compact JSON (what planned-vs-done.md#what-is-read-and-kept estimates, the base of
    the size report); an answer that is ``None`` (not fetched or failed) is left out."""
    return {name: len(json.dumps(a, ensure_ascii=False, separators=(",", ":")).encode("utf-8"))
            for name, a in answers.items() if a is not None}


def build_activity(row: Optional[Dict[str, Any]], activity: Optional[Dict[str, Any]], laps_raw: Any = None,
                   details: Optional[Dict[str, Any]] = None, weather_raw: Any = None, zones_raw: Any = None, *,
                   fetched_at: str, more: Optional[Dict[str, Tuple[Any, Callable[[Any], Any]]]] = None) -> Dict[str, Any]:
    """The full activity as the cache keeps it, from the raw Garmin answers (any may be None: that section is empty).
    Step details, splits and typed splits are not fetched. Every part is whitelisted and the result is
    run through the drop rule once more. ``more``: ``{name: (answer, whitelist)}``, the parts a sport adds
    (``SportModule.detail_calls``); one without an answer is left out."""
    s = summary(row, activity)
    rec = {
        "kind": ACTIVITY_KIND, "schema": SCHEMA, "id": s.get("activityId"), "fetched_at": fetched_at,
        "summary": s, "laps": laps(laps_raw), "hr_zones": hr_zones(zones_raw), "weather": weather(weather_raw),
        "series": series(details),
        "garmin_sizes": garmin_sizes(row=row, summary=activity, laps=laps_raw, details=details, weather=weather_raw,
                                     hr_zones=zones_raw),
    }
    for name, (answer, keep) in (more or {}).items():
        if answer is not None:
            rec.setdefault(name, keep(answer))
            rec["garmin_sizes"].update(garmin_sizes(**{name: answer}))
    return strip(rec)


# ============================================================================= the index
def local_iso(value: Any) -> Optional[str]:
    """Garmin's ``"2026-11-20 06:41:12"`` as ``"2026-11-20T06:41:12"`` (the form ``actual.start_time`` uses)."""
    if not isinstance(value, str) or not value:
        return None
    return value.replace(" ", "T", 1)[:19]


def _n(v: Any, digits: int = 1) -> Any:
    return _num(v, digits)


def index_row(raw: Dict[str, Any], detail: str = "none") -> Dict[str, Any]:
    """A row of the index (planned-vs-done.md#what-is-read-and-kept): ``{id, name, type, start_local, distance_m,
    duration_s, moving_s, avg_hr, max_hr, elev_gain_m, detail}`` from a list row, plus ``workout_id`` (the list row's
    link to the Garmin workout) when it has one, and ``sets`` / ``reps`` (WP17, planned-vs-done.md#strength: two
    numbers, never the exercises) when Garmin counted some: ``activeSets``, the rests left out. ``detail`` is ``none`` |
    ``full`` | ``failed``. A value Garmin didn't give is ``None``. The name is without Garmin's place (D-W294)."""
    if detail not in DETAIL_STATES:
        raise ValueError(f"detail must be one of {DETAIL_STATES}, got {detail!r}")
    t = raw.get("activityType")
    type_key = t.get("typeKey") if isinstance(t, dict) else None
    row = {
        "id": int(raw["activityId"]), "name": place_free_name(raw.get("activityName"), _place(raw), type_key),
        "type": type_key, "start_local": local_iso(raw.get("startTimeLocal")),
        "distance_m": _n(raw.get("distance")), "duration_s": _n(raw.get("duration")),
        "moving_s": _n(raw.get("movingDuration")), "avg_hr": _n(raw.get("averageHR"), 0), "max_hr": _n(raw.get("maxHR"), 0),
        "elev_gain_m": _n(raw.get("elevationGain")), "detail": detail,
    }
    wid = raw.get("workoutId")
    if isinstance(wid, int) and not isinstance(wid, bool) and wid:
        row["workout_id"] = wid
    sets = raw.get("activeSets")
    for key, value in (("sets", raw.get("totalSets") if sets is None else sets), ("reps", raw.get("totalReps"))):
        if isinstance(value, (int, float)) and not isinstance(value, bool) and value > 0:
            row[key] = int(value)
    return row


def new_index(read_at: str, range_from: Optional[str] = None, range_to: Optional[str] = None) -> Dict[str, Any]:
    """An empty index. ``privacy_level`` is always ``none`` (D-W291)."""
    return {"kind": INDEX_KIND, "schema": SCHEMA, "read_at": read_at, "range": {"from": range_from, "to": range_to},
            "privacy_level": "none", "activities": []}


def merge_rows(index: Dict[str, Any], rows: Iterable[Dict[str, Any]], *, read_at: Optional[str] = None,
               remove_ids: Iterable[int] = ()) -> Dict[str, Any]:
    """A new index with ``rows`` added or replaced by id and ``remove_ids`` dropped, sorted by start (newest last)."""
    gone = {int(i) for i in remove_ids}
    by_id = {r["id"]: r for r in index.get("activities", []) if r["id"] not in gone}
    for r in rows:
        if r["id"] not in gone:
            by_id[r["id"]] = r
    out = dict(index)
    out["activities"] = sorted(by_id.values(), key=lambda r: (r.get("start_local") or "", r["id"]))
    if read_at:
        out["read_at"] = read_at
    return out


# ============================================================================= the cache files
def cache_dir(folder: Any) -> Path:
    return Path(folder) / CACHE_DIR


def index_path(folder: Any) -> Path:
    return cache_dir(folder) / INDEX_FILE


def activity_path(folder: Any, activity_id: int) -> Path:
    return cache_dir(folder) / ACTIVITY_DIR / f"{int(activity_id)}.json.gz"


def _dumps(obj: Any) -> bytes:
    return json.dumps(obj, ensure_ascii=False, separators=(",", ":")).encode("utf-8")


def write_index(folder: Any, index: Dict[str, Any]) -> Path:
    """Write the index atomically (a temp file in the same folder, then a replace)."""
    p = index_path(folder)
    atomic_write(p, _dumps(index))
    return p


def read_index(folder: Any) -> Optional[Dict[str, Any]]:
    """The index, or ``None`` when there is none yet. ``CacheError`` when it can't be read (the cache is disposable)."""
    p = index_path(folder)
    if not p.is_file():
        return None
    try:
        data = json.loads(p.read_text(encoding="utf-8"))
    except (OSError, ValueError) as e:
        raise CacheError(f"{p.name} can't be read: {e}") from e
    if not isinstance(data, dict) or data.get("kind") != INDEX_KIND or not isinstance(data.get("activities"), list):
        raise CacheError(f"{p.name} is not an activities index")
    if not isinstance(data.get("schema"), int) or data["schema"] > SCHEMA:
        raise CacheError(f"{p.name} was written by a newer version")
    return data


def write_activity(folder: Any, activity_id: int, record: Dict[str, Any]) -> Path:
    """Write a full activity as gzip JSON, atomically. The record is stripped once more on the way out, so a key the
    drop rule names can't reach the file even if a caller built the record by hand."""
    p = activity_path(folder, activity_id)
    atomic_write(p, gzip.compress(_dumps(strip(record)), compresslevel=6, mtime=0))
    return p


def read_activity(folder: Any, activity_id: int) -> Optional[Dict[str, Any]]:
    """A full activity from the cache, or ``None`` when it isn't there. ``CacheError`` when the file can't be read."""
    p = activity_path(folder, activity_id)
    if not p.is_file():
        return None
    try:
        data = json.loads(gzip.decompress(p.read_bytes()).decode("utf-8"))
    except (OSError, EOFError, ValueError) as e:
        raise CacheError(f"{p.name} can't be read: {e}") from e
    if not isinstance(data, dict) or data.get("kind") != ACTIVITY_KIND:
        raise CacheError(f"{p.name} is not an activity")
    if not isinstance(data.get("schema"), int) or data["schema"] > SCHEMA:
        raise CacheError(f"{p.name} was written by a newer version")
    return data


def delete_activity(folder: Any, activity_id: int) -> bool:
    """Delete one activity's file; True when there was one."""
    p = activity_path(folder, activity_id)
    try:
        p.unlink()
        return True
    except FileNotFoundError:
        return False
