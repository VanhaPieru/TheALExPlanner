"""A past week keeps what it was (planned time, quality count, types, km) for sessions that were pushed, whatever changes
afterwards; the days frozen by an older version of the app are completed once, while the library still builds what was
sent; and a session edited after its push is one version, the one the watch had.

Runs on the tracked fixture workspace and the fake in-memory Garmin (tests/fakes.py). Clock: Oct 22, 2026.
"""
import json

import pytest

import fakes

FakeGarmin = fakes.install()

from alex.store import Store  # noqa: E402

from test_pace_history_garmin import data_with, dry, garmin, push  # noqa: E402,F401  (garmin: the autouse fake)

pytest.importorskip("fastapi")

VO2, GA, WEEK = "2026-11-10", "2026-11-12", "from=2026-11-09&to=2026-11-15"
KEPT = ("time_sec", "quality", "km", "by_type_km")
WORDS = ("summary", "description", "type", "duration_s", "quality", "est_km")


def session(eid, date, workout, km):
    return {"id": eid, "date": date, "sport": "run", "workout": workout, "km": km, "from_plan": None, "overrides": {},
            "removed": [], "added": [], "halfway": None, "note": None, "strength": None, "week": None, "phase": None,
            "garmin": None, "frozen": False, "custom_steps": None, "actual": None}


@pytest.fixture
def genv(make_env, tmp_path):
    folder = tmp_path / "weeks_data"
    data = data_with(())
    data["calendar"] += [session("c_weekvo2", VO2, "wo_vo2", 11), session("c_weekga0", GA, "wo_ga", 8)]
    Store(folder).create(data)
    return make_env(folder=folder, name="weeks")


def week(env):
    (w,) = env.get(f"/api/weeks?{WEEK}").json()
    return {k: w[k] for k in KEPT}


def get(env, eid):
    return next(e for e in env.ws()["calendar"] if e["id"] == eid)


def stored(env, eid):
    """The session as the file has it (nulls left out)."""
    return next(e for e in json.loads(env.file_bytes())["calendar"] if e["id"] == eid)


def edit(env, eid, **fields):
    r = env.put(f"/api/calendar/{eid}", {**get(env, eid), **fields})
    assert r.status_code == 200, r.text


def set_pace(env, **paces):
    p = env.get("/api/profile").json()
    p["run"]["paces"].update(paces)
    r = env.put("/api/profile", p)
    assert r.status_code == 200, r.text


def planned(env, eid):
    recs = env.get("/api/planned-vs-done", params={"from": "2026-11-09", "to": "2026-11-15"}).json()["records"]
    return next(r["planned"] for r in recs if r["session"]["id"] == eid)


def as_the_older_app_left_it(env, *, links=True, days=True):
    """Take out what the app didn't keep for a run before (the file rewritten, then opened again)."""
    data = json.loads(env.file_bytes())
    for e in data["calendar"]:
        for part, on in ((e.get("garmin") or {}).get("pushed_snapshot"), links), (e.get("frozen_snapshot"), days):
            if part and on:
                for k in WORDS:
                    part.pop(k, None)
    (env.folder / "workspace.json").write_text(json.dumps(data), encoding="utf-8")
    env.state.store.reload()
    env.state.created()


# ----------------------------------------------------------------------------- past weeks
def change_pace(env):
    set_pace(env, vo2="4:05", easy="5:30")


def change_prefix(env):
    s = env.get("/api/settings").json()
    r = env.put("/api/settings", {**s, "garmin_prefix": "NEW · "})
    assert r.status_code == 200, r.text


def change_workout(env):
    w = env.get("/api/workouts/wo_vo2").json()
    w = w.get("workout", w)
    r = env.put("/api/workouts/wo_vo2", {**w, "type": "ga", "description": "other"})
    assert r.status_code == 200, r.text


@pytest.mark.parametrize("change", [change_pace, change_prefix, change_workout])
@pytest.mark.parametrize("after_the_day", [True, False])
def test_a_past_week_of_pushed_runs_never_changes(genv, change, after_the_day):
    push(genv)
    before = week(genv)
    assert before["quality"] == 1 and before["time_sec"] > 3600
    if after_the_day:
        genv.clock.set(2026, 11, 16)
        assert week(genv) == before
    change(genv)
    genv.clock.set(2026, 11, 17)
    assert week(genv) == before
    snap = get(genv, "c_weekvo2")["frozen_snapshot"]
    assert snap["type"] == "vo2max" and snap["quality"] is True and snap["summary"]


def test_a_planned_pace_change_that_takes_effect_leaves_it_too(genv):
    push(genv)
    before = week(genv)
    p = genv.get("/api/profile").json()
    p["history"] = [{"from": "2026-11-16", "run": {"paces": {"vo2": "4:00"}}}]
    assert genv.put("/api/profile", p).status_code == 200
    genv.clock.set(2026, 11, 16)
    assert genv.get("/api/profile").json()["run"]["paces"]["vo2"] == "4:00" and week(genv) == before


def test_days_frozen_by_an_older_version_are_completed_before_a_change(genv):
    push(genv)
    before = week(genv)
    genv.clock.set(2026, 11, 16)
    genv.get("/api/lock")
    whole = [get(genv, i) for i in ("c_weekvo2", "c_weekga0")]
    as_the_older_app_left_it(genv)
    assert [get(genv, i) for i in ("c_weekvo2", "c_weekga0")] == whole      # exactly what they would have had
    assert genv.state.store.changes()[-1]["origin"] == "system" and not genv.state.store.can_undo()
    n = len(genv.state.store.changes())
    genv.state.created()
    assert len(genv.state.store.changes()) == n                             # once
    change_pace(genv)
    assert week(genv) == before


def test_in_the_same_pass_as_the_pace_change_that_takes_effect(genv):
    push(genv)
    before = week(genv)
    p = genv.get("/api/profile").json()
    p["history"] = [{"from": "2026-11-17", "run": {"paces": {"vo2": "4:00", "easy": "5:00"}}}]
    assert genv.put("/api/profile", p).status_code == 200
    genv.clock.set(2026, 11, 16)
    genv.get("/api/lock")
    genv.clock.set(2026, 11, 17)                                            # opened on the day of the change
    as_the_older_app_left_it(genv)
    assert genv.get("/api/profile").json()["run"]["paces"]["vo2"] == "4:00" and week(genv) == before


def test_a_day_that_can_t_be_completed_counts_as_the_library_has_it_now(genv):
    """The library builds something else by now: what the day was is lost. Its week counts today's estimate, not 0."""
    push(genv)
    genv.clock.set(2026, 11, 16)
    genv.get("/api/lock")
    change_pace(genv)
    as_the_older_app_left_it(genv)
    assert "type" not in stored(genv, "c_weekvo2")["frozen_snapshot"]
    now = week(genv)
    assert now["quality"] == 1 and now["time_sec"] > 3600 and now["by_type_km"] == {"vo2max": 11, "ga": 8}


def test_completing_them_moves_nothing_on_garmin(genv):
    push(genv)
    links = {e["id"]: {k: v for k, v in e["garmin"].items() if k != "pushed_snapshot"} for e in genv.ws()["calendar"]
             if e["garmin"]}
    hashes = {e["id"]: e["hash"] for e in genv.calendar(resolved="true")}
    as_the_older_app_left_it(genv)
    status = genv.get("/api/garmin/status").json()
    assert status["pending_changes"] == 0 and dry(genv)["nothing_to_do"]
    assert {e["id"]: e["hash"] for e in genv.calendar(resolved="true")} == hashes
    assert {e["id"]: {k: v for k, v in e["garmin"].items() if k != "pushed_snapshot"} for e in genv.ws()["calendar"]
            if e["garmin"]} == links
    snap = get(genv, "c_weekvo2")["garmin"]["pushed_snapshot"]
    assert snap["type"] == "vo2max" and snap["duration_s"] and snap["est_km"] == 11
    set_pace(genv, vo2="4:05")                                              # and a real change is still seen
    assert genv.get("/api/garmin/status").json()["pending_changes"] >= 1


# ----------------------------------------------------------------------------- one version
def test_a_session_edited_after_its_push_freezes_as_the_watch_had_it(genv):
    push(genv)
    sent = get(genv, "c_weekga0")["garmin"]
    edit(genv, "c_weekga0", km=16)
    genv.clock.set(2026, 11, 12, 18)
    now = planned(genv, "c_weekga0")                                       # the day itself, before it freezes
    assert (now["distance_km"], now["name"], now["type"]) == (8, "ALEX · GA · 8 km", "ga")
    assert now["duration_s_estimate"] == round(sent["pushed_snapshot"]["duration_s"])
    genv.clock.set(2026, 11, 13)
    e = get(genv, "c_weekga0")
    snap = e["frozen_snapshot"]
    assert (snap["name"], snap["km"], snap["hash"]) == ("ALEX · GA · 8 km", 8, sent["pushed_hash"])
    assert snap["steps"] == sent["pushed_snapshot"]["steps"] and snap["duration_s"] == sent["pushed_snapshot"]["duration_s"]
    assert snap["est_km"] is None and e["km"] == 16                         # the session itself is as it was edited
    then = planned(genv, "c_weekga0")
    assert then["distance_km"] == 8 and then["duration_s_estimate"] == now["duration_s_estimate"]


def test_a_run_done_as_the_watch_said_is_done(genv):
    from alex import matching as MA
    from alex import model as M
    import datetime as dt
    push(genv)
    edit(genv, "c_weekga0", km=16)
    ws = genv.state.store.workspace()
    e = next(x for x in ws.calendar if x.id == "c_weekga0")
    e.actual = M.Actual(activity_id=3000000009, match="auto", start_time=GA + "T07:00:00", distance_km=8.05, duration_s=2900)
    assert MA.session_status(e, dt.date(2026, 11, 12)) == "done"
    assert MA.planned_km(e) == 16                                           # the plan's own total is the plan's


def test_another_workout_after_the_push(genv):
    push(genv)
    edit(genv, "c_weekvo2", workout="wo_ga", km=6, overrides={}, removed=[], added=[])
    genv.clock.set(2026, 11, 16)
    snap = get(genv, "c_weekvo2")["frozen_snapshot"]
    assert (snap["name"], snap["km"], snap["type"], snap["quality"]) == ("ALEX · VO2 5×1000 m · 11 km", 11, "vo2max", True)


def ride_status(env, eid, date, seconds):
    import datetime as dt
    from alex import matching as MA
    from alex import model as M
    x = next(x for x in env.state.store.workspace().calendar if x.id == eid)
    x.actual = M.Actual(activity_id=3000000009, match="auto", start_time=date + "T07:00:00", duration_s=seconds)
    return MA.session_status(x, dt.date(2026, 11, 15))


def test_a_session_that_changed_sport_after_the_push_is_what_it_became(genv):
    """What was sent for a run says nothing of a ride."""
    push(genv)
    genv.enable("bike")
    types = [t["key"] for t in genv.ws()["types"] if t["sport"] == "bike"]
    r = genv.post("/api/workouts", {"id": "", "name": "Easy ride", "sport": "bike", "type": types[0], "name_pattern": "Easy ride",
                                    "blocks": [{"id": "b1", "kind": "step", "type": "Ride", "ends": "Fill", "share": 1}]})
    assert r.status_code in (200, 201), r.text
    edit(genv, "c_weekga0", workout=r.json()["id"], sport="bike", km=None, duration="1:00")
    genv.clock.set(2026, 11, 12, 18)
    assert planned(genv, "c_weekga0")["source"] == "current"
    assert ride_status(genv, "c_weekga0", GA, 3620) == "done"
    genv.clock.set(2026, 11, 13)
    snap = get(genv, "c_weekga0")["frozen_snapshot"]
    assert snap["name"].startswith("ALEX · Easy ride") and snap["duration_s"] == 3600 and snap["type"] == types[0]
    assert planned(genv, "c_weekga0")["name"] == snap["name"]


def test_a_ride_made_longer_after_the_push_too(genv):
    genv.enable("bike")
    types = [t["key"] for t in genv.ws()["types"] if t["sport"] == "bike"]
    r = genv.post("/api/workouts", {"id": "", "name": "Easy ride", "sport": "bike", "type": types[0],
                                    "name_pattern": "Easy ride {duration}",
                                    "blocks": [{"id": "b1", "kind": "step", "type": "Ride", "ends": "Fill", "share": 1}]})
    assert r.status_code in (200, 201), r.text
    e = {**session("", "2026-11-14", r.json()["id"], None), "sport": "bike", "duration": "1:00"}
    r = genv.post("/api/calendar", e)
    assert r.status_code == 201, r.text
    eid = r.json()["id"]
    push(genv)
    edit(genv, eid, duration="2:00")
    assert ride_status(genv, eid, "2026-11-14", 3620) == "done"
    genv.clock.set(2026, 11, 15)
    snap = get(genv, eid)["frozen_snapshot"]
    assert snap["duration_s"] == 3600 and ride_status(genv, eid, "2026-11-14", 3620) == "done"
    assert planned(genv, eid)["duration_s_estimate"] == 3600


# ----------------------------------------------------------------------------- a past day corrected after Unfreeze
MORNING_AFTER = (2026, 11, 13)


def unfreeze(env, eid):
    r = env.post(f"/api/calendar/{eid}/unfreeze")
    assert r.status_code == 200 and r.json()["frozen"] is False, r.text


def next_day(env, day=14):
    env.clock.set(2026, 11, day)
    env.get("/api/lock")


def frozen_ga(env):
    """The easy run of Nov 12, sent as 8 km, on the morning after."""
    push(env)
    env.clock.set(*MORNING_AFTER)
    e = get(env, "c_weekga0")
    assert e["frozen"] and e["frozen_snapshot"]["km"] == 8
    return e


def without_time(snap):
    return {k: v for k, v in snap.items() if k != "frozen_at"}


def test_a_correction_after_unfreeze_counts_instead_of_what_the_watch_had(genv):
    was = frozen_ga(genv)
    unfreeze(genv, "c_weekga0")
    edit(genv, "c_weekga0", km=5)
    now = planned(genv, "c_weekga0")                                        # before it freezes again
    assert (now["distance_km"], now["name"]) == (5, "ALEX · GA · 5 km")
    next_day(genv)
    e = get(genv, "c_weekga0")
    snap, old = e["frozen_snapshot"], was["frozen_snapshot"]
    assert e["frozen"] and (snap["name"], snap["km"]) == ("ALEX · GA · 5 km", 5)
    assert snap["steps"] != old["steps"] and snap["duration_s"] < old["duration_s"] and snap["summary"] != old["summary"]
    assert planned(genv, "c_weekga0") == now | {"source": "frozen"}
    assert e["garmin"] == was["garmin"]                                     # what Garmin has is what it was
    change_pace(genv)                                                       # and it is as frozen as any other day
    assert get(genv, "c_weekga0")["frozen_snapshot"] == snap


def test_a_corrected_type_and_quality_count_too(genv):
    push(genv)
    genv.clock.set(*MORNING_AFTER)
    assert week(genv)["quality"] == 1
    unfreeze(genv, "c_weekvo2")
    edit(genv, "c_weekvo2", workout="wo_ga", km=6, overrides={}, removed=[], added=[])
    next_day(genv)
    snap = get(genv, "c_weekvo2")["frozen_snapshot"]
    assert (snap["name"], snap["km"], snap["type"], snap["quality"]) == ("ALEX · GA · 6 km", 6, "ga", False)
    now, plan = week(genv), planned(genv, "c_weekvo2")
    assert now["quality"] == 0 and now["km"] == 14 and now["by_type_km"] == {"ga": 14}
    assert (plan["name"], plan["type"], plan["distance_km"]) == ("ALEX · GA · 6 km", "ga", 6)


def test_a_run_done_as_corrected_is_done(genv):
    import datetime as dt
    from alex import matching as MA
    from alex import model as M
    frozen_ga(genv)

    def status():
        e = next(x for x in genv.state.store.workspace().calendar if x.id == "c_weekga0")
        e.actual = M.Actual(activity_id=3000000009, match="auto", start_time=GA + "T07:00:00", distance_km=5.02, duration_s=1800)
        return MA.session_status(e, dt.date(2026, 11, 15))
    assert status() == "short"
    unfreeze(genv, "c_weekga0")
    assert status() == "short"
    edit(genv, "c_weekga0", km=5)
    assert status() == "done"
    next_day(genv)
    assert status() == "done"


def ride_sent(env):
    """A ride of 1:00 on Nov 14, sent."""
    env.enable("bike")
    types = [t["key"] for t in env.ws()["types"] if t["sport"] == "bike"]
    r = env.post("/api/workouts", {"id": "", "name": "Easy ride", "sport": "bike", "type": types[0],
                                   "name_pattern": "Easy ride {duration}",
                                   "blocks": [{"id": "b1", "kind": "step", "type": "Ride", "ends": "Fill", "share": 1}]})
    assert r.status_code in (200, 201), r.text
    r = env.post("/api/calendar", {**session("", "2026-11-14", r.json()["id"], None), "sport": "bike", "duration": "1:00"})
    assert r.status_code == 201, r.text
    push(env)
    return r.json()["id"]


def test_a_ride_corrected_after_unfreeze_counts_its_new_time(genv):
    eid = ride_sent(genv)
    genv.clock.set(2026, 11, 15)
    unfreeze(genv, eid)
    edit(genv, eid, duration="2:00")
    assert ride_status(genv, eid, "2026-11-14", 7200) == "done" and planned(genv, eid)["duration_s_estimate"] == 7200
    next_day(genv, 16)
    assert get(genv, eid)["frozen_snapshot"]["duration_s"] == 7200
    assert ride_status(genv, eid, "2026-11-14", 7200) == "done" and planned(genv, eid)["duration_s_estimate"] == 7200


@pytest.mark.parametrize("edited_before", [False, True])
def test_a_day_unfrozen_and_not_corrected_freezes_as_it_was(genv, edited_before):
    push(genv)
    if edited_before:
        edit(genv, "c_weekga0", km=16)
    genv.clock.set(*MORNING_AFTER)
    genv.get("/api/lock")
    was = get(genv, "c_weekga0")
    assert was["frozen_snapshot"]["km"] == 8
    unfreeze(genv, "c_weekga0")
    edit(genv, "c_weekga0", note="windy", slot="am", start="07:30")         # none of them is what the run was
    edit(genv, "c_weekga0")                                                 # saved as it is
    assert planned(genv, "c_weekga0")["distance_km"] == 8
    next_day(genv)
    e = get(genv, "c_weekga0")
    assert e["frozen"] and e["note"] == "windy" and without_time(e["frozen_snapshot"]) == without_time(was["frozen_snapshot"])
    assert "corrected" not in stored(genv, "c_weekga0")


def test_an_ordinary_day_is_never_a_corrected_one(genv):
    push(genv)
    edit(genv, "c_weekga0", km=16)                                          # before its day: the watch had 8
    genv.clock.set(*MORNING_AFTER)
    genv.get("/api/lock")
    edit(genv, "c_weekga0", note="windy", slot="am", start="07:30")         # on the frozen day
    assert genv.post("/api/undo").status_code == 200 and genv.post("/api/redo").status_code == 200
    next_day(genv)
    assert get(genv, "c_weekga0")["frozen_snapshot"]["km"] == 8 and planned(genv, "c_weekga0")["distance_km"] == 8
    assert not any("corrected" in e for e in json.loads(genv.file_bytes())["calendar"])


def test_an_undone_correction_is_none_and_a_redone_one_is(genv):
    was = frozen_ga(genv)
    unfreeze(genv, "c_weekga0")
    edit(genv, "c_weekga0", km=5)
    assert genv.post("/api/undo").status_code == 200
    assert "corrected" not in stored(genv, "c_weekga0") and planned(genv, "c_weekga0")["distance_km"] == 8
    assert genv.post("/api/redo").status_code == 200
    assert planned(genv, "c_weekga0")["distance_km"] == 5
    assert genv.post("/api/undo").status_code == 200
    next_day(genv)
    assert without_time(get(genv, "c_weekga0")["frozen_snapshot"]) == without_time(was["frozen_snapshot"])


def test_a_correction_undone_after_garmin_was_read_is_none(genv):
    """The read wrote the run on the session in between: the undo doesn't find what the edit left."""
    was = frozen_ga(genv)
    unfreeze(genv, "c_weekga0")
    edit(genv, "c_weekga0", km=5)
    e = stored(genv, "c_weekga0")
    actual = {"activity_id": 3000000009, "match": "auto", "start_time": GA + "T07:00:00", "distance_km": 5.02, "duration_s": 1800}
    genv.state.store.apply_change({"label": "Read", "patches": [{"path": ["calendar", e["id"]], "after": {**e, "actual": actual}}]},
                                  origin="system")
    assert genv.post("/api/undo").status_code == 200
    e = stored(genv, "c_weekga0")
    assert e["km"] == 8 and e["actual"]["activity_id"] == 3000000009 and "corrected" not in e
    assert genv.post("/api/redo").status_code == 200
    assert stored(genv, "c_weekga0")["corrected"] is True
    assert genv.post("/api/undo").status_code == 200
    next_day(genv)
    assert without_time(get(genv, "c_weekga0")["frozen_snapshot"]) == without_time(was["frozen_snapshot"])


def test_a_corrected_day_unfrozen_again_stays_corrected(genv):
    frozen_ga(genv)
    unfreeze(genv, "c_weekga0")
    edit(genv, "c_weekga0", km=5)
    next_day(genv)
    snap = get(genv, "c_weekga0")["frozen_snapshot"]
    unfreeze(genv, "c_weekga0")
    next_day(genv, 15)
    assert without_time(get(genv, "c_weekga0")["frozen_snapshot"]) == without_time(snap)


def test_a_corrected_day_moved_to_another_past_day_keeps_its_correction(genv):
    frozen_ga(genv)
    unfreeze(genv, "c_weekga0")
    edit(genv, "c_weekga0", km=5, date="2026-11-11")                        # in one save: frozen at once
    e = get(genv, "c_weekga0")
    assert e["frozen"] and e["date"] == "2026-11-11" and e["frozen_snapshot"]["km"] == 5
    assert planned(genv, "c_weekga0")["distance_km"] == 5


def test_a_catch_up_move_leaves_an_ordinary_session(genv):
    """Moved to a day ahead, sent again and edited after that: what the watch had, once more."""
    frozen_ga(genv)
    unfreeze(genv, "c_weekga0")
    edit(genv, "c_weekga0", km=5)
    next_day(genv)
    r = genv.post("/api/calendar/c_weekga0/catch-up", {"date": "2026-11-15"})
    assert r.status_code == 200, r.text
    assert "corrected" not in stored(genv, "c_weekga0")
    push(genv)
    edit(genv, "c_weekga0", km=12)
    next_day(genv, 16)
    assert get(genv, "c_weekga0")["frozen_snapshot"]["km"] == 5


def test_only_the_app_says_that_a_day_was_corrected(genv):
    frozen_ga(genv)
    edit(genv, "c_weekga0", note="windy", corrected=True)
    unfreeze(genv, "c_weekga0")
    edit(genv, "c_weekga0", corrected=True)
    assert "corrected" not in stored(genv, "c_weekga0")
    copy = {**get(genv, "c_weekga0"), "id": "", "date": "2026-11-20", "corrected": True}
    r = genv.post("/api/calendar", copy)
    assert r.status_code == 201 and "corrected" not in stored(genv, r.json()["id"])


@pytest.mark.parametrize("wait", [False, True])
def test_a_correction_changes_nothing_on_garmin(genv, wait):
    was = frozen_ga(genv)
    before = genv.get("/api/garmin/status").json()
    unfreeze(genv, "c_weekga0")
    edit(genv, "c_weekga0", km=5)
    if wait:
        next_day(genv)
    assert get(genv, "c_weekga0")["garmin"] == was["garmin"]
    assert genv.get("/api/garmin/status").json()["pending_changes"] == before["pending_changes"] == 0
    d = dry(genv)
    assert d["nothing_to_do"], d["rows"]
    unused = dry(genv, action="prune")                                      # its workout there is still that day's
    assert unused["counts"]["delete"] == 0, unused["rows"]
