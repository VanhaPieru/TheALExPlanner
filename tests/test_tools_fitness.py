"""Max HR log and race-time predictor, the pure part (docs/planned-vs-done.md#fitness-tools;
``alex/sports/run_fitness.py``).

Synthetic series only (no activity of anyone's): 1 s samples built here.

Reference values:
- Daniels' VDOT table (J. Daniels, *Daniels' Running Formula*, "VDOT values associated with times raced over popular
  distances"; the equations of Daniels & Gilbert 1979, *Oxygen Power*): VDOT 40 = 5K 24:08, 10K 50:03, half 1:50:59,
  marathon 3:49:45; VDOT 50 = 5K 19:57, 10K 41:21, half 1:31:35, marathon 3:10:49. The equations meet the table within
  3 s at 5K and 10K; the table's half and marathon are a few seconds slower (within 0.1 %).
- Riegel (1981, *American Scientist* 69: 285-290): T2 = T1 × (D2/D1)^1.06; by hand, 50:00 over 10K -> 5K
  3000 × 0.5^1.06 = 1438.9 s = 23:59, half 1:50:19, marathon 3:50:01 (planned-vs-done.md#race-time-predictor).
- Cameron: a(d) = 13.49681 − 0.000030363 d + 835.7114 / d^0.7905; by hand, 50:00 over 10K -> 5K 24:00, half 1:50:14,
  marathon 3:54:16 (planned-vs-done.md#race-time-predictor).
"""
import math

import pytest

from alex.sports import run_fitness as F
from alex.sports.run import race_seconds


def hms(text):
    parts = [int(x) for x in text.split(":")]
    s = 0
    for p in parts:
        s = s * 60 + p
    return s


# ============================================================================= synthetic series
def series(n, *, hr=150, speed=3.0, cadence=170, t0=0, dt=1.0, gaps=()):
    """``n`` samples, ``dt`` s apart; ``hr``, ``speed`` and ``cadence`` are numbers or functions of the sample index.
    ``gaps``: sample indexes after which the clock jumps (a pause): ``{i: seconds}``."""
    def val(v, i):
        return v(i) if callable(v) else v
    t, d, h, s, c = [], [], [], [], []
    clock, dist = float(t0), 0.0
    gaps = dict(gaps)
    for i in range(n):
        if i:
            step = dt + gaps.get(i - 1, 0)
            clock += step
            dist += val(speed, i) * (dt if (i - 1) not in gaps else dt)   # no distance while paused
        t.append(clock)
        d.append(round(dist, 2))
        h.append(val(hr, i))
        s.append(val(speed, i))
        c.append(val(cadence, i))
    return {"t": t, "dist_m": d, "hr": h, "speed": s, "cadence": c}


# ============================================================================= 1. formulas
@pytest.mark.parametrize("v, d, table", [
    (40, 5, "24:08"), (40, 10, "50:03"), (50, 5, "19:57"), (50, 10, "41:21"),
])
def test_daniels_matches_the_published_table_within_3_s(v, d, table):
    from alex.sports.run_paces import equivalent_seconds
    assert abs(equivalent_seconds(v, d) - hms(table)) <= 3


@pytest.mark.parametrize("v, d, table", [
    (40, 21.0975, "1:50:59"), (40, 42.195, "3:49:45"), (50, 21.0975, "1:31:35"), (50, 42.195, "3:10:49"),
])
def test_daniels_matches_the_published_table_within_a_tenth_of_a_percent_at_the_long_distances(v, d, table):
    from alex.sports.run_paces import equivalent_seconds
    assert abs(equivalent_seconds(v, d) - hms(table)) <= 0.001 * hms(table)


def test_a_table_time_gives_its_vdot_back():
    from alex.sports.run_paces import vdot
    assert abs(vdot(5, hms("19:57")) - 50) < 0.1 and abs(vdot(10, hms("50:03")) - 40) < 0.1


def test_riegel_and_cameron_against_hand_values():
    t = hms("50:00")
    assert F.fmt_time(F.riegel_seconds(10, t, 5)) == "23:59"
    assert F.fmt_time(F.riegel_seconds(10, t, 21.0975)) == "1:50:19"
    assert F.fmt_time(F.riegel_seconds(10, t, 42.195)) == "3:50:01"
    assert abs(F.riegel_seconds(10, t, 5) - 3000 * 0.5 ** 1.06) < 1e-6
    assert abs(F.riegel_seconds(5, 1200, 10, 1.08) - 1200 * 2 ** 1.08) < 1e-6
    a = lambda d: 13.49681 - 0.000030363 * d + 835.7114 / d ** 0.7905      # noqa: E731
    assert abs(F.cameron_seconds(10, t, 5) - t * 0.5 * a(10000) / a(5000)) < 1e-6
    assert abs(F.cameron_seconds(10, t, 5) - hms("24:00")) <= 1
    assert abs(F.cameron_seconds(10, t, 42.195) - hms("3:54:16")) <= 1
    assert abs(F.cameron_seconds(10, t, 21.0975) - hms("1:50:14")) <= 1


def test_the_predictions_from_a_10k():
    """planned-vs-done.md#race-time-predictor: a 10K in 50:00: 5K Riegel 23:59, Cameron 24:00, Daniels 24:06; half
    1:50:19 / 1:50:14 / 1:50:52; marathon 3:50:01 / 3:54:16 / 3:49:34."""
    p = F.predict(10, hms("50:00"))
    assert set(p) == {"mile", "3k", "5k", "10k", "half", "marathon"}
    assert p["10k"]["own"] and p["10k"]["daniels"] == hms("50:00") and p["10k"]["low"] == p["10k"]["high"]
    for key, (rie, cam, dan) in {"5k": ("23:59", "24:00", "24:06"), "half": ("1:50:19", "1:50:14", "1:50:52"),
                                 "marathon": ("3:50:01", "3:54:16", "3:49:34")}.items():
        assert abs(p[key]["riegel"] - hms(rie)) <= 1, key
        assert abs(p[key]["cameron"] - hms(cam)) <= 1.5, key
        assert abs(p[key]["daniels"] - hms(dan)) <= 1, key
    assert p["5k"]["daniels"] < hms("24:07")


def test_the_goal_column_is_the_same_vdot_at_every_distance():
    """planned-vs-done.md#race-time-predictor: a 23:00 5K needs a 3K in about 13:22."""
    g = F.goal_table(5, hms("23:00"))
    assert F.fmt_time(g["times"]["3k"]) == "13:22" and g["times"]["5k"] == hms("23:00")
    assert abs(g["vdot"] - 42.3) < 0.1
    from alex.sports.run_paces import vdot
    for key, sec in g["times"].items():
        assert abs(vdot(F.TARGETS[key], sec) - vdot(5, hms("23:00"))) < 0.05, key


def test_fmt_time():
    assert (F.fmt_time(59.6), F.fmt_time(1438.9), F.fmt_time(6619), F.fmt_time(3600)) == ("1:00", "23:59", "1:50:19",
                                                                                          "1:00:00")
    assert race_seconds(F.fmt_time(6619)) == 6619


# ============================================================================= 2. best segments
def test_best_segments_on_a_steady_run_are_exact():
    s = series(1801, speed=4.0)                                   # 4 m/s for 30 min = 7.2 km
    got = F.best_segments(s, {"1k": 1.0, "5k": 5.0, "10k": 10.0})
    assert set(got) == {"1k", "5k"}                                # none longer than the run
    assert got["1k"]["seconds"] == 250 and got["5k"]["seconds"] == 1250
    assert got["5k"]["avg_hr"] == 150


def test_best_segments_find_the_fast_part_of_a_negative_split():
    s = series(2401, speed=lambda i: 3.0 if i <= 1200 else 5.0)   # 20 min at 3 m/s, then 20 min at 5 m/s
    got = F.best_segments(s, {"3k": 3.0, "5k": 5.0})
    assert got["3k"]["seconds"] == 600 and got["3k"]["start_s"] >= 1200
    # the 5K: the 6 km run at 5 m/s holds it: 1000 s
    assert got["5k"]["seconds"] == 1000


def test_best_segments_count_a_pause_as_time():
    s = series(1001, speed=5.0, gaps={500: 60})                   # a 60 s stop half-way (no distance meanwhile)
    got = F.best_segments(s, {"1k": 1.0, "3k": 3.0})
    assert got["1k"]["seconds"] == 200                            # either half alone
    assert got["3k"]["seconds"] == 660                            # 3 km = 600 s running + the 60 s stop


def test_best_segments_cross_a_gps_gap_in_a_straight_line_and_skip_missing_samples():
    s = series(1201, speed=4.0)
    for i in range(300, 330):                                     # 30 samples with no distance (GPS lost)
        s["dist_m"][i] = None
    s["t"][700] = None
    got = F.best_segments(s, {"1k": 1.0, "3k": 3.0})
    assert got["1k"]["seconds"] == pytest.approx(250, abs=0.01) and got["3k"]["seconds"] == pytest.approx(750, abs=0.01)


def test_a_gps_jump_is_dropped_before_the_best_segments():
    """Review m3: a 400 m GPS jump in one second (a tunnel, a city) would make a "best 1K" of 150 s at 4 m/s."""
    s = series(1201, speed=4.0)
    s["dist_m"] = [d + (400.0 if i >= 600 else 0.0) for i, d in enumerate(s["dist_m"])]
    got = F.best_segments(s, {"1k": 1.0, "3k": 3.0})                # the jump's second drops its 4 m run too
    assert got["1k"]["seconds"] == pytest.approx(250, abs=0.01) and got["3k"]["seconds"] == pytest.approx(751, abs=0.01)
    assert F._track(s)[-1][1] == pytest.approx(4796, abs=0.01)    # the jump is not distance run
    sprint = series(200, speed=lambda i: 9.5 if i > 100 else 4.0)  # a fast sprint (9.5 m/s) stays
    assert F._track(sprint)[-1][1] == pytest.approx(100 * 4.0 + 99 * 9.5, abs=0.01)


def test_best_segments_need_a_distance_series():
    assert F.best_segments({"t": [0, 1, 2], "hr": [1, 2, 3]}, {"1k": 1.0}) == {}
    assert F.best_segments({}, {"1k": 1.0}) == {}
    assert F.best_segments(series(100, speed=4.0), {"1k": 1.0}) == {}  # 396 m: too short


# ============================================================================= 3. held peak and the spike rules
def test_held_peak_is_the_highest_hr_held_5_s():
    hr = [150] * 100 + [180, 181, 182, 183, 184, 185, 186] + [150] * 50    # 186 for one sample, 182+ held 5 s
    s = series(len(hr), hr=lambda i: hr[i])
    h = F.held_peak(s)
    assert h["bpm"] == 182 and h["t"] == 102
    assert F.held_peak(s, seconds=1)["bpm"] == 186
    assert F.raw_peak(s)["bpm"] == 186


def test_held_peak_needs_5_s_of_hr():
    assert F.held_peak(series(4, hr=170)) is None
    assert F.held_peak({}) is None
    assert F.held_peak({"t": [0, 1, 2], "hr": [None, None, None]}) is None
    s = series(20, hr=lambda i: None if i == 10 else 170)
    assert F.held_peak(s)["bpm"] == 170                           # a missing value breaks a window, not the run


def test_held_peak_with_sparse_samples_counts_each_until_the_next():
    s = {"t": [0, 2, 4, 6, 8], "hr": [170, 175, 175, 175, 160]}   # 175 from t=2 to t=8: 6 s
    assert F.held_peak(s)["bpm"] == 175


def plateau(dt, n_s=1200, at=600, hold_s=12, top=190, base=175):
    """A run sampled every ``dt`` s: HR ``base``, a ``top`` plateau of ``hold_s`` real seconds at ``at`` s."""
    t = [float(x) for x in range(0, n_s, dt)]
    hr = [top if at <= x < at + hold_s else base for x in t]
    return {"t": t, "hr": hr, "speed": [4.0] * len(t), "cadence": [180] * len(t), "dist_m": [x * 4 for x in t]}


@pytest.mark.parametrize("dt", [1, 2, 3, 4, 5])
def test_held_peak_on_4_to_5_s_sampling_holds_a_plateau_as_1_s_does(dt):
    """Review R4: Smart recording samples every few seconds; a 190 plateau held 12 s is 190 at every rate (a 4-s gap
    used to count 1 s: held 175, flag short)."""
    s = plateau(dt)
    r = F.max_hr_reading(s, 190, profile_max=186, easy_s_per_km=330, context="race")
    assert (r["held_peak"], r["flag"], r["value"]) == (190, None, 190)


@pytest.mark.parametrize("dt", [4, 5, 8])
def test_one_sparse_sample_is_still_short(dt):
    """Review R4: ``short`` stays meaningful on sparse data: one sample alone is never "held" (MIN_HELD_SAMPLES)."""
    s = plateau(dt, hold_s=1)
    assert F.held_peak(s)["bpm"] == 175
    assert flag(s, 190, context="race") == "short"


def test_a_gap_over_10_s_counts_10_s():
    s = {"t": [0, 1, 31, 32, 33], "hr": [150, 180, 180, 150, 150]}   # 180 from 1 to 32 (a 30-s gap counts 10 s)
    assert F.held_peak(s)["bpm"] == 180
    assert F.held_peak({"t": [0, 1, 31], "hr": [150, 180, 150]})["bpm"] == 150   # one sample alone is not held


def test_a_long_run_thinned_to_10000_points_is_not_short_because_of_the_index_max():
    """Review R4: a 5-h run read with 10 000 points (Garmin thins the series: one point every 1.8 s) loses the 1-s
    spike the index's own max (191) still has; the held peak is compared with the series' own peak, not the index's."""
    n, total = 10000, 5 * 3600
    t = [round(i * total / n, 1) for i in range(n)]
    hr = [160 + min(24, max(0, (x - 16940) * 0.4)) if x < 17030 else 160 for x in t]   # a 60-s climb, 184 held 30 s
    hr = [round(v) for v in hr]
    s = {"t": t, "hr": hr, "speed": [3.0] * n, "cadence": [176] * n, "dist_m": [x * 3 for x in t]}
    assert F.is_sparse(s) and F.median_gap(s) == pytest.approx(1.8)
    r = F.max_hr_reading(s, 191, profile_max=186, easy_s_per_km=330, context="race")
    assert (r["max_hr"], r["held_peak"], r["flag"], r["value"]) == (191, 184, None, 184)
    one_hz = ramp_run(top=180)                                         # 1 Hz: the index max above the series is short
    assert not F.is_sparse(one_hz) and flag(one_hz, 190, context="race") == "short"


def flag(s, max_hr=None, profile_max=186, easy=330, context="easy"):
    f = F.spike_flag(s, max_hr, profile_max=profile_max, easy_s_per_km=easy, context=context)
    return f["code"] if f else None


def ramp_run(n=1800, peak_at=1700, top=184, base=140, speed=3.6):
    """A hard finish: HR climbs 1 bpm every 3 s up to ``top`` at ``peak_at``, holds 20 s, eases off."""
    def hr(i):
        if i < peak_at - (top - base) * 3:
            return base
        if i <= peak_at:
            return top - (peak_at - i) // 3
        if i <= peak_at + 20:
            return top
        return top - 10
    return series(n, hr=hr, speed=speed, cadence=176)


def test_a_real_finishing_kick_is_not_flagged():
    s = ramp_run()
    assert flag(s, 184) is None
    r = F.max_hr_reading(s, 184, profile_max=186, easy_s_per_km=330, context="race")
    assert (r["held_peak"], r["max_hr"], r["clean"], r["value"], r["flag"]) == (184, 184, True, 184, None)


def test_an_early_jump_without_a_speed_change_is_a_jump():
    hr = lambda i: 120 if i < 200 else 150 if i < 203 else 178 if i < 230 else 135     # noqa: E731
    s = series(1800, hr=hr, speed=2.8, cadence=168)
    f = F.spike_flag(s, 178, profile_max=186, easy_s_per_km=330, context="easy")
    assert f["code"] == "jump" and f["text"] == "Jumped 58 bpm in 4 s" and f["text"].code == "fitness.flag_jump"
    assert f["text"].params == {"bpm": 58, "seconds": 4}


def test_a_jump_with_a_matching_speed_rise_is_not_a_jump():
    hr = lambda i: 150 if i < 1500 else 172                                              # noqa: E731
    s = series(1800, hr=hr, speed=lambda i: 3.0 if i < 1500 else 5.5, cadence=lambda i: 165 if i < 1500 else 185)
    assert flag(s, 172, context="hard") is None


def test_a_short_spike_is_short_and_its_held_peak_is_offered():
    hr = lambda i: 192 if i == 900 else 175 if 800 <= i < 1000 else 150                 # noqa: E731
    hr2 = lambda i: hr(i) if i != 899 else 185                                           # noqa: E731
    s = series(1800, hr=hr2, speed=4.0)
    f = F.spike_flag(s, 192, profile_max=186, easy_s_per_km=330, context="hard")
    assert f["code"] == "short" and f["text"] == "Peak held under 5 s"
    r = F.max_hr_reading(s, 192, profile_max=186, easy_s_per_km=330, context="hard")
    assert (r["max_hr"], r["held_peak"], r["clean"], r["value"]) == (192, 175, False, 175)


def test_garmins_own_max_above_the_series_counts_as_the_raw_max():
    s = ramp_run(top=180)
    assert flag(s, 180, context="race") is None
    assert flag(s, 190, context="race") == "short"


def test_a_cadence_lock_is_flagged():
    """A slow climb to 170, then the reading sits on the step rate (± 1) for ten minutes and peaks with it."""
    def cad(i):
        return 172 if 1200 <= i <= 1210 else 170 + (i % 2)

    def hr(i):
        if i < 480:
            return 140
        if i < 600:
            return 140 + (i - 480) // 4
        return cad(i)
    s = series(1300, hr=hr, speed=3.0, cadence=cad)
    assert flag(s, 172, context="easy") == "cadence"
    honest = series(1300, hr=lambda i: hr(i) if i < 600 else 165 + (i >= 1200) * 7, speed=3.0, cadence=cad)
    assert flag(honest, 172, context="easy") is None
    # Review R5: Garmin's raw running cadence is per foot (~85): the same lock in that unit is flagged too.
    per_foot = series(1300, hr=hr, speed=3.0, cadence=lambda i: cad(i) / 2)
    assert flag(per_foot, 172, context="easy") == "cadence"
    honest_per_foot = series(1300, hr=honest["hr"].__getitem__, speed=3.0, cadence=lambda i: cad(i) / 2)
    assert flag(honest_per_foot, 172, context="easy") is None


def test_cadence_per_foot_is_doubled_only_when_the_run_median_says_so():
    rows = [(float(i), 150.0, 3.0, 85.0) for i in range(60)] + [(60.0 + i, 150.0, 0.5, 40.0) for i in range(100)]
    assert {r[3] for r in F.steps_a_minute(rows)} == {170.0, 80.0}     # median while running (85), standing ignored
    spm = [(float(i), 150.0, 3.0, 172.0) for i in range(60)] + [(60.0, 150.0, 3.0, None)]
    assert F.steps_a_minute(spm) == spm                                # already steps a minute: unchanged
    at = lambda c: [(float(i), 150.0, 3.0, c) for i in range(60)]     # noqa: E731
    assert F.steps_a_minute(at(119.0))[0][3] == 238.0 and F.steps_a_minute(at(120.0))[0][3] == 120.0


def test_an_early_peak_in_an_easy_start_is_flagged():
    hr = lambda i: 150 + i // 8 if i < 240 else 180 if i < 300 else 140                  # noqa: E731
    s = series(1800, hr=hr, speed=2.5, cadence=lambda i: 160)                            # 6:40/km, slower than 5:30
    assert flag(s, 180, easy=330, context="easy") == "early"
    assert flag(s, 180, easy=None, context="easy") is None        # no easy pace in the profile: not checked
    fast = series(1800, hr=hr, speed=4.5, cadence=lambda i: 182)
    assert flag(fast, 180, easy=330, context="easy") is None      # a fast start is real effort


def test_far_above_the_max_on_an_easy_run():
    s = ramp_run(top=196)
    assert flag(s, 196, profile_max=186, context="easy") == "above"
    assert flag(s, 196, profile_max=186, context="race") is None
    assert flag(ramp_run(top=194), 194, profile_max=186, context="easy") == "above"      # 8 above
    assert flag(ramp_run(top=193), 193, profile_max=186, context="easy") is None         # 7 above


def test_a_new_max_inside_an_easy_run_is_offered_with_a_check_note():
    """Review m4: a max test done inside an unlinked, mostly easy run (a 3-min uphill rep) over a stale profile max is
    flagged ``above`` but still offered on its row, with a text that says to check it; the headline stays clean only."""
    r = F.max_hr_reading(ramp_run(top=196), 196, profile_max=186, easy_s_per_km=330, context="easy")
    assert (r["flag"], r["clean"], r["value"]) == ("above", False, 196)
    assert r["flag_text"].code == "fitness.flag_above" and "check it" in r["flag_text"]
    assert F.headline([dict(r, id=1, date="2026-12-01")], 186)["offer"] is None
    spike = F.max_hr_reading(ramp_run(top=196), 196, profile_max=186, easy_s_per_km=330, context="easy", mark="spike")
    assert spike["value"] is None
    nodetail = F.max_hr_reading(None, 196, profile_max=186, easy_s_per_km=330, context="easy")
    assert (nodetail["flag"], nodetail["value"]) == ("above", None)                     # no series: nothing to offer


def test_without_a_series_only_above_is_checked():
    assert flag({}, 196, profile_max=186, context="easy") == "above"
    f = F.spike_flag({}, 180, profile_max=186, easy_s_per_km=330, context="easy")
    assert f["code"] == "no_detail" and f["text"] == "No detail: not checked"
    r = F.max_hr_reading(None, 180, profile_max=186, easy_s_per_km=330, context="race")
    assert (r["detail"], r["held_peak"], r["max_hr"], r["clean"], r["value"]) == (False, None, 180, False, None)


def test_marks_override_the_flags():
    hr = lambda i: 120 if i < 200 else 178 if i < 230 else 135                           # noqa: E731
    s = series(600, hr=hr, speed=2.8)
    jump = F.max_hr_reading(s, 178, profile_max=186, easy_s_per_km=330, context="easy")
    assert jump["flag"] == "jump" and not jump["clean"] and jump["value"] is None
    real = F.max_hr_reading(s, 178, profile_max=186, easy_s_per_km=330, context="easy", mark="real")
    assert real["flag"] == "jump" and real["clean"] and real["value"] == 178 and real["mark"] == "real"
    clean = F.max_hr_reading(ramp_run(), 184, profile_max=186, easy_s_per_km=330, context="race", mark="spike")
    assert not clean["clean"] and clean["value"] is None


def test_the_context_of_a_run():
    assert F.context_of(event_type="race", race_link=False, quality=False, avg_hr=120, profile_max=186) == "race"
    assert F.context_of(event_type="training", race_link=True, quality=False, avg_hr=None, profile_max=None) == "race"
    assert F.context_of(event_type=None, race_link=False, quality=True, avg_hr=120, profile_max=186) == "hard"
    assert F.context_of(event_type=None, race_link=False, quality=False, avg_hr=164, profile_max=186) == "hard"
    assert F.context_of(event_type=None, race_link=False, quality=False, avg_hr=163, profile_max=186) == "easy"


def test_the_headline_is_the_best_clean_held_peak_and_never_lower():
    rows = [
        {"id": 1, "date": "2026-12-13", "clean": True, "detail": True, "held_peak": 189, "max_hr": 190},
        {"id": 2, "date": "2026-12-01", "clean": False, "detail": True, "held_peak": 175, "max_hr": 199},
        {"id": 3, "date": "2026-10-02", "clean": False, "detail": False, "held_peak": None, "max_hr": 193},
    ]
    h = F.headline(rows, 186)
    assert h["best"]["id"] == 1 and h["offer"] == 189 and h["close"] is True and h["below_by"] is None
    assert h["unchecked"]["id"] == 3                               # "193 on Oct 2: no detail, not checked"
    low = F.headline([dict(rows[0], held_peak=179)], 186)
    assert low["offer"] is None and low["close"] is False and low["below_by"] == 7
    near = F.headline([dict(rows[0], held_peak=184)], 186)
    assert near["offer"] is None and near["close"] is True
    same = F.headline([dict(rows[0], held_peak=186)], 186)
    assert same["offer"] is None                                   # equal is not higher
    assert F.headline([], 186) == {"best": None, "unchecked": None, "offer": None, "close": False, "below_by": None}
    assert F.headline(rows[:1], None)["offer"] == 189              # no max yet: the reading is offered


# ============================================================================= 4. efforts
PROFILE = dict(profile_max=186, lthr=170, pace_10k=290.0)


def run_with_effort(warm=900, effort_s=720, effort_speed=3000 / 720, hr_effort=178, cool=600):
    """Warm-up at 3 m/s, a 3K effort (default 12:00), a cool-down: one activity's series."""
    n = warm + effort_s + cool + 1

    def speed(i):
        return effort_speed if warm < i <= warm + effort_s else 3.0

    def hr(i):
        return hr_effort if warm < i <= warm + effort_s else 140
    return series(n, speed=speed, hr=hr)


def activity(s, **kw):
    d = dict(id=11, date="2026-12-06", distance_m=s["dist_m"][-1] if s else 0, duration_s=s["t"][-1] if s else 0,
             avg_hr=150, is_race=False, race_km=None, series=s, laps=[])
    d.update(kw)
    return d


def test_a_race_by_event_type_is_its_fastest_race_distance_stretch():
    s = run_with_effort(warm=600, effort_s=1380, effort_speed=5000 / 1380, hr_effort=182, cool=300)
    eff = F.activity_efforts(activity(s, is_race=True), **PROFILE)
    race = [e for e in eff if e["kind"] == "race"]
    assert len(race) == 1 and race[0]["distance_key"] == "5k" and race[0]["time"] == "23:00"
    assert race[0]["avg_hr"] == 182 and race[0]["vdot"] == pytest.approx(42.3, abs=0.1)
    assert not any(e["distance_key"] == "5k" and e["kind"] == "segment" for e in eff)   # the race wins the dedupe


def test_a_race_by_plan_link_uses_the_planned_distance():
    s = run_with_effort(warm=600, effort_s=720, hr_effort=180)          # 1.8 + 3 + 1.8 km: 6.6 km
    eff = F.activity_efforts(activity(s, is_race=True, race_km=3.0), **PROFILE)
    race = [e for e in eff if e["kind"] == "race"]
    assert race[0]["distance_key"] == "3k" and race[0]["time"] == "12:00" and race[0]["whole"] is False


def test_a_race_without_a_series_is_the_whole_activity_only_at_a_standard_distance():
    eff = F.activity_efforts(activity(None, is_race=True, distance_m=5050, duration_s=1400, avg_hr=181), **PROFILE)
    assert [(e["kind"], e["distance_key"], e["seconds"], e["whole"]) for e in eff] == [("race", "5k", 1400, True)]
    assert F.activity_efforts(activity(None, is_race=True, distance_m=6500, duration_s=1900), **PROFILE) == []


@pytest.mark.parametrize("planned", [10.0, None])
def test_a_race_the_watch_under_measures_is_its_race_distance_and_finish_time(planned):
    """Review R1: a 10K the GPS measured as 9.85 km is a 10K in its finish time (no 10 000 m stretch in the series)."""
    s = series(2401, speed=9850 / 2400, hr=175)
    eff = F.activity_efforts(activity(s, is_race=True, race_km=planned, distance_m=9850, duration_s=2400, avg_hr=175),
                             profile_max=190, lthr=170, pace_10k=250)
    race = [e for e in eff if e["kind"] == "race"]
    assert [(e["distance_key"], e["distance_km"], e["time"], e["whole"], e["avg_hr"]) for e in race] == [
        ("10k", 10.0, "40:00", True, 175)]


@pytest.mark.parametrize("planned", [5.0, None])
def test_a_race_the_watch_over_measures_is_not_predicted_too_fast(planned):
    """Review R2: a 23:00 5K measured as 5.10 km is 23:00 over 5 km, not its fastest 5.000 km of GPS distance."""
    s = series(1381, speed=5100 / 1380, hr=180)
    eff = F.activity_efforts(activity(s, is_race=True, race_km=planned, distance_m=5100, duration_s=1380, avg_hr=180),
                             **PROFILE)
    race = [e for e in eff if e["kind"] == "race"]
    assert [(e["distance_key"], e["time"], e["whole"]) for e in race] == [("5k", "23:00", True)]
    assert race[0]["vdot"] == pytest.approx(42.3, abs=0.1)
    assert F.nearest_standard(5.26) is None and F.nearest_standard(4.76) == ("5k", 5.0)    # within 5 %, not 6 %


def test_a_race_shorter_than_its_distance_gives_no_race_effort():
    s = series(1201, speed=4.0, hr=180)                          # 4.8 km for a planned 10K: the watch stopped early
    eff = F.activity_efforts(activity(s, is_race=True, race_km=10.0), **PROFILE)
    assert not [e for e in eff if e["kind"] == "race"]


def test_a_time_trial_inside_a_run_is_found_when_the_hr_says_it_was_hard():
    s = run_with_effort()
    eff = F.activity_efforts(activity(s), **PROFILE)
    by = {e["distance_key"]: e for e in eff}
    assert by["3k"]["kind"] == "segment" and by["3k"]["time"] == "12:00" and by["3k"]["avg_hr"] == 178
    assert "5k" not in by                                         # the best 5K holds warm-up: avg HR too low
    laps = [{"distance": 1800.0, "duration": 600.0, "averageHR": 140.0},
            {"distance": 3000.0, "duration": 720.0, "averageHR": 178.0},
            {"distance": 1800.0, "duration": 600.0, "averageHR": 140.0}]
    s2 = run_with_effort(warm=600, cool=600)
    tt = {e["distance_key"]: e for e in F.activity_efforts(activity(s2, laps=laps), **PROFILE)}
    assert tt["3k"]["kind"] == "time_trial"                       # its own watch lap: a time trial


def test_an_easy_run_gives_no_effort():
    s = run_with_effort(effort_speed=3.0, hr_effort=140)
    assert F.activity_efforts(activity(s), **PROFILE) == []
    hard_but_slow = run_with_effort(effort_speed=3.0, hr_effort=178)         # HR high, 5:33/km: slower than 10K pace +5 %
    assert F.activity_efforts(activity(hard_but_slow), **PROFILE) == []
    assert F.activity_efforts(activity(run_with_effort()), profile_max=None, lthr=None, pace_10k=None) == []


def test_lthr_alone_or_the_max_alone_lets_a_segment_count():
    s = run_with_effort(hr_effort=171)                             # under 90 % of 186 (167.4)? no: above; use 166
    s2 = run_with_effort(hr_effort=166)
    assert F.activity_efforts(activity(s2), profile_max=186, lthr=165, pace_10k=None)
    assert not F.activity_efforts(activity(s2), profile_max=186, lthr=None, pace_10k=None)
    assert F.activity_efforts(activity(s), profile_max=None, lthr=170, pace_10k=None)


def test_laps_count_when_there_is_no_series():
    laps = [{"distance": 1000.0, "duration": 300.0, "averageHR": 140.0},
            {"distance": 3010.0, "duration": 725.0, "averageHR": 179.0},
            {"distance": 1000.0, "duration": 230.0, "averageHR": 175.0},
            {"distance": 1000.0, "duration": 330.0, "averageHR": 150.0}]
    eff = F.activity_efforts(activity(None, laps=laps, distance_m=6010, duration_s=1585), **PROFILE)
    assert [(e["kind"], e["distance_key"], e["lap"]) for e in eff] == [("time_trial", "3k", 1), ("lap", "1k", 2)]
    assert eff[0]["seconds"] == pytest.approx(725 * 3 / 3.01, abs=0.1)


TT_LAPS = [{"distance": 1800.0, "duration": 600.0, "averageHR": 140.0},
           {"distance": 3000.0, "duration": 720.0, "averageHR": 178.0},
           {"distance": 1800.0, "duration": 600.0, "averageHR": 140.0}]


@pytest.mark.parametrize("imperial", [False, True])
def test_a_3k_time_trial_is_a_time_trial_in_both_unit_systems(imperial):
    """Review m1: in imperial the 3 km watch lap used to be looked for among the 1 / 2 mi laps only: a segment."""
    s = run_with_effort(warm=600, cool=600)
    by = {e["distance_key"]: e for e in F.activity_efforts(activity(s, laps=TT_LAPS), imperial=imperial, **PROFILE)}
    assert by["3k"]["kind"] == "time_trial"
    no_series = F.activity_efforts(activity(None, laps=TT_LAPS, distance_m=6600, duration_s=1920), imperial=imperial,
                                   **PROFILE)
    assert [(e["kind"], e["distance_key"]) for e in no_series] == [("time_trial", "3k")]


def test_a_pause_before_the_time_trial_keeps_its_lap_match():
    """Review m2: a 3-min stop in the warm-up (auto-pause): the series' ``t`` is elapsed time, the laps' ``duration`` is
    timer time; the lap's start is the sum of the previous laps' ``elapsedDuration``."""
    warm, eff_s = 600, 720
    s = series(warm + eff_s + 601, speed=lambda i: 3000 / 720 if warm < i <= warm + eff_s else 3.0,
               hr=lambda i: 178 if warm < i <= warm + eff_s else 140, gaps={300: 180})
    laps = [dict(TT_LAPS[0], elapsedDuration=780.0), dict(TT_LAPS[1], elapsedDuration=720.0),
            dict(TT_LAPS[2], elapsedDuration=600.0)]
    by = {e["distance_key"]: e for e in F.activity_efforts(activity(s, laps=laps), **PROFILE)}
    assert by["3k"]["kind"] == "time_trial" and by["3k"]["time"] == "12:00"
    timer_only = [{k: v for k, v in lp.items() if k != "elapsedDuration"} for lp in laps]
    by = {e["distance_key"]: e for e in F.activity_efforts(activity(s, laps=timer_only), **PROFILE)}
    assert by["3k"]["kind"] == "segment"                           # the timer sums miss the 3 min: no match


def test_typed_races_and_the_dedupe():
    typed = F.typed_efforts([{"distance_km": 5, "time": "23:00", "date": "2026-12-13"},
                             {"distance_km": 10, "time": "50:00", "date": "2026-08-30"},
                             {"distance_km": 0, "time": "1:00"}, {"distance_km": 3, "time": "soon"}], race_seconds)
    assert [(e["id"], e["kind"], e["distance_key"]) for e in typed] == [("typed:0", "typed", "5k"),
                                                                         ("typed:1", "typed", "10k")]
    read = F.activity_efforts(activity(None, is_race=True, distance_m=5040, duration_s=1385, date="2026-12-13"),
                              **PROFILE)
    both = F.dedupe(typed + read)
    assert [e["id"] for e in both] == ["typed:0", "typed:1"]      # the typed 5K of Dec 13 wins over the read one


def test_the_default_effort():
    e = lambda k, d, v, date: {"kind": k, "distance_key": d, "vdot": v, "date": date}   # noqa: E731
    recent = "2026-10-24"
    pool = [e("race", "5k", 42, "2026-12-01"), e("segment", "3k", 45, "2026-12-05"), e("typed", "10k", 41, "2026-08-30")]
    assert F.default_effort(pool, recent)["distance_key"] == "5k"                         # a race of the 8 weeks
    assert F.default_effort(pool[1:], recent)["distance_key"] == "10k"                    # R3: never a segment
    assert F.default_effort([pool[2], e("typed", "half", 40, None)], recent)["distance_key"] == "10k"  # newest race
    assert F.default_effort([e("segment", "3k", 45, "2026-01-05")], recent) is None
    assert F.default_effort([e("segment", "3k", 45, "2026-12-05"), e("lap", "1k", 46, "2026-12-06")], recent) is None
    tt = e("time_trial", "3k", 43, "2026-12-06")
    assert F.default_effort(pool[1:] + [tt], recent)["distance_key"] == "3k"              # a time trial counts
    assert F.default_effort(pool + [tt], recent)["kind"] == "time_trial"                  # the highest VDOT of both


def test_a_tempo_run_is_listed_but_never_the_default_effort():
    """Review R3: a VDOT-50 runner's 20 min at T pace (4:15/km, HR at the LTHR) passes the HR rule; its best 3K (12:45,
    VDOT 44.6) would predict a 5K of 21:57 instead of 19:56. It stays in the list, not the default."""
    from alex.sports.run_paces import equivalent_seconds
    s = series(2400, speed=lambda i: 1000 / 255 if 600 <= i < 1800 else 1000 / 330,
               hr=lambda i: 168 if 600 <= i < 1800 else 140)
    prof = dict(profile_max=188, lthr=167, pace_10k=equivalent_seconds(50, 10) / 10)
    eff = F.activity_efforts(activity(s, date="2026-11-20", avg_hr=155), **prof)
    assert {e["kind"] for e in eff} == {"segment"} and any(e["distance_key"] == "3k" for e in eff)
    assert F.default_effort(eff, "2026-10-01") is None
    race = F.typed_efforts([{"distance_km": 5, "time": "19:57", "date": "2026-06-01"}], race_seconds)
    assert F.default_effort(eff + race, "2026-10-01")["id"] == "typed:0"                  # an older race wins


# ============================================================================= 5. uncertainty
def test_the_range_widens_per_doubling_segment_and_age():
    assert F.range_pct(5, 10) == pytest.approx(0.01)
    assert F.range_pct(5, 21.0975) == pytest.approx(0.01 * math.log2(21.0975 / 5))
    assert F.range_pct(5, 2.5) == pytest.approx(0.01)
    assert F.range_pct(5, 10, segment=True) == pytest.approx(0.02)
    assert F.range_pct(5, 10, segment=True, old=True) == pytest.approx(0.03)
    p = F.predict(5, 1380)
    q = F.predict(5, 1380, segment=True, old=True)
    for key in ("mile", "3k", "10k", "half"):
        lo3 = min(p[key]["daniels"], p[key]["riegel"], p[key]["cameron"])
        hi3 = max(p[key]["daniels"], p[key]["riegel"], p[key]["cameron"])
        pct = F.range_pct(5, F.TARGETS[key])
        assert p[key]["low"] == pytest.approx(lo3 * (1 - pct), abs=0.1)
        assert p[key]["high"] == pytest.approx(hi3 * (1 + pct), abs=0.1)
        assert q[key]["low"] < p[key]["low"] and q[key]["high"] > p[key]["high"]
        assert p[key]["low"] <= p[key]["daniels"] <= p[key]["high"]
    assert p["5k"]["own"] and p["5k"]["low"] == p["5k"]["high"] == 1380


def test_the_marathon_slow_end_uses_riegel_1_08_from_a_shorter_effort():
    p = F.predict(5, 1380)
    m = p["marathon"]
    slow = F.riegel_seconds(5, 1380, 42.195, 1.08)
    assert m["marathon_note"] and slow > max(m["daniels"], m["riegel"], m["cameron"])
    assert m["high"] == pytest.approx(slow * (1 + F.range_pct(5, 42.195)), abs=0.1)
    from_half = F.predict(21.0975, hms("1:45:00"))["marathon"]
    assert not from_half["marathon_note"]
    assert from_half["high"] == pytest.approx(max(from_half["daniels"], from_half["riegel"], from_half["cameron"])
                                              * (1 + F.range_pct(21.0975, 42.195)), abs=0.1)


def test_the_constants_are_the_designs():
    assert (F.HELD_PEAK_S, F.JUMP_BPM, F.JUMP_WINDOW_S, F.JUMP_SPEED_PCT, F.SHORT_GAP_BPM) == (5, 20, 5, 10, 6)
    assert (F.CADENCE_LOCK_S, F.CADENCE_LOCK_BPM, F.CADENCE_MIN_SPM, F.EARLY_S, F.ABOVE_BPM) == (60, 3, 140, 480, 8)
    assert (F.HARD_AVG_PCT, F.SHOW_PCT, F.CLOSE_BPM, F.EFFORT_HR_PCT, F.EFFORT_PACE_SLACK) == (0.88, 0.90, 3, 0.90, 0.05)
    assert (F.RIEGEL_EXP, F.RIEGEL_MARATHON_SLOW_EXP, F.RANGE_PER_DOUBLING, F.RECENT_DAYS) == (1.06, 1.08, 0.01, 56)
    assert (F.MAX_SAMPLE_GAP_S, F.MIN_HELD_SAMPLES, F.SPARSE_GAP_S) == (10, 2, 1.5)               # review R4
