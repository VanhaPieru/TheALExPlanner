"""WP17 M5, the fix pack after the bike back end's review (docs/sports/bike.md).

1 a pushed ride keeps its time, type and texts when the FTP changes before it freezes; 2 a past change deleted from one
sport's side; 3 durations above 24:00; 4 the Fill beside a repeat without its last set; 5 inverted zones, the Rest step, the
cap's room; 6 the 300 km limit; 7 sources and the undo message; 8 the AI's scale_km; 9 quick add; 10 find and replace; 11 what
no test held (mutants)."""
import json

import pytest

import fakes
from test_wp17_bike import BIKE, benv, built, entry, renv, ride_ws, starter, zone_of  # noqa: F401
from test_wp17_bike_garmin import flat, ride, set_ftp
from test_wp17_bike_history import profile, put, stored
from test_wp17_strength import list_body, senv, session  # noqa: F401
from test_wp17_strength_garmin import dry, garmin, get, ok, push, run_session  # noqa: F401

from alex import model as M
from alex.engine import Engine
from alex.freeze import freeze, frozen_view
from alex.sports import get_sport
from alex.validate import validate

DAY = "2026-11-10"
STRENGTH = get_sport("strength")


def week(env, start, end, sport="bike"):
    (w,) = ok(env.get(f"/api/weeks?from={start}&to={end}"))
    return next(s for s in w["sports"] if s["sport"] == sport)


def ics_event(env, text):
    """The .ics event whose title holds ``text``, unfolded."""
    ics = env.get("/api/export/ics").text.replace("\r\n ", "").replace("\r\n", "\n")
    return next(e for e in ics.split("BEGIN:VEVENT") if text in e.split("SUMMARY", 1)[-1].split("\n")[0])


def batch(env, *ops):
    return ok(env.post("/api/batch/preview", {"label": "x", "strict": True, "ops": list(ops)}))


# ----------------------------------------------------------------------------- 1 a pushed ride, the FTP, the freeze
KEPT = ("summary", "description", "type", "duration_s", "quality", "est_km")


def test_a_pushed_ride_keeps_its_day_when_the_ftp_changes_before_it_freezes(renv, clock):
    a = ride(renv, "wo_bike_sst", date="2026-10-28", duration="1:15")
    b = ride(renv, "wo_bike_30_30", date="2026-10-29")
    c = ride(renv, "wo_bike_long", date="2026-10-30", km=100)
    push(renv)
    before = week(renv, "2026-10-26", "2026-11-01")
    title = ics_event(renv, "30/30").split("SUMMARY", 1)[1].split("\n")[0]
    steps = ics_event(renv, "30/30").split("DESCRIPTION", 1)[1].split("\n")[0]
    set_ftp(renv, 300)
    clock.set(2026, 11, 2)
    after = week(renv, "2026-10-26", "2026-11-01")
    assert (after["time_sec"], after["total"], after["quality"]) == (before["time_sec"], before["total"], before["quality"])
    event = ics_event(renv, "30/30")
    assert event.split("SUMMARY", 1)[1].split("\n")[0] == title and event.split("DESCRIPTION", 1)[1].split("\n")[0] == steps
    snaps = [get(renv, x["id"])["frozen_snapshot"] for x in (a, b, c)]
    assert [s["duration_s"] for s in snaps][0] == 4500 and all(s["type"] and s["summary"] and s["duration_s"] for s in snaps)
    assert [s["quality"] for s in snaps] == [True, True, False]
    assert snaps[0]["est_km"] == 35 and not snaps[2].get("est_km")                          # km: the ride's own size
    done = ok(renv.get("/api/planned-vs-done", params={"from": "2026-10-26", "to": "2026-11-01"}))["records"]
    plans = {r["session"]["date"]: r["planned"] for r in done}
    assert plans["2026-10-28"]["duration_s_estimate"] == 4500 and plans["2026-10-28"]["quality"] is True
    assert plans["2026-10-29"]["duration_s_estimate"] == snaps[1]["duration_s"] and plans["2026-10-29"]["type"] == "bike_vo2max"


@pytest.mark.parametrize("change", ["zone", "workout", "deleted"])
def test_the_same_when_its_zone_or_its_workout_changes(renv, clock, change):
    a = ride(renv, "wo_bike_30_30", date="2026-10-29")
    push(renv)
    link = get(renv, a["id"])["garmin"]["pushed_snapshot"]
    if change == "zone":
        z = next(r["zone"] for r in ok(renv.get("/api/zones")) if r["zone"]["key"] == "bike_vo2max")
        ok(renv.put("/api/zones/bike_vo2max", {**z, "power": {"low_pct": 110, "high_pct": 125}}))
    else:
        w = ok(renv.get("/api/workouts/wo_bike_30_30"))
        w = w.get("workout", w)
        blocks = [dict(w["blocks"][0], note="other"), *w["blocks"][1:]] if change == "workout" else [
            {"id": "b1", "kind": "step", "type": "Ride", "ends": "Lap button"}]
        ok(renv.put("/api/workouts/wo_bike_30_30", {**w, "type": "bike_endurance", "blocks": blocks}))
    clock.set(2026, 11, 2)
    snap = get(renv, a["id"])["frozen_snapshot"]
    assert snap["type"] == "bike_vo2max" and snap["quality"] is True
    assert {k: snap[k] for k in KEPT} == {k: link[k] for k in KEPT} and snap["duration_s"] > 0


def test_the_words_of_today_while_the_library_still_builds_what_was_pushed(renv, clock):
    """A type is no part of what Garmin has: given another one after the push, the day freezes with it, as it shows it."""
    a = ride(renv, "wo_bike_30_30", date="2026-10-29")
    push(renv)
    w = ok(renv.get("/api/workouts/wo_bike_30_30"))
    ok(renv.put("/api/workouts/wo_bike_30_30", {**w.get("workout", w), "type": "bike_test"}))
    clock.set(2026, 11, 2)
    assert get(renv, a["id"])["frozen_snapshot"]["type"] == "bike_test"


def test_a_pushed_strength_session_keeps_its_day_too(senv, clock):
    s = session(senv, "Strength A", date="2026-10-28")
    push(senv)
    day = next(e for e in ok(senv.get("/api/calendar", params={"resolved": "true"})) if e["id"] == s["id"])
    w = ok(senv.get(f"/api/workouts/{senv.wid['Strength A']}"))
    w = w.get("workout", w)
    ok(senv.put(f"/api/workouts/{senv.wid['Strength A']}", {**w, "blocks": [dict(w["blocks"][0], sets=9), *w["blocks"][1:]]}))
    clock.set(2026, 11, 2)
    snap = get(senv, s["id"])["frozen_snapshot"]
    assert snap["lines"] == day["lines"] and snap["duration_s"] == day["duration_s"]
    assert snap["type"] == "strength" and snap["summary"] is not None


def test_a_run_s_link_keeps_its_day_like_the_others(renv):
    r = run_session(renv, "2026-10-28")
    push(renv)
    renv.ws()
    link = next(e for e in json.loads(renv.file_bytes())["calendar"] if e["id"] == r["id"])["garmin"]
    assert set(link["pushed_snapshot"]) == {"date", "name", "steps", *KEPT} and link["pushed_snapshot"]["est_km"] == r["km"]


def older(ws, workout, **size):
    """A ride frozen from a link of before the fix pack: steps only, and a library that builds something else now."""
    e = Engine(ws)
    day = e.resolve_day(entry(workout, date="2026-10-28", **size))
    p, version, _ = e.payload(day)
    en = entry(workout, date="2026-10-28", **size)
    en.garmin = M.GarminLink(workout_id=1, pushed_hash=version, pushed_snapshot=M.PushedSnapshot(
        date=en.date, name=day.name, steps=BIKE.normalise_garmin_steps(p)))
    ws.profile.bike.ftp = 300
    later = Engine(ws)
    import datetime as dt
    en = freeze(later, en, dt.datetime(2026, 11, 2, 8))
    return p, frozen_view(later, en), en


@pytest.mark.parametrize("workout, size", [("wo_bike_30_30", {}), ("wo_bike_sst", {"duration": "1:15"}), ("wo_bike_long", {"km": 100})])
def test_a_link_without_them_reads_the_time_and_the_steps_from_what_was_sent(workout, size):
    p, view, en = older(ride_ws(speed_kmh=25), workout, **size)
    assert en.frozen_snapshot.duration_s is None
    assert view.duration_s == pytest.approx(p["estimatedDurationInSecs"], abs=1)
    assert view.lines == BIKE.lines_from_norm(ride_ws(), en.frozen_snapshot.steps) == BIKE.event_lines(view)


def test_the_lines_of_a_ride_from_its_steps():
    ws = ride_ws()
    ws.workouts[0].blocks = [
        M.Block(id="b1", kind="step", type="Warm-up", ends="Lap button", target="none"),
        M.Block(id="b2", kind="repeat", reps=2, skip_last=True, blocks=[
            M.Block(id="b3", kind="step", type="Interval", ends="Time", time="20:00", target="bike_threshold",
                    cadence=M.Cadence(low=80, high=90)),
            M.Block(id="b4", kind="step", type="Recovery", ends="Time", time="5:00", target="bike_recovery", note="Easy")]),
        M.Block(id="b5", kind="step", type="Cool-down", ends="Distance", km=2, target="none")]
    _d, p, _s = built(ws, ws.workouts[0].id)
    steps = BIKE.normalise_garmin_steps(p)
    assert BIKE.lines_from_norm(ws, steps) == [
        "Warm-up until lap", "2 × [Interval 20:00 @ 228-263 W, 80-90 rpm, Recovery 5:00 @ 113-138 W · Easy] (none after the last)",
        "Cool-down 2 km"]
    assert BIKE.seconds_from_norm(steps, ws.profile) == 45 * 60 + round(2 / 28 * 3600)
    assert BIKE.lines_from_norm(ws, []) == [] and not BIKE.seconds_from_norm([], ws.profile)


# ----------------------------------------------------------------------------- 2 a past change, deleted from one side
BOTH = {"from": DAY, "run": {"paces": {"lt": "4:10"}}, "hr": {"max": 190}, "bike": {"ftp": 265},
        "sources": {"bike.ftp": {"method": "20-minute test", "date": "2026-11-09"}}}


@pytest.mark.parametrize("drop, left", [(("bike",), {"run", "hr"}), (("run", "hr"), {"bike", "sources"}), (("run",), {"hr", "bike", "sources"})])
def test_a_past_change_loses_one_sport_s_part(renv, clock, drop, left):
    put(renv, [BOTH])
    clock.set(2026, 11, 11)
    (h,) = stored(renv)["history"]
    assert h["applied"] is True and "sources" in h
    now = stored(renv)["bike"], stored(renv)["run"]
    put(renv, [{k: v for k, v in h.items() if k not in drop}])                     # the client may still send the sources
    (after,) = stored(renv)["history"]
    assert set(after) == left | {"from", "applied"} and all(after[k] == h[k] for k in left)
    assert (stored(renv)["bike"], stored(renv)["run"]) == now                      # the values in use stay


@pytest.mark.parametrize("change", [
    lambda h: h["bike"].update(ftp=270), lambda h: h["run"]["paces"].update(lt="4:00"), lambda h: h.pop("hr"),
    lambda h: h.update(note="x"), lambda h: (h.pop("bike"), h["run"]["paces"].update(lt="4:00")),
    lambda h: h["sources"]["bike.ftp"].update(method="other")])
def test_any_other_edit_of_a_past_change_is_still_refused(renv, clock, change):
    put(renv, [BOTH])
    clock.set(2026, 11, 11)
    (h,) = stored(renv)["history"]
    change(h)
    put(renv, [h], code=422)


# ----------------------------------------------------------------------------- 3 above 24:00
OVER = ("24:01", "30:00", "99:59")


def refused(r, code="util.duration_max"):
    """422 with ``code`` somewhere in the answer, as a code and not only as text."""
    assert r.status_code == 422, r.text
    assert f'"{code}"' in r.text, r.text
    return True


@pytest.mark.parametrize("duration", OVER)
def test_a_session_and_a_plan_day_last_24_hours_at_most(renv, duration):
    day = {"week": 1, "weekday": "Mon", "workout": "wo_bike_endurance", "duration": duration}
    body = {"id": "", "date": "2026-11-02", "sport": "bike", "workout": "wo_bike_endurance", "overrides": {}, "removed": [],
            "added": [], "duration": duration}
    assert refused(renv.post("/api/calendar", body))
    e = ride(renv, "wo_bike_endurance", duration="24:00")
    assert refused(renv.put(f"/api/calendar/{e['id']}", {**e, "duration": duration}))
    r = renv.post("/api/calendar/bulk", {"label": "x", "ops": [{"op": "update", "id": e["id"], "fields": {"duration": duration}}]})
    assert refused(r)
    for draft in (False, True):
        assert refused(renv.post("/api/plans", {"id": "", "name": "P", "sport": "bike", "weeks": 1, "anchor": "start",
                                                "draft": draft, "days": [day]}))
    assert refused(renv.post("/api/preview/workout", {"workout": "wo_bike_endurance", "date": "2026-11-02", "duration": duration}))
    assert get(renv, e["id"])["duration"] == "24:00"


def test_nor_in_the_ai_s_batch_the_quick_add_and_a_share_file(renv):
    for op in ({"op": "add_session", "date": "2026-11-20", "workout": "wo_bike_long", "duration": "30:00"},
               {"op": "add_session", "date": "2026-11-20", "text": "Long ride 25h"},
               {"op": "save_plan", "plan": {"name": "P", "sport": "bike", "weeks": 1, "anchor": "start", "days": [
                   {"week": 1, "weekday": "Mon", "workout": "wo_bike_long", "duration": "30:00"}]}}):
        r = batch(renv, op)
        assert "util.duration_max" in json.dumps(r), r
        assert r["refused"] or r.get("preview_id") is None
    q = ok(renv.post("/api/preview/quick-add", {"text": "Long ride 25h", "date": "2026-11-21"}))
    assert [i["code"] for i in q["issues"]] == ["util.duration_max"] and not q["fill"]
    f = starter()
    f["plans"] = [{"id": "plan_x", "name": "X", "sport": "bike", "weeks": 1, "anchor": "start", "days": [
        {"week": 1, "weekday": "Mon", "workout": "wo_bike_endurance", "duration": "30:00"}]}]
    before = renv.file_bytes()
    r = ok(renv.post("/api/exchange/import", {"file": f}))
    assert "util.duration_max" in json.dumps(r["issues"]) and r["blocking"]
    assert renv.post("/api/exchange/import", {"file": f, "apply": True}).status_code == 422 and renv.file_bytes() == before


def test_nor_a_strength_workout_or_its_template(senv):
    w = ok(senv.get(f"/api/workouts/{senv.wid['Strength A']}"))
    w = w.get("workout", w)
    assert refused(senv.put(f"/api/workouts/{senv.wid['Strength A']}", {**w, "duration": "24:30"}))
    ok(senv.put(f"/api/workouts/{senv.wid['Strength A']}", {**w, "duration": "24:00"}))
    r = batch(senv, {"op": "save_workout", "workout": {**w, "duration": "24:30"}})
    assert r["refused"] and "util.duration_max" in json.dumps(r)
    t = {"name_pattern": "", "description": "", "fill_min_km": None, "halfway": False, "blocks": w["blocks"], "type": None}
    assert refused(senv.put("/api/workout-template/strength", {**t, "duration": "24:30"}))


def test_a_file_that_holds_one_still_opens(renv):
    e = ride(renv, "wo_bike_endurance", duration="2:00")
    raw = renv.file_bytes()
    assert raw.count(b'"duration": "2:00"') == 1
    (renv.folder / "workspace.json").write_bytes(raw.replace(b'"duration": "2:00"', b'"duration": "30:00"'))
    ok(renv.post("/api/workspace/reload"))
    have = get(renv, e["id"])
    assert have["duration"] == "30:00"
    issues = ok(renv.get("/api/validate"))["issues"]
    assert "util.duration_max" in json.dumps(issues)
    ok(renv.put(f"/api/calendar/{e['id']}", {**have, "duration": "3:00"}))
    assert get(renv, e["id"])["duration"] == "3:00"


# ----------------------------------------------------------------------------- 4 the Fill and what is sent
def sent_seconds(payload, speed=28.0):
    """What the watch runs, repeat by repeat."""
    def total(steps):
        out = 0
        for st in steps:
            if st["type"] == "RepeatGroupDTO":
                each = [total([c]) for c in st["workoutSteps"]]
                out += sum(each) * st["numberOfIterations"] - (each[-1] if st.get("skipLastRestStep") else 0)
            elif st["endCondition"]["conditionTypeKey"] == "time":
                out += st["endConditionValue"]
            elif st["endCondition"]["conditionTypeKey"] == "distance":
                out += st["endConditionValue"] / 1000 / speed * 3600
        return out
    return total(payload["workoutSegments"][0]["workoutSteps"])


@pytest.mark.parametrize("set_id", ["set_bike_30_30", "set_bike_sst", "set_bike_over_under"])
@pytest.mark.parametrize("size, seconds", [({"duration": "5:00"}, 18000), ({"km": 140}, 18000)])
def test_the_fill_counts_the_repeat_as_it_is_sent(set_id, size, seconds):
    """"None after the last" leaves out the last step the set ends with, not the whole set."""
    ws = ride_ws()
    assert any(s.id == set_id for s in ws.sets)
    ws.workouts = [M.Workout(id="wo_q", name="Q", sport="bike", type="bike_vo2max", name_pattern="Q{extras} · {size}", blocks=[
        M.Block(id="b1", kind="repeat", reps=2, skip_last=True, blocks=[
            M.Block(id="b2", kind="step", type="Interval", ends="Time", time="5:00"),
            M.Block(id="b3", kind="set", set=set_id)]),
        M.Block(id="b4", kind="step", type="Ride", ends="Fill", share=1)])]
    _d, p, _s = built(ws, "wo_q", **size)
    assert sent_seconds(p) == pytest.approx(seconds, abs=3)


def ridden(steps):
    """The seconds of each step the watch goes through, in order."""
    out = []
    for st in steps:
        if st["type"] != "RepeatGroupDTO":
            out.append(int(st["endConditionValue"]))
            continue
        one = ridden(st["workoutSteps"])
        out += one * st["numberOfIterations"]
        if st.get("skipLastRestStep"):
            del out[-len(ridden(st["workoutSteps"][-1:])):]
    return out


def seg(reps, minutes, rest=None):
    return M.Segment(reps=reps, length=minutes, unit="min", target="bike_vo2max",
                     recovery=M.Recovery(by="Time", time=rest, target="bike_recovery") if rest else None)


def steps(*rows):
    return [M.Block(id=f"i{k}", kind="step", type=t, ends="Time", time=time) for k, (t, time) in enumerate(rows)]


THIRTY = ([30, 30] * 8 + [300]) * 2 + [30, 30] * 8
ENDS = {
    # what the repeat ends with, its seconds, whether it ends with a recovery the last pass leaves out
    "30/30": ("set_bike_30_30", THIRTY, True),
    "over-unders": ("set_bike_over_under", [120, 60] * 4, False),              # the last one is an effort
    "VO2, without its last recovery": ("set_bike_vo2", [240, 240] * 4 + [240], False),
    "reps and recoveries": (dict(segments=[seg(5, 4, "3:00")]), [240, 180] * 5, True),
    "a step up": (dict(segments=[seg(1, 3, "1:00"), seg(1, 2, "2:00")]), [180, 60, 120, 120], True),
    "one long rep": (dict(segments=[seg(1, 20)]), [1200], False),
    "a repeat": (M.Block(kind="repeat", reps=4, blocks=steps(("Interval", "2:00"), ("Recovery", "1:00"))), [120, 60] * 4, True),
    "a repeat of efforts": (M.Block(kind="repeat", reps=4, blocks=steps(("Interval", "2:00"), ("Ride", "1:00"))), [120, 60] * 4, False),
    "a repeat without its last rest": (M.Block(kind="repeat", reps=4, skip_last=True, blocks=steps(("Interval", "2:00"), ("Rest", "1:00"))),
                                       ([120, 60] * 4)[:-1], False),
}


@pytest.mark.parametrize("nested", [True, False])
@pytest.mark.parametrize("reps", [1, 2, 3])
@pytest.mark.parametrize("end", ENDS)
def test_none_after_the_last_leaves_out_only_the_recovery_a_set_ends_with(monkeypatch, end, reps, nested):
    """The watch, the Fill, the totals, the summary and the validator say the same thing; an effort is never left out."""
    from alex.sports import bike as B
    monkeypatch.setattr(B, "NESTED", nested)
    what, one, leaves = ENDS[end]
    ws = ride_ws()
    if isinstance(what, dict):
        ws.sets.append(M.Set(id="set_q", name="Q", sport="bike", kind="VO2max", **what))
        what = "set_q"
    last = M.Block(id="b3", kind="set", set=what) if isinstance(what, str) else M.from_dict(M.Block, {**M.to_dict(what), "id": "b3"})
    ws.workouts = [M.Workout(id="wo_q", name="Q", sport="bike", type="bike_vo2max", name_pattern="Q", blocks=[
        M.Block(id="b1", kind="repeat", reps=reps, skip_last=True, blocks=[*steps(("Interval", "5:00")), last]),
        M.Block(id="b4", kind="step", type="Ride", ends="Fill", share=1)])]
    ws.workouts[0].blocks[0].blocks[0].id = "b2"
    day, p, summary = built(ws, "wo_q", duration="5:00")
    want = ([300] + one) * reps
    want = want[:-1] if leaves else want
    *repeated, fill = ridden(p["workoutSegments"][0]["workoutSteps"])
    assert repeated == want
    assert fill == day.fills[0][1] == 18000 - sum(want) and p["estimatedDurationInSecs"] == 18000
    e = Engine(ws)
    assert e.node_sec(day.nodes[0], BIKE) == sum(want)
    assert summary.split(" → ")[0].endswith("(none after the last)") == leaves
    said = [i for i in validate(ws) if i.where.id == "wo_q"]
    warned = [(i.severity, i.where.field) for i in said if "no last recovery to skip" in i.message]
    assert warned == ([] if leaves else [("warning", "blocks.b1.skip_last")])


# ----------------------------------------------------------------------------- 5 zones and steps
def test_an_inverted_zone_sends_no_target_and_equal_ends_one_more():
    ws = ride_ws()
    z = zone_of(ws, "bike_sweet_spot")
    z.power = M.PowerSpec(90, 90)
    rt = BIKE.resolve_zone(z, ws.profile, ws.settings)
    assert (rt.kind, rt.low, rt.high) == ("Power", 225, 226)
    z.power = M.PowerSpec(90, 80)
    rt = BIKE.resolve_zone(z, ws.profile, ws.settings)
    assert (rt.kind, rt.name) == ("None", "Sweet spot") and "power" not in BIKE.resolve_definitions(z, ws.profile, ws.settings)
    z.mode, z.power = "hr", M.PowerSpec(88, 94)
    z.hr = M.HrSpec(basis="lthr", low_pct=95, high_pct=90)
    assert BIKE.resolve_zone(z, ws.profile, ws.settings).kind == "None"
    z.hr = M.HrSpec(basis="lthr", low_pct=90, high_pct=90)
    rt = BIKE.resolve_zone(z, ws.profile, ws.settings)
    assert (rt.low, rt.high) == (144, 145)
    z.hr = M.HrSpec(basis="lthr", low_pct=95, high_pct=90)
    _d, p, summary = built(ws, "wo_bike_sst", duration="1:15")
    st = flat(p)[2]
    assert st["targetType"]["workoutTargetTypeKey"] == "no.target" and st["description"] == "Sweet spot" and "Sweet spot" in summary
    assert [i for i in validate(ws) if i.severity == "error" and i.where.kind == "zone"]                # still said


def test_a_rest_step_takes_no_zone_of_its_own():
    ws = ride_ws()
    ws.workouts = [M.Workout(id="wo_q", name="Q", sport="bike", type="bike_endurance", name_pattern="Q", blocks=[
        M.Block(id="b1", kind="step", type="Ride", ends="Time", time="10:00"),
        M.Block(id="b2", kind="step", type="Rest", ends="Time", time="2:00"),
        M.Block(id="b3", kind="step", type="Recovery", ends="Time", time="2:00"),
        M.Block(id="b4", kind="step", type="Rest", ends="Time", time="2:00", target="bike_recovery")])]
    _d, p, summary = built(ws, "wo_q")
    kinds = [st["targetType"]["workoutTargetTypeKey"] for st in flat(p)]
    assert kinds == ["power.zone", "no.target", "power.zone", "power.zone"] and "description" not in flat(p)[1]
    assert "Rest 2:00" in summary and "Rest 2:00 @" not in summary.split("Recovery")[0]


# ----------------------------------------------------------------------------- 6 the 300 km limit
def test_a_ride_is_300_km_at_most(renv):
    e = ride(renv, "wo_bike_long", km=300)
    r = renv.put(f"/api/calendar/{e['id']}", {**e, "km": 300.5})
    assert refused(r, "validate.distance_max") and "300 km" in r.json()["error"]
    assert refused(renv.post("/api/preview/workout", {"workout": "wo_bike_long", "date": "2026-11-02", "km": 301}), "validate.distance_max")
    assert refused(renv.post("/api/plans", {"id": "", "name": "P", "sport": "bike", "weeks": 1, "anchor": "start", "days": [
        {"week": 1, "weekday": "Mon", "workout": "wo_bike_long", "km": 400}]}), "validate.distance_max")
    run = run_session(renv, "2026-11-04")
    ok(renv.put(f"/api/calendar/{run['id']}", {**run, "km": 301}))                                      # a run's as before


# ----------------------------------------------------------------------------- 7 sources, undo
def test_the_source_of_a_value_that_isn_t_there_goes(renv):
    src = {"bike.ftp": {"method": "20-minute test", "date": "2026-11-01"}}
    put(renv, [{"from": DAY, "run": {"paces": {"lt": "4:10"}}, "sources": src}])
    assert "sources" not in stored(renv)["history"][0]
    put(renv, [])
    ok(renv.put("/api/profile", profile(renv, bike={"ftp": 255}, sources=src)))
    assert stored(renv)["sources"] == src
    ok(renv.put("/api/profile", profile(renv, bike={"ftp": None, "speed_kmh": 30})))
    assert "sources" not in stored(renv) and stored(renv)["bike"] == {"speed_kmh": 30}
    put(renv, [{"from": DAY, "bike": {"ftp": 265}, "sources": src}])
    assert stored(renv)["history"][0]["sources"] == src


@pytest.mark.parametrize("change, code", [({"bike": {"ftp": 265}}, "store.new_values_taken_effect"),
                                          ({"run": {"paces": {"lt": "4:10"}}}, "store.pace_change_taken_effect"),
                                          ({"run": {"paces": {"lt": "4:10"}}, "bike": {"ftp": 265}}, "store.pace_change_taken_effect")])
def test_what_undo_says_of_a_change_that_has_taken_effect(renv, clock, change, code):
    put(renv, [{"from": DAY, **change}])
    clock.set(2026, 11, 11)
    renv.ws()
    r = renv.post("/api/undo")
    assert r.status_code == 409 and r.json()["code"] == code, r.text


# ----------------------------------------------------------------------------- 8 scale_km
SPAN = {"from": "2026-11-01", "to": "2026-11-30"}


def scaled(env, **op):
    r = batch(env, {"op": "scale_km", **SPAN, "factor": 1.1, **op})
    return r["ops"][0] if not r["refused"] else r["refused"][0]


def test_scale_km_scales_the_sports_counted_in_km_and_says_what_it_skipped(renv):
    ride(renv, "wo_bike_long", date="2026-11-03", km=100)
    ride(renv, "wo_bike_sst", date="2026-11-04", duration="1:15")
    run_session(renv, "2026-11-05")
    got = scaled(renv)
    assert (got["sessions"], got["scaled"]) == (1, {"run": 1})
    assert [(x["sport"], x["sessions"]) for x in got["skipped"]] == [("bike", 1), ("bike", 1)]
    assert '"sport": "bike"' in got["skipped"][0]["reason"] and "duration" in got["skipped"][1]["reason"]
    got = scaled(renv, sport="bike")
    assert (got["sessions"], got["scaled"]) == (1, {"bike": 1})
    assert [(s["sport"], s["sessions"]) for s in got["skipped"]] == [("bike", 1)] and "duration" in got["skipped"][0]["reason"]
    assert "error" in scaled(renv, sport="golf") and "error" in scaled(renv, sport="strength")


def test_scale_km_answers_a_runner_as_before(renv):
    run_session(renv, "2026-11-05")
    got = scaled(renv)
    assert {k: v for k, v in got.items() if k in ("sessions", "scaled", "skipped")} == {"sessions": 1}


# ----------------------------------------------------------------------------- 9 quick add
@pytest.mark.parametrize("text, duration", [
    ("Long ride 45min", "0:45"), ("Long ride 90 min", "1:30"), ("Endurance 2 h", "2:00"), ("Endurance 2h30min", "2:30"),
    ("Endurance 2 h 30 min", "2:30"), ("Endurance 1 h 15", "1:15"), ("Endurance 1h15 pm", "1:15"), ("Over-unders 90 min", "1:30"),
    ("SST 2x20 min 1h15", "1:15"), ("SST 2x20 90 min", "1:30"), ("SST 2h 2x20", "2:00"), ("SST 20min 1h15", "1:15"),
    ("SST 2h 20 min", "2:00"), ("SST 2h20min", "2:20")])
def test_quick_add_reads_a_time_as_people_type_it(renv, text, duration):
    q = ok(renv.post("/api/preview/quick-add", {"text": text, "date": "2026-11-21"}))
    assert (q["fill"] or {}).get("duration") == duration, [i["message"] for i in q["issues"]]


def test_a_time_the_main_set_needs_stays_its_own(renv):
    q = ok(renv.post("/api/preview/quick-add", {"text": "SST 3x12min/4min 1h30", "date": "2026-11-21"}))
    two = ok(renv.post("/api/preview/quick-add", {"text": "SST 2x20 min 1h15", "date": "2026-11-21"}))
    assert "2×20 min · 1h15" in two["name"] and q["issues"]
    one = ok(renv.post("/api/preview/quick-add", {"text": "SST 15 min 1h15", "date": "2026-11-21"}))
    assert "15 min · 1h15" in one["name"]
    assert "20 min · 2h" in ok(renv.post("/api/preview/quick-add", {"text": "SST 2h 20 min", "date": "2026-11-21"}))["name"]
    both = ok(renv.post("/api/preview/quick-add", {"text": "Long ride 90 min 100", "date": "2026-11-21"}))
    assert [i["code"] for i in both["issues"]] == ["engine.two_sizes"]


# ----------------------------------------------------------------------------- 10 find and replace
def test_find_and_replace_sets_a_size_and_clears_the_other(renv):
    a = ride(renv, "wo_bike_long", date="2026-11-03", km=100)
    b = ride(renv, "wo_bike_long", date="2026-11-04", duration="3:00")
    r = {**SPAN, "find": {"workout": "wo_bike_long"}, "change": {"duration": "2:30"}}
    rows = ok(renv.post("/api/preview/find-replace", r))["rows"]
    assert [(x["km"], x["duration"]) for x in rows] == [(100, None), (None, "3:00")]
    assert rows[0]["changes"] == [{"field": "duration", "before": None, "after": "2:30"}, {"field": "km", "before": 100, "after": None}]
    assert rows[1]["changes"] == [{"field": "duration", "before": "3:00", "after": "2:30"}]
    ok(renv.post("/api/calendar/find-replace", r))
    assert [(get(renv, x["id"])["duration"], get(renv, x["id"])["km"]) for x in (a, b)] == [("2:30", None)] * 2
    ok(renv.post("/api/calendar/find-replace", {**r, "change": {"km": 80}}))
    assert [(get(renv, x["id"])["duration"], get(renv, x["id"])["km"]) for x in (a, b)] == [(None, 80)] * 2
    assert refused(renv.post("/api/preview/find-replace", {**r, "change": {"duration": "25:00"}}))
    assert renv.post("/api/preview/find-replace", {**r, "change": {"duration": "1:00", "km": 5}}).status_code == 422
    assert renv.post("/api/preview/find-replace", {**r, "change": {"km": 0}}).status_code == 422
    run = run_session(renv, "2026-11-05")
    got = ok(renv.post("/api/preview/find-replace", {**r, "find": {"workout": run["workout"]}, "change": {"duration": "1:00"}}))
    assert not got["rows"] and got["skipped"][0]["reason"] == "cannot_build"
    p = batch(renv, {"op": "replace", **SPAN, "find": {"workout": "wo_bike_long"}, "change": {"duration": "2:00"}})
    assert not p["refused"] and len(p["ops"][0]["changed"]) == 2


# ----------------------------------------------------------------------------- 11 what no test held
def test_a_cap_below_the_floor_starts_lower():
    """Recovery up to 68 % of an LTHR of 140 = 95 bpm, under the settings' floor of 100."""
    ws = ride_ws(ftp=None, lthr=140)
    rt = BIKE.resolve_zone(zone_of(ws, "bike_recovery"), ws.profile, ws.settings)
    assert ws.settings.hr_cap_floor_bpm == 100 and (rt.kind, rt.low, rt.high, rt.is_cap) == ("HR", 75, 95, True)


def test_a_cadence_alone_keeps_the_zone_s_name():
    ws = ride_ws(ftp=None, lthr=None)
    ws.workouts = [M.Workout(id="wo_q", name="Q", sport="bike", type="bike_vo2max", name_pattern="Q", blocks=[
        M.Block(id="b1", kind="step", type="Interval", ends="Time", time="3:00", target="bike_vo2max", cadence=M.Cadence(low=90, high=100))])]
    (st,) = flat(built(ws, "wo_q")[1])
    assert (st["targetType"]["workoutTargetTypeKey"], st["targetValueOne"], st["description"]) == ("cadence", 90, "VO2max")


def test_a_frozen_ride_is_sent_back_with_its_cadence():
    ws = ride_ws()
    ws.workouts = [M.Workout(id="wo_q", name="Q", sport="bike", type="bike_vo2max", name_pattern="Q", blocks=[
        M.Block(id="b1", kind="step", type="Interval", ends="Time", time="3:00", target="bike_vo2max", cadence=M.Cadence(low=90, high=100))])]
    p, view, _en = older(ws, "wo_q")
    (was,), (now,) = flat(p), flat(view.payload)
    for k in ("targetType", "targetValueOne", "targetValueTwo", "secondaryTargetType", "secondaryTargetValueOne", "secondaryTargetValueTwo"):
        assert now[k] == was[k], k
    assert was["secondaryTargetValueOne"] == 90 and was["targetValueOne"] == 265


def test_repeats_nest_two_deep_a_set_counted():
    def step(i):
        return M.Block(id=i, kind="step", type="Interval", ends="Time", time="1:00")

    def deep(ws):
        return [str(i.message) for i in validate(ws) if i.severity == "error" and "nest" in str(i.message)]
    ws = ride_ws()
    ws.workouts[0].blocks = [M.Block(id="b1", kind="repeat", reps=2, blocks=[M.Block(id="b2", kind="repeat", reps=2, blocks=[step("b3")])])]
    assert deep(ws) == []
    inner = ws.workouts[0].blocks[0].blocks[0]
    inner.blocks = [M.Block(id="b3", kind="set", set="set_bike_30_30")]
    assert len(deep(ws)) == 1 and "3 deep" in deep(ws)[0]
    inner.blocks = [M.Block(id="b3", kind="repeat", reps=2, blocks=[step("b4")])]
    assert len(deep(ws)) == 1


def test_a_pushed_ride_that_isn_t_changed_keeps_its_estimated_km(renv, clock):
    a = ride(renv, "wo_bike_sst", date="2026-10-28", duration="1:15")
    push(renv)
    clock.set(2026, 11, 2)
    assert get(renv, a["id"])["frozen_snapshot"]["est_km"] == 35
    assert week(renv, "2026-10-26", "2026-11-01")["km"] == 35
