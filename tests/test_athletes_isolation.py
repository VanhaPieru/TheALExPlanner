"""QoL-23, tests/README.md#rules safety net: every test runs as a throw-away user (tests/conftest.py ``isolated_user``)
and never reaches the real password store; the old home token folder of the workbook tool appears nowhere in the app."""
import os
from pathlib import Path

import pytest

from conftest import ROOT

keyring = pytest.importorskip("keyring")


def _inside(p, root):
    p, root = os.path.normcase(str(Path(p).resolve())), os.path.normcase(str(Path(root).resolve()))
    return p == root or p.startswith(root + os.sep)


def test_every_user_folder_is_a_temp_one(isolated_user):
    from alex import athletes, store
    root = isolated_user
    for name in ("ALEX_PLANNER_CONFIG_DIR", "HOME", "USERPROFILE", "APPDATA", "XDG_CONFIG_HOME"):
        assert _inside(os.environ[name], root), name
    assert _inside(store.config_dir(), root)
    assert _inside(athletes.cfg_path(), root)
    assert _inside(Path.home(), root) and _inside(os.path.expanduser("~"), root)
    for name in ("ALEX_GARMIN_TOKENSTORE", "GARMINTOKENS", "OneDrive", "OneDriveCommercial", "OneDriveConsumer"):
        assert name not in os.environ, name


def test_the_password_store_is_the_in_memory_one(request):
    kr = keyring.get_keyring()
    assert type(kr).__name__ == "MemoryKeyring" and kr is request.node.alex_keyring
    assert not type(kr).__module__.startswith("keyring.backends.Windows")
    kr.set_password("ALEX Planner", "a-00000000", "probe")
    assert kr.store == {("ALEX Planner", "a-00000000"): "probe"}       # in this process's memory, nowhere else
    assert os.environ["PYTHON_KEYRING_BACKEND"] == "keyring.backends.null.Keyring"   # before the fixture, too


def test_a_new_test_starts_with_an_empty_password_store():
    assert keyring.get_keyring().store == {}


def test_the_old_home_token_folder_appears_nowhere_in_the_app():
    files = [ROOT / "plan.py", ROOT / "app.py"]
    for folder in ("alex", "web"):
        files += [p for p in (ROOT / folder).rglob("*") if p.is_file() and p.suffix in (".py", ".js", ".html", ".json")
                  and "vendor" not in p.parts]
    hits = [str(p.relative_to(ROOT)) for p in files if ".garminconnect" in p.read_text(encoding="utf-8", errors="replace")]
    assert hits == []
