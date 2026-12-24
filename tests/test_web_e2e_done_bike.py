"""WP17 M7 D3 in a real browser: a done ride beside its plan, step by step (docs/planned-vs-done.md#bike), at 1920 and
960 px, French included. The server and the athlete are those of tests/test_web_e2e_bike.py, Garmin is the fake one, and
**the rides are made up** (tests/test_wp17_done_bike.py). Set ALEX_SCREENSHOTS=<folder> for screenshots."""
import re

import pytest

pytest.importorskip("playwright.sync_api", reason="Playwright is not installed (test-only)")
pytest.importorskip("uvicorn", reason="uvicorn is not installed")

from playwright.sync_api import expect  # noqa: E402

from test_tools_fitness import series  # noqa: E402
from test_tools_fitness_api import finish_hr, put_cache  # noqa: E402
from test_web_e2e_bike import (WIDTHS, FakeGarmin, by_id, cycling, no_overflow, ok, open_page, profile, run_paces,  # noqa: E402,F401
                               server, session, shot, wait_saved)
from test_wp17_done_bike import DAY, SST, made_up_ride, with_watts  # noqa: E402

from alex import fitness  # noqa: E402
from alex.sports import get_sport  # noqa: E402

DONE = 'dialog[open] [data-role="done"]'
CAL = "#/calendar?date=2026-11-04"


def read(server):
    ok(server.call("POST", "/api/activities/read", {"from": "2026-10-20"}))


def day(browser, server, sid, width, locale="en-US"):
    """The day editor on the session, and the series requests the page made."""
    p = open_page(browser, server, CAL, f'.fc-event[data-entry="{sid}"]', width, locale=locale)
    asked = []
    p.page.on("request", lambda r: asked.append(r.url.split("?", 1)[1].replace("%2C", ",")) if "/series?" in r.url else None)
    p.page.locator(f'.fc-event[data-entry="{sid}"]').click()
    done = p.page.locator(DONE)
    expect(done.locator('[data-role="headline"]')).to_be_visible()
    return p, done, asked


def ridden(server, *a, **kw):
    cycling(server)
    sid = session(server, DAY, "wo_bike_sst", duration="1:15")
    aid = made_up_ride(DAY, *a, **kw)
    read(server)
    return sid, aid


def table(box, role="steps"):
    return [[" ".join(c.split()) for c in row.locator("th, td").all_inner_texts()]
            for row in box.locator(f'[data-role="{role}"] tr').all()]


# ----------------------------------------------------------------------------- the table and the chart
@pytest.mark.parametrize("locale", ["en-US", "fr-CA"])
@pytest.mark.parametrize("width", WIDTHS)
def test_a_ride_from_the_workout_step_by_step(browser, server, width, locale):
    sid, _ = ridden(server)
    p, done, asked = day(browser, server, sid, width, locale)
    fr = locale == "fr-CA"
    try:
        rows = table(done)
        assert rows[0] == (["Étape", "Cible", "Réalisé", "Puissance", "FC", "Dans la cible"] if fr
                           else ["Step", "Target", "Done", "Power", "HR", "In target"])
        assert len(rows) == 7
        assert rows[2][0].startswith("2. Intervalle 1/2" if fr else "2. Interval 1/2") and rows[2][1] == "220–235 W"
        assert [r[3:] for r in rows[1:]] == [["142 W", "118", "✓"], ["228 W", "156", "✓"], ["131 W", "128", "✓"],
                                             ["212 W", "161", "−8 W"], ["190 W", "140", "+2 W"], ["120 W", "121", "−20 W"]]
        amount = done.locator('[data-role="steps"] tbody tr').nth(1).locator("td").nth(1)
        expect(amount).to_contain_text("20:00")
        expect(amount).to_contain_text("11,6 km" if fr else "11.6 km")
        time_, km = amount.bounding_box(), amount.locator(".done-km").bounding_box()
        assert (km["y"] > time_["y"] + 12) is (width == 960)                       # km under the time in a narrow window
        expect(done.locator('[data-role="power-help"]')).to_have_count(1)
        expect(done.locator('[data-role="power-help"]')).to_contain_text("sans pédaler" if fr else "coasting downhill")
        chart = done.locator('[data-role="chart"]')
        expect(chart.locator("path.power")).to_have_count(1)
        expect(chart.locator("path.hr")).to_have_count(1)
        expect(chart.locator("path.pace")).to_have_count(0)
        expect(chart.locator("rect.band")).to_have_count(3)
        expect(chart.locator("text.axis").first).to_have_text("228 W")
        expect(done.locator(".done-chart-key")).to_contain_text("puissance (moyenne sur 30 s)" if fr else "power (30 s average)")
        assert asked == ["channels=power,hr&every=30"]
        assert "/km" not in done.inner_text()
        no_overflow(p)
        chart.scroll_into_view_if_needed()
        shot(p, f"done-ride-steps-{width}-{locale[:2]}")
        assert p.errors == [] and p.external == []
    finally:
        p.close()


@pytest.mark.parametrize("width", WIDTHS)
def test_without_a_power_meter_there_is_heart_rate_alone(browser, server, width):
    sid, _ = ridden(server, meter=False)
    p, done, asked = day(browser, server, sid, width)
    try:
        rows = table(done)
        assert rows[0] == ["Step", "Target", "Done", "HR"] and rows[2][1] == "220–235 W" and rows[2][3] == "156"
        chart = done.locator('[data-role="chart"]')
        expect(chart.locator("path.hr")).to_have_count(1)
        expect(chart.locator("path.power")).to_have_count(0)
        expect(done.locator(".done-chart-key")).not_to_contain_text("power")
        expect(done.locator('[data-role="power-help"]')).to_have_count(0)
        assert asked == ["channels=hr&every=15"]
        shot(p, f"done-ride-no-meter-{width}")
        assert p.errors == []
    finally:
        p.close()


def test_with_neither_the_steps_keep_their_times_and_km(browser, server):
    sid, _ = ridden(server, meter=False, hr=False)
    p, done, asked = day(browser, server, sid, 960)
    try:
        rows = table(done)
        assert rows[0] == ["Step", "Target", "Done"] and rows[1][2].startswith("10:00")
        expect(done.locator('[data-role="chart"]')).to_have_count(0)
        assert asked == [] and p.errors == []
        shot(p, "done-ride-neither-960")
    finally:
        p.close()


def test_a_cadence_asked_for_shows_beside_the_target(browser, server):
    cycling(server)
    w = by_id(server, "/api/workouts", "wo_bike_sst")
    w["blocks"][0]["cadence"] = {"low": 85, "high": 95}
    ok(server.call("PUT", "/api/workouts/wo_bike_sst", w))
    sid = session(server, DAY, "wo_bike_sst", duration="1:15")
    made_up_ride(DAY)
    read(server)
    p, done, _asked = day(browser, server, sid, 960)
    try:
        rows = table(done)
        assert rows[1][1] == "140–188 W · 85–95 rpm" and rows[1][5] == "✓" and rows[2][1] == "220–235 W"
        no_overflow(p)
        shot(p, "done-ride-cadence-960")
        assert p.errors == []
    finally:
        p.close()


@pytest.mark.parametrize("width", WIDTHS)
def test_a_ride_of_its_own_lists_its_laps(browser, server, width):
    free = [(None, "active", 8000, 900, 180, 130), (None, "active", 0, 600, 205, 144)]             # the second on a trainer
    sid, _ = ridden(server, free, workout_id=None)
    p, done, _asked = day(browser, server, sid, width)
    try:
        expect(done).to_contain_text("don't line up with the planned steps")
        rows = table(done, "laps")
        assert rows[0] == ["Lap", "Done", "Power", "HR"] and rows[1][2:] == ["180 W", "130"]
        assert rows[2][1] == "10:00"                                                 # no distance: not "0 km"
        expect(done.locator('[data-role="chart"] rect.band')).to_have_count(0)
        expect(done.locator(".done-chart-key")).not_to_contain_text("interval steps")
        shot(p, f"done-ride-laps-{width}")
        assert p.errors == []
    finally:
        p.close()


def test_a_stop_moves_the_shaded_steps_with_the_chart(browser, server):
    sid, _ = ridden(server, stop_before=(3, 900))
    p, done, _asked = day(browser, server, sid, 1920)
    try:
        bands = done.locator('[data-role="chart"] rect.band')
        expect(bands).to_have_count(3)
        x = [float(bands.nth(i).get_attribute("x")) for i in range(3)]
        at = lambda s: 46 + s / 5400 * (640 - 92)                                    # noqa: E731  (the chart's own margins)
        assert [round(v) for v in x] == [round(at(s)) for s in (600, 3000, 4200)]
        for line in ("power", "hr"):                                                 # two pieces: no slope across the stop
            assert done.locator(f'[data-role="chart"] path.{line}').get_attribute("d").count("M") == 2
        shot(p, "done-ride-stop-1920")
    finally:
        p.close()


def test_the_popup_of_a_ride_no_session_took(browser, server):
    cycling(server)
    made_up_ride(DAY, workout_id=None)
    read(server)
    p = open_page(browser, server, CAL, ".calendar-box .fc-event.chip-activity.extra", 1920)
    try:
        p.page.locator(".calendar-box .fc-event.chip-activity.extra").first.click()
        done = p.page.locator('[data-role="activity-done"]')
        expect(done.locator('[data-role="laps"] tr')).to_have_count(7)
        assert table(done, "laps")[2][2:] == ["228 W", "156"]
        expect(done.locator('[data-row="power"] th')).to_have_text("Average power")
        expect(done.locator('[data-role="chart"] path.power')).to_have_count(1)
        shot(p, "done-ride-extra-1920")
        assert p.errors == []
    finally:
        p.close()


# ----------------------------------------------------------------------------- a run, and the hook for a sport's own table
def test_a_run_with_watts_shows_and_asks_nothing_of_them(browser, server):
    cycling(server)
    run_paces(server)
    workouts = [w for w in ok(server.call("GET", "/api/workouts")) if (w.get("workout") or w)["sport"] == "run"]
    if not workouts:
        w = ok(server.call("POST", "/api/workouts", {"id": "", "name": "Easy", "sport": "run", "type": "easy", "name_pattern": "Easy",
                                                     "blocks": [{"id": "b1", "kind": "step", "type": "Run", "ends": "Fill"}]}))
        workouts = [w]
    wid = (workouts[0].get("workout") or workouts[0])["id"]
    sid = session(server, DAY, wid, sport="run", km=5)
    with_watts(FakeGarmin.add_structured_run(DAY))
    read(server)
    p, done, asked = day(browser, server, sid, 1920)
    try:
        expect(done.locator('[data-role="chart"] path.pace')).to_have_count(1)
        expect(done.locator('[data-role="chart"] path.power')).to_have_count(0)
        assert not re.search(r"Power|\d W\b", done.inner_text())
        assert len(asked) == 1 and asked[0].startswith("channels=hr,speed&every=")
        assert p.errors == []
    finally:
        p.close()


def test_a_sports_own_table_takes_the_place_of_the_shared_ones(browser, server, monkeypatch):
    """The hook strength and swim use: `done.table(record)` in web/sports/, with the rows of `done_rows`."""
    monkeypatch.setattr(type(get_sport("bike")), "done_rows", lambda self, plan, activity: {"lines": [{"line": "One line"}]})
    sid, _ = ridden(server)
    p = open_page(browser, server, CAL, f'.fc-event[data-entry="{sid}"]', 960)
    try:
        def patched(route):
            r = route.fetch()
            route.fulfill(response=r, body=r.text().replace('chart: { channel: "power"', '''table: (r) => {
              const el = document.createElement("p"); el.dataset.role = "own"; el.textContent = r.lines[0].line; return el; },
              chart: { channel: "power"''', 1))
        p.ctx.route("**/web/sports/bike.js*", patched)
        p.ctx.route("**/sports/bike.js*", patched)
        p.page.reload()
        p.page.wait_for_selector(f'.fc-event[data-entry="{sid}"]')
        p.page.locator(f'.fc-event[data-entry="{sid}"]').click()
        done = p.page.locator(DONE)
        expect(done.locator('[data-role="own"]')).to_have_text("One line")
        expect(done.locator('[data-role="steps"], [data-role="laps"], [data-role="power-help"]')).to_have_count(0)
        expect(done.locator('[data-role="chart"] path.power')).to_have_count(1)
        assert p.errors == []
    finally:
        p.close()


# ----------------------------------------------------------------------------- the predictor for someone who rides first
@pytest.mark.parametrize("width", WIDTHS)
def test_race_times_are_predicted_for_running_when_cycling_comes_first(browser, server, width):
    cycling(server, rides=False, sports=("bike", "run"))
    run_paces(server)
    fitness.reset()
    race = series(2704, speed=10000 / 2702.7, hr=finish_hr(0, 2703, 186), cadence=176)                # a made-up 45:03 10K
    put_cache(server.folder, [(5001, "2026-10-25", "running", race, {"eventTypeKey": "race"}, {})],
              read_at="2026-11-04T08:00:00")
    p = open_page(browser, server, "#/profile?tab=run", '[data-action="predict-races"]', width)
    sent = []
    p.page.on("request", lambda r: sent.append((r.url.rsplit("/", 1)[1], r.post_data_json)) if r.method == "POST" and "/api/fitness/" in r.url else None)
    try:
        p.page.locator('[data-action="predict-races"]').click()
        expect(p.page.locator("dialog[open] [data-role='predict-table']")).to_be_visible()
        shot(p, f"predict-bike-first-{width}")
        p.page.locator("dialog[open]").get_by_role("button", name="Add to recent races").click()
        wait_saved(p, lambda: (profile(server).get("run") or {}).get("race_results"))
        assert sent and all(body["sport"] == "run" for _, body in sent) and {"predict", "add-race"} <= {n for n, _ in sent}
        assert p.errors == []
    finally:
        p.close()
