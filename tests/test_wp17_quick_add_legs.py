"""WP17 M8, step T4 (docs/sports/multisport.md#actions-on-a-group): a brick or several legs in one quick add. The lines
of one session answer as before: tests/test_qol11_quick_add.py, unchanged."""
import json

import pytest

from test_wp17_multi import SAT, legs_on, put, ride, run, tri, undone  # noqa: F401
from test_wp17_strength_garmin import ok


@pytest.fixture
def env(tri):  # noqa: F811
    """The starters, and the names the examples use."""
    def add(copy_of, name, **changes):
        wo = next(w for w in ok(tri.get("/api/workouts")) if w["id"] == copy_of)
        tri.w[wo["sport"], name] = ok(tri.post("/api/workouts", {**wo, "id": "", "name": name, **changes}), 201)["id"]
    p = ok(tri.get("/api/profile"))
    ok(tri.put("/api/profile", {**p, "run": {**p["run"], "paces": {**p["run"]["paces"], "lt": "4:50", "mile": "4:00"}}}))
    add(tri.run, "GA")
    add(tri.pool, "CSS swim")
    return tri


def quick(env, text, code=200, **kw):
    return ok(env.post("/api/preview/quick-add", {"text": text, "date": SAT, **kw}), code)


def legs(q):
    assert q["fill"] is None and q["legs"], q["issues"]
    return [(x["sport"], x["workout"], x["duration"] or x["km"]) for x in q["legs"]]


def errors(q):
    assert q["legs"] is None and q["fill"] is None
    return [i["message"] for i in q["issues"] if i["severity"] == "error"]


# ----------------------------------------------------------------------------- the lines
@pytest.mark.parametrize("line", ["brick 1h + 5 km", "brick 60 min + 5 km", "Brick 1h+5", "brick 1:00 > 5 km",
                                  "enchaînement 1h + 5 km", "enchainement 60 min + 5 km", "ENCHAÎNEMENT 1 h + 5km"])
def test_the_usual_ride_then_the_usual_run(env, line):
    q = quick(env, line)
    assert legs(q) == [("bike", env.ride, "1:00"), ("run", env.run, 5)]
    assert q["est_duration_sec"] == sum(x["est_duration_sec"] for x in q["legs"])
    assert q["name"] == " + ".join(x["name"] for x in q["legs"])
    workouts = [u for u in q["understood"] if u["role"] == "workout"]
    assert [(u["leg"], u["via"]) for u in workouts] == [(1, "most_used"), (2, "most_used")]


def test_workouts_by_name(env):
    q = quick(env, "brick sst 1h15 + easy run 5")
    assert legs(q) == [("bike", env.w["bike", "SST"], "1:15"), ("run", env.run, 5)]
    # each side only knows its sport: "threshold" is a ride before "+" and a run after it
    q = quick(env, "brick threshold 1h15 + threshold 12")
    assert legs(q) == [("bike", env.w["bike", "Threshold"], "1:15"), ("run", env.w["run", "Threshold"], 12)]


def test_the_arrow_joins_any_number(env):
    q = quick(env, "css swim > endurance 1h > ga 5")
    assert legs(q) == [("swim", env.w["swim", "CSS swim"], None), ("bike", env.ride, "1:00"), ("run", env.w["run", "GA"], 5)]
    assert legs(quick(env, "ga 5 > 20 km > ga 2.5"))[1] == ("bike", env.ride, 20)
    assert legs(quick(env, "endurance 1h > 5 km"))[1] == ("run", env.run, 5)        # not a second ride


def test_a_plus_in_a_name_and_a_set(env):
    q = quick(env, "brick 1h > easy + strides 6")
    assert legs(q) == [("bike", env.ride, "1:00"), ("run", env.w["run", "Easy + strides"], 6)]
    q = quick(env, "endurance 1h > ga 10 + 6 strides")
    assert legs(q)[1] == ("run", env.w["run", "GA"], 10) and len(q["legs"][1]["added"]) == 1


def test_the_time_of_day_is_the_wholes(env):
    assert [x["slot"] for x in quick(env, "brick 1h + 5 km pm")["legs"]] == ["pm", "pm"]
    assert "quick_add.two_slots" in json.dumps(quick(env, "brick 1h am + 5 km pm"))


# ----------------------------------------------------------------------------- the usual workout
def test_the_usual_workout_is_the_last_joined_ones(env):
    for day in ("2026-11-02", "2026-11-03", "2026-11-04"):
        ok(env.post("/api/calendar", {"id": "", "date": day, **run(env, workout=env.w["run", "Long run"])}), 201)
    q = quick(env, "brick 1h + 5 km")
    assert legs(q)[1][1] == env.w["run", "Long run"] and q["understood"][2]["via"] == "most_used"
    put(env, [{"fields": ride(env, workout=env.w["bike", "Long ride"])}, {"fields": run(env)}])
    q = quick(env, "brick 1h + 5 km")
    assert legs(q) == [("bike", env.w["bike", "Long ride"], "1:00"), ("run", env.run, 5)]
    assert {u["via"] for u in q["understood"] if u["role"] == "workout"} == {"joined"}


def test_a_race_is_not_a_habit(env):
    f = ok(env.post("/api/preview/race", {"race": "du_sprint", "date": SAT}))
    ok(env.put("/api/calendar/multi", f["body"]))
    assert "joined" not in {u["via"] for u in quick(env, "brick 1h + 5 km")["understood"]}


# ----------------------------------------------------------------------------- what is wrong names the leg
@pytest.mark.parametrize("line, said", [
    ("brick 1h + eazy 5", "Leg 2: no Run workout called “eazy”"),
    ("endurance 1h > eazy 5", "Leg 2: no workout called “eazy”"),
    ("brick 1h + ", "Leg 2: type a workout, or how long or how far it is"),
    ("brick 1h", "Type what comes next, e.g. brick 1h + 5 km."),
    ("brick sst + 5 km", "Leg 1: Type the duration (h:mm)"),
    ("brick 1h + 45 min", "Leg 2: no Run workout of yours takes “45min”"),
    ("ga 5 > 1h", "Leg 2: “1h” could be a leg of several sports: type the workout too"),       # a ride, or open water
    ("css swim > 40 km", "Leg 2: “40km” could be a leg of several sports: type the workout too"),
    (" > ".join(["ga 5"] * 10), "a multisport session has 2 to 9 legs, not 10")])
def test_an_error_names_its_leg(env, line, said):
    assert any(e.startswith(said) for e in errors(quick(env, line))), quick(env, line)["issues"]


def test_suggestions_are_for_the_leg_being_typed(env):
    line = "brick 1h + ea"
    q = quick(env, line)
    assert {s["label"] for s in q["suggestions"]} >= {"Easy run", "Easy + strides"}
    assert "Endurance" not in {s["label"] for s in q["suggestions"]}
    assert line[q["replace"]["start"]:q["replace"]["end"]] == "ea"
    q = quick(env, "brick en + 5", cursor=8)
    assert "Endurance" in {s["label"] for s in q["suggestions"]} and (q["replace"]["start"], q["replace"]["end"]) == (6, 8)


# ----------------------------------------------------------------------------- saved, refused, unchanged
def test_both_legs_are_saved_at_once(env):
    q = quick(env, "brick sst 1h15 + easy run 5 pm")
    keys = ("workout", "sport", "km", "duration", "overrides", "removed", "added")
    undone(env, lambda: put(env, [{"fields": {k: x[k] for k in keys if x[k] is not None}} for x in q["legs"]],
                            slot=q["legs"][0]["slot"]))
    assert [s for s, _ in legs_on(env, SAT)] == ["bike", "run"]


def test_an_ai_is_told_to_add_them_one_by_one(env):
    q = ok(env.post("/api/batch/preview", {"ops": [{"op": "add_session", "date": SAT, "text": "brick 1h + 5 km"}],
                                           "label": "x"}))
    assert "join_sessions" in json.dumps(q["refused"])


def test_a_workout_called_brick_comes_first(env):
    wo = ok(env.post("/api/workouts", {**next(w for w in ok(env.get("/api/workouts")) if w["id"] == env.ride), "id": "",
                                       "name": "Brick"}), 201)
    q = quick(env, "brick 1h")
    assert q["legs"] is None and q["fill"]["workout"] == wo["id"]
    assert legs(quick(env, "brick 1h > ga 5"))[0] == ("bike", wo["id"], "1:00")


def test_with_one_such_sport_they_are_unknown_words(env):
    p = ok(env.get("/api/profile"))
    ok(env.put("/api/profile", {**p, "sports": ["run", "strength"]}))
    assert "quick_add.unknown_head" in json.dumps(quick(env, "brick 1h + 5 km")["issues"])
    for line in ("brick 1h + 5 km", "ga 10 > ga 5"):
        q = quick(env, line)
        assert q["fill"] is None and q["legs"] is None and not [u for u in q["understood"] if u.get("leg")]
