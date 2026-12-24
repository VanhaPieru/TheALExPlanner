"""Tier B (QoL-8 season volume chart, QoL-13 printable plan) end-to-end tests in a real browser (Playwright +
Chromium), against the real API. Skipped like tests/test_web_e2e.py when Playwright, Chromium or uvicorn are missing.
The data is self-made: an empty workspace, the starter share file imported, its
"10K in 8 weeks" plan applied on a race date, two sessions before it, typed phases. The server's clock and the
browser's are fixed at Nov 4, 2026. Nothing logs into Garmin.

Checked, chart: one bar per week with the API's km, zero for a week with nothing, one segment per type in the type's
colour, phase names under the bars, race markers (final and tune-up), today's week, text alternatives (labels and a
table), a click and the keyboard jumping the calendar to a week, hide / show kept, following an edit, the empty state.
Checked, print: the dialog's choices, the sheet built from the API (weeks, sessions, totals, races, greyed days outside
the dates), the @page rule for A4 / Letter and the remembered choices, and the print stylesheet itself: the app hidden,
black on white even in the dark theme, a PDF of the right size and several pages for a long plan.
Set ALEX_SCREENSHOTS=<folder> for screenshots (1920 px and 960 px wide, light and dark).
"""
import datetime as dt
import json
import os
import re
from pathlib import Path

import pytest

pytest.importorskip("playwright.sync_api", reason="Playwright is not installed (test-only)")
pytest.importorskip("uvicorn", reason="uvicorn is not installed")
from playwright.sync_api import expect  # noqa: E402

from test_web_e2e import Page, Server  # noqa: E402  (the browser fixture is conftest's, one per run)

ROOT = Path(__file__).resolve().parents[1]
STARTER = ROOT / "examples" / "starter.alex.json"
NOW = dt.datetime(2026, 11, 4, 9, 30, 0)
RACE_DAY = "2027-01-17"               # a Sunday: week 8 of the plan starts Mon Jan 11, week 1 Mon Nov 23
PLAN = "plan_10k_8wk"
_PUMP = []


def _seed(srv):
    created = srv.call("POST", "/api/setup/data-folder", {"path": str(srv.folder), "create_workspace": True})
    assert created.status_code == 200, created.text
    file = json.loads(STARTER.read_text(encoding="utf-8"))
    r = srv.call("POST", "/api/exchange/import", {"file": file, "decisions": [], "apply": True})
    assert r.status_code == 200, r.text
    r = srv.call("POST", f"/api/plans/{PLAN}/apply", {"anchor_date": RACE_DAY, "anchor": "race"})
    assert r.status_code in (200, 201), r.text
    for date in ("2026-11-05", "2026-11-12"):                      # before the plan: the weeks of Nov 2 and Nov 9
        r = srv.call("POST", "/api/calendar", {"id": "", "date": date, "sport": "run", "workout": "wo_easy_run", "km": 6})
        assert r.status_code == 201, r.text
    for monday, phase in (("2026-11-23", "Base"), ("2026-11-30", "Base"), ("2026-12-07", "Build"), ("2026-12-14", "Build"),
                            ("2026-12-21", "Peak"), ("2026-12-28", "Peak"), ("2027-01-04", "Peak"), ("2027-01-11", "Peak")):
        r = srv.call("PUT", f"/api/weeks/{monday}", {"label": "", "phase": phase})
        assert r.status_code == 200, r.text


@pytest.fixture
def server(tmp_path):
    folder = tmp_path / "data"
    folder.mkdir()
    srv = Server(folder, tmp_path / "cfg", clock=lambda: NOW)
    _seed(srv)
    yield srv
    srv.stop()


@pytest.fixture
def empty(tmp_path):
    folder = tmp_path / "empty data"
    folder.mkdir()
    srv = Server(folder, tmp_path / "cfg_empty", clock=lambda: NOW)
    r = srv.call("POST", "/api/setup/data-folder", {"path": str(srv.folder), "create_workspace": True})
    assert r.status_code == 200, r.text
    yield srv
    srv.stop()


def open_calendar(browser, server, query="date=2026-11-15", width=1366, height=1300, scheme="light", ready=".vol-bar"):
    p = Page(browser, server, scheme=scheme, width=width, height=height, now=NOW.isoformat())
    _PUMP[:] = [p]
    p.go(f"#/calendar?{query}")
    p.page.wait_for_selector(".week-cell[data-week]", timeout=15000)
    if ready:
        p.page.wait_for_selector(ready, timeout=15000)
    return p


def wait_for(fn, what, timeout=30.0):
    """Poll fn() while serving the page's events (its network routes are Python callbacks: a plain sleep would stall them)."""
    import time
    end = time.time() + timeout
    while time.time() < end:
        v = fn()
        if v:
            return v
        _PUMP[0].page.wait_for_timeout(100)
    raise AssertionError(f"timed out waiting for {what}")


def shot(p, name):
    folder = os.environ.get("ALEX_SCREENSHOTS")
    if folder:
        p.page.wait_for_timeout(300)
        p.page.screenshot(path=str(Path(folder) / f"e2e-tierb-{name}.png"))


def weeks_api(server):
    return {w["week_start"]: w for w in server.call("GET", "/api/weeks").json()}


def rgb(hex_):
    h = hex_.lstrip("#")
    return "rgb({}, {}, {})".format(*(int(h[i:i + 2], 16) for i in (0, 2, 4)))


def bar(p, monday):
    return p.page.locator(f'.vol-bar[data-week="{monday}"]')


# ============================================================================= QoL-8: the volume chart
def test_chart_shows_weeks_types_phases_and_races(browser, server):
    p = open_calendar(browser, server)
    try:
        api = weeks_api(server)
        assert min(api) == "2026-11-02" and max(api) == "2027-01-11"
        bars = p.page.locator(".vol-bar")
        assert bars.count() == 11                                      # Nov 2 .. Jan 11, the empty week of Nov 16 included
        first = "2026-11-02"
        for monday in ("2026-11-02", "2026-11-09", "2026-11-23", "2026-12-21", "2027-01-11"):
            assert float(bar(p, monday).get_attribute("data-km")) == pytest.approx(api[monday]["km"], abs=0.1)
        expect(bar(p, "2026-11-16")).to_have_attribute("data-km", "0")
        assert bar(p, "2026-11-16").locator(".vol-seg").count() == 0
        # the plan's weeks, as the README of the examples lists them
        assert [round(api[m]["km"]) for m in ("2026-11-23", "2026-11-30", "2026-12-07", "2026-12-14", "2026-12-21", "2026-12-28", "2027-01-04", "2027-01-11")] \
            == [29, 34, 37, 37, 28, 40, 36, 32]
        # a week's segments: one per type with km, in that type's colour
        types = {t["key"]: t["color"] for t in server.call("GET", "/api/types").json()}
        week = api["2026-12-07"]
        used = [k for k, km in week["by_type_km"].items() if km > 0]
        assert len(used) >= 2
        segs = bar(p, "2026-12-07").locator(".vol-seg")
        assert segs.count() == len(used)
        colours = {segs.nth(i).get_attribute("data-type"): segs.nth(i).evaluate("e => getComputedStyle(e).backgroundColor") for i in range(segs.count())}
        assert colours == {k: rgb(types[k]) for k in used}
        # phases: three runs (typed over the plan's own), each named under the bars and spanning its weeks
        phases = p.page.locator(".vol-phase")
        assert [phases.nth(i).inner_text() for i in range(phases.count())] == ["Base", "Build", "Peak"]
        assert phases.nth(2).evaluate("e => e.style.gridColumn") == "8 / 12"
        assert phases.nth(0).evaluate("e => e.style.gridColumn") == "4 / 6"          # weeks 4 and 5 of the chart (Nov 23, Nov 30)
        assert bar(p, "2026-11-23").evaluate("e => e.classList.contains('ph-0')") and bar(p, "2026-12-07").evaluate("e => e.classList.contains('ph-1')")
        assert not bar(p, "2026-11-09").evaluate("e => e.classList.contains('ph-0') || e.classList.contains('ph-1')")
        # races: the final one (Jan 17, week of Jan 11) and the tune-up (Dec 27, week of Dec 21)
        final = p.page.locator(".vol-race.final[data-date]")
        other = p.page.locator(".vol-race.other[data-date]")
        assert final.count() == 1 and final.get_attribute("data-date") == RACE_DAY
        assert other.count() == 1 and other.get_attribute("data-date") == "2026-12-27"
        assert final.evaluate("e => e.style.gridColumn") == "11 / span 1" and other.evaluate("e => e.style.gridColumn") == "8 / span 1"
        assert "Final race" in final.get_attribute("title") and "Tune-up" in other.get_attribute("title")
        # today's week (Nov 4 is in the week of Nov 2) and the calendar's own weeks underlined
        assert bar(p, first).evaluate("e => e.classList.contains('is-today')")
        assert bar(p, first).evaluate("e => e.classList.contains('in-view')") and bar(p, "2026-11-23").evaluate("e => e.classList.contains('in-view')")
        assert not bar(p, "2026-12-14").evaluate("e => e.classList.contains('in-view')")
        # the legend names the types used and the race markers
        legend = p.page.locator(".vol-legend").inner_text()
        assert "Easy" in legend and "final race" in legend and "tune-up" in legend
        assert p.errors == [], p.errors
    finally:
        p.close()


def test_chart_has_text_alternatives(browser, server):
    p = open_calendar(browser, server)
    try:
        api = weeks_api(server)
        b = bar(p, "2026-12-21")
        label = b.get_attribute("aria-label")
        assert "Week of Dec 21" in label and f"{round(api['2026-12-21']['km'])} km" in label and "Tune-up race" in label
        assert b.get_attribute("title") == label
        assert p.page.locator('.vol-grid[role="group"]').get_attribute("aria-label")
        # the table lists the same rows (collapsed until opened)
        table = p.page.locator('[data-role="volume-table"]')
        assert table.evaluate("e => e.open") is False
        table.locator("summary").click()
        rows = table.locator("tbody tr")
        assert rows.count() == 11
        row = table.locator('tbody tr[data-week="2026-12-21"]')
        assert float(row.locator("td").nth(0).inner_text()) == pytest.approx(api["2026-12-21"]["km"], abs=0.1)
        expect(row.locator("td").nth(3)).to_contain_text("Tune-up", use_inner_text=True)
        # the readout says what is under the pointer, and the season's totals otherwise
        total = round(sum(w["km"] for w in api.values()))
        assert f"{total} km" in p.page.locator('[data-role="readout"]').inner_text()
        b.hover()
        expect(p.page.locator('[data-role="readout"]')).to_contain_text("Week of Dec 21", use_inner_text=True)
        p.page.mouse.move(5, 5)
        expect(p.page.locator('[data-role="readout"]')).to_contain_text("peak", use_inner_text=True)
        assert p.errors == [], p.errors
    finally:
        p.close()


def test_clicking_a_bar_or_pressing_enter_jumps_the_calendar_to_that_week(browser, server):
    p = open_calendar(browser, server)
    try:
        expect(p.page.locator(".fc-toolbar-title")).to_contain_text("November 2026", use_inner_text=True)
        bar(p, "2026-12-14").click()
        wait_for(lambda: "December 2026" in p.page.locator(".fc-toolbar-title").inner_text(), "the calendar moving to December")
        cell = p.page.locator('.week-cell[data-week="2026-12-14"]')
        cell.wait_for(timeout=15000)
        wait_for(lambda: bar(p, "2026-12-14").evaluate("e => e.classList.contains('in-view')"), "the week underlined")
        assert not bar(p, "2026-11-09").evaluate("e => e.classList.contains('in-view')")
        assert cell.evaluate("e => e.classList.contains('flash')")
        # the keyboard: arrows move between bars (one tab stop), Enter jumps
        bar(p, "2026-11-02").focus()
        p.page.keyboard.press("End")
        assert p.page.evaluate("document.activeElement.dataset.week") == "2027-01-11"
        p.page.keyboard.press("ArrowLeft")
        assert p.page.evaluate("document.activeElement.dataset.week") == "2027-01-04"
        p.page.keyboard.press("Enter")
        wait_for(lambda: "January 2027" in p.page.locator(".fc-toolbar-title").inner_text(), "the calendar moving to January")
        assert p.page.locator('.vol-bar[tabindex="0"]').count() == 1
        # in the week view the chart takes the week there
        p.go("#/calendar?date=2026-11-18&view=week")
        wait_for(lambda: p.page.locator(".fc-dayGridWeek-view").count() == 1, "the week view")
        wait_for(lambda: bar(p, "2026-11-16").evaluate("e => e.classList.contains('in-view')"), "the week in view")
        assert p.page.locator(".vol-bar.in-view").count() == 1
        assert p.errors == [], p.errors
    finally:
        p.close()


def test_chart_can_be_hidden_and_the_choice_is_kept(browser, server):
    p = open_calendar(browser, server)
    try:
        btn = p.page.locator('[data-action="toggle-volume"]')
        expect(btn).to_have_attribute("aria-expanded", "true")
        btn.click()
        expect(btn).to_have_attribute("aria-expanded", "false")
        expect(p.page.locator(".vol-grid")).to_be_hidden()
        p.page.reload()
        p.page.wait_for_selector('[data-action="toggle-volume"]', timeout=15000)
        wait_for(lambda: p.page.locator('[data-action="toggle-volume"]').get_attribute("aria-expanded") == "false", "the hidden chart kept")
        expect(p.page.locator(".vol-grid")).to_be_hidden()
        p.page.locator('[data-action="toggle-volume"]').click()
        p.page.wait_for_selector(".vol-grid", state="visible", timeout=15000)
        assert p.errors == [], p.errors
    finally:
        p.close()


def test_chart_follows_an_edit_made_in_the_app(browser, server):
    p = open_calendar(browser, server)
    try:
        assert p.page.locator(".vol-phase").count() == 3
        p.js("window.alex.api.put('/api/weeks/2026-11-09', {label: '', phase: 'Prep'})")
        wait_for(lambda: p.page.locator(".vol-phase").count() == 4, "the new phase on the chart")
        names = [p.page.locator(".vol-phase").nth(i).inner_text() for i in range(4)]
        assert names == ["Prep", "Base", "Build", "Peak"]
        assert p.errors == [], p.errors
    finally:
        p.close()


def test_chart_with_no_sessions_says_so(browser, empty):
    p = open_calendar(browser, empty, ready=".vol-empty")
    try:
        assert p.page.locator(".vol-bar").count() == 0
        expect(p.page.locator(".vol-empty")).to_contain_text("No weeks to chart", use_inner_text=True)
        assert p.errors == [], p.errors
    finally:
        p.close()


# ============================================================================= QoL-13: the printable plan
STUB = "window.__printed = 0; window.print = () => { window.__printed += 1; }; 0"      # the trailing 0: evaluate() would call a function result


def open_print(p):
    p.js(STUB)
    p.page.locator('[data-action="print-plan"]').click()
    p.page.locator('[data-role="print-dialog"]').wait_for(timeout=20000)


def pick(p, label_part):
    """Choose the option of 'What to print' whose label contains the text."""
    sel = p.page.locator('[data-field="what"] select')
    value = sel.evaluate("(s, part) => { const o = [...s.options].find((x) => x.textContent.includes(part)); return o ? o.value : null; }", label_part)
    assert value is not None, f"no option with {label_part!r}"
    sel.select_option(value)


def sheet(p):
    return p.page.locator("#print-sheet")


def test_print_dialog_offers_the_view_plans_phases_and_dates(browser, server):
    p = open_calendar(browser, server)
    try:
        open_print(p)
        options = p.page.locator('[data-field="what"] select').evaluate("s => [...s.options].map((o) => o.textContent)")
        assert options[0] == "The month on screen (November 2026)"
        assert any(o.startswith("10K in 8 weeks (Nov 24") for o in options)
        assert [o.split(" (")[0] for o in options if o.startswith(("Base (", "Build (", "Peak ("))] == ["Base", "Build", "Peak"]
        assert options[-1] == "Between two dates…"
        groups = p.page.locator('[data-field="what"] select').evaluate("s => [...s.querySelectorAll('optgroup')].map((g) => g.label)")
        assert groups == ["Applied plans", "Phases"]
        expect(p.page.locator('[data-role="month-row"]')).to_be_hidden()
        expect(p.page.locator('[data-role="dates-row"]')).to_be_hidden()
        pick(p, "Another month")
        expect(p.page.locator('[data-role="month-row"]')).to_be_visible()
        pick(p, "Between two dates")
        expect(p.page.locator('[data-role="dates-row"]')).to_be_visible()
        # a first date after the last one can't be printed
        p.page.locator('[data-field="from"] input').fill("2026-12-10")
        p.page.locator('[data-field="to"] input').fill("2026-12-01")
        p.page.locator('[data-field="to"] input').dispatch_event("change")
        expect(p.page.locator('footer [data-action="print"]')).to_be_disabled()
        expect(p.page.locator('[data-role="print-summary"]')).to_contain_text("Pick a valid", use_inner_text=True)
        p.page.locator('[data-field="to"] input').fill("2026-12-20")
        p.page.locator('[data-field="to"] input').dispatch_event("change")
        expect(p.page.locator('footer [data-action="print"]')).to_be_enabled()
        expect(p.page.locator('[data-role="print-summary"]')).to_contain_text("2 weeks", use_inner_text=True)      # Dec 10 to 20: the weeks of Dec 7 and Dec 14
        shot(p, "print-dialog")
        p.page.keyboard.press("Escape")
        assert p.js("window.__printed") == 0 and sheet(p).count() == 0
        assert p.errors == [], p.errors
    finally:
        p.close()


def test_print_a_plan_builds_the_sheet_from_the_api(browser, server):
    p = open_calendar(browser, server)
    try:
        open_print(p)
        pick(p, "10K in 8 weeks")
        p.page.locator('footer [data-action="print"]').click()
        sheet(p).wait_for(state="attached", timeout=20000)
        assert p.js("window.__printed") == 1
        api = weeks_api(server)
        entries = [e for e in server.call("GET", "/api/calendar", None).json() if e["from_plan"] and e["from_plan"]["plan"] == PLAN]
        assert len(entries) == 32
        expect(sheet(p).locator("h1")).to_have_text("10K in 8 weeks", use_inner_text=True)
        assert sheet(p).get_attribute("data-from") == "2026-11-24" and sheet(p).get_attribute("data-to") == RACE_DAY
        rows = sheet(p).locator("tr.ps-week")
        assert rows.count() == 8
        # each row: the week's own totals and its sessions, in the days they are on
        for monday in ("2026-11-23", "2026-12-21", "2027-01-11"):
            row = sheet(p).locator(f'tr.ps-week[data-week="{monday}"]')
            assert row.locator(".ps-wkm").inner_text() == f"{round(api[monday]['km'])} km"
            mine = [e for e in entries if monday <= e["date"] <= (dt.date.fromisoformat(monday) + dt.timedelta(days=6)).isoformat()]
            assert row.locator(".ps-session").count() == len(mine) == api[monday]["workouts"]
            for e in mine:
                assert row.locator(f'td[data-date="{e["date"]}"] .ps-session[data-entry="{e["id"]}"]').count() == 1
        assert sheet(p).locator(".ps-session").count() == 32
        assert sheet(p).locator(".ps-session.race").count() == 2                     # the tune-up and the final race
        expect(sheet(p).locator(f'td[data-date="{RACE_DAY}"] .ps-session')).to_contain_text("Race", use_inner_text=True)
        # the plan starts on Tue Nov 24: Monday Nov 23 is in the first week but outside the dates, so greyed
        assert sheet(p).locator('td[data-date="2026-11-23"]').evaluate("e => e.classList.contains('out')") is True
        assert sheet(p).locator('td[data-date="2026-11-24"]').evaluate("e => e.classList.contains('out')") is False
        assert sheet(p).locator("thead th").count() == 8
        assert sheet(p).locator(".ps-range").inner_text().endswith(f"{round(sum(e['km'] for e in entries))} km · 32 sessions")
        assert sheet(p).locator(".ps-legend span").count() >= 4 and "Printed" in sheet(p).locator(".ps-printed").inner_text()
        # the page rule follows the choices (A4 or Letter, landscape or portrait)
        style = p.page.locator("#print-page-style").inner_text()
        assert re.search(r"size: (A4|letter) landscape", style), style
        assert p.errors == [], p.errors
    finally:
        p.close()


def test_print_a_month_greys_the_days_outside_it_and_counts_only_its_own(browser, server):
    p = open_calendar(browser, server)
    try:
        open_print(p)
        p.page.locator('footer [data-action="print"]').click()                      # the month on screen: November 2026
        sheet(p).wait_for(state="attached", timeout=20000)
        expect(sheet(p).locator("h1")).to_have_text("November 2026", use_inner_text=True)
        assert sheet(p).get_attribute("data-from") == "2026-11-01" and sheet(p).get_attribute("data-to") == "2026-11-30"
        weeks = [r.get_attribute("data-week") for r in sheet(p).locator("tr.ps-week").all()]
        assert weeks == ["2026-10-26", "2026-11-02", "2026-11-09", "2026-11-16", "2026-11-23", "2026-11-30"]
        assert sheet(p).locator('td[data-date="2026-10-28"]').evaluate("e => e.classList.contains('out')")
        assert sheet(p).locator('td[data-date="2026-12-01"]').evaluate("e => e.classList.contains('out')")
        assert not sheet(p).locator('td[data-date="2026-11-05"]').evaluate("e => e.classList.contains('out')")
        # December's first days still show their sessions, so the week's total matches its row
        api = weeks_api(server)
        assert sheet(p).locator('tr.ps-week[data-week="2026-11-30"] .ps-wkm').inner_text() == f"{round(api['2026-11-30']['km'])} km"
        entries = server.call("GET", "/api/calendar").json()
        in_month = [e for e in entries if "2026-11-01" <= e["date"] <= "2026-11-30"]
        assert f"{round(sum(e['km'] for e in in_month))} km · {len(in_month)} sessions" in sheet(p).locator(".ps-range").inner_text()
        assert sheet(p).locator('td[data-date="2026-12-01"] .ps-session').count() == 1
        assert p.errors == [], p.errors
    finally:
        p.close()


def test_print_options_paper_orientation_notes_and_totals_are_kept(browser, server):
    note_day = "2026-11-12"
    entry = next(e for e in server.call("GET", "/api/calendar").json() if e["date"] == note_day)
    entry.update(note="Easy, talk freely", strength="Core 15 min")
    assert server.call("PUT", f"/api/calendar/{entry['id']}", entry).status_code == 200
    p = open_calendar(browser, server)
    try:
        open_print(p)
        p.page.locator('[data-field="paper"] label', has_text="Letter").click()
        p.page.locator('[data-field="orientation"] label', has_text="Portrait").click()
        p.page.locator('.print-dialog label.check', has_text="totals").locator("input").uncheck()
        p.page.locator('footer [data-action="print"]').click()
        sheet(p).wait_for(state="attached", timeout=20000)
        assert p.page.locator("#print-page-style").inner_text().startswith("@page { size: letter portrait;")
        assert sheet(p).locator(".ps-wkm").count() == 0 and "sessions" not in sheet(p).locator(".ps-range").inner_text()
        note = sheet(p).locator(f'td[data-date="{note_day}"] .ps-note')
        assert [note.nth(i).inner_text() for i in range(note.count())] == ["Easy, talk freely", "Strength: Core 15 min"]
        # a new window remembers the choices; notes can be left out
        p.page.reload()
        p.page.wait_for_selector(".week-cell[data-week]", timeout=15000)
        open_print(p)
        assert p.page.locator('[data-field="paper"] input[type=radio]:checked').evaluate("e => e.value") == "letter"
        assert p.page.locator('[data-field="orientation"] input[type=radio]:checked').evaluate("e => e.value") == "portrait"
        expect(p.page.locator('.print-dialog label.check', has_text="totals").locator("input")).not_to_be_checked()
        p.page.locator('.print-dialog label.check', has_text="notes").locator("input").uncheck()
        p.page.locator('footer [data-action="print"]').click()
        sheet(p).wait_for(state="attached", timeout=20000)
        assert sheet(p).locator(".ps-note").count() == 0
        assert p.errors == [], p.errors
    finally:
        p.close()


def pdf_info(data):
    """(page count, the first page's size in points) read from the PDF's raw bytes (Skia writes them uncompressed)."""
    pages = len(re.findall(rb"/Type\s*/Page(?![s\w])", data))
    box = re.search(rb"/MediaBox\s*\[\s*0\s+0\s+([\d.]+)\s+([\d.]+)\s*\]", data)
    return pages, (float(box.group(1)), float(box.group(2))) if box else None


@pytest.mark.parametrize("paper, orientation, size, want_pages", [("A4", "landscape", (841.9, 595.3), 2), ("Letter", "portrait", (612.0, 792.0), 1)])
def test_print_stylesheet_shows_only_the_sheet_on_the_right_paper(browser, server, paper, orientation, size, want_pages):
    p = open_calendar(browser, server, scheme="dark")
    try:
        open_print(p)
        pick(p, "10K in 8 weeks")
        p.page.locator(f'[data-field="paper"] label', has_text=paper).click()
        p.page.locator('[data-field="orientation"] label', has_text=orientation.capitalize()).click()
        p.page.locator('footer [data-action="print"]').click()
        sheet(p).wait_for(state="attached", timeout=20000)
        expect(sheet(p)).to_be_hidden()                                              # on screen it is never shown
        p.page.emulate_media(media="print")
        expect(sheet(p)).to_be_visible()
        assert p.page.evaluate("getComputedStyle(document.querySelector('.appbar')).display") == "none"
        assert p.page.evaluate("getComputedStyle(document.querySelector('main')).display") == "none"
        # the dark theme is for the screen: on paper it is black on white
        assert p.page.evaluate("getComputedStyle(document.body).backgroundColor") == "rgb(255, 255, 255)"
        assert p.page.evaluate("getComputedStyle(document.querySelector('#print-sheet .ps-name')).color") == "rgb(17, 17, 17)"
        assert p.page.evaluate("getComputedStyle(document.querySelector('#print-sheet th')).color") == "rgb(17, 17, 17)"
        data = p.page.pdf(prefer_css_page_size=True, print_background=True)
        pages, box = pdf_info(data)
        assert box is not None and box[0] == pytest.approx(size[0], abs=1) and box[1] == pytest.approx(size[1], abs=1), box
        assert pages == want_pages, pages                                              # eight weeks: two landscape pages, one portrait
        assert re.search(rb"/Type\s*/Page(?![s\w])", data)
        if os.environ.get("ALEX_SCREENSHOTS"):
            Path(os.environ["ALEX_SCREENSHOTS"], f"e2e-tierb-print-{paper.lower()}-{orientation}.pdf").write_bytes(data)
        assert p.errors == [], p.errors
    finally:
        p.close()


def test_a_month_fits_one_landscape_page_and_the_sheet_goes_away_after_printing(browser, server):
    p = open_calendar(browser, server)
    try:
        open_print(p)
        p.page.locator('footer [data-action="print"]').click()
        sheet(p).wait_for(state="attached", timeout=20000)
        p.page.emulate_media(media="print")
        pages, _ = pdf_info(p.page.pdf(prefer_css_page_size=True, print_background=True))
        assert pages == 1, pages
        p.page.emulate_media(media="screen")
        p.js("window.dispatchEvent(new Event('afterprint'))")
        assert sheet(p).count() == 0 and p.page.locator("#print-page-style").count() == 0
        assert p.js("document.body.classList.contains('printing-sheet')") is False
        # leaving the calendar drops a sheet that is still there
        open_print(p)
        p.page.locator('footer [data-action="print"]').click()
        sheet(p).wait_for(state="attached", timeout=20000)
        p.go("#/plans")
        wait_for(lambda: sheet(p).count() == 0, "the sheet removed on leaving")
        assert p.errors == [], p.errors
    finally:
        p.close()


@pytest.mark.screenshots                              # only with ALEX_SCREENSHOTS: python dev/screenshots.py
@pytest.mark.parametrize("width, scheme", [(1920, "light"), (1920, "dark"), (960, "light"), (960, "dark")])
def test_screenshots(browser, server, width, scheme):
    """Only meaningful with ALEX_SCREENSHOTS set: the calendar with its chart, light and dark, at 1920 and 960 px."""
    if not os.environ.get("ALEX_SCREENSHOTS"):
        pytest.skip("screenshots only")
    p = open_calendar(browser, server, query="date=2026-12-10", width=width, height=1200, scheme=scheme)
    try:
        p.page.wait_for_timeout(500)
        shot(p, f"calendar-{width}-{scheme}")
        p.page.locator('[data-role="volume-table"] summary').click()
        shot(p, f"calendar-table-{width}-{scheme}")
    finally:
        p.close()
