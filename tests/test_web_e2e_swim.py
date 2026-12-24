"""WP17 M6: the swimming screens (docs/user-guide.md#strength-bike-swim), in a real browser against the fake Garmin
(tests/fakes.py).
Skipped like tests/test_web_e2e.py when Playwright, Chromium or uvicorn are missing; the server's clock and the browser's
are fixed at Nov 4, 2026. The athlete and the plan are made up (CSS 1:47 per 100 m, a 25 m pool): a new workspace, filled
through the API.

Checked, at 1920 and 960 px, French included: typing lines into a workout, a line's fields, rounds; the keys of the typed
box and unsaved work; the pool in yards and open water; the day editor, a past day; the Profile tab (CSS typed, from a
test, in yards, a dated CSS); the calendar, the week, a plan's totals, a done swim, the Sync foot line; and an athlete who
only runs sees nothing of it. No screen of a swim says km. Set ALEX_SCREENSHOTS=<folder> to save pictures.
"""
import datetime as dt
import os
import re
from pathlib import Path

import pytest

pytest.importorskip("playwright.sync_api", reason="Playwright is not installed (test-only)")
pytest.importorskip("uvicorn", reason="uvicorn is not installed")

from playwright.sync_api import expect  # noqa: E402

import fakes  # noqa: E402
from test_web_e2e import Page, Server  # noqa: E402  (the browser fixture is conftest's, one per run)
from test_web_e2e_calendar import _PUMP, wait_for  # noqa: E402

FakeGarmin = fakes.install()

from alex import garmin as G  # noqa: E402
from alex import garmin_sync as GS  # noqa: E402
from alex import garmin_tools  # noqa: E402

NOW = dt.datetime(2026, 11, 4, 9, 30, 0)
WIDTHS = [1920, 960]
ZONES = {"swim_easy": "Easy", "swim_css": "CSS", "swim_fast": "Fast"}


@pytest.fixture
def server(tmp_path, monkeypatch):
    fakes.install()
    FakeGarmin.reset()
    GS.reset()
    monkeypatch.setattr(G, "PAUSE", 0)
    tokens = tmp_path / "tokens"
    tokens.mkdir()
    (tokens / GS.TOKEN_FILE).write_text("{}", encoding="utf-8")
    monkeypatch.setenv(GS.TOKENSTORE_ENV, str(tokens))

    def fake_backup(client, out_dir, **k):
        out_dir.mkdir(parents=True, exist_ok=True)
        p = out_dir / "garmin-backup-e2e.json"
        p.write_text("{}", encoding="utf-8")
        return p
    monkeypatch.setattr(garmin_tools, "backup", fake_backup)
    folder = tmp_path / "data"
    folder.mkdir()
    srv = Server(folder, tmp_path / "cfg", clock=lambda: NOW)
    ok(srv.call("POST", "/api/setup/data-folder", {"path": str(folder), "create_workspace": True, "workspace_name": "Demo"}))
    yield srv
    srv.stop()
    FakeGarmin.reset()
    GS.reset()


def ok(r, *codes):
    assert r.status_code in (codes or (200, 201)), r.text
    return r.json()


# ----------------------------------------------------------------------------- the made-up athlete
def profile(server):
    return ok(server.call("GET", "/api/profile"))


def swimming(server, css="1:47", unit="m", sports=("run", "swim")):
    """Swimming enabled, with a CSS (None: without) and a 25 m or 25 yd pool."""
    swim = {"pool": {"length": 25, "unit": unit}, **({"css": css} if css else {})}
    ok(server.call("PUT", "/api/profile", {**profile(server), "sports": list(sports), "swim": swim}))


def line(id_, length, **kw):
    return {"id": id_, "kind": "swim", "length": length, **kw}


def rest(id_, time=None):
    return {"id": id_, "kind": "step", "type": "Rest", **({"ends": "Time", "time": time} if time else {"ends": "Lap button"})}


def workout(server, name="CSS 10x200", **kw):
    """400 easy, 10×200 CSS / 20 s, 2 rounds of 4×50 fast on 1:00, 200 easy: 3000 in the pool's unit."""
    body = {"id": "", "name": name, "sport": "swim", "type": "swim_css", "name_pattern": "{main}{extras} · {dist}",
            "description": "", "halfway": False, "blocks": [
                line("b1", 400, type="Warm-up", target="swim_easy"),
                line("b2", 200, type="Main", reps=10, target="swim_css", rest="0:20"),
                {"id": "b3", "kind": "repeat", "reps": 2, "skip_last": True,
                 "blocks": [line("b4", 50, reps=4, target="swim_fast", rest="@1:00"), rest("b5", "1:00")]},
                rest("b6"),
                line("b7", 200, type="Cool-down", target="swim_easy")], **kw}
    return ok(server.call("POST", "/api/workouts", body))


def open_water(server, name="Lake", duration="0:45"):
    return ok(server.call("POST", "/api/workouts", {
        "id": "", "name": name, "sport": "swim", "type": "swim_open_water", "name_pattern": "", "description": "Buoys",
        "halfway": False, "open_water": True, "duration": duration, "blocks": []}))


def session(server, day, wo, **kw):
    return ok(server.call("POST", "/api/calendar", {"id": "", "date": day, "sport": "swim", "workout": wo["id"], **kw}))["id"]


def saved(server, wid):
    return ok(server.call("GET", f"/api/workouts/{wid}"))


def entry(server, sid):
    return ok(server.call("GET", f"/api/calendar/{sid}"))


def library(server):
    return {w["name"]: w for w in ok(server.call("GET", "/api/workouts")) if w["sport"] == "swim"}


# ----------------------------------------------------------------------------- the page
def open_page(browser, server, hash_, ready, width, locale="en-US"):
    if locale.startswith("fr"):                          # before the page reads the workspace
        settings = ok(server.call("GET", "/api/settings"))
        ok(server.call("PUT", "/api/settings", {**settings, "language": "fr"}))
    p = Page(browser, server, width=width, height=1200, now=NOW.isoformat(), locale=locale)
    _PUMP[:] = [p]
    p.go(hash_)
    p.page.wait_for_selector(ready, timeout=20000)
    return p


def shot(p, name, full=True):
    out = os.environ.get("ALEX_SCREENSHOTS")
    if out:
        Path(out).mkdir(parents=True, exist_ok=True)
        p.page.wait_for_timeout(300)
        p.page.screenshot(path=str(Path(out) / f"swim-{name}.png"), full_page=full)


def clean(p):
    over = p.js("() => document.documentElement.scrollWidth - document.documentElement.clientWidth")
    assert over <= 0, f"horizontal scroll of {over}px"
    assert p.errors == [], p.errors


def no_km(locator):
    text = locator.inner_text()
    assert not re.search(r"(?<![a-z{])km(?![a-z}])", text), text


def rows(builder):
    """The builder's (or the day's) rows, rounds' rows included, in order."""
    return builder.locator(".sw-line")


def texts(builder):
    return [" ".join(x.split()) for x in rows(builder).all_inner_texts()]


def picked(select):
    """The label a select shows."""
    return select.evaluate("el => el.options[el.selectedIndex].text")


def total(scope):
    return scope.locator('[data-role="swim-total"]')


def box(builder):
    return builder.locator('[data-role="swim-add"] .sx-addbox input')


def type_line(builder, text):
    before = rows(builder).count()
    box(builder).fill(text)
    box(builder).press("Enter")
    wait_for(lambda: rows(builder).count() > before, f"the line {text!r}")


def open_row(builder, has_text):
    builder.locator(".block .row-toggle", has_text=has_text).first.click()
    editor = builder.locator('[data-role="line-editor"]')
    expect(editor).to_have_count(1)
    return editor


def new_swim(p):
    p.page.locator('[data-role="sport-switch"]:visible label:has(input[value="swim"])').first.click()
    p.page.locator('button[data-action="new"]').click()
    builder = p.page.locator(".wo-builder")
    p.page.wait_for_selector('.wo-builder [data-role="swim-add"]')
    return builder


# ----------------------------------------------------------------------------- the builder
@pytest.mark.parametrize("width", WIDTHS)
def test_typed_lines_build_a_swim(browser, server, width):
    swimming(server)
    p = open_page(browser, server, "#/workouts", ".page", width)
    try:
        builder = new_swim(p)
        for gone in ("add-step", "add-set", "add-repeat"):
            assert builder.locator(f'[data-action="{gone}"]').count() == 0
        assert builder.locator('[aria-label="Preview at"]').count() == 0 and "Halfway" not in builder.inner_text()
        builder.locator('[data-field="name"] input').fill("Tuesday")
        type_line(builder, "400 easy")
        type_line(builder, "10x200 CSS / 20s")
        # two quick Enters add the line once
        box(builder).fill("200 easy")
        box(builder).press("Enter")
        box(builder).press("Enter")
        wait_for(lambda: rows(builder).count() == 3, "three lines")
        p.page.wait_for_timeout(500)
        assert rows(builder).count() == 3
        expect(total(p.page)).to_contain_text("2600 m")
        shown = texts(builder)
        assert shown[0].startswith("400 easy") and shown[0].endswith("lap"), shown
        assert "10×200 CSS / 20 s" in shown[1] and "1:47 /100 m" in shown[1], shown
        assert shown[2] == "200 easy", shown                      # the last line: nothing follows it
        watch = p.page.locator('[data-role="swim-watch"]')
        expect(watch).to_contain_text("10× 200 m")
        expect(watch).to_contain_text("rest 20 s (not after the last)")
        no_km(builder)
        no_km(watch)

        # an unread line stays in its box, with why
        box(builder).fill("200 sideways")
        box(builder).press("Enter")
        expect(builder.locator('[data-role="swim-add"] .field-issues')).to_contain_text("sideways")
        expect(box(builder)).to_have_value("200 sideways")
        box(builder).fill("")

        # a line's fields: a send-off says what rest it leaves, and the preview follows
        editor = open_row(builder, "10×200")
        assert editor.locator('[data-action="more"]').get_attribute("aria-expanded") == "false"
        editor.locator('input[type="radio"][value="send_off"]').check()
        time = editor.locator('input[aria-label="time"]')
        time.fill("4:00")
        expect(editor.locator(".sw-left")).to_contain_text("4:00, about")
        expect(watch).to_contain_text("send-off 4:00")
        wait_for(lambda: "on 4:00" in texts(builder)[1], "the row's send-off")
        editor.locator('[data-action="more"]').click()
        editor.locator('select[aria-label="Equipment"]').select_option(label="Paddles")
        editor.locator('select[aria-label="Stroke"]').select_option(label="Backstroke")
        wait_for(lambda: "10×200 backstroke CSS, paddles" in texts(builder)[1], "stroke and equipment")
        shot(p, f"builder-open-{width}")
        time = editor.locator('input[aria-label="time"]')
        time.press("Enter")                                  # Enter closes the line
        expect(builder.locator('[data-role="line-editor"]')).to_have_count(0)

        # a round, typed into its own box; a round can't go into it
        builder.locator('[data-action="add-round"]').click()
        inner = builder.locator('[data-role="swim-add-round"] .sx-addbox input')
        expect(inner).to_be_focused()
        inner.fill("4x50 fast on 1:00")
        inner.press("Enter")
        wait_for(lambda: any("4×50 fast on 1:00" in x for x in texts(builder)), "the round's line")
        inner = builder.locator('[data-role="swim-add-round"] .sx-addbox input')
        inner.fill("2x(4x50 + 100 easy)")
        inner.press("Enter")
        expect(builder.locator('[data-role="swim-add-round"] .field-issues')).to_contain_text("can't be inside another round")
        inner.fill("")
        type_line(builder, "100 easy")                         # after a round comes the pause
        expect(total(p.page)).to_contain_text("3300 m")
        shot(p, f"builder-{width}")
        builder.locator('button[data-action="save"]').click()
        wo = wait_for(lambda: library(server).get("Tuesday"), "the saved workout")
        assert wo["name_pattern"] == "Tuesday {main}{extras} · {dist}"      # "Tuesday CSS 10×200", never "TuesdayCSS"
        kinds = [(b["kind"], b.get("length"), b.get("ends")) for b in wo["blocks"]]
        assert kinds == [("swim", 400, None), ("swim", 200, None), ("swim", 200, None), ("repeat", None, None),
                         ("step", None, "Lap button"), ("swim", 100, None)], kinds
        main = wo["blocks"][1]
        assert main.get("rest") == "@4:00" and main.get("stroke") == "back" and main.get("equipment") == "paddles" and main.get("reps") == 10
        assert [b["kind"] for b in wo["blocks"][3]["blocks"]] == ["swim", "step"]
        # removing the last line leaves no pause hanging after the round
        builder.locator(".block", has_text="100 easy").locator('[data-action="remove-block"]').last.click()
        wait_for(lambda: builder.locator(".sw-step").count() == 1, "only the round's rest")
        clean(p)
    finally:
        p.close()


@pytest.mark.parametrize("width", WIDTHS)
def test_unsaved_work_is_kept_and_asked_once(browser, server, width):
    swimming(server)
    first = workout(server, "First")
    workout(server, "Second")
    p = open_page(browser, server, f"#/workouts/{first['id']}", ".wo-builder .sw-line", width)
    try:
        builder = p.page.locator(".wo-builder")
        box(builder).fill("8x50 fas")                        # half typed, not added
        p.page.locator(".lib-item", has_text="Second").click()
        dialog = p.page.locator("dialog[open]")
        expect(dialog).to_have_count(1)
        dialog.locator("footer button").first.click()         # stay
        expect(p.page.locator(".lib-item.sel")).to_contain_text("First")
        expect(box(builder)).to_have_value("8x50 fas")
        box(builder).fill("")
        # a field typed, then a button: both happen
        editor = open_row(builder, "400 easy")
        editor.locator('input[aria-label="Length"]').fill("300")
        builder.locator('button[data-action="save"]').click()
        wait_for(lambda: saved(server, first["id"])["blocks"][0]["length"] == 300, "the typed length saved")
        expect(total(p.page)).to_contain_text("2900 m")
        clean(p)
    finally:
        p.close()


@pytest.mark.parametrize("width", WIDTHS)
def test_a_line_read_with_a_warning_says_so(browser, server, width):
    swimming(server)
    p = open_page(browser, server, "#/workouts", ".page", width, locale="fr-CA")
    try:
        builder = new_swim(p)
        warned = builder.locator('[data-role="swim-add"] .sx-warned')
        type_line(builder, "4x50s")                          # read, and added: what it was read as stays under the box
        expect(warned).to_contain_text("Ajoutée « 4x50s »")
        expect(warned).to_contain_text("est lu comme un temps")
        expect(box(builder)).to_have_value("")
        type_line(builder, "200 facile")                     # the next line leaves it there
        expect(warned).to_contain_text("est lu comme un temps")

        # a refusal stays in the box, with its words under it
        box(builder).fill("400 facile + 20 s")
        box(builder).press("Enter")
        expect(builder.locator('[data-role="swim-add"] .field-issues')).to_contain_text("de deux façons")
        expect(box(builder)).to_have_value("400 facile + 20 s")
        shot(p, f"fr-refused-{width}")
        clean(p)
        box(builder).fill("")
        warned.locator('[data-action="drop-warning"]').click()
        expect(warned).to_have_text("")

        # a round's box, and the Paste lines panel: said on the row, then under the box once the panel is gone
        builder.locator('[data-action="add-round"]').click()
        inner = builder.locator('[data-role="swim-add-round"] .sx-addbox input')
        inner.fill("100 facile (1:00)")
        inner.press("Enter")
        expect(builder.locator('[data-role="swim-add-round"] .sx-warned')).to_contain_text("n'est qu'une note")
        builder.locator('[data-action="paste-lines"]').click()
        panel = builder.locator('[data-role="paste"]')
        panel.locator("textarea").fill("300 facile (2:00)\n200 facile")
        expect(panel.locator(".sx-pasted .sx-warn")).to_contain_text("n'est qu'une note")
        shot(p, f"fr-paste-warned-{width}")
        panel.locator('[data-action="paste-add"]').click()
        expect(builder.locator('[data-role="paste"]')).to_have_count(0)
        expect(warned).to_contain_text("Ajoutée « 300 facile (2:00) »")
        shot(p, f"fr-warned-{width}")
        clean(p)
    finally:
        p.close()


@pytest.mark.parametrize("width", WIDTHS)
def test_sync_says_which_swim_of_one_name_is_left_out(browser, server, width):
    swimming(server)
    for day, length in (("2026-11-06", 400), ("2026-11-09", 600)):
        wo = ok(server.call("POST", "/api/workouts", {
            "id": "", "name": f"Swim {length}", "sport": "swim", "type": "swim_css", "name_pattern": "Same swim",
            "description": "", "halfway": False, "blocks": [line("b1", length, target="swim_easy")]}))
        session(server, day, wo)
    p = open_page(browser, server, "#/sync", '[data-role="dry-run"]', width)
    try:
        p.page.click('[data-role="dry-run"]')
        result = p.page.locator('[data-role="dry-run-result"]')
        expect(result.locator('[data-role="left-out"]')).to_be_visible(timeout=20000)
        expect(result.locator('[data-role="left-out-why"]')).to_contain_text("Another session of this push is named")
        clean(p)
    finally:
        p.close()


@pytest.mark.parametrize("width", WIDTHS)
def test_no_css_the_box_duplicate_and_undo(browser, server, width):
    swimming(server, css=None)                               # sports/swim.md: lines keep their zone names, with no pace
    first = workout(server, "First")
    p = open_page(browser, server, f"#/workouts/{first['id']}", ".wo-builder .sw-line", width)
    try:
        builder = p.page.locator(".wo-builder")
        expect(total(p.page)).to_contain_text("3000 m")
        assert "10×200 CSS / 20 s" in texts(builder)[1] and "/100" not in " ".join(texts(builder)), texts(builder)
        expect(p.page.locator('[data-role="swim-watch"]')).to_contain_text("10× 200 m")
        shot(p, f"builder-no-css-{width}")

        # half typed, then Duplicate: asked once, and "stay" keeps it
        box(builder).fill("8x50 fas")
        p.page.locator('button[data-action="duplicate"]').click()
        dialog = p.page.locator("dialog[open]")
        expect(dialog).to_have_count(1)
        dialog.locator("footer button").first.click()
        expect(dialog).to_have_count(0)
        expect(box(builder)).to_have_value("8x50 fas")
        assert len(library(server)) == 1

        # Save reads what was typed and not entered; what can't be read stops it
        builder.locator('button[data-action="save"]').click()
        expect(builder.locator('[data-role="swim-add"] .field-issues')).to_contain_text("fas")
        assert len(saved(server, first["id"])["blocks"]) == 5
        box(builder).fill("8x50 fast / 10 s")
        builder.locator('button[data-action="save"]').click()
        wait_for(lambda: len(saved(server, first["id"])["blocks"]) > 5, "the typed line saved")
        expect(total(p.page)).to_contain_text("3400 m")

        # undo and redo, from the header: the builder follows
        p.page.locator('[data-action="undo"], #undo, button:has-text("Undo")').first.click()
        expect(total(p.page)).to_contain_text("3000 m")
        p.page.locator('[data-action="redo"], #redo, button:has-text("Redo")').first.click()
        expect(total(p.page)).to_contain_text("3400 m")

        # a change from elsewhere (another tab) is shown
        now = saved(server, first["id"])
        now["blocks"][0]["length"] = 600
        ok(server.call("PUT", f"/api/workouts/{first['id']}", now))
        p.js("""() => window.alex.api.get('/api/settings').then(s => window.alex.api.put('/api/settings', {...s, fill_min_km: 2})).catch(() => null)""")
        dialog = p.page.locator("dialog[open]")
        dialog.locator("button", has_text="Reload").click()          # the next write finds the plan changed
        expect(total(p.page)).to_contain_text("3600 m")
        p.errors.clear()                                             # the refused write says so in the console
        clean(p)
    finally:
        p.close()


@pytest.mark.parametrize("width", WIDTHS)
def test_a_css_whose_save_failed_is_tried_again(browser, server, width):
    swimming(server)
    p = open_page(browser, server, "#/profile?tab=swim", '[data-field="swim.css"] input', width)
    try:
        field = p.page.locator('[data-field="swim.css"] input')
        failing = lambda route: route.abort() if route.request.method == "PUT" else route.continue_()  # noqa: E731
        p.page.route("**/api/profile", failing)
        field.fill("1:40")
        field.press("Tab")
        expect(p.page.locator('[data-field="swim.css"]')).to_contain_text("not saved", ignore_case=True)
        expect(field).to_have_value("1:40")
        p.page.unroute("**/api/profile", failing)
        field.focus()
        field.press("Tab")
        wait_for(lambda: profile(server)["swim"]["css"] == "1:40", "the CSS saved at the second go")
        p.errors.clear()                                     # the aborted request says so in the console
        clean(p)
    finally:
        p.close()


@pytest.mark.parametrize("width", WIDTHS)
def test_a_yard_pool_and_open_water(browser, server, width):
    swimming(server)
    wo = workout(server)
    p = open_page(browser, server, f"#/workouts/{wo['id']}", ".wo-builder .sw-line", width)
    try:
        builder = p.page.locator(".wo-builder")
        pool = builder.locator('[data-field="pool"] select').first
        expect(total(p.page)).to_contain_text("3000 m")
        before = texts(builder)
        pool.select_option(label="25 yd")
        expect(builder.locator('[data-role="pool-note"]')).to_contain_text("Lengths are now yards: 3000 yd (2743 m).")
        expect(total(p.page)).to_contain_text("3000 yd")
        wait_for(lambda: "/100 yd" in texts(builder)[1], "paces per 100 yd")
        assert [x.split(" 1:")[0] for x in texts(builder)][0] == before[0].split(" 1:")[0]        # nothing converted
        expect(p.page.locator('[data-role="swim-watch"]')).to_contain_text("25 yd pool")
        shot(p, f"builder-yards-{width}")
        builder.locator('button[data-action="save"]').click()
        wait_for(lambda: saved(server, wo["id"]).get("pool") == {"length": 25, "unit": "yd"}, "the pool saved")
        assert saved(server, wo["id"])["blocks"][0]["length"] == 400

        # open water has no lines: asked first
        pool.select_option(label="Open water")
        dialog = p.page.locator("dialog[open]")
        expect(dialog).to_contain_text("Open water has no lines. Remove the 4 lines?")
        dialog.locator("footer button").first.click()                      # Cancel
        wait_for(lambda: picked(pool) == "25 yd", "the pool shown again")
        assert rows(builder).count() == 7
        pool.select_option(label="Open water")
        p.page.locator("dialog[open] footer button").last.click()
        duration = builder.locator('[data-field="duration"] input')
        expect(duration).to_be_visible()
        assert builder.locator('[data-role="swim-add"]').count() == 0 and builder.locator('[data-field="name_pattern"]').count() == 0
        duration.fill("0:45")
        expect(p.page.locator('[data-role="swim-open-water"]')).to_be_visible()
        shot(p, f"builder-open-water-{width}")
        builder.locator('button[data-action="save"]').click()
        got = wait_for(lambda: (lambda w: w if w.get("open_water") else None)(saved(server, wo["id"])), "open water saved")
        assert got["blocks"] == [] and got["duration"] == "0:45" and got["type"] == "swim_open_water" and not got.get("pool")
        # and back to a pool
        builder.locator('[data-field="pool"] select').first.select_option(label="25 m (mine)")
        expect(builder.locator('[data-role="swim-add"]')).to_be_visible()
        assert builder.locator('[data-field="duration"]').count() == 0
        clean(p)
    finally:
        p.close()


@pytest.mark.parametrize("width", WIDTHS)
def test_french(browser, server, width):
    swimming(server)
    wo = workout(server)
    p = open_page(browser, server, f"#/workouts/{wo['id']}", ".wo-builder .sw-line", width, locale="fr-CA")
    try:
        builder = p.page.locator(".wo-builder")
        shown = texts(builder)
        assert shown[0].startswith("Échauffement 400") and "départ aux 1:00" in " ".join(shown), shown
        type_line(builder, "4x50 battements planche repos 15 s")
        wait_for(lambda: any("4×50 battements, planche / 15 s" in x for x in texts(builder)), "the French line")
        type_line(builder, "2x(4x25 départ 0:40 + 50 facile) / 0:30")
        editor = open_row(builder, "10×200")
        editor.locator('[data-action="more"]').click()
        expect(editor).to_contain_text("Après la dernière")
        expect(p.page.locator('[data-role="swim-watch"]')).to_contain_text("Sur la montre")
        no_km(builder)
        shot(p, f"fr-builder-{width}")
        clean(p)
        p.go("#/profile?tab=swim")
        p.page.locator("dialog[open] footer button").last.click()         # the added lines are unsaved work: leave
        p.page.wait_for_selector('[data-role="swim-none"]', state="attached", timeout=20000)
        expect(p.page.locator(".page")).to_contain_text("Envoyé par défaut")
        p.page.locator('[data-action="from-test"]').click()
        expect(p.page.locator('[data-role="from-test"]')).to_contain_text("Nagez un 400 et un 200")
        shot(p, f"fr-profile-{width}")
        clean(p)
    finally:
        p.close()


# ----------------------------------------------------------------------------- the day editor
def open_day(p, sid):
    p.page.evaluate("async (id) => { const m = await import('/views/day-editor.js'); const s = await import('/state.js'); "
                    "m.openDayEditor({ entry: s.entryById(id) }); }", sid)
    p.page.wait_for_selector("dialog .day-editor [data-field='workout'] select")
    return p.page.locator("dialog .day-editor")


@pytest.mark.parametrize("width", WIDTHS)
def test_a_day_changes_its_lines(browser, server, width):
    swimming(server)
    wo = workout(server)
    sid = session(server, "2026-11-06", wo)
    lake = session(server, "2026-11-07", open_water(server))
    p = open_page(browser, server, "#/calendar?date=2026-11-04", f'.fc-event[data-entry="{sid}"]', width)
    try:
        chip = p.page.locator(f'.fc-event[data-entry="{sid}"]')
        expect(chip).to_contain_text("CSS 10×200")
        expect(chip).to_contain_text("3000 m")
        no_km(chip)
        editor = open_day(p, sid)
        dialog = p.page.locator("dialog[open]")
        expect(total(dialog)).to_contain_text("3000 m")
        assert editor.locator('[data-field="km"]:visible').count() == 0
        fields = open_row(editor, "10×200")
        fields.locator('input[aria-label="Reps"]').fill("8")
        expect(total(dialog)).to_contain_text("2600 m")
        wait_for(lambda: any("8×200" in x for x in texts(editor)), "the day's row")
        shot(p, f"day-{width}", full=False)
        no_km(dialog)
        dialog.locator('button[data-action="save"]').click()
        got = wait_for(lambda: (lambda e: e if e.get("overrides") else None)(entry(server, sid)), "the day saved")
        assert {k: v for k, v in got["overrides"]["b2"].items() if v is not None} == {"reps": 8} and not got.get("local_blocks")
        expect(chip).to_contain_text("2600 m")
        assert saved(server, wo["id"])["blocks"][1]["reps"] == 10

        editor = open_day(p, lake)
        assert editor.locator(".day-blocks-box:visible").count() == 0
        duration = editor.locator('[data-field="duration"] input')
        expect(duration).to_have_attribute("placeholder", "0:45")
        duration.fill("1:00")
        expect(p.page.locator('dialog[open] [data-role="swim-open-water"]')).to_be_visible()
        shot(p, f"day-open-water-{width}", full=False)
        p.page.locator('dialog[open] button[data-action="save"]').click()
        wait_for(lambda: entry(server, lake).get("duration") == "1:00", "the day's duration")
        clean(p)
    finally:
        p.close()


@pytest.mark.parametrize("width", WIDTHS)
def test_a_past_swim_shows_its_lines(browser, server, width):
    swimming(server)
    wo = workout(server)
    sid = session(server, "2026-11-06", wo)
    server.state.clock = lambda: dt.datetime(2026, 11, 9, 9, 30)
    p = open_page(browser, server, "#/calendar?date=2026-11-06", f'.fc-event[data-entry="{sid}"]', width)
    try:
        wait_for(lambda: entry(server, sid).get("frozen"), "frozen")
        p.page.reload()
        p.page.wait_for_selector("html[data-ready='1']")
        p.page.evaluate("async (id) => { const m = await import('/views/day-editor.js'); const s = await import('/state.js'); "
                        "m.openDayEditor({ entry: s.entryById(id) }); }", sid)
        dialog = p.page.locator("dialog .frozen-editor")
        dialog.wait_for()
        frozen = dialog.locator(".sx-frozen")
        expect(frozen).to_contain_text("10×200 m CSS / 20 s")
        assert frozen.locator("li").count() >= 5 and frozen.locator("li.sx-inside").count() >= 1
        no_km(dialog)
        shot(p, f"day-frozen-{width}", full=False)
        clean(p)
    finally:
        p.close()


# ----------------------------------------------------------------------------- the Profile
@pytest.mark.parametrize("width", WIDTHS)
def test_the_profile_tab(browser, server, width):
    swimming(server, css=None)
    workout(server)
    session(server, "2026-11-06", library(server)["CSS 10x200"])
    p = open_page(browser, server, "#/profile?tab=swim", '[data-role="swim-none"]', width)
    try:
        page = p.page.locator(".page")
        expect(p.page.locator('[data-role="swim-none"]')).to_contain_text("enter your CSS")
        box_ = page.locator('[data-field="swim.css"] input')
        box_.fill("1:47")
        box_.press("Tab")
        wait_for(lambda: (profile(server).get("swim") or {}).get("css") == "1:47", "the typed CSS")
        expect(p.page.locator('[data-role="swim-none"]')).to_have_text("")
        box_.fill("nine")
        box_.press("Tab")
        expect(page.locator('[data-field="swim.css"]')).to_contain_text("per 100 m")
        assert profile(server)["swim"]["css"] == "1:47"

        # from a test: worked out in place, saved with where it came from
        page.locator('[data-action="from-test"]').click()
        test = page.locator('[data-role="from-test"]')
        test.locator('input[aria-label="400 m"]').fill("6:46")
        test.locator('input[aria-label="200 m"]').fill("3:12")
        expect(test.locator('[data-role="test-result"]')).to_have_text("CSS 1:47 /100 m")
        test.locator('[data-action="use-test"]').click()
        wait_for(lambda: (profile(server).get("sources") or {}).get("swim.css", {}).get("method") == "css_test", "the source")
        expect(page.locator('[data-role="css-source"]')).to_contain_text("400 / 200 test")
        expect(page.locator(".zones-table, table").first).to_contain_text("1:47 /100 m")
        assert "/100 m /100 m" not in page.inner_text()
        no_km(page)
        shot(p, f"profile-{width}")

        # yards: asked, converting nothing, and the CSS reads per 100 yd
        pool = page.locator('[data-field="swim.pool"] select').first
        pool.select_option(label="25 yd")
        dialog = p.page.locator("dialog[open]")
        expect(dialog).to_contain_text("1 planned swim will be read in yards.")
        expect(dialog).to_contain_text("200 means 200 yd")
        dialog.locator("footer button").first.click()
        wait_for(lambda: picked(pool) == "25 m", "the pool shown again")
        assert profile(server)["swim"]["pool"] == {"length": 25, "unit": "m"}
        pool.select_option(label="25 yd")
        p.page.locator("dialog[open] footer button").last.click()
        wait_for(lambda: profile(server)["swim"]["pool"] == {"length": 25, "unit": "yd"}, "the yard pool")
        expect(box_).to_have_value("1:37.8")
        assert profile(server)["swim"]["css"] == "1:47"
        p.page.keyboard.press("Control+z")
        wait_for(lambda: profile(server)["swim"]["pool"]["unit"] == "m", "undone")
        expect(box_).to_have_value("1:47")

        # a new CSS from a date
        page.locator('[data-action="add-change"]').click()
        dialog = p.page.locator("dialog[open]")
        dialog.locator('input[type="date"]').first.fill("2026-12-01")
        dialog.locator('[data-field="history.swim.css"] input').first.fill("1:45")
        shot(p, f"profile-dated-{width}", full=False)
        dialog.locator("footer button").last.click()
        wait_for(lambda: profile(server).get("history"), "the dated CSS")
        assert profile(server)["history"][0]["swim"] == {"css": "1:45"}
        expect(page).to_contain_text("CSS 1:47 → 1:45 /100 m")
        clean(p)
    finally:
        p.close()


# ----------------------------------------------------------------------------- the rest of the app
@pytest.mark.parametrize("width", WIDTHS)
def test_the_week_the_plan_the_done_swim_and_sync(browser, server, width):
    swimming(server)
    wo = workout(server)
    lake = open_water(server)
    done = session(server, "2026-11-02", wo)
    session(server, "2026-11-06", wo)
    session(server, "2026-11-07", lake)
    ok(server.call("POST", "/api/plans", {
        "id": "", "name": "Swim block", "sport": "swim", "weeks": 1, "anchor": "start", "days": [
            {"id": "", "week": 1, "weekday": "Mon", "workout": wo["id"]},
            {"id": "", "week": 1, "weekday": "Thu", "workout": lake["id"]},
            {"id": "", "week": 1, "weekday": "Fri", "workout": wo["id"]}]}))
    FakeGarmin.add_activity("2026-11-02", km=2.6, minutes=54, type="lap_swimming")
    ok(server.call("POST", "/api/activities/read", {"from": "2026-10-20"}))
    linked = entry(server, done)["actual"]
    assert linked and linked["activity_id"], entry(server, done)
    p = open_page(browser, server, "#/calendar?date=2026-11-04", f'.fc-event[data-entry="{done}"]', width)
    try:
        week = p.page.locator(".this-week, [data-role='this-week']").first
        expect(week).to_contain_text("400 m easy")
        no_km(week)
        chip = p.page.locator(f'.fc-event[data-entry="{done}"]')
        tip = (chip.get_attribute("title") or "") + " " + (chip.locator("[title]").first.get_attribute("title") or "")
        assert "2600 m" in tip and "/100 m" in tip and "/km" not in tip, tip
        shot(p, f"calendar-{width}")
        chip.click()
        section = p.page.locator('dialog[open] [data-role="done"]')
        compare = section.locator('[data-role="compare"]')
        expect(compare.locator('[data-row="distance"]')).to_contain_text("2600 m")
        expect(compare.locator('[data-row="distance"]')).to_contain_text("3000 m")
        expect(compare.locator('[data-row="pace"]')).to_contain_text("2:05 /100 m")
        expect(section.locator('[data-role="done-summary"]')).to_contain_text("2600 m")
        no_km(section)
        shot(p, f"done-{width}", full=False)
        p.page.keyboard.press("Escape")

        p.go("#/plans")
        p.page.locator(".page").get_by_text("Swim block").first.click()
        total_cell = p.page.locator(".wk-km").first
        expect(total_cell).to_contain_text("6000 m")
        expect(total_cell).to_contain_text("45")                 # the open-water day beside it
        no_km(total_cell)
        shot(p, f"plan-{width}")

        p.go("#/sync")
        p.page.click('[data-role="dry-run"]')
        result = p.page.locator('[data-role="dry-run-result"]')
        expect(result.locator('[data-role="plan-only"]')).to_have_text("1 open-water swim stays in the app", timeout=20000)
        assert "Lake" not in result.locator("tbody").inner_text() and FakeGarmin.W == {}
        shot(p, f"sync-{width}")
        clean(p)
    finally:
        p.close()


@pytest.mark.parametrize("width", WIDTHS)
def test_a_runner_sees_no_swimming(browser, server, width):
    p = open_page(browser, server, "#/workouts", ".page", width)
    try:
        for hash_ in ("#/workouts", "#/calendar", "#/plans", "#/sync"):
            p.go(hash_)
            p.page.wait_for_timeout(600)
            shown = p.page.locator("body").inner_text().lower()
            assert "swim" not in shown and "pool" not in shown, hash_
        p.go("#/profile")
        p.page.wait_for_selector('[data-role="sport-choice"], .sport-choice', timeout=20000)
        assert p.page.locator('.tabs [data-tab="swim"]').count() == 0
        expect(p.page.locator(".sport-choice")).to_contain_text("paces from your CSS")
        clean(p)
    finally:
        p.close()
