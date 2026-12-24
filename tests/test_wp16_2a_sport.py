"""WP16 wave 2a: GET /api/sports/{sport} (the vocabulary the screens load instead of hard-coding it) and the pace
estimate going through the sport module."""
import pytest

pytest.importorskip("fastapi")
pytest.importorskip("httpx")

from alex.sports import get_sport  # noqa: E402
import fake_sport  # noqa: E402


def test_sport_info_mirrors_the_module(make_env):
    env = make_env(imported=False, name="sp", folder=None)
    r = env.get("/api/sports/run")
    assert r.status_code == 200
    body, sp = r.json(), get_sport("run")
    assert body["sport"] == "run"
    assert body["step_types"] == list(sp.step_types()) and "Cool-down" in body["step_types"]
    assert body["end_kinds"] == ["Distance", "Time", "Lap button", "Fill"]
    assert body["set_kinds"] == list(sp.set_kinds()) and body["speed_kinds"] == list(sp.speed_kinds())
    assert body["units"] == list(sp.units())
    assert body["recovery_params"] == {"% of rep": "recovery_pct", "Time": "recovery_time", "Distance": "recovery_km",
                                       "Lap button": "recovery_lap_km"}
    assert body["closing_step_type"] == "Cool-down"


def test_unknown_sport_is_404(make_env):
    env = make_env(imported=False, name="sp2", folder=None)
    r = env.get("/api/sports/rowing")
    assert r.status_code == 404 and r.json()["issues"]


def test_estimate_uses_the_sport_module(make_env):
    env = make_env()
    r = env.post("/api/profile/estimate", json={"race_results": [{"distance_km": 10, "time": "48:00"}]})
    assert r.status_code == 200, r.text
    assert r.json()["formula"] == get_sport("run").estimate_formula()
    r = env.post("/api/profile/estimate", json={"race_results": [{"distance_km": 10, "time": "48:00"}], "sport": "rowing"})
    assert r.status_code == 404


# ----------------------------------------------------------------------------- pre-gate data pack (Nov 2, 2026): a sport without a required distance (D-W93)
def entry_body(date, workout="wo_ga", km=8, **kw):
    return {"id": "", "date": date, "sport": "run", "workout": workout, "km": km, "overrides": {}, "removed": [],
            "added": [], "local_blocks": None, "strength": None, "note": None, "halfway": None, "week": None,
            "phase": None, "from_plan": None, "garmin": None, "frozen": False, "custom_steps": None, "actual": None, **kw}


def plan_body(name, days, **kw):
    return {"id": "", "name": name, "sport": "", "weeks": 1, "anchor": "start", "week_labels": [], "days": days, **kw}


def test_a_sport_without_required_distance_is_unaffected(env, monkeypatch):
    """A sport without Fill in the workout needs no size: a session or plan day without km stays valid."""
    fake_sport.install(monkeypatch)
    env.enable("fake")
    wo = {"id": "wo_str", "name": "Strength", "sport": "fake", "type": "fake_day", "name_pattern": "Strength{extras}",
          "blocks": [{"id": "b1", "kind": "drill", "reps": 10}]}
    assert env.post("/api/workouts", wo).status_code == 201
    day = env.free_dates("2028-07-03")[0]
    assert env.post("/api/calendar", entry_body(day, workout="wo_str", km=None, sport="fake")).status_code == 201
    r = env.post("/api/plans", plan_body("Gym", [{"week": 1, "weekday": "Mon", "sport": "fake", "workout": "wo_str"},
                                                 {"week": 1, "weekday": "Tue", "workout": "wo_ga", "km": 8}], sport="run"))
    assert r.status_code == 201, r.text
    assert get_sport("run").mandatory_session_fields() == ("km",)
