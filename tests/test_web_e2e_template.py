"""QoL-20 end-to-end (Playwright + Chromium): the new workout template, against the real API on a throw-away copy of the
sample season. Desktop only: 1920 px and ~960 px.

Checked: the pinned *New workout template* entry ("built-in" / "yours") and its editor (no name field, the usual
builder and preview, *Save template*, *Reset to built-in* asking first); *New workout* starting from the saved template
(blocks, halfway, fill minimum, description, name pattern with the typed name in front) and from the built-in while
none is saved; *Use as new workout template* on a workout (asks first); a set deleted after the template was saved (a
warning in the editor, a toast and the block left out of *New workout*); the fill minimum shown in miles.
ALEX_SCREENSHOTS=<folder> saves screenshots.
"""
import os
from pathlib import Path

import pytest

pytest.importorskip("playwright.sync_api", reason="Playwright is not installed (test-only)")
pytest.importorskip("uvicorn", reason="uvicorn is not installed")
from playwright.sync_api import expect  # noqa: E402

from test_web_e2e import Page  # noqa: E402
from test_web_e2e_calendar import _PUMP, wait_for  # noqa: E402
from test_web_e2e_workouts import NOW, dialog, open_workouts, order, server, workouts_of  # noqa: E402,F401

HALFWAY = "Halfway split on by default"


def shot(p, name):
    folder = os.environ.get("ALEX_SCREENSHOTS")
    if folder:
        Path(folder).mkdir(parents=True, exist_ok=True)
        p.page.wait_for_timeout(300)
        p.page.screenshot(path=str(Path(folder) / f"e2e-qol20-{name}.png"), full_page=True)


def template_of(server):
    return server.call("GET", "/api/workout-template?sport=run").json()


def no_sideways(p):
    return p.no_sideways_scroll()


def entry_state(p):
    return p.page.locator('[data-role="pinned"] [data-role="template-state"]').inner_text()


def open_template(browser, server, width=1920):
    p = open_workouts(browser, server, "#/workouts/template", width=width, height=1500)
    p.page.wait_for_selector('[data-role="template-help"]')
    p.page.wait_for_selector(".wo-builder .block")
    return p


def a_strides_set(server):
    return next(s for s in server.call("GET", "/api/sets").json() if s["kind"] == "Strides")["id"]


def test_the_pinned_entry_opens_the_builder_on_the_built_in_at_1920_and_960(browser, server):
    p = open_workouts(browser, server, width=1920, height=1500)
    try:
        expect(p.page.locator('[data-role="pinned"] .tpl-name')).to_have_text("New workout template", use_inner_text=True)
        assert entry_state(p) == "built-in"
        # the pinned entry sits above the library list
        assert p.js("""() => { const a = document.querySelector('[data-role=pinned]'), b = document.querySelector('.library-list');
                          return a.getBoundingClientRect().bottom <= b.getBoundingClientRect().top; }""")
        p.page.locator('[data-role="template-entry"]').click()
        p.page.wait_for_selector('[data-role="template-help"]')
        p.page.wait_for_selector(".wo-builder .block")
        assert p.js("location.hash") == "#/workouts/template"
        assert p.page.locator('.wo-builder [data-field="name"]').count() == 0                  # a template has no name
        assert p.page.locator('.wo-builder [data-field="type"] select').evaluate("s => s.options[s.selectedIndex].text") == "the most used type"
        expect(p.page.get_by_label(HALFWAY)).to_be_checked()
        assert order(p) == ["b1"]
        expect(p.page.locator('button[data-action="reset-template"]')).to_be_disabled()            # nothing to reset
        expect(p.page.locator('button[data-action="save"]')).to_be_disabled()
        expect(p.page.locator('button[data-action="save"]')).to_have_text("Save template", use_inner_text=True)
        expect(p.page.locator('[data-role="template-state-title"]')).to_have_text("built-in", use_inner_text=True)
        assert p.page.locator(".preview-pane, [data-role='preview']").count() > 0
        assert no_sideways(p)
        shot(p, "template-1920")
        p.page.set_viewport_size({"width": 960, "height": 1500})
        assert no_sideways(p)
        expect(p.page.locator('[data-role="pinned"]')).to_be_visible()
        shot(p, "template-960")
        assert p.errors == [], p.errors
    finally:
        p.close()


def test_new_workout_with_no_saved_template_is_todays_default(browser, server):
    p = open_workouts(browser, server, "#/workouts/new", width=1920, height=1500)
    try:
        p.page.wait_for_selector(".wo-builder .block")
        assert order(p) == ["b1"]
        expect(p.page.get_by_label(HALFWAY)).to_be_checked()
        expect(p.page.locator('.wo-builder [data-field="name_pattern"] input')).to_have_value("{extras} · {dist}")
        expect(p.page.locator('.wo-builder [data-field="description"] input')).to_have_value("")
        assert p.page.locator('.wo-builder [data-field="type"] select').evaluate("s => s.options[s.selectedIndex].text") != "pick a type"
        p.page.locator('.wo-builder [data-field="name"] input').fill("Tempo")
        wait_for(lambda: p.page.locator('.wo-builder [data-field="name_pattern"] input').input_value() == "Tempo{extras} · {dist}", "the pattern")
        assert p.errors == [], p.errors
    finally:
        p.close()


def test_edit_and_save_the_template_then_new_workout_starts_from_it_and_reset_goes_back(browser, server):
    p = open_template(browser, server)
    try:
        p.page.locator('button[data-action="add-step"]').click()
        wait_for(lambda: len(order(p)) == 2, "the added step")
        p.page.get_by_label(HALFWAY).uncheck()
        p.page.locator('.wo-builder [data-field="description"] input').fill("Start easy, then settle")
        p.page.locator('.wo-builder [data-field="fill_min_km"] input').fill("2.5")
        p.page.locator('.wo-builder [data-field="name_pattern"] input').fill(" · {main}{extras} · {dist}")
        wait_for(lambda: p.page.locator('[data-role="unsaved"]').is_visible(), "the unsaved tag")
        p.page.locator('button[data-action="save"]').click()
        wait_for(lambda: template_of(server)["builtin"] is False, "the saved template")
        t = template_of(server)["template"]
        assert t["halfway"] is False and t["fill_min_km"] == 2.5 and t["description"] == "Start easy, then settle"
        assert [b["id"] for b in t["blocks"]] == ["b1", "b2"] and t["name_pattern"] == " · {main}{extras} · {dist}"
        wait_for(lambda: entry_state(p) == "yours", "the pinned entry to say yours")
        expect(p.page.locator('button[data-action="reset-template"]')).to_be_enabled()
        expect(p.page.locator('[data-role="unsaved"]')).to_be_hidden()

        # New workout starts from it (the draft is still unsaved), with the typed name in front of the pattern
        p.go("#/workouts/new")
        wait_for(lambda: p.page.locator('.wo-builder [data-field="description"] input').input_value() == "Start easy, then settle", "the template draft")
        assert order(p) == ["b1", "b2"]
        expect(p.page.get_by_label(HALFWAY)).not_to_be_checked()
        expect(p.page.locator('.wo-builder [data-field="fill_min_km"] input')).to_have_value("2.5")
        p.page.locator('.wo-builder [data-field="name"] input').fill("Steady")
        wait_for(lambda: p.page.locator('.wo-builder [data-field="name_pattern"] input').input_value() == "Steady · {main}{extras} · {dist}", "the pattern")
        assert not workouts_of(server).get("wo_steady")                                         # not saved until Save
        p.page.locator('button[data-action="save"]').click()
        wait_for(lambda: any(w["name"] == "Steady" for w in workouts_of(server).values()), "the new workout")
        w = next(w for w in workouts_of(server).values() if w["name"] == "Steady")
        assert w["description"] == "Start easy, then settle" and w["halfway"] is False and len(w["blocks"]) == 2

        # reset: asks first
        p.go("#/workouts/template")
        wait_for(lambda: p.page.locator('button[data-action="reset-template"]').is_enabled(), "the template editor")
        p.page.locator('button[data-action="reset-template"]').click()
        dialog(p).wait_for()
        dialog(p).locator("[data-action='true']").click()
        wait_for(lambda: template_of(server)["builtin"] is True, "the reset")
        wait_for(lambda: entry_state(p) == "built-in", "the pinned entry to say built-in")
        assert order(p) == ["b1"]
        expect(p.page.get_by_label(HALFWAY)).to_be_checked()
        assert p.errors == [], p.errors
    finally:
        p.close()


def test_use_as_new_workout_template_asks_first_and_replaces_the_template(browser, server):
    wid = "wo_vo2"
    src = workouts_of(server)[wid]
    p = open_workouts(browser, server, f"#/workouts/{wid}", width=1920, height=1500)
    try:
        p.page.wait_for_selector(".wo-builder .block")
        p.page.locator('button[data-action="use-as-template"]').click()
        dialog(p).wait_for()
        p.page.keyboard.press("Escape")                                                         # asks first: cancel changes nothing
        wait_for(lambda: dialog(p).count() == 0, "the dialog to close")
        assert template_of(server)["builtin"] is True
        p.page.locator('button[data-action="use-as-template"]').click()
        dialog(p).wait_for()
        dialog(p).locator("[data-action='true']").click()
        wait_for(lambda: template_of(server)["builtin"] is False, "the saved template")
        t = template_of(server)["template"]
        assert [b["id"] for b in t["blocks"]] == [b["id"] for b in src["blocks"]]
        assert t["type"] == src["type"] and t["halfway"] == src["halfway"]
        lead = src["name_pattern"].split(" ")[0]                                                # the leading literal word goes
        assert t["name_pattern"] == src["name_pattern"][len(lead):] and not t["name_pattern"].startswith(lead)
        wait_for(lambda: p.js("location.hash") == "#/workouts/template", "the template editor")
        wait_for(lambda: order(p) == [b["id"] for b in src["blocks"]], "the template's blocks")
        assert p.errors == [], p.errors
    finally:
        p.close()


def test_a_set_deleted_after_saving_the_template_warns_and_new_workout_leaves_it_out(browser, server):
    tmp = {"id": "set_tmp_tpl", "name": "Temp strides", "sport": "run", "kind": "Strides", "pattern": True, "sets": 1,
           "segments": [{"reps": 4, "length": 100, "unit": "m"}]}
    assert server.call("POST", "/api/sets", tmp).status_code == 201
    body = {"type": None, "name_pattern": "{extras} · {dist}", "description": "", "fill_min_km": None, "halfway": True,
            "blocks": [{"id": "b1", "kind": "step", "type": "Run", "ends": "Fill", "share": 1},
                       {"id": "b2", "kind": "set", "set": "set_tmp_tpl"}]}
    r = server.call("PUT", "/api/workout-template/run", body)
    assert r.status_code == 200, r.text
    r = server.call("DELETE", "/api/sets/set_tmp_tpl")
    assert r.status_code == 200, r.text                                                         # the template does not block it
    p = open_workouts(browser, server, "#/workouts/new", width=960, height=1500)
    try:
        p.page.wait_for_selector(".wo-builder .block")
        assert order(p) == ["b1"]                                                               # the set block is left out
        wait_for(lambda: "set_tmp_tpl" in p.page.locator(".toast.warn").inner_text(), "the toast naming what was left out")
        p.go("#/workouts/template")
        p.page.wait_for_selector('[data-role="template-issues"]')
        expect(p.page.locator('[data-role="template-issues"]')).to_contain_text("set_tmp_tpl", use_inner_text=True)
        assert order(p) == ["b1", "b2"]                                                         # the template itself is untouched
        p.page.locator('.wo-builder .block[data-block="b2"] button[data-action="remove-block"]').click()
        p.page.locator('button[data-action="save"]').click()
        wait_for(lambda: template_of(server)["issues"] == [], "the warning to go once the set block is removed")
        assert no_sideways(p)
        shot(p, "template-warning-960")
        assert p.errors == [], p.errors
    finally:
        p.close()


def test_the_fill_minimum_shows_in_miles(browser, server):
    body = {"type": None, "name_pattern": "{extras} · {dist}", "description": "", "fill_min_km": 1.609344, "halfway": True,
            "blocks": [{"id": "b1", "kind": "step", "type": "Run", "ends": "Fill", "share": 1}]}
    assert server.call("PUT", "/api/workout-template/run", body).status_code == 200
    assert server.call("POST", "/api/settings/units", {"units": "imperial", "apply": True}).status_code == 200
    p = open_template(browser, server)
    try:
        assert float(p.page.locator('.wo-builder [data-field="fill_min_km"] input').input_value()) == pytest.approx(1.0, abs=0.01)
        expect(p.page.locator('.wo-builder [data-field="fill_min_km"] label')).to_contain_text("mi", use_inner_text=True)
        assert template_of(server)["template"]["fill_min_km"] == 1.609344                       # stored in km
        assert p.errors == [], p.errors
    finally:
        p.close()


def test_settings_has_one_line_linking_to_the_template_and_where_used_lists_it(browser, server):
    sid = a_strides_set(server)
    body = {"type": None, "name_pattern": "{extras} · {dist}", "description": "", "fill_min_km": None, "halfway": True,
            "blocks": [{"id": "b1", "kind": "step", "type": "Run", "ends": "Fill", "share": 1},
                       {"id": "b2", "kind": "set", "set": sid}]}
    assert server.call("PUT", "/api/workout-template/run", body).status_code == 200
    p = Page(browser, server, width=1920, height=1500, now=NOW.isoformat())
    _PUMP[:] = [p]
    p.go("#/settings")
    try:
        line = p.page.locator('[data-role="template-line"]')
        line.wait_for()
        expect(line.locator('[data-role="template-state"]')).to_have_text("yours", use_inner_text=True)
        line.locator('[data-action="edit-template"]').click()
        p.page.wait_for_selector('[data-role="template-help"]')
        assert p.js("location.hash") == "#/workouts/template"
        wu = server.call("GET", f"/api/where-used?kind=set&id={sid}").json()                    # lists the template, never blocks
        assert wu["templates"] == ["run"]
        assert p.errors == [], p.errors
    finally:
        p.close()
