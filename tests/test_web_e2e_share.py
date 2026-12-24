"""WP14 end-to-end tests of the share-file screens and the first-run welcome page in a real browser (Playwright +
Chromium), against the real API. Skipped like tests/test_web_e2e.py when Playwright, Chromium or uvicorn are missing.
The server's clock and the browser's are fixed at Nov 4, 2026. Nothing logs into Garmin.

Checked: Share… on a plan downloads a `.alex.json` (with the chosen name) and Settings → Share several… lists the
dependencies as added; Import share file… on a file with a clash (Rename by default, then Skip), the assumptions list and
the weekly km, the import as one change and Undo taking it back, a blocking problem disabling Import, a file that isn't
a share file; the setup page leading to the welcome page, whose Examples start ends on the calendar with the sample
plan in the library, and whose Empty start gives zones and workout types only. Set ALEX_SCREENSHOTS=<folder> for
screenshots (1920 px and 960 px wide, light and dark).
"""
import datetime as dt
import json
import os
import shutil
from pathlib import Path

import pytest

pytest.importorskip("playwright.sync_api", reason="Playwright is not installed (test-only)")
pytest.importorskip("uvicorn", reason="uvicorn is not installed")
from playwright.sync_api import expect  # noqa: E402

from test_web_e2e import Page, Server  # noqa: E402  (the browser fixture is conftest's, one per run)

ROOT = Path(__file__).resolve().parents[1]
STARTER = ROOT / "examples" / "starter.alex.json"
NOW = dt.datetime(2026, 11, 4, 9, 30, 0)
PLAN = "plan_half_11w"
_PUMP = []


@pytest.fixture
def server(tmp_path, template_folder):
    folder = tmp_path / "data"
    shutil.copytree(template_folder, folder)
    srv = Server(folder, tmp_path / "cfg", clock=lambda: NOW)
    yield srv
    srv.stop()


@pytest.fixture
def fresh(tmp_path):
    """A server on an empty data folder: no workspace yet (the setup page)."""
    folder = tmp_path / "fresh data"
    folder.mkdir()
    srv = Server(folder, tmp_path / "cfg_fresh", clock=lambda: NOW)
    yield srv
    srv.stop()


def open_page(browser, server, hash_, ready, width=1600, height=1100, scheme="light"):
    p = Page(browser, server, scheme=scheme, width=width, height=height, now=NOW.isoformat())
    _PUMP[:] = [p]
    p.go(hash_)
    p.page.wait_for_selector(ready, timeout=15000)
    return p


def wait_for(fn, what, timeout=30.0):
    """Poll fn() while serving the page's events (its network routes are Python callbacks: a plain sleep would stall them)."""
    import time
    end = time.time() + timeout
    while time.time() < end:
        v = fn()
        if v:
            return v
        _PUMP[0].page.wait_for_timeout(100)
    raise AssertionError(f"timed out waiting for {what}")


def shot(p, name):
    folder = os.environ.get("ALEX_SCREENSHOTS")
    if folder:
        p.page.wait_for_timeout(300)
        p.page.screenshot(path=str(Path(folder) / f"e2e-share-{name}.png"))


def ids(server, path):
    return {x["id"] for x in server.call("GET", path).json()}


def share_file(server, tmp_path, edit):
    """A share file made from the server's own plan: exported, then changed by `edit(file)`."""
    r = server.call("POST", "/api/exchange/export", {"plans": [PLAN], "include_dependencies": True})
    assert r.status_code == 200, r.text
    data = r.json()
    edit(data)
    path = tmp_path / "friend.alex.json"
    path.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    return path, data


def undo_depth(server):
    return server.call("GET", "/api/changes").json()


# ----------------------------------------------------------------------------- share
def test_share_a_plan_downloads_an_alex_json_and_share_several_lists_dependencies(browser, server, tmp_path):
    p = open_page(browser, server, f"#/plans/{PLAN}", ".plan-head [data-action='share-plan']")
    try:
        p.page.click(".plan-head [data-action='share-plan']")
        dlg = p.page.locator("dialog [data-role='share-export']")
        dlg.wait_for()
        dlg.locator("[data-role='contents'] [data-kind='plan'] li[data-dep='0']").first.wait_for(timeout=20000)
        assert dlg.locator("[data-kind='plan'] li").count() == 1
        assert dlg.locator("[data-kind='workout'] li[data-dep='1']").count() >= 1, "the plan's workouts are listed as added"
        name = dlg.locator("[data-role='file-name']")
        assert name.input_value() and not name.input_value().endswith(".json")
        shot(p, "share-plan")
        name.fill("my plan/for you")
        with p.page.expect_download() as dl:
            p.page.click("dialog [data-action='download']")
        download = dl.value
        assert download.suggested_filename == "my plan_for you.alex.json"
        saved = tmp_path / download.suggested_filename
        download.save_as(str(saved))
        data = json.loads(saved.read_text(encoding="utf-8"))
        assert data["format"] == "alex-share" and [x["id"] for x in data["plans"]] == [PLAN]
        assert data["workouts"] and "profile" not in data and "calendar" not in data
        assert p.page.locator("dialog").count() == 0
        assert p.errors == [], p.errors
        # Share several… in Settings: tick one workout, its sets and zones come along as added
        p.go("#/settings")
        p.page.wait_for_selector("[data-action='share-several']")
        p.page.click("[data-action='share-several']")
        sd = p.page.locator("dialog [data-role='share-export']")
        sd.wait_for()
        expect(sd.locator("[data-role='nothing-chosen']")).to_be_visible()
        assert sd.locator("[data-action='download']").count() == 0 or p.page.locator("dialog [data-action='download']").is_disabled()
        first = sd.locator("[data-role='choose'] [data-kind='workout'] input[type='checkbox']").first
        first.check()
        wo = first.get_attribute("data-id")
        sd.locator("[data-role='contents'] [data-kind='workout'] li[data-dep='0']").first.wait_for(timeout=20000)
        assert sd.locator("[data-role='contents'] [data-kind='workout'] li[data-id='%s']" % wo).count() == 1
        assert sd.locator("[data-role='contents'] [data-kind='set'] li[data-dep='1'], [data-role='contents'] [data-kind='zone'] li").count() >= 1
        assert sd.locator("[data-role='contents'] [data-kind='plan']").count() == 0
        shot(p, "share-several")
        p.page.keyboard.press("Escape")
    finally:
        p.close()


def test_the_welcome_page_is_not_in_the_navigation_but_reachable(browser, server):
    p = open_page(browser, server, "#/welcome?step=2", "[data-action='suggest']")
    try:
        assert p.page.locator(".nav a[data-nav]").count() == 7
        expect(p.page.locator(".welcome-steps li.on")).to_have_attribute("data-step", "2")
        assert p.errors == [], p.errors
    finally:
        p.close()


# ----------------------------------------------------------------------------- import
def test_import_a_file_with_a_clash_rename_then_skip_assumptions_weekly_km_and_undo(browser, server, tmp_path):
    def edit(data):
        data["name"] = "Friend's half"
        data["description"] = "A half marathon plan from a friend."
        plan = next(x for x in data["plans"] if x["id"] == PLAN)
        plan["name"] = "Half, friend's version"                      # same id, other content: a clash
        plan["days"][0]["assumptions"] = ["recovery not given: 400 m jog"]
        plan["assumptions"] = ["weeks counted from the race"]
    path, data = share_file(server, tmp_path, edit)
    weeks = next(x for x in data["plans"] if x["id"] == PLAN)["weeks"]
    plans_before = ids(server, "/api/plans")
    changes_before = undo_depth(server)
    p = open_page(browser, server, "#/plans", ".lib-import [data-action='import-share']", width=1920, height=1200)
    try:
        p.page.click(".lib-import [data-action='import-share']")
        dlg = p.page.locator("dialog [data-role='share-import']")
        dlg.wait_for()
        expect(dlg.locator("[data-role='drop-zone']")).to_be_visible()
        shot(p, "import-pick")
        p.page.set_input_files("dialog [data-role='file-input']", str(path))
        clash = dlg.locator("li.share-clash[data-kind='plan']")
        clash.wait_for(timeout=15000)
        expect(dlg.locator("[data-role='file-head']")).to_contain_text("Friend's half", use_inner_text=True)
        # a clash defaults to Rename, with the proposed new id
        expect(clash.locator("input[data-choice='rename']")).to_be_checked()
        new_id = clash.locator("[data-role='new-id']").input_value()
        assert new_id and new_id != PLAN
        # every assumption in one list: where · name · text
        ass = dlg.locator("[data-role='assumptions'] li")
        assert ass.count() >= 2
        texts = ass.all_inner_texts()
        assert any("recovery not given: 400 m jog" in x for x in texts) and any("weeks counted from the race" in x for x in texts)
        # each plan's weeks with km at the recipient's paces; a week opens to its days
        wk = dlg.locator("[data-role='plan-preview'] details.share-week")
        assert wk.count() == weeks
        expect(wk.first.locator("[data-role='week-km']")).to_contain_text("km", use_inner_text=True)
        wk.first.locator("summary").click()
        assert wk.first.locator("table tr").count() >= 1
        shot(p, "import-preview-rename")
        label_rename = p.page.locator("dialog [data-action='import']").inner_text()
        # switch to Skip: the preview is asked again, the clash row says skip, one item fewer
        clash.locator("input[data-choice='skip']").check()
        dlg.locator("li.share-clash[data-action='skip']").wait_for(timeout=20000)
        wait_for(lambda: p.page.locator("dialog [data-action='import']").inner_text() != label_rename, "the Import count to change")
        expect(dlg.locator("li.share-clash input[data-choice='skip']")).to_be_checked()
        # a preview is a read: nothing was written
        assert undo_depth(server) == changes_before
        assert ids(server, "/api/plans") == plans_before
        # back to Rename, then Import
        p.page.locator("dialog li.share-clash input[data-choice='rename']").check()
        p.page.locator("dialog li.share-clash[data-action='rename']").wait_for(timeout=20000)
        wait_for(lambda: p.page.locator("dialog [data-action='import']").inner_text() == label_rename, "the Import count to come back")
        wait_for(lambda: not p.page.locator("dialog [data-action='import']").is_disabled(), "Import enabled")
        p.keep_toasts()                                      # the Undo button is clicked after several server calls
        p.page.click("dialog [data-action='import']")
        p.page.wait_for_selector("dialog", state="detached", timeout=15000)
        toast = p.page.locator(".toast", has_text="Imported")
        toast.wait_for(timeout=20000)
        created = wait_for(lambda: ids(server, "/api/plans") - plans_before, "the imported plan")
        assert created == {new_id}
        # the first imported plan opens in its builder
        p.page.wait_for_function("(id) => location.hash === '#/plans/' + encodeURIComponent(id)", arg=new_id, timeout=20000)
        p.page.wait_for_selector(".plan-head h1:has-text(\"friend\")")
        assert server.call("GET", f"/api/plans/{PLAN}").json()["name"] != "Half, friend's version", "yours is untouched"
        assert server.call("GET", f"/api/plans/{new_id}").json()["name"] == "Half, friend's version"
        assert server.call("GET", "/api/changes").json()["undo_label"].startswith("Import 'Friend's half'")
        shot(p, "import-done")
        # Undo (the toast's button) takes the whole import back
        toast.locator("button", has_text="Undo").click()
        wait_for(lambda: ids(server, "/api/plans") == plans_before, "the import undone")
        assert p.errors == [], p.errors
    finally:
        p.close()


def test_a_blocking_problem_disables_import_and_a_bad_file_says_so(browser, server, tmp_path):
    def edit(data):
        plan = next(x for x in data["plans"] if x["id"] == PLAN)
        plan["days"][0]["workout"] = "wo_does_not_exist"
    path, _ = share_file(server, tmp_path, edit)
    junk = tmp_path / "notes.json"
    junk.write_text("{ not json", encoding="utf-8")
    other = tmp_path / "other.json"
    other.write_text(json.dumps({"format": "something-else"}), encoding="utf-8")
    p = open_page(browser, server, "#/workouts", ".lib-import [data-action='import-share']")
    try:
        p.page.click(".lib-import [data-action='import-share']")
        dlg = p.page.locator("dialog [data-role='share-import']")
        dlg.wait_for()
        p.page.set_input_files("dialog [data-role='file-input']", str(junk))
        dlg.locator("[data-role='import-message']").get_by_text("isn't valid JSON").wait_for(timeout=20000)
        expect(dlg.locator("[data-role='drop-zone']")).to_be_visible()
        p.page.set_input_files("dialog [data-role='file-input']", str(other))
        dlg.locator("[data-role='import-message']").get_by_text("not a share file").wait_for(timeout=20000)
        p.page.set_input_files("dialog [data-role='file-input']", str(path))
        dlg.locator("[data-role='blocking']").wait_for(timeout=15000)
        expect(p.page.locator("dialog [data-action='import']")).to_be_disabled()
        assert dlg.locator("[data-role='blocking'] li").count() >= 1
        shot(p, "import-blocked")
    finally:
        p.close()


# ----------------------------------------------------------------------------- welcome
def _poll(page, fn, what, timeout=15.0):
    import time
    end = time.time() + timeout
    while time.time() < end:
        v = fn()
        if v:
            return v
        page.wait_for_timeout(100)
    raise AssertionError(f"timed out waiting for {what}")


def test_welcome_with_examples_on_a_fresh_folder_ends_on_the_calendar(browser, fresh):
    ctx = browser.new_context(viewport={"width": 1920, "height": 1100}, color_scheme="light", locale="en-US")
    ctx.clock.set_fixed_time(NOW.isoformat())
    page = ctx.new_page()
    errors = []
    page.on("pageerror", lambda e: errors.append(f"pageerror: {e}"))
    page.on("console", lambda m: errors.append(f"{m.type}: {m.text}") if m.type in ("error", "warning") and "Failed to load resource" not in m.text else None)
    try:
        page.goto(fresh.base + "/")
        page.wait_for_selector("#start:not(.hide)", timeout=15000)               # the setup page: create the workspace
        page.click("#empty")
        page.wait_for_selector("html[data-ready='1']", timeout=20000)
        page.wait_for_selector(".welcome-cards", timeout=20000)                  # then the welcome page, not the calendar
        assert page.url.endswith("#/welcome?step=1")
        expect(page.locator("[data-start='examples']")).to_be_visible()
        assert fresh.call("GET", "/api/plans").json() == []
        page.click("[data-units='metric']")                                     # QoL-15: the units first (kilometres here)
        page.click("[data-start='examples']")
        page.wait_for_selector("[data-action='suggest']", timeout=20000)         # step 2
        _poll(page, lambda: "plan_10k_8wk" in ids(fresh, "/api/plans"), "the sample plan")
        assert len(fresh.call("GET", "/api/zones").json()) == 10
        page.locator(".toast", has_text="Imported").wait_for(timeout=20000)
        # step 2: a 10K in 48:00 suggests paces; accept the easy one and add the heart rates
        page.locator("[data-role='race'] select").first.select_option(label="10K")   # QoL-15: a dropdown of races
        page.locator("[data-role='race'] input").nth(1).fill("48:00")
        page.click("[data-action='suggest']")
        page.wait_for_selector("[data-role='suggestions'] tr[data-pace='easy']", timeout=20000)
        page.screenshot(path=_shot_path("welcome-paces")) if os.environ.get("ALEX_SCREENSHOTS") else None
        page.click("[data-role='suggestions'] tr[data-pace='easy'] [data-action='use-pace']")
        _poll(page, lambda: fresh.call("GET", "/api/profile").json()["run"]["paces"].get("easy"), "the accepted pace")
        suggested = page.locator("[data-role='suggestions'] tr[data-pace='easy'] td").nth(1).inner_text()
        assert fresh.call("GET", "/api/profile").json()["run"]["paces"]["easy"] == suggested
        assert "mp" not in fresh.call("GET", "/api/profile").json()["run"]["paces"], "one by one: the others are not taken"
        page.locator("[data-field='hr.max'] input").fill("185")
        page.locator("[data-field='hr.max'] input").press("Tab")
        page.locator("[data-field='hr.rest'] input").fill("50")
        page.locator("[data-field='hr.rest'] input").press("Tab")
        _poll(page, lambda: fresh.call("GET", "/api/profile").json()["hr"]["rest"] == 50, "the heart rates")
        assert fresh.call("GET", "/api/profile").json()["hr"]["max"] == 185
        page.click("[data-action='next']")
        # step 3: Garmin; skip it
        page.wait_for_selector("[data-action='garmin-login']", timeout=20000)
        page.screenshot(path=_shot_path("welcome-garmin")) if os.environ.get("ALEX_SCREENSHOTS") else None
        # "Skip: plan without Garmin" (or "Open the calendar" when this PC already holds Garmin tokens)
        page.click("[data-action='skip'], [data-action='finish']")
        page.wait_for_selector(".calendar-box .fc-daygrid-day", timeout=15000)
        assert page.url.endswith("#/calendar")
        # the sample plan is in the library (the calendar's plans list)
        page.locator("[data-drag-kind='plan'][data-drag-id='plan_10k_8wk']").wait_for(timeout=20000)
        assert errors == [], errors
    finally:
        ctx.close()


def _shot_path(name):
    return str(Path(os.environ["ALEX_SCREENSHOTS"]) / f"e2e-share-{name}.png")


def test_welcome_next_fills_the_empty_paces_and_the_heart_rates_say_saved(browser, fresh):
    """Fix pack 1 (fix 2): Next takes the suggestion for every pace still empty (never one already set), and the heart
    rates show "Saved" once stored. Checked at 1920 and 960 px."""
    created = fresh.call("POST", "/api/setup/data-folder", {"path": str(fresh.folder), "create_workspace": True})
    assert created.status_code == 200, created.text
    for width in (1920, 960):
        prof = fresh.call("GET", "/api/profile").json()
        prof["hr"] = {}
        prof["run"]["paces"] = {"easy": "7:00"}                                       # one pace already set
        etag = fresh.call("GET", "/api/workspace").json()["etag"]
        r = fresh.call("PUT", "/api/profile", prof, headers={"If-Match": etag})
        assert r.status_code == 200, r.text
        p = open_page(browser, fresh, "#/welcome?step=2", "[data-action='suggest']", width=width, height=1100)
        try:
            p.page.locator("[data-role='race'] select").first.select_option(label="10K")
            p.page.locator("[data-role='race'] input").nth(1).fill("48:00")
            p.page.click("[data-action='suggest']")
            p.page.wait_for_selector("[data-role='suggestions'] tr[data-pace='mp']", timeout=20000)
            assert fresh.call("GET", "/api/profile").json()["run"]["paces"] == {"easy": "7:00"}   # nothing used yet
            # the heart rates: Saved appears once stored, and the button turns into Next
            assert p.page.locator("[data-role='hr'] [data-role='saved']").count() == 0
            p.page.locator("[data-field='hr.max'] input").fill("185")
            p.page.locator("[data-field='hr.max'] input").press("Tab")
            expect(p.page.locator("[data-field='hr.max'] [data-role='saved']")).to_be_visible()
            expect(p.page.locator("[data-field='hr.rest'] [data-role='saved']")).to_have_count(0)
            assert fresh.call("GET", "/api/profile").json()["hr"]["max"] == 185
            p.page.click("[data-action='next']")                                        # no "Use" pressed
            p.page.wait_for_selector("[data-action='garmin-login']", timeout=20000)
            paces = fresh.call("GET", "/api/profile").json()["run"]["paces"]
            assert paces["easy"] == "7:00", "a pace already set is left alone"
            assert {"mp", "hmp", "lt", "10k", "5k"} <= set(paces), paces
            assert p.errors == [], p.errors
        finally:
            p.close()


def test_welcome_skip_stays_skip_without_a_suggestion(browser, fresh):
    created = fresh.call("POST", "/api/setup/data-folder", {"path": str(fresh.folder), "create_workspace": True})
    assert created.status_code == 200, created.text
    p = open_page(browser, fresh, "#/welcome?step=2", "[data-action='suggest']")
    try:
        expect(p.page.locator("[data-action='skip']")).to_have_count(1)
        p.page.click("[data-action='skip']")
        p.page.wait_for_selector("[data-action='garmin-login']", timeout=20000)
        assert not fresh.call("GET", "/api/profile").json()["run"]["paces"]
    finally:
        p.close()


def test_welcome_empty_gives_zones_and_types_only_and_the_share_file_start_opens_the_dialog(browser, fresh):
    created = fresh.call("POST", "/api/setup/data-folder", {"path": str(fresh.folder), "create_workspace": True})
    assert created.status_code == 200, created.text
    p = open_page(browser, fresh, "#/welcome?step=1", "[data-start='empty']", width=960, height=1000)
    try:
        shot(p, "welcome-960")
        p.page.click("[data-start='empty']")
        p.page.wait_for_selector("[data-action='suggest']", timeout=20000)
        starter = json.loads(STARTER.read_text(encoding="utf-8"))
        assert ids_key(fresh, "/api/zones", lambda r: r["zone"]["key"]) == {z["key"] for z in starter["zones"]}
        assert {t["key"] for t in fresh.call("GET", "/api/types").json()} == {t["key"] for t in starter["types"]}
        for path in ("/api/workouts", "/api/sets", "/api/plans"):
            assert fresh.call("GET", path).json() == [], path
        # back to the first step: "A share file" opens the import dialog
        p.page.click(".welcome-steps li[data-step='1'] button")
        p.page.click("[data-start='file']")
        p.page.locator("dialog [data-role='drop-zone']").wait_for()
        p.page.set_input_files("dialog [data-role='file-input']", str(STARTER))
        p.page.locator("dialog [data-role='plan-preview']").wait_for(timeout=15000)
        # zones and types are already there (empty start): they use yours; the plan and workouts are new
        assert p.page.locator("dialog details.share-group[data-kind='zone'][data-status='yours']").count() == 1
        expect(p.page.locator("dialog [data-action='import']")).to_be_enabled()
        shot(p, "import-starter-960")
        p.page.keyboard.press("Escape")
        assert p.errors == [], p.errors
    finally:
        p.close()


def ids_key(server, path, key):
    return {key(r) for r in server.call("GET", path).json()}


@pytest.mark.screenshots                              # only with ALEX_SCREENSHOTS: python dev/screenshots.py
def test_dark_theme_screens_for_a_visual_check(browser, server, tmp_path):
    """Only meaningful with ALEX_SCREENSHOTS set: the share and import dialogs and the welcome page in the dark theme."""
    if not os.environ.get("ALEX_SCREENSHOTS"):
        pytest.skip("screenshots only")
    path, _ = share_file(server, tmp_path, lambda d: d["plans"][0].update(name="Half, friend's version", assumptions=["weeks counted from the race"]))
    p = open_page(browser, server, "#/plans", ".lib-import [data-action='import-share']", width=1920, height=1200, scheme="dark")
    try:
        p.page.click(".lib-import [data-action='import-share']")
        p.page.set_input_files("dialog [data-role='file-input']", str(path))
        p.page.locator("dialog li.share-clash").wait_for(timeout=15000)
        shot(p, "import-preview-dark")
        p.page.keyboard.press("Escape")
        p.go(f"#/plans/{PLAN}")
        p.page.click(".plan-head [data-action='share-plan']")
        p.page.locator("dialog [data-role='contents'] li").first.wait_for(timeout=20000)
        shot(p, "share-dark")
        p.page.keyboard.press("Escape")
        p.go("#/welcome?step=1")
        p.page.wait_for_selector(".welcome-cards")
        shot(p, "welcome-dark")
    finally:
        p.close()
