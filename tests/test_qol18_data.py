"""QoL-18 B1 (docs/planned-vs-done.md#what-is-read-and-kept, #privacy, docs/garmin-format.md#activities): the data side
of planned vs done, against the fake Garmin account (tests/fakes.py) only. Whitelists and the drop rule, the series
columns, the index rows, the cache files (atomic, gzip), the privacy test (no coordinate and no identity word reaches
any file), ``actual`` / the new schema 4 keys, and a ``PUT`` that ignores ``actual``. No route, no Garmin call, no
matching."""
import copy
import gzip
import json
import os

import pytest

import fakes
from alex import activities as A
from alex import model as M

FakeGarmin = fakes.install()

COORD_KEYS = {"startLatitude", "startLongitude", "endLatitude", "endLongitude", "directLatitude", "directLongitude",
              "latitude", "longitude"}


@pytest.fixture(autouse=True)
def account():
    fakes.install()
    FakeGarmin.reset()
    yield
    FakeGarmin.reset()


@pytest.fixture
def runs():
    """A structured run, a free run and a ride on the fake; ids in that order."""
    return (FakeGarmin.add_structured_run("2026-11-20"), FakeGarmin.add_free_run("2026-11-21"),
            FakeGarmin.add_other_activity("2026-11-22"))


def answers(aid):
    """Every raw answer the app would fetch for one activity (the 5 calls of and the list row)."""
    g = FakeGarmin()
    day = FakeGarmin.A[aid]["row"]["startTimeLocal"][:10]
    row = next(r for r in g.get_activities_by_date(day, day) if r["activityId"] == aid)
    return {"row": row, "activity": g.get_activity(aid), "laps_raw": g.get_activity_laps(aid),
            "details": g.get_activity_details(aid, maxchart=A.DETAILS_MAXCHART, maxpoly=A.DETAILS_MAXPOLY),
            "weather_raw": g.get_activity_weather(aid), "zones_raw": g.get_activity_hr_in_timezones(aid)}


def build(aid, **kw):
    return A.build_activity(**answers(aid), fetched_at="2026-11-23T10:00:00", **kw)


def key_paths(obj, prefix=""):
    if isinstance(obj, dict):
        for k, v in obj.items():
            yield prefix + "." + k if prefix else k
            yield from key_paths(v, prefix + "." + k if prefix else k)
    elif isinstance(obj, list):
        for v in obj:
            yield from key_paths(v, prefix + "[]")


def all_keys(obj):
    return {p.split(".")[-1].replace("[]", "") for p in key_paths(obj)}


# ----------------------------------------------------------------------------- the drop rule
def test_the_drop_rule_goes_by_words_not_substrings():
    for k in ("startLatitude", "directLongitude", "lat", "lon", "locationName", "geoPolylineDTO", "polyline", "mapThumbnailUrl",
              "profileImageUrlLarge", "ownerFullName", "ownerId", "userInfoDto", "userProfileId", "deviceId",
              "deviceMetaDataDTO", "userRoles", "activityUUID", "weatherStationDTO", "activityImages", "start_latitude"):
        assert A.drop_key(k), k
    # contain "lat" / "lon" / "map" inside a word and are data, not places
    for k in ("relativeHumidity", "verticalOscillation", "avgVerticalOscillation", "dewPoint", "windDirectionCompassPoint",
              "elevationGain", "averageHR", "directWorkoutComplianceScore", "wktStepIndex", "intensityType", "secsInZone",
              "calories", "totalAscent", "recoveryHeartRate", "directSpeed", "temp"):
        assert not A.drop_key(k), k


def test_strip_removes_such_keys_at_every_depth_and_copies():
    src = {"a": 1, "startLatitude": 4.5, "x": {"locationName": "Z", "ok": [{"url": "u", "n": 2}], "ownerId": 9}}
    out = A.strip(src)
    assert out == {"a": 1, "x": {"ok": [{"n": 2}]}} and "startLatitude" in src       # the input is untouched


def test_no_whitelisted_name_is_a_position_or_an_identity():
    names = set(A.LIST_ROW_FIELDS) | set(A.SUMMARY_DTO) | set(A.METADATA_DTO) | set(A.SPLIT_SUMMARY) | set(A.LAP) \
        | set(A.WEATHER) | set(A.HR_ZONE)
    for spec in (A.LIST_ROW_SPEC, A.WEATHER_SPEC):
        for k, sub in spec.items():
            names |= {k, *sub}
    assert names and not [n for n in names if A.drop_key(n)]


def test_pick_keeps_listed_scalars_only():
    raw = {"a": 1, "b": {"x": 1}, "c": [1], "d": None, "e": "t", "f": {"g": 1, "h": 2}, "l": [{"g": 1, "z": 3}, {"z": 4}]}
    assert A.pick(raw, ("a", "b", "c", "d", "e", "missing")) == {"a": 1, "d": None, "e": "t"}   # nested values not kept
    assert A.pick(raw, {"f": ("g",), "l": ("g",)}) == {"f": {"g": 1}, "l": [{"g": 1}]}
    assert A.pick("x", ("a",)) is None and A.pick(None, ("a",)) is None
    assert A.pick({"startLatitude": 4.5, "n": 1}, ("startLatitude", "n")) == {"n": 1}         # listed, still dropped


# ----------------------------------------------------------------------------- the whitelists
def test_list_row_and_the_link_to_the_garmin_workout(runs):
    structured, free, ride = (answers(i)["row"] for i in runs)
    r = A.list_row(structured)
    assert r["activityId"] == runs[0] and r["workoutId"] == 1000000777 and r["activityType"] == {"typeKey": "running"}
    assert r["distance"] == 5050.0 and r["averageHR"] == 149.0 and r["averageRunningCadenceInStepsPerMinute"] == 168.2
    assert A.list_row({**free, "workoutId": None})["workoutId"] is None            # a free run: the key is kept, empty
    assert A.list_row(free)["workoutId"] is None
    assert A.list_row(ride)["activityType"] == {"typeKey": "cycling"}
    for gone in ("startLatitude", "startLongitude", "ownerId", "ownerFullName", "ownerDisplayName", "ownerProfileImageUrlSmall",
                 "userRoles", "deviceId", "locationName", "hasPolyline", "privacy"):
        assert gone not in r, gone


def test_summary_merges_the_row_and_the_activity(runs):
    a = answers(runs[0])
    s = A.summary(a["row"], a["activity"])
    assert s["typeKey"] == "running" and s["eventTypeKey"] == "uncategorized" and s["activityId"] == runs[0]
    assert s["workoutId"] == 1000000777 and s["associatedWorkoutId"] == 1000000777             # the activity's link
    assert s["startTimeLocal"] == "2026-11-20T06:41:12" and s["startTimeGMT"] == "2026-11-20T11:41:12"
    # your feel and effort, Garmin's score, training effect and load, performance condition, stamina
    assert (s["directWorkoutFeel"], s["directWorkoutRpe"], s["directWorkoutComplianceScore"]) == (75, 60, 87)
    assert s["trainingEffect"] == 3.4 and s["anaerobicTrainingEffect"] == 1.1 and s["activityTrainingLoad"] == 142.3
    assert s["directPerformanceCondition"] == 2 and s["beginPotentialStamina"] == 99
    assert s["splitSummaries"] == [{"splitType": "INTERVAL_ACTIVE", "noOfSplits": 3, "distance": 3000.0, "duration": 720.0,
                                    "averageSpeed": 4.17, "averageHR": 168.0, "maxHR": 176.0, "totalAscent": 4.0}]
    for gone in ("summaryDTO", "metadataDTO", "activityUUID", "userProfileId", "locationName", "startLatitude", "endLatitude",
                 "activityImages", "userInfoDto", "deviceMetaDataDTO", "calendarEventInfo"):
        assert gone not in all_keys(s), gone


def test_a_free_run_has_no_workout_link(runs):
    a = answers(runs[1])
    s = A.summary(a["row"], a["activity"])
    assert s.get("workoutId") is None and s.get("associatedWorkoutId") is None and s["typeKey"] == "running"
    assert s["directWorkoutFeel"] == 50


def test_laps_keep_the_step_alignment_fields(runs):
    laps = A.laps(answers(runs[0])["laps_raw"])
    assert len(laps) == 8 and [x["wktStepIndex"] for x in laps] == list(range(8)) and {x["wktIndex"] for x in laps} == {0}
    assert [x["intensityType"] for x in laps][:3] == ["WARMUP", "INTERVAL", "RECOVERY"] and laps[-1]["intensityType"] == "COOLDOWN"
    assert all(isinstance(x["directWorkoutComplianceScore"], int) for x in laps)
    assert laps[1]["distance"] == 600.0 and laps[1]["duration"] == 140.0 and laps[1]["averageHR"] == 134.0
    ks = all_keys(laps)
    for gone in ("startLatitude", "startLongitude", "endLatitude", "endLongitude", "lengthDTOs", "connectIQMeasurement"):
        assert gone not in ks, gone
    free = A.laps(answers(runs[1])["laps_raw"])
    assert len(free) == 2 and all("wktStepIndex" not in x and "wktIndex" not in x for x in free)
    assert A.laps(None) == [] and A.laps({"lapDTOs": None}) == [] and A.laps([{"lapIndex": 1, "startLatitude": 1.5}]) == [{"lapIndex": 1}]


def test_weather_keeps_the_conditions_never_the_place(runs):
    w = A.weather(answers(runs[0])["weather_raw"])
    # B3: stored in °C and km/h (Garmin answers °F and mph: 39 °F, 34 °F, 31 °F, 9 mph, 16 mph)
    assert w == {"temp_c": 3.9, "feels_like_c": 1.1, "dew_point_c": -0.6, "humidity_pct": 81, "wind_kph": 14.5,
                 "gust_kph": 25.7, "wind_dir_deg": 250, "condition": "cloudy"}
    assert A.weather(None) == {} and A.weather([]) == {}


def test_hr_zones_keep_the_boundaries(runs):
    z = A.hr_zones(answers(runs[0])["zones_raw"])
    assert [x["zoneNumber"] for x in z] == [1, 2, 3, 4, 5] and z[0]["zoneLowBoundary"] == 115 and z[0]["secsInZone"] == 135.0
    assert A.hr_zones(None) == [] and A.hr_zones({"zones": [{"zoneNumber": 1, "secsInZone": 3.0, "junk": 1}]}) == \
        [{"zoneNumber": 1, "secsInZone": 3.0}]


def test_step_details_and_splits_are_not_kept(runs):
    rec = build(runs[0])
    assert set(rec) == {"kind", "schema", "id", "fetched_at", "summary", "laps", "hr_zones", "weather", "series", "garmin_sizes"}
    assert rec["kind"] == "garmin-activity" and rec["schema"] == 1 and rec["id"] == runs[0]
    assert rec["fetched_at"] == "2026-11-23T10:00:00"


def test_garmin_sizes_are_the_bytes_of_each_answer(runs):
    a = answers(runs[0])
    rec = build(runs[0])
    sizes = rec["garmin_sizes"]
    assert set(sizes) == {"row", "summary", "laps", "details", "weather", "hr_zones"}
    assert sizes["details"] == len(json.dumps(a["details"], ensure_ascii=False, separators=(",", ":")).encode())
    assert sizes["details"] > 100 * sizes["weather"] and all(isinstance(v, int) and v > 0 for v in sizes.values())
    assert A.garmin_sizes(x={"a": 1}, y=None) == {"x": 7}                                       # a failed answer is left out


# ----------------------------------------------------------------------------- the series
def test_series_keeps_nine_of_26_channels_as_columns(runs):
    details = answers(runs[0])["details"]
    assert len(details["metricDescriptors"]) == 26
    s = A.series(details)
    assert tuple(s) == A.SERIES_KEYS == ("t", "dist_m", "hr", "speed", "gap_speed", "cadence", "elev_m", "power", "temp_c")
    n = len(details["activityDetailMetrics"])
    assert n == 1500 and all(len(col) == n for col in s.values())
    assert s["t"][:4] == [0, 1, 2, 3] and s["t"][-1] == n - 1
    assert s["hr"][:3] == [118, 119, 120] and s["dist_m"][0] == 0 and s["dist_m"] == sorted(s["dist_m"])
    assert s["speed"][0] == 3.12 and s["gap_speed"][0] == 3.15 and s["power"][0] == 230 and s["temp_c"][0] == 3.5
    assert s["elev_m"][0] == 31.4
    assert {"directLatitude", "directLongitude", "lat", "lon"}.isdisjoint(s)


def test_a_channel_the_device_did_not_record_is_absent(runs):
    free = A.series(answers(runs[1])["details"])
    assert "power" not in free and "temp_c" not in free and {"t", "hr", "speed", "cadence", "gap_speed"} <= set(free)
    ride = A.series(answers(runs[2])["details"])
    assert "cadence" not in ride and "gap_speed" not in ride and {"t", "dist_m", "hr", "speed", "power", "temp_c"} <= set(ride)
    # a channel that is there but empty in every sample is absent as well
    d = copy.deepcopy(answers(runs[0])["details"])
    i = next(x["metricsIndex"] for x in d["metricDescriptors"] if x["key"] == "directPower")
    for row in d["activityDetailMetrics"]:
        row["metrics"][i] = None
    assert "power" not in A.series(d)


def test_series_at_a_coarser_maxchart_and_from_odd_answers(runs):
    g = FakeGarmin()
    s = A.series(g.get_activity_details(runs[0], maxchart=500, maxpoly=0))
    assert len(s["t"]) == 500 and s["t"][0] == 0 and s["t"][-1] == 1499 and s["t"][1] == 3        # one sample every ~3 s
    assert A.series(None) == {} and A.series({}) == {} and A.series({"metricDescriptors": [], "activityDetailMetrics": []}) == {}
    d = {"metricDescriptors": [{"metricsIndex": 0, "key": "directHeartRate"}], "activityDetailMetrics": [{"metrics": [150]}]}
    assert A.series(d) == {}                                                                         # no time channel: no series
    # time from the timestamp when the elapsed-time channel is missing; a short row gives None, not a crash
    d = {"metricDescriptors": [{"metricsIndex": 0, "key": "directTimestamp"}, {"metricsIndex": 1, "key": "directHeartRate"}],
         "activityDetailMetrics": [{"metrics": [1700000000000, 150.4]}, {"metrics": [1700000002000]}, {"metrics": None}]}
    assert A.series(d) == {"t": [0, 2, None], "hr": [150, None, None]}


# ----------------------------------------------------------------------------- the index
def test_index_row_has_the_documented_fields(runs):
    r = A.index_row(answers(runs[0])["row"])
    assert r == {"id": runs[0], "name": "Morning Run", "type": "running", "start_local": "2026-11-20T06:41:12",
                 "distance_m": 5050, "duration_s": 1500, "moving_s": 1491, "avg_hr": 149, "max_hr": 176,
                 "elev_gain_m": 41, "detail": "none", "workout_id": 1000000777}
    free = A.index_row(answers(runs[1])["row"], "full")
    assert "workout_id" not in free and free["detail"] == "full" and free["start_local"] == "2026-11-21T17:05:30"
    assert A.index_row(answers(runs[2])["row"])["type"] == "cycling"
    sparse = A.index_row({"activityId": 7})
    assert sparse["id"] == 7 and sparse["name"] is None and sparse["distance_m"] is None and sparse["type"] is None
    with pytest.raises(ValueError):
        A.index_row({"activityId": 1}, "partial")
    assert len(json.dumps(r)) < 330                                                                  # ~300 B a row


def test_index_rows_have_no_position_and_no_identity(runs):
    for i in runs:
        assert not [k for k in A.index_row(answers(i)["row"]) if A.drop_key(k)]


def test_new_index_and_merge_rows(runs):
    idx = A.new_index("2026-11-23T10:00:00", "2026-11-20", "2026-11-23")
    assert idx == {"kind": "garmin-activities-cache", "schema": 1, "read_at": "2026-11-23T10:00:00",
                   "range": {"from": "2026-11-20", "to": "2026-11-23"}, "privacy_level": "none", "activities": []}
    rows = [A.index_row(answers(i)["row"]) for i in runs]
    idx2 = A.merge_rows(idx, reversed(rows))
    assert [r["id"] for r in idx2["activities"]] == list(runs) and idx["activities"] == []        # sorted by start, a copy
    again = A.merge_rows(idx2, [A.index_row(answers(runs[0])["row"], "full")], read_at="2026-11-24T08:00:00")
    assert len(again["activities"]) == 3 and again["activities"][0]["detail"] == "full" and again["read_at"] == "2026-11-24T08:00:00"
    gone = A.merge_rows(again, [], remove_ids=[runs[1], 123])
    assert [r["id"] for r in gone["activities"]] == [runs[0], runs[2]]


def test_index_file_round_trip_and_damage(tmp_path, runs):
    assert A.read_index(tmp_path) is None
    idx = A.merge_rows(A.new_index("2026-11-23T10:00:00"), [A.index_row(answers(i)["row"]) for i in runs])
    p = A.write_index(tmp_path, idx)
    assert p == tmp_path / "garmin-cache" / "activities.json" and A.read_index(tmp_path) == idx
    p.write_text("{not json", encoding="utf-8")
    with pytest.raises(A.CacheError):
        A.read_index(tmp_path)
    p.write_text(json.dumps({"kind": "other", "schema": 1, "activities": []}), encoding="utf-8")
    with pytest.raises(A.CacheError):
        A.read_index(tmp_path)
    p.write_text(json.dumps({**idx, "schema": 2}), encoding="utf-8")
    with pytest.raises(A.CacheError, match="newer"):
        A.read_index(tmp_path)


# ----------------------------------------------------------------------------- the files: atomic, gzip
def test_an_activity_is_gzip_json_and_round_trips(tmp_path, runs):
    rec = build(runs[0])
    p = A.write_activity(tmp_path, runs[0], rec)
    assert p == tmp_path / "garmin-cache" / "activities" / f"{runs[0]}.json.gz"
    raw = p.read_bytes()
    assert raw[:2] == b"\x1f\x8b"                                                                    # gzip
    assert json.loads(gzip.decompress(raw).decode("utf-8")) == rec == A.read_activity(tmp_path, runs[0])
    assert len(raw) < len(gzip.decompress(raw)) / 3                                                  # it does compress
    assert A.write_activity(tmp_path, runs[0], rec).read_bytes() == raw                              # same bytes twice
    assert A.read_activity(tmp_path, 1) is None


def test_a_hand_built_record_is_stripped_on_the_way_out(tmp_path):
    A.write_activity(tmp_path, 5, {"kind": "garmin-activity", "schema": 1, "id": 5, "summary": {"startLatitude": 4.5, "n": 1}})
    assert A.read_activity(tmp_path, 5)["summary"] == {"n": 1}


def test_damaged_or_foreign_activity_files(tmp_path):
    p = A.activity_path(tmp_path, 9)
    p.parent.mkdir(parents=True)
    p.write_bytes(b"not gzip")
    with pytest.raises(A.CacheError):
        A.read_activity(tmp_path, 9)
    p.write_bytes(gzip.compress(b'{"kind": "x"}'))
    with pytest.raises(A.CacheError):
        A.read_activity(tmp_path, 9)
    p.write_bytes(gzip.compress(b'{"kind": "garmin-activity", "schema": 9}'))
    with pytest.raises(A.CacheError, match="newer"):
        A.read_activity(tmp_path, 9)


def test_a_failed_write_keeps_the_old_file_and_leaves_no_temp(tmp_path, runs, monkeypatch):
    rec = build(runs[0])
    A.write_activity(tmp_path, runs[0], rec)
    idx = A.merge_rows(A.new_index("t"), [A.index_row(answers(runs[0])["row"])])
    A.write_index(tmp_path, idx)
    before = {p: p.read_bytes() for p in (tmp_path / "garmin-cache").rglob("*") if p.is_file()}

    def boom(src, dst):
        raise PermissionError("held open")

    monkeypatch.setattr("alex.store.os.replace", boom)
    monkeypatch.setattr("alex.store.time.sleep", lambda s: None)
    with pytest.raises(PermissionError):
        A.write_activity(tmp_path, runs[0], dict(rec, fetched_at="2026-11-24T00:00:00"))
    with pytest.raises(PermissionError):
        A.write_index(tmp_path, dict(idx, read_at="later"))
    monkeypatch.undo()
    after = {p: p.read_bytes() for p in (tmp_path / "garmin-cache").rglob("*") if p.is_file()}
    assert after == before, "the old files are intact and no temp file is left behind"
    assert A.read_activity(tmp_path, runs[0])["fetched_at"] == "2026-11-23T10:00:00"


def test_delete_activity(tmp_path, runs):
    A.write_activity(tmp_path, runs[0], build(runs[0]))
    assert A.delete_activity(tmp_path, runs[0]) is True and A.read_activity(tmp_path, runs[0]) is None
    assert A.delete_activity(tmp_path, runs[0]) is False


# ----------------------------------------------------------------------------- location (D-W291) and the privacy test
def test_the_location_level_is_none_whatever_the_setting_says():
    assert A.activity_location() == "none"
    for level in ("none", "area", "track", None, "junk"):
        assert A.activity_location(M.Settings(activity_location=level)) == "none"
    assert A.new_index("t")["privacy_level"] == "none"
    src = open(A.__file__, encoding="utf-8").read()
    for call in ("get_activity_polyline", "get_activity_map_details", "download_activity"):
        assert call not in src


def coordinates_of(aid):
    """Every latitude / longitude number the fake can answer for ``aid`` (found by key name in the raw answers, and in
    the details channels), as the text a JSON file would hold."""
    a = FakeGarmin.A[aid]
    found = set()

    def walk(v):
        if isinstance(v, dict):
            for k, x in v.items():
                if k in COORD_KEYS and isinstance(x, (int, float)):
                    found.add(json.dumps(x))
                else:
                    walk(x)
        elif isinstance(v, list):
            for x in v:
                walk(x)

    walk([a["row"], a["summary"], a["laps"], a["weather"]])
    for k in ("directLatitude", "directLongitude"):
        found |= {json.dumps(x) for x in a["series"].get(k, [])}
    return found


def cache_texts(folder):
    """Every file the cache holds, as text (the gzip files decompressed), and the file names."""
    out = {}
    for p in sorted((folder).rglob("*")):
        if p.is_file():
            data = p.read_bytes()
            out[str(p.relative_to(folder))] = (gzip.decompress(data) if p.suffix == ".gz" else data).decode("utf-8")
    return out


def test_no_coordinate_and_no_identity_word_reaches_any_file(tmp_path, runs):
    # D-W294 (B3): two more runs whose names carry Garmin's place (the answers' locationName, "Ville-Fictive")
    runs = runs + (FakeGarmin.add_free_run("2026-11-23", name="Ville-Fictive Running"),
                   FakeGarmin.add_structured_run("2026-11-24", name="VILLE-FICTIVE - Tempo"))
    coords = set()
    for aid in runs:
        coords |= coordinates_of(aid)
    assert len(coords) > 1000 and all(len(c) >= 6 for c in coords)                 # tracks of 1,500 + 1,200 + 1,500 samples
    # the fake does answer a position everywhere the probe found one (so this test means something)
    a = answers(runs[0])
    for name, answer in (("row", a["row"]), ("summary", a["activity"]), ("laps", a["laps_raw"]), ("weather", a["weather_raw"])):
        assert any(c in json.dumps(answer) for c in coords), name
    assert "directLatitude" in [d["key"] for d in a["details"]["metricDescriptors"]]
    assert "weatherStationDTO" in a["weather_raw"] and "Station Fictive" in json.dumps(a["weather_raw"])
    raw_text = json.dumps([answers(i) for i in runs], ensure_ascii=False)
    for secret in fakes.RICH_SECRETS + ("3344556677",):
        assert secret in raw_text, secret

    # feed every activity through the whole pipeline, write everything, search every file
    rows = []
    for aid in runs:
        a = answers(aid)
        A.write_activity(tmp_path, aid, A.build_activity(**a, fetched_at="2026-11-23T10:00:00"))
        rows.append(A.index_row(a["row"], "full"))
    A.write_index(tmp_path, A.merge_rows(A.new_index("2026-11-23T10:00:00", "2026-11-20", "2026-11-22"), rows))
    texts = cache_texts(tmp_path)
    assert len(texts) == 6 and "garmin-cache/activities.json" in {k.replace(os.sep, "/") for k in texts}
    for name, text in texts.items():
        for c in coords:
            assert c not in text, f"coordinate {c} in {name}"
        for secret in fakes.RICH_SECRETS + ("3344556677", "Ville", "Fictive", "Inventée", "Station"):
            assert secret not in text, f"{secret!r} in {name}"
            assert json.dumps(secret, ensure_ascii=True)[1:-1] not in text
        for word in ("atitude", "ongitude", "weatherStation", "ownerId", "userInfo", "activityUUID", "http"):
            assert word not in text, f"{word!r} in {name}"
    # and the useful data is still there
    for aid in runs:
        rec = A.read_activity(tmp_path, aid)
        assert rec["series"]["t"] and rec["summary"]["distance"] and rec["laps"]
    assert A.read_activity(tmp_path, runs[0])["weather"]["temp_c"] == 3.9
    assert [r["name"] for r in A.read_index(tmp_path)["activities"]] == ["Morning Run", "Easy Run", "Lunch Ride", "Running",
                                                                         "Tempo"]
    assert A.read_activity(tmp_path, runs[4])["summary"]["activityName"] == "Tempo"


# ----------------------------------------------------------------------------- the fake itself
def test_the_fake_answers_like_the_probe_found(runs):
    g = FakeGarmin()
    structured, free, ride = runs
    rows = {r["activityId"]: r for r in g.get_activities_by_date("2026-11-20", "2026-11-22")}
    assert rows[structured]["workoutId"] == 1000000777 and rows[free]["workoutId"] is None
    assert g.get_activity(structured)["metadataDTO"]["associatedWorkoutId"] == 1000000777
    assert g.get_activity(free)["metadataDTO"]["associatedWorkoutId"] is None
    assert g.get_activity(structured)["metadataDTO"]["calendarEventInfo"] is None
    laps = g.get_activity_laps(structured)["lapDTOs"]
    assert len(laps) == 8 and {"wktStepIndex", "wktIndex", "intensityType", "directWorkoutComplianceScore"} <= set(laps[0])
    assert len(g.get_activity_laps(free)["lapDTOs"]) == 2 and rows[ride]["activityType"]["typeKey"] == "cycling"
    assert g.get_activity_step_details(structured)["stepDetails"] == []                         # empty on Garmin too
    d = g.get_activity_details(structured, maxchart=10000, maxpoly=0)
    assert [x["key"] for x in d["metricDescriptors"]] == list(fakes.RICH_CHANNELS) and len(fakes.RICH_CHANNELS) == 26
    assert len(g.get_activity_details(free)["metricDescriptors"]) == 24
    w = g.get_activity_weather(structured)
    assert {"latitude", "longitude", "weatherStationDTO"} <= set(w)
    assert [x["zoneNumber"] for x in g.get_activity_hr_in_timezones(structured)] == [1, 2, 3, 4, 5]
    # the old minimal activity still works (the probe's tests use it)
    old = FakeGarmin.add_activity("2026-11-23", 5, 30)
    assert len(g.get_activity_details(old)["metricDescriptors"]) == 6


# ----------------------------------------------------------------------------- schema 4 keys and PUT ignoring `actual`
def test_actual_and_the_sync_keys_round_trip_through_the_model():
    d = {"activity_id": 21345678901, "match": "auto", "linked_at": "2026-11-21T08:12:00", "start_time": "2026-11-20T06:41:12",
         "type": "running", "distance_km": 13.21, "duration_s": 3851, "avg_hr": 148, "shift_days": -1}
    a = M.from_dict(M.Actual, d) if hasattr(M, "from_dict") else None
    if a is not None:
        assert M.to_dict(a) == d
    ws_gs = M.GarminSync(last_activities_read="2026-11-20", activities_unlinked=[1, 2])
    assert M.to_dict(ws_gs) == {"last_push": None, "last_pull": None, "last_activities_read": "2026-11-20",
                                "activities_unlinked": [1, 2]}
    assert M.to_dict(M.Settings(activity_location="area"))["activity_location"] == "area"
    assert "activity_location" not in M.to_dict(M.Settings())


def _put_actual_env(make_env, tmp_path):
    from alex.store import Store
    import conftest
    data = conftest.wpd_data()
    for e in data["calendar"]:
        if e["id"] == "c_q1w2e3":
            e["actual"] = {"activity_id": 21345678901, "match": "auto", "type": "running", "distance_km": 8.1,
                           "duration_s": 2400, "avg_hr": 150, "shift_days": 1}
    folder = tmp_path / "put_data"
    Store(folder).create(data)
    return make_env(folder=folder, name="put")


def test_put_of_a_calendar_entry_ignores_actual(make_env, tmp_path):
    pytest.importorskip("fastapi")
    env = _put_actual_env(make_env, tmp_path)
    mine = {"activity_id": 21345678901, "match": "auto", "type": "running", "distance_km": 8.1, "duration_s": 2400,
            "avg_hr": 150, "shift_days": 1}
    e = env.get("/api/calendar/c_q1w2e3").json()
    assert e["actual"] == {**mine, "linked_at": None, "start_time": None, "sets": None, "reps": None}
    for sent in ({"activity_id": 1, "match": "manual"}, None, {"activity_id": 0, "match": "none"}):
        r = env.put("/api/calendar/c_q1w2e3", {**e, "km": 9, "actual": sent})
        assert r.status_code == 200 and r.json()["km"] == 9
        assert r.json()["actual"] == e["actual"], sent
        assert env.get("/api/calendar/c_q1w2e3").json()["actual"] == e["actual"]
    # a new entry never starts with one either
    new = {"id": "", "date": env.free_dates("2026-11-02")[0], "sport": "run", "workout": "wo_ga", "km": 8,
           "actual": {"activity_id": 5, "match": "manual"}}
    r = env.post("/api/calendar", new)
    assert r.status_code == 201 and r.json()["actual"] is None
