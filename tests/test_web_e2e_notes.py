"""QoL-19 end-to-end (Playwright + Chromium) against the real API on the tracked starter plan (no local data needed):
week notes typed in the calendar's week dialog (the week cell's icon and first line at 1920 px, icon only at ~960 px,
the tooltip with it all), the plan's note carried onto the calendar by apply (placeholder, typed note wins, blank goes
back), the plan builder's week dialog and header icon, This week, and print with and without *Include notes*.
Desktop only: 1920 px and ~960 px. Skipped like the other browser tests without Playwright, Chromium or uvicorn.
ALEX_SCREENSHOTS=<folder> saves screenshots.
"""
import os
from pathlib import Path

import pytest

pytest.importorskip("playwright.sync_api", reason="Playwright is not installed (test-only)")
pytest.importorskip("uvicorn", reason="uvicorn is not installed")
from playwright.sync_api import expect  # noqa: E402

from test_web_e2e import Page  # noqa: E402  (the browser fixture is conftest's, one per run)
from test_web_e2e_volume_print import (  # noqa: E402,F401  (server: the starter plan applied; the helpers pump the page)
    NOW, PLAN, _PUMP, open_calendar, open_print, server, sheet, wait_for)

NOTE = "Tune-up 10K Sat: no long run\nSecond line, kept"
FIRST = "Tune-up 10K Sat: no long run"
PLAN_NOTE = "Plan says: cut-back week"


def shot(p, name):
    folder = os.environ.get("ALEX_SCREENSHOTS")
    if folder:
        Path(folder).mkdir(parents=True, exist_ok=True)
        p.page.wait_for_timeout(300)
        p.page.screenshot(path=str(Path(folder) / f"e2e-qol19-{name}.png"))


def week_api(server, monday):
    return next(w for w in server.call("GET", f"/api/weeks?from={monday}&to={monday}").json() if w["week_start"] == monday)


def cell(p, monday):
    return p.page.locator(f'.week-cell[data-week="{monday}"]')


def no_sideways(p):
    return p.no_sideways_scroll()


def set_plan_note(server, week, text):
    plan = server.call("GET", f"/api/plans/{PLAN}").json()
    notes = plan.get("week_notes") or [None] * plan["weeks"]
    notes[week - 1] = text
    plan["week_notes"] = notes
    r = server.call("PUT", f"/api/plans/{PLAN}", plan)
    assert r.status_code == 200, r.text


def test_type_a_week_note_see_it_on_the_cell_at_1920_and_960_and_clear_it(browser, server):
    p = open_calendar(browser, server, query="date=2026-11-15", width=1920, height=1300)
    try:
        monday = "2026-11-09"
        assert cell(p, monday).locator('[data-role="week-note"]').count() == 0
        cell(p, monday).click()
        area = p.page.locator('dialog [data-field="note"] textarea')
        area.wait_for()
        assert area.get_attribute("maxlength") == "500" and area.get_attribute("rows") == "3"
        area.fill(NOTE)
        p.page.locator("dialog button[data-action='save']").click()
        wait_for(lambda: week_api(server, monday)["note"] == NOTE, "the note")
        assert next(w for w in server.call("GET", "/api/workspace").json()["workspace"]["calendar_weeks"] if w["week_start"] == monday)["note"] == NOTE
        # 1920 px: the icon after the label and the first line under it; the tooltip has the whole note
        c = cell(p, monday)
        wait_for(lambda: c.locator('[data-role="week-note-icon"]').count() == 1, "the icon")
        text = c.locator('[data-role="week-note"]')
        expect(text).to_be_visible()
        expect(text).to_have_text(FIRST, use_inner_text=True)
        assert NOTE in c.get_attribute("title") and c.locator('[data-role="week-note-icon"]').get_attribute("title") == NOTE
        assert not text.evaluate("e => e.scrollWidth > e.clientWidth + 200")
        assert no_sideways(p)
        shot(p, "calendar-1920")
        # ~960 px: the icon only
        p.page.set_viewport_size({"width": 960, "height": 1300})
        p.page.wait_for_function("window.innerWidth === 960")
        c = cell(p, monday)
        expect(c.locator('[data-role="week-note-icon"]')).to_be_visible()
        expect(c.locator('[data-role="week-note"]')).to_be_hidden()
        assert no_sideways(p)
        shot(p, "calendar-960")
        # the dialog shows what was typed; blank clears it (and a week with no sessions can carry one too)
        c.click()
        area = p.page.locator('dialog [data-field="note"] textarea')
        area.wait_for()
        assert area.input_value() == NOTE
        area.fill("")
        p.page.locator("dialog button[data-action='save']").click()
        wait_for(lambda: week_api(server, monday)["note"] is None, "the note cleared")
        wait_for(lambda: cell(p, monday).locator('[data-role="week-note-icon"]').count() == 0, "the icon gone")
        assert p.errors == [], p.errors
    finally:
        p.close()


def test_a_plan_note_reaches_the_calendar_and_a_typed_note_wins_and_clears_back(browser, server):
    set_plan_note(server, 2, PLAN_NOTE)
    r = server.call("POST", f"/api/plans/{PLAN}/apply", {"anchor_date": "2027-06-13", "anchor": "race"})
    assert r.status_code in (200, 201), r.text
    # race on Sun 2027-06-13, 8 weeks: week 2 is the week of 2027-04-26
    monday = "2027-04-26"
    assert week_api(server, monday)["note"] == PLAN_NOTE
    p = open_calendar(browser, server, query="date=2027-04-28", width=1920, height=1300, ready=None)
    try:
        c = cell(p, monday)
        c.wait_for()
        assert c.locator('[data-role="week-note"]').inner_text() == PLAN_NOTE
        c.click()
        area = p.page.locator('dialog [data-field="note"] textarea')
        area.wait_for()
        assert area.input_value() == "" and area.get_attribute("placeholder") == PLAN_NOTE      # the plan's, as a placeholder
        area.fill("Mine instead")
        p.page.locator("dialog button[data-action='save']").click()
        wait_for(lambda: week_api(server, monday)["note"] == "Mine instead", "the typed note")
        wait_for(lambda: cell(p, monday).locator('[data-role="week-note"]').inner_text() == "Mine instead", "the cell")
        cell(p, monday).click()
        area = p.page.locator('dialog [data-field="note"] textarea')
        area.wait_for()
        area.fill("")
        p.page.locator("dialog button[data-action='save']").click()
        wait_for(lambda: week_api(server, monday)["note"] == PLAN_NOTE, "back to the plan's note")
        assert p.errors == [], p.errors
    finally:
        p.close()


def head(p, week):
    return p.page.locator(f".planGrid .wk-head[data-week='{week}']")


def test_the_plan_builder_week_dialog_has_a_note_and_the_header_an_icon(browser, server):
    p = Page(browser, server, width=1920, height=1300, now=NOW.isoformat())
    _PUMP[:] = [p]
    try:
        p.go(f"#/plans/{PLAN}")
        p.page.wait_for_selector(".planGrid [role='gridcell']", timeout=15000)
        assert head(p, 3).locator('[data-role="week-note"]').count() == 0
        head(p, 3).dblclick()
        area = p.page.locator('dialog [data-field="note"] textarea')
        area.wait_for()
        expect(area).to_have_attribute("maxlength", "500")
        area.fill("Race week:\nrest Friday")
        p.page.locator("dialog button[data-action='save']").click()
        icon = head(p, 3).locator('[data-role="week-note"]')
        icon.wait_for()
        expect(icon).to_have_attribute("title", "Race week:\nrest Friday")
        shot(p, "plan-builder-1920")
        btn = p.page.locator(".plan-head [data-action='save-plan']")
        wait_for(lambda: not btn.is_disabled(), "unsaved changes to save")
        btn.click()
        wait_for(lambda: p.page.locator(".plan-head [data-role='unsaved']").count() == 0, "the plan saved")
        notes = server.call("GET", f"/api/plans/{PLAN}").json()["week_notes"]
        assert notes[2] == "Race week:\nrest Friday" and notes.count(None) == len(notes) - 1
        # a week inserted before keeps the note with its week; clearing the only note removes the key
        p.page.locator(".plan-bar [data-action='insert-before']").click()
        wait_for(lambda: head(p, 4).locator('[data-role="week-note"]').count() == 1, "the note moved down one week")
        assert head(p, 3).locator('[data-role="week-note"]').count() == 0
        p.page.set_viewport_size({"width": 960, "height": 1300})
        p.page.wait_for_function("window.innerWidth === 960")
        expect(head(p, 4).locator('[data-role="week-note"]')).to_be_visible()
        assert no_sideways(p)
        shot(p, "plan-builder-960")
        head(p, 4).dblclick()
        area = p.page.locator('dialog [data-field="note"] textarea')
        area.wait_for()
        expect(area).to_have_value("Race week:\nrest Friday")
        area.fill("")
        p.page.locator("dialog button[data-action='save']").click()
        wait_for(lambda: head(p, 4).locator('[data-role="week-note"]').count() == 0, "the icon gone")
        btn.click()
        wait_for(lambda: p.page.locator(".plan-head [data-role='unsaved']").count() == 0, "the plan saved")
        assert not server.call("GET", f"/api/plans/{PLAN}").json().get("week_notes")
        assert p.errors == [], p.errors
    finally:
        p.close()


def test_this_week_shows_the_whole_note(browser, server):
    assert server.call("PUT", "/api/weeks/2026-11-02", {"note": NOTE}).status_code == 200
    p = open_calendar(browser, server, query="date=2026-11-04", width=1920, height=1300, ready=None)
    try:
        box = p.page.locator('[data-role="this-week"] [data-role="week-note"]')
        box.wait_for(timeout=15000)
        assert "Tune-up 10K Sat: no long run" in box.inner_text() and "Second line, kept" in box.inner_text()
        shot(p, "this-week-1920")
        p.page.set_viewport_size({"width": 960, "height": 1300})
        p.page.wait_for_function("window.innerWidth === 960")
        expect(box).to_be_visible()
        assert no_sideways(p)
        assert p.errors == [], p.errors
    finally:
        p.close()


def test_print_shows_the_note_under_the_label_only_with_include_notes(browser, server):
    assert server.call("PUT", "/api/weeks/2026-11-23", {"note": NOTE}).status_code == 200
    p = open_calendar(browser, server, query="date=2026-11-23", width=1920, height=1300)
    try:
        open_print(p)
        p.page.locator('footer [data-action="print"]').click()
        sheet(p).wait_for(state="attached", timeout=20000)
        n = sheet(p).locator('tr.ps-week[data-week="2026-11-23"] .ps-wnote')
        assert n.count() == 1 and n.inner_text() == NOTE
        assert sheet(p).locator('tr.ps-week[data-week="2026-11-30"] .ps-wnote').count() == 0      # a week without one
        assert n.evaluate("e => getComputedStyle(e).fontStyle") in ("italic", "normal")            # screen: the sheet is print-only
        p.page.reload()
        p.page.wait_for_selector(".week-cell[data-week]", timeout=15000)
        open_print(p)
        p.page.locator('.print-dialog label.check', has_text="notes").locator("input").uncheck()
        p.page.locator('footer [data-action="print"]').click()
        sheet(p).wait_for(state="attached", timeout=20000)
        assert sheet(p).locator(".ps-wnote").count() == 0
        assert p.errors == [], p.errors
    finally:
        p.close()
