"""WP10 / WP11 (Nov 10, 2026): the server pieces the plan builder, the apply dialog and the calendar's phase totals need,
plus the WP10 and WP11 acceptance points at the API level.

- preview-apply takes the apply's on_conflict and decisions (D-W172): the dialog shows their result before writing;
- GET /api/plans/{id}/resolved: each plan day's engine name and type (the builder's cells, D-W174);
- versioning: saving a plan never changes a calendar it was applied to; re-applying is explicit;
- a plan made from the marathon block's calendar range and re-applied to Aug 20, 2028 gives the same workouts shifted by date;
- GET /api/weeks/phases: totals per phase run (WP11, D-W176);
- WP11 accept: migrated week labels and phases show unchanged; a label typed on an empty week survives a reload.

Runs on the sample season."""
import datetime as dt

import pytest

from conftest import SAMPLE_DAYS, SAMPLE_MARATHON_DAYS

pytest.importorskip("fastapi")
pytest.importorskip("httpx")

D = dt.date.fromisoformat
WEEKDAYS = ("Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun")


def key(env, plan, week, weekday):
    return next(d["id"] for d in env.get(f"/api/plans/{plan}").json()["days"] if (d["week"], d["weekday"]) == (week, weekday))


def preview(env, plan, anchor_date, **kw):
    r = env.post(f"/api/plans/{plan}/preview-apply", {"anchor_date": anchor_date, **kw})
    assert r.status_code == 200, r.text
    return r.json()


def pos(e):
    return (e["from_plan"]["week"], e["from_plan"]["weekday"])


# ----------------------------------------------------------------------------- preview with decisions (D-W172)
def test_preview_without_decisions_is_unchanged(env):
    pv = preview(env, "plan_marathon_16w", "2028-08-20", day_shift=1)
    assert pv["skipped"] == [] and pv["replaced"] == 0 and len(pv["conflicts"]) == 1
    assert all(p["replaces"] is None for p in pv["entries"])


def test_preview_shows_what_a_race_day_decision_leads_to(env):
    w16sat = key(env, "plan_marathon_16w", 16, "Sat")
    # keeping the shakeout on its Saturday puts it beside Friday's run, which +1 put there: a double, no conflict
    # (WP10c, D-W188: the plan's own days never conflict with each other)
    pv = preview(env, "plan_marathon_16w", "2028-08-20", day_shift=1,
                 decisions=[{"conflict": w16sat, "action": "keep_original_day"}])
    assert pv["conflicts"] == [] and len([p for p in pv["entries"] if p["entry"]["date"] == "2028-08-19"]) == 2
    # moving it to the Monday after the race settles everything, and the entry shows the new date
    pv = preview(env, "plan_marathon_16w", "2028-08-20", day_shift=1,
                 decisions=[{"conflict": w16sat, "action": "move_to", "date": "2028-08-21"}])
    assert pv["conflicts"] == [] and pv["future_days_move"] == SAMPLE_MARATHON_DAYS
    assert {pos(p["entry"]): p["entry"]["date"] for p in pv["entries"]}[(16, "Sat")] == "2028-08-21"
    # dropping it leaves it out
    pv = preview(env, "plan_marathon_16w", "2028-08-20", day_shift=1, decisions=[{"conflict": w16sat, "action": "drop"}])
    assert pv["conflicts"] == [] and pv["skipped"] == [w16sat] and len(pv["entries"]) == SAMPLE_MARATHON_DAYS - 1
    # a decision the conflict doesn't offer is refused, like on apply
    r = env.post("/api/plans/plan_marathon_16w/preview-apply", {"anchor_date": "2028-08-20", "day_shift": 1,
                 "decisions": [{"conflict": w16sat, "action": "replace"}]})
    assert r.status_code == 422


def test_preview_with_skip_or_replace_matches_the_apply(env):
    pv = preview(env, "plan_half_11w", "2027-05-09")                       # overlaps the marathon block
    n = len(pv["conflicts"])
    assert n and all(c["kind"] == "existing_entry" for c in pv["conflicts"])
    skip = preview(env, "plan_half_11w", "2027-05-09", on_conflict="skip")
    assert skip["conflicts"] == [] and len(skip["skipped"]) == n and len(skip["entries"]) == len(pv["entries"]) - n
    rep = preview(env, "plan_half_11w", "2027-05-09", on_conflict="replace")
    assert rep["conflicts"] == [] and rep["replaced"] == n
    replaced = {p["replaces"] for p in rep["entries"] if p["replaces"]}
    assert replaced == {c["existing"]["id"] for c in pv["conflicts"]}
    r = env.post("/api/plans/plan_half_11w/apply", {"anchor_date": "2027-05-09", "on_conflict": "replace"})
    assert r.status_code == 200 and len(r.json()["entries"]) == len(rep["entries"])
    assert not ({e["id"] for e in env.calendar()} & replaced)


# ----------------------------------------------------------------------------- resolved plan days (D-W174)
def test_resolved_plan_days_name_every_day(env):
    plan = env.get("/api/plans/plan_marathon_16w").json()
    rows = env.get("/api/plans/plan_marathon_16w/resolved").json()
    assert {r["day"] for r in rows} == {d["id"] for d in plan["days"]} and len(rows) == SAMPLE_MARATHON_DAYS
    assert all(r["name"] and r["name"].startswith("ALEX · ") and r["type"] and r["error"] is None for r in rows)
    # the names are the ones the applied sessions carry
    inst = env.instances()["Marathon in 16 weeks"]
    cal = {e["from_plan"]["day"]: e for e in env.get("/api/calendar", params={"resolved": "true"}).json()
           if e["from_plan"] and e["from_plan"]["instance"] == inst["id"] and not e["frozen"]}
    assert cal and all(r["name"] == cal[r["day"]]["name"] for r in rows if r["day"] in cal)
    assert env.get("/api/plans/plan_nope/resolved").status_code == 404


def test_a_day_that_cant_be_built_says_why(env):
    plan = env.get("/api/plans/plan_base").json()
    day = next(d for d in plan["days"] if d["workout"] == "wo_vo2")
    day["km"] = 0.5                                                           # far too short for its blocks
    assert env.put("/api/plans/plan_base", plan).status_code == 200
    rows = {r["day"]: r for r in env.get("/api/plans/plan_base/resolved").json()}
    bad = rows[day["id"]]
    assert bad["name"] is None and bad["error"] and bad["type"]


# ----------------------------------------------------------------------------- versioning
def test_saving_a_plan_never_changes_a_calendar_it_was_applied_to(env):
    r = env.post("/api/plans/plan_marathon_16w/apply", {"anchor_date": "2028-08-20"})
    assert r.status_code == 200
    inst = r.json()["instance"]["id"]
    before = sorted((e for e in env.calendar() if e["from_plan"] and e["from_plan"]["plan"] == "plan_marathon_16w"),
                    key=lambda e: e["id"])
    plan = env.get("/api/plans/plan_marathon_16w").json()
    for d in plan["days"]:
        d["km"] = d["km"] + 1
    plan["week_labels"] = ["X"] * plan["weeks"]
    plan["days"] = [d for d in plan["days"] if d["week"] != 3]               # drop a week too
    assert env.put("/api/plans/plan_marathon_16w", plan).status_code == 200
    after = sorted((e for e in env.calendar() if e["from_plan"] and e["from_plan"]["plan"] == "plan_marathon_16w"),
                   key=lambda e: e["id"])
    assert after == before
    # re-applying is explicit and uses the new version
    r = env.post("/api/plans/plan_marathon_16w/apply", {"anchor_date": "2029-08-19"})
    assert r.status_code == 200 and r.json()["instance"]["id"] != inst
    assert all(e["week"] == "X" for e in r.json()["entries"]) and not any(e["from_plan"]["week"] == 3 for e in r.json()["entries"])


# ----------------------------------------------------------------------------- WP10 accept: from the calendar, re-applied
def test_a_plan_from_the_marathon_range_reapplied_on_another_date_gives_the_same_workouts_shifted(env):
    inst = env.instances()["Marathon in 16 weeks"]
    season = [e for e in env.calendar() if e["from_plan"] and e["from_plan"]["instance"] == inst["id"]]
    first, last = min(e["date"] for e in season), max(e["date"] for e in season)
    final = next(e for e in season if e["date"] == "2027-08-15")
    tune = [e["date"] for e in season if e["from_plan"]["day"] in {
        d["id"] for d in env.get("/api/plans/plan_marathon_16w").json()["days"] if d.get("race") == "tune_up"}]
    races = {final["date"]: "final", **{d: "tune_up" for d in tune}}
    r = env.post("/api/plans/from-calendar", {"from": first, "to": last, "name": "Marathon next year", "races": races})
    assert r.status_code == 201, r.text
    made = r.json()
    assert made["anchor"] == "race" and made["weeks"] == 16 and len(made["days"]) == len(season) == SAMPLE_MARATHON_DAYS
    r = env.post(f"/api/plans/{made['id']}/apply", {"anchor_date": "2028-08-20"})
    assert r.status_code == 200, r.text
    new = r.json()["entries"]
    delta = D("2028-08-20") - D("2027-08-15")
    assert delta.days % 7 == 0

    def content(e):
        return {k: e.get(k) for k in ("workout", "km", "overrides", "removed", "added", "local_blocks", "strength",
                                      "note", "halfway", "week", "phase", "sport")}
    old = {(D(e["date"]) + delta).isoformat(): content(e) for e in season}
    assert {e["date"]: content(e) for e in new} == old
    names = {e["date"]: e["name"] for e in env.get("/api/calendar", params={"resolved": "true", "from": "2028-05-01",
                                                                            "to": "2028-09-30"}).json()}
    old_names = {(D(e["date"]) + delta).isoformat(): e["name"] for e in env.get(
        "/api/calendar", params={"resolved": "true"}).json() if e["id"] in {x["id"] for x in season} and not e["frozen"]}
    assert old_names and all(names[d] == n for d, n in old_names.items())


# ----------------------------------------------------------------------------- WP10 accept: the day shift
def test_day_shift_accept_points(env):
    """−1: Sundays to Saturday, the final race stays on Sunday, the Saturday shakeout and the tune-ups to Friday;
    +1: the shakeout lands on the final race day (a conflict); half block −1: the Monday after the race lands on race
    day (a conflict) and the other days after the race move normally."""
    plan = env.get("/api/plans/plan_marathon_16w").json()
    by_id = {d["id"]: d for d in plan["days"]}
    pv = preview(env, "plan_marathon_16w", "2028-08-20", day_shift=-1)
    for p in pv["entries"]:
        d = by_id[p["entry"]["from_plan"]["day"]]
        wd = WEEKDAYS[D(p["entry"]["date"]).weekday()]
        if d.get("race") == "final":
            assert wd == "Sun" and p["entry"]["date"] == "2028-08-20"
        elif d["weekday"] == "Sun":
            assert wd == "Sat"
        elif d["weekday"] == "Sat":
            assert wd == "Fri"
    assert sum(1 for d in plan["days"] if d.get("race") == "tune_up" and d["weekday"] == "Sat") == 2
    pv = preview(env, "plan_marathon_16w", "2028-08-20", day_shift=1)
    assert [(c["weekday"], c["week"], c["kind"]) for c in pv["conflicts"]] == [("Sat", 16, "on_race_day")]
    off = lambda d: (d["week"] - 1) * 7 + WEEKDAYS.index(d["weekday"])
    for plan_id, race in (("plan_half_11w", "2028-04-16"), ("plan_base", "2027-11-27")):    # same weekdays as the plans' races
        p = env.get(f"/api/plans/{plan_id}").json()
        fr = next(d for d in p["days"] if d.get("race") == "final")
        pv = preview(env, plan_id, race, day_shift=-1)
        assert pv["anchor_shift_days"] == 0
        day_after = [d for d in p["days"] if off(d) == off(fr) + 1]
        # the half's race is a Sunday: its Monday lands on race day; the base plan's 10K is a Saturday with no run on the
        # Sunday after, so its Monday lands on that Sunday and nothing conflicts
        assert bool(day_after) == (plan_id == "plan_half_11w") and day_after[:1] == [d for d in day_after if d["weekday"] == "Mon"]
        assert [(c["key"], c["kind"]) for c in pv["conflicts"]] == [(d["id"], "on_race_day") for d in day_after]
        moved = {x["entry"]["from_plan"]["day"]: x for x in pv["entries"]}
        later = [d for d in p["days"] if off(d) > off(fr) + 1]
        assert later and all(moved[d["id"]]["shifted"] and
                             (D(moved[d["id"]]["entry"]["date"]) - D(race)).days == off(d) - off(fr) - 1 for d in later)


# ----------------------------------------------------------------------------- WP11: phase totals (D-W176)
def test_phase_totals_add_up_the_weeks_of_each_run(env):
    runs = env.get("/api/weeks/phases").json()
    assert runs and all(r["phase"] for r in runs)
    for r in runs:
        weeks = env.get("/api/weeks", params={"from": r["from"], "to": r["to"]}).json()
        assert [w["week_start"] for w in weeks] == r["week_starts"] and len(weeks) == r["weeks"]
        assert all(w["phase"] == r["phase"] for w in weeks)
        assert r["km"] == pytest.approx(sum(w["km"] for w in weeks))
        assert r["workouts"] == sum(w["workouts"] for w in weeks) and r["quality"] == sum(w["quality"] for w in weeks)
        assert r["time_sec"] == pytest.approx(sum(w["time_sec"] for w in weeks))
        assert D(r["to"]) - D(r["from"]) == dt.timedelta(days=7 * r["weeks"] - 1)
    # consecutive runs never share a phase unless a gap separates them
    for a, b in zip(runs, runs[1:]):
        assert a["phase"] != b["phase"] or D(b["from"]) > D(a["to"]) + dt.timedelta(days=1)
    # from / to keep the runs that overlap, whole
    mid = runs[len(runs) // 2]
    inside = env.get("/api/weeks/phases", params={"from": mid["to"], "to": mid["to"]}).json()
    assert inside == [mid]


def test_a_typed_phase_splits_a_run_and_counts_its_week(env):
    runs = env.get("/api/weeks/phases").json()
    long = next(r for r in runs if r["weeks"] >= 5)
    mon = long["week_starts"][2]
    assert env.put(f"/api/weeks/{mon}", {"phase": "Sick week"}).status_code == 200
    after = env.get("/api/weeks/phases", params={"from": long["from"], "to": long["to"]}).json()
    assert [(r["phase"], r["weeks"]) for r in after] == [(long["phase"], 2), ("Sick week", 1), (long["phase"], long["weeks"] - 3)]
    assert sum(r["km"] for r in after) == pytest.approx(long["km"])
    assert env.get("/api/weeks/phases", params={"from": "x"}).status_code == 422


# ----------------------------------------------------------------------------- WP11 accept
def test_every_weeks_label_and_phase_come_from_its_first_labelled_session(env):
    """GET /api/weeks shows, for every week of the season, the Week and Phase of its first session that has one (the
    migrated workbook rows carry them; no week label was typed). Was checked against the workbook itself until the
    Excel import went (D-W261)."""
    cal = [e for e in env.calendar()]
    assert len(cal) == SAMPLE_DAYS and env.ws()["calendar_weeks"] == []
    by_week = {}
    for e in cal:
        d = dt.date.fromisoformat(e["date"])
        by_week.setdefault((d - dt.timedelta(days=d.weekday())).isoformat(), []).append(e)
    weeks = {w["week_start"]: w for w in env.get("/api/weeks").json()}
    for mon, es in by_week.items():
        first = sorted(es, key=lambda e: e["date"])
        label = next((e["week"] for e in first if e["week"] is not None), None)
        phase = next((e["phase"] for e in first if e["phase"] is not None), None)
        assert (weeks[mon]["label"], weeks[mon]["phase"]) == (label, phase), mon
    assert sum(1 for w in weeks.values() if w["label"]) > 30


def test_a_label_typed_on_an_empty_week_survives_a_reload(env, make_env):
    taken = {e["date"] for e in env.calendar()}
    mon = dt.date(2030, 1, 7)
    assert not any(mon.isoformat() <= d <= (mon + dt.timedelta(days=6)).isoformat() for d in taken)
    r = env.put(f"/api/weeks/{mon.isoformat()}", {"label": "Vacation", "phase": "Off"})
    assert r.status_code == 200 and r.json()["label"] == "Vacation" and r.json()["workouts"] == 0
    assert env.post("/api/workspace/reload").status_code == 200
    wk = env.get("/api/weeks", params={"from": mon.isoformat(), "to": mon.isoformat()}).json()
    assert [(w["label"], w["phase"]) for w in wk] == [("Vacation", "Off")]
    env.state.close()
    again = make_env(folder=env.folder, name="again")                        # a fresh app over the same data folder
    wk = again.get("/api/weeks", params={"from": mon.isoformat(), "to": mon.isoformat()}).json()
    assert [(w["label"], w["phase"]) for w in wk] == [("Vacation", "Off")]
    assert [p["phase"] for p in again.get("/api/weeks/phases", params={"from": mon.isoformat(), "to": mon.isoformat()}).json()] == ["Off"]


# ============================================================================= wave 2b review fix pack (Nov 11, 2026)
TINY_PH = {"id": "", "name": "Tiny phases", "sport": "run", "weeks": 4, "anchor": "start", "week_phases": ["A", "A", "B", "B"],
           "days": [{"week": w, "weekday": wd, "workout": "wo_ga", "km": 8 + w} for w in (1, 2, 3, 4) for wd in ("Tue", "Sun")]}


def inst_dates(env, iid):
    return {e["id"]: e["date"] for e in env.calendar() if e["from_plan"] and e["from_plan"]["instance"] == iid}


def test_shift_and_move_follow_the_applied_days_not_the_plan_edited_since(env):
    """Finding 1 (D-W179): deleting a week of the plan after applying it changes nothing for the applied plan: a move
    or day shift moves all its future days, with no orphans, false hand offsets or conflicts."""
    pid = env.post("/api/plans", TINY_PH).json()["id"]
    iid = env.post(f"/api/plans/{pid}/apply", {"anchor_date": "2028-01-03", "anchor": "start"}).json()["instance"]["id"]
    before = inst_dates(env, iid)
    plan = env.get(f"/api/plans/{pid}").json()
    plan["days"] = [d for d in plan["days"] if d["week"] != 2]
    for d in plan["days"]:
        if d["week"] > 2:
            d["week"] -= 1
            d["workout"] = "wo_vo2" if d["weekday"] == "Tue" else d["workout"]       # and other workouts
    plan["weeks"], plan["week_phases"] = 3, ["A", "B", "B"]
    assert env.put(f"/api/plans/{pid}", plan).status_code == 200
    pv = env.post(f"/api/calendar/instances/{iid}/preview-shift", {"move_days": 7}).json()
    assert (pv["future_days_move"], pv["past_days_unchanged"], pv["conflicts"]) == (8, 0, [])
    assert {m["own_offset"] for m in pv["moves"]} == {0}
    assert env.post(f"/api/calendar/instances/{iid}/shift", {"move_days": 7}).status_code == 200
    after = inst_dates(env, iid)
    assert all(D(after[i]) - D(before[i]) == dt.timedelta(days=7) for i in before)
    assert all(e["workout"] == "wo_ga" for e in env.calendar() if e["id"] in before)          # nothing came from the plan
    pv = env.post(f"/api/calendar/instances/{iid}/preview-shift", {"day_shift": -1}).json()
    assert (pv["future_days_move"], pv["conflicts"]) == (8, [])
    assert env.post(f"/api/calendar/instances/{iid}/shift", {"day_shift": -1}).status_code == 200
    assert all(D(inst_dates(env, iid)[i]) - D(after[i]) == dt.timedelta(days=-1) for i in before)
    # back to 0, then a hand-moved day keeps its own offset (D-W71)
    assert env.post(f"/api/calendar/instances/{iid}/shift", {"day_shift": 0}).status_code == 200
    e = next(x for x in env.calendar() if x["id"] in before and x["from_plan"]["week"] == 3 and x["from_plan"]["weekday"] == "Tue")
    assert env.put(f"/api/calendar/{e['id']}", {**e, "date": (D(e["date"]) + dt.timedelta(days=1)).isoformat()}).status_code == 200
    pv = env.post(f"/api/calendar/instances/{iid}/preview-shift", {"move_days": 7}).json()
    assert [m["own_offset"] for m in pv["moves"] if m["entry"]["id"] == e["id"]] == [1]


def test_an_applied_plan_keeps_its_final_race_when_the_plan_loses_it(env):
    """Finding 2: the plan's final race unmarked (and the plan start-anchored) after applying: the race-anchored applied
    plan keeps its race date and can still be day-shifted and moved."""
    row = next(r for r in env.get("/api/calendar/instances").json() if r["plan_name"] == "Half in 11 weeks")
    iid = row["instance"]["id"]
    want = env.post(f"/api/calendar/instances/{iid}/preview-shift", {"day_shift": -1}).json()
    plan = env.get("/api/plans/plan_half_11w").json()
    for d in plan["days"]:
        d.pop("race", None)
    plan["anchor"] = "start"
    assert env.put("/api/plans/plan_half_11w", plan).status_code == 200
    row2 = next(r for r in env.get("/api/calendar/instances").json() if r["instance"]["id"] == iid)
    assert row2["final_race_date"] == row["final_race_date"] == "2027-04-11"
    got = env.post(f"/api/calendar/instances/{iid}/preview-shift", {"day_shift": -1}).json()
    assert [(c["key"], c["kind"]) for c in got["conflicts"]] == [(c["key"], c["kind"]) for c in want["conflicts"]]
    assert got["future_days_move"] == want["future_days_move"]
    r = env.post(f"/api/calendar/instances/{iid}/shift", {"day_shift": -1, "decisions": [{"conflict": c["key"], "action": "drop"} for c in got["conflicts"]]})
    assert r.status_code == 200, r.text
    row3 = next(x for x in env.get("/api/calendar/instances").json() if x["instance"]["id"] == iid)
    assert row3["final_race_date"] == "2027-04-11" and row3["instance"]["day_shift"] == -1
    pv = env.post(f"/api/calendar/instances/{iid}/preview-shift", {"move_days": -7}).json()    # a move previews too
    assert pv["future_days_move"] > 0


def test_a_race_day_decision_that_runs_into_another_day_is_never_settled_by_a_default(env):
    """Finding 4 (D-W172), amended by WP10c: keeping the shakeout on its Saturday where a session of yours is stays a
    conflict with Add, Replace or Skip too (the plan's own Friday run, which +1 put there, is no conflict any more)."""
    w16sat = key(env, "plan_marathon_16w", 16, "Sat")
    mine = env.post("/api/calendar", {"date": "2028-08-19", "sport": "run", "workout": "wo_ga", "km": 6}).json()
    # (with Replace, Friday's run, which +1 also puts there, has already replaced that session: nothing is left to hit)
    pv = preview(env, "plan_marathon_16w", "2028-08-20", day_shift=1, on_conflict="replace",
                 decisions=[{"conflict": w16sat, "action": "keep_original_day"}])
    assert pv["conflicts"] == [] and pv["replaced"] == 1
    for policy in ("ask", "add", "skip"):
        pv = preview(env, "plan_marathon_16w", "2028-08-20", day_shift=1, on_conflict=policy,
                     decisions=[{"conflict": w16sat, "action": "keep_original_day"}])
        # (Friday's run, which +1 also puts on that Saturday, is an ordinary conflict the default settles)
        assert [(c["key"], c["kind"], c["clashes_with"], c["after_decision"], c["existing"]["id"]) for c in pv["conflicts"]
                if c["key"] == w16sat] == [(w16sat, "existing_entry", None, True, mine["id"])], policy
        assert len(pv["conflicts"]) == (2 if policy == "ask" else 1)
        assert w16sat not in pv["skipped"]
        r = env.post("/api/plans/plan_marathon_16w/apply", {"anchor_date": "2028-08-20", "day_shift": 1, "on_conflict": policy,
                     "decisions": [{"conflict": w16sat, "action": "keep_original_day"}]})
        assert r.status_code == 422 and any(c["key"] == w16sat and c["after_decision"]
                                            for c in r.json()["detail"]["conflicts"])
    # an existing session is named, not a plan day
    pv = preview(env, "plan_half_11w", "2027-05-09")
    assert pv["conflicts"] and all(c["existing"] and c["clashes_with"] is None and not c["after_decision"] for c in pv["conflicts"])


def test_phase_runs_follow_the_plan_weeks_of_a_shifted_plan(env):
    """Finding 5 (D-W176): with +1 a Sunday run of plan week 2 lands on the Monday of calendar week 3; it doesn't make
    week 3 an "A" week. Plan phases A, A, B, B give runs A x2, then B (x3: the last Sunday spills into week 5)."""
    pid = env.post("/api/plans", TINY_PH).json()["id"]
    assert env.post(f"/api/plans/{pid}/apply", {"anchor_date": "2029-01-01", "anchor": "start", "day_shift": 1}).status_code == 200
    runs = env.get("/api/weeks/phases", params={"from": "2029-01-01", "to": "2029-02-04"}).json()
    assert [(r["phase"], r["from"], r["weeks"]) for r in runs] == [("A", "2029-01-01", 2), ("B", "2029-01-15", 3)]
    weeks = env.get("/api/weeks", params={"from": "2029-01-01", "to": "2029-02-04"}).json()
    assert [w["phase"] for w in weeks] == ["A", "A", "B", "B", "B"]
    # without a shift the first session still names its week (the migrated labels test above holds the old rule)
    pid2 = env.post("/api/plans", {**TINY_PH, "name": "Tiny phases 0"}).json()["id"]
    assert env.post(f"/api/plans/{pid2}/apply", {"anchor_date": "2030-01-07", "anchor": "start"}).status_code == 200
    assert [w["phase"] for w in env.get("/api/weeks", params={"from": "2030-01-07", "to": "2030-02-03"}).json()] == ["A", "A", "B", "B"]


def test_the_save_back_diff_is_a_read_that_works_read_only(env, make_env):
    """Finding 13: POST /api/plans/{id}/preview-save-from-instance answers the diff without the write lock and without
    touching the etag or the change log."""
    inst = env.instances()["Marathon in 16 weeks"]
    e = next(x for x in env.calendar() if x["from_plan"] and x["from_plan"]["instance"] == inst["id"] and x["workout"] == "wo_ga")
    assert env.put(f"/api/calendar/{e['id']}", {**e, "km": e["km"] + 2}).status_code == 200
    body = {"instance": inst["id"], "mode": "overwrite"}
    tag, changes = env.etag(), env.get("/api/changes").json()
    r = env.post("/api/plans/plan_marathon_16w/preview-save-from-instance", body)
    assert r.status_code == 200 and r.json()["plan"] is None
    assert r.json()["diff"] == env.post("/api/plans/plan_marathon_16w/save-from-instance", body).json()["diff"]
    assert env.etag() == tag and env.get("/api/changes").json() == changes
    other = make_env(imported=False, name="data", host="PC-B", folder=env.folder)                # read-only here
    assert other.get("/api/workspace").json()["read_only"] is True
    r = other.post("/api/plans/plan_marathon_16w/preview-save-from-instance", body)
    assert r.status_code == 200 and len(r.json()["diff"]) == 1
    assert other.post("/api/plans/plan_marathon_16w/save-from-instance", {**body, "confirm": True}).status_code == 423
