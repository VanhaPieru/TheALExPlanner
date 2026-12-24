"""WP17 M8, step T4 (docs/sports/multisport.md#race-days, #actions-on-a-group): the screens of "Race day…" and of a
quick-add line of several legs, in a real browser. Skipped like tests/test_web_e2e.py when Playwright, Chromium or
uvicorn are missing; the server's clock and the browser's are fixed at Wed Nov 4, 2026. Made-up numbers.

Checked, at 1920 and 960 px, French included: a race day on the calendar (one undo); open water and its tick; zones,
distances, transitions and legs changed; Esc and × ask once, Cancel doesn't; a race day in a plan; nothing of it with one
sport that can be a leg; "brick 1h + 5 km" saved at once on the calendar, into a plan's draft, and refused on a session
that exists. Set ALEX_SCREENSHOTS=<folder> to save pictures.
"""
import os
from pathlib import Path

import pytest

pytest.importorskip("playwright.sync_api", reason="Playwright is not installed (test-only)")
pytest.importorskip("uvicorn", reason="uvicorn is not installed")

from playwright.sync_api import expect  # noqa: E402

from test_web_e2e_multi import (CAL, CHIP, EDITOR, FRI, SAT, THEN, WIDTHS, calendar, choose, closed, fits, open_entry,  # noqa: E402
                                tri, undo, wait_until)
from test_web_e2e_multisport import ok, open_page, server  # noqa: E402,F401  (the fixtures)

FORM = 'dialog[open] [data-role="race-day"]'
BUTTON = 'dialog[open] [data-action="race-day"]'
ADD = 'dialog[open] footer [data-action="add-race"]'
LEGS = f"{FORM} .rd-leg"
QUICK = 'dialog[open] [data-role="quick-add"]'
UNDERSTOOD = 'dialog[open] [data-role="quick-add-understood"]'
STATUS = 'dialog[open] [data-role="quick-add-status"]'
PLAN = "#/plans/plan_marathon_16w"
WEEK = f'.tw-day[data-date="{SAT}"] .tw-multi'


def shot(p, name):
    out = os.environ.get("ALEX_SCREENSHOTS")
    if out:
        Path(out).mkdir(parents=True, exist_ok=True)
        p.page.wait_for_timeout(400)
        p.page.screenshot(path=str(Path(out) / f"race-{name}.png"), full_page=True)


def new_day(p, date=SAT):
    """The day editor of a new session: a click in the day's empty room."""
    p.page.locator(f'.fc-daygrid-day[data-date="{date}"] .fc-daygrid-day-frame').click(position={"x": 30, "y": 60})
    p.page.wait_for_selector(EDITOR)


def open_form(p, date=SAT):
    new_day(p, date)
    p.page.click(BUTTON)
    expect(p.page.locator(LEGS)).to_have_count(3)
    expect(p.page.locator(f"{FORM} .rd-total")).not_to_be_empty()


def leg(p, n):
    return p.page.locator(f'{LEGS}[data-leg="{n}"]')


def field(p, key):
    """A field above the rows, by its label."""
    return p.page.get_by_label(key, exact=True)


def pick_race(p, label, legs):
    p.page.locator(f"{FORM} .rd-race select").select_option(label=label)
    expect(p.page.locator(LEGS)).to_have_count(legs)
    p.page.wait_for_timeout(300)


def no_edited(p, *places):
    """Nothing there says "(edited)", in its text or its hover text: the race form only filled in the zones."""
    for place in places:
        box = p.page.locator(place).first
        expect(box).to_be_visible()
        assert "edited" not in box.evaluate("(el) => el.outerHTML").lower(), place


def legs_of(tri, date=SAT):
    return [e for e in tri.entries(date) if e.get("multi")]


def race_fits(p):
    fits(p)
    assert p.js("() => [...document.querySelectorAll('.rd-row')].every((r) => r.scrollWidth <= r.clientWidth + 1)")


# ----------------------------------------------------------------------------- the calendar
@pytest.mark.parametrize("width", WIDTHS)
def test_a_race_day_on_the_calendar_and_one_undo(browser, tri, width):
    before = len(ok(tri.server.call("GET", "/api/workouts")))
    p = calendar(browser, tri, width, ready=".fc-daygrid-day")
    try:
        new_day(p)
        shot(p, f"editor-new-{width}")
        p.page.click(BUTTON)
        expect(p.page.locator(LEGS)).to_have_count(3)
        pick_race(p, "Olympic triathlon", 3)
        expect(leg(p, 1).locator(".num-input")).to_have_value("1500")
        expect(leg(p, 2).locator(".num-input")).to_have_value("40")
        expect(leg(p, 1).locator('[data-water="pool"], [data-water="open"]')).to_have_count(2)
        expect(leg(p, 2).locator("[data-water]")).to_have_count(0)
        expect(p.page.locator(f"{FORM} .rd-gap input").first).to_have_value("3:00")
        expect(leg(p, 2).locator(".rd-value")).to_contain_text("W")
        expect(leg(p, 1).locator(".rd-value")).to_contain_text("/100 m")
        leg(p, 1).locator('[data-water="pool"]').check()
        expect(leg(p, 1).locator('[data-water="pool"]')).to_be_checked()
        expect(p.page.locator(f'{FORM} [data-role="race-adds"]')).to_contain_text("Race bike")
        total = p.page.locator(f"{FORM} .rd-total").inner_text()
        assert total.startswith("Total about ") and "done around" in total, total
        race_fits(p)
        shot(p, f"form-olympic-{width}")

        # a time typed, a transition, a distance: each is in the total
        leg(p, 2).locator(".rd-row > input:not(.num-input)").fill("1:05:00")
        leg(p, 2).locator(".rd-row > input:not(.num-input)").press("Tab")
        expect(p.page.locator(f"{FORM} .rd-total")).not_to_have_text(total)
        p.page.locator(f"{FORM} .rd-gap input").first.fill("4:00")
        leg(p, 3).locator(".num-input").fill("9.5")
        p.page.click(ADD)                                              # right after typing: what was typed is saved
        closed(p)
        legs = legs_of(tri)
        assert [e["sport"] for e in legs] == ["swim", "bike", "run"]
        head = legs[0]["multi"]
        assert head["race"] == "tri_olympic" and head["name"] == "Olympic triathlon" and head["gap"] == "4:00"
        assert legs[1]["multi"]["time"] == "1:05:00" and legs[2]["km"] == 9.5
        assert legs[0]["start"] == "08:00"
        expect(p.page.locator(CHIP)).to_have_count(1)
        expect(p.page.locator(f"{CHIP} .chip-leg")).to_have_count(3)
        expect(p.page.locator(f"{CHIP} .chip-name")).to_have_text("Olympic triathlon")
        p.dom_quiet("#calendar")
        fits(p)
        shot(p, f"calendar-race-{width}")
        assert legs[1]["overrides"]
        expect(p.page.locator(WEEK)).to_contain_text("Race bike")
        no_edited(p, CHIP, WEEK)
        p.page.locator(f"{CHIP} .chip-leg").nth(1).click()             # the bike, in the day editor
        p.page.wait_for_selector(EDITOR)
        name = p.page.locator("dialog[open] .preview-pane .name")
        expect(name).to_contain_text("Race bike")
        expect(name).not_to_contain_text("edited")
        p.page.keyboard.press("Escape")
        closed(p)
        undo(p)                                                        # one step: the legs and the workouts they brought
        wait_until(p, lambda: not tri.entries())
        assert len(ok(tri.server.call("GET", "/api/workouts"))) == before
        assert p.errors == []
    finally:
        p.close()


def test_open_water_says_what_is_sent(browser, tri):
    p = calendar(browser, tri, 1920, ready=".fc-daygrid-day")
    try:
        open_form(p)
        pick_race(p, "Sprint triathlon", 3)
        water = p.page.locator(f'{FORM} [data-role="open-water"]')
        leg(p, 1).locator('[data-water="pool"]').check()
        expect(water).to_have_count(0)                                 # a pool swim: all of it can be sent
        leg(p, 1).locator('[data-water="open"]').check()
        expect(water).to_contain_text("nothing is sent")
        tick = water.get_by_label("Send the other legs anyway")
        tick.check()
        expect(water).to_contain_text("the other legs are sent without it")
        expect(tick).to_be_checked()
        shot(p, "form-open-water-1920")
        p.page.click(ADD)
        closed(p)
        head = legs_of(tri)[0]["multi"]
        assert head["send_rest"] is True
        assert p.errors == []
    finally:
        p.close()


def test_legs_zones_and_what_is_wrong(browser, tri):
    p = calendar(browser, tri, 1920, ready=".fc-daygrid-day")
    try:
        open_form(p)
        pick_race(p, "Duathlon", 3)
        expect(leg(p, 1).locator(".rd-radios")).to_have_count(0)
        leg(p, 3).locator('[data-action="remove-leg"]').click()
        expect(p.page.locator(LEGS)).to_have_count(2)
        expect(leg(p, 1).locator('[data-action="remove-leg"]')).to_be_disabled()      # two at least
        expect(p.page.locator(f"{FORM} .rd-gap")).to_have_count(1)
        p.page.locator(f'{FORM} [data-action="add-leg"]').select_option(label="Swim")
        expect(p.page.locator(LEGS)).to_have_count(3)
        expect(leg(p, 3).locator(".rd-radios")).to_have_count(1)
        # the zone: its name and what it gives on that date
        target = leg(p, 2).locator(".rd-target select")
        target.select_option(label="Threshold")
        expect(leg(p, 2).locator(".rd-value")).to_contain_text("W")
        # a distance out of range stays in its field and nothing is saved
        leg(p, 1).locator(".num-input").fill("999")
        p.page.click(ADD)
        expect(p.page.locator(FORM)).to_be_visible()
        expect(leg(p, 1).locator(".num-input")).to_have_value("999")
        assert not tri.entries()
        leg(p, 1).locator(".num-input").fill("5")
        leg(p, 1).locator(".rd-row > input:not(.num-input)").fill("zz")
        leg(p, 1).locator(".rd-row > input:not(.num-input)").press("Tab")
        expect(leg(p, 1).locator(".issue-list")).to_contain_text("h:mm:ss")
        p.page.click(ADD)
        expect(p.page.locator(FORM)).to_be_visible()
        assert not tri.entries()
        shot(p, "form-wrong-1920")
        leg(p, 1).locator(".rd-row > input:not(.num-input)").fill("28:00")           # minutes and seconds
        p.page.click(ADD)
        closed(p)
        legs = legs_of(tri)
        assert [e["sport"] for e in legs] == ["run", "bike", "swim"] and legs[0]["multi"]["time"] == "0:28:00"
        assert p.errors == []
    finally:
        p.close()


def test_closing_the_form_asks_once_and_cancel_does_not(browser, tri):
    p = calendar(browser, tri, 1920, ready=".fc-daygrid-day")
    try:
        open_form(p)
        p.page.keyboard.press("Escape")                                # nothing chosen: closes, back to the day
        expect(p.page.locator(FORM)).to_have_count(0)
        expect(p.page.locator(EDITOR)).to_be_visible()
        p.page.click(BUTTON)
        expect(p.page.locator(LEGS)).to_have_count(3)
        name = p.page.locator(f"{FORM} .rd-name input")
        name.fill("Lake day")
        p.page.keyboard.press("Escape")
        expect(p.page.locator("dialog[open]")).to_have_count(3)
        p.page.locator("dialog[open]").last.locator('[data-action="false"]').click()
        expect(name).to_have_value("Lake day")
        p.page.locator("dialog[open]").last.locator("header .close").click()
        p.page.locator("dialog[open]").last.locator('[data-action="true"]').click()
        expect(p.page.locator(FORM)).to_have_count(0)
        expect(p.page.locator(EDITOR)).to_be_visible()
        p.page.click(BUTTON)
        expect(p.page.locator(LEGS)).to_have_count(3)
        p.page.locator(f"{FORM} .rd-name input").fill("Never")
        p.page.locator(f'dialog[open] footer [data-action="cancel"]').last.click()
        expect(p.page.locator(FORM)).to_have_count(0)
        expect(p.page.locator("dialog[open]")).to_have_count(1)
        assert not tri.entries()
        assert p.errors == []
    finally:
        p.close()


def test_a_session_that_exists_has_no_race_day(browser, tri):
    ride = tri.add(tri.ride)
    p = calendar(browser, tri, 1920)
    try:
        open_entry(p, ride)
        expect(p.page.locator(THEN)).to_be_visible()
        expect(p.page.locator(BUTTON)).to_have_count(0)
        assert p.errors == []
    finally:
        p.close()


@pytest.mark.parametrize("width", WIDTHS)
def test_one_sport_that_can_be_a_leg_has_no_race_day(browser, server, width):
    profile = ok(server.call("GET", "/api/profile"))
    ok(server.call("PUT", "/api/profile", {**profile, "sports": ["run", "strength"]}))
    p = open_page(browser, server, CAL, ".fc-event[data-entry]", width)
    try:
        new_day(p, FRI)
        expect(p.page.locator(BUTTON)).to_have_count(0)
        p.page.fill(QUICK, "brick 1h + 5 km")
        expect(p.page.locator(STATUS)).not_to_be_empty()
        assert p.page.locator(f"{UNDERSTOOD} ul").count() == 0
        p.page.keyboard.press("Escape")
        p.page.keyboard.press("Escape")
        p.page.keyboard.press("Escape")
        closed(p)
        p.go(PLAN)
        p.page.wait_for_selector(".planGrid [role='gridcell']")
        assert p.page.locator('[data-action="race-day"]').count() == 0
        assert p.errors == []
    finally:
        p.close()


# ----------------------------------------------------------------------------- French
@pytest.mark.parametrize("width", WIDTHS)
def test_in_french(browser, tri, width):
    p = calendar(browser, tri, width, locale="fr-CA", ready=".fc-daygrid-day")
    try:
        open_form(p)
        pick_race(p, "Triathlon olympique", 3)
        expect(p.page.locator(FORM)).to_contain_text("Total d'environ")
        expect(p.page.locator(FORM)).to_contain_text("Vélo (épreuve)")
        expect(p.page.locator(f"{FORM} .rd-who").nth(1)).to_contain_text("Vélo")
        leg(p, 1).locator('[data-water="open"]').check()
        expect(p.page.locator(f'{FORM} [data-role="open-water"]')).to_contain_text("eau libre")
        race_fits(p)
        shot(p, f"form-fr-{width}")
        p.page.click(ADD)
        closed(p)
        assert legs_of(tri)[0]["multi"]["name"] == "Triathlon olympique"
        new_day(p, FRI)
        p.page.fill(QUICK, "enchaînement 1h + 5 km")
        expect(p.page.locator(f"{UNDERSTOOD} ul")).to_have_count(2)
        expect(p.page.locator(STATUS)).to_contain_text("Appuyez sur Entrée pour enregistrer ces 2 séances")
        fits(p)
        shot(p, f"quick-fr-{width}")
        assert p.errors == []
    finally:
        p.close()


# ----------------------------------------------------------------------------- a plan
def cell_of(p, week, weekday):
    return p.page.locator(f'.planGrid [role="gridcell"][data-week="{week}"][data-weekday="{weekday}"]')


def plan_days(tri, week, weekday):
    plan = ok(tri.server.call("GET", "/api/plans/plan_marathon_16w"))
    rows = [d for d in plan["days"] if d["week"] == week and d["weekday"] == weekday]
    return sorted(rows, key=lambda d: (d.get("multi") or {}).get("leg") or 0)


@pytest.mark.parametrize("width", WIDTHS)
def test_a_race_day_in_a_plan(browser, tri, width):
    p = open_page(browser, tri.server, PLAN, ".planGrid [role='gridcell']", width)
    try:
        before = plan_days(tri, 2, "Sat")
        cell_of(p, 2, "Sat").click()
        p.page.click('[data-action="race-day"]')
        expect(p.page.locator(LEGS)).to_have_count(3)
        expect(p.page.locator(f"{FORM} input[type=date]")).to_have_count(0)
        final = p.page.locator(FORM).get_by_label("This is the plan's final race")
        expect(final).not_to_be_checked()                              # this plan has one already
        race_fits(p)
        shot(p, f"plan-form-{width}")
        p.page.click(ADD)
        closed(p)
        days = plan_days(tri, 2, "Sat")
        legs = [d for d in days if d.get("multi")]
        assert len(legs) == 3 and len(days) == len(before) + 3 and legs[0]["race"] == "tune_up"
        expect(cell_of(p, 2, "Sat").locator(".cell-legs")).to_have_count(1)
        expect(cell_of(p, 2, "Sat")).to_contain_text("Race bike")
        assert "edited" not in cell_of(p, 2, "Sat").inner_html().lower() and any(d.get("overrides") for d in legs)
        fits(p)
        shot(p, f"plan-race-{width}")
        undo(p)                                                        # one step
        wait_until(p, lambda: len(plan_days(tri, 2, "Sat")) == len(before))
        assert p.errors == []
    finally:
        p.close()


def test_a_plan_with_changes_saves_them_first_after_asking(browser, tri):
    p = open_page(browser, tri.server, PLAN, ".planGrid [role='gridcell']", 1920)
    try:
        cell_of(p, 2, "Sat").click()
        p.page.click('[data-action="insert-before"]')                  # something unsaved
        stored = ok(tri.server.call("GET", "/api/plans/plan_marathon_16w"))
        cell_of(p, 1, "Sun").click()
        p.page.click('[data-action="race-day"]')
        ask = p.page.locator("dialog[open]")
        expect(ask).to_contain_text("Save your other changes to the plan first?")
        ask.locator('[data-action="false"]').click()
        closed(p)
        assert ok(tri.server.call("GET", "/api/plans/plan_marathon_16w")) == stored
        p.page.click('[data-action="race-day"]')
        p.page.locator("dialog[open]").locator('[data-action="true"]').click()
        expect(p.page.locator(LEGS)).to_have_count(3)
        assert ok(tri.server.call("GET", "/api/plans/plan_marathon_16w")) != stored
        p.page.locator('dialog[open] footer [data-action="cancel"]').click()
        closed(p)
        assert p.errors == []
    finally:
        p.close()


# ----------------------------------------------------------------------------- quick add of several legs
@pytest.mark.parametrize("width", WIDTHS)
def test_a_brick_typed_is_saved_at_once(browser, tri, width):
    p = calendar(browser, tri, width, ready=".fc-daygrid-day")
    try:
        new_day(p)
        p.page.fill(QUICK, "brick 1h")
        expect(p.page.locator(STATUS)).to_contain_text("brick 1h + 5 km")
        p.page.fill(QUICK, "brick 1h + 5 km")
        expect(p.page.locator(f"{UNDERSTOOD} ul")).to_have_count(2)
        expect(p.page.locator(f'{UNDERSTOOD} ul[data-leg="1"]')).to_contain_text("your most used")
        expect(p.page.locator('dialog[open] .quick-add-help')).to_be_hidden()
        expect(p.page.locator(STATUS)).to_contain_text("Press Enter to save these 2 sessions, joined.")
        assert not tri.entries()
        fits(p)
        shot(p, f"quick-{width}")
        p.page.locator(QUICK).press("Enter")
        closed(p)
        legs = legs_of(tri)
        assert [e["sport"] for e in legs] == ["bike", "run"] and legs[0]["duration"] == "1:00" and legs[1]["km"] == 5
        expect(p.page.locator(f"{CHIP} .chip-leg")).to_have_count(2)
        undo(p)
        wait_until(p, lambda: not tri.entries())
        assert p.errors == []
    finally:
        p.close()


def test_a_session_that_exists_does_not_take_two_legs(browser, tri):
    ride = tri.add(tri.ride)
    p = calendar(browser, tri, 1920)
    try:
        open_entry(p, ride)
        p.page.fill(QUICK, "brick 1h + 5 km")
        expect(p.page.locator(STATUS)).to_contain_text("type it on a new session")
        p.page.locator(QUICK).press("Enter")
        p.page.wait_for_timeout(500)
        expect(p.page.locator(EDITOR)).to_be_visible()
        assert [e["id"] for e in tri.entries()] == [ride]
        assert p.errors == []
    finally:
        p.close()


def test_a_brick_typed_in_a_plan_goes_into_the_draft(browser, tri):
    p = open_page(browser, tri.server, PLAN, ".planGrid [role='gridcell']", 1920)
    try:
        before = plan_days(tri, 2, "Sat")
        cell_of(p, 2, "Sat").click()
        p.page.click('[data-action="add-day"]')
        p.page.wait_for_selector(EDITOR)
        p.page.fill(QUICK, "brick 1h + 5 km")
        expect(p.page.locator(f"{UNDERSTOOD} ul")).to_have_count(2)
        p.page.locator(QUICK).press("Enter")
        closed(p)
        expect(cell_of(p, 2, "Sat").locator(".cell-legs")).to_have_count(1)
        assert plan_days(tri, 2, "Sat") == before                      # the draft, until Save
        p.page.click('[data-action="save-plan"]')
        wait_until(p, lambda: len([d for d in plan_days(tri, 2, "Sat") if d.get("multi")]) == 2)
        assert p.errors == []
    finally:
        p.close()
