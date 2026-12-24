"""WP17 M5, the fixes of the review of the cycling screens: one test per finding (the numbers are the review's), in a
real browser against the fake Garmin, with the server and the made-up athlete of tests/test_web_e2e_bike.py."""
import datetime as dt
import re

import pytest

pytest.importorskip("playwright.sync_api", reason="Playwright is not installed (test-only)")
pytest.importorskip("uvicorn", reason="uvicorn is not installed")

from playwright.sync_api import expect  # noqa: E402

from test_web_e2e_bike import (BIKE_TAB, FROM_TEST, FTP, LTHR, SAVE, TODAY, box, by_id, commit, cycling,  # noqa: E402,F401
                               import_example, ok, open_page, profile, put_profile, run_paces, server, session,
                               wait_saved, zone)


def dialog(p):
    return p.page.locator("dialog[open]").last


def pick(p, label):
    dialog(p).locator('[data-field="workout"] select').select_option(label=label)
    p.page.wait_for_timeout(500)


def field(p, name):
    return dialog(p).locator(f'[data-field="{name}"] input')


def calendar(server):
    return ok(server.call("GET", "/api/calendar"))


def open_session(p, sid):
    p.page.locator(f'.fc-event[data-entry="{sid}"]').click()
    p.page.wait_for_selector("dialog[open] [data-field='duration'] input")
    p.page.wait_for_timeout(400)


def plan(server, days, sport="bike", weeks=2):
    return ok(server.call("POST", "/api/plans", {"id": "", "name": "A plan", "sport": sport, "weeks": weeks,
                                                  "anchor": "start", "week_labels": [], "days": days}))["id"]


def answer(p, yes):
    """The open yes / no question."""
    dialog(p).locator("footer button").last.click() if yes else dialog(p).locator("footer button").first.click()
    p.page.wait_for_timeout(500)


# ----------------------------------------------------------------------------- 1. a size is never carried to another sport
def test_1_each_sport_keeps_its_own_size_in_the_day_editor(browser, server):
    cycling(server)
    run_paces(server)
    import_example(server, "starter.alex.json")
    sid = session(server, "2026-11-05", "wo_bike_sst", duration="1:15")
    p = open_page(browser, server, "#/calendar?date=2026-11-04", f'.fc-event[data-entry="{sid}"]', 1920)
    try:
        open_session(p, sid)
        pick(p, "Easy run")
        expect(field(p, "km")).to_have_value("10")                      # the run's own default, not the ride's time
        commit(field(p, "km"), "12")
        pick(p, "SST")
        expect(field(p, "duration")).to_have_value("1:15")              # the ride's size is back
        expect(field(p, "km")).to_have_value("")
        pick(p, "Easy run")
        expect(field(p, "km")).to_have_value("12")
        pick(p, "SST")
        dialog(p).locator(SAVE).click()
        wait_saved(p, lambda: dialog(p).count() == 0)
        (s,) = calendar(server)
        assert (s["sport"], s["duration"], s.get("km")) == ("bike", "1:15", None)

        # a ride in km is not a run of as many km
        p.page.locator('.fc-daygrid-day[data-date="2026-11-06"] .fc-daygrid-day-top').click()
        pick(p, "Long ride")
        commit(field(p, "km"), "80")
        pick(p, "Easy run")
        expect(field(p, "km")).to_have_value("10")
        dialog(p).locator(SAVE).click()
        wait_saved(p, lambda: len(calendar(server)) == 2)
        assert next(x for x in calendar(server) if x["date"] == "2026-11-06")["km"] == 10
        assert p.errors == []
    finally:
        p.close()


def test_1_the_plan_builders_day_keeps_each_sport_s_size_too(browser, server):
    cycling(server)
    run_paces(server)
    import_example(server, "starter.alex.json")
    pid = plan(server, [{"id": "pd_a1", "week": 1, "weekday": "Tue", "workout": "wo_bike_sst", "duration": "1:15"}])
    p = open_page(browser, server, f"#/plans/{pid}", ".planGrid [role=gridcell]", 1920)
    try:
        p.page.locator(".planGrid [role=gridcell]", has_text="SST").dblclick()
        p.page.wait_for_selector("dialog[open] [data-field='workout'] select")
        p.page.wait_for_timeout(400)
        pick(p, "Easy run")
        expect(field(p, "duration")).to_have_count(0)                # a run has its distance only
        expect(field(p, "km")).to_have_value("10")
        commit(field(p, "km"), "12")
        pick(p, "SST")
        expect(field(p, "duration")).to_have_value("1:15")
        expect(field(p, "km")).to_have_value("")
        assert p.errors == []
    finally:
        p.close()


# ----------------------------------------------------------------------------- 2. a zone being typed
@pytest.mark.parametrize("sport,zone_key,saves", [("bike", "bike_tempo", "bike.ftp"), ("run", None, "hr.max")])
def test_2_a_zone_being_typed_survives_another_save_and_leaving_its_tab_asks(browser, server, sport, zone_key, saves):
    cycling(server, rides=False)
    run_paces(server)
    key = zone_key or ok(server.call("POST", "/api/zones", {"key": "", "name": "Steady", "sport": "run", "pace": {      # a running zone
        "centre": {"pct_of": "lt", "pct": 101}, "faster": {"pct": 1}, "slower": {"pct": 1}}}))["zone"]["key"]
    p = open_page(browser, server, f"#/profile?tab={sport}", "#zones tbody tr", 1920)
    try:
        p.page.locator(f'#zones tr[data-zone="{key}"] [data-action="edit-zone"]').click()
        name = p.page.locator('#zone-editor [data-field="name"] input')
        expect(name).to_be_visible()
        name.fill("Mine")
        p.page.wait_for_timeout(300)
        if saves == "bike.ftp":
            commit(box(p, "bike.ftp"), "260")
            wait_saved(p, lambda: profile(server)["bike"]["ftp"] == 260)
        else:                                                           # a save from elsewhere on the page or the app
            put_profile(server, hr={"max": 190, "rest": None, "lthr": LTHR})
            p.page.evaluate("async () => (await import('/state.js')).loadWorkspace()")
        p.page.wait_for_timeout(1200)
        expect(name).to_have_value("Mine")
        # another tab: asked first
        p.page.locator('.tabs a[data-tab="general"]').click()
        expect(dialog(p)).to_contain_text("zone")
        answer(p, False)
        expect(name).to_be_visible()
        expect(name).to_have_value("Mine")
        p.page.locator('.tabs a[data-tab="general"]').click()
        answer(p, True)
        expect(p.page.locator("#zone-editor")).to_be_hidden()
        assert "tab=general" in p.page.url
        assert p.errors == []
    finally:
        p.close()


def test_2_a_definition_added_by_a_button_survives_a_save_elsewhere(browser, server):
    """No box is typed in: the button's own redraw says the editor has a change."""
    cycling(server, rides=False)
    p = open_page(browser, server, "#/profile?tab=bike", "#zones tbody tr", 1920)
    try:
        p.page.locator('#zones tr[data-zone="bike_tempo"] [data-action="edit-zone"]').click()
        editor = p.page.locator("#zone-editor")
        editor.locator('[data-action="remove-hr"]').click()
        expect(editor.locator('[data-action="add-hr"]')).to_be_visible()
        put_profile(server, hr={"max": 190, "rest": None, "lthr": LTHR})
        p.page.evaluate("async () => (await import('/state.js')).loadWorkspace()")
        p.page.wait_for_timeout(1200)
        expect(editor.locator('[data-action="add-hr"]')).to_be_visible()
        assert zone(server, "bike_tempo")["hr"]                          # nothing saved yet
        assert p.errors == []
    finally:
        p.close()


# ----------------------------------------------------------------------------- 3. send-as after an undo
def test_3_send_zones_as_follows_an_undo(browser, server):
    cycling(server, rides=False)
    p = open_page(browser, server, "#/profile?tab=bike", '[data-role="send-as"] input', 1920)
    try:
        power, hr = p.page.locator('[data-role="send-as"] input').nth(0), p.page.locator('[data-role="send-as"] input').nth(1)
        p.page.locator('[data-role="send-as"] .seg label').nth(1).click()
        wait_saved(p, lambda: (profile(server).get("bike") or {}).get("zone_mode") == "hr")
        expect(hr).to_be_focused()
        p.page.keyboard.press("Control+z")
        wait_saved(p, lambda: not (profile(server).get("bike") or {}).get("zone_mode"))
        expect(power).to_be_checked()
        p.page.locator('[data-role="send-as"] .seg label').nth(1).click()        # and clicking it works again
        wait_saved(p, lambda: (profile(server).get("bike") or {}).get("zone_mode") == "hr")
        assert p.errors == []
    finally:
        p.close()


# ----------------------------------------------------------------------------- 4. FTP from a test
def test_4_a_tested_ftp_is_saved_at_once_and_one_undo_takes_it_back(browser, server):
    cycling(server, rides=False)
    p = open_page(browser, server, "#/profile?tab=bike", FROM_TEST, 1920)
    try:
        p.page.locator(FROM_TEST).click()
        date = dialog(p).locator('input[type="date"]')
        assert date.get_attribute("max") == TODAY
        dialog(p).locator('input[type="number"]').fill("280")
        date.fill("2026-11-05")                                          # tomorrow: refused, with why
        dialog(p).locator('[data-action="use-test"]').click()
        expect(dialog(p)).to_contain_text("can't be after today")
        expect(date).to_have_attribute("aria-invalid", "true")
        assert profile(server)["bike"]["ftp"] == FTP
        date.fill("2026-11-02")
        dialog(p).locator('[data-action="use-test"]').click()
        wait_saved(p, lambda: profile(server)["bike"]["ftp"] == 266)
        assert profile(server)["sources"]["bike.ftp"] == {"method": "test_20min", "date": "2026-11-02"}
        expect(box(p, "bike.ftp")).to_have_value("266")
        expect(p.page.locator('[data-role="ftp-source"]')).to_contain_text("20-minute test")
        expect(p.page.locator('[data-action="save-test"]')).to_have_count(0)
        p.page.locator("h1").first.click()
        p.page.keyboard.press("Control+z")
        wait_saved(p, lambda: profile(server)["bike"]["ftp"] == FTP)
        assert not (profile(server).get("sources") or {}).get("bike.ftp")
        expect(box(p, "bike.ftp")).to_have_value(str(FTP))
        assert p.errors == []
    finally:
        p.close()


def test_4_a_dated_ftp_can_come_from_a_test_too(browser, server):
    cycling(server, rides=False)
    p = open_page(browser, server, "#/profile?tab=bike", '[data-action="add-change"]', 1920)
    try:
        p.page.locator('[data-action="add-change"]').click()
        dialog(p).locator('input[type="date"]').fill("2026-12-01")
        dialog(p).locator(FROM_TEST).click()
        dialog(p).locator('input[type="number"]').fill("280")
        dialog(p).locator('[data-action="use-test"]').click()
        expect(field(p, "history.bike.ftp")).to_have_value("266")
        assert not profile(server).get("history")                          # that dialog has its own Save
        dialog(p).locator('[data-action="save-change"]').click()
        wait_saved(p, lambda: profile(server).get("history"))
        (change,) = profile(server)["history"]
        assert change["bike"]["ftp"] == 266 and change["sources"]["bike.ftp"]["method"] == "test_20min"
        assert p.errors == []
    finally:
        p.close()


# ----------------------------------------------------------------------------- 5. leaving a draft
@pytest.mark.parametrize("hash_,question", [("#/workouts/wo_bike_sst", "this workout"), ("#/sets/set_bike_sst", "this set")])
def test_5_leaving_a_dirty_draft_for_another_page_asks(browser, server, hash_, question):
    cycling(server)
    p = open_page(browser, server, hash_, '[data-field="name"] input', 1920)
    try:
        name = p.page.locator('[data-field="name"] input').first
        name.fill("A DRAFT")
        p.page.wait_for_timeout(300)
        p.page.locator("nav a", has_text="Calendar").first.click()
        expect(dialog(p)).to_contain_text(question)
        answer(p, False)                                                 # stay: the draft is kept
        assert hash_ in p.page.url
        expect(name).to_have_value("A DRAFT")
        p.page.locator("nav a", has_text="Calendar").first.click()
        answer(p, True)
        p.page.wait_for_selector(".fc-daygrid-day")
        assert dialog(p).count() == 0
        p.go(hash_)
        expect(p.page.locator('[data-field="name"] input').first).not_to_have_value("A DRAFT")
        assert p.errors == []
    finally:
        p.close()


# ----------------------------------------------------------------------------- 6. a ride sized by its steps
def test_6_a_ride_whose_steps_give_its_time_counts_everywhere(browser, server):
    cycling(server)
    past = session(server, "2026-11-01", "wo_bike_30_30")
    later = session(server, "2026-11-07", "wo_bike_30_30")
    pid = plan(server, [{"id": "pd_a1", "week": 1, "weekday": "Tue", "workout": "wo_bike_30_30"},
                        {"id": "pd_a2", "week": 1, "weekday": "Sat", "workout": "wo_bike_long", "km": 80},
                        {"id": "pd_a3", "week": 2, "weekday": "Tue", "workout": "wo_bike_sst", "duration": "1:15"}])
    p = open_page(browser, server, "#/calendar?date=2026-11-04", f'.fc-event[data-entry="{past}"]', 1920)
    try:
        for sid in (past, later):
            chip = p.page.locator(f'.fc-event[data-entry="{sid}"]')
            expect(chip).to_contain_text("59 min")
            assert "0 km" not in chip.inner_text() and "0 km" not in (chip.get_attribute("title") or "")
        this_week = p.page.locator('[data-role="this-week"]')
        assert "0 km" not in this_week.inner_text()
        p.page.locator(f'.fc-event[data-entry="{past}"]').click()
        p.page.wait_for_selector("dialog[open] dl.details")
        details = dialog(p).locator("dl.details")
        expect(details).to_contain_text("Duration")
        expect(details).to_contain_text("59 min")
        assert "0 km" not in details.inner_text()
        p.page.keyboard.press("Escape")
        p.go(f"#/plans/{pid}")
        p.page.wait_for_selector(".planGrid [role=gridcell]")
        totals = p.page.locator(".planGrid .wk-sport-line")
        expect(totals.first).to_contain_text("3:50 h")                     # 59 min and 80 km, both as time
        assert "km" not in totals.first.inner_text() and "0 min" not in totals.first.inner_text()
        # a day moved and not saved yet keeps its time; a size typed gives one too
        chip = p.page.locator(".planGrid [role=gridcell]", has_text="Long ride")
        chip.click()
        p.page.keyboard.press("Alt+ArrowRight")
        p.page.wait_for_timeout(500)
        assert "km" not in totals.first.inner_text()
        p.page.locator(".planGrid [role=gridcell]", has_text="Long ride").dblclick()
        p.page.wait_for_selector("dialog[open] [data-field='km'] input")
        p.page.wait_for_timeout(400)
        commit(field(p, "km"), "40")
        p.page.wait_for_timeout(700)
        dialog(p).locator(SAVE).click()
        p.page.wait_for_timeout(700)
        assert "km" not in totals.first.inner_text()
        expect(totals.first).to_contain_text("2:25 h")                    # 59 min and 40 km at 28 km/h
        assert p.errors == []
    finally:
        p.close()


# ----------------------------------------------------------------------------- 7. the day's rows follow the typed size
@pytest.mark.parametrize("workout,size,typed", [("Endurance", "duration", "2:00"), ("Endurance", "km", "40"),
                                                 ("Long run", "km", "22")])
def test_7_the_days_rows_follow_the_size_typed(browser, server, workout, size, typed):
    cycling(server)
    run_paces(server)
    import_example(server, "starter.alex.json")
    p = open_page(browser, server, "#/calendar?date=2026-11-04", ".fc-daygrid-day", 1920)
    try:
        p.page.locator('.fc-daygrid-day[data-date="2026-11-05"] .fc-daygrid-day-top').click()
        pick(p, workout)
        rows = dialog(p).locator(".day-block-list .block > .blockline")
        fill = rows.filter(has_text="Fill").first
        expect(fill).to_be_visible()
        p.page.wait_for_timeout(600)
        before = fill.inner_text()
        box_ = field(p, size)
        box_.fill(typed)
        p.page.wait_for_timeout(1500)
        assert fill.inner_text() != before, before
        expect(box_).to_be_focused()                                    # nothing was rebuilt around it
        preview = dialog(p).locator(".preview").first.inner_text()
        amount = re.search(r"Fill: ([\d:.]+ (?:km|min|h))", fill.inner_text()).group(1)
        assert amount in preview, (amount, preview)
        assert p.errors == []
    finally:
        p.close()


# ----------------------------------------------------------------------------- 8. "+ Add set" with no set
def new_ride(p):
    p.page.locator('[data-field="name"] input').first.wait_for()
    ask = p.page.locator('dialog[open] button[data-sport="bike"]')
    if ask.count():
        ask.click()
    p.page.wait_for_timeout(500)


def bike_library(browser, server, width=1920):
    """A new cycling workout on the screen, the athlete having no ride yet and so no set of cycling."""
    cycling(server, rides=False, sports=("bike",))
    return open_page(browser, server, "#/workouts/new", '[data-action="add-set"]', width)


def test_8_add_set_with_no_set_says_how_to_get_one_and_keeps_the_workout(browser, server):
    p = bike_library(browser, server)
    try:
        new_ride(p)
        p.page.locator('[data-field="name"] input').first.fill("My intervals")
        p.page.locator('[data-action="add-set"]').first.click()
        note = p.page.locator('[data-role="no-set"]')
        expect(note).to_be_visible()
        expect(note.locator('[data-action="make-set"]')).to_be_visible()
        expect(note.locator('[data-action="add-examples"]')).to_be_visible()
        note.locator('[data-action="make-set"]').click()
        p.page.wait_for_selector('[data-field="kind"] select')
        assert "#/sets/new" in p.page.url and dialog(p).count() == 0
        p.page.locator('[data-field="name"] input').first.fill("My first set")
        p.page.locator(SAVE).click()
        wait_saved(p, lambda: ok(server.call("GET", "/api/sets")))
        p.page.locator('[data-role="kept-workout"] a').click()
        expect(p.page.locator('[data-field="name"] input').first).to_have_value("My intervals")
        p.page.locator('[data-action="add-set"]').first.click()
        expect(p.page.locator(".wo-builder .block > .blockline", has_text="My first set")).to_be_visible()
        assert p.errors == []
    finally:
        p.close()


def test_8_the_example_rides_can_be_added_from_there(browser, server):
    p = bike_library(browser, server, 960)
    try:
        new_ride(p)
        p.page.locator('[data-field="name"] input').first.fill("My intervals")
        p.page.locator('[data-action="add-set"]').first.click()
        p.page.locator('[data-role="no-set"] [data-action="add-examples"]').click()
        dialog(p).locator('[data-action="import"]').click()
        wait_saved(p, lambda: ok(server.call("GET", "/api/sets")))
        p.page.wait_for_timeout(1500)
        expect(p.page.locator('[data-field="name"] input').first).to_have_value("My intervals")
        expect(p.page.locator('[data-role="no-set"]')).to_be_hidden()
        p.page.locator('[data-action="add-set"]').first.click()
        expect(p.page.locator(".wo-builder .block > .blockline", has_text="Sweet spot blocks")).to_be_visible()
        assert p.errors == []
    finally:
        p.close()


def test_8_the_day_editor_says_it_too_without_losing_the_day(browser, server):
    """There the set can't be made on the way (the day would be lost): the examples can be added, or a set made later."""
    cycling(server, rides=False, sports=("bike",))
    ok(server.call("POST", "/api/workouts", {"id": "", "name": "Plain ride", "sport": "bike", "type": "bike_endurance",
                                             "blocks": [{"id": "b1", "kind": "step", "type": "Ride", "ends": "Fill", "share": 1}]}))
    p = open_page(browser, server, "#/calendar?date=2026-11-04", ".fc-daygrid-day", 1920)
    try:
        p.page.locator('.fc-daygrid-day[data-date="2026-11-05"] .fc-daygrid-day-top').click()
        pick(p, "Plain ride")
        dialog(p).locator('[data-action="add-set"]').first.click()
        note = dialog(p).locator('[data-role="no-set"]')
        expect(note.locator('[data-action="add-examples"]')).to_be_visible()
        expect(note.locator('[data-action="make-set"]')).to_have_count(0)
        note.locator('[data-action="add-examples"]').click()
        p.page.locator('dialog[open] [data-action="import"]').click()
        expect(p.page.locator("dialog[open]")).to_have_count(1)          # back on the day, as it was
        expect(dialog(p).locator('[data-field="workout"] select option:checked')).to_have_text("Plain ride")
        expect(dialog(p).locator('[data-role="no-set"]')).to_have_count(0)
        assert "#/calendar" in p.page.url and p.errors == []
    finally:
        p.close()


def test_fill_minimum_shows_only_where_it_counts(browser, server):
    """A ride is sized by time first: "Fill minimum (km)" appears with a preview in km; a run always has it."""
    cycling(server)
    run_paces(server)
    import_example(server, "starter.alex.json")
    p = open_page(browser, server, "#/workouts/wo_bike_sst", '[data-field="name"] input', 1920)
    try:
        fill = p.page.locator('[data-field="fill_min_km"]')
        expect(fill).to_be_hidden()
        commit(p.page.locator('input[aria-label="Preview at"]').last, 40)     # the preview's second box: km
        expect(fill).to_be_visible()
        p.go("#/workouts/wo_long_run")
        expect(p.page.locator('[data-field="fill_min_km"]')).to_be_visible()
        assert p.errors == []
    finally:
        p.close()


# ----------------------------------------------------------------------------- 9. a run-only athlete's lists
def test_9_a_run_only_librarys_rows_are_as_they_were(browser, server):
    run_paces(server)
    import_example(server, "starter.alex.json")
    for hash_ in ("#/sets", "#/workouts"):
        p = open_page(browser, server, hash_, ".library-list li", 960)
        try:
            styles = p.page.locator(".library-list li").first.evaluate(
                "li => [getComputedStyle(li).flexWrap, getComputedStyle(li.querySelector('.item-name')).minWidth]")
            assert styles == ["nowrap", "0px"]
        finally:
            p.close()


def test_9_a_run_only_day_dialog_has_no_empty_lines(browser, server):
    """The estimate lines of rides and the "+ Add set" note take no room until they say something."""
    run_paces(server)
    import_example(server, "starter.alex.json")
    p = open_page(browser, server, "#/calendar?date=2026-11-04", ".fc-daygrid-day", 960)
    try:
        p.page.locator('.fc-daygrid-day[data-date="2026-11-05"] .fc-daygrid-day-top').click()
        pick(p, "Easy run")
        empty = p.page.evaluate("""() => [...document.querySelectorAll('dialog[open] [data-field] p, dialog[open] fieldset > div:not([class])')]
            .filter((e) => !e.textContent && !e.children.length && e.getClientRects().length).map((e) => e.outerHTML)""")
        assert empty == [] and p.errors == []
        expect(dialog(p).locator('[data-role="about-km"]')).to_be_hidden()
    finally:
        p.close()


# ----------------------------------------------------------------------------- 10. time first
def test_10_a_ride_sized_by_time_shows_its_fill_and_rows_in_time(browser, server):
    cycling(server)
    p = open_page(browser, server, "#/calendar?date=2026-11-04", ".fc-daygrid-day", 1920)
    try:
        p.page.locator('.fc-daygrid-day[data-date="2026-11-05"] .fc-daygrid-day-top').click()
        pick(p, "SST")
        commit(field(p, "duration"), "1:30")
        p.page.wait_for_timeout(1200)
        preview = dialog(p).locator(".preview").first
        expect(preview).to_contain_text(re.compile(r"fills: \d+ min"))
        fill = dialog(p).locator(".day-block-list .blockline", has_text="Fill").first
        expect(fill).to_contain_text(re.compile(r"Fill: \d+ min"))
        for text in dialog(p).locator(".day-block-list .blockline span.km").all_inner_texts():
            assert not text or "km" not in text, text
        step = preview.locator(".steps .step-meta, .steps li span").first
        assert re.search(r"min.*km", preview.inner_text()), preview.inner_text()
        assert step is not None
        commit(field(p, "km"), "40")                                     # sized by distance: distance first
        p.page.wait_for_timeout(1200)
        expect(preview).to_contain_text(re.compile(r"fills: [\d.]+ km"))
        assert p.errors == []
    finally:
        p.close()


def test_10_a_cycling_sets_preview_is_in_time(browser, server):
    cycling(server)
    p = open_page(browser, server, "#/sets/set_bike_sst", '[data-field="name"] input', 1920)
    try:
        preview = p.page.locator(".preview").first
        expect(preview).to_contain_text("~45 min")
        assert p.errors == []
    finally:
        p.close()


# ----------------------------------------------------------------------------- 11, 12. find and replace, quick add
def two_thresholds(server):
    cycling(server)
    run_paces(server)
    import_example(server, "starter.alex.json")


def test_11_12_find_and_replace_names_the_sports_and_the_size_column(browser, server):
    two_thresholds(server)
    session(server, "2026-11-05", "wo_bike_sst", duration="1:15")
    p = open_page(browser, server, "#/calendar?date=2026-11-04", '[data-action="find-replace"]', 1920)
    try:
        p.page.locator('[data-action="find-replace"]').click()
        for name in ("find.workout", "change.workout", "find.set", "change.set"):
            select = dialog(p).locator(f'[data-field="{name}"] select')
            groups = select.locator("optgroup").evaluate_all("els => els.map(e => e.label)")
            assert groups == ["Run", "Bike"], (name, groups)
        dialog(p).locator('[data-field="find.workout"] select').select_option(label="SST")
        commit(field(p, "change.duration"), "1:30")
        heads = dialog(p).locator('[data-role="rows"] thead th')
        expect(heads.filter(has_text="Size now")).to_have_count(1)
        assert p.errors == []
    finally:
        p.close()


def test_12_quick_add_tells_the_two_thresholds_apart(browser, server):
    two_thresholds(server)
    p = open_page(browser, server, "#/calendar?date=2026-11-04", ".fc-daygrid-day", 1920)
    try:
        p.page.locator('.fc-daygrid-day[data-date="2026-11-05"] .fc-daygrid-day-top').click()
        quick = dialog(p).locator('[data-role="quick-add"]')
        quick.fill("Threshold")
        quick.press("Enter")
        status = dialog(p).locator('[data-role="quick-add-status"]')
        expect(status).to_contain_text("Threshold (Run), Threshold (Bike)")
        quick.fill("Threshold 1h30")                                       # a duration can only be the ride's
        quick.press("Enter")
        expect(field(p, "duration")).to_have_value("1:30")
        expect(dialog(p).locator('[data-field="workout"] select option:checked')).to_have_text("Threshold")
        dialog(p).locator(SAVE).click()
        wait_saved(p, lambda: calendar(server))
        (s,) = calendar(server)
        assert (s["sport"], s["duration"], s.get("km")) == ("bike", "1:30", None)
        assert p.errors == []
    finally:
        p.close()


# ----------------------------------------------------------------------------- 13. the pattern note
def test_13_the_pattern_note_shows_only_when_it_is_true(browser, server):
    cycling(server)
    session(server, "2026-11-10", "wo_bike_sst", duration="1:15")
    p = open_page(browser, server, "#/sets/set_bike_sst", '[data-field="name"] input', 1920)
    try:
        note = "never changes the workouts"
        p.page.locator('[data-action="add-cadence"]').first.click()
        p.page.locator('input[data-cadence="low"]').fill("85")
        p.page.locator('input[data-cadence="high"]').fill("95")
        p.page.locator('input[data-cadence="high"]').press("Tab")
        p.page.locator(SAVE).click()
        expect(dialog(p)).to_contain_text("changes 1 future days")
        assert note not in dialog(p).inner_text()
        answer(p, False)
        p.page.locator('[data-action="discard"]').click()
        p.page.wait_for_timeout(800)
        commit(p.page.locator('[data-field="segments.0.reps"] input'), 3)      # only the next use of the set
        p.page.locator(SAVE).click()
        expect(dialog(p)).to_contain_text(note)
        assert p.errors == []
    finally:
        p.close()


# ----------------------------------------------------------------------------- 14, 15. new sets
def test_14_the_first_set_of_a_new_ride_is_its_main_set_and_gives_its_type(browser, server):
    cycling(server)
    p = open_page(browser, server, "#/workouts/new", '[data-action="add-set"]', 1920)
    try:
        new_ride(p)
        p.page.locator(".sport-switch label", has_text="Bike").first.click()      # beside running, the library's switch picks
        p.page.wait_for_timeout(700)
        p.page.locator('[data-field="name"] input').first.fill("SST ride")
        p.page.locator('[data-action="add-set"]').first.click()
        expect(p.page.locator(".wo-builder .blockline", has_text="Main set")).to_have_count(1)
        kind = p.page.locator('[data-field="type"] select option:checked')
        expect(kind).to_have_text("Sweet spot")
        p.page.locator(SAVE).click()
        wait_saved(p, lambda: any(w["name"] == "SST ride" for w in ok(server.call("GET", "/api/workouts"))))
        saved = next(w for w in ok(server.call("GET", "/api/workouts")) if w["name"] == "SST ride")
        assert saved["type"] == "bike_sweet_spot" and [b.get("main") for b in saved["blocks"] if b["kind"] == "set"] == [True]
        assert p.errors == []
    finally:
        p.close()


def test_14_running_does_not_change(browser, server):
    run_paces(server)
    import_example(server, "starter.alex.json")
    p = open_page(browser, server, "#/workouts/new", '[data-action="add-set"]', 1920)
    try:
        p.page.locator('[data-field="name"] input').first.fill("A run")
        p.page.locator('[data-action="add-set"]').first.click()
        p.page.wait_for_timeout(700)
        expect(p.page.locator(".wo-builder .blockline", has_text="Main set")).to_have_count(0)
        assert p.errors == []
    finally:
        p.close()


KINDS = {"Tempo": [(3, 12, "min")], "Sweet spot": [(2, 20, "min")], "Threshold": [(3, 10, "min")], "VO2max": [(5, 4, "min")],
         "Anaerobic": [(8, 1, "min")], "Sprints": [(6, 10, "s")], "Cadence": [(6, 1, "min")], "Test": [(1, 20, "min")]}
RESTS = {"Tempo": "5:00", "Sweet spot": "5:00", "Threshold": "5:00", "VO2max": "4:00", "Anaerobic": "3:00",
         "Sprints": "5:00", "Cadence": "2:00", "Test": None}


def test_15_each_kind_starts_with_a_realistic_set(browser, server):
    cycling(server, rides=False, sports=("bike",))
    p = open_page(browser, server, "#/sets", '[data-action="new"]', 1920)
    try:
        p.page.locator('[data-action="new"]').click()
        p.page.wait_for_selector('[data-field="kind"] select')
        choose = p.page.locator('[data-field="kind"] select')
        for kind, ((reps, length, unit),) in KINDS.items():
            choose.select_option(label=kind)
            p.page.wait_for_timeout(200)
            expect(p.page.locator('[data-field="segments.0.reps"] input')).to_have_value(str(reps))
            expect(p.page.locator('[data-field="segments.0.length"] input')).to_have_value(str(length))
            expect(p.page.locator('[data-field="segments.0.unit"] select option:checked')).to_have_text(unit)
            rest = p.page.locator('[data-field="segments.0.recovery.time"] input')
            if RESTS[kind] is None:
                expect(rest).to_have_count(0)
            else:
                expect(rest).to_have_value(RESTS[kind])
        assert p.errors == []
    finally:
        p.close()


# ----------------------------------------------------------------------------- 16. a failed FTP save
def test_16_an_ftp_that_did_not_save_stays_in_its_box(browser, server):
    cycling(server, rides=False)
    p = open_page(browser, server, "#/profile?tab=bike", '[data-field="bike.ftp"]', 1920)
    try:
        p.page.route("**/api/profile", lambda r: r.abort() if r.request.method == "PUT" else r.continue_())
        commit(box(p, "bike.ftp"), "270")
        p.page.wait_for_timeout(1000)
        p.page.unroute("**/api/profile")
        commit(box(p, "bike.speed_kmh"), "31")
        wait_saved(p, lambda: (profile(server).get("bike") or {}).get("speed_kmh") == 31)
        p.page.wait_for_timeout(1000)
        expect(box(p, "bike.ftp")).to_have_value("270")
        expect(box(p, "bike.ftp")).to_have_attribute("aria-invalid", "true")
        assert profile(server)["bike"]["ftp"] == FTP
        p.errors[:] = [e for e in p.errors if "network" not in e]
        box(p, "bike.ftp").click()                                         # the same number typed again makes no
        box(p, "bike.ftp").press("Control+a")                              # "change" in the browser: it is sent all the same
        box(p, "bike.ftp").press_sequentially("270")
        expect(box(p, "bike.ftp")).to_have_value("270")
        box(p, "bike.ftp").press("Tab")
        wait_saved(p, lambda: profile(server)["bike"]["ftp"] == 270)
        expect(box(p, "bike.ftp")).not_to_have_attribute("aria-invalid", "true")
        assert p.errors == []
    finally:
        p.close()


def test_stay_keeps_the_open_item_marked_and_duplicate_and_types_ask(browser, server):
    """"Stay" leaves the draft's own row marked; Duplicate asks before it drops a draft; changed workout types ask too."""
    cycling(server)
    p = open_page(browser, server, "#/workouts/wo_bike_sst", '[data-field="name"] input', 1920)
    try:
        name = p.page.locator('[data-field="name"] input').first
        name.fill("My draft")
        p.page.locator('.lib-item[data-id="wo_bike_tempo"] .item-name').click()
        answer(p, False)
        expect(p.page.locator(".lib-item.sel")).to_have_attribute("data-id", "wo_bike_sst")
        before = len(ok(server.call("GET", "/api/workouts")))
        p.page.locator('button:text-is("Duplicate")').first.click()
        answer(p, False)
        expect(name).to_have_value("My draft")
        assert len(ok(server.call("GET", "/api/workouts"))) == before
        p.page.locator('.lib-item[data-id="wo_bike_tempo"] .item-name').click()
        answer(p, True)
        expect(name).not_to_have_value("My draft")
        p.page.locator('[data-action="add-type"]').evaluate("b => { const d = b.closest('details'); if (d) d.open = true; }")
        p.page.locator('[data-action="add-type"]').click()
        p.page.locator('.nav a[data-nav="calendar"]').click()
        expect(dialog(p)).to_contain_text("workout types")
        answer(p, False)
        assert "#/workouts" in p.page.url
        assert p.errors == []
    finally:
        p.close()


def test_a_workout_back_from_make_a_set_asks_once(browser, server):
    p = bike_library(browser, server)
    try:
        new_ride(p)
        p.page.locator('[data-field="name"] input').first.fill("My intervals")
        p.page.locator('[data-action="add-set"]').first.click()
        p.page.locator('[data-role="no-set"] [data-action="make-set"]').click()
        p.page.wait_for_selector('[data-field="kind"] select')
        p.page.locator('.nav a[data-nav="workouts"]').click()
        expect(p.page.locator('[data-field="name"] input').first).to_have_value("My intervals")
        p.page.locator('.nav a[data-nav="calendar"]').click()
        answer(p, False)
        p.page.wait_for_timeout(800)                                       # the step back in the history, and what it starts
        expect(dialog(p)).to_have_count(0)
        assert "#/workouts/new" in p.page.url
        expect(p.page.locator('[data-field="name"] input').first).to_have_value("My intervals")
        assert p.errors == []
    finally:
        p.close()


# ----------------------------------------------------------------------------- 17. a rider with no FTP
def test_17_without_an_ftp_blocks_show_the_heart_rate_line_and_the_default_says_it(browser, server):
    cycling(server, ftp=None)
    p = open_page(browser, server, "#/workouts/wo_bike_vo2", ".wo-builder .block", 960)
    try:
        p.page.locator(".wo-builder .blockline .summary").first.click()
        detail = p.page.locator(".zone-detail").first
        expect(detail).to_contain_text("HR")
        assert "Power" not in detail.inner_text(), detail.inner_text()
        p.go("#/profile?tab=bike")
        p.page.wait_for_selector('#zones tr[data-zone="bike_tempo"]')
        p.page.locator('#zones tr[data-zone="bike_tempo"] [data-action="edit-zone"]').click()
        default = p.page.locator('#zone-editor [data-field="mode"] select option:checked')
        expect(default).to_have_text("Profile default (HR)")
        p.page.locator('#zone-editor [data-action="cancel-zone"]').click()
        p.page.locator('#zones tr[data-zone="bike_anaerobic"] [data-action="edit-zone"]').click()   # power only
        expect(default).to_have_text("Profile default (no target)")
        assert p.errors == []
    finally:
        p.close()


# ----------------------------------------------------------------------------- 18. impact notes, dated dialog
def test_18_one_impact_note_at_a_time_on_the_bike_tab(browser, server):
    cycling(server, sports=("run", "bike"))
    run_paces(server)
    import_example(server, "starter.alex.json")
    session(server, "2026-11-10", "wo_bike_sst", duration="1:15")
    session(server, "2026-11-11", "wo_easy_run", sport="run", km=10)   # its zone follows the max heart rate
    p = open_page(browser, server, "#/profile?tab=general", '[data-field="hr.max"] input', 1920)
    try:
        commit(p.page.locator('[data-field="hr.max"] input').first, 195)
        expect(p.page.locator('[data-role="impact"]')).to_have_count(1)
        p.page.locator(BIKE_TAB).click()
        commit(box(p, "bike.ftp"), 200)
        wait_saved(p, lambda: profile(server)["bike"]["ftp"] == 200)
        p.page.wait_for_timeout(600)
        expect(p.page.locator('[data-role="impact"]:visible')).to_have_count(1)
        assert p.errors == []
    finally:
        p.close()


def test_18_an_empty_bike_heart_rate_says_the_shared_one_applies(browser, server):
    cycling(server, rides=False)
    p = open_page(browser, server, "#/profile?tab=bike", '[data-action="add-change"]', 1920)
    try:
        p.page.locator('[data-action="add-change"]').click()
        expect(field(p, "history.bike.hr.max")).to_have_attribute("placeholder", "shared: 188")
        expect(field(p, "history.bike.hr.lthr")).to_have_attribute("placeholder", "shared: 160")
        expect(field(p, "history.bike.ftp")).to_have_attribute("placeholder", str(FTP))
        assert p.errors == []
    finally:
        p.close()


def shared_change(server):
    """One date with a tested bike FTP, run paces and one note."""
    put_profile(server, history=[{"from": "2026-12-01", "applied": False, "note": "after the camp",
                                  "bike": {"ftp": 265}, "run": {"paces": {"5k": "4:30"}},
                                  "sources": {"bike.ftp": {"method": "ramp", "date": TODAY}}}])


def test_18_moving_a_bike_change_leaves_the_shared_note_where_it_was(browser, server):
    cycling(server, rides=False)
    run_paces(server)
    shared_change(server)
    p = open_page(browser, server, "#/profile?tab=bike", '[data-action="edit-change"]', 1920)
    try:
        p.page.locator('[data-action="edit-change"]').click()
        dialog(p).locator('input[type="date"]').fill("2026-12-15")
        dialog(p).locator('[data-action="save-change"]').click()
        wait_saved(p, lambda: len(profile(server)["history"]) == 2)
        first, second = profile(server)["history"]
        assert first["note"] == "after the camp" and first["run"]["paces"] == {"5k": "4:30"}
        assert second["from"] == "2026-12-15" and not second.get("note") and second["bike"]["ftp"] == 265
        assert p.errors == []
    finally:
        p.close()


def test_a_deleted_tab_takes_its_sources_out_of_a_shared_change(browser, server):
    """Running's: the server drops the orphan sources of an optional part (cycling) but keeps what running's say."""
    cycling(server, rides=False)
    run_paces(server)
    put_profile(server, history=[{"from": "2026-12-01", "applied": False, "note": "after the camp",
                                  "bike": {"ftp": 265}, "run": {"paces": {"5k": "4:30"}},
                                  "sources": {"bike.ftp": {"method": "ramp", "date": TODAY},
                                              "run.paces.5k": {"method": "race", "date": TODAY}}}])
    p = open_page(browser, server, "#/profile?tab=run", '[data-action="delete-change"]', 1920)
    try:
        p.page.locator('[data-action="delete-change"]:visible').first.click()
        answer(p, True)
        wait_saved(p, lambda: not (profile(server)["history"][0].get("run") or {}).get("paces"))
        (change,) = profile(server)["history"]
        assert set(change["sources"]) == {"bike.ftp"} and change["note"] == "after the camp"
        assert p.errors == []
    finally:
        p.close()
