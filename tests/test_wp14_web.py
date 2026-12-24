"""WP14 web UI support on the server: the examples route (the welcome page's "Examples" start) and a file read by a
browser (JSON.parse turns 1.0 into 1) still compares as the recipient's own item. Quick tier, no browser.
Runs on the tracked fixture workspace (tests/fixtures/workspace_wpd.json): ``template_folder`` is overridden below."""
import json
from pathlib import Path

import pytest

from alex.store import Store

ROOT = Path(__file__).resolve().parents[1]
FIXTURE = ROOT / "tests" / "fixtures" / "workspace_wpd.json"


@pytest.fixture(scope="module")
def template_folder(tmp_path_factory):
    folder = tmp_path_factory.mktemp("wp14_web_template")
    Store(folder).create(json.loads(FIXTURE.read_text(encoding="utf-8")))
    return folder


def _as_a_browser_reads_it(o):
    if isinstance(o, float) and o.is_integer():
        return int(o)
    if isinstance(o, dict):
        return {k: _as_a_browser_reads_it(v) for k, v in o.items()}
    if isinstance(o, list):
        return [_as_a_browser_reads_it(v) for v in o]
    return o


def test_the_examples_route_serves_only_share_files(env):
    r = env.get("/examples/starter.alex.json")
    assert r.status_code == 200 and r.headers["content-type"].startswith("application/json")
    assert r.json() == json.loads((ROOT / "examples" / "starter.alex.json").read_text(encoding="utf-8"))
    for bad in ("README.md", "nothing.alex.json", "starter.json", "..%2Fweb%2Findex.html", "%2e%2e%2fLICENSE"):
        assert env.get(f"/examples/{bad}").status_code == 404, bad


def test_a_file_read_in_a_browser_is_still_the_same_item(env):
    plan = env.get("/api/plans").json()[0]["id"]
    sent = env.post("/api/exchange/export", {"plans": [plan], "include_dependencies": True}).json()
    browser_view = _as_a_browser_reads_it(sent)
    res = env.post("/api/exchange/import", {"file": browser_view, "decisions": [], "apply": False}).json()
    assert [r for r in res["rows"] if r["status"] == "clash"] == [] and res["items"] == 0
