"""Tools T4 (docs/planned-vs-done.md#privacy, #fitness-tools; D-W351): what an AI gets of the max HR log and the
race-time predictor.

``GET /api/activities/ai?view=fitness`` (alex/ai_activities.py ``fitness_estimates``) and the MCP tool
``get_fitness_estimates(level?)`` over it, on the throw-away athlete of tests/test_tools_fitness_api.py (fake runs written
into the activity cache: a 10K race linked to a session, a jump spike, a 3K time trial in a run, a run with no detail, an easy
run, a ride; today is Dec 22, 2026). The fake Garmin is installed and never called.

Checked: the shape at Level 2 (real dates, the flag as a code and its numbers, an ``act_N`` id per run and effort, the session id)
and at Level 3 (day numbers from today, weekday, no date, no time of day, no session id); a name, a title or a Garmin id never
comes back at either level; a tool can only ask for a stricter level; ``get_activity`` takes an ``act_N`` of the answer; Off
refuses it and Read only allows it; an AI client can't call the fitness routes at all (the reads that carry names and dates, and
the three writes: use-max-hr, add-race, hr-marks), in any mode, and nothing changes; the tool is read only and the server module
reaches it through the one allowed route.
"""
import json
import re

import pytest

pytest.importorskip("fastapi")
pytest.importorskip("httpx")

from test_tools_fitness_api import (ae, ok, JUMP, NODETAIL, RACE, RACE_ENTRY, TT, EASY, RIDE, ws)  # noqa: E402,F401

import fakes  # noqa: E402

FakeGarmin = fakes.FakeGarmin
HEAD = {"X-Alex-Client": "mcp; tests"}
DATE = re.compile(r"\d{4}-\d{2}-\d{2}")
NAMES = ("ALEX", "Running", "10K race", "c_z9y8x7")          # the session's name, Garmin's title, the session id (level 3)
REAL_IDS = (RACE, JUMP, TT, NODETAIL, EASY, RIDE)


def fit(ae, code=200, headers=HEAD, **q):
    r = ae.get("/api/activities/ai", params={"view": "fitness", **{k: v for k, v in q.items() if v is not None}}, headers=headers)
    assert r.status_code == code, r.text
    return r.json()


def set_level(ae, level):
    s = ae.get("/api/settings").json()
    s["ai_activity_level"] = level
    ok(ae.put("/api/settings", s, headers={"If-Match": ae.etag()}))


def no_real_ids(answer):
    """No Garmin activity id anywhere: not as an id value, not inside an effort id (``5001:race:10k``)."""
    text = json.dumps(answer)
    for real in REAL_IDS:
        assert not re.search(rf'"{real}"|"{real}:|:{real}\b|"(id|activity|activity_id)": {real}\b', text), real


def test_level_2_shape(ae):
    out = fit(ae)
    assert out["kind"] == "ai-activities" and out["view"] == "fitness" and out["level"] == 2
    log, pred = out["max_hr"], out["predictor"]
    assert log["profile"] == {"max": 185} and log["read"] is True and log["window"] == "12m"
    best = log["headline"]["best"]
    assert best["held_peak"] == 188 and best["date"] == "2026-12-20" and best["id"].startswith("act_")
    assert log["offer"]["value"] == 188 and log["offer"]["activity"] == best["id"] and "preset" not in log["offer"]
    runs = {r["id"]: r for r in log["runs"]}
    jump = next(r for r in runs.values() if r.get("flag") == "jump")
    assert jump["flag_numbers"] == {"bpm": 74, "seconds": 1} and jump["clean"] is False and "flag_text" not in jump
    assert jump["date"] == "2026-12-15" and jump["hour"] == 7
    assert any(r.get("flag") == "no_detail" for r in runs.values()) and log["runs_hidden"] == 1      # the easy run is behind "show all"
    assert next(r for r in runs.values() if r["context"] == "race")["session"] == RACE_ENTRY            # level 2 names the session id
    kinds = {e["kind"] for e in pred["efforts"]}
    assert {"race", "segment", "typed"} <= kinds
    default = pred["default"]
    assert default.startswith("act_") and default.endswith(":race:10k") and pred["used"] == [default]
    assert pred["table"]["5k"]["daniels"] > 0 and pred["table"]["10k"]["own"] is True and pred["order"][0] == "mile"
    assert pred["next_race"] is None or "date" in pred["next_race"]
    assert not any(k in json.dumps(out) for k in ("preset", "flag_text", "\"name\"", "\"entry\""))
    for name in ("ALEX", "Running"):
        assert name not in json.dumps(out), name
    no_real_ids(out)


def test_level_3_has_no_dates_names_or_session_ids(ae):
    set_level(ae, 3)
    out = fit(ae)
    assert out["level"] == 3 and "day 0 = today" in out["days"]
    text = json.dumps(out)
    assert not DATE.search(text), DATE.search(text)
    for name in NAMES:
        assert name not in text, name
    assert "hour" not in text and "start_local" not in text and "athlete" not in text
    best = out["max_hr"]["headline"]["best"]
    assert best["day"] == -2 and best["weekday"] == "Sun"             # Dec 20, today is Tue Dec 22
    assert out["max_hr"]["offer"]["day"] == -2
    assert all("session" not in r for r in out["max_hr"]["runs"])
    assert any("day" in e for e in out["predictor"]["efforts"])
    no_real_ids(out)


def test_a_request_can_only_be_stricter(ae):
    assert fit(ae, level=3)["level"] == 3 and "date" not in json.dumps(fit(ae, level=3)["max_hr"]["headline"])
    set_level(ae, 3)
    loose = fit(ae, level=2)
    assert loose["level"] == 3 and "level 3 applies" in loose["level_note"]
    fit(ae, code=422, level=1)


def test_get_activity_takes_an_id_of_the_fitness_answer(ae):
    out = fit(ae)
    aid = out["max_hr"]["headline"]["best"]["id"]
    one = ae.get("/api/activities/ai", params={"view": "activity", "activity": aid}, headers=HEAD)
    assert one.status_code == 200 and one.json()["activity"]["id"] == aid


def test_access_modes(ae):
    assert ae.put("/api/ai-access", {"mode": "off"}).status_code == 200
    r = ae.get("/api/activities/ai", params={"view": "fitness"}, headers=HEAD)
    assert r.status_code == 403 and "off" in r.json()["error"]
    for mode in ("read", "write"):
        assert ae.put("/api/ai-access", {"mode": mode}).status_code == 200
        assert fit(ae)["level"] == 2


@pytest.mark.parametrize("mode", ["read", "write"])
def test_an_ai_client_never_reaches_the_fitness_routes(ae, mode):
    assert ae.put("/api/ai-access", {"mode": mode}).status_code == 200
    before = ws(ae)
    etag = ae.etag()
    calls = [("get", "/api/fitness/max-hr", None),
             ("post", "/api/fitness/predict", {}),
             ("post", "/api/fitness/use-max-hr", {"activity_id": RACE}),
             ("post", "/api/fitness/add-race", {"effort": f"{RACE}:race:10k"}),
             ("put", f"/api/fitness/hr-marks/{JUMP}", {"mark": "real"})]
    for method, url, body in calls:
        kw = {"headers": {**HEAD, "If-Match": etag}}
        r = getattr(ae, method)(url, **kw) if body is None else getattr(ae, method)(url, body, **kw)
        assert r.status_code == 403, (method, url, r.status_code)
        assert "Profile" in r.json()["error"] or "previewed batch" in r.json()["error"] or "get_fitness_estimates" in r.json()["error"]
    assert ws(ae) == before and ae.etag() == etag                      # nothing changed
    # and in the app itself the same calls (no AI header) work: the refusal is the AI's
    assert ae.get("/api/fitness/max-hr").status_code == 200


def test_off_refuses_the_fitness_routes_too(ae):
    assert ae.put("/api/ai-access", {"mode": "off"}).status_code == 200
    assert ae.get("/api/fitness/max-hr", headers=HEAD).status_code == 403


def test_no_garmin_call(ae):
    FakeGarmin.CALLS.clear()
    fit(ae)
    assert sum(FakeGarmin.CALLS.values()) == 0


# ----------------------------------------------------------------------------- the MCP tool
@pytest.fixture
def planner(ae):
    from test_qol22_activities_mcp import Served
    from alex.mcp_server import Planner
    app = Served(ae.state)
    yield Planner(app.url, client="tests", today=lambda: ae.state.today())
    app.stop()


def test_the_planner_method_and_the_levels(planner, ae):
    out = planner.get_fitness_estimates()
    assert out["view"] == "fitness" and out["level"] == 2 and out["athlete"] and "etag" in out
    assert out["max_hr"]["headline"]["best"]["held_peak"] == 188
    anon = planner.get_fitness_estimates(level=3)
    assert anon["level"] == 3 and "athlete" not in anon and not DATE.search(json.dumps(anon))
    from alex.mcp_server import PlannerError
    with pytest.raises(PlannerError):
        planner.get_fitness_estimates(level=1)
    assert ae.put("/api/ai-access", {"mode": "off"}).status_code == 200
    with pytest.raises(PlannerError, match="off"):
        planner.get_fitness_estimates()


def test_the_mcp_tool_is_read_only_and_listed(planner):
    from mcp import Client
    from test_qol22_mcp import run_async
    from alex.mcp_server import TOOLS, build_server

    async def run():
        async with Client(build_server(planner)) as c:
            tools = {t.name: t for t in (await c.list_tools()).tools}
            assert "get_fitness_estimates" in tools and "get_fitness_estimates" in TOOLS
            assert tools["get_fitness_estimates"].annotations.read_only_hint is True
            assert set(tools["get_fitness_estimates"].input_schema["properties"]) == {"level", "sport"}
            assert not [n for n in tools if "max_hr" in n or "use_" in n or "add_race" in n]      # no write tool for these
            r = await c.call_tool("get_fitness_estimates", {})
            assert not r.is_error and json.loads(r.content[0].text)["view"] == "fitness"
    run_async(run)


def test_the_instructions_say_the_ai_cannot_apply_a_value():
    from alex.mcp_server import INSTRUCTIONS
    assert "get_fitness_estimates" in INSTRUCTIONS and "Profile" in INSTRUCTIONS
