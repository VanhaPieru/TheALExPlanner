"""QoL-18 B3 (docs/planned-vs-done.md#the-record, docs/garmin-format.md#activities, D-W267, D-W270): the planned-vs-done
record (``alex/planned_done.py``, pure), on the tracked JSON fixture and the fake Garmin's real-shaped activities. No
route (B4).

Covered: the plan side is what the watch had (pushed steps, else the frozen snapshot, else
today's engine); repeats unrolled (a skipped last rest); step alignment from laps carrying ``wktStepIndex`` (the unrolled
index, Garmin's FIT numbering, Garmin Connect's step order, a step split in two laps), from the lap count, and
``laps_only``; ``in_target`` / ``off_by``; the done summary (feel, RPE, compliance, zones, weather in °C and km/h);
differences; the series link with ``interval_s`` from ``t``; series columns and ``every`` averaging; imperial changes
no number; a week or a block. Fix pack 2: R7 (the review's alignment simulator as parametrized tests: early stops and
split laps under each numbering, the laps' intensity deciding), m12 (laps of another workout listed alone), m15 (laps
run after the workout listed under the steps)."""
import copy
import datetime as dt
import itertools
import json
from pathlib import Path

import pytest

import fakes
from alex import activities as A
from alex import matching as MA
from alex import model as M
from alex import planned_done as P

FakeGarmin = fakes.install()
FIXTURE = Path(__file__).resolve().parent / "fixtures" / "workspace_wpd.json"
TODAY = dt.date(2026, 11, 24)


@pytest.fixture(autouse=True)
def account():
    fakes.install()
    FakeGarmin.reset()
    yield
    FakeGarmin.reset()


@pytest.fixture
def ws():
    w, _, _ = M.parse_workspace(FIXTURE.read_text(encoding="utf-8"))
    return w


def cal(ws, entry_id):
    return next(e for e in ws.calendar if e.id == entry_id)


def cached(aid):
    """The index row and the cache record of a fake activity, through the B1 pipeline."""
    g = FakeGarmin()
    day = FakeGarmin.A[aid]["row"]["startTimeLocal"][:10]
    row = next(r for r in g.get_activities_by_date(day, day) if r["activityId"] == aid)
    rec = A.build_activity(row, g.get_activity(aid), g.get_activity_laps(aid),
                           g.get_activity_details(aid, maxchart=A.DETAILS_MAXCHART, maxpoly=A.DETAILS_MAXPOLY),
                           g.get_activity_weather(aid), g.get_activity_hr_in_timezones(aid), fetched_at="2026-11-24T08:00:00")
    return A.index_row(row, "full"), rec


def linked(entry, row):
    entry.actual = MA.actual_for(MA.Link(entry.id, row["id"], 0, 2), row, "2026-11-24T08:00:00")
    return entry


def step(kind, end, value, target=None, note=None):
    t = M.NormTarget(type="none") if target is None else M.NormTarget(type=target[0], low=target[1], high=target[2])
    return M.NormStep(kind="step", step_type=kind, end=end, end_value=value, target=t, note=note)


def repeat(count, *steps, skip_last=False):
    return M.NormStep(kind="repeat", count=count, skip_last=skip_last, steps=list(steps))


#: The shape of the fake's structured run (fakes.STRUCTURED_PLAN): WU 1500 m, 3 × (600 m @ 3:50-4:00, 90 s), CD 1000 m.
STRUCTURED = [step("warmup", "distance", 1500, ("hr", 100, 152)),
              repeat(3, step("interval", "distance", 600, ("pace", 230, 240)), step("recovery", "time", 90)),
              step("cooldown", "distance", 1000)]


def pushed(entry, steps, name="ALEX · Intervals"):
    entry.garmin = M.GarminLink(workout_id=1000000777, pushed_snapshot=M.PushedSnapshot(date=entry.date, name=name,
                                                                                         steps=copy.deepcopy(steps)))
    return entry


# ============================================================================= the plan side (D-W267)
def test_pushed_steps_are_preferred_over_the_frozen_snapshot(ws):
    e = cal(ws, "c_3k9x2m")                                            # Nov 1: pushed and frozen
    e.garmin.pushed_snapshot.steps = [step("interval", "distance", 9000, ("hr", 100, 150))]
    rec = P.planned_vs_done(ws, e, TODAY)
    assert rec["planned"]["source"] == "pushed" and rec["planned"]["steps"][0]["end"] == {"by": "distance", "m": 9000}
    assert rec["planned"]["distance_km"] == 10 and rec["session"]["frozen"] is True


def test_a_frozen_day_without_a_push_compares_on_its_snapshot_whatever_the_library_says_now(ws):
    e = cal(ws, "c_3k9x2m")
    e.garmin = None
    e.workout = "wo_vo2"                                               # the library changed since: not the plan
    rec = P.planned_vs_done(ws, e, TODAY)
    assert rec["planned"]["source"] == "frozen" and rec["planned"]["name"] == "ALEX · GA · 10 km"
    assert rec["planned"]["steps"] == [{"i": 0, "kind": "interval", "repeat": None, "end": {"by": "distance", "m": 10000},
                                        "target": {"by": "hr", "low_bpm": 100, "high_bpm": 152}, "note": None}]


def test_a_session_neither_pushed_nor_frozen_takes_todays_engine(ws):
    rec = P.planned_vs_done(ws, cal(ws, "c_q1w2e3"), TODAY)
    p = rec["planned"]
    assert p["source"] == "current" and p["name"].startswith("ALEX · GA") and p["distance_km"] == 8
    assert p["duration_s_estimate"] > 0 and p["type"] == "ga_speed" and p["quality"] is False
    assert len(p["steps"]) == 15 and rec["done"] is None and rec["alignment"] == "none" and rec["session"]["status"] is None


def test_repeats_are_unrolled_and_a_skipped_last_rest_is_left_out(ws):
    steps = P.planned_vs_done(ws, cal(ws, "c_7f3a9c01"), TODAY)["planned"]["steps"]     # WU, 5 × (1000 m, 170 s) skip last, CD
    assert [s["kind"] for s in steps] == ["warmup"] + ["interval", "recovery"] * 4 + ["interval", "cooldown"]
    assert steps[1] == {"i": 1, "kind": "interval", "repeat": {"n": 1, "of": 5}, "end": {"by": "distance", "m": 1000},
                        "target": {"by": "pace", "low_s_per_km": 255, "high_s_per_km": 265}, "note": None}
    assert steps[2]["end"] == {"by": "time", "s": 170} and steps[2]["target"] == {"by": "none"}
    assert steps[9]["repeat"] == {"n": 5, "of": 5} and steps[10]["end"] == {"by": "lap"}
    assert steps[0]["note"] == "Easy warm-up" and steps[0]["target"] == {"by": "hr", "low_bpm": 100, "high_bpm": 152}


# ============================================================================= alignment
def test_laps_carrying_wkt_step_index_align_to_their_unrolled_steps(ws):
    row, act = cached(FakeGarmin.add_structured_run("2026-11-23"))
    e = linked(pushed(cal(ws, "c_7f3a9c01"), STRUCTURED), row)
    rec = P.planned_vs_done(ws, e, TODAY, row=row, activity=act)
    assert rec["alignment"] == "steps" and rec["laps"] == [] and len(rec["steps"]) == 8
    assert all(s["from"] == "lap_step" for s in rec["steps"]) and [s["laps"] for s in rec["steps"]] == [[k] for k in range(8)]
    wu, i1 = rec["steps"][0], rec["steps"][1]
    assert (wu["distance_m"], wu["duration_s"], wu["avg_s_per_km"], wu["avg_hr"]) == (1500, 480, 320, 128)
    assert wu["intensity_type"] == "warmup" and i1["intensity_type"] == "interval" and wu["compliance_score"] == 80
    assert (i1["avg_s_per_km"], i1["in_target"], i1["off_by_s_per_km"]) == (233, True, 0)
    assert (wu["in_target"], wu["off_by_bpm"]) == (True, 0)                              # HR 128 in 100-152
    assert rec["steps"][2]["in_target"] is None and rec["steps"][2]["off_by_s_per_km"] is None   # no target
    assert rec["done"]["compliance_score"] == 87


def test_laps_run_after_the_workout_are_listed_under_the_steps(ws):
    """Fix pack 2 m15: a jog home after the workout ended (laps without ``wktStepIndex``) is not in the steps; the record
    lists those laps (with their position in the run) under the steps, so they are no longer only in the total."""
    row, act = cached(FakeGarmin.add_structured_run("2026-11-23"))
    jog = {k: v for k, v in act["laps"][-1].items() if k not in ("wktStepIndex", "wktIndex", "directWorkoutComplianceScore")}
    act["laps"] += [dict(jog, distance=800.0, duration=300.0, intensityType="ACTIVE"),
                    dict(jog, distance=600.0, duration=240.0, intensityType="ACTIVE")]
    e = linked(pushed(cal(ws, "c_7f3a9c01"), STRUCTURED), row)
    rec = P.planned_vs_done(ws, e, TODAY, row=row, activity=act)
    assert rec["alignment"] == "steps" and [s["laps"] for s in rec["steps"]] == [[k] for k in range(8)]
    assert [x["i"] for x in rec["laps"]] == [8, 9]
    assert (rec["laps"][0]["distance_m"], rec["laps"][0]["duration_s"], rec["laps"][0]["avg_s_per_km"]) == (800, 300, 375)
    assert rec["laps"][1]["intensity_type"] == "active"
    assert "laps" not in P.planned_vs_done(ws, e, TODAY, row=row, activity=act, steps=False)     # a week answer: left out
    del act["laps"][8:]
    assert P.planned_vs_done(ws, e, TODAY, row=row, activity=act)["laps"] == []          # all inside the workout


def _laps(idx, metres=1000, secs=300):
    return [{"lapIndex": k + 1, "distance": float(metres), "duration": float(secs), "averageHR": 150.0 + k,
             "maxHR": 160.0, "wktStepIndex": x, "intensityType": "ACTIVE"} for k, x in enumerate(idx)]


def test_wkt_step_index_as_garmins_fit_or_connect_numbering_of_the_definitions():
    unrolled, defs = P.unroll(STRUCTURED)
    assert [d["fit"] for d in defs] == [0, 1, 2, 1, 2, 1, 2, 4]           # a repeat's children, then the repeat (3)
    assert [d["connect"] for d in defs] == [0, 2, 3, 2, 3, 2, 3, 4]       # the repeat group (1), then its children
    for idx in ([0, 1, 2, 1, 2, 1, 2, 4], [0, 2, 3, 2, 3, 2, 3, 4], list(range(8))):
        how, groups = P.align(_laps(idx), unrolled, defs)
        assert how == "lap_step" and groups == {k: [k] for k in range(8)}, idx


def test_a_one_step_repeat_gives_one_lap_per_round_and_a_split_step_sums_its_laps():
    steps = [step("warmup", "distance", 2000), repeat(4, step("interval", "time", 12)), step("cooldown", "lap", None)]
    unrolled, defs = P.unroll(steps)
    assert len(unrolled) == 6
    how, groups = P.align(_laps([0, 1, 1, 1, 1, 3]), unrolled, defs)       # FIT: WU 0, hill 1, repeat 2, CD 3
    assert how == "lap_step" and groups == {0: [0], 1: [1], 2: [2], 3: [3], 4: [4], 5: [5]}
    how, groups = P.align(_laps([0, 0, 1, 2]), *P.unroll([step("warmup", "distance", 2000), step("interval", "distance", 5000),
                                                          step("cooldown", "distance", 1000)]))
    assert how == "lap_step" and groups == {0: [0, 1], 1: [2], 2: [3]}
    m = P.lap_metrics(_laps([0, 0], metres=1000, secs=300))
    assert (m["distance_m"], m["duration_s"], m["avg_s_per_km"], m["avg_hr"]) == (2000, 600, 300, 150)


# ----------------------------------------------------------------------------- fix pack 2 R7: every reading, weighed
def _s(kind):
    return step(kind, "time", 60)


#: The review's alignment simulator: seven plans, each run complete, stopped early, with one step
#: split into two laps, and split then stopped, under the three numberings ``wktStepIndex`` may use.
SIM_PLANS = {
    "wu+4x(run,rest)+cd": [_s("warmup"), repeat(4, _s("interval"), _s("recovery")), _s("cooldown")],
    "wu+4x(run,rest)skip+cd": [_s("warmup"), repeat(4, _s("interval"), _s("recovery"), skip_last=True), _s("cooldown")],
    "4x(run,rest)+cd": [repeat(4, _s("interval"), _s("recovery")), _s("cooldown")],
    "wu+6xhill+cd": [_s("warmup"), repeat(6, _s("interval")), _s("cooldown")],
    "wu+2x(3x(run,rest),rest)+cd": [_s("warmup"), repeat(2, repeat(3, _s("interval"), _s("recovery")), _s("rest")),
                                    _s("cooldown")],
    "wu+3x(a,b)+2x(c,d)+cd": [_s("warmup"), repeat(3, _s("interval"), _s("recovery")),
                              repeat(2, _s("interval"), _s("recovery")), _s("cooldown")],
    "wu+run+cd": [_s("warmup"), _s("interval"), _s("cooldown")],
}
NUMBERINGS = ("unrolled", "fit", "connect")


def _sim_cases(n):
    """``{family: {case: the step of each lap}}``: complete, stopped after ``cut`` steps, step ``sp`` split in two laps,
    and split then stopped."""
    out = {"full": {"full": list(range(n))},
           "stop": {f"stop@{cut}": list(range(cut)) for cut in range(1, n)},
           "split": {f"split{sp}": sorted(list(range(n)) + [sp]) for sp in range(n)},
           "split+stop": {f"split{sp}+stop@{cut}": sorted(list(range(cut)) + [sp])
                          for sp in range(n) for cut in range(sp + 1, n)}}
    return out


def _sim_laps(truth, unrolled, defs, numbering, intensity):
    return [dict({"wktStepIndex": j if numbering == "unrolled" else defs[j][numbering], "distance": 100.0,
                  "duration": 30.0}, **({"intensityType": unrolled[j]["kind"].upper()} if intensity else {}))
            for j in truth]


def _placed(groups):
    return {k: j for j, ks in groups.items() for k in ks}


@pytest.mark.parametrize("intensity", [True, False], ids=["intensity", "no-intensity"])
@pytest.mark.parametrize("family", ["full", "stop", "split", "split+stop"])
@pytest.mark.parametrize("numbering", NUMBERINGS)
@pytest.mark.parametrize("plan", list(SIM_PLANS))
def test_simulated_runs_never_put_a_lap_on_the_wrong_step(plan, numbering, family, intensity):
    """Fix pack 2 R7: whatever the numbering, a complete run, a run stopped early (inside a repeat too) and a step split
    into two laps (summed) put every lap on its own step. Only when the laps' data are exactly those of another run of
    the same plan, step by step (each lap on the step of the lap before, split, or on the next), under any numbering, are
    they listed alone (a one-step repeat: three laps of the hill index are three rounds, or a split round and the
    next); a complete run never is."""
    unrolled, defs = P.unroll(SIM_PLANS[plan])
    n = len(unrolled)

    def data(nb, truth):
        return [(x["wktStepIndex"], x.get("intensityType")) for x in _sim_laps(truth, unrolled, defs, nb, intensity)]

    def runs(count):                                   # every step-by-step run of ``count`` laps from the first step
        for moves in itertools.product((0, 1), repeat=count - 1):
            seq = [0]
            for mv in moves:
                seq.append(seq[-1] + mv)
            if seq[-1] < n:
                yield seq
    for name, truth in _sim_cases(n)[family].items():
        how, groups = P.align(_sim_laps(truth, unrolled, defs, numbering, intensity), unrolled, defs)
        if how == "laps_only":
            mine = data(numbering, truth)
            twin = next((t for nb in NUMBERINGS for t in runs(len(truth)) if t != truth and data(nb, t) == mine), None)
            assert family != "full" and twin, (name, "listed alone but not ambiguous")
            continue
        assert how == "lap_step" and _placed(groups) == dict(enumerate(truth)), (name, how, groups)


def test_the_reviews_three_cases_are_placed_right():
    """One each: an early stop inside a repeat under Connect numbering went on the wrong steps; a
    split step under the unrolled reading was never summed; a split in an early round under FIT moved to the next round."""
    unrolled, defs = P.unroll(SIM_PLANS["wu+4x(run,rest)+cd"])          # WU, 4 × (run, rest), CD: 10 steps
    # stopped in round 2's rest, Connect numbering (WU 0, repeat 1, run 2, rest 3, CD 4)
    assert P.align(_laps([0, 2, 3, 2, 3]), unrolled, defs) == ("lap_step", {0: [0], 1: [1], 2: [2], 3: [3], 4: [4]})
    # the warm-up split into two laps, unrolled numbering: both laps are the warm-up's (summed)
    how, groups = P.align(_laps([0, 0] + list(range(1, 10))), unrolled, defs)
    assert how == "lap_step" and groups[0] == [0, 1] and groups[9] == [10]
    # round 1's run split into two laps, FIT numbering (WU 0, run 1, rest 2, repeat 3, CD 4): the second half stays
    how, groups = P.align(_laps([0, 1, 1, 2, 1, 2, 1, 2, 1, 2, 4]), unrolled, defs)
    assert how == "lap_step" and groups[1] == [1, 2] and groups[2] == [3] and groups[9] == [10]


def test_the_laps_intensity_decides_between_readings_that_fit_equally():
    """Two readings fit with one planned step passed over each (a lap missing): the unrolled one (WU, a split run, rest,
    rest of round 2) and FIT's (WU, run, the next round's run, rest, the second repeat's run). The laps' intensity
    decides; without one (or when every lap says ACTIVE) the laps are listed alone."""
    unrolled, defs = P.unroll([_s("warmup"), repeat(2, _s("interval"), _s("recovery")),
                               repeat(2, _s("interval"), _s("recovery")), _s("cooldown")])

    def laps(*kinds):
        return [dict(lap, intensityType=kd) for lap, kd in zip(_laps([0, 1, 1, 2, 4]), kinds)]
    how, groups = P.align(laps("WARMUP", "INTERVAL", "INTERVAL", "RECOVERY", "RECOVERY"), unrolled, defs)
    assert how == "lap_step" and groups == {0: [0], 1: [1, 2], 2: [3], 4: [4]}
    how, groups = P.align(laps("WARMUP", "ACTIVE", "INTERVAL", "REST", "ACTIVE"), unrolled, defs)
    assert how == "lap_step" and groups == {0: [0], 1: [1], 3: [2], 4: [3], 5: [4]}
    assert P.align(laps(*["ACTIVE"] * 5), unrolled, defs) == ("laps_only", {})
    assert P.align(_laps([0, 1, 1, 2, 4]), unrolled, defs)[0] == "laps_only"   # _laps: every lap ACTIVE


def test_laps_without_a_step_index_align_by_count_else_are_listed_alone(ws):
    row, act = cached(FakeGarmin.add_free_run("2026-11-23"))             # two laps, no workout
    rec = P.planned_vs_done(ws, linked(cal(ws, "c_7f3a9c01"), row), TODAY, row=row, activity=act)   # 11 steps, 2 laps
    assert rec["alignment"] == "laps_only" and rec["steps"] == [] and len(rec["laps"]) == 2
    assert rec["laps"][0]["i"] == 0 and rec["laps"][0]["distance_m"] == 2100
    e = linked(pushed(cal(ws, "c_7f3a9c01"), [step("interval", "distance", 2100, ("pace", 280, 290)),
                                              step("interval", "distance", 2000, ("pace", 290, 300))]), row)
    rec = P.planned_vs_done(ws, e, TODAY, row=row, activity=act)
    assert rec["alignment"] == "steps" and [s["from"] for s in rec["steps"]] == ["lap", "lap"] and rec["laps"] == []
    assert rec["steps"][0]["avg_s_per_km"] == 286 and rec["steps"][0]["in_target"] is True
    assert rec["steps"][1]["avg_s_per_km"] == 300 and rec["steps"][1]["in_target"] is True


def test_a_session_planned_as_one_step_takes_all_the_laps_of_its_run(ws):
    """Fix pack 1 (fix 13b): "6 km easy" as ONE step run with 1 km auto-laps is not "laps that don't line up": every lap
    belongs to the one step (the step row is their sum; the laps are listed under it)."""
    row, act = cached(FakeGarmin.add_free_run("2026-11-23"))             # two laps, no workout
    e = linked(pushed(cal(ws, "c_7f3a9c01"), [step("interval", "distance", 4100, ("pace", 280, 300))]), row)
    rec = P.planned_vs_done(ws, e, TODAY, row=row, activity=act)
    assert rec["alignment"] == "steps" and len(rec["steps"]) == 1
    st = rec["steps"][0]
    assert st["from"] == "single_step" and st["laps"] == [0, 1]
    assert st["distance_m"] == sum(x["distance_m"] for x in rec["laps"]) == 4100        # the sum of the two laps
    assert st["duration_s"] == sum(x["duration_s"] for x in rec["laps"])
    assert st["avg_s_per_km"] == P.pace(st["duration_s"], st["distance_m"]) and st["in_target"] is not None
    assert [x["i"] for x in rec["laps"]] == [0, 1]                      # the laps are listed under it
    # one lap for one step stays "lap"; several steps and several laps still list the laps alone
    how, groups = P.align(act["laps"][:1], *P.unroll([step("interval", "distance", 2100)]))
    assert how == "lap" and groups == {0: [0]}
    assert P.align(act["laps"], *P.unroll(STRUCTURED))[0] == "laps_only"       # 8 steps, 2 laps: listed alone


def test_laps_of_another_workout_are_listed_alone_not_taken_by_a_one_step_plan_or_by_count():
    """Fix pack 2 m12: the single-step rule (and the lap count) apply only to laps without ``wktStepIndex``: laps that
    carry another workout's step indices are listed on their own."""
    one = P.unroll([step("interval", "distance", 6000)])
    assert P.align(_laps([3, 4, 5]), *one) == ("laps_only", {})
    three = P.unroll([step("warmup", "distance", 2000), step("interval", "distance", 5000), step("cooldown", "distance", 1000)])
    assert P.align(_laps([5, 6, 7]), *three) == ("laps_only", {})
    free = [{k: v for k, v in lap.items() if k != "wktStepIndex"} for lap in _laps([0, 0, 0])]
    assert P.align(free, *one) == ("single_step", {0: [0, 1, 2]})           # auto-laps without an index: as before
    assert P.align(free, *three) == ("lap", {0: [0], 1: [1], 2: [2]})


def test_nothing_is_too_low_for_a_step_that_says_stay_under(ws):
    """The cap goes to Garmin as 100-152 (``hr_cap_floor_bpm``): 97 bpm is under it, so in target; a real range keeps its low."""
    row, act = cached(FakeGarmin.add_structured_run("2026-11-23"))
    def warm_up(hr, low, floor=100):
        ws.settings.hr_cap_floor_bpm = floor
        plan = [step("warmup", "distance", 1500, ("hr", low, 152)), *STRUCTURED[1:]]
        a = copy.deepcopy(act)
        a["laps"][0]["averageHR"] = hr
        r = P.planned_vs_done(ws, linked(pushed(cal(ws, "c_7f3a9c01"), plan), row), TODAY, row=row, activity=a)["steps"][0]
        return r["avg_hr"], r["in_target"], r["off_by_bpm"]
    assert warm_up(97, 100) == (97, True, 0) and warm_up(155, 100) == (155, False, 3)
    assert warm_up(97, 120) == (97, False, -23) and warm_up(75, 80, floor=80) == (75, True, 0)


def test_in_target_uses_the_range_only_pace_and_hr():
    pace = {"by": "pace", "low_s_per_km": 232, "high_s_per_km": 238}
    assert P.in_target(pace, {"avg_s_per_km": 241}) == {"in_target": False, "off_by_s_per_km": 3, "off_by_bpm": None}
    assert P.in_target(pace, {"avg_s_per_km": 229})["off_by_s_per_km"] == -3
    assert P.in_target(pace, {"avg_s_per_km": 238}) == {"in_target": True, "off_by_s_per_km": 0, "off_by_bpm": None}
    hr = {"by": "hr", "low_bpm": 140, "high_bpm": 152}
    assert P.in_target(hr, {"avg_hr": 155}) == {"in_target": False, "off_by_s_per_km": None, "off_by_bpm": 3}
    assert P.in_target(hr, {"avg_hr": None})["in_target"] is None
    assert P.in_target(hr, {"avg_hr": None}, hr_floor=100)["in_target"] is None
    assert P.in_target({"by": "none"}, {"avg_s_per_km": 300})["in_target"] is None


# ============================================================================= the done side, differences, series
def test_the_done_summary_differences_and_series_link(ws):
    row, act = cached(FakeGarmin.add_structured_run("2026-11-23"))
    rec = P.planned_vs_done(ws, linked(cal(ws, "c_7f3a9c01"), row), TODAY, row=row, activity=act)
    d = rec["done"]
    assert (d["distance_m"], d["duration_s"], d["avg_s_per_km"], d["avg_hr"], d["max_hr"]) == (5050, 1500, 297, 149, 176)
    assert (d["moving_s"], d["elapsed_s"], d["avg_cadence_spm"], d["elev_gain_m"], d["avg_power_w"]) == (1491, 1512, 168, 41, 241)
    assert d["training_effect"] == {"aerobic": 3.4, "anaerobic": 1.1} and d["load"] == 142.3
    assert (d["compliance_score"], d["feel"], d["rpe"]) == (87, 75, 60)                  # Garmin's score, feel, effort
    assert d["hr_zones_s"] == [135, 540, 435, 285, 105] and d["hr_zones_low_bpm"] == [115, 130, 145, 160, 175]
    assert d["weather"] == {"temp_c": 3.9, "feels_like_c": 1.1, "dew_point_c": -0.6, "humidity_pct": 81, "wind_kph": 14.5,
                            "gust_kph": 25.7, "wind_dir_deg": 250, "condition": "cloudy"}
    assert d["location"] == {"level": "none"} and d["detail"] == "full" and d["start_local"] == "2026-11-23T06:41:12"
    assert rec["session"] == {"id": "c_7f3a9c01", "date": "2026-11-23", "slot": None, "sport": "run", "status": "short",
                              "match": "auto", "shift_days": 0, "frozen": False, "note": "Track"}
    est = rec["planned"]["duration_s_estimate"]
    assert rec["differences"] == {"distance_m": 5050 - 11000, "duration_s": 1500 - est,
                                  "avg_s_per_km": 297 - round(est / 11)}
    assert rec["series"] == {"available": ["t", "dist_m", "hr", "speed", "gap_speed", "cadence", "elev_m", "power", "temp_c"],
                             "samples": 1500, "interval_s": 1, "href": f"/api/activities/{row['id']}/series"}
    assert rec["kind"] == "planned-vs-done" and rec["schema"] == 1


def test_without_the_full_activity_the_record_uses_the_index_row_then_the_headline(ws):
    row, _ = cached(FakeGarmin.add_free_run("2026-11-23"))
    e = linked(cal(ws, "c_7f3a9c01"), row)
    rec = P.planned_vs_done(ws, e, TODAY, row=dict(row, detail="none"))
    assert rec["done"]["distance_m"] == 4100 and rec["done"]["detail"] == "none" and rec["done"]["weather"] is None
    assert rec["series"] is None and rec["alignment"] == "none" and rec["steps"] == []
    rec = P.planned_vs_done(ws, e, TODAY)                                    # nothing in the cache at all
    assert rec["done"]["distance_m"] == 4100 and rec["done"]["avg_hr"] == 149 and rec["done"]["name"] is None


def test_a_weather_cached_before_b3_is_converted_when_read():
    assert A.stored_weather({"temp": 50, "windSpeed": 10, "weatherTypeDTO": {"desc": "Rain"}}) == \
        {"temp_c": 10, "wind_kph": 16.1, "condition": "rain"}
    assert A.stored_weather({"temp_c": 10, "wind_kph": 16.1}) == {"temp_c": 10, "wind_kph": 16.1}
    assert A.stored_weather(None) == {}


def test_interval_s_comes_from_the_t_column():
    assert P.interval_s([0, 1, 2, 3]) == 1
    assert P.interval_s([0, 2, 4, 6, 8]) == 2
    assert P.interval_s([0, 1, 2, 3, 63, 64, 65]) == 1                       # a pause doesn't change it
    assert P.interval_s([0, 1.1, 2.2, 3.3]) == 1.1 and P.interval_s([5]) is None


def test_series_view_columns_and_every_averaging():
    ser = {"t": [0, 1, 2, 3, 4, 5, 6], "dist_m": [0, 3, 6, 9, 12, 15, 18], "hr": [100, 102, 104, 106, 108, 110, 112],
           "speed": [3.0, 3.0, 3.1, 3.1, 3.2, 3.2, 3.3]}
    v = P.series_view(ser, channels=["hr", "nope"])
    assert v == {"columns": {"t": ser["t"], "hr": ser["hr"]}, "samples": 7, "interval_s": 1}
    v = P.series_view(ser, every=5)
    assert v["columns"] == {"t": [0, 5], "dist_m": [12, 18], "hr": [104, 111], "speed": [3.08, 3.25]}
    assert v["samples"] == 2 and v["interval_s"] == 5


def test_imperial_changes_no_number(ws):
    row, act = cached(FakeGarmin.add_structured_run("2026-11-23"))
    e = linked(pushed(cal(ws, "c_7f3a9c01"), STRUCTURED), row)
    metric = P.planned_vs_done(ws, e, TODAY, row=row, activity=act)
    ws.settings.units = "imperial"
    assert P.planned_vs_done(ws, e, TODAY, row=row, activity=act) == metric


# ============================================================================= a week or a block
def test_a_week_answer_has_records_weeks_and_extras_without_steps_unless_asked(ws):
    row, act = cached(FakeGarmin.add_structured_run("2026-11-23"))
    extra, _ = cached(FakeGarmin.add_free_run("2026-11-22"))
    ride, _ = cached(FakeGarmin.add_other_activity("2026-11-21"))
    linked(cal(ws, "c_7f3a9c01"), row)
    out = P.planned_vs_done_range(ws, dt.date(2026, 11, 16), dt.date(2026, 11, 29), TODAY, [row, extra, ride],
                                  load_activity={row["id"]: act}.get)
    assert [r["session"]["id"] for r in out["records"]] == ["c_7f3a9c01", "c_q1w2e3"]
    assert all("steps" not in r and "laps" not in r and "steps" not in r["planned"] for r in out["records"])
    assert out["records"][0]["alignment"] == "steps" and out["records"][0]["series"]["samples"] == 1500
    assert [x["id"] for x in out["extras"]] == [extra["id"]]
    w1, w2 = out["weeks"]
    # Nov 16-22: no session, an extra run, a ride (never counted); Nov 23-29: Monday's session (short), Wednesday's open
    assert (w1["week_start"], w1["planned_km"], w1["done_km"], w1["sessions"], w1["extras"], w1["extra_km"]) == \
        ("2026-11-16", 0.0, 4.1, 0, 1, 4.1)
    assert (w2["week_start"], w2["planned_km"], w2["done_km"], w2["sessions"], w2["short"], w2["missed"], w2["extras"]) == \
        ("2026-11-23", 19.0, 5.05, 2, 1, 0, 0)
    assert w2["planned_time_s"] == sum(r["planned"]["duration_s_estimate"] for r in out["records"])
    full = P.planned_vs_done_range(ws, dt.date(2026, 11, 23), dt.date(2026, 11, 23), TODAY, [row], steps=True)
    assert "steps" in full["records"][0] and full["records"][0]["planned"]["steps"]
    json.dumps(out)                                                          # plain JSON all the way


def test_load_reads_the_index_row_and_the_cached_activity(tmp_path):
    row, act = cached(FakeGarmin.add_structured_run("2026-11-23"))
    assert P.load(tmp_path, row["id"]) == (None, None)
    A.write_index(tmp_path, A.merge_rows(A.new_index("t"), [row]))
    A.write_activity(tmp_path, row["id"], act)
    got_row, got = P.load(tmp_path, row["id"])
    assert got_row == row and got["summary"]["distance"] == 5050.0
    (tmp_path / "garmin-cache" / "activities.json").write_text("junk", encoding="utf-8")
    assert P.load(tmp_path, row["id"])[0] is None                            # a damaged cache is disposable
