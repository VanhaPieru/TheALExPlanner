"""QoL-21 G2 (docs/sync.md#login, #life-of-the-calendar, #google-calendar): the Google login (PKCE,
state, scope, refresh, revoke), the encrypted storage in the per-user config folder, the REST client's error rules,
``alex/secret_file.py`` and the network guard. The fake Google (``tests/fakes.py``) and the in-memory password store
(``tests/conftest.py``) only: never a real Google call, never the real Credential Manager."""
import json
import os
import random
import shutil
import urllib.parse
from pathlib import Path

import pytest

pytest.importorskip("cryptography")
keyring = pytest.importorskip("keyring")
requests = pytest.importorskip("requests")

import fakes  # noqa: E402
from athlete_env import make_folder, tree  # noqa: E402
from conftest import RealGoogleCall  # noqa: E402

from alex import athletes as A  # noqa: E402
from alex import garmin_login as GL  # noqa: E402
from alex import google_cal as GC  # noqa: E402
from alex import secret_file as SF  # noqa: E402

PORT = 8000


class G:
    """A PC with two athletes (Alex, Jamie), a config folder, and the fake Google as the transport."""

    def __init__(self, root, cfg):
        self.root = Path(root)
        self.cfg = cfg                                    # None: the default per-user config folder
        self.folder_a = make_folder(self.root, "Alex data")
        self.folder_b = make_folder(self.root, "Jamie data")
        self.a = A.add("Alex", self.folder_a, cfg_dir=cfg, rng=random.Random(1))
        self.b = A.add("Jamie", self.folder_b, cfg_dir=cfg, rng=random.Random(2))
        self.fake = fakes.install_google()
        self.sleeps = []

    @property
    def cfg_path(self):
        return GC._cfg(self.cfg)

    def set_up(self):
        return GC.save_client(self.cfg, json.dumps(self.fake.client_file()).encode("utf-8"))

    def connect(self, athlete=None, **authorize):
        athlete = athlete or self.a
        url = GC.start_login(self.cfg, athlete.id, PORT)
        return GC.handle_callback(self.fake.authorize(url, **authorize))

    def client(self, athlete=None):
        return GC.Client(self.cfg, (athlete or self.a).id, sleep=self.sleeps.append)


@pytest.fixture
def g(tmp_path):
    GC.reset()
    env = G(tmp_path, tmp_path / "cfg")
    yield env
    GC.set_transport(None)
    GC.reset()


def all_bytes(folder):
    return b"".join(tree(folder).values()) if Path(folder).exists() else b""


# ============================================================================= the client file (sync.md#login)
def test_the_client_file_must_be_a_desktop_app_client(g):
    good = g.fake.client_file()
    for bad in (b"not json", "[]", {"web": good["installed"]}, {"installed": {"client_id": "x"}},
                {"installed": dict(good["installed"], client_secret="")}, b"\xff\xfe"):
        with pytest.raises(GC.GoogleError) as e:
            GC.save_client(g.cfg, bad)
        assert e.value.kind == "bad_client" and e.value.message == "This is not a Desktop app client file."
    assert not GC.client_path(g.cfg).exists() and GC.status(g.cfg, g.a.id)["client"] is False
    c = GC.save_client(g.cfg, ("﻿" + json.dumps(good)).encode("utf-8"))      # a BOM is fine
    assert c.client_id == g.fake.CLIENT_ID and GC.load_client(g.cfg) == c
    assert GC.status(g.cfg, g.a.id) == {"client": True, "connected": False, "account": None, "store_available": True}


def test_the_endpoints_are_always_googles_own_whatever_the_file_says(g):
    f = g.fake.client_file()
    f["installed"]["token_uri"] = "https://attacker.example/token"
    f["installed"]["auth_uri"] = "https://attacker.example/auth"
    GC.save_client(g.cfg, f)
    url = GC.start_login(g.cfg, g.a.id, PORT)
    assert url.startswith(GC.AUTH_URI + "?")
    assert g.connect().ok and {h for _m, h in g.fake.LOG} == {"/token"}


def test_no_client_no_store_no_login(g, monkeypatch):
    with pytest.raises(GC.GoogleError) as e:
        GC.start_login(g.cfg, g.a.id, PORT)
    assert e.value.kind == "not_set_up"
    g.set_up()
    from keyring.backends import fail
    keyring.set_keyring(fail.Keyring())
    with pytest.raises(GC.GoogleError) as e:
        GC.start_login(g.cfg, g.a.id, PORT)
    assert e.value.kind == "no_store" and not GC._flows
    with pytest.raises(GC.GoogleError) as e:
        GC.start_login(g.cfg, "../evil", PORT)
    assert e.value.kind == "athlete"


# ============================================================================= test 9: the login
def test_the_login_url_has_pkce_s256_offline_consent_and_the_apps_own_loopback_port(g):
    g.set_up()
    url = GC.start_login(g.cfg, g.a.id, 8123, login_hint="runner@example.com")
    q = dict(urllib.parse.parse_qsl(urllib.parse.urlsplit(url).query))
    assert url.startswith("https://accounts.google.com/o/oauth2/v2/auth?")
    assert q["redirect_uri"] == "http://127.0.0.1:8123/api/google/callback"
    assert q["scope"] == "https://www.googleapis.com/auth/calendar.app.created openid email"
    assert (q["response_type"], q["access_type"], q["prompt"], q["code_challenge_method"]) == \
        ("code", "offline", "consent", "S256")
    assert q["client_id"] == g.fake.CLIENT_ID and "client_secret" not in q and q["login_hint"] == "runner@example.com"
    flow = GC._flows[q["state"]]
    assert 43 <= len(flow["verifier"]) <= 128 and flow["verifier"] not in url and flow["athlete"] == g.a.id
    assert len(q["state"]) >= 32
    assert g.fake.CALLS == {}                                     # nothing sent to Google before the browser goes


def test_a_login_stores_the_refresh_token_encrypted_and_the_account(g):
    g.set_up()
    r = g.connect()
    assert r.ok and r.status_code == 200 and r.athlete_id == g.a.id and r.account == "runner@example.com"
    assert "Connected to Google as runner@example.com." in r.html and "You can close this tab." in r.html
    assert GC.status(g.cfg, g.a.id) == {"client": True, "connected": True, "account": "runner@example.com",
                                        "store_available": True}
    assert GC.status(g.cfg, g.b.id)["connected"] is False
    login = GC.read_login(g.cfg, g.a.id)
    assert login.refresh_token.startswith("1//fake-refresh-") and GC.SCOPE_CALENDAR in login.scope.split()
    assert g.fake.CALLS == {"token": 1}
    cal = g.client().calendar_insert("ALEX – runs", "Made by ALEX Planner.")   # the access token from the login
    assert cal["summary"] == "ALEX – runs" and g.fake.CALLS["token"] == 1
    assert not GC._flows


def test_the_callback_page_speaks_french_and_escapes_the_account(g):
    g.set_up()
    url = GC.start_login(g.cfg, g.a.id, PORT)
    r = GC.handle_callback(g.fake.authorize(url, account="<b>x</b>@example.com"), lang="fr")
    assert r.ok and 'lang="fr"' in r.html and "Connecté à Google" in r.html and "fermer cet onglet" in r.html
    assert "<b>x</b>" not in r.html and "&lt;b&gt;x&lt;/b&gt;@example.com" in r.html
    bad = GC.handle_callback({"state": "nope", "code": "x"}, lang="fr")
    assert bad.status_code == 400 and "Pas connecté à Google" in bad.html and "déjà servi" in bad.html


def test_a_wrong_unknown_or_reused_state_is_refused_and_nothing_is_exchanged(g):
    g.set_up()
    url = GC.start_login(g.cfg, g.a.id, PORT)
    answer = g.fake.authorize(url)
    for params in ({"code": answer["code"], "state": "forged-state"}, {"code": answer["code"]},
                   {"code": answer["code"], "state": ""}):
        r = GC.handle_callback(params)
        assert (r.ok, r.status_code, r.kind) == (False, 400, "state") and "Connect to Google again" in r.html
    assert g.fake.CALLS == {} and GC.read_login(g.cfg, g.a.id) is None
    assert GC.handle_callback(answer).ok                         # the real answer still works…
    again = GC.handle_callback(answer)                           # …once
    assert again.kind == "state" and g.fake.CALLS["token"] == 1


def test_a_state_older_than_ten_minutes_is_refused(g):
    g.set_up()
    t = [1_000_000.0]
    url = GC.start_login(g.cfg, g.a.id, PORT, clock=lambda: t[0])
    t[0] += GC.FLOW_TTL_S + 1
    r = GC.handle_callback(g.fake.authorize(url), clock=lambda: t[0])
    assert r.kind == "state" and g.fake.CALLS == {} and not GC._flows


def test_an_unticked_calendar_scope_is_refused_and_nothing_is_stored(g):
    g.set_up()
    r = g.connect(scopes=["openid", "email"])
    assert (r.ok, r.kind) == (False, "scope")
    assert "Allow ALEX Planner to make its own calendars, then try again." in r.html
    assert GC.read_login(g.cfg, g.a.id) is None and not GC.login_folder(g.cfg, g.a.id).exists()
    assert not GC._access


def test_a_cancelled_consent_is_refused(g):
    g.set_up()
    r = g.connect(deny=True)
    assert (r.ok, r.kind) == (False, "denied") and g.fake.CALLS == {}


def test_the_code_is_exchanged_with_the_pkce_verifier_and_the_same_redirect(g):
    g.set_up()
    url = GC.start_login(g.cfg, g.a.id, PORT)
    answer = g.fake.authorize(url)
    flow = GC._flows[answer["state"]]
    flow["verifier"] = flow["verifier"][::-1]                    # not the verifier of this challenge
    r = GC.handle_callback(answer)
    assert (r.ok, r.kind) == (False, "token") and GC.read_login(g.cfg, g.a.id) is None


def test_a_login_started_for_one_athlete_is_saved_for_that_athlete(g):
    g.set_up()
    url_a = GC.start_login(g.cfg, g.a.id, PORT)
    url_b = GC.start_login(g.cfg, g.b.id, PORT)
    rb = GC.handle_callback(g.fake.authorize(url_b, account="jamie@example.com"))
    ra = GC.handle_callback(g.fake.authorize(url_a))
    assert (ra.athlete_id, rb.athlete_id) == (g.a.id, g.b.id)
    assert GC.read_login(g.cfg, g.a.id).account == "runner@example.com"
    assert GC.read_login(g.cfg, g.b.id).account == "jamie@example.com"


def test_invalid_grant_forgets_the_login_and_is_never_retried(g):
    g.set_up()
    g.connect()
    GC._access.clear()                                           # an hour later: the access token is gone
    g.fake.expire_refresh()                                      # revoked, or a 7-day Testing token
    before = g.fake.CALLS["token"]
    with pytest.raises(GC.GoogleError) as e:
        g.client().calendar_insert("ALEX – runs")
    assert e.value.kind == "reconnect" and "connect to Google again" in e.value.message
    assert g.fake.CALLS["token"] == before + 1 and g.fake.CALLS["calendars.insert"] == 0
    assert GC.read_login(g.cfg, g.a.id) is None and not GC.login_path(g.cfg, g.a.id).exists()
    assert not SF.store_has("google:" + g.a.id)
    with pytest.raises(GC.GoogleError) as e:                     # and nothing tries again by itself
        g.client().calendar_insert("ALEX – runs")
    assert e.value.kind == "not_connected" and g.fake.CALLS["token"] == before + 1
    assert GC.status(g.cfg, g.a.id)["connected"] is False and GC.status(g.cfg, g.a.id)["client"] is True


def test_an_expired_access_token_is_refreshed_once(g):
    g.set_up()
    g.connect()
    c = g.client()
    cid = c.calendar_insert("ALEX – runs")["id"]
    g.fake.expire_access()                                       # 401 on the cached token
    assert c.calendar_get(cid)["id"] == cid and g.fake.CALLS["token"] == 2
    t = [0.0]
    late = GC.Client(g.cfg, g.a.id, clock=lambda: t[0])
    GC._access[GC._key(g.cfg, g.a.id)] = ("ya29.old", 100.0)    # expires within the margin: refreshed first
    t[0] = 100.0 - GC.TOKEN_MARGIN_S + 1
    late.calendar_get(cid)
    assert g.fake.CALLS["token"] == 3 and g.fake.CALLS["calendars.get"] == 3       # 401, retry, then this one


def test_a_401_after_a_fresh_token_forgets_the_login(g):
    g.set_up()
    g.connect()
    g.fake.fail_at("calendars.insert", 1, "401")
    g.fake.fail_at("calendars.insert", 2, "401")
    with pytest.raises(GC.GoogleError) as e:
        g.client().calendar_insert("ALEX – runs")
    assert e.value.kind == "reconnect" and GC.read_login(g.cfg, g.a.id) is None
    assert g.fake.CALLS["calendars.insert"] == 2 and g.fake.CALLS["token"] == 2
    assert len(g.fake.revoked) == 1                              # review R3: revoked at Google before it is forgotten


def test_a_scope_removed_in_the_google_account_forgets_the_login(g):
    g.set_up()
    g.connect()
    g.fake.drop_scope()
    with pytest.raises(GC.GoogleError) as e:
        g.client().calendar_insert("ALEX – runs")
    assert e.value.kind == "reconnect" and GC.read_login(g.cfg, g.a.id) is None
    assert len(g.fake.revoked) == 1 and all(v["revoked"] for v in g.fake.refresh_tokens.values())     # review R3


def test_a_lost_login_is_revoked_at_google_before_it_is_forgotten(g):
    """Review R3: one 403 insufficientPermissions (here on calendars.patch only) used to forget the login on this PC
    while its refresh token stayed valid at Google. It is revoked first (best effort, as Disconnect)."""
    g.set_up()
    g.connect()
    c = g.client()
    cid = c.calendar_insert("ALEX – runs")["id"]
    real = g.fake._calendar

    def patch_refused(name, *a, **k):
        if name == "calendars.patch":
            return fakes.FakeResponse(403, fakes._gerr(403, "insufficientPermissions"))
        return real(name, *a, **k)
    g.fake._calendar = patch_refused
    token = GC.read_login(g.cfg, g.a.id).refresh_token
    with pytest.raises(GC.GoogleError) as e:
        c.calendar_patch(cid, summary="Renamed")
    assert e.value.kind == "reconnect" and GC.read_login(g.cfg, g.a.id) is None
    assert g.fake.revoked == [token] and g.fake.refresh_tokens[token]["revoked"] is True
    g.connect()                                                  # offline at the revoke: forgotten here all the same
    g.fake.fail_at("revoke", 1, "offline")
    with pytest.raises(GC.GoogleError) as e:
        g.client().calendar_patch(cid, summary="Renamed")
    assert e.value.kind == "reconnect" and GC.read_login(g.cfg, g.a.id) is None and len(g.fake.revoked) == 1


@pytest.mark.parametrize("kind", ["429", "403rate"])
def test_a_rate_limit_waits_two_seconds_and_retries_once(g, kind):
    g.set_up()
    g.connect()
    c = g.client()
    g.fake.fail_at("calendars.insert", 1, kind)
    assert c.calendar_insert("ALEX – runs")["id"] and g.sleeps == [2.0]
    g.fake.fail_at("calendars.insert", 1, kind)
    g.fake.fail_at("calendars.insert", 2, kind)
    with pytest.raises(GC.GoogleError) as e:
        c.calendar_insert("ALEX – runs 2")
    assert e.value.kind == "rate_limited" and g.sleeps == [2.0, 2.0] and len(g.fake.calendars) == 1
    assert GC.read_login(g.cfg, g.a.id) is not None              # a rate limit never costs the login


def test_offline_says_so_and_keeps_the_login(g):
    g.set_up()
    g.connect()
    g.fake.fail_at("calendars.insert", 1, "offline")
    with pytest.raises(GC.GoogleError) as e:
        g.client().calendar_insert("ALEX – runs")
    assert e.value.kind == "offline" and e.value.message == "Can't reach Google. Nothing was changed."
    assert GC.read_login(g.cfg, g.a.id) is not None
    url = GC.start_login(g.cfg, g.b.id, PORT)
    g.fake.fail_at("token", 1, "offline")
    r = GC.handle_callback(g.fake.authorize(url))
    assert r.kind == "offline" and GC.read_login(g.cfg, g.b.id) is None


def test_other_http_errors_carry_status_and_reason(g):
    g.set_up()
    g.connect()
    c = g.client()
    with pytest.raises(GC.GoogleError) as e:
        c.calendar_get("gone@group.calendar.google.com")
    assert (e.value.kind, e.value.status, e.value.reason) == ("http", 404, "notFound")
    cid = c.calendar_insert("ALEX – runs")["id"]
    ev = c.event_insert(cid, {"id": "a" * 40, "summary": "Tempo", "start": {"date": "2026-10-23"},
                              "end": {"date": "2026-10-24"}})
    with pytest.raises(GC.GoogleError) as e:
        c.event_insert(cid, {"id": "a" * 40, "summary": "again"})
    assert (e.value.status, e.value.reason) == (409, "duplicate")
    with pytest.raises(GC.GoogleError) as e:
        c.event_update(cid, ev["id"], {"summary": "x"}, etag='"stale"')
    assert e.value.status == 412
    c.event_delete(cid, ev["id"])
    with pytest.raises(GC.GoogleError) as e:
        c.event_delete(cid, ev["id"])
    assert e.value.status == 410


def test_the_rest_calls_round_trip_through_the_fake(g):
    g.set_up()
    g.connect()
    c = g.client()
    cal = c.calendar_insert("ALEX – runs", "Made by ALEX Planner.", "America/Toronto")
    assert c.calendar_patch(cal["id"], summary="Marie – runs")["summary"] == "Marie – runs"
    g.fake.page_size = 2
    for i, d in enumerate(("2026-10-20", "2026-10-23", "2026-10-24", "2026-10-25", "2026-10-26")):
        c.event_insert(cal["id"], {"id": f"{i:05d}", "start": {"date": d}, "end": {"date": d[:-2] + str(int(d[-2:]) + 1)},
                                   "extendedProperties": {"private": {"alex": "1"}}})
    items = c.events_list(cal["id"], "2026-10-22T00:00:00-04:00")
    assert [i["id"] for i in items] == ["00001", "00002", "00003", "00004"] and g.fake.CALLS["events.list"] == 2
    up = c.event_update(cal["id"], "00001", {"summary": "moved", "start": {"date": "2026-10-27"},
                                             "end": {"date": "2026-10-28"}}, etag=items[0]["etag"])
    assert up["summary"] == "moved" and up["status"] == "confirmed"
    c.event_delete(cal["id"], "00002")
    assert "00002" not in g.fake.events() and g.fake.events(deleted=True)["00002"]["status"] == "cancelled"
    c.calendar_delete(cal["id"])
    assert not g.fake.calendars


def test_disconnect_revokes_then_forgets_and_the_calendar_stays(g):
    g.set_up()
    g.connect()
    cid = g.client().calendar_insert("ALEX – runs")["id"]
    rt = GC.read_login(g.cfg, g.a.id).refresh_token
    r = GC.disconnect(g.cfg, g.a.id)
    assert r == {"ok": True, "revoked": True, "message": "Disconnected from Google."} and g.fake.revoked == [rt]
    assert GC.read_login(g.cfg, g.a.id) is None and not SF.store_has("google:" + g.a.id)
    assert cid in g.fake.calendars and GC.has_client(g.cfg)
    with pytest.raises(GC.GoogleError) as e:
        g.client().calendar_get(cid)
    assert e.value.kind == "not_connected"


def test_disconnect_offline_still_forgets_on_this_pc(g):
    g.set_up()
    g.connect()
    g.fake.fail_at("revoke", 1, "offline")
    r = GC.disconnect(g.cfg, g.a.id)
    assert r["ok"] and r["revoked"] is False and "couldn't be reached" in r["message"]
    assert GC.read_login(g.cfg, g.a.id) is None


# ============================================================================= test 10: storage
@pytest.fixture
def g_default(tmp_path, request):
    """As ``g``, with the default per-user config folder (``ALEX_PLANNER_CONFIG_DIR`` of ``isolated_user``)."""
    GC.reset()
    env = G(tmp_path / "data", None)
    yield env
    GC.set_transport(None)
    GC.reset()


def test_the_files_live_only_in_the_isolated_config_folder_encrypted(g_default, request):
    g = g_default
    user_root = request.node.alex_user_root
    cfg = Path(os.environ["ALEX_PLANNER_CONFIG_DIR"])
    assert g.cfg_path == cfg and str(cfg).startswith(str(user_root))
    data_before = {f: tree(f) for f in (g.folder_a, g.folder_b)}
    g.set_up()
    g.connect()
    rt = GC.read_login(None, g.a.id).refresh_token
    files = sorted(p.relative_to(user_root).as_posix() for p in user_root.rglob("*") if p.is_file())
    assert files == sorted(["config/config.json", "config/google/client.enc",
                            f"config/google/{g.a.id}/google_login.enc"])
    everything = all_bytes(user_root) + all_bytes(g.root)
    for secret in (rt, g.fake.CLIENT_SECRET, "ya29.fake-access", "runner@example.com", g.fake.CLIENT_ID):
        assert secret.encode() not in everything, secret
    assert {f: tree(f) for f in (g.folder_a, g.folder_b)} == data_before          # the workspaces hold no token
    hdr = json.loads((cfg / "google" / g.a.id / "google_login.enc").read_text(encoding="utf-8"))
    assert set(hdr) == {"kind", "v", "owner", "mode", "data"} and hdr["kind"] == "alex-google-login"
    assert hdr["owner"] == g.a.id and hdr["mode"] == "key"
    store = request.node.alex_keyring.store
    assert set(store) == {("ALEX Planner", "google:client"), ("ALEX Planner", f"google:{g.a.id}")}


def test_another_athletes_file_does_not_open(g):
    g.set_up()
    g.connect()
    g.connect(g.b, account="jamie@example.com")
    shutil.copyfile(GC.login_path(g.cfg, g.a.id), GC.login_path(g.cfg, g.b.id))     # A's file in B's folder
    assert GC.read_login(g.cfg, g.b.id) is None and GC.status(g.cfg, g.b.id)["connected"] is False
    hdr = json.loads(GC.login_path(g.cfg, g.b.id).read_text(encoding="utf-8"))
    hdr["owner"] = g.b.id                                                           # even with the header edited
    GC.login_path(g.cfg, g.b.id).write_text(json.dumps(hdr), encoding="utf-8")
    assert GC.read_login(g.cfg, g.b.id) is None
    with pytest.raises(GC.GoogleError) as e:
        g.client(g.b).calendar_insert("x")
    assert e.value.kind == "not_connected"
    shutil.copyfile(GC.client_path(g.cfg), GC.login_path(g.cfg, g.b.id))           # the client file as a login
    assert GC.read_login(g.cfg, g.b.id) is None
    assert GC.read_login(g.cfg, g.a.id).account == "runner@example.com"            # A's own still opens


def test_a_lost_key_or_a_damaged_file_fails_closed(g, request):
    g.set_up()
    g.connect()
    request.node.alex_keyring.store.pop(("ALEX Planner", f"google:{g.a.id}"))
    assert GC.read_login(g.cfg, g.a.id) is None and GC.has_client(g.cfg)
    g.connect()
    GC.login_path(g.cfg, g.a.id).write_text("{not json", encoding="utf-8")
    assert GC.read_login(g.cfg, g.a.id) is None
    request.node.alex_keyring.store.pop(("ALEX Planner", "google:client"))
    assert GC.has_client(g.cfg) is False and GC.status(g.cfg, g.a.id)["client"] is False


def test_google_and_garmin_keep_separate_password_store_entries(g, request):
    g.set_up()
    g.connect()
    tokens = A.tokens_for(g.a, g.cfg)
    GL.write_text(tokens, '{"di_token": "x"}', data_folders=tokens.data_folders)
    assert GL.store_has(g.a.id) and SF.store_has(f"google:{g.a.id}")
    GL.forget(tokens)                                           # forgetting the Garmin login…
    assert not GL.store_has(g.a.id)
    assert GC.read_login(g.cfg, g.a.id).account == "runner@example.com"     # …never drops the Google one
    GC.forget_login(g.cfg, g.a.id)
    assert not GC.login_folder(g.cfg, g.a.id).exists()


def test_removing_the_client_forgets_every_athletes_login(g, request):
    g.set_up()
    g.connect()
    g.connect(g.b, account="jamie@example.com")
    GC.start_login(g.cfg, g.a.id, PORT)
    assert sorted(GC.remove_client(g.cfg)) == sorted([g.a.id, g.b.id])
    assert not GC.google_folder(g.cfg).exists() and request.node.alex_keyring.store == {}
    assert not GC._flows and not GC._access and g.fake.revoked == []          # nothing sent to Google


def test_a_config_folder_in_onedrive_is_refused(g, monkeypatch):
    monkeypatch.setenv("OneDrive", str(g.cfg.parent))
    with pytest.raises(GC.GoogleError) as e:
        g.set_up()
    assert e.value.kind == "folder_refused" and "OneDrive" in e.value.message
    assert not GC.client_path(g.cfg).exists()


def test_secret_file_sealed_round_trip_binds_owner_and_label(tmp_path):
    p = tmp_path / "x" / "s.enc"
    SF.write_sealed(p, kind="k", owner="o1", store_user="u1", info="k:o1", payload={"a": 1})
    assert SF.read_sealed(p, kind="k", owner="o1", store_user="u1", info="k:o1") == {"a": 1}
    for kw in ({"owner": "o2"}, {"kind": "other"}, {"info": "k:o2"}, {"store_user": "u2"}):
        args = dict(kind="k", owner="o1", store_user="u1", info="k:o1")
        args.update(kw)
        with pytest.raises(SF.SecretError) as e:
            SF.read_sealed(p, **args)
        assert e.value.kind == "unreadable"
    with pytest.raises(SF.SecretError) as e:
        SF.read_sealed(tmp_path / "none.enc", kind="k", owner="o1", store_user="u1", info="k:o1")
    assert e.value.kind == "missing"


# ============================================================================= the network guard
def test_the_guard_fails_a_real_google_call(no_real_google):
    with pytest.raises(RealGoogleCall):
        requests.get("https://www.googleapis.com/calendar/v3/users/me/calendarList", timeout=1)
    assert no_real_google == ["https://www.googleapis.com/calendar/v3/users/me/calendarList"]
    no_real_google.clear()                                       # this test meant to trip it


def test_without_the_fake_the_app_would_use_real_requests_and_the_guard_stops_it(g, no_real_google):
    g.set_up()
    g.connect()
    GC.set_transport(None)
    GC._access.clear()
    with pytest.raises(RealGoogleCall):                          # not turned into "offline" by the app
        GC.Client(g.cfg, g.a.id).calendar_insert("x")
    assert no_real_google == [GC.TOKEN_URI]
    no_real_google.clear()
