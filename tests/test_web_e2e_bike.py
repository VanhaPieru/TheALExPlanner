"""WP17 M5: the cycling screens (docs/user-guide.md#strength-bike-swim, docs/sports/bike.md,
docs/sports/README.md#in-the-browser), in a real browser against the fake Garmin (tests/fakes.py). Skipped like
tests/test_web_e2e.py when Playwright, Chromium or uvicorn are missing; the server's clock and the browser's are fixed
at Nov 4, 2026. The athlete and the plan are made up (FTP 250, LTHR 160): a new workspace, filled through the API.

Checked, at 1920 and 960 px, French included: enabling cycling; its Profile tab with nothing, with heart rate only and
with an FTP; the FTP from a test; a zone edited without losing its power; a dated FTP that shares its date with run
paces; a set with a cadence and over-unders; a workout with a repeat of a set; a ride day in time and in km; quick add;
the example rides; a done ride; a week with running, strength and cycling on the calendar, This week, the plan grid and
the print sheet. Set ALEX_SCREENSHOTS=<folder> to save pictures.
"""
import datetime as dt
import json
import os
import re
from pathlib import Path

import pytest

pytest.importorskip("playwright.sync_api", reason="Playwright is not installed (test-only)")
pytest.importorskip("uvicorn", reason="uvicorn is not installed")

from playwright.sync_api import expect  # noqa: E402

import fakes  # noqa: E402
from test_web_e2e import Page, Server  # noqa: E402  (the browser fixture is conftest's, one per run)
from test_wp17_strength import EXERCISES, lines_a, workout  # noqa: E402

FakeGarmin = fakes.install()

from alex import garmin as G  # noqa: E402
from alex import garmin_sync as GS  # noqa: E402
from alex import garmin_tools  # noqa: E402

ROOT = Path(__file__).resolve().parent.parent
NOW = dt.datetime(2026, 11, 4, 9, 30, 0)
TODAY = "2026-11-04"
WIDTHS = [1920, 960]
FTP, LTHR = 250, 160


@pytest.fixture
def server(tmp_path, monkeypatch):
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
    folder.mkdir()
    srv = Server(folder, tmp_path / "cfg", clock=lambda: NOW)
    ok(srv.call("POST", "/api/setup/data-folder", {"path": str(folder), "create_workspace": True, "workspace_name": "Demo"}))
    yield srv
    srv.stop()
    FakeGarmin.reset()
    GS.reset()


def ok(r, *codes):
    assert r.status_code in (codes or (200, 201)), r.text
    return r.json()


# ----------------------------------------------------------------------------- the made-up athlete
def profile(server):
    return ok(server.call("GET", "/api/profile"))


def put_profile(server, **changes):
    return ok(server.call("PUT", "/api/profile", {**profile(server), **changes}))


def import_example(server, name):
    file = json.loads((ROOT / "examples" / name).read_text(encoding="utf-8"))
    ok(server.call("POST", "/api/exchange/import", {"file": file, "decisions": [], "apply": True}))


def cycling(server, ftp=FTP, lthr=LTHR, max_hr=188, rides=True, sports=("run", "bike")):
    """Cycling beside running, the shared heart rate, the bike's FTP and the example rides."""
    put_profile(server, sports=list(sports))
    put_profile(server, hr={"max": max_hr, "rest": None, "lthr": lthr}, **({"bike": {"ftp": ftp}} if ftp else {}))
    if rides:
        import_example(server, "starter-bike.alex.json")


def session(server, date, workout_id, sport="bike", **size):
    return ok(server.call("POST", "/api/calendar", {"id": "", "date": date, "sport": sport, "workout": workout_id, **size}))["id"]


def by_id(server, path, item_id):
    return next(x for x in ok(server.call("GET", path)) if x.get("id", x.get("key")) == item_id)


def zone(server, key):
    return next(r["zone"] for r in ok(server.call("GET", "/api/zones")) if r["zone"]["key"] == key)


def run_paces(server):
    """Made-up paces for every pace key of running."""
    info = next(x for x in ok(server.call("GET", "/api/sports"))["sports"] if x["sport"] == "run")
    put_profile(server, run={**(profile(server).get("run") or {}), "paces": {k: "5:30" for k in info["profile_pace_keys"]}})


# ----------------------------------------------------------------------------- the page
def open_page(browser, server, hash_, ready, width, locale="en-US", scheme="light"):
    p = Page(browser, server, width=width, height=1200, now=NOW.isoformat(), locale=locale, scheme=scheme)
    p.go(hash_)
    p.page.wait_for_selector(ready, timeout=20000)
    return p


def shot(p, name):
    out = os.environ.get("ALEX_SCREENSHOTS")
    if out:
        Path(out).mkdir(parents=True, exist_ok=True)
        p.page.wait_for_timeout(400)
        p.page.screenshot(path=str(Path(out) / f"{name}.png"), full_page=True)
        dark = Path(out) / f"{name}-dark.png"
        p.page.emulate_media(color_scheme="dark")
        p.page.wait_for_timeout(200)
        p.page.screenshot(path=str(dark), full_page=True)
        p.page.emulate_media(color_scheme="light")


def no_overflow(p):
    """Nothing wider than the window (the desktop widths the app is made for)."""
    assert p.js("() => document.documentElement.scrollWidth <= document.documentElement.clientWidth")


def box(p, path):
    return p.page.locator(f'[data-field="{path}"] input').first


def commit(locator, value):
    locator.fill(str(value))
    locator.press("Tab")


def wait_saved(p, check):
    """The page's write has reached the server (its own requests run while this waits)."""
    for _ in range(100):
        if check():
            return
        p.page.wait_for_timeout(100)
    assert check()


BIKE_TAB = '.tabs a[data-tab="bike"]'
FROM_TEST = '[data-action="from-test"]'
SAVE = '[data-action="save"]'


# ----------------------------------------------------------------------------- Profile
@pytest.mark.parametrize("width", WIDTHS)
def test_enabling_cycling_gives_its_tab_and_heart_rate_alone_is_enough(browser, server, width):
    put_profile(server, hr={"max": None, "rest": None, "lthr": None})
    p = open_page(browser, server, "#/profile", "#profile-sports", width)
    try:
        assert p.page.locator(BIKE_TAB).count() == 0
        p.page.locator("#profile-sports label", has_text="Bike").click()
        expect(p.page.locator(BIKE_TAB)).to_be_visible()
        p.page.locator(BIKE_TAB).click()
        p.page.wait_for_selector('[data-field="bike.ftp"]')
        warn = p.page.locator('[data-role="bike-none"]')
        expect(warn).to_contain_text("Bike zones have no target yet")
        expect(p.page.locator('[data-role="send-as"] input')).to_have_count(0)
        expect(p.page.locator("#zones")).to_contain_text("Sweet spot")
        for gone in ("race", "Assumed pace", "Estimate paces"):
            assert gone not in p.page.locator(".page").inner_text()
        no_overflow(p)
        shot(p, f"profile-nothing-{width}")

        # heart rate only: what is sent is said, the power-only zones say why they have no target
        commit(box(p, "bike.hr.lthr"), LTHR)
        wait_saved(p, lambda: (profile(server).get("bike") or {}).get("hr", {}).get("lthr") == LTHR)
        expect(p.page.locator('[data-role="sent-line"]')).to_have_text("Heart rate is sent: no FTP yet.")
        expect(warn).to_be_empty()
        expect(p.page.locator("#zones")).to_contain_text("no target without an FTP")
        no_overflow(p)
        shot(p, f"profile-hr-only-{width}")

        # an FTP: watts, and the choice of what is sent
        commit(box(p, "bike.ftp"), FTP)
        wait_saved(p, lambda: (profile(server).get("bike") or {}).get("ftp") == FTP)
        expect(p.page.locator('[data-role="send-as"] input')).to_have_count(2)
        expect(p.page.locator("#zones")).to_contain_text("220–235 W")
        no_overflow(p)
        shot(p, f"profile-ftp-{width}")

        # emptied again: it goes, and heart rate is sent
        commit(box(p, "bike.ftp"), "")
        wait_saved(p, lambda: not (profile(server).get("bike") or {}).get("ftp"))
        expect(p.page.locator('[data-role="sent-line"]')).to_have_text("Heart rate is sent: no FTP yet.")
        expect(box(p, "bike.ftp")).to_have_value("")

        # what can't be read stays typed, with why, and nothing is stored
        commit(box(p, "bike.ftp"), "9000")
        expect(box(p, "bike.ftp")).to_have_attribute("aria-invalid", "true")
        expect(box(p, "bike.ftp")).to_have_value("9000")
        assert not (profile(server).get("bike") or {}).get("ftp")
        assert p.errors == []
    finally:
        p.close()


@pytest.mark.parametrize("width", WIDTHS)
def test_an_ftp_worked_out_from_a_test_is_saved_with_how_and_when(browser, server, width):
    cycling(server, rides=False)
    p = open_page(browser, server, "#/profile?tab=bike", FROM_TEST, width)
    try:
        p.page.locator(FROM_TEST).click()
        dlg = p.page.locator("dialog[open]")
        dlg.locator('input[type="number"]').fill("263")
        expect(dlg.locator('[data-role="test-result"]')).to_have_text("FTP: 250 W")
        shot(p, f"from-test-{width}")
        dlg.locator('input[type="number"]').fill("280")
        dlg.locator('[data-action="use-test"]').click()
        expect(box(p, "bike.ftp")).to_have_value("266")
        wait_saved(p, lambda: profile(server)["bike"]["ftp"] == 266)     # at once, as everything on this page
        shot(p, f"profile-test-saved-{width}")
        assert profile(server)["sources"]["bike.ftp"] == {"method": "test_20min", "date": TODAY}
        expect(p.page.locator('[data-role="ftp-source"]')).to_contain_text("20-minute test")
        commit(box(p, "bike.ftp"), "260")                               # typed by hand: not from a test any more
        wait_saved(p, lambda: profile(server)["bike"]["ftp"] == 260)
        assert "bike.ftp" not in (profile(server).get("sources") or {})
        assert p.errors == []
    finally:
        p.close()


@pytest.mark.parametrize("width", WIDTHS)
def test_a_zone_edited_keeps_its_power(browser, server, width):
    cycling(server, rides=False)
    before = zone(server, "bike_sweet_spot")
    p = open_page(browser, server, "#/profile?tab=bike", "#zones tbody tr", width)
    try:
        p.page.locator('#zones tr[data-zone="bike_sweet_spot"] [data-action="edit-zone"]').click()
        editor = p.page.locator("#zone-editor")
        expect(editor.locator('[data-block="power"]')).to_be_visible()
        expect(editor.locator('[data-role="watts"]')).to_contain_text("220–235 W")
        editor.locator('[data-field="name"] input').fill("Sweet spot A")
        shot(p, f"zone-editor-{width}")
        editor.locator('[data-action="save-zone"]').click()
        wait_saved(p, lambda: zone(server, "bike_sweet_spot")["name"] == "Sweet spot A")
        after = zone(server, "bike_sweet_spot")
        assert after["power"] == before["power"] and after["hr"] == before["hr"]

        p.page.locator('#zones tr[data-zone="bike_sweet_spot"] [data-action="edit-zone"]').click()
        commit(editor.locator('[data-field="power.low_pct"] input'), 90)
        expect(editor.locator('[data-role="watts"]')).to_contain_text("225–235 W")
        editor.locator('[data-action="save-zone"]').click()
        wait_saved(p, lambda: zone(server, "bike_sweet_spot")["power"]["low_pct"] == 90)
        assert p.errors == []
    finally:
        p.close()


@pytest.mark.parametrize("width", WIDTHS)
def test_a_dated_ftp_shares_its_date_with_run_paces_and_each_tab_deletes_its_own(browser, server, width):
    cycling(server)
    session(server, "2026-12-07", "wo_bike_sst", duration="1:15")
    run_paces(server)
    put_profile(server, history=[{"from": "2026-12-01", "run": {"paces": {"5k": "4:30"}}, "applied": False}])
    p = open_page(browser, server, "#/profile?tab=bike", '[data-action="add-change"]', width)
    try:
        p.page.locator('[data-action="add-change"]').click()
        dlg = p.page.locator("dialog[open]")
        dlg.locator('input[type="date"]').fill("2026-12-01")
        expect(dlg.locator('[data-role="change-also"]')).to_contain_text("run paces")
        dlg.locator('[data-field="history.bike.ftp"] input').fill("265")
        shot(p, f"dated-ftp-{width}")
        dlg.locator('[data-action="save-change"]').click()
        wait_saved(p, lambda: any((c.get("bike") or {}).get("ftp") == 265 for c in profile(server).get("history") or []))
        (change,) = profile(server)["history"]
        assert change["run"]["paces"] == {"5k": "4:30"} and change["from"] == "2026-12-01"
        history = p.page.locator('[data-role="sport-panels"]')
        expect(history).to_contain_text("265 W")
        shot(p, f"profile-history-{width}")
        history.locator('[data-action="delete-change"]').click()
        confirm = p.page.locator("dialog[open]")
        expect(confirm).to_contain_text("run paces")
        confirm.locator("footer button.danger, footer button.primary").last.click()
        wait_saved(p, lambda: not (profile(server)["history"][0].get("bike")))
        (change,) = profile(server)["history"]
        assert change["run"]["paces"] == {"5k": "4:30"}
        assert p.errors == []
    finally:
        p.close()


@pytest.mark.parametrize("width", WIDTHS)
def test_a_change_in_effect_is_deleted_from_one_sport_s_side(browser, server, width, monkeypatch):
    cycling(server)
    run_paces(server)
    put_profile(server, history=[{"from": TODAY, "run": {"paces": {"5k": "4:30"}}, "bike": {"ftp": 265}}])
    monkeypatch.setitem(globals(), "NOW", NOW + dt.timedelta(days=1))  # the next day it has taken effect
    assert profile(server)["history"][0]["applied"]
    p = open_page(browser, server, "#/profile?tab=bike", '[data-role="past-changes"]', width)
    try:
        past = p.page.locator('[data-role="past-changes"]')
        past.locator("summary").click()
        past.locator('[data-action="delete-change"]').click()
        confirm = p.page.locator("dialog[open]")
        expect(confirm).to_contain_text("run paces")
        confirm.locator("footer button.danger, footer button.primary").last.click()
        wait_saved(p, lambda: not profile(server)["history"][0].get("bike"))
        assert profile(server)["history"][0]["run"]["paces"] == {"5k": "4:30"}
        expect(p.page.locator('[data-role="past-changes"]')).to_have_count(0)
        assert p.errors == []
    finally:
        p.close()


@pytest.mark.parametrize("width", WIDTHS)
def test_a_zone_typed_the_wrong_way_round_shows_no_watts(browser, server, width):
    cycling(server)

    def inverted(route):                                               # as a file edited by hand holds it
        response = route.fetch()
        rows = response.json()
        for r in rows:
            if r["zone"]["key"] == "bike_sweet_spot":
                r["zone"]["power"] = {"low_pct": 94, "high_pct": 88}
                r.update(power=None, hr=None, resolved={"kind": "None"}, sent_mode="power", mode_from="profile")
                r["zone"]["hr"] = None
        route.fulfill(response=response, json=rows)

    p = Page(browser, server, width=width, height=1200, now=NOW.isoformat())
    try:
        p.page.route("**/api/zones", inverted)
        p.go("#/profile?tab=bike")
        row = p.page.locator('#zones tr[data-zone="bike_sweet_spot"]')
        row.wait_for(timeout=20000)
        expect(row.locator('td[data-sent]')).to_have_text("none")
        expect(row).to_contain_text("no target")
        assert " W" not in row.inner_text() and "needs" not in row.inner_text()
        shot(p, f"zone-inverted-{width}")
        assert p.errors == []
    finally:
        p.close()


# ----------------------------------------------------------------------------- sets and workouts
@pytest.mark.parametrize("width", WIDTHS)
def test_a_set_with_a_cadence_and_over_unders(browser, server, width):
    cycling(server, rides=False)
    p = open_page(browser, server, "#/sets", '[data-action="new"]', width)
    try:
        p.page.locator('[data-action="new"]').click()
        ask = p.page.locator('dialog[open] button[data-sport="bike"]')
        if ask.count():
            ask.click()
        name = p.page.locator('[data-field="name"] input')
        expect(name).to_be_visible()
        name.fill("SST 2×20")
        expect(p.page.locator('[data-field="segments.0.reps"] input')).to_have_value("2")
        expect(p.page.locator('[data-field="segments.0.length"] input')).to_have_value("20")
        assert "220–235 W" in p.page.locator(".wo-builder, .set-builder, main").first.inner_text() or p.page.locator("option", has_text="220–235 W").count()
        p.page.locator('[data-action="add-cadence"]').click()
        low, high = p.page.locator('input[data-cadence="low"]'), p.page.locator('input[data-cadence="high"]')
        low.fill("85")
        p.page.locator(SAVE).click()                                    # half a range: said, nothing saved
        expect(p.page.locator(".cadence-field")).to_contain_text("Give both numbers")
        assert not ok(server.call("GET", "/api/sets"))
        high.fill("95")
        high.press("Tab")
        no_overflow(p)
        shot(p, f"set-sst-{width}")
        p.page.locator(SAVE).click()
        wait_saved(p, lambda: ok(server.call("GET", "/api/sets")))
        (saved,) = ok(server.call("GET", "/api/sets"))
        assert saved["segments"][0]["cadence"] == {"low": 85, "high": 95} and saved["kind"] == "Sweet spot"

        p.page.wait_for_timeout(300)
        p.page.locator('[data-action="new"]').click()
        if ask.count():
            ask.click()
        expect(p.page.locator('[data-field="name"] input')).to_have_value("")
        p.page.locator('select[aria-label="Kind"][aria-describedby]').select_option(label="Over-unders")
        expect(p.page.locator('[data-field="segments.1.length"] input')).to_have_value("1")
        expect(p.page.locator('[data-field="sets"] input')).to_have_value("4")
        p.page.locator('[data-field="name"] input').fill("Over-unders 4×")
        no_overflow(p)
        shot(p, f"set-over-unders-{width}")
        p.page.locator(SAVE).click()
        wait_saved(p, lambda: len(ok(server.call("GET", "/api/sets"))) == 2)
        over = next(x for x in ok(server.call("GET", "/api/sets")) if x["name"] == "Over-unders 4×")
        assert over["sets"] == 4 and [(s["length"], s["target"]) for s in over["segments"]] == [(2, "bike_sweet_spot"), (1, "bike_threshold")]
        assert p.errors == []
    finally:
        p.close()


@pytest.mark.parametrize("width", WIDTHS)
def test_a_workout_of_a_repeat_with_a_set_inside(browser, server, width):
    cycling(server)
    p = open_page(browser, server, "#/workouts/wo_bike_over_under", '[data-field="name"] input', width)
    try:
        expect(p.page.locator('[data-action="add-set-in"]').first).to_be_visible()
        preview = p.page.locator(".page.three > div").last
        # longer than the hour "Preview at" starts with: the shortest that fits is taken, not refused
        expect(p.page.locator('input[aria-label="Preview at"][type="text"]')).to_have_value("1:21")
        expect(preview).to_contain_text("W")
        no_overflow(p)
        shot(p, f"workout-over-unders-{width}")
        p.go("#/workouts/wo_bike_endurance")
        p.page.wait_for_selector('[data-action="add-cadence"]', state="attached")
        at = p.page.locator('input[aria-label="Preview at"][type="text"]')
        expect(at).to_have_value("1:00")                                 # a ride's size is first a time
        add = p.page.locator('[data-action="add-cadence"]').first
        add.click()
        p.page.locator('input[data-cadence="low"]').first.fill("85")
        p.page.locator('input[data-cadence="high"]').first.fill("95")
        p.page.locator('input[data-cadence="high"]').first.press("Tab")
        expect(preview).to_contain_text("85")
        shot(p, f"workout-cadence-{width}")
        p.page.locator(SAVE).click()
        wait_saved(p, lambda: by_id(server, "/api/workouts", "wo_bike_endurance")["blocks"][0].get("cadence") == {"low": 85, "high": 95})
        assert p.errors == []
    finally:
        p.close()


@pytest.mark.parametrize("width", WIDTHS)
def test_an_empty_library_offers_the_example_rides(browser, server, width):
    cycling(server, rides=False)
    p = open_page(browser, server, "#/workouts", '[data-action="add-examples"]', width)
    try:
        shot(p, f"workouts-examples-{width}")
        p.page.locator('[data-action="add-examples"]').click()
        dlg = p.page.locator("dialog[open]")
        expect(dlg).to_contain_text("Over-unders")
        expect(p.page.locator('[data-role="preview"] h3')).to_have_text("With your values")   # no pace to speak of
        shot(p, f"examples-import-{width}")
        dlg.locator('[data-action="import"]').click()
        wait_saved(p, lambda: any(w["id"] == "wo_bike_sst" for w in ok(server.call("GET", "/api/workouts"))))
        expect(p.page.locator('[data-action="add-examples"]')).to_have_count(0)
        assert p.errors == []
    finally:
        p.close()


# ----------------------------------------------------------------------------- the day
@pytest.mark.parametrize("width", WIDTHS)
def test_a_ride_day_in_time_or_in_km_and_quick_add(browser, server, width):
    cycling(server)
    run_paces(server)
    import_example(server, "starter.alex.json")                     # the new day starts as a run
    p = open_page(browser, server, "#/calendar?date=2026-11-04", ".fc-daygrid-day", width)
    try:
        p.page.locator('.fc-daygrid-day[data-date="2026-11-05"] .fc-daygrid-day-top').click()
        dlg = p.page.locator("dialog[open]")
        expect(dlg).to_be_visible()
        dlg.locator('[data-field="workout"] select').select_option(label="Endurance")
        duration = dlg.locator('[data-field="duration"] input')
        km = dlg.locator('[data-field="km"] input')
        expect(duration).to_have_value("1:00")                          # not running's 10 km
        expect(km).to_have_value("")
        expect(dlg.locator('[data-role="about-km"]')).to_contain_text("~28 km")
        # longer than the hour a new ride starts with: the day takes the shortest that fits, and goes back
        workout_box = dlg.locator('[data-field="workout"] select')
        workout_box.select_option(label="SST")
        expect(duration).to_have_value("1:10")
        workout_box.select_option(label="Endurance")
        expect(duration).to_have_value("1:00")
        km.fill("40")
        expect(duration).to_have_value("")
        expect(dlg.locator('[data-role="about-time"]')).to_contain_text("~")
        duration.fill("1:15")
        expect(km).to_have_value("")
        assert "halfway" not in dlg.inner_text().lower()
        shot(p, f"day-ride-{width}")

        quick = dlg.locator('[data-role="quick-add"]')
        expect(quick).to_have_attribute("placeholder", re.compile("Workout and duration"))     # cycling's words
        quick.fill("SST 2x20 1h15")
        quick.press("Enter")
        expect(duration).to_have_value("1:15")
        shot(p, f"day-quick-add-{width}")
        dlg.locator('[data-action="save"]').click()
        wait_saved(p, lambda: ok(server.call("GET", "/api/calendar")))
        (s,) = ok(server.call("GET", "/api/calendar"))
        assert (s["sport"], s["workout"], s["duration"], s.get("km")) == ("bike", "wo_bike_sst", "1:15", None)
        expect(p.page.locator(f'.fc-event[data-entry="{s["id"]}"]')).to_contain_text("1:15")
        assert p.errors == []
    finally:
        p.close()


@pytest.mark.parametrize("width", WIDTHS)
def test_a_done_ride_shows_power_and_no_pace(browser, server, width):
    cycling(server)
    sid = session(server, "2026-11-02", "wo_bike_sst", duration="1:15")
    FakeGarmin.add_ride("2026-11-02", km=36.0, minutes=76, power=214.0)
    ok(server.call("POST", "/api/activities/read", {"from": "2026-10-20"}))
    p = open_page(browser, server, "#/calendar?date=2026-11-04", f'.fc-event[data-entry="{sid}"]', width)
    try:
        chip = p.page.locator(f'.fc-event[data-entry="{sid}"]')
        assert "/km" not in (chip.get_attribute("title") or "") + (chip.locator("[title]").first.get_attribute("title") or "")
        chip.click()
        done = p.page.locator('dialog[open] [data-role="done"]')
        compare = done.locator('[data-role="compare"]')
        expect(compare).to_contain_text("214 W")
        expect(compare.locator('[data-row="power"]')).to_contain_text("220–235 W")
        expect(compare.locator('[data-row="distance"]')).to_contain_text("36")
        expect(compare.locator('[data-row="pace"]')).to_have_count(0)
        expect(done.locator('[data-role="chart"] svg')).to_be_visible()
        assert "/km" not in done.inner_text()
        day = p.page.locator("dialog[open]")
        expect(day).to_contain_text("You can still change its note;")
        assert "strength" not in day.inner_text()                     # a ride has no strength note
        no_overflow(p)
        shot(p, f"done-ride-{width}")
        assert p.errors == []
    finally:
        p.close()


@pytest.mark.parametrize("width", WIDTHS)
def test_a_rest_step_has_no_default_zone(browser, server, width):
    cycling(server)
    p = open_page(browser, server, "#/workouts", '.page', width)
    try:
        p.page.get_by_text("SST", exact=True).first.click()
        block = p.page.locator('.block[data-block]', has_text="Cool-down").last.get_attribute("data-block")
        step = p.page.locator(f'.block[data-block="{block}"]')
        step.locator('select[aria-label="Step type"]').select_option(label="Rest")
        expect(step.locator(".summary").first).to_contain_text("type default (no target)")
        picker = step.locator(".target-picker select")
        assert picker.evaluate("el => el.options[el.selectedIndex].text") == "type default (no target)"
        # the rest makes the workout longer than the preview's starting time: that is raised, and the preview follows
        expect(p.page.locator('input[aria-label="Preview at"]').first).to_have_value("1:10")
        expect(p.page.get_by_text("This can't be built")).to_have_count(0)
        no_overflow(p)
        shot(p, f"rest-step-{width}")
        assert p.errors == []
    finally:
        p.close()


# ----------------------------------------------------------------------------- find and replace, limits
def sizes(server):
    return {e["date"]: (e.get("km"), e.get("duration")) for e in ok(server.call("GET", "/api/calendar"))}


@pytest.mark.parametrize("width", WIDTHS)
def test_find_and_replace_gives_a_ride_a_time_or_a_distance(browser, server, width):
    cycling(server)
    run_paces(server)
    import_example(server, "starter.alex.json")
    run = next(w for w in ok(server.call("GET", "/api/workouts")) if w["sport"] == "run")
    session(server, "2026-11-05", "wo_bike_sst", duration="1:15")
    session(server, "2026-11-12", "wo_bike_sst", duration="1:15")
    session(server, "2026-11-06", run["id"], sport="run", km=10)
    p = open_page(browser, server, "#/calendar?date=2026-11-04", '[data-action="find-replace"]', width)
    try:
        p.page.locator('[data-action="find-replace"]').click()
        dlg = p.page.locator("dialog[open]")
        find = dlg.locator('[data-field="find.workout"] select')
        size = dlg.locator('[data-role="size"]')
        find.select_option(label=run["name"])
        expect(size).to_be_hidden()                                   # a sport of distances: nothing new
        find.select_option(label="SST")
        expect(size).to_be_visible()
        km = dlg.locator('[data-field="change.km"] input')
        duration = dlg.locator('[data-field="change.duration"] input')

        # a distance the field refuses says so beside it, keeps what was typed and can't be applied
        commit(km, 400)
        expect(km).to_have_attribute("aria-invalid", "true")
        expect(km).to_have_value("400")
        expect(dlg.locator('[data-field="change.km"]')).to_contain_text("300")
        expect(dlg.locator('[data-action="apply"]')).to_be_disabled()
        commit(duration, "25:00")                                     # an unreadable duration empties nothing
        expect(km).to_have_value("400")
        expect(duration).to_have_attribute("aria-invalid", "true")
        expect(duration).to_have_value("25:00")
        expect(dlg.locator('[data-action="apply"]')).to_be_disabled()

        commit(duration, "1h30")                                      # typing one size empties the other
        expect(km).to_have_value("")
        rows = dlg.locator('[data-role="rows"] tbody tr')
        expect(rows).to_have_count(2)
        expect(rows.first).to_contain_text("Time or distance: 1:15 h → 1:30 h")
        commit(km, 60)
        expect(duration).to_have_value("")
        expect(rows.first).to_contain_text("1:15 h → 60 km")
        no_overflow(p)
        shot(p, f"find-replace-{width}")
        dlg.locator('[data-action="apply"]').click()
        wait_saved(p, lambda: sizes(server)["2026-11-12"] == (60, None))
        assert sizes(server)["2026-11-05"] == (60, None) and sizes(server)["2026-11-06"] == (10, None)
        assert p.errors == []
    finally:
        p.close()


@pytest.mark.parametrize("width", WIDTHS)
def test_a_ride_too_long_is_refused_beside_its_field_and_kept(browser, server, width):
    cycling(server)
    p = open_page(browser, server, "#/calendar?date=2026-11-04", '.fc-daygrid-day[data-date="2026-11-05"]', width)
    try:
        p.page.locator('.fc-daygrid-day[data-date="2026-11-05"] .fc-daygrid-day-top').click()
        dlg = p.page.locator("dialog[open]")
        dlg.locator('[data-field="workout"] select').select_option(label="Endurance")
        km = dlg.locator('[data-field="km"] input')
        duration = dlg.locator('[data-field="duration"] input')
        for box_, other, text in ((km, duration, "400"), (duration, km, "25:00")):
            commit(other, "")
            commit(box_, text)
            dlg.locator(SAVE).click()
            expect(box_).to_have_attribute("aria-invalid", "true")
            expect(box_).to_have_value(text)
            expect(box_).to_be_focused()
        assert ok(server.call("GET", "/api/calendar")) == []

        # quick add refuses it too: its line says why and keeps what was typed
        quick = dlg.locator('[data-role="quick-add"]')
        quick.fill("Long ride 400")
        quick.press("Enter")
        status = dlg.locator('[data-role="quick-add-status"]')
        expect(status).to_contain_text("300")
        expect(quick).to_have_value("Long ride 400")
        assert p.errors == []
    finally:
        p.close()


# ----------------------------------------------------------------------------- a full week, and French
def full_week(server):
    cycling(server, sports=("run", "strength", "bike"))
    run_paces(server)
    import_example(server, "starter.alex.json")
    ids = {x["id"]: ok(server.call("POST", "/api/exercises", {k: v for k, v in x.items() if k != "id"}))["id"] for x in EXERCISES}
    blocks = lines_a()
    for b in blocks:
        b["exercise"] = ids[b["exercise"]]
    strength = ok(server.call("POST", "/api/workouts", workout("", "Strength A", blocks)))["id"]
    run = next(w for w in ok(server.call("GET", "/api/workouts")) if w["sport"] == "run")
    session(server, "2026-11-02", strength, sport="strength")
    session(server, "2026-11-03", run["id"], sport="run", km=10)
    session(server, "2026-11-04", "wo_bike_sst", duration="1:15")
    session(server, "2026-11-05", run["id"], sport="run", km=8)
    session(server, "2026-11-06", "wo_bike_recovery", duration="0:45")
    session(server, "2026-11-07", "wo_bike_long", km=80)
    session(server, "2026-11-08", run["id"], sport="run", km=18)


@pytest.mark.parametrize("width", WIDTHS)
def test_a_week_of_three_sports_counts_cycling_in_hours(browser, server, width):
    full_week(server)
    week = next(w for w in ok(server.call("GET", "/api/weeks?from=2026-11-02&to=2026-11-08")))
    bike = next(x for x in week["sports"] if x["sport"] == "bike")
    p = open_page(browser, server, "#/calendar?date=2026-11-04", ".fc-event[data-entry]", width)
    try:
        cell = p.page.locator('.week-cell[data-week="2026-11-02"] .wk-sport[data-sport="bike"]')
        expect(cell).to_be_visible()
        assert "km" not in cell.inner_text()
        assert str(bike["total"]["unit"]) == "time"
        this_week = p.page.locator('[data-role="this-week"]')
        expect(this_week).to_be_visible()
        expect(this_week.locator('[data-role="km"]')).to_contain_text("36")            # running's km only: 10 + 8 + 18
        expect(this_week.locator('.tw-sport[data-sport="bike"]')).to_be_visible()
        km_ride = this_week.locator('li[data-date="2026-11-07"]')                      # a ride in km: its size on the chip,
        expect(km_ride.locator(".tw-session")).to_contain_text("80")                   # the day counted in hours, as the week
        expect(km_ride.locator(".tw-dkm")).to_have_text("2:51 h")
        no_overflow(p)
        shot(p, f"week-calendar-{width}")

        p.js("window.__printed = 0; window.print = () => { window.__printed += 1; }; 0")
        p.page.locator('[data-action="print-plan"]').click()
        p.page.locator('[data-role="print-dialog"]').wait_for(timeout=20000)
        p.page.locator('footer [data-action="print"]').click()
        sheet = p.page.locator("#print-sheet")
        sheet.wait_for(state="attached", timeout=20000)
        p.page.emulate_media(media="print")
        line = sheet.locator('.ps-wsport[data-sport="bike"]').first
        expect(line).to_contain_text("h")
        assert "km" not in line.inner_text() and "SST" in sheet.inner_text()
        out = os.environ.get("ALEX_SCREENSHOTS")
        if out:
            sheet.screenshot(path=str(Path(out) / f"week-print-{width}.png"))
        p.page.emulate_media(media="screen")
        p.go("#/plans")                                                 # the plan grid: no plan yet, nothing to break
        p.page.wait_for_timeout(500)
        assert p.errors == []
    finally:
        p.close()


@pytest.mark.parametrize("width", WIDTHS)
def test_french(browser, server, width):
    cycling(server)
    sid = session(server, "2026-11-05", "wo_bike_sst", duration="1:15")
    p = open_page(browser, server, "#/profile?tab=bike", '[data-field="bike.ftp"]', width, locale="fr-CA")
    try:
        expect(p.page.locator(".page")).to_contain_text("Zones vélo")
        expect(p.page.locator(".page")).to_contain_text("Puissance et fréquence cardiaque")
        assert not re.search(r"\b(bike|zones|profile)\.[a-z_]+\.[a-z_]+", p.page.locator(".page").inner_text())
        no_overflow(p)
        shot(p, f"fr-profile-{width}")
        p.go("#/sets/set_bike_over_under")
        p.page.wait_for_selector('[data-field="segments.1.length"] input')
        no_overflow(p)
        name = p.page.locator(".library-list li.sel .item-name")          # its two long tags don't squeeze it
        assert name.evaluate("el => el.getBoundingClientRect().width") >= 60
        shot(p, f"fr-set-{width}")
        p.go("#/calendar?date=2026-11-04")
        p.page.wait_for_selector(f'.fc-event[data-entry="{sid}"]')
        p.page.locator(f'.fc-event[data-entry="{sid}"]').click()
        p.page.wait_for_selector("dialog[open] [data-field='duration'] input")
        shot(p, f"fr-day-{width}")
        assert p.errors == []
    finally:
        p.close()
