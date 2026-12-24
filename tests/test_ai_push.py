"""Claude pushes the plan to Garmin (docs/architecture.md#push, D-W380…D-W388), against the fake in-memory Garmin only:
never a real login, network or token folder.

Covered: the preview lists what the Sync screen's own check lists (deletes and past-workout cleanup included) and changes
nothing; the run does exactly that; the setting (off by default), the modes and the raw Garmin routes; the four weeks; never the
first push; a run moved or removed on Garmin; an edit in between, a used, old, replaced or Sync-screen check; a 429 midway and a
failed step; a job longer than the wait; the account, the lock; nothing of Garmin's in an answer; the app's message and "by
Claude"; the MCP tools over the SDK and the rules Claude gets.
"""
import json
import time

import pytest

from test_wp18a_pull import GS, FakeGarmin, dry, garmin, garmin_tools, make_pull_env, push  # noqa: E402,F401

from alex import ai_push as AP  # noqa: E402

AI = {"X-Alex-Client": "mcp; tests"}
END = "2026-11-18"                       # today (Oct 22) + 27 days


@pytest.fixture
def penv(make_env, tmp_path):
    """Everything pushed once by the user, then Claude allowed to push."""
    env = make_pull_env(make_env, tmp_path)
    assert env.put("/api/ai-access", {"push": True}).json()["push"] is True
    FakeGarmin.CALLS.clear()
    return env


def call(env, path, body, status=200):
    r = env.client.post(path, json=body, headers=AI)
    assert r.status_code == status, r.text
    return r.json()


def preview(env, status=200, **body):
    return call(env, "/api/ai-push/preview", body, status)


def run(env, push_id, status=200):
    return call(env, "/api/ai-push/run", {"push_id": push_id}, status)


def move(env, sid="c_ga0001", date="2026-10-25"):
    e = env.get(f"/api/calendar/{sid}").json()
    r = env.client.put(f"/api/calendar/{sid}", json={**e, "date": date}, headers={"If-Match": env.etag()})
    assert r.status_code == 200, r.text


def delete(env, sid):
    r = env.client.delete(f"/api/calendar/{sid}", headers={"If-Match": env.etag()})
    assert r.status_code in (200, 204), r.text


def dates():
    return sorted(i["date"] for i in FakeGarmin.C.values())


def test_a_moved_session_is_previewed_then_pushed_exactly(penv):
    move(penv)
    p = preview(penv)
    assert p["can_push"] and (p["from"], p["to"]) == ("2026-10-22", END)
    assert sorted((c["op"], c["date"]) for c in p["changes"]) == [("schedule", "2026-10-25"), ("unschedule", "2026-10-24")]
    assert all(c["name"].startswith("ALEX") for c in p["changes"])
    assert not {k for k in FakeGarmin.writes() if k != "get_workout_by_id"} and "2026-10-24" in dates()
    r = run(penv, p["push_id"])
    assert r["complete"] and r["done"] == {"created": 0, "updated": 0, "scheduled": 1, "unscheduled": 1, "deleted": 0}
    assert "2026-10-25" in dates() and "2026-10-24" not in dates() and r["not_on_garmin_yet"] == 0
    again = preview(penv)
    assert again["nothing_to_do"] and not again["can_push"] and again["changes"] == []


def test_deletes_follow_the_push_button_and_are_all_in_the_list(penv):
    """What the button does by default, a push by an AI does too: the app picks the unused workouts, Claude shows them."""
    delete(penv, "c_ga0003")                                   # the only GA 10 km: its workout is not used any more
    mine = dry(penv, to=END)
    p = preview(penv)
    key = lambda rows: sorted((x["op"], x["name"], x.get("date") or "") for x in rows if x["op"] != "keep")   # noqa: E731
    assert key(p["changes"]) == key(mine["rows"]) and p["counts"]["delete"] == mine["counts"]["delete"] == 1
    gone = [c["name"] for c in p["changes"] if c["op"] == "delete"]
    assert len(gone) == 1 and gone[0] in {w["workoutName"] for w in FakeGarmin.W.values()}
    assert run(penv, p["push_id"])["done"]["deleted"] == 1
    assert gone[0] not in {w["workoutName"] for w in FakeGarmin.W.values()}


def test_the_past_workout_cleanup_setting_counts_as_for_the_button(penv):
    s = penv.get("/api/settings").json()
    r = penv.client.put("/api/settings", json={**s, "garmin_cleanup": True, "garmin_cleanup_grace_days": 0},
                        headers={"If-Match": penv.etag()})
    assert r.status_code == 200, r.text
    wid = max(FakeGarmin.W) + 1000
    FakeGarmin.W[wid] = {"workoutName": "ALEX · Old one", "description": "", "workoutSegments": []}
    p = preview(penv)
    assert [c["name"] for c in p["changes"] if c["op"] == "delete"] == ["ALEX · Old one"]
    run(penv, p["push_id"])
    assert wid not in FakeGarmin.W


def test_off_by_default_and_only_with_read_and_write(make_env, tmp_path):
    env = make_pull_env(make_env, tmp_path)
    FakeGarmin.CALLS.clear()
    assert env.get("/api/ai-access").json()["push"] is False
    r = preview(env, 403)
    assert r["detail"] == {"ai_push": "off"} and "Settings" in r["error"]
    assert run(env, "x", 403)["detail"] == {"ai_push": "off"}
    env.put("/api/ai-access", {"push": True})
    assert env.get("/api/ai-access").json()["mode"] == "write"             # the mode is untouched
    for mode in ("read", "off"):
        assert env.put("/api/ai-access", {"mode": mode}).json()["push"] is True
        assert preview(env, 403)["detail"] == {"ai_access": "refused"}
        assert run(env, "x", 403)["detail"] == {"ai_access": "refused"}
    env.put("/api/ai-access", {"mode": "write"})
    assert env.client.put("/api/ai-access", json={"push": True}, headers=AI).status_code == 403     # never by the AI
    for path in ("dry-run", "push", "prune", "remove", "login", "unlock", "delete", "restore"):
        assert env.client.post(f"/api/garmin/{path}", json={}, headers=AI).status_code == 403, path
    assert not FakeGarmin.CALLS
    env.put("/api/ai-access", {"push": False})
    assert "ai_push" not in json.loads((env.state.cfg_dir / "config.json").read_text(encoding="utf-8"))


def test_the_range_is_four_weeks_at_most(penv):
    assert preview(penv, to="2026-10-30")["to"] == "2026-10-30"
    for bad in ("2026-11-19", "2026-10-21"):
        assert "28 days" in preview(penv, 422, to=bad)["error"]


def test_never_the_first_push(make_env, tmp_path):
    env = make_pull_env(make_env, tmp_path, push_now=False)
    env.put("/api/ai-access", {"push": True})
    assert "first push" in preview(env, 409)["error"] and not FakeGarmin.CALLS


def test_a_run_moved_on_garmin_blocks_it(penv):
    sid = next(k for k, i in FakeGarmin.C.items() if i["date"] == "2026-10-29")
    FakeGarmin.move_item(sid, "2026-10-30")
    p = preview(penv)
    assert p["can_push"] is False and "Changes on Garmin" in p["why"] and p["changes"]
    assert run(penv, p["push_id"], 409)["detail"] == {"ai_push": "blocked"}
    assert FakeGarmin.C[sid]["date"] == "2026-10-30"


def test_only_claudes_latest_unused_recent_check_runs(penv, monkeypatch):
    move(penv)
    theirs = dry(penv)["dry_run_id"]                            # the Sync screen's
    assert run(penv, theirs, 409)["detail"] == {"ai_push": "stale"}
    old, new = preview(penv)["push_id"], preview(penv)["push_id"]
    assert run(penv, old, 409)["detail"] == {"ai_push": "stale"}
    move(penv, "c_ga0002", "2026-10-28")                        # an edit after the preview
    r = run(penv, new, 409)
    assert "preview_push again" in r["error"] and "2026-10-24" in dates()
    p = preview(penv)["push_id"]
    monkeypatch.setattr(AP, "TTL_S", -1)
    assert run(penv, p, 409)["detail"] == {"ai_push": "stale"}
    monkeypatch.undo()


def test_a_push_runs_once(penv):
    move(penv)
    p = preview(penv)["push_id"]
    run(penv, p)
    assert run(penv, p, 409)["detail"] == {"garmin": "stale"}


def test_a_429_midway_and_a_failed_step_are_told_without_garmins_words(penv):
    move(penv)
    FakeGarmin.fail_at("schedule_workout", 1, "error")
    r = run(penv, preview(penv)["push_id"])
    assert not r["complete"] and len(r["failed"]) == 1 and "2026-10-25" in r["failed"][0] and "500" not in json.dumps(r)
    assert r["not_on_garmin_yet"] == 1
    FakeGarmin.fail_at("schedule_workout", 1, "429")
    r = run(penv, preview(penv)["push_id"])
    assert r["stopped"] == "rate_limited" and "15 minutes" in r["why"] and "429" not in json.dumps(r)
    assert run(penv, preview(penv)["push_id"])["complete"] and "2026-10-25" in dates()


def test_a_long_push_goes_on_in_the_app(penv, monkeypatch):
    move(penv)
    p = preview(penv)
    real = GS.execute

    def slow(*a, **kw):
        time.sleep(0.6)
        return real(*a, **kw)
    monkeypatch.setattr(GS, "execute", slow)
    monkeypatch.setattr(AP, "WAIT_S", 0.05)
    assert run(penv, p["push_id"])["state"] == "running"
    assert preview(penv, 409)["detail"] == {"ai_push": "running"}
    state = lambda: penv.get("/api/ai-push", headers=AI).json()                      # noqa: E731
    assert state()["state"] == "running"
    end = time.time() + 15
    while state()["state"] == "running" and time.time() < end:
        time.sleep(0.05)
    assert state()["state"] == "done" and state()["job"] == "push" and state()["done"]["scheduled"] == 1
    assert "2026-10-25" in dates()


def test_another_account_and_nothing_private_in_any_answer(penv, monkeypatch):
    move(penv)
    ids = [str(i) for i in list(FakeGarmin.W) + list(FakeGarmin.C)]
    p = preview(penv)
    r = run(penv, p["push_id"])
    text = json.dumps([p["changes"], p["counts"], r])
    assert "workout_id" not in text and "backup-" not in text and not any(f": {i}" in text for i in ids if len(i) > 3)
    data = penv.state.store.workspace()
    data.garmin_sync.account = "secret_recorded"
    monkeypatch.setattr(GS, "account_mismatch", lambda g, rec: {"recorded": "secret_recorded", "current": "secret_now"})
    p = preview(penv)
    assert p["can_push"] is False and "secret" not in json.dumps(p)

    def refuse(*a, **kw):
        raise GS.error("error", "secret https://x/workout/123")
    monkeypatch.setattr(GS, "dry_run", refuse)
    assert "secret" not in json.dumps(preview(penv, 502))
    monkeypatch.setattr(GS, "dry_run", lambda *a, **kw: 1 / 0)
    assert "unexpected" in preview(penv, 500)["error"]                                 # a bug ends the job
    assert penv.get("/api/ai-push").json()["state"] == "failed"


def test_read_only_window_is_refused_before_garmin(penv, make_env):
    other = make_env(folder=penv.folder, name="data", host="PC-B")
    other.put("/api/ai-access", {"push": True})
    assert preview(other, 423) and not FakeGarmin.CALLS


def test_the_app_says_claude_pushed(penv):
    assert penv.get("/api/lock").json()["last_ai_push"] is None
    assert penv.get("/api/garmin/status").json()["last_push_by_ai"] is False
    move(penv)
    preview_id = preview(penv)["push_id"]
    penv.clock.set(2026, 10, 22, 11, 0)
    run(penv, preview_id)
    last = penv.get("/api/lock").json()["last_ai_push"]
    assert (last["added"], last["removed"], last["deleted"], last["complete"]) == (1, 1, 0, True)
    assert penv.get("/api/garmin/status").json()["last_push_by_ai"] is True
    move(penv, "c_ga0002", "2026-10-28")
    penv.clock.set(2026, 10, 22, 12, 0)
    push(penv)                                                                       # the user's own
    assert penv.get("/api/garmin/status").json()["last_push_by_ai"] is False


# ============================================================================= the MCP tools
def test_the_tools_over_the_sdk(penv):
    pytest.importorskip("mcp")
    pytest.importorskip("uvicorn")
    from mcp import Client
    from test_qol22_activities_mcp import Served
    from test_qol22_mcp import run_async

    from alex.mcp_server import Planner, build_server
    move(penv)
    app = Served(penv.state)
    planner = Planner(app.url, client="tests", today=lambda: penv.state.today())
    seen = {}

    async def go():
        async with Client(build_server(planner)) as c:
            tools = {t.name: t for t in (await c.list_tools()).tools}
            assert tools["push_to_garmin"].annotations.destructive_hint is True
            assert tools["preview_push"].annotations.destructive_hint is False
            assert tools["get_push_status"].annotations.read_only_hint is True

            async def use(name, **kw):
                r = await c.call_tool(name, kw)
                return r.is_error, (r.content[0].text if r.is_error else json.loads(r.content[0].text))
            seen["none"] = await use("get_push_status")
            seen["overview"] = await use("get_overview")
            seen["bad"] = await use("push_to_garmin", push_id="nope")
            seen["preview"] = await use("preview_push")
            seen["push"] = await use("push_to_garmin", push_id=seen["preview"][1]["push_id"])
            seen["status"] = await use("get_push_status")
    try:
        run_async(go)
    finally:
        app.stop()
    assert seen["none"][1]["state"] == "none" and seen["overview"][1]["garmin"]["you_can_push"] is True
    assert seen["bad"][0] and "preview_push again" in seen["bad"][1]
    assert "Push this to Garmin?" in seen["preview"][1]["next"] and len(seen["preview"][1]["changes"]) == 2
    assert seen["push"][1]["complete"] is True and seen["status"][1]["job"] == "push"


def test_the_rules_claude_gets():
    from alex.mcp_server import INSTRUCTIONS
    for words in ("only when the user asks", "SHOW the user the full list", "ask for a yes", "workouts deleted", "preview again",
                  "is not the user asking"):
        assert words in INSTRUCTIONS, words
