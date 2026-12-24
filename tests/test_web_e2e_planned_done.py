"""QoL-18 B5 end-to-end tests of the planned-vs-done screens in a real browser (Playwright + Chromium) against the real API
on a throw-away copy of the JSON fixture workspace (tests/fixtures/workspace_wpd.json) and the
fake in-memory Garmin (tests/fakes.py): never the network, never the real token folder. Skipped like
tests/test_web_e2e.py when Playwright, Chromium or uvicorn are missing. Server and browser clocks are fixed at Tue
Nov 24, 2026.

The plan (docs/planned-vs-done.md#screens, D-W269, D-W292): Mon Nov 23 a frozen VO2 session (11 km) that a structured
run of 5 km took (short), Sun Nov 22 a free run no session took (extra), Sat Nov 21 a ride (other), Fri Nov 20 a frozen
session nobody ran (missed), Sun Nov 1 a frozen session already linked in the fixture (done), today a session not yet run.

Checked: the start prompt (shown when a read is due, Not now, no Garmin call from opening the page, Read asking the first
start date); the progress line with Cancel; what a read says; the chip marks, the dashed extra chip and the grey chip of
another sport (off until asked for) at 1920 px; the week totals, This week, the volume chart; the day editor's Done
section (comparison table, step table with in-target marks, chart, Unlink / Not done / Change… as one Ctrl+Z each, an
extra linked from its chip); Fetch details after Forget; Settings (no position kept, Forget with a confirm); miles; 960 px
wide with no sideways scroll; light and dark. Set ALEX_SCREENSHOTS=<folder> to save screenshots.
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

import fakes  # noqa: E402
from test_web_e2e import Page, Server  # noqa: E402

FakeGarmin = fakes.install()

from conftest import ROOT  # noqa: E402

from alex import garmin as G  # noqa: E402
from alex import garmin_sync as GS  # noqa: E402
from alex.store import Store  # noqa: E402

FIXTURE = ROOT / "tests" / "fixtures" / "workspace_wpd.json"
NOW = dt.datetime(2026, 11, 24, 9, 30, 0)
STRUCTURED = "c_7f3a9c01"            # Mon Nov 23, frozen, pushed as Garmin workout 1000000002
OLD = "c_3k9x2m"                     # Sun Nov 1, frozen, linked in the fixture (done)
PROMPT = '[data-role="activity-read"]'
DONE = 'dialog[open] [data-role="done"]'
#: the activity methods a read or a fetch calls (never from opening a page, linking or unlinking)
ACTIVITY_METHODS = ("get_activities_by_date", "get_activity", "get_activity_laps", "get_activity_details",
                    "get_activity_weather", "get_activity_hr_in_timezones")


@pytest.fixture
def server(tmp_path, monkeypatch):
    fakes.install()
    FakeGarmin.reset()
    GS.reset()
    monkeypatch.setattr(G, "PAUSE", 0)
    tokens = tmp_path / "tokens"
    tokens.mkdir()
    (tokens / GS.TOKEN_FILE).write_text("{}", encoding="utf-8")
    monkeypatch.setenv(GS.TOKENSTORE_ENV, str(tokens))
    folder = tmp_path / "data"
    data = json.loads(FIXTURE.read_text(encoding="utf-8"))
    Store(folder).create(data)
    srv = Server(folder, tmp_path / "cfg", clock=lambda: NOW)
    srv.tokens = tokens
    srv.ids = {}
    for key, date, workout, km in (("missed", "2026-11-20", "wo_ga", 6), ("today", "2026-11-24", "wo_vo2", 10), ("late", "2026-11-28", "wo_ga", 12.5)):
        r = srv.call("POST", "/api/calendar", {"id": "", "date": date, "sport": "run", "workout": workout, "km": km})
        assert r.status_code == 201, r.text
        srv.ids[key] = r.json()["id"]
    FakeGarmin.add_structured_run("2026-11-23", workout_id=1000000002)
    FakeGarmin.add_free_run("2026-11-22")
    FakeGarmin.add_other_activity("2026-11-21")
    FakeGarmin.add_activity("2026-11-01", 10.0, 55)
    FakeGarmin.CALLS.clear()
    yield srv
    srv.stop()
    FakeGarmin.reset()
    GS.reset()


def calls():
    return sum(FakeGarmin.CALLS[m] for m in ACTIVITY_METHODS)


def read_via_api(server):
    """What the person does with the prompt, done from outside the page: the first read, from Oct 27."""
    r = server.call("POST", "/api/activities/read", {"from": "2026-10-27"})
    assert r.status_code == 200, r.text
    return r.json()


def open_home(browser, server, width=1920, height=1080, scheme="light", query="date=2026-11-24", timezone=None):
    p = Page(browser, server, scheme=scheme, width=width, height=height, now=NOW.isoformat(), timezone=timezone)
    p.go(f"#/calendar?{query}")
    p.page.wait_for_selector('[data-role="this-week"] .tw-days', timeout=15000)
    p.page.wait_for_selector(".fc-event.chip", timeout=15000)
    return p


def chip(p, entry_id):
    return p.page.locator(f'.calendar-box .fc-event[data-entry="{entry_id}"]')


def shot(p, name):
    shots = os.environ.get("ALEX_SCREENSHOTS")
    if shots:
        p.page.wait_for_timeout(300)
        p.page.screenshot(path=str(Path(shots) / f"qol18-{name}.png"), full_page=True)


def shot_element(locator, name):
    shots = os.environ.get("ALEX_SCREENSHOTS")
    if shots:
        locator.scroll_into_view_if_needed()
        locator.page.wait_for_timeout(300)
        locator.screenshot(path=str(Path(shots) / f"qol18-{name}.png"))


def toast_text(p):
    return p.page.locator("#toasts .toast .msg").all_inner_texts()


def wait_toast(p, text):
    expect(p.page.locator("#toasts .toast .msg", has_text=text).first).to_be_visible()


def undo(p):
    p.page.evaluate("() => document.activeElement && document.activeElement.blur && document.activeElement.blur()")
    p.page.keyboard.press("Control+z")


# ----------------------------------------------------------------------------- the start prompt and the read
def test_prompt_when_due_not_now_and_no_call_until_read(browser, server):
    p = open_home(browser, server)
    try:
        # a read is due (never read, a saved login): a prompt that blocks nothing, and not a single activity call
        expect(p.page.locator(f'{PROMPT} [data-role="prompt-text"]')).to_contain_text("since")
        expect(p.page.locator(f'{PROMPT} [data-role="prompt-text"]')).to_contain_text("Oct 27")
        assert calls() == 0 and FakeGarmin.ACTIVITY_CALLS == []
        # before a first read a past session nobody linked is not "missed": it just hasn't been read yet
        assert chip(p, server.ids["missed"]).locator(".chip-mark").count() == 0
        p.page.click('.calendar-box .fc-event[data-entry] >> nth=0')           # the page works while the prompt is up
        expect(p.page.locator("dialog[open]")).to_be_visible()
        p.page.keyboard.press("Escape")
        shot(p, "prompt")
        p.page.click('[data-action="prompt-not-now"]')
        expect(p.page.locator(PROMPT)).to_be_hidden()
        p.go("#/sync?tab=logbook")
        p.page.wait_for_selector('[data-role="activities"]')
        p.go("#/calendar?date=2026-11-24")
        p.page.wait_for_selector(".fc-event.chip")
        expect(p.page.locator(PROMPT)).to_be_hidden()                          # asked once per start
        assert calls() == 0
        # the next start asks again
        p.page.reload()
        p.page.wait_for_selector("html[data-ready='1']")
        expect(p.page.locator(f'{PROMPT} [data-role="prompt-text"]')).to_be_visible()
        assert calls() == 0 and p.external == [] and p.errors == []
    finally:
        p.close()


def test_first_read_asks_for_a_start_date_and_says_what_happened(browser, server):
    p = open_home(browser, server)
    try:
        p.page.click('[data-action="prompt-read"]')
        dlg = p.page.locator("dialog[open] [data-role='first-read']")
        expect(dlg).to_be_visible()
        expect(p.page.locator("dialog[open] input[type=date]")).to_have_value("2026-10-27")       # 28 days back
        p.page.click('dialog[open] [data-action="read"]')
        wait_toast(p, "linked to a session")
        text = " ".join(toast_text(p))
        assert "Read 4 activities since Oct 27" in text and "4 new" in text and "1 linked to a session" in text, text
        expect(p.page.locator(PROMPT)).to_be_hidden()
        assert calls() > 0
        # the marks arrive without a reload
        expect(chip(p, STRUCTURED).locator(".chip-mark.mark-short")).to_be_visible()
        assert p.errors == [] and p.external == []
        # a second read of the same days says there is nothing new, and does not ask for a date again
        p.page.click('[data-action="read-activities"]')
        wait_toast(p, "Nothing new")
        assert p.page.locator("dialog[open]").count() == 0
        # the saved list is damaged: the read says it and brings the last 28 days back
        (server.folder / "garmin-cache" / "activities.json").write_text("{", encoding="utf-8")
        p.page.click('[data-action="read-activities"]')
        wait_toast(p, "is damaged or missing, so everything since Oct 27")
        assert p.errors == []
    finally:
        p.close()


def test_progress_line_and_cancel(browser, server, monkeypatch):
    for d in ("2026-11-10", "2026-11-11", "2026-11-12", "2026-11-13"):
        FakeGarmin.add_free_run(d)
    monkeypatch.setattr(G, "PAUSE", 0.3)                    # slow enough to press Cancel mid-read
    p = open_home(browser, server)
    try:
        p.page.click('[data-action="read-activities"]')
        p.page.click('dialog[open] [data-action="read"]')
        line = p.page.locator(f'{PROMPT} [data-role="progress"]')
        expect(line).to_contain_text("Reading activities")
        expect(line).to_contain_text("/")                    # "2/8 · …": the progress of GET /api/garmin/progress
        p.page.click(f'{PROMPT} [data-action="cancel-read"]')
        wait_toast(p, "Stopped by you")
        expect(p.page.locator(PROMPT)).to_be_hidden()
        done = server.call("GET", "/api/activities").json()
        assert 0 < len([a for a in done if a["detail"] == "full"]) < 7           # what was read is kept, the rest waits
        st = server.call("GET", "/api/garmin/status").json()
        assert st["last_activities_read"] is None or st["last_activities_read"] < "2026-11-24"    # resumes next time
    finally:
        p.close()


@pytest.mark.parametrize("width", [1920, 960])
def test_fetch_details_fetches_every_run_left_beside_the_edits_and_cancel_keeps_what_was_fetched(browser, server, monkeypatch, width):
    """*Fetch details from…* fetches every run left in one run; its button says how many. It can take
    long, so it runs beside the write queue: an edit made meanwhile is saved at once. Cancel keeps what was fetched."""
    for d in range(1, 7):
        FakeGarmin.add_free_run(f"2026-09-{d:02d}")
    r = server.call("POST", "/api/activities/read", {"from": "2026-09-01"})   # listed; older than 28 days: no detail yet
    assert r.status_code == 200 and r.json()["without_detail"] == 6, r.text
    monkeypatch.setattr(G, "PAUSE", 0.3)                    # 1.5 s a run: slow enough to edit and Cancel mid-fetch
    p = Page(browser, server, width=width, height=1000, now=NOW.isoformat())
    try:
        p.go("#/sync?tab=logbook")
        panel = p.page.locator('[data-pane="logbook"] [data-role="activities"]')
        fetch = panel.locator('[data-action="fetch-details"]')
        expect(panel.locator('[data-field="activities_fetch"] input[type="date"]')).to_have_value("2026-09-01")
        expect(fetch).to_have_text("Fetch details for 6 runs")
        fetch.click()
        expect(p.page.locator("dialog[open]")).to_contain_text("6 runs from")
        p.page.click('dialog[open] [data-action="true"]')
        line = p.page.locator(f'{PROMPT} [data-role="progress"]')
        expect(line).to_contain_text("/6")                   # "2/6 · Reading activities: …"
        took = p.page.evaluate("""async (id) => {
            const api = await import('/api.js');
            const e = await api.get(`/api/calendar/${id}`);
            const t0 = Date.now();
            await api.put(`/api/calendar/${id}`, { ...e, note: "edited during the fetch" });
            return Date.now() - t0;
        }""", server.ids["late"])
        assert took < 1500, took                             # not queued behind the fetch
        expect(line).to_be_visible()                         # still fetching
        assert server.call("GET", f"/api/calendar/{server.ids['late']}").json()["note"] == "edited during the fetch"
        p.page.click(f'{PROMPT} [data-action="cancel-read"]')
        wait_toast(p, "Stopped by you")
        done = [a for a in server.call("GET", "/api/activities").json() if a["start_local"].startswith("2026-09")]
        fetched = len([a for a in done if a["detail"] == "full"])
        assert 0 < fetched < 6                               # what was fetched is kept, the rest waits
        expect(fetch).to_have_text(f"Fetch details for {6 - fetched} run" + ("s" if 6 - fetched > 1 else ""))
        p.no_sideways_scroll()
        shot(p, f"sync-fetch-all-{width}")
        assert p.errors == [] and p.external == []
    finally:
        p.close()


# ----------------------------------------------------------------------------- the calendar, week totals, This week
def test_chip_marks_extras_other_activities_and_totals(browser, server):
    read_via_api(server)
    weeks = {w["week_start"]: w for w in server.call("GET", "/api/weeks?from=2026-11-16&to=2026-11-29").json()}
    assert weeks["2026-11-23"]["done_km"] > 0 and weeks["2026-11-16"]["extra_km"] > 0
    p = open_home(browser, server)
    try:
        # a mark at the end of each chip: short (↓), missed (✕), done (✓); today, not yet: nothing
        expect(chip(p, STRUCTURED).locator(".chip-mark.mark-short")).to_have_text("↓")
        expect(chip(p, server.ids["missed"]).locator(".chip-mark.mark-missed")).to_have_text("✕")
        expect(chip(p, OLD).locator(".chip-mark.mark-done")).to_have_text("✓")
        assert chip(p, server.ids["today"]).locator(".chip-mark").count() == 0
        assert "Short: 5.1 of 11 km" in chip(p, STRUCTURED).get_attribute("title")
        assert "Missed" in chip(p, server.ids["missed"]).get_attribute("title")
        assert "Done: 10 of 10 km" in chip(p, OLD).get_attribute("title")
        # the run no session took: a dashed chip with its own text; the ride stays hidden until asked for
        extra = p.page.locator(".calendar-box .fc-event.chip-activity.extra")
        expect(extra.filter(has_text="Run · 4.1 km")).to_have_count(1)
        assert p.page.locator(".calendar-box .fc-event.chip-activity.other").count() == 0
        expect(p.page.locator('[data-role="marks-legend"]')).to_be_visible()
        p.page.check('[data-role="show-other"] input')
        grey = p.page.locator(".calendar-box .fc-event.chip-activity.other")
        expect(grey).to_have_count(1)
        assert grey.inner_text() == "Ride · 0:25"
        # other sports never count: the week's done km is the two runs only
        wk = p.page.locator('.week-cell[data-week="2026-11-23"] [data-role="week-done"]')
        expect(wk).to_contain_text("done")
        assert abs(float(re.search(r"([\d.]+) km", wk.inner_text()).group(1)) - weeks["2026-11-23"]["done_km"]) < 0.51
        expect(p.page.locator('.week-cell[data-week="2026-11-16"] [data-role="week-done"]')).to_contain_text("4 km done")
        # This week: "planned · done", the meter showing done, the chip's mark
        line = p.page.locator('[data-role="this-week"] [data-role="km"]').inner_text()
        assert re.fullmatch(r"[\d.]+ km planned · [\d.]+ km done", line), line
        planned = sum(r["km"] for r in server.call("GET", "/api/calendar?from=2026-11-23&to=2026-11-29&resolved=true").json())
        share = round(weeks["2026-11-23"]["done_km"] / planned * 100)
        assert p.page.locator('[data-role="this-week"] [data-role="meter"]').get_attribute("data-share") == str(share)
        expect(p.page.locator(f'[data-role="this-week"] .tw-day[data-date="2026-11-23"] .chip-mark.mark-short')).to_be_visible()
        # the volume chart: a done marker on the weeks that have runs, a Done column in its table
        bar = p.page.locator('.vol-bar[data-week="2026-11-23"] .vol-done')
        expect(bar).to_have_count(1)
        p.page.click('[data-role="volume-table"] summary')
        expect(p.page.locator('[data-role="volume-table"] th', has_text="Done")).to_be_visible()
        expect(p.page.locator('[data-role="volume-table"] tr[data-week="2026-11-23"] [data-col="done"]')).to_have_text(re.compile(r"\d"))
        assert "done" in p.page.locator('.vol-bar[data-week="2026-11-23"]').get_attribute("aria-label")
        # the week dialog
        p.page.click('.week-cell[data-week="2026-11-23"]')
        expect(p.page.locator('dialog[open] [data-role="week-done-line"]')).to_contain_text("planned")
        p.page.keyboard.press("Escape")
        p.no_sideways_scroll()
        shot(p, "calendar-1920")
        assert p.errors == [] and p.external == []
    finally:
        p.close()


def test_960_wide_calendar_and_dark_theme(browser, server):
    read_via_api(server)
    for width, scheme in ((960, "light"), (1920, "dark"), (960, "dark")):
        p = open_home(browser, server, width=width, height=1000, scheme=scheme)
        try:
            expect(chip(p, STRUCTURED).locator(".chip-mark.mark-short")).to_be_visible()
            expect(p.page.locator(".calendar-box .fc-event.chip-activity.extra").first).to_be_visible()
            expect(p.page.locator('.week-cell[data-week="2026-11-23"] [data-role="week-done"]')).to_be_visible()
            p.no_sideways_scroll()
            # the mark is readable in this theme: its text colour differs from its background
            colours = p.js("""() => { const m = document.querySelector('.fc-event .chip-mark.mark-short');
                const s = getComputedStyle(m); return [s.color, s.backgroundColor]; }""")
            assert colours[0] != colours[1]
            shot(p, f"calendar-{width}-{scheme}")
            assert p.errors == []
        finally:
            p.close()


# ----------------------------------------------------------------------------- the day editor's Done section
def open_day(p, entry_id):
    chip(p, entry_id).click()
    p.page.wait_for_selector(f"{DONE} [data-role='status']")
    return p.page.locator(DONE)


def test_done_section_tables_chart_and_a_run_you_unlink_and_link_back(browser, server):
    read_via_api(server)
    before = calls()
    p = open_home(browser, server)
    try:
        sec = open_day(p, STRUCTURED)
        rec = server.call("GET", f"/api/calendar/{STRUCTURED}/planned-vs-done").json()
        n_steps = len(rec["steps"])
        assert rec["alignment"] == "steps" and n_steps >= 8
        expect(sec.locator('[data-role="status"]')).to_contain_text("Short")
        expect(sec.locator('[data-role="headline"]')).to_contain_text("Morning Run")
        expect(sec.locator('[data-role="open-garmin"]')).to_have_attribute("href", re.compile(r"^https://connect\.garmin\.com/modern/activity/\d+$"))
        # planned | done | difference: distance, time, pace (planned labelled estimate), heart rate
        cmp_ = sec.locator('[data-role="compare"]')
        assert cmp_.locator("tbody tr").count() == 4
        expect(cmp_.locator('tr[data-row="distance"]')).to_contain_text("11 km")
        expect(cmp_.locator('tr[data-row="distance"]')).to_contain_text("5.05 km")
        expect(cmp_.locator('tr[data-row="distance"]')).to_contain_text("−5.95 km")
        expect(cmp_.locator('tr[data-row="pace"] th')).to_contain_text("estimate")
        expect(cmp_.locator('tr[data-row="hr"]')).to_contain_text("149 bpm")
        # the step table: one row per planned step, the target, what was run, the in-target mark and Garmin's score
        steps = sec.locator('[data-role="steps"] tbody tr')
        assert steps.count() == n_steps
        first, second = steps.nth(0), steps.nth(1)
        expect(first).to_have_attribute("data-intime", "yes")
        expect(first.locator(".in-target.yes")).to_be_visible()
        expect(second).to_have_attribute("data-intime", "no")
        expect(second.locator(".in-target.no")).to_contain_text("22 s/km")          # faster than the range (−)
        expect(second).to_contain_text("3:53 /km")                                          # what was run, against the 4:15-4:25 target
        expect(first.locator("td").last).to_have_text(str(rec["steps"][0]["compliance_score"]))
        expect(second.locator("th .tag")).to_have_count(0)                               # intensity tag only when Garmin's differs
        # the chart: pace and heart rate over time, from the series route
        expect(sec.locator('[data-role="chart"] svg path.pace')).to_have_count(1)
        expect(sec.locator('[data-role="chart"] svg path.hr')).to_have_count(1)
        shot(p, "done-section-1920")
        shot_element(sec, "done-section-element")
        # Unlink: one undoable change; the run becomes an extra and the session counts as missed
        sec.locator('[data-action="unlink"]').click()
        expect(sec.locator('[data-role="not-linked"]')).to_be_visible()
        expect(sec.locator('[data-role="status"]')).to_contain_text("Missed")
        expect(chip(p, STRUCTURED).locator(".chip-mark.mark-missed")).to_be_visible()
        assert server.call("GET", "/api/garmin/status").json()["last_activities_read"] == "2026-11-24"
        undo(p)
        expect(sec.locator('[data-role="headline"]')).to_be_visible()                  # Ctrl+Z: linked again, as it was
        expect(chip(p, STRUCTURED).locator(".chip-mark.mark-short")).to_be_visible()
        # Not done: the session is marked, never linked by itself; Clear reopens it; Ctrl+Z undoes each
        sec.locator('[data-action="not-done"]').click()
        expect(sec.locator('[data-role="status"]')).to_contain_text("Marked not done")
        expect(sec.locator('[data-role="not-linked"]')).to_contain_text("never linked automatically")
        undo(p)
        expect(sec.locator('[data-role="headline"]')).to_be_visible()
        # Change…: the runs within three days; link the free run of Sunday instead, then undo
        sec.locator('[data-action="change"]').click()
        rows = p.page.locator('dialog[open] [data-role="link-list"] li')
        expect(rows).to_have_count(2)
        expect(p.page.locator('dialog[open] [data-role="link-list"] li .tag.ok')).to_have_count(1)     # the one linked now
        rows.filter(has_text="Easy Run").locator('[data-action="link-this"]').click()
        expect(sec.locator('[data-role="headline"]')).to_contain_text("Easy Run")
        expect(sec.locator('[data-role="shift"]')).to_contain_text("a day early")
        undo(p)
        expect(sec.locator('[data-role="headline"]')).to_contain_text("Morning Run")
        # none of it called Garmin
        assert calls() == before
        assert p.errors == [] and p.external == []
    finally:
        p.close()


@pytest.mark.parametrize("width", [1920, 960])
def test_a_run_done_a_day_late_shows_on_both_days(browser, server, width):
    """Planned Friday, run Saturday: Friday's mark names Saturday, and Saturday shows the run and what it was for."""
    friday = server.ids["missed"]
    late = FakeGarmin.add_activity("2026-11-21", 6.0, 33)
    monday = FakeGarmin.add_activity("2026-11-23", 7.0, 40)
    read_via_api(server)
    rows = {r["id"]: r for r in server.call("GET", "/api/activities").json()}
    assert rows[late]["entry"] == friday and rows[monday]["status"] == "extra"
    p = open_home(browser, server, width=width)
    try:
        mark = chip(p, friday).locator(".chip-mark.mark-done")
        expect(mark).to_have_text("✓ Sat")
        expect(mark).to_have_attribute("aria-label", "Done on Sat")
        assert "a day late, on Sat, Nov 21" in chip(p, friday).get_attribute("title")
        cell = p.page.locator('.calendar-box td.fc-daygrid-day[data-date="2026-11-21"]')
        moved = cell.locator(".fc-event.chip-activity.moved")
        expect(moved).to_have_text("Run · 6 km, planned Fri")
        assert "done for the session of Fri, Nov 20" in moved.get_attribute("title")
        # a run done on its own day has no second chip, and its mark no day
        expect(p.page.locator(".calendar-box .chip-activity.moved")).to_have_count(1)
        expect(chip(p, STRUCTURED).locator(".chip-mark")).to_have_text("↓")
        p.no_sideways_scroll()
        shot(p, f"moved-{width}")
        # a click opens the session it was for
        moved.click()
        expect(p.page.locator(f'{DONE} [data-role="shift"]')).to_have_text("a day late, on Sat, Nov 21")
        p.page.keyboard.press("Escape")
        expect(p.page.locator("dialog[open]")).to_have_count(0)
        # linked by hand to Monday's run instead: This week shows it although its session is in the week before
        r = server.call("PUT", f"/api/calendar/{friday}/actual", {"activity_id": monday})
        assert r.status_code == 200, r.text
        p.page.reload()
        p.page.wait_for_selector("html[data-ready='1']")
        tw = p.page.locator(f'[data-role="this-week"] .tw-day[data-date="2026-11-23"] [data-moved-from="{friday}"]')
        expect(tw).to_contain_text("Run · 7 km, planned Fri")
        expect(chip(p, friday).locator(".chip-mark")).to_have_text(re.compile("Mon$"))
        expect(cell.locator(".chip-activity.moved")).to_have_count(0)
        p.no_sideways_scroll()
        shot(p, f"moved-this-week-{width}")
        tw.locator(".chip").click()
        expect(p.page.locator(f'{DONE} [data-role="shift"]')).to_contain_text("3 days late")
        assert p.errors == [] and p.external == []
    finally:
        p.close()


def test_an_extra_run_is_linked_from_its_chip(browser, server):
    read_via_api(server)
    # unlink the structured run (a user change), so it is an extra that no read links again
    assert server.call("DELETE", f"/api/calendar/{STRUCTURED}/actual", headers={"If-Match": server.call("GET", "/api/workspace").json()["etag"]}).status_code == 200
    p = open_home(browser, server)
    try:
        extra = p.page.locator(".calendar-box .fc-event.chip-activity.extra").filter(has_text="Run · 5.1 km")
        expect(extra).to_have_count(1)
        extra.click()
        pop = p.page.locator('dialog[open] [data-role="activity-popover"]')
        expect(pop).to_contain_text("Morning Run")
        sessions = pop.locator('[data-role="link-sessions"] li')
        assert sessions.count() >= 1
        pop.locator(f'[data-role="link-sessions"] li[data-entry="{STRUCTURED}"]').locator('[data-action="link-to"]').click()
        expect(chip(p, STRUCTURED).locator(".chip-mark.mark-short")).to_be_visible()
        expect(p.page.locator(".calendar-box .fc-event.chip-activity.extra").filter(has_text="Run · 5.1 km")).to_have_count(0)
        undo(p)
        expect(p.page.locator(".calendar-box .fc-event.chip-activity.extra").filter(has_text="Run · 5.1 km")).to_have_count(1)
        assert p.errors == []
    finally:
        p.close()


def test_the_popup_of_an_extra_run_lists_the_day_before_across_the_autumn_clock_change(browser, server):
    """Fix pack 2 m14: Sun Nov 1, 2026 is 25 hours long where the clocks go back that day; a run of Mon Nov 2 still lists the Nov 1 session."""
    FakeGarmin.add_activity("2026-11-02", 7.3, 40)
    read_via_api(server)
    p = open_home(browser, server, query="date=2026-11-02", timezone="America/Toronto")
    try:
        extra = p.page.locator(".calendar-box .fc-event.chip-activity.extra").filter(has_text="Run · 7.3 km")
        expect(extra).to_have_count(1)
        extra.click()
        pop = p.page.locator('dialog[open] [data-role="activity-popover"]')
        expect(pop.locator(f'[data-role="link-sessions"] li[data-entry="{OLD}"]')).to_have_count(1)
        p.page.keyboard.press("Escape")
        assert p.errors == []
    finally:
        p.close()


@pytest.mark.parametrize("width", [1920, 960])
def test_the_popup_of_an_extra_run_shows_the_done_view_and_a_grey_chip_keeps_its_summary(browser, server, width):
    """Fix pack 1 (fix 12): the dashed chip's popup is the Done section's view (headline with Open in Garmin Connect, the
    done numbers without Planned / Difference, the laps, the chart), the link part stays below; without full detail it
    offers Fetch details; the grey chip of another sport keeps its one-line summary."""
    read_via_api(server)
    folder = server.folder / "garmin-cache" / "activities"
    p = open_home(browser, server, width=width)
    try:
        extra = p.page.locator(".calendar-box .fc-event.chip-activity.extra").filter(has_text="Run · 4.1 km")
        expect(extra).to_have_count(1)
        extra.click()
        pop = p.page.locator('dialog[open] [data-role="activity-popover"]')
        sec = pop.locator('[data-role="activity-done"]')
        expect(sec.locator('[data-role="headline"]')).to_be_visible()
        expect(sec.locator('[data-role="open-garmin"]')).to_have_text("Open in Garmin Connect")
        assert "connect.garmin.com/modern/activity/" in sec.locator('[data-role="open-garmin"]').get_attribute("href")
        cmp = sec.locator('[data-role="compare"]')
        expect(cmp.locator("thead th")).to_have_text(["", "Done"])                        # no Planned, no Difference
        for row in ("distance", "time", "pace", "hr"):
            expect(cmp.locator(f'tr[data-row="{row}"] td')).to_have_count(1)
        expect(cmp.locator('tr[data-row="distance"] td')).to_contain_text("4.1")
        assert cmp.locator('tr[data-row="hr"] td').inner_text() != "—"
        expect(sec.locator('[data-role="laps"] tbody tr')).to_have_count(2)                # the free run's two laps
        expect(sec.locator('[data-role="chart"] svg')).to_have_count(1)
        assert sec.locator('[data-role="steps"]').count() == 0 and sec.locator('[data-role="no-detail"]').count() == 0
        # the link part stays below the run's view
        sessions = pop.locator('[data-role="link-sessions"]')
        expect(sessions).to_be_visible()
        assert p.js("""() => { const a = document.querySelector('[data-role="activity-done"]').getBoundingClientRect(),
            b = document.querySelector('[data-role="link-sessions"]').getBoundingClientRect(); return b.top >= a.bottom - 1; }""")
        p.no_sideways_scroll()
        shot(p, f"extra-popup-{width}")
        p.page.keyboard.press("Escape")
        # without its detail (Forget): the headline numbers and a Fetch details button, which brings the laps and chart back
        server.call("DELETE", "/api/activities/details")
        p.page.reload()
        p.page.wait_for_selector(".fc-event.chip", timeout=15000)
        p.page.locator(".calendar-box .fc-event.chip-activity.extra").filter(has_text="Run · 4.1 km").click()
        sec = p.page.locator('dialog[open] [data-role="activity-done"]')
        expect(sec.locator('[data-role="no-detail"]')).to_be_visible()
        expect(sec.locator('[data-role="compare"] tr[data-row="distance"] td')).to_contain_text("4.1")
        assert sec.locator('[data-role="laps"]').count() == 0 and sec.locator('[data-role="chart"]').count() == 0
        sec.locator('[data-action="fetch"]').click()
        expect(sec.locator('[data-role="laps"] tbody tr')).to_have_count(2)
        expect(sec.locator('[data-role="chart"] svg')).to_have_count(1)
        assert sec.locator('[data-role="no-detail"]').count() == 0
        assert len(list(folder.glob("*.json.gz"))) >= 1
        p.page.keyboard.press("Escape")
        # the grey chip of another sport: the short summary only
        p.page.check('[data-role="show-other"] input')
        p.page.locator(".calendar-box .fc-event.chip-activity.other").click()
        grey = p.page.locator('dialog[open] [data-role="activity-popover"]')
        expect(grey).to_contain_text("Ride")
        assert grey.locator('[data-role="activity-done"]').count() == 0 and grey.locator("table").count() == 0
        p.page.keyboard.press("Escape")
        assert p.errors == [] and p.external == []
    finally:
        p.close()


@pytest.mark.parametrize("width", [1920, 960])
def test_the_weather_line_shows_only_the_numbers_when_garmins_condition_is_unknown(browser, server, width):
    """Fix pack 1 (fix 13a): "5°C unknown" read like an error: a missing or "unknown" condition is left out."""
    FakeGarmin.add_activity("2026-11-20", 6.0, 33, weather={"temp": 41, "weatherTypeDTO": {"weatherTypePk": 0, "desc": "Unknown"}})
    FakeGarmin.add_activity("2026-11-21", 3.0, 17, weather={"temp": 50})                  # no condition at all
    read_via_api(server)
    p = open_home(browser, server, width=width)
    try:
        sec = open_day(p, server.ids["missed"])                                           # the Nov 20 run took this session
        facts = sec.locator('[data-role="facts"]')
        expect(facts).to_contain_text("5°C")
        assert "unknown" not in facts.inner_text().lower(), facts.inner_text()
        p.page.keyboard.press("Escape")
        # a known condition still shows (the Nov 22 free run: Cloudy)
        p.page.locator(".calendar-box .fc-event.chip-activity.extra").filter(has_text="Run · 4.1 km").click()
        expect(p.page.locator('dialog[open] [data-role="activity-done"] [data-role="facts"]')).to_contain_text("cloudy")
        p.page.keyboard.press("Escape")
        # the run with no condition at all: numbers only
        p.page.locator(".calendar-box .fc-event.chip-activity.extra").filter(has_text="Run · 3 km").click()
        text = p.page.locator('dialog[open] [data-role="activity-done"] [data-role="facts"]').inner_text()
        assert "10°C" in text and "unknown" not in text.lower() and "undefined" not in text, text
        assert p.errors == [] and p.external == []
    finally:
        p.close()


@pytest.mark.parametrize("width", [1920, 960])
def test_a_session_planned_as_one_step_aligns_all_its_laps_to_it(browser, server, width):
    """Fix pack 1 (fix 13b): "6 km easy" as one step, run with 1 km auto-laps, used to say "This run's laps don't line up
    with the planned steps, so they are listed on their own". All the laps belong to the one step: its row sums them and
    the laps are listed under it."""
    FakeGarmin.add_activity("2026-11-20", 6.0, 33)                                        # six 1 km laps; the missed session: GA 6 km
    read_via_api(server)
    rec = server.call("GET", f"/api/calendar/{server.ids['missed']}/planned-vs-done").json()
    assert len(rec["planned"]["steps"]) == 1 and rec["alignment"] == "steps", rec["alignment"]
    assert rec["steps"][0]["from"] == "single_step" and rec["steps"][0]["laps"] == [0, 1, 2, 3, 4, 5]
    assert len(rec["laps"]) == 6
    p = open_home(browser, server, width=width)
    try:
        sec = open_day(p, server.ids["missed"])
        expect(sec.locator('[data-role="steps"] tbody tr')).to_have_count(1)
        expect(sec.locator('[data-role="steps"] tbody tr').first).to_contain_text("6")           # the sum of its six laps
        expect(sec.locator('[data-role="laps"] tbody tr')).to_have_count(6)
        expect(sec.locator("h4.done-laps-title")).to_have_text("Laps")
        assert "don't line up" not in sec.inner_text()
        assert p.js("""() => { const a = document.querySelector('[data-role="steps"]').getBoundingClientRect(),
            b = document.querySelector('[data-role="laps"]').getBoundingClientRect(); return b.top >= a.bottom - 1; }""")
        p.no_sideways_scroll()
        assert p.errors == [] and p.external == []
    finally:
        p.close()


def test_done_section_960_wide_miles_and_a_session_without_a_run(browser, server):
    read_via_api(server)
    etag = server.call("GET", "/api/workspace").json()["etag"]
    s = server.call("GET", "/api/settings").json()
    s["units"] = "imperial"
    assert server.call("PUT", "/api/settings", s, headers={"If-Match": etag}).status_code == 200
    p = open_home(browser, server, width=960, height=1000)
    try:
        sec = open_day(p, STRUCTURED)
        # distances in miles, paces per mile; the stored numbers don't change
        expect(sec.locator('[data-role="compare"] tr[data-row="distance"]')).to_contain_text("mi")
        assert "km" not in sec.locator('[data-role="compare"]').inner_text()
        assert "/mi" in sec.locator('[data-role="compare"] tr[data-row="pace"]').inner_text()
        assert "/mi" in sec.locator('[data-role="steps"]').inner_text() and "/km" not in sec.locator('[data-role="steps"]').inner_text()
        assert "Short: 3.1 of 6.8 mi" in chip(p, STRUCTURED).get_attribute("title")
        box = p.page.locator("dialog[open]").bounding_box()
        assert box["x"] >= 0 and box["x"] + box["width"] <= 960 + 1
        p.no_sideways_scroll()
        shot(p, "done-section-960-miles")
        shot_element(sec, "done-section-960-element")
        p.page.keyboard.press("Escape")
        # a session nobody ran: missed, with the ways to link or read
        sec = open_day(p, server.ids["missed"])
        expect(sec.locator('[data-role="not-linked"]')).to_contain_text("counts as missed")
        expect(sec.locator('[data-action="link"]')).to_be_visible()
        expect(sec.locator('[data-action="read"]')).to_be_visible()
        p.page.keyboard.press("Escape")
        # today's session is not missed yet
        sec = open_day(p, server.ids["today"])
        expect(sec.locator('[data-role="status"]')).to_contain_text("Not linked")
        assert p.errors == []
    finally:
        p.close()


# ----------------------------------------------------------------------------- Sync: what is kept, Forget, fetch details
@pytest.mark.parametrize("width", [1920, 960])
def test_sync_forget_details_then_fetch_them_again(browser, server, width):
    """Fix pack 1 (fix 10): the "Activities from Garmin" panel is the Sync screen's "Garmin → Logbook" tab."""
    read_via_api(server)
    folder = server.folder / "garmin-cache" / "activities"
    assert len(list(folder.glob("*.json.gz"))) == 3
    p = open_home(browser, server, width=width)
    try:
        # Settings no longer holds the panel; it keeps the AI activity level
        p.go("#/settings")
        p.page.wait_for_selector("#ai-access")
        assert p.page.locator('[data-role="activities"]').count() == 0
        assert p.page.locator('[data-action="forget-details"], [data-action="read-now"]').count() == 0
        expect(p.page.locator('#ai-access [data-field="ai_activity_level"]')).to_be_visible()
        # Sync: its own tab "Garmin → Logbook", next to "Plan → Garmin"; the push tab no longer shows it
        p.go("#/sync")
        expect(p.page.locator('[data-pane="plan"] .sync-run')).to_be_visible()
        expect(p.page.locator('[data-role="activities"]')).to_be_hidden()
        tab = p.page.locator('[role="tablist"] [data-tab="logbook"]')
        expect(tab).to_have_text("Garmin → Logbook")
        tab.click()
        panel = p.page.locator('[data-pane="logbook"] [data-role="activities"]')
        expect(panel).to_be_visible()
        expect(tab).to_have_attribute("aria-selected", "true")
        expect(p.page.locator('[data-pane="plan"]')).to_be_hidden()
        assert "tab=logbook" in p.page.url
        expect(panel.locator("h2")).to_have_text("Activities from Garmin")
        expect(panel.locator('[data-role="no-position"]')).to_contain_text("No position is kept")
        expect(panel.locator('[data-role="last-read"]')).to_contain_text("through")
        # Fix pack 2 R6: "Read again from" never starts after the day following the last read day (here today)
        expect(panel.locator('[data-field="activities_again"] input[type="date"]')).to_have_attribute("max", "2026-11-24")
        expect(panel.locator('[data-role="without-detail"]')).to_contain_text("Every run read has its full detail")
        # Forget asks first; Cancel changes nothing
        panel.locator('[data-action="forget-details"]').click()
        p.page.click('dialog[open] [data-action="false"]')
        assert len(list(folder.glob("*.json.gz"))) == 3
        panel.locator('[data-action="forget-details"]').click()
        p.page.click('dialog[open] [data-action="true"]')
        wait_toast(p, "Forgot the details of")
        assert list(folder.glob("*.json.gz")) == []
        expect(panel.locator('[data-role="without-detail"]')).to_contain_text("3 runs have no full detail yet")
        # the links and headlines stay: the chip still carries its mark
        p.go("#/calendar?date=2026-11-24")
        expect(chip(p, STRUCTURED).locator(".chip-mark.mark-short")).to_be_visible()
        # the day editor says the details are gone and fetches that one run again
        sec = open_day(p, STRUCTURED)
        expect(sec.locator('[data-role="no-detail"]')).to_be_visible()
        assert sec.locator('[data-role="steps"]').count() == 0
        sec.locator('[data-action="fetch"]').click()
        expect(sec.locator('[data-role="steps"] tbody tr')).to_have_count(11)
        expect(sec.locator('[data-role="chart"] svg')).to_have_count(1)
        p.page.keyboard.press("Escape")
        # Fetch details from… (the backfill): every run left in one run; the
        # button says how many from the day chosen, a confirm gives the time; the tab opens from its own link
        p.go("#/sync?tab=logbook")
        panel = p.page.locator('[data-pane="logbook"] [data-role="activities"]')
        expect(panel.locator('[data-role="without-detail"]')).to_contain_text("2 runs have no full detail yet")
        fetch = panel.locator('[data-action="fetch-details"]')
        day = panel.locator('[data-field="activities_fetch"] input[type="date"]')
        expect(day).to_have_value("2026-11-01")
        expect(fetch).to_have_text("Fetch details for 2 runs")
        day.fill("2026-11-02")
        expect(fetch).to_have_text("Fetch details for 1 run")
        day.fill("2026-11-23")
        expect(fetch).to_have_text("Fetch details")
        day.fill("2026-11-01")
        expect(fetch).to_have_text("Fetch details for 2 runs")
        fetch.click()
        confirm = p.page.locator("dialog[open]")
        expect(confirm).to_contain_text("2 runs from")
        expect(confirm).to_contain_text("about 1 min")
        p.page.click('dialog[open] [data-action="false"]')                           # Cancel: nothing fetched
        assert len(list(folder.glob("*.json.gz"))) == 1
        fetch.click()
        p.page.click('dialog[open] [data-action="true"]')
        wait_toast(p, "Fetched the detail of 2 runs")
        expect(fetch).to_have_text("Fetch details")
        expect(panel.locator('[data-role="without-detail"]')).to_contain_text("Every run read has its full detail")
        assert len(list(folder.glob("*.json.gz"))) == 3
        # nothing was written to Garmin and no position reached the disk
        assert not any("lat" in f.name for f in folder.iterdir())
        p.no_sideways_scroll()
        shot(p, "sync-activities")
        assert p.errors == [] and p.external == []
    finally:
        p.close()
