"""WP17 screen fix pack: what is typed on the strength screens never vanishes without a word, and "Saved" is only said of
what was saved. In a real browser, with the made-up exercise list of tests/test_wp17_strength.py; same clock, helpers
and skips as tests/test_web_e2e_strength.py.

Checked, in the workout builder and the day editor: a line typed and not entered, Paste lines still open, values that
can't be read, a name taken meanwhile, lines entered while others are read or while a save runs, a double click on Save
(runs too), another name typed in an open line, the suggestion list and the buttons under it, text the box can't read;
and what the review's surviving mutants showed no test looked at."""
import re

import pytest

pytest.importorskip("playwright.sync_api", reason="Playwright is not installed (test-only)")
pytest.importorskip("uvicorn", reason="uvicorn is not installed")

from playwright.sync_api import expect  # noqa: E402
from test_web_e2e_calendar import free_days, wait_for  # noqa: E402
from test_web_e2e_strength import (WIDTHS, add_round_workout, add_session, add_strength, clean, day_rows, drag, enable,  # noqa: E402
                                   exercises, get, named, new_workout, ok, open_day, open_page, order, rows, save,
                                   server, session, shot, texts, wait_order, workouts)
SAVE = 'button[data-action="save"]'
UNSAVED = '[data-role="unsaved"]'


# ----------------------------------------------------------------------------- slow and failing requests, in the page
def delay(p, pattern, ms):
    """Hold the requests whose "METHOD /path" matches for `ms`; the page keeps running."""
    p.page.evaluate("""([pat, ms]) => { const real = window.__f || (window.__f = window.fetch.bind(window)); const re = new RegExp(pat);
      window.fetch = (u, o) => (re.test(((o && o.method) || 'GET') + ' ' + u) ? new Promise((r) => setTimeout(r, ms)).then(() => real(u, o)) : real(u, o)); }""", [pattern, ms])


def delay_first(p, pattern, ms):
    """Only the first one of them."""
    p.page.evaluate("""([pat, ms]) => { const real = window.__f || (window.__f = window.fetch.bind(window)); const re = new RegExp(pat); let n = 0;
      window.fetch = (u, o) => (re.test(((o && o.method) || 'GET') + ' ' + u) && !n++ ? new Promise((r) => setTimeout(r, ms)).then(() => real(u, o)) : real(u, o)); }""", [pattern, ms])


def answer(p, pattern, status, body):
    """Answer those requests here, without the server."""
    p.page.evaluate("""([pat, status, body]) => { const real = window.__f || (window.__f = window.fetch.bind(window)); const re = new RegExp(pat);
      window.fetch = (u, o) => (re.test(((o && o.method) || 'GET') + ' ' + u)
        ? Promise.resolve(new Response(JSON.stringify(body), { status, headers: { 'Content-Type': 'application/json' } })) : real(u, o)); }""", [pattern, status, body])


def unhook(p):
    p.page.evaluate("() => { if (window.__f) window.fetch = window.__f; }")


def toasts(p):
    return p.page.locator("#toasts .toast .msg").all_inner_texts()


def focused(p, attribute="dataset.action"):
    return p.page.evaluate(f"() => {{ const el = document.activeElement; return {'el.' + attribute if '.' in attribute or attribute == 'tagName' else f'el.getAttribute({attribute!r})'}; }}")


def builder_on(browser, server, name="Typed", width=1920):
    p = open_page(browser, server, "#/workouts", ".library-list .lib-item", width)
    return p, new_workout(p, name)


def box_of(scope):
    return scope.locator('[data-action="add-exercise"]')


def enter(scope, text, into=None):
    box = into or box_of(scope)
    box.press_sequentially(text)
    box.press("Enter")


def names(server, wo):
    by_id = {x["id"]: x["name"] for x in get(server, "/api/exercises")}
    return [by_id.get(b.get("exercise"), b["kind"]) for b in wo["blocks"]]


def day_page(browser, server, wo, width=1920, **kw):
    day = free_days(server, "2026-11-05", "2027-06-01")[0]
    sid = add_session(server, day, wo, **kw)["id"]
    p = open_page(browser, server, f"#/calendar?date={day}", f'.fc-event[data-entry="{sid}"]', width)
    return p, open_day(p, sid), sid


def sessions(server):
    return [e for e in get(server, "/api/calendar") if e["sport"] == "strength"]


# ----------------------------------------------------------------------------- 1: a line typed and not entered
@pytest.mark.parametrize("width", WIDTHS)
def test_save_takes_the_line_still_in_the_box(browser, server, width):
    enable(server)
    p, builder = builder_on(browser, server, width=width)
    try:
        enter(builder, "Step-up 3x8")
        wait_for(lambda: rows(builder).count() == 1, "the first line")
        box_of(builder).press_sequentially("Goblet squat 4x6")
        assert names(server, save(p, server, "Typed")) == ["Step-up", "Goblet squat"]
        wait_for(lambda: not p.page.locator(UNSAVED).is_visible(), "saved")
        assert box_of(builder).input_value() == ""
        # typed text alone is something to save, and asked about before another workout opens
        assert p.page.locator(SAVE).is_disabled()
        box_of(builder).press_sequentially("Push-up 5x7")
        assert p.page.locator(SAVE).is_enabled() and p.page.locator(UNSAVED).is_visible()
        p.page.locator('[data-role="template-entry"]').click()
        ask = p.page.locator("dialog")
        ask.wait_for()
        ask.locator("button", has_text="Discard").click()
        wait_for(lambda: "Typed" not in builder.locator("h1").inner_text(), "the template")
        assert len(workouts(server)["Typed"]["blocks"]) == 2
        clean(p)
    finally:
        p.close()


def test_save_takes_the_line_in_a_rounds_box_and_a_redraw_keeps_it(browser, server):
    enable(server)
    p, builder = builder_on(browser, server)
    try:
        builder.locator('[data-action="add-round"]').click()
        inside = builder.locator('[data-action="add-exercise-in"]')
        inside.press_sequentially("Step-up 10")
        builder.locator('[data-action="add-warmup"]').click()                    # draws the list again
        assert inside.input_value() == "Step-up 10"
        made = save(p, server, "Typed")
        group = next(b for b in made["blocks"] if b["kind"] == "repeat")
        assert [(b["kind"], b.get("length")) for b in group["blocks"]] == [("exercise", 10), ("step", None)]
        clean(p)
    finally:
        p.close()


@pytest.mark.parametrize("button", ["save", "add-session"])
def test_the_day_editor_saves_the_line_still_in_the_box(browser, server, button):
    enable(server)
    p, editor, sid = day_page(browser, server, add_strength(server))
    try:
        box_of(editor).press_sequentially("Side hops 2x20")
        p.page.locator(f"dialog button[data-action='{button}']").click()
        entry = wait_for(lambda: (lambda e: e if e["added"] else None)(session(server, sid)), "the added line saved")
        assert entry["added"][0]["block"]["exercise"] == exercises(server)["Side hops"]["id"] and entry["added"][0]["block"]["sets"] == 2
        clean(p)
    finally:
        p.close()


# ----------------------------------------------------------------------------- 2: Paste lines
@pytest.mark.parametrize("width", WIDTHS)
def test_the_paste_panel_stays_while_it_holds_text(browser, server, width):
    enable(server)
    p, builder = builder_on(browser, server, width=width)
    try:
        button = builder.locator('[data-action="paste-lines"]')
        button.click()
        panel = builder.locator('[data-role="paste"]')
        area = panel.locator("textarea")
        text = "Push-up 5x7\nSquat 100 3x8\nRow 3x9"
        area.fill(text)
        wait_for(lambda: panel.locator(".sx-pasted li").count() == 3, "read")
        assert panel.locator(".sx-pasted li.unread").count() == 1 and panel.locator('[data-action="paste-add"]').inner_text() == "Add 2 lines"
        for leave in (button.click, lambda: area.press("Escape"), p.page.locator(SAVE).click):
            leave()
            wait_for(lambda: "aren't in the workout yet" in panel.inner_text(), "the message at the panel")
            assert area.input_value() == text and focused(p, "tagName") == "TEXTAREA"
        assert "Typed" not in workouts(server) and not toasts(p)
        shot(p, f"paste-left-{width}")
        # what is read is added, what isn't stays
        panel.locator('[data-action="paste-add"]').click()
        wait_for(lambda: rows(builder).count() == 2, "the two lines")
        assert area.input_value() == "Squat 100 3x8" and panel.count() == 1
        p.page.locator(SAVE).click()
        wait_for(lambda: "aren't in the workout yet" in panel.inner_text(), "stopped again")
        assert "Typed" not in workouts(server)
        panel.locator('[data-action="paste-cancel"]').click()
        assert panel.count() == 0
        assert len(save(p, server, "Typed")["blocks"]) == 2
        clean(p)
    finally:
        p.close()


def test_a_failed_read_of_pasted_lines_says_so(browser, server):
    enable(server)
    p, builder = builder_on(browser, server)
    try:
        answer(p, "exercises/paste", 500, {"error": "no"})
        builder.locator('[data-action="paste-lines"]').click()
        panel = builder.locator('[data-role="paste"]')
        panel.locator("textarea").fill("Push-up 5x7")
        wait_for(lambda: "couldn't be read" in panel.inner_text(), "the message")
        unhook(p)
        panel.locator('[data-action="paste-retry"]').click()
        wait_for(lambda: panel.locator(".sx-pasted li").count() == 1, "read again")
        assert "couldn't be read" not in panel.inner_text()
        # an empty panel closes with its button
        panel.locator("textarea").fill("")
        builder.locator('[data-action="paste-lines"]').click()
        assert panel.count() == 0
    finally:
        p.close()


def test_the_suggested_mark_goes_when_no_match_is_chosen(browser, server):
    enable(server)
    p, builder = builder_on(browser, server)
    try:
        builder.locator('[data-action="paste-lines"]').click()
        panel = builder.locator('[data-role="paste"]')
        panel.locator("textarea").fill("Step-up 5x7")
        item = panel.locator(".sx-pasted li")
        item.locator("select").wait_for()
        assert item.locator(".sx-guess").is_visible()
        item.locator("select").select_option(label="no Garmin exercise")
        assert not item.locator(".sx-guess").is_visible()
        panel.locator('[data-action="paste-add"]').click()
        wait_for(lambda: rows(builder).count() == 1, "the line")
        assert "no Garmin exercise" in texts(builder)[0]
        clean(p)
    finally:
        p.close()


# ----------------------------------------------------------------------------- 3: values that can't be read
@pytest.mark.parametrize("label, bad, good, says", [
    ("Sets", "150", "5", "from 1 to 99"), ("Amount", "0", "12", "from 0.1 to 10,000"), ("Rest", "abc", "0:30", "m:ss")])
def test_a_line_value_that_cant_be_read_stops_the_save(browser, server, label, bad, good, says):
    enable(server)
    wo = add_strength(server)
    before = get(server, "/api/workouts")
    p = open_page(browser, server, f"#/workouts/{wo['id']}", ".wo-builder .block .sx-line", 1920)
    try:
        builder = p.page.locator(".wo-builder")
        rows(builder).nth(0).locator(".row-toggle").click()
        editor = builder.locator('[data-role="line-editor"]')
        field = editor.locator(f'[aria-label="{label}"]')
        field.fill(bad)
        editor.locator('[aria-label="Load"]').fill("5 kg")
        assert field.get_attribute("aria-invalid") == "true"
        assert says in field.locator("xpath=ancestor::*[@data-issues][1]").locator(".field-issue").inner_text()
        wait_for(lambda: p.page.evaluate("() => performance.now() > 0"), "running")
        p.page.wait_for_timeout(500)                          # (a preview's answer clears the server's marks, not this one)
        assert field.get_attribute("aria-invalid") == "true"
        field.press("Enter")                                  # it stays open
        assert editor.count() == 1
        # closed by its row, then saved: the line opens again at the field
        rows(builder).nth(0).locator(".row-toggle").click()
        assert editor.count() == 0
        p.page.locator(SAVE).click()
        wait_for(lambda: editor.count() == 1 and focused(p, "aria-label") == label, "the field again")
        assert field.input_value() == bad and field.get_attribute("aria-invalid") == "true"
        assert get(server, "/api/workouts") == before and not toasts(p)
        shot(p, f"unreadable-{label.lower()}")
        field.fill(good)
        assert field.get_attribute("aria-invalid") is None
        p.page.locator(SAVE).click()
        stored = wait_for(lambda: (lambda b: b if b.get("load") else None)(workouts(server)["Strength A"]["blocks"][0]), "saved")
        assert {"Sets": stored["sets"] == 5, "Amount": stored["length"] == 12, "Rest": stored["rest"] == "0:30"}[label]
        clean(p)
    finally:
        p.close()


@pytest.mark.parametrize("path, bad", [("duration", "xx"), ("rest", "1 min"), ("rest", "none")])
def test_a_workout_value_that_cant_be_read_stops_the_save(browser, server, path, bad):
    enable(server)
    wo = add_strength(server)
    p = open_page(browser, server, f"#/workouts/{wo['id']}", ".wo-builder .block .sx-line", 1920)
    try:
        builder = p.page.locator(".wo-builder")
        field = builder.locator(f'[data-field="{path}"]').first
        field.locator("input").fill(bad)
        assert p.page.locator(UNSAVED).is_visible()
        builder.locator('[data-field="description"] input').fill("x")
        p.page.locator(SAVE).click()
        wait_for(lambda: p.page.evaluate("document.activeElement.closest('[data-field]')?.dataset.field") == path, "the field")
        assert field.locator("input").get_attribute("aria-invalid") == "true" and field.locator(".field-issue").count() == 1
        assert not workouts(server)["Strength A"]["description"] and not toasts(p)
        field.locator("input").fill("")
        p.page.locator(SAVE).click()
        wait_for(lambda: workouts(server)["Strength A"]["description"] == "x", "saved")
        clean(p)
    finally:
        p.close()


def test_the_settings_rest_says_what_it_takes(browser, server):
    enable(server)
    p = open_page(browser, server, "#/settings", "#settings-form", 1920)
    try:
        field = p.page.locator('[data-field="rest_between_sets"]')
        if not field.is_visible():
            p.page.locator(".tabs >> text=Strength").first.click()
        for bad in ("abc", "none"):
            field.locator("input").fill(bad)
            field.locator("input").press("Tab")
            assert field.locator("input").get_attribute("aria-invalid") == "true"
            assert "m:ss" in field.locator(".field-issue").inner_text()
        assert get(server, "/api/workspace")["workspace"]["settings"].get("rest_between_sets") is None
        clean(p)
    finally:
        p.close()


# ----------------------------------------------------------------------------- 4: a refused save
def test_a_name_taken_meanwhile_is_that_exercise(browser, server):
    enable(server)
    p, builder = builder_on(browser, server)
    try:
        enter(builder, "Sled drag 3x20 m")
        wait_for(lambda: rows(builder).count() == 1, "the line")
        ok(server.call("POST", "/api/exercises", {"name": "sled Drag", "sport": "strength", "cue": "slow"}))
        # the page reads the workspace again (as after "changed elsewhere")
        p.page.evaluate("async () => { const s = await import('/state.js'); await s.loadWorkspace(); }")
        made = save(p, server, "Typed")
        mine = exercises(server)
        assert len(mine) == 1 and made["blocks"][0]["exercise"] == mine["sled Drag"]["id"]
        clean(p)
    finally:
        p.close()


def test_a_name_taken_meanwhile_in_a_plan_day(browser, server):
    enable(server)
    wo = add_strength(server)
    plan = ok(server.call("POST", "/api/plans", {"id": "", "name": "Block", "sport": "strength", "weeks": 2, "anchor": "start",
                                                  "days": [{"week": 1, "weekday": "Tue", "workout": wo["id"]}]}))
    p = open_page(browser, server, f"#/plans/{plan['id']}", ".planGrid [role='gridcell']", 1920)
    try:
        p.page.locator('.planGrid [role="gridcell"][data-week="1"][data-weekday="Tue"]').dblclick()
        editor = p.page.locator("dialog .day-editor")
        editor.locator(".sx-line").first.wait_for()
        enter(editor, "Sled drag 3x20 m")
        wait_for(lambda: day_rows(editor).count() == 4, "the line")
        ok(server.call("POST", "/api/exercises", {"name": "Sled drag", "sport": "strength"}))
        p.page.evaluate("async () => { const s = await import('/state.js'); await s.loadWorkspace(); }")
        p.page.locator("dialog " + SAVE).click()
        p.page.wait_for_selector("dialog", state="detached")
        assert named(server, "Sled drag") == 1
        clean(p)
    finally:
        p.close()


def test_a_refused_save_says_why_and_keeps_the_draft(browser, server):
    enable(server)
    p, builder = builder_on(browser, server)
    try:
        enter(builder, "Sled drag 3x20 m")
        wait_for(lambda: rows(builder).count() == 1, "the line")
        answer(p, "POST .*/api/workouts$", 409, {"error": "that can't be saved now", "issues": [], "detail": {}})
        p.page.locator(SAVE).click()
        wait_for(lambda: any("that can't be saved now" in x for x in toasts(p)), "the reason")
        assert rows(builder).count() == 1 and p.page.locator(UNSAVED).is_visible() and p.page.locator(SAVE).is_enabled()
        unhook(p)
        save(p, server, "Typed")
        assert p.errors == [] or all("409" in e for e in p.errors), p.errors          # (the browser's own line about the answer)
    finally:
        p.close()


# ----------------------------------------------------------------------------- 5: saves and lines that overlap
def test_enter_then_save_at_once_keeps_the_line_and_the_order(browser, server):
    enable(server)
    p, builder = builder_on(browser, server)
    try:
        delay_first(p, "exercises/paste", 1200)               # the first line is read last
        for text in ("Step-up 3x8", "Goblet squat 4x6", "Push-up 5x7"):
            enter(builder, text)
        assert p.page.locator(UNSAVED).is_visible()
        p.page.locator(SAVE).click()
        made = wait_for(lambda: workouts(server).get("Typed"), "saved")
        assert names(server, made) == ["Step-up", "Goblet squat", "Push-up"]
        clean(p)
    finally:
        p.close()


def test_what_is_added_while_a_save_runs_stays_unsaved(browser, server):
    enable(server)
    p, builder = builder_on(browser, server)
    try:
        enter(builder, "Step-up 3x8")
        wait_for(lambda: rows(builder).count() == 1, "the line")
        delay(p, "POST .*/api/workouts$", 1500)               # a new workout: it gets its id while the draft goes on
        p.page.locator(SAVE).click()
        p.page.wait_for_timeout(400)
        enter(builder, "Goblet squat 4x6")
        wait_for(lambda: rows(builder).count() == 2, "the second line")
        first = wait_for(lambda: workouts(server).get("Typed"), "saved")
        assert names(server, first) == ["Step-up"]
        wait_for(lambda: any("isn't saved yet" in x for x in toasts(p)), "the message")
        wait_for(lambda: first["id"] in p.page.url, "the workout's own address")
        p.page.wait_for_timeout(500)
        assert rows(builder).count() == 2 and p.page.locator(UNSAVED).is_visible() and p.page.locator("dialog").count() == 0
        assert " new " not in texts(builder)[0] and " new " in texts(builder)[1]       # the first is one of My exercises now
        unhook(p)
        p.page.locator(SAVE).click()
        wait_for(lambda: len(workouts(server)["Typed"]["blocks"]) == 2, "the second save")
        assert len([w for w in get(server, "/api/workouts") if w["sport"] == "strength"]) == 1 and len(exercises(server)) == 2
        wait_for(lambda: not p.page.locator(UNSAVED).is_visible(), "clean")
        clean(p)
    finally:
        p.close()


def test_what_is_changed_while_a_day_is_saved_keeps_the_editor_open(browser, server):
    enable(server)
    p, editor, sid = day_page(browser, server, add_strength(server))
    try:
        enter(editor, "Side hops 2x20")
        wait_for(lambda: day_rows(editor).count() == 4, "the line")
        delay(p, "PUT .*/api/calendar/", 1500)
        p.page.locator("dialog " + SAVE).click()
        p.page.wait_for_timeout(300)
        enter(editor, "Sled drag 2x20 m")
        wait_for(lambda: any("not what you changed since" in x for x in toasts(p)), "the message")
        assert len(session(server, sid)["added"]) == 1 and day_rows(editor).count() == 5
        # the first line has its real exercise now: renamed in another window, it is still that one, not a new one
        x = exercises(server)["Side hops"]
        ok(server.call("PUT", f"/api/exercises/{x['id']}", {**{k: x[k] for k in ("id", "name", "sport") if k in x}, "name": "Skater hops"}))
        p.page.evaluate("async () => { const s = await import('/state.js'); await s.loadWorkspace(); }")
        unhook(p)
        p.page.locator("dialog " + SAVE).click()
        p.page.wait_for_selector("dialog", state="detached")
        assert [x["block"]["exercise"] for x in session(server, sid)["added"]] == [exercises(server)[n]["id"] for n in ("Skater hops", "Sled drag")]
        assert named(server, "Side hops") == 0 and len(sessions(server)) == 1
        clean(p)
    finally:
        p.close()


@pytest.mark.parametrize("sport", ["run", "strength"])
def test_a_double_click_on_save_makes_one_workout(browser, server, sport):
    if sport == "strength":
        enable(server)
        p, builder = builder_on(browser, server, "Twice")
        enter(builder, "Step-up 3x8")
        wait_for(lambda: rows(builder).count() == 1, "the line")
    else:
        p = open_page(browser, server, "#/workouts", ".library-list .lib-item", 1920)
        p.page.locator('button[data-action="new"]').click()
        p.page.locator('.wo-builder [data-field="name"] input').fill("Twice")
    try:
        delay(p, "check|workouts", 300)
        p.page.locator(SAVE).dblclick()
        wait_for(lambda: "Twice" in [w["name"] for w in get(server, "/api/workouts")], "saved")
        p.page.wait_for_timeout(1500)
        assert [w["name"] for w in get(server, "/api/workouts")].count("Twice") == 1 and len(toasts(p)) == 1
        clean(p)
    finally:
        p.close()


def test_a_double_click_on_save_makes_one_session(browser, server):
    day = free_days(server, "2026-11-05", "2027-06-01")[0]
    before = len(get(server, "/api/calendar"))
    p = open_page(browser, server, f"#/calendar?date={day}", ".fc-event", 1920)
    try:
        p.page.evaluate("async (date) => { const m = await import('/views/day-editor.js'); m.openDayEditor({ date }); }", day)
        p.page.wait_for_selector("dialog .day-block-list .block")
        delay(p, "POST .*/api/calendar$", 400)
        p.page.locator("dialog " + SAVE).dblclick()
        p.page.wait_for_selector("dialog", state="detached")
        p.page.wait_for_timeout(800)
        assert len(get(server, "/api/calendar")) == before + 1
        clean(p)
    finally:
        p.close()


# ----------------------------------------------------------------------------- 6: another name typed in an open line
@pytest.mark.parametrize("where", ["builder", "day"])
def test_another_name_typed_in_a_line_is_taken_on_tab(browser, server, where):
    enable(server)
    wo = add_strength(server)
    if where == "builder":
        p = open_page(browser, server, f"#/workouts/{wo['id']}", ".wo-builder .block .sx-line", 1920)
        scope, line_ = p.page.locator(".wo-builder"), lambda: rows(p.page.locator(".wo-builder")).nth(0)
    else:
        p, scope, sid = day_page(browser, server, wo)
        enter(scope, "Side hops 2x20")
        wait_for(lambda: day_rows(scope).count() == 4, "the day's own line")
        line_ = lambda: day_rows(scope).nth(3)                # noqa: E731
    try:
        line_().locator(".row-toggle").click()
        name = scope.locator('[data-role="line-editor"] [aria-label="Exercise"]')
        # Esc and an empty box go back to the one it has
        was = name.input_value()
        name.fill("")
        name.press("Tab")
        assert name.input_value() == was
        name.fill("Goblet squat 5x4")
        name.press("Tab")
        assert focused(p, "aria-label") == "Sets"
        wait_for(lambda: "Goblet squat" in line_().locator(".summary").inner_text() and "5 × 4" in line_().locator(".summary").inner_text(), "the new name")
        assert name.input_value() == "Goblet squat" and focused(p, "aria-label") == "Sets"
        assert scope.locator('[data-role="line-editor"] [aria-label="Sets"]').input_value() == "5"
        # what can't be read stays, marked, and stops the save
        name.fill("Squat 100 3x8")
        name.press("Tab")
        wait_for(lambda: name.get_attribute("aria-invalid") == "true", "marked")
        (p.page.locator("dialog " + SAVE) if where == "day" else p.page.locator(SAVE)).click()
        wait_for(lambda: focused(p, "aria-label") == "Exercise", "stopped at it")
        assert name.input_value() == "Squat 100 3x8" and "Goblet squat" not in exercises(server)
        name.press("Escape")
        assert scope.locator('[data-role="line-editor"]').count() == 0
        # typed, then Save at once
        line_().locator(".row-toggle").click()
        name.fill("Hip airplane")
        (p.page.locator("dialog " + SAVE) if where == "day" else p.page.locator(SAVE)).click()
        wait_for(lambda: "Hip airplane" in exercises(server), "saved with the last name")
        assert "Goblet squat" not in exercises(server)
        clean(p)
    finally:
        p.close()


# ----------------------------------------------------------------------------- 7: the suggestion list
@pytest.mark.parametrize("width", WIDTHS)
@pytest.mark.parametrize("where", ["builder", "round", "day"])
def test_the_suggestions_cover_no_button(browser, server, width, where):
    enable(server)
    wo = add_strength(server)
    if where == "day":
        p, scope, _ = day_page(browser, server, wo, width)
    else:
        p, scope = builder_on(browser, server, width=width)
    try:
        box = box_of(scope)
        if where == "round":
            scope.locator('[data-action="add-round"]').click()
            box = scope.locator('[data-action="add-exercise-in"]')
        box.press_sequentially("s")
        options = scope.locator(".sx-list:not([hidden])")
        options.wait_for()
        p.page.wait_for_timeout(500)
        shot(p, f"list-{where}-{width}", full=False)
        hit = """(el) => { el.scrollIntoView({ block: 'nearest' }); const r = el.getBoundingClientRect();
          const at = document.elementFromPoint(r.left + r.width / 2, r.top + r.height / 2); return el.contains(at); }"""
        buttons = scope.locator('.sx-add button').all() + [p.page.locator(("dialog " if where == "day" else "") + SAVE)]
        assert len(buttons) >= 6
        for b in buttons:
            assert b.evaluate(hit), b.get_attribute("data-action")
        assert options.count() == 1 and options.locator("[role=option]").first.is_visible()
        # once amounts are typed it is gone; the down arrow brings it back
        box.press_sequentially("tep 3")
        assert options.count() == 0
        box.press("ArrowDown")
        assert options.count() == 1
        box.press("x")
        assert options.count() == 0
        clean(p)
    finally:
        p.close()


# ----------------------------------------------------------------------------- 8, 9: what the box takes
def test_the_box_keeps_what_it_cant_read(browser, server):
    enable(server)
    p, builder = builder_on(browser, server)
    try:
        box = box_of(builder)
        enter(builder, "Squat 100 3x8")
        wait_for(lambda: box.input_value() == "Squat 100 3x8" and box.get_attribute("aria-invalid") == "true", "back in the box, marked")
        assert rows(builder).count() == 0 and "Not read" in builder.locator(".sx-addbox .field-issue").inner_text()
        p.page.locator(SAVE).click()
        wait_for(lambda: focused(p) == "add-exercise", "the save stops there")
        assert "Typed" not in workouts(server) and not toasts(p)
        shot(p, "box-unread")
        box.fill("90/90 hip switch 2x8")
        assert box.get_attribute("aria-invalid") is None
        box.press("Enter")
        wait_for(lambda: rows(builder).count() == 1, "read")
        assert texts(builder)[0].startswith("90/90 hip switch new 2 × 8"), texts(builder)
        # one that comes back while the next is being typed waits under the box
        delay(p, "exercises/paste", 700)
        enter(builder, "Squat 100 3x8")
        box.press_sequentially("Row 3x9")
        edit = builder.locator('[data-action="edit-kept"]')
        edit.wait_for()
        assert box.input_value() == "Row 3x9" and "Squat 100 3x8" in edit.inner_text()
        unhook(p)
        edit.click()
        assert box.input_value() == "Squat 100 3x8" and "Row 3x9" in edit.inner_text()
        box.fill("Squat 3x8")
        made = save(p, server, "Typed")                       # both are read
        assert sorted(names(server, made)) == ["90/90 hip switch", "Row", "Squat"]
        clean(p)
    finally:
        p.close()


def test_a_line_that_couldnt_be_sent_comes_back(browser, server):
    enable(server)
    p, builder = builder_on(browser, server)
    try:
        answer(p, "exercises/paste", 500, {"error": "no"})
        enter(builder, "Step-up 3x8")
        wait_for(lambda: box_of(builder).input_value() == "Step-up 3x8" and toasts(p), "the text again")
        p.page.locator(SAVE).click()
        p.page.wait_for_timeout(600)
        assert "Typed" not in workouts(server) and box_of(builder).input_value() == "Step-up 3x8"
        unhook(p)
        assert names(server, save(p, server, "Typed")) == ["Step-up"]
    finally:
        p.close()


def test_enter_takes_one_of_my_exercises_only_by_its_whole_name(browser, server):
    enable(server)
    add_strength(server)
    p, builder = builder_on(browser, server)
    try:
        for n, (text, starts) in enumerate((("bri", "Bri new"), ("dead BUG", "Dead bug"), ("Step", "Step new")), 1):
            enter(builder, text)
            wait_for(lambda: rows(builder).count() == n, f"line {n}")
            assert texts(builder)[-1].startswith(starts), texts(builder)
            wait_for(lambda: focused(p, "aria-label") == "Sets", "its sets")
            p.page.keyboard.press("Enter")
        clean(p)
    finally:
        p.close()


def test_the_list_shows_what_was_found_for_the_last_text(browser, server):
    enable(server)
    p, builder = builder_on(browser, server)
    try:
        box = box_of(builder)
        delay_first(p, "exercise-catalogue/search", 1500)
        box.press_sequentially("squat")
        p.page.wait_for_timeout(350)                          # asked, held
        box.fill("")
        box.press_sequentially("raise")
        p.page.wait_for_timeout(500)
        found = builder.locator(".sx-list .sx-garmin").all_inner_texts()
        assert any("Hip Raise" in x for x in found), found
        p.page.wait_for_timeout(1500)                         # the older answer comes last
        assert builder.locator(".sx-list .sx-garmin").all_inner_texts() == found
        assert not any("quat" in x for x in found)
        clean(p)
    finally:
        p.close()


# ----------------------------------------------------------------------------- 10: a day's value that is the library's again
def test_a_days_value_like_the_librarys_is_no_change(browser, server):
    enable(server)
    wo = add_round_workout(server)
    stored = ok(server.call("PUT", f"/api/workouts/{wo['id']}", {**wo, "blocks": wo["blocks"] + [
        {"id": "b7", "kind": "step", "type": "Cool-down", "ends": "Time", "time": "5:00", "note": "easy"}]}))
    p, editor, sid = day_page(browser, server, stored)
    try:
        group = editor.locator('[data-block="b4"]')
        rounds = group.locator('[aria-label="Rounds"]')
        rounds.fill("5")
        wait_for(lambda: "changed" in group.get_attribute("class"), "changed")
        rounds.fill("3")
        wait_for(lambda: "changed" not in group.get_attribute("class"), "the library's again")
        for bid, values in (("b1", (("Sets", "9", "3"), ("Amount", "9", "10"))), ("b7", (("Time", "9:00", "5:00"), ("Note", "hard", "easy")))):
            row = editor.locator(f'[data-block="{bid}"]')
            row.locator(".row-toggle").click()
            for label, other, own in values:
                field = row.locator(f'[aria-label="{label}"]')
                field.fill(other)
                assert "changed" in row.get_attribute("class"), label
                field.fill(own)
                assert "changed" not in row.get_attribute("class"), label
        editor.locator('[data-field="note"] textarea').fill("n")
        p.page.locator("dialog " + SAVE).click()
        wait_for(lambda: session(server, sid)["note"] == "n", "saved")
        assert not session(server, sid)["overrides"]
        clean(p)
    finally:
        p.close()


# ----------------------------------------------------------------------------- 11, 12
def test_an_exercise_is_renamed_and_named_back(browser, server):
    enable(server)
    add_strength(server)
    p = open_page(browser, server, "#/profile", '[data-sport-panel="strength"], .tabs', 1920)
    try:
        p.page.locator(".tabs >> text=Strength").first.click()
        row = p.page.locator(f'[data-role="my-exercises"] tr[data-exercise="{exercises(server)["Bridge"]["id"]}"]')
        name, cue = row.locator("input[type=text]").nth(0), row.locator("input[type=text]").nth(1)
        for text in ("Glute bridge", "Bridge"):
            name.fill(text)
            name.press("Tab")                                 # on to the next field of the row: the list isn't drawn again
            cue.focus()
            wait_for(lambda: text in exercises(server), text)
        for text in ("slow", ""):
            cue.fill(text)
            name.focus()
            wait_for(lambda: (exercises(server)["Bridge"].get("cue") or "") == text, f"cue {text!r}")
        clean(p)
    finally:
        p.close()


def test_a_cue_saved_right_after_a_rename_keeps_the_new_name(browser, server):
    enable(server)
    add_strength(server)
    p = open_page(browser, server, "#/profile", '[data-sport-panel="strength"], .tabs', 1920)
    try:
        p.page.locator(".tabs >> text=Strength").first.click()
        bridge = exercises(server)["Bridge"]["id"]
        row = p.page.locator(f'[data-role="my-exercises"] tr[data-exercise="{bridge}"]')
        name, cue = row.locator("input[type=text]").nth(0), row.locator("input[type=text]").nth(1)
        held = []
        p.page.route("**/api/workspace*", lambda route: held.append(route))      # the page doesn't get the renamed one yet
        name.fill("Glute bridge")
        name.press("Tab")
        wait_for(lambda: "Glute bridge" in exercises(server), "the rename")
        cue.fill("slow")
        cue.press("Tab")
        wait_for(lambda: any(x.get("cue") == "slow" for x in exercises(server).values()), "the cue")
        assert exercises(server)["Glute bridge"]["cue"] == "slow" and "Bridge" not in exercises(server)
        while held:
            held.pop().continue_()
        p.page.unroute("**/api/workspace*")
        clean(p)
    finally:
        p.close()


def test_a_line_dragged_into_a_round_and_out_keeps_its_sets_and_rest(browser, server):
    enable(server)
    wo = add_round_workout(server)
    p = open_page(browser, server, f"#/workouts/{wo['id']}", ".wo-builder .block .sx-line", 1920, height=1400)
    try:
        builder = p.page.locator(".wo-builder")
        top = ".wo-block-list"
        wait_for(lambda: builder.locator('[data-role="estimate"]').inner_text(), "the estimate (it moves the lines down)")
        drag(p, builder, "b2", "b5")
        wait_order(builder, top, "b1 b3 b4[b2 b5 b6]")
        assert "2 ×" not in builder.locator('[data-block="b2"] .summary').inner_text()
        drag(p, builder, "b2", "b1")
        wait_order(builder, top, "b2 b1 b3 b4[b5 b6]")
        line_ = builder.locator('[data-block="b2"] .summary').inner_text()
        assert "2 × 15" in line_ and "rest 1:00" in line_, line_
        p.page.locator(SAVE).click()
        stored = wait_for(lambda: (lambda b: b if b["id"] == "b2" else None)(workouts(server)["Strength C"]["blocks"][0]), "saved")
        assert (stored["sets"], stored["rest"]) == (2, "1:00")
        assert order(builder, top).startswith("b2")
        clean(p)
    finally:
        p.close()


# ----------------------------------------------------------------------------- 14: the mark can be read
CONTRAST = """(el) => { const rgb = (c) => { const x = document.createElement('canvas').getContext('2d'); x.fillStyle = c; x.fillRect(0, 0, 1, 1); return [...x.getImageData(0, 0, 1, 1).data].slice(0, 3); };
  const lum = (c) => { const [r, g, b] = rgb(c).map((v) => { v /= 255; return v <= .03928 ? v / 12.92 : ((v + .055) / 1.055) ** 2.4; }); return .2126 * r + .7152 * g + .0722 * b; };
  const s = getComputedStyle(el); const [a, b] = [lum(s.color), lum(s.backgroundColor)].sort((x, y) => y - x); return (a + .05) / (b + .05); }"""


@pytest.mark.parametrize("scheme", ["light", "dark"])
def test_the_no_garmin_exercise_mark_can_be_read(browser, server, scheme):
    enable(server)
    wo = add_strength(server)
    p = open_page(browser, server, f"#/workouts/{wo['id']}", ".wo-builder .block .sx-line", 1920, scheme=scheme)
    try:
        builder = p.page.locator(".wo-builder")
        rows(builder).nth(2).locator(".row-toggle").click()
        wait_for(lambda: p.page.locator(".preview-body .tag").count() > 0, "the preview")
        marks = p.page.locator(".tag", has_text="no Garmin exercise")
        assert marks.count() >= 3                             # the row, its open line, the preview
        for m in marks.all():
            assert m.evaluate(CONTRAST) >= 4.5, m.evaluate("(el) => el.outerHTML")
        clean(p)
    finally:
        p.close()


# ----------------------------------------------------------------------------- the focus, the preview, French
@pytest.mark.parametrize("where", ["builder", "day"])
def test_the_focus_after_a_line_is_removed(browser, server, where):
    enable(server)
    wo = add_round_workout(server)
    if where == "builder":
        p = open_page(browser, server, f"#/workouts/{wo['id']}", ".wo-builder .block .sx-line", 1920)
        scope, label = p.page.locator(".wo-builder"), "Remove this block"
    else:
        p, scope, _ = day_page(browser, server, wo)
        label = "Remove for this day"
    here = "document.activeElement.closest('[data-block]')?.dataset.block"
    try:
        def remove(bid):
            scope.locator(f'[data-block="{bid}"] > .blockline .actions button').last.click()
        remove("b1")
        wait_for(lambda: p.page.evaluate(here) == "b2" and "row-toggle" in p.page.evaluate("document.activeElement.className"), f"the next line ({label})")
        remove("b5")
        wait_for(lambda: p.page.evaluate(here) == "b6", "the next line in the round")
        remove("b6")
        wait_for(lambda: focused(p) == "add-exercise-in", "the round's box")
        remove("b4")
        wait_for(lambda: focused(p) == "add-exercise", "the box")
        clean(p)
    finally:
        p.close()


def test_the_focus_after_a_save_and_its_undo(browser, server):
    enable(server)
    p, builder = builder_on(browser, server)
    try:
        enter(builder, "Step-up 3x8")
        wait_for(lambda: rows(builder).count() == 1, "the line")
        save(p, server, "Typed")
        wait_for(lambda: focused(p, "tagName") == "H1", "the title")
        p.page.keyboard.press("Control+z")                    # not in a text field: the save is undone
        wait_for(lambda: "Typed" not in workouts(server), "undone")
        clean(p)
    finally:
        p.close()


def test_the_preview_shows_a_round_once(browser, server):
    enable(server)
    wo = add_round_workout(server)
    wo["blocks"][3]["blocks"].insert(1, {"id": "b7", "kind": "exercise", "exercise": wo["blocks"][1]["exercise"], "length": 9, "unit": "reps"})
    ok(server.call("PUT", f"/api/workouts/{wo['id']}", wo))
    p = open_page(browser, server, f"#/workouts/{wo['id']}", ".wo-builder .block .sx-line", 1920)
    try:
        body = p.page.locator(".preview-body")
        wait_for(lambda: "3 rounds" in body.inner_text(), "the round")
        item = body.locator(".sx-steps > li", has_text="3 rounds")
        text = " ".join(item.inner_text().split())
        assert text.count("3 rounds") == 1 and text.count("Step-up") == 1 and "5 reps" in text, text
        assert "no Garmin exercise" in body.inner_text() and "Garmin has none" not in body.inner_text()
        shot(p, "preview-round", full=False)
        clean(p)
    finally:
        p.close()


def test_todays_session_reads_as_lines_in_this_week_too(browser, server):
    enable(server)
    add_session(server, "2026-11-04", add_strength(server))
    p = open_page(browser, server, "#/calendar", ".tw-day[data-today='1']", 1920)
    try:
        lines = p.page.locator(".tw-day[data-today='1'] [data-role='lines']")
        lines.wait_for()
        assert "Step-up" in lines.inner_text() and " · " in lines.inner_text() and "\n" in lines.get_attribute("title")
        clean(p)
    finally:
        p.close()


def test_the_sport_picked_while_a_new_workout_loads_is_the_one_that_opens(browser, server):
    """Seen on GitHub's slower machines: the library showed Strength, and the form that came after it was a run."""
    enable(server)
    p = open_page(browser, server, "#/workouts", ".wo-builder", 1920)
    try:
        held, slow = [], [True]
        p.page.route("**/api/workout-template*", lambda r: held.append(r) if slow else r.continue_())
        pick = lambda sport: p.page.locator(".sport-switch .seg label", has_text=sport).first.click()
        pick("Run")
        p.go("#/workouts/new")
        wait_for(lambda: held, "the template asked for")
        pick("Strength")
        slow.clear()
        for r in held:
            r.continue_()
        expect(p.page.locator('.wo-builder [data-action="add-exercise"]')).to_be_visible(timeout=10000)
        clean(p)
    finally:
        p.close()


def test_strength_enabled_in_french_and_one_word_for_a_round(browser, server):
    p = open_page(browser, server, "#/profile", 'input[data-sport="strength"]', 1920, locale="fr-CA")
    try:
        p.page.locator('input[data-sport="strength"]').check()
        wait_for(lambda: [x["name"] for x in get(server, "/api/types") if x["sport"] == "strength"] == ["Musculation"], "the type's name")
        p.go("#/workouts/new")
        p.page.reload()
        p.page.wait_for_selector(".wo-builder")
        p.page.locator(".sport-switch .seg label", has_text="Musculation").first.click()
        builder = p.page.locator(".wo-builder")
        builder.locator('[data-action="add-round"]').click()
        assert builder.locator('[data-action="add-round"]').inner_text() == "+ Tours"
        assert texts(builder)[0] == "3 tours" and "ircuit" not in builder.inner_text()
        clean(p)
    finally:
        p.close()


# ----------------------------------------------------------------------------- what the surviving mutants named
def test_no_rest_reads_as_no_rest(browser, server):
    enable(server)
    p, builder = builder_on(browser, server)
    try:
        enter(builder, "Step-up 3x8")
        wait_for(lambda: rows(builder).count() == 1, "the line")
        rows(builder).nth(0).locator(".row-toggle").click()
        rest = builder.locator('[data-role="line-editor"] [aria-label="Rest"]')
        rest.fill("0")
        assert re.search(r"\b(no rest|none)\b", texts(builder)[0]) and "Lap" not in texts(builder)[0], texts(builder)
        rest.press("Enter")
        rows(builder).nth(0).locator(".row-toggle").click()
        assert rest.input_value() == "no rest"
        rest.press("Tab")
        assert rest.get_attribute("aria-invalid") is None
        assert save(p, server, "Typed")["blocks"][0]["rest"] == "none"
        # a rest step lasts a time, or until the lap button: "none" is neither
        builder.locator('[data-action="add-rest"]').click()
        rows(builder).nth(1).locator(".row-toggle").click()
        time = builder.locator('[data-role="step-editor"] [aria-label="Time"]')
        time.fill("none")
        time.press("Tab")
        assert time.get_attribute("aria-invalid") == "true" and "1:00" in texts(builder)[1]
        clean(p)
    finally:
        p.close()


def test_a_days_line_shows_the_librarys_no_rest(browser, server):
    enable(server)
    wo = add_strength(server)
    wo = ok(server.call("PUT", f"/api/workouts/{wo['id']}", {**wo, "blocks": [{**wo["blocks"][0], "rest": "none"}, *wo["blocks"][1:]]}))
    p, editor, _ = day_page(browser, server, wo)
    try:
        day_rows(editor).nth(0).locator(".row-toggle").click()
        assert editor.locator('[data-role="line-editor"] [aria-label="Rest"]').get_attribute("placeholder") == "no rest"
        clean(p)
    finally:
        p.close()


def test_a_warm_up_is_added_once(browser, server):
    enable(server)
    p, builder = builder_on(browser, server)
    try:
        for action in ("add-warmup", "add-cooldown", "add-warmup", "add-cooldown"):
            builder.locator(f'[data-action="{action}"]').click()
        assert rows(builder).count() == 2 and len(toasts(p)) == 2
        clean(p)
    finally:
        p.close()


def test_a_side_typed_for_a_line_is_the_lines(browser, server):
    enable(server)
    add_strength(server)                                      # Step-up is per side, Bridge isn't
    p, builder = builder_on(browser, server)
    try:
        enter(builder, "Bridge 2x8/side")
        wait_for(lambda: rows(builder).count() == 1, "the line")
        builder.locator('[data-action="add-round"]').click()
        enter(builder, "Bridge 9/side", builder.locator('[data-action="add-exercise-in"]'))
        wait_for(lambda: builder.locator(".group-body > .block").count() == 2, "the round's line")
        made = save(p, server, "Typed")
        assert made["blocks"][0]["per_side"] is True and made["blocks"][1]["blocks"][0]["per_side"] is True
        assert not exercises(server)["Bridge"]["per_side"]
        clean(p)
    finally:
        p.close()


def test_esc_closes_the_suggestions_not_the_day(browser, server):
    enable(server)
    p, editor, _ = day_page(browser, server, add_strength(server))
    try:
        box = box_of(editor)
        box.press_sequentially("dea")
        editor.locator(".sx-list:not([hidden])").wait_for()
        box.press("Escape")
        p.page.wait_for_timeout(300)
        assert editor.locator(".sx-list:not([hidden])").count() == 0 and editor.count() == 1 and box.input_value() == "dea"
        clean(p)
    finally:
        p.close()
