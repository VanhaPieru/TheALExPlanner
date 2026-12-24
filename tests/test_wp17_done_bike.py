"""WP17 M7 D3: a done ride step by step, and what the core offers a sport for its done sessions (docs/
planned-vs-done.md#bike, #privacy, #done-per-sport; ``alex/planned_done.py``, ``SportModule.judges_power`` /
``done_rows`` / ``detail_calls``).

**The rides are made up** (``made_up_ride``): nobody has looked at a real one done from a pushed workout. The keys are those
the app already keeps of a lap and of the series (``averagePower``, ``directPower``, read on runs); every value is invented.

1 the steps and their watts; 2 thin data; 3 the chart's series; 4 a run stays a run; 5 an AI; 6 a sport's own rows and
its own requests; 7 the refusal of a max HR mark, and the predictor for a rider first."""
import datetime as dt
import json

import pytest

pytest.importorskip("fastapi")
pytest.importorskip("httpx")

import fakes
from test_wp17_bike import benv, entry, renv, ride_ws  # noqa: F401
from test_wp17_bike_garmin import ride
from test_wp17_strength_garmin import garmin, get, ok, push, run_session  # noqa: F401

from alex import activities as A
from alex import activities_read as AR
from alex import ai_activities as AI
from alex import model as M
from alex import planned_done as P
from alex.sports import get_sport

FakeGarmin = fakes.FakeGarmin
RUN, BIKE, STRENGTH = get_sport("run"), get_sport("bike"), get_sport("strength")
DAY, AFTER = "2026-11-02", (2026, 11, 3)
RUN_ONLY = ("directRunCadence", "directDoubleCadence", "directFractionalCadence", "directGradeAdjustedSpeed",
            "directVerticalOscillation", "directGroundContactTime", "directStrideLength", "directVerticalRatio")
WATTS = {"avg_power_w", "off_by_w"}

#: The SST ride of 1:15 at an FTP of 250 as somebody rode it: (step, kind, metres, seconds, watts, bpm).
SST = [(0, "warmup", 4700, 600, 142, 118), (1, "interval", 11600, 1200, 228, 156), (2, "recovery", 2300, 300, 131, 128),
       (3, "interval", 11200, 1200, 212, 161), (4, "interval", 4800, 600, 190, 140), (5, "cooldown", 4000, 600, 120, 121)]


def made_up_ride(date, laps=SST, workout_id=1, meter=True, hr=True, stop_before=None, **kw):
    """A MADE-UP ride: one lap per row of ``laps`` (a step of None: outside the workout), its watts and heart rate on the
    lap and on every second. ``stop_before``: (lap, seconds) stood still at the end of the lap before."""
    without = RUN_ONLY + (() if meter else ("directPower",)) + (() if hr else ("directHeartRate",))
    kw.setdefault("name", "Morning Ride")
    i = FakeGarmin._rich(date, "road_biking", [(kind, m, s) for _, kind, m, s, _, _ in laps], workout_id=workout_id,
                         without=without, **kw)
    a = FakeGarmin.A[i]
    watts, beats, clock_, t = [], [], [], 0
    for k, (lap, (step, _kind, _m, secs, w, bpm)) in enumerate(zip(a["laps"], laps)):
        lap.pop("averageRunCadence"), lap.pop("maxRunCadence"), lap.pop("directWorkoutComplianceScore", None)
        if step is None:
            lap.pop("wktStepIndex", None)
        elif workout_id:
            lap["wktStepIndex"] = step
        if meter and w is not None:
            lap["averagePower"] = float(w)
        if hr:
            lap["averageHR"], lap["maxHR"] = float(bpm), float(bpm + 6)
        else:
            lap.pop("averageHR"), lap.pop("maxHR")
        clock_ += range(t, t + secs)
        t += secs
        if stop_before and stop_before[0] == k + 1:
            t += stop_before[1]
            lap["elapsedDuration"] += stop_before[1]
        watts += [float(w or 0) + (20 if s % 2 else -20) for s in range(secs)]             # it jumps every second
        beats += [float(bpm)] * secs
    a["series"]["sumElapsedDuration"] = [float(x) for x in clock_]
    if meter:
        a["series"]["directPower"] = watts
    if hr:
        a["series"]["directHeartRate"] = beats
    dto, row = a["summary"]["summaryDTO"], a["row"]
    dto["directWorkoutComplianceScore"] = None
    dto["elapsedDuration"] = float(t)
    dto["averageRunCadence"] = dto["maxRunCadence"] = row["averageRunningCadenceInStepsPerMinute"] = None
    if meter:
        row["avgPower"] = dto["averagePower"] = float(round(sum(x[3] * (x[4] or 0) for x in laps) / sum(x[3] for x in laps)))
    else:
        for k in ("avgPower", "maxPower", "normPower"):
            row.pop(k)
    if not hr:
        row["averageHR"] = row["maxHR"] = dto["averageHR"] = dto["maxHR"] = None
    return i


def with_watts(aid, watts=250.0):
    """The same on a run of the fake: watts on every lap, as a running power meter gives."""
    for lap in FakeGarmin.A[aid]["laps"]:
        lap["averagePower"] = watts
    return aid


def cached(aid):
    """The cache's record of an activity of the fake, built as a read builds it."""
    a = FakeGarmin.A[aid]
    g = fakes.FakeGarmin()
    return A.build_activity(a["row"], g.get_activity(aid), g.get_activity_laps(aid), g.get_activity_details(aid, maxchart=10000, maxpoly=0),
                            fetched_at="2026-11-03T08:00:00")


def linked(aid, sport="bike", workout="wo_bike_sst", **size):
    e = entry(workout, **(size or {"duration": "1:15"}))
    e.actual = M.Actual(activity_id=aid, match="manual")
    assert e.sport == sport
    return e


def record(aid, ws=None, **kw):
    act = cached(aid)
    return P.planned_vs_done(ws or ride_ws(), linked(aid), dt.date(2026, 11, 3), row=A.index_row(FakeGarmin.A[aid]["row"]),
                             activity=act, **kw)


def pushed_ride(env, clock, *a, **kw):
    """A session pushed, ridden (made up) and read: its id and the activity's."""
    s = ride(env, date=DAY)
    push(env)
    wid = get(env, s["id"])["garmin"]["workout_id"]
    clock.set(*AFTER)
    aid = made_up_ride(DAY, *a, workout_id=wid, **kw)
    ok(env.post("/api/activities/read", {"from": "2026-10-20"}))
    return s["id"], aid


def done(env, sid):
    return ok(env.get(f"/api/calendar/{sid}/planned-vs-done"))


@pytest.fixture(autouse=True)
def fake():
    fakes.install()
    FakeGarmin.reset()
    yield
    FakeGarmin.reset()


# ----------------------------------------------------------------------------- 1 the steps and their watts
def test_a_ride_from_a_pushed_workout_is_judged_by_its_watts(renv, clock):
    sid, _aid = pushed_ride(renv, clock)
    r = done(renv, sid)
    assert (r["planned"]["source"], r["alignment"], r["laps"]) == ("pushed", "steps", [])
    assert [(s["avg_power_w"], s["avg_hr"], s["in_target"], s["off_by_w"]) for s in r["steps"]] == [
        (142, 118, True, 0), (228, 156, True, 0), (131, 128, True, 0), (212, 161, False, -8), (190, 140, False, 2),
        (120, 121, False, -20)]
    assert all(s["off_by_bpm"] is None and s["off_by_s_per_km"] is None for s in r["steps"])
    assert r["steps"][0]["distance_m"] == 4700 and r["done"]["avg_power_w"] == 186


def test_split_laps_are_averaged_by_their_time():
    halves = SST[:1] + [(1, "interval", 9000, 900, 240, 150), (1, "interval", 2600, 300, 200, 160)] + SST[2:]
    s = record(made_up_ride(DAY, halves))["steps"][1]
    assert (s["laps"], s["duration_s"], s["avg_power_w"], s["avg_hr"], s["in_target"]) == ([1, 2], 1200, 230, 152, True)


def test_an_hr_target_is_judged_by_heart_rate_even_with_watts():
    ws = ride_ws()
    ws.profile.bike.ftp = None
    s = record(made_up_ride(DAY), ws)["steps"]
    assert (s[1]["avg_power_w"], s[1]["off_by_w"], s[1]["in_target"], s[1]["off_by_bpm"]) == (228, None, False, 4)


def test_a_cadence_stays_in_the_target_and_is_never_judged():
    ws = ride_ws()
    w = next(x for x in ws.workouts if x.id == "wo_bike_sst")
    w.blocks[0].cadence = M.Cadence(low=85, high=95)
    r = record(made_up_ride(DAY), ws)
    assert r["planned"]["steps"][0]["target"] == {"by": "power", "low_w": 140, "high_w": 188, "low_rpm": 85, "high_rpm": 95}
    assert r["steps"][0]["in_target"] is True
    alone = M.NormStep(step_type="interval", target=M.NormTarget(type="cadence", low=100, high=110))
    assert P.unroll([alone])[0][0]["target"] == {"by": "none", "low_rpm": 100, "high_rpm": 110}
    assert P.in_target({"by": "none", "low_rpm": 100, "high_rpm": 110}, {"avg_power_w": 200}, True)["in_target"] is None


def test_a_stop_moves_the_later_steps_on_the_charts_clock():
    s = record(made_up_ride(DAY, stop_before=(3, 900)))["steps"]
    assert [(x["start_s"], x["end_s"]) for x in s[1:4]] == [(600, 1800), (1800, 3000), (3000, 4200)]
    assert s[2]["duration_s"] == 300


def test_an_ftp_changed_later_judges_nothing_again(renv, clock):
    from test_wp17_bike_garmin import set_ftp
    sid, _aid = pushed_ride(renv, clock)
    before = done(renv, sid)["steps"]
    set_ftp(renv, 300)
    assert done(renv, sid)["steps"] == before


def test_a_ride_keeps_its_watts_after_cycling_is_put_away(renv, clock):
    sid, aid = pushed_ride(renv, clock)
    p = ok(renv.get("/api/profile"))
    ok(renv.put("/api/profile", {**p, "sports": ["run"]}))
    assert done(renv, sid)["steps"][1]["avg_power_w"] == 228


# ----------------------------------------------------------------------------- 2 thin data
def test_without_a_power_meter_nothing_is_said_of_power():
    r = record(made_up_ride(DAY, meter=False))
    assert r["alignment"] == "steps" and not any(WATTS & set(s) for s in r["steps"])
    assert all(s["in_target"] is None for s in r["steps"]) and r["steps"][1]["avg_hr"] == 156
    assert r["done"]["avg_power_w"] is None


def test_watts_all_at_zero_are_no_power_meter():
    r = record(made_up_ride(DAY, [(*x[:4], 0, x[5]) for x in SST]))
    assert not any(WATTS & set(s) for s in r["steps"]) and all(s["in_target"] is None for s in r["steps"])


def test_a_lap_without_watts_isnt_judged_and_isnt_zero():
    laps = [(*x[:4], None if x[0] == 1 else x[4], x[5]) for x in SST]
    s = record(made_up_ride(DAY, laps))["steps"]
    assert (s[1]["avg_power_w"], s[1]["in_target"], s[1]["off_by_w"]) == (None, None, None) and s[3]["off_by_w"] == -8


def test_with_neither_the_steps_have_their_times_and_km():
    s = record(made_up_ride(DAY, meter=False, hr=False))["steps"]
    assert all(x["avg_hr"] is None and x["in_target"] is None and not WATTS & set(x) for x in s)
    assert [(x["duration_s"], x["distance_m"]) for x in s[:2]] == [(600, 4700), (1200, 11600)]


def test_a_ride_stopped_early_leaves_the_last_steps_empty():
    s = record(made_up_ride(DAY, SST[:4]))["steps"]
    assert [x["from"] for x in s] == ["lap_step"] * 4 + ["none"] * 2
    assert s[4]["avg_power_w"] is None and s[4]["in_target"] is None and "start_s" not in s[4]


def test_a_ride_not_done_from_the_workout_lists_its_laps_with_their_watts():
    free = [(None, "active", 8000, 900, 180, 130), (None, "active", 9000, 1000, 205, 144)]
    r = record(made_up_ride(DAY, free, workout_id=None))
    assert (r["alignment"], r["steps"]) == ("laps_only", [])
    assert [(x["i"], x["avg_power_w"], x["avg_hr"]) for x in r["laps"]] == [(0, 180, 130), (1, 205, 144)]


def test_the_summary_alone_says_no_step(renv, clock):
    sid, aid = pushed_ride(renv, clock)
    ok(renv.delete("/api/activities/details"))
    r = done(renv, sid)
    assert (r["done"]["detail"], r["steps"], r["laps"], r["series"]) == ("none", [], [], None)


# ----------------------------------------------------------------------------- 3 the chart's series, an activity alone
def test_the_series_gives_the_power_averaged_over_30_seconds(renv, clock):
    sid, aid = pushed_ride(renv, clock)
    assert {"power", "hr"} <= set(done(renv, sid)["series"]["available"])
    s = ok(renv.get(f"/api/activities/{aid}/series", params={"channels": "power,hr", "every": 30}))
    assert s["samples"] == 150 and s["columns"]["t"][:3] == [0, 30, 60]
    assert s["columns"]["power"][0] == 142 and s["columns"]["power"][20] == 228            # not the 122 and 162 of each second


def test_a_ride_no_session_took_lists_its_laps_with_their_watts(renv, clock):
    clock.set(*AFTER)
    aid = made_up_ride(DAY, workout_id=None)
    ok(renv.post("/api/activities/read", {"from": "2026-10-20"}))
    r = ok(renv.get(f"/api/activities/{aid}/record"))
    assert r["status"] == "extra" and [x["avg_power_w"] for x in r["laps"]] == [x[4] for x in SST]
    p = ok(renv.get("/api/profile"))
    ok(renv.put("/api/profile", {**p, "sports": ["run"]}))                                 # not a sport in use: "other"
    r = ok(renv.get(f"/api/activities/{aid}/record"))
    assert r["status"] == "other" and "avg_power_w" not in r["laps"][0]


# ----------------------------------------------------------------------------- 4 a run stays a run
def test_a_run_with_watts_says_nothing_of_them(renv, clock):
    s = run_session(renv, DAY)
    push(renv)
    wid = get(renv, s["id"])["garmin"]["workout_id"]
    clock.set(*AFTER)
    aid = with_watts(FakeGarmin.add_structured_run(DAY, workout_id=wid))
    ok(renv.post("/api/activities/read", {"from": "2026-10-20"}))
    linked_, alone = done(renv, s["id"]), ok(renv.get(f"/api/activities/{aid}/record"))
    assert linked_["done"]["activity_id"] == aid and (linked_["steps"] or linked_["laps"]) and alone["laps"]
    for row in (*linked_["steps"], *linked_["laps"], *alone["laps"]):
        assert not (WATTS | {"start_s", "end_s"}) & set(row)
    for level in (2, 3):
        (x,) = ai(renv, level, view="planned_vs_done", steps=True, **{"from": DAY, "to": DAY})["sessions"]
        rows = [*x["steps"], *x["laps"], *ai_activity(renv, level)["laps"]]
        assert rows and not any(WATTS & set(row) for row in rows)


def test_only_a_sport_that_says_so_judges_power():
    assert [m.judges_power() for m in (RUN, STRENGTH, BIKE)] == [False, False, True]
    assert all(m.done_rows({"steps": []}, {}) is None for m in (RUN, STRENGTH, BIKE))
    assert [len(m.detail_calls()) for m in (RUN, STRENGTH, BIKE)] == [0, 1, 0]                 # strength: its sets (D4)
    target, m = {"by": "power", "low_w": 220, "high_w": 235}, {"avg_power_w": 212}
    assert P.in_target(target, m) == {"in_target": None, "off_by_s_per_km": None, "off_by_bpm": None}
    assert P.in_target(target, m, True)["off_by_w"] == -8


# ----------------------------------------------------------------------------- 5 an AI
HEAD = {"X-Alex-Client": "mcp; tests"}
NEVER = ("Morning Ride", "Ville-Fictive", "note", "start_s", "directPower", "pat.inventee")


def ai(env, level, **kw):
    return ok(env.get("/api/activities/ai", params={"level": level, **kw}, headers=HEAD))


def ai_activity(env, level):
    listed = ai(env, level, view="activities", **{"from": DAY, "to": DAY})["activities"]
    return ai(env, level, view="activity", activity=listed[0]["id"])


@pytest.mark.parametrize("level", [2, 3])
def test_an_ai_gets_a_rides_watts_and_gaps(renv, clock, level):
    sid, aid = pushed_ride(renv, clock)
    out = ai(renv, level, view="planned_vs_done", steps=True, **{"from": DAY, "to": DAY})
    (s,) = out["sessions"]
    assert [(x["avg_power_w"], x["avg_hr"], x["in_target"], x["off_by_w"]) for x in s["steps"]][3] == (212, 161, False, -8)
    one = ai_activity(renv, level)
    assert [x["avg_power_w"] for x in one["laps"]] == [x[4] for x in SST]
    text = json.dumps([out, one], ensure_ascii=False)
    assert not [w for w in NEVER if w in text.replace('"level_note"', "").replace(AI.NEVER, "")] and str(aid) not in text
    assert (DAY in text) is (level == 2) and (sid in text) is (level == 2)


# ----------------------------------------------------------------------------- 6 a sport's own rows, its own requests
def test_a_sports_own_rows_take_the_place_of_the_steps(monkeypatch):
    seen = []

    def rows(self, plan, activity):
        seen.append(plan)
        return {"lines": [{"line": 1, "done": len(activity["laps"])}]}
    monkeypatch.setattr(type(BIKE), "done_rows", rows)
    aid = made_up_ride(DAY)
    r = record(aid)
    assert (r["alignment"], r["steps"], r["laps"], r["lines"]) == ("lines", [], [], [{"line": 1, "done": 6}])
    assert len(seen[0]["steps"]) == 6 and [n.kind for n in seen[0]["norm_steps"]][1] == "repeat" and seen[0]["source"] == "current"
    assert "lines" not in record(aid, steps=False)
    alone = P.activity_record(None, cached(aid), aid, "bike")
    assert seen[-1] is None and alone["lines"] and alone["laps"] == []
    assert "lines" not in P.activity_record(None, cached(aid), aid) and "lines" not in P.activity_record(None, None, aid, "bike")
    when, num = AI.When(2, dt.date(2026, 11, 2)), AI.Numbering()
    assert AI.record(r, 2, when, num)["lines"] == [{}]                    # nothing reaches an AI that no list names


def test_a_sport_that_answers_its_laps_keeps_the_shared_list(monkeypatch):
    monkeypatch.setattr(type(BIKE), "done_rows", lambda self, plan, activity: {"alignment": "laps_only", "laps": [{"i": 0}]})
    r = record(made_up_ride(DAY))
    assert (r["alignment"], r["steps"], r["laps"]) == ("laps_only", [], [{"i": 0}]) and "lines" not in r


def test_the_requests_of_a_fetch_are_counted(renv, clock, monkeypatch):
    sid, aid = pushed_ride(renv, clock)
    assert ok(renv.post(f"/api/activities/{aid}/fetch"))["requests"] == 5
    asked = []

    def sets(self, activity_id):
        asked.append(activity_id)
        return {"exerciseSets": [{"setType": "ACTIVE", "startTime": "2026-11-02T10:00:00", "latitude": -61.5}]}
    monkeypatch.setattr(FakeGarmin, "get_activity_exercise_sets", sets, raising=False)
    monkeypatch.setattr(type(BIKE), "detail_calls", lambda self: (
        ("sets", "get_activity_exercise_sets", lambda a: A.pick(a.get("exerciseSets"), ("setType", "latitude"))),
        ("laps", "get_activity_exercise_sets", lambda a: "never")))
    assert ok(renv.post(f"/api/activities/{aid}/fetch"))["requests"] == 7 and asked == [aid, aid]
    act = A.read_activity(renv.folder, aid)
    assert act["sets"] == [{"setType": "ACTIVE"}] and len(act["laps"]) == 6                 # a part never takes a core one's place
    assert act["garmin_sizes"]["sets"] > 0

    def refused(self, activity_id):
        raise RuntimeError("no sets")
    monkeypatch.setattr(FakeGarmin, "get_activity_exercise_sets", refused, raising=False)
    assert ok(renv.post(f"/api/activities/{aid}/fetch"))["requests"] == 7
    assert "sets" not in A.read_activity(renv.folder, aid)                                  # never read, which isn't "none"


def test_a_run_asks_for_five_requests_whatever_another_sport_adds(renv, clock, monkeypatch):
    monkeypatch.setattr(type(BIKE), "detail_calls", lambda self: (("sets", "nothing_like_it", list),))
    clock.set(*AFTER)
    aid = FakeGarmin.add_structured_run(DAY)
    ok(renv.post("/api/activities/read", {"from": "2026-10-20"}))
    assert ok(renv.post(f"/api/activities/{aid}/fetch"))["requests"] == 5


# ----------------------------------------------------------------------------- 7 two small things of D2
def test_a_mark_on_an_activity_of_no_sport_in_use_says_why(renv, clock):
    clock.set(*AFTER)
    walk = FakeGarmin.add_ride(DAY, type="walking", name="Walk")
    ok(renv.post("/api/activities/read", {"from": "2026-10-20"}))
    r = renv.put(f"/api/fitness/hr-marks/{walk}", {"mark": "real"})
    assert r.status_code == 422 and "is not of a sport you use" in r.text and "only runs" not in r.text


def test_the_predictor_of_someone_who_rides_first_is_asked_for_running(renv):
    p = ok(renv.get("/api/profile"))
    ok(renv.put("/api/profile", {**p, "sports": ["bike", "run"]}))
    assert renv.post("/api/fitness/predict", {}).status_code == 422                         # the first sport's: none for rides
    assert ok(renv.post("/api/fitness/predict", {"sport": "run"}))["efforts"] == []
