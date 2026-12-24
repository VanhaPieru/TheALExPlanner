"""WP15: the root ``plan.py`` (the CLI over the app's workspace) against a throw-away data folder built from the
JSON fixture (``fixtures/workspace_wpd.json``). Garmin is the fake in tests/fakes.py: no login, no
network, and never the real token folder (ALEX_GARMIN_TOKENSTORE points at a temp folder).

Covered: check (errors exit 1, a clean plan exits 0, past days left out), export (both files written to the data
folder's exports/, the workspace untouched), push / prune / remove refused without --dry-run (exit 2, nothing sent),
push / remove --dry-run change nothing on Garmin, no saved login says so, a missing data folder says how to start the
app, the remembered folder is the default, garmin-backup writes to --out, needs --out without an athlete and refuses a
folder inside the app folder.
"""
import contextlib
import copy
import datetime as dt
import io
import json
import sys
from pathlib import Path

import pytest

TESTS = Path(__file__).resolve().parent
ROOT = TESTS.parent
for p in (str(ROOT), str(TESTS)):
    if p not in sys.path:
        sys.path.insert(0, p)

import fakes  # noqa: E402

FakeGarmin = fakes.install()

import plan as CLI  # noqa: E402
from alex import garmin as G  # noqa: E402
from alex import garmin_sync as GS  # noqa: E402

JSON_FIXTURE = TESTS / "fixtures" / "workspace_wpd.json"
FIXED_TODAY = dt.date(2026, 11, 20)     # the fixture's sessions after this date are unfrozen; Nov 1 is past
WORKSPACE_TEXT = "Week of Mon 23 Nov 2026"


@pytest.fixture(autouse=True)
def isolated(monkeypatch, tmp_path):
    """Config, tokens and the fake Garmin are all throw-away; the clock is fixed for "today"."""
    cfg = tmp_path / "cfg"
    cfg.mkdir()
    monkeypatch.setenv("ALEX_PLANNER_CONFIG_DIR", str(cfg))
    tokens = tmp_path / "tokens"
    tokens.mkdir()
    (tokens / GS.TOKEN_FILE).write_text("{}", encoding="utf-8")
    monkeypatch.setenv(GS.TOKENSTORE_ENV, str(tokens))
    monkeypatch.setattr(CLI, "today_date", lambda: FIXED_TODAY)
    monkeypatch.setattr(G, "PAUSE", 0)
    FakeGarmin.reset()
    GS.reset()
    yield
    FakeGarmin.reset()
    GS.reset()


def make_folder(tmp_path, lthr=None, name="ALEX Planner data"):
    """A data folder holding a copy of the JSON fixture as its workspace.json. ``lthr`` sets the profile's LTHR (the
    fixture has none, so its zone "End HR" is an error; a value makes the plan clean)."""
    folder = tmp_path / name
    folder.mkdir()
    data = json.loads(JSON_FIXTURE.read_text(encoding="utf-8"))
    if lthr is not None:
        data["profile"]["hr"]["lthr"] = lthr
    (folder / "workspace.json").write_text(json.dumps(data, ensure_ascii=False, indent=1), encoding="utf-8")
    return folder


def run(*args):
    """Run plan.py's main with these arguments; returns (exit code, stdout)."""
    out = io.StringIO()
    code = 0
    with contextlib.redirect_stdout(out):
        try:
            code = CLI.main(list(args))
        except SystemExit as e:
            code = e.code
    return code, out.getvalue()


def snapshot(folder):
    """Every file under the data folder (bytes), exports/ aside: a read-only command must leave these alone."""
    return {str(p.relative_to(folder)): p.read_bytes() for p in folder.rglob("*")
            if p.is_file() and "exports" not in p.relative_to(folder).parts}


def garmin_state():
    return copy.deepcopy(FakeGarmin.W), copy.deepcopy(FakeGarmin.C)


# ----------------------------------------------------------------------------- check
def test_check_lists_the_upcoming_sessions_and_exits_1_on_an_error(tmp_path):
    folder = make_folder(tmp_path)
    before = snapshot(folder)
    code, out = run("check", "--folder", str(folder))
    assert code == 1
    assert "error: zone" in out and "LTHR" in out                 # the validator's own message
    assert WORKSPACE_TEXT in out
    assert "VO2 5×1000 m (65% rec) (no strides) · 11 km" in out
    assert "Sun 2026-12-20" in out
    assert "2026-11-01" not in out                                 # a past (frozen) session is not upcoming
    assert snapshot(folder) == before                              # read only


def test_check_exits_0_on_a_clean_plan(tmp_path):
    folder = make_folder(tmp_path, lthr=170)
    code, out = run("check", "--folder", str(folder))
    assert code == 0, out
    assert "OK: 4 sessions from 2026-11-20" in out


def test_check_counts_only_the_km_of_the_sports_that_count(tmp_path, wpd_env):
    """A 100 km ride isn't 100 km of running, here as in the app's weekly totals."""
    env = wpd_env
    prof = env.get("/api/profile").json()
    env.put("/api/profile", {**prof, "hr": {**prof["hr"], "lthr": 170}})
    env.enable("bike")
    before = run("check", "--folder", str(env.folder))[1].splitlines()[-1]
    kind = next(t["key"] for t in env.ws()["types"] if t["sport"] == "bike")
    r = env.post("/api/workouts", {"id": "", "name": "Long ride", "sport": "bike", "type": kind, "name_pattern": "Long ride",
                                   "blocks": [{"id": "b1", "kind": "step", "type": "Ride", "ends": "Fill", "share": 1}]})
    r = env.post("/api/calendar", {"id": "", "date": "2026-12-05", "sport": "bike", "workout": r.json()["id"], "km": 100,
                                   "overrides": {}, "removed": []})
    assert r.status_code == 201, r.text
    after = run("check", "--folder", str(env.folder))[1].splitlines()[-1]
    assert before.startswith("OK: 4 sessions") and after.startswith("OK: 5 sessions")
    assert before.split(", ")[1] == after.split(", ")[1]


def test_check_uses_the_current_athletes_folder_when_no_folder_is_given(tmp_path):
    from alex import athletes
    folder = make_folder(tmp_path, lthr=170)
    athletes.add("Alex", folder)                                   # QoL-23: the athlete the app opens
    code, out = run("check")
    assert code == 0 and "OK: 4 sessions" in out


def test_the_old_remembered_folder_key_is_not_read(tmp_path):
    folder = make_folder(tmp_path, lthr=170)
    (Path(__import__("os").environ["ALEX_PLANNER_CONFIG_DIR"]) / "config.json").write_text(
        json.dumps({"data_folder": str(folder)}), encoding="utf-8")
    code, out = run("check")
    assert code != 0 and "No ALEX Planner data folder yet" in str(code) + out


def test_a_damaged_config_file_is_said_and_a_folder_can_still_be_given(tmp_path):
    folder = make_folder(tmp_path, lthr=170)
    cfg = Path(__import__("os").environ["ALEX_PLANNER_CONFIG_DIR"]) / "config.json"
    cfg.write_text('{"athletes": [', encoding="utf-8")
    code, _out = run("check")
    assert _msg_has(code, "settings file can't be read")
    code, out = run("check", "--folder", str(folder))
    assert code == 0 and "OK: 4 sessions" in out


def _msg_has(code, text):
    # sys.exit("message") carries the text as the exit code; run() returns it unchanged
    return isinstance(code, str) and text in code


def test_a_missing_data_folder_says_how_to_start_the_app(tmp_path):
    code, _out = run("check", "--folder", str(tmp_path / "nope"))
    assert _msg_has(code, "Start ALEX Planner.bat")


def test_a_folder_without_a_workspace_is_refused_not_created(tmp_path):
    folder = tmp_path / "empty"
    folder.mkdir()
    code, _out = run("check", "--folder", str(folder))
    assert _msg_has(code, "No workspace in")
    assert sorted(p.name for p in folder.iterdir()) == []


# ----------------------------------------------------------------------------- export
def test_export_writes_both_files_to_the_data_folders_exports(tmp_path):
    folder = make_folder(tmp_path)
    before = snapshot(folder)
    code, out = run("export", "--folder", str(folder))
    assert code == 0, out
    data = json.loads((folder / "exports" / "garmin_workouts.json").read_text(encoding="utf-8"))
    assert data["prefix"] == "ALEX · " and data["workouts"] and data["schedule"]
    ics = (folder / "exports" / "plan.ics").read_bytes()
    assert ics.startswith(b"BEGIN:VCALENDAR") and ics.count(b"BEGIN:VEVENT") == len(data["schedule"])
    assert snapshot(folder) == before                              # the workspace itself is untouched


def test_output_that_is_not_utf8_does_not_stop_the_command(tmp_path):
    """Names use ≤ · ×; a redirected cp1252 output must print them as '?' instead of crashing."""
    folder = make_folder(tmp_path, lthr=170)
    raw = io.BytesIO()
    stream = io.TextIOWrapper(raw, encoding="cp1252", write_through=True)
    with contextlib.redirect_stdout(stream):
        code = CLI.main(["check", "--folder", str(folder)])
    stream.flush()
    assert code == 0 and b"OK: 4 sessions" in raw.getvalue()
    assert b"HR ?152" in raw.getvalue() or b"?" in raw.getvalue()


def test_export_to_another_folder(tmp_path):
    folder = make_folder(tmp_path)
    target = tmp_path / "elsewhere"
    code, _out = run("export", "--folder", str(folder), "--out", str(target))
    assert code == 0
    assert (target / "garmin_workouts.json").is_file() and (target / "plan.ics").stat().st_size > 0


# ----------------------------------------------------------------------------- Garmin: refused, or dry run only
@pytest.mark.parametrize("args", [["push"], ["prune"], ["remove"], ["remove", "--future-only"]])
def test_real_push_prune_and_remove_are_refused_without_dry_run(tmp_path, args):
    folder = make_folder(tmp_path)
    before, garmin_before = snapshot(folder), garmin_state()
    code, out = run(*args, "--folder", str(folder))
    assert code == 2
    assert "do it in the app (Sync view)" in out
    assert snapshot(folder) == before and garmin_state() == garmin_before
    assert FakeGarmin.W == {} and FakeGarmin.C == {}


def test_push_dry_run_previews_and_changes_nothing(tmp_path):
    folder = make_folder(tmp_path)
    before = snapshot(folder)
    code, out = run("push", "--dry-run", "--folder", str(folder))
    assert code == 0, out
    assert "Dry run: nothing was changed" in out
    assert out.strip()                                            # the lines of the dry run are printed
    assert FakeGarmin.W == {} and FakeGarmin.C == {}              # nothing uploaded or scheduled
    assert snapshot(folder) == before
    assert not (folder / "garmin-backups").exists()               # a dry run takes no backup


def test_prune_and_remove_dry_runs_change_nothing(tmp_path):
    folder = make_folder(tmp_path)
    for args in (["prune", "--dry-run"], ["remove", "--dry-run"], ["remove", "--future-only", "--dry-run"]):
        code, out = run(*args, "--folder", str(folder))
        assert code == 0, (args, out)
    assert FakeGarmin.W == {} and FakeGarmin.C == {}


def test_a_dry_run_without_a_saved_login_says_so_and_never_logs_in(tmp_path, monkeypatch):
    folder = make_folder(tmp_path)
    (Path(__import__("os").environ[GS.TOKENSTORE_ENV]) / GS.TOKEN_FILE).unlink()
    monkeypatch.setattr(FakeGarmin, "login", lambda *a, **k: (_ for _ in ()).throw(AssertionError("login")))
    code, out = run("push", "--dry-run", "--folder", str(folder))
    assert code == 1 and "Not logged in to Garmin" in out


# ----------------------------------------------------------------------------- garmin-backup and imports
def test_garmin_backup_writes_to_out_and_changes_nothing(tmp_path):
    folder = make_folder(tmp_path)
    FakeGarmin().upload_workout({"workoutName": "My own hill session", "description": "",
                                 "workoutSegments": [{"workoutSteps": []}]})
    garmin_before = garmin_state()
    out_dir = tmp_path / "backups"
    code, out = run("garmin-backup", "--out", str(out_dir), "--folder", str(folder))
    assert code == 0, out
    files = list(out_dir.glob("garmin-backup-*.json"))
    assert len(files) == 1
    assert json.loads(files[0].read_text(encoding="utf-8"))["counts"]["workouts"] == len(FakeGarmin.W)
    assert garmin_state() == garmin_before


def test_garmin_backup_writes_schema_2_like_the_app(tmp_path):
    """D-W154: plan.py garmin-backup is alex.garmin_tools.backup, so its file has the app's shape (schema 2, ``tag`` and
    ``meta``, no schema-1 ``source``), and a program reading either file can't tell them apart."""
    from alex import garmin_tools as GT
    folder = make_folder(tmp_path)
    mine = FakeGarmin().upload_workout({"workoutName": "My own hill session", "description": "",
                                        "workoutSegments": [{"workoutSteps": []}]})
    FakeGarmin().upload_workout({"workoutName": "ALEX · Tempo", "description": "",
                                 "workoutSegments": [{"workoutSteps": []}]})
    out_dir, app_dir = tmp_path / "cli", tmp_path / "app"
    code, out = run("garmin-backup", "--out", str(out_dir), "--folder", str(folder))
    assert code == 0, out
    GT.backup(FakeGarmin(), app_dir, sleep=lambda: None, reason="manual")
    d = json.loads(next(out_dir.glob("garmin-backup-*.json")).read_text(encoding="utf-8"))
    app = json.loads(next(app_dir.glob("garmin-backup-*.json")).read_text(encoding="utf-8"))
    assert d["schema"] == GT.SCHEMA == 2 and d["kind"] == GT.KIND
    assert set(d) == set(app) and set(d["meta"]) == set(app["meta"]) and d["meta"]["read_only"] is True
    assert d["workouts"] and all("tag" in w and "source" not in w for w in d["workouts"])
    assert {frozenset(w) for w in d["workouts"]} == {frozenset(w) for w in app["workouts"]}
    assert {w["name"]: w["tag"] for w in d["workouts"]}["ALEX · Tempo"] == "alex"
    assert GT.summarise(next(out_dir.glob("garmin-backup-*.json")))          # the app's own reader takes it


def test_garmin_backup_without_a_data_folder_needs_out(tmp_path):
    code, out = run("garmin-backup")                      # no athlete in the throw-away config: no default place
    assert "--out" in str(code) and "never go in the app folder" in str(code)
    assert not list(tmp_path.rglob("garmin-backup-*.json"))


def test_garmin_backup_refuses_a_folder_inside_the_app_folder(tmp_path):
    folder = make_folder(tmp_path)
    target = CLI.APP_DIR / "garmin-backups-probe"
    code, out = run("garmin-backup", "--out", str(target), "--folder", str(folder))
    assert "inside the app folder" in str(code) and not target.exists()
