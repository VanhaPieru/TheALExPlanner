"""WP4: the core API on a TestClient over a copy of the sample season (never a real data folder).

First run and setup, the workspace etag (If-Match -> 409), profile / settings / zones / types / strength phases, the
set / workout / plan libraries (CRUD, where-used, delete blocking), undo / redo / change log, the lock (423), backups.
"""
import copy
import datetime as dt
import json
import re

import pytest

pytest.importorskip("fastapi")
pytest.importorskip("httpx")

from alex import model as M  # noqa: E402
from alex.profile import zone_order  # noqa: E402
from conftest import ROOT, SAMPLE_DAYS  # noqa: E402
from golden_lib import unfold  # noqa: E402
from alex.validate import validate  # noqa: E402
from conftest import wpd_data  # noqa: E402
from test_model_roundtrip import old_format, v2_file  # noqa: E402


# ----------------------------------------------------------------------------- first run
def test_no_data_folder_answers_404_with_setup_detail(make_env):
    env = make_env(imported=False, name="none", folder=None)
    r = env.get("/api/workspace")
    assert r.status_code == 404 and r.json()["detail"] == {"setup": "data_folder"} and r.json()["issues"] == []
    s = env.get("/api/setup").json()
    assert s["needs_data_folder"] and not s["has_workspace"] and s["app"] == "The ALEX Planner"
    assert s["suggested_folder"] and s["app_folder"]


def test_choose_a_data_folder_then_start_empty(make_env):
    env = make_env(imported=False, name="first", folder=None)
    path = env.tmp / "my data"
    r = env.post("/api/setup/data-folder", {"path": str(path)})
    assert r.status_code == 200 and r.json()["needs_workspace"] and not r.json()["needs_data_folder"]
    assert (path / "backups").is_dir() and (path / "exports").is_dir() and not (path / "workspace.json").exists()
    assert env.get("/api/workspace").json()["detail"]["setup"] == "workspace"
    r = env.post("/api/setup/data-folder", {"path": str(path), "create_workspace": True, "workspace_name": "Mine"})
    assert r.json()["has_workspace"] and (path / "workspace.json").exists()
    assert env.get("/api/settings").json()["workspace_name"] == "Mine"
    # QoL-23: the folder became the first athlete ("Me"), kept outside the app folder (this test's own config folder)
    cfg = json.loads((env.state.cfg_dir / "config.json").read_text(encoding="utf-8"))
    assert [(a["name"], a["data_folder"]) for a in cfg["athletes"]] == [("Me", str(path))]
    assert cfg["current_athlete"] == cfg["athletes"][0]["id"] and "data_folder" not in cfg
    assert not (ROOT / "workspace.json").exists()


def test_a_folder_inside_the_app_folder_is_refused(make_env):
    env = make_env(imported=False, name="bad", folder=None)
    r = env.post("/api/setup/data-folder", {"path": str(ROOT / "my_data")})
    assert r.status_code == 422 and r.json()["issues"][0]["where"]["field"] == "body.path"
    assert not (ROOT / "my_data").exists()
    r = env.post("/api/setup/data-folder", {"path": "relative/folder"})
    assert r.status_code == 422


def test_reopening_the_current_athlete(make_env, env):
    env2 = make_env(imported=False, name="again", folder=None)
    from alex import athletes
    athletes.add("Alex", env.folder, cfg_dir=env2.state.cfg_dir)        # QoL-23: the athlete list is the memory
    assert (env.folder / "workspace.lock").exists()
    env.state.close()                                    # a clean shutdown releases the lock
    assert not (env.folder / "workspace.lock").exists()
    assert env2.state.open_current() and env2.state.athlete.name == "Alex"
    assert len(env2.ws()["calendar"]) == SAMPLE_DAYS


# ----------------------------------------------------------------------------- workspace, etag, headers
def test_workspace_has_an_etag_and_writes_return_headers(env):
    r = env.get("/api/workspace")
    body = r.json()
    assert body["etag"] == r.headers["etag"] and body["read_only"] is False and len(body["workspace"]["calendar"]) == SAMPLE_DAYS
    p = env.get("/api/profile").json()
    p["name"] = "Test"
    w = env.put("/api/profile", p)
    assert w.status_code == 200 and w.headers["etag"] != body["etag"] and w.headers["x-change-id"].startswith("ch_")
    assert env.etag() == w.headers["etag"]


def test_if_match_stale_answers_409_and_current_works(env):
    old = env.etag()
    s = env.get("/api/settings").json()
    s["workspace_name"] = "A"
    ok = env.put("/api/settings", s, headers={"If-Match": old})
    assert ok.status_code == 200
    s["workspace_name"] = "B"
    stale = env.put("/api/settings", s, headers={"If-Match": old})
    assert stale.status_code == 409 and "stale etag" in stale.json()["error"] and stale.json()["detail"]["etag"] == env.etag()
    assert env.get("/api/settings").json()["workspace_name"] == "A"
    assert env.put("/api/settings", s, headers={"If-Match": env.etag()}).status_code == 200
    assert env.put("/api/settings", {**s, "workspace_name": "C"}, headers={"If-Match": f'"{env.etag()}"'}).status_code == 200


def test_every_write_is_one_undoable_change_and_is_saved_at_once(env):
    before = env.file_bytes()
    s = env.get("/api/settings").json()
    env.put("/api/settings", {**s, "fill_min_km": 2.0})
    assert env.file_bytes() != before and json.loads(env.file_bytes())["settings"]["fill_min_km"] == 2.0
    r = env.post("/api/undo")
    assert r.status_code == 200 and r.json()["change"]["undone"] is True and r.json()["touched"] == {"settings": []}
    assert env.file_bytes() == before                    # byte-identical (architecture.md#one-write-path)


def test_profile_and_settings_round_trip(env):
    p = env.get("/api/profile").json()
    assert p["hr"]["max"] == 193 and p["run"]["paces"]["vo2"] == "5:08"
    p["run"]["paces"]["vo2"] = "5:03"
    assert env.put("/api/profile", p).json()["run"]["paces"]["vo2"] == "5:03"
    assert env.get("/api/profile").json()["run"]["paces"]["vo2"] == "5:03"
    s = env.get("/api/settings").json()
    assert s["garmin_prefix"] == "ALEX · " and s["ics_auto_export"] is False
    bad = env.put("/api/settings", {**s, "fill_min_km": "lots"})
    assert bad.status_code == 422 and bad.json()["issues"][0]["where"]["kind"] == "request"


# ----------------------------------------------------------------------------- zones, types, strength phases
def test_targets_come_in_intensity_order_with_both_definitions_resolved(env):
    rows = env.get("/api/zones").json()
    ws = M.load_workspace(env.ws())
    assert [r["zone"]["key"] for r in rows] == zone_order(ws)
    by = {r["zone"]["key"]: r for r in rows}
    ga = by["ga_cap"]
    assert ga["sent_mode"] == "hr" and ga["mode_from"] == "zone" and ga["hr"]["kind"] == "HR" and ga["pace"] is None
    assert by["vo2_pace"]["resolved"]["low_text"] == "5:02" and by["vo2_pace"]["resolved"]["high_text"] == "5:14"
    assert by["jog"]["resolved"]["kind"] == "None"
    assert by["ga_cap"]["where_used"]["workouts"]


def test_target_create_update_delete(env):
    new = {"key": "", "name": "Tempo hard", "sport": "run",
           "pace": {"centre": {"pct_of": "lt", "pct": 101}, "faster": {"pct": 1}, "slower": {"pct": 1}}}
    r = env.post("/api/zones", new)
    assert r.status_code == 201 and r.json()["zone"]["key"] == "tempo_hard"
    assert r.json()["pace"]["kind"] == "Pace" and r.json()["sent_mode"] == "pace"
    assert env.post("/api/zones", {**new, "key": "tempo_hard"}).status_code == 409       # key taken
    assert env.post("/api/zones", {**new, "key": "none"}).status_code == 422              # reserved
    assert env.post("/api/zones", {**new, "key": "Not Valid"}).status_code == 422
    up = env.put("/api/zones/tempo_hard", {**r.json()["zone"], "name": "Tempo harder"})
    assert up.json()["zone"]["name"] == "Tempo harder"
    assert env.put("/api/zones/tempo_hard", {**r.json()["zone"], "key": "other"}).status_code == 422
    assert env.put("/api/zones/zzz", new).status_code == 404
    assert env.delete("/api/zones/tempo_hard").json() == {"deleted": "tempo_hard"}
    assert env.get("/api/zones/tempo_hard").status_code == 404


def test_deleting_a_zone_in_use_is_refused_with_where_used(env):
    r = env.delete("/api/zones/ga_cap")
    assert r.status_code == 409 and r.json()["detail"]["where_used"]["workouts"]
    assert r.json()["detail"]["where_used"]["types"], "the GA type's default zone"
    assert any(t["key"] == "ga_cap" for t in env.get("/api/zones").json() and [x["zone"] for x in env.get("/api/zones").json()])


def test_types_in_display_order_and_removing_a_used_type_is_refused(env):
    types = env.get("/api/types").json()
    from alex.profile import type_order
    assert [t["key"] for t in types] == type_order(M.load_workspace(env.ws()))
    r = env.put("/api/types", [t for t in types if t["key"] != "vo2max"])
    assert r.status_code == 409 and "wo_vo2" in r.json()["detail"]["where_used"]["workouts"]
    assert any(t["key"] == "vo2max" for t in env.get("/api/types").json())
    extra = {"key": "fartlek", "name": "Fartlek", "sport": "run", "color": "#AABBCC", "default_zone": "ga_cap"}
    r = env.put("/api/types", types + [extra])
    assert r.status_code == 200 and any(t["key"] == "fartlek" for t in r.json())
    assert env.put("/api/types", types + [extra, extra]).status_code == 422                  # duplicate key
    renamed = [dict(t, name="VO2 max!") if t["key"] == "vo2max" else t for t in types + [extra]]
    assert env.put("/api/types", renamed).status_code == 200
    assert next(w for w in env.ws()["workouts"] if w["id"] == "wo_vo2")["type"] == "vo2max"   # a rename rewrites nothing
    assert env.put("/api/types", types).status_code == 200                                   # unused type can go


def test_strength_phases(env):
    phases = env.get("/api/strength-phases").json()
    assert {p["key"] for p in phases} >= {"A", "B", "C"}
    r = env.put("/api/strength-phases", phases + [{"key": "D", "phase": "Test"}])
    assert r.status_code == 200 and any(p["key"] == "D" for p in r.json())
    assert env.put("/api/strength-phases", phases + [{"key": "A"}]).status_code == 422


# ----------------------------------------------------------------------------- libraries
SET = {"id": "", "name": "5 hill reps", "sport": "run", "kind": "Hill repeats", "pattern": False, "sets": 1,
       "skip_last_recovery": True, "between_sets": None, "name_override": None,
       "segments": [{"reps": 5, "length": 60, "unit": "s", "target": "hill_effort", "note": None,
                     "recovery": {"by": "Time", "time": "1:30", "target": "jog", "note": None}}]}


def test_set_library_crud_and_filters(env):
    r = env.post("/api/sets", SET)
    assert r.status_code == 201 and r.json()["id"] == "set_5_hill_reps"
    assert env.post("/api/sets", SET).json()["id"] == "set_5_hill_reps_2"                    # slug clash -> _2
    assert env.post("/api/sets", {**SET, "id": "set_5_hill_reps"}).status_code == 409
    assert env.post("/api/sets", {**SET, "id": "Bad Id"}).status_code == 422
    assert env.get("/api/sets/set_5_hill_reps").json()["name"] == "5 hill reps"
    assert env.put("/api/sets/set_5_hill_reps", {**SET, "id": "", "name": "5 hills"}).json()["name"] == "5 hills"
    assert env.put("/api/sets/set_5_hill_reps", {**SET, "id": "set_other"}).status_code == 422      # ids are stable
    assert env.put("/api/sets/set_nope", SET).status_code == 404
    kinds = {s["kind"] for s in env.get("/api/sets").json()}
    assert "Hill repeats" in kinds and "VO2max" in kinds
    only = env.get("/api/sets", params={"kind": "Hill repeats"}).json()
    assert only and all(s["kind"] == "Hill repeats" for s in only)
    assert env.get("/api/sets", params={"sport": "swim"}).json() == []
    assert env.delete("/api/sets/set_5_hill_reps_2").json() == {"deleted": "set_5_hill_reps_2"}
    assert env.get("/api/sets/set_5_hill_reps_2").status_code == 404


def test_parallel_creates_never_lose_an_item(env):
    """Write requests run one at a time: eight clients creating a set of the same name get eight different ids."""
    import threading
    results = []

    def make():
        results.append(env.client.post("/api/sets", json=SET))
    threads = [threading.Thread(target=make) for _ in range(8)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert [r.status_code for r in results] == [201] * 8
    ids = sorted(r.json()["id"] for r in results)
    assert len(set(ids)) == 8 and ids[0] == "set_5_hill_reps"
    assert len([s for s in env.get("/api/sets").json() if s["name"] == "5 hill reps"]) == 8


def test_deleting_a_set_in_use_is_refused(env):
    r = env.delete("/api/sets/set_vo2_reps")
    assert r.status_code == 409
    wu = r.json()["detail"]["where_used"]
    assert wu["workouts"] == ["wo_vo2"] and wu["calendar_future"] > 0 and wu["plans"]


WORKOUT = {"id": "", "name": "Easy 5", "sport": "run", "type": "recovery", "name_pattern": "Easy five · {km} km",
           "description": "", "fill_min_km": None, "halfway": False,
           "blocks": [{"id": "b1", "kind": "step", "type": "Run", "ends": "Fill", "share": 1}]}


def test_workout_library_crud(env):
    r = env.post("/api/workouts", WORKOUT)
    assert r.status_code == 201 and r.json()["id"] == "wo_easy_5"
    assert [w["id"] for w in env.get("/api/workouts", params={"q": "easy 5"}).json()] == ["wo_easy_5"]
    assert all(w["type"] == "vo2max" for w in env.get("/api/workouts", params={"type": "vo2max"}).json())
    up = env.put("/api/workouts/wo_easy_5", {**WORKOUT, "description": "Just easy"})
    assert up.json()["description"] == "Just easy"
    assert env.delete("/api/workouts/wo_easy_5").status_code == 200
    assert env.get("/api/workouts/wo_easy_5").status_code == 404


def test_a_workout_on_the_calendar_or_in_a_plan_cannot_be_deleted(env):
    r = env.delete("/api/workouts/wo_ga")
    assert r.status_code == 409 and r.json()["detail"]["where_used"]["calendar_future"] > 0


def test_frozen_days_do_not_block_a_delete(env, clock):
    """architecture.md#frozen-past-days: deleting a workout used only by frozen days is allowed; where-used says they
    are past."""
    assert env.post("/api/workouts", WORKOUT).status_code == 201
    free = env.free_dates("2026-10-23")[0]
    day = {"id": "", "date": free, "sport": "run", "workout": "wo_easy_5", "km": 6}
    made = env.post("/api/calendar", day)
    assert made.status_code == 201, made.text
    e = made.json()
    assert env.delete("/api/workouts/wo_easy_5").status_code == 409
    clock.set(2026, 11, 20)                                       # the day has passed: the next call freezes it
    wu = env.get("/api/where-used", params={"kind": "workout", "id": "wo_easy_5"}).json()
    assert wu["calendar_past"] == 1 and wu["calendar_future"] == 0
    assert [x for x in env.calendar() if x["id"] == e["id"]][0]["frozen"] is True
    assert env.delete("/api/workouts/wo_easy_5").status_code == 200


def test_plan_library_crud_and_delete_blocked_while_applied(env):
    plan = {"id": "", "name": "Tiny", "sport": "run", "weeks": 1, "anchor": "start", "week_labels": ["W1"],
            "days": [{"week": 1, "weekday": "Tue", "workout": "wo_ga", "km": 8}]}
    r = env.post("/api/plans", plan)
    assert r.status_code == 201 and r.json()["id"] == "plan_tiny"
    assert env.put("/api/plans/plan_tiny", {**plan, "id": "", "notes": "x"}).json()["notes"] == "x"
    assert env.get("/api/plans", params={"sport": "run"}).json()
    assert env.get("/api/plans/plan_tiny").json()["days"][0]["workout"] == "wo_ga"
    env.post("/api/plans/plan_tiny/apply", {"anchor_date": "2027-03-01", "anchor": "start", "on_conflict": "skip"})
    r = env.delete("/api/plans/plan_tiny")
    assert r.status_code == 409 and "applied" in r.json()["error"]
    inst = env.instances()["Tiny"]
    assert env.delete(f"/api/calendar/instances/{inst['id']}").status_code == 200
    assert env.delete("/api/plans/plan_tiny").json() == {"deleted": "plan_tiny"}


# ----------------------------------------------------------------------------- where-used and impact
def test_where_used_by_kind(env):
    wu = lambda kind, id_: env.get("/api/where-used", params={"kind": kind, "id": id_}).json()
    s = wu("set", "set_vo2_reps")
    assert s["workouts"] == ["wo_vo2"] and s["calendar_future"] > 0 and s["calendar_on_garmin"] == 0
    w = wu("workout", "wo_vo2")
    assert w["plans"] and w["calendar_future"] == s["calendar_future"]
    t = wu("zone", "ga_cap")
    assert t["types"] and "wo_ga" in t["workouts"] and "type" in t["workout_via"]["wo_ga"]
    assert set(t["workout_via"]) == set(t["workouts"])
    assert wu("type", "vo2max")["workouts"] == ["wo_vo2"]
    assert wu("plan", "plan_base")["calendar_future"] > 0
    assert wu("strength", "A")["calendar_future"] > 0
    assert wu("workout", "wo_nope") == {"workouts": [], "plans": [], "sets": [], "types": [], "templates": [],
                                        "calendar_future": 0, "calendar_past": 0, "calendar_on_garmin": 0, "workout_via": {}}
    assert env.get("/api/where-used", params={"kind": "bogus", "id": "x"}).status_code == 422


def test_impact_counts_the_future_days_that_change(env):
    prof = env.get("/api/profile").json()
    prof["run"]["paces"]["vo2"] = "4:20"
    r = env.post("/api/impact", {"kind": "profile", "after": prof})
    assert r.status_code == 200
    imp = r.json()
    n_vo2_days = sum(1 for e in env.calendar() if e["workout"] in ("wo_vo2",) and not e["frozen"])
    assert 0 < imp["future_days"] <= len([e for e in env.calendar() if not e["frozen"]])
    assert imp["future_days"] >= n_vo2_days - 2 and imp["on_garmin"] == 0 and len(imp["sample"]) <= 5
    # a workout rename changes the Garmin names of its days
    wo = next(w for w in env.ws()["workouts"] if w["id"] == "wo_hills")
    after = {**wo, "name_pattern": wo["name_pattern"].replace("Hills", "Hill repeats")}
    r = env.post("/api/impact", {"kind": "workout", "id": "wo_hills", "after": after}).json()
    assert r["renamed"] == r["future_days"] > 0
    nothing = env.post("/api/impact", {"kind": "settings", "after": {**env.get("/api/settings").json(), "workspace_name": "x"}})
    assert nothing.json()["future_days"] == 0
    assert env.post("/api/impact", {"kind": "set", "id": "set_vo2_reps", "after": {"bogus": 1}}).status_code == 422


# ----------------------------------------------------------------------------- undo / redo / change log
def test_change_log_undo_and_redo(env):
    assert env.get("/api/changes").json() == {"changes": [], "can_undo": False, "can_redo": False,
                                              "undo_label": None, "redo_label": None}
    assert env.post("/api/undo").status_code == 409                                         # nothing to undo
    s = env.get("/api/settings").json()
    env.put("/api/settings", {**s, "workspace_name": "One"})
    env.put("/api/settings", {**s, "workspace_name": "Two"})
    log = env.get("/api/changes").json()
    assert [c["label"] for c in log["changes"]] == ["Edit settings", "Edit settings"] and log["can_undo"]
    assert log["undo_label"] == "Edit settings" and not log["can_redo"]
    r = env.post("/api/undo")
    assert r.json()["change"]["id"] == log["changes"][1]["id"] and env.get("/api/settings").json()["workspace_name"] == "One"
    assert env.get("/api/changes").json()["can_redo"] is True
    assert env.post("/api/redo").status_code == 200 and env.get("/api/settings").json()["workspace_name"] == "Two"
    assert env.post("/api/redo").status_code == 409
    assert len(env.get("/api/changes", params={"limit": 1}).json()["changes"]) == 1
    assert env.get("/api/changes", params={"limit": 51}).status_code == 422


def test_apply_undo_redo_undo_gives_one_row_with_the_right_undone(env):
    """Fix pack 1 (fix 7): an undo or redo flips "undone" on the original row and adds no row of its own."""
    s = env.get("/api/settings").json()
    r = env.put("/api/settings", {**s, "workspace_name": "One"})
    cid = r.headers["X-Change-Id"]
    rows = lambda: [(c["id"], c["undone"]) for c in env.get("/api/changes").json()["changes"]]    # noqa: E731
    assert rows() == [(cid, False)]
    for step, undone in (("undo", True), ("redo", False), ("undo", True)):
        res = env.post(f"/api/{step}")
        assert res.status_code == 200 and res.headers["X-Change-Id"] == cid and res.json()["change"]["id"] == cid
        assert rows() == [(cid, undone)]
    log = env.get("/api/changes").json()
    assert log["can_redo"] and not log["can_undo"]


def test_undo_with_a_stale_etag_is_refused(env):
    s = env.get("/api/settings").json()
    env.put("/api/settings", {**s, "workspace_name": "One"})
    r = env.post("/api/undo", headers={"If-Match": "0000000000000000"})
    assert r.status_code == 409


# ----------------------------------------------------------------------------- the lock (QoL-3)
def test_a_second_instance_opens_read_only_and_writes_answer_423(make_env, env):
    other = make_env(imported=False, name="data", host="PC-B", folder=env.folder)
    lock = other.get("/api/lock").json()
    assert lock["read_only"] and not lock["mine"] and lock["holder_host"] == "PC-A" and not lock["stale"]
    assert other.get("/api/workspace").json()["read_only"] is True
    r = other.put("/api/settings", {**other.get("/api/settings").json(), "workspace_name": "X"})
    assert r.status_code == 423 and r.json()["detail"]["holder"]["host"] == "PC-A"
    assert other.post("/api/calendar/bulk", {"label": "x", "ops": []}).status_code == 200      # nothing to write
    assert other.get("/api/validate").status_code == 200                      # reads still work
    assert other.get("/api/export/ics").status_code == 200
    assert env.get("/api/lock").json()["mine"] is True


def test_take_over_turns_the_other_instance_read_only_and_clears_its_undo(make_env, env):
    s = env.get("/api/settings").json()
    env.put("/api/settings", {**s, "workspace_name": "From A"})
    assert env.get("/api/changes").json()["can_undo"]
    other = make_env(imported=False, name="data", host="PC-B", folder=env.folder)
    r = other.post("/api/lock/take-over")
    assert r.status_code == 200 and r.json()["mine"] and not r.json()["read_only"]
    assert other.get("/api/settings").json()["workspace_name"] == "From A"       # the file was read again first
    assert other.put("/api/settings", {**s, "workspace_name": "From B"}).status_code == 200
    # A notices at its next heartbeat or write
    assert env.state.heartbeat_once() is False
    assert env.get("/api/changes").json()["can_undo"] is False
    assert env.put("/api/settings", {**s, "workspace_name": "late"}).status_code == 423
    assert env.get("/api/lock").json()["holder_host"] == "PC-B"


def test_a_stale_lock_is_offered_and_a_dead_process_on_this_host_is_taken_silently(make_env, tmp_path, template_folder, clock):
    import shutil
    folder = tmp_path / "stale"
    shutil.copytree(template_folder, folder)
    from alex.store import WorkspaceLock
    old = WorkspaceLock(folder, session="old", host="LAPTOP-X", pid=4242, clock=lambda: clock.now)
    old.take_over()
    clock.set(2026, 10, 22, 9, 45)                                                  # 15 minutes later: no heartbeat
    env = make_env(imported=False, name="stale", host="PC-A", folder=folder)
    lock = env.get("/api/lock").json()
    assert lock["stale"] and lock["read_only"] and lock["holder_host"] == "LAPTOP-X"
    assert env.post("/api/lock/take-over").json()["mine"]
    # same host, process gone: taken without asking at open
    folder2 = tmp_path / "dead"
    shutil.copytree(template_folder, folder2)
    import os
    WorkspaceLock(folder2, session="old2", host="PC-Z", pid=os.getpid() + 123456, clock=lambda: clock.now).take_over()
    env2 = make_env(imported=False, name="dead", host="PC-Z", folder=folder2)
    assert env2.get("/api/lock").json()["mine"] is True


def test_changed_on_disk_is_a_409_and_reload_fixes_it(env):
    s = env.get("/api/settings").json()
    path = env.folder / "workspace.json"
    data = json.loads(path.read_text(encoding="utf-8"))
    data["settings"]["workspace_name"] = "Edited by OneDrive"
    path.write_text(json.dumps(data, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
    assert env.get("/api/lock").json()["changed_on_disk"] is True
    r = env.put("/api/settings", {**s, "workspace_name": "mine"})
    assert r.status_code == 409 and r.json()["detail"] == {"changed_on_disk": True}
    r = env.post("/api/workspace/reload")
    assert r.status_code == 200 and r.json()["workspace"]["settings"]["workspace_name"] == "Edited by OneDrive"
    assert env.get("/api/lock").json()["changed_on_disk"] is False
    assert env.put("/api/settings", {**s, "workspace_name": "mine"}).status_code == 200


def test_one_drive_conflict_copies_are_listed(env):
    (env.folder / "workspace-LAPTOP-X.json").write_text("{}", encoding="utf-8")
    assert env.get("/api/lock").json()["conflict_copies"] == ["workspace-LAPTOP-X.json"]


# ----------------------------------------------------------------------------- backups
def test_backups_list_and_restore(env, clock):
    assert env.get("/api/backups").json() == []
    original = env.file_bytes()
    s = env.get("/api/settings").json()
    env.put("/api/settings", {**s, "workspace_name": "Changed"})                    # first save: a periodic backup
    rows = env.get("/api/backups").json()
    assert len(rows) == 1 and rows[0]["reason"] == "periodic" and rows[0]["size"] > 1000
    name = rows[0]["name"]
    assert (env.folder / "backups" / name).read_bytes() == original
    r = env.post(f"/api/backups/{name}/restore")
    assert r.status_code == 200 and r.json()["workspace"]["settings"]["workspace_name"] != "Changed"
    assert env.file_bytes() == original
    reasons = [b["reason"] for b in env.get("/api/backups").json()]
    assert "before restore" in reasons
    assert env.get("/api/changes").json()["can_undo"] is False                      # restore clears undo
    assert env.post("/api/backups/workspace-20000101-000000.json/restore").status_code == 404
    assert env.post("/api/backups/workspace.json/restore").status_code == 404                # only backups, by name
    assert env.post("/api/backups/..%2Fworkspace.json/restore").status_code in (404, 405)    # never a path out of backups/
    assert env.post(f"/api/backups/{name}/restore", headers={"If-Match": "0" * 16}).status_code == 409


def test_a_corrupted_workspace_is_refused_and_a_backup_restores_it(make_env, env, tmp_path):
    s = env.get("/api/settings").json()
    env.put("/api/settings", {**s, "workspace_name": "Good"})
    env.post("/api/plans/plan_marathon_16w/apply", {"anchor_date": "2028-08-20", "anchor": "race"})   # a backup exists
    env.state.close()
    (env.folder / "workspace.json").write_text("{ this is not json", encoding="utf-8")
    other = make_env(imported=False, name="data", host="PC-A", folder=env.folder)
    r = other.get("/api/workspace")
    assert r.status_code == 500 and r.json()["detail"]["backup"]
    assert (env.folder / "workspace.json").read_text(encoding="utf-8") == "{ this is not json"      # left untouched
    name = other.get("/api/backups").json()[0]["name"]
    assert other.post(f"/api/backups/{name}/restore").status_code == 200
    assert len(other.ws()["calendar"]) == SAMPLE_DAYS


# ----------------------------------------------------------------------------- errors and the contract
def test_unknown_paths_and_ids_use_the_error_shape(env):
    r = env.get("/api/nope")
    assert r.status_code == 404 and r.json() == {"error": "Not Found", "issues": []}
    r = env.get("/api/calendar/c_nope")
    assert r.status_code == 404 and r.json()["issues"][0]["where"]["kind"] == "request"
    r = env.get("/api/calendar", params={"from": "20/12/2026"})
    assert r.status_code == 422 and r.json()["issues"][0]["where"]["field"] == "from"


# ----------------------------------------------------------------------------- phase 1 fix pack (Oct 28, 2026): the schema on every write, midnight, nesting, the 500 shape, the .ics auto-export, the sport
D = dt.date.fromisoformat


def free_past_date(env, before="2026-10-21"):
    taken = {e["date"] for e in env.calendar()}
    d = D(before)
    while d.isoformat() in taken:
        d -= dt.timedelta(days=1)
    return d.isoformat()


def new_entry(env, date, workout="wo_ga", km=8, **kw):
    return {"id": "", "date": date, "sport": "run", "workout": workout, "km": km, "overrides": {}, "removed": [],
            "added": [], "local_blocks": None, "strength": None, "note": None, "halfway": None, "week": None,
            "phase": None, "from_plan": None, "garmin": None, "frozen": False, "custom_steps": None, "actual": None, **kw}


def test_writes_that_break_the_schema_are_refused_with_issues(env):
    wo = env.get("/api/workouts/wo_ga").json()
    cases = [
        (["blocks", 0, "km"], -1, "blocks.0.km"),                    # km > 0
        (["blocks", 0, "id"], "x1", "blocks.0.id"),                  # block id pattern
        (["blocks", 0, "type"], "Jog", "blocks.0.type"),             # enum
        (["type"], "Not A Key", "type"),                             # key pattern
    ]
    for path, value, field in cases:
        bad = copy.deepcopy(wo)
        node = bad
        for k in path[:-1]:
            node = node[k]
        node[path[-1]] = value
        r = env.put("/api/workouts/wo_ga", bad)
        assert r.status_code == 422, (path, r.text)
        assert r.json()["issues"][0]["where"] == {"kind": "workout", "id": "wo_ga", "field": field}, r.json()
    e = next(x for x in env.calendar() if not x["frozen"])
    for change, field in (({"km": 0}, "km"), ({"overrides": {"b1": {"time": "4:7"}}}, "overrides.b1.time"),
                          ({"note": 5}, None)):
        r = env.put(f"/api/calendar/{e['id']}", {**e, **change})
        assert r.status_code == 422, (change, r.text)
        if field:
            assert r.json()["issues"][0]["where"]["field"] == field
    s = env.get("/api/settings").json()
    r = env.put("/api/settings", {**s, "default_pace": "6:75"})
    assert r.status_code == 422 and r.json()["issues"][0]["where"] == {"kind": "settings", "id": None, "field": "default_pace"}


def test_long_names_make_ids_that_fit_the_schema(env):
    name = "A very long set name " * 6
    s = env.get("/api/sets/set_vo2_reps").json()
    a = env.post("/api/sets", {**s, "id": "", "name": name}).json()
    b = env.post("/api/sets", {**s, "id": "", "name": name}).json()
    assert len(a["id"]) <= 60 and len(b["id"]) <= 60 and a["id"] != b["id"] and b["id"].endswith("_2")
    t = env.get("/api/zones").json()[0]["zone"]
    z = env.post("/api/zones", {**t, "key": "", "name": "Zone " + "x" * 80}).json()
    assert len(z["zone"]["key"]) <= 40 and re.fullmatch(r"[a-z0-9][a-z0-9_]*", z["zone"]["key"])
    w = env.get("/api/workouts/wo_ga").json()
    assert len(env.post("/api/workouts", {**w, "id": "", "name": name}).json()["id"]) <= 60


def test_a_long_series_of_normal_calls_leaves_a_workspace_that_matches_the_schema(env):
    jsonschema = pytest.importorskip("jsonschema")
    schema = json.loads((ROOT / "docs" / "schema" / "workspace.schema.json").read_text(encoding="utf-8"))
    v = jsonschema.Draft202012Validator(schema)

    def check(step):
        data = json.loads(env.file_bytes().decode("utf-8"))
        errors = sorted(v.iter_errors(data), key=lambda e: list(e.path))
        assert not errors, f"after {step}: " + "; ".join(f"{list(e.path)}: {e.message}" for e in errors[:5])
    check("import")
    s = env.get("/api/settings").json()
    env.put("/api/settings", {**s, "workspace_name": "Season", "ics_auto_export": True}); check("settings")
    p = env.get("/api/profile").json()
    p["hr"]["lthr"] = 165
    env.put("/api/profile", p); check("profile")
    t = env.get("/api/zones").json()[0]["zone"]
    env.post("/api/zones", {**t, "key": "", "name": "New zone"}); check("zone")
    st = env.get("/api/sets/set_vo2_reps").json()
    env.post("/api/sets", {**st, "id": "", "name": "VO2 copy × 6"}); check("set")
    wo = env.get("/api/workouts/wo_vo2").json()
    env.post("/api/workouts", {**wo, "id": "", "name": "VO2 copy"}); check("workout")
    env.post("/api/plans/from-calendar", {"from": "2027-04-26", "to": "2027-08-15", "name": "Marathon again",
                                          "races": {"2027-08-15": "final"}}); check("from calendar")
    env.post("/api/plans/plan_marathon_again/apply", {"anchor_date": "2028-08-20", "anchor": "race", "day_shift": -1})
    check("apply")
    inst = [i for i in env.get("/api/calendar/instances").json() if i["plan_name"] == "Marathon again"][0]["instance"]
    env.post(f"/api/calendar/instances/{inst['id']}/shift", {"move_days": 7}); check("shift")
    e = next(x for x in env.calendar() if not x["frozen"] and x["workout"] == "wo_ga")
    env.put(f"/api/calendar/{e['id']}", {**e, "km": e["km"] + 1, "note": "hills",
                                          "added": [{"after": "b1", "block": {"id": "d1", "kind": "set", "set": "set_str_6x100"}}]})
    check("day edit")
    env.post(f"/api/calendar/{e['id']}/save-as-workout", {"name": "GA plus"}); check("save as workout")
    env.post("/api/calendar", new_entry(env, env.free_dates("2028-12-01")[0])); check("create")
    env.post("/api/calendar", new_entry(env, free_past_date(env))); check("create past")
    env.post("/api/calendar/bulk", {"label": "Bulk", "ops": [{"op": "create", "entry": new_entry(env, d)}
                                                             for d in env.free_dates("2029-01-01", 3)]}); check("bulk")
    env.delete(f"/api/calendar/instances/{env.instances()['Base and 10K']['id']}"); check("remove plan")
    env.post("/api/plans/plan_base/archive"); check("archive")
    env.post("/api/undo"); env.post("/api/undo"); env.post("/api/redo"); check("undo / redo")
    env.clock.set(2027, 1, 10)
    env.get("/api/workspace"); check("freeze pass")


def test_the_schema_checker_agrees_with_jsonschema():
    jsonschema = pytest.importorskip("jsonschema")
    from alex import schema_check
    schema = schema_check.load_schema()
    v = jsonschema.Draft202012Validator(schema)
    base = json.loads((ROOT / "tests" / "fixtures" / "workspace_wpd.json").read_text(encoding="utf-8"))
    variants = [base]
    for mutate in (lambda d: d["calendar"][0].update(km=-3), lambda d: d["plans"][0]["days"][0].update(id="day1"),
                   lambda d: d["sets"][0].update(id="set_" + "x" * 70), lambda d: d["settings"].update(week_starts="Tue"),
                   lambda d: d["workouts"][0]["blocks"][0].update(kind="set"),
                   lambda d: d["plans"][0]["days"][0].update(race="final"),
                   lambda d: d["zones"][0].update(key="none"), lambda d: d["calendar"][0].update(extra=1),
                   lambda d: d["plan_instances"][0].update(day_shift=4), lambda d: d["profile"]["hr"].update(max=True)):
        d = copy.deepcopy(base)
        mutate(d)
        variants.append(d)
    for d in variants:
        assert bool(schema_check.workspace_errors(d)) == (not v.is_valid(d))


def test_the_freeze_pass_after_midnight_doesnt_make_the_next_write_stale(env):
    tag = env.etag()
    env.clock.set(2026, 10, 23, 0, 5)
    lk = env.get("/api/lock")                                     # the 30 s lock poll runs the freeze pass
    assert lk.status_code == 200 and env.etag() != tag            # the file changed (a system change)
    s = env.get("/api/settings").json()
    r = env.put("/api/settings", {**s, "fill_round_km": 1.0}, headers={"If-Match": tag})
    assert r.status_code == 200, r.text
    # a user change elsewhere still makes an old etag stale
    r = env.put("/api/settings", {**s, "fill_round_km": 0.5}, headers={"If-Match": tag})
    assert r.status_code == 409 and r.json()["detail"]["etag"] == env.etag()


def test_nested_repeats_and_sets_inside_repeats_are_refused_on_write(env):
    wo = env.get("/api/workouts").json()[0]
    nested = {**copy.deepcopy(wo), "id": "wo_nested_probe", "name": "Nested probe"}
    nested["blocks"] = nested["blocks"] + [{"id": "b90", "kind": "repeat", "reps": 2, "blocks": [
        {"id": "b91", "kind": "repeat", "reps": 2, "blocks": [{"id": "b92", "kind": "step", "type": "Run", "ends": "Time",
                                                              "time": "1:00"}]}]}]
    r = env.post("/api/workouts", nested)
    assert r.status_code == 422 and "nest 2 deep" in r.json()["error"]
    assert r.json()["issues"][0]["where"] == {"kind": "workout", "id": "wo_nested_probe", "field": "blocks"}
    set_in = {**nested, "blocks": wo["blocks"] + [{"id": "b90", "kind": "repeat", "reps": 2, "blocks": [
        {"id": "b91", "kind": "set", "set": "set_str_6x100"}]}]}
    assert env.post("/api/workouts", set_in).status_code == 422
    assert env.get("/api/workouts/wo_nested_probe").status_code == 404
    # a day: a set added inside a day-local repeat
    e = next(x for x in env.calendar() if not x["frozen"] and x["workout"] == "wo_ga")
    local = [{"id": "b1", "kind": "repeat", "reps": 2, "blocks": [{"id": "b2", "kind": "set", "set": "set_str_6x100"}]},
             {"id": "b5", "kind": "step", "type": "Run", "ends": "Fill"}]
    assert env.put(f"/api/calendar/{e['id']}", {**e, "local_blocks": local}).status_code == 422


def test_an_unexpected_error_answers_500_in_the_error_shape(env, monkeypatch):
    from fastapi.testclient import TestClient
    from alex import ops
    from conftest import BASE_URL
    monkeypatch.setattr(ops, "weeks", lambda *a, **k: 1 / 0)
    client = TestClient(env.client.app, base_url=BASE_URL, raise_server_exceptions=False)
    r = client.get("/api/weeks")
    assert r.status_code == 500 and r.json()["error"].startswith("internal error (ZeroDivisionError")
    assert r.json()["issues"][0]["where"]["kind"] == "request"


def test_restore_and_reload_rerun_the_ics_auto_export_and_a_failure_is_visible(env, monkeypatch):
    s = env.get("/api/settings").json()
    env.put("/api/settings", {**s, "ics_auto_export": True})
    ics = env.folder / "exports" / "plan.ics"
    assert ics.exists()
    first = ics.read_bytes()
    e = next(x for x in env.calendar() if not x["frozen"])
    env.put(f"/api/calendar/{e['id']}", {**e, "note": "rerun me"})
    assert b"rerun me" in unfold(ics.read_bytes())
    oldest = env.get("/api/backups").json()[-1]["name"]                # before the auto-export was switched on
    assert env.post(f"/api/backups/{oldest}/restore").status_code == 200
    ics.unlink()
    back = next(b["name"] for b in env.get("/api/backups").json() if b["reason"] == "before restore")
    assert env.post(f"/api/backups/{back}/restore").status_code == 200
    assert ics.exists() and b"rerun me" in unfold(ics.read_bytes())           # the export follows the restored file
    ics.unlink()
    assert env.post("/api/workspace/reload").status_code == 200 and ics.exists()
    # a failing export: the write still saves, and says so (header + an issue in /api/validate)
    from alex import exports
    monkeypatch.setattr(exports, "ics_text", lambda *a, **k: (_ for _ in ()).throw(OSError("disk full")))
    r = env.put(f"/api/calendar/{e['id']}", {**env.get(f"/api/calendar/{e['id']}").json(), "note": "x"})
    assert r.status_code == 200 and "disk full" in r.headers["x-alex-warning"]
    v = env.get("/api/validate").json()
    assert any(i["where"]["field"] == "ics_auto_export" and "disk full" in i["message"] for i in v["issues"])
    monkeypatch.undo()
    env.put(f"/api/calendar/{e['id']}", {**env.get(f"/api/calendar/{e['id']}").json(), "note": "y"})
    assert not any(i["where"]["field"] == "ics_auto_export" for i in env.get("/api/validate").json()["issues"])
    assert first


def test_api_writes_take_the_sport_from_the_workspace(env):
    wo = env.get("/api/workouts/wo_ga").json()
    r = env.post("/api/workouts", {**wo, "id": "", "name": "No sport", "sport": ""})
    assert r.status_code == 201 and r.json()["sport"] == "run"
    e = new_entry(env, env.free_dates("2028-02-01")[0])
    e["sport"] = ""
    assert env.post("/api/calendar", e).json()["sport"] == "run"


# ----------------------------------------------------------------------------- phase 1 fix pack 2 (Oct 29, 2026): the store migrates an old file
def wpd_instance_days(wpd_env, inst):
    return {e["from_plan"]["day"]: e for e in wpd_env.calendar() if e["from_plan"] and e["from_plan"]["instance"] == inst}


def test_the_store_migrates_an_old_workspace_file_with_a_backup_and_the_app_runs_on_it(make_env, tmp_path):
    folder = tmp_path / "old"
    folder.mkdir()
    raw = json.dumps(old_format(wpd_data()), indent=1).encode("utf-8")
    (folder / "workspace.json").write_bytes(raw)
    wpd_env = make_env(imported=False, folder=folder)
    assert wpd_env.get("/api/setup").json()["load_error"] is None
    saved = json.loads((folder / "workspace.json").read_text(encoding="utf-8"))
    assert saved["schema"] == 9 and all(d["id"] for d in saved["plans"][0]["days"]) and "zones" in saved
    assert all(set(o) <= {"day", "action", "date"} for o in saved["plan_instances"][0]["overrides"])
    b = wpd_env.get("/api/backups").json()
    assert [x["reason"] for x in b] == ["schema migration to schema 9"]
    assert (folder / "backups" / b[0]["name"]).read_bytes() == raw                  # the old file, untouched
    base = sorted(i.message for i in validate(M.load_workspace(wpd_data())))          # the fixture's own issues
    assert sorted(i["message"] for i in wpd_env.get("/api/validate").json()["issues"]) == base
    # the migrated instance matches its entries by the new ids: a shift moves them
    days = wpd_instance_days(wpd_env, "pi_01")
    plan_ids = {d["id"] for d in wpd_env.get("/api/plans/plan_10k_4w").json()["days"]}
    assert len(days) == 4 and set(days) <= plan_ids
    s = wpd_env.post("/api/calendar/instances/pi_01/shift", {"move_days": 7})
    assert s.status_code == 200 and sorted(s.json()["updated"]) == sorted(e["id"] for e in days.values())


# ----------------------------------------------------------------------------- pre-gate data pack (Nov 2, 2026): /api/zones (D-W86), the store migrates a schema 2 file
def test_the_api_serves_zones_and_no_targets(env):
    rows = env.get("/api/zones").json()
    assert rows and all("zone" in r and "target" not in r for r in rows)
    assert env.get("/api/targets").status_code == 404
    ws = env.ws()
    assert "zones" in ws and "targets" not in ws and ws["schema"] == 9
    one = rows[0]["zone"]["key"]
    assert env.get(f"/api/zones/{one}").json()["zone"]["key"] == one
    assert env.get(f"/api/where-used?kind=zone&id={one}").status_code == 200
    assert env.get(f"/api/where-used?kind=target&id={one}").status_code == 422
    r = env.post("/api/impact", {"kind": "zone", "id": one, "after": rows[0]["zone"]})
    assert r.status_code == 200
    # an issue about a zone says so
    ws2 = M.load_workspace(env.ws())
    ws2.zones[0].hr = M.HrSpec(basis="max", low_pct=95, high_pct=90)
    from alex.validate import validate
    assert {i.where.kind for i in validate(ws2)} >= {"zone"}


def test_the_store_backs_up_and_migrates_a_schema_2_file(make_env, tmp_path):
    folder = tmp_path / "v2"
    folder.mkdir()
    raw = json.dumps(v2_file(), indent=1).encode("utf-8")
    (folder / "workspace.json").write_bytes(raw)
    env = make_env(imported=False, folder=folder)
    assert env.get("/api/setup").json()["load_error"] is None
    saved = json.loads((folder / "workspace.json").read_text(encoding="utf-8"))
    assert saved["schema"] == 9 and "zones" in saved and "targets" not in saved
    assert all("quality" in t for t in saved["types"])
    (b,) = env.get("/api/backups").json()
    assert b["reason"] == "schema migration to schema 9" and (folder / "backups" / b["name"]).read_bytes() == raw
    assert env.get("/api/zones").json() and env.get("/api/validate").status_code == 200
