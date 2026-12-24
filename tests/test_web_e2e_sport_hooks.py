"""WP17 M1b: what a sport's own file can give the screens (web/sports/index.js), proved with a made-up one,
``tests/fixtures/lines_sport.js``, served to the page beside running's: web/sports/modules.js is answered with a list that
holds both. Its server half is ``LinesSport``: no size to give, a round holds its lines, no target, no Fill. Skipped like
tests/test_web_e2e.py when Playwright, Chromium or uvicorn are missing.

Checked: lines that read as text and open one at a time, in the builder and the day editor; rounds; several lines added at
once; fields changed together from an answer that comes later; the workout's own fields kept by a save, a copy and the
template; the shared controls it doesn't have; the estimate as placeholder and as the size of a session; its data, read
again when the plan changes; its line in the preview; its sections of the Profile and the Settings.
"""
import json
import shutil
from pathlib import Path

import pytest

pytest.importorskip("playwright.sync_api", reason="Playwright is not installed (test-only)")
pytest.importorskip("uvicorn", reason="uvicorn is not installed")

import fake_sport  # noqa: E402
from alex.model import WorkoutTemplate  # noqa: E402
from alex.model import WorkoutType  # noqa: E402
from test_web_e2e import Page, Server  # noqa: E402
from test_web_e2e_calendar import _PUMP, free_days, wait_for  # noqa: E402
from test_web_e2e_sports import NOW, WIDTHS, enable_fake, open_day, pick_workout, sessions_of, shot, workouts_of  # noqa: E402

ROOT = Path(__file__).resolve().parents[1]
LINES_JS = (ROOT / "tests" / "fixtures" / "lines_sport.js").read_text(encoding="utf-8")
MODULES_JS = ('import { run } from "./run.js";\nimport { lines } from "./lines.js";\n'
              "export const SPORT_MODULES = [run, lines];\n")
WORDS = {"test.add_round": "+ Round", "test.round": "Round", "test.rounds": "Rounds", "test.in_round": "in {name}"}


class LinesSport(fake_sport.RoundSport):
    """What strength looks like from the screens."""

    def end_kinds(self):
        return ("Time", "Lap button")

    def fill_use(self):
        return "none"

    def target_kinds(self):
        return ("None",)

    def new_workout_default(self):
        return WorkoutTemplate(type=None, name_pattern="", description="", halfway=False, blocks=[])

    def default_types(self):
        return [WorkoutType(key="fake_day", name="Fake day", sport="fake", color="#112233", quality=False)]

    def own_name(self, workout, extras):
        return workout.name + extras

    def event_lines(self, day):
        return ["a line"]


@pytest.fixture
def server(tmp_path, template_folder, monkeypatch):
    fake_sport.install(monkeypatch, LinesSport())
    folder = tmp_path / "data"
    shutil.copytree(template_folder, folder)
    srv = Server(folder, tmp_path / "cfg", clock=lambda: NOW)
    enable_fake(srv)
    yield srv
    srv.stop()


def add_lines_workout(server, **kw):
    body = {"id": "", "name": "Gym", "sport": "fake", "type": "fake_day", "name_pattern": "", "description": "", "halfway": False,
            "blocks": [{"id": "b1", "kind": "drill", "reps": 10, "note": "Squat"},
                       {"id": "b2", "kind": "repeat", "reps": 3, "blocks": [{"id": "b3", "kind": "drill", "reps": 8, "note": "Row"}]}], **kw}
    r = server.call("POST", "/api/workouts", body)
    assert r.status_code == 201, r.text
    return r.json()


def open_page(browser, server, hash_, ready, width=1920):
    """A page whose screens have the made-up sport's file (the page is loaded again once the routes are in place)."""
    p = Page(browser, server, width=width, height=1500, now=NOW.isoformat())
    _PUMP[:] = [p]
    js = "text/javascript"
    p.ctx.route("**/sports/modules.js", lambda r: r.fulfill(body=MODULES_JS, content_type=js))
    p.ctx.route("**/sports/lines.js", lambda r: r.fulfill(body=LINES_JS, content_type=js))
    en = json.loads((ROOT / "web" / "i18n" / "en.json").read_text(encoding="utf-8"))
    p.ctx.route("**/i18n/en.json*", lambda r: r.fulfill(body=json.dumps({**en, **WORDS}), content_type="application/json"))
    p.page.goto("about:blank")                             # another hash of the same page wouldn't load it again
    p.page.goto(server.base + "/" + hash_)
    p.page.wait_for_selector("html[data-ready='1']", timeout=20000)
    p.page.wait_for_selector(ready, timeout=20000)
    return p


def texts(rows):
    return [x.strip() for x in rows.locator(".row-toggle").all_inner_texts()]


@pytest.mark.parametrize("width", WIDTHS)
def test_a_sport_builds_its_workout_its_own_way(browser, server, width):
    p = open_page(browser, server, "#/workouts", ".library-list .lib-item", width)
    try:
        p.page.locator('[data-role="sport-switch"] label:has(input[value="fake"])').first.click()
        p.page.locator('button[data-action="new"]').click()
        p.page.wait_for_selector('.wo-builder [data-action="add-line"]')
        builder = p.page.locator(".wo-builder")
        # no pattern, no fill, no halfway, no target or default zone, and its own add row
        assert builder.locator('[data-field="name_pattern"], [data-field="fill_min_km"], .target-field').count() == 0
        assert "Halfway" not in builder.inner_text() and "zone" not in builder.inner_text()
        assert builder.locator(".add-row button").all_inner_texts() == ["+ Line", "+ Round", "Paste lines"]
        builder.locator('[data-field="name"] input').fill("Gym")
        # one line: added open; a pick of a later answer sets two fields; the text follows
        builder.locator('[data-action="add-line"]').click()
        assert builder.locator('[data-role="line-editor"]').count() == 1
        builder.locator('input[aria-label="Line name"]').fill("easy")
        builder.locator('[data-pick="Fake easy"]').click()
        assert texts(builder) == ["Fake easy 3 x 15"]
        assert builder.locator('input[aria-label="Amount"]').input_value() == "15"
        # several at once: none opens, and each has its own id
        builder.locator('[data-action="paste-lines"]').click()
        assert texts(builder) == ["Fake easy 3 x 15", "Press 3 x 10 (new)", "Plank 3 x 30 (new)", "Row 3 x 10 (new)"]
        assert builder.locator('[data-role="line-editor"]').count() == 0
        # one open at a time, by the mouse or the keyboard, the focus in it
        rows = builder.locator(".row-toggle")
        rows.nth(1).click()
        rows.nth(2).press("Enter")
        assert [x.get_attribute("aria-expanded") for x in rows.all()] == ["false", "false", "true", "false"]
        assert builder.locator('[data-role="line-editor"]').count() == 1
        assert p.js("() => document.activeElement.getAttribute('aria-label')") == "Line name"
        builder.locator('input[aria-label="Amount"]').fill("45")                 # live: no blur needed
        assert texts(builder)[2] == "Plank 3 x 45 (new)"
        # a round: its words, what a new one holds, a line of its own inside, and the text of a line in a round
        builder.locator('[data-action="add-round"]').click()
        group = builder.locator(".block.group")
        assert group.locator(":scope > .blockline .kind").inner_text().lower() == "round"
        assert group.locator(":scope > .blockline .summary").inner_text() == "3 rounds of Gym"
        assert texts(group) == ["Squat 10 (new)", "Row 8 (new)"]
        group.locator('[data-action="add-line"]').click()
        assert texts(group) == ["Squat 10 (new)", "Row 8 (new)", "Squat 10 (new)"]
        assert group.locator('[data-role="line-editor"]').get_attribute("data-in-round") == "true"
        assert "in 3 rounds of Gym" in builder.locator('select[aria-label="Add after"]').inner_text()
        # the workout's own fields: the estimate is the placeholder of the duration
        length = builder.locator('input[aria-label="Length"]')
        wait_for(lambda: length.get_attribute("placeholder") not in ("h:mm", None), "the estimate")
        length.fill("0:40")
        builder.locator('input[aria-label="Rest"]').fill("1:15")
        wait_for(lambda: "on the watch: " in p.page.locator(".preview-body").inner_text(), "its line in the preview")
        shot(p, f"hooks-builder-{width}")
        before = set(workouts_of(server))
        builder.locator('button[data-action="save"]').click()
        made = wait_for(lambda: [w for i, w in workouts_of(server).items() if i not in before], "the saved workout")[0]
        assert (made["duration"], made["rest"], made["name_pattern"]) == ("0:40", "1:15", "")
        ids = [b["id"] for b in made["blocks"]] + [b["id"] for b in made["blocks"][4]["blocks"]]
        assert len(ids) == len(set(ids)) == 8
        assert [(b["note"], b["reps"]) for b in made["blocks"][:4]] == [("Fake easy", 15), ("Press", 10), ("Plank", 45), ("Row", 10)]
        # a copy keeps them, and so does the template made from it
        p.page.wait_for_selector('[data-action="use-as-template"]')
        p.page.locator('button[data-action="duplicate"]').click()
        copy = wait_for(lambda: [w for i, w in workouts_of(server).items() if i not in before and i != made["id"]], "the copy")[0]
        assert (copy["duration"], copy["rest"]) == ("0:40", "1:15")
        wait_for(lambda: p.page.locator(".wo-builder h1").inner_text().startswith(copy["name"]), "the copy on screen")
        sent = []
        p.page.on("request", lambda r: sent.append(r.post_data_json) if r.method == "PUT" and "/api/workout-template/" in r.url else None)
        p.page.locator('[data-action="use-as-template"]').click()
        p.page.locator("dialog button.primary").click()
        p.page.wait_for_selector('[data-role="template-help"]')
        assert (sent[0]["duration"], sent[0]["rest"]) == ("0:40", "1:15")        # (the server's template has no place for them yet)
        assert p.errors == [], p.errors
    finally:
        p.close()


@pytest.mark.parametrize("width", WIDTHS)
def test_a_sport_edits_a_day_its_own_way(browser, server, width):
    wo = add_lines_workout(server)
    day = free_days(server, "2026-11-05", "2027-06-01")[0]
    p = open_page(browser, server, f"#/calendar?date={day}", ".fc-daygrid-day", width)
    try:
        editor = open_day(p, date=day)
        phase = editor.locator("[data-field='strength']")
        assert phase.is_visible()
        pick_workout(editor, "Gym")
        wait_for(lambda: editor.locator(".row-toggle").count() == 2, "its lines")
        assert not phase.is_visible() and not editor.locator("[data-field='halfway']").is_visible()
        assert texts(editor) == ["Squat 3 x 10 (new)", "Row 8 (new)"]
        duration = editor.locator("[data-field='duration'] input")
        assert duration.input_value() == "" and duration.get_attribute("placeholder") not in ("h:mm", None)
        # only what a day may change; the library's value is the placeholder, and comes back when the field is emptied
        editor.locator(".row-toggle").first.click()
        amount = editor.locator('input[aria-label="Amount"]')
        assert editor.locator('input[aria-label="Line name"]').count() == 0
        assert (amount.input_value(), amount.get_attribute("placeholder")) == ("", "10")
        amount.fill("12")
        assert texts(editor)[0] == "Squat 3 x 12 (new)"
        amount.fill("")
        assert texts(editor)[0] == "Squat 3 x 10 (new)"
        amount.fill("12")
        editor.locator(".row-toggle").nth(1).click()                            # the first closes with what was typed
        assert texts(editor)[0] == "Squat 3 x 12 (new)" and amount.count() == 1
        assert editor.locator('[data-role="line-editor"]').get_attribute("data-in-round") == "true"
        assert editor.locator(".add-row button").all_inner_texts() == ["+ Line", "+ Round", "Paste lines"]
        editor.locator('[data-action="paste-lines"]').click()
        wait_for(lambda: editor.locator(".row-toggle").count() == 5, "the pasted lines")
        assert "on the watch: " in p.page.locator("dialog .preview-body").inner_text()
        shot(p, f"hooks-day-{width}")
        before = set(sessions_of(server))
        p.page.locator("dialog button[data-action='save']").click()
        made = wait_for(lambda: [e for i, e in sessions_of(server).items() if i not in before], "the session")[0]
        assert (made["sport"], made["workout"], made.get("km"), made.get("duration")) == ("fake", wo["id"], None, None)
        assert {k: {f: x for f, x in v.items() if x is not None} for k, v in made["overrides"].items()} == {"b1": {"reps": 12}}
        assert [a["block"]["note"] for a in made["added"]] == ["Press", "Plank", "Row"]
        # a session with no typed size shows the server's own estimate (duration_s of the calendar's row)
        chip = p.page.locator(f'.fc-event[data-entry="{made["id"]}"]')
        wait_for(lambda: chip.count() == 1, "the chip")
        assert chip.locator(".km").inner_text().endswith("min") and "·  ·" not in chip.get_attribute("title")
        assert p.errors == [], p.errors
    finally:
        p.close()


def test_a_sports_data_is_read_once_and_again_when_the_plan_changes(browser, server):
    wo = add_lines_workout(server)
    p = open_page(browser, server, f"#/workouts/{wo['id']}", ".wo-builder .row-toggle")
    try:
        builder = p.page.locator(".wo-builder")
        assert texts(builder)[0] == "Squat 3 x 10 (new)"
        builder.locator(".row-toggle").first.click()
        builder.locator('input[aria-label="Amount"]').fill("11")
        # the page saves a zone named like the line: the text follows, and what is typed stays where it is
        p.js("""async () => { const api = (await import('/api.js'));
            await api.post('/api/zones', { key: 'fake_squat', name: 'Squat', sport: 'fake', hr: { basis: 'max', low_pct: 60, high_pct: 70 } }); }""")
        wait_for(lambda: texts(builder)[0] == "Squat 3 x 11", "the data read again")
        assert builder.locator('input[aria-label="Amount"]').input_value() == "11"
        assert p.errors == [], p.errors
    finally:
        p.close()


def test_a_sports_own_sections_of_the_profile_and_the_settings(browser, server):
    p = open_page(browser, server, "#/profile?tab=fake", "[data-sport-panel='fake']")
    try:
        panel = p.page.locator("[data-sport-panel='fake']")
        assert panel.locator("h2").inner_text() == "Round" and "Names: Fake easy" in panel.inner_text()
        p.go("#/profile?tab=run")
        wait_for(lambda: p.page.locator("#profile-form").inner_text().count("Easy") >= 1, "running's paces are still there")
        p.go("#/settings")
        p.page.locator("[data-action='save-rest']").click()
        wait_for(lambda: server.call("GET", "/api/settings").json().get("rest_between_sets") == "1:30", "the setting")
        # the sport switched off: its section goes, without a reload
        p.go("#/profile?tab=fake")
        p.page.wait_for_selector("[data-sport-panel='fake']")
        p.js("""async () => { const api = (await import('/api.js')); const x = await api.get('/api/profile');
            await api.put('/api/profile', { ...x, sports: ['run'] }); }""")
        wait_for(lambda: p.page.locator("[data-sport-panel]").count() == 0, "the section gone")
        assert p.errors == [], p.errors
    finally:
        p.close()


def test_find_and_replace_offers_what_the_found_sport_has(browser, server):
    wo = add_lines_workout(server)
    p = open_page(browser, server, "#/calendar", ".fc-daygrid-day")
    try:
        p.js("async () => { (await import('/views/find-replace.js')).openFindReplaceDialog({}); }")
        dialog = p.page.locator("dialog .find-replace")
        dialog.wait_for()
        fields = ["find.set", "find.reps", "change.set", "change.reps", "change.unit", "change.halfway", "change.strength"]
        shown = lambda: [f for f in fields if dialog.locator(f"[data-field='{f}']").is_visible()]  # noqa: E731
        assert shown() == fields                                                 # nothing found yet: what any sport has
        find = dialog.locator("[data-field='find.workout'] select")
        change = dialog.locator("[data-field='change.workout'] select")
        dialog.locator("[data-field='change.halfway'] select").select_option(index=1)
        find.select_option(label=wo["name"])
        assert shown() == []
        assert [x.strip() for x in change.locator("option").all_inner_texts()][1:] == [wo["name"]]
        assert dialog.locator("[data-field='change.halfway'] select").input_value() == "0"      # nothing hidden is sent
        find.select_option(label=workouts_of(server)["wo_vo2"]["name"])
        assert shown() == fields and wo["name"] not in change.inner_text()
        assert p.errors == [], p.errors
    finally:
        p.close()
