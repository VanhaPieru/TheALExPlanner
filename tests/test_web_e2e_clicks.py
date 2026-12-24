"""Clicks and keys: a brick stays whole in a selection, a double click acts once, Ctrl+Z leaves saved changes alone behind
a dialog or a draft, and Esc, the close button and Back ask before a day's changes are dropped. Made-up plans."""
import pytest

from test_web_e2e import expect
from test_web_e2e_changed_elsewhere import day, day_box, edit, ok, open_day, page, server  # noqa: F401  (the fixtures)


def delay(p, words, ms=300):
    """Hold the page's writes whose address has one of `words` back, in the page itself."""
    p.js("""([words, ms]) => { const f = window.fetch; const rx = new RegExp(words);
        window.fetch = async (u, o) => { if (o && o.method && o.method !== 'GET' && rx.test(String(u))) await new Promise((r) => setTimeout(r, ms)); return f(u, o); }; }""", [words, ms])


# ----------------------------------------------------------------------------- a brick in the selection
def test_a_selected_brick_stays_whole_after_a_change_of_month(server, page):
    edit(server, "/api/profile", lambda v: v.update(sports=["run", "bike"]))
    kind = next(x["key"] for x in ok(server, "GET", "/api/types") if x["sport"] == "bike")
    ride = ok(server, "POST", "/api/workouts", {"id": "", "name": "Ride", "sport": "bike", "type": kind,
                                                "blocks": [{"id": "b1", "kind": "step", "type": "Ride", "ends": "Time", "time": "30:00"}]})
    legs = [x["id"] for x in ok(server, "PUT", "/api/calendar/multi", {"date": "2026-11-27", "legs": [
        {"fields": {"workout": ride["id"]}}, {"fields": {"workout": "wo_ga", "km": 6}}]})["legs"]]
    p = page()
    p.go("#/calendar?date=2026-11-24")
    chip = p.page.locator(f'.fc-event[data-entry="{legs[0]}"]').first
    chip.wait_for()
    p.page.wait_for_timeout(500)
    chip.click(modifiers=["Control"])
    count = p.page.locator(".sel-count")
    expect(count).to_contain_text("2")
    for _ in range(2):
        p.page.locator(".fc-next-button").click()
        p.page.wait_for_timeout(700)
    expect(count).to_contain_text("2")
    p.page.locator(".selbar button[data-action='delete']").click()
    expect(p.page.locator("dialog[open]")).to_contain_text("2 sessions")
    p.page.locator("dialog[open] footer button.primary").click()
    p.page.locator("dialog[open]").wait_for(state="detached")
    p.page.wait_for_timeout(700)
    assert [server.call("GET", f"/api/calendar/{x}").status_code for x in legs] == [404, 404]
    assert p.errors == [], p.errors


# ----------------------------------------------------------------------------- double clicks
@pytest.mark.parametrize("held", [0, 400])
@pytest.mark.parametrize("kind", ["sets", "workouts", "plans"])
def test_a_double_click_on_duplicate_makes_one_copy(server, page, kind, held):
    if kind == "plans" and not ok(server, "GET", "/api/plans"):
        ok(server, "POST", "/api/plans", {"id": "", "name": "Short plan", "weeks": 2, "days": []})
    rows = ok(server, "GET", f"/api/{kind}")
    p = page()
    p.go(f"#/{kind}/{rows[0]['id']}")
    dup = p.page.locator("#view button[data-action='duplicate']")
    dup.wait_for()
    p.page.wait_for_timeout(700)
    if held:
        delay(p, f"/api/{kind}", held)
    dup.dblclick()
    p.page.wait_for_timeout(1500 + 2 * held)
    assert len(ok(server, "GET", f"/api/{kind}")) == len(rows) + 1
    assert p.errors == [], p.errors


def test_a_double_click_deletes_or_adds_one_race(server, page):
    races = [{"distance_km": 5, "time": "24:00", "date": None}, {"distance_km": 10, "time": "50:00", "date": None},
             {"distance_km": 21.0975, "time": "1:52:00", "date": None}]
    edit(server, "/api/profile", lambda v: v["run"].update(race_results=races))
    now = lambda: [r["time"] for r in ok(server, "GET", "/api/profile")["run"]["race_results"]]        # noqa: E731
    p = page()
    p.go("#/profile")
    gone = p.page.locator("[data-action='delete-race']")
    gone.first.wait_for()
    p.page.wait_for_timeout(700)
    delay(p, "/api/", 200)
    gone.first.dblclick()
    p.page.wait_for_timeout(2500)
    assert now() == ["50:00", "1:52:00"]
    row = p.page.locator("[data-role='add-race']")
    row.locator("select").first.select_option(index=1)
    row.locator("input[placeholder*=':']").first.fill("23:10")
    p.page.locator("[data-action='add-race']").dblclick()
    p.page.wait_for_timeout(2500)
    assert now() == ["50:00", "1:52:00", "23:10"]
    # deleting one and changing the next at once changes the right one
    gone.first.click()
    second = p.page.locator("tr[data-race='1'] input[placeholder*=':']").first
    second.fill("1:51:00")
    second.press("Tab")
    p.page.wait_for_timeout(3000)
    assert now() == ["1:51:00", "23:10"] and p.errors == [], p.errors


# ----------------------------------------------------------------------------- Ctrl+Z
def test_ctrl_z_leaves_saved_changes_alone_behind_a_dialog(server, page):
    e = server.ids["ga"]
    edit(server, f"/api/calendar/{e}", lambda v: v.update(km=14))
    p = page()
    open_day(p, e)
    for key in ("Control+z", "Control+y"):
        p.page.locator("dialog[open] select").first.focus()
        p.page.keyboard.press(key)
        p.page.wait_for_timeout(700)
        assert day(server, e)["km"] == 14 and p.page.locator("dialog[open]").count() == 1
    p.page.keyboard.press("Escape")
    p.page.locator("dialog[open]").wait_for(state="detached")
    p.js("document.activeElement && document.activeElement.blur()")
    p.page.keyboard.press("Control+z")                      # nothing open: as before
    p.page.wait_for_timeout(900)
    assert day(server, e)["km"] == 12 and p.errors == [], p.errors


@pytest.mark.parametrize("where,field", [("#/sets/set_vo2_reps", "#view [data-field='name'] input"), ("#/workouts/wo_ga", "#view .wo-builder [data-field='name'] input"),
                                         ("#/profile?zone=easy", "#zone-editor [data-field='name'] input"), ("#/workouts", ".type-card input[type='text']")])
def test_ctrl_z_leaves_saved_changes_alone_behind_a_draft(server, page, where, field):
    e = server.ids["ga"]
    edit(server, f"/api/calendar/{e}", lambda v: v.update(km=14))
    p = page()
    p.go(where)
    box = p.page.locator(field).first
    box.wait_for()
    p.page.wait_for_timeout(700)
    box.fill("Another name")
    box.press("Tab")
    p.js("document.activeElement && document.activeElement.blur()")
    p.page.keyboard.press("Control+z")
    p.page.wait_for_timeout(900)
    assert day(server, e)["km"] == 14 and box.input_value() == "Another name"
    expect(p.page.locator(".toast").last).to_contain_text("Save or discard")
    assert p.errors == [], p.errors


# ----------------------------------------------------------------------------- closing the day editor
OURS = "dialog[open] .day-editor"


def leave(p, way):
    if way == "esc":
        p.page.keyboard.press("Escape")
    elif way == "close":
        p.page.locator("dialog[open] header .close").first.click()
    elif way == "back":
        p.js("setTimeout(() => history.back(), 0)")
    else:
        p.js("setTimeout(() => { location.hash = '#/sets'; }, 0)")
    p.page.wait_for_timeout(900)


@pytest.mark.parametrize("way", ["esc", "close", "back", "link"])
def test_leaving_a_day_with_changes_asks(server, page, way):
    e = server.ids["ga"]
    p = page(width=960)
    p.go("#/workouts")
    p.page.wait_for_selector(".library-list")
    open_day(p, e)
    here = p.js("location.hash")
    leave(p, way)                                           # nothing changed: no question
    assert p.page.locator("dialog[open]").count() == 0
    open_day(p, e)
    note = day_box(p, "note", "textarea, dialog[open] .day-editor [data-field='note'] input")
    note.fill("Bring gels")                                 # still in the box
    leave(p, way)
    assert p.page.locator("dialog[open]").count() == 2 and p.page.locator(OURS).count() == 1
    p.page.locator("dialog[open]").last.locator("footer button").first.click()                  # stay
    p.page.wait_for_timeout(900)
    assert p.page.locator("dialog[open]").count() == 1 and note.input_value() == "Bring gels" and p.js("location.hash") == here
    leave(p, way)
    p.page.locator("dialog[open]").last.locator("footer button.primary").click()
    p.page.wait_for_timeout(900)
    assert p.page.locator("dialog[open]").count() == 0 and not day(server, e).get("note")
    assert (p.js("location.hash") == here) == (way in ("esc", "close"))
    assert p.errors == [], p.errors


def test_leaving_a_past_day_or_a_new_one_asks_only_after_a_change(server, page):
    past = next(x for x in ok(server, "GET", "/api/calendar") if x.get("frozen"))
    p = page()
    p.go(f"#/calendar?date={past['date']}")
    p.page.locator(f'.fc-event[data-entry="{past["id"]}"]').first.click()
    note = p.page.locator("dialog[open] textarea, dialog[open] [data-field='note'] input").first
    note.wait_for()
    p.page.wait_for_timeout(600)
    leave(p, "esc")
    assert p.page.locator("dialog[open]").count() == 0
    p.page.locator(f'.fc-event[data-entry="{past["id"]}"]').first.click()
    note.fill("Felt fine")
    leave(p, "esc")
    assert p.page.locator("dialog[open]").count() == 2
    p.page.locator("dialog[open]").last.locator("footer button").first.click()
    p.page.locator("dialog[open] footer [data-action='save']").first.click()
    p.page.locator("dialog[open]").wait_for(state="detached")
    assert day(server, past["id"])["note"] == "Felt fine"
    p.page.wait_for_timeout(500)
    p.page.locator('.fc-daygrid-day[data-date="2026-11-30"]').first.wait_for(state="attached")
    p.go("#/calendar?date=2026-11-24")
    p.page.wait_for_timeout(800)
    p.page.locator('.fc-daygrid-day[data-date="2026-11-30"]').first.dblclick(position={"x": 20, "y": 60})
    p.page.wait_for_timeout(900)
    if p.page.locator(OURS).count():                        # a new session, as it opens
        leave(p, "esc")
        assert p.page.locator("dialog[open]").count() == 0
    assert p.errors == [], p.errors
