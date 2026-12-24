"""WP17 M6: what the review of the swim module found (docs/sports/swim.md).

1 typed lines: a list of coach-style lines in both languages (fixtures/swim_lines.txt), words with two meanings, zone names
that look like something else, every kind of zone name read back; 2 a pool in a share file; 3 a push: two swims of one
name, a CSS from a day in the middle of a pushed week, a 33.33 m pool, rounds written out; 4 the duration an open-water
swim leaves behind; 5 notes, rests and send-offs, live and rebuilt; 6 what the AI and the API say; 7 what the
second look found (n1 to n6).
Everything is made up; Garmin is the fake one.
"""
import copy
import dataclasses
import json
import random

import pytest

from test_wp17_core import message_codes
from test_wp17_strength_garmin import FakeGarmin, dry, garmin, ok, push, run_session, status  # noqa: F401  (garmin: the fake, for every test)
from test_wp17_swim import (CHECK, ROOT, SWIM, ai, assert_round_trip, built, codes, entry, exported, flat, imported,  # noqa: F401
                            number, open_water, read, senv, session, shape, starter, steps_of, swim_ws, unit, workout, X_ws)

from alex import model as M
from alex.sports import swim as swim_module
from alex.sports.swim_lines import DRILLS, EQUIPMENT, STROKES, LineValues, Reader, line_text
from alex.validate import validate


# ----------------------------------------------------------------------------- 1 typed lines
def short(b):
    """A block as the list writes it."""
    if b.kind == "repeat":
        return f"{b.reps}({' + '.join(map(short, b.blocks))})" + (" skip" if b.skip_last else "")
    if b.kind == "step":
        return f"Rest {b.time or 'lap'}"
    head = (f"{b.reps}x" if b.reps else "") + (f"{b.length:g}" if b.length else "lap") + (f" {b.unit}" if b.unit else "")
    parts = (("type", b.type), ("stroke", b.stroke), ("drill", b.drill), ("eq", b.equipment),
             ("zone", (b.target or "").replace("swim_", "")), ("rest", b.rest), ("after", b.after), ("note", b.note))
    return " ".join([head] + [f"{k}={v}" for k, v in parts if v])


def said(text, ws=None, lang="en"):
    """What the reader makes of one line, as the list writes it."""
    row, = SWIM.read_lines(text, ws or swim_ws(), lang=lang)
    assert row["text"] == text and bool(row["blocks"]) == row["read"], row
    return " ! ".join(["; ".join(map(short, row["blocks"]))] + [m.code.replace("sport_swim.", "") for m in row["messages"]]).strip()


COACH = [tuple(x.strip() for x in s.split(" | ")) for s in (ROOT / "tests" / "fixtures" / "swim_lines.txt").read_text(encoding="utf-8").splitlines()
         if not s.startswith("#")]


def test_the_list_of_lines_is_long_enough():
    assert len(COACH) > 400 and len({t for t, _ in COACH}) == len(COACH)


@pytest.mark.parametrize("lang", ["en", "fr"])
def test_coach_lines(lang):
    wrong = [(text, want, got) for text, want in COACH for got in [said(text, lang=lang)] if got != want]
    assert not wrong


def test_what_is_read_reads_the_same_as_the_app_writes_it():
    ws = swim_ws()
    for text, want in COACH:
        if want.startswith("!") or ";" in want or "(" in want.split(" note=")[0] or want.startswith("Rest"):
            continue
        ws.workouts.clear()
        workout(ws, text.split(" ! ")[0])
        day, _ = built(ws)
        typed = SWIM.preview_extras(day)["rows"][0]["typed"]
        a, b = (short(read(ws, t)[0]).replace("after=", "rest=") if "x" not in want.split()[0] else short(read(ws, t)[0]) for t in (text, typed))
        assert b.replace(f" type={ws.workouts[0].blocks[0].type}", "") == a.replace(f" type={ws.workouts[0].blocks[0].type}", ""), (text, typed)


@pytest.mark.parametrize("text, want", [
    ("4x33⅓ easy", "4x33.33 zone=easy"), ("66⅔", "66.67"), ("100 easy / 1½ min", "100 zone=easy rest=1:30"), ("¾ min easy", "45 s zone=easy"),
    ("2x½", "! no_length"), ("200²", "! not_read"), ("1⅛ min", "! not_read"), ("①00", "! no_length")])
def test_1_a_fraction_is_its_value_and_no_other_sign_is_a_digit(text, want):
    assert said(text) == want


def zones(*names):
    ws = swim_ws()
    ws.types = []
    ws.zones = [M.Zone(key=f"z{i}", name=n, sport="swim", css=M.CssSpec(offset_s=i)) for i, n in enumerate(names)]
    return ws


@pytest.mark.parametrize("names, text, want", [
    (("R1", "R3"), "100 r1", "100 zone=z0"), (("R1", "R3"), "100 R3 r15", "100 zone=z1 rest=0:15"), (("Rest 1",), "100 rest 1", "100 zone=z0"),
    (("Rest 1",), "100 rest 1:00", "100 rest=1:00"), (("R15",), "10x100 r15", "10x100 zone=z0"), (("R1",), "10x100 r15", "10x100 rest=0:15"),
    (("R1",), "R1", "! no_length"), (("Recovery",), "4x50 recovery 0:20", "4x50 rest=0:20"), (("Recovery",), "200 recovery", "200 zone=z0"),
    (("Z2 (aerobic)", "Z2"), "200 Z2 (aerobic)", "200 zone=z0"), (("Z2",), "200 Z2 (aerobic)", "200 zone=z0 note=aerobic"),
    (("Easy+10",), "200 easy+10", "200 zone=z0"), (("Easy+10", "Easy"), "200 easy + 100", "200 zone=z1; 100"),
    (("Z2 (aerobic)",), "3x(4x50 Z2 (aerobic) + 100)", "3(4x50 zone=z0 + 100)"),
    (("Kick",), "200 kick", "200 zone=z0 ! word_is_zone"), (("Kick",), "200 kick kick", "200 drill=kick zone=z0"),
    (("Kick", "Hard"), "200 kick hard", "200 drill=kick zone=z1"), (("Hard", "Kick"), "200 hard kick", "200 drill=kick zone=z0")])
def test_4_the_athletes_zone_names_come_first(names, text, want):
    assert said(text, zones(*names)) == want


NAMES = ("R1", "Rest 1", "Z2 (aerobic)", "Easy+10", "Recovery", "Récupération", "CSS", "CSS+5", "CSS -3", "Z2, aerobic", "Z2 [low]", "Kick", "Main",
         "On", "T-20", "As fast", "1500 pace", "Zone 2", "Zone 20", "Rest", "20 s", "Very hard", "Build", "5", "Seuil · dur", "Free", "À fond", "R15")


def test_every_zone_name_is_read_back_from_the_apps_own_text():
    rng = random.Random(7)
    for i in range(3000):
        ws, unit = zones(*rng.sample(NAMES, 3)), rng.choice(["m", "yd"])
        z, reps, length = rng.choice(ws.zones), rng.choice([1, 3, 10]), rng.choice([25, 100, 1000, 33.33])
        v = LineValues(reps=reps, length=length, unit=unit, stroke=rng.choice(STROKES), drill=rng.choice([None, *DRILLS]),
                       equipment=rng.choice([None, *EQUIPMENT]), zone=z.key, zone_name=z.name, rest=rng.choice([None, "0:20", "lap", "none", "@1:50"]),
                       after=rng.choice([None, "1:00", "@2:00"]) if reps > 1 else None, note=rng.choice([None, "easy", "rest 20 s", "a (b) + 100"]))
        text = line_text(v, with_unit=i % 2 == 0)
        row, = Reader(ws.zones, unit).read(text)
        assert row["read"], (text, [str(m) for m in row["messages"]])
        b, = row["blocks"]
        assert (b.reps or 1, b.length, b.stroke or "free", b.drill, b.equipment, b.target, b.rest, b.after, b.note) == (
            v.reps, v.length, v.stroke, v.drill, v.equipment, v.zone, v.rest, v.after, v.note), text


def test_5_swim_never_takes_the_place_of_a_type():
    rows = SWIM.read_lines("WU:\n200 swim easy\nswim 400\nMain set\n4x100 nage\nCD: 200 swim", swim_ws())
    assert [b.type for r in rows for b in r["blocks"]] == ["Warm-up", "Warm-up", "Main", "Cool-down"]


def test_7_a_css_offset_or_another_line():
    assert said("3x(4x50 CSS + 100 easy)") == "3(4x50 zone=css + 100 zone=easy)"
    ws = swim_ws()
    ws.zones.append(M.Zone(key="swim_slow", name="Slow", sport="swim", css=M.CssSpec(offset_s=50)))
    assert said("4x100 CSS + 50", ws) == "4x100 zone=slow" and said("4x100 CSS + 50") == "! plus_line"
    row, = SWIM.read_lines("4x100 CSS + 50", swim_ws())
    assert row["zone"] is None                                       # no zone to make: it may be a line


def test_10_what_a_read_line_warns_of_reaches_the_screens(senv):
    r = ok(senv.post("/api/sports/swim/read-lines", {"text": "4x50s on 1:00\n4x50 sec\n4x30s\n4x50 (1:00)"}))["lines"]
    assert [x["read"] for x in r] == [True] * 4 and [len(x["messages"]) for x in r] == [1, 0, 0, 1]
    assert r[0]["messages_codes"][0] == {"code": "sport_swim.time_or_length", "params": {"words": "50s", "length": "50"}}
    assert r[0]["blocks"][0]["unit"] == "s"


def test_a_pasted_invisible_sign_is_no_word():
    row, = SWIM.read_lines("\ufeff10x100\u200b CSS\u00a0/ 20\u202fs", swim_ws())
    assert row["read"] and short(row["blocks"][0]) == "10x100 zone=css rest=0:20"


# ----------------------------------------------------------------------------- 2 a pool in a share file
def test_2_a_reader_without_a_pool_keeps_the_files():
    file = exported_check("m")
    mine = X_ws()
    mine.profile.swim = None
    for profile in (None, M.ProfileSwim(css="1:47")):
        mine.profile.swim = profile
        result, patches = imported(mine, file)
        assert next(p.after for p in patches if p.path == ("workouts", "wo_swim"))["pool"] == {"length": 25, "unit": "m"}
        assert result["preview"]["workouts"][0]["note"] == "25 m pool"
    mine.profile.swim = M.ProfileSwim(pool=M.Pool(25, "m"))
    assert "pool" not in next(p.after for p in imported(mine, file)[1] if p.path == ("workouts", "wo_swim"))


def exported_check(unit):
    ws = swim_ws(unit)
    workout(ws, CHECK)
    return exported(ws, "wo_swim")


def test_a_preview_says_no_pool_when_nobody_said_one():
    mine = X_ws()
    mine.profile.swim = None
    row = imported(mine, starter())[0]["preview"]["workouts"][0]
    assert "note" not in row
    mine.profile.swim = M.ProfileSwim(pool=M.Pool(25, "yd"))
    assert imported(mine, starter())[0]["preview"]["workouts"][0]["note"] == "25 yd pool"


def test_a_metre_and_a_yard_copy_have_two_names():
    file, yards = exported_check("m"), exported_check("yd")
    file["workouts"].append({**yards["workouts"][0], "id": "wo_yards", "name": "Yards"})
    for reader in (X_ws(), swim_ws()):                                # without the zones the swims can't be built: no claim either
        assert not [i for i in imported(reader, file)[0]["issues"] if "name_pattern" in str(i["where"])]


# ----------------------------------------------------------------------------- 3 a push
def add_workout(env, name, text, **kw):
    r = env.post("/api/workouts", {"id": "", "name": name, "sport": "swim", "type": "swim_css", "name_pattern": "{main}{extras} · {dist}",
                                   "blocks": [M.to_dict(b) for b in read(swim_ws(), text)], "description": "", "fill_min_km": None,
                                   "halfway": False, **kw})
    assert r.status_code == 201, r.text
    return r.json()


def test_8a_two_swims_of_one_name_leave_out_the_second_alone(senv):
    a = add_workout(senv, "On rest", "WU 400\nMain: 10x100 CSS / 15 s")
    b = add_workout(senv, "On a send-off", "WU 400\nMain: 10x100 CSS on 2:00")
    c = add_workout(senv, "Long course", "WU 400\nMain: 10x100 CSS / 15 s", pool={"length": 50, "unit": "m"})
    main = a["blocks"][1]["id"]
    for wo, date, kw in ((a, "2026-11-04", {}), (b, "2026-11-05", {}), (c, "2026-11-06", {}), (a, "2026-11-07", {"overrides": {main: {"rest": "0:10"}}}),
                         (a, "2026-11-08", {"overrides": {main: {"rest": "0:20"}}})):
        session(senv, wo=wo["id"], date=date, **kw)
    session(senv, wo="wo_swim_technique", date="2026-11-09")
    d, _ = push(senv)
    left = [r for r in d["rows"] if r["op"] == "left_out"]
    assert [r["date"] for r in left] == ["2026-11-05", "2026-11-06", "2026-11-08"] and d["counts"]["left_out"] == 3
    assert {r["code"] for r in left} == {"garmin_sync.left_out.same_name"} and len(FakeGarmin.W) == 3
    assert status(senv)["pending_changes"] == 0 and len(status(senv)["left_out"]) == 3


def test_a_new_css_from_a_day_in_the_middle_of_a_pushed_week(senv):
    for date in ("2026-11-03", "2026-11-05", "2026-11-07"):
        session(senv, date=date)
    assert push(senv)[0]["counts"]["create"] == 1 and len(FakeGarmin.W) == 1
    p = ok(senv.get("/api/profile"))
    ok(senv.put("/api/profile", {**p, "history": [{"from": "2026-11-05", "swim": {"css": "1:40"}, "applied": False}]}))
    assert status(senv)["pending_changes"] == 2
    d, _ = push(senv)
    assert not d.get("left_out") and len(FakeGarmin.W) == 2

    def pace(w):
        return next(s for s in flat(steps_of(w)) if (s.get("stepType") or {}).get("stepTypeKey") == "main")["secondaryTargetValueOne"]
    by_date = {c["date"]: pace(FakeGarmin.W[c["workoutId"]]) for c in FakeGarmin.C.values()}
    assert by_date == {"2026-11-03": 0.9345794, "2026-11-05": 1.0, "2026-11-07": 1.0}
    again = dry(senv)["counts"]
    assert (again["create"], again["update"], again["delete"], again["schedule"]) == (0, 0, 0, 0)


def test_a_33_metre_pool_on_the_way_to_the_watch_and_back(senv):
    p = ok(senv.get("/api/profile"))
    ok(senv.put("/api/profile", {**p, "swim": {"css": "1:47", "pool": {"length": 33.33, "unit": "m"}}}))
    wo = add_workout(senv, "Thirds", "WU 133⅓\nMain: 6x33⅓ CSS / 20 s\n3x(66⅔ + 33⅓ kick) / 1:00")
    assert not [i for i in ok(senv.get("/api/validate"))["issues"] if i["where"]["id"] == wo["id"]]
    session(senv, wo=wo["id"])
    push(senv)
    sent, = FakeGarmin.W.values()
    assert sent["poolLength"] == 33.33 and sent["poolLengthUnit"]["unitKey"] == "meter"
    assert shape(steps_of(sent)) == ["133.33", "lap", (6, ["33.33", "20 s"]), "lap", (3, ["66.67", "33.33", "60 s"])]
    assert sent["estimatedDistanceInMeters"] == round(133.33 + 6 * 33.33 + 3 * (66.67 + 33.33), 2)
    again = dry(senv)["counts"]
    assert (again["create"], again["update"], again["delete"]) == (0, 0, 0)
    back = SWIM.lines_from_norm(swim_ws(), SWIM.normalise_garmin_steps(sent), sent)
    assert back[0].startswith("133.33 m") and back[1].startswith("6×33.33 m") and back[2:4] == ["3 rounds:", "  66.67 m"]


def swum(items):
    """The steps as the watch goes through them."""
    out = []
    for s in items:
        if s["type"] != "RepeatGroupDTO":
            out.append((shape([s])[0], s["stepType"]["stepTypeKey"], s.get("secondaryTargetValueOne")))
            continue
        for k in range(s["numberOfIterations"]):
            once = swum(s["workoutSteps"])
            out += once[:-1] if s.get("skipLastRestStep") and k == s["numberOfIterations"] - 1 else once
    return out


@pytest.mark.parametrize("text", ["200\n3x(4x50 CSS on 1:00 + 100 easy) / 1:00\n100", "3x(4x50 CSS / 10 s + 100 easy)", "2x(4x25 fast / none + 2x50 kick)\n100"])
def test_rounds_written_out_are_the_same_swim(monkeypatch, unit, text):
    ws = swim_ws(unit)
    wo = workout(ws, text)
    day, nested = built(ws)
    monkeypatch.setattr(swim_module, "NESTED", False)
    flat_day, p = built(ws)
    assert swum(steps_of(p)) == swum(steps_of(nested))
    assert all(x["type"] != "RepeatGroupDTO" for s in steps_of(p) for x in s.get("workoutSteps") or [])
    assert [s["stepOrder"] for s in flat(steps_of(p))] == list(range(1, len(list(flat(steps_of(p)))) + 1))
    for key in ("estimatedDistanceInMeters", "estimatedDurationInSecs", "workoutName", "poolLength"):
        assert p[key] == nested[key], key
    assert SWIM.event_lines(flat_day) == SWIM.event_lines(day)
    norm = SWIM.normalise_garmin_steps(p)
    again = copy.deepcopy(ws)
    again.workouts = [M.Workout(**{**vars(wo), "blocks": number(SWIM.blocks_from_snapshot(ws, norm, lambda t: "none", p))})]
    assert [x[:2] for x in swum(steps_of(built(again)[1]))] == [x[:2] for x in swum(steps_of(p))]


# ----------------------------------------------------------------------------- 4 the duration open water leaves behind
def test_8b_turning_open_water_off_takes_the_durations_off(senv):
    ow = open_water(senv)
    e = session(senv, wo=ow["id"], duration="1:10", note="kept")
    plan = ok(senv.post("/api/plans", {"id": "", "name": "Lake weeks", "sport": "swim", "weeks": 1, "notes": "", "tags": [], "days": [
        {"id": "", "week": 1, "weekday": "Mon", "slot": None, "workout": ow["id"], "km": None, "duration": "1:20", "overrides": None, "removed": None,
         "added": None, "local_blocks": None, "strength": None, "note": None, "halfway": None}]}), 201)
    blocks = [{"id": "b1", "kind": "swim", "length": 1000}]
    ok(senv.put(f"/api/workouts/{ow['id']}", {**ow, "open_water": None, "duration": None, "name_pattern": "{main}{extras} · {dist}", "blocks": blocks}))
    ws = json.loads(senv.file_bytes())
    day = next(x for x in ws["calendar"] if x["id"] == e["id"])
    assert "duration" not in day and day["note"] == "kept"
    assert "duration" not in next(p for p in ws["plans"] if p["id"] == plan["id"])["days"][0]
    assert ok(senv.get("/api/validate"))["errors"] == 0 and dry(senv)["counts"]["create"] == 1
    ok(senv.post("/api/undo", {}))                                   # one change: the durations come back with the open water
    assert next(x for x in json.loads(senv.file_bytes())["calendar"] if x["id"] == e["id"])["duration"] == "1:10"


def test_a_duration_that_is_still_there_is_ignored(senv):
    e = session(senv)
    ws = swim_ws()
    workout(ws, CHECK)
    ws.calendar = [entry(duration="1:10")]
    plain = built(ws)[1]
    assert codes(ws, "error") == [] and built(ws, duration="1:10")[1] == plain
    r = senv.put(f"/api/calendar/{e['id']}", {**e, "duration": "1:10"})
    assert r.status_code == 422 and "Duration" in r.text             # typed now, it is refused


# ----------------------------------------------------------------------------- 5 notes, rests and send-offs
def test_9_a_note_is_one_line_everywhere(unit):
    ws = swim_ws(unit)
    workout(ws, blocks=[M.Block(id="b1", kind="swim", length=400, note="easy\n10x100 fast\r\n"),
                        M.Block(id="b2", kind="step", type="Rest", ends="Time", time="1:00", target="none", note="a\nb"), M.Block(id="b3", kind="swim", length=100)])
    day, p = built(ws)
    assert SWIM.event_lines(day)[:2] == [f"400 {unit} · easy 10x100 fast", "Rest 1:00 · a b"]
    assert steps_of(p)[0]["description"] == "easy 10x100 fast"
    row, = SWIM.read_lines(SWIM.preview_extras(day)["rows"][0]["typed"], ws)
    assert row["read"] and row["blocks"][0].note == "easy 10x100 fast"


def test_a_note_over_200_characters_is_cut_with_a_warning():
    ws = swim_ws()
    workout(ws, blocks=[M.Block(id="b1", kind="swim", length=400, note="long " * 50)])
    assert codes(ws, "warning") == ["note_long"] and len(steps_of(built(ws)[1])[0]["description"]) == 200


def test_every_rest_has_the_same_fields_live_and_rebuilt(unit):
    ws = swim_ws(unit)
    wo = workout(ws, "200\nrest 1:00\n10x100 CSS / 20 s\nlap rest\n3x(50 + 100) / 0:30\n100")
    _, p = built(ws)
    assert all(s["preferredEndConditionUnit"] for s in flat(steps_of(p)) if s["type"] != "RepeatGroupDTO")
    snap = SWIM.normalise_garmin_steps(p)
    again = SWIM.payload_from_norm(p["workoutName"], "", snap, p["estimatedDurationInSecs"], "ALEX", "h",
                                   extras={k: p[k] for k in ("poolLength", "poolLengthUnit", "estimatedDistanceInMeters")})
    assert steps_of(again) == steps_of(p)
    assert_round_trip(ws, wo, p)


def test_one_rep_shows_the_rest_that_is_sent():
    ws = swim_ws()
    workout(ws, blocks=[M.Block(id="b1", kind="swim", length=400, rest="0:20", after="1:00"), M.Block(id="b2", kind="swim", length=100)])
    day, p = built(ws)
    assert SWIM.event_lines(day)[0] == "400 m, then 1:00" and shape(steps_of(p)) == ["400", "60 s", "100"]


@pytest.mark.parametrize("round_", [dict(reps=1), dict(reps=1, skip_last=None), dict(reps=2)])
def test_a_send_off_never_comes_back_as_a_pause(round_):
    """Alone in a round of one, at the end of the workout; and a round of two swims Garmin's own editor could make."""
    ws = swim_ws()
    wo = workout(ws, blocks=[M.Block(id="b1", kind="swim", length=200),
                             M.Block(id="b2", kind="repeat", blocks=[M.Block(id="b3", kind="swim", length=50), M.Block(id="b4", kind="swim", length=100, rest="@2:00")], **round_)])
    _, p = built(ws)
    assert_round_trip(ws, wo, p) if round_["reps"] > 1 else None
    if round_["reps"] > 1:
        steps_of(p)[-1]["skipLastRestStep"] = True
    back = number(SWIM.blocks_from_snapshot(ws, SWIM.normalise_garmin_steps(p), lambda t: "none", p))
    every = [b for x in back for b in (x, *(x.blocks or []))]
    assert not [b for b in every if b.kind == "step"] and [b for b in every if "@2:00" in (b.rest, b.after)]
    again = copy.deepcopy(ws)
    again.workouts = [M.Workout(**{**vars(wo), "blocks": back})]
    assert codes(again, "error") == [] and swum(steps_of(built(again)[1]))[:len(swum(steps_of(p)))] == swum(steps_of(p))


# ----------------------------------------------------------------------------- 6 what the API and the AI say
def test_a_refused_rest_names_the_send_off(senv):
    wo = ok(senv.get("/api/workouts/wo_swim_css_10x100"))
    wo["blocks"][1]["rest"] = "1m50"
    r = senv.put(f"/api/workouts/{wo['id']}", wo)
    assert r.status_code == 422 and "@m:ss" in r.text


def test_the_ai_is_told_of_send_offs_and_of_rounds(ai):
    from alex import mcp_server
    assert "Between a round and the next line" in mcp_server.OPS_HELP and "don't give both" in mcp_server.OPS_HELP
    wo = {"name": "Bad rest", "sport": "swim", "type": "swim_css", "name_pattern": "", "blocks": [{"kind": "swim", "reps": 4, "length": 100, "rest": "on 1:50"}]}
    try:
        got = json.dumps(ai.preview_changes("A swim", [{"op": "save_workout", "workout": wo}]))
    except Exception as e:                                            # the tool's own refusal
        got = str(e)
    assert "@m:ss" in got


# ----------------------------------------------------------------------------- 7 the second look
def swims_of(env):
    return {w["id"]: w for w in ok(env.get("/api/workouts")) if w["sport"] == "swim"}


@pytest.mark.parametrize("pool", [None, {"length": 25, "unit": "yd"}])
def test_n1_your_own_file_comes_back_as_the_same_workouts(senv, pool):
    p = ok(senv.get("/api/profile"))
    ok(senv.put("/api/profile", {**p, "swim": {"css": "1:47", **({"pool": pool} if pool else {})}}))
    before = swims_of(senv)
    file = ok(senv.post("/api/exchange/export", {"workouts": list(before)}))
    assert {(w["pool"]["length"], w["pool"]["unit"]) for w in file["workouts"]} == {(25, pool["unit"] if pool else "m")}
    r = ok(senv.post("/api/exchange/import", {"file": file, "apply": True}))
    assert {x["status"] for x in r["rows"] if x["kind"] == "workout"} == {"same"} and swims_of(senv) == before


def test_n1_the_pool_stays_where_it_says_something():
    received, m25 = SWIM.received_workout, M.Pool(25, "m")
    nobody = M.Profile()
    file, plain, yards, lake = (M.Workout(id="wo_a", sport="swim", **kw) for kw in (dict(pool=m25), {}, dict(pool=M.Pool(25, "yd")), dict(open_water=True)))
    assert received(file, nobody).pool == m25                         # a swim the reader doesn't have
    assert received(file, nobody, plain).pool is None                 # their own copy, read in 25 m
    assert received(yards, nobody, plain).pool == yards.pool
    assert [received(file, nobody, mine).pool for mine in (file, yards, lake)] == [m25] * 3
    in_yards = M.Profile(swim=M.ProfileSwim(pool=M.Pool(25, "yd")))
    assert received(file, in_yards, plain).pool == m25 and received(yards, in_yards, plain).pool is None


# ---- which of two swims of one name goes
def twins(env, second="Main: 10x100 CSS on 2:00"):
    return (add_workout(env, "On rest", "WU 400\nMain: 10x100 CSS / 15 s"), add_workout(env, "Other", f"WU 400\n{second}"))


def edit(env, wo, block=1, **change):
    w = ok(env.get(f"/api/workouts/{wo['id']}"))
    w["blocks"][block].update(change)
    ok(env.put(f"/api/workouts/{wo['id']}", w))


def left_dates(rows):
    return [(r["date"], r["code"].split(".")[-1]) for r in rows]


def both_say(env):
    """The left-out rows of a dry run, which the pending count gives too, word for word."""
    d, s = dry(env), status(env)
    rows = [r for r in d["rows"] if r["op"] == "left_out"]
    assert [(r["date"], r["message"]) for r in rows] == [(r["date"], r["message"]) for r in s.get("left_out") or []]
    assert bool(s["pending_changes"]) != d["nothing_to_do"]
    return rows, d["counts"]


def on_garmin():
    return sorted((c["date"], c["workoutId"]) for c in FakeGarmin.C.values())


def test_n2_the_swim_on_garmin_keeps_its_name(senv):
    a, b = twins(senv)
    late = session(senv, wo=a["id"], date="2026-11-06")
    push(senv)
    was = on_garmin()
    early = session(senv, wo=b["id"], date="2026-11-04")
    rows, counts = both_say(senv)
    assert left_dates(rows) == [("2026-11-04", "same_name")] and rows[0]["entry"] == early["id"]
    assert not any(counts[k] for k in ("create", "update", "schedule", "unschedule", "delete"))
    assert [s["date"] for s in ok(senv.get("/api/export/garmin.json"))["schedule"]] == ["2026-11-06"]
    edit(senv, a, rest="0:30")                                        # changed since: still the one Garmin has
    rows, counts = both_say(senv)
    assert left_dates(rows) == [("2026-11-04", "same_name")] and counts["update"] == 1
    push(senv)
    assert on_garmin() == was
    ok(senv.delete(f"/api/calendar/{late['id']}"))                    # gone: the other one gets the name
    rows, counts = both_say(senv)
    assert not rows and counts["schedule"] == 1


def test_n2_a_run_comes_before_a_swim_on_garmin(senv):
    a = add_workout(senv, "Swim", "400 easy", name_pattern="Easy")
    session(senv, wo=a["id"], date="2026-11-04")
    push(senv)
    types = ok(senv.get("/api/types"))
    ok(senv.put("/api/types", [{**types[0], "key": "easy_run", "name": "Easy run", "sport": "run", "default_zone": None}, *types]))
    run_session(senv, "2026-11-06")
    rows, counts = both_say(senv)
    assert left_dates(rows) == [("2026-11-04", "stays")] and counts["create"] == counts["schedule"] == 1
    assert codes_of_validation(senv) == [("warning", "left_out_same_name", "2026-11-04")]


def test_n2_what_garmin_still_has_of_a_left_out_swim_is_said(senv):
    a, b = twins(senv, "Main: 10x100 CSS / 15 s")                     # the same swim twice: one Garmin workout
    session(senv, wo=a["id"], date="2026-11-04")
    session(senv, wo=b["id"], date="2026-11-06")
    push(senv)
    was = on_garmin()
    assert len(FakeGarmin.W) == 1 and len(was) == 2
    edit(senv, a, rest="0:10")
    rows, counts = both_say(senv)                                     # b is there as it is: it keeps the name
    assert left_dates(rows) == [("2026-11-04", "stays")] and "stays on Garmin on 2026-11-04" in rows[0]["message"]
    assert rows[0]["params"]["why"]["code"] == "garmin_sync.left_out.same_name" and not counts["update"]
    edit(senv, b, rest="0:20")                                        # now the workout both have changes: nothing stays as it was
    rows, counts = both_say(senv)
    assert left_dates(rows) == [("2026-11-06", "same_name")] and counts["update"] == 1
    push(senv)
    assert left_dates(both_say(senv)[0]) == [("2026-11-06", "same_name")] and on_garmin() == was


def test_n2_the_old_version_of_the_swim_that_goes_leaves_its_day(senv):
    """Two days of one workout, each changed in its own way: the first goes, and its day doesn't keep the old one beside it."""
    a, _b = twins(senv)
    days = [session(senv, wo=a["id"], date=date) for date in ("2026-11-04", "2026-11-06")]
    push(senv)
    (old,) = FakeGarmin.W
    for e, rest in zip(days, ("0:10", "0:20")):
        ok(senv.put(f"/api/calendar/{e['id']}", {**e, "overrides": {a["blocks"][1]["id"]: {"rest": rest}}}))
    rows, counts = both_say(senv)
    assert left_dates(rows) == [("2026-11-06", "stays")] and (counts["create"], counts["schedule"], counts["unschedule"]) == (1, 1, 1)
    push(senv)
    (new,) = set(FakeGarmin.W) - {old}
    assert on_garmin() == [("2026-11-04", new), ("2026-11-06", old)] and both_say(senv)[0][0]["code"].endswith("stays")


# ---- sizes a pool swim can't have
def plan_day(wo, **kw):
    return {"id": "", "week": 1, "weekday": "Mon", "slot": None, "workout": wo, "km": None, "duration": None, "overrides": None, "removed": None,
            "added": None, "local_blocks": None, "strength": None, "note": None, "halfway": None, **kw}


def swim_plan(*days, **kw):
    return {"id": "", "name": "Swims", "sport": "swim", "weeks": 1, "notes": "", "tags": [], "days": list(days), **kw}


@pytest.mark.parametrize("draft", [False, True])
def test_n3_a_plan_day_with_a_pool_swim_takes_no_duration(senv, draft):
    kw = {"draft": True} if draft else {}
    r = senv.post("/api/plans", swim_plan(plan_day("wo_swim_css_10x100", duration="1:20"), **kw))
    assert r.status_code == 422 and "Week 1 Mon" in r.json()["error"] and "Duration doesn't apply to Swim" in r.json()["error"]
    lake = open_water(senv)
    plan = ok(senv.post("/api/plans", swim_plan(plan_day("wo_swim_css_10x100"), plan_day(lake["id"], duration="1:20"), **kw)), 201)
    plan["days"][0]["duration"] = "1:20"
    r = senv.put(f"/api/plans/{plan['id']}", plan)
    assert r.status_code == 422 and r.json()["issues"][0]["where"]["field"] == f"days.{plan['days'][0]['id']}.duration"


def test_n3_an_import_says_it_before_it_is_applied(senv):
    plan = ok(senv.post("/api/plans", swim_plan(plan_day("wo_swim_css_10x100"))), 201)
    file = ok(senv.post("/api/exchange/export", {"plans": [plan["id"]]}))
    file["plans"][0]["days"][0]["duration"] = "1:20"
    r = ok(senv.post("/api/exchange/import", {"file": file, "apply": False}))
    assert r["blocking"] and "Duration doesn't apply" in json.dumps(r["issues"])


def test_n3_the_ai_is_refused_too(ai):
    day = {"week": 1, "weekday": "Mon", "workout": "wo_swim_css_10x100", "duration": "1:00"}
    got = ai.preview_changes("A plan", [{"op": "save_plan", "plan": {"name": "Swims", "sport": "swim", "days": [day]}}])
    assert not got["can_apply"] and "Duration doesn't apply" in json.dumps(got["refused"])


def test_n3_n6_a_duration_from_before_stops_nothing():
    """In a file from before: the plan can be saved and applied, and the day given another duration can't."""
    from alex import ops
    ws = swim_ws()
    workout(ws, CHECK)
    day = M.PlanDay(id="d_1", week=1, weekday="Mon", workout="wo_swim", duration="1:10")
    ws.plans = [M.Plan(id="pl_1", name="Swims", sport="swim", weeks=1, days=[day])]

    def write(**kw):
        plan = copy.deepcopy(ws.plans[0])
        plan.days.append(dataclasses.replace(day, **kw))
        ops.check_mandatory(ws, [ops.Patch(("plans", "pl_1"), None, M.to_dict(plan))])
    write(id="d_2", weekday="Tue")                                    # a copy
    with pytest.raises(ops.OpsError):
        write(id="d_2", duration="1:20")


def test_n6_another_workout_for_the_day_takes_the_duration_off(senv):
    lake = open_water(senv)
    e = session(senv, wo=lake["id"], duration="1:10", note="kept")
    r = senv.put(f"/api/calendar/{e['id']}", {**e, "workout": "wo_swim_css_10x100", "duration": "1:30"})
    assert r.status_code == 422                                       # another one is typed, not left
    got = ok(senv.put(f"/api/calendar/{e['id']}", {**e, "workout": "wo_swim_css_10x100"}))
    assert got["duration"] is None and got["note"] == "kept" and dry(senv)["counts"]["create"] == 1
    ok(senv.post("/api/undo", {}))
    assert [(x["workout"], x["duration"]) for x in senv.calendar()] == [(lake["id"], "1:10")]
    plan = ok(senv.post("/api/plans", swim_plan(plan_day(lake["id"], duration="1:20"))), 201)
    plan["days"][0]["workout"] = "wo_swim_css_10x100"
    assert ok(senv.put(f"/api/plans/{plan['id']}", plan))["days"][0].get("duration") is None


def test_n6_the_ai_changes_the_workout_of_an_open_water_day(ai):
    lake = {"name": "Lake", "sport": "swim", "open_water": True, "duration": "0:40", "type": "swim_open_water", "description": "x"}
    p = ai.preview_changes("Lake", [{"op": "save_workout", "workout": lake}, {"op": "add_session", "date": "2026-12-28", "workout": "wo_lake", "duration": "1:00"}])
    ai.apply_changes(p["preview_id"])
    (s,) = ai.get_calendar("2026-12-28", "2026-12-28")["sessions"]
    p = ai.preview_changes("Pool", [{"op": "edit_session", "id": s["id"], "fields": {"workout": "wo_swim_css_10x100"}}])
    assert p["can_apply"], p["refused"]
    ai.apply_changes(p["preview_id"])
    (s,) = ai.get_calendar("2026-12-28", "2026-12-28")["sessions"]
    assert s["total"] == "1800 yd" and "duration" not in s


def test_n6_a_leftover_duration_plays_no_part_in_finding_the_activity():
    from alex import matching, planned_done
    ws = swim_ws()
    workout(ws, "2000 easy")
    workout(ws, id_="wo_lake", blocks=[], open_water=True, duration="1:00")
    ws.calendar = [entry("c_pool", duration="3:00"), entry("c_lake", workout="wo_lake", duration="3:00")]
    pool, lake = (matching._planned(e, planned_done.estimates(ws)) for e in ws.calendar)
    assert pool == (None, 2.0) and lake == (3 * 3600, None)


# ---- words
@pytest.mark.parametrize("text, want", [
    ("4x100 descend 1-4 then 1:00", "4x100 after=1:00 note=descend 1-4"), ("4x100 progressif puis 1:00", "4x100 after=1:00 note=progressif"),
    ("4x100 build / 15 s puis 1:00 repos", "4x100 rest=0:15 after=1:00 note=build"), ("4x100 build then on 2:00", "4x100 after=@2:00 note=build"),
    ("4x100 descend 1-4 then rest 1:00", "4x100 after=1:00 note=descend 1-4"), ("4x100 easy then rest until lap", "4x100 zone=easy after=lap"),
    ("4x100 build then none", "4x100 after=none note=build"), ("4x100 build then fast", "4x100 note=build then fast"),
    ("4x100 build then 1:00 easy", "4x100 note=build then 1:00 easy"), ("4x100 build then r15", "! not_read"),
    ("400+ easy", "! not_read"), ("400m+, easy", "! not_read"), ("10x100+ CSS", "! not_read"), ("10 min+ easy", "! not_read"),
    ("400 + easy", "400 zone=easy"), ("400 easy + fins", "400 eq=fins zone=easy"), ("10x100+paddles", "10x100 eq=paddles"),
    ("WU 400 easy + 10x100 CSS", "400 type=Warm-up zone=easy; 10x100 type=Warm-up zone=css")])
def test_n4_n6_then_ends_a_phrase_and_400_plus_is_refused(text, want):
    assert said(text) == want


def name_warnings(ws):
    return [i.where.id for i in validate(ws) if message_codes(i.message.payload())[-1:] == ["sport_swim.zone_name_read"]]


@pytest.mark.parametrize("name", ["S", "M", "m", "x2", "Then", "Puis", "Rest", "Yd", "100", "½", "Min"])
def test_n5_a_zone_name_the_reader_takes_for_something_else(name):
    assert name_warnings(zones(name, "Easy")) == ["z0"]


@pytest.mark.parametrize("name", ["R1", "Rest 1", "Z2 (aerobic)", "Easy+10", "Récup", "CSS+5", "Kick", "T-20", "Seuil · dur", "Free", "5"])
def test_n5_the_names_that_are_read_back_are_fine(name):
    assert name_warnings(zones(name)) == []


def test_n5_no_default_zone_is_warned_of(senv):
    names = [z[i] for z in swim_module.ZONES for i in (1, 2)]
    assert name_warnings(zones(*names)) == []
    zone = next(z for z in json.loads(senv.file_bytes())["zones"] if z["key"] == "swim_easy")
    ok(senv.put("/api/zones/swim_easy", {**zone, "name": "S"}))
    (i,) = [i for i in ok(senv.get("/api/validate"))["issues"] if i["where"]["kind"] == "zone"]
    assert i["severity"] == "warning" and i["where"]["field"] == "name" and "choose another name" in i["message"]


# ---- what validation says of two workouts with one name
def codes_of_validation(env):
    return [(i["severity"], c.split(".")[-1], i["message"][:10]) for i in ok(env.get("/api/validate"))["issues"]
            for c in message_codes({"code": i["code"], "params": i.get("params")}) if "same_name" in c or "one_name" in c]


def test_n6_validation_warns_of_the_swim_a_push_leaves_out(senv):
    a, b = twins(senv)
    session(senv, wo=a["id"], date="2026-11-06")
    push(senv)
    session(senv, wo=b["id"], date="2026-11-04")
    assert codes_of_validation(senv) == [("warning", "left_out_same_name", "2026-11-04")]
    assert left_dates(both_say(senv)[0]) == [("2026-11-04", "same_name")]
    lake = open_water(senv)                                           # two lengths of one open-water swim: never sent, no clash
    session(senv, wo=lake["id"], date="2026-11-07", duration="0:50")
    session(senv, wo=lake["id"], date="2026-11-08", duration="1:10")
    assert len(codes_of_validation(senv)) == 1
