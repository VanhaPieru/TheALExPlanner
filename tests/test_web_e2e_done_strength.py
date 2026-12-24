"""WP17 M7 D4 in a real browser: a done strength session, set by set (docs/planned-vs-done.md#strength), at 1920 and 960 px,
French included. The server is that of tests/test_web_e2e_bike.py, Garmin is the fake one, and **the sets are made up**
(tests/test_wp17_done_strength.py). Set ALEX_SCREENSHOTS=<folder> for screenshots."""
import pytest

pytest.importorskip("playwright.sync_api", reason="Playwright is not installed (test-only)")
pytest.importorskip("uvicorn", reason="uvicorn is not installed")

from playwright.sync_api import expect  # noqa: E402

from test_web_e2e_bike import WIDTHS, FakeGarmin, no_overflow, ok, open_page, put_profile, server, shot  # noqa: E402,F401
from test_web_e2e_done_bike import day, read, table  # noqa: E402
from test_wp17_done_strength import DAY, lifted  # noqa: E402
from test_wp17_strength import FakeSite  # noqa: E402

from alex.sports import strength_done as SD  # noqa: E402

#: (step number, reps, seconds, kg): the session of planned-vs-done.md#strength as somebody did it, and one set more.
DONE = [(0, 8, 30, 20), (0, 8, 31, 20), (0, 6, 28, 17.5), (3, 12, 25), (3, 12, 24), (3, 0, 26),
        (6, 0, 40), (7, 0, 38), (6, 0, 40), (7, 0, 35), (10, 0, 20), (10, 0, 22), (None, 15, 33)]


def strength_day(server, rows=DONE, sets=None):                                           # noqa: F811
    """A strength session of four lines on DAY, done with ``rows``: its id and the activity's."""
    server.state.exercise_fetch = FakeSite()
    put_profile(server, sports=["run", "strength"])
    new = [{"id": f"new:{k}", "name": name} for k, name in enumerate(("Step-up", "Calf raise", "Side plank", "Dead bug"))]

    def line(k, n, sets_, unit="reps", **kw):
        return {"id": f"b{k + 1}", "kind": "exercise", "exercise": f"new:{k}", "sets": sets_, "length": n, "unit": unit, **kw}
    w = ok(server.call("POST", "/api/workouts", {
        "id": "", "name": "Strength A", "sport": "strength", "type": "strength", "name_pattern": "", "description": "",
        "halfway": False, "new_exercises": new, "blocks": [
            line(0, 8, 3, load="20 kg"), line(1, 12, 3, per_side=True, load="backpack"), line(2, 40, 2, "s", per_side=True),
            line(3, 10, 3)]}))
    sid = ok(server.call("POST", "/api/calendar", {"id": "", "date": DAY, "sport": "strength", "workout": w["id"]}))["id"]
    aid = lifted(DAY, rows, sets=sets)
    read(server)
    return sid, aid


@pytest.mark.parametrize("locale", ["en-US", "fr-CA"])
@pytest.mark.parametrize("width", WIDTHS)
def test_a_strength_session_set_by_set(browser, server, width, locale, monkeypatch):      # noqa: F811
    monkeypatch.setattr(SD, "GARMIN_WEIGHT_KG", 0.001)                                     # as if the unit were known
    sid, _ = strength_day(server)
    p, done, _asked = day(browser, server, sid, width, locale)
    fr = locale == "fr-CA"
    try:
        head = ["Exercice", "Prévu", "Réalisé", "Charge", "Séries"] if fr else ["Exercise", "Planned", "Done", "Load", "Sets"]
        loads = "20 / 20 / 17,5 kg" if fr else "20 / 20 / 17.5 kg"
        of, side = ("sur", "chaque côté") if fr else ("of", "each side")
        rows = table(done, "lines")
        wide = [["Step-up", "3 × 8 · 20 kg", "8 / 8 / 6", loads, f"3 {of} 3"],
                [f"Calf raise, {side}", "3 × 12 · backpack", "12 / 12 / —", "", f"3 {of} 3"],
                [f"Side plank, {side}", "2 × 0:40", "0:40 / 0:38 / 0:40 / 0:35", "", f"4 {of} 4"],
                ["Dead bug", "3 × 10", "2 séries" if fr else "2 sets", "", f"2 {of} 3"],
                ["Autres séries" if fr else "Other sets", "", "15", "", "1"]]
        if width == 1920:
            assert rows == [head, *wide]
        else:                                                                               # the load under the sets
            assert [[x[k] for k in (0, 1, 2, 4)] for x in rows] == [
                [x[0], x[1], f"{x[2]} {x[3]}".strip() if x is not head else x[2], x[4]] for x in [head, *wide]]
        lines = done.locator('[data-role="lines"]')
        expect(lines.locator("th.load")).to_be_visible(visible=width == 1920)
        expect(lines.get_by_title("non compté par la montre" if fr else "not counted by the watch")).to_have_count(2)
        assert "✓" not in lines.inner_text() and lines.locator(".in-target").count() == 0
        for gone in ("steps", "laps", "chart", "no-detail", "load-unknown", "sets-only"):
            expect(done.locator(f'[data-role="{gone}"]')).to_have_count(0)
        expect(done.locator('[data-role="compare"]')).to_have_count(1)
        expect(done.locator('[data-action="fetch"]')).to_have_count(0)
        no_overflow(p)
        lines.scroll_into_view_if_needed()
        shot(p, f"done-strength-{width}-{locale[:2]}")
        assert p.errors == [] and p.external == []
    finally:
        p.close()


@pytest.mark.parametrize("locale", ["en-US", "fr-CA"])
@pytest.mark.parametrize("width", WIDTHS)
def test_weights_of_an_unknown_unit_and_sets_that_fit_nothing(browser, server, width, locale):      # noqa: F811
    sid, _ = strength_day(server, [(None, 8, 30, 20), (None, 0, 45), (None, 1, 12)])
    p, done, _asked = day(browser, server, sid, width, locale)
    fr = locale == "fr-CA"
    try:
        expect(done.locator('[data-role="sets-only"]')).to_contain_text("ne correspondent pas aux exercices prévus" if fr
                                                                        else "don't line up with the planned exercises")
        assert done.locator('[data-role="sets"] li').all_inner_texts() == (
            ["Série 1 · 8 répétitions", "Série 2 · 0:45", "Série 3 · 1 répétition"] if fr
            else ["Set 1 · 8 reps", "Set 2 · 0:45", "Set 3 · 1 rep"])
        expect(done.locator('[data-role="load-unknown"]')).to_contain_text("leur unité" if fr else "their unit")
        assert "20000" not in done.inner_text()
        no_overflow(p)
        shot(p, f"done-strength-alone-{width}-{locale[:2]}")
        assert p.errors == []
    finally:
        p.close()


@pytest.mark.parametrize("width", WIDTHS)
def test_sets_that_were_never_read_come_with_one_click(browser, server, width):           # noqa: F811
    """An activity read in full before the sets were kept (the call failed here): what it showed, a sentence and the button."""
    FakeGarmin.fail_at("get_activity_exercise_sets", 1, kind="error")
    sid, aid = strength_day(server)
    p, done, _asked = day(browser, server, sid, width)
    try:
        expect(done.locator('[data-role="no-detail"]')).to_contain_text("The sets of this activity aren't on this PC yet")
        expect(done.locator('[data-role="lines"]')).to_have_count(0)
        expect(done.locator('[data-role="laps"]')).to_have_count(1)
        button = done.locator('[data-action="fetch"]')
        assert "6 requests" in button.get_attribute("title")
        shot(p, f"done-strength-not-read-{width}")
        button.click()
        expect(done.locator('[data-role="lines"] tbody tr')).to_have_count(5)
        expect(done.locator('[data-role="no-detail"]')).to_have_count(0)
        expect(button).to_have_count(0)
        expect(done.locator('[data-role="lines"] th.load')).to_have_count(0)                # no unit: no column, one line
        expect(done.locator('[data-role="load-unknown"]')).to_have_count(1)
        assert FakeGarmin.CALLS["get_activity_exercise_sets"] == 2
        shot(p, f"done-strength-no-load-{width}")
        assert p.errors == []
    finally:
        p.close()


def test_without_any_set_the_headline_and_the_comparison_alone(browser, server):          # noqa: F811
    sid, _ = strength_day(server, sets=[])
    p, done, _asked = day(browser, server, sid, 960)
    try:
        expect(done.locator('[data-role="compare"]')).to_have_count(1)
        for gone in ("lines", "sets", "steps", "laps", "no-detail"):
            expect(done.locator(f'[data-role="{gone}"]')).to_have_count(0)
        shot(p, "done-strength-no-sets-960")
        assert p.errors == []
    finally:
        p.close()


@pytest.mark.parametrize("width", WIDTHS)
def test_the_popup_of_an_activity_no_session_took(browser, server, width):                # noqa: F811
    put_profile(server, sports=["run", "strength"])
    lifted(DAY, [(None, 8, 30), (None, 10, 31)])
    read(server)
    p = open_page(browser, server, "#/calendar?date=2026-11-04", ".calendar-box .fc-event.chip-activity.extra", width)
    try:
        p.page.locator(".calendar-box .fc-event.chip-activity.extra").first.click()
        box = p.page.locator('[data-role="activity-done"]')
        expect(box.locator('[data-role="sets"] li')).to_have_text(["Set 1 · 8 reps", "Set 2 · 10 reps"])
        expect(box.locator('[data-role="sets-only"]')).to_have_count(0)                     # no plan to line up with
        expect(box.locator("h4")).to_have_text(["Sets"])
        shot(p, f"done-strength-popup-{width}")
        assert p.errors == []
    finally:
        p.close()
