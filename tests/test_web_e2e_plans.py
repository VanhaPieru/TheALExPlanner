"""WP10 end-to-end tests of the plan builder, the apply dialog and the applied-plan actions in a real browser
(Playwright + Chromium), against the real API on a throw-away copy of the sample season. Skipped like
tests/test_web_e2e.py when Playwright, Chromium or uvicorn are missing. The server's clock and the browser's are fixed
at Nov 4, 2026.

Checked: the builder edits a cell with the day editor into its draft, saves it with Save and keeps it after a reload
(and copy / paste of a day, a week inserted, Ctrl+Z; WP10c: Discard, the navigate-away prompt, a double cell); a plan made from calendar weeks with its final race; the apply dialog with a day
shift, the shakeout on the final race day as a conflict and its decision; a plan dragged from the calendar's sidebar
onto a date; an applied plan day-shifted and removed from the calendar; save back to the plan with the diff first; the
phase totals on the calendar (WP11). Set ALEX_SCREENSHOTS=<folder> for screenshots of the builder and the dialogs.
"""
import datetime as dt
import os
import shutil
from pathlib import Path

import pytest

from conftest import SAMPLE_MARATHON_DAYS

pytest.importorskip("playwright.sync_api", reason="Playwright is not installed (test-only)")
pytest.importorskip("uvicorn", reason="uvicorn is not installed")
from playwright.sync_api import expect  # noqa: E402

from test_web_e2e import Page, Server, settled_box  # noqa: E402  (the browser fixture is conftest's, one per run)

NOW = dt.datetime(2026, 11, 4, 9, 30, 0)
WEEKDAYS = ("Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun")
TINY = {"id": "", "name": "Tiny four", "sport": "run", "weeks": 4, "anchor": "start", "week_labels": ["A", "B", "C", "D"],
        "days": [{"week": w, "weekday": wd, "workout": "wo_ga", "km": 8 + w} for w in (1, 2, 3, 4) for wd in ("Tue", "Thu")]}


@pytest.fixture
def server(tmp_path, template_folder):
    folder = tmp_path / "data"
    shutil.copytree(template_folder, folder)
    srv = Server(folder, tmp_path / "cfg", clock=lambda: NOW)
    yield srv
    srv.stop()


_PUMP = []


def open_page(browser, server, hash_, ready, width=1600, height=1300):
    p = Page(browser, server, width=width, height=height, now=NOW.isoformat())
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


def plan(server, pid):
    return server.call("GET", f"/api/plans/{pid}").json()


def instances(server):
    return {r["instance"]["id"]: r for r in server.call("GET", "/api/calendar/instances").json()}


def shot(p, name):
    folder = os.environ.get("ALEX_SCREENSHOTS")
    if folder:
        p.page.wait_for_timeout(300)
        p.page.screenshot(path=str(Path(folder) / f"e2e-plans-{name}.png"))


def cell(p, week, weekday):
    return p.page.locator(f'.planGrid [role="gridcell"][data-week="{week}"][data-weekday="{weekday}"]')


def save_plan(p):
    """WP10c (D-W194): the builder's edits wait in a draft; Save writes them (one undoable change)."""
    btn = p.page.locator(".plan-head [data-action='save-plan']")
    wait_for(lambda: not btn.is_disabled(), "unsaved changes to save")
    btn.click()
    wait_for(lambda: p.page.locator(".plan-head [data-role='unsaved']").count() == 0, "the plan saved")


def make_tiny(server):
    r = server.call("POST", "/api/plans", TINY)
    assert r.status_code == 201, r.text
    return r.json()


# ----------------------------------------------------------------------------- the builder
def test_builder_edit_save_and_reload(browser, server):
    made = make_tiny(server)
    p = open_page(browser, server, f"#/plans/{made['id']}", ".planGrid [role='gridcell']")
    try:
        assert cell(p, 1, "Tue").inner_text().strip().endswith("9")              # "GA 9" from the engine's name
        # edit a cell with the day editor: km 9 -> 12, mark it as a tune-up race
        cell(p, 1, "Tue").dblclick()
        p.page.wait_for_selector("dialog .day-editor [data-field='km'] input")
        km = p.page.locator("dialog .day-editor [data-field='km'] input")
        km.fill("12")
        km.press("Tab")
        p.page.locator("dialog .day-editor [data-field='race'] select").select_option(label="Tune-up race")
        shot(p, "day-editor")
        p.page.locator("dialog button[data-action='save']").click()
        # the day editor's Save writes into the draft: nothing on the server until the plan's Save
        wait_for(lambda: p.page.locator(".plan-head [data-role='unsaved']").count() == 1, "the unsaved tag")
        assert next(d for d in plan(server, made["id"])["days"] if (d["week"], d["weekday"]) == (1, "Tue"))["km"] == 9
        save_plan(p)
        day = wait_for(lambda: next((d for d in plan(server, made["id"])["days"] if (d["week"], d["weekday"]) == (1, "Tue") and d["km"] == 12), None), "the saved day")
        assert day["race"] == "tune_up"
        # a new day on an empty cell
        cell(p, 2, "Sat").click()
        p.page.keyboard.press("Enter")
        p.page.wait_for_selector("dialog .day-editor [data-field='km'] input")
        p.page.locator("dialog .day-editor [data-field='km'] input").fill("15")
        p.page.locator("dialog .day-editor [data-field='km'] input").press("Tab")
        p.page.locator("dialog button[data-action='save']").click()
        save_plan(p)
        wait_for(lambda: any((d["week"], d["weekday"], d["km"]) == (2, "Sat", 15) for d in plan(server, made["id"])["days"]), "the new day")
        # copy / paste a day with the keyboard, insert a week, then undo the insert
        cell(p, 1, "Tue").click()
        p.page.keyboard.press("Control+c")
        cell(p, 3, "Sat").click()
        p.page.keyboard.press("Control+v")
        save_plan(p)
        wait_for(lambda: any((d["week"], d["weekday"], d["km"]) == (3, "Sat", 12) for d in plan(server, made["id"])["days"]), "the pasted day")
        pasted = next(d for d in plan(server, made["id"])["days"] if (d["week"], d["weekday"]) == (3, "Sat"))
        assert pasted["race"] == "tune_up" and pasted["id"] != day["id"]
        cell(p, 2, "Tue").click()
        p.page.locator(".plan-bar [data-action='insert-before']").click()
        save_plan(p)
        wait_for(lambda: plan(server, made["id"])["weeks"] == 5, "the inserted week")
        after = plan(server, made["id"])
        assert not [d for d in after["days"] if d["week"] == 2] and after["week_labels"][:3] == ["A", None, "B"]
        wait_for(lambda: "Edit plan" in (p.js("window.alex.state.changes && window.alex.state.changes.undo_label") or ""), "the undo label")
        p.page.locator("body").press("Control+z")
        wait_for(lambda: plan(server, made["id"])["weeks"] == 4, "the undo")
        wait_for(lambda: p.page.locator(".planGrid .wk-head").count() == 4, "the grid after the undo")
        # reload: the edits are there
        p.page.reload()
        p.page.wait_for_selector("html[data-ready='1']")
        p.go(f"#/plans/{made['id']}")
        p.page.wait_for_selector(".planGrid [role='gridcell']")
        wait_for(lambda: "12" in cell(p, 1, "Tue").inner_text() and "Tune-up" in cell(p, 1, "Tue").inner_text(), "the edit after a reload")
        assert "15" in cell(p, 2, "Sat").inner_text() and "12" in cell(p, 3, "Sat").inner_text()
        shot(p, "builder")
        assert p.errors == [], p.errors
    finally:
        p.close()


def test_week_label_final_race_and_save_day_as_workout(browser, server):
    made = make_tiny(server)
    p = open_page(browser, server, f"#/plans/{made['id']}", ".planGrid [role='gridcell']")
    try:
        # the final race makes the plan race-anchored
        cell(p, 4, "Thu").click()
        p.page.locator(".plan-bar [data-action='final-race']").click()
        save_plan(p)
        wait_for(lambda: plan(server, made["id"])["anchor"] == "race", "the race anchor")
        assert [(d["week"], d["weekday"]) for d in plan(server, made["id"])["days"] if d.get("race") == "final"] == [(4, "Thu")]
        wait_for(lambda: "4" in p.page.locator("[data-role='final-race']").inner_text(), "the final race in the details")
        # a week label and phase
        p.page.locator(".planGrid .wk-head[data-week='3']").dblclick()
        p.page.wait_for_selector("dialog [data-field='label'] input")
        p.page.locator("dialog [data-field='label'] input").fill("Taper")
        p.page.locator("dialog [data-field='phase'] input").fill("Race block")
        p.page.locator("dialog button[data-action='save']").click()
        save_plan(p)
        wait_for(lambda: plan(server, made["id"])["week_labels"][2] == "Taper", "the label")
        assert plan(server, made["id"])["week_phases"] == [None, None, "Race block", None]
        # save a day as a new workout from the day editor
        cell(p, 1, "Thu").dblclick()
        p.page.wait_for_selector("dialog .day-editor [data-action='save-as']")
        p.page.locator("dialog .day-editor [data-action='save-as']").click()
        p.page.wait_for_function("document.querySelectorAll('dialog[open]').length === 2")
        p.page.locator("dialog:last-of-type input").last.fill("Plan GA day")
        p.page.locator("dialog:last-of-type button[data-action='ok']").click()
        wait_for(lambda: server.call("GET", "/api/workouts/wo_plan_ga_day").status_code == 200, "the new workout")
        wait_for(lambda: next(d for d in plan(server, made["id"])["days"] if (d["week"], d["weekday"]) == (1, "Thu"))["workout"] == "wo_plan_ga_day", "the relinked day")
        assert p.errors == [], p.errors
    finally:
        p.close()


def test_create_a_plan_from_the_calendar(browser, server):
    p = open_page(browser, server, "#/plans", ".lib-actions [data-action='from-calendar']")
    try:
        p.page.locator(".lib-actions [data-action='from-calendar']").click()
        p.page.wait_for_selector("dialog .from-calendar")
        frm = p.page.locator("dialog [data-field='from'] input")
        frm.fill("2027-01-25")
        frm.press("Tab")
        to = p.page.locator("dialog [data-field='to'] input")
        to.fill("2027-04-11")
        to.press("Tab")
        p.page.wait_for_selector("dialog [data-role='range-sessions'] tr[data-date='2027-04-11']")
        p.page.locator("dialog [data-field='name'] input").fill("Half again")
        p.page.locator("dialog tr[data-date='2027-04-11'] select").select_option(label="Final race")
        p.page.locator("dialog tr[data-date='2027-03-27'] select").select_option(label="Tune-up race")
        shot(p, "from-calendar")
        p.page.locator("dialog button[data-action='create']").click()
        made = wait_for(lambda: next((x for x in server.call("GET", "/api/plans").json() if x["name"] == "Half again"), None), "the plan")
        assert made["anchor"] == "race" and made["weeks"] == 11
        races = {(d["week"], d["weekday"]): d["race"] for d in made["days"] if d.get("race")}
        assert races == {(11, "Sun"): "final", (9, "Sat"): "tune_up"}
        wait_for(lambda: p.js("location.hash") == f"#/plans/{made['id']}", "the new plan opens")
        p.page.wait_for_selector(".planGrid [role='gridcell'].final")
        assert p.errors == [], p.errors
    finally:
        p.close()


# ----------------------------------------------------------------------------- the apply dialog
def test_apply_with_a_day_shift_and_a_race_day_conflict(browser, server):
    p = open_page(browser, server, "#/plans/plan_marathon_16w", ".plan-head [data-action='apply']")
    try:
        p.page.locator(".plan-head [data-action='apply']").click()
        p.page.wait_for_selector("dialog .apply-dialog [data-role='summary']")
        d = p.page.locator("dialog [data-field='anchor_date'] input")
        d.fill("2028-08-20")
        d.press("Tab")
        p.page.locator("dialog [data-role='day-shift']").fill("1")
        conflict = p.page.locator("dialog [data-role='conflicts'] li.conflict")
        wait_for(lambda: conflict.count() == 1 and conflict.first.get_attribute("data-kind") == "on_race_day", "the race-day conflict")
        expect(conflict.first).to_contain_text("W16 Sat", use_inner_text=True)
        assert p.page.locator("dialog [data-role='mapping'] [data-from='Sun'][data-to='Mon']").count() == 1
        expect(p.page.locator("dialog button[data-action='apply']")).to_be_disabled()
        shot(p, "apply-conflict")
        # keeping the shakeout on its Saturday puts it beside Friday's shifted run: a double, no follow-up (WP10c)
        conflict.first.locator("select").select_option(label="Keep it on its original day")
        wait_for(lambda: conflict.count() == 0 and not p.page.locator("dialog button[data-action='apply']").is_disabled(), "settled")
        assert p.page.locator("dialog [data-role='entries'] tr[data-date='2028-08-19']").count() == 2
        # the final race day stays protected: moving the shakeout onto it is a conflict again, Move elsewhere settles it
        p.page.locator("dialog [data-role='day-shift']").fill("0")
        p.page.locator("dialog [data-role='day-shift']").fill("1")
        wait_for(lambda: conflict.count() == 1, "the race-day conflict again")
        conflict.first.locator("select").select_option(index=2)                  # "Move it to another day (…)"
        wait_for(lambda: conflict.count() == 0 and not p.page.locator("dialog button[data-action='apply']").is_disabled(), "no conflict left")
        expect(p.page.locator("dialog button[data-action='apply']")).to_contain_text(str(SAMPLE_MARATHON_DAYS), use_inner_text=True)
        before = set(instances(server))
        p.page.locator("dialog button[data-action='apply']").click()
        new = wait_for(lambda: [r for i, r in instances(server).items() if i not in before], "the applied plan")[0]
        assert new["instance"]["day_shift"] == 1 and new["final_race_date"] == "2028-08-20" and new["entries"] == SAMPLE_MARATHON_DAYS
        assert [o["action"] for o in new["instance"]["overrides"]] == ["move_to"]
        wait_for(lambda: f"instance={new['instance']['id']}" in p.js("location.hash"), "the calendar with the plan highlighted")
        p.page.wait_for_selector(".fc-event.chip.plan-hl", timeout=15000)
        assert p.errors == [], p.errors
    finally:
        p.close()


def test_drag_a_plan_from_the_sidebar_onto_a_date(browser, server):
    made = make_tiny(server)
    p = open_page(browser, server, "#/calendar?date=2027-11-15", ".fc-daygrid-day[data-date='2027-11-17']")
    try:
        p.page.wait_for_timeout(600)
        item = p.page.locator(f"[data-role='plan-library'] .lib-item[data-drag-id='{made['id']}']")
        item.scroll_into_view_if_needed()
        b = settled_box(item)
        target = p.page.locator(".fc-daygrid-day[data-date='2027-11-17']")
        target.scroll_into_view_if_needed()
        b = settled_box(item)
        tb = settled_box(target)
        sx, sy = b["x"] + 20, b["y"] + b["height"] / 2
        p.page.mouse.move(sx, sy)
        p.page.mouse.down()
        p.page.mouse.move(sx + 10, sy + 5, steps=4)
        p.page.mouse.move(tb["x"] + tb["width"] / 2, tb["y"] + tb["height"] / 2, steps=20)
        p.page.mouse.up()
        p.page.wait_for_selector("dialog .apply-dialog [data-role='summary']", timeout=8000)
        expect(p.page.locator("dialog [data-field='anchor_date'] input")).to_have_value("2027-11-17")
        assert p.page.locator("dialog [data-field='anchor'] select option:checked").inner_text().startswith("Start date")
        wait_for(lambda: "8" in p.page.locator("dialog button[data-action='apply']").inner_text(), "the preview")
        p.page.locator("dialog button[data-action='apply']").click()
        inst = wait_for(lambda: [r for r in instances(server).values() if r["instance"]["plan"] == made["id"]], "the applied plan")[0]
        assert inst["instance"]["anchor"] == "start" and inst["first_date"] == "2027-11-16"
        assert p.errors == [], p.errors
    finally:
        p.close()


# ----------------------------------------------------------------------------- applied plans on the calendar
def half(server):
    return next(r for r in instances(server).values() if r["plan_name"] == "Half in 11 weeks")


def test_shift_then_remove_an_applied_plan(browser, server):
    row = half(server)
    iid = row["instance"]["id"]
    before = {e["id"]: e["date"] for e in server.call("GET", "/api/calendar").json() if e["from_plan"] and e["from_plan"]["instance"] == iid}
    p = open_page(browser, server, f"#/calendar?instance={iid}&date=2027-04-20", "[data-role='instance-actions'] [data-action='shift']")
    try:
        p.page.locator("[data-role='instance-actions'] [data-action='shift']").click()
        p.page.wait_for_selector("dialog .shift-dialog [data-role='summary']")
        p.page.locator("dialog [data-role='day-shift']").fill("-1")
        conflict = p.page.locator("dialog [data-role='conflicts'] li.conflict")
        wait_for(lambda: conflict.count() == 1 and "W12 Mon" in conflict.first.inner_text(), "the Monday after the race on race day")
        assert p.page.locator("dialog [data-role='mapping'] [data-from='Sun'][data-to='Sat']").count() == 1
        conflict.first.locator("select").select_option(label="Keep it on its original day")
        wait_for(lambda: conflict.count() == 0 and not p.page.locator("dialog button[data-action='shift']").is_disabled(), "settled")
        shot(p, "shift")
        p.page.locator("dialog button[data-action='shift']").click()
        wait_for(lambda: instances(server)[iid]["instance"]["day_shift"] == -1, "the shift")
        after = {e["id"]: e["date"] for e in server.call("GET", "/api/calendar").json() if e["from_plan"] and e["from_plan"]["instance"] == iid}
        moved = [i for i in before if before[i] != after[i]]
        assert len(moved) == len(before) - 2                                     # the final race and the kept Monday stay
        assert all((dt.date.fromisoformat(before[i]) - dt.date.fromisoformat(after[i])).days == 1 for i in moved)
        # remove it
        wait_for(lambda: p.page.locator("[data-role='instance-actions'] [data-action='remove']").count() == 1, "the actions again")
        p.page.locator("[data-role='instance-actions'] [data-action='remove']").click()
        p.page.wait_for_selector("dialog button.danger")
        p.page.locator("dialog button.danger").click()
        wait_for(lambda: iid not in instances(server), "the removed plan")
        assert not [e for e in server.call("GET", "/api/calendar").json() if e["from_plan"] and e["from_plan"]["instance"] == iid]
        assert p.errors == [], p.errors
    finally:
        p.close()


def test_save_back_to_the_plan_shows_the_diff_first(browser, server):
    row = next(r for r in instances(server).values() if r["plan_name"] == "Marathon in 16 weeks")
    iid = row["instance"]["id"]
    e = next(x for x in server.call("GET", "/api/calendar").json() if x["from_plan"] and x["from_plan"]["instance"] == iid and x["workout"] == "wo_ga")
    assert server.call("PUT", f"/api/calendar/{e['id']}", {**e, "km": e["km"] + 2}).status_code == 200
    p = open_page(browser, server, f"#/calendar?instance={iid}&date={e['date']}", "[data-role='instance-actions'] [data-action='save-back']")
    try:
        p.page.locator("[data-role='instance-actions'] [data-action='save-back']").click()
        p.page.wait_for_selector("dialog [data-role='diff']")
        rows = p.page.locator("dialog [data-role='diff'] tbody tr")
        assert rows.count() == 1 and rows.first.get_attribute("data-field") == "km"
        txt = rows.first.inner_text()
        assert f"W{e['from_plan']['week']} {e['from_plan']['weekday']}" in txt and str(int(e["km"] + 2)) in txt
        assert next(d for d in plan(server, "plan_marathon_16w")["days"] if d["id"] == e["from_plan"]["day"])["km"] == e["km"]
        shot(p, "save-back")
        p.page.locator("dialog button[data-action='overwrite']").click()
        wait_for(lambda: next(d for d in plan(server, "plan_marathon_16w")["days"] if d["id"] == e["from_plan"]["day"])["km"] == e["km"] + 2, "the plan saved")
        assert p.errors == [], p.errors
    finally:
        p.close()


# ----------------------------------------------------------------------------- WP11 on the calendar
def test_phase_totals_on_the_calendar(browser, server):
    p = open_page(browser, server, "#/calendar?date=2027-03-15", "[data-role='phases'] li")
    try:
        runs = server.call("GET", "/api/weeks/phases", headers=None).json()
        shown = [li.get_attribute("data-phase") for li in p.page.locator("[data-role='phases'] li").all()]
        assert shown and all(any(r["phase"] == s for r in runs) for s in shown)
        mon = "2027-03-15"
        run = next(r for r in runs if mon in r["week_starts"])
        p.page.locator(f'.week-cell[data-week="{mon}"]').click()
        p.page.wait_for_selector("dialog [data-role='phase-run']")
        txt = p.page.locator("dialog [data-role='phase-run']").inner_text()
        assert run["phase"] in txt and f"of {run['weeks']}" in txt
        assert p.errors == [], p.errors
    finally:
        p.close()


# ============================================================================= wave 2b review fix pack (Nov 11, 2026)
def day_at(server, pid, week, weekday):
    return next((d for d in plan(server, pid)["days"] if (d["week"], d["weekday"]) == (week, weekday)), None)


def days_at(server, pid, week, weekday):
    return [d for d in plan(server, pid)["days"] if (d["week"], d["weekday"]) == (week, weekday)]


def test_builder_moves_add_alongside_tune_up_and_weeks(browser, server):
    """WP10c (D-W177 amended): a move or a drop onto a cell with a day puts it beside that day (no more swapping)."""
    made = make_tiny(server)
    pid = made["id"]
    ids = {(d["week"], d["weekday"]): d["id"] for d in made["days"]}
    p = open_page(browser, server, f"#/plans/{pid}", ".planGrid [role='gridcell']")
    try:
        # Alt+Right moves W1 Tue onto the empty Wednesday, then onto Thursday: beside the Thursday day
        cell(p, 1, "Tue").click()
        p.page.keyboard.press("Alt+ArrowRight")
        wait_for(lambda: cell(p, 1, "Wed").get_attribute("data-count") == "1", "the Alt-move")
        p.page.keyboard.press("Alt+ArrowRight")
        wait_for(lambda: cell(p, 1, "Thu").get_attribute("data-count") == "2", "the double")
        # a drag of one day onto a cell with a day adds it there too
        cell(p, 2, "Tue").locator(".cell-day").first.drag_to(cell(p, 3, "Tue"))
        wait_for(lambda: cell(p, 3, "Tue").get_attribute("data-count") == "2", "the dragged day")
        save_plan(p)
        assert sorted(d["id"] for d in days_at(server, pid, 1, "Thu")) == sorted([ids[(1, "Tue")], ids[(1, "Thu")]])
        assert days_at(server, pid, 1, "Tue") == [] and days_at(server, pid, 2, "Tue") == []
        assert sorted(d["id"] for d in days_at(server, pid, 3, "Tue")) == sorted([ids[(2, "Tue")], ids[(3, "Tue")]])
        # a tune-up race from the toolbar, on one day of the double cell (click selects that day)
        cell(p, 3, "Tue").locator(f".cell-day[data-day='{ids[(2, 'Tue')]}']").click()
        p.page.locator(".plan-bar [data-action='tune-up']").click()
        save_plan(p)
        wait_for(lambda: next(d for d in plan(server, pid)["days"] if d["id"] == ids[(2, "Tue")]).get("race") == "tune_up", "the tune-up")
        assert not next(d for d in plan(server, pid)["days"] if d["id"] == ids[(3, "Tue")]).get("race")
        cell(p, 3, "Thu").click()
        p.page.locator(".plan-bar [data-action='tune-up']").click()
        save_plan(p)
        wait_for(lambda: day_at(server, pid, 3, "Thu").get("race") == "tune_up", "the tune-up")
        wait_for(lambda: "Tune-up" in cell(p, 3, "Thu").inner_text(), "the tune-up tag")
        # copy week 1 onto week 4 from the week headers
        p.page.locator(".planGrid .wk-head[data-week='1']").click()
        p.page.keyboard.press("Control+c")
        p.page.locator(".planGrid .wk-head[data-week='4']").click()
        p.page.keyboard.press("Control+v")
        save_plan(p)
        wait_for(lambda: sorted((d["weekday"], d["km"]) for d in plan(server, pid)["days"] if d["week"] == 4) == [("Thu", 9), ("Thu", 9)], "the pasted week")
        assert plan(server, pid)["week_labels"][3] == "D"                                   # the target keeps its label
        # delete week 2 from its header (it has days: asks first)
        p.page.locator(".planGrid .wk-head[data-week='2']").click()
        p.page.keyboard.press("Delete")
        p.page.wait_for_selector("dialog button.danger")
        p.page.locator("dialog button.danger").click()
        save_plan(p)
        wait_for(lambda: plan(server, pid)["weeks"] == 3, "the deleted week")
        after = plan(server, pid)
        assert after["week_labels"] == ["A", "C", "D"] and day_at(server, pid, 2, "Thu")["race"] == "tune_up"
        assert p.errors == [], p.errors
    finally:
        p.close()


def test_unmarking_the_final_race_of_an_applied_plan_asks_and_undoes(browser, server):
    made = make_tiny(server)
    pid = made["id"]
    pl = plan(server, pid)
    for d in pl["days"]:
        if (d["week"], d["weekday"]) == (4, "Thu"):
            d["race"] = "final"
    pl["anchor"] = "race"
    assert server.call("PUT", f"/api/plans/{pid}", pl).status_code == 200
    r = server.call("POST", f"/api/plans/{pid}/apply", {"anchor_date": "2027-12-23"})
    assert r.status_code == 200, r.text
    iid = r.json()["instance"]["id"]
    p = open_page(browser, server, f"#/plans/{pid}", ".planGrid [role='gridcell'].final")
    try:
        wait_for(lambda: p.page.locator("[data-role='applied'] li").count() == 1, "the applied list")
        cell(p, 4, "Thu").click()
        p.page.locator(".plan-bar [data-action='final-race']").click()
        assert p.page.locator("dialog[open]").count() == 0                      # asked when it is written: at Save
        p.keep_toasts()                                                         # Undo is clicked after server calls
        p.page.locator(".plan-head [data-action='save-plan']").click()
        p.page.wait_for_selector("dialog[open] .body")
        expect(p.page.locator("dialog[open] .body")).to_contain_text("start-anchored", use_inner_text=True)
        p.page.locator("dialog[open] footer button.primary").click()
        wait_for(lambda: plan(server, pid)["anchor"] == "start", "the start anchor")
        assert not any(d.get("race") == "final" for d in plan(server, pid)["days"])
        wait_for(lambda: any("start-anchored" in x for x in p.page.locator(".toast").all_inner_texts()), "the toast")
        row = next(x for x in server.call("GET", "/api/calendar/instances").json() if x["instance"]["id"] == iid)
        assert row["final_race_date"] == "2027-12-23"                                      # the applied plan keeps its race
        assert server.call("POST", f"/api/calendar/instances/{iid}/preview-shift", {"day_shift": -1}).status_code == 200
        p.page.locator(".toast button", has_text="Undo").first.click()
        wait_for(lambda: plan(server, pid)["anchor"] == "race" and day_at(server, pid, 4, "Thu").get("race") == "final", "the undo")
        assert p.errors == [], p.errors
    finally:
        p.close()


def test_toolbar_sticks_below_the_header_and_the_grid_fits(browser, server):
    for width, height in ((1920, 1080), (960, 900)):
        p = open_page(browser, server, "#/plans/plan_marathon_16w", ".planGrid [role='gridcell']", width=width, height=height)
        try:
            cell(p, 16, "Sun").click()
            p.page.mouse.wheel(0, 1200)
            p.eventually("window.scrollY > 300")                                    # the wheel has scrolled the page
            info = p.js("""() => { const hd = document.querySelector('.appbar').getBoundingClientRect();
              const rows = [...document.querySelectorAll('.plan-bar .row')].map((r) => r.getBoundingClientRect().top);
              const box = document.querySelector('.plan-grid-box');
              return {header: hd.bottom, rows, scroll: window.scrollY, over: box.scrollWidth - box.clientWidth}; }""")
            assert info["scroll"] > 300, info
            assert all(top >= info["header"] - 1 for top in info["rows"]), info
            assert info["over"] <= 1, info                                                  # no sideways scrolling
            assert p.errors == [], p.errors
        finally:
            p.close()


def test_apply_replace_skip_and_the_past_in_the_summary(browser, server):
    p = open_page(browser, server, "#/plans/plan_half_11w", ".plan-head [data-action='apply']")
    try:
        p.page.locator(".plan-head [data-action='apply']").click()
        p.page.wait_for_selector("dialog .apply-dialog [data-role='summary']")
        label = p.page.locator("dialog [data-field='anchor_date'] label")
        expect(label).to_have_text("Race date", use_inner_text=True)
        p.page.locator("dialog [data-field='anchor'] select").select_option(label="Start date (week 1 starts that week)")
        wait_for(lambda: label.inner_text() == "A date in week 1's week", "the start label")
        p.page.locator("dialog [data-field='anchor'] select").select_option(label="Race date (the plan's final race lands on it)")
        d = p.page.locator("dialog [data-field='anchor_date'] input")
        d.fill("2027-05-09")
        d.press("Tab")
        conflict = p.page.locator("dialog [data-role='conflicts'] li.conflict")
        occupied = p.page.locator("dialog [data-role='occupied'] li.occupied")
        alongside = p.page.locator("dialog [data-role='entries'] [data-role='alongside']")
        # the preview's lists fill in after the first row appears: wait until both lists are complete and agree
        wait_for(lambda: 0 < occupied.count() == alongside.count(), "the days that already have a session")
        p.dom_quiet("dialog")
        n = occupied.count()
        assert conflict.count() == 0                                             # Add alongside is the default (D-W189)
        expect(occupied.first.locator("select option:checked")).to_have_text("Add alongside", use_inner_text=True)
        assert alongside.count() == n
        expect(p.page.locator("dialog [data-role='summary']")).to_contain_text("added alongside", use_inner_text=True)
        # one day's own choice: Replace
        occupied.first.locator("select").select_option(label="Replace it")
        wait_for(lambda: p.page.locator("dialog [data-role='entries'] .tag.warn").count() == 1, "one replaced")
        assert occupied.count() == n
        policy = p.page.locator("dialog [data-field='on_conflict'] select")
        policy.select_option(label="Ask me for each")
        wait_for(lambda: conflict.count() == n and occupied.count() == 0, "asked for each")
        assert conflict.first.locator("select option").all_inner_texts()[1] == "Add alongside"
        policy.select_option(label="Replace the existing session")
        wait_for(lambda: conflict.count() == 0 and p.page.locator("dialog [data-role='entries'] .tag.warn").count() == n, "replace")
        expect(p.page.locator("dialog [data-role='summary']")).to_contain_text("replaced", use_inner_text=True)
        policy.select_option(label="Skip the plan's day")
        wait_for(lambda: p.page.locator("dialog [data-role='left-out'] li").count() == n, "the days left out")
        assert "W1 " in p.page.locator("dialog [data-role='left-out']").text_content()          # the plan days, by name
        p.page.locator("dialog button[data-action='apply']").click()
        new = wait_for(lambda: [r for r in instances(server).values() if r["plan_name"] == "Half in 11 weeks" and r["final_race_date"] == "2027-05-09"], "the applied plan")[0]
        assert new["entries"] == len(plan(server, "plan_half_11w")["days"]) - n
        # a race date so close that most of the plan is in the past: counted once, said as "before today"
        p.go("#/plans/plan_marathon_16w")
        p.page.wait_for_selector(".plan-head h1:has-text('Marathon in 16 weeks')")
        p.page.locator(".plan-head [data-action='apply']").click()
        p.page.wait_for_selector("dialog .apply-dialog [data-role='summary']")
        d = p.page.locator("dialog [data-field='anchor_date'] input")
        d.fill("2026-12-27")
        d.press("Tab")
        p.page.locator("dialog [data-field='on_conflict'] select").select_option(label="Skip the plan's day")
        summary = p.page.locator("dialog [data-role='summary']")
        wait_for(lambda: "before today" in summary.inner_text(), "the summary")
        assert "unchanged" not in summary.inner_text()
        pv = server.call("POST", "/api/plans/plan_marathon_16w/preview-apply", {"anchor_date": "2026-12-27", "on_conflict": "skip"}).json()
        assert f"{len(pv['skipped'])} plan days left out ({pv['past_days_unchanged']} before today)" in summary.inner_text()
        assert p.errors == [], p.errors
    finally:
        p.close()


def test_move_a_whole_applied_plan_from_the_shift_dialog(browser, server):
    row = next(r for r in instances(server).values() if r["plan_name"] == "Marathon in 16 weeks")
    iid = row["instance"]["id"]
    p = open_page(browser, server, f"#/calendar?instance={iid}&date=2027-08-01", "[data-role='instance-actions'] [data-action='shift']",
                  width=1920, height=1080)
    try:
        box = settled_box(p.page.locator("[data-role='instance-actions']"))
        assert box["y"] + box["height"] <= 1080, box                                     # in view without scrolling
        p.page.locator("[data-role='instance-actions'] [data-action='shift']").click()
        p.page.wait_for_selector("dialog .shift-dialog [data-role='summary']")
        p.page.locator("dialog [data-field='mode'] select").select_option(label="Move whole plan")
        d = p.page.locator("dialog [data-field='move_days'] input")
        d.fill("2027-08-22")
        d.press("Tab")
        wait_for(lambda: str(SAMPLE_MARATHON_DAYS) in p.page.locator("dialog button[data-action='shift']").inner_text(), "the move preview")
        p.page.locator("dialog button[data-action='shift']").click()
        wait_for(lambda: instances(server)[iid]["final_race_date"] == "2027-08-22", "the move")
        assert p.errors == [], p.errors
    finally:
        p.close()


def test_phase_totals_follow_a_shifted_plan(browser, server):
    tp = {**TINY, "name": "Phases", "week_phases": ["A", "A", "B", "B"], "days": [
        {"week": w, "weekday": wd, "workout": "wo_ga", "km": 8 + w} for w in (1, 2, 3, 4) for wd in ("Tue", "Sun")]}
    pid = server.call("POST", "/api/plans", tp).json()["id"]
    assert server.call("POST", f"/api/plans/{pid}/apply", {"anchor_date": "2029-01-01", "anchor": "start", "day_shift": 1}).status_code == 200
    p = open_page(browser, server, "#/calendar?date=2029-01-15", "[data-role='phases'] li")
    try:
        wait_for(lambda: p.page.locator("[data-role='phases'] li").evaluate_all("all => all.map(li => li.dataset.phase)") == ["A", "B"], "the runs")
        txt = p.page.locator("[data-role='phases'] li[data-phase='B']").inner_text()
        assert "3 wk" in txt and txt.count("·") >= 4                                       # … · 6 Q · 2:05 h
        p.page.locator('.week-cell[data-week="2029-01-15"]').click()
        p.page.wait_for_selector("dialog [data-role='phase-run']")
        expect(p.page.locator("dialog [data-role='phase-run']")).to_contain_text("B, week 1 of 3", use_inner_text=True)
        assert p.errors == [], p.errors
    finally:
        p.close()


def test_save_as_toasts_once_and_a_day_deleted_elsewhere_is_said(browser, server):
    made = make_tiny(server)
    pid = made["id"]
    p = open_page(browser, server, f"#/plans/{pid}", ".planGrid [role='gridcell']")
    try:
        cell(p, 1, "Thu").dblclick()
        p.page.wait_for_selector("dialog .day-editor [data-action='save-as']")
        p.page.locator("dialog .day-editor [data-action='save-as']").click()
        p.page.wait_for_function("document.querySelectorAll('dialog[open]').length === 2")
        p.page.locator("dialog:last-of-type input").last.fill("Plan GA day")
        p.page.locator("dialog:last-of-type button[data-action='ok']").click()
        wait_for(lambda: p.page.locator(".toast", has_text="Plan GA day").count() >= 1, "the toast")
        p.page.wait_for_timeout(800)
        assert p.page.locator(".toast", has_text="Plan GA day").count() == 1
        # the day is deleted elsewhere while its editor is open: saving says so, nothing breaks
        cell(p, 2, "Tue").dblclick()
        p.page.wait_for_selector("dialog .day-editor [data-field='km'] input")
        pl = plan(server, pid)
        pl["days"] = [d for d in pl["days"] if (d["week"], d["weekday"]) != (2, "Tue")]
        assert server.call("PUT", f"/api/plans/{pid}", pl).status_code == 200
        km = p.page.locator("dialog .day-editor [data-field='km'] input")
        km.fill("14")
        km.press("Tab")
        p.page.locator("dialog button[data-action='save']").click()
        p.page.wait_for_timeout(1500)
        assert day_at(server, pid, 2, "Tue") is None
        assert not [e for e in p.errors if e.startswith("pageerror")], p.errors
        if p.page.locator("dialog[open] .changed-elsewhere, dialog[open]").count():
            p.page.keyboard.press("Escape")
    finally:
        p.close()


# ----------------------------------------------------------------------------- update an applied plan from its plan (D-W185)
def inst_sessions(server, iid):
    return {e["from_plan"]["day"]: e for e in server.call("GET", "/api/calendar").json() if e["from_plan"] and e["from_plan"]["instance"] == iid}


def test_edit_in_the_builder_then_update_the_calendar_from_the_bar(browser, server):
    made = make_tiny(server)
    r = server.call("POST", f"/api/plans/{made['id']}/apply", {"anchor_date": "2028-01-03", "anchor": "start"})
    assert r.status_code == 200, r.text
    iid = r.json()["instance"]["id"]
    w1tue = next(d["id"] for d in made["days"] if (d["week"], d["weekday"]) == (1, "Tue"))
    width, height, scheme = 1920, 1080, "light"
    p = Page(browser, server, scheme=scheme, width=width, height=height, now=NOW.isoformat())
    _PUMP[:] = [p]
    p.go(f"#/plans/{made['id']}")
    p.page.wait_for_selector(".planGrid [role='gridcell']", timeout=15000)
    try:
        p.page.wait_for_timeout(400)
        assert p.page.locator("[data-role='update-bars'] .plan-update-bar").count() == 0      # up to date: no bar
        km_now = inst_sessions(server, iid)[w1tue]["km"]
        cell(p, 1, "Tue").dblclick()
        p.page.wait_for_selector("dialog .day-editor [data-field='km'] input")
        km = p.page.locator("dialog .day-editor [data-field='km'] input")
        km.fill(str(int(km_now) + 3))
        km.press("Tab")
        p.page.locator("dialog button[data-action='save']").click()
        bar = p.page.locator(f"[data-role='update-bars'] .plan-update-bar[data-instance='{iid}']")
        p.page.wait_for_timeout(400)
        assert bar.count() == 0                                             # an unsaved draft offers nothing yet
        save_plan(p)
        # saving changed the plan only; a bar under the toolbar offers the update, no dialog pops up
        wait_for(lambda: bar.count() == 1, "the update bar")
        assert p.page.locator("dialog[open]").count() == 0
        assert "Jan" in bar.inner_text() and inst_sessions(server, iid)[w1tue]["km"] == km_now
        assert settled_box(bar)["y"] > settled_box(p.page.locator(".plan-bar"))["y"]   # under the toolbar
        bar.locator("[data-action='update-from-plan']").click()
        p.page.wait_for_selector("dialog [data-role='update-group'][data-group='changed'] tbody tr")
        rows = p.page.locator("dialog [data-role='update-group'][data-group='changed'] tbody tr")
        assert rows.count() == 1 and rows.first.get_attribute("data-key") == w1tue
        expect(rows.first).to_contain_text("Distance", use_inner_text=True)
        shot(p, f"update-dialog-{width}")
        btn = p.page.locator("dialog button[data-action='update']")
        wait_for(lambda: not btn.is_disabled(), "the update button")
        btn.focus()
        p.page.keyboard.press("Enter")                                              # keyboard works
        wait_for(lambda: inst_sessions(server, iid)[w1tue]["km"] == km_now + 3, "the calendar updated")
        wait_for(lambda: bar.count() == 0, "the bar gone")
        # the calendar shows the change, and its action says there is nothing left to update
        p.go(f"#/calendar?instance={iid}&date=2028-01-04")
        p.page.wait_for_selector("[data-role='instance-actions'] [data-action='update-from-plan']")
        wait_for(lambda: p.page.locator("[data-role='instance-actions'] [data-action='update-from-plan']").is_disabled(), "the action disabled")
        wait_for(lambda: any(f"{int(km_now) + 3} km" in x for x in p.page.locator(".fc .chip").all_inner_texts()), "the chip with the new km")
        assert p.errors == [], p.errors
    finally:
        p.close()
    # 960 px, dark: the bar still sits under the toolbar and the update dialog fits (the whole flow is the one above)
    p = Page(browser, server, scheme="dark", width=960, height=900, now=NOW.isoformat())
    _PUMP[:] = [p]
    p.go(f"#/plans/{made['id']}")
    p.page.wait_for_selector(".planGrid [role='gridcell']", timeout=15000)
    try:
        km_now = inst_sessions(server, iid)[w1tue]["km"]
        cell(p, 1, "Tue").dblclick()
        p.page.wait_for_selector("dialog .day-editor [data-field='km'] input")
        km = p.page.locator("dialog .day-editor [data-field='km'] input")
        km.fill(str(int(km_now) + 1))
        km.press("Tab")
        p.page.locator("dialog button[data-action='save']").click()
        save_plan(p)
        bar = p.page.locator(f"[data-role='update-bars'] .plan-update-bar[data-instance='{iid}']")
        wait_for(lambda: bar.count() == 1, "the update bar at 960 px")
        assert settled_box(bar)["y"] > settled_box(p.page.locator(".plan-bar"))["y"]
        bar.locator("[data-action='update-from-plan']").click()
        p.page.wait_for_selector("dialog [data-role='update-group'][data-group='changed'] tbody tr")
        assert p.eventually("(() => { const d = document.querySelector('dialog[open]'); return d.scrollWidth <= d.clientWidth + 1; })()")
        assert p.no_sideways_scroll()
        shot(p, "update-dialog-960")
        assert p.errors == [], p.errors
    finally:
        p.close()


def test_update_from_plan_on_the_calendar_with_a_hand_edit(browser, server):
    row = next(r for r in instances(server).values() if r["plan_name"] == "Marathon in 16 weeks")
    iid = row["instance"]["id"]
    ses = [e for e in server.call("GET", "/api/calendar").json() if e["from_plan"] and e["from_plan"]["instance"] == iid and e["workout"] == "wo_ga"]
    hand, other = ses[2], ses[4]
    assert server.call("PUT", f"/api/calendar/{hand['id']}", {**hand, "km": hand["km"] + 2}).status_code == 200
    pl = plan(server, "plan_marathon_16w")
    for d in pl["days"]:
        if d["id"] in (hand["from_plan"]["day"], other["from_plan"]["day"]):
            d["km"] = d["km"] + 4
    assert server.call("PUT", "/api/plans/plan_marathon_16w", pl).status_code == 200
    assert instances(server)[iid]["plan_changed"] is True
    p = open_page(browser, server, f"#/calendar?instance={iid}&date={other['date']}", "[data-role='instance-actions'] [data-action='update-from-plan']",
                  width=1920, height=1080)
    try:
        box = settled_box(p.page.locator("[data-role='instance-actions']"))
        assert box["y"] + box["height"] <= 1080, box                                     # still in view
        btn = p.page.locator("[data-role='instance-actions'] [data-action='update-from-plan']")
        expect(btn).to_be_enabled()
        btn.click()
        p.page.wait_for_selector("dialog [data-role='update-group'][data-group='edited'] tbody tr")
        edited = p.page.locator("dialog [data-role='update-group'][data-group='edited'] tbody tr")
        assert edited.count() == 1 and edited.first.get_attribute("data-key") == hand["from_plan"]["day"]
        choice = edited.first.locator("select")
        expect(choice.locator("option:checked")).to_have_text("Keep my edit", use_inner_text=True)           # the default
        assert p.page.locator("dialog [data-role='update-group'][data-group='changed'] tbody tr").count() == 1
        choice.select_option(label="Take the plan's")
        wait_for(lambda: p.page.locator("dialog [data-role='update-group'][data-group='edited'] tbody tr.take").count() == 1, "the choice previewed")
        shot(p, "update-dialog-edited")
        go = p.page.locator("dialog button[data-action='update']")
        wait_for(lambda: not go.is_disabled(), "the update button")
        go.click()
        wait_for(lambda: instances(server)[iid]["plan_changed"] is False, "the update")
        now = {e["id"]: e for e in server.call("GET", "/api/calendar").json()}
        assert now[hand["id"]]["km"] == hand["km"] + 4 and now[other["id"]]["km"] == other["km"] + 4
        wait_for(lambda: p.page.locator("[data-role='instance-actions'] [data-action='update-from-plan']").is_disabled(), "the action disabled")
        assert p.errors == [], p.errors
    finally:
        p.close()


def test_the_update_dialog_previews_read_only(browser, server):
    import json
    made = make_tiny(server)
    assert server.call("POST", f"/api/plans/{made['id']}/apply", {"anchor_date": "2028-01-03", "anchor": "start"}).status_code == 200
    pl = plan(server, made["id"])
    pl["days"][0]["km"] += 1
    assert server.call("PUT", f"/api/plans/{made['id']}", pl).status_code == 200
    p = open_page(browser, server, f"#/plans/{made['id']}", "[data-role='update-bars'] [data-action='update-from-plan']")
    try:
        stamp = NOW.isoformat()
        lock = {"host": "LAPTOP-X", "user": "someone", "pid": 4242, "session": "other-session", "app_version": "0.0.0",
                "opened_at": stamp, "heartbeat_at": stamp}
        (server.folder / "workspace.lock").write_text(json.dumps(lock), encoding="utf-8")
        p.js("() => window.alex.api.get('/api/settings').then(s => window.alex.api.put('/api/settings', {...s, fill_min_km: 2})).catch(() => null)")
        p.page.locator('.banner[data-banner="lock"]').wait_for(timeout=20000)
        p.page.wait_for_selector("[data-role='update-bars'] [data-action='update-from-plan']")
        p.page.locator("[data-role='update-bars'] [data-action='update-from-plan']").click()
        p.page.wait_for_selector("dialog [data-role='update-group'][data-group='changed'] tbody tr")
        expect(p.page.locator("dialog [data-role='read-only']")).to_be_visible()
        expect(p.page.locator("dialog button[data-action='update']")).to_be_disabled()
        assert not [e for e in p.errors if e.startswith("pageerror")], p.errors
    finally:
        p.close()


# ============================================================================= WP10c: doubles, the builder's Save, save back ticks
def test_builder_double_cell_save_discard_and_leaving_asks(browser, server):
    """D-W188, D-W194: a cell holds several days (stacked, by slot); edits wait in a draft until Save; Discard drops
    them; leaving the plan (another plan, another screen) with unsaved changes asks first."""
    made = make_tiny(server)
    pid = made["id"]
    for width, (w0, wd0) in ((1920, (1, "Tue")), (960, (3, "Thu"))):
        p = open_page(browser, server, f"#/plans/{pid}", ".planGrid [role='gridcell']", width=width, height=1000)
        try:
            # + Add day on a cell: a second day in the cell, in the morning
            cell(p, w0, wd0).click()
            p.page.locator(".plan-bar [data-action='add-day']").click()
            p.page.wait_for_selector("dialog .day-editor [data-field='km'] input")
            p.page.locator("dialog [data-field='slot'] select").select_option(label="Morning (AM)")
            km = p.page.locator("dialog .day-editor [data-field='km'] input")
            km.fill("5")
            km.press("Tab")
            p.page.locator("dialog button[data-action='save']").click()
            wait_for(lambda: cell(p, w0, wd0).get_attribute("data-count") == "2", "the double cell")
            days = cell(p, w0, wd0).locator(".cell-day")
            expect(days.first.locator(".slot-tag")).to_have_text("AM", use_inner_text=True)                  # AM first
            for d in days.all():                                                       # readable inside the cell
                b, cb = settled_box(d), settled_box(cell(p, w0, wd0))
                assert b["width"] > 20 and b["x"] + b["width"] <= cb["x"] + cb["width"] + 1, (width, b, cb)
            assert len([d for d in plan(server, pid)["days"] if (d["week"], d["weekday"]) == (w0, wd0)]) == 1   # a draft
            # keyboard: Down goes to the cell's second day
            cell(p, w0, wd0).focus()
            p.page.keyboard.press("ArrowDown")
            wait_for(lambda: cell(p, w0, wd0).locator(".cell-day.sel-day").count() == 1, "the second day selected")
            expect(cell(p, w0, wd0).locator(".cell-day").nth(1)).to_have_attribute("aria-selected", "true")
            if width == 960:
                # Discard drops the draft
                p.page.locator(".plan-head [data-action='discard-plan']").click()
                wait_for(lambda: cell(p, w0, wd0).get_attribute("data-count") == "1", "the discarded draft")
                assert p.page.locator(".plan-head [data-role='unsaved']").count() == 0
                assert p.errors == [], p.errors
                break
            # leaving for another screen asks; Cancel keeps the draft
            p.go("#/calendar")
            p.page.wait_for_selector("dialog[open] footer button")
            assert "discard" in p.page.locator("dialog[open]").inner_text().lower()
            p.page.locator("dialog[open] footer button:not(.primary)").first.click()
            wait_for(lambda: "#/plans/" in p.js("location.hash"), "back on the plan")
            expect(cell(p, w0, wd0)).to_have_attribute("data-count", "2")
            # Save: one change, the cell's two days on the server
            save_plan(p)
            got = sorted((d.get("slot") or "", d["km"]) for d in plan(server, pid)["days"] if (d["week"], d["weekday"]) == (w0, wd0))
            assert got == [("", 9), ("am", 5)]
            # Ctrl+V on a cell adds the copied day beside what is there (no replacing)
            cell(p, 2, "Thu").click()
            p.page.keyboard.press("Control+c")
            cell(p, 2, "Tue").click()
            p.page.keyboard.press("Control+v")
            wait_for(lambda: cell(p, 2, "Tue").get_attribute("data-count") == "2", "the pasted day beside")
            # switching to another plan with unsaved changes asks; confirming discards
            p.go("#/plans/plan_marathon_16w")
            p.page.wait_for_selector("dialog[open] footer button.primary")
            p.page.locator("dialog[open] footer button.primary").click()
            p.page.wait_for_selector(".plan-head h1:has-text('Marathon in 16 weeks')")
            assert len([d for d in plan(server, pid)["days"] if (d["week"], d["weekday"]) == (2, "Tue")]) == 1
            assert p.errors == [], p.errors
        finally:
            p.close()


def test_builder_draft_undo_library_actions_and_a_plan_changed_elsewhere(browser, server):
    """WP10c review fix pack: Ctrl+Z / Ctrl+Y act on the draft's own edits first (never on an earlier saved change);
    Duplicate refuses while there are unsaved changes; a plan changed elsewhere while the draft has edits is said, Save
    asks before writing over it and never undoes an Archive."""
    made = make_tiny(server)
    pid = made["id"]
    rest = lambda: server.call("GET", "/api/profile").json()["hr"]["rest"]    # noqa: E731
    p = open_page(browser, server, f"#/plans/{pid}", ".planGrid [role='gridcell']", width=1920, height=1000)
    try:
        p.js("""async () => { const x = await window.alex.api.get('/api/profile'); x.hr.rest = 55; await window.alex.api.put('/api/profile', x); }""")
        wait_for(lambda: not p.page.locator("#undo-btn").is_disabled(), "the saved change to undo")
        cell(p, 1, "Tue").click()
        p.page.keyboard.press("Delete")                                    # a draft edit
        wait_for(lambda: cell(p, 1, "Tue").get_attribute("data-count") == "0", "the day deleted in the draft")
        assert "unsaved plan edit" in p.page.locator("#undo-btn").get_attribute("title")
        cell(p, 1, "Tue").focus()
        p.page.keyboard.press("Control+z")                                 # undoes the draft edit, not the profile change
        wait_for(lambda: cell(p, 1, "Tue").get_attribute("data-count") == "1", "the draft edit undone")
        assert rest() == 55 and p.page.locator(".plan-head [data-role='unsaved']").count() == 0
        cell(p, 1, "Tue").focus()
        p.page.keyboard.press("Control+y")
        wait_for(lambda: cell(p, 1, "Tue").get_attribute("data-count") == "0", "the draft edit redone")
        n_plans = len(server.call("GET", "/api/plans").json())
        p.page.locator(".lib-actions [data-action='duplicate']").click()   # works on the saved plan: refused
        p.page.locator(".toast", has_text="Save or discard").first.wait_for(timeout=15000)
        assert len(server.call("GET", "/api/plans").json()) == n_plans
        assert p.page.locator("[data-role='applied'] [data-action='save-back']").count() == 0 or             p.page.locator("[data-role='applied'] [data-action='save-back']").first.is_disabled()
        # the plan is archived elsewhere while the draft has edits
        p.js(f"""async () => {{ await window.alex.api.post('/api/plans/{pid}/archive'); }}""")
        p.page.wait_for_selector(".plan-builder [data-role='changed-under']", timeout=20000)
        p.page.locator(".plan-head [data-action='save-plan']").click()
        p.page.wait_for_selector("dialog[open] footer button.primary")
        expect(p.page.locator("dialog[open]")).to_contain_text("over the change", use_inner_text=True)
        p.page.locator("dialog[open] footer button.primary").click()
        wait_for(lambda: p.page.locator(".plan-head [data-role='unsaved']").count() == 0, "the plan saved")
        got = plan(server, pid)
        assert got.get("archived") and not [d for d in got["days"] if (d["week"], d["weekday"]) == (1, "Tue")]
        assert p.page.locator(".plan-builder [data-role='changed-under']").count() == 0
        assert p.errors == [], p.errors
    finally:
        p.close()


def test_save_back_ticks_deleted_and_hand_added_rows(browser, server):
    """D-W193: the save-back dialog lists the edits (ticked), plan days no longer on the calendar and sessions added
    by hand (unticked); only the ticked rows are written."""
    made = make_tiny(server)
    r = server.call("POST", f"/api/plans/{made['id']}/apply", {"anchor_date": "2028-01-03", "anchor": "start"})
    assert r.status_code == 200, r.text
    iid = r.json()["instance"]["id"]
    ses = inst_sessions(server, iid)
    w1tue = next(d["id"] for d in made["days"] if (d["week"], d["weekday"]) == (1, "Tue"))
    w1thu = next(d["id"] for d in made["days"] if (d["week"], d["weekday"]) == (1, "Thu"))
    e = ses[w1tue]
    assert server.call("PUT", f"/api/calendar/{e['id']}", {**e, "km": e["km"] + 2}).status_code == 200
    assert server.call("DELETE", f"/api/calendar/{ses[w1thu]['id']}").status_code == 200
    hand = server.call("POST", "/api/calendar", {"id": "", "date": e["date"], "sport": "run", "workout": "wo_ga", "km": 4, "slot": "pm"}).json()
    p = open_page(browser, server, f"#/calendar?instance={iid}&date={e['date']}", "[data-role='instance-actions'] [data-action='save-back']")
    try:
        p.page.locator("[data-role='instance-actions'] [data-action='save-back']").click()
        p.page.wait_for_selector("dialog [data-role='save-back-group'][data-group='added']")
        inc = lambda key: p.page.locator(f"dialog input[data-role='include'][data-key='{key}']")
        expect(inc(w1tue)).to_be_checked()
        expect(inc(w1thu)).not_to_be_checked()
        expect(inc(hand["id"])).not_to_be_checked()
        expect(p.page.locator("dialog [data-role='ticked-count']")).to_contain_text("1 of 3", use_inner_text=True)
        shot(p, "save-back-ticks")
        inc(hand["id"]).check()
        wait_for(lambda: "2 of 3" in p.page.locator("dialog [data-role='ticked-count']").inner_text(), "the count")
        p.page.locator("dialog button[data-action='overwrite']").click()
        wait_for(lambda: len(plan(server, made["id"])["days"]) == 9, "the plan saved with the added day")
        days = plan(server, made["id"])["days"]
        assert w1thu in {d["id"] for d in days}                                        # unticked: kept
        tue = sorted((d.get("slot") or "", d["km"]) for d in days if (d["week"], d["weekday"]) == (1, "Tue"))
        assert tue == [("", e["km"] + 2), ("pm", 4)]
        assert server.call("GET", f"/api/calendar/{hand['id']}").json()["from_plan"]["instance"] == iid
        assert p.errors == [], p.errors
    finally:
        p.close()
