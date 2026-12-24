"""New versions on the screen (docs/user-guide.md#new-versions): the banner, Settings, and a check that fails, against a
made-up GitHub."""
import datetime as dt
import json
import os
import shutil
from pathlib import Path

import pytest

pytest.importorskip("playwright.sync_api", reason="Playwright is not installed (test-only)")
pytest.importorskip("uvicorn", reason="uvicorn is not installed")

import golden_lib as G  # noqa: E402
from alex import __version__  # noqa: E402
from playwright.sync_api import expect  # noqa: E402

from test_updates import NEXT, FakeGitHub  # noqa: E402
from test_web_e2e import Page, Server  # noqa: E402  (the browser fixture is conftest's, one per run)
from test_web_e2e_calendar import wait_for  # noqa: E402

NOW = dt.datetime(2026, 11, 24, 9, 30, 0)
EN = json.loads((G.ROOT / "web" / "i18n" / "en.json").read_text(encoding="utf-8"))
FR = json.loads((G.ROOT / "web" / "i18n" / "fr.json").read_text(encoding="utf-8"))
BANNER = '#banners [data-banner="update"]'


@pytest.fixture
def server(tmp_path):
    folder = tmp_path / "data"
    folder.mkdir()
    shutil.copy(G.TESTS / "fixtures" / "workspace_wpd.json", folder / "workspace.json")
    srv = Server(folder, tmp_path / "cfg", clock=lambda: NOW)
    srv.state.update_fetch = FakeGitHub()
    yield srv
    srv.stop()


def open_page(browser, server, hash_="#/calendar", ready="html[data-ready='1']", width=1920, locale="en-US", scheme="light"):
    p = Page(browser, server, scheme=scheme, width=width, height=1000, now=NOW.isoformat(), locale=locale)
    p.go(hash_)
    p.page.wait_for_selector(ready, timeout=15000)
    return p


def shot(p, name):
    folder = os.environ.get("ALEX_SCREENSHOTS")
    if folder:
        Path(folder).mkdir(parents=True, exist_ok=True)
        p.page.screenshot(path=str(Path(folder) / f"{name}.png"))


@pytest.mark.parametrize("width, locale, scheme", [(1920, "en-US", "light"), (960, "fr-CA", "dark")])
def test_a_new_version_is_told_once_until_the_next_one(browser, server, width, locale, scheme):
    words = FR if locale.startswith("fr") else EN
    p = open_page(browser, server, width=width, locale=locale, scheme=scheme)
    try:
        line = p.page.locator(BANNER)
        expect(line).to_contain_text(words["updates.available"].format(latest=NEXT, version=__version__))
        shot(p, f"update-banner-{width}")
        opened = p.js("(() => { window.open = (...a) => { window.opened = a; }; "
                      "document.querySelector('[data-banner=update] .btn').click(); return window.opened; })()")
        assert opened == [f"https://github.com/VanhaPieru/TheALEXPlanner/releases/tag/v{NEXT}", "_blank", "noopener"]
        line.locator(".close").click()
        expect(line).to_have_count(0)
        p.page.reload()
        p.page.wait_for_selector("html[data-ready='1']")
        p.page.wait_for_timeout(500)
        expect(line).to_have_count(0)
        assert len(server.state.update_fetch.calls) == 1                            # the second start is the same day
        server.state.update_fetch.answer = "99.0.0"
        server.call("POST", "/api/updates/check", {})
        p.page.reload()
        expect(line).to_contain_text("99.0.0")
        assert p.errors == [], p.errors
    finally:
        p.close()


def test_settings_switch_it_off_and_check_now(browser, server):
    server.state.update_fetch.answer = __version__
    p = open_page(browser, server, "#/settings", '[data-role="updates"]')
    try:
        part = p.page.locator('[data-role="updates"]')
        status, switch = part.locator('[data-role="update-status"]'), part.locator("input[type=checkbox]")
        wait_for(lambda: len(server.state.update_fetch.calls) == 1, "the look at the start")
        expect(p.page.locator(BANNER)).to_have_count(0)
        expect(status).to_contain_text("No newer version")                          # the look at the start shows here too
        part.locator('[data-action="check-updates"]').click()
        expect(status).to_contain_text(__version__)
        expect(part.locator('[data-action="open-update"]')).to_be_hidden()
        expect(switch).to_be_checked()

        server.state.update_fetch.answer = NEXT
        part.locator('[data-action="check-updates"]').click()
        expect(status).to_have_text(EN["updates.available"].format(latest=NEXT, version=__version__))
        expect(part.locator('[data-action="open-update"]')).to_be_visible()
        expect(p.page.locator(BANNER)).to_be_visible()
        part.scroll_into_view_if_needed()
        shot(p, "update-settings")

        switch.click()
        wait_for(lambda: not server.call("GET", "/api/updates").json()["enabled"], "switched off")
        expect(p.page.locator(BANNER)).to_have_count(0)
        p.page.reload()
        p.page.wait_for_selector('[data-role="updates"]')
        expect(switch).not_to_be_checked()

        server.state.update_fetch.answer = OSError("no internet")
        part.locator('[data-action="check-updates"]').click()
        expect(status).to_contain_text("GitHub didn't answer")
        assert p.errors == [], p.errors
    finally:
        p.close()


def test_without_internet_the_start_says_nothing(browser, server):
    server.state.update_fetch.answer = OSError("no internet")
    p = open_page(browser, server)
    try:
        wait_for(lambda: server.state.update_fetch.calls, "the look")
        p.page.wait_for_timeout(500)
        expect(p.page.locator(BANNER)).to_have_count(0)
        expect(p.page.locator(".toast")).to_have_count(0)
        assert p.errors == [], p.errors
    finally:
        p.close()
