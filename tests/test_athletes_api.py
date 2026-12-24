"""QoL-23 athletes (docs/architecture.md#athletes-and-logins, docs/user-guide.md#athletes-and-a-second-pc; D-W240,
D-W241, D-W243, D-W246, D-W247): the list in config.json, its rules, the switch, Remove, Locate, and the setup page's
first run. Throw-away folders only; the fake Garmin; never a real login (tests/conftest.py makes every test a throw-away
user)."""
import json
import random
import threading

import pytest

from conftest import ROOT

pytest.importorskip("fastapi")
pytest.importorskip("httpx")

import fakes  # noqa: E402
from athlete_env import AthleteEnv, make_folder, tree  # noqa: E402

from alex import athletes as A  # noqa: E402
from alex import garmin_library  # noqa: E402
from alex import garmin_sync as GS  # noqa: E402


@pytest.fixture
def ae(tmp_path, clock):
    fakes.install()
    fakes.FakeGarmin.reset()
    GS.reset()
    e = AthleteEnv(tmp_path, clock)
    yield e
    e.close()
    GS.reset()
    fakes.FakeGarmin.reset()


def _lock_session(folder):
    p = folder / "workspace.lock"
    return json.loads(p.read_text(encoding="utf-8"))["session"] if p.exists() else None


# ============================================================================= config.json (D-W241)
def test_ids_are_random_stable_and_survive_a_rename(tmp_path):
    cfg = tmp_path / "cfg"
    a = A.add("Alex", make_folder(tmp_path, "a"), cfg_dir=cfg, rng=random.Random(3))
    assert A.ID_RE.match(a.id) and a.id != "a-alex"
    A.update(a.id, name="Morgan", cfg_dir=cfg)
    lst = A.load(cfg)
    assert [(x.id, x.name) for x in lst.athletes] == [(a.id, "Morgan")] and lst.current == a.id
    assert A.token_folder(cfg, a.id) == cfg / "garmin" / a.id                     # derived, never stored
    assert "garmin" not in json.dumps(json.loads((cfg / "config.json").read_text(encoding="utf-8")))


def test_a_new_athletes_colour_is_the_first_one_no_existing_athlete_uses(tmp_path):
    cfg = tmp_path / "cfg"
    add = lambda n: A.add(n, make_folder(tmp_path, n), cfg_dir=cfg)             # noqa: E731  (no colour given)
    a, b, c = add("Alex"), add("Jamie"), add("Kim")
    assert [x.color for x in (a, b, c)] == ["blue", "green", "orange"]
    A.remove(b.id, cfg)                                                           # green is free again
    assert add("Lee").color == "green"                                            # not "a counter of athletes ever added"
    assert add("Max").color == "purple"
    A.remove(a.id, cfg)
    assert add("Noa").color == "blue"
    assert A.add("Pat", make_folder(tmp_path, "Pat"), color="red", cfg_dir=cfg).color == "red"    # an explicit one stays


def test_name_rules(tmp_path):
    cfg = tmp_path / "cfg"
    A.add("Alex", make_folder(tmp_path, "a"), cfg_dir=cfg)
    for bad in ("", "   ", "x" * 41, "alex", " ALEX "):
        with pytest.raises(A.AthleteError):
            A.add(bad, make_folder(tmp_path, f"f{len(bad)}{bad.strip()}"), cfg_dir=cfg)
    assert A.add("  Jamie   R  ", make_folder(tmp_path, "b"), cfg_dir=cfg).name == "Jamie R"


def test_folder_rules(tmp_path):
    cfg = tmp_path / "cfg"
    a = make_folder(tmp_path, "a")
    A.add("Alex", a, cfg_dir=cfg)
    refused = [ROOT / "data", "relative/folder", cfg / "inside", a, a / "sub", tmp_path, str(a).upper()]
    for folder in refused:
        with pytest.raises(A.AthleteError):
            A.add("Other", folder, cfg_dir=cfg)
    assert len(A.load(cfg).athletes) == 1


def test_a_config_with_only_the_old_keys_is_a_first_run_and_loses_them(tmp_path, clock):
    from alex.appstate import AppState
    cfg = tmp_path / "cfg"
    cfg.mkdir()
    old = make_folder(tmp_path, "old data")
    (cfg / "config.json").write_text(json.dumps({"data_folder": str(old), "recent_data_folders": [str(old)],
                                                 "other": 1}), encoding="utf-8")
    st = AppState(cfg_dir=cfg, clock=clock)
    try:
        assert st.open_current() is False and st.folder is None                    # the setup page: a first run
        assert st.setup_status()["needs_data_folder"] and st.setup_status()["athletes_count"] == 0
    finally:
        st.close()
    A.add("Alex", old, cfg_dir=cfg)                                                 # by hand
    data = json.loads((cfg / "config.json").read_text(encoding="utf-8"))
    assert "data_folder" not in data and "recent_data_folders" not in data and data["other"] == 1


# ============================================================================= the API
def test_list_shows_folder_lock_and_login_without_taking_locks(ae):
    rows = {r["name"]: r for r in ae.get("/api/athletes").json()["athletes"]}
    assert rows["Alex"]["current"] and rows["Alex"]["lock"]["state"] == "ours"
    assert not rows["Jamie"]["current"] and rows["Jamie"]["lock"]["state"] == "free"
    assert rows["Jamie"]["has_workspace"] and rows["Jamie"]["color"] == "green"
    assert rows["Alex"]["garmin"] == {"login": "none", "password": False, "account": None}
    assert not (ae.folder_b / "workspace.lock").exists()                           # read, never taken
    ae.get("/api/athletes")
    assert not (ae.folder_b / "workspace.lock").exists()


def test_add_a_new_empty_folder_and_an_existing_one(ae, tmp_path):
    new = tmp_path / "Sam data"
    r = ae.post("/api/athletes", {"name": "Sam", "path": str(new), "new_folder": True, "workspace_name": "Sam's plan"})
    assert r.status_code == 200 and r.json()["has_workspace"] and not r.json()["current"]
    assert json.loads((new / "workspace.json").read_text(encoding="utf-8"))["settings"]["workspace_name"] == "Sam's plan"
    assert ae.post("/api/athletes", {"name": "Kim", "path": str(ae.folder_b), "new_folder": True}).status_code == 422
    missing = tmp_path / "not synced yet"
    assert ae.post("/api/athletes", {"name": "Kim", "path": str(missing)}).status_code == 422 and not missing.exists()
    there = make_folder(tmp_path, "Kim data")
    r = ae.post("/api/athletes", {"name": "Kim", "path": str(there), "color": "purple"})
    assert r.status_code == 200 and r.json()["color"] == "purple"
    assert ae.state.folder == ae.folder_a                                          # adding opens nothing


def test_rename_and_locate(ae, tmp_path):
    before = tree(ae.folder_b)
    r = ae.put(f"/api/athletes/{ae.b.id}", {"name": "Jamie R", "color": "red"})
    assert r.status_code == 200 and r.json()["name"] == "Jamie R" and r.json()["id"] == ae.b.id
    moved = tmp_path / "moved"
    ae.folder_b.rename(moved)
    assert ae.get("/api/athletes").json()["athletes"][1]["exists"] is False
    empty = tmp_path / "empty"
    empty.mkdir()
    r = ae.put(f"/api/athletes/{ae.b.id}", {"data_folder": str(empty)})
    assert r.status_code == 422 and r.json()["detail"]["athlete"] == "no_workspace"
    r = ae.put(f"/api/athletes/{ae.b.id}", {"data_folder": str(moved)})
    assert r.status_code == 200 and r.json()["exists"] and tree(moved) == before
    r = ae.put(f"/api/athletes/{ae.a.id}", {"data_folder": str(empty)})
    assert r.status_code == 409                                                    # not the open one
    assert ae.put(f"/api/athletes/{ae.a.id}", {"name": "Morgan"}).status_code == 200
    assert ae.get("/api/setup").json()["athlete"]["name"] == "Morgan"


def test_remove_never_touches_the_folder_and_forgets_only_that_login(ae):
    from alex import garmin_login as GL
    tb, ta = ae.tokens(ae.b), ae.tokens(ae.a)
    for t in (ta, tb):
        GL.write_text(t, '{"di_token": "x"}')
        GL.write_account(t, "acct", None, "now")
    other = ta.login_file.read_bytes()
    before = tree(ae.folder_b)
    assert ae.delete(f"/api/athletes/{ae.a.id}").status_code == 409                # the open one
    r = ae.delete(f"/api/athletes/{ae.b.id}", params={"forget_login": "true"})
    assert r.status_code == 200 and r.json() == {"deleted": ae.b.id, "forgot_login": True}
    assert tree(ae.folder_b) == before
    assert not tb.login_file.exists() and not tb.account_file.exists() and not GL.store_has(ae.b.id)
    assert ta.login_file.read_bytes() == other and GL.store_has(ae.a.id)           # nobody else's
    assert [a.name for a in A.load(ae.cfg).athletes] == ["Alex"]


def test_forgetting_a_login_removes_its_empty_folder_only(ae):
    from alex import garmin_login as GL
    tb, ta = ae.tokens(ae.b), ae.tokens(ae.a)
    for t in (ta, tb):
        GL.write_text(t, '{"di_token": "x"}')
        GL.write_account(t, "acct", None, "now")
    assert tb.folder.is_dir() and ta.folder.is_dir()
    assert ae.delete(f"/api/athletes/{ae.b.id}", params={"forget_login": "true"}).status_code == 200
    assert not tb.folder.exists()                                                  # the emptied folder is gone
    assert ta.folder.is_dir() and ta.login_file.exists()                           # nobody else's
    # a folder that still holds something else stays (only an empty one is removed)
    tc = ae.tokens(ae.a)
    (tc.folder / "keep.txt").write_text("x", encoding="utf-8")
    GL.forget(tc)
    assert tc.folder.is_dir() and (tc.folder / "keep.txt").exists() and not tc.login_file.exists()
    # no folder at all is fine
    GL.forget(GL.Tokens(tb.folder, ae.b.id, ae.b.name))


def test_remove_without_forgetting_keeps_the_login(ae):
    from alex import garmin_login as GL
    tb = ae.tokens(ae.b)
    GL.write_text(tb, '{"di_token": "x"}')
    assert ae.delete(f"/api/athletes/{ae.b.id}").json()["forgot_login"] is False
    assert tb.login_file.exists() and GL.store_has(ae.b.id)


# ============================================================================= the switch (D-W243)
def test_switch_and_back(ae):
    assert _lock_session(ae.folder_a) == "s-A"
    r = ae.switch(ae.b)
    assert r.status_code == 200 and r.json()["athlete"]["name"] == "Jamie" and r.json()["has_workspace"]
    assert _lock_session(ae.folder_a) is None and _lock_session(ae.folder_b) == "s-A"
    assert ae.get("/api/settings").json()["workspace_name"] == "Jamie's season"
    assert ae.get("/api/changes").json()["can_undo"] is False
    assert ae.get("/api/lock").json()["athlete_id"] == ae.b.id                    # other tabs reload on this
    assert A.load(ae.cfg).current == ae.b.id
    assert ae.switch(ae.a).status_code == 200 and _lock_session(ae.folder_a) == "s-A"
    assert ae.post(f"/api/athletes/{ae.a.id}/open", {}, headers={"If-Match": ae.etag()}).status_code == 200  # no-op


def test_refusals_change_nothing(ae, tmp_path):
    def unchanged():
        assert ae.state.athlete.id == ae.a.id and ae.state.folder == ae.folder_a
        assert _lock_session(ae.folder_a) == "s-A" and A.load(ae.cfg).current == ae.a.id
    assert ae.post("/api/athletes/a-12345678/open", {}, headers={"If-Match": ae.etag()}).status_code == 404
    assert ae.post(f"/api/athletes/{ae.b.id}/open", {}).status_code == 409                       # no etag
    assert ae.post(f"/api/athletes/{ae.b.id}/open", {}, headers={"If-Match": "stale"}).status_code == 409
    unchanged()
    assert GS._busy.acquire(blocking=False)
    try:
        r = ae.switch(ae.b)
        assert r.status_code == 409 and r.json()["detail"]["garmin"] == "busy"
    finally:
        GS._busy.release()
    unchanged()
    ae.folder_b.rename(tmp_path / "gone")
    r = ae.switch(ae.b)
    assert r.status_code == 422 and r.json()["detail"]["athlete"] == "folder_missing"
    unchanged()
    assert not ae.folder_b.exists()                                                 # never created


def test_a_switch_to_a_folder_that_cant_be_opened_leaves_no_lock_and_keeps_the_garmin_state(ae):
    """Fix pack 2 m1: B's workspace.json can't be read at all (here a folder in its place): the switch fails, A stays
    open, B's folder gets no lock (it used to keep one for 10 minutes) and A's Garmin login state is kept."""
    (ae.folder_b / "workspace.json").unlink()
    (ae.folder_b / "workspace.json").mkdir()
    marker = object()
    GS._clients["x"] = marker
    with pytest.raises(OSError):
        ae.state.switch(ae.b.id, ae.state.store.etag)
    assert not (ae.folder_b / "workspace.lock").exists()
    assert ae.state.athlete.id == ae.a.id and ae.state.folder == ae.folder_a and _lock_session(ae.folder_a) == "s-A"
    assert GS._clients.get("x") is marker and GS._busy.acquire(blocking=False)
    GS._busy.release()
    assert ae.get("/api/settings").status_code == 200 and A.load(ae.cfg).current == ae.a.id


def test_a_switch_waits_for_a_running_heartbeat_so_no_lock_is_orphaned_or_kept(ae, monkeypatch):
    """Fix pack 2 m2: the 60 s heartbeat checked A's lock, then a switch released it, then the beat wrote it again (an
    orphan lock in A's folder for 10 minutes). Now the switch waits for the beat, then releases A's lock."""
    lock_a = ae.state.lock
    checked, go = threading.Event(), threading.Event()

    def slow_beat():                                    # WorkspaceLock.heartbeat with a pause after its check
        if not lock_a.is_ours():
            return False
        checked.set()
        go.wait(5)
        lock_a._write()
        return lock_a.is_ours()
    monkeypatch.setattr(lock_a, "heartbeat", slow_beat)
    beat = threading.Thread(target=ae.state.heartbeat_once)
    beat.start()
    assert checked.wait(5)
    errors = []

    def switch():
        try:
            ae.state.switch(ae.b.id, ae.state.store.etag)
        except Exception as e:                         # pragma: no cover (reported below)
            errors.append(e)
    sw = threading.Thread(target=switch)
    sw.start()
    sw.join(0.5)
    assert sw.is_alive()                                 # waiting for the beat
    go.set()
    beat.join(5)
    sw.join(5)
    assert not errors and ae.state.athlete.id == ae.b.id
    assert _lock_session(ae.folder_a) is None and _lock_session(ae.folder_b) == "s-A"
    assert ae.state.heartbeat_once() is True and ae.state._had_lock
    assert ae.switch(ae.a).status_code == 200            # B's lock is released on the next switch
    assert _lock_session(ae.folder_b) is None and _lock_session(ae.folder_a) == "s-A"


def test_a_switch_forgets_every_in_memory_garmin_thing(ae):
    GS._clients["x"] = object()
    GS._pending_mfa["a@b.c"] = {"client": object(), "at": 0, "folder": "x"}
    GS._dry_runs["dr"] = object()
    GS._unlocked["x"] = "pw"
    GS._tries["x"] = 2
    GS._progress.update(active=True, step="busy")
    garmin_library._runs["run"] = object()
    garmin_library._index["i"] = {}
    garmin_library._details[("f", 1)] = {}
    garmin_library._cache_mem["c"] = (0, {})
    assert ae.switch(ae.b).status_code == 200
    assert not (GS._clients or GS._pending_mfa or GS._dry_runs or GS._unlocked or GS._tries)
    assert GS.progress() == {"active": False}
    assert not (garmin_library._runs or garmin_library._index or garmin_library._details or garmin_library._cache_mem)


def test_a_read_only_window_may_switch_and_the_other_pcs_lock_stays(ae, tmp_path, clock):
    other_pc = AthleteEnv(tmp_path, clock, host="PC-B", session="s-B", cfg=tmp_path / "cfg-b")
    try:
        assert other_pc.state.read_only                                              # PC-A holds Alex's folder
        r = other_pc.switch(other_pc.b)
        assert r.status_code == 200 and not other_pc.state.read_only
        assert _lock_session(ae.folder_a) == "s-A" and _lock_session(ae.folder_b) == "s-B"
        rows = {x["name"]: x for x in other_pc.get("/api/athletes").json()["athletes"]}
        assert rows["Alex"]["lock"]["state"] == "held" and rows["Alex"]["lock"]["host"] == "PC-A"
    finally:
        other_pc.close()


def test_a_switch_whose_config_cant_be_written_still_stands_with_a_warning(ae, monkeypatch):
    def fail(*a, **k):
        raise OSError("disk full")
    monkeypatch.setattr(A, "set_current", fail)
    r = ae.switch(ae.b)
    assert r.status_code == 200 and "remembered" in r.headers["x-alex-warning"]
    assert ae.state.athlete.id == ae.b.id


def test_a_new_empty_athlete_opens_on_a_new_workspace(ae, tmp_path):
    r = ae.post("/api/athletes", {"name": "Sam", "path": str(tmp_path / "Sam"), "new_folder": True}).json()
    s = ae.post(f"/api/athletes/{r['id']}/open", {}, headers={"If-Match": ae.etag()}).json()
    assert s["has_workspace"] and ae.get("/api/workspace").json()["workspace"]["calendar"] == []


def test_a_stale_tab_on_one_athlete_cant_write_into_anothers_identical_plan(ae, tmp_path):
    """Fix pack 2 R3: two new athletes' empty plans are the same bytes; the etag names the folder too, so a write
    from a tab still showing Kim (Kim's etag) is refused once Lee is open instead of landing in Lee's plan."""
    kim = ae.post("/api/athletes", {"name": "Kim", "path": str(tmp_path / "Kim data"), "new_folder": True}).json()["id"]
    lee = ae.post("/api/athletes", {"name": "Lee", "path": str(tmp_path / "Lee data"), "new_folder": True}).json()["id"]
    assert ae.post(f"/api/athletes/{kim}/open", {}, headers={"If-Match": ae.etag()}).status_code == 200
    etag_kim = ae.etag()
    assert ae.post(f"/api/athletes/{lee}/open", {}, headers={"If-Match": etag_kim}).status_code == 200
    assert (tmp_path / "Kim data" / "workspace.json").read_bytes() == (tmp_path / "Lee data" / "workspace.json").read_bytes()
    assert ae.etag() != etag_kim
    s = ae.get("/api/settings").json()
    s["workspace_name"] = "Kim's marathon"
    r = ae.put("/api/settings", s, headers={"If-Match": etag_kim})
    assert r.status_code == 409
    assert "Kim's marathon" not in (tmp_path / "Lee data" / "workspace.json").read_text(encoding="utf-8")
    assert ae.post(f"/api/athletes/{kim}/open", {}, headers={"If-Match": etag_kim}).status_code == 409   # nor switch


# ============================================================================= setup page and app start
def test_first_run_makes_the_first_athlete(tmp_path, clock):
    from fastapi.testclient import TestClient
    from alex.api import create_app
    from alex.appstate import AppState
    st = AppState(cfg_dir=tmp_path / "cfg", clock=clock)
    c = TestClient(create_app(st), base_url="http://127.0.0.1:8000")
    try:
        assert c.get("/api/setup").json()["athletes_count"] == 0
        folder = tmp_path / "mine"
        r = c.post("/api/setup/data-folder", json={"path": str(folder), "create_workspace": True, "athlete_name": "Alex"})
        assert r.status_code == 200 and r.json()["athlete"]["name"] == "Alex" and r.json()["has_workspace"]
        lst = A.load(tmp_path / "cfg")
        assert [a.name for a in lst.athletes] == ["Alex"] and lst.current == lst.athletes[0].id
        # with the workspace open, a folder that is no athlete's is refused here (the athlete menu adds it)
        r = c.post("/api/setup/data-folder", json={"path": str(tmp_path / "x")}, headers={"If-Match": c.get("/api/workspace").json()["etag"]})
        assert r.status_code == 409 and r.json()["detail"]["athlete"] == "use_menu" and not (tmp_path / "x").exists()
        page = c.get("/setup").text
        assert "athlete_name" in page and "setup.missing_title" in page and "recent_folders" not in page
    finally:
        st.close()


def test_an_empty_name_is_me(tmp_path, clock):
    from fastapi.testclient import TestClient
    from alex.api import create_app
    from alex.appstate import AppState
    st = AppState(cfg_dir=tmp_path / "cfg", clock=clock)
    c = TestClient(create_app(st), base_url="http://127.0.0.1:8000")
    try:
        assert c.post("/api/setup/data-folder", json={"path": str(tmp_path / "d")}).json()["athlete"]["name"] == "Me"
    finally:
        st.close()


def test_a_missing_folder_at_start_creates_nothing_and_offers_the_others(ae, tmp_path, clock):
    from alex.appstate import AppState
    ae.close()
    ae.folder_a.rename(tmp_path / "unplugged")
    st = AppState(cfg_dir=ae.cfg, clock=clock)
    try:
        assert st.open_current() is False and not ae.folder_a.exists()
        s = st.setup_status()
        assert s["missing_athlete"]["name"] == "Alex" and s["missing_athlete"]["data_folder"] == str(ae.folder_a)
        assert [x["name"] for x in s["athletes"] if x["exists"]] == ["Jamie"]
        st.switch(ae.b.id, None)                                                     # "open another": no etag needed
        assert st.athlete.id == ae.b.id and st.setup_status()["missing_athlete"] is None
    finally:
        st.close()


def test_app_data_folder_on_a_folder_no_athlete_has_turns_garmin_off(tmp_path, clock):
    from fastapi.testclient import TestClient
    from alex.api import create_app
    from alex.appstate import AppState
    st = AppState(cfg_dir=tmp_path / "cfg", clock=clock)
    st.open_folder(make_folder(tmp_path, "loose"))
    c = TestClient(create_app(st), base_url="http://127.0.0.1:8000")
    try:
        assert st.athlete is None and st.garmin_tokens() is None
        s = c.get("/api/garmin/status").json()
        assert s["login"] == "off" and s["tokens_present"] is False
        for path, body in (("/api/garmin/dry-run", {"action": "push"}), ("/api/garmin/login", {"email": "a", "password": "b"}),
                           ("/api/garmin/library/refresh", {}), ("/api/garmin/unlock", {"password": "x"})):
            r = c.post(path, json=body)
            assert r.status_code == 409 and r.json()["detail"]["garmin"] == "no_athlete", path
        assert c.get("/api/garmin/estimates").status_code == 409
    finally:
        st.close()


def test_the_data_folder_never_records_an_athlete(ae):
    ae.switch(ae.b)
    ae.switch(ae.a)
    for folder in (ae.folder_a, ae.folder_b):
        for p in folder.rglob("*"):
            if p.is_file() and p.suffix == ".json":
                text = p.read_text(encoding="utf-8")
                assert ae.a.id not in text and ae.b.id not in text, p


# ----------------------------------------------------------------------------- phase 1 fix pack (Oct 28, 2026), item 10: the data folder can't be switched blindly
def test_switching_athletes_needs_the_open_workspaces_etag(env, tmp_path):
    # QoL-23 (D-W243): the data folder changes only by switching athletes; any other folder is refused here
    other = tmp_path / "elsewhere"
    r = env.post("/api/setup/data-folder", {"path": str(other)}, headers={"If-Match": env.etag()})
    assert r.status_code == 409 and not other.exists()
    other.mkdir()
    b = env.post("/api/athletes", {"name": "B", "path": str(other)}).json()
    r = env.post(f"/api/athletes/{b['id']}/open", {})
    assert r.status_code == 409 and env.state.folder == env.folder
    r = env.post(f"/api/athletes/{b['id']}/open", {}, headers={"If-Match": "0000"})
    assert r.status_code == 409
    r = env.post(f"/api/athletes/{b['id']}/open", {}, headers={"If-Match": env.etag()})
    assert r.status_code == 200 and r.json()["needs_workspace"] is True


def test_a_read_only_instance_may_switch_athletes(make_env, env, tmp_path):
    # Q3 (D-W243, amends D-W75 / D-W182): a read-only window holds no lock and may switch, its etag still required
    ro = make_env(imported=False, name="data", host="PC-B", folder=env.folder)
    (tmp_path / "x").mkdir()
    b = ro.post("/api/athletes", {"name": "B", "path": str(tmp_path / "x")}).json()
    assert ro.post(f"/api/athletes/{b['id']}/open", {}).status_code == 409
    r = ro.post(f"/api/athletes/{b['id']}/open", {}, headers={"If-Match": ro.etag()})
    assert r.status_code == 200 and ro.state.folder == tmp_path / "x"
    assert (env.folder / "workspace.lock").exists()            # the other PC's lock is untouched
