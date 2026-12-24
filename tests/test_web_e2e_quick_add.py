"""QoL-11 quick add in a real browser (Playwright + Chromium), against the real API on a throw-away data folder made of
the tracked ``tests/fixtures/workspace_wpd.json`` plus the old workbook's names (tests/test_qol11_quick_add.py
``alexish``). Clocks fixed at Nov 4, 2026.

Checked: a day typed, understood and previewed, Enter fills the editor's draft, Save writes one undoable change; the
suggestions by keyboard (arrows, Enter, Esc closes them and keeps the dialog, Esc again clears); an error blocks Enter
and leaves the editor as it was; Q on the calendar opens a new session with the quick add focused; the line at 1920 and
960 px wide, light and dark (the list stays inside the dialog, the highlighted suggestion is readable).
Set ALEX_SCREENSHOTS=<folder> to save screenshots.
"""
import datetime as dt
import json
import os
from pathlib import Path

import pytest

pytest.importorskip("playwright.sync_api", reason="Playwright is not installed (test-only)")
pytest.importorskip("uvicorn", reason="uvicorn is not installed")
from playwright.sync_api import expect  # noqa: E402

from test_web_e2e import Page, Server, settled_box  # noqa: E402  (the browser fixture is conftest's, one per run)
from test_qol11_quick_add import alexish  # noqa: E402

NOW = dt.datetime(2026, 11, 4, 9, 30, 0)
DAY = "2026-11-18"                       # empty in the fixture
_PUMP = []


@pytest.fixture
def server(tmp_path):
    folder = tmp_path / "data"
    folder.mkdir()
    (folder / "workspace.json").write_text(json.dumps(alexish(), ensure_ascii=False, indent=1), encoding="utf-8")
    srv = Server(folder, tmp_path / "cfg", clock=lambda: NOW)
    yield srv
    srv.stop()


def wait_for(fn, what, timeout=30.0):
    import time
    end = time.time() + timeout
    while time.time() < end:
        v = fn()
        if v:
            return v
        _PUMP[0].page.wait_for_timeout(100)
    raise AssertionError(f"timed out waiting for {what}")


def open_calendar(browser, server, width=1920, height=1200, scheme="light"):
    p = Page(browser, server, scheme=scheme, width=width, height=height, now=NOW.isoformat())
    _PUMP[:] = [p]
    p.go(f"#/calendar?date={DAY}")
    p.page.wait_for_selector(f'.fc-daygrid-day[data-date="{DAY}"]', timeout=15000)
    p.page.wait_for_timeout(300)
    return p


def open_day(p):
    cell = p.page.locator(f'.fc-daygrid-day[data-date="{DAY}"]')
    cell.scroll_into_view_if_needed()             # the "This week" panel and the volume chart sit above the calendar
    b = settled_box(cell)
    p.page.mouse.click(b["x"] + b["width"] / 2, b["y"] + b["height"] - 6)
    p.page.wait_for_selector("dialog .quick-add-input")
    p.page.wait_for_selector("dialog .preview .name")
    return p.page.locator("dialog .quick-add-input")


def shot(p, name):
    folder = os.environ.get("ALEX_SCREENSHOTS")
    if folder:
        p.page.wait_for_timeout(300)
        p.page.screenshot(path=str(Path(folder) / f"e2e-quick-add-{name}.png"))


def sessions_on(server, day):
    return [e for e in server.call("GET", "/api/calendar").json() if e["date"] == day]


def test_type_preview_enter_fills_the_editor_then_save_and_undo(browser, server):
    p = open_calendar(browser, server)
    try:
        qa = open_day(p)
        assert p.page.evaluate("document.activeElement.classList.contains('quick-add-input')")   # focused on open
        qa.type("VO2 6x800 13 + 6 strides pm", delay=10)
        result = p.page.locator("dialog [data-role='quick-add-result']")
        wait_for(lambda: result.count() and "6×800 m" in result.inner_text(), "the quick add's own preview")
        parts = p.page.locator("dialog [data-role='quick-add-understood']").inner_text()
        assert "VO2" in parts and "13 km" in parts and "6 strides" in parts and "PM" in parts
        assert sessions_on(server, DAY) == []                                      # nothing saved by typing
        shot(p, "typed-1920")
        qa.press("Enter")
        name = lambda: p.page.locator("dialog .preview-body .name").inner_text()
        wait_for(lambda: "6×800 m" in name() and "13 km" in name() and "6 strides" in name(), "the editor's preview")
        expect(p.page.locator("dialog [data-field='km'] input")).to_have_value("13")
        expect(p.page.locator("dialog [data-field='workout'] select option:checked")).to_have_text("VO2", use_inner_text=True)
        expect(p.page.locator("dialog [data-field='slot'] select option:checked")).to_have_text("Evening (PM)", use_inner_text=True)
        assert p.page.locator("dialog .block.changed").count() >= 1                 # the day's changes, as any edit
        assert qa.input_value() == "" and "Filled in" in p.page.locator("dialog [data-role='quick-add-applied']").inner_text()
        assert sessions_on(server, DAY) == []                                      # still a draft
        p.page.locator("dialog button[data-action='save']").click()
        saved = wait_for(lambda: sessions_on(server, DAY), "the save")
        assert saved[0]["workout"] == "wo_vo2" and saved[0]["km"] == 13 and saved[0]["slot"] == "pm"
        params = {k: v for k, v in saved[0]["overrides"]["b3"]["params"].items() if v is not None}
        assert params == {"reps": 6, "length": 800}
        p.page.wait_for_selector("dialog", state="detached")
        wait_for(lambda: p.js("window.alex.state.changes && window.alex.state.changes.undo_label"), "the undo label")
        p.page.locator("body").press("Control+z")
        wait_for(lambda: sessions_on(server, DAY) == [], "the undo")
        assert p.errors == [], p.errors
    finally:
        p.close()


@pytest.mark.parametrize("width", [1920, 960])
def test_a_click_on_a_suggestion_completes_the_word_and_fills_the_form_like_enter(browser, server, width):
    """Fix 6: a mouse click on a suggestion used to only complete the word (so a suggestion equal to what was typed
    visibly did nothing); when the line is then complete it fills the form, as Enter does."""
    p = open_calendar(browser, server, width=width)
    try:
        qa = open_day(p)
        lst = p.page.locator("dialog .quick-add-list")
        name = lambda: p.page.locator("dialog .preview-body .name").inner_text()
        for typed in ("VO2 6x800 1", "VO2 6x800 11"):       # a partial total, then one equal to the suggestion
            qa.fill("")
            qa.type(typed, delay=10)
            wait_for(lambda: lst.is_visible() and lst.locator(".qa-option", has_text="11 km").count() == 1, "the suggestion")
            lst.locator(".qa-option", has_text="11 km").click()
            wait_for(lambda: "6×800 m" in name() and "11 km" in name(), "the editor's preview")
            expect(p.page.locator("dialog [data-field='km'] input")).to_have_value("11")
            wait_for(lambda: qa.input_value() == "", "the line cleared, as after Enter")
            assert "Filled in" in p.page.locator("dialog [data-role='quick-add-applied']").inner_text()
            p.page.locator("dialog [data-field='km'] input").fill("5")     # something else, so the next round shows a change
        assert p.errors == [], p.errors
    finally:
        p.close()


def test_a_click_on_a_mid_line_suggestion_only_completes_the_word(browser, server):
    """Fix pack 2 R12: clicking "VO2" for "VO" in a new session used to fill VO2 at the editor's current 10 km and clear
    the line. The click completes the word; the form fills only for the line's last part with nothing taken from the
    editor's current values."""
    p = open_calendar(browser, server)
    try:
        qa = open_day(p)
        lst = p.page.locator("dialog .quick-add-list")
        before = p.page.locator("dialog .preview-body .name").inner_text()
        km_before = p.page.locator("dialog [data-field='km'] input").input_value()
        qa.type("VO", delay=20)
        opt = lst.locator(".qa-option[data-kind='workout'][data-insert='VO2']")
        wait_for(lambda: lst.is_visible() and opt.count() == 1, "the VO2 suggestion")
        opt.click()
        wait_for(lambda: qa.input_value() == "VO2 ", "the completed word")
        understood = p.page.locator("dialog [data-role='quick-add-understood']")
        wait_for(lambda: understood.count() and "VO2" in understood.inner_text(), "the line read again")
        p.page.wait_for_timeout(600)
        assert qa.input_value() == "VO2 "                                        # the line stays
        assert p.page.locator("dialog [data-role='quick-add-applied']").count() == 0
        assert p.page.locator("dialog .preview-body .name").inner_text() == before
        assert p.page.locator("dialog [data-field='km'] input").input_value() == km_before
        assert p.errors == [], p.errors
    finally:
        p.close()


def test_suggestions_by_keyboard_and_esc_closes_them_before_the_dialog(browser, server):
    p = open_calendar(browser, server)
    try:
        qa = open_day(p)
        qa.type("Mara", delay=20)
        lst = p.page.locator("dialog .quick-add-list")
        wait_for(lambda: lst.is_visible() and "MP" in lst.inner_text(), "the workout suggestions")
        expect(qa).to_have_attribute("aria-expanded", "true")
        qa.press("ArrowDown")
        assert qa.get_attribute("aria-activedescendant") and lst.locator(".qa-option.active").count() == 1
        qa.press("Enter")                                                           # takes the suggestion
        wait_for(lambda: qa.input_value() == "MP ", "the inserted name")
        qa.type("16km 26", delay=10)
        wait_for(lambda: "16 km" in (p.page.locator("dialog [data-role='quick-add-understood']").inner_text() or ""), "understood")
        qa.press("Escape")                                                          # closes the list (or clears)
        assert p.page.locator("dialog[open]").count() == 1
        if qa.input_value():
            qa.press("Escape")                                                      # clears the line
        assert qa.input_value() == "" and p.page.locator("dialog[open]").count() == 1
        qa.press("Escape")                                                          # an empty line: the dialog closes
        p.page.wait_for_selector("dialog", state="detached")
        assert sessions_on(server, DAY) == []
        assert p.errors == [], p.errors
    finally:
        p.close()


def test_an_error_blocks_enter_and_leaves_the_editor_as_it_was(browser, server):
    p = open_calendar(browser, server)
    try:
        qa = open_day(p)
        before = p.page.locator("dialog .preview-body .name").inner_text()
        qa.type("GA 5x1000 10", delay=10)
        status = p.page.locator("dialog [data-role='quick-add-status']")
        wait_for(lambda: "has no main set" in status.inner_text(), "the error")
        qa.press("Enter")
        p.page.wait_for_timeout(600)
        assert p.page.locator("dialog .preview-body .name").inner_text() == before
        assert qa.input_value() == "GA 5x1000 10" and "Fix what is marked" in status.inner_text()
        assert p.errors == [], p.errors
    finally:
        p.close()


def test_q_on_the_calendar_opens_a_new_session_with_quick_add(browser, server):
    p = open_calendar(browser, server)
    try:
        cell = p.page.locator(f'.fc-daygrid-day[data-date="{DAY}"]')
        cell.hover()
        p.page.keyboard.press("q")
        p.page.wait_for_selector("dialog .quick-add-input")
        assert p.page.evaluate("document.activeElement.classList.contains('quick-add-input')")
        assert "Nov 18" in p.page.locator("dialog header h2").inner_text() or "18" in p.page.locator("dialog header h2").inner_text()
        assert p.errors == [], p.errors
    finally:
        p.close()


@pytest.mark.parametrize("width, scheme", [(1920, "dark"), (960, "light")])
def test_layout_at_desktop_widths_light_and_dark(browser, server, width, scheme):
    p = open_calendar(browser, server, width=width, height=1000, scheme=scheme)
    try:
        qa = open_day(p)
        qa.type("VO2 13 + st", delay=10)
        lst = p.page.locator("dialog .quick-add-list")
        wait_for(lambda: lst.is_visible() and lst.locator(".qa-option").count() >= 1, "the set suggestions")
        qa.press("ArrowDown")
        dlg = settled_box(p.page.locator("dialog[open]"))
        lb, ib = settled_box(lst), settled_box(qa)
        assert lb["x"] >= dlg["x"] and lb["x"] + lb["width"] <= dlg["x"] + dlg["width"] + 1, (lb, dlg)
        assert ib["width"] > 250
        assert p.eventually("(() => { const b = document.querySelector('dialog[open] .body'); return b.scrollWidth <= b.clientWidth + 1; })()")
        p.page.wait_for_selector(".qa-option.active")                   # ArrowDown has moved the highlight
        colors = p.page.evaluate("""(() => { const a = document.querySelector('.qa-option.active'); const s = getComputedStyle(a);
            return [s.color, s.backgroundColor, getComputedStyle(document.querySelector('.quick-add-list')).backgroundColor]; })()""")
        assert colors[0] != colors[1] and colors[1] != colors[2], colors          # the highlight shows and reads
        shot(p, f"list-{width}-{scheme}")
        assert p.errors == [], p.errors
    finally:
        p.close()
