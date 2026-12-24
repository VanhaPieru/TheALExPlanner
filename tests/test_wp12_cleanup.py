"""WP12 follow-up (D-W148, D-W149): the two push options of the Sync view, against the fake in-memory Garmin
(tests/fakes.py). No login, no network, never the real token folder.

Covered: "Back up Garmin first" (the forced first backup, the daily one, skipped the same day with the file named,
off, a failed backup blocking, retention of the 30 newest files, the backup before any delete) and "Clean up past
workouts" (the grace days, workouts without the prefix, workouts a push schedules or keeps, the cleared links and
the kept frozen snapshots, nothing when off, the dry run going stale when the settings change), plus the settings
round trip (the defaults are left out of workspace.json).
"""
import datetime as dt
import json

import pytest

import fakes

FakeGarmin = fakes.install()

from alex import garmin_sync as GS  # noqa: E402
from alex import garmin_tools  # noqa: E402
from alex import model as M  # noqa: E402
from test_wp12_sync import dry, execute, four_weeks, garmin, live_in_range, push, snapshot  # noqa: E402,F401

NOON = "2026-11-05"                   # "today" of the cleanup scenarios: sessions before it are frozen


@pytest.fixture(autouse=True)
def dated_backups(env, garmin, monkeypatch):
    """The stand-in backup names its file like the real one, after the app's (frozen) clock; ``events`` is the order
    of the backups and the workout deletions."""
    events = []

    def fake_backup(client, out_dir, *, prefix="ALEX · ", start=None, end=None, sleep=None, progress=None):
        events.append("backup")
        out_dir.mkdir(parents=True, exist_ok=True)
        p = out_dir / f"garmin-backup-{env.clock.now:%Y%m%d-%H%M%S}-{len(events):02d}.json"
        p.write_text("{}", encoding="utf-8")
        return p

    real = FakeGarmin.delete_workout

    def delete(self, i):
        events.append("delete")
        return real(self, i)

    monkeypatch.setattr(garmin_tools, "backup", fake_backup)
    monkeypatch.setattr(FakeGarmin, "delete_workout", delete)
    return events


def set_settings(env, **kw):
    s = env.get("/api/settings").json()
    s.update(kw)
    r = env.put("/api/settings", s)
    assert r.status_code == 200, r.text
    return r.json()


def backup_files(env):
    return sorted(p.name for p in (env.folder / "garmin-backups").glob("garmin-backup-*.json"))


def day(env, y, m, d):
    env.clock.set(y, m, d)


def seed(name, date, prefix="ALEX · "):
    i = FakeGarmin().upload_workout({"workoutName": prefix + name, "description": "old",
                                     "workoutSegments": [{"workoutSteps": []}]})["workoutId"]
    if date:
        FakeGarmin().schedule_workout(i, date)
    return i


def rows(d, **match):
    return [r for r in d["rows"] if all(r.get(k) == v for k, v in match.items())]


# ----------------------------------------------------------------------------- the settings
def test_the_options_round_trip_and_the_defaults_stay_out_of_the_file(env):
    def file_settings():
        return json.loads(env.file_bytes())["settings"]
    s = env.get("/api/settings").json()
    assert s["garmin_backup_first"] is None and s["garmin_cleanup"] is None and s["garmin_cleanup_grace_days"] is None
    assert not {"garmin_backup_first", "garmin_cleanup", "garmin_cleanup_grace_days"} & set(file_settings())
    s = set_settings(env, garmin_backup_first=False, garmin_cleanup=True, garmin_cleanup_grace_days=12)
    assert (s["garmin_backup_first"], s["garmin_cleanup"], s["garmin_cleanup_grace_days"]) == (False, True, 12)
    f = file_settings()
    assert (f["garmin_backup_first"], f["garmin_cleanup"], f["garmin_cleanup_grace_days"]) == (False, True, 12)
    ws = M.load_workspace(env.ws())
    assert GS.backup_on(ws.settings) is False and GS.cleanup_on(ws.settings) and GS.grace_days(ws.settings) == 12
    set_settings(env, garmin_backup_first=True, garmin_cleanup=False, garmin_cleanup_grace_days=7)
    assert not {"garmin_backup_first", "garmin_cleanup", "garmin_cleanup_grace_days"} & set(file_settings())
    ws = M.load_workspace(env.ws())
    assert GS.backup_on(ws.settings) and not GS.cleanup_on(ws.settings) and GS.grace_days(ws.settings) == 7


@pytest.mark.parametrize("days", [-1, 31])
def test_the_grace_days_are_between_0_and_30(env, days):
    s = env.get("/api/settings").json()
    r = env.put("/api/settings", {**s, "garmin_cleanup_grace_days": days})
    assert r.status_code == 422 and "garmin_cleanup_grace_days" in json.dumps(r.json())
    assert env.get("/api/settings").json()["garmin_cleanup_grace_days"] is None
    set_settings(env, garmin_cleanup_grace_days=0)
    set_settings(env, garmin_cleanup_grace_days=30)


# ----------------------------------------------------------------------------- back up first
def test_the_first_push_and_then_one_backup_a_day(env, garmin):
    d, res = push(env, to=four_weeks())
    assert d["backup_first"] is True and d["backup_reason"] == "first" and res["backup_reason"] == "first"
    first = backup_files(env)
    assert len(first) == 1 and res["backup_file"].endswith(first[0]) and (env.folder / "garmin-backups" / GS.BACKUP_MARKER).is_file()
    # the same day: skipped, and the answer names today's file
    d2 = dry(env, action="push", to="2026-12-31")
    assert d2["backup_first"] is False and d2["backup_reason"] == "already_today" and d2["backup_existing"] == first[0]
    r = execute(env, "push", d2["dry_run_id"]).json()
    assert r["backup_file"] is None and r["backup_existing"] == first[0] and backup_files(env) == first
    # the next day: a new one, before the changes
    day(env, 2026, 10, 23)
    d3 = dry(env, action="push")
    assert d3["backup_first"] is True and d3["backup_reason"] == "daily" and not d3["nothing_to_do"]
    r = execute(env, "push", d3["dry_run_id"]).json()
    assert r["backup_reason"] == "daily" and r["backup_file"].endswith(backup_files(env)[-1])
    assert len(backup_files(env)) == 2 and backup_files(env)[-1].startswith("garmin-backup-20261023-")


def test_nothing_to_change_takes_no_backup(env, dated_backups):
    push(env)
    day(env, 2026, 10, 24)
    d = dry(env, action="push")
    assert d["nothing_to_do"] and d["backup_first"] is False and d["backup_reason"] is None
    execute(env, "push", d["dry_run_id"])
    assert dated_backups == ["backup"]


def test_with_the_option_off_only_the_first_change_is_backed_up(env, dated_backups):
    set_settings(env, garmin_backup_first=False)
    d, res = push(env, to=four_weeks())
    assert d["backup_reason"] == "first" and dated_backups == ["backup"]          # still forced
    day(env, 2026, 10, 23)
    d2 = dry(env, action="push")
    assert d2["backup_first"] is False and d2["backup_reason"] == "off" and not d2["nothing_to_do"]
    r = execute(env, "push", d2["dry_run_id"]).json()
    assert r["backup_file"] is None and r["backup_existing"] is None and dated_backups == ["backup"]


def test_a_failed_daily_backup_blocks_the_push_and_the_dry_run_stays_valid(env, monkeypatch):
    push(env, to=four_weeks())
    day(env, 2026, 10, 23)
    d = dry(env, action="push")
    good = garmin_tools.backup

    def broken(*a, **k):
        raise garmin_tools.BackupError("disk full")
    monkeypatch.setattr(garmin_tools, "backup", broken)
    before = snapshot()
    r = execute(env, "push", d["dry_run_id"])
    assert r.status_code == 502 and r.json()["detail"]["garmin"] == "backup_failed" and "disk full" in r.json()["error"]
    assert snapshot() == before
    monkeypatch.setattr(garmin_tools, "backup", good)
    assert execute(env, "push", d["dry_run_id"]).status_code == 200                # same dry run, nothing was lost


def test_only_the_30_newest_backups_are_kept_and_nothing_else_is_touched(env):
    out = env.folder / "garmin-backups"
    out.mkdir(parents=True, exist_ok=True)
    old = [f"garmin-backup-20260101-0000{k:02d}.json" for k in range(35)]
    others = ["notes.txt", "garmin-backup-readme.txt", "other.json", "garmin-backups.json"]
    for n in old + others:
        (out / n).write_text("{}", encoding="utf-8")
    _d, res = push(env, to=four_weeks())
    kept = backup_files(env)
    assert len(kept) == 30 and res["backup_file"].endswith(kept[-1])
    assert kept[:-1] == old[6:]                                                  # the 6 oldest went, the new one stayed
    assert all((out / n).is_file() for n in others) and (out / GS.BACKUP_MARKER).is_file()


def test_the_backup_comes_before_the_deletes_when_both_options_are_on(env, dated_backups):
    push(env, to=four_weeks())
    stale = seed("Old session A", "2026-10-28")
    day(env, 2026, 11, 5)
    set_settings(env, garmin_cleanup=True)
    dated_backups.clear()
    d = dry(env, action="push", to=four_weeks(NOON))
    assert d["backup_reason"] == "daily" and rows(d, op="delete", workout_id=stale)
    assert execute(env, "push", d["dry_run_id"]).status_code == 200
    assert dated_backups[0] == "backup" and "delete" in dated_backups and dated_backups.count("backup") == 1
    assert stale not in FakeGarmin.W


# ----------------------------------------------------------------------------- clean up past workouts
def cleanup_day(env, **settings):
    """The plan pushed on Oct 22 (live sessions Oct 22 - Nov 18 on Garmin), then Nov 5: the sessions before it are frozen
    and keep their links; cleanup on with the default 7 days, so the cutoff is Oct 29."""
    push(env, to=four_weeks())
    day(env, 2026, 11, 5)
    set_settings(env, garmin_cleanup=True, **settings)
    return dt.date(2026, 10, 29)


def test_a_workout_last_used_before_the_grace_period_is_deleted_and_the_others_stay(env):
    cutoff = cleanup_day(env)
    old = seed("Used 8 days ago", "2026-10-28")
    on_cutoff = seed("Used on the cutoff day", "2026-10-29")
    recent = seed("Used 3 days ago", "2026-11-02")
    twice = seed("Used 8 days ago and 3 days ago", "2026-10-28")
    FakeGarmin().schedule_workout(twice, "2026-11-02")
    mine = seed("Hill session", "2026-10-20", prefix="My own ")
    d = dry(env, action="push", to=four_weeks(NOON))
    assert {i: [r["date"], r["reason"]] for i in (old,) for r in rows(d, op="delete", workout_id=i)} == {old: ["2026-10-28", "cleanup"]}
    assert not rows(d, op="delete", workout_id=on_cutoff) and not rows(d, op="delete", workout_id=recent)
    assert not rows(d, op="delete", workout_id=twice) and not rows(d, op="delete", workout_id=mine)
    for i in (on_cutoff, recent, twice):
        assert rows(d, op="keep", workout_id=i)                                    # still "kept for history"
    cleaned = {r["workout_id"] for r in d["rows"] if r.get("reason", "") and r["reason"].startswith("cleanup")}
    assert old in cleaned and d["counts"]["cleanup"] == len(cleaned) and d["counts"]["delete"] >= len(cleaned)
    assert any(line.startswith("  cleanup:") and str(cutoff) in line for line in d["lines"])
    assert any(f"(last used 2026-10-28)" in line for line in d["lines"])
    r = execute(env, "push", d["dry_run_id"])
    assert r.status_code == 200 and r.json()["errors"] == []
    assert r.json()["done"]["cleaned"] == len(cleaned)
    assert old not in FakeGarmin.W and all(i in FakeGarmin.W for i in (on_cutoff, recent, twice, mine))
    assert not [v for v in FakeGarmin.C.values() if v["workoutId"] == old]        # its calendar entry went with it
    assert all(FakeGarmin.W[i]["workoutName"].startswith("ALEX · ") or i == mine for i in FakeGarmin.W)


def test_cleanup_clears_the_links_of_the_sessions_and_keeps_their_snapshots(env):
    cleanup_day(env)
    frozen = [e for e in env.calendar() if e["frozen"] and e["garmin"]]
    assert frozen
    live_ids = {e["garmin"]["workout_id"] for e in live_in_range(env, NOON, "2026-11-18") if e["garmin"]}
    d = dry(env, action="push", to=four_weeks(NOON))
    gone = {r["workout_id"] for r in d["rows"] if r["op"] == "delete" and (r.get("reason") or "").startswith("cleanup")}
    # a frozen session whose workout no live session uses and whose last day is before the cutoff is cleaned up
    expect = {e["id"] for e in frozen if e["garmin"]["workout_id"] in gone}
    assert expect and not gone & live_ids
    execute(env, "push", d["dry_run_id"])
    after = {e["id"]: e for e in env.calendar()}
    assert all(after[i]["garmin"] is None and after[i]["frozen"] and after[i]["frozen_snapshot"]
               == next(e for e in frozen if e["id"] == i)["frozen_snapshot"] for i in expect)
    kept = [e for e in frozen if e["id"] not in expect]
    assert all(after[e["id"]]["garmin"] == e["garmin"] for e in kept)
    assert all(e["garmin"] for e in live_in_range(env, NOON, four_weeks(NOON)))  # the live ones are linked as before


def test_a_workout_this_push_schedules_is_never_cleaned_up(env):
    cleanup_day(env)
    d = dry(env, action="push", to=four_weeks(NOON))
    wanted = {e["garmin"]["workout_id"] for e in live_in_range(env, NOON, "2026-11-18") if e["garmin"]}
    deleting = {r["workout_id"] for r in d["rows"] if r["op"] == "delete"}
    assert wanted and deleting and not wanted & deleting
    execute(env, "push", d["dry_run_id"])
    wanted = {e["garmin"]["workout_id"] for e in live_in_range(env, NOON, four_weeks(NOON))}
    assert wanted <= set(FakeGarmin.W) and not wanted & deleting
    d2 = dry(env, action="push", to=four_weeks(NOON))
    assert d2["nothing_to_do"]                                                    # a second push finds nothing more


def test_a_workout_used_after_the_range_still_counts_as_in_use(env):
    cleanup_day(env)
    ws = M.load_workspace(env.ws())
    loc = GS.build_local(ws, dt.date(2026, 11, 5), None)
    frozen_only = sorted(loc.referenced - set(loc.workouts))
    if not frozen_only:
        pytest.skip("every session name is also a live one in this workspace")
    name = frozen_only[0]
    for k, w in list(FakeGarmin.W.items()):                                       # a lone workout of that name
        if w["workoutName"] == name:
            FakeGarmin().delete_workout(k)
    i = FakeGarmin().upload_workout({"workoutName": name, "description": "", "workoutSegments": [{"workoutSteps": []}]})["workoutId"]
    FakeGarmin().schedule_workout(i, "2026-12-20")                                # beyond the range pushed below
    d = dry(env, action="push", to=four_weeks(NOON))
    assert not rows(d, op="delete", workout_id=i)


def test_nothing_is_cleaned_up_when_the_option_is_off(env):
    push(env, to=four_weeks())
    day(env, 2026, 11, 5)
    old = seed("Used 8 days ago", "2026-10-28")
    d = dry(env, action="push", to=four_weeks(NOON))
    assert "cleanup" not in d["counts"] and not [r for r in d["rows"] if (r.get("reason") or "").startswith("cleanup")]
    assert rows(d, op="keep", workout_id=old)
    before = dict(FakeGarmin.W)
    execute(env, "push", d["dry_run_id"])
    assert old in FakeGarmin.W and set(before) <= set(FakeGarmin.W)


def test_the_grace_days_move_the_cutoff(env):
    cleanup_day(env, garmin_cleanup_grace_days=2)                                 # cutoff Nov 3
    a = seed("Used 3 days ago", "2026-11-02")
    b = seed("Used yesterday", "2026-11-04")
    d = dry(env, action="push", to=four_weeks(NOON))
    assert rows(d, op="delete", workout_id=a, date="2026-11-02", reason="cleanup") and not rows(d, op="delete", workout_id=b)
    set_settings(env, garmin_cleanup_grace_days=30)                              # a changed setting stales the dry run
    r = execute(env, "push", d["dry_run_id"])
    assert r.status_code == 409 and a in FakeGarmin.W


def test_a_second_cleanup_push_has_nothing_left_to_delete(env):
    cleanup_day(env)
    seed("Used 8 days ago", "2026-10-28")
    push(env, to=four_weeks(NOON))
    d = dry(env, action="push", to=four_weeks(NOON))
    assert d["nothing_to_do"] and d["counts"]["cleanup"] == 0
