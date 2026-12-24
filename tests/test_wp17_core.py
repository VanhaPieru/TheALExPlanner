"""WP17 M1a (docs/sports/README.md#the-sport-module, #rules-for-every-sport): the core with a sport that isn't running
(``tests/fake_sport.py``), end to end, and the enabled sports.

1 enabling and disabling a sport (Profile > Sports); 2 the engine: a time shared by the Fill, a block kind of the sport's
own, repeats two deep, the Garmin payload; 3 one workout sized by a time or by km; 4 the API: create, plan, apply, weeks,
.ics, freeze; 5 what the validator says; 6 activities, matched by time and only for the enabled sports; 7 share files;
8 the dry run and the push on the fake Garmin; 9 GET /api/sports; 10 the neutral reader on the Garmin fixtures; 11 what a
write refuses (two sizes, another sport's workout, a disabled sport ahead, a round too deep); 12 quick add by time; 13 weeks,
plans and frozen days with a duration; 14 the interface a new sport builds on."""
import copy
import dataclasses
import datetime as dt
import json

import pytest

import fake_sport
from alex import garmin_tools, matching, ops
from alex import model as M
from alex.engine import Engine, EngineError
from alex.sports import enabled_keys, get_sport
from alex.sports.base import Estimate, ResolvedTarget, Step, issue
from alex.schema_check import Checker, load_schema
from alex.store import Patch
from alex.validate import validate
from alex.util import parse_mmss
from conftest import ROOT

FIXTURES = ROOT / "tests" / "fixtures" / "garmin"
TODAY = dt.date(2026, 10, 22)


def session(**kw):
    return {"id": "", "date": "2026-11-02", "sport": "fake", "workout": "wo_fake", "overrides": {}, "removed": [],
            "added": [], **kw}


def small_ws(module):
    """A workspace with the fake sport's own zone, type and workout only."""
    ws = M.Workspace()
    ws.profile.hr.max = 180
    ws.profile.sports = ["fake"]
    ws.zones, ws.types, ws.workouts = module.default_zones(), module.default_types(), [fake_sport.drill_workout()]
    return ws


@pytest.fixture
def fake(monkeypatch):
    return fake_sport.install(monkeypatch)


def empty_env(make_env, name):
    env = make_env(imported=False, name=name)
    r = env.post("/api/setup/data-folder", {"path": str(env.folder), "create_workspace": True, "workspace_name": name})
    assert r.status_code == 200 and r.json()["has_workspace"], r.text
    return env


@pytest.fixture
def fenv(make_env, fake):
    """An app on an empty plan with run and the fake sport ticked, and the fake workout made through the API."""
    env = empty_env(make_env, "fake")
    prof = env.get("/api/profile").json()
    prof["hr"]["max"] = 180
    assert env.put("/api/profile", prof).status_code == 200
    env.enable("fake")
    r = env.post("/api/workouts", M.to_dict(fake_sport.drill_workout()))
    assert r.status_code == 201, r.text
    return env


# ----------------------------------------------------------------------------- 1 enabled sports
def test_enabling_a_sport_adds_its_zones_and_types_in_one_undoable_change(env, fake):
    before = env.ws()
    assert before["profile"].get("sports") is None and enabled_keys(M.from_dict(M.Profile, before["profile"])) == ["run"]
    assert env.enable("fake")["sports"] == ["run", "fake"]
    ws = env.ws()
    assert [z["key"] for z in ws["zones"] if z["sport"] == "fake"] == ["fake_easy"]
    assert [t["key"] for t in ws["types"] if t["sport"] == "fake"] == ["fake_day"]
    assert env.get("/api/changes").json()["changes"][0]["label"] == "Enable Fake"
    assert env.post("/api/undo").status_code == 200
    back = env.ws()
    assert (back["profile"], back["zones"], back["types"]) == (before["profile"], before["zones"], before["types"])


def test_disabling_is_refused_while_sessions_are_ahead_and_deletes_nothing(fenv):
    e = fenv.post("/api/calendar", session(duration="1:00")).json()
    prof = fenv.get("/api/profile").json()
    r = fenv.put("/api/profile", {**prof, "sports": ["run"]})
    assert r.status_code == 409 and r.json()["code"] == "ops.sports.has_sessions"
    assert r.json()["params"]["count"] == 1 and r.json()["detail"] == {"sport": "fake", "sessions": 1}
    assert fenv.delete(f"/api/calendar/{e['id']}").status_code == 200
    r = fenv.put("/api/profile", {**prof, "sports": ["run"]})
    assert r.status_code == 200 and fenv.ws()["profile"].get("sports") is None                  # ["run"] is the omitted default
    ws = fenv.ws()
    assert [w["id"] for w in ws["workouts"]] == ["wo_fake"] and any(t["sport"] == "fake" for t in ws["types"])
    fenv.enable("fake")                                                                       # its types are still there
    assert [t["key"] for t in fenv.ws()["types"] if t["sport"] == "fake"] == ["fake_day"]


def test_the_profile_write_keeps_checks_and_orders_the_sports(fenv):
    prof = fenv.get("/api/profile").json()
    assert prof["sports"] == ["run", "fake"]
    without = {k: v for k, v in prof.items() if k != "sports"}
    assert fenv.put("/api/profile", without).json()["sports"] == ["run", "fake"]               # an older client: kept
    assert fenv.put("/api/profile", {**prof, "sports": ["fake", "run"]}).json()["sports"] == ["fake", "run"]
    assert fenv.get("/api/sports").json()["default"] == "fake"
    for bad in ([], ["run", "nope"]):
        assert fenv.put("/api/profile", {**prof, "sports": bad}).status_code == 422, bad


@pytest.mark.parametrize("path, body", [
    ("/api/workouts", {**M.to_dict(fake_sport.drill_workout()), "id": "wo_other", "name": "Other"}),
    ("/api/calendar", session(duration="1:00")),
    ("/api/plans", {"id": "", "name": "P", "sport": "fake", "weeks": 1, "anchor": "start", "week_labels": [], "days": []}),
])
def test_a_new_item_of_a_sport_that_is_not_ticked_is_refused(env, fake, path, body):
    r = env.post(path, body)
    assert r.status_code == 422 and r.json()["code"] == "ops.sport_not_enabled"
    assert "Profile > Sports" in r.json()["error"]


# ----------------------------------------------------------------------------- 2 the engine
def test_a_session_by_time_with_its_own_blocks_two_deep(fake):
    ws = small_ws(fake)
    engine = Engine(ws)
    entry = M.from_dict(M.CalendarEntry, session(id="c_1", duration="1:00"))
    day = engine.resolve_day(entry)
    # the drill: 3 x (10 reps, 30 s, and a 90 s rest); then twice (8 reps, 24 s, and 3 x (30 + 15) s)
    fixed = 3 * (30 + 90) + 2 * (24 + 3 * 45)
    (step, sec), = day.fills
    assert step.type == "Warm-up" and sec == pytest.approx(3600 - fixed)
    assert day.name.endswith("Circuit · 1h") and day.description.startswith("1h in the gym")
    payload = engine.payload(day)[0]
    (seg,) = payload["workoutSegments"]
    assert payload["sportType"]["sportTypeKey"] == seg["sportType"]["sportTypeKey"] == "fake_training"
    assert payload["fakeGym"] is True and payload["estimatedDurationInSecs"] == 3600
    warm, drill, rounds = seg["workoutSteps"]
    assert warm["endCondition"]["conditionTypeKey"] == "time" and warm["endConditionValue"] == round(sec)
    assert warm["targetType"]["workoutTargetTypeKey"] == "heart.rate.zone" and warm["targetValueOne"] == 108
    reps = drill["workoutSteps"][0]
    assert drill["numberOfIterations"] == 3 and reps["endCondition"]["conditionTypeKey"] == "reps"
    assert reps["endConditionValue"] == 10 and reps["category"] == "DRILL" and "category" not in warm
    assert [s["type"] for s in rounds["workoutSteps"]] == ["ExecutableStepDTO", "RepeatGroupDTO"]
    orders = []

    def walk(items):
        for s in items:
            orders.append(s["stepOrder"])
            walk(s.get("workoutSteps") or [])
    walk(seg["workoutSteps"])
    assert orders == list(range(1, len(orders) + 1))


def test_a_time_too_short_says_how_much_is_needed(fake):
    engine = Engine(small_ws(fake))
    with pytest.raises(EngineError) as e:
        engine.resolve_day(M.from_dict(M.CalendarEntry, session(id="c_1", duration="0:10")))
    # 678 s of fixed steps in 10 min; with 5 min for the Fill that makes 16:18, so 17 min
    assert str(e.value) == ("Fake circuit at 10 min leaves -1 min for the warm-up (minimum 5 min); use at least 17 min")
    assert engine.resolve_day(M.from_dict(M.CalendarEntry, session(id="c_1", duration="0:17"))).fills[0][1] == 342


def test_a_workout_without_fill_needs_no_size(fake):
    ws = small_ws(fake)
    ws.workouts[0].blocks = ws.workouts[0].blocks[1:]
    assert fake.mandatory_session_fields(ws.workouts[0]) == ()
    engine = Engine(ws)
    day = engine.resolve_day(M.from_dict(M.CalendarEntry, session(id="c_1")))
    assert day.fills == [] and engine.payload(day)[0]["estimatedDurationInSecs"] == 360 + 2 * (24 + 135)
    assert not [i for i in validate(ws) if i.severity == "error"]


# ----------------------------------------------------------------------------- 3 one workout, two sizes
def test_one_workout_serves_a_time_and_a_distance(monkeypatch):
    ride = fake_sport.install(monkeypatch, fake_sport.FakeRide())
    ws = small_ws(ride)
    engine = Engine(ws)
    by_time = engine.resolve_day(M.from_dict(M.CalendarEntry, session(id="c_1", duration="1:00")))
    by_km = engine.resolve_day(M.from_dict(M.CalendarEntry, session(id="c_2", km=40)))
    ends = [engine.payload(d)[0]["workoutSegments"][0]["workoutSteps"][0]["endCondition"]["conditionTypeKey"]
            for d in (by_time, by_km)]
    assert ends == ["time", "distance"] and "1h" in by_time.name and "40 km" in by_km.name
    assert ride.mandatory_session_fields(ws.workouts[0]) == ("duration", "km")
    with pytest.raises(EngineError, match="not both"):
        engine.resolve_day(M.from_dict(M.CalendarEntry, session(id="c_3", km=40, duration="1:00")))
    ws.calendar = [M.from_dict(M.CalendarEntry, session(id="c_4"))]
    issues = [i for i in validate(ws) if i.severity == "error"]
    assert len(issues) == 1 and issues[0].where.field == "duration" and "Duration or " in issues[0].message


# ----------------------------------------------------------------------------- 4 the API, end to end
def test_create_plan_apply_weeks_ics_and_freeze(fenv):
    r = fenv.post("/api/calendar", session(duration="1:00", date="2026-10-22"))
    assert r.status_code == 201, r.text
    sid = r.json()["id"]
    assert "km" not in {k for k, v in r.json().items() if v is not None}
    plan = {"id": "", "name": "Block", "sport": "fake", "weeks": 1, "anchor": "start", "week_labels": [],
            "days": [{"week": 1, "weekday": "Mon", "workout": "wo_fake", "duration": "0:45"},
                     {"week": 1, "weekday": "Wed", "workout": "wo_fake", "duration": "1:30"}]}
    r = fenv.post("/api/plans", plan)
    assert r.status_code == 201, r.text
    r = fenv.post(f"/api/plans/{r.json()['id']}/apply", {"anchor_date": "2026-11-02", "anchor": "start"})
    assert r.status_code == 200, r.text
    assert [(e["date"], e["duration"]) for e in r.json()["entries"]] == [("2026-11-02", "0:45"), ("2026-11-04", "1:30")]
    assert fenv.get("/api/validate").json()["errors"] == 0

    week = next(w for w in fenv.get("/api/weeks?from=2026-11-02&to=2026-11-08").json() if w["week_start"] == "2026-11-02")
    assert week["km"] == 0 and week["workouts"] == 2
    (row,) = week["sports"]
    assert row["sport"] == "fake" and row["workouts"] == row["quality"] == 2 and row["time_sec"] == 8100
    assert row["total"] == {"unit": "time", "value": 8100, "text": "2h15"} and row["done_total"] is None

    ics = fenv.get("/api/export/ics").text.replace("\r\n ", "")
    assert "Circuit" in ics and "1h30" in ics

    pv = fenv.post("/api/preview/workout", {"workout": "wo_fake", "date": "2026-11-02", "duration": "1:00"})
    assert pv.status_code == 200, pv.text
    assert pv.json()["fills"][0]["block_id"] == "b1" and pv.json()["fills"][0]["sec"] == pytest.approx(2922)
    names = {b["block"]["id"]: b["name"] for b in pv.json()["blocks"]}
    assert names["b2"] == "Squat 3×10" and names["b4"] == "Row 8"

    fenv.clock.set(2026, 10, 23)
    assert fenv.post("/api/workspace/reload").status_code == 200
    e = fenv.get(f"/api/calendar/{sid}").json()
    assert e["frozen"] is True and e["duration"] == "1:00"
    snap = e["frozen_snapshot"]
    assert any(s["end"] == "reps" and s["end_value"] == 10 for b in snap["steps"] if b["kind"] == "repeat" for s in b["steps"]
               if s["kind"] == "step")


def test_the_weeks_build_the_workspace_a_fixed_number_of_times(env, monkeypatch):
    """Building the workspace costs tens of ms: once per week row made the calendar wait a second for its totals."""
    from alex import api
    built = []
    real = api.Ctx.ws
    monkeypatch.setattr(api.Ctx, "ws", lambda self: built.append(1) or real(self))
    counts = []
    for to in ("2026-11-15", "2027-03-28"):
        built.clear()
        assert env.get(f"/api/weeks?from=2026-11-02&to={to}").status_code == 200
        counts.append(len(built))
    assert counts[0] == counts[1] <= 3, counts


# ----------------------------------------------------------------------------- 5 the validator
def test_a_workout_and_a_session_stay_within_their_sport(env, fake):
    env.enable("fake")
    ws = M.load_workspace(copy.deepcopy(env.ws()))
    assert not [i for i in validate(ws) if i.severity == "error"]
    run_type, run_set = next(t for t in ws.types if t.sport == "run"), ws.sets[0]
    run_zone = next(z for z in ws.zones if z.sport == "run")
    wo = fake_sport.drill_workout()
    wo.type = run_type.key
    wo.blocks[0].target = run_zone.key
    wo.blocks.append(M.Block(id="b9", kind="set", set=run_set.id))
    ws.workouts.append(wo)
    ws.calendar.append(M.from_dict(M.CalendarEntry, session(id="c_x", sport="run", km=8, date="2028-01-03")))
    text = "\n".join(i.message for i in validate(ws) if i.severity == "error")
    for part in (f"zone '{run_zone.name}' is for another sport", f"set '{run_set.name}' is for another sport",
                 f"type '{run_type.name}'", "is for fake, not run"):
        assert part in text, text


def test_the_sports_own_blocks_are_checked(fenv):
    wo = M.to_dict(fake_sport.drill_workout())
    del wo["blocks"][1]["reps"]
    assert fenv.put("/api/workouts/wo_fake", wo).status_code == 200                         # saved, with its error shown
    (issue_,) = [i for i in fenv.get("/api/validate").json()["issues"] if i["severity"] == "error"]
    assert "a drill needs reps" in issue_["message"] and issue_["where"]["field"] == "blocks.b2.reps"
    wo = M.to_dict(fake_sport.drill_workout())
    wo["blocks"][1]["share"] = 2                                                            # not one of a drill's fields
    ws = M.load_workspace(copy.deepcopy(fenv.ws()))
    ws.workouts = [M.from_dict(M.Workout, wo)]
    assert any(i.where.field.endswith("b2.share") for i in validate(ws))
    wo["blocks"][2]["blocks"][1]["blocks"].append({"id": "b8", "kind": "repeat", "reps": 2, "blocks": [
        {"id": "b9", "kind": "step", "type": "Rest", "ends": "Time", "time": "0:10"}]})     # three deep
    assert fenv.post("/api/workouts", {**wo, "id": "wo_deep", "name": "Deep"}).status_code == 422


# ----------------------------------------------------------------------------- 6 activities
def activity(id_, day, minutes, type_="fake_training", km=0):
    return {"id": id_, "start_local": f"{day}T07:00:00", "type": type_, "distance_m": km * 1000,
            "duration_s": minutes * 60, "avg_hr": 120, "detail": "full"}


def test_activities_match_by_time_and_only_for_the_enabled_sports(fake):
    day = "2026-10-20"
    entries = [M.from_dict(M.CalendarEntry, session(id="c_long", date=day, duration="1:30")),
               M.from_dict(M.CalendarEntry, session(id="c_short", date=day, duration="0:40"))]
    rows = [activity(1, day, 41), activity(2, day, 88)]
    read = ("2026-10-01", TODAY.isoformat())
    links = matching.match(entries, rows, today=TODAY, sports=["run", "fake"])
    assert {x.entry_id: x.activity_id for x in links} == {"c_long": 2, "c_short": 1}
    assert matching.match(entries, rows, today=TODAY, sports=["run"]) == []
    assert matching.activity_status(rows[0], set(), ["run"]) == "other"
    assert matching.activity_status(rows[0], set(), ["run", "fake"]) == "extra"
    (week,) = matching.week_totals(entries, rows, dt.date(2026, 10, 19), dt.date(2026, 10, 25), TODAY, read_range=read,
                                   sports=["run", "fake"])
    assert week["done_km"] == 0 and week["by_sport"]["fake"]["done_time_s"] == 129 * 60


# ----------------------------------------------------------------------------- 7 share files
def test_a_share_file_names_the_sports_to_enable_and_enables_them_on_request(fenv, make_env):
    fenv.post("/api/plans", {"id": "", "name": "Block", "sport": "fake", "weeks": 1, "anchor": "start", "week_labels": [],
                             "days": [{"week": 1, "weekday": "Mon", "workout": "wo_fake", "duration": "0:45"}]})
    plan = next(p["id"] for p in fenv.ws()["plans"])
    r = fenv.post("/api/exchange/export", {"plans": [plan], "include_dependencies": True})
    assert r.status_code == 200, r.text
    f = r.json()
    assert f["schema"] == 5 and f["plans"][0]["days"][0]["duration"] == "0:45"
    f["zones"][0]["name"] = "Their easy"                                                    # not the module's own default
    other = empty_env(make_env, "other")
    pv = other.post("/api/exchange/import", {"file": f}).json()
    assert pv["sports_to_enable"] == ["fake"] and pv["blocking"] == 0, pv["issues"]
    assert pv["preview"]["workouts"][0]["duration"] and pv["preview"]["workouts"][0]["km"] is None
    r = other.post("/api/exchange/import", {"file": f, "apply": True})
    assert r.status_code == 422 and r.json()["code"] == "ops.sport_not_enabled" and not other.ws()["workouts"]
    r = other.post("/api/exchange/import", {"file": f, "apply": True, "enable_sports": True})
    assert r.status_code == 200, r.text
    ws = other.ws()
    assert ws["profile"]["sports"] == ["run", "fake"] and [w["id"] for w in ws["workouts"]] == ["wo_fake"]
    assert [z["name"] for z in ws["zones"] if z["key"] == "fake_easy"] == ["Their easy"]
    assert other.post("/api/undo").status_code == 200                                       # one change
    assert other.ws()["profile"].get("sports") is None and not other.ws()["workouts"]


# ----------------------------------------------------------------------------- 8 Garmin
def test_the_dry_run_and_the_push_send_the_sports_payload(fenv, monkeypatch, tmp_path):
    import fakes
    from alex import garmin as G
    from alex import garmin_sync as GS
    fake_garmin = fakes.install()
    fake_garmin.reset()
    GS.reset()
    monkeypatch.setattr(G, "PAUSE", 0)
    tokens = tmp_path / "tokens"
    tokens.mkdir()
    (tokens / GS.TOKEN_FILE).write_text("{}", encoding="utf-8")
    monkeypatch.setenv(GS.TOKENSTORE_ENV, str(tokens))
    try:
        fenv.post("/api/calendar", session(duration="1:00"))
        d = fenv.post("/api/garmin/dry-run", {"action": "push"})
        assert d.status_code == 200, d.text
        assert not d.json().get("errors") and "Circuit" in json.dumps(d.json(), ensure_ascii=False)
        r = fenv.client.post("/api/garmin/push", json={"dry_run_id": d.json()["dry_run_id"]},
                             headers={"If-Match": fenv.etag()})
        assert r.status_code == 200, r.text
        (sent,) = fake_garmin.W.values()
        assert sent["sportType"]["sportTypeKey"] == "fake_training" and sent["fakeGym"] is True
        assert fenv.calendar()[0]["garmin"]["pushed_hash"]
        again = fenv.post("/api/garmin/dry-run", {"action": "push"}).json()
        assert "Circuit" not in json.dumps(again.get("upload") or again.get("uploads") or [])
    finally:
        fake_garmin.reset()
        GS.reset()


# ----------------------------------------------------------------------------- 9 GET /api/sports
def test_the_sports_list(fenv):
    body = fenv.get("/api/sports").json()
    assert body["enabled"] == ["run", "fake"] and body["default"] == "run"
    run, fake = body["sports"][:2]
    assert run == fenv.get("/api/sports/run").json()
    assert run["size_kinds"] == ["distance"] and run["fill"] == "required" and run["max_repeat_depth"] == 1
    assert run["label"] == "Run" and run["block_kinds"] == {} and run["halfway"] is True
    assert fake["size_kinds"] == ["time"] and fake["session_fields"] == ["duration"] and fake["fill"] == "optional"
    assert fake["max_repeat_depth"] == 2 and fake["block_kinds"] == {"drill": ["reps", "time", "note"]}


def test_run_estimates_give_time_and_distance():
    """``estimate`` replaced ``estimate_km``: running still turns a time into km at the zone's pace, and back."""
    run, profile, settings = get_sport("run"), M.Profile(), M.Settings()
    easy = ResolvedTarget(key="easy", kind="Pace", low=290, high=310, centre=300, assumed_sec_per_km=300)
    of = lambda target, **kw: run.estimate(Step(type="Run", **kw), target, profile, settings)
    assert of(easy, end="time", sec=600) == Estimate(sec=600, km=2)
    assert of(easy, end="distance", km=3) == of(easy, end="lap", lap_km=3) == Estimate(sec=900, km=3)
    default = parse_mmss(settings.default_pace)                                             # no zone: the settings' pace
    assert of(None, end="distance", km=2) == Estimate(sec=2 * default, km=2)
    assert run.size_kinds() == ("distance",)
    assert enabled_keys(M.Profile()) == ["run"] and ops.default_sport(M.Workspace()) == "run"


# ----------------------------------------------------------------------------- 10 the neutral reader
def norm(name):
    return garmin_tools.norm_steps(json.loads((FIXTURES / f"{name}.json").read_text(encoding="utf-8")))


@pytest.mark.parametrize("path", sorted(p.stem for p in FIXTURES.glob("*.json") if p.stem != "workout_types"))
def test_every_garmin_workout_reads(path):
    def walk(steps):
        for s in steps:
            yield s
            yield from walk(s.get("steps") or [])
    steps = list(walk(norm(path)))
    assert steps
    for s in steps:
        assert s["kind"] in ("step", "repeat") and (s["kind"] == "repeat" or s["target"]["type"] in (
            "none", "pace", "hr", "power", "cadence", "speed", "effort", "other"))          # the last two: a swim's


def test_a_ride_reads_its_own_targets_and_reps_are_reps():
    ride = norm("cycling")
    assert {"cadence", "speed", "hr"} <= {s["target"]["type"] for s in ride if s["kind"] == "step"}
    assert {"kind": "step", "step_type": "interval", "end": "reps", "end_value": 10,
            "target": {"type": "none"}} in norm("cardio_training")


def test_a_timed_round_repeats_until_its_time_is_over():
    rounds = [s for s in norm("hiit") if s["kind"] == "repeat" and s.get("end") == "time"]
    assert rounds and all("count" not in s and s["end_value"] > 0 for s in rounds)


# ----------------------------------------------------------------------------- 11 what a write refuses (fix pack)
def swap(monkeypatch, module):
    """Another flavour of the fake sport from here on (``fake`` installed the plain one)."""
    from alex import sports
    monkeypatch.setitem(sports._MODULES, "fake", module)
    return module


def message_codes(message):
    """The codes of a coded message and of the messages in its params (an answer's JSON)."""
    out = [message.get("code")]
    for v in (message.get("params") or {}).values():
        if isinstance(v, dict):
            out += message_codes(v)
    return out


def refused(r, code, status=422):
    """Whether an answer refuses the write, with ``code`` in one of its issues."""
    return r.status_code == status and any(code in message_codes(i) for i in r.json()["issues"])


def test_a_round_of_own_lines_saves_at_depth_one(fenv, monkeypatch):
    """What counts is what the sport builds: in a round (a repeat) a drill is one step, alone it is a repeat."""
    rounds = swap(monkeypatch, fake_sport.RoundSport())
    wo = fake_sport.round_workout()
    r = fenv.post("/api/workouts", M.to_dict(wo))
    assert r.status_code == 201, r.text
    r = fenv.post("/api/calendar", session(workout="wo_round", date="2026-11-02", added=[
        {"after": "b2", "block": {"id": "d1", "kind": "drill", "reps": 12}},                     # in the round
        {"after": "b1", "block": {"id": "d2", "kind": "drill", "reps": 5}}]))                    # after it
    assert r.status_code == 201, r.text
    assert fenv.get("/api/validate").json()["errors"] == 0
    e = M.from_dict(M.CalendarEntry, r.json())
    steps = Engine(M.load_workspace(fenv.ws())).payload(Engine(M.load_workspace(fenv.ws())).resolve_day(e))[0][
        "workoutSegments"][0]["workoutSteps"]
    assert [(s["numberOfIterations"], len(s["workoutSteps"])) for s in steps] == [(3, 3), (3, 2)]
    inner = {"id": "b9", "kind": "repeat", "reps": 2, "blocks": [{"id": "b8", "kind": "drill", "reps": 5}]}
    deep = M.to_dict(fake_sport.round_workout(id="wo_deep", name="Deep"))
    deep["blocks"][0]["blocks"].append(inner)
    assert fenv.post("/api/workouts", deep).json()["code"] == "ops.nest_too_deep"
    r = fenv.post("/api/calendar", session(workout="wo_round", added=[{"after": "b2", "block": {**inner, "id": "d9"}}]))
    assert r.status_code == 422 and r.json()["code"] == "ops.nest_too_deep"
    assert rounds.max_repeat_depth() == 1


def test_an_own_block_that_nests_too_deep_inside_a_round_is_refused(fenv, monkeypatch):
    class Always(fake_sport.RoundSport):
        def expand_block(self, block, context):                 # three rounds of it, in a round too
            return super().expand_block(block, dataclasses.replace(context, in_repeat=False))
    swap(monkeypatch, Always())
    r = fenv.post("/api/workouts", M.to_dict(fake_sport.round_workout()))
    assert r.status_code == 422 and r.json()["code"] == "ops.nest_too_deep"


BOTH = {"km": 40, "duration": "1:00"}


@pytest.mark.parametrize("kind", ["session", "edit", "plan", "draft", "bulk", "batch", "batch_edit"])
def test_two_sizes_are_refused_on_every_write(fenv, monkeypatch, kind):
    swap(monkeypatch, fake_sport.FakeRide())
    mine = fenv.post("/api/calendar", session(km=30)).json()
    before = fenv.ws()
    plan = {"id": "", "name": "Block", "sport": "fake", "weeks": 1, "anchor": "start", "week_labels": [],
            "draft": kind == "draft", "days": [{"week": 1, "weekday": "Mon", "workout": "wo_fake", **BOTH}]}
    if kind.startswith("batch"):
        op = ({"op": "add_session", "date": "2026-11-09", "workout": "wo_fake", **BOTH} if kind == "batch" else
              {"op": "edit_session", "id": mine["id"], "fields": BOTH})
        (no,) = fenv.post("/api/batch/preview", {"label": "x", "ops": [op]}).json()["refused"]
        assert "not both" in no["error"]
        return
    r = {"session": lambda: fenv.post("/api/calendar", session(**BOTH)),
         "edit": lambda: fenv.put(f"/api/calendar/{mine['id']}", {**mine, "duration": "1:00"}),
         "plan": lambda: fenv.post("/api/plans", plan), "draft": lambda: fenv.post("/api/plans", plan),
         "bulk": lambda: fenv.post("/api/calendar/bulk", {"label": "x", "ops": [
             {"op": "create", "entry": session(date="2026-11-05", **BOTH)}]})}[kind]()
    assert refused(r, "engine.two_sizes"), r.text
    assert (fenv.ws()["calendar"], fenv.ws()["plans"]) == (before["calendar"], before["plans"])


def test_a_size_the_sport_does_not_have_is_refused(fenv):
    run = run_workout(fenv)
    for body, field in ((session(sport="run", workout=run, km=10, duration="1:00"), "duration"),
                        (session(sport="run", workout=run, km=10, duration="1:00", date="2026-10-20"), "duration"),    # past: frozen
                        (session(km=10, duration="1:00"), "km")):
        r = fenv.post("/api/calendar", body)
        assert refused(r, "validate.size_not_for_sport") and r.json()["issues"][0]["where"]["field"] == field, r.text
    assert fenv.calendar() == []


def test_setting_one_size_clears_the_other(fenv, monkeypatch):
    swap(monkeypatch, fake_sport.FakeRide())
    e = fenv.post("/api/calendar", session(km=40)).json()

    def size():
        now = fenv.get(f"/api/calendar/{e['id']}").json()
        return now["km"], now["duration"]
    r = fenv.post("/api/calendar/bulk", {"label": "x", "ops": [{"op": "update", "id": e["id"], "fields": {"duration": "1:30"}}]})
    assert r.status_code == 200 and size() == (None, "1:30")
    pv = fenv.post("/api/batch/preview", {"label": "x", "ops": [{"op": "edit_session", "id": e["id"], "fields": {"km": 25}}]}).json()
    assert pv["refused"] == [] and fenv.post("/api/batch/apply", {"preview_id": pv["preview_id"]}).status_code == 200
    assert size() == (25, None)
    r = fenv.post("/api/calendar/bulk", {"label": "x", "ops": [{"op": "update", "id": e["id"], "fields": {"note": "x"}}]})
    assert r.status_code == 200 and size() == (25, None)


@pytest.mark.parametrize("value", ["1:75", "0:00", "75"])
def test_a_bad_duration_says_the_form_not_the_pattern(fenv, value):
    r = fenv.post("/api/calendar", session(duration=value))
    assert refused(r, "util.expected_hmm") and "^" not in r.json()["error"], r.text
    plan = {"id": "", "name": "Block", "sport": "fake", "weeks": 1, "anchor": "start", "week_labels": [],
            "days": [{"week": 1, "weekday": "Mon", "workout": "wo_fake", "duration": value}]}
    r = fenv.post("/api/plans", plan)
    assert refused(r, "util.expected_hmm") and "^" not in r.json()["error"], r.text
    (error,) = Checker(load_schema()).errors({"$ref": "#/$defs/HourMinutes"}, value)          # what a store write says
    assert error[1].code == "util.expected_hmm"


def disabled_with_a_past_session(env):
    """A frozen session of Oct 22, today Oct 24, and its sport switched off."""
    e = env.post("/api/calendar", session(date="2026-10-22", duration="1:00")).json()
    env.clock.set(2026, 10, 24)
    assert env.post("/api/workspace/reload").status_code == 200
    r = env.put("/api/profile", {**env.get("/api/profile").json(), "sports": ["run"]})
    assert r.status_code == 200, r.text
    return env.get(f"/api/calendar/{e['id']}").json()


def test_a_past_session_of_a_disabled_sport_does_not_come_back(fenv):
    e = disabled_with_a_past_session(fenv)
    assert e["frozen"]
    url = f"/api/calendar/{e['id']}"
    assert fenv.post(f"{url}/catch-up", {"date": "2026-10-30"}).json()["code"] == "ops.sport_not_enabled"
    assert fenv.post(f"{url}/unfreeze").status_code == 200                                 # it stays in the past
    cur = fenv.get(url).json()
    for day in ("2026-10-24", "2026-10-30"):                                                # today counts as ahead
        assert fenv.put(url, {**cur, "date": day}).json()["code"] == "ops.sport_not_enabled"
        days = (dt.date.fromisoformat(day) - dt.date(2026, 10, 22)).days
        r = fenv.post("/api/calendar/bulk", {"label": "x", "ops": [{"op": "move", "id": e["id"], "move_days": days}]})
        assert r.status_code == 422 and r.json()["code"] == "ops.sport_not_enabled"
    assert fenv.put(url, {**cur, "note": "knee"}).status_code == 200                       # editing it is fine
    assert [(x["date"], x["note"]) for x in fenv.calendar()] == [("2026-10-22", "knee")]


def test_what_a_disabled_sport_has_ahead_stays_editable(fake):
    """It can't come about in the app; a file edited by hand may hold it."""
    ws = small_ws(fake)
    ws.profile.sports = ["run"]
    ws.calendar = [M.from_dict(M.CalendarEntry, session(id="c_aaaaaa", duration="1:00"))]
    after = session(id="c_aaaaaa", date="2026-11-05", duration="0:45")
    ops.check_enabled(ws, [Patch(("calendar", "c_aaaaaa"), None, after)], TODAY)
    with pytest.raises(ops.OpsError):
        ops.check_enabled(ws, [Patch(("calendar", "c_bbbbbb"), None, {**after, "id": "c_bbbbbb"})], TODAY)


def run_workout(env):
    """A run workout beside the fake one; its id."""
    types = env.get("/api/types").json()
    r = env.put("/api/types", types + [{"key": "ga", "name": "GA", "sport": "run", "color": "#334455"}])
    assert r.status_code == 200, r.text
    r = env.post("/api/workouts", {"id": "wo_run", "name": "Easy", "sport": "run", "type": "ga",
                                   "name_pattern": "Easy{extras} · {dist}", "description": "",
                                   "blocks": [{"id": "b1", "kind": "step", "type": "Run", "ends": "Fill", "target": "none"}]})
    assert r.status_code == 201, r.text
    return "wo_run"


def test_a_session_takes_its_workouts_sport_and_no_other(fenv):
    run = run_workout(fenv)
    no_sport = {k: v for k, v in session(duration="1:00").items() if k != "sport"}
    assert fenv.get("/api/sports").json()["default"] == "run"
    a = fenv.post("/api/calendar", no_sport)
    assert a.status_code == 201 and a.json()["sport"] == "fake", a.text
    r = fenv.post("/api/calendar/bulk", {"label": "x", "ops": [{"op": "create", "entry": {**no_sport, "date": "2026-11-03"}}]})
    assert r.status_code == 200 and {e["sport"] for e in fenv.calendar()} == {"fake"}
    # a mismatch says so, before the depth or the size its sport would ask for
    r = fenv.post("/api/calendar", session(sport="run", duration="1:00"))
    assert refused(r, "validate.workout_sport") and "is for fake, not run" in r.json()["error"], r.text
    b = fenv.post("/api/calendar", session(sport="run", workout=run, km=10, date="2026-11-05")).json()
    for fields in ({"workout": "wo_fake", "sport": "run"}, {"sport": "fake"}):
        r = fenv.post("/api/calendar/bulk", {"label": "x", "ops": [{"op": "update", "id": b["id"], "fields": fields}]})
        assert refused(r, "validate.workout_sport"), r.text
    # another workout alone brings its sport, and then needs its size
    r = fenv.post("/api/calendar/bulk", {"label": "x", "ops": [{"op": "update", "id": b["id"], "fields": {"workout": "wo_fake"}}]})
    assert refused(r, "validate.size_not_for_sport"), r.text
    r = fenv.post("/api/calendar/bulk", {"label": "x", "ops": [
        {"op": "update", "id": b["id"], "fields": {"workout": "wo_fake", "duration": "0:50"}}]})
    now = fenv.get(f"/api/calendar/{b['id']}").json()
    assert r.status_code == 200 and (now["sport"], now["km"], now["duration"]) == ("fake", None, "0:50")
    plan = {"id": "", "name": "Block", "sport": "run", "weeks": 1, "anchor": "start", "week_labels": [],
            "days": [{"week": 1, "weekday": "Mon", "workout": "wo_fake", "duration": "1:00"}]}
    assert refused(fenv.post("/api/plans", plan), "validate.day_workout_sport")
    plan["days"][0]["sport"] = "fake"
    assert fenv.post("/api/plans", plan).status_code == 201


def test_a_message_carries_the_sports_key_for_the_screens(fenv):
    """The French screens show ``enum.sport.<key>``; the English text is the module's label, as before."""
    fenv.post("/api/calendar", session(duration="1:00"))
    body = fenv.put("/api/profile", {**fenv.get("/api/profile").json(), "sports": ["run"]}).json()
    assert body["params"]["sport"] == {"code": "enum.sport.fake", "params": {}, "text": "Fake"}
    assert body["error"].startswith("Fake has 1 session(s)")


# ----------------------------------------------------------------------------- 12 quick add by time
def quick(env, text, **kw):
    r = env.post("/api/preview/quick-add", {"text": text, "date": "2026-11-06", **kw})
    assert r.status_code == 200, r.text
    return r.json()


def issue_codes(answer):
    return [i["code"] for i in answer["issues"]]


def test_quick_add_reads_a_duration_for_a_sport_sized_by_time(fenv):
    q = quick(fenv, "Fake circuit 1:15 pm")
    assert q["issues"] == [] and (q["fill"]["duration"], q["fill"]["km"], q["fill"]["slot"]) == ("1:15", None, "pm")
    assert q["name"].endswith("Circuit · 1h15") and q["duration"] == "1:15" and q["est_duration_sec"] == 4500
    assert {"role": "duration", "text": "1:15"}.items() <= q["understood"][1].items()
    kept = quick(fenv, "Fake circuit", duration="0:50")                                     # the editor's own
    assert kept["fill"]["duration"] is None and kept["duration"] == "0:50" and kept["understood"][1]["via"] == "current"
    pv = fenv.post("/api/batch/preview", {"label": "x", "ops": [{"op": "add_session", "date": "2026-11-09", "text": "Fake circuit 1:15"}]})
    assert pv.json()["refused"] == [], pv.text
    assert quick(fenv, "")["examples"] == ["Fake circuit 1:00"]


@pytest.mark.parametrize("text, codes", [
    ("Fake circuit", ["quick_add.type_duration"]),
    ("Fake circuit 40", ["quick_add.no_distance", "quick_add.type_duration"]),
    ("Fake circuit 1hr", ["quick_add.unknown_word", "quick_add.type_duration"]),
    ("Fake circuit 1:75", ["util.expected_hmm"]),
    ("Fake circuit 1:00 1:30", ["quick_add.two_durations"])])
def test_quick_add_says_what_is_missing_or_wrong_with_a_duration(fenv, text, codes):
    q = quick(fenv, text)
    assert q["fill"] is None and issue_codes(q) == codes
    assert quick(fenv, text, km=10)["fill"] is None                                         # a km is no size for it


def test_quick_add_for_a_sport_with_two_sizes(fenv, monkeypatch):
    swap(monkeypatch, fake_sport.FakeRide())
    assert quick(fenv, "Fake circuit 40")["fill"]["km"] == 40
    assert quick(fenv, "Fake circuit 1:30", km=40)["fill"]["duration"] == "1:30"            # it replaces the editor's km
    assert issue_codes(quick(fenv, "Fake circuit 40 1:30")) == ["engine.two_sizes"]
    assert issue_codes(quick(fenv, "Fake circuit")) == ["quick_add.type_size"]


def test_quick_add_does_not_read_a_duration_for_a_run(fenv):
    run_workout(fenv)
    assert issue_codes(quick(fenv, "Easy 1:00")) == ["quick_add.unknown_word", "quick_add.type_total"]
    assert quick(fenv, "Easy 10")["fill"]["km"] == 10


# ----------------------------------------------------------------------------- 13 weeks, plans and the frozen past
def test_a_weeks_km_stays_when_its_days_freeze(fenv, monkeypatch):
    swap(monkeypatch, fake_sport.FakeRide())
    for size in ({"duration": "1:00"}, {"km": 40}):
        assert fenv.post("/api/calendar", session(date="2026-10-22", **size)).status_code == 201

    def row():
        (week,) = fenv.get("/api/weeks?from=2026-10-19&to=2026-10-25").json()
        (sport,) = week["sports"]
        return week["km"], round(sport["km"], 2), sport["time_sec"]
    before = row()
    assert before == (0, 70, 8400)
    fenv.clock.set(2026, 10, 24)
    assert fenv.post("/api/workspace/reload").status_code == 200
    assert all(e["frozen"] for e in fenv.calendar()) and row() == before
    wo = fenv.get("/api/workouts/wo_fake").json()
    wo["blocks"][1]["reps"] = 20                                                            # the library moves on
    assert fenv.put("/api/workouts/wo_fake", wo).status_code == 200
    assert row() == before


def test_a_linked_activity_counts_after_its_sport_is_disabled(fake):
    day = "2026-10-20"
    e = M.from_dict(M.CalendarEntry, session(id="c_1", date=day, duration="1:30"))
    e.actual = M.Actual(activity_id=2, match="auto", distance_km=30, duration_s=88 * 60, start_time=f"{day}T07:00:00")
    rows = [activity(2, day, 88, km=30), activity(3, day, 20)]
    for sports, extras in ((["run", "fake"], 1), (["run"], 0)):
        (week,) = matching.week_totals([e], rows, dt.date(2026, 10, 19), dt.date(2026, 10, 25), TODAY, sports=sports)
        mine = week["by_sport"]["fake"]
        assert mine["done_sessions"] == 1 and mine["extras"] == extras, sports
        assert mine["done_time_s"] == (88 + 20 * extras) * 60 and mine["done_km"] == 30


def plan_of(env, **day):
    r = env.post("/api/plans", {"id": "", "name": "Block", "sport": "fake", "weeks": 1, "anchor": "start", "week_labels": [],
                                "days": [{"week": 1, "weekday": "Tue", "workout": "wo_fake", **day}]})
    assert r.status_code == 201, r.text
    r2 = env.post(f"/api/plans/{r.json()['id']}/apply", {"anchor_date": "2026-11-02"})
    assert r2.status_code == 200, r2.text
    return r.json()["id"], r2.json()["instance"]["id"]


def sizes(env):
    return [(e["date"], e["km"], e["duration"]) for e in env.calendar()]


def test_a_duration_goes_through_update_shift_and_save_back(fenv, monkeypatch):
    swap(monkeypatch, fake_sport.FakeRide())
    pid, inst = plan_of(fenv, duration="1:00")
    assert sizes(fenv) == [("2026-11-03", None, "1:00")]
    plan = fenv.get(f"/api/plans/{pid}").json()
    plan["days"][0]["duration"] = "1:15"
    assert fenv.put(f"/api/plans/{pid}", plan).status_code == 200
    url = f"/api/calendar/instances/{inst}"
    (row,) = fenv.post(f"{url}/preview-update-from-plan", {}).json()["rows"]
    assert (row["change"], row["duration_before"], row["duration_after"]) == ("changed", "1:00", "1:15")
    assert fenv.post(f"{url}/update-from-plan", {}).status_code == 200
    r = fenv.post(f"{url}/shift", {"move_days": 7})
    assert r.status_code == 200, r.text
    assert sizes(fenv) == [("2026-11-10", None, "1:15")]
    # from a time to km in the plan, and back from the calendar to the plan: never both
    plan = fenv.get(f"/api/plans/{pid}").json()
    plan["days"][0].update(duration=None, km=40)
    assert fenv.put(f"/api/plans/{pid}", plan).status_code == 200
    assert fenv.post(f"{url}/update-from-plan", {}).status_code == 200
    assert sizes(fenv) == [("2026-11-10", 40, None)]
    (e,) = fenv.calendar()
    assert fenv.put(f"/api/calendar/{e['id']}", {**e, "km": None, "duration": "2:00"}).status_code == 200
    r = fenv.post(f"/api/plans/{pid}/save-from-instance", {"instance": inst, "mode": "overwrite", "confirm": True})
    assert r.status_code == 200, r.text
    (day,) = fenv.get(f"/api/plans/{pid}").json()["days"]
    assert (day["km"], day["duration"]) == (None, "2:00")


def test_a_frozen_day_keeps_its_sports_own_fields_when_the_library_changes(fenv):
    from alex import freeze
    e = fenv.post("/api/calendar", session(date="2026-10-22", duration="1:00")).json()
    fenv.clock.set(2026, 10, 24)
    assert fenv.post("/api/workspace/reload").status_code == 200

    def view():
        ws = M.load_workspace(copy.deepcopy(fenv.ws()))
        return freeze.frozen_view(Engine(ws), ws.calendar[0])
    same = view()
    assert same.day is not None and fenv.calendar()[0]["frozen_snapshot"]["extras"] == {"fakeGym": True}
    wo = fenv.get("/api/workouts/wo_fake").json()
    wo["blocks"][1]["reps"] = 20
    assert fenv.put("/api/workouts/wo_fake", wo).status_code == 200
    rebuilt = view()
    assert rebuilt.day is None and rebuilt.payload == same.payload                          # category and reps, fakeGym
    r = fenv.post(f"/api/calendar/{e['id']}/save-as-workout", {"name": "Copied", "relink": False})
    assert r.status_code == 201, r.text
    _, drill, rounds = r.json()["workout"]["blocks"]
    assert (drill["kind"], drill["reps"], drill["note"], drill["time"]) == ("drill", 10, "Squat", "1:30")
    assert [b["kind"] for b in rounds["blocks"]] == ["drill", "repeat"] and rounds["blocks"][0]["reps"] == 8


def test_a_count_a_plain_step_cannot_end_on_goes_in_its_note(fake, monkeypatch):
    monkeypatch.setattr(type(fake), "block_from_norm", lambda self, step, in_repeat, last: None)
    steps = [M.NormStep(kind="step", step_type="interval", end="reps", end_value=10, note="Squat"),
             M.NormStep(kind="step", step_type="interval", end="reps", end_value=1)]
    blocks = fake.blocks_from_norm(steps, lambda target: "none")
    assert [(b.kind, b.ends, b.note) for b in blocks] == [("step", "Lap button", "10 reps · Squat"),
                                                          ("step", "Lap button", "1 rep")]


# ----------------------------------------------------------------------------- 14 the interface a new sport builds on
def test_a_time_fill_gets_whole_seconds(monkeypatch):
    class Odd(fake_sport.FakeRide):                                                         # 29 km/h: 5 km take 620.69 s
        def estimate(self, step, target, profile, settings):
            got = fake_sport.FakeSport.estimate(self, step, target, profile, settings)
            return Estimate(sec=got.sec or got.km * 3600 / 29, km=got.km or got.sec / 3600 * 29)
    ws = small_ws(fake_sport.install(monkeypatch, Odd()))
    ws.workouts = [M.Workout(id="wo_fake", name="Ride", sport="fake", type="fake_day", name_pattern="Ride · {size}", blocks=[
        M.Block(id="b1", kind="step", type="Interval", ends="Distance", km=5),
        M.Block(id="b2", kind="step", type="Interval", ends="Fill"),
        M.Block(id="b3", kind="step", type="Interval", ends="Fill")])]
    for blocks in (ws.workouts[0].blocks, ws.workouts[0].blocks[:2]):
        ws.workouts[0].blocks = blocks
        engine = Engine(ws)
        day = engine.resolve_day(M.from_dict(M.CalendarEntry, session(id="c_1", duration="1:00")))
        payload = engine.payload(day)[0]
        ends = [s["endConditionValue"] for s in payload["workoutSegments"][0]["workoutSteps"][1:]]
        assert ends and all(v == int(v) for v in ends) and sum(ends) == 3600 - 621
        assert payload["estimatedDurationInSecs"] == 3600


def test_a_plain_steps_end_says_its_length_as_given(fake):
    ws = small_ws(fake)
    ws.workouts[0].blocks[1:] = [
        M.Block(id="b2", kind="step", type="Interval", ends="Time", time="2:30"),
        M.Block(id="b3", kind="step", type="Interval", ends="Lap button", lap_km=1)]
    day = Engine(ws).resolve_day(M.from_dict(M.CalendarEntry, session(id="c_1", duration="1:00")))
    assert [(s.end, s.value, s.unit) for s in day.nodes] == [("fill", None, None), ("time", 150, "s"), ("lap", None, None)]
    end = get_sport("run").step_end(M.Block(id="b1", kind="step", type="Run", ends="Distance", km=1.5))
    assert (end.kind, end.km, end.value, end.unit) == ("distance", 1.5, 1.5, "km")


def test_a_sport_checks_its_references_with_what_it_picked_from_the_workspace(monkeypatch):
    class Known(fake_sport.FakeSport):
        picked = 0

        def workout_refs(self, ws):
            Known.picked += 1
            return {p.key for p in ws.strength_phases}

        def validate_workout(self, workout, blocks, context):
            from alex.engine import iter_blocks
            return [issue("error", "workout", workout.id, f"blocks.{b.id}.note", f"unknown exercise {b.note}")
                    for b in iter_blocks(blocks) if b.kind == "drill" and b.note not in context.refs]
    ws = small_ws(fake_sport.install(monkeypatch, Known()))
    ws.workouts.append(fake_sport.round_workout())
    ws.strength_phases = [M.StrengthPhase(key="Squat")]
    text = [i.message for i in validate(ws) if i.severity == "error"]
    assert text == ["unknown exercise Row"] * 2 and Known.picked == 1


def test_a_sport_names_its_own_fields_on_the_shared_kinds(monkeypatch):
    class Counted(fake_sport.FakeSport):
        def block_fields(self, kind):
            return super().block_fields(kind) + (("reps",) if kind == "step" else ())
    ws = small_ws(fake_sport.install(monkeypatch, Counted()))
    ws.workouts[0].blocks.append(M.Block(id="b8", kind="step", type="Interval", ends="Lap button", reps=5))
    assert not [i for i in validate(ws) if i.severity == "error"]
    monkeypatch.setattr(Counted, "block_fields", fake_sport.FakeSport.block_fields)
    assert [i.where.field for i in validate(ws) if i.severity == "error"] == ["blocks.b8.reps"]


def test_a_share_file_of_a_sport_the_app_lacks_says_so(env):
    f = {"format": "alex-share", "schema": 5, "sport": "rowing", "zones": [
        {"key": "z2", "name": "Z2", "sport": "rowing", "hr": {"basis": "max", "low_pct": 60, "high_pct": 70}}]}
    pv = env.post("/api/exchange/import", {"file": f}).json()
    assert pv["sports_to_enable"] == [] and pv["blocking"]
    first = pv["issues"][0]
    assert first["code"] == "exchange.sport_not_available" and first["params"]["sport"]["code"] == "enum.sport.rowing"
    r = env.post("/api/exchange/import", {"file": f, "apply": True, "enable_sports": True})
    assert r.status_code == 422 and env.ws()["profile"].get("sports") is None
