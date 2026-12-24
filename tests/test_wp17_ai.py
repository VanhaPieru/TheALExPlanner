"""WP17 M2c (docs/exchange/README.md#strength-sessions-sport-strength): strength in the AI access.

1 the batch: *My exercises*, strength workouts with lines and rounds, sessions and plan days, what the preview reports;
2 the Garmin pair comes from the cached list or not at all; 3 what an AI still can't do; 4 the read tools and
``find_exercise``. A real app on a free port with the made-up catalogue of ``test_wp17_strength``; no test reads
Garmin."""
import copy
import json

import pytest

pytest.importorskip("fastapi")
pytest.importorskip("uvicorn")
pytest.importorskip("mcp")

from test_qol22_activities import (ae, ai, assert_clean, listing, ok, pvd, read, scene, set_level,  # noqa: E402,F401
                                  text_of)
from test_qol22_mcp import LiveApp, TODAY  # noqa: E402
from test_wp18a_pull import FakeGarmin, garmin, garmin_tools, make_pull_env  # noqa: E402,F401
from test_wp17_strength import FakeSite  # noqa: E402

AI = {"X-Alex-Client": "mcp; tests"}
DAY = "2026-11-03"


def enable_strength(app):
    profile = app.http("GET", "/api/profile").json()
    r = app.http("PUT", "/api/profile", {**profile, "sports": ["run", "strength"]})
    assert r.status_code == 200, r.text


@pytest.fixture
def app(tmp_path):
    a = LiveApp(tmp_path)
    a.site = a.state.exercise_fetch = FakeSite()
    yield a
    a.stop()


@pytest.fixture
def planner(app):
    from alex.mcp_server import Planner
    return Planner(app.url, client="tests", today=lambda: TODAY)


@pytest.fixture
def strength(app):
    """Run and strength ticked by the user, and Garmin's (made-up) list read by the app."""
    enable_strength(app)
    r = app.http("POST", "/api/exercise-catalogue/read", {})
    assert r.status_code == 200, r.text
    return app


def phase(ref="$a", **kw):
    """A strength workout as an AI writes it: names, not ids, and no block ids."""
    return {"op": "save_workout", "ref": ref, "workout": {
        "name": "Strength A", "type": "strength", "blocks": [
            {"exercise": "Step-up", "sets": 3, "length": 8, "unit": "reps", "per_side": True},
            {"exercise": "Dead bug", "sets": 2, "length": 10, "unit": "reps"},
            {"kind": "repeat", "reps": 3, "blocks": [
                {"exercise": "Side plank", "length": 30, "unit": "s"},
                {"exercise": "Dead bug", "length": 5, "unit": "reps"},
                {"kind": "step", "type": "Rest", "ends": "Time", "time": "1:00"}]}], **kw}}


def apply(planner, ops, label="Strength"):
    pv = planner.preview_changes(label, ops)
    assert pv["can_apply"], pv["refused"]
    return pv, planner.apply_changes(pv["preview_id"])


def exercises(app):
    return {x["name"]: x for x in app.http("GET", "/api/exercises").json()}


# ----------------------------------------------------------------------------- 1 the batch
def test_a_workout_by_names_adds_the_exercises_and_the_preview_says_so(strength, planner):
    pv = planner.preview_changes("Rebuild phase A", [phase(), {"op": "add_session", "date": DAY, "workout": "$a",
                                                             "duration": "0:25"}])
    assert pv["can_apply"], pv["refused"]
    assert exercises(strength) == {}                                            # a preview writes nothing
    report = pv["summary"]["exercises"]
    garmin = {x["name"]: x["garmin"] for x in report["new"]}
    assert garmin == {"Step-up": {"category": "SQUAT", "key": "STEP_UP"}, "Dead bug": None,
                      "Side plank": {"category": "PLANK", "key": "SIDE_PLANK"}}
    assert [x["name"] for x in report["no_garmin_exercise"]] == ["Dead bug"]
    lines = report["workouts"][0]["lines"]
    assert lines[0].startswith("Step-up 3×8/side") and lines[2] == "3 rounds:"
    row = next(r for r in pv["diff"] if r["kind"] == "calendar")["session"]
    assert row["duration_after"] == "0:25" and row["km_after"] is None and row["lines_after"] == lines
    assert [w["km_before"] for w in pv["summary"]["km_by_week"]] == [w["km_after"] for w in pv["summary"]["km_by_week"]]

    planner.apply_changes(pv["preview_id"])
    mine = exercises(strength)
    assert set(mine) == {"Step-up", "Dead bug", "Side plank"} and mine["Dead bug"]["garmin"] is None
    wo = next(w for w in strength.http("GET", "/api/workouts").json() if w["name"] == "Strength A")
    assert wo["sport"] == "strength" and len({b["id"] for b in wo["blocks"]}) == 3
    assert wo["blocks"][0]["exercise"] == mine["Step-up"]["id"]
    # one change: one undo takes the exercises, the workout and the session
    planner.undo_last_ai_change()
    assert exercises(strength) == {}


def test_names_and_ids_reuse_an_exercise_and_a_day_changes_its_lines(strength, planner):
    apply(planner, [phase(), {"op": "add_session", "date": DAY, "workout": "$a", "ref": "$s"}])
    wo = next(w for w in strength.http("GET", "/api/workouts").json() if w["name"] == "Strength A")
    step_up, dead_bug = wo["blocks"][0], wo["blocks"][1]
    entry = next(e for e in strength.http("GET", "/api/calendar").json() if e["sport"] == "strength")
    before = len(exercises(strength))
    pv, _ = apply(planner, [{"op": "edit_session", "id": entry["id"], "fields": {
        "duration": "0:40", "overrides": {step_up["id"]: {"sets": 4, "load": "20 kg"}},
        "added": [{"after": dead_bug["id"], "block": {"exercise": "dead BUG", "length": 12, "unit": "reps"}}]}}])
    assert "new" not in pv["summary"]["exercises"] and len(exercises(strength)) == before
    day = planner.get_calendar(DAY, DAY)["sessions"]
    day = next(x for x in day if x["sport"] == "strength")
    assert day["duration"] == "0:40" and "km" not in day
    assert any("4×8/side · 20 kg" in line for line in day["lines"])
    pv, _ = apply(planner, [{"op": "delete_session", "id": entry["id"]},
                            {"op": "delete_workout", "id": wo["id"]}])
    assert not [w for w in strength.http("GET", "/api/workouts").json() if w["sport"] == "strength"]


def test_save_exercise_and_a_workout_updated(strength, planner):
    pv, _ = apply(planner, [{"op": "save_exercise", "exercise": {"name": "Small hops", "cue": "stay low"}},
                            {"op": "save_exercise", "exercise": {"name": "Step-up"}, "ref": "$up"},
                            {"op": "save_workout", "workout": {"name": "B", "type": "strength", "blocks": [
                                {"exercise": "$up", "sets": 2, "length": 10, "unit": "reps"}]}}])
    mine = exercises(strength)
    assert mine["Step-up"]["garmin"] == {"category": "SQUAT", "key": "STEP_UP"}          # the very name is in the list
    assert mine["Small hops"]["garmin"] is None and mine["Step-up"]["used_in_workouts"] == 1
    apply(planner, [{"op": "save_exercise", "exercise": {"id": mine["Small hops"]["id"], "per_side": True,
                                                         "garmin": {"category": "PLYO", "key": "MADE_UP_JUMP"}}}])
    hops = exercises(strength)["Small hops"]
    assert hops["per_side"] is True and hops["cue"] == "stay low" and hops["garmin"]["key"] == "MADE_UP_JUMP"
    apply(planner, [{"op": "save_exercise", "exercise": {"id": hops["id"], "garmin": None}}])
    assert exercises(strength)["Small hops"]["garmin"] is None
    wo = next(w for w in strength.http("GET", "/api/workouts").json() if w["name"] == "B")
    apply(planner, [{"op": "save_workout", "workout": {**wo, "duration": "0:30"}}])
    assert strength.http("GET", f"/api/workouts/{wo['id']}").json()["duration"] == "0:30"


def test_a_plan_day_takes_the_workouts_sport(strength, planner):
    apply(planner, [phase(), {"op": "save_plan", "plan": {"name": "Mixed", "sport": "run", "weeks": 1, "days": [
        {"week": 1, "weekday": "Tue", "workout": "wo_ga", "km": 8},
        {"week": 1, "weekday": "Tue", "workout": "$a", "duration": "0:30"}]}}])
    plan = next(p for p in planner.list_plans()["plans"] if p["name"] == "Mixed")
    days = planner.get_plan(plan["id"])["plan"]["days"]
    assert days[1]["sport"] == "strength" and days[1]["lines"][0].startswith("Step-up")
    assert "lines" not in days[0]


def test_a_refused_operation_leaves_no_exercise_behind(strength, planner):
    pv = planner.preview_changes("x", [{"op": "add_session", "date": DAY, "workout": "wo_nope",
                                        "added": [{"after": None, "block": {"exercise": "Ghost"}}]},
                                       {"op": "save_exercise", "exercise": {"name": "Bridge"}}], strict=False)
    assert [r["index"] for r in pv["refused"]] == [0]
    planner.apply_changes(pv["preview_id"])
    assert set(exercises(strength)) == {"Bridge"}


# ----------------------------------------------------------------------------- 2 the Garmin pair
def test_a_pair_that_is_not_in_the_cached_list_is_never_written(strength, planner):
    pv = planner.preview_changes("x", [{"op": "save_exercise", "exercise": {
        "name": "Invented", "garmin": {"category": "SQUAT", "key": "NOT_A_KEY"}}}])
    assert not pv["can_apply"] and "find_exercise" in pv["refused"][0]["error"]


def test_a_share_files_unknown_pair_is_dropped(strength, planner):
    apply(planner, [phase()])
    ids = [w["id"] for w in strength.http("GET", "/api/workouts").json() if w["sport"] == "strength"]
    share = strength.http("POST", "/api/exchange/export", {"workouts": ids}).json()
    wo = ids[0]
    apply(planner, [{"op": "delete_workout", "id": wo}])
    for x in list(exercises(strength).values()):
        assert strength.http("DELETE", f"/api/exercises/{x['id']}").status_code == 200
    for x in share["exercises"]:
        if x["name"] == "Step-up":
            x["garmin"] = {"category": "SQUAT", "key": "NOT_A_KEY"}
    pv, _ = apply(planner, [{"op": "import_share", "file": share}])
    mine = exercises(strength)
    assert mine["Step-up"]["garmin"] is None and mine["Side plank"]["garmin"]["key"] == "SIDE_PLANK"
    assert "Step-up" in [x["name"] for x in pv["summary"]["exercises"]["no_garmin_exercise"]]


# ----------------------------------------------------------------------------- 3 what an AI still can't do
def test_without_the_sport_ticked_nothing_strength_is_written(app, planner):
    for ops in ([phase()], [{"op": "save_exercise", "exercise": {"name": "Bridge"}}]):
        pv = planner.preview_changes("x", ops)
        assert not pv["can_apply"] and "Profile > Sports" in pv["refused"][0]["error"]
    assert app.http("GET", "/api/exercises").json() == [] and "my_exercises" not in planner.list_workouts()
    weeks = planner.get_weeks("2026-11-02", "2026-11-08")
    assert "sports" not in weeks["weeks"][0] and "sports" not in planner.get_overview()


def test_an_import_that_needs_the_sport_is_refused(strength, planner):
    apply(planner, [phase()])
    ids = [w["id"] for w in strength.http("GET", "/api/workouts").json() if w["sport"] == "strength"]
    share = strength.http("POST", "/api/exchange/export", {"workouts": ids}).json()
    apply(planner, [{"op": "delete_workout", "id": ids[0]}])
    for x in exercises(strength).values():
        strength.http("DELETE", f"/api/exercises/{x['id']}")
    profile = strength.http("GET", "/api/profile").json()
    assert strength.http("PUT", "/api/profile", {**profile, "sports": ["run"]}).status_code == 200
    assert "Profile > Sports" in planner.check_share_file(share)["note"]
    pv = planner.preview_changes("x", [{"op": "import_share", "file": share}])
    assert not pv["can_apply"] and "Profile > Sports" in pv["refused"][0]["error"]


@pytest.mark.parametrize("method, path", [("PUT", "/api/profile"), ("PUT", "/api/settings"), ("POST", "/api/exercises"),
                                          ("POST", "/api/exercise-catalogue/read"), ("POST", "/api/exercises/paste")])
def test_the_api_refuses_an_ai_write_and_says_where_to_do_it(app, method, path):
    r = app.http(method, path, {}, headers=AI)
    assert r.status_code == 403 and "changed in the app" in r.json()["error"]


def test_no_operation_changes_the_profile(strength, planner):
    pv = planner.preview_changes("x", [{"op": "enable_sport", "sport": "strength"}])
    assert not pv["can_apply"] and "in the app" in pv["refused"][0]["error"]


# ----------------------------------------------------------------------------- 4 the read tools
def test_find_exercise_reads_the_cached_list_only(strength, planner):
    apply(planner, [{"op": "save_exercise", "exercise": {"name": "Step-up"}}])
    read = len(strength.site.calls)
    out = planner.find_exercise("Step-up")
    assert out["yours"]["name"] == "Step-up" and out["list_read"] is True
    assert out["exact"]["garmin"] == {"category": "SQUAT", "key": "STEP_UP"} and out["exact"]["equipment"] == ["BOX"]
    assert out["candidates"][0] == out["exact"]
    assert planner.find_exercise("split squat")["yours"] is None
    assert [x["name"] for x in planner.find_exercise()["my_exercises"]] == ["Step-up"]
    assert len(strength.site.calls) == read


def test_find_exercise_without_a_copy_of_the_list_reads_nothing(app, planner):
    enable_strength(app)
    out = planner.find_exercise("Step-up")
    assert out["list_read"] is False and out["exact"] is None and "note" in out and app.site.calls == []
    apply(planner, [{"op": "save_exercise", "exercise": {"name": "Step-up"}}])
    assert exercises(app)["Step-up"]["garmin"] is None and app.site.calls == []


def test_workouts_weeks_and_preview(strength, planner):
    apply(planner, [phase(duration="0:30"), {"op": "add_session", "date": DAY, "workout": "$a"},
                    {"op": "add_session", "date": DAY, "text": "Strength A 0:45"}])
    listed = planner.list_workouts()
    row = next(w for w in listed["workouts"] if w["sport"] == "strength")
    assert row["duration"] == "0:30" and row["lines"][0].startswith("Step-up") and row["estimate_sec"] > 0
    assert all("lines" not in w for w in listed["workouts"] if w["sport"] == "run")
    assert [x["garmin"] is None for x in listed["my_exercises"]] == [True, False, False]        # by name
    got = planner.get_workout(row["id"])
    assert got["preview_at_km"] is None and got["preview"]["lines"] == row["lines"]
    assert planner.preview_workout(workout=row["id"], duration="0:20")["preview"]["est_duration_sec"] == 1200
    with pytest.raises(Exception, match="Total km doesn't apply to Strength"):
        planner.preview_workout(5, workout=row["id"])
    week = planner.get_weeks("2026-11-02", "2026-11-08")["weeks"][0]
    rows = {s["sport"]: s for s in week["sports"]}
    assert rows["strength"]["workouts"] == 2 and rows["strength"]["time_sec"] == 30 * 60 + 45 * 60
    assert set(rows["strength"]) <= {"sport", "workouts", "quality", "km", "time_sec", "total"}
    assert "done" not in json.dumps(week)
    assert planner.get_overview()["sports"] == ["run", "strength"]
    assert planner.where_used("exercise", listed["my_exercises"][0]["id"])["where_used"]


def test_the_tool_is_listed_and_read_only():
    from alex.mcp_server import INSTRUCTIONS, OPS_HELP, TOOLS
    assert "find_exercise" in TOOLS and "find_exercise" in INSTRUCTIONS and "save_exercise" in OPS_HELP


# ----------------------------------------------------------------------------- 5 Claude's push and done activities
def test_a_push_preview_says_why_a_session_is_left_out_and_runs_that_list(make_env, tmp_path, garmin):
    env = make_pull_env(make_env, tmp_path)
    env.put("/api/ai-access", {"push": True})
    env.enable("strength")
    x = env.post("/api/exercises", {"name": "Zorblax hold"}).json()
    r = env.post("/api/workouts", {"id": "", "name": "Strength A", "sport": "strength", "type": "strength",
                                   "name_pattern": "", "description": "", "fill_min_km": None, "halfway": False,
                                   "blocks": [{"id": "b1", "kind": "exercise", "exercise": x["id"], "sets": 2,
                                               "length": 10, "unit": "reps"}]})
    assert r.status_code == 201, r.text
    r = env.post("/api/calendar", {"id": "", "date": "2026-10-26", "sport": "strength", "workout": r.json()["id"],
                                   "overrides": {}, "removed": [], "added": []})
    assert r.status_code == 201, r.text
    FakeGarmin.CALLS.clear()
    p = env.client.post("/api/ai-push/preview", json={}, headers=AI).json()
    (row,) = [c for c in p["changes"] if c["op"] == "left_out"]
    assert row["code"] == "strength.no_garmin_exercise" and "Zorblax hold" in row["message"] and row["date"] == "2026-10-26"
    assert set(row) == {"op", "name", "date", "reason", "message", "code"}
    assert p["nothing_to_do"] and not p["can_push"] and "left_out" not in p["counts"]         # not a change
    assert all("message" not in c for c in p["changes"] if c["op"] != "left_out")
    assert env.client.post("/api/ai-push/run", json={"push_id": p["push_id"]}, headers=AI).status_code == 409
    # with a run moved as well, the push runs, without the left-out session
    e = env.get("/api/calendar/c_ga0001").json()
    ok(env.client.put("/api/calendar/c_ga0001", json={**e, "date": "2026-10-25"}, headers={"If-Match": env.etag()}))
    p = env.client.post("/api/ai-push/preview", json={}, headers=AI).json()
    assert p["can_push"] and sorted(c["op"] for c in p["changes"]) == ["left_out", "schedule", "unschedule"]
    done = env.client.post("/api/ai-push/run", json={"push_id": p["push_id"]}, headers=AI).json()
    assert done["complete"] and done["done"] == {"created": 0, "updated": 0, "scheduled": 1, "unscheduled": 1,
                                                 "deleted": 0}
    assert not [w for w in FakeGarmin.W.values() if "Strength" in w["workoutName"]]


@pytest.mark.parametrize("level", [2, 3])
def test_a_done_strength_activity_gives_sets_and_reps_and_nothing_else(ae, scene, level):
    aid = FakeGarmin.add_strength_activity("2026-11-24", name="Zorblax Strength with Bob")
    ok(read(ae))
    profile = ae.get("/api/profile").json()
    ok(ae.put("/api/profile", {**profile, "sports": ["run", "strength"]}, headers={"If-Match": ae.etag()}))
    set_level(ae, level)
    listed = listing(ae)
    row = next(a for a in listed["activities"] if a["type"] == "strength_training")
    assert row["sets"] == 14 and row["reps"] == 132
    one = ai(ae, view="activity", activity=row["id"], series=True)
    assert one["activity"]["sets"] == 14 and one["activity"]["reps"] == 132
    plan = pvd(ae)
    assert any(x.get("sets") == 14 and x.get("reps") == 132 for x in plan["extras"])
    text = text_of([listed, one, plan])
    assert_clean(text, (*scene, aid))
    for word in ("SQUAT", "summarizedExerciseSets", "category", "volume", "total_sets", "totalSets"):
        assert word not in text, word
    if level == 3:
        assert "2026-11" not in text and "17:30" not in text
