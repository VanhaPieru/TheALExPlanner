"""QoL-18 B0: dev/garmin_probe.py (docs/planned-vs-done.md) against the fake Garmin account (tests/fakes.py):
it prints field names, types and nesting, never a value; it flags id-like and position-like keys; it asks for the
details without a polyline and never calls a track or download call; it writes nothing without --out. Never Garmin."""
import datetime as dt
import importlib.util
import re
from pathlib import Path

import pytest

import fakes

ROOT = Path(__file__).resolve().parents[1]
PROBE = ROOT / "dev" / "garmin_probe.py"
TODAY = dt.date(2026, 11, 21)
FakeGarmin = fakes.install()


def _load():
    spec = importlib.util.spec_from_file_location("garmin_probe", PROBE)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


probe = _load()


@pytest.fixture(autouse=True)
def account():
    fakes.install()
    FakeGarmin.reset()
    FakeGarmin.add_activity("2026-11-17", 6.2, 33, activityName="Zéphyrie Running SECRET-TITLE",
                            deviceSerial="SN-0099887766", associatedWorkoutId=777000111, ownerFullName="Sam Q. Private")
    FakeGarmin.add_activity("2026-11-18", 21.1, 118, type="cycling", activityName="Ride to Fogville-PRIVATE")
    FakeGarmin.add_activity("2026-11-20", 13.2, 64, weather={
        "temp": 38, "relativeHumidity": 77, "latitude": -61.50123, "longitude": -123.56789,
        "weatherStationDTO": {"id": "STATION-XYZ-91", "name": "Station Privée 42"}})
    yield
    FakeGarmin.reset()


def run(capsys, *argv, client=True):
    code = probe.main(list(argv), client=FakeGarmin() if client else None, sleep=lambda s: None, today=TODAY)
    cap = capsys.readouterr()
    return code, cap.out, cap.err


def leaves(v):
    if isinstance(v, dict):
        for x in v.values():
            yield from leaves(x)
    elif isinstance(v, list):
        for x in v:
            yield from leaves(x)
    else:
        yield v


def every_answer(g):
    """Everything the fake can answer for these activities (the values the probe must never print)."""
    out = [g.get_activities(0, 50), g.get_activities_by_date("2000-01-01", "2100-01-01")]
    for aid in list(FakeGarmin.A):
        for _label, method, kw in probe.DETAIL_CALLS:
            out.append(getattr(g, method)(aid, **kw))
    return out


def names_in_descriptors(answers):
    """Channel and unit names of the details answers: names of data, printed on purpose."""
    names = set()
    for a in answers:
        if isinstance(a, dict):
            for d in a.get("metricDescriptors") or []:
                names.add(d["key"])
                names.add(d["unit"]["key"])
    return names


def test_the_probe_prints_names_and_types_never_a_value(capsys, tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    code, out, err = run(capsys)
    assert code == 0 and "Nothing was changed on Garmin." in out
    assert not list(tmp_path.iterdir()), "nothing is written without --out"
    # names, types and nesting
    for line in ("activityId: int", "activityName: str", "startTimeLocal: str", "lapDTOs: list[",
                 "activityDetailMetrics: list[", "metricDescriptors: list[6] of dict", "weatherStationDTO: dict",
                 "secsInZone: float", "deviceSerial: str"):
        assert line in out, line
    assert "channels (6): sumDuration (second), directHeartRate (bpm)" in out          # channel names: names of data
    assert re.search(r"samples: 2,000, about \d+\.\d s per sample", out) and "samples: 3,840" in out
    # never a value: every string and every distinctive number the fake can answer is absent
    FakeGarmin.CALLS.clear()
    answers = every_answer(FakeGarmin())
    allowed = names_in_descriptors(answers)
    checked = 0
    for v in leaves(answers):
        if isinstance(v, bool) or v is None:
            continue
        if isinstance(v, str):
            if len(v) >= 3 and v not in allowed:
                assert v not in out, f"a value reached the output: {v!r}"
                checked += 1
        elif isinstance(v, float) and v != int(v):
            assert str(v) not in out, f"a value reached the output: {v!r}"
            checked += 1
        elif abs(v) >= 100000:
            assert str(int(v)) not in out and f"{int(v):,}" not in out, f"a value reached the output: {v!r}"
            checked += 1
    assert checked > 100
    for secret in ("Zéphyrie", "SECRET", "Fogville", "Privée", "Sam Q.", "61.50123", "-123.56789", "61.5", "-123.5",
                   "777000111", "0099887766", "2026-11", "06:41", "running", "cycling", "Cloudy"):
        assert secret not in out, secret
    assert "Sam Q." not in err and "SECRET" not in err


def test_it_flags_link_and_position_keys_by_name_only(capsys):
    code, out, _err = run(capsys)
    assert code == 0
    ids = out.split("Keys that look like a workout / schedule / calendar / plan id")[1].split("Other keys")[0]
    assert "list[].associatedWorkoutId  (has a value)" in ids and "A2.summary.associatedWorkoutId  (has a value)" in ids
    assert "777000111" not in ids
    pos = out.split("Keys that look like a position")[1]
    for key in ("summary.summaryDTO.startLatitude", "weather.latitude", "laps.lapDTOs[].startLongitude",
                "list[].startLatitude", "geoPolylineDTO  (always empty)"):
        assert key in pos, key
    assert probe.link_like("workoutScheduleId") == "id" and probe.link_like("calendarItemId") == "id"
    assert probe.link_like("associatedWorkoutName") == "name" and probe.link_like("activityId") is None
    assert probe.position_like("startLatitude") and probe.position_like("geoPolylineDTO") and not probe.position_like("elapsedDuration")


def test_details_without_a_track_and_no_track_or_download_call(capsys):
    code, out, _err = run(capsys, "--count", "3", "--detail", "2")
    assert code == 0
    details = [kw for m, kw in FakeGarmin.ACTIVITY_CALLS if m == "get_activity_details"]
    assert details == [{"maxchart": 2000, "maxpoly": 0}, {"maxchart": 10000, "maxpoly": 0}] * 2
    assert "polyline: none" in out and "PRESENT" not in out
    picked = {m for m, _kw in FakeGarmin.ACTIVITY_CALLS}
    assert picked == {method for _l, method, _kw in probe.DETAIL_CALLS}
    assert "A1: activity #1 of the list (a run)" in out and "A2: activity #3 of the list (a run)" in out   # runs first
    src = PROBE.read_text(encoding="utf-8")
    for name in probe.NEVER + ("upload_", "delete_", "schedule_workout", "update_workout", "set_activity"):
        assert src.count(name) <= (1 if name in probe.NEVER else 0), name                     # only in NEVER itself


def test_out_writes_the_same_names_only(capsys, tmp_path):
    target = tmp_path / "probe.txt"
    code, out, err = run(capsys, "--detail", "1", "--out", str(target))
    assert code == 0 and target.is_file() and "names only" in err
    text = target.read_text(encoding="utf-8")
    assert text == out and "SECRET" not in text and "61.50123" not in text


def test_a_429_stops_at_once_and_keeps_what_was_read(capsys, tmp_path):
    FakeGarmin.fail_at("get_activity_weather", 1)
    target = tmp_path / "partial.txt"
    code, out, err = run(capsys, "--out", str(target))
    assert code == 1 and "too many requests" in err.lower()
    methods = [m for m, _kw in FakeGarmin.ACTIVITY_CALLS]
    assert methods[-1] == "get_activity_split_summaries" and "get_activity_hr_in_timezones" not in methods
    assert "A1.split_summaries" in out and "Nothing was changed" not in out
    assert target.read_text(encoding="utf-8") == out                    # what was read is kept


def test_one_failed_call_is_reported_by_kind_and_the_probe_goes_on(capsys):
    FakeGarmin.fail_at("get_activity_step_details", 1, kind="error")
    code, out, _err = run(capsys, "--detail", "1")
    assert code == 0 and "A1.step_details  (get_activity_step_details): RuntimeError (HTTP 500)" in out
    assert "fake failure" not in out and "A1.weather  (get_activity_weather)" in out


def test_without_an_athlete_it_stops_before_any_garmin_call(capsys):
    code, out, err = run(capsys, "--athlete", "Nobody", client=False)
    assert code == 2 and "No athlete 'Nobody'" in err and out == ""
    code, out, err = run(capsys, client=False)
    assert code == 1 and "No athlete on this PC yet" in err and out == ""
    assert not FakeGarmin.CALLS and not FakeGarmin.LOGINS


# ============================================================================= --type (WP17 M7 D0; the same step as T0)
# Made-up answers: nobody has seen a real one of the sets' values, a pool swim or a multisport activity. The names are the
# ones planned-vs-done.md#done-per-sport lists as read, the library's, or guesses; what is tested is what the probe says
# of them.
class TypedGarmin(FakeGarmin):
    SETS, SWIMS, SUMMARIES = {}, {}, {}

    def get_activity(self, activity_id):
        out = super().get_activity(activity_id)
        out.update(self.SUMMARIES.get(int(activity_id), {}))
        return out

    def get_activity_exercise_sets(self, activity_id):
        self._act("get_activity_exercise_sets", activity_id)
        return self.SETS[int(activity_id)]

    def get_activity_swim_details(self, activity_id, maxchart=2000, maxpoly=4000):
        self._act("get_activity_swim_details", activity_id, maxchart=maxchart, maxpoly=maxpoly)
        return self.SWIMS[int(activity_id)]


@pytest.fixture
def typed(capsys):
    for d in (TypedGarmin.SETS, TypedGarmin.SWIMS, TypedGarmin.SUMMARIES):
        d.clear()
    FakeGarmin.ACTIVITY_CALLS.clear()

    def go(*argv):
        code = probe.main(list(argv), client=TypedGarmin(), sleep=lambda s: None, today=TODAY)
        cap = capsys.readouterr()
        return code, cap.out, cap.err
    return go


def said(out, label="A1"):
    """The lines under "<label>, kinds and answers:"."""
    return [x.strip() for x in out.split(f"{label}, kinds and answers:\n")[1].split("\n\n")[0].splitlines()]


def calls():
    return [m for m, _kw in FakeGarmin.ACTIVITY_CALLS]


TYPE_METHODS = [m for _l, m, _kw in probe.TYPE_CALLS]


def sets_answer(weight, step=lambda k: k):
    active = lambda k: {"setType": "ACTIVE", "duration": 41.625, "repetitionCount": 13, "weight": weight, "wktStepIndex": step(k),   # noqa: E731
                        "startTime": "2026-11-19T17:31:07.0", "exercises": [{"category": "LUNGE", "probability": 71.875}]}
    rest = {"setType": "REST", "duration": 63.375, "repetitionCount": None, "weight": 0, "wktStepIndex": None}
    return {"exerciseSets": [active(0), rest, active(1), rest, active(1)]}


def test_type_strength_says_the_order_of_the_sets_and_grams_or_not(typed):
    aid = FakeGarmin.add_strength_activity("2026-11-19")
    TypedGarmin.SETS[aid] = sets_answer(20250.0)
    code, out, _err = typed("--type", "strength", "--count", "30")
    assert code == 0 and "A1: activity #2 of the list (type key strength_training)" in out and "A2" not in out
    assert calls() == TYPE_METHODS + ["get_activity_exercise_sets"]
    assert "repetitionCount: int | null" in out and "startTime: str" in out
    assert said(out) == ["step number and type of each row, A1.laps.lapDTOs[]: none ACTIVE",
                         "step number and type of each row, A1.exercise_sets.exerciseSets[]: "
                         "0 ACTIVE, none REST, 1 ACTIVE, none REST, 1 ACTIVE",
                         "weights of the sets (empty and 0 left out): all of them above 1000",
                         "the sets together last more than ten times the activity (times in thousandths): no",
                         "the sets are in the order of their start times: can't tell",
                         "ACTIVE sets without a rep counted (0 or empty): none"]
    for secret in ("20250", "41.625", "63.375", "LUNGE", "71.875", "17:31", "2026-11", str(aid)):
        assert secret not in out, secret
    TypedGarmin.SETS[aid] = sets_answer(20.25)
    assert "none of them above 1000" in typed("--type", "strength")[1]
    TypedGarmin.SETS[aid] = sets_answer(None)
    assert "no set has one" in typed("--type", "strength")[1]


def test_type_strength_says_the_unit_of_the_times_the_order_and_the_reps(typed):
    aid = FakeGarmin.add_strength_activity("2026-11-19")
    rows = [{"setType": kind, "duration": 700000.0, "repetitionCount": reps, "startTime": f"2026-11-19T17:3{k}:00.0"}
            for k, (kind, reps) in enumerate((("ACTIVE", 13), ("REST", None), ("ACTIVE", 0)))]
    TypedGarmin.SETS[aid] = {"exerciseSets": rows}
    code, out, _err = typed("--type", "strength", "--count", "30")
    assert code == 0 and said(out)[-3:] == [
        "the sets together last more than ten times the activity (times in thousandths): yes",
        "the sets are in the order of their start times: yes", "ACTIVE sets without a rep counted (0 or empty): some"]
    assert "700000" not in out and "17:3" not in out
    TypedGarmin.SETS[aid] = {"exerciseSets": rows[::-1]}
    assert "order of their start times: no" in typed("--type", "strength")[1]
    for odd in ({}, {"exerciseSets": None}, {"exerciseSets": [3, None]}, []):
        TypedGarmin.SETS[aid] = odd
        code, out, _err = typed("--type", "strength")
        assert code == 0 and "without a rep counted (0 or empty): no set of type ACTIVE" in out


def test_type_ride_takes_several_words_and_no_extra_call(typed):
    FakeGarmin.add_ride("2026-11-19", km=20, minutes=40, workout_id=990001112)
    code, out, _err = typed("--type", "cycling, biking", "--count", "30")
    assert code == 0 and "(type key road_biking)" in out                          # newer than the "cycling" of Nov 18
    assert calls() == TYPE_METHODS and "directPower (watt)" in out
    assert said(out) == ["step number and type of each row, A1.laps.lapDTOs[]: 0 ACTIVE"]
    assert "990001112" not in out and "polyline: none" in out


@pytest.mark.parametrize("pool, unit, distances, whole, read_as", [
    (25.0, "meter", [100.0, 0.0, 50.0], "all", "metres"),
    (25.0, "yard", [91.44, 0.0, 45.72], "all", "yards"),
    (2500.0, "centimeter", [100.0, 50.0], "all", "centimetres"),
    (25.0, "meter", [100.0, 60.0], "some", "metres"),
])
def test_type_swim_says_whether_the_laps_are_whole_pool_lengths(typed, pool, unit, distances, whole, read_as):
    laps = [{"distance": d, "duration": 97.625, "intensityType": "ACTIVE" if d else "REST", "wktStepIndex": k}
            for k, d in enumerate(distances)]
    aid = FakeGarmin.add_activity("2026-11-19", 1.0, 30, type="lap_swimming", laps=laps)
    TypedGarmin.SUMMARIES[aid] = {"summaryDTO": {"poolLength": pool, "unitOfPoolLength": {"unitKey": unit}}}
    TypedGarmin.SWIMS[aid] = {"lapDTOs": [dict(x, lengthDTOs=[{"distance": 25.0, "swimStroke": "DRILL"}]) for x in laps]}
    code, out, _err = typed("--type", "lap_swimming", "--count", "30")
    assert code == 0 and "(type key lap_swimming)" in out
    assert calls() == TYPE_METHODS + ["get_activity_swim_details"]
    assert FakeGarmin.ACTIVITY_CALLS[-1][1] == {"maxchart": 2000, "maxpoly": 0}                  # never the track
    assert "swimStroke: str" in out
    lines = said(out)
    assert lines[0].startswith("step number and type of each row, A1.laps.lapDTOs[]: 0 ACTIVE, 1 ")
    for path in ("A1.laps.lapDTOs[].distance", "A1.swim_details.lapDTOs[].distance"):
        assert f"whole numbers of pool lengths, {path} (0 left out): {whole} (the pool length read as {read_as})" in lines
    for secret in ("97.625", "91.44", "2500.0", "DRILL", "centimeter"):
        assert secret not in out, secret


def test_a_swim_without_a_pool_length_says_so(typed):
    aid = FakeGarmin.add_activity("2026-11-19", 1.0, 30, type="open_water_swimming")
    TypedGarmin.SWIMS[aid] = {}
    assert "pool length: no key names one" in said(typed("--type", "swimming")[1])


def multisport(listed=True, same_workout=True, longer=0):
    """A parent of type multi_sport and its three legs, the parent last (the newest of the list)."""
    legs = [FakeGarmin.add_activity("2026-11-19", 10, 20, type="road_biking"),
            FakeGarmin.add_activity("2026-11-19", 0.1, 1, type="transition_v2"),
            FakeGarmin.add_activity("2026-11-19", 3, 15, type="running")]
    parent = FakeGarmin.add_activity("2026-11-20", 13.1, 36 + longer, type="multi_sport", startTimeLocal="2026-11-20 09:00:00")
    TypedGarmin.SUMMARIES[parent] = {"isMultiSportParent": True, "metadataDTO": {"childIds": legs, "associatedWorkoutId": 880007771}}
    for i, leg in enumerate(legs):
        TypedGarmin.SUMMARIES[leg] = {"metadataDTO": {"associatedWorkoutId": 880007771 if same_workout else 770001110 + i}}
    if not listed:
        rows = TypedGarmin.get_activities

        def only_the_parent(self, *a, **kw):
            return [r for r in rows(self, *a, **kw) if r["activityId"] not in legs]
        return parent, legs, only_the_parent
    return parent, legs, None


def test_type_multi_sport_looks_at_each_leg(typed):
    parent, legs, _ = multisport()
    code, out, _err = typed("--type", "multi_sport", "--count", "30")
    assert code == 0 and "(type key multi_sport)" in out
    leg = [m for _l, m, _kw in probe.LEG_CALLS]
    assert calls() == TYPE_METHODS + leg * 3 and len(leg) == 3
    assert "A1.leg3.details_maxchart_2000  (get_activity_details)" in out
    assert said(out)[-5:] == ["legs the summary names: 3",
                              "type keys of the legs, in order: road_biking, transition_v2, running",
                              "the legs are rows of the list too: all",
                              "the legs' durations add up to the whole's, within 1 %: yes",
                              "a workout id on the whole: yes; on the legs: all; the same one: yes"]
    for secret in (parent, *legs, 880007771):
        assert str(secret) not in out, secret


def test_multi_sport_legs_that_are_not_in_the_list_and_do_not_add_up(typed, monkeypatch):
    _parent, _legs, only = multisport(listed=False, same_workout=False, longer=2)
    monkeypatch.setattr(TypedGarmin, "get_activities", only)
    lines = said(typed("--type", "multi_sport")[1])
    assert lines[-3:] == ["the legs are rows of the list too: none",
                          "the legs' durations add up to the whole's, within 1 %: no",
                          "a workout id on the whole: yes; on the legs: all; the same one: no"]


def test_a_multi_sport_activity_that_names_no_leg_says_so(typed):
    FakeGarmin.add_activity("2026-11-20", 13, 36, type="multi_sport", startTimeLocal="2026-11-20 09:00:00")
    out = typed("--type", "multi_sport")[1]
    assert 'legs the summary names: none (no list of ids under a key with "child")' in said(out)


def test_at_most_nine_legs_and_a_429_in_a_leg_stops(typed):
    parent, legs, _ = multisport()
    TypedGarmin.SUMMARIES[parent]["metadataDTO"]["childIds"] = legs + [
        FakeGarmin.add_activity("2026-11-01", 1, 5) for _ in range(9)]
    out = typed("--type", "multi_sport")[1]
    assert "legs the summary names: 12 (the first 9 looked at)" in said(out) and "A1.leg9.summary" in out
    assert "A1.leg10" not in out
    FakeGarmin.ACTIVITY_CALLS.clear()
    FakeGarmin.fail_at("get_activity_laps", 2)
    code, out, err = typed("--type", "multi_sport")
    assert code == 1 and "too many requests" in err.lower() and calls()[-1] == "get_activity"
    assert "Nothing was changed" not in out


def test_type_values_that_do_not_look_like_a_kind_are_not_printed(typed):
    aid = FakeGarmin.add_strength_activity("2026-11-19")
    TypedGarmin.SETS[aid] = {"exerciseSets": [{"setType": "Pat's PRIVATE set 7", "wktStepIndex": 123456789},
                                              {"setType": 5551234, "wktStepIndex": "SECRET"}]}
    FakeGarmin.A[aid]["row"]["activityType"]["typeKey"] = "strength PRIVATE 7"
    out = typed("--type", "strength")[1]
    assert "<not a step number> <not a type>, <not a step number> <not a type>" in out and "<not a type key>" in out
    for secret in ("PRIVATE", "123456789", "5551234", "SECRET"):
        assert secret not in out


def test_no_activity_of_the_type_a_bad_word_and_the_usual_probe_unchanged(typed):
    code, out, _err = typed("--type", "lap_swimming", "--count", "2")
    assert code == 0 and "No activity of that type among the 2 listed: try a higher --count" in out and calls() == []
    code, out, err = typed("--type", "SECRET title!")
    assert code == 2 and out == "" and "--type is a word" in err
    code, out, _err = typed()                                                       # without --type: as before
    assert code == 0 and "kinds and answers" not in out and "type key" not in out
    assert calls() == [m for _l, m, _kw in probe.DETAIL_CALLS] * 2
