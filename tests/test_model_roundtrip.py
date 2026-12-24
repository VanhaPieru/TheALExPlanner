"""WPD: the data model (alex/model.py) and the JSON Schema (docs/schema/workspace.schema.json) agree,
and a workspace round-trips through the dataclasses unchanged."""
import copy
import dataclasses
import json
import re
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from alex import SCHEMA_VERSION  # noqa: E402
from alex import model  # noqa: E402
from alex import model as M  # noqa: E402
from conftest import wpd_data  # noqa: E402

FIXTURE = ROOT / "tests" / "fixtures" / "workspace_wpd.json"
SCHEMA_FILE = ROOT / "docs" / "schema" / "workspace.schema.json"


@pytest.fixture(scope="module")
def data():
    """The tracked fixture (a schema-3 file, never edited) brought to the current schema: 3 -> 5 changes no data."""
    return M.migrate(json.loads(FIXTURE.read_text(encoding="utf-8")))[0]


@pytest.fixture(scope="module")
def schema():
    return json.loads(SCHEMA_FILE.read_text(encoding="utf-8"))


# ----------------------------------------------------------------------------- round trip
def test_round_trip_is_identical(data):
    ws = model.load_workspace(copy.deepcopy(data))
    assert isinstance(ws, model.Workspace)
    assert model.dump_workspace(ws) == data


def test_typed_objects_are_built(data):
    ws = model.load_workspace(data)
    e = next(c for c in ws.calendar if c.garmin and c.garmin.pushed_snapshot.steps[1:])
    rep = e.garmin.pushed_snapshot.steps[1]
    assert isinstance(rep, model.NormStep) and rep.kind == "repeat"
    assert all(isinstance(s, model.NormStep) for s in rep.steps)
    t = {t.key: t for t in ws.zones}
    assert isinstance(t["end_hr"].assumed_pace, model.PaceRef)
    assert t["jog"].assumed_pace == "6:30" and t["jog"].hr is None and t["jog"].pace is None
    assert isinstance(t["tempo_hm"].pace.centre, model.PaceCentre) and t["tempo_hm"].pace.centre.pct_of == "lt"
    assert isinstance(t["lt"].hr, model.HrSpec) and isinstance(t["lt"].pace, model.PaceSpec) and t["lt"].mode is None
    assert t["ga_cap"].mode == "hr" and ws.profile.run.zone_mode == "pace"
    assert ws.plan_instances[0].overrides[0].action == "keep_original_day"
    assert ws.profile.run.paces["5k"] == "4:25"
    types = {ty.key: ty for ty in ws.types}
    assert types["ga"].speed_type == "ga_speed" and types["vo2max"].main_kinds == ["VO2max"]
    assert ws.calendar_weeks[1].label == "Holiday week" and ws.calendar_weeks[1].phase is None


def test_block_tree_is_typed(data):
    ws = model.load_workspace(data)
    wo = {w.id: w for w in ws.workouts}
    vo2 = wo["wo_vo2"]
    assert [b.kind for b in vo2.blocks] == ["step", "set", "set", "step"]
    main = [b for b in vo2.blocks if b.main]
    assert len(main) == 1 and main[0].set == "set_vo2_reps" and isinstance(main[0].params, model.Params)
    rep = wo["wo_long_prog"].blocks[2]
    assert rep.kind == "repeat" and rep.reps == 3 and rep.skip_last is True
    assert all(isinstance(b, model.Block) for b in rep.blocks) and [b.id for b in rep.blocks] == ["b5", "b6"]
    assert wo["wo_long_prog"].blocks[3].target is None     # no target: the type's default zone
    assert wo["wo_race"].blocks[2].target == "none"          # explicitly no target


def test_day_fields_are_typed(data):
    ws = model.load_workspace(data)
    cal = {c.id: c for c in ws.calendar}
    e = cal["c_7f3a9c01"]
    assert isinstance(e.overrides["b3"], model.BlockOverride) and e.overrides["b3"].params.recovery_pct == 65
    assert e.removed == ["b2"] and e.added == [] and e.local_blocks is None
    added = cal["c_q1w2e3"].added
    assert all(isinstance(a, model.AddedBlock) and a.after == "b1" for a in added)
    assert [a.block.set for a in added] == ["set_hills_6x12", "set_str_4x100"]   # same 'after': list order
    local = cal["c_l0c4lb01"].local_blocks
    assert [b.id for b in local] == ["b1", "b3", "b2", "d1", "b4"]
    day = ws.plans[0].days[0]
    assert isinstance(day.overrides["b3"], model.BlockOverride) and day.removed is None
    assert ws.plans[0].days[4].local_blocks[1].main is True


def test_ints_stay_ints(data):
    # 10 must not come back as 10.0 (file diffs and comparisons with the reference stay quiet)
    out = model.dump_workspace(model.load_workspace(data))
    assert json.dumps(out["calendar"][0]["km"]) == "10"


def test_null_handling_canonical_form():
    e = model.CalendarEntry(id="c_abcdef", date="2026-11-20", workout="wo_ga", km=8)
    d = model.to_dict(e)
    assert d["note"] is None and d["garmin"] is None          # nullable: always written
    assert d["overrides"] == {} and d["removed"] == [] and d["added"] == [] and d["local_blocks"] is None
    assert "frozen_snapshot" not in d                          # omitted when null
    assert model.to_dict(model.Params(reps=5)) == {"reps": 5}
    assert model.to_dict(model.Block(id="b1", kind="set", set="set_x")) == {"id": "b1", "kind": "set", "set": "set_x"}
    assert model.to_dict(model.PlanDay(id="pd_a1", week=1, weekday="Mon", workout="wo_ga", km=8)) == {
        "id": "pd_a1", "week": 1, "weekday": "Mon", "workout": "wo_ga", "km": 8}
    # D-W67: a plan day's sport and km are omitted when null (the plan's sport; no distance)
    assert model.to_dict(model.PlanDay(id="pd_a2", week=1, weekday="Mon", workout="wo_gym")) == {
        "id": "pd_a2", "week": 1, "weekday": "Mon", "workout": "wo_gym"}
    # D-W66: the core model names no sport
    assert model.CalendarEntry().sport == model.Workout().sport == model.Plan().sport == model.Zone().sport == ""


def test_explicit_nulls_are_read_and_normalised(data):
    # readers accept explicit nulls for 'omitted when null' keys; writers omit them
    raw = copy.deepcopy(data)
    raw["plans"][0]["days"][2].update(overrides=None, removed=None, added=None, local_blocks=None, strength=None,
                                      note=None, race=None)
    raw["calendar"][1]["overrides"]["b3"]["params"] = {"sets": None, "reps": None, "length": None, "unit": None,
                                                       "recovery_pct": 65}
    out = model.dump_workspace(model.load_workspace(raw))
    assert out["plans"][0]["days"][2] == data["plans"][0]["days"][2]
    assert out["calendar"][1]["overrides"]["b3"]["params"] == {"recovery_pct": 65}


@pytest.mark.parametrize("mutate", [
    lambda d: d["calendar"][0].__setitem__("colour", "red"),
    lambda d: d["calendar"][0].__setitem__("strides", "none"),                  # v7 slot fields are gone
    lambda d: d["workouts"][1]["blocks"][1].__setitem__("slot", "Strides"),
    lambda d: d["calendar"][1]["overrides"]["b3"].__setitem__("hills", None),
    lambda d: d["zones"][0].__setitem__("kind", "HR"),                        # zones have no kind any more
])
def test_unknown_key_refused(data, mutate):
    bad = copy.deepcopy(data)
    mutate(bad)
    with pytest.raises(ValueError, match="unknown key"):
        model.load_workspace(bad)


def test_schema_version_constant(data, schema):
    assert data["schema"] == SCHEMA_VERSION == schema["properties"]["schema"]["const"] == 9


# ----------------------------------------------------------------------------- model <-> schema consistency
def _schema_props(schema, name):
    d = schema if name == "" else schema["$defs"][name]
    if "oneOf" in d:                     # PaceCentre: union of the branches
        props = {}
        for b in d["oneOf"]:
            props.update(b["properties"])
        return set(props), None
    return set(d["properties"]), set(d.get("required", []))


@pytest.mark.parametrize("cls", [c for c in model.MODEL_CLASSES], ids=lambda c: c.__name__)
def test_dataclass_matches_schema(cls, schema):
    props, required = _schema_props(schema, cls.SCHEMA_DEF)
    fields = {M.json_name(f) for f in dataclasses.fields(cls)}         # the key in the file ("from" for from_)
    assert fields == props, f"{cls.__name__}: model-only {fields - props}, schema-only {props - fields}"
    if required is not None:
        omitted = {M.json_name(f) for f in dataclasses.fields(cls)
                   if f.metadata.get("omit_none") or f.metadata.get("omit_empty")}
        assert omitted == props - required, (
            f"{cls.__name__}: keys 'omitted when null' must be exactly the schema's optional keys")


def test_every_schema_def_has_a_class(schema):
    covered = {c.SCHEMA_DEF for c in model.MODEL_CLASSES}
    # value-only definitions (strings, enums, unions of refs) have no dataclass
    value_defs = {k for k, v in schema["$defs"].items()
                  if v.get("type") != "object" and "oneOf" not in v}
    assert set(schema["$defs"]) - value_defs - covered == set()


# ----------------------------------------------------------------------------- JSON Schema validation
def _validator(schema):
    jsonschema = pytest.importorskip("jsonschema")
    jsonschema.Draft202012Validator.check_schema(schema)
    return jsonschema.Draft202012Validator(schema)


def test_fixture_valid_against_schema(data, schema):
    errors = sorted(_validator(schema).iter_errors(data), key=lambda e: list(e.path))
    assert not errors, "\n".join(f"{list(e.path)}: {e.message}" for e in errors)


@pytest.mark.parametrize("mutate, why", [
    (lambda d: d["zones"][4].__setitem__("assumed_pace", "6:00"), "pace targets have no assumed pace"),
    (lambda d: d["plan_instances"][0].__setitem__("day_shift", 4), "day shift is -3..+3"),
    (lambda d: d["calendar"][0].__setitem__("id", "2026-11-01"), "calendar ids are opaque c_..."),
    (lambda d: d["sets"][0]["segments"].append(d["sets"][0]["segments"][0]), "a pattern has one segment"),
    (lambda d: d["settings"].__setitem__("units", "furlongs"), "units enum"),
    (lambda d: d["zones"][0]["hr"].__setitem__("basis", "zone"), "HR basis enum"),
    (lambda d: d["calendar"][0].__setitem__("sport", "rowing"), "sport enum"),
    (lambda d: d["zones"][5]["pace"].__setitem__("faster", {"s": 5, "pct": 1}), "a tolerance side is s or pct"),
    (lambda d: d.pop("garmin_sync"), "garmin_sync is required"),
    # v8: zones
    (lambda d: d["zones"][9].__setitem__("mode", "hr"), "a zone's mode names a definition it has"),
    (lambda d: d["zones"][4].__setitem__("mode", "power"), "mode enum"),
    (lambda d: d["zones"][10].__setitem__("key", "none"), "'none' is reserved for 'no target'"),
    (lambda d: d["profile"]["run"].pop("zone_mode"), "the profile has a default mode"),
    # v8: types
    (lambda d: d["types"][0].pop("key"), "types have a stable key"),
    (lambda d: d["types"][0].pop("default_zone"), "types have a default zone (null allowed)"),
    # v8: blocks
    (lambda d: d["workouts"][1]["blocks"][1].__setitem__("type", "Run"), "a set block has no step type"),
    (lambda d: d["workouts"][0]["blocks"][0].pop("ends"), "a step block says how it ends"),
    (lambda d: d["workouts"][2]["blocks"][2].pop("blocks"), "a repeat holds blocks"),
    (lambda d: d["workouts"][2]["blocks"][2]["blocks"][0].__setitem__("set", "set_x"), "a repeat's child blocks are checked too"),
    (lambda d: d["workouts"][1]["blocks"][0].__setitem__("id", "step1"), "block ids are b…/d…"),
    (lambda d: d["workouts"][1]["blocks"][2].__setitem__("kind", "slot"), "block kind enum"),
    (lambda d: d["workouts"][0].__setitem__("steps", []), "workouts have blocks, not steps"),
    # v8: day fields
    (lambda d: d["calendar"][1]["removed"].append("b2"), "removed ids are unique"),
    (lambda d: d["calendar"][1]["overrides"].__setitem__("b3", {}), "an override changes something"),
    (lambda d: d["calendar"][1]["overrides"].__setitem__("x3", {"reps": 2}), "overrides are keyed by block id"),
    (lambda d: d["calendar"][2]["added"][0].pop("after"), "an added block says where it goes"),
    (lambda d: d["calendar"][0].pop("local_blocks"), "calendar entries always write local_blocks"),
    (lambda d: d["calendar"][0].__setitem__("main", None), "v7 day fields are gone"),
    (lambda d: d["plans"][0]["days"][1].__setitem__("strides", "none"), "v7 plan day fields are gone"),
    (lambda d: d.pop("calendar_weeks"), "calendar_weeks is required"),
    # race kinds and anchors (D-W45, D-W46)
    (lambda d: d["plans"][0]["days"][0].__setitem__("race", True), "race is final / tune_up, not a boolean"),
    (lambda d: d["plans"][0]["days"][0].__setitem__("race", "final"), "at most one final race per plan"),
    (lambda d: [x.pop("race", None) for x in d["plans"][0]["days"]], "a race-anchored plan has a final race"),
    (lambda d: d["plans"][0].__setitem__("anchor", "end"), "anchor is race or start ('end' is gone)"),
    (lambda d: d["plan_instances"][0].__setitem__("anchor", "end"), "instance anchor is race or start"),
    (lambda d: d["calendar_weeks"][0].__setitem__("week_start", "23/11/2026"), "week_start is a date"),
])
def test_schema_rejects(data, schema, mutate, why):
    v = _validator(schema)
    bad = copy.deepcopy(data)
    mutate(bad)
    assert list(v.iter_errors(bad)), why


def test_schema_race_kinds_and_anchors_accepted(data, schema):
    """D-W45/D-W46: tune-ups anywhere, days after the final race, and a start-anchored plan without a final race."""
    v = _validator(schema)
    ok = copy.deepcopy(data)
    days = ok["plans"][0]["days"]
    assert [x.get("race") for x in days].count("final") == 1 and "tune_up" in [x.get("race") for x in days]
    ok["plans"][0]["weeks"] = 5
    days.append({"id": "pd_w5mon", "week": 5, "weekday": "Mon", "workout": "wo_ga", "km": 5, "race": "tune_up"})
    assert not list(v.iter_errors(ok))
    for x in days:
        x.pop("race", None)
    ok["plans"][0]["anchor"] = ok["plan_instances"][0]["anchor"] = "start"
    assert not list(v.iter_errors(ok))


# ----------------------------------------------------------------------------- phase 1 fix pack 2 (Oct 29, 2026): files from before plan-day ids
def old_format(data, with_overrides=True):
    """A schema-1 file as the Phase 1 fix pack's predecessor wrote it: ``targets`` (not ``zones``) and no ``quality``
    on the types, plan days without ids, from_plan without day, instance decisions keyed by week / weekday."""
    old = copy.deepcopy(data)
    old["schema"] = 1
    old["targets"] = old.pop("zones")
    for t in old["types"]:
        t.pop("quality", None)
        t["default_target"] = t.pop("default_zone")
    old["profile"]["run"]["target_mode"] = old["profile"]["run"].pop("zone_mode")
    for p in old["plans"]:
        for d in p["days"]:
            d.pop("id", None)
    for e in old["calendar"]:
        if e.get("from_plan"):
            e["from_plan"].pop("day", None)
    for i in old["plan_instances"]:
        i["overrides"] = [{"week": 4, "weekday": "Sat", "action": "keep_original_day"},
                          {"week": 2, "weekday": "Wed", "action": "move_to", "date": "2026-12-01"},
                          {"week": 9, "weekday": "Mon", "action": "drop"}] if with_overrides else None
        if not with_overrides:
            i.pop("overrides")
    return old


def test_a_workspace_from_before_plan_day_ids_loads_through_a_migration():
    old = old_format(wpd_data())
    ws, canon, steps = M.parse_workspace(json.dumps(old).encode("utf-8"))
    assert steps == [2, 3, 4, 5, 6, 7, 8, 9] and canon["schema"] == M.SCHEMA_VERSION == 9  # 1 -> 2 -> ... -> 9
    assert "targets" not in canon and {t["key"]: t["quality"] for t in canon["types"]} == {t.key: bool(t.main_kinds) for t in ws.types}
    plan = next(p for p in ws.plans if p.id == "plan_10k_4w")
    ids = [d.id for d in plan.days]
    assert all(re.fullmatch(r"pd_[0-9a-z]{8}", i) for i in ids) and len(set(ids)) == len(ids) == 8
    slot = {(d.week, d.weekday): d.id for d in plan.days}
    linked = [e for e in ws.calendar if e.from_plan]
    assert linked and all(e.from_plan.day == slot[(e.from_plan.week, e.from_plan.weekday)] for e in linked)
    assert [(o.day, o.action, o.date) for o in ws.plan_instances[0].overrides] == [
        (slot[(4, "Sat")], "keep_original_day", None), (slot[(2, "Wed")], "move_to", "2026-12-01")]   # the unknown slot is dropped
    # the same file migrates to the same ids every time
    again = M.parse_workspace(json.dumps(old))[0]
    assert [d.id for d in again.plans[0].days] == ids
    # a file already in the new shape (written after plan days got ids, still "schema 1") only gets the new number
    new = wpd_data()
    new["schema"] = 1
    migrated = M.parse_workspace(json.dumps(new))[1]
    assert migrated == M.canonical(M.dump_workspace(M.load_workspace(dict(wpd_data(), schema=M.SCHEMA_VERSION))))
    # the old conflict key style "w4-Sat" in from_plan.day / overrides is understood too
    keyed = old_format(wpd_data())
    for e in keyed["calendar"]:
        if e.get("from_plan"):
            e["from_plan"]["day"] = f"w{e['from_plan']['week']}-{e['from_plan']['weekday']}"
    for o in keyed["plan_instances"][0]["overrides"]:
        o["day"] = f"w{o.pop('week')}-{o.pop('weekday')}"
    kws = M.parse_workspace(json.dumps(keyed))[0]
    assert [e.from_plan.day for e in kws.calendar if e.from_plan] == [e.from_plan.day for e in ws.calendar if e.from_plan]
    assert [o.day for o in kws.plan_instances[0].overrides] == [o.day for o in ws.plan_instances[0].overrides]


# ----------------------------------------------------------------------------- pre-gate data pack (Nov 2, 2026): zones, not targets (D-W86); the schema 3 migration
def v2_file():
    """The fixture as a schema-2 file: ``targets``, types without ``quality`` and with ``default_target``, the
    profile's ``target_mode``."""
    old = wpd_data()
    old["schema"] = 2
    old["targets"] = old.pop("zones")
    for t in old["types"]:
        t.pop("quality")
        t["default_target"] = t.pop("default_zone")
    old["profile"]["run"]["target_mode"] = old["profile"]["run"].pop("zone_mode")
    return old


def test_the_workspace_key_the_schema_and_the_model_say_zones():
    assert SCHEMA_VERSION == 9 and M.Workspace().schema == 9
    d = json.loads(SCHEMA_FILE.read_text(encoding="utf-8"))
    assert d["properties"]["schema"]["const"] == 9
    assert "zones" in d["required"] and "targets" not in d["required"] and "zones" in d["properties"]
    assert "Zone" in d["$defs"] and "Target" not in d["$defs"]
    assert M.Zone.SCHEMA_DEF == "Zone" and M.COLLECTIONS["zones"][1] is M.Zone and "targets" not in M.COLLECTIONS
    assert [f.name for f in M.Workspace.__dataclass_fields__.values() if f.name in ("zones", "targets")] == ["zones"]
    assert not hasattr(M, "Target")


def test_a_step_still_has_a_target_but_it_names_a_zone():
    """What a step sends to the watch stays a ``target`` (hr / pace / none): only the named intensity is a zone."""
    b = M.Block(id="b1", kind="step", type="Run", ends="Fill", target="ga_cap")
    assert M.to_dict(b)["target"] == "ga_cap" and "target" in M.Block.__dataclass_fields__
    assert "default_zone" in M.WorkoutType.__dataclass_fields__ and "zone_mode" in M.ProfileRun.__dataclass_fields__


def test_migration_2_to_3_renames_the_zones_and_derives_quality():
    old = v2_file()
    before = copy.deepcopy(old)
    data, steps = M.migrate(old)
    assert steps == [3, 4, 5, 6, 7, 8, 9] and data["schema"] == 9 and old == before                        # pure: the input is untouched
    assert "targets" not in data and data["zones"] == before["targets"]
    assert {t["key"]: t["quality"] for t in data["types"]} == {t["key"]: bool(t.get("main_kinds")) for t in before["types"]}
    assert [t["default_zone"] for t in data["types"]] == [t["default_target"] for t in before["types"]]     # D-W100
    assert all("default_target" not in t for t in data["types"])
    assert data["profile"]["run"]["zone_mode"] == before["profile"]["run"]["target_mode"]
    assert "target_mode" not in data["profile"]["run"]
    assert data["plans"] == before["plans"] and all("draft" not in p for p in data["plans"])    # plans stay as they are
    M.load_workspace(data)                                                                   # and it loads


def test_migration_2_to_3_is_idempotent():
    once = M.MIGRATIONS[2](copy.deepcopy(v2_file()))
    assert M.MIGRATIONS[2](copy.deepcopy(once)) == once
    new = wpd_data()                                                                     # already in the new shape
    assert M.MIGRATIONS[2](copy.deepcopy(new)) == new
    assert M.parse_workspace(json.dumps(new))[2] == [4, 5, 6, 7, 8, 9]                             # only 3 -> ... -> 8 left


def test_migration_1_to_3_runs_the_whole_chain():
    old = old_format(wpd_data())
    assert old["schema"] == 1 and "targets" in old and "zones" not in old
    data, steps = M.migrate(old)
    assert steps == [2, 3, 4, 5, 6, 7, 8, 9] and data["schema"] == 9 and "zones" in data and "targets" not in data
    assert all(d["id"] for p in data["plans"] for d in p["days"])
    ws, canon, steps = M.parse_workspace(json.dumps(old))
    assert steps == [2, 3, 4, 5, 6, 7, 8, 9] and canon["schema"] == 9 and ws.zones and canon == M.canonical(M.dump_workspace(ws))
    with pytest.raises(M.SchemaVersionError):
        M.migrate({**v2_file(), "schema": 10})


def test_the_fixture_and_the_schema_agree_on_schema_3():
    d = wpd_data()
    assert d["schema"] == 3 and "zones" in d and "targets" not in d and all("quality" in t for t in d["types"])
    jsonschema = pytest.importorskip("jsonschema")
    jsonschema.Draft202012Validator(json.loads(SCHEMA_FILE.read_text(encoding="utf-8"))).validate(M.migrate(d)[0])
    ws = M.load_workspace(d)
    assert M.canonical(M.dump_workspace(ws))["zones"] == sorted(d["zones"], key=lambda z: z["key"])

# ----------------------------------------------------------------------------- schema 4 (D-W281): QoL-16/18/19/20/22 keys
def schema4_file():
    """The fixture with every key schema 4 adds, filled."""
    d = M.migrate(wpd_data())[0]
    d["settings"]["new_workout"] = {"run": {
        "type": None, "name_pattern": "{extras} · {dist}", "description": "", "fill_min_km": None, "halfway": True,
        "blocks": [{"id": "b1", "kind": "step", "type": "Warm-up", "ends": "Fill", "share": 1, "target": "ga_cap"},
                   {"id": "b2", "kind": "step", "type": "Cool-down", "ends": "Distance", "km": 1.5, "target": "jog"}]}}
    d["settings"]["activity_location"] = "none"
    d["settings"]["ai_activity_level"] = 3
    d["profile"]["history"] = [
        {"from": "2027-01-05", "note": "after the 5K", "run": {"paces": {"vo2": "4:20", "5k": "4:25.4"}},
         "hr": {"max": 182}, "sources": {"run.paces.vo2": {"method": "riegel", "date": "2026-12-05"}}, "applied": False},
        {"from": "2026-10-01", "hr": {"rest": 48, "lthr": 170}, "applied": True}]
    d["plans"][0]["week_notes"] = [None, "Tune-up 10K Sat: no long run"]
    d["calendar"][0]["week_note"] = "Tune-up 10K Sat: no long run"
    d["calendar"][0]["actual"] = {"activity_id": 21345678901, "match": "auto", "linked_at": "2026-11-21T08:12:00",
                                  "start_time": "2026-11-20T06:41:12", "type": "running", "distance_km": 13.21,
                                  "duration_s": 3851, "avg_hr": 148, "shift_days": -1}
    d["calendar"][1]["actual"] = {"activity_id": 0, "match": "none"}
    d["calendar_weeks"][1]["note"] = "Away Wed-Fri,\nruns by feel"
    d["garmin_sync"]["last_activities_read"] = "2026-11-20"
    d["garmin_sync"]["activities_unlinked"] = [21345678902, 21345678903]
    return d


def test_schema4_round_trip_with_every_new_key(schema):
    d = schema4_file()
    ws = M.load_workspace(copy.deepcopy(d))
    assert M.dump_workspace(ws) == d
    text = M.dumps(ws)
    again, canon, steps = M.parse_workspace(text)
    assert steps == [] and M.dumps(again) == text and canon == M.canonical(d)
    # typed as the dataclasses say
    ch = ws.profile.history[0]
    assert isinstance(ch, M.ProfileChange) and ch.from_ == "2027-01-05" and ch.applied is False
    assert isinstance(ch.run, M.ProfileChangeRun) and ch.run.paces["5k"] == "4:25.4"
    assert isinstance(ch.hr, M.ProfileChangeHr) and (ch.hr.max, ch.hr.rest, ch.hr.lthr) == (182, None, None)
    assert isinstance(ch.sources["run.paces.vo2"], M.ProfileSource)
    assert M.to_dict(ws.profile.history[1]) == {"from": "2026-10-01", "hr": {"rest": 48, "lthr": 170}, "applied": True}
    t = ws.settings.new_workout["run"]
    assert isinstance(t, M.WorkoutTemplate) and t.type is None and all(isinstance(b, M.Block) for b in t.blocks)
    a = ws.calendar[0].actual
    assert (a.match, a.type, a.shift_days) == ("auto", "running", -1)
    assert ws.calendar_weeks[1].note.endswith("by feel") and ws.plans[0].week_notes == [None, "Tune-up 10K Sat: no long run"]
    assert ws.garmin_sync.activities_unlinked == [21345678902, 21345678903]
    # valid against the schema, with jsonschema and with the app's own checker (what the store runs on a write)
    from alex import schema_check
    assert schema_check.workspace_errors(d) == []
    errors = list(_validator(schema).iter_errors(d))
    assert not errors, "\n".join(f"{list(e.path)}: {e.message}" for e in errors)


def test_schema4_and_5_keys_are_omitted_when_unused():
    """A workspace that uses none of the new keys is the same file as before apart from ``"schema": 9``."""
    raw = wpd_data()
    out = M.dumps(M.load_workspace(M.migrate(copy.deepcopy(raw))[0]))
    as_3 = M.dumps(M.load_workspace(copy.deepcopy(raw)))                 # what the schema-3 code wrote for it
    assert as_3.startswith('{\n "schema": 3,') and out == as_3.replace('"schema": 3,', '"schema": 9,', 1)
    for key in ("history", "new_workout", "activity_location", "ai_activity_level", "week_notes", "week_note",
                "match", "shift_days", "last_activities_read", "activities_unlinked", "sports", "duration"):
        assert f'"{key}"' not in out, key
    assert M.to_dict(M.CalendarWeek(week_start="2027-01-04")) == {"week_start": "2027-01-04", "label": None, "phase": None}
    assert M.to_dict(M.Actual(activity_id=5)) == {"activity_id": 5}
    assert M.to_dict(M.ProfileChange(from_="2027-01-05")) == {"from": "2027-01-05", "applied": False}
    with pytest.raises(ValueError, match="unknown key"):
        M.from_dict(M.ProfileChange, {"from_": "2027-01-05", "applied": False})   # the file says "from"


@pytest.mark.parametrize("mutate, why", [
    (lambda d: d["settings"].__setitem__("activity_location", "city"), "location level enum"),
    (lambda d: d["settings"].__setitem__("ai_activity_level", 1), "level 1 is not offered (D-W280 amended)"),
    (lambda d: d["settings"]["new_workout"].__setitem__("rowing", d["settings"]["new_workout"]["run"]), "template sport"),
    (lambda d: d["settings"]["new_workout"]["run"].__setitem__("id", "wo_x"), "a template has no id"),
    (lambda d: d["settings"]["new_workout"]["run"].pop("blocks"), "a template has blocks"),
    (lambda d: d["profile"]["history"][0].pop("from"), "a change has a date"),
    (lambda d: d["profile"]["history"][0].__setitem__("from", "Jan 5"), "from is a date"),
    (lambda d: d["profile"]["history"][0]["run"]["paces"].__setitem__("vo2", "fast"), "a change's pace is a pace"),
    (lambda d: d["profile"]["history"][0]["hr"].__setitem__("max", None), "a change never clears a value"),
    (lambda d: d["profile"]["history"][0].pop("applied"), "applied is always written"),
    (lambda d: d["plans"][0]["week_notes"].append("x" * 501), "a note is at most 500 characters"),
    (lambda d: d["calendar_weeks"][1].__setitem__("note", "x" * 501), "a week note is at most 500 characters"),
    (lambda d: d["calendar"][0]["actual"].__setitem__("match", "maybe"), "match enum"),
    (lambda d: d["calendar"][0]["actual"].__setitem__("shift_days", 4), "shift is at most 3 days"),
    (lambda d: d["garmin_sync"].__setitem__("last_activities_read", "2026-11-20T08:00:00"), "last read is a date"),
    (lambda d: d["garmin_sync"]["activities_unlinked"].append(21345678902), "unlinked ids are unique"),
])
def test_schema4_rejects(schema, mutate, why):
    bad = schema4_file()
    mutate(bad)
    assert list(_validator(schema).iter_errors(bad)), why


def test_schema5_keys_round_trip_and_are_checked(schema):
    """WP17 M1a: the enabled sports and a session's duration, "h:mm"."""
    d = schema4_file()
    d["profile"]["sports"] = ["run", "strength"]
    d["calendar"][0]["duration"], d["plans"][0]["days"][0]["duration"] = "1:15", "0:45"
    assert not list(_validator(schema).iter_errors(d))
    assert M.dump_workspace(M.load_workspace(copy.deepcopy(d))) == d
    for bad in (lambda x: x["profile"].__setitem__("sports", ["rowing"]), lambda x: x["profile"].__setitem__("sports", []),
                lambda x: x["profile"].__setitem__("sports", ["run", "run"]),
                lambda x: x["calendar"][0].__setitem__("duration", "75"),
                lambda x: x["calendar"][0].__setitem__("duration", "1:75"),
                lambda x: x["plans"][0]["days"][0].__setitem__("duration", 45)):
        x = copy.deepcopy(d)
        bad(x)
        assert list(_validator(schema).iter_errors(x))


def test_migrations_3_to_5_change_no_data_and_are_idempotent():
    raw = wpd_data()
    before = copy.deepcopy(raw)
    data, steps = M.migrate(raw)
    assert steps == [4, 5, 6, 7, 8, 9] and raw == before                                                 # pure: the input is untouched
    assert data == dict(before, schema=9)                                                    # only the number changes
    for n in (3, 4):
        assert M.MIGRATIONS[n](copy.deepcopy(before)) == before                              # the step itself is a no-op
        assert M.MIGRATIONS[n](M.MIGRATIONS[n](copy.deepcopy(before))) == before
    full = schema4_file()                                                                    # already current: untouched
    assert M.migrate(copy.deepcopy(full)) == (full, [])
    assert M.parse_workspace(json.dumps(full))[2] == []


def test_a_newer_file_says_so():
    with pytest.raises(M.NewerSchemaError, match=r"written by a newer version of the app \(schema 10; this version reads 9\)") as e:
        M.migrate(dict(schema4_file(), schema=10))
    assert (e.value.found, e.value.reads) == (10, 9) and isinstance(e.value, M.SchemaVersionError)


def test_the_api_models_say_from_too():
    """FastAPI uses the dataclasses as request and response models: pydantic reads the field's alias, so the API says
    ``from`` like the file (never ``from_``)."""
    pydantic = pytest.importorskip("pydantic")
    ta = pydantic.TypeAdapter(M.Profile)
    prof = schema4_file()["profile"]
    p = ta.validate_python(copy.deepcopy(prof))
    assert p.history[0].from_ == "2027-01-05"
    out = ta.dump_python(p, mode="json", by_alias=True)
    assert out["history"][0]["from"] == "2027-01-05" and "from_" not in out["history"][0]
