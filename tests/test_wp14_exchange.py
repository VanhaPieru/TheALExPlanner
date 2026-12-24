"""WP14, the server side of share files (docs/data-model.md#share-files, D-W200 ... D-W204): export with dependencies,
the relaxed hand-written shape, the import preview (rows, decisions, issues, assumptions, km at the recipient's paces),
the one undoable change, the generated schema and ``python -m alex.exchange check``.

Self-contained: the data is ``tests/fixtures/workspace_wpd.json``. Nothing logs into Garmin and
nothing touches the user's own config or data folders.
"""
import contextlib
import copy
import datetime as dt
import io
import json
import random
import sys
from pathlib import Path

import pytest

TESTS = Path(__file__).resolve().parent
ROOT = TESTS.parent
for p in (str(ROOT), str(TESTS)):
    if p not in sys.path:
        sys.path.insert(0, p)

from alex import SCHEMA_VERSION  # noqa: E402
from alex import exchange as X  # noqa: E402
from alex import exchange_schema as XS  # noqa: E402
from alex import model as M  # noqa: E402
from alex import ops  # noqa: E402
from alex.profile import zone_row  # noqa: E402
from alex.sports import get_sport  # noqa: E402

WPD = TESTS / "fixtures" / "workspace_wpd.json"
TODAY = dt.date(2026, 10, 22)
NOW = dt.datetime(2026, 11, 17, 10, 0, 0)
PLAN = "plan_10k_4w"


def fixture_dict():
    d = json.loads(WPD.read_text(encoding="utf-8"))
    d["profile"]["hr"]["lthr"] = 168
    return d


def fixture_ws():
    return M.load_workspace(fixture_dict())


def export(ws=None, plans=(PLAN,), workouts=(), sets=(), deps=True, name=None):
    return X.export_bundle(ws or fixture_ws(), list(sets), list(workouts), list(plans), deps, NOW, name)


def run(ws, data, decisions=None, sport="run"):
    """parse + preview: (result, patches)."""
    bundle, problems = X.parse_bundle(copy.deepcopy(data), sport)
    return X.preview_import(ws, bundle, decisions, TODAY, random.Random(1), problems)


def rows(result, kind=None):
    return {(r["kind"], r["id"]): r for r in result["rows"] if kind in (None, r["kind"])}


def week_km(plan_dict):
    out = {}
    for d in plan_dict["days"]:
        out[d["week"]] = out.get(d["week"], 0) + (d.get("km") or 0)
    return out


def reference_ws(**paces):
    ws = X.reference_workspace()
    ws.profile.run.paces.update(paces)
    return ws


#: A share file as a person or an AI would write it: no block ids, no plan day ids, no sport, no defaults.
HAND = {
    "format": "alex-share", "schema": 3, "name": "Hand made", "description": "Written by hand.", "sport": "run",
    "zones": [{"key": "ez", "pace": {"centre": {"from_profile": "easy"}}}],
    "types": [{"key": "easy_t", "default_zone": "ez"}],
    "sets": [{"id": "set_h", "name": "Hills", "kind": "Hill sprints", "assumptions": ["recovery guessed"],
              "segments": [{"reps": 6, "length": 10, "unit": "s", "target": "ez"}]}],
    "workouts": [{"id": "wo_h", "name": "Hills run", "type": "easy_t", "assumptions": ["warm-up is a fill"],
                  "blocks": [{"kind": "step", "type": "Warm-up", "ends": "Fill"},
                             {"kind": "set", "set": "set_h", "main": True},
                             {"kind": "repeat", "reps": 2, "blocks": [
                                 {"kind": "step", "type": "Run", "ends": "Distance", "km": 1},
                                 {"kind": "step", "type": "Recovery", "ends": "Time", "time": "1:00"}]},
                             {"kind": "step", "type": "Cool-down", "ends": "Fill"}]}],
    "plans": [{"id": "plan_h", "name": "Hand plan", "days": [
        {"week": 1, "weekday": "Tue", "workout": "wo_h", "km": 10, "assumptions": ["km guessed"]},
        {"week": 2, "weekday": "Sun", "workout": "wo_h", "km": 12, "race": "final"}]}],
}


# ============================================================================= export
def test_export_closes_over_dependencies():
    ws = fixture_ws()
    b = export(ws)
    assert b["format"] == "alex-share" and b["schema"] == 3 and b["name"] == "10K in 4 weeks (sample)"   # no week notes
    assert [p["id"] for p in b["plans"]] == [PLAN]
    assert [w["id"] for w in b["workouts"]] == ["wo_ga", "wo_vo2", "wo_long_prog", "wo_race"]
    # the sets of the workouts and of the day that adds strides, the zones of steps, sets and the types' default zone
    assert [s["id"] for s in b["sets"]] == ["set_vo2_reps", "set_str_4x100", "set_strides", "set_race"]
    assert {"lt", "easy", "vo2", "jog", "stride", "ga_cap", "rec_cap", "race_start"} <= {z["key"] for z in b["zones"]}
    assert {t["key"] for t in b["types"]} == {"ga", "ga_speed", "vo2max", "long", "race"}       # ga -> speed type ga_speed
    # workspace order, not the order asked for
    assert [z["key"] for z in b["zones"]] == [z.key for z in ws.zones if z.key in {x["key"] for x in b["zones"]}]
    assert "tempo_hm" not in {z["key"] for z in b["zones"]}                                       # unused zones stay out


def test_export_of_one_workout_or_set_and_without_dependencies():
    b = export(plans=(), workouts=("wo_ga",))
    assert [w["id"] for w in b["workouts"]] == ["wo_ga"] and b["plans"] == [] and b["name"] == "General aerobic"
    assert {t["key"] for t in b["types"]} == {"ga", "ga_speed"}
    b = export(plans=(), sets=("set_vo2_reps",))
    assert [s["id"] for s in b["sets"]] == ["set_vo2_reps"] and b["workouts"] == [] and b["zones"]
    assert {"vo2", "jog"} <= {z["key"] for z in b["zones"]} and b["types"] == []
    b = export(deps=False)
    assert [p["id"] for p in b["plans"]] == [PLAN] and b["workouts"] == b["sets"] == b["zones"] == b["types"] == []
    assert export(name="  Mine  ")["name"] == "Mine"


def test_export_unknown_id_and_nothing_chosen():
    with pytest.raises(ops.OpsError) as e:
        export(plans=("plan_nope",))
    assert e.value.status == 404
    with pytest.raises(ops.OpsError) as e:
        export(plans=())
    assert e.value.status == 422


def test_export_never_carries_personal_data_or_archived():
    ws = fixture_ws()
    ws.plans[0].archived = True
    ws.plans[0].draft = True
    ws.calendar[0].garmin = M.GarminLink(workout_id=99, pushed_hash="x")
    b = export(ws)
    assert set(b) <= set(X.TOP_KEYS)
    assert "archived" not in b["plans"][0] and b["plans"][0]["draft"] is True            # draft travels
    text = json.dumps(b)
    assert "Sample Runner" not in text and "garmin" not in text.replace("garmin_prefix", "") and "calendar" not in text
    assert "frozen" not in text and "profile" not in b and "settings" not in b


def test_a_day_s_strength_key_travels_as_text():
    b = export()
    assert any(d.get("strength") == "A" for d in b["plans"][0]["days"])


# ============================================================================= the file: top level
def test_not_a_share_file_and_newer_schema_are_refused():
    for bad in ([], {"format": "other", "schema": 3}, {"schema": 3}, {"format": "alex-share"},
                {"format": "alex-share", "schema": "3"}, {"format": "alex-share", "schema": 0}):
        with pytest.raises(X.ShareFileError):
            X.parse_bundle(bad, "run")
    with pytest.raises(X.ShareFileError, match="newer ALEX Planner"):
        X.parse_bundle({"format": "alex-share", "schema": SCHEMA_VERSION + 1}, "run")


def test_other_top_level_keys_are_errors_and_say_what_is_not_shared():
    b, problems = X.parse_bundle({"format": "alex-share", "schema": 3, "calendar": [], "profile": {}, "bogus": 1}, "run")
    msgs = [p["message"] for p in problems]
    assert "share files don't carry 'calendar'" in msgs and "share files don't carry 'profile'" in msgs
    assert any("unknown top-level key 'bogus'" in m for m in msgs) and all(p["severity"] == "error" for p in problems)
    result, _ = X.preview_import(reference_ws(), b, [], TODAY, random.Random(1), problems)
    assert result["blocking"] == 3 and all(i["blocking"] for i in result["issues"])


def test_an_older_schema_goes_through_the_migrations():
    """Schema 2: plan days without ids get them derived, ``targets`` is read as ``zones`` and types get ``quality``."""
    old = {"format": "alex-share", "schema": 2, "sport": "run",
           "targets": [{"key": "ez", "name": "Easy", "sport": "run", "pace": {"centre": {"from_profile": "easy"}}}],
           "types": [{"key": "t", "name": "T", "sport": "run", "color": "#112233", "default_target": "ez",
                      "main_kinds": ["Strides"]}]}
    b, problems = X.parse_bundle(old, "run")
    assert problems == [] and [z.key for z in b.zones] == ["ez"]
    assert b.types[0].default_zone == "ez" and b.types[0].quality is True and b.schema == 2


# ============================================================================= the relaxed shape
def test_relaxed_fields_are_filled():
    b, problems = X.parse_bundle(copy.deepcopy(HAND), "bike")
    assert problems == []
    assert {x.sport for x in b.zones + b.types + b.sets + b.workouts + b.plans} == {"run"}           # the file's sport wins
    z, t = b.zones[0], b.types[0]
    assert z.name == "ez" and t.name == "easy_t" and t.color == "#CCCCCC" and t.quality is False
    s = b.sets[0]
    assert (s.pattern, s.sets, s.skip_last_recovery) == (False, 1, False)
    w = b.workouts[0]
    assert [x.id for x in w.blocks[:2]] == ["b1", "b2"] and w.blocks[2].id == "b3"
    assert [x.id for x in w.blocks[2].blocks] == ["b4", "b5"] and w.blocks[3].id == "b6"          # tree order
    assert w.name_pattern == "Hills run {main}{extras} · {dist}" and w.description == ""      # QoL-15 (D-W254)
    assert w.fill_min_km is None and w.halfway is False
    p = b.plans[0]
    assert p.weeks == 2 and p.anchor == "race" and p.week_labels == []
    assert all(d.id.startswith("pd_") for d in p.days) and len({d.id for d in p.days}) == 2


def test_block_numbering_skips_ids_already_used():
    d = copy.deepcopy(HAND)
    d["workouts"][0]["blocks"][1]["id"] = "b1"
    d["workouts"][0]["blocks"][0].pop("id", None)
    b, _ = X.parse_bundle(d, "run")
    ids = [x.id for x in b.workouts[0].blocks]
    assert ids[1] == "b1" and ids[0] == "b2" and len(set(ids)) == 4


def test_the_file_sport_defaults_to_the_recipients():
    d = copy.deepcopy(HAND)
    d.pop("sport")
    b, _ = X.parse_bundle(d, "run")
    assert b.sport == "run" and b.plans[0].sport == "run"
    d["plans"][0]["anchor"] = "start"
    d["plans"][0]["weeks"] = 6
    b, _ = X.parse_bundle(d, "run")
    assert b.plans[0].weeks == 6 and b.plans[0].anchor == "start"


def test_a_plan_day_override_on_a_block_without_id_is_an_error():
    d = copy.deepcopy(HAND)
    d["plans"][0]["days"][0]["overrides"] = {"b4": {"km": 2}}          # b4 was numbered by the importer
    result, _ = run(reference_ws(), d)
    errs = [i for i in result["issues"] if i["blocking"]]
    assert result["blocking"] == 1 and "has no id in the file" in errs[0]["message"] and "'b4'" in errs[0]["message"]
    d["workouts"][0]["blocks"][2]["blocks"][0]["id"] = "b4"                           # with the id in the file it is fine
    result, _ = run(reference_ws(), d)
    assert result["blocking"] == 0
    d["plans"][0]["days"][0]["removed"] = ["b1"]                                      # b1 is numbered by the importer
    result, _ = run(reference_ws(), d)
    assert result["blocking"] >= 1 and "'b1'" in " ".join(i["message"] for i in result["issues"] if i["blocking"])


def test_items_need_ids_and_duplicates_are_reported_and_left_out():
    d = copy.deepcopy(HAND)
    d["sets"].append({"name": "No id", "kind": "Strides", "segments": []})
    d["sets"].append(copy.deepcopy(d["sets"][0]))
    d["workouts"][0]["bogus"] = 1
    b, problems = X.parse_bundle(d, "run")
    msgs = " | ".join(p["message"] for p in problems)
    assert "needs its 'id'" in msgs and "is in the file twice" in msgs and "unknown key" in msgs
    assert [s.id for s in b.sets] == ["set_h"] and b.workouts == []


# ============================================================================= assumptions
def test_assumptions_are_listed_with_their_place_and_never_stored():
    result, patches = run(reference_ws(), HAND)
    assert [(a["kind"], a["id"], a["where"], a["text"]) for a in result["assumptions"]] == [
        ("set", "set_h", None, "recovery guessed"), ("workout", "wo_h", None, "warm-up is a fill"),
        ("plan", "plan_h", "Week 1 Tue", "km guessed")]
    assert all("assumptions" not in json.dumps(p.after) for p in patches)
    assert result["assumptions"][2]["name"] == "Hand plan"
    d = copy.deepcopy(HAND)
    d["sets"][0]["assumptions"] = "not a list"
    _, problems = X.parse_bundle(d, "run")
    assert any("list of short texts" in p["message"] for p in problems)


# ============================================================================= rows and decisions
def test_importing_your_own_export_changes_nothing():
    ws = fixture_ws()
    result, patches = run(ws, export(ws))
    st = {(r["kind"]): set() for r in result["rows"]}
    for r in result["rows"]:
        st[r["kind"]].add(r["status"])
    assert st == {"zone": {"yours"}, "type": {"yours"}, "set": {"same"}, "workout": {"same"}, "plan": {"same"}}
    assert patches == [] and result["items"] == 0 and result["blocking"] == 0 and result["imported"] == []
    assert all(r["differs"] is False for r in result["rows"] if r["status"] == "yours")


def test_every_row_status_into_an_empty_workspace():
    result, patches = run(reference_ws(), export())
    assert {r["status"] for r in result["rows"]} == {"add"} and all(r["action"] == "add" for r in result["rows"])
    assert result["items"] == len(patches) == 8 + 5 + 4 + 4 + 1 and result["blocking"] == 0
    assert result["first"] == {"kind": "plan", "id": PLAN, "name": "10K in 4 weeks (sample)"}
    assert {p.path[0] for p in patches} == {"zones", "types", "sets", "workouts", "plans"}


def test_a_zone_or_type_you_have_is_yours_even_when_it_differs():
    ws = fixture_ws()
    data = export(ws)
    next(z for z in data["zones"] if z["key"] == "lt")["pace"]["centre"] = {"pace": "4:00"}      # a different 'lt'
    data["types"][0]["color"] = "#010203"
    result, patches = run(ws, data)
    lt = rows(result)[("zone", "lt")]
    assert lt["status"] == "yours" and lt["action"] == "use_yours" and lt["differs"] is True
    assert lt["note"].startswith("uses your 'lt' zone") and lt["yours"] != lt["file"] and lt["file"].startswith("3:50")
    assert rows(result)[("type", "ga")]["differs"] is True
    assert [p for p in patches if p.path[0] in ("zones", "types")] == []                           # never written
    with pytest.raises(ops.OpsError) as e:
        run(ws, data, [{"kind": "zone", "id": "lt", "action": "replace"}])
    assert e.value.status == 422 and "isn't a clash" in e.value.message


def changed_set(ws):
    data = export(ws)
    data["sets"][0]["name"] = "Changed set"            # set_vo2_reps now differs from yours
    return data


def test_a_clash_is_renamed_by_default_and_the_references_follow():
    ws = fixture_ws()
    result, patches = run(ws, changed_set(ws))
    r = rows(result)
    s = r[("set", "set_vo2_reps")]
    assert s["status"] == "clash" and s["action"] == "rename" and s["new_id"] == "set_changed_set"
    assert s["used_by"]["workouts"] == ["wo_vo2"] and s["used_by"]["sessions"] >= 1 and s["used_by"]["plans"] == [PLAN]
    # wo_vo2 used the renamed set, so it is not the same as yours any more: kept beside yours too, pointing at the new set
    w = r[("workout", "wo_vo2")]
    assert w["status"] == "clash" and w["action"] == "rename" and w["new_id"] == "wo_vo2_2"
    assert r[("workout", "wo_ga")]["status"] == "same"
    p = r[("plan", PLAN)]
    assert p["status"] == "clash" and p["new_id"] == "plan_10k_in_4_weeks_sample"
    written = {(q.path[0], q.path[1]): q.after for q in patches}
    assert set(written) == {("sets", "set_changed_set"), ("workouts", "wo_vo2_2"), ("plans", "plan_10k_in_4_weeks_sample")}
    wo = written[("workouts", "wo_vo2_2")]
    assert "set_changed_set" in json.dumps(wo["blocks"]) and "set_vo2_reps" not in json.dumps(wo["blocks"])
    days = written[("plans", "plan_10k_in_4_weeks_sample")]["days"]
    assert "wo_vo2_2" in {d["workout"] for d in days} and "wo_vo2" not in {d["workout"] for d in days}
    assert written[("sets", "set_changed_set")]["name"] == "Changed set" and written[("workouts", "wo_vo2_2")]["name"] == "VO2"
    assert result["blocking"] == 0 and result["items"] == 3


def test_a_typed_new_id_and_the_ids_already_taken():
    ws = fixture_ws()
    data = changed_set(ws)
    result, patches = run(ws, data, [{"kind": "set", "id": "set_vo2_reps", "action": "rename", "new_id": "set_mine"}])
    assert rows(result)[("set", "set_vo2_reps")]["new_id"] == "set_mine" and ("sets", "set_mine") in {q.path for q in patches}
    for bad in ("Has Caps", "set_race", "set_vo2_reps"):                            # shape, yours, the file's own
        with pytest.raises(ops.OpsError) as e:
            run(ws, data, [{"kind": "set", "id": "set_vo2_reps", "action": "rename", "new_id": bad}])
        assert e.value.status == 422
    # a second clash can't be given the same default id
    data["sets"][1]["name"] = "Changed set"
    result, _ = run(ws, data)
    ids = [r["new_id"] for r in result["rows"] if r["status"] == "clash" and r["kind"] == "set"]
    assert len(ids) == len(set(ids)) == 2


def test_replace_writes_over_yours_with_used_by_and_carry_over():
    ws = fixture_ws()
    # a session on wo_vo2 that changed its own block; the file's wo_vo2 loses that block (D-W98)
    e = M.CalendarEntry(id="c_own", date="2026-12-01", sport="run", workout="wo_vo2", km=11,
                        overrides={"b3": M.BlockOverride(params=M.Params(reps=4))})
    ws.calendar.append(e)
    data = export(ws)
    wo = next(w for w in data["workouts"] if w["id"] == "wo_vo2")
    wo["blocks"] = [b for b in wo["blocks"] if b["id"] != "b3"]
    result, patches = run(ws, data, [{"kind": "workout", "id": "wo_vo2", "action": "replace"}])
    row = rows(result)[("workout", "wo_vo2")]
    assert row["status"] == "clash" and row["action"] == "replace" and row["new_id"] == "wo_vo2_2"
    assert row["used_by"]["sessions"] >= 3 and "changes" in row["note"] and "sessions" in row["note"]
    paths = [q.path for q in patches]
    assert ("workouts", "wo_vo2") in paths and ("calendar", "c_own") in paths           # the carry-over patch
    carried = next(q for q in patches if q.path == ("calendar", "c_own")).after
    assert any(ab["block"]["set"] for ab in carried["added"])                           # the block is now on the session
    assert result["items"] == 1                                                         # the carry patch is not an item


def test_replacing_a_plan_leaves_calendars_alone_and_skip_keeps_yours():
    ws = fixture_ws()
    data = export(ws)
    data["plans"][0]["name"] = "Another name"
    result, patches = run(ws, data, [{"kind": "plan", "id": PLAN, "action": "replace"}])
    assert [q.path for q in patches] == [("plans", PLAN)] and "not changed" in rows(result)[("plan", PLAN)]["note"]
    result, patches = run(ws, data, [{"kind": "plan", "id": PLAN, "action": "skip"}])
    assert patches == [] and rows(result)[("plan", PLAN)]["action"] == "skip" and result["items"] == 0


def test_skip_makes_the_files_references_point_at_yours():
    ws = fixture_ws()
    data = changed_set(ws)
    result, patches = run(ws, data, [{"kind": "set", "id": "set_vo2_reps", "action": "skip"}])
    # nothing is renamed, so wo_vo2 still names set_vo2_reps: same as yours
    assert rows(result)[("set", "set_vo2_reps")]["action"] == "skip" and rows(result)[("workout", "wo_vo2")]["status"] == "same"
    assert patches == [] and result["blocking"] == 0


def test_a_decision_on_a_non_clash_or_a_missing_item_is_422():
    ws = fixture_ws()
    data = changed_set(ws)
    for dec in ({"kind": "set", "id": "set_race", "action": "skip"},               # same as yours
                {"kind": "set", "id": "set_nope", "action": "skip"},               # not in the file
                {"kind": "type", "id": "ga", "action": "replace"}):
        with pytest.raises(ops.OpsError) as e:
            run(ws, data, [dec])
        assert e.value.status == 422
    with pytest.raises(ops.OpsError) as e:                                          # added: nothing to decide
        run(reference_ws(), export(), [{"kind": "plan", "id": PLAN, "action": "skip"}])
    assert e.value.status == 422 and "new" in e.value.message
    with pytest.raises(ops.OpsError):
        run(ws, data, [{"kind": "set", "id": "set_vo2_reps", "action": "skip", "new_id": "set_x"}])


def test_renamed_workouts_with_the_same_name_pattern_are_a_warning_not_a_blocker():
    ws = fixture_ws()
    data = export(ws)
    next(w for w in data["workouts"] if w["id"] == "wo_ga")["description"] = "now different"
    result, _ = run(ws, data)
    ga = rows(result)[("workout", "wo_ga")]
    assert ga["status"] == "clash" and ga["new_id"] == "wo_general_aerobic"
    errs = [i for i in result["issues"] if i["where"]["field"] == "name_pattern"]
    assert len(errs) == 1 and errs[0]["severity"] == "warning" and not errs[0]["blocking"]
    assert "one Garmin name" in errs[0]["message"] and not result["blocking"]
    result, _ = run(ws, data, [{"kind": "workout", "id": "wo_ga", "action": "replace"}])
    assert not [i for i in result["issues"] if i["where"]["field"] == "name_pattern"]


# ============================================================================= issues
def test_profile_gaps_are_not_blocking_but_other_errors_are():
    ws = reference_ws()
    del ws.profile.run.paces["lt"]
    ws.profile.hr.lthr = None
    result, _ = run(ws, export())
    gaps = [i for i in result["issues"] if i["profile_gap"]]
    assert gaps and all(i["severity"] == "error" and not i["blocking"] for i in gaps)
    assert any("'lt' pace" in i["message"] for i in gaps) and result["blocking"] == 0 and result["error_count"] >= 1
    assert get_sport("run").profile_gap(M.Issue(severity="error", message="x: uses % of LTHR but the profile has no LTHR"))
    assert get_sport("run").profile_gap(M.Issue(severity="error", message="the profile has no 'vo2' pace"))
    assert get_sport("run").profile_gap(M.Issue(severity="error", message="uses % of max HR but the profile has no max HR"))
    assert not get_sport("run").profile_gap(M.Issue(severity="error", message="unknown zone 'x'"))
    # a day that can't be built at this profile says why instead of a km figure
    days = [d for p in result["preview"]["plans"] for w in p["weeks"] for d in w["days"]]
    assert any(d.get("issue") for d in days)
    # any other error blocks: a workout naming a set nobody has
    data = export()
    next(w for w in data["workouts"] if w["id"] == "wo_vo2")["blocks"][1]["set"] = "set_missing"
    result, _ = run(reference_ws(), data)
    assert result["blocking"] >= 1 and any("set_missing" in i["message"] for i in result["issues"] if i["blocking"])


def test_issues_only_cover_the_imported_items():
    ws = fixture_ws()
    ws.profile.run.paces.pop("5k")                           # breaks things the file doesn't import
    ws.zones.append(M.Zone(key="broken", name="Broken", sport="run", pace=M.PaceSpec(centre=M.PaceCentre(from_profile="nope"))))
    result, _ = run(ws, export(ws))
    assert result["issues"] == [] and result["blocking"] == 0


def test_a_missing_strength_phase_is_a_warning():
    result, _ = run(reference_ws(), export())
    w = [i for i in result["issues"] if "strength key" in i["message"]]
    assert w and w[0]["severity"] == "warning" and not w[0]["blocking"] and result["warning_count"] >= 1


def test_a_run_day_without_km_blocks_unless_the_plan_is_a_draft():
    d = copy.deepcopy(HAND)
    d["plans"][0]["days"][0].pop("km")
    result, _ = run(reference_ws(), d)
    assert result["blocking"] >= 1 and any("Total km" in i["message"] for i in result["issues"])
    d["plans"][0]["draft"] = True
    result, _ = run(reference_ws(), d)
    assert result["blocking"] == 0


# ============================================================================= what the items give
def test_round_trip_km_equal_and_paces_are_the_recipients():
    src = fixture_ws()
    data = export(src)
    expect = week_km(M.to_dict(src.plans[0]))
    # recipient: an empty workspace with another profile
    rec = reference_ws()
    result, patches = run(rec, data)
    plan = result["preview"]["plans"][0]
    assert {w["week"]: w["km"] for w in plan["weeks"]} == {k: pytest.approx(v) for k, v in expect.items()}
    assert result["blocking"] == 0 and all(not d.get("issue") for w in plan["weeks"] for d in w["days"])
    # the zones came with the file and resolve at the recipient's paces, not the sender's
    got = M.load_workspace(M.to_dict(rec))
    for p in patches:
        coll = getattr(got, p.path[0])
        coll.append(M.item_from_dict(p.path[0], p.after))
    z_src = zone_row(next(z for z in src.zones if z.key == "easy"), src.profile, src.settings)["resolved"]
    z_rec = zone_row(next(z for z in got.zones if z.key == "easy"), got.profile, got.settings)["resolved"]
    assert z_src["low_text"] != z_rec["low_text"]
    # the same file at the sender's own profile gives the same km; the time differs with the paces
    plan_src = run(M.load_workspace({**M.to_dict(rec), "profile": M.to_dict(src.profile)}), data)[0]["preview"]["plans"][0]
    assert [w["km"] for w in plan_src["weeks"]] == [w["km"] for w in plan["weeks"]]
    assert [w["duration_s"] for w in plan_src["weeks"]] != [w["duration_s"] for w in plan["weeks"]]


def test_a_time_based_step_changes_the_workouts_km_with_the_paces():
    d = {"format": "alex-share", "schema": 3, "sport": "run", "workouts": [
        {"id": "wo_t", "name": "Timed", "type": "ga", "blocks": [
            {"kind": "step", "type": "Warm-up", "ends": "Time", "time": "30:00", "target": "easy"},
            {"kind": "step", "type": "Run", "ends": "Fill"}]}]}
    fast, slow = fixture_ws(), fixture_ws()
    slow.profile.run.paces["easy"] = "8:00"
    kf = run(fast, d)[0]["preview"]["workouts"][0]
    ks = run(slow, d)[0]["preview"]["workouts"][0]
    assert kf["km"] == 6.5 and ks["km"] == 5.5 and kf["duration_s"] != ks["duration_s"]       # 30 min at 6:00 vs 8:00


def test_preview_lists_plan_days_with_names_and_weeks():
    result, _ = run(reference_ws(), export())
    plan = result["preview"]["plans"][0]
    assert [w["week"] for w in plan["weeks"]] == [1, 2, 3, 4]
    day = plan["weeks"][0]["days"][0]
    assert set(day) >= {"day", "weekday", "name", "km", "duration_s"} and not day["name"].startswith("ALEX")
    race = [d for w in plan["weeks"] for d in w["days"] if d.get("race") == "final"]
    assert len(race) == 1
    assert {w["id"] for w in result["preview"]["workouts"]} == {"wo_ga", "wo_vo2", "wo_long_prog", "wo_race"}
    assert result["file"]["counts"] == {"zones": 8, "types": 5, "sets": 4, "workouts": 4, "plans": 1}
    assert result["file"]["name"] == "10K in 4 weeks (sample)" and result["file"]["schema"] == 3


# ============================================================================= the exchange schema
def test_the_committed_schema_is_the_generated_one():
    committed = (ROOT / "docs" / "schema" / "exchange.schema.json").read_text(encoding="utf-8")
    assert committed == XS.render(), "run python -m alex.exchange_schema"
    assert XS.main(["--check"]) == 0


def test_schema_is_valid_and_matches_what_the_importer_reads():
    jsonschema = pytest.importorskip("jsonschema")
    schema = json.loads((ROOT / "docs" / "schema" / "exchange.schema.json").read_text(encoding="utf-8"))
    cls = jsonschema.Draft202012Validator
    cls.check_schema(schema)
    v = cls(schema)
    assert list(v.iter_errors(export())) == []                                       # an export validates
    assert list(v.iter_errors(copy.deepcopy(HAND))) == []                            # so does the relaxed hand-written file
    bad = copy.deepcopy(HAND)
    bad["calendar"] = []
    assert list(v.iter_errors(bad))                                                  # the schema refuses what the importer does
    bad = copy.deepcopy(HAND)
    bad["workouts"][0]["bogus"] = 1
    assert list(v.iter_errors(bad))
    bad = copy.deepcopy(HAND)
    bad["schema"] = SCHEMA_VERSION + 1
    assert list(v.iter_errors(bad))
    assert list(v.iter_errors({"schema": 3}))


# ============================================================================= schema 4: the lowest schema that holds the items (D-W281 Q8)
def test_an_export_without_week_notes_stays_schema_3_and_with_them_is_schema_4():
    assert SCHEMA_VERSION == 9
    ws = fixture_ws()
    assert export(ws)["schema"] == 3                                                  # nothing schema 4 in it
    assert export(ws, plans=(), workouts=("wo_ga",))["schema"] == 3
    # what never travels doesn't raise the number (D-W290): pace history, the template, calendar notes, activity links
    ws.profile.history = [M.ProfileChange(from_="2027-01-05", run=M.ProfileChangeRun(paces={"vo2": "4:20"}))]
    ws.settings.new_workout = {"run": M.WorkoutTemplate()}
    ws.settings.activity_location = "none"
    ws.calendar[0].week_note = "Tune-up"
    ws.calendar[0].actual = M.Actual(activity_id=1, match="auto", type="running", shift_days=0)
    ws.calendar_weeks[0].note = "Away"
    b = export(ws)
    assert b["schema"] == 3 and "week_notes" not in b["plans"][0]
    # a plan with week notes needs a schema-4 reader
    plan = next(p for p in ws.plans if p.id == PLAN)
    plan.week_notes = [None, "Tune-up 10K Sat: no long run"]
    b = export(ws)
    assert b["schema"] == 4 and b["plans"][0]["week_notes"] == [None, "Tune-up 10K Sat: no long run"]
    assert export(ws, plans=(), workouts=("wo_ga",))["schema"] == 3                    # unless that plan isn't in it
    assert X.lowest_schema({}) == 3 and X.lowest_schema({"plan": [{"week_notes": []}]}) == 4
    assert X.lowest_schema({"plan": [{"days": [{"week": 1, "duration": "1:00"}]}]}) == 5          # WP17: a plan day by time


def test_both_versions_of_an_export_validate_and_import():
    jsonschema = pytest.importorskip("jsonschema")
    v = jsonschema.Draft202012Validator(json.loads((ROOT / "docs" / "schema" / "exchange.schema.json").read_text(encoding="utf-8")))
    ws = fixture_ws()
    old = export(ws)
    next(p for p in ws.plans if p.id == PLAN).week_notes = [None, "Tune-up"]
    new = export(ws)
    for f in (old, new):
        assert list(v.iter_errors(f)) == []
        bundle, problems = X.parse_bundle(copy.deepcopy(f), "run")
        assert problems == [] and bundle.schema == f["schema"]
    assert bundle.plans[0].week_notes == [None, "Tune-up"]
    # a schema-3 reader refuses an unknown key, so the old export must hold none of schema 4's
    assert "week_notes" not in json.dumps(old)


def test_every_new_field_has_a_description_and_the_workspace_descriptions_are_kept():
    ws_schema = json.loads(XS.SOURCE.read_text(encoding="utf-8"))
    ex = XS.generate()
    for k, v in ex["properties"].items():
        assert v.get("description"), k
    for name in ("Set", "Workout", "Plan", "PlanDay"):
        assert ex["$defs"][name]["properties"]["assumptions"]["description"]
    for name, d in ex["$defs"].items():
        for prop, spec in d.get("properties", {}).items():
            old = ws_schema["$defs"][name]["properties"].get(prop, {}).get("description")
            if old:
                assert spec["description"].startswith(old)
    assert ex["$defs"]["Block"]["required"] == ["kind"] and "Settings" not in ex["$defs"] and "Profile" not in ex["$defs"]
    assert "CalendarEntry" not in ex["$defs"]


# ============================================================================= the command line
def cli(*args):
    out, err = io.StringIO(), io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
        code = X.main(list(args))
    return code, out.getvalue(), err.getvalue()


def write(tmp_path, data, name="f.alex.json"):
    p = tmp_path / name
    p.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
    return p


def test_cli_exit_codes(tmp_path):
    ok = write(tmp_path, export())
    code, out, _ = cli("check", str(ok))
    assert code == 0 and out.rstrip().endswith("OK") and "Weekly km" in out and "10K in 4 weeks" in out
    bad = copy.deepcopy(export())
    next(w for w in bad["workouts"] if w["id"] == "wo_vo2")["blocks"][1]["set"] = "set_missing"
    code, out, _ = cli("check", str(write(tmp_path, bad, "bad.alex.json")))
    assert code == 1 and out.rstrip().splitlines()[-1].endswith("error") or out.rstrip().splitlines()[-1].endswith("errors")
    assert "ERROR" in out
    for name, data in (("a.json", [1]), ("b.json", {"format": "x"}), ("c.json", {"format": "alex-share", "schema": 99})):
        code, _, err = cli("check", str(write(tmp_path, data, name)))
        assert code == 2 and err
    (tmp_path / "notjson.alex.json").write_text("{nope", encoding="utf-8")
    assert cli("check", str(tmp_path / "notjson.alex.json"))[0] == 2
    assert cli("check", str(tmp_path / "missing.alex.json"))[0] == 2


def test_cli_prints_rows_issues_assumptions_and_weekly_km(tmp_path):
    code, out, _ = cli("check", str(write(tmp_path, HAND)))
    assert code == 0
    for text in ("Items", "Issues", "Assumptions", "Weekly km, Hand plan", "recovery guessed", "Week 1 Tue", "km guessed",
                 "add    plan     plan_h", "week 1"):
        assert text in out
    assert "reference profile" in out


def test_cli_json_is_the_preview_body(tmp_path):
    code, out, _ = cli("check", str(write(tmp_path, HAND)), "--json")
    body = json.loads(out)
    assert code == 0 and body["blocking"] == 0 and [r["kind"] for r in body["rows"]][:2] == ["zone", "type"]
    assert body["preview"]["plans"][0]["weeks"][0]["km"] == 10 and body["assumptions"][0]["text"] == "recovery guessed"


def test_cli_folder_is_read_only_and_takes_no_lock(tmp_path):
    folder = tmp_path / "data"
    folder.mkdir()
    text = json.dumps(fixture_dict(), ensure_ascii=False, indent=1)
    (folder / "workspace.json").write_text(text, encoding="utf-8")
    before = {p.name: (p.read_bytes(), p.stat().st_mtime_ns) for p in folder.iterdir()}
    code, out, _ = cli("check", str(write(tmp_path, export())), "--folder", str(folder))
    assert code == 0 and "the workspace in" in out and "same" in out and "yours" in out
    assert {p.name: (p.read_bytes(), p.stat().st_mtime_ns) for p in folder.iterdir()} == before       # nothing written, no lock file
    assert sorted(p.name for p in folder.iterdir()) == ["workspace.json"]
    assert cli("check", str(write(tmp_path, export())), "--folder", str(tmp_path / "nope"))[0] == 2


def test_the_reference_profile():
    p = X.REFERENCE_PROFILE
    assert (p.hr.max, p.hr.rest, p.hr.lthr) == (185, 50, 168)
    assert p.run.paces["10k"] == "5:00" and {"easy", "mp", "hmp", "lt", "5k", "3k", "vo2", "mile"} <= set(p.run.paces)
    ws = X.reference_workspace()
    assert ws.zones == [] and ws.workouts == [] and ws.calendar == []


# ============================================================================= the API
from conftest import BASE_URL, Env  # noqa: E402


@pytest.fixture
def api(tmp_path, clock):
    """``api(name, ws_dict)`` -> Env over a throw-away data folder holding that workspace (never the user's own)."""
    pytest.importorskip("fastapi")
    pytest.importorskip("httpx")
    import warnings
    from fastapi.testclient import TestClient
    from alex.api import create_app
    from alex.appstate import AppState
    made = []

    def make(name, data):
        folder = tmp_path / name
        folder.mkdir()
        (folder / "workspace.json").write_text(json.dumps(data, ensure_ascii=False, indent=1), encoding="utf-8")
        state = AppState(cfg_dir=tmp_path / f"cfg_{name}", clock=clock, rng=random.Random(11), host="PC", session=f"s-{name}")
        state.open_folder(folder, remember=False)
        with warnings.catch_warnings():
            warnings.simplefilter("ignore")
            client = TestClient(create_app(state), base_url=BASE_URL)
        made.append(state)
        return Env(client, state, folder, clock, tmp_path)

    yield make
    for st in made:
        st.close()


def empty_ws_dict():
    ws = X.reference_workspace()
    ws.settings.default_sport = "run"
    return M.dump_workspace(ws)


def post_import(env, data, decisions=(), apply=False):
    return env.post("/api/exchange/import", {"file": data, "decisions": list(decisions), "apply": apply},
                    headers={"If-Match": env.etag()} if apply else {})


def test_api_export_downloads_a_share_file(api):
    env = api("src", fixture_dict())
    r = env.post("/api/exchange/export", {"plans": [PLAN], "name": "My 10K plan"})
    assert r.status_code == 200 and r.headers["content-disposition"] == 'attachment; filename="my_10k_plan.alex.json"'
    body = r.json()
    assert body["format"] == "alex-share" and body["name"] == "My 10K plan" and len(body["workouts"]) == 4
    assert body["exported"] == "2026-10-22T09:30:00"                                  # the app's clock
    assert env.post("/api/exchange/export", {"plans": [PLAN]}).headers["content-disposition"].startswith(
        'attachment; filename="10k_in_4_weeks_sample')
    assert env.post("/api/exchange/export", {"plans": ["nope"]}).status_code == 404
    assert env.post("/api/exchange/export", {}).status_code == 422
    assert env.post("/api/exchange/export", {"workouts": ["wo_ga"], "include_dependencies": False}).json()["types"] == []
    before = env.file_bytes()
    assert env.etag() and env.file_bytes() == before                                  # a read: nothing written


def test_api_round_trip_preview_apply_one_change_and_undo(api):
    src, rec = api("src", fixture_dict()), api("rec", empty_ws_dict())
    data = src.post("/api/exchange/export", {"plans": [PLAN]}).json()
    before = rec.file_bytes()
    pv = post_import(rec, data)
    assert pv.status_code == 200, pv.text
    body = pv.json()
    assert body["applied"] is False and body["blocking"] == 0 and body["items"] == 22 and "ETag" not in pv.headers
    assert {r["status"] for r in body["rows"]} == {"add"} and body["first"]["kind"] == "plan"
    assert rec.file_bytes() == before                                                 # a preview never writes
    expect = week_km(src.get(f"/api/plans/{PLAN}").json())
    assert {w["week"]: w["km"] for w in body["preview"]["plans"][0]["weeks"]} == {k: pytest.approx(v) for k, v in expect.items()}
    n_changes = len(rec.get("/api/changes").json()["changes"])
    r = post_import(rec, data, apply=True)
    assert r.status_code == 200, r.text
    out = r.json()
    assert out["applied"] is True and out["label"] == "Import '10K in 4 weeks (sample)' (22 items)"
    assert "ETag" in r.headers and r.headers["X-Change-Id"]
    ch = rec.get("/api/changes").json()
    assert len(ch["changes"]) == n_changes + 1 and ch["undo_label"] == out["label"]            # ONE change
    ws = rec.ws()
    assert [p["id"] for p in ws["plans"]] == [PLAN] and len(ws["workouts"]) == 4 and len(ws["zones"]) == 8
    assert rec.get("/api/validate").json()["errors"] == 0
    # the plan can be applied: its days build at the recipient's paces
    assert rec.post(f"/api/plans/{PLAN}/preview-apply", {"anchor_date": "2027-03-14"}).status_code == 200
    # importing it again: everything is the same, so nothing to write
    again = post_import(rec, data, apply=True).json()
    assert again["items"] == 0 and again["applied"] is False and len(rec.get("/api/changes").json()["changes"]) == n_changes + 1
    # undo removes it all in one step
    assert rec.post("/api/undo").status_code == 200
    ws = rec.ws()
    assert ws["plans"] == ws["workouts"] == ws["sets"] == ws["zones"] == ws["types"] == []
    assert json.loads(rec.file_bytes())["plans"] == []


def test_api_blocking_errors_answer_422_with_the_same_body(api):
    rec = api("rec", empty_ws_dict())
    bad = export()
    next(w for w in bad["workouts"] if w["id"] == "wo_vo2")["blocks"][1]["set"] = "set_missing"
    r = post_import(rec, bad, apply=True)
    assert r.status_code == 422
    body = r.json()
    assert body["error"].endswith("that stop the import") and body["blocking"] >= 1 and body["applied"] is False
    assert body["rows"] and body["preview"] and any(i["blocking"] for i in body["issues"])      # the preview body, plus error
    assert rec.ws()["plans"] == []
    assert post_import(rec, bad).status_code == 200                                              # a preview still answers
    assert post_import(rec, {"format": "nope"}).status_code == 422
    assert post_import(rec, {"format": "alex-share", "schema": SCHEMA_VERSION + 1}).json()["error"].startswith("made by a newer")


def test_api_decisions_and_a_decision_on_a_non_clash_is_422(api):
    env = api("env", fixture_dict())
    data = changed_set(fixture_ws())
    pv = post_import(env, data).json()
    clash = [r for r in pv["rows"] if r["status"] == "clash"]
    assert {r["kind"] for r in clash} == {"set", "workout", "plan"} and all(r["action"] == "rename" for r in clash)
    bad = post_import(env, data, [{"kind": "set", "id": "set_race", "action": "skip"}])
    assert bad.status_code == 422 and "isn't a clash" in bad.json()["error"]
    r = post_import(env, data, [{"kind": "set", "id": "set_vo2_reps", "action": "rename", "new_id": "set_mine"}])
    assert r.status_code == 200 and {x["id"]: x for x in r.json()["rows"]}["set_vo2_reps"]["new_id"] == "set_mine"
    r = post_import(env, data, [{"kind": "set", "id": "set_vo2_reps", "action": "replace"}], apply=True)
    assert r.status_code == 200, r.text
    assert env.get("/api/sets/set_vo2_reps").json()["name"] == "Changed set"
    assert r.json()["label"].startswith("Import '10K in 4 weeks (sample)' (")


def test_api_import_needs_a_current_etag_and_the_5_mb_limit(api):
    rec = api("rec", empty_ws_dict())
    data = export()
    stale = rec.post("/api/exchange/import", {"file": data, "apply": True}, headers={"If-Match": "stale"})
    assert stale.status_code == 409 and rec.ws()["plans"] == []
    big = copy.deepcopy(HAND)
    big["description"] = "x" * (X.MAX_BYTES + 10)
    r = post_import(rec, big)
    assert r.status_code == 413 and "5 MB" in r.json()["error"]


def test_the_import_label_and_result_models_are_in_the_contract(api):
    env = api("env", empty_ws_dict())
    schemas = env.get("/openapi.json").json()["components"]["schemas"]
    assert {"rows", "issues", "assumptions", "preview", "file", "blocking", "items", "first"} <= set(schemas["ImportResult"]["properties"])
    assert {"kind", "id", "name", "status", "action", "new_id", "used_by"} <= set(schemas["ImportRow"]["properties"])
    assert "name" in schemas["ExchangeExportRequest"]["properties"] and "blocking" in schemas["ImportIssue"]["properties"]


# ----------------------------------------------------------------------------- wave 3a review fix pack (WP16, Nov 18, 2026)
def _refs(day):
    return set((day.get("overrides") or {}).keys()) | set(day.get("removed") or [])


def test_two_replaced_workouts_used_by_one_plan_keep_both_carries():
    ws = fixture_ws()
    plan = next(p for p in ws.plans if p.id == PLAN)
    before = {}
    for d in plan.days:
        if d.workout in ("wo_vo2", "wo_race"):
            before.setdefault(d.workout, set()).update(_refs(M.to_dict(d)))
    assert "b3" in before.get("wo_vo2", set()) and "b2" in before.get("wo_race", set()), "the fixture changed"
    data = export(ws, plans=(), workouts=("wo_vo2", "wo_race"), deps=True)
    gone = {"wo_vo2": "b3", "wo_race": "b2"}
    for w in data["workouts"]:
        if w["id"] in gone:
            w["blocks"] = [b for b in w["blocks"] if b["id"] != gone[w["id"]]]
    dec = [{"kind": "workout", "id": k, "action": "replace"} for k in gone]
    result, patches = run(ws, data, dec)
    assert result["blocking"] == 0
    plan_patches = [q for q in patches if q.path == ("plans", PLAN)]
    assert len(plan_patches) == 1                                      # one patch carrying both
    for d in plan_patches[0].after["days"]:
        if d.get("workout") in gone:
            assert gone[d["workout"]] not in _refs(d), d


def test_a_misspelled_profile_pace_blocks_but_a_known_missing_one_is_a_gap():
    data = copy.deepcopy(HAND)
    data["zones"] = [{"key": "ez", "pace": {"centre": {"from_profile": "threshhold"}}}]
    result, _ = run(X.reference_workspace(), data)
    assert result["blocking"] >= 1
    assert any("threshhold" in i["message"] and i["blocking"] and not i["profile_gap"] for i in result["issues"])
    ws = X.reference_workspace()
    ws.profile.run.paces.pop("mile", None)
    data["zones"] = [{"key": "ez", "pace": {"centre": {"from_profile": "mile"}}}]
    result, _ = run(ws, data)
    gaps = [i for i in result["issues"] if "'mile'" in i["message"]]
    assert gaps and all(i["profile_gap"] and not i["blocking"] for i in gaps)


@pytest.mark.parametrize("where, value", [("week", "1"), ("km", "abc"), ("weekday", 3)])
def test_a_plan_day_value_of_the_wrong_kind_is_a_problem_not_a_crash(where, value):
    data = copy.deepcopy(HAND)
    data["plans"][0]["days"][0][where] = value
    bundle, problems = X.parse_bundle(data, "run")
    assert any(p["where"]["kind"] == "plan" and p["severity"] == "error" for p in problems), problems
    assert not bundle.plans


@pytest.mark.parametrize("kind, field, value", [("zones", "name", ["x"]), ("types", "name", {"a": 1})])
def test_a_name_that_is_not_text_is_a_problem(kind, field, value):
    data = copy.deepcopy(HAND)
    data[kind][0][field] = value
    _bundle, problems = X.parse_bundle(data, "run")
    assert any("must be text" in p["message"] for p in problems), problems


def test_check_reports_a_wrong_kind_instead_of_a_traceback(tmp_path, capsys):
    data = copy.deepcopy(HAND)
    data["plans"][0]["days"][0]["week"] = "3"
    f = tmp_path / "bad.alex.json"
    f.write_text(json.dumps(data), encoding="utf-8")
    assert X.main(["check", str(f)]) == 1
    out = capsys.readouterr().out
    assert "whole number" in out and "Traceback" not in out


def test_a_plan_longer_than_the_limit_is_refused():
    data = copy.deepcopy(HAND)
    data["plans"][0]["weeks"] = 1_000_000
    bundle, problems = X.parse_bundle(data, "run")
    assert not bundle.plans and any(f"between 1 and {X.MAX_PLAN_WEEKS}" in p["message"] for p in problems)


def test_an_oversized_import_is_refused_before_it_is_read():
    from fastapi.testclient import TestClient
    from alex.api import create_app
    client = TestClient(create_app(), base_url="http://127.0.0.1")
    big = b'{"file": {}, "pad": "' + b"x" * (X.MAX_BYTES + 2 * 1024 * 1024) + b'"}'
    r = client.post("/api/exchange/import", content=big, headers={"content-type": "application/json"})
    assert r.status_code == 413 and "5 MB" in r.json()["error"]


def test_exporting_a_speed_type_brings_its_base_type():
    ws = fixture_ws()
    pair = next(((t.key, t.speed_type) for t in ws.types if t.speed_type), None)
    if pair is None:
        pytest.skip("the fixture has no speed type")
    base, speed = pair
    wo = next((w for w in ws.workouts if w.type == speed), None)
    if wo is None:
        wo = copy.deepcopy(ws.workouts[0])
        wo.id, wo.type = "wo_speedy", speed
        ws.workouts.append(wo)
    data = export(ws, plans=(), workouts=(wo.id,), deps=True)
    assert {base, speed} <= {t["key"] for t in data["types"]}
