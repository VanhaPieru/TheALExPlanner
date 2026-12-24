"""QoL-18 B3 (docs/planned-vs-done.md#matching, #status, #totals, D-W265, D-W266, D-W268): matching completed activities
to sessions, the statuses and the week totals (``alex/matching.py``, pure), then the auto links through the real read
(``POST /api/activities/read``, the fake Garmin only): one system change, re-read stability, frozen days, unlinked and
manual links respected.

Covered: one and one; rule 1 with the Garmin workout id (same day first, then a day off); doubles with and
without slots; two runs for one session; more sessions than runs; a run on a rest day; a ride; a day early / late (not
when its own day is open, not beyond 30 %, not before the session's day is over); unlinked never relinked; manual and "not
done" untouched; a re-read never moves a link; today never missed; a frozen day compared on its snapshot; the status
thresholds; the week totals (every run, linked or extra; never a ride)."""
import datetime as dt
import json

import pytest

from alex import matching as MA
from alex import model as M
from alex.sports import get_sport, sport_for_activity

TODAY = dt.date(2026, 11, 24)          # a Tuesday


def S(id_, date, km, slot=None, wid=None, actual=None, frozen=False, snap_km=None):
    e = M.CalendarEntry(id=id_, date=date, sport="run", workout="wo_ga", km=km, slot=slot)
    if wid:
        e.garmin = M.GarminLink(workout_id=wid)
    if actual is not None:
        e.actual = actual
    if frozen:
        e.frozen = True
        e.frozen_snapshot = M.FrozenSnapshot(frozen_at="2026-11-20T06:00:00", name="ALEX · GA", km=snap_km or km, hash="h")
    return e


def R(id_, day, km, time="07:00:00", type_="running", wid=None):
    row = {"id": id_, "name": "Run", "type": type_, "start_local": f"{day}T{time}", "distance_m": round(km * 1000, 1),
           "duration_s": round(km * 300.0, 1), "moving_s": None, "avg_hr": 150, "max_hr": 170, "elev_gain_m": None,
           "detail": "none"}
    if wid:
        row["workout_id"] = wid
    return row


def links(entries, rows, **kw):
    return {(ln.entry_id, ln.activity_id, ln.shift_days, ln.rule) for ln in MA.match(entries, rows, today=TODAY, **kw)}


# ============================================================================= which sport accepts which activity
def test_the_run_module_declares_the_garmin_types_it_accepts():
    run = get_sport("run")
    assert run.garmin_activity_types() == ("running", "virtual_run")
    for key in ("running", "treadmill_running", "trail_running", "track_running", "indoor_running", "street_running",
                "virtual_run"):
        assert run.accepts_activity(key) and sport_for_activity(key) == "run", key
    for key in ("cycling", "walking", "hiking", "lap_swimming", "strength_training", None, ""):
        assert sport_for_activity(key) is None, key


# ============================================================================= rule 2: same day, same sport
def test_one_session_and_one_run_on_the_same_day_link():
    assert links([S("s1", "2026-11-20", 10)], [R(1, "2026-11-20", 9.0)]) == {("s1", 1, 0, 2)}


def test_doubles_with_slots_pair_in_slot_order_with_start_order():
    # D-W190: AM before PM, whatever the distances say
    entries = [S("pm", "2026-11-20", 6, slot="pm"), S("am", "2026-11-20", 16, slot="am")]
    rows = [R(1, "2026-11-20", 15.8, "18:00:00"), R(2, "2026-11-20", 6.2, "06:00:00")]
    assert links(entries, rows) == {("am", 2, 0, 2), ("pm", 1, 0, 2)}


def test_a_session_without_a_slot_sits_between_am_and_pm():
    entries = [S("pm", "2026-11-20", 8, slot="pm"), S("any", "2026-11-20", 8), S("am", "2026-11-20", 8, slot="am")]
    rows = [R(1, "2026-11-20", 8, "06:00:00"), R(2, "2026-11-20", 8, "12:00:00"), R(3, "2026-11-20", 8, "19:00:00")]
    assert links(entries, rows) == {("am", 1, 0, 2), ("any", 2, 0, 2), ("pm", 3, 0, 2)}


def test_doubles_without_slots_take_the_smallest_distance_gap():
    # a 6 km shakeout and a 16 km run are never crossed, in whatever order they were planned or run
    entries = [S("long", "2026-11-20", 16), S("short", "2026-11-20", 6)]
    rows = [R(1, "2026-11-20", 15.7, "06:00:00"), R(2, "2026-11-20", 6.1, "18:00:00")]
    assert links(entries, rows) == {("long", 1, 0, 2), ("short", 2, 0, 2)}
    rows = [R(1, "2026-11-20", 6.1, "06:00:00"), R(2, "2026-11-20", 15.7, "18:00:00")]
    assert links(entries, rows) == {("long", 2, 0, 2), ("short", 1, 0, 2)}


def test_two_runs_for_one_session_the_closest_links_the_other_is_an_extra():
    entries = [S("s1", "2026-11-20", 10)]
    rows = [R(1, "2026-11-20", 2.5, "06:30:00"), R(2, "2026-11-20", 10.3, "07:00:00")]
    got = links(entries, rows)
    assert got == {("s1", 2, 0, 2)}
    entries[0].actual = M.Actual(activity_id=2, match="auto")
    assert MA.activity_status(rows[0], MA.linked_ids(entries)) == "extra"
    assert MA.activity_status(rows[1], MA.linked_ids(entries)) == "linked"


def test_more_sessions_than_runs_the_closest_links_the_others_stay_open():
    entries = [S("easy", "2026-11-20", 6), S("long", "2026-11-20", 16)]
    assert links(entries, [R(1, "2026-11-20", 14.9)]) == {("long", 1, 0, 2)}


def test_a_run_on_a_rest_day_is_an_extra_and_a_ride_is_other():
    entries = [S("s1", "2026-11-17", 10)]
    rows = [R(1, "2026-11-20", 8), R(2, "2026-11-17", 30, type_="cycling")]
    assert links(entries, rows) == set()                         # the ride never takes the run session
    assert MA.activity_status(rows[0], set()) == "extra" and MA.activity_status(rows[1], set()) == "other"


# ============================================================================= a session whose day isn't over
@pytest.mark.parametrize("wid", [None, 5])
@pytest.mark.parametrize("slots", [(None,), ("am", "pm")])
def test_a_run_of_the_day_before_waits_until_the_sessions_day_is_over(wid, slots):
    """By the workout id or by the distance: a second run on Monday isn't Tuesday's session before Tuesday has had its
    chance; once Tuesday is over without a run, it is, a day early."""
    mon = S("mon", "2026-11-23", 10, wid=wid, actual=M.Actual(activity_id=1, match="auto"))
    tue = [S(f"tue{s or ''}", "2026-11-24", 10, slot=s, wid=wid) for s in slots]
    rows = [R(1, "2026-11-23", 10, "07:00:00", wid=wid), R(2, "2026-11-23", 9, "18:00:00", wid=wid)]

    def on(day, extra=()):
        return {(x.entry_id, x.activity_id, x.shift_days)
                for x in MA.match([mon, *tue], [*rows, *extra], today=dt.date(2026, 11, day))}
    assert on(23) == on(24) == set()
    real = [R(3 + k, "2026-11-24", 10, f"{7 + 10 * k:02d}:00:00", wid=wid) for k in range(len(tue))]
    done = {(e.id, r["id"], 0) for e, r in zip(tue, real)}
    assert on(24, real) == on(25, real) == done                 # Tuesday's own runs, that day or later
    assert on(25) == {(tue[0].id, 2, -1)}                       # none came: run a day early


def test_a_late_run_still_links_at_once_by_the_workout_id():
    assert links([S("mon", "2026-11-23", 10, wid=5)], [R(1, "2026-11-24", 4, wid=5)]) == {("mon", 1, 1, 1)}


# ============================================================================= rule 1: the Garmin workout id
def test_rule_1_links_the_session_that_carries_the_pushed_workout_id_before_the_distances():
    # AM VO2 (pushed as workout 7) and PM easy on one day; the VO2 was run in the evening, the easy run in the morning
    entries = [S("am", "2026-11-20", 10, slot="am", wid=7), S("pm", "2026-11-20", 6, slot="pm")]
    rows = [R(1, "2026-11-20", 6, "06:30:00"), R(2, "2026-11-20", 10, "18:00:00", wid=7)]
    assert links(entries, rows) == {("am", 2, 0, 1), ("pm", 1, 0, 2)}


def test_rule_1_one_garmin_workout_serves_several_days_the_date_still_counts():
    entries = [S("tue", "2026-11-17", 8, wid=5), S("thu", "2026-11-19", 8, wid=5)]
    assert links(entries, [R(1, "2026-11-19", 8.1, wid=5)]) == {("thu", 1, 0, 1)}


def test_rule_1_takes_a_day_off_when_the_own_day_has_another_workout():
    # Wed's session is another workout: the run done from Tuesday's workout on Wednesday is "a day late"
    entries = [S("tue", "2026-11-17", 8, wid=5), S("wed", "2026-11-18", 12, wid=9)]
    rows = [R(1, "2026-11-18", 8.0, wid=5)]
    assert links(entries, rows) == {("tue", 1, 1, 1)}


def test_rule_1_same_day_first_for_every_activity_then_one_day_off():
    entries = [S("wed", "2026-11-18", 8, wid=5), S("thu", "2026-11-19", 8, wid=5)]
    rows = [R(1, "2026-11-17", 8, wid=5), R(2, "2026-11-18", 8, wid=5)]
    # the Tuesday run must not take Wednesday's session from the Wednesday run
    assert links(entries, rows) == {("wed", 2, 0, 1)}


def test_rule_1_prefers_a_day_late_to_a_day_early():
    entries = [S("tue", "2026-11-17", 8, wid=5), S("thu", "2026-11-19", 8, wid=5)]
    assert links(entries, [R(1, "2026-11-18", 8, wid=5)]) == {("tue", 1, 1, 1)}


def test_rule_1_does_not_cross_sports_or_reach_two_days():
    entries = [S("mon", "2026-11-16", 8, wid=5)]
    assert links(entries, [R(1, "2026-11-18", 8, wid=5)]) == set()
    assert links(entries, [R(2, "2026-11-16", 8, type_="cycling", wid=5)]) == set()


# ============================================================================= rule 3: a day early or late
def test_a_run_a_day_late_or_early_links_within_30_percent():
    late = [S("mon", "2026-11-16", 10)]
    assert links(late, [R(1, "2026-11-17", 9.0)]) == {("mon", 1, 1, 3)}
    early = [S("sat", "2026-11-21", 10)]
    assert links(early, [R(1, "2026-11-20", 11.0)]) == {("sat", 1, -1, 3)}


def test_a_day_off_is_not_taken_beyond_30_percent():
    entries = [S("mon", "2026-11-16", 10)]
    assert links(entries, [R(1, "2026-11-17", 6.9)]) == set()
    assert links(entries, [R(1, "2026-11-17", 7.0)]) == {("mon", 1, 1, 3)}          # exactly 30 %
    assert links(entries, [R(1, "2026-11-17", 13.0)]) == {("mon", 1, 1, 3)}


def test_a_day_off_is_not_taken_when_the_runs_own_day_has_an_open_session():
    entries = [S("tue", "2026-11-17", 10), S("wed", "2026-11-18", 6)]
    assert links(entries, [R(1, "2026-11-17", 6.0)]) == {("tue", 1, 0, 2)}         # its own day first; Wed stays open


def test_a_day_off_waits_until_the_sessions_day_is_over():
    # a run on a rest day (yesterday) is not taken for today's session: today may still bring its own run
    assert links([S("today", "2026-11-24", 10)], [R(1, "2026-11-23", 10)]) == set()
    assert links([S("tomorrow", "2026-11-25", 10)], [R(1, "2026-11-24", 10)]) == set()
    # a day late is fine: yesterday's session is over
    assert links([S("yesterday", "2026-11-23", 10)], [R(1, "2026-11-24", 10)]) == {("yesterday", 1, 1, 3)}


def test_a_day_off_prefers_the_closer_distance_then_a_day_late():
    entries = [S("mon", "2026-11-16", 10), S("wed", "2026-11-18", 8)]
    assert links(entries, [R(1, "2026-11-17", 8.2)]) == {("wed", 1, -1, 3)}
    entries = [S("mon", "2026-11-16", 10), S("wed", "2026-11-18", 10)]
    assert links(entries, [R(1, "2026-11-17", 10)]) == {("mon", 1, 1, 3)}


# ============================================================================= what is never auto-linked
def test_an_unlinked_activity_is_never_linked_again():
    entries = [S("s1", "2026-11-20", 10)]
    rows = [R(1, "2026-11-20", 10)]
    assert links(entries, rows, unlinked=[1]) == set()
    assert links(entries, rows + [R(2, "2026-11-20", 7)], unlinked=[1]) == {("s1", 2, 0, 2)}


def test_manual_links_and_not_done_are_never_touched():
    manual = S("man", "2026-11-20", 10, actual=M.Actual(activity_id=9, match="manual"))
    not_done = S("nd", "2026-11-21", 10, actual=M.Actual(activity_id=0, match="none"))
    rows = [R(1, "2026-11-20", 10), R(2, "2026-11-21", 10), R(9, "2026-11-22", 10)]
    assert links([manual, not_done], rows) == set()
    # the manually linked activity is not offered to another session either
    other = S("other", "2026-11-22", 10)
    assert links([manual, other], [R(9, "2026-11-22", 10)]) == set()


def test_a_re_read_never_moves_a_link():
    entries = [S("s1", "2026-11-20", 10, actual=M.Actual(activity_id=1, match="auto"))]
    rows = [R(1, "2026-11-20", 6), R(2, "2026-11-20", 10)]                      # a closer run turned up
    assert links(entries, rows) == set()
    # and matching twice gives the same links
    fresh = [S("a", "2026-11-18", 8), S("b", "2026-11-19", 12)]
    rows = [R(3, "2026-11-18", 8), R(4, "2026-11-19", 11)]
    assert MA.match(fresh, rows, today=TODAY) == MA.match(fresh, rows, today=TODAY)


def test_the_auto_actual_carries_the_headline_and_the_shift():
    ln = MA.Link("s1", 7, -1, 3)
    a = MA.actual_for(ln, R(7, "2026-11-20", 13.214), "2026-11-24T08:00:00")
    assert M.to_dict(a) == {"activity_id": 7, "match": "auto", "linked_at": "2026-11-24T08:00:00",
                            "start_time": "2026-11-20T07:00:00", "type": "running", "distance_km": 13.21,
                            "duration_s": 3964, "avg_hr": 150, "shift_days": -1}


# ============================================================================= statuses (D-W268)
@pytest.mark.parametrize("done, plan, status", [
    (13.21, 13, "done"), (11.7, 13, "done"), (11.69, 13, "short"), (14.3, 13, "done"), (14.31, 13, "long"),
    (2.5, 3, "done"), (2.49, 3, "short"), (3.5, 3, "done"), (3.51, 3, "long"),            # 0.5 km wins below 5 km
])
def test_done_within_10_percent_or_half_a_km(done, plan, status):
    assert MA.compare(done, plan) == status


def test_without_a_planned_distance_time_is_compared_with_the_estimate():
    assert MA.compare(None, None, 3700, 3600) == "done"
    assert MA.compare(5.0, None, 3961, 3600) == "long" and MA.compare(5.0, None, 3239, 3600) == "short"
    assert MA.compare(5.0, None) == "done"


READ = ("2026-10-27", "2026-11-24")                 # the days read: a past open session is missed only inside it


def test_session_status_missed_today_and_not_done():
    linked = S("l", "2026-11-20", 10, actual=M.Actual(activity_id=1, match="auto", distance_km=8.0))
    assert MA.session_status(linked, TODAY) == "short"
    assert MA.session_status(S("past", "2026-11-23", 10), TODAY, read_range=READ) == "missed"
    assert MA.session_status(S("today", "2026-11-24", 10), TODAY, read_range=READ) is None                 # today is never missed
    assert MA.session_status(S("later", "2026-11-26", 10), TODAY) is None
    nd = S("nd", "2026-11-26", 10, actual=M.Actual(activity_id=0, match="none"))
    assert MA.session_status(nd, TODAY) == "missed"


def test_a_frozen_day_is_compared_on_its_snapshot():
    # the session's km was 10 when it froze; the entry's km field says 14 now: the snapshot is what was planned
    e = S("f", "2026-11-20", 14, frozen=True, snap_km=10, actual=M.Actual(activity_id=1, match="auto", distance_km=10.2))
    assert MA.planned_km(e) == 10 and MA.session_status(e, TODAY) == "done"
    assert links([S("f2", "2026-11-19", 14, frozen=True, snap_km=10)], [R(2, "2026-11-20", 7.2)]) == {("f2", 2, 1, 3)}


# ============================================================================= week totals (Q5)
def test_week_totals_count_every_run_linked_or_extra_and_never_a_ride():
    entries = [S("mon", "2026-11-16", 10, actual=M.Actual(activity_id=1, match="auto", distance_km=10.0)),
               S("wed", "2026-11-18", 12, actual=M.Actual(activity_id=2, match="manual", distance_km=9.0)),
               S("fri", "2026-11-20", 8),                                                    # missed
               S("sun", "2026-11-22", 20, actual=M.Actual(activity_id=0, match="none")),     # not done
               S("next", "2026-11-24", 6),                                                   # today: nothing yet
               S("gone", "2026-11-25", 5, actual=M.Actual(activity_id=99, match="auto", distance_km=5.5,
                                                          duration_s=1700, start_time="2026-11-25T07:00:00"))]
    rows = [R(1, "2026-11-16", 10), R(2, "2026-11-18", 9), R(3, "2026-11-19", 5), R(4, "2026-11-21", 40, type_="cycling"),
            R(5, "2026-11-24", 7)]
    w1, w2 = MA.week_totals(entries, rows, dt.date(2026, 11, 16), dt.date(2026, 11, 29), TODAY,
                            plan_s=lambda e: 3600.0, read_range=READ)
    assert w1 == {"week_start": "2026-11-16", "planned_km": 50.0, "done_km": 24.0, "planned_time_s": 14400,
                  "done_time_s": 7200, "sessions": 4, "done_sessions": 2, "done": 1, "short": 1, "long": 0, "missed": 2,
                  "extras": 1, "extra_km": 5.0,
                  "by_sport": {"run": {"done_km": 24.0, "done_time_s": 7200, "done_sessions": 2, "extras": 1, "extra_km": 5.0}}}
    # the next week: today's session open, an extra run today, a link whose activity left the index (headline counts)
    assert w2["sessions"] == 2 and w2["missed"] == 0 and w2["done"] == 1 and w2["extras"] == 1
    assert w2["done_km"] == 12.5 and w2["done_time_s"] == 2100 + 1700 and w2["extra_km"] == 7.0
    assert MA.week_totals(entries, rows, dt.date(2026, 11, 16), dt.date(2026, 11, 22), TODAY, read_range=READ)[0]["planned_time_s"] is None
