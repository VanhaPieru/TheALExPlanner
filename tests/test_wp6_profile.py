"""WP6: the pace estimate (Riegel, documented formula) and the profile / zone / settings accept cases through the
existing endpoints: a VO2 pace edit shows in the impact, a zone in use can't be deleted."""
import pytest

pytest.importorskip("fastapi")
pytest.importorskip("httpx")


def sec(text):
    parts = [int(x) for x in text.split(":")]
    return parts[0] * 60 + parts[1]


def test_estimate_from_a_10k_in_48_minutes_is_plausible(env):
    r = env.post("/api/profile/estimate", {"race_results": [{"distance_km": 10, "time": "48:00"}]})
    assert r.status_code == 200, r.text
    out = r.json()
    s = {k: sec(v) for k, v in out["suggestions"].items()}
    assert set(s) == {"easy", "mp", "hmp", "lt", "10k", "5k", "3k", "vo2", "mile"}          # D-W170
    assert s["mile"] < s["vo2"] < s["5k"] < s["10k"] < s["lt"] < s["hmp"] < s["mp"] < s["easy"]
    assert s["10k"] == 288 and s["vo2"] == s["3k"]
    assert 270 <= s["5k"] <= 280 and 285 <= s["lt"] <= 292 and 305 <= s["mp"] <= 320
    assert out["based_on"]["time"] == "48:00" and "1.06" in out["formula"]


def test_estimate_takes_the_most_recent_race_and_h_mm_ss(env):
    races = [{"distance_km": 5, "time": "30:00", "date": "2026-01-01"},
             {"distance_km": 21.0975, "time": "1:45:00", "date": "2026-09-01"}]
    out = env.post("/api/profile/estimate", {"race_results": races}).json()
    assert out["based_on"]["distance_km"] == 21.0975
    assert sec(out["suggestions"]["hmp"]) == pytest.approx(298, abs=1)


def test_a_race_nobody_can_have_run_is_left_out(env):
    """A marathon typed 3:45 is 3 min 45 s: the race before it is used; alone, there is no race to use."""
    typo = {"distance_km": 42.195, "time": "3:45", "date": "2026-09-20"}
    out = env.post("/api/profile/estimate", {"race_results": [{"distance_km": 10, "time": "48:00", "date": "2026-05-01"}, typo]}).json()
    assert out["based_on"]["time"] == "48:00" and sec(out["suggestions"]["mp"]) > 300
    r = env.post("/api/profile/estimate", {"race_results": [typo]})
    assert r.status_code == 422 and r.json()["code"] == "profile.estimate_needs_race"
    methods = env.post("/api/profile/pace-methods", {"race_results": [typo]}).json()["methods"]
    assert not [m for m in methods if m["key"] in ("riegel", "daniels_race") and m["values"]]
    slow = env.post("/api/profile/estimate", {"race_results": [{"distance_km": 42.195, "time": "8:10:00"}]})
    assert slow.status_code == 200                                      # slow (11:37/km), but real


def test_estimate_without_a_readable_race_is_a_field_error(env):
    r = env.post("/api/profile/estimate", {"race_results": [{"distance_km": 10, "time": "soon"}]})
    assert r.status_code == 422 and r.json()["issues"][0]["where"]["field"]


def test_vo2_pace_change_is_listed_in_the_impact(env):
    p = env.get("/api/profile").json()
    p["run"]["paces"]["vo2"] = "3:30"
    r = env.post("/api/impact", {"kind": "profile", "after": p})
    assert r.status_code == 200 and "future_days" in r.json()


def test_zone_preview_resolves_a_draft_without_saving_it(env):
    before = len(env.get("/api/zones").json())
    r = env.post("/api/zones/preview", {"key": "", "name": "Draft", "sport": "run", "hr": {"basis": "max", "low_pct": 60, "high_pct": 70}})
    assert r.status_code == 200, r.text
    row = r.json()
    assert row["hr"]["kind"] == "HR" and row["hr"]["low"] < row["hr"]["high"]
    assert len(env.get("/api/zones").json()) == before


def test_open_folder_shows_the_data_folder_and_nothing_else(env, monkeypatch):
    import alex.api as api
    seen = []
    monkeypatch.setattr(api, "_reveal", lambda folder: seen.append(str(folder)))
    r = env.post("/api/setup/open-folder", {})
    assert r.status_code == 200 and len(seen) == 1 and seen[0] == r.json()["data_folder"]
