"""WP6b (D-W167): pace methods side by side. The Daniels-Gilbert formulas against the published VDOT table, the
columns for a 10K in 48:00, the endpoints, Garmin's estimates read from the fake account (no login, no network), and
`profile.sources` in the workspace."""
import sys

import pytest

import fakes

FakeGarmin = fakes.install()

from alex import garmin_sync as GS  # noqa: E402
from alex.sports import run_paces as R  # noqa: E402
from alex.sports.run import RunSport  # noqa: E402
from alex.util import parse_mmss  # noqa: E402
from test_wp12_sync import garmin  # noqa: E402,F401  (fake account, saved tokens, no pause)

RACE_10K = {"distance_km": 10, "time": "48:00", "date": "2026-10-01"}
GARMIN_RAW = {
    "lt": {"speed_and_heart_rate": {"calendarDate": "2026-10-28T00:00:00.0", "speed": 0.38167, "heartRate": 171},
           "power": {}},
    "predictions": {"calendarDate": "2026-11-03", "time5K": 1230, "time10K": 2560, "timeHalfMarathon": 5700,
                    "timeMarathon": 12000},
    "max_metrics": [{"generic": {"calendarDate": "2026-11-02", "vo2MaxPreciseValue": 53.2, "vo2MaxValue": 53}}],
}
PACES = {"easy", "mp", "hmp", "lt", "10k", "5k", "3k", "vo2", "mile"}          # D-W170


# ----------------------------------------------------------------------------- formulas
@pytest.mark.parametrize("km, table", [(5, 19 * 60 + 57), (10, 41 * 60 + 21), (21.0975, 91 * 60 + 35),
                                       (42.195, 190 * 60 + 49)])
def test_vdot_50_race_equivalents_match_the_published_table(km, table):
    assert abs(R.equivalent_seconds(50, km) - table) <= 12


def test_vdot_50_training_paces_match_the_published_table():
    assert R.pace_at(50, R.T_PCT) == pytest.approx(255, abs=2)            # T 4:15 /km
    assert R.pace_at(50, R.I_PCT) == pytest.approx(235, abs=2)            # I 3:55 /km
    assert R.vdot(5, R.equivalent_seconds(50, 5)) == pytest.approx(50, abs=0.01)


def test_a_10k_in_48_00_gives_plausible_values_in_every_race_column():
    cols = {c["key"]: c for c in RunSport().pace_methods([RACE_10K], None)}
    assert list(cols) == list(R.METHOD_ORDER)
    for key in ("riegel", "daniels_race"):
        v = {k: parse_mmss(x["value"]) for k, x in cols[key]["values"].items()}
        assert set(v) == PACES
        assert v["easy"] > v["mp"] > v["hmp"] > v["10k"] > v["5k"] > v["3k"] > v["mile"]   # race paces, slowest first
        assert v["mp"] > v["lt"] > v["5k"] and v["5k"] > v["vo2"] >= v["mile"]               # lt, vo2 in their bounds
        assert 4 * 60 + 40 <= v["lt"] <= 5 * 60 and 4 * 60 + 25 <= v["5k"] <= 4 * 60 + 45
        assert abs(v["10k"] - 288) <= 1                                                     # the race itself
        assert cols[key]["date"] == "2026-10-01" and cols[key]["missing"] is None
    old = RunSport().estimate_profile([RACE_10K])                                   # WP6's estimate is the Riegel column
    assert {k: x["value"] for k, x in cols["riegel"]["values"].items()} == old
    assert "VDOT 42.0" in cols["daniels_race"]["based_on"]
    assert cols["garmin"]["missing"] and cols["daniels_vo2max"]["missing"]            # not read yet


def test_without_a_race_the_race_columns_say_why():
    cols = {c["key"]: c for c in RunSport().pace_methods([], None)}
    assert cols["riegel"]["missing"] and cols["riegel"]["values"] == {}
    assert cols["daniels_race"]["missing"] and cols["daniels_race"]["values"] == {}


def test_garmin_column_and_vo2max_column():
    est = {"lt_sec_per_km": 262.0, "lt_hr": 171, "lt_date": "2026-10-28",
           "predictions": {"5k": 1230, "10k": 2560, "hm": 5700, "m": 12000}, "predictions_date": "2026-11-03",
           "vo2max": 53.0, "vo2max_date": "2026-11-02"}
    cols = {c["key"]: c for c in RunSport().pace_methods([RACE_10K], est)}
    g = cols["garmin"]
    assert g["values"]["lt"]["value"] == "4:22" and g["hr"] == {"lthr": 171}
    assert g["values"]["5k"]["value"] == "4:06" and g["values"]["mp"]["value"] == "4:44"
    assert g["values"]["10k"]["value"] == "4:16" and "derived" in g["values"]["3k"]["note"]
    assert g["values"]["mile"]["value"] < g["values"]["3k"]["value"] == g["values"]["vo2"]["value"]
    assert "easy" not in g["values"] and "derived" in g["values"]["vo2"]["note"]
    assert g["date"] == "2026-10-28"
    d = cols["daniels_vo2max"]
    assert d["date"] == "2026-11-02" and set(d["values"]) == PACES


@pytest.mark.parametrize("raw, expected", [(0.38167, 262.0), (3.8167, 262.0), (None, None), (0, None)])
def test_lt_speed_units(raw, expected):
    got = GS.lt_speed_to_sec_per_km(raw)
    if expected is None:
        assert got is None
    else:
        assert got == pytest.approx(expected, abs=0.1)


# ----------------------------------------------------------------------------- Garmin read (fake account)
def test_read_estimates_from_the_fake_account(env):
    FakeGarmin.ESTIMATES = GARMIN_RAW
    r = env.get("/api/garmin/estimates")
    assert r.status_code == 200, r.text
    e = r.json()
    assert e["lt_sec_per_km"] == pytest.approx(262.0, abs=0.1) and e["lt_speed_raw"] == 0.38167
    assert e["lt_hr"] == 171 and e["lt_date"] == "2026-10-28"
    assert e["predictions"] == {"5k": 1230, "10k": 2560, "hm": 5700, "m": 12000}
    assert e["predictions_date"] == "2026-11-03"
    assert e["vo2max"] == 53.2 and e["vo2max_date"] == "2026-11-02" and e["notes"] == []
    assert FakeGarmin.W == {} and FakeGarmin.C == {}                                   # nothing written


def test_vo2max_falls_back_to_the_training_status(env):
    FakeGarmin.ESTIMATES = {**GARMIN_RAW, "max_metrics": [],
                            "training_status": {"mostRecentVO2Max": {"generic": {"calendarDate": "2026-10-30",
                                                                                 "vo2MaxPreciseValue": 52.1}}}}
    e = env.get("/api/garmin/estimates").json()
    assert e["vo2max"] == 52.1 and e["vo2max_date"] == "2026-10-30"


def test_a_part_garmin_refuses_is_named_and_the_rest_is_kept(env, monkeypatch):
    FakeGarmin.ESTIMATES = GARMIN_RAW

    def boom(self):
        raise RuntimeError("500 Server Error")
    monkeypatch.setattr(FakeGarmin, "get_race_predictions", boom)
    e = env.get("/api/garmin/estimates").json()
    assert e["predictions"] == {} and e["lt_hr"] == 171
    assert any("race predictions" in n for n in e["notes"])


def test_a_429_stops_the_read(env, monkeypatch):
    def limited(self, latest=True):
        raise sys.modules["garminconnect"].GarminConnectTooManyRequestsError("429")
    monkeypatch.setattr(FakeGarmin, "get_lactate_threshold", limited)
    r = env.get("/api/garmin/estimates")
    assert r.status_code == 429 and r.json()["detail"]["garmin"] == "rate_limited"


def test_no_saved_login_is_401(env, garmin):  # noqa: F811
    (garmin.tokens / GS.TOKEN_FILE).unlink()
    GS.reset()
    assert env.get("/api/garmin/estimates").status_code == 401


# ----------------------------------------------------------------------------- endpoint and profile.sources
def test_pace_methods_endpoint_uses_the_profile_races_by_default(env):
    prof = env.get("/api/profile").json()
    prof["run"]["race_results"] = [RACE_10K]
    assert env.put("/api/profile", prof).status_code == 200
    out = env.post("/api/profile/pace-methods", {}).json()
    assert [m["key"] for m in out["methods"]] == list(R.METHOD_ORDER)
    riegel = next(m for m in out["methods"] if m["key"] == "riegel")
    assert riegel["based_on"].startswith("10 km in 48:00")
    with_garmin = env.post("/api/profile/pace-methods", {"garmin": {"read_on": "2026-11-04", "lt_sec_per_km": 262.0,
                                                                     "lt_hr": 171, "vo2max": 53}}).json()
    g = next(m for m in with_garmin["methods"] if m["key"] == "garmin")
    assert g["values"]["lt"]["value"] == "4:22" and g["hr"] == {"lthr": 171}


def test_profile_sources_round_trip_and_are_checked(env):
    prof = env.get("/api/profile").json()
    prof["sources"] = {"run.paces.lt": {"method": "garmin", "date": "2026-10-28"}}
    r = env.put("/api/profile", prof)
    assert r.status_code == 200, r.text
    assert env.get("/api/profile").json()["sources"] == prof["sources"]
    prof["sources"] = {"run.paces.lt": {"method": "", "date": None}}
    assert env.put("/api/profile", prof).status_code == 422
    prof.pop("sources")
    assert env.put("/api/profile", prof).status_code == 200
    assert env.get("/api/profile").json().get("sources") is None                       # left out of the file


# ----------------------------------------------------------------------------- D-W170: 10k, 3k, mile and the order check
def test_daniels_vdot_50_gives_the_published_10k_and_mile():
    v = {k: parse_mmss(x["value"]) for k, x in R.daniels_values(50).items()}
    assert abs(v["10k"] * 10 - (41 * 60 + 21)) <= 12                                   # table: 10K 41:21
    assert abs(v["mile"] * R.KM["mile"] - (5 * 60 + 52)) <= 6                           # table: mile 5:52 (approx.)


def _warnings(paces):
    from alex.model import Profile, ProfileHr, ProfileRun
    p = Profile(hr=ProfileHr(max=190, rest=50), run=ProfileRun(paces=paces))
    return [(i.where.field, i.message) for i in RunSport().validate_profile(p) if i.severity == "warning"]


def test_threshold_may_sit_either_side_of_10k_pace():
    base = {"easy": "5:45", "mp": "4:50", "hmp": "4:35", "10k": "4:20", "5k": "4:08", "3k": "3:58", "mile": "3:45",
            "vo2": "4:00"}
    assert _warnings({**base, "lt": "4:28"}) == []                                       # slower than 10k pace
    assert _warnings({**base, "lt": "4:15"}) == []                                       # faster than 10k pace
    assert [f for f, _ in _warnings({**base, "lt": "4:55"})] == ["run.paces.lt"]          # slower than MP
    assert [f for f, _ in _warnings({**base, "lt": "4:05"})] == ["run.paces.lt"]          # faster than 5k
    assert [f for f, _ in _warnings({**base, "vo2": "3:40"})] == ["run.paces.vo2"]        # faster than mile
    assert [f for f, _ in _warnings({**base, "3k": "4:10"})] == ["run.paces.3k"]          # race paces stay in order
    assert _warnings({"easy": "5:45", "lt": "4:28"}) == []                                # missing paces: no check
