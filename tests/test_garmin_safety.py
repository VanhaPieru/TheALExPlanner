"""Nothing on Garmin is lost when Garmin fails half way (the fake Garmin, made-up workouts): the backup before a change
(D-W148) holds what the change updates or deletes, or nothing is changed."""
import json

import pytest

import fakes
from fakes import FakeGarmin
from test_wp17_multi import SAT, SUN, add, run, tri  # noqa: F401
from test_wp17_strength_garmin import dry, execute, garmin, get, ok, push  # noqa: F401

from alex import garmin_sync as GS

STEP = {"type": "ExecutableStepDTO", "stepOrder": 1, "stepType": {"stepTypeKey": "warmup"},
        "endCondition": {"conditionTypeKey": "time"}, "endConditionValue": 60.0,
        "targetType": {"workoutTargetTypeKey": "no.target"}}


def on_garmin(name, *dates):
    """A workout of the user's own on the fake account, on these days."""
    g = FakeGarmin()
    wid = g.upload_workout({"workoutName": name, "sportType": {"sportTypeKey": "running"},
                            "workoutSegments": [{"segmentOrder": 1, "workoutSteps": [STEP]}]})["workoutId"]
    for d in dates:
        g.schedule_workout(wid, d)
    return wid


def account():
    return json.dumps([FakeGarmin.W, FakeGarmin.C], sort_keys=True, default=str)


def days():
    """What the watch shows: (date, workout name)."""
    return sorted((c["date"], FakeGarmin.W[c["workoutId"]]["workoutName"]) for c in FakeGarmin.C.values())


def refuse(env, d, action="push"):
    r = env.client.post(f"/api/garmin/{action}", json={"dry_run_id": d["dry_run_id"]}, headers={"If-Match": env.etag()})
    assert r.status_code == 502 and r.json()["detail"]["garmin"] == "backup_failed", r.text
    return r.json()["error"]


def cant_read(monkeypatch, bad, exc=None):
    """Reading the workouts ``bad`` in full fails from now on; returns the ids read."""
    calls, real = [], FakeGarmin.get_workout_by_id

    def read(self, i):
        calls.append(i)
        if i in bad:
            raise exc or RuntimeError("500 Server Error: fake failure")
        return real(self, i)
    monkeypatch.setattr(FakeGarmin, "get_workout_by_id", read)
    return calls


def files(env):
    """The backups, the oldest first."""
    return [p.name for p in sorted((env.folder / "garmin-backups").glob("garmin-backup-*.json"), key=GS._backup_key)]


def taken_today(env, at):
    """The newest backup as if taken on the tests' day (its name has the real date)."""
    p = env.folder / "garmin-backups" / files(env)[-1]
    return p.rename(p.with_name(f"garmin-backup-20261022-{at}.json"))


# ----------------------------------------------------------------------------- the backup before a change
@pytest.mark.parametrize("name,says", [("GarminConnectTooManyRequestsError", "too many requests"),
                                       ("GarminConnectAuthenticationError", "Log in once")])
def test_a_429_or_a_lost_login_stops_the_backup_and_nothing_changes(tri, monkeypatch, name, says):
    old = [on_garmin(f"ALEX · Old {i}") for i in range(3)] + [on_garmin("Mine")]
    add(tri, **run(tri))
    d = dry(tri)
    before = account()
    calls = cant_read(monkeypatch, old, type(name, (Exception,), {})("refused"))
    assert says in refuse(tri, d)
    assert len(calls) == 1 and account() == before
    assert files(tri) == [] and GS.backup_needed(tri.folder)
    monkeypatch.undo()


def test_a_workout_about_to_be_deleted_must_be_in_the_backup(tri, monkeypatch):
    old, mine = on_garmin("ALEX · Old"), on_garmin("Mine")
    [on_garmin(f"Other {i}") for i in range(3)]
    add(tri, **run(tri))
    d = dry(tri)
    before = account()
    with monkeypatch.context() as m:
        cant_read(m, {old})
        assert "'ALEX · Old'" in refuse(tri, d)
    assert account() == before and files(tri) == [] and GS.backup_needed(tri.folder)
    with monkeypatch.context() as m:                     # one of the others: the push goes on, and the backup counts
        cant_read(m, {mine})
        r = execute(tri, d)
    assert r["errors"] == [] and old not in FakeGarmin.W and mine in FakeGarmin.W
    assert len(files(tri)) == 1 and not GS.backup_needed(tri.folder)


def test_a_workout_about_to_be_updated_must_be_in_the_backup(tri, monkeypatch):
    e = add(tri, **run(tri))
    push(tri)
    wid = get(tri, e["id"])["garmin"]["workout_id"]
    FakeGarmin.W[wid]["description"] = "someone else's words"
    for p in (tri.folder / "garmin-backups").glob("garmin-*.json"):
        p.unlink()
    d = dry(tri)
    assert d["counts"]["update"] == 1 and d["backup_first"]
    cant_read(monkeypatch, {wid})
    assert FakeGarmin.W[wid]["workoutName"] in refuse(tri, d)
    assert FakeGarmin.W[wid]["description"] == "someone else's words"


def test_todays_backup_without_a_workout_doesnt_cover_its_delete(tri, monkeypatch):
    mine = on_garmin("Mine")
    on_garmin("Other")
    e = add(tri, **run(tri))
    with monkeypatch.context() as m:
        cant_read(m, {mine})
        execute(tri, dry(tri))
    taken_today(tri, "090000")
    add(tri, SUN, **run(tri, km=6))
    assert dry(tri)["backup_reason"] == "already_today"    # nothing of "Mine" goes
    FakeGarmin.W[mine]["workoutName"] = "ALEX · Mine"      # now the next push would delete it
    d = dry(tri)
    assert d["backup_first"] and d["backup_reason"] == "daily"
    execute(tri, d)
    kept = json.loads(taken_today(tri, "100000").read_text(encoding="utf-8"))
    assert mine not in FakeGarmin.W and next(w for w in kept["workouts"] if w["id"] == mine)["detail"]
    ok(tri.put(f"/api/calendar/{e['id']}", {**get(tri, e["id"]), "km": 8}))
    assert dry(tri)["backup_reason"] == "already_today"


def test_a_backup_without_most_workouts_is_not_the_first_nor_the_days_one(tri, monkeypatch):
    mine = [on_garmin(f"Mine {i}") for i in range(4)]
    add(tri, **run(tri))
    with monkeypatch.context() as m:
        cant_read(m, set(mine[:3]))
        r = execute(tri, dry(tri))
    assert r["done"]["scheduled"] == 1 and len(r["errors"]) == 1 and "3 workouts" in r["errors"][0]
    assert r["errors_codes"][0]["code"] == "garmin_sync.backup.partial"
    assert GS.backup_needed(tri.folder)
    add(tri, SUN, **run(tri))
    d = dry(tri)
    assert d["backup_first"] and d["backup_reason"] == "first"
    assert execute(tri, d)["errors"] == [] and not GS.backup_needed(tri.folder)
    first = tri.folder / "garmin-backups" / GS.BACKUP_MARKER         # one kept from an older version of the app
    first.write_text(json.dumps({"backup": files(tri)[0]}), encoding="utf-8")
    add(tri, "2026-11-10", **run(tri))
    assert dry(tri)["backup_reason"] == "first"


# ----------------------------------------------------------------------------- the old version stays until the new one is there
def change(env, e, **fields):
    return ok(env.put(f"/api/calendar/{e['id']}", {**get(env, e["id"]), **fields}))


@pytest.fixture
def pushed(tri):
    """A 5 km run pushed on SAT, then changed to 8 km (another name: another workout)."""
    e = add(tri, **run(tri))
    push(tri)
    tri.was, tri.e = days(), e
    change(tri, e, km=8)
    return tri


def old_kept(res):
    return [c["params"] for c in res["errors_codes"] if c and c["code"] == "garmin_sync.kept_old"]


def finished(env, *dates):
    """The next push ends the job: one entry a day, each session linked to it, no other workout left."""
    res = push(env)[1]
    assert res["errors"] == [] and res["stopped"] is None
    assert [d for d, _n in days()] == sorted(dates)
    assert {c["workoutId"] for c in FakeGarmin.C.values()} == set(FakeGarmin.W)
    assert all(e["garmin"]["calendar_item_id"] in FakeGarmin.C for e in env.calendar())
    assert dry(env)["nothing_to_do"]


@pytest.mark.parametrize("method", ["upload_workout", "schedule_workout"])
def test_a_new_version_that_fails_leaves_the_old_one_and_the_next_push_ends_it(pushed, method):
    d = dry(pushed)
    FakeGarmin.fail_at(method, 1, "error")
    res = execute(pushed, d)
    assert days() == pushed.was and res["done"].get("unscheduled", 0) == res["done"].get("deleted", 0) == 0
    assert old_kept(res) == [{"date": SAT, "name": pushed.was[0][1]}]
    assert get(pushed, pushed.e["id"])["garmin"]["calendar_item_id"] in FakeGarmin.C
    assert ok(pushed.get("/api/garmin/status"))["pending_changes"] == 1
    finished(pushed, SAT)


def test_a_429_after_the_upload_never_leaves_an_empty_day(pushed):
    d = dry(pushed)
    FakeGarmin.fail_at("schedule_workout", 1, "429")
    assert execute(pushed, d)["stopped"] == "rate_limited"
    assert days() == pushed.was
    finished(pushed, SAT)


def test_a_moved_session_whose_new_day_fails_keeps_its_old_day(tri):
    e = add(tri, **run(tri))
    push(tri)
    was = days()
    change(tri, e, date=SUN, km=8)
    d = dry(tri)
    FakeGarmin.fail_at("upload_workout", 1, "error")
    res = execute(tri, d)
    assert days() == was and old_kept(res)[0]["date"] == SAT
    finished(tri, SUN)


def test_only_the_session_that_failed_keeps_its_old_version(tri):
    """Two runs on one day, both changed, and a third one taken off: one upload fails."""
    a, b, c = add(tri, **run(tri)), add(tri, **run(tri, km=6)), add(tri, SUN, **run(tri, km=7))
    push(tri)
    was = days()
    change(tri, a, km=8)
    change(tri, b, km=9)
    ok(tri.delete(f"/api/calendar/{c['id']}"))
    d = dry(tri)
    FakeGarmin.fail_at("upload_workout", 1, "error")           # in name order: the 8 km one
    res = execute(tri, d)
    old = next(n for _d, n in was if "5 km" in n)
    assert old_kept(res) == [{"date": SAT, "name": old}]
    assert [n for _d, n in days() if n == old or "9 km" in n] == [n for _d, n in days()] and len(days()) == 2
    finished(tri, SAT, SAT)


def test_a_push_up_to_a_date_leaves_a_later_day_that_changed(tri):
    """The four weeks of a usual push: a later session changed since, so its old workout has no session of its name."""
    later = add(tri, "2026-12-15", **run(tri))
    push(tri)
    was = days()
    change(tri, later, km=8)
    add(tri, **run(tri, km=6))
    d = dry(tri, to="2026-11-30")
    assert d["counts"]["delete"] == 0 and "other_day" in {r["reason"] for r in d["rows"]}
    execute(tri, d)
    assert [x for x in days() if x[0] == "2026-12-15"] == was
    finished(tri, SAT, "2026-12-15")


def test_prune_leaves_the_workout_of_a_session_that_changed(pushed):
    """What the changed session is linked to stays until the next push replaces it; what no session has goes."""
    unused = on_garmin("ALEX · Old")
    old = get(pushed, pushed.e["id"])["garmin"]["workout_id"]
    d = dry(pushed, "prune")
    assert [r["workout_id"] for r in d["rows"] if r["op"] == "delete"] == [unused] and d["counts"]["delete"] == 1
    assert [(r["workout_id"], r["reason"]) for r in d["rows"] if r["op"] == "keep"] == [(old, "not_pushed")]
    assert any("kept" in line and pushed.was[0][1] in line for line in d["lines"])
    execute(pushed, d, "prune")
    assert days() == pushed.was
    d = dry(pushed, "prune")
    assert d["nothing_to_do"] and [r["op"] for r in d["rows"]] == ["keep"]
    finished(pushed, SAT)
    assert dry(pushed, "prune")["rows"] == []


def test_prune_leaves_a_duplicate_a_changed_session_has_under_a_used_name(tri):
    """Two sessions with one name; one is changed, so its workout has the name of the other but not its link."""
    a, b = add(tri, **run(tri)), add(tri, SUN, **run(tri, km=6))
    push(tri)
    old = get(tri, b["id"])["garmin"]["workout_id"]
    FakeGarmin.W[old]["workoutName"] = FakeGarmin.W[get(tri, a["id"])["garmin"]["workout_id"]]["workoutName"]
    change(tri, b, km=9)
    d = dry(tri, "prune")
    assert d["counts"]["delete"] == 0 and [(r["workout_id"], r["reason"]) for r in d["rows"]] == [(old, "not_pushed")]
    finished(tri, SAT, SUN)


def test_taking_the_plan_off_garmin_still_takes_a_changed_session(pushed):
    old = get(pushed, pushed.e["id"])["garmin"]["workout_id"]
    for kw in ({}, {"future_only": False}):
        assert old in {r["workout_id"] for r in dry(pushed, "remove", **kw)["rows"] if r["op"] == "delete"}


@pytest.mark.parametrize("cleanup", [False, True])
@pytest.mark.parametrize("body", [{"to": "2026-11-30"}, {"from": "2026-12-20"}])
def test_a_push_of_some_days_leaves_a_changed_session_of_another_day(tri, body, cleanup):
    """Also when its day was taken off Garmin's calendar, so nothing there shows the workout is in use."""
    if cleanup:
        ok(tri.put("/api/settings", {**ok(tri.get("/api/settings")), "garmin_cleanup": True}))
    other = add(tri, "2026-12-15", **run(tri))
    push(tri)
    link = get(tri, other["id"])["garmin"]
    FakeGarmin.remove_item(link["calendar_item_id"])
    change(tri, other, km=8)
    d = dry(tri, **body)
    assert d["counts"]["delete"] == 0
    assert [(r["workout_id"], r["reason"]) for r in d["rows"] if r["op"] == "keep"] == [(link["workout_id"], "other_day")]
    execute(tri, d)
    assert link["workout_id"] in FakeGarmin.W
    finished(tri, "2026-12-15")


def test_the_clean_up_leaves_a_later_session_its_workout_used_long_ago(tri):
    """The clean-up looks at the last day a workout was used, not at who has it: here a past day, then nothing."""
    ok(tri.put("/api/settings", {**ok(tri.get("/api/settings")), "garmin_cleanup": True}))
    other = add(tri, "2026-12-15", **run(tri))
    push(tri)
    link = get(tri, other["id"])["garmin"]
    FakeGarmin.remove_item(link["calendar_item_id"])
    FakeGarmin().schedule_workout(link["workout_id"], "2026-10-01")
    change(tri, other, km=8)
    d = dry(tri, to="2026-11-30")
    assert d["counts"]["delete"] == 0 and {r["reason"] for r in d["rows"]} == {"other_day"}


def test_claude_is_told_the_old_version_stays(pushed, monkeypatch):
    from alex import ai_push
    d = dry(pushed)
    FakeGarmin.fail_at("upload_workout", 1, "error")
    said = {}
    real = GS.execute
    monkeypatch.setattr(GS, "execute", lambda *a, **k: said.setdefault("res", real(*a, **k)))
    execute(pushed, d)
    out = ai_push.push_answer(said["res"], 1)
    assert not out["complete"] and len(out["failed"]) == len(out["notes"]) == 1
    assert "2026-11-07 still has the old version" in out["notes"][0] and "500" not in json.dumps(out)


def test_a_new_session_that_fails_keeps_nothing_and_says_only_that(tri):
    add(tri, **run(tri))
    d = dry(tri)
    FakeGarmin.fail_at("upload_workout", 1, "error")
    res = execute(tri, d)
    assert len(res["errors"]) == 1 and old_kept(res) == [] and days() == []
    finished(tri, SAT)


# ----------------------------------------------------------------------------- a restore that stopped can be finished
@pytest.mark.parametrize("method,n,after", [("schedule_workout", 1, (2, 0)), ("schedule_workout", 2, (2, 1)),
                                            ("upload_workout", 2, (1, 0))])
def test_a_restore_that_stopped_is_finished_by_the_next_one(tri, monkeypatch, method, n, after):
    ids = [on_garmin("Club tempo", "2026-11-03"), on_garmin("Club hills", "2026-11-05")]
    was = days()
    file = ok(tri.post("/api/garmin/backup", {}))["file"]
    for w in ids:
        FakeGarmin.remove_workout(w)
    ok(tri.post("/api/garmin/library/refresh", {}))

    def look():
        return ok(tri.post("/api/garmin/restore/dry-run", {"file": file, "ids": ids, "reschedule": "future"}))

    def restore(p):
        return ok(tri.post("/api/garmin/restore", {"dry_run_id": p["dry_run_id"]}))
    p = look()
    FakeGarmin.fail_at(method, n, "429")
    r = restore(p)
    assert (r["done"]["created"], r["done"]["scheduled"]) == after and r["stopped"] == "rate_limited"
    p = look()
    assert not p["nothing_to_do"] and p["counts"]["schedule"] == 2 - after[1] and p["counts"]["create"] == 2 - after[0]
    assert restore(p)["errors"] == [] and days() == was and len(FakeGarmin.W) == 2
    rows = ok(tri.get("/api/garmin/library"))["rows"]
    assert sorted(r["next_scheduled"] for r in rows) == ["2026-11-03", "2026-11-05"]      # the list follows
    assert look()["nothing_to_do"]


# ----------------------------------------------------------------------------- an answer without an id
def test_an_upload_answered_without_an_id_is_told(pushed, monkeypatch):
    d = dry(pushed)
    with monkeypatch.context() as m:
        m.setattr(FakeGarmin, "upload_workout", lambda self, p: {})
        res = execute(pushed, d)
    assert "without a workout id" in res["errors"][0] and res["done"].get("created", 0) == 0
    assert res["errors_codes"][0]["params"]["what"]["code"] == "garmin_sync.op.upload"
    assert days() == pushed.was and len(old_kept(res)) == 1
    finished(pushed, SAT)
