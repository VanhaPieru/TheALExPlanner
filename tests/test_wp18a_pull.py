"""WP18a: pull from Garmin, the runs moved or removed on Garmin (docs/sync.md#changes-on-garmin), against the fake
in-memory Garmin (tests/fakes.py): never a real login or network, never the real token folder.

Covered (the list of what is tested): 1 classify (pure, every case) and the "nothing found" guard; 2 move, apply, then
a push dry run with nothing to do (same item id and a new one; through the real ``_plan_push``);
3 removed: remove and keep (and a deleted workout); 4 moved, keep; 5 moved here and on Garmin; 6 past days and a move
onto a past day (Q2); 7 on Garmin twice / only; 8 a pace change; 9 the activity link (D-W300); 10 an applied plan; 11 undo
and redo; 12 the refusals (stale, busy, account, read-only, bad key or action, 429); 13 the push's safety net
(sync.md#push); 14 an athlete switch clears the pulls; the AI gets no access (D-W310); the check and the apply never
change Garmin.

Runs on a workspace built from the tracked fixture (``workspace_wpd.json``): its applied plan
(pi_01, final race Dec 20) plus plain sessions from Oct 24, all pushed with the conftest clock (Oct 22, 2026); one test
runs on the sample season too.
"""
import copy
import datetime as dt
import json
import threading

import pytest

import fakes

FakeGarmin = fakes.install()

from alex import garmin as G  # noqa: E402
from alex import garmin_pull as GP  # noqa: E402
from alex import garmin_sync as GS  # noqa: E402
from alex import garmin_tools  # noqa: E402
from alex.store import ChangeOp, Patch, Store  # noqa: E402

from conftest import ROOT, wpd_data  # noqa: E402

pytest.importorskip("fastapi")

TODAY = "2026-10-22"
#: (id, date, workout, km, slot): plain sessions besides the applied plan's (c_7f3a9c01 Nov 23 VO2 11, c_q1w2e3 Nov 25,
#: c_l0c4lb01 Dec 5, c_z9y8x7 Dec 20 = the final race). GA 8 km is one Garmin workout used by four sessions.
PLAIN = [("c_ga0001", "2026-10-24", "wo_ga", 8, None), ("c_ga0002", "2026-10-27", "wo_ga", 8, None),
         ("c_ga0003", "2026-10-29", "wo_ga", 10, None), ("c_vo0001", "2026-10-31", "wo_vo2", 11, None),
         ("c_ga0004", "2026-11-03", "wo_ga", 8, None), ("c_ga0005", "2026-11-05", "wo_ga", 8, "am"),
         ("c_ga0006", "2026-11-05", "wo_ga", 8, "pm")]


def pull_data(history=None):
    data = wpd_data()
    data["calendar"] = [e for e in data["calendar"] if not e.get("frozen")]
    for e in data["calendar"]:
        e["garmin"] = None
    for sid, date, wo, km, slot in PLAIN:
        e = {"id": sid, "date": date, "sport": "run", "workout": wo, "km": km, "from_plan": None, "overrides": {},
             "removed": [], "added": [], "halfway": None, "note": None, "strength": None, "week": None, "phase": None,
             "garmin": None, "frozen": False, "custom_steps": None, "actual": None}
        if slot:
            e["slot"] = slot
        data["calendar"].append(e)
    data["garmin_sync"] = {"last_push": None, "last_pull": None}
    if history:
        data["profile"]["history"] = history
    return data


@pytest.fixture(autouse=True)
def garmin(monkeypatch, tmp_path):
    fakes.install()
    FakeGarmin.reset()
    GS.reset()
    monkeypatch.setattr(G, "PAUSE", 0)
    tokens = tmp_path / "tokens"
    tokens.mkdir()
    (tokens / GS.TOKEN_FILE).write_text("{}", encoding="utf-8")
    monkeypatch.setenv(GS.TOKENSTORE_ENV, str(tokens))

    def fake_backup(client, out_dir, *, prefix="ALEX · ", start=None, end=None, sleep=None, progress=None):
        out_dir.mkdir(parents=True, exist_ok=True)
        p = out_dir / f"garmin-backup-20261022-0930{len(list(out_dir.glob('*.json'))):02d}.json"
        p.write_text("{}", encoding="utf-8")
        return p

    monkeypatch.setattr(garmin_tools, "backup", fake_backup)
    yield
    FakeGarmin.reset()
    GS.reset()


def make_pull_env(make_env, tmp_path, name="pull", history=None, push_now=True):
    folder = tmp_path / f"{name}_data"
    Store(folder).create(pull_data(history))
    env = make_env(folder=folder, name=name)
    if push_now:
        push(env)
    return env


@pytest.fixture
def penv(make_env, tmp_path):
    """Everything from today pushed once; Garmin and the plan agree."""
    return make_pull_env(make_env, tmp_path)


# ----------------------------------------------------------------------------- helpers
def dry(env, **body):
    r = env.post("/api/garmin/dry-run", dict({"action": "push"}, **body))
    assert r.status_code == 200, r.text
    return r.json()


def push(env):
    d = dry(env)
    r = env.client.post("/api/garmin/push", json={"dry_run_id": d["dry_run_id"]}, headers={"If-Match": env.etag()})
    assert r.status_code == 200, r.text
    return d, r.json()


def check(env, status=200, **body):
    r = env.post("/api/garmin/pull", body)
    assert r.status_code == status, r.text
    return r.json()


def apply(env, pull, actions=None, status=200, etag=None):
    """Apply ``pull`` with ``actions`` {entry id: action} (omitted rows: Keep); None = every proposed action."""
    if actions is None:
        decisions = [{"key": c["key"], "action": c["proposed"]} for c in pull["changes"]]
    else:
        keys = {c["entry"]: c["key"] for c in pull["changes"]}
        decisions = [{"key": keys[e], "action": a} for e, a in actions.items()]
    r = env.client.post("/api/garmin/pull/apply", json={"pull_id": pull["pull_id"], "decisions": decisions},
                        headers={"If-Match": etag or env.etag()})
    assert r.status_code == status, r.text
    return r.json()


def entry(env, eid):
    return next((e for e in env.calendar() if e["id"] == eid), None)


def item(env, eid):
    return entry(env, eid)["garmin"]["calendar_item_id"]


def row(pull, eid):
    return next(c for c in pull["changes"] if c["entry"] == eid)


def pending(env):
    return env.get("/api/garmin/status").json()["pending_changes"]


def nothing_to_do(d):
    c = d["counts"]
    return d["nothing_to_do"] and all(c[k] == 0 for k in ("create", "update", "schedule", "unschedule", "delete", "link"))


@pytest.fixture
def no_writes():
    """The check and the apply make no Garmin write call and read no workout details (D-W301): the calls are counted
    from here; the test calls ``no_writes()`` once its check and apply are done (a push dry run after them may read
    workout details)."""
    FakeGarmin.CALLS.clear()

    def done():
        assert FakeGarmin.writes() == {}
    return done


# ----------------------------------------------------------------------------- 1. classify (pure)
D = dt.date.fromisoformat


def L(sid, date, pushed=None, wid=1, item_id=None, report=True, slot=""):
    return GP.Linked(id=sid, date=D(date), pushed=D(pushed or date), workout_id=wid, item_id=item_id, report=report,
                     order=(date, slot, sid))


def I(iid, date, wid=1):
    return GP.Item(id=iid, date=D(date), workout_id=wid)


def by(cl, sid):
    m = cl.matches[sid]
    return (m.item.id if m.item else None, m.item.date.isoformat() if m.item else None, m.by)


def test_classify_by_item_then_by_workout_then_removed():
    links = [L("same", "2026-11-02", item_id=10), L("moved", "2026-11-03", item_id=11),
             L("newid", "2026-11-04", item_id=12), L("newid_moved", "2026-11-06", wid=2, item_id=13),
             L("noid", "2026-11-07", wid=3, item_id=None), L("gone", "2026-11-08", wid=4, item_id=14)]
    items = [I(10, "2026-11-02"), I(11, "2026-11-05"), I(20, "2026-11-04"), I(21, "2026-11-09", wid=2),
             I(22, "2026-11-07", wid=3), I(30, "2026-11-10", wid=5)]
    cl = GP.classify(links, items)
    assert by(cl, "same") == (10, "2026-11-02", "item")
    assert by(cl, "moved") == (11, "2026-11-05", "item")
    assert by(cl, "newid") == (20, "2026-11-04", "workout")          # same place, new id: no row, the link is refreshed
    assert by(cl, "newid_moved") == (21, "2026-11-09", "workout")
    assert by(cl, "noid") == (22, "2026-11-07", "workout")            # calendar_item_id null (a 429 stop, D-W143)
    assert by(cl, "gone") == (None, None, None)
    assert [i.id for i in cl.unclaimed] == [30]


def test_classify_doubles_of_one_workout_and_the_nearest_date():
    # two sessions of one workout on one day, one of them moved on Garmin with a new id: the other keeps its own item
    links = [L("am", "2026-11-05", item_id=40, slot="am"), L("pm", "2026-11-05", item_id=41, slot="pm"),
             L("far", "2026-11-20", item_id=42)]
    items = [I(40, "2026-11-05"), I(50, "2026-11-06"), I(51, "2026-11-19")]
    cl = GP.classify(links, items)
    assert by(cl, "am") == (40, "2026-11-05", "item")
    assert by(cl, "pm") == (50, "2026-11-06", "workout")              # the nearest free item of its workout
    assert by(cl, "far") == (51, "2026-11-19", "workout")
    assert cl.unclaimed == []


def test_classify_a_session_past_the_range_claims_its_own_item():
    # the item of a session beyond "to" is never taken by a session in range whose run was removed
    links = [L("in", "2026-11-05", item_id=60), L("beyond", "2026-12-30", item_id=61, report=False)]
    cl = GP.classify(links, [I(61, "2026-12-30")])
    assert by(cl, "beyond") == (61, "2026-12-30", "item") and by(cl, "in") == (None, None, None)
    assert cl.unclaimed == []


def test_range_defaults_and_limits(penv):
    ws = penv.state.store.workspace()
    today = D(TODAY)
    start, end = GP.pull_range(ws, today, None, None)
    assert start == D("2026-10-15") and end == D("2026-12-20")         # the last date on Garmin is later than +4 weeks
    assert GP.scan_range(start, end) == (D("2026-10-01"), D("2027-01-31"))
    assert check(penv, 422, **{"from": "2026-11-10", "to": "2026-11-01"})
    assert check(penv, 422, **{"from": "2026-01-01", "to": "2027-03-01"})        # more than 400 days


# ----------------------------------------------------------------------------- the check itself
def test_a_check_with_nothing_changed_writes_only_last_pull(penv, no_writes):
    before = penv.ws()
    p = check(penv)
    assert p["nothing_to_do"] and p["changes"] == [] and p["nothing_found"] is None
    assert p["counts"] == {"moved": 0, "removed": 0, "past": 0, "twice": 0, "garmin_only": 0, "not_on_garmin": 0}
    assert p["from"] == "2026-10-15" and p["to"] == "2026-12-20" and p["scanned_to"] == "2027-01-31"
    after = penv.ws()
    assert after["calendar"] == before["calendar"]
    assert after["garmin_sync"]["last_pull"] == p["checked_at"]
    assert penv.get("/api/garmin/status").json()["last_pull"] == p["checked_at"]
    log = penv.state.store._log[-1]
    assert (log.label, log.origin) == ("Garmin checked for changes", "system")     # saved, not undoable
    assert penv.get("/api/changes").json()["can_undo"] is False
    assert FakeGarmin.CALLS["get_scheduled_workouts"] == 4 and FakeGarmin.CALLS["get_workouts"] == 1
    no_writes()


def test_the_nothing_found_guard_proposes_keep(penv, no_writes):
    FakeGarmin.C.clear()                                     # another account: nothing the plan pushed is there
    FakeGarmin.W.clear()
    p = check(penv)
    n = len([e for e in penv.calendar() if e["garmin"]])
    assert p["nothing_found"] == {"count": n, "reason": "nothing_found", "months": ["2026-10", "2026-11", "2026-12"]}
    assert n >= 3
    assert {c["kind"] for c in p["changes"]} == {"removed"} and {c["proposed"] for c in p["changes"]} == {"keep"}
    assert all(c["workout_deleted"] for c in p["changes"])
    assert penv.ws()["garmin_sync"].get("account") is None     # the check never records the account
    no_writes()


def test_the_account_guard_answers_409_with_no_rows(penv, no_writes):
    gs = penv.ws()["garmin_sync"]
    gs["account"] = "alex.runner"
    penv.state.store.apply_change(ChangeOp("acct", [Patch(("garmin_sync",), None, gs)]), origin="system")
    FakeGarmin.display_name = "someone.else"
    r = penv.post("/api/garmin/pull", {})
    assert r.status_code == 409 and r.json()["detail"]["garmin"] == "account_mismatch"
    assert "changes" not in r.json() and not GS._pulls
    no_writes()


def test_a_429_on_the_second_month_keeps_no_pull(penv):
    FakeGarmin.fail_at("get_scheduled_workouts", 2)
    r = penv.post("/api/garmin/pull", {})
    assert r.status_code == 429 and r.json()["detail"]["garmin"] == "rate_limited"
    assert not GS._pulls and penv.ws()["garmin_sync"]["last_pull"] is None
    assert GS.progress() == {"active": False}


def test_busy_refuses_the_check_and_the_apply(penv):
    FakeGarmin.move_item(item(penv, "c_ga0002"), "2026-10-28")
    p = check(penv)
    assert GS._busy.acquire(blocking=False)
    try:
        assert penv.post("/api/garmin/pull", {}).status_code == 409
        r = apply(penv, p, status=409)
        assert r["detail"]["garmin"] == "busy"
    finally:
        GS._busy.release()
    apply(penv, p)                                           # the pull is still good once the lock is free


def test_the_ai_gets_no_access_to_the_pull(penv):
    h = {"X-Alex-Client": "mcp; Claude Desktop"}
    assert penv.client.post("/api/garmin/pull", json={}, headers=h).status_code == 403
    assert penv.client.post("/api/garmin/pull/apply", json={"pull_id": "x", "decisions": []},
                            headers=h).status_code == 403


# ----------------------------------------------------------------------------- 2. move, apply, push: nothing to do
@pytest.mark.parametrize("new_id", [False, True])
def test_moved_then_applied_then_push_has_nothing_to_do(penv, new_id, no_writes):
    FakeGarmin.move_item(item(penv, "c_ga0002"), "2026-10-28", new_id=new_id)
    p = check(penv)
    assert [(c["kind"], c["entry"], c["date"], c["garmin_date"], c["proposed"], c["matched_by"]) for c in p["changes"]] \
        == [("moved", "c_ga0002", "2026-10-27", "2026-10-28", "move", "workout" if new_id else "item")]
    c = p["changes"][0]
    assert c["choices"] == ["move", "keep"] and c["pushed_date"] == "2026-10-27" and c["name"] == "GA · 8 km"
    assert c["after"]["date"] == "2026-10-28" and c["before"]["date"] == "2026-10-27"
    assert p["counts"]["moved"] == 1 and p["weeks"] == [{"week_start": "2026-10-26", "km": 29.0}]
    res = apply(penv, p)
    assert res["moved"] == 1 and res["removed"] == 0 and res["kept"] == 0 and res["change_id"] and res["backup"]
    assert res["touched"] == ["c_ga0002"]
    e = entry(penv, "c_ga0002")
    assert e["date"] == "2026-10-28" and e["garmin"]["pushed_snapshot"]["date"] == "2026-10-28"
    assert e["garmin"]["calendar_item_id"] in FakeGarmin.C
    log = [(r.label, r.origin) for r in list(penv.state.store._log)[-2:]]
    assert log == [("Garmin links (changes from Garmin)", "system"), ("Changes from Garmin (1 moved)", "user")]
    assert penv.get("/api/changes").json()["undo_label"] == "Changes from Garmin (1 moved)"
    assert pending(penv) == 0
    no_writes()
    d = dry(penv)                                             # the real _plan_push against the fake account
    assert nothing_to_do(d), d["counts"]
    assert GS._pulls == {}                                    # one use


def test_zero_diff_on_the_sample_season(env, no_writes):
    """The same on a whole season: push four weeks, move one run on Garmin,
    check, apply, then the push dry run of the same weeks has nothing to do."""
    to = "2026-11-18"
    d = dry(env, to=to)
    r = env.client.post("/api/garmin/push", json={"dry_run_id": d["dry_run_id"]}, headers={"If-Match": env.etag()})
    assert r.status_code == 200, r.text
    live = [e for e in env.calendar() if e["garmin"] and e["date"] >= "2026-10-25"]
    s = live[0]
    free = env.free_dates("2026-10-26")[0]
    FakeGarmin.move_item(s["garmin"]["calendar_item_id"], free, new_id=True)
    FakeGarmin.CALLS.clear()
    p = check(env, to=to)
    assert [(c["entry"], c["garmin_date"]) for c in p["changes"]] == [(s["id"], free)]
    apply(env, p)
    no_writes()
    assert nothing_to_do(dry(env, to=to))


# ----------------------------------------------------------------------------- 3. removed
def test_removed_then_removed_from_the_plan(penv, no_writes):
    FakeGarmin.remove_item(item(penv, "c_ga0003"))
    p = check(penv)
    c = row(p, "c_ga0003")
    assert (c["kind"], c["proposed"], c["choices"], c["garmin_date"], c["workout_deleted"]) == \
        ("removed", "remove", ["remove", "keep"], None, False)
    assert c["after"] is None
    res = apply(penv, p)
    assert res["removed"] == 1 and entry(penv, "c_ga0003") is None
    no_writes()
    d = dry(penv)
    assert d["counts"]["schedule"] == 0 and d["counts"]["unschedule"] == 0 and d["counts"]["link"] == 0
    # GA 10 km is used by no session any more: the next push deletes it from the library (the push doing its job)
    assert [(x["op"], x["name"]) for x in d["rows"]] == [("delete", "ALEX · GA · 10 km")]


def test_removed_then_kept_comes_back_at_the_next_push(penv, no_writes):
    FakeGarmin.remove_item(item(penv, "c_ga0003"))
    p = check(penv)
    res = apply(penv, p, {"c_ga0003": "keep"})
    assert res["kept"] == 1 and res["change_id"] is None and res["links"] == 1
    assert entry(penv, "c_ga0003")["garmin"] is None and pending(penv) == 1
    no_writes()
    d = dry(penv)
    assert d["counts"]["schedule"] == 1 and d["counts"]["create"] == 0 and d["counts"]["unschedule"] == 0


def test_removed_with_its_workout_then_kept_uploads_it_again(penv, no_writes):
    wid = entry(penv, "c_ga0003")["garmin"]["workout_id"]
    FakeGarmin.remove_workout(wid)
    p = check(penv)
    c = row(p, "c_ga0003")
    assert c["kind"] == "removed" and c["workout_deleted"] is True
    apply(penv, p, {"c_ga0003": "keep"})
    no_writes()
    d = dry(penv)
    assert d["counts"]["create"] == 1 and d["counts"]["schedule"] == 1


# ----------------------------------------------------------------------------- 4. moved, keep
def test_moved_then_kept_the_push_moves_it_back(penv, no_writes):
    sid = item(penv, "c_ga0004")
    FakeGarmin.move_item(sid, "2026-11-04")
    p = check(penv)
    res = apply(penv, p, {"c_ga0004": "keep"})
    assert res["kept"] == 1 and res["change_id"] is None
    e = entry(penv, "c_ga0004")
    assert e["date"] == "2026-11-03" and e["garmin"]["pushed_snapshot"]["date"] == "2026-11-04"   # true to Garmin
    assert pending(penv) == 1
    no_writes()
    d = dry(penv)
    assert d["counts"]["unschedule"] == 1 and d["counts"]["schedule"] == 1
    assert [x["date"] for x in d["rows"] if x["op"] == "unschedule"] == ["2026-11-04"]
    assert [x["date"] for x in d["rows"] if x["op"] == "schedule"] == ["2026-11-03"]


# ----------------------------------------------------------------------------- 5. moved here and on Garmin
def test_moved_here_and_on_garmin(penv):
    r = penv.client.post("/api/calendar/bulk", json={"label": "drag", "ops": [{"op": "move", "id": "c_ga0004", "move_days": 1}]},
                         headers={"If-Match": penv.etag()})
    assert r.status_code == 200
    FakeGarmin.move_item(item(penv, "c_ga0004"), "2026-11-06")
    p = check(penv)
    c = row(p, "c_ga0004")
    assert c["notes"].get("both_moved") is True and c["proposed"] == "keep" and c["date"] == "2026-11-04"
    apply(penv, p, {"c_ga0004": "move"})
    assert entry(penv, "c_ga0004")["date"] == "2026-11-06"
    assert nothing_to_do(dry(penv))


def test_moved_here_and_to_the_same_day_on_garmin_is_no_row(penv):
    penv.client.post("/api/calendar/bulk", json={"label": "drag", "ops": [{"op": "move", "id": "c_ga0004", "move_days": 1}]},
                     headers={"If-Match": penv.etag()})
    FakeGarmin.move_item(item(penv, "c_ga0004"), "2026-11-04")
    p = check(penv)
    assert p["changes"] == [] and p["nothing_to_do"]


# ----------------------------------------------------------------------------- 6. past days
def test_past_days_are_information_only_and_a_move_onto_a_past_day_freezes(penv, clock):
    clock.set(2026, 10, 30)                                   # Oct 24, 27, 29 are past now (frozen by the next request)
    penv.calendar()
    assert entry(penv, "c_ga0002")["frozen"] is True
    past_link = copy.deepcopy(entry(penv, "c_ga0002")["garmin"])
    FakeGarmin.move_item(past_link["calendar_item_id"], "2026-10-28")
    FakeGarmin.remove_item(item(penv, "c_ga0003"))
    vo = entry(penv, "c_vo0001")                                 # Oct 31 (tomorrow): moved on Garmin onto Oct 26 (Q2)
    FakeGarmin.move_item(vo["garmin"]["calendar_item_id"], "2026-10-26", new_id=True)
    p = check(penv)
    assert [(x["kind"], x["entry"]) for x in p["info"]["past"]] == [("moved", "c_ga0002"), ("removed", "c_ga0003")]
    assert [c["entry"] for c in p["changes"]] == ["c_vo0001"]
    c = p["changes"][0]
    assert c["notes"].get("past_target") is True and c["proposed"] == "move"
    apply(penv, p)
    assert entry(penv, "c_ga0002")["garmin"] == past_link and entry(penv, "c_ga0002")["date"] == "2026-10-27"
    assert entry(penv, "c_ga0003")["garmin"] is not None
    e = entry(penv, "c_vo0001")
    assert e["date"] == "2026-10-26" and e["frozen"] is True
    snap = e["frozen_snapshot"]                                # what the watch had (architecture.md#frozen-past-days)
    assert snap["name"] == vo["garmin"]["pushed_snapshot"]["name"] and snap["hash"] == vo["garmin"]["pushed_hash"]


# ----------------------------------------------------------------------------- 7. on Garmin twice / only
def test_twice_and_garmin_only_are_information_rows_the_push_removes(penv, no_writes):
    FakeGarmin.copy_item(item(penv, "c_ga0004"), "2026-11-07")
    g = FakeGarmin()
    wid = g.upload_workout({"workoutName": "ALEX · Old tempo · 9 km", "description": ""})["workoutId"]
    g.schedule_workout(wid, "2026-11-10")
    FakeGarmin.CALLS.clear()
    p = check(penv)
    assert p["changes"] == [] and p["nothing_to_do"]
    assert [(x["kind"], x["date"], x["name"]) for x in p["info"]["twice"]] == [("twice", "2026-11-07", "GA · 8 km")]
    assert [(x["kind"], x["date"], x["name"]) for x in p["info"]["garmin_only"]] == \
        [("garmin_only", "2026-11-10", "Old tempo · 9 km")]
    assert p["counts"]["twice"] == 1 and p["counts"]["garmin_only"] == 1
    no_writes()
    d = dry(penv)
    assert sorted(x["date"] for x in d["rows"] if x["op"] == "unschedule") == ["2026-11-07", "2026-11-10"]


# ----------------------------------------------------------------------------- 8. a pace change
def test_a_move_across_a_pace_change_says_so_and_the_push_sends_the_new_paces(make_env, tmp_path):
    change = {"from": "2026-11-04", "run": {"paces": {"ga": "4:50", "vo2": "4:00"}}, "note": "faster"}
    env = make_pull_env(make_env, tmp_path, name="pace", history=[dict(change, applied=False)])
    FakeGarmin.move_item(item(env, "c_vo0001"), "2026-11-06")
    p = check(env)
    c = row(p, "c_vo0001")
    assert c["notes"].get("pace_change") == {"from": "2026-11-04"}
    apply(env, p)
    d = dry(env)
    assert d["counts"]["create"] + d["counts"]["update"] == 1 and not d["nothing_to_do"]


# ----------------------------------------------------------------------------- 9. the activity link (D-W300)
def link_activity(env, eid, day):
    e = entry(env, eid)
    e = {k: v for k, v in e.items() if k in {f for f in e}}
    e["actual"] = {"activity_id": 21000000001, "match": "manual", "start_time": f"{day}T06:41:12", "type": "running",
                   "distance_km": 8.0, "duration_s": 2700.0, "shift_days": 0}
    env.state.store.apply_change(ChangeOp("link", [Patch(("calendar", eid), None, e)]), origin="system")


@pytest.mark.parametrize("to, state", [("2026-11-06", "kept"), ("2026-11-10", "dropped")])
def test_a_move_keeps_or_drops_the_done_run(penv, to, state):
    link_activity(penv, "c_ga0004", "2026-11-03")
    FakeGarmin.move_item(item(penv, "c_ga0004"), to)
    p = check(penv)
    c = row(penv and p, "c_ga0004")
    assert c["notes"]["activity"] == {"state": state, "date": "2026-11-03"} and c["notes"]["has_activity"] is True
    # review 9: a move that would drop the done run's link isn't the default (data loss); a kept one still is
    assert c["proposed"] == ("move" if state == "kept" else "keep")
    apply(penv, p, {"c_ga0004": "move"})
    a = entry(penv, "c_ga0004").get("actual")
    if state == "kept":
        assert a["activity_id"] == 21000000001 and a["shift_days"] == -3
    else:
        assert a is None


def test_a_removed_run_with_a_done_run_proposes_keep(penv):
    link_activity(penv, "c_ga0004", "2026-11-03")
    FakeGarmin.remove_item(item(penv, "c_ga0004"))
    assert row(check(penv), "c_ga0004")["proposed"] == "keep"


# ----------------------------------------------------------------------------- 10. an applied plan
def test_applied_plan_a_moved_session_is_a_drag_and_a_removed_one_stays_off(make_env, tmp_path):
    a = make_pull_env(make_env, tmp_path, name="a")
    FakeGarmin.reset()
    b = make_pull_env(make_env, tmp_path, name="b")
    FakeGarmin.move_item(item(b, "c_q1w2e3"), "2026-11-26")
    FakeGarmin.remove_item(item(b, "c_7f3a9c01"))
    p = check(b)
    assert row(p, "c_q1w2e3")["plan"] == "10K in 4 weeks (sample)"
    apply(b, p)
    r = a.client.post("/api/calendar/bulk", json={"label": "drag", "ops": [{"op": "move", "id": "c_q1w2e3", "move_days": 1},
                                                                           {"op": "delete", "id": "c_7f3a9c01"}]},
                      headers={"If-Match": a.etag()})
    assert r.status_code == 200
    ea, eb = entry(a, "c_q1w2e3"), entry(b, "c_q1w2e3")
    assert eb["from_plan"] == ea["from_plan"] and eb["date"] == ea["date"] == "2026-11-26"
    pa = a.post("/api/calendar/instances/pi_01/preview-update-from-plan", {}).json()
    pb = b.post("/api/calendar/instances/pi_01/preview-update-from-plan", {}).json()
    assert pa == pb                                           # exactly what the same drag and delete give
    assert not [x for x in pb["rows"] if x["key"] == "pd_w1tue" and x["change"] == "added"]


def test_the_final_race_proposes_keep(penv):
    FakeGarmin.move_item(item(penv, "c_z9y8x7"), "2026-12-19")
    p = check(penv)
    c = row(p, "c_z9y8x7")
    assert c["notes"].get("final_race") is True and c["proposed"] == "keep"
    FakeGarmin.remove_item(c["calendar_item_id"])
    c = row(check(penv), "c_z9y8x7")
    assert c["kind"] == "removed" and c["proposed"] == "keep"


# ----------------------------------------------------------------------------- 11. undo / redo
def test_undo_restores_the_plan_and_the_links_stay_true(penv):
    FakeGarmin.move_item(item(penv, "c_ga0004"), "2026-11-04")
    FakeGarmin.remove_item(item(penv, "c_ga0003"))
    p = check(penv)
    res = apply(penv, p)
    assert (res["moved"], res["removed"]) == (1, 1)
    assert penv.get("/api/changes").json()["changes"][-1]["label"] == "Changes from Garmin (1 moved, 1 removed)"
    r = penv.client.post("/api/undo", headers={"If-Match": penv.etag()})
    assert r.status_code == 200, r.text
    ga4, ga3 = entry(penv, "c_ga0004"), entry(penv, "c_ga0003")
    assert ga4["date"] == "2026-11-03" and ga4["garmin"]["pushed_snapshot"]["date"] == "2026-11-04"
    assert ga3 is not None and ga3["garmin"] is None
    assert pending(penv) == 2
    d = dry(penv)
    assert d["counts"]["unschedule"] == 1 and d["counts"]["schedule"] == 2
    r = penv.client.post("/api/redo", headers={"If-Match": penv.etag()})
    assert r.status_code == 200, r.text
    assert entry(penv, "c_ga0004")["date"] == "2026-11-04" and entry(penv, "c_ga0003") is None
    assert nothing_to_do(dry(penv)) or dry(penv)["counts"]["delete"] == 1      # GA 10 km unused: the push deletes it


# ----------------------------------------------------------------------------- 12. refusals
def test_a_stale_pull_is_refused_and_nothing_is_written(penv, clock):
    FakeGarmin.move_item(item(penv, "c_ga0004"), "2026-11-04")
    p = check(penv)
    e = entry(penv, "c_ga0004")
    e["km"] = 9                                               # another version: the check is stale
    assert penv.put("/api/calendar/c_ga0004", e, headers={"If-Match": penv.etag()}).status_code == 200
    before = penv.ws()
    r = apply(penv, p, status=409)
    assert r["detail"]["garmin"] == "stale" and penv.ws() == before
    assert apply(penv, p, status=409)["detail"]["garmin"] == "stale"          # forgotten
    p = check(penv)                                                           # midnight
    clock.set(2026, 10, 23, 0, 5)
    assert apply(penv, p, status=409)["detail"]["garmin"] == "stale"
    p = check(penv)                                                           # a push since the check
    push(penv)
    assert apply(penv, p, status=409)["detail"]["garmin"] == "stale"


def test_a_second_apply_is_refused(penv):
    FakeGarmin.move_item(item(penv, "c_ga0004"), "2026-11-04")
    p = check(penv)
    apply(penv, p)
    assert apply(penv, p, status=409)["detail"]["garmin"] == "stale"


def test_bad_keys_and_actions_answer_422_and_keep_the_pull(penv):
    FakeGarmin.move_item(item(penv, "c_ga0004"), "2026-11-04")
    p = check(penv)
    key = p["changes"][0]["key"]
    for decisions in ([{"key": "moved:nope", "action": "move"}], [{"key": key, "action": "remove"}]):
        r = penv.client.post("/api/garmin/pull/apply", json={"pull_id": p["pull_id"], "decisions": decisions},
                             headers={"If-Match": penv.etag()})
        assert r.status_code == 422, r.text
    r = penv.client.post("/api/garmin/pull/apply", json={"pull_id": p["pull_id"], "decisions": [{"key": key, "accept": False}]},
                         headers={"If-Match": penv.etag()})
    assert r.status_code == 200 and r.json()["kept"] == 1 and entry(penv, "c_ga0004")["date"] == "2026-11-03"


def test_a_stale_etag_answers_409_and_keeps_the_pull(penv):
    FakeGarmin.move_item(item(penv, "c_ga0004"), "2026-11-04")
    p = check(penv)
    r = apply(penv, p, status=409, etag='"not-the-etag"')
    assert r["detail"].get("etag")
    apply(penv, p)


def test_read_only_the_check_works_and_the_apply_answers_423(penv, make_env):
    FakeGarmin.move_item(item(penv, "c_ga0004"), "2026-11-04")
    other = make_env(folder=penv.folder, name="ro", host="PC-B")           # the lock is held by the first window
    p = check(other)
    assert p["changes"] and other.ws()["garmin_sync"]["last_pull"] is None  # skipped: read-only
    r = other.client.post("/api/garmin/pull/apply", json={"pull_id": p["pull_id"], "decisions": []},
                          headers={"If-Match": other.etag()})
    assert r.status_code == 423, r.text


# --------------------------------------------------------------------------- 13. the push's safety net (sync.md#push)
def test_the_push_dry_run_says_runs_were_moved_or_removed_on_garmin(penv):
    FakeGarmin.move_item(item(penv, "c_ga0004"), "2026-11-04")
    FakeGarmin.remove_item(item(penv, "c_ga0003"))
    d = dry(penv)
    assert d["counts"]["garmin_changed"] == 2
    assert any("moved or removed on Garmin" in ln for ln in d["lines"])
    assert "garmin_changed" not in dry(penv, to="2026-10-26")["counts"]      # nothing changed in that range


def test_review8_a_run_moved_in_from_outside_the_push_range_is_not_promised_back(penv):
    FakeGarmin.move_item(item(penv, "c_z9y8x7"), "2026-11-04")    # Dec 20 → Nov 4: the push to Nov 10 takes it off
    d = dry(penv, to="2026-11-10")
    assert d["counts"]["garmin_changed"] == 1
    line = next(ln for ln in d["lines"] if "moved or removed on Garmin" in ln)
    assert "puts them back" not in line and "undoes that on Garmin" in line
    i18n = {k: json.loads((ROOT / "web" / "i18n" / f"{k}.json").read_text(encoding="utf-8")) for k in ("en", "fr")}
    for lang in i18n.values():
        for n in ("one", "other"):
            text = lang[f"sync.dry_run.garmin_changed.{n}"]
            assert "puts it back" not in text and "puts them back" not in text and "remet en place" not in text


def test_the_safety_net_ignores_an_edit_made_here(penv):
    r = penv.client.post("/api/calendar/bulk", json={"label": "drag", "ops": [{"op": "move", "id": "c_ga0004", "move_days": 1}]},
                         headers={"If-Match": penv.etag()})
    assert r.status_code == 200
    assert "garmin_changed" not in dry(penv)["counts"]


# ----------------------------------------------------------------------------- 14. an athlete switch
def test_an_athlete_switch_clears_the_pulls(tmp_path, clock):
    from athlete_env import AthleteEnv
    ae = AthleteEnv(tmp_path, clock)
    try:
        GS._pulls["p"] = object()
        assert ae.switch(ae.b).status_code == 200
        assert not GS._pulls
    finally:
        ae.close()


def test_check_and_apply_never_overlap(penv, monkeypatch):
    """One Garmin operation at a time: a check waiting on Garmin keeps an apply out (409 busy)."""
    FakeGarmin.move_item(item(penv, "c_ga0004"), "2026-11-04")
    p = check(penv)
    gate, inside = threading.Event(), threading.Event()
    real = FakeGarmin.get_workouts

    def slow(self, start, limit):
        inside.set()
        gate.wait(5)
        return real(self, start, limit)
    monkeypatch.setattr(FakeGarmin, "get_workouts", slow)
    out = {}
    t = threading.Thread(target=lambda: out.update(r=penv.post("/api/garmin/pull", {})))
    t.start()
    assert inside.wait(5)
    try:
        assert apply(penv, p, status=409)["detail"]["garmin"] == "busy"
    finally:
        gate.set()
        t.join(5)
    assert out["r"].status_code == 200


# ============================================================================= the WP16 review of WP18a (Dec 3, 2026)
def drag(env, eid, days):
    r = env.client.post("/api/calendar/bulk", json={"label": "drag", "ops": [{"op": "move", "id": eid, "move_days": days}]},
                        headers={"If-Match": env.etag()})
    assert r.status_code == 200, r.text


def test_review1_a_caught_up_run_whose_pushed_month_is_outside_the_range_is_not_removed(penv, clock):
    """A frozen missed run caught up (D-W88) keeps its link: Garmin still has it where it was pushed (Oct 24), a month
    the default range of Nov 14 doesn't cover. The scan reads it: no row, nothing deleted."""
    clock.set(2026, 11, 14)
    penv.calendar()
    r = penv.client.post("/api/calendar/c_ga0001/catch-up", json={"date": "2026-11-16"}, headers={"If-Match": penv.etag()})
    assert r.status_code == 200, r.text
    assert item(penv, "c_ga0001") in FakeGarmin.C
    p = check(penv)
    assert p["from"] == "2026-11-07" and "c_ga0001" not in [c["entry"] for c in p["changes"]]
    apply(penv, p)
    assert entry(penv, "c_ga0001")["date"] == "2026-11-16"
    d = dry(penv)
    assert "2026-11-16" in [x["date"] for x in d["rows"] if x["op"] == "schedule"]


def test_review1_a_custom_to_scans_the_months_where_its_sessions_were_pushed(penv):
    drag(penv, "c_l0c4lb01", -40)                    # Dec 5 dragged here to Oct 26; Garmin still has it on Dec 5
    p = check(penv, **{"from": "2026-10-22", "to": "2026-10-28"})
    assert p["scanned_to"] >= "2026-12-31"
    assert "c_l0c4lb01" not in [c["entry"] for c in p["changes"]]


def test_review1_the_scan_grows_only_within_the_limit(penv):
    ws = penv.state.store.workspace()
    start, end = D("2026-10-22"), D("2026-10-28")
    lo, hi = GP.cover_pushed(ws, start, end, *GP.scan_range(start, end))
    assert (lo, hi) == (D("2026-10-01"), D("2026-11-30"))        # nothing linked in the range was pushed elsewhere


def test_review2_an_empty_calendar_answer_is_the_nothing_found_guard(penv, no_writes):
    FakeGarmin.C.clear()                             # the calendar months answer nothing; the workouts are all there
    p = check(penv)
    assert p["nothing_found"]["reason"] == "nothing_found"
    assert {c["kind"] for c in p["changes"]} == {"removed"} and {c["proposed"] for c in p["changes"]} == {"keep"}
    no_writes()


def test_review2_a_month_that_comes_back_empty_proposes_keep(penv):
    for k in [k for k, v in FakeGarmin.C.items() if str(v["date"]).startswith("2026-11")]:
        del FakeGarmin.C[k]                          # November answered nothing; October and December are there
    p = check(penv)
    assert p["nothing_found"] == {"count": p["nothing_found"]["count"], "reason": "empty_months", "months": ["2026-11"]}
    removed = [c for c in p["changes"] if c["kind"] == "removed"]
    assert len(removed) >= 3 and {c["proposed"] for c in removed} == {"keep"}


def missed_and_moved_forward(env, clock):
    """Oct 27's run was missed; on Oct 28 the user moves it to Oct 30 on the watch."""
    clock.set(2026, 10, 28)
    env.calendar()
    before = entry(env, "c_ga0002")
    assert before["frozen"] is True
    FakeGarmin.move_item(before["garmin"]["calendar_item_id"], "2026-10-30")
    return before


def test_review3_a_missed_run_moved_forward_on_garmin_is_offered_the_catch_up(penv, clock, no_writes):
    before = missed_and_moved_forward(penv, clock)
    d = dry(penv)
    assert d["counts"].get("garmin_changed") == 1                # the safety net sees it (the push would take it off)
    FakeGarmin.CALLS.clear()
    p = check(penv)
    assert p["info"]["past"] == []
    c = row(p, "c_ga0002")
    assert (c["kind"], c["proposed"], c["garmin_date"], c["notes"]) == ("moved", "move", "2026-10-30", {"catch_up": True})
    assert c["after"]["date"] == "2026-10-30" and c["after"]["frozen"] is False
    apply(penv, p)
    no_writes()
    e = entry(penv, "c_ga0002")
    assert e["date"] == "2026-10-30" and e["frozen"] is False and e.get("frozen_snapshot") is None
    assert e["garmin"]["pushed_snapshot"]["date"] == "2026-10-30" and e["garmin"]["calendar_item_id"] in FakeGarmin.C
    assert nothing_to_do(dry(penv))
    assert penv.client.post("/api/undo", headers={"If-Match": penv.etag()}).status_code == 200
    e = entry(penv, "c_ga0002")
    assert e["date"] == before["date"] and e["frozen"] is True


def test_review3_a_missed_run_kept_stays_missed_and_its_link_is_untouched(penv, clock):
    before = missed_and_moved_forward(penv, clock)
    p = check(penv)
    res = apply(penv, p, {"c_ga0002": "keep"})
    assert res["kept"] == 1 and res["change_id"] is None
    e = entry(penv, "c_ga0002")
    assert e["frozen"] is True and e["date"] == "2026-10-27" and e["garmin"] == before["garmin"]   # D-W304
    d = dry(penv)
    assert [x["date"] for x in d["rows"] if x["op"] == "unschedule"] == ["2026-10-30"]


def test_review4_undo_of_a_delete_after_a_push_brings_the_session_back_without_its_link(penv):
    r = penv.client.delete("/api/calendar/c_ga0004", headers={"If-Match": penv.etag()})
    assert r.status_code == 200
    push(penv)                                       # Garmin takes its run off
    assert penv.client.post("/api/undo", headers={"If-Match": penv.etag()}).status_code == 200
    e = entry(penv, "c_ga0004")
    assert e is not None and e["garmin"] is None and pending(penv) == 1
    d = dry(penv)
    assert "garmin_changed" not in d["counts"] and d["counts"]["schedule"] == 1
    assert "c_ga0004" not in [c["entry"] for c in check(penv)["changes"]]
    assert penv.client.post("/api/redo", headers={"If-Match": penv.etag()}).status_code == 200
    assert entry(penv, "c_ga0004") is None


def test_review4_undo_of_a_delete_with_no_push_since_keeps_the_link(penv):
    link = entry(penv, "c_ga0004")["garmin"]
    penv.client.delete("/api/calendar/c_ga0004", headers={"If-Match": penv.etag()})
    assert penv.client.post("/api/undo", headers={"If-Match": penv.etag()}).status_code == 200
    assert entry(penv, "c_ga0004")["garmin"] == link and pending(penv) == 0


def test_review5_classify_marks_a_guess_between_sessions_of_one_workout():
    links = [L("a", "2026-11-03", item_id=None), L("b", "2026-11-05", item_id=70), L("c", "2026-11-09", wid=2),
             L("d", "2026-11-10", wid=3, item_id=80), L("e", "2026-11-12", wid=3, item_id=81)]
    cl = GP.classify(links, [I(90, "2026-11-04"), I(91, "2026-11-09", wid=2)])
    assert cl.matches["a"].ambiguous and cl.matches["b"].ambiguous            # two of workout 1 lost, one item free
    assert not cl.matches["c"].ambiguous and by(cl, "c") == (91, "2026-11-09", "workout")   # alone: no guess
    assert not cl.matches["d"].ambiguous and not cl.matches["e"].ambiguous   # both removed, no item to guess with


def lose_link_item(env, eid):
    e = copy.deepcopy(entry(env, eid))
    e["garmin"]["calendar_item_id"] = None
    env.state.store.apply_change(ChangeOp("x", [Patch(("calendar", eid), None, e)]), origin="system")


def test_review5_a_guessed_pairing_is_marked_kept_by_default_and_never_written(penv):
    # c_ga0004 (Nov 3) removed on Garmin, its item id unknown; c_ga0005 (Nov 5 am) moved to Nov 4 with a new id
    FakeGarmin.remove_item(item(penv, "c_ga0004"))
    lose_link_item(penv, "c_ga0004")
    link5 = entry(penv, "c_ga0005")["garmin"]
    FakeGarmin.move_item(link5["calendar_item_id"], "2026-11-04", new_id=True)
    p = check(penv)
    rows = {c["entry"]: c for c in p["changes"]}
    assert set(rows) == {"c_ga0004", "c_ga0005"}
    assert all(c["notes"].get("ambiguous") and c["proposed"] == "keep" for c in rows.values())
    apply(penv, p)
    assert entry(penv, "c_ga0004")["date"] == "2026-11-03" and entry(penv, "c_ga0005")["date"] == "2026-11-05"
    assert entry(penv, "c_ga0004")["garmin"]["calendar_item_id"] is None      # the guess was not written
    d = dry(penv)
    assert sorted(x["date"] for x in d["rows"] if x["op"] == "schedule") == ["2026-11-03", "2026-11-05"]
    assert [x["date"] for x in d["rows"] if x["op"] == "unschedule"] == ["2026-11-04"]


def test_review5_a_guess_on_the_pushed_date_is_not_claimed_silently(penv):
    FakeGarmin.remove_item(item(penv, "c_ga0004"))
    lose_link_item(penv, "c_ga0004")
    before = entry(penv, "c_ga0005")["garmin"]
    FakeGarmin.move_item(before["calendar_item_id"], "2026-11-05", new_id=True)      # re-id'd where it was
    p = check(penv)
    assert "c_ga0005" not in [c["entry"] for c in p["changes"]]
    assert row(p, "c_ga0004")["notes"].get("ambiguous") and row(p, "c_ga0004")["proposed"] == "keep"
    apply(penv, p)
    assert entry(penv, "c_ga0005")["garmin"] == before                         # no silent relink


def test_review6_a_run_linked_after_the_check_makes_it_stale(penv):
    FakeGarmin.move_item(item(penv, "c_ga0004"), "2026-11-10")
    p = check(penv)
    assert row(p, "c_ga0004")["proposed"] == "move"
    link_activity(penv, "c_ga0004", "2026-11-03")                # the move would now drop a done run
    r = apply(penv, p, status=409)
    assert r["detail"]["garmin"] == "stale" and entry(penv, "c_ga0004")["date"] == "2026-11-03"


def test_review6_the_final_race_changing_after_the_check_makes_it_stale(penv, monkeypatch):
    FakeGarmin.remove_item(item(penv, "c_z9y8x7"))
    p = check(penv)
    assert row(p, "c_z9y8x7")["proposed"] == "keep"              # the final race
    monkeypatch.setattr(GP, "_final_races", lambda ws: set())    # e.g. the applied plan changed meanwhile
    assert apply(penv, p, status=409)["detail"]["garmin"] == "stale"


def test_review2_one_removed_run_in_a_month_still_proposes_remove(penv):
    FakeGarmin.remove_item(item(penv, "c_ga0003"))
    p = check(penv)
    assert p["nothing_found"] is None and row(p, "c_ga0003")["proposed"] == "remove"
