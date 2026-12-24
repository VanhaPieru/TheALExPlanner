"""Which Garmin error is what (``alex.garmin.error_kind``): python-garminconnect says "authentication" for any failure to load
the profile with a saved login, so being offline or refused for too many requests looked like a lost login. The library's
own code runs here with its transport replaced; no network."""
import importlib
import json
import socket
import sys

import pytest

from fakes import FakeGarmin
from test_wp17_multi import tri  # noqa: F401
from test_wp17_strength_garmin import garmin, ok  # noqa: F401

from alex import garmin as G
from alex import garmin_sync as GS

TOKENS = json.dumps({"di_token": "x", "di_refresh_token": "y", "di_client_id": "z"})


@pytest.fixture
def library(monkeypatch):
    """The installed python-garminconnect instead of the fake one."""
    pytest.importorskip("requests")
    mine = {k: m for k, m in sys.modules.items() if k.split(".")[0] == "garminconnect"}
    for k in mine:
        del sys.modules[k]

    def no(*a, **k):
        raise AssertionError("network")
    monkeypatch.setattr(socket.socket, "connect", no)
    try:
        gc = importlib.import_module("garminconnect")
        monkeypatch.setattr("time.sleep", lambda s: None)
        yield gc
    except ImportError:
        pytest.skip("python-garminconnect isn't installed")
    finally:
        for k in [k for k in sys.modules if k.split(".")[0] == "garminconnect"]:
            del sys.modules[k]
        sys.modules.update(mine)


def login_with(gc, answer):
    """A login with a saved token text, Garmin answering the profile request with ``answer``."""
    g = gc.Garmin()
    g.client.loads = lambda text: None
    g.client._token_expires_soon = lambda *a: False

    def api(*a, **k):
        raise answer
    g.client.connectapi = api
    with pytest.raises(Exception) as e:
        g.login(TOKENS)
    assert type(e.value).__name__ == "GarminConnectAuthenticationError"         # what the library makes of all of them
    return e.value


def test_a_saved_login_that_fails_says_why(library):
    import requests
    err = library.GarminConnectConnectionError
    kind = lambda a: G.error_kind(login_with(library, a))               # noqa: E731
    said = lambda a: GS._garmin_error(login_with(library, a), "logging in").message        # noqa: E731
    assert kind(err("API Error 429 - Too Many Requests")) == "rate_limited"
    assert kind(err("API Error 401 - Token is not active")) == kind(err("API Error 403")) == "login_required"
    assert "Not logged in" in said(err("API Error 401"))
    assert kind(err("API Error 503")) == "error" and "503" in said(err("API Error 503"))
    for offline in (requests.exceptions.ConnectionError("getaddrinfo failed"), requests.exceptions.ReadTimeout("slow"),
                    err("Connection error: getaddrinfo failed")):
        assert kind(offline) == "error" and said(offline) == GS.MSG_OFFLINE


def test_a_login_with_nothing_more_to_say_is_over(library):
    assert G.error_kind(library.GarminConnectAuthenticationError("Username and password are required")) == "login_required"
    assert G.error_kind(library.GarminConnectAuthenticationError("No DI refresh token available")) == "login_required"
    assert G.error_kind(library.GarminConnectConnectionError("API Error 401")) == "login_required"       # while it runs
    assert G.error_kind(library.GarminConnectNotFoundError("API Error 404")) == "error"
    assert G.error_kind(RuntimeError("item 14290 failed")) == "error"


@pytest.mark.parametrize("cause,status,kind,says", [
    (ConnectionError("getaddrinfo failed"), 502, "error", "Can't reach Garmin"),
    (RuntimeError("API Error 429"), 429, "rate_limited", "too many requests"),
    (RuntimeError("API Error 401"), 401, "login_required", "Not logged in")])
def test_the_app_says_it_on_the_first_action_after_a_start(tri, monkeypatch, cause, status, kind, says):
    auth = getattr(sys.modules["garminconnect"], "GarminConnectAuthenticationError")

    def login(self, tokenstore=None):
        raise auth("Failed to retrieve social profile") from cause
    monkeypatch.setattr(FakeGarmin, "login", login)
    r = tri.post("/api/garmin/dry-run", {"action": "push"})
    assert r.status_code == status and r.json()["detail"]["garmin"] == kind and says in r.json()["error"], r.text
