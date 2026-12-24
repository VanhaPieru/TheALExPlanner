"""WP4: the calendar endpoints: CRUD, drag (date change), bulk, frozen days, revert, save as workout."""
import copy
import datetime as dt

import pytest

import fake_sport
from conftest import SAMPLE_DAYS
from alex import model as M
from alex.sports import get_sport  # noqa: E402

pytest.importorskip("fastapi")
pytest.importorskip("httpx")

SYSTEM = ("id", "frozen", "frozen_snapshot", "garmin")


def day(env, **extra):
    date = env.free_dates("2026-11-02")[0]
    return {"id": "", "date": date, "sport": "run", "workout": "wo_ga", "km": 9, **extra}


def future_entry(env, pred=lambda e: True):
    return next(e for e in env.calendar() if not e["frozen"] and e["date"] > "2026-10-22" and pred(e))


# ----------------------------------------------------------------------------- list, create, update, delete
def test_list_with_from_and_to_is_sorted_and_inclusive(env):
    rows = env.calendar(**{"from": "2026-11-01", "to": "2026-11-30"})
    assert rows and all("2026-11-01" <= e["date"] <= "2026-11-30" for e in rows)
    assert [e["date"] for e in rows] == sorted(e["date"] for e in rows)
    assert len(env.calendar()) == SAMPLE_DAYS
    assert env.calendar(**{"from": "2099-01-01"}) == []


def test_create_assigns_the_id_and_strips_system_fields(env):
    link = {"workout_id": 1, "calendar_item_id": 2, "pushed_hash": "a1b2c3d4", "pushed_at": "2026-10-20T08:00:00",
            "pushed_snapshot": {"date": "2026-11-02", "name": "x", "steps": []}}
    r = env.post("/api/calendar", day(env, garmin=link, frozen_snapshot=None))
    assert r.status_code == 201
    e = r.json()
    assert e["id"].startswith("c_") and len(e["id"]) == 10 and e["garmin"] is None and e["frozen"] is False
    assert e["overrides"] == {} and e["removed"] == [] and e["added"] == []
    assert env.get(f"/api/calendar/{e['id']}").json() == e
    assert r.headers["x-change-id"]
    # a copy never inherits a freeze either
    r = env.post("/api/calendar", day(env, date=env.free_dates("2026-11-20")[0], frozen=True))
    assert r.status_code == 201 and r.json()["frozen"] is False


def test_a_day_may_hold_several_sessions_doubles(env, monkeypatch):
    """WP10c (D-W188, amends D-W53): no limit on sessions per day, any sport; the date is still checked."""
    taken = future_entry(env)
    r = env.post("/api/calendar", day(env, date=taken["date"]))                          # a double, same sport
    assert r.status_code == 201 and r.json()["date"] == taken["date"] and r.json()["id"] != taken["id"]
    third = env.post("/api/calendar", day(env, date=taken["date"], slot="pm"))            # and a third, in the evening
    assert third.status_code == 201 and third.json()["slot"] == "pm"
    assert env.post("/api/calendar", day(env, date="2026-13-45")).status_code == 422
    assert env.post("/api/calendar", day(env, date="")).status_code == 422
    assert env.post("/api/calendar", day(env, date=taken["date"], slot="noon")).status_code == 422   # am / pm only
    assert env.get("/api/validate").json()["errors"] == 0                                 # no "one per day" rule
    swim = env.post("/api/calendar", day(env, date=taken["date"], sport="swim"))         # not one of the athlete's sports
    assert swim.status_code == 422 and "Profile > Sports" in swim.json()["error"]
    fake_sport.install(monkeypatch)
    env.enable("fake")
    assert env.post("/api/workouts", M.to_dict(fake_sport.drill_workout())).status_code == 201
    other = env.post("/api/calendar", day(env, date=taken["date"], sport="fake", workout="wo_fake", km=None,
                                              duration="1:00"))                             # another sport too
    assert other.status_code == 201, other.text
    on_day = [e for e in env.get(f"/api/calendar?from={taken['date']}&to={taken['date']}").json()]
    assert len(on_day) == 4 and on_day[-1]["id"] == third.json()["id"]                     # pm sorts last


def test_drag_a_day_to_another_date(env):
    e = future_entry(env)
    new_date = env.free_dates(e["date"])[0]
    moved = env.put(f"/api/calendar/{e['id']}", {**e, "date": new_date})
    assert moved.status_code == 200 and moved.json()["date"] == new_date and moved.json()["id"] == e["id"]
    other = future_entry(env, lambda x: x["id"] != e["id"])
    r = env.put(f"/api/calendar/{e['id']}", {**e, "date": other["date"]})                 # onto a day with a session
    assert r.status_code == 200 and r.json()["date"] == other["date"]                       # a double (D-W188)
    e = r.json()
    assert env.put(f"/api/calendar/{e['id']}", {**e, "id": "c_other"}).status_code == 422
    assert env.put("/api/calendar/c_nope", e).status_code == 404
    assert env.put(f"/api/calendar/{e['id']}", {**e, "date": new_date, "km": 12}).json()["km"] == 12


def test_edit_and_delete_then_undo_restore_the_file(env):
    before = env.file_bytes()
    e = future_entry(env)
    assert env.put(f"/api/calendar/{e['id']}", {**e, "note": "easy", "halfway": True}).status_code == 200
    assert env.delete(f"/api/calendar/{e['id']}").json() == {"deleted": e["id"]}
    assert env.get(f"/api/calendar/{e['id']}").status_code == 404
    assert env.post("/api/undo").status_code == 200 and env.post("/api/undo").status_code == 200
    assert env.file_bytes() == before


# ----------------------------------------------------------------------------- frozen past days (QoL-1)
def frozen_entry(env):
    return next(e for e in env.calendar() if e["frozen"])


def test_a_frozen_day_refuses_changes_but_takes_notes(env):
    f = frozen_entry(env)
    assert f["frozen_snapshot"]["name"].startswith("ALEX · ")
    r = env.put(f"/api/calendar/{f['id']}", {**f, "km": f["km"] + 1})
    assert r.status_code == 409 and "frozen" in r.json()["error"] and r.json()["issues"][0]["where"]["id"] == f["id"]
    assert env.put(f"/api/calendar/{f['id']}", {**f, "date": "2026-11-30"}).status_code == 409
    ok = env.put(f"/api/calendar/{f['id']}", {**f, "note": "felt good", "strength": "B"})
    assert ok.status_code == 200 and ok.json()["note"] == "felt good"
    assert env.delete(f"/api/calendar/{f['id']}").status_code == 409
    assert env.get(f"/api/calendar/{f['id']}").json()["km"] == f["km"]


def test_a_day_with_changes_that_froze_cannot_be_reverted(env):
    e = future_entry(env, lambda x: x["added"])
    env.clock.set(2027, 12, 1)                                       # long past: the next request freezes it
    assert env.get(f"/api/calendar/{e['id']}").json()["frozen"] is True
    r = env.post(f"/api/calendar/{e['id']}/revert-workout")
    assert r.status_code == 409 and "frozen" in r.json()["error"]
    assert env.get(f"/api/calendar/{e['id']}").json()["added"] == e["added"]


def test_frozen_day_save_as_workout_only_without_relink(env):
    f = frozen_entry(env)
    r = env.post(f"/api/calendar/{f['id']}/save-as-workout", {"name": "Old recovery", "relink": True})
    assert r.status_code == 409
    assert not any(w["name"] == "Old recovery" for w in env.ws()["workouts"])       # the whole change was refused
    r = env.post(f"/api/calendar/{f['id']}/save-as-workout", {"name": "Old recovery", "relink": False})
    assert r.status_code == 201 and r.json()["entry"] is None and r.json()["workout"]["id"] == "wo_old_recovery"


def test_unfreeze_is_its_own_undoable_action(env):
    f = frozen_entry(env)
    r = env.post(f"/api/calendar/{f['id']}/unfreeze")
    assert r.status_code == 200 and r.json()["frozen"] is False and r.json()["frozen_snapshot"] is None
    assert env.put(f"/api/calendar/{f['id']}", {**r.json(), "km": f["km"] + 1}).status_code == 200
    # the next freeze pass (a request after midnight) freezes it again with the current definitions
    env.clock.set(2026, 10, 23)
    assert env.get(f"/api/calendar/{f['id']}").json()["frozen"] is True


def test_the_freeze_pass_runs_at_the_first_request_after_midnight(env):
    e = future_entry(env)
    assert e["frozen"] is False and e["frozen_snapshot"] is None
    env.clock.set(2026, 11, 20)
    again = env.get(f"/api/calendar/{e['id']}").json()
    assert again["frozen"] is True and again["frozen_snapshot"]["km"] == e["km"]
    assert again["frozen_snapshot"]["name"].startswith("ALEX · ") and again["frozen_snapshot"]["steps"]
    later = future_entry(env) if False else next(x for x in env.calendar() if x["date"] >= "2026-11-20")
    assert later["frozen"] is False                                                # today is never frozen
    log = env.get("/api/changes").json()
    assert log["changes"][-1]["label"] == "Freeze past days" and log["can_undo"] is False   # system change: not undoable


# ----------------------------------------------------------------------------- bulk
def test_bulk_is_one_undoable_change(env):
    before = env.file_bytes()
    a = future_entry(env)
    b = future_entry(env, lambda x: x["date"] > a["date"])
    free = env.free_dates("2027-01-05", 2)
    ops = [{"op": "update", "id": a["id"], "fields": {"km": 14, "note": "bulk"}},
           {"op": "move", "id": b["id"], "move_days": 0 + 0},
           {"op": "create", "entry": day(env, date=free[0], km=7)},
           {"op": "create", "entry": day(env, date=free[1], km=8)},
           {"op": "delete", "id": future_entry(env, lambda x: x["date"] > b["date"])["id"]}]
    r = env.post("/api/calendar/bulk", {"label": "Mixed edit", "ops": ops})
    assert r.status_code == 200
    res = r.json()
    assert len(res["created"]) == 2 and res["updated"] == [a["id"]] and len(res["deleted"]) == 1 and res["refused"] == []
    assert env.get(f"/api/calendar/{a['id']}").json()["km"] == 14
    log = env.get("/api/changes").json()
    assert [c["label"] for c in log["changes"]] == ["Mixed edit"]
    assert env.post("/api/undo").status_code == 200
    assert env.file_bytes() == before


def test_bulk_dry_run_previews_and_changes_nothing(env):
    before = env.file_bytes()
    a = future_entry(env)
    r = env.post("/api/calendar/bulk", {"label": "x", "dry_run": True,
                                        "ops": [{"op": "update", "id": a["id"], "fields": {"km": 21}}]})
    assert r.status_code == 200 and r.json()["preview"] == [
        {"kind": "calendar", "id": a["id"], "change": "changed", "fields": {"km": [a["km"], 21.0]}}]
    assert env.file_bytes() == before and env.get("/api/changes").json()["changes"] == []


def test_bulk_skips_frozen_and_unknown_entries_and_reports_them(env):
    f = frozen_entry(env)
    a = future_entry(env)
    r = env.post("/api/calendar/bulk", {"label": "x", "ops": [
        {"op": "update", "id": f["id"], "fields": {"km": 1}}, {"op": "delete", "id": f["id"]},
        {"op": "delete", "id": "c_nope"}, {"op": "update", "id": a["id"], "fields": {"km": 15}}]})
    res = r.json()
    assert r.status_code == 200 and res["updated"] == [a["id"]] and res["deleted"] == []
    msgs = [i["message"] for i in res["refused"]]
    assert len(msgs) == 3 and sum("frozen" in m for m in msgs) == 2 and any("c_nope" in m for m in msgs)
    assert env.get(f"/api/calendar/{f['id']}").json()["km"] == f["km"]


def test_bulk_moves_and_copies_onto_a_day_with_a_session(env):
    """WP10c (D-W188): a bulk may leave several sessions on one day (copy / paste just adds)."""
    a = future_entry(env)
    b = future_entry(env, lambda x: x["date"] > a["date"])
    r = env.post("/api/calendar/bulk", {"label": "x", "ops": [{"op": "update", "id": a["id"], "fields": {"date": b["date"]}},
                                                              {"op": "create", "entry": {**b, "id": "", "slot": "am"}}]})
    assert r.status_code == 200 and len(r.json()["created"]) == 1
    assert len([e for e in env.calendar() if e["date"] == b["date"]]) == 3
    assert env.post("/api/undo").status_code == 200
    # a swap still works
    r = env.post("/api/calendar/bulk", {"label": "swap", "ops": [
        {"op": "update", "id": a["id"], "fields": {"date": b["date"]}},
        {"op": "update", "id": b["id"], "fields": {"date": a["date"]}}]})
    assert r.status_code == 200 and sorted(r.json()["updated"]) == sorted([a["id"], b["id"]])
    assert env.get(f"/api/calendar/{a['id']}").json()["date"] == b["date"]


def test_a_big_bulk_change_is_backed_up_first(env):
    rows = [e for e in env.calendar() if not e["frozen"] and e["date"] > "2026-10-22"][:25]
    r = env.post("/api/calendar/bulk", {"label": "Scale km", "ops": [
        {"op": "update", "id": e["id"], "fields": {"km": e["km"] + 1}} for e in rows]})
    assert r.status_code == 200 and len(r.json()["updated"]) == 25
    assert env.get("/api/backups").json()[0]["reason"] == "bulk change"


def test_bulk_find_and_replace_a_halfway_flag(env):
    """QoL-10 shape: change one field on many days as one change."""
    rows = [e for e in env.calendar() if e["workout"] == "wo_mlr" and not e["frozen"]]
    assert rows
    r = env.post("/api/calendar/bulk", {"label": "MLR halfway off", "ops": [
        {"op": "update", "id": e["id"], "fields": {"halfway": False}} for e in rows]})
    assert r.status_code == 200 and all(env.get(f"/api/calendar/{e['id']}").json()["halfway"] is False for e in rows)


# ----------------------------------------------------------------------------- revert and save as workout (v8)
def preview_of(env, e):
    keys = ("workout", "km", "overrides", "removed", "added", "local_blocks", "halfway")
    return env.post("/api/preview/workout", {k: e[k] for k in keys if k in e}).json()


def test_revert_to_the_library_workout(env):
    e = future_entry(env, lambda x: x["added"])
    assert env.get(f"/api/calendar/{e['id']}").json()["added"]
    assert preview_of(env, e)["extras"] != ""
    r = env.post(f"/api/calendar/{e['id']}/revert-workout")
    assert r.status_code == 200
    reverted = r.json()
    assert reverted["added"] == [] and reverted["overrides"] == {} and reverted["removed"] == []
    assert reverted["local_blocks"] is None and reverted["km"] == e["km"] and reverted["strength"] == e["strength"]
    assert preview_of(env, reverted)["extras"] == ""
    assert env.post("/api/undo").status_code == 200                               # undo restores the day
    assert env.get(f"/api/calendar/{e['id']}").json()["added"] == e["added"]
    assert env.post("/api/calendar/c_nope/revert-workout").status_code == 404


def test_save_this_day_as_a_new_workout_and_relink(env):
    before = env.file_bytes()
    e = future_entry(env, lambda x: x["workout"] == "wo_ga" and x["added"])
    old = preview_of(env, e)
    r = env.post(f"/api/calendar/{e['id']}/save-as-workout", {"name": "GA with 6 strides"})
    assert r.status_code == 201
    wo, entry = r.json()["workout"], r.json()["entry"]
    assert wo["id"] == "wo_ga_with_6_strides" and wo["name_pattern"].startswith("GA with 6 strides{extras}")
    ids = [b["id"] for b in wo["blocks"]]
    assert len(ids) == len(set(ids)) and not any(i.startswith("d") for i in ids), "added blocks get library ids (b…)"
    assert any(b["kind"] == "set" for b in wo["blocks"]) and wo["type"] == "general_aerobic"
    assert entry["workout"] == wo["id"] and entry["overrides"] == {} and entry["added"] == [] and entry["km"] == e["km"]
    new = preview_of(env, entry)
    assert new["extras"] == "" and new["name"] == "ALEX · GA with 6 strides · %g km" % e["km"]
    strip = lambda p: [(s["text"], round(s["km"], 3)) for s in p["steps"]]
    assert strip(new) == strip(old), "the saved workout builds exactly the steps the edited day had"
    assert new["hash"] == old["hash"] or new["garmin_payload"]["workoutSegments"] == old["garmin_payload"]["workoutSegments"]
    # one change: undo takes the workout away and restores the day
    assert env.post("/api/undo").status_code == 200 and env.file_bytes() == before


def test_save_as_workout_without_relink_keeps_the_day_and_checks_the_id(env):
    e = future_entry(env, lambda x: x["added"])
    r = env.post(f"/api/calendar/{e['id']}/save-as-workout", {"name": "Copy", "id": "wo_copy", "relink": False})
    assert r.status_code == 201 and r.json()["entry"] is None
    assert env.get(f"/api/calendar/{e['id']}").json()["added"] == e["added"]
    assert env.post(f"/api/calendar/{e['id']}/save-as-workout", {"name": "Copy", "id": "wo_copy"}).status_code == 409
    assert env.post(f"/api/calendar/{e['id']}/save-as-workout", {"name": "  "}).status_code == 422
    assert env.post(f"/api/calendar/{e['id']}/save-as-workout", {"name": "x", "id": "WO bad"}).status_code == 422


def test_a_day_local_order_is_saved_in_its_own_order(env):
    e = future_entry(env, lambda x: x["workout"] == "wo_ga")
    wo = next(w for w in env.ws()["workouts"] if w["id"] == "wo_ga")
    reordered = copy.deepcopy(wo["blocks"])[::-1]
    r = env.put(f"/api/calendar/{e['id']}", {**e, "overrides": {}, "removed": [], "added": [], "local_blocks": reordered})
    assert r.status_code == 200 and r.json()["local_blocks"]
    saved = env.post(f"/api/calendar/{e['id']}/save-as-workout", {"name": "GA backwards"}).json()
    assert [b["id"] for b in saved["workout"]["blocks"]] == [b["id"] for b in reordered]
    assert saved["entry"]["local_blocks"] is None                                    # the order now lives in the library


# ----------------------------------------------------------------------------- phase 1 fix pack (Oct 28, 2026): frozen days and past dates
D = dt.date.fromisoformat


def free_past_date(env, before="2026-10-21"):
    taken = {e["date"] for e in env.calendar()}
    d = D(before)
    while d.isoformat() in taken:
        d -= dt.timedelta(days=1)
    return d.isoformat()


def new_entry(env, date, workout="wo_ga", km=8, **kw):
    return {"id": "", "date": date, "sport": "run", "workout": workout, "km": km, "overrides": {}, "removed": [],
            "added": [], "local_blocks": None, "strength": None, "note": None, "halfway": None, "week": None,
            "phase": None, "from_plan": None, "garmin": None, "frozen": False, "custom_steps": None, "actual": None, **kw}


def lengthen_ga_warm_up(env, km=2.0):
    wo = env.get("/api/workouts/wo_ga").json()
    wo["blocks"][0]["km"] = km                                   # b1: Warm-up, Distance 1 km
    assert env.put("/api/workouts/wo_ga", wo).status_code == 200


def test_save_as_workout_on_a_frozen_day_uses_its_snapshot(env):
    past = free_past_date(env)
    e = env.post("/api/calendar", new_entry(env, past, workout="wo_ga", km=8)).json()
    lengthen_ga_warm_up(env, 3.0)
    r = env.post(f"/api/calendar/{e['id']}/save-as-workout", {"name": "GA as it was", "relink": False})
    assert r.status_code == 201, r.text
    blocks = r.json()["workout"]["blocks"]
    assert blocks[0]["type"] == "Warm-up" and blocks[0]["ends"] == "Distance" and blocks[0]["km"] == 1.0   # not 3 km
    assert blocks[0]["target"] != "none"                          # the zone that sends exactly that target today
    errors = [i for i in env.get("/api/validate").json()["issues"] if i["severity"] == "error"]
    assert errors == [], (errors, blocks)
    # unchanged library: the engine's own blocks (ids and fills kept)
    past2 = free_past_date(env, past)
    e2 = env.post("/api/calendar", new_entry(env, past2, workout="wo_ga", km=8)).json()
    r = env.post(f"/api/calendar/{e2['id']}/save-as-workout", {"name": "GA again", "relink": False})
    assert [b["ends"] for b in r.json()["workout"]["blocks"]] == ["Distance", "Fill", "Distance"]


def test_a_day_created_or_dragged_onto_a_past_date_is_frozen_at_once(env):
    past = free_past_date(env)
    r = env.post("/api/calendar", new_entry(env, past))
    assert r.status_code == 201
    e = r.json()
    assert e["frozen"] is True and e["frozen_snapshot"]["name"] == "ALEX · GA · 8 km" and e["frozen_snapshot"]["hash"]
    assert env.delete(f"/api/calendar/{e['id']}").status_code == 409                  # history, like any past day
    assert env.post("/api/undo").status_code == 200                                    # undoing the create removes it
    assert env.get(f"/api/calendar/{e['id']}").status_code == 404
    assert env.post("/api/redo").status_code == 200 and env.get(f"/api/calendar/{e['id']}").json()["frozen"]
    fut = next(x for x in env.calendar() if x["date"] > "2026-10-28" and not x["frozen"])
    past2 = free_past_date(env, past)
    r = env.put(f"/api/calendar/{fut['id']}", {**fut, "date": past2})
    assert r.status_code == 200 and r.json()["frozen"] and r.json()["frozen_snapshot"]["km"] == fut["km"]
    past3 = free_past_date(env, past2)
    past4 = free_past_date(env, (D(past3) - dt.timedelta(days=1)).isoformat())
    fut2 = next(x for x in env.calendar() if x["date"] > "2026-11-01" and not x["frozen"])
    b = env.post("/api/calendar/bulk", {"label": "Move", "ops": [
        {"op": "create", "entry": new_entry(env, past3, km=6)},
        {"op": "move", "id": fut2["id"], "move_days": (D(past4) - D(fut2["date"])).days}]})
    assert b.status_code == 200, b.text
    assert all(env.get(f"/api/calendar/{i}").json()["frozen"] for i in b.json()["created"] + b.json()["updated"])
    # a past day that can't be built is refused (its snapshot is what stays)
    bad = new_entry(env, free_past_date(env, "2026-09-30"), km=None)
    assert env.post("/api/calendar", bad).status_code == 422


# ----------------------------------------------------------------------------- phase 1 fix pack 2 (Oct 29, 2026): Unfreeze is its own action, undo / redo and the freeze, the export warning (on workspace_wpd.json)
WPD_DAY = "c_q1w2e3"            # 2026-11-25, wo_ga 8 km, unfrozen, from plan pi_01 (plan day pd_w1thu)


WPD_PAST = "c_3k9x2m"           # 2026-11-01, frozen, pushed


def wpd_entry(wpd_env, eid):
    return wpd_env.get(f"/api/calendar/{eid}").json()


def wpd_new_entry(date, workout="wo_ga", km=8, **kw):
    return {"id": "", "date": date, "sport": "run", "workout": workout, "km": km, "overrides": {}, "removed": [],
            "added": [], "local_blocks": None, "strength": None, "note": None, "halfway": None, "week": None,
            "phase": None, "from_plan": None, "garmin": None, "frozen": False, "custom_steps": None, "actual": None, **kw}


def wpd_midnight(wpd_env, y, mo, d):
    """The clock passes wpd_midnight; the UI's lock poll runs the freeze pass."""
    wpd_env.clock.set(y, mo, d, 0, 5)
    assert wpd_env.get("/api/lock").status_code == 200


def test_a_stale_write_never_unfreezes_a_day_that_froze_overnight(wpd_env):
    tag = wpd_env.etag()
    day = wpd_entry(wpd_env, WPD_DAY)                                           # what a tab opened yesterday still holds
    wpd_midnight(wpd_env, 2026, 11, 26)
    frozen = wpd_entry(wpd_env, WPD_DAY)
    assert frozen["frozen"] is True
    r = wpd_env.put(f"/api/calendar/{WPD_DAY}", {**day, "note": "felt good"}, headers={"If-Match": tag})
    after = wpd_entry(wpd_env, WPD_DAY)
    assert r.status_code == 200 and after["note"] == "felt good"
    assert after["frozen"] is True and after["frozen_snapshot"] == frozen["frozen_snapshot"]
    # a body that says frozen: false (or drops the snapshot) is ignored, whatever else it carries
    r = wpd_env.put(f"/api/calendar/{WPD_DAY}", {**after, "frozen": False, "frozen_snapshot": None, "note": "again"})
    again = wpd_entry(wpd_env, WPD_DAY)
    assert r.status_code == 200 and again["note"] == "again"
    assert again["frozen"] is True and again["frozen_snapshot"] == frozen["frozen_snapshot"]
    # the stale tab's km change is refused as always
    assert wpd_env.put(f"/api/calendar/{WPD_DAY}", {**day, "km": 9}).status_code == 409


def test_unfreeze_is_an_explicit_undoable_action(wpd_env):
    f = wpd_entry(wpd_env, WPD_PAST)
    assert f["frozen"] is True
    before = wpd_env.file_bytes()
    r = wpd_env.post(f"/api/calendar/{WPD_PAST}/unfreeze")
    assert r.status_code == 200 and r.json()["frozen"] is False and r.json().get("frozen_snapshot") is None
    assert wpd_env.get("/api/changes").json()["undo_label"].startswith("Unfreeze workout")
    assert wpd_env.post("/api/undo").status_code == 200
    back = wpd_entry(wpd_env, WPD_PAST)
    assert back["frozen"] is True and back["frozen_snapshot"] == f["frozen_snapshot"] and wpd_env.file_bytes() == before
    assert wpd_env.post("/api/redo").status_code == 200 and wpd_entry(wpd_env, WPD_PAST)["frozen"] is False
    # a day that isn't frozen is returned as it is, nothing is saved; an unknown day is 404
    tag = wpd_env.etag()
    r = wpd_env.post(f"/api/calendar/{WPD_DAY}/unfreeze")
    assert r.status_code == 200 and r.json() == wpd_entry(wpd_env, WPD_DAY) and wpd_env.etag() == tag
    assert wpd_env.post("/api/calendar/c_nope/unfreeze").status_code == 404


def test_the_server_computes_the_snapshot_whatever_the_client_sends(wpd_env):
    wpd_env.clock.set(2026, 11, 26, 9, 0)
    wpd_env.get("/api/workspace")                                         # the freeze pass
    e = wpd_entry(wpd_env, WPD_PAST)
    assert e["frozen"]
    fake = {**e["frozen_snapshot"], "name": "ALEX · Marathon PR · 42.2 km", "km": 42.2}
    # an unfrozen past day (the Unfreeze action): a PUT can't put a snapshot of the client's making on it
    wpd_env.post(f"/api/calendar/{WPD_PAST}/unfreeze")
    u = wpd_entry(wpd_env, WPD_PAST)
    r = wpd_env.put(f"/api/calendar/{WPD_PAST}", {**u, "frozen": True, "frozen_snapshot": fake})
    assert r.status_code == 200
    after = wpd_entry(wpd_env, WPD_PAST)
    assert after["frozen"] is False and after.get("frozen_snapshot") is None
    wk = wpd_env.get("/api/weeks", params={"from": "2026-10-26", "to": "2026-11-01"}).json()
    assert wk[0]["km"] != 42.2
    # the next freeze pass computes it
    wpd_midnight(wpd_env, 2026, 11, 27)
    done = wpd_entry(wpd_env, WPD_PAST)
    assert done["frozen"] is True and done["frozen_snapshot"]["name"] != fake["name"]
    assert done["frozen_snapshot"]["km"] == after["km"]
    # a day created on a past date with a snapshot of the client's making gets the server's
    date = wpd_env.free_dates("2026-10-01")[0]
    r = wpd_env.post("/api/calendar", wpd_new_entry(date, frozen=True, frozen_snapshot=fake))
    made = r.json()
    assert r.status_code == 201 and made["frozen"] is True and made["frozen_snapshot"]["name"] == "ALEX · GA · 8 km"
    # and a drag onto a past date
    fut = wpd_entry(wpd_env, "c_z9y8x7")
    assert fut["frozen"] is False
    date2 = wpd_env.free_dates("2026-10-02")[0]
    r = wpd_env.put("/api/calendar/c_z9y8x7", {**fut, "date": date2, "frozen": True, "frozen_snapshot": fake})
    moved = r.json()
    assert r.status_code == 200 and moved["frozen"] is True and moved["frozen_snapshot"]["name"] != fake["name"]


def test_undoing_a_note_edit_after_the_day_froze_keeps_it_frozen(wpd_env):
    day = wpd_entry(wpd_env, WPD_DAY)
    assert wpd_env.put(f"/api/calendar/{WPD_DAY}", {**day, "note": "plan: easy"}).status_code == 200
    wpd_midnight(wpd_env, 2026, 11, 26)
    frozen = wpd_entry(wpd_env, WPD_DAY)
    assert frozen["frozen"] is True
    r = wpd_env.post("/api/undo")
    after = wpd_entry(wpd_env, WPD_DAY)
    assert r.status_code == 200 and after["note"] is None                      # the note edit is undone (D-W71)
    assert after["frozen"] is True and after["frozen_snapshot"] == frozen["frozen_snapshot"]


def test_undoing_a_km_change_after_the_day_froze_is_still_refused(wpd_env):
    day = wpd_entry(wpd_env, WPD_DAY)
    assert wpd_env.put(f"/api/calendar/{WPD_DAY}", {**day, "km": 9}).status_code == 200
    wpd_midnight(wpd_env, 2026, 11, 26)
    r = wpd_env.post("/api/undo")
    after = wpd_entry(wpd_env, WPD_DAY)
    assert r.status_code == 409 and "frozen" in r.json()["error"]
    assert after["km"] == 9 and after["frozen"] is True


def test_undo_and_redo_freeze_a_day_put_on_a_date_that_has_become_past(wpd_env):
    r = wpd_env.post("/api/calendar", wpd_new_entry("2026-10-23"))                       # tomorrow: not frozen
    assert r.status_code == 201 and r.json()["frozen"] is False
    eid = r.json()["id"]
    assert wpd_env.post("/api/undo").status_code == 200
    wpd_midnight(wpd_env, 2026, 10, 24)                                                  # 10-23 is past now
    r = wpd_env.post("/api/redo")
    e = wpd_entry(wpd_env, eid)
    assert r.status_code == 200 and e["date"] == "2026-10-23"
    assert e["frozen"] is True and e["frozen_snapshot"]["name"] == "ALEX · GA · 8 km"
    assert r.json()["touched"]["calendar"] == [eid] and r.json()["etag"] == wpd_env.etag()
    assert r.headers["etag"] == wpd_env.etag()
    wpd_env.clock.set(2026, 10, 24, 18, 0)
    wpd_env.get("/api/lock")
    assert wpd_entry(wpd_env, eid)["frozen"] is True
    # a drag onto a past date and its undo / redo (the day comes back unfrozen on its future date, then frozen again)
    fut = wpd_entry(wpd_env, WPD_DAY)
    assert wpd_env.put(f"/api/calendar/{WPD_DAY}", {**fut, "date": "2026-10-20"}).json()["frozen"] is True
    assert wpd_env.post("/api/undo").status_code == 200
    back = wpd_entry(wpd_env, WPD_DAY)
    assert back["date"] == fut["date"] and back["frozen"] is False
    assert wpd_env.post("/api/redo").status_code == 200
    again = wpd_entry(wpd_env, WPD_DAY)
    assert again["date"] == "2026-10-20" and again["frozen"] is True and again["frozen_snapshot"]


def test_a_past_day_the_user_unfroze_stays_unfrozen_when_an_edit_of_it_is_undone(wpd_env):
    wpd_env.clock.set(2026, 11, 26, 9, 0)
    wpd_env.get("/api/workspace")
    f = wpd_entry(wpd_env, WPD_PAST)
    assert f["frozen"]
    wpd_env.post(f"/api/calendar/{WPD_PAST}/unfreeze")
    u = wpd_entry(wpd_env, WPD_PAST)
    assert wpd_env.put(f"/api/calendar/{WPD_PAST}", {**u, "km": u["km"] + 1}).status_code == 200
    assert wpd_env.post("/api/undo").status_code == 200
    e = wpd_entry(wpd_env, WPD_PAST)
    assert e["km"] == u["km"] and e["frozen"] is False and e.get("frozen_snapshot") is None


def test_undo_redo_restore_and_reload_send_the_export_warning(wpd_env, monkeypatch):
    s = wpd_env.get("/api/settings").json()
    assert wpd_env.put("/api/settings", {**s, "ics_auto_export": True}).status_code == 200
    day = wpd_entry(wpd_env, WPD_DAY)
    assert wpd_env.put(f"/api/calendar/{WPD_DAY}", {**day, "note": "a"}).status_code == 200
    from alex import exports
    monkeypatch.setattr(exports, "ics_text", lambda *a, **k: (_ for _ in ()).throw(OSError("disk full")))
    for call in (lambda: wpd_env.post("/api/undo"), lambda: wpd_env.post("/api/redo")):
        r = call()
        assert r.status_code == 200 and "disk full" in r.headers["x-alex-warning"]
    name = wpd_env.state.require_store().backup("with the export on")        # the restored workspace has the export on
    r = wpd_env.post(f"/api/backups/{name}/restore")
    assert r.status_code == 200 and "disk full" in r.headers["x-alex-warning"]
    r = wpd_env.post("/api/workspace/reload")
    assert r.status_code == 200 and "disk full" in r.headers["x-alex-warning"]
    # no warning once the export works again
    monkeypatch.undo()
    day = wpd_entry(wpd_env, WPD_DAY)
    assert "x-alex-warning" not in wpd_env.put(f"/api/calendar/{WPD_DAY}", {**day, "note": "b"}).headers
    assert "x-alex-warning" not in wpd_env.post("/api/undo").headers


# ----------------------------------------------------------------------------- pre-gate data pack (Nov 2, 2026): a session's mandatory fields (D-W93)
def entry_body(date, workout="wo_ga", km=8, **kw):
    return {"id": "", "date": date, "sport": "run", "workout": workout, "km": km, "overrides": {}, "removed": [],
            "added": [], "local_blocks": None, "strength": None, "note": None, "halfway": None, "week": None,
            "phase": None, "from_plan": None, "garmin": None, "frozen": False, "custom_steps": None, "actual": None, **kw}


def test_a_session_without_its_mandatory_fields_is_refused(env):
    sport = get_sport("run")
    assert sport.mandatory_session_fields() == ("km",) and sport.mandatory_day_fields() == ("km",)
    day = env.free_dates("2028-05-01")[0]
    r = env.post("/api/calendar", entry_body(day, km=None))
    assert r.status_code == 422
    (i,) = r.json()["issues"]
    assert (i["where"]["kind"], i["where"]["field"], i["severity"]) == ("calendar", "km", "error") and "Total km missing" in i["message"]
    assert env.post("/api/calendar", entry_body(day)).status_code == 201
    cur = next(e for e in env.calendar() if e["date"] == day)
    assert env.put(f"/api/calendar/{cur['id']}", {**cur, "km": None}).status_code == 422          # PUT
    other = env.free_dates("2028-05-02")[0]
    bulk = {"label": "x", "ops": [{"op": "create", "entry": entry_body(other, km=None)}]}
    r = env.post("/api/calendar/bulk", bulk)
    assert r.status_code == 422 and r.json()["issues"][0]["where"]["field"] == "km"
    bulk = {"label": "x", "ops": [{"op": "update", "id": cur["id"], "fields": {"km": None}}]}
    assert env.post("/api/calendar/bulk", bulk).status_code == 422
    assert not [e for e in env.calendar() if e["date"] == other] and next(e for e in env.calendar() if e["id"] == cur["id"])["km"] == 8
