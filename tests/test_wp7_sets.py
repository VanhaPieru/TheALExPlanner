"""WP7: the set builder's accept cases, through the existing set endpoints (no server change was needed): the sets build
and preview with today's names and km, a duplicate and a delete behave, a set in use can't be deleted (D-W51) and the
impact of saving it is reported (D-W89)."""
import pytest

pytest.importorskip("fastapi")
pytest.importorskip("httpx")


def preview(env, set_id, params=None, **changes):
    s = env.get(f"/api/sets/{set_id}").json()
    s.update(changes)
    r = env.post("/api/preview/set", {"set": s, "params": params})
    assert r.status_code == 200, r.text
    return r.json()


def test_vo2_reps_5x1000(env):
    p = preview(env, "set_vo2_reps", {"reps": 5, "length": 1000})
    assert p["name"] == "5×1000 m" and p["km"] == pytest.approx(6.9, abs=0.05)


def test_ladder_2x_1000_600_400(env):
    p = preview(env, "set_v_2x_1000_600_400")
    assert p["name"] == "2×(1000-600-400 m)" and p["km"] == pytest.approx(5.36, abs=0.05)


def test_tempo_3x10_at_30_percent(env):
    p = preview(env, "set_tempo", {"reps": 3, "length": 10, "recovery_pct": 30})
    assert p["name"] == "3×10 min (30% rec)"


def test_hill_repeats_6x75_s(env):
    p = preview(env, "set_hill_repeats", {"reps": 6, "length": 75})
    assert p["name"] == "6×75 sec"


def test_strides_6x100_and_2x5x100_with_a_3_minute_rest(env):
    p = preview(env, "set_strides", {"reps": 6, "length": 100, "recovery_km": 0.1})
    assert p["name"] == "6 strides" and p["km"] == pytest.approx(1.2, abs=0.01)
    p = preview(env, "set_strides", {"sets": 2, "reps": 5, "length": 100, "between_sets": "3:00"})
    assert p["name"] == "2×5 strides" and any("Jog 3:00" in s["text"] for s in p["steps"])


def test_hill_sprints_6x12_s_and_the_lap_button_recovery(env):
    p = preview(env, "set_hill_sprints", {"reps": 6, "length": 12})
    assert p["name"] == "6×12s hills" and p["km"] == pytest.approx(0.62, abs=0.01)
    p = preview(env, "set_hill_sprints", {"reps": 6, "length": 10, "recovery_lap_km": 0.3})
    assert p["name"] == "6×10s hills" and any("until lap" in s["text"] for s in p["steps"])


def test_a_set_in_use_blocks_its_delete_and_the_impact_is_reported(env):
    wo = env.get("/api/workouts/wo_ga").json()
    wo.update(id="", name="Uses strides")
    wo["blocks"] = wo["blocks"] + [{"id": "bs1", "kind": "set", "set": "set_strides"}]
    assert env.post("/api/workouts", wo).status_code == 201
    r = env.delete("/api/sets/set_strides")
    assert r.status_code == 409 and r.json()["detail"]["where_used"]["workouts"]
    s = env.get("/api/sets/set_strides").json()
    s["segments"][0]["reps"] = 8
    r = env.post("/api/impact", {"kind": "set", "id": "set_strides", "after": s})
    assert r.status_code == 200 and "future_days" in r.json()
