"""QoL-15 quick add in miles (docs/language-and-units.md#units, D-W257): a bare total is in the display unit, an explicit
k / km / mi always wins, rep lengths keep their own unit, the fill stays km.

Self-contained: the quick-add test workspace (``tests/test_qol11_quick_add.py``'s ``alexish()``, built from the tracked
``tests/fixtures/workspace_wpd.json``) switched to imperial in memory. Nothing is written.
"""
import sys
from pathlib import Path

import pytest

TESTS = Path(__file__).resolve().parent
ROOT = TESTS.parent
for p in (str(ROOT), str(TESTS)):
    if p not in sys.path:
        sys.path.insert(0, p)

from alex import model as M  # noqa: E402
from alex import quick_add as Q  # noqa: E402
from test_qol11_quick_add import alexish, errors, ok, part  # noqa: E402


def _ws(units):
    d = alexish()
    d["settings"]["units"] = units
    for w in d["workouts"]:
        w["name_pattern"] = w["name_pattern"].replace(" · {km} km", " · {dist}")
    return M.load_workspace(d)


@pytest.fixture(scope="module")
def mi():
    return _ws("imperial")


@pytest.fixture(scope="module")
def km():
    return _ws("metric")


def parse(ws, text, **kw):
    kw.setdefault("km", 10)
    return Q.parse(ws, text, **kw)


def test_a_bare_total_is_miles(mi):
    res = parse(mi, "GA 6")
    f = ok(res)
    assert f["km"] == 9.656 and res["km"] == 9.656
    assert part(res, "km")["text"] == "9.656"                 # the pill: km, the screen shows it in miles
    assert res["name"].endswith("GA · 6 mi")


def test_an_explicit_unit_always_wins(mi, km):
    assert ok(parse(mi, "GA 10k"))["km"] == 10 and ok(parse(mi, "GA 10km"))["km"] == 10
    assert ok(parse(mi, "GA 6mi"))["km"] == 9.656 and ok(parse(km, "GA 6mi"))["km"] == 9.656
    assert ok(parse(mi, "GA 6 miles"))["km"] == 9.656 and ok(parse(mi, "GA 1 mile"))["km"] == 1.609
    assert ok(parse(km, "GA 10"))["km"] == 10                   # metric: a bare total is km, as before


def test_reps_keep_their_set_unit_and_the_total_is_miles(mi):
    res = parse(mi, "VO2 5x1000 8")
    f = ok(res)
    assert f["km"] == 12.875
    assert "5×1000 m" in res["name"] and res["name"].endswith("· 8 mi")


def test_two_distances_main_set_in_miles_and_total(mi):
    """"MP 10mi 16": the main set is 10 mi (its unit typed), the total 16 mi."""
    res = parse(mi, "MP 10mi 16")
    f = ok(res)
    assert f["km"] == 25.75                                     # 16 mi, km to 3 decimals
    assert f["overrides"]["b2"]["params"]["length"] == 10 and f["overrides"]["b2"]["params"]["unit"] == "mi"
    assert "10 mi @" in res["name"]


def test_the_bounds_message_says_miles(mi, km):
    assert errors(parse(mi, "GA 200")) == ["The total 200 mi is out of range (0.3 to 186 mi)."]
    assert errors(parse(km, "GA 400")) == ["The total 400 km is out of range (0.5 to 300 km)."]
    assert ok(parse(mi, "GA 186"))


def test_suggestions_insert_miles(mi):
    d = alexish()
    d["settings"]["units"] = "imperial"
    d["calendar"].append({"id": "c_mi1", "date": "2026-12-08", "sport": "run", "workout": "wo_ga", "km": 9.656})
    d["calendar"].append({"id": "c_mi2", "date": "2026-12-09", "sport": "run", "workout": "wo_ga", "km": 9.656})
    ws = M.load_workspace(d)
    res = Q.parse(ws, "GA ", cursor=3)
    kms = [s for s in res["suggestions"] if s["kind"] == "km"]
    by_label = {s["label"]: s for s in kms}
    assert by_label["9.656"]["insert"] == "6"                  # used twice in miles: typed back as 6 (mi)
    assert by_label["10"]["insert"] == "10k"                    # 10 km isn't a round mile: inserted with its unit
    assert ok(Q.parse(ws, "GA " + by_label["10"]["insert"], km=None))["km"] == 10
    assert ok(Q.parse(ws, "GA " + by_label["9.656"]["insert"], km=None))["km"] == 9.656
