"""WP4: plans on the calendar: from-calendar, preview-apply, apply, day shift (final race fixed, D-W47), move, remove,
save back to the plan, save a plan day as a workout; conflicts (race day, existing entries, the future-only rule)."""
import copy
import datetime as dt
import json
import re

import pytest
from alex import model as M  # noqa: E402
from alex.validate import validate  # noqa: E402
from conftest import ROOT, SAMPLE_MARATHON_DAYS, wpd_data  # noqa: E402

pytest.importorskip("fastapi")
pytest.importorskip("httpx")

D = dt.date.fromisoformat
SCHEMA_FILE = ROOT / "docs" / "schema" / "workspace.schema.json"
WEEKDAYS = ("Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun")


def of_instance(env, name):
    inst = env.instances()[name]
    return inst, [e for e in env.calendar() if e["from_plan"] and e["from_plan"]["instance"] == inst["id"]]


def comparable(e):
    d = {k: v for k, v in e.items() if k not in ("id", "frozen", "frozen_snapshot", "garmin")}
    d["from_plan"] = {k: v for k, v in e["from_plan"].items() if k != "instance"}
    return d


def pos(e):
    return (e["from_plan"]["week"], e["from_plan"]["weekday"])


def key(env, plan, week, weekday):
    """A conflict key: the plan day's id (D-W67)."""
    return next(d["id"] for d in env.get(f"/api/plans/{plan}").json()["days"] if (d["week"], d["weekday"]) == (week, weekday))


def preview(env, plan, anchor_date, anchor="race", day_shift=0):
    r = env.post(f"/api/plans/{plan}/preview-apply", {"anchor_date": anchor_date, "anchor": anchor, "day_shift": day_shift})
    assert r.status_code == 200, r.text
    return r.json()


def apply(env, plan, anchor_date, anchor="race", day_shift=0, on_conflict="ask", decisions=()):
    return env.post(f"/api/plans/{plan}/apply", {"anchor_date": anchor_date, "anchor": anchor, "day_shift": day_shift,
                                                 "on_conflict": on_conflict, "decisions": list(decisions)})


TINY = {"id": "", "name": "Tiny4", "sport": "run", "weeks": 4, "anchor": "start", "week_labels": ["A", "B", "C", "D"],
        "days": [{"week": w, "weekday": wd, "workout": "wo_ga", "km": 8 + w} for w in (1, 2, 3, 4) for wd in ("Tue", "Thu")]}


# ----------------------------------------------------------------------------- apply: anchors, notes, reproduction
def test_dropping_the_marathon_plan_on_its_date_reproduces_todays_runs(env):
    inst, before = of_instance(env, "Marathon in 16 weeks")
    assert len(before) == SAMPLE_MARATHON_DAYS
    assert env.delete(f"/api/calendar/instances/{inst['id']}").status_code == 200
    assert not [e for e in env.calendar() if e["from_plan"] and e["from_plan"]["plan"] == "plan_marathon_16w"]
    pv = preview(env, "plan_marathon_16w", "2027-08-15")
    assert len(pv["entries"]) == SAMPLE_MARATHON_DAYS and pv["conflicts"] == [] and pv["note"] is None and pv["anchor_shift_days"] == 0
    assert pv["weekday_mapping"] == {} and pv["past_days_unchanged"] == 0 and pv["future_days_move"] == SAMPLE_MARATHON_DAYS
    assert sum(1 for p in pv["entries"] if p["fixed"]) == 1 and sum(1 for p in pv["entries"] if p["race"] == "tune_up") == 2
    assert all(p["name"].startswith("ALEX · ") for p in pv["entries"])
    r = apply(env, "plan_marathon_16w", "2027-08-15")
    assert r.status_code == 200 and r.json()["skipped"] == [] and len(r.json()["entries"]) == SAMPLE_MARATHON_DAYS
    new_inst, after = of_instance(env, "Marathon in 16 weeks")
    assert new_inst["id"] != inst["id"] and new_inst["anchor_date"] == "2027-08-15" and new_inst["day_shift"] == 0
    assert sorted(map(comparable, after), key=lambda d: d["date"]) == sorted(map(comparable, before), key=lambda d: d["date"])
    assert env.get("/api/validate").json()["errors"] == 0


def test_the_same_plan_on_another_race_date_moves_by_whole_weeks(env):
    _, before = of_instance(env, "Marathon in 16 weeks")
    old_ids = {e["id"] for e in env.calendar()}
    assert apply(env, "plan_marathon_16w", "2028-08-20").status_code == 200
    mine = [e for e in env.calendar() if e["id"] not in old_ids]
    delta = D("2028-08-20") - D("2027-08-15")
    assert len(mine) == SAMPLE_MARATHON_DAYS and delta.days % 7 == 0
    by = {pos(e): e for e in mine}
    assert [(by[pos(e)]["workout"], by[pos(e)]["km"], by[pos(e)]["date"]) for e in before] == \
           [(e["workout"], e["km"], (D(e["date"]) + delta).isoformat()) for e in before]


def test_a_race_on_another_weekday_shifts_the_whole_plan(env):
    pv = preview(env, "plan_marathon_16w", "2028-08-19")                      # a Saturday; the plan's race is a Sunday
    assert pv["anchor_shift_days"] == -1 and "-1 day" in pv["note"] and "Sun" in pv["note"] and "Sat" in pv["note"]
    assert pv["weekday_mapping"]["Sun"] == "Sat" and pv["weekday_mapping"]["Sat"] == "Fri"
    final = next(p for p in pv["entries"] if p["fixed"])
    assert final["entry"]["date"] == "2028-08-19" and final["race"] == "final" and final["plan_weekday"] == "Sun"
    assert preview(env, "plan_marathon_16w", "2028-08-21")["anchor_shift_days"] == 1       # a Monday: +1 day


def test_start_anchor_puts_week_one_on_the_week_of_the_date(env):
    env.post("/api/plans", TINY)
    pv = preview(env, "plan_tiny4", "2028-03-09", anchor="start")                  # a Thursday: week 1 = that week
    assert [p["entry"]["date"] for p in pv["entries"]][:2] == ["2028-03-07", "2028-03-09"]
    assert pv["note"] == "week 1 starts on Mon 2028-03-06" and pv["anchor_shift_days"] == 0
    r = env.post("/api/plans/plan_tiny4/preview-apply", {"anchor_date": "2028-03-09", "anchor": "race"})
    assert r.status_code == 422 and "final race" in r.json()["error"]              # a plan without a final race is start-only
    assert env.post("/api/plans/plan_tiny4/preview-apply", {"anchor_date": "x"}).status_code == 422
    assert env.post("/api/plans/plan_nope/preview-apply", {"anchor_date": "2028-03-09"}).status_code == 404
    assert env.post("/api/plans/plan_tiny4/preview-apply", {"anchor_date": "2028-03-09", "day_shift": 4}).status_code == 422


def test_apply_makes_one_undoable_change_with_a_backup(env):
    before = env.file_bytes()
    n = len(env.calendar())
    r = apply(env, "plan_marathon_16w", "2028-08-20")
    assert r.status_code == 200 and r.headers["x-change-id"]
    assert len(env.calendar()) == n + SAMPLE_MARATHON_DAYS and len(env.get("/api/calendar/instances").json()) == 4
    assert [c["label"] for c in env.get("/api/changes").json()["changes"]] == ["Apply plan 'Marathon in 16 weeks'"]
    assert env.get("/api/backups").json()[0]["reason"] == "apply plan"
    assert env.post("/api/undo").status_code == 200 and env.file_bytes() == before


# ----------------------------------------------------------------------------- day shift on apply (D-W47)
def test_day_shift_minus_one_moves_sundays_to_saturday_and_keeps_the_final_race(env):
    pv = preview(env, "plan_marathon_16w", "2028-08-20", day_shift=-1)
    assert pv["conflicts"] == [] and pv["weekday_mapping"] == {"Mon": "Sun", "Tue": "Mon", "Thu": "Wed", "Fri": "Thu",
                                                               "Sat": "Fri", "Sun": "Sat"}
    for p in pv["entries"]:
        wd = WEEKDAYS[D(p["entry"]["date"]).weekday()]
        if p["fixed"]:
            assert wd == "Sun" and p["entry"]["date"] == "2028-08-20" and not p["shifted"]
        else:
            assert wd == WEEKDAYS[WEEKDAYS.index(p["plan_weekday"]) - 1] and p["shifted"], (p["plan_weekday"], wd)
    tune = [p for p in pv["entries"] if p["race"] == "tune_up"]
    assert len(tune) == 2 and all(WEEKDAYS[D(p["entry"]["date"]).weekday()] == "Fri" for p in tune)
    assert apply(env, "plan_marathon_16w", "2028-08-20", day_shift=-1).status_code == 200
    inst = [i for i in env.get("/api/calendar/instances").json() if i["instance"]["day_shift"] == -1][0]
    assert inst["final_race_date"] == "2028-08-20" and inst["instance"]["overrides"] is None


def test_day_shift_plus_one_puts_the_shakeout_on_race_day_as_a_conflict(env):
    pv = preview(env, "plan_marathon_16w", "2028-08-20", day_shift=1)
    w16sat = key(env, "plan_marathon_16w", 16, "Sat")
    assert [(c["key"], c["kind"], c["date"]) for c in pv["conflicts"]] == [(w16sat, "on_race_day", "2028-08-20")]
    assert (pv["conflicts"][0]["week"], pv["conflicts"][0]["weekday"]) == (16, "Sat")
    c = pv["conflicts"][0]
    assert c["choices"] == ["keep_original_day", "move_to", "drop"] and c["existing"] is None
    assert c["suggested_date"] is not None and c["suggested_date"] != "2028-08-20"
    r = apply(env, "plan_marathon_16w", "2028-08-20", day_shift=1, on_conflict="skip")       # a default never settles it
    assert r.status_code == 422 and r.json()["detail"]["conflicts"][0]["key"] == w16sat
    assert not [e for e in env.calendar() if e["date"] >= "2028-01-01"]                          # nothing was written
    # keeping the shakeout on its original Saturday puts it beside Friday's run, which the +1 shift put there: the
    # plan's own days never conflict with each other since WP10c (a double, D-W188)
    r = apply(env, "plan_marathon_16w", "2028-08-20", day_shift=1,
              decisions=[{"conflict": w16sat, "action": "keep_original_day"}])
    assert r.status_code == 200
    assert len([e for e in r.json()["entries"] if e["date"] == "2028-08-19"]) == 2
    # the final race day stays protected: moving the shakeout onto it is still a conflict
    env.post("/api/undo")
    r = apply(env, "plan_marathon_16w", "2028-08-20", day_shift=1,
              decisions=[{"conflict": w16sat, "action": "move_to", "date": "2028-08-20"}])
    assert r.status_code == 422 and r.json()["detail"]["conflicts"][0]["kind"] == "on_race_day"


def test_race_day_decisions_move_to_and_drop(env):
    before = env.file_bytes()
    w16sat = key(env, "plan_marathon_16w", 16, "Sat")
    dec = [{"conflict": w16sat, "action": "move_to", "date": "2028-08-21"}]               # the Monday after the race
    r = apply(env, "plan_marathon_16w", "2028-08-20", day_shift=1, decisions=dec)
    assert r.status_code == 200 and {pos(e): e for e in r.json()["entries"]}[(16, "Sat")]["date"] == "2028-08-21"
    assert r.json()["instance"]["overrides"] == [{"day": w16sat, "action": "move_to", "date": "2028-08-21"}]
    env.post("/api/undo")
    assert env.file_bytes() == before
    bad = [{"conflict": w16sat, "action": "move_to", "date": "2028-08-20"}]                  # onto the race day again
    assert apply(env, "plan_marathon_16w", "2028-08-20", day_shift=1, decisions=bad).status_code == 422
    r = apply(env, "plan_marathon_16w", "2028-08-20", day_shift=1, decisions=[{"conflict": w16sat, "action": "drop"}])
    assert r.status_code == 200 and r.json()["skipped"] == [w16sat] and len(r.json()["entries"]) == SAMPLE_MARATHON_DAYS - 1
    assert r.json()["instance"]["overrides"][0]["action"] == "drop"
    env.post("/api/undo")
    assert apply(env, "plan_marathon_16w", "2028-08-20", day_shift=1,
                 decisions=[{"conflict": "bogus", "action": "drop"}]).status_code == 422


def test_half_block_minus_one_puts_the_monday_after_the_race_on_race_day(env):
    pv = preview(env, "plan_half_11w", "2028-04-16", day_shift=-1)
    assert [(c["key"], c["kind"]) for c in pv["conflicts"]] == [(key(env, "plan_half_11w", 12, "Mon"), "on_race_day")]
    nxt = [p for p in pv["entries"] if p["entry"]["from_plan"]["week"] == 13 and p["plan_weekday"] != "Mon"]
    assert nxt and all(p["shifted"] for p in nxt), "the other days after the race shift normally"


# ----------------------------------------------------------------------------- conflicts with existing days
def overlap_plan(env):
    """The half block placed so it overlaps the marathon block's first weeks."""
    return "plan_half_11w", "2027-05-09"


def test_existing_entries_are_conflicts_ask_skip_or_replace(env):
    plan, race = overlap_plan(env)
    pv = preview(env, plan, race)
    existing = [c for c in pv["conflicts"] if c["kind"] == "existing_entry"]
    assert existing and all(c["existing"]["id"] and c["choices"] == ["add", "replace", "skip", "move_to"] for c in existing)
    assert all(c["existing_ids"] == [c["existing"]["id"]] for c in existing)
    assert all(c["suggested_date"] for c in existing)
    r = apply(env, plan, race)
    assert r.status_code == 422 and len(r.json()["detail"]["conflicts"]) == len(pv["conflicts"])
    occupied = {c["date"]: c["existing"]["id"] for c in existing}
    # skip: the plan's days that collide are left out, the existing days stay
    r = apply(env, plan, race, on_conflict="skip")
    assert r.status_code == 200 and len(r.json()["skipped"]) == len(pv["conflicts"])
    assert len(r.json()["entries"]) == len(pv["entries"]) - len(pv["conflicts"])
    cal = {e["id"]: e for e in env.calendar()}
    assert all(i in cal for i in occupied.values())
    assert env.get("/api/validate").json()["errors"] == 0                                    # one run per day holds
    assert env.post("/api/undo").status_code == 200
    # replace: the existing days are replaced by the plan's
    r = apply(env, plan, race, on_conflict="replace")
    assert r.status_code == 200 and r.json()["skipped"] == [] and len(r.json()["entries"]) == len(pv["entries"])
    cal = {e["id"] for e in env.calendar()}
    assert not any(i in cal for i in occupied.values())
    assert env.get("/api/validate").json()["errors"] == 0


def test_a_decision_per_day_can_move_a_conflicting_day_to_a_free_one(env):
    plan, race = overlap_plan(env)
    pv = preview(env, plan, race)
    c = next(x for x in pv["conflicts"] if x["kind"] == "existing_entry")
    r = apply(env, plan, race, on_conflict="skip", decisions=[{"conflict": c["key"], "action": "move_to", "date": c["suggested_date"]}])
    assert r.status_code == 200
    assert {pos(e): e for e in r.json()["entries"]}[(c["week"], c["weekday"])]["date"] == c["suggested_date"]
    assert len(r.json()["skipped"]) == len(pv["conflicts"]) - 1


def test_replace_never_touches_frozen_days(env):
    env.clock.set(2027, 2, 20)                                                                 # the half block has started
    env.get("/api/calendar")                                                                  # run the freeze pass
    frozen = [e for e in env.calendar() if e["frozen"] and e["date"] >= "2027-02-09"]
    assert frozen
    wed_fri = [{**d, "weekday": {"Tue": "Wed", "Thu": "Fri"}[d["weekday"]]} for d in TINY["days"]]   # the half block's own days
    env.post("/api/plans", {**TINY, "days": wed_fri})
    pv = preview(env, "plan_tiny4", "2027-02-08", anchor="start")                              # over the half block's weeks 3 to 6
    assert {c["kind"] for c in pv["conflicts"]} == {"today_or_past", "existing_entry"}         # frozen days are before today
    r = apply(env, "plan_tiny4", "2027-02-08", anchor="start", on_conflict="replace")
    assert r.status_code == 200
    assert all(env.get(f"/api/calendar/{e['id']}").status_code == 200 for e in frozen)       # none replaced
    assert all(e["date"] >= "2027-02-20" for e in r.json()["entries"])


# ----------------------------------------------------------------------------- the future-only rule on apply
def test_days_in_the_past_are_conflicts_and_skip_leaves_them_out(env):
    env.post("/api/plans", TINY)
    env.clock.set(2027, 10, 19)                                                              # a Tuesday, after every block
    pv = preview(env, "plan_tiny4", "2027-10-04", anchor="start")
    past = [c for c in pv["conflicts"] if c["kind"] == "today_or_past"]
    assert [c["date"] for c in past] == ["2027-10-05", "2027-10-07", "2027-10-12", "2027-10-14"]
    assert all(c["choices"] == ["skip", "move_to"] for c in past)
    assert pv["past_days_unchanged"] == 4 and pv["future_days_move"] == 4
    assert [p["entry"]["date"] for p in pv["entries"] if not any(c["date"] == p["entry"]["date"] for c in past)] == \
           ["2027-10-19", "2027-10-21", "2027-10-26", "2027-10-28"]                           # today still counts
    assert apply(env, "plan_tiny4", "2027-10-04", anchor="start").status_code == 422
    r = apply(env, "plan_tiny4", "2027-10-04", anchor="start", on_conflict="skip")
    assert r.status_code == 200 and sorted(r.json()["skipped"]) == sorted(
        key(env, "plan_tiny4", w, wd) for w in (1, 2) for wd in ("Tue", "Thu"))
    assert [e["date"] for e in r.json()["entries"]] == ["2027-10-19", "2027-10-21", "2027-10-26", "2027-10-28"]
    # week labels follow the plan's own weeks, even for the days that were left out
    assert [e["week"] for e in r.json()["entries"]] == ["C", "C", "D", "D"]


def test_a_past_day_can_be_moved_to_a_future_date_by_decision(env):
    env.post("/api/plans", TINY)
    env.clock.set(2027, 10, 19)
    r = apply(env, "plan_tiny4", "2027-10-04", anchor="start", on_conflict="skip",
              decisions=[{"conflict": key(env, "plan_tiny4", 1, "Tue"), "action": "move_to", "date": "2027-11-02"}])
    assert r.status_code == 200 and len(r.json()["entries"]) == 5
    assert {pos(e): e for e in r.json()["entries"]}[(1, "Tue")]["date"] == "2027-11-02"


# ----------------------------------------------------------------------------- shifting an applied plan
def test_preview_shift_minus_one_on_the_half_block(env):
    half, before = of_instance(env, "Half in 11 weeks")
    r = env.post(f"/api/calendar/instances/{half['id']}/preview-shift", {"day_shift": -1})
    assert r.status_code == 200
    pv = r.json()
    assert [(c["key"], c["kind"]) for c in pv["conflicts"]] == [(key(env, "plan_half_11w", 12, "Mon"), "on_race_day")]
    assert pv["conflicts"][0]["choices"] == ["keep_original_day", "move_to", "drop"]
    assert pv["weekday_mapping"]["Sun"] == "Sat" and pv["past_days_unchanged"] == 0
    assert pv["future_days_move"] == len(before) - 2                                         # the final race and the conflict
    by = {pos(e): e for e in before}
    assert all(m["shifted"] and D(m["entry"]["date"]) == D(by[pos(m["entry"])]["date"]) - dt.timedelta(days=1)
               for m in pv["moves"])
    assert all(env.get(f"/api/calendar/{e['id']}").json()["date"] == e["date"] for e in before)   # a preview changes nothing
    assert env.post(f"/api/calendar/instances/{half['id']}/preview-shift", {}).status_code == 422
    assert env.post(f"/api/calendar/instances/{half['id']}/preview-shift", {"day_shift": 1, "move_days": 7}).status_code == 422
    assert env.post(f"/api/calendar/instances/{half['id']}/preview-shift", {"day_shift": 5}).status_code == 422
    assert env.post("/api/calendar/instances/pi_nope/preview-shift", {"day_shift": 1}).status_code == 404


def test_execute_shift_keeps_only_the_final_race_and_is_one_undoable_change(env):
    file_before = env.file_bytes()
    half, before = of_instance(env, "Half in 11 weeks")
    w12mon = key(env, "plan_half_11w", 12, "Mon")
    r = env.post(f"/api/calendar/instances/{half['id']}/shift", {"day_shift": -1})
    assert r.status_code == 422 and r.json()["detail"]["conflicts"][0]["key"] == w12mon
    r = env.post(f"/api/calendar/instances/{half['id']}/shift",
                 {"day_shift": -1, "decisions": [{"conflict": w12mon, "action": "keep_original_day"}]})
    assert r.status_code == 200 and len(r.json()["updated"]) == len(before) - 2 and r.json()["deleted"] == []
    inst, after = of_instance(env, "Half in 11 weeks")
    assert inst["day_shift"] == -1 and inst["overrides"] == [{"day": w12mon, "action": "keep_original_day", "date": None}]
    old = {pos(e): e for e in before}
    for e in after:
        o = old[pos(e)]
        if pos(e) in ((11, "Sun"), (12, "Mon")):                      # the final race, and the day kept on its original day
            assert e["date"] == o["date"], pos(e)
        else:
            assert D(e["date"]) == D(o["date"]) - dt.timedelta(days=1), pos(e)
    final = old[(11, "Sun")]
    assert final["date"] == "2027-04-11" and WEEKDAYS[D(final["date"]).weekday()] == "Sun"
    tune = [e for e in after if pos(e) in ((6, "Sat"), (9, "Sat"))]
    assert len(tune) == 2 and all(WEEKDAYS[D(e["date"]).weekday()] == "Fri" for e in tune)           # tune-up races move too
    assert [i for i in env.get("/api/calendar/instances").json() if i["instance"]["id"] == inst["id"]][0]["final_race_date"] == "2027-04-11"
    assert env.get("/api/backups").json()[0]["reason"] == "shift plan"
    assert env.get("/api/validate").json()["errors"] == 0
    assert env.post("/api/undo").status_code == 200 and env.file_bytes() == file_before


def test_re_shifting_recomputes_from_the_plan_and_reapplies_stored_decisions(env):
    half, before = of_instance(env, "Half in 11 weeks")
    keep = [{"conflict": key(env, "plan_half_11w", 12, "Mon"), "action": "keep_original_day"}]
    assert env.post(f"/api/calendar/instances/{half['id']}/shift", {"day_shift": -1, "decisions": keep}).status_code == 200
    _, once = of_instance(env, "Half in 11 weeks")
    # the same shift again changes nothing (it is relative to the plan, not to the shifted dates), and needs no
    # decision: the stored one for w12-Mon is re-applied
    r = env.post(f"/api/calendar/instances/{half['id']}/shift", {"day_shift": -1})
    assert r.status_code == 200 and r.json()["updated"] == []
    _, twice = of_instance(env, "Half in 11 weeks")
    assert {pos(e): e["date"] for e in twice} == {pos(e): e["date"] for e in once}
    r = env.post(f"/api/calendar/instances/{half['id']}/shift", {"day_shift": 0})
    assert r.status_code == 200
    _, back = of_instance(env, "Half in 11 weeks")
    assert {pos(e): e["date"] for e in back} == {pos(e): e["date"] for e in before}


def test_shift_decisions_drop_and_move_to(env):
    half, before = of_instance(env, "Half in 11 weeks")
    old = {pos(e): e for e in before}
    pv = env.post(f"/api/calendar/instances/{half['id']}/preview-shift", {"day_shift": -1}).json()
    sug = pv["conflicts"][0]["suggested_date"]
    w12mon = key(env, "plan_half_11w", 12, "Mon")
    r = env.post(f"/api/calendar/instances/{half['id']}/shift",
                 {"day_shift": -1, "decisions": [{"conflict": w12mon, "action": "drop"}]})
    assert r.status_code == 200 and r.json()["deleted"] == [old[(12, "Mon")]["id"]]
    assert env.get(f"/api/calendar/{old[(12, 'Mon')]['id']}").status_code == 404
    env.post("/api/undo")
    r = env.post(f"/api/calendar/instances/{half['id']}/shift",
                 {"day_shift": -1, "decisions": [{"conflict": w12mon, "action": "move_to", "date": sug}]})
    assert r.status_code == 200 and env.get(f"/api/calendar/{old[(12, 'Mon')]['id']}").json()["date"] == sug


def test_shift_only_touches_future_unfrozen_days(env):
    env.clock.set(2027, 3, 7)                                                                # the half block is under way
    env.get("/api/calendar")                                                                  # freeze pass
    half, before = of_instance(env, "Half in 11 weeks")
    past = [e for e in before if e["date"] <= "2027-03-07"]
    assert past and all(e["frozen"] for e in past if e["date"] < "2027-03-07")
    pv = env.post(f"/api/calendar/instances/{half['id']}/preview-shift", {"day_shift": -1}).json()
    # a day that would land on today (the first day after the past ones) is a conflict too: future days only
    today_hit = [c for c in pv["conflicts"] if c["kind"] == "today_or_past"]
    assert [c["date"] for c in today_hit] == ["2027-03-07"]
    assert pv["past_days_unchanged"] == len(past) + len(today_hit)
    assert pv["future_days_move"] == len(before) - len(past) - len(today_hit) - 2
    # (keeping the day on its own date would make the next day collide with it, and so on: drop it instead)
    decide = [{"conflict": c["key"], "action": "drop" if c["kind"] == "today_or_past" else "keep_original_day"}
              for c in pv["conflicts"]]
    r = env.post(f"/api/calendar/instances/{half['id']}/shift", {"day_shift": -1, "decisions": decide})
    assert r.status_code == 200, r.text
    _, after = of_instance(env, "Half in 11 weeks")
    old = {pos(e): e for e in before}
    assert len(after) == len(before) - 1 and len(r.json()["deleted"]) == 1
    for e in after:
        if e["date"] <= "2027-03-07" or old[pos(e)]["date"] <= "2027-03-07":
            assert e["date"] == old[pos(e)]["date"], "past and frozen days stay where they are"
    moved = [e for e in after if e["date"] != old[pos(e)]["date"]]
    assert len(moved) == pv["future_days_move"] and not any(e["frozen"] for e in moved)
    assert all(env.get(f"/api/calendar/{e['id']}").json()["frozen"] for e in past if e["date"] < "2027-03-07")


def test_a_day_that_would_land_in_the_past_is_a_conflict_when_shifting(env):
    env.clock.set(2027, 1, 27)                                                               # Wed: the half block's week 1 is under way
    env.get("/api/calendar")
    half, before = of_instance(env, "Half in 11 weeks")
    pv = env.post(f"/api/calendar/instances/{half['id']}/preview-shift", {"day_shift": -3}).json()
    past = [c for c in pv["conflicts"] if c["kind"] == "today_or_past"]
    assert past and all(c["choices"] == ["keep_original_day", "drop"] for c in past)
    keys = [{"conflict": c["key"], "action": "keep_original_day"} for c in pv["conflicts"] if c["kind"] != "on_race_day"]
    keys += [{"conflict": c["key"], "action": "drop"} for c in pv["conflicts"] if c["kind"] == "on_race_day"]
    r = env.post(f"/api/calendar/instances/{half['id']}/shift", {"day_shift": -3, "decisions": keys})
    assert r.status_code == 200, r.text
    assert env.get("/api/validate").json()["errors"] == 0


def test_move_a_whole_plan_including_its_final_race(env):
    assert apply(env, "plan_marathon_16w", "2028-08-20").status_code == 200
    inst = [i for i in env.get("/api/calendar/instances").json() if i["final_race_date"] == "2028-08-20"][0]["instance"]
    old = {pos(e): e["date"] for e in env.calendar() if e["from_plan"] and e["from_plan"]["instance"] == inst["id"]}
    r = env.post(f"/api/calendar/instances/{inst['id']}/shift", {"move_days": 14})
    assert r.status_code == 200 and len(r.json()["updated"]) == SAMPLE_MARATHON_DAYS
    row = env.get(f"/api/calendar/instances/{inst['id']}").json()
    assert row["final_race_date"] == "2028-09-03" and row["instance"]["anchor_date"] == "2028-09-03"
    new = {pos(e): e["date"] for e in env.calendar() if e["from_plan"] and e["from_plan"]["instance"] == inst["id"]}
    assert all(D(new[k]) == D(old[k]) + dt.timedelta(days=14) for k in old)
    assert env.post(f"/api/calendar/instances/{inst['id']}/shift", {"move_days": -14}).status_code == 200
    assert {pos(e): e["date"] for e in env.calendar() if e["from_plan"] and e["from_plan"]["instance"] == inst["id"]} == old


def test_a_start_anchored_plan_moves_by_whole_weeks(env):
    env.post("/api/plans", TINY)
    inst = apply(env, "plan_tiny4", "2028-03-09", anchor="start").json()["instance"]
    assert env.post(f"/api/calendar/instances/{inst['id']}/shift", {"move_days": 3}).status_code == 422
    r = env.post(f"/api/calendar/instances/{inst['id']}/shift", {"move_days": 7})
    assert r.status_code == 200 and len(r.json()["updated"]) == 8
    assert sorted(e["date"] for e in env.calendar() if e["date"] > "2028-01-01")[0] == "2028-03-14"
    assert env.get(f"/api/calendar/instances/{inst['id']}").json()["instance"]["anchor_date"] == "2028-03-13"


def test_a_shift_that_lands_on_an_existing_day_is_a_conflict(env):
    env.post("/api/plans", TINY)
    a = apply(env, "plan_tiny4", "2028-03-06", anchor="start").json()["instance"]
    apply(env, "plan_tiny4", "2028-04-03", anchor="start")
    pv = env.post(f"/api/calendar/instances/{a['id']}/preview-shift", {"move_days": 28}).json()
    assert pv["conflicts"] and {c["kind"] for c in pv["conflicts"]} == {"existing_entry"}
    assert env.post(f"/api/calendar/instances/{a['id']}/shift", {"move_days": 28}).status_code == 422
    keys = [{"conflict": c["key"], "action": "replace"} for c in pv["conflicts"]]
    r = env.post(f"/api/calendar/instances/{a['id']}/shift", {"move_days": 28, "decisions": keys})
    assert r.status_code == 200 and len(r.json()["deleted"]) == 8
    assert env.get("/api/validate").json()["errors"] == 0


# ----------------------------------------------------------------------------- remove an applied plan
def test_remove_an_applied_plan_takes_its_future_days_and_is_one_undoable_change(env):
    before = env.file_bytes()
    half, days = of_instance(env, "Half in 11 weeks")
    r = env.delete(f"/api/calendar/instances/{half['id']}")
    assert r.status_code == 200 and sorted(r.json()["deleted"]) == sorted(e["id"] for e in days) and r.json()["refused"] == []
    assert "Half in 11 weeks" not in env.instances() and env.get(f"/api/calendar/instances/{half['id']}").status_code == 404
    assert env.get("/api/backups").json()[0]["reason"] == "remove plan"
    assert env.get("/api/validate").json()["errors"] == 0
    assert env.post("/api/undo").status_code == 200 and env.file_bytes() == before
    assert env.delete("/api/calendar/instances/pi_nope").status_code == 404


def test_removing_a_plan_keeps_its_past_and_frozen_days_and_the_instance(env):
    bridge, days = of_instance(env, "Base and 10K")
    frozen = [e for e in days if e["frozen"]]
    assert frozen and len(frozen) < len(days)
    r = env.delete(f"/api/calendar/instances/{bridge['id']}")
    # today's day goes too (D-W81): only the days before today are history
    assert r.status_code == 200 and len(r.json()["deleted"]) == len([e for e in days if not e["frozen"] and e["date"] >= "2026-10-22"])
    assert r.json()["refused"][0]["severity"] == "warning" and "stay on the calendar" in r.json()["refused"][0]["message"]
    left = [e for e in env.calendar() if e["from_plan"] and e["from_plan"]["instance"] == bridge["id"]]
    assert left and all(e["date"] < "2026-10-22" for e in left)
    assert "Base and 10K" in env.instances()                                          # the remaining days still refer to it
    assert env.instances()["Base and 10K"]["removed"] == "2026-10-22"                 # marked as history (D-W68)
    assert env.get("/api/validate").json()["errors"] == 0
    r = env.delete("/api/plans/plan_base")
    assert r.status_code == 409 and r.json()["detail"]["can_archive"] is True   # still referenced: archive it instead


# ----------------------------------------------------------------------------- from-calendar, save back
def test_plan_from_a_calendar_range(env):
    r = env.post("/api/plans/from-calendar", {"from": "2027-04-26", "to": "2027-08-15", "name": "Marathon again",
                                              "races": {"2027-08-15": "final", "2027-07-24": "tune_up"}})
    assert r.status_code == 201
    plan = r.json()
    assert plan["id"] == "plan_marathon_again" and plan["weeks"] == 16 and plan["anchor"] == "race" and len(plan["days"]) == SAMPLE_MARATHON_DAYS
    kinds = {(d["week"], d["weekday"]): d["race"] for d in plan["days"] if d["race"]}
    assert (16, "Sun") in kinds and kinds[(16, "Sun")] == "final" and list(kinds.values()).count("tune_up") == 1
    orig = env.get("/api/plans/plan_marathon_16w").json()
    assert [(d["week"], d["weekday"], d["workout"], d["km"]) for d in plan["days"]] == \
           [(d["week"], d["weekday"], d["workout"], d["km"]) for d in orig["days"]]
    assert plan["week_labels"] == orig["week_labels"]
    # re-applied to Aug 20, 2028 it gives the same workouts shifted by date
    assert apply(env, "plan_marathon_again", "2028-08-20").status_code == 200
    again = [e for e in env.calendar() if e["from_plan"] and e["from_plan"]["plan"] == "plan_marathon_again"]
    assert len(again) == SAMPLE_MARATHON_DAYS and {pos(e): e["workout"] for e in again} == {(d["week"], d["weekday"]): d["workout"] for d in orig["days"]}


def test_from_calendar_errors(env):
    ok = {"from": "2027-04-26", "to": "2027-08-15", "name": "X", "races": {"2027-08-15": "final"}}
    bad = lambda **kw: env.post("/api/plans/from-calendar", {**ok, **kw}).status_code
    assert bad(**{"to": "2027-05-10"}) == 422                                                     # to before from
    assert bad(**{"from": "2031-01-01", "to": "2031-02-01", "races": {}}) == 422                 # no entries
    assert bad(races={"2027-08-16": "final"}) == 422                                              # no entry that day
    assert bad(races={"2027-08-15": "final", "2027-07-24": "final"}) == 422                       # two final races
    assert bad(races={"2027-08-15": True}) == 422                                                 # not a kind
    assert bad(races={}, anchor="race") == 422                                                    # race anchor needs a final race
    assert bad(races={}).__eq__(201)                                                              # no final race: start-anchored
    assert env.get("/api/plans/plan_x").json()["anchor"] == "start"
    assert bad(name="  ") == 422


def test_save_the_days_back_into_the_plan(env):
    inst, days = of_instance(env, "Marathon in 16 weeks")
    e = next(x for x in days if x["workout"] == "wo_ga")
    assert env.put(f"/api/calendar/{e['id']}", {**e, "km": e["km"] + 2, "note": "hot day"}).status_code == 200
    plan_before = env.get("/api/plans/plan_marathon_16w").json()
    r = env.post("/api/plans/plan_marathon_16w/save-from-instance", {"instance": inst["id"], "mode": "overwrite"})
    assert r.status_code == 200 and r.json()["plan"] is None
    rows = r.json()["diff"]
    assert [{k: x[k] for k in ("kind", "id", "change", "fields")} for x in rows if x["change"] == "changed"] == [
        {"kind": "plan_day", "id": f"plan_marathon_16w:{e['from_plan']['day']}", "change": "changed",
         "fields": {"km": [e["km"], e["km"] + 2], "note": [None, "hot day"]}}]
    assert all(x["ticked"] == (x["change"] == "changed") for x in rows)          # D-W193: only the edits by default
    assert env.get("/api/plans/plan_marathon_16w").json() == plan_before                 # the diff alone saves nothing
    r = env.post("/api/plans/plan_marathon_16w/save-from-instance",
                 {"instance": inst["id"], "mode": "overwrite", "confirm": True})
    assert r.status_code == 200 and r.json()["plan"]["id"] == "plan_marathon_16w"
    day = next(d for d in r.json()["plan"]["days"] if (d["week"], d["weekday"]) == pos(e))
    assert day["km"] == e["km"] + 2 and day["note"] == "hot day"
    assert env.get("/api/backups").json()[0]["reason"] == "overwrite plan"
    assert [x for x in env.calendar() if x["id"] == e["id"]][0]["km"] == e["km"] + 2         # calendars are never touched
    assert env.post("/api/plans/plan_base/save-from-instance", {"instance": inst["id"], "mode": "overwrite"}).status_code == 422


def test_save_the_days_back_as_a_new_plan(env):
    inst, days = of_instance(env, "Marathon in 16 weeks")
    e = next(x for x in days if x["workout"] == "wo_ga")
    env.put(f"/api/calendar/{e['id']}", {**e, "km": e["km"] + 3})
    assert env.post("/api/plans/plan_marathon_16w/save-from-instance", {"instance": inst["id"], "mode": "new"}).status_code == 422
    r = env.post("/api/plans/plan_marathon_16w/save-from-instance",
                 {"instance": inst["id"], "mode": "new", "name": "Marathon v2", "confirm": True})
    assert r.status_code == 201 or r.status_code == 200
    assert r.json()["plan"]["id"] == "plan_marathon_v2" and {k: r.json()["diff"][0][k] for k in (
        "kind", "id", "change", "fields")} == {"kind": "plan", "id": "plan_marathon_v2", "change": "added", "fields": {}}
    assert next(d for d in r.json()["plan"]["days"] if (d["week"], d["weekday"]) == pos(e))["km"] == e["km"] + 3
    orig = env.get("/api/plans/plan_marathon_16w").json()
    assert next(d for d in orig["days"] if (d["week"], d["weekday"]) == pos(e))["km"] == e["km"]     # the original is unchanged


def test_save_a_plan_day_as_a_workout(env):
    plan = env.get("/api/plans/plan_marathon_16w").json()
    day = next(d for d in plan["days"] if d["workout"] == "wo_vo2")
    r = env.post("/api/plans/plan_marathon_16w/save-day-as-workout", {"day": day["id"], "name": "VO2 plan day"})
    assert r.status_code == 201
    out = r.json()
    assert out["workout"]["id"] == "wo_vo2_plan_day" and out["entry"] is None
    new_day = next(d for d in out["plan"]["days"] if d["id"] == day["id"])
    assert new_day["workout"] == "wo_vo2_plan_day" and not new_day.get("overrides") and new_day["km"] == day["km"]
    assert env.get("/api/workouts/wo_vo2_plan_day").status_code == 200
    r = env.post("/api/plans/plan_marathon_16w/save-day-as-workout", {"day": "pd_nope", "name": "Nope"})
    assert r.status_code == 404
    keep = env.post("/api/plans/plan_marathon_16w/save-day-as-workout",
                    {"day": day["id"], "name": "Copy only", "relink": False})
    assert keep.status_code == 201 and keep.json()["plan"] is None


# ----------------------------------------------------------------------------- phase 1 fix pack (Oct 28, 2026): plan lifecycle, plan day ids, unlinked and hand-moved days, decisions
def new_entry(env, date, workout="wo_ga", km=8, **kw):
    return {"id": "", "date": date, "sport": "run", "workout": workout, "km": km, "overrides": {}, "removed": [],
            "added": [], "local_blocks": None, "strength": None, "note": None, "halfway": None, "week": None,
            "phase": None, "from_plan": None, "garmin": None, "frozen": False, "custom_steps": None, "actual": None, **kw}


def test_removed_plans_stay_as_history_and_can_be_archived_not_deleted(env):
    inst = env.instances()["Base and 10K"]
    r1 = env.delete(f"/api/calendar/instances/{inst['id']}")
    assert r1.status_code == 200
    row = env.get(f"/api/calendar/instances/{inst['id']}").json()
    assert row["instance"]["removed"] == "2026-10-22" and row["future_entries"] == 0
    r = env.post(f"/api/calendar/instances/{inst['id']}/shift", {"move_days": 7})
    assert r.status_code == 409 and "removed" in r.json()["error"]
    # the reviewer's dead end: delete -> 409 forever. Now the 409 says to archive it, and archiving works
    r = env.delete("/api/plans/plan_base")
    assert r.status_code == 409 and r.json()["detail"]["can_archive"] is True and "archive" in r.json()["error"]
    r = env.post("/api/plans/plan_base/archive")
    assert r.status_code == 200 and r.json()["archived"] is True
    assert "plan_base" not in [p["id"] for p in env.get("/api/plans").json()]
    assert [p["id"] for p in env.get("/api/plans", params={"archived": "true"}).json()] == ["plan_base"]
    assert env.get("/api/plans/plan_base").status_code == 200                      # still readable by id
    assert env.post("/api/undo").status_code == 200                                   # an undoable change
    assert "plan_base" in [p["id"] for p in env.get("/api/plans").json()]
    env.post("/api/plans/plan_base/archive")
    r = env.post("/api/plans/plan_base/unarchive")
    assert r.status_code == 200 and "archived" not in r.json() or r.json().get("archived") in (None, False)
    # a plan nobody refers to can be deleted
    tiny = {"id": "", "name": "Lonely", "sport": "run", "weeks": 1, "anchor": "start", "week_labels": [],
            "days": [{"week": 1, "weekday": "Tue", "workout": "wo_ga", "km": 8}]}
    assert env.post("/api/plans", tiny).status_code == 201
    assert env.delete("/api/plans/plan_lonely").status_code == 200


def test_plan_days_get_ids_and_the_id_is_their_identity(env):
    tiny = {"id": "", "name": "Ids", "sport": "", "weeks": 2, "anchor": "start", "week_labels": [],
            "days": [{"week": 1, "weekday": "Tue", "workout": "wo_ga", "km": 8},
                     {"week": 2, "weekday": "Tue", "workout": "wo_ga", "km": 9}]}
    p = env.post("/api/plans", tiny).json()
    assert p["sport"] == "run"                                    # the workspace default sport (D-W66)
    ids = [d["id"] for d in p["days"]]
    assert all(re.fullmatch(r"pd_[0-9a-z]{8}", i) for i in ids) and len(set(ids)) == 2
    # PUT keeps the ids and gives new days one; a run day without km is refused (D-W93) unless the plan is a draft (D-W95)
    p["days"].append({"week": 2, "weekday": "Thu", "workout": "wo_ga"})
    assert env.put("/api/plans/plan_ids", p).status_code == 422
    p2 = env.put("/api/plans/plan_ids", {**p, "draft": True}).json()
    assert [d["id"] for d in p2["days"][:2]] == ids and re.fullmatch(r"pd_[0-9a-z]{8}", p2["days"][2]["id"])
    assert p2["days"][2].get("km") is None
    issues = [i for i in env.get("/api/validate").json()["issues"] if i["where"]["id"] == "plan_ids"]
    assert [(i["where"]["field"], i["message"].split(": ")[-1]) for i in issues] == [
        (f"days.{p2['days'][2]['id']}.km", "Total km missing (draft plan)")]
    # applied: from_plan names the day; the shift matches entries by it
    p2["days"].pop()
    p2["draft"] = None
    assert env.put("/api/plans/plan_ids", p2).status_code == 200
    inst = env.post("/api/plans/plan_ids/apply", {"anchor_date": "2028-03-06", "anchor": "start",
                                                   "on_conflict": "skip"}).json()["instance"]
    mine = [e for e in env.calendar() if e["from_plan"] and e["from_plan"]["instance"] == inst["id"]]
    assert sorted(e["from_plan"]["day"] for e in mine) == sorted(ids)


def test_a_plan_can_mix_sports_on_one_day(env, monkeypatch):
    """D-W67: two days of different sports on one date are no conflict; one of the same sport is. A 'bike' module is
    registered for the test only (v1 ships run)."""
    from alex import sports
    from alex.sports.run import RunSport

    class Bike(RunSport):
        key = "bike"
    sports._load()
    monkeypatch.setitem(sports._MODULES, "bike", Bike())
    env.enable("bike")
    ws = env.ws()
    t = next(x for x in ws["types"] if x["key"] == "general_aerobic")
    assert env.put("/api/types", ws["types"] + [{**t, "key": "bike_ga", "name": "Bike GA", "sport": "bike",
                                                   "speed_type": None}]).status_code == 200
    bike = {**copy.deepcopy(env.get("/api/workouts/wo_ga").json()), "id": "wo_bike", "name": "Bike", "sport": "bike",
            "type": "bike_ga", "name_pattern": "Bike{extras} · {km} km"}
    assert env.post("/api/workouts", bike).status_code == 201
    plan = {"id": "", "name": "Duo", "sport": "run", "weeks": 1, "anchor": "start", "week_labels": [],
            "days": [{"week": 1, "weekday": "Tue", "workout": "wo_ga", "km": 8},
                     {"week": 1, "weekday": "Tue", "sport": "bike", "workout": "wo_bike", "km": 30}]}
    p = env.post("/api/plans", plan).json()
    assert p["days"][1]["sport"] == "bike" and p["days"][0].get("sport") is None
    assert not [i for i in env.get("/api/validate").json()["issues"] if i["where"]["id"] == "plan_duo"]
    r = env.post("/api/plans/plan_duo/apply", {"anchor_date": "2028-03-06", "anchor": "start"})
    assert r.status_code == 200, r.text
    assert sorted((e["date"], e["sport"]) for e in r.json()["entries"]) == [("2028-03-07", "bike"), ("2028-03-07", "run")]
    # applied again on the same week: the run day hits the run entry, the bike day the bike entry (per sport)
    pv = env.post("/api/plans/plan_duo/preview-apply", {"anchor_date": "2028-03-06", "anchor": "start"}).json()
    assert sorted((c["key"], c["kind"]) for c in pv["conflicts"]) == sorted((d["id"], "existing_entry") for d in p["days"])
    assert all(c["existing"]["sport"] == next(d.get("sport") or "run" for d in p["days"] if d["id"] == c["key"])
               for c in pv["conflicts"])


def test_pasted_and_bulk_created_days_are_unlinked_from_their_plan(env):
    src = next(e for e in env.calendar() if e["from_plan"] and not e["frozen"])
    date = env.free_dates("2028-01-03")[0]
    r = env.post("/api/calendar", {**src, "id": "", "date": date})
    assert r.status_code == 201 and r.json()["from_plan"] is None
    date2 = env.free_dates("2028-01-10")[0]
    b = env.post("/api/calendar/bulk", {"label": "Paste", "ops": [{"op": "create", "entry": {**src, "id": "", "date": date2}}]})
    created = b.json()["created"][0]
    assert env.get(f"/api/calendar/{created}").json()["from_plan"] is None


def test_a_day_moved_by_hand_keeps_its_offset_when_the_plan_moves(env):
    """The reviewer's probe 7: drag a day one day later, then move the plan +7: the day lands 7 days after where the
    user put it, not back on its plan date; the preview shows it (own_offset)."""
    mid = env.instances()["Marathon in 16 weeks"]["id"]
    mine = sorted([e for e in env.calendar() if e["from_plan"] and e["from_plan"]["instance"] == mid], key=lambda e: e["date"])
    taken = {e["date"] for e in env.calendar()}
    e, d = next((e, D(e["date"]) + dt.timedelta(days=1)) for e in mine[5:]
                if (D(e["date"]) + dt.timedelta(days=1)).isoformat() not in taken
                and (D(e["date"]) + dt.timedelta(days=8)).isoformat() not in taken)
    assert env.put(f"/api/calendar/{e['id']}", {**e, "date": d.isoformat()}).status_code == 200
    pv = env.post(f"/api/calendar/instances/{mid}/preview-shift", {"move_days": 7}).json()
    mv = next(m for m in pv["moves"] if m["entry"]["id"] == e["id"])
    assert mv["entry"]["date"] == (d + dt.timedelta(days=7)).isoformat() and mv["own_offset"] == 1
    others = [m for m in pv["moves"] if m["entry"]["id"] != e["id"]]
    assert others and all(m["own_offset"] == 0 for m in others)
    r = env.post(f"/api/calendar/instances/{mid}/shift", {"move_days": 7})
    assert r.status_code == 200, r.text
    assert env.get(f"/api/calendar/{e['id']}").json()["date"] == (d + dt.timedelta(days=7)).isoformat()


def test_a_decision_that_isnt_one_of_the_conflicts_choices_is_refused(env):
    pv = env.post("/api/plans/plan_half_11w/preview-apply", {"anchor_date": "2028-04-16", "anchor": "race",
                                                                "day_shift": -1}).json()
    c = next(x for x in pv["conflicts"] if x["kind"] == "on_race_day")
    r = env.post("/api/plans/plan_half_11w/apply", {"anchor_date": "2028-04-16", "anchor": "race", "day_shift": -1,
                                                       "on_conflict": "skip",
                                                       "decisions": [{"conflict": c["key"], "action": "replace"}]})
    assert r.status_code == 422 and "isn't a choice" in r.json()["error"]
    r = env.post("/api/plans/plan_half_11w/apply", {"anchor_date": "2028-04-16", "anchor": "race", "day_shift": -1,
                                                       "decisions": [{"conflict": "w12-Mon", "action": "drop"}]})
    assert r.status_code == 422 and "conflict key" in r.json()["error"]            # keys are plan day ids now


# ----------------------------------------------------------------------------- phase 1 fix pack 2 (Oct 29, 2026): repeated plan-day ids, a stored move_to, a plan applied from today (on workspace_wpd.json)
WPD_DAY = "c_q1w2e3"            # 2026-11-25, wo_ga 8 km, unfrozen, from plan pi_01 (plan day pd_w1thu)


WPD_PAST = "c_3k9x2m"           # 2026-11-01, frozen, pushed


def wpd_entry(wpd_env, eid):
    return wpd_env.get(f"/api/calendar/{eid}").json()


def wpd_new_entry(date, workout="wo_ga", km=8, **kw):
    return {"id": "", "date": date, "sport": "run", "workout": workout, "km": km, "overrides": {}, "removed": [],
            "added": [], "local_blocks": None, "strength": None, "note": None, "halfway": None, "week": None,
            "phase": None, "from_plan": None, "garmin": None, "frozen": False, "custom_steps": None, "actual": None, **kw}


def wpd_instance_days(wpd_env, inst):
    return {e["from_plan"]["day"]: e for e in wpd_env.calendar() if e["from_plan"] and e["from_plan"]["instance"] == inst}


def test_a_repeated_plan_day_id_gets_a_fresh_one_and_the_shift_moves_each_day_once(wpd_env):
    plan = wpd_env.get("/api/plans/plan_10k_4w").json()
    dup = copy.deepcopy(next(d for d in plan["days"] if d["id"] == "pd_w1tue"))
    dup["weekday"] = "Wed"                                          # an editor's "duplicate day" keeps the id
    plan["days"].append(dup)
    r = wpd_env.put("/api/plans/plan_10k_4w", plan)
    ids = [d["id"] for d in r.json()["days"]]
    assert r.status_code == 200 and len(ids) == len(set(ids)) == 9
    assert ids.index("pd_w1tue") == 0 and re.fullmatch(r"pd_[0-9a-z]{8}", ids[-1])       # the first keeps it
    # a new plan sent with one id twice
    tiny = {"id": "", "name": "Twice", "sport": "run", "weeks": 1, "anchor": "start", "week_labels": [],
            "days": [{"id": "pd_same0001", "week": 1, "weekday": "Tue", "workout": "wo_ga", "km": 8},
                     {"id": "pd_same0001", "week": 1, "weekday": "Thu", "workout": "wo_ga", "km": 6}]}
    p = wpd_env.post("/api/plans", tiny).json()
    assert p["days"][0]["id"] == "pd_same0001" and p["days"][1]["id"] != "pd_same0001"
    # applied and shifted: every wpd_entry moves by exactly the shift (the reviewer's reproduction moved one twice)
    a = wpd_env.post("/api/plans/plan_10k_4w/apply", {"anchor_date": "2027-03-21", "anchor": "race", "on_conflict": "skip"})
    assert a.status_code == 200
    inst = a.json()["instance"]["id"]
    before = {e["id"]: e["date"] for e in wpd_env.calendar() if e["from_plan"] and e["from_plan"]["instance"] == inst}
    assert len(before) == 9 and len(wpd_instance_days(wpd_env, inst)) == 9
    s = wpd_env.post(f"/api/calendar/instances/{inst}/shift", {"move_days": 7})
    assert s.status_code == 200 and len(s.json()["updated"]) == len(set(s.json()["updated"])) == 9
    after = {e["id"]: e["date"] for e in wpd_env.calendar() if e["from_plan"] and e["from_plan"]["instance"] == inst}
    assert all(dt.date.fromisoformat(after[k]) - dt.date.fromisoformat(v) == dt.timedelta(days=7) for k, v in before.items())


def test_validation_flags_a_repeated_plan_day_id():
    ws = M.load_workspace(wpd_data())
    ws.plans[0].days.append(copy.deepcopy(ws.plans[0].days[0]))
    issues = [i for i in validate(ws) if i.severity == "error"]
    assert [i.message for i in issues if "used twice" in i.message] == [
        "Plan '10K in 4 weeks (sample)': Week 1 Tue: the day id 'pd_w1tue' is used twice"]


def test_a_stored_race_day_move_to_moves_with_the_plan(wpd_env):
    body = {"anchor_date": "2027-03-21", "anchor": "race", "day_shift": 1, "on_conflict": "skip",
            "decisions": [{"conflict": "pd_w4sat", "action": "move_to", "date": "2027-03-19"}]}
    a = wpd_env.post("/api/plans/plan_10k_4w/apply", body)
    assert a.status_code == 200, a.text
    inst = a.json()["instance"]["id"]
    assert a.json()["instance"]["overrides"] == [{"day": "pd_w4sat", "action": "move_to", "date": "2027-03-19"}]
    assert wpd_instance_days(wpd_env, inst)["pd_w4sat"]["date"] == "2027-03-19"

    def stored():
        return wpd_env.get(f"/api/calendar/instances/{inst}").json()["instance"]["overrides"]
    pv = wpd_env.post(f"/api/calendar/instances/{inst}/preview-shift", {"move_days": 7}).json()
    assert pv["conflicts"] == []
    assert wpd_env.post(f"/api/calendar/instances/{inst}/shift", {"move_days": 7}).status_code == 200
    days = wpd_instance_days(wpd_env, inst)
    assert days["pd_w4sat"]["date"] == "2027-03-26"                 # was 2027-03-19: stayed behind before
    assert days["pd_w4sun"]["date"] == "2027-03-28" and days["pd_w3sat"]["date"] == "2027-03-21"
    assert stored() == [{"day": "pd_w4sat", "action": "move_to", "date": "2027-03-26"}]
    # back again; and a day shift (the race stays where it is) leaves the date alone
    assert wpd_env.post(f"/api/calendar/instances/{inst}/shift", {"move_days": -7}).status_code == 200
    assert wpd_instance_days(wpd_env, inst)["pd_w4sat"]["date"] == "2027-03-19"
    assert stored() == [{"day": "pd_w4sat", "action": "move_to", "date": "2027-03-19"}]
    assert wpd_env.post(f"/api/calendar/instances/{inst}/shift", {"day_shift": 1}).status_code == 200
    assert stored() == [{"day": "pd_w4sat", "action": "move_to", "date": "2027-03-19"}]
    assert wpd_instance_days(wpd_env, inst)["pd_w4sat"]["date"] == "2027-03-19"


def test_removing_a_plan_applied_starting_today_leaves_no_history(wpd_env):
    a = wpd_env.post("/api/plans/plan_10k_4w/apply", {"anchor_date": "2026-10-19", "anchor": "start", "on_conflict": "skip"})
    assert a.status_code == 200, a.text
    inst = a.json()["instance"]["id"]
    days = wpd_instance_days(wpd_env, inst)
    assert min(e["date"] for e in days.values()) == "2026-10-22"                 # today: not frozen, not past
    assert not any(e["frozen"] for e in days.values())
    assert wpd_env.get(f"/api/calendar/instances/{inst}").json()["future_entries"] == len(days)
    r = wpd_env.delete(f"/api/calendar/instances/{inst}")
    assert r.status_code == 200 and sorted(r.json()["deleted"]) == sorted(e["id"] for e in days.values())
    assert r.json()["refused"] == []
    assert wpd_env.get(f"/api/calendar/instances/{inst}").status_code == 404          # no instance kept as history
    assert not wpd_instance_days(wpd_env, inst)
    assert wpd_env.post("/api/undo").status_code == 200 and len(wpd_instance_days(wpd_env, inst)) == len(days)


# ----------------------------------------------------------------------------- pre-gate data pack (Nov 2, 2026): km on every run day unless the plan is a draft (D-W93, D-W95)
def plan_body(name, days, **kw):
    return {"id": "", "name": name, "sport": "", "weeks": 1, "anchor": "start", "week_labels": [], "days": days, **kw}


def entry_body(date, workout="wo_ga", km=8, **kw):
    return {"id": "", "date": date, "sport": "run", "workout": workout, "km": km, "overrides": {}, "removed": [],
            "added": [], "local_blocks": None, "strength": None, "note": None, "halfway": None, "week": None,
            "phase": None, "from_plan": None, "garmin": None, "frozen": False, "custom_steps": None, "actual": None, **kw}


def test_a_plan_that_isnt_a_draft_needs_km_on_every_run_day(env):
    days = [{"week": 1, "weekday": "Tue", "workout": "wo_ga", "km": 8}, {"week": 1, "weekday": "Thu", "workout": "wo_ga"}]
    r = env.post("/api/plans", plan_body("Incomplete", days))
    assert r.status_code == 422
    (i,) = r.json()["issues"]
    assert i["where"]["kind"] == "plan" and i["where"]["field"].startswith("days.pd_") and i["where"]["field"].endswith(".km")
    assert "Week 1 Thu" in i["message"] and "Total km missing" in i["message"]
    ok = env.post("/api/plans", plan_body("Complete", days[:1]))
    assert ok.status_code == 201 and "draft" not in ok.json() or not ok.json().get("draft")
    p = ok.json()
    put = {**p, "days": p["days"] + [{"week": 1, "weekday": "Sat", "workout": "wo_ga"}]}
    assert env.put(f"/api/plans/{p['id']}", put).status_code == 422                         # PUT


def test_a_draft_plan_may_be_incomplete_and_validation_lists_what_is_missing(env):
    days = [{"week": 1, "weekday": "Tue", "workout": "wo_ga", "km": 8}, {"week": 1, "weekday": "Thu", "workout": "wo_ga"}]
    r = env.post("/api/plans", plan_body("Half done", days, draft=True))
    assert r.status_code == 201 and r.json()["draft"] is True
    pid = r.json()["id"]
    missing = r.json()["days"][1]["id"]
    issues = [i for i in env.get("/api/validate").json()["issues"] if i["where"]["id"] == pid]
    assert [(i["severity"], i["where"]["field"]) for i in issues] == [("warning", f"days.{missing}.km")]
    assert "Total km missing" in issues[0]["message"] and env.get("/api/validate").json()["errors"] == 0
    # saving it as a draft again is fine; the schema knows the key
    assert env.put(f"/api/plans/{pid}", {**r.json(), "name": "Still a draft"}).status_code == 200
    assert "draft" in json.loads(SCHEMA_FILE.read_text(encoding="utf-8"))["$defs"]["Plan"]["properties"]


def test_applying_a_draft_or_an_incomplete_plan_is_refused(env):
    days = [{"week": 1, "weekday": "Tue", "workout": "wo_ga", "km": 8}]
    p = env.post("/api/plans", plan_body("Draft with km", days, draft=True)).json()
    r = env.post(f"/api/plans/{p['id']}/apply", {"anchor_date": "2028-06-05", "anchor": "start"})
    assert r.status_code == 422 and "draft" in r.json()["error"] and r.json()["issues"][0]["where"]["kind"] == "plan"
    assert not [e for e in env.calendar() if e["date"] >= "2028-06-01"]
    # complete: no longer a draft -> applies
    done = {**p, "draft": None}
    assert env.put(f"/api/plans/{p['id']}", done).status_code == 200
    assert env.post(f"/api/plans/{p['id']}/apply", {"anchor_date": "2028-06-05", "anchor": "start"}).status_code == 200
    # a stored plan that is neither a draft nor complete (written by an older version) is refused too
    broken = copy.deepcopy(env.get(f"/api/plans/{p['id']}").json())
    broken["days"].append({**broken["days"][0], "id": "pd_zzzzzzz1", "weekday": "Fri", "km": None})
    broken["id"], broken["name"] = "plan_old_incomplete", "Old incomplete"
    env.state.require_store().apply_change({"label": "old file", "patches": [{"path": ["plans", broken["id"]], "after": broken}]},
                                           origin="import")
    r = env.post("/api/plans/plan_old_incomplete/apply", {"anchor_date": "2028-09-04", "anchor": "start"})
    assert r.status_code == 422 and "incomplete" in r.json()["error"]
    assert r.json()["issues"][0]["where"]["field"] == "days.pd_zzzzzzz1.km"
