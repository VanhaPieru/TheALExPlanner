"""WP17 M2b (strength screens), the API the screens added: ``new_exercises`` with a workout (one undoable change),
the previews that see them, ``duration`` / ``rest`` on a *New workout* template, and Garmin's names on *My exercises*.
The sample catalogue is made up (``tests/test_wp17_strength.py``)."""
import pytest

from alex import model as M
from alex import ops
from test_wp17_strength import FakeSite, strength_env

NEW = [{"id": "new:1", "name": "Box step", "garmin": {"category": "SQUAT", "key": "STEP_UP"}, "per_side": True},
       {"id": "new:2", "name": "Wall sit"}]


def line(bid, exercise, **kw):
    return {"id": bid, "kind": "exercise", "exercise": exercise, "length": 10, "unit": "reps", **kw}


def workout(**kw):
    return {"name": "Strength X", "sport": "strength", "type": "strength", "name_pattern": "",
            "blocks": [line("b1", "new:1", sets=3),
                       {"id": "b2", "kind": "repeat", "reps": 2, "blocks": [line("b3", "new:2"), line("b4", "new:1")]}], **kw}


@pytest.fixture
def env(make_env):
    return strength_env(make_env)


def names(env):
    return sorted(x["name"] for x in env.get("/api/exercises").json())


def test_new_exercises_are_saved_with_the_workout_in_one_undoable_change(env):
    before = names(env)
    r = env.post("/api/workouts", workout(new_exercises=NEW))
    assert r.status_code == 201, r.text
    saved = r.json()
    assert "new_exercises" not in saved
    assert names(env) == sorted(before + ["Box step", "Wall sit"])
    assert saved["blocks"][0]["exercise"] == "box_step"
    assert [b["exercise"] for b in saved["blocks"][1]["blocks"]] == ["wall_sit", "box_step"]
    assert "new_exercises" not in env.file_bytes().decode("utf-8")
    env.post("/api/undo")                                       # one step takes the workout and both exercises back
    assert names(env) == before
    assert not [w for w in env.get("/api/workouts").json() if w["name"] == "Strength X"]


def test_an_edit_can_bring_exercises_too(env):
    first = env.post("/api/workouts", workout(new_exercises=NEW)).json()
    blocks = first["blocks"] + [line("b9", "new:x")]
    r = env.put("/api/workouts/" + first["id"],
                {**first, "blocks": blocks, "new_exercises": [{"id": "new:x", "name": "Calf raise"}]})
    assert r.status_code == 200, r.text
    assert r.json()["blocks"][-1]["exercise"] == "calf_raise"
    env.post("/api/undo")
    assert "Calf raise" not in names(env) and "Box step" in names(env)


def test_a_taken_name_or_a_real_looking_id_saves_nothing(env):
    env.post("/api/exercises", {"name": "Wall sit", "sport": "strength"})
    before = env.file_bytes()
    assert env.post("/api/workouts", workout(new_exercises=NEW)).status_code == 409
    r = env.post("/api/workouts", workout(new_exercises=[{"id": "box_step", "name": "Box step"}]))
    assert r.status_code == 422, r.text
    assert env.file_bytes() == before


def test_previews_checks_and_impact_see_the_new_exercises(env):
    body = workout(new_exercises=NEW)
    r = env.post("/api/preview/workout/check", {**body, "id": "wo_draft"})
    assert r.json()["errors"] == 0, r.text
    r = env.post("/api/preview/workout", {"definition": {k: v for k, v in body.items() if k != "new_exercises"},
                                          "new_exercises": NEW})
    assert r.status_code == 200, r.text
    assert "Box step 3×10/side" in r.json()["summary"] and not [i for i in r.json()["issues"] if i["severity"] == "error"]
    saved = env.post("/api/workouts", body).json()
    after = {**saved, "blocks": saved["blocks"] + [line("b9", "new:1")],
             "new_exercises": [{"id": "new:1", "name": "Calf raise"}]}
    r = env.post("/api/impact", {"kind": "workout", "id": saved["id"], "after": after})
    assert r.status_code == 200, r.text
    assert "Calf raise" not in names(env)


def test_a_new_workout_template_keeps_duration_and_rest(env):
    t = env.get("/api/workout-template", params={"sport": "strength"}).json()["template"]
    r = env.put("/api/workout-template/strength", {**t, "duration": "0:30", "rest": "1:00"})
    assert r.status_code == 200, r.text
    got = env.get("/api/workout-template", params={"sport": "strength"}).json()
    assert (got["draft"]["duration"], got["draft"]["rest"]) == ("0:30", "1:00")


def test_my_exercises_carry_garmins_names_once_the_list_is_read(env):
    env.post("/api/exercises", {"name": "Box step", "sport": "strength",
                                "garmin": {"category": "SQUAT", "key": "STEP_UP"}})
    assert env.get("/api/exercises").json()[0]["garmin_info"] is None
    assert isinstance(env.site, FakeSite)
    assert env.post("/api/exercise-catalogue/read", {"if_due": True}).status_code == 200
    info = env.get("/api/exercises").json()[0]["garmin_info"]
    assert info["name"] and set(info) == {"name", "category_name", "equipment"}


def test_a_template_saved_with_new_exercises_is_one_undoable_change(env):
    before = names(env)
    t = env.get("/api/workout-template", params={"sport": "strength"}).json()["template"]
    r = env.put("/api/workout-template/strength", {**t, "blocks": [line("b1", "new:1", sets=2)], "new_exercises": NEW[:1]})
    assert r.status_code == 200, r.text
    assert r.json()["template"]["blocks"][0]["exercise"] == "box_step" and "Box step" in names(env)
    assert "new_exercises" not in env.file_bytes().decode("utf-8")
    env.post("/api/undo")
    assert names(env) == before
    assert env.get("/api/workout-template", params={"sport": "strength"}).json()["builtin"]


def entry(env, date, **kw):
    saved = env.post("/api/workouts", workout(name="Base", new_exercises=NEW)).json()
    return {"id": "", "date": date, "sport": "strength", "workout": saved["id"], **kw}


def test_a_session_saved_with_new_exercises_is_one_undoable_change(env):
    body = entry(env, "2027-03-02")
    before = names(env)
    added = [{"after": "b2", "block": line("d1", "new:9", sets=2)}]
    r = env.post("/api/calendar", {**body, "added": added, "new_exercises": [{"id": "new:9", "name": "Calf raise"}]})
    assert r.status_code == 201, r.text
    made = r.json()
    assert made["added"][0]["block"]["exercise"] == "calf_raise" and "new_exercises" not in made
    env.post("/api/undo")
    assert names(env) == before and not [e for e in env.get("/api/calendar").json() if e["id"] == made["id"]]

    # an edit: a block of its own list, then the whole list of the day's own
    made = env.post("/api/calendar", body).json()
    own = [line("b1", "new:1", sets=3), line("b5", "box_step")]
    r = env.put("/api/calendar/" + made["id"], {**made, "local_blocks": own,
                                                "new_exercises": [{"id": "new:1", "name": "Calf raise"}]})
    assert r.status_code == 200, r.text
    assert [b["exercise"] for b in r.json()["local_blocks"]] == ["calf_raise", "box_step"]
    env.post("/api/undo")
    assert names(env) == before
    assert "new_exercises" not in env.file_bytes().decode("utf-8")


def test_several_exercises_are_added_at_once(env):
    before = names(env)
    r = env.post("/api/exercises/bulk", {"sport": "strength", "new_exercises": NEW})
    assert r.status_code == 201, r.text
    assert r.json()["ids"] == {"new:1": "box_step", "new:2": "wall_sit"}
    env.post("/api/undo")
    assert names(env) == before
    assert env.post("/api/exercises/bulk", {"sport": "strength", "new_exercises": []}).json() == {"ids": {}}


@pytest.mark.parametrize("how", ["workout", "bulk", "calendar", "preview"])
def test_two_new_exercises_under_one_placeholder_are_refused(env, how):
    twice = [NEW[0], {"id": "new:1", "name": "Calf raise"}]
    day = entry(env, "2027-03-02") if how == "calendar" else None
    before = env.file_bytes()
    if how == "workout":
        r = env.post("/api/workouts", workout(new_exercises=twice))
    elif how == "bulk":
        r = env.post("/api/exercises/bulk", {"sport": "strength", "new_exercises": twice})
    elif how == "calendar":
        r = env.post("/api/calendar", {**day, "new_exercises": twice})
    else:
        r = env.post("/api/preview/workout/check", {**workout(new_exercises=twice), "id": "wo_draft"})
    assert r.status_code == 422, r.text
    assert "new:1" in r.json()["error"] and r.json()["issues"][0]["code"] == "ops.exercise.new_twice"
    assert env.file_bytes() == before


def test_a_real_id_is_no_placeholder_in_bulk_either(env):
    before = env.file_bytes()
    r = env.post("/api/exercises/bulk", {"sport": "strength", "new_exercises": [{"id": "box_step", "name": "Box step"}]})
    assert r.status_code == 422 and r.json()["issues"][0]["code"] == "ops.exercise.new_id", r.text
    assert env.file_bytes() == before


def test_an_exercise_name_has_at_most_80_characters(env):
    long, most = "A" * 81, "B" * 80
    for send in (lambda: env.post("/api/exercises", {"name": long, "sport": "strength"}),
                 lambda: env.post("/api/exercises/bulk", {"sport": "strength", "new_exercises": [{"id": "new:1", "name": long}]}),
                 lambda: env.post("/api/workouts", workout(new_exercises=[NEW[0], {"id": "new:2", "name": long}]))):
        r = send()
        assert r.status_code == 422, r.text
        assert r.json()["issues"][0]["code"] == "ops.exercise.name_long" and "80" in r.json()["error"]
    x = env.post("/api/exercises", {"name": most, "sport": "strength"}).json()
    assert env.put("/api/exercises/" + x["id"], {**x, "name": long}).status_code == 422
    # one that is longer already can still get a cue or a match, and a shorter name
    ws = M.Workspace(exercises=[M.Exercise(id="old", name=long, sport="strength")])
    _, obj, _ = ops.put_exercise(ws, "old", M.Exercise(name=long, cue="slow"))
    assert obj.name == long and obj.cue == "slow"


def test_a_share_file_with_a_longer_name_says_so(env):
    f = {"format": "alex-share", "schema": 6, "name": "Gym", "exercises": [{"id": "ex_1", "name": "A" * 81, "sport": "strength"}]}
    pv = env.post("/api/exchange/import", {"file": f}).json()
    assert pv["blocking"] == 1 and "80" in pv["issues"][0]["message"], pv


@pytest.mark.parametrize("lang, name", [(None, "Strength"), ("en", "Strength"), ("fr", "Musculation")])
def test_the_default_type_is_named_in_the_language_it_was_enabled_in(make_env, lang, name):
    env = make_env()
    env.post("/api/setup/data-folder", {"path": str(env.folder), "create_workspace": True, "workspace_name": "plain"})
    profile = env.get("/api/profile").json()
    r = env.put("/api/profile" + (f"?lang={lang}" if lang else ""), {**profile, "sports": ["run", "strength"]})
    assert r.status_code == 200, r.text
    assert [t["name"] for t in env.ws()["types"] if t["sport"] == "strength"] == [name]
