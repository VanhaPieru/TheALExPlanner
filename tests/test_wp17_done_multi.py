"""WP17 M8, step T3b (docs/planned-vs-done.md#multisport, MS-15): the legs of a done multisport session, before
anybody has seen what the watch records of one. ``alex/matching.py`` and what tells its statuses.

**The activity of type ``multi_sport`` is made up**: a row of the list with that type and nothing more, as the app must not
count on anything else.

1 legs listed as activities of their own; 2 one activity for the whole; 3 what stays as it was; 4 the app: a read, the
calendar, the record, the week, an AI, a link by hand."""
import datetime as dt
import itertools

import pytest

pytest.importorskip("fastapi")
pytest.importorskip("httpx")

import fakes
from test_qol18_match import R
from test_wp17_multi import put, ride, run, tri  # noqa: F401
from test_wp17_strength_garmin import garmin, get, ok, push  # noqa: F401

from alex import matching as MA
from alex import model as M
from alex.sports import installed_sports

FakeGarmin = fakes.FakeGarmin
FRI, SAT, SUN, MON = "2026-11-06", "2026-11-07", "2026-11-08", "2026-11-09"
TODAY = dt.date(2026, 11, 10)
READ = ("2026-10-20", "2026-11-10")
SPORTS = ("run", "bike", "swim")


def leg(n, sport="run", km=None, time=None, date=SAT, ms="ms_1", slot=None, wid=None, **kw):
    """Leg ``n`` of the multisport session ``ms`` (None: a plain session)."""
    e = M.CalendarEntry(id=f"{ms or 'plain'}-{n}", date=date, sport=sport, workout="wo", km=km, duration=time, slot=slot,
                        multi=M.Multi(id=ms, leg=n) if ms else None, **kw)
    if wid:
        e.garmin = M.GarminLink(workout_id=wid)
    return e


def whole(id_, day=SAT, wid=None, **kw):
    """MADE UP: the one activity of a multisport session."""
    return {**R(id_, day, 25, type_="multi_sport", wid=wid), **kw}


def match(entries, rows, **kw):
    return {ln.entry_id: ln.activity_id for ln in MA.match(entries, rows, today=TODAY, sports=SPORTS, **kw)}


DUATHLON = [leg(1, km=5), leg(2, "bike", time="0:40"), leg(3, km=5)]


# ----------------------------------------------------------------------------- 1 legs listed as activities of their own
def test_a_ride_then_a_run_link_to_their_legs_as_plain_sessions_do():
    rows = [R(1, SAT, 28, "08:00:00", "road_biking"), R(2, SAT, 5.1, "09:01:00")]
    joined = [leg(1, "bike", time="1:00"), leg(2, km=5)]
    plain = [leg(1, "bike", time="1:00", ms=None), leg(2, km=5, ms=None)]
    assert match(joined, rows) == {"ms_1-1": 1, "ms_1-2": 2}
    assert [(x.activity_id, x.shift_days, x.rule) for x in MA.match(joined, rows, today=TODAY, sports=SPORTS)] == \
           [(x.activity_id, x.shift_days, x.rule) for x in MA.match(plain, rows, today=TODAY, sports=SPORTS)]


@pytest.mark.parametrize("order", list(itertools.permutations(range(3))))
@pytest.mark.parametrize("done", [(5, 5), (5.3, 4.7), (4.6, 5.0), (2, 5)])
@pytest.mark.parametrize("wid", [None, 900])
def test_the_two_runs_of_a_duathlon_go_to_their_legs_in_order(order, done, wid):
    """Whatever the place of the legs in the file and the distances, with or without the workout's id on the activities."""
    entries = [leg(1, km=5, wid=wid), leg(2, "bike", time="0:40", wid=wid), leg(3, km=5.2, wid=wid)]
    rows = [R(1, SAT, done[0], "08:00:00", wid=wid), R(2, SAT, 20, "08:30:00", "cycling", wid=wid),
            R(3, SAT, done[1], "09:15:00", wid=wid)]
    assert match([entries[k] for k in order], rows) == {"ms_1-1": 1, "ms_1-2": 2, "ms_1-3": 3}


def test_a_duathlon_done_a_day_late_keeps_its_order_too():
    rows = [R(1, SUN, 5.3, "08:00:00"), R(2, SUN, 4.9, "09:15:00")]
    assert match(DUATHLON, rows) == {"ms_1-1": 1, "ms_1-3": 2}
    assert {x.shift_days for x in MA.match(DUATHLON, rows, today=TODAY, sports=SPORTS)} == {1}


def test_one_run_for_two_legs_goes_to_the_closest_and_a_run_too_many_stays_free():
    assert match([leg(1, km=10), leg(2, "bike", time="0:40"), leg(3, km=5)], [R(1, SAT, 5.2)]) == {"ms_1-3": 1}
    rows = [R(1, SAT, 1.5, "07:30:00"), R(2, SAT, 5.1, "08:00:00"), R(3, SAT, 4.8, "09:15:00")]
    assert match(DUATHLON, rows) == {"ms_1-1": 2, "ms_1-3": 3}


def test_a_plain_run_of_the_same_day_keeps_its_own_activity():
    entries = [leg(9, km=12, ms=None), *DUATHLON]
    rows = [R(1, SAT, 5.3, "08:00:00"), R(2, SAT, 4.9, "09:15:00"), R(3, SAT, 12.1, "18:00:00")]
    assert match(entries, rows) == {"plain-9": 3, "ms_1-1": 1, "ms_1-3": 2}


def test_a_leg_linked_already_is_never_moved():
    linked = M.Actual(activity_id=3, match="auto")
    entries = [leg(1, km=5), leg(2, "bike", time="0:40"), leg(3, km=5, actual=linked)]
    assert match(entries, [R(1, SAT, 5, "08:00:00"), R(3, SAT, 5, "09:15:00")]) == {"ms_1-1": 1}


# ----------------------------------------------------------------------------- 2 one activity for the whole
def statuses(entries, rows, today=TODAY, read=READ):
    one = MA.recorded_whole(entries, rows, today)
    return [MA.session_status(e, today, None, read, None, e.id in one) for e in entries]


def test_no_sport_takes_it_and_nothing_links_to_it():
    for sport in installed_sports():
        for key in (MA.WHOLE_ACTIVITY, "transition", "transition_v2"):
            assert not sport.accepts_activity(key), (sport.key, key)
    assert match(DUATHLON, [whole(1)]) == {} and MA.activity_status(whole(1), set(), SPORTS) == "other"


def test_its_legs_are_recorded_as_one_never_missed():
    assert statuses(DUATHLON, []) == ["missed"] * 3
    assert statuses(DUATHLON, [whole(1)]) == ["recorded_as_one"] * 3
    assert statuses(DUATHLON, [whole(1, FRI)]) == ["missed"] * 3 == statuses(DUATHLON, [whole(1, SUN)])
    assert statuses(DUATHLON, [whole(1)], today=dt.date(2026, 11, 7)) == ["recorded_as_one"] * 3        # the same day
    assert statuses(DUATHLON, [whole(1)], read=None) == ["recorded_as_one"] * 3


def test_a_linked_leg_and_one_marked_not_done_keep_their_own_status():
    entries = [leg(1, km=5, actual=M.Actual(activity_id=7, match="auto", distance_km=5.0)), leg(2, "bike", time="0:40"),
               leg(3, km=5, actual=M.Actual(activity_id=0, match="none"))]
    assert statuses(entries, [whole(1)]) == ["done", "recorded_as_one", "missed"]


def test_a_day_off_only_with_the_same_garmin_workout():
    entries = [leg(1, "bike", time="1:00", wid=900), leg(2, km=5, wid=900)]
    assert statuses(entries, [whole(1, SUN, wid=900)]) == ["recorded_as_one"] * 2 == statuses(entries, [whole(1, FRI, wid=900)])
    assert statuses(entries, [whole(1, SUN, wid=901)]) == statuses(entries, [whole(1, MON, wid=900)]) == ["missed"] * 2
    # that day's own comes first: the other one was not done
    sunday = [leg(1, "bike", time="1:00", date=SUN, ms="ms_2", wid=900), leg(2, km=5, date=SUN, ms="ms_2", wid=900)]
    assert statuses(entries + sunday, [whole(1, SUN, wid=900)]) == ["missed"] * 2 + ["recorded_as_one"] * 2


def test_the_day_befores_activities_wait_until_the_legs_day_is_over():
    """The run and the ride of a brick, or one activity for the whole, with the workout's id (it serves both Fridays)."""
    entries = [leg(1, "bike", time="1:00", wid=900), leg(2, km=5, wid=900)]
    apart = [R(1, FRI, 28, "08:00:00", "road_biking", wid=900), R(2, FRI, 5.1, "09:01:00", wid=900)]
    for day, now in ((6, False), (7, False), (8, True)):
        today = dt.date(2026, 11, day)
        got = {x.entry_id: (x.activity_id, x.shift_days) for x in MA.match(entries, apart, today=today, sports=SPORTS)}
        assert got == ({"ms_1-1": (1, -1), "ms_1-2": (2, -1)} if now else {}), day
        assert statuses(entries, [whole(1, FRI, wid=900)], today=today) == [("recorded_as_one" if now else None)] * 2, day


def test_the_next_days_run_is_not_taken_for_a_leg_recorded_with_the_others():
    late = [R(2, SUN, 5.0)]
    assert match(DUATHLON, late) == {"ms_1-1": 2} and match(DUATHLON, [whole(1), *late]) == {}


@pytest.mark.parametrize("row", [whole(1, type=None), whole(1, start_local=None), whole(1, start_local="yesterday"),
                                 whole(1, type="multisport_something")])
def test_an_odd_row_says_nothing(row):
    assert MA.recorded_whole(DUATHLON, [row], TODAY) == set() and statuses(DUATHLON, [row]) == ["missed"] * 3


def test_the_week_counts_it_neither_missed_nor_done():
    (w,) = MA.week_totals(DUATHLON, [whole(1)], dt.date(2026, 11, 2), dt.date(2026, 11, 8), TODAY, read_range=READ, sports=SPORTS)
    assert (w["sessions"], w["missed"], w["done_sessions"], w["done_km"], w["extras"], w["by_sport"]) == (3, 0, 0, 0, 0, {})


# ----------------------------------------------------------------------------- 3 what stays as it was
def test_plain_sessions_of_that_day_stay_missed():
    entries = [leg(1, "bike", time="1:00", ms=None, wid=900), leg(2, km=5, ms=None, wid=900)]
    assert MA.recorded_whole(entries, [whole(1, wid=900)], TODAY) == set()
    assert statuses(entries, [whole(1, wid=900)]) == ["missed"] * 2


def test_plain_sessions_keep_their_place_in_the_file():
    entries = [leg(n, km=5, ms=None) for n in (4, 2, 7)]
    assert sorted(entries, key=lambda e: MA.day_places(entries)[e.id]) == entries
    mixed = [DUATHLON[2], entries[0], DUATHLON[0], entries[1], DUATHLON[1]]
    assert [e.id for e in sorted(mixed, key=lambda e: MA.day_places(mixed)[e.id])] == \
           ["ms_1-1", "ms_1-2", "ms_1-3", "plain-4", "plain-2"]


# ----------------------------------------------------------------------------- 4 the app
@pytest.fixture
def raced(tri, clock):                                                                 # noqa: F811
    """``raced(legs, *activities)``: a multisport session of Saturday, then Monday with those activities read."""
    def go(legs, *activities):
        ids = [e["id"] for e in put(tri, legs, SAT)["legs"]]
        if go.pushed:
            push(tri)
        clock.set(2026, 11, 9)
        go.aids = [FakeGarmin.add_activity(SAT, km, minutes, type=type_, startTimeLocal=f"{SAT} {at}")
                   for type_, km, minutes, at in activities]
        go.counts = ok(tri.post("/api/activities/read", {"from": "2026-10-26"}))
        return ids
    go.pushed = False
    return go


def told(env):
    rows = env.calendar(**{"from": SAT, "to": SAT, "resolved": "true"})
    return {e["id"]: e["actual_status"] for e in rows}


@pytest.mark.parametrize("pushed", [False, True])
def test_a_read_brick_of_one_activity(tri, raced, pushed):                              # noqa: F811
    raced.pushed = pushed
    ids = raced([{"fields": ride(tri), "gap": "1:00"}, {"fields": run(tri)}], ("multi_sport", 33, 90, "08:00:00"))
    assert told(tri) == dict.fromkeys(ids, "recorded_as_one") and not any(get(tri, i).get("actual") for i in ids)
    for i in ids:
        rec = ok(tri.get(f"/api/calendar/{i}/planned-vs-done"))
        assert (rec["session"]["status"], rec["done"]) == ("recorded_as_one", None)
    week = ok(tri.get("/api/planned-vs-done", params={"from": "2026-11-02", "to": "2026-11-08"}))
    assert [r["session"]["status"] for r in week["records"]] == ["recorded_as_one"] * 2 and week["extras"] == []
    assert [(w["missed"], w["done_sessions"]) for w in week["weeks"]] == [(0, 0)]
    (row,) = ok(tri.get("/api/activities", params={"from": SAT, "to": SAT}))
    assert (row["type"], row["status"], row["entry"]) == ("multi_sport", "other", None)
    # "not done" by hand is the athlete's word, and taking it back
    ok(tri.put(f"/api/calendar/{ids[1]}/actual", {"match": "none"}))
    assert told(tri) == {ids[0]: "recorded_as_one", ids[1]: "missed"}
    ok(tri.delete(f"/api/calendar/{ids[1]}/actual"))
    assert told(tri)[ids[1]] == "recorded_as_one"


def test_a_read_brick_of_two_activities(tri, raced):                                    # noqa: F811
    ids = raced([{"fields": ride(tri), "gap": "1:00"}, {"fields": run(tri)}], ("road_biking", 28, 60, "08:00:00"),
                ("running", 5, 28, "09:01:00"))
    assert [get(tri, i)["actual"]["activity_id"] for i in ids] == raced.aids and set(told(tri).values()) == {"done"}


def test_a_leg_listed_beside_the_whole_links_by_itself_or_by_hand(tri, raced):          # noqa: F811
    ids = raced([{"fields": ride(tri)}, {"fields": run(tri)}], ("multi_sport", 33, 90, "08:00:00"), ("running", 5, 28, "09:01:00"))
    assert told(tri) == {ids[0]: "recorded_as_one", ids[1]: "done"}
    ok(tri.delete(f"/api/calendar/{ids[1]}/actual"))
    assert told(tri)[ids[1]] == "recorded_as_one"
    ok(tri.put(f"/api/calendar/{ids[1]}/actual", {"activity_id": raced.aids[1]}))
    assert told(tri)[ids[1]] == "done"
    assert tri.put(f"/api/calendar/{ids[0]}/actual", {"activity_id": raced.aids[0]}).status_code == 422       # no sport's


@pytest.mark.parametrize("level", [2, 3])
def test_an_ai_is_told_the_same(tri, raced, level):                                     # noqa: F811
    raced([{"fields": ride(tri)}, {"fields": run(tri)}], ("multi_sport", 33, 90, "08:00:00"))
    out = ok(tri.get("/api/activities/ai", params={"level": level, "view": "planned_vs_done", "from": SAT, "to": SAT},
                     headers={"X-Alex-Client": "mcp; tests"}))
    assert [(s["session"]["sport"], s["session"]["status"], s["done"]) for s in out["sessions"]] == \
           [("bike", "recorded_as_one", None), ("run", "recorded_as_one", None)]
