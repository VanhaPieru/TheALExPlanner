"""A self-contained workspace for the Tier B tests of find & replace (QoL-10) and copy a past block (QoL-12): the JSON
fixture workspace (tests/fixtures/workspace_wpd.json) plus an MLR workout and a calendar built here. The app's
clock in these tests is Nov 4, 2026.

* A past block "Marathon block", Aug 3 to Oct 11, 2026 (10 weeks): Tue VO2 5 x 1000, Thu GA, Sun long run, a 10K
  tune-up on Sat Sep 12 and the race on Sun Oct 11. The freeze pass at open freezes all of it.
* Upcoming: today's VO2 (Nov 4), VO2 on Tuesdays (one at 6 x 800, one without strides), MLR on Wednesdays (halfway
  default / off / on), plus what the fixture already has (an applied plan `pi_01` with VO2 days and the race).
"""
import copy
import datetime as dt
import json
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
FIXTURE = ROOT / "tests" / "fixtures" / "workspace_wpd.json"
NOW = dt.datetime(2026, 11, 4, 9, 30, 0)
TODAY = NOW.date()


def entry(eid, date, workout, km, **kw):
    e = {"id": eid, "date": date, "sport": "run", "workout": workout, "km": km, "overrides": {}, "removed": [],
         "added": [], "local_blocks": None, "strength": None, "note": None, "halfway": None, "week": None,
         "phase": None, "from_plan": None, "garmin": None, "frozen": False, "custom_steps": None, "actual": None}
    e.update(kw)
    return e


RACE_OVERRIDE = {"b2": {"set": "set_race", "params": {"length": 10, "unit": "km"}}}


def build():
    d = json.loads(FIXTURE.read_text(encoding="utf-8"))
    mlr = copy.deepcopy(next(w for w in d["workouts"] if w["id"] == "wo_ga"))
    mlr.update(id="wo_mlr", name="MLR", halfway=True, name_pattern="MLR{extras} · {km} km")
    d["workouts"].append(mlr)
    cal = d["calendar"]
    monday = dt.date(2026, 8, 3)
    n = 0
    for w in range(10):                                                    # the past block
        base = monday + dt.timedelta(days=7 * w)
        days = [(1, "wo_vo2", 12, {}), (3, "wo_ga", 10, {}), (6, "wo_long_prog", 20, {})]
        if w == 5:
            days.append((5, "wo_race", 10, {"overrides": RACE_OVERRIDE}))   # a 10K tune-up
        if w == 9:
            days[2] = (6, "wo_race", 42.2, {"overrides": {"b2": {"set": "set_race", "params": {"length": 42.2, "unit": "km"}}}})
        for off, wo, km, extra in days:
            n += 1
            cal.append(entry(f"c_p{n:05d}", (base + dt.timedelta(days=off)).isoformat(), wo, km, phase="Marathon block", **extra))
    cal += [
        entry("c_tod001", "2026-11-04", "wo_vo2", 12),
        entry("c_vo2001", "2026-11-10", "wo_vo2", 12),
        entry("c_vo2002", "2026-11-17", "wo_vo2", 12, overrides={"b3": {"params": {"reps": 6, "length": 800}}}),
        entry("c_vo2003", "2026-11-24", "wo_vo2", 12),
        entry("c_vo2004", "2026-12-01", "wo_vo2", 12, removed=["b2"]),
        entry("c_vo2005", "2026-12-08", "wo_vo2", 12),
        entry("c_mlr001", "2026-11-11", "wo_mlr", 16),
        entry("c_mlr002", "2026-11-18", "wo_mlr", 16, halfway=False),
        entry("c_mlr003", "2026-12-02", "wo_mlr", 16, halfway=True),
    ]
    return d
