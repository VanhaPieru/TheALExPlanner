"""WP17 M2b: the strength screens in a real browser (docs/user-guide.md#strength-bike-swim), at 1920 and 960 px. The
test server runs in this process; Garmin's exercise list is the made-up one of tests/test_wp17_strength.py, handed to
the server's injection, so nothing is asked of Garmin. Server and browser clocks are fixed at Nov 4, 2026. Skipped like
tests/test_web_e2e.py when Playwright, Chromium or uvicorn are missing. Set ALEX_SCREENSHOTS=<folder> for pictures.

Checked: a workout built from nothing with the keyboard, saved with its new exercises as one undoable change; a round, a
rest, a warm-up and a cool-down; Paste lines; a match changed from a line and from the Profile; the day editor (values
of that day, a line added and removed, a new exercise); a past day; French and the dark theme; Settings' rest; with
only running in use, no strength control anywhere."""
import datetime as dt
import os
import shutil
from pathlib import Path

import pytest

pytest.importorskip("playwright.sync_api", reason="Playwright is not installed (test-only)")
pytest.importorskip("uvicorn", reason="uvicorn is not installed")

from test_web_e2e import Page, Server  # noqa: E402  (the browser fixture is conftest's, one per run)
from test_web_e2e_calendar import _PUMP, free_days, wait_for  # noqa: E402
from test_wp17_strength import FakeSite  # noqa: E402

NOW = dt.datetime(2026, 11, 4, 9, 30, 0)
WIDTHS = [1920, 960]

#: a six-line workout, as an athlete would type it (made-up)
SIX_LINES = ["Goblet squat 4x6/side dumbbell", "Step-up 4x6/side", "Lateral lunge 4x6/side", "Push-up 5x7",
             "Wall sit 4x45s", "Bird dog 5x9"]


@pytest.fixture
def server(tmp_path, template_folder):
    folder = tmp_path / "data"
    shutil.copytree(template_folder, folder)
    srv = Server(folder, tmp_path / "cfg", clock=lambda: NOW)
    srv.state.exercise_fetch = FakeSite()
    yield srv
    srv.stop()


def ok(r, status=(200, 201)):
    assert r.status_code in status, r.text
    return r.json()


def enable(server, sports=("run", "strength")):
    profile = server.call("GET", "/api/profile").json()
    ok(server.call("PUT", "/api/profile", {**profile, "sports": list(sports)}))


def get(server, path):
    return ok(server.call("GET", path))


def exercises(server):
    return {x["name"]: x for x in get(server, "/api/exercises")}


def named(server, name):
    """How many exercises have this name."""
    return [x["name"] for x in get(server, "/api/exercises")].count(name)


def workouts(server, sport="strength"):
    return {w["name"]: w for w in get(server, "/api/workouts") if w["sport"] == sport}


def line(bid, ex, sets, n, unit="reps", **kw):
    return {"id": bid, "kind": "exercise", "exercise": ex, "sets": sets, "length": n, "unit": unit, **kw}


def add_strength(server, name="Strength A"):
    """A small saved workout: two matched exercises, one without a match."""
    new = [{"id": "new:1", "name": "Step-up", "garmin": {"category": "SQUAT", "key": "STEP_UP"}, "per_side": True},
           {"id": "new:2", "name": "Bridge", "garmin": {"category": "HIP_RAISE", "key": "HIP_RAISE"}},
           {"id": "new:3", "name": "Dead bug"}]
    have = exercises(server)
    ids = {x["id"]: have[x["name"]]["id"] for x in new if x["name"] in have}
    blocks = [line("b1", "new:1", 2, 10), line("b2", "new:2", 2, 15, load="20 kg"), line("b3", "new:3", 2, 10)]
    for b in blocks:
        b["exercise"] = ids.get(b["exercise"], b["exercise"])
    return ok(server.call("POST", "/api/workouts", {
        "id": "", "name": name, "sport": "strength", "type": "strength", "name_pattern": "", "description": "",
        "halfway": False, "blocks": blocks, "new_exercises": [x for x in new if x["id"] not in ids]}))


def open_page(browser, server, hash_, ready, width, scheme="light", locale="en-US", height=1200):
    p = Page(browser, server, width=width, height=height, now=NOW.isoformat(), scheme=scheme, locale=locale)
    _PUMP[:] = [p]
    p.go(hash_)
    p.page.wait_for_selector(ready, timeout=20000)
    return p


def shot(p, name, full=True):
    out = os.environ.get("ALEX_SCREENSHOTS")
    if out:
        Path(out).mkdir(parents=True, exist_ok=True)
        p.page.wait_for_timeout(450)
        p.page.screenshot(path=str(Path(out) / f"strength-{name}.png"), full_page=full)


def clean(p):
    assert p.errors == [], p.errors
    assert p.external == [], p.external


def new_workout(p, name):
    """The library on Strength, New workout, its name typed."""
    p.page.locator(".sport-switch .seg label", has_text="Strength").first.click()
    p.page.locator('button[data-action="new"]').click()
    builder = p.page.locator(".wo-builder")
    p.page.wait_for_selector('.wo-builder [data-action="add-exercise"]')
    # the cursor is in the name: type it, Enter, and the first line can be typed
    wait_for(lambda: p.page.evaluate("!!document.activeElement.closest(\"[data-field='name']\")"), "the name focused")
    p.page.keyboard.type(name)
    p.page.keyboard.press("Enter")
    assert p.page.evaluate("document.activeElement.dataset.action") == "add-exercise"
    return builder


def rows(builder):
    return builder.locator(".wo-block-list > .block")


def texts(builder):
    return [" ".join(x.split()) for x in rows(builder).locator(":scope > .blockline .summary").all_inner_texts()]


def type_line(p, box, text, count, builder):
    box.fill("")
    box.press_sequentially(text)
    box.press("Enter")
    wait_for(lambda: rows(builder).count() == count, f"line {count}")


def save(p, server, name):
    p.page.locator('button[data-action="save"]').click()
    return wait_for(lambda: workouts(server).get(name), f"the saved workout {name}")


# ----------------------------------------------------------------------------- the builder
@pytest.mark.parametrize("width", WIDTHS)
def test_build_a_workout_from_nothing_with_the_keyboard(browser, server, width):
    enable(server)
    p = open_page(browser, server, "#/workouts", ".library-list .lib-item", width)
    try:
        builder = new_workout(p, "Strength B")
        # nothing of running's: no zone, km, Fill, halfway, pattern, set, "Add after" or size to preview at
        for gone in ['[data-action="add-set"]', '[data-action="add-step"]', '[data-field="fill_min_km"]', '[data-field="name_pattern"]']:
            assert builder.locator(gone).count() == 0, gone
        assert p.page.locator('[aria-label="Preview at"]').count() == 0 and "Halfway" not in builder.inner_text()
        assert "Add after" not in builder.inner_text()
        box = builder.locator('[data-action="add-exercise"]')
        shot(p, f"builder-empty-{width}")
                                                             # no click: type, Enter, type, Enter
        for n, text in enumerate(SIX_LINES, 1):
            p.page.keyboard.type(text)
            p.page.keyboard.press("Enter")
            wait_for(lambda: rows(builder).count() == n, f"line {n}")
            assert p.page.evaluate("document.activeElement.dataset.action") == "add-exercise"
        shown = texts(builder)
        assert shown[0].startswith("Goblet squat new 4 × 6 /side dumbbell"), shown
        assert "Step-up new 4 × 6 /side" in shown[1] and "Step-up suggested" in shown[1], shown
        assert "no Garmin exercise" in shown[5] and "5 × 9" in shown[5], shown
        assert rows(builder).locator(".kind.tag").count() == 0 and builder.locator('[data-role="line-editor"]').count() == 0
        assert exercises(server) == {}                                        # nothing is saved yet
        wait_for(lambda: "5 × 9 reps" in p.page.locator(".preview-body").inner_text(), "the watch preview")
        preview = p.page.locator(".preview-body").inner_text()
        assert "Step-up" in preview and "4 × 6 reps" in preview and "each side" in preview and "rest until Lap" in preview
        estimate = builder.locator('[data-role="estimate"]')
        assert estimate.inner_text().startswith("Estimate: 0:")
        assert builder.locator('[data-field="duration"] input').get_attribute("placeholder").startswith("0:")
        shot(p, f"builder-lines-{width}")

        # one line open at a time; its fields; Enter closes it and goes back to the box
        rows(builder).nth(1).locator(".row-toggle").click()
        editor = builder.locator('[data-role="line-editor"]')
        assert editor.count() == 1
        assert p.page.evaluate("document.activeElement.getAttribute('aria-label')") == "Sets"
        editor.locator('[aria-label="Load"]').fill("12 kg")
        editor.locator('[aria-label="Rest"]').fill("90")
        assert "12 kg" in texts(builder)[1] and "rest 1:30" in texts(builder)[1], texts(builder)
        shot(p, f"builder-open-{width}")
        rows(builder).nth(3).locator(".row-toggle").click()
        assert editor.count() == 1 and editor.locator('[aria-label="Load"]').input_value() == ""
        p.page.keyboard.press("Enter")
        assert editor.count() == 0
        assert p.page.evaluate("document.activeElement.dataset.action") == "add-exercise"

        made = save(p, server, "Strength B")
        mine = exercises(server)
        assert len(mine) == 6 and mine["Step-up"]["garmin"]["key"] == "STEP_UP" and mine["Step-up"]["per_side"]
        step_up = made["blocks"][1]
        assert (step_up["sets"], step_up["length"], step_up["unit"], step_up["load"], step_up["rest"]) == (4, 6, "reps", "12 kg", "1:30")
        assert step_up["per_side"] is None and made["blocks"][0]["load"] == "dumbbell" and made["name_pattern"] == ""
        wait_for(lambda: " new " not in f" {' '.join(texts(builder))} ", "the saved rows")
        # one Ctrl+Z takes back the workout and its exercises
        ok(server.call("POST", "/api/undo"))
        assert exercises(server) == {} and "Strength B" not in workouts(server)
        clean(p)
    finally:
        p.close()


@pytest.mark.parametrize("width", WIDTHS)
def test_search_box_round_rest_and_warm_up(browser, server, width):
    enable(server)
    add_strength(server)
    p = open_page(browser, server, "#/workouts", ".library-list .lib-item", width)
    try:
        builder = new_workout(p, "Circuit")
        box = builder.locator('[data-action="add-exercise"]')
        # My exercises first, then Garmin's list with its equipment
        box.press_sequentially("s")
        box.press_sequentially("quat")
        options = builder.locator(".sx-add .sx-list")
        wait_for(lambda: "Back Foot Elevated Dumbbell Split Squat" in options.inner_text(), "Garmin's list")
        assert "Dumbbell, Bench" in options.inner_text() and 'Add “squat” as a new exercise' in options.inner_text()
        shot(p, f"search-{width}")
        box.fill("")
        box.press_sequentially("split")
        wait_for(lambda: options.locator(".sx-garmin", has_text="Split Squat").count() == 1, "the Garmin hit")
        options.locator(".sx-garmin", has_text="Split Squat").click()
        wait_for(lambda: rows(builder).count() == 1, "the picked line")
        assert "Back Foot Elevated Dumbbell Split Squat" in texts(builder)[0]
        # picked without an amount: the line opens at its sets; type them, Enter, back to the box
        wait_for(lambda: p.page.evaluate("document.activeElement.getAttribute('aria-label')") == "Sets", "the sets field")
        p.page.keyboard.type("3")
        p.page.keyboard.press("Tab")
        p.page.keyboard.type("8")
        p.page.keyboard.press("Enter")
        assert builder.locator('[data-role="line-editor"]').count() == 0 and "3 × 8" in texts(builder)[0]
        # one of My exercises by its whole name, however it is written: Enter takes it
        box.press_sequentially("bridge")
        box.press("Enter")
        wait_for(lambda: rows(builder).count() == 2, "the line of my exercise")
        assert texts(builder)[1].startswith("Bridge") and " new " not in texts(builder)[1]
        p.page.keyboard.press("Enter")                        # leave its sets as they are
        # Esc closes the list, not anything else
        box.press_sequentially("dea")
        box.press("Escape")
        assert options.is_hidden()
        box.fill("")

        builder.locator('[data-action="add-warmup"]').click()
        builder.locator('[data-action="add-cooldown"]').click()
        builder.locator('[data-action="add-round"]').click()
        assert texts(builder)[0] == "Warm-up until Lap" and texts(builder)[-1] == "Cool-down until Lap"
        group = builder.locator(".wo-block-list > .block.group")
        assert group.locator(":scope > .blockline .summary").inner_text() == "3 rounds"
        inside = group.locator('[data-action="add-exercise-in"]')
        inside.press_sequentially("Step-up 10")
        inside.press("Enter")
        wait_for(lambda: group.locator(".group-body > .block").count() == 2, "a line in the round")
        wait_for(lambda: p.page.evaluate("document.activeElement.dataset.action") == "add-exercise-in", "the round's box again")
        p.page.keyboard.type("Side hops 20 m")
        p.page.keyboard.press("Enter")
        wait_for(lambda: group.locator(".group-body > .block").count() == 3, "a second line in the round")
        kids = [" ".join(x.split()) for x in group.locator(".group-body > .block .summary").all_inner_texts()]
        assert kids[0].startswith("Step-up") and kids[1].startswith("Side hops") and kids[2].startswith("Rest"), kids
        group.locator(".block-edit [aria-label='Rounds']").fill("4")
        assert group.locator(":scope > .blockline .summary").inner_text() == "4 rounds"
        group.locator(".group-body > .block").first.locator(".row-toggle").click()
        assert builder.locator('[data-role="line-editor"] [aria-label="Sets"]').count() == 0        # a round has no sets
        builder.locator('[data-field="rest"] input').fill("0:45")
        wait_for(lambda: "4 rounds" in p.page.locator(".preview-body").inner_text(), "the round in the preview")
        shot(p, f"builder-round-{width}")
        made = save(p, server, "Circuit")
        kinds = [(b["kind"], b.get("type")) for b in made["blocks"]]
        assert kinds == [("step", "Warm-up"), ("exercise", None), ("exercise", None), ("repeat", None), ("step", "Cool-down")], kinds
        inner = made["blocks"][3]
        assert inner["reps"] == 4 and [b["kind"] for b in inner["blocks"]] == ["exercise", "exercise", "step"]
        assert inner["blocks"][0].get("sets") is None and inner["blocks"][0]["length"] == 10
        assert made["rest"] == "0:45" and "Side hops" in exercises(server)
        clean(p)
    finally:
        p.close()


PASTE = """Split squat 4x7/leg dumbbell
Step-up 5x6/side, Bridge 4x9
Row high 4x9 + row low 4x9
Plank 4x40s (elbows under)
Box jumps 4 sets"""


@pytest.mark.parametrize("width", WIDTHS)
def test_paste_lines(browser, server, width):
    enable(server)
    add_strength(server)
    before = exercises(server)
    p = open_page(browser, server, "#/workouts", ".library-list .lib-item", width)
    try:
        builder = new_workout(p, "Pasted")
        builder.locator('[data-action="paste-lines"]').click()
        panel = builder.locator('[data-role="paste"]')
        panel.locator("textarea").fill(PASTE)
        wait_for(lambda: panel.locator(".sx-pasted li").count() >= 6, "the lines read")
        items = panel.locator(".sx-pasted li")
        add = panel.locator('[data-action="paste-add"]')
        wait_for(lambda: add.is_enabled(), "Add")
        count = items.count()
        assert add.inner_text() == f"Add {count} lines"
        assert "Step-up" in items.nth(1).inner_text() and "new" not in items.nth(1).locator(".sx-name").inner_text()
        first = items.nth(0).locator("select")
        assert first.count() == 1                             # a new exercise: its match can be changed before adding
        first.select_option(label="Back Foot Elevated Dumbbell Split Squat")
        assert exercises(server).keys() == before.keys() and rows(builder).count() == 0
        shot(p, f"paste-{width}")
        add.click()
        wait_for(lambda: rows(builder).count() == count, "the pasted lines")
        assert panel.count() == 0
        assert p.page.evaluate("document.activeElement.dataset.action") == "add-exercise"
        made = save(p, server, "Pasted")
        mine = exercises(server)
        assert mine["Split squat"]["garmin"]["key"] == "BACK_FOOT_ELEVATED_DUMBBELL_SPLIT_SQUAT"
        assert len(made["blocks"]) == count and named(server, "Step-up") == 1
        assert made["blocks"][-1]["sets"] == 4 and made["blocks"][-1]["length"] is None
        clean(p)
    finally:
        p.close()


@pytest.mark.parametrize("width", WIDTHS)
def test_match_changed_from_a_line_and_the_profile(browser, server, width):
    enable(server)
    wo = add_strength(server)
    p = open_page(browser, server, f"#/workouts/{wo['id']}", ".wo-builder .block .sx-line", width)
    try:
        builder = p.page.locator(".wo-builder")
        rows(builder).nth(2).locator(".row-toggle").click()
        editor = builder.locator('[data-role="line-editor"]')
        editor.locator('[data-action="change-match"]').click()
        match = editor.locator(".sx-match")
        match.locator(".sx-match-q").fill("plank")
        wait_for(lambda: "Side Plank" in match.locator(".sx-results").inner_text(), "the search")
        shot(p, f"match-{width}")
        match.locator(".sx-result", has_text="Side Plank").click()
        wait_for(lambda: exercises(server)["Dead bug"]["garmin"], "the match saved")
        assert exercises(server)["Dead bug"]["garmin"] == {"category": "PLANK", "key": "SIDE_PLANK"}
        wait_for(lambda: "Side Plank" in texts(builder)[2], "the row")
        assert editor.count() == 1                            # the line stays open

        p.go("#/profile")
        p.page.wait_for_selector('[data-sport-panel="strength"], .tabs', timeout=20000)
        tab = p.page.locator(".tabs >> text=Strength")
        if tab.count():
            tab.first.click()
        table = p.page.locator('[data-role="my-exercises"]')
        table.wait_for()
        assert table.locator("tbody tr").count() == 3
        row = table.locator('tr[data-exercise="step_up"]')
        assert row.locator('[data-role="match-name"]').inner_text() == "Step-up"
        assert row.locator('[data-action="delete-exercise"]').count() == 0                      # in use
        row.locator('input[aria-label="Cue of Step-up"]').fill("stand tall")
        row.locator('input[aria-label="Cue of Step-up"]').press("Tab")
        wait_for(lambda: exercises(server)["Step-up"]["cue"] == "stand tall", "the cue")
        row.locator('input[aria-label="Name of Step-up"]').fill("Box step")
        row.locator('input[aria-label="Name of Step-up"]').press("Tab")
        wait_for(lambda: "Box step" in exercises(server), "the new name")
        row = table.locator('tr[data-exercise="step_up"]')
        row.locator('[data-action="change-match"]').click()
        chooser = table.locator(".sx-match")
        chooser.wait_for()
        chooser.locator('[data-action="remove-match"]').click()
        wait_for(lambda: exercises(server)["Box step"]["garmin"] is None, "the match removed")
        ok(server.call("POST", "/api/exercises", {"name": "Unused", "sport": "strength"}))
        p.page.reload()
        p.page.wait_for_selector("html[data-ready='1']")
        if p.page.locator(".tabs >> text=Strength").count():
            p.page.locator(".tabs >> text=Strength").first.click()
        table.wait_for()
        assert "read" in p.page.locator('[data-role="garmin-list"]').inner_text()
        shot(p, f"profile-{width}")
        table.locator('[aria-label="Delete Unused"]').click()
        p.page.locator("dialog button", has_text="Delete").click()
        wait_for(lambda: "Unused" not in exercises(server), "deleted")
        p.page.locator('[data-action="read-list"]').click()
        wait_for(lambda: len(server.state.exercise_fetch.calls) >= 6, "read again")
        clean(p)
    finally:
        p.close()


# ----------------------------------------------------------------------------- the day editor
def add_session(server, day, wo, **kw):
    return ok(server.call("POST", "/api/calendar", {"id": "", "date": day, "sport": "strength", "workout": wo["id"], **kw}))


def open_day(p, sid):
    p.page.evaluate("async (id) => { const m = await import('/views/day-editor.js'); const s = await import('/state.js'); "
                    "m.openDayEditor({ entry: s.entryById(id) }); }", sid)
    p.page.wait_for_selector("dialog .sx-line")
    return p.page.locator("dialog .day-editor")


def day_rows(editor):
    return editor.locator(".day-block-list > .block")


def session(server, sid):
    return next(e for e in get(server, "/api/calendar") if e["id"] == sid)


@pytest.mark.parametrize("width", WIDTHS)
def test_the_day_editor(browser, server, width):
    enable(server)
    wo = add_strength(server)
    day = free_days(server, "2026-11-05", "2027-06-01")[0]
    sid = add_session(server, day, wo)["id"]
    p = open_page(browser, server, f"#/calendar?date={day}", f'.fc-event[data-entry="{sid}"]', width)
    try:
        editor = open_day(p, sid)
        assert editor.locator("[data-field='km']").count() == 0 and editor.locator("[data-field='duration']").count() == 1
        assert not editor.locator("[data-field='strength']").is_visible() and not editor.locator("[data-field='halfway']").is_visible()
        assert not editor.locator('select[aria-label="Add after"]').is_visible()
        wait_for(lambda: (editor.locator("[data-field='duration'] input").get_attribute("placeholder") or "").startswith("0:"), "the estimate")
        shot(p, f"day-{width}", full=False)
        # that day's sets and load
        day_rows(editor).nth(1).locator(".row-toggle").click()
        fields = editor.locator('[data-role="line-editor"]')
        assert fields.locator('[aria-label="Exercise"]').count() == 0
        assert fields.locator('[aria-label="Sets"]').get_attribute("placeholder") == "2"
        assert fields.locator('[aria-label="Load"]').get_attribute("placeholder") == "20 kg"
        fields.locator('[aria-label="Sets"]').fill("3")
        fields.locator('[aria-label="Load"]').fill("24 kg")
        line2 = day_rows(editor).nth(1)
        assert "3 × 15" in line2.locator(".summary").inner_text() and "24 kg" in line2.locator(".summary").inner_text()
        assert "changed" in line2.get_attribute("class")
        wait_for(lambda: "3×15" in p.page.locator("dialog .preview-body").inner_text(), "the preview of the day")
        shot(p, f"day-open-{width}", full=False)
        # a line left out, a new exercise added
        day_rows(editor).nth(2).locator('[aria-label="Remove for this day"]').click()
        wait_for(lambda: "removed" in day_rows(editor).nth(2).get_attribute("class"), "removed")
        box = editor.locator('[data-action="add-exercise"]')
        box.press_sequentially("Farmer carry 2x20 m 24 kg")
        box.press("Enter")
        wait_for(lambda: day_rows(editor).count() == 4, "the added line")
        assert "Farmer carry" not in exercises(server)
        wait_for(lambda: "Farmer carry" in p.page.locator("dialog .preview-body").inner_text(), "the added line in the preview")
        shot(p, f"day-changed-{width}", full=False)
        p.page.locator("dialog button[data-action='save']").click()
        entry = wait_for(lambda: (lambda e: e if e["added"] else None)(session(server, sid)), "the saved day")
        set_keys = {bid: {k: v for k, v in o.items() if v is not None} for bid, o in entry["overrides"].items()}
        assert set_keys == {"b2": {"sets": 3, "load": "24 kg"}} and entry["removed"] == ["b3"]
        assert entry["added"][0]["block"]["exercise"] == exercises(server)["Farmer carry"]["id"]
        clean(p)
    finally:
        p.close()


@pytest.mark.parametrize("width", WIDTHS)
def test_a_past_day_is_read_only_and_readable(browser, server, width):
    enable(server)
    wo = add_strength(server)
    day = free_days(server, "2026-11-05", "2027-06-01")[0]
    sid = add_session(server, day, wo)["id"]
    server.state.clock = lambda: dt.datetime.fromisoformat(day) + dt.timedelta(days=3, hours=9)
    p = open_page(browser, server, f"#/calendar?date={day}", f'.fc-event[data-entry="{sid}"]', width)
    try:
        wait_for(lambda: session(server, sid).get("frozen"), "frozen")
        p.page.reload()
        p.page.wait_for_selector("html[data-ready='1']")
        p.page.evaluate("async (id) => { const m = await import('/views/day-editor.js'); const s = await import('/state.js'); "
                        "m.openDayEditor({ entry: s.entryById(id) }); }", sid)
        dialog = p.page.locator("dialog .frozen-editor")
        dialog.wait_for()
        assert dialog.locator(".sx-frozen li").count() == 3 and "Step-up 2×10/side" in dialog.locator(".sx-frozen").inner_text()
        assert "Duration" in dialog.locator(".details").inner_text() and "km" not in dialog.locator(".details").inner_text()
        assert dialog.locator('[data-field="strength"]').count() == 0 and "unfreeze it to change the rest" in dialog.inner_text()
        shot(p, f"day-frozen-{width}", full=False)
        clean(p)
    finally:
        p.close()


# ----------------------------------------------------------------------------- French, dark, Settings, running only
@pytest.mark.parametrize("width", WIDTHS)
def test_french_dark_and_settings(browser, server, width):
    enable(server)
    wo = add_strength(server)
    p = open_page(browser, server, f"#/workouts/{wo['id']}", ".wo-builder .block .sx-line", width, scheme="dark", locale="fr-CA")
    try:
        builder = p.page.locator(".wo-builder")
        shown = texts(builder)
        assert "2 × 10 /côté" in shown[0] and "aucun exercice Garmin" in shown[2], shown
        assert builder.locator('[data-action="add-round"]').inner_text() == "+ Tours"
        wait_for(lambda: "Montée sur banc" in " ".join(texts(builder)), "Garmin's French name")
        shot(p, f"fr-dark-builder-{width}")
        rows(builder).nth(0).locator(".row-toggle").click()
        builder.locator('[data-action="paste-lines"]').click()
        builder.locator('[data-role="paste"] textarea').fill("Pont 2x15\nFente arrière 3x8/jambe")
        wait_for(lambda: builder.locator(".sx-pasted li").count() == 2, "read")
        shot(p, f"fr-dark-open-paste-{width}")
        p.go("#/settings")
        p.page.locator("dialog[open] footer button").last.click()      # lines typed in the paste box are unsaved work: asked
        p.page.wait_for_selector('[data-sport-panel="strength"], .tabs', timeout=20000)
        tab = p.page.locator(".tabs >> text=Musculation")
        if tab.count():
            tab.first.click()
        rest = p.page.locator('[data-field="rest_between_sets"] input')
        rest.wait_for()
        rest.fill("1:15")
        rest.press("Tab")
        wait_for(lambda: get(server, "/api/workspace")["workspace"]["settings"].get("rest_between_sets") == "1:15", "the setting")
        shot(p, f"fr-dark-settings-{width}")
        rest.fill("")
        rest.press("Tab")
        wait_for(lambda: get(server, "/api/workspace")["workspace"]["settings"].get("rest_between_sets") is None, "cleared")
        clean(p)
    finally:
        p.close()


def test_with_only_running_there_is_no_strength_control(browser, server):
    p = open_page(browser, server, "#/workouts/wo_vo2", ".wo-builder .block", 1366)
    try:
        builder = p.page.locator(".wo-builder")
        assert builder.locator('[data-action="add-exercise"], [data-action="paste-lines"], .sx-line').count() == 0
        assert builder.locator('select[aria-label="Add after"]').count() == 1
        assert p.page.locator('input[aria-label="Preview at"]').count() == 1
        p.go("#/settings")
        p.page.wait_for_selector("#settings-form")
        assert p.page.locator('[data-sport-panel="strength"]').count() == 0
        assert server.state.exercise_fetch.calls == []                        # Garmin's list is not asked for
        clean(p)
    finally:
        p.close()


# ----------------------------------------------------------------------------- quick add, find and replace
def test_quick_add_a_strength_workout_by_name(browser, server):
    enable(server)
    add_strength(server, "Strength A")
    wo = add_strength(server, "Strength B")
    first, day = free_days(server, "2026-11-05", "2027-06-01", 2)
    other = add_session(server, first, workouts(server)["Strength A"])["id"]
    p = open_page(browser, server, f"#/calendar?date={day}", f'.fc-event[data-entry="{other}"]', 1920)
    try:
        p.page.evaluate("async (d) => { const m = await import('/views/day-editor.js'); m.openDayEditor({ date: d }); }", day)
        qa = p.page.locator("dialog [data-role='quick-add']")
        qa.wait_for()
        qa.type("Strength B 0:50", delay=10)
        result = p.page.locator("dialog [data-role='quick-add-result']")
        wait_for(lambda: result.count() and "Strength B" in result.inner_text(), "what quick add understood")
        qa.press("Enter")
        editor = p.page.locator("dialog .day-editor")
        wait_for(lambda: editor.locator(".day-block-list .sx-line").count() == 3, "the workout's lines")
        assert editor.locator("[data-field='workout'] select option:checked").inner_text() == "Strength B"
        assert editor.locator("[data-field='duration'] input").input_value() == "0:50"
        assert editor.locator("[data-field='km']").count() == 0
        p.page.locator("dialog button[data-action='save']").click()
        made = wait_for(lambda: [e for e in get(server, "/api/calendar") if e["date"] == day and e["sport"] == "strength"], "saved")
        assert made[0]["workout"] == wo["id"] and made[0]["duration"] == "0:50"
        clean(p)
    finally:
        p.close()


def test_find_and_replace_among_strength_workouts(browser, server):
    enable(server)
    a = add_strength(server, "Strength A")
    b = add_strength(server, "Strength B")
    days = free_days(server, "2026-11-05", "2027-06-01", 2)
    ids = [add_session(server, d, a)["id"] for d in days]
    p = open_page(browser, server, f"#/calendar?date={days[0]}", f'.fc-event[data-entry="{ids[0]}"]', 1920)
    try:
        p.page.locator("[data-action='find-replace']").click()
        dialog = p.page.locator("dialog .find-replace")
        dialog.wait_for()
        dialog.locator("[data-field='find.workout'] select").select_option(label="Strength A")
        options = dialog.locator("[data-field='change.workout'] select option")
        wait_for(lambda: options.all_inner_texts()[1:] == ["Strength A", "Strength B"], "only strength workouts to change to")
        dialog.locator("[data-field='change.workout'] select").select_option(label="Strength B")
        rows_ = p.page.locator("dialog [data-role='rows'] tbody tr")
        wait_for(lambda: rows_.count() == 2, "the two sessions")
        shot(p, "find-replace-1920", full=False)
        p.page.locator("dialog button[data-action='apply']").click()
        wait_for(lambda: all(session(server, i)["workout"] == b["id"] for i in ids), "replaced")
        clean(p)
    finally:
        p.close()


# ----------------------------------------------------------------------------- dragging, new exercises elsewhere, plans
def add_round_workout(server, name="Strength C"):
    """Three lines and a round of one line and its rest."""
    first = add_strength(server)
    ids = [b["exercise"] for b in first["blocks"]]
    blocks = [line("b1", ids[0], 3, 10), line("b2", ids[1], 2, 15, load="20 kg", rest="1:00"), line("b3", ids[2], 2, 8),
              {"id": "b4", "kind": "repeat", "reps": 3, "blocks": [
                  {"id": "b5", "kind": "exercise", "exercise": ids[0], "length": 5, "unit": "reps"},
                  {"id": "b6", "kind": "step", "type": "Rest", "ends": "Time", "time": "1:00"}]}]
    return ok(server.call("POST", "/api/workouts", {
        "id": "", "name": name, "sport": "strength", "type": "strength", "name_pattern": "", "description": "",
        "halfway": False, "blocks": blocks}))


def handle(p, scope, bid):
    return scope.locator(f'[data-block="{bid}"] > .blockline > .handle')


def drag(p, scope, bid, onto, part=0.25):
    """The row `bid` dragged by its handle onto the row `onto`, `part` of the way down it."""
    row = scope.locator(f'[data-block="{onto}"] > .blockline')
    row.scroll_into_view_if_needed()
    a = handle(p, scope, bid).bounding_box()
    b = row.bounding_box()
    p.page.mouse.move(a["x"] + a["width"] / 2, a["y"] + a["height"] / 2)
    p.page.mouse.down()
    p.page.mouse.move(b["x"] + 40, b["y"] + b["height"] * part, steps=8)
    p.page.mouse.up()


def order(scope, top):
    """The block ids as the list shows them; a round's rows in brackets."""
    return scope.evaluate("""(el, top) => [...el.querySelector(top).children].filter((c) => c.dataset.block).map((c) => {
        const inside = [...c.querySelectorAll(":scope > .group-body > .block")].map((x) => x.dataset.block);
        return inside.length ? `${c.dataset.block}[${inside.join(" ")}]` : c.dataset.block; }).join(" ")""", top)


def wait_order(scope, top, want):
    try:
        wait_for(lambda: order(scope, top) == want, want, timeout=8)
    except AssertionError:
        raise AssertionError(f"wanted {want}, got {order(scope, top)}") from None


@pytest.mark.parametrize("width", WIDTHS)
def test_lines_are_dragged_to_reorder_and_into_and_out_of_a_round(browser, server, width):
    enable(server)
    wo = add_round_workout(server)
    p = open_page(browser, server, f"#/workouts/{wo['id']}", ".wo-builder .block .sx-line", width, height=1400)
    try:
        builder = p.page.locator(".wo-builder")
        top = ".wo-block-list"
        wait_order(builder, top, "b1 b2 b3 b4[b5 b6]")
        # the first preview writes the estimate under Duration and moves the list down: a drag aimed before misses the handle
        wait_for(lambda: builder.locator('[data-role="estimate"]').inner_text(), "the estimate")
        drag(p, builder, "b3", "b1")                                    # reorder
        wait_order(builder, top, "b3 b1 b2 b4[b5 b6]")
        drag(p, builder, "b2", "b6")                                    # into the round, before its rest
        wait_order(builder, top, "b3 b1 b4[b5 b2 b6]")
        inner = builder.locator('[data-block="b2"] > .blockline .summary').inner_text()
        assert "2 ×" not in inner and "rest" not in inner and "20 kg" in inner, inner   # a round has no sets or own rest
        shot(p, f"dragged-{width}")
        drag(p, builder, "b2", "b3")                                    # and out again
        wait_order(builder, top, "b2 b3 b1 b4[b5 b6]")
        drag(p, builder, "b4", "b3")                                    # the round itself moves, never into a round
        wait_order(builder, top, "b2 b4[b5 b6] b3 b1")
        # the arrow keys step through the lists, the focus staying on the handle
        handle(p, builder, "b2").focus()
        for key, want in [("ArrowDown", "b4[b2 b5 b6] b3 b1"), ("ArrowDown", "b4[b5 b2 b6] b3 b1"), ("ArrowDown", "b4[b5 b6 b2] b3 b1"),
                          ("ArrowDown", "b4[b5 b6] b2 b3 b1"), ("ArrowUp", "b4[b5 b6 b2] b3 b1")]:
            p.page.keyboard.press(key)
            wait_order(builder, top, want)
            wait_for(lambda: p.page.evaluate("document.activeElement.closest('.block')?.dataset.block") == "b2", "the handle")
        p.page.locator('button[data-action="save"]').click()
        stored = wait_for(lambda: (lambda w: w if w["blocks"][0]["kind"] == "repeat" else None)(workouts(server)["Strength C"]), "saved")
        assert [b["id"] for b in stored["blocks"][0]["blocks"]] == ["b5", "b6", "b2"] and stored["blocks"][0]["blocks"][2].get("sets") is None
        clean(p)
    finally:
        p.close()


@pytest.mark.parametrize("width", WIDTHS)
def test_dragging_in_the_day_editor(browser, server, width):
    enable(server)
    wo = add_round_workout(server)
    day = free_days(server, "2026-11-05", "2027-06-01")[0]
    sid = add_session(server, day, wo)["id"]
    p = open_page(browser, server, f"#/calendar?date={day}", f'.fc-event[data-entry="{sid}"]', width, height=1400)
    try:
        editor = open_day(p, sid)
        top = ".day-block-list"
        wait_order(editor, top, "b1 b2 b3 b4[b5 b6]")
        drag(p, editor, "b3", "b6")
        wait_order(editor, top, "b1 b2 b4[b5 b3 b6]")
        drag(p, editor, "b2", "b1")
        wait_order(editor, top, "b2 b1 b4[b5 b3 b6]")
        handle(p, editor, "b3").focus()
        p.page.keyboard.press("ArrowUp")
        wait_order(editor, top, "b2 b1 b4[b3 b5 b6]")
        wait_for(lambda: p.page.evaluate("document.activeElement.closest('.block')?.dataset.block") == "b3", "the handle")
        p.page.locator("dialog button[data-action='save']").click()
        entry = wait_for(lambda: (lambda e: e if e["local_blocks"] else None)(session(server, sid)), "the day's own list")
        assert [b["id"] for b in entry["local_blocks"]] == ["b2", "b1", "b4"]
        assert [b["id"] for b in entry["local_blocks"][2]["blocks"]] == ["b3", "b5", "b6"]
        clean(p)
    finally:
        p.close()


def add_new_line(p, box_scope, text, count, rows_of):
    box = box_scope.locator('[data-action="add-exercise"]')
    box.press_sequentially(text)
    box.press("Enter")
    wait_for(lambda: rows_of().count() == count, f"line {count}")


@pytest.mark.parametrize("width", WIDTHS)
def test_new_exercises_in_a_template_and_a_day_are_one_change(browser, server, width):
    enable(server)
    wo = add_strength(server)
    day = free_days(server, "2026-11-05", "2027-06-01")[0]
    sid = add_session(server, day, wo)["id"]
    p = open_page(browser, server, "#/workouts", ".library-list .lib-item", width)
    try:
        p.page.locator(".sport-switch .seg label", has_text="Strength").first.click()
        p.page.locator('[data-role="template-entry"]').click()
        builder = p.page.locator(".wo-builder")
        builder.locator('[data-action="add-exercise"]').wait_for()
        add_new_line(p, builder, "Farmer carry 2x20 m", 1, lambda: rows(builder))
        shot(p, f"template-{width}")
        p.page.locator('button[data-action="save"]').click()
        wait_for(lambda: "Farmer carry" in exercises(server), "the template and its exercise")
        tpl = get(server, "/api/workout-template?sport=strength")
        assert tpl["template"]["blocks"][0]["exercise"] == exercises(server)["Farmer carry"]["id"]
        ok(server.call("POST", "/api/undo"))
        assert "Farmer carry" not in exercises(server) and get(server, "/api/workout-template?sport=strength")["builtin"]

        # the day: one change for the session and its new exercise
        p.go(f"#/calendar?date={day}")
        p.page.wait_for_selector(f'.fc-event[data-entry="{sid}"]')
        editor = open_day(p, sid)
        add_new_line(p, editor, "Sled push 3x20 m", 4, lambda: day_rows(editor))
        p.page.locator("dialog button[data-action='save']").click()
        wait_for(lambda: session(server, sid)["added"], "the saved day")
        ok(server.call("POST", "/api/undo"))
        assert "Sled push" not in exercises(server) and not session(server, sid)["added"]

        # save this day as a new workout: the day (with its exercise) first, then the workout, as for any sport
        p.page.reload()
        p.page.wait_for_selector(f'.fc-event[data-entry="{sid}"]')
        editor = open_day(p, sid)
        add_new_line(p, editor, "Sled pull 3x20 m", 4, lambda: day_rows(editor))
        editor.locator('[data-action="save-as"]').click()
        ask = p.page.locator("dialog").last
        ask.locator("input").fill("Strength sled")
        ask.locator("button", has_text="Save").click()
        made = wait_for(lambda: workouts(server).get("Strength sled"), "the new workout")
        pull = exercises(server)["Sled pull"]["id"]
        assert [b["exercise"] for b in made["blocks"]][-1] == pull and len(made["blocks"]) == 4
        entry = session(server, sid)
        assert entry["workout"] == made["id"] and not entry["added"] and named(server, "Sled pull") == 1
        clean(p)
    finally:
        p.close()


@pytest.mark.parametrize("width", WIDTHS)
def test_a_strength_day_in_the_plan_editor(browser, server, width):
    enable(server)
    wo = add_strength(server)
    plan = ok(server.call("POST", "/api/plans", {"id": "", "name": "Strength block", "sport": "strength", "weeks": 2,
                                                  "anchor": "start", "days": [{"week": 1, "weekday": "Tue", "workout": wo["id"]}]}))
    path = f"/api/plans/{plan['id']}"
    p = open_page(browser, server, f"#/plans/{plan['id']}", ".planGrid [role='gridcell']", width)
    try:
        cell = p.page.locator('.planGrid [role="gridcell"][data-week="1"][data-weekday="Tue"]')
        cell.dblclick()
        editor = p.page.locator("dialog .day-editor")
        editor.locator(".sx-line").first.wait_for()
        assert editor.locator("[data-field='km']").count() == 0
        day_rows(editor).nth(0).locator(".row-toggle").click()
        editor.locator('[data-role="line-editor"] [aria-label="Sets"]').fill("4")
        add_new_line(p, editor, "Farmer carry 2x20 m 24 kg", 4, lambda: day_rows(editor))
        wait_for(lambda: "Farmer carry" in p.page.locator("dialog .preview-body").inner_text(), "the preview")
        shot(p, f"plan-day-{width}", full=False)
        p.page.locator("dialog button[data-action='save']").click()
        p.page.wait_for_selector("dialog", state="detached")
        # the exercise is added now (the plan is saved later); the day is in the draft only
        assert "Farmer carry" in exercises(server) and not get(server, path)["days"][0].get("added")
        p.page.locator(".plan-head [data-action='save-plan']").click()
        stored = wait_for(lambda: (lambda d: d if d.get("added") else None)(get(server, path)["days"][0]), "the plan saved")
        assert stored["overrides"]["b1"]["sets"] == 4 and stored["added"][0]["block"]["exercise"] == exercises(server)["Farmer carry"]["id"]
        ok(server.call("POST", "/api/undo"))                  # the plan's save
        assert not get(server, path)["days"][0].get("added")
        ok(server.call("POST", "/api/undo"))                  # the exercise
        assert "Farmer carry" not in exercises(server)

        # a new day, with the workout picked in the editor
        p.page.reload()
        p.page.wait_for_selector(".planGrid [role='gridcell']")
        p.page.locator('.planGrid [role="gridcell"][data-week="2"][data-weekday="Thu"]').dblclick()
        editor.locator('[data-field="workout"] select').select_option(label="Strength A")
        editor.locator(".sx-line").first.wait_for()
        add_new_line(p, editor, "Sled push 3x20 m", 4, lambda: day_rows(editor))
        p.page.locator("dialog button[data-action='save']").click()
        p.page.wait_for_selector("dialog", state="detached")
        p.page.locator(".plan-head [data-action='save-plan']").click()
        wait_for(lambda: len(get(server, path)["days"]) == 2, "the second day")
        clean(p)
    finally:
        p.close()


@pytest.mark.parametrize("width", WIDTHS)
def test_small_things_of_the_strength_screens(browser, server, width):
    enable(server)
    wo = add_strength(server)
    day = free_days(server, "2026-11-05", "2027-06-01")[0]
    sid = add_session(server, day, wo)["id"]
    p = open_page(browser, server, f"#/workouts/{wo['id']}", ".wo-builder .block .sx-line", width)
    try:
        builder = p.page.locator(".wo-builder")
        fields = builder.locator(".grid3 > :is([data-field='name'], [data-field='type'], [data-field='duration'], [data-field='rest'])")
        tops = sorted({round(fields.nth(i).bounding_box()["y"]) for i in range(fields.count())})
        assert fields.count() == 4 and len(tops) == (1 if width == 1920 else 2), tops
        # "no Garmin exercise" opens the line at the match search, filled with the name
        mark = rows(builder).nth(2).locator(".sx-nomatch")
        mark.click()
        q = builder.locator(".sx-match-q")
        wait_for(lambda: p.page.evaluate("document.activeElement.classList.contains('sx-match-q')"), "the search focused")
        assert q.input_value() == "Dead bug"
        rows(builder).nth(2).locator(".sx-nomatch").click()                     # again: the line stays open
        assert builder.locator('[data-role="line-editor"]').count() == 1
        q.fill("plank")
        wait_for(lambda: "Side Plank" in builder.locator(".sx-results").inner_text(), "the search")
        q.press("Enter")
        wait_for(lambda: exercises(server)["Dead bug"]["garmin"], "the match saved")
        wait_for(lambda: p.page.evaluate("document.activeElement.getAttribute('aria-label')") == "Sets", "back to the sets")
        # the types under the builder are the chosen sport's
        types = p.page.locator(".type-grid")
        p.page.locator(".sport-switch .seg label", has_text="Strength").first.click()
        wait_for(lambda: "speed variant" not in types.inner_text() and types.locator(":scope > *").count() >= 1, "strength types")
        strength_cards = types.locator(":scope > *").count()
        p.page.locator(".sport-switch .seg label", has_text="Run").first.click()
        wait_for(lambda: "speed variant" in types.inner_text(), "running types")
        run_cards = types.locator(":scope > *").count()
        p.page.locator(".sport-switch .seg label", has_text="All").first.click()
        wait_for(lambda: types.locator(":scope > *").count() == run_cards + strength_cards, "all types")
        # quick add shows a strength example
        p.go(f"#/calendar?date={day}")
        p.page.wait_for_selector(f'.fc-event[data-entry="{sid}"]')
        editor = open_day(p, sid)
        quick = p.page.locator("dialog .quick-add")
        assert "Strength A 0:45" in quick.locator("input").get_attribute("placeholder")
        assert "Strength A 0:45" in quick.inner_text() and "km" not in quick.inner_text()
        quick.locator("input").press_sequentially("Strength")
        p.page.wait_for_timeout(700)
        assert "Strength A 0:45" in quick.inner_text() and "km" not in quick.locator("p").first.inner_text()
        clean(p)
    finally:
        p.close()
