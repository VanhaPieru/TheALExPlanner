import os
import sys
from pathlib import Path

TESTS = Path(__file__).resolve().parent
ROOT = TESTS.parent
for p in (str(ROOT), str(TESTS)):
    if p not in sys.path:
        sys.path.insert(0, p)

# QoL-23 safety net, before anything can touch keyring: its default backend would be the real Windows Credential
# Manager. The null backend stands in until the autouse fixture below installs an in-memory one for each test.
os.environ["PYTHON_KEYRING_BACKEND"] = "keyring.backends.null.Keyring"

import site  # noqa: E402

import pytest  # noqa: E402

#: The libraries installed for the user live under the real %APPDATA% on Windows; a test that starts Python in a
#: subprocess with the throw-away APPDATA below still finds them through PYTHONPATH (read only).
_USER_SITE = site.getusersitepackages() if site.ENABLE_USER_SITE else ""


class MemoryKeyring:
    """An in-memory password store (keyring's pluggable backend interface): the tests never reach the real one."""

    def __init__(self):
        self.store = {}

    def get_password(self, service, username):
        return self.store.get((service, username))

    def set_password(self, service, username, password):
        self.store[(service, username)] = password

    def delete_password(self, service, username):
        if (service, username) not in self.store:
            import keyring.errors
            raise keyring.errors.PasswordDeleteError("no such password")
        del self.store[(service, username)]


def _memory_backend():
    """MemoryKeyring as a real ``keyring.backend.KeyringBackend`` subclass (made once; keyring may be missing)."""
    global _MEMORY_CLASS
    try:
        return _MEMORY_CLASS
    except NameError:
        pass
    try:
        import keyring.backend
    except ImportError:
        _MEMORY_CLASS = None
        return None
    _MEMORY_CLASS = type("MemoryKeyring", (MemoryKeyring, keyring.backend.KeyringBackend),
                         {"priority": 1, "__init__": lambda self: MemoryKeyring.__init__(self)})
    return _MEMORY_CLASS


#: Where each test's user folders live (the guard test checks every user path resolves inside it).
USER_ROOT_ATTR = "alex_user_root"


@pytest.fixture(autouse=True)
def isolated_user(tmp_path_factory, request):
    """QoL-23, tests/README.md#rules: every test runs as a throw-away user. The per-user config
    (``ALEX_PLANNER_CONFIG_DIR``), the home folder (``HOME``, ``USERPROFILE``) and ``APPDATA`` point into a temp folder,
    the development token folder and the library's ``GARMINTOKENS`` are unset, and keyring talks to an in-memory store.
    Tests that set their own config or token folder (monkeypatch) still win. Never the user's ``%APPDATA%\\ALEX
    Planner``, home folder or Credential Manager. A MonkeyPatch of its own, so a test's ``monkeypatch.undo()`` can't
    bring the real folders back."""
    mp = pytest.MonkeyPatch()
    try:
        yield from _isolate(tmp_path_factory, mp, request)
    finally:
        mp.undo()


def _isolate(tmp_path_factory, monkeypatch, request):
    root = tmp_path_factory.mktemp("user")
    for name, sub in (("ALEX_PLANNER_CONFIG_DIR", "config"), ("HOME", "home"), ("USERPROFILE", "home"),
                      ("APPDATA", "appdata"), ("XDG_CONFIG_HOME", "xdg")):
        (root / sub).mkdir(exist_ok=True)
        monkeypatch.setenv(name, str(root / sub))
    for name in ("ALEX_GARMIN_TOKENSTORE", "GARMINTOKENS", "OneDrive", "OneDriveCommercial", "OneDriveConsumer"):
        monkeypatch.delenv(name, raising=False)
    if _USER_SITE and os.path.isdir(_USER_SITE):
        parts = [p for p in os.environ.get("PYTHONPATH", "").split(os.pathsep) if p]
        if _USER_SITE not in parts:
            monkeypatch.setenv("PYTHONPATH", os.pathsep.join(parts + [_USER_SITE]))
    cls = _memory_backend()
    if cls is not None:
        import keyring
        previous = keyring.get_keyring()
        backend = cls()
        keyring.set_keyring(backend)
        request.node.alex_keyring = backend
    request.node.alex_user_root = root
    yield root
    if cls is not None:
        keyring.set_keyring(previous)


class RealExerciseFetch(BaseException):
    """Raised by the guard. A BaseException, so the app's ``except Exception`` can't hide it."""


@pytest.fixture(autouse=True)
def no_real_exercise_list(monkeypatch):
    """WP17 M2a: a test never reads Garmin's exercise list from Garmin's website. The environment variable switches the
    reader off (subprocesses included), and an HTTPS connection of the standard library to garmin.com fails the test.
    The same for the update check and api.github.com (``alex/updates.py``).
    Tests give ``garmin_exercises.read`` a made-up list (``FakeExerciseList``)."""
    import http.client
    hits = []
    real_connect = http.client.HTTPSConnection.connect

    def guarded_connect(self, *args, **kwargs):
        host = (getattr(self, "_tunnel_host", None) or self.host or "").lower()
        if host in ("garmin.com", "api.github.com") or host.endswith(".garmin.com"):
            hits.append(host)
            raise RealExerciseFetch(f"a test tried to reach {host} for real")
        return real_connect(self, *args, **kwargs)

    monkeypatch.setenv("ALEX_PLANNER_NO_EXERCISE_FETCH", "1")
    monkeypatch.setenv("ALEX_PLANNER_NO_UPDATE_CHECK", "1")
    monkeypatch.setattr(http.client.HTTPSConnection, "connect", guarded_connect)
    yield
    if hits:
        pytest.fail(f"real call(s) to Garmin's website or GitHub in this test: {hits}", pytrace=False)


#: QoL-21: the hosts of Google's sign-in and Calendar API; a test never reaches them (``no_real_google``).
GOOGLE_HOSTS = ("googleapis.com", "accounts.google.com", "oauth2.googleapis.com", "www.googleapis.com")


class RealGoogleCall(BaseException):
    """Raised by the guard. A BaseException, so the app's ``except Exception`` / ``RequestException`` can't hide it."""


@pytest.fixture(autouse=True)
def no_real_google(request):
    """QoL-21 (sync.md#google-calendar): any real HTTP request to Google through ``requests`` fails the test, even when
    the code under test swallows the error. Tests use ``tests/fakes.py`` ``FakeGoogle`` as the transport instead."""
    try:
        import requests.adapters
    except ImportError:                         # pragma: no cover - requests is a run dependency
        yield
        return
    from urllib.parse import urlsplit
    hits = []
    real_send = requests.adapters.HTTPAdapter.send

    def guarded_send(self, req, *args, **kwargs):
        host = (urlsplit(req.url).hostname or "").lower()
        if any(host == h or host.endswith("." + h) for h in GOOGLE_HOSTS):
            hits.append(req.url.split("?")[0])
            raise RealGoogleCall(f"a test tried to reach Google for real: {req.method} {hits[-1]}")
        return real_send(self, req, *args, **kwargs)

    mp = pytest.MonkeyPatch()
    mp.setattr(requests.adapters.HTTPAdapter, "send", guarded_send)
    try:
        yield hits
    finally:
        mp.undo()
    if hits:
        pytest.fail(f"real Google call(s) in this test: {hits}", pytrace=False)


class Clock:
    """A settable local clock for the app state (the freeze pass and "today" follow it)."""

    def __init__(self, now):
        self.now = now

    def __call__(self):
        return self.now

    def set(self, y, mo, d, h=9, mi=30):
        import datetime as dt
        self.now = dt.datetime(y, mo, d, h, mi, 0)


class Env:
    """One API instance over a throw-away config folder and data folder (never the user's real ones)."""

    def __init__(self, client, state, folder, clock, tmp):
        self.client, self.state, self.folder, self.clock, self.tmp = client, state, folder, clock, tmp

    def get(self, path, **kw):
        return self.client.get(path, **kw)

    def post(self, path, json=None, **kw):
        return self.client.post(path, json=json, **kw)

    def put(self, path, json=None, **kw):
        return self.client.put(path, json=json, **kw)

    def delete(self, path, **kw):
        return self.client.delete(path, **kw)

    def ws(self):
        return self.client.get("/api/workspace").json()["workspace"]

    def etag(self):
        return self.client.get("/api/workspace").json()["etag"]

    def calendar(self, **params):
        return self.client.get("/api/calendar", params=params).json()

    def free_dates(self, start, n=1):
        """The first ``n`` dates on or after ``start`` (ISO) with no calendar entry."""
        import datetime as dt
        taken = {e["date"] for e in self.calendar()}
        d, out = dt.date.fromisoformat(start), []
        while len(out) < n:
            if d.isoformat() not in taken:
                out.append(d.isoformat())
            d += dt.timedelta(days=1)
        return out

    def enable(self, *sports):
        """Tick ``sports`` in Profile > Sports, after the ones already ticked; returns the answered profile."""
        prof = self.get("/api/profile").json()
        r = self.put("/api/profile", {**prof, "sports": (prof.get("sports") or ["run"]) + list(sports)})
        assert r.status_code == 200, r.text
        return r.json()

    def instances(self):
        return {i["plan_name"]: i["instance"] for i in self.client.get("/api/calendar/instances").json()}

    def file_bytes(self):
        return (self.folder / "workspace.json").read_bytes()


@pytest.fixture
def clock():
    import datetime as dt
    return Clock(dt.datetime(2026, 10, 22, 9, 30, 0))


#: The app's own origin as the test client sends it (Host 127.0.0.1:8000; the server refuses any other Host, D-W75).
BASE_URL = "http://127.0.0.1:8000"
#: The sample season, tracked: a made-up runner's calendar and three plans, written by ``dev/sample_season.py``
#: (tests/README.md#the-sample-season). ``env``, ``make_env`` and the browser tests run on a copy of it.
SAMPLE_WORKSPACE = TESTS / "fixtures" / "workspace_sample.json"
#: What is in it.
SAMPLE_DAYS = 183               # calendar entries
SAMPLE_MARATHON_DAYS = 73       # the days of its marathon plan
#: A real season and its reference output, for a second check. Git-ignored: only their owner has them
#: (tests/README.md#private-data), and one test uses them (test_golden_workspace.py).
PRIVATE_WORKSPACE = TESTS / "fixtures" / "workspace_private.json"
PRIVATE_GOLDEN = TESTS / "golden"


def pytest_configure(config):
    config.addinivalue_line("markers", "slow: browser (Playwright) tests; the quick tier skips them: pytest -m \"not slow\"")
    config.addinivalue_line("markers", "screenshots: browser flows that only save screenshots; run only with "
                                       "ALEX_SCREENSHOTS set (python dev/screenshots.py <folder>)")


def pytest_addoption(parser):
    parser.addoption("--part", metavar="K/N", help="run one of N equal parts of the chosen tests (GitHub's machines share them)")


def part_of(items, part):
    """Every Nth item from the Kth on, for "K/N": each item is in exactly one of the N parts."""
    k, n = (int(x) for x in part.split("/"))
    if not 1 <= k <= n:
        raise pytest.UsageError(f"--part {part}: use 1/{n} to {n}/{n}")
    return items[k - 1::n]


@pytest.hookimpl(wrapper=True)
def pytest_collection_modifyitems(config, items):
    for item in items:                          # the browser tests are about half the run's time
        if item.fspath.basename.startswith("test_web_e2e"):
            item.add_marker(pytest.mark.slow)
    if not os.environ.get("ALEX_SCREENSHOTS"):          # screenshot-only flows: left out of a normal run
        shots = [i for i in items if i.get_closest_marker("screenshots")]
        if shots:
            config.hook.pytest_deselected(items=shots)
            items[:] = [i for i in items if not i.get_closest_marker("screenshots")]
    result = yield                              # -m and -k leave out theirs here, so the parts are equal
    if config.getoption("part"):
        mine = part_of(items, config.getoption("part"))
        kept = set(mine)
        config.hook.pytest_deselected(items=[i for i in items if i not in kept])
        items[:] = mine
    return result


def sample_workspace():
    """The sample season as a model workspace (a fresh one each call)."""
    from alex import model as M
    ws, _data, _steps = M.parse_workspace(SAMPLE_WORKSPACE.read_bytes())
    return ws


@pytest.fixture(scope="session")
def template_folder(tmp_path_factory):
    """The sample season as a data folder, laid out as the store creates one; tests copy it."""
    from alex import model as M
    folder = tmp_path_factory.mktemp("template_data")
    raw = SAMPLE_WORKSPACE.read_bytes()
    _ws, data, steps = M.parse_workspace(raw)
    if steps:                                   # an older schema: saved migrated, so no env starts with a migration backup
        raw = M.dumps(data).encode("utf-8")
    (folder / "workspace.json").write_bytes(raw)
    for sub in ("backups", "exports"):
        (folder / sub).mkdir()
    return folder


@pytest.fixture
def make_env(tmp_path, clock, request):
    """``make_env(imported=True)`` -> Env. A copy of the shared data folder (``template_folder``, or an empty one, or
    ``folder``) opened by a fresh app state with its own config folder, a fake clock and seeded random ids. The shared
    folder is only asked for when it is copied."""
    pytest.importorskip("fastapi")
    pytest.importorskip("httpx")
    import random
    import shutil
    import warnings
    from fastapi.testclient import TestClient
    from alex.api import create_app
    from alex.appstate import AppState

    made = []

    def factory(imported=True, name="data", host="PC-A", session=None, folder=None):
        if folder is None:
            folder = tmp_path / name
            if imported:
                shutil.copytree(request.getfixturevalue("template_folder"), folder)
        state = AppState(cfg_dir=tmp_path / f"cfg_{name}_{host}", clock=clock, rng=random.Random(11), host=host,
                         session=session or f"s-{host}")
        if imported or folder.exists():
            state.open_folder(folder, remember=False)
        with warnings.catch_warnings():
            warnings.simplefilter("ignore")
            client = TestClient(create_app(state), base_url=BASE_URL)
        made.append(state)
        return Env(client, state, Path(folder), clock, tmp_path)

    yield factory
    for st in made:
        st.close()


@pytest.fixture
def env(make_env):
    return make_env()


#: The small fixture workspace, with a bit of everything: a plan applied (pi_01), a frozen pushed day on Nov 1, 2026
#: (c_3k9x2m) and an unfrozen one on Nov 25 (c_q1w2e3).
WPD_FIXTURE = TESTS / "fixtures" / "workspace_wpd.json"


def wpd_data():
    """``workspace_wpd.json`` as a dict (a fresh copy each call)."""
    import json
    return json.loads(WPD_FIXTURE.read_text(encoding="utf-8"))


@pytest.fixture
def wpd_env(make_env, tmp_path):
    """An Env over a copy of ``workspace_wpd.json`` (the conftest clock, Oct 22, 2026)."""
    from alex.store import Store
    folder = tmp_path / "wpd_data"
    Store(folder).create(wpd_data())
    return make_env(folder=folder, name="wpd")


@pytest.fixture(scope="session")
def browser():
    """One browser for the whole run (per xdist worker), shared by every end-to-end test file: Playwright's own
    Chromium, or the PC's Chrome or Edge when it isn't installed. Each test opens its own context (``Page``). Skipped
    cleanly without Playwright or a browser (the run then ends with the "browser tests skipped" warning below)."""
    sync_api = pytest.importorskip("playwright.sync_api", reason="Playwright is not installed (test-only)")
    try:
        pw = sync_api.sync_playwright().start()
    except Exception as e:                      # pragma: no cover - environment
        pytest.skip(f"Playwright can't start: {e}")
    b, first_error = None, None
    for opts in ({}, {"channel": "chrome"}, {"channel": "msedge"}):
        try:
            b = pw.chromium.launch(**opts)
            break
        except Exception as e:                  # pragma: no cover - that browser isn't there
            first_error = first_error or e
    if b is None:                               # pragma: no cover
        pw.stop()
        pytest.skip(f"Chromium for Playwright is not installed: {first_error}")
    _survive_a_stale_handler_error(b, sync_api.Error)
    yield b
    b.close()
    pw.stop()


_STALE_HANDLER_ERROR = "Response has been disposed"


def _survive_a_stale_handler_error(browser, error_class):
    """Make ``browser.new_context`` retry once on Playwright's "Response has been disposed", and on nothing else.

    Cause (the intermittent "Browser.new_context: Response has been disposed" under ``-n auto``, a different test each
    time, never alone): a test's ``route`` handler that does ``route.fetch()`` and then ``resp.json()`` can still be
    reading the body when its context is closed (the test ended or navigated away); the body read then raises exactly
    that message inside the handler. Playwright's sync API stores an error raised in an event listener on the connection
    and throws it at the NEXT API call (``_connection._error``, "replicates an unhandled rejection"). The connection is
    this worker's one shared browser, so that call is the following test's first ``browser.new_context()``. The error is
    thrown before anything is sent and is cleared when thrown, so the second call is clean: the stale error belongs to
    the test that has already ended, not to this one. Any other message is raised as before."""
    real = browser.new_context

    def new_context(*args, **kwargs):
        try:
            return real(*args, **kwargs)
        except error_class as e:
            if _STALE_HANDLER_ERROR not in str(e):
                raise
        return real(*args, **kwargs)
    browser.new_context = new_context


@pytest.fixture(autouse=True)
def _every_test_gets_fresh_browser_contexts(request):
    """The browser is shared per worker, but nothing else is: a test that leaves a context open (it failed or timed out
    before its ``finally``) must not leak cookies, storage, route handlers or a busy renderer into the next one. After
    each test that used the browser, every context still open is closed."""
    yield
    if "browser" not in request.fixturenames:
        return
    try:
        b = request.getfixturevalue("browser")
        for ctx in list(b.contexts):
            ctx.close()
    except Exception:                           # pragma: no cover - the browser is gone: the next test starts a new one
        pass


_BROWSER_SKIP = ("Playwright", "Chromium")


def pytest_terminal_summary(terminalreporter, exitstatus, config):
    """Say it loudly when the browser tests were skipped (WP16 3a): a green run without them has no UI coverage.
    Works with -n auto (the reports reach the controller). A run that deselects them (-m "not slow") says nothing."""
    skipped = terminalreporter.stats.get("skipped", [])
    reasons = []
    for rep in skipped:
        lr = rep.longrepr
        reason = lr[2] if isinstance(lr, tuple) and len(lr) == 3 else str(lr or "")
        if any(k in reason for k in _BROWSER_SKIP):
            reasons.append(reason.removeprefix("Skipped: "))
    if not reasons:
        return
    first = sorted(set(reasons), key=reasons.index)[0].splitlines()[0][:200]
    terminalreporter.section("browser tests skipped", sep="!", yellow=True, bold=True)
    terminalreporter.line(f"{len(reasons)} browser test(s) were SKIPPED, so this run did not check the web UI.",
                          yellow=True, bold=True)
    terminalreporter.line(f"Reason: {first}")
    terminalreporter.line("Fix: python -m playwright install chromium --only-shell   (then run the tests again)")
