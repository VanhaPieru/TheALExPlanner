"""WP17 M7 D4: a done strength session, set by set (docs/planned-vs-done.md#strength, #privacy;
``alex/sports/strength_done.py``).

**The sets are made up** (``made_up_sets``): nobody has read a real answer's values. The key names are those seen in one
(docs/garmin-format.md); the numbers, the unit of a weight and how the steps are numbered are invented.

1 sets on their lines; 2 sets that don't fit; 3 thin and odd answers; 4 weights; 5 names and loads of the plan; 6 what is
asked and kept; 7 an AI."""
import json

import pytest

pytest.importorskip("fastapi")
pytest.importorskip("httpx")

import fakes
from test_wp17_strength import senv, workout  # noqa: F401
from test_wp17_strength_garmin import garmin, get, ok, push, run_session  # noqa: F401

from alex import activities as A
from alex import planned_done as P
from alex.sports import get_sport
from alex.sports import strength_done as SD

FakeGarmin = fakes.FakeGarmin
STRENGTH = get_sport("strength")
DAY, AFTER = "2026-11-02", (2026, 11, 3)
#: What Garmin's answer has beside the numbers: never kept.
GUESS = {"startTime": "2026-11-02T17:31:07.0", "exercises": [{"category": "LUNGE", "name": "WATCH_GUESS", "probability": 71.9}]}


def made_up_sets(rows, rest=60, unit=1000.0, **extra):
    """MADE UP: Garmin's ``exerciseSets`` for ``rows`` of (step number, reps, seconds, kg), a rest after each but the last."""
    out = []
    for k, (step, reps, secs, *kg) in enumerate(rows):
        if k:
            out.append({"setType": "REST", "duration": float(rest), "repetitionCount": None, "weight": 0.0, "wktStepIndex": None,
                        "startTime": GUESS["startTime"], "exercises": []})
        out.append({"setType": "ACTIVE", "duration": float(secs), "repetitionCount": reps,
                    "weight": kg[0] * unit if kg and kg[0] is not None else None, "wktStepIndex": step, **GUESS, **extra})
    return out


def lifted(date, rows, minutes=40, sets=None, **kw):
    """A strength activity of the fake with made-up sets."""
    i = FakeGarmin.add_strength_activity(date, minutes=minutes, sets=len(rows), total_sets=2 * len(rows) - 1,
                                         reps=sum(r[1] or 0 for r in rows), **kw)
    FakeGarmin.A[i]["sets"] = made_up_sets(rows) if sets is None else sets
    return i


#: The session of planned-vs-done.md#strength: three lines of sets, one of them a hold per side, and a round of two
#: lines.
def lines(env):
    x = env.ids

    def line(bid, ex, sets, n, unit="reps", **kw):
        return {"id": bid, "kind": "exercise", "exercise": x[ex], **({"sets": sets} if sets else {}), "length": n, "unit": unit, **kw}
    return [line("b1", "step_up", 3, 8, load="20 kg"), line("b2", "plank", 2, 40, "s", per_side=True),
            line("b3", "straight_raise", 3, 12, per_side=True, load="backpack", note="slow down"),
            {"id": "b4", "kind": "repeat", "reps": 2, "blocks": [line("b5", "step_up", None, 10), line("b6", "straight_raise", None, 15)]}]


# the steps' numbers of that workout, both ways: a repeat after its children (fit), or before them (connect)
FIT = dict(step_up=0, side1=3, side2=4, calf=7, round_up=10, round_calf=11)
CONNECT = dict(step_up=1, side1=4, side2=5, calf=8, round_up=11, round_calf=12)
SESSION = [("step_up", 8, 30, 20), ("step_up", 8, 31, 20), ("step_up", 6, 28, 17.5),
           ("side1", 0, 40), ("side2", 0, 38), ("side1", 0, 40), ("side2", 0, 35),
           ("calf", 12, 25), ("calf", 12, 24), ("calf", 0, 26),
           ("round_up", 10, 30), ("round_calf", 15, 33), ("round_up", 9, 30), ("round_calf", 15, 33)]


def numbered(numbers, rows=SESSION):
    return [(numbers.get(s, s) if s is not None else None, *rest) for s, *rest in rows]


@pytest.fixture
def done(senv, clock):                                                                # noqa: F811
    """``done(rows, blocks)``: the record of a session of these lines, done with these sets."""
    def go(rows, blocks=None, date=DAY, pushed=True, **kw):
        w = ok(senv.post("/api/workouts", workout("", "Session", blocks or lines(senv))), 201)
        s = ok(senv.post("/api/calendar", {"id": "", "date": date, "sport": "strength", "workout": w["id"], "overrides": {},
                                           "removed": [], "added": []}), 201)
        if pushed:
            push(senv)
        clock.set(*AFTER)
        go.aid = lifted(date, rows, **kw)
        ok(senv.post("/api/activities/read", {"from": "2026-10-20"}))
        go.sid = s["id"]
        return go.record()
    go.record = lambda: ok(senv.get(f"/api/calendar/{go.sid}/planned-vs-done"))
    return go


def told(rec):
    return [(x.get("name", "other"), [s["reps"] if not x.get("planned", {}).get("s") else s["s"] for s in x["sets"]], x.get("of"))
            for x in rec["lines"]]


FULL = [("Step-up", [8, 8, 6], 3), ("Side plank", [40, 38, 40, 35], 4), ("Straight raise", [12, 12, None], 3),
        ("Step-up", [10, 9], 2), ("Straight raise", [15, 15], 2)]


# ----------------------------------------------------------------------------- 1 sets on their lines
@pytest.mark.parametrize("numbers", [FIT, CONNECT], ids=["fit", "connect"])
def test_the_sets_go_to_their_lines_and_rounds(done, numbers):
    r = done(numbered(numbers))
    assert (r["alignment"], r["steps"], r["laps"]) == ("lines", [], []) and told(r) == FULL
    assert [x["i"] for x in r["lines"]] == [0, 1, 2, 3, 4]
    assert r["lines"][0]["planned"] == {"sets": 3, "reps": 8, "per_side": True, "load": "20 kg", "load_kg": 20}
    assert r["lines"][1]["planned"] == {"sets": 2, "s": 40, "per_side": True}
    assert r["lines"][2]["planned"] == {"sets": 3, "reps": 12, "per_side": True, "load": "backpack"}
    assert r["done"]["sets"] == 14


def test_numbers_that_never_come_twice_are_the_steps_laid_out(done):
    """Each set has its own number: the place of its step in the workout with its rounds opened, rests counted."""
    r = done([(None, 1, 1)])
    at = [st["i"] for st in r["planned"]["steps"] if st["kind"] == "interval"]
    assert len(at) == 14
    FakeGarmin.A[done.aid]["sets"] = made_up_sets([(n, *x[1:]) for n, x in zip(at, SESSION)])
    r = refetch(done)
    assert told(r) == FULL
    FakeGarmin.A[done.aid]["sets"] = made_up_sets([(n, *x[1:]) for n, x in list(zip(at, SESSION)) if n != at[1]])
    assert told(refetch(done))[0] == ("Step-up", [8, 6], 3)                                  # the second one skipped


def refetch(done, env=None):
    env = env or done.env
    ok(env.post(f"/api/activities/{done.aid}/fetch"))
    return done.record()


@pytest.fixture(autouse=True)
def _env(request):
    if "done" in request.fixturenames:
        request.getfixturevalue("done").env = request.getfixturevalue("senv")


def test_a_skipped_set_moves_the_later_ones_up(done):
    rows = [x for k, x in enumerate(SESSION) if k != 1]
    r = done(numbered(FIT, rows))
    assert told(r)[0] == ("Step-up", [8, 6], 3) and told(r)[1:] == FULL[1:]


def test_a_line_left_out_and_sets_of_no_line(done):
    rows = [x for x in SESSION if x[0] not in ("side1", "side2")] + [(None, 15, 20)]
    r = done(numbered(FIT, rows))
    assert told(r)[1] == ("Side plank", [], 4)
    assert r["lines"][-1] == {"i": 5, "other": True, "sets": [{"reps": 15, "s": 20}]}


def test_a_warm_up_is_a_set_of_no_line_and_a_rest_never_one(done, senv):                       # noqa: F811
    blocks = [{"id": "b9", "kind": "step", "type": "Warm-up", "ends": "Time", "time": "5:00"}, *lines(senv)[:1]]
    r = done([(0, 0, 300), (1, 8, 30), (1, 8, 30), (1, 7, 30)], blocks)
    assert told(r) == [("Step-up", [8, 8, 7], 3), ("other", [None], None)]
    FakeGarmin.A[done.aid]["sets"] = made_up_sets([(1, 8, 30), (2, 8, 30), (2, 8, 30)])      # 2 is the rest
    assert refetch(done)["alignment"] == "sets_only"


# ----------------------------------------------------------------------------- 2 sets that don't fit
@pytest.mark.parametrize("rows", [[(None, 8, 30), (None, 8, 31)], [(77, 8, 30), (77, 8, 31)], [(0, 8, 30), (99, 8, 31)]],
                         ids=["no number", "another workout", "one number too many"])
def test_sets_that_fit_no_plan_are_listed_alone(done, rows):
    r = done(rows)
    assert r["alignment"] == "sets_only" and r["lines"] == [{"i": 0, "sets": [{"reps": 8, "s": 30}]},
                                                            {"i": 1, "sets": [{"reps": 8, "s": 31}]}]
    assert r["steps"] == r["laps"] == []


def test_two_readings_are_never_guessed_between(done, senv):                                   # noqa: F811
    """Lines without rests: the second numbers of two sets may be the second line's, or the first line's third round."""
    blocks = [{"id": f"b{k}", "kind": "exercise", "exercise": senv.ids[x], "sets": 3, "length": 8, "unit": "reps", "rest": "none"}
              for k, x in enumerate(("step_up", "straight_raise"))]
    assert done([(0, 8, 30), (2, 8, 30)], blocks)["alignment"] == "sets_only"
    FakeGarmin.A[done.aid]["sets"] = made_up_sets([(0, 8, 30), (0, 8, 30), (2, 8, 30)])
    assert told(refetch(done)) == [("Step-up", [8, 8], 3), ("Straight raise", [8], 3)]


def test_an_activity_no_session_took_lists_its_sets(senv, clock):                              # noqa: F811
    clock.set(*AFTER)
    aid = lifted(DAY, [(0, 8, 30), (0, 0, 45)])
    ok(senv.post("/api/activities/read", {"from": "2026-10-20"}))
    r = ok(senv.get(f"/api/activities/{aid}/record"))
    assert (r["alignment"], r["planned"], r["laps"]) == ("sets_only", None, [])
    assert [x["sets"][0] for x in r["lines"]] == [{"reps": 8, "s": 30}, {"reps": None, "s": 45}]


# ----------------------------------------------------------------------------- 3 thin and odd answers
def test_never_read_none_and_an_answer_of_another_shape(done, senv, monkeypatch):              # noqa: F811
    r = done(numbered(FIT))
    path = A.activity_path(senv.folder, done.aid)
    act = A.read_activity(senv.folder, done.aid)
    act.pop("sets")
    A.write_activity(senv.folder, done.aid, act)
    old = done.record()                                                   # read in full before the sets were kept
    assert "lines" not in old and old["done"]["detail"] == "full" and old["done"] == r["done"] and path.is_file()
    FakeGarmin.A[done.aid]["sets"] = None                                  # Garmin has none: the headline alone
    none = refetch(done)
    assert (none["lines"], none["steps"], none["laps"]) == ([], [], [])
    monkeypatch.setattr(FakeGarmin, "get_activity_exercise_sets", lambda self, i: ["what"])
    assert "lines" not in refetch(done)
    monkeypatch.setattr(FakeGarmin, "get_activity_exercise_sets", lambda self, i: (_ for _ in ()).throw(RuntimeError("500")))
    assert "lines" not in refetch(done)


@pytest.mark.parametrize("answer", [None, [], "x", 3, {}, {"exerciseSets": 3}, {"exerciseSets": {"a": 1}}])
def test_an_answer_of_another_shape_is_never_read(answer):
    assert SD.keep(answer) is None


def test_values_of_another_type_never_stop_the_page():
    odd = [{"setType": None, "duration": "40", "repetitionCount": 8.5, "weight": "20", "wktStepIndex": True},
           {"setType": 5, "duration": float("nan"), "repetitionCount": -3, "weight": -1, "wktStepIndex": 1.5},
           {"setType": "rest", "duration": 60}, {"setType": "ACTIVE", "duration": [1], "wktStepIndex": 10 ** 40}, 7, None, {}]
    kept = SD.keep({"exerciseSets": odd})
    assert len(kept) == 4
    got = STRENGTH.done_rows(None, {"sets": kept + ["x"], "summary": None})
    assert got == {"alignment": "sets_only", "lines": [{"i": k, "sets": [{"reps": None, "s": None}]} for k in range(3)]}
    assert SD.keep({"exerciseSets": None}) == [] and STRENGTH.done_rows(None, {"sets": []}) == {"lines": []}
    assert STRENGTH.done_rows(None, {"sets": None}) is None and STRENGTH.done_rows(None, {}) is None


def test_times_in_thousandths_are_told_in_seconds(done):
    rows = [(s, r, secs * 1000, *kg) for s, r, secs, *kg in SESSION]
    r = done(numbered(FIT, rows), sets=made_up_sets(numbered(FIT, rows), rest=60000))
    assert told(r) == FULL


def test_the_record_without_its_steps_has_no_lines(done, senv):                                # noqa: F811
    done(numbered(FIT))
    for steps in (True, False):
        (r,) = ok(senv.get("/api/planned-vs-done", params={"from": DAY, "to": DAY, "steps": steps}))["records"]
        assert ("lines" in r) is steps


# ----------------------------------------------------------------------------- 4 weights
def test_a_weight_of_an_unknown_unit_is_said_not_shown(done):
    assert SD.GARMIN_WEIGHT_KG is None                      # changes with the first real answer (garmin-format.md)
    r = done(numbered(FIT))
    assert r["lines"][0]["load_unknown"] is True and "load_unknown" not in r["lines"][2]
    assert not any("kg" in s for x in r["lines"] for s in x["sets"]) and "20000" not in json.dumps(r)


@pytest.mark.parametrize("kg, unit", [(0.001, 1000.0), (1, 1.0)], ids=["grams", "kilograms"])
def test_once_the_unit_is_known_what_is_on_this_pc_already_is_told(done, monkeypatch, kg, unit):
    done(numbered(FIT), sets=made_up_sets(numbered(FIT), unit=unit))
    monkeypatch.setattr(SD, "GARMIN_WEIGHT_KG", kg)
    r = done.record()                                                                          # no other request
    assert [s.get("kg") for s in r["lines"][0]["sets"]] == [20, 20, 17.5]
    assert not any("load_unknown" in x for x in r["lines"]) and "kg" not in r["lines"][2]["sets"][0]


# ----------------------------------------------------------------------------- 5 names and loads of the plan
def test_a_load_typed_in_pounds_or_in_words_is_told_as_typed(done, senv):                      # noqa: F811
    x = senv.ids
    blocks = [{"id": "b1", "kind": "exercise", "exercise": x["step_up"], "sets": 2, "length": 8, "unit": "reps", "load": "45 lb"},
              {"id": "b2", "kind": "exercise", "exercise": x["straight_raise"], "sets": 2, "length": 40, "unit": "m", "load": "red band"},
              {"id": "b3", "kind": "exercise", "exercise": x["straight_raise"], "sets": 1, "length": 1, "unit": "min", "note": "slow"},
              {"id": "b4", "kind": "exercise", "exercise": x["step_up"], "sets": 2}]
    r = done([(0, 8, 30)], blocks)
    planned = [x_["planned"] for x_ in r["lines"]]
    assert planned[0]["load"] == "45 lb" and planned[0]["load_kg"] == 20.412
    assert planned[1] == {"sets": 2, "m": 40, "load": "red band"}
    assert planned[2]["s"] == 60 and "load" not in planned[2]
    assert planned[3] == {"sets": 2, "per_side": True}


def test_a_day_without_garmin_or_with_a_deleted_exercise_still_tells_its_lines(done, senv):    # noqa: F811
    r = done(numbered(FIT), pushed=False)
    assert r["planned"]["source"] in ("frozen", "current") and told(r) == FULL
    ws = P.M.load_workspace(json.loads(senv.file_bytes()))
    ws.exercises = []
    e = next(x for x in ws.calendar if x.id == done.sid)
    rec = P.planned_vs_done(ws, e, P.dt.date(2026, 11, 3), activity=A.read_activity(senv.folder, done.aid))
    assert [x["sets"] for x in rec["lines"]] == [x["sets"] for x in r["lines"]] and all(x["name"] for x in rec["lines"])


# ----------------------------------------------------------------------------- 6 what is asked and kept
def test_strength_asks_for_six_requests_and_a_run_for_five(done, senv):                        # noqa: F811
    done(numbered(FIT))
    assert FakeGarmin.CALLS["get_activity_exercise_sets"] == 1
    assert ok(senv.post(f"/api/activities/{done.aid}/fetch"))["requests"] == 6
    run = FakeGarmin.add_structured_run("2026-11-01")
    ok(senv.post("/api/activities/read", {"from": "2026-10-20"}))
    assert ok(senv.post(f"/api/activities/{run}/fetch"))["requests"] == 5
    assert FakeGarmin.CALLS["get_activity_exercise_sets"] == 2 and "sets" not in A.read_activity(senv.folder, run)


def test_the_cache_keeps_five_numbers_of_a_set_and_no_guess(done, senv):                       # noqa: F811
    done(numbered(FIT), sets=made_up_sets(numbered(FIT), latitude=-61.5, note="PRIVATE"))
    act = A.read_activity(senv.folder, done.aid)
    assert len(act["sets"]) == 27 and all(set(x) <= set(SD.SET_KEYS) for x in act["sets"])
    text = json.dumps([act["sets"], done.record()["lines"]])
    assert not [w for w in ("WATCH_GUESS", "LUNGE", "17:31", "PRIVATE", "61.5") if w in text]


# ----------------------------------------------------------------------------- 7 an AI
HEAD = {"X-Alex-Client": "mcp; tests"}


@pytest.mark.parametrize("level", [2, 3])
def test_an_ai_gets_the_sets_and_the_plans_names_at_level_2_only(done, senv, monkeypatch, level):  # noqa: F811
    monkeypatch.setattr(SD, "GARMIN_WEIGHT_KG", 0.001)
    done(numbered(FIT, SESSION + [(None, 5, 20)]))

    def ai(**kw):
        return ok(senv.get("/api/activities/ai", params={"level": level, "from": DAY, "to": DAY, **kw}, headers=HEAD))
    out = ai(view="planned_vs_done", steps=True)
    (s,) = out["sessions"]
    assert s["alignment"] == "lines" and len(s["lines"]) == 6
    first, plank, calf = s["lines"][:3]
    assert first["sets"] == [{"reps": 8, "s": 30, "kg": 20}, {"reps": 8, "s": 31, "kg": 20}, {"reps": 6, "s": 28, "kg": 17.5}]
    assert first["planned"] == {"sets": 3, "reps": 8, "per_side": True, "load_kg": 20, **({"load": "20 kg"} if level == 2 else {})}
    assert [x.get("name") for x in s["lines"]] == ([*(x[0] for x in FULL), None] if level == 2 else
                                                   [*(f"line {k}" for k in range(1, 6)), None])
    assert s["lines"][-1] == {"i": 5, "other": True, "sets": [{"reps": 5, "s": 20}]}
    listed = ai(view="activities")["activities"]
    one = ok(senv.get("/api/activities/ai", params={"level": level, "view": "activity", "activity": listed[0]["id"]}, headers=HEAD))
    assert [x["sets"][0]["reps"] for x in one["lines"]][:3] == [8, 8, 6] and not any("name" in x for x in one["lines"])
    lines_ = json.dumps([s["lines"], one["lines"]])
    assert not [w for w in ("WATCH_GUESS", "slow down", "side 1") if w in lines_] and "slow down" not in json.dumps([out, one])
    assert ("backpack" in lines_) is ("Step-up" in lines_) is (level == 2) and calf["of"] == 3 and plank["sets"][0]["s"] == 40
