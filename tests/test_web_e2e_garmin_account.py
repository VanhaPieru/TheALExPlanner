"""WP19b end-to-end tests of the Sync → Garmin account tab in a real browser (Playwright + Chromium) against the real API
and the fake in-memory Garmin (tests/fakes.py): no network, never the real token folder (ALEX_GARMIN_TOKENSTORE points
at a throw-away folder), the backups go to the throw-away data folder. Skipped like tests/test_web_e2e.py when
Playwright, Chromium or uvicorn are missing. Server and browser clocks are fixed at Nov 4, 2026.

Checked (docs/garmin-and-google.md#garmin-account-tools, docs/sync.md#account-backup-delete-and-restore): no Garmin call
on page load, "Read my Garmin account" and the table; the presets and sorting; the step preview side panel; shift-click
ranges and the Garmin-managed rules (disabled until shown, never ticked by a range or a select-all); select all filtered
across pages; the typed phrase over 10 and the delete result naming its backup; a delete clearing the open plan's links;
the restore round trip; a 429 shown properly; the Plan → Garmin tab still there. With ALEX_SCREENSHOTS set, saves the
tab (table, delete preview with the phrase, restore preview) at 1920 and 960 px in light and dark.
"""
import json
import datetime as dt
import os
import re
import shutil
import warnings
from pathlib import Path

import pytest

pytest.importorskip("playwright.sync_api", reason="Playwright is not installed (test-only)")
from playwright import sync_api  # noqa: E402
pytest.importorskip("uvicorn", reason="uvicorn is not installed")
from playwright.sync_api import expect  # noqa: E402

import fakes  # noqa: E402
from test_web_e2e import Page, Server, settled_box  # noqa: E402  (the browser fixture is conftest's, one per run)

FakeGarmin = fakes.install()
from alex import garmin as G  # noqa: E402
from alex import garmin_library as GL  # noqa: E402
from alex import garmin_sync as GS  # noqa: E402
from alex import garmin_tools as GT  # noqa: E402

NOW = dt.datetime(2026, 11, 4, 9, 30, 0)
ROWS = 'table[data-role="library"] tbody tr'


@pytest.fixture
def server(tmp_path, template_folder, monkeypatch):
    fakes.install()
    FakeGarmin.reset()
    GS.reset()
    GL.reset()
    monkeypatch.setattr(G, "PAUSE", 0)
    monkeypatch.setattr(GT.time, "sleep", lambda s: None)
    tokens = tmp_path / "tokens"
    tokens.mkdir()
    (tokens / GS.TOKEN_FILE).write_text("{}", encoding="utf-8")
    monkeypatch.setenv(GS.TOKENSTORE_ENV, str(tokens))
    folder = tmp_path / "data"
    shutil.copytree(template_folder, folder)
    srv = Server(folder, tmp_path / "cfg", clock=lambda: NOW)
    yield srv
    srv.stop()
    FakeGarmin.reset()
    GS.reset()
    GL.reset()


# ----------------------------------------------------------------------------- the fake account
def steps(*kinds):
    return [{"type": "ExecutableStepDTO", "stepOrder": i + 1, "stepType": {"stepTypeKey": k},
             "endCondition": {"conditionTypeKey": "distance" if k == "interval" else "time"},
             "endConditionValue": 800.0 if k == "interval" else 600.0,
             "targetType": {"workoutTargetTypeKey": "pace.zone" if k == "interval" else "no.target"},
             "targetValueOne": 4.444 if k == "interval" else None, "targetValueTwo": 4.255 if k == "interval" else None}
            for i, k in enumerate(kinds)]


def add(name, created="2026-01-10T08:00:00.0", dates=(), managed=False, kinds=("warmup", "interval", "cooldown")):
    p = {"workoutName": name, "sportType": {"sportTypeKey": "running"},
         "workoutSegments": [{"segmentOrder": 1, "workoutSteps": steps(*kinds)}]}
    wid = FakeGarmin().upload_workout(p)["workoutId"]
    FakeGarmin.set_dates(wid, created, created)
    if managed:
        FakeGarmin.set_managed(wid)
    for d in dates:
        FakeGarmin().schedule_workout(wid, d)
    return wid


def seed():
    """Six workouts: three ALEX, two other, one Garmin-managed (today is Nov 4, 2026)."""
    ids = {
        "tempo": add("ALEX · Tempo 8 km", "2025-03-01T08:00:00.0", ["2026-10-01", "2026-11-10"]),
        "hills": add("ALEX · Hills 10x200", "2026-06-01T08:00:00.0", ["2026-12-01"]),
        "long": add("ALEX · Long 20 km", "2025-01-15T08:00:00.0"),
        "easy": add("Easy jog", "2024-05-05T08:00:00.0", ["2026-02-01"]),
        "coach": add("Coach: base week 3", "2026-09-01T08:00:00.0", ["2026-11-06"], managed=True),
        "strides": add("Strides", "2026-10-20T08:00:00.0"),
    }
    FakeGarmin.CALLS.clear()
    return ids


def open_tab(browser, server, scheme="light", width=1366, height=1000):
    p = Page(browser, server, scheme=scheme, width=width, height=height, now=NOW.isoformat())
    p.go("#/sync?tab=account")
    p.page.wait_for_selector('[data-role="refresh"]', timeout=15000)
    p.page.wait_for_selector('[data-role="empty"], ' + ROWS, timeout=15000)
    return p


def read_account(p):
    p.page.click('[data-role="refresh"]')
    p.page.wait_for_selector('[data-role="outcome"]', timeout=30000)
    p.page.wait_for_selector(ROWS, timeout=20000)


def names(p):
    return p.page.locator(f"{ROWS} [data-role=open]").all_inner_texts()


def preset(p, name):
    p.page.click(f'.ga-presets label[data-preset="{name}"]')


def wait_rows(p, n):
    if n == 0:
        p.page.wait_for_selector('[data-role="empty"]', timeout=20000)
    else:
        p.page.wait_for_function(f"document.querySelectorAll('{ROWS}').length === {n}", timeout=20000)


def wait_names(p, expected):
    """Wait until the table lists exactly these workouts (the row count alone can't tell two filters of one size apart)."""
    want = sorted(expected)
    try:
        p.page.wait_for_function(
            "(want) => JSON.stringify([...document.querySelectorAll(%r)].map((e) => e.textContent).sort()) === JSON.stringify(want)"
            % (ROWS + " [data-role=open]"), arg=want, timeout=20000)
    except sync_api.TimeoutError:
        raise AssertionError(f"the table never listed {want}; it lists {sorted(names(p))}") from None


def set_date(p, value):
    p.page.fill('[data-role="filter-date"]', value)
    p.page.dispatch_event('[data-role="filter-date"]', "change")


def bar(p):
    return p.page.locator('[data-role="selection"]').inner_text()


def pick(p, wid, **kw):
    p.page.locator(f'{ROWS}[data-id="{wid}"] [data-role="pick"]').click(**kw)


def checked(p, wid):
    return p.page.locator(f'{ROWS}[data-id="{wid}"] [data-role="pick"]').is_checked()


STEPS = '[data-role="step-preview"] .ga-steps li'
READ = '[data-role="step-preview"] [data-role="read-steps"]'


def open_steps(p, wid):
    """Open a row's step preview; when the panel says "Steps not read yet", press "Read from Garmin"."""
    p.page.locator(f'{ROWS}[data-id="{wid}"] [data-role="open"]').click()
    p.page.wait_for_selector(f"{STEPS}, {READ}", timeout=15000)
    if p.page.locator(READ).count():
        p.page.click(READ)
    p.page.wait_for_selector(STEPS, timeout=15000)


def has_route(server, method, path):
    """Whether the server already has this route (the server side of the review fix pack lands in parallel)."""
    spec = server.call("GET", "/openapi.json").json()
    return method.lower() in spec.get("paths", {}).get(path, {})


def recorder(p):
    """Every /api/ request of the page: (method, path, headers)."""
    seen = []
    p.page.on("request", lambda r: seen.append((r.method, "/api/" + r.url.split("/api/", 1)[1], dict(r.headers)))
              if "/api/" in r.url else None)
    return seen


def overlap(a, b):
    return not (a["x"] + a["width"] <= b["x"] or b["x"] + b["width"] <= a["x"]
                or a["y"] + a["height"] <= b["y"] or b["y"] + b["height"] <= a["y"])


# ----------------------------------------------------------------------------- refresh, table, presets, sort, steps
def test_refresh_table_presets_sort_and_step_preview(browser, server):
    ids = seed()
    p = open_tab(browser, server)
    try:
        assert sum(FakeGarmin.CALLS.values()) == 0                   # no Garmin call on page load
        assert p.page.locator('[data-role="empty"]').count() == 1
        expect(p.page.locator('.tabs a[data-tab="account"]')).to_have_attribute("aria-selected", "true")
        read_account(p)
        sync_api.expect(p.page.locator('[data-role="outcome"]')).to_contain_text("6 workouts")
        sync_api.expect(p.page.locator('[data-role="read-at"]')).to_contain_text("Read from Garmin at")
        wait_names(p, ["ALEX · Hills 10x200", "ALEX · Long 20 km", "ALEX · Tempo 8 km", "Easy jog",
                       "Strides"])                                         # Garmin-managed: hidden until shown
        assert names(p) == ["ALEX · Hills 10x200", "ALEX · Long 20 km", "ALEX · Tempo 8 km", "Easy jog", "Strides"]
        tempo = p.page.locator(f'{ROWS}[data-id="{ids["tempo"]}"]')
        sync_api.expect(tempo.locator(".c-last")).to_contain_text("Oct 1, 2026")
        sync_api.expect(tempo.locator(".c-next")).to_contain_text("Nov 10, 2026")
        sync_api.expect(tempo.locator(".c-source")).to_have_text("ALEX")
        preset(p, "alex")
        wait_rows(p, 3)
        preset(p, "unscheduled")
        wait_names(p, {"ALEX · Long 20 km", "Strides"})
        sync_api.expect(p.page.locator('[data-role="range-hint"]')).to_contain_text("Nov 4, 2025")
        preset(p, "created_before")
        set_date(p, "2025-06-01")
        wait_names(p, {"ALEX · Tempo 8 km", "ALEX · Long 20 km", "Easy jog"})
        preset(p, "unused_since")
        set_date(p, "2026-06-01")
        wait_names(p, {"ALEX · Long 20 km", "Easy jog", "Strides"})
        preset(p, "name")
        p.page.fill('[data-role="filter-text"]', "HILL")
        wait_rows(p, 1)
        assert p.page.locator('[data-role="filter-text"]').evaluate("el => el === document.activeElement")  # still typing
        preset(p, "source")
        p.page.select_option('[data-role="filter-source"]', "other")
        wait_rows(p, 2)
        p.page.select_option('[data-role="filter-source"]', "garmin_managed")
        wait_rows(p, 1)                                              # asked for by source: listed even when hidden
        preset(p, "everything")
        wait_rows(p, 5)
        p.page.click('[data-sort="name"]')                           # name, descending
        p.page.wait_for_function(f"document.querySelector('{ROWS} [data-role=open]').textContent === 'Strides'", timeout=20000)
        p.page.click('[data-sort="created"]')                        # oldest first
        p.page.wait_for_function(f"document.querySelector('{ROWS} [data-role=open]').textContent === 'Easy jog'", timeout=20000)
        # the step preview: one Garmin read, in the side panel (after "Read from Garmin" once the GET never reads Garmin)
        before = FakeGarmin.CALLS["get_workout_by_id"]
        open_steps(p, ids["tempo"])
        side = p.page.locator('[data-role="step-preview"]').inner_text()
        assert "ALEX · Tempo 8 km" in side and "Run · 800 m · 3:45–3:55 /km" in side and "Warm-up · 10:00" in side
        assert FakeGarmin.CALLS["get_workout_by_id"] == before + 1
        p.page.click('[data-role="close-side"]')
        sync_api.expect(p.page.locator('[data-role="step-preview"]')).to_be_hidden()
        # the Plan → Garmin tab is still there
        p.page.click('.tabs a[data-tab="plan"]')
        p.page.wait_for_selector('[data-role="ics-download"]', timeout=20000)
        sync_api.expect(p.page.locator('[data-pane="account"]')).to_be_hidden()
        assert "dry run" not in p.page.locator("main").inner_text().lower()
        assert FakeGarmin.CALLS["delete_workout"] == 0 and FakeGarmin.CALLS["upload_workout"] == 0
        assert p.errors == [] and p.external == []
    finally:
        p.close()


# ----------------------------------------------------------------------------- selection
def test_shift_click_ranges_and_garmin_managed_rules(browser, server):
    ids = seed()
    p = open_tab(browser, server)
    try:
        read_account(p)
        order = [ids[k] for k in ("hills", "long", "tempo", "coach", "easy", "strides")]
        coach = f'{ROWS}[data-id="{ids["coach"]}"]'
        assert p.page.locator(coach).count() == 0                   # off: Garmin-managed workouts are not listed
        assert p.page.locator('[data-role="total"]').inner_text().startswith("5 workouts match (of 6)")
        p.page.check('[data-role="show-managed"]')
        wait_rows(p, 6)
        expect(p.page.locator(f'{coach} [data-role="pick"]')).to_be_enabled()
        pick(p, order[0])
        pick(p, order[-1], modifiers=["Shift"])
        assert [checked(p, i) for i in order] == [True, True, True, False, True, True]     # the range skips managed
        assert bar(p).startswith("5 selected")
        assert "2 scheduled in the future" in bar(p) and "2 in the past" in bar(p)
        pick(p, ids["coach"])                                       # ticked by itself
        assert checked(p, ids["coach"]) and bar(p).startswith("6 selected")
        assert "3 scheduled in the future" in bar(p)
        pick(p, order[0])                                           # untick, then a range down to the last
        pick(p, order[-1], modifiers=["Shift"])
        assert [checked(p, i) for i in order] == [False, False, False, True, False, False]  # a range never unticks it either
        p.page.uncheck('[data-role="show-managed"]')                # hiding them drops them from the selection
        wait_rows(p, 5)
        assert bar(p).startswith("0 selected")
        expect(p.page.locator('[data-role="delete-selected"]')).to_be_disabled()
        assert p.errors == [] and p.external == []
    finally:
        p.close()


def test_select_all_filtered_across_pages_skips_garmin_managed(browser, server):
    alex = [add(f"ALEX · Rep {i:03d}") for i in range(205)]
    managed = [add(f"Coach {i}", managed=True) for i in range(2)]
    FakeGarmin.CALLS.clear()
    p = open_tab(browser, server, height=900)
    try:
        read_account(p)
        p.page.check('[data-role="show-managed"]')                  # listed, yet a select-all still skips them
        p.page.wait_for_function("document.querySelector('[data-role=total]').textContent.startsWith('207 ')", timeout=20000)
        expect(p.page.locator('[data-role="page"]')).to_have_text("Page 1 of 2", use_inner_text=True)
        assert p.page.locator(ROWS).count() == 200
        p.page.click('[data-role="select-all"]')
        p.page.wait_for_function("document.querySelector('[data-role=selection]').textContent.startsWith('205 selected')", timeout=20000)
        p.page.click('[data-role="next"]')
        p.page.wait_for_selector('[data-role="page"]:has-text("Page 2 of 2")', timeout=20000)
        assert p.page.locator(ROWS).count() == 7
        for wid in managed:
            assert not checked(p, wid)
        assert all(checked(p, w) for w in alex[200:])
        p.page.click('[data-role="invert"]')
        p.page.wait_for_function("document.querySelector('[data-role=selection]').textContent.startsWith('0 selected')", timeout=20000)
        assert not any(checked(p, w) for w in alex[200:])
        p.page.click('[data-role="select-all"]')
        p.page.wait_for_function("document.querySelector('[data-role=selection]').textContent.startsWith('205 selected')", timeout=20000)
        p.page.click('[data-role="clear"]')
        assert bar(p).startswith("0 selected")
        assert p.errors == [] and p.external == []
    finally:
        p.close()


# ----------------------------------------------------------------------------- delete
def test_the_phrase_gates_a_delete_over_ten_and_the_result_names_the_backup(browser, server):
    seed()
    doomed = [add(f"ALEX · Old {i:02d}", "2024-01-01T08:00:00.0") for i in range(9)]
    FakeGarmin.CALLS.clear()
    p = open_tab(browser, server)
    try:
        read_account(p)
        preset(p, "alex")
        wait_rows(p, 12)
        p.page.click('[data-role="select-all"]')
        p.page.wait_for_function("document.querySelector('[data-role=selection]').textContent.startsWith('12 selected')", timeout=20000)
        p.page.click('[data-role="delete-selected"]')
        p.page.wait_for_selector('[data-role="run-delete"]', timeout=20000)
        dlg = p.page.locator('[data-role="delete-flow"]')
        assert "What will change on Garmin" in dlg.inner_text() and "dry run" not in dlg.inner_text().lower()
        assert dlg.locator('tr[data-action="delete"]').count() == 12
        expect(dlg.locator('[data-role="delete-warnings"]')).to_contain_text("1 past calendar day goes too", use_inner_text=True)
        run = p.page.locator('[data-role="run-delete"]')
        expect(run).to_have_text("Delete 12 workouts", use_inner_text=True)
        expect(run).to_be_disabled()
        expect(dlg).to_contain_text("Type DELETE 12 to confirm", use_inner_text=True)
        for wrong in ("DELETE 1", "delete 12", "DELETE 12 "):
            p.page.fill('[data-role="confirm-phrase"]', wrong)
            expect(run).to_be_disabled()
        assert FakeGarmin.CALLS["delete_workout"] == 0
        p.page.fill('[data-role="confirm-phrase"]', "DELETE 12")
        expect(run).to_be_enabled()
        run.click()
        p.page.wait_for_selector('[data-role="delete-result"]', timeout=30000)
        expect(p.page.locator('[data-role="deleted"]')).to_contain_text("12 deleted", use_inner_text=True)
        text = p.page.locator('[data-role="backup-file"]').inner_text()
        file = text.split("Backup saved first: ")[1].split(".json")[0] + ".json"
        assert (server.folder / "garmin-backups" / file).is_file()
        assert not any(w in FakeGarmin.W for w in doomed) and len(FakeGarmin.W) == 3
        p.page.click('dialog footer [data-action="close"]')
        wait_rows(p, 0)                                              # ALEX only: none left, the cache followed
        assert bar(p).startswith("0 selected")
        assert p.errors == [] and p.external == []
    finally:
        p.close()


def _push(server, to):
    d = server.call("POST", "/api/garmin/dry-run", {"action": "push", "to": to}).json()
    etag = server.call("GET", "/api/workspace").json()["etag"]
    r = server.call("POST", "/api/garmin/push", {"dry_run_id": d["dry_run_id"]}, headers={"If-Match": etag})
    assert r.status_code == 200, r.text


def test_a_delete_clears_the_open_plans_links_and_names_its_backup(browser, server):
    _push(server, "2026-11-12")
    linked = {}
    for e in server.call("GET", "/api/calendar").json():
        if e.get("garmin"):
            linked.setdefault(e["garmin"]["workout_id"], []).append(e["id"])
    two = sorted(linked)[:2]
    assert len(two) == 2
    FakeGarmin.CALLS.clear()
    p = open_tab(browser, server)
    try:
        read_account(p)
        for wid in two:
            row = p.page.locator(f'{ROWS}[data-id="{wid}"]')
            assert row.locator(".c-linked").inner_text() == str(len(linked[wid]))
            pick(p, wid)
        assert "2 linked to sessions" in bar(p)
        p.page.click('[data-role="delete-selected"]')
        p.page.wait_for_selector('[data-role="run-delete"]', timeout=20000)
        n = len(linked[two[0]]) + len(linked[two[1]])
        assert f"{n} session" in p.page.locator('[data-role="warn-linked"]').inner_text()
        expect(p.page.locator('[data-role="warn-linked"]')).to_contain_text("will show as not on Garmin", use_inner_text=True)
        assert p.page.locator('[data-role="confirm-phrase"]').count() == 0
        expect(p.page.locator('[data-role="run-delete"]')).to_have_text("Delete 2 workouts", use_inner_text=True)
        p.page.click('[data-role="run-delete"]')
        p.page.wait_for_selector('[data-role="delete-result"]', timeout=30000)
        assert f"{n} links cleared" in p.page.locator('[data-role="deleted"]').inner_text()
        expect(p.page.locator('[data-role="backup-file"]')).to_contain_text("garmin-backup-", use_inner_text=True)
        now = {e["id"]: e.get("garmin") for e in server.call("GET", "/api/calendar").json()}
        for wid, entries in linked.items():
            for eid in entries:
                assert (now[eid] is None) == (wid in two), (wid, eid)
        assert all(wid not in FakeGarmin.W for wid in two)
        assert p.errors == [] and p.external == []
    finally:
        p.close()


# ----------------------------------------------------------------------------- restore
def test_restore_round_trip(browser, server):
    ids = seed()
    server.call("POST", "/api/garmin/library/refresh", {})
    pv = server.call("POST", "/api/garmin/delete/dry-run", {"ids": [ids["tempo"], ids["hills"]]}).json()
    res = server.call("POST", "/api/garmin/delete", {"dry_run_id": pv["dry_run_id"]}).json()
    file = Path(res["backup_file"]).name
    assert ids["tempo"] not in FakeGarmin.W
    p = open_tab(browser, server)
    try:
        assert "ALEX · Tempo 8 km" not in names(p)
        p.page.click('[data-role="restore"]')
        p.page.wait_for_selector(f'[data-role="backup-files"] tr[data-file="{file}"]', timeout=15000)
        expect(p.page.locator(f'tr[data-file="{file}"]')).to_contain_text("Before a delete", use_inner_text=True)
        p.page.click(f'tr[data-file="{file}"] [data-role="open-backup"]')
        p.page.wait_for_selector('[data-role="restore-rows"]', timeout=15000)
        expect(p.page.locator('[data-role="restore-preview"]')).to_be_disabled()
        expect(p.page.locator(f'[data-role="restore-rows"] tr[data-id="{ids["tempo"]}"] td').last).to_have_text("no", use_inner_text=True)
        p.page.click('[data-role="restore-all"]')
        expect(p.page.locator('[data-role="restore-preview"]')).to_have_text("See what will change (2 workouts)", use_inner_text=True)
        expect(p.page.locator('label[data-reschedule="future"] input')).to_be_checked()      # the default
        p.page.click('[data-role="restore-preview"]')
        p.page.wait_for_selector('[data-role="run-restore"]', timeout=20000)
        flow = p.page.locator('[data-role="restore-flow"]')
        assert "What will change on Garmin" in flow.inner_text() and "dry run" not in flow.inner_text().lower()
        assert flow.locator('tr[data-op="create"]').count() == 2
        assert flow.locator('tr[data-op="schedule"]').count() == 2     # Nov 10 and Dec 1; the past Oct 1 stays off
        run = p.page.locator('[data-role="run-restore"]')
        expect(run).to_have_text("Restore 2 workouts", use_inner_text=True)
        run.click()
        p.page.wait_for_selector('[data-role="restore-result"]', timeout=30000)
        expect(p.page.locator('[data-role="restored"]')).to_have_text("2 workouts uploaded · 2 days scheduled", use_inner_text=True)
        back = {w["workoutName"]: i for i, w in FakeGarmin.W.items()}
        assert "ALEX · Tempo 8 km" in back and "ALEX · Hills 10x200" in back
        assert sorted((v["workoutId"], v["date"]) for v in FakeGarmin.C.values() if v["workoutId"] in back.values()
                      and v["workoutId"] in (back["ALEX · Tempo 8 km"], back["ALEX · Hills 10x200"])) == sorted(
            [(back["ALEX · Tempo 8 km"], "2026-11-10"), (back["ALEX · Hills 10x200"], "2026-12-01")])
        p.page.click('dialog footer [data-action="close"]')
        p.page.wait_for_function(f"[...document.querySelectorAll('{ROWS} [data-role=open]')].some(b => b.textContent === 'ALEX · Tempo 8 km')",
                                 timeout=20000)
        assert p.errors == [] and p.external == []
    finally:
        p.close()


# ----------------------------------------------------------------------------- wave 3b review fix pack (web side)
SAME_NAME_MSG = "Garmin already has a workout named “ALEX · Tempo 8 km” with other steps."


def same_name_warning(p, name, faked):
    """Restore previews get `warning: "same_name"` + `message` on an upload whose name Garmin already has (server side of
    the fix pack). Until the server sends it, add it here by route interception, exactly where the server will."""
    def dry_run(route):
        resp = route.fetch()
        data = resp.json()
        if resp.ok and not any(r.get("warning") for r in data.get("rows", [])):
            for r in data["rows"]:
                if r["op"] == "create" and r["name"] == name:
                    r["warning"], r["message"] = "same_name", SAME_NAME_MSG
                    faked.append(r["workout_id"])
        route.fulfill(response=resp, json=data)
    p.page.route("**/api/garmin/restore/dry-run", dry_run)


def test_a_restore_is_a_read_its_preview_speaks_of_the_future_and_shows_a_same_name_warning(browser, server):
    ids = seed()
    server.call("POST", "/api/garmin/library/refresh", {})
    pv = server.call("POST", "/api/garmin/delete/dry-run", {"ids": [ids["tempo"], ids["hills"]]}).json()
    file = Path(server.call("POST", "/api/garmin/delete", {"dry_run_id": pv["dry_run_id"]}).json()["backup_file"]).name
    add("ALEX · Tempo 8 km", "2026-10-30T08:00:00.0", kinds=("warmup", "cooldown"))   # the same name, other steps
    server.call("POST", "/api/garmin/library/refresh", {})
    p = open_tab(browser, server)
    seen = recorder(p)
    faked = []
    same_name_warning(p, "ALEX · Tempo 8 km", faked)
    try:
        # a restore never writes the workspace: no If-Match, no "Saving…", not queued behind this window's writes
        assert p.js("""async () => { const a = await import('/api.js');
            return ['/api/garmin/restore', '/api/garmin/delete', '/api/garmin/library/12/read', '/api/garmin/restore/dry-run',
                    '/api/garmin/delete/dry-run'].map((u) => a.isWrite('POST', u, {})); }""") == [False, True, False, False, False]
        p.page.click('[data-role="restore"]')
        p.page.click(f'tr[data-file="{file}"] [data-role="open-backup"]', timeout=15000)
        p.page.wait_for_selector('[data-role="restore-rows"]', timeout=15000)
        row = p.page.locator(f'[data-role="restore-rows"] tr[data-id="{ids["tempo"]}"]')
        expect(row.locator("td").last).to_have_text("same name (steps compared in the preview)", use_inner_text=True)   # steps never read here
        p.page.click('[data-role="restore-all"]')
        p.page.click('[data-role="restore-preview"]')
        p.page.wait_for_selector('[data-role="run-restore"]', timeout=20000)
        flow = p.page.locator('[data-role="restore-flow"]')
        chips = flow.locator(".sync-chips").inner_text()
        assert "2 to upload" in chips and "2 days to schedule" in chips, chips          # the preview: future tense
        assert "uploaded" not in chips and "scheduled" not in chips, chips
        warned = flow.locator('tr[data-warning="same_name"]')
        assert warned.count() == 1 and "ALEX · Tempo 8 km" in warned.inner_text()
        assert "ga-warned" in warned.get_attribute("class")
        assert warned.locator('[data-role="row-warning"]').inner_text().strip().startswith("⚠")
        if faked:
            assert SAME_NAME_MSG in warned.locator('[data-role="row-warning"]').inner_text()
        assert ("1 workout is uploaded although Garmin already has one with the same name"
                in flow.locator('[data-role="restore-warnings"]').inner_text())
        p.page.click('[data-role="run-restore"]')
        p.page.wait_for_selector('[data-role="restore-result"]', timeout=30000)
        expect(p.page.locator('[data-role="restored"]')).to_have_text("2 workouts uploaded · 2 days scheduled", use_inner_text=True)  # the result: past
        runs = [hd for m, path, hd in seen if m == "POST" and path == "/api/garmin/restore"]
        assert len(runs) == 1 and "if-match" not in {k.lower() for k in runs[0]}, runs
        assert p.errors == [] and p.external == []
        if faked:
            warnings.warn("restore preview warning same_name: the server doesn't send it yet, faked by route interception")
    finally:
        p.close()


def test_the_bar_counts_selected_workouts_the_filter_hides(browser, server):
    ids = seed()
    for i in range(200):
        add(f"ALEX · Rep {i:03d}")
    FakeGarmin.CALLS.clear()
    p = open_tab(browser, server, height=900)

    def bar_is(text):
        p.page.wait_for_function("t => document.querySelector('[data-role=selection]').textContent === t", arg=text, timeout=20000)

    try:
        read_account(p)
        preset(p, "name")
        p.page.fill('[data-role="filter-text"]', "Easy")
        wait_rows(p, 1)                                              # one page: its rows are the filter
        pick(p, ids["easy"])
        bar_is("1 selected · 1 in the past")
        preset(p, "alex")                                            # 203 rows, two pages: the filter's ids
        p.page.wait_for_selector('[data-role="page"]:has-text("Page 1 of 2")', timeout=20000)
        bar_is("1 selected (1 not shown) · 1 in the past")
        assert "not in the current filter" in p.page.locator('[data-role="not-shown"]').get_attribute("title")
        preset(p, "everything")
        bar_is("1 selected · 1 in the past")
        preset(p, "unscheduled")                                     # Easy jog ran on Feb 1, 2026
        wait_rows(p, 200)
        bar_is("1 selected (1 not shown) · 1 in the past")
        preset(p, "alex")
        p.page.wait_for_selector('[data-role="page"]:has-text("Page 1 of 2")', timeout=20000)
        p.page.click('[data-role="select-all"]')
        p.page.wait_for_function("document.querySelector('[data-role=selection]').textContent.startsWith('204 selected (1 not shown)')",
                                 timeout=20000)
        p.page.click('[data-role="clear"]')
        bar_is("0 selected")
        assert p.errors == [] and p.external == []
    finally:
        p.close()


def test_the_restore_picker_has_the_library_presets_on_the_files_rows(browser, server):
    ids = seed()
    server.call("POST", "/api/garmin/library/refresh", {})
    everything = server.call("POST", "/api/garmin/backup", {"scope": "all"}).json()["file"]
    pv = server.call("POST", "/api/garmin/delete/dry-run", {"ids": [ids["tempo"], ids["hills"]]}).json()
    server.call("POST", "/api/garmin/delete", {"dry_run_id": pv["dry_run_id"]})
    p = open_tab(browser, server)
    R = '[data-role="restore-rows"] tbody tr'

    def shown():
        return {int(i) for i in p.page.locator(R).evaluate_all("rs => rs.map(r => r.dataset.id)")}

    def rpreset(name):
        p.page.click(f'[data-role="restore-presets"] label[data-rpreset="{name}"]')

    def selection():
        return p.page.locator('[data-role="restore-selection"]').inner_text()

    try:
        p.page.click('[data-role="restore"]')
        p.page.click(f'tr[data-file="{everything}"] [data-role="open-backup"]', timeout=15000)
        p.page.wait_for_selector('[data-role="restore-rows"]', timeout=15000)
        labels = p.page.locator('[data-role="restore-presets"] label').all_inner_texts()
        assert labels == ["Name contains…", "Source", "Created before…", "Scheduled from…", "Everything"]
        expect(p.page.locator('label[data-rpreset="everything"] input')).to_be_checked()
        assert shown() == set(ids.values())
        expect(p.page.locator(f'{R}[data-id="{ids["coach"]}"] [data-role="restore-pick"]')).to_be_disabled()
        # scheduled on or after today (Nov 4, 2026), then up to Nov 30
        rpreset("scheduled")
        expect(p.page.locator('[data-role="restore-filter-from"]')).to_have_value("2026-11-04")
        assert shown() == {ids["tempo"], ids["hills"], ids["coach"]}
        p.page.fill('[data-role="restore-filter-to"]', "2026-11-30")
        p.page.dispatch_event('[data-role="restore-filter-to"]', "change")
        assert shown() == {ids["tempo"], ids["coach"]}
        expect(p.page.locator('[data-role="restore-all"]')).to_have_text("Select the 1 that can be restored", use_inner_text=True)
        p.page.click('[data-role="restore-all"]')                    # the filtered rows only, never Garmin-managed
        assert selection() == "1 selected"
        # created before
        rpreset("created_before")
        p.page.fill('[data-role="restore-filter-date"]', "2026-01-01")
        p.page.dispatch_event('[data-role="restore-filter-date"]', "change")
        assert shown() == {ids["tempo"], ids["long"], ids["easy"]}
        # name contains: typing keeps the focus; a selection the filter hides is counted
        rpreset("name")
        p.page.locator('[data-role="restore-filter-text"]').press_sequentially("HILL")
        assert shown() == {ids["hills"]}
        assert p.page.locator('[data-role="restore-filter-text"]').evaluate("el => el === document.activeElement")
        assert selection() == "1 selected (1 not shown)"
        p.page.click('[data-role="restore-missing"]')
        assert selection() == "2 selected (1 not shown)"
        # source: Garmin-managed rows stay disabled, and so do the buttons
        rpreset("source")
        p.page.select_option('[data-role="restore-filter-source"]', "garmin_managed")
        assert shown() == {ids["coach"]}
        expect(p.page.locator(f'{R} [data-role="restore-pick"]')).to_be_disabled()
        expect(p.page.locator('[data-role="restore-all"]')).to_be_disabled()
        expect(p.page.locator('[data-role="restore-missing"]')).to_be_disabled()
        p.page.select_option('[data-role="restore-filter-source"]', "alex")
        assert shown() == {ids["tempo"], ids["hills"], ids["long"]}
        p.page.click('[data-role="restore-missing"]')                # those of the filter not on Garmin: Tempo, Hills
        assert selection() == "2 selected"
        rpreset("everything")
        assert len(shown()) == 6
        expect(p.page.locator('[data-role="restore-preview"]')).to_have_text("See what will change (2 workouts)", use_inner_text=True)
        p.page.click('[data-role="restore-preview"]')
        p.page.wait_for_selector('[data-role="run-restore"]', timeout=20000)
        assert p.page.locator('[data-role="restore-flow"] tr[data-op="create"]').count() == 2
        assert p.errors == [] and p.external == []
    finally:
        p.close()


def test_the_step_preview_sits_below_the_presets_at_960_and_beside_the_table_at_1920(browser, server):
    ids = seed()
    for i in range(14):
        add(f"ALEX · Filler {i:02d}")
    for width in (960, 1920):
        p = open_tab(browser, server, width=width, height=900)
        try:
            if width == 960:
                read_account(p)
            p.page.locator(f'{ROWS}[data-id="{ids["strides"]}"]').scroll_into_view_if_needed()
            open_steps(p, ids["strides"])
            p.page.wait_for_timeout(200)
            side = settled_box(p.page.locator('[data-role="step-preview"]'))
            presets = settled_box(p.page.locator(".ga-presets"))
            tools = settled_box(p.page.locator(".ga-lib .ga-tools"))
            table = settled_box(p.page.locator('table[data-role="library"]'))
            assert not overlap(side, presets) and not overlap(side, tools), (width, side, presets, tools)
            if width == 960:
                assert side["y"] >= tools["y"] + tools["height"] and side["y"] + side["height"] <= table["y"], (side, tools, table)
                assert side["width"] > 600                           # the table's width, above it
                assert 0 <= side["y"] < 900                          # brought into view
            else:
                assert side["x"] >= table["x"] + table["width"] and not overlap(side, table), (side, table)
            assert p.no_sideways_scroll()
            assert p.errors == [] and p.external == []
        finally:
            p.close()


def test_the_delete_result_lists_what_was_not_deleted_and_the_errors_apart(browser, server):
    ids = seed()
    p = open_tab(browser, server)
    seen = recorder(p)
    try:
        read_account(p)
        pick(p, ids["easy"])
        pick(p, ids["strides"])
        p.page.click('[data-role="delete-selected"]')
        p.page.wait_for_selector('[data-role="run-delete"]', timeout=20000)
        expect(p.page.locator('[data-role="delete-flow"] .sync-chips')).to_have_text("2 to delete", use_inner_text=True)
        FakeGarmin.fail_at("delete_workout", 2, "429")
        p.page.click('[data-role="run-delete"]')
        p.page.wait_for_selector('[data-role="delete-result"]', timeout=30000)
        res = p.page.locator('[data-role="delete-result"]')
        expect(res.locator("h3")).to_have_text("Done, with 1 error.", use_inner_text=True)
        nd = res.locator('[data-role="not-deleted"]')
        expect(nd.locator("h4")).to_have_text("1 workout was not deleted:", use_inner_text=True)
        assert nd.locator("li").all_inner_texts() == ["Strides"]
        errs = res.locator('[data-role="errors"]')
        expect(errs.locator("h4")).to_have_text("1 error", use_inner_text=True)
        assert errs.locator("li").count() == 1 and "429" in errs.locator("li").inner_text()
        assert nd.locator('[data-role="errors"]').count() == 0      # two lists, not one
        runs = [hd for m, path, hd in seen if m == "POST" and path == "/api/garmin/delete"]
        assert len(runs) == 1 and "if-match" in {k.lower() for k in runs[0]}, runs  # a delete stays a write
        assert p.errors == [] and p.external == []
    finally:
        p.close()


DETAIL = re.compile(r"/api/garmin/library/\d+$")
READ_POST = re.compile(r"/api/garmin/library/(\d+)/read$")


def not_read_yet(p, faked):
    """Until the server's GET stops reading Garmin and POST …/{id}/read exists: answer the GET "not read yet" and the
    POST with what the old GET reads (one Garmin call), by route interception."""
    def get(route):
        if route.request.method != "GET":
            route.fallback()
            return
        wid = int(route.request.url.rsplit("/", 1)[1])
        w = FakeGarmin.W[wid]
        faked.append(wid)
        route.fulfill(json={"id": wid, "name": w["workoutName"], "source": "other", "steps": None, "from": None})

    def read(route):
        resp = route.fetch(url=route.request.url[:-len("/read")], method="GET", post_data="")
        route.fulfill(response=resp)
    p.page.route(DETAIL, get)
    p.page.route(READ_POST, read)


def test_the_step_preview_reads_garmin_only_on_the_button(browser, server):
    ids = seed()
    ready = has_route(server, "post", "/api/garmin/library/{workout_id}/read")
    p = open_tab(browser, server)
    seen = recorder(p)
    faked = []
    if not ready:
        not_read_yet(p, faked)
    try:
        read_account(p)
        before = FakeGarmin.CALLS["get_workout_by_id"]
        p.page.locator(f'{ROWS}[data-id="{ids["strides"]}"] [data-role="open"]').click()
        p.page.wait_for_selector(READ, timeout=15000)
        side = p.page.locator('[data-role="step-preview"]')
        assert "Steps not read yet" in side.inner_text() and side.locator(".ga-steps li").count() == 0
        assert FakeGarmin.CALLS["get_workout_by_id"] == before                # opening the panel never calls Garmin
        p.page.click(READ)
        p.page.wait_for_selector(STEPS, timeout=15000)
        assert FakeGarmin.CALLS["get_workout_by_id"] == before + 1
        assert "Steps read from Garmin." in side.inner_text() and "Run · 800 m · 3:45–3:55 /km" in side.inner_text()
        assert p.page.locator(READ).count() == 0
        posts = [hd for m, path, hd in seen if m == "POST" and READ_POST.search(path)]
        assert len(posts) == 1 and "if-match" not in {k.lower() for k in posts[0]}, posts   # a read for the workspace
        assert not any("fresh=" in path for _, path, _ in seen)              # no fresh=true anywhere
        assert p.errors == [] and p.external == []
        if faked:
            warnings.warn("step preview: the server's GET still reads Garmin and POST …/read is missing; "
                          "both answered by route interception")
    finally:
        p.close()


# ----------------------------------------------------------------------------- errors
def test_a_429_is_shown_and_nothing_retries(browser, server):
    seed()
    p = open_tab(browser, server)
    try:
        FakeGarmin.fail_at("get_workouts", 1, "429")
        p.page.click('[data-role="refresh"]')
        p.page.wait_for_selector('[data-role="notice"]', timeout=20000)
        notice = p.page.locator('[data-role="notice"]')
        assert "429" in notice.inner_text() and "won't retry" in notice.inner_text()
        assert "callout warn" in notice.get_attribute("class")
        assert FakeGarmin.CALLS["get_workouts"] == 1                       # never retried
        assert p.page.locator('[data-role="empty"]').count() == 1
        expect(p.page.locator('[data-role="refresh"]')).to_be_enabled()
        assert p.errors == [] and p.external == []
    finally:
        p.close()


# ----------------------------------------------------------------------------- screenshots (ALEX_SCREENSHOTS)
@pytest.mark.screenshots                              # only with ALEX_SCREENSHOTS: python dev/screenshots.py
def test_screenshots_of_the_tab(browser, server):
    shots = os.environ.get("ALEX_SCREENSHOTS")
    if not shots:
        pytest.skip("set ALEX_SCREENSHOTS to save the screenshots")
    out = Path(shots)
    out.mkdir(parents=True, exist_ok=True)
    ids = seed()
    for i, name in enumerate(["5x1000 @ 3:50", "Long 24 km ½", "MLR 16 km", "Tempo 10 km @ HMP", "8x400 (90% rec)",
                              "Progression 12 km", "Easy 8 km + strides", "3x3 km @ MP", "Hills 12x200",
                              "Recovery 6 km", "Fartlek 10x1 min"]):
        add(f"ALEX · {name}", f"2025-0{1 + i % 9}-1{i % 9}T08:00:00.0", [f"2026-{10 + i % 3:02d}-{10 + i:02d}"])
    server.call("POST", "/api/garmin/library/refresh", {})
    pv = server.call("POST", "/api/garmin/delete/dry-run", {"ids": [ids["tempo"], ids["hills"], ids["long"]]}).json()
    file = Path(server.call("POST", "/api/garmin/delete", {"dry_run_id": pv["dry_run_id"]}).json()["backup_file"]).name
    add("ALEX · Tempo 8 km", "2026-10-30T08:00:00.0", kinds=("warmup", "cooldown"))   # same name, other steps
    server.call("POST", "/api/garmin/library/refresh", {})
    assert server.call("POST", "/api/garmin/backup", {"scope": "alex"}).status_code == 200      # the "in a backup" marks
    for scheme in ("light", "dark"):
        for width in (1920, 960):
            p = open_tab(browser, server, scheme=scheme, width=width, height=1000)
            same_name_warning(p, "ALEX · Tempo 8 km", [])
            try:
                tag = f"{width}-{scheme}"
                rows = p.page.locator(ROWS)
                rows.nth(1).locator('[data-role="pick"]').click()
                rows.nth(4).locator('[data-role="pick"]').click(modifiers=["Shift"])
                open_steps(p, int(rows.nth(2).get_attribute("data-id")))
                p.page.wait_for_timeout(300)
                p.page.screenshot(path=str(out / f"table-panel-{tag}.png"))
                p.page.click('[data-role="close-side"]')
                p.page.click('[data-role="select-all"]')
                p.page.wait_for_timeout(500)
                p.page.click('[data-role="delete-selected"]')
                p.page.wait_for_selector('[data-role="run-delete"]', timeout=20000)
                p.page.fill('[data-role="confirm-phrase"]', "DELETE")
                p.page.wait_for_timeout(300)
                p.page.screenshot(path=str(out / f"delete-preview-{tag}.png"))
                p.page.click('dialog footer [data-action="close"]')
                # the restore picker with a preset, then the preview
                p.page.click('[data-role="restore"]')
                p.page.click(f'tr[data-file="{file}"] [data-role="open-backup"]', timeout=15000)
                p.page.wait_for_selector('[data-role="restore-rows"]', timeout=15000)
                p.page.click('[data-role="restore-presets"] label[data-rpreset="scheduled"]')
                p.page.click('[data-role="restore-all"]')
                p.page.click('[data-role="restore-presets"] label[data-rpreset="name"]')
                p.page.locator('[data-role="restore-filter-text"]').press_sequentially("tempo")
                p.page.wait_for_timeout(200)
                p.page.screenshot(path=str(out / f"restore-pick-preset-{tag}.png"))
                p.page.click('[data-role="restore-presets"] label[data-rpreset="everything"]')
                p.page.click('[data-role="restore-all"]')
                p.page.click('[data-role="restore-preview"]')
                p.page.wait_for_selector('[data-role="run-restore"]', timeout=20000)
                p.page.wait_for_timeout(300)
                p.page.screenshot(path=str(out / f"restore-preview-{tag}.png"))
                p.page.click('dialog footer [data-action="close"]')
                # a delete stopped by a 429: what was not deleted and the errors, apart
                for k in "AB":
                    add(f"zz Throwaway {k} {tag}", "2026-10-30T08:00:00.0")
                read_account(p)
                preset(p, "name")
                p.page.fill('[data-role="filter-text"]', "Throwaway")
                p.page.wait_for_function(f"[...document.querySelectorAll('{ROWS} [data-role=open]')].some(b => b.textContent.endsWith('{tag}'))", timeout=20000)
                for wid in [i for i, w in FakeGarmin.W.items() if w["workoutName"].endswith(tag)]:
                    pick(p, wid)
                p.page.click('[data-role="delete-selected"]')
                p.page.wait_for_selector('[data-role="run-delete"]', timeout=20000)
                FakeGarmin.fail_at("delete_workout", 2, "429")
                p.page.click('[data-role="run-delete"]')
                p.page.wait_for_selector('[data-role="delete-result"]', timeout=30000)
                p.page.wait_for_timeout(300)
                p.page.screenshot(path=str(out / f"delete-result-{tag}.png"))
                p.page.click('dialog footer [data-action="close"]')
                assert p.no_sideways_scroll()
                assert p.errors == [] and p.external == []
            finally:
                FakeGarmin.FAILS.clear()
                p.close()


# ----------------------------------------------------------------------------- the range beside Refresh, the backup before a delete (D-W217, D-W219)
def test_the_refresh_reads_the_calendar_range_picked_beside_it(browser, server):
    seed()
    p = open_tab(browser, server)
    try:
        frm, to = p.page.locator('[data-role="range-from"]'), p.page.locator('[data-role="range-to"]')
        assert frm.input_value() == "2025-11-04" and to.input_value() == "2027-11-04"     # today ± 1 year
        refresh = p.page.locator('[data-role="refresh"]')
        p.page.fill('[data-role="range-to"]', "2029-12-01")                                # over 3 years
        expect(refresh).to_be_disabled()
        expect(p.page.locator('[data-role="range-error"]')).to_have_count(1)
        p.page.fill('[data-role="range-from"]', "2026-06-01")
        p.page.fill('[data-role="range-to"]', "2026-12-31")
        expect(refresh).to_be_enabled()
        expect(p.page.locator('[data-role="range-error"]')).to_have_count(0)
        read_account(p)
        cache = json.loads((server.folder / "garmin-cache" / "library.json").read_text(encoding="utf-8"))
        assert cache["calendar_range"] == {"from": "2026-06-01", "to": "2026-12-31"}
        expect(p.page.locator('[data-role="read-at"]')).to_contain_text("Jun 1, 2026", use_inner_text=True)
        assert p.errors == [] and p.external == []
    finally:
        p.close()


def test_a_delete_covered_by_a_full_backup_offers_to_read_garmin_again(browser, server):
    ids = seed()
    server.call("POST", "/api/garmin/backup", {})
    p = open_tab(browser, server)
    try:
        read_account(p)
        pick(p, ids["tempo"])
        p.page.click('[data-role="delete-selected"]')
        p.page.wait_for_selector('[data-role="run-delete"]', timeout=20000)
        note = p.page.locator('[data-role="backup-note"]')
        expect(note).to_contain_text("unchanged since", use_inner_text=True)
        expect(p.page.locator('[data-role="read-again"]')).not_to_be_checked()
        FakeGarmin.CALLS.clear()
        p.page.click('[data-role="run-delete"]')
        p.page.wait_for_selector('[data-role="delete-result"]', timeout=30000)
        expect(p.page.locator('[data-role="backup-file"]')).to_contain_text("copied from garmin-backup-", use_inner_text=True)
        assert FakeGarmin.CALLS.get("get_workout_by_id", 0) == 0 and ids["tempo"] not in FakeGarmin.W
        p.page.click('dialog footer [data-action="close"]')
        pick(p, ids["hills"])                                         # ticked: read again
        p.page.click('[data-role="delete-selected"]')
        p.page.wait_for_selector('[data-role="read-again"]', timeout=20000)
        p.page.check('[data-role="read-again"]')
        p.page.click('[data-role="run-delete"]')
        p.page.wait_for_selector('[data-role="delete-result"]', timeout=30000)
        assert "copied from" not in p.page.locator('[data-role="backup-file"]').inner_text()
        assert FakeGarmin.CALLS.get("get_workout_by_id", 0) >= 1
        assert p.errors == [] and p.external == []
    finally:
        p.close()
