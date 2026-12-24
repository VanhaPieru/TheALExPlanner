"""Tools T3 end-to-end tests (docs/planned-vs-done.md#fitness-tools) of the max HR log and the race-time predictor in a
real browser (Playwright + Chromium) against the real API on a throw-away folder: the tracked JSON fixture's plan plus
fake runs written straight into the athlete's activity cache (the helpers of tests/test_tools_fitness_api.py: a 10K race
in a linked session, a 3K time trial inside a run, a jump spike, a run with no detail, an easy run and a ride). The fake
Garmin is installed and must never be called. Server and browser clocks are fixed at Tue Dec 22, 2026.

Checked: the two Profile buttons; the max HR dialog (headline, the profile's value, the rows, flags in words, Show all runs,
sorting by max HR, Real / Not real marks, Use as max HR from today with its impact line and one Ctrl+Z, from a date through
the change dialog); the predictor dialog (the default effort, the table with ranges, a goal column and its line, picking a
second effort to average, a typed time, Use for paces… opening Compare pace methods with the effort, Add to recent races as one
Ctrl+Z); no Garmin call and no workspace write from reading; light and dark at 1920 px and 960 px (page without sideways
scroll, dialog inside the window, headline and buttons visible, tables scrolling inside the dialog); French; miles.
Set ALEX_SCREENSHOTS=<folder> for screenshots.
"""
import datetime as dt
import json
import os
import re
import shutil
from pathlib import Path

import pytest

pytest.importorskip("playwright.sync_api", reason="Playwright is not installed (test-only)")
pytest.importorskip("uvicorn", reason="uvicorn is not installed")
from playwright.sync_api import expect  # noqa: E402

import fakes  # noqa: E402
from athlete_env import make_folder  # noqa: E402
from test_tools_fitness import series as _series  # noqa: E402,F401  (the cache helpers' own import)
from test_tools_fitness_api import ALL_RUNS, JUMP, NODETAIL, RACE, RACE_ENTRY, put_cache  # noqa: E402
from test_web_e2e import Page, Server  # noqa: E402

from alex import fitness  # noqa: E402
from alex import garmin_sync as GS  # noqa: E402
from alex.store import Patch  # noqa: E402

FakeGarmin = fakes.install()
NOW = dt.datetime(2026, 12, 22, 9, 30, 0)
SHOTS = os.environ.get("ALEX_SCREENSHOTS")
DIALOG = "dialog[open]"


def _make(tmp_path, imperial=False):
    fakes.install()
    FakeGarmin.reset()
    GS.reset()
    fitness.reset()
    folder = make_folder(tmp_path, "data")
    if imperial:
        ws = json.loads((folder / "workspace.json").read_text(encoding="utf-8"))
        ws["settings"].update(units="imperial", fill_round_km=0.402, fill_min_km=1.609, progression_stage_km=3.219)
        (folder / "workspace.json").write_text(json.dumps(ws, ensure_ascii=False, indent=1), encoding="utf-8")
    put_cache(folder, ALL_RUNS)
    srv = Server(folder, tmp_path / "cfg", clock=lambda: NOW)
    ws = json.loads((folder / "workspace.json").read_text(encoding="utf-8"))
    entry = next(x for x in ws["calendar"] if x["id"] == RACE_ENTRY)
    srv.state.store.apply_change({"label": "test link", "patches": [Patch(("calendar", RACE_ENTRY), None, dict(entry, actual={
        "activity_id": RACE, "match": "auto", "linked_at": "2026-12-20T12:00:00", "start_time": "2026-12-20T07:00:00",
        "type": "running", "distance_km": 12.0, "duration_s": 3203, "avg_hr": 170}))]}, origin="system")
    FakeGarmin.CALLS.clear()
    return srv


@pytest.fixture
def server(tmp_path):
    srv = _make(tmp_path)
    yield srv
    srv.stop()
    FakeGarmin.reset()
    GS.reset()
    fitness.reset()


@pytest.fixture
def miles_server(tmp_path):
    srv = _make(tmp_path, imperial=True)
    yield srv
    srv.stop()
    FakeGarmin.reset()
    GS.reset()
    fitness.reset()


def open_profile(browser, server, width=1920, height=1200, scheme="light", locale="en-US"):
    p = Page(browser, server, scheme=scheme, width=width, height=height, now=NOW.isoformat(), locale=locale)
    p.go("#/profile")
    p.page.wait_for_selector("#profile-form [data-action='max-hr-seen']", timeout=15000)
    return p


def shot(p, name):
    if SHOTS:
        Path(SHOTS).mkdir(parents=True, exist_ok=True)
        p.page.wait_for_timeout(300)
        p.page.screenshot(path=str(Path(SHOTS) / f"tools-{name}.png"))


def open_maxhr(p):
    p.page.locator("#profile-form [data-action='max-hr-seen']").click()
    p.page.wait_for_selector(f"{DIALOG} [data-role='maxhr-table']", timeout=15000)
    return p.page.locator(DIALOG)


def open_predict(p):
    p.page.locator("#profile-form [data-action='predict-races']").click()
    p.page.wait_for_selector(f"{DIALOG} [data-role='predict-table']", timeout=15000)
    return p.page.locator(DIALOG)


def undo(p):
    p.page.evaluate("() => document.activeElement && document.activeElement.blur && document.activeElement.blur()")
    p.page.keyboard.press("Control+z")


def profile(server):
    return server.call("GET", "/api/profile").json()


def marks(server):
    return json.loads((server.folder / "workspace.json").read_text(encoding="utf-8")).get("garmin_sync", {}).get("hr_marks")


def no_garmin_calls():
    assert sum(FakeGarmin.CALLS.values()) == 0, dict(FakeGarmin.CALLS)


def wait_for(p, fn, what, timeout=20.0):
    import time
    end = time.time() + timeout
    while time.time() < end:
        v = fn()
        if v:
            return v
        p.page.wait_for_timeout(100)
    raise AssertionError(f"timed out waiting for {what}")


# ----------------------------------------------------------------------------- max HR seen
def test_max_hr_dialog_headline_rows_flags_and_no_writes(browser, server):
    p = open_profile(browser, server)
    try:
        etag = server.call("GET", "/api/workspace").headers.get("ETag")
        d = open_maxhr(p)
        expect(d.locator("h2")).to_have_text("Max HR seen")
        expect(d.locator("[data-role='headline']")).to_contain_text("188 bpm")
        expect(d.locator("[data-role='headline']")).to_contain_text("Dec 20")
        expect(d.locator("[data-role='profile-value']")).to_contain_text("Profile: 185 bpm, typed")
        # the one reading without detail is shown and said not to be checked, never the headline
        expect(d.locator("[data-role='unchecked']")).to_contain_text("191 bpm on Oct 2")
        rows = d.locator("[data-role='maxhr-table'] tbody tr")
        expect(rows).to_have_count(4)                                     # the easy run (145) is behind "Show all runs"
        expect(d.locator(f"tr[data-activity='{JUMP}']")).to_contain_text("Jumped 74 bpm in 1 s")
        expect(d.locator(f"tr[data-activity='{NODETAIL}']")).to_contain_text("No detail: not checked")
        expect(d.locator(f"tr[data-activity='{RACE}']")).to_contain_text("Race")
        d.locator("[data-action='show-all-runs']").click()
        expect(rows).to_have_count(5)
        expect(d.locator("[data-action='show-all-runs']")).to_have_text("Show fewer runs")
        d.locator("[data-action='show-all-runs']").click()
        d.locator("[data-sort='max']").click()                           # sorted by max HR: the 199 jump first
        expect(rows.first).to_have_attribute("data-activity", str(JUMP))
        shot(p, "maxhr-en-1920-light")
        # reading wrote nothing and never called Garmin
        assert server.call("GET", "/api/workspace").headers.get("ETag") == etag
        no_garmin_calls()
        assert p.errors == [] and p.external == []
    finally:
        p.close()


def test_use_as_max_hr_from_today_impact_and_one_undo(browser, server):
    p = open_profile(browser, server)
    try:
        d = open_maxhr(p)
        d.locator("[data-action='use-max-hr']").click()
        confirm = p.page.locator("[data-role='use-confirm']")
        expect(confirm).to_contain_text("188 bpm")
        expect(p.page.locator("[data-role='use-impact']")).to_contain_text(re.compile(r"future sessions? "))      # the fixture's plan ends before today
        shot(p, "maxhr-confirm")
        p.page.locator(f"{DIALOG}:has([data-role='use-confirm']) [data-action='true']").click()
        wait_for(p, lambda: profile(server)["hr"]["max"] == 188, "the new max HR")
        pr = profile(server)
        assert pr["sources"]["hr.max"] == {"method": "max_hr_log", "date": "2026-12-20"}
        expect(p.page.locator("#profile-form [data-field='hr.max'] input")).to_have_value("188")
        expect(p.page.locator(DIALOG)).to_have_count(0)
        undo(p)
        wait_for(p, lambda: profile(server)["hr"]["max"] == 185, "one Ctrl+Z")
        assert "hr.max" not in (profile(server).get("sources") or {})
        no_garmin_calls()
    finally:
        p.close()


def test_use_as_max_hr_from_a_date_goes_through_the_route(browser, server):
    """Review m5: the date path is the route's `from` branch (never lower than the max in force then, the source, the
    merge into a change of that date), one undoable change; not the generic change dialog."""
    p = open_profile(browser, server)
    try:
        d = open_maxhr(p)
        d.locator("[data-action='use-max-hr']").click()
        p.page.locator("[data-role='use-confirm'] .seg label", has_text="A date").click()
        expect(p.page.locator("[data-role='use-impact']")).to_contain_text("planned change")
        expect(p.page.locator("[data-role='use-confirm'] input[type='date']")).to_have_value("2026-12-23")
        p.page.locator(f"{DIALOG}:has([data-role='use-confirm']) [data-action='true']").click()
        wait_for(p, lambda: any(c.get("hr", {}).get("max") == 188 for c in profile(server).get("history") or []), "the dated change")
        expect(p.page.locator(DIALOG)).to_have_count(0)
        expect(p.page.locator("[data-role='change-form']")).to_have_count(0)
        pr = profile(server)
        assert pr["hr"]["max"] == 185                                      # today's value is untouched
        (ch,) = [c for c in pr["history"] if c.get("hr", {}).get("max") == 188]
        assert ch["from"] == "2026-12-23" and ch["sources"]["hr.max"] == {"method": "max_hr_log", "date": "2026-12-20"}
        shot(p, "maxhr-dated")
        undo(p)
        wait_for(p, lambda: not any(c.get("hr", {}).get("max") == 188 for c in profile(server).get("history") or []), "one Ctrl+Z")
        no_garmin_calls()
    finally:
        p.close()


def test_marking_a_flagged_peak_real_and_clearing_it(browser, server):
    p = open_profile(browser, server)
    try:
        d = open_maxhr(p)
        row = d.locator(f"tr[data-activity='{JUMP}']")
        row.locator("[data-action='mark-real']").click()
        wait_for(p, lambda: marks(server) == {str(JUMP): "real"}, "the mark")
        expect(d.locator(f"tr[data-activity='{JUMP}']")).to_contain_text("Marked real")
        # a real 199 is now the clean reading: the headline follows
        expect(d.locator("[data-role='headline']")).to_contain_text("199 bpm")
        d.locator(f"tr[data-activity='{JUMP}'] [data-action='clear-mark']").click()
        wait_for(p, lambda: not marks(server), "the mark cleared")
        expect(d.locator("[data-role='headline']")).to_contain_text("188 bpm")
    finally:
        p.close()


def test_when_nothing_was_read_the_dialogs_point_to_the_logbook(browser, tmp_path):
    srv = _make(tmp_path)
    try:
        shutil.rmtree(srv.folder / "garmin-cache")
        p = open_profile(browser, srv)
        try:
            p.page.locator("#profile-form [data-action='max-hr-seen']").click()
            d = p.page.locator(DIALOG)
            expect(d.locator("[data-role='not-read']")).to_contain_text("Nothing read from Garmin yet")
            expect(d.locator("[data-role='logbook-link']")).to_have_attribute("href", "#/sync?tab=logbook")
            d.locator("[data-action='true']").click()
            p.page.locator("#profile-form [data-action='predict-races']").click()
            d = p.page.locator(DIALOG)
            expect(d.locator("[data-role='not-read']")).to_contain_text("only the races typed")
            # the typed races of the profile still predict
            expect(d.locator("[data-role='predict-table']")).to_be_visible()
        finally:
            p.close()
    finally:
        srv.stop()


# ----------------------------------------------------------------------------- predict race times
def test_predict_default_table_goal_average_and_try_a_time(browser, server):
    p = open_profile(browser, server)
    try:
        d = open_predict(p)
        expect(d.locator("[data-role='based-on']")).to_contain_text("10K race")
        expect(d.locator("[data-role='based-on']")).to_contain_text("45:03")
        t = d.locator("[data-role='predict-table']")
        expect(t.locator("tr[data-distance='10k']")).to_contain_text("this effort")
        expect(t.locator("tr[data-distance='5k'] td").nth(0)).to_have_text("21:43")            # Daniels, 1303 s
        expect(t.locator("tr[data-distance='5k'] td").nth(1)).to_contain_text("21:23–21:56")   # the range
        expect(t.locator("tr[data-distance='marathon']")).to_contain_text("3:27:27")
        expect(d.locator("[data-role='marathon-note']")).to_contain_text("Most runners run the marathon slower")
        expect(t.locator("th", has_text="Goal")).to_have_count(0)
        # a goal adds a column and a line
        d.locator("[data-role='goal'] select[aria-label='Goal distance']").select_option(label="5K")
        d.locator("[data-role='goal'] input[aria-label='Goal time']").fill("22:00")
        d.locator("[data-action='check-goal']").click()
        expect(t.locator("th[data-col='goal']")).to_be_visible()
        expect(t.locator("td[data-goal='3k']")).to_have_text("12:47")
        expect(d.locator("[data-role='goal-line']")).to_contain_text("slower than predicted")
        shot(p, "predict-en-1920-light")
        # a second tick averages the two efforts
        d.locator("[data-action='show-all-efforts']").click()
        d.locator("tr[data-effort='5003:segment:3k'] input[type='checkbox']").check()
        expect(d.locator("[data-role='based-on']")).to_contain_text("average of")
        # a typed time replaces them
        d.locator("[data-role='try-time'] summary").click()
        d.locator("[data-role='try-time'] input[aria-label='Time to try']").fill("21:00")
        d.locator("[data-action='try-time']").click()
        expect(d.locator("[data-role='based-on']")).to_contain_text("5K race (typed)")
        expect(d.locator("tr[data-distance='5k']").locator("td").nth(0)).to_contain_text("21:00")
        no_garmin_calls()
        assert p.errors == [] and p.external == []
    finally:
        p.close()


def test_use_for_paces_opens_pace_methods_with_the_effort(browser, server):
    p = open_profile(browser, server)
    try:
        d = open_predict(p)
        d.locator("[data-action='use-for-paces']").click()
        methods = p.page.locator("[data-role='pace-methods']")
        expect(methods).to_be_visible()
        # the Riegel and Daniels columns come from the 10K of Dec 20 (45:03), dated Dec 20
        expect(methods.locator("th[data-method='riegel']")).to_contain_text("Dec 20")
        expect(methods.locator("th[data-method='daniels_race']")).to_contain_text("Dec 20")
        expect(methods.locator("tr[data-pace='10k'] td[data-method='riegel']")).to_contain_text("4:30")
        shot(p, "predict-pace-methods")
        no_garmin_calls()
    finally:
        p.close()


def test_add_to_recent_races_is_one_undo(browser, server):
    p = open_profile(browser, server)
    try:
        before = len(profile(server)["run"]["race_results"])
        d = open_predict(p)
        d.locator("[data-action='add-to-races']").click()
        wait_for(p, lambda: len(profile(server)["run"]["race_results"]) == before + 1, "the race added")
        added = profile(server)["run"]["race_results"][-1]
        assert added == {"distance_km": 10.0, "time": "45:03", "date": "2026-12-20"}
        expect(p.page.locator("#profile-form tr[data-race]")).to_have_count(before + 1)
        # it is a typed race now: the button goes away (already in the list)
        expect(d.locator("[data-action='add-to-races']")).to_be_hidden()
        d.locator("[data-action='true']").click()
        undo(p)
        wait_for(p, lambda: len(profile(server)["run"]["race_results"]) == before, "one Ctrl+Z")
    finally:
        p.close()


# ----------------------------------------------------------------------------- layout, language, units
@pytest.mark.parametrize("scheme", ["light", "dark"])
@pytest.mark.parametrize("width", [1920, 960])
def test_both_dialogs_fit_at_both_widths_in_both_schemes(browser, server, width, scheme):
    p = open_profile(browser, server, width=width, height=1000, scheme=scheme)
    try:
        for kind in ("maxhr", "predict"):
            d = open_maxhr(p) if kind == "maxhr" else open_predict(p)
            box = d.bounding_box()
            assert box["x"] >= 0 and box["x"] + box["width"] <= width + 1, box
            assert box["y"] >= 0 and box["y"] + box["height"] <= 1000 + 1, box
            p.no_sideways_scroll()
            # the headline / the goal and the footer buttons are in the window; the tables scroll inside the dialog
            for sel in ("[data-role='headline']" if kind == "maxhr" else "[data-role='goal']", "footer .btn"):
                b = d.locator(sel).first.bounding_box()
                assert b and b["x"] >= 0 and b["x"] + b["width"] <= width + 1, (sel, b)
            for scroll in d.locator(".scroll-x").all():
                assert scroll.evaluate("e => e.getBoundingClientRect().right <= window.innerWidth + 1")
            assert d.evaluate("e => e.scrollWidth <= e.clientWidth + 1"), (kind, width)
            shot(p, f"{kind}-{width}-{scheme}")
            d.locator("footer [data-action='true']").last.click() if kind == "maxhr" else p.page.keyboard.press("Escape")
            expect(p.page.locator(DIALOG)).to_have_count(0)
        assert p.errors == [] and p.external == []
    finally:
        p.close()


def test_french(browser, server):
    p = open_profile(browser, server, locale="fr-CA")
    try:
        expect(p.page.locator("#profile-form [data-action='max-hr-seen']")).to_have_text("FC max observée…")
        expect(p.page.locator("#profile-form [data-action='predict-races']")).to_have_text("Prédire les temps de course…")
        d = open_maxhr(p)
        expect(d.locator("h2")).to_have_text("FC max observée")
        expect(d.locator("[data-role='headline']")).to_contain_text("Lecture propre la plus haute")
        expect(d.locator(f"tr[data-activity='{JUMP}']")).to_contain_text("Saut de 74 bpm en 1 s")        # the API's coded flag text
        expect(d.locator(f"tr[data-activity='{NODETAIL}']")).to_contain_text("Pas de détail : non vérifié")
        expect(d.locator("[data-action='use-max-hr']")).to_contain_text("Utiliser 188 bpm comme FC max")
        shot(p, "maxhr-fr-1920")
        d.locator("footer [data-action='true']").click()
        d = open_predict(p)
        expect(d.locator("h2")).to_have_text("Prédire les temps de course")
        expect(d.locator("[data-role='predict-table'] th", has_text="Fourchette")).to_be_visible()
        expect(d.locator("[data-action='use-for-paces']")).to_have_text("Utiliser pour les allures…")
        shot(p, "predict-fr-1920")
        assert p.errors == [], p.errors
    finally:
        p.close()


def test_miles(browser, miles_server):
    p = open_profile(browser, miles_server)
    try:
        d = open_maxhr(p)
        expect(d.locator(f"tr[data-activity='{RACE}']")).to_contain_text("7.3 mi")                  # 11.8 km
        expect(d.locator("[data-role='headline']")).to_contain_text("188 bpm")                      # bpm in both
        d.locator("footer [data-action='true']").click()
        d = open_predict(p)
        expect(d.locator("[data-role='predict-table'] th", has_text="Pace /mi")).to_be_visible()
        expect(d.locator("tr[data-distance='5k'] td").nth(2)).to_have_text("7:00")                  # 4:21/km -> 7:00/mi
        expect(d.locator("tr[data-distance='5k'] th")).to_contain_text("5K")                        # race names stay
        expect(d.locator("tr[data-distance='mile'] th")).to_contain_text("Mile")
        d.locator("[data-action='show-all-efforts']").click()
        text = d.locator("[data-role='efforts']").inner_text()
        assert "1 km" not in text and "0.62 mi" not in text, text                                  # 1K efforts are for km only
        assert "Best Mile in a run" in text, text
        shot(p, "predict-miles-1920")
        no_garmin_calls()
    finally:
        p.close()
