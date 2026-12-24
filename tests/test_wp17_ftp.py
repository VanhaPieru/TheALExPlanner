"""WP17 M7 D1: Get FTP from Garmin (docs/planned-vs-done.md#ftp-from-garmin), against the fake Garmin only (no login, no
network).
The key names of the answer are those of a real read (docs/garmin-format.md); its values are made up.

1 what Garmin's answer gives; 2 one read-only request, nothing saved; 3 the refusals; 4 saving it is the profile's own write."""
import copy

import pytest

import fakes
from test_wp17_bike import benv  # noqa: F401
from test_wp17_strength_garmin import garmin, ok  # noqa: F401

from alex import garmin_sync as GS
from alex.sports import get_sport

FakeGarmin = fakes.FakeGarmin
URL = "/api/garmin/profile-value?sport=bike"
ZONES = {"sport": "CYCLING", "functionalThresholdPower": 263.0, "zone1Floor": 0.0, "zone2Floor": 145.0, "zone3Floor": 197.0,
         "zone4Floor": 237.0, "zone5Floor": 276.0, "zone6Floor": 316.0, "zone7Floor": 395.0}


def has(ftp):
    FakeGarmin.ESTIMATES = {"power_zones": {**ZONES, "functionalThresholdPower": ftp}}


# ----------------------------------------------------------------------------- 1 the answer
@pytest.mark.parametrize("answer, value, code", [
    (ZONES, 263, None), ([ZONES], 263, None), ({**ZONES, "functionalThresholdPower": 50}, 50, None),
    ({**ZONES, "functionalThresholdPower": 600}, 600, None),
    ({**ZONES, "functionalThresholdPower": 49}, None, "sport_bike.garmin_ftp_range"),
    ({**ZONES, "functionalThresholdPower": 601}, None, "sport_bike.garmin_ftp_range"),
    ({**ZONES, "functionalThresholdPower": None}, None, "sport_bike.garmin_no_ftp"),
    ({**ZONES, "functionalThresholdPower": 0}, None, "sport_bike.garmin_no_ftp"),
    ({**ZONES, "functionalThresholdPower": float("nan")}, None, "sport_bike.garmin_no_ftp"),
    ({**ZONES, "functionalThresholdPower": "263"}, None, "sport_bike.garmin_no_ftp"),
    ({}, None, "sport_bike.garmin_no_ftp"), ([], None, "sport_bike.garmin_no_ftp"), (None, None, "sport_bike.garmin_no_ftp"),
])
def test_what_garmins_answer_gives(answer, value, code):
    got = get_sport("bike").read_garmin_value(copy.deepcopy(answer))
    assert set(got) == {"path", "unit", "value", "message"}                      # no zone limit
    assert (got["path"], got["unit"], got["value"]) == ("bike.ftp", "W", value)
    assert (got["message"].code if got["message"] else None) == code


# ----------------------------------------------------------------------------- 2 one request, nothing saved
def test_one_read_only_request_and_nothing_is_saved(benv, garmin):
    has(263.0)
    before = ok(benv.get("/api/workspace"))
    FakeGarmin.CALLS.clear()
    assert ok(benv.get(URL)) == {"sport": "bike", "path": "bike.ftp", "unit": "W", "value": 263, "message": None,
                                 "read_on": benv.state.today().isoformat()}
    assert {k: n for k, n in FakeGarmin.CALLS.items() if n} == {"get_power_zones_for_sport": 1}
    assert ok(benv.get("/api/workspace")) == before
    assert GS.progress() == {"active": False}


def test_none_and_out_of_range_say_so(benv, garmin):
    got = ok(benv.get(URL))
    assert got["value"] is None and got["message"] == "Garmin has no cycling FTP for this account."
    has(700)
    got = ok(benv.get(URL))
    assert got["value"] is None and got["message"] == "Garmin answered 700 W, outside 50 to 600 W. Nothing was changed."
    assert got["message_code"] == "sport_bike.garmin_ftp_range" and got["message_params"] == {"value": 700, "min": 50, "max": 600}
    assert ok(benv.get("/api/profile"))["bike"]["ftp"] == 250


# ----------------------------------------------------------------------------- 3 the refusals
def refused(r, status, garmin_kind=None):
    assert r.status_code == status, r.text
    if garmin_kind:
        assert r.json()["detail"]["garmin"] == garmin_kind
    return r.json()["error"]


def test_the_errors_are_those_of_garmins_estimates(benv, garmin, monkeypatch):
    has(263)
    FakeGarmin.fail_at("get_power_zones_for_sport", 1)
    assert "too many requests" in refused(benv.get(URL), 429, "rate_limited")
    FakeGarmin.fail_at("get_power_zones_for_sport", 1, kind="error")
    assert "while reading the cycling FTP" in refused(benv.get(URL), 502, "error")
    assert GS._busy.acquire(blocking=False)
    try:
        assert "Another Garmin operation is running" in refused(benv.get(URL), 409, "busy")
        FakeGarmin.CALLS.clear()
        benv.get(URL)
        assert not FakeGarmin.CALLS["get_power_zones_for_sport"]
    finally:
        GS._busy.release()
    assert ok(benv.get(URL))["value"] == 263                                      # none of them leaves it busy

    def locked(tokens):
        raise GS.error("locked", "a password first", 423)
    with monkeypatch.context() as m:
        m.setattr(GS, "client", locked)
        refused(benv.get(URL), 423, "locked")
    GS.reset()
    monkeypatch.setattr(GS, "tokens_present", lambda tokens: False)
    assert "Not logged in to Garmin" in refused(benv.get(URL), 401, "login_required")


def test_a_sport_without_one_or_not_enabled_asks_garmin_nothing(benv, garmin):
    FakeGarmin.CALLS.clear()
    assert benv.get("/api/garmin/profile-value?sport=run").json()["code"] == "sports.no_garmin_value"
    refused(benv.get("/api/garmin/profile-value?sport=run"), 404)
    refused(benv.get("/api/garmin/profile-value?sport=chess"), 404)
    p = ok(benv.get("/api/profile"))
    ok(benv.put("/api/profile", {**p, "sports": ["run"]}))
    r = benv.get(URL)
    assert r.status_code == 422 and r.json()["code"] == "ops.sport_not_enabled"
    assert not any(FakeGarmin.CALLS.values())


@pytest.mark.parametrize("mode", ["read", "write"])
def test_an_ai_cannot_ask_garmin_for_it(benv, garmin, mode):
    has(263)
    assert benv.put("/api/ai-access", {"mode": mode}).status_code == 200
    FakeGarmin.CALLS.clear()
    r = benv.get(URL, headers={"X-Alex-Client": "mcp; tests"})
    assert r.status_code == 403 and not any(FakeGarmin.CALLS.values())


# ----------------------------------------------------------------------------- 4 saved as a test's FTP is
def test_it_is_saved_with_its_source_and_one_undo(benv, garmin):
    has(263)
    got = ok(benv.get(URL))
    p = ok(benv.get("/api/profile"))
    saved = ok(benv.put("/api/profile", {**p, "bike": {**p["bike"], "ftp": got["value"]},
                                         "sources": {"bike.ftp": {"method": "garmin", "date": got["read_on"]}}}))
    assert saved["bike"]["ftp"] == 263 and saved["sources"]["bike.ftp"]["method"] == "garmin"
    assert not FakeGarmin.writes()
    ok(benv.post("/api/undo", {}))
    assert ok(benv.get("/api/profile"))["bike"]["ftp"] == 250
