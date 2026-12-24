"""Update an applied plan from its plan (D-W185, D-W186): saving a plan that is on the calendar
offers to update the calendar's future days, with a preview, as one undoable change.

- POST /api/calendar/instances/{id}/preview-update-from-plan (a read) and /update-from-plan (a write, If-Match);
- GET /api/calendar/instances answers plan_changed;
- fingerprints (plan_instances[].day_hashes) set on apply and update, filled on the next plan save for instances
  applied before them (D-W186), refreshed by save back with overwrite.

Runs on the sample season.
The env's clock says Oct 22, 2026."""
import datetime as dt

import pytest

from conftest import SAMPLE_MARATHON_DAYS

pytest.importorskip("fastapi")
pytest.importorskip("httpx")

D = dt.date.fromisoformat
TINY = {"id": "", "name": "Tiny update", "sport": "run", "weeks": 4, "anchor": "start", "week_labels": ["A", "B", "C", "D"],
        "days": [{"week": w, "weekday": wd, "workout": "wo_ga", "km": 8 + w} for w in (1, 2, 3, 4) for wd in ("Tue", "Sun")]}
RACE = {"id": "", "name": "Tiny race", "sport": "run", "weeks": 2, "anchor": "race",
        "days": [{"week": 1, "weekday": "Tue", "workout": "wo_ga", "km": 8}, {"week": 1, "weekday": "Sun", "workout": "wo_ga", "km": 14},
                 {"week": 2, "weekday": "Tue", "workout": "wo_ga", "km": 8},
                 {"week": 2, "weekday": "Sun", "workout": "wo_ga", "km": 10, "race": "final"}]}


def make(env, body, anchor_date, **kw):
    pid = env.post("/api/plans", body).json()["id"]
    r = env.post(f"/api/plans/{pid}/apply", {"anchor_date": anchor_date, "anchor": body["anchor"], **kw})
    assert r.status_code == 200, r.text
    return pid, r.json()["instance"]["id"]


def sessions(env, iid):
    return {e["from_plan"]["day"]: e for e in env.calendar() if e["from_plan"] and e["from_plan"]["instance"] == iid}


def day_id(env, pid, week, weekday):
    return next(d["id"] for d in env.get(f"/api/plans/{pid}").json()["days"] if (d["week"], d["weekday"]) == (week, weekday))


def edit_plan(env, pid, fn):
    plan = env.get(f"/api/plans/{pid}").json()
    fn(plan)
    r = env.put(f"/api/plans/{pid}", plan)
    assert r.status_code == 200, r.text
    return r.json()


def preview(env, iid, **body):
    r = env.post(f"/api/calendar/instances/{iid}/preview-update-from-plan", body)
    assert r.status_code == 200, r.text
    return r.json()


def update(env, iid, **body):
    return env.post(f"/api/calendar/instances/{iid}/update-from-plan", body)


def changed(env, iid):
    return next(r for r in env.get("/api/calendar/instances").json() if r["instance"]["id"] == iid)["plan_changed"]


def set_km(pid_day, km):
    def fn(plan):
        next(d for d in plan["days"] if d["id"] == pid_day)["km"] = km
    return fn


# ----------------------------------------------------------------------------- the basic round trip
def test_a_changed_day_is_previewed_updated_and_undone_and_keeps_its_garmin_link(env):
    pid, iid = make(env, TINY, "2028-01-03")
    assert changed(env, iid) is False and preview(env, iid)["up_to_date"] is True
    w2tue = day_id(env, pid, 2, "Tue")
    s = sessions(env, iid)[w2tue]
    # a session pushed to Garmin (a system change, as the push writes its link)
    from alex.store import ChangeOp, Patch
    link = {"workout_id": 11, "calendar_item_id": 22, "pushed_hash": "abcd1234", "pushed_at": "2027-12-01T08:00:00",
            "pushed_snapshot": {"date": s["date"], "name": "x", "steps": [], "extras": None}}
    env.state.require_store().apply_change(ChangeOp("push", [Patch(("calendar", s["id"]), None, {**s, "garmin": link})]), origin="system")
    tag = env.etag()
    edit_plan(env, pid, set_km(w2tue, 15))
    after_save = sessions(env, iid)
    assert after_save[w2tue]["km"] == 10                                     # saving alone never changes the calendar
    assert changed(env, iid) is True
    pv = preview(env, iid)
    assert pv["plan_changed"] and not pv["up_to_date"] and pv["counts"] == {"changed": 1, "moved": 0, "added": 0, "removed": 0, "edited": 0}
    (row,) = pv["rows"]
    assert (row["key"], row["change"], row["edited"], row["take"], row["entry_id"]) == (w2tue, "changed", False, True, s["id"])
    assert row["fields"] == {"km": [10, 15]} and row["date_before"] == row["date_after"] == s["date"]
    assert row["name_before"].endswith("10 km") and row["name_after"].endswith("15 km")
    # the preview is a read: no etag or change log change
    assert env.etag() != tag                                                  # (the plan save above)
    tag, log = env.etag(), env.get("/api/changes").json()
    preview(env, iid)
    assert env.etag() == tag and env.get("/api/changes").json() == log
    r = update(env, iid)
    assert r.status_code == 200, r.text
    assert r.json()["updated"] == [s["id"]] and r.json()["created"] == r.json()["deleted"] == []
    now = sessions(env, iid)[w2tue]
    assert now["km"] == 15 and now["id"] == s["id"] and now["garmin"] == link   # the link stays: the next push updates it
    assert changed(env, iid) is False and preview(env, iid)["up_to_date"] is True
    assert env.get("/api/changes").json()["changes"][-1]["label"] == "Update 'Tiny update' on the calendar from the plan"
    assert env.get("/api/backups").json()[0]["reason"] == "update plan"
    # one undo puts the session and the fingerprints back
    assert env.post("/api/undo").status_code == 200
    assert sessions(env, iid)[w2tue]["km"] == 10 and changed(env, iid) is True


def test_a_hand_edited_session_is_kept_unless_the_plans_version_is_taken(env):
    pid, iid = make(env, TINY, "2028-01-03")
    w1tue, w1sun, w3sun = day_id(env, pid, 1, "Tue"), day_id(env, pid, 1, "Sun"), day_id(env, pid, 3, "Sun")
    s = sessions(env, iid)
    for did, km in ((w1tue, 20), (w1sun, 21)):                                   # edited on the calendar
        assert env.put(f"/api/calendar/{s[did]['id']}", {**s[did], "km": km, "note": "mine"}).status_code == 200
    assert changed(env, iid) is False and preview(env, iid)["up_to_date"] is True     # a calendar edit is not a plan change

    def fn(plan):
        for d in plan["days"]:
            if d["id"] in (w1tue, w1sun, w3sun):
                d["km"] = 30
    edit_plan(env, pid, fn)
    pv = preview(env, iid)
    assert pv["counts"] == {"changed": 1, "moved": 0, "added": 0, "removed": 0, "edited": 2}
    rows = {r["key"]: r for r in pv["rows"]}
    assert rows[w1tue]["edited"] and not rows[w1tue]["take"] and not rows[w1tue]["base_unknown"]
    assert rows[w1tue]["fields"]["km"] == [20, 30] and rows[w1tue]["fields"]["note"] == ["mine", None]
    assert rows[w3sun]["change"] == "changed" and rows[w3sun]["take"]
    # "take the plan's" for one of them; the other keeps its edit (the default)
    pv = preview(env, iid, take_plan=[w1sun])
    assert {r["key"]: r["take"] for r in pv["rows"]} == {w1tue: False, w1sun: True, w3sun: True}
    assert update(env, iid, take_plan=[w1sun]).status_code == 200
    s = sessions(env, iid)
    assert (s[w1tue]["km"], s[w1tue]["note"]) == (20, "mine")
    assert (s[w1sun]["km"], s[w1sun]["note"]) == (30, None)
    assert s[w3sun]["km"] == 30
    assert changed(env, iid) is False and preview(env, iid)["up_to_date"] is True     # the kept edit isn't offered again


# ----------------------------------------------------------------------------- dates
def test_a_week_inserted_in_a_race_anchored_plan_moves_the_earlier_days_and_keeps_the_race(env):
    r = env.post("/api/plans/plan_marathon_16w/apply", {"anchor_date": "2028-08-20"})
    iid = r.json()["instance"]["id"]
    before = {e["id"]: e for e in sessions(env, iid).values()}
    final = next(e for e in before.values() if e["date"] == "2028-08-20")

    def insert_week_3(plan):
        for d in plan["days"]:
            if d["week"] >= 3:
                d["week"] += 1
        plan["weeks"] += 1
        plan["week_labels"] = plan["week_labels"][:2] + [None] + plan["week_labels"][2:]
        if plan.get("week_phases"):
            plan["week_phases"] = plan["week_phases"][:2] + [None] + plan["week_phases"][2:]
    edit_plan(env, "plan_marathon_16w", insert_week_3)
    early = {i for i, e in before.items() if e["from_plan"]["week"] <= 2}
    pv = preview(env, iid)
    assert pv["counts"] == {"changed": 0, "moved": len(early), "added": 0, "removed": 0, "edited": 0} and pv["conflicts"] == []
    assert all(D(r["date_before"]) - D(r["date_after"]) == dt.timedelta(days=7) for r in pv["rows"])
    assert update(env, iid).status_code == 200
    after = {e["id"]: e for e in sessions(env, iid).values()}
    assert set(after) == set(before)
    for i, e in before.items():
        want = D(e["date"]) - dt.timedelta(days=7) if i in early else D(e["date"])
        assert D(after[i]["date"]) == want, (e["from_plan"], e["date"], after[i]["date"])
        assert after[i]["from_plan"]["week"] == (e["from_plan"]["week"] if i in early else e["from_plan"]["week"] + 1)
        assert after[i]["workout"] == e["workout"] and after[i]["km"] == e["km"] and after[i]["week"] == e["week"]
    assert after[final["id"]]["date"] == "2028-08-20"
    row = next(x for x in env.get("/api/calendar/instances").json() if x["instance"]["id"] == iid)
    assert row["final_race_date"] == "2028-08-20" and row["plan_changed"] is False
    # D-W179 stays: a day shift still works from the applied plan's own sessions, with the usual shakeout conflict
    pv = env.post(f"/api/calendar/instances/{iid}/preview-shift", {"day_shift": -1}).json()
    assert pv["future_days_move"] == len(before) - 1 and pv["conflicts"] == []


def test_a_deleted_plan_day_removes_its_future_session_and_keeps_the_past_one(env):
    pid, iid = make(env, TINY, "2028-01-03")                                     # week 1 = Jan 3, 2028
    w1tue, w2tue, w3tue, w4sun = (day_id(env, pid, w, wd) for w, wd in ((1, "Tue"), (2, "Tue"), (3, "Tue"), (4, "Sun")))
    s = sessions(env, iid)
    env.clock.set(2028, 1, 10)                                                   # week 1 is past (and frozen)
    assert sessions(env, iid)[w1tue]["frozen"] is True

    def fn(plan):
        plan["days"] = [d for d in plan["days"] if d["id"] not in (w1tue, w3tue)]
        next(d for d in plan["days"] if d["id"] == w4sun)["km"] = 25
        next(d for d in plan["days"] if d["id"] == day_id(env, pid, 1, "Sun"))["km"] = 25     # a past day changed too
    edit_plan(env, pid, fn)
    pv = preview(env, iid)
    assert pv["counts"] == {"changed": 1, "moved": 0, "added": 0, "removed": 1, "edited": 0}
    assert {r["key"]: r["change"] for r in pv["rows"]} == {w3tue: "removed", w4sun: "changed"}
    assert pv["past_days_unchanged"] == 2 and pv["past_days_differ"] == 2       # counted, not listed
    assert update(env, iid).status_code == 200
    now = sessions(env, iid)
    assert w3tue not in now and now[w4sun]["km"] == 25
    assert now[w1tue] == {**s[w1tue], "frozen": True, "frozen_snapshot": now[w1tue]["frozen_snapshot"]}   # the past stays
    assert now[day_id(env, pid, 2, "Tue")]["km"] == s[w2tue]["km"]
    assert preview(env, iid)["up_to_date"] is True


def test_an_added_day_on_a_taken_date_is_a_conflict(env):
    pid, iid = make(env, TINY, "2028-01-03")
    hand = env.post("/api/calendar", {"id": "", "date": "2028-01-12", "sport": "run", "workout": "wo_ga", "km": 5}).json()

    def fn(plan):
        plan["days"].append({"week": 2, "weekday": "Wed", "workout": "wo_vo2", "km": 12})       # Jan 12
        plan["days"].append({"week": 3, "weekday": "Thu", "workout": "wo_ga", "km": 7})         # Jan 20, free
    edit_plan(env, pid, fn)
    wed, thu = day_id(env, pid, 2, "Wed"), day_id(env, pid, 3, "Thu")
    assert changed(env, iid) is True
    pv = preview(env, iid)
    assert pv["counts"]["added"] == 2
    assert [(c["key"], c["kind"], c["date"], c["existing"]["id"]) for c in pv["conflicts"]] == [(wed, "existing_entry", "2028-01-12", hand["id"])]
    r = update(env, iid)
    assert r.status_code == 422 and r.json()["detail"]["conflicts"][0]["key"] == wed
    r = update(env, iid, decisions=[{"conflict": wed, "action": "replace"}])
    assert r.status_code == 200, r.text
    assert hand["id"] in r.json()["deleted"] and len(r.json()["created"]) == 2
    now = sessions(env, iid)
    assert now[wed]["date"] == "2028-01-12" and now[wed]["workout"] == "wo_vo2" and now[thu]["date"] == "2028-01-20"
    assert now[wed]["from_plan"]["week"] == 2 and now[wed]["week"] == "B"
    assert not any(e["id"] == hand["id"] for e in env.calendar())
    # a day skipped by a decision stays off afterwards (like a day skipped when applying)
    edit_plan(env, pid, lambda plan: plan["days"].append({"week": 4, "weekday": "Wed", "workout": "wo_ga", "km": 6}))
    env.post("/api/calendar", {"id": "", "date": "2028-01-26", "sport": "run", "workout": "wo_ga", "km": 5})
    assert update(env, iid, on_conflict="skip").status_code == 200
    assert day_id(env, pid, 4, "Wed") not in sessions(env, iid) and preview(env, iid)["up_to_date"] is True


def test_an_added_day_on_the_final_race_day_needs_a_decision(env):
    pid, iid = make(env, RACE, "2028-06-11", day_shift=1)                        # Sun Jun 11; +1 moves the rest
    edit_plan(env, pid, lambda plan: plan["days"].append({"week": 2, "weekday": "Sat", "workout": "wo_ga", "km": 5}))
    sat = day_id(env, pid, 2, "Sat")
    pv = preview(env, iid)
    assert [(c["key"], c["kind"], c["date"]) for c in pv["conflicts"]] == [(sat, "on_race_day", "2028-06-11")]
    r = update(env, iid, on_conflict="skip")
    assert r.status_code == 422                                                  # never settled by a default
    r = update(env, iid, decisions=[{"conflict": sat, "action": "keep_original_day"}])
    assert r.status_code == 200, r.text
    assert sessions(env, iid)[sat]["date"] == "2028-06-10"
    inst = next(x for x in env.get("/api/calendar/instances").json() if x["instance"]["id"] == iid)["instance"]
    assert {"day": sat, "action": "keep_original_day", "date": None} in inst["overrides"]   # stored, so a later shift re-applies it


# ----------------------------------------------------------------------------- read-only, removed
def test_the_preview_works_read_only_and_the_update_is_refused(env, make_env):
    pid, iid = make(env, TINY, "2028-01-03")
    edit_plan(env, pid, set_km(day_id(env, pid, 1, "Tue"), 13))
    other = make_env(imported=False, name="data", host="PC-B", folder=env.folder)
    assert other.get("/api/workspace").json()["read_only"] is True
    pv = other.post(f"/api/calendar/instances/{iid}/preview-update-from-plan", {})
    assert pv.status_code == 200 and pv.json()["counts"]["changed"] == 1
    assert other.post(f"/api/calendar/instances/{iid}/update-from-plan", {}).status_code == 423
    assert next(r for r in other.get("/api/calendar/instances").json() if r["instance"]["id"] == iid)["plan_changed"] is True


def test_a_stale_etag_and_a_removed_instance_are_refused(env):
    pid, iid = make(env, TINY, "2028-01-03")
    edit_plan(env, pid, set_km(day_id(env, pid, 1, "Tue"), 13))
    r = env.post(f"/api/calendar/instances/{iid}/update-from-plan", {}, headers={"If-Match": "stale"})
    assert r.status_code == 409
    assert env.delete(f"/api/calendar/instances/{iid}").status_code == 200
    assert env.post(f"/api/calendar/instances/{iid}/preview-update-from-plan", {}).status_code == 404     # nothing left


def test_a_draft_plan_previews_but_doesnt_update(env):
    pid, iid = make(env, TINY, "2028-01-03")

    def fn(plan):
        set_km(day_id(env, pid, 1, "Tue"), 13)(plan)
        plan["draft"] = True
    edit_plan(env, pid, fn)
    pv = preview(env, iid)
    assert pv["counts"]["changed"] == 1 and "draft" in pv["error"]
    assert update(env, iid).status_code == 422


# ----------------------------------------------------------------------------- applied before the fingerprints (D-W186)
def test_sessions_applied_before_the_fingerprints(env):
    inst = env.instances()["Marathon in 16 weeks"]
    iid = inst["id"]
    assert inst.get("day_hashes") is None                                        # imported: no fingerprints
    s = [e for e in sessions(env, iid).values() if e["workout"] == "wo_ga"]
    hand, other = s[3], s[5]
    assert env.put(f"/api/calendar/{hand['id']}", {**hand, "km": hand["km"] + 2}).status_code == 200
    # nothing says whether the plan or a calendar edit made the difference: listed, kept by default, no "plan changed"
    pv = preview(env, iid)
    (row,) = pv["rows"]
    assert (row["key"], row["edited"], row["base_unknown"], row["take"]) == (hand["from_plan"]["day"], True, True, False)
    assert pv["plan_changed"] is False and changed(env, iid) is False
    # the next plan save records the plan as it was: from then on its changes are known, and the hand edit stays
    edit_plan(env, "plan_marathon_16w", set_km(other["from_plan"]["day"], other["km"] + 5))
    inst = env.instances()["Marathon in 16 weeks"]
    assert inst["day_hashes"] and len(inst["day_hashes"]) == SAMPLE_MARATHON_DAYS
    assert sessions(env, iid)[other["from_plan"]["day"]]["km"] == other["km"]   # sessions untouched by the save
    pv = preview(env, iid)
    assert [(r["key"], r["change"], r["edited"]) for r in pv["rows"]] == [(other["from_plan"]["day"], "changed", False)]
    assert changed(env, iid) is True
    # the plan save and the fingerprints are one change: one undo takes both back
    assert env.post("/api/undo").status_code == 200
    assert env.instances()["Marathon in 16 weeks"].get("day_hashes") is None
    assert env.post("/api/redo").status_code == 200
    assert update(env, iid).status_code == 200
    now = sessions(env, iid)
    assert now[other["from_plan"]["day"]]["km"] == other["km"] + 5 and now[hand["from_plan"]["day"]]["km"] == hand["km"] + 2
    assert preview(env, iid)["up_to_date"] is True


def test_save_back_with_overwrite_leaves_the_applied_plan_up_to_date(env):
    pid, iid = make(env, TINY, "2028-01-03")
    w2sun = day_id(env, pid, 2, "Sun")
    e = sessions(env, iid)[w2sun]
    assert env.put(f"/api/calendar/{e['id']}", {**e, "km": 19}).status_code == 200
    r = env.post(f"/api/plans/{pid}/save-from-instance", {"instance": iid, "mode": "overwrite", "confirm": True})
    assert r.status_code == 200
    assert changed(env, iid) is False and preview(env, iid)["up_to_date"] is True
    # a second applied plan of the same plan does see the change
    iid2 = env.post(f"/api/plans/{pid}/apply", {"anchor_date": "2029-01-01", "anchor": "start"}).json()["instance"]["id"]
    assert changed(env, iid2) is False
    edit_plan(env, pid, set_km(w2sun, 9))
    assert changed(env, iid) is True and changed(env, iid2) is True
    # and a later calendar edit of the saved-back session is a calendar edit, not a plan change
    assert update(env, iid).status_code == 200 and sessions(env, iid)[w2sun]["km"] == 9
