"""WP17 M8, step T3b in a real browser (docs/planned-vs-done.md#multisport): the legs of a done multisport
session on the calendar, in This week and in the day editor, at 1920 and 960 px, French included. The server is that of
tests/test_web_e2e_multi.py, Garmin is the fake one, and **the activity of type multi_sport is made up**: nobody has seen
a real one. Set ALEX_SCREENSHOTS=<folder> for screenshots."""
import datetime as dt
import re

import pytest

pytest.importorskip("playwright.sync_api", reason="Playwright is not installed (test-only)")
pytest.importorskip("uvicorn", reason="uvicorn is not installed")

from playwright.sync_api import expect  # noqa: E402

import test_web_e2e_multisport  # noqa: E402  (its NOW is the server's clock)
from test_web_e2e_multi import CHIP, LEG, WIDTHS, FakeGarmin, calendar, fits, ok, server, shot, tri  # noqa: E402,F401

DAY = "2026-11-03"                                        # the Tuesday of the week shown; the server's day is the Wednesday
DONE = 'dialog[open] [data-role="done"]'
SAID = {"en-US": "Recorded as one multisport activity", "fr-CA": "Enregistrée en une seule activité multisport"}


def raced(tri, monkeypatch, *activities):                                                  # noqa: F811
    """A brick joined before its day, then its day done with these activities, read: the ids of the ride and the run."""
    with monkeypatch.context() as earlier:
        earlier.setattr(test_web_e2e_multisport, "NOW", dt.datetime(2026, 11, 1, 9, 30))
        ids = tri.brick(DAY)
    for type_, km, minutes, at in activities:
        FakeGarmin.add_activity(DAY, km, minutes, type=type_, startTimeLocal=f"{DAY} {at}")
    ok(tri.server.call("POST", "/api/activities/read", {"from": "2026-10-20"}))
    return ids


def open_leg(p, entry):
    p.page.locator(f'{CHIP} .chip-leg[data-leg="{entry}"]').click()
    expect(p.page.locator(f'{DONE} [data-role="status"]')).to_be_visible()
    return p.page.locator(DONE)


@pytest.mark.parametrize("locale", ["en-US", "fr-CA"])
@pytest.mark.parametrize("width", WIDTHS)
def test_a_brick_recorded_as_one_activity_is_not_missed(browser, tri, monkeypatch, width, locale):      # noqa: F811
    ride, run = raced(tri, monkeypatch, ("multi_sport", 33, 90, "08:00:00"))
    p = calendar(browser, tri, width, locale)
    said = SAID[locale]
    try:
        chip = p.page.locator(CHIP)
        expect(chip.locator(".chip-leg")).to_have_count(2)
        expect(chip.locator(".chip-mark")).to_have_count(0)
        assert (chip.get_attribute("title") or "").count(said) == 2
        panel = p.page.locator('[data-role="this-week"]')
        for entry in (ride, run):
            leg = panel.locator(f'.tw-session[data-entry="{entry}"]')
            expect(leg.locator(".chip")).to_have_attribute("title", re.compile(said))
            expect(leg.locator(".chip-mark, .chip.missed")).to_have_count(0)
            assert "null" not in leg.inner_text()
        p.page.locator('[data-role="show-other"] input').check()                             # a grey chip, when asked for
        expect(p.page.locator(".fc-event.chip-activity.other")).to_contain_text("Multisport")
        shot(p, f"done-calendar-{width}-{locale[:2]}")
        done = open_leg(p, ride)
        for n in (1, 2):
            expect(done.locator('[data-role="status"]')).to_have_text(said)
            expect(done.locator('[data-role="not-linked"]')).to_contain_text(
                "votre montre a enregistré" if locale == "fr-CA" else "your watch recorded", ignore_case=True)
            expect(done.locator('[data-action="link"]')).to_be_enabled()
            expect(done.locator('[data-action="not-done"]')).to_be_enabled()
            if n == 1:
                fits(p)
                shot(p, f"done-leg-{width}-{locale[:2]}")
                p.page.click(f'{LEG}[data-leg="2"]')
                expect(p.page.locator(f'{LEG}[aria-current="true"]')).to_have_attribute("data-entry", run)
        assert p.errors == []
    finally:
        p.close()


@pytest.mark.parametrize("width", WIDTHS)
def test_a_brick_of_two_activities_has_a_mark_on_each_leg(browser, tri, monkeypatch, width):             # noqa: F811
    ride, run = raced(tri, monkeypatch, ("road_biking", 28, 60, "08:00:00"), ("running", 5, 28, "09:01:00"))
    p = calendar(browser, tri, width)
    try:
        for entry in (ride, run):
            expect(p.page.locator(f'{CHIP} .chip-leg[data-leg="{entry}"] .chip-mark')).to_have_attribute("data-status", "done")
        shot(p, f"done-two-{width}")
        done = open_leg(p, run)
        expect(done.locator('[data-role="compare"]')).to_contain_text("5 km")
        assert p.errors == []
    finally:
        p.close()


def test_not_done_by_hand_wins_until_it_is_cleared(browser, tri, monkeypatch):                     # noqa: F811
    ride, run = raced(tri, monkeypatch, ("multi_sport", 28, 60, "08:00:00"))
    p = calendar(browser, tri, 1920)
    try:
        done = open_leg(p, run)
        done.locator('[data-action="not-done"]').click()
        expect(done.locator('[data-role="status"]')).to_have_text("Marked not done")
        done.locator('[data-action="clear"]').click()
        expect(done.locator('[data-role="status"]')).to_have_text(SAID["en-US"])
        assert p.errors == []
    finally:
        p.close()


def test_a_past_brick_with_no_activity_is_still_missed(browser, tri, monkeypatch):                        # noqa: F811
    ride, run = raced(tri, monkeypatch, ("yoga", 0.1, 30, "08:00:00"))
    p = calendar(browser, tri, 1920)
    try:
        for entry in (ride, run):
            expect(p.page.locator(f'{CHIP} .chip-leg[data-leg="{entry}"] .chip-mark')).to_have_attribute("data-status", "missed")
        assert p.errors == []
    finally:
        p.close()
