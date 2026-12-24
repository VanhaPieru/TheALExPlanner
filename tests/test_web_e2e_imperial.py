"""QoL-15 end-to-end tests of a workspace in miles (docs/language-and-units.md#units, D-W250…D-W259) in a real browser
(Playwright + Chromium) against the real API on a throw-away folder: the tracked fixture tests/fixtures/workspace_wpd.json
switched to imperial as the Settings switch does it (units, round fill values in miles, " · {dist}" name patterns).
Server and browser clocks are fixed at Wed Nov 4, 2026. Desktop only: 1920 px, plus a check at 960 px.

Checked: calendar chips and week totals, the volume chart's table; the day editor typing 6.2 (stored 9.978, reopened
6.2) and an untouched save keeping 10 km; a set of 400 m reps (day editor, payload name, step lengths in metres);
quick add "GA 6"; a profile pace typed per mile (9:56, stored 6:10.3) and a zone tolerance per mile; the workout
builder's default pattern and preview; the Settings switch dialog and its Undo; the This week line and the print
totals; the share import preview; and web/units.js itself, in the page. Set ALEX_SCREENSHOTS=<folder> for screenshots.
"""
import datetime as dt
import json
import os
from pathlib import Path

import pytest

pytest.importorskip("playwright.sync_api", reason="Playwright is not installed (test-only)")
pytest.importorskip("uvicorn", reason="uvicorn is not installed")

from conftest import ROOT  # noqa: E402
from playwright.sync_api import expect  # noqa: E402
from test_web_e2e import Page, Server, settled_box  # noqa: E402  (the browser fixture is conftest's, one per run)

FIXTURE = ROOT / "tests" / "fixtures" / "workspace_wpd.json"
STARTER = ROOT / "examples" / "starter.alex.json"
NOW = dt.datetime(2026, 11, 4, 9, 30, 0)
MI = 1.609344
_PUMP = []


def imperial_workspace() -> dict:
    d = json.loads(FIXTURE.read_text(encoding="utf-8"))
    d["settings"].update(units="imperial", fill_round_km=0.402, fill_min_km=1.609, progression_stage_km=3.219)
    for w in d["workouts"]:
        w["name_pattern"] = w["name_pattern"].replace(" · {km} km", " · {dist}")
    return d


@pytest.fixture
def server(tmp_path):
    folder = tmp_path / "data"
    folder.mkdir()
    (folder / "workspace.json").write_text(json.dumps(imperial_workspace(), ensure_ascii=False, indent=1), encoding="utf-8")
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


def open_page(browser, server, hash_, ready, width=1920, height=1200):
    p = Page(browser, server, width=width, height=height, now=NOW.isoformat())
    _PUMP[:] = [p]
    p.go(hash_)
    p.page.wait_for_selector(ready, timeout=15000)
    return p


def make(server, workout, km, date, **extra):
    r = server.call("POST", "/api/calendar", {"id": "", "date": date, "sport": "run", "workout": workout, "km": km, **extra})
    assert r.status_code == 201, r.text
    return r.json()


def entry(server, eid):
    return server.call("GET", f"/api/calendar/{eid}").json()


def shot(p, name):
    folder = os.environ.get("ALEX_SCREENSHOTS")
    if folder:
        p.page.wait_for_timeout(300)
        p.page.screenshot(path=str(Path(folder) / f"e2e-imperial-{name}.png"), full_page=True)


def no_sideways_scroll(p):
    return p.no_sideways_scroll()


# ----------------------------------------------------------------------------- calendar, week totals, volume chart
def test_calendar_chips_week_totals_and_the_volume_table_are_in_miles(browser, server):
    p = open_page(browser, server, "#/calendar?date=2026-11-23", ".fc-event.chip")
    try:
        chips = p.page.locator(".fc-event.chip").all_inner_texts()
        assert any("6.8 mi" in c for c in chips), chips                 # the 11 km session of Nov 23
        assert not any(" km" in c for c in chips), chips
        for w in server.call("GET", "/api/weeks?from=2026-11-23&to=2026-11-29").json():
            text = p.page.locator(f'.week-cell[data-week="{w["week_start"]}"]').inner_text()
            assert f"{w['km'] / MI:.0f} mi" in text, text
        table = p.page.locator('[data-role="volume-table"]')
        table.locator("summary").click()
        row = table.locator('tbody tr[data-week="2026-11-23"]')
        api = {w["week_start"]: w for w in server.call("GET", "/api/weeks").json()}
        assert float(row.locator("td").nth(0).inner_text()) == pytest.approx(api["2026-11-23"]["km"] / MI, abs=0.06)
        expect(table.locator("thead th").nth(1)).to_have_text("mi", use_inner_text=True)
        expect(p.page.locator('[data-role="readout"]')).to_contain_text(" mi", use_inner_text=True)
        shot(p, "calendar-1920")
        assert p.errors == [], p.errors
    finally:
        p.close()


def test_at_960_px_the_calendar_and_settings_fit(browser, server):
    p = open_page(browser, server, "#/calendar?date=2026-11-23", ".fc-event.chip", width=960, height=1000)
    try:
        assert no_sideways_scroll(p)
        p.go("#/settings")
        p.page.wait_for_selector('[data-role="units-choice"]')
        expect(p.page.locator('[data-units="imperial"]')).to_have_attribute("aria-pressed", "true")
        assert no_sideways_scroll(p)
        shot(p, "settings-960")
        assert p.errors == [], p.errors
    finally:
        p.close()


# ----------------------------------------------------------------------------- the day editor
def test_the_day_editor_reads_miles_and_an_untouched_save_keeps_the_km(browser, server):
    e = make(server, "wo_ga", 10, "2026-11-18")
    p = open_page(browser, server, f"#/calendar?date=2026-11-18&entry={e['id']}", "dialog.dialog .preview .name")
    try:
        km = p.page.locator('dialog [data-field="km"] input')
        expect(km).to_have_value("6.21")
        expect(p.page.locator('dialog [data-field="km"] .suffix')).to_have_text("mi")
        expect(p.page.locator('dialog [data-field="km"] label')).to_contain_text("Total mi")
        name = p.page.locator("dialog.dialog .preview-body .name")
        expect(name).to_contain_text("6.21 mi")
        assert name.inner_text().endswith("6.21 mi") and "km" not in name.inner_text()
        p.page.locator('dialog [data-field="note"] input, dialog [data-field="note"] textarea').first.fill("untouched km")
        p.page.locator('dialog button[data-action="save"]').click()
        wait_for(lambda: entry(server, e["id"]).get("note") == "untouched km", "the save")
        assert entry(server, e["id"])["km"] == 10                       # never 9.995 or 10.001
        p.page.wait_for_selector("dialog", state="detached")        # typed in miles: 6.2 mi is stored as 9.978 km and reads back as 6.2
        p.go(f"#/calendar?date=2026-11-18&entry={e['id']}&again=1")
        p.page.wait_for_selector("dialog.dialog .preview .name")
        km = p.page.locator('dialog [data-field="km"] input')
        km.fill("6.2")
        km.press("Tab")
        wait_for(lambda: p.page.locator("dialog.dialog .preview-body .name").inner_text().endswith("6.2 mi"), "the preview in miles")
        p.page.locator('dialog button[data-action="save"]').click()
        wait_for(lambda: entry(server, e["id"])["km"] == 9.978, "the miles stored as km")
        p.page.wait_for_selector("dialog", state="detached")
        # the page re-reads its data a moment after a save: reopen the day only once its chip shows the saved distance,
        # or the editor opens on the previous copy (6.21)
        expect(p.page.locator(f'.fc-event[data-entry="{e["id"]}"]')).to_contain_text("6.2 mi")
        p.go(f"#/calendar?date=2026-11-18&entry={e['id']}&again=2")
        p.page.wait_for_selector("dialog.dialog .preview .name")
        expect(p.page.locator('dialog [data-field="km"] input')).to_have_value("6.2")
        assert p.errors == [], p.errors
    finally:
        p.close()


def test_a_400_m_rep_set_keeps_its_metres_in_miles(browser, server):
    """A rep's length ("8×400 m") stays in metres for a runner in miles (day editor, Garmin name, step lengths); only the
    session total ({dist}) is in miles."""
    e = make(server, "wo_vo2", 9.656, "2026-11-19", overrides={"b3": {"params": {"reps": 8, "length": 400, "unit": "m"}}})
    p = open_page(browser, server, f"#/calendar?date=2026-11-19&entry={e['id']}", "dialog.dialog .preview .name")
    try:
        main = p.page.locator("dialog .block.main")
        expect(main.locator('[data-field$="params.length"] input')).to_have_value("400")
        expect(main.locator('[data-field$="params.unit"] select option:checked')).to_have_text("m", use_inner_text=True)
        name = p.page.locator("dialog.dialog .preview-body .name").inner_text()
        assert "8×400 m" in name and "6 mi" in name
        steps = p.page.locator("dialog .preview .step-text").all_inner_texts()
        assert any("Interval 400 m" in s and "/mi" in s for s in steps), steps
        pv = server.call("POST", "/api/preview/workout", {"workout": "wo_vo2", "km": 9.656, "date": "2026-11-19",
                                                          "overrides": e["overrides"]}).json()
        payload = pv["garmin_payload"]
        assert "8×400 m" in payload["workoutName"] and payload["workoutName"].split(" · ")[-1].startswith("6 mi")
        reps = [st["endConditionValue"] for g in payload["workoutSegments"][0]["workoutSteps"] if g["type"] == "RepeatGroupDTO"
                for st in g["workoutSteps"] if st["stepType"]["stepTypeKey"] == "interval"]
        assert 400.0 in reps
        shot(p, "day-400m")
        p.page.keyboard.press("Escape")
        assert p.errors == [], p.errors
    finally:
        p.close()


def test_quick_add_ga_6_is_six_miles(browser, server):
    day = "2026-11-17"
    p = open_page(browser, server, f"#/calendar?date={day}", f'.fc-daygrid-day[data-date="{day}"]')
    try:
        cell = p.page.locator(f'.fc-daygrid-day[data-date="{day}"]')
        cell.scroll_into_view_if_needed()
        b = settled_box(cell)
        p.page.mouse.click(b["x"] + b["width"] / 2, b["y"] + b["height"] - 6)
        qa = p.page.locator("dialog .quick-add-input")
        qa.wait_for()
        assert "total mi" in qa.get_attribute("placeholder")
        qa.type("GA 6", delay=10)
        wait_for(lambda: "6 mi" in p.page.locator("dialog [data-role='quick-add-understood']").inner_text(), "the pill in miles")
        qa.press("Enter")
        wait_for(lambda: p.page.locator('dialog [data-field="km"] input').input_value() == "6", "the total in miles")
        p.page.locator('dialog button[data-action="save"]').click()
        saved = wait_for(lambda: [x for x in server.call("GET", "/api/calendar").json() if x["date"] == day], "the save")
        assert saved[0]["km"] == 9.656
        assert p.errors == [], p.errors
    finally:
        p.close()


# ----------------------------------------------------------------------------- profile, zones, settings
def test_a_pace_per_mile_round_trips_and_a_zone_tolerance_is_per_mile(browser, server):
    p = open_page(browser, server, "#/profile", '[data-field="run.paces.easy"] input')
    try:
        easy = p.page.locator('[data-field="run.paces.easy"] input')
        expect(easy).to_have_value("9:39")                              # 6:00 /km
        expect(p.page.locator('[data-field="run.paces.easy"] .suffix')).to_have_text("/mi", use_inner_text=True)
        easy.fill("9:56")
        easy.press("Tab")
        wait_for(lambda: server.call("GET", "/api/profile").json()["run"]["paces"]["easy"] == "6:10.3", "the pace stored per km")
        p.page.reload()
        p.page.wait_for_selector('[data-field="run.paces.easy"] input')
        expect(p.page.locator('[data-field="run.paces.easy"] input')).to_have_value("9:56")
        # the LT zone: ±10 s/km is ±16 s/mi; 24 s/mi is stored as 14.9 s/km
        p.go("#/profile?zone=lt")
        faster = p.page.locator('#zone-editor [data-field="pace.faster"] input')
        faster.wait_for()
        expect(faster).to_have_value("16")
        expect(p.page.locator('tr[data-zone="lt"]')).to_contain_text("/mi", use_inner_text=True)
        faster.fill("24")
        faster.press("Tab")
        p.page.locator('[data-action="save-zone"]').click()
        wait_for(lambda: next(z for z in server.call("GET", "/api/zones").json() if z["zone"]["key"] == "lt")["zone"]["pace"]["faster"]["s"] == 14.9,
                 "the tolerance stored per km")
        shot(p, "profile")
        assert p.errors == [], p.errors
    finally:
        p.close()


def test_the_workout_builder_defaults_to_dist_and_previews_in_miles(browser, server):
    p = open_page(browser, server, "#/workouts/wo_ga", ".wo-builder .block")
    try:
        name = lambda: p.page.locator(".preview-body .name").first.inner_text()          # noqa: E731
        wait_for(lambda: name().endswith("· 4.97 mi"), "the preview at the next session's 8 km, in miles")
        hint = p.page.locator('[data-role="km-hint"]')
        expect(hint).to_be_hidden()
        pattern = p.page.locator('.wo-builder [data-field="name_pattern"] input')
        pattern.fill("GA{extras} · {km} km")
        expect(hint).to_be_visible()
        expect(hint).to_contain_text("{dist}")
        p.page.locator('button[data-action="discard"]').click()
        p.page.locator('button[data-action="new"]').click()
        # the old workout's builder is still on screen until the route changes: type only into the new, empty one
        p.eventually("location.hash === '#/workouts/new' && document.querySelector('.wo-builder [data-field=\"name\"] input')"
                     " && document.querySelector('.wo-builder [data-field=\"name\"] input').value === ''")
        p.page.locator('.wo-builder [data-field="name"] input').fill("Easy miles")
        expect(p.page.locator('.wo-builder [data-field="name_pattern"] input')).to_have_value("Easy miles{extras} · {dist}")
        assert p.errors == [], p.errors
    finally:
        p.close()


def test_the_settings_switch_shows_its_preview_and_undo_takes_it_back(browser, server):
    p = open_page(browser, server, "#/settings", '[data-role="units-choice"]')
    try:
        fill = p.page.locator('[data-field="fill_min_km"] input')
        assert fill.input_value() == "1" and p.page.locator('[data-field="fill_min_km"] .suffix').inner_text() == "mi"
        expect(p.page.locator('[data-field="default_pace"] input')).to_have_value("10:44")            # 6:40 /km
        p.page.locator('[data-units="metric"]').click()
        dlg = p.page.locator('[data-role="units-dialog"]')
        dlg.wait_for()
        expect(dlg.locator('[data-role="units-count"]')).to_contain_text("future session", use_inner_text=True)
        expect(dlg).to_contain_text("Fill minimum 1 mi → 1.5 km", use_inner_text=True)
        shot(p, "switch-dialog")
        p.page.locator("dialog footer button.primary, dialog .actions button.primary").last.click()
        wait_for(lambda: server.call("GET", "/api/settings").json()["units"] == "metric", "the switch")
        s = server.call("GET", "/api/settings").json()
        assert (s["fill_round_km"], s["fill_min_km"], s["progression_stage_km"]) == (0.5, 1.5, 3)
        wait_for(lambda: p.page.locator('[data-field="fill_min_km"] input').input_value() == "1.5", "the screen in km")
        wait_for(lambda: p.js("window.alex.state.changes && window.alex.state.changes.undo_label"), "the undo label")
        p.page.locator("body").press("Control+z")
        wait_for(lambda: server.call("GET", "/api/settings").json()["units"] == "imperial", "the undo")
        assert server.call("GET", "/api/settings").json()["fill_min_km"] == 1.609
        wait_for(lambda: p.page.locator('[data-field="fill_min_km"] input').input_value() == "1", "the screen in miles again")
        assert p.errors == [], p.errors
    finally:
        p.close()


@pytest.mark.parametrize("width", [1920, 960])
def test_the_miles_preview_lists_every_name_pattern(browser, tmp_path, width):
    """Fix pack 1 (fix 8): the Garmin name-pattern list of the switch preview showed 12 and then an unexpandable
    "and N more"; it lists them all."""
    d = json.loads(FIXTURE.read_text(encoding="utf-8"))                       # metric
    ga = next(w for w in d["workouts"] if w["id"] == "wo_ga")
    for i in range(15):                                                         # 3 patterns + 15 = 18 (> 12)
        d["workouts"].append({**ga, "id": f"wo_more_{i}", "name": f"More easy {i}", "name_pattern": f"More{i}{{extras}} · {{km}} km"})
    folder = tmp_path / "data"
    folder.mkdir()
    (folder / "workspace.json").write_text(json.dumps(d, ensure_ascii=False, indent=1), encoding="utf-8")
    srv = Server(folder, tmp_path / "cfg", clock=lambda: NOW)
    try:
        p = open_page(browser, srv, "#/settings", '[data-role="units-choice"]', width=width)
        try:
            p.page.locator('[data-units="imperial"]').click()
            dlg = p.page.locator('[data-role="units-dialog"]')
            dlg.wait_for()
            names = dlg.locator(".units-patterns li b")
            expect(names).to_have_count(18)
            assert dlg.get_by_text("and 6 more").count() == 0
            last = names.last
            last.scroll_into_view_if_needed()
            expect(last).to_be_visible()
            assert p.errors == [], p.errors
        finally:
            p.close()
    finally:
        srv.stop()


# ----------------------------------------------------------------------------- this week, print, share import
def test_this_week_and_the_print_totals_are_in_miles(browser, server):
    make(server, "wo_ga", 16.093, "2026-11-05")
    p = open_page(browser, server, "#/calendar?date=2026-11-04", '[data-role="this-week"] [data-role="km"]')
    try:
        line = p.page.locator('[data-role="this-week"] [data-role="km"]').inner_text()
        assert "10 mi" in line and "km" not in line, line
        p.js("window.__printed = 0; window.print = () => { window.__printed += 1; }; 0")
        p.page.locator('[data-action="print-plan"]').click()
        p.page.locator('[data-role="print-dialog"]').wait_for(timeout=20000)
        expect(p.page.locator('[data-role="print-dialog"]')).to_contain_text("Include mi", use_inner_text=True)
        p.page.locator('footer [data-action="print"]').click()
        p.page.locator("#print-sheet").wait_for(state="attached", timeout=20000)
        totals = p.page.locator("#print-sheet .ps-wkm").all_inner_texts()
        assert totals and all(t.endswith(" mi") for t in totals), totals
        assert p.errors == [], p.errors
    finally:
        p.close()


def test_the_share_import_preview_is_in_miles(browser, server):
    p = open_page(browser, server, "#/settings", '[data-action="import-share"]')
    try:
        p.page.locator('[data-action="import-share"]').click()
        p.page.locator("dialog [data-role='drop-zone']").wait_for()
        p.page.set_input_files("dialog [data-role='file-input']", str(STARTER))
        p.page.locator("dialog [data-role='plan-preview']").wait_for(timeout=15000)
        weeks = p.page.locator("dialog [data-role='week-km']").all_inner_texts()
        assert weeks and all(w.endswith(" mi") for w in weeks), weeks
        p.page.keyboard.press("Escape")
        assert p.errors == [], p.errors
    finally:
        p.close()


def test_the_units_module_in_the_page(browser, server):
    p = open_page(browser, server, "#/calendar", ".fc-daygrid-day")
    try:
        out = p.js("""async () => {
            const u = await import('/units.js');
            const i18n = await import('/i18n.js');
            return { units: u.units(), input: u.distInputValue(10), km: u.kmFromDist(6.2), name: u.nameDist(10),
                     pace: u.paceDisplay('6:10.3'), stored: u.paceFromTyped(596), back: u.paceDisplay(u.paceFromTyped(596)),
                     strip: u.stripDistance('ALEX · GA · 6.21 mi ½'), keep: u.stripDistance('GA · 10 km ½', true),
                     half: (u.raceOf(21.0975) || {}).key, other: u.otherDistance(16.093), other2: u.otherDistance(15),
                     fmt: i18n.fmtKm(16.093), dist: i18n.fmtDist(10, 2), unitWord: i18n.t('day_editor.km') };
        }""")
        assert out == {"units": "imperial", "input": 6.21, "km": 9.978, "name": "6.21 mi", "pace": "9:56", "stored": "6:10.3",
                       "back": "9:56", "strip": "ALEX · GA", "keep": "GA ½", "half": "half", "other": {"value": 10, "unit": "mi"},
                       "other2": {"value": 15, "unit": "km"}, "fmt": "10 mi", "dist": "6.21", "unitWord": "Total mi"}
        assert p.errors == [], p.errors
    finally:
        p.close()


def test_the_set_pickers_recovery_distance_stays_km_in_miles(browser, server):
    """Fix pack 2 m3: the day editor's recovery distance override is typed in km in both modes, like the Sets editor
    (language-and-units.md#units: "metric in both modes"); 0.25 typed is 0.25 km, never 0.25 mi."""
    e = make(server, "wo_vo2", 12, "2026-11-19",
             overrides={"b2": {"set": "set_strides", "params": {"reps": 4, "length": 100, "unit": "m"}}})
    p = open_page(browser, server, f"#/calendar?date=2026-11-19&entry={e['id']}", "dialog.dialog .preview .name")
    try:
        box = p.page.locator('dialog [data-field$="params.recovery_km"]').first
        expect(box.locator(".suffix")).to_have_text("km")
        box.locator("input").fill("0.25")
        box.locator("input").press("Tab")
        p.page.locator('dialog button[data-action="save"]').click()
        saved = wait_for(lambda: (lambda c: c if c["overrides"]["b2"]["params"].get("recovery_km") else None)(entry(server, e["id"])), "the save")
        assert saved["overrides"]["b2"]["params"]["recovery_km"] == 0.25
        assert p.errors == [], p.errors
    finally:
        p.close()


def test_a_number_field_in_miles_rounds_its_bounds_inwards(browser, server):
    """Fix pack 2 m4: in miles a distance minimum rounds up and a maximum down (0.01 km used to become 0 mi, so 0 passed
    the field and the server answered a raw 422; 0.5 km became 0.3 mi = 0.483 km)."""
    p = open_page(browser, server, "#/calendar", ".fc-daygrid-day")
    try:
        out = p.js("""async () => {
            const { numberInput } = await import('/components/inputs.js');
            const tryIt = (o, typed) => { const c = numberInput(o); c.input.value = typed; return c.get(); };
            const a = numberInput({ min: 0.01, max: 100, distance: true });
            const b = numberInput({ min: 0.5, max: 0.5, distance: true });
            const c = numberInput({ min: 100, max: 500, perDistance: true });
            return { a: [a.input.min, a.input.max], b: [b.input.min, b.input.max], c: [c.input.min, c.input.max],
                     zero: tryIt({ min: 0.01, max: 100, distance: true }, '0') === undefined,
                     low: tryIt({ min: 0.5, max: 100, distance: true }, '0.3') === undefined,
                     ok: tryIt({ min: 0.5, max: 100, distance: true }, '0.32') };
        }""")
        assert out["a"] == ["0.01", "62.13"] and out["b"] == ["0.32", "0.31"] and out["c"] == ["161", "804"]
        assert out["zero"] is True and out["low"] is True and out["ok"] == 0.515
        assert p.errors == [], p.errors
    finally:
        p.close()
