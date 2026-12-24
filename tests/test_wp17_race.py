"""WP17 M8, step T4 (docs/sports/multisport.md#race-days): the race day form and what saves it. Made-up numbers.

1 the races; 2 the form's rows, times and choices; 3 saved on the calendar, and its legs' names; 4 no CSS, no FTP; 5 in a plan."""
import pytest

from test_wp17_core import empty_env
from test_wp17_multi import SAT, legs_on, refused, tri, undone  # noqa: F401
from test_wp17_strength_garmin import get, ok

from alex import model as M
from alex.api import RaceKey
from alex.sports import get_sport
from alex.sports.races import RACES


def form(env, race="tri_olympic", code=200, **body):
    return ok(env.post("/api/preview/race", {"race": race, "date": SAT, **body}), code)


def rows_of(f):
    """The rows of an answer as the browser sends them back."""
    return [{k: r[k] for k in ("sport", "metres", "open_water", "workout", "target", "gap", "time")} for r in f["legs"]]


def save(env, f):
    return ok(env.put("/api/calendar/multi", f["body"]))


def set_profile(env, **changes):
    p = ok(env.get("/api/profile"))
    ok(env.put("/api/profile", {**p, **changes}))


def names(env, sport):
    return sorted(w["name"] for w in ok(env.get("/api/workouts")) if w["sport"] == sport)


@pytest.fixture
def css(tri):  # noqa: F811
    """An athlete with a CSS of 1:47, and a half-marathon pace of 5:00."""
    run_ = ok(tri.get("/api/profile"))["run"]
    set_profile(tri, swim={"css": "1:47"}, run={**run_, "paces": {**run_["paces"], "hmp": "5:00"}})
    return tri


# ----------------------------------------------------------------------------- 1. the races
def test_the_seven_races(tri):
    assert [r.key for r in RACES] == list(RaceKey.__args__)
    f = ok(tri.post("/api/preview/race", {}))
    assert {r["key"]: [(x["sport"], x["metres"]) for x in r["legs"]] for r in f["races"]} == {
        "tri_sprint": [("swim", 750), ("bike", 20000), ("run", 5000)],
        "tri_olympic": [("swim", 1500), ("bike", 40000), ("run", 10000)],
        "tri_703": [("swim", 1900), ("bike", 90000), ("run", 21100)],
        "tri_full": [("swim", 3800), ("bike", 180000), ("run", 42200)],
        "du_sprint": [("run", 5000), ("bike", 20000), ("run", 2500)],
        "du_standard": [("run", 10000), ("bike", 40000), ("run", 5000)],
        "aquathlon": [("swim", 1000), ("run", 5000)]}
    assert f["legs"] == [] and f["body"] is None and not f["valid"]
    fr = ok(tri.post("/api/preview/race", {"lang": "fr"}))["races"]
    assert [r["name"] for r in fr][:4] == ["Triathlon sprint", "Triathlon olympique", "70.3 (demi)", "Longue distance"]
    assert not [r for r in f["races"] + fr if "ironman" in r["name"].lower()]


def test_every_starting_zone_is_a_default_zone_of_its_sport():
    for r in RACES:
        assert len(r.gaps) == len(r.legs) - 1
        for sport, zone in r.zones.items():
            assert zone in {z.key for z in get_sport(sport).default_zones()}, (r.key, zone)


@pytest.mark.parametrize("race", [r.key for r in RACES])
@pytest.mark.parametrize("pool", [False, True])
def test_every_race_can_be_saved_as_proposed(tri, race, pool):
    f = form(tri, race)
    if pool:
        f = form(tri, race, legs=[{"sport": r["sport"], "metres": r["metres"],
                                   **({"open_water": False} if r["sport"] == "swim" else {})}
                                  for r in f["legs"]])
    assert f["valid"], [r["issues"] for r in f["legs"]]
    assert [i for r in f["legs"] for i in r["issues"] if i["severity"] == "error"] == []
    made = save(tri, f)
    assert [e["multi"]["leg"] for e in made["legs"]] == list(range(1, len(f["legs"]) + 1))
    assert made["legs"][0]["multi"]["race"] == race and made["legs"][0]["multi"]["name"] == f["name"]
    row = next(e for e in ok(tri.get("/api/calendar?resolved=true")) if e["id"] == made["legs"][0]["id"])
    assert row["multi"]["title"] == f["name"] and row["multi"]["seconds"] == f["seconds"]
    assert row["multi"]["plan_only"] == f["plan_only"]


# ----------------------------------------------------------------------------- 2. the form
def test_the_times_of_the_design(css):
    """Worked out by hand, but the bike's 1:25:42.9 is cut to the second, as every estimate the app sends or shows."""
    f = form(css, start="8:00")
    assert [r["seconds"] for r in f["legs"][:2]] == [28 * 60, 3600 + 25 * 60 + 42]
    assert [r["value"] for r in f["legs"][:2]] == ["1:52 /100 m", "220–235 W"]
    assert [r["gap"] for r in f["legs"]] == ["3:00", "2:00", None]
    rows = rows_of(f)
    rows[2]["target"] = "half"                                                        # 5:00 /km in this profile
    f = form(css, start="8:00", legs=rows)
    assert f["legs"][2]["seconds"] == 50 * 60 and f["legs"][2]["target"] == "half"
    assert f["seconds"] == 2 * 3600 + 48 * 60 + 42 and f["ends"] == "10:49"
    assert form(css, "aquathlon")["legs"][0]["gap"] == "2:00"


@pytest.mark.parametrize("race, swim, bike", [
    ("tri_sprint", "swim_css", "bike_threshold"), ("tri_olympic", "swim_endurance", "bike_sweet_spot"),
    ("tri_703", "swim_endurance", "bike_tempo"), ("tri_full", "swim_easy", "bike_endurance"),
    ("du_sprint", None, "bike_sweet_spot"), ("du_standard", None, "bike_sweet_spot"), ("aquathlon", "swim_endurance", None)])
def test_the_starting_zones(tri, race, swim, bike):
    got = {r["sport"]: r["target"] for r in form(tri, race)["legs"]}
    assert got == {k: v for k, v in (("swim", swim), ("bike", bike)) if v} | {"run": None}


def test_a_leg_says_what_can_be_chosen(tri):
    swim, bike, run = form(tri)["legs"]
    assert (swim["unit"], bike["unit"], run["unit"]) == ("m", "km", "km")
    assert (swim["open_water"], bike["open_water"], run["open_water"]) == (True, None, None)
    assert swim["plan_only"] and not bike["plan_only"]
    assert [w["name"] for w in swim["workouts"]] == ["Race swim", "Lake"] and swim["workouts"][0]["new"]
    assert {"SST", "Endurance"} < {w["name"] for w in bike["workouts"]}
    assert {z["key"]: z["value"] for z in bike["zones"]}["bike_sweet_spot"] == "220–235 W"
    assert (run["target"], run["own_target"], run["value"], run["takes_target"]) == (None, None, "", True)


def test_the_athletes_own_workout(tri):
    """One with several steps keeps its own targets; one of a single step takes the zone chosen."""
    rows = rows_of(form(tri))
    rows[1]["workout"], rows[2]["workout"] = tri.w["bike", "SST"], tri.w["run", "Easy run"]
    rows[1]["target"], rows[2]["target"] = "bike_tempo", None
    bike, run = form(tri, legs=rows)["legs"][1:]
    assert (bike["target"], bike["takes_target"], bike["new"]) == (None, False, False) and "overrides" not in bike["fields"]
    assert run["own_target"] and run["value"] and "overrides" not in run["fields"]


def test_a_time_typed_over_changes_the_total_only(tri):
    f = form(tri)
    rows = rows_of(f)
    rows[1]["time"] = "1:10:00"
    g = form(tri, legs=rows)
    assert g["legs"][1]["seconds"] == 4200 and g["legs"][1]["estimate"] == f["legs"][1]["estimate"]
    assert g["seconds"] == f["seconds"] - f["legs"][1]["estimate"] + 4200
    assert save(tri, g)["legs"][1]["multi"]["time"] == "1:10:00"


def test_the_start_time(tri):
    f = form(tri, "du_sprint", start="8:00")
    assert f["start"] == f["body"]["start"] == "08:00" and f["valid"] and f["ends"]
    assert save(tri, f)["legs"][0]["start"] == "08:00"
    bad = form(tri, "du_sprint", start="soon")
    assert not bad["valid"] and bad["ends"] is None and bad["issues"][0]["code"] == "race.start"


def test_rows_removed_added_and_typed_wrong(tri):
    rows = rows_of(form(tri))
    f = form(tri, legs=[{**rows[1], "gap": "1:00"}, {**rows[2], "gap": None}])
    assert f["valid"] and f["race"] == "tri_olympic" and f["name"] == "Olympic triathlon" and not f["plan_only"]
    one = form(tri, legs=rows[:1])
    assert not one["valid"] and "multisport.count" in str(one["issues"])
    bad = form(tri, legs=[{**rows[0], "gap": "abc"}, {**rows[1], "time": "90 min"}, rows[2]])
    assert not bad["valid"] and "multisport.gap" in str(bad["legs"][0]["issues"])
    assert "multisport.time" in str(bad["legs"][1]["issues"]) and bad["legs"][2]["issues"] == []
    refused(tri.post("/api/preview/race", {"legs": [{"sport": "bike", "metres": 1}, rows[2]]}), "race.distance")
    refused(tri.post("/api/preview/race", {"legs": [{"sport": "strength", "metres": 1000}]}), "multisport.sport")


def test_a_sport_that_is_not_ticked(make_env):
    env = empty_env(make_env, "two")
    env.enable("bike")
    f = ok(env.post("/api/preview/race", {}))
    assert {r["key"]: r["missing"] for r in f["races"]} == {
        **{k: ["swim"] for k in ("tri_sprint", "tri_olympic", "tri_703", "tri_full", "aquathlon")},
        "du_sprint": [], "du_standard": []}
    refused(env.post("/api/preview/race", {"race": "tri_sprint"}), "race.sport_off")
    assert form(env, "du_sprint")["valid"]


def test_a_pool_swim_is_a_line_of_the_races_length(css):
    rows = rows_of(form(css))
    f = form(css, legs=[{**rows[0], "open_water": False}, *rows[1:]])
    swim = f["legs"][0]
    assert swim["seconds"] == 28 * 60 and not swim["plan_only"] and not f["plan_only"] and not f["can_send_rest"]
    save(css, f)
    f = form(css, "tri_sprint", legs=[{"sport": "swim", "metres": 750, "open_water": False}, *rows[1:]])
    swim = f["legs"][0]
    assert not swim["new"] and list(swim["fields"]["overrides"].values()) == [{"length": 750, "target": "swim_css"}]
    assert swim["seconds"] == 803                                                       # 7.5 × 1:47
    assert f["adds"] == []


def test_a_pool_in_yards_swims_whole_lengths(css):
    set_profile(css, swim={"css": "1:47", "pool": {"length": 25, "unit": "yd"}})
    f = form(css, "aquathlon", legs=[{"sport": "swim", "metres": 1500, "open_water": False}, {"sport": "run", "metres": 5000}])
    assert f["valid"] and f["body"]["workouts"][0]["blocks"][0]["length"] == 1650


def test_open_water_and_sending_the_rest(tri):
    f = form(tri)
    assert (f["plan_only"], f["can_send_rest"], f["send_rest"]) == (True, True, False)
    f = form(tri, send_rest=True)
    assert (f["plan_only"], f["send_rest"]) == (False, True) and f["body"]["send_rest"] is True
    du = form(tri, "du_sprint", send_rest=True)
    assert (du["plan_only"], du["can_send_rest"], du["send_rest"]) == (False, False, False) and "send_rest" not in du["body"]


# ----------------------------------------------------------------------------- 3. saved
def test_one_change_adds_each_race_workout_once(tri):
    f = form(tri, "du_standard", name="Lac-Brome", start="08:00")
    assert [a["name"] for a in f["adds"]] == ["Race run", "Race bike"]
    assert f["legs"][0]["workout"] == f["legs"][2]["workout"] and len(f["body"]["workouts"]) == 2
    made = undone(tri, lambda: save(tri, f))
    assert [(e["sport"], e.get("km")) for e in made["legs"]] == [("run", 10), ("bike", 40), ("run", 5)]
    assert made["legs"][0]["start"] == "08:00" and made["legs"][0]["multi"]["name"] == "Lac-Brome"
    assert names(tri, "run").count("Race run") == names(tri, "bike").count("Race bike") == 1
    again = form(tri, "tri_sprint", date="2026-11-08")
    assert [a["name"] for a in again["adds"]] == ["Race swim"] and [r["new"] for r in again["legs"]] == [True, False, False]
    save(tri, again)
    assert form(tri, "tri_full")["adds"] == [] and names(tri, "swim").count("Race swim") == 1
    assert form(tri, "tri_full", lang="fr")["adds"] == []                            # the other language finds them


def test_the_form_remembers_the_workout_picked(tri):
    rows = rows_of(form(tri))
    rows[2]["workout"] = tri.w["run", "Race"]
    save(tri, form(tri, legs=rows))
    assert form(tri, "tri_sprint", date="2026-11-08")["legs"][2]["workout"] == tri.w["run", "Race"]


def test_a_workout_that_no_longer_fits_gives_the_usual_one(tri):
    rows = rows_of(form(tri))
    f = form(tri, legs=[{**rows[0], "open_water": False}, *rows[1:]])
    assert f["legs"][0]["workout"] != rows[0]["workout"] and f["adds"][0]["name"] == "Race swim (pool)"


def test_what_is_sent_has_the_zones_chosen(tri):
    save(tri, form(tri, "du_sprint"))
    days = [ok(tri.post("/api/preview/workout", {k: e.get(k) for k in ("workout", "km", "overrides", "date")}))
            for e in sorted(tri.calendar(**{"from": SAT, "to": SAT}), key=lambda e: e["multi"]["leg"])]
    steps = [d["garmin_payload"]["workoutSegments"][0]["workoutSteps"] for d in days]
    assert [len(s) for s in steps] == [1, 1, 1]
    assert (steps[1][0]["targetValueOne"], steps[1][0]["targetValueTwo"]) == (220, 235)
    assert steps[0][0]["targetType"]["workoutTargetTypeKey"] == "no.target"
    assert steps[2][0]["endConditionValue"] == 2500


# ----------------------------------------------------------------------------- 4. nothing in the profile
def shown(env, *ids):
    """The names the calendar shows, in the order of ``ids``."""
    rows = {e["id"]: e["name"] for e in ok(env.get("/api/calendar?resolved=true"))}
    return [rows[i].removeprefix("ALEX · ") for i in ids]


def race_ids(env, race="tri_olympic", **body):
    f = form(env, race, **body)
    if body.get("legs") is None:
        f = form(env, race, **body, legs=[{**r, **({"open_water": False, "workout": None} if r["sport"] == "swim" else {})}
                                          for r in rows_of(f)])
    return [e["id"] for e in save(env, f)["legs"]]


def test_a_race_leg_with_only_its_zone_isnt_edited(tri):
    """The race workouts have no target: the zone of the day fills it in. Any other change is one."""
    ids = race_ids(tri)
    assert [bool(get(tri, i).get("overrides")) for i in ids] == [True, True, False]
    assert not [n for n in shown(tri, *ids) if "edited" in n] and shown(tri, *ids)[1].startswith("Race bike")
    bike = get(tri, ids[1])
    plain = shown(tri, ids[1])
    body = {k: bike[k] for k in ("workout", "km", "date", "overrides")}
    assert [ok(tri.post("/api/preview/workout", {**body, **x}))["edited"] for x in ({"leg": True}, {})] == [False, True]
    (block,) = bike["overrides"]
    for change in ({"overrides": {block: {**bike["overrides"][block], "note": "Aero"}}},
                   {"overrides": {block: {"note": "Aero"}}},
                   {"added": [{"after": block, "block": {"id": "b9", "kind": "step", "type": "Cool-down", "ends": "Time",
                                                         "time": "10:00"}}]}):
        ok(tri.put(f"/api/calendar/{ids[1]}", {**bike, **change}))
        assert "(edited)" in shown(tri, ids[1])[0], change
    ok(tri.put(f"/api/calendar/{ids[1]}", bike))
    assert shown(tri, ids[1]) == plain


def test_a_zone_over_the_workouts_own_is_a_change(tri):
    ids = race_ids(tri)
    bike = get(tri, ids[1])
    w = ok(tri.get(f"/api/workouts/{bike['workout']}"))
    ok(tri.put(f"/api/workouts/{w['id']}", {**{k: v for k, v in w.items() if k in M.Workout.__dataclass_fields__},
                                            "blocks": [{**w["blocks"][0], "target": "bike_tempo"}]}))
    assert "(edited)" in shown(tri, ids[1])[0]


def test_separated_the_ordinary_rule_applies(tri):
    ids = race_ids(tri)
    was = shown(tri, *ids)
    ok(tri.delete(f"/api/calendar/multi/{get(tri, ids[0])['multi']['id']}"))
    now = shown(tri, *ids)
    assert ["(edited)" in n for n in now] == [True, True, False] and now[2] == was[2]
    assert ok(tri.post("/api/undo")) and shown(tri, *ids) == was


def test_no_css_and_no_ftp(tri):
    set_profile(tri, swim={"css": None}, bike={"ftp": None})
    f = form(tri)
    swim, bike, _ = f["legs"]
    assert f["valid"] and swim["seconds"] == 30 * 60                                   # 2:00 /100 m
    assert (bike["target"], bike["seconds"]) == ("bike_sweet_spot", 5142)
    assert bike["value"].endswith(" bpm")                                              # its heart rate instead
    set_profile(tri, hr={"max": None, "rest": None, "lthr": None})
    f = form(tri)
    assert f["valid"] and f["legs"][1]["value"] == "" and f["legs"][1]["target"] == "bike_sweet_spot"
    save(tri, f)


def test_a_zone_that_was_deleted_leaves_the_workouts_own_target(tri):
    ok(tri.delete("/api/zones/bike_sprint"))
    data = tri.ws()
    assert "bike_sprint" not in {z["key"] for z in data["zones"]}
    f = form(tri, legs=[{"sport": "bike", "metres": 40000, "target": "bike_sprint"}, {"sport": "run", "metres": 5000}])
    assert f["valid"] and f["legs"][0]["target"] is None


# ----------------------------------------------------------------------------- 5. in a plan
def a_plan(env, **kw):
    return ok(env.post("/api/plans", {"id": "", "name": "Tri", "sport": "run", "weeks": 4, "days": [
        {"week": 2, "weekday": "Sat", "workout": env.run, "km": 8}], **kw}), 201)


def add_race(env, plan, code=200, **where):
    f = ok(env.post("/api/preview/race", {"race": "tri_olympic"}))
    assert f["date"] is None and "date" not in f["body"]
    return ok(env.post(f"/api/plans/{plan['id']}/race-day", {"week": 4, "weekday": "Sun", "mark": "final", **f["body"], **where}),
              code)


def test_the_final_race_of_a_plan(tri):
    p = add_race(tri, a_plan(tri))
    days = [d for d in p["days"] if d.get("multi")]
    assert p["anchor"] == "race" and [d.get("race") for d in days] == ["final", None, None]
    assert [d["multi"]["leg"] for d in days] == [1, 2, 3] and days[0]["multi"]["race"] == "tri_olympic"
    assert {(d["week"], d["weekday"]) for d in days} == {(4, "Sun")}
    assert [d.get("sport") for d in days] == ["swim", "bike", None]
    refused(tri.post(f"/api/plans/{p['id']}/race-day", {**{"week": 1, "weekday": "Sun", "mark": "final"}, **{
        "legs": [{"fields": {"workout": tri.run, "km": 5}}, {"fields": {"workout": tri.ride, "km": 20}}]}}), "race.has_final")
    for shift in (-3, 3):
        got = ok(tri.post(f"/api/plans/{p['id']}/preview-apply", {"anchor_date": "2026-12-20", "anchor": "race",
                                                                    "day_shift": shift}))
        legs = [r for r in got["entries"] if r["entry"]["date"] == "2026-12-20"]
        assert len(legs) == 3 and all(r["fixed"] for r in legs), shift
    ok(tri.post(f"/api/plans/{p['id']}/apply", {"anchor_date": "2026-12-20", "anchor": "race"}))
    assert [s for s, _ in legs_on(tri, "2026-12-20")] == ["swim", "bike", "run"]


@pytest.mark.parametrize("race", ["tri_olympic", "du_sprint"])
def test_the_run_predictor_waits_for_a_race_of_its_own(tri, race):
    """Neither a bike race nor a leg of a multisport race is "your next race", nor the goal's distance."""
    def apply(plan, day):
        ok(tri.post(f"/api/plans/{plan['id']}/apply", {"anchor_date": day, "anchor": "race"}))

    def predict():
        return ok(tri.post("/api/fitness/predict", {"sport": "run", "goal": {"time": "1:05:00", "distance_km": 3}}))["next_race"]
    f = ok(tri.post("/api/preview/race", {"race": race}))
    p = a_plan(tri)
    ok(tri.post(f"/api/plans/{p['id']}/race-day", {"week": 4, "weekday": "Sun", "mark": "final", **f["body"]}))
    apply(p, "2026-11-29")
    ride = ok(tri.post("/api/plans", {"id": "", "name": "Gran fondo", "sport": "bike", "weeks": 1, "anchor": "race", "days": [
        {"week": 1, "weekday": "Sun", "workout": tri.ride, "km": 40, "race": "final"}]}), 201)
    apply(ride, "2026-11-22")
    assert predict() is None
    tri_run = ok(tri.post("/api/plans", {"id": "", "name": "10K", "sport": "run", "weeks": 1, "anchor": "race", "days": [
        {"week": 1, "weekday": "Sun", "workout": tri.run, "km": 10, "race": "final"}]}), 201)
    apply(tri_run, "2026-12-20")
    assert (predict()["date"], predict()["distance_key"]) == ("2026-12-20", "10k")
    assert ok(tri.post("/api/fitness/predict", {"sport": "run", "goal": {"time": "50:00"}}))["goal"]["distance_key"] == "10k"


def test_a_race_day_in_a_plan_is_one_change(tri):
    p = a_plan(tri)
    out = undone(tri, lambda: add_race(tri, p, mark="tune_up", week=3))
    assert out["anchor"] == "start" and [d["race"] for d in out["days"] if d.get("race")] == ["tune_up"]
    assert "Race swim" in names(tri, "swim")
    body = {"legs": [{"fields": {"workout": tri.run, "km": 5}}, {"fields": {"workout": tri.ride, "km": 20}}], "weekday": "Mon"}
    refused(tri.post(f"/api/plans/{p['id']}/race-day", {**body, "week": 9}), "race.week")
    refused(tri.post(f"/api/plans/{p['id']}/race-day", {**body, "legs": body["legs"][:1], "week": 1}), "multisport.count")


def test_its_legs_arent_edited_in_the_plan_nor_once_applied(tri):
    p = a_plan(tri)
    out = add_race(tri, p, mark="tune_up", week=3)
    days = [d["id"] for d in out["days"] if d.get("multi")]
    named = [r["name"] for r in ok(tri.get(f"/api/plans/{p['id']}/resolved")) if r["day"] in days]
    assert len(named) == 3 and any(d.get("overrides") for d in out["days"]) and not [n for n in named if "edited" in n]
