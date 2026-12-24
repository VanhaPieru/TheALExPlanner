"""WP17 M1b: the front end with a second sport, in a real browser. The second sport is the made-up one of
``tests/fake_sport.py`` (sized by a time, no km, no sets, a block kind of its own), installed in the test server, which
runs in this process. Skipped like tests/test_web_e2e.py when Playwright, Chromium or uvicorn are missing; the server's
clock and the browser's are fixed at Nov 4, 2026.

Checked, at 1920 and 960 px: building a workout of the other sport with the controls its vocabulary gives it (and none
of the running ones); the zone, type and set pickers filtered to the item's sport; a session sized by a duration, from
the day editor's grouped workout list; a running session changed to the other sport's workout; a sport sized by km or a
time (``FakeRide``); a plan day of the other sport; a size that can't be read is never dropped; the library's sport
filter; quick add with a duration. With one sport in use, every screen offers exactly what it did and nothing is marked
data-multisport. What a sport's own file can change is in tests/test_web_e2e_sport_hooks.py. Set
ALEX_SCREENSHOTS=<folder> to save pictures.
"""
import datetime as dt
import os
import shutil
from dataclasses import asdict
from pathlib import Path

import pytest

pytest.importorskip("playwright.sync_api", reason="Playwright is not installed (test-only)")
pytest.importorskip("uvicorn", reason="uvicorn is not installed")

import fake_sport  # noqa: E402
from test_web_e2e import Page, Server  # noqa: E402  (the browser fixture is conftest's, one per run)
from test_web_e2e_calendar import _PUMP, free_days, wait_for  # noqa: E402

NOW = dt.datetime(2026, 11, 4, 9, 30, 0)
WIDTHS = [1920, 960]


@pytest.fixture
def module():
    """The second sport the server has; a test can ask for FakeRide with @pytest.mark.parametrize."""
    return fake_sport.FakeSport()


@pytest.fixture
def server(tmp_path, template_folder, monkeypatch, module):
    fake_sport.install(monkeypatch, module)
    folder = tmp_path / "data"
    shutil.copytree(template_folder, folder)
    srv = Server(folder, tmp_path / "cfg", clock=lambda: NOW)
    yield srv
    srv.stop()


def enable_fake(server, sports=("run", "fake")):
    profile = server.call("GET", "/api/profile").json()
    r = server.call("PUT", "/api/profile", {**profile, "sports": list(sports)})
    assert r.status_code == 200, r.text


def add_workout(server, workout):
    """A workout of tests/fake_sport.py, as the API takes it."""
    def plain(x):
        return {k: plain(v) for k, v in x.items() if v is not None} if isinstance(x, dict) else [plain(v) for v in x] if isinstance(x, list) else x
    r = server.call("POST", "/api/workouts", {**plain(asdict(workout)), "id": ""})
    assert r.status_code == 201, r.text
    return r.json()


def add_session(server, day, wo, **kw):
    r = server.call("POST", "/api/calendar", {"id": "", "date": day, "sport": "fake", "workout": wo["id"], **kw})
    assert r.status_code == 201, r.text
    return r.json()


def add_fake_workout(server):
    body = {"id": "", "name": "Circuit", "sport": "fake", "type": "fake_day", "name_pattern": "Circuit{extras} · {size}",
            "description": "", "halfway": False, "blocks": [
                {"id": "b1", "kind": "step", "type": "Warm-up", "ends": "Fill"},
                {"id": "b2", "kind": "drill", "reps": 10, "time": "1:30", "note": "Squat"}]}
    r = server.call("POST", "/api/workouts", body)
    assert r.status_code == 201, r.text
    return r.json()


def open_page(browser, server, hash_, ready, width):
    p = Page(browser, server, width=width, height=1500, now=NOW.isoformat())
    _PUMP[:] = [p]
    p.go(hash_)
    p.page.wait_for_selector(ready, timeout=20000)
    return p


def shot(p, name):
    out = os.environ.get("ALEX_SCREENSHOTS")
    if out:
        Path(out).mkdir(parents=True, exist_ok=True)
        p.page.wait_for_timeout(300)
        p.page.screenshot(path=str(Path(out) / f"sports-{name}.png"), full_page=True)


def labels(locator):
    """The option labels of a select."""
    return [t.strip() for t in locator.locator("option").all_inner_texts()]


def choose(p, value):
    """The library's sport switch (M2b): "" = All, else a sport's key."""
    p.page.locator(f'[data-role="sport-switch"]:visible label:has(input[value="{value}"])').first.click()


def chosen(p):
    return p.page.locator('[data-role="sport-switch"]:visible input:checked').first.get_attribute("value")


def workouts_of(server):
    return {w["id"]: w for w in server.call("GET", "/api/workouts").json()}


def sessions_of(server):
    return {e["id"]: e for e in server.call("GET", "/api/calendar").json()}


def open_day(p, **o):
    p.page.evaluate("async (o) => { const m = await import('/views/day-editor.js'); "
                    "const entry = o.id ? (await import('/state.js')).entryById(o.id) : null; "
                    "m.openDayEditor(entry ? { entry } : o); }", o)
    p.page.wait_for_selector("dialog .day-editor [data-field='workout'] select")
    return p.page.locator("dialog .day-editor")


def pick_workout(editor, label):
    editor.locator("[data-field='workout'] select").select_option(label=label)


# ----------------------------------------------------------------------------- the builder and the pickers
@pytest.mark.parametrize("width", WIDTHS)
def test_build_a_workout_of_another_sport(browser, server, width):
    enable_fake(server)
    p = open_page(browser, server, "#/workouts", ".library-list .lib-item", width)
    try:
        choose(p, "fake")
        p.page.locator('button[data-action="new"]').click()
        builder = p.page.locator(".wo-builder")
        p.page.wait_for_selector('.wo-builder [data-action="add-drill"]')
        # what the sport hasn't isn't offered: no sets, no km to fill, no halfway, no km to preview at
        assert builder.locator('[data-action="add-set"]').count() == 0
        assert builder.locator('[data-action="add-step"]').inner_text() == "+ Step"
        assert builder.locator('[data-field="fill_min_km"]').count() == 0
        assert "Halfway" not in builder.inner_text()
        assert p.page.locator('input[aria-label="Preview at"]').count() == 1
        assert p.page.locator('input[aria-label="Preview at"]').input_value() == "1:00"
        assert labels(builder.locator('[data-field="type"] select')) == ["Fake day"]
        builder.locator('[data-field="name"] input').fill("Gym circuit")
        builder.locator('[data-action="add-drill"]').click()
        drill = builder.locator(".wo-block-list > .block").nth(1)
        drill.locator('[data-block-field="reps"]').fill("12")
        assert "12 reps" in drill.locator(".summary").inner_text()                # as it is typed, without leaving the field
        drill.locator('[data-block-field="note"]').fill("Squat")
        assert drill.locator(".summary").inner_text() == "12 reps · 1:00 · Squat"
        # a step of this sport: its own step types and end kinds, and only its own zones
        builder.locator('[data-action="add-step"]').click()
        step = builder.locator(".wo-block-list > .block").nth(2)
        assert step.locator(".kind.tag").inner_text().strip().lower() == "step"
        assert labels(step.locator('select[aria-label="Ends by"]')) == ["Time", "Lap button", "Fill"]
        picker = step.locator(".target-field").inner_text() + " ".join(
            " ".join(labels(s)) for s in step.locator(".target-field select").all())
        assert "Fake easy" in picker and "Threshold" not in picker and "Marathon" not in picker, picker
        # the preview is the engine's: the drill's own text, no km anywhere
        wait_for(lambda: "3×12" in p.page.locator(".preview-body").inner_text(), "the drill in the preview")
        assert " km" not in p.page.locator(".preview-body").inner_text()
        shot(p, f"builder-{width}")
        before = set(workouts_of(server))
        p.page.locator('button[data-action="save"]').click()
        made = wait_for(lambda: [w for i, w in workouts_of(server).items() if i not in before], "the saved workout")[0]
        assert made["sport"] == "fake" and made["type"] == "fake_day"
        assert [b["kind"] for b in made["blocks"]] == ["step", "drill", "step"]
        assert made["blocks"][1]["reps"] == 12 and made["blocks"][1]["note"] == "Squat"
        # the type editor: the other sport's type offers its own zones only, and nothing about sets
        card = p.page.locator('.wo-types .type-card[data-type="fake_day"]')
        assert labels(card.locator("select").first) == ["—", "Fake easy"] and card.locator(".main-kinds").count() == 0
        help_ = p.page.locator('[data-role="types-help"]')
        assert "run steps" not in help_.inner_text() and help_.get_attribute("data-multisport") is not None
        assert p.errors == [], p.errors
    finally:
        p.close()


@pytest.mark.parametrize("width", WIDTHS)
def test_running_pickers_leave_the_other_sport_out(browser, server, width):
    enable_fake(server)
    add_fake_workout(server)
    p = open_page(browser, server, "#/sets/new", ".segment-row, [data-field='kind'] select", width)
    try:
        options = [x for s in p.page.locator("select").all() for x in labels(s)]
        assert "Fake easy" not in options, options
        p.go("#/workouts/wo_vo2")
        p.page.wait_for_selector(".wo-builder .block")
        builder = p.page.locator(".wo-builder")
        assert builder.locator('[data-action="add-set"]').count() == 1 and builder.locator('[data-action="add-drill"]').count() == 0
        options = [x for s in builder.locator("select").all() for x in labels(s)]
        assert "Fake easy" not in options and "Fake day" not in options, options
        assert p.errors == [], p.errors
    finally:
        p.close()


# ----------------------------------------------------------------------------- the day editor
@pytest.mark.parametrize("width", WIDTHS)
def test_a_session_sized_by_a_duration(browser, server, width):
    enable_fake(server)
    wo = add_fake_workout(server)
    day = free_days(server, "2026-11-05", "2027-06-01")[0]
    p = open_page(browser, server, f"#/calendar?date={day}", ".fc-daygrid-day", width)
    try:
        editor = open_day(p, date=day)
        select = editor.locator("[data-field='workout'] select")
        assert select.locator("optgroup").count() == 2 and select.get_attribute("data-multisport") is not None
        assert editor.locator("[data-field='km']").count() == 1 and editor.locator("[data-field='duration']").count() == 0
        pick_workout(editor, "Circuit")
        assert editor.locator("[data-field='km']").count() == 0
        duration = editor.locator("[data-field='duration'] input")
        assert duration.input_value() == "1:00"                      # its Fill needs a size: the sport's starting one
        assert editor.locator('[data-action="add-set"]').count() == 0 and editor.locator('[data-action="add-drill"]').count() == 1
        assert not editor.locator("[data-field='halfway']").is_visible()
        duration.fill("1h15")
        duration.press("Tab")
        assert duration.input_value() == "1:15"
        wait_for(lambda: "1h15" in p.page.locator("dialog .preview-body").inner_text(), "the preview at 1h15")
        shot(p, f"day-editor-{width}")
        before = set(sessions_of(server))
        p.page.locator("dialog button[data-action='save']").click()
        made = wait_for(lambda: [e for i, e in sessions_of(server).items() if i not in before], "the session")[0]
        assert (made["sport"], made["workout"], made["duration"], made.get("km")) == ("fake", wo["id"], "1:15", None)
        chip = p.page.locator(f'.fc-event[data-entry="{made["id"]}"]')
        wait_for(lambda: chip.count() == 1, "the chip")
        assert chip.locator(".km").inner_text() == "1:15 h"
        assert chip.get_attribute("title").startswith("fake · Circuit · 1:15 h")    # its sport, the duration once, no km
        assert p.errors == [], p.errors
    finally:
        p.close()


@pytest.mark.parametrize("width", WIDTHS)
def test_changing_the_workout_changes_the_sessions_sport(browser, server, width):
    enable_fake(server)
    wo = add_fake_workout(server)
    day = free_days(server, "2026-11-05", "2027-06-01")[0]
    r = server.call("POST", "/api/calendar", {"id": "", "date": day, "sport": "run", "workout": "wo_vo2", "km": 12})
    assert r.status_code == 201, r.text
    sid = r.json()["id"]
    p = open_page(browser, server, f"#/calendar?date={day}", f'.fc-event[data-entry="{sid}"]', width)
    try:
        editor = open_day(p, id=sid)
        vo2 = next(w["name"] for w in workouts_of(server).values() if w["id"] == "wo_vo2")
        halfway = editor.locator("[data-field='halfway'] select")
        halfway.select_option(label="Yes")
        pick_workout(editor, "Circuit")
        assert not halfway.is_visible()
        # the way back and forth before saving: what was chosen for the run is still there, and the other sport hasn't got it
        pick_workout(editor, vo2)
        assert halfway.is_visible() and halfway.locator("option:checked").inner_text() == "Yes"
        pick_workout(editor, "Circuit")
        assert editor.locator("[data-field='duration'] input").input_value() == "1:00"
        p.page.locator("dialog button[data-action='save']").click()
        entry = wait_for(lambda: (lambda e: e if e["workout"] == wo["id"] else None)(sessions_of(server)[sid]), "the change")
        assert (entry["sport"], entry["duration"], entry.get("km"), entry["halfway"]) == ("fake", "1:00", None, None)
        # and back: the km field returns with the running sport's (once the page has read the change)
        wait_for(lambda: p.js("async id => (await import('/state.js')).entryById(id).sport", sid) == "fake", "the page's own copy")
        editor = open_day(p, id=sid)
        pick_workout(editor, vo2)
        assert editor.locator("[data-field='km'] input").input_value() == "10"
        assert editor.locator("[data-field='duration']").count() == 0
        p.page.locator("dialog button[data-action='save']").click()
        entry = wait_for(lambda: (lambda e: e if e["workout"] == "wo_vo2" else None)(sessions_of(server)[sid]), "the change back")
        assert (entry["sport"], entry["km"], entry.get("duration")) == ("run", 10, None)
        assert p.errors == [], p.errors
    finally:
        p.close()


@pytest.mark.parametrize("module", [fake_sport.FakeRide()])
def test_a_sport_sized_by_km_or_time(browser, server):
    """Both size fields; typing one clears the other, and a session saved with a duration opens and saves again."""
    enable_fake(server)
    add_fake_workout(server)
    day = free_days(server, "2026-11-05", "2027-06-01")[0]
    p = open_page(browser, server, f"#/calendar?date={day}", ".fc-daygrid-day", 960)
    try:
        editor = open_day(p, date=day)
        pick_workout(editor, "Circuit")
        km = editor.locator("[data-field='km'] input")
        duration = editor.locator("[data-field='duration'] input")
        assert km.count() == 1 and duration.count() == 1
        duration.fill("50")
        duration.press("Tab")
        assert (km.input_value(), duration.input_value()) == ("", "0:50")
        before = set(sessions_of(server))
        p.page.locator("dialog button[data-action='save']").click()
        made = wait_for(lambda: [e for i, e in sessions_of(server).items() if i not in before], "the session")[0]
        assert (made["duration"], made.get("km")) == ("0:50", None)
        wait_for(lambda: p.js("async id => !!(await import('/state.js')).entryById(id)", made["id"]), "the page's own copy")
        editor = open_day(p, id=made["id"])
        km = editor.locator("[data-field='km'] input")
        duration = editor.locator("[data-field='duration'] input")
        assert (km.input_value(), duration.input_value()) == ("", "0:50")
        km.fill("20")
        km.press("Tab")
        assert duration.input_value() == ""
        p.page.locator("dialog button[data-action='save']").click()
        entry = wait_for(lambda: (lambda e: e if e.get("km") else None)(sessions_of(server)[made["id"]]), "the km")
        assert (entry["km"], entry.get("duration")) == (20, None)
        assert p.errors == [], p.errors
    finally:
        p.close()


def test_a_plan_day_of_another_sport(browser, server):
    enable_fake(server)
    wo = add_fake_workout(server)
    r = server.call("POST", "/api/plans", {"id": "", "name": "Mixed", "sport": "run", "weeks": 2, "anchor": "start",
                                          "days": [{"week": 1, "weekday": "Tue", "workout": "wo_vo2", "km": 9}]})
    assert r.status_code == 201, r.text
    pid = r.json()["id"]
    p = open_page(browser, server, f"#/plans/{pid}", ".planGrid [role='gridcell']", 1920)
    try:
        p.page.locator('.planGrid [role="gridcell"][data-week="1"][data-weekday="Thu"]').dblclick()
        p.page.wait_for_selector("dialog .day-editor [data-field='workout'] select")
        editor = p.page.locator("dialog .day-editor")
        pick_workout(editor, "Circuit")
        editor.locator("[data-field='duration'] input").fill("45")
        editor.locator("[data-field='duration'] input").press("Tab")
        p.page.locator("dialog button[data-action='save']").click()
        wait_for(lambda: p.page.locator(".plan-head [data-role='unsaved']").count() == 1, "the draft")
        p.page.locator(".plan-head [data-action='save-plan']").click()
        day = wait_for(lambda: next((d for d in server.call("GET", f"/api/plans/{pid}").json()["days"] if d["weekday"] == "Thu"), None), "the saved day")
        assert (day["workout"], day["sport"], day["duration"], day.get("km")) == (wo["id"], "fake", "0:45", None)
        wait_for(lambda: "45 min" in p.page.locator('.planGrid [role="gridcell"][data-week="1"][data-weekday="Thu"]').inner_text(), "the duration in the grid")
        assert p.errors == [], p.errors
    finally:
        p.close()


# ----------------------------------------------------------------------------- a size that can't be read
@pytest.mark.parametrize("module", [fake_sport.FakeRide()])
def test_a_size_that_cant_be_read_is_never_dropped(browser, server):
    """Save stops with a message at the field: an unreadable, an emptied or an absurd size used to leave the old one (or
    none) in place without a word."""
    enable_fake(server)
    wo = add_fake_workout(server)
    days = free_days(server, "2026-11-05", "2027-06-01", 2)
    old = add_session(server, days[0], wo, duration="1:15")
    p = open_page(browser, server, f"#/calendar?date={days[0]}", f'.fc-event[data-entry="{old["id"]}"]', 960)
    try:
        editor = open_day(p, id=old["id"])
        save = p.page.locator("dialog button[data-action='save']")
        km, duration = editor.locator("[data-field='km'] input"), editor.locator("[data-field='duration'] input")
        issue = editor.locator("[data-field='duration'] .issue-local")
        for bad in ("1:7x", "0:00", "25:00"):                                    # 25:00 is a slip for 25 minutes
            duration.fill(bad)
            duration.press("Tab")                                                # the message is there before Save moves
            save.click()
            assert issue.inner_text() == "Type a duration as h:mm, e.g. 1:15 (24 hours at most).", bad
            assert duration.evaluate("e => e === document.activeElement")
        duration.fill("1:15")
        km.press_sequentially("1e")                                              # no number: the browser gives "" for it
        save.click()
        assert editor.locator("[data-field='km'] .issue-local").count() == 1
        assert p.page.locator("dialog .day-editor").count() == 1
        assert sessions_of(server)[old["id"]]["duration"] == "1:15"
        km.fill("")
        duration.fill("50")
        save.click()
        wait_for(lambda: sessions_of(server)[old["id"]]["duration"] == "0:50", "the readable one saved")
        # a run: its km emptied
        editor = open_day(p, date=days[1])
        editor.locator("[data-field='km'] input").fill("")
        before = len(sessions_of(server))
        save.click()
        assert editor.locator("[data-field='km'] .issue-local").count() == 1
        editor.locator("[data-action='save-as']").click()                        # it saves the session first: same stop
        assert p.page.locator("dialog[open]").count() == 1 and len(sessions_of(server)) == before
        assert p.errors == [], p.errors
    finally:
        p.close()


def test_a_block_added_right_after_a_typed_value_stays_on_the_list(browser, server):
    """The preview of the typed value (sent a moment later) used to replace the one with the new block: the block was
    saved but not on the list."""
    p = open_page(browser, server, "#/calendar", ".fc-daygrid-day", 960)
    try:
        editor = open_day(p, date=free_days(server, "2026-11-05", "2027-06-01")[0])
        rows = editor.locator(".day-block-list > .block")
        wait_for(lambda: rows.count() > 0, "the blocks")
        before = rows.count()
        p.js("""() => { const real = window.fetch;                                // an answer slower than the typed value's delay
            window.fetch = async (url, o) => {
              if (String(url).includes('/api/preview/')) await new Promise((done) => setTimeout(done, 600));
              return real(url, o);
            };
            const km = document.querySelector("dialog [data-field='km'] input");
            km.value = '14'; km.dispatchEvent(new Event('input', { bubbles: true }));
            document.querySelector("dialog [data-action='add-step']").click(); }""")
        wait_for(lambda: rows.count() == before + 1, "the new step")
        p.page.wait_for_timeout(1200)                                            # and nothing older comes after it
        assert rows.count() == before + 1
        assert p.errors == [], p.errors
    finally:
        p.close()


# ----------------------------------------------------------------------------- a sport without km
def test_a_lap_button_step_has_no_km_in_a_sport_without_km(browser, server):
    enable_fake(server)
    p = open_page(browser, server, "#/workouts", ".library-list .lib-item", 1920)
    try:
        choose(p, "fake")
        p.page.locator('button[data-action="new"]').click()
        p.page.locator('.wo-builder [data-action="add-step"]').click()
        builder = p.page.locator(".wo-builder")
        builder.locator('[data-field="name"] input').fill("Laps")
        step = builder.locator(".wo-block-list > .block").nth(1)
        step.locator('select[aria-label="Ends by"]').select_option(label="Lap button")
        step = builder.locator(".wo-block-list > .block").nth(1)
        assert step.locator(".step-edit input").count() == 1                    # the note alone
        assert "est." not in step.inner_text() and "Lap button" in step.locator(".summary").inner_text()
        steps = p.page.locator(".preview-body .steps li")
        wait_for(lambda: steps.count() == 2, "the preview")
        assert " km" not in p.page.locator(".preview-body").inner_text()
        before = set(workouts_of(server))
        builder.locator('button[data-action="save"]').click()
        made = wait_for(lambda: [w for i, w in workouts_of(server).items() if i not in before], "the workout")[0]
        assert made["blocks"][1]["ends"] == "Lap button" and made["blocks"][1].get("lap_km") is None
        p.go("#/calendar")
        p.page.wait_for_selector(".fc-daygrid-day")
        editor = open_day(p, date=free_days(server, "2026-11-05", "2027-06-01")[0])
        pick_workout(editor, "Laps")
        row = editor.locator(".day-block-list > .block").nth(1)
        wait_for(lambda: row.count() == 1 and "Lap button" in row.inner_text(), "the step")
        assert row.locator("input").count() == 1 and "est." not in row.inner_text()
        assert p.errors == [], p.errors
    finally:
        p.close()


def test_repeats_nest_as_deep_as_the_sport_lets_them(browser, server):
    """Two levels for the made-up sport: built in the builder, refused at the third, and shown nested in the day editor."""
    enable_fake(server)
    wo = add_workout(server, fake_sport.drill_workout())
    p = open_page(browser, server, f"#/workouts/{wo['id']}", ".wo-block-list .block", 1920)
    try:
        builder = p.page.locator(".wo-builder")
        after = builder.locator('select[aria-label="Add after"]')
        refusal = builder.locator('[data-role="nest-refusal"]')
        after.select_option(label=next(x for x in after.evaluate("e => [...e.options].map(o => o.label)") if "3.1" in x))
        builder.locator('[data-action="add-repeat"]').click()
        assert not refusal.is_visible() and builder.locator(".block.group .block.group").count() == 2
        after.select_option(label=next(x for x in after.evaluate("e => [...e.options].map(o => o.label)") if "3.3.1" in x))
        builder.locator('[data-action="add-repeat"]').click()
        assert refusal.inner_text() == "A repeat group can't go that deep in this sport: put it outside the group."
        p.go("#/calendar")
        p.page.locator("dialog[open] footer button").last.click()      # the group added is not saved: leaving asks
        p.page.wait_for_selector(".fc-daygrid-day")
        editor = open_day(p, date=free_days(server, "2026-11-05", "2027-06-01")[0])
        pick_workout(editor, wo["name"])
        wait_for(lambda: editor.locator(".block.group").count() == 2, "the groups")
        inner = editor.locator(".day-block-list > .block.group > .group-body > .block.group > .group-body > .block")
        assert inner.count() == 2                                                # the steps are in the inner repeat
        assert editor.locator(".day-block-list > .block").count() == 3
        assert p.errors == [], p.errors
    finally:
        p.close()


def test_the_running_words_stay_with_runs(browser, server):
    """Texts the items share: a changed day of another sport and its template don't speak of run steps."""
    enable_fake(server)
    add_fake_workout(server)
    p = open_page(browser, server, "#/calendar", ".fc-daygrid-day", 1920)
    try:
        editor = open_day(p, date=free_days(server, "2026-11-05", "2027-06-01")[0])
        pick_workout(editor, "Circuit")
        wait_for(lambda: editor.locator(".day-block-list > .block").count() == 2, "its blocks")
        editor.locator('[data-action="add-step"]').click()
        text = "Steps or the block order differ from the library workout, so the name says (edited)."
        wait_for(lambda: text in p.page.locator("dialog .preview-body").inner_text(), "the text of a changed day")
        p.page.locator("dialog button[data-action='cancel']").click()
        r = server.call("PUT", "/api/workout-template/fake", {"type": None, "name_pattern": "{extras} · {size}", "description": "",
                                                               "fill_min_km": None, "halfway": False, "blocks": [
                                                                   {"id": "b1", "kind": "step", "type": "Interval", "ends": "Fill"}]})
        assert r.status_code == 200, r.text
        p.go("#/workouts")
        p.page.wait_for_selector(".library-list .lib-item")
        choose(p, "fake")
        p.page.locator('[data-role="template-entry"]').click()
        p.page.locator('[data-action="reset-template"]').click()
        dialog = p.page.locator("dialog[open]")
        assert "Run step" not in dialog.inner_text() and "built-in one again" in dialog.inner_text()
        assert p.errors == [], p.errors
    finally:
        p.close()


# ----------------------------------------------------------------------------- the libraries' sport filter
class FakeSets(fake_sport.FakeSport):
    """The made-up sport with sets of its own."""

    def set_kinds(self):
        return ("Strides",)

    def units(self):
        return ("m",)


@pytest.mark.parametrize("module", [FakeSets()])
def test_a_new_item_follows_the_librarys_sport(browser, server):
    """"New workout", the template and "New set" are of the sport the library shows: changing it draws them again, asking
    first when they were edited; pressing the button again does too."""
    enable_fake(server)
    p = open_page(browser, server, "#/workouts", ".library-list .lib-item", 1920)
    try:
        builder = p.page.locator(".wo-builder")
        drill, run_step = builder.locator('[data-action="add-drill"]'), builder.get_by_text("+ Run step", exact=True)
        dialog = p.page.locator("dialog[open]")
        for hash_ in ("new", "template"):
            choose(p, "run")
            p.go(f"#/workouts/{hash_}")
            run_step.wait_for()
            choose(p, "fake")                                                    # not edited: at once
            drill.wait_for()
            choose(p, "")                                                        # no sport asked for: it stays
            assert drill.count() == 1
            choose(p, "fake")
            drill.click()                                                        # edited: asks, and Cancel keeps everything
            choose(p, "run")
            dialog.locator("button", has_text="Cancel").click()
            assert chosen(p) == "fake"                                           # the switch is back on the fake one
            assert builder.locator(".kind", has_text="drill").count() == 1
            choose(p, "run")
            dialog.locator("button.primary").click()
            run_step.wait_for()
        p.go("#/sets/new")
        p.page.wait_for_selector("[data-field='kind'] select")
        kinds = lambda: labels(p.page.locator("[data-field='kind'] select"))  # noqa: E731
        assert len(kinds()) > 1
        choose(p, "fake")
        wait_for(lambda: kinds() == ["Strides"], "a set of the other sport")
        assert p.errors == [], p.errors
    finally:
        p.close()


def test_the_filter_lets_go_of_a_sport_no_longer_in_use(browser, server):
    """Its workouts gone from the filter's list, the library showed none at all while the filter said "All sports"."""
    enable_fake(server)
    p = open_page(browser, server, "#/workouts", ".library-list .lib-item", 1920)
    try:
        items = p.page.locator(".library-list .lib-item")
        every = items.count()
        choose(p, "fake")
        assert items.count() == 0
        p.js("""async () => { const api = (await import('/api.js')); const x = await api.get('/api/profile');
            await api.put('/api/profile', { ...x, sports: ['run'] }); }""")
        wait_for(lambda: items.count() == every, "the whole library")
        assert p.page.locator('[data-role="sport-switch"]:visible').count() == 0 and p.page.locator("[data-multisport]").count() == 0
        p.page.locator('button[data-action="new"]').click()
        p.page.get_by_text("+ Run step", exact=True).wait_for()
        assert p.errors == [], p.errors
    finally:
        p.close()


# ----------------------------------------------------------------------------- sessions elsewhere
def test_a_time_sized_session_in_this_week_and_the_builders_preview(browser, server):
    enable_fake(server)
    wo = add_fake_workout(server)
    e = add_session(server, "2026-11-07", wo, duration="0:50")
    p = open_page(browser, server, "#/calendar", f'.tw-session[data-entry="{e["id"]}"]', 1920)
    try:
        text = p.page.locator(f'.tw-session[data-entry="{e["id"]}"]').inner_text()
        assert "Circuit" in text and text.count("50 min") == 1 and "km" not in text, text
        p.go(f"#/workouts/{wo['id']}")
        at = p.page.locator('input[aria-label="Preview at"]')
        wait_for(lambda: at.count() == 1 and at.input_value() == "0:50", "its next session's duration")
        assert p.errors == [], p.errors
    finally:
        p.close()


@pytest.mark.parametrize("module", [fake_sport.RoundSport()])
def test_a_session_without_a_size_has_a_clean_tooltip(browser, server):
    enable_fake(server)
    wo = add_workout(server, fake_sport.round_workout())
    day = free_days(server, "2026-11-05", "2027-06-01")[0]
    e = add_session(server, day, wo)
    p = open_page(browser, server, f"#/calendar?date={day}", f'.fc-event[data-entry="{e["id"]}"]', 1920)
    try:
        title = p.page.locator(f'.fc-event[data-entry="{e["id"]}"]').get_attribute("title")
        assert title.startswith("fake · Round") and "·  ·" not in title and "Round · ·" not in title, title
        editor = open_day(p, id=e["id"])
        duration = editor.locator("[data-field='duration'] input")
        wait_for(lambda: duration.get_attribute("placeholder") != "h:mm", "the estimate as placeholder")
        assert duration.input_value() == ""
        assert p.errors == [], p.errors
    finally:
        p.close()


def test_quick_add_with_a_duration(browser, server):
    """The duration typed fills the field; the one already in the form is sent, so it is said to be kept."""
    enable_fake(server)
    add_fake_workout(server)
    day = free_days(server, "2026-11-05", "2027-06-01")[0]
    p = open_page(browser, server, f"#/calendar?date={day}", ".fc-daygrid-day", 1920)
    try:
        sent = []
        p.page.on("request", lambda r: sent.append(r.post_data_json) if r.url.endswith("/api/preview/quick-add") else None)
        editor = open_day(p, date=day)
        line = editor.locator('[data-role="quick-add"]')
        line.fill("Circuit 1:20")
        parts = editor.locator('[data-role="quick-add-understood"]')
        wait_for(lambda: parts.count() == 1 and "Duration 1:20 h" in parts.inner_text(), "the duration understood")
        line.press("Enter")
        duration = editor.locator("[data-field='duration'] input")
        wait_for(lambda: duration.count() == 1 and duration.input_value() == "1:20", "the field filled")
        assert editor.locator("[data-field='km']").count() == 0
        assert all("duration" not in x for x in sent)                            # a run's form has none to send
        line.fill("Circuit")
        wait_for(lambda: parts.count() == 1 and "kept from the fields below" in parts.inner_text(), "the form's own duration")
        assert sent[-1]["duration"] == "1:20" and sent[-1]["km"] is None
        assert "1:20 h" in editor.locator('[data-role="quick-add-result"]').inner_text()
        assert p.errors == [], p.errors
    finally:
        p.close()


def test_a_sport_not_in_use_is_offered_nowhere_but_where_it_is(browser, server):
    """Workouts of a sport switched off: not in the pickers; quick add still reads their name, and the picker then shows
    that workout, not the list's first one."""
    enable_fake(server)
    wo = add_fake_workout(server)
    enable_fake(server, ["run"])
    days = free_days(server, "2026-11-05", "2027-06-01")
    p = open_page(browser, server, f"#/calendar?date={days[0]}", ".fc-daygrid-day", 1920)
    try:
        editor = open_day(p, date=days[0])
        select = editor.locator("[data-field='workout'] select")
        runs = [w["name"] for w in workouts_of(server).values() if w["sport"] == "run"]
        assert labels(select) == runs and wo["name"] not in runs
        line = editor.locator('[data-role="quick-add"]')
        line.fill("Circuit 1:20")
        wait_for(lambda: editor.locator('[data-role="quick-add-result"]').count() == 1, "the line read")
        line.press("Enter")
        wait_for(lambda: select.locator("option:checked").inner_text().strip() == "Circuit", "the workout in the picker")
        assert p.errors == [], p.errors
    finally:
        p.close()


def test_the_sports_not_read_at_the_start_is_a_load_error(browser, server):
    """Without the vocabulary no form can be drawn right (a day editor without km): the page says it didn't load."""
    p = open_page(browser, server, "#/calendar", ".fc-daygrid-day", 960)
    try:
        p.ctx.route("**/api/sports", lambda r: r.fulfill(status=500, body='{"error": "no sports", "kind": "error"}', content_type="application/json"))
        p.page.goto("about:blank")
        p.page.goto(server.base + "/#/calendar")
        p.page.wait_for_selector("#view .field-issue")
        assert p.page.locator(".fc-daygrid-day").count() == 0
    finally:
        p.close()


# ----------------------------------------------------------------------------- one sport: as before
@pytest.mark.parametrize("width", WIDTHS)
def test_one_sport_offers_exactly_what_it_did(browser, server, width):
    """docs/sports/README.md#rules-for-every-sport: with one sport in use (the fake one installed, not enabled) the
    filters, the pickers and the texts are those of the running app, and nothing on any screen is marked
    data-multisport. The same marks are there with two (checked first: a mark nobody sets would prove nothing)."""
    ws = server.call("GET", "/api/workspace").json()["workspace"]
    workouts, sets = [w["name"] for w in ws["workouts"]], [x["name"] for x in ws["sets"]]
    day = free_days(server, "2026-11-05", "2027-06-01")[0]
    marked = "[data-multisport]"

    def look(p, seen):
        """Every main view, the builders, the day editor and find and replace; ``seen(name)`` after each."""
        for view, ready in (("workouts/new", ".wo-builder .add-row button"), ("workouts/template", "[data-role='template-help']"),
                            ("sets/new", "[data-field='kind'] select"), ("plans", ".library-list"), ("profile", "#profile-form h3"),
                            ("sync", "#view h1, #view h2"), ("settings", "#settings-form h2"), ("calendar", ".fc-daygrid-day")):
            p.go(f"#/{view}")
            p.page.wait_for_selector(ready)
            p.page.wait_for_load_state("networkidle")
            seen(view)
        open_day(p, date=day)
        seen("day")
        p.page.locator("dialog button[data-action='cancel']").click()
        p.js("async () => { (await import('/views/find-replace.js')).openFindReplaceDialog({}); }")
        p.page.wait_for_selector("dialog .find-replace")
        seen("find")

    enable_fake(server)
    p = open_page(browser, server, "#/calendar", ".fc-daygrid-day", width)
    try:
        marks = {}
        look(p, lambda name: marks.update({name: p.page.locator(marked).count()}))
        assert {k for k, n in marks.items() if n} == {"workouts/new", "workouts/template", "plans", "profile", "settings",
                                                      "calendar", "day", "find"}, marks
    finally:
        p.close()

    enable_fake(server, ["run"])
    p = open_page(browser, server, "#/calendar", ".fc-daygrid-day", width)
    try:
        def seen(name):
            assert p.page.locator(marked).count() == 0, name
            page = p.page
            if name == "workouts/new":
                assert page.locator('[data-role="sport-switch"]:visible, select[aria-label="Sport"]').count() == 0
                assert page.locator(".wo-builder .add-row button").all_inner_texts() == ["+ Run step", "+ Add set", "+ Repeat group"]
                assert page.locator('[data-role="types-help"]').inner_text() == (
                    "A type sets the colour and the default zone of its workouts' run steps, and whether its sessions are quality sessions.")
                assert page.locator(".wo-builder [data-field='name_pattern'], .wo-builder [data-field='fill_min_km']").count() == 2
                assert "Halfway split on by default" in page.locator(".wo-builder").inner_text()
            elif name == "sets/new":
                assert page.locator('[data-role="sport-switch"]:visible, select[aria-label="Sport"]').count() == 0
            elif name == "day":
                editor = page.locator("dialog .day-editor")
                assert labels(editor.locator("[data-field='workout'] select")) == workouts
                assert editor.locator("optgroup").count() == 0
                assert editor.locator("[data-field='km']").count() == 1 and editor.locator("[data-field='duration']").count() == 0
                assert editor.locator("[data-field='strength']").is_visible() and editor.locator("[data-field='halfway']").is_visible()
                assert editor.locator(".add-row button").all_inner_texts() == ["+ Add set", "+ Run step"]
            elif name == "find":
                box = page.locator("dialog .find-replace")
                by_name = lambda xs: sorted(xs, key=str.lower)  # noqa: E731
                for field, names in (("find.workout", workouts), ("change.workout", workouts), ("find.set", sets), ("change.set", sets)):
                    assert by_name(labels(box.locator(f"[data-field='{field}'] select"))[1:]) == by_name(names), field
                assert labels(box.locator("[data-field='change.unit'] select"))[1:] == ["m", "km", "mi", "min", "s"]
                for field in ("find.reps", "change.sets", "change.recovery_pct", "change.halfway", "change.strength", "change.slot"):
                    assert box.locator(f"[data-field='{field}']").is_visible(), field
        look(p, seen)
        assert p.errors == [], p.errors
    finally:
        p.close()
