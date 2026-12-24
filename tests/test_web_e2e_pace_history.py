"""QoL-16 end-to-end (Playwright + Chromium) against the real API on a throw-away copy of the sample season:
the Profile's planned pace changes (add with the impact line, edit, delete), the calendar's "pace" marker, the pace
methods' "Apply from: A date…", and the layout at 1920 px and ~960 px (desktop only). Skipped like the other browser
tests without Playwright, Chromium or uvicorn. ALEX_SCREENSHOTS=<folder> saves screenshots.
"""
import datetime as dt

import pytest

pytest.importorskip("playwright.sync_api", reason="Playwright is not installed (test-only)")
pytest.importorskip("uvicorn", reason="uvicorn is not installed")
from playwright.sync_api import expect  # noqa: E402

from test_web_e2e import Page, Server  # noqa: E402  (the browser fixture is conftest's, one per run)
from test_web_e2e_calendar import _PUMP, wait_for  # noqa: E402
from test_web_e2e_profile import GARMIN_EST, dialog, shot  # noqa: E402

NOW = dt.datetime(2026, 11, 4, 9, 30, 0)


@pytest.fixture
def server(tmp_path, template_folder):
    import shutil
    folder = tmp_path / "data"
    shutil.copytree(template_folder, folder)
    srv = Server(folder, tmp_path / "cfg", clock=lambda: NOW)
    yield srv
    srv.stop()


def open_page(browser, server, hash_, ready, width=1920, height=1200):
    p = Page(browser, server, width=width, height=height, now=NOW.isoformat())
    _PUMP[:] = [p]
    p.go(hash_)
    p.page.wait_for_selector(ready, timeout=15000)
    return p


def profile(server):
    return server.call("GET", "/api/profile").json()


def history(server):
    return [h for h in (profile(server).get("history") or [])]


def no_sideways(p):
    return p.no_sideways_scroll()


def test_add_edit_and_delete_a_planned_change_with_its_impact_and_marker(browser, server):
    p = open_page(browser, server, "#/profile", '[data-role="pace-history"]')
    try:
        vo2_now = profile(server)["run"]["paces"]["vo2"]
        assert p.page.locator('[data-role="no-changes"]').count() == 1
        p.page.locator('button[data-action="add-change"]').click()
        d = dialog(p)
        d.locator('[data-role="change-form"]').wait_for()
        d.locator('[data-field="history.from"] input').fill("2026-12-01")
        vo2 = d.locator('[data-field="history.run.paces.vo2"] input')
        assert vo2.get_attribute("placeholder") == vo2_now                          # the value in effect on that date
        vo2.fill("3:55")
        vo2.press("Tab")
        d.locator('[data-field="history.note"] input').fill("after the 10K")
        wait_for(lambda: d.locator('[data-role="change-impact"]').inner_text().startswith("Affects"), "the impact line")
        expect(d.locator('[data-role="change-impact"]')).to_contain_text("Feb 10", use_inner_text=True)       # the first VO2 session after Dec 1
        shot(p, "qol16-change-dialog.png")
        d.locator('[data-action="save-change"]').click()
        wait_for(lambda: history(server), "the saved change")
        [c] = history(server)
        assert c["from"] == "2026-12-01" and c["run"]["paces"] == {"vo2": "3:55"} and c["note"] == "after the 10K"
        assert c["applied"] is False and profile(server)["run"]["paces"]["vo2"] == vo2_now     # today's paces unchanged
        row = p.page.locator('[data-role="planned-changes"] li[data-change="2026-12-01"]')
        row.wait_for()
        assert f"{vo2_now} → 3:55" in row.inner_text() and "after the 10K" in row.inner_text()
        shot(p, "qol16-profile-1920.png")

        row.locator('[data-action="edit-change"]').click()
        d = dialog(p)
        d.locator('[data-field="history.run.paces.vo2"] input').fill("3:50")
        d.locator('[data-action="save-change"]').click()
        wait_for(lambda: history(server)[0]["run"]["paces"]["vo2"] == "3:50", "the edited change")

        p.go("#/calendar?date=2026-12-01")
        marker = p.page.locator('td.fc-daygrid-day[data-date="2026-12-01"] [data-role="pace-marker"]')
        marker.wait_for(timeout=15000)
        wait_for(lambda: "3:50" in (marker.get_attribute("title") or ""), "the marker to follow the edit")
        assert p.page.locator('[data-role="pace-marker"]').count() == 1
        shot(p, "qol16-calendar-marker.png")

        p.go("#/profile")
        p.page.locator('[data-role="planned-changes"] [data-action="delete-change"]').click()
        d = dialog(p)
        expect(d).to_contain_text("go back to the earlier values", use_inner_text=True)
        d.locator("[data-action='true']").click()
        wait_for(lambda: not history(server), "the deleted change")
        p.page.locator('[data-role="no-changes"]').wait_for()
        assert p.errors == [], p.errors
    finally:
        p.close()


def test_pace_methods_apply_from_a_date_opens_the_change_dialog(browser, server):
    p = open_page(browser, server, "#/profile", ".zones-table tbody tr")
    p.ctx.route("**/api/garmin/estimates", lambda r: r.fulfill(status=200, content_type="application/json", body=GARMIN_EST))
    try:
        before = profile(server)
        p.page.locator('button[data-action="compare-paces"]').click()
        p.page.wait_for_selector("dialog.dialog[open] [data-role='pace-methods'] table")
        d = dialog(p)
        d.locator('[data-action="get-garmin"]').click()
        p.page.wait_for_selector('dialog.dialog[open] th[data-method="garmin"] [data-action="use-column"]')
        d.locator('tr[data-pace="lt"] td[data-method="garmin"] button').click()
        d.locator('[data-role="apply-from"] label:has-text("A date")').click()
        d.locator('[data-role="apply-from"] input[type="date"]').fill("2026-11-20")
        d.locator("[data-action='true']").click()
        c = dialog(p)
        c.locator('[data-role="change-form"]').wait_for()
        expect(c.locator('[data-field="history.from"] input')).to_have_value("2026-11-20")
        expect(c.locator('[data-field="history.run.paces.lt"] input')).to_have_value("4:22")
        c.locator('[data-action="save-change"]').click()
        wait_for(lambda: history(server), "the planned change")
        [h] = history(server)
        assert h["from"] == "2026-11-20" and h["run"]["paces"] == {"lt": "4:22"}
        assert h["sources"] == {"run.paces.lt": {"method": "garmin", "date": "2026-10-28"}}
        after = profile(server)
        assert after["run"]["paces"] == before["run"]["paces"] and after.get("sources") == before.get("sources")
        assert p.errors == [], p.errors
    finally:
        p.close()


def test_in_miles_a_change_is_shown_and_typed_per_mile(browser, server):
    r = server.call("POST", "/api/settings/units", {"units": "imperial", "apply": True})
    assert r.status_code == 200, r.text
    prof = profile(server)
    prof["history"] = [{"from": "2026-12-01", "run": {"paces": {"vo2": "4:00"}}}]
    assert server.call("PUT", "/api/profile", prof).status_code == 200
    p = open_page(browser, server, "#/profile", '[data-role="planned-changes"]')
    try:
        part = p.page.locator('[data-part="pace.vo2"]').inner_text()
        assert part.endswith("6:26 /mi"), part                                     # 4:00 /km shown per mile
        p.page.locator('[data-action="edit-change"]').click()
        d = dialog(p)
        box = d.locator('[data-field="history.run.paces.vo2"] input')
        expect(box).to_have_value("6:26")
        box.fill("6:20")
        box.press("Tab")
        d.locator('[data-action="save-change"]').click()
        wait_for(lambda: history(server)[0]["run"]["paces"]["vo2"] != "4:00", "the edited change")
        assert history(server)[0]["run"]["paces"]["vo2"] == "3:56.1"                # stored per km, tenths (D-W251)
        assert p.errors == [], p.errors
    finally:
        p.close()


def test_the_profile_with_history_has_no_sideways_scroll_at_960_px(browser, server):
    prof = profile(server)
    prof["history"] = [{"from": "2026-11-20", "run": {"paces": {"vo2": "3:55", "5k": "4:05", "lt": "4:20"}},
                        "hr": {"max": 190}, "note": "a long note " * 6},
                       {"from": "2026-11-04", "run": {"paces": {"easy": "5:40"}}}]
    r = server.call("PUT", "/api/profile", prof)
    assert r.status_code == 200, r.text
    p = open_page(browser, server, "#/profile", '[data-role="planned-changes"]', width=960, height=900)
    try:
        assert p.page.locator('[data-role="planned-changes"] li').count() == 2
        assert no_sideways(p), "page scrolls sideways"
        p.page.locator('[data-role="planned-changes"] [data-action="edit-change"]').first.click()
        dialog(p).locator('[data-role="change-form"]').wait_for()
        width = p.js("document.querySelector('dialog.dialog[open]').getBoundingClientRect().width")
        assert 500 <= width <= 570
        assert p.eventually("(() => { const b = document.querySelector('dialog.dialog[open] .body'); return b.scrollWidth <= b.clientWidth; })()")
        shot(p, "qol16-profile-960.png")
        assert p.errors == [], p.errors
    finally:
        p.close()
