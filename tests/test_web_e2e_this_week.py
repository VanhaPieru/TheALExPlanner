"""Tier B end-to-end tests of the home screen's "This week" panel (QoL-9) and the Garmin status strip (QoL-14) in a real
browser (Playwright + Chromium) against the real API on a throw-away copy of the JSON fixture workspace
(tests/fixtures/workspace_wpd.json) and the fake in-memory Garmin (tests/fakes.py). Skipped
like tests/test_web_e2e.py when Playwright, Chromium or uvicorn are missing. Server and browser clocks are fixed at
Tue Nov 24, 2026 (the week is Nov 23 to 29; Monday's session is a frozen past day).

Checked: today's workout with its full steps (the engine's own rows), the seven days with today marked and rest days,
planned km and the km in past days (planned only: no "done"), a chip opening the day editor and an edit showing in the
panel at once, the "not on Garmin yet" dot, the collapsed state kept, 1920 and 960 px wide with no sideways scroll,
light and dark themes. The Garmin strip: login, last push, not-on-Garmin count and the next workout on Garmin from the
last push's links; and that opening the home screen, with or without a saved login, never reaches Garmin (every
entry point of the fake raises after the push). Set ALEX_SCREENSHOTS=<folder> to save screenshots.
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
from playwright import sync_api  # noqa: E402
from test_web_e2e import Page, Server, settled_box  # noqa: E402

FakeGarmin = fakes.install()

from conftest import ROOT  # noqa: E402

from alex import garmin as G  # noqa: E402
from alex import garmin_sync as GS  # noqa: E402
from alex import garmin_tools  # noqa: E402
from alex.store import Store  # noqa: E402

FIXTURE = ROOT / "tests" / "fixtures" / "workspace_wpd.json"
NOW = dt.datetime(2026, 11, 24, 9, 30, 0)
TODAY, MONDAY, SUNDAY = "2026-11-24", "2026-11-23", "2026-11-29"
PANEL = '[data-role="this-week"]'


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

    def fake_backup(client, out_dir, **k):
        out_dir.mkdir(parents=True, exist_ok=True)
        p = out_dir / "garmin-backup-e2e.json"
        p.write_text("{}", encoding="utf-8")
        return p
    monkeypatch.setattr(garmin_tools, "backup", fake_backup)
    folder = tmp_path / "data"
    Store(folder).create(json.loads(FIXTURE.read_text(encoding="utf-8")))
    srv = Server(folder, tmp_path / "cfg", clock=lambda: NOW)
    srv.tokens = tokens
    for date, workout, km in ((TODAY, "wo_vo2", 10), ("2026-11-28", "wo_ga", 12.5)):
        r = srv.call("POST", "/api/calendar", {"id": "", "date": date, "sport": "run", "workout": workout, "km": km})
        assert r.status_code == 201, r.text
    yield srv
    srv.stop()
    FakeGarmin.reset()
    GS.reset()


def open_home(browser, server, width=1920, height=1080, scheme="light", query="date=2026-11-24"):
    p = Page(browser, server, scheme=scheme, width=width, height=height, now=NOW.isoformat())
    p.go(f"#/calendar?{query}")
    p.page.wait_for_selector(f"{PANEL} .tw-days", timeout=15000)
    p.page.wait_for_selector(".fc-event.chip", timeout=15000)
    return p


def week_rows(server):
    return server.call("GET", f"/api/calendar?from={MONDAY}&to={SUNDAY}&resolved=true").json()


def row_km(r):
    s = r["frozen_snapshot"] if r["frozen"] else None
    return s["km"] if s and s.get("km") is not None else r["km"]


def push_everything(server):
    d = server.call("POST", "/api/garmin/dry-run", {"action": "push", "from": TODAY}).json()
    etag = server.call("GET", "/api/workspace").json()["etag"]
    r = server.call("POST", "/api/garmin/push", {"dry_run_id": d["dry_run_id"]}, headers={"If-Match": etag})
    assert r.status_code == 200, r.text


def shot(p, name):
    shots = os.environ.get("ALEX_SCREENSHOTS")
    if shots:
        p.page.wait_for_timeout(300)
        p.page.screenshot(path=str(Path(shots) / f"tierb-this-week-{name}.png"), full_page=True)


def no_sideways_scroll(p):
    return p.no_sideways_scroll()


def test_today_with_its_steps_the_seven_days_and_the_km(browser, server):
    p = open_home(browser, server)
    try:
        today = server.call("POST", "/api/preview/workout", {"workout": "wo_vo2", "km": 10, "date": TODAY}).json()
        block = p.page.locator(f'{PANEL} [data-role="today"] .tw-workout')
        assert block.count() == 1
        assert p.page.locator(f'{PANEL} [data-role="today"] .steps li').count() == len(today["steps"]) > 3
        assert p.page.locator(f'{PANEL} [data-role="today"] .steps li .step-text').first.inner_text() == today["steps"][0]["text"]
        assert "VO2" in block.inner_text() and "10 km" in block.inner_text()
        # seven days Mon..Sun, today marked, the days with no session (Thu, Fri, Sun) say Rest
        days = p.page.locator(f"{PANEL} .tw-day")
        assert days.count() == 7
        assert p.js("() => [...document.querySelectorAll('.tw-day')].map(d => d.dataset.date)") == [
            "2026-11-23", "2026-11-24", "2026-11-25", "2026-11-26", "2026-11-27", "2026-11-28", "2026-11-29"]
        assert p.page.locator(f'{PANEL} .tw-day.today').get_attribute("data-date") == TODAY
        rest = p.page.locator(f"{PANEL} .tw-day.rest")
        assert rest.count() == 3 and "Rest" in rest.first.inner_text()
        # km: planned, and how much of it is in days already past (never "done")
        rows = week_rows(server)
        planned = sum(row_km(r) for r in rows)
        past = sum(row_km(r) for r in rows if r["date"] < TODAY)
        assert past > 0 and planned > past
        fmt = lambda v: f"{v:g} km"                                   # noqa: E731
        line = p.page.locator(f'{PANEL} [data-role="km"]').inner_text()
        assert line == f"{fmt(planned)} planned, {fmt(past)} of it in days already past"
        assert "done" not in p.page.locator(PANEL).inner_text().lower()
        assert p.page.locator(f'{PANEL} [data-role="meter"]').get_attribute("data-share") == str(round(past / planned * 100))
        expect(p.page.locator(f"{PANEL} .tw-range")).to_have_text("Nov 23 – Nov 29", use_inner_text=True)
        # Monday is a frozen past day: its chip is dimmed and has no dot
        mon = p.page.locator(f'{PANEL} .tw-day[data-date="{MONDAY}"] .chip')
        assert "frozen" in mon.first.get_attribute("class")
        shot(p, "1920")
        assert p.errors == [] and p.external == []
    finally:
        p.close()


def test_a_chip_opens_the_day_and_an_edit_shows_in_the_panel_at_once(browser, server):
    p = open_home(browser, server)
    try:
        sat = [r for r in week_rows(server) if r["date"] == "2026-11-28"][0]
        p.page.locator(f'{PANEL} .tw-day[data-date="2026-11-28"] .chip').click()
        p.page.wait_for_selector("dialog.dialog .preview .name")
        p.page.keyboard.press("Escape")
        # an edit made elsewhere (another tool, another tab) reaches the panel when the workspace reloads
        body = {k: v for k, v in sat.items() if k not in ("name", "type", "hash")}
        body["km"] = 15
        p.js("""async ([id, body]) => { await window.alex.api.put('/api/calendar/' + id, body); }""", [sat["id"], body])
        p.page.wait_for_function(
            """() => document.querySelector('[data-role="this-week"] .tw-day[data-date="2026-11-28"]').textContent.includes('15 km')""", timeout=8000)
        planned = sum(row_km(r) for r in week_rows(server))
        p.page.wait_for_function(f"""() => document.querySelector('[data-role="km"]').textContent.startsWith('{planned:g} km planned')""", timeout=8000)
        # "Open the day" for today's workout opens the same editor
        p.page.click(f'{PANEL} [data-action="open-day"]')
        p.page.wait_for_selector("dialog.dialog .preview .name")
        p.page.keyboard.press("Escape")
        # a rest day's name adds a session there: the editor opens on that date
        p.page.locator(f'{PANEL} .tw-day[data-date="2026-11-26"] .tw-dname').click()
        p.page.wait_for_selector("dialog.dialog")
        expect(p.page.locator("dialog.dialog h2").first).to_contain_text("Thu, Nov 26, 2026", use_inner_text=True)
        p.page.keyboard.press("Escape")
        assert p.errors == [], p.errors
    finally:
        p.close()


def test_a_day_with_nothing_planned_today_offers_to_add(browser, server):
    today = [r for r in week_rows(server) if r["date"] == TODAY][0]
    assert server.call("DELETE", f"/api/calendar/{today['id']}").status_code == 200
    p = open_home(browser, server)
    try:
        assert p.page.locator(f'{PANEL} [data-role="today-empty"]').count() == 1
        p.page.click(f'{PANEL} [data-action="add-today"]')
        p.page.wait_for_selector("dialog.dialog")
        p.page.keyboard.press("Escape")
        assert p.errors == [], p.errors
    finally:
        p.close()


def test_the_dot_follows_what_is_on_garmin(browser, server):
    p = open_home(browser, server)
    try:
        dirty = p.page.locator(f"{PANEL} .tw-day .chip.dirty")
        p.page.wait_for_function("() => document.querySelectorAll('[data-role=\"this-week\"] .tw-day .chip.dirty').length > 0", timeout=8000)
        assert dirty.count() == 3                                    # Tue, Wed and Sat are not on Garmin; Monday is past
        assert p.page.locator(f'{PANEL} [data-role="today"] [data-role="not-on-garmin"]').count() == 1
        push_everything(server)
        p.page.reload()
        p.page.wait_for_selector(f"{PANEL} .tw-days", timeout=15000)
        p.page.wait_for_selector(f'{PANEL} [data-role="pending"].ok', timeout=8000)
        assert p.page.locator(f"{PANEL} .tw-day .chip.dirty").count() == 0
        assert p.page.locator(f'{PANEL} [data-role="today"] [data-role="not-on-garmin"]').count() == 0
    finally:
        p.close()


def test_the_strip_shows_the_pushed_names_with_their_own_distance(browser, server):
    """Fix pack 2 m16 (D-W231): the next workout on Garmin is the pushed snapshot's name with the distance it was pushed
    with; a double of that day changed since (12 km, not on Garmin yet) used to show its current km."""
    r = server.call("POST", "/api/calendar", {"id": "", "date": TODAY, "sport": "run", "workout": "wo_ga", "km": 6, "slot": "pm"})
    assert r.status_code == 201, r.text
    double = r.json()
    push_everything(server)
    double = server.call("GET", f"/api/calendar/{double['id']}").json()
    assert double["garmin"] and double["garmin"]["pushed_snapshot"]["name"].endswith("6 km")
    assert server.call("PUT", f"/api/calendar/{double['id']}", {**double, "km": 12}).status_code == 200
    p = open_home(browser, server)
    try:
        strip = p.page.locator(f'{PANEL} [data-role="garmin-status"]')
        p.page.wait_for_selector(f'{PANEL} [data-role="pending"].warn', timeout=8000)
        nxt = strip.locator('[data-role="next"]').inner_text()
        assert "Tue, Nov 24" in nxt and "VO2" in nxt and "6 km" in nxt and "12 km" not in nxt, nxt
        assert p.errors == [], p.errors
    finally:
        p.close()


def test_the_garmin_strip_and_no_call_to_garmin_on_load(browser, server, monkeypatch):
    p = open_home(browser, server)
    try:
        strip = p.page.locator(f'{PANEL} [data-role="garmin-status"]')
        p.page.wait_for_selector(f'{PANEL} [data-role="login"]', timeout=8000)
        expect(strip.locator('[data-role="login"]')).to_contain_text("saved login found", use_inner_text=True)
        expect(strip.locator('[data-role="last-push"]')).to_contain_text("Nov 20", use_inner_text=True)            # the fixture's last push
        expect(strip.locator('[data-role="pending"]')).to_contain_text("5 sessions", use_inner_text=True)
        expect(strip.locator('[data-role="next"]')).to_contain_text("nothing from today on", use_inner_text=True)
        expect(strip.locator('[data-role="open-sync"]')).to_have_attribute("href", "#/sync")
    finally:
        p.close()
    # push, then make every way to Garmin raise: the screen still shows the next workout, from the stored links
    push_everything(server)
    touched = []

    def boom(*a, **k):
        touched.append(1)
        raise AssertionError("Garmin was reached")
    FakeGarmin.CALLS.clear()
    monkeypatch.setattr(GS, "client", boom)
    monkeypatch.setattr(GS, "_gc", boom)
    monkeypatch.setattr(FakeGarmin, "__init__", boom)
    monkeypatch.setattr(FakeGarmin, "login", boom)
    p = open_home(browser, server)
    try:
        strip = p.page.locator(f'{PANEL} [data-role="garmin-status"]')
        p.page.wait_for_selector(f'{PANEL} [data-role="pending"].ok', timeout=8000)
        nxt = strip.locator('[data-role="next"]').inner_text()
        assert "Tue, Nov 24" in nxt and "10 km" in nxt and "VO2" in nxt, nxt
        expect(strip.locator('[data-role="pending"]')).to_contain_text("none", use_inner_text=True)
        assert strip.locator('[data-role="last-push"]').inner_text().startswith("Last push 09:30")      # pushed now (today: only the time)
        shot(p, "garmin-strip")
        # no saved login: the strip says so (a warning), and nothing tries to log in
        (server.tokens / GS.TOKEN_FILE).unlink()
        p.page.reload()
        p.page.wait_for_selector(f'{PANEL} [data-role="login"].warn', timeout=15000)
        expect(p.page.locator(f'{PANEL} [data-role="login"]')).to_contain_text("not logged in", use_inner_text=True)
        assert touched == [] and sum(FakeGarmin.CALLS.values()) == 0
        assert p.errors == [], p.errors
    finally:
        p.close()


def test_collapse_is_kept_and_the_garmin_strip_stays(browser, server):
    p = open_home(browser, server)
    try:
        p.page.click(f'{PANEL} [data-action="toggle-this-week"]')
        assert p.page.locator(f"{PANEL} .tw-body").count() == 0
        expect(p.page.locator(f'{PANEL} [data-role="garmin-status"]')).to_be_visible()
        expect(p.page.locator(f'{PANEL} [data-action="toggle-this-week"]')).to_have_attribute("aria-expanded", "false")
        p.page.reload()
        p.page.wait_for_selector(f'{PANEL} [data-role="km"]', timeout=15000)
        assert p.page.locator(f"{PANEL} .tw-body").count() == 0
        p.page.click(f'{PANEL} [data-action="toggle-this-week"]')
        assert p.page.locator(f"{PANEL} .tw-body").count() == 1
    finally:
        p.close()


def test_960_wide_has_no_sideways_scroll_and_the_dark_theme_reads(browser, server):
    scheme = "dark"                                   # the light theme is every other test's
    p = open_home(browser, server, width=960, height=1000, scheme=scheme)
    try:
        assert no_sideways_scroll(p)
        box = settled_box(p.page.locator(PANEL))
        assert box and box["width"] > 300
        for sel in ('[data-role="km"]', '[data-role="login"]', ".tw-day.today .tw-dname"):
            sync_api.expect(p.page.locator(f"{PANEL} {sel}").first).to_be_visible()
        # text on the panel is not the panel's own colour (readable in both themes)
        colours = p.js("""() => { const s = getComputedStyle(document.querySelector('[data-role="this-week"]'));
            const k = getComputedStyle(document.querySelector('[data-role="km"]'));
            return [s.backgroundColor, k.color]; }""")
        assert colours[0] != colours[1]
        shot(p, f"960-{scheme}")
        assert p.errors == [], p.errors
    finally:
        p.close()
