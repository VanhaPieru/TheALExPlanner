"""WP17 M5 (docs/sports/bike.md#data): a new FTP from a date, by the rules of the pace history (QoL-16).

1 before, on and after the day; 2 a date shared with run paces; 3 the impact; 4 limits; 5 Garmin; 6 a fold."""
import json

import pytest

import fakes
from test_wp17_bike import benv, renv, ride_ws, entry  # noqa: F401
from test_wp17_bike_garmin import ride, set_ftp
from test_wp17_strength_garmin import dry, garmin, get, ok, push, run_session, status  # noqa: F401

from alex import model as M
from alex.engine import Engine
from alex.validate import validate

FakeGarmin = fakes.FakeGarmin
DAY = "2026-11-10"
FTP = {"from": DAY, "bike": {"ftp": 265}}


def profile(env, **kw):
    return {**ok(env.get("/api/profile")), **kw}


def put(env, history, code=200):
    return ok(env.put("/api/profile", profile(env, history=history)), code)


def stored(env):
    """The profile as the file has it: no key that is unset."""
    env.ws()                                                              # what a new day changes is saved first
    return json.loads(env.file_bytes())["profile"]


def watts(payload):
    """The interval of the SST."""
    st = payload["workoutSegments"][0]["workoutSteps"][1]["workoutSteps"][0]
    return st["targetType"]["workoutTargetTypeKey"], st["targetValueOne"], st["targetValueTwo"]


# ----------------------------------------------------------------------------- 1 the day
@pytest.mark.parametrize("ftp, before", [(250, ("power.zone", 220, 235)), (None, ("heart.rate.zone", 144, 152))])
def test_before_the_day_the_old_value_holds_and_from_it_the_new_one(ftp, before):
    ws = ride_ws(ftp=ftp)
    ws.profile.history = [M.ProfileChange(from_=DAY, bike=M.ProfileChangeBike(ftp=265), applied=False)]
    e = Engine(ws)
    got = [watts(e.payload(e.resolve_day(entry("wo_bike_sst", date=d, duration="1:15")))[0]) for d in ("2026-11-09", DAY, "2026-11-11")]
    assert got == [before, ("power.zone", 233, 249), ("power.zone", 233, 249)]


def test_the_zones_of_a_date(renv):
    put(renv, [FTP])

    def low(date):
        rows = ok(renv.get("/api/zones", params={"date": date} if date else {}))
        return next(r for r in rows if r["zone"]["key"] == "bike_sweet_spot")["power"]["low"]
    assert (low(None), low("2026-11-09"), low(DAY)) == (220, 220, 233)


def test_the_bikes_own_heart_rates_change_from_a_date_too():
    ws = ride_ws(ftp=None)
    ws.profile.history = [M.ProfileChange(from_=DAY, bike=M.ProfileChangeBike(hr=M.ProfileBikeHr(lthr=150)), applied=False)]
    e = Engine(ws)
    assert [watts(e.payload(e.resolve_day(entry("wo_bike_sst", date=d, duration="1:15")))[0])[1:] for d in ("2026-11-09", DAY)] == [
        (144, 152), (135, 143)]


# ----------------------------------------------------------------------------- 2 a date shared with run paces
BOTH = {"from": DAY, "run": {"paces": {"vo2": "4:10"}}, "bike": {"ftp": 265}}


@pytest.mark.parametrize("left, key", [({"from": DAY, "run": {"paces": {"vo2": "4:10"}}}, "run"), (FTP, "bike")])
def test_one_change_holds_both_sports_and_each_part_goes_alone(renv, left, key):
    put(renv, [BOTH])
    (h,) = stored(renv)["history"]
    assert h["run"]["paces"]["vo2"] == "4:10" and h["bike"] == {"ftp": 265} and "applied" in h
    put(renv, [{**left, "applied": False}])
    (h,) = stored(renv)["history"]
    assert set(h) & {"run", "bike", "hr"} == {key}
    assert ok(renv.post("/api/undo")) is not None and set(stored(renv)["history"][0]) >= {"run", "bike"}
    put(renv, [])
    assert not stored(renv).get("history")


def test_the_change_log_says_which_kind_of_change(renv):
    def last():
        return ok(renv.get("/api/changes"))["changes"][-1]["label"]
    put(renv, [FTP])
    assert last() == f"Add new values from {DAY}"
    put(renv, [])
    assert last() == f"Delete new values from {DAY}"
    put(renv, [{"from": DAY, "run": {"paces": {"vo2": "4:10"}}}])
    assert last() == f"Add pace change from {DAY}"


# ----------------------------------------------------------------------------- 3 the impact
def test_the_impact_counts_the_rides_from_the_day_whose_watts_change(renv):
    ride(renv, date="2026-11-09")
    for d in (DAY, "2026-11-12"):
        ride(renv, date=d)
    run_session(renv, "2026-11-13")
    push(renv)
    ride(renv, date="2026-11-14")
    imp = ok(renv.post("/api/impact", {"kind": "profile", "after": profile(renv, history=[FTP])}))
    assert (imp["future_days"], imp["first_date"], imp["last_date"], imp["on_garmin"]) == (3, DAY, "2026-11-14", 2)
    p = profile(renv, bike={"ftp": 250, "zone_mode": "hr"})
    ok(renv.put("/api/profile", p))
    imp = ok(renv.post("/api/impact", {"kind": "profile", "after": {**p, "history": [FTP]}}))
    assert imp["future_days"] == 0                                              # sent by heart rate


def test_typing_an_ftp_stops_at_a_planned_change_of_it(renv):
    ride(renv, date="2026-11-09")
    ride(renv, date=DAY)
    put(renv, [FTP])
    imp = ok(renv.post("/api/impact", {"kind": "profile", "after": profile(renv, bike={"ftp": 240})}))
    assert (imp["future_days"], imp["last_date"]) == (1, "2026-11-09")


# ----------------------------------------------------------------------------- 4 limits
@pytest.mark.parametrize("history, code", [
    ([{"from": "2026-10-21", "bike": {"ftp": 265}}], "ops.new_values.past"),
    ([FTP, FTP], "ops.new_values.two_on_date"),
    ([{"from": DAY, "bike": {}}], "ops.new_values.empty")])
def test_a_dated_change_is_refused_like_a_pace_change_in_its_own_words(renv, history, code):
    r = renv.put("/api/profile", profile(renv, history=history))
    assert r.status_code == 422 and code in r.text, r.text


def test_the_limits_hold_in_a_dated_change(renv):
    r = renv.put("/api/profile", profile(renv, history=[{"from": DAY, "bike": {"ftp": 700}}]))
    assert r.status_code == 422 and "history.0.bike.ftp" in r.text
    ws = ride_ws()
    ws.profile.history = [M.ProfileChange(from_="2026-11-10", bike=M.ProfileChangeBike(hr=M.ProfileBikeHr(max=150)), applied=False)]
    assert [i.severity for i in validate(ws) if i.where.kind == "profile"] == ["error"]                  # below the LTHR of that day


def test_history_and_the_bike_part_left_out_are_kept(renv):
    put(renv, [FTP])
    old = profile(renv)
    old.pop("history")
    old.pop("bike")
    ok(renv.put("/api/profile", old))
    p = stored(renv)
    assert p["bike"] == {"ftp": 250} and p["history"][0]["bike"] == {"ftp": 265}
    ok(renv.put("/api/profile", {**old, "bike": None}))
    assert stored(renv)["bike"] == {"ftp": 250}
    ok(renv.put("/api/profile", {**old, "bike": {}, "history": []}))
    assert "bike" not in stored(renv)


# ----------------------------------------------------------------------------- 5 Garmin
def test_a_dated_ftp_gives_the_later_rides_a_second_workout(renv):
    a, b, r = ride(renv, date="2026-11-09"), ride(renv, date="2026-11-11"), run_session(renv, "2026-11-12")
    push(renv)
    ids = [get(renv, x["id"])["garmin"]["workout_id"] for x in (a, b, r)]
    assert ids[0] == ids[1]
    put(renv, [FTP])
    assert status(renv)["pending_changes"] == 1
    _d, res = push(renv)
    assert res["errors"] == []
    now = [get(renv, x["id"])["garmin"]["workout_id"] for x in (a, b, r)]
    assert now[0] == ids[0] and now[2] == ids[2] and now[1] != ids[1]
    assert watts(FakeGarmin.W[now[0]])[1:] == (220, 235) and watts(FakeGarmin.W[now[1]])[1:] == (233, 249)
    assert dry(renv)["nothing_to_do"]


# ----------------------------------------------------------------------------- 6 the fold
def test_on_the_day_the_value_becomes_the_profiles_and_past_rides_keep_theirs(renv, clock):
    s = ride(renv, date="2026-11-09")
    put(renv, [BOTH])
    clock.set(2026, 11, 10)
    p = profile(renv)
    assert p["bike"]["ftp"] == 265 and p["run"]["paces"]["vo2"] == "4:10" and p["history"][0]["applied"] is True
    row = next(e for e in ok(renv.get("/api/calendar", params={"resolved": "true"})) if e["id"] == s["id"])
    assert row["frozen"] and "220-235 W" in row["frozen_snapshot"]["summary"]
    set_ftp(renv, 270)
    assert stored(renv)["history"][0]["bike"] == {"ftp": 265}
