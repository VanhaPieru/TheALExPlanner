"""QoL-22 (docs/architecture.md#ai-access): the batch endpoint, through the API (TestClient over a copy of the tracked
``workspace_wpd.json``; the conftest clock is Oct 22, 2026). Every operation of the vocabulary, preview = apply, one
undo, the stale etag, the previews kept, the limits, the frozen and past-date refusals, the change log's "by AI", the
backup and Settings → AI access. Nothing here touches a real data or config folder (``isolated_user``)."""
import json

import pytest

pytest.importorskip("fastapi")
pytest.importorskip("httpx")

AI = {"X-Alex-Client": "mcp; tests"}


def preview(env, ops, label="Test batch", strict=False, headers=AI):
    r = env.post("/api/batch/preview", {"label": label, "ops": ops, "strict": strict}, headers=headers)
    assert r.status_code == 200, r.text
    return r.json()


def apply(env, p, headers=AI, if_match=None):
    return env.post("/api/batch/apply", {"preview_id": p["preview_id"]},
                    headers={**headers, "If-Match": if_match or p["etag"]})


def data(env):
    return json.loads(env.file_bytes())


def cal(env):
    return {e["id"]: e for e in env.ws()["calendar"]}


# ----------------------------------------------------------------------------- preview and apply
def test_preview_writes_nothing_and_apply_writes_exactly_the_preview_as_one_undo(wpd_env):
    env = wpd_env
    before = env.file_bytes()
    p = preview(env, [{"op": "add_session", "date": "2026-11-27", "workout": "wo_ga", "km": 9, "ref": "$new"},
                      {"op": "move_session", "id": "c_q1w2e3", "to": "2026-11-26"},
                      {"op": "edit_session", "id": "$new", "fields": {"note": "easy"}}])
    assert env.file_bytes() == before                                   # a preview is a read
    assert p["label"] == "Claude: Test batch" and p["can_apply"] and p["refused"] == []
    assert p["athlete"] is None or p["athlete"]["id"]
    assert p["summary"]["sessions"] == {"added": 1, "changed": 0, "moved": 1, "removed": 0}
    new_id = p["refs"]["$new"]
    row = next(r for r in p["diff"] if r["id"] == new_id)
    assert row["change"] == "added" and row["session"]["date_after"] == "2026-11-27" and row["session"]["km_after"] == 9
    assert row["session"]["name_after"]                                 # the Garmin name, resolved
    weeks = {w["week_start"]: w for w in p["summary"]["km_by_week"]}
    assert weeks["2026-11-23"]["km_after"] == weeks["2026-11-23"]["km_before"] + 9
    r = apply(env, p)
    assert r.status_code == 200, r.text
    res = r.json()
    assert res["change"]["by"] == "ai" and res["change"]["label"] == "Claude: Test batch" and res["backup"]
    c = cal(env)
    assert c[new_id]["date"] == "2026-11-27" and c[new_id]["note"] == "easy" and c["c_q1w2e3"]["date"] == "2026-11-26"
    ch = env.get("/api/changes").json()
    assert ch["undo_label"] == "Claude: Test batch" and ch["changes"][-1]["by"] == "ai"
    assert env.post("/api/undo").status_code == 200                     # ONE undo reverts the whole batch
    assert new_id not in cal(env) and cal(env)["c_q1w2e3"]["date"] == "2026-11-25"
    assert env.post("/api/redo").status_code == 200
    assert cal(env)[new_id]["note"] == "easy"


def test_preview_equals_what_apply_writes(wpd_env):
    """The preview's diff is computed on Store.check_change's result: after apply, the file says exactly that."""
    env = wpd_env
    ops = [{"op": "scale_km", "from": "2026-11-23", "to": "2026-12-31", "factor": 0.9},
           {"op": "set_week", "monday": "2026-11-30", "label": "Build", "phase": "Build"},
           {"op": "save_workout", "ref": "$t", "workout": {
               "name": "Tempo 20", "type": "ga", "name_pattern": "Tempo 20{extras} · {dist}", "blocks": [
                   {"id": "b1", "kind": "step", "type": "Warm-up", "ends": "Fill", "share": 1},
                   {"id": "b2", "kind": "step", "type": "Run", "ends": "Time", "time": "20:00"},
                   {"id": "b3", "kind": "step", "type": "Cool-down", "ends": "Fill", "share": 1}]}},
           {"op": "add_session", "date": "2026-12-02", "workout": "$t", "km": 10}]
    p = preview(env, ops, strict=True)
    assert p["can_apply"] and p["refused"] == [], p["refused"]
    assert p["summary"]["library"]["added"] == 1 and p["summary"]["sessions"]["added"] == 1
    from alex import ops as O
    before = data(env)
    assert apply(env, p).status_code == 200
    after = data(env)
    got = O.workspace_diff(before, after)
    want = [{k: v for k, v in r.items() if k != "session"} for r in p["diff"]]
    key = lambda r: (r["kind"], r["id"])                                # noqa: E731
    assert sorted(got, key=key) == sorted(want, key=key)


def test_a_stale_etag_gives_409_and_nothing_is_written(wpd_env):
    env = wpd_env
    p = preview(env, [{"op": "delete_session", "id": "c_q1w2e3"}])
    # the user edits in the browser meanwhile
    e = env.get("/api/calendar/c_7f3a9c01").json()
    assert env.put("/api/calendar/c_7f3a9c01", {**e, "note": "hi"}).status_code == 200
    r = apply(env, p)
    assert r.status_code == 409 and r.json()["detail"]["preview"] == "stale" and "preview again" in r.json()["error"]
    assert "c_q1w2e3" in cal(env)
    # an If-Match that isn't the preview's is stale too
    p2 = preview(env, [{"op": "delete_session", "id": "c_q1w2e3"}])
    assert apply(env, p2, if_match="nope").status_code == 409


def test_previews_expire_are_used_once_and_are_per_athlete_and_per_day(wpd_env):
    env = wpd_env
    p = preview(env, [{"op": "delete_session", "id": "c_q1w2e3"}])
    assert apply(env, p).status_code == 200
    r = apply(env, p, if_match=env.etag())
    assert r.status_code == 409 and r.json()["detail"]["preview"] == "expired"           # one use
    assert env.post("/api/batch/apply", {"preview_id": "bp_unknown"}, headers=AI).json()["detail"]["preview"] == "expired"
    p = preview(env, [{"op": "delete_session", "id": "c_7f3a9c01"}])
    env.clock.now = env.clock.now.replace(minute=59)                    # still the same day, 29 minutes later
    assert apply(env, p).json()["detail"]["preview"] == "expired"       # 15 minutes
    p = preview(env, [{"op": "delete_session", "id": "c_7f3a9c01"}])
    env.clock.set(2026, 10, 23, 0, 1)                                   # the date changed: a day may have frozen
    assert apply(env, p).json()["detail"]["preview"] == "expired"
    p = preview(env, [{"op": "delete_session", "id": "c_7f3a9c01"}])
    env.state.batch_previews._items[p["preview_id"]].athlete = "a-00000000"
    assert apply(env, p).json()["detail"]["preview"] == "athlete"
    for _ in range(6):                                                  # only the last 5 are kept
        last = preview(env, [{"op": "delete_session", "id": "c_7f3a9c01"}])
    assert len(env.state.batch_previews._items) == 5 and last["preview_id"] in env.state.batch_previews._items


def test_a_preview_works_read_only_and_its_apply_answers_423(make_env, tmp_path):
    from alex.store import Store
    from conftest import wpd_data
    folder = tmp_path / "shared"
    Store(folder).create(wpd_data())
    a = make_env(folder=folder, name="a", host="PC-A")
    b = make_env(folder=folder, name="b", host="PC-B")                  # the lock is A's: B is read-only
    assert b.get("/api/lock").json()["read_only"]
    p = preview(b, [{"op": "delete_session", "id": "c_q1w2e3"}])
    assert p["can_apply"]
    assert apply(b, p).status_code == 423
    assert a.get("/api/calendar/c_q1w2e3").status_code == 200


# ----------------------------------------------------------------------------- refusals
def test_frozen_and_past_days_are_refused_and_strict_blocks_the_apply(wpd_env):
    env = wpd_env
    p = preview(env, [{"op": "edit_session", "id": "c_3k9x2m", "fields": {"km": 12}},              # frozen
                      {"op": "add_session", "date": "2026-10-20", "workout": "wo_ga", "km": 8},     # past
                      {"op": "move_session", "id": "c_q1w2e3", "to": "2026-10-01"},                # onto a past date
                      {"op": "add_session", "date": "2029-01-01", "workout": "wo_ga", "km": 8},     # > 2 years
                      {"op": "delete_session", "id": "c_nope"},                                     # unknown
                      {"op": "unfreeze", "id": "c_3k9x2m"},                                         # not in the vocabulary
                      {"op": "add_session", "date": "2026-11-28", "workout": "wo_ga", "km": 6}], strict=True)
    refused = {r["index"]: r["error"] for r in p["refused"]}
    assert sorted(refused) == [0, 1, 2, 3, 4, 5]
    assert "frozen" in refused[0] and "past" in refused[1] and "past" in refused[2] and "two years" in refused[3]
    assert "no calendar entry" in refused[4] and "unknown operation" in refused[5]
    assert p["summary"]["sessions"]["added"] == 1 and not p["can_apply"]
    r = apply(env, p)
    assert r.status_code == 409 and r.json()["detail"]["preview"] == "refused"
    p = preview(env, [{"op": "edit_session", "id": "c_3k9x2m", "fields": {"km": 12}},
                      {"op": "add_session", "date": "2026-11-28", "workout": "wo_ga", "km": 6}])
    assert p["can_apply"]                                                # not strict: the rest applies
    assert apply(env, p).status_code == 200
    assert cal(env)["c_3k9x2m"]["km"] == 10


def test_limits(wpd_env, monkeypatch):
    env = wpd_env
    r = env.post("/api/batch/preview", {"label": "x", "ops": [{"op": "delete_session", "id": "c_q1w2e3"}] * 101},
                 headers=AI)
    assert r.status_code == 422 and r.json()["detail"]["limit"] == "operations"
    from alex import batch
    monkeypatch.setattr(batch, "MAX_PATCHES", 2)
    r = env.post("/api/batch/preview", {"label": "x", "ops": [
        {"op": "add_session", "date": "2026-11-27", "workout": "wo_ga", "km": 5} for _ in range(3)]}, headers=AI)
    assert r.status_code == 422 and r.json()["detail"]["limit"] == "patches"


def test_new_issues_only(wpd_env):
    env = wpd_env
    old = {(i["where"]["kind"], i["where"]["id"], i["message"]) for i in env.get("/api/validate").json()["issues"]}
    st = {**env.get("/api/sets/set_strides").json(), "id": "set_x", "name": "X"}
    p = preview(env, [{"op": "save_set", "set": st}])
    assert p["refused"] == [] and p["can_apply"]
    for i in p["issues"]:
        assert (i["where"]["kind"], i["where"]["id"], i["message"]) not in old
    p = preview(env, [{"op": "edit_session", "id": "c_q1w2e3", "fields": {"note": "only a note"}}])
    assert p["issues"] == []


# ----------------------------------------------------------------------------- every operation
def test_calendar_operations(wpd_env):
    env = wpd_env
    p = preview(env, [
        {"op": "shift_range", "from": "2026-12-01", "to": "2026-12-31", "days": 1, "types": ["vo2max"]},
        {"op": "scale_km", "from": "2026-11-23", "to": "2026-11-29", "add_km": 1.3},
        {"op": "set_week", "monday": "2026-11-23", "label": "Week one", "phase": "Base", "note": "Go"},
        {"op": "add_session", "date": "2026-11-29", "text": "GA 7", "slot": "pm"},
        {"op": "replace", "from": "2026-11-01", "to": "2026-12-31", "find": {"workout": "wo_race"},
         "change": {"slot": "am"}}])
    assert p["refused"] == [], p["refused"]
    assert apply(env, p).status_code == 200
    c = cal(env)
    assert c["c_l0c4lb01"]["date"] == "2026-12-06"                      # the vo2max session of Dec 5 moved; the race didn't
    assert c["c_z9y8x7"]["date"] == "2026-12-20" and c["c_z9y8x7"]["slot"] == "am"
    assert c["c_7f3a9c01"]["km"] == 12.5 and c["c_q1w2e3"]["km"] == 9.5      # +1.3, rounded to 0.5
    added = [e for e in c.values() if e["date"] == "2026-11-29"]
    assert len(added) == 1 and added[0]["workout"] == "wo_ga" and added[0]["km"] == 7 and added[0]["slot"] == "pm"
    wk = next(w for w in env.ws()["calendar_weeks"] if w["week_start"] == "2026-11-23")
    assert wk == {"week_start": "2026-11-23", "label": "Week one", "phase": "Base", "note": "Go"}


def test_set_week_keeps_what_it_isnt_given_and_the_summary_counts_week_rows(wpd_env):
    """Fix pack 2 (R9): a set_week with only some keys used to clear the others (None meant "clear"), and the preview's
    counts left week rows out, so the user wouldn't have seen it."""
    env = wpd_env
    week = lambda: next(({k: v for k, v in w.items() if v is not None} for w in env.ws()["calendar_weeks"]  # noqa: E731
                         if w["week_start"] == "2026-11-23"), None)
    p = preview(env, [{"op": "set_week", "monday": "2026-11-23", "label": "Week one", "phase": "Base", "note": "Go"}])
    assert p["summary"]["week_rows"] == {"added": 0, "changed": 1, "removed": 0}, p["summary"]
    assert apply(env, p).status_code == 200
    p = preview(env, [{"op": "set_week", "monday": "2026-11-23", "phase": "Build"}])
    assert p["summary"]["week_rows"]["changed"] == 1 and p["summary"]["sessions"] == {
        "added": 0, "changed": 0, "moved": 0, "removed": 0}
    assert apply(env, p).status_code == 200
    assert week() == {"week_start": "2026-11-23", "label": "Week one", "phase": "Build", "note": "Go"}
    assert apply(env, preview(env, [{"op": "set_week", "monday": "2026-11-23", "label": "Week 1"}])).status_code == 200
    assert week() == {"week_start": "2026-11-23", "label": "Week 1", "phase": "Build", "note": "Go"}
    assert apply(env, preview(env, [{"op": "set_week", "monday": "2026-11-23", "phase": "", "note": None}])).status_code == 200
    assert week() == {"week_start": "2026-11-23", "label": "Week 1"}                      # "" and null clear
    p = preview(env, [{"op": "set_week", "monday": "2026-11-23", "label": ""}])           # the last key: the row goes
    assert p["summary"]["week_rows"] == {"added": 0, "changed": 0, "removed": 1}
    assert apply(env, p).status_code == 200 and week() is None
    p = preview(env, [{"op": "set_week", "monday": "2026-12-07", "note": "Taper"}])        # a new row: only its note
    assert p["summary"]["week_rows"] == {"added": 1, "changed": 0, "removed": 0}


def test_the_summary_counts_the_zones_and_types_an_import_adds(wpd_env):
    """Fix pack 2 (R9): an import_share that adds a workout type (or zones) says so in the counts."""
    env = wpd_env
    share = env.post("/api/exchange/export", {"workouts": ["wo_vo2"], "name": "VO2"}).json()
    t = next(x for x in share["types"] if x["key"] == "vo2max")
    share["types"] = [{**t, "key": "vo2_shared", "name": "VO2 (shared)"}]
    for w in share["workouts"]:
        if w.get("type") == "vo2max":
            w.update(type="vo2_shared", name="VO2 shared")
    p = preview(env, [{"op": "import_share", "file": share}])
    assert p["refused"] == [], p["refused"]
    assert p["summary"]["types"]["added"] == 1 and p["summary"]["library"]["added"] >= 1, p["summary"]
    assert set(p["summary"]["zones"]) == {"added", "changed", "removed"}


def test_the_summary_counts_every_part_a_batch_touches():
    from alex import batch, model as M
    from alex.store import Patch
    from conftest import wpd_data
    ws = M.load_workspace(wpd_data())
    s = batch.summary(ws, ws, [Patch(("zones", "z1"), None, {"key": "z1"}), Patch(("types", "t1"), {"key": "t1"}, None),
                               Patch(("calendar_weeks", "2026-11-23"), None, {"week_start": "2026-11-23", "note": "x"}),
                               Patch(("strength_phases", "s1"), None, {"key": "s1"})])
    assert s["zones"]["added"] == 1 and s["types"]["removed"] == 1 and s["week_rows"]["added"] == 1
    assert s["other"] == {"strength_phases": {"added": 1, "changed": 0, "removed": 0}}
    assert [w["week_start"] for w in s["km_by_week"]] == ["2026-11-23"]


def test_a_quick_add_that_cant_be_read_is_refused(wpd_env):
    p = preview(wpd_env, [{"op": "add_session", "date": "2026-11-29", "text": "Zumba 7"}])
    assert p["refused"] and "can't be read" in p["refused"][0]["error"]


def test_library_operations_and_refs(wpd_env):
    env = wpd_env
    wo = env.get("/api/workouts/wo_ga").json()
    st = {**env.get("/api/sets/set_strides").json(), "id": "", "name": "Strides 6"}
    p = preview(env, [
        {"op": "save_set", "set": st, "ref": "$s"},
        {"op": "save_workout", "workout": {**wo, "name": "General aerobic+", "description": "edited"}},
        {"op": "save_workout", "workout": {**wo, "id": "", "name": "Copy of GA"}, "ref": "$wo"},
        {"op": "add_session", "date": "2026-11-28", "workout": "$wo", "km": 5},
        {"op": "delete_workout", "id": "wo_long_prog"},                 # in use by the plan: refused
        {"op": "delete_set", "id": "set_hill_sprints"},
        {"op": "archive_plan", "id": "plan_10k_4w"}])
    refused = {r["index"]: r for r in p["refused"]}
    assert list(refused) == [4] and "in use" in refused[4]["error"]
    assert p["summary"]["library"] == {"added": 2, "changed": 2, "removed": 1}
    assert apply(env, p).status_code == 200
    ws = env.ws()
    new_wo = p["refs"]["$wo"]
    assert new_wo.startswith("wo_") and any(w["id"] == new_wo for w in ws["workouts"])
    assert any(e["workout"] == new_wo for e in ws["calendar"])
    assert next(w for w in ws["workouts"] if w["id"] == "wo_ga")["description"] == "edited"
    assert not any(s["id"] == "set_hill_sprints" for s in ws["sets"])
    assert next(x for x in ws["plans"] if x["id"] == "plan_10k_4w")["archived"] is True


def test_plan_operations(wpd_env):
    env = wpd_env
    p = preview(env, [{"op": "apply_plan", "plan": "plan_10k_4w", "anchor_date": "2027-03-21", "ref": "$pi"},
                      {"op": "shift_plan", "instance": "$pi", "move_days": 7}])
    assert p["refused"] == [], p["refused"]
    assert p["summary"]["plans"]["added"] == 1 and p["summary"]["sessions"]["added"] == 8
    assert apply(env, p).status_code == 200
    pi = p["refs"]["$pi"]
    race = [e for e in env.ws()["calendar"] if (e.get("from_plan") or {}).get("instance") == pi
            and e["workout"] == "wo_race" and e["km"] == 14]
    assert race and race[0]["date"] == "2027-03-28"                     # applied for Mar 21, then moved a week
    p = preview(env, [{"op": "update_from_plan", "instance": "pi_01"}, {"op": "remove_plan", "instance": pi}])
    assert p["refused"] == [], p["refused"]
    assert apply(env, p).status_code == 200
    assert not any((e.get("from_plan") or {}).get("instance") == pi for e in env.ws()["calendar"])
    # an "ask" is never allowed in a batch
    p = preview(env, [{"op": "apply_plan", "plan": "plan_10k_4w", "anchor_date": "2027-05-09", "on_conflict": "ask"}])
    assert "can't stop to ask" in p["refused"][0]["error"]


def test_import_then_apply_in_one_batch(wpd_env):
    env = wpd_env
    share = env.post("/api/exchange/export", {"plans": ["plan_10k_4w"], "name": "Ten K"}).json()
    share["plans"][0]["name"] = "Ten K (shared)"               # a clash: renamed on import
    p = preview(env, [{"op": "import_share", "file": share, "refs": {"$plan": "plan_10k_4w"}},
                      {"op": "apply_plan", "plan": "$plan", "anchor_date": "2027-04-18"}])
    assert p["refused"] == [], p["refused"]
    new_plan = p["refs"]["$plan"]
    assert new_plan != "plan_10k_4w" and p["ops"][0]["renamed"] == {"plan_10k_4w": new_plan}
    assert apply(env, p).status_code == 200
    assert any(x["id"] == new_plan for x in env.ws()["plans"])
    assert env.post("/api/undo").status_code == 200                     # one undo takes both away
    assert not any(x["id"] == new_plan for x in env.ws()["plans"])


def test_an_ai_client_cant_import_directly(wpd_env):
    share = wpd_env.post("/api/exchange/export", {"plans": ["plan_10k_4w"]}).json()
    r = wpd_env.post("/api/exchange/import", {"file": share, "apply": True}, headers=AI)
    assert r.status_code == 403
    assert wpd_env.post("/api/exchange/import", {"file": share, "apply": False}, headers=AI).status_code == 200


# ----------------------------------------------------------------------------- change log, undo, lock, access
def test_the_ai_undoes_only_its_own_last_change(wpd_env):
    env = wpd_env
    p = preview(env, [{"op": "delete_session", "id": "c_q1w2e3"}])
    assert apply(env, p).status_code == 200
    lock = env.get("/api/lock").json()
    assert lock["etag"] == env.etag() and lock["last_change"]["by"] == "ai"
    assert lock["last_change"]["label"] == "Claude: Test batch"
    e = env.get("/api/calendar/c_7f3a9c01").json()
    assert env.put("/api/calendar/c_7f3a9c01", {**e, "note": "mine"}).status_code == 200      # the user's change on top
    r = env.post("/api/undo", headers=AI)
    assert r.status_code == 409 and r.json()["detail"]["undo"] == "not_ai"
    assert env.get("/api/lock").json()["last_change"]["by"] == "app"
    assert env.post("/api/undo").status_code == 200                      # the user undoes that one
    assert env.post("/api/undo", headers=AI).status_code == 200          # now the top is the AI's
    assert "c_q1w2e3" in cal(env)


def test_an_undo_or_redo_adds_no_row_and_isnt_a_new_change_by_claude(wpd_env):
    """Fix pack 1 (fix 7): apply, undo, redo, undo is ONE row whose "undone" flips; the id X-Change-Id carries is that
    row's; "the last change by Claude" (the lock poll, Settings -> AI access) stays the same change throughout."""
    env = wpd_env
    p = preview(env, [{"op": "delete_session", "id": "c_q1w2e3"}], label="Cut it")
    r = apply(env, p)
    assert r.status_code == 200
    row = r.json()["change"]
    assert r.headers["X-Change-Id"] == row["id"]
    log = lambda: env.get("/api/changes").json()["changes"]               # noqa: E731
    last = lambda: env.get("/api/lock").json()["last_change"]             # noqa: E731
    assert [(c["id"], c["undone"]) for c in log()] == [(row["id"], False)]
    for step, undone in (("undo", True), ("redo", False), ("undo", True)):
        res = env.post(f"/api/{step}")                                    # the user, in the app
        assert res.status_code == 200 and res.json()["change"]["id"] == row["id"]
        assert res.headers["X-Change-Id"] == row["id"]                    # the same id: nothing else is a new change
        assert [(c["id"], c["undone"], c["by"]) for c in log()] == [(row["id"], undone, "ai")]
        assert last()["id"] == row["id"] and last()["by"] == "ai" and last()["label"] == "Claude: Cut it"
        assert env.get("/api/ai-access").json()["last_ai_change"]["id"] == row["id"]
    # the AI rule still holds: with Claude's change undone, the top of the undo stack isn't Claude's
    e = env.get("/api/calendar/c_7f3a9c01").json()
    assert env.put("/api/calendar/c_7f3a9c01", {**e, "note": "mine"}).status_code == 200
    assert env.post("/api/undo", headers=AI).status_code == 409
    assert [c["id"] for c in log()][0] == row["id"] and len(log()) == 2      # the user's edit is the one new row
    assert last()["by"] == "app"
    assert env.post("/api/undo").status_code == 200 and env.post("/api/redo").status_code == 200
    assert len(log()) == 2 and last()["by"] == "app"


def test_the_lock_says_who_made_the_latest_write_undos_included(wpd_env):
    """Fix pack 2 (R8): an undo adds no row, so the lock's last change says what the latest write did (change, undo,
    redo) and who made it; a window announces only Claude's own writes, each once (``event``)."""
    env = wpd_env
    last = lambda: env.get("/api/lock").json()["last_change"]             # noqa: E731
    assert last() is None
    for label, op in (("A1", {"op": "move_session", "id": "c_q1w2e3", "to": "2026-11-26"}),
                      ("A2", {"op": "move_session", "id": "c_l0c4lb01", "to": "2026-12-06"})):
        assert apply(env, preview(env, [op], label=label)).status_code == 200
    a2 = last()
    assert (a2["label"], a2["by"], a2["action"], a2["action_by"], a2["undone"]) == ("Claude: A2", "ai", "change", "ai", False)
    assert env.post("/api/undo", headers=AI).status_code == 200            # Claude undoes A2
    u = last()
    assert (u["id"], u["action"], u["action_by"], u["undone"]) == (a2["id"], "undo", "ai", True) and u["event"] > a2["event"]
    assert env.post("/api/undo", headers=AI).status_code == 200            # and A1: the top is still Claude's
    u1 = last()
    assert (u1["label"], u1["action"], u1["action_by"]) == ("Claude: A1", "undo", "ai")
    assert env.post("/api/redo").status_code == 200                         # the user redoes A1 in the app
    r = last()
    assert (r["label"], r["by"], r["action"], r["action_by"], r["undone"]) == ("Claude: A1", "ai", "redo", "app", False)
    assert env.post("/api/undo").status_code == 200                         # and undoes it again
    assert (last()["action"], last()["action_by"]) == ("undo", "app")


def test_an_ai_undo_never_writes_a_day_before_today(wpd_env):
    """Fix pack 2 (m6): Claude moves today's session to tomorrow; after midnight its undo would put it back on
    yesterday (frozen at once). A batch refuses past days; so does the AI's undo now. The user's own undo still can."""
    env = wpd_env
    env.clock.set(2026, 11, 25, 23, 50)                                     # c_q1w2e3 is today (Nov 25)
    env.get("/api/lock")
    assert apply(env, preview(env, [{"op": "move_session", "id": "c_q1w2e3", "to": "2026-11-26"}])).status_code == 200
    env.clock.set(2026, 11, 26, 0, 10)
    env.get("/api/lock")
    before = env.file_bytes()
    r = env.post("/api/undo", headers=AI)
    assert r.status_code == 409 and r.json()["detail"] == {"undo": "past", "days": ["2026-11-25"]}, r.text
    assert "day before today" in r.json()["error"] and "the user can undo it in the app" in r.json()["error"]
    assert env.file_bytes() == before and cal(env)["c_q1w2e3"]["date"] == "2026-11-26"
    assert env.get("/api/changes").json()["can_undo"]
    p = preview(env, [{"op": "move_session", "id": "c_l0c4lb01", "to": "2026-11-25"}])     # as a batch refuses it
    assert "past" in p["refused"][0]["error"]
    assert env.post("/api/undo").status_code == 200                         # the user, in the app (D-W80: frozen there)
    assert cal(env)["c_q1w2e3"]["date"] == "2026-11-25"


def test_an_ai_undo_the_same_day_still_works(wpd_env):
    env = wpd_env
    env.clock.set(2026, 11, 25, 9, 0)
    env.get("/api/lock")
    assert apply(env, preview(env, [{"op": "move_session", "id": "c_q1w2e3", "to": "2026-11-26"}])).status_code == 200
    env.clock.set(2026, 11, 25, 23, 59)
    assert env.post("/api/undo", headers=AI).status_code == 200
    assert cal(env)["c_q1w2e3"]["date"] == "2026-11-25"


def test_apply_without_if_match_after_the_plan_changed_is_refused(wpd_env):
    """The apply takes the preview's etag, not the caller's: without If-Match, a plan changed since the preview still
    answers 409 stale and writes nothing."""
    env = wpd_env
    p = preview(env, [{"op": "delete_session", "id": "c_q1w2e3"}])
    e = env.get("/api/calendar/c_7f3a9c01").json()
    assert env.put("/api/calendar/c_7f3a9c01", {**e, "note": "Alex"}).status_code == 200
    before = env.file_bytes()
    r = env.post("/api/batch/apply", {"preview_id": p["preview_id"]}, headers=AI)    # no If-Match
    assert r.status_code == 409 and r.json()["detail"]["preview"] == "stale", r.text
    assert env.file_bytes() == before and "c_q1w2e3" in cal(env)


def test_an_app_client_batch_is_logged_as_the_app(wpd_env):
    env = wpd_env
    p = preview(env, [{"op": "delete_session", "id": "c_q1w2e3"}], headers={})
    assert p["label"] == "Test batch"
    assert apply(env, p, headers={}).json()["change"]["by"] == "app"


def test_every_ai_apply_is_backed_up(wpd_env):
    env = wpd_env
    names = {b["name"] for b in env.get("/api/backups").json()}
    p = preview(env, [{"op": "edit_session", "id": "c_q1w2e3", "fields": {"note": "x"}}])
    res = apply(env, p).json()
    rows = {b["name"]: b for b in env.get("/api/backups").json()}
    assert res["backup"] in rows and res["backup"] not in names and rows[res["backup"]]["reason"] == "ai change"


def test_ai_access_off_and_read_only(wpd_env):
    env = wpd_env
    assert env.get("/api/ai-access").json()["mode"] == "write"
    assert env.put("/api/ai-access", {"mode": "read"}).json()["mode"] == "read"
    assert env.get("/api/calendar", headers=AI).status_code == 200
    r = env.post("/api/batch/preview", {"label": "x", "ops": []}, headers=AI)
    assert r.status_code == 403 and "read only" in r.json()["error"]
    assert env.post("/api/undo", headers=AI).status_code == 403
    assert env.post("/api/preview/workout", {"workout": "wo_ga", "km": 8}, headers=AI).status_code == 200
    assert env.put("/api/ai-access", {"mode": "off"}).json()["mode"] == "off"
    r = env.get("/api/calendar", headers=AI)
    assert r.status_code == 403 and "off" in r.json()["error"]
    assert env.get("/api/setup", headers=AI).status_code == 200          # identifies the app, nothing more
    assert env.get("/api/calendar").status_code == 200                   # the browser is never refused
    cfg = json.loads((env.state.cfg_dir / "config.json").read_text(encoding="utf-8"))
    assert cfg["ai_access"] == "off"
    env.put("/api/ai-access", {"mode": "write"})
    assert "ai_access" not in json.loads((env.state.cfg_dir / "config.json").read_text(encoding="utf-8"))


def test_an_ai_client_writes_only_through_the_batch(wpd_env):
    env = wpd_env
    e = env.get("/api/calendar/c_q1w2e3").json()
    for method, path, body in (("put", "/api/calendar/c_q1w2e3", {**e, "km": 3}), ("delete", "/api/calendar/c_q1w2e3", None),
                               ("put", "/api/profile", env.get("/api/profile").json()),
                               ("put", "/api/ai-access", {"mode": "write"}), ("post", "/api/redo", None),
                               ("post", "/api/garmin/dry-run", {"action": "push"}),
                               ("post", "/api/lock/take-over", None)):
        kw = {"headers": AI}
        if body is not None:
            kw["json"] = body
        r = getattr(env.client, method)(path, **kw)
        assert r.status_code == 403, (path, r.status_code)
    assert cal(env)["c_q1w2e3"]["km"] == 8


def test_ai_access_panel_data(wpd_env):
    a = wpd_env.get("/api/ai-access").json()
    assert a["activity_level"] == 2 and a["mode"] == "write" and a["last_ai_change"] is None
    assert a["server"].endswith("mcp_server.py")
    assert a["desktop_config"]["mcpServers"]["alex-planner"]["args"] == [a["server"]]
    assert a["code_command"].startswith("claude mcp add --scope user alex-planner -- ")
    p = preview(wpd_env, [{"op": "delete_session", "id": "c_q1w2e3"}])
    apply(wpd_env, p)
    assert wpd_env.get("/api/ai-access").json()["last_ai_change"]["label"] == "Claude: Test batch"


def test_ai_conversion_is_read_only(wpd_env):
    assert wpd_env.get("/api/ai-conversion").json() == {"exists": False, "text": ""}
    (wpd_env.folder / "ai-conversion.md").write_text("# Mine\nTempo = 85% of 10K pace\n", encoding="utf-8")
    assert wpd_env.get("/api/ai-conversion", headers=AI).json()["text"].startswith("# Mine")
    assert wpd_env.client.put("/api/ai-conversion", json={"text": "x"}, headers=AI).status_code in (403, 405)


def test_the_guides_batch_examples_preview_cleanly(wpd_env):
    """docs/exchange/README.md every batch example (a JSON block with "ops") previews with nothing refused."""
    import re
    from conftest import ROOT
    text = (ROOT / "docs" / "exchange" / "README.md").read_text(encoding="utf-8")
    examples = [json.loads(b) for b in re.findall(r"```json\r?\n(.*?)```", text, re.S) if '"ops"' in b]
    assert len(examples) >= 2
    for ex in examples:
        p = preview(wpd_env, ex["ops"], label=ex["label"], strict=ex.get("strict", False))
        assert p["refused"] == [] and p["can_apply"], (ex["label"], p["refused"])


# ----------------------------------------------------------------------------- malformed input is a refusal
MALFORMED = [
    {"op": "add_session", "date": "2026-12-01", "workout": ["wo_ga"], "km": 10},
    {"op": "add_session", "date": "2026-12-01", "workout": "wo_ga", "km": 10, "added": "x"},
    {"op": "add_session", "date": "2026-12-01", "workout": "wo_ga", "km": 10, "overrides": []},
    {"op": "edit_session", "id": ["c_q1w2e3"], "fields": {"km": 3}},
    {"op": "move_session", "id": "c_q1w2e3", "days": 1e9},
    {"op": "save_set", "set": {"name": "S", "kind": "VO2", "segments": [3]}},
    {"op": "apply_plan", "plan": "plan_10k_4w", "anchor_date": "2027-03-28", "day_shift": "a"},
    {"op": "set_week", "monday": 5, "label": "x"},
    {"op": "replace", "from": "2026-11-01", "to": "2026-12-30", "find": {"workout": "wo_ga"}, "change": {"km": "a"}},
    {"op": "replace", "from": "2026-11-01", "to": "2026-12-30", "find": {"workout": "wo_ga"}, "change": {"slot": ["am"]}},
]


@pytest.mark.parametrize("op", MALFORMED, ids=lambda op: op["op"])
def test_a_malformed_operation_is_refused_and_the_others_stay(wpd_env, op):
    good = {"op": "edit_session", "id": "c_q1w2e3", "fields": {"note": "easy"}}
    p = preview(wpd_env, [good, op])
    assert [(x["index"], x["ok"]) for x in p["ops"]] == [(0, True), (1, False)]
    assert p["ops"][1]["error"] and p["can_apply"]
    assert [r["id"] for r in p["diff"]] == ["c_q1w2e3"]


def test_a_session_of_an_unknown_workout_that_brings_exercises_is_refused(wpd_env):
    r = wpd_env.post("/api/calendar", {"id": "", "date": "2026-11-10", "sport": "", "workout": "nope", "km": 5,
                                       "new_exercises": [{"id": "new:1", "name": "Made-up squat"}]})
    assert r.status_code == 422, r.text
