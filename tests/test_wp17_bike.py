"""WP17 M5 (docs/sports/bike.md): the bike back end. No one's real numbers: FTP 250 W, LTHR 160.

1 schema 7; 2 enabling, default zones and types; 3 which definition is sent; 4 limits and messages; 5 sizes, the Fill,
estimates; 6 names, events, weeks; 7 quick add; 8 share files; 9 the AI's batch. Garmin is in test_wp17_bike_garmin.py, the dated
FTP in test_wp17_bike_history.py."""
import copy
import json
from pathlib import Path

import pytest

from alex import event_text
from alex import exchange as X
from alex import model as M
from alex import quick_add
from alex.engine import Engine, EngineError
from alex.profile import zone_order, zone_row
from alex.schema_check import Checker, load_schema
from alex.sports import get_sport
from alex.validate import validate

BIKE = get_sport("bike")
STARTER = Path(__file__).resolve().parent.parent / "examples" / "starter-bike.alex.json"


def starter():
    return json.loads(STARTER.read_text(encoding="utf-8"))


def ride_ws(ftp=250, lthr=160, hr_max=None, **bike):
    """A rider with the nine example rides: the default zones and types, those of the file, and a plain profile."""
    ws = M.Workspace()
    bundle, problems = X.parse_bundle(starter(), "bike")
    assert problems == []
    ws.zones = BIKE.default_zones() + [z for z in bundle.zones if z.key in ("bike_under", "bike_over")]
    ws.types, ws.sets, ws.workouts = BIKE.default_types(), bundle.sets, bundle.workouts
    ws.profile.sports = ["run", "bike"]
    ws.profile.hr = M.ProfileHr(max=hr_max, lthr=lthr)
    if ftp or bike:
        ws.profile.bike = M.ProfileBike(ftp=ftp, **bike)
    return ws


def entry(workout, id_="c_1", date="2026-11-02", **kw):
    return M.CalendarEntry(id=id_, date=date, sport="bike", workout=workout, **kw)


def built(ws, workout, **kw):
    e = Engine(ws)
    day = e.resolve_day(entry(workout, **kw))
    payload, version, summary = e.payload(day)
    return day, payload, summary


def messages_of(ws, severity=None):
    return [i.message for i in validate(ws) if severity in (None, i.severity)]


def zone_of(ws, key):
    return next(z for z in ws.zones if z.key == key)


@pytest.fixture
def benv(make_env):
    """An app with run and bike ticked, and an FTP and an LTHR typed."""
    env = make_env(imported=False)
    r = env.post("/api/setup/data-folder", {"path": str(env.folder), "create_workspace": True, "workspace_name": "Rides"})
    assert r.status_code == 200, r.text
    env.enable("bike")
    p = env.get("/api/profile").json()
    r = env.put("/api/profile", {**p, "hr": {"max": None, "rest": None, "lthr": 160}, "bike": {"ftp": 250}})
    assert r.status_code == 200, r.text
    return env


@pytest.fixture
def renv(benv):
    """The same with the nine example rides imported."""
    r = benv.post("/api/exchange/import", {"file": starter(), "apply": True})
    assert r.status_code == 200, r.text
    return benv


# ----------------------------------------------------------------------------- 1 schema 7
def test_the_new_keys_are_schema_valid_and_left_out_when_unset():
    ws = ride_ws(hr=M.ProfileBikeHr(max=180), zone_mode="hr", speed_kmh=30.5)
    ws.profile.history = [M.ProfileChange(from_="2026-12-01", bike=M.ProfileChangeBike(ftp=265, hr=M.ProfileBikeHr(lthr=162)),
                                          applied=False)]
    ws.workouts[0].blocks[0].cadence = M.Cadence(low=85, high=95)
    ws.sets[0].segments[0].cadence = M.Cadence(low=60, high=60)
    ws.calendar = [entry("wo_bike_endurance", id_="c_1a2b3c", duration="1:30", overrides={"b1": M.BlockOverride(cadence=M.Cadence(low=80, high=90))})]
    text = M.dumps(ws)
    schema = load_schema()
    assert not Checker(schema).errors(schema, json.loads(text))
    assert M.dumps(M.load_workspace(json.loads(text))) == text
    empty = json.loads(M.dumps(M.Workspace()))
    assert empty["schema"] == 9 and "bike" not in empty["profile"]


@pytest.mark.parametrize("change", [
    lambda d: d["profile"]["bike"].__setitem__("ftp", 700), lambda d: d["profile"]["bike"].__setitem__("zone_mode", "pace"),
    lambda d: d["profile"]["run"].__setitem__("zone_mode", "power"), lambda d: d["zones"][0]["power"].pop("low_pct"),
    lambda d: d["workouts"][0]["blocks"][0].__setitem__("cadence", {"low": 10, "high": 90}),
    lambda d: d["zones"][0].update(mode="power", power=None)])
def test_the_schema_refuses_what_the_design_does(change):
    schema = load_schema()
    d = json.loads(M.dumps(ride_ws()))
    assert not Checker(schema).errors(schema, d)
    change(d)
    assert Checker(schema).errors(schema, d)


def test_migration_6_to_7_changes_no_data():
    old = {**json.loads(M.dumps(M.Workspace())), "schema": 6}
    new, steps = M.migrate(copy.deepcopy(old))
    assert steps == [7, 8, 9] and {**new, "schema": 6} == old


# ----------------------------------------------------------------------------- 2 enabling
WATTS = {"bike_recovery": (113, 138), "bike_endurance": (140, 188), "bike_tempo": (190, 225), "bike_sweet_spot": (220, 235),
         "bike_threshold": (228, 263), "bike_vo2max": (265, 300), "bike_anaerobic": (303, 375), "bike_sprint": (375, 500)}
BPM = {"bike_recovery": (100, 109), "bike_endurance": (110, 133), "bike_tempo": (134, 150), "bike_sweet_spot": (144, 152),
       "bike_threshold": (152, 168), "bike_vo2max": (170, 184)}


def test_the_default_zones_in_watts_and_bpm():
    ws = ride_ws()
    for z in BIKE.default_zones():
        defs = BIKE.resolve_definitions(z, ws.profile, ws.settings)
        assert (defs["power"].low, defs["power"].high) == WATTS[z.key]
        assert ("hr" in defs) == (z.key in BPM)
        if z.key in BPM:
            assert (defs["hr"].low, defs["hr"].high) == BPM[z.key] and defs["hr"].is_cap == (z.key == "bike_recovery")
    assert [m for m in messages_of(ws)] == []


@pytest.mark.parametrize("lang, zone, type_", [("en", "Recovery", "Long ride"), ("fr", "Récupération", "Sortie longue")])
def test_enabling_adds_the_zones_and_types_in_the_apps_language_and_one_undo_takes_all_back(make_env, lang, zone, type_):
    env = make_env(imported=False)
    env.post("/api/setup/data-folder", {"path": str(env.folder), "create_workspace": True, "workspace_name": "Rides"})
    before = env.file_bytes()
    p = env.get("/api/profile").json()
    assert env.put(f"/api/profile?lang={lang}", {**p, "sports": ["run", "bike"]}).status_code == 200
    ws = env.ws()
    assert next(z["name"] for z in ws["zones"] if z["key"] == "bike_recovery") == zone
    assert next(t["name"] for t in ws["types"] if t["key"] == "bike_long") == type_
    assert len([z for z in ws["zones"] if z["sport"] == "bike"]) == 8 and len([t for t in ws["types"] if t["sport"] == "bike"]) == 10
    assert env.get("/api/changes").json()["changes"][0]["label"] == "Enable Bike"
    assert env.post("/api/undo").status_code == 200
    assert env.file_bytes() == before


def test_the_sport_as_the_screens_get_it(benv):
    info = next(s for s in benv.get("/api/sports").json()["sports"] if s["sport"] == "bike")
    assert info["size_kinds"] == ["time", "distance"] and info["session_fields"] == ["duration", "km"]
    assert info["fill"] == "optional" and info["max_repeat_depth"] == 2 and not info["halfway"]
    assert info["zone_modes"] == ["power", "hr"] and info["target_kinds"] == ["Power", "HR", "Cadence", "None"]
    assert info["end_kinds"][0] == "Time" and list(info["recovery_params"]) == ["Time", "% of rep", "Lap button"]


def test_zones_in_order_by_their_share_of_the_ftp_then_hr_only():
    ws = ride_ws()
    ws.zones.append(M.Zone(key="bike_by_feel", name="By feel", sport="bike", hr=M.HrSpec(basis="lthr", low_pct=80, high_pct=90)))
    ws.zones.append(M.Zone(key="bike_free", name="Free", sport="bike"))
    order = ["bike_recovery", "bike_endurance", "bike_tempo", "bike_sweet_spot", "bike_under", "bike_threshold",
             "bike_over", "bike_vo2max", "bike_anaerobic", "bike_sprint", "bike_by_feel", "bike_free"]
    assert zone_order(ws) == order
    ws.profile.bike = None                                                      # the same without an FTP
    assert zone_order(ws) == order


# ----------------------------------------------------------------------------- 3 which definition is sent
BOTH, POWER, HR = "bike_threshold", "bike_sprint", "hr_only"


@pytest.mark.parametrize("have, mode, zone, sent", [
    ("ftp lthr", None, BOTH, ("power", "profile")), ("ftp lthr", "hr", BOTH, ("hr", "profile")),
    ("ftp lthr", None, HR, ("hr", "only_definition")), ("ftp lthr", "hr", POWER, ("power", "only_definition")),
    ("lthr", None, BOTH, ("hr", "profile_gap")), ("lthr", None, POWER, (None, "profile_gap")), ("lthr", "hr", BOTH, ("hr", "profile")),
    ("ftp", "hr", BOTH, ("power", "profile_gap")), ("ftp", None, HR, (None, "profile_gap")),
    ("max", None, BOTH, (None, "profile_gap")), ("", None, BOTH, (None, "profile_gap"))])
def test_the_definition_sent_follows_what_the_profile_has(have, mode, zone, sent):
    ws = ride_ws(ftp=250 if "ftp" in have else None, lthr=160 if "lthr" in have else None, hr_max=185 if "max" in have else None,
                 zone_mode=mode)
    ws.zones.append(M.Zone(key=HR, name="HR", sport="bike", hr=M.HrSpec(basis="lthr", low_pct=80, high_pct=90)))
    row = zone_row(zone_of(ws, zone), ws.profile, ws.settings)
    assert (row["sent_mode"], row["mode_from"]) == sent and row["issues"] == []
    assert row["resolved"]["kind"] == {"power": "Power", "hr": "HR", None: "None"}[sent[0]]
    assert row["pace"] is None and not messages_of(ws, "error")


def test_a_zones_own_mode_wins_and_the_row_shows_each_definition():
    ws = ride_ws()
    z = zone_of(ws, "bike_sweet_spot")
    z.mode = "hr"
    row = zone_row(z, ws.profile, ws.settings)
    assert (row["sent_mode"], row["mode_from"]) == ("hr", "zone")
    assert (row["power"]["low_text"], row["power"]["high_text"]) == ("220", "235") and row["power"]["kind"] == "Power"
    assert (row["hr"]["low"], row["hr"]["high"]) == (144, 152) and row["power"]["assumed_pace"] is None


def test_an_empty_profile_gives_one_warning_and_every_ride_is_still_built():
    ws = ride_ws(ftp=None, lthr=None)
    ws.calendar = [entry("wo_bike_sst", duration="1:30")]
    found = validate(ws)
    assert [(i.severity, i.where.kind, i.where.field) for i in found] == [("warning", "profile", "bike.ftp")]
    assert found[0].message.code == "sport_bike.no_target_yet"
    _day, p, summary = built(ws, "wo_bike_sst", duration="1:30")
    steps = p["workoutSegments"][0]["workoutSteps"]
    assert steps[0]["targetType"]["workoutTargetTypeKey"] == "no.target" and steps[0]["description"] == "Endurance"
    assert summary.startswith("Endurance 10:00")
    assert steps[1]["workoutSteps"][0]["description"] == "Sweet spot"
    ws.workouts[4].blocks[0].note = "Spin"                                          # a typed note wins
    assert built(ws, "wo_bike_sst", duration="1:30")[1]["workoutSegments"][0]["workoutSteps"][0]["description"] == "Spin"
    ws.profile.sports = ["run"]
    assert messages_of(ws, "warning") == []                                          # a run-only athlete never sees it


def test_the_bikes_own_heart_rates_come_first():
    ws = ride_ws(ftp=None, hr_max=190, hr=M.ProfileBikeHr(max=180, lthr=150))
    ws.profile.hr.rest = 50
    z = zone_of(ws, "bike_threshold")
    assert (lambda r: (r.low, r.high))(BIKE.resolve_zone(z, ws.profile, ws.settings)) == (143, 158)
    z.hr.basis, z.hr.low_pct, z.hr.high_pct = "hrr", 50, 60
    assert (lambda r: (r.low, r.high))(BIKE.resolve_zone(z, ws.profile, ws.settings)) == (115, 128)      # 50 + x % of 130


def test_an_hr_end_above_the_max_is_lowered_to_it():
    ws = ride_ws(ftp=None, hr_max=175)
    z = zone_of(ws, "bike_vo2max")
    rt = BIKE.resolve_zone(z, ws.profile, ws.settings)
    assert (rt.low, rt.high) == (170, 175) and messages_of(ws) == []
    ws.profile.hr.max = 168
    rt = BIKE.resolve_zone(z, ws.profile, ws.settings)
    assert (rt.low, rt.high) == (163, 168)
    assert [i.where.id for i in validate(ws) if i.message.params["message"].code == "sport_bike.lthr_near_max"] == ["bike_vo2max"]
    ws.profile.bike = M.ProfileBike(ftp=250)                                     # sent in watts: nothing to say
    assert messages_of(ws) == []


def test_two_ends_are_one_watt_apart_and_above_1000_w_warns():
    ws = ride_ws(ftp=50)
    z = zone_of(ws, "bike_sprint")
    z.power = M.PowerSpec(100, 100.5)
    rt = BIKE.resolve_zone(z, ws.profile, ws.settings)
    assert (rt.low, rt.high) == (50, 51)
    ws.profile.bike.ftp, z.power = 600, M.PowerSpec(150, 200)
    assert [i.message.params["message"].code for i in validate(ws)] == ["sport_bike.above_1000_w"]


# ----------------------------------------------------------------------------- 4 limits
@pytest.mark.parametrize("bike, field", [
    (dict(ftp=49), "bike.ftp"), (dict(ftp=601), "bike.ftp"), (dict(ftp=200.5), "bike.ftp"),
    (dict(ftp=250, hr=M.ProfileBikeHr(max=59)), "bike.hr.max"), (dict(ftp=250, hr=M.ProfileBikeHr(lthr=251)), "bike.hr.lthr"),
    (dict(ftp=250, hr=M.ProfileBikeHr(max=170, lthr=170)), "bike.hr.lthr"), (dict(ftp=250, hr=M.ProfileBikeHr(max=160)), "bike.hr.max"),
    (dict(ftp=250, speed_kmh=9.9), "bike.speed_kmh"), (dict(ftp=250, speed_kmh=30.25), "bike.speed_kmh"),
    (dict(ftp=250, zone_mode="pace"), "bike.zone_mode")])
def test_the_profiles_limits(bike, field):
    ws = ride_ws(**bike)
    assert [i.where.field for i in validate(ws) if i.severity == "error" and i.where.kind == "profile"] == [field]


@pytest.mark.parametrize("change, field", [
    (dict(power=M.PowerSpec(0, 50)), "power.low_pct"), (dict(power=M.PowerSpec(50, 301)), "power.high_pct"),
    (dict(power=M.PowerSpec(90, 90)), "power.low_pct"), (dict(hr=M.HrSpec(basis="lthr", low_pct=90, high_pct=131)), "hr.high_pct"),
    (dict(hr=M.HrSpec(basis="pulse", high_pct=80)), "hr.basis"), (dict(mode="hr", hr=None), "mode"), (dict(mode="power", power=None), "mode"),
    (dict(mode="pace"), "mode"), (dict(assumed_pace="5:00"), "assumed_pace"),
    (dict(pace=M.PaceSpec(centre=M.PaceCentre(pace="5:00"))), "pace")])
def test_a_zones_limits(change, field):
    ws = ride_ws()
    for k, v in change.items():
        setattr(zone_of(ws, "bike_tempo"), k, v)
    assert [i.where.field for i in validate(ws) if i.severity == "error" and i.where.kind == "zone"] == [field]


def test_power_and_cadence_are_refused_on_a_run():
    ws = ride_ws()
    ws.zones.append(M.Zone(key="easy", name="Easy", sport="run", assumed_pace="6:00", power=M.PowerSpec(50, 60)))
    ws.types.append(M.WorkoutType(key="ga", name="GA", sport="run", default_zone="easy"))
    ws.sets.append(M.Set(id="set_run", name="6×1 min", sport="run", kind="Tempo", segments=[
        M.Segment(reps=6, length=1, unit="min", target="easy", cadence=M.Cadence(low=80, high=90))]))
    ws.workouts.append(M.Workout(id="wo_run", name="Run", sport="run", type="ga", name_pattern="Run · {km} km", blocks=[
        M.Block(id="b1", kind="step", type="Run", ends="Fill", cadence=M.Cadence(low=80, high=90))]))
    found = {(i.where.kind, i.where.field) for i in validate(ws) if i.severity == "error"}
    assert found == {("zone", "power"), ("set", "segments.0.cadence"), ("workout", "blocks.b1.cadence")}


def test_what_a_ride_refuses():
    ws = ride_ws()
    wo = next(w for w in ws.workouts if w.id == "wo_bike_over_under")
    wo.blocks[1].blocks[1].type = "Progression"
    wo.blocks[2].progress_to = "bike_tempo"
    wo.blocks[3].cadence = M.Cadence(low=95, high=85)
    wo.blocks[0].cadence = M.Cadence(low=20, high=85)
    ws.sets[0].segments[0].recovery = M.Recovery(by="Distance", km=1)
    ws.sets[1].kind, ws.sets[1].segments[0].unit = "Strides", "m"
    found = {(i.where.id, i.where.field) for i in validate(ws) if i.severity == "error"}
    assert found == {("wo_bike_over_under", f"blocks.{x}") for x in ("b4.type", "b5.progress_to", "b6.cadence", "b1.cadence")} | {
        ("set_bike_tempo", "segments.0.recovery.by"), ("wo_bike_tempo", "blocks.b2.params.recovery_time"), ("set_bike_sst", "kind"), ("set_bike_sst", "segments.0.unit")}


def test_repeats_nest_two_deep_and_no_deeper(renv):
    wo = renv.get("/api/workouts/wo_bike_over_under").json()
    deep = copy.deepcopy(wo)
    deep["blocks"][1] = {"id": "b9", "kind": "repeat", "reps": 2, "blocks": [deep["blocks"][1]]}
    r = renv.put("/api/workouts/wo_bike_over_under", deep)
    assert r.status_code == 422 and "nest" in r.text
    assert renv.put("/api/workouts/wo_bike_over_under", wo).status_code == 200


# ----------------------------------------------------------------------------- 5 sizes and estimates
def sst_ws():
    """sports/bike.md#sizes-and-names's SST: the example's with a warm-up of 15:00 (1h10 fixed)."""
    ws = ride_ws()
    next(w for w in ws.workouts if w.id == "wo_bike_sst").blocks[0].time = "15:00"
    return ws


@pytest.mark.parametrize("size, ride, sec, km", [
    (dict(duration="1:30"), ("time", 1200), 5400, 42), (dict(duration="1:15"), ("time", 300), 4500, 35),
    (dict(km=40), ("distance", 7330), 40 / 28 * 3600, 40)])
def test_the_fill_table(size, ride, sec, km):
    day, p, _s = built(sst_ws(), "wo_bike_sst", **size)
    fill = p["workoutSegments"][0]["workoutSteps"][2]
    assert (fill["endCondition"]["conditionTypeKey"], fill["endConditionValue"]) == ride
    assert p["estimatedDurationInSecs"] == pytest.approx(sec, abs=1)
    ws = sst_ws()
    assert Engine(ws).totals(Engine(ws).resolve_day(entry("wo_bike_sst", **size))).km == pytest.approx(km, abs=.05)


def test_a_ride_too_short_says_what_fits():
    with pytest.raises(EngineError, match="leaves 2 min for the ride .minimum 5 min.; use at least 1h15"):
        built(sst_ws(), "wo_bike_sst", duration="1:12")


def test_two_fills_no_fill_and_two_sizes():
    ws = ride_ws()
    wo = next(w for w in ws.workouts if w.id == "wo_bike_sst")
    wo.blocks[0].ends, wo.blocks[0].time = "Fill", None
    _d, p, _s = built(ws, "wo_bike_sst", duration="1:33")                         # 38 min for two: 20 (to 5 min) and 18
    steps = p["workoutSegments"][0]["workoutSteps"]
    assert (steps[0]["endConditionValue"], steps[2]["endConditionValue"]) == (1200, 1080)
    _d, p, _s = built(ws, "wo_bike_30_30")
    assert p["estimatedDurationInSecs"] == 59 * 60 and p["workoutName"].endswith("30/30 3×8×30s")
    _d, p, _s = built(ws, "wo_bike_30_30", duration="1:10")                      # the rider's own figure wins
    assert p["estimatedDurationInSecs"] == 70 * 60
    with pytest.raises(EngineError, match="not both"):
        built(ws, "wo_bike_sst", duration="1:30", km=40)


@pytest.mark.parametrize("size, ride, sec", [(dict(duration="3:00"), ("time", 7200 - 900), 10800), (dict(km=60), ("distance", 25000), None)])
def test_a_size_on_nested_repeats(size, ride, sec):
    """Over-unders: 15:00 + 3 × (4 × 3:00 + 5:00) + 10:00 = 1h16 fixed, whatever the size counts in."""
    ws = ride_ws()
    fixed = 15 * 60 + 3 * (12 * 60 + 300) + 600
    _d, p, _s = built(ws, "wo_bike_over_under", **size)
    fill = p["workoutSegments"][0]["workoutSteps"][2]
    if sec:
        assert fill["endConditionValue"] == sec - fixed and p["estimatedDurationInSecs"] == sec
    else:
        assert fill["endConditionValue"] == pytest.approx((60 - fixed / 3600 * 28) * 1000, abs=6)
        assert p["estimatedDurationInSecs"] == pytest.approx(60 / 28 * 3600, abs=2)


def test_the_typed_speed_is_used_both_ways():
    ws = ride_ws(speed_kmh=20)
    e = Engine(ws)
    assert e.totals(e.resolve_day(entry("wo_bike_endurance", duration="1:30"))).km == pytest.approx(30)
    assert e.totals(e.resolve_day(entry("wo_bike_endurance", km=30))).sec == pytest.approx(5400)


# ----------------------------------------------------------------------------- 6 names, events, weeks
def test_names_and_summaries():
    ws = ride_ws()
    day, p, summary = built(ws, "wo_bike_sst", duration="1:15")
    assert p["workoutName"].endswith("SST 2×20 min · 1h15")
    assert summary.startswith("Warm-up 10:00 @ 140-188 W → 2 × [Interval 20:00 @ 220-235 W, Recovery 5:00 @ 113-138 W]"), summary
    assert built(ws, "wo_bike_endurance", duration="2:35")[2] == "Ride 2h35 @ 140-188 W"
    assert built(ws, "wo_bike_long", km=100)[0].name.endswith("Long ride · 100 km")
    s = next(x for x in ws.sets if x.id == "set_bike_over_under")
    assert BIKE.set_auto_name(s) == "Over-unders 4×(2+1 min)"
    s.kind = "Threshold"
    assert BIKE.set_auto_name(s) == "4×(2+1 min)"
    s.sets, s.segments = 1, s.segments[:1]
    s.segments[0].reps = 5
    assert BIKE.set_auto_name(s) == "5×2 min"


def test_a_recovery_in_percent_of_the_rep_is_in_the_name_when_it_isnt_the_sets_own():
    ws = ride_ws()
    s = next(x for x in ws.sets if x.id == "set_bike_vo2")
    s.segments[0].recovery = M.Recovery(by="% of rep", pct=100, target="bike_recovery")
    wo = next(w for w in ws.workouts if w.id == "wo_bike_vo2")
    wo.blocks[1].params = M.Params(sets=1, reps=5, length=4, unit="min", recovery_pct=50)
    assert "VO2 5×4 min (50% rec) · 1h30" in built(ws, "wo_bike_vo2", duration="1:30")[0].name


def test_the_event_title_says_the_duration_once():
    ws = ride_ws()
    e = Engine(ws)

    def title(wid, **kw):
        day = e.resolve_day(entry(wid, **kw))
        e.payload(day)
        return event_text.event_title(day, ws.settings.garmin_prefix)
    assert title("wo_bike_sst", duration="1:15") == "SST 2×20 min · 1h15"
    assert title("wo_bike_long", km=100) == "Long ride · 100 km · ~3 h 35"
    assert title("wo_bike_30_30") == "30/30 3×8×30s · ~1 h"
    next(w for w in ws.workouts if w.id == "wo_bike_sst").name_pattern = "SST {main}{extras}"
    assert title("wo_bike_sst", duration="1:15") == "SST 2×20 min · ~1 h 15"


def test_a_week_counts_rides_in_hours_and_adds_no_km_to_the_runs(renv):
    for date, wid, size in (("2026-11-02", "wo_bike_sst", {"duration": "1:15"}), ("2026-11-04", "wo_bike_endurance", {"km": 56})):
        r = renv.post("/api/calendar", {"id": "", "date": date, "sport": "bike", "workout": wid, "overrides": {}, "removed": [],
                                        "added": [], **size})
        assert r.status_code == 201, r.text
    (w,) = renv.get("/api/weeks?from=2026-11-02&to=2026-11-08").json()
    assert w["km"] == 0
    bike = next(s for s in w["sports"] if s["sport"] == "bike")
    assert (bike["total"]["unit"], bike["total"]["text"], bike["workouts"]) == ("time", "3h15", 2)
    ics = renv.get("/api/export/ics").text
    assert "CATEGORIES:Cycling" in ics and "SUMMARY:SST 2×20 min · 1h15" in ics


# ----------------------------------------------------------------------------- 7 quick add
@pytest.mark.parametrize("text, duration, km", [
    ("SST 1h15", "1:15", None), ("SST 1:15", "1:15", None), ("SST 2h", "2:00", None), ("SST 2H30 pm", "2:30", None), ("SST 40", None, 40)])
def test_quick_add_reads_a_duration_or_a_distance(text, duration, km):
    q = quick_add.parse(ride_ws(), text)
    assert q["issues"] == [] and (q["fill"]["duration"], q["fill"]["km"]) == (duration, km)


def test_quick_add_refuses_a_ride_with_both_sizes():
    q = quick_add.parse(ride_ws(), "Long ride 100 1h15")
    assert q["fill"] is None and [i["code"] for i in q["issues"]] == ["engine.two_sizes"]


def test_quick_add_reads_no_duration_on_a_run_and_a_set_shape_on_a_ride():
    ws = ride_ws()
    q = quick_add.parse(ws, "SST 3x15min 1h30")
    assert q["name"].endswith("SST 3×15 min · 1h30")
    ws.types.append(M.WorkoutType(key="ga", name="GA", sport="run"))
    ws.workouts.append(M.Workout(id="wo_run", name="Jogging", sport="run", type="ga", name_pattern="Jogging · {km} km",
                                 blocks=[M.Block(id="b1", kind="step", type="Run", ends="Fill", target="none")]))
    assert quick_add.parse(ws, "Jogging 1h15")["fill"] is None


# ----------------------------------------------------------------------------- 8 share files
def test_the_example_rides_pass_the_check():
    ws = X.reference_workspace()
    import datetime as dt
    import random
    bundle, problems = X.parse_bundle(starter(), "run")
    result, _p = X.preview_import(ws, bundle, [], dt.date(2026, 11, 2), random.Random(1), problems)
    assert result["issues"] == [] and result["sports_to_enable"] == ["bike"] and len(result["preview"]["workouts"]) == 9
    assert {w["name"]: w["duration_s"] for w in result["preview"]["workouts"]}["30/30"] == 59 * 60


def test_the_example_rides_are_the_defaults_own_zones_and_types():
    f = starter()
    zones, types = ({x.key: M.to_dict(x) for x in xs} for xs in (BIKE.default_zones(), BIKE.default_types()))
    assert {z["key"] for z in f["zones"]} - set(zones) == {"bike_under", "bike_over"}
    assert all(z == zones[z["key"]] for z in f["zones"] if z["key"] in zones) and all(t == types[t["key"]] for t in f["types"])


def test_an_import_says_which_sport_it_needs_and_enables_it_only_when_ticked(make_env):
    env = make_env(imported=False)
    env.post("/api/setup/data-folder", {"path": str(env.folder), "create_workspace": True, "workspace_name": "Runs"})
    pv = env.post("/api/exchange/import", {"file": starter()}).json()
    assert pv["sports_to_enable"] == ["bike"] and pv["blocking"] == 0
    (gap,) = pv["issues"]                                                          # no FTP and no LTHR: a note
    assert gap["profile_gap"] and gap["code"] == "sport_bike.no_target_yet" and not gap["blocking"]
    before = env.file_bytes()
    assert env.post("/api/exchange/import", {"file": starter(), "apply": True}).status_code == 422
    assert env.file_bytes() == before
    r = env.post("/api/exchange/import", {"file": starter(), "apply": True, "enable_sports": True})
    assert r.status_code == 200, r.text
    assert env.ws()["profile"]["sports"] == ["run", "bike"] and "bike" not in json.loads(env.file_bytes())["profile"]


def test_a_zone_of_yours_is_compared_in_your_watts_or_in_percent(renv):
    f = starter()
    f["zones"][4]["power"] = {"low_pct": 95, "high_pct": 100}
    row = next(r for r in renv.post("/api/exchange/import", {"file": f}).json()["rows"] if r["id"] == "bike_threshold" and r["kind"] == "zone")
    assert (row["yours"], row["file"]) == ("228 - 263 W", "238 - 250 W")
    p = renv.get("/api/profile").json()
    assert renv.put("/api/profile", {**p, "hr": {"max": None, "rest": None, "lthr": None}, "bike": {}}).status_code == 200
    row = next(r for r in renv.post("/api/exchange/import", {"file": f}).json()["rows"] if r["id"] == "bike_threshold" and r["kind"] == "zone")
    assert (row["yours"], row["file"]) == ("91-105 % FTP", "95-100 % FTP")


def test_only_a_file_with_a_ride_in_it_says_schema_7():
    def lists(**kw):
        return {k: kw.get(k, []) for k in ("zone", "type", "set", "exercise", "workout", "plan")}
    step = {"id": "b1", "kind": "step", "type": "Interval"}
    rpm = {"low": 80, "high": 90}
    assert X.lowest_schema(lists(workout=[{"blocks": [step]}], zone=[{"key": "z", "mode": "hr"}])) == 3
    for has in (dict(zone=[{"key": "z", "power": {}}]), dict(zone=[{"key": "z", "mode": "power"}]),
                dict(workout=[{"blocks": [{"id": "r", "kind": "repeat", "blocks": [{**step, "type": "Ride"}]}]}]),
                dict(workout=[{"blocks": [{**step, "cadence": rpm}]}]), dict(set=[{"segments": [{"length": 1, "cadence": rpm}]}]),
                dict(plan=[{"days": [{"overrides": {"b1": {"cadence": rpm}}}]}]),
                dict(plan=[{"days": [{"added": [{"after": None, "block": {**step, "cadence": rpm}}]}]}]),
                dict(plan=[{"days": [{"local_blocks": [{**step, "type": "Ride"}]}]}])):
        assert X.lowest_schema(lists(**has)) == 7, has


def test_an_export_holds_no_ftp(renv):
    f = renv.post("/api/exchange/export", {"workouts": ["wo_bike_sst"], "include_dependencies": True}).json()
    assert f["schema"] == 7 and "ftp" not in json.dumps(f).lower() and "profile" not in f


# ----------------------------------------------------------------------------- 9 the AI's batch
def test_a_batch_writes_rides_and_never_the_profile(renv):
    ops = [{"op": "save_set", "ref": "$s", "set": {"name": "Cadence", "sport": "bike", "kind": "Cadence", "pattern": False, "sets": 1,
            "skip_last_recovery": True, "segments": [{"reps": 6, "length": 1, "unit": "min", "target": "bike_endurance",
                                                       "cadence": {"low": 100, "high": 110},
                                                       "recovery": {"by": "Time", "time": "2:00", "target": "bike_recovery"}}]}},
           {"op": "save_workout", "ref": "$w", "workout": {"name": "Spin-ups", "sport": "bike", "type": "bike_sprints",
            "name_pattern": "Spin-ups{extras} · {size}", "blocks": [
                {"id": "b1", "kind": "set", "set": "$s", "main": True},
                {"id": "b2", "kind": "step", "type": "Ride", "ends": "Fill", "cadence": {"low": 85, "high": 95}}]}},
           {"op": "add_session", "date": "2026-11-05", "workout": "$w", "duration": "1:00"},
           {"op": "add_session", "date": "2026-11-06", "text": "SST 1h15"},
           {"op": "add_session", "date": "2026-11-07", "workout": "wo_bike_long", "km": 80}]
    pv = renv.post("/api/batch/preview", {"label": "Rides", "strict": True, "ops": ops}).json()
    assert pv["refused"] == [], pv
    r = renv.client.post("/api/batch/apply", json={"preview_id": pv["preview_id"]}, headers={"If-Match": pv["etag"]})
    assert r.status_code == 200, r.text
    got = sorted((e["date"], e["duration"], e["km"]) for e in renv.calendar())
    assert got == [("2026-11-05", "1:00", None), ("2026-11-06", "1:15", None), ("2026-11-07", None, 80)]
    from alex.mcp_server import ALLOWED
    assert not any(m != "GET" and "profile" in p for m, p in ALLOWED)


def test_a_day_changes_the_cadence_of_a_step(renv):
    pv = renv.post("/api/preview/workout", {"workout": "wo_bike_endurance", "duration": "1:00", "date": "2026-11-05",
                                            "overrides": {"b1": {"cadence": {"low": 80, "high": 90}}}})
    assert pv.status_code == 200, pv.text
    pv = pv.json()
    assert pv["steps"][0]["text"] == "Ride 1h @ 140-188 W, 80-90 rpm"
    assert pv["steps"][0]["norm"]["secondary"] == {"type": "cadence", "low": 80, "high": 90}
