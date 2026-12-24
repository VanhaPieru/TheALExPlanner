"""WP3: alex/validate.py. One test per rule, positive and negative (the RULES table below), plus the structure
tests: the sample season gives no warning and no error, the validator is at least as strict as the engine,
days on a broken workout aren't repeated, and the validator changes nothing in the workspace (its I/O and vocabulary guards
are in tests/test_engine_purity.py).

Base workspace: ``tests/fixtures/workspace_wpd.json`` with a profile LTHR (the sample's ``End HR`` zone needs one).
"""
import copy
import dataclasses
import json
from pathlib import Path

import pytest

import golden_lib as G
from alex import model as M
from alex import sports, validate as V
from alex.engine import Engine, EngineError
from alex.sports.run import RunSport
from conftest import SAMPLE_DAYS

WPD = Path(__file__).resolve().parent / "fixtures" / "workspace_wpd.json"


def base_ws():
    ws = M.load_workspace(json.loads(WPD.read_text(encoding="utf-8")))
    ws.profile.hr.lthr = 168
    return ws


# ----------------------------------------------------------------------------- finders and builders
def tgt(ws, key):
    return next(t for t in ws.zones if t.key == key)


def wo(ws, wid):
    return next(w for w in ws.workouts if w.id == wid)


def block(w, bid):
    return next(b for b in V.iter_blocks(w.blocks) if b.id == bid)


def entry(ws, eid):
    return next(e for e in ws.calendar if e.id == eid)


def aset(ws, sid):
    return next(s for s in ws.sets if s.id == sid)


def plan_day(ws, week, weekday):
    return next(d for d in ws.plans[0].days if d.week == week and d.weekday == weekday)


def new_entry(ws, workout, km, date, **kw):
    e = M.CalendarEntry(id="c_t" + date.replace("-", ""), date=date, sport="run", workout=workout, km=km, **kw)
    ws.calendar.append(e)
    return e


def step(bid, **kw):
    return M.Block(id=bid, kind="step", **kw)


def issues_of(ws):
    return V.validate(ws)


def hit(issues, kind=None, id_=None, field=None, sev=None, text=None):
    return [i for i in issues
            if (kind is None or i.where.kind == kind) and (id_ is None or i.where.id == id_)
            and (field is None or (i.where.field or "").startswith(field)) and (sev is None or i.severity == sev)
            and (text is None or text in i.message)]


def test_base_workspace_is_clean():
    assert issues_of(base_ws()) == []


def test_days_after_the_final_race_are_fine():
    """D-W46 (Oct 22, 2026): a race-anchored plan may go on after its final race (recovery, a bridge); no warning,
    whatever the plan's length. Tune-up races anywhere are fine too."""
    ws = base_ws()
    p = ws.plans[0]
    p.weeks = 6
    p.days += [M.PlanDay(id="pd_w5mon", week=5, weekday="Mon", workout="wo_ga", km=5),
               M.PlanDay(id="pd_w6sat", week=6, weekday="Sat", workout="wo_race", km=9, race="tune_up",
                         overrides={"b2": M.BlockOverride(params=M.Params(length=5, unit="km"))})]
    assert [i for i in issues_of(ws) if i.where.kind in ("plan", "instance")] == []


# ----------------------------------------------------------------------------- the rule table
# (rule, bad(ws), ok(ws) or None, (kind, id, field prefix, severity, message fragment))
# bad: the mutation that must raise the issue; ok: a boundary-valid variant that must not raise it.
def _set(obj, **kw):
    for k, v in kw.items():
        setattr(obj, k, v)


def _cap(ws, hi, basis="max"):
    tgt(ws, "rec_cap").hr = M.HrSpec(basis=basis, low_pct=None, high_pct=hi)


def _hr_lt(ws, low, high):
    tgt(ws, "lt").hr = M.HrSpec(basis="max", low_pct=low, high_pct=high)


def _fixed(ws, centre, faster=3, slower=3):
    tgt(ws, "fixed").pace = M.PaceSpec(centre=M.PaceCentre(pace=centre), faster=M.Tolerance(s=faster),
                                       slower=M.Tolerance(s=slower))


def _lt_tol(ws, **kw):
    tgt(ws, "lt").pace.faster = M.Tolerance(**kw)


def _del_blocks(ws, wid, *ids):
    w = wo(ws, wid)
    w.blocks = [b for b in w.blocks if b.id not in ids]


def _add_in_repeat(ws, child):
    block(wo(ws, "wo_long_prog"), "b4").blocks.append(child)


def _prof(ws, **kw):
    _set(ws.profile.hr, **kw)


def _paces(ws, **kw):
    ws.profile.run.paces.update(kw)


def _dup(ws, attr, key, idx=0, value=None):
    lst = getattr(ws, attr)
    c = copy.deepcopy(lst[idx])
    setattr(c, key, value if value is not None else getattr(lst[idx], key))
    lst.append(c)


def _vo2_pct(ws, pct):
    aset(ws, "set_vo2_reps").segments[0].recovery.pct = pct


def _cal_override(ws, eid, bid, ov):
    entry(ws, eid).overrides[bid] = ov


def _long_name(ws):
    wo(ws, "wo_ga").name_pattern = "G" * 70 + "{extras} {km}"


RULES = [
    # --- settings
    ("settings.prefix", lambda ws: _set(ws.settings, garmin_prefix="  "), lambda ws: _set(ws.settings, garmin_prefix="X"),
     ("settings", None, "garmin_prefix", "error", "must not be empty")),
    ("settings.tag", lambda ws: _set(ws.settings, garmin_tag="a b"), lambda ws: _set(ws.settings, garmin_tag="A_b-1"),
     ("settings", None, "garmin_tag", "error", "Garmin tag")),
    ("settings.fill_round", lambda ws: _set(ws.settings, fill_round_km=0), lambda ws: _set(ws.settings, fill_round_km=0.1),
     ("settings", None, "fill_round_km", "error", "above 0")),
    ("settings.fill_min", lambda ws: _set(ws.settings, fill_min_km=-1), lambda ws: _set(ws.settings, fill_min_km=0),
     ("settings", None, "fill_min_km", "error", "negative")),
    ("settings.progression_stage", lambda ws: _set(ws.settings, progression_stage_km=0),
     lambda ws: _set(ws.settings, progression_stage_km=1), ("settings", None, "progression_stage_km", "error", "above 0")),
    ("settings.default_pace", lambda ws: _set(ws.settings, default_pace="6:7x"),
     lambda ws: _set(ws.settings, default_pace="6:07"), ("settings", None, "default_pace", "error", "m:ss")),
    ("settings.default_tolerance", lambda ws: _set(ws.settings, default_pace_tolerance=M.Tolerance(s=5, pct=2)),
     lambda ws: _set(ws.settings, default_pace_tolerance=M.Tolerance(pct=2)),
     ("settings", None, "default_pace_tolerance", "error", "not both")),
    ("settings.week_starts", lambda ws: _set(ws.settings, week_starts="Tue"), lambda ws: _set(ws.settings, week_starts="Sun"),
     ("settings", None, "week_starts", "error", "Mon or Sun")),
    # --- profile
    ("profile.rest_below_max", lambda ws: _prof(ws, rest=185), lambda ws: _prof(ws, rest=184),
     ("profile", None, "hr.rest", "error", "below max HR")),
    ("profile.lthr_between", lambda ws: _prof(ws, lthr=185), lambda ws: _prof(ws, lthr=184),
     ("profile", None, "hr.lthr", "error", "between rest HR and max HR")),
    ("profile.lthr_above_rest", lambda ws: _prof(ws, rest=70, lthr=70), lambda ws: _prof(ws, rest=70, lthr=71),
     ("profile", None, "hr.lthr", "error", "between rest HR and max HR")),
    ("profile.max_range", lambda ws: _prof(ws, max=300), lambda ws: _prof(ws, max=250),
     ("profile", None, "hr.max", "error", "between 60 and 250")),
    ("profile.paces_ordered", lambda ws: _paces(ws, vo2="4:30"), lambda ws: _paces(ws, vo2="4:25"),
     ("profile", None, "run.paces.vo2", "warning", "slower than '5k'")),
    ("profile.pace_format", lambda ws: _paces(ws, lt="4:5x"), lambda ws: _paces(ws, lt="4:50"),
     ("profile", None, "run.paces.lt", "error", "must be m:ss")),
    ("profile.pace_range", lambda ws: _paces(ws, vo2="2:29"), lambda ws: _paces(ws, vo2="2:30"),
     ("profile", None, "run.paces.vo2", "error", "outside 2:30-10:00")),
    ("profile.race_result", lambda ws: _set(ws.profile.run.race_results[0], time="48"),
     lambda ws: _set(ws.profile.run.race_results[0], time="48:00"),
     ("profile", None, "run.race_results.0.time", "error", "mm:ss or h:mm:ss")),
    ("profile.race_hours_as_minutes", lambda ws: _set(ws.profile.run.race_results[0], distance_km=42.195, time="3:45"),
     lambda ws: _set(ws.profile.run.race_results[0], distance_km=42.195, time="3:45:00"),
     ("profile", None, "run.race_results.0.time", "warning", "42.2 km in 3:45 can't be right (0:05/km)")),
    ("profile.race_pace", lambda ws: _set(ws.profile.run.race_results[0], distance_km=10, time="24:50"),
     lambda ws: _set(ws.profile.run.race_results[0], distance_km=10, time="25:00"),
     ("profile", None, "run.race_results.0.time", "warning", "outside 2:30-10:00")),
    ("profile.zone_mode", lambda ws: _set(ws.profile.run, zone_mode="power"),
     lambda ws: _set(ws.profile.run, zone_mode="hr"), ("profile", None, "run.zone_mode", "error", "default zone mode")),
    # --- zones
    ("zone.key_none", lambda ws: _set(tgt(ws, "stride"), key="none"), lambda ws: _set(tgt(ws, "stride"), key="stride2"),
     ("zone", "none", "key", "error", "reserved")),
    ("zone.key_unique", lambda ws: _dup(ws, "zones", "name", 9), None, ("zone", "jog", "key", "error", "used twice")),
    ("zone.mode_missing_definition", lambda ws: _set(tgt(ws, "jog"), mode="hr"), lambda ws: _set(tgt(ws, "lt"), mode="hr"),
     ("zone", "jog", "mode", "error", "no hr definition")),
    ("zone.mode_unknown", lambda ws: _set(tgt(ws, "lt"), mode="power"), lambda ws: _set(tgt(ws, "lt"), mode="pace"),
     ("zone", "lt", "mode", "error", "mode must be one of")),
    ("zone.pace_range_fast", lambda ws: _fixed(ws, "2:30"), lambda ws: _fixed(ws, "2:30", faster=0),
     ("zone", "fixed", "pace", "error", "outside 2:30-10:00")),
    ("zone.pace_range_slow", lambda ws: _fixed(ws, "10:00"), lambda ws: _fixed(ws, "10:00", slower=0),
     ("zone", "fixed", "pace", "error", "outside 2:30-10:00")),
    ("zone.pace_width", lambda ws: _fixed(ws, "5:00", 0, 0), lambda ws: _fixed(ws, "5:00", 0, 1),
     ("zone", "fixed", "pace", "error", "no width")),
    ("zone.tolerance_negative", lambda ws: _lt_tol(ws, s=-1), lambda ws: _lt_tol(ws, s=0),
     ("zone", "lt", "pace.faster.s", "error", "can't be negative")),
    ("zone.tolerance_seconds", lambda ws: _lt_tol(ws, s=61), lambda ws: _lt_tol(ws, s=60),
     ("zone", "lt", "pace.faster.s", "error", "above the limit")),
    ("zone.tolerance_percent", lambda ws: _lt_tol(ws, pct=15.5), lambda ws: _lt_tol(ws, pct=15),
     ("zone", "lt", "pace.faster.pct", "error", "above the limit")),
    ("zone.tolerance_one_unit", lambda ws: _lt_tol(ws, s=5, pct=2), lambda ws: _lt_tol(ws, pct=2),
     ("zone", "lt", "pace.faster", "error", "not both")),
    ("zone.pace_centre_one_form", lambda ws: _set(tgt(ws, "vo2").pace, centre=M.PaceCentre()),
     lambda ws: _set(tgt(ws, "vo2").pace, centre=M.PaceCentre(pace="4:25")),
     ("zone", "vo2", "pace.centre", "error", "exactly one centre")),
    ("zone.pace_centre_absolute_format", lambda ws: _fixed(ws, "5.00"), lambda ws: _fixed(ws, "5:00"),
     ("zone", "fixed", "pace.centre.pace", "error", "m:ss")),
    ("zone.unknown_profile_pace_centre", lambda ws: _set(tgt(ws, "vo2").pace.centre, from_profile="nope"),
     lambda ws: _set(tgt(ws, "vo2").pace.centre, from_profile="5k"),
     ("zone", "vo2", "pace.centre.from_profile", "error", "no 'nope' pace")),
    ("zone.unknown_profile_pace_reference", lambda ws: _set(tgt(ws, "tempo_hm").pace.centre, pct_of="nope"),
     lambda ws: _set(tgt(ws, "tempo_hm").pace.centre, pct_of="mp"),
     ("zone", "tempo_hm", "pace.centre.pct_of", "error", "no 'nope' pace")),
    ("zone.unknown_profile_pace_assumed", lambda ws: _set(tgt(ws, "end_hr"), assumed_pace=M.PaceRef("zzz")),
     lambda ws: _set(tgt(ws, "end_hr"), assumed_pace=M.PaceRef("mp")),
     ("zone", "end_hr", "assumed_pace", "error", "no 'zzz' pace")),
    ("zone.assumed_pace_range", lambda ws: _set(tgt(ws, "jog"), assumed_pace="2:29"),
     lambda ws: _set(tgt(ws, "jog"), assumed_pace="2:30"), ("zone", "jog", "assumed_pace", "error", "outside 2:30-10:00")),
    ("zone.hr_low_below_high", lambda ws: _hr_lt(ws, 95, 91), lambda ws: _hr_lt(ws, 90, 91),
     ("zone", "lt", "hr.low_pct", "error", "must be below the high")),
    ("zone.hr_percent_range_low", lambda ws: _hr_lt(ws, 29, 91), lambda ws: _hr_lt(ws, 30, 91),
     ("zone", "lt", "hr.low_pct", "error", "between 30% and 110%")),
    ("zone.hr_percent_range_high", lambda ws: _hr_lt(ws, 86, 111), lambda ws: _hr_lt(ws, 86, 110),
     ("zone", "lt", "hr.high_pct", "error", "between 30% and 110%")),
    ("zone.hr_above_max", lambda ws: _hr_lt(ws, 86, 101), lambda ws: _hr_lt(ws, 86, 100),
     ("zone", "lt", "hr.high_pct", "error", "above Max HR")),
    ("zone.hr_resolved_low_below_high", lambda ws: _cap(ws, 40), lambda ws: _cap(ws, 55),
     ("zone", "rec_cap", "hr", "error", "must be below High")),
    ("zone.hr_basis", lambda ws: _set(tgt(ws, "lt").hr, basis="vo2"), lambda ws: _set(tgt(ws, "lt").hr, basis="hrr"),
     ("zone", "lt", "hr.basis", "error", "HR basis")),
    ("zone.lthr_without_profile_lthr", lambda ws: _prof(ws, lthr=None), None,
     ("zone", "end_hr", "hr.basis", "error", "no LTHR")),
    ("zone.max_without_profile_max", lambda ws: _prof(ws, max=None), None,
     ("zone", "lt", "hr.basis", "error", "no max HR")),
    ("zone.hrr_without_rest", lambda ws: _prof(ws, rest=None), None,
     ("zone", "rec_cap", "hr.basis", "error", "max or rest HR")),
    # --- types
    ("type.default_zone", lambda ws: _set(ws.types[0], default_zone="nope"), lambda ws: _set(ws.types[0], default_zone="lt"),
     ("type", "ga", "default_zone", "error", "default zone 'nope'")),
    ("type.default_zone_none_key", lambda ws: _set(ws.types[0], default_zone="none"),
     lambda ws: _set(ws.types[0], default_zone=None), ("type", "ga", "default_zone", "error", "not 'none'")),
    ("type.speed_type", lambda ws: _set(ws.types[0], speed_type="nope"), lambda ws: _set(ws.types[0], speed_type="long"),
     ("type", "ga", "speed_type", "error", "speed type 'nope'")),
    ("type.speed_type_itself", lambda ws: _set(ws.types[0], speed_type="ga"), lambda ws: _set(ws.types[0], speed_type="ga_speed"),
     ("type", "ga", "speed_type", "error", "can't be itself")),
    ("type.main_kinds", lambda ws: _set(ws.types[2], main_kinds=["Nope"]), lambda ws: _set(ws.types[2], main_kinds=["Tempo"]),
     ("type", "vo2max", "main_kinds", "error", "main set kind 'Nope'")),
    ("type.key_unique", lambda ws: _dup(ws, "types", "name", 0), None, ("type", "ga", "key", "error", "used twice")),
    # --- sets
    ("set.kind", lambda ws: _set(aset(ws, "set_str_4x100"), kind="Nope"), lambda ws: _set(aset(ws, "set_str_4x100"), kind="Tempo"),
     ("set", "set_str_4x100", "kind", "error", "Kind must be one of")),
    ("set.unit", lambda ws: _set(aset(ws, "set_str_4x100").segments[0], unit="yd"),
     lambda ws: _set(aset(ws, "set_str_4x100").segments[0], unit="km"), ("set", "set_str_4x100", "segments.0.unit", "error", "Unit must be")),
    ("set.pattern_single_segment", lambda ws: aset(ws, "set_vo2_reps").segments.append(M.Segment()), None,
     ("set", "set_vo2_reps", "segments", "error", "single segment")),
    ("set.pattern_default_reps", lambda ws: _set(aset(ws, "set_vo2_reps").segments[0], reps=0),       # a default, valid when given (D-W96)
     lambda ws: _set(aset(ws, "set_vo2_reps").segments[0], reps=3), ("set", "set_vo2_reps", "segments.0.reps", "error", "Reps")),
    ("set.custom_reps", lambda ws: _set(aset(ws, "set_str_4x100").segments[0], reps=0),
     lambda ws: _set(aset(ws, "set_str_4x100").segments[0], reps=1), ("set", "set_str_4x100", "segments.0.reps", "error", "Reps")),
    ("set.custom_length", lambda ws: _set(aset(ws, "set_str_4x100").segments[0], length=None),
     lambda ws: _set(aset(ws, "set_str_4x100").segments[0], length=50), ("set", "set_str_4x100", "segments.0.length", "error", "Length")),
    ("set.recovery_percent_needed", lambda ws: _set(aset(ws, "set_ladder").segments[0], recovery=M.Recovery(by="% of rep")),
     lambda ws: _set(aset(ws, "set_ladder").segments[0], recovery=M.Recovery(by="% of rep", pct=60)),
     ("set", "set_ladder", "segments.0.recovery.pct", "error", "Recovery % missing")),
    ("set.recovery_by", lambda ws: _set(aset(ws, "set_ladder").segments[0].recovery, by="Never"),
     lambda ws: _set(aset(ws, "set_ladder").segments[0].recovery, by="Time"),
     ("set", "set_ladder", "segments.0.recovery.by", "error", "Recovery by must be")),
    ("set.recovery_time", lambda ws: _set(aset(ws, "set_ladder").segments[0].recovery, time="x"),
     lambda ws: _set(aset(ws, "set_ladder").segments[0].recovery, time="2:30"),
     ("set", "set_ladder", "segments.0.recovery.time", "error", "Recovery time")),
    ("set.segment_target", lambda ws: _set(aset(ws, "set_ladder").segments[0], target="nope"),
     lambda ws: _set(aset(ws, "set_ladder").segments[0], target="none"), ("set", "set_ladder", "segments.0.target", "error", "unknown zone")),
    ("set.recovery_target", lambda ws: _set(aset(ws, "set_ladder").segments[0].recovery, target="nope"),
     lambda ws: _set(aset(ws, "set_ladder").segments[0].recovery, target="jog"),
     ("set", "set_ladder", "segments.0.recovery.target", "error", "unknown zone")),
    ("set.sets_count", lambda ws: _set(aset(ws, "set_ladder"), sets=0), lambda ws: _set(aset(ws, "set_ladder"), sets=1),
     ("set", "set_ladder", "sets", "error", "Sets must be")),
    ("set.between_sets", lambda ws: _set(aset(ws, "set_ladder"), between_sets="4"), lambda ws: _set(aset(ws, "set_ladder"), between_sets="4:30"),
     ("set", "set_ladder", "between_sets", "error", "Between sets")),
    ("set.id_unique", lambda ws: _dup(ws, "sets", "name", 0), None, ("set", "set_vo2_reps", "id", "error", "used twice")),
    ("set.vo2_recovery_warning", lambda ws: _vo2_pct(ws, 95), lambda ws: _vo2_pct(ws, 90),
     ("set", "set_vo2_reps", "segments.0.recovery.pct", "warning", "outside the usual 50-90")),
    # --- workouts and blocks
    ("block.unique_ids", lambda ws: _set(wo(ws, "wo_vo2").blocks[1], id="b1"), None,
     ("workout", "wo_vo2", "blocks.b1", "error", "used twice")),
    ("block.one_main_set", lambda ws: _set(wo(ws, "wo_vo2").blocks[1], main=True), lambda ws: _set(wo(ws, "wo_vo2").blocks[2], main=False),
     ("workout", "wo_vo2", "blocks.b3.main", "error", "at most one set block")),
    ("block.at_least_one_fill", lambda ws: _del_blocks(ws, "wo_vo2", "b1", "b4"), None,
     ("workout", "wo_vo2", "blocks", "error", "at least one Fill")),
    ("block.at_most_two_fills", lambda ws: wo(ws, "wo_vo2").blocks.append(step("b9", type="Run", ends="Fill")), None,
     ("workout", "wo_vo2", "blocks", "error", "at most two Fill")),
    ("block.fill_in_repeat", lambda ws: _add_in_repeat(ws, step("b9", type="Run", ends="Fill")), None,
     ("workout", "wo_long_prog", "blocks.b9.ends", "error", "can't be inside a repeat")),
    ("block.progression_ends_by_fill", lambda ws: _set(block(wo(ws, "wo_long_prog"), "b2"), ends="Distance", km=3), None,
     ("workout", "wo_long_prog", "blocks.b2.ends", "error", "must end by Fill")),
    ("block.progression_end_zone_needs_pace", lambda ws: _set(block(wo(ws, "wo_long_prog"), "b2"), progress_to="rec_cap"),
     lambda ws: _set(block(wo(ws, "wo_long_prog"), "b2"), progress_to="vo2"),
     ("workout", "wo_long_prog", "blocks.b2.progress_to", "error", "pace definition")),
    ("block.progression_start_zone_needs_pace", lambda ws: _set(block(wo(ws, "wo_long_prog"), "b2"), target="ga_cap"),
     lambda ws: _set(block(wo(ws, "wo_long_prog"), "b2"), target="vo2"),
     ("workout", "wo_long_prog", "blocks.b2.target", "error", "pace definition")),
    ("block.progression_needs_end_zone", lambda ws: _set(block(wo(ws, "wo_long_prog"), "b2"), progress_to=None), None,
     ("workout", "wo_long_prog", "blocks.b2.progress_to", "error", "missing")),
    ("block.progress_to_only_on_progression", lambda ws: _set(block(wo(ws, "wo_long_prog"), "b8"), progress_to="lt"), None,
     ("workout", "wo_long_prog", "blocks.b8.progress_to", "error", "only applies to a Progression")),
    ("block.no_nested_repeat",
     lambda ws: _add_in_repeat(ws, M.Block(id="b9", kind="repeat", reps=2, blocks=[step("b10", type="Run", ends="Distance", km=1)])),
     None, ("workout", "wo_long_prog", "blocks.b9", "error", "at most 1 allowed")),
    ("block.no_set_in_repeat", lambda ws: _add_in_repeat(ws, M.Block(id="b9", kind="set", set="set_str_4x100")),
     lambda ws: wo(ws, "wo_long_prog").blocks.append(M.Block(id="b9", kind="set", set="set_str_4x100")),
     ("workout", "wo_long_prog", "blocks.b9", "error", "inside a repeat")),
    ("block.unknown_set", lambda ws: _set(wo(ws, "wo_vo2").blocks[1], set="set_nope"), None,
     ("workout", "wo_vo2", "blocks.b2.set", "error", "unknown set")),
    ("block.unknown_target", lambda ws: _set(wo(ws, "wo_ga").blocks[0], target="nope"), lambda ws: _set(wo(ws, "wo_ga").blocks[0], target="none"),
     ("workout", "wo_ga", "blocks.b1.target", "error", "unknown zone")),
    ("block.step_type", lambda ws: _set(wo(ws, "wo_ga").blocks[0], type="Sprint"), lambda ws: _set(wo(ws, "wo_ga").blocks[0], type="Rest"),
     ("workout", "wo_ga", "blocks.b1.type", "error", "Step type must be")),
    ("block.field_for_kind", lambda ws: _set(wo(ws, "wo_vo2").blocks[1], km=1), None,
     ("workout", "wo_vo2", "blocks.b2.km", "error", "doesn't apply")),
    ("block.step_value", lambda ws: _set(block(wo(ws, "wo_long_prog"), "b1"), km=None),
     lambda ws: _set(block(wo(ws, "wo_long_prog"), "b1"), km=0.1), ("workout", "wo_long_prog", "blocks.b1.km", "error", "missing or invalid")),
    ("block.ends_by", lambda ws: _set(wo(ws, "wo_ga").blocks[0], ends="Never"), None,
     ("workout", "wo_ga", "blocks.b1.ends", "error", "Ends by")),
    ("block.repeat_reps", lambda ws: _set(block(wo(ws, "wo_long_prog"), "b4"), reps=0),
     lambda ws: _set(block(wo(ws, "wo_long_prog"), "b4"), reps=1), ("workout", "wo_long_prog", "blocks.b4.reps", "error", "needs Reps")),
    ("block.repeat_not_empty", lambda ws: _set(block(wo(ws, "wo_long_prog"), "b4"), blocks=[]), None,
     ("workout", "wo_long_prog", "blocks.b4.blocks", "error", "at least one block")),
    ("block.params_need_pattern", lambda ws: _set(wo(ws, "wo_vo2").blocks[1], params=M.Params(reps=3)),
     lambda ws: _set(wo(ws, "wo_vo2").blocks[1], params=M.Params()), ("workout", "wo_vo2", "blocks.b2.params", "error", "only apply to a pattern")),
    ("block.params_values", lambda ws: _set(block(wo(ws, "wo_vo2"), "b3").params, reps=0),
     lambda ws: _set(block(wo(ws, "wo_vo2"), "b3").params, reps=1), ("workout", "wo_vo2", "blocks.b3.params.reps", "error", "whole number")),
    ("block.params_unit", lambda ws: _set(block(wo(ws, "wo_vo2"), "b3").params, unit="yd"),
     lambda ws: _set(block(wo(ws, "wo_vo2"), "b3").params, unit="m"), ("workout", "wo_vo2", "blocks.b3.params.unit", "error", "Unit must be")),
    ("workout.type", lambda ws: _set(wo(ws, "wo_ga"), type="nope"), lambda ws: _set(wo(ws, "wo_ga"), type="long"),
     ("workout", "wo_ga", "type", "error", "unknown workout type")),
    ("workout.id_unique", lambda ws: _dup(ws, "workouts", "name", 0), None, ("workout", "wo_ga", "id", "error", "used twice")),
    # --- days
    ("day.unknown_workout", lambda ws: _set(entry(ws, "c_q1w2e3"), workout="wo_nope"), None,
     ("calendar", "c_q1w2e3", "workout", "error", "unknown workout")),
    ("day.km", lambda ws: _set(entry(ws, "c_q1w2e3"), km=None), lambda ws: _set(entry(ws, "c_q1w2e3"), km=0.5 + 8),
     ("calendar", "c_q1w2e3", "km", "error", "Total km missing")),
    ("day.override_unknown_block", lambda ws: _cal_override(ws, "c_7f3a9c01", "b9", M.BlockOverride(km=2)),
     lambda ws: _cal_override(ws, "c_7f3a9c01", "b4", M.BlockOverride(note="Easy")),
     ("calendar", "c_7f3a9c01", "overrides.b9", "error", "doesn't have")),
    ("day.override_fits_set_block", lambda ws: _cal_override(ws, "c_7f3a9c01", "b3", M.BlockOverride(km=2)),
     lambda ws: _cal_override(ws, "c_7f3a9c01", "b3", M.BlockOverride(params=M.Params(reps=6))),
     ("calendar", "c_7f3a9c01", "overrides.b3", "error", "is a set: only its set and params")),
    ("day.override_fits_step_block", lambda ws: _cal_override(ws, "c_7f3a9c01", "b1", M.BlockOverride(reps=2)),
     lambda ws: _cal_override(ws, "c_7f3a9c01", "b1", M.BlockOverride(note="x")),
     ("calendar", "c_7f3a9c01", "overrides.b1", "error", "is a step: set, params and reps")),
    ("day.override_fits_repeat_block",
     lambda ws: _cal_override(ws, "c_long", "b4", M.BlockOverride(note="x")),
     lambda ws: _cal_override(ws, "c_long", "b4", M.BlockOverride(reps=4)),
     ("calendar", "c_long", "overrides.b4", "error", "is a repeat: only its reps")),
    ("day.override_values", lambda ws: _cal_override(ws, "c_7f3a9c01", "b1", M.BlockOverride(km=-1)),
     lambda ws: _cal_override(ws, "c_7f3a9c01", "b1", M.BlockOverride(km=1)),
     ("calendar", "c_7f3a9c01", "overrides.b1.km", "error", "above 0")),
    ("day.override_unknown_set", lambda ws: _cal_override(ws, "c_7f3a9c01", "b3", M.BlockOverride(set="set_nope")),
     lambda ws: _cal_override(ws, "c_7f3a9c01", "b3", M.BlockOverride(set="set_vo2_reps", params=M.Params(length=800))),
     ("calendar", "c_7f3a9c01", "overrides.b3.set", "error", "unknown set")),
    ("day.override_unknown_target", lambda ws: _cal_override(ws, "c_7f3a9c01", "b1", M.BlockOverride(target="nope")),
     lambda ws: _cal_override(ws, "c_7f3a9c01", "b1", M.BlockOverride(target="none")),
     ("calendar", "c_7f3a9c01", "overrides.b1.target", "error", "unknown zone")),
    ("day.override_params_on_plain_set", lambda ws: _cal_override(ws, "c_7f3a9c01", "b2", M.BlockOverride(params=M.Params(reps=2))),
     None, ("calendar", "c_7f3a9c01", "overrides.b2.params", "error", "only apply to a pattern")),
    ("day.override_empty", lambda ws: _cal_override(ws, "c_7f3a9c01", "b4", M.BlockOverride()),
     lambda ws: _cal_override(ws, "c_7f3a9c01", "b4", M.BlockOverride(note="x")),
     ("calendar", "c_7f3a9c01", "overrides.b4", "warning", "changes nothing")),
    ("day.override_on_removed_block", lambda ws: _cal_override(ws, "c_7f3a9c01", "b2", M.BlockOverride(set="set_str_4x100")),
     lambda ws: _cal_override(ws, "c_7f3a9c01", "b4", M.BlockOverride(note="x")),
     ("calendar", "c_7f3a9c01", "overrides.b2", "warning", "overridden and removed")),
    ("day.removed_unknown_block", lambda ws: entry(ws, "c_7f3a9c01").removed.append("b9"), None,
     ("calendar", "c_7f3a9c01", "removed", "error", "removed but the workout doesn't have")),
    ("day.removed_twice", lambda ws: entry(ws, "c_7f3a9c01").removed.append("b2"), None,
     ("calendar", "c_7f3a9c01", "removed", "error", "listed twice")),
    ("day.added_after_unknown_block", lambda ws: _set(entry(ws, "c_q1w2e3").added[0], after="b9"),
     lambda ws: _set(entry(ws, "c_q1w2e3").added[0], after=None),
     ("calendar", "c_q1w2e3", "added.d1.after", "error", "goes after block 'b9'")),
    ("day.added_after_earlier_added", lambda ws: _set(entry(ws, "c_q1w2e3").added[0], after="d2"),
     lambda ws: _set(entry(ws, "c_q1w2e3").added[1], after="d1"),
     ("calendar", "c_q1w2e3", "added.d1.after", "error", "goes after block 'd2'")),
    ("day.added_id_clash", lambda ws: _set(entry(ws, "c_q1w2e3").added[0].block, id="b1"), None,
     ("calendar", "c_q1w2e3", "added.b1", "error", "already used")),
    ("day.added_id_prefix", lambda ws: _set(entry(ws, "c_q1w2e3").added[0].block, id="x1"), None,
     ("calendar", "c_q1w2e3", "added.x1", "error", "start with 'd'")),
    ("day.added_block_checked", lambda ws: _set(entry(ws, "c_q1w2e3").added[0].block, set="set_nope"),
     lambda ws: _set(entry(ws, "c_q1w2e3").added[0].block, set="set_hills_6x12"),
     ("calendar", "c_q1w2e3", "added.d1.set", "error", "unknown set")),
    ("day.local_blocks_with_overrides",
     lambda ws: _cal_override(ws, "c_l0c4lb01", "b3", M.BlockOverride(params=M.Params(reps=4))), None,
     ("calendar", "c_l0c4lb01", "local_blocks", "error", "own block order")),
    ("day.local_blocks_checked", lambda ws: _set(entry(ws, "c_l0c4lb01").local_blocks[2], set="set_nope"), None,
     ("calendar", "c_l0c4lb01", "local_blocks.b2.set", "error", "unknown set")),
    ("day.local_blocks_structure", lambda ws: entry(ws, "c_l0c4lb01").local_blocks.append(step("d9", type="Run", ends="Fill")), None,
     ("calendar", "c_l0c4lb01", "local_blocks", "error", "at most two Fill")),
    ("day.second_main_set_after_edit",
     lambda ws: entry(ws, "c_7f3a9c01").added.append(M.AddedBlock(after="b1", block=M.Block(id="d9", kind="set", set="set_hills_6x12", main=True))),
     lambda ws: entry(ws, "c_7f3a9c01").added.append(M.AddedBlock(after="b1", block=M.Block(id="d9", kind="set", set="set_hills_6x12"))),
     ("calendar", "c_7f3a9c01", "blocks", "error", "at most one set block")),
    ("day.strength_key", lambda ws: _set(entry(ws, "c_7f3a9c01"), strength="Z"), lambda ws: _set(entry(ws, "c_7f3a9c01"), strength="A"),
     ("calendar", "c_7f3a9c01", "strength", "warning", "strength key 'Z' not on the Strength tab")),
    ("day.date", lambda ws: _set(entry(ws, "c_q1w2e3"), date="2026-13-01"), None,
     ("calendar", "c_q1w2e3", "date", "error", "invalid date")),
    ("day.sport_matches_workout", lambda ws: _set(entry(ws, "c_q1w2e3"), sport="rowing"), lambda ws: _set(entry(ws, "c_q1w2e3"), sport="run"),
     ("calendar", "c_q1w2e3", "workout", "error", "is for run, not rowing")),
    ("day.from_plan_instance", lambda ws: _set(entry(ws, "c_7f3a9c01").from_plan, instance="pi_zz"), None,
     ("calendar", "c_7f3a9c01", "from_plan", "error", "plan instance 'pi_zz'")),
    ("day.from_plan_plan", lambda ws: _set(entry(ws, "c_7f3a9c01").from_plan, plan="plan_zz"), None,
     ("calendar", "c_7f3a9c01", "from_plan", "error", "plan 'plan_zz'")),
    ("day.id_unique", lambda ws: _set(entry(ws, "c_q1w2e3"), id="c_7f3a9c01"), None,
     ("calendar", "c_7f3a9c01", "id", "error", "used twice")),
    ("day.fill_minimum", lambda ws: _set(entry(ws, "c_7f3a9c01"), km=3), lambda ws: _set(entry(ws, "c_7f3a9c01"), km=9),
     ("calendar", "c_7f3a9c01", None, "error", "use at least")),
    ("day.pattern_needs_length", lambda ws: _set(block(wo(ws, "wo_vo2"), "b3"), params=None), None,
     ("calendar", "c_7f3a9c01", None, "error", "enter a Length")),
    ("day.extras_in_name_pattern", lambda ws: _set(wo(ws, "wo_ga"), name_pattern="GA {km}"), None,
     ("calendar", "c_q1w2e3", None, "error", "add {extras} to the name pattern")),
    ("day.name_collision",
     lambda ws: (ws.workouts.append(M.Workout(id="wo_ga2", name="GA again", sport="run", type="ga", name_pattern="GA{extras} · {km} km",
                                              blocks=[step("b1", type="Run", ends="Fill", target="easy")])),
                 new_entry(ws, "wo_ga2", 8, "2026-11-27"), new_entry(ws, "wo_ga", 8, "2026-11-28")),
     lambda ws: (new_entry(ws, "wo_ga", 8, "2026-11-27"), new_entry(ws, "wo_ga", 8, "2026-11-28")),
     ("calendar", None, None, "error", "Two different workouts are both named")),
    ("day.halfway_in_sets", lambda ws: _set(entry(ws, "c_7f3a9c01"), halfway=True, km=11.4), lambda ws: _set(entry(ws, "c_7f3a9c01"), halfway=False),
     ("calendar", "c_7f3a9c01", "halfway", "warning", "nothing to split")),
    # D-W198: the workout's default (halfway on) gives no warning when the half falls in the sets; asking on the day does
    ("day.halfway_default_in_sets_is_quiet", lambda ws: (_set(wo(ws, "wo_vo2"), halfway=False), _set(entry(ws, "c_7f3a9c01"), halfway=True, km=11.4)),
     lambda ws: (_set(wo(ws, "wo_vo2"), halfway=True), _set(entry(ws, "c_7f3a9c01"), halfway=None, km=11.4)),
     ("calendar", "c_7f3a9c01", "halfway", "warning", "nothing to split")),
    ("day.halfway_on_progression", lambda ws: new_entry(ws, "wo_long_prog", 16, "2026-12-27", halfway=True),
     lambda ws: new_entry(ws, "wo_long_prog", 16, "2026-12-27", halfway=False),
     ("calendar", None, "halfway", "warning", "no halfway split on a progression")),
    ("day.vo2_recovery_warning", lambda ws: _cal_override(ws, "c_7f3a9c01", "b3", M.BlockOverride(params=M.Params(recovery_pct=95))),
     lambda ws: _cal_override(ws, "c_7f3a9c01", "b3", M.BlockOverride(params=M.Params(recovery_pct=90))),
     ("calendar", "c_7f3a9c01", None, "warning", "VO2 recovery 95%")),
    ("day.name_length", _long_name, lambda ws: _set(wo(ws, "wo_ga"), name_pattern="G" * 10 + "{extras} {km}"),
     ("calendar", "c_q1w2e3", None, "warning", "name longer than 60 characters")),
    ("day.frozen_is_skipped", lambda ws: _set(entry(ws, "c_3k9x2m"), workout="wo_nope", frozen=False),
     lambda ws: _set(entry(ws, "c_3k9x2m"), workout="wo_nope"), ("calendar", "c_3k9x2m", "workout", "error", "unknown workout")),
    # --- plans
    ("plan.unknown_workout", lambda ws: _set(plan_day(ws, 1, "Tue"), workout="wo_nope"), None,
     ("plan", "plan_10k_4w", "days.pd_w1tue.workout", "error", "unknown workout")),
    ("plan.day_out_of_range", lambda ws: _set(plan_day(ws, 1, "Tue"), week=5), lambda ws: _set(plan_day(ws, 1, "Tue"), week=4),
     ("plan", "plan_10k_4w", "days.pd_w1tue.week", "error", "outside the plan's 4 weeks")),
    ("plan.weekday", lambda ws: _set(plan_day(ws, 1, "Tue"), weekday="Xyz"), None,
     ("plan", "plan_10k_4w", "days.pd_w1tue.weekday", "error", "unknown weekday")),
    ("plan.day_id_unique", lambda ws: ws.plans[0].days.append(copy.deepcopy(plan_day(ws, 1, "Tue"))), None,
     ("plan", "plan_10k_4w", "days.pd_w1tue.id", "error", "is used twice")),
    ("plan.one_final_race", lambda ws: _set(plan_day(ws, 1, "Tue"), race="final"),
     lambda ws: _set(plan_day(ws, 1, "Tue"), race="tune_up"),
     ("plan", "plan_10k_4w", "days.pd_w4sun.race", "error", "at most one final race")),
    ("plan.race_kind", lambda ws: _set(plan_day(ws, 1, "Tue"), race=True), lambda ws: _set(plan_day(ws, 1, "Tue"), race=None),
     ("plan", "plan_10k_4w", "days.pd_w1tue.race", "error", "race must be final or tune_up")),
    ("plan.race_anchor_needs_a_final_race", lambda ws: _set(plan_day(ws, 4, "Sun"), race="tune_up"),
     lambda ws: (_set(plan_day(ws, 4, "Sun"), race="tune_up"), _set(ws.plans[0], anchor="start")),
     ("plan", "plan_10k_4w", "anchor", "error", "needs a final race")),
    ("plan.day_override_unknown_block", lambda ws: plan_day(ws, 1, "Tue").overrides.update({"b9": M.BlockOverride(km=2)}), None,
     ("plan", "plan_10k_4w", "days.pd_w1tue.overrides.b9", "error", "doesn't have")),
    ("plan.day_added_unknown_after", lambda ws: _set(plan_day(ws, 1, "Thu").added[0], after="b9"), None,
     ("plan", "plan_10k_4w", "days.pd_w1thu.added.d1.after", "error", "goes after block 'b9'")),
    ("plan.day_strength_key", lambda ws: _set(plan_day(ws, 1, "Thu"), strength="Z"), None,
     ("plan", "plan_10k_4w", "days.pd_w1thu.strength", "warning", "strength key 'Z'")),
    ("plan.day_km", lambda ws: _set(plan_day(ws, 1, "Thu"), km=0), lambda ws: _set(plan_day(ws, 1, "Thu"), km=8),
     ("plan", "plan_10k_4w", "days.pd_w1thu.km", "error", "Total km missing")),
    ("plan.week_labels", lambda ws: ws.plans[0].week_labels.append("extra"), None,
     ("plan", "plan_10k_4w", "week_labels", "warning", "5 week labels for 4 weeks")),
    ("plan.sport_matches_workouts", lambda ws: _set(ws.plans[0], sport="rowing"), lambda ws: _set(ws.plans[0], sport="run"),
     ("plan", "plan_10k_4w", "days.pd_w1tue.workout", "error", "is for run, the plan for rowing")),
    ("plan.anchor_value", lambda ws: _set(ws.plans[0], anchor="middle"), lambda ws: _set(ws.plans[0], anchor="start"),
     ("plan", "plan_10k_4w", "anchor", "error", "race or start")),
    ("plan.id_unique", lambda ws: _dup(ws, "plans", "name", 0), None, ("plan", "plan_10k_4w", "id", "error", "used twice")),
    # --- instances, week labels, strength phases
    ("instance.plan", lambda ws: _set(ws.plan_instances[0], plan="plan_zz"), None,
     ("instance", "pi_01", "plan", "error", "doesn't exist")),
    ("instance.day_shift", lambda ws: _set(ws.plan_instances[0], day_shift=4), lambda ws: _set(ws.plan_instances[0], day_shift=3),
     ("instance", "pi_01", "day_shift", "error", "between -3 and 3")),
    ("instance.move_to_date", lambda ws: _set(ws.plan_instances[0].overrides[1], date=None), None,
     ("instance", "pi_01", "overrides.1.date", "error", "needs a date")),
    ("instance.anchor_date", lambda ws: _set(ws.plan_instances[0], anchor_date="soon"), None,
     ("instance", "pi_01", "anchor_date", "error", "YYYY-MM-DD")),
    ("instance.anchor_value", lambda ws: _set(ws.plan_instances[0], anchor="end"),
     lambda ws: _set(ws.plan_instances[0], anchor="start"),
     ("instance", "pi_01", "anchor", "error", "race or start")),
    ("instance.race_anchor_needs_a_final_race", lambda ws: _set(plan_day(ws, 4, "Sun"), race="tune_up"),
     lambda ws: (_set(plan_day(ws, 4, "Sun"), race="tune_up"), _set(ws.plan_instances[0], anchor="start")),
     ("instance", "pi_01", "anchor", "error", "no single final race")),
    ("week.monday", lambda ws: _set(ws.calendar_weeks[0], week_start="2026-11-24"), None,
     ("week", "2026-11-24", "week_start", "error", "isn't a Monday")),
    ("strength.key_unique", lambda ws: ws.strength_phases.append(copy.deepcopy(ws.strength_phases[0])), None,
     ("strength", "A", "key", "error", "listed twice")),
]


@pytest.fixture(autouse=True)
def rowing_module():
    """A stand-in second sport module, a run under another key, so that cross-sport rules meet nothing of a real sport."""
    class Rowing(RunSport):
        key = "rowing"
    sports._load()
    sports._MODULES["rowing"] = Rowing()
    yield
    sports._MODULES.pop("rowing", None)


def _ws_for_rule(name):
    ws = base_ws()
    if name == "day.override_fits_repeat_block":      # a calendar day on the workout that has a repeat block
        new_entry(ws, "wo_long_prog", 16, "2026-12-27", halfway=False).id = "c_long"
    return ws


@pytest.mark.parametrize("name,bad,ok,expect", RULES, ids=[r[0] for r in RULES])
def test_rule_positive(name, bad, ok, expect):
    ws = _ws_for_rule(name)
    kind, id_, field, sev, text = expect
    assert not hit(issues_of(ws), kind, id_, field, None, text), "the issue is already there before the change"
    bad(ws)
    found = hit(issues_of(ws), kind, id_, field, sev, text)
    assert found, f"{name}: expected {sev} {kind}/{id_}/{field} with {text!r}; got " + "; ".join(
        f"{i.severity} {i.where.kind}/{i.where.id}/{i.where.field}: {i.message}" for i in issues_of(ws))


@pytest.mark.parametrize("name,bad,ok,expect", [r for r in RULES if r[2] is not None], ids=[r[0] for r in RULES if r[2] is not None])
def test_rule_negative_boundary(name, bad, ok, expect):
    ws = _ws_for_rule(name)
    kind, id_, field, sev, text = expect
    ok(ws)
    assert not hit(issues_of(ws), kind, id_, field, None, text), f"{name}: the valid variant still raises the issue"


def test_every_rule_name_is_unique_and_every_where_kind_is_known():
    names = [r[0] for r in RULES]
    assert len(names) == len(set(names))
    kinds = {r[3][0] for r in RULES}
    assert kinds <= {"settings", "profile", "zone", "type", "set", "workout", "plan", "calendar", "instance", "week", "strength"}
    assert len(RULES) >= 100


# ----------------------------------------------------------------------------- the sample season is clean
@pytest.fixture(scope="module")
def lw():
    """The sample season (tests/README.md#the-sample-season)."""
    from types import SimpleNamespace
    from conftest import sample_workspace
    return SimpleNamespace(workspace=sample_workspace())


def test_the_sample_season_has_no_warning(lw):
    """The reference listing (check.txt) has no warning; the engine warns about nothing on the season and the validator
    reports nothing either."""
    listing = (G.REFERENCE / "check.txt").read_text(encoding="utf-8")
    assert "warning" not in listing.lower()
    eng = Engine(lw.workspace)
    days = [eng.resolve_day(e) for e in lw.workspace.calendar]       # raises EngineError on any error
    assert eng.build(days)[3] == []
    assert len(days) == SAMPLE_DAYS
    assert V.validate(lw.workspace) == []


def test_the_sample_season_every_day_is_built_by_the_validator(lw):
    v = V.Validator(lw.workspace)
    built = [v.check_day(e, "calendar", e.id, e.date) for e in lw.workspace.calendar]
    assert v.issues == [] and all(b is not None for b in built) and len(built) == SAMPLE_DAYS


def test_the_validator_gives_the_engine_message_for_a_broken_day(lw):
    """Breaking the season in memory gives the engine's own errors, one per broken day."""
    ws = copy.deepcopy(lw.workspace)
    e0, e1 = [e for e in ws.calendar if not e.frozen][:2]       # frozen days are checked as their snapshot
    e0.km = 1.0                                           # too short for its fills
    e1.overrides["nope"] = M.BlockOverride(km=2)          # a block the workout doesn't have
    issues = V.validate(ws)
    eng = Engine(ws)
    with pytest.raises(EngineError) as short:
        eng.resolve_day(e0)
    assert [i.message for i in hit(issues, "calendar", e0.id, None, "error")] == [f"{e0.date}: {short.value}"]
    with pytest.raises(EngineError) as unknown:
        eng.resolve_day(e1)
    assert f"{e1.date}: {unknown.value}" in [i.message for i in hit(issues, "calendar", e1.id, None, "error")]
    assert len(errors := V.errors_of(issues)) == 2, errors


def test_engine_warnings_are_reproduced_as_warnings():
    ws = base_ws()
    _set(entry(ws, "c_7f3a9c01"), halfway=True, km=11.4)
    new_entry(ws, "wo_long_prog", 16, "2026-12-27", halfway=True)
    _long_name(ws)
    _cal_override(ws, "c_7f3a9c01", "b3", M.BlockOverride(params=M.Params(recovery_pct=95)))
    eng = Engine(ws)
    expected = set()
    days = []
    for e in ws.calendar:
        if e.frozen:
            continue
        d = eng.resolve_day(e)
        days.append(d)
        expected |= {f"{e.date}: {w}" for w in d.warnings}
    expected |= set(eng.build(sorted(days, key=lambda d: d.date))[3])
    got = {i.message for i in issues_of(ws) if i.severity == "warning" and i.where.kind == "calendar"}
    assert got == expected and len(expected) == 4, (got, expected)


# ----------------------------------------------------------------------------- strictness, quietness, purity
ENGINE_REFUSES = ["day.unknown_workout", "day.override_unknown_block", "day.removed_unknown_block", "day.added_after_unknown_block",
                  "day.override_fits_set_block", "day.override_fits_step_block", "day.fill_minimum", "day.pattern_needs_length",
                  "day.extras_in_name_pattern", "day.km"]


@pytest.mark.parametrize("name", ENGINE_REFUSES)
def test_validator_is_at_least_as_strict_as_the_engine(name):
    rule = next(r for r in RULES if r[0] == name)
    ws = base_ws()
    rule[1](ws)
    e = next(x for x in ws.calendar if x.id == rule[3][1])
    refused = False
    try:
        Engine(ws).payload(Engine(ws).resolve_day(e))
    except (EngineError, TypeError):
        refused = True
    assert refused, "the engine should refuse this day"
    assert hit(issues_of(ws), "calendar", e.id, None, "error")


def test_days_on_a_broken_workout_are_not_repeated():
    ws = base_ws()
    wo(ws, "wo_vo2").blocks.append(step("b9", type="Run", ends="Fill"))        # three fills
    issues = issues_of(ws)
    assert len(hit(issues, "workout", "wo_vo2", None, "error")) == 1
    assert not hit(issues, "calendar", None, None, "error")


def test_days_on_a_broken_zone_and_set_are_not_repeated():
    ws = base_ws()
    aset(ws, "set_str_4x100").segments[0].recovery.target = "nope"
    tgt(ws, "ga_cap").hr = M.HrSpec(basis="max", low_pct=None, high_pct=40)
    issues = issues_of(ws)
    assert hit(issues, "set", "set_str_4x100", None, "error") and hit(issues, "zone", "ga_cap", None, "error")
    assert not hit(issues, "calendar", None, None, "error")


def test_a_workout_with_an_error_does_not_hide_days_with_their_own_blocks():
    ws = base_ws()
    wo(ws, "wo_vo2").blocks.append(step("b9", type="Run", ends="Fill"))
    entry(ws, "c_l0c4lb01").local_blocks[1].set = "set_nope"
    issues = issues_of(ws)
    assert hit(issues, "calendar", "c_l0c4lb01", "local_blocks.b3.set", "error", "unknown set") or \
        hit(issues, "calendar", "c_l0c4lb01", "local_blocks", "error", "unknown set")


def test_two_runs_with_one_name_and_one_payload_are_fine():
    ws = base_ws()
    new_entry(ws, "wo_ga", 8, "2026-11-27")
    new_entry(ws, "wo_ga", 8, "2026-11-28")
    assert issues_of(ws) == []


def test_frozen_entries_keep_only_their_own_checks():
    ws = base_ws()
    e = entry(ws, "c_3k9x2m")
    e.workout, e.km = "wo_nope", None
    assert issues_of(ws) == []                     # frozen: never rebuilt
    e.date = "nope"
    assert hit(issues_of(ws), "calendar", e.id, "date", "error")


def test_issue_shape_and_json():
    ws = base_ws()
    _set(entry(ws, "c_7f3a9c01"), strength="Z")
    _set(tgt(ws, "lt").hr, low_pct=95)
    issues = issues_of(ws)
    assert issues and all(isinstance(i, M.Issue) and i.severity in ("error", "warning") for i in issues)
    d = V.issues_to_dicts(issues)
    json.dumps(d)
    # QoL-17: a coded message adds its code and params (language-and-units.md#api-messages)
    assert all(set(x) == {"severity", "where", "message", "code", "params"} and set(x["where"]) == {"kind", "id", "field"}
               for x in d)
    assert {x["where"]["kind"] for x in d} <= {"settings", "profile", "zone", "type", "set", "workout", "plan", "calendar",
                                               "instance", "week", "strength"}
    assert V.has_errors(issues) and not V.has_errors([i for i in issues if i.severity == "warning"])


def test_validate_workout_and_day_helpers():
    ws = base_ws()
    draft = copy.deepcopy(wo(ws, "wo_vo2"))
    draft.blocks.append(step("b9", type="Run", ends="Fill"))
    assert V.validate_workout(ws, wo(ws, "wo_vo2")) == []
    assert hit(V.validate_workout(ws, draft), "workout", "wo_vo2", "blocks", "error", "at most two Fill")
    e = entry(ws, "c_7f3a9c01")
    assert V.validate_day(ws, e) == []
    e.km = 3
    assert hit(V.validate_day(ws, e), "calendar", e.id, None, "error", "use at least")


@pytest.mark.parametrize("breaker", [
    lambda ws: setattr(wo(ws, "wo_vo2").blocks[0], "kind", "weird"),
    lambda ws: setattr(wo(ws, "wo_vo2").blocks[0], "ends", None),
    lambda ws: setattr(aset(ws, "set_ladder").segments[0], "length", None),
    lambda ws: setattr(aset(ws, "set_ladder").segments[1], "reps", None),
    lambda ws: setattr(wo(ws, "wo_long_prog").blocks[2], "blocks", None),
    lambda ws: setattr(entry(ws, "c_7f3a9c01"), "km", "far"),
    lambda ws: setattr(tgt(ws, "lt").pace.centre, "pct", None),
    lambda ws: setattr(tgt(ws, "tempo_hm").pace.centre, "pct", None),
    lambda ws: setattr(ws.profile.run, "paces", {"easy": None}),
    lambda ws: setattr(ws.settings, "default_pace", None),
    lambda ws: setattr(ws.plans[0], "weeks", 0),
    lambda ws: setattr(entry(ws, "c_z9y8x7"), "overrides", {"b2": M.BlockOverride(set=None, params=M.Params(length=-1))}),
], ids=[f"junk{i}" for i in range(12)])
def test_validate_never_raises_and_never_reports_an_internal_failure(breaker):
    ws = base_ws()
    breaker(ws)
    issues = issues_of(ws)
    assert not [i for i in issues if "internal:" in i.message], [i.message for i in issues if "internal:" in i.message]


def test_validate_does_not_change_the_workspace(lw):
    for ws in (base_ws(), copy.deepcopy(lw.workspace)):
        before = json.dumps(M.dump_workspace(ws), sort_keys=True)
        V.validate(ws)
        assert json.dumps(M.dump_workspace(ws), sort_keys=True) == before
    bad = base_ws()
    RULES[0][1](bad)
    entry(bad, "c_7f3a9c01").overrides["b9"] = M.BlockOverride(km=2)
    entry(bad, "c_7f3a9c01").removed.append("b2")
    before = json.dumps(M.dump_workspace(bad), sort_keys=True)
    V.validate(bad)
    assert json.dumps(M.dump_workspace(bad), sort_keys=True) == before


def test_validate_is_fast_on_the_private_plan(lw):
    import time
    t = time.time()
    V.validate(lw.workspace)
    assert time.time() - t < 10


# --- purity (CONTRIBUTING.md#house-rules): tests/test_engine_purity.py


def test_doubles_are_valid_on_the_calendar_and_in_plans():
    """WP10c (D-W188): the "one workout per day per sport" rule is gone: two sessions of one sport on a date, and two
    days of one sport on one week and weekday of a plan, raise nothing (they were the rules day.one_per_day and
    plan.one_workout_per_day)."""
    ws = _ws_for_rule("day.one_per_day")
    new_entry(ws, "wo_ga", 8, "2026-11-25")
    ws.plans[0].days.append(dataclasses.replace(plan_day(ws, 1, "Tue"), id="pd_dup1", slot="pm"))
    texts = " | ".join(i.message for i in issues_of(ws))
    assert "per day" not in texts and "on one day" not in texts, texts
