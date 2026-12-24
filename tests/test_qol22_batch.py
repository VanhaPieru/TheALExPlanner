"""QoL-22 (docs/architecture.md#ai-access): the batch core. Each operation alone writes what its screen's route writes
(two copies of the tracked ``workspace_wpd.json``, the same seeded ids: one through the route, one through a batch);
operations chained with refs; patches merged per path; refusals with their index. Plus ``alex.batch.run`` directly
(pure) and ``Store.check_change``."""
import copy
import datetime as dt
import json
import random

import pytest

pytest.importorskip("fastapi")
pytest.importorskip("httpx")

AI = {"X-Alex-Client": "mcp; tests"}


@pytest.fixture
def pair(make_env, tmp_path):
    """Two identical apps over two copies of workspace_wpd.json: A writes through the route, B through the batch."""
    from alex.store import Store
    from conftest import wpd_data
    envs = []
    for name in ("route", "batch"):
        folder = tmp_path / name
        Store(folder).create(wpd_data())
        envs.append(make_env(folder=folder, name=name))
    return envs


def written(env):
    d = json.loads(env.file_bytes())
    return d


def batch(env, ops):
    p = env.post("/api/batch/preview", {"label": "b", "ops": ops, "strict": True}, headers=AI).json()
    assert p["refused"] == [], p["refused"]
    r = env.post("/api/batch/apply", {"preview_id": p["preview_id"]}, headers={**AI, "If-Match": p["etag"]})
    assert r.status_code == 200, r.text
    return p


def same(a, b):
    assert written(a) == written(b)


ROUTE_CASES = {
    "add_session": (lambda e: e.post("/api/calendar", {"date": "2026-11-27", "workout": "wo_ga", "km": 9, "note": "n"}),
                    [{"op": "add_session", "date": "2026-11-27", "workout": "wo_ga", "km": 9, "note": "n"}]),
    "edit_session": (lambda e: e.put("/api/calendar/c_q1w2e3", {**e.get("/api/calendar/c_q1w2e3").json(), "km": 7.5,
                                                                "note": "x"}),
                     [{"op": "edit_session", "id": "c_q1w2e3", "fields": {"km": 7.5, "note": "x"}}]),
    "move_session": (lambda e: e.post("/api/calendar/bulk", {"label": "m", "ops": [
        {"op": "move", "id": "c_q1w2e3", "move_days": 2}]}),
        [{"op": "move_session", "id": "c_q1w2e3", "days": 2}]),
    "delete_session": (lambda e: e.delete("/api/calendar/c_q1w2e3"), [{"op": "delete_session", "id": "c_q1w2e3"}]),
    "set_week": (lambda e: e.put("/api/weeks/2026-11-30", {"label": "B", "phase": "Build", "note": "n"}),
                 [{"op": "set_week", "monday": "2026-11-30", "label": "B", "phase": "Build", "note": "n"}]),
    "delete_set": (lambda e: e.delete("/api/sets/set_hill_sprints"), [{"op": "delete_set", "id": "set_hill_sprints"}]),
    "archive_plan": (lambda e: e.post("/api/plans/plan_10k_4w/archive"), [{"op": "archive_plan", "id": "plan_10k_4w"}]),
    "apply_plan": (lambda e: e.post("/api/plans/plan_10k_4w/apply", {"anchor_date": "2027-03-21", "on_conflict": "add"}),
                   [{"op": "apply_plan", "plan": "plan_10k_4w", "anchor_date": "2027-03-21"}]),
    "shift_plan": (lambda e: e.post("/api/calendar/instances/pi_01/shift", {"move_days": 7, "on_conflict": "add"}),
                   [{"op": "shift_plan", "instance": "pi_01", "move_days": 7}]),
    "remove_plan": (lambda e: e.delete("/api/calendar/instances/pi_01"), [{"op": "remove_plan", "instance": "pi_01"}]),
    "replace": (lambda e: e.post("/api/calendar/find-replace", {"from": "2026-11-01", "to": "2026-12-31",
                                                                 "find": {"workout": "wo_vo2"}, "change": {"slot": "pm"}}),
                [{"op": "replace", "from": "2026-11-01", "to": "2026-12-31", "find": {"workout": "wo_vo2"},
                  "change": {"slot": "pm"}}]),
}


@pytest.mark.parametrize("name", sorted(ROUTE_CASES))
def test_each_operation_writes_what_its_route_writes(pair, name):
    a, b = pair
    route, ops = ROUTE_CASES[name]
    r = route(a)
    assert r.status_code in (200, 201), r.text
    batch(b, ops)
    same(a, b)


def test_save_workout_carries_the_sessions_own_changes_like_the_route(pair):
    """D-W98: an edit that removes a block keeps a session's own change to it (ops.put_library)."""
    a, b = pair
    wo = a.get("/api/workouts/wo_vo2").json()
    e = a.get("/api/calendar/c_7f3a9c01").json()
    bid = wo["blocks"][-1]["id"]
    for env in (a, b):                                  # the session's own change to that block
        e2 = env.get("/api/calendar/c_7f3a9c01").json()
        e2["overrides"] = {**(e2.get("overrides") or {}), bid: {"note": "mine"}}
        assert env.put("/api/calendar/c_7f3a9c01", e2).status_code == 200
    new = {**wo, "blocks": wo["blocks"][:-1]}
    assert a.put("/api/workouts/wo_vo2", new).status_code == 200
    batch(b, [{"op": "save_workout", "workout": new}])
    same(a, b)
    assert e["id"]


def test_save_plan_and_set_create_like_the_route(pair):
    a, b = pair
    plan = a.get("/api/plans/plan_10k_4w").json()
    new = {**plan, "id": "", "name": "Copy", "days": [{**d, "id": ""} for d in plan["days"]]}
    st = {**a.get("/api/sets/set_strides").json(), "id": "", "name": "Strides B"}
    assert a.post("/api/plans", new).status_code == 201 and a.post("/api/sets", st).status_code == 201
    batch(b, [{"op": "save_plan", "plan": new}, {"op": "save_set", "set": st}])
    same(a, b)


def test_import_share_like_the_route(pair):
    a, b = pair
    share = a.post("/api/exchange/export", {"workouts": ["wo_vo2"]}).json()
    share["workouts"][0]["name"] = "VO2 shared"
    assert a.post("/api/exchange/import", {"file": share, "apply": True}).status_code == 200
    batch(b, [{"op": "import_share", "file": share}])
    same(a, b)


def test_update_from_plan_like_the_route(pair):
    a, b = pair
    for env in (a, b):                                   # the plan changes a day after it was applied
        plan = env.get("/api/plans/plan_10k_4w").json()
        plan["days"][4]["km"] = 13
        assert env.put("/api/plans/plan_10k_4w", plan).status_code == 200
    assert a.post("/api/calendar/instances/pi_01/update-from-plan", {"on_conflict": "add"}).status_code == 200
    batch(b, [{"op": "update_from_plan", "instance": "pi_01"}])
    same(a, b)


# ----------------------------------------------------------------------------- the pure core
def _wpd():
    from alex import model as M
    from conftest import wpd_data
    ws, data, _ = M.parse_workspace(json.dumps(wpd_data()).encode("utf-8"))
    return data, ws


TODAY = dt.date(2026, 10, 22)
NOW = dt.datetime(2026, 10, 22, 9, 30)


def test_run_merges_per_path_and_lists_refusals_by_index():
    from alex import batch as B
    data, ws = _wpd()
    out = B.run(data, ws, [
        {"op": "edit_session", "id": "c_q1w2e3", "fields": {"km": 6}},
        {"op": "delete_session", "id": "nope"},
        {"op": "edit_session", "id": "c_q1w2e3", "fields": {"km": 7}},
        {"op": "add_session", "date": "2026-11-28", "workout": "wo_ga", "km": 5, "ref": "$x"},
        {"op": "delete_session", "id": "$x"}], today=TODAY, now=NOW, rng=random.Random(1))
    assert [r["index"] for r in out["refused"]] == [1]
    assert [r["ok"] for r in out["results"]] == [True, False, True, True, True]
    paths = [p.path for p in out["patches"]]
    assert paths == [("calendar", "c_q1w2e3")]                 # added then deleted: nothing left; km 8 -> 7 once
    p = out["patches"][0]
    assert p.before["km"] == 8 and p.after["km"] == 7
    assert data == _wpd()[0]                                    # the input is never changed


def test_run_refuses_a_ref_used_twice_and_a_bad_ref():
    from alex import batch as B
    data, ws = _wpd()
    out = B.run(data, ws, [
        {"op": "add_session", "date": "2026-11-28", "workout": "wo_ga", "km": 5, "ref": "$x"},
        {"op": "add_session", "date": "2026-11-29", "workout": "wo_ga", "km": 5, "ref": "$x"},
        {"op": "add_session", "date": "2026-11-30", "workout": "wo_ga", "km": 5, "ref": "x"}],
        today=TODAY, now=NOW, rng=random.Random(1))
    assert [r["index"] for r in out["refused"]] == [1, 2]


def test_mandatory_fields_and_nesting_run_on_each_operation():
    from alex import batch as B
    data, ws = _wpd()
    out = B.run(data, ws, [{"op": "add_session", "date": "2026-11-28", "workout": "wo_ga"}],
                today=TODAY, now=NOW, rng=random.Random(1))
    assert out["refused"] and "missing" in out["refused"][0]["error"]


def test_check_change_is_what_apply_change_writes(tmp_path):
    from alex.store import ChangeOp, Patch, Store
    from conftest import wpd_data
    store = Store(tmp_path / "d", clock=lambda: NOW)
    store.create(wpd_data())
    e = next(x for x in store.data()["calendar"] if x["id"] == "c_q1w2e3")
    op = ChangeOp("x", [Patch(("calendar", "c_q1w2e3"), None, {**e, "km": 3, "garmin": {"workout_id": 1}})])
    before = store.data()
    chk = store.check_change(op)
    assert store.data() == before and not chk.workspace is None
    assert chk.patches[0].after["km"] == 3 and chk.patches[0].after.get("garmin") == e.get("garmin")  # system field kept
    store.apply_change(copy.deepcopy(op))
    assert store.data() == chk.data
    frozen = next(x for x in store.data()["calendar"] if x["id"] == "c_3k9x2m")
    from alex.store import FrozenEntryError
    with pytest.raises(FrozenEntryError):
        store.check_change(ChangeOp("y", [Patch(("calendar", "c_3k9x2m"), None, {**frozen, "km": 99})]))


def test_label_of():
    from alex.batch import label_of
    assert label_of("Move  3 sessions", True) == "Claude: Move 3 sessions"
    assert label_of("Claude: x", True) == "Claude: x"
    assert label_of("", False) == "Batch edit"
