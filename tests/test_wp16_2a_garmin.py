"""Wave 2a review fix pack (WP16, Nov 6, 2026): the Garmin push records only what Garmin really has, keeps its links
when something is saved while it runs, and its backups cover what cleanup deletes. Fake in-memory Garmin
(tests/fakes.py): no login, no network.

Covered: a failed or unreached workout update keeps the sessions' old links (D-W143, D-W145 amended); a settings
write during a push neither refuses nor loses the links; the dry run's link count matches the links written; the
automatic backup's calendar reaches back to what cleanup deletes and the first-change backup is never trimmed
(D-W148, D-W149 amended); a workout not seen on the scanned calendar says since when.
"""
import datetime as dt
import json
import sys

import fakes

FakeGarmin = fakes.install()

from alex import garmin_sync as GS  # noqa: E402
from alex import garmin_tools  # noqa: E402
from alex.store import ChangeOp, Patch  # noqa: E402
from test_wp12_cleanup import cleanup_day, rows, seed, set_settings  # noqa: E402
from test_wp12_sync import TODAY, dry, execute, four_weeks, garmin, live_in_range, push  # noqa: E402,F401


def first_live_workout(env, to):
    e = live_in_range(env, TODAY, to)[0]
    return e["workout"], [x for x in live_in_range(env, TODAY, to) if x["workout"] == e["workout"]]


def edit_description(env, wid, text):
    wo = env.get(f"/api/workouts/{wid}").json()
    wo["description"] = text
    r = env.put(f"/api/workouts/{wid}", wo)
    assert r.status_code == 200, r.text


def links(env, ids):
    return {e["id"]: e["garmin"] for e in env.calendar() if e["id"] in ids}


def test_a_failed_update_keeps_the_old_links_and_the_sessions_stay_pending(env, monkeypatch):
    to = four_weeks()
    push(env, to=to)
    wid, uses = first_live_workout(env, to)
    ids = {e["id"] for e in uses}
    before = links(env, ids)
    pending0 = env.get("/api/garmin/status").json()["pending_changes"]
    edit_description(env, wid, "Changed after the push")
    pending1 = env.get("/api/garmin/status").json()["pending_changes"]
    assert pending1 >= pending0 + len(ids)
    d = dry(env, action="push", to=to)
    assert d["counts"]["update"] >= 1

    def refuse(self, i, p):
        raise RuntimeError("500 Server Error")
    monkeypatch.setattr(FakeGarmin, "update_workout", refuse)
    res = execute(env, "push", d["dry_run_id"]).json()
    assert res["done"].get("updated", 0) == 0 and res["errors"]
    assert links(env, ids) == before                                  # nothing claims the new version
    assert env.get("/api/garmin/status").json()["pending_changes"] == pending1
    monkeypatch.undo()
    monkeypatch.setenv(GS.TOKENSTORE_ENV, str(garmin.tokens))          # QoL-23: never the old home token folder
    d2 = dry(env, action="push", to=to)                               # the next dry run offers the update again
    assert d2["counts"]["update"] >= 1 and d2["counts"]["link"] >= len(ids)
    res2 = execute(env, "push", d2["dry_run_id"]).json()
    assert res2["errors"] == [] and res2["done"]["updated"] >= 1
    assert all(g["pushed_hash"] != before[i]["pushed_hash"] for i, g in links(env, ids).items())


def test_updates_never_reached_after_a_429_keep_their_old_links(env, monkeypatch):
    to = four_weeks()
    push(env, to=to)
    wid, uses = first_live_workout(env, to)
    ids = {e["id"] for e in uses}
    before = links(env, ids)
    edit_description(env, wid, "Changed after the push")
    d = dry(env, action="push", to=to)

    def limited(self, i, p):
        raise sys.modules["garminconnect"].GarminConnectTooManyRequestsError("429")
    monkeypatch.setattr(FakeGarmin, "update_workout", limited)
    res = execute(env, "push", d["dry_run_id"]).json()
    assert res["stopped"] == "rate_limited"
    assert links(env, ids) == before


def test_a_write_during_the_push_is_kept_and_the_links_are_saved(env, monkeypatch):
    to = four_weeks()
    d = dry(env, action="push", to=to)
    real = FakeGarmin.schedule_workout
    wrote = {}

    def schedule(self, i, day):
        if not wrote:                                                 # another tab saves a setting meanwhile
            store = env.state.require_store()
            s = store.data()["settings"]
            s["garmin_cleanup_grace_days"] = 12
            store.apply_change(ChangeOp("Settings", [Patch(("settings",), None, s)]), if_match=store.etag)
            wrote["status"] = 200
        return real(self, i, day)
    monkeypatch.setattr(FakeGarmin, "schedule_workout", schedule)
    r = execute(env, "push", d["dry_run_id"])
    assert wrote["status"] == 200
    assert r.status_code == 200, r.text
    res = r.json()
    live = live_in_range(env, TODAY, to)
    assert res["done"]["linked"] == len(live) == d["counts"]["link"]
    assert all(e["garmin"] for e in live)
    assert env.get("/api/settings").json()["garmin_cleanup_grace_days"] == 12      # the write made meanwhile stays
    assert env.get("/api/garmin/status").json()["last_push"] is not None


def test_the_link_count_of_the_dry_run_matches_the_links_written(env):
    to = four_weeks()
    d, res = push(env, to=to)
    assert res["done"]["linked"] == d["counts"]["link"]


def test_the_backup_reaches_back_to_what_cleanup_deletes(env, monkeypatch):
    cleanup_day(env)
    old = seed("Used last year", None)
    FakeGarmin().schedule_workout(old, "2026-10-16")                  # the first session's day: inside the scan
    starts = []

    def fake_backup(client, out_dir, *, prefix="ALEX · ", start=None, end=None, sleep=None, progress=None):
        starts.append(start)
        out_dir.mkdir(parents=True, exist_ok=True)
        p = out_dir / "garmin-backup-20261105-090000.json"
        p.write_text("{}", encoding="utf-8")
        return p
    monkeypatch.setattr(garmin_tools, "backup", fake_backup)
    d = dry(env, action="push", to=four_weeks("2026-11-05"))
    assert rows(d, op="delete", workout_id=old)
    dr = GS._dry_runs[d["dry_run_id"]]
    assert dr.backup_from is not None and dr.backup_from <= dt.date(2026, 10, 16)
    assert d["backup_reason"] == "daily"
    assert execute(env, "push", d["dry_run_id"]).status_code == 200
    assert starts and starts[0] is not None and starts[0] <= dr.backup_from


def test_backup_since_reaches_further_back_than_a_year(env, monkeypatch, tmp_path):
    starts = []

    def fake_backup(client, out_dir, *, prefix="ALEX · ", start=None, end=None, sleep=None, progress=None):
        starts.append(start)
        out_dir.mkdir(parents=True, exist_ok=True)
        p = out_dir / "garmin-backup-20261105-090000.json"
        p.write_text("{}", encoding="utf-8")
        return p
    monkeypatch.setattr(garmin_tools, "backup", fake_backup)
    GS._backup(FakeGarmin(), tmp_path, "ALEX · ", "daily", dt.date(2024, 3, 1))
    GS._backup(FakeGarmin(), tmp_path, "ALEX · ", "daily")
    assert starts == [dt.date(2024, 3, 1), None]                      # None = the module's default (today - 1 year)


def test_the_first_change_backup_is_never_trimmed(env):
    out = env.folder / "garmin-backups"
    out.mkdir(parents=True, exist_ok=True)
    old = [f"garmin-backup-20260101-0000{k:02d}.json" for k in range(35)]
    for n in old:
        (out / n).write_text("{}", encoding="utf-8")
    (out / GS.BACKUP_MARKER).write_text(json.dumps({"backup": old[0], "taken": "2026-01-01T00:00:00"}),
                                        encoding="utf-8")
    _d, res = push(env, to=four_weeks())
    assert res["backup_reason"] == "daily"
    kept = sorted(p.name for p in out.glob("garmin-backup-*.json"))
    assert old[0] in kept and len(kept) == 31                         # the 30 newest + the first-change one
    assert old[1] not in kept and old[5] not in kept and old[6] in kept     # the 5 oldest others went


def test_a_workout_not_seen_on_the_scanned_calendar_says_since_when(env):
    cleanup_day(env)
    live = {e["name"] for e in env.calendar(resolved="true") if not e["frozen"]}
    by_name = {w["workoutName"]: i for i, w in FakeGarmin.W.items()}
    names = [e["name"] for e in env.calendar(resolved="true")
             if e["frozen"] and e["name"] in by_name and e["name"] not in live]
    assert names, "the fixture needs a frozen session whose workout no live session uses"
    never = by_name[names[0]]
    for sid in [k for k, v in FakeGarmin.C.items() if v["workoutId"] == never]:
        FakeGarmin().unschedule_workout(sid)                  # its calendar entries are gone (removed by hand)
    d = dry(env, action="push", to=four_weeks("2026-11-05"))
    r = rows(d, op="delete", workout_id=never)
    assert r and r[0]["reason"] == "cleanup_unused" and r[0]["date"] == "2026-10-12"
    assert any("(not on the calendar since 2026-10-12)" in line for line in d["lines"])
    assert not any("never on the calendar" in line for line in d["lines"])


def day_preview(env, e):
    body = {k: e.get(k) for k in ("workout", "date", "km", "overrides", "removed", "added", "local_blocks", "halfway")}
    body = {k: v for k, v in body.items() if v is not None}
    r = env.post("/api/preview/workout", body)
    assert r.status_code == 200, r.text
    return r.json()


def _leaves(steps):
    for s in steps:
        if s.get("steps"):
            yield from _leaves(s["steps"])
        else:
            yield s


def recoveries(preview):
    """The timed recoveries of a day (a % recovery becomes a time)."""
    return [s["end_value"] for st in preview["steps"] for s in _leaves([st["norm"]])
            if s["step_type"] in ("recovery", "rest") and s["end"] == "time"]


def test_a_vo2_pace_change_changes_the_percent_recoveries_in_previews_and_in_the_next_dry_run(env):
    """WP6 accept: "Changing VO2 pace changes % recoveries in previews and in the next dry run"."""
    to = "2026-11-30"
    push(env, to=to)
    vo2 = [e for e in live_in_range(env, TODAY, to) if e["workout"] == "wo_vo2"]
    e = next(x for x in vo2 if recoveries(day_preview(env, x)))     # VO2 5x1000 m on Nov 20: a 70% jog
    before = day_preview(env, e)
    p = env.get("/api/profile").json()
    old = p["run"]["paces"]["vo2"]
    m, s = (int(x) for x in old.split(":"))
    p["run"]["paces"]["vo2"] = f"{m}:{s + 20:02d}" if s < 40 else f"{m + 1}:{s - 40:02d}"     # 20 s/km slower
    impact = env.post("/api/impact", {"kind": "profile", "after": p}).json()
    assert impact["future_days"] >= len(vo2)
    assert env.put("/api/profile", p).status_code == 200
    after = day_preview(env, e)
    assert sum(recoveries(after)) > sum(recoveries(before))           # % of a slower rep = a longer recovery
    d = dry(env, action="push", to=to)
    changed = {r["name"] for r in d["rows"] if r["op"] in ("update", "create")}
    assert after["name"] in changed
    res = execute(env, "push", d["dry_run_id"]).json()
    assert res["errors"] == []
    g = next(x for x in env.calendar() if x["id"] == e["id"])["garmin"]
    sent = FakeGarmin.W[g["workout_id"]]
    assert g["pushed_hash"] == next(x for x in env.calendar(resolved="true") if x["id"] == e["id"])["hash"]
    sent_values = {v for v in _payload_values(sent, "endConditionValue")}
    assert set(recoveries(after)) <= sent_values and not set(recoveries(before)) & sent_values - set(recoveries(after))


def _payload_values(node, key):
    if isinstance(node, dict):
        for k, v in node.items():
            if k == key:
                yield v
            yield from _payload_values(v, key)
    elif isinstance(node, list):
        for v in node:
            yield from _payload_values(v, key)
