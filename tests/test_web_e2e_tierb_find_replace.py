"""Tier B end-to-end tests in a real browser (Playwright + Chromium) of QoL-10 find & replace in a range (D-W233) and
QoL-12 copy a past block to a new race (D-W234), against the real API on the self-contained workspace of
tests/tierb_fr_data.py. The server's clock and the browser's are fixed at Nov 4, 2026. Skipped like
the other browser tests when Playwright, Chromium or uvicorn are missing.

Checked: the find & replace dialog (a set found at 5 x 1000 and changed to 6 x 800: the preview rows before and after,
the frozen days said to be left alone, a row unticked, the apply, one Ctrl+Z, the chips renamed); halfway of every MLR;
a workout swap that leaves days with their own block changes until asked; light and dark themes and 1920 / 960 px
widths without sideways scrolling; the copy of a past block ending in the usual apply dialog (its anchor date, one
applied plan on the new race date, the copy kept in the library), cancelling the apply dialog removing the copy again,
and a block without a race day starting on a date. Set ALEX_SCREENSHOTS=<folder> for screenshots.
"""
import os
import shutil
from pathlib import Path

import pytest

pytest.importorskip("playwright.sync_api", reason="Playwright is not installed (test-only)")
pytest.importorskip("uvicorn", reason="uvicorn is not installed")
from playwright.sync_api import expect  # noqa: E402

from test_web_e2e import Page, Server  # noqa: E402  (the browser fixture is conftest's, one per run)
from tierb_fr_data import NOW, build  # noqa: E402

from alex.store import Store  # noqa: E402


@pytest.fixture(scope="module")
def template_folder(tmp_path_factory):
    folder = tmp_path_factory.mktemp("tierb_e2e_template")
    Store(folder).create(build())
    return folder


@pytest.fixture
def server(tmp_path, template_folder):
    folder = tmp_path / "data"
    shutil.copytree(template_folder, folder)
    srv = Server(folder, tmp_path / "cfg", clock=lambda: NOW)
    yield srv
    srv.stop()


_PUMP = []


def open_page(browser, server, hash_, ready, width=1600, height=1300, scheme="light"):
    p = Page(browser, server, scheme, width=width, height=height, now=NOW.isoformat())
    _PUMP[:] = [p]
    p.go(hash_)
    p.page.wait_for_selector(ready, timeout=15000)
    return p


def wait_for(fn, what, timeout=30.0):
    """Poll fn() while serving the page's events (its network routes are Python callbacks: a plain sleep would stall them)."""
    import time
    end = time.time() + timeout
    while time.time() < end:
        v = fn()
        if v:
            return v
        _PUMP[0].page.wait_for_timeout(100)
    raise AssertionError(f"timed out waiting for {what}")


def shot(p, name):
    folder = os.environ.get("ALEX_SCREENSHOTS")
    if folder:
        p.page.wait_for_timeout(300)
        p.page.screenshot(path=str(Path(folder) / f"e2e-tierb-{name}.png"))


def calendar(server):
    return {e["id"]: e for e in server.call("GET", "/api/calendar").json()}


def fld(p, path):
    return p.page.locator(f"dialog [data-field='{path}']")


def set_number(p, path, value):
    box = fld(p, path).locator("input")
    box.fill(str(value))
    box.press("Tab")


def set_date(p, path, value):
    box = fld(p, path).locator("input")
    box.fill(value)
    box.press("Tab")


def open_find_replace(p):
    p.page.locator("[data-action='find-replace']").click()
    p.page.wait_for_selector("dialog .find-replace")


def rows(p):
    return p.page.locator("dialog [data-role='rows'] tbody tr")


def fill_vo2_change(p, from_date="2026-08-01"):
    """The range starts at today by default; the past block comes in with an earlier first date (its days are frozen)."""
    set_date(p, "from", from_date)
    fld(p, "find.set").locator("select").select_option(label="VO2 reps")
    set_number(p, "find.reps", 5)
    set_number(p, "find.length", 1000)
    set_number(p, "change.reps", 6)
    set_number(p, "change.length", 800)
    wait_for(lambda: rows(p).count() == 7, "the preview rows")


# ============================================================================= QoL-10
def test_replace_5x1000_with_6x800_previewed_applied_and_undone_at_once(browser, server):
    before = calendar(server)
    p = open_page(browser, server, "#/calendar?date=2026-11-15", ".fc-event.chip")
    try:
        open_find_replace(p)
        expect(p.page.locator("dialog button[data-action='apply']")).to_be_disabled()           # nothing asked yet
        fill_vo2_change(p)
        summary = p.page.locator("dialog [data-role='summary']").inner_text()
        assert "7 sessions will change" in summary
        expect(p.page.locator("dialog [data-role='frozen-skipped']")).to_contain_text("10 days before today or frozen were left as they were", use_inner_text=True)
        row = p.page.locator("dialog tr[data-id='c_vo2001']")
        assert "VO2 5×1000 m" in row.locator(".fr-before").inner_text() and "VO2 6×800 m" in row.locator(".fr-after").inner_text()
        assert row.locator("td").nth(1).inner_text().startswith("Tue, Nov 10")
        assert p.page.locator("dialog tr[data-id='c_vo2002']").count() == 0                   # already 6 x 800
        shot(p, "find-replace-preview")
        p.page.locator("dialog tr[data-id='c_vo2005'] input[type='checkbox']").uncheck()       # leave Dec 8 alone
        wait_for(lambda: "Change 6 sessions" in p.page.locator("dialog button[data-action='apply']").inner_text(), "the apply count")
        nb = len(server.call("GET", "/api/changes").json()["changes"])
        p.page.locator("dialog button[data-action='apply']").click()
        wait_for(lambda: calendar(server)["c_vo2001"]["overrides"].get("b3", {}).get("params", {}).get("reps") == 6, "the change")
        after = calendar(server)
        assert after["c_vo2005"] == before["c_vo2005"]                                          # unticked
        assert {k: after["c_tod001"]["overrides"]["b3"]["params"][k] for k in ("reps", "length")} == {"reps": 6, "length": 800}   # today is not frozen
        for eid, e in before.items():
            if e["frozen"]:
                assert after[eid] == e                                                          # frozen days never change
        assert len(server.call("GET", "/api/changes").json()["changes"]) == nb + 1              # ONE change
        p.page.wait_for_selector("dialog", state="detached")
        p.page.wait_for_selector(".toast .msg:has-text('Changed 6 sessions')")
        wait_for(lambda: p.page.locator(".fc-event[data-entry='c_vo2001']").get_attribute("title") and "6×800 m" in p.page.locator(".fc-event[data-entry='c_vo2001']").get_attribute("title"), "the chip renamed")
        wait_for(lambda: "Find and replace" in ((p.js("window.alex.state.changes && window.alex.state.changes.undo_label")) or ""), "the undo label")
        p.page.locator("body").press("Control+z")                                               # one Ctrl+Z undoes all of it
        wait_for(lambda: calendar(server) == before, "everything back as it was")
        assert p.errors == [], p.errors
    finally:
        p.close()


def test_halfway_of_every_mlr(browser, server):
    p = open_page(browser, server, "#/calendar?date=2026-11-15", ".fc-event.chip")
    try:
        open_find_replace(p)
        fld(p, "find.workout").locator("select").select_option(label="MLR")
        fld(p, "change.halfway").locator("select").select_option(label="Off")
        wait_for(lambda: rows(p).count() == 2, "the two MLR days that change")
        expect(p.page.locator("dialog [data-role='summary']")).to_contain_text("1 found session is already as asked", use_inner_text=True)
        text = p.page.locator("dialog tr[data-id='c_mlr003']").inner_text()
        assert "Halfway split: On → Off" in text and "½" in p.page.locator("dialog tr[data-id='c_mlr003'] .fr-before").inner_text()
        p.page.locator("dialog button[data-action='apply']").click()
        wait_for(lambda: calendar(server)["c_mlr003"]["halfway"] is False, "halfway off")
        assert calendar(server)["c_mlr001"]["halfway"] is False
        assert p.errors == [], p.errors
    finally:
        p.close()


def test_an_out_of_range_number_is_a_field_error_not_dropped(browser, server):
    """Fix pack 2 m18: reps 0 (or recovery 0 %) was dropped silently, so the find widened to every rep count and the
    apply could change days the user didn't ask for. It is now a field error that blocks the preview and the apply."""
    p = open_page(browser, server, "#/calendar?date=2026-11-15", ".fc-event.chip")
    try:
        open_find_replace(p)
        fill_vo2_change(p)
        apply_btn = p.page.locator("dialog button[data-action='apply']")
        expect(apply_btn).to_be_enabled()
        set_number(p, "find.reps", 0)
        hint = p.page.locator("dialog [data-role='hint']")
        wait_for(lambda: hint.count() and "out of range" in hint.inner_text(), "the hint")
        expect(fld(p, "find.reps").locator("input")).to_have_attribute("aria-invalid", "true")
        assert rows(p).count() == 0
        expect(apply_btn).to_be_disabled()
        set_number(p, "find.reps", 5)
        wait_for(lambda: rows(p).count() == 7, "the preview back")
        set_number(p, "change.recovery_pct", 0)
        wait_for(lambda: hint.count() and "out of range" in hint.inner_text(), "the hint for 0 %")
        expect(apply_btn).to_be_disabled()
        assert p.errors == [], p.errors
    finally:
        p.close()


def test_the_tier_b_buttons_follow_the_read_only_state_after_mount(browser, server):
    """Fix pack 2 m19: the find-and-replace and copy buttons kept the read-only state they had when the calendar was
    drawn; losing the lock (or getting it back by Take over) didn't change them."""
    import datetime as dt
    import json
    p = open_page(browser, server, "#/calendar?date=2026-11-15", ".fc-event.chip")
    try:
        fr = p.page.locator("[data-action='find-replace']")
        copy = p.page.locator(".tierb-plan-tools [data-action='copy-plan']")
        expect(fr).to_be_enabled()
        expect(copy).to_be_enabled()
        now = dt.datetime.now().replace(microsecond=0).isoformat()
        lock = {"host": "LAPTOP-X", "user": "someone", "pid": 4242, "session": "other-session", "app_version": "0.0.0",
                "opened_at": now, "heartbeat_at": now}
        (server.folder / "workspace.lock").write_text(json.dumps(lock), encoding="utf-8")
        p.js("""() => window.alex.api.get('/api/settings').then(s => window.alex.api.put('/api/settings', {...s, fill_min_km: 2})).catch(() => null)""")
        bar = p.page.locator('.banner[data-banner="lock"]')
        bar.wait_for(timeout=20000)
        expect(fr).to_be_disabled()
        expect(copy).to_be_disabled()
        bar.locator("button", has_text="Take over").click()
        p.page.locator("dialog[open] button", has_text="Take over").click()
        bar.wait_for(state="detached", timeout=20000)
        expect(fr).to_be_enabled()
        expect(copy).to_be_enabled()
    finally:
        p.close()


def test_a_workout_swap_leaves_days_with_their_own_changes_until_asked(browser, server):
    p = open_page(browser, server, "#/calendar?date=2026-11-15", ".fc-event.chip")
    try:
        open_find_replace(p)
        fld(p, "find.workout").locator("select").select_option(label="VO2")
        fld(p, "change.workout").locator("select").select_option(label="General aerobic")
        wait_for(lambda: rows(p).count() == 4, "the four plain VO2 days")
        expect(p.page.locator("dialog [data-role='own-skipped']")).to_contain_text("4 days with their own block changes were left alone", use_inner_text=True)
        expect(p.page.locator("dialog [data-field='change.set'] select")).to_be_disabled()          # the workout and a set change don't mix
        p.page.locator("dialog [data-role='reset-own'] input").check()
        wait_for(lambda: rows(p).count() == 8, "the days with their own changes too")
        assert p.page.locator("dialog [data-role='own-skipped']").count() == 0
        p.page.locator("dialog button[data-action='apply']").click()
        wait_for(lambda: calendar(server)["c_vo2002"]["workout"] == "wo_ga", "the swap")
        after = calendar(server)
        assert after["c_vo2002"]["overrides"] == {} and after["c_vo2004"]["removed"] == [] and after["c_vo2002"]["km"] == 12
        assert after["c_p00001"]["workout"] == "wo_vo2"                                         # a frozen past day: untouched
        assert p.errors == [], p.errors
    finally:
        p.close()


def test_the_dialog_in_an_applied_plan_scope_and_a_message_when_nothing_matches(browser, server):
    p = open_page(browser, server, "#/calendar?date=2026-11-15", ".fc-event.chip")
    try:
        open_find_replace(p)
        fld(p, "scope").locator("select").select_option(label="An applied plan")
        fld(p, "find.workout").locator("select").select_option(label="VO2")
        fld(p, "change.halfway").locator("select").select_option(label="On")
        wait_for(lambda: rows(p).count() == 2, "the plan's two VO2 days")
        assert {r.get_attribute("data-id") for r in rows(p).all()} == {"c_7f3a9c01", "c_l0c4lb01"}
        fld(p, "find.workout").locator("select").select_option(label="MLR")
        wait_for(lambda: p.page.locator("dialog [data-role='none-found']").count() == 1, "the nothing-found message")
        expect(p.page.locator("dialog button[data-action='apply']")).to_be_disabled()
        assert p.errors == [], p.errors
    finally:
        p.close()


def test_the_dialog_is_readable_dark_at_960_px_without_sideways_scrolling(browser, server):
    scheme, width, height = "dark", 960, 900          # light at 1920 is what the other find-and-replace tests use
    p = open_page(browser, server, "#/calendar?date=2026-11-15", ".fc-event.chip", width=width, height=height, scheme=scheme)
    try:
        open_find_replace(p)
        fill_vo2_change(p)
        body = p.page.locator("dialog .body")
        assert body.evaluate("el => el.scrollWidth <= el.clientWidth + 1"), "the dialog scrolls sideways"
        table = p.page.locator("dialog .fr-table")
        assert table.evaluate("el => el.scrollWidth <= el.clientWidth + 1"), "the preview table scrolls sideways"
        expect(p.page.locator("dialog button[data-action='apply']")).to_be_visible()
        shot(p, f"find-replace-{scheme}-{width}")
        assert p.errors == [], p.errors
    finally:
        p.close()


# ============================================================================= QoL-12
def plans(server):
    return server.call("GET", "/api/plans").json()


def instances(server):
    return {r["instance"]["id"]: r for r in server.call("GET", "/api/calendar/instances").json()}


def pick_block(p, text):
    """Pick the quick-pick option whose label contains `text` (the applied plans come before the phases)."""
    sel = fld(p, "pick").locator("select")
    value = sel.locator("option", has_text=text).first.get_attribute("value")
    sel.select_option(value=value)


def open_copy(p):
    p.page.locator("[data-action='copy-plan']").first.click()
    p.page.wait_for_selector("dialog .copy-plan")


def test_copy_the_marathon_block_to_a_new_race_ends_in_the_usual_apply_dialog(browser, server):
    p = open_page(browser, server, "#/plans", ".lib-import [data-action='copy-plan']")
    try:
        names_before = {x["name"] for x in plans(server)}
        inst_before = set(instances(server))
        cal_before = calendar(server)
        open_copy(p)
        expect(p.page.locator("dialog button[data-action='copy']")).to_be_disabled()                # no block yet
        pick_block(p, "Marathon block")
        assert fld(p, "pick").locator("select option:checked").inner_text().startswith("Marathon block")
        wait_for(lambda: "31 sessions" in p.page.locator("dialog [data-role='block-info']").inner_text(), "the block's sessions")
        assert fld(p, "from").locator("input").input_value() == "2026-08-03" and fld(p, "to").locator("input").input_value() == "2026-10-11"
        assert fld(p, "race").locator("select option:checked").inner_text().endswith("🏁") and "Oct 11" in fld(p, "race").locator("select option:checked").inner_text()
        expect(fld(p, "new_date").locator("input")).to_have_value("2027-10-10")                # a year on, the same weekday
        expect(p.page.locator("dialog .copy-plan .callout")).to_contain_text("1 other race session in the block becomes a tune-up race", use_inner_text=True)
        set_date(p, "new_date", "2027-08-15")
        fld(p, "name").locator("input").fill("Marathon 2027")
        shot(p, "copy-plan")
        p.page.locator("dialog button[data-action='copy']").click()
        # the usual apply dialog opens on the new race date, with its preview
        p.page.wait_for_selector("dialog .apply-dialog [data-role='summary']", timeout=20000)
        expect(p.page.locator("dialog [data-field='anchor_date'] input")).to_have_value("2027-08-15")
        assert p.page.locator("dialog [data-field='anchor'] select option:checked").inner_text().startswith("Race date")
        wait_for(lambda: "31" in p.page.locator("dialog button[data-action='apply']").inner_text(), "the apply preview")
        made = next(x for x in plans(server) if x["name"] == "Marathon 2027")
        assert made["weeks"] == 10 and made["anchor"] == "race"
        assert sorted(d["race"] for d in made["days"] if d.get("race")) == ["final", "tune_up"]
        assert calendar(server) == cal_before                                                   # nothing applied yet
        shot(p, "copy-plan-apply")
        p.page.locator("dialog button[data-action='apply']").click()
        new = wait_for(lambda: [r for i, r in instances(server).items() if i not in inst_before], "the applied plan")[0]
        assert new["plan_name"] == "Marathon 2027" and new["final_race_date"] == "2027-08-15" and new["entries"] == 31
        assert {x["name"] for x in plans(server)} == names_before | {"Marathon 2027"}           # the copy stays in the library
        wait_for(lambda: f"instance={new['instance']['id']}" in p.js("location.hash"), "the calendar with the plan highlighted")
        assert p.errors == [], p.errors
    finally:
        p.close()


def test_cancelling_the_apply_dialog_removes_the_copy_again(browser, server):
    p = open_page(browser, server, "#/calendar?date=2026-11-15", "[data-role='plan-library'] [data-action='copy-plan']")
    try:
        names_before = {x["name"] for x in plans(server)}
        cal_before = calendar(server)
        open_copy(p)
        pick_block(p, "Marathon block")
        wait_for(lambda: "31 sessions" in p.page.locator("dialog [data-role='block-info']").inner_text(), "the block")
        p.page.locator("dialog button[data-action='copy']").click()
        p.page.wait_for_selector("dialog .apply-dialog [data-role='summary']", timeout=20000)
        assert any(x["name"].endswith("(copy)") for x in plans(server))                         # the apply needs a library plan
        p.page.locator("dialog button[data-action='cancel']").click()
        p.page.wait_for_selector(".toast .msg:has-text('was removed again')")
        wait_for(lambda: {x["name"] for x in plans(server)} == names_before, "the copy removed")
        assert calendar(server) == cal_before and not [i for i in instances(server) if i == "none"]
        assert p.errors == [], p.errors
    finally:
        p.close()


def test_a_block_without_a_race_day_starts_52_weeks_after_its_first_session(browser, server):
    """Fix pack 2 m20 (D-W235): the default start was 364 days after the typed "from" (Sat Aug 1), not after the first
    session (Tue Aug 4), so the copy could land 53 weeks later."""
    p = open_page(browser, server, "#/plans", ".lib-import [data-action='copy-plan']")
    try:
        open_copy(p)
        set_date(p, "from", "2026-08-01")
        set_date(p, "to", "2026-08-23")
        wait_for(lambda: "9 sessions" in p.page.locator("dialog [data-role='block-info']").inner_text(), "three weeks")
        expect(fld(p, "race").locator("select option:checked")).to_contain_text("No race day", use_inner_text=True)
        expect(fld(p, "new_date").locator("input")).to_have_value("2027-08-03")          # a Tuesday, 52 weeks on
        assert p.errors == [], p.errors
    finally:
        p.close()


def test_a_block_without_a_race_day_starts_on_a_date(browser, server):
    p = open_page(browser, server, "#/plans", ".lib-import [data-action='copy-plan']")
    try:
        open_copy(p)
        set_date(p, "from", "2026-08-03")
        set_date(p, "to", "2026-08-23")
        wait_for(lambda: "9 sessions" in p.page.locator("dialog [data-role='block-info']").inner_text(), "three weeks")
        expect(fld(p, "race").locator("select option:checked")).to_contain_text("No race day", use_inner_text=True)
        assert fld(p, "new_date").locator("label").inner_text().startswith("New start date")
        set_date(p, "new_date", "2027-01-11")
        p.page.locator("dialog button[data-action='copy']").click()
        p.page.wait_for_selector("dialog .apply-dialog [data-role='summary']", timeout=20000)
        assert p.page.locator("dialog [data-field='anchor'] select option:checked").inner_text().startswith("Start date")
        expect(p.page.locator("dialog [data-field='anchor_date'] input")).to_have_value("2027-01-11")
        made = next(x for x in plans(server) if x["name"].endswith("(copy)"))
        assert made["anchor"] == "start" and made["weeks"] == 3 and not [d for d in made["days"] if d.get("race")]
        p.page.locator("dialog button[data-action='cancel']").click()
        wait_for(lambda: not any(x["name"].endswith("(copy)") for x in plans(server)), "the copy removed")
        assert p.errors == [], p.errors
    finally:
        p.close()
