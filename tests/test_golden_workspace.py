"""A whole season through the engine gives its reference output byte for byte: the sample season
(fixtures/workspace_sample.json) gives tests/reference/. Its file is what dev/sample_season.py writes, round-trips and
matches the schema; its three blocks are plans that reproduce the calendar, move by whole weeks and keep their final
race on a day shift.

The last test does the same comparison on a private season, where there is one (tests/README.md#private-data)."""
import datetime as dt
import json
import re
import shutil
import sys

import pytest

import golden_lib as G
from conftest import PRIVATE_GOLDEN, PRIVATE_WORKSPACE, SAMPLE_DAYS, SAMPLE_MARATHON_DAYS, SAMPLE_WORKSPACE
from alex import model as M
from alex import plans as P
from alex.engine import Engine
from alex.freeze import snapshot
from alex.store import Store

TODAY = dt.date(2026, 10, 22)
NOW = dt.datetime(2026, 10, 22, 9, 30, 0)
SCHEMA_FILE = G.ROOT / "docs" / "schema" / "workspace.schema.json"


@pytest.fixture(scope="module")
def saved(tmp_path_factory):
    """The sample season opened by the store (what the app runs on)."""
    folder = tmp_path_factory.mktemp("data")
    shutil.copyfile(SAMPLE_WORKSPACE, folder / "workspace.json")
    return folder, Store.open(folder)


# ----------------------------------------------------------------------------- the reference output
@pytest.fixture(scope="module")
def built(saved):
    return G.outputs(saved[1].workspace())


def test_the_reference_files_are_all_checked(built):
    assert sorted(p.name for p in G.REFERENCE.iterdir()) == G.REFERENCE_FILES == sorted(built)


@pytest.mark.parametrize("name", G.REFERENCE_FILES)
def test_the_sample_season_gives_its_reference(built, name):
    assert built[name] == (G.REFERENCE / name).read_bytes(), \
        f"{name} differs from tests/reference/: the code changed what goes to Garmin or to a calendar"


def test_reference_content_sanity():
    workouts = json.loads((G.REFERENCE / "workouts.json").read_text(encoding="utf-8"))
    schedule = json.loads((G.REFERENCE / "schedule.json").read_text(encoding="utf-8"))
    assert workouts and len(schedule) == SAMPLE_DAYS
    assert all(n.startswith("ALEX · ") for n in workouts)
    assert {s["workout"] for s in schedule} == set(workouts)
    ics = (G.REFERENCE / "plan.ics").read_bytes()
    assert ics.count(b"BEGIN:VEVENT") == len(schedule)
    assert b"DTSTAMP:" + G.FIXED_DTSTAMP.encode() in ics


def test_reference_numbers_worked_out_by_hand():
    """The engine wrote the reference, so some of its numbers are checked here against a calculation of our own: max HR
    193 and rest 62 give a reserve of 131; the VO2 pace is 5:08 plus or minus 6 s; the jog lasts 75% of the rep."""
    summaries = json.loads((G.REFERENCE / "summaries.json").read_text(encoding="utf-8"))
    rec, ga, end = (round(62 + 131 * pct) for pct in (0.71, 0.76, 0.80))
    assert (rec, ga, end) == (155, 162, 167)
    assert summaries["ALEX · Recovery · 5 km"] == f"Run 5.0 km HR ≤{rec}"
    assert summaries["ALEX · Endurance · 13 km"] == \
        f"Warm-up 1.0 km HR ≤{ga} → Run 11.0 km HR ≤{end} → Cool-down 1.0 km HR ≤{rec}"
    assert 0.75 * (5 * 60 + 8) == 231                                    # 3:51, to the nearest 5 s: 3:50
    assert "5 × [Interval 1.0 km @ 5:02-5:14/km, Jog 3:50] (none after the last)" in summaries["ALEX · VO2 5×1000 m · 12.5 km"]

    workouts = json.loads((G.REFERENCE / "workouts.json").read_text(encoding="utf-8"))
    steps = workouts["ALEX · VO2 5×1000 m · 12.5 km"]["workoutSegments"][0]["workoutSteps"]
    reps = next(s for s in steps if s.get("numberOfIterations") == 5)["workoutSteps"][0]
    assert reps["endConditionValue"] == 1000
    assert sorted((reps["targetValueOne"], reps["targetValueTwo"])) == pytest.approx([1000 / 314, 1000 / 302], abs=1e-3)      # m/s

    by_date = {s["date"]: s["workout"] for s in json.loads((G.REFERENCE / "schedule.json").read_text(encoding="utf-8"))}
    assert by_date["2026-11-28"] == "ALEX · Race 10K · 15 km"
    assert by_date["2027-04-11"] == "ALEX · Race half marathon · 25 km"
    assert by_date["2027-08-15"] == "ALEX · Goal marathon · 42.2 km"


def assert_hr_mode_changes_nothing(ws, workouts):
    """The caps go by HR (their own mode), the quality zones by pace; no zone here has both definitions, so switching the
    profile default to HR changes no payload."""
    ws.profile.run.zone_mode = "hr"
    assert G.outputs(ws)["workouts.json"] == workouts
    from alex.profile import zone_rows
    rows = {r["zone"]["key"]: r for r in zone_rows(ws)}
    assert (rows["ga_cap"]["sent_mode"], rows["ga_cap"]["mode_from"]) == ("hr", "zone")
    assert (rows["vo2_pace"]["sent_mode"], rows["vo2_pace"]["mode_from"]) == ("pace", "only_definition")
    assert rows["jog"]["sent_mode"] is None and rows["jog"]["resolved"]["kind"] == "None"


def test_send_mode_switch_keeps_payloads(saved):
    assert_hr_mode_changes_nothing(saved[1].workspace(), (G.REFERENCE / "workouts.json").read_bytes())


# ----------------------------------------------------------------------------- the saved file
def test_the_sample_file_is_what_its_script_writes():
    sys.path.insert(0, str(G.ROOT / "dev"))
    try:
        import sample_season
    finally:
        sys.path.remove(str(G.ROOT / "dev"))
    assert sample_season.sample_text() == SAMPLE_WORKSPACE.read_bytes(), "run python dev/sample_season.py"


def test_save_load_round_trip_is_identical(saved, tmp_path):
    folder, store = saved
    text = (folder / "workspace.json").read_bytes()
    assert not text.startswith(b"\xef\xbb\xbf"), "UTF-8 without BOM"
    ws, data, steps = M.parse_workspace(text)
    assert steps == [] and M.dumps(ws).encode("utf-8") == text
    Store(tmp_path).create(store.workspace())                       # save what was loaded: same bytes
    assert (tmp_path / "workspace.json").read_bytes() == text


def test_saved_workspace_matches_schema(saved):
    jsonschema = pytest.importorskip("jsonschema")
    schema = json.loads(SCHEMA_FILE.read_text(encoding="utf-8"))
    data = json.loads((saved[0] / "workspace.json").read_text(encoding="utf-8"))
    errors = sorted(jsonschema.Draft202012Validator(schema).iter_errors(data), key=lambda e: list(e.path))
    assert not errors, "\n".join(f"{list(e.path)}: {e.message}" for e in errors[:20])


# ----------------------------------------------------------------------------- frozen past days
def test_past_days_freeze_with_a_snapshot(saved):
    ws = saved[1].workspace()
    eng = Engine(ws)
    past = [e for e in ws.calendar if e.date < TODAY.isoformat()]
    assert [e.date for e in past] == ["2026-10-12", "2026-10-14", "2026-10-17", "2026-10-19", "2026-10-21"]
    for e in past:
        assert e.frozen and e.frozen_snapshot.frozen_at == "2026-10-22T09:30:00"
        unfrozen = M.from_dict(M.CalendarEntry, {**M.to_dict(e), "frozen": False, "frozen_snapshot": None})
        assert M.to_dict(e.frozen_snapshot) == M.to_dict(snapshot(eng, unfrozen, NOW))
        assert e.frozen_snapshot.steps[0].kind == "step" and re.fullmatch(r"[0-9a-f]{8}", e.frozen_snapshot.hash)
    assert [e.frozen_snapshot.name for e in past] == [
        "ALEX · Recovery · 4.5 km", "ALEX · Recovery · 5.5 km", "ALEX · GA · 7 km", "ALEX · Recovery · 5 km", "ALEX · GA · 6.5 km"]
    assert all(not e.frozen and e.frozen_snapshot is None for e in ws.calendar if e.date >= TODAY.isoformat())


# ----------------------------------------------------------------------------- the three blocks as plans
def test_plans_reapplied_reproduce_the_calendar(saved):
    """Each plan re-applied to its instance's original date gives exactly the calendar entries it made
    (ignoring the opaque ids and the system fields frozen / frozen_snapshot / garmin)."""
    ws = saved[1].workspace()
    plans = {p.id: p for p in ws.plans}
    counter = iter(range(10 ** 6))
    made = []
    for inst in ws.plan_instances:
        made += P.entries_for_instance(plans[inst.plan], inst, lambda: f"c_new{next(counter):05d}",
                                       week_starts=ws.settings.week_starts)

    def comparable(e):
        d = M.to_dict(e)
        for k in ("id", "frozen", "frozen_snapshot", "garmin"):
            d.pop(k, None)
        return d
    assert sorted(map(comparable, made), key=lambda d: d["date"]) == sorted(map(comparable, ws.calendar),
                                                                           key=lambda d: d["date"])


def test_plans_on_new_dates_shift_everything(saved):
    """The marathon block dropped on another race date keeps its workouts, shifted by whole weeks."""
    ws = saved[1].workspace()
    mara = ws.plans[2]
    inst, entries = P.apply_plan(mara, dt.date(2028, 8, 20), instance_id="pi_new2028", applied=TODAY,
                                 new_id=iter(f"c_x{i:05d}" for i in range(999)).__next__)
    old = [e for e in ws.calendar if e.from_plan.plan == mara.id]
    delta = dt.date(2028, 8, 20) - dt.date(2027, 8, 15)
    assert len(entries) == SAMPLE_MARATHON_DAYS and delta.days % 7 == 0
    assert [dt.date.fromisoformat(e.date) - delta for e in entries] == [dt.date.fromisoformat(e.date) for e in old]
    assert [(e.workout, e.km, e.week) for e in entries] == [(e.workout, e.km, e.week) for e in old]


def test_day_shift_on_an_applied_plan_keeps_only_the_final_race(saved):
    """D-W47: the half plan with a −1 day shift: the half marathon stays on Sun Apr 11, the tune-up races move from
    Saturday to Friday, days after the race shift too; only the day landing on Apr 11 is a conflict."""
    half = saved[1].workspace().plans[1]
    placed = P.layout(half, dt.date(2027, 4, 11), "race", day_shift=-1)
    by = {(p.day.week, p.day.weekday): p for p in placed}
    assert by[(11, "Sun")].fixed and by[(11, "Sun")].date == dt.date(2027, 4, 11) and by[(11, "Sun")].race == "final"
    assert [by[(w, "Sat")].date for w in (6, 9)] == [dt.date(2027, 3, 5), dt.date(2027, 3, 26)]
    assert all(by[k].race == "tune_up" and not by[k].fixed for k in ((6, "Sat"), (9, "Sat")))
    later = [p for p in placed if p.original_date > dt.date(2027, 4, 12)]
    assert later and all(p.date == p.original_date - dt.timedelta(days=1) and not p.conflict for p in later)
    assert [p.original_date for p in placed if p.conflict] == [dt.date(2027, 4, 12)] and (12, "Mon") in by


# ----------------------------------------------------------------------------- the private season
def test_the_private_season_gives_its_golden(tmp_path):
    """The same comparison on a real season, for its owner (tests/README.md#private-data). Its golden files are never
    written again: a difference means that the code changed what goes to Garmin."""
    if not PRIVATE_WORKSPACE.is_file() or not (PRIVATE_GOLDEN / "workouts.json").is_file():
        pytest.skip("the private season (tests/fixtures/workspace_private.json, tests/golden/) is not here: "
                    "the sample season was compared")
    shutil.copyfile(PRIVATE_WORKSPACE, tmp_path / "workspace.json")
    ws = Store.open(tmp_path).workspace()
    assert sorted(p.name for p in PRIVATE_GOLDEN.iterdir() if p.name != "fixture.sha256") == G.REFERENCE_FILES
    out = G.outputs(ws)
    different = [name for name in G.REFERENCE_FILES if out[name] != (PRIVATE_GOLDEN / name).read_bytes()]
    assert not different, f"{different} differ from tests/golden/"
    assert_hr_mode_changes_nothing(ws, out["workouts.json"])
