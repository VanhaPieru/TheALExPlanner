"""QoL-18 B2 (docs/planned-vs-done.md#what-is-read-and-kept, D-W269, D-W291): reading completed activities into the
athlete's cache (``alex/activities_read.py`` through ``POST /api/activities/read``), against the fake Garmin account
only. No login, no network, no real Credential Manager (the autouse isolation of tests/conftest.py), throw-away data
folders.

Covered: the range and its inclusive ends; the first read (28 days back, or a date) and the status the start prompt needs;
requests per activity (five, no step details, no splits, ``maxpoly=0``, ``maxchart=10000``); non-run activities as a summary
only; last-read moving only to the last day read completely (a 429 midway, a Cancel, an activity that failed, three in a
row); a re-read fetching only what is new or changed; Garmin is the truth inside the range (a vanished activity: index,
file, link, unlinked id; a changed one: row, file, headline, link kept); backfill (every run left in one run, Cancel, how many
remain, the last read day untouched); the account guard, the lock, a password-locked login, no login; Forget activity details; an athlete
switch; one system change; and the privacy check through the real read path (no coordinate, station or identity word in
any file of the data folder).
"""
import gzip
import json
import os
import sys

import pytest

pytest.importorskip("fastapi")
pytest.importorskip("httpx")
pytest.importorskip("cryptography")
pytest.importorskip("keyring")

import fakes  # noqa: E402
from athlete_env import AthleteEnv, tree  # noqa: E402

from alex import activities as A  # noqa: E402
from alex import activities_read as AR  # noqa: E402
from alex import garmin as G  # noqa: E402
from alex import garmin_login as GL  # noqa: E402
from alex import garmin_sync as GS  # noqa: E402
from alex import model as M  # noqa: E402
from alex.store import Patch  # noqa: E402

FakeGarmin = fakes.FakeGarmin
CALLS = ("get_activity", "get_activity_laps", "get_activity_details", "get_activity_weather",
         "get_activity_hr_in_timezones")
NOT_FETCHED = ("get_activity_step_details", "get_activity_splits", "get_activity_typed_splits",
               "get_activity_split_summaries", "get_activity_polyline", "get_activity_map_details", "download_activity")
COORD_KEYS = {"startLatitude", "startLongitude", "endLatitude", "endLongitude", "directLatitude", "directLongitude",
              "latitude", "longitude"}


@pytest.fixture
def ae(tmp_path, clock, monkeypatch):
    """Athlete A open on the tracked JSON fixture, logged in to the fake Garmin, today = Nov 24, 2026."""
    fakes.install()
    FakeGarmin.reset()
    GS.reset()
    AR.reset()
    monkeypatch.setattr(GL, "SCRYPT_N", 2 ** 10)
    monkeypatch.setattr(G, "PAUSE", 0)
    clock.set(2026, 11, 24)
    e = AthleteEnv(tmp_path, clock)
    r = e.post("/api/garmin/login", {"email": "sam@example.com", "password": "s3cret-garmin-pw"})
    assert r.status_code == 200 and r.json()["ok"], r.text
    e.clock = clock
    yield e
    e.close()
    GS.reset()
    AR.reset()
    FakeGarmin.reset()


def read(ae, **body):
    return ae.post("/api/activities/read", body)


def ok(r, code=200):
    assert r.status_code == code, r.text
    return r.json()


def ws(ae):
    return json.loads((ae.folder_a / "workspace.json").read_text(encoding="utf-8"))


def index(ae):
    return A.read_index(ae.folder_a)


def rows(ae):
    return {r["id"]: r for r in index(ae)["activities"]}


def calls(*names):
    return {n: FakeGarmin.CALLS[n] for n in names}


def system_patch(ae, label, *patches):
    ae.state.store.apply_change({"label": label, "patches": list(patches)}, origin="system")


def link(ae, entry_id, activity_id, match="auto", **fields):
    """A session linked to an activity (what B3 will write), as a system change."""
    entry = M.to_dict(next(e for e in ae.state.store.workspace().calendar if e.id == entry_id))
    entry["actual"] = dict({"activity_id": activity_id, "match": match, "linked_at": "2026-11-21T08:12:00",
                            "start_time": "2026-11-20T06:41:12", "type": "running", "distance_km": 5.0, "duration_s": 1500,
                            "avg_hr": 148}, **fields)
    system_patch(ae, "test link", Patch(("calendar", entry_id), None, entry))


def entry(ae, entry_id):
    return next(e for e in ws(ae)["calendar"] if e["id"] == entry_id)


def record_account(ae, name="sam_t"):
    gs = M.to_dict(ae.state.store.workspace().garmin_sync)
    gs["account"] = name
    system_patch(ae, "test account", Patch(("garmin_sync",), None, gs))


def cache_files(folder):
    return sorted(str(p.relative_to(folder)).replace(os.sep, "/") for p in (folder / "garmin-cache").rglob("*")
                  if p.is_file()) if (folder / "garmin-cache").exists() else []


@pytest.fixture
def week(ae):
    """A structured run (Nov 20), a free run (Nov 21) and a ride (Nov 22)."""
    return (FakeGarmin.add_structured_run("2026-11-20"), FakeGarmin.add_free_run("2026-11-21"),
            FakeGarmin.add_other_activity("2026-11-22"))


# ============================================================================= the first read
def test_the_first_read_starts_28_days_back_and_asks_for_five_requests_a_run(ae, week):
    structured, free, ride = week
    old = FakeGarmin.add_free_run("2026-10-20")                         # before the default start (Oct 27): not read
    st = ok(ae.get("/api/garmin/status"))
    assert st["last_activities_read"] is None and st["activities_read_due"] is True
    assert st["activities_read_from"] == "2026-10-27" and st["activities_without_detail"] == 0
    r = ok(read(ae))
    assert (r["from"], r["to"], r["mode"]) == ("2026-10-27", "2026-11-24", "new")
    assert (r["listed"], r["runs"], r["others"], r["added"], r["detail_fetched"]) == (3, 2, 1, 3, 2)
    assert (r["updated"], r["removed"], r["detail_failed"], r["remaining"], r["stopped"]) == (0, 0, 0, 0, None)
    assert r["last_activities_read"] == "2026-11-24" and r["without_detail"] == 0
    assert old not in rows(ae)
    assert calls(*CALLS) == {n: 2 for n in CALLS}                       # five requests, for the two runs; none for the ride
    assert calls(*NOT_FETCHED) == {n: 0 for n in NOT_FETCHED}
    detail_calls = [kw for m, kw in FakeGarmin.ACTIVITY_CALLS if m == "get_activity_details"]
    assert detail_calls == [{"maxchart": 10000, "maxpoly": 0}] * 2
    assert {r["id"]: r["detail"] for r in index(ae)["activities"]} == {structured: "full", free: "full", ride: "none"}
    assert cache_files(ae.folder_a) == ["garmin-cache/activities.json", f"garmin-cache/activities/{structured}.json.gz",
                                        f"garmin-cache/activities/{free}.json.gz"]
    assert rows(ae)[structured]["workout_id"] == 1000000777 and index(ae)["privacy_level"] == "none"
    assert A.read_activity(ae.folder_a, structured)["series"]["t"] and A.read_activity(ae.folder_a, free)["laps"]
    assert ws(ae)["garmin_sync"]["last_activities_read"] == "2026-11-24"
    st = ok(ae.get("/api/garmin/status"))
    assert st["last_activities_read"] == "2026-11-24" and st["activities_read_due"] is False
    assert st["activities_read_from"] == "2026-11-21"                   # the next one looks 3 days further back


def test_the_first_read_takes_a_start_date(ae, week):
    r = ok(read(ae, **{"from": "2026-11-21"}))
    assert r["from"] == "2026-11-21" and (r["listed"], r["runs"], r["detail_fetched"]) == (2, 1, 1)
    assert week[0] not in rows(ae) and week[1] in rows(ae)


def test_both_ends_of_the_range_are_read(ae):
    before = FakeGarmin.add_free_run("2026-11-19")
    first = FakeGarmin.add_free_run("2026-11-20")
    last = FakeGarmin.add_free_run("2026-11-22")
    after = FakeGarmin.add_free_run("2026-11-23")
    r = ok(read(ae, **{"from": "2026-11-20", "to": "2026-11-22"}))
    assert set(rows(ae)) == {first, last} and r["detail_fetched"] == 2 and before not in rows(ae) and after not in rows(ae)
    # the read stopped at Nov 22, so that is the last day read completely (not today)
    assert r["last_activities_read"] == "2026-11-22" and ws(ae)["garmin_sync"]["last_activities_read"] == "2026-11-22"


def test_a_read_is_one_system_change_that_is_not_undoable(ae, week):
    n = len(ok(ae.get("/api/changes"))["changes"])
    ok(read(ae))
    log = ok(ae.get("/api/changes"))
    assert [c["label"] for c in log["changes"][n:]] == ["Read Garmin activities"] and log["can_undo"] is False
    ok(read(ae))                                                         # nothing changed: nothing written
    assert len(ok(ae.get("/api/changes"))["changes"]) == n + 1


def test_the_dates_are_checked(ae, week):
    for body in ({"from": "2026-11-25"}, {"to": "2026-11-25"}, {"from": "2026-11-23", "to": "2026-11-22"},
                 {"details": "backfill"}, {"details": "all"}, {"from": "soon"}):
        assert read(ae, **body).status_code == 422, body
    assert FakeGarmin.CALLS["get_activities_by_date"] == 0 and cache_files(ae.folder_a) == []


# ============================================================================= non-run activities, a re-read
def test_other_sports_keep_a_summary_row_only(ae, week):
    ride = week[2]
    ok(read(ae))
    assert rows(ae)[ride]["type"] == "cycling" and rows(ae)[ride]["detail"] == "none"
    assert not A.activity_path(ae.folder_a, ride).exists() and ok(ae.get("/api/garmin/status"))["activities_without_detail"] == 0


def test_a_second_read_starts_3_days_before_the_last_read_day_and_fetches_only_what_is_new(ae):
    ae.clock.set(2026, 11, 22)
    morning = FakeGarmin.add_free_run("2026-11-22")
    r = ok(read(ae, **{"from": "2026-11-20"}))
    assert r["detail_fetched"] == 1 and r["last_activities_read"] == "2026-11-22"
    evening = FakeGarmin.add_structured_run("2026-11-22")                # run after the previous read, same day
    ae.clock.set(2026, 11, 23)
    FakeGarmin.CALLS.clear()
    r = ok(read(ae))
    assert (r["from"], r["to"]) == ("2026-11-19", "2026-11-23")          # the last read day and the 3 before are read again
    assert (r["listed"], r["added"], r["updated"], r["detail_fetched"]) == (2, 1, 0, 1)
    assert FakeGarmin.CALLS["get_activity"] == 1 and set(rows(ae)) == {morning, evening}
    assert r["last_activities_read"] == "2026-11-23"
    FakeGarmin.CALLS.clear()
    r = ok(read(ae))                                                     # nothing new: the list only
    assert r["detail_fetched"] == 0 and FakeGarmin.CALLS["get_activity"] == 0 and FakeGarmin.CALLS["get_activities_by_date"] == 1


def status(ae, entry_id):
    return ok(ae.get(f"/api/calendar/{entry_id}/planned-vs-done"))["session"]["status"]


@pytest.mark.parametrize("by_ai", [False, True])
def test_a_run_the_watch_sent_after_the_read_of_its_day_is_read_the_next_time(ae, by_ai):
    """Every read looks 3 days before the last read day, an AI's or not; the day the screen proposes is the same one."""
    ok(read(ae))                                                         # Nov 24: the watch hasn't sent Nov 23 yet
    assert status(ae, "c_7f3a9c01") == "missed"
    late = FakeGarmin.add_free_run("2026-11-23")
    ae.clock.set(2026, 11, 25)
    proposed = ok(ae.get("/api/garmin/status"))["activities_read_from"]
    if by_ai:
        ok(ae.post("/api/activities/ai/read", {}))
    else:
        assert ok(read(ae))["from"] == proposed == "2026-11-21"
    assert late in rows(ae) and entry(ae, "c_7f3a9c01")["actual"]["activity_id"] == late
    assert status(ae, "c_7f3a9c01") != "missed" and index(ae)["range"] == {"from": "2026-10-27", "to": "2026-11-25"}


def test_reading_the_days_before_again_moves_no_link_made_or_refused_by_hand(ae):
    a, b = FakeGarmin.add_free_run("2026-11-22"), FakeGarmin.add_free_run("2026-11-23")
    ok(read(ae))
    link(ae, "c_q1w2e3", a, "manual")                                    # by hand, on a session of another day
    ok(ae.delete("/api/calendar/c_7f3a9c01/actual"))                     # unlinked by hand: Nov 23's run
    before = {i: entry(ae, i).get("actual") for i in ("c_q1w2e3", "c_7f3a9c01")}
    assert before["c_7f3a9c01"] is None and b in ws(ae)["garmin_sync"]["activities_unlinked"]
    ae.clock.set(2026, 11, 25)
    r = ok(read(ae))
    assert (r["listed"], r["linked"]) == (2, 0)
    assert {i: entry(ae, i).get("actual") for i in before} == before


@pytest.mark.parametrize("how", ["damaged", "gone"])
@pytest.mark.parametrize("body", [{}, {"from": "2026-11-24"}, {"from": "2026-11-20", "to": "2026-11-22", "details": "backfill"}])
def test_a_lost_list_reads_the_last_28_days_again_and_says_so(ae, how, body):
    old = [FakeGarmin.add_free_run(d) for d in ("2026-11-02", "2026-11-20", "2026-11-23")]
    first = ok(read(ae))
    assert first["list_lost"] is False and set(rows(ae)) == set(old)
    links = {e["id"]: e.get("actual") for e in ws(ae)["calendar"]}
    path = A.index_path(ae.folder_a)
    path.write_text("{", encoding="utf-8") if how == "damaged" else path.unlink()
    st = ok(ae.get("/api/garmin/status"))
    assert (st["activities_read_due"], st["activities_read_from"]) == (True, "2026-10-27")
    r = ok(read(ae, **body))
    assert (r["from"], r["to"], r["list_lost"]) == ("2026-10-27", "2026-11-24", True)
    assert set(rows(ae)) == set(old) and index(ae)["range"] == {"from": "2026-10-27", "to": "2026-11-24"}
    assert {e["id"]: e.get("actual") for e in ws(ae)["calendar"]} == links
    st = ok(ae.get("/api/garmin/status"))
    assert (st["activities_read_due"], st["activities_read_from"]) == (False, "2026-11-21")
    assert ok(read(ae))["list_lost"] is False
    assert "list_lost" not in ok(ae.post("/api/activities/ai/read", {}))
    path.unlink()
    assert ok(ae.post("/api/activities/ai/read", {}))["list_lost"] is True


# ============================================================================= last read moves only to a complete day
def three_runs():
    return [FakeGarmin.add_free_run("2026-11-20"), FakeGarmin.add_free_run("2026-11-21"),
            FakeGarmin.add_free_run("2026-11-22")]


def test_a_429_midway_keeps_what_was_read_and_the_last_day_stops_before_it(ae):
    a, b, c = three_runs()
    FakeGarmin.fail_at("get_activity_details", 2)                         # the second run's details: 429
    r = ok(read(ae))
    assert r["stopped"] == "rate_limited" and "429" in r["message"] and r["detail_fetched"] == 1 and r["remaining"] == 2
    assert {x["id"]: x["detail"] for x in index(ae)["activities"]} == {a: "full", b: "none", c: "none"}
    assert A.read_activity(ae.folder_a, a) is not None and A.read_activity(ae.folder_a, b) is None
    assert r["last_activities_read"] == "2026-11-20" == ws(ae)["garmin_sync"]["last_activities_read"]
    assert ok(ae.get("/api/garmin/status"))["activities_without_detail"] == 2
    assert GS.progress()["active"] is False and not GS._busy.locked()
    r = ok(read(ae))                                                      # resumes at Nov 20, fetches the two left only
    assert r["from"] == "2026-11-17" and r["detail_fetched"] == 2 and r["stopped"] is None
    assert r["last_activities_read"] == "2026-11-24" and calls("get_activity") == {"get_activity": 3 + 1}


def test_a_429_on_the_list_is_an_error_and_writes_nothing(ae, week):
    FakeGarmin.fail_at("get_activities_by_date", 1)
    before = tree(ae.folder_a)
    r = read(ae)
    assert r.status_code == 429 and r.json()["detail"]["garmin"] == "rate_limited"
    assert tree(ae.folder_a) == before and cache_files(ae.folder_a) == []


def test_cancel_stops_after_the_current_activity_and_keeps_what_was_read(ae, monkeypatch):
    a, b, c = three_runs()
    n = [0]

    def pause():
        n[0] += 1
        if n[0] == 8:                                    # the list was pause 1; the second run's 2nd request is pause 8
            assert AR.cancel() == {"cancelling": True}
    monkeypatch.setattr(GS, "_pause", pause)
    seen = []
    real_say = GS._say
    monkeypatch.setattr(GS, "_say", lambda *a, **k: (seen.append(a), real_say(*a, **k)))
    r = ok(read(ae))
    assert r["stopped"] == "cancelled" and r["detail_fetched"] == 2 and r["remaining"] == 1
    assert r["message"].startswith("Cancelled.") and "2 activities" in r["message"]
    assert {x["id"]: x["detail"] for x in index(ae)["activities"]} == {a: "full", b: "full", c: "none"}   # b finished
    assert r["last_activities_read"] == "2026-11-21"                      # the third run's day is the one to read again
    assert [s[1:] for s in seen if s[0].startswith("Reading activities")] == [(0, 3), (1, 3)]   # "n of 3 activities"
    assert not GS._busy.locked() and AR.cancel() == {"cancelling": False}


def test_the_cancel_route_when_nothing_runs(ae):
    assert ok(ae.post("/api/activities/read/cancel", None)) == {"cancelling": False}
    AR.cancel()                                                          # a stale Cancel never stops the next read
    three_runs()
    assert ok(read(ae))["stopped"] is None


def test_an_activity_that_fails_is_marked_and_read_again_next_time(ae):
    a, b, c = three_runs()
    FakeGarmin.fail_at("get_activity_laps", 2, kind="error")              # the second run: a server error
    r = ok(read(ae))
    assert r["stopped"] is None and r["detail_fetched"] == 2 and r["detail_failed"] == 1 and r["remaining"] == 1
    assert {x["id"]: x["detail"] for x in index(ae)["activities"]} == {a: "full", b: "failed", c: "full"}
    assert r["last_activities_read"] == "2026-11-20"                      # the failed day is not complete
    r = ok(read(ae))
    assert r["detail_fetched"] == 1 and r["detail_failed"] == 0 and rows(ae)[b]["detail"] == "full"
    assert r["last_activities_read"] == "2026-11-24"


def test_three_failures_in_a_row_stop_the_run(ae, monkeypatch):
    ids = [FakeGarmin.add_free_run(f"2026-11-{d}") for d in (17, 18, 19, 20)]

    def boom(self, activity_id):
        raise RuntimeError("500 Server Error")
    monkeypatch.setattr(FakeGarmin, "get_activity_laps", boom)
    r = ok(read(ae))
    assert r["stopped"] == "error" and r["detail_failed"] == 3 and r["detail_fetched"] == 0 and "errors" in r["message"]
    assert [rows(ae)[i]["detail"] for i in ids] == ["failed", "failed", "failed", "none"]
    assert r["last_activities_read"] == "2026-11-16"                      # the day before the first one not read


def test_weather_that_garmin_does_not_have_is_not_a_failure(ae, monkeypatch):
    a = FakeGarmin.add_free_run("2026-11-21")

    def nothing(self, activity_id):
        raise RuntimeError("404 not found")
    monkeypatch.setattr(FakeGarmin, "get_activity_weather", nothing)
    r = ok(read(ae))
    assert r["detail_fetched"] == 1 and r["detail_failed"] == 0 and A.read_activity(ae.folder_a, a)["weather"] == {}


def test_a_lost_login_midway_stops_the_run_and_keeps_what_was_read(ae, monkeypatch):
    a, b, c = three_runs()
    real = FakeGarmin.get_activity_details

    def details(self, activity_id, **kw):
        if activity_id == b:
            raise getattr(sys.modules["garminconnect"], "GarminConnectAuthenticationError")("401 Unauthorized")
        return real(self, activity_id, **kw)
    monkeypatch.setattr(FakeGarmin, "get_activity_details", details)
    r = ok(read(ae))
    assert r["stopped"] == "login_required" and r["detail_fetched"] == 1 and rows(ae)[a]["detail"] == "full"
    assert GS._clients == {} and not GS._busy.locked()


# ============================================================================= Garmin is the truth inside the range
def test_a_vanished_activity_leaves_the_index_its_file_goes_and_its_link_is_cleared(ae):
    a, b, c = three_runs()
    ok(read(ae))
    link(ae, "c_q1w2e3", b, "manual")
    link(ae, "c_l0c4lb01", c)
    link(ae, "c_z9y8x7", 0, "none", distance_km=None, duration_s=None, avg_hr=None, type=None, start_time=None)
    system_patch(ae, "test unlinked", Patch(("garmin_sync",), None,
                                            dict(M.to_dict(ae.state.store.workspace().garmin_sync),
                                                 activities_unlinked=[b, 99])))
    FakeGarmin.A.pop(b)                                                  # deleted on Garmin
    r = ok(read(ae, **{"from": "2026-11-01"}))
    assert (r["removed"], r["unlinked"], r["listed"], r["detail_fetched"]) == (1, 1, 2, 0)
    assert set(rows(ae)) == {a, c} and not A.activity_path(ae.folder_a, b).exists() and A.activity_path(ae.folder_a, a).exists()
    assert entry(ae, "c_q1w2e3")["actual"] is None                       # the link is cleared (saved as null)
    assert entry(ae, "c_l0c4lb01")["actual"]["activity_id"] == c          # a live link is untouched
    assert entry(ae, "c_z9y8x7")["actual"]["match"] == "none"             # "not done" is untouched
    assert ws(ae)["garmin_sync"]["activities_unlinked"] == [99]           # the gone id leaves the never-link list
    assert ws(ae)["garmin_sync"]["last_activities_read"] == "2026-11-24"


def test_a_failed_save_at_the_end_of_a_read_never_leaves_a_link_to_a_deleted_run(ae, monkeypatch):
    """Fix pack 2 R4: a vanished run leaves the index (and its file goes) only once the change clearing its links is saved:
    when that save fails (here a 409, changed on disk), the next read still finds it gone and clears the link."""
    from alex.store import ChangeConflictError
    a, b, c = three_runs()
    ok(read(ae))
    link(ae, "c_q1w2e3", b, "manual", start_time="2026-11-21T17:05:30")
    system_patch(ae, "test unlinked", Patch(("garmin_sync",), None,
                                            dict(M.to_dict(ae.state.store.workspace().garmin_sync), activities_unlinked=[b])))
    FakeGarmin.A.pop(b)                                                  # deleted on Garmin
    store = ae.state.store
    real = store.apply_built
    fails = [1]

    def once(*args, **kw):
        if fails and fails.pop():
            raise ChangeConflictError("the workspace changed on disk (another PC or a restore): reload")
        return real(*args, **kw)
    monkeypatch.setattr(store, "apply_built", once)
    r = read(ae, **{"from": "2026-11-01"})
    assert r.status_code == 409, r.text
    assert entry(ae, "c_q1w2e3")["actual"]["activity_id"] == b            # the save failed ...
    assert b in rows(ae) and A.activity_path(ae.folder_a, b).exists()     # ... so the cache still has the run
    r = ok(read(ae, **{"from": "2026-11-01"}))
    assert (r["removed"], r["unlinked"]) == (1, 1)                        # the next read finds it gone again
    assert entry(ae, "c_q1w2e3")["actual"] is None and ws(ae)["garmin_sync"].get("activities_unlinked") is None
    assert b not in rows(ae) and not A.activity_path(ae.folder_a, b).exists()
    assert set(rows(ae)) == {a, c} and A.activity_path(ae.folder_a, c).exists()


def test_a_vanished_activity_on_a_frozen_session_clears_it_too(ae):
    a = FakeGarmin.add_free_run("2026-11-01")
    ok(read(ae, **{"from": "2026-11-01"}))
    link(ae, "c_3k9x2m", a)                                                # Nov 1: frozen in the fixture
    assert entry(ae, "c_3k9x2m")["frozen"] is True
    FakeGarmin.A.pop(a)
    r = ok(read(ae, **{"from": "2026-11-01"}))
    assert r["unlinked"] == 1 and not entry(ae, "c_3k9x2m").get("actual") and entry(ae, "c_3k9x2m")["frozen"] is True


def test_read_again_from_a_later_day_never_skips_days_not_read(ae):
    """Fix pack 2 R6: a read that would start after the day following the last read day is refused (422 on ``from``,
    nothing read): the days between were never read, and covering them would mark their sessions missed and hide the read
    prompt. From the day after the last read on, or earlier, it reads as usual; a backfill whose range doesn't touch the
    days read leaves the index range as it was."""
    FakeGarmin.add_free_run("2026-11-10")
    ok(read(ae, **{"from": "2026-11-01"}))
    assert ws(ae)["garmin_sync"]["last_activities_read"] == "2026-11-24"
    assert index(ae)["range"] == {"from": "2026-11-01", "to": "2026-11-24"}
    ae.clock.set(2026, 12, 22)
    calls0 = FakeGarmin.CALLS["get_activities_by_date"]
    r = read(ae, **{"from": "2026-12-15"})
    assert r.status_code == 422 and r.json()["issues"][0]["where"]["field"] == "from"
    assert "2026-11-25" in r.json()["error"]
    assert FakeGarmin.CALLS["get_activities_by_date"] == calls0 and ws(ae)["garmin_sync"]["last_activities_read"] == "2026-11-24"
    assert index(ae)["range"] == {"from": "2026-11-01", "to": "2026-11-24"}
    rec = ok(ae.get("/api/calendar/c_l0c4lb01/planned-vs-done"))                  # Dec 5: not read, so not missed
    assert rec["session"]["status"] != "missed"
    st = ok(ae.get("/api/garmin/status"))
    assert (st["activities_read_due"], st["activities_read_from"]) == (True, "2026-11-21")
    old = FakeGarmin.add_free_run("2026-09-10")                                    # a backfill of September only
    ok(read(ae, **{"from": "2026-09-01", "to": "2026-09-30", "details": "backfill"}))
    assert rows(ae)[old]["detail"] == "full" and index(ae)["range"] == {"from": "2026-11-01", "to": "2026-11-24"}
    r = ok(read(ae, **{"from": "2026-11-25"}))                                     # the day after the last read: fine
    assert r["last_activities_read"] == "2026-12-22" and index(ae)["range"] == {"from": "2026-11-01", "to": "2026-12-22"}
    assert ok(ae.get("/api/calendar/c_l0c4lb01/planned-vs-done"))["session"]["status"] == "missed"   # now read: missed
    assert ok(read(ae, **{"from": "2026-11-01"}))["last_activities_read"] == "2026-12-22"   # earlier: a read again


def test_only_the_days_of_the_range_are_judged(ae):
    old = FakeGarmin.add_free_run("2026-11-10")
    keep = FakeGarmin.add_free_run("2026-11-22")
    ok(read(ae, **{"from": "2026-11-01"}))
    FakeGarmin.A.pop(old)
    ok(read(ae, **{"from": "2026-11-20"}))                                 # Nov 10 is outside: Garmin wasn't asked
    assert set(rows(ae)) == {old, keep} and A.activity_path(ae.folder_a, old).exists()


def test_a_changed_activity_is_updated_its_detail_read_again_and_its_link_kept(ae):
    a, b, c = three_runs()
    ok(read(ae))
    link(ae, "c_q1w2e3", b, "manual")
    FakeGarmin.A[b]["row"]["distance"] = 9876.5
    FakeGarmin.A[b]["row"]["duration"] = 3000.0
    FakeGarmin.A[b]["summary"]["summaryDTO"]["distance"] = 9876.5
    FakeGarmin.CALLS.clear()
    r = ok(read(ae, **{"from": "2026-11-20"}))
    assert (r["updated"], r["added"], r["detail_fetched"]) == (1, 0, 1) and FakeGarmin.CALLS["get_activity"] == 1
    assert rows(ae)[b]["distance_m"] == 9876.5 and rows(ae)[b]["detail"] == "full"
    assert A.read_activity(ae.folder_a, b)["summary"]["distance"] == 9876.5
    act = entry(ae, "c_q1w2e3")["actual"]
    assert (act["distance_km"], act["duration_s"]) == (9.88, 3000)         # the headline follows Garmin ...
    assert (act["activity_id"], act["match"], act["linked_at"]) == (b, "manual", "2026-11-21T08:12:00")   # ... the link doesn't move


def old_run_read(ae):
    """A run of Oct 1, older than the 28 days a read fetches the detail of, with its detail."""
    old = FakeGarmin.add_free_run("2026-10-01")
    ok(read(ae, **{"from": "2026-09-30"}))
    ok(read(ae, **{"from": "2026-09-30", "details": "backfill"}))
    assert rows(ae)[old]["detail"] == "full"
    FakeGarmin.CALLS.clear()
    return old, A.read_activity(ae.folder_a, old)


def test_an_activity_renamed_on_garmin_keeps_its_detail(ae):
    old, before = old_run_read(ae)
    FakeGarmin.A[old]["row"].update(activityName="Hill day", activityType={"typeKey": "trail_running"})
    r = ok(read(ae, **{"from": "2026-09-30"}))
    assert (r["updated"], r["detail_fetched"], r["without_detail"]) == (1, 0, 0) and FakeGarmin.CALLS["get_activity"] == 0
    row, after = rows(ae)[old], A.read_activity(ae.folder_a, old)
    assert (row["name"], row["type"], row["detail"]) == ("Hill day", "trail_running", "full")
    assert after["summary"] == {**before["summary"], "activityName": "Hill day", "typeKey": "trail_running"}
    assert {k: v for k, v in after.items() if k != "summary"} == {k: v for k, v in before.items() if k != "summary"}
    assert ok(read(ae, **{"from": "2026-09-30"}))["updated"] == 0


def test_an_old_activity_whose_numbers_changed_gets_its_new_detail_in_the_same_read(ae):
    old, _ = old_run_read(ae)
    FakeGarmin.A[old]["row"]["distance"] = 9876.5
    FakeGarmin.A[old]["summary"]["summaryDTO"]["distance"] = 9876.5
    r = ok(read(ae, **{"from": "2026-09-30"}))
    assert (r["updated"], r["detail_fetched"], r["without_detail"]) == (1, 1, 0)
    assert rows(ae)[old]["detail"] == "full" and A.read_activity(ae.folder_a, old)["summary"]["distance"] == 9876.5


def test_a_run_changed_to_another_sport_on_garmin_loses_the_detail_of_a_run(ae):
    old, _ = old_run_read(ae)
    FakeGarmin.A[old]["row"]["activityType"] = {"typeKey": "walking"}
    assert ok(read(ae, **{"from": "2026-09-30"}))["updated"] == 1
    assert rows(ae)[old]["detail"] == "none" and not A.activity_path(ae.folder_a, old).exists()


def test_a_forgotten_file_is_fetched_again_even_when_the_row_is_unchanged(ae):
    a = FakeGarmin.add_free_run("2026-11-21")
    ok(read(ae))
    A.delete_activity(ae.folder_a, a)
    r = ok(read(ae, **{"from": "2026-11-21"}))
    assert r["detail_fetched"] == 1 and A.read_activity(ae.folder_a, a) is not None


# ============================================================================= the 28-day window (D-W292)
def test_a_first_read_from_a_year_back_fetches_detail_for_the_last_28_days_only(ae):
    old = [FakeGarmin.add_free_run(d) for d in ("2026-01-05", "2026-03-10", "2026-10-26")]     # Oct 26: 29 days back
    edge = FakeGarmin.add_free_run("2026-10-27")                          # 28 days back: inside
    recent = [FakeGarmin.add_free_run("2026-11-10"), FakeGarmin.add_structured_run("2026-11-24")]
    ride = FakeGarmin.add_other_activity("2026-02-01")
    r = ok(read(ae, **{"from": "2025-11-24"}))
    assert (r["listed"], r["runs"], r["others"], r["added"]) == (7, 6, 1, 7)    # the whole range is listed
    assert (r["detail_fetched"], r["remaining"], r["without_detail"], r["stopped"]) == (3, 3, 3, None)
    assert calls("get_activity") == {"get_activity": 3}
    assert set(rows(ae)) == set(old) | {edge, ride} | set(recent)
    assert [rows(ae)[i]["detail"] for i in old + [edge] + recent] == ["none"] * 3 + ["full"] * 3
    assert r["last_activities_read"] == "2026-11-24" == ws(ae)["garmin_sync"]["last_activities_read"]
    assert [f for f in cache_files(ae.folder_a) if f.endswith(".gz")] == sorted(
        f"garmin-cache/activities/{i}.json.gz" for i in [edge] + recent)
    assert ok(ae.get("/api/garmin/status"))["activities_without_detail"] == 3
    ok(read(ae))                                                           # a later read leaves them to the backfill
    assert calls("get_activity") == {"get_activity": 3}
    r = ok(read(ae, **{"from": "2025-11-24", "details": "backfill"}))      # the backfill fetches the older ones
    assert (r["detail_fetched"], r["remaining"], r["without_detail"]) == (3, 0, 0)
    assert all(rows(ae)[i]["detail"] == "full" for i in old) and calls("get_activity") == {"get_activity": 6}


def test_a_429_inside_the_window_still_holds_last_read_back(ae):
    FakeGarmin.add_free_run("2026-02-01")
    FakeGarmin.add_free_run("2026-11-10")
    FakeGarmin.add_free_run("2026-11-12")
    FakeGarmin.fail_at("get_activity_details", 2)
    r = ok(read(ae, **{"from": "2026-01-01"}))
    assert r["stopped"] == "rate_limited" and r["detail_fetched"] == 1 and r["remaining"] == 2
    assert r["last_activities_read"] == "2026-11-11"          # the old run (the backfill's) doesn't hold it back; the 12th does


# ============================================================================= backfill
def test_a_backfill_fetches_every_run_left_in_one_run_oldest_first(ae, monkeypatch):
    """*Fetch details from…* fetches all that is left in the range in one run, with the progress line counting
    all of them and the same pause between Garmin calls."""
    ids = [FakeGarmin.add_free_run(f"2026-09-{d:02d}") for d in range(1, 31)]          # 30 runs in September
    recent = FakeGarmin.add_free_run("2026-11-21")
    ok(read(ae))                                                           # the first read: the last 28 days
    assert set(rows(ae)) == {recent} and ws(ae)["garmin_sync"]["last_activities_read"] == "2026-11-24"
    FakeGarmin.CALLS.clear()
    pauses, seen = [0], []
    monkeypatch.setattr(GS, "_pause", lambda: pauses.__setitem__(0, pauses[0] + 1))
    real_say = GS._say
    monkeypatch.setattr(GS, "_say", lambda *a, **k: (seen.append(a), real_say(*a, **k)))
    r = ok(read(ae, **{"from": "2026-09-01", "to": "2026-09-30", "details": "backfill"}))
    assert (r["mode"], r["listed"], r["added"], r["detail_fetched"], r["remaining"]) == ("backfill", 30, 30, 30, 0)
    assert FakeGarmin.CALLS["get_activity"] == 30 and r["stopped"] is None and r["without_detail"] == 0
    assert [rows(ae)[i]["detail"] for i in ids] == ["full"] * 30
    assert pauses[0] == 1 + 30 * 5                                         # the list, then five paced requests a run
    reading = [x for x in seen if x[0].startswith("Reading activities")]
    assert [x[1:] for x in reading] == [(n, 30) for n in range(30)]        # "n of 30" ...
    assert [x[0].split(": ")[1][:10] for x in reading] == [f"2026-09-{d:02d}" for d in range(1, 31)]   # ... oldest first
    assert ws(ae)["garmin_sync"]["last_activities_read"] == "2026-11-24"   # a backfill never moves it
    r = ok(read(ae, **{"from": "2026-09-01", "to": "2026-09-30", "details": "backfill"}))   # the cached ones are skipped
    assert (r["listed"], r["added"], r["detail_fetched"], r["remaining"]) == (30, 0, 0, 0)
    assert FakeGarmin.CALLS["get_activity"] == 30


def test_a_cancelled_backfill_keeps_what_was_fetched_and_the_next_one_carries_on(ae, monkeypatch):
    ids = [FakeGarmin.add_free_run(f"2026-09-{d:02d}") for d in range(1, 31)]
    ok(read(ae))
    n = [0]

    def pause():
        n[0] += 1
        if n[0] == 1 + 5 * 12 + 2:                                          # the 13th run's second request
            assert AR.cancel() == {"cancelling": True}
    monkeypatch.setattr(GS, "_pause", pause)
    r = ok(read(ae, **{"from": "2026-09-01", "details": "backfill"}))
    assert (r["stopped"], r["detail_fetched"], r["remaining"], r["without_detail"]) == ("cancelled", 13, 17, 17)
    assert r["message"].startswith("Cancelled.") and "13 activities" in r["message"]
    assert [rows(ae)[i]["detail"] for i in ids] == ["full"] * 13 + ["none"] * 17
    assert not GS._busy.locked() and AR.cancel() == {"cancelling": False}
    FakeGarmin.CALLS.clear()
    r = ok(read(ae, **{"from": "2026-09-01", "details": "backfill"}))      # the next one fetches only the 17 left
    assert (r["stopped"], r["detail_fetched"], r["remaining"]) == (None, 17, 0)
    assert FakeGarmin.CALLS["get_activity"] == 17 and all(rows(ae)[i]["detail"] == "full" for i in ids)


def test_a_backfill_puts_failed_runs_last_and_a_429_keeps_what_was_fetched(ae, monkeypatch):
    a, b, c = three_runs()
    FakeGarmin.fail_at("get_activity_laps", 1, kind="error")               # the oldest run fails
    ok(read(ae))
    assert rows(ae)[a]["detail"] == "failed"
    last = ws(ae)["garmin_sync"]["last_activities_read"]
    d = FakeGarmin.add_free_run("2026-11-18")
    e = FakeGarmin.add_free_run("2026-11-19")
    order = []
    real = FakeGarmin.get_activity
    monkeypatch.setattr(FakeGarmin, "get_activity", lambda self, i: (order.append(i), real(self, i))[1])
    r = ok(read(ae, **{"from": "2026-11-01", "details": "backfill"}))      # the two never fetched go before the failed one
    assert (r["detail_fetched"], r["remaining"]) == (3, 0) and order == [d, e, a]
    assert (rows(ae)[d]["detail"], rows(ae)[e]["detail"], rows(ae)[a]["detail"]) == ("full", "full", "full")
    f = FakeGarmin.add_free_run("2026-11-10")
    g = FakeGarmin.add_free_run("2026-11-11")
    FakeGarmin.fail_at("get_activity_details", 2)
    r = ok(read(ae, **{"from": "2026-11-01", "details": "backfill"}))
    assert r["stopped"] == "rate_limited" and r["detail_fetched"] == 1 and r["remaining"] == 1
    assert (rows(ae)[f]["detail"], rows(ae)[g]["detail"]) == ("full", "none")
    assert ws(ae)["garmin_sync"]["last_activities_read"] == last           # a backfill never moves it


# ============================================================================= the guards
def test_a_different_garmin_account_writes_nothing(ae, week):
    record_account(ae, "sam_t")
    FakeGarmin.display_name = "jamie_r"
    GS._clients.clear()
    before = tree(ae.folder_a)
    r = read(ae)
    assert r.status_code == 409 and r.json()["detail"]["garmin"] == "account_mismatch"
    assert r.json()["detail"]["recorded"] == "sam_t" and r.json()["detail"]["current"] == "jamie_r"
    assert tree(ae.folder_a) == before and cache_files(ae.folder_a) == []
    assert FakeGarmin.CALLS["get_activities_by_date"] == 0 and not GS._busy.locked()
    FakeGarmin.display_name = "sam_t"                                    # the right account reads
    GS._clients.clear()
    assert ok(read(ae))["detail_fetched"] == 2


def test_the_first_read_records_the_account_as_a_push_does(ae, week):
    FakeGarmin.display_name = "sam_t"
    GS._clients.clear()
    assert "account" not in ws(ae)["garmin_sync"]
    n = len(ok(ae.get("/api/changes"))["changes"])
    ok(read(ae))
    assert ws(ae)["garmin_sync"]["account"] == "sam_t"                    # D-W293: same field and format as a push
    assert ok(ae.get("/api/garmin/status"))["recorded_account"] == "sam_t"
    assert len(ok(ae.get("/api/changes"))["changes"]) == n + 1             # in the read's one system change


def test_a_never_pushed_folder_then_a_read_and_a_push_from_another_account_are_refused(ae, week):
    FakeGarmin.display_name = "sam_t"
    GS._clients.clear()
    ok(read(ae))
    assert ws(ae)["garmin_sync"]["account"] == "sam_t"
    FakeGarmin.display_name = "jamie_r"
    GS._clients.clear()
    ok(ae.post("/api/garmin/login", {"email": "j@example.com", "password": "s3cret-garmin-pw"}))
    before = tree(ae.folder_a)
    reads = FakeGarmin.CALLS["get_activities_by_date"]
    r = read(ae)
    assert r.status_code == 409 and r.json()["detail"]["garmin"] == "account_mismatch"
    assert FakeGarmin.CALLS["get_activities_by_date"] == reads and tree(ae.folder_a) == before
    dr = ae.post("/api/garmin/dry-run", {"action": "push"}).json()
    assert dr["account_mismatch"] == {"recorded": "sam_t", "current": "jamie_r"}
    mutating = ("upload_workout", "update_workout", "delete_workout", "schedule_workout", "unschedule_workout")
    r = ae.post("/api/garmin/push", {"dry_run_id": dr["dry_run_id"]}, headers={"If-Match": ae.etag()})
    assert r.status_code == 409 and r.json()["detail"]["garmin"] == "account_mismatch"
    assert sum(FakeGarmin.CALLS[m] for m in mutating) == 0 and tree(ae.folder_a) == before
    assert not FakeGarmin.W and not FakeGarmin.C


def test_a_recorded_account_is_never_replaced_by_a_read(ae, week):
    record_account(ae, "sam_t")
    FakeGarmin.display_name = "sam_t"
    GS._clients.clear()
    ok(read(ae))
    assert ws(ae)["garmin_sync"]["account"] == "sam_t"


def test_another_garmin_operation_running_answers_busy_and_writes_nothing(ae, week):
    before = tree(ae.folder_a)
    assert GS._busy.acquire(blocking=False)
    try:
        r = read(ae)
        assert r.status_code == 409 and r.json()["detail"]["garmin"] == "busy"
        assert ae.delete("/api/activities/details").status_code == 409
        assert ok(ae.post("/api/activities/read/cancel", None)) == {"cancelling": False}
    finally:
        GS._busy.release()
    assert tree(ae.folder_a) == before and FakeGarmin.CALLS["get_activities_by_date"] == 0


def test_a_password_locked_login_answers_like_every_other_garmin_action(ae, week):
    assert ok(ae.post(f"/api/athletes/{ae.a.id}/password", {"new": "correct horse"}))["password"] is True
    GS._unlocked.clear()
    GS._clients.clear()
    st = ok(ae.get("/api/garmin/status"))
    assert st["login"] == "locked" and st["activities_read_due"] is True        # the prompt is offered, the read asks to unlock
    before = tree(ae.folder_a)
    r = read(ae)
    assert r.status_code == 423 and r.json()["detail"]["garmin"] == "locked"
    assert tree(ae.folder_a) == before and FakeGarmin.CALLS["get_activities_by_date"] == 0
    ok(ae.post("/api/garmin/unlock", {"password": "correct horse"}))
    assert ok(read(ae))["detail_fetched"] == 2


def test_no_saved_login_is_a_401_and_the_prompt_is_not_due(ae, week):
    GL.forget(ae.tokens(ae.a))
    GS._clients.clear()
    st = ok(ae.get("/api/garmin/status"))
    assert st["login"] == "none" and st["activities_read_due"] is False
    r = read(ae)
    assert r.status_code == 401 and r.json()["detail"]["garmin"] == "login_required" and cache_files(ae.folder_a) == []


def test_a_read_only_window_is_refused_before_any_garmin_call(ae, week, make_env):
    other = make_env(imported=False, name="other", host="PC-B", folder=ae.folder_a)        # a second instance on the folder: read-only
    assert other.state.read_only
    other.state.garmin_tokens = ae.state.garmin_tokens
    r = other.post("/api/activities/read", {})
    assert r.status_code == 423 and FakeGarmin.CALLS["get_activities_by_date"] == 0 and cache_files(ae.folder_a) == []


# ============================================================================= Forget activity details
def test_forget_deletes_the_details_and_keeps_the_index_the_links_and_the_headline(ae, week):
    structured, free, ride = week
    ok(read(ae))
    link(ae, "c_q1w2e3", structured)
    before = entry(ae, "c_q1w2e3")["actual"]
    gs = ws(ae)["garmin_sync"]
    r = ok(ae.delete("/api/activities/details"))
    assert r["deleted"] == 2 and r["bytes"] > 1000
    assert cache_files(ae.folder_a) == ["garmin-cache/activities.json"]
    assert {x["id"]: x["detail"] for x in index(ae)["activities"]} == {structured: "none", free: "none", ride: "none"}
    assert rows(ae)[structured]["distance_m"] and rows(ae)[structured]["workout_id"] == 1000000777
    assert entry(ae, "c_q1w2e3")["actual"] == before and ws(ae)["garmin_sync"] == gs
    assert ok(ae.get("/api/garmin/status"))["activities_without_detail"] == 2
    assert ok(ae.delete("/api/activities/details")) == {"deleted": 0, "bytes": 0}
    r = ok(read(ae, **{"from": "2026-11-20"}))                            # reading again brings them back
    assert r["detail_fetched"] == 2 and A.read_activity(ae.folder_a, structured) is not None


def test_forget_with_no_cache_is_a_no_op(ae):
    assert ok(ae.delete("/api/activities/details")) == {"deleted": 0, "bytes": 0} and cache_files(ae.folder_a) == []


# ============================================================================= athletes
def test_the_cache_is_the_athletes_own_and_a_switch_clears_nothing_it_should_not(ae, week):
    ok(read(ae))
    a_files = cache_files(ae.folder_a)
    AR._cancel.set()
    AR._count_cache["x"] = ((0, 0), 7)
    ok(ae.switch(ae.b))
    assert AR._count_cache == {} and not AR._cancel.is_set()               # the in-memory side is forgotten
    st = ok(ae.get("/api/garmin/status"))
    assert st["last_activities_read"] is None and st["activities_without_detail"] == 0 and st["athlete_name"] == "Jamie"
    assert cache_files(ae.folder_b) == [] and cache_files(ae.folder_a) == a_files      # A's files are exactly as left
    assert ok(ae.delete("/api/activities/details")) == {"deleted": 0, "bytes": 0}      # Forget is for the open athlete only
    assert cache_files(ae.folder_a) == a_files
    ok(ae.switch(ae.a))
    st = ok(ae.get("/api/garmin/status"))
    assert st["last_activities_read"] == "2026-11-24" and A.read_index(ae.folder_a)["activities"]


def test_a_switch_landing_inside_a_read_writes_nothing_into_the_other_athletes_plan(ae, monkeypatch):
    """Fix pack 2 R2: the route took A's workspace, folder and login; a switch to B just before the Garmin lock used to
    let the save land in B's plan (A's run auto-linked into B's session, B's last read day set). Now it is a 409."""
    FakeGarmin.add_structured_run("2026-11-23", workout_id=1000000002)
    a_before, b_before = ws(ae), {}
    real = AR._Operation.__enter__

    def enter(self):
        monkeypatch.setattr(AR._Operation, "__enter__", real)
        ae.state.switch(ae.b.id, ae.state.store.etag)              # B opens between the handler's reads and the lock
        b_before["bytes"] = (ae.folder_b / "workspace.json").read_bytes()      # as B's open (its freeze pass) left it
        return real(self)
    monkeypatch.setattr(AR._Operation, "__enter__", enter)
    r = read(ae)
    assert r.status_code == 409 and r.json()["detail"]["athlete"] == "switched", r.text
    assert ae.state.athlete.id == ae.b.id
    assert (ae.folder_b / "workspace.json").read_bytes() == b_before["bytes"] and cache_files(ae.folder_b) == []
    a_after = ws(ae)
    assert a_after["calendar"] == a_before["calendar"] and a_after["garmin_sync"] == a_before["garmin_sync"]


def test_the_status_says_a_read_is_due_again_the_next_day(ae, week):
    ok(read(ae))
    ae.clock.set(2026, 11, 25)
    st = ok(ae.get("/api/garmin/status"))
    assert st["activities_read_due"] is True and st["activities_read_from"] == "2026-11-21"


# ============================================================================= privacy through the real read path
def coordinates_of(aid):
    a = FakeGarmin.A[aid]
    found = set()

    def walk(v):
        if isinstance(v, dict):
            for k, x in v.items():
                if k in COORD_KEYS and isinstance(x, (int, float)):
                    found.add(json.dumps(x))
                else:
                    walk(x)
        elif isinstance(v, list):
            for x in v:
                walk(x)
    walk([a["row"], a["summary"], a["laps"], a["weather"]])
    for k in ("directLatitude", "directLongitude"):
        found |= {json.dumps(x) for x in a["series"].get(k, [])}
    return found


def test_no_coordinate_station_or_identity_word_reaches_any_file_of_the_data_folder(ae, week):
    coords = set()
    for aid in week:
        coords |= coordinates_of(aid)
    assert len(coords) > 1000
    link(ae, "c_q1w2e3", week[0])
    ok(read(ae))
    assert len(cache_files(ae.folder_a)) == 3
    texts = {}
    for p in ae.folder_a.rglob("*"):
        if p.is_file() and not p.name.endswith(".lock"):
            data = p.read_bytes()
            texts[str(p.relative_to(ae.folder_a))] = (gzip.decompress(data) if p.suffix == ".gz" else data).decode("utf-8", "replace")
    assert any(k.endswith(".json.gz") for k in texts) and "workspace.json" in texts
    for name, text in texts.items():
        for c in coords:
            assert c not in text, f"coordinate {c} in {name}"
        for secret in fakes.RICH_SECRETS + ("3344556677", "Ville", "Fictive", "Inventée", "Station"):
            assert secret not in text, f"{secret!r} in {name}"
        for word in ("atitude", "ongitude", "weatherStation", "ownerId", "userInfo", "activityUUID", "http"):
            if name.startswith("garmin-cache"):
                assert word not in text, f"{word!r} in {name}"
    # nothing is asked that would bring a track
    assert calls(*NOT_FETCHED) == {n: 0 for n in NOT_FETCHED}
    assert all(kw.get("maxpoly") == 0 for m, kw in FakeGarmin.ACTIVITY_CALLS if m == "get_activity_details")
    rec = A.read_activity(ae.folder_a, week[0])
    assert rec["series"]["t"] and rec["weather"]["temp_c"] == 3.9 and index(ae)["privacy_level"] == "none"
