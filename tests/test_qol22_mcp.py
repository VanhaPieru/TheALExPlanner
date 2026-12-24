"""QoL-22 (docs/architecture.md#ai-access): the MCP server. Every tool against a real app on a free port (uvicorn
in a thread over a temp data folder with the tracked ``workspace_wpd.json``, a temp config folder, a fixed clock),
called as plain Python methods and through the MCP SDK in-process; one end-to-end stdio run of ``mcp_server.py``;
the app starter with a fake launcher; the static checks (imports, the path allow list, no Garmin tool). Never the
user's real data or config folder (``isolated_user``), never a port probe of the real app (every Planner here gets the
test app's URL or a fake probe)."""
import ast
import datetime as dt
import json
import os
import random
import socket
import subprocess
import sys
import threading
import time
from pathlib import Path

import pytest

pytest.importorskip("fastapi")
pytest.importorskip("uvicorn")
pytest.importorskip("mcp")

from conftest import ROOT, wpd_data  # noqa: E402

TODAY = dt.date(2026, 10, 22)


def python_args(args):
    """``args`` for a child Python. isolated_user moves APPDATA, so the user site (where a development PC may keep mcp
    and pywin32) is added the way Python adds it, .pth files included; the launcher's venv needs none of this."""
    import site
    user_site = site.getusersitepackages() if site.ENABLE_USER_SITE else ""
    if not (user_site and os.path.isdir(user_site)):
        return list(args)
    if args[0] == "-c":
        return ["-c", "import site, sys; site.addsitedir(sys.argv[1]); del sys.argv[1]; " + args[1], user_site,
                *args[2:]]
    return ["-c", "import runpy, site, sys; site.addsitedir(sys.argv[1]); sys.argv = sys.argv[2:]; "
                  "runpy.run_path(sys.argv[0], run_name='__main__')", user_site, *args]


def run_async(fn):
    """``anyio.run(fn)`` in a thread of its own: a worker whose shared Playwright browser (tests/conftest.py, sync API)
    was started earlier keeps an asyncio loop marked running in the main thread, and anyio.run there answers "Already
    running asyncio in this thread" (seen under ``-n auto`` once the tests were spread differently)."""
    import anyio
    out = {}

    def go():
        try:
            out["value"] = anyio.run(fn)
        except BaseException as e:                     # re-raised in the test's thread, assertion errors included
            out["error"] = e
    t = threading.Thread(target=go)
    t.start()
    t.join()
    if "error" in out:
        raise out["error"]
    return out.get("value")


def _free_port():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


class LiveApp:
    def __init__(self, tmp_path, *, workspace=True):
        import uvicorn
        from alex.api import create_app
        from alex.appstate import AppState
        from alex.store import Store
        self.cfg = tmp_path / "cfg"
        self.state = AppState(cfg_dir=self.cfg, clock=lambda: dt.datetime(2026, 10, 22, 9, 30), rng=random.Random(5),
                              host="PC-T", session="s-t")
        if workspace:
            folder = tmp_path / "data"
            Store(folder).create(wpd_data())
            self.state.open_folder(folder)
        self.port = _free_port()
        self.url = f"http://127.0.0.1:{self.port}"
        cfg = uvicorn.Config(create_app(self.state), host="127.0.0.1", port=self.port, log_level="warning",
                             access_log=False)
        self.server = uvicorn.Server(cfg)
        self.thread = threading.Thread(target=self.server.run, daemon=True)
        self.thread.start()
        end = time.time() + 20
        while not self.server.started:
            if time.time() > end:
                raise AssertionError("the test app didn't start")
            time.sleep(0.05)

    def http(self, method, path, body=None, headers=None):
        import httpx
        return httpx.request(method, self.url + path, json=body, headers=headers or {}, timeout=30)

    def stop(self):
        self.server.should_exit = True
        self.thread.join(timeout=10)
        self.state.close()


@pytest.fixture
def app(tmp_path):
    a = LiveApp(tmp_path)
    yield a
    a.stop()


@pytest.fixture
def planner(app):
    from alex.mcp_server import Planner
    return Planner(app.url, client="tests", today=lambda: TODAY)


# ----------------------------------------------------------------------------- the tools as plain methods
def test_the_read_tools(planner, app):
    ov = planner.get_overview()
    assert ov["today"] == "2026-10-22" and ov["units"] == "metric" and ov["etag"] and ov["ai_access"] == "write"
    assert ov["counts"]["workouts"] == 4 and ov["counts"]["plans"] == 1 and ov["counts"]["sessions_from_today"] == 5
    assert "not_on_garmin_yet" in ov["garmin"] and ov["read_only"] is False
    cal = planner.get_calendar("2026-11-01", "2026-12-31")
    s = {x["id"]: x for x in cal["sessions"]}
    assert s["c_3k9x2m"]["frozen"] is True and s["c_q1w2e3"]["plan_instance"] == "pi_01" and s["c_q1w2e3"]["name"]
    assert cal["etag"] == ov["etag"]
    with pytest.raises(Exception, match="53 weeks"):
        planner.get_calendar("2026-01-01", "2027-06-01")
    wk = planner.get_weeks("2026-11-23", "2026-12-20")
    assert len(wk["weeks"]) == 4 and wk["weeks"][0]["label"] == "10K 4"
    assert sorted(w["id"] for w in planner.list_workouts()["workouts"]) == ["wo_ga", "wo_long_prog", "wo_race", "wo_vo2"]
    w = planner.get_workout("wo_vo2", 12)
    assert w["workout"]["id"] == "wo_vo2" and w["preview"]["name"] and "garmin_payload" not in w["preview"]
    assert len(planner.list_sets()["sets"]) == 7 and planner.get_set("set_strides")["set"]["id"] == "set_strides"
    assert planner.list_zones()["zones"] and len(planner.list_types()["types"]) == 5
    assert planner.list_plans()["plans"][0]["id"] == "plan_10k_4w" and planner.list_plans(True)["plans"] == []
    plan = planner.get_plan("plan_10k_4w")
    assert plan["plan"]["days"][0]["name"] and plan["applied"][0]["instance"]["id"] == "pi_01"
    assert "zones" in planner.get_profile() and "issues" in planner.get_issues()
    assert planner.where_used("workout", "wo_ga")["where_used"]
    assert planner.preview_workout(8, workout="wo_ga")["preview"]["name"]
    share = app.http("POST", "/api/exchange/export", {"workouts": ["wo_vo2"]}).json()
    chk = planner.check_share_file(share)
    assert chk["import_preview"]["rows"] and planner.get_workout("wo_vo2")["workout"]          # nothing written
    assert planner.conversion_defaults() == ""
    assert planner.guide().startswith("# Share files") and json.loads(planner.schema())


def test_preview_apply_and_undo(planner, app):
    p = planner.preview_changes("Move Thursday", [{"op": "move_session", "id": "c_q1w2e3", "to": "2026-11-26"}])
    assert p["can_apply"] and p["label"] == "Claude: Move Thursday" and "Show the user" in p["next"]
    assert app.http("GET", "/api/calendar/c_q1w2e3").json()["date"] == "2026-11-25"           # a preview writes nothing
    res = planner.apply_changes(p["preview_id"])
    assert res["change"]["by"] == "ai" and res["backup"]
    assert app.http("GET", "/api/calendar/c_q1w2e3").json()["date"] == "2026-11-26"
    assert app.http("GET", "/api/changes").json()["changes"][-1]["label"] == "Claude: Move Thursday"
    u = planner.undo_last_ai_change()
    assert u["undone"]["label"] == "Claude: Move Thursday"
    assert app.http("GET", "/api/calendar/c_q1w2e3").json()["date"] == "2026-11-25"


def test_the_ai_never_undoes_alexs_change_and_a_stale_preview_is_refused(planner, app):
    from alex.mcp_server import PlannerError
    p = planner.preview_changes("x", [{"op": "delete_session", "id": "c_q1w2e3"}])
    e = app.http("GET", "/api/calendar/c_7f3a9c01").json()
    tag = app.http("GET", "/api/workspace").json()["etag"]
    assert app.http("PUT", "/api/calendar/c_7f3a9c01", {**e, "note": "Alex"}, {"If-Match": tag}).status_code == 200
    with pytest.raises(PlannerError, match="preview again"):
        planner.apply_changes(p["preview_id"])
    with pytest.raises(PlannerError, match="the user's"):
        planner.undo_last_ai_change()
    assert app.http("GET", "/api/calendar/c_7f3a9c01").json()["note"] == "Alex"


def test_apply_changes_without_the_previews_etag_after_the_plan_changed(planner, app):
    """A server that didn't make the preview (restarted, another client) has no etag to send: the app still checks the
    preview's own etag, so a plan changed since answers "preview again" and nothing is written."""
    from alex.mcp_server import Planner, PlannerError
    p = planner.preview_changes("x", [{"op": "delete_session", "id": "c_q1w2e3"}])
    e = app.http("GET", "/api/calendar/c_7f3a9c01").json()
    tag = app.http("GET", "/api/workspace").json()["etag"]
    assert app.http("PUT", "/api/calendar/c_7f3a9c01", {**e, "note": "Alex"}, {"If-Match": tag}).status_code == 200
    other = Planner(app.url, client="tests", today=lambda: TODAY)
    assert p["preview_id"] not in other._etags
    with pytest.raises(PlannerError, match="preview again"):
        other.apply_changes(p["preview_id"])
    assert app.http("GET", "/api/calendar/c_q1w2e3").status_code == 200


def test_two_ai_undos_in_a_row(planner, app):
    """Fix pack 2 (R8): an undo adds no row (fix 7), so after the first undo the lock's last change is the undone one;
    the second undo used to be refused as "the user's". The app decides now, from the top of its undo stack."""
    from alex.mcp_server import PlannerError
    e = app.http("GET", "/api/calendar/c_7f3a9c01").json()
    tag = app.http("GET", "/api/workspace").json()["etag"]
    assert app.http("PUT", "/api/calendar/c_7f3a9c01", {**e, "note": "Alex"}, {"If-Match": tag}).status_code == 200
    for label, op in (("A1", {"op": "move_session", "id": "c_q1w2e3", "to": "2026-11-26"}),
                      ("A2", {"op": "move_session", "id": "c_l0c4lb01", "to": "2026-12-06"})):
        planner.apply_changes(planner.preview_changes(label, [op])["preview_id"])
    assert planner.undo_last_ai_change()["undone"]["label"] == "Claude: A2"
    assert planner.undo_last_ai_change()["undone"]["label"] == "Claude: A1"
    assert app.http("GET", "/api/calendar/c_q1w2e3").json()["date"] == "2026-11-25"
    assert app.http("GET", "/api/calendar/c_l0c4lb01").json()["date"] == "2026-12-05"
    with pytest.raises(PlannerError, match="the user's") as e3:                          # the next one is the user's edit
        planner.undo_last_ai_change()
    assert "nothing was undone" in str(e3.value)
    assert app.http("GET", "/api/calendar/c_7f3a9c01").json()["note"] == "Alex"
    assert app.http("POST", "/api/undo").status_code == 200                           # the user, in the app
    with pytest.raises(PlannerError, match="nothing to undo"):
        planner.undo_last_ai_change()


def test_ai_access_off_and_read_only_refuse(planner, app):
    from alex.mcp_server import PlannerError
    assert app.http("PUT", "/api/ai-access", {"mode": "read"}).status_code == 200
    assert planner.get_calendar("2026-11-01", "2026-11-30")["sessions"]                       # reads still work
    with pytest.raises(PlannerError, match="read only"):
        planner.preview_changes("x", [{"op": "delete_session", "id": "c_q1w2e3"}])
    with pytest.raises(PlannerError, match="read only"):
        planner.call("POST", "/api/undo")
    assert app.http("PUT", "/api/ai-access", {"mode": "off"}).status_code == 200
    with pytest.raises(PlannerError, match="off"):
        planner.list_workouts()
    with pytest.raises(PlannerError, match="off"):
        planner.get_overview()


def test_a_read_only_window_explains_the_423():
    from alex.mcp_server import Planner
    msg = Planner._explain(423, {"error": "locked", "detail": {"holder": {"host": "LAPTOP-X"}}})
    assert "LAPTOP-X has the plan open" in msg and "take over in the app" in msg


# ----------------------------------------------------------------------------- through the MCP SDK
def test_the_mcp_server_in_process(planner):
    from mcp import Client
    from alex.mcp_server import RESOURCES, TOOLS, build_server

    async def run():
        async with Client(build_server(planner)) as c:
            tools = {t.name: t for t in (await c.list_tools()).tools}
            assert sorted(tools) == sorted(TOOLS) and len(tools) == 28
            assert tools["get_calendar"].annotations.read_only_hint is True
            assert tools["preview_changes"].annotations.read_only_hint is True
            assert tools["apply_changes"].annotations.read_only_hint is False
            assert tools["apply_changes"].annotations.destructive_hint is True
            assert "add_session" in tools["preview_changes"].description
            r = await c.call_tool("get_overview", {})
            assert not r.is_error and json.loads(r.content[0].text)["counts"]["plans"] == 1
            r = await c.call_tool("get_calendar", {"start": "2026-01-01", "end": "2027-12-31"})
            assert r.is_error and "53 weeks" in r.content[0].text                 # a refusal the AI can read
            res = {str(x.uri) for x in (await c.list_resources()).resources}
            assert res == set(RESOURCES)
            g = await c.read_resource("alex://guide")
            assert g.contents[0].text.startswith("# Share files")
    run_async(run)


def test_mcp_server_py_over_stdio(app):
    """The real entry point as Claude starts it: python mcp_server.py, stdio, pointed at the test app."""
    from mcp import Client, StdioServerParameters
    env = {"ALEX_PLANNER_URL": app.url, "ALEX_MCP_CLIENT": "stdio test",
           "ALEX_PLANNER_CONFIG_DIR": str(app.cfg / "unused")}
    if os.environ.get("PYTHONPATH"):
        env["PYTHONPATH"] = os.environ["PYTHONPATH"]
    args = python_args([str(ROOT / "mcp_server.py")])
    params = StdioServerParameters(command=sys.executable, args=args, env=env, cwd=str(ROOT))

    async def run():
        async with Client(params) as c:
            names = {t.name for t in (await c.list_tools()).tools}
            assert "preview_changes" in names and [n for n in names if "garmin" in n] == ["push_to_garmin"]
            ov = json.loads((await c.call_tool("get_overview", {})).content[0].text)
            assert ov["counts"]["workouts"] == 4
            p = json.loads((await c.call_tool("preview_changes", {"label": "Easy week", "ops": [
                {"op": "scale_km", "from": "2026-11-23", "to": "2026-11-29", "factor": 0.8}]})).content[0].text)
            assert p["can_apply"], p
            a = json.loads((await c.call_tool("apply_changes", {"preview_id": p["preview_id"]})).content[0].text)
            assert a["change"]["label"] == "Claude: Easy week"
            u = json.loads((await c.call_tool("undo_last_ai_change", {})).content[0].text)
            assert u["undone"]["label"] == "Claude: Easy week"
    run_async(run)
    rows = app.http("GET", "/api/changes").json()["changes"]
    assert rows[0]["by"] == "ai" and rows[0]["undone"] is True


# ----------------------------------------------------------------------------- starting the app
class FakeStarter:
    def __init__(self, on_launch):
        self.tried, self.launched, self.stopped, self.on_launch = False, 0, 0, on_launch

    def launch(self):
        self.launched += 1
        self.on_launch()
        return None

    def stop(self, proc):
        self.stopped += 1


def test_the_app_is_started_once_and_says_so(app):
    from alex.mcp_server import Planner, PlannerError
    up = {"url": None}
    starter = FakeStarter(lambda: up.update(url=app.url))
    p = Planner(None, starter=starter, probe=lambda: up["url"], client="tests", today=lambda: TODAY)
    p.fixed_url = None
    ov = p.get_overview()
    assert starter.launched == 1 and "Started The ALEX Planner in the background" in ov["notice"]
    assert "notice" not in p.get_overview()                                     # said once
    up["url"] = None                                                            # the app was closed
    p.base = None
    with pytest.raises(PlannerError, match="isn't running"):
        p.get_overview()
    assert starter.launched == 1                                                # once per MCP session


def test_with_ai_access_off_the_app_it_started_isnt_left_running(app):
    """Fix pack 2 (m8): the server started the app (lock taken, freeze run) and only then met the first 403. It stops
    the app it started when AI access is Off, and says so; Read only starts as before."""
    from alex.mcp_server import Planner, PlannerError
    assert app.http("PUT", "/api/ai-access", {"mode": "off"}).status_code == 200
    up = {"url": None}
    starter = FakeStarter(lambda: up.update(url=app.url))
    p = Planner(None, starter=starter, probe=lambda: up["url"], client="tests", today=lambda: TODAY)
    p.fixed_url = None
    with pytest.raises(PlannerError, match="AI access is off") as e:
        p.get_overview()
    assert "wasn't left running" in str(e.value) and starter.launched == 1 and starter.stopped == 1
    assert app.http("PUT", "/api/ai-access", {"mode": "read"}).status_code == 200
    up["url"] = None
    starter = FakeStarter(lambda: up.update(url=app.url))
    p = Planner(None, starter=starter, probe=lambda: up["url"], client="tests", today=lambda: TODAY)
    p.fixed_url = None
    assert "Started" in p.get_overview()["notice"] and starter.stopped == 0


def test_an_app_already_running_with_ai_access_off_is_never_stopped(app):
    from alex.mcp_server import Planner, PlannerError
    assert app.http("PUT", "/api/ai-access", {"mode": "off"}).status_code == 200
    starter = FakeStarter(lambda: None)
    p = Planner(None, starter=starter, probe=lambda: app.url, client="tests")
    p.fixed_url = None
    with pytest.raises(PlannerError, match="off"):
        p.list_sets()
    assert starter.launched == 0 and starter.stopped == 0


def test_no_start_on_a_first_run(tmp_path, monkeypatch):
    from alex import mcp_server
    from alex.mcp_server import Planner, PlannerError
    first = LiveApp(tmp_path / "first", workspace=False)
    try:
        up = {"url": None}
        starter = FakeStarter(lambda: up.update(url=first.url))
        p = Planner(None, starter=starter, probe=lambda: up["url"], client="tests")
        p.fixed_url = None
        with pytest.raises(PlannerError, match="finish the welcome page"):
            p.get_overview()
        assert starter.stopped == 1
    finally:
        first.stop()
    monkeypatch.setattr(mcp_server, "START_WAIT", 0.5)
    p = Planner(None, starter=FakeStarter(lambda: None), probe=lambda: None, client="tests")
    p.fixed_url = None
    with pytest.raises(PlannerError, match="didn't start"):
        p.list_sets()


# ----------------------------------------------------------------------------- static checks (D-W271, D-W277)
SRC = ROOT / "alex" / "mcp_server.py"


def test_the_server_never_imports_the_store_the_state_or_the_api():
    tree = ast.parse(SRC.read_text(encoding="utf-8"))
    names = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            names |= {a.name for a in node.names}
        elif isinstance(node, ast.ImportFrom):
            names.add(node.module or "")
            names |= {f"{node.module}.{a.name}" for a in node.names}
    assert not {n for n in names if n.startswith(("alex.store", "alex.appstate", "alex.api"))}
    code = ("import sys; sys.path.insert(0, sys.argv[1]); import alex.mcp_server as m; "
            "m.build_server(m.Planner('http://127.0.0.1:9')); "
            "print(sorted(x for x in sys.modules if x in ('alex.store', 'alex.appstate', 'alex.api', 'alex.ops', "
            "'alex.batch')))")
    out = subprocess.run([sys.executable, *python_args(["-c", code, str(ROOT)])], capture_output=True, text=True,
                         timeout=120, env={**os.environ})
    assert out.returncode == 0, out.stderr
    assert out.stdout.strip() == "[]"


def test_every_path_the_server_builds_is_on_the_allow_list():
    from alex.mcp_server import ALLOWED, _path_allowed
    tree = ast.parse(SRC.read_text(encoding="utf-8"))
    skip = set()                                        # the allow list itself, and the pieces of f-strings
    for node in ast.walk(tree):
        if isinstance(node, (ast.Assign, ast.AnnAssign)) and "ALLOWED" in ast.unparse(node).split("=")[0]:
            skip |= {id(n) for n in ast.walk(node)}
        if isinstance(node, ast.JoinedStr):
            skip |= {id(n) for n in node.values}
    paths = set()
    for node in ast.walk(tree):
        if id(node) in skip:
            continue
        if isinstance(node, ast.Constant) and isinstance(node.value, str) and node.value.startswith("/api/"):
            paths.add(node.value)
        elif isinstance(node, ast.JoinedStr):
            text = "".join("x" if isinstance(v, ast.FormattedValue) else v.value for v in node.values)
            if text.startswith("/api/"):
                paths.add(text)
    assert len(paths) > 20, paths
    import re
    for path in paths:
        assert any(re.fullmatch(rx, path) for _m, rx in ALLOWED), path
    for method, path in (("POST", "/api/garmin/push"), ("POST", "/api/garmin/dry-run"), ("POST", "/api/garmin/login"),
                         ("GET", "/api/garmin/library"), ("GET", "/api/athletes"), ("POST", "/api/athletes/a-1/open"),
                         ("GET", "/api/backups"), ("POST", "/api/backups/x/restore"), ("POST", "/api/lock/take-over"),
                         ("POST", "/api/workspace/reload"), ("PUT", "/api/profile"), ("PUT", "/api/settings"),
                         ("PUT", "/api/ai-access"), ("POST", "/api/setup/data-folder"), ("GET", "/api/workspace"),
                         ("PUT", "/api/calendar/c_1"), ("POST", "/api/redo"), ("POST", "/api/calendar/c_1/unfreeze")):
        assert not _path_allowed(method, path), (method, path)


def test_the_push_is_the_only_garmin_tool():
    from alex.mcp_server import TOOLS
    assert [t for t in TOOLS if "garmin" in t] == ["push_to_garmin"]                    # D-W380
    assert {"get_planned_vs_done", "get_activities", "get_activity"} <= set(TOOLS)      # QoL-22 add-on (D-W280)


def test_the_root_shim():
    text = (ROOT / "mcp_server.py").read_text(encoding="utf-8")
    assert "from alex.mcp_server import main" in text and Path(ROOT / "mcp_server.py").is_file()


def test_no_text_calls_the_user_by_a_name():
    """The app is anyone's. Every text an AI or a user reads says "the user"; the product's name, the header and comments may
    keep theirs."""
    import ast
    import re
    from pathlib import Path
    from alex import mcp_server
    assert mcp_server.INSTRUCTIONS.startswith("The ALEX Planner is the user's training plan")
    found = []
    for f in Path(mcp_server.__file__).parent.rglob("*.py"):
        tree = ast.parse(f.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if isinstance(node, (ast.Module, ast.ClassDef, ast.FunctionDef)):
                tool = f.name == "mcp_server.py" and isinstance(node, ast.FunctionDef)      # a tool's docstring is sent
                if ast.get_docstring(node) and not tool:
                    node.body[0].value.value = ""
        found += [f"{f.name}:{n.lineno}" for n in ast.walk(tree) if isinstance(n, ast.Constant) and isinstance(n.value, str)
                  and re.search(r"(?<![-\w])Alex\b", n.value)]
    assert not found
