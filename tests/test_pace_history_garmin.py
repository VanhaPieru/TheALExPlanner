"""QoL-16 on Garmin (D-W285), against the fake in-memory Garmin (tests/fakes.py): never a real login or network.

A pace change mid-plan: the sessions of one name before the change keep their Garmin workout; those from the change on
get a second workout with the same name, each scheduled on its own sessions; past and frozen sessions are untouched;
the dry run says so. Two payloads with one name inside one pace period still block the push, and the validator and the
garmin_workouts.json export agree. Runs on the tracked fixture workspace, clock Oct 22, 2026.
"""
import copy
import datetime as dt

import pytest

import fakes

FakeGarmin = fakes.install()

from alex import garmin as G  # noqa: E402
from alex import garmin_sync as GS  # noqa: E402
from alex import garmin_tools  # noqa: E402
from alex import model as M  # noqa: E402
from alex.exports import ExportError, garmin_export  # noqa: E402
from alex.store import Store  # noqa: E402
from alex.validate import validate  # noqa: E402

from conftest import wpd_data  # noqa: E402

pytest.importorskip("fastapi")

NAME = "ALEX · VO2 5×1000 m · 11 km"
CHANGE = {"from": "2026-12-01", "run": {"paces": {"vo2": "4:00"}}, "note": "after the 5K"}


@pytest.fixture(autouse=True)
def garmin(monkeypatch, tmp_path):
    fakes.install()
    FakeGarmin.reset()
    GS.reset()
    monkeypatch.setattr(G, "PAUSE", 0)
    tokens = tmp_path / "tokens"
    tokens.mkdir()
    (tokens / GS.TOKEN_FILE).write_text("{}", encoding="utf-8")
    monkeypatch.setenv(GS.TOKENSTORE_ENV, str(tokens))

    def fake_backup(client, out_dir, *, prefix="ALEX · ", start=None, end=None, sleep=None, progress=None):
        out_dir.mkdir(parents=True, exist_ok=True)
        p = out_dir / f"garmin-backup-20261022-0930{len(list(out_dir.glob('*.json'))):02d}.json"
        p.write_text("{}", encoding="utf-8")
        return p

    monkeypatch.setattr(garmin_tools, "backup", fake_backup)
    yield
    FakeGarmin.reset()
    GS.reset()


def data_with(extra_vo2_dates=("2026-11-24", "2026-11-30", "2026-12-08"), history=None):
    """The fixture workspace without its old Garmin links, plus three plain VO2 11 km sessions (one name)."""
    data = wpd_data()
    for e in data["calendar"]:
        if not e.get("frozen"):
            e["garmin"] = None
    for i, d in enumerate(extra_vo2_dates):
        data["calendar"].append({"id": f"c_pace{i:04d}", "date": d, "sport": "run", "workout": "wo_vo2", "km": 11,
                                 "from_plan": None, "overrides": {}, "removed": [], "added": [], "halfway": None,
                                 "note": None, "strength": None, "week": None, "phase": None, "garmin": None,
                                 "frozen": False, "custom_steps": None, "actual": None})
    if history:
        data["profile"]["history"] = history
    return data


@pytest.fixture
def genv(make_env, tmp_path):
    folder = tmp_path / "pace_data"
    Store(folder).create(data_with())
    return make_env(folder=folder, name="pace")


def dry(env, **body):
    r = env.post("/api/garmin/dry-run", dict({"action": "push"}, **body))
    assert r.status_code == 200, r.text
    return r.json()


def push(env):
    d = dry(env)
    r = env.client.post("/api/garmin/push", json={"dry_run_id": d["dry_run_id"]}, headers={"If-Match": env.etag()})
    assert r.status_code == 200, r.text
    return d, r.json()


def add_change(env, change=CHANGE):
    p = env.get("/api/profile").json()
    p["history"] = [change]
    r = env.put("/api/profile", p)
    assert r.status_code == 200, r.text


def workouts_named(name):
    return sorted(i for i, w in FakeGarmin.W.items() if w["workoutName"] == name)


def items_of(wid):
    return sorted(c["date"][:10] for c in FakeGarmin.C.values() if c["workoutId"] == wid)


def links(env):
    return {e["id"]: e["garmin"] for e in env.calendar() if e["date"] >= "2026-11-23"}


# ----------------------------------------------------------------------------- the push
def test_a_pace_change_mid_plan_pushes_a_second_workout_with_the_same_name(genv):
    push(genv)
    [w0] = workouts_named(NAME)
    assert items_of(w0) == ["2026-11-24", "2026-11-30", "2026-12-08"]
    before_w0 = copy.deepcopy(FakeGarmin.W[w0])
    add_change(genv)
    st = genv.get("/api/garmin/status").json()
    assert st["pending_changes"] == 2                       # Dec 5 (VO2 12 km) and Dec 8: the "not on Garmin yet" dot

    d = dry(genv)
    rows = d["rows"]
    pick = lambda r, *ks: tuple(r.get(k) for k in ks)
    assert [pick(r, "name", "reason", "date") for r in rows if r["op"] == "create"] == [
        (NAME, "pace_change", "2026-12-08")]
    assert [pick(r, "name", "date", "workout_id", "reason") for r in rows if r["op"] == "unschedule"] == [
        (NAME, "2026-12-08", w0, None)]
    assert {(r["op"], r["date"]) for r in rows if r["op"] == "schedule"} == {("schedule", "2026-12-08")}
    assert [r["op"] for r in rows if r["op"] in ("update", "delete")] == ["update"]      # Dec 5's own workout
    assert d["counts"]["pace_change"] == 1 and d["counts"]["create"] == 1 and d["counts"]["delete"] == 0
    assert any("same name, the paces of a pace change: for the sessions from 2026-12-08" in x for x in d["lines"])

    r = genv.client.post("/api/garmin/push", json={"dry_run_id": d["dry_run_id"]}, headers={"If-Match": genv.etag()})
    assert r.status_code == 200, r.text
    w_old, w_new = workouts_named(NAME)
    assert w_old == w0 and FakeGarmin.W[w0] == before_w0              # the earlier sessions' workout is untouched
    assert items_of(w0) == ["2026-11-24", "2026-11-30"] and items_of(w_new) == ["2026-12-08"]
    assert FakeGarmin.W[w_new]["workoutName"] == NAME
    assert FakeGarmin.W[w_new]["description"] != FakeGarmin.W[w0]["description"]      # another version tag
    lk = links(genv)
    assert lk["c_pace0000"]["workout_id"] == lk["c_pace0001"]["workout_id"] == w0 and lk["c_pace0002"]["workout_id"] == w_new
    assert lk["c_pace0002"]["pushed_snapshot"]["name"] == NAME
    assert genv.get("/api/garmin/status").json()["pending_changes"] == 0

    again = dry(genv)                                                  # Garmin is as wanted: nothing to do
    assert again["nothing_to_do"] and again["rows"] == []
    prune = dry(genv, action="prune")
    assert prune["counts"]["delete"] == 0                              # both versions are in use


def test_after_the_fold_past_days_keep_the_old_workout(genv):
    push(genv)
    [w0] = workouts_named(NAME)
    add_change(genv)
    push(genv)
    w_new = [w for w in workouts_named(NAME) if w != w0][0]
    genv.clock.set(2026, 12, 2)                                        # Nov 24 / 30 freeze, the change folds
    assert genv.get("/api/profile").json()["run"]["paces"]["vo2"] == "4:00"
    d = dry(genv)
    assert d["nothing_to_do"], d["rows"]
    assert workouts_named(NAME) == sorted([w0, w_new]) and items_of(w0) == ["2026-11-24", "2026-11-30"]


def test_the_first_push_after_a_change_uploads_both_versions(genv):
    add_change(genv)
    d, out = push(genv)
    creates = [r for r in d["rows"] if r["op"] == "create" and r["name"] == NAME]
    assert [r.get("reason") for r in creates] == [None, "pace_change"]
    w0, w1 = workouts_named(NAME)
    assert items_of(w0) == ["2026-11-24", "2026-11-30"] and items_of(w1) == ["2026-12-08"]
    assert dry(genv)["nothing_to_do"]


def test_a_change_before_every_session_of_a_name_updates_in_place(genv):
    push(genv)
    [w0] = workouts_named(NAME)
    add_change(genv, dict(CHANGE, **{"from": "2026-11-01"}))            # every VO2 11 km session after it
    d = dry(genv)
    assert not [r for r in d["rows"] if r["op"] == "create"] and "pace_change" not in d["counts"]
    push(genv)
    assert workouts_named(NAME) == [w0]


def test_two_payloads_with_one_name_inside_one_period_still_block(make_env, tmp_path):
    data = data_with(history=[dict(CHANGE, applied=False)])
    twin = copy.deepcopy(next(w for w in data["workouts"] if w["id"] == "wo_vo2"))
    twin.update(id="wo_vo2b", name="VO2 twin", description="another description, the same name")
    data["workouts"].append(twin)
    data["calendar"].append(dict(copy.deepcopy(data["calendar"][-1]), id="c_twin0001", date="2026-12-10",
                                 workout="wo_vo2b"))
    folder = tmp_path / "twin"
    Store(folder).create(data)
    env = make_env(folder=folder, name="twin")
    r = env.post("/api/garmin/dry-run", {"action": "push"})
    assert r.status_code == 422 and "2026-12-10: Two different workouts are both named" in r.json()["error"]
    ws, _d, _s = M.parse_workspace(env.file_bytes())
    errs = [i for i in validate(ws) if "both named" in i.message]
    assert [i.where.id for i in errs] == ["c_twin0001"]                # Dec 8 vs Dec 10: one period
    with pytest.raises(ExportError):
        garmin_export(ws, dt.datetime(2026, 10, 22))


def test_validator_and_export_accept_one_name_across_a_pace_change():
    data = data_with(history=[dict(CHANGE, applied=False)])
    ws, _d, _s = M.parse_workspace(M.dumps(data).encode("utf-8"))
    assert not [i for i in validate(ws) if "both named" in i.message]
    out = garmin_export(ws, dt.datetime(2026, 10, 22))
    assert [s["date"] for s in out["schedule"] if s["workout"] == NAME] == ["2026-11-24", "2026-11-30", "2026-12-08"]
    # fix pack 2 m10: the day after the change gets the file's earlier version; the file says so
    assert [(w["date"], w["workout"], w["pace_change"]) for w in out["warnings"]] == [("2026-12-08", NAME, "2026-12-01")]
    assert "push from the app sends both versions" in out["warnings"][0]["message"]
    plain = garmin_export(M.parse_workspace(M.dumps(data_with()).encode("utf-8"))[0], dt.datetime(2026, 10, 22))
    assert "warnings" not in plain                                    # no pace change: the file is as before
    loc = GS.build_local(ws, dt.date(2026, 10, 22), None)
    assert loc.versions_of(NAME) and len(loc.versions_of(NAME)) == 2
    assert [loc.gname(k) for k in loc.versions_of(NAME)] == [NAME, NAME]
