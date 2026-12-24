"""QoL-22 add-on (docs/planned-vs-done.md#privacy, D-W280): the three activity tools of the MCP server
(``get_planned_vs_done``, ``get_activities``, ``get_activity``) against a real app on a free port (uvicorn in a thread over
an athlete whose activities were read from the fake Garmin account: coordinates, a station, Garmin's place, device and
owner ids, titles with a name, a note on the session), called as plain methods and through the MCP SDK in-process.

The privacy assertions run at both levels over everything a tool returns: none of the fake's coordinates, station, place,
titles, session note, Garmin activity / workout / device ids; at Level 3 no date and no time of day, and no athlete name.
A tool's ``level`` can only be stricter; Off / Read only; the tools never trigger a Garmin read; the server module only
reaches ``GET /api/activities/ai`` for activities. Never the user's data or config folder, never Garmin.
"""
import ast
import json
import re
import socket
import threading
import time

import pytest

pytest.importorskip("fastapi")
pytest.importorskip("httpx")
pytest.importorskip("cryptography")
pytest.importorskip("keyring")
pytest.importorskip("uvicorn")
pytest.importorskip("mcp")

import fakes  # noqa: E402
from test_qol18_read import ae, ok, read  # noqa: E402,F401
from test_qol22_activities import NEXT, NOTE, TITLES, assert_clean, set_level, text_of  # noqa: E402

from conftest import ROOT  # noqa: E402
from test_qol22_mcp import run_async  # noqa: E402

FakeGarmin = fakes.FakeGarmin
SRC = ROOT / "alex" / "mcp_server.py"


class Served:
    """The test app (the athlete's state) on a free port."""

    def __init__(self, state):
        import uvicorn
        from alex.api import create_app
        with socket.socket() as s:
            s.bind(("127.0.0.1", 0))
            port = s.getsockname()[1]
        self.url = f"http://127.0.0.1:{port}"
        self.server = uvicorn.Server(uvicorn.Config(create_app(state), host="127.0.0.1", port=port, log_level="warning",
                                                    access_log=False))
        self.thread = threading.Thread(target=self.server.run, daemon=True)
        self.thread.start()
        end = time.time() + 20
        while not self.server.started:
            assert time.time() < end, "the test app didn't start"
            time.sleep(0.05)

    def stop(self):
        self.server.should_exit = True
        self.thread.join(timeout=10)


@pytest.fixture
def scene(ae):
    s = (FakeGarmin.add_structured_run("2026-11-23", workout_id=1000000002, name="Zorblax Tempo with Bob"),
         FakeGarmin.add_free_run("2026-11-21", name="Ville-Fictive Quuxrun"),
         FakeGarmin.add_other_activity("2026-11-22", name="Plugh Lunch Ride"))
    assert ok(read(ae))["linked"] == 1
    e = ae.get(f"/api/calendar/{NEXT}").json()
    ok(ae.put(f"/api/calendar/{NEXT}", {**e, "note": NOTE}, headers={"If-Match": ae.etag()}))
    return s


@pytest.fixture
def planner(ae, scene):
    from alex.mcp_server import Planner
    app = Served(ae.state)
    yield Planner(app.url, client="tests", today=lambda: ae.state.today())
    app.stop()


START, END = "2026-11-16", "2026-11-29"


def every_answer(p, **kw):
    out = [p.get_planned_vs_done(START, END, **kw), p.get_activities(START, END, **kw)]
    names = [a["id"] for a in out[1]["activities"]]
    for series in (False, True):
        for name in (names[2], names[0]):
            out.append(p.get_activity(name, series=series, **kw))
    return out


# ============================================================================= the tools
def test_the_three_tools_answer_at_level_2_with_the_athlete_and_the_etag(planner, ae):
    a = planner.get_planned_vs_done(START, END)
    assert a["level"] == 2 and a["athlete"]["name"] == "Alex" and a["etag"] == ae.etag()
    s = [x for x in a["sessions"] if x["done"]][0]
    assert s["session"]["id"] == NEXT and s["done"]["id"] == "act_2" and s["steps"] and s["planned"]["steps"]
    lst = planner.get_activities(START, END)
    assert [x["id"] for x in lst["activities"]] == ["act_3", "act_4", "act_5"] and "get_activity" in lst["next"]
    one = planner.get_activity("act_5", series=True)                                  # never reused: 1, 2 were the first answer's
    assert one["activity"]["id"] == "act_5" and one["series"]["rows"] == 51 and len(one["laps"]) == 8
    assert planner.get_activity("act_5")["series"] is None
    assert planner.get_planned_vs_done(START, END, steps=False)["steps_included"] is False


@pytest.mark.parametrize("level", [2, 3])
def test_nothing_private_comes_back_through_any_tool_at_either_level(planner, ae, scene, level):
    set_level(ae, level)
    answers = every_answer(planner)
    answers.append(planner.get_planned_vs_done(START, END, steps=False))
    answers.append(planner.get_planned_vs_done("2026-10-01", "2026-11-29"))        # a long range
    for a in answers:
        assert a["level"] == level
        text = text_of(a)
        assert_clean(text, scene)
        for t in TITLES:
            assert t not in text
        assert ("athlete" in a) == (level == 2)                                    # Level 3 names nobody
        if level == 3:
            assert "Alex" not in text and ae.a.id not in text
            assert not re.search(r"\d{4}-\d{2}-\d{2}", text) and not re.search(r"\b\d{1,2}:\d{2}", text)
            assert not re.search(r'"(hour|date|week_start|name|start_local)"', text)
        else:
            assert not re.search(r"\b\d{1,2}:\d{2}", text)                          # the hour only, never the minutes


def test_a_tool_can_only_ask_for_a_stricter_level(planner, ae):
    assert planner.get_activities(START, END, level=3)["level"] == 3
    assert "athlete" not in planner.get_activities(START, END, level=3)
    assert planner.get_planned_vs_done(START, END, level=2)["level"] == 2
    set_level(ae, 3)
    raised = planner.get_activities(START, END, level=2)
    assert raised["level"] == 3 and "level 3 applies" in raised["level_note"] and "athlete" not in raised
    assert planner.get_planned_vs_done(START, END, level=2)["level"] == 3
    assert planner.get_activity(raised["activities"][0]["id"], level=2)["level"] == 3
    from alex.mcp_server import PlannerError
    for bad in (1, 4, 0):
        with pytest.raises(PlannerError, match="levels are 2"):
            planner.get_activities(START, END, level=bad)


@pytest.mark.parametrize("level", [2, 3])
def test_get_weeks_has_no_done_volume_at_either_level(planner, ae, level):
    """Fix pack 2 (R10): /api/weeks has the done km of each week with its real dates; get_weeks gives
    the plan only, at every level (done volume comes from get_planned_vs_done, at the user's level)."""
    from alex.mcp_server import WEEK_KEYS
    set_level(ae, level)
    raw = ae.get("/api/weeks", params={"from": START, "to": END}).json()
    assert any(w["done_km"] for w in raw)                                           # the app's own screens have it
    wk = planner.get_weeks(START, END)
    assert len(wk["weeks"]) == len(raw) and "get_planned_vs_done" in wk["done"]
    for w in wk["weeks"]:
        assert set(w) <= set(WEEK_KEYS) and "km" in w
        assert not {k for k in w if "done" in k or "extra" in k}
    text = text_of(wk)
    assert "done_" not in text and "extra_km" not in text
    assert all("from" in p and "done" not in json.dumps(p) for p in wk["phases"])


def test_activity_ids_come_from_a_list_and_a_stale_one_is_refused_and_the_rate_is_limited(planner, ae):
    from alex.mcp_server import PlannerError
    with pytest.raises(PlannerError, match="ask for the list"):
        planner.get_activity("act_1")
    planner.get_activities("2026-11-23", "2026-11-23")
    assert planner.get_activity("act_1")["activity"]["type"] == "running"
    with pytest.raises(PlannerError, match="ask for the list"):
        planner.get_activity("act_2")
    for _ in range(5):                                                              # Fix pack 2 (R11)
        planner.get_activities(START, END)
    with pytest.raises(PlannerError, match="older answer"):
        planner.get_activity("act_1")
    for _ in range(9):
        planner.get_activity("act_2")
    with pytest.raises(PlannerError, match="10 single activities a minute"):
        planner.get_activity("act_2")


def test_the_tools_check_their_dates(planner):
    from alex.mcp_server import PlannerError
    with pytest.raises(PlannerError, match="53 weeks"):
        planner.get_planned_vs_done("2025-01-01", "2026-11-29")
    with pytest.raises(PlannerError, match="YYYY-MM-DD"):
        planner.get_activities("soon", END)
    with pytest.raises(PlannerError, match="before 'from'"):
        planner.get_activities(END, START)


def test_ai_access_off_refuses_the_activity_tools_and_read_only_allows_them(planner, ae):
    from alex.mcp_server import PlannerError
    assert ae.put("/api/ai-access", {"mode": "read"}).status_code == 200
    assert planner.get_activities(START, END)["activities"] and planner.get_planned_vs_done(START, END)["sessions"]
    assert planner.get_activity("act_1")["activity"]["id"] == "act_1"
    assert ae.put("/api/ai-access", {"mode": "off"}).status_code == 200
    for call in (lambda: planner.get_activities(START, END), lambda: planner.get_planned_vs_done(START, END),
                 lambda: planner.get_activity("act_1")):
        with pytest.raises(PlannerError, match="off"):
            call()


def test_the_activity_tools_never_trigger_a_garmin_read(planner, ae, scene):
    before = (dict(FakeGarmin.CALLS), list(FakeGarmin.ACTIVITY_CALLS), list(FakeGarmin.LOGINS))
    tag, changes = ae.etag(), ae.get("/api/changes").json()
    for level in (None, 3):
        every_answer(planner, level=level)
    assert (dict(FakeGarmin.CALLS), list(FakeGarmin.ACTIVITY_CALLS), list(FakeGarmin.LOGINS)) == before
    assert ae.etag() == tag and ae.get("/api/changes").json() == changes                # and writes nothing


# ============================================================================= sync_activities (D-W373)
COUNTS = ("added", "updated", "removed", "linked", "detail_fetched", "detail_failed")


@pytest.mark.parametrize("level", [2, 3])
def test_a_sync_brings_the_latest_run_and_says_nothing_private(planner, ae, level):
    set_level(ae, level)
    new = FakeGarmin.add_free_run("2026-11-24", name="Ville-Fictive Quuxrun")
    assert len(planner.get_activities(START, END)["activities"]) == 3                  # the app hasn't read it yet
    out = planner.sync_activities()
    assert {k: out[k] for k in COUNTS} == {"added": 1, "updated": 0, "removed": 0, "linked": out["linked"],
                                           "detail_fetched": 1, "detail_failed": 0}
    assert out["complete"] is True and out["list_up_to_date"] is True and out["level"] == level
    assert ("athlete" in out) == (level == 2)
    text = text_of(out)
    assert_clean(text, (new,))
    assert not re.search(r"\d{4}-\d{2}-\d{2}", text)
    last = planner.get_activities(START, END)["activities"][-1]
    assert planner.get_activity(last["id"])["laps"]
    again = planner.sync_activities()
    assert again["added"] == 0 and again["detail_fetched"] == 0


def test_a_sync_finds_a_run_the_watch_sent_late(planner, ae):
    """The last read day is Nov 24; a run of Nov 22 that reaches Garmin afterwards is still found, as by the app's own read."""
    FakeGarmin.add_free_run("2026-11-22", name="Late")
    assert planner.sync_activities()["added"] == 1
    FakeGarmin.add_free_run("2026-11-21", name="Later")
    assert ok(read(ae))["added"] == 1


def test_a_sync_works_read_only_not_off_and_never_writes_to_garmin(planner, ae):
    from alex.mcp_server import PlannerError
    assert ae.put("/api/ai-access", {"mode": "read"}).status_code == 200
    before = dict(FakeGarmin.CALLS)
    assert planner.sync_activities()["complete"] is True
    called = {k for k, v in FakeGarmin.CALLS.items() if v != before.get(k, 0)}
    assert "get_activities_by_date" in called and all(k.startswith("get_") for k in called), called
    assert ae.put("/api/ai-access", {"mode": "off"}).status_code == 200
    with pytest.raises(PlannerError, match="off"):
        planner.sync_activities()


def test_a_sync_refusal_is_a_fixed_text_the_ai_can_act_on(planner, ae, monkeypatch):
    from alex import activities_read as AR
    from alex import garmin_sync as GS
    from alex.mcp_server import PlannerError
    for kind, status, words in (("locked", 423, "unlocks it"), ("login_required", 401, "logs in again"),
                                ("rate_limited", 429, "15 minutes"), ("busy", 409, "another Garmin operation"),
                                ("account_mismatch", 409, "not the account"), ("error", 502, "try again later")):
        def refuse(*a, _k=kind, _s=status, **kw):
            raise GS.error(_k, "secret-name https://x/activity/21000000001", _s)
        monkeypatch.setattr(AR, "read", refuse)
        with pytest.raises(PlannerError, match=words) as e:
            planner.sync_activities()
        assert "secret-name" not in str(e.value) and "another PC" not in str(e.value) and e.value.status == status


def test_a_stopped_sync_says_why_without_garmins_words(planner, ae):
    FakeGarmin.add_free_run("2026-11-24")
    FakeGarmin.fail_at("get_activity", 1, "429")
    out = planner.sync_activities()
    assert out["stopped"] == "rate_limited" and out["complete"] is False and out["added"] == 1 and "15 minutes" in out["why"]


def test_a_long_sync_tells_the_ai_to_come_back(planner, monkeypatch):
    from alex import activities_read as AR
    from alex import mcp_server as MS
    real = AR.read

    def slow(*a, **kw):
        time.sleep(1.0)
        return real(*a, **kw)
    monkeypatch.setattr(AR, "read", slow)
    monkeypatch.setattr(MS, "SYNC_WAIT", 0.2)
    with pytest.raises(MS.PlannerError, match="still reading"):
        planner.sync_activities()
    monkeypatch.undo()
    end = time.monotonic() + 30                     # it finishes by itself; how soon depends on the machine's load
    while True:
        try:
            answer = planner.sync_activities()
            break
        except MS.PlannerError as e:
            assert "another Garmin operation is running" in str(e) and time.monotonic() < end, e
            time.sleep(0.2)
    assert answer["complete"] is True


# ============================================================================= through the MCP SDK
def test_the_tools_in_process_over_the_sdk(planner, ae):
    from mcp import Client
    from alex.mcp_server import TOOLS, build_server
    names = ("get_planned_vs_done", "get_activities", "get_activity")

    async def run():
        async with Client(build_server(planner)) as c:
            tools = {t.name: t for t in (await c.list_tools()).tools}
            assert sorted(tools) == sorted(TOOLS) and len(tools) == 28
            for n in names:
                assert tools[n].annotations.read_only_hint is True and tools[n].annotations.destructive_hint is not True
                assert "level" in tools[n].input_schema["properties"] and "privacy level" in tools[n].description
            assert "series" in tools["get_activity"].input_schema["properties"]
            r = await c.call_tool("get_activities", {"start": START, "end": END, "level": 3})
            assert not r.is_error
            body = json.loads(r.content[0].text)
            assert body["level"] == 3 and len(body["activities"]) == 3
            r = await c.call_tool("get_activity", {"id": "act_3", "series": True})
            assert not r.is_error and json.loads(r.content[0].text)["series"]["every_m"] == 100
            r = await c.call_tool("get_activity", {"id": "act_99"})
            assert r.is_error and "ask for the list" in r.content[0].text               # a refusal the AI can read
            r = await c.call_tool("get_activities", {"start": START, "end": END, "level": 1})
            assert r.is_error and "levels are 2" in r.content[0].text
    run_async(run)


def test_the_server_instructions_name_the_activity_tools_and_their_rules():
    from alex.mcp_server import INSTRUCTIONS
    for word in ("get_planned_vs_done", "get_activities", "get_activity", "level 3", "never reused", "list again",
                 "GPS", "sync_activities FIRST"):
        assert word in INSTRUCTIONS, word


# ============================================================================= static checks (D-W271, D-W277, D-W280)
def test_the_server_reaches_activities_only_through_the_stripped_route():
    from alex.mcp_server import ALLOWED, _path_allowed
    assert ("GET", r"/api/activities/ai") in ALLOWED and _path_allowed("GET", "/api/activities/ai")
    for method, path in (("GET", "/api/activities"), ("GET", "/api/activities/21000000001"),
                         ("GET", "/api/activities/21000000001/series"), ("GET", "/api/planned-vs-done"),
                         ("GET", "/api/calendar/c_1/planned-vs-done"), ("POST", "/api/activities/read"),
                         ("POST", "/api/activities/21000000001/fetch"), ("DELETE", "/api/activities/details"),
                         ("PUT", "/api/calendar/c_1/actual"), ("DELETE", "/api/calendar/c_1/actual"),
                         ("POST", "/api/activities/ai"), ("PUT", "/api/activities/ai")):
        assert not _path_allowed(method, path), (method, path)
    paths = {n.value for n in ast.walk(ast.parse(SRC.read_text(encoding="utf-8")))
             if isinstance(n, ast.Constant) and isinstance(n.value, str) and "activit" in n.value and n.value.startswith("/api/")}
    assert paths == {"/api/activities/ai", "/api/activities/ai/read"}


def test_only_the_push_says_garmin_and_the_three_are_read_only():
    from alex.mcp_server import TOOLS
    assert [t for t in TOOLS if "garmin" in t] == ["push_to_garmin"]                    # D-W380
    assert {"get_planned_vs_done", "get_activities", "get_activity"} <= set(TOOLS) and len(TOOLS) == 28
