"""Tier B, QoL-9 "This week" and QoL-14 Garmin status at a glance: the server side (no browser; the screens are in
tests/test_web_e2e_this_week.py).

The panel and the status strip use only reads that are already there: GET /api/garmin/status, GET /api/calendar
?resolved=true, GET /api/weeks and POST /api/preview/workout. None of them may reach Garmin: not a login, not a client,
not one call. Checked here with a Garmin whose every entry point raises. The status after a push (the fake account) gives
the fields the strip shows, and keeps answering without a call when sessions are edited afterwards.

Runs on the JSON fixture workspace (tests/fixtures/workspace_wpd.json)
(``template_folder`` is overridden below). The clock is Tue Nov 24, 2026; the week is Nov 23 to 29.
"""
import json

import pytest

pytest.importorskip("fastapi")
pytest.importorskip("httpx")

import fakes  # noqa: E402

FakeGarmin = fakes.install()

from conftest import ROOT  # noqa: E402

from alex import garmin as G  # noqa: E402
from alex import garmin_sync as GS  # noqa: E402
from alex import garmin_tools  # noqa: E402
from alex.store import Store  # noqa: E402

FIXTURE = ROOT / "tests" / "fixtures" / "workspace_wpd.json"
TODAY, MONDAY, SUNDAY = "2026-11-24", "2026-11-23", "2026-11-29"


@pytest.fixture(scope="module")
def template_folder(tmp_path_factory):
    folder = tmp_path_factory.mktemp("tierb_template")
    Store(folder).create(json.loads(FIXTURE.read_text(encoding="utf-8")))
    return folder


@pytest.fixture(autouse=True)
def fake_garmin(monkeypatch, tmp_path, clock):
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
        p = out_dir / "garmin-backup-20261124-093000.json"
        p.write_text("{}", encoding="utf-8")
        return p
    monkeypatch.setattr(garmin_tools, "backup", fake_backup)
    clock.set(2026, 11, 24)
    yield tokens
    FakeGarmin.reset()
    GS.reset()


def no_garmin(monkeypatch):
    """Every way to Garmin raises: the status, the week and the preview must not take any of them."""
    touched = []

    def boom(*a, **k):
        touched.append(1)
        raise AssertionError("Garmin was reached")
    monkeypatch.setattr(GS, "client", boom)
    monkeypatch.setattr(GS, "_gc", boom)
    monkeypatch.setattr(FakeGarmin, "__init__", boom)
    monkeypatch.setattr(FakeGarmin, "login", boom)
    return touched


def new_session(env, date, workout="wo_ga", km=8):
    body = {"id": "", "date": date, "sport": "run", "workout": workout, "km": km}
    r = env.post("/api/calendar", body)
    assert r.status_code == 201, r.text
    return r.json()


def week_rows(env):
    r = env.get("/api/calendar", params={"from": MONDAY, "to": SUNDAY, "resolved": "true"})
    assert r.status_code == 200, r.text
    return r.json()


def test_the_panel_and_the_strip_read_without_reaching_garmin(env, monkeypatch):
    new_session(env, TODAY, "wo_vo2", 10)
    touched = no_garmin(monkeypatch)
    st = env.get("/api/garmin/status")
    assert st.status_code == 200, st.text
    body = st.json()
    assert body["tokens_present"] is True and body["last_push"] == "2026-11-20T19:00:00"
    rows = week_rows(env)
    assert {r["date"] for r in rows} >= {TODAY, "2026-11-25"}
    assert env.get("/api/weeks", params={"from": MONDAY, "to": SUNDAY}).status_code == 200
    for r in rows:
        if r["frozen"]:
            continue
        p = env.post("/api/preview/workout", {"workout": r["workout"], "km": r["km"], "date": r["date"],
                                              "overrides": r["overrides"], "removed": r["removed"], "added": r["added"],
                                              "local_blocks": r["local_blocks"], "halfway": r["halfway"]})
        assert p.status_code == 200 and p.json()["steps"], p.text
    assert touched == [] and sum(FakeGarmin.CALLS.values()) == 0


def test_status_without_a_saved_login_says_so_and_still_calls_nothing(env, monkeypatch, fake_garmin):
    (fake_garmin / GS.TOKEN_FILE).unlink()
    touched = no_garmin(monkeypatch)
    body = env.get("/api/garmin/status").json()
    assert body["tokens_present"] is False and touched == []


def test_the_status_after_a_push_gives_what_the_strip_shows(env, monkeypatch):
    today = new_session(env, TODAY, "wo_vo2", 10)
    d = env.post("/api/garmin/dry-run", {"action": "push", "from": TODAY}).json()
    r = env.client.post("/api/garmin/push", json={"dry_run_id": d["dry_run_id"]}, headers={"If-Match": env.etag()})
    assert r.status_code == 200, r.text
    calls_after_push = sum(FakeGarmin.CALLS.values())
    assert calls_after_push > 0                                     # the push itself did talk to the (fake) Garmin
    touched = no_garmin(monkeypatch)

    st = env.get("/api/garmin/status").json()
    assert st["pending_changes"] == 0 and st["next_on_garmin"] == TODAY and st["on_garmin_until"] == "2026-12-20"
    assert st["last_push"] and st["last_push"] > "2026-11-20T19:00:00"
    # the strip names the next workout from the link the push saved on the session: its pushed snapshot, no Garmin call
    entry = env.get(f"/api/calendar/{today['id']}").json()
    assert entry["garmin"]["pushed_snapshot"]["date"] == TODAY and "10 km" in entry["garmin"]["pushed_snapshot"]["name"]

    # an edit afterwards counts as "not on Garmin yet" (and the next workout moves on), still without a call
    body = {**entry, "km": 12}
    assert env.put(f"/api/calendar/{today['id']}", body).status_code == 200
    st = env.get("/api/garmin/status").json()
    assert st["pending_changes"] == 1 and st["next_on_garmin"] > TODAY
    assert touched == [] and sum(FakeGarmin.CALLS.values()) == calls_after_push


def test_the_weeks_total_is_what_the_panel_adds_up(env):
    """The panel adds the rows' km itself (a frozen day from its snapshot); /api/weeks must say the same."""
    new_session(env, TODAY, "wo_vo2", 10)
    new_session(env, "2026-11-28", "wo_ga", 12.5)
    rows = week_rows(env)

    def km(r):
        s = r["frozen_snapshot"] if r["frozen"] else None
        return s["km"] if s and s.get("km") is not None else r["km"]
    wk = next(w for w in env.get("/api/weeks", params={"from": MONDAY, "to": SUNDAY}).json() if w["week_start"] == MONDAY)
    assert wk["km"] == pytest.approx(sum(km(r) for r in rows)) and wk["workouts"] == len(rows)
