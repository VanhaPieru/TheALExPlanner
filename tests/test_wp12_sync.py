"""WP12: the Garmin sync endpoints against the fake in-memory Garmin (tests/fakes.py). No login, no network, and never
the real token folder (ALEX_GARMIN_TOKENSTORE points at a throw-away folder).

Covered: status never calls Garmin; the dry run's listing, in the words of the old plan.py's push --dry-run (first push,
a second push, a 4-week range, an old workout kept for history; ``LISTINGS`` below), except the D-W11 fork; push runs
only the exact dry run (unknown, reused, other action, sessions changed since); links + last_push; the automatic
backup once before the first change, a failed backup blocking it; prune and remove (future only, everything); 429 and the login form.

Runs on the sample season (``env``).
"""
import copy
import datetime as dt
import json
import logging
import re
import sys

import pytest

import fakes
import golden_lib

FakeGarmin = fakes.install()

from alex import garmin as G  # noqa: E402
from alex import garmin_sync as GS  # noqa: E402
from alex import garmin_tools  # noqa: E402
from alex import model as M  # noqa: E402
from alex.exports import rendered_days  # noqa: E402

TODAY = "2026-10-22"            # the conftest clock: sessions before this date are frozen
PAST = "2026-10-19"             # a frozen day (the first session is Oct 12)


@pytest.fixture(autouse=True)
def garmin(monkeypatch, tmp_path):
    fakes.install()
    FakeGarmin.reset()
    GS.reset()
    monkeypatch.setattr(G, "PAUSE", 0)
    tokens = tmp_path / "tokens"
    tokens.mkdir()
    (tokens / GS.TOKEN_FILE).write_text("{}", encoding="utf-8")
    monkeypatch.setenv(GS.TOKENSTORE_ENV, str(tokens))
    calls = []

    def fake_backup(client, out_dir, *, prefix="ALEX · ", start=None, end=None, sleep=None, progress=None):
        calls.append(prefix)
        out_dir.mkdir(parents=True, exist_ok=True)
        p = out_dir / f"garmin-backup-{TODAY.replace('-', '')}-0930{len(calls):02d}.json"   # named like the real one
        p.write_text("{}", encoding="utf-8")
        return p

    monkeypatch.setattr(garmin_tools, "backup", fake_backup)
    garmin.backups, garmin.tokens = calls, tokens
    yield garmin
    FakeGarmin.reset()
    GS.reset()


def snapshot():
    return copy.deepcopy(FakeGarmin.W), copy.deepcopy(FakeGarmin.C)


def dry(env, **body):
    r = env.post("/api/garmin/dry-run", body)
    assert r.status_code == 200, r.text
    return r.json()


def execute(env, action, dry_run_id):
    return env.client.post(f"/api/garmin/{action}", json={"dry_run_id": dry_run_id},
                           headers={"If-Match": env.etag()})


def push(env, **body):
    d = dry(env, action="push", **body)
    r = execute(env, "push", d["dry_run_id"])
    assert r.status_code == 200, r.text
    return d, r.json()


# ----------------------------------------------------------------------------- the listing, in the old plan.py's words
SEASON = "Plan 'Sample season 2026-27', calendar from 2026-10-22"
NOTHING_DELETED = "  delete:   0 plan workouts no Calendar row uses"


def first_push(to=None):
    """The whole listing of a first push, worked out from the reference schedule (tests/reference/): each workout once,
    by name, then each day."""
    rows = json.loads((golden_lib.REFERENCE / "schedule.json").read_text(encoding="utf-8"))
    rows = [r for r in rows if r["date"] >= TODAY and (to is None or r["date"] <= to)]
    names = sorted({r["workout"] for r in rows})
    return [SEASON + (f" to {to}:" if to else ":"),
            f"  workouts: {len(names)} new, 0 changed, 0 unchanged",
            f"  calendar: {len(rows)} to add, 0 to remove, 0 already right",
            NOTHING_DELETED,
            *(f"   + new      {name}" for name in names), *(f"   + add      {r['date']} {r['workout']}" for r in rows)]


#: What the old command line printed for the same cases, with this season's numbers: 178 days from today with 105
#: workouts, 16 days with 14 workouts in the first four weeks.
LISTINGS = {
    "second, 4 weeks": [SEASON + " to 2026-11-18:",
                        "  workouts: 0 new, 0 changed, 14 unchanged",
                        "  calendar: 0 to add, 0 to remove, 16 already right",
                        NOTHING_DELETED],
    "already on Garmin": [SEASON + ":",
                          "  workouts: 0 new, 0 changed, 105 unchanged",
                          "  calendar: 0 to add, 0 to remove, 178 already right",
                          NOTHING_DELETED],
    "changed session": [SEASON + " to 2026-11-18:",
                        "  workouts: 1 new, 0 changed, 13 unchanged",
                        "  calendar: 1 to add, 1 to remove, 15 already right",
                        NOTHING_DELETED,
                        "   + new      ALEX · Recovery · 6.5 km",
                        "   - remove   2026-10-26 ALEX · Recovery · 5.5 km",
                        "   + add      2026-10-26 ALEX · Recovery · 6.5 km"],
    "old workout kept": [SEASON + ":",
                         "  workouts: 0 new, 0 changed, 105 unchanged",
                         "  calendar: 0 to add, 0 to remove, 178 already right",
                         NOTHING_DELETED + " (1 more kept because they have past calendar entries)"],
    "fork": [SEASON + " to 2026-11-18:",
             "  workouts: 0 new, 1 changed, 13 unchanged",
             "  calendar: 0 to add, 0 to remove, 16 already right",
             NOTHING_DELETED,
             "   ~ changed  ALEX · Recovery · 4.5 km"],
}


def seed_like_plan_py(env, start=TODAY):
    """The fake account as the old ``plan.py push`` left it on an empty account (every session from ``start``): each
    workout uploaded once, in name order, then scheduled in date order. Checked equal to cmd_push's account, ids
    included, before it was removed (D-W261)."""
    rendered = rendered_days(M.load_workspace(env.ws()))
    payloads = {d.name: p for d, p, _v, _f in rendered}
    sched = sorted((d.date, d.name) for d, _p, _v, _f in rendered if d.date >= dt.date.fromisoformat(start))
    g, ids = FakeGarmin(), {}
    for name in sorted({n for _, n in sched}):
        ids[name] = g.upload_workout(payloads[name])["workoutId"]
    for day, name in sched:
        g.schedule_workout(ids[name], day.isoformat())


def live_in_range(env, start, end=None):
    return [e for e in env.calendar() if not e["frozen"] and e["date"] >= start and (end is None or e["date"] <= end)]


def four_weeks(start=TODAY):
    return (dt.date.fromisoformat(start) + dt.timedelta(weeks=4) - dt.timedelta(days=1)).isoformat()


# ----------------------------------------------------------------------------- status
def test_status_never_calls_garmin_and_counts_what_isnt_on_garmin(env, monkeypatch):
    def boom(*a, **k):
        raise AssertionError("status called Garmin")
    for name in ("login", "get_workouts", "get_scheduled_workouts", "get_workout_by_id"):
        monkeypatch.setattr(FakeGarmin, name, boom)
    st = env.get("/api/garmin/status").json()
    assert st["tokens_present"] is True and st["last_push"] is None and st["prefix"] == "ALEX · "
    assert st["pending_changes"] == len(live_in_range(env, TODAY)) > 0
    assert st["backup_first"] is True and st["next_on_garmin"] is None
    (garmin.tokens / GS.TOKEN_FILE).unlink()
    assert env.get("/api/garmin/status").json()["tokens_present"] is False


def test_without_saved_tokens_the_dry_run_asks_for_a_login_and_never_logs_in(env, monkeypatch):
    (garmin.tokens / GS.TOKEN_FILE).unlink()
    monkeypatch.setattr(FakeGarmin, "login", lambda *a, **k: (_ for _ in ()).throw(AssertionError("login")))
    r = env.post("/api/garmin/dry-run", {"action": "push"})
    assert r.status_code == 401 and r.json()["detail"]["garmin"] == "login_required"


# ----------------------------------------------------------------------------- the dry run
@pytest.mark.parametrize("to", [None, four_weeks()])
def test_a_first_dry_run_lists_everything_and_changes_nothing(env, to):
    before = snapshot()
    d = dry(env, action="push", to=to)
    assert snapshot() == before
    assert d["lines"] == first_push(to)
    assert d["lines"][1:3] == (["  workouts: 105 new, 0 changed, 0 unchanged", "  calendar: 178 to add, 0 to remove, 0 already right"]
                               if to is None else
                               ["  workouts: 14 new, 0 changed, 0 unchanged", "  calendar: 16 to add, 0 to remove, 0 already right"])
    n = len(live_in_range(env, TODAY, to))
    assert d["counts"]["schedule"] == n and d["counts"]["link"] == n and d["counts"]["fork"] == 0
    assert d["backup_first"] is True and not d["nothing_to_do"]
    assert {r["op"] for r in d["rows"]} == {"create", "schedule"}
    assert env.get("/api/garmin/status").json()["last_push"] is None          # a dry run writes nothing


def test_push_runs_the_dry_run_stores_links_and_a_second_push_changes_nothing(env):
    to = four_weeks()
    d, res = push(env, to=to)
    live = live_in_range(env, TODAY, to)
    names = {e["name"] for e in env.calendar(resolved="true") if e["id"] in {x["id"] for x in live}}
    assert res["done"]["created"] == len(names) and res["done"]["scheduled"] == len(live)
    assert res["done"]["linked"] == len(live) and res["errors"] == [] and res["stopped"] is None
    assert len(FakeGarmin.W) == len(names) and len(FakeGarmin.C) == len(live)
    assert max(v["date"] for v in FakeGarmin.C.values()) <= to                 # only the range
    resolved = {e["id"]: e for e in env.calendar(resolved="true")}
    for e in live_in_range(env, TODAY, to):
        g = e["garmin"]
        item = FakeGarmin.C[g["calendar_item_id"]]
        assert item["workoutId"] == g["workout_id"] and item["date"] == e["date"]
        assert FakeGarmin.W[g["workout_id"]]["workoutName"] == resolved[e["id"]]["name"] == g["pushed_snapshot"]["name"]
        assert g["pushed_hash"] == resolved[e["id"]]["hash"] and g["pushed_snapshot"]["date"] == e["date"]
        assert g["pushed_snapshot"]["steps"] and g["pushed_at"] == "2026-10-22T09:30:00"
    assert all(e["garmin"] is None for e in env.calendar() if e["date"] > to or e["frozen"])
    st = env.get("/api/garmin/status").json()
    assert st["last_push"] == "2026-10-22T09:30:00" and st["next_on_garmin"] == live[0]["date"]
    assert st["pending_changes"] == len(live_in_range(env, TODAY)) - len(live)
    before = snapshot()
    d2 = dry(env, action="push", to=to)
    assert d2["nothing_to_do"] and d2["counts"]["link"] == 0 and d2["rows"] == []
    assert d2["lines"] == LISTINGS["second, 4 weeks"], d2["lines"]
    r = execute(env, "push", d2["dry_run_id"])
    assert r.status_code == 200 and snapshot() == before and r.json()["done"].get("linked", 0) == 0


def test_a_workspace_already_on_garmin_from_plan_py_is_only_linked(env):
    seed_like_plan_py(env)                                     # what plan.py push did before the switch-over
    before = snapshot()
    d = dry(env, action="push")
    assert d["lines"] == LISTINGS["already on Garmin"] and d["rows"] == [], d["lines"]
    assert d["counts"]["link"] == len(live_in_range(env, TODAY)) and not d["nothing_to_do"]
    assert d["backup_first"] is False                          # nothing changes on Garmin: no backup needed
    r = execute(env, "push", d["dry_run_id"])
    assert r.status_code == 200 and snapshot() == before and garmin.backups == []
    assert all(e["garmin"] for e in live_in_range(env, TODAY))


def test_a_changed_session_is_rescheduled_and_relinked_like_plan_py(env):
    to = four_weeks()
    push(env, to=to)
    e = live_in_range(env, "2026-10-26", to)[0]
    old = e["garmin"]
    body = {k: v for k, v in e.items() if k not in ("garmin", "frozen", "frozen_snapshot")}
    body["km"] = (e["km"] or 8) + 1
    r = env.client.put(f"/api/calendar/{e['id']}", json=body, headers={"If-Match": env.etag()})
    assert r.status_code == 200, r.text
    st = env.get("/api/garmin/status").json()
    assert st["pending_changes"] == len(live_in_range(env, TODAY)) - len(live_in_range(env, TODAY, to)) + 1
    d = dry(env, action="push", to=to)
    assert d["lines"] == LISTINGS["changed session"], d["lines"]
    assert {r["op"] for r in d["rows"]} >= {"create", "unschedule", "schedule"}
    execute(env, "push", d["dry_run_id"])
    new = next(x for x in env.calendar() if x["id"] == e["id"])["garmin"]
    assert new["workout_id"] != old["workout_id"] and new["calendar_item_id"] in FakeGarmin.C
    assert old["calendar_item_id"] not in FakeGarmin.C


def test_an_old_workout_with_past_entries_is_kept_by_push_and_deleted_by_prune(env):
    push(env)
    i = FakeGarmin().upload_workout({"workoutName": "ALEX · Old version · 10 km", "description": "old",
                                     "workoutSegments": [{"workoutSteps": []}]})["workoutId"]
    FakeGarmin().schedule_workout(i, PAST)
    d = dry(env, action="push")
    assert d["lines"] == LISTINGS["old workout kept"], d["lines"]
    assert {"op": "keep", "name": "ALEX · Old version · 10 km", "workout_id": i, "reason": "past_only",
            "date": None, "entry": None} in d["rows"]
    execute(env, "push", d["dry_run_id"])
    assert i in FakeGarmin.W
    p = dry(env, action="prune")
    assert [r["workout_id"] for r in p["rows"]] == [i] and p["counts"] == {"delete": 1}
    r = execute(env, "prune", p["dry_run_id"])
    assert r.status_code == 200 and r.json()["done"] == {"deleted": 1}
    assert i not in FakeGarmin.W and len(FakeGarmin.W) == len({e["garmin"]["workout_id"] for e in live_in_range(env, TODAY)})


# ----------------------------------------------------------------------------- the past/future fork (D-W11)
def test_a_changed_workout_used_by_past_days_is_forked_not_updated_in_place(env):
    to = four_weeks()
    push(env, to=to)
    e = live_in_range(env, TODAY, to)[0]
    wid = e["garmin"]["workout_id"]
    name = FakeGarmin.W[wid]["workoutName"]
    FakeGarmin().schedule_workout(wid, PAST)                            # a past day on Garmin uses this workout
    past_item = max(FakeGarmin.C)
    FakeGarmin.W[wid]["description"] = re.sub(r"\[ALEX:[0-9a-f]{8}\]", "[ALEX:00000000]", FakeGarmin.W[wid]["description"])
    future_items = {k for k, v in FakeGarmin.C.items() if v["workoutId"] == wid and v["date"] >= TODAY}

    plan_py = LISTINGS["fork"]
    assert any(line.startswith("   ~ changed") and line.endswith(name) for line in plan_py)      # plan.py: in place
    d = dry(env, action="push", to=to)
    assert d["counts"]["fork"] == 1 and d["counts"]["update"] == 0
    assert {"op": "create", "name": name, "reason": "fork", "date": None, "entry": None, "workout_id": None} in d["rows"]
    assert {r["date"] for r in d["rows"] if r["op"] == "unschedule" and r["reason"] == "fork"} == \
        {FakeGarmin.C[k]["date"] for k in future_items}
    assert d["lines"] != plan_py
    res = execute(env, "push", d["dry_run_id"]).json()
    assert res["errors"] == [] and res["done"].get("updated", 0) == 0
    assert "[ALEX:00000000]" in FakeGarmin.W[wid]["description"]                                 # not updated
    assert past_item in FakeGarmin.C and FakeGarmin.C[past_item]["workoutId"] == wid            # the past stays
    new_ids = {x["garmin"]["workout_id"] for x in live_in_range(env, TODAY, to) if x["garmin"]
               and FakeGarmin.W[x["garmin"]["workout_id"]]["workoutName"] == name}
    assert len(new_ids) == 1 and wid not in new_ids
    assert not any(v["workoutId"] == wid and v["date"] >= TODAY for v in FakeGarmin.C.values())
    d2 = dry(env, action="push", to=to)                                  # stable: the old one stays with the past
    assert d2["nothing_to_do"] and d2["counts"]["kept"] == 0 and d2["counts"]["delete"] == 0
    p = dry(env, action="prune")                                         # prune may clean the past-only version
    assert [r["workout_id"] for r in p["rows"]] == [wid]


# ----------------------------------------------------------------------------- only the exact dry run
def test_push_runs_only_the_exact_dry_run(env):
    to = four_weeks()
    before = snapshot()
    r = execute(env, "push", "nope")
    assert r.status_code == 409 and r.json()["detail"]["garmin"] == "stale"
    p = dry(env, action="prune")
    assert execute(env, "push", p["dry_run_id"]).status_code == 409            # another action's dry run
    d = dry(env, action="push", to=to)
    e = live_in_range(env, TODAY, to)[0]
    body = {k: v for k, v in e.items() if k not in ("garmin", "frozen", "frozen_snapshot")}
    body["km"] = (e["km"] or 8) + 2
    assert env.client.put(f"/api/calendar/{e['id']}", json=body, headers={"If-Match": env.etag()}).status_code == 200
    r = execute(env, "push", d["dry_run_id"])
    assert r.status_code == 409 and "changed since" in r.json()["error"] and snapshot() == before
    d = dry(env, action="push", to=to)
    assert execute(env, "push", d["dry_run_id"]).status_code == 200
    assert execute(env, "push", d["dry_run_id"]).status_code == 409            # one use only


def test_push_refuses_a_start_before_today_and_a_stale_etag(env):
    r = env.post("/api/garmin/dry-run", {"action": "push", "from": PAST})
    assert r.status_code == 422 and "frozen" in r.json()["error"]
    d = dry(env, action="push", to=four_weeks())
    before = snapshot()
    r = env.client.post("/api/garmin/push", json={"dry_run_id": d["dry_run_id"]}, headers={"If-Match": "0" * 16})
    assert r.status_code == 409 and snapshot() == before


# ----------------------------------------------------------------------------- automatic backup (WP19a)
def test_the_backup_runs_once_before_the_first_change(env):
    to = four_weeks()
    d, res = push(env, to=to)
    assert garmin.backups == ["ALEX · "] and res["backup_file"].endswith("garmin-backup-20261022-093001.json")
    assert (env.folder / "garmin-backups" / GS.BACKUP_MARKER).is_file()
    assert env.get("/api/garmin/status").json()["backup_first"] is False
    d2 = dry(env, action="push")
    assert d2["backup_first"] is False and d2["backup_reason"] == "already_today"      # D-W148: once a day
    execute(env, "push", d2["dry_run_id"])
    assert garmin.backups == ["ALEX · "]


def test_a_failed_backup_blocks_the_push(env, monkeypatch):
    def broken(*a, **k):
        raise garmin_tools.BackupError("disk full")
    monkeypatch.setattr(garmin_tools, "backup", broken)
    d = dry(env, action="push", to=four_weeks())
    before = snapshot()
    r = execute(env, "push", d["dry_run_id"])
    assert r.status_code == 502 and r.json()["detail"]["garmin"] == "backup_failed" and "disk full" in r.json()["error"]
    assert snapshot() == before and not (env.folder / "garmin-backups" / GS.BACKUP_MARKER).exists()
    assert all(e["garmin"] is None for e in env.calendar())
    assert env.get("/api/garmin/status").json()["last_push"] is None


def test_the_real_backup_module_reads_the_fake_account(env, monkeypatch):
    monkeypatch.undo()                                                    # the real garmin_tools.backup
    monkeypatch.setattr(G, "PAUSE", 0)
    monkeypatch.setenv(GS.TOKENSTORE_ENV, str(garmin.tokens))
    other = FakeGarmin().upload_workout({"workoutName": "My own hill session", "description": "",
                                         "workoutSegments": [{"workoutSteps": []}]})["workoutId"]
    d, res = push(env, to=four_weeks())
    bk = json.loads(open(res["backup_file"], encoding="utf-8").read())
    assert [w["id"] for w in bk["workouts"]] == [other]                    # taken before anything was pushed
    assert other in FakeGarmin.W


# ----------------------------------------------------------------------------- remove (test_sync.py scenarios)
def test_remove_future_only_dry_run_then_real_clears_links(env):
    push(env)
    mid = sorted(e["date"] for e in live_in_range(env, TODAY))[len(live_in_range(env, TODAY)) // 2]
    before = snapshot()
    d = dry(env, action="remove", **{"from": mid}, future_only=True)
    assert snapshot() == before and d["counts"]["unschedule"] > 0
    r = execute(env, "remove", d["dry_run_id"])
    assert r.status_code == 200 and r.json()["errors"] == []
    assert not [v for v in FakeGarmin.C.values() if v["date"] >= mid]
    used = {v["workoutId"] for v in FakeGarmin.C.values()}
    assert set(FakeGarmin.W) == used                                       # no workout left unused
    assert all(e["garmin"] is None for e in live_in_range(env, mid))
    assert all(e["garmin"] for e in live_in_range(env, TODAY) if e["date"] < mid)


def test_remove_everything_deletes_every_prefixed_workout(env):
    push(env, to=four_weeks())
    FakeGarmin().upload_workout({"workoutName": "My own hill session", "description": "",
                                 "workoutSegments": [{"workoutSteps": []}]})
    d = dry(env, action="remove", future_only=False)
    assert d["lines"][0].startswith(f'{len(FakeGarmin.W) - 1} workouts start with "ALEX · "')
    execute(env, "remove", d["dry_run_id"])
    assert [w["workoutName"] for w in FakeGarmin.W.values()] == ["My own hill session"] and not FakeGarmin.C
    assert all(e["garmin"] is None for e in env.calendar())


# ----------------------------------------------------------------------------- 429, login
def test_429_is_reported_and_never_retried(env, monkeypatch):
    calls = []

    def limited(self, start, limit):
        calls.append(start)
        raise sys.modules["garminconnect"].GarminConnectTooManyRequestsError("429 Too Many Requests")
    monkeypatch.setattr(FakeGarmin, "get_workouts", limited)
    r = env.post("/api/garmin/dry-run", {"action": "push"})
    assert r.status_code == 429 and r.json()["detail"]["garmin"] == "rate_limited" and "Wait" in r.json()["error"]
    assert calls == [0]


def test_a_429_during_push_stops_and_keeps_the_links_of_what_was_done(env, monkeypatch):
    d = dry(env, action="push", to=four_weeks())
    n = {"k": 0}
    real = FakeGarmin.schedule_workout

    def schedule(self, i, day):
        n["k"] += 1
        if n["k"] == 3:
            raise sys.modules["garminconnect"].GarminConnectTooManyRequestsError("429")
        return real(self, i, day)
    monkeypatch.setattr(FakeGarmin, "schedule_workout", schedule)
    res = execute(env, "push", d["dry_run_id"]).json()
    assert res["stopped"] == "rate_limited" and n["k"] == 3 and res["done"]["scheduled"] == 2
    linked = [e for e in env.calendar() if e["garmin"]]
    assert len(linked) == 2 and all(e["garmin"]["workout_id"] in FakeGarmin.W for e in linked)
    # no more Garmin calls after a 429, so the item ids aren't read back (the fake's schedule returns none)
    assert all(e["garmin"]["calendar_item_id"] is None for e in linked)
    assert env.get("/api/garmin/status").json()["last_push"] is not None


def test_login_with_mfa_saves_tokens_and_never_keeps_the_password(env, monkeypatch, caplog):
    (garmin.tokens / GS.TOKEN_FILE).unlink()
    seen = {}

    class Client:
        def dump(self, path):
            (garmin.tokens / GS.TOKEN_FILE).write_text('{"token": "t"}', encoding="utf-8")

    def init(self, *a, **k):
        seen.update(k)
        self.client = Client()

    def login(self, tokenstore=None):
        return None if tokenstore else ("needs_mfa", None)

    def resume(self, state, code):
        seen["code"] = code
        if code != "123456":
            raise sys.modules["garminconnect"].GarminConnectAuthenticationError("bad code")
    monkeypatch.setattr(FakeGarmin, "__init__", init)
    monkeypatch.setattr(FakeGarmin, "login", login)
    monkeypatch.setattr(FakeGarmin, "resume_login", resume, raising=False)
    caplog.set_level(logging.DEBUG)
    r = env.post("/api/garmin/login", {"email": "a@b.c", "password": "s3cret-pw"}).json()
    assert r["needs_mfa"] is True and r["ok"] is False and seen["return_on_mfa"] is True
    r = env.post("/api/garmin/login", {"email": "a@b.c", "password": "", "mfa_code": "000000"}).json()
    assert r["ok"] is False and r["needs_mfa"] is True                    # a wrong code: try the code again
    r = env.post("/api/garmin/login", {"email": "a@b.c", "password": "", "mfa_code": "123456"}).json()
    assert r == {"ok": True, "needs_mfa": False, "rate_limited": False, "message": "Logged in. Tokens saved.",
                 "code": "garmin_sync.login.tokens_saved", "params": {}}             # QoL-17: the message's code
    assert env.get("/api/garmin/status").json()["tokens_present"] is True
    assert "s3cret-pw" not in caplog.text and "s3cret-pw" not in (garmin.tokens / GS.TOKEN_FILE).read_text()
    assert not GS._pending_mfa


def test_login_rate_limited_says_wait_and_does_not_retry(env, monkeypatch):
    tries = []

    def login(self, tokenstore=None):
        tries.append(1)
        raise sys.modules["garminconnect"].GarminConnectTooManyRequestsError("429")
    monkeypatch.setattr(FakeGarmin, "login", login)
    r = env.post("/api/garmin/login", {"email": "a@b.c", "password": "x"}).json()
    assert r["rate_limited"] is True and r["ok"] is False and "Wait" in r["message"] and tries == [1]
    r = env.post("/api/garmin/login", {"email": "a@b.c"})
    assert r.status_code == 422 and "x" not in json.dumps(r.json().get("issues"))


# ----------------------------------------------------------------------------- live progress (follow-up, Nov 6, 2026)
def test_progress_shows_each_step_while_a_push_runs_and_is_idle_after(env, monkeypatch):
    assert env.get("/api/garmin/progress").json() == {"active": False}
    seen = []
    real = FakeGarmin.schedule_workout

    def schedule(self, i, d):
        seen.append(env.get("/api/garmin/progress").json())         # asked mid-push, as the Sync view does
        return real(self, i, d)
    monkeypatch.setattr(FakeGarmin, "schedule_workout", schedule)
    d, _res = push(env, to=four_weeks())
    total = d["counts"]["create"] + d["counts"]["schedule"]
    assert seen and all(p["active"] and p["total"] == total and p["step"].startswith("Schedule ") for p in seen)
    assert [p["done"] for p in seen] == list(range(total - len(seen) + 1, total + 1))
    assert env.get("/api/garmin/progress").json() == {"active": False}


def test_a_month_boundary_never_unschedules_what_a_push_just_scheduled(env):
    # Garmin's month view returns about a week of the next and previous months, with the same item ids: read twice,
    # they once looked like duplicates, and the next dry run offered to unschedule the real entries (Nov 6, 2026).
    to = "2026-12-03"
    push(env, to=to)
    d = dry(env, action="push", to=to)
    assert d["nothing_to_do"] and d["counts"].get("unschedule", 0) == 0
