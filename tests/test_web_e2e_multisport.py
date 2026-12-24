"""WP17 M2b: the multi-sport screens with strength beside running, in a real browser against the fake Garmin
(tests/fakes.py). Skipped like tests/test_web_e2e.py when Playwright, Chromium or uvicorn are missing; the server's
clock and the browser's are fixed at Nov 4, 2026.

Checked, at 1920 and 960 px, French included: enabling and disabling a sport in Profile and its tabs; the library's sport
switch and the question "New" asks on All; the calendar's marks, durations and lines per sport, This week's exercise
lines; a session left out of a push and why; a done strength session without distance or pace; the "+ strength" notes
turned into sessions; a share file that needs a sport. With one sport in use: no switch, no tabs, no mark, nothing
data-multisport. Set ALEX_SCREENSHOTS=<folder> to save pictures.
"""
import datetime as dt
import json
import os
import shutil
from pathlib import Path

import pytest

pytest.importorskip("playwright.sync_api", reason="Playwright is not installed (test-only)")
pytest.importorskip("uvicorn", reason="uvicorn is not installed")

from playwright.sync_api import expect  # noqa: E402

import fakes  # noqa: E402
from test_web_e2e import Page, Server  # noqa: E402  (the browser fixture is conftest's, one per run)
from test_wp17_strength import EXERCISES, circuit_blocks, lines_a, workout  # noqa: E402

FakeGarmin = fakes.install()

from alex import garmin as G  # noqa: E402
from alex import garmin_sync as GS  # noqa: E402
from alex import garmin_tools  # noqa: E402

NOW = dt.datetime(2026, 11, 4, 9, 30, 0)
TODAY = "2026-11-04"
WIDTHS = [1920, 960]
SWITCH = '[data-role="sport-switch"]'


@pytest.fixture
def server(tmp_path, template_folder, monkeypatch):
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
    shutil.copytree(template_folder, folder)
    srv = Server(folder, tmp_path / "cfg", clock=lambda: NOW)
    yield srv
    srv.stop()
    FakeGarmin.reset()
    GS.reset()


def ok(r, *codes):
    assert r.status_code in (codes or (200, 201)), r.text
    return r.json()


def enable(server, *sports):
    profile = ok(server.call("GET", "/api/profile"))
    ok(server.call("PUT", "/api/profile", {**profile, "sports": list(sports or ("run", "strength"))}))


def strength(server, sessions=(("2026-11-04", "Strength A"), ("2026-11-06", "Strength A"), ("2026-11-09", "Circuit"))):
    """Strength enabled, the made-up exercises and workouts of tests/test_wp17_strength.py, and sessions of them.
    -> ({workout name: id}, {date: session id})."""
    enable(server)
    ids = {x["id"]: ok(server.call("POST", "/api/exercises", {k: v for k, v in x.items() if k != "id"}))["id"]
           for x in EXERCISES}

    def mapped(blocks):
        for b in blocks:
            if "exercise" in b:
                b["exercise"] = ids[b["exercise"]]
            mapped(b.get("blocks") or [])
        return blocks
    wid = {name: ok(server.call("POST", "/api/workouts", workout("", name, mapped(blocks), **extra)))["id"]
           for name, blocks, extra in (("Strength A", lines_a(), {}),
                                       ("Circuit", circuit_blocks(), {"rest": "1:30", "duration": "0:30"}))}
    sid = {date: ok(server.call("POST", "/api/calendar", {"id": "", "date": date, "sport": "strength",
                                                          "workout": wid[name]}))["id"] for date, name in sessions}
    return wid, sid


def open_page(browser, server, hash_, ready, width, locale="en-US", scheme="light"):
    p = Page(browser, server, width=width, height=1300, now=NOW.isoformat(), locale=locale, scheme=scheme)
    p.go(hash_)
    p.page.wait_for_selector(ready, timeout=20000)
    return p


def shot(p, name):
    out = os.environ.get("ALEX_SCREENSHOTS")
    if out:
        Path(out).mkdir(parents=True, exist_ok=True)
        p.page.wait_for_timeout(300)
        p.page.screenshot(path=str(Path(out) / f"multisport-{name}.png"), full_page=True)


def switch_to(p, label):
    p.page.locator(f"{SWITCH} label", has_text=label).first.click()


# ----------------------------------------------------------------------------- one sport: today's screens
@pytest.mark.parametrize("width", WIDTHS)
def test_one_sport_adds_nothing_but_the_sports_choice(browser, server, width):
    p = open_page(browser, server, "#/calendar?date=2026-11-04", ".fc-event[data-entry]", width)
    try:
        for hash_, ready in (("#/calendar?date=2026-11-04", ".fc-event[data-entry]"), ("#/workouts", ".library-list .lib-item"),
                             ("#/sets", ".library-list .lib-item"), ("#/plans", ".library-list .lib-item"),
                             ("#/plans/plan_marathon_16w", ".planGrid [role='gridcell']"),
                             ("#/settings", "[data-field]"), ("#/sync", '[data-role="pending"]')):
            p.go(hash_)
            p.page.wait_for_selector(ready, timeout=20000)
            p.page.wait_for_timeout(300)
            assert p.page.locator("[data-multisport]").count() == 0, hash_
            assert p.page.locator(f"{SWITCH}:visible").count() == 0, hash_
            assert p.page.locator(".sport-mark").count() == 0, hash_
            assert p.page.locator('[data-role="convert-offer"]:visible').count() == 0, hash_
        p.go("#/profile")
        p.page.wait_for_selector('#profile-sports input[type="checkbox"]')       # the boxes are drawn after the section
        assert p.page.locator('.tabs a[data-tab="general"]').count() == 0
        assert p.page.locator('#profile-sports input[type="checkbox"]').count() == 4        # run, strength, bike, swim
        assert p.page.locator('#profile-sports input[type="checkbox"]:checked').count() == 1
        assert p.errors == []
    finally:
        p.close()


# ----------------------------------------------------------------------------- profile and the libraries
@pytest.mark.parametrize("width", WIDTHS)
def test_enabling_a_sport_gives_tabs_and_is_one_change(browser, server, width):
    p = open_page(browser, server, "#/profile", "#profile-sports", width)
    try:
        p.page.locator('#profile-sports label', has_text="Strength").locator("input").check()
        p.page.wait_for_selector('.tabs a[data-tab="general"]')
        assert ok(server.call("GET", "/api/sports"))["enabled"] == ["run", "strength"]
        shot(p, f"profile-{width}")
        p.page.evaluate("() => window.alex.undo()")
        expect(p.page.locator('.tabs a[data-tab="general"]')).to_have_count(0)
        assert ok(server.call("GET", "/api/sports"))["enabled"] == ["run"]
        assert p.errors == []
    finally:
        p.close()


def test_a_sport_with_sessions_ahead_cannot_be_switched_off(browser, server):
    strength(server)
    p = open_page(browser, server, "#/profile?tab=general", "#profile-sports", 960)
    try:
        box = p.page.locator('#profile-sports label', has_text="Strength").locator("input")
        box.click()
        p.page.wait_for_selector(".toast, #profile-sports .issue, #profile-sports [role='alert']")
        expect(box).to_be_checked()
        assert ok(server.call("GET", "/api/sports"))["enabled"] == ["run", "strength"]
    finally:
        p.close()


@pytest.mark.parametrize("width, locale, all_, other", [(1920, "en-US", "All", "Strength"), (960, "fr-CA", "Tout", "Musculation")])
def test_the_library_switch_filters_and_new_asks_on_all(browser, server, width, locale, all_, other):
    strength(server, sessions=())
    p = open_page(browser, server, "#/workouts", ".library-list .lib-item", width, locale)
    try:
        items = p.page.locator(".library-list .lib-item")
        switch_to(p, all_)
        everything = items.count()
        switch_to(p, other)
        expect(items).to_have_count(2)
        shot(p, f"workouts-{width}")
        p.page.reload()                                        # remembered for this screen
        p.page.wait_for_selector(".library-list .lib-item")
        expect(p.page.locator(".library-list .lib-item")).to_have_count(2)
        switch_to(p, all_)
        expect(items).to_have_count(everything)
        p.page.locator('button[data-action="new"]').click()
        dlg = p.page.locator('dialog[open] [data-role="which-sport"]')
        expect(dlg.locator("button")).to_have_count(2)
        p.page.keyboard.press("Escape")
        p.go("#/sets")                                         # only one sport has sets: no switch there
        p.page.wait_for_selector(".library-list .lib-item")
        assert p.page.locator(f"{SWITCH}:visible").count() == 0
        assert p.errors == []
    finally:
        p.close()


# ----------------------------------------------------------------------------- the calendar
@pytest.mark.parametrize("width, locale", [(1920, "en-US"), (960, "fr-CA")])
def test_the_calendar_and_this_week_show_both_sports(browser, server, width, locale):
    _wid, sid = strength(server)
    p = open_page(browser, server, "#/calendar?date=2026-11-04", ".fc-event[data-entry]", width, locale)
    try:
        chip = p.page.locator(f'.fc-event[data-entry="{sid["2026-11-06"]}"]')
        expect(chip).to_contain_text("Strength A")
        expect(chip).to_contain_text("min")
        assert chip.locator('.sport-mark[data-sport="strength"]').count() == 1
        week = p.page.locator('[data-role="this-week"]')
        expect(week.locator('[data-role="lines"]').first).to_contain_text("Split squat")
        assert week.locator('.sport-mark[data-sport="strength"]').count() > 0
        assert p.page.locator(".wk-sport-line, .wk-sport").count() > 0
        assert p.page.locator(".cal-wrap[data-multisport]").count() == 1
        shot(p, f"calendar-{width}")
        p.page.locator('.vol-head [data-role="sport-switch"] label').last.click()        # time, all sports
        expect(p.page.locator(".vol-seg.by-sport").first).to_be_visible()
        assert p.errors == []
    finally:
        p.close()


# ----------------------------------------------------------------------------- Garmin
@pytest.mark.parametrize("width", WIDTHS)
def test_a_left_out_session_says_why_and_the_rest_is_sent(browser, server, width):
    strength(server, sessions=(("2026-11-09", "Circuit"),))
    p = open_page(browser, server, "#/sync", '[data-role="pending"]', width)
    try:
        p.page.click('[data-role="dry-run"]')
        p.page.wait_for_selector('[data-role="dry-run-result"]', timeout=20000)
        row = p.page.locator('tr[data-op="left_out"]')
        expect(row).to_have_count(1)
        expect(row.locator('[data-role="left-out-why"]')).to_contain_text("Small hops")
        assert row.locator('.sport-mark[data-sport="strength"]').count() == 1
        shot(p, f"sync-{width}")
        assert p.errors == []
    finally:
        p.close()


@pytest.mark.parametrize("width, locale", [(1920, "en-US"), (960, "fr-CA")])
def test_a_done_strength_session_has_time_sets_and_reps_and_no_pace(browser, server, width, locale):
    _wid, sid = strength(server, sessions=(("2026-11-04", "Strength A"),))
    FakeGarmin.add_strength_activity(TODAY, start="07:00:00")
    ok(server.call("POST", "/api/activities/read", {"from": "2026-10-20"}))
    p = open_page(browser, server, "#/calendar?date=2026-11-04", ".fc-event[data-entry]", width, locale)
    try:
        p.page.locator(f'.fc-event[data-entry="{sid[TODAY]}"]').click()
        done = p.page.locator('dialog[open] [data-role="done"]')
        summary = done.locator('[data-role="done-summary"]')
        expect(summary).to_contain_text("14")
        expect(summary).to_contain_text("132")
        compare = done.locator('[data-role="compare"]')
        expect(compare).to_be_visible()
        text = compare.inner_text()
        assert "km" not in text and ("Reps" in text or "Répétitions" in text)
        assert "/km" not in done.inner_text()
        assert done.locator('[data-role="chart"]').count() == 0
        shot(p, f"done-{width}")
        assert p.errors == []
    finally:
        p.close()


# ----------------------------------------------------------------------------- the "+ strength" notes become sessions
@pytest.mark.parametrize("width, locale, other", [(1920, "en-US", "Strength"), (960, "fr-CA", "Musculation")])
def test_notes_become_sessions_and_the_offer_goes_away(browser, server, width, locale, other):
    wid, _sid = strength(server, sessions=())
    before = ok(server.call("GET", "/api/strength-phases/conversion"))
    assert before["sessions"] and before["sports"] == ["strength"]
    keys = [ph["key"] for ph in before["phases"]]
    p = open_page(browser, server, "#/workouts", ".library-list .lib-item", width, locale)
    try:
        switch_to(p, other)
        offer = p.page.locator('[data-role="convert-offer"]')
        expect(offer).to_be_visible()
        offer.locator('[data-action="convert"]').click()
        dlg = p.page.locator('dialog[open] [data-role="convert"]')
        apply = p.page.locator('dialog[open] footer [data-action="apply"]')
        expect(apply).to_be_disabled()
        for key in keys:
            dlg.locator(f'select[data-phase="{key}"]').select_option(label="Strength A")
        expect(apply).to_be_enabled()
        shot(p, f"convert-{width}")
        apply.click()
        expect(offer).to_be_hidden()
        assert ok(server.call("GET", "/api/strength-phases/conversion"))["sessions"] == []
        added = [e for e in ok(server.call("GET", "/api/calendar")) if e.get("workout") == wid["Strength A"]]
        assert len(added) == len(before["sessions"])
        p.page.evaluate("() => window.alex.undo()")            # one change
        expect(offer).to_be_visible()
        assert len(ok(server.call("GET", "/api/strength-phases/conversion"))["sessions"]) == len(before["sessions"])
        assert p.errors == []
    finally:
        p.close()


# ----------------------------------------------------------------------------- a share file of a sport not in use
def test_a_share_file_that_needs_a_sport_offers_to_enable_it(browser, server, tmp_path):
    share = {"format": "alex-share", "schema": 6, "name": "Gym",
             "types": [{"key": "strength", "name": "Strength", "sport": "strength", "color": "#7A5C9E"}],
             "exercises": [{"id": "ex_1", "name": "Plank hold", "sport": "strength"}],
             "workouts": [{"id": "wo_gym", "name": "Gym A", "sport": "strength", "type": "strength",
                           "blocks": [{"id": "b1", "kind": "exercise", "exercise": "ex_1", "sets": 2, "length": 10,
                                       "unit": "reps"}]}]}
    path = tmp_path / "gym.alex.json"
    path.write_text(json.dumps(share), encoding="utf-8")
    p = open_page(browser, server, "#/workouts", ".library-list .lib-item", 960)
    try:
        p.page.locator('[data-action="import-share"]').click()
        p.page.locator('dialog[open] [data-role="file-input"]').set_input_files(str(path))
        need = p.page.locator('dialog[open] [data-role="sports-needed"]')
        expect(need).to_be_visible()
        go = p.page.locator('dialog[open] [data-action="import"]')
        expect(go).to_be_disabled()
        need.locator('[data-role="enable-sports"]').check()
        expect(go).to_be_enabled()
        go.click()
        for _ in range(100):                               # (wait_for_function takes an async function's promise for a yes)
            if "strength" in ok(server.call("GET", "/api/sports"))["enabled"]:
                break
            p.page.wait_for_timeout(100)
        assert any(w["name"] == "Gym A" for w in ok(server.call("GET", "/api/workouts")))
    finally:
        p.close()


# ----------------------------------------------------------------------------- the "+ strength" note once sessions exist
def open_day(p, sid):
    p.page.evaluate("async (id) => { const m = await import('/views/day-editor.js'); const s = await import('/state.js'); "
                    "m.openDayEditor({ entry: s.entryById(id) }); }", sid)
    editor = p.page.locator("dialog[open] .day-editor")
    editor.locator('[data-field="note"]').wait_for()
    return editor


@pytest.mark.parametrize("width", WIDTHS)
def test_a_run_day_keeps_the_strength_note_picker_only_while_it_has_one(browser, server, width):
    enable(server)
    entries = [e for e in ok(server.call("GET", "/api/calendar")) if e["date"] > TODAY and e.get("sport", "run") == "run"]
    noted = next(e for e in entries if e.get("strength"))
    bare = next(e for e in entries if not e.get("strength"))
    p = open_page(browser, server, f"#/calendar?date={bare['date']}", ".fc-event[data-entry]", width)
    try:
        editor = open_day(p, bare["id"])
        expect(editor.locator('[data-field="strength"]')).to_be_hidden()
        p.page.locator('dialog[open] [data-action="cancel"]').click()
        editor = open_day(p, noted["id"])
        picker = editor.locator('[data-field="strength"] select')
        expect(picker).to_be_visible()
        picker.select_option(label="—")                       # it stays while the editor is open, to be chosen again
        expect(picker).to_be_visible()
        p.page.locator('dialog[open] [data-action="save"]').click()
        wait_for(p, lambda: not next(e for e in ok(server.call("GET", "/api/calendar")) if e["id"] == noted["id"]).get("strength"))
        enable(server, "run")                                 # running only: the picker is where it always was
        p.page.reload()
        p.page.wait_for_selector("html[data-ready='1']")
        expect(open_day(p, bare["id"]).locator('[data-field="strength"]')).to_be_visible()
        assert p.errors == []
    finally:
        p.close()


def wait_for(p, fn, tries=100):
    for _ in range(tries):
        if fn():
            return
        p.page.wait_for_timeout(100)
    raise AssertionError("timed out")


@pytest.mark.parametrize("width", WIDTHS)
def test_the_library_the_offer_and_the_tabs_by_sport(browser, server, width):
    strength(server, sessions=())
    p = open_page(browser, server, "#/workouts", ".library-list .lib-item", width)
    try:
        offer = p.page.locator('[data-role="convert-offer"]')
        types = p.page.locator(".type-grid")
        at = p.page.locator('[aria-label="Preview at"]')
        switch_to(p, "All")
        expect(offer).to_be_visible()
        expect(types).to_contain_text("Recovery")
        expect(at).to_be_visible()
        switch_to(p, "Strength")                               # nothing open: nothing of running's
        expect(offer).to_be_visible()
        expect(types).not_to_contain_text("Recovery")
        expect(at).to_have_count(0)
        p.page.reload()                                        # the switch is remembered: the same from the start
        p.page.wait_for_selector(".library-list .lib-item")
        expect(types).not_to_contain_text("Recovery")
        expect(at).to_have_count(0)
        switch_to(p, "Run")
        expect(offer).to_be_hidden()
        expect(at).to_be_visible()
        # every Profile tab has the sports' marks
        for tab in ("general", "run", "strength"):
            p.go(f"#/profile?tab={tab}")
            p.page.wait_for_selector(f'.tabs a[data-tab="{tab}"]')
            p.page.wait_for_timeout(200)
            for sport in ("run", "strength"):
                box = p.page.locator(f'.tabs a[data-tab="{sport}"] .sport-mark svg').bounding_box()
                assert box and box["width"] >= 10, (tab, sport, box)
            shot(p, f"profile-tab-{tab}-{width}")
        assert p.errors == []
    finally:
        p.close()


#: the plan grid's row heights, in pixels
ROWS = "() => [...document.querySelectorAll('.planGrid .wk-head')].map((h) => Math.round(h.getBoundingClientRect().height)).join(' ')"


@pytest.mark.parametrize("width", WIDTHS)
def test_the_week_print_and_plan_grid_are_compact(browser, server, width):
    plan_hash = "#/plans/plan_marathon_16w"
    cell = '.planGrid [role="gridcell"][data-count="1"]'
    p = open_page(browser, server, plan_hash, cell, width)
    try:
        p.page.wait_for_timeout(1500)                                        # the engine's names redraw the grid
        one = p.page.evaluate(ROWS)
        _wid, sid = strength(server)
        p.page.reload()
        p.page.wait_for_selector(f"{cell} .chip-colored .sport-mark")        # the mark is inside the chip
        p.page.wait_for_timeout(1500)                                        # the engine's names redraw the grid
        grown = [int(b) - int(a) for a, b in zip(one.split(), p.page.evaluate(ROWS).split())]
        assert max(grown) <= 2, grown                                        # no row grows a line
        assert p.page.evaluate("document.documentElement.scrollWidth - document.documentElement.clientWidth") <= 0
        shot(p, f"plan-grid-{width}")

        p.go("#/calendar?date=2026-11-04")
        week = p.page.locator('[data-role="this-week"]')
        lines = week.locator('[data-role="lines"]').first
        lines.wait_for()
        assert " · " in lines.inner_text() and "\n" in lines.get_attribute("title")
        row = week.locator('.tw-day[data-date="2026-11-06"]')
        assert row.bounding_box()["height"] < 40
        shot(p, f"week-{width}")
        lines.click()
        p.page.wait_for_selector("dialog[open] .day-editor")
        p.page.locator('dialog[open] [data-action="cancel"]').click()

        p.js("window.__printed = 0; window.print = () => { window.__printed += 1; }; 0")
        p.page.locator('[data-action="print-plan"]').click()
        p.page.locator('[data-role="print-dialog"]').wait_for(timeout=20000)
        p.page.locator('footer [data-action="print"]').click()
        sheet = p.page.locator("#print-sheet")
        sheet.wait_for(state="attached", timeout=20000)
        run_on = sheet.locator(f'[data-entry="{sid["2026-11-09"]}"] [data-role="lines"]').text_content()     # the circuit
        assert " · " in run_on and "rounds (" in run_on and "  " not in run_on, run_on
        p.page.emulate_media(media="print")
        assert sheet.locator(f'[data-entry="{sid["2026-11-06"]}"] [data-role="lines"]').bounding_box()["height"] < 140
        shot(p, f"print-{width}")
        assert p.errors == []
    finally:
        p.close()
