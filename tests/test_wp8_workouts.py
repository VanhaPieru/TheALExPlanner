"""WP8: the workout library's server side. D-W98 (a session's own change survives a library edit that removes its
block: it becomes a block added to that session only), the D-W89 impact numbers (per applied plan, by hand, edited,
own order) and the accept cases (changing GA's warm-up reaches every linked day; reordering reaches the
linked days but not the ones with their own order; invalid structures are refused)."""
import copy

import pytest

pytest.importorskip("fastapi")
pytest.importorskip("httpx")


def workout(env, wid):
    return env.get(f"/api/workouts/{wid}").json()


def add_session(env, wid, day, km=12, **extra):
    body = {"id": "", "date": day, "sport": "run", "workout": wid, "km": km, **extra}
    r = env.post("/api/calendar", body)
    assert r.status_code == 201, r.text
    return r.json()


def resolved(env, entry):
    row = next(e for e in env.get(f"/api/calendar?from={entry['date']}&to={entry['date']}&resolved=true").json()
               if e["id"] == entry["id"])
    return row


def without_block(wo, bid):
    out = copy.deepcopy(wo)
    out["blocks"] = [b for b in out["blocks"] if b["id"] != bid]
    return out


def strides_override(reps):
    return {"b2": {"params": {"reps": reps}}}


# ----------------------------------------------------------------------------- D-W98
def test_a_sessions_own_change_survives_removing_its_block_from_the_library(env):
    wo = workout(env, "wo_vo2")
    d1, d2, d3 = env.free_dates("2026-12-01", 3)
    changed = add_session(env, "wo_vo2", d1, overrides=strides_override(8))       # 8 strides typed on that day
    plain = add_session(env, "wo_vo2", d2)                                         # no change
    dropped = add_session(env, "wo_vo2", d3, removed=["b2"])                       # already left the strides out
    before_names = {e["id"]: resolved(env, e)["name"] for e in (changed, plain, dropped)}
    assert "8 strides" in before_names[changed["id"]]

    r = env.put("/api/workouts/wo_vo2", without_block(wo, "b2"))
    assert r.status_code == 200, r.text

    now = {e["id"]: env.get(f"/api/calendar/{e['id']}").json() for e in (changed, plain, dropped)}
    assert now[changed["id"]]["overrides"] == {} and now[changed["id"]]["removed"] == []
    added = now[changed["id"]]["added"]
    assert len(added) == 1 and added[0]["after"] == "b1"                      # right after the warm-up, where it was
    blk = added[0]["block"]
    assert blk["kind"] == "set" and blk["set"] == "set_strides" and blk["params"]["reps"] == 8 and blk["id"].startswith("d")
    assert "8 strides" in resolved(env, now[changed["id"]])["name"]               # the session still builds, with its change
    assert "strides" not in resolved(env, now[plain["id"]])["name"]
    assert now[plain["id"]]["added"] == [] and now[dropped["id"]]["removed"] == []   # pruned: the block is gone
    assert resolved(env, now[dropped["id"]])["name"] is not None                   # every session still builds


def test_the_carried_block_is_one_undoable_change_with_the_workout(env):
    wo = workout(env, "wo_vo2")
    day = env.free_dates("2026-12-01")[0]
    e = add_session(env, "wo_vo2", day, overrides=strides_override(8))
    stored = env.file_bytes()
    n = len(env.get("/api/changes").json()["changes"])
    assert env.put("/api/workouts/wo_vo2", without_block(wo, "b2")).status_code == 200
    log = env.get("/api/changes").json()["changes"]
    assert len(log) == n + 1                                                       # ONE change for the workout + sessions
    assert env.post("/api/undo").status_code == 200
    assert env.file_bytes() == stored
    assert env.get(f"/api/calendar/{e['id']}").json()["overrides"]["b2"]["params"]["reps"] == 8


def test_frozen_sessions_never_change(env):
    f = next(e for e in env.calendar() if e["frozen"])
    wid = f["workout"]
    day = env.free_dates("2026-12-01")[0]
    add_session(env, wid, day)                                                     # a live session of the same workout
    before = env.get(f"/api/calendar/{f['id']}").json()
    snap = resolved(env, f)["name"]
    wo = workout(env, wid)
    assert env.put(f"/api/workouts/{wid}", without_block(wo, wo["blocks"][0]["id"])).status_code == 200
    assert env.get(f"/api/calendar/{f['id']}").json() == before
    assert resolved(env, f)["name"] == snap


def test_a_removed_main_set_with_a_changed_session_keeps_it_as_a_plain_added_set(env):
    wo = workout(env, "wo_vo2")
    day = env.free_dates("2026-12-01")[0]
    e = add_session(env, "wo_vo2", day, overrides={"b3": {"params": {"reps": 6, "length": 800}}})
    assert env.put("/api/workouts/wo_vo2", without_block(wo, "b3")).status_code == 200
    now = env.get(f"/api/calendar/{e['id']}").json()
    assert len(now["added"]) == 1 and now["added"][0]["after"] == "b2"
    blk = now["added"][0]["block"]
    assert blk["set"] == "set_vo2_reps" and blk["params"]["reps"] == 6 and not blk.get("main")
    assert resolved(env, now)["name"] and "6×800" in resolved(env, now)["name"]


def test_an_added_block_placed_after_a_removed_one_is_moved_up(env):
    wo = workout(env, "wo_vo2")
    day = env.free_dates("2026-12-01")[0]
    added = [{"after": "b2", "block": {"id": "d1", "kind": "step", "type": "Run", "ends": "Distance", "km": 1}}]
    e = add_session(env, "wo_vo2", day, added=added)
    assert env.put("/api/workouts/wo_vo2", without_block(wo, "b2")).status_code == 200
    now = env.get(f"/api/calendar/{e['id']}").json()
    assert now["added"][0]["after"] == "b1" and now["added"][0]["block"]["id"] == "d1"
    assert resolved(env, now)["name"]


def test_a_changed_step_of_a_removed_repeat_group_keeps_the_whole_group(env):
    wo = workout(env, "wo_ga")
    wo["blocks"].insert(2, {"id": "br", "kind": "repeat", "reps": 4, "skip_last": True, "blocks": [
        {"id": "br1", "kind": "step", "type": "Run", "ends": "Time", "time": "1:00", "target": "ga_cap"},
        {"id": "br2", "kind": "step", "type": "Recovery", "ends": "Time", "time": "1:00", "target": "rec_cap"}]})
    assert env.put("/api/workouts/wo_ga", wo).status_code == 200
    day = env.free_dates("2026-12-01")[0]
    e = add_session(env, "wo_ga", day, overrides={"br1": {"time": "2:00"}, "br": {"reps": 6}})
    gone = without_block(workout(env, "wo_ga"), "br")
    assert env.put("/api/workouts/wo_ga", gone).status_code == 200
    now = env.get(f"/api/calendar/{e['id']}").json()
    blk = now["added"][0]["block"]
    assert blk["kind"] == "repeat" and blk["reps"] == 6 and blk["blocks"][0]["time"] == "2:00" and blk["blocks"][1]["time"] == "1:00"
    assert now["added"][0]["after"] == "b2" and now["overrides"] == {}          # where the group was (after the Run fill)
    assert resolved(env, now)["name"]


def test_a_plan_day_keeps_its_own_change_too(env):
    wo = workout(env, "wo_vo2")
    plan = next(p for p in env.ws()["plans"] if any(d["workout"] == "wo_vo2" and d.get("overrides") for d in p["days"]))
    day = next(d for d in plan["days"] if d["workout"] == "wo_vo2" and d.get("overrides"))
    assert "b3" in day["overrides"]
    assert env.put("/api/workouts/wo_vo2", without_block(wo, "b3")).status_code == 200
    now = next(p for p in env.ws()["plans"] if p["id"] == plan["id"])
    d2 = next(d for d in now["days"] if d["id"] == day["id"])
    assert not d2.get("overrides") and d2["added"] and d2["added"][0]["block"]["kind"] == "set"


# ----------------------------------------------------------------------------- D-W89: the impact preview
def test_the_impact_lists_what_a_removal_keeps_and_who_is_affected(env):
    wo = workout(env, "wo_vo2")
    day = env.free_dates("2026-12-01")[0]
    e = add_session(env, "wo_vo2", day, overrides=strides_override(8))
    r = env.post("/api/impact", {"kind": "workout", "id": "wo_vo2", "after": without_block(wo, "b2")})
    assert r.status_code == 200, r.text
    imp = r.json()
    assert imp["future_days"] >= 1 and imp["by_hand"] >= 1 and imp["edited"] >= 1
    assert imp["by_plan"] and all({"plan", "name", "days"} <= set(x) for x in imp["by_plan"])
    assert imp["by_hand"] + sum(x["days"] for x in imp["by_plan"]) == imp["future_days"]
    mine = [c for c in imp["carried"] if c["id"] == e["id"]]
    assert len(mine) == 1 and mine[0]["kind"] == "session" and mine[0]["date"] == day
    assert mine[0]["block"]["set"] == "set_strides" and mine[0]["after"] == "b1"
    # the preview never writes
    assert env.get(f"/api/calendar/{e['id']}").json()["overrides"]["b2"]["params"]["reps"] == 8
    assert env.get("/api/workouts/wo_vo2").json() == wo


def test_the_impact_of_a_change_that_touches_nothing_is_zero(env):
    wo = workout(env, "wo_vo2")
    imp = env.post("/api/impact", {"kind": "workout", "id": "wo_vo2", "after": wo}).json()
    assert imp["future_days"] == 0 and imp["carried"] == [] and imp["by_plan"] == [] and imp["by_hand"] == 0


# ----------------------------------------------------------------------------- the accept cases
def ga_sessions(env):
    return [e for e in env.calendar() if e["workout"] == "wo_ga" and not e["frozen"]]


def test_changing_gas_warm_up_reaches_every_linked_day_that_doesnt_override_it(env):
    wo = workout(env, "wo_ga")
    day = env.free_dates("2026-12-01")[0]
    over = add_session(env, "wo_ga", day, overrides={"b1": {"km": 3}})            # overrides the warm-up
    sessions = ga_sessions(env)
    assert len(sessions) > 10
    before = {e["id"]: resolved(env, e)["hash"] for e in sessions[:12] + [over]}
    wo["blocks"][0]["ends"] = "Distance"
    wo["blocks"][0]["km"] = 2.0
    wo["blocks"][0].pop("share", None)
    imp = env.post("/api/impact", {"kind": "workout", "id": "wo_ga", "after": wo}).json()
    assert imp["future_days"] >= len(sessions) - 1
    assert env.put("/api/workouts/wo_ga", wo).status_code == 200
    after = {e["id"]: resolved(env, e)["hash"] for e in sessions[:12] + [over]}
    assert all(after[i] != before[i] for i in before if i != over["id"])           # linked days follow
    # the day that overrode the warm-up keeps its own km: its steps are the same as before for the warm-up
    assert env.get(f"/api/calendar/{over['id']}").json()["overrides"]["b1"]["km"] == 3


def test_reordering_in_the_library_reaches_linked_days_but_not_days_with_their_own_order(env):
    wo = workout(env, "wo_vo2")
    d1, d2 = env.free_dates("2026-12-01", 2)
    linked = add_session(env, "wo_vo2", d1)
    own = add_session(env, "wo_vo2", d2, local_blocks=copy.deepcopy(wo["blocks"]))
    h_linked, h_own = resolved(env, linked)["hash"], resolved(env, own)["hash"]
    new = copy.deepcopy(wo)
    new["blocks"][1], new["blocks"][2] = new["blocks"][2], new["blocks"][1]       # main set before the strides
    imp = env.post("/api/impact", {"kind": "workout", "id": "wo_vo2", "after": new}).json()
    assert imp["own_order"] >= 1
    assert env.put("/api/workouts/wo_vo2", new).status_code == 200
    assert resolved(env, linked)["hash"] != h_linked
    assert resolved(env, own)["hash"] == h_own


@pytest.mark.parametrize("mutate", [
    lambda w: w["blocks"].insert(1, {"id": "bx", "kind": "repeat", "reps": 3, "blocks": [
        {"id": "bx1", "kind": "step", "type": "Run", "ends": "Fill", "share": 1}]}),          # a fill inside a repeat
    lambda w: w["blocks"].insert(1, {"id": "bx", "kind": "repeat", "reps": 3, "blocks": [
        {"id": "bx1", "kind": "set", "set": "set_strides"}]}),                                 # a set inside a repeat
    lambda w: w["blocks"].insert(1, {"id": "bx", "kind": "repeat", "reps": 2, "blocks": [
        {"id": "bx1", "kind": "repeat", "reps": 2, "blocks": [{"id": "bx2", "kind": "step", "type": "Run", "ends": "Distance", "km": 1}]}]}),
])
def test_invalid_structures_are_shown_inline(env, mutate):
    wo = workout(env, "wo_ga")
    mutate(wo)
    r = env.post("/api/preview/workout/check", wo)                                         # what the builder asks before saving
    assert r.status_code == 200 and r.json()["errors"] >= 1, r.text
    assert all(i["where"]["kind"] == "workout" for i in r.json()["issues"] if i["severity"] == "error")
    r = env.post("/api/preview/workout", {"definition": wo, "km": 10})              # and the live preview says it too
    assert r.status_code == 422 and r.json()["issues"]


def test_a_nested_repeat_cannot_be_saved_at_all(env):
    wo = workout(env, "wo_ga")
    wo["blocks"].insert(1, {"id": "bx", "kind": "repeat", "reps": 2, "blocks": [
        {"id": "bx1", "kind": "repeat", "reps": 2, "blocks": [{"id": "bx2", "kind": "step", "type": "Run", "ends": "Distance", "km": 1}]}]})
    assert env.put("/api/workouts/wo_ga", wo).status_code == 422


def test_a_valid_workout_checks_clean(env):
    assert env.post("/api/preview/workout/check", workout(env, "wo_vo2")).json()["errors"] == 0


def test_two_main_sets_and_three_fills_are_refused_by_the_preview(env):
    wo = workout(env, "wo_vo2")
    two = copy.deepcopy(wo)
    next(b for b in two["blocks"] if b["id"] == "b2")["main"] = True
    r = env.post("/api/preview/workout", {"definition": two, "km": 10})
    assert r.status_code == 422 and any("main" in i["message"].lower() for i in r.json()["issues"])
    three = workout(env, "wo_ga")
    three["blocks"].append({"id": "bf3", "kind": "step", "type": "Run", "ends": "Fill", "share": 1})
    three["blocks"].append({"id": "bf4", "kind": "step", "type": "Run", "ends": "Fill", "share": 1})
    r = env.post("/api/preview/workout", {"definition": three, "km": 10})
    assert r.status_code == 422 and r.json()["issues"]


def test_all_migrated_workouts_preview_and_a_workout_in_use_cannot_be_deleted(env):
    km = {}
    for e in env.calendar():
        km[e["workout"]] = max(km.get(e["workout"], 0), e["km"] or 0)
    for wo in env.get("/api/workouts").json():
        r = env.post("/api/preview/workout", {"workout": wo["id"], "km": km.get(wo["id"], 12)})
        assert r.status_code == 200 and r.json()["steps"], wo["id"]
    r = env.delete("/api/workouts/wo_vo2")
    assert r.status_code == 409 and r.json()["detail"]["where_used"]["calendar_future"] > 0


def test_types_can_be_edited_and_a_type_in_use_cannot_be_removed(env):
    types = env.get("/api/types").json()
    ga = next(t for t in types if t["key"] == "general_aerobic")
    assert ga["quality"] is False
    new = [dict(t, quality=True) if t["key"] == "general_aerobic" else t for t in types]
    assert env.put("/api/types", new).status_code == 200
    assert next(t for t in env.get("/api/types").json() if t["key"] == "general_aerobic")["quality"] is True
    r = env.put("/api/types", [t for t in new if t["key"] != "vo2max"])
    assert r.status_code == 409 and r.json()["detail"]["where_used"]["workouts"]


# ----------------------------------------------------------------------------- pre-gate data pack (Nov 2, 2026): a set block written without params gets the set's defaults (D-W97)
def given(params):
    """The params the API sent back, without the keys that are unset."""
    return {k: v for k, v in params.items() if v is not None}


def _flat(nodes):
    for n in nodes:
        yield n
        yield from _flat(getattr(n, "children", []))


def entry_body(date, workout="wo_ga", km=8, **kw):
    return {"id": "", "date": date, "sport": "run", "workout": workout, "km": km, "overrides": {}, "removed": [],
            "added": [], "local_blocks": None, "strength": None, "note": None, "halfway": None, "week": None,
            "phase": None, "from_plan": None, "garmin": None, "frozen": False, "custom_steps": None, "actual": None, **kw}


def plan_body(name, days, **kw):
    return {"id": "", "name": name, "sport": "", "weeks": 1, "anchor": "start", "week_labels": [], "days": days, **kw}


def test_a_set_block_written_without_params_gets_the_sets_defaults(env):
    base = copy.deepcopy(env.get("/api/workouts/wo_ga").json())
    block = {"id": "b20", "kind": "set", "set": "set_strides"}
    first = env.post("/api/workouts", {**base, "id": "wo_one", "name": "One", "name_pattern": "One{extras} · {km} km",
                                       "blocks": base["blocks"] + [block]})
    assert first.status_code == 201, first.text
    expect = {"sets": 1, "reps": 4, "length": 100.0, "unit": "m", "recovery_km": 0.1}
    assert given(next(b for b in first.json()["blocks"] if b["id"] == "b20")["params"]) == expect
    # a partial params stays as typed
    partial = {**block, "id": "b21", "params": {"reps": 3}}
    r = env.put("/api/workouts/wo_one", {**first.json(), "blocks": first.json()["blocks"] + [partial]})
    assert r.status_code == 200 and given(next(b for b in r.json()["blocks"] if b["id"] == "b21")["params"]) == {"reps": 3}
    # changing the set's defaults affects later additions only
    s = env.get("/api/sets/set_strides").json()
    s["segments"][0]["reps"] = 8
    assert env.put("/api/sets/set_strides", s).status_code == 200
    second = env.post("/api/workouts", {**base, "id": "wo_two", "name": "Two", "name_pattern": "Two{extras} · {km} km",
                                        "blocks": base["blocks"] + [block]})
    assert next(b for b in second.json()["blocks"] if b["id"] == "b20")["params"]["reps"] == 8
    assert given(next(b for b in env.get("/api/workouts/wo_one").json()["blocks"] if b["id"] == "b20")["params"]) == expect
    # saving the first workout again doesn't rewrite what it already had
    same = env.get("/api/workouts/wo_one").json()
    assert env.put("/api/workouts/wo_one", same).json() == same
    # a block that never had params isn't filled just because the workout is saved again
    assert env.get("/api/workouts/wo_vo2").json()["blocks"] == env.put("/api/workouts/wo_vo2", env.get("/api/workouts/wo_vo2").json()).json()["blocks"]


def test_a_session_and_a_plan_day_copy_the_defaults_too(env):
    day = env.free_dates("2028-08-07")[0]
    ga = next(w for w in env.ws()["workouts"] if w["id"] == "wo_ga")
    run = next(b for b in ga["blocks"] if b["type"] == "Run")
    body = entry_body(day, added=[{"after": run["id"], "block": {"id": "d1", "kind": "set", "set": "set_hill_sprints"}}])
    e = env.post("/api/calendar", body).json()
    assert given(e["added"][0]["block"]["params"]) == {"sets": 1, "reps": 8, "length": 10.0, "unit": "s", "recovery_lap_km": 0.06}
    # a swapped set (override) starts from the new set's defaults; its params stand alone
    vo2 = next(w for w in env.ws()["workouts"] if w["id"] == "wo_vo2")
    strides = next(b for b in vo2["blocks"] if b["set"] == "set_strides")
    main = next(b for b in vo2["blocks"] if b.get("main"))
    d2 = env.free_dates("2028-08-14")[0]
    ov = {strides["id"]: {"set": "set_hill_sprints"}, main["id"]: {"params": {"reps": 5, "length": 1000}}}
    e2 = env.post("/api/calendar", entry_body(d2, workout="wo_vo2", km=13, overrides=ov)).json()
    assert e2["overrides"][strides["id"]]["params"]["length"] == 10.0
    assert given(e2["overrides"][main["id"]]["params"]) == {"reps": 5, "length": 1000}
    # a plan day's own added blocks too
    p = env.post("/api/plans", plan_body("Hills", [{"week": 1, "weekday": "Tue", "workout": "wo_ga", "km": 8,
                                                     "added": body["added"]}])).json()
    assert p["days"][0]["added"][0]["block"]["params"]["recovery_lap_km"] == 0.06
    # and what the day builds is the pattern's name
    pv = env.post("/api/preview/workout", {"workout": "wo_ga", "km": 10, "added": e["added"]}).json()
    assert pv["extras"] == " + 8×10s hills"
