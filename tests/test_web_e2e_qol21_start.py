"""QoL-21 G1 in the browser (docs/garmin-and-google.md#google-calendar, D-W328): the day editor's *Start* time beside
the AM / PM select. The placeholder shows the default start (Settings' event_times: "06:30 (Wed)", "18:00 (PM)" or
"all day") and follows the slot; a typed "7:05" becomes "07:05" and is saved on the session; a frozen session may change
it like the slot. Desktop only: 1920 and 960 px, light and dark; a French smoke check. Runs on the tracked fixture
tests/fixtures/workspace_wpd.json, clocks fixed at Wed Nov 4, 2026."""
import datetime as dt
import json
import os
from pathlib import Path

import pytest

pytest.importorskip("playwright.sync_api", reason="Playwright is not installed (test-only)")
pytest.importorskip("uvicorn", reason="uvicorn is not installed")

from conftest import ROOT  # noqa: E402
from test_web_e2e import Page, Server  # noqa: E402  (the browser fixture is conftest's, one per run)
from test_web_e2e_french import CLIPPED  # noqa: E402

FIXTURE = ROOT / "tests" / "fixtures" / "workspace_wpd.json"
NOW = dt.datetime(2026, 11, 4, 9, 30, 0)
TIMES = {"mon": None, "tue": None, "wed": "06:30", "thu": None, "fri": None, "sat": None, "sun": None, "pm": "18:00"}
START = 'dialog [data-field="start"] input'


@pytest.fixture
def server(tmp_path):
    data = json.loads(FIXTURE.read_text(encoding="utf-8"))
    data["settings"]["event_times"] = TIMES
    folder = tmp_path / "data"
    folder.mkdir()
    (folder / "workspace.json").write_text(json.dumps(data, ensure_ascii=False, indent=1), encoding="utf-8")
    srv = Server(folder, tmp_path / "cfg", clock=lambda: NOW)
    yield srv
    srv.stop()


def open_editor(browser, server, date, entry, width=1920, scheme="light", locale="en-US"):
    p = Page(browser, server, scheme=scheme, width=width, height=1100, now=NOW.isoformat(), locale=locale)
    try:
        p.go(f"#/calendar?date={date}&entry={entry}")
        p.page.wait_for_selector(START, timeout=15000)
    except BaseException:
        p.close()
        raise
    return p


def stored(server, entry):
    return server.call("GET", f"/api/calendar/{entry}").json()


def wait_for(fn, what, timeout=10.0):
    import time
    end = time.time() + timeout
    while time.time() < end:
        v = fn()
        if v:
            return v
        time.sleep(0.1)
    raise AssertionError(f"timed out waiting for {what}")


def shot(p, name):
    folder = os.environ.get("ALEX_SCREENSHOTS")
    if folder:
        Path(folder).mkdir(parents=True, exist_ok=True)
        p.page.screenshot(path=str(Path(folder) / f"{name}.png"))


def test_start_placeholder_follows_the_slot_and_a_typed_time_is_saved(browser, server):
    p = open_editor(browser, server, "2026-11-25", "c_q1w2e3")                       # a Wednesday
    try:
        start = p.page.locator(START)
        assert start.input_value() == "" and start.get_attribute("placeholder") == "06:30 (Wed)"
        assert p.page.locator('dialog [data-field="start"] label').inner_text() == "Start"
        p.page.locator('dialog [data-field="slot"] select').select_option(label="Evening (PM)")
        wait_for(lambda: start.get_attribute("placeholder") == "18:00 (PM)", "the PM default")
        start.fill("7:05")
        start.press("Tab")
        assert start.input_value() == "07:05"
        p.page.locator('dialog button[data-action="save"]').click()
        e = wait_for(lambda: (lambda x: x if x.get("start") == "07:05" else None)(stored(server, "c_q1w2e3")),
                     "the save")
        assert e["slot"] == "pm"
        p.page.wait_for_selector("dialog", state="detached")
        assert p.errors == [] and p.external == []
    finally:
        p.close()


def test_no_default_says_all_day_and_a_bad_time_is_refused_on_the_field(browser, server):
    p = open_editor(browser, server, "2026-11-23", "c_7f3a9c01")                     # a Monday: no default time
    try:
        start = p.page.locator(START)
        assert start.get_attribute("placeholder") == "all day"
        start.fill("7:75")
        start.press("Tab")
        assert p.js("s => !document.querySelector(s).checkValidity()", START)
        p.page.locator('dialog button[data-action="save"]').click()
        p.page.wait_for_selector('dialog [data-field="start"] .issue-server', timeout=10000)
        assert stored(server, "c_7f3a9c01").get("start") is None
        start.fill("")
        start.press("Tab")
        p.page.locator('dialog button[data-action="save"]').click()
        p.page.wait_for_selector("dialog", state="detached")
        assert stored(server, "c_7f3a9c01").get("start") is None
    finally:
        p.close()


def test_a_frozen_session_may_change_its_start(browser, server):
    p = open_editor(browser, server, "2026-11-01", "c_3k9x2m")
    try:
        assert p.page.locator("dialog .frozen-editor").count() == 1
        start = p.page.locator(START)
        assert start.is_enabled() and start.get_attribute("placeholder") == "all day"        # a Sunday, no time
        start.fill("08:15")
        p.page.locator('dialog button[data-action="save"]').click()
        wait_for(lambda: stored(server, "c_3k9x2m").get("start") == "08:15", "the save")
        assert p.errors == []
    finally:
        p.close()


@pytest.mark.parametrize("scheme", ["light", "dark"])
def test_the_editor_fits_at_1920_and_960(browser, server, scheme):
    for width in (1920, 960):
        p = open_editor(browser, server, "2026-11-25", "c_q1w2e3", width=width, scheme=scheme)
        try:
            assert p.no_sideways_scroll()
            assert p.js(CLIPPED) == []
            dlg = p.page.locator("dialog.dialog").bounding_box()
            for sel in ('dialog [data-field="slot"] select', START):
                box = p.page.locator(sel).bounding_box()
                assert box["width"] >= 60 and box["x"] >= dlg["x"]
                assert box["x"] + box["width"] <= dlg["x"] + dlg["width"]
            # the slot and the start sit side by side
            slot, start = (p.page.locator(s).bounding_box() for s in ('dialog [data-field="slot"] select', START))
            assert abs(slot["y"] - start["y"]) < 4 and start["x"] > slot["x"]
            shot(p, f"qol21-start-{width}-{scheme}")
            assert p.errors == [] and p.external == []
        finally:
            p.close()


def test_french_smoke(browser, server):
    p = open_editor(browser, server, "2026-11-23", "c_7f3a9c01", locale="fr-CA")
    try:
        assert p.page.locator('dialog [data-field="start"] label').inner_text() == "Début"
        assert p.page.locator(START).get_attribute("placeholder") == "toute la journée"
        assert "day_editor." not in p.page.locator("dialog").inner_text()
        shot(p, "qol21-start-fr")
        assert p.errors == []
    finally:
        p.close()
