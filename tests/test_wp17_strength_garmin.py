"""WP17 M3a (docs/garmin-format.md#strength): strength workouts on Garmin and back, against the fake Garmin only (no
login, no network; a made-up exercise list).

1 the payload, field by field; 2 the reader: our payload and Garmin's answer give the same steps; 3 a push like a run's:
links, second push, changes, prune, remove, backup, restore, pull; 4 what is left out, and what it leaves alone;
5 the check after an upload; 6 done activities; 7 hostile input (list file, copy, paste)."""
import copy
import json
import time
from pathlib import Path

import pytest

import fakes
from test_wp17_strength import (ENTRIES, FakeSite, entry, line, list_body, senv, session,  # noqa: F401
                                strength_ws, workout)

from alex import activities as A
from alex import garmin as G
from alex import garmin_exercises as GX
from alex import garmin_sync as GS
from alex import garmin_tools as GT
from alex import model as M
from alex.engine import Engine
from alex.sports import get_sport, strength_paste
from alex.store import ChangeOp, Patch

FakeGarmin = fakes.FakeGarmin
FIXTURES = Path(__file__).resolve().parent / "fixtures" / "garmin"
KNOWN = {(c, k) for c, items in ENTRIES.items() for k in items}
STRENGTH = get_sport("strength")


@pytest.fixture(autouse=True)
def garmin(monkeypatch, tmp_path):
    fakes.install()
    FakeGarmin.reset()
    FakeGarmin.KNOWN_EXERCISES = KNOWN
    GS.reset()
    monkeypatch.setattr(G, "PAUSE", 0)
    tokens = tmp_path / "tokens"
    tokens.mkdir()
    (tokens / GS.TOKEN_FILE).write_text("{}", encoding="utf-8")
    monkeypatch.setenv(GS.TOKENSTORE_ENV, str(tokens))
    yield
    FakeGarmin.reset()
    GS.reset()


def ok(r, code=200):
    assert r.status_code == code, r.text
    return r.json()


def dry(env, action="push", **body):
    return ok(env.post("/api/garmin/dry-run", {"action": action, **body}))


def execute(env, d, action="push"):
    return ok(env.client.post(f"/api/garmin/{action}", json={"dry_run_id": d["dry_run_id"]},
                              headers={"If-Match": env.etag()}))


def push(env):
    d = dry(env)
    return d, execute(env, d)


def get(env, eid):
    return next(e for e in env.calendar() if e["id"] == eid)


def status(env):
    return ok(env.get("/api/garmin/status"))


def match_hops(env):
    """"Small hops" with the category's general entry: the Circuit workout can be sent."""
    x = ok(env.get(f"/api/exercises/{env.ids['hops']}"))
    ok(env.put(f"/api/exercises/{x['id']}", {**{k: x.get(k) for k in ("id", "name", "sport")},
                                             "garmin": {"category": "PLYO"}}))


def run_session(env, date, name="Easy"):
    have = next((w for w in ok(env.get("/api/workouts")) if w["name"] == name), None)
    if have is None:
        have = ok(env.post("/api/workouts", {
            "id": "", "name": name, "sport": "run", "type": ok(env.get("/api/types"))[0]["key"], "name_pattern": name,
            "description": "", "fill_min_km": None, "halfway": False,
            "blocks": [{"id": "b1", "kind": "step", "type": "Run", "ends": "Fill", "target": "none"}]}), 201)
    return ok(env.post("/api/calendar", {"id": "", "date": date, "sport": "run", "workout": have["id"], "km": 5,
                                         "overrides": {}, "removed": [], "added": []}), 201)


def payload_of(ws, wid):
    e = Engine(ws)
    day = e.resolve_day(entry(wid))
    return e.payload(day)[0]


def steps_of(p):
    return p["workoutSegments"][0]["workoutSteps"]


def matched_ws():
    ws = strength_ws()
    next(x for x in ws.exercises if x.id == "hops").garmin = M.GarminExercise(category="PLYO")
    return ws


# ----------------------------------------------------------------------------- 1 the payload
def brief(st):
    """A step in short: what Garmin acts on."""
    if st["type"] == "RepeatGroupDTO":
        return (st["numberOfIterations"], bool(st.get("skipLastRestStep")), [brief(s) for s in st["workoutSteps"]])
    out = {"step": st["stepType"]["stepTypeKey"], "end": st["endCondition"]["conditionTypeKey"],
           "value": st.get("endConditionValue"), "note": st.get("description")}
    out.update({k: st[k] for k in ("category", "exerciseName", "weightValue") if k in st})
    return {k: v for k, v in out.items() if v is not None or k == "exerciseName"}


def test_the_payload_of_sets():
    p = payload_of(strength_ws(), "wo_a")
    assert p["sportType"] == p["workoutSegments"][0]["sportType"] == {
        "sportTypeId": 5, "sportTypeKey": "strength_training", "displayOrder": 3}
    assert len(p["workoutSegments"]) == 1 and p["estimatedDurationInSecs"] > 0 and "[ALEX:" in p["description"]
    steps = [brief(s) for s in steps_of(p)]
    rest = {"step": "rest", "end": "lap.button"}
    assert steps[0] == (2, False, [{"step": "interval", "end": "reps", "value": 10, "category": "LUNGE",
                                    "exerciseName": "LUNGE", "note": "Split squat · each side"}, rest])
    assert steps[1][2][0]["note"] == "each side"                     # Garmin's own name: not said twice
    weighted = steps_of(p)[5]["workoutSteps"][0]
    assert weighted["weightValue"] == 20.0 and weighted["weightUnit"] == {
        "unitId": 8, "unitKey": "kilogram", "factor": 1000.0}
    hold = {"step": "interval", "end": "time", "value": 30, "category": "PLANK", "exerciseName": "SIDE_PLANK"}
    assert steps[6] == (2, True, [{**hold, "note": "side 1"}, {**hold, "note": "side 2"}, rest])


def test_the_payload_of_rounds_a_general_entry_pounds_and_the_cut_note():
    ws = matched_ws()
    first, rounds, plank_1, plank_2, last = steps_of(payload_of(ws, "wo_c"))[:5]
    assert brief(first) == {"step": "warmup", "end": "time", "value": 300, "note": "easy bike"}
    n, skip, (squat, hops, rest) = brief(rounds)
    assert (n, skip) == (3, False) and squat["value"] == 10
    assert hops == {"step": "interval", "end": "lap.button", "category": "PLYO", "exerciseName": None,
                    "note": "Small hops · 20 m"}
    assert rest == {"step": "rest", "end": "time", "value": 60}
    assert (brief(plank_1)["value"], brief(plank_2)["value"]) == (60, 60) and brief(last)["step"] == "cooldown"
    assert payload_of(ws, "wo_c")["estimatedDurationInSecs"] == 1800                      # the typed duration
    assert "category" not in first and "category" not in last
    ws.workouts[0].blocks = [M.from_dict(M.Block, line("b1", "bridge", 1, 8, load="45 lb", note="x" * 300))]
    (st,) = steps_of(payload_of(ws, "wo_a"))
    assert st["weightValue"] == pytest.approx(20.412, abs=0.001) and len(st["description"]) == 200


def test_every_field_we_send_is_one_garmin_writes_the_same_way():
    """Against a workout made on Garmin's website: no unknown field, and each id goes with its key as there."""
    real = json.loads((FIXTURES / "strength_training.json").read_text(encoding="utf-8"))

    def walk(steps):
        for s in steps:
            yield s
            yield from walk(s.get("workoutSteps") or [])
    theirs = list(walk(steps_of(real)))
    keys = {t: set().union(*(s for s in theirs if s["type"] == t)) for t in ("ExecutableStepDTO", "RepeatGroupDTO")}
    pairs = {(name, s[name][f"{word}Id"]): s[name][f"{word}Key"] for s in theirs
             for name, word in (("stepType", "stepType"), ("endCondition", "conditionType"),
                                ("targetType", "workoutTargetType")) if s.get(name)}
    pairs.update({("stepType", 2): "cooldown"})
    for wid in ("wo_a", "wo_c"):
        for s in walk(steps_of(payload_of(matched_ws(), wid))):
            assert set(s) <= keys[s["type"]], set(s) - keys[s["type"]]
            for name, word in (("stepType", "stepType"), ("endCondition", "conditionType"),
                               ("targetType", "workoutTargetType")):
                if s.get(name):
                    assert pairs[(name, s[name][f"{word}Id"])] == s[name][f"{word}Key"]


# ----------------------------------------------------------------------------- 2 the reader
def plain(steps):
    return [M.to_dict(s) for s in steps]


@pytest.mark.parametrize("wid", ["wo_a", "wo_c"])
def test_our_payload_and_garmins_answer_read_the_same(wid):
    p = payload_of(matched_ws(), wid)
    ours = plain(STRENGTH.normalise_garmin_steps(p))
    assert ours == plain(STRENGTH.normalise_garmin_steps(fakes.as_garmin_stores(p, KNOWN)))
    assert STRENGTH.garmin_lost(p, fakes.as_garmin_stores(p, KNOWN)) == []


@pytest.mark.parametrize("name", ["strength_training", "strength_training_library"])
def test_a_workout_the_app_did_not_write_reads_and_goes_round(name):
    real = json.loads((FIXTURES / f"{name}.json").read_text(encoding="utf-8"))
    steps = STRENGTH.normalise_garmin_steps(real)
    assert steps and STRENGTH._work(steps)
    for s in STRENGTH._work(steps):
        assert s.exercise is None or s.exercise.key != ""
    assert plain(GT.norm_steps(real)) == plain(steps)                      # the account tab and backups read it so too
    # what Garmin's site leaves behind on a warm-up or a rest is no exercise, and no weight
    assert all(s.exercise is None and s.weight_kg is None for s in steps if s.step_type in ("warmup", "rest", "cooldown"))


def test_nested_repeats_and_empty_values():
    inner = {"type": "RepeatGroupDTO", "numberOfIterations": 2, "skipLastRestStep": None, "workoutSteps": [
        {"type": "ExecutableStepDTO", "stepType": {"stepTypeId": 3, "stepTypeKey": "interval"},
         "endCondition": {"conditionTypeId": 10, "conditionTypeKey": "reps"}, "endConditionValue": 8.0,
         "targetType": None, "category": "SQUAT", "exerciseName": "", "weightValue": -1.0, "weightUnit": None}]}
    outer = {"type": "RepeatGroupDTO", "numberOfIterations": 3, "workoutSteps": [inner]}
    (s,) = STRENGTH.normalise_garmin_steps({"workoutSegments": [{"workoutSteps": [outer]}]})
    (work,) = s.steps[0].steps
    assert (s.count, s.steps[0].count) == (3, 2) and work.exercise == M.GarminExercise(category="SQUAT", key=None)
    assert work.weight_kg is None and not s.steps[0].skip_last


# ----------------------------------------------------------------------------- 3 a push, like a run's
def test_a_first_push_sends_strength_and_runs_and_the_next_has_nothing_to_do(senv):
    match_hops(senv)
    a, c, r = session(senv, "Strength A"), session(senv, "Circuit", "2026-11-04"), run_session(senv, "2026-11-02")
    d, res = push(senv)
    assert d["counts"]["create"] == 3 and d["backup_first"] and res["errors"] == [] and res["backup_file"]
    assert sorted(w["workoutName"] for w in FakeGarmin.W.values())[-1] == "ALEX · Strength A"
    links = [get(senv, x["id"])["garmin"] for x in (a, c, r)]
    assert all(g["workout_id"] in FakeGarmin.W and g["calendar_item_id"] in FakeGarmin.C for g in links)
    assert "exercise" in json.dumps(links[0]["pushed_snapshot"])
    assert status(senv)["pending_changes"] == 0 and "left_out" not in status(senv)
    again = dry(senv)
    assert again["nothing_to_do"], again["rows"]
    assert FakeGarmin.CALLS["get_workout_by_id"] <= 6                       # one read back per strength workout


def test_renaming_an_exercise_changes_the_note_and_the_next_push_updates_the_workout(senv):
    a = session(senv, "Strength A")
    push(senv)
    before = get(senv, a["id"])["garmin"]["workout_id"]
    x = ok(senv.get(f"/api/exercises/{senv.ids['split_squat']}"))
    ok(senv.put(f"/api/exercises/{x['id']}", {**{k: x[k] for k in ("id", "sport", "garmin", "per_side")},
                                              "name": "Bulgarian squat"}))
    assert status(senv)["pending_changes"] == 1
    d, res = push(senv)
    assert d["counts"]["update"] == 1 and d["counts"]["create"] == 0 and res["errors"] == []
    assert get(senv, a["id"])["garmin"]["workout_id"] == before
    assert "Bulgarian squat · each side" in json.dumps(FakeGarmin.W[before], ensure_ascii=False)
    assert ok(senv.post("/api/undo")) is not None and status(senv)["pending_changes"] == 1


def test_moved_and_removed_on_garmin_prune_and_remove(senv):
    a, b = session(senv, "Strength A"), session(senv, "Strength A", "2026-11-09")
    push(senv)
    FakeGarmin.move_item(get(senv, a["id"])["garmin"]["calendar_item_id"], "2026-11-03")
    FakeGarmin.remove_item(get(senv, b["id"])["garmin"]["calendar_item_id"])
    pull = ok(senv.post("/api/garmin/pull", {}))
    assert {c["entry"] for c in pull["changes"]} == {a["id"], b["id"]}
    ok(senv.client.post("/api/garmin/pull/apply", headers={"If-Match": senv.etag()}, json={
        "pull_id": pull["pull_id"], "decisions": [{"key": c["key"], "action": c["proposed"]} for c in pull["changes"]]}))
    assert get(senv, a["id"])["date"] == "2026-11-03" and dry(senv)["counts"]["schedule"] in (0, 1)
    push(senv)
    assert dry(senv, "prune")["counts"]["delete"] == 0
    d = dry(senv, "remove", future_only=True)
    assert d["counts"]["delete"] == 1
    execute(senv, d, "remove")
    assert not FakeGarmin.W and not get(senv, a["id"]).get("garmin")


def test_backup_delete_and_restore_bring_the_exercises_back(senv):
    session(senv, "Strength A")
    push(senv)
    (wid,) = FakeGarmin.W
    FakeGarmin.DETAIL_IDS = True
    before = plain(STRENGTH.normalise_garmin_steps(FakeGarmin.W[wid]))
    ok(senv.post("/api/garmin/library/refresh", {}))
    d = ok(senv.post("/api/garmin/delete/dry-run", {"ids": [wid], "include_garmin_managed": []}))
    file = ok(senv.post("/api/garmin/delete", {"dry_run_id": d["dry_run_id"]}))["backup_file"]
    assert not FakeGarmin.W
    r = ok(senv.post("/api/garmin/restore/dry-run", {"file": file, "ids": [wid]}))
    ok(senv.post("/api/garmin/restore", {"dry_run_id": r["dry_run_id"]}))
    (new,) = FakeGarmin.W.values()
    assert plain(STRENGTH.normalise_garmin_steps(new)) == before


def test_a_frozen_day_keeps_its_exercises_when_the_workout_and_the_exercise_change(senv, clock):
    a = session(senv, "Strength A")
    push(senv)
    sent = plain(STRENGTH.normalise_garmin_steps(next(iter(FakeGarmin.W.values()))))
    clock.set(2026, 11, 10)
    assert get(senv, a["id"])["frozen"] is True
    x = ok(senv.get(f"/api/exercises/{senv.ids['split_squat']}"))
    ok(senv.put(f"/api/exercises/{x['id']}", {"id": x["id"], "name": "Other", "sport": "strength"}))
    ws = M.load_workspace(senv.ws())
    from alex.exports import rendered_days
    ((_d, payload, _v, frozen),) = rendered_days(ws)
    assert frozen and plain(STRENGTH.normalise_garmin_steps(payload)) == sent
    d = dry(senv)
    assert d["nothing_to_do"] and "left_out" not in d["counts"] and len(FakeGarmin.W) == 1


def shown(env, eid):
    """What the calendar, This week and the print read of a session, its week's row and its .ics event."""
    r = next(e for e in ok(env.get("/api/calendar", params={"resolved": "true"})) if e["id"] == eid)
    week = ok(env.get("/api/weeks", params={"from": r["date"], "to": r["date"]}))[0]
    (row,) = [s for s in week["sports"] if s["sport"] == "strength"]
    ics = env.get("/api/export/ics").text.replace("\r\n ", "")
    event = ics[ics.index("SUMMARY:Strength A"):]
    return {"lines": r["lines"], "duration": r["duration_s"], "type": r["type"], "week": row["time_sec"],
            "event": event[:event.index("END:VEVENT")]}


def edit_workout(env):
    w = next(w for w in env.ws()["workouts"] if w["id"] == env.wid["Strength A"])
    w["blocks"], w["description"], w["duration"] = w["blocks"][:1], "New words", None
    ok(env.put(f"/api/workouts/{w['id']}", w))


def rename_exercise(env):
    x = ok(env.get(f"/api/exercises/{env.ids['split_squat']}"))
    ok(env.put(f"/api/exercises/{x['id']}", {**{k: x[k] for k in ("id", "sport", "garmin", "per_side")}, "name": "Other"}))


def change_rest(env):
    ok(env.put("/api/settings", {**ok(env.get("/api/settings")), "rest_between_sets": "1:00"}))


@pytest.mark.parametrize("pushed", [True, False])
@pytest.mark.parametrize("change", [edit_workout, rename_exercise, change_rest])
def test_a_past_session_keeps_its_lines_time_type_and_text(senv, clock, change, pushed):
    """The review's I1: a pushed day kept only its steps, so the first change of its workout, one of its exercises or the
    default rest emptied it."""
    w = next(w for w in senv.ws()["workouts"] if w["id"] == senv.wid["Strength A"])
    ok(senv.put(f"/api/workouts/{w['id']}", {**w, "description": "Old words"}))
    a = session(senv, "Strength A", "2026-10-23", duration="0:40")
    if pushed:
        push(senv)
    clock.set(2026, 10, 26)
    before = shown(senv, a["id"])
    snap = get(senv, a["id"])["frozen_snapshot"]
    assert len(before["lines"]) == 7 and before["duration"] == before["week"] == 2400 and before["type"] == "strength"
    assert snap["lines"] == before["lines"] and "Old words" in before["event"] and "40 min" in before["event"]
    change(senv)
    assert shown(senv, a["id"]) == before


@pytest.mark.parametrize("typed", [None, "0:40"])
def test_a_past_session_frozen_without_its_lines_reads_them_from_what_was_pushed(senv, clock, typed):
    """Its workout had changed between the push and the day after, and its link is one of before the bike's fix pack (it
    kept the steps only): only the steps the watch had are known."""
    a = session(senv, "Strength A", "2026-10-23", duration=typed)
    push(senv)
    old = M.to_dict(next(e for e in senv.state.require_store().workspace().calendar if e.id == a["id"]))
    link = old["garmin"]["pushed_snapshot"]
    assert link.pop("lines") and link.pop("duration_s") and link.pop("type") == "strength"
    old["garmin"]["pushed_snapshot"] = {k: link[k] for k in ("date", "name", "steps")}
    senv.state.require_store().apply_change(ChangeOp("push", [Patch(("calendar", a["id"]), None, old)]), origin="system")
    before = shown(senv, a["id"])
    edit_workout(senv)
    clock.set(2026, 10, 26)
    after = shown(senv, a["id"])
    assert get(senv, a["id"])["frozen_snapshot"]["lines"] is None
    assert {k: after[k] for k in ("lines", "duration", "week", "type")} == {k: before[k] for k in
                                                                            ("lines", "duration", "week", "type")}
    record = ok(senv.get("/api/planned-vs-done", params={"from": "2026-10-19", "to": "2026-10-25"}))
    assert f'"duration_s_estimate": {int(before["duration"])}' in json.dumps(record)
    rename_exercise(senv)                                   # the name of then isn't in My exercises any more
    assert shown(senv, a["id"])["lines"][0] == "Lunge 2×10/side · Split squat"


def test_the_steps_of_a_round_read_back_as_lines_and_time():
    ws = matched_ws()
    e = Engine(ws)
    for wid in ("wo_a", "wo_c"):
        day = e.resolve_day(entry(wid))
        payload, _version, _summary = e.payload(day)
        steps = STRENGTH.normalise_garmin_steps(payload)
        assert STRENGTH.lines_from_norm(ws, steps) == STRENGTH.event_lines(day)
        assert STRENGTH.seconds_from_norm(steps) == STRENGTH.estimate_seconds(day)
    assert STRENGTH.lines_from_norm(ws, []) == [] and STRENGTH.seconds_from_norm([]) == 0


def test_a_past_run_keeps_its_day_and_no_key_of_the_lines(senv, clock):
    r = run_session(senv, "2026-10-23")
    push(senv)
    clock.set(2026, 10, 26)
    ok(senv.get("/api/calendar"))
    saved = next(e for e in json.loads(senv.file_bytes())["calendar"] if e["id"] == r["id"])["frozen_snapshot"]
    assert set(saved) == {"frozen_at", "name", "km", "hash", "steps", "summary", "description", "type", "duration_s",
                          "quality"}


def test_the_account_tab_names_the_exercises(senv):
    match_hops(senv)
    session(senv, "Circuit")
    push(senv)
    (wid,) = FakeGarmin.W
    d = ok(senv.post(f"/api/garmin/library/{wid}/read"))
    assert {"category": "LUNGE", "key": "LUNGE", "name": "Lunge"} in d["exercises"]          # no copy: the key's words
    ok(senv.post("/api/exercise-catalogue/read", {}))
    fr = ok(senv.get(f"/api/garmin/library/{wid}", params={"lang": "fr"}))["exercises"]
    assert {"category": "PLANK", "key": "SIDE_PLANK", "name": "Planche latérale"} in fr
    assert {"category": "PLYO", "key": None, "name": "Plyo"} in fr
    run_session(senv, "2026-11-05")
    push(senv)
    run = next(i for i, w in FakeGarmin.W.items() if "Easy" in w["workoutName"])
    assert "exercises" not in ok(senv.post(f"/api/garmin/library/{run}/read"))


def test_a_weight_in_pounds_reads_as_kilograms():
    p = payload_of(matched_ws(), "wo_a")
    step = next(c for s in steps_of(p) for c in s.get("workoutSteps") or [s] if c.get("weightValue"))
    assert step["weightValue"] == 20
    step["weightValue"], step["weightUnit"] = 45.0, {"unitId": 9, "unitKey": "pound", "factor": 453.59237}
    kg = [c.weight_kg for s in STRENGTH.normalise_garmin_steps(p) for c in s.steps or [s] if c.weight_kg]
    assert kg == [20.412]


# ----------------------------------------------------------------------------- 4 what is left out
def left(d):
    return {r["entry"]: r for r in d["rows"] if r["op"] == "left_out"}


def test_an_unmatched_exercise_leaves_out_its_session_only_and_garmin_keeps_what_it_had(senv):
    match_hops(senv)
    c, r = session(senv, "Circuit"), run_session(senv, "2026-11-03")
    push(senv)
    kept = copy.deepcopy(FakeGarmin.W), copy.deepcopy(FakeGarmin.C)
    x = senv.ids["hops"]
    ok(senv.put(f"/api/exercises/{x}", {"id": x, "name": "Small hops", "sport": "strength"}))
    d = dry(senv)
    row = left(d)[c["id"]]
    why = row["params"]["why"]                              # and that what was sent before stays there
    assert row["code"] == "garmin_sync.left_out.stays" and row["params"]["date"] == "2026-11-02"
    assert why["code"] == "strength.no_garmin_exercise" and why["params"] == {"names": "Small hops"}
    assert "Small hops" in row["message"] and d["counts"]["left_out"] == 1
    assert all(d["counts"][k] == 0 for k in ("create", "update", "delete", "schedule", "unschedule"))
    assert [p["entry"] for p in status(senv)["left_out"]] == [c["id"]] and status(senv)["pending_changes"] == 0
    assert dry(senv, "prune")["counts"]["delete"] == 0
    # renamed as well, moved, and a new run beside it: the run goes, the rest stays as it is
    ok(senv.put(f"/api/workouts/{senv.wid['Circuit']}", {**next(
        w for w in senv.ws()["workouts"] if w["id"] == senv.wid["Circuit"]), "name": "Loop"}))
    run_session(senv, "2026-11-04", "Other run")
    d, res = push(senv)
    assert res["done"] == {"created": 1, "scheduled": 1, "linked": 1} and res["errors"] == []
    assert all(FakeGarmin.W[i] == w for i, w in kept[0].items()) and all(FakeGarmin.C[i] == v for i, v in kept[1].items())
    assert dry(senv, "prune")["counts"]["delete"] == 0
    assert get(senv, c["id"])["garmin"]["workout_id"] in kept[0] and get(senv, r["id"])["garmin"]


def test_the_cleanup_takes_a_past_strength_workout_but_not_a_left_out_sessions(senv, clock):
    """D-W149: "Strength A" is over for more than the grace days; "Circuit" too on Garmin, but its session was moved ahead
    in the app and can't be sent, so what Garmin has for it stays."""
    match_hops(senv)
    ok(senv.put("/api/settings", {**ok(senv.get("/api/settings")), "garmin_cleanup": True}))
    a, c = session(senv, "Strength A", "2026-11-03"), session(senv, "Circuit", "2026-11-03")
    run_session(senv, "2026-12-15")
    push(senv)
    a, c = (get(senv, x["id"])["garmin"]["workout_id"] for x in (a, c))
    moved = {**get(senv, next(e["id"] for e in senv.calendar() if e["workout"] == senv.wid["Circuit"])),
             "date": "2026-12-20"}
    ok(senv.put(f"/api/calendar/{moved['id']}", moved))
    x = senv.ids["hops"]
    ok(senv.put(f"/api/exercises/{x}", {"id": x, "name": "Small hops", "sport": "strength"}))
    clock.set(2026, 12, 1)
    d = dry(senv)
    deletes = {r["workout_id"]: r["reason"] for r in d["rows"] if r["op"] == "delete"}
    assert deletes == {a: "cleanup"} and moved["id"] in left(d)
    assert execute(senv, d)["errors"] == [] and a not in FakeGarmin.W and c in FakeGarmin.W


def test_a_pair_garmins_list_lacks_is_left_out_only_when_there_is_a_copy(senv):
    a = session(senv, "Strength A")
    x = ok(senv.get(f"/api/exercises/{senv.ids['bridge']}"))
    ok(senv.put(f"/api/exercises/{x['id']}", {"id": x["id"], "name": "Bridge", "sport": "strength",
                                              "garmin": {"category": "HIP_RAISE", "key": "NO_SUCH_KEY"}}))
    assert not left(dry(senv))
    ok(senv.post("/api/exercise-catalogue/read", {}))
    row = left(dry(senv))[a["id"]]
    assert row["code"] == "strength.not_in_garmin_list" and row["params"] == {"names": "Bridge"}
    assert status(senv)["left_out"][0]["code"] == row["code"]


def test_two_days_of_one_name_send_the_first_and_never_stop_a_run(senv):
    drop = {"removed": ["b7"]}
    a, b = session(senv, "Strength A"), session(senv, "Strength A", "2026-11-04")
    base = {k: v for k, v in b.items() if k not in ("garmin", "from_plan")}
    ok(senv.put(f"/api/calendar/{a['id']}", {**base, "id": a["id"], "date": a["date"], **drop}))
    ok(senv.put(f"/api/calendar/{b['id']}", {**base, "removed": ["b6"]}))
    run_session(senv, "2026-11-04")
    d = dry(senv)
    assert list(left(d)) == [b["id"]] and left(d)[b["id"]]["code"] == "garmin_sync.left_out.same_name"
    assert d["counts"]["create"] == 2
    assert [x["entry"] for x in status(senv)["left_out"]] == [b["id"]] and status(senv)["pending_changes"] == 2
    export = ok(senv.get("/api/export/garmin.json"))
    assert len(export["workouts"]) == 2 and [s["date"] for s in export["schedule"]] == ["2026-11-02", "2026-11-04"]


def test_a_strength_name_never_takes_a_runs(senv):
    s = session(senv, "Strength A", slot="am")                    # before the run, and named like it
    run_session(senv, "2026-11-02", "Easy")
    ok(senv.put(f"/api/workouts/{senv.wid['Strength A']}", {**next(
        w for w in senv.ws()["workouts"] if w["id"] == senv.wid["Strength A"]), "name": "Easy"}))
    assert {e["name"] for e in ok(senv.get("/api/calendar", params={"resolved": "true"}))} == {"ALEX · Easy"}
    d = dry(senv)
    assert list(left(d)) == [s["id"]] and d["counts"]["create"] == 1
    assert status(senv)["pending_changes"] == 1 and status(senv)["left_out"][0]["entry"] == s["id"]


def broken(env, eid):
    """The session's workout names an exercise that isn't there (an old file, a hand edit): it can't be built."""
    ws = env.state.store.workspace()
    e = next(e for e in ws.calendar if e.id == eid)
    wo = copy.deepcopy(next(w for w in ws.workouts if w.id == e.workout))
    wo.blocks[0].exercise = "gone"
    from alex.ops import Patch
    from alex.store import ChangeOp
    env.state.store.apply_change(ChangeOp("break", [Patch(("workouts", wo.id), None, M.to_dict(wo))]), origin="system")


def test_a_strength_session_that_cannot_be_built_stops_no_push_export_freeze_or_undo(senv, clock):
    a = session(senv, "Strength A")
    push(senv)
    r = run_session(senv, "2026-11-02")
    broken(senv, a["id"])
    d = dry(senv)
    assert "gone" in left(d)[a["id"]]["message"] and d["counts"]["create"] == 1 and d["counts"]["delete"] == 0
    assert status(senv)["pending_changes"] == 1 and status(senv)["left_out"][0]["entry"] == a["id"]
    execute(senv, d)
    assert len(FakeGarmin.W) == 2 and get(senv, r["id"])["garmin"]
    assert "Easy" in senv.get("/api/export/ics").text and len(ok(senv.get("/api/export/garmin.json"))["workouts"]) == 1
    assert ok(senv.get("/api/weeks")) and senv.get("/api/validate").status_code == 200
    note = run_session(senv, "2026-11-05")
    assert senv.post("/api/undo").status_code == 200 and note["id"] not in {e["id"] for e in senv.calendar()}
    clock.set(2026, 11, 10)
    assert get(senv, r["id"])["frozen"] is True


@pytest.mark.parametrize("change, left_out", [
    ({"length": 1e308, "unit": "min"}, True), ({"load": "1" * 400 + " kg"}, False)], ids=["amount", "weight"])
def test_an_absurd_amount_or_weight_stops_no_push_and_no_export(senv, change, left_out):
    """1e308 minutes were an endless time, and 400 digits of kilograms no number a file can hold: both stopped the runs."""
    run_session(senv, "2026-11-03")
    w = ok(senv.post("/api/workouts", {
        "id": "", "name": "Absurd", "sport": "strength", "type": "strength", "name_pattern": "", "description": "",
        "fill_min_km": None, "halfway": False,
        "blocks": [{"id": "b1", "kind": "exercise", "exercise": senv.ids["step_up"], **change}]}), 201)
    e = ok(senv.post("/api/calendar", {"id": "", "date": "2026-11-05", "sport": "strength", "workout": w["id"],
                                       "overrides": {}, "removed": [], "added": []}), 201)
    status(senv)
    names = ok(senv.get("/api/export/garmin.json"))["workouts"]
    assert "Easy" in senv.get("/api/export/ics").text and len(names) == (1 if left_out else 2)
    d, res = push(senv)
    assert (e["id"] in left(d)) is left_out and d["counts"]["create"] == len(names) and res["errors"] == []


def become_circuit(env, e):
    """A run's session changed to the strength workout that can't be sent."""
    ok(env.put(f"/api/calendar/{e['id']}", {**get(env, e["id"]), "workout": env.wid["Circuit"], "sport": "strength",
                                            "km": None}))


def edit_easy(env):
    w = next(w for w in env.ws()["workouts"] if w["name"] == "Easy")
    ok(env.put(f"/api/workouts/{w['id']}", {**w, "blocks": [{**w["blocks"][0], "note": "relaxed"}]}))


def test_a_run_uses_the_workout_a_left_out_session_was_linked_to_when_it_is_the_same(senv):
    """The review's minor 1: it was uploaded a second time under the same name."""
    a = run_session(senv, "2026-10-26")
    push(senv)
    b = run_session(senv, "2026-10-28")
    become_circuit(senv, a)
    d, res = push(senv)
    assert d["counts"]["create"] == d["counts"]["update"] == d["counts"]["unschedule"] == d["counts"]["delete"] == 0
    assert len(FakeGarmin.W) == 1 and res["errors"] == []
    assert sorted(c["date"] for c in FakeGarmin.C.values()) == ["2026-10-26", "2026-10-28"]
    row = left(d)[a["id"]]
    assert row["code"] == "garmin_sync.left_out.stays" and row["params"]["why"]["code"] == "strength.no_garmin_exercise"
    assert "ALEX · Easy" in row["message"] and "2026-10-26" in row["message"] and "Small hops" in row["message"]
    assert dry(senv)["nothing_to_do"] and get(senv, b["id"])["garmin"]["workout_id"] in FakeGarmin.W


def test_a_run_already_on_the_shared_workout_is_not_scheduled_twice(senv):
    """As after a push that stopped before the plan kept the run's link."""
    a = run_session(senv, "2026-10-26")
    push(senv)
    (item,) = FakeGarmin.C.values()
    FakeGarmin.C[999] = {**item, "id": 999, "date": "2026-10-28"}
    run_session(senv, "2026-10-28")
    become_circuit(senv, a)
    counts = dry(senv)["counts"]
    assert counts["schedule"] == counts["unschedule"] == counts["create"] == 0 and counts["already_right"] == 1


def test_another_version_never_takes_the_workout_of_a_left_out_session(senv):
    a = run_session(senv, "2026-10-26")
    push(senv)
    kept = copy.deepcopy(FakeGarmin.W)
    run_session(senv, "2026-10-28")
    become_circuit(senv, a)
    edit_easy(senv)
    d, _res = push(senv)
    assert d["counts"]["create"] == 1 and all(FakeGarmin.W[i] == w for i, w in kept.items())


def test_a_workout_a_run_still_uses_is_updated_beside_a_left_out_session(senv):
    """Two runs share a Garmin workout and one becomes a strength session that can't be sent: the other run's workout is
    still its own, and the left-out day keeps its entry on Garmin's calendar."""
    a, b = run_session(senv, "2026-10-26"), run_session(senv, "2026-10-28")
    push(senv)
    (wid,), items = FakeGarmin.W, copy.deepcopy(FakeGarmin.C)
    become_circuit(senv, a)
    d = dry(senv)
    assert d["counts"]["unschedule"] == d["counts"]["create"] == 0 and list(left(d)) == [a["id"]]
    edit_easy(senv)
    d, res = push(senv)
    assert (d["counts"]["create"], d["counts"]["update"], d["counts"]["unschedule"]) == (0, 1, 0)
    assert list(FakeGarmin.W) == [wid] and FakeGarmin.C == items and res["errors"] == []
    assert get(senv, b["id"])["garmin"]["workout_id"] == wid


def unmatch(env):
    x = env.ids["hops"]
    ok(env.put(f"/api/exercises/{x}", {"id": x, "name": "Small hops", "sport": "strength"}))


@pytest.fixture
def left_circuit(senv):
    """"Circuit" on Garmin, then renamed and without a Garmin exercise: what Garmin has under the old name is protected
    by its id and, when the ids changed there, by the name it was pushed under."""
    match_hops(senv)
    session(senv, "Circuit")
    push(senv)
    unmatch(senv)
    w = next(w for w in senv.ws()["workouts"] if w["name"] == "Circuit")
    ok(senv.put(f"/api/workouts/{w['id']}", {**w, "name": "Loop"}))
    return senv


def untouched(env):
    for action in ("push", "prune"):
        counts = dry(env, action)["counts"]
        assert not any(counts.get(k) for k in ("create", "update", "delete", "schedule", "unschedule")), (action, counts)


def test_a_left_out_sessions_workout_is_known_by_its_id_whatever_its_name(left_circuit):
    (wid,), (item,) = FakeGarmin.W, FakeGarmin.C
    FakeGarmin.W[wid]["workoutName"] = FakeGarmin.C[item]["title"] = "ALEX · Named by hand"
    untouched(left_circuit)
    FakeGarmin.C[999] = {**FakeGarmin.C.pop(item), "id": 999}                 # taken off and put back there
    untouched(left_circuit)


def test_a_left_out_sessions_workout_is_known_by_its_pushed_name_when_its_ids_changed(left_circuit):
    """As after a restore from a backup: the same workout, with new ids."""
    (wid,), (item,) = FakeGarmin.W, FakeGarmin.C
    FakeGarmin.W[998] = {**FakeGarmin.W.pop(wid), "workoutId": 998}
    FakeGarmin.C[999] = {**FakeGarmin.C.pop(item), "id": 999, "workoutId": 998}
    untouched(left_circuit)


@pytest.mark.parametrize("change", [{"length": 2.5, "unit": "reps"}, {"length": 0.5, "unit": "s"},
                                    {"length": 0.01, "unit": "min"}], ids=["reps", "seconds", "minutes"])
def test_reps_are_whole_and_a_set_lasts_a_second(senv, change):
    w = ok(senv.post("/api/workouts", workout("", "Odd", [
        {"id": "b1", "kind": "exercise", "exercise": senv.ids["step_up"], **change}])), 201)
    said = ok(senv.get("/api/validate"))
    code = "strength.reps_whole" if change["unit"] == "reps" else "strength.time_least"
    issues = said["issues"] if isinstance(said, dict) else said
    assert [i for i in issues if i["where"]["id"] == w["id"] and code in json.dumps(i)], issues
    e = ok(senv.post("/api/calendar", {"id": "", "date": "2026-11-05", "sport": "strength", "workout": w["id"],
                                       "overrides": {}, "removed": [], "added": []}), 201)
    run_session(senv, "2026-11-03")
    d = dry(senv)
    assert left(d)[e["id"]]["code"] == code and d["counts"]["create"] == 1


# ----------------------------------------------------------------------------- 5 the check after an upload
@pytest.mark.parametrize("answers", [True, False])
def test_an_exercise_garmin_drops_is_said_after_the_push(senv, answers):
    FakeGarmin.UPLOAD_ANSWERS = answers
    FakeGarmin.KNOWN_EXERCISES = KNOWN - {("SQUAT", "STEP_UP")}
    a = session(senv, "Strength A")
    _d, res = push(senv)
    (error,) = res["errors"]
    assert "Step up" in error and "Strength A" in error and res["stopped"] is None
    assert res["errors_codes"][0]["code"] == "garmin_sync.call_failed"
    assert res["done"]["created"] == 1 and get(senv, a["id"])["garmin"]["workout_id"]
    assert FakeGarmin.CALLS["get_workout_by_id"] == (0 if answers else 1)


def test_the_check_reads_nothing_for_runs_and_a_failed_read_keeps_the_links(senv):
    run_session(senv, "2026-11-03")
    push(senv)
    assert FakeGarmin.CALLS["get_workout_by_id"] == 0
    a, b = session(senv, "Strength A"), run_session(senv, "2026-11-05", "Other run")
    d = dry(senv)
    FakeGarmin.fail_at("get_workout_by_id", 2, "error")             # the first read is the day's backup of the run
    res = execute(senv, d)
    assert len(res["errors"]) == 1 and res["stopped"] is None
    assert get(senv, a["id"])["garmin"] and get(senv, b["id"])["garmin"]


# ----------------------------------------------------------------------------- 6 done activities
def read(env, frm="2026-10-20"):
    return ok(env.post("/api/activities/read", {"from": frm}))


def test_a_strength_activity_is_linked_by_day_and_sport_with_its_sets_and_reps(senv, clock):
    s, r = session(senv, "Strength A"), run_session(senv, "2026-11-02")
    clock.set(2026, 11, 3)
    lifted, ran = FakeGarmin.add_strength_activity("2026-11-02"), FakeGarmin.add_free_run("2026-11-02")
    assert read(senv)["linked"] == 2
    a = get(senv, s["id"])["actual"]
    assert (a["activity_id"], a["match"], a["type"]) == (lifted, "auto", "strength_training")
    assert (a["sets"], a["reps"], a["duration_s"], a["avg_hr"]) == (14, 132, 1440, 104) and a.get("distance_km") is None
    run = get(senv, r["id"])["actual"]
    assert run["activity_id"] == ran and run.get("sets") is None and run.get("reps") is None
    saved = next(e for e in json.loads(senv.file_bytes())["calendar"] if e["id"] == r["id"])["actual"]
    assert "sets" not in saved and "reps" not in saved
    rows = {x["id"]: x for x in ok(senv.get("/api/activities"))}
    assert (rows[lifted]["sets"], rows[lifted]["reps"]) == (14, 132) and "sets" not in rows[ran]
    done = ok(senv.get(f"/api/activities/{lifted}/record"))["done"]
    assert (done["sets"], done["reps"]) == (14, 132)
    assert "sets" not in ok(senv.get(f"/api/activities/{ran}/record"))["done"]
    # linked by hand after an unlink: the same headline
    auto = {k: v for k, v in a.items() if k not in ("match", "linked_at")}
    ok(senv.client.delete(f"/api/calendar/{s['id']}/actual", headers={"If-Match": senv.etag()}))
    ok(senv.put(f"/api/calendar/{s['id']}/actual", {"activity_id": lifted}))
    again = get(senv, s["id"])["actual"]
    assert again["match"] == "manual" and {k: v for k, v in again.items() if k not in ("match", "linked_at")} == auto


def test_nothing_personal_and_no_exercise_of_an_activity_is_kept(senv, clock):
    session(senv, "Strength A")
    clock.set(2026, 11, 3)
    FakeGarmin.add_strength_activity("2026-11-02")
    read(senv)
    text = "".join(p.read_text(encoding="utf-8", errors="replace") for p in Path(senv.folder).rglob("*.json"))
    assert A.CACHE_DIR and "totalSets" not in text and "summarizedExerciseSets" not in text and "volume" not in text
    assert not [s for s in fakes.RICH_SECRETS if s in text]


def test_index_rows_of_runs_are_as_before():
    i = FakeGarmin.add_free_run("2026-11-02")
    raw = FakeGarmin.A[i]["row"]
    assert set(A.index_row({**raw, "activeSets": None, "totalSets": None, "totalReps": 0})) == set(A.index_row(raw))
    assert A.index_row({**raw, "totalSets": 9, "totalReps": True}).get("reps") is None
    assert A.index_row({**raw, "totalSets": 9})["sets"] == 9


# ----------------------------------------------------------------------------- 7 hostile input
def names_file(text):
    return GX.parse_properties(text.encode("utf-8"))


def test_a_hostile_names_file_is_read_in_time_and_can_be_saved(tmp_path, clock):
    start = time.perf_counter()
    assert names_file("a=b\\\n" * 60000 + "c") and names_file("k" * 500000 + "\\\n" + " " * 500000)  is not None
    assert time.perf_counter() - start < 5
    assert names_file("k=\\ud83d\\ude00 x")["k"] == "😀 x" and names_file("k=\\ud83d x")["k"].endswith(" x")
    site = FakeSite()

    def fetch(url):
        got = site(url)
        return got if url.endswith(GX.LIST_PATH) else GX.Fetched(got.body + b"\nLUNGE_LUNGE=\\ud800" + b"y" * 5000)
    GX.read(tmp_path, clock(), fetch)
    found = GX.find(GX.load(tmp_path), "LUNGE", "LUNGE")
    assert len(found["name"]) <= GX.NAME_MAX


@pytest.mark.parametrize("change", [
    {"categories": 5}, {"categories": [5]}, {"categories": [{"key": "A"}]}, {"languages": 3}, {"read_at": 5},
    {"categories": [{"key": "A", "names": {}, "exercises": [{"key": "B", "names": {"en": 4}, "equipment": [],
                                                             "primary": [], "secondary": []}]}]},
])
def test_a_damaged_copy_counts_as_none(senv, change):
    ok(senv.post("/api/exercise-catalogue/read", {}))
    path = GX.cache_path(senv.state.cfg_dir)
    data = json.loads(path.read_text(encoding="utf-8"))
    path.write_text(json.dumps({**data, **change}), encoding="utf-8")
    assert ok(senv.get("/api/exercise-catalogue"))["read"] is False
    session(senv, "Strength A")
    assert not left(dry(senv))


def test_the_checker():
    known = GX.checker({"categories": GX.build(GX.parse_list(list_body()), {})})
    assert known("LUNGE", "LUNGE") and known("PLYO", None) and known("MOVE", "ANY") and known("POSE", None)
    assert not known("LUNGE", "SQUAT") and not known("NOPE", None) and GX.checker(None) is None


@pytest.mark.parametrize("text", [
    "Squat 3x" + "9" * 400, "Squat " + "9" * 9000 + " kg", "1 " * 4900, "Squat 3" + " " * 9000 + "x",
    "a," * 4900 + "b 3x10", "(" * 5000 + ")" * 4900, "·" * 9000, "Squat 3x10 " + "+ " * 4000, "٣x٣ squat",
    "\x00" * 50 + "Squat 2x10 (\x000)", "Squat ²x³", "🏋️ 3x10", "each side " * 900,
], ids=range(13))
def test_a_paste_of_odd_text_answers_fast_with_plain_values(senv, text):
    start = time.perf_counter()
    rows = strength_paste.parse(text)
    assert time.perf_counter() - start < 3 and len(rows) <= strength_paste.MAX_LINES
    json.dumps([r.as_dict() for r in rows], allow_nan=False)
    assert all(r.length is None or 0 < r.length <= strength_paste.AMOUNT_MAX for r in rows)
    assert senv.post("/api/exercises/paste", {"text": text}).status_code == 200
