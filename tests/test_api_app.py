"""WP4: the served pages, localhost-only, app.py and the launchers, the pinned requirements.

Nothing here touches the user's real data folder, config folder or Garmin: every test has its own folders (the config
folder is passed in, or set with ALEX_PLANNER_CONFIG_DIR for a subprocess)."""
import json
import os
import re
import socket
import subprocess
import sys
import time

import pytest

pytest.importorskip("fastapi")
pytest.importorskip("httpx")

from conftest import BASE_URL, ROOT  # noqa: E402


# ----------------------------------------------------------------------------- pages and localhost-only
def web_app(make_env, tmp_path, files=None, **kw):
    """A TestClient over a state with its own web folder (so the test doesn't depend on what WP5 puts in web/)."""
    import warnings
    from fastapi.testclient import TestClient
    from alex.api import create_app
    env = make_env(**kw)
    web = tmp_path / "web_test"
    web.mkdir(exist_ok=True)
    for name, content in (files or {}).items():
        (web / name).write_text(content, encoding="utf-8")
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")
        return env, TestClient(create_app(env.state, web_dir=web), base_url="http://127.0.0.1:8000")


def test_the_front_page_is_the_setup_page_until_there_is_a_workspace(make_env, tmp_path):
    env, client = web_app(make_env, tmp_path, imported=False, name="pages", folder=None)
    r = client.get("/")
    assert r.status_code == 200 and "Set up The ALEX Planner" in r.text and r.headers["cache-control"] == "no-cache"
    assert client.get("/setup").text == r.text


def test_placeholder_page_without_a_front_end_and_no_cdn(make_env, tmp_path):
    env, client = web_app(make_env, tmp_path)
    r = client.get("/")
    assert r.status_code == 200 and "The ALEX Planner" in r.text and 'href="/docs"' in r.text
    external = re.findall(r"""(?:src|href|action)\s*=\s*["'](https?:)?//""", r.text) + re.findall(r"url\(\s*['\"]?https?:", r.text)
    assert external == [], "no CDN or external resource at runtime"
    assert "cdn" not in r.text.lower() and "googleapis" not in r.text.lower()
    setup = client.get("/setup").text
    assert not re.findall(r"""(?:src|href)\s*=\s*["']https?://""", setup)
    assert client.get("/docs").status_code == 200 and client.get("/openapi.json").status_code == 200


def test_the_front_end_is_served_from_web_when_it_exists(make_env, tmp_path):
    files = {"index.html": "<!doctype html><title>Real UI</title>", "app.js": "console.log(1)"}
    env, client = web_app(make_env, tmp_path, files)
    r = client.get("/")
    assert r.status_code == 200 and "Real UI" in r.text
    js = client.get("/app.js")
    assert js.status_code == 200 and js.text == "console.log(1)" and js.headers["cache-control"] == "no-cache"
    assert client.get("/missing.js").status_code == 404 and client.get("/missing.js").json()["issues"] == []
    assert client.get("/api/settings").status_code == 200                      # the API wins over the static mount
    assert client.get("/%2e%2e/%2e%2e/alex/api.py").status_code in (400, 404)  # no path traversal out of web/


def test_the_real_web_folder_serves_its_files_without_a_cdn(env):
    r = env.get("/i18n/en.json")
    assert r.status_code == 200 and json.loads(r.text)["app.name"] == "The ALEX Planner"
    index = ROOT / "web" / "index.html"
    if index.exists():
        html = index.read_text(encoding="utf-8")
        assert not re.findall(r"""(?:src|href)\s*=\s*["']https?://""", html), "no CDN at runtime"
        assert "Set up The ALEX Planner" not in env.get("/").text


def test_only_localhost_may_talk_to_the_api(env):
    bad = env.client.get("/api/settings", headers={"Host": "evil.example.com"})
    assert bad.status_code == 400 and bad.json() == {"error": "this app only answers on 127.0.0.1", "issues": [],
                                                     "code": "request.local_only", "params": {}}       # QoL-17
    assert env.client.get("/api/settings", headers={"Host": "127.0.0.1:8000"}).status_code == 200
    assert env.client.get("/api/settings", headers={"Host": "localhost:8000"}).status_code == 200
    assert env.client.get("/api/settings", headers={"Host": "[::1]:8000"}).status_code == 200
    s = env.get("/api/settings").json()
    cross = env.client.put("/api/settings", json={**s, "workspace_name": "pwned"}, headers={"Origin": "https://evil.example.com"})
    assert cross.status_code == 403 and env.get("/api/settings").json()["workspace_name"] != "pwned"
    same = env.client.put("/api/settings", json={**s, "workspace_name": "ok"}, headers={"Origin": "http://127.0.0.1:8000"})
    assert same.status_code == 200
    assert env.client.get("/api/settings", headers={"Origin": "https://evil.example.com"}).status_code == 403   # a read can act too


SITE = {"Sec-Fetch-Site": "cross-site"}
LINK = {**SITE, "Sec-Fetch-Mode": "navigate", "Sec-Fetch-Dest": "document"}


@pytest.mark.parametrize("site", ["cross-site", "same-site"])
@pytest.mark.parametrize("method,path", [
    ("GET", "/api/garmin/estimates"), ("GET", "/api/garmin/backups"), ("HEAD", "/api/settings"), ("GET", "/api/setup"),
    ("OPTIONS", "/api/settings"), ("POST", "/api/garmin/dry-run"), ("GET", "/app.js")])
def test_another_site_gets_nothing_whatever_the_method(env, monkeypatch, method, path, site):
    from alex import garmin_sync
    monkeypatch.setattr(garmin_sync, "read_estimates", lambda *a, **k: pytest.fail("Garmin was called"))
    img = {"Sec-Fetch-Site": site, "Sec-Fetch-Mode": "no-cors", "Sec-Fetch-Dest": "image"}
    for headers in (img, {**img, "Sec-Fetch-Mode": "navigate", "Sec-Fetch-Dest": "document"},
                    {"Origin": "https://evil.example.com"}, {"Origin": "null"}):
        assert env.client.request(method, path, headers=headers).status_code == 403, headers


def test_a_link_a_bookmark_and_googles_redirect_open_the_app(env):
    for path in ("/", "/docs", "/setup"):
        for headers in (LINK, {**LINK, "Sec-Fetch-Site": "none"}, {**LINK, "Sec-Fetch-Site": "same-origin"}, {}):
            assert env.client.get(path, headers=headers).status_code == 200, (path, headers)
    r = env.client.get("/api/google/callback?state=x&code=y", headers=LINK)
    assert r.status_code == 400 and "text/html" in r.headers["content-type"]               # its own page: no such login
    assert env.client.get("/", headers={**LINK, "Sec-Fetch-Dest": "iframe"}).status_code == 403
    own = {"Sec-Fetch-Site": "same-origin", "Sec-Fetch-Mode": "cors", "Sec-Fetch-Dest": "empty"}
    assert env.client.get("/api/settings", headers=own).status_code == 200                 # the app's own page
    assert env.client.get("/api/setup").status_code == 200                                 # the launcher, a script
    assert env.client.get("/api/settings", headers={"X-Alex-Client": "mcp; x"}).status_code == 200


def test_no_page_may_show_the_app_in_a_frame(env):
    for path in ("/", "/docs", "/setup", "/api/settings", "/api/nothing"):
        h = env.client.get(path).headers
        assert h["x-frame-options"] == "DENY" and h["content-security-policy"] == "frame-ancestors 'none'", path


@pytest.mark.parametrize("folder", ["\\\\nas.example\\share", "//nas.example/share", "\\\\?\\UNC\\nas.example\\share",
                                    " \\\\.\\pipe\\x", "\\/nas.example\\share"])
def test_a_network_folder_is_refused_before_it_is_opened(env, monkeypatch, folder):
    from alex import api
    real = type(api.FsPath("x")).is_dir

    def is_dir(self, *a, **k):
        assert "example" not in str(self) and "pipe" not in str(self), "opened"
        return real(self, *a, **k)
    monkeypatch.setattr(type(api.FsPath("x")), "is_dir", is_dir)
    r = env.client.get("/api/garmin/backups", params={"folder": folder})
    assert r.status_code == 422 and r.json()["code"] == "garmin.folder_on_network"


def test_hosts_and_origins_match_the_app_exactly(env):
    """Phase 1 fix pack (D-W75): no test-only host in production, and the Origin of a write is the app's own origin,
    port included (another local app on another port is another site)."""
    from alex.api import LOCAL_HOSTS
    assert "testserver" not in LOCAL_HOSTS
    assert env.client.get("/api/setup", headers={"Host": "testserver"}).status_code == 400
    s = env.get("/api/settings").json()
    for origin in ("http://localhost:3000", "http://127.0.0.1:9000", "null", "https://127.0.0.1:8000", "file://"):
        r = env.client.put("/api/settings", json={**s, "workspace_name": "x"}, headers={"Origin": origin})
        assert r.status_code == 403, origin
    r = env.client.post("/api/workspace/reload", headers={"Origin": "http://localhost:3000"})
    assert r.status_code == 403
    ok = env.client.put("/api/settings", json={**s, "workspace_name": "y"},
                        headers={"Host": "localhost:8000", "Origin": "http://localhost:8000"})
    assert ok.status_code == 200
    assert env.client.put("/api/settings", json=s).status_code == 200            # no Origin (curl, the tests): allowed


# ----------------------------------------------------------------------------- app.py
@pytest.fixture
def app_module():
    sys.path.insert(0, str(ROOT))
    import app
    return app


def free_port():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def test_port_helpers(app_module):
    p = free_port()
    assert app_module.port_free(p)
    with socket.socket() as s:
        s.bind(("127.0.0.1", p))
        s.listen()
        assert not app_module.port_free(p)
        assert app_module.pick_port(p, span=2) != p                          # skips the busy one
        assert app_module.main(["--no-browser", "--port", str(p)]) == 1        # asked for a busy port
        assert app_module.is_alex(p) is False                                # something else is listening there
    assert app_module.HOST == "127.0.0.1"


def start_app(tmp_path, port, extra=()):
    env = dict(os.environ, ALEX_PLANNER_CONFIG_DIR=str(tmp_path / "cfg"), PYTHONIOENCODING="utf-8")
    env["PYTHONPATH"] = os.pathsep.join(p for p in [os.environ.get("PYTHONPATH", ""), str(ROOT)] if p)
    proc = subprocess.Popen([sys.executable, str(ROOT / "app.py"), "--no-browser", "--port", str(port),
                             "--data-folder", str(tmp_path / "data"), *extra], cwd=str(tmp_path), env=env,
                            stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
    return proc


def wait_ready(app_module, port, proc, timeout=30):
    end = time.time() + timeout
    while time.time() < end:
        if proc.poll() is not None:
            raise AssertionError("app.py exited early:\n" + (proc.stdout.read() if proc.stdout else ""))
        if app_module.is_alex(port, timeout=0.5):
            return
        time.sleep(0.2)
    raise AssertionError("app.py did not start")


def test_app_py_starts_on_localhost_serves_docs_and_the_page_then_stops(app_module, tmp_path):
    pytest.importorskip("uvicorn")
    import httpx
    port = free_port()
    proc = start_app(tmp_path, port)
    try:
        wait_ready(app_module, port, proc)
        base = f"http://127.0.0.1:{port}"
        docs = httpx.get(base + "/docs", timeout=10)
        assert docs.status_code == 200 and "/openapi.json" in docs.text      # the offline docs page (D-W76)
        assert not re.findall(r"""(?:src|href)\s*=\s*["']https?://""", docs.text) and "cdn" not in docs.text.lower()
        page = httpx.get(base + "/", timeout=10)
        assert page.status_code == 200 and "text/html" in page.headers["content-type"]
        assert "ALEX Planner" in page.text                                  # the setup page: the folder has no workspace yet
        setup = httpx.get(base + "/api/setup", timeout=10).json()
        assert setup["app"] == "The ALEX Planner"
        assert os.path.samefile(setup["data_folder"], tmp_path / "data")
        assert httpx.get(base + "/openapi.json", timeout=10).json()["info"]["title"] == "The ALEX Planner"
        assert httpx.get(base + "/api/workspace", timeout=10).status_code == 404          # needs a workspace
        # a second start finds the running one
        assert app_module.running_instance(port, 1) == port
        # it only listens on 127.0.0.1
        assert socket.getaddrinfo("127.0.0.1", port)
        with socket.socket() as s:
            s.settimeout(1)
            assert s.connect_ex(("127.0.0.1", port)) == 0
        assert (tmp_path / "data" / "workspace.lock").exists()                                # the lock is held while running
        assert not (tmp_path / "cfg" / "config.json").exists(), "--data-folder is not remembered"
    finally:
        proc.terminate()
        try:
            proc.wait(timeout=15)
        except subprocess.TimeoutExpired:
            proc.kill()
    assert not (ROOT / "workspace.json").exists()


def test_app_py_first_run_without_a_data_folder_serves_the_setup_page(app_module, tmp_path):
    pytest.importorskip("uvicorn")
    import httpx
    port = free_port()
    env = dict(os.environ, ALEX_PLANNER_CONFIG_DIR=str(tmp_path / "cfg"))
    env["PYTHONPATH"] = os.pathsep.join(p for p in [os.environ.get("PYTHONPATH", ""), str(ROOT)] if p)
    proc = subprocess.Popen([sys.executable, str(ROOT / "app.py"), "--no-browser", "--port", str(port)], cwd=str(tmp_path),
                            env=env, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
    try:
        wait_ready(app_module, port, proc)
        base = f"http://127.0.0.1:{port}"
        assert httpx.get(base + "/api/setup", timeout=10).json()["needs_data_folder"] is True
        assert "Set up The ALEX Planner" in httpx.get(base + "/", timeout=10).text
        r = httpx.post(base + "/api/setup/data-folder", json={"path": str(tmp_path / "chosen"), "create_workspace": True},
                       timeout=10)
        assert r.status_code == 200 and r.json()["has_workspace"] is True
        cfg = json.loads((tmp_path / "cfg" / "config.json").read_text(encoding="utf-8"))
        assert [a["data_folder"] for a in cfg["athletes"]] == [str(tmp_path / "chosen")]   # QoL-23: the first athlete,
        assert (tmp_path / "chosen" / "workspace.json").exists()                           # in the test's own config
        # a workspace is open: other folders are added from the athlete menu, never here (QoL-23,
        # user-guide.md#start-and-the-data-folder)
        blind = httpx.post(base + "/api/setup/data-folder", json={"path": str(tmp_path / "other")}, timeout=10)
        assert blind.status_code == 409 and not (tmp_path / "other").exists()
        tag = httpx.get(base + "/api/workspace", timeout=10).json()["etag"]
        inside = httpx.post(base + "/api/setup/data-folder", json={"path": str(ROOT / "nope")}, headers={"If-Match": tag},
                            timeout=10)
        assert inside.status_code == 409 and not (ROOT / "nope").exists()
    finally:
        proc.terminate()
        try:
            proc.wait(timeout=15)
        except subprocess.TimeoutExpired:
            proc.kill()
    assert (tmp_path / "chosen" / "workspace.json").exists()


# ----------------------------------------------------------------------------- launchers and requirements
def test_windows_launcher():
    raw = (ROOT / "Start ALEX Planner.bat").read_bytes()
    assert b"\r\n" in raw and b"\n" not in raw.replace(b"\r\n", b""), "CRLF line endings (batch files need them)"
    text = raw.decode("ascii")                                                       # ASCII only: safe in any code page
    assert "%LOCALAPPDATA%\\ALEX Planner\\venv" in text and "ALEX_PLANNER_VENV" in text
    assert "-m venv" in text and "requirements.txt" in text and "app.py" in text and "%*" in text
    assert "sys.version_info >= (3, 12)" in text                                    # garminconnect needs 3.12
    venv_lines = [ln for ln in text.splitlines() if ln.startswith("set \"VENV=") or ln.startswith("set \"VPY=")]
    assert venv_lines and not any("%~dp0" in ln for ln in venv_lines), "the venv is outside the project folder"
    assert "admin" in text.lower()                                                   # documented: no admin rights needed
    assert not raw.startswith(b"\xef\xbb\xbf")


def test_macos_launcher():
    raw = (ROOT / "start.command").read_bytes()
    assert raw.startswith(b"#!/bin/bash\n") and b"\r" not in raw
    text = raw.decode("utf-8")
    assert "Library/Application Support/ALEX Planner/venv" in text and "ALEX_PLANNER_VENV" in text
    assert "-m venv" in text and "requirements.txt" in text and 'app.py "$@"' in text
    assert "chmod +x start.command" in text


def test_requirements_are_pinned():
    lines = [ln.split("#")[0].strip() for ln in (ROOT / "requirements.txt").read_text(encoding="utf-8").splitlines()]
    reqs = [ln for ln in lines if ln]
    assert {r.split("==")[0] for r in reqs} == {"fastapi", "uvicorn", "garminconnect",              # CONTRIBUTING.md
                                                "keyring", "cryptography",                          # + QoL-23 (D-W260)
                                                "mcp",                                              # + QoL-22 (D-W279)
                                                "requests"}                                         # + QoL-21 (D-W330)
    assert all(re.fullmatch(r"[A-Za-z0-9_.-]+==\d+(\.\d+)+", r) for r in reqs)
    dev = [ln.split("#")[0].strip() for ln in (ROOT / "requirements-dev.txt").read_text(encoding="utf-8").splitlines()]
    dev = [d for d in dev if d]
    assert "-r requirements.txt" in dev and {d.split("==")[0] for d in dev if not d.startswith("-")} == {
        "pytest", "httpx", "jsonschema", "playwright", "pytest-xdist"}                            # test-only (D-W78)
    for d in dev:
        assert d.startswith("-r") or re.fullmatch(r"[A-Za-z0-9_.-]+==\d+(\.\d+)+", d)


def test_the_project_folder_holds_no_personal_data():
    assert not (ROOT / "workspace.json").exists() and not (ROOT / "workspace.lock").exists()
    for name in ("backups", "exports", "venv", ".venv"):
        assert not (ROOT / name).exists(), name


# ----------------------------------------------------------------------------- the app version (wave 3a fix pack)
def test_the_app_version_is_semver_and_every_place_says_the_same(env):
    """alex.__version__ is the one version (D-W215): the API document, the setup status, a share file's app_version
    and the lock file all carry it."""
    from alex import __version__
    assert re.fullmatch(r"\d+\.\d+\.\d+", __version__), __version__
    assert env.get("/openapi.json").json()["info"]["version"] == __version__
    assert env.get("/api/setup").json()["version"] == __version__
    plan = env.get("/api/plans").json()[0]["id"]
    assert env.post("/api/exchange/export", {"plans": [plan]}).json()["app_version"] == __version__
    assert json.loads((env.folder / "workspace.lock").read_text(encoding="utf-8"))["app_version"] == __version__
