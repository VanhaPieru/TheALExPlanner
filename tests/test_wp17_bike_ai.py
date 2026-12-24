"""WP17 M5: rides in the AI's ``get_workout`` and ``preview_workout`` (docs/architecture.md#ai-access), through a real
app on a free port and through the MCP SDK. FTP 250 and LTHR 160 are made up. A run's and a strength workout's answers
don't change."""
import json

import pytest

pytest.importorskip("fastapi")
pytest.importorskip("uvicorn")
pytest.importorskip("mcp")

from test_qol22_mcp import LiveApp, TODAY, run_async  # noqa: E402
from test_wp17_bike import starter  # noqa: E402


@pytest.fixture
def app(tmp_path):
    a = LiveApp(tmp_path)
    p = a.http("GET", "/api/profile").json()
    r = a.http("PUT", "/api/profile", {**p, "sports": ["run", "strength", "bike"], "hr": {**p["hr"], "lthr": 160}, "bike": {"ftp": 250}})
    assert r.status_code == 200, r.text
    r = a.http("POST", "/api/exchange/import", {"file": starter(), "apply": True})
    assert r.status_code == 200, r.text
    yield a
    a.stop()


@pytest.fixture
def planner(app):
    from alex.mcp_server import Planner
    return Planner(app.url, client="tests", today=lambda: TODAY)


def save(app, wid, **change):
    w = app.http("GET", f"/api/workouts/{wid}").json()
    r = app.http("PUT", f"/api/workouts/{wid}", {**w, **change})
    assert r.status_code == 200, r.text


def step(i, type_, **kw):
    return {"id": i, "kind": "step", "type": type_, **kw}


def test_a_ride_is_previewed_at_an_hour(planner):
    got = planner.get_workout("wo_bike_endurance")
    assert (got["preview_at_km"], got["preview_at_duration"]) == (None, "1:00")
    assert got["preview"]["est_duration_sec"] == 3600 and got["preview"]["name"].endswith("Endurance · 1h")
    assert got["workout"]["id"] == "wo_bike_endurance" and "garmin_payload" not in got["preview"]


@pytest.mark.parametrize("minutes, at", [(5, "1:00"), (6, "1:05"), (15, "1:10"), (14.5, "1:10"), (900, "15:55")])
def test_or_at_the_shortest_time_that_fits(planner, app, minutes, at):
    """50:00 and the warm-up are fixed; the Fill takes 5 minutes at least."""
    sec = int(minutes * 60)
    save(app, "wo_bike_sst", name_pattern="SST", blocks=[
        step("b1", "Warm-up", ends="Time", time=f"{sec // 60}:{sec % 60:02d}"),
        step("b2", "Interval", ends="Time", time="50:00"), step("b3", "Ride", ends="Fill", share=1)])
    got = planner.get_workout("wo_bike_sst")
    assert got["preview_at_duration"] == at
    assert got["preview"]["fills"][0]["sec"] >= 300


def test_the_example_rides_all_have_a_preview(planner, app):
    got = {w["id"]: planner.get_workout(w["id"]) for w in planner.list_workouts()["workouts"] if w["sport"] == "bike"}
    assert len(got) == 9 and all(g["preview"]["steps"] for g in got.values())
    assert got["wo_bike_sst"]["preview_at_duration"] == "1:10"                     # "use at least 1h10", says the app


def test_two_fills_of_unequal_shares_fit_too(planner, app):
    save(app, "wo_bike_sst", name_pattern="SST", blocks=[
        step("b1", "Warm-up", ends="Fill", share=1), step("b2", "Interval", ends="Time", time="60:00"),
        step("b3", "Ride", ends="Fill", share=5)])
    got = planner.get_workout("wo_bike_sst")
    assert all(f["sec"] >= 300 for f in got["preview"]["fills"]) and got["preview_at_duration"] == "1:15"


def test_a_ride_without_a_fill_has_its_own_length(planner):
    got = planner.get_workout("wo_bike_30_30")
    assert got["preview_at_km"] is None and "preview_at_duration" not in got and got["preview"]["est_duration_sec"] == 59 * 60


def test_a_ride_at_a_duration_or_a_km(planner):
    from alex.mcp_server import PlannerError
    got = planner.get_workout("wo_bike_sst", duration="1:30")
    assert got["preview_at_duration"] == "1:30" and got["preview"]["est_duration_sec"] == 5400
    got = planner.get_workout("wo_bike_sst", 40)
    assert got["preview_at_km"] == 40 and "preview_at_duration" not in got and got["preview"]["name"].endswith("40 km")
    with pytest.raises(PlannerError, match="use at least"):
        planner.get_workout("wo_bike_sst", duration="1:00")                   # what is asked for is never changed
    with pytest.raises(PlannerError, match="not both"):
        planner.get_workout("wo_bike_sst", 40, "1:30")


def test_a_ride_that_can_t_be_built_says_why(planner, monkeypatch):
    from alex import mcp_server as S
    asked = []
    real = planner.call

    def call(method, path, **kw):
        if path == "/api/preview/workout":
            asked.append(kw["body"].get("duration"))
            raise S.PlannerError("missing" if len(asked) == 1 else "no such zone", 422)
        return real(method, path, **kw)
    monkeypatch.setattr(planner, "call", call)
    with pytest.raises(S.PlannerError, match="no such zone"):
        planner.get_workout("wo_bike_sst")
    assert asked == [None, "1:00", "24:00"]


def test_a_run_is_previewed_at_10_km_as_before(planner):
    got = planner.get_workout("wo_ga")
    assert list(got)[-3:] == ["workout", "preview_at_km", "preview"] and got["preview_at_km"] == 10.0
    assert json.dumps(got) == json.dumps(planner.get_workout("wo_ga", 10.0)) and "10 km" in got["preview"]["name"]


def test_through_the_sdk(planner):
    from mcp import Client
    from alex.mcp_server import build_server

    async def go():
        async with Client(build_server(planner)) as c:
            tool = next(t for t in (await c.list_tools()).tools if t.name == "get_workout")
            assert set(tool.input_schema["properties"]) == {"id", "km", "duration"} and tool.input_schema["required"] == ["id"]
            assert "1:00" in tool.description and "default 10" in tool.description

            async def use(name, **kw):
                r = await c.call_tool(name, kw)
                return r.content[0].text if r.is_error else json.loads(r.content[0].text)
            assert (await use("get_workout", id="wo_bike_sst"))["preview_at_duration"] == "1:10"
            assert (await use("get_workout", id="wo_bike_sst", duration="2:00"))["preview"]["est_duration_sec"] == 7200
            assert (await use("get_workout", id="wo_ga"))["preview_at_km"] == 10.0
            assert (await use("preview_workout", workout="wo_bike_sst", duration="1:15"))["preview"]["est_duration_sec"] == 4500
            assert "Duration or Total km missing" in await use("preview_workout", workout="wo_bike_sst")
    run_async(go)
