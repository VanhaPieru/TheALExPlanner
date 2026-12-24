"""WP12 end-to-end test of the Sync view in a real browser (Playwright + Chromium) against the real API and the fake
in-memory Garmin (tests/fakes.py): no network, never the real token folder (ALEX_GARMIN_TOKENSTORE points at a
throw-away folder), never the real backup (garmin_tools.backup is replaced by a stub that writes a file).
Skipped like tests/test_web_e2e.py when Playwright, Chromium or uvicorn are missing. Server and browser clocks are
fixed at Nov 4, 2026.

Checked: the status (no Garmin call), a dry run with its table, push of exactly that dry run (Garmin and the links
change, the backup runs first), a second dry run with nothing to do, the button disabled after an edit, the login
form after a 401 with the 429 message, and no sideways scroll in the dry-run table at 960 px. Saves one screenshot of the dry run to
ALEX_SCREENSHOTS when set.
"""
import datetime as dt
import os
import shutil
import sys
from pathlib import Path

import pytest

pytest.importorskip("playwright.sync_api", reason="Playwright is not installed (test-only)")
pytest.importorskip("uvicorn", reason="uvicorn is not installed")
from playwright.sync_api import expect  # noqa: E402

import fakes  # noqa: E402
from test_web_e2e import Page, Server  # noqa: E402  (the browser fixture is conftest's, one per run)

FakeGarmin = fakes.install()
from alex import garmin as G  # noqa: E402
from alex import garmin_sync as GS  # noqa: E402
from alex import garmin_tools  # noqa: E402

NOW = dt.datetime(2026, 11, 4, 9, 30, 0)
TODAY = "2026-11-04"
TO = "2026-12-01"                     # the view's default: today + 4 weeks - 1 day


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
    backups = []

    def fake_backup(client, out_dir, **k):
        out_dir.mkdir(parents=True, exist_ok=True)
        p = out_dir / "garmin-backup-e2e.json"
        p.write_text("{}", encoding="utf-8")
        backups.append(p)
        return p
    monkeypatch.setattr(garmin_tools, "backup", fake_backup)
    folder = tmp_path / "data"
    shutil.copytree(template_folder, folder)
    srv = Server(folder, tmp_path / "cfg", clock=lambda: NOW)
    srv.tokens, srv.backups = tokens, backups
    yield srv
    srv.stop()
    FakeGarmin.reset()
    GS.reset()


def open_sync(browser, server, width=1366, height=1400):
    p = Page(browser, server, width=width, height=height, now=NOW.isoformat())
    p.go("#/sync")
    p.page.wait_for_selector('[data-role="pending"]', timeout=15000)
    return p


def live(server, to=TO):
    return [e for e in server.call("GET", "/api/calendar").json()
            if not e["frozen"] and TODAY <= e["date"] <= to]


def test_dry_run_then_push_exactly_that_dry_run(browser, server):
    p = open_sync(browser, server)
    try:
        n = len(live(server))
        assert p.page.locator('[data-role="pending"]').inner_text().startswith(str(len(live(server, "9999"))))
        assert p.page.locator('[data-role="to"]').input_value() == TO
        p.page.click('[data-role="dry-run"]')
        p.page.wait_for_selector('[data-role="dry-run-result"]', timeout=20000)
        assert p.page.locator('tr[data-op="schedule"]').count() == n
        assert p.page.locator('tr[data-op="create"]').count() > 0
        assert FakeGarmin.W == {} and FakeGarmin.C == {}                        # a dry run changes nothing
        expect(p.page.locator('[data-role="execute"]')).to_be_enabled()
        expect(p.page.locator('[data-role="dry-run"]')).to_have_text("Push to Garmin…", use_inner_text=True)          # no "dry run" on screen
        assert p.page.locator('[data-role="execute"]').inner_text().startswith("Send ")
        assert p.page.locator('[data-role="execute"]').inner_text().endswith(" changes to Garmin")
        assert "dry run" not in p.page.locator("main").inner_text().lower()
        shots = os.environ.get("ALEX_SCREENSHOTS")
        if shots:
            p.page.screenshot(path=str(Path(shots) / "wp12-sync-dry-run.png"), full_page=True)
        p.page.click('[data-role="execute"]')
        p.page.wait_for_selector('[data-role="outcome"]', timeout=20000)
        assert len(FakeGarmin.C) == n and len(server.backups) == 1
        assert all(e["garmin"] for e in live(server))
        assert p.page.locator('[data-role="last-push"]').inner_text() != "—"
        p.page.click('[data-role="dry-run"]')
        p.page.wait_for_selector('[data-role="dry-run-result"]', timeout=20000)
        assert p.page.locator('[data-role="dry-run-result"] tbody tr').count() == 0
        expect(p.page.locator('[data-role="execute"]')).to_be_disabled()
        assert p.errors == [] and p.external == []
    finally:
        p.close()


def test_an_edit_after_the_dry_run_disables_the_push(browser, server):
    p = open_sync(browser, server)
    try:
        p.page.click('[data-role="dry-run"]')
        p.page.wait_for_selector('[data-role="execute"]:not([disabled])', timeout=20000)
        e = live(server)[0]
        body = {k: v for k, v in e.items() if k not in ("garmin", "frozen", "frozen_snapshot")}
        body["note"] = "edited after the dry run"
        p.js("""async ([id, body]) => { await window.alex.api.put('/api/calendar/' + id, body); }""", [e["id"], body])
        p.page.wait_for_selector('[data-role="execute"][disabled]', timeout=15000)
        p.page.fill('[data-role="to"]', "2026-11-20")
        p.page.dispatch_event('[data-role="to"]', "change")
        expect(p.page.locator('[data-role="execute"]')).to_be_disabled()
        assert FakeGarmin.W == {}
    finally:
        p.close()


def test_a_missing_login_offers_the_login_form_and_a_429_says_to_wait(browser, server, monkeypatch):
    (server.tokens / GS.TOKEN_FILE).unlink()
    tries = []

    def login(self, tokenstore=None):
        tries.append(1)
        raise sys.modules["garminconnect"].GarminConnectTooManyRequestsError("429")
    monkeypatch.setattr(FakeGarmin, "login", login)
    p = open_sync(browser, server)
    try:
        p.page.click('[data-role="dry-run"]')
        p.page.wait_for_selector('[data-role="notice"]', timeout=15000)
        p.page.click('[data-role="notice"] button')
        p.page.fill("#garmin-email", "someone@example.com")
        p.page.fill("#garmin-password", "not-a-real-password")
        p.page.click('dialog footer [data-action="login"]')
        p.page.wait_for_selector('[data-role="login-message"]', timeout=15000)
        assert "429" in p.page.locator('[data-role="login-message"]').inner_text() and tries == [1]
        expect(p.page.locator("#garmin-email")).to_have_value("someone@example.com")
        expect(p.page.locator("#garmin-password")).to_have_value("")
    finally:
        p.close()


def test_the_dry_run_table_has_no_sideways_scroll_at_960_px(browser, server):
    p = open_sync(browser, server, width=960, height=900)
    try:
        p.page.click('[data-role="dry-run"]')
        p.page.wait_for_selector('[data-role="dry-run-result"]', timeout=20000)
        assert p.no_sideways_scroll()
    finally:
        p.close()


def stored(p, server, **want):
    """Wait until the settings are stored. (Not in the page: wait_for_function takes an async function's promise for a
    yes, so it waits for nothing. And time.sleep would hold up the page's own requests, which go through this process.)"""
    for _ in range(200):
        s = server.call("GET", "/api/settings").json()
        if all(s.get(k) == v for k, v in want.items()):
            return
        p.page.wait_for_timeout(100)
    raise AssertionError({k: s.get(k) for k in want})


def slow_settings(p, ms=700):
    p.js("""(ms) => { const f = window.fetch; window.fetch = async (u, o) => {
        if (o && o.method === 'PUT' && String(u).includes('/api/settings')) await new Promise((r) => setTimeout(r, ms));
        return f(u, o); }; }""", ms)


def test_leaving_while_an_option_is_being_saved_asks_first(browser, server):
    """Two boxes ticked one after the other are two saves: a reload before the second one began used to drop it."""
    p = open_sync(browser, server)
    asked = []
    try:
        p.page.on("dialog", lambda d: (asked.append(d.type), d.dismiss()))
        slow_settings(p)
        p.page.locator('[data-role="backup-first"]').uncheck()
        p.page.locator('[data-role="cleanup"]').check()
        p.js("setTimeout(() => location.reload(), 0)")
        p.page.wait_for_timeout(300)
        stored(p, server, garmin_backup_first=False, garmin_cleanup=True)
        assert asked == ["beforeunload"]
        p.page.wait_for_timeout(500)
        p.page.reload()                                                      # all saved: nothing is asked
        p.page.wait_for_selector('[data-role="backup-first"]', timeout=15000)
        expect(p.page.locator('[data-role="cleanup"]')).to_be_checked()
        assert asked == ["beforeunload"] and p.errors == []
    finally:
        p.close()


def test_the_push_options_follow_a_change_made_elsewhere(browser, server):
    """What another window changed in the settings shows here, and an option ticked here doesn't put the old ones back; a
    refused save doesn't stop the next."""
    p = open_sync(browser, server)
    try:
        backup, cleanup = p.page.locator('[data-role="backup-first"]'), p.page.locator('[data-role="cleanup"]')
        cleanup.check()
        stored(p, server, garmin_cleanup=True)
        p.page.wait_for_timeout(500)

        def elsewhere(**new):
            s = server.call("GET", "/api/settings").json()
            assert server.call("PUT", "/api/settings", {**s, **new}).status_code == 200
        elsewhere(garmin_cleanup=False, workspace_name="Second window")
        backup.uncheck()                                                     # not seen here yet: refused
        p.page.locator("dialog[open] footer button.primary").click()
        expect(cleanup).not_to_be_checked()
        expect(backup).to_be_checked()
        backup.uncheck()
        stored(p, server, garmin_backup_first=False, garmin_cleanup=None, workspace_name="Second window")
    finally:
        p.close()


def test_the_two_push_options_are_remembered(browser, server):
    """D-W148, D-W149: "Back up Garmin first" is on and "Clean up past workouts" off at first; a change is saved at
    once as a workspace setting, shown again after a reload, and the dry run says what the backup will do."""
    p = open_sync(browser, server)
    try:
        backup, cleanup = p.page.locator('[data-role="backup-first"]'), p.page.locator('[data-role="cleanup"]')
        expect(backup).to_be_checked()
        expect(cleanup).not_to_be_checked()
        backup.uncheck()
        cleanup.check()
        stored(p, server, garmin_backup_first=False, garmin_cleanup=True)
        p.go("#/sync")
        p.page.reload()
        p.page.wait_for_selector('[data-role="backup-first"]', timeout=15000)
        expect(p.page.locator('[data-role="backup-first"]')).not_to_be_checked()
        expect(p.page.locator('[data-role="cleanup"]')).to_be_checked()
        p.page.click('[data-role="dry-run"]')
        p.page.wait_for_selector('[data-role="dry-run-result"]', timeout=20000)
        expect(p.page.locator('[data-role="backup-note"]')).to_have_attribute("data-reason", "first")   # forced, whatever the box says
        p.page.locator('[data-role="backup-first"]').check()
        stored(p, server, garmin_backup_first=None)
        assert p.errors == [] and p.external == []
    finally:
        p.close()


def test_the_ics_download_has_its_own_date_range(browser, server):
    """D-W169: the .ics panel has From / To (default today + 4 weeks, like the push) and "No end date"; the link
    downloads only that range; an end before the start hides the link."""
    p = open_sync(browser, server)
    try:
        link = p.page.locator('[data-role="ics-download"]')
        assert p.page.locator('[data-role="ics-from"]').input_value() == TODAY
        assert p.page.locator('[data-role="ics-to"]').input_value() == TO
        assert link.get_attribute("href") == f"/api/export/ics?from={TODAY}&to={TO}"
        p.page.check('[data-role="ics-all"]')
        expect(p.page.locator('[data-role="ics-to"]')).to_be_disabled()
        assert p.page.locator('[data-role="ics-download"]').get_attribute("href") == f"/api/export/ics?from={TODAY}"
        p.page.uncheck('[data-role="ics-all"]')
        p.page.fill('[data-role="ics-from"]', "2026-11-10")
        p.page.dispatch_event('[data-role="ics-from"]', "change")
        href = p.page.locator('[data-role="ics-download"]').get_attribute("href")
        assert href == f"/api/export/ics?from=2026-11-10&to={TO}"
        text = server.call("GET", href).text
        dates = {e["date"].replace("-", "") for e in server.call("GET", "/api/calendar").json()
                 if "2026-11-10" <= e["date"] <= TO}
        assert set(__import__("re").findall(r"DTSTART;VALUE=DATE:(\d{8})", text)) == dates and dates
        p.page.fill('[data-role="ics-to"]', "2026-11-05")
        p.page.dispatch_event('[data-role="ics-to"]', "change")
        assert p.page.locator('[data-role="ics-download"]').count() == 0
        expect(p.page.locator(".sync-top")).to_contain_text("before the start", use_inner_text=True)
        assert p.errors == [] and p.external == []
    finally:
        p.close()


def test_another_athlete_with_the_same_garmin_account_is_named_above_the_list(browser, server, monkeypatch):
    from alex import garmin_shared
    monkeypatch.setattr(garmin_shared, "others", lambda *a: [garmin_shared.Other("Jamie", True, {1})])
    p = open_sync(browser, server, width=960, height=900)
    try:
        p.page.click('[data-role="dry-run"]')
        warning = p.page.locator('[data-role="dry-run-result"] [data-role="shared-account"]')
        expect(warning).to_contain_text("The workouts Jamie's plan is linked to are left alone", timeout=20000)
        assert p.no_sideways_scroll()
    finally:
        p.close()
