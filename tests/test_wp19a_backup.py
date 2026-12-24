"""WP19a: read-only Garmin account backup, against the fake Garmin only (never the real one)."""
import datetime as dt
import json

import pytest

import fakes
from alex import garmin_tools as GT

FakeGarmin = fakes.install()


@pytest.fixture(autouse=True)
def clean():
    FakeGarmin.reset()
    yield
    FakeGarmin.reset()


def add(name, extra=None):
    p = {"workoutName": name, "workoutSegments": [{"workoutSteps": [{"stepType": "warmup"}]}]}
    p.update(extra or {})
    return FakeGarmin().upload_workout(p)["workoutId"]


def sched(wid, date):
    FakeGarmin().schedule_workout(wid, date)


class Spy(FakeGarmin):
    """Fake that records write calls and can fail on request."""
    calls = []
    bad = set()
    fail_calendar = False

    def __getattribute__(self, n):
        if n.startswith(("upload", "update", "delete", "schedule", "unschedule")):
            Spy.calls.append(n)
        return super().__getattribute__(n)

    def get_workout_by_id(self, i):
        if i in Spy.bad:
            raise RuntimeError("boom")
        return super().get_workout_by_id(i)

    def get_scheduled_workouts(self, y, m):
        if Spy.fail_calendar:
            raise RuntimeError("calendar down")
        return super().get_scheduled_workouts(y, m)


@pytest.fixture
def spy():
    # seed through the plain fake first, so only the backup's own calls are recorded
    Spy.calls, Spy.bad, Spy.fail_calendar = [], set(), False
    return Spy()


def run(client, tmp_path, **kw):
    sleeps = []
    kw.setdefault("sleep", lambda: sleeps.append(1))
    p = GT.backup(client, tmp_path, **kw)
    return p, json.loads(p.read_text(encoding="utf-8")), sleeps


def test_tagging_and_schema(tmp_path, spy):
    a = add("ALEX · Tempo")
    o = add("My own run")
    g = add("Coach day", {"trainingPlanId": 7})
    sched(a, "2026-11-10")
    sched(g, "2026-11-11")
    sched(o, "2026-11-12")
    p, d, _ = run(spy, tmp_path, start=dt.date(2026, 11, 1), end=dt.date(2026, 11, 30))
    assert d["schema"] == GT.SCHEMA and d["kind"] == GT.KIND
    assert d["meta"]["prefix"] == "ALEX · "
    tags = {w["name"]: w["tag"] for w in d["workouts"]}
    assert tags == {"ALEX · Tempo": "alex", "My own run": "other", "Coach day": "garmin_managed"}
    assert all(w["detail"]["workoutSegments"] for w in d["workouts"])
    assert {c["workoutId"]: c["tag"] for c in d["calendar"]} == {a: "alex", g: "garmin_managed", o: "other"}
    assert d["counts"]["by_tag"] == {"alex": 1, "other": 1, "garmin_managed": 1}
    assert spy.calls == []  # read-only
    assert p.parent == tmp_path and not list(tmp_path.glob("*.tmp"))
    assert not p.read_bytes().startswith(b"\xef\xbb\xbf")


def test_custom_prefix(tmp_path, spy):
    add("XX Run")
    add("ALEX · Run")
    _, d, _ = run(spy, tmp_path, prefix="XX ")
    assert {w["name"]: w["tag"] for w in d["workouts"]} == {"XX Run": "alex", "ALEX · Run": "other"}


def test_paging(tmp_path, spy):
    for i in range(230):
        add(f"w{i}")
    _, d, sleeps = run(spy, tmp_path)
    assert d["counts"]["workouts"] == 230 and len({w["id"] for w in d["workouts"]}) == 230
    assert len(sleeps) >= 230


def test_date_range(tmp_path, spy):
    w = add("r")
    for day in ("2026-01-15", "2026-02-01", "2026-02-28", "2026-03-01"):
        sched(w, day)
    _, d, _ = run(spy, tmp_path, start=dt.date(2026, 2, 1), end=dt.date(2026, 2, 28))
    assert sorted(c["date"] for c in d["calendar"]) == ["2026-02-01", "2026-02-28"]
    assert d["calendar_range"] == {"from": "2026-02-01", "to": "2026-02-28"}


def test_default_range_is_one_year_each_way(tmp_path, spy):
    add("r")
    _, d, _ = run(spy, tmp_path)
    t = dt.date.today()
    assert d["calendar_range"]["from"] == (t - dt.timedelta(days=365)).isoformat()
    assert d["calendar_range"]["to"] == (t + dt.timedelta(days=365)).isoformat()


def test_unreadable_listed_not_fatal(tmp_path, spy):
    add("fine")
    b = add("broken")
    Spy.bad = {b}
    _, d, _ = run(spy, tmp_path)
    assert d["counts"]["unreadable"] == 1 and d["unreadable"][0]["id"] == b
    assert d["unreadable"][0]["error"] == "boom"
    assert len(d["workouts"]) == 2


def test_atomic_no_partial_file(tmp_path, spy):
    add("x")
    Spy.fail_calendar = True
    out = tmp_path / "sub"
    with pytest.raises(GT.BackupError, match="nothing was saved"):
        GT.backup(spy, out, sleep=lambda: None)
    assert not out.exists() or not list(out.iterdir())


def test_write_failure_leaves_nothing(tmp_path, spy, monkeypatch):
    add("x")

    def boom(*a):
        raise OSError("disk full")
    monkeypatch.setattr(GT.os, "replace", boom)
    with pytest.raises(GT.BackupError, match="disk full"):
        GT.backup(spy, tmp_path, sleep=lambda: None)
    assert list(tmp_path.iterdir()) == []


def test_bad_range(tmp_path, spy):
    with pytest.raises(GT.BackupError):
        GT.backup(spy, tmp_path, start=dt.date(2026, 5, 1), end=dt.date(2026, 4, 1), sleep=lambda: None)


def test_default_throttle_sleeps(tmp_path, spy, monkeypatch):
    add("x")
    calls = []
    monkeypatch.setattr(GT.time, "sleep", lambda s: calls.append(s))
    GT.backup(spy, tmp_path)
    assert calls and all(s == GT.PAUSE for s in calls)


def test_cli_backup_and_list(tmp_path, spy, capsys, monkeypatch):
    add("ALEX · A")
    monkeypatch.setattr(GT.time, "sleep", lambda s: None)
    rc = GT.main(["backup", "--out", str(tmp_path), "--start", "2026-01-01", "--end", "2026-12-31"], client=spy)
    assert rc == 0
    f = list(tmp_path.glob("garmin-backup-*.json"))
    assert len(f) == 1
    assert GT.main(["list", str(f[0])]) == 0
    out = capsys.readouterr().out
    assert "1 workouts" in out and "alex 1" in out and "Nothing was changed" in out


def test_cli_list_rejects_other_files(tmp_path, capsys):
    f = tmp_path / "x.json"
    f.write_text("{}", encoding="utf-8")
    assert GT.main(["list", str(f)]) == 1


def test_cli_missing_tokens_exits(tmp_path):
    from alex import garmin_login as GL
    with pytest.raises(GT.CliStop) as e:                  # QoL-23: the athlete's login, or a plain --tokenstore
        GT.login_cli(GL.Tokens(tmp_path / "nope", None, "", encrypted=False))
    assert "Not logged in to Garmin" in str(e.value)
