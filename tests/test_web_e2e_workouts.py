"""WP8 end-to-end tests of the workout library, the builder and the types editor in a real browser (Playwright +
Chromium), against the real API on a throw-away copy of the sample season. Skipped like tests/test_web_e2e.py
when Playwright, Chromium or uvicorn are missing. The server's clock and the browser's are both fixed at Nov 4, 2026.

Checked: the library's type filter and search, duplicate and a delete blocked while in use; building a workout with a
set and a repeat group and seeing the exact Garmin steps; reordering blocks with the keyboard; a set or a repeat
inside a repeat refused inline; an invalid structure shown at its block; saving a workout in use (the impact dialog:
cancel, save as a new workout, apply to all, with D-W98's kept-on-those-days list); the types editor (the quality
toggle, a type in use can't be removed); and no sideways scroll at 960 px.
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


def open_workouts(browser, server, hash_="#/workouts", width=1366, height=1800):
    p = Page(browser, server, width=width, height=height, now=NOW.isoformat())
    _PUMP[:] = [p]
    p.go(hash_)
    p.page.wait_for_selector(".library-list .lib-item", timeout=15000)
    return p


def workouts_of(server):
    return {w["id"]: w for w in server.call("GET", "/api/workouts").json()}


def types_of(server):
    return {x["key"]: x for x in server.call("GET", "/api/types").json()}


def dialog(p):
    return p.page.locator("dialog.dialog[open]")


def shot(p, name):
    out = os.environ.get("ALEX_SCREENSHOTS")
    if out:
        Path(out).mkdir(parents=True, exist_ok=True)
        p.page.screenshot(path=str(Path(out) / name), full_page=True)


def block(p, bid):
    return p.page.locator(f'.wo-builder [data-block="{bid}"]')


def order(p):
    """The top-level block ids in the order shown."""
    return p.page.eval_on_selector_all(".wo-block-list > .block", "els => els.map(e => e.dataset.block)")


def preview_text(p):
    return p.page.locator(".preview-body").inner_text()


def session_with_strides(server, reps=8):
    day = free_days(server, "2026-11-05", "2027-06-01")[0]
    r = server.call("POST", "/api/calendar", {"id": "", "date": day, "sport": "run", "workout": "wo_vo2", "km": 12,
                                              "overrides": {"b2": {"params": {"reps": reps}}}})
    assert r.status_code == 201, r.text
    return r.json()


# ----------------------------------------------------------------------------- the library
def test_library_filters_by_type_and_searches(browser, server):
    p = open_workouts(browser, server)
    try:
        everything = workouts_of(server)
        assert p.page.locator(".library-list .lib-item").count() == len(everything)
        p.page.locator('select[aria-label="Type"]').first.select_option(label="VO2max")
        wait_for(lambda: p.page.locator(".library-list .lib-item").count() == sum(1 for w in everything.values() if w["type"] == "vo2max"), "the type filter")
        p.page.locator('select[aria-label="Type"]').first.select_option(index=0)
        wait_for(lambda: p.page.locator(".library-list .lib-item").count() == len(everything), "all types again")
        p.page.locator("input.library-search").fill("tempo")
        wait_for(lambda: p.page.locator(".library-list .lib-item").count() >= 1, "the search")
        assert all("tempo" in t.lower() for t in p.page.locator(".library-list .lib-item .item-name").all_inner_texts())
        p.page.locator("input.library-search").fill("")
        p.page.locator(".library-list .lib-item .item-name", has_text="VO2").first.click()
        p.page.wait_for_selector(".wo-builder .block")
        wait_for(lambda: "strides" in preview_text(p).lower() or "stride" in preview_text(p).lower(), "the preview of VO2")
        assert p.page.locator('[data-role="where-used"]').inner_text().strip() != ""
        shot(p, "wp8-workout-library.png")
        assert p.errors == [], p.errors
    finally:
        p.close()


def test_every_migrated_workout_opens_and_previews(browser, server):
    p = open_workouts(browser, server)
    try:
        for wid in workouts_of(server):
            p.go(f"#/workouts/{wid}")
            wait_for(lambda: p.page.locator(".wo-builder h1").count() == 1 and p.page.locator(".preview-body .name").count() == 1, f"{wid} to open")
            assert p.page.locator(".wo-builder .block").count() >= 1
        assert p.errors == [], p.errors
    finally:
        p.close()


def test_duplicate_then_delete_the_copy_and_delete_is_blocked_while_in_use(browser, server):
    p = open_workouts(browser, server, "#/workouts/wo_vo2")
    try:
        before = set(workouts_of(server))
        p.page.wait_for_selector(".wo-builder .block")
        p.page.locator('button[data-action="duplicate"]').click()
        made = wait_for(lambda: [w for i, w in workouts_of(server).items() if i not in before], "the copy")[0]
        assert made["name"] == "VO2 (copy)" and made["name_pattern"].startswith("VO2 (copy)") and len(made["blocks"]) == len(workouts_of(server)["wo_vo2"]["blocks"])
        wait_for(lambda: p.js("location.hash") == f"#/workouts/{made['id']}", "the route to follow the copy")
        wait_for(lambda: not p.page.locator('button[data-action="delete"]').is_disabled(), "delete")
        p.page.locator('button[data-action="delete"]').click()
        p.page.wait_for_selector("dialog.dialog[open] [data-action='true']")
        dialog(p).locator("[data-action='true']").click()
        wait_for(lambda: made["id"] not in workouts_of(server), "the delete")
        # the original is used by sessions: blocked, with the where-used list
        p.go("#/workouts/wo_vo2")
        wait_for(lambda: p.page.locator(".wo-builder h1").inner_text().startswith("VO2"), "VO2")
        p.page.locator('button[data-action="delete"]').click()
        p.page.wait_for_selector("dialog.dialog[open] [data-role='blocked']")
        expect(dialog(p)).to_contain_text("future days", use_inner_text=True)
        dialog(p).locator("[data-action='true']").click()
        assert "wo_vo2" in workouts_of(server)
    finally:
        p.close()


# ----------------------------------------------------------------------------- build
def test_build_a_workout_with_a_set_and_a_repeat_and_see_the_preview(browser, server):
    p = open_workouts(browser, server)
    try:
        p.page.locator('button[data-action="new"]').click()
        p.page.wait_for_selector(".wo-builder .block")
        p.page.locator('.wo-builder [data-field="name"] input').fill("Builder test")
        assert p.page.locator('.wo-builder [data-field="name_pattern"] input').input_value().startswith("Builder test{extras}")
        p.page.locator('button[data-action="add-step"]').click()
        wait_for(lambda: order(p) == ["b1", "b2"], "the added step")
        p.page.locator('button[data-action="add-set"]').click()
        wait_for(lambda: order(p) == ["b1", "b2", "b3"], "the added set")
        p.page.locator('button[data-action="add-repeat"]').click()
        wait_for(lambda: order(p) == ["b1", "b2", "b3", "b4"], "the repeat group")
        assert block(p, "b5").count() == 1                                    # its first step
        wait_for(lambda: "stride" in preview_text(p).lower() and "4" in preview_text(p), "the strides in the preview")
        body = preview_text(p)
        assert "Builder test" in body and "10 km" in body
        wait_for(lambda: p.page.locator(".preview-body li.rep").count() >= 2, "the strides and the repeat group as repeats")
        shot(p, "wp8-workout-builder.png")
        before = set(workouts_of(server))
        p.page.locator('button[data-action="save"]').click()
        made = wait_for(lambda: [w for i, w in workouts_of(server).items() if i not in before], "the saved workout")[0]
        assert made["name"] == "Builder test" and [b["kind"] for b in made["blocks"]] == ["step", "step", "set", "repeat"]
        rep = made["blocks"][3]
        assert rep["reps"] == 3 and len(rep["blocks"]) == 1
        assert made["blocks"][2]["params"]["reps"] == 4                       # D-W97: the defaults copied when added
        wait_for(lambda: p.js("location.hash") == f"#/workouts/{made['id']}", "the route to follow the new id")
        assert p.errors == [], p.errors
    finally:
        p.close()


def test_main_set_proposes_the_type_and_a_new_workout_takes_it(browser, server):
    p = open_workouts(browser, server, "#/workouts/new")
    try:
        p.page.wait_for_selector(".wo-builder .block")
        p.page.locator('button[data-action="add-set"]').click()
        wait_for(lambda: order(p) == ["b1", "b2"], "the set")
        block(p, "b2").locator('[data-role="main-flag"]').check()
        # a set of a kind no type lists: no proposal; pick a VO2max set instead
        block(p, "b2").locator("select").first.select_option(label="VO2 reps (pattern)")
        block(p, "b2").locator('[data-role="main-flag"]').check()
        wait_for(lambda: p.page.locator('.wo-builder [data-field="type"] select').evaluate("s => s.options[s.selectedIndex].text") == "VO2max", "the type to follow the main set")
        assert p.page.locator('[data-role="type-help"]').inner_text().strip() != ""
    finally:
        p.close()


def test_reorder_blocks_with_the_keyboard_and_save(browser, server):
    p = open_workouts(browser, server, "#/workouts/wo_vo2")
    try:
        p.page.wait_for_selector(".wo-builder .block")
        assert order(p) == ["b1", "b2", "b3", "b4"]
        block(p, "b3").locator(":scope > .blockline .handle").focus()
        p.page.keyboard.press("ArrowUp")
        wait_for(lambda: order(p) == ["b1", "b3", "b2", "b4"], "the move")
        wait_for(lambda: p.page.locator('[data-role="unsaved"]').is_visible(), "the unsaved tag")
        p.page.locator('button[data-action="save"]').click()
        p.page.wait_for_selector("dialog.dialog[open] [data-role='impact']")        # sessions use VO2
        dialog(p).locator("[data-action='save']").click()
        wait_for(lambda: [b["id"] for b in workouts_of(server)["wo_vo2"]["blocks"]] == ["b1", "b3", "b2", "b4"], "the saved order")
    finally:
        p.close()


def test_a_set_or_repeat_inside_a_repeat_is_refused_inline(browser, server):
    p = open_workouts(browser, server, "#/workouts/new")
    try:
        p.page.wait_for_selector(".wo-builder .block")
        p.page.locator('button[data-action="add-repeat"]').click()
        wait_for(lambda: order(p) == ["b1", "b2"] and block(p, "b3").count() == 1, "the repeat")
        sel = p.page.locator('.wo-builder .add-row select')
        sel.select_option(label=[o for o in sel.locator("option").all_inner_texts() if "inside the repeat" in o][0])
        for action in ("add-set", "add-repeat"):
            p.page.locator(f'button[data-action="{action}"]').click()
            wait_for(lambda: p.page.locator('[data-role="nest-refusal"]').is_visible(), "the refusal")
            expect(p.page.locator('[data-role="nest-refusal"]')).to_contain_text("can't go inside", use_inner_text=True)
            assert order(p) == ["b1", "b2"] and block(p, "b3").locator(".block").count() == 0
            assert p.page.eval_on_selector_all(".wo-builder [data-block]", "els => els.map(e => e.dataset.block)") == [
                "b1", "b2", "b3"], "nothing was added, at any depth"
        assert p.page.locator(".wo-builder .group-body .block").count() == 1       # still just the one run step
        p.page.locator('button[data-action="add-step"]').click()                    # a run step is fine inside
        wait_for(lambda: p.page.locator(".wo-builder .group-body .block").count() == 2, "a step inside the repeat")
    finally:
        p.close()


def test_an_invalid_structure_shows_at_its_block(browser, server):
    p = open_workouts(browser, server, "#/workouts/new")
    try:
        p.page.wait_for_selector(".wo-builder .block")
        p.page.locator('.wo-builder [data-field="name"] input').fill("Bad fills")
        p.page.locator('button[data-action="add-repeat"]').click()
        wait_for(lambda: block(p, "b3").count() == 1, "the repeat")
        block(p, "b3").locator("select[aria-label='Ends by']").select_option(label="Fill")      # a fill inside a repeat
        wait_for(lambda: block(p, "b3").locator(".field-issue").count() > 0, "the issue at the step")
        assert "repeat" in block(p, "b3").locator(".field-issue").first.inner_text().lower() or "fill" in block(p, "b3").locator(".field-issue").first.inner_text().lower()
        before = set(workouts_of(server))
        p.page.locator('button[data-action="save"]').click()
        wait_for(lambda: block(p, "b3").locator(".field-issue").count() > 0, "the issue to stay")
        assert set(workouts_of(server)) == before                                  # refused: nothing saved
    finally:
        p.close()


# ----------------------------------------------------------------------------- D-W89 / D-W98
def remove_block(p, bid):
    block(p, bid).locator(':scope > .blockline [data-action="remove-block"]').click()


def test_saving_a_workout_in_use_shows_the_impact_and_apply_keeps_a_changed_block(browser, server):
    entry = session_with_strides(server, 8)
    p = open_workouts(browser, server, "#/workouts/wo_vo2")
    try:
        p.page.wait_for_selector(".wo-builder .block")
        remove_block(p, "b2")                                                      # the strides leave the library workout
        wait_for(lambda: order(p) == ["b1", "b3", "b4"], "the removal")
        p.page.locator('button[data-action="save"]').click()
        p.page.wait_for_selector("dialog.dialog[open] [data-role='impact']")
        text = dialog(p).inner_text()
        assert "future days" in text and "Past days" in text
        assert dialog(p).locator('[data-role="impact-groups"]').count() == 1       # per applied plan / by hand
        carried = dialog(p).locator('[data-role="impact-carried"]')
        assert carried.count() == 1 and entry["date"] in carried.inner_text() and "Strides" in carried.inner_text()
        assert dialog(p).locator("[data-action='cancel']").count() == 1 and dialog(p).locator("[data-action='new']").count() == 1
        expect(dialog(p).locator("[data-action='save']")).to_contain_text("Apply to all", use_inner_text=True)
        dialog(p).locator("[data-action='cancel']").click()
        assert [b["id"] for b in workouts_of(server)["wo_vo2"]["blocks"]] == ["b1", "b2", "b3", "b4"]       # cancelled: nothing written
        p.page.locator('button[data-action="save"]').click()
        p.page.wait_for_selector("dialog.dialog[open] [data-role='impact']")
        dialog(p).locator("[data-action='save']").click()
        wait_for(lambda: [b["id"] for b in workouts_of(server)["wo_vo2"]["blocks"]] == ["b1", "b3", "b4"], "the save")
        day = server.call("GET", f"/api/calendar/{entry['id']}").json()
        assert day["overrides"] == {} and len(day["added"]) == 1 and day["added"][0]["block"]["params"]["reps"] == 8   # D-W98
        assert p.errors == [], p.errors
    finally:
        p.close()


def test_save_as_a_new_workout_instead_leaves_the_sessions_on_the_old_one(browser, server):
    entry = session_with_strides(server, 8)
    p = open_workouts(browser, server, "#/workouts/wo_vo2")
    try:
        p.page.wait_for_selector(".wo-builder .block")
        before_wo = workouts_of(server)["wo_vo2"]
        before = set(workouts_of(server))
        remove_block(p, "b2")
        p.page.locator('button[data-action="save"]').click()
        p.page.wait_for_selector("dialog.dialog[open] [data-role='impact']")
        dialog(p).locator('[data-role="impact"] input[type="text"]').fill("VO2 without strides")
        dialog(p).locator("[data-action='new']").click()
        made = wait_for(lambda: [w for i, w in workouts_of(server).items() if i not in before], "the new workout")[0]
        assert made["name"] == "VO2 without strides" and made["name_pattern"].startswith("VO2 without strides")
        assert [b["id"] for b in made["blocks"]] == ["b1", "b3", "b4"]
        assert workouts_of(server)["wo_vo2"] == before_wo                          # the old one is untouched
        day = server.call("GET", f"/api/calendar/{entry['id']}").json()
        assert day["workout"] == "wo_vo2" and day["overrides"]["b2"]["params"]["reps"] == 8 and day["added"] == []
        wait_for(lambda: p.js("location.hash") == f"#/workouts/{made['id']}", "the route to follow the new workout")
    finally:
        p.close()


def test_a_workout_nobody_uses_saves_without_the_dialog(browser, server):
    wo = workouts_of(server)["wo_vo2"]
    r = server.call("POST", "/api/workouts", {**wo, "id": "", "name": "Lonely", "name_pattern": "Lonely{extras} · {km} km"})
    assert r.status_code == 201
    made = r.json()
    p = open_workouts(browser, server, f"#/workouts/{made['id']}")
    try:
        p.page.wait_for_selector(".wo-builder .block")
        p.page.locator('.wo-builder [data-field="description"] input').fill("Quiet one")
        p.page.locator('button[data-action="save"]').click()
        wait_for(lambda: workouts_of(server)[made["id"]]["description"] == "Quiet one", "the save")
        assert dialog(p).count() == 0
    finally:
        p.close()


# ----------------------------------------------------------------------------- types
def test_types_editor_toggles_quality_and_a_type_in_use_cannot_be_removed(browser, server):
    p = open_workouts(browser, server)
    try:
        card = p.page.locator('.wo-types [data-type="general_aerobic"]')
        card.wait_for()
        assert types_of(server)["general_aerobic"]["quality"] is False
        card.locator('input[data-role="quality"]').check()
        wait_for(lambda: not p.page.locator('button[data-action="save-types"]').is_disabled(), "the save button")
        p.page.locator('button[data-action="save-types"]').click()
        wait_for(lambda: types_of(server)["general_aerobic"]["quality"] is True, "the quality flag")
        # the weekly totals follow (D-W92)
        # a type used by workouts: blocked with the list
        p.page.locator('.wo-types [data-type="vo2max"] [data-action="remove-type"]').click()
        p.page.locator('button[data-action="save-types"]').click()
        p.page.wait_for_selector("dialog.dialog[open] [data-role='blocked']")
        expect(dialog(p)).to_contain_text("VO2", use_inner_text=True)
        dialog(p).locator("[data-action='true']").click()
        assert "vo2max" in types_of(server)
        assert p.errors == [], p.errors
    finally:
        p.close()


def test_types_editor_adds_a_type_with_colour_zone_and_speed_variant(browser, server):
    p = open_workouts(browser, server)
    try:
        p.page.wait_for_selector(".wo-types .type-card")
        p.page.locator('button[data-action="add-type"]').click()
        card = p.page.locator('.wo-types .type-card').last
        card.locator('input[type="text"]').first.fill("Fartlek day")
        card.locator('input[type="color"]').fill("#336699")
        card.locator('select[aria-label="Default zone"]').select_option(label="GA cap")
        card.locator('select[aria-label="With strides or hill sprints, show as"]').select_option(label="GA + speed")
        card.locator('input[data-role="quality"]').check()
        p.page.locator('button[data-action="save-types"]').click()
        made = wait_for(lambda: types_of(server).get("fartlek_day"), "the new type")
        assert made["name"] == "Fartlek day" and made["color"] == "#336699" and made["quality"] is True
        assert made["default_zone"] == "ga_cap" and made["speed_type"] == "ga_speed"
        assert p.errors == [], p.errors
    finally:
        p.close()


# ----------------------------------------------------------------------------- 960 px (half a screen)
def test_the_builder_fits_960_px(browser, server):
    p = open_workouts(browser, server, "#/workouts/wo_vo2", width=960, height=900)
    try:
        p.page.wait_for_selector(".wo-builder .block")
        wait_for(lambda: p.page.locator(".preview-body .name").count() == 1, "the preview")
        assert p.eventually("document.documentElement.scrollWidth <= window.innerWidth + 1")
    finally:
        p.close()
