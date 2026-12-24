"""QoL-23 Garmin per athlete (docs/architecture.md#athletes-and-logins; D-W242, D-W248, D-W260): the encrypted login,
the library hook, token folders kept apart, the MFA trap, the optional password and its unlock, the guards, the account
guard.
The fake Garmin and the in-memory password store only (tests/conftest.py): never a real login or Credential Manager."""
import importlib
import inspect
import json
import logging
import sys

import pytest

pytest.importorskip("fastapi")
pytest.importorskip("httpx")
pytest.importorskip("cryptography")
keyring = pytest.importorskip("keyring")

import fakes  # noqa: E402
from athlete_env import AthleteEnv, tree  # noqa: E402

from alex import athletes as A  # noqa: E402
from alex import garmin as G  # noqa: E402
from alex import garmin_login as GL  # noqa: E402
from alex import garmin_sync as GS  # noqa: E402
from alex import garmin_tools  # noqa: E402

FakeGarmin = fakes.FakeGarmin
PW = "correct horse"
SECRET = "s3cret-garmin-pw"


@pytest.fixture
def ae(tmp_path, clock, monkeypatch):
    fakes.install()
    FakeGarmin.reset()
    GS.reset()
    monkeypatch.setattr(GL, "SCRYPT_N", 2 ** 10)          # fast in tests; the file records its own cost
    monkeypatch.setattr(G, "PAUSE", 0)
    calls = []

    def fake_backup(client, out_dir, *, prefix="ALEX · ", start=None, end=None, sleep=None, progress=None, **kw):
        calls.append(prefix)
        out_dir.mkdir(parents=True, exist_ok=True)
        p = out_dir / f"garmin-backup-20261022-0930{len(calls):02d}.json"
        p.write_text("{}", encoding="utf-8")
        return p
    monkeypatch.setattr(garmin_tools, "backup", fake_backup)
    e = AthleteEnv(tmp_path, clock)
    yield e
    e.close()
    GS.reset()
    FakeGarmin.reset()


def login(ae, **extra):
    body = {"email": "sam@example.com", "password": SECRET}
    body.update(extra)
    return ae.post("/api/garmin/login", body).json()


def all_bytes(folder):
    return b"".join(tree(folder).values()) if folder.exists() else b""


# ============================================================================= the library hook
def test_the_library_still_saves_refreshed_logins_through__persist_tokens(tmp_path):
    """Fails when a python-garminconnect update renames or drops the method the app replaces (a refreshed login would
    go unsaved). Uses the real library without any network call."""
    saved = {k: sys.modules.pop(k) for k in list(sys.modules) if k == "garminconnect" or k.startswith("garminconnect.")}
    try:
        try:
            gc = importlib.import_module("garminconnect")
            client_mod = importlib.import_module("garminconnect.client")
        except ImportError:
            pytest.skip("python-garminconnect isn't installed")
        Client = client_mod.Client
        assert callable(getattr(Client, "_persist_tokens", None)), "Client._persist_tokens is gone: update hook_persist"
        assert "_persist_tokens" in inspect.getsource(Client._refresh_session)
        assert callable(getattr(Client, "dumps", None)) and callable(getattr(Client, "loads", None))
        assert "_looks_like_json" in inspect.getsource(gc.Garmin.login)          # token text accepted, not just a path
        # fix pack 2 R1: with return_on_mfa a login needing no code returns before the profile; the app loads it
        assert callable(getattr(gc.Garmin, "_load_profile_and_settings", None))
        assert "return_on_mfa" in inspect.getsource(gc.Garmin.login)
        g = gc.Garmin()
        tokens = GL.Tokens(tmp_path / "garmin" / "a-00000001", "a-00000001", "Alex", True)
        GS.hook_persist(g, tokens)
        g.client.di_token, g.client.di_refresh_token, g.client.di_client_id = "acc", "refresh-SECRET", "cid"
        g.client._persist_tokens()                                                # what a refresh calls
        assert json.loads(GL.read_text(tokens))["di_refresh_token"] == "refresh-SECRET"
        assert b"refresh-SECRET" not in tokens.login_file.read_bytes()
    finally:
        for k in [k for k in sys.modules if k == "garminconnect" or k.startswith("garminconnect.")]:
            del sys.modules[k]
        sys.modules.update(saved)


# ============================================================================= the encrypted login
def test_a_login_writes_only_this_athletes_encrypted_file(ae):
    ta, tb = ae.tokens(ae.a), ae.tokens(ae.b)
    r = login(ae)
    assert r["ok"] is True and "encrypted" in r["message"]
    assert ta.login_file.is_file() and ta.folder == ae.cfg / "garmin" / ae.a.id
    data = all_bytes(ae.cfg)
    assert b"refresh-SECRET" not in data and b"access-" not in data and SECRET.encode() not in data
    assert not tb.folder.exists()                                                  # B's folder untouched
    assert GL.store_has(ae.a.id) and not GL.store_has(ae.b.id)
    assert not (ae.folder_a / "garmin_login.enc").exists() and not list(ae.folder_a.rglob("*.enc"))
    st = ae.get("/api/garmin/status").json()
    assert st["login"] == "saved" and st["tokens_present"] and st["athlete_name"] == "Alex"


def test_status_shows_the_account_from_a_local_file_without_calling_garmin(ae):
    FakeGarmin.display_name, FakeGarmin.full_name = "sam_t", "Sam T"
    login(ae)
    logins = list(FakeGarmin.LOGINS)
    st = ae.get("/api/garmin/status").json()
    assert st["account"] == "sam_t" and FakeGarmin.LOGINS == logins
    assert json.loads(ae.tokens(ae.a).account_file.read_text(encoding="utf-8"))["display_name"] == "sam_t"
    row = next(r for r in ae.get("/api/athletes").json()["athletes"] if r["name"] == "Alex")
    assert row["garmin"] == {"login": "saved", "password": False, "account": "sam_t"}


def test_the_saved_login_is_given_to_the_library_as_text_and_a_refresh_is_saved_encrypted(ae):
    login(ae)
    GS._clients.clear()                                         # a new run: log in from the saved login
    assert ae.post("/api/garmin/dry-run", {"action": "push"}).status_code == 200
    assert FakeGarmin.LOGINS[-1] == "text"                       # never a path: the library writes no file of its own
    g = GS._clients[ae.tokens(ae.a).key]
    old = ae.tokens(ae.a).login_file.read_bytes()
    g.client.refresh()                                           # the library refreshed its tokens
    assert ae.tokens(ae.a).login_file.read_bytes() != old and g.client.persisted_to_path == 0
    assert json.loads(GL.read_text(ae.tokens(ae.a)))["di_token"] == g.client.di_token
    assert b"refresh-SECRET" not in all_bytes(ae.cfg)


def test_a_file_copied_into_another_athletes_folder_is_never_used(ae):
    login(ae)
    tb = ae.tokens(ae.b)
    tb.folder.mkdir(parents=True)
    tb.login_file.write_bytes(ae.tokens(ae.a).login_file.read_bytes())
    assert ae.switch(ae.b).status_code == 200
    assert ae.get("/api/garmin/status").json()["login"] == "none"
    logins = list(FakeGarmin.LOGINS)
    r = ae.post("/api/garmin/dry-run", {"action": "push"})
    assert r.status_code == 401 and "Log in to Garmin again for Jamie" in r.json()["error"]
    assert FakeGarmin.LOGINS == logins                           # never handed to the library


def test_a_missing_key_fails_closed(ae):
    login(ae)
    keyring.get_keyring().store.clear()                          # the password store lost the key
    GS._clients.clear()
    r = ae.post("/api/garmin/dry-run", {"action": "push"})
    assert r.status_code == 401 and "Log in to Garmin again" in r.json()["error"]
    assert login(ae)["ok"] and ae.post("/api/garmin/dry-run", {"action": "push"}).status_code == 200


def test_a_login_in_b_writes_only_bs_folder(ae):
    login(ae)
    before_a = tree(ae.tokens(ae.a).folder)
    ae.switch(ae.b)
    assert login(ae)["ok"]
    assert tree(ae.tokens(ae.a).folder) == before_a and ae.tokens(ae.b).login_file.is_file()


def test_the_password_is_never_in_a_file_a_log_or_an_answer(ae, caplog):
    caplog.set_level(logging.DEBUG)
    r = login(ae, new_password=PW)
    st = ae.get("/api/garmin/status").json()
    rows = ae.get("/api/athletes").json()
    blob = json.dumps([r, st, rows]) + caplog.text
    assert SECRET not in blob and PW not in blob
    data = all_bytes(ae.cfg) + all_bytes(ae.folder_a)
    assert SECRET.encode() not in data and PW.encode() not in data


# ============================================================================= the MFA trap
def _mfa(monkeypatch):
    def login_(self, tokenstore=None):
        if tokenstore is None:
            if not self.password:                         # Garmin refuses a login without its password
                raise sys.modules["garminconnect"].GarminConnectAuthenticationError("401")
            return ("needs_mfa", None)
        self.client.loads(tokenstore)

    def resume(self, state, code):
        self.client.new_tokens()
    monkeypatch.setattr(FakeGarmin, "login", login_)
    monkeypatch.setattr(FakeGarmin, "resume_login", resume, raising=False)


def test_a_code_for_as_pending_login_cant_write_into_bs_folder(ae, monkeypatch):
    _mfa(monkeypatch)
    assert login(ae)["needs_mfa"] is True
    GS._pending_mfa["sam@example.com"]["folder"] = "elsewhere"        # as if the switch had not cleared it
    ae.state.athlete = ae.b                                            # B is open now
    r = login(ae, mfa_code="123456", password="")
    assert r["ok"] is False and "log in again" in r["message"].lower()
    assert not ae.tokens(ae.b).folder.exists() and not ae.tokens(ae.a).folder.exists()
    assert not GS._pending_mfa


def test_the_switch_clears_a_pending_mfa_login(ae, monkeypatch):
    _mfa(monkeypatch)
    assert login(ae)["needs_mfa"] is True
    ae.switch(ae.b)
    assert not GS._pending_mfa
    r = login(ae, mfa_code="123456", password="")                     # a fresh credential login is needed
    assert r["ok"] is False and not ae.tokens(ae.b).login_file.exists() and not ae.tokens(ae.a).login_file.exists()


def test_the_mfa_code_finishes_the_login_into_the_same_folder(ae, monkeypatch):
    _mfa(monkeypatch)
    assert login(ae)["needs_mfa"]
    assert login(ae, mfa_code="123456", password="")["ok"]
    assert ae.tokens(ae.a).login_file.is_file()


# ============================================================================= dry runs and switches
def test_as_dry_run_id_is_stale_in_b(ae):
    login(ae)
    dr = ae.post("/api/garmin/dry-run", {"action": "push"}).json()
    ae.switch(ae.b)
    r = ae.post("/api/garmin/push", {"dry_run_id": dr["dry_run_id"]}, headers={"If-Match": ae.etag()})
    assert r.status_code == 409


def test_the_old_home_token_folder_is_never_read_or_written(ae, tmp_path):
    import os
    from pathlib import Path
    home = Path(os.environ["USERPROFILE"]) / ".garminconnect"
    home.mkdir()
    (home / "garmin_tokens.json").write_text('{"di_token": "old"}', encoding="utf-8")
    stamp = (home / "garmin_tokens.json").stat().st_mtime_ns, (home / "garmin_tokens.json").read_bytes()
    login(ae)
    dr = ae.post("/api/garmin/dry-run", {"action": "push"}).json()
    assert ae.post("/api/garmin/push", {"dry_run_id": dr["dry_run_id"]}, headers={"If-Match": ae.etag()}).status_code == 200
    ae.switch(ae.b)
    assert (home / "garmin_tokens.json").stat().st_mtime_ns == stamp[0]
    assert (home / "garmin_tokens.json").read_bytes() == stamp[1] and sorted(p.name for p in home.iterdir()) == \
        ["garmin_tokens.json"]
    assert ae.get("/api/garmin/status").json()["login"] == "none"                   # B: never the old login


# ============================================================================= the optional password
def test_set_change_remove_round_trip(ae):
    login(ae)
    url = f"/api/athletes/{ae.a.id}/password"
    assert ae.post(url, {"new": PW}).json() == {"ok": True, "password": True,
                                                  "message": "Alex's Garmin login now has this password.",
                                                  "code": "garmin_sync.password.set", "params": {"who": "Alex"}}
    assert GL.file_mode(ae.tokens(ae.a)) == "password" and not GL.store_has(ae.a.id)
    assert A.load(ae.cfg).get(ae.a.id).password is True
    assert ae.post(url, {"old": "wrong", "new": "x"}).status_code == 403
    assert ae.post(url, {"old": PW, "new": "second"}).json()["password"] is True
    assert ae.post(url, {"old": "second"}).json()["password"] is False
    assert GL.file_mode(ae.tokens(ae.a)) == "key" and GL.store_has(ae.a.id) and not A.load(ae.cfg).get(ae.a.id).password
    assert ae.post(f"/api/athletes/{ae.b.id}/password", {"new": PW}).status_code == 409       # no saved login


def test_a_locked_login_asks_once_per_run_and_is_forgotten_at_a_switch(ae):
    login(ae, new_password=PW)
    GS._unlocked.clear()
    GS._clients.clear()                                                 # a new run
    assert ae.get("/api/garmin/status").json()["login"] == "locked"
    r = ae.post("/api/garmin/dry-run", {"action": "push"})
    assert r.status_code == 423 and r.json()["detail"]["garmin"] == "locked"
    assert ae.post("/api/garmin/unlock", {"password": PW}).json()["ok"]
    assert ae.post("/api/garmin/dry-run", {"action": "push"}).status_code == 200
    ae.switch(ae.b)
    ae.switch(ae.a)
    assert ae.get("/api/garmin/status").json()["login"] == "locked"     # forgotten at the switch


def test_three_wrong_passwords_then_only_a_new_login(ae):
    login(ae, new_password=PW)
    GS._unlocked.clear()
    GS._clients.clear()
    lefts = []
    for _ in range(3):
        r = ae.post("/api/garmin/unlock", {"password": "nope"})
        assert r.status_code == 403
        lefts.append(r.json()["detail"]["tries_left"])
    assert lefts == [2, 1, 0]
    r = ae.post("/api/garmin/unlock", {"password": PW})
    assert r.status_code == 403 and r.json()["detail"]["garmin"] == "too_many_tries"
    assert login(ae)["ok"] and ae.get("/api/garmin/status").json()["login"] == "saved"


def test_without_a_password_store_a_password_is_required(ae):
    from keyring.backends import fail
    keyring.set_keyring(fail.Keyring())
    st = ae.get("/api/garmin/status").json()
    assert st["password_store"] is False
    r = ae.post("/api/garmin/login", {"email": "a@b.c", "password": SECRET})
    assert r.status_code == 422 and r.json()["detail"]["garmin"] == "no_store" and not FakeGarmin.LOGINS
    assert login(ae, new_password=PW)["ok"] and GL.file_mode(ae.tokens(ae.a)) == "password"


# ============================================================================= guards
def test_a_token_folder_inside_onedrive_or_a_data_folder_is_refused(ae, tmp_path, monkeypatch):
    monkeypatch.setenv("OneDrive", str(ae.cfg.parent))                 # the config folder is "in OneDrive"
    r = ae.post("/api/garmin/login", {"email": "a@b.c", "password": "x"})
    assert r.status_code == 422 and "OneDrive" in r.json()["error"] and not FakeGarmin.LOGINS
    monkeypatch.delenv("OneDrive")
    with pytest.raises(GL.FolderRefused):
        GL.check_folder(ae.folder_a / "garmin" / "x", [ae.folder_a])
    with pytest.raises(GL.FolderRefused):
        GL.check_folder(garmin_tools.APP_FOLDER / "x")
    assert not ae.tokens(ae.a).folder.exists()


# ============================================================================= the account guard (D-W248)
def _push(ae):
    dr = ae.post("/api/garmin/dry-run", {"action": "push"}).json()
    return dr, ae.post("/api/garmin/push", {"dry_run_id": dr["dry_run_id"]}, headers={"If-Match": ae.etag()})


def test_the_first_push_records_the_account_and_a_mismatch_is_refused(ae):
    FakeGarmin.display_name = "sam_t"
    login(ae)
    _dr, r = _push(ae)
    assert r.status_code == 200
    assert ae.get("/api/workspace").json()["workspace"]["garmin_sync"]["account"] == "sam_t"
    assert ae.get("/api/garmin/status").json()["recorded_account"] == "sam_t"
    FakeGarmin.display_name = "jamie_r"                                 # logged in with the wrong account
    GS._clients.clear()
    login(ae)
    before = (dict(FakeGarmin.W), dict(FakeGarmin.C))
    ws = ae.get("/api/workspace").json()["workspace"]
    ws["calendar"][-1]["note"] = "changed"
    dr = ae.post("/api/garmin/dry-run", {"action": "push"}).json()
    assert dr["account_mismatch"] == {"recorded": "sam_t", "current": "jamie_r"}
    assert any("sam_t" in line and "jamie_r" in line for line in dr["lines"])
    calls = sum(FakeGarmin.CALLS[m] for m in ("upload_workout", "update_workout", "delete_workout", "schedule_workout",
                                              "unschedule_workout"))
    r = ae.post("/api/garmin/push", {"dry_run_id": dr["dry_run_id"]}, headers={"If-Match": ae.etag()})
    assert r.status_code == 409 and r.json()["detail"]["garmin"] == "account_mismatch"
    assert (dict(FakeGarmin.W), dict(FakeGarmin.C)) == before
    assert calls == sum(FakeGarmin.CALLS[m] for m in ("upload_workout", "update_workout", "delete_workout",
                                                      "schedule_workout", "unschedule_workout"))
    # the escape hatch: use this account from now on, the next push records it
    r = ae.post("/api/garmin/account/use-current", {}, headers={"If-Match": ae.etag()})
    assert r.status_code == 200 and r.json()["workspace"]["garmin_sync"].get("account") is None
    assert "account" not in json.loads((ae.folder_a / "workspace.json").read_text(encoding="utf-8"))["garmin_sync"]
    _dr, r = _push(ae)
    assert r.status_code == 200 and ae.get("/api/garmin/status").json()["recorded_account"] == "jamie_r"


def test_a_fresh_login_without_mfa_knows_its_account_so_the_guard_holds(ae):
    """Fix pack 2 R1: the library's return_on_mfa login returns before loading the profile when Garmin asks no code;
    the app loads it, so the account is known at once (account.json, the guard) without a restart."""
    FakeGarmin.display_name = "sam_t"
    assert login(ae)["ok"] is True
    g = GS._clients[ae.tokens(ae.a).key]                                # the very client the login made
    assert g.display_name == "sam_t" and ae.get("/api/garmin/status").json()["account"] == "sam_t"
    _dr, r = _push(ae)
    assert r.status_code == 200 and ae.get("/api/garmin/status").json()["recorded_account"] == "sam_t"
    FakeGarmin.display_name = "jamie_r"                                  # someone else's Garmin account, no MFA
    assert login(ae)["ok"] is True                                      # no restart, no cache clearing
    assert ae.get("/api/garmin/status").json()["account"] == "jamie_r"
    dr = ae.post("/api/garmin/dry-run", {"action": "push"}).json()
    assert dr["account_mismatch"] == {"recorded": "sam_t", "current": "jamie_r"}
    r = ae.post("/api/garmin/push", {"dry_run_id": dr["dry_run_id"]}, headers={"If-Match": ae.etag()})
    assert r.status_code == 409 and r.json()["detail"]["garmin"] == "account_mismatch"


def test_a_switch_landing_inside_a_garmin_delete_writes_nothing_into_the_other_athletes_plan(ae, monkeypatch):
    """Fix pack 2 R2: the delete route took A's folder, plan and login; a switch to B before the Garmin lock must not
    let its unlink change land in B's plan, nor delete anything."""
    from alex import garmin_library
    login(ae)
    _push(ae)
    wid = next(iter(FakeGarmin.W))
    dr = ae.post("/api/garmin/delete/dry-run", {"ids": [wid]}).json()
    real, b_before = garmin_library._operation, {}

    def operation(first_step):
        monkeypatch.setattr(garmin_library, "_operation", real)
        monkeypatch.setattr(garmin_library, "reset", lambda: None)  # even if A's dry run outlived the switch
        ae.state.switch(ae.b.id, ae.state.store.etag)               # B opens between the handler's reads and the lock
        b_before["bytes"] = (ae.folder_b / "workspace.json").read_bytes()
        return real(first_step)
    monkeypatch.setattr(garmin_library, "_operation", operation)
    r = ae.post("/api/garmin/delete", {"dry_run_id": dr["dry_run_id"]}, headers={"If-Match": ae.etag()})
    assert r.status_code == 409 and r.json()["detail"]["athlete"] == "switched" and wid in FakeGarmin.W, r.text
    assert ae.state.athlete.id == ae.b.id and (ae.folder_b / "workspace.json").read_bytes() == b_before["bytes"]


def test_the_account_tabs_delete_and_restore_are_guarded_too(ae):
    FakeGarmin.display_name = "sam_t"
    login(ae)
    _push(ae)
    FakeGarmin.display_name = "jamie_r"
    GS._clients.clear()
    login(ae)
    wid = next(iter(FakeGarmin.W))
    dr = ae.post("/api/garmin/delete/dry-run", {"ids": [wid]}).json()
    r = ae.post("/api/garmin/delete", {"dry_run_id": dr["dry_run_id"]}, headers={"If-Match": ae.etag()})
    assert r.status_code == 409 and r.json()["detail"]["garmin"] == "account_mismatch" and wid in FakeGarmin.W
