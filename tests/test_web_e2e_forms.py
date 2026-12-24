"""Small things on forms and dialogs: Google's start times, messages above a dialog, Apply waits for its preview, "in use"
only when it is, swim times, an empty date, tolerances in miles. Made-up values."""
import pytest

from test_web_e2e import expect
from test_web_e2e_changed_elsewhere import ai, day, day_box, edit, ok, open_day, page, save_day, server  # noqa: F401  (the fixtures)


# ----------------------------------------------------------------------------- Google's start times
def test_a_start_time_that_cant_be_read_keeps_the_stored_one(server, page):
    edit(server, "/api/settings", lambda v: v.update(event_times={"mon": "06:30", "tue": "07:00"}))
    status = {"client": True, "connected": True, "account": "a@example.test", "store_available": True, "athlete_id": None,
              "calendar": {"id": "x", "name": "C", "account": "a@example.test"}, "last_sync": None, "out_of_date": None,
              "week_notes": True, "session_notes": False, "account_mismatch": False}
    p = page()
    p.ctx.route("**/api/google/status", lambda r: r.fulfill(json=status))
    p.go("#/settings")
    mon, tue, wed = (p.page.locator(f"[data-role='time-{d}']") for d in ("mon", "tue", "wed"))
    mon.wait_for()
    p.page.wait_for_timeout(600)
    mon.fill("6h3x")
    mon.press("Tab")
    tue.fill("8:00")
    tue.press("Tab")
    p.page.wait_for_timeout(900)
    times = ok(server, "GET", "/api/settings")["event_times"]
    assert times["mon"] == "06:30" and times["tue"] == "08:00"
    tue.fill("")                                            # emptied is no time
    tue.press("Tab")
    p.page.wait_for_timeout(900)
    times = ok(server, "GET", "/api/settings")["event_times"]
    assert times["mon"] == "06:30" and not times.get("tue") and wed.input_value() == ""
    assert p.errors == [], p.errors


# ----------------------------------------------------------------------------- a message while a dialog is open
@pytest.mark.parametrize("width", [1920, 960])
def test_a_message_can_be_clicked_while_a_dialog_is_open(server, page, width):
    e = server.ids["ga"]
    p = page(width=width)
    open_day(p, e)
    ai(server, {"op": "edit_session", "id": e, "fields": {"km": 5}})
    p.js("window.dispatchEvent(new Event('focus'))")
    toast = p.page.locator(".toast", has_text="Claude")
    toast.wait_for()
    p.page.locator("dialog[open] footer button.primary").click(trial=True, timeout=5000)      # and it doesn't cover Save
    toast.get_by_role("button", name="Undo").click(timeout=5000)
    p.page.wait_for_timeout(1200)
    assert day(server, e)["km"] == 12 and p.page.locator("dialog[open]").count() == 1
    p.page.keyboard.press("Escape")
    p.page.locator("dialog[open]").wait_for(state="detached")
    assert p.page.locator(".toast").count() >= 1            # it outlives the dialog
    assert p.js("document.getElementById('toasts').parentElement === document.body") and p.errors == [], p.errors


# ----------------------------------------------------------------------------- Apply waits for its preview
def held(p, pattern, ms=700):
    def late(route):
        p.page.wait_for_timeout(ms)
        route.fallback()
    p.page.route(pattern, late)


def test_apply_a_plan_waits_for_the_preview_of_the_choices(server, page):
    plan = ok(server, "GET", "/api/plans")[0]["id"]
    p = page()
    p.go(f"#/plans/{plan}")
    p.page.locator("#view button[data-action='apply']").first.click()
    go = p.page.locator("dialog[open] button[data-action='apply']")
    expect(go).to_be_enabled(timeout=10000)
    date = p.page.locator("dialog[open] [data-field='anchor_date'] input")
    held(p, "**/preview-apply")
    date.fill("2027-03-07")
    date.dispatch_event("change")
    assert go.is_disabled()
    p.page.wait_for_timeout(400)
    assert go.is_disabled()                                 # asked, not answered yet
    expect(go).to_be_enabled(timeout=10000)
    # the slider of days too, whose preview is asked a moment later
    move = "(v) => { const s = document.querySelector('dialog[open] .shift-slider input'); s.value = v; s.dispatchEvent(new Event('input')); }"
    p.js(move, 1)
    assert go.is_disabled()
    p.page.wait_for_timeout(1500)
    p.js(move, 0)
    assert go.is_disabled()
    expect(go).to_be_enabled(timeout=10000)
    assert p.errors == [], p.errors


def test_find_and_replace_waits_for_the_preview_of_the_choices(server, page):
    p = page()
    p.go("#/calendar?date=2026-11-24")
    p.page.locator("button[data-action='find-replace']").click()
    d = p.page.locator("dialog[open]")
    find = d.locator("[data-field='find.workout'] select")
    find.wait_for()
    name = next(w["name"] for w in ok(server, "GET", "/api/workouts") if w["id"] == "wo_ga")
    find.select_option(index=[i for i, x in enumerate(find.locator("option").all_inner_texts()) if x == name][0])
    slot = d.locator("[data-field='change.slot'] select")
    slot.select_option(index=1)
    go = d.locator("button[data-action='apply']")
    expect(go).to_be_enabled(timeout=10000)
    held(p, "**/api/preview/find-replace")
    slot.select_option(index=2)
    assert go.is_disabled()
    box = d.locator("tr[data-id] input[type='checkbox']").first
    box.uncheck()                                           # a row of the preview before it: still nothing to apply
    box.check()
    assert go.is_disabled()
    expect(go).to_be_enabled(timeout=10000)
    assert p.errors == [], p.errors


# ----------------------------------------------------------------------------- in use, or changed elsewhere
@pytest.mark.parametrize("kind", ["plan", "zone"])
def test_a_delete_after_a_change_elsewhere_isnt_said_to_be_in_use(server, page, kind):
    if kind == "plan":
        first = ok(server, "GET", f"/api/plans/{ok(server, 'GET', '/api/plans')[0]['id']}")
        key = ok(server, "POST", "/api/plans", {**first, "id": "", "name": "Unused copy"})["id"]
        where, path = f"#/plans/{key}", f"/api/plans/{key}"
        button = "#view button[data-action='delete']"
    else:
        zone = next(r["zone"] for r in ok(server, "GET", "/api/zones") if r["zone"]["key"] == "easy")
        key = ok(server, "POST", "/api/zones", {**zone, "key": "", "name": "Spare"})["zone"]["key"]
        where, path = f"#/profile?zone={key}", f"/api/zones/{key}"
        button = "#zone-editor [data-action='delete-zone']"
    p = page()
    p.go(where)
    p.page.locator(button).first.wait_for()
    p.page.wait_for_timeout(700)
    edit(server, "/api/settings", lambda v: v.update(workspace_name="Elsewhere"))
    p.page.locator(button).first.click()
    p.page.locator("dialog[open] footer button.primary").click()
    p.page.wait_for_timeout(1200)
    assert p.page.locator("dialog[open]").count() == 1 and p.page.locator("[data-role='blocked']").count() == 0
    expect(p.page.locator("dialog[open]")).to_contain_text("Changed elsewhere")
    assert "first" not in " ".join(p.page.locator(".toast").all_inner_texts())
    p.page.locator("dialog[open] footer button.primary").click()
    p.page.wait_for_timeout(900)
    p.page.locator(button).first.click()                    # again, now that the page is up to date: it goes
    p.page.locator("dialog[open] footer button.primary").click()
    p.page.wait_for_timeout(1200)
    rows = ok(server, "GET", f"/api/{kind}s")
    assert key not in [r.get("id") or (r.get("zone") or {}).get("key") for r in rows], path


# ----------------------------------------------------------------------------- minutes and seconds
def test_seconds_never_say_60(page):
    got = page().js("""async () => { const v = await import('/sports/swim/preview.js'); const d = await import('/sports/swim/data.js');
        const s = await import('/sports/strength/preview.js');
        return [d.mmss(119.7), v.paceText(2000, 2394, { pool: '25 m' }), v.targetText({ low_s_per_100m: 131.1, high_s_per_100m: 131.1 }, { pool: '25 yd' }), s.clock(119.6), s.clock(75)]; }""")
    assert got[0] == "2:00" and got[1].startswith("2:00 ") and got[2].startswith("2:00 ") and got[3:] == ["2:00", "1:15"]


# ----------------------------------------------------------------------------- an empty date
@pytest.mark.parametrize("locale,said", [("en-US", "Choose a date"), ("fr-CA", "Choisissez une date")])
def test_a_day_without_a_date_says_so(server, page, locale, said):
    e = server.ids["ga"]
    p = page(width=960, locale=locale)
    open_day(p, e)
    day_box(p, "km").fill("8")
    date = day_box(p, "date")
    date.fill("")
    save_day(p)
    p.page.wait_for_timeout(500)
    expect(p.page.locator("dialog[open] [data-field='date'] .field-issue")).to_contain_text(said)
    assert p.js("document.activeElement.type") == "date" and day(server, e)["km"] == 12
    date.fill("2026-11-29")
    save_day(p)
    p.page.locator("dialog[open]").wait_for(state="detached")
    assert day(server, e)["date"] == "2026-11-29" and day(server, e)["km"] == 8 and p.errors == [], p.errors


# ----------------------------------------------------------------------------- a tolerance in miles
def test_a_tolerance_keeps_its_number_when_its_unit_changes(server, page):
    edit(server, "/api/settings", lambda v: v.update(units="imperial", default_pace_tolerance={"pct": 3}))
    p = page()
    p.go("#/settings")
    f = p.page.locator("[data-field='default_pace_tolerance']")
    f.locator("input").wait_for()
    p.page.wait_for_timeout(700)
    f.locator("select").select_option(index=0)
    p.page.wait_for_timeout(1200)
    assert f.locator("input").input_value() == "3"
    assert ok(server, "GET", "/api/settings")["default_pace_tolerance"]["s"] == 1.9
    f.locator("select").select_option(index=1)
    p.page.wait_for_timeout(1200)
    assert f.locator("input").input_value() == "3" and ok(server, "GET", "/api/settings")["default_pace_tolerance"]["pct"] == 3
    p.go("#/profile?zone=lt")
    z = p.page.locator("#zone-editor [data-field='pace.faster']")
    z.locator("input").wait_for()
    p.page.wait_for_timeout(600)
    unit = z.locator("select")
    now = 0 if unit.input_value() == "0" else 1
    z.locator("input").fill("4")
    z.locator("input").press("Tab")
    for i in (1 - now, now):
        z.locator("select").select_option(index=i)
        p.page.wait_for_timeout(400)
        assert z.locator("input").input_value() == "4"
    assert p.errors == [], p.errors
