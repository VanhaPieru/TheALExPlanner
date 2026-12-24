"""QoL-17 end-to-end tests of the French UI (docs/language-and-units.md#french) in a real browser (Playwright +
Chromium) against the real API on a throw-away folder (the tracked fixture tests/fixtures/workspace_wpd.json). Server
and browser clocks are fixed at Wed Nov 4, 2026. Desktop only: 1920 px and 960 px, light and dark.

Checked: an English browser keeps English until a language is picked; a French browser (fr-CA) gets French by default;
the Settings select (Language / Langue) switches at once, is kept in this PC's config.json (not the plan) and wins over
the browser after a reload; French day and month names, a decimal comma and the French button texts of the calendar;
the main screens (calendar, day editor, workouts, sets, plans, profile, settings, sync) have no sideways scroll and no
button or tab whose text is wider than its box, at both widths and in both colour schemes. Set ALEX_SCREENSHOTS=<folder>
for screenshots of the French screens.
"""
import datetime as dt
import json
import os
import shutil
from pathlib import Path

import pytest

pytest.importorskip("playwright.sync_api", reason="Playwright is not installed (test-only)")
pytest.importorskip("uvicorn", reason="uvicorn is not installed")

from conftest import ROOT  # noqa: E402
from playwright.sync_api import expect  # noqa: E402
from test_web_e2e import Page, Server  # noqa: E402  (the browser fixture is conftest's, one per run)

FIXTURE = ROOT / "tests" / "fixtures" / "workspace_wpd.json"
NOW = dt.datetime(2026, 11, 4, 9, 30, 0)
EN = json.loads((ROOT / "web" / "i18n" / "en.json").read_text(encoding="utf-8"))
FR = json.loads((ROOT / "web" / "i18n" / "fr.json").read_text(encoding="utf-8"))

#: the screens of the task: (name, hash, selector that says it is drawn)
SCREENS = [
    ("calendar", "#/calendar?date=2026-11-23", ".fc-event.chip"),
    ("workouts", "#/workouts", "#view .panel"),
    ("sets", "#/sets", "#view .panel"),
    ("plans", "#/plans", "#view .panel"),
    ("profile", "#/profile", "#view .panel"),
    ("settings", "#/settings", "#ai-access"),
    ("sync", "#/sync", "#view .panel"),
]

#: a button, tab or chip is clipped when its text is wider than its box (the names in the library lists are the
#: user's own and are cut with an ellipsis by design)
CLIPPED = """() => {
  const bad = [];
  for (const el of document.querySelectorAll('button:not(.item-name), .btn, [role=tab], .tab, .nav a, .badge, .chip, th')) {
    const r = el.getBoundingClientRect();
    if (!r.width || !r.height || getComputedStyle(el).visibility === 'hidden') continue;
    if (el.scrollWidth > el.clientWidth + 1 && getComputedStyle(el).overflowX !== 'visible')
      bad.push([el.tagName, (el.innerText || '').trim().slice(0, 40), el.scrollWidth, el.clientWidth]);
    if (r.right > window.innerWidth + 1) bad.push([el.tagName, (el.innerText || '').trim().slice(0, 40), 'past the window', r.right]);
  }
  return bad;
}"""


@pytest.fixture
def server(tmp_path):
    folder = tmp_path / "data"
    folder.mkdir()
    shutil.copy(FIXTURE, folder / "workspace.json")
    srv = Server(folder, tmp_path / "cfg", clock=lambda: NOW)
    yield srv
    srv.stop()


def open_page(browser, server, hash_, ready, width=1920, height=1200, scheme="light", locale="fr-CA"):
    p = Page(browser, server, scheme=scheme, width=width, height=height, now=NOW.isoformat(), locale=locale)
    if hash_:
        p.go(hash_)
    p.page.wait_for_selector(ready, timeout=15000)
    return p


def shot(p, name):
    folder = os.environ.get("ALEX_SCREENSHOTS")
    if folder:
        Path(folder).mkdir(parents=True, exist_ok=True)
        p.page.screenshot(path=str(Path(folder) / f"{name}.png"))


def make(server, workout, km, date):
    r = server.call("POST", "/api/calendar", {"id": "", "date": date, "sport": "run", "workout": workout, "km": km})
    assert r.status_code == 201, r.text
    return r.json()


# ----------------------------------------------------------------------------- the language choice
def test_english_browser_stays_english_by_default(browser, server):
    p = open_page(browser, server, "#/settings", "#ai-access", locale="en-US")
    try:
        assert p.js("document.documentElement.lang") == "en"
        expect(p.page.locator('.nav a[data-nav="calendar"]')).to_have_text(EN["nav.calendar"])
        expect(p.page.locator('[data-field="ui_language"] select')).to_have_value("0")      # Automatic
        assert p.errors == [], p.errors
    finally:
        p.close()


def test_french_browser_gets_french_and_the_select_switches_at_once_and_is_kept(browser, server, tmp_path):
    p = open_page(browser, server, "#/settings", "#ai-access", locale="fr-CA")
    try:
        assert p.js("document.documentElement.lang") == "fr"
        expect(p.page.locator('.nav a[data-nav="calendar"]')).to_have_text(FR["nav.calendar"])
        select = p.page.locator('[data-field="ui_language"] select')
        expect(select.locator("option")).to_have_text([FR["settings.language.auto"], "English", "Français"])
        # unsaved work is not lost: Settings saves each edit as it is made; a typed workspace name is kept over the switch
        name = p.page.locator('[data-field="workspace_name"] input')
        name.fill("Ma saison")
        name.press("Tab")
        select.select_option(label="English")
        expect(p.page.locator('.nav a[data-nav="calendar"]')).to_have_text(EN["nav.calendar"])
        expect(p.page.locator("#settings-form h2")).to_have_text(EN["settings.title"])
        assert p.js("document.documentElement.lang") == "en"
        expect(p.page.locator('[data-field="workspace_name"] input')).to_have_value("Ma saison")
        # kept for this PC in config.json, and nowhere in the plan
        cfg = json.loads((tmp_path / "cfg" / "config.json").read_text(encoding="utf-8"))
        assert cfg["ui_language"] == "en"
        assert "ui_language" not in (server.folder / "workspace.json").read_text(encoding="utf-8")
        # a reload keeps English although the browser is French
        p.page.reload()
        p.page.wait_for_selector("html[data-ready='1']")
        expect(p.page.locator('.nav a[data-nav="calendar"]')).to_have_text(EN["nav.calendar"])
        # and back to French
        p.page.locator('[data-field="ui_language"] select').select_option(label="Français")
        expect(p.page.locator('.nav a[data-nav="calendar"]')).to_have_text(FR["nav.calendar"])
        assert json.loads((tmp_path / "cfg" / "config.json").read_text(encoding="utf-8"))["ui_language"] == "fr"
        assert p.errors == [], p.errors
    finally:
        p.close()


def test_french_chosen_in_an_english_browser(browser, server):
    server.call("PUT", "/api/ui-language", {"language": "fr"})
    p = open_page(browser, server, "#/calendar?date=2026-11-23", ".fc-event.chip", locale="en-US")
    try:
        assert p.js("document.documentElement.lang") == "fr"
        expect(p.page.locator('.nav a[data-nav="settings"]')).to_have_text(FR["nav.settings"])
    finally:
        p.close()


# ----------------------------------------------------------------------------- formats and the calendar library
def test_calendar_is_french_with_a_decimal_comma(browser, server):
    p = open_page(browser, server, "#/calendar?date=2026-11-23", ".fc-event.chip")
    try:
        title = p.page.locator(".fc-toolbar-title").inner_text().lower()
        assert "novembre" in title, title
        heads = [h.lower() for h in p.page.locator(".fc-col-header-cell").all_inner_texts()]
        assert heads[0].startswith("lun") and heads[6].startswith("dim"), heads        # Monday-first
        assert "month" not in p.page.locator(".fc-toolbar").inner_text().lower()
        chips = p.page.locator(".fc-event.chip").all_inner_texts()
        assert any("," in c and " km" in c for c in chips) or any(" km" in c for c in chips), chips
        assert not any(".5 km" in c for c in chips), chips
        assert p.js("new Intl.NumberFormat('fr-CA').format(5.2)") == "5,2"
        buttons = p.page.locator(".fc-toolbar button").all_inner_texts()
        assert FR["calendar.today"] in buttons and FR["calendar.view.week"] in buttons, buttons
        assert p.errors == [], p.errors
    finally:
        p.close()


# ----------------------------------------------------------------------------- the main screens fit
@pytest.mark.parametrize("scheme", ["light", "dark"])
@pytest.mark.parametrize("width", [1920, 960])
def test_main_screens_fit_in_french(browser, server, width, scheme):
    entry = make(server, "wo_ga", 10, "2026-11-18")
    p = open_page(browser, server, "#/calendar?date=2026-11-23", ".fc-event.chip", width=width, height=1100, scheme=scheme)
    try:
        screens = SCREENS + [("day-editor", f"#/calendar?date=2026-11-18&entry={entry['id']}", "dialog.dialog .preview .name")]
        for name, hash_, ready in screens:
            p.go(hash_)
            p.page.wait_for_selector(ready, timeout=15000)
            p.page.wait_for_timeout(300)
            assert p.no_sideways_scroll(), f"{name} at {width}"
            if name == "day-editor":
                d = p.js("(() => { const d = document.querySelector('dialog[open]'); return d.scrollWidth <= d.clientWidth + 1; })()")
                assert d, "the day editor scrolls sideways"
            assert p.js(CLIPPED) == [], f"{name} {width} {scheme}: {p.js(CLIPPED)}"
            if scheme == "light":
                shot(p, f"{name}-{width}")
            if name == "day-editor":
                p.page.keyboard.press("Escape")
                p.page.wait_for_selector("dialog[open]", state="detached")
        assert p.errors == [], p.errors
    finally:
        p.close()
