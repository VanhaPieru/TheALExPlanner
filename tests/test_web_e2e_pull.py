"""WP18a end-to-end tests of the Sync → Changes on Garmin tab (#/sync?tab=pull,
docs/garmin-and-google.md#changes-on-garmin) in a real browser (Playwright + Chromium) against the real API and the fake
in-memory Garmin (tests/fakes.py): no network, never the real token folder (ALEX_GARMIN_TOKENSTORE points at a
throw-away folder). The plan is the tracked fixture tests/fixtures/workspace_wpd.json with its Garmin links cleared,
pushed once through the API; then runs are moved and removed on the fake Garmin "by hand". Server and browser clocks are
fixed at Wed Nov 4, 2026. Desktop only: 1920 px and 960 px, light and dark.

Checked: no Garmin call when the tab opens; Check shows one row per change with the proposed choice; a choice, Take all
and Keep all change the Apply button and the weeks that change; Apply writes the plan (one undoable change, the toast,
the result naming the backup) and never Garmin; Ctrl+Z undoes it; Cancel writes nothing; the push dry run says a push
would undo the moves and links to the tab; no sideways scroll and no clipped button at both widths in both schemes; a
French smoke check. With ALEX_SCREENSHOTS set, saves the tab at 1920 and 960 px in light and dark, and in French.
"""
import datetime as dt
import json
import os
from pathlib import Path

import pytest

pytest.importorskip("playwright.sync_api", reason="Playwright is not installed (test-only)")
pytest.importorskip("uvicorn", reason="uvicorn is not installed")
from playwright.sync_api import expect  # noqa: E402

import fakes  # noqa: E402
from conftest import ROOT  # noqa: E402
from test_web_e2e import Page, Server  # noqa: E402  (the browser fixture is conftest's, one per run)
from test_web_e2e_french import CLIPPED  # noqa: E402

FakeGarmin = fakes.install()
from alex import garmin as G  # noqa: E402
from alex import garmin_sync as GS  # noqa: E402
from alex import garmin_tools  # noqa: E402

FIXTURE = ROOT / "tests" / "fixtures" / "workspace_wpd.json"
NOW = dt.datetime(2026, 11, 4, 9, 30, 0)
TODAY = "2026-11-04"
ROWS = '[data-role="pull-result"] table.pull-table tbody tr'
#: sessions added to the fixture (it has few after Nov 4): one per day, so a move never lands on another session
PLAIN = [("c_pe0001", "2026-11-06", "wo_ga", 8), ("c_pe0002", "2026-11-10", "wo_vo2", 11),
         ("c_pe0003", "2026-11-12", "wo_ga", 10), ("c_pe0004", "2026-11-14", "wo_ga", 8),
         ("c_pe0005", "2026-11-17", "wo_vo2", 12)]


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
    data = json.loads(FIXTURE.read_text(encoding="utf-8"))
    for e in data["calendar"]:
        e["garmin"] = None
    for sid, date, wo, km in PLAIN:
        data["calendar"].append({"id": sid, "date": date, "sport": "run", "workout": wo, "km": km, "from_plan": None,
                                 "overrides": {}, "removed": [], "added": [], "halfway": None, "note": None,
                                 "strength": None, "week": None, "phase": None, "garmin": None, "frozen": False,
                                 "custom_steps": None, "actual": None})
    data["garmin_sync"] = {"last_push": None, "last_pull": None}
    folder = tmp_path / "data"
    folder.mkdir()
    (folder / "workspace.json").write_text(json.dumps(data, ensure_ascii=False, indent=1), encoding="utf-8")
    srv = Server(folder, tmp_path / "cfg", clock=lambda: NOW)
    yield srv
    srv.stop()
    FakeGarmin.reset()
    GS.reset()


# ----------------------------------------------------------------------------- the plan, pushed, then changed on Garmin
def etag(server):
    return server.call("GET", "/api/workspace").json()["etag"]


def calendar(server):
    return {e["id"]: e for e in server.call("GET", "/api/calendar").json()}


def push(server, to="2026-12-06"):
    d = server.call("POST", "/api/garmin/dry-run", {"action": "push", "to": to}).json()
    r = server.call("POST", "/api/garmin/push", {"dry_run_id": d["dry_run_id"]}, headers={"If-Match": etag(server)})
    assert r.status_code == 200, r.text


def plus(iso, n):
    return (dt.date.fromisoformat(iso) + dt.timedelta(days=n)).isoformat()


def seed(server):
    """Push to Dec 6, then on Garmin: one run moved by 2 days, one removed, one moved under a new calendar id (the
    workout matches it), one scheduled twice and an ALEX run Garmin has that the plan doesn't (a push removes it).
    Returns the three changed entries (moved, removed, moved by workout) and their dates on Garmin."""
    push(server)
    cal = calendar(server)
    a, b, c, d = (cal[i] for i in ("c_pe0001", "c_pe0002", "c_pe0003", "c_pe0004"))
    assert all(e.get("garmin") for e in (a, b, c, d))
    a_to, c_to = plus(a["date"], 2), plus(c["date"], 1)
    FakeGarmin.move_item(a["garmin"]["calendar_item_id"], a_to)
    FakeGarmin.remove_item(b["garmin"]["calendar_item_id"])
    FakeGarmin.move_item(c["garmin"]["calendar_item_id"], c_to, new_id=True)
    FakeGarmin.copy_item(d["garmin"]["calendar_item_id"], plus(d["date"], 1))
    wid = FakeGarmin().upload_workout({"workoutName": "ALEX · Morning shakeout", "sportType": {"sportTypeKey": "running"},
                                       "workoutSegments": [{"segmentOrder": 1, "workoutSteps": []}]})["workoutId"]
    FakeGarmin().schedule_workout(wid, plus(TODAY, 15))
    FakeGarmin.CALLS.clear()
    return {"moved": (a, a_to), "removed": (b, None), "by_workout": (c, c_to)}


def open_tab(browser, server, scheme="light", width=1920, height=1100, locale="en-US"):
    p = Page(browser, server, scheme=scheme, width=width, height=height, now=NOW.isoformat(), locale=locale)
    p.go("#/sync?tab=pull")
    p.page.wait_for_selector('[data-role="pull-check"]', timeout=15000)
    return p


def check(p):
    p.page.click('[data-role="pull-check"]')
    p.page.wait_for_selector('[data-role="pull-result"], [data-role="notice"]', timeout=30000)
    assert p.page.locator('[data-role="notice"]').count() == 0, p.page.locator('[data-role="notice"]').inner_text()


def row(p, entry):
    return p.page.locator(f'{ROWS}[data-entry="{entry}"]')


def choice(p, entry):
    return row(p, entry).locator('[data-role="pull-choice"]')


def shot(p, name):
    folder = os.environ.get("ALEX_SCREENSHOTS")
    if folder:
        Path(folder).mkdir(parents=True, exist_ok=True)
        p.page.screenshot(path=str(Path(folder) / f"{name}.png"))


# ----------------------------------------------------------------------------- check, choose, apply, undo
def test_check_choose_apply_and_undo(browser, server):
    s = seed(server)
    (a, a_to), (b, _), (c, c_to) = s["moved"], s["removed"], s["by_workout"]
    p = open_tab(browser, server)
    try:
        assert sum(FakeGarmin.CALLS.values()) == 0                       # no Garmin call when the tab opens
        expect(p.page.locator('.tabs a[data-tab="pull"]')).to_have_attribute("aria-selected", "true")
        expect(p.page.locator('[data-pane="plan"]')).to_be_hidden()
        assert p.page.locator('[data-role="pull-from"]').input_value() == plus(TODAY, -7)
        assert p.page.locator('[data-role="pull-to"]').input_value() >= "2026-12-02"
        assert "dry run" not in p.page.locator("main").inner_text().lower()
        check(p)
        expect(p.page.locator('[data-role="checked-at"]')).to_contain_text("Checked at", use_inner_text=True)
        assert p.page.locator(ROWS).count() == 3
        assert choice(p, a["id"]).input_value() == "move" and choice(p, b["id"]).input_value() == "remove"
        assert choice(p, c["id"]).input_value() == "move"
        assert row(p, a["id"]).get_attribute("data-kind") == "moved" and row(p, b["id"]).get_attribute("data-kind") == "removed"
        assert "Matched by its workout" in row(p, c["id"]).inner_text()
        assert "Matched by its calendar entry" in row(p, a["id"]).inner_text()
        apply_btn = p.page.locator('[data-role="pull-apply"]')
        expect(apply_btn).to_have_text("Apply 3 changes", use_inner_text=True)
        # the information lists: the copy and the run on Garmin only, collapsed
        expect(p.page.locator('[data-role="pull-info-twice"]')).to_have_count(1)
        expect(p.page.locator('[data-role="pull-info-garmin_only"]')).to_contain_text("Morning shakeout")   # collapsed
        assert p.page.locator('[data-role="pull-info-twice"]').get_attribute("open") is None
        # a choice: the button, the notes and the weeks follow
        choice(p, b["id"]).select_option("keep")
        expect(apply_btn).to_have_text("Apply 2 changes", use_inner_text=True)
        expect(row(p, b["id"])).to_contain_text("your next push puts it back", use_inner_text=True)
        p.page.click('[data-role="keep-all"]')
        expect(apply_btn).to_have_text("Nothing to apply", use_inner_text=True)
        expect(apply_btn).to_be_disabled()
        expect(p.page.locator('[data-role="pull-weeks"]')).to_have_count(0)
        p.page.click('[data-role="take-all"]')
        expect(apply_btn).to_have_text("Apply 3 changes", use_inner_text=True)
        expect(p.page.locator('[data-role="pull-weeks"]')).to_contain_text("Week of", use_inner_text=True)
        assert sum(FakeGarmin.CALLS.values()) > 0 and FakeGarmin.writes() == {}
        # apply: the plan follows Garmin, one undoable change, Garmin untouched
        before = calendar(server)
        p.keep_toasts()
        FakeGarmin.CALLS.clear()
        apply_btn.click()
        p.page.wait_for_selector('[data-role="pull-outcome"]', timeout=30000)
        out = p.page.locator('[data-role="pull-outcome"]').inner_text()
        assert "Moved: 2 · removed: 1 · kept: 0." in out and "backed up first" in out, out
        expect(p.page.locator("#toasts")).to_contain_text("Changes from Garmin applied", use_inner_text=True)
        assert sum(FakeGarmin.CALLS.values()) == 0                       # apply never calls Garmin
        after = calendar(server)
        assert after[a["id"]]["date"] == a_to and after[c["id"]]["date"] == c_to and b["id"] not in after
        assert len(after) == len(before) - 1
        assert p.page.locator('[data-role="pull-result"]').count() == 0
        labels = [c["label"] for c in server.call("GET", "/api/changes").json()["changes"]]
        assert sum(x.startswith("Changes from Garmin (") for x in labels) == 1, labels
        # Ctrl+Z: one change undoes it all
        p.page.locator('[data-role="pull"] h2').click()
        p.page.keyboard.press("Control+z")
        p.eventually(f"fetch('/api/calendar').then(r => r.json()).then(c => c.some(e => e.id === '{b['id']}'))")
        undone = calendar(server)
        assert undone[a["id"]]["date"] == a["date"] and undone[c["id"]]["date"] == c["date"] and b["id"] in undone
        assert sum(FakeGarmin.CALLS.values()) == 0
        assert p.errors == [] and p.external == []
    finally:
        p.close()


def test_cancel_writes_nothing_and_the_check_is_a_read(browser, server):
    s = seed(server)
    p = open_tab(browser, server, width=960)
    seen = []
    p.page.on("request", lambda r: seen.append((r.method, r.url.split("/api/", 1)[1], dict(r.headers)))
              if "/api/" in r.url else None)
    try:
        before = calendar(server)
        check(p)
        assert p.page.locator(ROWS).count() == 3
        posts = [hd for m, path, hd in seen if m == "POST" and path == "garmin/pull"]
        assert len(posts) == 1 and "if-match" not in {k.lower() for k in posts[0]}     # a read: works read-only too
        p.page.click('[data-role="pull-cancel"]')
        expect(p.page.locator('[data-role="pull-result"]')).to_have_count(0)
        assert calendar(server) == before
        assert not [1 for m, path, _ in seen if path == "garmin/pull/apply"]
        assert FakeGarmin.writes() == {}
        # the status on the Plan → Garmin tab says when Garmin was last checked
        p.page.click('.tabs a[data-tab="plan"]')
        p.page.wait_for_selector('[data-role="last-pull"]', timeout=15000)
        expect(p.page.locator('[data-role="last-pull"]')).not_to_have_text("—", use_inner_text=True)
        assert s["moved"][0]["id"] in before
        assert p.errors == [] and p.external == []
    finally:
        p.close()


def test_the_push_dry_run_says_it_would_undo_the_moves_and_links_to_the_tab(browser, server):
    seed(server)
    p = Page(browser, server, width=1920, height=1100, now=NOW.isoformat(), locale="en-US")
    try:
        p.go("#/sync")
        p.page.wait_for_selector('[data-role="dry-run"]', timeout=15000)
        p.page.fill('[data-role="to"]', "2026-12-06")
        p.page.dispatch_event('[data-role="to"]', "change")
        p.page.click('[data-role="dry-run"]')
        p.page.wait_for_selector('[data-role="dry-run-result"]', timeout=30000)
        callout = p.page.locator('[data-role="garmin-changed"]')
        expect(callout).to_contain_text("3 runs were moved or removed on Garmin since your last push", use_inner_text=True)
        p.page.click('[data-role="to-pull-tab"]')
        p.page.wait_for_selector('[data-role="pull-check"]', timeout=15000)
        expect(p.page.locator('.tabs a[data-tab="pull"]')).to_have_attribute("aria-selected", "true")
        assert not {k: v for k, v in FakeGarmin.writes().items() if k != "get_workout_by_id"}   # a dry run reads only
        assert p.errors == [] and p.external == []
    finally:
        p.close()


def test_keep_on_a_run_moved_onto_a_past_day_says_the_copy_stays(browser, server):
    """Review 7: a push never touches past days, so Keep can't promise to move the run back from one."""
    push(server)
    a = calendar(server)["c_pe0001"]
    past = plus(TODAY, -2)
    FakeGarmin.move_item(a["garmin"]["calendar_item_id"], past)
    p = open_tab(browser, server)
    try:
        check(p)
        assert row(p, a["id"]).get_attribute("data-kind") == "moved" and choice(p, a["id"]).input_value() == "move"
        choice(p, a["id"]).select_option("keep")
        note = row(p, a["id"])
        expect(note).to_contain_text("your next push puts it on Garmin again on", use_inner_text=True)
        expect(note).to_contain_text("a push never touches past days", use_inner_text=True)
        assert "moves it back" not in note.inner_text()
        assert p.errors == [] and p.external == []
    finally:
        p.close()


# ----------------------------------------------------------------------------- layout: 1920 and 960, light and dark
@pytest.mark.parametrize("scheme", ["light", "dark"])
def test_the_tab_fits_at_1920_and_960(browser, server, scheme):
    seed(server)
    for width in (1920, 960):
        p = open_tab(browser, server, scheme=scheme, width=width)
        try:
            check(p)
            p.page.locator('[data-role="pull-info-garmin_only"] summary').click()
            assert p.no_sideways_scroll()
            assert p.js(CLIPPED) == []
            table = p.page.locator('[data-role="pull-result"] table.pull-table')
            wrap = p.page.locator('[data-role="pull-result"] .pull-table-wrap')
            assert table.bounding_box()["width"] <= wrap.bounding_box()["width"] + 1          # no scroll inside either
            for sel in p.page.locator('[data-role="pull-choice"]').all():
                cell = sel.locator("xpath=..").bounding_box()
                box = sel.bounding_box()
                assert box["x"] >= cell["x"] - 1 and box["x"] + box["width"] <= cell["x"] + cell["width"] + 1
            p.page.wait_for_timeout(200)
            shot(p, f"pull-{width}-{scheme}")
            assert p.errors == [] and p.external == []
        finally:
            p.close()


# ----------------------------------------------------------------------------- French
def test_french_smoke(browser, server):
    s = seed(server)
    p = open_tab(browser, server, locale="fr-CA")
    try:
        expect(p.page.locator('.tabs a[data-tab="pull"]')).to_have_text("Changements sur Garmin", use_inner_text=True)
        expect(p.page.locator('[data-role="pull-check"]')).to_have_text("Vérifier les changements sur Garmin", use_inner_text=True)
        check(p)
        expect(p.page.locator('[data-role="pull-apply"]')).to_have_text("Appliquer 3 changements", use_inner_text=True)
        a = s["moved"][0]
        opts = choice(p, a["id"]).locator("option").all_inner_texts()
        assert opts[0].startswith("Déplacer au ") and opts[1].startswith("Garder le "), opts
        text = p.page.locator("main").inner_text()
        assert "sync.pull." not in text and "Apply" not in text and "Keep all" not in text
        assert p.no_sideways_scroll() and p.js(CLIPPED) == []
        shot(p, "pull-fr-1920-light")
        assert p.errors == [] and p.external == []
    finally:
        p.close()
