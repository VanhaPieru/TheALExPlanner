"""WP9 end-to-end tests of the editable calendar in a real browser (Playwright + Chromium), against the real API on a
throw-away copy of the sample season. Skipped like tests/test_web_e2e.py when Playwright, Chromium or uvicorn
are missing. The server's clock and the browser's are both fixed at Nov 4, 2026, so "today" and the frozen (past)
days don't depend on when the tests run.

Checked: a drag move, a Ctrl-drag copy and an undo; the day editor changing km and reps with the preview following;
the catch-up move of a frozen session (and a drag onto another past date staying refused); a week label typed by
hand; chips showing the sessions' own names and type colours; multi-select with a keyboard move and delete; the
"not on Garmin yet" dot (and the 501 before WP12 being quiet); and no sideways scroll at 960 px.
Set ALEX_SCREENSHOTS=<folder> to save screenshots of the month, the week and the day editor.
"""
import datetime as dt
import os
import re
import shutil
from pathlib import Path

import pytest

pytest.importorskip("playwright.sync_api", reason="Playwright is not installed (test-only)")
pytest.importorskip("uvicorn", reason="uvicorn is not installed")
from playwright.sync_api import expect  # noqa: E402

from test_web_e2e import Page, Server, settled_box  # noqa: E402  (the browser fixture is conftest's, one per run)

NOW = dt.datetime(2026, 11, 4, 9, 30, 0)
TODAY = "2026-11-04"


@pytest.fixture
def server(tmp_path, template_folder):
    folder = tmp_path / "data"
    shutil.copytree(template_folder, folder)
    srv = Server(folder, tmp_path / "cfg", clock=lambda: NOW)
    yield srv
    srv.stop()


_PUMP = []          # the page whose events wait_for() keeps serving (the routes run in this thread)


def open_calendar(browser, server, query="date=2026-11-15", width=1366, height=1700):
    p = Page(browser, server, width=width, height=height, now=NOW.isoformat())
    _PUMP[:] = [p]
    p.go(f"#/calendar?{query}")
    p.page.wait_for_selector(".fc-event.chip", timeout=15000)
    p.page.wait_for_selector(".week-cell[data-week]", timeout=15000)
    return p


def sessions(server):
    return server.call("GET", "/api/calendar").json()


def free_days(server, first, last, n=1):
    taken = {e["date"] for e in sessions(server)}
    d, out = dt.date.fromisoformat(first), []
    while d.isoformat() <= last and len(out) < n:
        if d.isoformat() not in taken:
            out.append(d.isoformat())
        d += dt.timedelta(days=1)
    assert len(out) == n, "not enough empty days in the test data"
    return out


def chip(page, entry_id):
    return page.page.locator(f'.fc-event[data-entry="{entry_id}"]')


def redrawn(page, entry_id):
    """Wait until the calendar shows the session on the day it has now, and leaves its chip alone for half a second: a chip
    that is drawn again while it is dragged is dropped nowhere (seen on GitHub's slower machines, right after an undo)."""
    def there():
        return page.js("""async id => {
            const day = (await (await fetch(`/api/calendar/${id}`)).json()).date;
            const find = () => document.querySelector(`.fc-daygrid-day[data-date="${day}"] .fc-event[data-entry="${id}"]`);
            const before = find();
            await new Promise(done => setTimeout(done, 500));
            return !!before && find() === before; }""", entry_id)
    wait_for(there, "the calendar to be drawn again")


def drag(page, entry_id, date, ctrl=False):
    redrawn(page, entry_id)
    src = chip(page, entry_id)
    b = settled_box(src)
    tgt = page.page.locator(f'.fc-daygrid-day[data-date="{date}"]')
    tb = settled_box(tgt)
    sx, sy = b["x"] + b["width"] / 2, b["y"] + b["height"] / 2
    page.page.mouse.move(sx, sy)
    page.page.mouse.down()
    page.page.mouse.move(sx + 8, sy + 8, steps=3)
    page.page.mouse.move(tb["x"] + tb["width"] / 2, tb["y"] + tb["height"] / 2 + 10, steps=15)
    if ctrl:
        page.page.keyboard.down("Control")
    page.page.mouse.up()
    if ctrl:
        page.page.keyboard.up("Control")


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


def make(server, workout, km, date=None):
    """A new live session (through the API): on `date`, or on the first empty day from Nov 5."""
    date = date or free_days(server, "2026-11-05", "2027-06-01")[0]
    r = server.call("POST", "/api/calendar", {"id": "", "date": date, "sport": "run", "workout": workout, "km": km})
    assert r.status_code == 201, r.text
    return r.json()


def free_pair(server):
    """Two empty days (from Nov 5, close together) that are still empty a week later: room to move both by 7 days."""
    taken = {e["date"] for e in sessions(server)}
    day = lambda d: d.isoformat()
    out, d = [], dt.date(2026, 11, 5)
    while len(out) < 2:
        if day(d) not in taken and day(d + dt.timedelta(days=7)) not in taken and day(d + dt.timedelta(days=7)) not in out:
            out.append(day(d))
        d += dt.timedelta(days=1)
    return out


def undo(p, label):
    """Ctrl+Z once the page knows that the change called `label` is the one to undo (it re-reads that after a write)."""
    wait_for(lambda: label in ((p.js("window.alex.state.changes && window.alex.state.changes.undo_label")) or ""), f"undo label {label!r}")
    p.page.locator("body").press("Control+z")


def live(server, pred=lambda e: True, after="2026-11-05", before="2026-11-29"):
    return next(e for e in sessions(server) if not e["frozen"] and after <= e["date"] <= before and pred(e))


# ----------------------------------------------------------------------------- drag: move, Ctrl-copy, undo
def test_drag_moves_ctrl_drag_copies_and_undo_reverts(browser, server):
    p = open_calendar(browser, server)
    try:
        e = live(server, lambda x: x["from_plan"] is not None)
        count = len(sessions(server))
        day1, day2 = free_days(server, "2026-11-05", "2026-11-29", 2)
        drag(p, e["id"], day1)
        moved = wait_for(lambda: (lambda c: c if c["date"] == day1 else None)(server.call("GET", f"/api/calendar/{e['id']}").json()), "the move")
        assert moved["from_plan"] == e["from_plan"] and len(sessions(server)) == count
        # undo (Ctrl+Z with the focus outside a text box)
        undo(p, "Edit workout")
        wait_for(lambda: server.call("GET", f"/api/calendar/{e['id']}").json()["date"] == e["date"], "the undo")
        p.page.wait_for_selector(f'.fc-event[data-entry="{e["id"]}"]')
        # Ctrl-drag copies: the original stays, a new unlinked session appears on the target day
        drag(p, e["id"], day2, ctrl=True)
        wait_for(lambda: len(sessions(server)) == count + 1, "the copy")
        copy = next(x for x in sessions(server) if x["date"] == day2)
        assert copy["id"] != e["id"] and copy["workout"] == e["workout"] and copy["km"] == e["km"] and copy["from_plan"] is None
        assert server.call("GET", f"/api/calendar/{e['id']}").json()["date"] == e["date"]
        assert [c["label"] for c in server.call("GET", "/api/changes").json()["changes"]][-1].startswith("Add workout")
        assert p.errors == [], p.errors
    finally:
        p.close()


# ----------------------------------------------------------------------------- the day editor
def test_day_editor_changes_km_and_reps_with_a_live_preview(browser, server):
    e = make(server, "wo_vo2", 13)
    p = open_calendar(browser, server)
    try:
        p.go(f"#/calendar?date={e['date']}&entry={e['id']}")
        p.page.wait_for_selector("dialog.dialog .preview .name")
        name = lambda: p.page.locator("dialog.dialog .preview-body .name").inner_text()
        before = name()
        assert f"{e['km']:g} km" in before
        km = p.page.locator('dialog [data-field="km"] input')
        km.fill("15")
        km.press("Tab")
        wait_for(lambda: "15 km" in name(), "the preview to follow the km")
        reps = p.page.locator('dialog .block.main [data-field$="params.reps"] input').first
        reps.fill("7")
        wait_for(lambda: "7×" in name() or "7 ×" in name(), "the preview to follow the reps")
        assert name() != before
        assert p.page.locator("dialog .block.changed").count() == 1                    # marked "changed today"
        p.page.locator('dialog button[data-action="save"]').click()
        saved = wait_for(lambda: (lambda c: c if c["km"] == 15 else None)(server.call("GET", f"/api/calendar/{e['id']}").json()), "the save")
        assert list(saved["overrides"].values())[0]["params"]["reps"] == 7
        p.page.wait_for_selector("dialog", state="detached")
        # the chip shows the day's own name
        wait_for(lambda: "7×" in chip(p, e["id"]).inner_text(), "the chip to take the day's name")
        # undo restores the session as it was
        undo(p, "Edit workout")
        wait_for(lambda: server.call("GET", f"/api/calendar/{e['id']}").json()["km"] == e["km"], "the undo")
        assert p.errors == [], p.errors
    finally:
        p.close()


def test_day_editor_shows_zone_names_not_keys(browser, server):
    e = make(server, "wo_ga", 10)
    p = open_calendar(browser, server)
    try:
        p.go(f"#/calendar?date={e['date']}&entry={e['id']}")
        p.page.wait_for_selector("dialog.dialog .block .summary")
        text = " | ".join(p.page.locator("dialog .block .summary").all_inner_texts())
        zones = server.call("GET", "/api/zones").json()
        zones = [z["zone"] if "zone" in z else z for z in zones]
        keyed = [z for z in zones if z["key"] != z["name"] and re.search(rf"(?<![\w-]){re.escape(z['key'])}(?![\w-])", text)]
        assert not keyed, f"internal zone keys shown: {[z['key'] for z in keyed]} in {text!r}"
        assert any(z["name"] in text for z in zones), text         # at least one step shows its zone by name
    finally:
        p.close()


def test_day_editor_adds_strides_and_names_the_day(browser, server):
    e = make(server, "wo_ga", 10)
    p = open_calendar(browser, server)
    try:
        p.go(f"#/calendar?date={e['date']}&entry={e['id']}")
        p.page.wait_for_selector("dialog.dialog .preview .name")
        p.page.locator('dialog button[data-action="add-set"]').click()
        wait_for(lambda: "strides" in p.page.locator("dialog .preview-body .name").inner_text().lower(), "the added set in the name")
        assert p.page.locator("dialog .block.added").count() == 1
        p.page.locator('dialog button[data-action="save"]').click()
        wait_for(lambda: server.call("GET", f"/api/calendar/{e['id']}").json()["added"], "the save")
        types = {t["key"]: t["name"] for t in server.call("GET", "/api/types").json()}
        row = next(r for r in server.call("GET", "/api/calendar?resolved=true").json() if r["id"] == e["id"])
        assert types[row["type"]] == "GA + speed" and "strides" in row["name"]
    finally:
        p.close()


# ----------------------------------------------------------------------------- the catch-up move of a frozen session
def test_catch_up_move_of_a_frozen_session(browser, server):
    p = open_calendar(browser, server, "date=2026-11-02")
    try:
        f = next(e for e in sessions(server) if e["frozen"] and "2026-10-26" <= e["date"] <= "2026-11-03")
        day, = free_days(server, "2026-11-05", "2026-11-29")
        past = free_days(server, "2026-10-26", "2026-11-03")[0]
        # a drag onto another past date stays refused
        drag(p, f["id"], past)
        p.page.wait_for_selector(".toast.warn")
        assert server.call("GET", f"/api/calendar/{f['id']}").json()["date"] == f["date"]
        p.page.wait_for_selector(f'.fc-event[data-entry="{f["id"]}"]')
        # a drag onto a later day asks once, then unfreezes and moves it
        drag(p, f["id"], day)
        p.page.wait_for_selector("dialog.dialog [data-action='true']")
        p.page.locator("dialog.dialog [data-action='true']").click()
        e = wait_for(lambda: (lambda c: c if c["date"] == day else None)(server.call("GET", f"/api/calendar/{f['id']}").json()), "the catch-up move")
        assert e["frozen"] is False and e["frozen_snapshot"] is None
        log = server.call("GET", "/api/changes").json()["changes"]
        assert sum("Move frozen workout" in c["label"] for c in log) == 1                # ONE change
        undo(p, "Move frozen workout")
        back = wait_for(lambda: (lambda c: c if c["frozen"] else None)(server.call("GET", f"/api/calendar/{f['id']}").json()), "the undo")
        assert back["date"] == f["date"] and back["frozen_snapshot"] == f["frozen_snapshot"]
        assert p.errors == [], p.errors
    finally:
        p.close()


def test_a_frozen_session_opens_read_only_with_unfreeze(browser, server):
    p = open_calendar(browser, server, "date=2026-11-02")
    try:
        f = next(e for e in sessions(server) if e["frozen"] and "2026-10-26" <= e["date"] <= "2026-11-03")
        chip(p, f["id"]).click()
        p.page.wait_for_selector('dialog [data-frozen="1"]')
        assert p.page.locator('dialog button[data-action="unfreeze"]').count() == 1
        p.page.locator('dialog button[data-action="unfreeze"]').click()
        p.page.locator("dialog.dialog[open] >> nth=-1").locator("[data-action='true']").click()
        wait_for(lambda: server.call("GET", f"/api/calendar/{f['id']}").json()["frozen"] is False, "the unfreeze")
        p.page.wait_for_selector('dialog [data-field="km"] input')                       # now the editable editor
    finally:
        p.close()


# ----------------------------------------------------------------------------- week labels
def test_type_a_week_label(browser, server):
    p = open_calendar(browser, server)
    try:
        monday = "2026-11-16"
        cell = p.page.locator(f'.week-cell[data-week="{monday}"]')
        assert cell.count() == 1 and "km" in cell.inner_text()
        cell.click()
        p.page.wait_for_selector('dialog [data-field="label"] input')
        p.page.locator('dialog [data-field="label"] input').fill("Sick week")
        p.page.locator("dialog button[data-action='save']").click()
        wait_for(lambda: any(w["week_start"] == monday and w["label"] == "Sick week" for w in server.call("GET", "/api/workspace").json()["workspace"]["calendar_weeks"]), "the label")
        wait_for(lambda: "Sick week" in p.page.locator(f'.week-cell[data-week="{monday}"]').inner_text(), "the label on the week")
        week = server.call("GET", f"/api/weeks?from={monday}&to={monday}").json()[0]
        assert week["label"] == "Sick week"
        assert p.errors == [], p.errors
    finally:
        p.close()


def test_week_totals_match_the_api(browser, server):
    p = open_calendar(browser, server)
    try:
        for w in server.call("GET", "/api/weeks?from=2026-11-02&to=2026-11-29").json():
            text = p.page.locator(f'.week-cell[data-week="{w["week_start"]}"]').inner_text()
            assert f"{int(w['km'] + 0.5)} km" in text and re.search(rf"{w['workouts']} sessions?", text) and f"{w['quality']} Q" in text
    finally:
        p.close()


# ----------------------------------------------------------------------------- chips show the sessions' own names
def test_chips_show_the_resolved_names_and_type_colours(browser, server):
    e = make(server, "wo_ga", 10)
    ga = next(w for w in server.call("GET", "/api/workspace").json()["workspace"]["workouts"] if w["id"] == "wo_ga")
    run = next(b for b in ga["blocks"] if b["type"] == "Run")
    added = [{"after": run["id"], "block": {"id": "d1", "kind": "set", "set": "set_strides", "params": {"reps": 6, "length": 100}}}]
    assert server.call("PUT", f"/api/calendar/{e['id']}", {**e, "added": added}).status_code == 200
    p = open_calendar(browser, server, f"date={e['date']}")
    try:
        shown = set(p.js("[...document.querySelectorAll('.fc-event[data-entry]')].map(c => c.dataset.entry)"))
        rows = [r for r in server.call("GET", "/api/calendar?resolved=true").json() if r["id"] in shown]
        assert len(rows) >= 4
        types = {t["key"]: t for t in server.call("GET", "/api/types").json()}
        for r in rows:
            c = chip(p, r["id"])
            want = re.sub(r" · [\d.,]+ km.*$", "", r["name"].removeprefix("ALEX · "))
            assert c.count() == 1 and want in c.inner_text(), (r["date"], want, c.inner_text())
            assert c.evaluate("el => el.style.getPropertyValue('--chip-bg')").upper() == types[r["type"]]["color"].upper()
        strides = chip(p, e["id"])
        expect(strides).to_contain_text("GA + 6 strides", use_inner_text=True)
        assert p.errors == [], p.errors
    finally:
        p.close()


# ----------------------------------------------------------------------------- multi-select and the keyboard
def test_multi_select_moves_and_deletes_with_the_keyboard(browser, server):
    d1, d2 = free_pair(server)
    pair = [make(server, "wo_ga", 8, d1), make(server, "wo_rec", 6, d2)]
    assert len({e["date"] for e in pair}) == 2
    p = open_calendar(browser, server, f"date={pair[0]['date']}")
    try:
        chip(p, pair[0]["id"]).click(modifiers=["Control"])
        chip(p, pair[1]["id"]).click(modifiers=["Control"])
        assert p.page.locator(".fc-event.selected").count() == 2
        expect(p.page.locator(".selbar")).to_contain_text("2 sessions selected", use_inner_text=True)
        p.page.locator(".selbar input").fill("7")
        p.page.locator(".selbar button[data-action='later']").click()                     # a week later, both, one change
        wait_for(lambda: all(server.call("GET", f"/api/calendar/{e['id']}").json()["date"] != e["date"] for e in pair), "the bulk move")
        log = server.call("GET", "/api/changes").json()["changes"]
        assert log[-1]["label"] == "Move 2 sessions" and sum(c["label"] == "Move 2 sessions" for c in log) == 1
        undo(p, "Move 2 sessions")
        wait_for(lambda: all(server.call("GET", f"/api/calendar/{e['id']}").json()["date"] == e["date"] for e in pair), "the undo")
        # keyboard: Alt+ArrowDown moves the selection a week, Delete asks and removes it
        p.page.wait_for_selector(f'.fc-event[data-entry="{pair[0]["id"]}"]')
        chip(p, pair[0]["id"]).focus()
        p.page.keyboard.press("Alt+ArrowDown")
        wait_for(lambda: all(server.call("GET", f"/api/calendar/{e['id']}").json()["date"] != e["date"] for e in pair), "the Alt+arrow move")
        p.page.wait_for_selector(f'.fc-event[data-entry="{pair[0]["id"]}"]')
        chip(p, pair[0]["id"]).focus()
        p.page.keyboard.press("Delete")
        p.page.wait_for_selector("dialog.dialog [data-action='true']")
        p.page.locator("dialog.dialog [data-action='true']").click()
        wait_for(lambda: server.call("GET", f"/api/calendar/{pair[0]['id']}").status_code == 404, "the delete")
        assert p.errors == [], p.errors
    finally:
        p.close()


# ----------------------------------------------------------------------------- "not on Garmin yet" (QoL-4)
def test_not_on_garmin_dots_appear_once_the_status_exists_and_the_501_is_quiet(browser, server):
    p = Page(browser, server, height=1700, now=NOW.isoformat())       # WP12 built the status: a 501 is simulated
    p.ctx.route("**/api/garmin/status", lambda r: r.fulfill(status=501, content_type="application/json",
                body='{"error": "Not implemented", "issues": [], "detail": {"wp": "WP12"}}'))
    _PUMP[:] = [p]
    p.page.reload()
    p.page.wait_for_selector("html[data-ready='1']")
    p.go("#/calendar?date=2026-11-15")
    p.page.wait_for_selector(".fc-event.chip", timeout=15000)
    try:
        assert p.page.locator(".fc-event.dirty").count() == 0                              # 501 before WP12: nothing shown
        assert p.page.locator(".toast").count() == 0 and p.errors == []
    finally:
        p.close()
    p = Page(browser, server, height=1700, now=NOW.isoformat())
    _PUMP[:] = [p]
    try:
        p.ctx.route("**/api/garmin/status", lambda r: r.fulfill(status=200, content_type="application/json",
                    body='{"tokens_present": false, "pending_changes": 3, "prefix": "ALEX · "}'))
        p.page.reload()
        p.page.wait_for_selector("html[data-ready='1']")
        p.go("#/calendar?date=2026-11-15")
        p.page.wait_for_selector(".fc-event.chip.dirty", timeout=20000)
        n = p.page.locator(".fc-event.chip.dirty").count()
        assert n > 0
        assert p.page.locator(".fc-event.chip.frozen.dirty").count() == 0                  # past days never are
    finally:
        p.close()


def test_a_session_only_moved_since_its_push_has_the_dot_like_the_sync_count(browser, server):
    """D-W108 amended: the dot follows garmin_sync.pending (version, date and name), not the version alone."""
    rows = server.call("GET", "/api/calendar?from=2026-11-09&to=2026-11-22&resolved=true").json()
    live_rows = [r for r in rows if not r["frozen"] and r["hash"] and r["date"] >= NOW.date().isoformat()]
    same, moved = live_rows[0], live_rows[1]

    def linked(r, date):
        return {"workout_id": 1, "calendar_item_id": 2, "pushed_hash": r["hash"], "pushed_at": "2026-11-01T08:00:00",
                "pushed_snapshot": {"date": date, "name": r["name"], "steps": []}}

    def fake(route):
        resp = route.fetch()
        data = resp.json()
        if isinstance(data, list):
            for r in data:
                if r["id"] == same["id"]:
                    r["garmin"] = linked(r, r["date"])
                elif r["id"] == moved["id"]:
                    r["garmin"] = linked(r, "2026-10-01")                                 # pushed on another date
        route.fulfill(response=resp, json=data)
    p = Page(browser, server, height=1700, now=NOW.isoformat())
    _PUMP[:] = [p]
    try:
        p.ctx.route("**/api/calendar?*", fake)
        p.ctx.route("**/api/garmin/status", lambda r: r.fulfill(status=200, content_type="application/json",
                    body='{"tokens_present": true, "pending_changes": 3, "prefix": "ALEX · "}'))
        p.page.reload()
        p.page.wait_for_selector("html[data-ready='1']")
        p.go("#/calendar?date=2026-11-15")
        p.page.wait_for_selector(".fc-event.chip.dirty", timeout=20000)
        assert "dirty" not in p.page.locator(f'.fc-event[data-entry="{same["id"]}"]').get_attribute("class")
        assert "dirty" in p.page.locator(f'.fc-event[data-entry="{moved["id"]}"]').get_attribute("class")
        assert p.errors == [], p.errors
    finally:
        p.close()


# ----------------------------------------------------------------------------- 960 px (half a screen), screenshots
def test_960_px_has_no_sideways_scroll_in_the_month_the_week_and_the_day_editor(browser, server):
    p = open_calendar(browser, server, width=960, height=900)
    try:
        for view in ("month", "week"):
            p.go(f"#/calendar?date=2026-11-15&view={view}")
            p.page.wait_for_selector(".fc-event.chip")
            p.page.wait_for_timeout(300)
            assert p.no_sideways_scroll(), view
            assert p.page.locator(".week-cell[data-week]").count() >= 1
        e = live(server)
        p.go(f"#/calendar?date={e['date']}&entry={e['id']}")
        p.page.wait_for_selector("dialog.dialog .preview .name")
        assert p.no_sideways_scroll()
        assert p.eventually("(() => { const d = document.querySelector('dialog[open]'); return d.scrollWidth <= d.clientWidth + 1; })()")
    finally:
        p.close()


@pytest.mark.screenshots                              # only with ALEX_SCREENSHOTS: python dev/screenshots.py
def test_screenshots(browser, server):
    shots = os.environ.get("ALEX_SCREENSHOTS")
    if not shots:
        pytest.skip("set ALEX_SCREENSHOTS=<folder> to save the calendar screenshots")
    out = Path(shots)
    p = open_calendar(browser, server, "date=2026-11-15", height=1500)
    try:
        p.page.wait_for_timeout(600)
        p.page.screenshot(path=str(out / "wp9-month.png"), full_page=True)
        p.go("#/calendar?date=2026-11-15&view=week")
        p.page.wait_for_selector(".fc-dayGridWeek-view .fc-event")
        p.page.wait_for_timeout(600)
        p.page.screenshot(path=str(out / "wp9-week.png"), full_page=True)
        e = live(server, lambda x: x["workout"] == "wo_vo2")
        p.go(f"#/calendar?date={e['date']}&entry={e['id']}")
        p.page.wait_for_selector("dialog.dialog .preview .name")
        p.page.wait_for_timeout(600)
        p.page.screenshot(path=str(out / "wp9-day-editor.png"))
    finally:
        p.close()


# ----------------------------------------------------------------------------- WP10c: doubles and the time-of-day slot
def test_two_chips_on_one_day_ordered_by_slot_drag_one_and_add_another(browser, server):
    """D-W188, D-W190: a day holds several chips in slot order (AM first), each with its AM / PM tag; one of them can be
    dragged alone, onto a day that has a session too; "+ Add session" in the day editor opens a new one on that date."""
    day, other = free_days(server, "2026-11-16", "2026-11-28", 2)
    pm = make(server, "wo_ga", 12, day)
    assert server.call("PUT", f"/api/calendar/{pm['id']}", {**pm, "slot": "pm"}).status_code == 200
    am = make(server, "wo_ga", 6, day)
    assert server.call("PUT", f"/api/calendar/{am['id']}", {**am, "slot": "am"}).status_code == 200
    third = make(server, "wo_ga", 8, other)
    for width in (960, 1920):                                  # ~half a 1920 screen first (checks only), then full width
        p = open_calendar(browser, server, query=f"date={day}", width=width, height=1300)
        try:
            cell = p.page.locator(f'.fc-daygrid-day[data-date="{day}"]')
            wait_for(lambda: cell.locator(".fc-event.chip").count() == 2, "two chips on the day")
            order = [c.get_attribute("data-entry") for c in cell.locator(".fc-event.chip").all()]
            assert order == [am["id"], pm["id"]], order                                 # AM before PM
            expect(chip(p, am["id"]).locator(".slot-tag")).to_have_text("AM", use_inner_text=True)
            expect(chip(p, pm["id"]).locator(".slot-tag")).to_have_text("PM", use_inner_text=True)
            for c in cell.locator(".fc-event.chip").all():                              # readable: inside the day
                b, cb = settled_box(c), settled_box(cell)
                assert b["width"] > 40 and b["x"] >= cb["x"] - 1 and b["x"] + b["width"] <= cb["x"] + cb["width"] + 1, (width, b, cb)
            if width == 960:
                assert p.errors == [], p.errors
                continue
            # drag the PM session alone onto a day with a session: a double there, the AM one stays
            drag(p, pm["id"], other)
            wait_for(lambda: server.call("GET", f"/api/calendar/{pm['id']}").json()["date"] == other, "the move")
            assert server.call("GET", f"/api/calendar/{am['id']}").json()["date"] == day
            assert server.call("GET", f"/api/calendar/{third['id']}").json()["date"] == other
            wait_for(lambda: p.page.locator(f'.fc-daygrid-day[data-date="{other}"] .fc-event.chip').count() == 2, "two chips on the target")
            # "+ Add session" from the day editor of the AM session: saves it, then a new session on the same date
            chip(p, am["id"]).click()
            p.page.wait_for_selector("dialog [data-action='add-session']")
            expect(p.page.locator("dialog [data-field='slot'] select option:checked")).to_have_text("Morning (AM)", use_inner_text=True)
            p.page.locator("dialog [data-action='add-session']").click()
            p.page.wait_for_selector("dialog [data-role='also-on-day']")
            expect(p.page.locator("dialog [data-role='also-on-day']")).to_contain_text("AM", use_inner_text=True)
            p.page.locator("dialog [data-field='slot'] select").select_option(label="Evening (PM)")
            km = p.page.locator('dialog [data-field="km"] input')
            km.fill("5")
            km.press("Tab")
            p.page.locator("dialog button[data-action='save']").click()
            wait_for(lambda: len([e for e in sessions(server) if e["date"] == day]) == 2, "the new session")
            new = next(e for e in sessions(server) if e["date"] == day and e["id"] != am["id"])
            assert new["slot"] == "pm" and new["km"] == 5
            assert p.errors == [], p.errors
        finally:
            p.close()
