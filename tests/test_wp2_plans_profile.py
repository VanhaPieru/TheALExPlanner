"""WP2: plan anchoring and re-application (alex/plans.py), resolved zones and their display order (alex/profile.py),
whose purity is checked in tests/test_engine_purity.py (CONTRIBUTING.md#house-rules)."""
import datetime as dt
import json
from pathlib import Path

import pytest

from alex import model as M
from alex import plans as P
from alex.profile import sent_targets, type_order, zone_order, zone_row, zone_rows

ROOT = Path(__file__).resolve().parent.parent
FIXTURE = ROOT / "tests" / "fixtures" / "workspace_wpd.json"
D = dt.date.fromisoformat


def day(week, weekday, workout="wo_ga", km=10, **kw):
    return M.PlanDay(id=f"pd_{week}{weekday.lower()}", week=week, weekday=weekday, workout=workout, km=km, **kw)


@pytest.fixture
def plan():
    """A tune-up race in week 2, the final race on week 3's Sunday, and recovery days after it (D-W45/D-W46)."""
    return M.Plan(id="plan_t", name="Test", sport="run", weeks=4, anchor="race", days=[
        day(1, "Tue", km=8), day(1, "Sun", km=16), day(2, "Wed", km=9, note="mid"),
        day(2, "Sat", workout="wo_race", km=10, race="tune_up"),
        day(3, "Sat", km=5, strength="A"), day(3, "Sun", workout="wo_race", km=14, race="final"),
        day(4, "Mon", km=6), day(4, "Wed", km=8)],
        week_labels=["T 3", "T 2", None], week_phases=["Base", None, "Race"], phase="Block")


def dates(placed):
    return [(p.day.week, p.day.weekday, p.date.isoformat() if p.date else None) for p in placed]


# ----------------------------------------------------------------------------- anchoring
def test_race_anchor_puts_the_final_race_on_the_date(plan):
    placed = P.layout(plan, D("2027-03-21"))                         # a Sunday
    assert dates(placed) == [(1, "Tue", "2027-03-02"), (1, "Sun", "2027-03-07"), (2, "Wed", "2027-03-10"),
                             (2, "Sat", "2027-03-13"), (3, "Sat", "2027-03-20"), (3, "Sun", "2027-03-21"),
                             (4, "Mon", "2027-03-22"), (4, "Wed", "2027-03-24")]
    assert [p.race for p in placed] == [None] * 3 + ["tune_up", None, "final", None, None]
    assert [p.fixed for p in placed] == [False] * 5 + [True, False, False]


def test_race_anchor_on_a_saturday_moves_everything_one_day_earlier(plan):
    a = P.layout(plan, D("2027-03-21"))
    b = P.layout(plan, D("2027-03-20"))
    assert [(x.date - y.date).days for x, y in zip(a, b)] == [1] * 8


def test_race_anchor_needs_exactly_one_final_race(plan):
    plan.days[5].race = "tune_up"                                    # only a tune-up left: it never anchors
    with pytest.raises(P.PlanApplyError, match="needs a final race"):
        P.layout(plan, D("2027-03-21"))
    assert P.layout(plan, D("2027-03-03"), "start")[0].date == D("2027-03-02")   # start-anchored still works
    plan.days[5].race, plan.days[3].race = "final", "final"
    with pytest.raises(P.PlanApplyError, match="at most one final race"):
        P.layout(plan, D("2027-03-21"))


def test_old_end_anchor_is_refused(plan):
    with pytest.raises(P.PlanApplyError, match="unknown anchor 'end'"):
        P.layout(plan, D("2027-03-21"), "end")


@pytest.mark.parametrize("chosen, week_starts", [("2027-03-03", "Mon"), ("2027-03-01", "Mon"), ("2027-03-07", "Mon"),
                                                 ("2027-02-28", "Sun"), ("2027-03-06", "Sun")])
def test_start_anchor_uses_the_week_of_the_date(plan, chosen, week_starts):
    assert P.week1_monday(plan, D(chosen), "start", week_starts) == D("2027-03-01")


def test_sunday_start_week_differs_for_a_sunday(plan):
    assert P.week1_monday(plan, D("2027-03-07"), "start", "Sun") == D("2027-03-08")


# ----------------------------------------------------------------------------- day shift (D-W47)
def test_day_shift_minus_one_keeps_only_the_final_race(plan):
    placed = P.layout(plan, D("2027-03-21"), day_shift=-1)
    d = dates(placed)
    assert d[1] == (1, "Sun", "2027-03-06") and d[4] == (3, "Sat", "2027-03-19")
    assert d[3] == (2, "Sat", "2027-03-12"), "the tune-up race moves with the rest"
    assert d[5] == (3, "Sun", "2027-03-21") and placed[5].fixed
    assert d[7] == (4, "Wed", "2027-03-23"), "days after the final race shift normally"
    # the Monday after the race lands on the race day: the only conflict
    assert [(p.day.week, p.day.weekday, p.conflict) for p in placed if p.conflict] == [(4, "Mon", P.ON_RACE_DAY)]


def test_day_shift_across_the_race_is_not_a_conflict(plan):
    placed = P.layout(plan, D("2027-03-21"), day_shift=2)
    assert not any(p.conflict for p in placed)
    assert dates(placed)[4] == (3, "Sat", "2027-03-22") and dates(placed)[5] == (3, "Sun", "2027-03-21")


def test_day_shift_onto_the_race_is_a_conflict_until_decided(plan):
    placed = P.layout(plan, D("2027-03-21"), day_shift=1)
    assert [(p.day.weekday, p.conflict) for p in placed if p.conflict] == [("Sat", P.ON_RACE_DAY)]
    inst = M.PlanInstance(id="pi_x1", plan=plan.id, anchor_date="2027-03-21", anchor="race", day_shift=1,
                          applied="2026-10-22")
    with pytest.raises(P.PlanApplyError, match="land on the final race day") as e:
        P.entries_for_instance(plan, inst, lambda: "c_000000")
    assert len(e.value.conflicts) == 1
    for action, expect in (("keep_original_day", "2027-03-20"), ("drop", None)):
        inst.overrides = [M.InstanceOverride(day="pd_3sat", action=action)]
        placed = P.layout(plan, D("2027-03-21"), day_shift=1, decisions=inst.overrides)
        assert dates(placed)[4][2] == expect and not any(p.conflict for p in placed)
    inst.overrides = [M.InstanceOverride(day="pd_3sat", action="move_to", date="2027-03-21")]
    assert [p.conflict for p in P.layout(plan, D("2027-03-21"), day_shift=1, decisions=inst.overrides)
            if p.conflict] == [P.ON_RACE_DAY], "moving it to the race day doesn't resolve it"
    inst.overrides = [M.InstanceOverride(day="pd_3sat", action="move_to", date="2027-03-18")]
    ids = iter(f"c_{i:06d}" for i in range(10))
    entries = P.entries_for_instance(plan, inst, lambda: next(ids))
    assert [e.date for e in entries] == ["2027-03-03", "2027-03-08", "2027-03-11", "2027-03-14", "2027-03-18",
                                         "2027-03-21", "2027-03-23", "2027-03-25"]


def test_day_shift_keeps_the_final_race_with_a_start_anchor(plan):
    placed = P.layout(plan, D("2027-03-03"), "start", day_shift=-1)
    assert placed[5].fixed and placed[5].date == D("2027-03-21") and placed[3].date == D("2027-03-12")


def test_day_shift_range(plan):
    with pytest.raises(P.PlanApplyError, match="between -3 and \\+3"):
        P.layout(plan, D("2027-03-21"), day_shift=4)


# ----------------------------------------------------------------------------- entries and back
def test_apply_makes_tagged_entries(plan):
    ids = iter(f"c_{i:06d}" for i in range(10))
    inst, entries = P.apply_plan(plan, D("2027-03-21"), instance_id="pi_ab", applied=D("2026-10-22"),
                                 new_id=lambda: next(ids))
    assert M.to_dict(inst) == {"id": "pi_ab", "plan": "plan_t", "anchor_date": "2027-03-21", "anchor": "race",
                               "day_shift": 0, "applied": "2026-10-22"}
    e = entries[2]
    assert (e.id, e.date, e.km, e.note, e.week, e.phase) == ("c_000002", "2027-03-10", 9, "mid", "T 2", "Block")
    assert M.to_dict(e.from_plan) == {"instance": "pi_ab", "plan": "plan_t", "day": "pd_2wed", "week": 2, "weekday": "Wed"}
    assert e.sport == "run"                                     # the plan's sport (a day may name its own, D-W67)
    assert (entries[0].week, entries[0].phase) == ("T 3", "Base") and (entries[5].week, entries[5].phase) == (None, "Race")
    assert (entries[-1].week, entries[-1].phase) == (None, "Block"), "week 4: no label, the plan's phase"
    assert e.overrides == {} and e.removed == [] and e.added == [] and e.local_blocks is None and not e.frozen


def test_plan_from_calendar_round_trip(plan):
    ids = iter(f"c_{i:06d}" for i in range(10))
    inst, entries = P.apply_plan(plan, D("2027-03-21"), instance_id="pi_ab", applied=D("2026-10-22"),
                                 new_id=lambda: next(ids))
    entries[1].overrides = {"b2": M.BlockOverride(km=3)}
    entries[2].removed = ["b1"]
    made = P.plan_from_calendar(entries, plan_id="plan_back", name="Back",
                                races={entries[3].id: "tune_up", entries[5].id: "final"})
    assert made.warnings == [] and made.plan.weeks == 4 and made.plan.anchor == "race"
    assert made.plan.week_labels == ["T 3", "T 2", None, None]
    assert made.plan.week_phases == ["Base", "Block", "Race", "Block"] and made.plan.phase == "Block"  # most common
    assert made.positions[entries[2].id] == (2, "Wed")
    assert [(d.week, d.weekday, d.race) for d in made.plan.days if d.race] == [(2, "Sat", "tune_up"), (3, "Sun", "final")]
    assert made.plan.days[1].overrides["b2"].km == 3 and made.plan.days[0].overrides is None
    again = P.entries_for_instance(made.plan, M.PlanInstance(id="pi_ab", plan="plan_back", anchor_date="2027-03-21",
                                                             anchor="race", applied="2026-10-22"), lambda: "c_same00")
    strip = lambda e: {k: v for k, v in M.to_dict(e).items() if k not in ("id", "from_plan")}
    assert list(map(strip, again)) == list(map(strip, entries))


def test_plan_from_calendar_anchor_follows_the_final_race(plan):
    ids = iter(f"c_{i:06d}" for i in range(10))
    _, entries = P.apply_plan(plan, D("2027-03-21"), instance_id="pi_ab", applied=D("2026-10-22"),
                              new_id=lambda: next(ids))
    only_tune_up = P.plan_from_calendar(entries, plan_id="plan_b", name="B", races={entries[3].id: "tune_up"})
    assert only_tune_up.plan.anchor == "start", "a plan without a final race can only be start-anchored"
    with pytest.raises(P.PlanApplyError, match="needs a final race"):
        P.plan_from_calendar(entries, plan_id="plan_b", name="B", anchor="race")
    with pytest.raises(P.PlanApplyError, match="at most one final race"):
        P.plan_from_calendar(entries, plan_id="plan_b", name="B", races={entries[3].id: "final", entries[5].id: "final"})
    with pytest.raises(P.PlanApplyError, match="unknown race kind"):
        P.plan_from_calendar(entries, plan_id="plan_b", name="B", races={entries[3].id: "goal"})


def test_plan_from_calendar_single_phase_and_mixed_labels():
    es = [M.CalendarEntry(id=f"c_{i:06d}", date=d, workout="wo_ga", km=8, week=w, phase="Base")
          for i, (d, w) in enumerate([("2027-01-05", "W1"), ("2027-01-07", "W1b"), ("2027-01-12", "W2")])]
    made = P.plan_from_calendar(es, plan_id="plan_b", name="B")
    assert made.plan.phase == "Base" and made.plan.week_phases is None and made.plan.week_labels == ["W1", "W2"]
    assert made.plan.anchor == "start"
    assert len(made.warnings) == 1 and "different week labels" in made.warnings[0]


# ----------------------------------------------------------------------------- zones (profile.py)
@pytest.fixture
def ws():
    return M.load_workspace(json.loads(FIXTURE.read_text(encoding="utf-8")))


def test_zone_rows_show_both_definitions_and_what_is_sent(ws):
    rows = {r["zone"]["key"]: r for r in zone_rows(ws)}
    lt = rows["lt"]
    assert (lt["sent_mode"], lt["mode_from"]) == ("pace", "profile")
    assert lt["hr"]["kind"] == "HR" and (lt["hr"]["low"], lt["hr"]["high"]) == (159, 168)
    assert lt["pace"]["low_text"] == "4:40" and lt["pace"]["high_text"] == "5:00" and lt["resolved"] == lt["pace"]
    assert (rows["ga_cap"]["sent_mode"], rows["ga_cap"]["mode_from"]) == ("hr", "zone")
    assert rows["ga_cap"]["resolved"]["is_cap"] and rows["ga_cap"]["resolved"]["low"] == 100
    assert rows["ga_cap"]["resolved"]["assumed_pace"] == "6:05"
    assert (rows["vo2"]["sent_mode"], rows["vo2"]["mode_from"]) == ("pace", "profile")
    assert (rows["jog"]["sent_mode"], rows["jog"]["mode_from"]) == (None, "none")
    assert rows["jog"]["resolved"]["kind"] == "None" and rows["jog"]["resolved"]["assumed_pace"] == "6:30"
    end = rows["end_hr"]                                     # % LTHR without a profile LTHR: an issue, not a crash
    assert end["issues"] and "LTHR" in end["issues"][0]["message"] and end["hr"] is None and end["resolved"] is None


def test_profile_default_switch_changes_only_zones_with_both(ws):
    before = sent_targets(ws)
    ws.profile.run.zone_mode = "hr"
    after = sent_targets(ws)
    sent = lambda r: (r.kind, r.low, r.high)
    changed = sorted(k for k in before if sent(before[k]) != sent(after[k]))
    assert changed == ["lt"] and after["lt"].kind == "HR"
    assert after["vo2"].mode_from == "only_definition" and after["ga_cap"].mode_from == "zone"
    assert zone_row(ws.zones[3], ws.profile, ws.settings)["mode_from"] == "profile"
    assert zone_row(ws.zones[5], ws.profile, ws.settings)["mode_from"] == "only_definition"


def test_zone_rows_fit_the_api_model(ws):
    api = pytest.importorskip("alex.api")
    for r in zone_rows(ws):
        api.ZoneRow.model_validate(r)


# ----------------------------------------------------------------------------- display order (D-W49)
def test_zone_order_is_by_intensity_slowest_first(ws):
    order = zone_order(ws)
    # assumed pace slowest -> fastest (pace centre when there is a pace definition); Jog and Rec cap tie at 6:30,
    # the zone without an HR definition first; Stride (no pace at all) and End HR (no LTHR in the profile) last
    assert order == ["jog", "rec_cap", "ga_cap", "easy", "race_start", "fixed", "tempo_hm", "lt", "vo2", "end_hr", "stride"]
    assert sorted(order) == sorted(t.key for t in ws.zones)
    assert [r["zone"]["key"] for r in zone_rows(ws)] == order
    assert [t.key for t in ws.zones] != order, "storage order (by key, D-W38) is untouched"


def test_zone_order_follows_the_profile(ws):
    ws.profile.run.paces["vo2"] = "7:00"                     # an absurd VO2 pace makes VO2 the slowest zone
    assert zone_order(ws)[0] == "vo2"


def test_zone_order_ties_break_on_hr_high(ws):
    for t in ws.zones:
        if t.key in ("rec_cap", "ga_cap"):
            t.assumed_pace = "6:30"
    order = zone_order(ws)
    assert order.index("jog") < order.index("rec_cap") < order.index("ga_cap")      # no HR, 70 %, 75 %


def test_type_order_by_the_work_they_hold(ws):
    # by the most intense zone of their workouts' main sets, else their default zone; VO2max (main set at VO2 pace)
    # last
    assert type_order(ws) == ["ga", "ga_speed", "long", "race", "vo2max"]
    speed = next(t for t in ws.types if t.key == "ga_speed")
    speed.default_zone = None                                 # as migrated: a speed type has no zone of its own...
    speed.name = "ZZZ"
    assert type_order(ws) == ["ga", "ga_speed", "long", "race", "vo2max"]   # ...and follows the type naming it
    ws.types = [t for t in ws.types if t.key != "ga"]           # nobody names it: no rank, last
    assert type_order(ws)[-1] == "ga_speed"


def test_display_order_on_a_full_set_of_zones():
    """A full set of running zones, by pace, by heart rate and by effort, in intensity order."""
    hrr = lambda pct: M.HrSpec(basis="hrr", low_pct=None, high_pct=pct)
    pace = lambda key, s: M.PaceSpec(centre=M.PaceCentre(from_profile=key), faster=M.Tolerance(s=s),
                                     slower=M.Tolerance(s=s))
    ws = M.Workspace(
        profile=M.Profile(hr=M.ProfileHr(max=193, rest=62), run=M.ProfileRun(
            paces={"lt": "5:38", "vo2": "5:08", "5k": "5:14", "easy": "7:02", "mp": "6:04", "hmp": "5:47"},
            zone_mode="pace")),
        zones=[M.Zone(key="3k_effort", name="3K effort", sport="run", assumed_pace="4:58"),
                 M.Zone(key="5k_pace", name="5K pace", sport="run", pace=pace("5k", 4)),
                 M.Zone(key="easy_pace", name="Easy pace", sport="run", pace=pace("easy", 12)),
                 M.Zone(key="end_cap", name="End cap", sport="run", hr=hrr(80), mode="hr", assumed_pace="6:48"),
                 M.Zone(key="ga_cap", name="GA cap", sport="run", hr=hrr(76), mode="hr", assumed_pace="7:00"),
                 M.Zone(key="hmp", name="HMP", sport="run", pace=pace("hmp", 6)),
                 M.Zone(key="jog", name="Jog", sport="run", assumed_pace="7:30"),
                 M.Zone(key="lt_pace", name="LT pace", sport="run", pace=pace("lt", 7)),
                 M.Zone(key="mp", name="MP", sport="run", pace=pace("mp", 7)),
                 M.Zone(key="rec_cap", name="Rec cap", sport="run", hr=hrr(71), mode="hr", assumed_pace="7:30"),
                 M.Zone(key="stride", name="Stride", sport="run", assumed_pace="4:42"),
                 M.Zone(key="vo2_pace", name="VO2 pace", sport="run", pace=pace("vo2", 6))])
    assert zone_order(ws) == ["jog", "rec_cap", "easy_pace", "ga_cap", "end_cap", "mp", "hmp", "lt_pace", "5k_pace",
                              "vo2_pace", "3k_effort", "stride"]


