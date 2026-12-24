"""WP17 M6 (docs/sports/swim.md): the swim module. No one's real numbers: CSS 1:47.

What depends on the pool runs in 25 m and in 25 yd (``unit``), and once in 33.33 m.

1 CSS, paces and estimates; 2 zones; 3 what a line means and its text; 4 names and totals; 5 to Garmin and back; 6 Garmin's own
files; 7 typed lines; 8 checks and warnings; 9 a plan on (fake) Garmin, open water; 10 share files and the examples; 11 done
swims; 12 the AI. The core's part is in test_wp17_swim_core.py."""
import copy
import datetime as dt
import json
import random
from pathlib import Path

import pytest

from test_wp17_core import activity, empty_env, message_codes, refused
from test_wp17_strength_garmin import FakeGarmin, dry, garmin, ok, push  # noqa: F401  (garmin: the fake, for every test)

from alex import exchange as X
from alex import matching
from alex import planned_done
from alex import model as M
from alex.engine import Engine
from alex.schema_check import Checker, load_schema
from alex.sports import get_sport
from alex.sports.swim import css_from_test, pace, per_100, pool_of, tenths
from alex.util import parse_mmss
from alex.sports.swim_lines import DRILLS, EFFORTS, EQUIPMENT, STROKES
from alex.validate import validate

SWIM = get_sport("swim")
ROOT = Path(__file__).resolve().parent.parent
STARTER = ROOT / "examples" / "starter-swim.alex.json"
FIXTURES = ROOT / "tests" / "fixtures" / "garmin"
YARD = 0.9144
CHECK = "WU: 400\nMain: 10x200 CSS / 20 s\nCD: 200"


@pytest.fixture(params=["m", "yd"])
def unit(request):
    return request.param


def starter():
    return json.loads(STARTER.read_text(encoding="utf-8"))


def garmin_file(name):
    return json.loads((FIXTURES / f"{name}.json").read_text(encoding="utf-8"))


def swim_ws(unit="m", css="1:47", length=25):
    ws = M.Workspace()
    ws.profile.sports = ["run", "swim"]
    ws.profile.swim = M.ProfileSwim(css=css, pool=M.Pool(length=length, unit=unit))
    ws.zones, ws.types = SWIM.default_zones(), SWIM.default_types()
    return ws


def number(blocks, count=None):
    count = count if count is not None else [0]
    for b in blocks:
        count[0] += 1
        b.id = f"b{count[0]}"
        number(b.blocks or [], count)
    return blocks


def read(ws, text, **kw):
    """The blocks of typed lines, which must all be read."""
    rows = SWIM.read_lines(text, ws, **kw)
    assert all(r["read"] for r in rows), [(r["text"], [str(m) for m in r["messages"]]) for r in rows if not r["read"]]
    return number([b for r in rows for b in r["blocks"]])


def workout(ws, text=None, id_="wo_swim", blocks=None, **kw):
    kw.setdefault("name_pattern", "{main}{extras} · {dist}")
    w = M.Workout(id=id_, name=kw.pop("name", "Swim"), sport="swim", type=kw.pop("type", "swim_css"), description="", halfway=False,
                  blocks=blocks if blocks is not None else read(ws, text) if text else [], **kw)
    ws.workouts.append(w)
    return w


def entry(id_="c_1a2b3c", date="2026-12-07", workout="wo_swim", **kw):
    return M.CalendarEntry(id=id_, date=date, sport="swim", workout=workout, **kw)


def built(ws, **kw):
    engine = Engine(ws)
    day = engine.resolve_day(entry(**kw))
    return day, engine.payload(day)[0]


def steps_of(payload):
    return payload["workoutSegments"][0]["workoutSteps"]


def flat(items):
    for s in items:
        yield s
        yield from flat(s.get("workoutSteps") or [])


def shape(items):
    """Steps as short words: ("400", "lap") or (10, ["200", "20 s"])."""
    out = []
    for s in items:
        if s["type"] == "RepeatGroupDTO":
            out.append((s["numberOfIterations"], shape(s["workoutSteps"])))
            continue
        end, value = s["endCondition"]["conditionTypeKey"], s["endConditionValue"]
        out.append({"distance": f"{value:g}", "lap.button": "lap", "time": f"{value:g} s swim", "fixed.rest": f"{value:g} s",
                    "fixed.repetition": f"@{value:g}"}[end])
    return out


def codes(ws, severity=None):
    """The sport's own codes among the issues ("line 2: …" wraps one)."""
    out = []
    for i in validate(ws):
        if severity in (None, i.severity):
            said = message_codes(i.message.payload())
            out += [c.replace("sport_swim.", "") for c in said if c.startswith("sport_swim.")] or said[:1]
    return out


# ----------------------------------------------------------------------------- 1 CSS, paces, estimates
def test_the_css_of_the_designs_test():
    assert css_from_test(6 * 60 + 46, 3 * 60 + 12, "m") == 107                              # 1:47 per 100 m


def test_a_test_swum_in_yards_gives_the_same_speed():
    assert css_from_test(371, 175.6, "yd") == 97.7                                          # per 100 yd
    p = M.Profile(swim=M.ProfileSwim(pool=M.Pool(25, "yd")))
    p.swim.css = SWIM.from_test(["6:11", "2:55.6"], p)["value"]
    assert p.swim.css == "1:46.8" and pace(p, 0, "yd") == 97.7                              # stored per 100 m, and back


def test_every_css_typed_in_yards_comes_back():
    for tenth in range(500, 2195):                                                          # 0:50 to 3:39.4 per 100 yd
        p = M.Profile(swim=M.ProfileSwim(css=tenths(per_100(tenth / 10, "yd", "m")), pool=M.Pool(25, "yd")))
        assert pace(p, 0, "yd") == tenth / 10


@pytest.mark.parametrize("t400, t200, code", [(300, 160, "test_order"), (300, 150, "test_order"), (900, 200, "test_range"),
                                              (210, 120, "test_order"), (190, 92, "test_range")])
def test_times_that_can_t_be_are_refused(t400, t200, code):
    with pytest.raises(ValueError) as e:
        css_from_test(t400, t200, "m")
    assert e.value.args[0].code == f"sport_swim.{code}"


def test_the_route_that_works_a_css_out(senv):
    before = senv.file_bytes()
    got = ok(senv.post("/api/sports/swim/from-test", {"times": ["6:46", "3:12"], "pool": {"length": 25, "unit": "m"}}))
    assert got["path"] == "swim.css" and parse_mmss(got["value"]) == 107 and got["shown"].startswith("1:47")
    yards = ok(senv.post("/api/sports/swim/from-test", {"times": ["6:46", "3:12"], "pool": {"length": 25, "unit": "yd"}}))
    assert yards["unit"] == "yd" and yards["shown"].startswith("1:47") and abs(parse_mmss(yards["value"]) - 117) < 0.1
    bad = senv.post("/api/sports/swim/from-test", {"times": ["3:00", "1:40"]})
    assert bad.status_code == 422 and bad.json()["code"] == "sport_swim.test_order"
    assert senv.post("/api/sports/swim/from-test", {"times": ["6:46"]}).json()["code"] == "sport_swim.test_times"
    assert senv.post("/api/sports/run/from-test", {"times": ["6:46", "3:12"]}).status_code == 404
    assert senv.file_bytes() == before


def test_the_estimates_of_the_design():
    ws = swim_ws()
    workout(ws, CHECK)
    day, payload = built(ws)
    assert payload["estimatedDurationInSecs"] == 3082 and payload["estimatedDistanceInMeters"] == 2600
    ws.workouts.clear()
    workout(ws, "8x100 CSS on 2:00")
    assert built(ws)[1]["estimatedDurationInSecs"] == 947


def test_the_same_lines_in_yards_take_less_time():
    ws = swim_ws("yd")
    workout(ws, CHECK)
    payload = built(ws)[1]
    assert payload["estimatedDistanceInMeters"] == 2377.44
    per = round(107 * YARD, 1)
    assert abs(payload["estimatedDurationInSecs"] - (6 * (per + 10) + 30 + 20 * per + 180 + 30)) <= 2


def test_the_other_parts_of_an_estimate(unit):
    """A time as given, a lap-button line and rest 30 s, a send-off shorter than the swim is the swim."""
    ws = swim_ws(unit)
    for text, sec in (("10 min easy", 600), ("6x30s fast / 20 s", 6 * 30 + 5 * 20), ("4x30s / lap", 4 * 30 + 3 * 30)):
        ws.workouts.clear()
        workout(ws, text)
        assert built(ws)[1]["estimatedDurationInSecs"] == sec, text
    ws.workouts.clear()
    workout(ws, "2x100 CSS on 1:00")
    assert built(ws)[1]["estimatedDurationInSecs"] == round(2 * pace(ws.profile, 0, unit))


# ----------------------------------------------------------------------------- 2 zones
def test_the_default_zones_and_what_they_send():
    ws = swim_ws()
    rows = {z.key: (SWIM.sent_mode(z, ws.profile)[0], z.css.offset_s, z.effort) for z in ws.zones}
    assert rows == {"swim_recovery": ("effort", 20, "recovery"), "swim_easy": ("effort", 12, "easy"),
                    "swim_endurance": ("css", 5, "moderate"), "swim_css": ("css", 0, "hard"), "swim_fast": ("css", -3, "very_hard"),
                    "swim_sprint": ("effort", -15, "all_out")}
    assert [t.key for t in ws.types] == ["swim_technique", "swim_endurance", "swim_css", "swim_speed", "swim_open_water"]
    assert codes(ws) == []


def test_without_a_css_every_zone_with_an_effort_sends_it(unit):
    ws = swim_ws(unit, css=None)
    ws.zones.append(M.Zone(key="swim_only", name="Only", sport="swim", css=M.CssSpec(offset_s=2)))
    workout(ws, "100 CSS / 20 s\n100 Only / 20 s\n100 easy")
    assert codes(ws) == ["no_css"] and codes(ws, "error") == []                             # said once, and nothing is stopped
    a, _, b, _, c = steps_of(built(ws)[1])
    assert a["secondaryTargetType"]["workoutTargetTypeKey"] == "swim.instruction" and a["secondaryTargetValueOne"] == 5
    assert "secondaryTargetType" not in b and "Only" in b["description"]                    # the watch says at least its name
    assert c["secondaryTargetValueOne"] == 3


def test_a_zone_that_can_t_be_is_an_error():
    for kw, code in ((dict(), "zone_empty"), (dict(css=M.CssSpec(offset_s=61)), "offset_value"), (dict(effort="slow"), "effort_one_of"),
                     (dict(css=M.CssSpec(offset_s=1), mode="effort"), "mode_effort_missing"),
                     (dict(effort="easy", mode="css"), "mode_css_missing"), (dict(effort="easy", mode="hr"), "mode_one_of"),
                     (dict(css=M.CssSpec(offset_s=7)), None)):
        ws = swim_ws()
        ws.zones.append(M.Zone(key="swim_x", name="X", sport="swim", **kw))
        assert codes(ws, "error") == ([code] if code else []), kw


# ----------------------------------------------------------------------------- 3 what a line means, and its text
MEANS = [
    # line, alone and followed by another line, in a round followed by another line
    ("10x200", [(10, ["200", "lap"]), "lap"], [(10, ["200", "lap"]), "lap"]),
    ("10x200 / 20 s", [(10, ["200", "20 s"]), "lap"], [(10, ["200", "20 s"]), "20 s"]),
    ("10x100 on 1:50", [(10, ["100", "@110"]), "lap"], [(10, ["100", "@110"]), "@110"]),
    ("400 easy", ["400", "lap"], ["400"]),
    ("400 easy / 1:00", ["400", "60 s"], ["400", "60 s"]),
    ("10x200 / 20 s, then 1:00", [(10, ["200", "20 s"]), "60 s"], [(10, ["200", "20 s"]), "60 s"]),
    ("10x200 / 20 s, then none", [(10, ["200", "20 s"])], [(10, ["200", "20 s"])]),
    ("10x25 / none", [(10, ["25"]), "lap"], [(10, ["25"])]),
]


@pytest.mark.parametrize("text, alone, in_round", MEANS, ids=[m[0] for m in MEANS])
def test_what_a_line_means_and_back(unit, text, alone, in_round):
    ws = swim_ws(unit)
    for lines, want in ((f"{text}\n50", alone + ["50"]), (f"3x({text} + 50)", [(3, in_round + ["50"])]),
                        (text, alone[:1] if alone[-1] in ("lap", "60 s") else alone)):
        ws.workouts.clear()
        wo = workout(ws, lines)
        day, payload = built(ws)
        assert shape(steps_of(payload)) == want, lines
        assert codes(ws, "error") == []
        assert_round_trip(ws, wo, payload)


def assert_round_trip(ws, wo, payload):
    """Lines -> payload -> snapshot -> lines that give the same payload; and the pool with them."""
    norm = SWIM.normalise_garmin_steps(payload)
    keys = {(z.effort if SWIM.sent_mode(z, ws.profile)[0] == "effort" else z.css.offset_s): z.key for z in ws.zones}

    def key(t):
        if t is None or t.type == "none":
            return "none"
        if t.type == "effort":
            return keys[t.word]
        return next(z.key for z in ws.zones if SWIM.sent_mode(z, ws.profile)[0] == "css" and abs(
            round(pace(ws.profile, z.css.offset_s, pool_of(wo, ws.profile).unit)
                  / (YARD if pool_of(wo, ws.profile).unit == "yd" else 1), 1) * 10 - t.low) < 1)
    blocks = number(SWIM.blocks_from_snapshot(ws, norm, key, payload))
    other = copy.deepcopy(ws)
    other.workouts = [M.Workout(**{**vars(wo), "blocks": blocks, **SWIM.workout_from_norm(payload)})]
    again = built(other)[1]
    assert steps_of(again) == steps_of(payload)
    assert (again["poolLength"], again["poolLengthUnit"]) == (payload["poolLength"], payload["poolLengthUnit"])
    assert again["estimatedDistanceInMeters"] == payload["estimatedDistanceInMeters"]


def test_everything_a_line_can_say_comes_back(unit):
    ws = swim_ws(unit)
    lines = ([f"100 {s}" for s in ("back", "breast", "fly", "IM", "mixed", "choice")] + ["8x25 kick / 15 s", "4x50 pull / 15 s", "4x50 drill"]
             + ["100 fins", "100 kickboard", "100 paddles", "100 pull buoy", "100 snorkel"] + ["100 easy", "100 recovery", "100 sprint",
                "100 CSS", "100 endurance", "100 fast", "10 min easy", "6x30s fast / 30 s", "100 easy (long strokes)"])
    wo = workout(ws, "\n".join(lines))
    assert {b.stroke for b in wo.blocks} - {None} == set(STROKES) - {"free"}
    assert {b.drill for b in wo.blocks} - {None} == set(DRILLS) and {b.equipment for b in wo.blocks} - {None} == set(EQUIPMENT)
    assert_round_trip(ws, wo, built(ws)[1])


def test_a_distance_comes_back_whole_in_yards():
    ws = swim_ws("yd")
    for n in (25, 33, 75, 333, 1650, 3999):
        ws.workouts.clear()
        workout(ws, f"{n} easy")
        payload = built(ws)[1]
        norm = SWIM.normalise_garmin_steps(payload)
        assert norm[0].end_value == round(n * YARD, 2)
        assert SWIM.blocks_from_snapshot(ws, norm, lambda t: "none", payload)[0].length == n


def test_the_text_of_a_line_is_read_back_the_same(unit):
    ws = swim_ws(unit)
    texts = [m[0] for m in MEANS] + ["8x25 kick, kickboard on 0:40", "200 back easy", "10 min easy", "6x30 s fast / 20 s", "100 (easy catch)"]
    for text in texts:
        blocks = read(ws, text)
        wo = workout(ws, blocks=blocks, id_="wo_t")
        day = Engine(ws).resolve_day(entry(workout="wo_t"))
        typed = [r["typed"] for r in SWIM.preview_extras(day)["rows"] if r["kind"] == "swim"]
        assert number(SWIM.read_lines(typed[0], ws)[0]["blocks"]) == wo.blocks, (text, typed)
        ws.workouts.clear()


# ----------------------------------------------------------------------------- 4 names and totals
@pytest.mark.parametrize("text, name", [
    (CHECK, "CSS 10×200 · 2600 {u}"), ("300 easy\n8x25 kick / 15 s", "Easy 300 · 500 {u}"), ("8x25 kick / 15 s", "Kick 8×25 · 200 {u}"),
    ("WU: 200\nMain: 3x(4x50 CSS on 1:00 + 100 easy) / 1:00", "CSS 3×(4×50 + 100) · 1100 {u}"),
    ("WU: 200 easy\nMain: 4x100 CSS / 15 s\n8x200 endurance / 20 s", "CSS 4×100 · 2200 {u}")])
def test_the_name_says_the_main_line_and_the_total(unit, text, name):
    ws = swim_ws(unit)
    workout(ws, text)
    day, payload = built(ws)
    assert payload["workoutName"] == f"ALEX · {name.format(u=unit)}"


def test_a_33_metre_pool():
    ws = swim_ws("m", length=33.33)
    wo = workout(ws, CHECK.replace("10x200", "10x100"))
    day, payload = built(ws)
    assert payload["poolLength"] == 33.33 and payload["workoutName"].endswith("1600 m") and codes(ws) == []
    assert SWIM.preview_extras(day)["pool"]["text"] == "33.33 m"
    assert_round_trip(ws, wo, payload)


def test_the_total_is_in_the_workouts_pool_and_a_weeks_in_the_profiles():
    ws = swim_ws("m")
    workout(ws, "2600 easy", id_="wo_m")
    workout(ws, "2000 easy", id_="wo_yd", pool=M.Pool(25, "yd"))
    engine = Engine(ws)
    days = [engine.resolve_day(entry(workout=w)) for w in ("wo_m", "wo_yd")]
    assert [SWIM.session_facts(d) for d in days] == [{"total": "2600 m", "pool": "25 m"}, {"total": "2000 yd", "pool": "25 yd"}]
    assert SWIM.week_total([engine.totals(d) for d in days], None, ws.profile).text == "4429 m"


# ----------------------------------------------------------------------------- 5 to Garmin
def test_the_payload_of_a_line_field_by_field(unit):
    """garmin-format.md#swim, "10×200 Main CSS / 20 s" followed by another line."""
    ws = swim_ws(unit)
    workout(ws, "Main: 10x200 CSS / 20 s\nCD: 200")
    payload = built(ws)[1]
    garmin_unit = {"m": {"unitId": 1, "unitKey": "meter", "factor": 100.0}, "yd": {"unitId": 230, "unitKey": "yard", "factor": 91.44}}[unit]
    assert payload["sportType"]["sportTypeKey"] == "swimming" and payload["poolLength"] == 25.0 and payload["poolLengthUnit"] == garmin_unit
    assert "poolLength" not in payload["workoutSegments"][0] and len(payload["workoutSegments"]) == 1
    group, last, down = steps_of(payload)
    assert group["skipLastRestStep"] is True and group["numberOfIterations"] == 10
    swim, rest = group["workoutSteps"]
    assert (swim["stepType"]["stepTypeId"], swim["stepType"]["stepTypeKey"]) == (8, "main")
    assert swim["endConditionValue"] == 200.0 and swim["preferredEndConditionUnit"] == garmin_unit
    assert swim["targetType"]["workoutTargetTypeKey"] == "no.target"
    assert (swim["secondaryTargetType"]["workoutTargetTypeId"], swim["secondaryTargetValueOne"], swim["secondaryTargetValueTwo"]) == (
        6, 0.9345794, 0.0)
    assert swim["strokeType"]["strokeTypeKey"] == "free" and "drillType" not in swim
    assert swim["equipmentType"] == {"equipmentTypeId": 0, "equipmentTypeKey": None, "displayOrder": 0}
    assert (rest["endCondition"]["conditionTypeId"], rest["endConditionValue"]) == (8, 20.0)
    assert rest["strokeType"]["strokeTypeId"] == 0 and rest["preferredEndConditionUnit"] == garmin_unit
    assert last["stepType"]["stepTypeKey"] == "rest" and last["endConditionValue"] == 0.0
    assert last["endCondition"]["conditionTypeKey"] == "lap.button" and down["stepType"]["stepTypeKey"] == "cooldown"


def test_each_word_is_garmins(unit):
    ws = swim_ws(unit)
    ws.zones += [M.Zone(key=f"swim_e_{e}", name=f"E {e}", sport="swim", effort=e) for e in EFFORTS]
    for e, want in zip(EFFORTS, (1, 3, 4, 5, 6, 7, 9, 10)):
        ws.workouts.clear()
        workout(ws, blocks=[M.Block(id="b1", kind="swim", length=100, target=f"swim_e_{e}")])
        s = steps_of(built(ws)[1])[0]
        assert (s["secondaryTargetType"]["workoutTargetTypeId"], s["secondaryTargetValueOne"]) == (18, want), e


def test_a_yard_offset_is_seconds_per_100_yards():
    ws = swim_ws("yd")
    workout(ws, "100 endurance")
    sent = steps_of(built(ws)[1])[0]["secondaryTargetValueOne"]
    assert abs(100 * YARD / sent - (107 * YARD + 5)) < 0.1


def test_a_pushed_swim_changes_with_what_it_says_and_nothing_else(unit):
    ws = swim_ws(unit)
    workout(ws, CHECK)
    version = built(ws)[1]["description"]

    def after(change):
        other = copy.deepcopy(ws)
        change(other)
        return built(other)[1]["description"]
    assert after(lambda w: setattr(w.zones[0], "name", "Very easy")) == version             # a zone it doesn't use
    assert after(lambda w: setattr(w.types[0], "color", "#000000")) == version
    for change in (lambda w: setattr(w.profile.swim, "css", "1:45"), lambda w: setattr(w.profile.swim.pool, "length", 50),
                   lambda w: setattr(w.workouts[0].blocks[1], "rest", "0:25"), lambda w: setattr(w.workouts[0].blocks[1], "stroke", "back")):
        assert after(change) != version


# ----------------------------------------------------------------------------- 6 Garmin's own files
def segment(payload, number_):
    """One session of a larger workout, as the triathlon phase will hand it over."""
    return {**payload, "workoutSegments": [payload["workoutSegments"][number_]]}


@pytest.mark.parametrize("name", ["swimming", "swimming_handbuilt"])
def test_garmins_files_read_into_lines(name):
    file = garmin_file(name)
    ws = swim_ws("yd")
    norm = SWIM.normalise_garmin_steps(file)
    lines = SWIM.lines_from_norm(ws, norm, file)
    assert lines and "8×100 yd / 15 s" in lines[1]
    assert SWIM.seconds_from_norm(norm, ws.profile) > 0
    laps = [n for n in norm if n.end == "lap"]
    assert laps and all(n.end_value is None for n in laps)                                  # Garmin's stale 200 and 600


def test_our_lines_give_the_steps_of_garmins_file():
    """"200 breast", "200 kick, kickboard" … of the hand-built file, typed here: the same normal steps."""
    file = garmin_file("swimming_handbuilt")
    ws = swim_ws("yd")
    theirs = SWIM.normalise_garmin_steps(file)
    words = {(n.stroke, n.drill, n.equipment, n.target.type if n.target else None, n.target.word if n.target else None): n
             for n in theirs if n.kind != "repeat" and n.step_type != "rest" and n.end == "distance" and not n.note}
    seen = 0
    for text in ("200", "200 breast", "200 back", "200 fly", "200 choice", "200 IM", "200 mixed", "200 kick", "200 pull", "200 drill", "200 fins",
                 "200 kickboard", "200 paddles", "200 pull buoy", "200 snorkel", "200 kick, kickboard", "200 pull, pull buoy", "200 easy"):
        ws.workouts.clear()
        workout(ws, text)
        mine = SWIM.normalise_garmin_steps(built(ws)[1])[0]
        got = words.get((mine.stroke, mine.drill, mine.equipment, mine.target.type if mine.target else None,
                         mine.target.word if mine.target else None))
        if got is not None:
            seen += 1
            assert (got.end, got.end_value) == ("distance", 182.88) == (mine.end, mine.end_value), text
    assert seen >= 15


def test_a_phones_empty_values_are_the_websites(unit):
    """A phone writes null for "no target" and for the second value: the same steps."""
    ws = swim_ws(unit)
    workout(ws, CHECK)
    payload = built(ws)[1]
    phone = copy.deepcopy(payload)
    for s in flat(steps_of(phone)):
        if s["type"] != "RepeatGroupDTO":
            s["targetType"] = None
            if s.get("secondaryTargetType"):
                s["secondaryTargetValueTwo"] = None
    assert SWIM.normalise_garmin_steps(phone) == SWIM.normalise_garmin_steps(payload)


def test_words_only_garmin_has_are_kept(unit):
    ws = swim_ws(unit)
    workout(ws, "100 easy")
    payload = built(ws)[1]
    s = steps_of(payload)[0]
    plain = SWIM.normalise_garmin_steps(payload)
    for change in ({"strokeType": {"strokeTypeId": 4, "strokeTypeKey": "drill"}}, {"secondaryTargetValueOne": 8.0},
                   {"secondaryTargetType": {"workoutTargetTypeKey": "swim.css.offset"}, "secondaryTargetValueOne": -5.0}):
        other = copy.deepcopy(payload)
        steps_of(other)[0].update(change)
        norm = SWIM.normalise_garmin_steps(other)
        assert norm != plain, change
        assert SWIM.lines_from_norm(ws, norm, other)
    assert s["strokeType"]["strokeTypeKey"] == "free"


def test_the_swim_of_a_larger_workout_reads_the_same():
    """Steps numbered from 10, in a workout whose own sport is multi_sport: one segment, as the triathlon phase needs."""
    file = garmin_file("multi_sport_handbuilt")
    assert file["sportType"]["sportTypeKey"] == "multi_sport"
    swim = segment(file, 3)
    assert swim["workoutSegments"][0]["workoutSteps"][0]["stepOrder"] == 10
    ws = swim_ws("m")
    lines = SWIM.lines_from_norm(ws, SWIM.normalise_garmin_steps(swim), swim)
    assert lines[0].startswith("500 m") and "2×200 m / 15 s" in lines[1]
    ours = workout(ws, "500\nMain: 2x200 / 15 s\nMain: 200")
    mine = SWIM.normalise_garmin_steps(built(ws)[1])
    assert ours and [(n.kind, n.end, n.end_value) for n in SWIM.normalise_garmin_steps(swim)][1:3] == [(n.kind, n.end, n.end_value) for n in mine][2:4]


def test_only_a_swim_is_a_swim():
    assert SWIM.garmin_sport_type()["sportTypeKey"] == "swimming"
    types = SWIM.garmin_activity_types()
    day = "2026-10-20"
    e = [M.CalendarEntry(id="c_1", date=day, sport="swim", workout="wo")]
    for type_, linked in (("lap_swimming", True), ("open_water_swimming", True), ("swimming", True), ("multi_sport", False),
                          ("transition", False), ("swimToBikeTransition", False), ("running", False)):
        links = matching.match(e, [activity(1, day, 50, type_=type_, km=2)], today=dt.date(2026, 11, 1),
                               sports=["run", "swim"])
        assert bool(links) is linked, type_
    assert types == ("swimming",)


# ----------------------------------------------------------------------------- 7 typed lines
def one(ws, text, lang="en"):
    row, = SWIM.read_lines(text, ws, lang=lang)
    assert row["read"], (text, [str(m) for m in row["messages"]])
    b, = row["blocks"]
    return {k: v for k, v in M.to_dict(b).items() if k not in ("kind", "id") and v is not None}


@pytest.mark.parametrize("text, want", [
    ("300 easy free", dict(length=300, target="swim_easy")),
    ("4x50 kick w/ board on 1:15", dict(reps=4, length=50, drill="kick", equipment="kickboard", rest="@1:15")),
    ("8x25 kick on :40", dict(reps=8, length=25, drill="kick", rest="@0:40")),
    ("10x100 free on 1:50", dict(reps=10, length=100, rest="@1:50")),
    ("10x200 @ CSS, 20 s rest", dict(reps=10, length=200, target="swim_css", rest="0:20")),
    ("8x25 fast/35 s rest", dict(reps=8, length=25, target="swim_fast", rest="0:35")),
    ("200 easy choice", dict(length=200, target="swim_easy", stroke="any")),
    ("10 X 200", dict(reps=10, length=200)), ("10 × 200", dict(reps=10, length=200)), ("10*200", dict(reps=10, length=200)),
    ("400", dict(length=400)), ("10 min", dict(length=10, unit="min")), ("6x30s", dict(reps=6, length=30, unit="s")),
    ("2.5 min", dict(length=150, unit="s")), ("4x1:30 / 0:20", dict(reps=4, length=90, unit="s", rest="0:20")),
    ("10x100 @1:50", dict(reps=10, length=100, rest="@1:50")), ("10x100 r15", dict(reps=10, length=100, rest="0:15")),
    ("10x100 RI 15", dict(reps=10, length=100, rest="0:15")), ("10x100 / 0:20", dict(reps=10, length=100, rest="0:20")),
    ("10x25 /none", dict(reps=10, length=25, rest="none")), ("100 CSS+5", dict(length=100, target="swim_endurance")),
    ("100 CSS-3", dict(length=100, target="swim_fast")), ("WU 400 easy", dict(length=400, type="Warm-up", target="swim_easy")),
    ("CD 200", dict(length=200, type="Cool-down")), ("Main 4x100", dict(reps=4, length=100, type="Main")),
    ("4x50 pull buoy", dict(reps=4, length=50, equipment="pull_buoy")), ("100 (count strokes)", dict(length=100, note="count strokes"))])
def test_lines_read_in_english(unit, text, want):
    ws = swim_ws(unit)
    got = one(ws, text)
    assert {"target": None, **got} == {"target": None, **want}, text


@pytest.mark.parametrize("text, want", [
    ("10x100 départ 1:50", dict(rest="@1:50")), ("10x100 dép. 1:50", dict(rest="@1:50")), ("10x100 repos 15 s", dict(rest="0:15")),
    ("10x100 sans repos", dict(rest="none")), ("10x100 dos", dict(stroke="back")), ("10x100 brasse", dict(stroke="breast")),
    ("10x100 papillon", dict(stroke="fly")), ("10x100 4 nages", dict(stroke="im")), ("10x100 au choix", dict(stroke="any")),
    ("10x100 battements avec planche", dict(drill="kick", equipment="kickboard")), ("10x100 éducatif", dict(drill="drill")),
    ("10x100 palmes", dict(equipment="fins")), ("10x100 plaquettes", dict(equipment="paddles")), ("10x100 tuba", dict(equipment="snorkel")),
    ("échauffement 10x100", dict(type="Warm-up")), ("retour au calme 10x100", dict(type="Cool-down"))])
@pytest.mark.parametrize("lang", ["fr", "en"])
def test_lines_read_in_french_whatever_the_apps_language(text, want, lang):
    got = one(swim_ws(), text, lang)
    assert (got["reps"], got["length"]) == (10, 100) and {k: got.get(k) for k in want} == want, got


def test_the_lang_only_names_new_zones():
    ws = swim_ws()
    ws.zones = [z for z in ws.zones if z.effort != "moderate"]
    row, = SWIM.read_lines("100 modéré", ws, lang="fr")
    assert not row["read"] and row["zone"].effort == "moderate" and "mod" in row["zone"].name.lower()


@pytest.mark.parametrize("text, words", [
    ("10x200 CSS / 20 s gizmo", ["gizmo"]), ("400 easy blah on 6:00", ["blah"]), ("gizmo", ["gizmo"]), ("10x100 / 20 s zzz qqq", ["zzz", "qqq"]),
    ("4x50 quick feet", ["quick", "feet"]), ("bla 400", ["bla"]), ("3x(4x50 zork + 100)", ["zork"]), ("400 easy + 200 plof", ["plof"])])
def test_an_unread_word_is_never_dropped(unit, text, words):
    """The line isn't added in part: it stays as it was typed, and the message names every word."""
    row = next(r for r in SWIM.read_lines(text, swim_ws(unit)) if not r["read"])
    assert row["blocks"] == [] and row["text"] in text
    said = " ".join(str(m) for m in row["messages"])
    assert all(w in said for w in words) or all(w in row["text"] for w in words)


def test_a_paste_gives_the_read_lines_and_the_rest_with_their_reason():
    ws = swim_ws("m")
    text = "Warm-up:\n400 easy\n\nMain set\n10x100 @ CSS on 2:00\n4x50 wobble\n200 yd\n3x(4x50 on 1:00 + 100 easy) / 1:00\nCD: 200"
    rows = SWIM.read_lines(text, ws)
    bad = [(r["text"], [m.code for m in r["messages"]]) for r in rows if not r["read"]]
    assert [b[0] for b in bad] == ["4x50 wobble", "200 yd"] and bad[1][1] == ["sport_swim.pool_in_metres"]
    blocks = [b for r in rows for b in r["blocks"]]
    assert [b.type for b in blocks] == ["Warm-up", "Main", None, "Cool-down"]
    assert blocks[2].kind == "repeat" and [b.type for b in blocks[2].blocks] == ["Main", "Main", "Rest"] and blocks[2].skip_last


def test_the_unit_typed_must_be_the_pools():
    for pool, other, code in (("m", "yd", "pool_in_metres"), ("yd", "m", "pool_in_yards")):
        ws = swim_ws(pool)
        assert one(ws, f"200 {pool}")["length"] == 200
        row, = SWIM.read_lines(f"200 {other}", ws)
        assert not row["read"] and [m.code for m in row["messages"]] == [f"sport_swim.{code}"]
        row, = SWIM.read_lines(f"200 {other}", ws, pool=M.Pool(25, other))                  # the workout's pool, not the profile's
        assert row["read"]


@pytest.mark.parametrize("text, code, zone", [
    ("100 CSS+7", "no_zone_slower", ("swim_css_plus_7", 7, None)), ("100 CSS-9", "no_zone_faster", ("swim_css_minus_9", -9, None)),
    ("4x100 @ 1:45/100", "pace_typed", None), ("100 CSS+90", "offset_range", None), ("3x(4x50 + 2x(25))", "round_in_round", None),
    ("3x(4x50 + 100", "bracket_open", None), ("easy", "no_length", None)])
def test_what_is_refused_says_why(text, code, zone):
    row, = SWIM.read_lines(text, swim_ws())
    assert not row["read"] and [m.code for m in row["messages"]] == [f"sport_swim.{code}"]
    got = row["zone"]
    assert (got is None) if zone is None else (got.key, got.css.offset_s, got.effort) == zone


# ----------------------------------------------------------------------------- 8 checks and warnings
def test_send_off_warnings_and_none_without_a_css(unit):
    ws = swim_ws(unit)
    swim = pace(ws.profile, 0, unit)
    short, tight, good = (f"{int(s) // 60}:{int(s) % 60:02d}" for s in (swim - 10, swim + 3, swim + 20))
    for on, code in ((short, "send_off_short_zone"), (tight, "send_off_tight"), (good, None)):
        ws.workouts.clear()
        workout(ws, f"4x100 CSS on {on}")
        assert codes(ws) == ([code] if code else []), on
    ws.workouts.clear()
    workout(ws, "4x100 CSS on 1:00")
    ws.profile.swim.css = None
    assert codes(ws) == ["no_css"]


def test_whole_lengths_are_checked_in_the_workouts_pool():
    ws = swim_ws("m")
    workout(ws, "110 easy")
    assert codes(ws) == ["not_whole_lengths"]
    ws.workouts[0].pool = M.Pool(55, "m")
    assert codes(ws) == []


@pytest.mark.parametrize("line, code", [
    (dict(length=0), "distance_value"), (dict(length=100, reps=0), "reps_value"), (dict(length=100, unit="km"), "unit_one_of"),
    (dict(unit="s"), "unit_alone"), (dict(length=100, stroke="doggy"), "one_of"), (dict(length=100, rest="soon"), "rest_value"),
    (dict(reps=3, rest="@1:00"), "send_off_on_lap"), (dict(length=11000, unit="s"), "time_value")])
def test_a_line_that_can_t_be_is_an_error(line, code):
    ws = swim_ws()
    workout(ws, blocks=[M.Block(id="b1", kind="swim", **line)])
    assert codes(ws, "error") == [code]


def test_what_a_swim_can_t_hold():
    ws = swim_ws()
    step = dict(kind="step", target="none")
    workout(ws, blocks=[M.Block(id="b1", ends="Time", time="5:00", type="Swim", **step), M.Block(id="b2", kind="swim", length=100)])
    assert codes(ws, "error") == ["step_is_rest"]
    ws.workouts.clear()
    inner = M.Block(id="b2", kind="repeat", reps=2, blocks=[M.Block(id="b3", kind="swim", length=50)])
    workout(ws, blocks=[M.Block(id="b1", kind="repeat", reps=2, blocks=[inner])])
    assert codes(ws, "error") == ["round_in_round"]
    ws.workouts.clear()
    workout(ws, "100", pool=M.Pool(5, "m"))
    assert codes(ws, "error") == ["pool_length"]
    ws.workouts.clear()
    workout(ws, "100", duration="0:30")
    assert codes(ws, "error") == ["pool_duration"]


def test_the_profile_is_checked():
    for kw, code in ((dict(css="0:40"), "css_range"), (dict(css="1:47", zone_mode="pace"), "zone_mode_one_of"),
                     (dict(css="1:47", pool=M.Pool(5, "m")), "pool_length"), (dict(css="1:47", pool=M.Pool(25, "ft")), "pool_unit")):
        ws = swim_ws()
        ws.profile.swim = M.ProfileSwim(**kw)
        assert code in codes(ws, "error"), kw


# ----------------------------------------------------------------------------- 9 on Garmin; open water
@pytest.fixture
def senv(make_env):
    """An app with run and swim ticked, a CSS and the six example swims."""
    env = empty_env(make_env, "swim")
    env.enable("swim")
    p = ok(env.get("/api/profile"))
    p["hr"]["max"] = 180
    ok(env.put("/api/profile", {**p, "swim": {"css": "1:47", "pool": {"length": 25, "unit": "m"}}}))
    ok(env.post("/api/exchange/import", {"file": starter(), "apply": True}))
    return env


def session(env, wo="wo_swim_css_10x100", date="2026-11-04", **kw):
    r = env.post("/api/calendar", {"id": "", "date": date, "sport": "swim", "workout": wo, "km": None, "overrides": {}, "removed": [],
                                   "added": [], "local_blocks": None, "strength": None, "note": None, "halfway": None, "week": None, **kw})
    assert r.status_code == 201, r.text
    return r.json()


def open_water(env, name="Lake loop", **kw):
    r = env.post("/api/workouts", {"id": "", "name": name, "sport": "swim", "type": "swim_open_water", "name_pattern": "", "blocks": [],
                                   "description": "Along the buoys", "fill_min_km": None, "halfway": False, "open_water": True,
                                   "duration": "0:45", **kw})
    assert r.status_code == 201, r.text
    return r.json()


def test_the_new_keys_are_schema_valid(unit):
    ws = swim_ws(unit)
    workout(ws, CHECK, pool=M.Pool(50, unit))
    ws.calendar = [entry(overrides={"b2": M.BlockOverride(reps=8, rest="@3:50", equipment="paddles")})]
    schema, text = load_schema(), M.dumps(ws)
    assert not Checker(schema).errors(schema, json.loads(text)) and M.dumps(M.load_workspace(json.loads(text))) == text


@pytest.mark.parametrize("pool", [{"length": 25, "unit": "m"}, {"length": 25, "unit": "yd"}], ids=["m", "yd"])
def test_a_swim_goes_to_garmin_once_and_again_when_it_changes(senv, pool):
    p = ok(senv.get("/api/profile"))
    ok(senv.put("/api/profile", {**p, "swim": {"css": "1:47", "pool": pool}}))
    session(senv)
    d, run = push(senv)
    assert d["counts"]["create"] == 1
    sent = [w for w in FakeGarmin.W.values()]
    assert len(sent) == 1 and sent[0]["poolLengthUnit"]["unitKey"] == {"m": "meter", "yd": "yard"}[pool["unit"]]
    assert sent[0]["workoutName"] == f"ALEX · CSS 10×100 · 1800 {pool['unit']}"
    again = dry(senv)
    assert (again["counts"]["create"], again["counts"]["delete"]) == (0, 0)
    p = ok(senv.get("/api/profile"))
    ok(senv.put("/api/profile", {**p, "swim": {"css": "1:45", "pool": pool}}))              # a new CSS: sent again
    assert dry(senv)["counts"]["update"] == 1


def test_a_days_change_is_made_on_the_line(senv):
    wo = ok(senv.get("/api/workouts/wo_swim_css_10x100"))
    main = next(b["id"] for b in wo["blocks"] if b.get("type") == "Main")
    session(senv, overrides={main: {"reps": 6, "rest": "@2:00"}})
    row = ok(senv.get("/api/calendar?resolved=true"))[0]
    assert "6×100 m CSS on 2:00" in row["lines"] and row["total"] == "1400 m" and row["pool"] == "25 m" and row["name"].endswith("1400 m")


def test_open_water_stays_in_the_app(senv):
    ow = open_water(senv)
    session(senv, wo=ow["id"])
    session(senv, date="2026-11-05")
    d = dry(senv)
    assert d["counts"]["create"] == 1 and d["counts"]["plan_only"] == 1 and not d.get("left_out")
    row = ok(senv.get("/api/calendar?resolved=true"))[0]
    assert row["name"] == "ALEX · Lake loop" and row["duration_s"] == 45 * 60 and "total" not in row
    assert ok(senv.get("/api/validate"))["errors"] == 0
    push(senv)
    assert len(FakeGarmin.W) == 1


def test_a_pushed_swim_turned_into_open_water_is_taken_off_the_watch(senv):
    wo = ok(senv.get("/api/workouts/wo_swim_css_10x100"))
    session(senv)
    push(senv)
    assert len(FakeGarmin.W) == 1
    ok(senv.put(f"/api/workouts/{wo['id']}", {**wo, "open_water": True, "duration": "0:40", "blocks": []}))
    assert dry(senv)["counts"]["delete"] == 1
    push(senv)
    assert len(FakeGarmin.W) == 0


def test_open_water_needs_a_duration_and_nothing_else():
    ws = swim_ws()
    workout(ws, blocks=[], open_water=True, name="Lake", name_pattern="")
    assert codes(ws, "error") == ["open_water_duration"]
    ws.workouts[0].duration = "0:45"
    assert codes(ws, "error") == []
    ws.workouts[0].pool, ws.workouts[0].blocks = M.Pool(25, "m"), read(ws, "100")
    assert sorted(codes(ws, "error")) == ["open_water_lines", "open_water_pool"]
    ws.workouts[0].duration = "12:00"
    assert "duration_range" in codes(ws, "error")


def test_a_zone_only_a_line_uses_can_t_be_deleted(senv):
    r = senv.delete("/api/zones/swim_fast")
    assert r.status_code in (409, 422) and ok(senv.get("/api/zones"))
    assert any(z["zone"]["key"] == "swim_fast" for z in ok(senv.get("/api/zones")))


def test_a_css_dated_in_the_plan_changes_the_days_after_it():
    ws = swim_ws()
    workout(ws, "Main: 10x100 CSS / 15 s")
    ws.profile.history = [M.ProfileChange(from_="2026-12-10", swim=M.ProfileChangeSwim(css="1:40"), applied=False)]
    before, after = (steps_of(built(ws, date=d)[1])[0]["workoutSteps"][0]["secondaryTargetValueOne"] for d in ("2026-12-09", "2026-12-10"))
    assert (before, after) == (0.9345794, 1.0)


# ----------------------------------------------------------------------------- 10 share files, the examples
def test_the_example_file_checks_and_fits_every_pool():
    report, _ = imported(X_ws(), starter())
    assert not [i for i in report["issues"]] and report["error_count"] == 0
    assert [w["name"] for w in report["preview"]["workouts"]] == ["Technique 1500", "Endurance 2000", "CSS 10×100", "CSS 8×200", "Speed 12×50",
                                                                   "CSS test"]
    for unit_ in ("m", "yd"):
        for length in (25, 50):
            ws = swim_ws(unit_, length=length)
            bundle, problems = X.parse_bundle(starter(), "swim")
            assert problems == [] and all(w.pool is None for w in bundle.workouts)
            ws.workouts = bundle.workouts
            assert codes(ws) == []
    lines = SWIM.event_lines(Engine(ws).resolve_day(entry(workout="wo_swim_css_test")))
    assert [s.split(" yd")[0] for s in lines] == ["400", "4×50", "400", "300", "200", "100"]


def X_ws():
    ws = swim_ws()
    ws.zones, ws.types = [], []
    return ws


def imported(ws, file):
    bundle, problems = X.parse_bundle(file, "swim")
    return X.preview_import(ws, bundle, None, dt.date(2026, 11, 1), random.Random(1), problems)


def exported(ws, *ids):
    return X.export_bundle(ws, (), ids, (), False, dt.datetime(2026, 11, 1))


def test_a_shared_swim_says_its_pool_and_loses_it_where_it_is_the_readers(unit):
    ws = swim_ws(unit)
    workout(ws, CHECK)
    file = exported(ws, "wo_swim")
    assert file["schema"] == 8 and file["workouts"][0]["pool"] == {"length": 25, "unit": unit}
    assert ws.workouts[0].pool is None and "css" not in json.dumps(file).replace('"css": {', "").replace("swim_css", "")
    other = "yd" if unit == "m" else "m"
    for reader, kept in ((unit, None), (other, {"length": 25, "unit": unit})):
        mine = swim_ws(reader)
        result, patches = imported(mine, file)
        got = next(p.after for p in patches if p.path[:2] == ("workouts", "wo_swim"))
        assert (got.get("pool") if isinstance(got, dict) else got.pool and M.to_dict(got.pool)) == kept
        row, = result["preview"]["workouts"]
        assert row["note"] == f"25 {unit} pool" and row["note_code"] == "sport_swim.pool_note"
        assert f"(25 {unit} pool)" in X.render_report(result, "a test")


def test_importing_your_own_export_changes_nothing(unit):
    ws = swim_ws(unit)
    workout(ws, CHECK)
    result, patches = imported(ws, exported(ws, "wo_swim"))
    assert not patches and all(i["status"] == "same" for i in result["items"]) if isinstance(result["items"], list) else not patches
    ws.workouts[0].pool = M.Pool(25, unit)                                                  # said by the workout itself: also the same
    assert not imported(ws, exported(ws, "wo_swim"))[1]


def test_open_water_is_shared_without_a_pool():
    ws = swim_ws()
    workout(ws, blocks=[], open_water=True, name="Lake", name_pattern="", duration="0:45", type="swim_open_water")
    file = exported(ws, "wo_swim")
    assert file["schema"] == 8 and "pool" not in file["workouts"][0]
    assert "note" not in imported(swim_ws(), file)[0]["preview"]["workouts"][0]


def test_two_swims_with_the_default_pattern_are_two_names():
    ws = X_ws()
    file = starter()
    assert imported(ws, file)[0]["warning_count"] == 0
    file["workouts"][3] = {**copy.deepcopy(file["workouts"][2]), "id": "wo_swim_same", "name": "The same"}
    assert imported(ws, file)[0]["warning_count"] == 2


# ----------------------------------------------------------------------------- 11 what the app says of the sport
def test_the_sports_list_and_the_fields(senv):
    swim = next(s for s in ok(senv.get("/api/sports"))["sports"] if s["sport"] == "swim")
    assert swim["block_kinds"] and swim["measures_distance"] is True and "km" not in swim.get("session_fields", [])


def test_the_builders_preview(senv, unit):
    p = ok(senv.get("/api/profile"))
    ok(senv.put("/api/profile", {**p, "swim": {"css": "1:47", "pool": {"length": 25, "unit": unit}}}))
    pv = ok(senv.post("/api/preview/workout", {"workout": "wo_swim_css_10x100"}))
    assert pv["total"] == {"unit": unit, "value": 1800, "text": f"1800 {unit}"} and pv["has_css"] is True
    assert pv["pool"] == {"length": 25, "unit": unit, "text": f"25 {unit}", "own": False}
    main = next(r for r in pv["rows"] if r["type"] == "Main")
    assert main["text"] == f"10×100 {unit} CSS / 15 s" and main["pace"]["text"] == f"{'1:47' if unit == 'm' else '1:38'} /100 {unit}"
    assert pv["watch"][0]["type"] == "Warm-up" and pv["estimate_sec"] > 1500


def test_read_lines_by_the_route(senv):
    r = ok(senv.post("/api/sports/swim/read-lines", {"text": "10x100 CSS on 1:50\n100 CSS+7", "pool": {"length": 25, "unit": "yd"}}))
    good, bad = r["lines"]
    assert good["blocks"][0]["target"] == "swim_css" and not bad["read"] and bad["zone"]["css"] == {"offset_s": 7}
    assert bad["messages_codes"][0]["code"] == "sport_swim.no_zone_slower"


# ----------------------------------------------------------------------------- 12 the AI
@pytest.fixture
def ai(tmp_path):
    pytest.importorskip("mcp")
    from alex.mcp_server import Planner
    from test_qol22_mcp import LiveApp, TODAY
    a = LiveApp(tmp_path)
    p = a.http("GET", "/api/profile").json()
    r = a.http("PUT", "/api/profile", {**p, "sports": ["run", "swim"], "swim": {"css": "1:47", "pool": {"length": 25, "unit": "yd"}}})
    assert r.status_code == 200, r.text
    r = a.http("POST", "/api/exchange/import", {"file": starter(), "apply": True})
    assert r.status_code == 200, r.text
    yield Planner(a.url, client="tests", today=lambda: TODAY)
    a.stop()


def test_the_ai_reads_swims_with_their_unit_and_no_km(ai):
    row = next(w for w in ai.list_workouts()["workouts"] if w["id"] == "wo_swim_css_10x100")
    assert row["total"] == "1800 yd" and row["pool"] == "25 yd" and "10×100 yd CSS / 15 s" in row["lines"]
    got = ai.get_workout("wo_swim_css_10x100")
    assert got["preview"]["total"] == "1800 yd" and got["preview"]["pool"] == "25 yd" and got["preview_at_km"] is None
    assert '"km"' not in json.dumps(got["preview"])
    assert "never convert" in ai.get_overview()["distances_in_tools"]
    css = ai.get_profile()["swim_css"]
    assert css["per_100_m"].startswith("1:47") and css["per_100_yd"].startswith("1:37.8")


def test_the_ai_writes_a_swim_and_sees_what_it_wrote(ai):
    wo = {"name": "Pyramid", "sport": "swim", "type": "swim_css", "name_pattern": "{main}{extras} · {dist}",
          "blocks": [{"kind": "swim", "type": "Warm-up", "length": 400}, {"kind": "swim", "type": "Main", "reps": 5, "length": 100, "target": "swim_css", "rest": "@1:20"}]}
    got = ai.preview_changes("A swim", [{"op": "save_workout", "workout": wo, "ref": "$p"},
                                        {"op": "add_session", "date": "2026-12-25", "workout": "$p"}])
    summary = json.dumps(got, ensure_ascii=False)
    assert "900 yd" in summary and "5×100 yd CSS on 1:20" in summary and "send_off_short" in summary
    applied = ai.apply_changes(got["preview_id"])
    assert applied and any(w["name"] == "Pyramid" for w in ai.list_workouts()["workouts"])
    day = next(e for e in ai.get_calendar("2026-12-25", "2026-12-25")["sessions"] if "CSS 5×100" in e["name"])
    assert day["total"] == "900 yd" and day["pool"] == "25 yd" and day.get("km") is None
    week, = ai.get_weeks("2026-12-21", "2026-12-27")["weeks"]
    row = next(s for s in week["sports"] if s["sport"] == "swim")
    assert row["total"]["text"] == "900 yd" and "km" not in row and "swim" not in week["per_sport"]


def test_the_ais_rules_say_not_to_convert():
    from alex import mcp_server as S
    assert "never convert" in S.INSTRUCTIONS and "Swims (swim)" in S.OPS_HELP


def test_a_planned_swim_pace_is_told_per_100_metres_not_per_km():
    """Planned against done: a swim's pace target keeps its own reading (tenths of a second per 100 m), for the screen."""
    ws = swim_ws()
    workout(ws, "10x200 CSS / 20s")
    record = planned_done.planned_vs_done(ws, entry(), dt.date(2026, 12, 1))
    paces = [s["target"] for s in record["planned"]["steps"] if s["target"]["by"].startswith("pace")]
    assert len(paces) == 10 and all(t == {"by": "pace_per_100", "low_s_per_100m": 107.0, "high_s_per_100m": 107.0} for t in paces), paces
