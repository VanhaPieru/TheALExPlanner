"""WP17 M7 D2: the max heart-rate log for the bike (docs/planned-vs-done.md#max-hr-log; ``alex/hr_readings.py``,
``alex/sports/bike_fitness.py``, ``alex/fitness.py``). The athlete, the made-up runs and the cache are those of
tests/test_tools_fitness_api.py, with made-up rides added; the fake Garmin is never called.

1 a ride's checks; 2 the log: rides only, its headline and offer; 3 Use as bike max HR; 4 an AI; 5 the refusals."""
import json
import re

import pytest

pytest.importorskip("fastapi")
pytest.importorskip("httpx")

import fakes  # noqa: E402
from test_tools_fitness import series  # noqa: E402
from test_tools_fitness_api import (ALL_RUNS, RIDE, ae, by_id, entry, err, ok, put_cache, system, undo, write,  # noqa: E402,F401
                                    ws)

from alex.sports import bike_fitness as B  # noqa: E402
from alex.sports import get_sport, run_fitness  # noqa: E402
from alex.store import Patch  # noqa: E402

FakeGarmin = fakes.FakeGarmin
HILL, SPIKE, SHORT, THIN, LONG = 7001, 7002, 7003, 7004, 7005
RUN_IDS = {r[0] for r in ALL_RUNS} - {RIDE}
URL = "/api/fitness/max-hr?sport=bike"


def effort(top, n=1500):
    """A ride at 130 whose heart rate climbs to ``top`` one beat every 5 s, and stays there."""
    return series(n, speed=8.0, hr=lambda i: min(top, 130 + max(0, i - (n - 700)) // 5), cadence=85)


def rides(best=184):
    return [
        (HILL, "2026-12-14", "cycling", effort(best), {}, {}),
        (SPIKE, "2026-12-10", "virtual_ride", series(1200, speed=8.0, hr=lambda i: 206 if 600 <= i < 620 else 140), {}, {}),
        (THIN, "2026-12-08", "cycling", None, {}, {"max_hr": 188, "avg_hr": 150}),
        (LONG, "2026-12-06", "cycling", series(1200, speed=8.0, hr=lambda i: 120 + i % 9), {}, {}),
    ]


def athlete(ae, best=184, shared=190, own=None, sports=("run", "bike")):
    """Both sports, the rides above beside the runs, a shared max and, when given, the bike's own."""
    put_cache(ae.folder_a, [r for r in ALL_RUNS if r[0] != RIDE] + rides(best))
    p = ok(ae.get("/api/profile"))
    p = {**p, "sports": list(sports), "hr": {**p["hr"], "max": shared}, "bike": {"hr": {"max": own}} if own else {}}
    ok(write(ae, "put", "/api/profile", p))
    FakeGarmin.CALLS.clear()


def reading(s, max_hr=None, profile_max=190, context="easy", mark=None):
    top = max((v for v in s["hr"] if v is not None), default=None) if s else None
    return B.max_hr_reading(s, max_hr or top, profile_max=profile_max, context=context, mark=mark)


# ----------------------------------------------------------------------------- 1 a ride's checks
def test_a_held_peak_is_clean_and_offered():
    r = reading(effort(184))
    assert (r["held_peak"], r["flag"], r["clean"], r["value"]) == (184, None, True, 184)


def test_a_jump_is_judged_on_heart_rate_alone():
    """The same samples on a run: a speed that rose as much explains the rise; a ride's speed says nothing."""
    s = series(900, speed=lambda i: 12.0 if i >= 600 else 6.0, hr=lambda i: 172 if i >= 600 else 140)
    assert reading(s)["flag"] == "jump" and reading(s)["value"] is None
    run = run_fitness.max_hr_reading(s, 172, profile_max=190, easy_s_per_km=None, context="easy")
    assert run["flag"] is None
    slow = series(900, speed=6.0, hr=lambda i: 140 if i < 600 else min(172, 140 + (i - 600)))          # one beat a second
    assert reading(slow)["flag"] is None
    assert reading(series(900, hr=lambda i: 159 if i >= 600 else 140))["flag"] is None                  # 19 bpm


def test_short_above_and_no_detail():
    s = series(900, hr=lambda i: 150 + (i == 600) * 12)
    assert (reading(s)["flag"], reading(s)["value"]) == ("short", 150)
    high = reading(effort(199))
    assert (high["flag"], high["value"]) == ("above", 199) and high["flag_text"].code == "fitness.flag_above_ride"
    assert "easy ride" in str(high["flag_text"])
    assert reading(effort(199), context="hard")["flag"] is None
    assert reading(None, max_hr=180)["flag"] == "no_detail" and reading(None, max_hr=199)["flag"] == "above"
    assert reading({"t": [], "hr": []}, max_hr=180)["flag"] == "no_detail"


def test_no_check_against_the_steps_or_an_easy_pace():
    locked = series(900, speed=3.0, cadence=165, hr=lambda i: 165 if i > 300 else 150)
    assert reading(locked)["flag"] is None
    early = series(900, speed=1.0, hr=lambda i: 170 if 100 <= i < 200 else min(168, 150 + i // 5))
    assert reading(early)["flag"] is None
    assert not hasattr(B, "activity_efforts") and get_sport("bike").fitness_tools() is None


@pytest.mark.parametrize("mark, clean, value", [("real", True, 206), ("spike", False, None)])
def test_the_marks(mark, clean, value):
    s = series(1200, hr=lambda i: 206 if 600 <= i < 620 else 140)
    r = reading(s, mark=mark)
    assert (r["flag"], r["clean"], r["value"]) == ("jump", clean, value)


# ----------------------------------------------------------------------------- 2 the log
def test_a_ride_is_never_in_runnings_log_nor_a_run_in_this_one(ae):
    athlete(ae)
    log = ok(ae.get(URL))
    assert log["sport"] == "bike" and [r["id"] for r in log["rows"]] == [HILL, SPIKE, THIN, LONG]
    rows = by_id(log)
    assert rows[SPIKE]["flag"] == "jump" and rows[THIN]["flag"] == "no_detail" and not rows[LONG]["shown"]
    assert log["headline"]["best"]["id"] == HILL and log["headline"]["unchecked"]["id"] == THIN
    for query in ("", "?sport=run"):
        run = ok(ae.get(f"/api/fitness/max-hr{query}"))
        assert run["sport"] == "run" and {r["id"] for r in run["rows"]} <= RUN_IDS
    assert not any(FakeGarmin.CALLS.values())


def test_below_the_shared_max_nothing_is_offered(ae):
    athlete(ae)
    log = ok(ae.get(URL))
    assert log["profile"] == {"max": 190, "source": None, "shared": True}
    assert log["offer"] is None and log["headline"]["best"]["held_peak"] == 184
    assert not any(r["can_use"] for r in log["rows"])
    r = err(write(ae, "post", "/api/fitness/use-max-hr", {"activity_id": HILL, "sport": "bike"}))
    assert r["code"] == "fitness.not_higher"


def test_the_bikes_own_max_is_the_one_compared_with(ae):
    athlete(ae, own=181)
    log = ok(ae.get(URL))
    assert log["profile"] == {"max": 181, "source": None} and log["offer"]["value"] == 184
    assert log["offer"]["preset"] == {"from": "2026-12-22", "bike": {"hr": {"max": 184}},
                                      "sources": {"bike.hr.max": {"method": "max_hr_log", "date": "2026-12-14"}}}
    assert "shared" not in ok(ae.get("/api/fitness/max-hr"))["profile"]


def test_above_the_shared_max_it_is_offered_for_the_bike(ae):
    athlete(ae, best=188, shared=185)
    assert ok(ae.get(URL))["offer"]["value"] == 188


def test_nothing_read_and_no_ride(ae):
    athlete(ae)
    put_cache(ae.folder_a, [r for r in ALL_RUNS if r[0] != RIDE])
    log = ok(ae.get(URL))
    assert log["read"] and log["rows"] == [] and log["headline"]["best"] is None and log["offer"] is None


def test_a_ride_that_is_no_race_set_is_not_a_race(ae):
    """A linked ride whose sets have no kind of race: its kind comes from its heart rate."""
    athlete(ae)
    assert {r["context"] for r in ok(ae.get(URL))["rows"]} == {"easy"}


# ----------------------------------------------------------------------------- 3 Use as bike max HR
def test_it_writes_the_bikes_max_only_and_one_undo_takes_it_back(ae):
    athlete(ae, own=181)
    before = ws(ae)["profile"]
    prof = ok(write(ae, "post", "/api/fitness/use-max-hr", {"activity_id": HILL, "sport": "bike"}))
    assert prof["bike"]["hr"]["max"] == 184 and prof["hr"]["max"] == 190
    assert prof["sources"] == {**(before.get("sources") or {}), "bike.hr.max": {"method": "max_hr_log", "date": "2026-12-14"}}
    log = ok(ae.get(URL))
    assert log["profile"] == {"max": 184, "source": {"method": "max_hr_log", "date": "2026-12-14"}} and log["offer"] is None
    assert undo(ae) == "Bike max HR 184 from the max HR log"
    assert ws(ae)["profile"] == before
    # a bike part that isn't there yet is made
    athlete(ae, best=188, shared=185)
    assert "bike" not in ws(ae)["profile"]
    ok(write(ae, "post", "/api/fitness/use-max-hr", {"activity_id": HILL, "sport": "bike"}))
    assert ws(ae)["profile"]["bike"] == {"hr": {"max": 188}} and ws(ae)["profile"]["hr"]["max"] == 185


def test_from_a_date_it_joins_the_change_of_that_date_and_never_lowers(ae):
    athlete(ae, own=181)
    p = ok(ae.get("/api/profile"))
    ok(write(ae, "put", "/api/profile", {**p, "history": [{"from": "2027-01-04", "bike": {"ftp": 260}},
                                                         {"from": "2027-02-01", "bike": {"hr": {"max": 186}}}]}))
    ok(write(ae, "post", "/api/fitness/use-max-hr", {"activity_id": HILL, "sport": "bike", "from": "2027-01-04"}))
    first = next(c for c in ws(ae)["profile"]["history"] if c["from"] == "2027-01-04")
    assert first["bike"] == {"ftp": 260, "hr": {"max": 184}}
    assert first["sources"] == {"bike.hr.max": {"method": "max_hr_log", "date": "2026-12-14"}}
    assert ws(ae)["profile"]["bike"]["hr"]["max"] == 181
    r = err(write(ae, "post", "/api/fitness/use-max-hr", {"activity_id": HILL, "sport": "bike", "from": "2027-02-01"}))
    assert r["code"] == "fitness.not_higher"                                    # 186 from that day
    err(write(ae, "post", "/api/fitness/use-max-hr", {"activity_id": HILL, "sport": "bike", "from": "2026-12-21"}))


def test_a_shared_max_rising_later_counts_while_the_bike_has_none(ae):
    athlete(ae, best=188, shared=185)
    p = ok(ae.get("/api/profile"))
    ok(write(ae, "put", "/api/profile", {**p, "history": [{"from": "2027-01-04", "hr": {"max": 191}}]}))
    r = err(write(ae, "post", "/api/fitness/use-max-hr", {"activity_id": HILL, "sport": "bike", "from": "2027-01-10"}))
    assert r["code"] == "fitness.not_higher"


def test_each_log_takes_its_own_activities_only(ae):
    athlete(ae, best=199, shared=185)
    err(write(ae, "post", "/api/fitness/use-max-hr", {"activity_id": HILL}), 404)
    err(write(ae, "post", "/api/fitness/use-max-hr", {"activity_id": 5001, "sport": "bike"}), 404)


def test_a_mark_on_a_ride(ae):
    athlete(ae)
    r = err(write(ae, "post", "/api/fitness/use-max-hr", {"activity_id": SPIKE, "sport": "bike"}))
    assert r["code"] == "fitness.not_offered"
    ok(write(ae, "put", f"/api/fitness/hr-marks/{SPIKE}", {"mark": "real"}))
    log = ok(ae.get(URL))
    assert by_id(log)[SPIKE]["clean"] and log["offer"]["value"] == 206
    ok(write(ae, "put", f"/api/fitness/hr-marks/{HILL}", {"mark": "spike"}))
    assert not by_id(ok(ae.get(URL)))[HILL]["clean"]


# ----------------------------------------------------------------------------- 4 an AI
@pytest.mark.parametrize("level", [2, 3])
def test_an_ai_gets_the_rides_log_when_it_asks(ae, level):
    athlete(ae, own=181)
    head = {"X-Alex-Client": "mcp; tests"}
    ask = lambda **q: ok(ae.get("/api/activities/ai", params={"view": "fitness", "level": level, **q}, headers=head))   # noqa: E731
    out = ask(sport="bike")
    log = out["max_hr"]
    assert out["sport"] == "bike" and "predictor" not in out and "runs" not in log
    assert log["profile"]["max"] == 181 and log["offer"]["value"] == 184 and len(log["activities"]) == 3
    assert log["activities_hidden"] == 1 and {r.get("flag") for r in log["activities"]} == {None, "jump", "no_detail"}
    text = json.dumps(out)
    assert not re.search(r'"name"|"entry"|preset|flag_text|Running', text)
    assert not any(str(i) in text for i in (HILL, SPIKE, THIN, LONG))
    if level == 3:
        assert not re.search(r"\d{4}-\d{2}-\d{2}T|2026-12-1", text)
    plain = ask()
    assert "sport" not in plain and plain["predictor"]["efforts"] and plain["max_hr"]["runs"]
    assert ask(sport="run")["max_hr"]["runs"]
    athlete(ae)
    assert ask(sport="bike")["max_hr"]["profile"] == {"max": 190, "shared": True}


def test_the_tool_passes_the_sport(monkeypatch):
    from alex.mcp_server import Planner
    asked = {}
    monkeypatch.setattr(Planner, "_activities", lambda self, q: asked.update(q))
    Planner.get_fitness_estimates(object.__new__(Planner), 3, "bike")
    assert asked == {"view": "fitness", "level": 3, "sport": "bike"}


# ----------------------------------------------------------------------------- 5 the refusals
def test_a_sport_not_enabled_or_without_a_log(ae):
    athlete(ae, sports=("run",))
    assert err(ae.get(URL))["code"] == "ops.sport_not_enabled"
    assert err(write(ae, "post", "/api/fitness/use-max-hr", {"activity_id": HILL, "sport": "bike"}))["code"] == "ops.sport_not_enabled"
    assert err(ae.get("/api/activities/ai", params={"view": "fitness", "sport": "bike"}))["code"] == "ops.sport_not_enabled"
    athlete(ae, sports=("run", "strength"))
    assert err(ae.get("/api/fitness/max-hr?sport=strength"))["code"] == "fitness.no_max_hr_log"
    athlete(ae, sports=("run", "bike"))
    assert err(ae.post("/api/fitness/predict", {"sport": "bike"}))["code"] == "fitness.no_tools"


def test_an_athlete_whose_first_sport_is_the_bike(ae):
    """Neither the log nor the AI's view asks for a sport: the first one's log answers."""
    athlete(ae, sports=("bike",))
    assert ok(ae.get("/api/fitness/max-hr"))["sport"] == "bike"
    out = ok(ae.get("/api/activities/ai", params={"view": "fitness"}))
    assert out["sport"] == "bike" and "predictor" not in out


def test_a_linked_ride_goes_by_its_session(ae):
    athlete(ae)
    e = next(x for x in ws(ae)["calendar"] if x["date"] == "2026-12-18" or x["date"] < "2026-12-20")
    system(ae, "test link", Patch(("calendar", e["id"]), None, dict(entry(ae, e["id"]), actual={
        "activity_id": HILL, "match": "manual", "linked_at": "2026-12-20T12:00:00", "start_time": "2026-12-14T07:00:00",
        "type": "cycling", "distance_km": 12.0, "duration_s": 1500, "avg_hr": 150})))
    row = by_id(ok(ae.get(URL)))[HILL]
    assert row["entry"] == e["id"] and row["name"]
