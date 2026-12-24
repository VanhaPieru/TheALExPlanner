"""WP17 M3b, back end (docs/data-model.md#sessions-days-and-weeks): the "+ strength" texts of the days become strength
sessions.

The preview, the conversion as one undoable change, the past left alone, plans and applied plans, and what is refused."""
import datetime as dt
import json

import pytest

from test_wp17_strength import senv, strength_ws  # noqa: F401
from test_wp17_strength_garmin import ok, run_session

from alex import model as M
from alex import phases

PHASES = [{"key": "A", "phase": "Base", "how_often": "2x/week", "notes": "add load slowly"},
          {"key": "B", "phase": "Heavy"}]


def add_run(env, date, key=None, **kw):
    e = run_session(env, date)
    if key or kw:
        e = ok(env.put(f"/api/calendar/{e['id']}", {**e, "strength": key, **kw}))
    return e


def day(week, weekday, workout_id, key=None, **kw):
    return {"week": week, "weekday": weekday, "workout": workout_id, "km": 5, **({"strength": key} if key else {}), **kw}


@pytest.fixture
def cenv(senv):
    ok(senv.put("/api/strength-phases", PHASES))
    return senv


@pytest.fixture
def applied(cenv):
    """A two-week run plan with phases on three days, applied from Monday Nov 2 (today is Oct 22)."""
    wid = run_session(cenv, "2026-12-20")["workout"]
    plan = ok(cenv.post("/api/plans", {"id": "", "name": "Block", "sport": "run", "weeks": 2, "anchor": "start",
                                       "week_labels": ["Base 1", "Base 2"], "days": [
                                           day(1, "Tue", wid, "A"), day(1, "Fri", wid, "B", slot="pm"), day(2, "Tue", wid, "A"),
                                           day(2, "Sun", wid)]}), 201)
    ok(cenv.post(f"/api/plans/{plan['id']}/apply", {"anchor_date": "2026-11-02", "anchor": "start"}))
    cenv.plan = plan["id"]
    return cenv


def preview(env):
    return ok(env.get("/api/strength-phases/conversion"))


def convert(env, workouts, plans=(), code=200):
    return ok(env.post("/api/strength-phases/convert", {"workouts": workouts, "plans": list(plans)}), code)


def offers(env):
    """What "Update from plan" would change on the applied plan."""
    (inst,) = ok(env.get("/api/calendar/instances"))
    out = ok(env.post(f"/api/calendar/instances/{inst['instance']['id']}/preview-update-from-plan", {}))
    return out


def test_the_preview_lists_keys_sessions_and_plan_days(applied):
    etag = applied.etag()
    add_run(applied, "2026-10-26", "B")
    p = preview(applied)
    assert p["available"] is True and {w["name"] for w in p["workouts"]} == {"Strength A", "Circuit"}
    a, b = p["phases"]
    assert (a["key"], a["phase"], a["notes"], a["sessions"], a["plan_days"]) == ("A", "Base", "add load slowly", 2, 2)
    assert (b["key"], b["sessions"], b["plan_days"]) == ("B", 2, 1)
    assert [(s["date"], s["key"]) for s in p["sessions"]] == [
        ("2026-10-26", "B"), ("2026-11-03", "A"), ("2026-11-06", "B"), ("2026-11-10", "A")]
    assert p["sessions"][0]["name"].startswith("ALEX · Easy")
    (plan,) = p["plans"]
    assert plan["applied"] and [(d["week"], d["weekday"], d["key"]) for d in plan["days"]] == [
        (1, "Tue", "A"), (1, "Fri", "B"), (2, "Tue", "A")]
    assert etag != applied.etag() and preview(applied) == p


def test_a_conversion_is_one_change_after_each_run_and_undo_takes_it_back(applied):
    before = json.loads(applied.file_bytes())
    out = convert(applied, {"A": applied.wid["Strength A"], "B": None})
    assert out == {"sessions": 2, "plans": [], "plan_days": 0}
    on = [e for e in applied.calendar() if e["date"] == "2026-11-03"]
    assert [e["sport"] for e in on] == ["run", "strength"] and on[0]["strength"] is None
    assert on[1]["workout"] == applied.wid["Strength A"] and on[1]["from_plan"] is None and on[1]["week"] == "Base 1"
    (kept,) = [e for e in applied.calendar() if e["date"] == "2026-11-06"]
    assert kept["strength"] == "B"
    assert [p["key"] for p in preview(applied)["phases"]] == ["A", "B"]           # the plan still has A
    ws = json.loads(applied.file_bytes())
    assert ws["strength_phases"] == before["strength_phases"] and ws["plans"] == before["plans"]
    assert applied.get("/api/validate").status_code == 200
    ok(applied.post("/api/undo"))
    assert json.loads(applied.file_bytes())["calendar"] == before["calendar"]


def test_the_runs_garmin_version_does_not_change(cenv):
    e = add_run(cenv, "2026-11-02", "A")

    def version():
        return next(x["hash"] for x in ok(cenv.get("/api/calendar", params={"resolved": "true"})) if x["id"] == e["id"])
    before = version()
    convert(cenv, {"A": cenv.wid["Strength A"]})
    assert version() == before


def test_past_and_frozen_days_keep_their_text(cenv, clock):
    past, today, later = (add_run(cenv, d, "A") for d in ("2026-10-24", "2026-10-26", "2026-10-28"))
    clock.set(2026, 10, 26)
    out = convert(cenv, {"A": cenv.wid["Strength A"]})
    assert out["sessions"] == 2
    entries = {e["id"]: e for e in cenv.calendar()}
    assert entries[past["id"]]["frozen"] and entries[past["id"]]["strength"] == "A"
    assert entries[today["id"]]["strength"] is None and entries[later["id"]]["strength"] is None
    assert sorted(e["date"] for e in entries.values() if e["sport"] == "strength") == ["2026-10-26", "2026-10-28"]


def test_a_converted_plan_and_its_applied_sessions_stay_together(applied):
    quiet = offers(applied)
    out = convert(applied, {"A": applied.wid["Strength A"], "B": applied.wid["Circuit"]}, [applied.plan])
    assert out == {"sessions": 3, "plans": [applied.plan], "plan_days": 3}
    plan = ok(applied.get(f"/api/plans/{applied.plan}"))
    assert [(d["week"], d["weekday"], d.get("slot"), d.get("sport") or "run") for d in plan["days"]] == [
        (1, "Tue", None, "run"), (1, "Tue", None, "strength"), (1, "Fri", "pm", "run"), (1, "Fri", "pm", "strength"),
        (2, "Tue", None, "run"), (2, "Tue", None, "strength"), (2, "Sun", None, "run")]
    assert not any(d.get("strength") for d in plan["days"])
    days = {d["id"] for d in plan["days"]}
    new = [e for e in applied.calendar() if e["sport"] == "strength"]
    assert len(new) == 3 and all(e["from_plan"]["day"] in days for e in new)
    assert [e["slot"] for e in sorted(new, key=lambda e: e["date"])] == [None, "pm", None]       # the run's
    after = offers(applied)
    assert quiet["up_to_date"] and after["up_to_date"], after["counts"]
    assert preview(applied)["phases"] == [] and preview(applied)["sessions"] == []
    ok(applied.post("/api/undo"))
    assert offers(applied) == quiet and len(preview(applied)["sessions"]) == 3


@pytest.mark.parametrize("shift", [-2, 0, 1])
def test_a_phase_on_the_final_race_of_a_shifted_plan_leaves_nothing_to_offer(cenv, shift):
    """The final race never moves with the day shift, its new plan day would: that session belongs to no plan day."""
    wid = run_session(cenv, "2026-12-20")["workout"]
    plan = ok(cenv.post("/api/plans", {"id": "", "name": "Race", "sport": "run", "weeks": 2, "anchor": "race",
                                       "week_labels": ["a", "b"], "days": [
                                           day(1, "Tue", wid, "A"), day(2, "Tue", wid, "A"),
                                           day(2, "Sun", wid, "A", race="final")]}), 201)
    ok(cenv.post(f"/api/plans/{plan['id']}/apply", {"anchor_date": "2026-11-15", "anchor": "race", "day_shift": shift}))
    out = convert(cenv, {"A": cenv.wid["Strength A"]}, [plan["id"]])
    assert out["sessions"] == out["plan_days"] == 3
    after = offers(cenv)
    assert after["up_to_date"] and not after["conflicts"], after["counts"]
    (race,) = [e for e in cenv.calendar() if e["date"] == "2026-11-15" and e["sport"] == "strength"]
    assert (race["from_plan"] is None) is (shift != 0)


def test_a_frozen_session_is_left_alone_whatever_its_date():
    """A clock set back: a frozen day can lie ahead of today."""
    ws = strength_ws()
    ws.workouts.append(M.Workout(id="wo_easy", name="Easy", sport="run"))
    ws.calendar = [M.CalendarEntry(id=f"c_{n}", date="2027-03-01", sport="run", workout="wo_easy", km=5, strength="A",
                                   frozen=frozen) for n, frozen in enumerate((True, False))]
    today = dt.date(2027, 2, 1)
    assert [s["id"] for s in phases.preview(ws, today)["sessions"]] == ["c_1"]
    patches, out = phases.convert(ws, {"A": "wo_a"}, [], today)
    assert out["sessions"] == 1 and ("calendar", "c_0") not in [tuple(p.path) for p in patches]


def test_a_plan_changed_since_it_was_applied_is_still_offered(applied):
    plan = ok(applied.get(f"/api/plans/{applied.plan}"))
    plan["days"][0]["km"] = 8
    ok(applied.put(f"/api/plans/{applied.plan}", plan))
    was = offers(applied)["counts"]
    convert(applied, {"A": applied.wid["Strength A"]}, [applied.plan])
    now = offers(applied)["counts"]
    assert was["changed"] == now["changed"] == 1 and now["added"] == now["removed"] == now["edited"] == 0


@pytest.mark.parametrize("body, code, message", [
    ({"workouts": {"A": "nope"}}, 404, "ops.not_found"), ({"workouts": {}}, 422, "phases.nothing"),
    ({"workouts": {"Z": "strength"}}, 422, "phases.nothing"), ({"workouts": {"A": "run"}}, 422, "phases.not_strength"),
    ({"workouts": {"A": "strength"}, "plans": ["nope"]}, 404, "ops.not_found"),
])
def test_what_is_refused(cenv, body, code, message):
    e = add_run(cenv, "2026-11-02", "A")
    ids = {"strength": cenv.wid["Strength A"], "run": e["workout"]}
    etag = cenv.etag()
    r = cenv.post("/api/strength-phases/convert", {**body, "workouts": {k: ids.get(v, v)
                                                                        for k, v in body["workouts"].items()}})
    assert (r.status_code, r.json()["code"]) == (code, message) and cenv.etag() == etag


def test_without_strength_there_is_nothing_to_choose(env):
    p = preview(env)
    assert p["available"] is False and p["workouts"] == []
    assert p["sessions"], "the test plan has phases ahead"
    r = env.post("/api/strength-phases/convert", {"workouts": {p["phases"][0]["key"]: "x"}})
    assert (r.status_code, r.json()["code"]) == (422, "phases.not_enabled")
