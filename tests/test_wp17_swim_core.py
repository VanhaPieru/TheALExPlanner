"""WP17 M6, step S1a (docs/sports/README.md#the-sport-module): what the core does for a swim, with a made-up sport
(``PoolSport``) that has only what each point needs. The real swim module has its own tests.

1 schema 8 and its migration; 2 zones with a pace per 100 or an effort, a CSS from a date; 3 the name and the week in the
pool's unit; 4 a zone a line uses; 5 a day's change of a line; 6 frozen days and saving one as a workout; 7 a session
that stays in the app, on the fake Garmin; 8 a done session compared by its distance; 9 typed lines; 10 share files;
11 what no sport may accept."""
import copy
import datetime as dt
import json

import pytest

import fake_sport
import fakes
from test_wp17_core import activity, empty_env, refused
from test_wp17_strength_garmin import garmin, get, ok, push  # noqa: F401
from test_wp17_strength_garmin import dry as dry_run

from alex import exchange, freeze, matching, ops, planned_done, profile, workout_template
from alex import model as M
from alex.engine import Engine
from alex import schema_check
from alex.sports import get_sport, installed_sports
from alex.sports.base import Estimate, Repeat, ResolvedTarget, SportTotal, Step
from alex.util import parse_mmss
from alex.validate import validate

FakeGarmin = fakes.FakeGarmin
TODAY = dt.date(2026, 10, 22)
YARD = 0.9144
SENT_WORD = "sentWord"


class PoolSport(fake_sport.FakeSport):
    """Lines of the kind ``swim`` in the pool's unit, no size but for an open-water workout, zones by CSS or effort."""

    def size_kinds(self):
        return ()

    def measures_distance(self):
        return True

    def done_floor_km(self):
        return 0.05

    def distance_decimals(self):
        return 4

    def session_fields(self, workout=None):
        return ("duration",) if workout is None or workout.open_water else ()

    def workout_keys(self):
        return ("duration", "pool", "open_water")

    def plan_only(self, workout):
        return bool(workout.open_water)

    # ---- zones
    def default_zones(self):
        return zones()

    def target_kinds(self):
        return ("SwimPace", "Effort", "None")

    def zone_modes(self):
        return ("css", "effort")

    def sent_mode(self, zone, prof):
        have = [m for m in self.zone_modes() if getattr(zone, m) is not None]
        return (have[0], "profile") if have else (None, "none")

    def resolve_definitions(self, zone, prof, settings):
        out = {}
        if zone.css is not None:
            if prof.swim is None or not prof.swim.css:
                raise ValueError("no CSS")
            centre = parse_mmss(prof.swim.css) + zone.css.offset_s
            out["css"] = ResolvedTarget(key=zone.key, kind="SwimPace", low=centre - 2, high=centre + 2, unit="m")
        if zone.effort is not None:
            out["effort"] = ResolvedTarget(key=zone.key, kind="Effort", word=zone.effort)
        return out

    def resolve_zone(self, zone, prof, settings):
        return next(iter(self.resolve_definitions(zone, prof, settings).values()), ResolvedTarget(zone.key, "None"))

    def value_text(self, target, prof, units=None):
        if target.kind == "Effort":
            return target.word, None
        if target.kind == "None":
            return None, None
        return tuple(f"{int(v) // 60}:{int(v) % 60:02d}" for v in (target.low, target.high))

    def target_text(self, target, units=None):
        return "" if target is None else target.word or ""

    def change_keys(self):
        return ("swim.css",)

    # ---- lines
    def block_kinds(self):
        return {"swim": ("type", "reps", "length", "unit", "stroke", "drill", "equipment", "rest", "after", "target", "note")}

    @staticmethod
    def pool(workout, prof):
        return workout.pool or (prof.swim.pool if prof.swim is not None else None) or M.Pool(25, "m")

    def expand_block(self, block, context):
        unit = self.pool(context.workout, context.profile).unit
        one = Step(type="Interval", end="distance", km=block.length * (YARD if unit == "yd" else 1) / 1000,
                   value=block.length, unit=unit, target=block.target, note=block.note, source=block)
        return [Repeat(block.reps, [one])] if (block.reps or 1) > 1 else [one]

    def block_text(self, block, context):
        return f"{block.reps or 1}×{block.length:g}"

    def name_values(self, size, total, units=None, context=None):
        unit = self.pool(context.workout, context.profile).unit
        length = sum((b.reps or 1) * b.length for b in context.workout.blocks if b.kind == "swim")
        return {**super().name_values(size, total, units, context), "dist": f"{length:g} {unit}",
                "main": f"{len(context.nodes)} lines"}

    def validate_workout(self, workout, blocks, context):
        return []

    def week_total(self, sessions, units=None, profile=None):
        unit = self.pool(M.Workout(), profile or M.Profile()).unit
        n = round(sum(s.km for s in sessions) * 1000 / (YARD if unit == "yd" else 1))
        return SportTotal(unit, n, f"{n} {unit}")

    # ---- Garmin and back
    def garmin_end_condition(self, end):
        out = super().garmin_end_condition(end)
        return {**out, "endConditionValue": end.km * 1000} if end.kind == "distance" else out

    def garmin_target(self, target):
        out = super().garmin_target(None)
        return {**out, SENT_WORD: target.word} if target is not None and target.kind == "Effort" else out

    def garmin_step_extras(self, step):
        return {}

    def garmin_workout_extras(self, day):
        pool = self.pool(day.workout, day.profile)
        return {"poolLength": pool.length, "poolUnit": pool.unit}

    def normalise_garmin_steps(self, payload):
        out = super().normalise_garmin_steps(payload)

        def words(norm, raw):
            for n, r in zip(norm, raw):
                if r.get(SENT_WORD):
                    n.target = M.NormTarget(type="effort", word=r[SENT_WORD])
                words(n.steps or [], r.get("workoutSteps") or [])
        words(out, payload["workoutSegments"][0]["workoutSteps"])
        return out

    def target_from_norm(self, step):
        t = step.target
        return ResolvedTarget("", "Effort", word=t.word) if t is not None and t.type == "effort" else None

    def end_from_norm(self, step, extras=None):
        out = super().end_from_norm(step, extras)
        return {**out, "endUnit": extras["poolUnit"]} if step.end == "distance" and extras else out

    def step_extras_from_norm(self, step, extras=None):
        return {"stepType": {"stepTypeKey": "main"}} if step.main else {}

    def block_from_norm(self, step, in_repeat, last):
        return None

    def blocks_from_snapshot(self, ws, steps, target_key, extras=None):
        yd = extras["poolUnit"] == "yd"
        return [M.Block(id=f"b{i}", kind="swim", length=round(n.end_value / (YARD if yd else 1)),
                        target=target_key(n.target)) for i, n in enumerate(steps, 1)]

    def workout_from_norm(self, extras):
        return {"pool": M.Pool(extras["poolLength"], extras["poolUnit"])}

    def lines_from_norm(self, ws, steps, extras=None):
        return [f"{n.end_value:g} m in a {extras['poolLength']:g} {extras['poolUnit']} pool" for n in steps]

    def event_lines(self, day):
        return ["one line"]

    # ---- typed lines
    def read_lines(self, text, ws, pool=None, lang="en"):
        rows = []
        for line in text.splitlines():
            ok_ = line.isdigit()
            rows.append({"text": line, "read": ok_, "zone": None,
                         "blocks": [M.Block(kind="swim", length=float(line), note=f"{pool.unit if pool else '-'} {lang}")] if ok_ else [],
                         "messages": [] if ok_ else [ops._m("sports.no_typed_lines", "this sport's workouts aren't typed as lines")]})
        return rows


def zones():
    return [M.Zone(key="fake_easy", name="Easy", sport="fake", effort="easy"),
            M.Zone(key="fake_hard", name="Hard", sport="fake", effort="hard"),
            M.Zone(key="fake_css", name="CSS", sport="fake", css=M.CssSpec(0))]


def swim(id_, length, **kw):
    return M.Block(id=id_, kind="swim", length=length, **kw)


def workout(id_="wo_pool", **kw):
    return M.Workout(**{"id": id_, "name": "Pool", "sport": "fake", "type": "fake_day", "name_pattern": "{main} · {dist}{extras}",
                        "halfway": False, "blocks": [swim("b1", 400.0, target="fake_easy"),
                                                     swim("b2", 100.0, target="fake_hard", stroke="back")], **kw})


def open_water(id_="wo_open", **kw):
    return workout(id_, name="Lake", name_pattern="Lake{extras}", open_water=True, blocks=[swim("b1", 1500.0, target="none")], **kw)


@pytest.fixture
def pool(monkeypatch):
    return fake_sport.install(monkeypatch, PoolSport())


def pool_ws(*workouts, css="1:40", unit=None):
    ws = M.Workspace()
    ws.profile.sports = ["fake"]
    ws.profile.swim = M.ProfileSwim(css=css, pool=M.Pool(25, unit) if unit else None)
    ws.zones = zones()
    ws.types = [M.WorkoutType(key="fake_day", name="Day", sport="fake", color="#112233", quality=False)]
    ws.workouts = list(workouts) or [workout()]
    return ws


def entry(wid="wo_pool", id_="c_aaaaaa", date="2026-11-02", **kw):
    return M.CalendarEntry(id=id_, date=date, sport="fake", workout=wid, **kw)


def built(ws, e):
    engine = Engine(ws)
    day = engine.resolve_day(e)
    payload, version, _ = engine.payload(day)
    return day, payload, version


@pytest.fixture
def penv(make_env, pool, monkeypatch):
    """An app with run and the pool sport ticked, one pool workout and one open-water one."""
    env = empty_env(make_env, "pool")
    prof = ok(env.get("/api/profile"))
    ok(env.put("/api/profile", {**prof, "sports": ["run", "fake"], "swim": {"css": "1:40"}}))
    for w in (workout(), open_water()):
        ok(env.post("/api/workouts", M.to_dict(w)), 201)
    return env


def add(env, wid="wo_pool", date="2026-11-02", **kw):
    return ok(env.post("/api/calendar", {"id": "", "date": date, "sport": "fake", "workout": wid, "overrides": {},
                                         "removed": [], "added": [], **kw}), 201)


# ----------------------------------------------------------------------------- 1 schema 8
def refused_by_schema(data):
    schema = schema_check.load_schema()                      # the made-up sport's, when it is installed
    return schema_check.Checker(schema).errors(schema, data)


def test_the_new_keys_are_schema_valid_and_left_out_when_unset(pool):
    ws = pool_ws(workout(pool=M.Pool(33.33, "m")), open_water(duration="0:45"), unit="yd")
    ws.profile.swim.zone_mode = "effort"
    ws.profile.history = [M.ProfileChange(from_="2027-01-05", swim=M.ProfileChangeSwim(css="1:38.5"))]
    ws.workouts[0].blocks[0] = swim("b1", 100.0, type="Main", reps=4, stroke="im", drill="kick", equipment="fins", rest="@2:00",
                                    after="lap", target="fake_css")
    ws.calendar = [entry(overrides={"b1": M.BlockOverride(length=200.0, stroke="fly", type="Swim", after="none")})]
    text = M.dumps(ws)
    assert not refused_by_schema(json.loads(text))
    assert M.dumps(M.load_workspace(json.loads(text))) == text
    empty = json.loads(M.dumps(M.Workspace()))
    assert empty["schema"] == 9 and "swim" not in empty["profile"]


@pytest.mark.parametrize("change", [
    lambda d: d["workouts"][0].__setitem__("pool", {"length": 5, "unit": "m"}),
    lambda d: d["workouts"][0].__setitem__("pool", {"length": 25, "unit": "km"}),
    lambda d: d["workouts"][0].__setitem__("pool", {"length": 25}),
    lambda d: d["workouts"][0]["blocks"][0].__setitem__("stroke", "doggy"),
    lambda d: d["workouts"][0]["blocks"][0].__setitem__("rest", "@0:00"),
    lambda d: d["workouts"][0]["blocks"][0].__setitem__("sets", 3),
    lambda d: d["zones"][0].__setitem__("effort", "tough"),
    lambda d: d["zones"][0].__setitem__("mode", "effort"),                # sorted by key: the CSS one, without an effort
    lambda d: d["zones"][0].__setitem__("css", {"offset_s": 61}),
    lambda d: d["profile"]["swim"].__setitem__("css", "0:30"),
    lambda d: d["profile"]["swim"].__setitem__("zone_mode", "pace")])
def test_what_the_schema_refuses(pool, change):
    data = json.loads(M.dumps(pool_ws()))
    assert not refused_by_schema(data)
    change(data)
    assert refused_by_schema(data)


def test_migration_from_7_changes_the_number_only():
    old = {**json.loads(M.dumps(M.Workspace())), "schema": 7}
    before = copy.deepcopy(old)
    data, steps = M.migrate(old)
    assert steps == [8, 9] and data == {**before, "schema": 9} and old == before
    text = json.dumps(old)
    assert M.dumps(M.parse_workspace(text)[0]) == M.dumps(M.Workspace())


# ----------------------------------------------------------------------------- 2 zones and the profile
def test_a_zone_row_shows_a_pace_per_100_and_an_effort(penv):
    rows = {r["zone"]["key"]: r for r in ok(penv.get("/api/zones"))}
    css, hard = rows["fake_css"], rows["fake_hard"]
    assert css["css"] == css["resolved"] == {"kind": "SwimPace", "low": 98.0, "high": 102.0, "low_text": "1:38", "high_text": "1:42",
                                             "assumed_pace": None, "is_cap": False, "unit": "m"}
    assert css["sent_mode"] == "css" and css["effort"] is None
    assert hard["effort"]["word"] == "hard" and hard["effort"]["kind"] == "Effort" and "unit" not in hard["effort"]
    assert hard["sent_mode"] == "effort" and hard["css"] is None and hard["pace"] is None


def test_a_run_zone_has_neither_word_nor_unit(env):
    row = next(r for r in ok(env.get("/api/zones")) if r["resolved"])
    assert not {"word", "unit"} & set(row["resolved"]) and row["css"] is None and row["effort"] is None


def test_a_css_from_a_date_reaches_the_days_after_it(pool):
    ws = pool_ws()
    ws.profile.history = [M.ProfileChange(from_="2026-11-10", swim=M.ProfileChangeSwim(css="1:36"))]
    zone = ws.zones[2]

    def low(day):
        return pool.resolve_zone(zone, profile.profile_on(ws.profile, dt.date.fromisoformat(day)), ws.settings).low
    assert (low("2026-11-09"), low("2026-11-10")) == (98, 94)
    assert profile.change_values(ws.profile.history[0]) == {"swim.css": "1:36"}
    assert profile.fold(ws.profile, dt.date(2026, 11, 10)).swim.css == "1:36" and ws.profile.swim.css == "1:40"


# ----------------------------------------------------------------------------- 3 names and week totals
def test_the_name_is_made_from_the_workout_and_the_profile(pool):
    ws = pool_ws(workout(), workout("wo_yd", pool=M.Pool(25, "yd")))
    assert built(ws, entry())[0].name.endswith("2 lines · 500 m")
    assert built(ws, entry("wo_yd"))[0].name.endswith("2 lines · 500 yd")
    ws.profile.swim.pool = M.Pool(25, "yd")
    assert built(ws, entry())[0].name.endswith("500 yd")
    longer = entry(overrides={"b1": M.BlockOverride(length=600.0)})
    assert built(ws, longer)[0].name.endswith("700 yd (edited)")                         # the day's own blocks


def test_the_week_total_is_in_the_profiles_pool_unit(pool):
    assert ops.sport_total(pool_ws(), "fake", 0, 1.0)["text"] == "1000 m"
    assert ops.sport_total(pool_ws(unit="yd"), "fake", 0, 0.9144) == {"unit": "yd", "value": 1000, "text": "1000 yd"}


# ----------------------------------------------------------------------------- 4 a zone a line uses
def test_a_zone_used_by_a_line_only_cannot_be_deleted(penv):
    r = penv.delete("/api/zones/fake_easy")
    assert r.status_code == 409, r.text
    assert "wo_pool" in json.dumps(ok(penv.get("/api/where-used?kind=zone&id=fake_easy")))
    assert ops.block_zones([M.Block(id="b1", kind="repeat", reps=2, blocks=[swim("b2", 50, target="fake_hard")]),
                            swim("b3", 50, target="none")]) == {"fake_hard"}


def test_a_line_that_names_no_zone_of_the_sport_is_an_error(pool):
    ws = pool_ws(workout(blocks=[swim("b1", 100.0, target="nope")]))
    assert [i.where.field for i in validate(ws) if i.severity == "error"] == ["blocks.b1.target"]


def test_the_new_workout_template_knows_the_zones_of_its_lines(pool):
    ws = pool_ws()
    t = M.WorkoutTemplate(type="fake_day", name_pattern="", pool=M.Pool(50, "m"),
                          blocks=[swim("b1", 100.0, target="fake_easy"), swim("b2", 100.0, target="gone")])
    assert workout_template.refs(t)["zones"] == {"fake_easy", "gone"}
    assert workout_template.as_workout(ws, "fake", t).pool == M.Pool(50, "m")
    ws.settings.new_workout = {"fake": t}
    draft, _, gone = workout_template.start_draft(ws, "fake")
    assert [b.target for b in draft.blocks] == ["fake_easy", None] and gone == [{"kind": "zone", "id": "gone"}]


# ----------------------------------------------------------------------------- 5 a day's change
def test_a_day_changes_the_length_and_the_type_of_a_line(pool):
    ws = pool_ws()
    e = entry(overrides={"b1": M.BlockOverride(length=200.0, type="Main", stroke="fly")})
    ws.calendar = [e]
    assert not [i for i in validate(ws) if i.severity == "error"]
    day, payload, _ = built(ws, e)
    b = day.blocks[0]
    assert (b.length, b.type, b.stroke) == (200.0, "Main", "fly")
    assert payload["workoutSegments"][0]["workoutSteps"][0]["endConditionValue"] == 200.0
    assert ws.workouts[0].blocks[0].length == 400.0


def test_a_day_never_changes_the_type_of_a_step(env):
    e = next(e for e in env.calendar() if not e["frozen"] and e["sport"] == "run" and e["date"] > "2026-10-23")
    w = next(w for w in env.ws()["workouts"] if w["id"] == e["workout"])
    step = next(b for b in w["blocks"] if b["kind"] == "step")
    r = env.put(f"/api/calendar/{e['id']}", {**e, "overrides": {step["id"]: {"type": "Rest"}}})
    assert r.status_code == 422, r.text


# ----------------------------------------------------------------------------- 6 frozen days
def test_a_frozen_day_gets_its_extras_and_its_efforts_back(pool):
    ws = pool_ws(workout(pool=M.Pool(25, "yd"), duration="0:30"))
    now = dt.datetime(2026, 11, 3, 8, 0)
    e = freeze.freeze(Engine(ws), entry(), now)
    ws.calendar = [e]
    ws.workouts[0].blocks[0].length = 999.0                                       # the library moved on
    ws.workouts[0].pool = None
    fv = freeze.frozen_view(Engine(ws), e)
    steps = fv.payload["workoutSegments"][0]["workoutSteps"]
    assert [s["endUnit"] for s in steps] == ["yd", "yd"] and [s[SENT_WORD] for s in steps] == ["easy", "hard"]
    assert fv.payload["poolUnit"] == "yd"
    e.frozen_snapshot.steps[0].main = True                                        # written over the step's own type
    assert freeze.frozen_view(Engine(ws), e).payload["workoutSegments"][0]["workoutSteps"][0]["stepType"] == {"stepTypeKey": "main"}
    again = ops._snapshot_as_workout(ws, Engine(ws), e, freeze.frozen_view(Engine(ws), e), "wo_again", "Again", None)
    assert again.pool == M.Pool(25, "yd") and again.duration == "0:30"            # what was sent wins; the rest is copied
    assert [(b.length, b.target) for b in again.blocks] == [(400, "fake_easy"), (100, "fake_hard")]      # two efforts told apart


def test_a_day_saved_as_a_workout_keeps_the_sports_own_fields(penv):
    e = add(penv, "wo_open", duration="0:50")
    made = ok(penv.post(f"/api/calendar/{e['id']}/save-as-workout", {"name": "Lake 2"}), 201)
    made = made.get("workout", made)
    assert made["open_water"] is True and not made.get("duration")          # the session's own isn't the workout's


# ----------------------------------------------------------------------------- 7 it stays in the app
def test_an_open_water_session_is_never_sent_listed_or_warned_about(penv):
    add(penv)
    add(penv, "wo_open", "2026-11-03", duration="0:45")
    add(penv, "wo_open", "2026-11-04")
    assert ok(penv.get("/api/garmin/status"))["pending_changes"] == 1
    d = dry_run(penv)
    assert d["counts"]["plan_only"] == 2 and "left_out" not in d["counts"]
    assert not [r for r in d["rows"] if "Lake" in r["name"]] and sum("stay in the app" in x for x in d["lines"]) == 1
    rows = penv.calendar(resolved="true")
    assert [r.get("plan_only") for r in rows] == [None, True, True]
    f = ok(penv.get("/api/export/garmin.json"))
    assert len(f["workouts"]) == len(f["schedule"]) == 1 and "warnings" not in f
    push(penv)
    assert len(FakeGarmin.W) == 1
    assert ok(penv.get("/api/garmin/status"))["pending_changes"] == 0 and dry_run(penv)["nothing_to_do"]


def test_a_pool_session_turned_into_open_water_leaves_garmin(penv):
    e = add(penv)
    push(penv)
    assert len(FakeGarmin.W) == len(FakeGarmin.C) == 1 and get(penv, e["id"])["garmin"]["workout_id"]
    w = ok(penv.get("/api/workouts/wo_pool"))
    w = w.get("workout", w)
    ok(penv.put("/api/workouts/wo_pool", {**{k: v for k, v in w.items() if k in M.Workout.__dataclass_fields__}, "open_water": True}))
    assert ok(penv.get("/api/garmin/status"))["pending_changes"] == 1             # a push has something to remove
    push(penv)
    assert not FakeGarmin.C and not FakeGarmin.W
    assert not (get(penv, e["id"]).get("garmin") or {}).get("workout_id")
    assert ok(penv.get("/api/garmin/status"))["pending_changes"] == 0


def test_a_session_with_a_pool_has_no_duration_but_an_open_water_one_may(penv):
    r = penv.post("/api/calendar", {"id": "", "date": "2026-11-05", "sport": "fake", "workout": "wo_pool", "duration": "0:45",
                                    "overrides": {}, "removed": [], "added": []})
    assert refused(r, "validate.size_not_for_sport"), r.text
    add(penv, "wo_open", duration="0:45")


# ----------------------------------------------------------------------------- 8 done sessions
def done(date, km, seconds=600):
    return entry(date=date, id_="c_done01", actual=M.Actual(activity_id=1, match="auto", distance_km=km, duration_s=seconds))


@pytest.mark.parametrize("km, status", [(0.5, "done"), (0.45, "done"), (0.449, "short"), (0.551, "long")])
def test_a_done_session_is_compared_by_its_distance(pool, km, status):
    ws = pool_ws()
    e = done("2026-10-20", km)
    plan = planned_done.plan_side(Engine(ws), e)
    assert plan["distance_km"] == 0.5
    assert matching.session_status(e, TODAY, 1, None, plan["distance_km"]) == status
    frozen = freeze.freeze(Engine(ws), e, dt.datetime(2026, 10, 21))
    assert frozen.frozen_snapshot.est_km == 0.5 and matching.session_status(frozen, TODAY) == status


def test_the_other_sports_are_compared_as_before():
    for key in ("strength", "bike"):
        e = M.CalendarEntry(id="c_aaaaaa", date="2026-10-20", sport=key, workout="w")
        assert not matching.compares_estimate(e) and matching.compared_km(e, 12.0) is None and matching.km_decimals(key) == 2
    run = M.CalendarEntry(id="c_aaaaaa", date="2026-10-20", sport="run", workout="w", km=10)
    assert not matching.compares_estimate(run) and matching.compared_km(run, 12.0) == 10
    unknown = M.CalendarEntry(id="c_aaaaaa", date="2026-10-20", sport="rowing", workout="w",
                              actual=M.Actual(activity_id=1, distance_km=1, duration_s=60))
    assert matching.session_status(unknown, TODAY, 60) == "done"


def test_two_sessions_on_a_day_match_by_distance_and_keep_their_decimals(pool):
    ws = pool_ws(workout(), workout("wo_long", blocks=[swim("b1", 2000.0)]))
    day = "2026-10-20"
    ws.calendar = [entry("wo_long", "c_long", day), entry("wo_pool", "c_short", day)]
    rows = [activity(1, day, 10, km=0.4572), activity(2, day, 40, km=1.9)]
    links = matching.match(ws.calendar, rows, today=TODAY, sports=["fake"], estimate=planned_done.estimates(ws))
    assert {x.entry_id: x.activity_id for x in links} == {"c_long": 2, "c_short": 1}
    assert matching.headline(rows[0], "fake")["distance_km"] == 0.4572 and matching.headline(rows[0])["distance_km"] == 0.46
    (week,) = matching.week_totals(ws.calendar, rows[:1], dt.date(2026, 10, 19), dt.date(2026, 10, 25), TODAY, sports=["fake"])
    assert week["by_sport"]["fake"]["done_km"] == 0.4572 and week["done_km"] == 0


def test_a_planned_step_says_its_send_off_and_its_effort():
    rest = M.NormStep(step_type="rest", end="send_off", end_value=90)
    assert planned_done._end(rest) == {"by": "send_off", "s": 90}
    assert planned_done._target(M.NormTarget(type="effort", word="hard")) == {"by": "effort", "word": "hard"}


# ----------------------------------------------------------------------------- 9 typed lines
def test_typed_lines_are_read_and_nothing_is_saved(penv):
    before = penv.file_bytes()
    r = ok(penv.post("/api/sports/fake/read-lines", {"text": "400\nhello", "pool": {"length": 25, "unit": "yd"}, "lang": "fr"}))
    good, bad = r["lines"]
    assert good["read"] and good["messages"] == [] and good["blocks"][0]["length"] == 400 and good["blocks"][0]["note"] == "yd fr"
    assert not bad["read"] and bad["blocks"] == [] and bad["messages_codes"][0]["code"] == "sports.no_typed_lines"
    assert penv.file_bytes() == before
    assert penv.post("/api/sports/fake/read-lines", {"text": "1", "lang": "de"}).status_code == 422
    assert penv.post("/api/sports/fake/read-lines", {"text": "1" * 10001}).status_code == 422


@pytest.mark.parametrize("key", ["run", "strength", "bike"])
def test_the_other_sports_do_not_offer_it(env, key):
    r = env.post(f"/api/sports/{key}/read-lines", {"text": "400"})
    assert r.status_code == 404 and r.json()["code"] == "sports.no_typed_lines"


def test_the_sports_list_says_who_measures_a_distance(env):
    assert {s["sport"]: s["measures_distance"] for s in ok(env.get("/api/sports"))["sports"]} == {
        "run": True, "strength": False, "bike": False, "swim": True}


# ----------------------------------------------------------------------------- 10 share files
def test_only_a_file_with_a_swim_in_it_needs_schema_8(pool):
    ws = pool_ws(workout(), workout("wo_fake_plain", blocks=[M.Block(id="b1", kind="step", type="Rest", ends="Lap button")]))

    def number(**kw):
        return exchange.export_bundle(ws, kw.get("sets", ()), kw.get("workouts", ()), (), False, dt.datetime(2026, 11, 1))["schema"]
    assert number(workouts=("wo_pool",)) == 8 and number(workouts=("wo_fake_plain",)) == 3
    ws.workouts[1].pool = M.Pool(50, "m")
    assert number(workouts=("wo_fake_plain",)) == 8
    low = exchange.lowest_schema
    assert low({"zone": [{"key": "z", "effort": "hard"}]}) == low({"zone": [{"key": "z", "css": {"offset_s": 0}}]}) == 8
    assert low({"zone": [{"key": "z", "power": {}}]}) == 7
    assert low({"plan": [{"days": [{"overrides": {"b1": {"stroke": "fly"}}}]}]}) == 8
    assert low({"plan": [{"days": [{"overrides": {"b1": {"length": 5}}}]}]}) == 6


# ----------------------------------------------------------------------------- 11 a triathlon's parts are nobody's
def test_no_sport_accepts_a_multisport_activity_or_a_transition():
    for sport in installed_sports():
        for key in ("multi_sport", "transition", "transition_v2", "swim_to_bike_transition", "bike_to_run_transition"):
            assert not sport.accepts_activity(key), (sport.key, key)


def test_a_session_is_read_wherever_its_steps_are_numbered_from():
    """A race keeps one numbering over all its legs: a leg's steps don't start at 1."""
    payload = json.loads(json.dumps(built_run()))
    for n, st in enumerate(payload["workoutSegments"][0]["workoutSteps"]):
        st["stepOrder"] = 40 + n
    payload["sportType"] = {"sportTypeId": 10, "sportTypeKey": "multi_sport"}
    assert get_sport("run").normalise_garmin_steps(payload) == get_sport("run").normalise_garmin_steps(built_run())


def built_run():
    ws = M.Workspace()
    ws.types = [M.WorkoutType(key="ga", name="GA", sport="run", color="#112233", quality=False)]
    ws.workouts = [M.Workout(id="wo_run", name="Easy", sport="run", type="ga", name_pattern="Easy", halfway=False, blocks=[
        M.Block(id="b1", kind="step", type="Warm-up", ends="Distance", km=2, target="none"),
        M.Block(id="b2", kind="step", type="Run", ends="Fill", target="none")])]
    return built(ws, M.CalendarEntry(id="c_aaaaaa", date="2026-11-02", sport="run", workout="wo_run", km=10))[1]
