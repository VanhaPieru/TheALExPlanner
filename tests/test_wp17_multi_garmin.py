"""WP17 M8, step T2 (docs/sports/multisport.md#data, docs/garmin-format.md#multisport): a multisport session and Garmin.
Made-up numbers; Garmin is the fake one.

1 join and split, against Garmin's own two files; 2 the workout the app sends; 3 a push, its rows, its links and the count;
4 joined, separated, moved, deleted after a push; 5 a push stopped halfway; 6 open water, one leg sent alone; 7 left out: names, two pools; 8 what
Garmin deletes: prune, remove, the cleanup; frozen days and the export; 9 the pull; 10 reading a multisport workout back."""
import copy
import datetime as dt
import json
from pathlib import Path

import pytest

from test_wp17_multi import (MON, SAT, SUN, YESTERDAY, add, brick, moved_all, put, ride, run, swim, tri,  # noqa: F401
                             triathlon)
from test_wp17_strength_garmin import dry, execute, garmin, get, ok, push, status  # noqa: F401

from alex import exports
from alex import garmin_tools as GT
from alex import model as M
from alex import multisport_garmin as MG
from fakes import FakeGarmin

FIXTURES = Path(__file__).resolve().parent / "fixtures" / "garmin"
FILES = ["multi_sport", "multi_sport_handbuilt"]
POOL = {"poolLength": 25.0, "poolLengthUnit": {"unitId": 1, "unitKey": "meter", "factor": 100.0}}


def garmin_file(name):
    return json.loads((FIXTURES / f"{name}.json").read_text(encoding="utf-8"))


def walk(steps, parent=None):
    """(the repeat it is in, step) of every step, in order."""
    for s in steps or []:
        yield parent, s
        yield from walk(s.get("workoutSteps"), s)


def numbers(workout):
    """Every number Garmin orders a workout by: per segment its order and sport, per step its two numbers."""
    return [(seg["segmentOrder"], seg["sportType"]["sportTypeKey"],
             [(s["type"], s["stepOrder"], s.get("childStepId")) for _p, s in walk(seg["workoutSteps"])])
            for seg in workout["workoutSegments"]]


class Leg:
    description = ""

    class sport:
        @staticmethod
        def label():
            return "Run"


def names():
    return sorted(w["workoutName"] for w in FakeGarmin.W.values())


def on_calendar():
    """(date, workout name) of Garmin's calendar."""
    return sorted((c["date"], FakeGarmin.W[c["workoutId"]]["workoutName"]) for c in FakeGarmin.C.values())


def links(env, ids):
    return [get(env, i).get("garmin") for i in ids]


def ids_of(made):
    return [e["id"] for e in made["legs"]]


def counts(d, *keys):
    return tuple(d["counts"].get(k, 0) for k in keys or ("create", "update", "schedule", "unschedule", "delete"))


def edit(env, eid, **fields):
    return ok(env.put(f"/api/calendar/{eid}", {**get(env, eid), **fields}))


def whole(env, eid):
    """The resolved ``multi`` of leg 1."""
    return next(e for e in env.calendar(resolved="true") if e["id"] == eid)["multi"]


def check(env):
    """A check for changes on Garmin."""
    return ok(env.post("/api/garmin/pull", {}))


def apply_pull(env, pull, *actions, code=200):
    actions = actions or [c["proposed"] for c in pull["changes"]]
    return ok(env.client.post("/api/garmin/pull/apply", headers={"If-Match": env.etag()}, json={
        "pull_id": pull["pull_id"],
        "decisions": [{"key": c["key"], "action": a} for c, a in zip(pull["changes"], actions)]}), code)


def settled(env):
    """Garmin has everything as it is: nothing is counted, and a push would do nothing."""
    st = status(env)
    return st["pending_changes"] == 0 and "left_out" not in st and dry(env)["nothing_to_do"]


# ----------------------------------------------------------------------------- 1 join and split
@pytest.mark.parametrize("name", FILES)
def test_garmins_own_workouts_split_and_joined_have_garmins_numbers(name):
    file = garmin_file(name)
    parts = MG.split(file)
    assert len(parts) == len(file["workoutSegments"])
    for part, seg in zip(parts, file["workoutSegments"]):
        (one,) = part["workoutSegments"]
        assert one["segmentOrder"] == 1 and part["sportType"] == seg["sportType"]
        assert [s["stepOrder"] for _p, s in walk(one["workoutSteps"])] == list(range(1, len(list(walk(seg["workoutSteps"]))) + 1))
    before = copy.deepcopy(parts)
    joined, _version = MG.join("Again", [(Leg, p) for p in parts], file["isSessionTransitionEnabled"], "ALEX")
    assert parts == before and numbers(joined) == numbers(file)
    assert joined["sportType"] == file["sportType"]
    assert joined["isSessionTransitionEnabled"] is file["isSessionTransitionEnabled"]
    for mine, theirs in zip(joined["workoutSegments"], file["workoutSegments"]):         # nothing of a step is lost
        a, b = ([{k: v for k, v in s.items() if k != "workoutSteps"} for _p, s in walk(x["workoutSteps"])] for x in (mine, theirs))
        assert a == b and mine["sportType"] == theirs["sportType"]


def test_the_pool_is_on_the_workout_and_on_the_swim_as_garmins_website_writes_it():
    file = garmin_file("multi_sport")
    joined, _v = MG.join("x", [(Leg, p) for p in MG.split(file)], True, "ALEX")
    assert {k: joined[k] for k in POOL} == {k: file[k] for k in POOL} == POOL
    for mine, theirs in zip(joined["workoutSegments"], file["workoutSegments"]):
        assert mine.get("poolLength") == theirs["poolLength"] and mine.get("poolLengthUnit") == theirs["poolLengthUnit"]


# ----------------------------------------------------------------------------- 2 the workout the app sends
def test_a_pool_triathlon_is_one_workout_numbered_like_garmins(tri):
    ids = ids_of(triathlon(tri, name="Tri day"))
    alone = {e.id: p for e, p in own_payloads(tri, ids)}
    push(tri)
    (w,) = FakeGarmin.W.values()
    assert w["workoutName"] == "ALEX · Tri day" and w["sportType"] == garmin_file("multi_sport")["sportType"]
    assert [s["sportType"]["sportTypeKey"] for s in w["workoutSegments"]] == ["swimming", "cycling", "running"]
    assert [s["segmentOrder"] for s in w["workoutSegments"]] == [1, 2, 3]
    assert {k: w[k] for k in POOL} == POOL and {k: w["workoutSegments"][0][k] for k in POOL} == POOL
    assert not any(k in s for s in w["workoutSegments"][1:] for k in POOL)
    steps = [x for s in w["workoutSegments"] for x in walk(s["workoutSteps"])]
    assert [s["stepOrder"] for _p, s in steps] == list(range(1, len(steps) + 1))
    groups = [s for _p, s in steps if "workoutSteps" in s]
    assert groups and [g["childStepId"] for g in groups] == list(range(1, len(groups) + 1))
    for parent, s in steps:
        if "workoutSteps" not in s:
            assert s.get("childStepId") == (parent["childStepId"] if parent else None)
    assert w["estimatedDurationInSecs"] == sum(alone[i]["estimatedDurationInSecs"] for i in ids)       # without the gaps
    assert w["isSessionTransitionEnabled"] is True and "estimatedDistanceInMeters" not in w and "subSportType" not in w
    # each segment is the leg's own payload, but for the numbers
    for i, seg in zip(ids, w["workoutSegments"]):
        mine = [{k: v for k, v in s.items() if k not in ("stepOrder", "childStepId", "workoutSteps")}
                for _p, s in walk(seg["workoutSteps"])]
        assert mine == [{k: v for k, v in s.items() if k not in ("stepOrder", "childStepId", "workoutSteps")}
                        for _p, s in walk(alone[i]["workoutSegments"][0]["workoutSteps"])]


def own_payloads(env, ids):
    """(session, its payload as a session of its own)."""
    from alex.engine import Engine
    ws = env.state.require_store().workspace()
    engine = Engine(ws)
    return [(e, engine.payload(engine.resolve_day(e))[0]) for i in ids for e in ws.calendar if e.id == i]


def test_a_brick_and_the_same_sport_twice(tri):
    brick(tri)
    intervals = tri.w["bike", "30/30"]
    put(tri, [{"fields": run(tri)}, {"fields": {"workout": intervals, "sport": "bike"}}, {"fields": run(tri, km=3)}], SUN,
        name="Duathlon", transitions=False)
    push(tri)
    by = {w["workoutName"]: w for w in FakeGarmin.W.values()}
    duo = by.pop("ALEX · Duathlon")
    (two,) = by.values()
    assert two["workoutName"].startswith("ALEX · Endurance") and " + " in two["workoutName"]
    assert two["workoutName"].count("ALEX · ") == 1 and "poolLength" not in two
    assert [s["sportType"]["sportTypeKey"] for s in duo["workoutSegments"]] == ["running", "cycling", "running"]
    assert duo["isSessionTransitionEnabled"] is False and two["isSessionTransitionEnabled"] is True
    orders = [s["stepOrder"] for seg in duo["workoutSegments"] for _p, s in walk(seg["workoutSteps"])]
    assert orders == list(range(1, len(orders) + 1))


def test_the_description_says_each_leg_and_ends_with_the_tag(tri):
    ids = ids_of(triathlon(tri))
    push(tri)
    (w,) = FakeGarmin.W.values()
    link = links(tri, ids)[0]
    assert w["description"].endswith(f"[ALEX:{link['multi_hash']}]") and len(w["description"]) <= 500
    long = [(type("L", (Leg,), {"description": "x" * 400}), p) for p in MG.split(garmin_file("multi_sport"))]
    out, version = MG.join("x", long, True, "ALEX")
    assert len(out["description"]) <= 500 and out["description"].startswith("Run\nxxx")
    assert out["description"].endswith(f"\n\n[ALEX:{version}]")


@pytest.mark.parametrize("change, new", [
    (lambda m: m["legs"][1].update(fields={"km": 6}), True),
    (lambda m: m["legs"].reverse(), True),
    (lambda m: m.update(name="Other"), True),
    (lambda m: m.update(transitions=False), True),
    (lambda m: m["legs"][0].update(gap="5:00"), False),
    (lambda m: m["legs"][0].update(time="0:59:00"), False),
    (lambda m: m.update(start="08:30"), False),
], ids=["size", "order", "name", "switch", "gap", "target time", "start"])
def test_what_makes_another_version(tri, change, new):
    made = put(tri, [{"fields": ride(tri)}, {"fields": run(tri)}], name="Brick")
    push(tri)
    ids = ids_of(made)
    body = {"id": made["id"], "date": SAT, "name": "Brick", "legs": [{"entry": i} for i in ids]}
    change(body)
    for leg in body["legs"]:
        if "fields" in leg:
            leg["fields"] = {**{k: v for k, v in get(tri, leg["entry"]).items() if k not in ("garmin", "multi", "id")},
                             **leg["fields"]}
    ok(tri.put("/api/calendar/multi", body))
    assert status(tri)["pending_changes"] == int(new)
    assert dry(tri)["nothing_to_do"] is not new
    first = min((get(tri, i) for i in ids), key=lambda e: e["multi"]["leg"])["id"]
    assert whole(tri, first)["on_garmin"] is not new
    if new:
        push(tri)
        assert settled(tri) and len(FakeGarmin.W) == 1 and len(FakeGarmin.C) == 1


# ----------------------------------------------------------------------------- 3 a push
def test_one_row_one_item_one_count_and_a_link_on_every_leg(tri):
    ids = ids_of(triathlon(tri, name="Tri day"))
    add(tri, SUN, **run(tri))
    st = status(tri)
    assert st["pending_changes"] == 2 and "left_out" not in st
    d = dry(tri)
    assert counts(d) == (2, 0, 2, 0, 0)
    row, plain = [r for r in d["rows"] if r["op"] == "schedule"]
    assert (row["name"], row["date"], row["entry"], row["legs"]) == ("ALEX · Tri day", SAT, ids[0], ids)
    assert "legs" not in plain
    res = execute(tri, d)
    assert res["errors"] == [] and on_calendar()[0] == (SAT, "ALEX · Tri day") and len(FakeGarmin.C) == 2
    got = links(tri, ids)
    assert len({(g["workout_id"], g["calendar_item_id"], g["multi_hash"], g["multi_name"]) for g in got}) == 1
    assert got[0]["multi_name"] == "ALEX · Tri day"
    resolved = {e["id"]: e for e in tri.calendar(resolved="true")}
    for i, g in zip(ids, got):                             # each leg has its own version, name and steps
        assert g["pushed_hash"] == resolved[i]["hash"] and g["pushed_snapshot"]["name"] == resolved[i]["name"]
        assert g["pushed_snapshot"]["date"] == SAT and g["pushed_snapshot"]["steps"]
    m = resolved[ids[0]]["multi"]
    assert m["on_garmin"] is True and m["hash"] == got[0]["multi_hash"]
    assert settled(tri) and counts(dry(tri), "already_right") == (2,)


def test_the_preview_says_whether_it_is_sent_and_its_version(tri):
    body = {"date": SAT, "legs": [{"fields": ride(tri)}, {"fields": run(tri)}]}
    pv = ok(tri.post("/api/preview/multi", body))
    assert pv["sent"] is True and pv["not_sent"] is None and all(r["sent"] for r in pv["legs"])
    made = ok(tri.put("/api/calendar/multi", body))
    push(tri)
    assert links(tri, ids_of(made))[0]["multi_hash"] == pv["hash"]


def test_the_ai_reads_on_garmin_for_each_leg(tri):
    from alex import mcp_server
    assert "multi_hash" in Path(mcp_server.__file__).read_text(encoding="utf-8")
    ids = ids_of(brick(tri))
    push(tri)
    rows = {e["id"]: e for e in tri.calendar(resolved="true")}
    assert rows[ids[0]]["multi"]["on_garmin"] and rows[ids[1]]["garmin"]["multi_hash"] == rows[ids[0]]["multi"]["hash"]


# ----------------------------------------------------------------------------- 4 joined, separated, moved, deleted
def test_joining_two_sent_sessions_replaces_them_and_separating_puts_them_back(tri):
    a, b = add(tri, **ride(tri)), add(tri, **run(tri))
    push(tri)
    single = on_calendar()
    made = put(tri, [{"entry": a["id"]}, {"entry": b["id"]}], name="Brick")
    ids = ids_of(made)
    assert status(tri)["pending_changes"] == 1 and whole(tri, ids[0])["on_garmin"] is False
    d, res = push(tri)
    assert counts(d)[:4] == (1, 0, 1, 2) and res["errors"] == []
    assert on_calendar() == [(SAT, "ALEX · Brick")] and settled(tri)
    ok(tri.delete(f"/api/calendar/multi/{made['id']}"))
    assert status(tri)["pending_changes"] == 2
    push(tri)
    assert on_calendar() == single and settled(tri)
    assert all("multi_hash" not in g and "multi_name" not in g for g in links(tri, ids))


def test_a_leg_taken_out_after_a_push_isnt_on_garmin_as_it_is(tri):
    made = triathlon(tri, name="Tri day")
    ids = ids_of(made)
    push(tri)
    ok(tri.put("/api/calendar/multi", {"id": made["id"], "date": SAT, "name": "Tri day",
                                       "legs": [{"entry": ids[1]}, {"entry": ids[2]}]}))
    left = {e["id"] for e in tri.calendar()} & {ids[0]}
    d, res = push(tri)
    assert res["errors"] == [] and settled(tri)
    assert len([x for x in on_calendar() if x[1] == "ALEX · Tri day"]) == 1
    assert len(FakeGarmin.C) == 1 + len(left)
    for i in left:
        assert "multi_hash" not in get(tri, i)["garmin"]


def test_moving_it_moves_the_one_item_and_deleting_it_takes_it_off(tri):
    ids = ids_of(brick(tri, name="Brick"))
    push(tri)
    edit(tri, ids[1], date=SUN)
    d, res = push(tri)
    assert counts(d)[:4] == (0, 0, 1, 1) and on_calendar() == [(SUN, "ALEX · Brick")] and settled(tri)
    ok(tri.delete(f"/api/calendar/{ids[0]}"))
    push(tri)
    assert "ALEX · Brick" not in [n for _d, n in on_calendar()] and settled(tri)


def test_the_same_whole_on_two_days_is_one_workout_twice(tri):
    a, b = ids_of(brick(tri, name="Brick")), ids_of(brick(tri, SUN, name="Brick"))
    push(tri)
    assert names() == ["ALEX · Brick"] and on_calendar() == [(SAT, "ALEX · Brick"), (SUN, "ALEX · Brick")]
    ga, gb = links(tri, a)[0], links(tri, b)[0]
    assert ga["workout_id"] == gb["workout_id"] and ga["calendar_item_id"] != gb["calendar_item_id"] and settled(tri)


def test_a_one_sport_workout_never_becomes_a_multisport_one(tri):
    """A plain ride, then a whole of the same name: a new workout is made, Garmin's own ride isn't rewritten."""
    a = add(tri, **ride(tri))
    push(tri)
    (wid,) = FakeGarmin.W
    name = names()[0].split(" · ", 1)[1]
    put(tri, [{"entry": a["id"]}, {"fields": run(tri)}], name=name)
    d, res = push(tri)
    assert counts(d)[0:2] == (1, 0) and res["errors"] == [] and settled(tri)
    (item,) = FakeGarmin.C.values()
    assert item["workoutId"] != wid and MG.is_multisport(FakeGarmin.W[item["workoutId"]])
    assert wid not in FakeGarmin.W or not MG.is_multisport(FakeGarmin.W[wid])


def test_a_multisport_workout_no_session_is_linked_to_never_becomes_a_run(tri):
    """As after a push whose links weren't saved, the whole then separated and a run given its name."""
    ids = ids_of(brick(tri, name="Easy"))
    push(tri)
    (wid,) = FakeGarmin.W
    for i in ids:
        ok(tri.delete(f"/api/calendar/{i}"))
    w = ok(tri.get(f"/api/workouts/{tri.run}"))
    new = ok(tri.post("/api/workouts", {**{k: v for k, v in w.items() if k in M.Workout.__dataclass_fields__}, "id": "",
                                        "name": "Easy", "name_pattern": "Easy"}), 201)
    add(tri, SAT, **run(tri, workout=new["id"]))
    d, res = push(tri)
    assert counts(d)[:2] == (1, 0) and res["errors"] == [] and settled(tri)
    ((_i, item),) = FakeGarmin.C.items()
    assert item["workoutId"] != wid and not MG.is_multisport(FakeGarmin.W[item["workoutId"]])


def test_two_separated_sessions_that_still_share_an_entry_follow_it(tri):
    """Separated here, not pushed yet, and Garmin's one entry moved, or taken off."""
    made = brick(tri, name="Brick")
    ids = ids_of(made)
    push(tri)
    ok(tri.delete(f"/api/calendar/multi/{made['id']}"))
    (item,) = FakeGarmin.C
    FakeGarmin.move_item(item, SUN)
    pull = check(tri)
    (row,) = pull["changes"]
    assert sorted(row["legs"]) == sorted(ids) and row["proposed"] == "move" and row["name"] == "Brick"
    apply_pull(tri, pull)
    assert [get(tri, i)["date"] for i in ids] == [SUN, SUN] and not any(get(tri, i).get("multi") for i in ids)
    FakeGarmin.remove_item(item)
    pull = check(tri)
    assert [sorted(r["legs"]) for r in pull["changes"]] == [sorted(ids)]
    apply_pull(tri, pull, "remove")
    assert not {e["id"] for e in tri.calendar()} & set(ids)


# ----------------------------------------------------------------------------- 5 a push stopped halfway
@pytest.mark.parametrize("kind", ["429", "error"])
@pytest.mark.parametrize("method, n", [("upload_workout", 1), ("unschedule_workout", 1), ("unschedule_workout", 2),
                                       ("schedule_workout", 1)])
def test_a_push_stopped_at_any_call_leaves_nothing_half_sent_and_the_next_one_ends_it(tri, method, n, kind):
    a, b = add(tri, **ride(tri)), add(tri, **run(tri))
    push(tri)
    ids = ids_of(put(tri, [{"entry": a["id"]}, {"entry": b["id"]}], name="Brick"))
    d = dry(tri)
    FakeGarmin.fail_at(method, n, kind)
    res = execute(tri, d)
    assert res["errors"] or res["stopped"]
    for w in FakeGarmin.W.values():                                # a multisport workout there is whole
        assert len(w["workoutSegments"]) == (2 if MG.is_multisport(w) else 1)
    got = links(tri, ids)
    assert len({(g or {}).get("multi_hash") for g in got}) == 1     # every leg is linked to the whole, or none
    for g in got:
        assert g is None or g["calendar_item_id"] is None or g["calendar_item_id"] in FakeGarmin.C
    if not (got[0] or {}).get("multi_hash"):
        assert status(tri)["pending_changes"] == 1
    _d, res = push(tri)
    assert res["errors"] == [] and res["stopped"] is None
    assert on_calendar() == [(SAT, "ALEX · Brick")] and settled(tri)
    assert names().count("ALEX · Brick") == 1


@pytest.mark.parametrize("method", ["update_workout", "unschedule_workout", "schedule_workout"])
def test_a_changed_whole_stopped_halfway(tri, method):
    ids = ids_of(brick(tri, name="Brick"))
    push(tri)
    edit(tri, ids[1], km=7)
    edit(tri, ids[0], date=SUN)
    d = dry(tri)
    FakeGarmin.fail_at(method, 1, "429")
    execute(tri, d)
    assert len({json.dumps({k: (g or {}).get(k) for k in ("workout_id", "calendar_item_id", "multi_hash")})
                for g in links(tri, ids)}) == 1
    push(tri)
    assert on_calendar() == [(SUN, "ALEX · Brick")] and settled(tri) and len(FakeGarmin.W) == 1


# ----------------------------------------------------------------------------- 6 open water
def lake(env, **kw):
    return {"workout": env.lake, "sport": "swim", **kw}


def test_open_water_stays_in_the_app_whole(tri):
    ids = ids_of(put(tri, [{"fields": lake(tri)}, {"fields": ride(tri)}, {"fields": run(tri)}], name="Lake tri"))
    assert status(tri)["pending_changes"] == 0 and "left_out" not in status(tri)
    d = dry(tri)
    assert d["nothing_to_do"] and d["counts"]["multi_plan_only"] == 1 and "plan_only" not in d["counts"]
    m = whole(tri, ids[0])
    assert m["plan_only"] is True and m["on_garmin"] is False and m["hash"] is None
    pv = ok(tri.post("/api/preview/multi", {"date": SUN, "legs": [{"fields": lake(tri)}, {"fields": ride(tri)}]}))
    assert pv["sent"] is False and pv["not_sent_code"] == "multisport.stays"
    assert exports.garmin_export(tri.state.require_store().workspace(), dt.datetime(2026, 10, 22))["workouts"] == {}


def test_the_rest_is_sent_when_it_is_ticked(tri):
    ids = ids_of(put(tri, [{"fields": lake(tri)}, {"fields": ride(tri)}, {"fields": run(tri)}], name="Lake tri",
                     send_rest=True))
    row = next(r for r in dry(tri)["rows"] if r["op"] == "schedule")
    assert row["entry"] == ids[1] and row["legs"] == ids[1:]
    push(tri)
    (w,) = FakeGarmin.W.values()
    assert [s["sportType"]["sportTypeKey"] for s in w["workoutSegments"]] == ["cycling", "running"]
    assert links(tri, ids)[0] is None and all(g["multi_hash"] for g in links(tri, ids)[1:])
    assert settled(tri) and whole(tri, ids[0])["on_garmin"] is True


def broken_run(env):
    """A workout of runs that can't be built (its zone is gone: an old file, a hand edit), and its id."""
    from alex.store import ChangeOp, Patch
    w = ok(env.get(f"/api/workouts/{env.run}"))
    new = ok(env.post("/api/workouts", {**{k: v for k, v in w.items() if k in M.Workout.__dataclass_fields__}, "id": "",
                                        "name": "Race run", "name_pattern": "Race run"}), 201)["id"]

    def do():
        ws = env.state.store.workspace()
        wo = copy.deepcopy(next(x for x in ws.workouts if x.id == new))
        wo.blocks[0].target = "gone"
        env.state.store.apply_change(ChangeOp("break", [Patch(("workouts", new), None, M.to_dict(wo))]), origin="system")
    return new, do


@pytest.mark.parametrize("pushed", [False, True])
def test_a_run_that_cant_be_built_beside_open_water_stops_nothing(tri, pushed):
    """The whole stays in the app, so its run isn't sent either: the rest goes, and the count says what the dry run does."""
    race, breaks = broken_run(tri)
    legs = [{"fields": swim(tri) if pushed else lake(tri)}, {"fields": run(tri, workout=race)}]
    ids = ids_of(put(tri, legs, name="Lake run"))
    if pushed:
        push(tri)
        edit(tri, ids[0], workout=tri.lake)
    add(tri, SUN, **run(tri))
    breaks()
    st, d = status(tri), dry(tri)
    assert st["pending_changes"] == 1 + pushed and "left_out" not in st and not left(d)
    assert d["counts"]["multi_plan_only"] == 1 and counts(d)[2:4] == (1, int(pushed))
    assert execute(tri, d)["errors"] == [] and settled(tri) and [x[0] for x in on_calendar()] == [SUN]
    assert len(ok(tri.get("/api/export/garmin.json"))["schedule"]) == 1 and tri.get("/api/export/ics").status_code == 200
    ok(tri.put("/api/calendar/multi", {"id": get(tri, ids[0])["multi"]["id"], "date": SAT, "send_rest": True,
                                       "legs": [{"entry": i} for i in ids]}))
    assert status(tri)["pending_changes"] == 1                       # asked to be sent: a run that can't be built stops, as ever
    assert tri.post("/api/garmin/dry-run", {"action": "push"}).status_code == 422


def test_one_other_leg_is_an_ordinary_workout_of_its_sport(tri):
    ids = ids_of(put(tri, [{"fields": lake(tri)}, {"fields": run(tri)}], name="Lake run", send_rest=True))
    push(tri)
    (w,) = FakeGarmin.W.values()
    assert w["sportType"]["sportTypeKey"] == "running" and len(w["workoutSegments"]) == 1
    g, resolved = links(tri, ids)[1], next(e for e in tri.calendar(resolved="true") if e["id"] == ids[1])
    assert w["workoutName"] == g["multi_name"] == "ALEX · Lake run" and f":{g['multi_hash']}]" in w["description"]
    assert g["pushed_hash"] == resolved["hash"] and g["pushed_snapshot"]["name"] == resolved["name"] != "ALEX · Lake run"
    assert links(tri, ids)[0] is None
    assert settled(tri) and whole(tri, ids[0])["on_garmin"] is True and check(tri)["changes"] == []


def lone(env, date=SUN, name="Aquathlon", **fields):
    """Open water and a run, the run sent anyway: the ids of the two."""
    return ids_of(put(env, [{"fields": lake(env)}, {"fields": run(env, **fields)}], date, name=name, send_rest=True))


def named(env, name):
    """A copy of the run workout with a name of its own that says no size."""
    w = ok(env.get(f"/api/workouts/{env.run}"))
    return ok(env.post("/api/workouts", {**{k: v for k, v in w.items() if k in M.Workout.__dataclass_fields__}, "id": "",
                                         "name": name, "name_pattern": name}), 201)["id"]


def exported(env):
    out = ok(env.get("/api/export/garmin.json"))
    return sorted(out["workouts"]), sorted((r["date"], r["workout"]) for r in out["schedule"])


def says_left_out(env, d, first, name, stays=False):
    """The one whole left out is ``first``'s, for its name (``stays``: Garmin has it from before); the count and the
    validation say the same."""
    (row,), (again,) = left(d), status(env)["left_out"]
    assert row["entry"] == again["entry"] == first and row["name"] == again["name"] == name
    assert row["code"] == again["code"] == ("garmin_sync.left_out.stays" if stays else "multisport.same_name")
    assert not stays or row["params"]["why"]["code"] == "multisport.same_name"
    issues = json.dumps(ok(env.get("/api/validate")))
    assert "validate.left_out_same_name" in issues and "two_workouts_one_name" not in issues


def test_two_runs_sent_alone_have_their_wholes_names(tri):
    lone(tri, SAT, "Lake one"), lone(tri, SUN, "Lake two", km=8)
    d, res = push(tri)
    assert not left(d) and res["errors"] == [] and settled(tri)
    assert on_calendar() == [(SAT, "ALEX · Lake one"), (SUN, "ALEX · Lake two")]
    assert exported(tri) == (["ALEX · Lake one", "ALEX · Lake two"],
                             [(SAT, "ALEX · Lake one"), (SUN, "ALEX · Lake two")])


@pytest.mark.parametrize("name", ["Aquathlon", None])
def test_two_runs_sent_alone_of_one_name_never_stop_a_push(tri, name):
    """Two aquathlons, their runs not the same: the one on Garmin keeps the name, the other is left out, the rest goes."""
    new = named(tri, "Race run")
    b = lone(tri, SUN, name, workout=new, halfway=False)
    push(tri)
    a = lone(tri, SAT, name, workout=new, km=9, halfway=False)        # earlier, but new
    add(tri, MON, **ride(tri))
    sent = f"ALEX · {name or 'Race run'}"
    d = dry(tri)
    says_left_out(tri, d, a[0], sent)
    assert status(tri)["pending_changes"] == 1 and counts(d) == (1, 0, 1, 0, 0)
    assert execute(tri, d)["errors"] == [] and links(tri, a) == [None, None] and links(tri, b)[1]
    assert [x for x in on_calendar() if x[0] != MON] == [(SUN, sent)] and status(tri)["pending_changes"] == 0
    assert exported(tri)[0] == sorted({sent} | {n for _d, n in on_calendar()})
    put(tri, [{"entry": i} for i in a], SAT, id=get(tri, a[0])["multi"]["id"], name="Other", send_rest=True)
    push(tri)                                                               # what the reason says to do
    assert (SAT, "ALEX · Other") in on_calendar() and settled(tri)


@pytest.mark.parametrize("first", ["whole", "plain"])
def test_a_run_sent_alone_never_takes_the_name_of_a_plain_one(tri, first):
    """The plain run has the name, even when the whole was on Garmin under it first; nothing stops."""
    def plain():
        return add(tri, SUN, **run(tri, workout=named(tri, "Aquathlon"), km=7, halfway=False))
    e = plain() if first == "plain" else None
    ids = lone(tri, SAT)
    if first == "whole":
        push(tri)
        e = plain()
    d = dry(tri)
    says_left_out(tri, d, ids[0], "ALEX · Aquathlon", stays=first == "whole")
    assert status(tri)["pending_changes"] == 1 and execute(tri, d)["errors"] == []
    assert get(tri, e["id"])["garmin"] and status(tri)["pending_changes"] == 0 and dry(tri)["nothing_to_do"]
    assert on_calendar() == [(d_, "ALEX · Aquathlon") for d_ in ([SAT] if first == "whole" else []) + [SUN]]
    assert exported(tri) == (["ALEX · Aquathlon"], [(SUN, "ALEX · Aquathlon")])


def test_separating_after_a_run_was_sent_alone(tri):
    """The run is a session like any other again: its own name, and the push replaces what was sent."""
    ids = lone(tri, SAT)
    push(tri)
    (old,) = FakeGarmin.W
    ok(tri.delete(f"/api/calendar/multi/{get(tri, ids[0])['multi']['id']}"))
    own = next(e for e in tri.calendar(resolved="true") if e["id"] == ids[1])["name"]
    assert status(tri)["pending_changes"] == 1 and own != "ALEX · Aquathlon"
    d, res = push(tri)
    assert res["errors"] == [] and on_calendar() == [(SAT, own)] and names() == [own] and old not in FakeGarmin.W
    assert "multi_hash" not in get(tri, ids[1])["garmin"] and settled(tri)
    other = add(tri, SUN, **run(tri))                                       # the same run: one workout, twice
    push(tri)
    assert len(FakeGarmin.W) == 1 and get(tri, other["id"])["garmin"]["workout_id"] in FakeGarmin.W


def test_a_whole_that_becomes_one_run_and_back(tri):
    """Pool swim and run, then open water: the multisport workout of that name isn't rewritten as a run, nor back."""
    ids = ids_of(put(tri, [{"fields": swim(tri)}, {"fields": run(tri)}], name="Aquathlon", send_rest=True))
    push(tri)
    kinds = [w["sportType"]["sportTypeKey"] for w in FakeGarmin.W.values()]
    edit(tri, ids[0], workout=tri.lake)
    assert status(tri)["pending_changes"] == 1
    push(tri)
    assert kinds == ["multi_sport"] and [w["sportType"]["sportTypeKey"] for w in FakeGarmin.W.values()] == ["running"]
    assert links(tri, ids)[0] is None and on_calendar() == [(SAT, "ALEX · Aquathlon")] and settled(tri)
    edit(tri, ids[0], workout=tri.pool)
    push(tri)
    assert [w["sportType"]["sportTypeKey"] for w in FakeGarmin.W.values()] == ["multi_sport"] and settled(tri)


def test_a_past_run_sent_alone_keeps_its_own_name_here_and_the_wholes_there(tri, clock):
    ids = lone(tri, SAT)
    push(tri)
    before = copy.deepcopy((FakeGarmin.W, FakeGarmin.C))
    own = next(e for e in tri.calendar(resolved="true") if e["id"] == ids[1])["name"]
    clock.set(2026, 11, 9)
    row = next(e for e in tri.calendar(resolved="true") if e["id"] == ids[1])
    assert row["frozen"] and row["name"] == own and whole(tri, ids[0])["on_garmin"] is True
    push(tri)
    assert (FakeGarmin.W, FakeGarmin.C) == before and dry(tri, "prune")["counts"]["delete"] == 0
    assert exported(tri) == (["ALEX · Aquathlon"], [(SAT, "ALEX · Aquathlon")])


def test_a_run_sent_alone_moved_on_garmin(tri):
    ids = lone(tri, SAT)
    push(tri)
    (item,) = FakeGarmin.C
    FakeGarmin.move_item(item, SUN)
    pull = check(tri)
    (row,) = pull["changes"]
    assert row["kind"] == "moved" and row["notes"].get("changed_here") is None
    apply_pull(tri, pull)
    assert [get(tri, i)["date"] for i in ids] == [SUN, SUN] and settled(tri)


def test_a_sent_whole_that_gets_open_water_goes_off_garmin(tri):
    made = triathlon(tri, name="Tri day")
    ids = ids_of(made)
    push(tri)
    edit(tri, ids[0], workout=tri.lake, duration=None)
    assert status(tri)["pending_changes"] == 1
    push(tri)
    assert not FakeGarmin.C and links(tri, ids) == [None] * 3 and settled(tri)


# ----------------------------------------------------------------------------- 7 left out
def left(d):
    return [r for r in d["rows"] if r["op"] == "left_out"]


def test_two_pools_leave_the_whole_out_and_nothing_else(tri):
    w = next(w for w in tri.ws()["workouts"] if w["id"] == tri.pool)
    other = ok(tri.post("/api/workouts", {**w, "id": "", "name": "Fifty", "name_pattern": "Fifty", "pool": {"length": 50, "unit": "m"}}), 201)
    made = put(tri, [{"fields": swim(tri)}, {"fields": run(tri)}, {"fields": swim(tri, workout=other["id"])}], name="Two")
    ids = ids_of(made)
    add(tri, SUN, **run(tri))
    d = dry(tri)
    (row,) = left(d)
    assert row["code"] == "sport_swim.two_pools" and row["entry"] == ids[0] and row["legs"] == ids and row["name"] == "ALEX · Two"
    st = status(tri)
    assert st["pending_changes"] == 1 and [(r["entry"], r["legs"], r["code"]) for r in st["left_out"]] == [
        (ids[0], ids, "sport_swim.two_pools")]
    res = execute(tri, d)
    assert res["errors"] == [] and on_calendar()[0][0] == SUN and len(FakeGarmin.C) == 1


def test_a_left_out_whole_keeps_what_garmin_has(tri):
    made = triathlon(tri, name="Tri day")
    ids = ids_of(made)
    push(tri)
    before = copy.deepcopy((FakeGarmin.W, FakeGarmin.C)), links(tri, ids)
    w = next(w for w in tri.ws()["workouts"] if w["id"] == tri.pool)
    other = ok(tri.post("/api/workouts", {**w, "id": "", "name": "Fifty", "name_pattern": "Fifty", "pool": {"length": 50, "unit": "m"}}), 201)
    ok(tri.put("/api/calendar/multi", {"id": made["id"], "date": SAT, "name": "Renamed", "legs": [
        *({"entry": i} for i in ids), {"fields": swim(tri, workout=other["id"])}]}))
    d = dry(tri)
    (row,) = left(d)
    assert row["code"] == "garmin_sync.left_out.stays" and row["params"]["why"]["code"] == "sport_swim.two_pools"
    (again,) = status(tri)["left_out"]
    assert again["code"] == row["code"] and d["nothing_to_do"]
    add(tri, SUN, **run(tri))
    push(tri)
    for was, now in zip(before[0], (FakeGarmin.W, FakeGarmin.C)):
        assert all(now[k] == v for k, v in was.items())
    assert links(tri, ids) == before[1]
    assert dry(tri, "prune")["counts"]["delete"] == 0


def test_two_wholes_of_one_name_the_one_on_garmin_keeps_it(tri):
    b = ids_of(brick(tri, SUN, name="Brick"))
    push(tri)
    a = ids_of(put(tri, [{"fields": ride(tri)}, {"fields": run(tri, km=8)}], SAT, name="Brick"))        # earlier, but new
    d = dry(tri)
    (row,) = left(d)
    assert row["entry"] == a[0] and row["legs"] == a and row["code"] == "multisport.same_name"
    assert [r["entry"] for r in status(tri)["left_out"]] == [a[0]] and status(tri)["pending_changes"] == 0
    execute(tri, d)
    assert on_calendar() == [(SUN, "ALEX · Brick")] and links(tri, a) == [None, None] and all(links(tri, b))
    issues = json.dumps(ok(tri.get("/api/validate")))
    assert "left_out_same_name" in issues


def test_legs_take_no_name_of_their_own(tri):
    """A leg and a plain run of the same name and another content don't clash: the leg isn't sent under its name."""
    brick(tri)
    add(tri, SUN, **run(tri))
    w = next(w for w in tri.ws()["workouts"] if w["id"] == tri.run)
    d = dry(tri)
    assert w and not left(d) and counts(d)[0] == 2 and "same_name" not in json.dumps(ok(tri.get("/api/validate")))


def test_two_plain_runs_of_one_name_stay_an_error_beside_a_run_sent_alone(tri):
    w = ok(tri.get(f"/api/workouts/{tri.run}"))
    new = ok(tri.post("/api/workouts", {**{k: v for k, v in w.items() if k in M.Workout.__dataclass_fields__}, "id": "",
                                        "name": "Easy", "name_pattern": "Easy"}), 201)["id"]
    put(tri, [{"fields": lake(tri)}, {"fields": run(tri, workout=new)}], name="Lake run", send_rest=True)
    assert "two_workouts_one_name" not in json.dumps(ok(tri.get("/api/validate")))
    add(tri, SUN, **run(tri, workout=new, km=9))
    assert "two_workouts_one_name" not in json.dumps(ok(tri.get("/api/validate")))
    add(tri, MON, **run(tri, workout=new, km=8))
    assert "two_workouts_one_name" in json.dumps(ok(tri.get("/api/validate")))
    assert tri.post("/api/garmin/dry-run", {"action": "push"}).status_code == 422


# ----------------------------------------------------------------------------- 8 what is deleted; frozen days; the export
def test_prune_and_remove_take_the_whole_or_nothing(tri):
    ids = ids_of(brick(tri, name="Brick"))
    push(tri)
    FakeGarmin.W[900] = {"workoutName": "Garmin coach", "sportType": {"sportTypeKey": "multi_sport"}, "workoutSegments": []}
    FakeGarmin.C[901] = {"id": 901, "date": SAT, "workoutId": 900, "title": "Garmin coach", "itemType": "workout"}
    assert dry(tri, "prune")["counts"]["delete"] == 0
    d = dry(tri, "remove", future_only=True)
    assert d["counts"]["delete"] == 1
    execute(tri, d, "remove")
    assert list(FakeGarmin.W) == [900] and list(FakeGarmin.C) == [901] and links(tri, ids) == [None, None]


def test_a_frozen_whole_keeps_its_workout_and_is_exported_once(tri, clock):
    ids = ids_of(brick(tri, name="Brick"))
    push(tri)
    add(tri, "2026-11-20", **run(tri))
    push(tri)
    old = links(tri, ids)
    clock.set(2026, 11, 9)
    assert all(get(tri, i)["frozen"] for i in ids)
    assert links(tri, ids) == old
    m = whole(tri, ids[0])
    assert m["on_garmin"] is True and m["hash"] == old[0]["multi_hash"]
    assert dry(tri, "prune")["counts"]["delete"] == 0 and dry(tri)["nothing_to_do"]
    file = exports.garmin_export(tri.state.require_store().workspace(), dt.datetime(2026, 11, 9))
    assert [r["date"] for r in file["schedule"]] == [SAT, "2026-11-20"] and len(file["workouts"]) == 2
    assert [n for n, w in file["workouts"].items() if MG.is_multisport(w)] == ["ALEX · Brick"]


def test_one_leg_of_a_past_whole_corrected_after_unfreeze(tri, clock):
    """The other leg freezes as the watch had it, and Garmin keeps the one workout of both."""
    ids = ids_of(brick(tri, name="Brick"))
    push(tri)
    old = links(tri, ids)
    clock.set(2026, 11, 9)
    was = [get(tri, i)["frozen_snapshot"] for i in ids]
    ok(tri.post(f"/api/calendar/{ids[0]}/unfreeze"))
    edit(tri, ids[1], km=3)
    clock.set(2026, 11, 10)
    first, second = [get(tri, i) for i in ids]
    assert "corrected" not in first and {**first["frozen_snapshot"], "frozen_at": ""} == {**was[0], "frozen_at": ""}
    assert second["corrected"] is True and second["frozen_snapshot"]["km"] == 3 != was[1]["km"]
    assert links(tri, ids) == old and whole(tri, ids[0])["on_garmin"] is True
    assert dry(tri, "prune")["counts"]["delete"] == 0 and dry(tri)["nothing_to_do"]


def test_a_past_whole_and_a_new_one_of_its_name(tri, clock):
    """The frozen session's workout is history: the new one doesn't rewrite it."""
    ids = ids_of(brick(tri, name="Brick"))
    push(tri)
    (wid,) = FakeGarmin.W
    kept = copy.deepcopy(FakeGarmin.W[wid])
    clock.set(2026, 11, 9)
    put(tri, [{"fields": ride(tri)}, {"fields": run(tri, km=9)}], "2026-11-14", name="Brick")
    _d, res = push(tri)
    assert res["errors"] == [] and FakeGarmin.W[wid] == kept
    assert links(tri, ids)[0]["workout_id"] == wid and settled(tri)


def test_the_cleanup_takes_the_whole_once_it_is_over(tri, clock):
    ok(tri.put("/api/settings", {**ok(tri.get("/api/settings")), "garmin_cleanup": True}))
    ids = ids_of(brick(tri, name="Brick"))
    add(tri, "2026-12-15", **run(tri))
    push(tri)
    wid = links(tri, ids)[0]["workout_id"]
    clock.set(2026, 12, 1)
    d = dry(tri)
    assert {r["workout_id"]: r["reason"] for r in d["rows"] if r["op"] == "delete"} == {wid: "cleanup"}
    assert execute(tri, d)["errors"] == [] and wid not in FakeGarmin.W


def test_the_export_has_the_joined_workout_once(tri):
    triathlon(tri, name="Tri day")
    file = ok(tri.get("/api/export/garmin.json"))
    assert len(file["workouts"]) == 1 and [r["date"] for r in file["schedule"]] == [SAT]


# ----------------------------------------------------------------------------- 9 the pull
@pytest.fixture
def sent(tri):
    tri.ids = ids_of(triathlon(tri, name="Tri day"))
    push(tri)
    (tri.item,) = FakeGarmin.C
    return tri


def test_a_date_changed_on_garmin_is_one_row_and_moves_every_leg(sent):
    FakeGarmin.move_item(sent.item, SUN)
    pull = check(sent)
    (row,) = pull["changes"]
    assert (row["kind"], row["proposed"], row["legs"], row["garmin_date"]) == ("moved", "move", sent.ids, SUN)
    assert row["name"] == "Tri day" and row["notes"].get("changed_here") is None
    res = apply_pull(sent, pull)
    moved_all(sent, sent.ids, SUN)
    assert res["moved"] == 1 and settled(sent)
    ok(sent.post("/api/undo"))                                      # one step; the links stay as Garmin has them
    moved_all(sent, sent.ids, SAT)


def test_keeping_a_moved_whole_and_a_new_item_id(sent):
    new = FakeGarmin.move_item(sent.item, SUN, new_id=True)
    pull = check(sent)
    apply_pull(sent, pull, "keep")
    moved_all(sent, sent.ids, SAT)
    assert {g["calendar_item_id"] for g in links(sent, sent.ids)} == {new}
    push(sent)
    assert on_calendar() == [(SAT, "ALEX · Tri day")] and settled(sent)


def test_removed_on_garmin_is_one_row(sent):
    FakeGarmin.remove_item(sent.item)
    pull = check(sent)
    (row,) = pull["changes"]
    assert (row["kind"], row["legs"]) == ("removed", sent.ids)
    apply_pull(sent, pull, "remove")
    assert not {e["id"] for e in sent.calendar()} & set(sent.ids)


@pytest.mark.parametrize("others", [1, 2])
def test_a_leg_that_was_never_sent_stays_when_the_whole_is_removed_on_garmin(tri, others):
    ids = ids_of(put(tri, [{"fields": lake(tri)}, {"fields": ride(tri)}, {"fields": run(tri)}][:others + 1], name="Lake tri",
                     send_rest=True))
    push(tri)
    (item,) = FakeGarmin.C
    FakeGarmin.remove_item(item)
    pull = check(tri)
    (row,) = pull["changes"]
    assert row["kind"] == "removed" and row["legs"] == ids[1:]
    apply_pull(tri, pull, "remove")
    assert [e["id"] for e in tri.calendar()] == ids[:1] and "multi" not in get(tri, ids[0])
    assert status(tri)["pending_changes"] == 0


def test_a_removed_whole_that_is_kept_goes_back_with_the_next_push(sent):
    FakeGarmin.remove_item(sent.item)
    pull = check(sent)
    apply_pull(sent, pull, "keep")
    assert len({json.dumps(g, sort_keys=True) for g in links(sent, sent.ids)}) == 1 and status(sent)["pending_changes"] == 1
    push(sent)
    assert on_calendar() == [(SAT, "ALEX · Tri day")] and settled(sent)


def test_nothing_changed_says_nothing_and_writes_nothing(sent):
    before = sent.calendar()
    assert check(sent)["changes"] == [] and sent.calendar() == before


def test_changed_here_is_said_when_a_leg_changed(sent):
    edit(sent, sent.ids[2], km=9)
    FakeGarmin.move_item(sent.item, SUN)
    (row,) = check(sent)["changes"]
    assert row["notes"]["changed_here"] is True


@pytest.fixture
def two(tri):
    """Two sessions on Garmin one by one, then joined here."""
    a, b = add(tri, **ride(tri)), add(tri, **run(tri))
    push(tri)
    tri.ids = ids_of(put(tri, [{"entry": a["id"]}, {"entry": b["id"]}]))
    tri.items = [g["calendar_item_id"] for g in links(tri, tri.ids)]
    return tri


@pytest.mark.parametrize("action", ["move", "keep"])
def test_two_legs_moved_to_two_dates_are_one_row_and_handled_whole(two, action):
    FakeGarmin.move_item(two.items[0], SUN)
    FakeGarmin.move_item(two.items[1], MON)
    pull = check(two)
    (row,) = pull["changes"]
    assert row["legs"] == two.ids and row["notes"]["legs_apart"] is True and row["proposed"] == "keep"
    apply_pull(two, pull, action)
    moved_all(two, two.ids, SUN if action == "move" else SAT)
    push(two)
    assert [d for d, _n in on_calendar()] == [SUN if action == "move" else SAT] and settled(two)


def test_one_leg_moved_and_one_removed(two):
    FakeGarmin.move_item(two.items[0], SUN)
    FakeGarmin.remove_item(two.items[1])
    pull = check(two)
    (row,) = pull["changes"]
    assert row["kind"] == "moved" and row["notes"]["legs_apart"] and row["proposed"] == "keep" and row["legs"] == two.ids
    apply_pull(two, pull, "move")
    moved_all(two, two.ids, SUN)


def test_one_leg_removed_takes_that_one_only(two):
    FakeGarmin.remove_item(two.items[1])
    pull = check(two)
    (row,) = pull["changes"]
    assert row["kind"] == "removed" and row["legs"] == [two.ids[1]]
    apply_pull(two, pull, "remove")
    left_ = {e["id"] for e in two.calendar()}
    assert two.ids[0] in left_ and two.ids[1] not in left_


def test_a_pull_the_rules_refuse_writes_nothing_and_stays_open(sent, monkeypatch):
    from alex import batch
    from alex.ops import OpsError, issue
    FakeGarmin.move_item(sent.item, SUN)
    pull = check(sent)
    before = sent.file_bytes()

    def refuse(*_a, **_k):
        raise OpsError(422, "no", [issue("error", "calendar", None, None, "no")])
    with monkeypatch.context() as m:
        m.setattr(batch, "prepare", refuse)
        apply_pull(sent, pull, code=422)
    assert sent.file_bytes() == before
    apply_pull(sent, pull)
    moved_all(sent, sent.ids, SUN)


def test_a_past_whole_moved_ahead_is_caught_up(sent, clock):
    old = {i: get(sent, i) for i in sent.ids}
    clock.set(2026, 11, 8)
    FakeGarmin.move_item(sent.item, "2026-11-10")
    pull = check(sent)
    (row,) = pull["changes"]
    assert row["notes"]["catch_up"] is True and row["legs"] == sent.ids and row["proposed"] == "move"
    apply_pull(sent, pull)
    moved_all(sent, sent.ids, "2026-11-10")
    now = [get(sent, i) for i in sent.ids]
    assert not any(e.get("frozen") for e in now) and [e["workout"] for e in now] == [e["workout"] for e in old.values()]
    push(sent)
    assert on_calendar() == [("2026-11-10", "ALEX · Tri day")]


# ----------------------------------------------------------------------------- 10 reading back
@pytest.mark.parametrize("name", FILES)
def test_a_multisport_workout_reads_as_its_segments_do(name):
    file = garmin_file(name)
    steps = GT.norm_steps(file)
    assert len(steps) == sum(len(s["workoutSteps"]) for s in file["workoutSegments"])
    assert [s["sport"] for s in steps] == [seg["sportType"]["sportTypeKey"] for seg in file["workoutSegments"]
                                           for _s in seg["workoutSteps"]]
    for part, seg in zip(MG.split(file), file["workoutSegments"]):
        alone = GT.norm_steps({**{k: file[k] for k in POOL}, **part})
        mine = [{k: v for k, v in s.items() if k != "sport"} for s in steps if s["sport"] == seg["sportType"]["sportTypeKey"]]
        assert all(a in mine for a in alone)


def test_what_was_sent_and_what_garmin_answers_read_the_same(sent):
    (w,) = FakeGarmin.W.values()
    steps = GT.norm_steps(w)
    links_ = links(sent, sent.ids)
    own = [s for g in links_ for s in g["pushed_snapshot"]["steps"]]

    def said(x):
        """Without the empty keys, which the API's answer has."""
        if isinstance(x, list):
            return [said(v) for v in x]
        return {k: said(v) for k, v in x.items() if v is not None and k != "sport"} if isinstance(x, dict) else x
    assert said(steps) == said(own)


def test_the_account_tab_lists_backs_up_and_restores_it(sent):
    FakeGarmin.DETAIL_IDS = True
    (wid,) = FakeGarmin.W
    before = GT.norm_steps(FakeGarmin.W[wid])
    lib = ok(sent.post("/api/garmin/library/refresh", {}))
    d = ok(sent.post("/api/garmin/delete/dry-run", {"ids": [wid], "include_garmin_managed": []}))
    file = ok(sent.post("/api/garmin/delete", {"dry_run_id": d["dry_run_id"]}))["backup_file"]
    assert lib and not FakeGarmin.W
    r = ok(sent.post("/api/garmin/restore/dry-run", {"file": file, "ids": [wid]}))
    ok(sent.post("/api/garmin/restore", {"dry_run_id": r["dry_run_id"]}))
    (new,) = FakeGarmin.W.values()
    assert GT.norm_steps(new) == before and MG.is_multisport(new)


def test_the_link_keys_are_left_out_when_unset():
    g = M.GarminLink(workout_id=1, calendar_item_id=2, pushed_hash="a")
    assert "multi_hash" not in M.to_dict(g) and "multi_name" not in M.to_dict(g)
    assert (g.sent_version, g.sent_name) == ("a", "")
