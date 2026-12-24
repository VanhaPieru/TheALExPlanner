"""Save back to plan: what the plan has and the calendar hasn't stays offered, a session that changed sport goes back
too, and a new plan is a plan of its own. Runs on the tracked fixture workspace. Clock: Oct 22, 2026."""
import pytest

pytest.importorskip("fastapi")

PLAN = "plan_10k_4w"


@pytest.fixture
def applied(wpd_env):
    """The plan applied to a free period; ``applied.iid`` is the applied plan's id."""
    r = wpd_env.post(f"/api/plans/{PLAN}/apply", {"anchor_date": "2027-03-28", "anchor": "race", "day_shift": 0})
    assert r.status_code == 200, r.text
    wpd_env.iid = r.json()["instance"]["id"]
    return wpd_env


def offered(env):
    r = env.post(f"/api/calendar/instances/{env.iid}/preview-update-from-plan", {})
    assert r.status_code == 200, r.text
    return {(x["key"], x["change"]) for x in r.json()["rows"]}


def session(env, day):
    return next(x for x in env.ws()["calendar"] if (x.get("from_plan") or {}).get("instance") == env.iid
                and x["from_plan"]["day"] == day)


def plan(env, pid=PLAN):
    return env.get(f"/api/plans/{pid}").json()


def edit(env, day, **fields):
    e = {**session(env, day), **fields}
    r = env.put(f"/api/calendar/{e['id']}", e)
    assert r.status_code == 200, r.text


def save_back(env, **body):
    r = env.post(f"/api/plans/{PLAN}/save-from-instance", {"instance": env.iid, "mode": "overwrite", "confirm": True, **body})
    assert r.status_code == 200, r.text
    return r.json()


# ----------------------------------------------------------------------------- the plan's own changes
@pytest.fixture
def two_plan_changes(applied):
    """After the plan was applied, Week 4 Sat gets another km, a day is added and a day is deleted in the plan."""
    p = plan(applied)
    next(d for d in p["days"] if d["id"] == "pd_w4sat")["km"] = 6
    p["days"] = [d for d in p["days"] if d["id"] != "pd_w1sun"]
    p["days"].append({"id": "pd_new1", "week": 3, "weekday": "Tue", "workout": "wo_ga", "km": 9})
    assert applied.put(f"/api/plans/{PLAN}", p).status_code == 200
    return applied


CHANGES = {("pd_w4sat", "changed"), ("pd_new1", "added"), ("pd_w1sun", "removed")}


def test_the_plan_s_own_changes_stay_offered_after_a_save_back(two_plan_changes):
    env = two_plan_changes
    assert offered(env) == CHANGES
    edit(env, "pd_w1thu", km=9)
    save_back(env, include=["pd_w1thu"])
    assert next(d for d in plan(env)["days"] if d["id"] == "pd_w1thu")["km"] == 9
    assert offered(env) == CHANGES                                          # and not the day just saved
    r = env.post(f"/api/calendar/instances/{env.iid}/update-from-plan", {})
    assert r.status_code == 200, r.text
    assert session(env, "pd_w4sat")["km"] == 6 and session(env, "pd_new1")["km"] == 9
    assert offered(env) == set()


def test_what_was_saved_back_is_not_offered(two_plan_changes):
    env = two_plan_changes
    save_back(env, include=["pd_w4sat"])                                    # the calendar's km wins over the plan's
    assert offered(env) == CHANGES - {("pd_w4sat", "changed")}


def test_a_day_saved_back_from_a_session_added_by_hand(applied):
    env = applied
    r = env.post("/api/calendar", {**session(env, "pd_w1thu"), "id": "", "from_plan": None, "km": 5, "slot": "pm"})
    assert r.status_code == 201, r.text
    save_back(env, include=[r.json()["id"]])
    assert offered(env) == set()
    edit(env, "pd_w1thu", km=12)
    p = plan(env)
    day = next(d for d in p["days"] if d.get("slot") == "pm")
    day["km"] = 7
    assert env.put(f"/api/plans/{PLAN}", p).status_code == 200
    assert offered(env) == {(day["id"], "changed")}


# ----------------------------------------------------------------------------- the sport of the session
def test_a_session_swapped_to_another_sport_goes_back_with_its_sport(applied):
    env = applied
    env.enable("bike")
    kind = next(t["key"] for t in env.ws()["types"] if t["sport"] == "bike")
    ride = env.post("/api/workouts", {"id": "", "name": "Easy ride", "sport": "bike", "type": kind, "name_pattern": "Easy ride",
                                      "blocks": [{"id": "b1", "kind": "step", "type": "Ride", "ends": "Fill", "share": 1}]}).json()["id"]
    e = session(env, "pd_w1thu")
    run = e["workout"]
    r = env.put(f"/api/calendar/{e['id']}", {**e, "workout": ride, "sport": "bike", "km": None, "duration": "1:00"})
    assert r.status_code == 200, r.text
    save_back(env, include=["pd_w1thu"])
    day = next(d for d in plan(env)["days"] if d["id"] == "pd_w1thu")
    assert (day["workout"], day.get("sport")) == (ride, "bike")
    r = env.put(f"/api/calendar/{e['id']}", {**session(env, "pd_w1thu"), "workout": run, "sport": "run", "km": 8,
                                                "duration": None})
    assert r.status_code == 200, r.text
    save_back(env, include=["pd_w1thu"])
    day = next(d for d in plan(env)["days"] if d["id"] == "pd_w1thu")
    assert (day["workout"], day.get("sport")) == (run, None)


@pytest.mark.parametrize("flag", ["archived", "draft"])
def test_a_new_plan_saved_from_an_archived_or_draft_plan_is_neither(applied, flag):
    env = applied
    assert env.put(f"/api/plans/{PLAN}", {**plan(env), flag: True}).status_code == 200
    r = env.post(f"/api/plans/{PLAN}/save-from-instance",
                 {"instance": env.iid, "mode": "new", "name": "Another", "confirm": True})
    assert r.status_code == 200, r.text
    assert not r.json()["plan"].get(flag) and plan(env).get(flag) is True


def test_a_new_plan_that_still_lacks_a_size_stays_a_draft(applied):
    env = applied
    p = plan(env)
    p["draft"] = True
    p["days"].append({"id": "pd_open1", "week": 2, "weekday": "Mon", "workout": p["days"][0]["workout"]})
    assert env.put(f"/api/plans/{PLAN}", p).status_code == 200
    r = env.post(f"/api/plans/{PLAN}/save-from-instance",
                 {"instance": env.iid, "mode": "new", "name": "Another", "confirm": True})
    assert r.status_code == 200, r.text
    assert r.json()["plan"]["draft"] is True
