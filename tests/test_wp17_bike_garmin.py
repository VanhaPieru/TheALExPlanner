"""WP17 M5 (docs/garmin-format.md#targets): rides on Garmin and back, against the fake Garmin only (no login, no
network).

1 the payload, field by field, against the fixtures; 2 repeats and their order, NESTED; 3 reading back; 4 a push, a new FTP,
what Sync offers; 5 frozen days; 6 done rides."""
import json
from pathlib import Path

import pytest

import fakes
from test_wp17_bike import benv, built, renv, ride_ws, zone_of  # noqa: F401
from test_wp17_strength_garmin import dry, garmin, get, ok, push, run_session, status  # noqa: F401

from alex import model as M
from alex.sports import bike as B
from alex.sports import get_sport

FakeGarmin = fakes.FakeGarmin
FIXTURES = Path(__file__).resolve().parent / "fixtures" / "garmin"
BIKE = get_sport("bike")


def fixture_steps():
    """Every step and repeat of the two cycling fixtures, flat."""
    out = []

    def walk(steps):
        for st in steps:
            out.append(st)
            walk(st.get("workoutSteps") or [])
    for name in ("cycling", "cycling_handbuilt"):
        walk(json.loads((FIXTURES / f"{name}.json").read_text(encoding="utf-8"))["workoutSegments"][0]["workoutSteps"])
    return out


def flat(p):
    out = []

    def walk(steps):
        for st in steps:
            out.append(st)
            walk(st.get("workoutSteps") or [])
    walk(p["workoutSegments"][0]["workoutSteps"])
    return out


def ride(env, wid="wo_bike_sst", date="2026-11-02", **size):
    if wid != "wo_bike_30_30":
        size = size or {"duration": "1:15"}
    return ok(env.post("/api/calendar", {"id": "", "date": date, "sport": "bike", "workout": wid, "overrides": {}, "removed": [],
                                         "added": [], **size}), 201)


def set_ftp(env, ftp, **bike):
    p = ok(env.get("/api/profile"))
    return ok(env.put("/api/profile", {**p, "bike": {**(p.get("bike") or {}), "ftp": ftp, **bike}}))


# ----------------------------------------------------------------------------- 1 the payload
def all_kinds():
    """Rides with every step type, end and target the module can send."""
    ws = ride_ws()
    ws.workouts.append(M.Workout(id="wo_all", name="All", sport="bike", type="bike_test", name_pattern="All", blocks=[
        M.Block(id="b1", kind="step", type="Warm-up", ends="Lap button"),
        M.Block(id="b2", kind="step", type="Interval", ends="Time", time="20:00", target="bike_threshold",
                cadence=M.Cadence(low=80, high=90)),
        M.Block(id="b3", kind="step", type="Interval", ends="Time", time="20:00", target="none", cadence=M.Cadence(low=80, high=90)),
        M.Block(id="b4", kind="step", type="Recovery", ends="Time", time="5:00", target="hr_only", note="Easy"),
        M.Block(id="b5", kind="step", type="Rest", ends="Time", time="1:00", target="none"),
        M.Block(id="b6", kind="step", type="Ride", ends="Distance", km=2.004, target="none"),
        M.Block(id="b7", kind="repeat", reps=2, skip_last=True, blocks=[
            M.Block(id="b8", kind="step", type="Interval", ends="Time", time="1:00", target="bike_vo2max"),
            M.Block(id="b9", kind="step", type="Recovery", ends="Time", time="1:00", target="bike_recovery")]),
        M.Block(id="b10", kind="step", type="Cool-down", ends="Time", time="10:00")]))
    ws.zones.append(M.Zone(key="hr_only", name="HR", sport="bike", hr=M.HrSpec(basis="lthr", high_pct=80)))
    return ws


def test_the_payload_field_by_field():
    _d, p, _s = built(all_kinds(), "wo_all")
    assert set(p) == {"workoutName", "description", "sportType", "estimatedDurationInSecs", "workoutSegments"}
    sport = {"sportTypeId": 2, "sportTypeKey": "cycling", "displayOrder": 2}
    (seg,) = p["workoutSegments"]
    assert p["sportType"] == seg["sportType"] == sport and p["description"].rstrip().endswith("]")
    s = flat(p)
    ends = [(x["stepType"]["stepTypeKey"], x["endCondition"]["conditionTypeKey"], x.get("endConditionValue")) for x in s]
    assert ends == [("warmup", "lap.button", None), ("interval", "time", 1200), ("interval", "time", 1200), ("recovery", "time", 300),
                    ("rest", "time", 60), ("interval", "distance", 2000), ("repeat", "iterations", 2), ("interval", "time", 60),
                    ("recovery", "time", 60), ("cooldown", "time", 600)]
    assert (s[1]["targetValueOne"], s[1]["targetValueTwo"]) == (228, 263)
    assert (s[1]["secondaryTargetType"]["workoutTargetTypeKey"], s[1]["secondaryTargetValueOne"], s[1]["secondaryTargetValueTwo"]) == (
        "cadence", 80, 90)
    assert (s[2]["targetType"]["workoutTargetTypeKey"], s[2]["targetValueOne"], s[2]["targetValueTwo"]) == ("cadence", 80, 90)
    assert "secondaryTargetType" not in s[2] and s[6]["skipLastRestStep"] is True
    assert (s[3]["targetType"]["workoutTargetTypeKey"], s[3]["targetValueTwo"], s[3]["description"]) == ("heart.rate.zone", 128, "Easy")
    assert s[3]["targetValueOne"] == ride_ws().settings.hr_cap_floor_bpm
    assert s[4]["targetType"]["workoutTargetTypeKey"] == "no.target" and "description" not in s[4]
    assert all("zoneNumber" not in x and "targetValueUnit" not in x for x in s)


def test_every_field_we_send_is_one_garmin_writes_the_same_way():
    """Each step type, end and target object is the fixtures' own, key for key; every key of ours is one of theirs."""
    real = fixture_steps()
    known = {k for st in real for k in st}
    objects = {k: [st[k] for st in real if st.get(k)] for k in ("stepType", "endCondition", "targetType", "secondaryTargetType")}
    ours = [st for wid in ("wo_all",) for st in flat(built(all_kinds(), wid)[1])]
    for st in ours:
        assert set(st) <= known, set(st) - known
        for k, seen in objects.items():
            if k in st:
                assert st[k] in seen, (k, st[k])


def test_our_watts_with_a_cadence_are_garmins_own_step():
    """The website's step 7 (95-105 % of FTP with 80-90 rpm) and the phone's step 17 (190-210 W), as we send them."""
    ws = all_kinds()
    zone_of(ws, "bike_threshold").power = M.PowerSpec(76, 84)                               # 190-210 W of 250
    st = flat(built(ws, "wo_all")[1])[1]
    web, phone = (json.loads((FIXTURES / f"{n}.json").read_text(encoding="utf-8"))["workoutSegments"][0]["workoutSteps"][i]
                  for n, i in (("cycling", 6), ("cycling_handbuilt", 16)))
    for k in ("type", "stepType", "endCondition", "endConditionValue", "targetType", "targetValueOne", "targetValueTwo"):
        assert st[k] == phone[k], k
    for k in ("secondaryTargetType", "secondaryTargetValueOne", "secondaryTargetValueTwo"):
        assert st[k] == web[k], k


# ----------------------------------------------------------------------------- 2 repeats
def order(p):
    return [(s["stepOrder"], s.get("childStepId"), s.get("numberOfIterations"), s["endConditionValue"]) for s in flat(p)]


def test_nested_repeats_in_garmins_order():
    _d, p, _s = built(ride_ws(), "wo_bike_over_under", duration="1:30")
    assert order(p) == [(1, None, None, 900), (2, 1, 3, 3), (3, 2, 4, 4), (4, 2, None, 120), (5, 2, None, 60), (6, 1, None, 300),
                        (7, None, None, 840), (8, None, None, 600)]


def test_a_rest_between_sets_needs_no_nesting():
    assert [(c, n) for _o, c, n, _v in order(built(ride_ws(), "wo_bike_30_30")[1]) if n] == [(1, 8), (2, 8), (3, 8)]


def test_the_flat_fallback_writes_the_outer_repeat_out(monkeypatch):
    nested = built(ride_ws(), "wo_bike_over_under", duration="1:30")
    monkeypatch.setattr(B, "NESTED", False)
    day, p, summary = built(ride_ws(), "wo_bike_over_under", duration="1:30")
    assert [(n, v) for _o, _c, n, v in order(p)] == [(None, 900)] + [(4, 4), (None, 120), (None, 60), (None, 300)] * 3 + [
        (None, 840), (None, 600)]
    assert [s["stepOrder"] for s in flat(p)] == list(range(1, 16))
    assert p["estimatedDurationInSecs"] == nested[1]["estimatedDurationInSecs"] and day.name == nested[0].name


def test_the_fallback_keeps_the_last_rest_out(monkeypatch):
    monkeypatch.setattr(B, "NESTED", False)
    ws = ride_ws()
    outer = next(w for w in ws.workouts if w.id == "wo_bike_over_under").blocks[1]
    outer.skip_last = True
    values = [(n, v) for _o, _c, n, v in order(built(ws, "wo_bike_over_under", duration="1:30")[1])]
    assert values.count((None, 300)) == 2 and values.count((4, 4)) == 3
    assert values[-2:] == [(None, 840 + 300), (None, 600)]


# ----------------------------------------------------------------------------- 3 reading back
def plain(steps):
    return [M.to_dict(s) for s in steps]


def test_our_payload_and_garmins_answer_read_the_same():
    _d, p, _s = built(all_kinds(), "wo_all")
    ours = BIKE.normalise_garmin_steps(p)
    assert plain(ours) == plain(BIKE.normalise_garmin_steps(fakes.as_garmin_stores(
        {**p, "workoutSegments": [{**p["workoutSegments"][0], "workoutSteps": [
            {"exerciseName": None, "category": None, **st} for st in p["workoutSegments"][0]["workoutSteps"]]}]})))
    assert (ours[1].secondary.type, ours[1].secondary.low, ours[1].secondary.high) == ("cadence", 80, 90)
    assert BIKE.block_fields_from_norm(ours[1]) == BIKE.block_fields_from_norm(ours[2]) == {"cadence": M.Cadence(low=80, high=90)}
    assert BIKE.block_fields_from_norm(ours[3]) == {}


@pytest.mark.parametrize("name", ["cycling", "cycling_handbuilt"])
def test_a_ride_the_app_did_not_write_is_read(name):
    real = json.loads((FIXTURES / f"{name}.json").read_text(encoding="utf-8"))
    steps = BIKE.normalise_garmin_steps(real)
    assert steps
    for st in steps:                                                       # a % of FTP or a zone number is no range of ours
        t = BIKE.target_from_norm(st)
        assert t is None or t.kind in ("Power", "HR", "Cadence")
    if name == "cycling":
        assert steps[6].target is None or steps[6].target.type != "power"


@pytest.mark.parametrize("ftp, zones", [(250, ["bike_endurance", "bike_sweet_spot"]), (300, ["none", "none"])])
def test_save_as_a_workout_finds_the_zones_and_the_cadence(renv, clock, ftp, zones):
    """From what was sent (its workout has changed since): the zone with the same watts, else no target."""
    s = ok(renv.post("/api/calendar", {"id": "", "date": "2026-10-23", "sport": "bike", "workout": "wo_bike_sst", "duration": "1:15",
                                       "overrides": {"b1": {"cadence": {"low": 85, "high": 95}}}, "removed": [], "added": []}), 201)
    push(renv)
    clock.set(2026, 10, 26)
    w = ok(renv.get("/api/workouts/wo_bike_sst"))
    ok(renv.put("/api/workouts/wo_bike_sst", {**w, "blocks": w["blocks"][:1]}))
    set_ftp(renv, ftp)
    r = renv.post(f"/api/calendar/{s['id']}/save-as-workout", {"name": "SST again", "relink": False})
    assert r.status_code == 201, r.text
    wo = next(w for w in renv.ws()["workouts"] if w["name"] == "SST again")
    assert [wo["blocks"][0]["target"], wo["blocks"][1]["blocks"][0]["target"]] == zones
    assert wo["sport"] == "bike" and wo["blocks"][0]["cadence"] == {"low": 85, "high": 95}


# ----------------------------------------------------------------------------- 4 a push and a new FTP
def test_a_push_then_a_new_ftp_offers_only_the_rides_whose_watts_change(renv):
    a, r = ride(renv), run_session(renv, "2026-11-03")
    free = ok(renv.post("/api/workouts", {"id": "", "name": "Free", "sport": "bike", "type": "bike_endurance", "name_pattern": "Free",
                                         "description": "", "blocks": [{"id": "b1", "kind": "step", "type": "Ride", "ends": "Fill",
                                                                         "target": "none"}]}), 201)
    b = ride(renv, free["id"], "2026-11-04", duration="1:00")
    d, res = push(renv)
    assert d["counts"]["create"] == 3 and res["errors"] == []
    sent = {x["id"]: get(renv, x["id"])["garmin"]["workout_id"] for x in (a, b, r)}
    assert FakeGarmin.W[sent[a["id"]]]["sportType"]["sportTypeKey"] == "cycling"
    assert dry(renv)["nothing_to_do"] and status(renv)["pending_changes"] == 0
    set_ftp(renv, 250, speed_kmh=31)                                         # a speed is only an estimate
    assert status(renv)["pending_changes"] == 0
    set_ftp(renv, 265)
    assert status(renv)["pending_changes"] == 1
    d, res = push(renv)
    assert (d["counts"]["update"], d["counts"]["create"]) == (1, 0) and res["errors"] == []
    assert get(renv, a["id"])["garmin"]["workout_id"] == sent[a["id"]]
    assert json.dumps(FakeGarmin.W[sent[a["id"]]]).count('"targetValueOne": 233.0') == 1              # 88 % of 265
    set_ftp(renv, 265, zone_mode="hr")                                       # by heart rate: another version
    assert status(renv)["pending_changes"] == 1
    d, _res = push(renv)
    assert d["counts"]["update"] == 1
    set_ftp(renv, 280)                                                       # an FTP doesn't touch bpm
    assert status(renv)["pending_changes"] == 0


def test_an_ftp_that_rounds_to_the_same_watts_makes_no_new_version():
    def version(ftp):
        ws = ride_ws(ftp=ftp)
        for z in ws.zones:
            z.power = M.PowerSpec(50.2, 60.2) if z.power else None
        return built(ws, "wo_bike_endurance", duration="1:00")[1]["description"][-9:]
    assert version(250) == version(251) != version(260)


# ----------------------------------------------------------------------------- 5 frozen days
def test_a_past_ride_keeps_the_watts_it_was_sent_with(renv, clock):
    s = ride(renv, date="2026-10-23")
    push(renv)
    clock.set(2026, 10, 26)
    row = next(e for e in ok(renv.get("/api/calendar", params={"resolved": "true"})) if e["id"] == s["id"])
    assert row["frozen"] and "220-235 W" in row["frozen_snapshot"]["summary"]
    set_ftp(renv, 300)
    after = next(e for e in ok(renv.get("/api/calendar", params={"resolved": "true"})) if e["id"] == s["id"])
    assert after["frozen_snapshot"] == row["frozen_snapshot"] and dry(renv)["nothing_to_do"]


# ----------------------------------------------------------------------------- 6 done rides
@pytest.mark.parametrize("key, yes", [
    ("cycling", True), ("road_biking", True), ("mountain_biking", True), ("indoor_cycling", True), ("virtual_ride", True),
    ("cyclocross", True), ("e_bike_fitness", True), ("gravel_cycling", True), ("motorcycling", False), ("running", False),
    ("strength_training", False), (None, False)])
def test_the_activities_that_count_as_a_ride(key, yes):
    assert BIKE.accepts_activity(key) is yes


@pytest.mark.parametrize("size, km, minutes, verdict", [
    ({"duration": "1:15"}, 20, 75, "done"), ({"duration": "1:15"}, 35, 50, "short"), ({"km": 50}, 50, 60, "done"),
    ({"km": 50}, 60, 120, "long")])
def test_a_done_ride_is_linked_and_measured_in_its_own_size(renv, clock, size, km, minutes, verdict):
    s = ride(renv, date="2026-11-02", **size)
    clock.set(2026, 11, 3)
    aid = FakeGarmin.add_ride("2026-11-02", km=km, minutes=minutes)
    moto = FakeGarmin.add_ride("2026-11-02", type="motorcycling", name="Moto")
    assert ok(renv.post("/api/activities/read", {"from": "2026-10-20"}))["linked"] == 1
    a = get(renv, s["id"])["actual"]
    assert (a["activity_id"], a["type"], a["distance_km"], a["duration_s"]) == (aid, "road_biking", km, minutes * 60)
    done = ok(renv.get(f"/api/activities/{aid}/record"))["done"]
    assert (done["avg_power_w"], done["avg_hr"]) == (187, 149)
    (rec,) = ok(renv.get("/api/planned-vs-done", params={"from": "2026-11-02", "to": "2026-11-08"}))["records"]
    row = next(e for e in ok(renv.get("/api/calendar", params={"resolved": "true"})) if e["id"] == s["id"])
    assert rec["session"]["status"] == row["actual_status"] == verdict and moto != aid


def test_a_ride_without_a_power_meter_shows_no_power(renv, clock):
    ride(renv, date="2026-11-02")
    clock.set(2026, 11, 3)
    aid = FakeGarmin.add_ride("2026-11-02", power=None)
    ok(renv.post("/api/activities/read", {"from": "2026-10-20"}))
    assert ok(renv.get(f"/api/activities/{aid}/record"))["done"].get("avg_power_w") is None
