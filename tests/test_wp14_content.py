"""WP14 content: the starter share file, the guide's examples and the examples folder (examples/README.md,
docs/exchange/README.md).

The checks that need ``alex.exchange`` call its command line (``python -m alex.exchange check FILE --json``,
exchange/README.md#checking-a-file: exit 0 importable, 1 blocking errors, 2 not a share file), so they don't depend on
its function names. They are skipped until the module exists. The lead wires them to the final output shape if it
differs from the one assumed in ``_blocking`` and ``_unbuilt_days``.
"""
import importlib.util
import json
import re
import subprocess
import sys
from pathlib import Path

import pytest

from alex import SCHEMA_VERSION, model as M
from alex.engine import Engine
from alex.plans import ordered_days
from alex.sports import get_sport
from alex.validate import validate

ROOT = Path(__file__).resolve().parent.parent
STARTER = ROOT / "examples" / "starter.alex.json"
GUIDE = ROOT / "docs" / "exchange" / "README.md"
HAS_EXCHANGE = importlib.util.find_spec("alex.exchange") is not None
needs_exchange = pytest.mark.skipif(not HAS_EXCHANGE, reason="alex.exchange is not written yet")


def _starter() -> dict:
    return json.loads(STARTER.read_text(encoding="utf-8"))


def _guide_blocks() -> list:
    return re.findall(r"```json\n(.*?)```", GUIDE.read_text(encoding="utf-8"), re.S)


def _bundles() -> list:
    return [json.loads(b) for b in _guide_blocks() if '"format": "alex-share"' in b]


def _fragments() -> list:
    out = []
    for b in _guide_blocks():
        if '"format"' in b:
            continue
        d = json.loads(b)
        if isinstance(d, dict) and ("segments" in d or "blocks" in d):
            out.append(d)
    return out


def _run_check(path: Path) -> subprocess.CompletedProcess:
    return subprocess.run([sys.executable, "-m", "alex.exchange", "check", str(path), "--json"], cwd=ROOT,
                          capture_output=True, text=True, encoding="utf-8", timeout=120)


def _blocking(body: dict) -> list:
    return [i for i in body.get("issues", []) if i.get("blocking")]


def _unbuilt_days(body: dict) -> list:
    out = []
    for p in (body.get("preview") or {}).get("plans", []):
        for w in p.get("weeks", []):
            for d in w.get("days", []):
                if d.get("issue") or not d.get("km"):
                    out.append((p.get("id"), w.get("week"), d))
    return out


# ----------------------------------------------------------------------------- the starter file (no alex.exchange needed)
def test_starter_parses_with_the_planned_shape():
    f = _starter()
    assert f["format"] == "alex-share" and f["schema"] == 3 <= SCHEMA_VERSION      # the lowest schema that holds it (D-W281)
    assert f["name"] == "Starter library" and f["sport"] == "run"
    assert {k for k in f} <= {"format", "schema", "name", "description", "sport", "app_version", "exported",
                              "zones", "types", "sets", "workouts", "plans"}
    assert len(f["plans"]) == 1 and f["plans"][0]["name"] == "10K in 8 weeks"
    plan = f["plans"][0]
    assert plan["anchor"] == "race" and plan["weeks"] == 8 and len(plan["week_labels"]) == 8
    assert sum(1 for d in plan["days"] if d.get("race") == "final") == 1
    assert [d["week"] for d in plan["days"] if d.get("race") == "tune_up"] == [5]
    for wk in range(1, 9):
        assert sum(1 for d in plan["days"] if d["week"] == wk) == 4          # four runs a week
    assert all(d["id"].startswith("pd_") for d in plan["days"])
    for w in f["workouts"]:
        assert all(b.get("id") for b in w["blocks"])


def test_starter_is_valid_and_every_day_builds():
    """The same engine and validator the import uses: zero errors, every plan day and workout rendered."""
    f = _starter()
    ws = M.Workspace()
    ws.profile = M.Profile(hr=M.ProfileHr(max=185, rest=50, lthr=168),
                           run=M.ProfileRun(paces=get_sport("run").estimate_profile(
                               [{"distance_km": 10, "time": "50:00"}])))
    for coll in ("zones", "types", "sets", "workouts", "plans"):
        for it in f[coll]:
            getattr(ws, coll).append(M.item_from_dict(coll, it))
    issues = validate(ws)
    assert [i for i in issues if i.severity == "error"] == []
    eng = Engine(ws)
    for plan in ws.plans:
        days = ordered_days(plan.days)
        assert len(days) == 32
        for d in days:
            assert eng.resolve_day(d).name
    for w in ws.workouts:
        km = 14 if w.id in ("wo_race",) else 12
        assert eng.resolve_day(M.CalendarEntry(id="x", date="2027-01-04", sport="run", workout=w.id, km=km)).name


def test_starter_zones_are_relative_to_the_profile():
    """No absolute pace in a share file: zones use from_profile or pct_of, easy zones are HR caps."""
    f = _starter()
    for z in f["zones"]:
        c = (z.get("pace") or {}).get("centre") or {}
        assert "pace" not in c
        assert (not z.get("pace")) or c.get("from_profile") or c.get("pct_of")
    easy = {z["key"]: z for z in f["zones"]}
    assert easy["easy"]["hr"]["low_pct"] is None and easy["recovery"]["hr"]["low_pct"] is None


def test_examples_have_no_pfitz_text():
    files = [p for p in (ROOT / "examples").rglob("*") if p.is_file()]
    assert files
    for p in files:
        assert "pfitz" not in p.read_text(encoding="utf-8").lower(), p.name


def test_examples_and_guide_are_utf8_without_bom():
    for p in (STARTER, GUIDE, ROOT / "examples" / "README.md", ROOT / "LICENSE"):
        assert not p.read_bytes().startswith(b"\xef\xbb\xbf"), p.name
    assert "Copyright (c) 2026 " in (ROOT / "LICENSE").read_text(encoding="utf-8")


# ----------------------------------------------------------------------------- the guide's JSON blocks
def test_guide_blocks_parse_and_cover_the_required_examples():
    for b in _guide_blocks():
        json.loads(b)
    bundles = _bundles()
    assert len(bundles) >= 2                                   # the 14 km VO2 case and the short plan
    names = [b.get("name") for b in bundles]
    assert any("VO2" in n for n in names)
    assert any(len(p["days"]) >= 8 for b in bundles for p in b.get("plans", []))
    assert any(p.get("assumptions") or any(d.get("assumptions") for d in p["days"])
               for b in bundles for p in b.get("plans", []))
    assert len(_fragments()) >= 3                              # fixed set, pattern set, workout


def test_guide_has_the_planned_sections():
    text = GUIDE.read_text(encoding="utf-8")
    for h in ("What a share file is", "Structure by example", "The rules the schema can't hold",
              "Translating plan wording", "Completing incomplete workouts", "When to ask instead of assuming",
              "`assumptions`", "`ai-conversion.md`"):
        assert h in text, h


# ----------------------------------------------------------------------------- through alex.exchange (check)
@needs_exchange
def test_starter_imports_into_an_empty_workspace_with_every_day_built():
    r = _run_check(STARTER)
    assert r.returncode == 0, r.stdout + r.stderr
    body = json.loads(r.stdout)
    assert _blocking(body) == []
    assert _unbuilt_days(body) == []
    plans = (body.get("preview") or {}).get("plans", [])
    assert len(plans) == 1 and len(plans[0]["weeks"]) == 8


@needs_exchange
@pytest.mark.parametrize("n", range(len(_bundles())))
def test_every_share_example_in_the_guide_passes_the_check(n, tmp_path):
    bundle = _bundles()[n]
    f = tmp_path / f"example{n}.alex.json"
    f.write_text(json.dumps(bundle), encoding="utf-8")
    r = _run_check(f)
    assert r.returncode == 0, bundle.get("name", "") + chr(10) + r.stdout + r.stderr
    body = json.loads(r.stdout)
    assert _blocking(body) == []
    assert _unbuilt_days(body) == []


@needs_exchange
def test_guide_fragments_pass_the_check_inside_a_starter_bundle(tmp_path):
    """A set or a workout alone is checked wrapped in a bundle with the starter's zones, types and sets."""
    starter = _starter()
    for i, frag in enumerate(_fragments()):
        key = "sets" if "segments" in frag else "workouts"
        bundle = {"format": "alex-share", "schema": SCHEMA_VERSION, "sport": "run", "zones": starter["zones"],
                  "types": starter["types"], "sets": [s for s in starter["sets"] if s["id"] != frag["id"]],
                  "workouts": [], "plans": []}
        bundle[key] = [x for x in bundle[key] if x["id"] != frag["id"]] + [frag]
        f = tmp_path / f"fragment{i}.alex.json"
        f.write_text(json.dumps(bundle), encoding="utf-8")
        r = _run_check(f)
        assert r.returncode == 0, frag["id"] + "\n" + r.stdout + r.stderr
        assert _blocking(json.loads(r.stdout)) == []
