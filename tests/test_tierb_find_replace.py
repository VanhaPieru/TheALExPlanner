"""Tier B QoL-10, find & replace in a range (D-W233): the preview (before and after per day, what was skipped and why),
the apply as ONE undoable change through the normal write path (If-Match, lock, validation), frozen and past days never
changed, days with their own block changes kept unless asked, and the requests that ask nothing sensible (422).

Runs on the JSON fixture workspace plus a calendar built in tests/tierb_fr_data.py (clock Nov 4, 2026):
``template_folder`` is overridden below. Quick tier, no browser (the dialog is in
tests/test_web_e2e_tierb_find_replace.py).
"""
import json

import pytest

pytest.importorskip("fastapi")
pytest.importorskip("httpx")

from alex.store import Store  # noqa: E402
from tierb_fr_data import NOW, build  # noqa: E402

RANGE = {"from": "2026-08-01", "to": "2027-01-31"}
VO2_5X1000 = {"set": "set_vo2_reps", "reps": 5, "length": 1000}


@pytest.fixture(scope="module")
def template_folder(tmp_path_factory):
    folder = tmp_path_factory.mktemp("tierb_fr_template")
    Store(folder).create(build())
    return folder


@pytest.fixture
def env(make_env, clock):
    clock.set(2026, 11, 4)
    return make_env()


def by_id(env):
    return {e["id"]: e for e in env.calendar()}


def preview(env, find, change, **kw):
    r = env.post("/api/preview/find-replace", {**RANGE, "find": find, "change": change, **kw})
    assert r.status_code == 200, r.text
    return r.json()


def apply(env, find, change, headers=None, **kw):
    return env.post("/api/calendar/find-replace", {**RANGE, "find": find, "change": change, **kw}, headers=headers or {})


def user_changes(env):
    """The change log without the system's freeze pass at open."""
    return [c for c in env.get("/api/changes").json()["changes"] if c["label"] != "Freeze past days"]


# ============================================================================= preview
def test_preview_lists_each_day_before_and_after_and_writes_nothing(env):
    before_file = env.file_bytes()
    pv = preview(env, VO2_5X1000, {"reps": 6, "length": 800})
    ids = [r["id"] for r in pv["rows"]]
    assert ids == ["c_tod001", "c_vo2001", "c_7f3a9c01", "c_vo2003", "c_vo2004", "c_l0c4lb01", "c_vo2005"]      # by date, upcoming days
    row = next(r for r in pv["rows"] if r["id"] == "c_vo2001")
    assert row["before"].endswith("VO2 5×1000 m · 12 km") and row["after"].endswith("VO2 6×800 m · 12 km")
    assert row["changes"] == [{"field": "set", "before": "5×1000 m", "after": "6×800 m"}]
    assert next(r for r in pv["rows"] if r["id"] == "c_7f3a9c01")["after"].count("(65% rec)") == 1    # its own recovery stays
    assert "c_vo2002" not in ids                                                   # already 6 x 800: not found at 5 x 1000
    assert pv["matched"] == 7 + pv["frozen_skipped"] and pv["unchanged"] == 0
    assert env.file_bytes() == before_file                                      # a preview is a read


def test_frozen_and_past_days_are_listed_as_skipped_and_never_changed(env):
    before = by_id(env)
    pv = preview(env, VO2_5X1000, {"reps": 6, "length": 800})
    assert pv["frozen_skipped"] == 10 and pv["reasons"] == {"frozen": 10}       # the ten VO2 days of the past block
    assert {s["id"] for s in pv["skipped"]} == {e["id"] for e in before.values() if e["date"] < "2026-11-04" and e["workout"] == "wo_vo2"}
    assert all(before[s["id"]]["frozen"] for s in pv["skipped"])
    assert apply(env, VO2_5X1000, {"reps": 6, "length": 800}).status_code == 200
    after = by_id(env)
    for s in pv["skipped"]:
        assert after[s["id"]] == before[s["id"]]                                # byte for byte what it was
    assert after["c_tod001"] != before["c_tod001"]                                # today is not frozen: it changes


def test_the_whole_calendar_range_message_for_a_find_with_no_match(env):
    pv = preview(env, {"set": "set_ladder"}, {"halfway": "on"})
    assert pv["matched"] == 0 and pv["rows"] == [] and pv["skipped"] == []


# ============================================================================= apply: one undoable change
def test_apply_is_one_undoable_change_through_the_normal_write_path(env):
    before_cal, before_file = env.calendar(), env.file_bytes()
    assert user_changes(env) == []
    tag = env.etag()
    r = apply(env, VO2_5X1000, {"reps": 6, "length": 800}, headers={"If-Match": tag})
    assert r.status_code == 200
    done = r.json()["changed"]
    assert len(done) == 7 and r.headers["X-Change-Id"] and r.headers["ETag"] != tag
    cal = by_id(env)
    for eid in done:                                                            # the day's own override of the main block
        if cal[eid]["local_blocks"]:                                            # a day with its own block order: edited in place
            main = next(b for b in cal[eid]["local_blocks"] if b.get("main"))
            assert main["params"]["reps"] == 6 and main["params"]["length"] == 800 and "b3" not in cal[eid]["overrides"]
            continue
        assert cal[eid]["overrides"]["b3"]["params"]["reps"] == 6 and cal[eid]["overrides"]["b3"]["params"]["length"] == 800
    assert cal["c_7f3a9c01"]["overrides"]["b3"]["params"]["recovery_pct"] == 65   # what it had is kept
    assert cal["c_vo2002"] == next(e for e in before_cal if e["id"] == "c_vo2002")      # the 6 x 800 day was not found
    assert len(user_changes(env)) == 1 and env.get("/api/changes").json()["can_undo"]     # ONE change, however many days
    assert user_changes(env)[0]["label"] == "Find and replace on 7 sessions"
    resolved = {e["id"]: e for e in env.calendar(resolved="true")}
    assert resolved["c_vo2001"]["name"].endswith("VO2 6×800 m · 12 km")
    assert env.post("/api/undo").status_code == 200
    assert env.calendar() == before_cal and env.file_bytes() == before_file     # one Ctrl+Z puts everything back


def test_a_stale_etag_is_refused_and_nothing_changes(env):
    before = env.calendar()
    stale = env.etag()
    s = env.get("/api/settings").json()
    env.put("/api/settings", {**s, "workspace_name": "Moved on"})                # the workspace changed since the preview
    r = apply(env, VO2_5X1000, {"reps": 6, "length": 800}, headers={"If-Match": stale})
    assert r.status_code == 409 and "etag" in r.json()["detail"]
    assert env.calendar() == before


def test_a_read_only_window_previews_but_cannot_apply(make_env, env):
    other = make_env(imported=False, name="data", host="PC-B", folder=env.folder)
    assert other.get("/api/lock").json()["read_only"]
    r = other.post("/api/preview/find-replace", {**RANGE, "find": VO2_5X1000, "change": {"reps": 6}})
    assert r.status_code == 200 and r.json()["rows"]
    assert apply(other, VO2_5X1000, {"reps": 6}).status_code == 423


def test_only_applies_just_the_ticked_rows(env):
    before = by_id(env)
    r = apply(env, VO2_5X1000, {"reps": 6, "length": 800}, only=["c_vo2001", "c_vo2005"])
    assert r.status_code == 200 and r.json()["changed"] == ["c_vo2001", "c_vo2005"]
    assert [row["id"] for row in r.json()["rows"]] == ["c_vo2001", "c_vo2005"]     # fix pack 2 m17: not the unticked rows
    after = by_id(env)
    assert after["c_vo2001"] != before["c_vo2001"] and after["c_vo2005"] != before["c_vo2005"]
    assert after["c_vo2003"] == before["c_vo2003"] and after["c_tod001"] == before["c_tod001"]
    assert len(user_changes(env)) == 1


def test_nothing_to_write_is_not_a_change(env):
    r = apply(env, VO2_5X1000, {"reps": 6}, only=[])
    assert r.status_code == 200 and r.json()["changed"] == []
    assert user_changes(env) == []


def test_a_set_change_to_what_the_day_already_is_writes_nothing(env):
    """Fix pack 2 R13: reps 5 / length 1000 on "VO2 5x1000" days used to list every day as "-> same", write an override
    on each (so the applied plan's sessions showed as edited) and count them as changed. They are already as asked."""
    before, before_file = env.calendar(), env.file_bytes()
    pv = preview(env, VO2_5X1000, {"reps": 5, "length": 1000})
    assert pv["rows"] == [] and pv["unchanged"] == 7
    r = apply(env, VO2_5X1000, {"reps": 5, "length": 1000})
    assert r.status_code == 200 and r.json()["changed"] == []
    assert env.calendar() == before and env.file_bytes() == before_file and user_changes(env) == []
    # a real change keeps only what differs from the library block: the length stays the block's own
    assert apply(env, VO2_5X1000, {"reps": 6, "length": 1000}).status_code == 200
    cal = by_id(env)
    given = lambda eid: {k: v for k, v in cal[eid]["overrides"]["b3"]["params"].items() if v is not None}
    assert given("c_vo2001") == {"reps": 6}
    assert given("c_7f3a9c01") == {"reps": 6, "recovery_pct": 65}                # its own recovery stays


def _with_added_vo2(env, date="2026-11-26"):
    body = {"date": date, "sport": "run", "workout": "wo_ga", "km": 12, "overrides": {},
            "removed": [], "added": [{"after": "b1", "block": {"id": "d1", "kind": "set", "set": "set_vo2_reps",
                                                               "params": {"reps": 5, "length": 1000}}}]}
    r = env.post("/api/calendar", body)
    assert r.status_code == 201, r.text
    return r.json()["id"]


def test_a_set_change_on_a_block_added_to_the_day(env):
    eid = _with_added_vo2(env)
    pv = preview(env, VO2_5X1000, {"reps": 5, "length": 1000})
    assert pv["rows"] == []                                                     # already as asked: not a change
    pv = preview(env, VO2_5X1000, {"reps": 6, "length": 800})
    row = next(r for r in pv["rows"] if r["id"] == eid)
    assert row["changes"] == [{"field": "set", "before": "5×1000 m", "after": "6×800 m"}]
    assert apply(env, VO2_5X1000, {"reps": 6, "length": 800}, only=[eid]).status_code == 200
    e = by_id(env)[eid]
    params = {k: v for k, v in e["added"][0]["block"]["params"].items() if v is not None}
    assert params == {"reps": 6, "length": 800} and e["overrides"] == {}


# ============================================================================= what can be changed
def test_halfway_of_every_mlr(env):
    before = by_id(env)
    pv = preview(env, {"workout": "wo_mlr"}, {"halfway": "off"})
    assert [r["id"] for r in pv["rows"]] == ["c_mlr001", "c_mlr003"] and pv["unchanged"] == 1            # c_m2 is already off
    assert pv["rows"][0]["changes"] == [{"field": "halfway", "before": None, "after": False}]
    assert pv["rows"][1]["changes"] == [{"field": "halfway", "before": True, "after": False}]
    assert pv["rows"][1]["before"].endswith("½") and not pv["rows"][1]["after"].endswith("½")
    assert apply(env, {"workout": "wo_mlr"}, {"halfway": "off"}).status_code == 200
    after = by_id(env)
    assert [after[i]["halfway"] for i in ("c_mlr001", "c_mlr002", "c_mlr003")] == [False, False, False]
    assert all(after[i]["km"] == before[i]["km"] for i in ("c_mlr001", "c_mlr002", "c_mlr003"))
    pv2 = preview(env, {"workout": "wo_mlr"}, {"halfway": "default"})                              # back to the workout's own
    assert [r["id"] for r in pv2["rows"]] == ["c_mlr001", "c_mlr002", "c_mlr003"]
    assert apply(env, {"workout": "wo_mlr"}, {"halfway": "default"}).status_code == 200
    assert [by_id(env)[i].get("halfway") for i in ("c_mlr001", "c_mlr002", "c_mlr003")] == [None, None, None]


def test_strength_and_time_of_day(env):
    assert apply(env, {"workout": "wo_mlr"}, {"strength": "A", "slot": "pm"}).status_code == 200
    cal = by_id(env)
    assert [(cal[i]["strength"], cal[i]["slot"]) for i in ("c_mlr001", "c_mlr002", "c_mlr003")] == [("A", "pm")] * 3
    assert apply(env, {"workout": "wo_mlr"}, {"strength": "", "slot": "none"}).status_code == 200
    cal = by_id(env)
    assert [(cal[i]["strength"], cal[i].get("slot")) for i in ("c_mlr001", "c_mlr002", "c_mlr003")] == [(None, None)] * 3


def test_a_workout_swap_keeps_days_with_their_own_block_changes_unless_asked(env):
    before = by_id(env)
    pv = preview(env, {"workout": "wo_vo2"}, {"workout": "wo_ga"})
    assert {s["id"] for s in pv["skipped"] if s["reason"] == "own_changes"} == {"c_vo2002", "c_vo2004", "c_7f3a9c01", "c_l0c4lb01"}
    assert {r["id"] for r in pv["rows"]} == {"c_tod001", "c_vo2001", "c_vo2003", "c_vo2005"}
    assert pv["rows"][0]["changes"] == [{"field": "workout", "before": "wo_vo2", "after": "wo_ga"}]
    asked = preview(env, {"workout": "wo_vo2"}, {"workout": "wo_ga"}, reset_own=True)
    assert {r["id"] for r in asked["rows"]} == {"c_tod001", "c_vo2001", "c_vo2003", "c_vo2005", "c_vo2002", "c_vo2004", "c_7f3a9c01", "c_l0c4lb01"}
    assert apply(env, {"workout": "wo_vo2"}, {"workout": "wo_ga"}, reset_own=True).status_code == 200
    after = by_id(env)
    assert after["c_vo2002"]["workout"] == "wo_ga" and after["c_vo2002"]["overrides"] == {} and after["c_vo2004"]["removed"] == []
    assert after["c_vo2002"]["km"] == before["c_vo2002"]["km"]
    assert after["c_l0c4lb01"]["local_blocks"] is None and after["c_7f3a9c01"]["from_plan"] == before["c_7f3a9c01"]["from_plan"]
    assert all(after[s["id"]] == before[s["id"]] for s in pv["skipped"] if s["reason"] == "frozen")


def test_a_set_swap_and_a_change_that_cannot_be_built_is_skipped_with_the_reason(env):
    find = {"workout": "wo_vo2", "set": "set_vo2_reps"}
    # a swap that leaves too little km for the warm-up says so (12 km days and the ladder): nothing is changed
    pv3 = preview(env, find, {"set": "set_ladder"})
    assert pv3["rows"] == [] and pv3["reasons"]["cannot_build"] == 8 and "warm-up" in pv3["skipped"][-1]["message"]
    before = env.calendar()
    assert apply(env, find, {"set": "set_ladder"}).status_code == 200
    assert env.calendar() == before and user_changes(env) == []
    pv = preview(env, find, {"set": "set_str_4x100"})
    assert pv["rows"] and pv["rows"][0]["changes"][0]["before"] == "5×1000 m" and pv["rows"][0]["changes"][0]["after"] != "5×1000 m"
    assert apply(env, find, {"set": "set_str_4x100"}).status_code == 200
    ov = by_id(env)["c_vo2001"]["overrides"]["b3"]
    assert ov["set"] == "set_str_4x100" and not ov.get("params")
    # reps on a set that is not a pattern can't be built: that day is skipped with the engine's reason, not changed
    pv2 = preview(env, {"set": "set_str_4x100"}, {"reps": 6})
    assert pv2["rows"] == [] and pv2["reasons"].get("cannot_build") and "pattern" in next(s["message"] for s in pv2["skipped"] if s["reason"] == "cannot_build")


def test_the_main_set_of_a_workout_when_no_set_is_named(env):
    pv = preview(env, {"workout": "wo_vo2"}, {"reps": 4})
    ids = {r["id"] for r in pv["rows"]}
    assert {"c_tod001", "c_vo2001", "c_vo2003", "c_vo2004", "c_vo2005", "c_vo2002"} <= ids          # every VO2 day, including the 6 x 800 one
    row = next(r for r in pv["rows"] if r["id"] == "c_vo2002")
    assert row["changes"][0]["before"] == "6×800 m" and row["changes"][0]["after"] == "4×800 m"


def test_scope_by_applied_plan_and_by_dates(env):
    pv = env.post("/api/preview/find-replace", {"instance": "pi_01", "find": {"workout": "wo_vo2"}, "change": {"halfway": "on"}}).json()
    assert {r["id"] for r in pv["rows"]} == {"c_7f3a9c01", "c_l0c4lb01"}                 # only that plan's sessions
    narrow = env.post("/api/preview/find-replace", {"from": "2026-11-10", "to": "2026-11-17", "find": {"workout": "wo_vo2"},
                                                    "change": {"halfway": "on"}}).json()
    assert {r["id"] for r in narrow["rows"]} == {"c_vo2001", "c_vo2002"}                          # the range is inclusive


def test_halfway_on_a_day_in_the_past_is_listed_not_changed(env):
    pv = preview(env, {"workout": "wo_ga"}, {"halfway": "on"})
    assert pv["frozen_skipped"] >= 1
    assert apply(env, {"workout": "wo_ga"}, {"halfway": "on"}).status_code == 200
    past = [e for e in env.calendar() if e["workout"] == "wo_ga" and e["date"] < "2026-11-04"]
    assert past and all(e["halfway"] is None for e in past)


# ============================================================================= requests that ask nothing sensible
@pytest.mark.parametrize("body", [
    {"find": {"set": "set_vo2_reps"}, "change": {"reps": 6}},                                   # no scope
    {**RANGE, "find": {}, "change": {"halfway": "on"}},                                         # nothing to find
    {**RANGE, "find": {"workout": "wo_mlr"}, "change": {}},                                     # nothing to change
    {**RANGE, "find": {"workout": "wo_vo2"}, "change": {"workout": "wo_ga", "reps": 6}},         # a workout and a set together
    {**RANGE, "find": {"workout": "wo_mlr", "reps": 5}, "change": {"halfway": "on"}},            # reps without a set
    {**RANGE, "find": {"workout": "wo_nope"}, "change": {"halfway": "on"}},
    {**RANGE, "find": {"set": "set_nope"}, "change": {"halfway": "on"}},
    {**RANGE, "find": {"workout": "wo_mlr"}, "change": {"workout": "wo_nope"}},
    {**RANGE, "find": {"workout": "wo_mlr"}, "change": {"set": "set_nope"}},
    {**RANGE, "find": {"workout": "wo_mlr"}, "change": {"halfway": "maybe"}},
    {**RANGE, "find": {"workout": "wo_mlr"}, "change": {"slot": "noon"}},
    {**RANGE, "find": {"workout": "wo_mlr"}, "change": {"strength": "Z"}},
    {"from": "2026-12-01", "to": "2026-11-01", "find": {"workout": "wo_mlr"}, "change": {"halfway": "on"}},
    {**RANGE, "find": {"set": "set_vo2_reps"}, "change": {"reps": 6}, "unknown": 1},
], ids=lambda b: json.dumps(b, sort_keys=True)[:70])
def test_bad_requests_are_422_in_the_api_shape(env, body):
    for path in ("/api/preview/find-replace", "/api/calendar/find-replace"):
        r = env.post(path, body)
        assert r.status_code == 422, (path, r.text)
        out = r.json()
        assert out["error"] and isinstance(out["issues"], list)


def test_an_unknown_applied_plan_is_404(env):
    r = env.post("/api/preview/find-replace", {"instance": "pi_nope", "find": {"workout": "wo_vo2"}, "change": {"halfway": "on"}})
    assert r.status_code == 404


# ============================================================================= the contract (its i18n key families: test_web_static.py)
def test_the_routes_are_in_the_openapi_document(env):
    spec = env.get("/openapi.json").json()
    assert "post" in spec["paths"]["/api/preview/find-replace"] and "post" in spec["paths"]["/api/calendar/find-replace"]
    assert {"FindReplaceRequest", "FindReplaceResult", "FindReplaceRow"} <= set(spec["components"]["schemas"])
