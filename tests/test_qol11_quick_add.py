"""QoL-11 quick add (Tier B, docs/user-guide.md#quick-add): the grammar read by ``alex.quick_add.parse`` and the
read-only ``POST /api/preview/quick-add``.

Self-contained: the data is ``tests/fixtures/workspace_wpd.json`` (tracked, read only) plus a few workouts and sets added
in memory so the shorthand of the old workbook ("TEMPO 30min 14", "MP 16km 26", "MLR 19") has something to name. Nothing
here writes a workspace except the API test's own throw-away folder.
"""
import copy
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

from alex import model as M  # noqa: E402
from alex import quick_add as Q  # noqa: E402

WPD = TESTS / "fixtures" / "workspace_wpd.json"


def wpd() -> dict:
    return json.loads(WPD.read_text(encoding="utf-8"))


def _seg(reps, length, unit, target, recovery):
    return {"reps": reps, "length": length, "unit": unit, "target": target, "note": None, "recovery": recovery}


def _set(sid, name, kind, pattern, segs, sets=1):
    return {"id": sid, "name": name, "sport": "run", "kind": kind, "pattern": pattern, "sets": sets,
            "skip_last_recovery": True, "between_sets": None, "name_override": None, "segments": segs}


def _wo(wid, name, type_, blocks, pattern="{main}{extras} · {km} km"):
    return {"id": wid, "name": name, "sport": "run", "type": type_, "name_pattern": f"{name} {pattern}",
            "description": "", "fill_min_km": None, "halfway": False, "blocks": blocks}


WU = {"id": "b1", "kind": "step", "type": "Warm-up", "ends": "Fill", "share": 1, "target": "ga_cap"}
CD = {"id": "b9", "kind": "step", "type": "Cool-down", "ends": "Fill", "share": 1, "target": "rec_cap"}


def alexish() -> dict:
    """The fixture plus the old workbook's names: TEMPO (a Tempo pattern in minutes), MP (a Race pace pattern in km),
    MLR (no main set), HILLS (a fixed Hill repeats set, no pattern of that kind) and a "Strides" pattern with defaults."""
    d = wpd()
    d["types"] += [
        {"key": "threshold", "name": "Lactate threshold", "sport": "run", "color": "#F4B183", "quality": True,
         "default_zone": "ga_cap", "main_kinds": ["Tempo"]},
        {"key": "mp", "name": "Marathon-pace run", "sport": "run", "color": "#BDD7EE", "quality": True,
         "default_zone": "ga_cap", "main_kinds": ["Race pace"]},
        {"key": "mlr", "name": "Medium-long run", "sport": "run", "color": "#A9D08E", "quality": True,
         "default_zone": "ga_cap"},
        {"key": "hills", "name": "Hill repeats", "sport": "run", "color": "#C9A0DC", "quality": True,
         "default_zone": "ga_cap", "main_kinds": ["Hill repeats"]},
    ]
    d["sets"] += [
        _set("set_tempo", "Tempo", "Tempo", True, [_seg(None, 20, "min", "lt", {"by": "Time", "time": "3:00", "target": "jog"})]),
        _set("set_mp", "MP block", "Race pace", True, [_seg(None, 13, "km", "tempo_hm", None)]),
        _set("set_hill75", "6×75 s", "Hill repeats", False, [_seg(6, 75, "s", "lt", {"by": "Time", "time": "2:00", "target": "jog"})]),
        _set("set_std_strides", "Strides", "Strides", True, [_seg(6, 100, "m", "stride", {"by": "Distance", "km": 0.1, "target": "jog"})]),
    ]
    d["workouts"] += [
        _wo("wo_tempo", "TEMPO", "threshold", [WU, {"id": "b2", "kind": "set", "set": "set_tempo", "params": {"length": 20}, "main": True}, CD]),
        _wo("wo_mp", "MP", "mp", [WU, {"id": "b2", "kind": "set", "set": "set_mp", "params": {"length": 13}, "main": True}, CD]),
        _wo("wo_mlr", "MLR", "mlr", [{"id": "b1", "kind": "step", "type": "Run", "ends": "Fill", "share": 1, "target": "ga_cap"}],
            pattern="{extras} · {km} km"),
        _wo("wo_hills", "HILLS", "hills", [WU, {"id": "b2", "kind": "set", "set": "set_hill75", "main": True}, CD]),
    ]
    return d


@pytest.fixture(scope="module")
def ws():
    return M.load_workspace(alexish())


def parse(ws, text, **kw):
    kw.setdefault("km", 10)
    return Q.parse(ws, text, **kw)


def errors(res):
    return [i["message"] for i in res["issues"] if i["severity"] == "error"]


def warnings(res):
    return [i["message"] for i in res["issues"] if i["severity"] == "warning"]


def part(res, role):
    return next((u for u in res["understood"] if u["role"] == role), None)


def ok(res):
    assert res["fill"] is not None, res["issues"]
    assert not errors(res), errors(res)
    return res["fill"]


# ============================================================================= accepted
def test_a_type_with_one_workout_and_the_total(ws):
    res = parse(ws, "GA 10")
    f = ok(res)
    assert f == {"workout": "wo_ga", "km": 10.0, "duration": None, "overrides": {}, "removed": [], "added": [], "slot": None}
    w = part(res, "workout")
    assert w["text"] == "General aerobic" and w["via"] == "type" and w["detail"] == "GA" and w["source"] == "GA"
    assert part(res, "km")["text"] == "10" and part(res, "km")["via"] is None
    assert res["name"].endswith("GA · 10 km") and res["km"] == 10 and res["est_duration_sec"] > 0


def test_the_example_of_the_plan_vo2_5x1000_13_is_the_library_workout(ws):
    res = parse(ws, "VO2 5x1000 13")
    f = ok(res)
    assert f["workout"] == "wo_vo2" and f["km"] == 13 and f["overrides"] == {}      # 5×1000 is already the library's
    main = part(res, "main_set")
    assert main["text"] == "5×1000 m" and main["set"] == "VO2 reps" and main["unchanged"] is True
    assert "VO2 5×1000 m · 13 km" in res["name"]


@pytest.mark.parametrize("text", ["VO2 6x800 13", "vo2 6 x 800 m 13", "VO2 6×800m 13", "VO2  6*800   13km"])
def test_a_shape_changes_the_main_pattern_and_spacing_or_case_does_not_matter(ws, text):
    f = ok(parse(ws, text))
    assert f["overrides"] == {"b3": {"params": {"reps": 6, "length": 800.0}}} and f["km"] == 13


def test_sets_by_reps_by_length_a_time_unit_and_a_recovery_percent(ws):
    assert ok(parse(ws, "VO2 2x4x400 12"))["overrides"]["b3"]["params"] == {"sets": 2, "reps": 4, "length": 400.0}
    assert ok(parse(ws, "VO2 5x3min 13"))["overrides"]["b3"]["params"] == {"length": 3.0, "unit": "min"}
    res = parse(ws, "VO2 13 80%")
    assert ok(res)["overrides"] == {"b3": {"params": {"recovery_pct": 80.0}}}
    assert "80% rec" in part(res, "main_set")["text"]


def test_a_set_of_the_main_set_s_kind_named_becomes_the_main_set(ws):
    res = parse(ws, "VO2 Ladder 14")
    assert ok(res)["overrides"] == {"b3": {"set": "set_ladder"}}
    assert part(res, "main_set")["set"] == "Ladder"


def test_a_time_pattern_and_a_km_pattern(ws):
    assert ok(parse(ws, "TEMPO 30min 14"))["overrides"] == {"b2": {"params": {"length": 30.0}}}
    for text in ("MP 16km 26", "MP 26 16km", "MP 16 26"):           # the one with a unit, else the first (a km set)
        f = ok(parse(ws, text))
        assert f["km"] == 26 and f["overrides"] == {"b2": {"params": {"length": 16.0}}}, text


def test_plus_adds_a_set_after_the_last_block_before_the_cool_down(ws):
    res = parse(ws, "GA 10 + 6 strides")
    f = ok(res)
    assert f["added"] == [{"after": "b1", "block": {"id": "d1", "kind": "set", "set": "set_std_strides", "params": {
        "sets": 1, "reps": 6, "length": 100, "unit": "m", "recovery_km": 0.1}}}]
    assert part(res, "extra")["text"] == "6 strides" and "+ 6 strides" in res["name"]
    f = ok(parse(ws, "TEMPO 14 + strides 8x100"))
    assert f["added"][0]["after"] == "b2" and f["added"][0]["block"]["params"]["reps"] == 8


def test_plus_on_a_set_the_workout_already_has_changes_it(ws):
    f = ok(parse(ws, "VO2 13 + 6x100 strides"))                    # VO2 holds the fixed "4 strides": now 6 of the pattern
    assert f["added"] == [] and f["overrides"]["b2"]["set"] == "set_std_strides"
    assert f["overrides"]["b2"]["params"]["reps"] == 6
    res = parse(ws, "VO2 13 strides")                              # named without a shape: the workout's own stays
    assert ok(res)["overrides"] == {} and part(res, "extra")["unchanged"] is True


@pytest.mark.parametrize("text", ["VO2 13 - strides", "VO2 13 no strides", "VO2 13 -4 strides", "VO2 13 without strides"])
def test_minus_leaves_a_set_out(ws, text):
    res = parse(ws, text)
    assert ok(res)["removed"] == ["b2"] and part(res, "removed")["text"] == "4 strides"
    assert "(no strides)" in res["name"]


def test_time_of_day_prefix_initials_decimal_comma(ws):
    assert ok(parse(ws, "GA 10 pm"))["slot"] == "pm"
    res = parse(ws, "Long pro 18")
    assert ok(res)["workout"] == "wo_long_prog" and part(res, "workout")["via"] == "prefix"
    assert ok(parse(ws, "Medium-long run 19"))["workout"] == "wo_mlr"          # the type's name
    assert ok(parse(ws, "mlr 19"))["workout"] == "wo_mlr"
    assert ok(parse(ws, "GA 13,5"))["km"] == 13.5
    assert ok(parse(ws, "GA 10 + hs"))["added"][0]["block"]["set"] == "set_hills_6x12"   # initials of "Hill sprints 6×12 s"


def test_the_editor_s_own_values_are_kept_and_said(ws):
    res = parse(ws, "VO2 6x800", km=12)
    f = ok(res)
    assert f["km"] is None and res["km"] == 12
    assert part(res, "km") == {"role": "km", "text": "12", "source": "", "via": "current"}
    res = parse(ws, "14", workout="wo_vo2")
    assert ok(res)["workout"] == "wo_vo2" and part(res, "workout")["via"] == "current"
    res = parse(ws, "6x800 13", workout="wo_vo2")
    assert ok(res)["overrides"] == {"b3": {"params": {"reps": 6, "length": 800.0}}}


def test_parse_never_changes_the_workspace(ws):
    before = M.dumps(ws)
    for text in ("VO2 6x800 13 + 6 strides - strides pm", "GA 10 + 6 strides", "foo", "VO2 Ladder 14"):
        parse(ws, text)
    assert M.dumps(ws) == before


# ============================================================================= ambiguous: said, never guessed
def test_a_type_with_several_workouts_is_ambiguous_and_suggests_them():
    d = alexish()
    d["workouts"].append(_wo("wo_ga2", "GA strides", "ga", [{"id": "b1", "kind": "step", "type": "Run", "ends": "Fill", "share": 1}]))
    res = Q.parse(M.load_workspace(d), "GA 10", km=10)
    assert res["fill"] is None
    assert "could be several workouts" in errors(res)[0] and "General aerobic" in errors(res)[0] and "GA strides" in errors(res)[0]
    res = Q.parse(M.load_workspace(d), "GA", km=10)
    assert {s["label"] for s in res["suggestions"]} >= {"General aerobic", "GA strides"}


def test_an_ambiguous_set_name_lists_the_sets(ws):
    res = parse(ws, "GA 10 + hill")
    assert res["fill"] is None and "could be several sets" in errors(res)[0]
    assert "Hill sprints (pattern)" in errors(res)[0] and "Hill sprints 6×12 s" in errors(res)[0]


def test_two_bare_distances_for_a_set_in_metres_ask_which_is_the_total(ws):
    res = parse(ws, "VO2 13 6 strides")
    assert res["fill"] is None and "which is the total" in errors(res)[0] and "+ 6 strides" in errors(res)[0]
    res = parse(ws, "GA 10 6 strides")
    assert res["fill"] is None and "which is the total" in errors(res)[0]


def test_a_far_shape_is_a_warning_that_still_fills(ws):
    res = parse(ws, "VO2 2x5 13")
    assert res["fill"] is not None and "far from its usual 1000 m" in warnings(res)[0]
    assert "2x5x1000" in warnings(res)[0]


# ============================================================================= rejected
@pytest.mark.parametrize("text, message", [
    ("foo 10", "isn't a workout or a type of yours"),
    ("VO2 13 Ladr", "Did you mean “Ladder”"),
    ("VO2 13 bar", "isn't a set of yours"),
    ("GA 5x1000 10", "has no main set"),
    ("MLR 20min 19", "has no main set"),
    ("VO2 13 14 15", "Too many distances"),
    ("GA 0.2", "out of range"),
    ("GA 400", "out of range"),
    ("VO2 2x(1200-800) 13", "isn't the name of one of your sets"),
    ("VO2 Ladder 6x800 13", "is a fixed set"),
    ("HILLS 8x60s 12", "None of your Hill repeats sets gives “8x60s”. Create it in Sets"),
    ("TEMPO 14 80%", "recovery isn't a % of the rep"),
    ("GA 10 am pm", "Two times of day"),
    ("VO2 6x800 5x1000 13", "Two main-set shapes"),
    ("VO2 13 - VO2 reps", "main set: it can't be left out"),
    ("VO2 5x1000 4", "use at least"),                              # the engine's own check (the fills don't fit)
    ("GA 10 +", "“+” needs a set after it"),
    ("VO2 6x800yd 13", "isn't"),
    ("GA VO2 10", "a session has one workout"),
])
def test_rejected_inputs_say_why_and_never_fill(ws, text, message):
    res = parse(ws, text)
    assert res["fill"] is None, (text, res["fill"])
    assert any(message in m for m in errors(res)), (text, errors(res))


def test_a_fixed_main_set_with_its_own_shape_is_kept_and_the_first_word_must_be_known(ws):
    res = parse(ws, "HILLS 6x75s 12")
    assert ok(res)["overrides"] == {} and part(res, "main_set")["text"].startswith("6×75")
    res = Q.parse(ws, "13")
    assert res["fill"] is None and "isn't a workout or a type" in errors(res)[0]
    res = Q.parse(ws, "VO2")                                       # no distance anywhere: the run needs one
    assert res["fill"] is None and "Type the total distance" in errors(res)[0]


def test_leaving_out_a_set_the_workout_lacks_is_a_warning(ws):
    res = parse(ws, "GA 10 - strides")
    assert ok(res)["removed"] == [] and "has no Strides to leave out" in warnings(res)[0]


# ============================================================================= suggestions and examples
def test_suggestions_for_the_first_word_are_your_workouts_by_use(ws):
    res = parse(ws, "")
    names = [s["label"] for s in res["suggestions"]]
    assert names[0] in ("General aerobic", "VO2") and set(names) <= {w.name for w in ws.workouts}
    res = parse(ws, "VO")
    assert res["suggestions"][0]["label"] == "VO2" and res["replace"] == {"start": 0, "end": 2}
    res = parse(ws, "Marat")
    assert [s["label"] for s in res["suggestions"]] == ["MP"] and res["suggestions"][0]["via"] == "Marathon-pace run"
    res = parse(ws, "VO2 13", cursor=2)                              # the caret in the workout: workouts again
    assert res["suggestions"][0]["label"] == "VO2" and res["replace"]["start"] == 0


def test_suggestions_after_a_workout_come_from_your_sets_and_past_sessions(ws):
    res = parse(ws, "VO2 ")
    kinds = {(s["kind"], s["insert"]) for s in res["suggestions"]}
    assert ("km", "11") in kinds and ("km", "12") in kinds                         # the fixture's VO2 sessions
    assert ("shape", "5x1000 65%") in kinds                                          # one of them at 65 % recovery
    res = parse(ws, "GA 10 + ")
    labels = [s["label"] for s in res["suggestions"]]
    assert "Strides" in labels and res["replace"] == {"start": 8, "end": 8}
    res = parse(ws, "VO2 13 + st")
    assert {s["label"] for s in res["suggestions"]} == {"Strides", "Strides (pattern)"}
    res = parse(ws, "VO2 13 L")
    assert res["suggestions"][0]["label"] == "Ladder" and res["suggestions"][0]["via"] == "main"
    res = parse(ws, "VO2 13 p")
    assert ("slot", "pm") in {(s["kind"], s["insert"]) for s in res["suggestions"]}


def test_examples_are_made_of_your_own_workouts(ws):
    ex = parse(ws, "")["examples"]
    assert len(ex) == 2 and all(ok(parse(ws, x)) for x in ex)


# ============================================================================= the grammar's pieces
def test_tokens_and_keys():
    assert Q.normalise("VO2 5 x 1000 m 13 +6 strides -hs 70 %") == "VO2 5x1000m 13  + 6 strides - hs 70%"
    assert Q.normalise("2x( 1200 - 800 )") == "2x(1200-800)"
    assert Q.shape_key("2×(1200-800-800 m)") == "2x(1200-800-800)" and Q.shape_key("6×800 m") == "6x800"
    assert Q.loose("RP-SPEED") == "rpspeed" and Q.initials("Hill sprints 6×12 s") == "hs" and Q.initials("GA") == ""
    kinds = [t.kind for t in Q.tokenize("5x1000 13 80% + strides - am 2x(1200-800)")]
    assert kinds == ["shape", "num", "pct", "plus", "word", "minus", "word", "shape"]
    assert Q._number("1,000") == 1000 and Q._number("13,5") == 13.5


# ============================================================================= the API
@pytest.fixture
def api(tmp_path, clock):
    pytest.importorskip("fastapi")
    pytest.importorskip("httpx")
    import warnings as w
    from fastapi.testclient import TestClient
    from alex.api import create_app
    from alex.appstate import AppState
    from conftest import BASE_URL, Env
    folder = tmp_path / "data"
    folder.mkdir()
    (folder / "workspace.json").write_text(json.dumps(alexish(), ensure_ascii=False, indent=1), encoding="utf-8")
    state = AppState(cfg_dir=tmp_path / "cfg", clock=clock, rng=random.Random(11), host="PC", session="s-qa")
    state.open_folder(folder, remember=False)
    with w.catch_warnings():
        w.simplefilter("ignore")
        client = TestClient(create_app(state), base_url=BASE_URL)
    yield Env(client, state, folder, clock, tmp_path)
    state.close()


def test_api_reads_and_never_writes_then_the_fill_saves_through_the_calendar(api):
    etag, raw = api.etag(), api.file_bytes()
    changes = api.get("/api/changes").json()
    r = api.post("/api/preview/quick-add", {"text": "VO2 6x800 13 + 6 strides pm", "date": "2026-11-26", "km": 10})
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["fill"]["workout"] == "wo_vo2" and body["fill"]["slot"] == "pm" and body["issues"] == []
    assert "6×800 m" in body["name"] and body["replace"] == {"start": 25, "end": 27}
    assert api.etag() == etag and api.file_bytes() == raw and api.get("/api/changes").json() == changes
    # the editor's Save: one POST of the draft the fill made (same validation, etag and undo as any edit)
    fill = body["fill"]
    entry = {"id": "", "date": "2026-11-26", "sport": "run", "workout": fill["workout"], "km": fill["km"],
             "overrides": fill["overrides"], "removed": fill["removed"], "added": fill["added"], "slot": fill["slot"]}
    saved = api.post("/api/calendar", entry, headers={"If-Match": etag})
    assert saved.status_code == 201, saved.text
    row = next(x for x in api.get("/api/calendar?resolved=true").json() if x["id"] == saved.json()["id"])
    assert row["name"] == body["name"]
    assert api.post("/api/undo").status_code == 200
    assert all(e["id"] != saved.json()["id"] for e in api.calendar())


def test_api_errors_and_bounds(api):
    r = api.post("/api/preview/quick-add", {"text": "VO2 6x800yd 13"})
    assert r.status_code == 200 and r.json()["fill"] is None and r.json()["issues"][0]["where"] == {
        "kind": "request", "id": None, "field": "text"}
    assert api.post("/api/preview/quick-add", {"text": "GA 10", "cursor": -1}).status_code == 422
    assert api.post("/api/preview/quick-add", {"text": "x" * 201}).status_code == 422
    r = api.post("/api/preview/quick-add", {"text": "12", "workout": "wo_nope"})     # an unknown current workout is ignored
    assert r.status_code == 200 and r.json()["fill"] is None
    r = api.post("/api/preview/quick-add", {"text": "GA 10", "cursor": 999})          # a caret past the end is the end
    assert r.status_code == 200 and r.json()["replace"]["end"] == 5
