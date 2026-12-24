"""QoL-21 G4 in the browser (docs/sync.md#login, #life-of-the-calendar, #google-calendar,
docs/garmin-and-google.md#google-calendar; D-W328, D-W329): Settings → Google calendar (the guided setup, Connect, the
calendar, start times, the notes options) and Sync → Plan → Google calendar (Check what will change, Update Google
calendar). Real API, the fake in-memory Google (tests/fakes.py ``FakeGoogle``, installed as the transport) and the
in-memory password store: no network, never Google, never the user's config.
The plan is the tracked fixture tests/fixtures/workspace_wpd.json plus a few future sessions, one athlete ("Alex"),
clocks fixed at Wed Nov 4, 2026. Desktop only: 1920 and 960 px, light and dark; one French check.

Checked: the Google tab is hidden until a client is set up; the setup dialog refuses a file that is not a Desktop client
and keeps a good one; Connect opens the consent page (window.open is recorded, never followed) and the panel follows
the login by itself; the calendar is created and shows how to share it; the start times and the notes options save;
the first check lists every session as an Add, Update puts them on the fake Google (with the toast), a second check
says there is nothing to do; a moved, changed, removed and Google-edited event show as Move / Change / Remove / Edited
in Google with before and after; a calendar deleted on Google offers *Create it again*; another Google account is
refused before anything is written; the screens fit at 1920 and 960 px in both colour schemes and in French. With
ALEX_SCREENSHOTS=<folder> the screens are saved there."""
import datetime as dt
import json
import os
import re
import urllib.parse
from pathlib import Path

import pytest

pytest.importorskip("playwright.sync_api", reason="Playwright is not installed (test-only)")
pytest.importorskip("uvicorn", reason="uvicorn is not installed")
pytest.importorskip("cryptography")
pytest.importorskip("keyring")
from playwright.sync_api import expect  # noqa: E402

import fakes  # noqa: E402
from athlete_env import make_folder  # noqa: E402
from conftest import ROOT  # noqa: E402
from test_web_e2e import Page, Server  # noqa: E402  (the browser fixture is conftest's, one per run)
from test_web_e2e_french import CLIPPED  # noqa: E402

from alex import athletes as A  # noqa: E402
from alex import google_cal as GC  # noqa: E402
from alex import google_sync as GS  # noqa: E402

FIXTURE = ROOT / "tests" / "fixtures" / "workspace_wpd.json"
NOW = dt.datetime(2026, 11, 4, 9, 30, 0)
TZ = dt.timezone(dt.timedelta(hours=-5))
#: sessions added to the fixture (it has few after Nov 4): one per day, so a move never lands on another session
PLAIN = [("c_g40001", "2026-11-06", "wo_ga", 8), ("c_g40002", "2026-11-10", "wo_vo2", 11),
         ("c_g40003", "2026-11-12", "wo_ga", 10), ("c_g40004", "2026-11-14", "wo_ga", 8),
         ("c_g40005", "2026-11-17", "wo_vo2", 12)]
TIMES = {"mon": None, "tue": "06:30", "wed": None, "thu": "06:30", "fri": None, "sat": None, "sun": "08:00", "pm": "18:00"}
PANEL = '[data-role="google-panel"]'
ROWS = '[data-role="google-preview"] tbody tr[data-kind]'
NAME = "ALEX – runs"


def sid(session_id):
    import hashlib
    return hashlib.sha1(f"session:{session_id}".encode()).hexdigest()


@pytest.fixture
def fake(monkeypatch):
    f = fakes.install_google()
    GS.reset()
    monkeypatch.setattr(GS, "_tz", TZ)
    monkeypatch.setattr(GS, "_sleep", lambda s: None)
    yield f
    GC.set_transport(None)
    GC.reset()
    GS.reset()


@pytest.fixture
def server(tmp_path, fake):
    data = json.loads(FIXTURE.read_text(encoding="utf-8"))
    for e in data["calendar"]:
        e["garmin"] = None
    for session_id, date, wo, km in PLAIN:
        data["calendar"].append({"id": session_id, "date": date, "sport": "run", "workout": wo, "km": km, "from_plan": None,
                                 "overrides": {}, "removed": [], "added": [], "halfway": None, "note": None,
                                 "strength": None, "week": None, "phase": None, "garmin": None, "frozen": False,
                                 "custom_steps": None, "actual": None})
    data["garmin_sync"] = {"last_push": None, "last_pull": None}
    data["settings"]["event_times"] = dict(TIMES)
    folder = tmp_path / "data"
    folder.mkdir()
    (folder / "workspace.json").write_text(json.dumps(data, ensure_ascii=False, indent=1), encoding="utf-8")
    cfg = tmp_path / "cfg"
    A.add("Alex", folder, cfg_dir=cfg)
    srv = Server(folder, cfg, clock=lambda: NOW)
    yield srv
    srv.stop()


# --------------------------------------------------------------------------- helpers
def shot(p, name, element=None):
    """ALEX_SCREENSHOTS=<folder>: save a screenshot (the page, or one element when it sits below the fold)."""
    folder = os.environ.get("ALEX_SCREENSHOTS")
    if folder:
        Path(folder).mkdir(parents=True, exist_ok=True)
        target = str(Path(folder) / f"{name}.png")
        if element:
            p.page.locator(element).screenshot(path=target)
        else:
            p.page.screenshot(path=target)


_PAGES = []         # the page of the test running: waiting must keep it served (see wait_for)


def wait_for(fn, what, timeout=45.0):
    """Poll ``fn`` until it is truthy. While waiting the browser page is *pumped* (``wait_for_timeout``): Playwright's
    sync API answers the page's intercepted requests (Page's route handler) only while the test is inside one of its
    calls, so a plain sleep here would freeze every request the page made and the thing waited for would never happen."""
    import time
    end = time.time() + timeout
    while time.time() < end:
        v = fn()
        if v:
            return v
        try:
            _PAGES[-1].page.wait_for_timeout(100)
        except Exception:
            time.sleep(0.1)
    raise AssertionError(f"timed out waiting for {what}")


def api(server, method, path, body=None, status=200):
    r = server.call(method, path, body)
    assert r.status_code == status, f"{method} {path}: {r.status_code} {r.text}"
    return r.json()


def connect_api(server, fake, account=None):
    """The user at Google's consent screen, without the browser: the callback with what Google would send."""
    url = api(server, "POST", "/api/google/connect", {})["auth_url"]
    q = fake.authorize(url, account=account)
    r = server.call("GET", "/api/google/callback?" + urllib.parse.urlencode(q))
    assert r.status_code == 200, r.text


def ready(server, fake, calendar=True, connect=True):
    """Google set up (and connected, and the calendar made) through the API."""
    api(server, "POST", "/api/google/client", fake.client_file())
    if connect:
        connect_api(server, fake)
    if calendar:
        api(server, "POST", "/api/google/calendar", {"name": NAME})


def status(server):
    return api(server, "GET", "/api/google/status")


def open_page(browser, server, hash_, ready_selector, width=1920, scheme="light", locale="en-US", height=1100):
    p = Page(browser, server, scheme=scheme, width=width, height=height, now=NOW.isoformat(), locale=locale)
    _PAGES.append(p)
    try:
        p.go(hash_)
        p.page.wait_for_selector(ready_selector, timeout=40000)
    except BaseException:
        p.close()
        raise
    return p


def toast_text(p):
    return p.page.locator("#toasts .toast .msg").all_inner_texts()


def wait_toast(p, pattern):
    rx = re.compile(pattern)
    wait_for(lambda: any(rx.search(x) for x in toast_text(p)), f"a toast like {pattern}: {toast_text(p)}")


def check(p, scroll_ok=True):
    if scroll_ok:
        assert p.no_sideways_scroll()
    assert p.js(CLIPPED) == []


# --------------------------------------------------------------------------- the whole way (test 14)
def test_the_whole_way_setup_connect_calendar_check_update(browser, server, fake):
    p = open_page(browser, server, "#/settings", f"{PANEL} [data-action='google-setup']")
    try:
        p.keep_toasts()
        # not set up: one line and Set up…; no Google tab on Sync
        assert "Share your runs on a Google calendar" in p.page.locator(PANEL).inner_text()
        assert p.page.locator(f"{PANEL} [data-action='google-connect']").count() == 0
        p.go("#/sync")
        p.page.wait_for_selector('.tabs a[data-tab="plan"]')
        assert p.page.locator('.tabs a[data-tab="google"]').count() == 0
        p.go("#/sync?tab=google")                         # the deep link falls back to the first tab while it is hidden
        p.page.wait_for_selector('.tabs a[data-tab="plan"].on')
        p.go("#/settings")
        p.page.wait_for_selector(f"{PANEL} [data-action='google-setup']")

        # the guided setup: a file that is not a Desktop client is refused, the real one is kept
        p.page.click(f"{PANEL} [data-action='google-setup']")
        dlg = p.page.locator("dialog")
        dlg.wait_for(state="visible")
        assert dlg.locator("ol.google-steps > li").count() == 5
        assert dlg.locator("[data-role='link-1']").get_attribute("href").startswith("https://console.cloud.google.com/")
        shot(p, "qol21-g4-setup-dialog")
        p.page.set_input_files("dialog [data-role='client-file']",
                               files=[{"name": "web.json", "mimeType": "application/json",
                                       "buffer": json.dumps({"web": {"client_id": "x"}}).encode()}])
        msg = dlg.locator("[data-role='setup-message']")
        expect(msg).to_be_visible(timeout=10000)
        assert "Desktop app" in msg.inner_text()
        assert status(server)["client"] is False
        p.page.set_input_files("dialog [data-role='client-file']",
                               files=[{"name": "client_secret.json", "mimeType": "application/json",
                                       "buffer": json.dumps(fake.client_file()).encode()}])
        p.page.wait_for_selector("dialog", state="detached", timeout=10000)
        assert status(server)["client"] is True
        wait_toast(p, r"Google client is saved")
        connect = p.page.locator(f"{PANEL} [data-action='google-connect']")
        expect(connect).to_be_visible(timeout=10000)

        # the Google tab now exists on Sync
        p.go("#/sync")
        p.page.wait_for_selector('.tabs a[data-tab="google"]')
        p.go("#/settings")
        p.page.wait_for_selector(f"{PANEL} [data-action='google-connect']")

        # Connect: the consent page is opened in a new tab (recorded here, never followed); the panel follows the login
        p.js("() => { window.__opened = []; window.open = (u) => { window.__opened.push(u); return null; }; }")
        p.page.click(f"{PANEL} [data-action='google-connect']")
        p.page.wait_for_function("() => window.__opened.length === 1")
        url = p.js("() => window.__opened[0]")
        assert url.startswith("https://accounts.google.com/") and "code_challenge_method=S256" in url
        expect(p.page.locator(f"{PANEL} [data-role='waiting']")).to_be_visible()
        q = fake.authorize(url)
        r = server.call("GET", "/api/google/callback?" + urllib.parse.urlencode(q))
        assert r.status_code == 200 and "Connected to Google" in r.text
        account = p.page.locator(f"{PANEL} [data-role='account']")
        expect(account).to_have_text("runner@example.com", timeout=40000)
        wait_toast(p, r"Connected to Google as runner@example.com")

        # create the calendar (the default name), then how to share it
        create = p.page.locator(f"{PANEL} [data-role='create-calendar']")
        expect(create).to_be_visible()
        assert p.page.locator(f"{PANEL} [data-role='calendar-name']").input_value() == NAME
        create.click()
        expect(p.page.locator(f"{PANEL} [data-role='calendar-line']")).to_have_text(f"“{NAME}”", timeout=40000)
        assert status(server)["calendar"]["name"] == NAME
        assert len(fake.calendars) == 1
        share = p.page.locator(f"{PANEL} [data-role='share-how']")
        assert share.get_attribute("open") is not None                  # open right after it was made
        assert "Share with specific people" in share.inner_text()
        assert "Google Calendar's own settings" in p.page.locator(f"{PANEL} [data-role='share']").inner_text()
        assert share.locator("a").get_attribute("href").startswith("https://calendar.google.com/")

        # start times (the fixture has some: change Tuesday and clear Sunday) and the notes options save
        tue = p.page.locator(f"{PANEL} [data-role='time-tue']")
        assert tue.input_value() == "06:30"
        tue.fill("7:05")
        tue.press("Tab")
        wait_for(lambda: api(server, "GET", "/api/workspace")["workspace"]["settings"]["event_times"]["tue"] == "07:05", "Tuesday's time")
        assert tue.input_value() == "07:05"
        sun = p.page.locator(f"{PANEL} [data-role='time-sun']")
        sun.fill("")
        sun.press("Tab")
        wait_for(lambda: api(server, "GET", "/api/workspace")["workspace"]["settings"]["event_times"]["sun"] is None, "Sunday's time")
        tue.fill("7:75")
        tue.press("Tab")
        assert p.js("s => !document.querySelector(s).checkValidity()", f"{PANEL} [data-role='time-tue']")
        assert api(server, "GET", "/api/workspace")["workspace"]["settings"]["event_times"]["tue"] == "07:05"
        tue.fill("07:05")
        tue.press("Tab")
        p.page.locator(f"{PANEL} [data-role='session-notes']").check()
        wait_for(lambda: status(server)["session_notes"] is True, "Session notes")
        p.page.locator(f"{PANEL} [data-role='week-notes']").uncheck()
        wait_for(lambda: status(server)["week_notes"] is False, "Week notes")
        p.page.locator(f"{PANEL} [data-role='week-notes']").check()
        p.page.locator(f"{PANEL} [data-role='session-notes']").uncheck()
        wait_for(lambda: status(server)["week_notes"] is True and status(server)["session_notes"] is False, f"the options back {status(server)}")

        # Sync → Plan → Google calendar: check, update, nothing left to do
        p.go("#/sync?tab=google")
        p.page.wait_for_selector("[data-role='google-check']:not([disabled])", timeout=40000)
        assert p.page.locator(".tabs a[data-tab='google']").get_attribute("aria-selected") == "true"
        assert NAME in p.page.locator("[data-role='calendar-line']").inner_text()
        assert p.page.locator("[data-role='account']").inner_text() == "runner@example.com"
        p.page.click("[data-role='google-check']")
        p.page.wait_for_selector(ROWS, timeout=40000)
        rows = p.page.locator(ROWS)
        n = rows.count()
        assert n >= 5
        assert p.page.locator(f"{ROWS}[data-kind='add']").count() == n         # the first check: everything is an Add
        assert p.page.locator("[data-role='chip-add']").inner_text() == f"{n} to add"
        assert not fake.events(status(server)["calendar"]["id"])               # nothing was written by the check
        shot(p, "qol21-g4-sync-check-1920-light")
        apply = p.page.locator("[data-role='google-apply']")
        assert apply.inner_text() == f"Update Google calendar ({n} changes)"
        apply.click()
        wait_toast(p, rf"Google calendar updated: {n} added, 0 changed, 0 removed\.")
        cid = status(server)["calendar"]["id"]
        events = fake.events(cid)
        assert len(events) == n and sid("c_g40001") in events
        expect(p.page.locator("[data-role='outcome-counts']")).to_contain_text(f"{n} added")
        wait_for(lambda: status(server)["last_sync"] and status(server)["out_of_date"] is False, "the status")
        expect(p.page.locator("[data-role='out-of-date']")).to_have_text("up to date")
        p.page.click("[data-role='google-check']")
        expect(p.page.locator("[data-role='nothing']")).to_be_visible(timeout=40000)
        assert p.page.locator("[data-role='google-apply']").is_disabled()
        assert p.page.locator("[data-role='google-apply']").inner_text() == "Nothing to update"
        assert p.errors == [] and p.external == []
    finally:
        p.close()


# --------------------------------------------------------------------------- the rows
def sync_all(server):
    p = api(server, "POST", "/api/google/preview", {})
    api(server, "POST", "/api/google/apply", {"preview_id": p["preview_id"]})


def move_session(server, session_id, date, **fields):
    cal = api(server, "GET", "/api/calendar")
    e = next(x for x in cal if x["id"] == session_id)
    r = server.call("PUT", f"/api/calendar/{session_id}", {**e, "date": date, **fields})
    assert r.status_code == 200, r.text


def test_move_change_remove_and_edited_rows_show_before_and_after(browser, server, fake):
    ready(server, fake)
    sync_all(server)
    cid = status(server)["calendar"]["id"]
    move_session(server, "c_g40002", "2026-11-11")                      # Tue Nov 10 → Wed Nov 11: a Move
    move_session(server, "c_g40003", "2026-11-12", km=14)               # a Thursday, longer: a Change (steps / length)
    api(server, "DELETE", "/api/calendar/c_g40004")                     # a Remove
    fake.user_edit(sid("c_g40005"), summary="Something else")           # Edited in Google (plan unchanged)
    fake.user_add(summary="Dentist", start={"date": "2026-11-20"}, end={"date": "2026-11-21"})   # not ours
    p = open_page(browser, server, "#/sync?tab=google", "[data-role='google-check']:not([disabled])")
    try:
        p.page.click("[data-role='google-check']")
        p.page.wait_for_selector(ROWS, timeout=40000)
        kinds = {k: p.page.locator(f"{ROWS}[data-kind='{k}']").count() for k in ("add", "change", "move", "edited", "remove")}
        assert kinds["move"] == 1 and kinds["remove"] == 1 and kinds["edited"] == 1 and kinds["change"] >= 1, kinds
        move = p.page.locator(f"{ROWS}[data-kind='move']")
        assert move.locator("[data-role='before-after']").inner_text() == "Tue, Nov 10 → Wed, Nov 11"
        assert "the session moved" in move.inner_text()
        edited = p.page.locator(f"{ROWS}[data-kind='edited']")
        assert "put back" in edited.inner_text()
        assert "1 event on the calendar was not made by the app" in p.page.locator("[data-role='foreign']").inner_text()
        groups = p.page.locator("[data-role='google-preview'] tr.group-row").all_inner_texts()
        assert any("Move" in g and "1 event" in g for g in groups), groups
        shot(p, "qol21-g4-sync-rows-1920-light")
        total = sum(kinds.values())
        p.page.click("[data-role='google-apply']")
        wait_toast(p, rf"Google calendar updated: {kinds['add']} added, {kinds['change'] + kinds['move'] + kinds['edited']} changed, "
                      rf"{kinds['remove']} removed\.")
        live = fake.events(cid)
        assert sid("c_g40004") not in live and live[sid("c_g40005")]["summary"] != "Something else"
        assert total >= 4
        assert p.errors == [] and p.external == []
    finally:
        p.close()


def test_a_change_to_the_plan_after_the_check_asks_to_check_again(browser, server, fake):
    ready(server, fake)
    p = open_page(browser, server, "#/sync?tab=google", "[data-role='google-check']:not([disabled])")
    try:
        p.page.click("[data-role='google-check']")
        p.page.wait_for_selector(ROWS, timeout=40000)
        api(server, "DELETE", "/api/calendar/c_g40004")                  # another window edits the plan
        p.page.click("[data-role='google-apply']")                      # a stale check: refused, nothing written
        notice = p.page.locator("[data-role='notice']")
        expect(notice).to_be_visible(timeout=40000)
        assert "check again" in notice.inner_text()
        assert not fake.events(status(server)["calendar"]["id"])
        assert p.page.locator("[data-role='google-apply']").count() == 0   # the old check is gone
    finally:
        p.close()


def test_a_stop_still_says_what_was_done(browser, server, fake):
    ready(server, fake)
    p = open_page(browser, server, "#/sync?tab=google", "[data-role='google-check']:not([disabled])")
    try:
        p.page.click("[data-role='google-check']")
        p.page.wait_for_selector(ROWS, timeout=40000)
        n_events = p.page.locator(ROWS).count()
        fake.fail_at("events.insert", 3, "429")
        fake.fail_at("events.insert", 4, "429")                          # twice in a row: the app stops
        p.page.click("[data-role='google-apply']")
        out = p.page.locator("[data-role='google-outcome']")
        expect(out).to_be_visible(timeout=40000)
        assert out.get_attribute("data-stopped") == "rate_limited"
        assert "too many requests" in out.inner_text() and "What was done stays done" in out.inner_text()
        assert "2 added" in p.page.locator("[data-role='outcome-counts']").inner_text()
        wait_toast(p, r"update stopped")
        # a new check lists the rest and finishes without duplicates
        p.page.click("[data-role='google-check']")
        p.page.wait_for_selector(ROWS, timeout=40000)
        p.page.click("[data-role='google-apply']")
        expect(p.page.locator("[data-role='google-outcome']")).to_have_attribute("data-stopped", "", timeout=40000)
        assert len(fake.events(status(server)["calendar"]["id"])) == n_events
    finally:
        p.close()


# --------------------------------------------------------------------------- sync.md#life-of-the-calendar
def test_a_calendar_deleted_on_google_offers_to_create_it_again(browser, server, fake):
    ready(server, fake)
    sync_all(server)
    old = status(server)["calendar"]["id"]
    fake.calendars.clear()                                              # deleted in Google by hand
    p = open_page(browser, server, "#/sync?tab=google", "[data-role='google-check']:not([disabled])")
    try:
        p.keep_toasts()
        p.page.click("[data-role='google-check']")
        notice = p.page.locator("[data-role='notice']")
        expect(notice).to_be_visible(timeout=40000)
        assert f"“{NAME}”" in notice.inner_text() or NAME in notice.inner_text()
        assert "isn't on Google any more" in notice.inner_text()
        assert "Replace the client file" in notice.inner_text()            # R1: another project first
        assert notice.locator("[data-role='to-settings']").count() == 1     # where the client file is replaced
        shot(p, "qol21-g4-calendar-gone-1920-light")
        notice.locator("[data-role='create-again']").click()
        dlg = p.page.locator("dialog")
        dlg.wait_for(state="visible")
        assert "shared again" in dlg.inner_text()                           # R1: Create it again asks first
        dlg.locator("button[data-action='false']").click()
        p.page.wait_for_selector("dialog", state="detached")
        assert old not in fake.calendars and not fake.calendars             # Cancel: nothing made
        notice.locator("[data-role='create-again']").click()
        p.page.locator("dialog button[data-action='true']").click()
        wait_toast(p, r"New calendar .* created")
        new = wait_for(lambda: (lambda c: c if c and c["id"] != old else None)(status(server)["calendar"]), "the new calendar")
        assert len(fake.calendars) == 1 and new["name"] == NAME
        expect(p.page.locator("[data-role='notice']")).to_contain_text("Share it again")
        p.page.click("[data-role='google-check']")                      # and the new calendar gets every event
        p.page.wait_for_selector(ROWS, timeout=40000)
        assert p.page.locator(f"{ROWS}[data-kind='add']").count() == p.page.locator(ROWS).count()
    finally:
        p.close()


def test_another_google_account_is_named_and_nothing_is_written(browser, server, fake):
    ready(server, fake)
    sync_all(server)
    api(server, "POST", "/api/google/disconnect", {})
    connect_api(server, fake, account="other@example.com")              # the user logged in with another account
    assert status(server)["account_mismatch"] is True
    written = len(fake.LOG)
    p = open_page(browser, server, "#/settings", f"{PANEL} [data-role='google-status']")
    try:
        notice = p.page.locator(f"{PANEL} [data-role='notice'][data-source='status']")
        expect(notice).to_be_visible(timeout=40000)
        text = notice.inner_text()
        assert "runner@example.com" in text and "other@example.com" in text
        assert notice.locator("[data-role='connect-that']").inner_text() == "Connect runner@example.com"
        assert notice.locator("[data-role='use-new']").inner_text() == "Use a new calendar in other@example.com"
        p.go("#/sync?tab=google")
        p.page.wait_for_selector("[data-role='google-sync'] [data-role='notice'][data-source='status']")
        assert p.page.locator("[data-role='google-check']").is_disabled()            # no check against the wrong account
        assert len(fake.LOG) == written                                              # not a single Google call
    finally:
        p.close()


def test_disconnect_forget_and_remove_ask_first(browser, server, fake):
    ready(server, fake)
    sync_all(server)
    cid = status(server)["calendar"]["id"]
    n = len(fake.events(cid))
    p = open_page(browser, server, "#/settings", f"{PANEL} [data-action='google-disconnect']")
    try:
        p.keep_toasts()
        p.page.click(f"{PANEL} [data-action='google-remove-calendar']")
        dlg = p.page.locator("dialog")
        dlg.wait_for(state="visible")
        assert NAME in dlg.inner_text() and "can't be undone" in dlg.inner_text()
        assert n > 1 and f"and its {n} events" in dlg.inner_text()           # review m6: the count
        dlg.locator("button[data-action='false']").click()               # Cancel: still there
        p.page.wait_for_selector("dialog", state="detached")
        assert cid in fake.calendars
        p.page.click(f"{PANEL} [data-action='google-remove-calendar']")
        p.page.locator("dialog button[data-action='true']").click()
        wait_toast(p, r"deleted from Google")
        wait_for(lambda: status(server)["calendar"] is None, "the calendar to be forgotten here")
        assert cid not in fake.calendars
        p.page.click(f"{PANEL} [data-action='google-disconnect']")
        wait_toast(p, r"Disconnected")
        expect(p.page.locator(f"{PANEL} [data-action='google-connect']")).to_be_visible(timeout=40000)
        assert status(server)["connected"] is False and status(server)["client"] is True
        p.page.click(f"{PANEL} [data-action='google-forget-client']")
        p.page.locator("dialog button[data-action='true']").click()
        expect(p.page.locator(f"{PANEL} [data-action='google-setup']")).to_be_visible(timeout=40000)
        assert status(server)["client"] is False
        assert p.errors == [] and p.external == []
    finally:
        p.close()


# --------------------------------------------------------------------------- layout
@pytest.mark.parametrize("scheme", ["light", "dark"])
def test_the_screens_fit_at_1920_and_960(browser, server, fake, scheme):
    ready(server, fake)
    sync_all(server)
    move_session(server, "c_g40002", "2026-11-11")
    api(server, "DELETE", "/api/calendar/c_g40004")
    fake.user_edit(sid("c_g40005"), summary="Something else")
    for width in (1920, 960):
        p = open_page(browser, server, "#/settings", f"{PANEL} [data-action='google-disconnect']", width=width, scheme=scheme)
        try:
            p.dom_quiet(PANEL)
            check(p)
            box = p.page.locator(f"{PANEL} .google-time-row").bounding_box()
            panel = p.page.locator(PANEL).bounding_box()
            assert box["x"] >= panel["x"] and box["x"] + box["width"] <= panel["x"] + panel["width"] + 1
            shot(p, f"qol21-g4-settings-{width}-{scheme}", PANEL)
            p.page.click(f"{PANEL} [data-action='google-replace-client']")
            p.page.locator("dialog").wait_for(state="visible")
            assert "second PC" in p.page.locator("dialog [data-role='note-1']").inner_text()      # R1: the same file
            assert "every PC" in p.page.locator("dialog [data-role='note-4']").inner_text()
            assert p.js("(() => { const d = document.querySelector('dialog[open]'); return d.scrollWidth <= d.clientWidth + 1; })()")
            assert p.js(CLIPPED) == []
            shot(p, f"qol21-g4-setup-{width}-{scheme}")
            p.page.keyboard.press("Escape")
            p.page.wait_for_selector("dialog", state="detached")
            p.go("#/sync?tab=google")
            p.page.wait_for_selector("[data-role='google-check']:not([disabled])")
            p.page.click("[data-role='google-check']")
            p.page.wait_for_selector(ROWS, timeout=40000)
            p.dom_quiet("[data-role='google-sync']")
            check(p)
            wrap = p.page.locator("[data-role='google-preview'] .sync-table-wrap")
            assert p.js("el => el.scrollWidth <= el.clientWidth + 1", wrap.element_handle())      # the table needs no side scroll
            shot(p, f"qol21-g4-sync-{width}-{scheme}")
            assert p.errors == [] and p.external == []
        finally:
            p.close()


def test_french(browser, server, fake):
    ready(server, fake)
    sync_all(server)
    move_session(server, "c_g40002", "2026-11-11")
    api(server, "DELETE", "/api/calendar/c_g40004")
    fake.user_edit(sid("c_g40005"), summary="Something else")
    p = open_page(browser, server, "#/settings", f"{PANEL} [data-action='google-disconnect']", locale="fr-CA")
    try:
        p.dom_quiet(PANEL)
        text = p.page.locator(PANEL).inner_text()
        assert "Agenda Google" in text and "Heures de début des événements" in text and "Se déconnecter" in text
        assert "Séances en PM" in text and "Notes de semaine" in text and "Comment le partager avec votre famille" in text
        check(p)
        shot(p, "qol21-g4-settings-fr-1920-light", PANEL)
        p.go("#/sync?tab=google")
        p.page.wait_for_selector("[data-role='google-check']:not([disabled])")
        assert p.page.locator(".tabs a[data-tab='google']").inner_text() == "Plan → agenda Google"
        assert p.page.locator("[data-role='google-check']").inner_text() == "Vérifier les changements"
        p.page.click("[data-role='google-check']")
        p.page.wait_for_selector(ROWS, timeout=40000)
        body = p.page.locator("[data-role='google-preview']").inner_text()
        assert "Déplacer" in body and "Retirer" in body and "Modifié dans Google" in body and "la séance a été déplacée" in body
        assert p.page.locator("[data-role='google-apply']").inner_text().startswith("Mettre à jour l'agenda Google (")
        p.dom_quiet("[data-role='google-sync']")
        check(p)
        shot(p, "qol21-g4-sync-fr-1920-light")
        assert p.errors == [] and p.external == []
    finally:
        p.close()
