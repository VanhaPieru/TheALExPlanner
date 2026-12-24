"""WP17 M2a (docs/sports/strength.md): the strength back end.

1 schema 6; 2 sets, rest, texts and the time estimate; 3 what the validator says; 4 *My exercises*; 5 Garmin's exercise
list (a made-up catalogue: the real one is never in the repo, and no test reads it); 6 search and suggestions; 7 *Paste
lines*; 8 left out of a push (an exercise without a Garmin one; the push itself is in test_wp17_strength_garmin.py);
9 share files; 10 events; 11 quick add, weeks, snapshots."""
import copy
import datetime as dt
import io
import json
import urllib.error
import urllib.request

import pytest

from alex import garmin_exercises as GX
from alex import model as M
from alex.engine import Engine
from alex.schema_check import Checker, load_schema
from alex.sports import get_sport, installed_sports, strength_paste
from alex.validate import validate

# ----------------------------------------------------------------------------- a made-up catalogue
ENTRIES = {
    "LUNGE": {"LUNGE": (["QUADS"], []), "BACK_FOOT_ELEVATED_DUMBBELL_SPLIT_SQUAT": (["QUADS"], ["DUMBBELL", "BENCH"])},
    "SQUAT": {"SQUAT": (["QUADS"], []), "STEP_UP": (["GLUTES"], ["BOX"])},
    "DEADLIFT": {"SINGLE_LEG_ROMANIAN_DEADLIFT_WITH_DUMBBELL": (["HAMSTRINGS"], ["DUMBBELL"])},
    "CALF_RAISE": {"STANDING_CALF_RAISE": (["CALVES"], []), "SINGLE_LEG_BENT_KNEE_CALF_RAISE": (["CALVES"], [])},
    "HIP_RAISE": {"HIP_RAISE": (["GLUTES"], [])},
    "PLANK": {"PLANK": (["ABS"], []), "SIDE_PLANK": (["OBLIQUES"], [])},
    "PLYO": {"MADE_UP_JUMP": (["CALVES"], [])},
    "MOVE": {"MADE_UP_MOVE": (["ABS"], [])},
}
NAMES_EN = """# made up
category_type_LUNGE=Lunge
category_type_SQUAT=Squat
category_type_DEADLIFT=Deadlift
category_type_CALF_RAISE=Calf Raise
category_type_HIP_RAISE=Hip Raise
category_type_PLANK=Plank
category_type_PLYO=Plyo
LUNGE_LUNGE=Lunge
exercise_type_BACK_FOOT_ELEVATED_DUMBBELL_SPLIT_SQUAT=Back Foot Elevated Dumbbell Split Squat
exercise_type_STEP_UP=Step-up
SQUAT_SQUAT=Squat
exercise_type_SINGLE_LEG_ROMANIAN_DEADLIFT_WITH_DUMBBELL=Single Leg Romanian Deadlift with Dumbbell
exercise_type_STANDING_CALF_RAISE=Standing Calf Raise
exercise_type_SINGLE_LEG_BENT_KNEE_CALF_RAISE=Single Leg Bent Knee Calf Raise
exercise_type_HIP_RAISE=Hip Raise
exercise_type_PLANK=Plank
exercise_type_SIDE_PLANK=Side Plank
exercise_type_MADE_UP_JUMP=Made Up Jump
"""
NAMES_FR = """category_type_LUNGE=Fente
category_type_PLANK=Planche
exercise_type_STEP_UP=Mont\\u00e9e sur banc
exercise_type_SIDE_PLANK=Planche lat\\u00e9rale
"""


def list_body(entries=ENTRIES):
    """The shape of Garmin's file (read on Dec 21, 2026), with made-up entries."""
    return json.dumps([{"exerciseCategoryKey": cat, "exercisesInCategory": [
        {"exerciseKey": key, "primaryMuscles": muscles, "secondaryMuscles": [], "equipmentKeys": equipment}
        for key, (muscles, equipment) in items.items()]} for cat, items in entries.items()]).encode("utf-8")


class FakeSite:
    """Stands for the two files of Garmin's website: ``fetch(url)``."""

    def __init__(self):
        self.calls, self.offline, self.listing = [], False, list_body()

    def __call__(self, url):
        self.calls.append(url)
        if self.offline:
            raise GX.CatalogueError("Garmin's exercise list can't be read (offline)")
        assert url.startswith(GX.BASE)
        path = url[len(GX.BASE):]
        if path == GX.LIST_PATH:
            return GX.Fetched(self.listing, "Mon, 05 Oct 2026 10:00:00 GMT")
        return GX.Fetched((NAMES_FR if path == GX.NAMES_PATHS["fr"] else NAMES_EN).encode("utf-8"))


# ----------------------------------------------------------------------------- the workspace
def exercise(id_, name, category=None, key=None, per_side=None, **kw):
    out = {"id": id_, "name": name, "sport": "strength", **kw}
    if category:
        out["garmin"] = {"category": category, **({"key": key} if key else {})}
    if per_side:
        out["per_side"] = per_side
    return out


EXERCISES = [
    exercise("split_squat", "Split squat", "LUNGE", "LUNGE", True), exercise("step_up", "Step-up", "SQUAT", "STEP_UP", True),
    exercise("single_leg_rdl", "Single-leg RDL", "DEADLIFT", "SINGLE_LEG_ROMANIAN_DEADLIFT_WITH_DUMBBELL", True),
    exercise("straight_raise", "Straight raise", "CALF_RAISE", "STANDING_CALF_RAISE"),
    exercise("bent_raise", "Bent raise", "CALF_RAISE", "SINGLE_LEG_BENT_KNEE_CALF_RAISE"),
    exercise("bridge", "Bridge", "HIP_RAISE", "HIP_RAISE"), exercise("plank", "Side plank", "PLANK", "SIDE_PLANK", True),
    exercise("hops", "Small hops"),
]


def line(id_, ex, sets, n, unit="reps", **kw):
    return {"id": id_, "kind": "exercise", "exercise": ex, "sets": sets, "length": n, "unit": unit, **kw}


def lines_a():
    """A made-up session of the size of a first strength phase: seven lines, two sets each."""
    return [line("b1", "split_squat", 2, 10), line("b2", "step_up", 2, 10), line("b3", "single_leg_rdl", 2, 8),
            line("b4", "straight_raise", 2, 15), line("b5", "bent_raise", 2, 15, note="slow down"),
            line("b6", "bridge", 2, 15, load="20 kg"), line("b7", "plank", 2, 30, "s")]


def circuit_blocks():
    return [{"id": "b1", "kind": "step", "type": "Warm-up", "ends": "Time", "time": "5:00", "note": "easy bike"},
            {"id": "b2", "kind": "repeat", "reps": 3, "blocks": [
                {"id": "b3", "kind": "exercise", "exercise": "split_squat", "length": 10, "unit": "reps"},
                {"id": "b4", "kind": "exercise", "exercise": "hops", "length": 20, "unit": "m"},
                {"id": "b5", "kind": "step", "type": "Rest", "ends": "Time", "time": "1:00"}]},
            line("b6", "plank", 1, 1, "min"), {"id": "b7", "kind": "step", "type": "Cool-down", "ends": "Lap button"}]


def workout(id_, name, blocks, **kw):
    return {"id": id_, "name": name, "sport": "strength", "type": "strength", "name_pattern": "", "description": "",
            "fill_min_km": None, "halfway": False, "blocks": blocks, **kw}


def strength_ws():
    ws = M.Workspace()
    ws.profile.sports = ["run", "strength"]
    ws.types = get_sport("strength").default_types()
    ws.exercises = [M.from_dict(M.Exercise, x) for x in EXERCISES]
    ws.workouts = [M.from_dict(M.Workout, workout("wo_a", "Strength A", lines_a())),
                   M.from_dict(M.Workout, workout("wo_c", "Circuit", circuit_blocks(), rest="1:30", duration="0:30",
                                                  description="Core"))]
    return ws


def entry(workout_id, date="2027-03-01", **kw):
    return M.CalendarEntry(id="c_" + workout_id, date=date, sport="strength", workout=workout_id, **kw)


def resolve(ws, workout_id, **kw):
    return Engine(ws).resolve_day(entry(workout_id, **kw))


def strength_env(make_env, name="st"):
    env = make_env(imported=False, name=name)
    r = env.post("/api/setup/data-folder", {"path": str(env.folder), "create_workspace": True, "workspace_name": name})
    assert r.status_code == 200, r.text
    env.enable("strength")
    env.site = env.state.exercise_fetch = FakeSite()
    return env


@pytest.fixture
def senv(make_env):
    """An app with run and strength ticked, the made-up exercises and two strength workouts, made through the API."""
    env = strength_env(make_env)
    for x in EXERCISES:
        r = env.post("/api/exercises", {k: v for k, v in x.items() if k != "id"})
        assert r.status_code == 201, r.text
    ids = {x["name"]: x["id"] for x in env.get("/api/exercises").json()}
    assert ids == {x["name"]: ids[x["name"]] for x in EXERCISES}
    remap = {x["id"]: ids[x["name"]] for x in EXERCISES}

    def mapped(blocks):
        out = copy.deepcopy(blocks)
        for b in out:
            if "exercise" in b:
                b["exercise"] = remap[b["exercise"]]
            for c in b.get("blocks") or []:
                if "exercise" in c:
                    c["exercise"] = remap[c["exercise"]]
        return out
    env.ids, env.wid = remap, {}
    for name, blocks, extra in (("Strength A", lines_a(), {}),
                                ("Circuit", circuit_blocks(), {"rest": "1:30", "duration": "0:30"})):
        r = env.post("/api/workouts", workout("", name, mapped(blocks), **extra))
        assert r.status_code == 201, r.text
        env.wid[name] = r.json()["id"]
    return env


def session(env, name, date="2026-11-02", **kw):
    r = env.post("/api/calendar", {"id": "", "date": date, "sport": "strength", "workout": env.wid[name], "overrides": {},
                                   "removed": [], "added": [], **kw})
    assert r.status_code == 201, r.text
    return r.json()


# ----------------------------------------------------------------------------- 1 schema 6
def test_strength_is_installed_and_run_alone_stays_the_default():
    assert [s.key for s in installed_sports()] == ["run", "strength", "bike", "swim"]
    assert M.Workspace().profile.sports is None


def test_the_new_keys_are_schema_valid_and_left_out_when_unset():
    ws = strength_ws()
    text = M.dumps(ws)
    schema = load_schema()
    assert not Checker(schema).errors(schema, json.loads(text))
    empty = json.loads(M.dumps(M.Workspace()))
    assert empty["schema"] == 9 and "exercises" not in empty and "rest_between_sets" not in empty["settings"]
    again = M.load_workspace(json.loads(text))
    assert M.dumps(again) == text


def test_migration_5_to_6_changes_no_data():
    old = json.loads(M.dumps(M.Workspace()))
    old["schema"] = 5
    new, steps = M.migrate(copy.deepcopy(old))
    assert steps == [6, 7, 8, 9] and {**new, "schema": 5} == old


# ----------------------------------------------------------------------------- 2 sets, rest, texts, time
def flat(steps):
    for s in steps:
        if hasattr(s, "steps"):
            yield ("repeat", s.reps)
            yield from flat(s.steps)
        else:
            yield s.type


def test_a_line_is_its_sets_with_rest_and_the_last_line_has_no_rest_after_its_last_set():
    ws = strength_ws()
    day = resolve(ws, "wo_a")
    p, version, _summary = Engine(ws).payload(day)
    steps = p["workoutSegments"][0]["workoutSteps"]
    assert day.name == "ALEX · Strength A" and len(steps) >= 7 and version
    first, last = steps[0], steps[-1]
    assert first["numberOfIterations"] == 2 and not first.get("skipLastRestStep")
    assert last["skipLastRestStep"] is True
    reps = first["workoutSteps"][0]
    assert reps["endCondition"]["conditionTypeKey"] == "reps" and reps["endConditionValue"] == 10
    assert (reps["category"], reps["exerciseName"]) == ("LUNGE", "LUNGE") and "each side" in reps["description"]
    assert first["workoutSteps"][1]["endCondition"]["conditionTypeKey"] == "lap.button"


def test_a_round_repeats_its_lines_and_rests():
    ws = strength_ws()
    day = resolve(ws, "wo_c")
    steps = Engine(ws).payload(day)[0]["workoutSegments"][0]["workoutSteps"]
    kinds = [s["stepType"]["stepTypeKey"] for s in steps]
    assert kinds == ["warmup", "repeat", "interval", "interval", "cooldown"]     # no rest after the last line
    assert steps[1]["numberOfIterations"] == 3 and len(steps[1]["workoutSteps"]) == 3
    assert "category" not in steps[0] and "category" not in steps[-1]
    assert "category" not in steps[1]["workoutSteps"][1]                       # not matched: its name goes in the note
    assert steps[1]["workoutSteps"][1]["description"].startswith("Small hops")


@pytest.mark.parametrize("rest, key, value", [(None, "lap.button", None), ("1:00", "time", 60)])
def test_the_setting_gives_the_rest_between_sets(rest, key, value):
    ws = strength_ws()
    ws.settings.rest_between_sets = rest
    step = Engine(ws).payload(resolve(ws, "wo_a"))[0]["workoutSegments"][0]["workoutSteps"][0]["workoutSteps"][1]
    assert step["endCondition"]["conditionTypeKey"] == key and (value is None or step["endConditionValue"] == value)


def test_a_timed_set_on_each_side_is_two_steps():
    ws = strength_ws()
    steps = Engine(ws).payload(resolve(ws, "wo_a"))[0]["workoutSegments"][0]["workoutSteps"]
    notes = [s.get("description") or "" for s in steps[-1]["workoutSteps"]]
    assert "side 1" in notes[0] and "side 2" in notes[1]


def test_the_estimate_and_a_typed_duration():
    ws = strength_ws()
    a = Engine(ws).payload(resolve(ws, "wo_a"))[0]["estimatedDurationInSecs"]
    assert 22 * 60 <= a <= 27 * 60                                             # about 24 min
    assert Engine(ws).payload(resolve(ws, "wo_c"))[0]["estimatedDurationInSecs"] == 30 * 60    # the workout's
    typed = Engine(ws).payload(resolve(ws, "wo_c", duration="0:45"))[0]["estimatedDurationInSecs"]
    assert typed == 45 * 60                                                    # the session's wins


def test_the_preview_and_a_day_that_changes_a_line():
    ws = strength_ws()
    sport = get_sport("strength")
    day = resolve(ws, "wo_a", overrides={"b1": M.BlockOverride(sets=3, load="12 kg")})
    extras = sport.preview_extras(day)
    assert day.name == "ALEX · Strength A (edited)"
    assert extras["lines"][0] == "Split squat 3×10/side · 12 kg" and extras["lines"][-1] == "Side plank 2×30 s/side"
    assert [u["name"] for u in extras["unmatched"]] == []
    assert sport.preview_extras(resolve(ws, "wo_c"))["unmatched"] == [{"id": "hops", "name": "Small hops"}]


def test_a_saved_snapshot_reads_back_into_the_same_steps():
    ws = strength_ws()
    sport = get_sport("strength")
    for wid in ("wo_a", "wo_c"):
        day = resolve(ws, wid)
        payload, version, _ = Engine(ws).payload(day)
        norm = sport.normalise_garmin_steps(payload)
        again = sport.payload_from_norm(payload["workoutName"], day.description, norm,
                                        payload["estimatedDurationInSecs"], ws.settings.garmin_tag, version)
        assert sport.normalise_garmin_steps(again) == norm
        blocks = sport.blocks_from_snapshot(ws, norm, lambda target: "none")
        ws.workouts.append(M.Workout(id="wo_back", name="Back", sport="strength", type="strength", name_pattern="",
                                     blocks=blocks, rest=day.workout.rest))
        back = Engine(ws).payload(resolve(ws, "wo_back"))[0]
        assert sport.normalise_garmin_steps(back) == norm
        ws.workouts.pop()


# ----------------------------------------------------------------------------- 3 the validator
def codes_of(message):
    """The code of a message and of the messages its placeholders hold (a label wraps the finding)."""
    if hasattr(message, "code"):
        yield message.code
        for value in message.params.values():
            yield from codes_of(value)


def codes(ws):
    return {c for i in validate(ws) for c in codes_of(i.message)}


def test_what_the_validator_says():
    ws = strength_ws()
    assert not [i for i in validate(ws) if i.severity == "error"]
    wo = ws.workouts[0]
    wo.blocks[0].exercise = "gone"
    wo.blocks[1].sets = 0
    wo.blocks[2].note = "x" * 250
    wo.blocks[3].rest = "soon"
    c = ws.workouts[1]
    c.blocks[1].blocks[0].sets = 2
    c.blocks[1].blocks.append(M.Block(id="b9", kind="step", type="Warm-up", ends="Time", time="1:00"))
    c.rest = "soon"
    ws.settings.rest_between_sets = "0:00"
    ws.exercises.append(M.Exercise(id="x2", name="split SQUAT", sport="strength"))
    ws.exercises.append(M.Exercise(id="x3", name="", sport="run"))
    found = codes(ws)
    assert {"strength.unknown_exercise", "strength.sets_value", "strength.note_long", "strength.sets_in_round",
            "strength.round_holds", "strength.rest_value", "strength.workout_rest",
            "validate.settings.rest_between_sets", "validate.exercise.name_twice", "validate.exercise.name", "validate.exercise.sport"} <= found
    long = [i for i in validate(ws) if "strength.note_long" in codes_of(i.message)]
    assert [i.severity for i in long] == ["warning"]


# ----------------------------------------------------------------------------- 4 My exercises
def test_my_exercises_create_update_delete_and_undo(make_env):
    env = strength_env(make_env)
    r = env.post("/api/exercises", {"name": "Fente bulgare", "garmin": {"category": "LUNGE"}, "cue": "tall"})
    assert r.status_code == 201, r.text
    row = r.json()
    assert row == {"id": "fente_bulgare", "name": "Fente bulgare", "sport": "strength",
                   "garmin": {"category": "LUNGE", "key": None}, "per_side": None, "cue": "tall", "used_in_workouts": 0}
    r = env.post("/api/exercises", {"name": "FENTE  bulgare!"})
    assert r.status_code == 409 and r.json()["code"] == "ops.exercise.name_taken"
    assert env.post("/api/exercises", {"name": " "}).json()["code"] == "ops.exercise.name"
    assert env.post("/api/exercises", {"name": "Row", "sport": "run"}).json()["code"] == "ops.exercise.sport"
    r = env.put("/api/exercises/fente_bulgare", {"name": "Split", "sport": "strength", "per_side": True})
    assert r.status_code == 200 and r.json()["garmin"] is None and r.json()["per_side"] is True, r.text
    assert env.get("/api/changes").json()["changes"][-1]["label"] == "Edit exercise 'Split'"
    assert env.post("/api/undo").status_code == 200
    assert env.get("/api/exercises/fente_bulgare").json()["name"] == "Fente bulgare"
    assert env.get("/api/exercises/nope").status_code == 404
    assert env.delete("/api/exercises/fente_bulgare").status_code == 200 and env.get("/api/exercises").json() == []
    assert "exercises" not in json.loads(env.file_bytes())                                # empty: left out of the file


def test_an_exercise_in_use_is_not_deleted(senv):
    id_ = senv.ids["split_squat"]
    r = senv.delete(f"/api/exercises/{id_}")
    assert r.status_code == 409, r.text
    assert set(r.json()["detail"]["where_used"]["workouts"]) == set(senv.wid.values())
    assert senv.get(f"/api/exercises/{id_}").json()["used_in_workouts"] == 2


# ----------------------------------------------------------------------------- 5 the catalogue
def test_the_list_is_read_without_the_yoga_moves_and_again_after_30_days(tmp_path):
    site = FakeSite()
    now = dt.datetime(2026, 10, 1, 8, 0)
    assert GX.state(tmp_path, now)["read"] is False and GX.state(tmp_path, now)["due"] is True
    st = GX.read(tmp_path, now, site)
    assert st == {"read": True, "read_at": "2026-10-01T08:00:00", "last_modified": "Mon, 05 Oct 2026 10:00:00 GMT",
                  "age_days": 0, "due": False, "categories": 7, "exercises": 11, "languages": ["en", "fr"]}
    assert len(site.calls) == 3 and "MOVE" not in GX.cache_path(tmp_path).read_text(encoding="utf-8")
    assert GX.state(tmp_path, now + dt.timedelta(days=30))["due"] is False
    assert GX.state(tmp_path, now + dt.timedelta(days=31))["due"] is True


@pytest.mark.parametrize("body", [b"<html>sign in</html>", b"{}", b'{"categories": []}', b"[1, 2]"])
def test_a_changed_file_fails_cleanly_and_keeps_the_copy(tmp_path, body):
    site = FakeSite()
    now = dt.datetime(2026, 10, 1)
    GX.read(tmp_path, now, site)
    kept = GX.cache_path(tmp_path).read_bytes()
    site.listing = body
    with pytest.raises(GX.CatalogueError) as e:
        GX.read(tmp_path, now, site)
    assert e.value.message.code == "exercise_list.changed" and GX.cache_path(tmp_path).read_bytes() == kept


def test_the_list_as_garmin_writes_it():
    """The head of the file as the probe read it (keys and nesting), then what is left out of it."""
    body = b"""[
  {
    "exerciseCategoryKey": "BANDED_EXERCISES",
    "exercisesInCategory": [
      {
        "exerciseKey": "AB_TWIST",
        "primaryMuscles": ["ABS", "OBLIQUES"],
        "secondaryMuscles": [],
        "equipmentKeys": ["BAND"]
      },
      {"exerciseKey": "ENDS_WITH_A_SPACE ", "primaryMuscles": [], "secondaryMuscles": [], "equipmentKeys": []}
    ]
  },
  {"exerciseCategoryKey": "POSE", "exercisesInCategory": [{"exerciseKey": "MADE_UP_POSE"}]}
]"""
    assert GX.parse_list(body) == {"BANDED_EXERCISES": {
        "AB_TWIST": {"equipment": ["BAND"], "primary": ["ABS", "OBLIQUES"], "secondary": []}}}


def test_the_reader_stays_on_garmin_and_has_a_size_limit(monkeypatch):
    for url in ("https://example.com" + GX.LIST_PATH, "http://" + GX.HOST + GX.LIST_PATH):
        with pytest.raises(GX.CatalogueError) as e:
            GX.http_fetch(url)
        assert e.value.message.params["detail"] == "address refused"        # not that reading is off in the tests
    handler = GX._SameHost()
    req = urllib.request.Request(GX.BASE + GX.LIST_PATH)
    with pytest.raises(urllib.error.HTTPError):
        handler.redirect_request(req, None, 302, "found", {}, "https://example.com/elsewhere")

    class Answer(io.BytesIO):
        headers = {"Last-Modified": "x"}
    sent = []

    class Opener:
        def open(self, request, timeout):
            sent.append((request.full_url, request.headers, timeout))
            return Answer(b"a" * 20)
    monkeypatch.delenv(GX.NO_FETCH_ENV)
    monkeypatch.setattr(urllib.request, "build_opener", lambda *a: Opener())        # nothing leaves the machine
    assert GX.http_fetch(GX.BASE + GX.LIST_PATH).body == b"a" * 20
    url, headers, timeout = sent[0]
    assert timeout == GX.TIMEOUT_SEC and headers["User-agent"] == GX.USER_AGENT and "Cookie" not in headers
    monkeypatch.setattr(GX, "MAX_BYTES", 10)
    with pytest.raises(GX.CatalogueError) as e:
        GX.http_fetch(GX.BASE + GX.LIST_PATH)
    assert e.value.message.code == "exercise_list.too_big"


def test_the_catalogue_routes_and_offline(senv, clock):
    st = senv.get("/api/exercise-catalogue").json()
    assert st["read"] is False and st["due"] is True and st["read_now"] is False and not senv.site.calls
    r = senv.post("/api/exercise-catalogue/read", {"if_due": True})
    assert r.status_code == 200 and r.json()["read_now"] is True and r.json()["exercises"] == 11, r.text
    assert "DUMBBELL" in r.json()["equipment_keys"] and "QUADS" in r.json()["muscle_keys"]
    assert senv.post("/api/exercise-catalogue/read", {"if_due": True}).json()["read_now"] is False
    assert len(senv.site.calls) == 3 and not (senv.folder / GX.CACHE_FILE).exists()    # beside the athletes' folders
    senv.site.offline = True
    r = senv.post("/api/exercise-catalogue/read", {})
    assert r.status_code == 502, r.text
    assert senv.get("/api/exercise-catalogue").json()["read"] is True                  # the copy stays
    assert senv.get("/api/exercise-catalogue/search?q=step").json()["results"][0]["key"] == "STEP_UP"


# ----------------------------------------------------------------------------- 6 search and suggestions
def test_a_typing_mistake_still_finds_its_exercise():
    data = {"categories": GX.build(GX.parse_list(list_body()), {})}
    exact, near = GX.suggest("Sqat", GX.entries(data))
    assert exact is None and near[0]["key"] == "SQUAT" and len(near) <= 5
    assert GX.suggest("zzzz", GX.entries(data)) == (None, [])


def test_search_and_suggestions(senv):
    assert senv.get("/api/exercise-catalogue/search?q=step").json() == {"read": False, "results": []}
    senv.post("/api/exercise-catalogue/read", {})

    def find(query):
        return senv.get("/api/exercise-catalogue/search", params=query).json()["results"]
    assert find({"q": "step up"})[0] == {
        "category": "SQUAT", "key": "STEP_UP", "name": "Step-up", "name_en": "Step-up", "category_name": "Squat",
        "equipment": ["BOX"], "muscles": {"primary": ["GLUTES"], "secondary": []}, "general": False}
    assert find({"q": "montee", "lang": "fr"})[0]["name"] == "Montée sur banc"
    assert {e["key"] for e in find({"muscle": "calves"})} == {
        None, "STANDING_CALF_RAISE", "SINGLE_LEG_BENT_KNEE_CALF_RAISE", "MADE_UP_JUMP"} - {None}
    assert [e["key"] for e in find({"equipment": "bench"})] == ["BACK_FOOT_ELEVATED_DUMBBELL_SPLIT_SQUAT"]
    general = find({"category": "PLYO"})
    assert general[0]["general"] is True and general[0]["key"] is None and general[0]["name"] == "Plyo"

    def suggest(name):
        return senv.get("/api/exercise-catalogue/suggest", params={"name": name}).json()
    got = suggest("side PLANK")
    assert got["exact"]["key"] == "SIDE_PLANK" and got["candidates"][0] == got["exact"] and len(got["candidates"]) <= 5
    assert suggest("RDL single leg with dumbbell")["candidates"][0]["key"] == "SINGLE_LEG_ROMANIAN_DEADLIFT_WITH_DUMBBELL"
    assert suggest("glute bridge")["candidates"][0]["key"] == "HIP_RAISE"
    none = suggest("Single-leg RDL")
    assert none["exercise"] == senv.ids["single_leg_rdl"] and none["exact"] is None


# ----------------------------------------------------------------------------- 7 paste lines
def read(text):
    return [(x.read, x.name, x.sets, x.length, x.unit, x.per_side, x.load, x.note) for x in strength_paste.parse(text)]


@pytest.mark.parametrize("text, lines", [
    ("Wall press 4x9/leg", [(True, "Wall press", 4, 9, "reps", True, None, None)]),
    ("Star hold 3x25 sec/side", [(True, "Star hold", 3, 25, "s", True, None, None)]),
    ("Bridge 3×12 40 kg", [(True, "Bridge", 3, 12, "reps", None, "40 kg", None)]),
    ("Carry 3x20 m", [(True, "Carry", 3, 20, "m", None, None, None)]),
    ("Plank 1x1 min", [(True, "Plank", 1, 1, "min", None, None, None)]),
    ("Raise 2x15 (slow down) + Bent raise 2x15", [(True, "Raise", 2, 15, "reps", None, None, "slow down"),
                                                 (True, "Bent raise", 2, 15, "reps", None, None, None)]),
    ("Squat, Row, Press 3x6/leg", [(True, n, 3, 6, "reps", True, None, None) for n in ("Squat", "Row", "Press")]),
    ("Dead bug 2 sets", [(True, "Dead bug", 2, None, None, None, None, None)]),
    ("- Calf raise: 3 x 12, 20 kg", [(True, "Calf raise", 3, 12, "reps", None, "20 kg", None)]),
    ("Wall press: wide grip 4x9 + close grip 4x9", [
        (True, f"Wall press {how} grip", 4, 9, "reps", None, None, None) for how in ("wide", "close")]),
    ("Squat 3x2.5", [(False, "Squat 3x2.5", None, None, None, None, None, None)]),
    ("Plank 2x0.5 s", [(False, "Plank 2x0.5 s", None, None, None, None, None, None)]),
    ("Phase A: 3x10 push-ups", [(True, "Push-ups", 3, 10, "reps", None, None, "Phase A")]),
    ("Squat 3x8-10/leg 20 kg", [(True, "Squat", 3, 8, "reps", True, "20 kg", "8-10 reps")]),
    ("Squat 3x8 - 20 kg", [(True, "Squat", 3, 8, "reps", None, "20 kg", None)]),
    # a note in brackets belongs to the exercise it follows
    ("Squat 3x8 (slow), Row 3x10", [(True, "Squat", 3, 8, "reps", None, None, "slow"),
                                    (True, "Row", 3, 10, "reps", None, None, None)]),
    ("Squat (deep), Row 3x10 (pause)", [(True, "Squat", 3, 10, "reps", None, None, "deep"),
                                        (True, "Row", 3, 10, "reps", None, None, "pause")]),
    # m:ss is a time
    ("Plank 2x1:30", [(True, "Plank", 2, 90, "s", None, None, None)]),
    ("Side plank 3 x 0:45/side", [(True, "Side plank", 3, 45, "s", True, None, None)]),
    ("Plank 1:15", [(True, "Plank", None, 75, "s", None, None, None)]),
    ("Plank 2x1:75", [(False, "Plank 2x1:75", None, None, None, None, None, None)]),
    # sets in words
    ("Squat 3 sets of 8", [(True, "Squat", 3, 8, "reps", None, None, None)]),
    ("Squat 3 s\u00e9ries de 8", [(True, "Squat", 3, 8, "reps", None, None, None)]),
    ("Planche 3 series de 30 secondes", [(True, "Planche", 3, 30, "s", None, None, None)]),
    ("3 s\u00e9ries de 8 squats", [(True, "Squats", 3, 8, "reps", None, None, None)]),
    # as many as possible: sets until the lap button, the word as the note
    ("Pull-up 3 x max", [(True, "Pull-up", 3, None, None, None, None, "max")]),
    ("Pull-up 3xAMRAP 5 kg", [(True, "Pull-up", 3, None, None, None, "5 kg", "AMRAP")]),
    ("Push-up 2 sets of max reps", [(True, "Push-up", 2, None, None, None, None, "max reps")]),
    ("Push-up AMRAP", [(True, "Push-up", None, None, None, None, None, "AMRAP")]),
    # a number that is part of the name
    ("90/90 hip switch 2x8", [(True, "90/90 hip switch", 2, 8, "reps", None, None, None)]),
    ("3-way lunge 3x6/leg", [(True, "3-way lunge", 3, 6, "reps", True, None, None)]),
    ("1 leg squat 3x5", [(True, "1 leg squat", 3, 5, "reps", None, None, None)]),
    ("90/90 hip switch", [(True, "90/90 hip switch", None, None, None, None, None, None)]),
    ("Squat 3x8 4x6", [(True, "Squat", 3, 8, "reps", None, None, "4x6")]),
    ("Squat 100 3x8", [(False, "Squat 100 3x8", None, None, None, None, None, None)]),
    ("Bridge 9/side", [(False, "Bridge 9/side", None, None, None, None, None, None)]),
    ("Squat 8-10", [(False, "Squat 8-10", None, None, None, None, None, None)]),
    ("A" * 81 + " 3x8", [(False, "A" * 81 + " 3x8", None, None, None, None, None, None)]),
])
def test_paste_lines(text, lines):
    assert read(text) == lines


def test_a_line_that_cannot_be_read_stays_whole():
    text = "Keep it light and stop when the legs feel heavy"
    assert read(text) == [(False, text, None, None, None, None, None, None)]
    assert read("Squat 2x10\n\n- Row 3x8") == [(True, "Squat", 2, 10, "reps", None, None, None),
                                               (True, "Row", 3, 8, "reps", None, None, None)]


def test_the_paste_route_proposes_and_saves_nothing(senv):
    senv.post("/api/exercise-catalogue/read", {})
    etag = senv.etag()
    r = senv.post("/api/exercises/paste", {"text": "Split squat 2x9\nStep up 4x7\nStanding calf raise 4x11\nstop if a knee feels sore at all today"})
    assert r.status_code == 200, r.text
    body = r.json()
    assert senv.etag() == etag and body["list_read"] is True
    a, b, c, d = body["lines"]
    assert a["exercise"] == senv.ids["split_squat"] and a["suggestion"] is None and a["sets"] == 2
    assert b["exercise"] == senv.ids["step_up"]                                    # punctuation aside
    assert c["exercise"] is None and c["suggestion"]["key"] == "STANDING_CALF_RAISE" and c["candidates"]
    assert d["read"] is False and d["name"].startswith("stop if") and d["exercise"] is None


# ----------------------------------------------------------------------------- 8 left out of a push
def test_a_push_leaves_out_a_session_with_an_unmatched_exercise_and_sends_the_runs(env, monkeypatch, tmp_path):
    import fakes
    from alex import garmin as G
    from alex import garmin_sync as GS
    env.enable("strength")
    x = env.post("/api/exercises", {"name": "Squat"}).json()
    r = env.post("/api/workouts", workout("", "Strength A", [line("b1", x["id"], 2, 10)]))
    assert r.status_code == 201, r.text
    day = env.free_dates("2026-11-02")[0]
    r = env.post("/api/calendar", {"id": "", "date": day, "sport": "strength", "workout": r.json()["id"],
                                   "overrides": {}, "removed": [], "added": []})
    assert r.status_code == 201, r.text
    eid = r.json()["id"]
    fake_garmin = fakes.install()
    fake_garmin.reset()
    GS.reset()
    monkeypatch.setattr(G, "PAUSE", 0)
    tokens = tmp_path / "tokens"
    tokens.mkdir()
    (tokens / GS.TOKEN_FILE).write_text("{}", encoding="utf-8")
    monkeypatch.setenv(GS.TOKENSTORE_ENV, str(tokens))
    try:
        status = env.get("/api/garmin/status").json()
        assert [p["name"] for p in status["left_out"]] == ["ALEX · Strength A"]
        d = env.post("/api/garmin/dry-run", {"action": "push"})
        assert d.status_code == 200, d.text
        body = d.json()
        (row,) = [r for r in body["rows"] if r["op"] == "left_out"]
        assert (row["entry"], row["date"], row["code"], row["reason"]) == (eid, day, "strength.no_garmin_exercise", "not_sent")
        assert body["counts"]["left_out"] == 1 and any("left out" in s for s in body["lines"])
        runs = [r for r in body["rows"] if r["op"] == "create"]
        assert runs and not any("Strength" in r["name"] for r in runs)
        assert status["pending_changes"] == env.get("/api/garmin/status").json()["pending_changes"]
        r = env.client.post("/api/garmin/push", json={"dry_run_id": body["dry_run_id"]},
                            headers={"If-Match": env.etag()})
        assert r.status_code == 200, r.text
        assert fake_garmin.W and not any("Strength" in w["workoutName"] for w in fake_garmin.W.values())
        entries = {e["id"]: e for e in env.calendar()}
        assert not (entries[eid].get("garmin") or {}).get("pushed_hash")
        export = env.get("/api/export/garmin.json")
        if export.status_code == 200:
            assert "Strength A" not in export.text
    finally:
        fake_garmin.reset()
        GS.reset()


# ----------------------------------------------------------------------------- 9 share files
def test_a_share_file_carries_the_exercises_and_an_import_matches_them_by_name(senv, make_env):
    r = senv.post("/api/exchange/export", {"workouts": list(senv.wid.values()), "include_dependencies": True})
    assert r.status_code == 200, r.text
    f = r.json()
    assert f["schema"] == 6 and len(f["exercises"]) == len(EXERCISES)
    other = strength_env(make_env, "other")
    mine = other.post("/api/exercises", {"name": "split squat"}).json()
    other.post("/api/exercises", {"name": "Something else"})
    pv = other.post("/api/exchange/import", {"file": f})
    assert pv.status_code == 200, pv.text
    pv = pv.json()
    assert pv["blocking"] == 0, pv["issues"]
    rows = {r["name"]: r for r in pv["rows"] if r["kind"] == "exercise"}
    assert rows["Split squat"]["status"] == "yours" and rows["Step-up"]["status"] == "add"
    r = other.post("/api/exchange/import", {"file": f, "apply": True})
    assert r.status_code == 200, r.text
    ws = other.ws()
    assert len(ws["exercises"]) == len(EXERCISES) + 1
    wo = next(w for w in ws["workouts"] if w["name"] == "Strength A")
    assert wo["blocks"][0]["exercise"] == mine["id"] and wo["name_pattern"] == ""
    again = other.post("/api/exchange/import", {"file": f}).json()
    assert not [r for r in again["rows"] if r["status"] == "add"]
    assert other.post("/api/undo").status_code == 200 and len(other.ws()["exercises"]) == 2


def test_importing_into_an_app_without_strength_offers_to_enable_it(senv, make_env):
    f = senv.post("/api/exchange/export", {"workouts": [senv.wid["Strength A"]], "include_dependencies": True}).json()
    env = make_env(imported=False, name="plain")
    env.post("/api/setup/data-folder", {"path": str(env.folder), "create_workspace": True, "workspace_name": "plain"})
    pv = env.post("/api/exchange/import", {"file": f}).json()
    assert pv["sports_to_enable"] == ["strength"] and pv["blocking"] == 0, pv["issues"]
    r = env.post("/api/exchange/import", {"file": f, "apply": True, "enable_sports": True})
    assert r.status_code == 200, r.text
    assert env.ws()["profile"]["sports"] == ["run", "strength"]


def _share_edit(**change):
    def fn(f):
        f["exercises"][0].update(change)
    return fn


def _no_list(f):
    del f["exercises"]


def _twice(f):
    f["exercises"].append(copy.deepcopy(f["exercises"][0]))


@pytest.mark.parametrize("edit, imports", [
    (_share_edit(id="nobody_names_me"), False), (_no_list, False), (_twice, None), (_share_edit(name=""), None),
    (_share_edit(name="x" * 5000), None), (_share_edit(name=5), False), (_share_edit(sport="run"), None),
    (_share_edit(sport="chess"), None), (_share_edit(garmin={"category": "lower case"}), None),
    (_share_edit(garmin={"category": "SQUAT", "key": ""}), None), (_share_edit(garmin="SQUAT"), False),
    (_share_edit(id="../x"), None), (_share_edit(cue="\u0000"), None), (_share_edit(surprise=1), None),
], ids=range(14))
def test_an_odd_exercise_in_a_share_file_never_breaks_the_plan(senv, make_env, edit, imports):
    """Refused with a reason, or imported whole: never a server error, never a workout that can't be built."""
    f = senv.post("/api/exchange/export", {"workouts": [senv.wid["Strength A"]], "include_dependencies": True}).json()
    edit(f)
    other = strength_env(make_env, "odd")
    before = other.file_bytes()
    pv = other.post("/api/exchange/import", {"file": f})
    assert pv.status_code in (200, 400, 422), pv.text
    r = other.post("/api/exchange/import", {"file": f, "apply": True})
    done = r.status_code == 200 and r.json().get("applied", True)
    assert r.status_code in (200, 400, 409, 422), r.text
    if imports is not None:
        assert (other.file_bytes() != before) is imports
    ws = M.load_workspace(other.ws())
    if other.file_bytes() == before:
        return
    assert done and not Checker(load_schema()).errors(load_schema(), json.loads(other.file_bytes()))
    assert all(x.name.strip() and x.sport == "strength" for x in ws.exercises)
    for w in ws.workouts:
        assert Engine(ws).resolve_day(entry(w.id)).nodes
    assert other.get("/api/validate").status_code == 200 and other.post("/api/undo").status_code == 200


def test_line_breaks_in_a_name_or_a_cue_become_spaces(senv, make_env):
    x = senv.post("/api/exercises", {"name": "Wall\nsit", "cue": "back flat,\r\n heels  down"}).json()
    assert (x["name"], x["cue"]) == ("Wall sit", "back flat, heels down")
    f = senv.post("/api/exchange/export", {"workouts": [senv.wid["Strength A"]], "include_dependencies": True}).json()
    first = f["exercises"][0]
    first["name"], first["cue"] = "Brand\n new  one", "a\nb"
    f["exercises"][1]["name"] = f["exercises"][1]["name"].replace(" ", "\n")
    other = strength_env(make_env, "breaks")
    r = other.post("/api/exchange/import", {"file": f, "apply": True})
    assert r.status_code == 200, r.text
    got = {y["id"]: y for y in other.ws()["exercises"]}
    assert (got[first["id"]]["name"], got[first["id"]]["cue"]) == ("Brand new one", "a b")
    assert not any("\n" in y["name"] + (y.get("cue") or "") for y in got.values())


def test_a_wrong_rest_says_what_it_can_be(senv):
    w = next(w for w in senv.ws()["workouts"] if w["name"] == "Strength A")
    r = senv.put(f"/api/workouts/{w['id']}", {**w, "rest": "none"})
    assert r.status_code == 422 and '"none"' in r.json()["error"] and "lap" in r.json()["error"], r.text
    assert "^(" not in r.text and 'or "none"' not in r.json()["error"]
    blocks = copy.deepcopy(w["blocks"])
    blocks[0]["rest"] = "soon"
    r = senv.put(f"/api/workouts/{w['id']}", {**w, "blocks": blocks})
    assert r.status_code == 422 and 'or "none"' in r.json()["error"] and "^(" not in r.text, r.text
    r = senv.put("/api/settings", {**senv.get("/api/settings").json(), "rest_between_sets": "none"})
    assert r.status_code == 422 and "^(" not in r.text and 'or "none"' not in r.json()["error"], r.text
    ws = strength_ws()                                      # a file edited by hand
    ws.workouts[0].rest = "none"
    (issue,) = [i for i in validate(ws) if i.where.field == "rest"]
    assert 'or "none"' not in issue.message


def test_a_run_share_file_has_no_exercise_list(env):
    f = env.post("/api/exchange/export", {"workouts": [env.ws()["workouts"][0]["id"]], "include_dependencies": True})
    assert "exercises" not in f.json() and f.json()["schema"] < 6
    pv = env.post("/api/exchange/import", {"file": f.json()}).json()
    assert "exercises" not in pv["file"]["counts"]


# ----------------------------------------------------------------------------- 10 events
def test_the_event_and_the_print_read_one_line_per_line(senv):
    session(senv, "Strength A", note="towel")
    ics = senv.get("/api/export/ics")
    assert ics.status_code == 200, ics.text
    text = ics.text.replace("\r\n ", "")
    assert "SUMMARY:Strength A · ~25 min" in text and "CATEGORIES:Strength" in text
    assert "Split squat 2×10/side\\nStep-up 2×10/side" in text and "Steps:" not in text


# ----------------------------------------------------------------------------- 11 quick add, weeks, plans
def test_quick_add_finds_a_strength_workout_by_name(senv):
    r = senv.post("/api/preview/quick-add", {"text": "strength a"})
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["fill"] and body["fill"]["workout"] == senv.wid["Strength A"], body
    assert body["name"] == "ALEX · Strength A" and body["km"] is None


def test_weeks_plans_and_frozen_days(senv, clock):
    session(senv, "Strength A")
    week = next(w for w in senv.get("/api/weeks").json() if w["week_start"] == "2026-11-02")
    (by,) = [s for s in week["sports"] if s["sport"] == "strength"]
    assert week["km"] == 0 and by["workouts"] == 1 and 22 * 60 <= by["time_sec"] <= 27 * 60
    r = senv.post("/api/plans", {"id": "", "name": "Block", "sport": "strength", "weeks": 1, "anchor": "start",
                                 "week_labels": [], "days": [{"week": 1, "weekday": "Mon",
                                                              "workout": senv.wid["Strength A"]}]})
    assert r.status_code == 201, r.text
    clock.set(2026, 11, 10)
    (past,) = [e for e in senv.calendar() if e["date"] == "2026-11-02"]
    assert past["frozen"] is True, past
    assert "exercise" in json.dumps(senv.ws()["calendar"])                      # the snapshot keeps what each step was
    assert "Split squat 2×10/side" in senv.get("/api/export/ics").text.replace("\r\n ", "")
    assert not [i for i in validate(M.load_workspace(senv.ws())) if i.severity == "error"]
