"""WP17 M8, step T1 (docs/sports/multisport.md#data, #actions-on-a-group): sessions joined into one multisport session,
in the core and the API. Made-up numbers; Garmin is the fake one.

1 schema 9; 2 the rules; 3 the order of a day; 4 PUT /api/calendar/multi; 5 the legs travel together
(sports/multisport.md#actions-on-a-group), each undone in one step; 6 plans; 7 share files; 8 the .ics and Google
events; 9 a push (the rest is in test_wp17_multi_garmin.py); 10 the AI's batch; 11 an athlete with one such sport."""
import copy
import datetime as dt
import json
from pathlib import Path

import pytest

from test_wp17_core import empty_env
from test_wp17_strength_garmin import dry, garmin, get, ok, push, status  # noqa: F401

import fakes
from alex import exports, google_sync, ops
from alex import model as M
from alex import multisport as MS
from alex import plans as P
from alex.schema_check import Checker, load_schema
from alex.store import ChangeOp, Patch
from alex.util import session_key

X_SCHEMA = Path(__file__).resolve().parent.parent / "docs" / "schema" / "exchange.schema.json"
EXAMPLES = Path(__file__).resolve().parent.parent / "examples"
SAT, SUN, MON = "2026-11-07", "2026-11-08", "2026-11-09"
YESTERDAY = "2026-10-21"
PACES = {"easy": "6:00", "marathon": "5:15", "half": "5:00", "threshold": "4:50", "10k": "4:40", "5k": "4:25"}
OPEN_WATER = {"id": "", "name": "Lake", "sport": "swim", "type": "swim_endurance", "name_pattern": "Lake", "open_water": True,
              "duration": "0:40", "description": "Along the buoys", "blocks": []}


@pytest.fixture
def tri(make_env):
    """An app with run, bike and swim ticked and their starter workouts; ``env.w``: a name -> its workout's id."""
    env = empty_env(make_env, "tri")
    env.enable("bike", "swim")
    p = ok(env.get("/api/profile"))
    ok(env.put("/api/profile", {**p, "hr": {"max": 185, "rest": None, "lthr": 165}, "bike": {"ftp": 250},
                                "swim": {"css": "1:45"},
                                "run": {**(p.get("run") or {}), "paces": PACES}}))
    for name in ("starter", "starter-bike", "starter-swim"):
        file = json.loads((EXAMPLES / f"{name}.alex.json").read_text(encoding="utf-8"))
        ok(env.post("/api/exchange/import", {"file": file, "apply": True}))
    ok(env.post("/api/workouts", {**OPEN_WATER, "type": next(
        t["key"] for t in ok(env.get("/api/types")) if t["sport"] == "swim")}), 201)
    env.w = {(w["sport"], w["name"]): w["id"] for w in ok(env.get("/api/workouts"))}
    env.ride, env.run = env.w["bike", "Endurance"], env.w["run", "Easy run"]
    env.pool, env.lake = env.w["swim", "Technique 1500"], env.w["swim", "Lake"]
    return env


def ride(env, **kw):
    return {"workout": env.ride, "sport": "bike", "duration": "1:00", **kw}


def run(env, **kw):
    return {"workout": env.run, "sport": "run", "km": 5, **kw}


def swim(env, **kw):
    return {"workout": env.pool, "sport": "swim", **kw}


def add(env, date=SAT, **fields):
    return ok(env.post("/api/calendar", {"id": "", "date": date, **fields}), 201)


def put(env, legs, date=SAT, code=200, **body):
    return ok(env.put("/api/calendar/multi", {"date": date, "legs": legs, **body}), code)


def brick(env, date=SAT, **body):
    return put(env, [{"fields": ride(env), "gap": "3:00"}, {"fields": run(env)}], date, **body)


def triathlon(env, date=SAT, **body):
    return put(env, [{"fields": swim(env), "gap": "2:00"}, {"fields": ride(env), "gap": "1:00"}, {"fields": run(env)}],
               date, **body)


def legs_on(env, date):
    """(sport, multi) of the sessions of a date, in the day's order."""
    return [(e["sport"], e.get("multi")) for e in env.calendar(**{"from": date, "to": date})]


def undone(env, change):
    """``change()``, then one undo gives the file its bytes back; returns what ``change`` returned."""
    before = env.file_bytes()
    out = change()
    after = env.file_bytes()
    assert after != before
    ok(env.post("/api/undo"))
    assert env.file_bytes() == before
    ok(env.post("/api/redo"))
    assert env.file_bytes() == after
    return out


def refused(r, code, status_=422):
    assert r.status_code == status_, r.text
    body = r.json()
    assert code in json.dumps(body), body
    return body


# ----------------------------------------------------------------------------- 1. schema 9
def test_a_schema_8_file_loads_and_saves_as_9_with_no_other_change(tri):
    add(tri, **run(tri))
    data = json.loads(tri.file_bytes())
    assert data["schema"] == 9
    old = {**copy.deepcopy(data), "schema": 8}
    assert M.migrate(old) == (data, [9]) and M.to_dict(M.from_dict(M.Workspace, data)) == data
    assert "multi" not in tri.file_bytes().decode("utf-8")


def test_the_keys_are_written_last_and_pass_the_schema(tri):
    brick(tri, name="Brick", start="09:00")
    data = json.loads(tri.file_bytes())
    first, second = sorted(data["calendar"], key=lambda e: e["multi"]["leg"])
    assert list(first)[-1] == list(second)[-1] == "multi" and first["start"] == "09:00" and second.get("start") is None
    assert first["multi"] == {"id": first["multi"]["id"], "leg": 1, "gap": "3:00", "name": "Brick"}
    assert second["multi"] == {"id": first["multi"]["id"], "leg": 2}
    schema = load_schema()
    assert not Checker(schema).errors(schema, data)
    assert "multi_hash" not in M.to_dict(M.GarminLink())


# ----------------------------------------------------------------------------- 2. the rules
def broken(env, *changes):
    """The messages of a write that changes the legs of a brick: ``changes`` = one function per leg, or None."""
    legs = sorted((M.item_from_dict("calendar", e) for e in env.ws()["calendar"] if e.get("multi")), key=lambda e: e.multi.leg)
    for e, change in zip(legs, changes):
        if change:
            change(e)
    with pytest.raises(ops.OpsError) as err:
        ops.check_multi(env.state.require_store().workspace(), [Patch(("calendar", e.id), None, M.to_dict(e)) for e in legs])
    return [i["message"] for i in err.value.issues]


@pytest.mark.parametrize("first, second, text", [
    (None, lambda e: setattr(e.multi, "leg", 3), "numbered 1 to 2, not 1, 3"),
    (None, lambda e: setattr(e, "date", SUN), "on the same day"),
    (None, lambda e: setattr(e, "slot", "pm"), "same time of day"),
    (None, lambda e: setattr(e, "start", "10:00"), "only the first leg of a multisport session has a start time"),
    (None, lambda e: setattr(e.multi, "name", "x"), "'name' is for the whole"),
    (None, lambda e: setattr(e.multi, "transitions", False), "'transitions' is for the whole"),
    (None, lambda e: setattr(e.multi, "send_rest", True), "'send_rest' is for the whole"),
    (None, lambda e: setattr(e.multi, "race", "tri_sprint"), "'race' is for the whole"),
    (None, lambda e: setattr(e.multi, "gap", "1:00"), "no transition after it"),
    (lambda e: setattr(e.multi, "gap", "60:00"), None, "at most 59:59"),
    (lambda e: setattr(e.multi, "time", "59:00"), None, "h:mm:ss"),
    (lambda e: setattr(e.multi, "km", 1.5), None, "only a leg that stays in the app"),
    (lambda e: setattr(e.multi, "name", "x" * 61), None, "1 to 60 characters"),
    (lambda e: setattr(e, "sport", "strength"), None, "can't be part of a multisport session"),
    (None, lambda e: setattr(e, "multi", None), "2 to 9 legs, not 1"),
])
def test_what_breaks_a_multisport_session_is_refused(tri, first, second, text):
    brick(tri)
    found = broken(tri, first, second)
    assert len(found) == 1 and text in found[0], found


def test_the_route_refuses_with_the_reason(tri):
    a, b = add(tri, **ride(tri)), add(tri, SUN, **run(tri))
    pm = add(tri, slot="pm", **run(tri))
    refused(tri.put("/api/calendar/multi", {"date": SAT, "legs": [{"entry": a["id"]}]}), "multisport.count")
    refused(tri.put("/api/calendar/multi", {"date": SAT, "legs": [{"fields": run(tri)}] * 10}), "multisport.count")
    refused(tri.put("/api/calendar/multi", {"date": SAT, "legs": [{"entry": a["id"]}] * 2}), "multisport.twice")
    refused(tri.put("/api/calendar/multi", {"date": SAT, "legs": [{"entry": a["id"]}, {}]}), "multisport.leg_needs")
    refused(tri.put("/api/calendar/multi", {"date": SAT, "legs": [{"entry": a["id"]}, {"entry": b["id"]}]}), "multisport.day")
    refused(tri.put("/api/calendar/multi", {"date": SAT, "legs": [{"entry": a["id"]}, {"entry": pm["id"]}]}), "multisport.slot")
    assert tri.put("/api/calendar/multi", {"date": SAT, "id": "ms_none", "legs": [{"entry": a["id"]}] * 2}).status_code == 404
    assert tri.put("/api/calendar/multi", {"date": SAT, "legs": [{"entry": a["id"]}, {"entry": "c_none"}]}).status_code == 404
    made = put(tri, [{"entry": a["id"]}, {"fields": run(tri)}])
    refused(tri.put("/api/calendar/multi", {"date": SAT, "legs": [{"entry": made["legs"][1]["id"]}, {"fields": run(tri)}]}),
            "multisport.already")


# ----------------------------------------------------------------------------- 3. the order of a day
def test_the_legs_stay_together_among_a_days_sessions():
    def e(id_, multi=None, slot=None):
        return M.CalendarEntry(id=id_, date=SAT, slot=slot, multi=M.Multi(*multi) if multi else None)
    day = [e("c_z", ("ms_m", 1)), e("c_a", ("ms_m", 2)), e("c_b"), e("c_y"), e("c_q", slot="am")]
    assert [x.id for x in sorted(day, key=session_key)] == ["c_q", "c_b", "c_y", "c_z", "c_a"]


# ----------------------------------------------------------------------------- 4. the route
def test_a_brick_of_new_sessions_and_what_the_calendar_says_of_it(tri):
    made = undone(tri, lambda: brick(tri))
    assert made["id"].startswith("ms_") and [e["sport"] for e in made["legs"]] == ["bike", "run"]
    rows = tri.calendar(resolved="true")
    first, second = rows
    prefix = tri.ws()["settings"]["garmin_prefix"]
    assert first["multi"]["title"] == " + ".join(r["name"].removeprefix(prefix) for r in rows)
    assert 3600 + 180 + 1200 < first["multi"]["seconds"] < 3600 + 180 + 2700
    assert (len(first["multi"]["hash"]), first["multi"]["on_garmin"], first["multi"]["plan_only"]) == (8, False, False)
    assert second["multi"] == {"id": made["id"], "leg": 2}


def test_sessions_already_there_are_joined_named_reordered_and_separated(tri):
    a, b = add(tri, start="09:00", **ride(tri)), add(tri, **run(tri, note="mine"))
    made = undone(tri, lambda: put(tri, [{"entry": a["id"], "gap": "2:00"}, {"entry": b["id"]}], name=" Brick "))
    assert get(tri, b["id"])["note"] == "mine" and get(tri, a["id"])["multi"]["name"] == "Brick"
    assert get(tri, a["id"])["start"] == "09:00"
    # the order changes: what belongs to the whole goes to the new first leg, the last one loses its transition
    undone(tri, lambda: put(tri, [{"entry": b["id"]}, {"entry": a["id"]}], id=made["id"]))
    assert get(tri, b["id"])["multi"] == {"id": made["id"], "leg": 1, "name": "Brick"} and get(tri, b["id"])["start"] == "09:00"
    assert get(tri, a["id"])["multi"] == {"id": made["id"], "leg": 2} and get(tri, a["id"])["start"] is None
    # a leg more, the name taken off; then one less: it becomes a plain session
    three = put(tri, [{"fields": swim(tri)}, {"entry": b["id"]}, {"entry": a["id"]}], id=made["id"], name=None)
    assert [e["multi"]["leg"] for e in three["legs"]] == [1, 2, 3] and "name" not in three["legs"][0]["multi"]
    put(tri, [{"entry": b["id"]}, {"entry": a["id"]}], id=made["id"])
    assert "multi" not in get(tri, three["legs"][0]["id"])
    out = undone(tri, lambda: ok(tri.delete(f"/api/calendar/multi/{made['id']}")))
    assert sorted(out["updated"]) == sorted([a["id"], b["id"]]) and len(tri.calendar()) == 3
    assert not any("multi" in e for e in tri.calendar())
    assert tri.delete(f"/api/calendar/multi/{made['id']}").status_code == 404


def test_separate_can_delete_the_sessions(tri):
    made = brick(tri)
    out = undone(tri, lambda: ok(tri.delete(f"/api/calendar/multi/{made['id']}?sessions=delete")))
    assert len(out["deleted"]) == 2 and tri.calendar() == []


def test_a_leg_can_change_with_the_whole_and_new_workouts_come_along(tri):
    made = brick(tri)
    a, b = (e["id"] for e in made["legs"])
    new = {**ok(tri.get(f"/api/workouts/{tri.run}")), "id": "wo_new_race", "name": "Race run", "name_pattern": "Race run {km}"}
    new = {k: v for k, v in new.items() if k in {f.name for f in M.Workout.__dataclass_fields__.values()}}
    out = put(tri, [{"entry": a, "fields": {"duration": "2:00"}, "time": "1:55:00"}, {"entry": b},
                    {"fields": {"workout": "wo_new_race", "km": 10}}], id=made["id"], workouts=[new])
    assert out["legs"][0]["duration"] == "2:00" and out["legs"][0]["multi"]["time"] == "1:55:00"
    assert out["legs"][0]["multi"]["gap"] == "3:00" and out["legs"][2]["workout"] == "wo_new_race"
    ok(tri.post("/api/undo"))
    assert "wo_new_race" not in [w["id"] for w in tri.ws()["workouts"]]


def test_a_preview_writes_nothing_and_says_what_is_sent(tri):
    before, tag = tri.ws(), tri.etag()
    body = {"date": SAT, "legs": [{"fields": ride(tri), "gap": "3:00", "time": "1:10:00"}, {"fields": run(tri), "time": "0:25:00"}]}
    r = ok(tri.post("/api/preview/multi", body))
    assert r["seconds"] == 4200 + 180 + 1500 and [x["leg"] for x in r["legs"]] == [1, 2] and r["title"].count(" + ") == 1
    assert r["sent"] is True and r["not_sent"] is None and "not_sent_code" not in r and len(r["hash"]) == 8
    lake = {"date": SAT, "legs": [{"fields": {"workout": tri.lake}, "km": 1.5}, {"fields": ride(tri)}]}
    r = ok(tri.post("/api/preview/multi", lake))
    assert r["plan_only"] is True and r["not_sent_code"] == "multisport.stays" and r["legs"][0]["km"] == 1.5
    assert ok(tri.post("/api/preview/multi", {**lake, "send_rest": True}))["plan_only"] is False
    refused(tri.post("/api/preview/multi", {"date": SAT, "legs": [{"fields": ride(tri)}]}), "multisport.count")
    assert tri.ws() == before and tri.etag() == tag


# ----------------------------------------------------------------------------- 5. the legs travel together
def moved_all(env, ids, date):
    assert [get(env, i)["date"] for i in ids] == [date] * len(ids)
    assert [get(env, i)["multi"]["leg"] for i in ids] == list(range(1, len(ids) + 1))


@pytest.mark.parametrize("which", [0, 1, 2])
def test_moving_one_leg_moves_all(tri, which):
    ids = [e["id"] for e in triathlon(tri, start="08:00")["legs"]]
    e = get(tri, ids[which])
    undone(tri, lambda: ok(tri.put(f"/api/calendar/{e['id']}", {**e, "date": SUN})))
    moved_all(tri, ids, SUN)
    out = undone(tri, lambda: ok(tri.post("/api/calendar/bulk", {"label": "move", "ops": [
        {"op": "move", "id": ids[which], "move_days": 1}]})))
    moved_all(tri, ids, MON)
    assert sorted(out["updated"]) == sorted(ids)
    undone(tri, lambda: ok(tri.post("/api/calendar/bulk", {"label": "move", "ops": [
        {"op": "move", "id": i, "move_days": -1} for i in ids]})))
    moved_all(tri, ids, SUN)
    e = get(tri, ids[which])
    undone(tri, lambda: ok(tri.put(f"/api/calendar/{e['id']}", {**e, "slot": "pm"})))
    assert {get(tri, i)["slot"] for i in ids} == {"pm"} and get(tri, ids[0])["start"] == "08:00"


def test_legs_sent_to_two_days_are_refused(tri):
    ids = [e["id"] for e in brick(tri)["legs"]]
    r = tri.post("/api/calendar/bulk", {"label": "move", "ops": [{"op": "move", "id": ids[0], "move_days": 1},
                                                                 {"op": "move", "id": ids[1], "move_days": 2}]})
    refused(r, "multisport.day")


def test_a_leg_moved_to_a_past_day_takes_the_others_and_all_freeze(tri):
    ids = [e["id"] for e in brick(tri)["legs"]]
    e = get(tri, ids[1])
    undone(tri, lambda: ok(tri.put(f"/api/calendar/{e['id']}", {**e, "date": YESTERDAY})))
    assert all(get(tri, i)["frozen"] and get(tri, i)["frozen_snapshot"] for i in ids)
    moved_all(tri, ids, YESTERDAY)


def test_put_never_changes_multi_itself(tri):
    a, b = brick(tri)["legs"]
    ok(tri.put(f"/api/calendar/{a['id']}", {**{k: v for k, v in a.items() if k != "multi"}, "note": "x"}))
    assert get(tri, a["id"])["multi"] == a["multi"] and get(tri, a["id"])["note"] == "x"
    ok(tri.post("/api/calendar/bulk", {"label": "x", "ops": [{"op": "update", "id": b["id"], "fields": {"multi": None, "km": 6}}]}))
    assert get(tri, b["id"])["multi"] == b["multi"] and get(tri, b["id"])["km"] == 6
    c = add(tri, **run(tri), multi={"id": a["multi"]["id"], "leg": 3})
    assert "multi" not in c


def test_a_leg_changed_to_a_sport_that_cant_be_one_is_refused(tri):
    tri.enable("strength")
    a, b = brick(tri)["legs"]
    x = ok(tri.post("/api/exercises", {"id": "", "name": "Squat", "sport": "strength"}), 201)
    lift = ok(tri.post("/api/workouts", {
        "id": "", "name": "Lift", "sport": "strength", "name_pattern": "Lift", "description": "", "duration": "0:30",
        "type": next(t["key"] for t in ok(tri.get("/api/types")) if t["sport"] == "strength"),
        "blocks": [{"id": "b1", "kind": "exercise", "exercise": x["id"], "sets": 3, "length": 5, "unit": "reps"}]}), 201)
    body = {**b, "workout": lift["id"], "sport": "strength", "km": None}
    refused(tri.put(f"/api/calendar/{b['id']}", body), "multisport.sport")


@pytest.mark.parametrize("copied", [(0,), (1,), (0, 1, 2)])
def test_a_copy_of_a_leg_is_a_copy_of_the_whole(tri, copied):
    made = triathlon(tri, name="Tri", start="08:00")
    legs = made["legs"]
    out = undone(tri, lambda: ok(tri.post("/api/calendar/bulk", {"label": "copy", "ops": [
        {"op": "create", "entry": {**legs[i], "id": "", "date": SUN}} for i in copied]})))
    assert len(out["created"]) == 3
    new = tri.calendar(**{"from": SUN, "to": SUN})
    assert [(e["sport"], e["multi"]["leg"], e["multi"].get("gap")) for e in new] == [
        ("swim", 1, "2:00"), ("bike", 2, "1:00"), ("run", 3, None)]
    assert len({e["multi"]["id"] for e in new}) == 1 and new[0]["multi"]["id"] != made["id"]
    assert new[0]["multi"]["name"] == "Tri" and all(e["garmin"] is None and e["from_plan"] is None for e in new)


def test_the_same_brick_copied_twice_at_once_makes_two(tri):
    legs = brick(tri)["legs"]
    ok(tri.post("/api/calendar/bulk", {"label": "copy", "ops": [
        {"op": "create", "entry": {**e, "id": "", "date": d}} for d in (SUN, SUN, MON) for e in legs]}))
    ids = [e["multi"]["id"] for d in (SUN, MON) for e in tri.calendar(**{"from": d, "to": d})]
    assert sorted(ids.count(i) for i in set(ids)) == [2, 2, 2]


def test_a_leg_deleted_leaves_the_others_and_one_alone_is_plain(tri):
    a, b, c = triathlon(tri, name="Tri", start="08:00")["legs"]
    undone(tri, lambda: ok(tri.delete(f"/api/calendar/{a['id']}")))
    first, last = get(tri, b["id"]), get(tri, c["id"])
    assert first["multi"] == {"id": b["multi"]["id"], "leg": 1, "gap": "1:00", "name": "Tri"} and first["start"] == "08:00"
    assert last["multi"]["leg"] == 2
    undone(tri, lambda: ok(tri.post("/api/calendar/bulk", {"label": "x", "ops": [{"op": "delete", "id": c["id"]}]})))
    assert "multi" not in get(tri, b["id"]) and get(tri, b["id"])["start"] == "08:00"


def test_the_legs_freeze_unfreeze_and_catch_up_together(tri):
    ids = [e["id"] for e in brick(tri, date=YESTERDAY)["legs"]]
    assert all(get(tri, i)["frozen"] for i in ids)
    undone(tri, lambda: ok(tri.post(f"/api/calendar/{ids[1]}/unfreeze")))
    assert not any(get(tri, i)["frozen"] or get(tri, i)["frozen_snapshot"] for i in ids)
    ok(tri.post("/api/undo"))
    assert all(get(tri, i)["frozen"] for i in ids)
    undone(tri, lambda: ok(tri.post(f"/api/calendar/{ids[1]}/catch-up", {"date": SUN})))
    moved_all(tri, ids, SUN)
    assert not any(get(tri, i)["frozen"] for i in ids)
    # a frozen one can't be deleted, changed or separated
    other = brick(tri, date=YESTERDAY)
    assert tri.delete(f"/api/calendar/{other['legs'][0]['id']}").status_code == 409
    assert tri.delete(f"/api/calendar/multi/{other['id']}").status_code == 409


def test_an_open_water_leg_loses_its_distance_with_its_workout(tri):
    made = put(tri, [{"fields": {"workout": tri.lake}, "km": 1.5}, {"fields": ride(tri)}])
    a = made["legs"][0]
    assert a["multi"]["km"] == 1.5
    assert tri.calendar(resolved="true")[0]["multi"]["plan_only"] is True
    ok(tri.put(f"/api/calendar/{a['id']}", {**a, "workout": tri.pool, "duration": None}))
    assert "km" not in get(tri, a["id"])["multi"]


def test_find_and_replace_stays_per_session(tri):
    a, b = brick(tri)["legs"]
    ok(tri.post("/api/calendar/find-replace", {"from": SAT, "to": SAT, "find": {"workout": tri.run}, "change": {"km": 8}}))
    assert get(tri, b["id"])["km"] == 8 and get(tri, a["id"]) == a


# ----------------------------------------------------------------------------- 6. plans
def tri_plan(env, **kw):
    """Two weeks; the final race is a triathlon, week 1 has a brick on Saturday."""
    def leg(week, weekday, fields, mid, n, **m):
        extra = {k: m.pop(k) for k in ("race", "slot") if k in m}
        return {"week": week, "weekday": weekday, **fields, **extra, "multi": {"id": mid, "leg": n, **m}}
    days = [{"week": 1, "weekday": "Tue", **run(env)}, {"week": 1, "weekday": "Thu", **ride(env)},
            leg(1, "Sat", ride(env), "ms_brick", 1, gap="1:00"), leg(1, "Sat", run(env), "ms_brick", 2),
            {"week": 2, "weekday": "Mon", **swim(env)}, {"week": 2, "weekday": "Wed", **run(env)},
            {"week": 2, "weekday": "Fri", **ride(env)},
            leg(2, "Sun", swim(env), "ms_race", 1, gap="2:00", race="final", name="Triathlon"),
            leg(2, "Sun", ride(env), "ms_race", 2, gap="1:00"), leg(2, "Sun", run(env), "ms_race", 3)]
    return ok(env.post("/api/plans", {"id": "", "name": "Tri", "sport": "run", "weeks": 2, "anchor": "race", "days": days, **kw}), 201)


def applied(env, plan, anchor="2026-11-22", **kw):
    r = ok(env.post(f"/api/plans/{plan['id']}/apply", {"anchor_date": anchor, "anchor": "race", **kw}))
    return r["instance"]["id"]


def of(env, iid):
    return {e["from_plan"]["day"]: e for e in env.calendar() if e["from_plan"] and e["from_plan"]["instance"] == iid}


def days(env, plan, mid):
    p = ok(env.get(f"/api/plans/{plan['id']}"))
    return [d for d in sorted(p["days"], key=lambda d: (d.get("multi") or {}).get("leg", 0)) if (d.get("multi") or {}).get("id") == mid]


@pytest.mark.parametrize("shift", range(-3, 4))
def test_a_triathlon_as_final_race_has_no_conflict_on_its_legs(tri, shift):
    plan = tri_plan(tri)
    pv = ok(tri.post(f"/api/plans/{plan['id']}/preview-apply", {"anchor_date": "2026-11-22", "anchor": "race", "day_shift": shift}))
    race = {d["id"] for d in days(tri, plan, "ms_race")}
    assert not [c for c in pv["conflicts"] if c["key"] in race]
    iid = applied(tri, plan, day_shift=shift, on_conflict="add",
                  decisions=[{"conflict": c["key"], "action": "drop"} for c in pv["conflicts"]])
    s = of(tri, iid)
    assert {s[d]["date"] for d in race} == {"2026-11-22"}
    brick_ = [s[d["id"]] for d in days(tri, plan, "ms_brick")]
    assert len({e["date"] for e in brick_}) == 1 and {e["multi"]["id"] for e in brick_} == {f"ms_brick_{iid}"}


def test_apply_shift_and_remove_keep_it_whole(tri):
    plan = tri_plan(tri)
    iid = applied(tri, plan)
    s = of(tri, iid)
    race, brick_ = ([s[d["id"]]["id"] for d in days(tri, plan, m)] for m in ("ms_race", "ms_brick"))
    ok(tri.post(f"/api/calendar/instances/{iid}/shift", {"move_days": 7}))
    moved_all(tri, race, "2026-11-29")
    moved_all(tri, brick_, "2026-11-21")
    ok(tri.post(f"/api/calendar/instances/{iid}/shift", {"day_shift": 1}))
    moved_all(tri, race, "2026-11-29")
    moved_all(tri, brick_, "2026-11-22")
    ok(tri.delete(f"/api/calendar/instances/{iid}"))
    assert tri.calendar() == []


def test_a_conflict_is_asked_once_and_the_answer_goes_for_all(tri):
    plan = tri_plan(tri)
    taken = add(tri, "2026-11-14", **run(tri))
    body = {"anchor_date": "2026-11-22", "anchor": "race", "on_conflict": "ask"}
    r = tri.post(f"/api/plans/{plan['id']}/preview-apply", {**body})
    pv = ok(r)
    legs = [d["id"] for d in days(tri, plan, "ms_brick")]
    asked = [c["key"] for c in pv["conflicts"] if c["key"] in legs]
    assert asked == legs[:1]
    iid = applied(tri, plan, on_conflict="ask", decisions=[{"conflict": legs[0], "action": "skip"}])
    assert not set(legs) & set(of(tri, iid)) and get(tri, taken["id"])
    ok(tri.post("/api/undo"))
    iid = applied(tri, plan, on_conflict="ask", decisions=[{"conflict": legs[1], "action": "move_to", "date": "2026-11-13"}])
    moved_all(tri, [of(tri, iid)[k]["id"] for k in legs], "2026-11-13")


def edit(env, plan, fn):
    p = ok(env.get(f"/api/plans/{plan['id']}"))
    fn(p)
    return ok(env.put(f"/api/plans/{plan['id']}", p))


def update(env, iid, **body):
    pv = ok(env.post(f"/api/calendar/instances/{iid}/preview-update-from-plan", body))
    return pv, ok(env.post(f"/api/calendar/instances/{iid}/update-from-plan", body))


def test_update_from_plan_takes_the_whole_or_none(tri):
    plan = tri_plan(tri)
    iid = applied(tri, plan)
    pv = ok(tri.post(f"/api/calendar/instances/{iid}/preview-update-from-plan", {}))
    assert pv["up_to_date"] and not pv["plan_changed"]
    legs = [d["id"] for d in days(tri, plan, "ms_brick")]

    def longer(p):
        next(d for d in p["days"] if d["id"] == legs[1])["km"] = 9
    edit(tri, plan, longer)
    pv, _ = update(tri, iid)
    assert [r["key"] for r in pv["rows"]] == [legs[1]] and of(tri, iid)[legs[1]]["km"] == 9
    # the ride edited here, the run changed in the plan: neither is taken, unless asked for one of them
    e = of(tri, iid)[legs[0]]
    ok(tri.put(f"/api/calendar/{e['id']}", {**e, "duration": "2:00"}))

    def shorter(p):
        next(d for d in p["days"] if d["id"] == legs[1])["km"] = 4
    edit(tri, plan, shorter)
    pv = ok(tri.post(f"/api/calendar/instances/{iid}/preview-update-from-plan", {}))
    assert {r["key"]: (r["edited"], r["take"]) for r in pv["rows"]} == {legs[0]: (True, False), legs[1]: (True, False)}
    update(tri, iid)
    assert (of(tri, iid)[legs[0]]["duration"], of(tri, iid)[legs[1]]["km"]) == ("2:00", 9)


def test_taking_one_leg_of_the_plan_takes_all(tri):
    plan = tri_plan(tri)
    iid = applied(tri, plan)
    legs = [d["id"] for d in days(tri, plan, "ms_brick")]
    e = of(tri, iid)[legs[0]]
    ok(tri.put(f"/api/calendar/{e['id']}", {**e, "duration": "2:00"}))
    edit(tri, plan, lambda p: next(d for d in p["days"] if d["id"] == legs[1]).update(km=4))
    undone(tri, lambda: update(tri, iid, take_plan=[legs[1]]))
    s = of(tri, iid)
    assert (s[legs[0]]["duration"], s[legs[1]]["km"]) == ("1:00", 4)


def test_a_leg_added_moved_separated_in_the_plan_follows_on_the_calendar(tri):
    plan = tri_plan(tri)
    iid = applied(tri, plan)
    legs = [d["id"] for d in days(tri, plan, "ms_brick")]
    # the plan's day moved: one leg is enough
    edit(tri, plan, lambda p: next(d for d in p["days"] if d["id"] == legs[0]).update(weekday="Sun"))
    assert {d["weekday"] for d in days(tri, plan, "ms_brick")} == {"Sun"}
    update(tri, iid)
    moved_all(tri, [of(tri, iid)[k]["id"] for k in legs], "2026-11-15")

    def third(p):
        next(d for d in p["days"] if d["id"] == legs[1])["multi"]["gap"] = "0:30"
        p["days"].append({"week": 1, "weekday": "Sun", **ride(tri), "multi": {"id": "ms_brick", "leg": 3}})
    edit(tri, plan, third)
    update(tri, iid)
    legs = [d["id"] for d in days(tri, plan, "ms_brick")]
    moved_all(tri, [of(tri, iid)[k]["id"] for k in legs], "2026-11-15")

    def separate(p):
        for d in p["days"]:
            if (d.get("multi") or {}).get("id") == "ms_brick":
                d["multi"] = None
    edit(tri, plan, separate)
    update(tri, iid)
    assert not any("multi" in of(tri, iid)[k] for k in legs)
    pv = ok(tri.post(f"/api/calendar/instances/{iid}/preview-update-from-plan", {}))
    assert pv["up_to_date"]


def test_a_leg_moved_or_deleted_in_the_plan_builder_keeps_the_plan_whole(tri):
    plan = tri_plan(tri)
    race = [d["id"] for d in days(tri, plan, "ms_race")]

    def drop(p):
        p["days"] = [d for d in p["days"] if d["id"] != race[0]]
    undone(tri, lambda: edit(tri, plan, drop))
    left = days(tri, plan, "ms_race")
    assert [(d["multi"]["leg"], d.get("race")) for d in left] == [(1, "final"), (2, None)]
    assert left[0]["multi"]["name"] == "Triathlon"


def test_a_copied_leg_in_a_plan_copies_the_whole(tri):
    plan = tri_plan(tri)

    def copy_(p):
        src = next(d for d in p["days"] if (d.get("multi") or {}).get("id") == "ms_brick" and d["multi"]["leg"] == 2)
        p["days"].append({**copy.deepcopy(src), "id": "", "weekday": "Sun"})
    edit(tri, plan, copy_)
    p = ok(tri.get(f"/api/plans/{plan['id']}"))
    new = [d for d in p["days"] if d["week"] == 1 and d["weekday"] == "Sun"]
    assert sorted(d["multi"]["leg"] for d in new) == [1, 2] and len({d["multi"]["id"] for d in new}) == 1
    assert new[0]["multi"]["id"] != "ms_brick" and len(days(tri, plan, "ms_brick")) == 2


def test_save_back_takes_the_whole_or_none(tri):
    plan = tri_plan(tri)
    iid = applied(tri, plan)
    legs = [d["id"] for d in days(tri, plan, "ms_brick")]
    e = of(tri, iid)[legs[1]]
    ok(tri.put(f"/api/calendar/{e['id']}", {**e, "km": 7}))
    url = f"/api/plans/{plan['id']}/save-from-instance"
    pv = ok(tri.post(url, {"instance": iid, "mode": "overwrite"}))
    assert [r["key"] for r in pv["diff"] if r["key"]] == [legs[1]]
    ok(tri.post(url, {"instance": iid, "mode": "overwrite", "confirm": True}))
    assert [d.get("km") for d in days(tri, plan, "ms_brick")] == [None, 7]
    assert {d["multi"]["id"] for d in days(tri, plan, "ms_brick")} == {"ms_brick"}
    assert ok(tri.post(f"/api/calendar/instances/{iid}/preview-update-from-plan", {}))["up_to_date"]
    # both changed: one of them alone isn't written
    for k, fields in ((legs[0], {"duration": "2:00"}), (legs[1], {"km": 12})):
        e = of(tri, iid)[k]
        ok(tri.put(f"/api/calendar/{e['id']}", {**e, **fields}))
    pv = ok(tri.post(url, {"instance": iid, "mode": "overwrite", "include": [legs[0]]}))
    assert {r["key"]: (r["ticked"], r["together"]) for r in pv["diff"] if r["key"]} == {
        legs[0]: (False, [legs[1]]), legs[1]: (False, [legs[0]])}
    ok(tri.post(url, {"instance": iid, "mode": "overwrite", "include": legs, "confirm": True}))
    assert [(d["duration"] or d["km"]) for d in days(tri, plan, "ms_brick")] == ["2:00", 12]


def test_a_plan_from_the_calendar_keeps_the_legs_with_their_own_ids(tri):
    made = triathlon(tri, date="2026-11-22", name="A race")
    add(tri, "2026-11-17", **run(tri))
    p = ok(tri.post("/api/plans/from-calendar", {"from": "2026-11-16", "to": "2026-11-22", "name": "Copy",
                                                 "races": {"2026-11-22": "final"}}), 201)
    legs = sorted((d for d in p["days"] if d.get("multi")), key=lambda d: d["multi"]["leg"])
    assert [d["multi"]["leg"] for d in legs] == [1, 2, 3] and legs[0]["multi"]["name"] == "A race"
    assert legs[0]["multi"]["id"] != made["id"] and [d.get("race") for d in legs] == ["final", None, None]


def test_the_fingerprint_of_a_plain_day_is_what_it_was():
    entry = {"workout": "wo_1", "sport": "run", "km": 8, "week": "W1"}
    assert P.content_hash(entry) == P.content_hash({**entry, "multi": None}) == "ed0857a8208f907e"
    joined = {**entry, "multi": {"id": "ms_a", "leg": 1}}
    assert P.content_hash(joined) != P.content_hash(entry)
    assert P.content_hash(joined) == P.content_hash({**entry, "multi": {"id": "ms_a_pi_1", "leg": 1},
                                                     "from_plan": {"instance": "pi_1", "plan": "p", "day": "d", "week": 1, "weekday": "Sat"}})


# ----------------------------------------------------------------------------- 7. share files
def test_a_share_file_says_9_only_with_a_joined_day(tri):
    plan = tri_plan(tri)
    file = ok(tri.post("/api/exchange/export", {"plans": [plan["id"]]}))
    schema = json.loads(X_SCHEMA.read_text(encoding="utf-8"))
    assert file["schema"] == 9 and not Checker(schema).errors(schema, file)
    plain = ok(tri.post("/api/plans", {"id": "", "name": "Plain", "sport": "run", "weeks": 1, "anchor": "start", "days": [
        {"week": 1, "weekday": "Tue", **run(tri)}]}), 201)
    assert ok(tri.post("/api/exchange/export", {"plans": [plain["id"]]}))["schema"] < 9
    ok(tri.delete(f"/api/plans/{plan['id']}"))
    ok(tri.post("/api/exchange/import", {"file": file, "apply": True}))
    p = next(p for p in tri.ws()["plans"] if p["name"] == "Tri")
    assert [d["multi"]["leg"] for d in p["days"] if d.get("multi")] == [1, 2, 1, 2, 3]
    # a hand-made file with a hole in the legs is refused
    file["plans"][0]["days"] = [d for d in file["plans"][0]["days"] if (d.get("multi") or {}).get("leg") != 2]
    file["plans"][0]["name"] = "Other"
    assert tri.post("/api/exchange/import", {"file": file, "apply": True}).status_code == 422


# ----------------------------------------------------------------------------- 8. events
def test_one_event_for_the_whole_in_the_ics_and_on_google(tri):
    made = put(tri, [{"fields": swim(tri), "gap": "2:00", "time": "0:30:00"}, {"fields": ride(tri), "gap": "1:00", "time": "1:00:00"},
                     {"fields": run(tri), "time": "0:25:00"}], start="08:00", name="Sprint")
    add(tri, **run(tri, slot="pm"))
    ws = tri.state.require_store().workspace()
    text = exports.ics_text(ws, "20261022T000000Z").replace("\r\n ", "")
    events = text.split("BEGIN:VEVENT")[1:]
    assert len(events) == 2
    assert f"-{SAT}@" in events[0] and f"-{SAT}-2@" in events[1]
    assert "SUMMARY:Sprint · ~2 h\r\n" in events[0] and "CATEGORIES:Swim" in events[0]
    assert "DTSTART:20261107T080000" in events[0] and "DTEND:20261107T100000" in events[0]
    assert events[0].count("Transition ") == 2 and "Transition 2:00\\n2. Endurance" in events[0] and "Time: 0:30:00" in events[0]
    wanted = google_sync.wanted_events(ws, dt.date(2026, 10, 22), dt.timezone.utc)
    assert len(wanted) == 2 and wanted[0].key == made["legs"][0]["id"] and wanted[0].body["summary"] == "Sprint · ~2 h"
    assert "\n\nTransition 2:00\n\n2. Endurance" in wanted[0].body["description"]


def test_a_brick_without_a_name_and_the_event_of_a_plain_session(tri):
    add(tri, SUN, **run(tri))
    ws = tri.state.require_store().workspace()
    alone = exports.ics_text(ws, "20261022T000000Z")
    brick(tri)
    ws = tri.state.require_store().workspace()
    text = exports.ics_text(ws, "20261022T000000Z")
    title = next(l for l in text.replace("\r\n ", "").split("\r\n") if l.startswith("SUMMARY:Endurance"))
    assert " + Easy · 5 km" in title and title.count("~") == 1 and (ws.settings.garmin_prefix or "\0") not in title
    plain = alone[alone.index("BEGIN:VEVENT"):alone.index("END:VEVENT")]
    assert plain in text


# ----------------------------------------------------------------------------- 9. Garmin: never half
def test_a_push_sends_the_whole_in_place_of_its_legs(tri):
    a, b = add(tri, **ride(tri)), add(tri, **run(tri))
    alone = add(tri, SUN, **run(tri, km=9))
    push(tri)
    assert status(tri)["pending_changes"] == 0 and len(fakes.FakeGarmin.W) == 3
    made = put(tri, [{"entry": a["id"]}, {"entry": b["id"]}])
    st = status(tri)
    assert st["pending_changes"] == 1 and "left_out" not in st
    ws = tri.state.require_store().workspace()
    file = exports.garmin_export(ws, dt.datetime(2026, 10, 22))
    assert [r["date"] for r in file["schedule"]] == [SAT, SUN]
    # separated before a push: they are plain sessions again, still on Garmin as they are
    ok(tri.delete(f"/api/calendar/multi/{made['id']}"))
    assert status(tri)["pending_changes"] == 0 and dry(tri)["nothing_to_do"]
    put(tri, [{"entry": a["id"]}, {"entry": b["id"]}])
    push(tri)
    assert len(fakes.FakeGarmin.C) == 2 and status(tri)["pending_changes"] == 0
    assert get(tri, a["id"])["garmin"]["multi_hash"] == get(tri, b["id"])["garmin"]["multi_hash"]
    assert "multi_hash" not in get(tri, alone["id"])["garmin"]


def test_a_date_changed_on_garmin_moves_all_the_legs(tri):
    a, b = add(tri, **ride(tri)), add(tri, **run(tri))
    push(tri)
    put(tri, [{"entry": a["id"]}, {"entry": b["id"]}])
    fakes.FakeGarmin.C[get(tri, b["id"])["garmin"]["calendar_item_id"]]["date"] = SUN
    pull = ok(tri.post("/api/garmin/pull", {}))
    assert [(c["entry"], c["proposed"]) for c in pull["changes"]] == [(b["id"], "move")]
    ok(tri.client.post("/api/garmin/pull/apply", headers={"If-Match": tri.etag()}, json={
        "pull_id": pull["pull_id"], "decisions": [{"key": pull["changes"][0]["key"], "action": "move"}]}))
    moved_all(tri, [a["id"], b["id"]], SUN)


def test_a_session_sent_in_a_multisport_workout_isnt_on_garmin_as_it_is(tri):
    a = add(tri, **run(tri))
    push(tri)
    e = get(tri, a["id"])
    e["garmin"] = {**e["garmin"], "multi_hash": "0123abcd"}
    tri.state.require_store().apply_change(ChangeOp("push", [Patch(("calendar", a["id"]), None, e)]), origin="system")
    assert status(tri)["pending_changes"] == 1


# ----------------------------------------------------------------------------- 10. the AI's batch
def batch(env, *ops_, strict=True):
    return ok(env.post("/api/batch/preview", {"label": "x", "ops": list(ops_), "strict": strict}))


def test_the_batch_joins_moves_and_separates(tri):
    b = add(tri, **run(tri))
    pv = batch(tri, {"op": "add_session", "ref": "$ride", "date": SAT, "workout": tri.ride, "duration": "1:00"},
               {"op": "join_sessions", "ref": "$brick", "sessions": ["$ride", b["id"]], "name": "Brick", "gaps": ["2:00"]},
               {"op": "move_session", "id": b["id"], "to": SUN})
    assert pv["can_apply"] and pv["refused"] == []
    assert len(pv["ops"][2]["moved_with"]) == 1
    ok(tri.post("/api/batch/apply", {"preview_id": pv["preview_id"]}, headers={"If-Match": pv["etag"]}))
    legs = tri.calendar(**{"from": SUN, "to": SUN})
    assert [(e["sport"], e["multi"]["leg"], e["multi"].get("gap"), e["multi"].get("name")) for e in legs] == [
        ("bike", 1, "2:00", "Brick"), ("run", 2, None, None)]
    c = add(tri, SUN, **swim(tri))
    pv = batch(tri, {"op": "join_sessions", "sessions": [c["id"], legs[0]["id"]]})
    assert pv["ops"][0]["sessions"] == [c["id"], legs[0]["id"], legs[1]["id"]] and pv["ops"][0]["id"] == legs[0]["multi"]["id"]
    row = next(r for r in pv["diff"] if r["id"] == c["id"])
    assert row["session"]["multi_before"] is None and row["session"]["multi_after"]["leg"] == 1
    pv = batch(tri, {"op": "separate_sessions", "session": legs[1]["id"]})
    ok(tri.post("/api/batch/apply", {"preview_id": pv["preview_id"]}, headers={"If-Match": pv["etag"]}))
    assert not any("multi" in e for e in tri.calendar())
    pv = batch(tri, {"op": "separate_sessions", "session": legs[1]["id"]}, strict=False)
    assert pv["refused"] and not pv["can_apply"]


# ----------------------------------------------------------------------------- 11. fewer than two such sports
def test_an_athlete_with_one_such_sport_cant_make_one(make_env):
    env = empty_env(make_env, "one")
    env.enable("strength")
    file = json.loads((EXAMPLES / "starter.alex.json").read_text(encoding="utf-8"))
    ok(env.post("/api/exchange/import", {"file": file, "apply": True}))
    env.run = next(w["id"] for w in ok(env.get("/api/workouts")) if w["sport"] == "run")
    r = env.put("/api/calendar/multi", {"date": SAT, "legs": [{"fields": run(env)}, {"fields": run(env)}]})
    refused(r, "multisport.two_sports")
    add(env, **run(env))
    assert "multi" not in json.dumps(env.calendar(resolved="true")) and '"multi"' not in env.file_bytes().decode("utf-8")
    sports = {s["sport"]: s["can_be_leg"] for s in ok(env.get("/api/sports"))["sports"]}
    assert (sports["run"], sports["bike"], sports["swim"], sports["strength"]) == (True, True, True, False)


# ----------------------------------------------------------------------------- the module alone
def test_an_id_of_a_plan_and_of_its_applied_one():
    assert MS.plan_id("ms_a_pi_1", "pi_1") == "ms_a" and MS.plan_id("ms_a", "pi_1") == "ms_a" and MS.plan_id("ms_a", None) == "ms_a"
    assert MS.new_id("c_ab12", ["ms_ab12"]) == "ms_ab12_2"
    assert MS.time_seconds("1:02:03") == 3723 and MS.time_seconds("62:03") is None and MS.gap_seconds("2:30") == 150
