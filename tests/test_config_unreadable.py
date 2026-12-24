"""The per-user config.json (athletes, AI access, language): a damaged file is kept aside, never erased by the next
setting, and AI access is off; a login and a setting saved at the same moment both stay. Throw-away users only."""
import json
import threading

import pytest

pytest.importorskip("fastapi")
pytest.importorskip("httpx")

import fakes  # noqa: E402
from athlete_env import AthleteEnv  # noqa: E402

from alex import ai_access, ui_language  # noqa: E402
from alex import athletes as A  # noqa: E402
from alex import garmin_sync as GS  # noqa: E402
from alex.store import StoreError, read_config  # noqa: E402


@pytest.fixture
def ae(tmp_path, clock):
    fakes.install()
    fakes.FakeGarmin.reset()
    GS.reset()
    e = AthleteEnv(tmp_path, clock)
    yield e
    e.close()


def damage(cfg, how="cut"):
    f = cfg / "config.json"
    raw = f.read_bytes()
    bad = {"cut": raw[:-20], "list": b"[]\n", "athletes": b'{"athletes": "x"}', "bytes": b"\xff\xfe\x00{"}[how]
    f.write_bytes(bad)
    return bad


def copies(cfg):
    return [p.read_bytes() for p in cfg.glob("config-unreadable-*.json")]


# ----------------------------------------------------------------------------- a damaged config.json
@pytest.mark.parametrize("how", ["cut", "list", "athletes", "bytes"])
def test_ai_access_is_off_while_the_file_cant_be_read(ae, how):
    ai_access.set_mode("off", ae.cfg)
    ai_access.set_push(True, ae.cfg)
    damage(ae.cfg, how)
    assert ai_access.get_mode(ae.cfg) == "off" and ai_access.get_push(ae.cfg) is False
    assert ae.get("/api/ai-access").json()["mode"] == "off"


def test_no_file_yet_is_a_first_run_as_before(tmp_path):
    assert read_config(tmp_path) == {} and ai_access.get_mode(tmp_path) == "write"


def test_the_next_setting_doesnt_erase_the_athletes(ae):
    bad = damage(ae.cfg)
    for path, body in (("/api/ui-language", {"language": "fr"}), ("/api/ai-access", {"mode": "write"}),
                       ("/api/ai-access", {"push": True})):
        r = ae.client.put(path, json=body)
        assert r.status_code == 409 and r.json()["code"] == "store.config_not_changed", r.text
    r = ae.post("/api/athletes", {"name": "Third", "path": str(ae.cfg.parent / "third"), "new_folder": True})
    assert r.status_code == 409 and not (ae.cfg.parent / "third").exists()
    for change in (lambda: A.set_current(ae.a.id, ae.cfg), lambda: A.update(ae.a.id, name="X", cfg_dir=ae.cfg),
                   lambda: A.remove(ae.a.id, ae.cfg)):
        with pytest.raises(StoreError, match="can't be read"):
            change()
    assert (ae.cfg / "config.json").read_bytes() == bad


def test_the_user_is_told_and_a_copy_is_kept(ae):
    bad = damage(ae.cfg)
    told = [i for i in ae.get("/api/validate").json()["issues"] if i.get("code") == "store.config_unreadable"]
    assert len(told) == 1 and "config-unreadable-" in told[0]["message"]
    assert ae.get("/api/setup").json()["config_error_code"] == "store.config_unreadable"
    ae.get("/api/validate")
    assert copies(ae.cfg) == [bad]                                          # one copy, however often it is read


def test_the_setup_page_starts_a_new_list_and_keeps_the_old_file(tmp_path, clock):
    first = AthleteEnv(tmp_path, clock)
    folder = first.a.data_folder
    first.close()
    bad = damage(first.cfg)
    from fastapi.testclient import TestClient
    from alex.api import create_app
    from alex.appstate import AppState
    state = AppState(cfg_dir=first.cfg, clock=clock)
    assert state.open_current() is False
    with TestClient(create_app(state), base_url="http://127.0.0.1:8000") as c:
        assert "config-unreadable-" in c.get("/api/setup").json()["config_error"]
        r = c.post("/api/setup/data-folder", json={"path": folder, "athlete_name": "Again"})
        assert r.status_code == 200, r.text
        assert r.json()["has_workspace"] and r.json()["config_error"] is None
        assert c.get("/api/ai-access").json()["mode"] == "off"               # until it is turned on again
    assert copies(first.cfg) == [bad]
    assert [a.name for a in A.load(first.cfg).athletes] == ["Again"]


def test_a_row_that_cant_be_read_is_not_erased_by_the_next_save(ae):
    f = ae.cfg / "config.json"
    data = json.loads(f.read_bytes())
    row = {"id": "a-0badc0de", "name": "", "data_folder": "D:/plans/someone"}
    data["athletes"].append(row)
    f.write_text(json.dumps(data), encoding="utf-8")
    A.update(ae.a.id, color="red", cfg_dir=ae.cfg)
    assert row in json.loads(f.read_bytes())["athletes"]
    assert all(a.id != "a-0badc0de" for a in A.load(ae.cfg).athletes)


# ----------------------------------------------------------------------------- a login and a setting at the same moment
def test_a_setting_saved_while_a_garmin_login_ends_is_kept(ae, monkeypatch):
    """The login notes in config.json whether it has a password: it waits for its turn like every other setting."""
    threads = []
    write = A.write_config

    def slow(cfg, data):
        t = threading.Thread(target=lambda: ae.client.put("/api/ai-access", json={"mode": "off"}))
        t.start()
        threads.append(t)
        t.join(1.0)
        write(cfg, data)
    monkeypatch.setattr(A, "write_config", slow)
    r = ae.post("/api/garmin/login", {"email": "sam@example.com", "password": "made-up", "new_password": "made-up-2"}).json()
    assert r["ok"], r
    for t in threads:
        t.join(10)
    assert len(threads) == 1 and ai_access.get_mode(ae.cfg) == "off"
    assert A.load(ae.cfg).get(ae.a.id).password is True


def test_a_login_that_ends_after_a_switch_leaves_the_open_athlete(ae, monkeypatch):
    real = GS.login

    def login(*a, **k):
        res = real(*a, **k)
        ae.state.athlete = ae.b                                             # the switch came in between
        return res
    monkeypatch.setattr(GS, "login", login)
    r = ae.post("/api/garmin/login", {"email": "sam@example.com", "password": "made-up", "new_password": "made-up-2"}).json()
    assert r["ok"], r
    assert ae.state.athlete.id == ae.b.id
    lst = A.load(ae.cfg)
    assert lst.get(ae.a.id).password is True and not lst.get(ae.b.id).password
