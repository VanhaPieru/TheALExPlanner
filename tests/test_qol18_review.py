"""QoL-18 review fix pack (docs/planned-vs-done.md#matching, #what-is-read-and-kept, #screens): one test group per
finding, against the fake Garmin account only (no login, no network, throw-away data folders).

1. undo / redo of an unlink, a manual link and "not done" touch only ``activities_unlinked``, never the other
   ``garmin_sync`` fields a later system change wrote;
2. "missed" only for a past session inside the dates actually read;
3. a listing that isn't a list writes nothing;
4. a manual link that replaces an activity adds it to ``activities_unlinked``;
5. a changed activity older than 28 days loses its stale detail file;
7. a place name with accents is left out of an activity's name, ignoring accents.
"""
import pytest

pytest.importorskip("fastapi")
pytest.importorskip("httpx")
pytest.importorskip("cryptography")
pytest.importorskip("keyring")

import fakes  # noqa: E402
from test_qol18_api import NEXT, lines, scene  # noqa: E402,F401
from athlete_env import tree  # noqa: E402
from test_qol18_read import (ae, cache_files, entry, link, ok, read, rows, system_patch, three_runs, ws)  # noqa: E402,F401

from alex import activities as A  # noqa: E402
from alex import garmin_sync as GS  # noqa: E402

from alex import model as M  # noqa: E402
from alex.store import Patch  # noqa: E402

FakeGarmin = fakes.FakeGarmin


def later_system_change(ae):
    """What a push or a read writes after the user's change: the account, the last push, the last read day."""
    gs = M.to_dict(ae.state.store.workspace().garmin_sync)
    gs.update(account="account_written_later", last_push="2026-11-24T11:00:00", last_activities_read="2026-11-24")
    system_patch(ae, "later system change", Patch(("garmin_sync",), None, gs))
    return gs


def without_unlinked(gs):
    return {k: v for k, v in gs.items() if k != "activities_unlinked"}


# ============================================================================= 1. undo / redo touch only activities_unlinked
def test_undo_and_redo_of_an_unlink_keep_what_a_later_system_change_wrote(ae, scene):
    structured = scene[0]
    ok(ae.delete(f"/api/calendar/{NEXT}/actual"))
    assert ws(ae)["garmin_sync"]["activities_unlinked"] == [structured]
    later = later_system_change(ae)
    ok(ae.post("/api/undo"))
    now = ws(ae)["garmin_sync"]
    assert without_unlinked(now) == without_unlinked(later) and "activities_unlinked" not in now
    assert entry(ae, NEXT)["actual"]["activity_id"] == structured
    ok(ae.post("/api/redo"))
    now = ws(ae)["garmin_sync"]
    assert without_unlinked(now) == without_unlinked(later) and now["activities_unlinked"] == [structured]
    assert entry(ae, NEXT).get("actual") is None


def test_undo_and_redo_of_a_manual_link_keep_what_a_later_system_change_wrote(ae, scene):
    structured = scene[0]
    ok(ae.delete(f"/api/calendar/{NEXT}/actual"))                        # structured is unlinked ...
    ok(ae.put(f"/api/calendar/{NEXT}/actual", {"activity_id": structured}))     # ... and linked by hand again
    assert "activities_unlinked" not in ws(ae)["garmin_sync"]
    later = later_system_change(ae)
    ok(ae.post("/api/undo"))
    now = ws(ae)["garmin_sync"]
    assert without_unlinked(now) == without_unlinked(later) and now["activities_unlinked"] == [structured]
    ok(ae.post("/api/redo"))
    now = ws(ae)["garmin_sync"]
    assert without_unlinked(now) == without_unlinked(later) and "activities_unlinked" not in now
    assert entry(ae, NEXT)["actual"]["match"] == "manual"


def test_undo_and_redo_of_not_done_keep_what_a_later_system_change_wrote(ae, scene):
    ok(ae.put("/api/calendar/c_q1w2e3/actual", {"match": "none"}))
    later = later_system_change(ae)
    ok(ae.post("/api/undo"))
    assert ws(ae)["garmin_sync"] == later and entry(ae, "c_q1w2e3").get("actual") is None
    ok(ae.post("/api/redo"))
    assert ws(ae)["garmin_sync"] == later and entry(ae, "c_q1w2e3")["actual"]["match"] == "none"


# ============================================================================= 2. "missed" only inside the days read
def statuses(ae):
    cal = {x["id"]: x["actual_status"] for x in ok(ae.get("/api/calendar?resolved=true"))}
    rec = ok(ae.get(f"/api/calendar/{NEXT}/planned-vs-done"))["session"]["status"]
    week = ok(ae.get("/api/planned-vs-done?from=2026-11-23&to=2026-11-29"))
    return cal[NEXT], rec, week["records"][0]["session"]["status"], week["weeks"][0]["missed"]


def test_a_past_session_is_not_missed_before_anything_was_read(ae):
    assert statuses(ae) == (None, None, None, 0)
    ok(ae.put(f"/api/calendar/{NEXT}/actual", {"match": "none"}))               # "not done" is your own word
    assert statuses(ae) == ("missed", "missed", "missed", 1)


def test_a_past_session_is_missed_only_inside_the_dates_read(ae):
    ok(read(ae, **{"from": "2026-11-24"}))                                      # read: Nov 24 only; the session is Nov 23
    assert ok(ae.get("/api/activities")) == [] and statuses(ae) == (None, None, None, 0)
    weeks = ok(ae.get("/api/weeks?from=2026-11-23&to=2026-11-29"))
    assert weeks[0]["done_sessions"] == 0
    ok(read(ae, **{"from": "2026-11-23"}))                                      # now Nov 23 was read, and nothing ran
    assert statuses(ae) == ("missed", "missed", "missed", 1)
    ok(ae.put(f"/api/calendar/{NEXT}/actual", {"match": "none"}))
    assert statuses(ae) == ("missed", "missed", "missed", 1)
    ok(ae.delete(f"/api/calendar/{NEXT}/actual"))
    assert statuses(ae)[0] == "missed"


def test_session_status_by_the_read_range():
    import datetime as dt
    from alex import matching as MA
    today = dt.date(2026, 11, 24)

    def e(day, actual=None):
        return M.CalendarEntry(id="x", date=day, sport="run", actual=actual)
    rng = ("2026-11-10", "2026-11-22")
    assert MA.session_status(e("2026-11-09"), today, read_range=rng) is None            # before the days read
    assert MA.session_status(e("2026-11-10"), today, read_range=rng) == "missed"        # inside (inclusive)
    assert MA.session_status(e("2026-11-22"), today, read_range=rng) == "missed"
    assert MA.session_status(e("2026-11-23"), today, read_range=rng) is None            # past, but after the last day read
    assert MA.session_status(e("2026-11-09"), today) is None                            # never read
    nd = M.Actual(activity_id=0, match="none")
    assert MA.session_status(e("2026-11-01", nd), today) == "missed"                    # "not done": always
    assert MA.session_status(e("2026-11-01", nd), today, read_range=rng) == "missed"
    assert MA.read_range_of(None) is None and MA.read_range_of({"range": {"from": None, "to": None}}) is None
    assert MA.read_range_of({"range": {"from": "2026-11-10", "to": "2026-11-22"}}) == rng
    weeks = MA.week_totals([e("2026-11-09"), e("2026-11-11")], [], dt.date(2026, 11, 9), dt.date(2026, 11, 15), today,
                           read_range=rng)
    assert weeks[0]["sessions"] == 2 and weeks[0]["missed"] == 1


# ============================================================================= 3. a listing that isn't a list writes nothing
@pytest.mark.parametrize("answer", [None, {}, {"activities": []}, "oops", 7])
def test_a_listing_that_is_not_a_list_stops_the_read_before_anything_is_written(ae, monkeypatch, answer):
    a, b, c = three_runs()
    ok(read(ae))
    link(ae, "c_q1w2e3", b, "manual")
    before, files = tree(ae.folder_a), cache_files(ae.folder_a)
    assert len(files) == 4
    monkeypatch.setattr(FakeGarmin, "get_activities_by_date", lambda self, *a, **k: answer)
    r = read(ae, **{"from": "2026-11-20"})
    assert r.status_code == 502 and "was not a list" in r.json()["error"] and "Nothing was changed" in r.json()["error"]
    assert tree(ae.folder_a) == before and cache_files(ae.folder_a) == files            # no file, row or link touched
    assert set(rows(ae)) == {a, b, c} and entry(ae, "c_q1w2e3")["actual"]["activity_id"] == b
    assert not GS._busy.locked()


def test_an_empty_list_is_a_real_answer_and_removes_what_vanished(ae, monkeypatch):
    a, b, c = three_runs()
    ok(read(ae))
    link(ae, "c_q1w2e3", b, "manual")
    monkeypatch.setattr(FakeGarmin, "get_activities_by_date", lambda self, *a, **k: [])
    r = ok(read(ae, **{"from": "2026-11-20"}))
    assert (r["removed"], r["unlinked"], r["listed"]) == (3, 1, 0)
    assert rows(ae) == {} and cache_files(ae.folder_a) == ["garmin-cache/activities.json"]
    assert entry(ae, "c_q1w2e3").get("actual") is None

# ============================================================================= 4. Change... excludes the replaced activity
def test_a_manual_link_that_replaces_an_activity_keeps_it_from_being_auto_linked_elsewhere(ae, scene):
    structured, free, _ride = scene
    before = lines(ae)
    ok(ae.put(f"/api/calendar/{NEXT}/actual", {"activity_id": free}))             # Change...: structured is replaced
    assert ws(ae)["garmin_sync"]["activities_unlinked"] == [structured]
    r = ok(read(ae, **{"from": "2026-11-20"}))                                    # the next read never links it again
    assert r["linked"] == 0 and entry(ae, "c_q1w2e3").get("actual") is None
    assert entry(ae, NEXT)["actual"]["activity_id"] == free
    assert {x["id"]: (x["status"], x["entry"]) for x in ok(ae.get("/api/activities"))}[structured] == ("extra", None)
    ok(ae.post("/api/undo"))                                                      # one Ctrl+Z puts it all back
    assert lines(ae) == before
    ok(ae.post("/api/redo"))
    assert ws(ae)["garmin_sync"]["activities_unlinked"] == [structured]


def test_replacing_not_done_or_relinking_the_same_activity_adds_nothing(ae, scene):
    structured, free, _ride = scene
    ok(ae.put(f"/api/calendar/{NEXT}/actual", {"match": "none"}))                 # Fix pack 2 R5: the run it held is excluded
    assert ws(ae)["garmin_sync"]["activities_unlinked"] == [structured]
    ok(ae.put(f"/api/calendar/{NEXT}/actual", {"activity_id": free}))             # "not done" has no activity to exclude
    assert ws(ae)["garmin_sync"]["activities_unlinked"] == [structured]
    ok(ae.put(f"/api/calendar/{NEXT}/actual", {"activity_id": free}))             # the same activity again: nothing changes
    assert ws(ae)["garmin_sync"]["activities_unlinked"] == [structured]


# ============================================================================= 5. a changed old activity loses its stale detail file
def test_a_changed_activity_older_than_28_days_gets_its_new_detail_in_the_same_read(ae):
    old = FakeGarmin.add_free_run("2026-10-10")                                   # 45 days back: outside the detail window
    ok(read(ae, **{"from": "2026-10-01"}))
    assert rows(ae)[old]["detail"] == "none" and not A.activity_path(ae.folder_a, old).exists()
    r = ok(read(ae, details="backfill", **{"from": "2026-10-01"}))
    assert r["detail_fetched"] == 1 and rows(ae)[old]["detail"] == "full" and A.activity_path(ae.folder_a, old).is_file()
    assert ok(ae.get(f"/api/activities/{old}"))["summary"]["distance"] == FakeGarmin.A[old]["summary"]["summaryDTO"]["distance"]
    FakeGarmin.A[old]["row"]["distance"] = 12345.6                                # Garmin changed it
    FakeGarmin.A[old]["summary"]["summaryDTO"]["distance"] = 12345.6
    r = ok(read(ae, **{"from": "2026-10-01"}))
    assert (r["updated"], r["detail_fetched"]) == (1, 1) and rows(ae)[old]["distance_m"] == 12345.6
    assert rows(ae)[old]["detail"] == "full"                                      # never the old numbers, nor none until a backfill
    assert ok(ae.get(f"/api/activities/{old}"))["summary"]["distance"] == 12345.6
    assert ok(read(ae, details="backfill", **{"from": "2026-10-01"}))["detail_fetched"] == 0

# ============================================================================= 7. place names ignoring accents
def test_a_place_name_is_taken_out_whatever_its_accents_and_the_rest_keeps_its_own():
    import unicodedata
    f = A.place_free_name
    assert f("Zephyrie Run", "Zéphyrie", "running") == "Run"                    # Garmin's place has the accent, the title not
    assert f("Zéphyrie Run", "Zephyrie", "running") == "Run"                    # and the other way round
    assert f("ZEPHYRIE - tempo", "Zéphyrie", "running") == "tempo"
    assert f("Zephyrie - Café Run", "Zéphyrie", "running") == "Café Run"        # the rest keeps its own accents
    assert f("Sortie à Zephyrie", "Zéphyrie", "running") == "Sortie à"
    nfd = unicodedata.normalize("NFD", "Zéphyrie Run")                           # a decomposed é (e + accent mark)
    assert f(nfd, "Zéphyrie", "running") == "Run" and f("Zéphyrie Run", unicodedata.normalize("NFD", "Zéphyrie")) == "Run"
    rest = unicodedata.normalize("NFD", "Zephyrie Café")
    assert f(rest, "Zéphyrie", "running") == unicodedata.normalize("NFD", "Café")      # a decomposed name stays decomposed
    assert f("Zephyrie", "Zéphyrie", "trail_running") == "Trail running"        # nothing left: the activity type
    assert f("Zephyrien Run", "Zéphyrie", "running") == "Zephyrien Run"       # whole words only
    assert f("Tempo with Bob", "Zéphyrie", "running") == "Tempo with Bob"
    assert f("Zéphyrie Run", "Fogville", "running") == "Zéphyrie Run"              # a different place is kept
