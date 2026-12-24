"""WP17 M5, what the bike's screens ask of the API (docs/sports/bike.md#data, #sizes-and-names,
docs/sports/README.md#sizes-and-week-totals, docs/user-guide.md#strength-bike-swim). FTP 250 and LTHR 160 are made up.

1 a ride's steps one per line; 2 a new workout's type; 3 the name of a workout without one; 4 a Fill's time; 5 the step types
without a zone; 6 a workout's own Fill minimum; 7 a power target beside the done ride. A run's answers don't change."""
import datetime as dt

import pytest

from test_wp17_bike import BIKE, benv, built, entry, renv, ride_ws  # noqa: F401
from test_wp17_bike_fixes import ics_event
from test_wp17_bike_garmin import ride, set_ftp
from test_wp17_strength import senv, session  # noqa: F401
from test_wp17_strength_garmin import garmin, get, ok, push, run_session  # noqa: F401

from alex import event_text
from alex import model as M
from alex import planned_done as P
from alex.engine import Engine, EngineError
from alex.freeze import freeze, frozen_view
from alex.sports.run import RunSport

SST = ["Warm-up 10:00 @ 140-188 W", "2 × [Interval 20:00 @ 220-235 W, Recovery 5:00 @ 113-138 W] (none after the last)",
       "Ride 10:00 @ 140-188 W", "Cool-down 10:00 @ 140-188 W"]


def row(env, id_):
    return next(e for e in ok(env.get("/api/calendar", params={"resolved": "true"})) if e["id"] == id_)


def preview(env, workout, **size):
    return ok(env.post("/api/preview/workout", {"workout": workout, **size}))


# ----------------------------------------------------------------------------- 1 the steps, one per line
def test_a_calendar_row_of_a_ride_has_its_time_and_its_steps(renv):
    a = row(renv, ride(renv, "wo_bike_sst", duration="1:15")["id"])
    assert (a["duration_s"], a["lines"]) == (4500, SST)
    b = row(renv, ride(renv, "wo_bike_long", date="2026-11-03", km=100)["id"])
    assert b["duration_s"] == pytest.approx(100 / 28 * 3600, abs=1) and b["lines"] == ["Ride 100 km @ 140-188 W"]
    c = row(renv, ride(renv, "wo_bike_30_30", date="2026-11-04")["id"])                     # no size typed
    assert c["duration_s"] == 59 * 60 and len(c["lines"]) == 7                                 # three sets, their rests


def test_a_calendar_row_of_a_run_has_neither(renv):
    assert not {"duration_s", "lines"} & set(row(renv, run_session(renv, "2026-11-05")["id"]))


def test_the_events_of_a_ride_have_a_step_per_line(renv):
    ride(renv, "wo_bike_sst", duration="1:15")
    event = ics_event(renv, "SST")
    assert "\\n".join(x.replace(",", "\\,") for x in SST) in event and "Steps:" not in event and "CATEGORIES:Cycling" in event
    e = Engine(ride_ws())
    day = e.resolve_day(entry("wo_bike_sst", duration="1:15"))
    e.payload(day)
    assert event_text.event_description(day, layout="google").split("\n\n")[-1] == "\n".join(SST)


@pytest.mark.parametrize("pushed", [False, True])
def test_a_frozen_ride_keeps_its_lines_when_the_ftp_changes(renv, clock, garmin, pushed):
    a = ride(renv, "wo_bike_sst", date="2026-10-28", duration="1:15")
    if pushed:
        push(renv)
    else:
        clock.set(2026, 10, 30)
        ok(renv.get("/api/calendar"))                                                       # a day that passed freezes
    set_ftp(renv, 300)
    clock.set(2026, 11, 2)
    assert get(renv, a["id"])["frozen_snapshot"]["lines"] == SST
    assert row(renv, a["id"])["lines"] == SST and row(renv, a["id"])["duration_s"] == 4500


def test_a_ride_frozen_before_the_lines_were_kept_has_those_of_its_summary():
    ws = ride_ws()
    en = freeze(Engine(ws), entry("wo_bike_sst", date="2026-10-28", duration="1:15"), dt.datetime(2026, 10, 30, 8))
    en.frozen_snapshot.lines = None
    assert BIKE.event_lines(frozen_view(Engine(ws), en)) == SST                              # the workout still builds it
    ws.profile.bike.ftp = 300
    view = frozen_view(Engine(ws), en)
    assert view.day is None and BIKE.event_lines(view) == SST


# ----------------------------------------------------------------------------- 2 a new workout's type
def test_a_new_ride_is_an_endurance_ride(benv):
    got = ok(benv.get("/api/workout-template?sport=bike"))
    assert got["builtin"] and got["template"]["type"] == got["draft"]["type"] == "bike_endurance" and got["left_out"] == []


def test_the_library_s_most_used_type_does_not_change_it(renv):
    assert ok(renv.get("/api/workout-template?sport=bike"))["draft"]["type"] == "bike_endurance"


def test_without_that_type_a_new_ride_takes_the_usual_one(benv):
    left = ok(benv.put("/api/types", [t for t in ok(benv.get("/api/types")) if t["key"] != "bike_endurance"]))
    got = ok(benv.get("/api/workout-template?sport=bike"))
    first = next(t["key"] for t in left if t["sport"] == "bike")
    assert got["draft"]["type"] == first and got["template"]["type"] is None
    assert got["left_out"] == [] and got["issues"] == []                                    # nothing of the rider's is missing


# ----------------------------------------------------------------------------- 3 the name of a workout without one
@pytest.mark.parametrize("pattern, size, name", [
    ("{extras} · {size}", dict(duration="1:00"), "1h"), ("{extras} · {size}", dict(km=40), "40 km"),
    ("Easy{extras} · {size}", dict(duration="1:00"), "Easy · 1h"), ("Easy · {main} · {size}", dict(duration="1:00"), "Easy · 1h")])
def test_a_ride_s_name_leaves_out_what_says_nothing(pattern, size, name):
    ws = ride_ws()
    next(w for w in ws.workouts if w.id == "wo_bike_endurance").name_pattern = pattern
    assert built(ws, "wo_bike_endurance", **size)[0].name == ws.settings.garmin_prefix + name


def test_an_unnamed_new_ride_in_the_preview(renv):
    d = ok(renv.get("/api/workout-template?sport=bike"))["draft"]
    p = ok(renv.post("/api/preview/workout", {"definition": {**d, "id": "", "name": "New", "sport": "bike"}, "duration": "1:00"}))
    assert p["name"] == renv.ws()["settings"]["garmin_prefix"] + "1h" and p["steps"][0]["text"] == "Ride 1h @ 140-188 W"


def test_a_run_s_name_is_its_pattern_as_it_always_was():
    ws = ride_ws()
    ws.workouts.append(M.Workout(id="wo_run", name="New", sport="run", type="", name_pattern="{extras} · {dist}", blocks=[
        M.Block(id="b1", kind="step", type="Run", ends="Fill", share=1, target="none")]))
    day = Engine(ws).resolve_day(M.CalendarEntry(id="c_1", date="2026-11-02", sport="run", workout="wo_run", km=10))
    assert day.name == ws.settings.garmin_prefix + " · 10 km"
    for text in ("", "Easy ·  · 10 km", " Easy "):
        assert RunSport().joined_name(text) == text


# ----------------------------------------------------------------------------- 4 a Fill's time
def test_the_day_preview_gives_each_block_its_time(renv):
    p = preview(renv, "wo_bike_sst", duration="1:15")
    assert [b["sec"] for b in p["blocks"]] == [600, 2700, 600, 600] and sum(b["sec"] for b in p["blocks"]) == 4500
    (fill,) = p["fills"]
    assert (fill["block_id"], fill["sec"]) == (p["blocks"][2]["block"]["id"], 600)
    assert p["steps"][2]["sec"] == 600 and p["est_duration_sec"] == 4500


def test_the_blocks_of_a_ride_in_km_or_without_a_size_have_their_time_too(renv):
    p = preview(renv, "wo_bike_long", km=100)
    assert p["blocks"][0]["sec"] == pytest.approx(100 / 28 * 3600) == p["fills"][0]["sec"] and p["blocks"][0]["km"] == 100
    assert [b["sec"] for b in preview(renv, "wo_bike_30_30")["blocks"]] == [900, 34 * 60, 600]


def test_a_repeat_s_time_counts_its_rounds_and_its_steps_say_their_own(renv):
    blocks = [{"id": "b1", "kind": "repeat", "reps": 3, "skip_last": True, "blocks": [
        {"id": "b2", "kind": "step", "type": "Interval", "ends": "Time", "time": "4:00"},
        {"id": "b3", "kind": "step", "type": "Recovery", "ends": "Time", "time": "2:00"}]},
        {"id": "b4", "kind": "step", "type": "Ride", "ends": "Fill", "share": 1}]
    p = ok(renv.post("/api/preview/workout", {"workout": "wo_bike_sst", "duration": "1:00", "local_blocks": blocks}))
    assert [b["sec"] for b in p["blocks"]] == [960, 240, 120, 3600 - 960]


def test_a_removed_block_has_no_time(renv):
    w = ok(renv.get("/api/workouts/wo_bike_sst"))
    gone = w.get("workout", w)["blocks"][1]["id"]
    p = ok(renv.post("/api/preview/workout", {"workout": "wo_bike_sst", "duration": "1:15", "removed": [gone]}))
    row_ = next(b for b in p["blocks"] if b["origin"] == "removed")
    assert row_["km"] is None and "sec" not in row_


def test_blocks_of_a_run_or_of_a_strength_session_say_no_time(renv, senv):
    r = run_session(renv, "2026-11-05")
    p = preview(renv, r["workout"], km=r["km"])
    assert p["blocks"] and all("sec" not in b for b in p["blocks"])
    assert all("sec" not in b for b in preview(senv, senv.wid["Strength A"], duration="0:50")["blocks"])


# ----------------------------------------------------------------------------- 5 the step types without a zone
def test_the_step_types_without_a_zone_are_in_the_vocabulary(benv):
    sports = {s["sport"]: s for s in ok(benv.get("/api/sports"))["sports"]}
    assert sports["bike"]["steps_without_zone"] == ["Rest"] == ok(benv.get("/api/sports/bike"))["steps_without_zone"]
    assert "steps_without_zone" not in sports["run"] and "steps_without_zone" not in sports["strength"]


# ----------------------------------------------------------------------------- 6 a workout's own Fill minimum
def test_a_workout_s_fill_minimum_counts_for_a_ride_in_km_only():
    ws = ride_ws()
    next(w for w in ws.workouts if w.id == "wo_bike_sst").fill_min_km = 30
    assert built(ws, "wo_bike_sst", duration="1:15")[1]["estimatedDurationInSecs"] == 4500      # 10:00 of Fill is enough
    with pytest.raises(EngineError, match="minimum 30"):
        built(ws, "wo_bike_sst", km=40)


# ----------------------------------------------------------------------------- 7 a power target beside the done ride
def test_a_power_target_is_told_in_watts_and_not_judged():
    ws = ride_ws()
    rec = P.planned_vs_done(ws, entry("wo_bike_sst", duration="1:15"), dt.date(2026, 11, 2))
    targets = [s["target"] for s in rec["planned"]["steps"]]
    assert targets[1] == {"by": "power", "low_w": 220, "high_w": 235} and targets[2] == {"by": "power", "low_w": 113, "high_w": 138}
    assert P.in_target(targets[1], {"avg_s_per_km": 120, "avg_hr": 150, "avg_power_w": 228}) == {
        "in_target": None, "off_by_s_per_km": None, "off_by_bpm": None}
    ws.profile.bike.ftp = None                                                              # no FTP: bpm, as it is sent
    rec = P.planned_vs_done(ws, entry("wo_bike_sst", duration="1:15"), dt.date(2026, 11, 2))
    assert rec["planned"]["steps"][1]["target"] == {"by": "hr", "low_bpm": 144, "high_bpm": 152}


def test_half_a_power_target_and_a_cadence_alone_are_none():
    assert P._target(M.NormTarget(type="power", low=220, high=None)) == {"by": "none"}
    assert P._target(M.NormTarget(type="cadence", low=90, high=100)) == {"by": "none"}
