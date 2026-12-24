"""WP7 end-to-end tests of the set library and builder in a real browser (Playwright + Chromium), against the real API
on a throw-away copy of the sample season. Skipped like tests/test_web_e2e.py when Playwright, Chromium or
uvicorn are missing. The server's clock and the browser's are both fixed at Nov 4, 2026.

Checked: the library's kind filter and pattern / custom badges; creating a custom set with its live preview; a
pattern's edited defaults leaving an existing use as it was (D-W97); the impact dialog when saving a set that is in
use (cancel, save as a new set, save); delete blocked with the where-used list (and allowed when unused); the day
editor offering the per-use recovery and rest params of D-W96; and no sideways scroll at 960 px.
Set ALEX_SCREENSHOTS=<folder> to save screenshots of the library and the builder.
"""
import datetime as dt
import os
import shutil
from pathlib import Path

import pytest

pytest.importorskip("playwright.sync_api", reason="Playwright is not installed (test-only)")
pytest.importorskip("uvicorn", reason="uvicorn is not installed")
from playwright.sync_api import expect  # noqa: E402

from test_web_e2e import Page, Server  # noqa: E402  (the browser fixture is conftest's, one per run)
from test_web_e2e_calendar import _PUMP, free_days, wait_for  # noqa: E402

NOW = dt.datetime(2026, 11, 4, 9, 30, 0)


@pytest.fixture
def server(tmp_path, template_folder):
    folder = tmp_path / "data"
    shutil.copytree(template_folder, folder)
    srv = Server(folder, tmp_path / "cfg", clock=lambda: NOW)
    yield srv
    srv.stop()


def open_sets(browser, server, hash_="#/sets", width=1366, height=1500):
    p = Page(browser, server, width=width, height=height, now=NOW.isoformat())
    _PUMP[:] = [p]
    p.go(hash_)
    p.page.wait_for_selector(".library-list .lib-item", timeout=15000)
    return p


def sets_of(server):
    return {s["id"]: s for s in server.call("GET", "/api/sets").json()}


def strides_workout(server):
    """A new workout (ga's blocks + the Strides set added without params: the server copies the defaults, D-W97) used by
    one session in the future; returns (workout, session)."""
    wo = server.call("GET", "/api/workouts/wo_ga").json()
    wo.update(id="", name="GA with strides test")
    wo["blocks"] = wo["blocks"] + [{"id": "bstr", "kind": "set", "set": "set_strides"}]
    r = server.call("POST", "/api/workouts", wo)
    assert r.status_code == 201, r.text
    wo = r.json()
    day = free_days(server, "2026-11-05", "2027-06-01")[0]
    r = server.call("POST", "/api/calendar", {"id": "", "date": day, "sport": "run", "workout": wo["id"], "km": 10})
    assert r.status_code == 201, r.text
    return wo, r.json()


def stride_block(wo):
    return next(b for b in wo["blocks"] if b["kind"] == "set" and b["set"] == "set_strides")


def dialog(p):
    return p.page.locator("dialog.dialog[open]")


def edit_reps_default(p, value):
    box = p.page.locator('.set-form [data-segment="0"] [data-field="segments.0.reps"] input')
    box.fill(str(value))
    box.press("Tab")


def shot(p, name):
    out = os.environ.get("ALEX_SCREENSHOTS")
    if out:
        Path(out).mkdir(parents=True, exist_ok=True)
        p.page.screenshot(path=str(Path(out) / name), full_page=True)


# ----------------------------------------------------------------------------- the library
def test_library_filters_by_kind_and_shows_badges(browser, server):
    p = open_sets(browser, server)
    try:
        all_sets = sets_of(server)
        assert p.page.locator(".library-list .lib-item").count() == len(all_sets)
        kinds = {s["kind"] for s in all_sets.values()}
        assert len(kinds) > 3
        p.page.locator('select[aria-label="Kind"]').select_option(label="Strides")
        wait_for(lambda: p.page.locator(".library-list .lib-item").count() == sum(1 for s in all_sets.values() if s["kind"] == "Strides"), "the filter")
        item = p.page.locator(".library-list .lib-item", has_text="Strides").first
        expect(item).to_contain_text("pattern", use_inner_text=True)
        p.page.locator('select[aria-label="Kind"]').select_option(label="VO2max")
        wait_for(lambda: "custom" in p.page.locator(".library-list").inner_text(), "custom badges")
        assert p.errors == [], p.errors
        shot(p, "wp7-set-library.png")
    finally:
        p.close()


# ----------------------------------------------------------------------------- create a custom set
def test_create_a_custom_set_with_a_live_preview_then_delete_it(browser, server):
    p = open_sets(browser, server)
    try:
        before = set(sets_of(server))
        p.page.locator('button[data-action="new"]').click()
        p.page.wait_for_selector(".set-form")
        name = lambda: p.page.locator(".preview-body .name").inner_text()
        wait_for(lambda: "5×1000" in name(), "the preview of the new set")
        p.page.locator('.set-form [data-field="name"] input').fill("My ladder")
        reps = p.page.locator('.set-form [data-field="segments.0.reps"] input')
        reps.fill("6")
        wait_for(lambda: "6×1000" in name(), "the preview to follow the reps")
        p.page.locator('button[data-action="add-segment"]').click()
        p.page.locator('.set-form [data-segment="1"] [data-field="segments.1.length"] input').fill("800")
        wait_for(lambda: "800" in p.page.locator(".preview-body").inner_text(), "the second segment")
        shot(p, "wp7-set-builder.png")
        p.page.locator('button[data-action="save"]').click()
        made = wait_for(lambda: [s for i, s in sets_of(server).items() if i not in before and s["name"] == "My ladder"], "the saved set")[0]
        assert made["pattern"] is False and len(made["segments"]) == 2 and made["segments"][0]["reps"] == 6
        wait_for(lambda: p.js("location.hash") == f"#/sets/{made['id']}", "the route to follow the new id")
        # unused, so the delete is allowed after a confirmation
        wait_for(lambda: not p.page.locator('button[data-action="delete"]').is_disabled(), "the delete button")
        p.page.locator('button[data-action="delete"]').click()
        p.page.wait_for_selector("dialog.dialog[open] [data-action='true']")
        dialog(p).locator("[data-action='true']").click()
        wait_for(lambda: made["id"] not in sets_of(server), "the delete")
        assert p.errors == [], p.errors
    finally:
        p.close()


def test_an_invalid_set_shows_its_issue_at_the_field(browser, server):
    p = open_sets(browser, server)
    try:
        p.page.locator('button[data-action="new"]').click()
        p.page.wait_for_selector(".set-form")
        p.page.locator('.set-form [data-field="name"] input').fill("Bad one")
        length = p.page.locator('.set-form [data-field="segments.0.length"] input')
        length.fill("0")                                                # the schema wants a length above 0
        length.press("Tab")
        p.page.locator('button[data-action="save"]').click()
        wait_for(lambda: p.page.locator('.set-form [data-field="segments.0.length"] .field-issue').count() > 0, "the issue at the length field")
        assert "Bad one" not in {s["name"] for s in sets_of(server).values()}
    finally:
        p.close()


# ----------------------------------------------------------------------------- patterns: defaults vs existing uses
def test_editing_a_patterns_defaults_never_changes_an_existing_use(browser, server):
    wo, entry = strides_workout(server)
    assert stride_block(wo)["params"]["reps"] == 4                     # copied from the defaults when it was added
    p = open_sets(browser, server, "#/sets/set_strides")
    try:
        p.page.wait_for_selector('.set-form [data-role="defaults-help"]')
        expect(p.page.locator('[data-role="defaults-help"]')).to_contain_text("never changes", use_inner_text=True)
        edit_reps_default(p, 8)
        p.page.locator('button[data-action="save"]').click()
        # in use: the impact dialog comes first, and says an existing use is not changed
        p.page.wait_for_selector("dialog.dialog[open] [data-role='impact']")
        text = dialog(p).inner_text()
        assert "GA with strides test" in text and "never changes" in text
        dialog(p).locator("[data-action='save']").click()
        wait_for(lambda: sets_of(server)["set_strides"]["segments"][0]["reps"] == 8, "the new default")
        after = server.call("GET", f"/api/workouts/{wo['id']}").json()
        assert stride_block(after)["params"]["reps"] == 4              # D-W97: the use keeps its own values
        day = server.call("GET", f"/api/calendar/{entry['id']}").json()
        assert day["workout"] == wo["id"]
        # a later addition gets the new defaults
        blocks = wo["blocks"][:-1] + [{"id": "b2", "kind": "set", "set": "set_strides"}]
        again = server.call("POST", "/api/workouts", {**wo, "id": "", "name": "Again", "blocks": blocks}).json()
        assert stride_block(again)["params"]["reps"] == 8
        assert p.errors == [], p.errors
    finally:
        p.close()


def test_the_impact_dialog_cancels_or_saves_as_a_new_set(browser, server):
    strides_workout(server)
    p = open_sets(browser, server, "#/sets/set_strides")
    try:
        p.page.wait_for_selector(".set-form")
        edit_reps_default(p, 9)
        p.page.locator('button[data-action="save"]').click()
        p.page.wait_for_selector("dialog.dialog[open] [data-role='impact']")
        dialog(p).locator("[data-action='cancel']").click()
        assert sets_of(server)["set_strides"]["segments"][0]["reps"] == 4          # cancelled: nothing written
        expect(p.page.locator('[data-role="unsaved"]')).to_be_visible()
        before = set(sets_of(server))
        p.page.locator('button[data-action="save"]').click()
        p.page.wait_for_selector("dialog.dialog[open] [data-role='impact']")
        dialog(p).locator("[data-action='new']").click()
        new = wait_for(lambda: [s for i, s in sets_of(server).items() if i not in before], "the new set")[0]
        assert new["segments"][0]["reps"] == 9 and sets_of(server)["set_strides"]["segments"][0]["reps"] == 4
    finally:
        p.close()


# ----------------------------------------------------------------------------- delete blocked
def test_delete_is_blocked_while_the_set_is_in_use(browser, server):
    strides_workout(server)
    p = open_sets(browser, server, "#/sets/set_strides")
    try:
        p.page.wait_for_selector(".set-form")
        p.page.locator('button[data-action="delete"]').click()
        p.page.wait_for_selector("dialog.dialog[open] [data-role='blocked']")
        expect(dialog(p)).to_contain_text("GA with strides test", use_inner_text=True)
        dialog(p).locator("[data-action='true']").click()
        assert "set_strides" in sets_of(server)
        assert server.call("DELETE", "/api/sets/set_strides").status_code == 409
    finally:
        p.close()


# ----------------------------------------------------------------------------- the day editor's new per-use params
def test_the_day_editor_offers_the_recovery_and_rest_params(browser, server):
    wo, entry = strides_workout(server)
    p = open_sets(browser, server)
    try:
        p.go(f"#/calendar?date={entry['date']}&entry={entry['id']}")
        p.page.wait_for_selector("dialog.dialog .preview .name")
        assert p.page.locator('dialog [data-field$="params.recovery_km"]').count() == 1        # Strides recover by distance
        assert p.page.locator('dialog [data-field$="params.between_sets"] input').count() == 1
        assert p.page.locator('dialog [data-field$="params.recovery_pct"]').count() == 0
        for key, value in (("recovery_km", "0.25"), ("between_sets", "3:00"), ("sets", "2")):
            box = p.page.locator(f'dialog [data-field$="params.{key}"] input')
            box.fill(value)
            box.press("Tab")
        body = lambda: p.page.locator("dialog .preview-body").inner_text()
        wait_for(lambda: "3:00" in body() and "250 m" in body(), "the preview to follow")
        p.page.locator('dialog button[data-action="save"]').click()
        saved = wait_for(lambda: (lambda c: c if c["overrides"] else None)(server.call("GET", f"/api/calendar/{entry['id']}").json()), "the save")
        params = list(saved["overrides"].values())[0]["params"]
        assert params["recovery_km"] == 0.25 and params["between_sets"] == "3:00" and params["sets"] == 2
        assert p.errors == [], p.errors
    finally:
        p.close()


# ----------------------------------------------------------------------------- 960 px (half a screen)
def test_the_set_builder_fits_960_px(browser, server):
    p = open_sets(browser, server, "#/sets/set_v_2x_1000_600_400", width=960, height=900)
    try:
        p.page.wait_for_selector(".set-form")
        wait_for(lambda: p.page.locator(".preview-body .name").count() == 1, "the preview")
        assert p.eventually("document.documentElement.scrollWidth <= window.innerWidth + 1")
    finally:
        p.close()
