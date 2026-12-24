"""WP17 M7 D1 and D2 in a real browser: *Get from Garmin* beside the FTP, and the bike's max HR log (docs/
planned-vs-done.md#max-hr-log, #ftp-from-garmin). The server and the made-up athlete are those of
tests/test_web_e2e_bike.py, the rides are written straight into the activity cache, and Garmin is the fake one. Set
ALEX_SCREENSHOTS=<folder> for screenshots."""
import re

import pytest

pytest.importorskip("playwright.sync_api", reason="Playwright is not installed (test-only)")
pytest.importorskip("uvicorn", reason="uvicorn is not installed")

from playwright.sync_api import expect  # noqa: E402

from test_tools_fitness import series  # noqa: E402
from test_tools_fitness_api import put_cache  # noqa: E402
from test_web_e2e_bike import (FTP, TODAY, WIDTHS, FakeGarmin, box, commit, cycling, no_overflow, open_page,  # noqa: E402,F401
                               profile, put_profile, server, shot, wait_saved)
from test_wp17_bike_hr import HILL, SPIKE, THIN, effort  # noqa: E402

from alex import fitness  # noqa: E402

GET = '[data-action="get-garmin-ftp"]'
USE = '[data-action="use-garmin-ftp"]'
OFFER = '[data-role="garmin-offer"]'
LOG = '[data-action="bike-max-hr-log"]'
MAXHR = '[data-role="maxhr"]'


def garmin_ftp(watts):
    FakeGarmin.ESTIMATES = {"power_zones": {"sport": "CYCLING", "functionalThresholdPower": watts, "zone1Floor": 0.0}}


def bike_page(browser, server, width=1920, **kw):
    return open_page(browser, server, "#/profile?tab=bike", GET, width, **kw)


def undo(p):
    p.page.locator("h1").first.click()
    p.page.keyboard.press("Control+z")


# ----------------------------------------------------------------------------- Get from Garmin
@pytest.mark.parametrize("width", WIDTHS)
def test_garmins_ftp_is_shown_beside_mine_and_saved_on_a_second_click(browser, server, width):
    cycling(server, rides=False)
    put_profile(server, sources={"bike.ftp": {"method": "test_20min", "date": "2026-11-02"}})
    garmin_ftp(263.0)
    p = bike_page(browser, server, width)
    try:
        FakeGarmin.CALLS.clear()
        p.page.locator(GET).click()
        offer = p.page.locator(OFFER)
        expect(offer).to_contain_text("Garmin has 263 W. Yours: 250 W (20-minute test · Nov 2).")
        expect(offer).to_contain_text("typed in Garmin Connect or one your device worked out")
        no_overflow(p)
        shot(p, f"garmin-ftp-{width}")
        assert profile(server)["bike"]["ftp"] == FTP                      # nothing until the second click
        p.page.locator(USE).click()
        wait_saved(p, lambda: profile(server)["bike"]["ftp"] == 263)
        assert profile(server)["sources"]["bike.ftp"] == {"method": "garmin", "date": TODAY}
        expect(box(p, "bike.ftp")).to_have_value("263")
        expect(offer).to_have_count(0)
        expect(p.page.locator('[data-role="ftp-source"]')).to_have_text("from Garmin, read Nov 4")
        expect(p.page.locator(GET)).to_be_focused()
        shot(p, f"garmin-ftp-saved-{width}")
        assert {k: n for k, n in FakeGarmin.CALLS.items() if n} == {"get_power_zones_for_sport": 1}
        undo(p)
        wait_saved(p, lambda: profile(server)["bike"]["ftp"] == FTP)
        expect(p.page.locator('[data-role="ftp-source"]')).to_contain_text("20-minute test")
        p.page.locator(GET).click()                                       # typed by hand meanwhile: the line follows
        commit(box(p, "bike.ftp"), "255")
        expect(offer).to_contain_text("Yours: 255 W.")
        p.page.locator('[data-action="keep-ftp"]').click()
        expect(offer).to_have_count(0)
        wait_saved(p, lambda: profile(server)["bike"]["ftp"] == 255)
        assert "bike.ftp" not in (profile(server).get("sources") or {})
        assert p.errors == []
    finally:
        p.close()


def test_the_same_none_out_of_range_and_an_error(browser, server):
    cycling(server, ftp=None, rides=False)
    p = bike_page(browser, server, 960)
    try:
        page = p.page
        page.locator(GET).click()
        expect(page.locator('[data-role="garmin-none"]')).to_have_text("Garmin has no cycling FTP for this account.")
        garmin_ftp(700)
        page.locator(GET).click()
        expect(page.locator('[data-role="garmin-none"]')).to_have_text(
            "Garmin answered 700 W, outside 50 to 600 W. Nothing was changed.")
        garmin_ftp(250)
        page.locator(GET).click()
        expect(page.locator(OFFER)).to_contain_text("Garmin has 250 W.")
        expect(page.locator(OFFER)).not_to_contain_text("Yours")
        expect(page.locator('[data-action="keep-ftp"]')).to_have_text("Close")
        commit(box(p, "bike.ftp"), "250")
        expect(page.locator('[data-role="garmin-same"]')).to_have_text("Garmin has the same FTP: 250 W.")
        FakeGarmin.fail_at("get_power_zones_for_sport", 1)
        page.locator(GET).click()
        expect(page.locator(".toast", has_text="too many requests")).to_be_visible()
        expect(page.locator(GET)).to_be_enabled()
        expect(page.locator(GET)).to_have_text("Get from Garmin")
        expect(page.locator('[data-role="garmin-same"]')).to_have_count(0)
    finally:
        p.close()


# ----------------------------------------------------------------------------- the max HR log
def rides(server, best=184):
    fitness.reset()
    put_cache(server.folder, [
        (HILL, "2026-10-26", "cycling", effort(best), {}, {"name": "Hill repeats"}),
        (SPIKE, "2026-10-20", "cycling", series(1200, speed=8.0, hr=lambda i: 206 if 600 <= i < 620 else 140), {}, {"name": "Long ride"}),
        (THIN, "2026-10-12", "cycling", None, {}, {"max_hr": 183, "avg_hr": 150, "name": "Commute"}),
        (7100, "2026-10-25", "running", series(1200, hr=lambda i: 175), {}, {"name": "A run"})],
        read_at="2026-11-04T08:00:00")


def open_log(p):
    p.page.locator(LOG).click()
    p.page.wait_for_selector(f"{MAXHR} [data-role='headline']")
    return p.page.locator("dialog[open]").last


@pytest.mark.parametrize("width", WIDTHS)
def test_the_log_sets_the_bikes_max_only(browser, server, width):
    cycling(server, max_hr=190)
    put_profile(server, bike={"ftp": FTP, "hr": {"max": 181}})
    rides(server)
    p = bike_page(browser, server, width)
    try:
        d = open_log(p)
        expect(d.locator("h2")).to_have_text("Max HR log: bike")
        expect(d.locator('[data-role="headline"]')).to_contain_text("184 bpm")
        expect(d.locator('[data-role="profile-value"]')).to_have_text("Bike max in use: 181 bpm, typed")
        expect(d.locator("tbody tr")).to_have_count(3)                    # no run
        expect(d.locator(f'tr[data-activity="{SPIKE}"]')).to_contain_text("Jumped")
        expect(d.locator(f'tr[data-activity="{THIN}"]')).to_contain_text("No detail: not checked")
        expect(d.locator('[data-role="howto"]')).to_have_count(0)
        assert not re.search(r"\bruns?\b", d.inner_text())
        assert d.evaluate("e => e.scrollWidth <= e.clientWidth + 1 && e.getBoundingClientRect().right <= innerWidth")
        shot(p, f"bike-maxhr-{width}")
        d.locator('[data-action="use-max-hr"]').click()
        ask = p.page.locator("dialog[open]").last
        expect(ask.locator("h2")).to_have_text("Use 184 bpm as bike max HR?")
        expect(ask).to_contain_text("The shared max HR doesn't change.")
        expect(ask.locator('[data-role="use-impact"]')).to_contain_text(re.compile("future ride"))
        shot(p, f"bike-maxhr-use-{width}")
        ask.locator("[data-action='true']").click()
        wait_saved(p, lambda: profile(server)["bike"]["hr"]["max"] == 184)
        got = profile(server)
        assert got["hr"]["max"] == 190 and got["sources"]["bike.hr.max"] == {"method": "max_hr_log", "date": "2026-10-26"}
        expect(p.page.locator("dialog[open]")).to_have_count(0)
        expect(box(p, "bike.hr.max")).to_have_value("184")
        undo(p)
        wait_saved(p, lambda: profile(server)["bike"]["hr"]["max"] == 181)
        assert not any(FakeGarmin.CALLS.values()) and p.errors == []
    finally:
        p.close()


@pytest.mark.parametrize("width", WIDTHS)
def test_below_the_shared_max_it_only_says_so(browser, server, width):
    cycling(server, max_hr=190, rides=False)
    rides(server)
    p = bike_page(browser, server, width)
    try:
        d = open_log(p)
        expect(d.locator('[data-role="shared-max"]')).to_have_text(
            "Rides use your shared max, 190. The highest on a ride is 184. If that was an all-out effort, you can type it as your bike max.")
        expect(d.locator('[data-role="profile-value"]')).to_have_text("Shared max in use: 190 bpm, typed")
        expect(d.locator('[data-action="use-max-hr"], [data-action="use-row"]')).to_have_count(0)
        shot(p, f"bike-maxhr-shared-{width}")
        d.locator(f'tr[data-activity="{SPIKE}"] [data-action="mark-real"]').click()       # a mark works on a ride
        expect(d.locator('[data-action="use-max-hr"]')).to_have_text("Use 206 bpm as bike max HR…")
        assert p.errors == []
    finally:
        p.close()


def test_from_a_date_it_is_the_bikes_planned_change(browser, server):
    cycling(server, max_hr=181, rides=False)
    rides(server)
    p = bike_page(browser, server)
    try:
        d = open_log(p)
        d.locator('[data-action="use-max-hr"]').click()
        ask = p.page.locator("dialog[open]").last
        ask.locator(".seg label", has_text="A date").click()
        ask.locator("[data-action='true']").click()
        wait_saved(p, lambda: profile(server).get("history"))
        (change,) = profile(server)["history"]
        assert change["from"] == "2026-11-05" and change["bike"]["hr"]["max"] == 184
        assert not (profile(server)["bike"].get("hr") or {}).get("max")
        assert p.errors == []
    finally:
        p.close()


def test_no_ride_in_the_period(browser, server):
    cycling(server, rides=False)
    fitness.reset()
    put_cache(server.folder, [(7100, "2026-10-25", "running", series(1200, hr=lambda i: 175), {}, {})], read_at="2026-11-04T08:00:00")
    p = bike_page(browser, server)
    try:
        expect(open_log(p).locator('[data-role="empty"]')).to_have_text("No ride in this period.")
        assert p.errors == []
    finally:
        p.close()


def test_an_athlete_who_only_rides_has_no_running_log(browser, server):
    cycling(server, rides=False, sports=("bike",))
    rides(server)
    p = open_page(browser, server, "#/profile", LOG, 1920)
    try:
        expect(p.page.locator('[data-action="max-hr-seen"]')).to_have_count(0)
        open_log(p)
        assert p.errors == []
    finally:
        p.close()


@pytest.mark.parametrize("width", WIDTHS)
def test_french(browser, server, width):
    cycling(server, max_hr=190, rides=False)
    rides(server)
    garmin_ftp(263)
    p = bike_page(browser, server, width, locale="fr-CA")
    try:
        expect(p.page.locator(GET)).to_have_text("Obtenir de Garmin")
        p.page.locator(GET).click()
        expect(p.page.locator(OFFER)).to_contain_text("Garmin a 263 W. Le vôtre : 250 W.")
        expect(p.page.locator(USE)).to_have_text("Utiliser ce FTP")
        no_overflow(p)
        shot(p, f"fr-garmin-ftp-{width}")
        d = open_log(p)
        expect(d.locator("h2")).to_have_text("FC max observée : vélo")
        expect(d.locator('[data-role="shared-max"]')).to_contain_text("FC max partagée, 190")
        assert not re.search(r"\b(bike|tools|profile)\.[a-z_]+\.[a-z_]+", d.inner_text())
        shot(p, f"fr-bike-maxhr-{width}")
        assert p.errors == []
    finally:
        p.close()
