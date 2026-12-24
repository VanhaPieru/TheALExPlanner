"""WP17 M6 (docs/sports/README.md#the-sport-module): what the screens can do for a sport told in metres whose lines are
typed, proved with a made-up one, ``tests/fixtures/pool_sport.js``, served to the page as in
tests/test_web_e2e_sport_hooks.py. Its server half is ``PoolLines``: ``PoolSport`` of tests/test_wp17_swim_core.py with
a small reader of typed lines. Garmin is the in-memory fake. Skipped like tests/test_web_e2e.py when Playwright,
Chromium or uvicorn are missing.

Checked, at 1920 and 960 px: the shared add box, the zone it offers to add, a round, the keys of an open line and the
Paste lines panel (C17); a zone's pace from the CSS and its effort in the table and the editor (C6); a session that stays
in the app: no Garmin mark, one line on Sync (C10); the week column, This week, the chart and the printed sheet in metres
(C12); the size a day may have by workout (C16); the headline of a done session (C18). Set ALEX_SCREENSHOTS=<folder> to
save pictures.
"""
import json
import re
import shutil
from pathlib import Path

import pytest

pytest.importorskip("playwright.sync_api", reason="Playwright is not installed (test-only)")
pytest.importorskip("uvicorn", reason="uvicorn is not installed")
from playwright.sync_api import expect  # noqa: E402

import fake_sport  # noqa: E402
import fakes  # noqa: E402
from test_web_e2e import Page, Server  # noqa: E402
from test_web_e2e_calendar import _PUMP, wait_for  # noqa: E402
from test_web_e2e_sports import NOW, WIDTHS, enable_fake, open_day, pick_workout, sessions_of, shot, workouts_of  # noqa: E402
from test_wp17_swim_core import PoolSport, open_water, workout  # noqa: E402

from alex import garmin as G  # noqa: E402
from alex import garmin_sync as GS  # noqa: E402
from alex import model as M  # noqa: E402

FakeGarmin = fakes.FakeGarmin
ROOT = Path(__file__).resolve().parents[1]
POOL_JS = (ROOT / "tests" / "fixtures" / "pool_sport.js").read_text(encoding="utf-8")
MODULES_JS = ('import { run } from "./run.js";\nimport { pool } from "./pool.js";\n'
              "export const SPORT_MODULES = [run, pool];\n")
WORDS = {"test.line_placeholder": "+ Line: 4x100 easy, then Enter", "test.line": "Add a line", "test.line_in": "+ Line in this round",
         "test.unread": "Not read. Write a length: 400.", "test.paste_help": "One line each.", "test.length": "Length", "test.zones": "Pool zones",
         "test.plan_only.one": "{count} lake session stays here", "test.plan_only.other": "{count} lake sessions stay here"}
LINE = re.compile(r"(?:(\d+)x)?(\d+)(?:\s+(.+))?")


class PoolLines(PoolSport):
    """``4x100 easy``, ``100 css+5``; "Main set:" says what the lines under it are."""

    def new_workout_default(self):
        return M.WorkoutTemplate(type=None, name_pattern="", description="", halfway=False, blocks=[])

    def read_lines(self, text, ws, pool=None, lang="en"):
        return [self.read_line(line.strip(), ws) for line in text.splitlines() if line.strip()]

    @staticmethod
    def read_line(line, ws):
        row = {"text": line, "read": True, "blocks": [], "messages": [], "zone": None}
        if line.endswith(":"):
            return row
        m = LINE.fullmatch(line)
        if not m:
            return {**row, "read": False}
        reps, length, name = m.groups()
        zones = {z.name.lower(): z for z in ws.zones if z.sport == "fake"}
        zone = zones.get((name or "").lower())
        css = re.fullmatch(r"css\+(\d+)", (name or "").lower())
        if name and zone is None and css:
            new = M.Zone(key=f"fake_css_{css[1]}", name=f"CSS+{css[1]}", sport="fake", css=M.CssSpec(int(css[1])))
            return {**row, "read": False, "messages": [f"no zone is CSS + {css[1]} s"], "zone": new}
        if name and zone is None:
            return {**row, "read": False, "messages": [f"not understood: {name}"]}
        return {**row, "blocks": [M.Block(kind="swim", reps=int(reps) if reps else None, length=float(length), target=zone and zone.key)]}


@pytest.fixture
def server(tmp_path, template_folder, monkeypatch):
    fakes.install()
    FakeGarmin.reset()
    GS.reset()
    monkeypatch.setattr(G, "PAUSE", 0)
    tokens = tmp_path / "tokens"
    tokens.mkdir()
    (tokens / GS.TOKEN_FILE).write_text("{}", encoding="utf-8")
    monkeypatch.setenv(GS.TOKENSTORE_ENV, str(tokens))
    fake_sport.install(monkeypatch, PoolLines())
    folder = tmp_path / "data"
    shutil.copytree(template_folder, folder)
    srv = Server(folder, tmp_path / "cfg", clock=lambda: NOW)
    enable_fake(srv)
    set_css(srv, "1:40")
    yield srv
    srv.stop()
    FakeGarmin.reset()
    GS.reset()


def ok(r, status=(200, 201)):
    assert r.status_code in status, r.text
    return r.json()


def set_css(server, css, sports=("run", "fake")):
    profile = ok(server.call("GET", "/api/profile"))
    ok(server.call("PUT", "/api/profile", {**profile, "sports": list(sports), "swim": {"css": css} if css else {}}))        # {} clears it


def zone(server, key):
    return next(r["zone"] for r in ok(server.call("GET", "/api/zones")) if r["zone"]["key"] == key)


def add_workouts(server):
    """A 500 m pool workout and one for the lake."""
    for w in (workout(), open_water(duration="0:45")):
        ok(server.call("POST", "/api/workouts", M.to_dict(w)))


def add(server, wid, date, **kw):
    return ok(server.call("POST", "/api/calendar", {"id": "", "date": date, "sport": "fake", "workout": wid, "overrides": {}, "removed": [],
                                                    "added": [], **kw}))["id"]


def alone(server):
    """The made-up sport is the only one: running's sessions from today on are gone first."""
    for e in ok(server.call("GET", "/api/calendar")):
        if not e["frozen"] and e["sport"] == "run":
            assert server.call("DELETE", f"/api/calendar/{e['id']}").status_code in (200, 204)
    set_css(server, "1:40", ("fake",))


def open_page(browser, server, hash_, ready, width=1920):
    p = Page(browser, server, width=width, height=1500, now=NOW.isoformat())
    _PUMP[:] = [p]
    js = "text/javascript"
    p.ctx.route("**/sports/modules.js", lambda r: r.fulfill(body=MODULES_JS, content_type=js))
    p.ctx.route("**/sports/pool.js", lambda r: r.fulfill(body=POOL_JS, content_type=js))
    en = json.loads((ROOT / "web" / "i18n" / "en.json").read_text(encoding="utf-8"))
    p.ctx.route("**/i18n/en.json*", lambda r: r.fulfill(body=json.dumps({**en, **WORDS}), content_type="application/json"))
    p.page.goto("about:blank")                             # another hash of the same page wouldn't load it again
    p.page.goto(server.base + "/" + hash_)
    p.page.wait_for_selector("html[data-ready='1']", timeout=20000)
    p.page.wait_for_selector(ready, timeout=20000)
    return p


def texts(rows):
    return [x.strip() for x in rows.locator(".row-toggle").all_inner_texts()]


def shows(builder, *lines):
    try:
        wait_for(lambda: texts(builder) == list(lines), "the lines")
    except AssertionError:
        assert texts(builder) == list(lines)


# ----------------------------------------------------------------------------- C17: typed and pasted lines
@pytest.mark.parametrize("width", WIDTHS)
def test_lines_are_typed_one_after_the_other(browser, server, width):
    p = open_page(browser, server, "#/workouts", ".library-list .lib-item", width)
    try:
        p.page.locator('[data-role="sport-switch"] label:has(input[value="fake"])').first.click()
        p.page.locator('button[data-action="new"]').click()
        builder = p.page.locator(".wo-builder")
        box = builder.locator('input[data-action="add-line"]')
        expect(box).to_have_attribute("placeholder", WORDS["test.line_placeholder"])
        expect(box).to_have_attribute("aria-label", "Add a line")
        builder.locator('[data-field="name"] input').fill("Pool A")
        box.click()
        p.page.keyboard.type("400 easy")
        p.page.keyboard.press("Enter")
        shows(builder, "400 m fake_easy")
        assert builder.locator('[data-role="line-editor"]').count() == 0        # nothing opens: the next line is typed
        p.page.keyboard.type("4x100 hard")
        p.page.keyboard.press("Enter")
        shows(builder, "400 m fake_easy", "4 x 100 m fake_hard")
        # what isn't understood stays in the box, with why; a line that only says what the next ones are too
        for text, why in (("100 zigzag", "not understood: zigzag"), ("hello", WORDS["test.unread"]), ("Main set:", "This line only says what the lines under it are.")):
            box.fill(text)
            box.press("Enter")
            expect(builder.locator(".sx-addbox .field-issues")).to_contain_text(why)
            expect(box).to_have_value(text)
        # a zone the athlete doesn't have: the box offers it, then reads the line again
        box.fill("100 css+7")
        box.press("Enter")
        offer = builder.locator('[data-action="take-offer"]')
        expect(offer).to_have_text("Add the zone “CSS+7”")
        expect(builder.locator(".sx-addbox .field-issues")).to_contain_text("no zone is CSS + 7 s")
        shot(p, f"typed-offer-{width}")
        offer.click()
        shows(builder, "400 m fake_easy", "4 x 100 m fake_hard", "100 m fake_css_7")
        assert zone(server, "fake_css_7")["css"] == {"offset_s": 7}
        expect(box).to_have_value("")
        expect(offer).to_have_count(0)
        # an open line: Enter goes back to the box, Esc to the line
        builder.locator(".row-toggle").first.click()
        length = builder.locator('input[aria-label="Length"]')
        length.fill("300")
        length.press("Enter")
        expect(length).to_have_count(0)
        expect(box).to_be_focused()
        assert texts(builder)[0] == "300 m fake_easy"
        builder.locator(".row-toggle").first.click()
        length.press("Escape")
        expect(length).to_have_count(0)
        expect(builder.locator(".row-toggle").first).to_be_focused()
        # a round has a box of its own; a line still in the box is part of what is saved
        builder.locator('[data-action="add-round"]').click()
        inside = builder.locator('input[data-action="add-line-in"]').first
        inside.fill("25 hard")
        inside.press("Enter")
        wait_for(lambda: "25 m fake_hard" in texts(builder), "the line in the round")
        box.fill("200")
        before = set(workouts_of(server))
        builder.locator('button[data-action="save"]').click()
        made = wait_for(lambda: [w for i, w in workouts_of(server).items() if i not in before], "the saved workout")[0]
        kinds = [(b["kind"], b.get("length")) for b in made["blocks"]]
        assert kinds == [("swim", 300), ("swim", 100), ("swim", 100), ("repeat", None), ("swim", 200)]
        assert [b["length"] for b in made["blocks"][3]["blocks"]] == [50, 25]
        p.no_sideways_scroll()
        assert p.errors == [], p.errors
    finally:
        p.close()


@pytest.mark.parametrize("width", WIDTHS)
def test_pasted_lines_go_in_and_the_others_stay(browser, server, width):
    p = open_page(browser, server, "#/workouts", ".library-list .lib-item", width)
    try:
        p.page.locator('[data-role="sport-switch"] label:has(input[value="fake"])').first.click()
        p.page.locator('button[data-action="new"]').click()
        builder = p.page.locator(".wo-builder")
        builder.locator('[data-action="paste-lines"]').click()
        area = builder.locator(".sx-paste textarea")
        expect(area).to_be_focused()
        add_ = builder.locator('[data-action="paste-add"]')
        area.fill("Warm-up:\n400 easy\nMain set:\n4x100 css+9\n50 zigzag\n200")
        expect(add_).to_have_text("Add 2 lines")                              # what only names the others isn't counted
        rows = builder.locator(".sx-pasted li")
        expect(rows).to_have_count(6)
        expect(rows.nth(4)).to_contain_text("not understood: zigzag")
        shot(p, f"typed-paste-{width}")
        rows.nth(3).locator('[data-action="take-offer"]').click()
        expect(add_).to_have_text("Add 3 lines")
        add_.click()
        shows(builder, "400 m fake_easy", "4 x 100 m fake_css_9", "200 m")
        expect(area).to_have_value("Main set:\n50 zigzag")                    # with the line that says what it is
        # a save stops at what is left; Cancel is the only way to drop it
        builder.locator('[data-field="name"] input').fill("Pool B")
        builder.locator('button[data-action="save"]').click()
        expect(builder.locator(".sx-paste .field-issues")).to_contain_text("These lines aren't in the workout yet")
        area.press("Escape")
        expect(area).to_be_visible()
        builder.locator('[data-action="paste-cancel"]').click()
        expect(area).to_have_count(0)
        expect(builder.locator('[data-action="paste-lines"]')).to_be_focused()
        p.no_sideways_scroll()
        assert p.errors == [], p.errors
    finally:
        p.close()


# ----------------------------------------------------------------------------- C6: zones by CSS or effort
@pytest.mark.parametrize("width", WIDTHS)
def test_a_zone_by_pace_from_the_css_or_by_effort(browser, server, width):
    p = open_page(browser, server, "#/profile?tab=fake", ".zones-table tbody tr", width)
    try:
        table = p.page.locator(".zones-table")
        if width > 1000:
            assert [x.strip() for x in table.locator("thead th").all_inner_texts()] == ["Name", "Pace from the CSS", "Effort", "Sent to Garmin", "Used by", ""]
        css = table.locator('tr[data-zone="fake_css"]')
        expect(css.locator('[data-def="css"]')).to_contain_text("CSS")
        expect(css.locator('[data-def="css"]')).to_contain_text("1:38–1:42 /100 m")
        expect(css.locator("[data-sent]")).to_have_text("1:38–1:42 /100 m")
        expect(css.locator("[data-sent]")).to_have_attribute("title", re.compile("profile default"))
        expect(table.locator('tr[data-zone="fake_easy"] [data-def="effort"]')).to_have_text("easy")
        expect(table.locator('tr[data-zone="fake_easy"] [data-sent]')).to_have_text("effort: easy")
        assert "FTP" not in p.page.locator("#zones").inner_text()
        shot(p, f"pool-zones-{width}")
        # the editor: seconds from the CSS, an effort, which one is sent
        css.locator('[data-action="edit-zone"]').click()
        form = p.page.locator('#zone-editor [data-role="zone-form"]')
        offset = form.locator('[data-field="css.offset_s"] input')
        expect(offset).to_have_value("0")
        assert form.locator('[data-field="assumed_pace"], [data-block="hr"], [data-block="pace"]').count() == 0
        strip = p.page.locator('#zone-editor [data-role="strip"]')
        offset.fill("5")
        expect(strip).to_contain_text("Pace: CSS +5 s = 1:43–1:47 /100 m")
        expect(strip).to_contain_text("Effort: —")
        form.locator('[data-action="add-effort"]').click()
        word = form.locator('[data-field="effort"] select')
        assert word.evaluate("el => el.options[el.selectedIndex].text") == "moderate"
        assert word.locator("option").count() == 8
        word.select_option(label="very hard")
        form.locator('[data-field="mode"] select').select_option(label="Effort")
        expect(strip).to_contain_text("Effort: very hard")
        shot(p, f"pool-zone-editor-{width}")
        form.locator('[data-action="save-zone"]').click()
        stored = lambda: zone(server, "fake_css")  # noqa: E731
        wait_for(lambda: stored().get("css") == {"offset_s": 5}, "the zone saved")
        assert (stored()["effort"], stored()["mode"]) == ("very_hard", "effort")
        p.page.reload()                                                       # the editor of what was saved
        expect(form.locator('[data-action="remove-effort"]')).to_be_visible()
        expect(offset).to_have_value("5")
        # out of the limits, or no number: said beside the field, and nothing is saved
        offset.fill("90")
        offset.blur()
        expect(form.locator('[data-field="css.offset_s"] .field-issues')).not_to_be_empty()
        form.locator('[data-action="save-zone"]').click()
        assert stored()["css"] == {"offset_s": 5}
        # the definition taken away, its mode with it
        form.locator('[data-action="remove-effort"]').click()
        offset.fill("5")
        form.locator('[data-action="save-zone"]').click()
        wait_for(lambda: not stored().get("effort"), "the effort gone")
        assert not stored().get("mode")
        p.no_sideways_scroll()
        assert p.errors == [], p.errors
    finally:
        p.close()


def test_a_zone_says_what_it_lacks_and_which_ones_look_alike(browser, server):
    ok(server.call("POST", "/api/zones", {"key": "fake_two", "name": "Two", "sport": "fake", "css": {"offset_s": 0}, "effort": "hard"}))
    ok(server.call("POST", "/api/zones", {"key": "fake_three", "name": "Three", "sport": "fake", "effort": "easy"}))
    set_css(server, None)
    p = open_page(browser, server, "#/profile?tab=fake", ".zones-table tbody tr")
    try:
        cell = lambda key, d: p.page.locator(f'.zones-table tr[data-zone="{key}"] [data-def="{d}"]')  # noqa: E731
        expect(cell("fake_css", "css")).to_contain_text("no target without a CSS")
        expect(cell("fake_two", "css")).to_contain_text("needs a CSS")
        p.page.locator('[data-role="zone-show"] label:has(input[value="dupes"])').click()
        expect(p.page.locator(".zones-table tbody tr")).to_have_count(4)
        alike = {r.get_attribute("data-zone"): r.locator("[data-dupe-of]").get_attribute("data-dupe-of") for r in p.page.locator(".zones-table tbody tr").all()}
        assert alike == {"fake_css": "fake_two", "fake_two": "fake_css", "fake_easy": "fake_three", "fake_three": "fake_easy"}
        assert "the same seconds from the CSS" in p.page.locator('tr[data-zone="fake_css"] [data-role="dupe"]').get_attribute("title")
        assert p.errors == [], p.errors
    finally:
        p.close()


# ----------------------------------------------------------------------------- C10: a session that stays in the app
@pytest.mark.parametrize("width", WIDTHS)
def test_a_session_that_stays_in_the_app_has_no_garmin_mark(browser, server, width):
    add_workouts(server)
    pool_, lake = add(server, "wo_pool", "2026-11-04"), add(server, "wo_open", "2026-11-04")
    p = open_page(browser, server, "#/calendar?date=2026-11-04", f'.fc-event[data-entry="{lake}"]', width)
    try:
        chip = lambda sid: p.page.locator(f'.fc-event[data-entry="{sid}"]')  # noqa: E731
        expect(chip(pool_)).to_have_class(re.compile(r"\bdirty\b"), timeout=20000)
        assert "dirty" not in chip(lake).get_attribute("class") and "not on Garmin" not in chip(lake).get_attribute("title")
        today = p.page.locator('[data-role="this-week"]')
        expect(today.locator(f'.tw-workout[data-entry="{pool_}"] [data-role="not-on-garmin"]')).to_have_count(1)
        expect(today.locator(f'.tw-workout[data-entry="{lake}"]')).to_have_count(1)
        expect(today.locator(f'.tw-workout[data-entry="{lake}"] [data-role="not-on-garmin"]')).to_have_count(0)
        expect(today.locator(f'.tw-session[data-entry="{pool_}"] .dirty')).to_have_count(1)
        expect(today.locator(f'.tw-session[data-entry="{lake}"] .dirty')).to_have_count(0)
        # Sync says it once, in the sport's words
        p.go("#/sync")
        p.page.click('[data-role="dry-run"]')
        result = p.page.locator('[data-role="dry-run-result"]')
        expect(result.locator('[data-role="plan-only"]')).to_have_text("1 lake session stays here", timeout=20000)
        assert "Lake" not in result.locator("tbody").inner_text()
        assert FakeGarmin.W == {}
        shot(p, f"pool-sync-{width}")
        p.no_sideways_scroll()
        assert p.errors == [], p.errors
    finally:
        p.close()


# ----------------------------------------------------------------------------- C12: weeks in metres
@pytest.mark.parametrize("only", [False, True], ids=["with-run", "alone"])
@pytest.mark.parametrize("width", WIDTHS)
def test_the_weeks_are_told_in_metres(browser, server, width, only):
    add_workouts(server)
    if only:
        alone(server)
    for day in ("2026-11-05", "2026-11-06", "2026-11-12"):
        add(server, "wo_pool", day)
    p = open_page(browser, server, "#/calendar?date=2026-11-04", ".week-cell .wk-sport[data-sport='fake']", width)
    try:
        cell = p.page.locator('.week-cell .wk-sport[data-sport="fake"]')
        expect(cell.first.locator(".wk-km")).to_have_text("1000 m")
        expect(cell.first.locator(".wk-n")).to_have_text("2×")
        assert "1000 m · 2 sessions" in cell.first.get_attribute("title")
        head = p.page.locator('[data-role="this-week"] .tw-sport[data-sport="fake"]')
        expect(head).to_contain_text("2 sessions · 1000 m")
        # the chart: metres on the axis, in the bars' texts and in the table
        chart = p.page.locator(".vol-chart")
        if not only:
            chart.locator('.sport-switch label:has(input[value="fake"])').click()
        bar = chart.locator('.vol-bar[data-week="2026-11-02"]')
        expect(bar).to_have_attribute("data-km", "1000")
        assert "1000 m · 2 sessions" in bar.get_attribute("aria-label") and "km" not in bar.get_attribute("aria-label")
        expect(chart.locator(".vol-legend")).to_contain_text("m per week")
        expect(chart.locator(".vol-axis span").last).to_have_text("1,000")
        assert "1500 m over" in chart.locator('[data-role="readout"]').inner_text()
        chart.locator("details summary").click()
        assert chart.locator('tr[data-week="2026-11-02"] td.num').first.inner_text() == "1000"
        shot(p, f"pool-week-{'alone-' if only else ''}{width}")
        # paper: the week's metres; the header's only when the chosen dates hold the whole of its weeks
        sheet = """async ([from, to]) => { const s = await (await import('/views/print-plan.js')).sheetFor(from, to,
            { title: 'T', notes: true, totals: true, paper: 'a4', orientation: 'landscape' });
            return [s.querySelector('.ps-range').textContent, s.querySelector('.ps-wsport[data-sport=fake]').textContent]; }"""
        whole, week = p.js(sheet, ["2026-11-02", "2026-11-15"])
        assert "1500 m, 3 sessions" in whole and "1000 m · 2×" in week
        part, _ = p.js(sheet, ["2026-11-06", "2026-11-15"])
        assert "2 sessions" in part and " m," not in part and "min, 2 sessions" in part
        p.no_sideways_scroll()
        assert p.errors == [], p.errors
    finally:
        p.close()


# ----------------------------------------------------------------------------- C16: the size a day may have
def test_only_a_workout_without_lines_takes_a_duration(browser, server):
    add_workouts(server)
    p = open_page(browser, server, "#/calendar?date=2026-11-04", ".fc-daygrid-day")
    try:
        editor = open_day(p, date="2026-11-05")
        pick_workout(editor, "Pool")
        size = editor.locator("[data-field='duration'], [data-field='km']")
        wait_for(lambda: not any(x.is_visible() for x in size.all()), "no size for a pool workout")
        pick_workout(editor, "Lake")
        duration = editor.locator("[data-field='duration'] input")
        expect(duration).to_be_visible()
        assert not editor.locator("[data-field='km']").first.is_visible()
        duration.fill("0:50")
        before = set(sessions_of(server))
        p.page.locator("dialog button[data-action='save']").click()
        made = wait_for(lambda: [e for i, e in sessions_of(server).items() if i not in before], "the session")[0]
        assert (made["workout"], made["duration"]) == ("wo_open", "0:50")
        assert p.errors == [], p.errors
    finally:
        p.close()


# ----------------------------------------------------------------------------- C18: what a done session says
@pytest.mark.parametrize("only", [False, True], ids=["with-run", "alone"])
def test_a_done_session_says_its_metres(browser, server, only):
    add_workouts(server)
    if only:
        alone(server)
    sid = add(server, "wo_pool", "2026-11-02")
    FakeGarmin.add_activity("2026-11-02", 0.4572, 11, type="fake_training", activityName="Morning swim")
    FakeGarmin.add_activity("2026-11-03", 1.5, 32, type="fake_training", activityName="Evening swim")
    ok(server.call("POST", "/api/activities/read", {"from": "2026-10-27"}))
    p = open_page(browser, server, "#/calendar?date=2026-11-04", f'.fc-event[data-entry="{sid}"]')
    try:
        chip = p.page.locator(f'.fc-event[data-entry="{sid}"]')
        expect(chip).to_have_attribute("title", re.compile(r"Done: 457 m · 11 min"))
        extra = p.page.locator(".fc-event.chip-activity.extra").filter(has_text="1500 m")
        expect(extra).to_contain_text("1500 m · 32 min")
        assert "km" not in extra.get_attribute("title")
        expect(p.page.locator('.week-cell .wk-sport[data-sport="fake"] .wk-done').first).to_have_text("1957 m done")
        expect(p.page.locator('[data-role="this-week"] .tw-sport[data-sport="fake"]')).to_contain_text("1957 m done")
        chip.click()
        done = p.page.locator('dialog[open] [data-role="done"]')
        expect(done.locator('[data-role="done-summary"]')).to_have_text("457 m · 11 min")
        done.locator('[data-action="change-link"], [data-action="link"], [data-action="change"]').first.click()
        expect(p.page.locator('[data-role="link-list"]')).to_contain_text("1500 m · 32 min")
        assert "km" not in p.page.locator('[data-role="link-list"]').inner_text()
        p.page.keyboard.press("Escape")
        assert p.errors == [], p.errors
    finally:
        p.close()
