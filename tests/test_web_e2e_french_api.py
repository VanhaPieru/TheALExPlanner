"""QoL-17, French API messages (docs/language-and-units.md#api-messages) in a real browser (Playwright + Chromium)
against the real API on a throw-away folder (the tracked fixture tests/fixtures/workspace_wpd.json); the browser is
French (fr-CA) unless a test says otherwise. Desktop only: 1920 px and 960 px.

Checked: an error toast shows the API's message in French (a nested label translated too); the Issues panel and the
profile's field issue show a validation issue in French; an English browser still shows the API's own English; a code
the strings don't know falls back to the English text, a number param gets the French decimal comma; the first-run
setup page is in French, the API's refusal on it too.
"""
import datetime as dt
import json
import re

import pytest

pytest.importorskip("playwright.sync_api", reason="Playwright is not installed (test-only)")
pytest.importorskip("uvicorn", reason="uvicorn is not installed")

from conftest import ROOT  # noqa: E402
from playwright.sync_api import expect  # noqa: E402
from test_web_e2e import Server  # noqa: E402
from test_web_e2e_french import NOW, open_page, server  # noqa: E402,F401  (the fixture is reused)

EN = json.loads((ROOT / "web" / "i18n" / "en.json").read_text(encoding="utf-8"))
FR = json.loads((ROOT / "web" / "i18n" / "fr.json").read_text(encoding="utf-8"))
NO_SCROLL = "() => document.documentElement.scrollWidth <= window.innerWidth + 1"


def fill(template, **params):
    return re.sub(r"\{([a-z0-9_]+)\}", lambda m: str(params[m.group(1)]), template)


def bad_profile(server):
    """Rest HR above max HR: saved (the schema allows it), then flagged by the validator."""
    p = server.call("GET", "/api/profile").json()
    p["hr"]["rest"], p["hr"]["max"] = 150, 140
    etag = server.call("GET", "/api/workspace").json()["etag"]
    r = server.call("PUT", "/api/profile", p, headers={"If-Match": etag})
    assert r.status_code == 200, r.text


@pytest.mark.parametrize("width", [1920, 960])
def test_an_error_toast_shows_the_api_message_in_french(browser, server, width):
    p = open_page(browser, server, "#/calendar", ".fc-daygrid-day", width=width)
    try:
        p.keep_toasts()
        # an unhandled refusal goes to the shell's toast (a "Go to" link to an item deleted in another tab, say)
        p.js("() => window.alex.api.get('/api/workouts/wo_gone').catch(() => {})")
        want = fill(FR["api.ops.not_found"], kind=FR["api.ops.kind.workout"], id="wo_gone")
        assert "wo_gone" in want and want != fill(EN["api.ops.not_found"], kind="workout", id="wo_gone")
        toast = p.page.locator(".toast", has_text="wo_gone").first
        expect(toast).to_contain_text(want)
        assert "no workout" not in toast.inner_text()
        assert p.js(NO_SCROLL)
        assert p.errors == [], p.errors
    finally:
        p.close()


@pytest.mark.parametrize("width", [1920, 960])
def test_the_issues_panel_and_the_field_show_a_validation_issue_in_french(browser, server, width):
    bad_profile(server)
    p = open_page(browser, server, "#/calendar", ".fc-daygrid-day", width=width)
    try:
        want = fill(FR["api.validate.hr.rest_below_max"], rest=150, max=140)
        p.page.click("#issues-btn")
        row = p.page.locator("#issues-panel li", has_text=want)
        expect(row).to_have_count(1)
        assert "Rest HR" not in p.page.locator("#issues-panel").inner_text()
        assert p.js(NO_SCROLL)
        row.locator("a").click()                                     # "Go to" lands on the field, French there too
        expect(p.page.locator('[data-field="hr.rest"] .field-issue').first).to_have_text(want)
        assert p.js(NO_SCROLL)
        assert p.errors == [], p.errors
    finally:
        p.close()


def test_an_english_browser_shows_the_api_english_and_a_language_switch_redraws_the_issues(browser, server):
    bad_profile(server)
    p = open_page(browser, server, "#/settings", "#ai-access", locale="en-US")
    try:
        p.page.click("#issues-btn")
        expect(p.page.locator("#issues-panel li", has_text="Rest HR (150) must be below max HR (140)")).to_have_count(1)
        p.page.keyboard.press("Escape")
        p.page.locator('[data-field="ui_language"] select').select_option(label="Français")
        expect(p.page.locator('.nav a[data-nav="calendar"]')).to_have_text(FR["nav.calendar"])
        p.page.click("#issues-btn")
        want = fill(FR["api.validate.hr.rest_below_max"], rest=150, max=140)
        expect(p.page.locator("#issues-panel li", has_text=want)).to_have_count(1)
        assert p.errors == [], p.errors
    finally:
        p.close()


def test_an_unknown_code_keeps_the_english_and_numbers_get_the_french_decimal_comma(browser, server):
    p = open_page(browser, server, "#/calendar", ".fc-daygrid-day")
    got = p.js("""async () => {
        const m = await import('/api-messages.js');
        const data = {error: 'English only', code: 'no_such.code', params: {},
                      issues: [{message: 'Rest HR (150.5) must be below max HR (140)', code: 'validate.hr.rest_below_max',
                                params: {rest: 150.5, max: 140}}],
                      rows: [{reason: 'kept', reason_code: 'no_such.code', reason_params: {}}],
                      notes: ['a', 'b'], notes_codes: [null, {code: 'request.missing', params: {}}]};
        m.localize(data);
        const again = JSON.parse(JSON.stringify(data));
        return {error: data.error, issue: data.issues[0].message, reason: data.rows[0].reason, notes: data.notes,
                sent: again.issues[0].message_en === undefined};
    }""")
    p.close()
    assert got["error"] == "English only" and got["reason"] == "kept"
    assert got["issue"] == fill(FR["api.validate.hr.rest_below_max"], rest="150,5", max=140)
    assert got["notes"] == ["a", FR["api.request.missing"]]
    assert got["sent"], "the English kept for a language switch is never sent back"


@pytest.fixture
def fresh(tmp_path):
    """A server on an empty data folder: no workspace yet (the setup page)."""
    folder = tmp_path / "fresh data"
    folder.mkdir()
    srv = Server(folder, tmp_path / "cfg_fresh", clock=lambda: NOW)
    yield srv
    srv.stop()


@pytest.mark.parametrize("width", [1920, 960])
def test_the_setup_page_is_in_french_and_so_is_the_api_refusal(browser, fresh, width):
    ctx = browser.new_context(viewport={"width": width, "height": 1100}, locale="fr-CA")
    try:
        page = ctx.new_page()
        errors = []
        page.on("pageerror", lambda e: errors.append(str(e)))
        page.goto(fresh.base + "/setup")
        page.wait_for_selector("html[data-ready='1']", state="attached")  # the strings and /api/setup are in
        expect(page.locator("h1")).to_have_text(FR["setup.title"])
        expect(page.locator("#start h2")).to_have_text(FR["setup.start_title"])
        expect(page.locator("#empty")).to_have_text(FR["setup.create"])
        assert page.evaluate("document.documentElement.lang") == "fr" and page.title() == FR["setup.title"]
        page.fill("#path", "relative folder")
        page.click("#useFolder")
        expect(page.locator("#folderMsg")).to_have_text(FR["api.athletes.folder_not_absolute"])
        assert page.evaluate(NO_SCROLL)
        assert errors == [], errors
    finally:
        ctx.close()


def test_the_setup_page_follows_the_pc_choice_over_the_browser(browser, fresh):
    assert fresh.call("PUT", "/api/ui-language", {"language": "en"}).status_code == 200
    ctx = browser.new_context(viewport={"width": 1920, "height": 1100}, locale="fr-CA")
    try:
        page = ctx.new_page()
        page.goto(fresh.base + "/setup")
        page.wait_for_selector("html[data-ready='1']", state="attached")  # the strings and /api/setup are in
        expect(page.locator("#empty")).to_have_text(EN["setup.create"])
        page.fill("#path", "relative folder")
        page.click("#useFolder")
        expect(page.locator("#folderMsg")).to_have_text(EN["api.athletes.folder_not_absolute"])
    finally:
        ctx.close()
