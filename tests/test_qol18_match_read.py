"""QoL-18 B3 (docs/planned-vs-done.md#matching, D-W265, D-W266): the auto links written by the real read
(``POST /api/activities/read``), against the fake Garmin account only (no login, no network, throw-away data folders).

The fixture's calendar (tests/fixtures/workspace_wpd.json): ``c_3k9x2m`` Nov 1, 10 km, frozen, pushed as Garmin workout
1000000001; ``c_7f3a9c01`` Nov 23, 11 km, pushed as 1000000002; ``c_q1w2e3`` Nov 25, 8 km; today is Nov 24."""
import pytest

pytest.importorskip("fastapi")
pytest.importorskip("httpx")
pytest.importorskip("cryptography")
pytest.importorskip("keyring")

import fakes  # noqa: E402
from test_qol18_read import ae, entry, link, ok, read, system_patch, ws  # noqa: E402,F401

from alex import model as M  # noqa: E402
from alex.store import Patch  # noqa: E402

FakeGarmin = fakes.FakeGarmin


def without_actual(e):
    return {k: v for k, v in e.items() if k != "actual"}


def clear_actual(ae, entry_id):
    """The fixture's Nov 1 session is linked already (to an activity the fake doesn't have): open it again."""
    e = M.to_dict(next(x for x in ae.state.store.workspace().calendar if x.id == entry_id))
    e["actual"] = None
    system_patch(ae, "test open", Patch(("calendar", entry_id), None, e))


def test_a_read_links_the_pushed_session_by_its_garmin_workout_in_its_one_system_change(ae):
    run = FakeGarmin.add_structured_run("2026-11-23", workout_id=1000000002)
    FakeGarmin.add_other_activity("2026-11-23")                                # a ride that day: never linked
    before = without_actual(entry(ae, "c_7f3a9c01"))
    n = len(ok(ae.get("/api/changes"))["changes"])
    r = ok(read(ae, **{"from": "2026-11-20"}))
    assert r["linked"] == 1
    log = ok(ae.get("/api/changes"))
    assert [c["label"] for c in log["changes"][n:]] == ["Read Garmin activities"] and log["can_undo"] is False
    e = entry(ae, "c_7f3a9c01")
    assert e["actual"] == {"activity_id": run, "match": "auto", "linked_at": "2026-11-24T09:30:00",
                           "start_time": "2026-11-23T06:41:12", "type": "running", "distance_km": 5.05,
                           "duration_s": 1500, "avg_hr": 149, "shift_days": 0}
    assert without_actual(e) == before                                         # only `actual` was written


def test_a_re_read_writes_nothing_and_never_moves_a_link(ae):
    first = FakeGarmin.add_free_run("2026-11-23")                              # 4.1 km for an 11 km session
    ok(read(ae, **{"from": "2026-11-20"}))
    assert entry(ae, "c_7f3a9c01")["actual"]["activity_id"] == first
    n = len(ok(ae.get("/api/changes"))["changes"])
    assert ok(read(ae))["linked"] == 0 and len(ok(ae.get("/api/changes"))["changes"]) == n
    # a closer run (from the pushed workout) shows up later that day: the link stays where it is
    FakeGarmin.add_structured_run("2026-11-23", workout_id=1000000002, start="18:00:00")
    r = ok(read(ae))
    assert r["linked"] == 0 and entry(ae, "c_7f3a9c01")["actual"]["activity_id"] == first


def test_a_frozen_session_gets_its_link_and_nothing_else_changes(ae):
    run = FakeGarmin.add_free_run("2026-11-01")
    clear_actual(ae, "c_3k9x2m")
    before = without_actual(entry(ae, "c_3k9x2m"))
    assert before["frozen"] is True and before["frozen_snapshot"]
    assert ok(read(ae, **{"from": "2026-11-01"}))["linked"] == 1
    e = entry(ae, "c_3k9x2m")
    assert e["actual"]["activity_id"] == run and e["actual"]["match"] == "auto"
    assert without_actual(e) == before                                          # workout, frozen, snapshot untouched


def test_an_unlinked_activity_and_a_not_done_session_are_respected(ae):
    run = FakeGarmin.add_free_run("2026-11-23")
    gs = M.to_dict(ae.state.store.workspace().garmin_sync)
    system_patch(ae, "test unlinked", Patch(("garmin_sync",), None, dict(gs, activities_unlinked=[run])))
    assert ok(read(ae, **{"from": "2026-11-20"}))["linked"] == 0
    assert not entry(ae, "c_7f3a9c01").get("actual")
    link(ae, "c_3k9x2m", 0, "none", distance_km=None, duration_s=None, avg_hr=None, type=None, start_time=None)
    FakeGarmin.add_free_run("2026-11-01")
    assert ok(read(ae, **{"from": "2026-11-01"}))["linked"] == 0
    assert entry(ae, "c_3k9x2m")["actual"]["match"] == "none"


def test_a_manual_link_is_never_replaced(ae):
    run = FakeGarmin.add_structured_run("2026-11-23", workout_id=1000000002)
    link(ae, "c_7f3a9c01", 4242, "manual")
    assert ok(read(ae, **{"from": "2026-11-20"}))["linked"] == 0
    assert entry(ae, "c_7f3a9c01")["actual"]["activity_id"] == 4242
    assert all((e.get("actual") or {}).get("activity_id") != run for e in ws(ae)["calendar"])


def test_a_deleted_activity_frees_its_session_for_another_run_in_the_same_change(ae):
    first = FakeGarmin.add_free_run("2026-11-23")
    ok(read(ae, **{"from": "2026-11-20"}))
    assert entry(ae, "c_7f3a9c01")["actual"]["activity_id"] == first
    FakeGarmin.A.pop(first)                                                     # deleted on Garmin, a new one there
    second = FakeGarmin.add_structured_run("2026-11-23", workout_id=1000000002)
    n = len(ok(ae.get("/api/changes"))["changes"])
    r = ok(read(ae, **{"from": "2026-11-23"}))
    assert (r["unlinked"], r["linked"]) == (1, 1) and entry(ae, "c_7f3a9c01")["actual"]["activity_id"] == second
    assert len(ok(ae.get("/api/changes"))["changes"]) == n + 1
