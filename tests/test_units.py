"""QoL-15 imperial units (docs/language-and-units.md#units, D-W250…D-W259): conversions, the engine in miles, the schema,
and the units switch route.

Self-contained: ``tests/fixtures/workspace_wpd.json`` (tracked, read only) loaded in memory; the API tests use their own
throw-away data folder. One test uses the sample season.
"""
import copy
import json
import random
import sys
from pathlib import Path

import pytest

TESTS = Path(__file__).resolve().parent
ROOT = TESTS.parent
for p in (str(ROOT), str(TESTS)):
    if p not in sys.path:
        sys.path.insert(0, p)

from alex import model as M  # noqa: E402
from alex import units as U  # noqa: E402
from alex.engine import Engine, EngineError  # noqa: E402
from alex.schema_check import item_errors, workspace_errors  # noqa: E402
from alex.util import parse_mmss  # noqa: E402
from alex.validate import validate  # noqa: E402

WPD = TESTS / "fixtures" / "workspace_wpd.json"


def wpd() -> dict:
    return M.migrate(json.loads(WPD.read_text(encoding="utf-8")))[0]          # schema 3 fixture -> 4 (no data change)


def load(units="metric", dist=False, edit=None) -> M.Workspace:
    d = wpd()
    d["settings"]["units"] = units
    if dist:                                     # the switch's rewrite: " · {km} km" -> " · {dist}"
        for w in d["workouts"]:
            w["name_pattern"] = w["name_pattern"].replace(" · {km} km", " · {dist}")
    if edit:
        edit(d)
    return M.load_workspace(d)


def built(ws):
    eng = Engine(ws)
    out = {}
    for e in sorted(ws.calendar, key=lambda x: x.date):
        day = eng.resolve_day(e)
        payload, version, summary = eng.payload(day)
        out[e.id] = (day, payload, summary)
    return out


def numbers(payload):
    """A payload without its text: name, description and the progression stage notes."""
    p = copy.deepcopy(payload)
    p.pop("workoutName"), p.pop("description")

    def walk(steps):
        for st in steps:
            if str(st.get("description", "")).startswith("Progression stage"):
                st.pop("description")
            walk(st.get("workoutSteps") or [])
    walk(p["workoutSegments"][0]["workoutSteps"])
    return p


# ============================================================================= conversions (alex/units.py)
def test_the_mile_and_the_text_helpers():
    assert U.MI_KM == 1.609344
    assert U.trim(6.20, 2) == "6.2" and U.trim(10.0, 1) == "10" and U.trim(6.2137, 2) == "6.21"
    mi = U.IMPERIAL
    assert mi.dist(9.978) == "6.2 mi" and mi.dist(16.0934) == "10 mi" and mi.dist(49.9, 0) == "31 mi"
    assert mi.name_dist(10) == "6.21 mi" and mi.name_dist(9.978) == "6.2 mi" and mi.name_dist(16.093) == "10 mi"
    assert U.METRIC.name_dist(10) == "10 km" and U.METRIC.name_dist(12.5) == "12.5 km"
    assert mi.pace(370) == "9:55" and mi.pace_text(370) == "9:55/mi" and U.METRIC.pace(370) == "6:10"
    assert U.km_from_mi(6.2) == 9.978 and U.pace_sec_per_km(596) == 370.3
    assert U.fmt_pace_stored(370.3) == "6:10.3" and U.fmt_pace_stored(370) == "6:10"
    assert U.units_of("imperial") is U.IMPERIAL and U.units_of(None) is U.METRIC
    assert U.units_of(load("imperial")) is U.IMPERIAL and U.units_of(load().settings) is U.METRIC


def test_every_hundredth_of_a_mile_comes_back_equal():
    for i in range(1, 10001):                  # 0.01 .. 100 mi
        mi = i / 100
        km = U.km_from_mi(mi)
        assert round(km / U.MI_KM, 2) == mi, mi
        assert U.IMPERIAL.name_dist(km) == f"{U.trim(mi, 2)} mi"


def test_every_whole_second_mile_pace_comes_back_equal():
    for sec in range(180, 1201):               # 3:00 .. 20:00 /mi
        stored = U.fmt_pace_stored(U.pace_sec_per_km(sec))
        assert round(parse_mmss(stored) * U.MI_KM) == sec, (sec, stored)
        assert U.IMPERIAL.pace(parse_mmss(stored)) == U.fmt_mmss(sec)


def test_offsets_and_tolerances_per_mile_come_back_equal():
    for s in range(0, 61):                     # seconds per mile -> per km to 0.1 s -> back
        per_km = round(s / U.MI_KM, 1)
        assert round(per_km * U.MI_KM) == s


def test_parse_mmss_reads_tenths_and_keeps_whole_seconds_ints():
    assert parse_mmss("6:10.3") == pytest.approx(370.3) and parse_mmss("6:10") == 370
    assert isinstance(parse_mmss("4:25"), int) and parse_mmss("6:10.0") == 370
    with pytest.raises(ValueError):
        parse_mmss("6:10.33")


def test_untouched_values_never_change():
    """A value that started as round km keeps it: the conversion is only for showing and typing."""
    ws = load("imperial")
    assert [e.km for e in ws.calendar] == [e["km"] for e in wpd()["calendar"]]
    assert M.to_dict(load("imperial").profile) == M.to_dict(load().profile)


# ============================================================================= the schema
def test_a_pace_with_tenths_and_a_mi_rep_unit_validate():
    d = wpd()
    d["profile"]["run"]["paces"]["easy"] = "6:10.3"
    d["settings"]["default_pace"] = "6:40.5"
    d["sets"].append({"id": "set_mile", "name": "Mile repeats", "sport": "run", "kind": "VO2max", "pattern": False,
                      "sets": 1, "skip_last_recovery": True, "between_sets": None, "name_override": None,
                      "segments": [{"reps": 2, "length": 1, "unit": "mi", "target": "vo2", "note": None,
                                    "recovery": {"by": "Time", "time": "2:00", "target": "jog"}}]})
    assert workspace_errors(d) == []
    assert item_errors("settings", {**d["settings"], "default_pace": "6:40.55"}, "Settings")
    assert item_errors("sets", {**d["sets"][-1], "segments": [{**d["sets"][-1]["segments"][0], "unit": "yd"}]}, "Set")
    # a step time keeps whole seconds (Mmss): tenths are for paces only
    wo = copy.deepcopy(d["workouts"][0])
    wo["blocks"][0] = {**wo["blocks"][0], "ends": "Time", "time": "5:00.5"}
    wo["blocks"][0].pop("share", None)
    assert item_errors("workouts", wo, "Workout")


def test_every_existing_fixture_still_validates():
    assert workspace_errors(wpd()) == []
    starter = json.loads((ROOT / "examples" / "starter.alex.json").read_text(encoding="utf-8"))
    assert all("{km} km" not in w["name_pattern"] for w in starter["workouts"])          # the starter uses {dist}


# ============================================================================= the engine in miles
def test_imperial_payload_numbers_equal_the_metric_ones():
    metric, imperial = built(load()), built(load("imperial", dist=True))
    assert metric.keys() == imperial.keys()
    for k in metric:
        assert numbers(metric[k][1]) == numbers(imperial[k][1]), k
        assert (" mi" in imperial[k][0].name) == ("{dist}" in imperial[k][0].workout.name_pattern), k


def test_dist_in_metric_is_exactly_km_km():
    """{dist} in a metric workspace gives exactly what {km} km gave: every name and payload byte for byte."""
    a, b = built(load()), built(load(dist=True))
    for k in a:
        assert a[k][0].name == b[k][0].name and a[k][1] == b[k][1] and a[k][2] == b[k][2], k


def test_names_summaries_and_progression_notes_follow_the_units():
    imp = built(load("imperial", dist=True))
    by_wo = {d.workout.id: (d, p, s) for d, p, s in imp.values()}
    day, payload, summary = by_wo["wo_ga"]
    assert f"· {U.IMPERIAL.name_dist(day.km)}" in day.name and " mi" in day.name
    assert "/mi" in summary or "HR" in summary
    assert " km" not in summary
    vo2_day, vo2_payload, vo2_summary = by_wo["wo_vo2"]
    assert "1000 m" in vo2_summary or "×" in vo2_summary            # a rep keeps its own length
    assert " km" not in vo2_summary.replace("1000 m", "")


def test_a_progression_run_writes_its_notes_per_mile():
    def add(d):
        d["calendar"].append({"id": "cal_prog", "date": "2026-12-01", "sport": "run", "workout": "wo_long_prog",
                              "km": 16.093})
    eng = Engine(load("imperial", dist=True, edit=add))
    day = eng.resolve_day(next(e for e in eng.ws.calendar if e.id == "cal_prog"))
    payload, _, summary = eng.payload(day)
    notes = [st.get("description", "") for st in payload["workoutSegments"][0]["workoutSteps"]]
    assert any(n.startswith("Progression stage") and n.endswith("/mi") for n in notes), notes
    assert "Progression 5 mi: 3 × 1.7 mi, 9:39 → 8:24" in summary and day.name.endswith("· 10 mi")
    metric = Engine(load(dist=True, edit=add))
    mday = metric.resolve_day(next(e for e in metric.ws.calendar if e.id == "cal_prog"))
    mpayload, _, msummary = metric.payload(mday)
    assert numbers(mpayload) == numbers(payload)
    assert any(st.get("description", "").endswith("/km") for st in mpayload["workoutSegments"][0]["workoutSteps"])


def test_a_400_m_rep_set_keeps_metres_in_miles():
    """A rep's length ("8×400 m") stays in metres for a runner in miles (set name, step text, Garmin name)."""
    def add(d):
        d["calendar"].append({"id": "cal_400", "date": "2026-12-02", "sport": "run", "workout": "wo_vo2", "km": 9.656,
                              "overrides": {"b3": {"params": {"reps": 8, "length": 400, "unit": "m"}}}})
    for units in ("imperial", "metric"):
        eng = Engine(load(units, dist=True, edit=add))
        day = eng.resolve_day(next(e for e in eng.ws.calendar if e.id == "cal_400"))
        payload, _, summary = eng.payload(day)
        assert "8×400 m" in day.name, day.name
        assert ("· 6 mi" if units == "imperial" else "· 9.656 km") in day.name
        reps = [st for g in payload["workoutSegments"][0]["workoutSteps"] if g["type"] == "RepeatGroupDTO"
                for st in g["workoutSteps"] if st["stepType"]["stepTypeKey"] == "interval"]
        assert [st["endConditionValue"] for st in reps].count(400.0) == 1     # 8 × [400 m, jog] (the strides are 100 m)
        assert "Interval 400 m @ " in summary and ("/mi" in summary) == (units == "imperial")


def test_a_recovery_distance_keeps_metres_in_miles():
    """Like a rep, a recovery by distance keeps metric in the step text; Garmin gets the same metres."""
    def add(d):
        rec = next(s for s in d["sets"] if s["id"] == "set_vo2_reps")["segments"][0]["recovery"]
        rec.update({"by": "Distance", "km": 0.2, "pct": None})
        d["calendar"].append({"id": "cal_rec", "date": "2026-12-02", "sport": "run", "workout": "wo_vo2", "km": 10})
    for units in ("imperial", "metric"):
        eng = Engine(load(units, edit=add))
        day = eng.resolve_day(next(e for e in eng.ws.calendar if e.id == "cal_rec"))
        payload, _, summary = eng.payload(day)
        assert " 200 m" in summary and " 0.12 mi" not in summary, summary
        recs = [st for g in payload["workoutSegments"][0]["workoutSteps"]
                if g["type"] == "RepeatGroupDTO" for st in g["workoutSteps"] if st["stepType"]["stepTypeKey"] == "recovery"]
        assert 200.0 in [st["endConditionValue"] for st in recs]


def test_a_mile_rep_unit_keeps_miles_in_km():
    def add(d):
        d["sets"].append({"id": "set_mile", "name": "Mile repeats", "sport": "run", "kind": "VO2max", "pattern": False,
                          "sets": 1, "skip_last_recovery": True, "between_sets": None, "name_override": None,
                          "segments": [{"reps": 2, "length": 1, "unit": "mi", "target": "vo2", "note": "{length}",
                                        "recovery": {"by": "Time", "time": "2:00", "target": "jog"}}]})
        d["calendar"].append({"id": "cal_mile", "date": "2026-12-03", "sport": "run", "workout": "wo_vo2", "km": 12,
                              "overrides": {"b3": {"set": "set_mile"}}})
    ws = load(edit=add)
    errs = [i for i in validate(ws) if i.severity == "error" and "mile" in str(i.where.id)]
    assert errs == []
    eng = Engine(ws)
    day = eng.resolve_day(next(e for e in ws.calendar if e.id == "cal_mile"))
    payload, _, summary = eng.payload(day)
    assert "2×1 mi" in day.name and "Interval 1 mi" in summary
    reps = [st for g in payload["workoutSegments"][0]["workoutSteps"] if g["type"] == "RepeatGroupDTO"
            for st in g["workoutSteps"] if st.get("endConditionValue") == 1610.0]
    assert len(reps) == 1 and reps[0]["description"] == "1 mi"           # 1 mi = 1609.3 m, 10 m rounding


def test_race_sets_in_miles_keep_their_race_names():
    from alex.sports import get_sport
    from alex.sports.base import PatternChoice
    run = get_sport("run")
    race = M.load_workspace(wpd()).sets[-1]
    assert race.kind == "Race"
    name = lambda length, unit: run.pattern_name(race, PatternChoice(1, 1, length, unit, None), None, {})  # noqa: E731
    assert name(13.1, "mi") == "half marathon" and name(26.2, "mi") == "marathon" and name(10, "mi") == "10 mi"
    assert name(21.1, "km") == "half marathon" and name(10, "km") == "10K"


def test_validation_messages_say_miles():
    def bad(d):
        d["profile"]["run"]["paces"]["easy"] = "11:00"
        d["settings"]["fill_round_km"] = 0
    msgs = [i.message for i in validate(load("imperial", edit=bad))]
    assert any("outside 4:01-16:06 /mi" in m and "17:42" in m for m in msgs), msgs
    assert "Fill rounding must be above 0 mi" in msgs
    msgs = [i.message for i in validate(load(edit=bad))]
    assert any("outside 2:30-10:00 /km" in m and "(11:00)" in m for m in msgs)
    assert "Fill rounding must be above 0 km" in msgs


def test_a_fill_error_says_miles():
    def short(d):
        d["calendar"][0]["km"] = 1
    eng = Engine(load("imperial", edit=short))
    with pytest.raises(EngineError) as e:
        eng.resolve_day(eng.ws.calendar[0])
    assert " mi " in str(e.value) and " km" not in str(e.value)


def test_resolved_values_are_per_mile_and_numbers_per_km():
    from alex.profile import zone_rows
    imp = {r["zone"]["key"]: r for r in zone_rows(load("imperial"))}
    met = {r["zone"]["key"]: r for r in zone_rows(load())}
    assert imp["vo2"]["pace"]["low"] == met["vo2"]["pace"]["low"]
    assert met["vo2"]["pace"]["low_text"] == "4:15" and imp["vo2"]["pace"]["low_text"] == U.IMPERIAL.pace(255)


def test_the_sample_season_in_miles_sends_the_same_numbers():
    """The sample season switched to imperial: every payload's numbers equal the metric ones; only names,
    descriptions and progression notes differ; {dist} in metric equals {km} km for every session."""
    from conftest import sample_workspace
    ws = sample_workspace()
    ws_dist = copy.deepcopy(ws)
    for w in ws_dist.workouts:
        w.name_pattern = w.name_pattern.replace(" · {km} km", " · {dist}")
    ws_imp = copy.deepcopy(ws_dist)
    ws_imp.settings.units = "imperial"
    a, b, c = built(ws), built(ws_dist), built(ws_imp)
    for k in a:
        assert a[k][1] == b[k][1] and a[k][0].name == b[k][0].name, k
        assert numbers(a[k][1]) == numbers(c[k][1]), k
    assert any(" mi" in c[k][0].name for k in c)


# ============================================================================= the units switch (POST /api/settings/units)
@pytest.fixture
def wpd_env(make_env, tmp_path):
    from alex.store import Store
    folder = tmp_path / "wpd_data"
    folder.mkdir()
    Store(folder).create(load())
    return make_env(folder=folder, name="wpd")


def test_the_switch_previews_then_applies_as_one_undoable_change(wpd_env):
    env = wpd_env
    before = env.ws()
    pre = env.post("/api/settings/units", {"units": "imperial"})
    assert pre.status_code == 200, pre.text
    r = pre.json()
    assert r["applied"] is False and r["current"] == "metric" and r["units"] == "imperial"
    assert r["fills"] == {"fill_round_km": [0.5, 0.402], "fill_min_km": [1.5, 1.609], "progression_stage_km": [3, 3.219]}
    assert {p["id"] for p in r["patterns"]} == {"wo_ga", "wo_vo2", "wo_long_prog"}
    assert r["future_days"] >= 1 and 0 <= r["on_garmin"] <= r["future_days"]
    assert env.ws() == before                                         # a preview writes nothing
    depth = len(env.get("/api/changes").json()["changes"])
    res = env.post("/api/settings/units", {"units": "imperial", "apply": True}, headers={"If-Match": env.etag()})
    assert res.status_code == 200 and res.json()["applied"] is True
    ws = env.ws()
    assert ws["settings"]["units"] == "imperial" and ws["settings"]["fill_min_km"] == 1.609
    assert next(w for w in ws["workouts"] if w["id"] == "wo_ga")["name_pattern"] == "GA{extras} · {dist}"
    assert [e["km"] for e in ws["calendar"]] == [e["km"] for e in before["calendar"]]        # no session changes
    assert len(env.get("/api/changes").json()["changes"]) == depth + 1                       # one change
    assert env.post("/api/undo").status_code == 200
    assert env.ws() == before


def test_the_switch_without_its_options_and_back_to_metric(wpd_env):
    env = wpd_env
    res = env.post("/api/settings/units", {"units": "imperial", "apply": True, "round_fills": False,
                                           "rewrite_patterns": False}, headers={"If-Match": env.etag()})
    assert res.status_code == 200, res.text
    ws = env.ws()
    assert ws["settings"]["units"] == "imperial" and ws["settings"]["fill_min_km"] == 1.5
    assert "{km} km" in next(w for w in ws["workouts"] if w["id"] == "wo_ga")["name_pattern"]
    again = env.post("/api/settings/units", {"units": "imperial", "apply": True}, headers={"If-Match": env.etag()})
    assert again.status_code in (400, 422)
    back = env.post("/api/settings/units", {"units": "metric", "apply": True}, headers={"If-Match": env.etag()})
    assert back.status_code == 200 and env.ws()["settings"]["units"] == "metric"
    assert env.ws()["settings"]["fill_round_km"] == 0.5


def test_the_switch_refuses_a_stale_etag_and_a_read_only_window(wpd_env, make_env):
    env = wpd_env
    stale = env.etag()
    env.put("/api/settings", {**env.ws()["settings"], "workspace_name": "Changed"}, headers={"If-Match": stale})
    r = env.post("/api/settings/units", {"units": "imperial", "apply": True}, headers={"If-Match": stale})
    assert r.status_code == 409
    other = make_env(imported=False, folder=env.folder, name="wpd", host="PC-B")      # another PC: read-only (the lock)
    r = other.post("/api/settings/units", {"units": "imperial", "apply": True}, headers={"If-Match": other.etag()})
    assert r.status_code == 423
    assert other.post("/api/settings/units", {"units": "imperial"}).status_code == 200      # a preview still works
    assert env.ws()["settings"]["units"] == "metric"
