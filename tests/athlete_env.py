"""QoL-23 test helpers: athletes over throw-away data folders built from the tracked JSON fixture,
an app state with its own config folder, and the fake Garmin (tests/fakes.py). Never a real login, never the user's
config, home folder or password store (the autouse fixture of tests/conftest.py)."""
import datetime as dt
import json
import random
import shutil
import warnings
from pathlib import Path

TESTS = Path(__file__).resolve().parent
JSON_FIXTURE = TESTS / "fixtures" / "workspace_wpd.json"
BASE_URL = "http://127.0.0.1:8000"


def make_folder(root, name, *, workspace=True, workspace_name=None):
    """A data folder holding a copy of the JSON fixture (a clean plan: LTHR set) as its workspace.json."""
    folder = Path(root) / name
    folder.mkdir(parents=True)
    if workspace:
        data = json.loads(JSON_FIXTURE.read_text(encoding="utf-8"))
        data["profile"]["hr"]["lthr"] = 170
        if workspace_name:
            data["settings"]["workspace_name"] = workspace_name
        (folder / "workspace.json").write_text(json.dumps(data, ensure_ascii=False, indent=1), encoding="utf-8")
    return folder


def tree(folder):
    """Every file under a folder with its bytes (a data folder must never change through athlete management)."""
    return {str(p.relative_to(folder)): p.read_bytes() for p in Path(folder).rglob("*") if p.is_file()}


class AthleteEnv:
    """Two athletes (A open, B not) on one PC, an app state over A, and a test client."""

    def __init__(self, tmp_path, clock, host="PC-A", session="s-A", cfg=None, open_first=True):
        from fastapi.testclient import TestClient
        from alex import athletes
        from alex.api import create_app
        from alex.appstate import AppState
        self.tmp = Path(tmp_path)
        self.cfg = Path(cfg) if cfg else self.tmp / "cfg"
        self.folder_a = self.tmp / "Alex data" if (self.tmp / "Alex data").exists() else make_folder(self.tmp, "Alex data")
        self.folder_b = self.tmp / "Jamie data" if (self.tmp / "Jamie data").exists() else make_folder(
            self.tmp, "Jamie data", workspace_name="Jamie's season")
        lst = athletes.load(self.cfg)
        self.a = athletes.find("Alex", lst=lst) or athletes.add("Alex", self.folder_a, cfg_dir=self.cfg,
                                                                rng=random.Random(1))
        self.b = athletes.find("Jamie", lst=lst) or athletes.add("Jamie", self.folder_b, color="green", cfg_dir=self.cfg,
                                                                 rng=random.Random(2))
        self.state = AppState(cfg_dir=self.cfg, clock=clock, rng=random.Random(11), host=host, session=session)
        if open_first:
            self.state.open_athlete(self.a)
        with warnings.catch_warnings():
            warnings.simplefilter("ignore")
            self.client = TestClient(create_app(self.state), base_url=BASE_URL)

    def get(self, path, **kw):
        return self.client.get(path, **kw)

    def post(self, path, json=None, **kw):
        return self.client.post(path, json=json, **kw)

    def put(self, path, json=None, **kw):
        return self.client.put(path, json=json, **kw)

    def delete(self, path, **kw):
        return self.client.delete(path, **kw)

    def etag(self):
        return self.client.get("/api/workspace").json()["etag"]

    def switch(self, athlete):
        return self.post(f"/api/athletes/{athlete.id}/open", {}, headers={"If-Match": self.etag()})

    def tokens(self, athlete):
        from alex import athletes
        return athletes.tokens_for(athlete, self.cfg)

    def close(self):
        self.state.close()


def today():
    return dt.date(2026, 10, 22)


def copy_folder(src, dst):
    shutil.copytree(src, dst)
    return Path(dst)
