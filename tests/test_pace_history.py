"""QoL-16 (docs/data-model.md#profile-and-dated-changes, D-W282..D-W284): dated pace / HR changes.

The rule a session uses (today's profile + every pending change dated on or before its date, oldest first), the fold
in the freeze pass, the profile write rules, undo after the fold, the impact preview's dates and ``GET /api/zones?date``.
Runs on the tracked fixture workspace (``wpd_env``, the conftest clock: Oct 22, 2026) and pure engine checks; no
Garmin. The reference output (a season without history) is checked by ``test_golden_workspace.py``.
"""
import copy
import datetime as dt
import json

import pytest

from alex import model as M
from alex.engine import Engine
from alex.freeze import fold_patches, freeze_patches
from alex.ops import profile_for_write
from alex.profile import fold, pending_changes, profile_on

from conftest import wpd_data

TODAY = dt.date(2026, 10, 22)


def ws_with(history, calendar_extra=()):
    data = wpd_data()
    ws, _d, _s = M.parse_workspace(M.dumps(data).encode("utf-8"))
    ws.profile.history = [M.from_dict(M.ProfileChange, h) for h in history] or None
    for e in calendar_extra:
        ws.calendar.append(e)
    return ws


def vo2_entry(eid, date, km=11):
    return M.CalendarEntry(id=eid, date=date, sport="run", workout="wo_vo2", km=km)


def built(ws, entry):
    eng = Engine(ws)
    day = eng.resolve_day(entry)
    payload, version, summary = eng.payload(day)
    return day, payload, version, summary


def vo2_target(payload):
    """The pace target (sec/km, slow end) of the first step that has one (the VO2 reps)."""
    def walk(steps):
        for s in steps:
            if s.get("workoutSteps"):
                hit = walk(s["workoutSteps"])
                if hit:
                    return hit
            elif (s.get("targetType") or {}).get("workoutTargetTypeKey") == "pace.zone":
                return s
        return None
    return walk(payload["workoutSegments"][0]["workoutSteps"])


# ----------------------------------------------------------------------------- the rule (D-W282)
def test_profile_on_lays_pending_changes_over_today_oldest_first():
    ws = ws_with([{"from": "2027-01-05", "run": {"paces": {"vo2": "4:10"}}, "applied": False},
                  {"from": "2027-02-01", "run": {"paces": {"vo2": "4:05", "5k": "4:15"}}, "hr": {"max": 190},
                   "applied": False},
                  {"from": "2026-09-01", "run": {"paces": {"vo2": "9:59"}}, "applied": True}])    # history: ignored
    p = ws.profile
    assert profile_on(p, "2027-01-04") is p                                       # nothing reaches it: the same object
    assert profile_on(p, None) is p and profile_on(p, "") is p                    # no date: today's profile
    assert profile_on(p, "2027-01-05").run.paces["vo2"] == "4:10"
    feb = profile_on(p, dt.date(2027, 2, 1))
    assert feb.run.paces["vo2"] == "4:05" and feb.run.paces["5k"] == "4:15" and feb.hr.max == 190
    assert feb.run.paces["lt"] == "4:50" and feb.hr.rest == 52                    # a change never clears a value
    assert p.run.paces["vo2"] == "4:20" and p.hr.max == 185                       # pure
    assert [c.from_ for c in pending_changes(p)] == ["2027-01-05", "2027-02-01"]


def test_a_session_uses_the_profile_of_its_date():
    ws = ws_with([{"from": "2027-01-05", "run": {"paces": {"vo2": "4:00"}}, "applied": False}])
    before = ws_with([])
    jan4, jan5 = vo2_entry("c_a", "2027-01-04"), vo2_entry("c_b", "2027-01-05")
    d4, p4, v4, s4 = built(ws, jan4)
    d5, p5, v5, s5 = built(ws, jan5)
    assert built(before, jan4)[2] == v4                       # Jan 4 keeps VO2 4:20
    assert built(before, jan5)[2] != v5                       # Jan 5 gets 4:00
    assert d4.name == d5.name                                 # names hold no pace: a pace change never renames
    assert d5.period == 1 and d4.period == 0
    t4, t5 = vo2_target(p4), vo2_target(p5)
    assert t5["targetValueOne"] != t4["targetValueOne"]
    assert p5["estimatedDurationInSecs"] < p4["estimatedDurationInSecs"]       # the time estimate follows
    assert s4 != s5


def test_engine_keeps_the_period_per_day_when_building_many_days():
    ws = ws_with([{"from": "2027-01-05", "run": {"paces": {"vo2": "4:00"}}, "applied": False}])
    eng = Engine(ws)
    days = [eng.resolve_day(vo2_entry("c_a", "2027-01-04")), eng.resolve_day(vo2_entry("c_b", "2027-01-06"))]
    ver = [eng.payload(d)[1] for d in reversed(days)][::-1]                    # built out of order
    assert ver == [built(ws, vo2_entry("c_a", "2027-01-04"))[2], built(ws, vo2_entry("c_b", "2027-01-06"))[2]]


def test_an_hr_change_moves_a_cap():
    ws = ws_with([{"from": "2027-01-05", "hr": {"max": 195}, "applied": False}])
    ga = lambda d: M.CalendarEntry(id="c_g", date=d, sport="run", workout="wo_ga", km=10)
    a, b = built(ws, ga("2027-01-04"))[1], built(ws, ga("2027-01-05"))[1]
    assert a != b                                            # the HR caps (hrr) moved with max HR


def test_no_history_gives_byte_identical_payloads():
    ws = ws_with([])
    ws2 = ws_with([{"from": "2026-09-01", "run": {"paces": {"vo2": "3:00"}}, "applied": True}])   # only history
    for e in ws.calendar:
        if not e.frozen:
            assert built(ws, e)[1] == built(ws2, e)[1]


# ----------------------------------------------------------------------------- freeze + fold (D-W283)
def test_freeze_after_a_gap_uses_each_days_profile_then_folds():
    ws = ws_with([{"from": "2027-01-05", "run": {"paces": {"vo2": "4:00"}},
                   "sources": {"run.paces.vo2": {"method": "riegel", "date": "2026-12-05"}}, "applied": False}],
                 [vo2_entry("c_a", "2027-01-04"), vo2_entry("c_b", "2027-01-05")])
    today, now = dt.date(2027, 1, 7), dt.datetime(2027, 1, 7, 9, 0)
    snaps = {p["path"][1]: p["after"]["frozen_snapshot"] for p in freeze_patches(ws, today, now)}
    assert snaps["c_a"]["hash"] == built(ws_with([]), vo2_entry("c_a", "2027-01-04"))[2]
    assert snaps["c_b"]["hash"] == built(ws, vo2_entry("c_b", "2027-01-05"))[2]
    assert snaps["c_a"]["hash"] != snaps["c_b"]["hash"]
    [fp] = fold_patches(ws, today)
    prof = M.from_dict(M.Profile, fp["after"])
    assert prof.run.paces["vo2"] == "4:00" and prof.history[0].applied is True
    assert prof.sources["run.paces.vo2"].method == "riegel"
    assert fold(prof, today) is None                                              # nothing left to fold
    assert fold_patches(ws, dt.date(2027, 1, 4)) == []                            # not yet


def test_the_app_folds_at_the_first_request_after_the_date(wpd_env):
    p = wpd_env.get("/api/profile").json()
    p["history"] = [{"from": "2026-10-25", "run": {"paces": {"vo2": "4:10"}}, "note": "after a 5K"}]
    r = wpd_env.put("/api/profile", p)
    assert r.status_code == 200, r.text
    assert r.json()["history"][0]["applied"] is False and r.json()["run"]["paces"]["vo2"] == "4:20"
    wpd_env.clock.set(2026, 10, 25, 0, 5)
    prof = wpd_env.get("/api/profile").json()
    assert prof["run"]["paces"]["vo2"] == "4:10"
    assert json.loads(wpd_env.file_bytes())["profile"]["history"] == [{"from": "2026-10-25", "note": "after a 5K",
                                                     "run": {"paces": {"vo2": "4:10"}}, "applied": True}]
    log = wpd_env.get("/api/changes").json()["changes"]
    assert log[-1]["label"] == "Pace change takes effect"
    assert wpd_env.get("/api/changes").json()["undo_label"] != log[-1]["label"]       # a system change: not undoable


# ----------------------------------------------------------------------------- write rules (D-W284)
def put(env, history, **paces):
    p = env.get("/api/profile").json()
    p["history"] = history
    p["run"]["paces"].update(paces)
    return env.put("/api/profile", p)


def test_planned_changes_must_be_today_or_later_one_per_date_and_set_something(wpd_env):
    r = put(wpd_env, [{"from": "2026-10-21", "run": {"paces": {"vo2": "4:10"}}}])
    assert r.status_code == 422 and "today" in r.json()["error"]
    r = put(wpd_env, [{"from": "2026-11-01", "run": {"paces": {"vo2": "4:10"}}},
                      {"from": "2026-11-01", "hr": {"max": 190}}])
    assert r.status_code == 422 and "one change per date" in r.json()["error"]
    r = put(wpd_env, [{"from": "2026-11-01", "note": "nothing", "run": {"paces": {}}}])
    assert r.status_code == 422 and "sets no value" in r.json()["error"]
    r = put(wpd_env, [{"from": "2026-10-22", "run": {"paces": {"vo2": "4:10"}}, "applied": True}])   # today is fine
    assert r.status_code == 200 and r.json()["history"][0]["applied"] is False           # applied is the server's


def test_history_left_out_is_kept_and_an_empty_list_removes_it(wpd_env):
    assert put(wpd_env, [{"from": "2026-12-01", "run": {"paces": {"vo2": "4:10"}}}]).status_code == 200
    p = wpd_env.get("/api/profile").json()
    del p["history"]
    p["run"]["paces"]["easy"] = "6:05"
    r = wpd_env.put("/api/profile", p)
    assert r.status_code == 200 and len(r.json()["history"]) == 1
    r = put(wpd_env, [])
    assert r.status_code == 200 and r.json().get("history") is None and "history" not in json.loads(wpd_env.file_bytes())["profile"]


def test_a_past_change_is_read_only_but_deletable(wpd_env):
    assert put(wpd_env, [{"from": "2026-10-23", "run": {"paces": {"vo2": "4:10"}}}]).status_code == 200
    wpd_env.clock.set(2026, 10, 24)
    h = wpd_env.get("/api/profile").json()["history"]
    assert h[0]["applied"] is True
    edited = copy.deepcopy(h)
    edited[0]["run"]["paces"]["vo2"] = "4:05"
    r = put(wpd_env, edited)
    assert r.status_code == 422 and "history" in r.json()["error"]
    unapply = copy.deepcopy(h)
    unapply[0]["applied"] = False                     # the server keeps applied: same content = unchanged
    assert put(wpd_env, unapply).json()["history"][0]["applied"] is True
    before = {e["id"]: e for e in wpd_env.calendar()}
    r = put(wpd_env, [])
    assert r.status_code == 200 and wpd_env.get("/api/profile").json()["run"]["paces"]["vo2"] == "4:10"
    after = {e["id"]: e for e in wpd_env.calendar()}
    assert before == after                            # deleting a past change changes no session


def test_add_edit_delete_are_one_undoable_change_each(wpd_env):
    put(wpd_env, [{"from": "2026-12-01", "run": {"paces": {"vo2": "4:10"}}}])
    put(wpd_env, [{"from": "2026-12-02", "run": {"paces": {"vo2": "4:10"}}}])
    labels = [c["label"] for c in wpd_env.get("/api/changes").json()["changes"][-2:]]
    assert labels == ["Add pace change from 2026-12-01", "Edit profile"]     # a date change: delete + add
    put(wpd_env, [])
    assert wpd_env.get("/api/changes").json()["changes"][-1]["label"] == "Delete pace change from 2026-12-02"
    assert wpd_env.post("/api/undo").status_code == 200
    assert wpd_env.get("/api/profile").json()["history"][0]["from"] == "2026-12-02"


def test_undo_after_the_fold_is_refused(wpd_env):
    assert put(wpd_env, [{"from": "2026-10-23", "run": {"paces": {"vo2": "4:10"}}}]).status_code == 200
    wpd_env.clock.set(2026, 10, 23, 0, 1)                    # midnight passed while the app ran
    r = wpd_env.post("/api/undo")
    assert r.status_code == 409 and "has taken effect" in r.json()["error"]
    prof = wpd_env.get("/api/profile").json()
    assert prof["run"]["paces"]["vo2"] == "4:10" and prof["history"][0]["applied"] is True


def test_an_undo_across_midnight_that_puts_back_a_dated_change_folds_it(wpd_env):
    """Fix pack 2 m9: the undo of a deleted pace change, after its date has passed, used to restore it pending (dated
    before today, not editable, not folded until the next midnight). The fold now applies it at once, as a system
    change; the redo after the date does the same."""
    assert put(wpd_env, [{"from": "2026-10-23", "run": {"paces": {"vo2": "4:10"}}}]).status_code == 200
    assert put(wpd_env, []).status_code == 200                                   # deleted the same day
    wpd_env.clock.set(2026, 10, 24, 0, 5)                                         # the freeze pass of Oct 24 runs
    assert wpd_env.get("/api/profile").json()["run"]["paces"]["vo2"] == "4:20"     # nothing to fold
    r = wpd_env.post("/api/undo")                                                 # puts the Oct 23 change back
    assert r.status_code == 200, r.text
    prof = wpd_env.get("/api/profile").json()
    assert prof["run"]["paces"]["vo2"] == "4:10" and prof["history"][0]["applied"] is True
    log = wpd_env.get("/api/changes").json()
    assert log["changes"][-1]["label"] == "Pace change takes effect" and log["undo_label"] != "Pace change takes effect"
    assert not [i for i in wpd_env.get("/api/validate").json()["issues"] if (i["where"].get("field") or "").startswith("history")]


def test_a_redo_across_midnight_folds_the_change_it_puts_back(wpd_env):
    assert put(wpd_env, [{"from": "2026-10-23", "run": {"paces": {"vo2": "4:10"}}}]).status_code == 200
    assert wpd_env.post("/api/undo").status_code == 200
    wpd_env.clock.set(2026, 10, 24, 0, 5)
    wpd_env.get("/api/profile")                                                   # the freeze pass of Oct 24
    assert wpd_env.post("/api/redo").status_code == 200
    prof = wpd_env.get("/api/profile").json()
    assert prof["run"]["paces"]["vo2"] == "4:10" and prof["history"][0]["applied"] is True


def test_a_pending_change_dated_before_today_is_a_warning():
    from alex.validate import validate
    ws = ws_with([{"from": "2026-10-20", "run": {"paces": {"vo2": "4:10"}}, "applied": False}])
    found = {(i.where.field, i.severity) for i in validate(ws, TODAY) if i.where.kind == "profile"}
    assert ("history.0.from", "warning") in found
    assert not [i for i in validate(ws) if (i.where.field or "").startswith("history")]       # without a day: no check
    ws.profile.history[0].applied = True
    assert not [i for i in validate(ws, TODAY) if (i.where.field or "").startswith("history")]


def test_profile_for_write_is_lenient_for_the_impact():
    ws = ws_with([])
    body = copy.deepcopy(ws.profile)
    body.history = [M.ProfileChange(from_="2020-01-01", run=M.ProfileChangeRun(paces={"vo2": "4:00"}))]
    out = profile_for_write(ws, body, TODAY, strict=False)
    assert out.history[0].from_ == "2020-01-01" and out.history[0].applied is False


def test_validation_of_the_history():
    from alex.validate import validate
    ws = ws_with([{"from": "2027-01-05", "run": {"paces": {"vo2": "2:00"}}, "hr": {"rest": 60}, "applied": False},
                  {"from": "2027-01-05", "hr": {"max": 190}, "applied": False},
                  {"from": "2027-02-01", "note": "nothing yet", "applied": False},
                  {"from": "2027-03-01", "hr": {"rest": 186}, "applied": False},
                  {"from": "2026-01-01", "run": {"paces": {"vo2": "1:00"}}, "applied": True}])      # history: not checked
    found = {(i.where.field, i.severity) for i in validate(ws) if i.where.kind == "profile"}
    assert ("history.0.run.paces.vo2", "error") in found                         # outside 2:30-10:00
    assert ("history.1.from", "error") in found                                  # two changes on one date
    assert ("history.2", "warning") in found                                     # sets nothing
    assert ("history.3.hr.rest", "error") in found                               # rest above max from that date
    assert not [f for f, _ in found if f.startswith("history.4")]
    assert not [f for f, _ in found if f.startswith("history.0.hr")]             # rest 60 is fine


# ----------------------------------------------------------------------------- impact, zones by date
def test_impact_counts_only_sessions_from_the_change_date(wpd_env):
    p = wpd_env.get("/api/profile").json()
    p["history"] = [{"from": "2026-12-01", "run": {"paces": {"vo2": "4:00"}}}]
    imp = wpd_env.post("/api/impact", {"kind": "profile", "after": p}).json()
    assert imp["future_days"] == 1 and imp["first_date"] == imp["last_date"] == "2026-12-05"
    p["history"] = [{"from": "2026-11-01", "run": {"paces": {"vo2": "4:00"}}}]
    imp = wpd_env.post("/api/impact", {"kind": "profile", "after": p}).json()
    assert imp["future_days"] == 2 and imp["first_date"] == "2026-11-23" and imp["on_garmin"] == 1
    p["history"] = [{"from": "2027-03-01", "run": {"paces": {"vo2": "4:00"}}}]
    imp = wpd_env.post("/api/impact", {"kind": "profile", "after": p}).json()
    assert imp["future_days"] == 0 and imp["first_date"] is None


def test_typing_a_pace_stops_at_a_planned_change_of_that_pace(wpd_env):
    put(wpd_env, [{"from": "2026-12-01", "run": {"paces": {"vo2": "4:00"}}}])
    p = wpd_env.get("/api/profile").json()
    p["run"]["paces"]["vo2"] = "4:15"
    imp = wpd_env.post("/api/impact", {"kind": "profile", "after": p}).json()
    assert imp["future_days"] == 1 and imp["last_date"] == "2026-11-23"          # Dec 5 keeps the planned 4:00


def test_zones_of_a_date(wpd_env):
    put(wpd_env, [{"from": "2026-12-01", "run": {"paces": {"vo2": "4:00"}}}])
    vo2 = lambda rows: next(r for r in rows if r["zone"]["key"] == "vo2")["resolved"]["low"]
    now = vo2(wpd_env.get("/api/zones").json())
    assert vo2(wpd_env.get("/api/zones", params={"date": "2026-11-30"}).json()) == now
    assert vo2(wpd_env.get("/api/zones", params={"date": "2026-12-01"}).json()) < now
    assert wpd_env.get("/api/zones", params={"date": "soon"}).status_code == 422
