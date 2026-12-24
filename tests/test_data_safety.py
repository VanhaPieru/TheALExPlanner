"""Nothing the user has saved or typed is lost to the app's own work on the plan: the pass after midnight, an upgrade of
the file, a folder open read-only, a lock file or a config.json that goes missing or can't be read.

Runs on the tracked fixture workspace. Clock: Oct 22, 2026.
"""
import json

import pytest

pytest.importorskip("fastapi")

CHANGE = {"from": "2026-10-23", "run": {"paces": {"easy": "5:40", "lt": "4:35"}}}


def planned_change(env, change=CHANGE):
    """A pace change planned for tomorrow; returns what the open window then holds (the profile and its etag)."""
    p = env.get("/api/profile").json()
    p["history"] = [change]
    r = env.put("/api/profile", p)
    assert r.status_code == 200, r.text
    return r.json(), {"If-Match": r.headers["ETag"]}


# ----------------------------------------------------------------------------- a window open past midnight
def test_a_window_open_past_midnight_keeps_the_new_paces(wpd_env):
    body, tag = planned_change(wpd_env)
    wpd_env.clock.set(2026, 10, 23, 8)
    assert wpd_env.get("/api/profile").json()["run"]["paces"]["easy"] == "5:40"
    body["name"] = "Renamed"
    body["run"]["paces"]["vo2"] = "4:10"
    r = wpd_env.put("/api/profile", body, headers=tag)
    assert r.status_code == 200, r.text                                     # what was typed is saved, nothing to reload
    out = r.json()
    assert out["name"] == "Renamed"
    assert {k: out["run"]["paces"][k] for k in ("easy", "lt", "vo2")} == {"easy": "5:40", "lt": "4:35", "vo2": "4:10"}
    assert out["history"][0]["applied"] is True
    out["name"] = "Again"                                                   # and the window goes on from the answer
    r = wpd_env.put("/api/profile", out, headers={"If-Match": r.headers["ETag"]})
    assert r.status_code == 200 and r.json()["run"]["paces"]["easy"] == "5:40"


def test_a_pace_typed_in_that_window_wins(wpd_env):
    body, tag = planned_change(wpd_env)
    wpd_env.clock.set(2026, 10, 23, 8)
    body["run"]["paces"]["easy"] = "5:50"
    paces = wpd_env.put("/api/profile", body, headers=tag).json()["run"]["paces"]
    assert paces["easy"] == "5:50" and paces["lt"] == "4:35"


def test_the_same_after_two_nights_and_a_value_that_was_not_there(wpd_env):
    p = wpd_env.get("/api/profile").json()
    p["history"] = [CHANGE, {"from": "2026-10-24", "hr": {"lthr": 168}}]
    r = wpd_env.put("/api/profile", p)
    body, tag = r.json(), {"If-Match": r.headers["ETag"]}
    for day in (23, 24):
        wpd_env.clock.set(2026, 10, day, 8)
        wpd_env.get("/api/lock")
    body["name"] = "Renamed"
    out = wpd_env.put("/api/profile", body, headers=tag).json()
    assert out["hr"]["lthr"] == 168 and out["run"]["paces"]["easy"] == "5:40" and out["name"] == "Renamed"


def test_the_old_paces_typed_after_a_reload_are_the_user_s(wpd_env):
    planned_change(wpd_env)
    wpd_env.clock.set(2026, 10, 23, 8)
    body = wpd_env.get("/api/profile").json()
    body["run"]["paces"]["easy"] = "6:00"
    r = wpd_env.put("/api/profile", body, headers={"If-Match": wpd_env.etag()})
    assert r.json()["run"]["paces"]["easy"] == "6:00"


def test_another_system_change_still_disturbs_no_window(wpd_env):
    tag = {"If-Match": wpd_env.etag()}
    body = wpd_env.get("/api/profile").json()
    wpd_env.clock.set(2026, 11, 26, 8)                                      # days freeze, the profile doesn't change
    wpd_env.get("/api/lock")
    r = wpd_env.put("/api/profile", {**body, "name": "Renamed"}, headers=tag)
    assert r.status_code == 200 and r.json()["name"] == "Renamed"


# ----------------------------------------------------------------------------- an edit during the pass
def test_an_edit_saved_during_the_pass_is_kept(wpd_env, monkeypatch):
    """Another request saves a note while the first one after midnight is freezing the days."""
    import threading
    from alex import appstate
    env = wpd_env
    env.clock.set(2026, 11, 26, 8)
    real, began, threads = appstate.pass_patches, threading.Event(), []

    def edit():
        began.wait(5)
        e = next(x for x in env.state.store.data()["calendar"] if x["id"] == "c_q1w2e3")
        env.state.store.apply_change({"label": "note", "patches": [
            {"path": ["calendar", "c_q1w2e3"], "after": dict(e, note="typed just now")}]})

    def slow(ws, *a, **k):
        out = real(ws, *a, **k)
        if not threads:
            threads.append(threading.Thread(target=edit))
            threads[0].start()
            began.set()
            threads[0].join(1)                       # the edit gets every chance to land between the read and the write
        return out
    monkeypatch.setattr(appstate, "pass_patches", slow)
    env.state._frozen_day = None
    env.get("/api/lock")
    threads[0].join(5)
    e = next(x for x in env.ws()["calendar"] if x["id"] == "c_q1w2e3")
    assert e["note"] == "typed just now" and e["frozen"]


# ----------------------------------------------------------------------------- an older file open read-only
def older_folder(tmp_path):
    """A folder whose file is of schema 3, and the lock another PC holds on it."""
    import datetime as dt
    from alex.store import WorkspaceLock
    from conftest import wpd_data
    folder = tmp_path / "shared"
    for p in (folder, folder / "backups", folder / "exports"):
        p.mkdir()
    data = wpd_data()
    data["settings"]["ics_auto_export"] = True
    raw = json.dumps(data).encode()
    (folder / "workspace.json").write_bytes(raw)
    lock = WorkspaceLock(folder, session="A", host="PC-A", clock=lambda: dt.datetime(2026, 10, 22, 9, 30))
    assert lock.acquire().state == "ours"
    return folder, raw


def files(folder):
    return {str(p.relative_to(folder)): p.read_bytes() for p in folder.rglob("*") if p.is_file()}


def test_a_read_only_open_of_an_older_file_writes_nothing(make_env, tmp_path):
    folder, raw = older_folder(tmp_path)
    before = files(folder)
    b = make_env(folder=folder, name="b", host="PC-B")
    assert b.get("/api/lock").json()["read_only"] is True
    assert b.ws()["schema"] == 9 and b.calendar()                           # it is shown as this version reads it
    assert b.post("/api/workspace/reload").status_code == 200
    assert b.put("/api/profile", {**b.get("/api/profile").json(), "name": "X"}).status_code == 423
    assert files(folder) == before


def test_the_upgrade_waits_for_the_first_write_of_the_pc_that_took_over(make_env, tmp_path):
    folder, raw = older_folder(tmp_path)
    b = make_env(folder=folder, name="b", host="PC-B")
    tag = b.etag()
    assert b.post("/api/lock/take-over").json()["mine"] is True
    b.clock.set(2026, 10, 22, 9, 31)
    r = b.put("/api/profile", {**b.get("/api/profile").json(), "name": "X"}, headers={"If-Match": tag})
    assert r.status_code == 200, r.text
    assert json.loads(b.file_bytes())["schema"] == 9 and json.loads(b.file_bytes())["profile"]["name"] == "X"
    rows = b.state.store.list_backups()
    assert [r.reason for r in rows] == ["schema migration to schema 9"]
    assert (folder / "backups" / rows[0].name).read_bytes() == raw
    b.put("/api/profile", {**b.get("/api/profile").json(), "name": "Y"})
    assert len(b.state.store.list_backups()) == 1                           # once


def test_with_the_lock_the_upgrade_is_done_at_the_open(make_env, tmp_path):
    folder, raw = older_folder(tmp_path)
    (folder / "workspace.lock").unlink()
    b = make_env(folder=folder, name="b", host="PC-B")
    assert json.loads(b.file_bytes())["schema"] == 9
    assert [r.reason for r in b.state.store.list_backups()] == ["schema migration to schema 9"]


# ----------------------------------------------------------------------------- the lock file disappears
def one_edit(env, name):
    return env.put("/api/profile", {**env.get("/api/profile").json(), "name": name})


@pytest.mark.parametrize("notice", ["beat", "write", "look"])
def test_a_lock_file_that_disappears_is_written_again_and_undo_stays(wpd_env, notice):
    env = wpd_env
    assert one_edit(env, "One").status_code == 200
    lock = env.folder / "workspace.lock"
    lock.unlink()
    if notice == "beat":
        assert env.state.heartbeat_once() is True
    elif notice == "write":
        assert one_edit(env, "Two").status_code == 200
        env.post("/api/undo")
    assert env.get("/api/lock").json()["mine"] is True and lock.exists()
    assert env.get("/api/changes").json()["can_undo"] is True
    env.post("/api/undo")
    assert env.get("/api/profile").json()["name"] != "One"


def test_not_when_another_pc_has_been_there(wpd_env, make_env):
    """The other PC took over, saved and closed: its lock is gone too, and this window must read the file again."""
    env = wpd_env
    one_edit(env, "One")
    other = make_env(imported=False, name="other", host="PC-B", folder=env.folder)
    assert other.post("/api/lock/take-over").json()["mine"] is True
    assert one_edit(other, "From B").status_code == 200
    other.state.close()
    assert not (env.folder / "workspace.lock").exists()
    assert env.state.heartbeat_once() is False
    assert env.get("/api/lock").json()["mine"] is False and one_edit(env, "late").status_code == 423
    assert not (env.folder / "workspace.lock").exists()


def test_a_window_that_was_read_only_stays_so_when_the_lock_goes(wpd_env, make_env):
    env = wpd_env
    other = make_env(imported=False, name="other", host="PC-B", folder=env.folder)
    env.state.close()
    assert other.state.heartbeat_once() is False and other.get("/api/lock").json()["read_only"] is True


# ----------------------------------------------------------------------------- a race result on a day that doesn't exist
RACES = [{"distance_km": 10, "time": "48:00", "date": "2026-10-01"}, {"distance_km": 5, "time": "24:00", "date": "2026-02-30"}]


def test_a_race_on_a_day_that_doesnt_exist_is_refused_and_named(wpd_env):
    env = wpd_env
    prof = env.get("/api/profile").json()
    before = env.file_bytes()
    r = env.put("/api/profile", {**prof, "run": {**prof["run"], "race_results": RACES}})
    assert r.status_code == 422 and r.json()["code"] == "ops.race_no_such_date", r.text
    assert r.json()["issues"][0]["where"] == {"kind": "profile", "id": None, "field": "run.race_results.1.date"}
    assert "2 (24:00)" in r.json()["error"] and env.file_bytes() == before
    for date in ("2028-02-29", None):                                       # a leap day, and no date
        good = {**prof, "run": {**prof["run"], "race_results": [{**RACES[1], "date": date}]}}
        assert env.put("/api/profile", good).status_code == 200


def test_a_file_that_holds_such_a_race_still_opens(wpd_env, make_env):
    env = wpd_env
    env.state.close()
    data = json.loads(env.file_bytes())
    data["profile"]["run"]["race_results"] = RACES
    (env.folder / "workspace.json").write_text(json.dumps(data), encoding="utf-8")
    again = make_env(folder=env.folder, name="again")
    assert again.get("/api/profile").json()["run"]["race_results"] == RACES
    assert "run.race_results.1.date" in [i["where"]["field"] for i in again.get("/api/validate").json()["issues"]]
