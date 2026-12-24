"""WP19b: the Garmin account tools as library functions and CLI (alex/garmin_tools.py), against the fake Garmin only.

Covered (docs/sync.md#account-backup-delete-and-restore without the browser): the restore payload stripping, backup of
explicit ids with its reason, the delete preview (fresh read, Garmin-managed only when ticked, gone ids, past / future
counts, the phrase over 10), the delete run (backup first, a failed backup deletes nothing, a stop on the n-th delete),
the restore preview (same name + steps skipped, Garmin-managed skipped, reschedule future / all / none, a day already
taken skipped), the backup -> delete -> restore round trip, and the CLI paths (preview, execute, the phrase gate with
exit 2, the backup folder: --out, the remembered data folder, or stop).
"""
import copy
import datetime as dt
import json

import pytest

import fakes
from alex import garmin_tools as GT

FakeGarmin = fakes.install()
TODAY = dt.date(2026, 11, 18)
NOSLEEP = lambda: None  # noqa: E731


@pytest.fixture(autouse=True)
def clean(monkeypatch):
    fakes.install()
    FakeGarmin.reset()
    monkeypatch.setattr(GT.time, "sleep", lambda s: None)
    monkeypatch.setattr(GT, "default_backup_dir", lambda *_a: None)      # never the user's remembered data folder
    yield
    FakeGarmin.reset()


def steps(*kinds):
    return [{"type": "ExecutableStepDTO", "stepOrder": i + 1, "stepType": {"stepTypeKey": k},
             "endCondition": {"conditionTypeKey": "distance"}, "endConditionValue": 1000.0 * (i + 1),
             "targetType": {"workoutTargetTypeKey": "no.target"}} for i, k in enumerate(kinds)]


def add(name, kinds=("warmup", "interval", "cooldown"), extra=None):
    p = {"workoutName": name, "description": f"{name} [ALEX:abcd1234]", "sportType": {"sportTypeKey": "running"},
         "workoutSegments": [{"segmentOrder": 1, "workoutSteps": steps(*kinds)}]}
    p.update(extra or {})
    return FakeGarmin().upload_workout(p)["workoutId"]


def sched(wid, date):
    FakeGarmin().schedule_workout(wid, date)


def account():
    return copy.deepcopy(FakeGarmin.W), copy.deepcopy(FakeGarmin.C)


# ----------------------------------------------------------------------------- payload stripping
def test_strip_payload_removes_ids_owner_dates_sharing_and_managed_markers_at_every_level():
    detail = {
        "workoutId": 7, "ownerId": 1, "author": {"userProfilePk": 1}, "createdDate": "x", "updatedDate": "y",
        "uploadTimestamp": "z", "shared": True, "sharedWithUsers": [2], "consumer": "c", "consumerName": "n",
        "consumerImageURL": "u", "workoutProvider": "p", "workoutSourceId": "s", "trainingPlanId": 3, "atpPlanId": 4,
        "workoutName": "ALEX · Tempo", "description": "d", "sportType": {"sportTypeId": 1, "sportTypeKey": "running"},
        "workoutSegments": [{"segmentOrder": 1, "sportType": {"sportTypeKey": "running"}, "workoutSteps": [
            {"stepId": 11, "stepOrder": 1, "type": "ExecutableStepDTO", "stepType": {"stepTypeKey": "warmup"}},
            {"stepId": 12, "stepOrder": 2, "type": "RepeatGroupDTO", "numberOfIterations": 3, "workoutSteps": [
                {"stepId": 13, "stepOrder": 3, "type": "ExecutableStepDTO", "workoutId": 7, "ownerId": 1}]}]}]}
    before = copy.deepcopy(detail)
    out = GT.strip_payload(detail)
    assert detail == before                                                # a new dict, the input untouched
    text = json.dumps(out)
    for k in ("workoutId", "ownerId", "author", "createdDate", "updatedDate", "uploadTimestamp", "shared",
              "sharedWithUsers", "consumer", "workoutProvider", "workoutSourceId", "trainingPlanId", "atpPlanId",
              "stepId"):
        assert f'"{k}' not in text, k
    assert out["workoutName"] == "ALEX · Tempo" and out["description"] == "d"
    assert out["sportType"] == {"sportTypeId": 1, "sportTypeKey": "running"}
    rep = out["workoutSegments"][0]["workoutSteps"][1]
    assert rep["numberOfIterations"] == 3 and rep["workoutSteps"] == [{"stepOrder": 3, "type": "ExecutableStepDTO"}]
    assert GT.STRIP_KEYS >= {"workoutId", "ownerId", "stepId"}


def test_error_kind():
    gc = fakes.install()
    import sys
    assert GT.error_kind(sys.modules["garminconnect"].GarminConnectTooManyRequestsError("x")) == "rate_limited"
    assert GT.error_kind(RuntimeError("429 Client Error")) == "rate_limited"
    assert GT.error_kind(RuntimeError("item 14290 failed")) == "error"
    assert GT.error_kind(sys.modules["garminconnect"].GarminConnectAuthenticationError("x")) == "login_required"
    assert gc is FakeGarmin


# ----------------------------------------------------------------------------- backup with ids
def test_backup_of_ids_holds_only_those_workouts_and_their_calendar(tmp_path):
    a, b, c = add("ALEX · A"), add("Mine"), add("ALEX · C")
    sched(a, "2026-11-20")
    sched(b, "2026-11-21")
    sched(c, "2026-12-01")
    sched(c, "2025-12-30")
    p = GT.backup(FakeGarmin(), tmp_path, ids=[c, a], reason="before delete", sleep=NOSLEEP,
                  start=dt.date(2025, 11, 1), end=dt.date(2026, 12, 31))
    d = json.loads(p.read_text(encoding="utf-8"))
    assert sorted(w["id"] for w in d["workouts"]) == [a, c]
    assert sorted((x["workoutId"], x["date"]) for x in d["calendar"]) == [(a, "2026-11-20"), (c, "2025-12-30"),
                                                                           (c, "2026-12-01")]
    assert d["meta"]["reason"] == "before delete" and d["meta"]["scope"] == "ids" and d["meta"]["ids"] == [c, a]
    assert all(w["detail"]["workoutSegments"] for w in d["workouts"])
    full = json.loads(GT.backup(FakeGarmin(), tmp_path / "all", sleep=NOSLEEP).read_text(encoding="utf-8"))
    assert full["meta"]["scope"] == "all" and "reason" not in full["meta"] and full["counts"]["workouts"] == 3


def test_backup_of_ids_that_require_all_fails_without_a_file_when_one_cant_be_read(tmp_path):
    a, b = add("ALEX · A"), add("B")
    FakeGarmin.fail_at("get_workout_by_id", 2, "error")                 # B is listed but can't be read
    with pytest.raises(GT.BackupError, match="nothing was saved") as e:
        GT.backup(FakeGarmin(), tmp_path, ids=[a, b], require_all=True, sleep=NOSLEEP)
    assert not isinstance(e.value, GT.GoneError)
    # review fix pack: an id neither listed nor readable is gone from Garmin (the delete answers "look again")
    with pytest.raises(GT.GoneError, match="not on Garmin any more") as e:
        GT.backup(FakeGarmin(), tmp_path, ids=[a, 999], require_all=True, sleep=NOSLEEP)
    assert e.value.ids == [999]
    assert not list(tmp_path.glob("*.json"))
    p = GT.backup(FakeGarmin(), tmp_path, ids=[a, 999], sleep=NOSLEEP)   # without require_all: listed, not fatal
    assert json.loads(p.read_text(encoding="utf-8"))["counts"]["unreadable"] == 1


# ----------------------------------------------------------------------------- delete preview
def test_delete_preview_reads_garmin_skips_managed_and_gone_and_changes_nothing():
    FakeGarmin.DETAIL_IDS = True                         # the detail carries the dates, as Garmin's does
    a, b = add("ALEX · A"), add("Other")
    m = add("Coach day", extra={"trainingPlanId": 9})
    sched(a, "2026-11-10")
    sched(a, "2026-11-25")
    sched(a, "2026-12-02")
    before = account()
    plan = GT.delete_preview(FakeGarmin(), [a, b, m, 555], today=TODAY, sleep=NOSLEEP, linked={a: 3})
    assert account() == before
    rows = {r["id"]: r for r in plan["rows"]}
    assert [r["id"] for r in plan["rows"]] == [a, b, m, 555]
    assert plan["delete_ids"] == [a, b]
    assert rows[m]["action"] == "skip" and rows[m]["reason"] == "garmin_managed"
    assert rows[555]["action"] == "skip" and rows[555]["reason"] == "gone"
    assert rows[a]["source"] == "alex" and rows[b]["source"] == "other" and rows[m]["source"] == "garmin_managed"
    assert rows[a]["future_scheduled"] == 2 and rows[a]["past_scheduled"] == 1 and rows[a]["linked_sessions"] == 3
    assert rows[a]["created"] == "2026-10-01T08:00:00"
    assert plan["counts"]["linked_sessions"] == 3 and plan["counts"]["garmin_managed"] == 1
    assert plan["confirm_phrase"] is None
    ticked = GT.delete_preview(FakeGarmin(), [a], include_managed=[m], today=TODAY, sleep=NOSLEEP)
    assert ticked["delete_ids"] == [a, m] and ticked["counts"]["garmin_managed_deleted"] == 1


def test_a_workout_whose_calendar_item_is_garmin_managed_is_skipped_unless_ticked():
    """Review fix: the library tags a workout managed from its calendar items too; the delete preview must agree, so
    an id sent without the tick is never deleted."""
    c = add("Coach run")
    sched(c, "2026-11-25")
    next(v for v in FakeGarmin.C.values() if v["workoutId"] == c)["trainingPlanId"] = 9
    plan = GT.delete_preview(FakeGarmin(), [c], today=TODAY, sleep=NOSLEEP)
    row = plan["rows"][0]
    assert row["source"] == "garmin_managed" and row["action"] == "skip" and plan["delete_ids"] == []
    ticked = GT.delete_preview(FakeGarmin(), [], include_managed=[c], today=TODAY, sleep=NOSLEEP)
    assert ticked["delete_ids"] == [c]


def test_the_phrase_is_needed_over_ten():
    ids = [add(f"w{i}") for i in range(11)]
    assert GT.delete_preview(FakeGarmin(), ids[:10], today=TODAY, sleep=NOSLEEP)["confirm_phrase"] is None
    assert GT.delete_preview(FakeGarmin(), ids, today=TODAY, sleep=NOSLEEP)["confirm_phrase"] == "DELETE 11"


def test_a_429_in_the_preview_raises():
    a = add("A")
    FakeGarmin.fail_at("get_workout_by_id", 1, "429")
    with pytest.raises(Exception) as e:
        GT.delete_preview(FakeGarmin(), [a], today=TODAY, sleep=NOSLEEP)
    assert GT.error_kind(e.value) == "rate_limited"


# ----------------------------------------------------------------------------- delete run
def test_delete_run_backs_up_exactly_those_ids_then_deletes_them_in_order(tmp_path):
    a, b, keep = add("ALEX · A"), add("ALEX · B"), add("ALEX · Keep")
    sched(a, "2026-12-01")
    sched(keep, "2026-12-01")
    plan = GT.delete_preview(FakeGarmin(), [b, a], today=TODAY, sleep=NOSLEEP)
    calls = []
    orig = FakeGarmin.delete_workout

    def spy(self, i):
        calls.append(i)
        return orig(self, i)
    FakeGarmin.delete_workout = spy
    try:
        res = GT.delete_run(FakeGarmin(), plan, tmp_path, sleep=NOSLEEP, today=TODAY)
    finally:
        FakeGarmin.delete_workout = orig
    assert calls == [b, a] and res["deleted"] == [b, a] and res["not_deleted"] == [] and res["stopped"] is None
    assert set(FakeGarmin.W) == {keep} and [v["workoutId"] for v in FakeGarmin.C.values()] == [keep]
    d = json.loads(open(res["backup_file"], encoding="utf-8").read())
    assert sorted(w["id"] for w in d["workouts"]) == sorted([a, b]) and d["meta"]["reason"] == "before delete"
    assert [c["workoutId"] for c in d["calendar"]] == [a]
    assert d["calendar_range"]["from"] <= (dt.date.today() - dt.timedelta(days=365)).isoformat()


def test_a_failed_backup_deletes_nothing(tmp_path):
    a, b = add("A"), add("B")
    plan = GT.delete_preview(FakeGarmin(), [a, b], today=TODAY, sleep=NOSLEEP)
    FakeGarmin.fail_at("get_scheduled_workouts", 1, "error")
    before = account()
    with pytest.raises(GT.BackupError):
        GT.delete_run(FakeGarmin(), plan, tmp_path, sleep=NOSLEEP)
    assert account() == before and not list(tmp_path.glob("*.json"))


def test_a_stop_on_the_nth_delete_reports_done_and_remaining(tmp_path):
    ids = [add(f"w{i}") for i in range(5)]
    plan = GT.delete_preview(FakeGarmin(), ids, today=TODAY, sleep=NOSLEEP)
    FakeGarmin.fail_at("delete_workout", 3, "429")
    res = GT.delete_run(FakeGarmin(), plan, tmp_path, sleep=NOSLEEP)
    assert res["deleted"] == ids[:2] and res["not_deleted"] == ids[2:] and res["stopped"] == "rate_limited"
    assert len(res["errors"]) == 1 and "429" in res["errors"][0]
    assert set(FakeGarmin.W) == set(ids[2:])


# ----------------------------------------------------------------------------- restore
def _backup(tmp_path, **kw):
    return GT.load(GT.backup(FakeGarmin(), tmp_path, sleep=NOSLEEP, start=dt.date(2025, 11, 1),
                             end=dt.date(2027, 11, 30), **kw))


def test_round_trip_backup_delete_restore(tmp_path):
    FakeGarmin.DETAIL_IDS = True                         # details as Garmin answers them (ids, owner, step ids)
    a = add("ALEX · Tempo", ("warmup", "interval", "recovery", "cooldown"))
    b = add("My hills", ("warmup", "interval", "cooldown"))
    sched(a, "2026-11-01")                                # past
    sched(a, "2026-11-25")
    sched(b, "2026-12-03")
    steps_before = {w["workoutName"]: GT.norm_steps(FakeGarmin().get_workout_by_id(i)) for i, w in FakeGarmin.W.items()}
    plan = GT.delete_preview(FakeGarmin(), [a, b], today=TODAY, sleep=NOSLEEP)
    res = GT.delete_run(FakeGarmin(), plan, tmp_path, sleep=NOSLEEP, today=TODAY)
    assert FakeGarmin.W == {} and FakeGarmin.C == {}
    data = GT.load(res["backup_file"])
    rp = GT.restore_preview(FakeGarmin(), data, [a, b], "future", today=TODAY, sleep=NOSLEEP)
    assert rp["counts"]["create"] == 2 and rp["counts"]["schedule"] == 2
    assert sorted(d for _o, d in rp["schedules"]) == ["2026-11-25", "2026-12-03"]
    for u in rp["uploads"]:
        assert "workoutId" not in json.dumps(u["payload"]) and "stepId" not in json.dumps(u["payload"])
    out = GT.restore_run(FakeGarmin(), rp, sleep=NOSLEEP)
    assert out["done"] == {"created": 2, "scheduled": 2} and out["stopped"] is None
    assert set(out["id_map"]) == {a, b} and not set(out["id_map"].values()) & {a, b}       # new ids
    names = {w["workoutName"]: i for i, w in FakeGarmin.W.items()}
    assert set(names) == {"ALEX · Tempo", "My hills"}
    for name, i in names.items():
        assert GT.norm_steps(FakeGarmin().get_workout_by_id(i)) == steps_before[name]
        assert "ownerId" not in FakeGarmin.W[i]
    assert sorted((v["title"], v["date"]) for v in FakeGarmin.C.values()) == [("ALEX · Tempo", "2026-11-25"),
                                                                              ("My hills", "2026-12-03")]
    again = GT.restore_preview(FakeGarmin(), data, [a, b], "future", today=TODAY, sleep=NOSLEEP)
    assert again["uploads"] == again["schedules"] == []
    assert {r["reason"] for r in again["rows"]} == {"same_content", "already_scheduled"}


def test_restore_skips_same_name_same_steps_and_garmin_managed_and_taken_days(tmp_path):
    a = add("ALEX · Same")
    b = add("ALEX · Changed", ("warmup", "cooldown"))
    m = add("Coach", extra={"trainingPlanId": 1})
    sched(b, "2026-11-30")
    sched(b, "2026-12-07")
    sched(b, "2026-10-01")
    data = _backup(tmp_path)
    # the account now: A as it was, B edited (other steps) and still scheduled on Dec 7 only
    FakeGarmin().update_workout(b, {**FakeGarmin.W[b], "workoutSegments": [{"workoutSteps": steps("interval")}]})
    for k in [k for k, v in FakeGarmin.C.items() if v["date"] != "2026-12-07"]:
        FakeGarmin().unschedule_workout(k)
    before = account()
    rp = GT.restore_preview(FakeGarmin(), data, [a, b, m, 4242], "future", today=TODAY, sleep=NOSLEEP)
    assert account() == before
    why = {(r["workout_id"], r.get("date")): (r["op"], r.get("reason")) for r in rp["rows"]}
    assert why[(a, None)] == ("keep", "same_content") and why[(m, None)] == ("keep", "garmin_managed")
    assert why[(4242, None)] == ("keep", "not_in_backup") and why[(b, None)] == ("create", None)
    assert why[(b, "2026-11-30")] == ("schedule", None) and why[(b, "2026-12-07")] == ("keep", "already_scheduled")
    assert (b, "2026-10-01") not in why                                       # past: not with "future"
    assert next(r for r in rp["rows"] if r["workout_id"] == a)["account_id"] == a
    assert rp["lines"][0] == "Restore 1 workouts, schedule 1 days:"
    every = GT.restore_preview(FakeGarmin(), data, [b], "all", today=TODAY, sleep=NOSLEEP)
    assert sorted(d for _o, d in every["schedules"]) == ["2026-10-01", "2026-11-30"]
    assert GT.restore_preview(FakeGarmin(), data, [b], "none", today=TODAY, sleep=NOSLEEP)["schedules"] == []
    with pytest.raises(GT.ToolError):
        GT.restore_preview(FakeGarmin(), data, [], "future", sleep=NOSLEEP)


def test_restore_stops_at_the_first_error(tmp_path):
    a, b = add("A"), add("B")
    sched(a, "2026-12-01")
    data = _backup(tmp_path)
    for i in (a, b):
        FakeGarmin().delete_workout(i)
    rp = GT.restore_preview(FakeGarmin(), data, [a, b], today=TODAY, sleep=NOSLEEP)
    FakeGarmin.fail_at("upload_workout", 2, "error")
    out = GT.restore_run(FakeGarmin(), rp, sleep=NOSLEEP)
    assert out["done"] == {"created": 1, "scheduled": 0} and out["stopped"] == "error" and list(out["id_map"]) == [a]
    assert FakeGarmin.C == {}                                                  # schedules never reached


# ----------------------------------------------------------------------------- CLI
def test_cli_delete_preview_changes_nothing(tmp_path, capsys):
    a = add("ALEX · A")
    before = account()
    assert GT.main(["delete", "--ids", str(a)], client=FakeGarmin()) == 0
    out = capsys.readouterr().out
    assert "Delete 1 workouts" in out and "Preview only" in out and account() == before


def test_cli_delete_execute_with_out_and_the_phrase_gate(tmp_path, capsys):
    ids = [add(f"ALEX · {i}") for i in range(12)]
    before = account()
    args = ["delete", "--ids", ",".join(map(str, ids)), "--execute", "--out", str(tmp_path)]
    assert GT.main(args, client=FakeGarmin()) == 2
    err = capsys.readouterr().err
    assert '--confirm "DELETE 12"' in err and account() == before and not list(tmp_path.iterdir())
    assert GT.main(args + ["--confirm", "DELETE 11"], client=FakeGarmin()) == 2 and account() == before
    assert GT.main(args + ["--confirm", "DELETE 12"], client=FakeGarmin()) == 0
    out = capsys.readouterr().out
    assert "Deleted 12 of 12" in out and "next push" in out and FakeGarmin.W == {}
    files = list(tmp_path.glob("garmin-backup-*.json"))
    assert len(files) == 1 and GT.load(files[0])["meta"]["reason"] == "before delete"


def test_cli_delete_needs_a_backup_folder(tmp_path, capsys, monkeypatch):
    a = add("A")
    assert GT.main(["delete", "--ids", str(a), "--execute"], client=FakeGarmin()) == 1
    assert "--out" in capsys.readouterr().err and a in FakeGarmin.W
    monkeypatch.setattr(GT, "default_backup_dir", lambda *_a: tmp_path / "data" / "garmin-backups")
    assert GT.main(["delete", "--ids", str(a), "--execute"], client=FakeGarmin()) == 0
    assert a not in FakeGarmin.W and len(list((tmp_path / "data" / "garmin-backups").glob("*.json"))) == 1


def test_cli_managed_only_with_include_managed(tmp_path, capsys):
    m = add("Coach", extra={"trainingPlanId": 3})
    assert GT.main(["delete", "--ids", str(m), "--execute", "--out", str(tmp_path)], client=FakeGarmin()) == 0
    assert m in FakeGarmin.W and "Nothing to delete" in capsys.readouterr().out
    assert GT.main(["delete", "--ids", str(m), "--include-managed", str(m), "--execute", "--out", str(tmp_path)],
                   client=FakeGarmin()) == 0
    assert m not in FakeGarmin.W


def test_cli_backup_ids_and_default_folder(tmp_path, capsys, monkeypatch):
    a, b = add("A"), add("B")
    assert GT.main(["backup"], client=FakeGarmin()) == 1                 # no --out, no remembered data folder
    assert "--out" in capsys.readouterr().err
    monkeypatch.setattr(GT, "default_backup_dir", lambda *_a: tmp_path / "garmin-backups")
    assert GT.main(["backup", "--ids", f"{b}"], client=FakeGarmin()) == 0
    f = list((tmp_path / "garmin-backups").glob("*.json"))
    d = GT.load(f[0])
    assert [w["id"] for w in d["workouts"]] == [b] and d["meta"]["reason"] == "manual"
    assert a in FakeGarmin.W


def test_cli_refuses_a_backup_folder_inside_the_app_folder(capsys):
    a = add("A")
    assert GT.main(["delete", "--ids", str(a), "--execute", "--out", str(GT.APP_FOLDER / "garmin-backups")],
                   client=FakeGarmin()) == 1
    assert "app folder" in capsys.readouterr().err and a in FakeGarmin.W


def test_cli_restore_preview_then_execute(tmp_path, capsys):
    a = add("ALEX · A")
    sched(a, "2027-01-05")
    f = GT.backup(FakeGarmin(), tmp_path, sleep=NOSLEEP)
    FakeGarmin().delete_workout(a)
    assert GT.main(["restore", str(f), "--ids", str(a)], client=FakeGarmin()) == 0
    out = capsys.readouterr().out
    assert "Restore 1 workouts, schedule 1 days" in out and "Preview only" in out and FakeGarmin.W == {}
    assert GT.main(["restore", str(f), "--ids", str(a), "--execute"], client=FakeGarmin()) == 0
    out = capsys.readouterr().out
    assert "Restored 1 workouts, scheduled 1 days" in out
    (new,) = FakeGarmin.W
    assert f"#{a} -> #{new}" in out and [v["date"] for v in FakeGarmin.C.values()] == ["2027-01-05"]


def test_cli_restore_rejects_other_files(tmp_path, capsys):
    f = tmp_path / "x.json"
    f.write_text("{}", encoding="utf-8")
    assert GT.main(["restore", str(f), "--ids", "1"], client=FakeGarmin()) == 1


# ============================================================================= wave 3b review fix pack (Nov 19)
from alex import garmin_sync as GS  # noqa: E402

BS = chr(92)


def _drop_detail_markers(monkeypatch):
    """The detail without the Garmin-managed markers (the listing keeps them)."""
    orig = FakeGarmin.get_workout_by_id

    def detail(self, i):
        d = dict(orig(self, i))
        for k in ("trainingPlanId", "atpPlanId", "adaptiveCoachingPlanId", "coachPlanId"):
            d.pop(k, None)
        return d
    monkeypatch.setattr(FakeGarmin, "get_workout_by_id", detail)


def test_fix1_a_marker_in_the_listing_only_makes_the_delete_preview_skip_it(tmp_path, monkeypatch, capsys):
    """Finding 1: managed when the listing, the detail OR a calendar item has a marker (D-W151, D-W226)."""
    m = add("Coach X", extra={"trainingPlanId": 9})
    _drop_detail_markers(monkeypatch)
    plan = GT.delete_preview(FakeGarmin(), [m], today=TODAY, sleep=NOSLEEP)
    assert plan["rows"][0]["source"] == "garmin_managed" and plan["delete_ids"] == []
    # the CLI path agrees: nothing deleted without --include-managed
    assert GT.main(["delete", "--ids", str(m), "--execute", "--out", str(tmp_path)], client=FakeGarmin()) == 0
    assert m in FakeGarmin.W and "Nothing to delete" in capsys.readouterr().out


def test_fix2_a_calendar_marker_makes_the_backed_up_workout_managed_and_it_is_never_restored(tmp_path):
    """Finding 2: the backup upgrades the workout's tag from its calendar items; restore and backup_tag read the
    file's calendar too (an older file whose workout tag says other)."""
    c = add("Coach Y")
    sched(c, "2026-11-25")
    sched(c, "2026-12-02")
    next(v for v in FakeGarmin.C.values() if v["date"] == "2026-11-25")["trainingPlanId"] = 3
    p = GT.backup(FakeGarmin(), tmp_path, ids=[c], sleep=NOSLEEP, start=dt.date(2026, 1, 1), end=dt.date(2027, 1, 1))
    d = GT.load(p)
    assert [w["tag"] for w in d["workouts"]] == ["garmin_managed"]
    assert {x["tag"] for x in d["calendar"]} == {"garmin_managed"}                   # both items inherit it
    assert d["counts"]["by_tag"]["garmin_managed"] == 1
    # an older file: the workout said "other", only its calendar item carried the marker
    d["workouts"][0]["tag"] = "other"
    for x in d["calendar"]:
        x["tag"] = "other"
    assert GT.calendar_managed(d) == {c}
    assert GT.backup_tag(d["workouts"][0], GT.DEFAULT_PREFIX, GT.calendar_managed(d)) == "garmin_managed"
    FakeGarmin().delete_workout(c)
    rp = GT.restore_preview(FakeGarmin(), d, [c], "all", today=TODAY, sleep=NOSLEEP)
    assert rp["uploads"] == [] and [(r["op"], r["reason"]) for r in rp["rows"]] == [("keep", "garmin_managed")]


def test_fix3_backup_files_are_named_by_kind_and_ordered_by_time(tmp_path):
    """Finding 3: -delete / -selected / -alex mark partial backups; a same-second number sorts as a number."""
    import re
    a = add("ALEX · A")
    full = GT.backup(FakeGarmin(), tmp_path, sleep=NOSLEEP)
    sel = GT.backup(FakeGarmin(), tmp_path, ids=[a], reason="manual", sleep=NOSLEEP)
    alex = GT.backup(FakeGarmin(), tmp_path, tag="alex", reason="manual", sleep=NOSLEEP)
    dele = GT.backup(FakeGarmin(), tmp_path, ids=[a], reason="before delete", sleep=NOSLEEP)
    assert re.fullmatch(r"garmin-backup-\d{8}-\d{6}(-\d+)?\.json", full.name)
    assert sel.name.endswith("-selected.json") and alex.name.endswith("-alex.json")
    assert dele.name.endswith("-delete.json")
    assert [GT.backup_name_info(p.name)[1] for p in (full, sel, alex, dele)] == ["full", "selected", "alex", "delete"]
    again = GT.backup(FakeGarmin(), tmp_path, ids=[a], reason="before delete", sleep=NOSLEEP)
    assert again != dele and again.name.endswith("-delete.json")
    k0 = GT.backup_name_info("garmin-backup-20261119-101500.json")[0]
    k2 = GT.backup_name_info("garmin-backup-20261119-101500-2.json")[0]
    k10 = GT.backup_name_info("garmin-backup-20261119-101500-10-delete.json")[0]
    assert k0 < k2 < k10
    assert GT.backup_name_info("garmin-backup-readme.json") is None


def _mk_backup(folder, name, scope="all", reason=None):
    meta = {"scope": scope}
    if reason:
        meta["reason"] = reason
    (folder / name).write_text(json.dumps({"kind": GT.KIND, "meta": meta}), encoding="utf-8")
    return folder / name


def test_fix3a_only_a_full_backup_counts_as_the_days_backup(tmp_path):
    out = tmp_path / GS.BACKUP_DIR
    out.mkdir()
    day = dt.date(2026, 11, 19)
    _mk_backup(out, "garmin-backup-20261119-080000-delete.json", "ids", "before delete")
    _mk_backup(out, "garmin-backup-20261119-080100-selected.json", "ids", "manual")
    _mk_backup(out, "garmin-backup-20261119-080200-alex.json", "alex", "manual")
    _mk_backup(out, "garmin-backup-20261119-080300.json", "ids", "before delete")      # before D-W226: by its meta
    assert GS.todays_backup(tmp_path, day) is None
    _mk_backup(out, "garmin-backup-20261119-090000.json")
    _mk_backup(out, "garmin-backup-20261119-090000-2.json")
    _mk_backup(out, "garmin-backup-20261119-090000-10.json")
    assert GS.todays_backup(tmp_path, day).name == "garmin-backup-20261119-090000-10.json"
    (out / "garmin-backup-20261119-095959.json").write_text("{}", encoding="utf-8")   # no meta: a full one (WP12)
    assert GS.todays_backup(tmp_path, day).name == "garmin-backup-20261119-095959.json"


def test_fix3bc_trimming_keeps_every_before_delete_backup_and_orders_by_time(tmp_path):
    out = tmp_path
    deletes = [_mk_backup(out, f"garmin-backup-20260101-0000{k:02d}-delete.json", "ids", "before delete")
               for k in range(40)]
    legacy_delete = _mk_backup(out, "garmin-backup-20250101-000000.json", "ids", "before delete")
    fulls = [_mk_backup(out, "garmin-backup-20260301-120000" + ("" if k == 0 else f"-{k}") + ".json")
             for k in range(35)]
    partial = [_mk_backup(out, f"garmin-backup-20260201-0000{k:02d}-selected.json", "ids", "manual")
               for k in range(32)]
    GS._trim_backups(out, fulls[-1], None)
    left = {p.name for p in out.glob("garmin-backup-*.json")}
    assert all(p.name in left for p in deletes) and legacy_delete.name in left          # never trimmed
    # the 30 newest full ones by time: -5 ... -34 (by the name's text "-10" < "-2" kept the wrong ones)
    assert {p.name for p in fulls if p.name in left} == {p.name for p in fulls[5:]}
    assert {p.name for p in partial if p.name in left} == {p.name for p in partial[2:]}  # their own 30


def test_fix5_a_previewed_id_gone_before_the_run_backs_up_and_deletes_nothing(tmp_path):
    a, b = add("A"), add("B")
    plan = GT.delete_preview(FakeGarmin(), [a, b], today=TODAY, sleep=NOSLEEP)
    FakeGarmin().delete_workout(b)                                                     # someone deleted it on Garmin
    with pytest.raises(GT.GoneError) as e:
        GT.delete_run(FakeGarmin(), plan, tmp_path, sleep=NOSLEEP, today=TODAY)
    assert e.value.ids == [b] and a in FakeGarmin.W and not list(tmp_path.glob("*.json"))


def test_fix5_cli_gone_between_preview_and_run_exits_1(tmp_path, capsys, monkeypatch):
    a, b = add("A"), add("B")
    real = GT.delete_preview

    def preview_then_gone(*args, **kw):
        out = real(*args, **kw)
        FakeGarmin().delete_workout(b)
        return out
    monkeypatch.setattr(GT, "delete_preview", preview_then_gone)
    assert GT.main(["delete", "--ids", f"{a},{b}", "--execute", "--out", str(tmp_path)], client=FakeGarmin()) == 1
    err = capsys.readouterr().err
    assert "not on Garmin any more" in err and "look" in err and a in FakeGarmin.W
    assert not list(tmp_path.glob("*.json"))


def test_fix6_inside_folder_sees_through_prefixes_case_and_unc(tmp_path):
    import os
    app = str(GT.APP_FOLDER)
    assert GT.inside_folder(app + os.sep + "sub") and GT.inside_folder(GT.APP_FOLDER / "web" / ".." / "x")
    assert not GT.inside_folder(tmp_path / "elsewhere") and not GT.inside_folder(GT.APP_FOLDER.parent)
    if os.name != "nt":
        return
    assert GT.inside_folder(app.upper() + BS + "sub")
    for prefixed in (BS * 2 + "?" + BS + app + BS + "sub", BS * 2 + "." + BS + app + BS + "sub"):
        assert GT.inside_folder(prefixed), prefixed
        with pytest.raises(GT.ToolError):
            GT._out_dir(prefixed)
    assert str(GT.plain_path(BS * 2 + "?" + BS + str(tmp_path))) == os.path.realpath(str(tmp_path))
    unc = BS * 2 + "localhost" + BS + app[0] + "$" + app[2:]
    if os.path.isdir(unc):                                     # the admin share is reachable on this PC
        assert GT.inside_folder(unc + BS + "sub")
        assert GT.inside_folder(BS * 2 + "?" + BS + "UNC" + BS + unc[2:] + BS + "sub")
        with pytest.raises(GT.ToolError):
            GT._out_dir(unc + BS + "sub")


def test_fix7_cli_garmin_errors_are_a_short_message_and_exit_1(tmp_path, capsys):
    import sys
    a = add("A")
    FakeGarmin.fail_at("get_workout_by_id", 1, "429")
    assert GT.main(["delete", "--ids", str(a)], client=FakeGarmin()) == 1
    assert "Try again later" in capsys.readouterr().err
    auth = sys.modules["garminconnect"].GarminConnectAuthenticationError

    class Expired(FakeGarmin):
        def get_workouts(self, start, limit):
            raise auth("token expired")
    assert GT.main(["delete", "--ids", str(a)], client=Expired()) == 1
    assert "Log in again" in capsys.readouterr().err
    f = GT.backup(FakeGarmin(), tmp_path / "b", sleep=NOSLEEP)
    FakeGarmin.fail_at("get_workouts", 1, "error")
    assert GT.main(["restore", str(f), "--ids", str(a)], client=FakeGarmin()) == 1
    assert "Garmin answered with an error" in capsys.readouterr().err
    FakeGarmin.fail_at("get_workouts", 2, "429")                          # the backup before the delete
    assert GT.main(["delete", "--ids", str(a), "--execute", "--out", str(tmp_path)], client=FakeGarmin()) == 1
    assert "Try again later" in capsys.readouterr().err and a in FakeGarmin.W


def test_fix_nit_the_cli_phrase_must_match_exactly(tmp_path):
    ids = [add(f"w{i}") for i in range(11)]
    args = ["delete", "--ids", ",".join(map(str, ids)), "--execute", "--out", str(tmp_path)]
    for phrase in (" DELETE 11", "DELETE 11 ", "DELETE  11"):
        assert GT.main(args + ["--confirm", phrase], client=FakeGarmin()) == 2, phrase
    assert len(FakeGarmin.W) == 11
    assert GT.main(args + ["--confirm", "DELETE 11"], client=FakeGarmin()) == 0 and FakeGarmin.W == {}


def test_fix11_a_restore_upload_over_an_existing_name_warns(tmp_path):
    b = add("Hills", ("warmup", "interval", "cooldown"))
    data = _backup(tmp_path)
    FakeGarmin().update_workout(b, {**FakeGarmin.W[b], "workoutSegments": [{"workoutSteps": steps("interval")}]})
    rp = GT.restore_preview(FakeGarmin(), data, [b], "none", today=TODAY, sleep=NOSLEEP)
    (row,) = rp["rows"]
    assert row["op"] == "create" and row["warning"] == "same_name"
    assert row["message"] == ("Garmin already has a workout named Hills with other steps (the workout: 3 steps in the "
                              "backup, 1 on Garmin); the next push would pick one of them by name")
    assert "warning:" in rp["lines"][1]
    FakeGarmin().delete_workout(b)
    rp = GT.restore_preview(FakeGarmin(), data, [b], "none", today=TODAY, sleep=NOSLEEP)
    assert "warning" not in rp["rows"][0]


def test_fix14_norm_steps_uses_the_workouts_sport_module(monkeypatch):
    import alex.sports as S
    S._load()

    class Bike:
        key = "bike"

        def garmin_sport_type(self):
            return {"sportTypeKey": "cycling"}

        def normalise_garmin_steps(self, payload):
            return []
    monkeypatch.setitem(S._MODULES, "bike", Bike())
    ride = {"workoutName": "Ride", "sportType": {"sportTypeKey": "cycling"},
            "workoutSegments": [{"workoutSteps": steps("warmup", "interval")}]}
    assert GT.norm_steps(ride) == []                                        # the bike module, not run's
    assert len(GT.norm_steps(dict(ride, sportType={"sportTypeKey": "running"}))) == 2
    assert len(GT.norm_steps(dict(ride, sportType={"sportTypeKey": "rowing"}))) == 2    # unknown: run's


def test_steps_diff_names_the_first_difference():
    a = [{"kind": "step", "step_type": "warmup", "end": "time", "end_value": 600},
         {"kind": "repeat", "count": 4, "steps": [{"kind": "step", "step_type": "interval", "end": "distance",
                                                    "end_value": 400, "target": {"type": "pace", "low": 240, "high": 250}}]}]
    b = [dict(a[0]), {**a[1], "steps": [{**a[1]["steps"][0], "target": {"type": "pace", "low": 241, "high": 250}}]}]
    assert GT.steps_diff(a, a) is None
    assert GT.steps_diff(a, None) == "Garmin's steps couldn't be read"
    assert GT.steps_diff(a, b) == ("step 2, step 1, target: {'type': 'pace', 'low': 240, 'high': 250} in the backup, "
                                   "{'type': 'pace', 'low': 241, 'high': 250} on Garmin")
    assert GT.steps_diff(a, [{**a[0], "note": "easy"}, a[1]]) == "step 1, note: None in the backup, 'easy' on Garmin"
