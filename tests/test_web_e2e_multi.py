"""WP17 M8, step T3a (docs/user-guide.md#multisport-and-race-day, docs/sync.md#events): the screens of multisport
sessions, in a real browser against the fake Garmin (tests/fakes.py). Skipped like tests/test_web_e2e.py when
Playwright, Chromium or uvicorn are missing; the server's clock and the browser's are fixed at Wed Nov 4, 2026. Made-up
numbers.

Checked, at 1920 and 960 px, French included: a brick made in clicks; switching legs saves (and a leg that
can't be saved keeps the editor); Esc and × ask once; Join with, Move, Name, transitions, Separate and the gaps, each one
undone by one Ctrl+Z; one chip on the calendar (click, drag, delete, copy); This week; the plan grid; the printed sheet;
the Sync row; open water; a past one read only. With one sport that can be a leg: nothing of it. Set
ALEX_SCREENSHOTS=<folder> to save pictures.
"""
import datetime as dt
import json
import os
from pathlib import Path

import pytest

pytest.importorskip("playwright.sync_api", reason="Playwright is not installed (test-only)")
pytest.importorskip("uvicorn", reason="uvicorn is not installed")

from playwright.sync_api import expect  # noqa: E402

import test_web_e2e_multisport  # noqa: E402  (its NOW is the server's clock)
from test_web_e2e import settled_box  # noqa: E402
from test_web_e2e_multisport import FakeGarmin, TODAY, ok, open_page, server  # noqa: E402,F401  (the fixture)

WIDTHS = [1920, 960]
EXAMPLES = Path(__file__).resolve().parent.parent / "examples"
SAT, SUN, FRI = "2026-11-07", "2026-11-08", "2026-11-06"
CAL = f"#/calendar?date={TODAY}"
CHIP = ".fc-event.chip.legs"
EDITOR = "dialog[open] .day-editor"
STRIP = 'dialog[open] [data-role="legs"]'
LEG = f"{STRIP} button.leg"
THEN = 'dialog[open] [data-action="then"]'
SAVE = 'dialog[open] footer [data-action="save"]'
MENU = 'dialog[open] [data-action="legs-menu"]'


def shot(p, name):
    out = os.environ.get("ALEX_SCREENSHOTS")
    if out:
        Path(out).mkdir(parents=True, exist_ok=True)
        p.page.wait_for_timeout(400)
        p.page.screenshot(path=str(Path(out) / f"multi-{name}.png"), full_page=True)


class Tri:
    """The server with run, bike and swim ticked, the starter workouts and an open water one. The season's own session on
    the Saturday is removed: the tests fill that day."""

    def __init__(self, server):
        self.server = server
        for e in self.entries(SAT):
            ok(server.call("DELETE", f"/api/calendar/{e['id']}"))
        profile = ok(server.call("GET", "/api/profile"))
        ok(server.call("PUT", "/api/profile", {**profile, "sports": ["run", "bike", "swim"]}))
        profile = ok(server.call("GET", "/api/profile"))
        ok(server.call("PUT", "/api/profile", {**profile, "bike": {"ftp": 250},
                                               "swim": {"css": "1:45"}}))
        for name in ("starter", "starter-bike", "starter-swim"):
            file = json.loads((EXAMPLES / f"{name}.alex.json").read_text(encoding="utf-8"))
            ok(server.call("POST", "/api/exchange/import", {"file": file, "apply": True}))
        kind = next(t["key"] for t in ok(server.call("GET", "/api/types")) if t["sport"] == "swim")
        ok(server.call("POST", "/api/workouts", {"id": "", "name": "Lake", "sport": "swim", "type": kind, "name_pattern": "Lake",
                                                 "open_water": True, "duration": "0:40", "description": "", "blocks": []}))
        w = {(x["sport"], x["name"]): x["id"] for x in ok(server.call("GET", "/api/workouts"))}
        self.ride, self.run = w["bike", "Endurance"], w["run", "Easy run"]
        self.pool, self.lake = w["swim", "Technique 1500"], w["swim", "Lake"]

    def add(self, workout, date=SAT, **fields):
        sport = {self.ride: "bike", self.run: "run", self.pool: "swim", self.lake: "swim"}[workout]
        size = {"bike": {"duration": "1:00"}, "run": {"km": 5}, "swim": {}}[sport]
        return ok(self.server.call("POST", "/api/calendar", {"id": "", "date": date, "sport": sport, "workout": workout,
                                                             **size, **fields}))["id"]

    def join(self, *ids, date=SAT, gaps=(), **whole):
        legs = [{"entry": i, **({"gap": gaps[n]} if n < len(gaps) and gaps[n] else {})} for n, i in enumerate(ids)]
        return ok(self.server.call("PUT", "/api/calendar/multi", {"date": date, "legs": legs, **whole}))["id"]

    def brick(self, date=SAT, **whole):
        a, b = self.add(self.ride, date), self.add(self.run, date)
        self.join(a, b, date=date, **whole)
        return a, b

    def entries(self, date=SAT):
        """The sessions of a date in the order of their legs, then by id."""
        rows = [e for e in ok(self.server.call("GET", "/api/calendar")) if e["date"] == date]
        return sorted(rows, key=lambda e: ((e.get("multi") or {}).get("leg") or 0, e["id"]))


@pytest.fixture
def tri(server):
    return Tri(server)


def calendar(browser, tri, width, locale="en-US", ready=".fc-event[data-entry]"):
    p = open_page(browser, tri.server, CAL, ready, width, locale=locale)
    p.dom_quiet("#calendar")
    return p


def open_entry(p, entry):
    """A session's chip: of a multisport session (its first leg's id), beside the legs' lines."""
    chip = p.page.locator(f'.fc-event[data-entry="{entry}"]')
    whole = chip.locator(".chip-whole")
    (whole if whole.count() else chip).click()
    p.page.wait_for_selector(EDITOR)


def undo(p):
    """One Ctrl+Z outside a text field."""
    p.page.locator("body").click(position={"x": 5, "y": 5})
    p.page.keyboard.press("Control+z")


def wait_until(p, check, timeout=15000):
    """Until the server says so (a write on its way)."""
    for _ in range(timeout // 100):
        if check():
            return
        p.page.wait_for_timeout(100)
    raise AssertionError("never true on the server")


def choose(p, name):
    """The editor's workout, by its name."""
    p.page.locator(f'{EDITOR} [data-field="workout"] select').select_option(label=name)


def chosen(p):
    return p.js("() => document.querySelector('dialog[open] [data-field=workout] select').selectedOptions[0].textContent")


def closed(p):
    expect(p.page.locator("dialog[open]")).to_have_count(0)


def fits(p):
    p.no_sideways_scroll()
    box = p.page.locator("dialog[open] > .body")
    if box.count():
        assert p.js("() => { const b = document.querySelector('dialog[open] > .body'); return b.scrollWidth <= b.clientWidth + 1; }")


# ----------------------------------------------------------------------------- one sport that can be a leg
@pytest.mark.parametrize("width", WIDTHS)
def test_one_sport_that_can_be_a_leg_shows_nothing_of_it(browser, server, width):
    profile = ok(server.call("GET", "/api/profile"))
    ok(server.call("PUT", "/api/profile", {**profile, "sports": ["run", "strength"]}))
    p = open_page(browser, server, CAL, ".fc-event[data-entry]", width)
    try:
        p.page.locator(".fc-event[data-entry]").last.click()
        p.page.wait_for_selector(EDITOR)
        for selector in (STRIP, THEN, MENU, "dialog[open] .legs-strip", 'dialog[open] [data-action="delete-more"]'):
            assert p.page.locator(selector).count() == 0, selector
        p.page.keyboard.press("Escape")
        closed(p)
        assert p.page.locator(CHIP).count() == 0
        assert p.errors == []
    finally:
        p.close()


# ----------------------------------------------------------------------------- a brick in clicks
@pytest.mark.parametrize("width", WIDTHS)
def test_a_brick_in_clicks(browser, tri, width):
    ride = tri.add(tri.ride)
    p = calendar(browser, tri, width)
    try:
        open_entry(p, ride)
        expect(p.page.locator(LEG)).to_have_count(0)                  # a session on its own: only "+ Then…"
        expect(p.page.locator(THEN)).to_be_visible()
        shot(p, f"editor-plain-{width}")
        p.page.click(THEN)
        expect(p.page.locator(LEG)).to_have_count(2)
        expect(p.page.locator(f'{LEG}[aria-current="true"]')).to_contain_text("2")
        expect(p.page.locator(f"{EDITOR} input[type=date]")).to_be_disabled()
        assert chosen(p) in _run_names(tri)                           # after a ride comes a run
        assert [e["id"] for e in tri.entries()] == [ride]             # nothing written yet
        choose(p, "Easy run")
        km = p.page.locator(f'{EDITOR} [data-field="km"] input')
        km.fill("5")
        expect(p.page.locator('dialog[open] [data-role="legs-total"]')).to_contain_text("~")
        fits(p)
        shot(p, f"editor-then-{width}")
        p.page.click(SAVE)                                            # right after typing: both
        closed(p)
        legs = tri.entries()
        assert [e["id"] for e in legs][0] == ride and len(legs) == 2
        assert [e["multi"]["leg"] for e in legs] == [1, 2] and legs[0]["multi"]["id"] == legs[1]["multi"]["id"]
        assert legs[1]["km"] == 5 and legs[1]["workout"] == tri.run
        chip = p.page.locator(CHIP)
        expect(chip).to_have_count(1)
        expect(chip.locator(".chip-leg")).to_have_count(2)
        expect(chip.locator(".chip-name")).to_have_text("Brick")
        expect(chip.locator(".chip-whole .km")).to_contain_text("~")
        assert chip.get_attribute("data-multisport") == ""
        p.dom_quiet("#calendar")
        fits(p)
        shot(p, f"calendar-brick-{width}")
        undo(p)                                                       # one step: the run goes, the ride is plain again
        wait_until(p, lambda: len(tri.entries()) == 1)
        assert not tri.entries()[0].get("multi")
        expect(p.page.locator(CHIP)).to_have_count(0)
        assert p.errors == []
    finally:
        p.close()


def _run_names(tri):
    return [w["name"] for w in ok(tri.server.call("GET", "/api/workouts")) if w.get("sport", "run") == "run"]


def test_then_cancelled_leaves_the_first_one_plain(browser, tri):
    p = calendar(browser, tri, 1920, ready=".fc-daygrid-day")
    try:
        p.page.locator(f'.fc-daygrid-day[data-date="{SAT}"] .fc-daygrid-day-frame').click(position={"x": 30, "y": 60})
        p.page.wait_for_selector(EDITOR)
        choose(p, "Endurance")
        p.page.click(THEN)                                            # a new session is saved first
        expect(p.page.locator(LEG)).to_have_count(2)
        p.page.click('dialog[open] footer [data-action="cancel"]')
        closed(p)
        rows = tri.entries()
        assert len(rows) == 1 and rows[0]["workout"] == tri.ride and not rows[0].get("multi")
        assert p.errors == []
    finally:
        p.close()


# ----------------------------------------------------------------------------- switching, gaps, unsaved
@pytest.mark.parametrize("width", WIDTHS)
def test_switching_legs_saves_and_a_bad_one_stays(browser, tri, width):
    ride, run = tri.brick()
    p = calendar(browser, tri, width)
    try:
        open_entry(p, ride)
        expect(p.page.locator(LEG)).to_have_count(2)
        gap = p.page.locator("dialog[open] input.leg-gap")
        gap.fill("x")
        p.page.click(f'{LEG}[data-leg="2"]')
        expect(p.page.locator("dialog[open] .legs-error")).to_be_visible()
        expect(p.page.locator(f'{LEG}[aria-current="true"]')).to_have_attribute("data-leg", "1")
        gap.fill("1:30")
        note = p.page.locator(f'{EDITOR} [data-field="note"] textarea')
        note.fill("Steady")
        p.page.click(f'{LEG}[data-leg="2"]')                          # right after typing: saved, then the other leg
        expect(p.page.locator(f'{LEG}[aria-current="true"]')).to_have_attribute("data-leg", "2")
        a, b = tri.entries()
        assert a["note"] == "Steady" and a["multi"]["gap"] == "1:30" and b["id"] == run
        expect(p.page.locator("dialog[open] input.leg-gap")).to_have_value("1:30")
        expect(p.page.locator(f'{EDITOR} [data-field="start"]')).to_be_hidden()      # the start is the first leg's
        km = p.page.locator(f'{EDITOR} [data-field="km"] input')
        km.fill("999")                                                # more than a run can be
        p.page.click(f'{LEG}[data-leg="1"]')
        expect(km).to_be_focused()                                    # as a Save: the focus goes back to it
        expect(p.page.locator(f'{LEG}[aria-current="true"]')).to_have_attribute("data-leg", "2")
        assert tri.entries()[1]["km"] == 5
        km.fill("6")
        p.page.click(f'{LEG}[data-leg="1"]')
        expect(p.page.locator(f'{LEG}[aria-current="true"]')).to_have_attribute("data-leg", "1")
        assert tri.entries()[1]["km"] == 6
        fits(p)
        shot(p, f"editor-brick-{width}")
        assert p.errors == []
    finally:
        p.close()


def test_esc_and_close_ask_once_when_something_is_unsaved(browser, tri):
    ride, _ = tri.brick()
    alone = tri.add(tri.ride, FRI)
    p = calendar(browser, tri, 1920)
    try:
        open_entry(p, ride)
        p.page.keyboard.press("Escape")                               # nothing changed: closes
        closed(p)
        open_entry(p, ride)
        note = p.page.locator(f'{EDITOR} [data-field="note"] textarea')
        note.fill("Windy")
        p.page.keyboard.press("Escape")
        ask = p.page.locator("dialog[open]").last
        expect(p.page.locator("dialog[open]")).to_have_count(2)
        expect(ask).to_contain_text("Close without saving your changes?")
        shot(p, "editor-discard-1920")
        ask.locator('[data-action="false"]').click()
        expect(p.page.locator("dialog[open]")).to_have_count(1)
        expect(note).to_have_value("Windy")
        p.page.locator("dialog[open] header .close").click()
        expect(p.page.locator("dialog[open]")).to_have_count(2)
        p.page.locator("dialog[open]").last.locator('[data-action="true"]').click()
        closed(p)
        assert not tri.entries()[0].get("note")
        # a session on its own asks too
        open_entry(p, alone)
        p.page.locator(f'{EDITOR} [data-field="note"] textarea').fill("Gone")
        p.page.keyboard.press("Escape")
        p.page.locator("dialog[open]").last.locator('[data-action="true"]').click()
        closed(p)
        assert p.errors == []
    finally:
        p.close()


# ----------------------------------------------------------------------------- the menu
def menu(p, action, name=None):
    p.page.click(MENU)
    p.js("document.querySelector('dialog[open]').dataset.before = '1'")
    item = p.page.locator(f'dialog[open] .menu [data-action="{action}"]')
    (item.filter(has_text=name) if name else item).first.click()


def settled(p, legs):
    """The editor open again (a new dialog, however long the save took), with this many legs."""
    expect(p.page.locator("dialog[data-before]")).to_have_count(0)
    expect(p.page.locator(LEG)).to_have_count(legs)
    p.page.wait_for_timeout(200)


@pytest.mark.parametrize("width", WIDTHS)
def test_join_order_name_transitions_separate_each_one_undo(browser, tri, width):
    run = tri.add(tri.run)
    ride = tri.add(tri.ride)
    p = calendar(browser, tri, width)
    order = lambda: [e["id"] for e in tri.entries() if e.get("multi")]  # noqa: E731
    try:
        open_entry(p, run)
        p.page.click(MENU)
        expect(p.page.locator('dialog[open] .menu [role="menuitem"]').first).to_be_focused()
        shot(p, f"editor-join-menu-{width}")
        p.page.keyboard.press("Escape")                               # closes the menu, not the editor
        expect(p.page.locator("dialog[open] .menu")).to_have_count(0)
        expect(p.page.locator(EDITOR)).to_be_visible()
        menu(p, "legs-join", "Endurance")
        settled(p, 2)
        assert order() == [ride, run]                                 # the usual order: ride, then run
        expect(p.page.locator(f'{LEG}[aria-current="true"]')).to_have_attribute("data-leg", "2")
        menu(p, "legs-left")
        wait_until(p, lambda: order() == [run, ride])
        settled(p, 2)
        menu(p, "legs-name")
        p.page.locator("dialog[open]").last.locator("input").fill("Race rehearsal")
        shot(p, f"editor-name-{width}")
        p.page.keyboard.press("Enter")
        wait_until(p, lambda: tri.entries()[0]["multi"].get("name") == "Race rehearsal")
        settled(p, 2)
        menu(p, "legs-transitions")
        wait_until(p, lambda: tri.entries()[0]["multi"].get("transitions") is False)
        settled(p, 2)
        p.page.click(MENU)
        expect(p.page.locator('dialog[open] .menu [data-action="legs-transitions"]')).to_have_attribute("aria-checked", "false")
        fits(p)
        shot(p, f"editor-menu-{width}")
        p.page.keyboard.press("Escape")
        menu(p, "legs-separate")
        wait_until(p, lambda: order() == [])
        settled(p, 0)
        p.page.click('dialog[open] footer [data-action="cancel"]')
        closed(p)
        for check in (lambda: order() == [run, ride],                              # separate
                      lambda: tri.entries()[0]["multi"].get("transitions") is None,  # transitions
                      lambda: not tri.entries()[0]["multi"].get("name"),            # name
                      lambda: order() == [ride, run],                              # move
                      lambda: order() == []):                                      # join
            undo(p)
            wait_until(p, check)
        assert len(tri.entries()) == 2 and p.errors == []
    finally:
        p.close()


def test_delete_a_leg_or_all_of_them(browser, tri):
    swim, ride, run = tri.add(tri.pool), tri.add(tri.ride), tri.add(tri.run)
    tri.join(swim, ride, run, gaps=("2:00", "1:00"))
    p = calendar(browser, tri, 1920)
    try:
        expect(p.page.locator(f"{CHIP} .chip-name")).to_have_text("Triathlon")
        open_entry(p, swim)
        p.page.click('dialog[open] footer [data-action="delete"]')        # the open leg
        p.page.locator("dialog[open]").last.locator('[data-action="true"]').click()
        closed(p)
        assert [e["id"] for e in tri.entries()] == [ride, run]
        expect(p.page.locator(f"{CHIP} .chip-name")).to_have_text("Brick")
        open_entry(p, ride)
        p.page.click('dialog[open] [data-action="delete-more"]')
        shot(p, "editor-delete-menu-1920")
        p.page.click('dialog[open] .menu [data-action="delete-all"]')
        expect(p.page.locator("dialog[open]").last).to_contain_text("Delete the brick (2 sessions)?")
        shot(p, "editor-delete-all-1920")
        p.page.locator("dialog[open]").last.locator('[data-action="true"]').click()
        closed(p)
        assert tri.entries() == []
        assert p.errors == []
    finally:
        p.close()


# ----------------------------------------------------------------------------- the one chip
@pytest.mark.parametrize("width", WIDTHS)
def test_the_chip_opens_drags_and_deletes_as_one(browser, tri, width):
    ride, run = tri.brick()
    p = calendar(browser, tri, width)
    try:
        chip = p.page.locator(CHIP)
        chip.locator(f'.chip-leg[data-leg="{run}"]').click()          # a leg's line opens that leg
        p.page.wait_for_selector(EDITOR)
        expect(p.page.locator(f'{LEG}[aria-current="true"]')).to_have_attribute("data-entry", run)
        p.page.keyboard.press("Escape")
        closed(p)
        chip.locator(".chip-whole").click()                           # elsewhere: the first
        expect(p.page.locator(f'{LEG}[aria-current="true"]')).to_have_attribute("data-entry", ride)
        p.page.keyboard.press("Escape")
        closed(p)
        p.keep_toasts()
        box = settled_box(chip)
        to = settled_box(p.page.locator(f'.fc-daygrid-day[data-date="{FRI}"]'))
        p.page.mouse.move(box["x"] + box["width"] / 2, box["y"] + 6)
        p.page.mouse.down()
        p.page.mouse.move(to["x"] + to["width"] / 2, to["y"] + 40, steps=12)
        p.page.mouse.up()
        wait_until(p, lambda: len(tri.entries(FRI)) == 2)
        assert tri.entries(SAT) == []
        undo(p)
        wait_until(p, lambda: len(tri.entries(SAT)) == 2)
        expect(p.page.locator(f'.fc-daygrid-day[data-date="{SAT}"] {CHIP}')).to_have_count(1)
        p.dom_quiet("#calendar")
        chip = p.page.locator(CHIP)
        chip.focus()
        p.page.keyboard.press("Alt+ArrowLeft")                        # the keyboard moves the whole too
        wait_until(p, lambda: len(tri.entries(FRI)) == 2)
        assert tri.entries(SAT) == []
        undo(p)
        wait_until(p, lambda: len(tri.entries(SAT)) == 2)
        expect(p.page.locator(f'.fc-daygrid-day[data-date="{SAT}"] {CHIP}')).to_have_count(1)
        p.dom_quiet("#calendar")
        chip = p.page.locator(CHIP)
        chip.focus()
        p.page.keyboard.press("Control+c")
        p.page.locator(f'.fc-daygrid-day[data-date="{FRI}"]').hover()
        p.page.keyboard.press("Control+v")
        wait_until(p, lambda: len(tri.entries(FRI)) == 2)
        copies = tri.entries(FRI)
        assert copies[0]["multi"]["id"] == copies[1]["multi"]["id"] != tri.entries(SAT)[0]["multi"]["id"]
        p.dom_quiet("#calendar")
        expect(p.page.locator(CHIP)).to_have_count(2)
        p.page.locator(".fc-timeGridWeek-button, .fc-dayGridWeek-button, [data-view='week'], button:text-is('Week')").first.click()
        expect(p.page.locator(f"{CHIP} .chip-leg").first).to_be_visible()
        p.dom_quiet("#calendar")
        fits(p)
        shot(p, f"calendar-week-{width}")
        p.page.locator("button:text-is('Month')").first.click()
        p.dom_quiet("#calendar")
        p.page.locator(f'.fc-event.chip.legs[data-entry="{ride}"]').focus()
        p.page.keyboard.press("Delete")
        ask = p.page.locator("dialog[open]")
        expect(ask).to_contain_text("Delete the brick (2 sessions)?")
        ask.locator('[data-action="true"]').click()
        wait_until(p, lambda: tri.entries(SAT) == [])
        assert len(tri.entries(FRI)) == 2 and p.errors == []
    finally:
        p.close()


@pytest.mark.parametrize("width", WIDTHS)
def test_french_calendar_week_and_editor(browser, tri, width):
    swim, ride, run = tri.add(tri.pool, TODAY), tri.add(tri.ride, TODAY), tri.add(tri.run, TODAY)
    tri.join(swim, ride, run, date=TODAY, gaps=("2:00", "1:00"))
    tri.brick(SAT)
    p = calendar(browser, tri, width, locale="fr-CA")
    try:
        expect(p.page.locator(f"{CHIP} .chip-name").nth(1)).to_have_text("Enchaînement")
        p.page.wait_for_selector(".tw-multi-today article")
        fits(p)
        shot(p, f"fr-calendar-{width}")
        p.page.locator(f'.fc-event[data-entry="{swim}"] .chip-whole').click()
        p.page.wait_for_selector(EDITOR)
        expect(p.page.locator(LEG)).to_have_count(3)
        expect(p.page.locator(THEN)).to_have_text("+ Ensuite…")
        expect(p.page.locator('dialog[open] [data-role="legs-total"]')).to_contain_text("~")
        fits(p)
        shot(p, f"fr-editor-{width}")
        p.page.click(MENU)
        fits(p)
        shot(p, f"fr-editor-menu-{width}")
        p.page.keyboard.press("Escape")
        p.page.click(f'{LEG}[data-leg="2"]')
        expect(p.page.locator(f'{LEG}[aria-current="true"]')).to_have_attribute("data-leg", "2")
        fits(p)
        assert p.errors == []
    finally:
        p.close()


# ----------------------------------------------------------------------------- open water, the past
def test_open_water_says_nothing_is_sent_and_offers_the_rest(browser, tri):
    lake, ride = tri.add(tri.lake), tri.add(tri.ride)
    tri.join(lake, ride)
    p = calendar(browser, tri, 960)
    try:
        open_entry(p, lake)
        note = p.page.locator('dialog[open] [data-role="open-water"]')
        expect(note).to_contain_text("nothing is sent")
        fits(p)
        shot(p, "editor-open-water-960")
        note.locator('input[type="checkbox"]').check()
        expect(note).to_contain_text("sent without it")
        p.page.click(SAVE)
        closed(p)
        assert tri.entries()[0]["multi"]["send_rest"] is True
        assert p.errors == []
    finally:
        p.close()


def test_a_past_one_shows_its_legs_read_only(browser, tri, monkeypatch):
    with monkeypatch.context() as earlier:                             # joined before its day, then the day passes
        earlier.setattr(test_web_e2e_multisport, "NOW", dt.datetime(2026, 11, 1, 9, 30))
        ride, run = tri.brick("2026-11-02")
    p = calendar(browser, tri, 1920)
    try:
        open_entry_line = p.page.locator(f'{CHIP} .chip-leg[data-leg="{ride}"]')
        open_entry_line.click()
        p.page.wait_for_selector("dialog[open] .frozen-editor")
        expect(p.page.locator(LEG)).to_have_count(2)
        expect(p.page.locator(THEN)).to_have_count(0)
        expect(p.page.locator(MENU)).to_have_count(0)
        expect(p.page.locator("dialog[open] input.leg-gap")).to_have_count(0)
        shot(p, "editor-past-1920")
        p.page.click(f'{LEG}[data-leg="2"]')
        expect(p.page.locator(f'{LEG}[aria-current="true"]')).to_have_attribute("data-entry", run)
        assert p.errors == []
    finally:
        p.close()


# ----------------------------------------------------------------------------- This week, print, Sync
@pytest.mark.parametrize("width", WIDTHS)
def test_this_week_print_and_sync(browser, tri, width):
    tri.brick(SAT, gaps=("3:00",), race="du_sprint")                     # a race: the paper has each leg's targets
    p = calendar(browser, tri, width)
    try:
        row = p.page.locator(f'.tw-day[data-date="{SAT}"] .tw-multi')
        expect(row.locator(".tw-session")).to_have_count(2)
        expect(row.locator(".leg-arrow")).to_have_count(1)
        expect(row.locator(".chip.dirty")).to_have_count(1)           # one dot for the whole
        shot(p, f"this-week-{width}")
        sheet = p.js("""async () => {
            const m = await import('/views/print-plan.js');
            const el = await m.sheetFor('2026-11-02', '2026-11-08', { title: 'Week', subtitle: '', notes: true, totals: true, paper: 'letter', orientation: 'landscape' });
            document.body.appendChild(el); document.body.classList.add('printing-sheet');
            const li = el.querySelector('.ps-multi');
            return [li.querySelector('.ps-name').textContent, li.querySelectorAll('.ps-leg').length, li.querySelector('.ps-gap').textContent,
                    li.querySelectorAll('.ps-leg')[1].textContent];
        }""")
        assert sheet[:3] == ["Brick", 2, "T1 3:00"] and "HR" in sheet[3]
        p.page.emulate_media(media="print")
        shot(p, f"print-{width}")
        p.page.emulate_media(media="screen")
        p.js("() => { document.getElementById('print-sheet').remove(); document.body.classList.remove('printing-sheet'); }")
        p.go("#/sync")
        p.page.wait_for_selector('[data-role="pending"]')
        p.page.click('[data-role="dry-run"]')
        p.page.wait_for_selector('[data-role="dry-run-result"]')
        legs = p.page.locator('[data-role="dry-run-result"] [data-role="legs"]')
        expect(legs).to_have_count(1)
        expect(legs).to_contain_text("Brick: ")
        legs.scroll_into_view_if_needed()
        p.no_sideways_scroll()
        shot(p, f"sync-{width}")
        assert p.errors == []
    finally:
        p.close()


@pytest.mark.parametrize("width", WIDTHS)
def test_moved_on_garmin_is_one_row(browser, tri, width):
    ride, run = tri.brick(SAT)
    d = ok(tri.server.call("POST", "/api/garmin/dry-run", {"action": "push", "to": "2026-11-15"}))
    etag = ok(tri.server.call("GET", "/api/workspace"))["etag"]
    ok(tri.server.call("POST", "/api/garmin/push", {"dry_run_id": d["dry_run_id"]}, headers={"If-Match": etag}))
    item = tri.entries()[0]["garmin"]["calendar_item_id"]
    FakeGarmin.move_item(item, FRI)
    p = open_page(browser, tri.server, "#/sync?tab=pull", '[data-role="pull-check"]', width)
    try:
        p.page.click('[data-role="pull-check"]')
        p.page.wait_for_selector('[data-role="pull-result"]', timeout=30000)
        legs = p.page.locator('[data-role="pull-result"] [data-role="legs"]')
        expect(legs).to_have_count(1)
        expect(legs).to_contain_text("Brick: ")
        p.no_sideways_scroll()
        shot(p, f"pull-{width}")
        p.page.click('[data-role="pull-apply"]')
        p.page.wait_for_selector('[data-role="pull-outcome"]', timeout=30000)
        assert [e["id"] for e in tri.entries(FRI)] == [ride, run] and tri.entries(SAT) == []
        assert p.errors == []
    finally:
        p.close()


# ----------------------------------------------------------------------------- the plan builder
def _plan(tri):
    days = [{"id": "", "week": 1, "weekday": "Sat", "workout": tri.ride, "sport": "bike", "duration": "1:00"}]
    r = tri.server.call("POST", "/api/plans", {"id": "", "name": "Tri block", "sport": "run", "weeks": 2, "anchor": "start", "days": days})
    return ok(r)["id"]


def _days(tri, plan):
    return ok(tri.server.call("GET", f"/api/plans/{plan}"))["days"]


@pytest.mark.parametrize("width", WIDTHS)
def test_the_plan_grid_joins_moves_copies_and_deletes_as_one(browser, tri, width):
    plan = _plan(tri)
    p = open_page(browser, tri.server, f"#/plans/{plan}", ".planGrid [role='gridcell']", width)
    cell = lambda week, day: p.page.locator(f'.planGrid .cell[data-week="{week}"][data-weekday="{day}"]')  # noqa: E731
    try:
        cell(1, "Sat").dblclick()
        p.page.wait_for_selector(EDITOR)
        p.page.click(THEN)
        expect(p.page.locator(LEG)).to_have_count(2)
        choose(p, "Easy run")
        p.page.locator(f'{EDITOR} [data-field="km"] input').fill("5")
        p.page.click(SAVE)
        closed(p)
        expect(cell(1, "Sat").locator(".cell-legs .cell-leg")).to_have_count(2)
        fits(p)
        shot(p, f"plan-grid-{width}")
        cell(1, "Sat").locator(".cell-leg").nth(1).dblclick()            # a leg opens itself
        expect(p.page.locator(f'{LEG}[aria-current="true"]')).to_have_attribute("data-leg", "2")
        p.page.locator("dialog[open] input.leg-gap").fill("2:00")
        p.page.click(SAVE)
        closed(p)
        cell(1, "Sat").locator(".cell-legs").drag_to(cell(1, "Sun"))     # every leg moves
        expect(cell(1, "Sun").locator(".cell-leg")).to_have_count(2)
        expect(cell(1, "Sat").locator(".cell-day")).to_have_count(0)
        cell(1, "Sun").click()
        p.page.keyboard.press("Control+c")
        cell(2, "Sun").click()
        p.page.keyboard.press("Control+v")
        expect(cell(2, "Sun").locator(".cell-leg")).to_have_count(2)
        p.page.click('[data-action="final-race"]')                       # one flag for the block
        expect(cell(2, "Sun").locator(".race-tag")).to_have_count(1)
        p.page.click('[data-action="save-plan"]')
        wait_until(p, lambda: len(_days(tri, plan)) == 4)
        days = sorted(_days(tri, plan), key=lambda d: (d["week"], d["multi"]["leg"]))
        assert [(d["week"], d["weekday"], d["multi"]["leg"]) for d in days] == [(1, "Sun", 1), (1, "Sun", 2), (2, "Sun", 1), (2, "Sun", 2)]
        assert days[0]["multi"]["id"] != days[2]["multi"]["id"]
        assert days[0]["multi"]["gap"] == "2:00" and days[2]["race"] == "final" and not days[3].get("race")
        p.dom_quiet(".plan-builder")
        cell(2, "Sun").click()
        p.page.keyboard.press("Delete")
        ask = p.page.locator("dialog[open]")
        expect(ask).to_contain_text("Delete the brick (2 sessions)?")
        ask.locator('[data-action="true"]').click()
        expect(cell(2, "Sun").locator(".cell-day")).to_have_count(0)
        cell(1, "Sun").dblclick()
        menu(p, "legs-separate")
        settled(p, 0)
        p.page.click('dialog[open] footer [data-action="cancel"]')
        closed(p)
        expect(cell(1, "Sun").locator(".cell-day")).to_have_count(2)
        expect(cell(1, "Sun").locator(".cell-legs")).to_have_count(0)
        p.page.keyboard.press("Control+z")                               # the draft's undo: joined again
        expect(cell(1, "Sun").locator(".cell-legs")).to_have_count(1)
        assert p.errors == []
    finally:
        p.close()


def test_a_leg_changed_elsewhere_asks_and_the_gaps_typed_here_stay(browser, tri):
    """Changed elsewhere, for joined sessions: another window changes a transition while a leg is typed in."""
    ride, run = tri.brick(gaps=("1:00",))
    mid = tri.entries()[0]["multi"]["id"]
    p = calendar(browser, tri, 1920)
    gap = p.page.locator(f"{STRIP} .leg-gap")

    def reload_and_save():
        p.page.locator(SAVE).click()
        p.page.locator("dialog[open]", has_text="Changed elsewhere").last.locator("footer .btn.primary").click()
        p.page.locator("dialog[open] [data-role='changed-under']").wait_for()
        p.page.wait_for_timeout(300)

    def keep_mine(keys):
        p.page.locator(SAVE).click()
        ask = p.page.locator("dialog[open] [data-role='changed-ask']")
        ask.wait_for()
        assert {r.get_attribute("data-key") for r in ask.locator("li[data-key]").all()} == keys
        p.page.locator("dialog[open]").last.locator("[data-action='write']").click()
        p.page.wait_for_function("() => !document.querySelector('dialog[open]')")
    try:
        open_entry(p, ride)
        p.page.locator(LEG).nth(1).click()
        p.page.wait_for_function(f"() => document.querySelector('{LEG}[data-entry=\"{run}\"]')?.getAttribute('aria-current') === 'true'")
        p.page.locator(f"{EDITOR} [data-field='km'] input").fill("8")
        tri.join(ride, run, gaps=("3:00",), id=mid)                                  # the transition only: mine isn't touched
        reload_and_save()
        assert gap.input_value() == "3:00" and p.page.locator(f"{EDITOR} [data-field='km'] input").input_value() == "8"
        keep_mine({f"leg_{ride}.gap"})
        a, b = tri.entries()
        assert a["multi"]["gap"] == "3:00" and b["km"] == 8
        open_entry(p, ride)
        gap.fill("2:00")
        tri.join(ride, run, gaps=("4:00",), id=mid)
        reload_and_save()
        assert gap.input_value() == "2:00"                                   # typed here: it stays
        keep_mine({f"leg_{ride}.gap"})
        assert tri.entries()[0]["multi"]["gap"] == "2:00"
    finally:
        p.close()
