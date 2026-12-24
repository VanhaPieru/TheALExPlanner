"""QoL-23 command lines (docs/user-guide.md#command-line, D-W245): ``--athlete`` pairs the Garmin login and the data
folder; ``--tokenstore`` needs ``--out`` and isn't taken with ``--athlete``; ``plan.py --folder`` on a folder no athlete
has runs check but no Garmin command; ``app.py --athlete``. The fake Garmin, the in-memory password store, throw-away
config and data folders only (tests/conftest.py)."""
import contextlib
import io
import json
import sys

import pytest

pytest.importorskip("cryptography")
pytest.importorskip("keyring")

import fakes  # noqa: E402

FakeGarmin = fakes.install()

import plan as CLI  # noqa: E402
from athlete_env import make_folder  # noqa: E402

from alex import athletes as A  # noqa: E402
from alex import garmin as G  # noqa: E402
from alex import garmin_login as GL  # noqa: E402
from alex import garmin_sync as GS  # noqa: E402
from alex import garmin_tools as GT  # noqa: E402

PW = "correct horse"


@pytest.fixture
def two(tmp_path, monkeypatch):
    """Alex (current, no Garmin login on this PC) and Jamie (a saved, encrypted login), in the throw-away config."""
    FakeGarmin.reset()
    GS.reset()
    monkeypatch.setattr(GL, "SCRYPT_N", 2 ** 10)
    monkeypatch.setattr(G, "PAUSE", 0)
    monkeypatch.setattr(GT.time, "sleep", lambda s: None)
    a = A.add("Alex", make_folder(tmp_path, "Alex data"))
    b = A.add("Jamie", make_folder(tmp_path, "Jamie data"))
    GL.write_text(A.tokens_for(b), json.dumps({"di_token": "t", "di_refresh_token": "r", "di_client_id": "c"}))
    FakeGarmin().upload_workout({"workoutName": "My own hill session", "description": "",
                                 "workoutSegments": [{"workoutSteps": []}]})
    yield a, b
    GS.reset()
    FakeGarmin.reset()


def run_plan(*args):
    out = io.StringIO()
    code = 0
    with contextlib.redirect_stdout(out):
        try:
            code = CLI.main(list(args))
        except SystemExit as e:
            code = e.code
    return code, out.getvalue()


def run_tools(*args, capsys=None):
    code = GT.main(list(args))
    o = capsys.readouterr()
    return code, o.out + o.err


# ============================================================================= python -m alex.garmin_tools
def test_athlete_pairs_the_login_and_the_backup_folder(two, capsys):
    a, b = two
    code, out = run_tools("backup", "--athlete", "Jamie", capsys=capsys)
    assert code == 0, out
    assert out.splitlines()[0].startswith("Athlete: Jamie · data folder ")
    assert len(list((b.folder / "garmin-backups").glob("garmin-backup-*.json"))) == 1
    assert not (a.folder / "garmin-backups").exists()
    assert FakeGarmin.LOGINS == ["text"]


def test_the_default_athlete_is_the_current_one_and_its_missing_login_stops(two, capsys):
    a, _b = two
    code, out = run_tools("backup", capsys=capsys)                      # Alex: no login on this PC
    assert code == 1 and "Not logged in to Garmin" in out and FakeGarmin.LOGINS == []
    assert not (a.folder / "garmin-backups").exists()


def test_tokenstore_needs_out_and_isnt_taken_with_athlete(two, tmp_path, capsys):
    plain = tmp_path / "plain"
    plain.mkdir()
    (plain / GS.TOKEN_FILE).write_text("{}", encoding="utf-8")
    for args in (["backup", "--tokenstore", str(plain)], ["delete", "--ids", "101", "--tokenstore", str(plain)],
                 ["backup", "--tokenstore", str(plain), "--athlete", "Jamie", "--out", str(tmp_path / "o")]):
        code, out = run_tools(*args, capsys=capsys)
        assert code == 2, (args, out)
    assert FakeGarmin.LOGINS == [] and not (tmp_path / "o").exists()
    code, out = run_tools("backup", "--tokenstore", str(plain), "--out", str(tmp_path / "o"), capsys=capsys)
    assert code == 0 and len(list((tmp_path / "o").glob("*.json"))) == 1 and FakeGarmin.LOGINS == ["path"]


def test_an_unknown_athlete_exits_2(two, capsys):
    code, out = run_tools("backup", "--athlete", "Nobody", capsys=capsys)
    assert code == 2 and "Alex, Jamie" in out


def test_a_password_locked_login_asks_at_the_prompt(two, capsys, monkeypatch):
    _a, b = two
    t = A.tokens_for(b)
    GL.write_text(t, GL.read_text(t), password=PW)
    asked = []
    monkeypatch.setattr("getpass.getpass", lambda prompt="": asked.append(prompt) or (PW if len(asked) > 1 else "no"))
    code, out = run_tools("backup", "--athlete", "Jamie", capsys=capsys)
    assert code == 0, out
    assert asked == ["Jamie's Garmin password: "] * 2 and "doesn't open Jamie's" in out
    assert PW not in out


# ============================================================================= plan.py
def test_plan_py_athlete_uses_that_athletes_folder_and_login(two):
    _a, b = two
    code, out = run_plan("--athlete", "Jamie", "push", "--dry-run")
    assert code == 0, out
    assert out.splitlines()[0].startswith("Athlete: Jamie") and "Dry run: nothing was changed" in out
    assert FakeGarmin.LOGINS == ["text"]


def test_plan_py_folder_alone_picks_its_athlete(two):
    _a, b = two
    code, out = run_plan("push", "--dry-run", "--folder", str(b.folder))
    assert code == 0 and out.startswith("Athlete: Jamie")


def test_plan_py_on_a_folder_no_athlete_has(two, tmp_path):
    loose = make_folder(tmp_path, "loose")
    code, out = run_plan("check", "--folder", str(loose))
    assert code == 0, out
    code, out = run_plan("push", "--dry-run", "--folder", str(loose))
    assert code != 0 and "isn't an athlete on this PC" in str(code) + out and FakeGarmin.LOGINS == []
    code, out = run_plan("garmin-backup", "--folder", str(loose))
    assert code != 0 and "isn't an athlete on this PC" in str(code) + out
    assert not (loose / "garmin-backups").exists()


def test_plan_py_garmin_backup_goes_to_the_athletes_folder(two):
    _a, b = two
    code, out = run_plan("garmin-backup", "--athlete", "Jamie")
    assert code == 0, out
    files = list((b.folder / "garmin-backups").glob("garmin-backup-*.json"))
    assert len(files) == 1 and not (_a.folder / "garmin-backups").exists()
    d = json.loads(files[0].read_text(encoding="utf-8"))
    assert d["schema"] == GT.SCHEMA == 2 and all("tag" in w for w in d["workouts"])
    assert out.splitlines()[0].startswith("Athlete: Jamie") and FakeGarmin.LOGINS == ["text"]


# ============================================================================= app.py
def test_app_py_athlete_unknown_stops_before_serving(two, capsys):
    import socket
    import app as APP
    pytest.importorskip("uvicorn")
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
    assert APP.main(["--athlete", "Nobody", "--no-browser", "--port", str(port)]) == 1
    assert "No athlete 'Nobody'" in capsys.readouterr().err
    assert APP.main(["--athlete", "Jamie", "--data-folder", "x", "--no-browser", "--port", str(port)]) == 2
