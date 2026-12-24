"""WP1: block-model features the legacy workbook can't express (docs/data-model.md#blocks, D-W24…D-W31), on the WPD
sample workspace (tests/fixtures/workspace_wpd.json) and small workouts built here."""
import json
from pathlib import Path

import pytest

from alex import model as M
from alex.engine import Engine, EngineError, repeat_depth
from alex.sports import get_sport
from conftest import wpd_data  # noqa: E402
from test_model_roundtrip import v2_file  # noqa: E402
from alex.engine import pattern_defaults  # noqa: E402

WPD = Path(__file__).resolve().parent / "fixtures" / "workspace_wpd.json"


@pytest.fixture
def ws():
    return M.load_workspace(json.loads(WPD.read_text(encoding="utf-8")))


def B(**kw):
    if "params" in kw and isinstance(kw["params"], dict):
        kw["params"] = M.Params(**kw["params"])
    if "blocks" in kw:
        kw["blocks"] = [b if isinstance(b, M.Block) else B(**b) for b in kw["blocks"]]
    return M.Block(**kw)


def add_workout(ws, wid, blocks, pattern="X{extras} · {km} km", type_="ga", halfway=False):
    w = M.Workout(id=wid, name=wid, sport="run", type=type_, name_pattern=pattern, description="",
                  fill_min_km=None, halfway=halfway, blocks=[b if isinstance(b, M.Block) else B(**b) for b in blocks])
    ws.workouts.append(w)
    return w


def day(workout, km, **kw):
    for k in ("overrides",):
        if k in kw:
            kw[k] = {bid: M.BlockOverride(**{f: (M.Params(**v) if f == "params" else v) for f, v in ov.items()})
                     for bid, ov in kw[k].items()}
    if "added" in kw:
        kw["added"] = [M.AddedBlock(after=a, block=b if isinstance(b, M.Block) else B(**b)) for a, b in kw["added"]]
    if "local_blocks" in kw:
        kw["local_blocks"] = [b if isinstance(b, M.Block) else B(**b) for b in kw["local_blocks"]]
    return M.CalendarEntry(id="c_test01", date="2026-12-01", workout=workout, km=km, **kw)


def build(ws, d):
    eng = Engine(ws)
    rd = eng.resolve_day(d)
    payload, version, summary = eng.payload(rd)
    return rd, payload, summary


def top(payload):
    return payload["workoutSegments"][0]["workoutSteps"]


def shape(steps):
    """Compact structure: 'S' for a step (with its target kind), ('R', n, [...]) for a repeat group."""
    out = []
    for s in steps:
        if s["type"] == "RepeatGroupDTO":
            out.append(("R", s["numberOfIterations"], shape(s["workoutSteps"])))
        else:
            out.append(s["targetType"]["workoutTargetTypeKey"])
    return out


WU = dict(id="b1", kind="step", type="Warm-up", ends="Fill", target="ga_cap")
CD = dict(id="b9", kind="step", type="Cool-down", ends="Fill", target="rec_cap")


# ----------------------------------------------------------------------------- several set blocks, any order
def test_several_set_blocks_of_any_kind_in_any_order(ws):
    add_workout(ws, "wo_multi", [WU, dict(id="b2", kind="set", set="set_hills_6x12"),
                                 dict(id="b3", kind="set", set="set_vo2_reps", params={"reps": 4, "length": 400}, main=True),
                                 dict(id="b4", kind="set", set="set_str_4x100"),
                                 dict(id="b5", kind="set", set="set_str_4x100"), CD],
                pattern="Multi {main}{extras} · {km} km")
    rd, p, summary = build(ws, day("wo_multi", 12))
    assert rd.name == "ALEX · Multi 4×400 m · 12 km" and not rd.edited
    assert [u.kind for u in rd.uses] == ["Hill sprints", "VO2max", "Strides", "Strides"]
    assert shape(top(p)) == ["heart.rate.zone", ("R", 6, ["no.target"]), ("R", 4, ["pace.zone", "no.target"]),
                             ("R", 4, ["no.target", "no.target"]), ("R", 4, ["no.target", "no.target"]), "heart.rate.zone"]
    assert rd.type_key == "ga_speed"                      # the day has speed sets: GA -> GA + speed
    assert summary.index("6 × [Interval 0:12]") < summary.index("4 × [Interval 400 m")


def test_main_set_can_be_anywhere(ws):
    add_workout(ws, "wo_main_first", [dict(id="b3", kind="set", set="set_vo2_reps", params={"reps": 3, "length": 1000}, main=True),
                                      dict(id="b4", kind="step", type="Run", ends="Fill")], pattern="{main} then easy · {km} km")
    rd, p, _ = build(ws, day("wo_main_first", 8))
    assert rd.name == "ALEX · 3×1000 m then easy · 8 km"
    assert shape(top(p))[0] == ("R", 3, ["pace.zone", "no.target"])


# ----------------------------------------------------------------------------- repeat groups (no nesting, D-W36)
def test_repeat_block_encodes_as_one_repeat_group(ws):
    rd, p, summary = build(ws, day("wo_long_prog", 16, halfway=False))
    steps = top(p)
    reps = [s for s in steps if s["type"] == "RepeatGroupDTO"]       # the progression expands into several steps
    assert len(reps) == 1
    rep = reps[0]
    assert shape([rep]) == [("R", 3, ["pace.zone", "no.target"])]
    assert rep["skipLastRestStep"] is True
    assert all(s["type"] != "RepeatGroupDTO" for s in rep["workoutSteps"])
    orders = []

    def walk(ss):
        for s in ss:
            orders.append(s["stepOrder"])
            walk(s.get("workoutSteps", []))
    walk(steps)
    assert orders == list(range(1, len(orders) + 1))
    assert "3 × [Run 1:00 @ 4:40-5:00/km, Jog until lap] (none after the last)" in summary
    # fixed km: warm-up 2 + run 1:00 at LT (4:50) x 3 + jog lap 0.2 x (3-1) + run 1 km; fills share 1 : 0.5
    fixed = 2 + 60 / 290 * 3 + 0.2 * 2 + 1
    (_, f1), (_, f2) = rd.fills
    assert f1 == 8.0 and f2 == pytest.approx(16 - fixed - 8.0)


def test_skip_last_falls_back_when_the_last_block_is_not_a_rest(ws):
    add_workout(ws, "wo_fb", [dict(id="b1", kind="step", type="Run", ends="Fill"),
                              dict(id="b2", kind="repeat", reps=3, skip_last=True, blocks=[
                                  dict(id="b3", kind="step", type="Run", ends="Distance", km=1, target="lt"),
                                  dict(id="b4", kind="step", type="Interval", ends="Time", time="0:30", target="none")])])
    rd, p, summary = build(ws, day("wo_fb", 10))
    assert shape(top(p)) == ["heart.rate.zone", ("R", 2, ["pace.zone", "no.target"]), "pace.zone"]
    assert "3 × [Run 1.0 km @ 4:40-5:00/km, Interval 0:30] (none after the last)" in summary


def sent_km(steps):
    """What the watch runs, repeat by repeat (every step here ends by distance)."""
    out = 0.0
    for st in steps:
        if st["type"] == "RepeatGroupDTO":
            each = [sent_km([c]) for c in st["workoutSteps"]]
            out += sum(each) * st["numberOfIterations"] - (each[-1] if st.get("skipLastRestStep") else 0)
        else:
            out += st["endConditionValue"] / 1000
    return out


@pytest.mark.parametrize("reps", [1, 2, 4])
@pytest.mark.parametrize("skip_last", [True, False])
@pytest.mark.parametrize("segments, one_km, last_km", [
    ([(1, 1, 0.4)], 1.4, 0.4),                          # rep + recovery: only the recovery is left out
    ([(1, 1, 0.4), (1, 0.6, 0.2)], 2.2, 0.2),           # several steps: the last one
    ([(1, 1, None)], 1.0, 1.0),                         # one step: the whole set
])
def test_the_fill_counts_a_repeat_that_ends_with_a_set_as_it_is_sent(ws, reps, skip_last, segments, one_km, last_km):
    """D-W432: "none after the last" leaves out the set's last step, not the whole set, so the run is the km asked for."""
    ws.sets.append(M.Set(id="set_q", name="Q", sport="run", kind="VO2max", segments=[
        M.Segment(reps=r, length=km, unit="km", target="vo2",
                  recovery=M.Recovery(by="Distance", km=rec, target="jog") if rec else None) for r, km, rec in segments]))
    add_workout(ws, "wo_q", [
        dict(id="b1", kind="repeat", reps=reps, skip_last=skip_last, blocks=[
            dict(id="b2", kind="step", type="Run", ends="Distance", km=1), dict(id="b3", kind="set", set="set_q")]),
        dict(id="b4", kind="step", type="Run", ends="Fill")])
    rd, p, _summary = build(ws, day("wo_q", 20))
    (_, fill), = rd.fills
    assert fill == pytest.approx(20 - reps * (1 + one_km) + (last_km if skip_last else 0))
    assert sent_km(top(p)) == pytest.approx(20)


def test_nested_repeats_are_refused(ws):
    # D-W36 (Oct 22, 2026): no nesting, so Garmin Connect's web and app editors can still edit every workout.
    assert get_sport("run").max_repeat_depth() == 1
    vo2 = dict(id="b4", kind="set", set="set_vo2_reps", params={"reps": 3, "length": 400})
    add_workout(ws, "wo_ok", [dict(id="b1", kind="step", type="Run", ends="Fill"), vo2])
    rd, p, _ = build(ws, day("wo_ok", 10))
    assert repeat_depth(rd.nodes) == 1 and shape(top(p))[1] == ("R", 3, ["pace.zone", "no.target"])
    add_workout(ws, "wo_set_in_repeat", [dict(id="b1", kind="step", type="Run", ends="Fill"),
                                         dict(id="b2", kind="repeat", reps=2, blocks=[vo2])])
    with pytest.raises(EngineError, match="at most 1 allowed"):
        Engine(ws).resolve_day(day("wo_set_in_repeat", 10))
    add_workout(ws, "wo_repeat_in_repeat", [dict(id="b1", kind="step", type="Run", ends="Fill"),
                                            dict(id="b2", kind="repeat", reps=2, blocks=[
                                                dict(id="b3", kind="repeat", reps=2, blocks=[
                                                    dict(id="b5", kind="step", type="Run", ends="Distance", km=1)])])])
    with pytest.raises(EngineError, match="at most 1 allowed"):
        Engine(ws).resolve_day(day("wo_repeat_in_repeat", 10))


def test_fill_inside_a_repeat_is_refused(ws):
    add_workout(ws, "wo_badfill", [dict(id="b1", kind="repeat", reps=2, blocks=[dict(id="b2", kind="step", type="Run", ends="Fill")])])
    with pytest.raises(EngineError, match="Fill step can't be inside a repeat"):
        Engine(ws).resolve_day(day("wo_badfill", 10))


# ----------------------------------------------------------------------------- day overrides, removed, added
def test_params_override_merges_and_set_swap_stands_alone(ws):
    rd, _, _ = build(ws, day("wo_vo2", 13, overrides={"b3": {"params": {"reps": 6}}}))
    assert rd.name == "ALEX · VO2 6×1000 m · 13 km"
    rd, _, _ = build(ws, day("wo_vo2", 11, overrides={"b3": {"set": "set_vo2_reps", "params": {"length": 800}}}))
    assert rd.name == "ALEX · VO2 800 m · 11 km"               # swap: reps fall back to 1, not the block's 5
    rd, _, _ = build(ws, day("wo_vo2", 11, overrides={"b2": {"set": "set_strides", "params": {"reps": 6, "length": 100}}}))
    assert rd.name == "ALEX · VO2 5×1000 m + 6 strides · 11 km" and not rd.edited


def test_sample_entry_with_override_and_removed_block(ws):
    entry = next(e for e in ws.calendar if e.id == "c_7f3a9c01")
    rd, p, summary = build(ws, entry)
    assert rd.name == entry.garmin.pushed_snapshot.name == "ALEX · VO2 5×1000 m (65% rec) (no strides) · 11 km"
    assert "Stride" not in summary and "Jog 2:50" in summary   # 65% of 4:25 x 1 km = 172 s -> 170 s


def test_added_blocks_keep_their_order_after_the_same_block(ws):
    entry = next(e for e in ws.calendar if e.id == "c_q1w2e3")
    rd, p, summary = build(ws, entry)
    assert rd.name == "ALEX · GA + 6×12s hills + 4 strides · 8 km ½"
    assert [u.set_id for u in rd.uses] == ["set_hills_6x12", "set_str_4x100"]
    rd, p, _ = build(ws, day("wo_ga", 8, added=[(None, dict(id="d1", kind="set", set="set_str_4x100"))]))
    assert shape(top(p))[0] == ("R", 4, ["no.target", "no.target"])     # after: null = first


# ----------------------------------------------------------------------------- local blocks, " (edited)"
def test_local_blocks_own_order(ws):
    entry = next(e for e in ws.calendar if e.id == "c_l0c4lb01")
    rd, p, summary = build(ws, entry)
    assert rd.edited and rd.name == "ALEX · VO2 5×1000 m (edited) · 12 km"
    assert summary.index("5 × [Interval 1.0 km") < summary.index("4 × [Stride") < summary.index("Run 1.0 km")
    # library edits to blocks no longer reach the day; the name pattern still does
    vo2 = next(w for w in ws.workouts if w.id == "wo_vo2")
    vo2.blocks[0].note = "Changed in the library"
    vo2.name_pattern = "Intervals {main}{extras} · {km} km"
    rd2, p2, _ = build(ws, entry)
    assert rd2.name == "ALEX · Intervals 5×1000 m (edited) · 12 km"
    assert top(p2)[0]["description"] == "Easy warm-up"
    # a local copy without the strides block names it like a removed one
    local = [b for b in entry.local_blocks if b.id != "b2"]
    rd3, _, _ = build(ws, day("wo_vo2", 12, local_blocks=local))
    assert rd3.name == "ALEX · Intervals 5×1000 m (no strides) (edited) · 12 km"


def test_edited_suffix_rules(ws):
    assert not build(ws, day("wo_vo2", 11, removed=["b2"]))[0].edited                       # set changes: extras only
    assert build(ws, day("wo_ga", 10, overrides={"b1": {"target": "easy"}}))[0].name == "ALEX · GA (edited) · 10 km"
    rd = build(ws, day("wo_ga", 10, added=[("b1", dict(id="d1", kind="step", type="Run", ends="Distance", km=1))]))[0]
    assert rd.name == "ALEX · GA (edited) · 10 km"
    rd = build(ws, day("wo_vo2", 11, removed=["b3"]))[0]                                    # removed main set
    assert rd.edited and rd.main_name == "" and rd.name.endswith(" (edited) · 11 km")
    with pytest.raises(EngineError, match=r"add \{extras\} to the name pattern"):           # pattern without {extras}
        Engine(ws).resolve_day(day("wo_race", 14, overrides={"b1": {"km": 2}}))


# ----------------------------------------------------------------------------- zones and default zones
def test_zone_mode_per_zone_vs_profile_default(ws):
    add_workout(ws, "wo_zones", [dict(id="b1", kind="step", type="Run", ends="Fill", target="none")] + [
        dict(id=f"b{i}", kind="step", type="Run", ends="Time", time="5:00", target=t)
        for i, t in enumerate(["lt", "rec_cap", "vo2", "fixed"], start=2)])

    def sent():
        rd, p, _ = build(ws, day("wo_zones", 10))
        return [(s["targetType"]["workoutTargetTypeKey"], s.get("targetValueOne"), s.get("targetValueTwo")) for s in top(p)[1:]], rd

    by_pace, rd_pace = sent()
    assert [k for k, _, _ in by_pace] == ["pace.zone", "heart.rate.zone", "pace.zone", "pace.zone"]
    ws.profile.run.zone_mode = "hr"
    by_hr, rd_hr = sent()
    assert [k for k, _, _ in by_hr] == ["heart.rate.zone", "heart.rate.zone", "pace.zone", "pace.zone"]
    assert by_hr[0][1:] == (159.0, 168.0)                       # LT's HR definition: 86-91% of max 185
    assert by_hr[1] == by_pace[1] and by_hr[2:] == by_pace[2:]   # caps (own mode) and pace-only zones unchanged
    assert [v for _, v in rd_hr.fills] == [v for _, v in rd_pace.fills]   # estimates use the pace centre either way
    eng = Engine(ws)
    sport = get_sport("run")
    assert [eng.resolved(k, sport).mode_from for k in ("lt", "rec_cap", "vo2", "fixed")] == \
        ["profile", "zone", "only_definition", "zone"]
    assert eng.resolved("jog", sport).kind == "None"
    assert eng.resolved("lt", sport).assumed_sec_per_km == 290    # the pace centre, whatever is sent


def test_type_default_zone_and_explicit_none(ws):
    add_workout(ws, "wo_def", [dict(id="b1", kind="step", type="Run", ends="Fill")])
    _, p, s = build(ws, day("wo_def", 6))
    assert s == "Run 6.0 km HR ≤152"                              # type ga -> default zone GA cap
    next(t for t in ws.types if t.key == "ga").default_zone = "rec_cap"
    assert build(ws, day("wo_def", 6))[2] == "Run 6.0 km HR ≤145"
    add_workout(ws, "wo_none", [dict(id="b1", kind="step", type="Run", ends="Fill", target="none")])
    _, p, s = build(ws, day("wo_none", 6))
    assert s == "Run 6.0 km" and top(p)[0]["targetType"]["workoutTargetTypeKey"] == "no.target"


# ----------------------------------------------------------------------------- pre-gate data pack (Nov 2, 2026): quality of a speed variant (D-W92), Strides and Hill sprints as patterns (D-W96, D-W97)
def pattern_set(**kw):
    seg = M.Segment(reps=6, length=100, unit="m", target=None, note=None,
                    recovery=M.Recovery(by="Distance", km=0.1, note="Easy jog"))
    base = dict(id="set_p", name="P", sport="run", kind="Strides", pattern=True, sets=1, segments=[seg])
    base.update(kw)
    return M.Set(**base)


def _flat(nodes):
    for n in nodes:
        yield n
        yield from _flat(getattr(n, "children", []))


def test_the_generic_default_is_whether_the_type_proposes_a_main_set():
    assert M.WorkoutType().quality is False
    d = v2_file()
    ws = M.parse_workspace(json.dumps(d))[0]
    assert {t.key: t.quality for t in ws.types} == {t.key: bool(t.main_kinds) for t in ws.types}


def test_the_engine_resolves_a_speed_variant_to_its_base_type():
    ws = M.load_workspace(wpd_data())
    e = Engine(ws)
    assert e.is_quality("vo2max") and e.is_quality("race") and not e.is_quality("ga") and not e.is_quality("nope")
    next(t for t in ws.types if t.key == "ga").quality = True
    e = Engine(ws)
    assert e.is_quality("ga") and e.is_quality("ga_speed") and not e.is_quality(None)


def test_pattern_defaults_are_the_sets_current_values():
    p = pattern_defaults(pattern_set(sets=2, between_sets="3:00"))
    assert M.to_dict(p) == {"sets": 2, "reps": 6, "length": 100, "unit": "m", "recovery_km": 0.1, "between_sets": "3:00"}
    hills = pattern_set(kind="Hill sprints")
    hills.segments[0].recovery = M.Recovery(by="Lap button", lap_km=0.05)
    assert M.to_dict(pattern_defaults(hills))["recovery_lap_km"] == 0.05
    vo2 = pattern_set(kind="VO2max")
    vo2.segments[0].reps = vo2.segments[0].length = None
    vo2.segments[0].recovery = M.Recovery(by="% of rep", pct=70)
    assert M.to_dict(pattern_defaults(vo2)) == {"sets": 1, "unit": "m", "recovery_pct": 70}
    assert pattern_defaults(pattern_set(pattern=False)) is None


def test_a_use_gives_its_own_count_length_recovery_and_rest():
    ws = M.load_workspace(wpd_data())
    ws.sets.append(pattern_set())
    e = Engine(ws)
    sport = get_sport("run")
    assert e.set_use("set_p", None, sport).name == "6 strides"                                  # the defaults
    assert e.set_use("set_p", M.Params(reps=8), sport).name == "8 strides"
    u = e.set_use("set_p", M.Params(sets=2, reps=4, length=150, recovery_km=0.25, between_sets="4:00"), sport)
    assert u.name == "2×4×150 m strides"
    assert any(getattr(n, "end", None) == "distance" and n.km == 0.25 for n in _flat(u.nodes))
    assert any(getattr(n, "sec", None) == 240 for n in _flat(u.nodes))                         # the rest between the sets
    with pytest.raises(EngineError, match="isn't a time"):
        e.set_use("set_p", M.Params(recovery_time="1:00"), sport)
    with pytest.raises(EngineError, match="isn't a %"):
        e.set_use("set_p", M.Params(recovery_pct=60), sport)
    assert e.set_use("set_p", M.Params(length=None, reps=None), sport).name == "6 strides"


def fill_steps(*shares, fixed=None):
    out = [dict(id=f"b{i}", kind="step", type="Run", ends="Fill", share=s) for i, s in enumerate(shares)]
    return out[:1] + [dict(id="bx", kind="step", type="Run", ends="Distance", km=fixed)] * bool(fixed) + out[1:]


def refused(ws, km):
    try:
        Engine(ws).resolve_day(day("wo_f", km))
    except EngineError as e:
        return e.message if hasattr(e, "message") else e.args[0]
    return None


# ----------------------------------------------------------------------------- a Progression gets to its target
def centres(ws, km, after, **kw):
    """The paces of the stages (s/km, whole) of easy (6:00) to LT (4:50) in ``km``, followed by the blocks ``after``."""
    fixed = sum(b.get("km", 0) for b in after)
    add_workout(ws, "wo_p", [dict(id="p", kind="step", type="Progression", ends="Fill", target="easy", progress_to="lt"), *after],
                type_="long")
    ws.settings.progression_stage_km, ws.settings.fill_min_km = 3, kw.pop("minimum", 1.5)
    trace = []
    e = Engine(ws)
    d = e.resolve_day(day("wo_p", km + fixed, **kw))
    p, _v, summary = e.payload(d, trace)
    stages = [s for s in top(p) if s.get("description", "").startswith("Progression stage")]
    out = [round((1000 / s["targetValueOne"] + 1000 / s["targetValueTwo"]) / 2) for s in stages]
    assert sum(s["endConditionValue"] for s in stages) == pytest.approx(d.fills[0][1] * 1000, abs=5)
    # the summary, the notes, the times and the Fill say what is sent
    said = [f"{c // 60}:{c % 60:02d}" for c in out]
    assert summary.startswith("Progression") and f"{len(out)} × " in summary and f"{said[0]} → {said[-1]}" in summary
    assert [s["description"] for s in stages] == [f"Progression stage {i}/{len(out)}: {c}/km" for i, c in enumerate(said, 1)]
    assert trace[0]["sec"] == pytest.approx(sum(s["endConditionValue"] / 1000 * c for s, c in zip(stages, out)), abs=len(out) * 3)
    return out


def run_step(km, target, **kw):
    return dict(id="n", kind="step", type="Run", ends="Distance", km=km, target=target, **kw)


FINISH = run_step(2, "lt")
STRIDES = dict(id="n", kind="set", set="set_strides", params=dict(reps=4, length=100))


@pytest.fixture
def pws(ws):
    ws.profile.run.paces.update(easy="6:00", lt="4:50")
    for z in ws.zones:
        if z.key in ("easy", "lt"):
            z.mode, z.pace = "pace", M.PaceSpec(M.PaceCentre(from_profile=z.key), M.Tolerance(s=10), M.Tolerance(s=10))
        if z.key == "stride":
            z.pace = M.PaceSpec(M.PaceCentre(pace="3:30"))
    ws.sets.append(M.Set(id="set_lt", name="LT", sport="run", kind="Tempo", segments=[
        M.Segment(reps=3, length=1, unit="km", target="lt", recovery=M.Recovery(by="Time", time="1:00", target="jog"))]))
    return ws


@pytest.mark.parametrize("km, after, want", [
    (6.5, [FINISH], [360, 325]),                                        # the finish is the arrival: as always
    (12, [FINISH], [360, 342, 325, 308]),
    (3, [FINISH], [360]),
    (6.5, [], [360, 290]),                                              # nothing after it (before: 6:00, 5:25)
    (12, [], [360, 337, 313, 290]),                                     # (before: 6:00, 5:42, 5:25, 5:08)
    (3, [], [360, 290]),                                                # one stage would stay at 6:00
    (1.5, [], [360, 290]),                                              # the shortest by default: 2 × 750 m
    (12, [run_step(1, "easy")], [360, 337, 313, 290]),                  # a cool-down
    (12, [run_step(1, "none")], [360, 337, 313, 290]),                  # a step without a pace
    (12, [STRIDES], [360, 337, 313, 290]),                              # faster, but no finish
    (12, [run_step(0.1, "lt")], [360, 337, 313, 290]),                  # 29 s at the target: no finish either
    (15, [dict(id="n", kind="set", set="set_lt")], [360, 342, 325, 308]),     # a set at the target is an arrival
    (15, [dict(id="r", kind="repeat", reps=3, blocks=[run_step(1, "lt"), dict(id="j", kind="step", type="Rest", ends="Time", time="1:00")])],
     [360, 342, 325, 308])])                                            # and so is a repeat
def test_a_progression_always_gets_to_its_target(pws, km, after, want):
    assert centres(pws, km, after) == want


def test_a_progression_looks_at_the_day_as_it_is(pws):
    """The finish left out that day, or one added that day."""
    assert centres(pws, 12, [FINISH, run_step(1, "easy", ) | {"id": "c"}], removed=["n"])[-1] == 290
    pws.workouts.pop()
    assert centres(pws, 12, [run_step(1, "easy")], added=[("p", run_step(2, "lt") | {"id": "x"})]) == [360, 337, 313]


def test_a_finish_sent_as_a_heart_rate_is_compared_by_its_pace(pws):
    next(z for z in pws.zones if z.key == "lt").mode = "hr"
    assert centres(pws, 12, [FINISH])[-1] == 308


def test_the_last_stage_has_the_targets_own_range(pws):
    next(z for z in pws.zones if z.key == "lt").pace = M.PaceSpec(M.PaceCentre(from_profile="lt"), M.Tolerance(s=3), M.Tolerance(s=6))
    add_workout(pws, "wo_p", [dict(id="p", kind="step", type="Progression", ends="Fill", target="easy", progress_to="lt"),
                              dict(id="n", kind="step", type="Cool-down", ends="Distance", km=1, target="easy")])
    add_workout(pws, "wo_lt", [dict(id="p", kind="step", type="Run", ends="Fill", target="lt")])
    last = top(build(pws, day("wo_p", 12))[1])[-2]
    own = top(build(pws, day("wo_lt", 12))[1])[0]
    assert [last[k] for k in ("targetValueOne", "targetValueTwo")] == [own[k] for k in ("targetValueOne", "targetValueTwo")]


def test_a_tiny_progression_is_one_step_at_its_target(pws):
    """Only with a Fill minimum this low: under 200 m there is nothing to split."""
    assert centres(pws, 0.2, [], minimum=0) == [360, 290] and pws.workouts.pop()
    assert centres(pws, 0.1, [], minimum=0) == [290]


@pytest.mark.parametrize("units", ["metric", "imperial"])
@pytest.mark.parametrize("minimum, step", [(1.5, 0.5), (1, 0.1), (2, 1)])
@pytest.mark.parametrize("shares, fixed", [((1, 0.5), 4), ((0.5, 1), 4), ((1, 1), 5.3), ((3, 1), None), ((1,), 5.33), ((2, 0.3), 1)])
def test_the_size_it_says_to_use_at_least_works_and_every_longer_one_too(ws, units, minimum, step, shares, fixed):
    ws.settings.units, ws.settings.fill_min_km, ws.settings.fill_round_km = units, minimum, step
    add_workout(ws, "wo_f", fill_steps(*shares, fixed=fixed), type_="easy")
    one = 1.609344 if units == "imperial" else 1
    grid = 0.01 if units == "imperial" else 0.1
    need = float(refused(ws, 0.2).params["need"].split()[0])
    assert {float(m.params["need"].split()[0]) for km in (0.4, 0.8, 1.2) if (m := refused(ws, km))} == {need}
    for n in range(300):
        assert refused(ws, round((need + n * grid) * one, 6)) is None, n
    assert refused(ws, round((need - grid) * one, 6))                    # and it asks for no more than that


def test_a_long_run_too_short_for_its_fills_says_what_it_leaves(ws):
    """Shares of 1 and 0.5: twice the minimum isn't enough for the smaller one."""
    ws.settings.fill_min_km, ws.settings.fill_round_km = 1.5, 0.5
    add_workout(ws, "wo_f", fill_steps(1, 0.5, fixed=4), type_="easy")
    assert "7.4 km leaves 0.9 km" in refused(ws, 7.4) and "at least 9.0 km" in refused(ws, 7.4)
    assert "8.93 km leaves 1.43 km" in refused(ws, 8.93)


def test_fixed_stride_sets_of_an_existing_file_stay_valid():
    """Not every file is merged: the fixture holds a fixed set next to a pattern, and both build."""
    ws = M.load_workspace(wpd_data())
    e = Engine(ws)
    fixed = e.set_use("set_str_4x100", None, get_sport("run"))
    pat = e.set_use("set_strides", M.Params(reps=4, length=100), get_sport("run"))
    assert fixed.name == pat.name == "4 strides"
    from alex.validate import validate
    assert not [i for i in validate(ws) if i.where.id in ("set_str_4x100", "set_strides") and i.severity == "error"]


def test_garmin_website_recover_step_without_a_type_is_recovery():
    """Garmin's website saves a run's "Recover" step with a null step type and the exercise WALK."""
    def step(tid, key, **kw):
        return {"type": "ExecutableStepDTO", "stepType": {"stepTypeId": tid, "stepTypeKey": key, "displayOrder": tid},
                "endCondition": {"conditionTypeKey": "time"}, "endConditionValue": 60.0, **kw}
    walk = {"category": "RUN", "exerciseName": "WALK"}
    payload = {"workoutSegments": [{"workoutSteps": [
        step(0, None, **walk), step(4, "recovery", **walk), step(4, "recovery"), step(0, None), step(7, "other"),
        {"type": "RepeatGroupDTO", "numberOfIterations": 2, "workoutSteps": [step(3, "interval"), step(0, None, **walk)]},
    ]}]}
    steps = get_sport("run").normalise_garmin_steps(payload)
    assert [s.step_type for s in steps[:5]] == ["recovery", "recovery", "recovery", "other", "other"]
    assert [s.step_type for s in steps[5].steps] == ["interval", "recovery"]
