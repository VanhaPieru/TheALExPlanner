"""QoL-23 athletes in a real browser (Playwright + Chromium) against the real API
(docs/user-guide.md#athletes-and-a-second-pc, tests/README.md#rules; D-W243, D-W246, D-W260). Throw-away data and config
folders, the fake Garmin and the in-memory password store only (tests/conftest.py). Desktop widths only: 1920 and 960
px.

Checked: the header switcher switches (the other athlete's plan, the toast, the locks), Add athlete with a new empty
folder opens on its own welcome steps, Rename changes the header and the tab title, Remove keeps the folder, a Garmin
password set on the login is asked for before a dry run, a second tab reloads after a switch, and the header doesn't
overflow at 960 px. Skipped like tests/test_web_e2e.py without Playwright.
"""
import json

import pytest

pytest.importorskip("playwright.sync_api", reason="Playwright is not installed (test-only)")
pytest.importorskip("uvicorn", reason="uvicorn is not installed")
from playwright.sync_api import expect  # noqa: E402
pytest.importorskip("cryptography")
pytest.importorskip("keyring")

import fakes  # noqa: E402
from athlete_env import make_folder, tree  # noqa: E402
from test_web_e2e import Page, Server  # noqa: E402  (the browser fixture is conftest's, one per run)

from alex import athletes as A  # noqa: E402
from alex import garmin as G  # noqa: E402
from alex import garmin_login as GL  # noqa: E402
from alex import garmin_sync as GS  # noqa: E402
from alex import garmin_tools  # noqa: E402

FakeGarmin = fakes.install()


@pytest.fixture
def server(tmp_path, monkeypatch):
    fakes.install()
    FakeGarmin.reset()
    GS.reset()
    monkeypatch.setattr(G, "PAUSE", 0)
    monkeypatch.setattr(GL, "SCRYPT_N", 2 ** 10)
    monkeypatch.setattr(garmin_tools, "backup", lambda client, out_dir, **k: (out_dir.mkdir(parents=True, exist_ok=True),
                                                                              out_dir / "garmin-backup-x.json")[1])
    cfg = tmp_path / "cfg"
    a = make_folder(tmp_path, "Alex data")
    b = make_folder(tmp_path, "Jamie data", workspace_name="Jamie's season")
    A.add("Alex", a, cfg_dir=cfg)
    A.add("Jamie", b, color="green", cfg_dir=cfg)
    srv = Server(a, cfg)
    srv.cfg, srv.folder_b = cfg, b
    yield srv
    srv.stop()
    GS.reset()
    FakeGarmin.reset()


def _lock_session(folder):
    p = folder / "workspace.lock"
    return json.loads(p.read_text(encoding="utf-8"))["session"] if p.exists() else None


def _mark(p):
    p.js("() => { window.__before_reload = true; }")


def _wait_reloaded(p):
    p.page.wait_for_function("() => !window.__before_reload && document.documentElement.dataset.ready === '1'",
                             timeout=20000)


def _menu(p):
    p.page.click('[data-role="athlete-switch"]')
    menu = p.page.locator('[data-role="athlete-menu"]')
    menu.wait_for(state="visible", timeout=15000)
    return menu


def _shot(p, name):
    """ALEX_SCREENSHOTS=<folder>: save a screenshot (for a look at the layout; never in a normal run)."""
    import os
    from pathlib import Path
    if os.environ.get("ALEX_SCREENSHOTS"):
        p.page.screenshot(path=str(Path(os.environ["ALEX_SCREENSHOTS"]) / f"e2e-athletes-{name}.png"))


def _header_fits(p):
    return p.js("""() => { const bar = document.querySelector('.appbar'), sw = document.querySelector('.athlete-switch');
      const r = sw.getBoundingClientRect(); return bar.scrollWidth <= bar.clientWidth + 1 && r.right <= window.innerWidth
      && r.width > 0; }""")


def test_the_add_dialog_suggests_the_first_colour_no_athlete_uses(browser, server, tmp_path):
    """Fix pack 1: after a delete the next athlete gets the freed colour, not the one a count of athletes points to.
    Alex blue, Jamie green, Kim orange; Jamie removed: the dialog starts on green (1920 and 960 px)."""
    kim = server.call("POST", "/api/athletes", {"name": "Kim", "path": str(make_folder(tmp_path, "Kim data")), "color": "orange"})
    assert kim.status_code == 200, kim.text
    jamie = next(a for a in A.load(server.cfg).athletes if a.name == "Jamie")
    assert server.call("DELETE", f"/api/athletes/{jamie.id}").status_code == 200
    for width in (1920, 960):
        p = Page(browser, server, width=width)
        try:
            _menu(p).locator('[data-action="add-athlete"]').click()
            dlg = p.page.locator("dialog .athlete-colors")
            dlg.wait_for(timeout=15000)
            assert dlg.locator("input:checked").get_attribute("value") == "green"
            assert p.errors == [], p.errors
        finally:
            p.close()


def test_switch_from_the_header(browser, server):
    """At 1920 px; the header at 960 px is checked by test_rename_changes_the_header_and_the_tab_title."""
    width = 1920
    p = Page(browser, server, width=width)
    try:
        expect(p.page.locator('[data-role="athlete-name"]')).to_have_text("Alex", use_inner_text=True)
        assert p.page.title().startswith("Alex · ")
        assert _header_fits(p)
        menu = _menu(p)
        assert menu.locator('[data-athlete][aria-checked="true"]').inner_text().strip().startswith("✓")
        menu.locator('[data-role="athlete-note"]').first.wait_for(timeout=15000)
        _shot(p, f"menu-{width}")
        _mark(p)
        menu.locator('button[data-athlete]', has_text="Jamie").click()
        _wait_reloaded(p)
        expect(p.page.locator('[data-role="athlete-name"]')).to_have_text("Jamie", use_inner_text=True)
        assert p.js("location.hash").startswith("#/calendar")
        p.page.locator(".toast", has_text="Switched to Jamie.").wait_for(timeout=20000)
        assert p.js("window.alex.state.ws.settings.workspace_name") == "Jamie's season"
        assert _lock_session(server.folder) is None and _lock_session(server.folder_b) == "s-e2e"
        assert p.errors == [], p.errors
    finally:
        p.close()


def test_add_a_new_empty_athlete_opens_its_own_welcome(browser, server, tmp_path):
    p = Page(browser, server, width=1920)
    try:
        p.js("() => localStorage.setItem('alex.welcome.' + window.alex.state.setup.athlete.id, JSON.stringify({done: true}))")
        _menu(p).locator('[data-action="add-athlete"]').click()
        dlg = p.page.locator("dialog[open]", has_text="Add athlete")
        dlg.locator('[data-role="athlete-name-input"]').fill("Sam")
        path = dlg.locator('[data-role="athlete-path"]')
        assert path.input_value().endswith("ALEX Planner data - Sam")              # next to the open folder
        path.fill(str(tmp_path / "Sam data"))
        _shot(p, "add-1920")
        _mark(p)
        dlg.locator('[data-action="add-this"]').click()
        _wait_reloaded(p)
        assert p.js("location.hash").startswith("#/welcome")
        p.page.wait_for_selector(".welcome-steps", timeout=20000)
        expect(p.page.locator('[data-role="athlete-name"]')).to_have_text("Sam", use_inner_text=True)
        sam = A.find("Sam", server.cfg)
        keys = p.js("() => Object.keys(localStorage).filter(k => k.startsWith('alex.welcome'))")
        assert f"alex.welcome.{sam.id}" in keys and "alex.welcome" not in keys          # a welcome of its own
        assert (tmp_path / "Sam data" / "workspace.json").is_file()
        assert p.errors == [], p.errors
    finally:
        p.close()


def test_rename_changes_the_header_and_the_tab_title(browser, server):
    p = Page(browser, server, width=960)
    try:
        _menu(p).locator('[data-action="rename-athlete"]').click()
        dlg = p.page.locator("dialog[open]")
        dlg.locator('[data-role="athlete-rename"]').fill("Morgan the Greatest Runner")
        dlg.locator('[data-action="rename-this"]').click()
        p.page.wait_for_function("() => document.title.startsWith('Morgan the Greatest Runner · ')", timeout=20000)
        name = p.page.locator('[data-role="athlete-name"]')
        expect(name).to_have_text("Morgan the Greatest Runner", use_inner_text=True)
        assert p.js("(() => { const e = document.querySelector('[data-role=athlete-name]'); return e.scrollWidth > e.clientWidth; })()")
        assert _header_fits(p)                                                      # cut with an ellipsis at 960 px
        assert "Morgan the Greatest Runner" in p.page.locator('[data-role="athlete-switch"]').get_attribute("title")
        assert [a.name for a in A.load(server.cfg).athletes] == ["Morgan the Greatest Runner", "Jamie"]
    finally:
        p.close()


def test_remove_from_the_list_keeps_the_folder(browser, server):
    before = tree(server.folder_b)
    p = Page(browser, server, width=1920)
    try:
        _menu(p).locator('[data-action="manage-athletes"]').click()
        dlg = p.page.locator("dialog[open]", has_text="Manage athletes")
        row = dlg.locator("tr[data-athlete]", has_text="Jamie")
        row.wait_for(timeout=20000)
        _shot(p, "manage-1920")
        expect(dlg.locator('tr[data-current="1"] [data-action="remove"]')).to_be_disabled()   # not the open one
        row.locator('[data-action="remove"]').click()
        confirm = p.page.locator("dialog[open]", has_text="Remove Jamie?")
        expect(confirm.locator('[data-role="forget-login"]')).to_be_checked()
        confirm.locator('[data-action="ok"]').click()
        dlg.locator("tr[data-athlete]", has_text="Jamie").wait_for(state="detached", timeout=20000)
        assert tree(server.folder_b) == before and [a.name for a in A.load(server.cfg).athletes] == ["Alex"]
    finally:
        p.close()


def test_a_password_on_the_login_is_asked_before_a_dry_run(browser, server):
    pw = "correct horse"
    r = server.call("POST", "/api/garmin/login", {"email": "a@b.c", "password": "garmin-pw", "new_password": pw},
                    headers={"Origin": server.base})
    assert r.status_code == 200 and r.json()["ok"], r.text
    GS._unlocked.clear()                     # a new run of the app: the password is asked again
    GS._clients.clear()
    p = Page(browser, server, width=1920, height=1200)
    try:
        p.go("#/sync")
        p.page.locator('[data-role="login-state"][data-login="locked"]').wait_for(timeout=20000)
        p.page.click('[data-role="unlock"]')
        dlg = p.page.locator("dialog[open]", has_text="Garmin password")
        dlg.locator('[data-role="unlock-password"]').fill("wrong")
        dlg.locator('[data-action="unlock"]').click()
        dlg.locator(".callout.danger", has_text="2 tries left").wait_for(timeout=20000)
        dlg.locator('[data-role="unlock-password"]').fill(pw)
        dlg.locator('[data-action="unlock"]').click()
        p.page.locator(".toast", has_text="Unlocked for this run").wait_for(timeout=20000)
        p.page.locator('[data-role="login-state"][data-login="saved"]').wait_for(timeout=20000)
        assert pw not in json.dumps(p.js("() => window.alex.state.garminStatus"))
    finally:
        p.close()


def test_a_dry_run_on_a_locked_login_opens_the_password_prompt(browser, server):
    pw = "correct horse"
    server.call("POST", "/api/garmin/login", {"email": "a@b.c", "password": "garmin-pw", "new_password": pw},
                headers={"Origin": server.base})
    GS._unlocked.clear()
    GS._clients.clear()
    p = Page(browser, server, width=960, height=1200)
    try:
        p.go("#/sync")
        p.page.wait_for_selector("#sync-action", timeout=20000)
        p.js("() => window.alex.api.post('/api/garmin/dry-run', {action: 'push'}).catch(() => null)")
        dlg = p.page.locator("dialog[open]", has_text="Garmin password")
        dlg.wait_for(timeout=20000)
        assert not p.js("document.documentElement.classList.contains('read-only')")   # not the workspace lock
        dlg.locator('[data-role="unlock-password"]').fill(pw)
        dlg.locator('[data-action="unlock"]').click()
        p.page.locator(".toast", has_text="Unlocked for this run").wait_for(timeout=20000)
        assert p.js("() => window.alex.api.post('/api/garmin/dry-run', {action: 'push'}).then(r => !!r.dry_run_id)")
    finally:
        p.close()


def test_a_second_tab_reloads_after_a_switch(browser, server):
    p1 = Page(browser, server, width=1920)
    p2 = Page(browser, server, width=960)
    try:
        _mark(p1)
        _menu(p1).locator('button[data-athlete]', has_text="Jamie").click()
        _wait_reloaded(p1)
        _mark(p2)
        p2.js("() => document.dispatchEvent(new Event('visibilitychange'))")     # the lock poll (also every 30 s)
        _wait_reloaded(p2)
        p2.page.locator(".toast", has_text="Switched to Jamie in another window").wait_for(timeout=20000)
        expect(p2.page.locator('[data-role="athlete-name"]')).to_have_text("Jamie", use_inner_text=True)
    finally:
        p1.close()
        p2.close()
