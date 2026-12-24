"""The update check (alex/updates.py, docs/user-guide.md#new-versions) against a made-up GitHub, and what a release needs
(dev/release.py)."""
import datetime as dt
import json
import re
import sys
import urllib.error

import pytest

import golden_lib as G
from alex import __version__, updates
from conftest import part_of

sys.path.insert(0, str(G.ROOT / "dev"))
import release  # noqa: E402

MAJOR, MINOR, PATCH = map(int, __version__.split("."))
NEXT = f"{MAJOR}.{MINOR + 1}.0"


class FakeGitHub:
    """Answers as api.github.com does for the latest release; ``answer`` may be a version, bytes, None or an error."""

    def __init__(self, answer=NEXT):
        self.answer, self.calls = answer, []

    def __call__(self, url):
        self.calls.append(url)
        if isinstance(self.answer, Exception):
            raise self.answer
        if self.answer is None or isinstance(self.answer, bytes):
            return self.answer
        return json.dumps({"tag_name": f"v{self.answer}", "html_url": "https://example.com/elsewhere"}).encode()


@pytest.fixture
def hub(env):
    env.state.update_fetch = FakeGitHub()
    return env.state.update_fetch


def check(env, **body):
    r = env.post("/api/updates/check", body)
    assert r.status_code == 200, r.text
    return r.json()


def write_cfg(env, name, text):
    env.state.cfg_dir.mkdir(parents=True, exist_ok=True)
    (env.state.cfg_dir / name).write_text(text, encoding="utf-8")


def later(env, **by):
    env.state.clock.now += dt.timedelta(**by)


def test_a_newer_release_is_told_with_its_page_on_github(env, hub):
    s = env.get("/api/updates").json()
    assert (s["enabled"], s["version"], s["latest"], s["newer"], s["due"]) == (True, __version__, None, False, True)
    assert hub.calls == []                                                          # reading the state asks nobody
    s = check(env, if_due=True)
    assert (s["latest"], s["newer"], s["failed"], s["due"]) == (NEXT, True, False, False)
    assert s["url"] == f"https://github.com/VanhaPieru/TheALEXPlanner/releases/tag/v{NEXT}"      # made here, not GitHub's html_url
    assert hub.calls == ["https://api.github.com/repos/VanhaPieru/TheALEXPlanner/releases/latest"]
    assert env.get("/api/updates").json() == s


def test_it_asks_once_a_day_and_the_button_asks_at_once(env, hub):
    check(env, if_due=True)
    later(env, hours=23)
    check(env, if_due=True)
    assert len(hub.calls) == 1
    check(env)
    assert len(hub.calls) == 2
    later(env, hours=24)
    check(env, if_due=True)
    assert len(hub.calls) == 3
    later(env, hours=-48)                                                    # the computer's clock was put back
    check(env, if_due=True)
    assert len(hub.calls) == 4


@pytest.mark.parametrize("version, newer", [(__version__, False), ("0.0.1", False), (f"{MAJOR}.{MINOR}.{PATCH + 1}", True),
                                            (f"{MAJOR}.{MINOR + 10}.0", True), (f"{MAJOR + 1}.0.0", True)])
def test_versions_compare_as_numbers(env, hub, version, newer):
    hub.answer = version
    assert check(env)["newer"] is newer


def test_no_release_yet_is_an_answer(env, hub):
    hub.answer = None
    s = check(env)
    assert (s["latest"], s["newer"], s["url"], s["failed"]) == (None, False, None, False) and s["checked_at"]


@pytest.mark.parametrize("answer", [OSError("no internet"), urllib.error.URLError("x"), b"<html>", b"[]", b"{}", b"\xff",
                                    b'{"tag_name": null}', b'{"tag_name": "v1.0.0/../../evil"}', b'{"tag_name": "nightly"}'])
def test_a_failed_check_keeps_the_last_answer_and_counts_for_the_day(env, hub, answer):
    before = check(env)
    later(env, days=2)
    hub.answer = answer
    s = check(env, if_due=True)
    assert s["failed"] and not s["due"] and (s["latest"], s["checked_at"]) == (NEXT, before["checked_at"])
    assert env.get("/api/updates").json()["failed"]
    check(env, if_due=True)
    assert len(hub.calls) == 2


def test_switched_off_it_never_asks_by_itself_and_the_choice_is_in_config_only(env, hub):
    plan = (env.folder / "workspace.json").read_bytes()
    env.put("/api/ai-access", {"mode": "read"})
    s = env.put("/api/updates", {"enabled": False}).json()
    assert not s["enabled"] and not s["due"]
    check(env, if_due=True)
    assert hub.calls == []
    cfg = json.loads((env.state.cfg_dir / "config.json").read_text(encoding="utf-8"))
    assert cfg["update_check"] == "off" and cfg["ai_access"] == "read"
    assert check(env)["newer"] and len(hub.calls) == 1                               # the user's own button still works
    assert env.put("/api/updates", {"enabled": True}).json()["enabled"]
    cfg = json.loads((env.state.cfg_dir / "config.json").read_text(encoding="utf-8"))
    assert "update_check" not in cfg and cfg["ai_access"] == "read"
    assert (env.folder / "workspace.json").read_bytes() == plan


def test_with_an_unreadable_config_it_does_not_ask_by_itself(env, hub):
    write_cfg(env, "config.json", "{")
    assert not env.get("/api/updates").json()["enabled"]
    check(env, if_due=True)
    assert hub.calls == []
    assert env.put("/api/updates", {"enabled": True}).status_code == 409


def test_a_failure_in_the_same_second_as_an_answer_is_still_a_failure(env, hub):
    check(env)
    hub.answer = OSError("no internet")
    assert check(env)["failed"] and env.get("/api/updates").json()["failed"]


@pytest.mark.parametrize("content", ["", "{", "[]", '{"tried_at": 5, "latest": ["x"]}'])
def test_a_damaged_cache_is_as_if_never_checked(env, hub, content):
    write_cfg(env, updates.CACHE_FILE, content)
    s = env.get("/api/updates").json()
    assert s["due"] and s["latest"] is None
    assert check(env, if_due=True)["newer"]


def test_the_request_names_nobody_and_stays_on_github(monkeypatch):
    with pytest.raises(OSError):                                                     # what every other test runs with
        updates.http_fetch(updates.LATEST_URL)
    monkeypatch.delenv(updates.NO_CHECK_ENV)
    seen = []

    class Opener:
        def open(self, request, timeout):
            seen.append(request)
            raise urllib.error.HTTPError(request.full_url, 404, "Not Found", None, None)
    monkeypatch.setattr(updates.urllib.request, "build_opener", lambda *a: Opener())
    assert updates.http_fetch(updates.LATEST_URL) is None
    assert {k.lower(): v for k, v in seen[0].header_items()} == {"user-agent": "update-check/1.0",
                                                                 "accept": "application/vnd.github+json"}
    assert seen[0].get_method() == "GET" and seen[0].data is None
    for url in ("https://example.com/x", "http://api.github.com/x"):
        with pytest.raises(urllib.error.HTTPError):
            updates._SameHost().redirect_request(seen[0], None, 302, "Found", {}, url)


# ----------------------------------------------------------------------------- the tests on GitHub
def test_githubs_machines_run_every_test_once():
    flow = (G.ROOT / ".github" / "workflows" / "tests.yml").read_text(encoding="utf-8")
    jobs = re.findall(r"marker: ([\w ]+), part: (\d+/\d+),", flow)
    for marker in ("not slow", "slow"):
        parts = [p for m, p in jobs if m == marker]
        assert sorted(x for p in parts for x in part_of(list(range(100)), p)) == list(range(100)), marker


# ----------------------------------------------------------------------------- a release
LOG = "# Changelog\n\nIntro.\n\n## Unreleased\n\n{0}## 0.9.0\n\n- One.\n- Two.\n\n## 0.8.0\n\n- Old.\n"


def test_a_release_takes_its_notes_from_the_change_log():
    assert release.check("v0.9.0", "0.9.0", LOG.format("")) == ([], "- One.\n- Two.")


@pytest.mark.parametrize("tag, version, log, says", [
    ("0.9.0", "0.9.0", LOG.format(""), "isn't like"),
    ("v0.9.0-beta", "0.9.0", LOG.format(""), "isn't like"),
    ("v0.9.1", "0.9.0", LOG.format(""), "__version__"),
    ("v0.9.0", "0.9.0", LOG.format("- New.\n\n"), "Unreleased"),
    ("v0.9.1", "0.9.1", LOG.format(""), "first version"),
    ("v0.9.0", "0.9.0", "# Changelog\n\n## 0.9.0\n\n## 0.8.0\n\n- Old.\n", "says nothing")])
def test_a_release_that_is_not_ready_says_why(tag, version, log, says):
    wrong, _ = release.check(tag, version, log)
    assert len(wrong) == 1 and says in wrong[0]


def test_the_notes_are_written_for_the_release_page():
    text = "First\nline.\n\n- One, on\n  two lines.\n- [Two](docs/ROADMAP.md),\n  [three](https://x.org).\n\n### Part\n\n- Four."
    files = f"https://github.com/{updates.REPOSITORY}/blob/v0.9.0"
    assert release.for_the_page(text, "v0.9.0") == (
        f"First line.\n\n- One, on two lines.\n- [Two]({files}/docs/ROADMAP.md), [three](https://x.org).\n\n### Part\n\n- Four.")


def test_the_release_tool_reads_the_apps_version_and_the_check_asks_the_repository_it_publishes_to():
    assert release.version_of((G.ROOT / "alex" / "__init__.py").read_text(encoding="utf-8")) == __version__
    flow = (G.ROOT / ".github" / "workflows" / "release.yml").read_text(encoding="utf-8")
    assert "ALEX-Planner.zip" in flow and "uses: ./.github/workflows/tests.yml" in flow
    readme = (G.ROOT / "README.md").read_text(encoding="utf-8")
    assert f"https://github.com/{updates.REPOSITORY}/releases/latest" in readme
