"""QoL-20 (docs/data-model.md#workouts-and-sets, #profile-and-dated-changes, D-W288..D-W290): the new workout template.

Runs on the tracked fixture workspace (``wpd_env``); no Garmin. The reference output (a season without a template) is
checked by ``test_golden_workspace.py``.
"""
import copy

from alex import model as M
from alex import workout_template as WT
from alex.sports import get_sport
from alex.validate import validate

from conftest import wpd_data

TPL = {"type": "ga", "name_pattern": "{extras} · {dist}", "description": "Easy start", "fill_min_km": 2.0, "halfway": False,
       "blocks": [{"id": "b1", "kind": "step", "type": "Warm-up", "ends": "Fill", "share": 1, "target": "ga_cap"},
                  {"id": "b2", "kind": "set", "set": "set_strides"},
                  {"id": "b3", "kind": "step", "type": "Cool-down", "ends": "Distance", "km": 1.5, "target": "rec_cap"}]}


BASE_ERRORS = 1      # the fixture's own error: zone 'End HR' uses % of LTHR but the profile has no LTHR


def ws_of(data):
    ws, _d, _s = M.parse_workspace(M.dumps(data).encode("utf-8"))
    return ws


def tpl(**over):
    t = copy.deepcopy(TPL)
    t.update(over)
    return t


def get(env):
    r = env.get("/api/workout-template", params={"sport": "run"})
    assert r.status_code == 200, r.text
    return r.json()


def put(env, body):
    return env.put("/api/workout-template/run", body)


# ----------------------------------------------------------------------------- the built-in
def test_the_built_in_lives_in_the_sport_module_and_is_todays_default():
    d = get_sport("run").new_workout_default()
    assert (d.type, d.name_pattern, d.description, d.fill_min_km, d.halfway) == (None, "{extras} · {dist}", "", None, True)
    assert [(b.id, b.kind, b.type, b.ends, b.share) for b in d.blocks] == [("b1", "step", "Run", "Fill", 1)]
    assert get_sport("run").new_workout_default() is not d                      # a fresh object each call


def test_get_without_a_saved_template_gives_the_built_in_and_the_most_used_type(wpd_env):
    r = get(wpd_env)
    assert r["builtin"] is True and r["left_out"] == [] and r["issues"] == []
    assert r["template"]["type"] is None and r["template"]["halfway"] is True
    assert r["draft"]["type"] == "ga"                                          # the first of the four types used once
    assert [b["type"] for b in r["draft"]["blocks"]] == ["Run"]
    assert b"new_workout" not in wpd_env.file_bytes()


def test_an_unknown_sport_is_404(wpd_env):
    assert wpd_env.get("/api/workout-template", params={"sport": "rowing"}).status_code == 404
    assert wpd_env.put("/api/workout-template/rowing", tpl()).status_code == 404
    assert wpd_env.delete("/api/workout-template/rowing").status_code == 404


# ----------------------------------------------------------------------------- save, read, undo, reset
def test_put_saves_one_undoable_change_and_get_reads_it_back(wpd_env):
    before = wpd_env.file_bytes()
    r = put(wpd_env, tpl())
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["builtin"] is False and body["template"]["type"] == "ga" and body["template"]["halfway"] is False
    assert body["draft"]["fill_min_km"] == 2.0 and [b["id"] for b in body["draft"]["blocks"]] == ["b1", "b2", "b3"]
    assert wpd_env.ws()["settings"]["new_workout"]["run"]["description"] == "Easy start"
    assert get(wpd_env)["builtin"] is False
    assert wpd_env.get("/api/changes").json()["undo_label"] == "Set the new workout template"
    assert wpd_env.post("/api/undo").status_code == 200
    assert wpd_env.file_bytes() == before and get(wpd_env)["builtin"] is True
    assert wpd_env.post("/api/redo").status_code == 200 and get(wpd_env)["builtin"] is False


def test_the_set_block_gets_the_sets_defaults_when_saved(wpd_env):
    saved = put(wpd_env, tpl(blocks=[
        {"id": "b1", "kind": "step", "type": "Run", "ends": "Fill", "share": 1},
        {"id": "b2", "kind": "set", "set": "set_strides"}])).json()["template"]
    strides = next(b for b in saved["blocks"] if b["kind"] == "set")
    assert strides["params"]["unit"] == "m"                                     # D-W97: the pattern set's defaults, copied
    kept = put(wpd_env, tpl(blocks=[
        {"id": "b1", "kind": "step", "type": "Run", "ends": "Fill", "share": 1},
        {"id": "b2", "kind": "set", "set": "set_vo2_reps", "params": {"reps": 7, "length": 800}}])).json()["template"]
    assert kept["blocks"][1]["params"]["reps"] == 7


def test_a_null_type_is_kept_as_the_most_used_one(wpd_env):
    r = put(wpd_env, tpl(type=None))
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["template"]["type"] is None and body["draft"]["type"]
    assert body["issues"] == []


def test_reset_deletes_the_saved_template_in_one_undoable_change(wpd_env):
    put(wpd_env, tpl())
    r = wpd_env.delete("/api/workout-template/run")
    assert r.status_code == 200 and r.json()["builtin"] is True
    assert b"new_workout" not in wpd_env.file_bytes()                        # an empty map is left out of the file
    assert wpd_env.get("/api/changes").json()["undo_label"] == "Reset the new workout template to the built-in"
    n = len(wpd_env.get("/api/changes").json()["changes"])
    again = wpd_env.delete("/api/workout-template/run")                        # nothing saved: no change written
    assert again.status_code == 200 and again.json()["builtin"] is True
    assert len(wpd_env.get("/api/changes").json()["changes"]) == n
    assert wpd_env.post("/api/undo").status_code == 200 and get(wpd_env)["builtin"] is False


def test_the_write_rules_apply(wpd_env):
    assert wpd_env.put("/api/workout-template/run", tpl(), headers={"If-Match": '"stale"'}).status_code == 409


# ----------------------------------------------------------------------------- validation
def test_put_refuses_a_template_that_names_something_missing_or_breaks_a_block_rule(wpd_env):
    bad_set = tpl(blocks=[{"id": "b1", "kind": "step", "type": "Run", "ends": "Fill", "share": 1},
                          {"id": "b2", "kind": "set", "set": "set_nope"}])
    r = put(wpd_env, bad_set)
    assert r.status_code == 422 and any("unknown set 'set_nope'" in i["message"] for i in r.json()["issues"])
    assert r.json()["issues"][0]["where"]["field"] == "blocks.b2.set"
    bad_zone = tpl(blocks=[{"id": "b1", "kind": "step", "type": "Run", "ends": "Fill", "share": 1, "target": "nope"}])
    assert put(wpd_env, bad_zone).status_code == 422
    assert put(wpd_env, tpl(type="nope")).status_code == 422
    assert put(wpd_env, tpl(blocks=[{"id": "b1", "kind": "step", "type": "Run", "ends": "Distance", "km": 5}])).status_code == 422  # no Fill
    assert put(wpd_env, tpl(fill_min_km=-1)).status_code == 422
    assert b"new_workout" not in wpd_env.file_bytes()
    assert "unknown workout type 'nope'" in put(wpd_env, tpl(type="nope")).json()["error"]


# ----------------------------------------------------------------------------- PUT /api/settings keeps it
def test_put_settings_keeps_the_template_and_cannot_set_or_drop_it(wpd_env):
    put(wpd_env, tpl())
    s = copy.deepcopy(wpd_env.ws()["settings"])
    s["workspace_name"] = "Renamed"
    s.pop("new_workout")                                                       # a stale copy without the template
    assert wpd_env.put("/api/settings", s).status_code == 200
    assert wpd_env.ws()["settings"]["new_workout"]["run"]["fill_min_km"] == 2.0
    s["new_workout"] = {"run": tpl(description="sneaky")}
    assert wpd_env.put("/api/settings", s).status_code == 200
    assert wpd_env.ws()["settings"]["new_workout"]["run"]["description"] == "Easy start"
    assert wpd_env.ws()["settings"]["workspace_name"] == "Renamed"


# ----------------------------------------------------------------------------- a deleted set, zone or type
def test_where_used_lists_the_template_and_it_never_blocks_a_delete(wpd_env):
    assert wpd_env.get("/api/where-used", params={"kind": "set", "id": "set_strides"}).json()["templates"] == []
    put(wpd_env, tpl())
    wu = lambda kind, id_: wpd_env.get("/api/where-used", params={"kind": kind, "id": id_}).json()   # noqa: E731
    assert wu("set", "set_strides")["templates"] == ["run"]
    assert wu("zone", "ga_cap")["templates"] == ["run"]                         # a step's target
    assert wu("zone", "stride")["templates"] == ["run"]                         # through the set
    assert wu("type", "ga")["templates"] == ["run"]
    assert wu("set", "set_race")["templates"] == [] and wu("workout", "wo_ga")["templates"] == []


def new_set(env, id_):
    r = env.post("/api/sets", {"id": id_, "name": "Temp strides", "sport": "run", "kind": "Strides", "pattern": True, "sets": 1,
                               "segments": [{"reps": 4, "length": 100, "unit": "m", "target": "stride"}]})
    assert r.status_code == 201, r.text


def test_a_deleted_set_is_allowed_and_leaves_a_warning_and_a_leftout_note(wpd_env):
    new_set(wpd_env, "set_tmp")
    put(wpd_env, tpl(blocks=[{**b, "set": "set_tmp"} if b["kind"] == "set" else b for b in TPL["blocks"]]))
    r = wpd_env.delete("/api/sets/set_tmp")
    assert r.status_code == 200, r.text                                         # the template does not block the delete
    after = get(wpd_env)
    assert after["left_out"] == [{"kind": "set", "id": "set_tmp"}]
    assert [b["id"] for b in after["draft"]["blocks"]] == ["b1", "b3"]          # the set block is out of the draft
    assert [b["id"] for b in after["template"]["blocks"]] == ["b1", "b2", "b3"]  # the saved template is untouched
    msgs = [(i["severity"], i["where"]["kind"], i["where"]["field"], i["message"]) for i in after["issues"]]
    assert msgs and all(s == "warning" and k == "settings" for s, k, _f, _m in msgs)
    assert any(f == "new_workout.run.blocks.b2.set" and "unknown set 'set_tmp'" in m for _s, _k, f, m in msgs)
    assert any("new workout template" in m for _s, _k, _f, m in msgs)
    whole = wpd_env.get("/api/validate").json()
    assert whole["errors"] == BASE_ERRORS and any(i["where"]["field"] == "new_workout.run.blocks.b2.set" for i in whole["issues"])
    assert wpd_env.get("/api/workspace").status_code == 200                      # the workspace still opens and saves
    assert wpd_env.put("/api/settings", wpd_env.ws()["settings"]).status_code == 200


def test_a_deleted_type_falls_back_to_the_most_used_one(wpd_env):
    types = wpd_env.get("/api/types").json()
    extra = {"key": "tmp_type", "name": "Temp", "sport": "run", "color": "#CCCCCC", "quality": False}
    assert wpd_env.put("/api/types", types + [extra]).status_code == 200
    put(wpd_env, tpl(type="tmp_type"))
    assert wpd_env.put("/api/types", types).status_code == 200                  # the template does not block it
    after = get(wpd_env)
    assert after["left_out"] == [{"kind": "type", "id": "tmp_type"}]
    assert after["draft"]["type"] and after["draft"]["type"] != "tmp_type"
    assert any(i["where"]["field"] == "new_workout.run.type" for i in after["issues"])


def test_a_deleted_zone_clears_a_steps_target_and_says_so(wpd_env):
    put(wpd_env, tpl(blocks=[{"id": "b1", "kind": "step", "type": "Run", "ends": "Fill", "share": 1, "target": "jog"}]))
    # the zone is used by sets too, so rewrite them first, then drop it
    ws = ws_of(wpd_env.ws())
    ws.zones = [z for z in ws.zones if z.key != "jog"]
    draft, builtin, gone = WT.start_draft(ws, "run")
    assert builtin is False and gone == [{"kind": "zone", "id": "jog"}]
    assert draft.blocks[0].target is None and draft.blocks[0].type == "Run"     # the step stays, the target goes
    assert any(i.where.field == "new_workout.run.blocks.b1.target" and i.severity == "warning" for i in validate(ws))


def test_an_empty_repeat_goes_and_the_clean_up_never_touches_the_stored_template():
    ws = ws_of(wpd_data())
    ws.settings.new_workout = {"run": M.from_dict(M.WorkoutTemplate, {"blocks": [
        {"id": "b1", "kind": "step", "type": "Run", "ends": "Fill", "share": 1},
        {"id": "b2", "kind": "repeat", "reps": 2, "blocks": [{"id": "b3", "kind": "set", "set": "set_gone"}]}]})}
    draft, builtin, gone = WT.start_draft(ws, "run")
    assert [b.id for b in draft.blocks] == ["b1"] and gone == [{"kind": "set", "id": "set_gone"}]
    assert [b.id for b in ws.settings.new_workout["run"].blocks] == ["b1", "b2"]


# ----------------------------------------------------------------------------- only New workout uses it
def test_only_new_workout_uses_the_template(wpd_env):
    put(wpd_env, tpl(description="from the template", halfway=False))
    made = wpd_env.post("/api/workouts", {"id": "", "name": "Plain", "sport": "run", "type": "ga", "name_pattern": "Plain",
                                          "blocks": [{"id": "b1", "kind": "step", "type": "Run", "ends": "Fill", "share": 1}]})
    assert made.status_code == 201 and made.json()["description"] == "" and made.json()["halfway"] is False
    dup = wpd_env.post("/api/workouts", {**made.json(), "id": "", "name": "Copy"})
    assert dup.status_code == 201 and dup.json()["description"] == ""


# ----------------------------------------------------------------------------- units, share files, schema
def test_the_template_is_stored_in_km_whatever_the_display_unit(wpd_env):
    assert put(wpd_env, tpl(fill_min_km=1.609)).status_code == 200
    s = wpd_env.ws()["settings"]
    assert wpd_env.post("/api/settings/units", {"units": "imperial", "apply": True}).status_code == 200
    assert wpd_env.ws()["settings"]["new_workout"]["run"]["fill_min_km"] == 1.609
    assert get(wpd_env)["template"]["fill_min_km"] == 1.609


def test_the_template_never_travels_in_a_share_file(wpd_env):
    put(wpd_env, tpl(description="MY-TEMPLATE-MARKER"))
    r = wpd_env.post("/api/exchange/export", {"workouts": ["wo_ga"]})
    assert r.status_code in (200, 201), r.text
    assert "MY-TEMPLATE-MARKER" not in r.text and "new_workout" not in r.text


def test_a_workspace_without_a_template_validates_clean_and_round_trips(wpd_env):
    assert wpd_env.get("/api/validate").json()["errors"] == BASE_ERRORS
    ws = ws_of(wpd_data())
    assert [i for i in validate(ws) if i.where.kind == "settings"] == []
