"""What was changed elsewhere (Claude, a second window) is never replaced without a word by a draft that began before it.
One mechanism (web/views/changed-elsewhere.js) for the day editor, the past day, the workout and its template, the types,
the set, the zone and the plan."""
import datetime as dt
import json
import os
from pathlib import Path

import pytest

import fakes
from test_web_e2e import Page, Server, expect

FakeGarmin = fakes.install()

from alex import garmin as G                        # noqa: E402
from alex import garmin_sync as GS                  # noqa: E402
from alex.store import Store                        # noqa: E402

FIXTURE = Path(__file__).resolve().parent / "fixtures" / "workspace_wpd.json"
NOW = dt.datetime(2026, 11, 24, 9, 30, 0)
AI = {"X-Alex-Client": "mcp; tests"}
SHOTS = os.environ.get("ALEX_SCREENSHOTS")
ASK = "dialog[open] [data-role='changed-ask']"


@pytest.fixture
def server(tmp_path, monkeypatch):
    FakeGarmin.reset()
    GS.reset()
    monkeypatch.setattr(G, "PAUSE", 0)
    folder = tmp_path / "data"
    Store(folder).create(json.loads(FIXTURE.read_text(encoding="utf-8")))
    srv = Server(folder, tmp_path / "cfg", clock=lambda: NOW)
    srv.ids = {}
    for key, date, workout, km in (("ga", "2026-11-28", "wo_ga", 12), ("vo2", "2026-11-26", "wo_vo2", 10)):
        srv.ids[key] = ok(srv, "POST", "/api/calendar", {"id": "", "date": date, "sport": "run", "workout": workout, "km": km})["id"]
    yield srv
    srv.stop()


@pytest.fixture
def page(browser, server):
    made = []

    def make(**kw):
        p = Page(browser, server, now=NOW, **{"width": 1920, "height": 1000, **kw})
        made.append(p)
        p.keep_toasts()
        return p
    yield make
    for p in made:
        p.close()


def ok(server, method, path, body=None):
    r = server.call(method, path, body)
    assert r.status_code in (200, 201), r.text
    return r.json()


def edit(server, path, change):
    """A write of a second window."""
    v = ok(server, "GET", path)
    change(v)
    return ok(server, "PUT", path, v)


def ai(server, *ops):
    """A write of Claude, as its connector makes it."""
    p = server.call("POST", "/api/batch/preview", {"label": "Claude edit", "ops": list(ops), "strict": True}, AI).json()
    assert p.get("can_apply"), p
    r = server.call("POST", "/api/batch/apply", {"preview_id": p["preview_id"]}, {**AI, "If-Match": p["etag"]})
    assert r.status_code == 200, r.text


def poll(p):
    """The window's look at the lock, which follows Claude's changes by itself."""
    p.js("() => window.dispatchEvent(new Event('focus'))")
    p.eventually("window.alex.state.lock && window.alex.api.getEtag() === window.alex.state.lock.etag")
    p.page.wait_for_timeout(300)


def reload_prompt(p):
    """The first save after a second window's change is refused; its prompt reads the plan again."""
    dlg = p.page.locator("dialog[open]").last
    expect(dlg.locator("h2")).to_contain_text("lsewhere")
    dlg.locator("footer .btn.primary").click()
    p.eventually("window.alex.api.getEtag() === window.alex.state.etag")
    p.page.wait_for_timeout(400)


def told(p):
    """After a refused save of something deleted elsewhere: the window has read the plan again, by itself or asked."""
    p.page.locator("dialog[open] h2:text('Changed elsewhere'), [data-role='changed-under']:visible").first.wait_for()
    if p.page.locator("dialog[open]", has_text="Changed elsewhere").locator("[data-action='true']").count():
        reload_prompt(p)
    p.page.locator("[data-role='changed-under']:visible", has_text="Deleted elsewhere").first.wait_for()


def quiet(p):
    """No script error (a refused save says so itself)."""
    assert [e for e in p.errors if "stale etag" not in e and ": no " not in e] == [], p.errors


def answer(p, value):
    p.page.locator(ASK).wait_for()
    p.page.locator("dialog[open]").last.locator(f"footer [data-action='{value}']").click()
    p.page.wait_for_timeout(300)


def rows(p):
    p.page.locator(ASK).wait_for()
    return {r.get_attribute("data-key"): r.inner_text() for r in p.page.locator(f"{ASK} li[data-key]").all()}


def shot(p, name):
    if SHOTS:
        p.page.screenshot(path=str(Path(SHOTS) / f"{name}.png"))


def open_day(p, entry, date="2026-11-24"):
    p.go(f"#/calendar?date={date}")
    p.page.locator(f'.fc-event.chip[data-entry="{entry}"], .fc-event.chip:has([data-entry="{entry}"])').first.click()
    p.page.locator("dialog[open] [data-field='km'] input").wait_for()
    p.page.wait_for_timeout(400)


def day_box(p, name, kind="input"):
    return p.page.locator(f"dialog[open] .day-editor [data-field='{name}'] {kind}").first


def save_day(p):
    p.page.locator("dialog[open] footer [data-action='save']").first.click()


def day(server, entry):
    return ok(server, "GET", f"/api/calendar/{entry}")


# ----------------------------------------------------------------------------- the day editor
@pytest.mark.parametrize("who", ["claude", "window"])
def test_a_day_changed_elsewhere_asks_before_it_is_replaced(server, page, who):
    e = server.ids["ga"]
    p = page()
    open_day(p, e)
    note = day_box(p, "note", "textarea")
    if who == "claude":
        ai(server, {"op": "edit_session", "id": e, "fields": {"km": 5, "note": "shorter"}})
        poll(p)                                                             # nothing typed yet: the new version, quietly
        assert day_box(p, "km").input_value() == "5" and note.input_value() == "shorter"
        assert p.page.locator("dialog[open]").count() == 1 and p.page.locator("[data-role='changed-under']:visible").count() == 0
        day_box(p, "slot", "select").select_option(index=2)
        ai(server, {"op": "edit_session", "id": e, "fields": {"km": 7, "note": "seven"}})
        poll(p)
        expect(p.page.locator("dialog[open] [data-role='changed-under']")).to_contain_text("Changed elsewhere")
        save_day(p)
    else:
        edit(server, f"/api/calendar/{e}", lambda v: v.update(km=7, note="seven"))
        day_box(p, "slot", "select").select_option(index=2)
        save_day(p)
        reload_prompt(p)
        save_day(p)
    said = rows(p)
    assert set(said) == {"size", "note"} and "7 km" in said["size"] and "seven" in said["note"], said
    answer(p, "back")                                                       # nothing written, nothing lost
    assert day(server, e)["km"] == 7 and day(server, e).get("slot") is None
    assert day_box(p, "slot", "select").input_value() == "2"
    save_day(p)
    answer(p, "theirs")                                                     # what is stored comes in the editor
    assert day_box(p, "km").input_value() == "7" and note.input_value() == "seven" and day_box(p, "slot", "select").input_value() == "0"
    assert day(server, e).get("slot") is None
    day_box(p, "km").fill("9")
    ai(server, {"op": "edit_session", "id": e, "fields": {"note": "again"}})
    poll(p)
    save_day(p)
    answer(p, "write")                                                      # "Keep mine", said out loud
    p.eventually("!document.querySelector('dialog[open]')")
    now = day(server, e)
    assert now["km"] == 9 and now["note"] == "seven"
    quiet(p)


def test_a_day_deleted_elsewhere_can_be_saved_as_a_new_one(server, page):
    p = page()
    e = server.ids["ga"]
    open_day(p, e)
    day_box(p, "km").fill("9")
    ok(server, "DELETE", f"/api/calendar/{e}")
    save_day(p)
    told(p)
    assert day_box(p, "km").input_value() == "9"
    save_day(p)
    answer(p, "new")
    p.eventually("!document.querySelector('dialog[open]')")
    made = [x for x in ok(server, "GET", "/api/workspace")["workspace"]["calendar"] if x["date"] == "2026-11-28"]
    assert [x["km"] for x in made] == [9] and made[0]["id"] != e
    # nothing typed: the editor closes and says so
    v = server.ids["vo2"]
    open_day(p, v)
    ai(server, {"op": "delete_session", "id": v})
    poll(p)
    p.eventually("!document.querySelector('dialog[open]')")
    p.page.locator(".toast", has_text="was deleted elsewhere").wait_for()
    quiet(p)


def system_change(server, entry):
    """What a push and the nightly freeze write on a session: its link to Garmin, its snapshot."""
    from alex import model as M
    from alex.store import Patch
    store = server.state.store
    e = M.to_dict(next(x for x in store.workspace().calendar if x.id == entry))
    e["garmin"] = {"workout_id": 1, "calendar_item_id": 2, "pushed_hash": "0a1b2c3d", "pushed_at": "2026-11-24T09:00:00",
                   "pushed_snapshot": {"date": e["date"], "name": "GA", "steps": []}}
    store.apply_change({"label": "Push", "patches": [Patch(("calendar", entry), None, e)]}, origin="system")


def test_links_and_other_days_raise_no_false_alarm(server, page):
    e = server.ids["ga"]
    p = page()
    open_day(p, e)
    day_box(p, "km").fill("9")
    system_change(server, e)
    ai(server, {"op": "edit_session", "id": server.ids["vo2"], "fields": {"note": "another day"}})
    poll(p)
    assert (p.js(f"window.alex.state.ws.calendar.find((x) => x.id === '{e}').garmin") or {}).get("calendar_item_id") == 2
    assert p.page.locator("[data-role='changed-under']:visible").count() == 0
    save_day(p)
    p.eventually("!document.querySelector('dialog[open]')")
    now = day(server, e)
    assert now["km"] == 9 and now["garmin"]["calendar_item_id"] == 2             # the link written meanwhile is kept


def test_a_past_day_changed_elsewhere_asks_too(server, page):
    past = next(x for x in ok(server, "GET", "/api/calendar") if x.get("frozen"))
    e = past["id"]
    p = page()
    p.go(f"#/calendar?date={past['date']}")
    p.page.locator(f'.fc-event.chip[data-entry="{e}"]').first.click()
    note = p.page.locator("dialog[open] .frozen-editor [data-field='note'] textarea")
    note.fill("Typed here")
    edit(server, f"/api/calendar/{e}", lambda v: v.update(slot="pm", note="Theirs"))
    save_day(p)
    reload_prompt(p)
    save_day(p)
    assert set(rows(p)) == {"slot", "note"}
    answer(p, "theirs")
    assert note.input_value() == "Theirs"
    note.fill("Typed again")
    save_day(p)
    p.eventually("!document.querySelector('dialog[open]')")
    now = day(server, e)
    assert now["note"] == "Typed again" and now["slot"] == "pm" and now["frozen"]
    quiet(p)


# ----------------------------------------------------------------------------- workout, set, zone
EDITORS = {
    "workout": ("#/workouts/wo_ga", "/api/workouts/wo_ga", "#view [data-field='name'] input", "description", "description",
                "#view .save-row [data-action='save']"),
    "set": ("#/sets/set_vo2_reps", "/api/sets/set_vo2_reps", "#view [data-field='name'] input", "sets", "sets", "#view .page [data-action='save']"),
    "zone": ("#/profile?zone=easy", "/api/zones", "#zone-editor [data-field='name'] input", "pace", "pace", "#zone-editor [data-action='save-zone']"),
}


def stored(server, kind, path):
    if kind == "zone":
        return next(r["zone"] for r in ok(server, "GET", path) if r["zone"]["key"] == "easy")
    return ok(server, "GET", path)


def bare(v):
    """Without the empty values, which the API may add."""
    return {k: bare(x) for k, x in v.items() if x is not None} if isinstance(v, dict) else v


def change_it(server, kind, path, name, who):
    v = stored(server, kind, path)
    field = EDITORS[kind][3]
    v[field] = {"workout": f"text {name}", "set": 3 if name == "one" else 4,
                "zone": {**(v.get("pace") or {}), "faster": {"s": 1 if name == "one" else 2}}}[kind]
    if who == "claude" and kind != "zone":
        ai(server, {"op": f"save_{kind}", kind: v})
    else:
        ok(server, "PUT", path if kind != "zone" else f"{path}/easy", v)
    return bare(v[field])


def through_impact(p):
    """The impact dialog of a workout or a set in use, when there is one."""
    p.page.wait_for_timeout(600)
    b = p.page.locator("dialog[open] footer [data-action='save']")
    if b.count():
        b.click()


@pytest.mark.parametrize("kind, who", [("workout", "claude"), ("workout", "window"), ("set", "claude"), ("set", "window"),
                                       ("zone", "window")])                         # Claude can't change a zone
def test_a_library_item_changed_elsewhere_asks_before_it_is_replaced(server, page, kind, who):
    hash_, path, name_box, field, key, save = EDITORS[kind]
    p = page()
    p.go(hash_)
    box = p.page.locator(name_box).first
    box.wait_for()
    p.page.wait_for_timeout(700)
    was = box.input_value()
    box.fill("Mine")
    new = change_it(server, kind, path, "one", who)
    if who == "window":
        p.page.locator(save).first.click()
        p.page.wait_for_timeout(500)
        if p.page.locator("dialog[open] footer [data-action='save']").count():
            through_impact(p)
        reload_prompt(p)
    else:
        poll(p)
    assert box.input_value() == "Mine"
    p.page.locator("#view [data-role='changed-under']:visible").first.wait_for()
    p.page.locator(save).first.click()
    assert set(rows(p)) == {key}
    answer(p, "back")
    assert stored(server, kind, path)["name"] == was and box.input_value() == "Mine"
    p.page.locator(save).first.click()
    answer(p, "theirs")
    p.page.wait_for_timeout(500)
    assert stored(server, kind, path)["name"] == was and bare(stored(server, kind, path)[field]) == new
    assert p.page.locator(name_box).first.input_value() == was
    p.page.locator(name_box).first.fill("Mine again")
    change_it(server, kind, path, "two", "claude" if kind != "zone" else "window")
    if kind == "zone":
        p.page.locator(save).first.click()
        reload_prompt(p)
    else:
        poll(p)
    p.page.locator(save).first.click()
    answer(p, "write")
    through_impact(p)
    p.page.wait_for_timeout(700)
    now = stored(server, kind, path)
    assert now["name"] == "Mine again" and bare(now[field]) == new
    assert p.page.locator("dialog[open]").count() == 0 and p.page.locator("[data-role='changed-under']:visible").count() == 0
    quiet(p)


@pytest.mark.parametrize("width", [1920, 960])
@pytest.mark.parametrize("lang", ["en", "fr"])
def test_the_question_in_both_languages_and_widths(server, page, lang, width):
    edit(server, "/api/settings", lambda s: s.update(language=lang))
    v = ok(server, "GET", "/api/workouts/wo_ga")
    p = page(width=width, locale="fr-CA" if lang == "fr" else "en-US")
    p.go("#/workouts/wo_ga")
    box = p.page.locator("#view [data-field='name'] input")
    box.wait_for()
    p.page.wait_for_timeout(700)
    box.fill("Mine")
    v["blocks"][0]["km"] = 7.5
    ai(server, {"op": "save_workout", "workout": {**v, "description": "Another text, a bit longer than the one that was there before it"}})
    poll(p)
    p.no_sideways_scroll()
    shot(p, f"changed-note-{lang}-{width}")
    p.page.locator("#view .save-row [data-action='save']").click()
    p.page.locator(ASK).wait_for()
    assert "changed." not in p.page.locator("dialog[open]").inner_text()
    shot(p, f"changed-ask-{lang}-{width}")
    answer(p, "back")
    ok(server, "PUT", "/api/workouts/wo_ga", ok(server, "GET", "/api/workouts/wo_ga"))
    p.js("() => { const s = window.alex.state; s.ws = { ...s.ws, workouts: s.ws.workouts.filter((w) => w.id !== 'wo_ga') }; }")      # gone
    p.page.locator("#view .save-row [data-action='save']").click()
    p.page.locator(ASK).wait_for()
    shot(p, f"changed-gone-{lang}-{width}")
    quiet(p)


@pytest.mark.parametrize("kind", ["workout", "set", "zone"])
def test_a_library_item_deleted_elsewhere_can_be_saved_as_a_new_one(server, page, kind):
    make = {"workout": ("/api/workouts", "wo_ga", "/api/workouts/wo_ga"), "set": ("/api/sets", "set_vo2_reps", "/api/sets/set_vo2_reps"),
            "zone": ("/api/zones", "easy", "/api/zones")}[kind]
    v = {**stored(server, kind, make[2]), "name": "Spare", ("key" if kind == "zone" else "id"): ""}
    made = ok(server, "POST", make[0], v)
    ident = made["zone"]["key"] if kind == "zone" else made["id"]
    p = page()
    p.go({"workout": f"#/workouts/{ident}", "set": f"#/sets/{ident}", "zone": f"#/profile?zone={ident}"}[kind])
    _, _, name_box, _, _, save = EDITORS[kind]
    box = p.page.locator(name_box).first
    box.wait_for()
    p.page.wait_for_timeout(700)
    box.fill("Typed here")
    ok(server, "DELETE", f"{make[0]}/{ident}")
    p.page.locator(save).first.click()
    told(p)
    assert box.input_value() == "Typed here"
    p.page.locator(save).first.click()
    answer(p, "new")
    p.page.wait_for_timeout(900)
    names = [r["zone"]["name"] if kind == "zone" else r["name"] for r in ok(server, "GET", make[0])]
    assert names.count("Typed here") == 1
    assert p.page.locator(name_box).first.input_value() == "Typed here"
    quiet(p)


# ----------------------------------------------------------------------------- types, template, plan
def test_types_changed_elsewhere_ask_and_only_mine_are_written(server, page):
    p = page()
    p.go("#/workouts")
    cards = p.page.locator(".type-card")
    cards.first.wait_for()
    key = cards.first.get_attribute("data-type")
    other = cards.nth(1).get_attribute("data-type")
    cards.first.locator("input[type='text']").first.fill("Mine")

    def theirs(types):
        next(x for x in types if x["key"] == other)["name"] = "Theirs"
        types.append({"key": "newone", "name": "New one", "sport": "run", "color": "#112233", "quality": False})
    edit(server, "/api/types", theirs)
    save = p.page.locator("[data-action='save-types']")
    save.click()
    reload_prompt(p)
    save.click()
    said = rows(p)
    assert set(said) == {f"type_{other}.name", "type_newone"}, said
    answer(p, "write")
    p.page.wait_for_timeout(600)
    now = {x["key"]: x["name"] for x in ok(server, "GET", "/api/types")}
    assert now[key] == "Mine" and now[other] == "Theirs" and now["newone"] == "New one"
    quiet(p)


def test_the_new_workout_template_asks_too(server, page):
    p = page()
    p.go("#/workouts/template")
    box = p.page.locator("#view [data-field='description'] input, #view [data-field='description'] textarea").first
    box.wait_for()
    p.page.wait_for_timeout(700)
    box.fill("Mine")
    v = ok(server, "GET", "/api/workout-template/run") if server.call("GET", "/api/workout-template/run").status_code == 200 \
        else server.call("GET", "/api/workout-template?sport=run").json()
    ok(server, "PUT", "/api/workout-template/run", {**v["template"], "description": "Theirs"})
    save = p.page.locator("#view .save-row [data-action='save']")
    save.click()
    reload_prompt(p)
    save.click()
    p.page.locator(ASK).wait_for()
    answer(p, "write")
    p.page.wait_for_timeout(500)
    assert ok(server, "GET", "/api/settings")["new_workout"]["run"]["description"] == "Mine"
    quiet(p)


def test_a_plan_day_changed_by_claude_while_its_editor_is_open(server, page):
    plan = ok(server, "GET", "/api/plans")[0]
    target = next(d for d in plan["days"] if d.get("km"))
    p = page()
    p.go(f"#/plans/{plan['id']}")
    p.page.locator(f'.planGrid [data-day="{target["id"]}"]').first.dblclick()
    day_box(p, "km").fill("6")
    target["note"] = "Theirs"
    target["km"] = 4
    ai(server, {"op": "save_plan", "plan": plan})
    poll(p)
    assert day_box(p, "km").input_value() == "6"
    save_day(p)
    assert set(rows(p)) == {"size", "note"}
    answer(p, "write")
    p.eventually("!document.querySelector('dialog[open]')")
    p.page.locator(".plan-head [data-action='save-plan']").click()
    p.page.locator(".plan-head [data-role='unsaved']").wait_for(state="detached")
    now = next(d for d in ok(server, "GET", f"/api/plans/{plan['id']}")["days"] if d["id"] == target["id"])
    assert now["km"] == 6 and not now.get("note")
    quiet(p)


def test_a_plan_deleted_elsewhere_keeps_its_draft(server, page):
    plan = ok(server, "GET", "/api/plans")[0]
    copy = ok(server, "POST", "/api/plans", {**plan, "id": "", "name": "Spare plan"})
    p = page()
    p.go(f"#/plans/{copy['id']}")
    name = p.page.locator(".plan-builder [data-field='name'] input")
    name.wait_for()
    name.fill("Typed here")
    name.press("Tab")
    ok(server, "DELETE", f"/api/plans/{copy['id']}")
    save = p.page.locator(".plan-head [data-action='save-plan']")
    save.click()
    told(p)
    assert name.input_value() == "Typed here"
    save.click()
    answer(p, "new")
    p.page.wait_for_timeout(900)
    assert [x["name"] for x in ok(server, "GET", "/api/plans")].count("Typed here") == 1
    quiet(p)


@pytest.mark.parametrize("how", ["cancel", "esc"])
def test_closing_without_saving_doesnt_say_saved(server, page, how):
    """The day follows a change made elsewhere; closing it then saved nothing, so nothing is said to be."""
    e = server.ids["ga"]
    p = page()
    open_day(p, e)
    ai(server, {"op": "edit_session", "id": e, "fields": {"km": 5}})
    p.js("window.dispatchEvent(new Event('focus'))")
    p.eventually("document.querySelector('dialog[open] [data-field=\"km\"] input').value === '5'")
    if how == "cancel":
        p.page.locator("dialog[open] [data-action='cancel']").click()
    else:
        p.page.keyboard.press("Escape")
    p.page.locator("dialog[open]").wait_for(state="detached")
    p.page.wait_for_timeout(500)
    assert not any("Saved" in x for x in p.page.locator(".toast").all_inner_texts()) and day(server, e)["km"] == 5
    quiet(p)
