"""QoL-22 add-on (docs/planned-vs-done.md#privacy, D-W280 as amended; docs/planned-vs-done.md#the-record): what an AI
gets of planned vs done and of completed activities, ``GET /api/activities/ai`` (alex/ai_activities.py), against the
fake Garmin account only (no login, no network, throw-away data folders).

The privacy tests feed the fake's real-shaped activities through the real read path (coordinates in every answer, the
weather station, Garmin's place, device and owner ids, titles with a name or a place, a note on the session), then call
the route at both levels and assert that none of it comes back: no coordinate, no station, no place, no title, no note,
no Garmin activity / workout / device id, and at Level 3 no date, no time of day, relative elevation. The level can't be
loosened by a request; Off / Read only / Read and write; ids never reused, a stale one refused; the 100 m series; no Garmin call.
The MCP tools over this route are in tests/test_qol22_activities_mcp.py.

The fixture's calendar (tests/fixtures/workspace_wpd.json): ``c_7f3a9c01`` Nov 23, 11 km, pushed as Garmin workout
1000000002; today is Nov 24.
"""
import json
import re

import pytest

pytest.importorskip("fastapi")
pytest.importorskip("httpx")
pytest.importorskip("cryptography")
pytest.importorskip("keyring")

import fakes  # noqa: E402
from test_qol18_read import ae, coordinates_of, ok, read  # noqa: E402,F401

from alex import ai_activities as AI  # noqa: E402
from alex import api as API  # noqa: E402

FakeGarmin = fakes.FakeGarmin
NEXT = "c_7f3a9c01"
NOTE = "felt flat on the hills, Secret-Note"
HEAD = {"X-Alex-Client": "mcp; tests"}
TITLES = ("Zorblax Tempo with Bob", "Quuxrun", "Plugh Lunch Ride")        # the stored titles (a place was taken out of one)
#: Everything the fake puts in a Garmin answer that must never reach an AI (besides the coordinates).
WORDS = ("Zorblax", "with Bob", "Quuxrun", "Plugh", "Lunch Ride", "Ville-Fictive", "Fictive", "STN-FICT", "Station",
         "Aéroport", "America/Toronto", "pat.inventee", "Pat Inventée", "Inventée", "00000000-aaaa", "Secret-Note",
         "felt flat", "example.invalid", "3344556677", "9988776655", "8877665544", "1000000002", "1000000777",
         "Morning Run", "Easy Run")


@pytest.fixture
def scene(ae):
    """A structured run Nov 23 (titled "Zorblax Tempo with Bob", linked to the pushed session), a free run Nov 21 (an
    extra; Garmin's place in its title) and a ride Nov 22 (other); a note on the session."""
    s = (FakeGarmin.add_structured_run("2026-11-23", workout_id=1000000002, name="Zorblax Tempo with Bob"),
         FakeGarmin.add_free_run("2026-11-21", name="Ville-Fictive Quuxrun"),
         FakeGarmin.add_other_activity("2026-11-22", name="Plugh Lunch Ride"))
    assert ok(read(ae))["linked"] == 1
    e = ae.get(f"/api/calendar/{NEXT}").json()
    ok(ae.put(f"/api/calendar/{NEXT}", {**e, "note": NOTE}, headers={"If-Match": ae.etag()}))
    return s


def ai(ae, code=200, headers=HEAD, **q):
    r = ae.get("/api/activities/ai", params={k: v for k, v in q.items() if v is not None}, headers=headers)
    assert r.status_code == code, r.text
    return r.json()


def pvd(ae, **q):
    return ai(ae, view="planned_vs_done", **{"from": "2026-11-16", "to": "2026-11-29", **q})


def listing(ae, **q):
    return ai(ae, view="activities", **{"from": "2026-11-16", "to": "2026-11-29", **q})


def set_level(ae, level):
    s = ae.get("/api/settings").json()
    if level is None:
        s.pop("ai_activity_level", None)
    else:
        s["ai_activity_level"] = level
    ok(ae.put("/api/settings", s, headers={"If-Match": ae.etag()}))


def text_of(answer):
    return json.dumps(answer, ensure_ascii=False)


def assert_clean(text, scene_ids):
    """No coordinate, no word of the fake's identity data, no Garmin activity id."""
    coords = set()
    for aid in scene_ids:
        coords |= coordinates_of(aid)
    assert len(coords) > 1000
    found = sorted(c for c in coords if c in text)
    assert not found, f"coordinates: {found[:5]}"
    for w in WORDS:
        assert w not in text, w
    for aid in scene_ids:
        assert str(aid) not in text, aid


def all_answers(ae, scene_ids, **q):
    """The three views, the single activity with and without its series."""
    out = [pvd(ae, **q), listing(ae, **q)]
    names = [a["id"] for a in out[1]["activities"]]
    assert len(names) == 3 and [int(n[4:]) for n in names] == list(range(int(names[0][4:]), int(names[0][4:]) + 3))
    for series in (False, True):
        for name in (names[2], names[0]):                            # the structured run, the free run
            out.append(ai(ae, view="activity", activity=name, series=series, **q))
    return out


# ============================================================================= Level 2, the default
def test_level_2_is_the_default_and_keeps_training_data_only(ae, scene):
    structured, free, ride = scene
    a = pvd(ae)
    assert (a["kind"], a["view"], a["level"]) == ("ai-activities", "planned_vs_done", 2)
    assert a["range"] == {"from": "2026-11-16", "to": "2026-11-29"} and "Level 2" in a["level_text"]
    s = {x["session"]["id"]: x for x in a["sessions"]}[NEXT]
    assert s["session"]["date"] == "2026-11-23" and s["session"]["status"] in ("done", "short", "long")
    assert "note" not in s["session"] and s["planned"]["name"] and s["planned"]["type"]
    assert s["planned"]["steps"] and set(s["planned"]["steps"][0]) == {"i", "kind", "repeat", "end", "target"}
    d = s["done"]
    assert d["id"] == "act_2" and d["date"] == "2026-11-23" and d["hour"] == 6          # the hour, not 06:41:12
    assert d["distance_m"] and d["avg_hr"] and d["avg_s_per_km"] and d["elev_gain_m"] and d["avg_cadence_spm"]
    assert d["weather"]["temp_c"] == 3.9 and d["weather"]["condition"] == "cloudy" and "wind_kph" in d["weather"]
    assert d["hr_zones_s"] and d["training_effect"]["aerobic"] and d["compliance_score"] is not None
    assert not {"name", "activity_id", "location", "start_local"} & set(d)
    assert s["alignment"] == "steps" and len(s["steps"]) == len(s["planned"]["steps"]) and s["steps"][1]["in_target"] in (True, False)
    assert set(s["series"]) == {"available", "samples", "interval_s"} and "href" not in text_of(a)
    assert [w["planned_km"] for w in a["weeks"]] and "week_start" in a["weeks"][0]
    ex = a["extras"]                                                                      # the free run: not on the plan
    assert len(ex) == 1 and ex[0]["date"] == "2026-11-21" and ex[0]["hour"] == 17 and "name" not in ex[0]
    assert a["steps_included"] is True
    assert pvd(ae, **{"from": "2026-10-01", "to": "2026-11-29"})["steps_included"] is False       # a long range: no steps
    assert pvd(ae, **{"from": "2026-10-01", "to": "2026-11-29", "steps": "true"})["steps_included"] is True


def test_the_list_has_every_activity_oldest_first_without_titles(ae, scene):
    structured, free, ride = scene
    a = listing(ae)
    by = {x["id"]: x for x in a["activities"]}
    assert [x["id"] for x in a["activities"]] == ["act_1", "act_2", "act_3"]               # time order: Nov 21, 22, 23
    assert [(x["date"], x["status"], x["type"]) for x in a["activities"]] == [
        ("2026-11-21", "extra", "running"), ("2026-11-22", "other", "cycling"), ("2026-11-23", "linked", "running")]
    assert by["act_3"]["session"] == NEXT and by["act_3"]["hour"] == 6 and by["act_3"]["avg_s_per_km"]
    assert all("name" not in x and "start_local" not in x for x in a["activities"])
    assert [x["id"] for x in listing(ae, **{"from": "2026-11-22", "to": "2026-11-22"})["activities"]] == ["act_4"]  # R11


# ============================================================================= the privacy tests, both levels
@pytest.mark.parametrize("level", [2, 3])
def test_nothing_private_comes_back_at_either_level(ae, scene, level):
    set_level(ae, level)
    answers = all_answers(ae, scene)
    assert {a["level"] for a in answers} == {level}
    for a in answers:
        assert_clean(text_of(a), scene)
    # titles: the stored ones (Garmin's place already out of the second) and what was typed into the first
    for a in answers:
        for t in TITLES:
            assert t not in text_of(a)


def test_level_3_has_no_date_no_time_of_day_no_name_and_relative_elevation(ae, scene):
    set_level(ae, 3)
    answers = all_answers(ae, scene)
    for a in answers:
        text = text_of(a)
        assert not re.search(r"\d{4}-\d{2}-\d{2}", text), re.findall(r".{20}\d{4}-\d{2}-\d{2}.{5}", text)[:3]
        assert not re.search(r"\b\d{1,2}:\d{2}", text) and "hour" not in a.get("range", {})
        assert not re.search(r'"(hour|date|week_start|name|start_local)"', text) and "ALEX" not in text
    a = answers[0]
    assert a["range"] == {"from_day": 0, "to_day": 13, "day_0_weekday": "Mon"}               # Nov 16 is a Monday
    s = [x for x in a["sessions"] if x["done"]][0]
    assert s["session"]["day"] == 7 and s["session"]["weekday"] == "Mon" and "id" not in s["session"]
    assert s["done"]["day"] == 7 and "hour" not in s["done"] and "name" not in s["planned"]
    assert s["planned"]["type"] and s["planned"]["steps"]                                     # type and structure stay
    assert a["weeks"][0]["week_start_day"] == 0 and a["weeks"][1]["week_start_day"] == 7
    lst = answers[1]
    assert [x["day"] for x in lst["activities"]] == [5, 6, 7] and all("session" not in x for x in lst["activities"])
    one = ai(ae, view="activity", activity=lst["activities"][2]["id"], series="true")
    assert one["level"] == 3 and one["activity"]["day"] == 7 and one["activity"]["weekday"] == "Mon" and "session" not in one
    cols = one["series"]["columns"]
    assert "elev_m" not in cols and cols["elev_rel_m"][0] is not None and abs(cols["elev_rel_m"][0]) < 2
    assert one["series"]["elevation"].startswith("relative to the start")


def test_level_2_series_has_altitude_and_level_3_the_same_shape_relative(ae, scene):
    pvd(ae, **{"from": "2026-11-23", "to": "2026-11-23"})
    two = ai(ae, view="activity", activity="act_1", series="true")
    c2 = two["series"]["columns"]
    assert "elev_m" in c2 and "elev_rel_m" not in c2 and 30 < min(x for x in c2["elev_m"] if x is not None) < 35
    set_level(ae, 3)
    pvd(ae, **{"from": "2026-11-23", "to": "2026-11-23"})
    three = ai(ae, view="activity", activity="act_1", series="true")
    c3 = three["series"]["columns"]
    assert abs(c3["elev_rel_m"][0] - (c2["elev_m"][0] - 31.4)) < 1.5
    assert {k: v for k, v in c2.items() if k != "elev_m"} == {k: v for k, v in c3.items() if k != "elev_rel_m"}


# ============================================================================= the level can't be loosened
def test_a_request_can_only_be_stricter_than_the_setting(ae, scene):
    set_level(ae, 3)
    a = pvd(ae, level=2)                                                   # looser: raised to the setting
    assert a["level"] == 3 and "level 3 applies" in a["level_note"] and "day" in a["sessions"][0]["session"]
    assert pvd(ae, level=3)["level"] == 3 and "level_note" not in pvd(ae, level=3)
    set_level(ae, None)                                                    # omitted = 2
    assert pvd(ae)["level"] == 2 and pvd(ae, level=2)["level"] == 2
    st = pvd(ae, level=3)                                                  # stricter: allowed, and stated
    assert st["level"] == 3 and "date" not in st["sessions"][0]["session"]
    assert listing(ae, level=3)["level"] == 3
    first = ai(ae, view="planned_vs_done", **{"from": "2026-11-16", "to": "2026-11-29"})["extras"][0]["id"]
    assert ai(ae, view="activity", activity=first, level=3)["level"] == 3
    for bad in (1, 0, 4, -2):                                              # no Level 1 (no location is stored)
        assert "levels are 2" in ai(ae, 422, view="activities", level=bad, **{"from": "2026-11-16", "to": "2026-11-17"})["error"]
    set_level(ae, 3)
    for view in ("planned_vs_done", "activities"):
        last = ai(ae, view=view, level=2, **{"from": "2026-11-16", "to": "2026-11-29"})
        assert last["level"] == 3
    assert ai(ae, view="activity", activity=last["activities"][0]["id"], level=2)["level"] == 3


def test_the_setting_is_the_athletes_own(ae, scene):
    set_level(ae, 3)
    assert ae.get("/api/ai-access").json()["activity_level"] == 3
    assert pvd(ae)["level"] == 3
    ae.switch(ae.b)                                                        # Jamie never set it: level 2, and no ids of Alex's
    assert ai(ae, 404, view="activity", activity="act_1")["detail"]["activity"] == "stale_id"
    assert pvd(ae)["level"] == 2 and not [x for x in pvd(ae)["sessions"] if x["done"]]       # Jamie's cache is empty


# ============================================================================= ids: never reused, the last answers kept
def test_ids_are_never_reused_and_a_stale_one_is_refused(ae, scene):
    """Fix pack 2 (R11): an id of an earlier list used to name another activity after a later list (also another AI
    client's). The numbers never restart now: an id names its own answer's activity, or answers 404."""
    structured, free, ride = scene
    e = ai(ae, 404, view="activity", activity="act_1")                      # no list answer yet
    assert e["detail"]["activity"] == "unknown_id" and "ask for the list" in e["error"]
    listing(ae, **{"from": "2026-11-23", "to": "2026-11-23"})                # only the structured run: act_1
    assert ai(ae, view="activity", activity="act_1")["activity"]["id"] == "act_1"
    assert ai(ae, view="activity", activity="act_1")["activity"]["date"] == "2026-11-23"
    assert ai(ae, 404, view="activity", activity="act_2")["detail"]["activity"] == "unknown_id"      # never given
    later = listing(ae)                                                     # a new answer: new numbers, in time order
    assert [x["id"] for x in later["activities"]] == ["act_2", "act_3", "act_4"]
    assert ai(ae, view="activity", activity="act_2")["activity"]["date"] == "2026-11-21"
    one = ai(ae, view="activity", activity="act_1")                         # the first answer's id: still its run
    assert one["activity"]["date"] == "2026-11-23" and one["activity"]["id"] == "act_1"
    assert ai(ae, view="activity", activity="ACT_4")["activity"]["id"] == "act_4"       # case doesn't matter
    for bad in ("21000000001", str(structured), "act_99", "garbage", ""):
        assert ai(ae, 404, view="activity", activity=bad)["detail"]["activity"] == "unknown_id"
    assert ai(ae, 404, view="activity")["detail"]["activity"] == "unknown_id"
    for _ in range(AI.KEEP_ANSWERS):                                        # five more lists: the first two drop out
        last = listing(ae)
    assert [x["id"] for x in last["activities"]] == ["act_17", "act_18", "act_19"]
    for old in ("act_1", "act_3"):
        e = ai(ae, 404, view="activity", activity=old)
        assert e["detail"]["activity"] == "stale_id" and "older answer" in e["error"] and old in e["error"]
    assert ai(ae, view="activity", activity="act_5")["activity"]["date"] == "2026-11-21"           # kept: 3rd list
    assert listing(ae, **{"from": "2026-12-01", "to": "2026-12-07"})["activities"] == []           # no ids: keeps all
    assert ai(ae, view="activity", activity="act_5")["activity"]["id"] == "act_5"


def test_another_clients_list_doesnt_change_what_an_id_names(ae, scene):
    """The reviewer's case: a list, then another list (another client, another range), then the first list's id."""
    first = {x["id"]: x["date"] for x in listing(ae)["activities"]}
    pvd(ae, **{"from": "2026-11-22", "to": "2026-11-29"})
    listing(ae, **{"from": "2026-11-22", "to": "2026-11-22"})
    for name, date in first.items():
        assert ai(ae, view="activity", activity=name)["activity"]["date"] == date


def test_an_athlete_switch_forgets_the_ids_but_not_the_counter(ae, scene):
    listing(ae)                                                             # act_1 … act_3 (Alex)
    ae.switch(ae.b)
    assert ai(ae, 404, view="activity", activity="act_2")["detail"]["activity"] == "stale_id"
    assert listing(ae)["activities"] == []                                  # Jamie's cache is empty: nothing given
    ae.switch(ae.a)
    assert ai(ae, 404, view="activity", activity="act_2")["detail"]["activity"] == "stale_id"
    assert [x["id"] for x in listing(ae)["activities"]] == ["act_4", "act_5", "act_6"]


def test_a_single_activity_answer_keeps_the_last_list_numbers(ae, scene):
    listing(ae)
    ai(ae, view="activity", activity="act_3")
    assert ai(ae, view="activity", activity="act_1")["activity"]["date"] == "2026-11-21"   # not renumbered by the first


def test_at_most_ten_single_activities_a_minute(ae, scene):
    listing(ae)
    for _ in range(10):
        ai(ae, view="activity", activity="act_3")
    r = ai(ae, 429, view="activity", activity="act_3")
    assert r["detail"]["ai"] == "rate" and "10 single activities" in r["error"]
    assert listing(ae)["level"] == 2                                        # the lists aren't limited
    ae.state.ai_activity_calls = [t - 61 for t in ae.state.ai_activity_calls]     # a minute later
    ai(ae, view="activity", activity="act_3")


# ============================================================================= one activity and its series
def test_one_activity_has_laps_and_the_series_only_when_asked(ae, scene):
    structured, free, ride = scene
    listing(ae)
    a = ai(ae, view="activity", activity="act_3")
    assert a["view"] == "activity" and a["series"] is None and a["series_available"] is True
    assert a["activity"]["id"] == "act_3" and a["activity"]["detail"] == "full" and a["linked"] is True
    assert a["session"] == NEXT and len(a["laps"]) == 8
    lap = a["laps"][1]
    assert set(lap) <= set(AI.LAP_KEYS) and lap["distance_m"] == 600 and lap["avg_hr"] and lap["intensity_type"] == "interval"
    assert a["activity"]["hr_zones_s"] and a["activity"]["weather"]["humidity_pct"] == 81


def test_the_series_is_resampled_every_100_m(ae, scene):
    structured, free, ride = scene
    listing(ae)
    a = ai(ae, view="activity", activity="act_3", series="true")
    s = a["series"]
    cols = s["columns"]
    total = sum(p[1] for p in FakeGarmin.STRUCTURED_PLAN)                      # 5,050 m in 1,500 s
    assert total == 5050 and s["every_m"] == 100 and s["rows"] == len(cols["dist_m"]) == 51
    assert cols["dist_m"][:3] == [100, 200, 300] and cols["dist_m"][-1] == pytest.approx(total, abs=5)
    assert all(b - a == 100 for a, b in zip(cols["dist_m"][:-2], cols["dist_m"][1:-1]))
    assert set(cols) == {"dist_m", "t_s", "pace_s_per_km", "hr", "cadence", "power_w", "temp_c", "elev_m"}
    assert all(len(v) == s["rows"] for v in cols.values())
    assert cols["t_s"] == sorted(cols["t_s"]) and cols["t_s"][0] > 0 and cols["t_s"][-1] == pytest.approx(1500, abs=3)
    assert cols["pace_s_per_km"][3] == pytest.approx(320, abs=8)             # the warm-up: 1,500 m in 480 s
    assert cols["pace_s_per_km"][16] == pytest.approx(233, abs=8)            # the first interval: 600 m in 140 s
    assert 110 < min(cols["hr"]) and max(cols["hr"]) < 170 and cols["temp_c"][0] == 3.5
    assert not {"gap_speed", "speed", "t"} & set(cols)                        # only the channels allowed
    free_run = ai(ae, view="activity", activity="act_1", series="true")["series"]["columns"]
    assert "power_w" not in free_run and "temp_c" not in free_run             # a channel the device didn't record


def test_a_ride_has_a_summary_and_no_laps_or_series(ae, scene):
    listing(ae)
    a = ai(ae, view="activity", activity="act_2", series="true")
    assert a["activity"]["type"] == "cycling" and a["activity"]["detail"] == "none" and a["laps"] == []
    assert a["series"] is None and "no time series" in a["series_note"] and "the athlete can fetch" in a["detail_note"]
    assert a["linked"] is False and "session" not in a


def test_resampling_by_distance_handles_gaps_stops_and_short_runs():
    s = {"t": [0, 10, 20, 30, 40, 50], "dist_m": [0, 50, 50, 120, 120, 230], "hr": [100, 110, None, 130, 140, 150],
         "elev_m": [20.0, 21.0, 21.0, 22.0, 23.0, 25.0]}
    r = AI.series_by_distance(s, 2)
    c = r["columns"]
    # the run crossed 100 m at 27.1 s and 200 m at 47.3 s (between two samples); the last window ends at 230 m, 50 s
    assert c["dist_m"] == [100, 200, 230] and c["t_s"] == [27, 47, 50] and c["hr"] == [105, 135, 150]
    assert c["pace_s_per_km"] == [271, 201, 91]
    assert c["elev_m"] == [20.7, 22.5, 25] and "cadence" not in c and "power_w" not in c
    r3 = AI.series_by_distance(s, 3)
    assert r3["columns"]["elev_rel_m"] == [0.7, 2.5, 5] and "elev_m" not in r3["columns"]
    assert AI.series_by_distance({"t": [0, 1]}, 2) is None and AI.series_by_distance({}, 2) is None
    assert AI.series_by_distance({"t": [0, 1, 2], "dist_m": [None, None, 5]}, 2) is None          # one usable sample
    back = AI.series_by_distance({"t": [0, 10, 20, 30], "dist_m": [0, 150, 140, 260]}, 2)     # a GPS step back: never negative
    assert back["columns"]["dist_m"] == [100, 200, 260] and all(x is None or x > 0 for x in back["columns"]["pace_s_per_km"])


# ============================================================================= the record, pure
def _rec(**over):
    rec = {"session": {"id": "c_1", "date": "2026-11-23", "slot": "am", "sport": "run", "status": "done", "match": "auto",
                       "shift_days": 0, "frozen": True, "note": "SECRET-NOTE"},
           "planned": {"source": "pushed", "name": "ALEX · VO2 5×1000 m", "type": "vo2", "quality": True,
                       "distance_km": 13, "duration_s_estimate": 3780, "steps": [
                           {"i": 0, "kind": "warmup", "repeat": None, "end": {"by": "distance", "m": 3000},
                            "target": {"by": "none"}, "note": "SECRET-STEP-NOTE"}]},
           "done": {"activity_id": 21345678901, "name": "Secret Title", "type": "running",
                    "start_local": "2026-11-23T06:41:12", "detail": "full", "distance_m": 11000, "duration_s": 3400,
                    "avg_hr": 150, "location": {"level": "none"}, "weather": {"temp_c": 4, "latitude": -61.5},
                    "future_field": "SECRET-FUTURE", "training_effect": {"aerobic": 3, "anaerobic": None}},
           "steps": [{"i": 0, "from": "lap_step", "laps": [0], "distance_m": 3000, "avg_hr": 140, "in_target": None,
                      "note": "SECRET-ROW", "wktStepIndex": 4}],
           "alignment": "steps", "laps": [],
           "differences": {"distance_m": -2000, "duration_s": -380, "avg_s_per_km": None, "extra": 1},
           "series": {"available": ["t", "hr"], "samples": 3400, "interval_s": 1, "href": "/api/activities/21345678901/series"}}
    rec.update(over)
    return rec


@pytest.mark.parametrize("level", [2, 3])
def test_the_record_is_picked_field_by_field(level):
    from datetime import date
    num = AI.Numbering()
    out = AI.record(_rec(), level, AI.When(level, date(2026, 11, 16)), num)
    text = text_of(out)
    for word in ("SECRET", "21345678901", "Secret Title", "latitude", "61.5", "href", "wktStepIndex", "location"):
        assert word not in text, word
    assert out["done"]["id"] == "act_1" and num.resolve("act_1") == 21345678901
    assert out["done"]["training_effect"] == {"aerobic": 3, "anaerobic": None}
    assert out["done"]["weather"] == {"temp_c": 4} and out["differences"] == {"distance_m": -2000, "duration_s": -380,
                                                                              "avg_s_per_km": None}
    assert out["series"] == {"available": ["t", "hr"], "samples": 3400, "interval_s": 1}
    assert out["planned"]["steps"][0] == {"i": 0, "kind": "warmup", "repeat": None, "end": {"by": "distance", "m": 3000},
                                          "target": {"by": "none"}}
    assert ("name" in out["planned"]) == (level == 2) and ("id" in out["session"]) == (level == 2)


def test_effective_level_never_loosens():
    assert [AI.effective_level(s, a) for s, a in ((2, None), (3, None), (2, 2), (2, 3), (3, 2), (3, 3))] == [2, 3, 2, 3, 3, 3]
    for bad in (1, 0, 4, True, "2"):
        with pytest.raises(AI.AiLevelError):
            AI.effective_level(2, bad)


# ============================================================================= the route: errors, no Garmin, AI access
def test_the_list_views_check_their_range(ae, scene):
    for q in ({"from": "2026-11-16"}, {"to": "2026-11-16"}, {}):
        ai(ae, 422, view="activities", **q)
    ai(ae, 422, view="activities", **{"from": "2026-11-20", "to": "2026-11-16"})
    ai(ae, 422, view="activities", **{"from": "soon", "to": "2026-11-16"})
    ai(ae, 422, view="planned_vs_done", **{"from": "2025-01-01", "to": "2026-11-16"})                 # over 53 weeks
    ai(ae, 422, view="nonsense", **{"from": "2026-11-16", "to": "2026-11-17"})
    assert ai(ae, view="activities", **{"from": "2026-12-01", "to": "2026-12-07"})["activities"] == []
    r = ai(ae, **{"from": "2026-12-01", "to": "2026-12-02"})                                          # default view
    assert r["view"] == "planned_vs_done"


def test_nothing_read_yet_is_an_answer_not_an_error(ae):
    r = pvd(ae)
    assert r["extras"] == [] and all(x["done"] is None for x in r["sessions"])
    assert listing(ae)["activities"] == []


def test_the_route_never_calls_garmin(ae, scene):
    before = (dict(FakeGarmin.CALLS), list(FakeGarmin.ACTIVITY_CALLS), list(FakeGarmin.LOGINS))
    all_answers(ae, scene)
    assert (dict(FakeGarmin.CALLS), list(FakeGarmin.ACTIVITY_CALLS), list(FakeGarmin.LOGINS)) == before


def test_a_read_changes_nothing_in_the_plan_and_adds_no_undo(ae, scene):
    tag, changes = ae.etag(), ae.get("/api/changes").json()
    all_answers(ae, scene)
    assert ae.etag() == tag and ae.get("/api/changes").json() == changes


@pytest.mark.parametrize("mode", ["read", "write"])
def test_an_ai_client_never_reads_the_raw_routes(ae, scene, mode):
    """Fix pack 2 (m7): the raw activity routes (titles, Garmin ids, start times), planned vs done, the whole workspace
    and the Garmin routes but the status answer 403 to a request carrying X-Alex-Client, in every mode; the app's own
    windows still read them. (The MCP server never calls them: its allow list is checked in test_qol22_mcp.py.)"""
    structured, free, ride = scene
    assert ae.put("/api/ai-access", {"mode": mode}).status_code == 200
    rng = {"from": "2026-11-16", "to": "2026-11-29"}
    raw = [("/api/activities", rng), (f"/api/activities/{structured}", None), (f"/api/activities/{structured}/record", None),
           (f"/api/activities/{structured}/series", None), ("/api/planned-vs-done", rng),
           (f"/api/calendar/{NEXT}/planned-vs-done", None), ("/api/workspace", None), ("/api/workspace/", None),
           ("/api/garmin/estimates", None), ("/api/garmin/progress", None), ("/api/garmin/library", None),
           ("/api/garmin/library/ids", None), ("/api/garmin/backups", None)]
    for path, q in raw:
        r = ae.get(path, params=q, headers=HEAD)
        assert r.status_code == 403 and r.json()["detail"] == {"ai_access": "refused"}, (path, r.status_code)
        assert str(structured) not in r.text and "Zorblax" not in r.text
    for path, q in raw[:7]:
        assert ae.get(path, params=q).status_code == 200, path                       # the browser still reads them
    assert ae.get("/api/garmin/status", headers=HEAD).status_code == 200
    assert listing(ae)["activities"] and ae.get("/api/calendar", headers=HEAD).status_code == 200


def test_ai_access_off_refuses_read_only_and_write_allow_reading(ae, scene):
    assert ae.put("/api/ai-access", {"mode": "off"}).status_code == 200
    r = ae.get("/api/activities/ai", params={"view": "activities", "from": "2026-11-16", "to": "2026-11-17"}, headers=HEAD)
    assert r.status_code == 403 and "off" in r.json()["error"]
    assert ae.get("/api/activities/ai", params={"view": "activity", "activity": "act_1"}, headers=HEAD).status_code == 403
    for mode in ("read", "write"):
        assert ae.put("/api/ai-access", {"mode": mode}).status_code == 200
        assert listing(ae)["level"] == 2
        assert ai(ae, view="activity", activity="act_3")["activity"]["id"] == "act_3"


def test_level_3_promises_no_more_than_it_gives(ae):
    """Day 0 is the first day the AI asked for, so it can work out the dates: nothing says "anonymous"."""
    import json
    from pathlib import Path
    from alex import ai_activities, mcp_server
    web = Path(ai_activities.__file__).parents[1] / "web" / "i18n"
    en, fr = (json.loads((web / f"{x}.json").read_text(encoding="utf-8")) for x in ("en", "fr"))
    for text in (en["settings.ai.level_3"], fr["settings.ai.level_3"]):
        assert "anonym" not in text
    assert "can work out the dates" in en["settings.ai.level_help"] and "peut retrouver les dates" in fr["settings.ai.level_help"]
    assert "the dates follow from the days asked for" in ai_activities.LEVEL_TEXT[3]
    assert "don't call it anonymous" in mcp_server.INSTRUCTIONS
    assert "3 anonymous" not in json.dumps(ae.get("/openapi.json").json())
