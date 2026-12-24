"""QoL-18 B4 (docs/planned-vs-done.md#matching, #the-record, D-W262, D-W266, D-W268, D-W270): the API of planned vs
done, against the fake Garmin account only (no login, no network, throw-away data folders).

Covered: the answer shape and the 404 / 409 / 422 cases of ``GET /api/activities``, ``/{id}``, ``/{id}/series``
(``channels``, ``every``, unknown and absent channels), ``GET /api/planned-vs-done`` (``steps``) and
``GET /api/calendar/{id}/planned-vs-done``; ``PUT`` / ``DELETE /api/calendar/{id}/actual`` (manual link, "not done",
unlink; one undo each, coming back exactly; the session that held the activity loses it; on a frozen session; the unlinked
activity never re-linked by the next read); ``POST /api/activities/{id}/fetch`` (five requests, the same guards as a read);
the additions to ``GET /api/calendar?resolved=true`` and ``GET /api/weeks``; no Garmin call from any GET; and the privacy
test: no answer of any route holds a coordinate, the weather station or Garmin's place.

The fixture's calendar (tests/fixtures/workspace_wpd.json): ``c_3k9x2m`` Nov 1, 10 km, frozen, linked to an activity the fake
doesn't have; ``c_7f3a9c01`` Nov 23, 11 km, pushed as Garmin workout 1000000002; ``c_q1w2e3`` Nov 25, 8 km; today is Nov 24.
"""
import copy
import json

import pytest

pytest.importorskip("fastapi")
pytest.importorskip("httpx")
pytest.importorskip("cryptography")
pytest.importorskip("keyring")

import fakes  # noqa: E402
from athlete_env import tree  # noqa: E402
from test_qol18_read import (ae, cache_files, coordinates_of, entry, index, ok, read, record_account, rows,  # noqa: E402,F401
                             system_patch, ws)

from alex import activities as A  # noqa: E402
from alex import garmin_sync as GS  # noqa: E402
from alex import model as M  # noqa: E402
from alex.store import Patch  # noqa: E402

FakeGarmin = fakes.FakeGarmin
NEXT = "c_7f3a9c01"


@pytest.fixture
def scene(ae):
    """A structured run on Nov 23 (linked automatically to the pushed session ``c_7f3a9c01``), a free run on Nov 21 (an
    extra) and a ride on Nov 22 (other), all read."""
    s = (FakeGarmin.add_structured_run("2026-11-23", workout_id=1000000002), FakeGarmin.add_free_run("2026-11-21"),
         FakeGarmin.add_other_activity("2026-11-22"))
    r = ok(read(ae))
    assert r["linked"] == 1 and entry(ae, NEXT)["actual"]["match"] == "auto"
    return s


def garmin_calls():
    """Everything the fake Garmin was asked since the reset: the counters and the detail calls."""
    return dict(FakeGarmin.CALLS), list(FakeGarmin.ACTIVITY_CALLS)


def etag(ae):
    return ae.etag()


def lines(ae):
    """The part of the workspace a link can change, as it is saved."""
    d = ws(ae)
    return {"calendar": d["calendar"], "garmin_sync": d["garmin_sync"]}


def err(r, code):
    assert r.status_code == code, r.text
    body = r.json()
    assert body["error"] and isinstance(body["issues"], list)
    return body


# ============================================================================= GET /api/activities
def test_the_activity_list_has_the_index_rows_with_their_session_and_status(ae, scene):
    structured, free, ride = scene
    before = garmin_calls()
    got = ok(ae.get("/api/activities"))
    assert [r["id"] for r in got] == [free, ride, structured]                            # oldest first
    by = {r["id"]: r for r in got}
    assert (by[structured]["entry"], by[structured]["status"], by[structured]["detail"]) == (NEXT, "linked", "full")
    assert (by[free]["entry"], by[free]["status"]) == (None, "extra")
    assert (by[ride]["entry"], by[ride]["status"], by[ride]["detail"], by[ride]["type"]) == (None, "other", "none", "cycling")
    assert set(by[free]) == {"id", "name", "type", "start_local", "distance_m", "duration_s", "moving_s", "avg_hr",
                             "max_hr", "elev_gain_m", "detail", "workout_id", "entry", "status"}
    assert by[structured]["workout_id"] == 1000000002 and by[structured]["start_local"].startswith("2026-11-23")
    assert garmin_calls() == before                                                       # no Garmin call


def test_the_activity_list_is_cut_by_day_and_checked(ae, scene):
    structured, free, ride = scene
    assert [r["id"] for r in ok(ae.get("/api/activities?from=2026-11-22"))] == [ride, structured]
    assert [r["id"] for r in ok(ae.get("/api/activities?to=2026-11-22"))] == [free, ride]
    assert [r["id"] for r in ok(ae.get("/api/activities?from=2026-11-22&to=2026-11-22"))] == [ride]
    assert ok(ae.get("/api/activities?from=2026-12-01")) == []
    for q in ("from=soon", "to=2026-13-01", "from=2026-11-23&to=2026-11-22"):
        err(ae.get(f"/api/activities?{q}"), 422)


def test_the_activity_list_is_empty_before_any_read(ae):
    assert ok(ae.get("/api/activities")) == []


# ============================================================================= GET /api/activities/{id}
def test_one_activity_is_the_cached_record_without_its_series(ae, scene):
    structured, free, ride = scene
    before = garmin_calls()
    a = ok(ae.get(f"/api/activities/{structured}"))
    assert (a["kind"], a["schema"], a["id"]) == ("garmin-activity", 1, structured)
    assert a["row"]["entry"] == NEXT and a["row"]["status"] == "linked" and a["fetched_at"] == "2026-11-24T09:30:00"
    assert a["summary"]["distance"] and a["summary"]["typeKey"] == "running" and "latitude" not in json.dumps(a).lower()
    assert len(a["laps"]) == 8 and a["laps"][0]["wktStepIndex"] == 0 and len(a["hr_zones"]) == 5
    assert a["weather"]["temp_c"] == 3.9 and a["weather"]["condition"] == "cloudy" and a["weather"]["wind_kph"] == 14.5
    s = a["series"]                                                                       # a link, never the samples
    assert set(s) == {"available", "samples", "interval_s", "href"} and s["href"] == f"/api/activities/{structured}/series"
    assert s["samples"] > 1000 and s["interval_s"] == 1 and "t" in s["available"] and "hr" in s["available"]
    assert a["garmin_sizes"]
    assert garmin_calls() == before


def test_an_unknown_activity_or_one_without_detail_is_a_404(ae, scene):
    structured, free, ride = scene
    for url in (f"/api/activities/{ride}", f"/api/activities/{ride}/series"):
        b = err(ae.get(url), 404)
        assert b["detail"]["activity"] == "no_detail" and f"/api/activities/{ride}/fetch" in b["error"]
    for url in ("/api/activities/999", "/api/activities/999/series"):
        err(ae.get(url), 404)
    err(ae.get("/api/activities/abc"), 422)
    ok(ae.delete("/api/activities/details"))                                              # Forget: the rows stay, the files go
    assert err(ae.get(f"/api/activities/{structured}"), 404)["detail"]["detail"] == "none"
    assert len(ok(ae.get("/api/activities"))) == 3


# ============================================================================= GET /api/activities/{id}/record
def test_an_extra_activity_has_a_record_like_a_sessions_done_section_without_a_plan(ae, scene):
    """Fix pack 1 (fix 12): the popup of a run no session took shows the Done section's blocks."""
    structured, free, ride = scene
    before = garmin_calls()
    r = ok(ae.get(f"/api/activities/{free}/record"))
    assert r["kind"] == "activity-record" and r["status"] == "extra" and r["planned"] is None and r["differences"] is None
    d = r["done"]
    assert d["activity_id"] == free and d["detail"] == "full" and d["distance_m"] and d["duration_s"] and d["avg_s_per_km"]
    assert d["weather"]["temp_c"] is not None and d["name"]
    assert r["steps"] == [] and r["alignment"] == "laps_only" and [x["i"] for x in r["laps"]] == [0, 1]
    assert r["laps"][0]["distance_m"] == 2100 and r["series"]["href"] == f"/api/activities/{free}/series"
    assert "latitude" not in json.dumps(r).lower()
    assert ok(ae.get(f"/api/activities/{structured}/record"))["status"] == "linked"
    assert garmin_calls() == before                                                       # never a Garmin call
    err(ae.get("/api/activities/999/record"), 404)
    # an activity without its detail (Forgot, or older than 28 days): the headline from the index row, a hint to fetch it
    ok(ae.delete("/api/activities/details"))
    r = ok(ae.get(f"/api/activities/{free}/record"))
    assert r["done"]["detail"] == "none" and r["done"]["distance_m"] and r["laps"] == [] and r["alignment"] == "none"
    assert r["series"] is None and r["done"]["weather"] is None


# ============================================================================= GET /api/activities/{id}/series
def test_the_series_is_columns_with_every_channel_by_default(ae, scene):
    structured = scene[0]
    full = A.read_activity(ae.folder_a, structured)["series"]
    s = ok(ae.get(f"/api/activities/{structured}/series"))
    assert (s["activity_id"], s["every"], s["absent"]) == (structured, None, [])
    assert s["samples"] == len(full["t"]) and s["interval_s"] == 1
    assert list(s["columns"]) == [k for k in A.SERIES_KEYS if k in full] and s["channels"] == list(s["columns"])[1:]
    assert s["columns"]["t"] == full["t"] and s["columns"]["hr"] == full["hr"]
    assert len({len(v) for v in s["columns"].values()}) == 1


def test_the_series_channels_every_and_the_unknown_and_absent_ones(ae, scene):
    structured, free, _ride = scene
    s = ok(ae.get(f"/api/activities/{structured}/series?channels=hr,speed"))
    assert list(s["columns"]) == ["t", "hr", "speed"] and s["channels"] == ["hr", "speed"] and s["absent"] == []
    # averaged over windows of 5 s: one row a window, t = the window's start, the mean of the window; distance = its last
    full = A.read_activity(ae.folder_a, structured)["series"]
    s5 = ok(ae.get(f"/api/activities/{structured}/series?channels=hr,dist_m&every=5"))
    n = len(full["t"])
    assert s5["every"] == 5 and s5["samples"] == (n + 4) // 5 == len(s5["columns"]["t"])
    assert s5["columns"]["t"][:3] == [0, 5, 10] and s5["interval_s"] == 5
    assert s5["columns"]["hr"][0] == round(sum(full["hr"][0:5]) / 5) and isinstance(s5["columns"]["hr"][0], int)   # hr: whole bpm
    assert s5["columns"]["dist_m"][0] == full["dist_m"][4]
    # a channel this activity didn't record (a free run has no power) is left out and named; an unknown one is a 422
    s0 = ok(ae.get(f"/api/activities/{free}/series?channels=hr,power"))
    assert list(s0["columns"]) == ["t", "hr"] and s0["absent"] == ["power"]
    b = err(ae.get(f"/api/activities/{structured}/series?channels=hr,bogus"), 422)
    assert "bogus" in b["error"] and "speed" in b["error"]
    for q in ("channels=", "every=0", "every=0.1", "every=-5", "every=999999", "every=fast"):
        err(ae.get(f"/api/activities/{structured}/series?{q}"), 422)


# ============================================================================= the record
def test_the_record_of_one_session(ae, scene):
    structured, free, _ride = scene
    before = garmin_calls()
    r = ok(ae.get(f"/api/calendar/{NEXT}/planned-vs-done"))
    assert (r["kind"], r["schema"]) == ("planned-vs-done", 1)
    assert r["session"]["id"] == NEXT and r["session"]["match"] == "auto" and r["session"]["status"] == "short"
    assert r["planned"]["source"] == "pushed" and r["planned"]["steps"] and r["done"]["activity_id"] == structured
    assert r["alignment"] == "steps" and r["steps"] and r["series"]["href"] == f"/api/activities/{structured}/series"
    assert r["done"]["weather"]["temp_c"] == 3.9 and r["done"]["location"] == {"level": "none"}
    assert garmin_calls() == before
    # a session with no link: the plan alone
    o = ok(ae.get("/api/calendar/c_q1w2e3/planned-vs-done"))
    assert o["done"] is None and o["steps"] == [] and o["alignment"] == "none" and o["series"] is None
    assert o["session"]["status"] is None and o["planned"]["source"] == "current"
    err(ae.get("/api/calendar/nope/planned-vs-done"), 404)


def test_the_record_of_a_week_leaves_the_steps_out_unless_asked(ae, scene):
    structured, free, ride = scene
    before = garmin_calls()
    w = ok(ae.get("/api/planned-vs-done?from=2026-11-16&to=2026-11-29"))
    assert set(w) == {"records", "weeks", "extras"} and [r["session"]["id"] for r in w["records"]] == [NEXT, "c_q1w2e3"]
    for rec in w["records"]:
        assert "steps" not in rec and "laps" not in rec and "steps" not in rec["planned"]
    assert [x["week_start"] for x in w["weeks"]] == ["2026-11-16", "2026-11-23"]
    wk0, wk1 = w["weeks"]
    assert wk0["extras"] == 1 and wk0["extra_km"] == pytest.approx(4.1, abs=0.1) and wk0["planned_km"] == 0
    assert wk1["planned_km"] == 19 and wk1["done_sessions"] == 1 and wk1["short"] == 1 and wk1["sessions"] == 2
    assert [x["id"] for x in w["extras"]] == [free]                                       # the ride is "other", not an extra
    assert garmin_calls() == before
    full = ok(ae.get("/api/planned-vs-done?from=2026-11-23&to=2026-11-23&steps=true"))
    assert full["records"][0]["steps"] and full["records"][0]["planned"]["steps"] and full["records"][0]["alignment"] == "steps"
    for q in ("", "from=2026-11-16", "to=2026-11-16", "from=2026-11-23&to=2026-11-16", "from=x&to=2026-11-16"):
        err(ae.get(f"/api/planned-vs-done?{q}"), 422)


# ============================================================================= PUT / DELETE /api/calendar/{id}/actual
def test_a_manual_link_is_one_undo_that_brings_everything_back(ae, scene):
    structured, free, _ride = scene
    before = lines(ae)
    calls0 = garmin_calls()
    r = ae.put(f"/api/calendar/{NEXT}/actual", {"activity_id": free})                    # the free run of Nov 21: 2 days off
    e = ok(r)
    assert e["id"] == NEXT and r.headers["ETag"] and r.headers["X-Change-Id"]
    a = e["actual"]
    assert (a["activity_id"], a["match"], a["shift_days"], a["type"]) == (free, "manual", -2, "running")
    assert a["linked_at"] == "2026-11-24T09:30:00" and a["distance_km"] and a["start_time"].startswith("2026-11-21")
    assert {**entry(ae, NEXT)["actual"], "sets": None, "reps": None} == a and entry(ae, NEXT)["garmin"] == next(
        x for x in before["calendar"] if x["id"] == NEXT)["garmin"]
    assert ok(ae.get("/api/activities"))[0]["entry"] == NEXT                              # the structured run is an extra now
    assert {r["id"]: r["status"] for r in ok(ae.get("/api/activities"))}[structured] == "extra"
    log = ok(ae.get("/api/changes"))
    assert log["can_undo"] and log["changes"][-1]["label"].startswith("Link activity")
    ok(ae.post("/api/undo"))
    assert lines(ae) == before                                                            # exactly as it was
    assert ok(ae.post("/api/redo")) and {**entry(ae, NEXT)["actual"], "sets": None, "reps": None} == a
    ok(ae.post("/api/undo"))
    assert lines(ae) == before and garmin_calls() == calls0


def test_a_manual_link_takes_the_activity_from_the_session_that_held_it(ae, scene):
    structured = scene[0]
    before = lines(ae)
    e = ok(ae.put("/api/calendar/c_q1w2e3/actual", {"activity_id": structured}))          # Nov 25 session, run of Nov 23
    assert e["actual"]["match"] == "manual" and e["actual"]["shift_days"] == -2
    assert entry(ae, NEXT)["actual"] is None                                              # its old session lost it (saved as null)
    ok(ae.post("/api/undo"))                                                              # one Ctrl+Z puts both back
    assert lines(ae) == before and entry(ae, NEXT)["actual"]["activity_id"] == structured


def test_not_done_is_a_manual_decision_that_auto_matching_respects(ae, scene):
    before = lines(ae)
    e = ok(ae.put("/api/calendar/c_q1w2e3/actual", {"match": "none"}))
    assert {k: v for k, v in e["actual"].items() if v is not None} == {
        "activity_id": 0, "match": "none", "linked_at": "2026-11-24T09:30:00"}
    assert entry(ae, "c_q1w2e3")["actual"] == {"activity_id": 0, "match": "none", "linked_at": "2026-11-24T09:30:00"}
    cal = {x["id"]: x for x in ok(ae.get("/api/calendar?resolved=true"))}
    assert cal["c_q1w2e3"]["actual_status"] == "missed"
    ok(ae.post("/api/undo"))
    assert lines(ae) == before
    ok(ae.put("/api/calendar/c_q1w2e3/actual", {"match": "none"}))
    ok(ae.delete("/api/calendar/c_q1w2e3/actual"))                                        # clearing it reopens the session
    assert entry(ae, "c_q1w2e3").get("actual") is None
    assert ws(ae)["garmin_sync"].get("activities_unlinked") is None


def test_not_done_on_a_linked_session_keeps_its_run_from_the_next_read(ae, scene):
    """Fix pack 2 R5: "Not done" on a linked session puts its run in ``activities_unlinked`` (as Unlink and Change… do), so
    the next read can't link that run to the session of the day after (rule 3); one Ctrl+Z puts both parts back, and the
    undo touches only the link fields (the last read day a read wrote since stays)."""
    structured = scene[0]
    km = rows(ae)[structured]["distance_m"] / 1000
    day_before = dict(M.to_dict(next(e for e in ae.state.store.workspace().calendar if e.id == "c_q1w2e3")),
                      id="c_nov24aa", date="2026-11-24", km=round(km, 1))
    system_patch(ae, "test session", Patch(("calendar", "c_nov24aa"), None, day_before))
    before = lines(ae)
    ok(ae.put(f"/api/calendar/{NEXT}/actual", {"match": "none"}))
    assert entry(ae, NEXT)["actual"]["match"] == "none"
    assert ws(ae)["garmin_sync"]["activities_unlinked"] == [structured]
    ae.clock.set(2026, 11, 25)
    r = ok(read(ae, **{"from": "2026-11-20"}))
    assert r["linked"] == 0 and entry(ae, "c_nov24aa").get("actual") is None                # the user's call stands
    assert {x["id"]: x["status"] for x in ok(ae.get("/api/activities"))}[structured] == "extra"
    last = ws(ae)["garmin_sync"]["last_activities_read"]
    assert last == "2026-11-25"
    ok(ae.post("/api/undo"))                                                              # one Ctrl+Z: the link and the list
    assert entry(ae, NEXT) == next(x for x in before["calendar"] if x["id"] == NEXT)
    assert ws(ae)["garmin_sync"].get("activities_unlinked") is None
    assert ws(ae)["garmin_sync"]["last_activities_read"] == last                          # the read's day is not undone
    ok(ae.post("/api/redo"))
    assert ws(ae)["garmin_sync"]["activities_unlinked"] == [structured] and ws(ae)["garmin_sync"]["last_activities_read"] == last


def test_moving_a_linked_session_counts_its_shift_again_and_drops_a_link_beyond_3_days(ae, scene):
    """Fix pack 2 m13: a move keeps the link with ``shift_days`` counted from the run's own day; more than 3 days away (the
    manual-link limit) the link is dropped: the session is open, the run an extra. The bulk move, a PUT and their undo."""
    structured = scene[0]                                                                  # the run of Nov 23
    ok(ae.put("/api/calendar/c_q1w2e3/actual", {"activity_id": structured}))              # Nov 25: two days late
    assert entry(ae, "c_q1w2e3")["actual"]["shift_days"] == -2
    linked = entry(ae, "c_q1w2e3")["actual"]

    def move(days):
        return ok(ae.post("/api/calendar/bulk", {"label": "move", "ops": [{"op": "move", "id": "c_q1w2e3", "move_days": days}]}))
    move(1)                                                                                # Nov 26: three days
    assert entry(ae, "c_q1w2e3")["actual"] == dict(linked, shift_days=-3)
    move(-2)                                                                               # Nov 24: the day after the run
    assert entry(ae, "c_q1w2e3")["actual"] == dict(linked, shift_days=-1)
    cur = ok(ae.get("/api/calendar/c_q1w2e3"))
    r = ae.put("/api/calendar/c_q1w2e3", dict(cur, date="2026-11-30"), headers={"If-Match": ae.etag()})   # a week on
    assert r.status_code == 200, r.text
    assert entry(ae, "c_q1w2e3").get("actual") is None
    assert {x["id"]: (x["status"], x["entry"]) for x in ok(ae.get("/api/activities"))}[structured] == ("extra", None)
    ok(ae.post("/api/undo"))                                                               # one Ctrl+Z: back, linked
    assert entry(ae, "c_q1w2e3")["date"] == "2026-11-24" and entry(ae, "c_q1w2e3")["actual"] == dict(linked, shift_days=-1)
    move(3)                                                                                # bulk, Nov 27: four days
    assert entry(ae, "c_q1w2e3").get("actual") is None
    ok(ae.post("/api/undo"))
    assert entry(ae, "c_q1w2e3")["actual"]["shift_days"] == -1
    # "not done" moves as it is
    ok(ae.put("/api/calendar/c_q1w2e3/actual", {"match": "none"}))
    move(4)
    assert entry(ae, "c_q1w2e3")["actual"]["match"] == "none"


def test_unlink_makes_an_extra_that_the_next_read_never_links_again(ae, scene):
    structured = scene[0]
    before = lines(ae)
    e = ok(ae.delete(f"/api/calendar/{NEXT}/actual"))
    assert e.get("actual") is None and ws(ae)["garmin_sync"]["activities_unlinked"] == [structured]
    assert {r["id"]: (r["status"], r["entry"]) for r in ok(ae.get("/api/activities"))}[structured] == ("extra", None)
    r = ok(read(ae, **{"from": "2026-11-20"}))                                            # the next read: not re-linked
    assert r["linked"] == 0 and entry(ae, NEXT).get("actual") is None
    ok(ae.post("/api/undo"))                                                              # one Ctrl+Z: link and list back
    assert lines(ae) == before and entry(ae, NEXT)["actual"]["activity_id"] == structured
    # a manual link of an unlinked activity takes it off the list; its undo puts it back
    ok(ae.delete(f"/api/calendar/{NEXT}/actual"))
    ok(ae.put(f"/api/calendar/{NEXT}/actual", {"activity_id": structured}))
    assert ws(ae)["garmin_sync"].get("activities_unlinked") is None
    ok(ae.post("/api/undo"))
    assert ws(ae)["garmin_sync"]["activities_unlinked"] == [structured]


def test_a_delete_with_nothing_linked_changes_nothing(ae, scene):
    before, n = lines(ae), len(ok(ae.get("/api/changes"))["changes"])
    r = ae.delete("/api/calendar/c_q1w2e3/actual")
    assert ok(r)["id"] == "c_q1w2e3" and lines(ae) == before
    assert len(ok(ae.get("/api/changes"))["changes"]) == n


def test_a_frozen_session_can_be_linked_unlinked_and_marked_not_done(ae):
    run = FakeGarmin.add_free_run("2026-11-01", start="06:30:00")
    ok(read(ae, **{"from": "2026-10-30"}))
    frozen = entry(ae, "c_3k9x2m")
    assert frozen["frozen"] is True and frozen["frozen_snapshot"]
    before = {k: v for k, v in frozen.items() if k != "actual"}
    e = ok(ae.put("/api/calendar/c_3k9x2m/actual", {"activity_id": run}))
    assert e["actual"]["activity_id"] == run and e["actual"]["match"] == "manual" and e["frozen"] is True
    assert {k: v for k, v in entry(ae, "c_3k9x2m").items() if k != "actual"} == before    # nothing else changed
    ok(ae.put("/api/calendar/c_3k9x2m/actual", {"match": "none"}))
    assert entry(ae, "c_3k9x2m")["actual"]["match"] == "none"
    ok(ae.put("/api/calendar/c_3k9x2m/actual", {"activity_id": run}))
    ok(ae.delete("/api/calendar/c_3k9x2m/actual"))
    # the fixture's own activity joined the list when the first link replaced it; the run when it was unlinked
    assert entry(ae, "c_3k9x2m").get("actual") is None and ws(ae)["garmin_sync"]["activities_unlinked"] == [3000000001, run]
    for _ in range(4):
        ok(ae.post("/api/undo"))
    assert {k: v for k, v in entry(ae, "c_3k9x2m").items() if k != "actual"} == before
    assert entry(ae, "c_3k9x2m")["actual"]["activity_id"] == 3000000001                  # exactly as the fixture had it
    assert ok(ae.put("/api/calendar/c_3k9x2m", {**frozen, "actual": {"activity_id": 1}}))["actual"]["activity_id"] == 3000000001


def test_the_link_errors(ae, scene):
    structured, free, ride = scene
    before = lines(ae)
    err(ae.put("/api/calendar/nope/actual", {"activity_id": free}), 404)
    err(ae.delete("/api/calendar/nope/actual"), 404)
    err(ae.put(f"/api/calendar/{NEXT}/actual", {"activity_id": 999}), 404)                # not in the index
    assert "run" in err(ae.put(f"/api/calendar/{NEXT}/actual", {"activity_id": ride}), 422)["error"]   # a ride: other
    old = FakeGarmin.add_free_run("2026-11-10")                                           # 13 days from Nov 23
    ok(read(ae, **{"from": "2026-11-09"}))
    assert "days" in err(ae.put(f"/api/calendar/{NEXT}/actual", {"activity_id": old}), 422)["error"]
    assert lines(ae) == before


def test_the_link_body_is_checked(ae, scene):
    structured, free, _ride = scene
    for body in ({}, {"activity_id": 0}, {"match": "none", "activity_id": free}, {"match": "auto", "activity_id": free},
                 {"activity_id": -1}, {"activity_id": "x"}, {"activity_id": free, "extra": 1}):
        err(ae.put(f"/api/calendar/{NEXT}/actual", body), 422)
    assert ok(ae.put(f"/api/calendar/{NEXT}/actual", {"activity_id": free, "match": "manual"}))["actual"]["match"] == "manual"


def test_a_stale_if_match_is_refused_and_nothing_is_written(ae, scene):
    structured, free, _ride = scene
    tag = etag(ae)
    ok(ae.put("/api/calendar/c_q1w2e3/actual", {"match": "none"}, headers={"If-Match": tag}))     # a fresh one works
    before = lines(ae)
    for call in (lambda: ae.put(f"/api/calendar/{NEXT}/actual", {"activity_id": free}, headers={"If-Match": tag}),
                 lambda: ae.delete(f"/api/calendar/{NEXT}/actual", headers={"If-Match": tag})):
        err(call(), 409)                                    # this app answers a stale If-Match 409 (Store.apply_change)
    assert lines(ae) == before
    ok(ae.delete(f"/api/calendar/{NEXT}/actual", headers={"If-Match": etag(ae)}))


# ============================================================================= POST /api/activities/{id}/fetch
def old_run(ae, day="2026-10-20"):
    """A run before the 28-day window: listed by a read, but its full activity waits for a fetch / backfill (D-W292)."""
    run = FakeGarmin.add_free_run(day)
    ok(read(ae, **{"from": "2026-10-15"}))
    assert rows(ae)[run]["detail"] == "none"
    return run


def test_fetch_gets_one_runs_detail_in_five_requests(ae, scene):
    run = old_run(ae)
    folder_before = lines(ae)
    n, tag = len(ok(ae.get("/api/changes"))["changes"]), etag(ae)
    start = {m: FakeGarmin.CALLS[m] for m in FakeGarmin.CALLS}
    r = ok(ae.post(f"/api/activities/{run}/fetch"))
    assert (r["id"], r["detail"], r["requests"], r["fetched_at"]) == (run, "full", 5, "2026-11-24T09:30:00")
    assert r["samples"] > 1000 and r["without_detail"] == 0
    used = {m: FakeGarmin.CALLS[m] - start.get(m, 0) for m in FakeGarmin.CALLS if FakeGarmin.CALLS[m] - start.get(m, 0)}
    assert used == {"get_activity": 1, "get_activity_laps": 1, "get_activity_details": 1, "get_activity_weather": 1,
                    "get_activity_hr_in_timezones": 1}
    assert [kw for m, kw in FakeGarmin.ACTIVITY_CALLS if m == "get_activity_details"][-1] == {"maxchart": 10000, "maxpoly": 0}
    assert rows(ae)[run]["detail"] == "full" and A.read_activity(ae.folder_a, run)["series"]["t"]
    assert ok(ae.get(f"/api/activities/{run}"))["row"]["detail"] == "full"
    # the cache only: no workspace write, no change, the same etag
    assert lines(ae) == folder_before and etag(ae) == tag and len(ok(ae.get("/api/changes"))["changes"]) == n
    assert GS.progress()["active"] is False and not GS._busy.locked()
    again = ok(ae.post(f"/api/activities/{run}/fetch"))                                   # a second fetch refreshes it
    assert again["detail"] == "full"


def test_fetch_errors_and_guards(ae, scene):
    structured, free, ride = scene
    run = old_run(ae)
    err(ae.post("/api/activities/999/fetch"), 404)
    err(ae.post("/api/activities/abc/fetch"), 422)
    err(ae.post(f"/api/activities/{ride}/fetch"), 422)                                    # not a run: summary only
    assert FakeGarmin.CALLS["get_activity"] == 2                                          # only the scene's two runs
    # busy: another Garmin operation holds the lock
    assert GS._busy.acquire(blocking=False)
    try:
        assert err(ae.post(f"/api/activities/{run}/fetch"), 409)["detail"]["garmin"] == "busy"
    finally:
        GS._busy.release()
    # a 429 on the third request: an error, nothing kept, the lock freed
    FakeGarmin.fail_at("get_activity_details", 1)
    assert err(ae.post(f"/api/activities/{run}/fetch"), 429)["detail"]["garmin"] == "rate_limited"
    assert rows(ae)[run]["detail"] == "none" and not A.activity_path(ae.folder_a, run).exists() and not GS._busy.locked()
    # another account than the one the plan was sent to
    record_account(ae, "sam_t")
    FakeGarmin.display_name = "jamie_r"
    GS._clients.clear()
    calls0 = FakeGarmin.CALLS["get_activity"]
    assert err(ae.post(f"/api/activities/{run}/fetch"), 409)["detail"]["garmin"] == "account_mismatch"
    assert FakeGarmin.CALLS["get_activity"] == calls0 and rows(ae)[run]["detail"] == "none"
    FakeGarmin.display_name = "sam_t"
    GS._clients.clear()
    assert ok(ae.post(f"/api/activities/{run}/fetch"))["detail"] == "full"


def test_fetch_with_a_password_locked_login_is_a_423_that_writes_nothing(ae, scene):
    run = old_run(ae)
    assert ok(ae.post(f"/api/athletes/{ae.a.id}/password", {"new": "correct horse"}))["password"] is True
    GS._unlocked.clear()
    GS._clients.clear()
    before, calls0 = tree(ae.folder_a), FakeGarmin.CALLS["get_activity"]
    assert err(ae.post(f"/api/activities/{run}/fetch"), 423)["detail"]["garmin"] == "locked"
    assert tree(ae.folder_a) == before and FakeGarmin.CALLS["get_activity"] == calls0 and not GS._busy.locked()
    ok(ae.post("/api/garmin/unlock", {"password": "correct horse"}))
    assert ok(ae.post(f"/api/activities/{run}/fetch"))["detail"] == "full"


# ============================================================================= additions to existing answers
def test_the_calendar_says_how_each_session_went(ae, scene):
    cal = {x["id"]: x for x in ok(ae.get("/api/calendar?resolved=true"))}
    assert cal[NEXT]["actual_status"] == "short" and cal["c_q1w2e3"]["actual_status"] is None   # tomorrow: nothing yet
    assert cal["c_3k9x2m"]["actual_status"] in ("done", "short", "long")                         # linked by the fixture
    assert all("actual_status" in x for x in cal.values()) and all("name" in x for x in cal.values())
    assert "actual_status" not in ok(ae.get("/api/calendar"))[0]                                 # only when resolved
    ok(ae.put(f"/api/calendar/{NEXT}/actual", {"match": "none"}))
    assert {x["id"]: x["actual_status"] for x in ok(ae.get("/api/calendar?resolved=true"))}[NEXT] == "missed"
    ok(ae.delete(f"/api/calendar/{NEXT}/actual"))
    assert {x["id"]: x["actual_status"] for x in ok(ae.get("/api/calendar?resolved=true"))}[NEXT] == "missed"   # past, open


def test_the_weeks_carry_the_done_fields(ae, scene):
    structured, free, ride = scene
    before = garmin_calls()
    w = {x["week_start"]: x for x in ok(ae.get("/api/weeks?from=2026-11-16&to=2026-11-29"))}
    assert set(w) == {"2026-11-16", "2026-11-23"}
    a, b = w["2026-11-16"], w["2026-11-23"]
    free_km = rows(ae)[free]["distance_m"] / 1000
    run_km = rows(ae)[structured]["distance_m"] / 1000
    assert a["done_km"] == pytest.approx(free_km, abs=0.01) and a["extra_km"] == pytest.approx(free_km, abs=0.01)
    assert a["done_sessions"] == 0 and a["done_time_sec"] == rows(ae)[free]["duration_s"] and a["km"] == 0
    assert b["done_km"] == pytest.approx(run_km, abs=0.01) and b["extra_km"] == 0 and b["done_sessions"] == 1
    assert b["km"] == 19 and "done_km" in ok(ae.put("/api/weeks/2026-11-23", {"label": "L", "phase": None}))
    assert garmin_calls() == before                                                       # every run counts, the ride never does


def test_the_weeks_count_extras_as_done_km_and_nothing_before_a_read(ae):
    w = ok(ae.get("/api/weeks?from=2026-11-23&to=2026-11-23"))[0]
    assert (w["done_km"], w["done_time_sec"], w["extra_km"], w["done_sessions"]) == (0, 0, 0, 0)
    FakeGarmin.add_free_run("2026-11-24")
    ok(read(ae))
    w = ok(ae.get("/api/weeks?from=2026-11-23&to=2026-11-23"))[0]
    # today's run: no session that day, and Nov 23's open session is 11 km (rule 3 needs 30 %): an extra, and still done km
    assert w["done_km"] > 0 and w["extra_km"] == w["done_km"] and w["done_sessions"] == 0


# ============================================================================= offline, and privacy
ROUTES = ("/api/activities", "/api/activities?from=2026-11-01&to=2026-11-30", "/api/activities/{a}",
          "/api/activities/{a}/series", "/api/activities/{a}/series?channels=hr,speed&every=10",
          "/api/planned-vs-done?from=2026-11-01&to=2026-11-30", "/api/planned-vs-done?from=2026-11-23&to=2026-11-29&steps=true",
          "/api/calendar/c_7f3a9c01/planned-vs-done", "/api/calendar/c_q1w2e3/planned-vs-done", "/api/calendar?resolved=true",
          "/api/weeks?from=2026-11-16&to=2026-11-29")


def test_no_route_but_fetch_calls_garmin(ae, scene):
    structured, free, _ride = scene
    GS._clients.clear()
    FakeGarmin.reset()
    for url in ROUTES:
        ok(ae.get(url.replace("{a}", str(structured))))
    ok(ae.put(f"/api/calendar/{NEXT}/actual", {"activity_id": free}))
    ok(ae.delete(f"/api/calendar/{NEXT}/actual"))
    ok(ae.put("/api/calendar/c_q1w2e3/actual", {"match": "none"}))
    assert sum(FakeGarmin.CALLS.values()) == 0 and FakeGarmin.ACTIVITY_CALLS == []
    assert GS._clients == {}                                                              # not even a login


def test_no_answer_holds_a_coordinate_the_weather_station_or_garmins_place(ae):
    runs = (FakeGarmin.add_structured_run("2026-11-23", workout_id=1000000002, name="Ville-Fictive Tempo"),
            FakeGarmin.add_free_run("2026-11-21", name="Ville-Fictive Running"))
    coords = set()
    for aid in runs:
        coords |= coordinates_of(aid)
    assert len(coords) > 1000
    ok(read(ae))
    texts = {}
    for url in ROUTES:
        for rid in runs:
            u = url.replace("{a}", str(rid))
            texts[u] = ae.get(u).text
    for aid in runs:
        texts[f"fetch {aid}"] = ae.post(f"/api/activities/{aid}/fetch").text
        texts[f"put {aid}"] = ae.put(f"/api/calendar/{NEXT}/actual", {"activity_id": aid}).text
    texts["not done"] = ae.put("/api/calendar/c_q1w2e3/actual", {"match": "none"}).text
    texts["delete"] = ae.delete(f"/api/calendar/{NEXT}/actual").text
    assert all(len(t) > 20 for t in texts.values()) and sum(len(t) for t in texts.values()) > 100000
    for name, text in texts.items():
        for c in coords:
            assert c not in text, f"coordinate {c} in {name}"
        for secret in fakes.RICH_SECRETS + ("3344556677", "Ville", "Fictive", "Inventée", "Station", "STN-"):
            assert secret not in text, f"{secret!r} in {name}"
        for word in ("atitude", "ongitude", "weatherStation", "ownerId", "userInfo", "activityUUID", "http"):
            assert word not in text, f"{word!r} in {name}"
