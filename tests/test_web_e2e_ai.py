"""QoL-22 in the browser (docs/architecture.md#ai-access): a change Claude applies through the batch shows in the open
window as a quiet refresh with a "Claude: … · Undo" toast, never the "changed elsewhere" dialog; Settings → AI access
at 1920 and ~960 px. Desktop widths only. A throw-away copy of the workspace and config folder (``server`` fixture)."""
import datetime as dt

import pytest

pytest.importorskip("playwright.sync_api", reason="Playwright is not installed (test-only)")
pytest.importorskip("uvicorn", reason="uvicorn is not installed")
from test_web_e2e import Page, expect, page, server, settled_box  # noqa: E402,F401  (fixtures used by name)

AI = {"X-Alex-Client": "mcp; tests"}


def ai_batch(server, ops, label):
    p = server.call("POST", "/api/batch/preview", {"label": label, "ops": ops, "strict": True}, AI).json()
    assert p["can_apply"], p
    r = server.call("POST", "/api/batch/apply", {"preview_id": p["preview_id"]}, {**AI, "If-Match": p["etag"]})
    assert r.status_code == 200, r.text
    return p


def future_day(server, days=9):
    return (dt.date.today() + dt.timedelta(days=days)).isoformat()


def add_run(server, label="Add an easy run"):
    wo = server.call("GET", "/api/workouts").json()[0]["id"]
    day = future_day(server)
    p = ai_batch(server, [{"op": "add_session", "date": day, "workout": wo, "km": 8, "note": "from Claude",
                           "ref": "$run"}], label)
    return p["refs"]["$run"]


@pytest.mark.parametrize("width", [1920, 960])
def test_an_ai_change_refreshes_quietly_with_a_toast_and_undo(browser, server, width):
    page = Page(browser, server, width=width)
    try:
        page.go("#/calendar")
        page.page.locator(".calendar-box .fc-daygrid-day").first.wait_for(timeout=20000)
        page.keep_toasts()
        new_id = add_run(server)
        page.js("() => window.dispatchEvent(new Event('focus'))")           # back from Claude: the window looks again
        toast = page.page.locator(".toast", has_text="Claude: Add an easy run")
        expect(toast).to_be_visible()
        assert page.page.locator("dialog[open]").count() == 0
        page.eventually(f"window.alex.state.ws.calendar.some(e => e.id === '{new_id}')")
        page.eventually("window.alex.api.getEtag() === window.alex.state.lock.etag")
        box = settled_box(toast)
        assert box["x"] >= 0 and box["x"] + box["width"] <= width + 1
        toast.locator("button", has_text="Undo").click()
        page.eventually(f"!window.alex.state.ws.calendar.some(e => e.id === '{new_id}')")
        assert server.call("GET", f"/api/calendar/{new_id}").status_code == 404
        expect(page.page.locator(".toast", has_text="Undone: Claude: Add an easy run")).to_be_visible()
        assert not page.errors, page.errors
    finally:
        page.close()


def test_undoing_claudes_change_in_another_window_isnt_shown_as_a_new_claude_change(browser, server):
    """Fix pack 1 (fix 7): the undo used to be logged as another change "by Claude", so a window that had shown Claude's
    change showed "Claude: ..." again when the user undid it elsewhere."""
    one = Page(browser, server, width=1920)
    two = None
    try:
        one.go("#/calendar")
        one.page.locator(".calendar-box .fc-daygrid-day").first.wait_for(timeout=20000)
        one.keep_toasts()
        new_id = add_run(server)
        one.js("() => window.dispatchEvent(new Event('focus'))")
        expect(one.page.locator(".toast", has_text="Claude: Add an easy run")).to_be_visible()
        one.eventually("window.alex.api.getEtag() === window.alex.state.lock.etag")
        two = Page(browser, server, width=960)                          # another window, opened after Claude's change
        two.go("#/calendar")
        two.page.locator(".calendar-box .fc-daygrid-day").first.wait_for(timeout=20000)
        assert two.page.locator(".toast", has_text="Claude: Add an easy run").count() == 0
        two.js("() => window.alex.undo()")
        two.eventually(f"!window.alex.state.ws.calendar.some(e => e.id === '{new_id}')")
        one.js("() => window.dispatchEvent(new Event('focus'))")        # window one looks again
        one.eventually(f"!window.alex.state.ws.calendar.some(e => e.id === '{new_id}')")
        one.page.wait_for_timeout(1000)
        assert one.page.locator(".toast", has_text="Claude: Add an easy run").count() == 1      # the original, not a new one
        assert not one.errors and not two.errors, (one.errors, two.errors)
    finally:
        one.close()
        if two:
            two.close()


def test_an_undo_of_claudes_change_not_yet_seen_here_isnt_announced_as_claudes(page, server):
    """Fix pack 2 (R8): Claude changes the plan and the user undoes it in another window before this one looked: this
    window refreshes quietly and says nothing about Claude. Claude undoing its own change says that, without Undo."""
    page.keep_toasts()
    new_id = add_run(server)
    assert server.call("POST", "/api/undo").status_code == 200              # the user, in another window
    page.js("() => window.dispatchEvent(new Event('focus'))")
    page.eventually("window.alex.api.getEtag() === window.alex.state.lock.etag")
    page.eventually(f"!window.alex.state.ws.calendar.some(e => e.id === '{new_id}')")
    page.page.wait_for_timeout(500)
    assert page.page.locator(".toast", has_text="Claude").count() == 0
    new_id = add_run(server, "Add a long run")
    page.js("() => window.dispatchEvent(new Event('focus'))")
    expect(page.page.locator(".toast", has_text="Claude: Add a long run")).to_be_visible()
    page.eventually("window.alex.api.getEtag() === window.alex.state.lock.etag")
    assert server.call("POST", "/api/undo", None, AI).status_code == 200       # Claude undoes it
    page.js("() => window.dispatchEvent(new Event('focus'))")
    toast = page.page.locator(".toast", has_text="Claude undid its change: Claude: Add a long run")
    expect(toast).to_be_visible()
    assert toast.locator("button", has_text="Undo").count() == 0
    page.eventually(f"!window.alex.state.ws.calendar.some(e => e.id === '{new_id}')")
    assert not page.errors, page.errors


def test_a_stale_write_after_an_ai_change_doesnt_ask_to_reload(page, server):
    page.keep_toasts()
    new_id = add_run(server, "Add a run")
    page.js("""() => window.alex.api.get('/api/settings').then(s => window.alex.api.put('/api/settings', {...s, fill_min_km: 2})).catch(() => null)""")
    expect(page.page.locator(".toast", has_text="Your last edit wasn't saved")).to_be_visible()
    assert page.page.locator("dialog[open]").count() == 0
    page.eventually(f"window.alex.state.ws.calendar.some(e => e.id === '{new_id}')")
    assert server.call("GET", "/api/settings").json()["fill_min_km"] != 2


def test_an_app_change_from_another_tab_still_asks_to_reload(page, server):
    s = server.call("GET", "/api/settings").json()
    assert server.call("PUT", "/api/settings", {**s, "workspace_name": "Other tab"}).status_code == 200
    page.js("() => window.dispatchEvent(new Event('focus'))")
    page.js("""() => window.alex.api.get('/api/settings').then(s => window.alex.api.put('/api/settings', {...s, fill_min_km: 2})).catch(() => null)""")
    expect(page.page.locator("dialog[open]")).to_contain_text("Someone else changed the workspace", use_inner_text=True)


@pytest.mark.parametrize("width", [1920, 960])
def test_settings_ai_access(browser, server, width):
    page = Page(browser, server, width=width)
    try:
        page.go("#/settings")
        panel = page.page.locator("#ai-access")
        expect(panel.locator("h2")).to_have_text("AI access (Claude)")
        expect(panel.locator('[data-field="ai_access"] input:checked')).to_have_value("write")
        expect(panel.locator('[data-role="ai-desktop"]')).to_contain_text("mcp_server.py")
        expect(panel.locator('[data-role="ai-code"]')).to_contain_text("claude mcp add --scope user alex-planner")
        expect(panel.locator('[data-role="ai-last"]')).to_contain_text("None since the app started")
        panel.locator('[data-field="ai_access"] label', has_text="Read only").click()
        page.eventually("true")
        expect(page.page.locator(".toast", has_text="AI access: Read only")).to_be_visible()
        assert server.call("GET", "/api/ai-access").json()["mode"] == "read"
        expect(panel.locator('[data-field="ai_access"] input:checked')).to_have_value("read")
        # the athlete's activity level (workspace settings)
        panel.locator('[data-field="ai_activity_level"] select').select_option(label="Level 3: less detail")
        page.eventually("window.alex.state.ws.settings.ai_activity_level === 3")
        assert server.call("GET", "/api/settings").json()["ai_activity_level"] == 3
        box = settled_box(panel)
        assert box["x"] >= 0 and box["x"] + box["width"] <= width + 1
        page.no_sideways_scroll()
        assert not page.errors, page.errors
    finally:
        page.close()


@pytest.mark.parametrize("width", [1920, 960])
def test_the_activity_level_picker_is_live(browser, server, width):
    """QoL-22 add-on (D-W280): the Level 2 / Level 3 picker sets what ``GET /api/activities/ai`` (the tools' route) builds,
    per athlete, as one undoable change; the line under it says what Claude gets."""
    page = Page(browser, server, width=width)
    try:
        page.go("#/settings")
        panel = page.page.locator("#ai-access")
        picker = panel.locator('[data-field="ai_activity_level"]')
        expect(picker.locator("select option:checked")).to_have_text("Level 2: training only")
        expect(picker).to_contain_text("What Claude gets of your completed activities")
        expect(picker).to_contain_text("Your plan itself (dates, session names, notes) is always readable")
        assert "Used once" not in picker.inner_text()
        got = server.call("GET", "/api/activities/ai?view=activities&from=2026-11-16&to=2026-11-22", None, AI).json()
        assert got["level"] == 2 and "Level 2" in got["level_text"]
        picker.locator("select").select_option(label="Level 3: less detail")
        page.eventually("window.alex.state.ws.settings.ai_activity_level === 3")
        got = server.call("GET", "/api/activities/ai?view=activities&from=2026-11-16&to=2026-11-22", None, AI).json()
        assert got["level"] == 3 and got["range"]["from_day"] == 0 and "Level 3" in got["level_text"]
        loose = server.call("GET", "/api/activities/ai?view=activities&level=2&from=2026-11-16&to=2026-11-22", None, AI).json()
        assert loose["level"] == 3 and "level 3 applies" in loose["level_note"]       # a tool can't loosen it
        assert server.call("GET", "/api/ai-access").json()["activity_level"] == 3
        box = settled_box(panel)
        assert box["x"] >= 0 and box["x"] + box["width"] <= width + 1
        page.no_sideways_scroll()
        # one undoable change: Ctrl+Z puts Level 2 back and the picker follows
        page.page.locator("body").click(position={"x": 5, "y": 5})
        page.page.keyboard.press("Control+z")
        page.eventually("!window.alex.state.ws.settings.ai_activity_level")
        expect(picker.locator("select option:checked")).to_have_text("Level 2: training only")
        assert server.call("GET", "/api/activities/ai?view=activities&from=2026-11-16&to=2026-11-22", None, AI).json()["level"] == 2
        assert not page.errors, page.errors
    finally:
        page.close()


def test_settings_shows_the_last_ai_change(page, server):
    add_run(server, "Add a run")
    page.go("#/settings")
    expect(page.page.locator('#ai-access [data-role="ai-last"]')).to_contain_text("Claude: Add a run")


@pytest.mark.parametrize("width", [1920, 960])
def test_claude_can_push_checkbox_and_the_message(browser, server, width):
    """D-W382, D-W388: the setting is off, greyed unless Read and write; a push Claude made shows once, without Undo."""
    page = Page(browser, server, width=width)
    try:
        page.keep_toasts()
        page.go("#/settings")
        panel = page.page.locator("#ai-access")
        box = panel.locator('[data-field="ai_push"] input[type=checkbox]')
        expect(box).not_to_be_checked()
        box.check()
        expect(page.page.locator(".toast", has_text="Claude can push to Garmin")).to_be_visible()
        assert server.call("GET", "/api/ai-access").json()["push"] is True
        panel.locator('[data-field="ai_access"] label', has_text="Read only").click()
        expect(panel.locator('[data-field="ai_push"] input[type=checkbox]')).to_be_disabled()
        page.no_sideways_scroll()
        server.state.ai_push.last = {"id": "p1", "at": "2026-12-21T10:00:00", "added": 3, "removed": 1, "deleted": 2,
                                     "complete": True}
        page.js("() => window.dispatchEvent(new Event('focus'))")
        toast = page.page.locator(".toast", has_text="Calendar: 3 added, 1 taken off. Workouts deleted: 2.")
        expect(toast).to_be_visible()
        assert toast.locator("button", has_text="Undo").count() == 0
        page.js("() => window.dispatchEvent(new Event('focus'))")
        page.page.wait_for_timeout(500)
        assert toast.count() == 1
        toast.locator("button", has_text="Open Sync").click()
        page.eventually("location.hash.startsWith('#/sync')")
        assert not page.errors, page.errors
    finally:
        page.close()
