"""The made-up season of the tests, and its reference output (tests/README.md#the-sample-season).

    python dev/sample_season.py                 writes tests/fixtures/workspace_sample.json
    python dev/sample_season.py --reference     writes tests/reference/ from that file, with the engine as it is now

The runner, the paces, the heart rates, the race results and the plans are invented. Nothing here comes from someone's training.
The season is written out below, week by week, so change it here and run the script: it writes the same bytes each time.
The days before "today" (``TODAY``, the tests' clock) are frozen, as the app would have done.

Make the reference again only on purpose, and read its difference before you commit it: it shows what changes on
everyone's watch.
"""
import datetime as dt
import hashlib
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
for p in (ROOT, ROOT / "tests"):
    if str(p) not in sys.path:
        sys.path.insert(0, str(p))

from alex import SCHEMA_VERSION  # noqa: E402
from alex import model as M  # noqa: E402
from alex.engine import Engine  # noqa: E402
from alex.freeze import snapshot  # noqa: E402

SAMPLE = ROOT / "tests" / "fixtures" / "workspace_sample.json"
NOW = dt.datetime(2026, 10, 22, 9, 30, 0)
TODAY = NOW.date()
WEEKDAYS = ("Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun")

PROFILE = {
    "name": "Sample Runner",
    "hr": {"max": 193, "rest": 62, "lthr": None},
    "run": {"paces": {"vo2": "5:08", "5k": "5:14", "lt": "5:38", "hmp": "5:47", "mp": "6:04", "easy": "7:02"},
            "race_results": [{"distance_km": 10, "time": "55:10", "date": "2026-09-13"}],
            "zone_mode": "pace"},
}


# ----------------------------------------------------------------------------- the library
def pace_zone(key, name, pace, margin):
    return {"key": key, "name": name, "sport": "run",
            "pace": {"centre": {"from_profile": pace}, "faster": {"s": margin}, "slower": {"s": margin}}}


def hr_cap(key, name, pct, assumed):
    return {"key": key, "name": name, "sport": "run", "mode": "hr", "assumed_pace": assumed,
            "hr": {"basis": "hrr", "low_pct": None, "high_pct": pct}}


def effort(key, name, assumed):
    return {"key": key, "name": name, "sport": "run", "assumed_pace": assumed}


ZONES = [
    effort("3k_effort", "3K effort", "4:58"), pace_zone("5k_pace", "5K pace", "5k", 4),
    pace_zone("easy_pace", "Easy pace", "easy", 12), hr_cap("end_cap", "End cap", 80, "6:48"),
    hr_cap("ga_cap", "GA cap", 76, "7:00"), effort("hill_effort", "Hill effort", "6:24"),
    effort("hill_sprint", "Hill sprint", "4:36"), pace_zone("hmp", "HMP", "hmp", 6), effort("jog", "Jog", "7:55"),
    pace_zone("lt_pace", "LT pace", "lt", 7), pace_zone("mp", "MP", "mp", 7), effort("race", "Race", "5:35"),
    hr_cap("rec_cap", "Rec cap", 71, "7:30"), effort("stride", "Stride", "4:42"), pace_zone("vo2_pace", "VO2 pace", "vo2", 6),
]


def type_(key, name, color, quality, zone=None, **kw):
    return {"key": key, "name": name, "sport": "run", "color": color, "quality": quality, "default_zone": zone, **kw}


TYPES = [
    type_("endurance", "Endurance", "#90CAF9", True, "end_cap"),
    type_("ga_speed", "GA + speed", "#D1C4E9", False),
    type_("general_aerobic", "General aerobic", "#E3F2FD", False, "ga_cap", speed_type="ga_speed"),
    type_("hill_repeats", "Hill repeats", "#BCAAA4", True, "ga_cap", main_kinds=["Hill repeats"]),
    type_("lactate_threshold", "Lactate threshold", "#FFCC80", True, "ga_cap", main_kinds=["Tempo"]),
    type_("long_run", "Long run", "#64B5F6", True, "end_cap"),
    type_("marathon_pace_run", "Marathon-pace run", "#AED581", True, "ga_cap", main_kinds=["Race pace"]),
    type_("medium_long_run", "Medium-long run", "#BBDEFB", True, "end_cap"),
    type_("progression_long_run", "Progression long run", "#80CBC4", True, "easy_pace", main_kinds=["Tempo"]),
    type_("race_pace_speed", "Race pace + speed", "#FFF176", True, "ga_cap", main_kinds=["Race pace"]),
    type_("race_time_trial", "Race / time trial", "#CE93D8", True, "ga_cap", main_kinds=["Race"]),
    type_("recovery", "Recovery", "#DCEDC8", False, "rec_cap", speed_type="recovery_speed"),
    type_("recovery_speed", "Recovery + speed", "#FFECB3", False),
    type_("vo2max", "VO2max", "#EF9A9A", True, "ga_cap", main_kinds=["VO2max"]),
]


def part(reps, length, unit, target, note, recovery=None):
    return {"reps": reps, "length": length, "unit": unit, "target": target, "note": note, "recovery": recovery}


def jog_pct(pct):
    return {"by": "% of rep", "pct": pct, "target": "jog", "note": "Easy jog"}


def jog_time(time):
    return {"by": "Time", "time": time, "target": "jog", "note": "Easy jog"}


def lap(km, note):
    return {"by": "Lap button", "lap_km": km, "note": note}


def pattern(id_, name, kind, segment, skip_last=False):
    """A set whose reps and length the workout or the day gives."""
    return {"id": id_, "name": name, "sport": "run", "kind": kind, "pattern": True, "sets": 1,
            "skip_last_recovery": skip_last, "segments": [segment]}


def fixed(id_, name, kind, segments, sets=1, **kw):
    return {"id": id_, "name": name, "sport": "run", "kind": kind, "pattern": False, "sets": sets,
            "skip_last_recovery": True, "segments": segments, **kw}


SETS = [
    pattern("set_5k_pace_reps", "5K pace reps", "Race pace",
            part(None, None, "m", "5k_pace", "{length} at 5K pace", jog_pct(80)), skip_last=True),
    pattern("set_hill_repeats", "Hill repeats", "Hill repeats",
            part(None, None, "s", "hill_effort", "{length} uphill, strong but even", lap(0.2, "Jog down, then press lap")),
            skip_last=True),
    pattern("set_hill_sprints", "Hill sprints", "Hill sprints",
            part(8, 10, "s", "hill_sprint", "Short hill sprint, almost flat out", lap(0.06, "Walk down, press lap when ready"))),
    pattern("set_hmp_block", "HMP block", "Race pace", part(None, None, "km", "hmp", "At half-marathon pace")),
    pattern("set_mp_block", "MP block", "Race pace", part(None, None, "km", "mp", "At marathon pace")),
    pattern("set_race", "Race", "Race", part(None, None, "km", "race", "Race: start calmly, finish strong")),
    pattern("set_strides", "Strides", "Strides",
            part(4, 100, "m", "stride", "Stride: quick and loose", {"by": "Distance", "km": 0.1, "target": "jog", "note": "Easy jog"})),
    fixed("set_t_10_10_5", "T 10+10+5", "Tempo",
          [part(2, 10, "min", "lt_pace", "Tempo: comfortably hard", jog_time("2:30")),
           part(1, 5, "min", "lt_pace", "Tempo: comfortably hard")]),
    fixed("set_t_16_8", "T 16+8", "Tempo",
          [part(1, 16, "min", "lt_pace", "Tempo: comfortably hard", jog_time("3:30")),
           part(1, 8, "min", "lt_pace", "Tempo: comfortably hard")]),
    pattern("set_tempo", "Tempo", "Tempo", part(None, None, "min", "lt_pace", "Tempo: comfortably hard", jog_pct(20)), skip_last=True),
    pattern("set_tempo_finish", "Tempo finish", "Tempo", part(None, None, "km", "lt_pace", "Finish at LT pace")),
    fixed("set_v_2x_1000_600_400", "V 2×(1000-600-400)", "VO2max",
          [part(1, 1000, "m", "vo2_pace", "1,000 m at 3K-5K pace", jog_time("2:45")),
           part(1, 600, "m", "vo2_pace", "600 m at 3K-5K pace", jog_time("1:45")),
           part(1, 400, "m", "vo2_pace", "400 m at 3K-5K pace", jog_time("1:45"))], sets=2),
    fixed("set_v_6x2_min_uphill", "V 6×2 min uphill", "VO2max",
          [part(6, 2, "min", "hill_effort", "2 min uphill, hard but even", lap(0.35, "Jog down, then press lap"))],
          name_override="6×2 min uphill"),
    pattern("set_vo2_reps", "VO2 reps", "VO2max", part(None, None, "m", "vo2_pace", "{length} at 3K-5K pace", jog_pct(75)), skip_last=True),
]


def fill(id_, type_name, target, note, share=1, **kw):
    return {"id": id_, "kind": "step", "type": type_name, "ends": "Fill", "share": share, "target": target, "note": note, **kw}


def dist(id_, type_name, km, target, note):
    return {"id": id_, "kind": "step", "type": type_name, "ends": "Distance", "km": km, "target": target, "note": note}


def main_set(id_, set_id, **params):
    return {"id": id_, "kind": "set", "set": set_id, "params": params, "main": True}


STRIDES_4 = {"sets": 1, "reps": 4, "length": 100, "unit": "m", "recovery_km": 0.1}
WARM_UP = fill("b1", "Warm-up", "ga_cap", "Start slowly")
COOL_DOWN = fill("b4", "Cool-down", "rec_cap", "Slow down gently")
STRIDES = {"id": "b2", "kind": "set", "set": "set_strides", "params": STRIDES_4}


def steady(target, note, ends_km=1):
    """A run of one pace: a short warm-up, the run (it fills the day's km), a short cool-down."""
    return [dist("b1", "Warm-up", ends_km, "ga_cap", "Start slowly"), fill("b2", "Run", target, note),
            dist("b5", "Cool-down", 1, "rec_cap", "Slow down gently")]


def workout(id_, name, type_key, name_pattern, description, blocks, **kw):
    return {"id": id_, "name": name, "sport": "run", "type": type_key, "name_pattern": name_pattern,
            "description": description, "blocks": blocks, **kw}


WORKOUTS = [
    workout("wo_end", "END", "endurance", "Endurance{extras} · {km} km", "Endurance run at a pace you can talk at.",
            steady("end_cap", "Steady, under the cap")),
    workout("wo_ga", "GA", "general_aerobic", "GA{extras} · {km} km", "Everyday run. Stay under the cap.",
            steady("ga_cap", "Easy and even, under the cap")),
    workout("wo_goal_m", "GOAL-M", "race_time_trial", "Goal {main} · {km} km", "The goal marathon. The start line is the warm-up.",
            [WARM_UP, main_set("b2", "set_race", length=42.2), fill("b3", "Cool-down", "rec_cap", "Slow down gently")],
            fill_min_km=0),
    workout("wo_hills", "HILLS", "hill_repeats", "Hills {main}{extras} · {km} km", "Uphill reps with an easy jog down.",
            [WARM_UP, main_set("b3", "set_hill_repeats", reps=7, length=60), COOL_DOWN]),
    workout("wo_long", "LONG", "long_run", "Long run{extras} · {km} km", "The long run of the week. Eat and drink on the way.",
            steady("end_cap", "Steady, under the cap", ends_km=2), halfway=True),
    workout("wo_mlr", "MLR", "medium_long_run", "Medium-long{extras} · {km} km", "A longer midweek run.",
            steady("end_cap", "Steady, under the cap", ends_km=2), halfway=True),
    workout("wo_mp", "MP", "marathon_pace_run", "MP run {main}{extras} · {km} km", "Easy, then marathon pace, then easy.",
            [WARM_UP, main_set("b3", "set_mp_block", length=10), COOL_DOWN]),
    workout("wo_prog", "PROG", "progression_long_run", "Progression{extras} · {km} km, last {main} @ LT",
            "A long run that gets quicker in stages.",
            [fill("b1", "Progression", "easy_pace", "A little quicker than the stage before", progress_to="lt_pace"),
             main_set("b2", "set_tempo_finish", length=4)]),
    workout("wo_race", "RACE", "race_time_trial", "Race {main}{extras} · {km} km", "Race day: warm up, race, cool down.",
            [WARM_UP, STRIDES, main_set("b3", "set_race", length=10), COOL_DOWN]),
    workout("wo_rec", "REC", "recovery", "Recovery{extras} · {km} km", "A short, slow run.",
            [fill("b1", "Run", "rec_cap", "Slow, under the cap")]),
    workout("wo_rp_speed", "RP-SPEED", "race_pace_speed", "Race pace + speed {main}{extras} · {km} km",
            "A few strides and a taste of race pace.",
            [fill("b1", "Warm-up", "ga_cap", "Start slowly", share=2), STRIDES,
             main_set("b3", "set_5k_pace_reps", length=1000), COOL_DOWN]),
    workout("wo_tempo", "TEMPO", "lactate_threshold", "Tempo {main}{extras} · {km} km", "Tempo at LT pace, the same from start to end.",
            [WARM_UP, main_set("b3", "set_tempo", length=18), COOL_DOWN]),
    workout("wo_tt_3k", "TT-3K", "race_time_trial", "3K time trial{extras} · {km} km", "3 km alone against the clock.",
            [WARM_UP, STRIDES, dist("b3", "Interval", 3, "3k_effort", "Even pace, then all you have left"), COOL_DOWN]),
    workout("wo_vo2", "VO2", "vo2max", "VO2 {main}{extras} · {km} km", "Hard reps at 3K-5K pace. The last as quick as the first.",
            [WARM_UP, STRIDES, main_set("b3", "set_vo2_reps", reps=5, length=1000), COOL_DOWN],
            fill_min_km=1),                     # so that it fits in the 10 km of the workout builder's preview
]
MAIN_BLOCK = {w["id"]: b["id"] for w in WORKOUTS for b in w["blocks"] if b.get("main")}
RUN_BLOCK = {"wo_rec": "b1"}                    # the block that strides come after; "b2" in the others


# ----------------------------------------------------------------------------- the days of a plan
def strides(reps=5, sets=1, length=100):
    p = {"sets": sets, "reps": reps, "length": length, "unit": "m", "recovery_km": 0.1}
    return ("set_strides", {**p, "between_sets": "3:00"} if sets > 1 else p)


SPRINTS = ("set_hill_sprints", {"sets": 1, "reps": 8, "length": 10, "unit": "s", "recovery_lap_km": 0.06})


def session(workout_id, km, *extras, main=None, set_id=None, strength=None, note=None, race=None):
    """One plan day. ``extras``: sets added after the run; ``main``: other numbers for the main set; ``set_id``: another
    main set."""
    day = {"workout": workout_id, "km": km, "strength": strength, "note": note, "race": race}
    if main or set_id:
        change = {"set": set_id or next(b["set"] for w in WORKOUTS if w["id"] == workout_id for b in w["blocks"] if b.get("main"))}
        day["overrides"] = {MAIN_BLOCK[workout_id]: {**change, "params": main} if main else change}
    if extras:
        after = RUN_BLOCK.get(workout_id, "b2")
        day["added"] = [{"after": after, "block": {"id": f"d{n}", "kind": "set", "set": s, "params": p}}
                        for n, (s, p) in enumerate(extras, 1)]
    return day


def maker(workout_id):
    return lambda km, *extras, **kw: session(workout_id, km, *extras, **kw)


rec, ga, end, long_, mlr, mp, prog, race, tempo, vo2, hills, rp_speed, tt_3k, goal_m = (
    maker(f"wo_{k}") for k in ("rec", "ga", "end", "long", "mlr", "mp", "prog", "race", "tempo", "vo2", "hills", "rp_speed",
                               "tt_3k", "goal_m"))

TUNE_UP = "A tune-up race: any distance near this one will do."

#: Each week: its label, its phase, its days.
BASE = [
    ("Base 1", "Base", dict(Mon=rec(4.5), Wed=rec(5.5, note="Back to a routine: keep it short."), Sat=ga(7))),
    ("Base 2", "Base", dict(Mon=rec(5, strength="A"), Wed=ga(6.5), Thu=rec(4.5, strength="A"), Sat=ga(9))),
    ("Base 3", "Base", dict(Mon=rec(5.5, strength="A"), Wed=ga(7.5, strides()), Thu=ga(6, strength="A"), Sat=ga(10.5))),
    ("Base 4", "Base", dict(Mon=rec(6, strength="A"), Wed=ga(8.5, SPRINTS, strides(), note="First hill sprints: hold back a little."),
                            Thu=ga(6.5, strength="A"), Sat=end(11.5))),
    ("10K 1", "10K block", dict(Mon=rec(6, strength="B"), Wed=vo2(10.5, main={"reps": 5, "length": 800}), Thu=ga(7, strength="B"),
                                Sat=end(13))),
    ("10K 2", "10K block", dict(Mon=ga(7.5, strides(), strength="B"), Wed=tempo(10.5, main={"reps": 3, "length": 7}),
                                Thu=rec(6.5, strength="B"), Sat=end(12))),
    ("10K race week", "10K block", dict(Mon=rec(6.5), Wed=rp_speed(8.5), Thu=rec(4, strides(4)),
                                        Sat=race(15, note="The 10K.", race="final"))),
    ("Winter 1", "Winter", dict(Wed=rec(5), Thu=rec(6), Sat=ga(9.5))),
    ("Winter 2", "Winter", dict(Mon=ga(7, strength="C"), Wed=ga(9, strides(4, sets=2)), Thu=rec(6, strength="C"), Sat=end(12.5))),
    ("Winter 3", "Winter", dict(Mon=rec(6, strength="C"), Wed=hills(9.5), Thu=ga(7.5, strength="C"), Sat=end(14.5))),
    ("Winter 4", "Winter", dict(Mon=rec(5.5, strength="Light", note="A quiet week: skip a run if the days are full."), Wed=ga(8),
                                Sat=ga(11))),
    ("Winter 5", "Winter", dict(Mon=ga(7.5, strength="C"), Wed=tempo(10, main={"reps": 2, "length": 11}), Thu=rec(6.5, strength="C"),
                                Sat=end(15.5))),
    ("Winter 6", "Winter", dict(Mon=rec(7, strength="C"), Wed=hills(10.5, main={"reps": 9, "length": 60}),
                                Thu=ga(8, strides(), strength="C"), Sat=tt_3k(11, note="See where you are, then look at the paces."))),
    ("Winter 7", "Winter", dict(Mon=ga(8, strength="C"), Wed=vo2(11.5, set_id="set_v_6x2_min_uphill"), Thu=rec(7, strength="C"),
                                Sat=end(16))),
    ("Winter 8", "Winter", dict(Mon=rec(6), Wed=ga(8.5, strides(), strength="C", note="Lighter week before the half plan."),
                                Sat=end(12))),
]
HALF = [
    ("Half 1", None, dict(Mon=rec(6.5), Wed=tempo(11, set_id="set_t_10_10_5"), Fri=ga(8.5, strides(8)), Sun=end(14.5))),
    ("Half 2", None, dict(Mon=rec(7), Wed=ga(10.5, strides(5, sets=2)), Fri=tempo(11.5, set_id="set_t_16_8"), Sun=end(15))),
    ("Half 3", None, dict(Mon=rec(6.5), Wed=vo2(12, main={"reps": 6, "length": 800}), Fri=ga(9), Sun=end(17))),
    ("Half 4", None, dict(Mon=ga(8.5, strides()), Wed=tempo(12.5, main={"reps": 2, "length": 15}), Fri=rec(7), Sun=prog(16.5))),
    ("Half 5 (easy)", None, dict(Wed=ga(9.5), Fri=ga(8), Sun=ga(13))),
    ("Half 6", None, dict(Mon=rec(6), Wed=ga(10.5, strides()), Fri=rec(4.5, strides(4)),
                          Sat=race(11, main={"length": 5}, note=TUNE_UP, race="tune_up"), Sun=end(14.5))),
    ("Half 7", None, dict(Mon=rec(7), Wed=tempo(13, main={"length": 32}), Fri=ga(10), Sun=end(19.5))),
    ("Half 8", None, dict(Mon=ga(9, SPRINTS, strides()), Wed=vo2(13.5, set_id="set_v_2x_1000_600_400"), Fri=rec(7.5),
                          Sun=prog(18.5, main={"length": 6}))),
    ("Half 9", None, dict(Mon=rec(6.5), Wed=ga(11), Fri=rec(5.5, strides(4)), Sat=race(15.5, note=TUNE_UP, race="tune_up"),
                          Sun=end(15))),
    ("Half 10", None, dict(Mon=rec(6), Wed=vo2(12.5), Fri=ga(8.5, strides(4, sets=2, length=120)), Sun=end(15.5))),
    ("Half race week", None, dict(Mon=rec(5.5), Wed=rp_speed(9.5, set_id="set_hmp_block", main={"length": 2.5}), Fri=rec(5.5),
                                  Sat=rec(4, strides(4)), Sun=race(25, main={"length": 21.1}, note="The half marathon.", race="final"))),
    ("Half recovery", None, dict(Mon=rec(4), Wed=rec(6), Fri=rec(7.5), Sun=ga(11))),
    ("Half to marathon", None, dict(Mon=rec(6), Wed=ga(9, strides()), Fri=ga(10), Sun=end(13.5))),
]
MARATHON = [
    ("Marathon 1", None, dict(Mon=rec(6.5), Tue=tempo(11.5), Thu=ga(11), Sun=mlr(17.5))),
    ("Marathon 2", None, dict(Mon=rec(7), Tue=ga(10.5, SPRINTS, strides()), Thu=ga(12), Sun=mp(18))),
    ("Marathon 3", None, dict(Mon=rec(7), Tue=vo2(12.5, main={"reps": 6, "length": 800}), Thu=mlr(15.5), Sun=long_(21.5))),
    ("Marathon 4", None, dict(Mon=rec(6), Tue=ga(9.5, strides(8)), Thu=ga(11.5), Sun=mlr(16.5))),
    ("Marathon 5", None, dict(Mon=rec(7.5), Tue=tempo(13.5, main={"reps": 2, "length": 15}), Thu=mlr(16.5), Sun=long_(24))),
    ("Marathon 6", None, dict(Mon=rec(7), Tue=ga(11, strides(5, sets=2)), Thu=mlr(17.5), Sat=rec(6), Sun=mp(21, main={"length": 14}))),
    ("Marathon 7", None, dict(Mon=rec(8), Tue=vo2(13.5), Thu=mlr(17), Sat=ga(9, strides()), Sun=long_(26.5))),
    ("Marathon 8", None, dict(Mon=rec(6.5), Tue=ga(10), Thu=ga(12.5), Sun=mlr(18.5))),
    ("Marathon 9", None, dict(Mon=rec(7.5), Tue=tempo(14.5, main={"length": 34}), Thu=mlr(17), Sat=rec(6), Sun=long_(28.5))),
    ("Marathon 10", None, dict(Mon=rec(7), Tue=vo2(11.5, main={"reps": 7, "length": 500}), Thu=rec(8, strides()),
                               Sat=race(15, note=TUNE_UP, race="tune_up"), Sun=long_(23.5))),
    ("Marathon 11", None, dict(Mon=rec(8), Tue=ga(12), Thu=mlr(18.5), Sat=rec(6.5), Sun=mp(24.5, main={"length": 18}))),
    ("Marathon 12", None, dict(Mon=rec(7), Tue=tempo(15, main={"reps": 3, "length": 12}), Thu=mlr(16.5), Sat=ga(9.5, strides()),
                               Sun=long_(30.5))),
    ("Marathon 13", None, dict(Mon=rec(6.5), Tue=vo2(12, main={"reps": 5, "length": 700}), Thu=rec(8.5, strides()),
                               Sat=race(21, main={"length": 15}, note=TUNE_UP, race="tune_up"), Sun=long_(21.5))),
    ("Marathon 14", None, dict(Mon=rec(7), Tue=ga(11.5, SPRINTS, strides()), Thu=mlr(15.5), Sat=rec(5.5), Sun=long_(22))),
    ("Marathon 15", None, dict(Mon=rec(6), Tue=vo2(11, main={"reps": 4, "length": 1000}), Thu=ga(9, strides()), Sun=mlr(16.5))),
    ("Marathon race week", None, dict(Mon=rec(6.5), Tue=mp(8.5, main={"length": 2.5}, note="Try the race shoes and the race breakfast."),
                                      Fri=rec(5.5, strides()), Sat=rec(4), Sun=goal_m(42.2, note="The marathon.", race="final"))),
]

#: (plan id, name, phase, weeks, the date of its race)
PLANS = [("plan_base", "Base and 10K", "Base", BASE, "2026-11-28"),
         ("plan_half_11w", "Half in 11 weeks", "Half plan", HALF, "2027-04-11"),
         ("plan_marathon_16w", "Marathon in 16 weeks", "Marathon plan", MARATHON, "2027-08-15")]

STRENGTH = [
    {"key": "A", "phase": "Learn", "when": "Base weeks", "how_often": "Twice a week, 15 min",
     "exercises": "Squat 2x12\nGlute bridge 2x12\nCalf raise 2x12\nPlank 2x40 sec", "notes": "No weights yet."},
    {"key": "B", "phase": "Load", "when": "10K block", "how_often": "Twice a week, 20 min",
     "exercises": "Goblet squat 3x10\nLunge 3x10/leg\nCalf raise 3x15\nPlank 3x40 sec", "notes": "A light weight. Not in race week."},
    {"key": "C", "phase": "Keep", "when": "Winter", "how_often": "Twice a week, 25 min",
     "exercises": "Goblet squat 3x8\nDeadlift 3x8\nLunge 3x8/leg\nCalf raise 3x10", "notes": "A heavier weight, fewer reps."},
    {"key": "Light", "phase": "Quiet week", "when": "Holidays", "how_often": "Once", "exercises": "Phase A again, one round.", "notes": None},
    {"key": "note", "phase": None, "when": None, "how_often": None, "exercises": None, "notes": "Stop two weeks before a goal race."},
]


# ----------------------------------------------------------------------------- the workspace
def opaque(prefix, *what):
    """An id that says nothing, always the same for the same day."""
    return prefix + hashlib.sha1(" ".join(map(str, what)).encode("utf-8")).hexdigest()[:8]


def monday_of_week_1(weeks, race_date):
    race_week = next(n for n, (_, _, days) in enumerate(weeks) for d in days.values() if d["race"] == "final")
    day = dt.date.fromisoformat(race_date)
    return day - dt.timedelta(days=day.weekday(), weeks=race_week)


def given(d):
    return {k: v for k, v in d.items() if v is not None}


def season():
    """The workspace as a dict, before the past days freeze."""
    plans, calendar, instances = [], [], []
    for plan_id, name, phase, weeks, race_date in PLANS:
        inst = opaque("pi_", plan_id)
        monday = monday_of_week_1(weeks, race_date)
        plan = {"id": plan_id, "name": name, "sport": "run", "weeks": len(weeks), "anchor": "race", "days": [],
                "week_labels": [w[0] for w in weeks], "phase": phase, "notes": None}
        if any(w[1] for w in weeks):
            plan["week_phases"] = [w[1] for w in weeks]
        for n, (label, week_phase, days) in enumerate(weeks, 1):
            for wd in sorted(days, key=WEEKDAYS.index):
                pid, d = opaque("pd_", plan_id, n, wd), given(days[wd])
                plan["days"].append({"id": pid, "week": n, "weekday": wd, **d})
                d.pop("race", None)
                calendar.append({"id": opaque("c_", plan_id, n, wd), "sport": "run", **d, "week": label, "phase": week_phase or phase,
                                 "date": (monday + dt.timedelta(weeks=n - 1, days=WEEKDAYS.index(wd))).isoformat(),
                                 "from_plan": {"instance": inst, "plan": plan_id, "day": pid, "week": n, "weekday": wd}})
        plans.append(plan)
        instances.append({"id": inst, "plan": plan_id, "anchor_date": race_date, "anchor": "race", "day_shift": 0,
                          "applied": TODAY.isoformat()})
    return {"schema": SCHEMA_VERSION, "settings": {"workspace_name": "Sample season 2026-27"}, "profile": PROFILE, "zones": ZONES,
            "types": TYPES, "sets": SETS, "workouts": WORKOUTS, "plans": plans, "calendar": calendar, "calendar_weeks": [],
            "plan_instances": sorted(instances, key=lambda i: i["id"]), "strength_phases": STRENGTH}


def sample_text():
    """The bytes of ``workspace_sample.json``."""
    ws = M.load_workspace(season())
    engine = Engine(ws)
    for entry in ws.calendar:
        if entry.date < TODAY.isoformat():
            snap = snapshot(engine, entry, NOW)
            entry.frozen, entry.frozen_snapshot = True, snap
    return M.dumps(ws).encode("utf-8")


def main(argv):
    if argv == ["--reference"]:
        import golden_lib as G
        ws, _, _ = M.parse_workspace(SAMPLE.read_bytes())
        G.REFERENCE.mkdir(exist_ok=True)
        for name, content in G.outputs(ws).items():
            (G.REFERENCE / name).write_bytes(content)
        print(f"Wrote {G.REFERENCE}. Read the difference before you commit it.")
    elif not argv:
        SAMPLE.write_bytes(sample_text())
        print(f"Wrote {SAMPLE}")
    else:
        print(__doc__)
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
