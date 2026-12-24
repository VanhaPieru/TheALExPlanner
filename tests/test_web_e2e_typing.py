"""What is typed: a form redrawn after a save keeps the box in use and its text, a value the field refuses stops the save at
its box, what is typed while a save runs is kept, and a decimal comma works in every browser. Made-up numbers."""
import pytest

from test_web_e2e import Page, expect
from test_web_e2e_changed_elsewhere import NOW, day, day_box, ok, open_day, page, save_day, server  # noqa: F401  (the fixtures)

HERE = "((a) => [a.tagName, ((a.closest('[data-field]') || { dataset: {} }).dataset.field) || '', a.value ?? ''])(document.activeElement)"


def slow(p, pattern, ms=700):
    """Answer the writes to `pattern` late."""
    def held(route):
        if route.request.method in ("PUT", "POST"):
            p.page.wait_for_timeout(ms)
        route.fallback()
    p.page.route(pattern, held)


def box(p, field, kind="input"):
    return p.page.locator(f"#view [data-field='{field}'] {kind}").first


# ----------------------------------------------------------------------------- the box in use
@pytest.mark.parametrize("view,first,then", [("profile", ("hr.max", "191"), ("hr.rest", "57", lambda s: ok(s, "GET", "/api/profile")["hr"]["rest"])),
                                             ("settings", ("workspace_name", "Season"), ("garmin_cleanup_grace_days", "12", lambda s: ok(s, "GET", "/api/settings")["garmin_cleanup_grace_days"]))])
def test_a_form_redrawn_after_a_save_keeps_the_box_in_use(server, page, view, first, then):
    p = page()
    p.go(f"#/{view}")
    a, b = box(p, first[0]), box(p, then[0])
    a.wait_for()
    p.page.wait_for_timeout(700)
    a.fill(first[1])
    b.focus()                                               # leaves the first one: it is saved
    b.press("Control+a")
    p.page.keyboard.type(then[1][0])
    p.page.wait_for_timeout(1200)                           # saved, read again, drawn again
    assert p.js(HERE) == ["INPUT", then[0], then[1][0]]
    p.page.keyboard.type(then[1][1:])
    p.page.keyboard.press("Tab")
    p.page.wait_for_timeout(1000)
    assert str(then[2](server)) == then[1]
    assert box(p, first[0]).input_value() == first[1] and box(p, then[0]).input_value() == then[1]
    assert p.errors == [], p.errors


def test_a_click_right_after_typing_is_not_lost(server, page):
    """The redraw that waited for the box to be left doesn't take the button away from under the click."""
    p = page()
    p.go("#/profile")
    box(p, "hr.max").wait_for()
    p.page.wait_for_timeout(700)
    row = p.page.locator("[data-role='add-race']")
    boxes = row.locator("input:visible")
    box(p, "hr.max").fill("192")
    boxes.last.focus()
    p.page.wait_for_timeout(900)                            # the redraw waits
    n = len(ok(server, "GET", "/api/profile")["run"]["race_results"])
    row.locator("select").first.select_option(index=2)
    row.locator("input[placeholder*=':']").first.fill("45:30")
    p.page.locator("[data-action='add-race']").click(delay=80)
    p.page.wait_for_timeout(900)
    got = ok(server, "GET", "/api/profile")["run"]["race_results"]
    assert len(got) == n + 1 and got[-1]["time"] in ("45:30", "0:45:30")
    assert p.errors == [], p.errors


def test_typing_right_after_saving_a_zone(server, page):
    p = page()
    p.go("#/profile?zone=easy")
    name = p.page.locator("#zone-editor [data-field='name'] input")
    name.wait_for()
    p.page.wait_for_timeout(700)
    slow(p, "**/api/zones/easy")
    name.fill("Easier")
    p.page.locator("#zone-editor [data-action='save-zone']").click()
    name.focus()
    name.press("End")
    p.page.keyboard.type(" run")                            # while the save is on its way
    p.page.wait_for_timeout(2500)
    assert p.js(HERE) == ["INPUT", "name", "Easier run"]
    p.page.keyboard.type("s")
    p.page.locator("#zone-editor [data-action='save-zone']").click()
    p.page.wait_for_timeout(2200)
    assert p.page.locator("dialog[open]").count() == 0      # its own save is no change made elsewhere
    zone = next(r["zone"] for r in ok(server, "GET", "/api/zones") if r["zone"]["key"] == "easy")
    assert zone["name"] == "Easier runs" and name.input_value() == "Easier runs"
    assert p.errors == [], p.errors


# ----------------------------------------------------------------------------- a refused value stops the save
def refuse(p, box_, text="9999"):
    box_.fill(text)
    box_.press("Tab")


def test_a_refused_value_stops_the_day_editor_at_its_box(server, page):
    e = server.ids["vo2"]
    p = page()
    open_day(p, e, "2026-11-26")
    before = day(server, e)
    main = p.page.locator("dialog .block.main").first
    if main.locator('[data-field$="params.reps"] input').count() == 0:
        main.locator(".row-toggle").first.click()
    reps = p.page.locator('dialog .block.main [data-field$="params.reps"] input').first
    reps.fill("6")
    refuse(p, reps)
    day_box(p, "note", "textarea, dialog[open] .day-editor [data-field='note'] input").fill("Easy start")
    save_day(p)
    p.page.wait_for_timeout(900)
    assert p.page.locator("dialog[open] .day-editor").count() == 1 and day(server, e) == before
    assert p.js("document.activeElement.closest('[data-field]').dataset.field").endswith("params.reps")
    assert p.page.locator('dialog .block.main .issue-local').first.is_visible()
    reps.fill("7")
    save_day(p)
    p.page.locator("dialog[open]").wait_for(state="detached")
    assert "7" in str(day(server, e)["overrides"]) and p.errors == [], p.errors


@pytest.mark.parametrize("what", ["workout", "template"])
def test_a_refused_value_stops_the_workout_builder_at_its_box(server, page, what):
    p = page()
    p.go("#/workouts/wo_vo2" if what == "workout" else "#/workouts/template")
    name = p.page.locator("#view [data-field='description'] textarea, #view [data-field='description'] input").first
    name.wait_for()
    p.page.wait_for_timeout(700)
    boxes = p.page.locator("#view .wo-builder input[inputmode='decimal']:visible, #view .wo-builder input[inputmode='numeric']:visible")
    path = "/api/workouts/wo_vo2" if what == "workout" else "/api/workout-template"
    before = ok(server, "GET", path)
    name.fill("Changed text")
    box_ = boxes.first
    refuse(p, box_, "-5")
    p.page.locator("#view [data-action='save']").first.click()
    p.page.wait_for_timeout(900)
    assert ok(server, "GET", path) == before
    assert p.js("document.activeElement.value") == "-5" and p.js("document.activeElement.getAttribute('aria-invalid')") == "true"
    assert p.errors == [], p.errors


# ----------------------------------------------------------------------------- typed while the save runs
def test_what_is_typed_while_a_set_is_saved_stays(server, page):
    p = page()
    p.go("#/sets/set_vo2_reps")
    name = box(p, "name")
    name.wait_for()
    p.page.wait_for_timeout(700)
    slow(p, "**/api/sets/set_vo2_reps", 900)
    name.fill("Short reps")
    p.page.locator("#view [data-action='save']").first.click()
    p.page.wait_for_timeout(300)
    d = p.page.locator("dialog[open] footer [data-action='save']")
    if d.count():
        d.click()
    p.page.wait_for_timeout(250)
    name.fill("Short reps, track")
    p.page.wait_for_timeout(2500)
    assert ok(server, "GET", "/api/sets/set_vo2_reps")["name"] == "Short reps"
    assert name.input_value() == "Short reps, track" and p.page.locator("[data-role='unsaved']").first.is_visible()
    p.page.locator("#view [data-action='save']").first.click()
    p.page.wait_for_timeout(400)
    assert p.page.locator("[data-role='changed-ask']").count() == 0
    if d.count():
        d.click()
    p.page.wait_for_timeout(2000)
    assert ok(server, "GET", "/api/sets/set_vo2_reps")["name"] == "Short reps, track"
    assert p.errors == [], p.errors


def test_what_is_typed_while_the_types_are_saved_stays(server, page):
    p = page()
    p.go("#/workouts")
    first = p.page.locator(".type-card input[type='text'], .type-card input:not([type])").first
    first.wait_for()
    p.page.wait_for_timeout(700)
    key = p.page.locator(".type-card").first.get_attribute("data-type")
    slow(p, "**/api/types", 900)
    first.fill("Gentle")
    save = p.page.locator("[data-action='save-types']")
    save.click()
    p.page.wait_for_timeout(250)
    first.fill("Gentle run")
    p.page.wait_for_timeout(2500)
    named = lambda: next(x["name"] for x in ok(server, "GET", "/api/types") if x["key"] == key)       # noqa: E731
    assert named() == "Gentle" and first.input_value() == "Gentle run"
    save.click()
    p.page.wait_for_timeout(2500)
    assert p.page.locator("dialog[open]").count() == 0 and named() == "Gentle run"
    assert p.errors == [], p.errors


# ----------------------------------------------------------------------------- a decimal comma
def paste(p, box_, text):
    """As from another window: the text is copied from a box of the page's own."""
    p.js("(t) => { const a = document.createElement('textarea'); a.id = 'from'; a.value = t; (document.querySelector('dialog[open]') || document.body).appendChild(a); a.select(); }", text)
    p.page.keyboard.press("Control+c")
    p.js("document.getElementById('from').remove()")
    box_.press("Control+a")
    box_.press("Control+v")


def type_in(p, box_, text):
    box_.press("Control+a")
    p.page.keyboard.type(text)


@pytest.mark.parametrize("ui,app", [("en-US", "en-US"), ("en-US", "fr-CA"), ("fr", "fr-CA")])
def test_a_decimal_comma_is_a_decimal(browser, server, ui, app):
    own = browser.browser_type.launch(args=[f"--lang={ui}"])
    p = None
    try:
        p = Page(own, server, now=NOW, width=960, height=900, locale=app)
        p.keep_toasts()
        e = server.ids["ga"]
        open_day(p, e)
        km = day_box(p, "km")
        for way in (type_in, paste):
            way(p, km, "12,5")
            assert km.evaluate("(x) => x.value") == "12.5"
            assert p.js("document.querySelector('dialog .issue-local')") is None
        save_day(p)
        p.page.locator("dialog[open]").wait_for(state="detached")
        assert day(server, e)["km"] == 12.5
        open_day(p, e)
        if app == "fr-CA":                                 # French writes thousands with a space: a comma is always decimal
            for way in (type_in, paste):
                for text, km_now in (("42,195", 42.195), ("1,500", 1.5)):
                    way(p, km, text)
                    km.press("Tab")
                    assert p.page.locator("dialog .issue-local").count() == 0
                    save_day(p)
                    p.page.locator("dialog[open]").wait_for(state="detached")
                    assert day(server, e)["km"] == km_now
                    open_day(p, e)
        else:                                              # two readings: refused, in words, never saved as one of them
            for way in (type_in, paste):
                for text, whole, decimal in (("1,500", "1500", "1.5"), ("42,195", "42195", "42.195")):
                    way(p, km, text)
                    km.press("Tab")
                    said = p.page.locator("dialog .issue-local").first
                    expect(said).to_contain_text(whole)
                    expect(said).to_contain_text(decimal)
                    save_day(p)
                    p.page.wait_for_timeout(500)
                    assert day(server, e)["km"] == 12.5 and p.page.locator("dialog[open] .day-editor").count() == 1
        type_in(p, km, "1,000,000")
        km.press("Tab")
        assert p.page.locator("dialog .issue-local").count() == 1
        paste(p, km, "1,000.5")
        assert km.evaluate("(x) => x.value") != "1000.5" and p.page.locator("dialog .issue-local").count() == 1
        # a point, the arrows and the limits as before
        type_in(p, km, "13.125")
        km.press("Tab")
        assert p.page.locator("dialog .issue-local").count() == 0
        type_in(p, km, "13")
        km.press("ArrowUp")
        assert km.evaluate("(x) => x.value") == "13.5"
        type_in(p, km, "301")
        km.press("Tab")
        assert p.page.locator("dialog .issue-local").count() == 1
        type_in(p, km, "14,25")
        save_day(p)
        p.page.locator("dialog[open]").wait_for(state="detached")
        assert day(server, e)["km"] == 14.25
        assert p.errors == [], p.errors
    finally:
        if p:
            p.close()
        own.close()


def test_a_whole_number_box_refuses_a_decimal(server, page):
    p = page()
    p.go("#/profile")
    hr = box(p, "hr.max")
    hr.wait_for()
    p.page.wait_for_timeout(700)
    before = ok(server, "GET", "/api/profile")["hr"]["max"]
    for text in ("18,5", "1,80", "1,185"):
        type_in(p, hr, text)
        hr.press("Tab")
        assert p.page.locator("[data-field='hr.max'] .issue-local").count() == 1, text
    p.page.wait_for_timeout(500)
    assert ok(server, "GET", "/api/profile")["hr"]["max"] == before
    type_in(p, hr, "185")
    hr.press("Tab")
    p.page.wait_for_timeout(900)
    assert ok(server, "GET", "/api/profile")["hr"]["max"] == 185 and p.errors == [], p.errors
