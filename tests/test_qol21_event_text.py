"""QoL-21 G1 (docs/sync.md#google-calendar, #events; D-W320, D-W324, D-W325, D-W327):
the data (``settings.event_times``, ``CalendarEntry.start``, ``google_calendar``: additive, schema 4, no migration),
the shared event text and start-time helpers of ``alex/event_text.py``, and the ``.ics`` built from them.

Runs on the tracked ``fixtures/workspace_wpd.json``, except one test, which reads the reference ``plan.ics``."""
import copy
import datetime as dt
import json
import re
from types import SimpleNamespace

import pytest

from conftest import wpd_data
from alex import event_text as ET
from alex import model as M
from alex import plans as P
from alex.exports import ics_text, rendered_days
from alex.ics import esc

STAMP = "20000101T000000Z"
D = dt.date.fromisoformat


def ws_of(mutate=None):
    data = wpd_data()
    if mutate:
        mutate(data)
    return M.load_workspace(data)


def days_of(ws):
    return {d.entry.id: d for d, _p, _v, _f in rendered_days(ws)}


def unfold(text):
    return text.replace("\r\n ", "").split("\r\n")


def vevents(text):
    """{UID: {property line name: value}} of an .ics text (unfolded)."""
    out, cur = {}, None
    for line in unfold(text):
        if line == "BEGIN:VEVENT":
            cur = {}
        elif line == "END:VEVENT":
            out[cur["UID"]] = cur
            cur = None
        elif cur is not None:
            k, v = line.split(":", 1)
            cur[k] = v
    return out


# ============================================================================= 1. event text (pure)
def test_duration_rounding_and_text():
    assert ET.rounded_minutes(0) == 0 and ET.rounded_minutes(None) == 0
    assert ET.rounded_minutes(60) == 5                          # any estimate is at least 5 min
    assert ET.rounded_minutes(3267) == 55                       # 54.45 min
    assert ET.rounded_minutes(3150) == 55                       # 52.5 min: half up
    assert ET.rounded_minutes(3149) == 50
    assert ET.rounded_minutes(3567) == 60
    assert [ET.duration_text(m) for m in (0, 5, 55, 60, 65, 85, 120, 150)] == [
        "", "~5 min", "~55 min", "~1 h", "~1 h 05", "~1 h 25", "~2 h", "~2 h 30"]


def test_title_with_and_without_strength_and_the_engine_estimate():
    ws = ws_of()
    days = days_of(ws)
    vo2, ga = days["c_7f3a9c01"], days["c_q1w2e3"]
    # the engine's own estimate (the payload's estimatedDurationInSecs), nothing new
    from alex.engine import Engine
    eng = Engine(ws)
    payload, _v, _s = eng.payload(eng.resolve_day(vo2.entry))
    assert ET.estimated_duration_s(vo2) == payload["estimatedDurationInSecs"] == 3567
    assert vo2.entry.strength == "A"
    assert ET.event_title(vo2, "ALEX · ") == "VO2 5×1000 m (65% rec) (no strides) · 11 km + strength · ~1 h"
    assert ET.event_title(ga, "ALEX · ") == "GA + 6×12s hills + 4 strides · 8 km ½ · ~50 min"
    assert ET.event_title(days["c_l0c4lb01"], "ALEX · ").endswith(" · 12 km · ~1 h 05")       # 3946 s
    # a name without the prefix is kept whole
    assert ET.event_title(ga, "OTHER · ") == "ALEX · " + ET.event_title(ga, "ALEX · ")


def test_zero_estimate_has_no_suffix():
    day = SimpleNamespace(name="ALEX · Laps · 5 km", entry=SimpleNamespace(strength=None), duration_s=0.0)
    assert ET.event_title(day, "ALEX · ") == "Laps · 5 km"
    day.entry.strength = "A"
    assert ET.event_title(day, "ALEX · ") == "Laps · 5 km + strength"


def test_frozen_day_uses_its_snapshot_duration():
    def mutate(d):
        d["calendar"][0]["frozen_snapshot"]["duration_s"] = 3000
        d["workouts"][0]["name_pattern"] = "Changed{extras} · {km} km"            # the library changed since
    days = days_of(ws_of(mutate))
    frozen = days["c_3k9x2m"]
    assert type(frozen).__name__ == "FrozenDay"
    assert ET.estimated_duration_s(frozen) == 3000
    assert ET.event_title(frozen, "ALEX · ") == "GA · 10 km · ~50 min"


def test_imperial_names_and_steps_with_the_same_duration():
    metric = days_of(ws_of(lambda d: d["workouts"][0].__setitem__("name_pattern", "GA{extras} · {dist}")))["c_q1w2e3"]

    def mutate(d):
        d["workouts"][0]["name_pattern"] = "GA{extras} · {dist}"
        d["settings"]["units"] = "imperial"
    imp = days_of(ws_of(mutate))["c_q1w2e3"]
    t = ET.event_title(imp, "ALEX · ")
    assert re.search(r" mi( ½)? · ~50 min$", t), t
    assert ET.estimated_duration_s(imp) == ET.estimated_duration_s(metric)       # storage and engine stay metric
    assert any(" mi " in line for line in ET.step_lines(imp)), ET.step_lines(imp)


def test_descriptions_ics_and_google():
    ws = ws_of(lambda d: d["calendar"][1].__setitem__("note", "Knee sore"))
    vo2 = days_of(ws)["c_7f3a9c01"]
    strength = {p.key: p for p in ws.strength_phases}
    st = ET.strength_line(vo2, strength)
    assert st.startswith("Strength A (") and ", after the run: " in st
    # the .ics keeps exactly what it always wrote
    ics = ET.event_description(vo2, strength, layout="ics")
    assert ics.split("\n") == [vo2.description, "Steps: " + vo2.summary, "Note: Knee sore", st] + (
        [f"Week: {vo2.entry.week}"] if vo2.entry.week else [])
    # Google: description, blank line, the steps one per line, blank line, note (only when asked), strength, week
    g = ET.event_description(vo2, strength, note=False, layout="google")
    steps = "\n".join(vo2.summary_parts)
    assert steps.count("\n") == 2 and " → ".join(vo2.summary_parts) == vo2.summary
    tail = [st] + ([f"Week: {vo2.entry.week}"] if vo2.entry.week else [])
    assert g == "\n\n".join([vo2.description.strip(), steps, "\n".join(tail)])
    assert "Knee sore" not in g                                                 # session notes off by default (Q4)
    with_note = ET.event_description(vo2, strength, note=True, layout="google")
    assert with_note == "\n\n".join([vo2.description.strip(), steps, "\n".join(["Note: Knee sore"] + tail)])
    with pytest.raises(ValueError):
        ET.event_description(vo2, strength, layout="other")


def test_google_description_without_workout_description_or_extras():
    day = SimpleNamespace(description="", summary_parts=["Run 5.0 km"], summary="Run 5.0 km",
                          entry=SimpleNamespace(note="n", strength=None, week=None), sport=None)
    assert ET.event_description(day, {}, note=False, layout="google") == "Run 5.0 km"
    assert ET.event_description(day, {}, note=True, layout="google") == "Run 5.0 km\n\nNote: n"


def test_frozen_day_steps_fall_back_to_the_snapshot_summary():
    ws = ws_of(lambda d: d["workouts"][0].__setitem__("name_pattern", "Other{extras} · {km} km"))
    frozen = days_of(ws)["c_3k9x2m"]
    assert frozen.day is None                                  # the library changed: no engine day behind it
    assert ET.step_lines(frozen) == [frozen.summary]


def test_week_event_text_as_the_ics():
    assert ET.week_event_text("M 16", "Marathon", "Tune-up Sat\nmore") == ("M 16 · Tune-up Sat", "Tune-up Sat\nmore")
    assert ET.week_event_text(None, "Build", "x") == ("Build · x", "x")
    assert ET.week_event_text(None, None, "Away") == ("Week note: Away", "Away")
    from alex import ics
    assert ics.week_summary is ET.week_summary                  # one function, re-exported where tests knew it


# ============================================================================= 2. start times (pure)
TUE = D("2026-12-08")                     # a Tuesday
TIMES = {"mon": None, "tue": "06:30", "wed": None, "thu": "06:30", "fri": None, "sat": None, "sun": "08:00",
         "pm": "18:00"}


def at(date, hhmm):
    return dt.datetime.combine(date, dt.time(*map(int, hhmm.split(":"))))


def test_weekday_default_and_duration():
    (e,) = ET.event_times([(TUE, None, None, 3267)], TIMES)
    assert (e.start, e.end, e.all_day) == (at(TUE, "06:30"), at(TUE, "07:25"), False)
    (am,) = ET.event_times([(TUE, None, "am", 3267)], TIMES)                  # AM also takes the weekday's time
    assert am.start == at(TUE, "06:30")
    (none,) = ET.event_times([(TUE, None, None, 0)], TIMES)                   # no estimate: a timed event lasts 1 h
    assert none.end - none.start == dt.timedelta(hours=1)


def test_own_start_and_pm_time():
    own, pm = ET.event_times([(TUE, "05:45", None, 1800), (TUE, None, "pm", 1800)], TIMES)
    assert (own.start, own.end) == (at(TUE, "05:45"), at(TUE, "06:15"))
    assert (pm.start, pm.end) == (at(TUE, "18:00"), at(TUE, "18:30"))
    (own_pm,) = ET.event_times([(TUE, "19:10", "pm", 1800)], TIMES)           # the session's own start wins
    assert own_pm.start == at(TUE, "19:10")
    (wed_own,) = ET.event_times([(D("2026-12-09"), "12:00", None, 1800)], None)   # no settings at all
    assert wed_own.start == at(D("2026-12-09"), "12:00")


def test_two_sessions_in_one_rule_follow_each_other():
    a, b, c, pm = ET.event_times([(TUE, None, "am", 2700), (TUE, None, None, 1800), (TUE, "12:00", None, 600),
                                  (TUE, None, "pm", 600)], TIMES)
    assert (a.start, a.end) == (at(TUE, "06:30"), at(TUE, "07:15"))
    assert (b.start, b.end) == (at(TUE, "07:15"), at(TUE, "07:45"))          # starts when the one before ends
    assert c.start == at(TUE, "12:00") and pm.start == at(TUE, "18:00")       # own start, the PM rule: their own
    p1, p2 = ET.event_times([(TUE, None, "pm", 3600), (TUE, None, "pm", 3600)], TIMES)
    assert (p1.start, p2.start, p2.end) == (at(TUE, "18:00"), at(TUE, "19:00"), at(TUE, "20:00"))
    # another date starts its own chain
    x, y = ET.event_times([(TUE, None, None, 3600), (D("2026-12-10"), None, None, 3600)], TIMES)
    assert y.start == at(D("2026-12-10"), "06:30")


def test_an_own_start_at_or_before_the_default_pushes_the_days_default_sessions():
    """An own start no longer overlaps the default-timed sessions of its rule."""
    own, d1, d2 = ET.event_times([(TUE, "06:00", "am", 3300), (TUE, None, None, 1800), (TUE, None, None, 1800)], TIMES)
    assert (own.start, own.end) == (at(TUE, "06:00"), at(TUE, "06:55"))
    assert (d1.start, d2.start, d2.end) == (at(TUE, "06:55"), at(TUE, "07:25"), at(TUE, "07:55"))     # chained
    d, own = ET.event_times([(TUE, None, None, 1800), (TUE, "06:00", None, 3300)], TIMES)  # whatever the day's order
    assert d.start == at(TUE, "06:55") and own.start == at(TUE, "06:00")
    own, d = ET.event_times([(TUE, "06:30", None, 1800), (TUE, None, None, 1800)], TIMES)  # at the default itself
    assert d.start == at(TUE, "07:00")
    _, d = ET.event_times([(TUE, "05:00", None, 1800), (TUE, None, None, 1800)], TIMES)    # over before the default
    assert d.start == at(TUE, "06:30")
    _, d = ET.event_times([(TUE, "07:00", None, 1800), (TUE, None, None, 1800)], TIMES)    # after the default: no push
    assert d.start == at(TUE, "06:30")
    _, pm = ET.event_times([(TUE, "06:00", "am", 3300), (TUE, None, "pm", 1800)], TIMES)   # another rule: its own
    assert pm.start == at(TUE, "18:00")
    _, pm = ET.event_times([(TUE, "17:30", "pm", 3600), (TUE, None, "pm", 1800)], TIMES)   # the PM rule pushes too
    assert pm.start == at(TUE, "18:30")
    mon = D("2026-12-07")
    _, d = ET.event_times([(mon, "06:00", None, 1800), (mon, None, None, 1800)], TIMES)    # no default: all day
    assert d.all_day
    _, other = ET.event_times([(TUE, "06:00", None, 3300), (D("2026-12-10"), None, None, 1800)], TIMES)
    assert other.start == at(D("2026-12-10"), "06:30")                                 # another date: unaffected


def test_no_time_is_all_day():
    mon = D("2026-12-07")
    assert ET.event_times([(mon, None, None, 3600)], TIMES)[0].all_day          # Monday has no time
    assert ET.event_times([(TUE, None, None, 3600)], None)[0].all_day           # no settings
    assert ET.event_times([(TUE, None, "pm", 3600)], {**TIMES, "pm": None})[0].all_day
    assert ET.event_times([(mon, "25:00", None, 3600)], TIMES)[0].all_day       # not a time: ignored
    assert ET.event_times([(TUE, None, None, 3600)], M.EventTimes(tue="07:00"))[0].start == at(TUE, "07:00")
    s, e = ET.google_start_end(ET.EventTime(mon))
    assert (s, e) == ({"date": "2026-12-07"}, {"date": "2026-12-08"})


class Eastern(dt.tzinfo):
    """A test zone with summer time (UTC-5, UTC-4 from the second Sunday of March to the first Sunday of November)."""

    def utcoffset(self, d):
        return dt.timedelta(hours=-5) + self.dst(d)

    def dst(self, d):
        start = dt.datetime(d.year, 3, 8, 2) + dt.timedelta(days=(6 - dt.date(d.year, 3, 8).weekday()) % 7)
        end = dt.datetime(d.year, 11, 1, 2) + dt.timedelta(days=(6 - dt.date(d.year, 11, 1).weekday()) % 7)
        return dt.timedelta(hours=1) if start <= d.replace(tzinfo=None) < end else dt.timedelta(0)

    def tzname(self, d):
        return "ET"


def test_utc_offset_of_each_date_summer_time_included():
    tz = Eastern()
    assert ET.rfc3339(at(TUE, "06:30"), tz) == "2026-12-08T06:30:00-05:00"
    assert ET.rfc3339(at(D("2027-07-06"), "06:30"), tz) == "2027-07-06T06:30:00-04:00"
    # the week of the change: Sat Mar 13, 2027 is winter, Mon Mar 15 is summer time
    assert ET.rfc3339(at(D("2027-03-13"), "08:00"), tz).endswith("-05:00")
    assert ET.rfc3339(at(D("2027-03-15"), "08:00"), tz).endswith("-04:00")
    s, e = ET.google_start_end(ET.EventTime(D("2027-07-06"), at(D("2027-07-06"), "06:30"),
                                            at(D("2027-07-06"), "07:25")), tz)
    assert s == {"dateTime": "2027-07-06T06:30:00-04:00"} and e == {"dateTime": "2027-07-06T07:25:00-04:00"}
    # without a zone: this PC's rules for that date
    local = at(D("2027-07-06"), "06:30")
    off = local.astimezone().utcoffset()
    assert ET.utc_offset(local) == off and ET.rfc3339(local).startswith("2027-07-06T06:30:00")
    assert ET.rfc3339(at(TUE, "06:30"), dt.timezone(dt.timedelta(hours=5, minutes=30))).endswith("+05:30")


# ============================================================================= 13. the .ics
def test_ics_titles_and_durations_come_from_the_shared_helpers():
    ws = ws_of()
    text = ics_text(ws, STAMP)
    ev = vevents(text)
    days = days_of(ws)
    for d in days.values():
        uid = f"{ws.settings.garmin_tag}-{d.date.isoformat()}@running-plan"          # date-based UIDs (D-W191)
        assert ev[uid]["SUMMARY"] == esc(ET.event_title(d, ws.settings.garmin_prefix))
        assert ev[uid]["DESCRIPTION"] == esc(ET.event_description(d, {p.key: p for p in ws.strength_phases}))
        assert ev[uid]["DTSTART;VALUE=DATE"] == f"{d.date:%Y%m%d}" and ev[uid]["TRANSP"] == "TRANSPARENT"
    assert ev["ALEX-2026-11-23@running-plan"]["SUMMARY"].endswith(" + strength · ~1 h")


def test_ics_events_are_timed_when_times_exist():
    def mutate(d):
        d["settings"]["event_times"] = {"mon": "06:30", "tue": None, "wed": None, "thu": None, "fri": None,
                                        "sat": None, "sun": None, "pm": None}
        d["calendar"][2]["start"] = "17:15"                                  # c_q1w2e3, Wed Nov 25
    ws = ws_of(mutate)
    ev = vevents(ics_text(ws, STAMP))
    mon = ev["ALEX-2026-11-23@running-plan"]                                # Mon: the weekday's time, ~1 h
    assert (mon["DTSTART"], mon["DTEND"], mon["TRANSP"]) == ("20261123T063000", "20261123T073000", "OPAQUE")
    assert "DTSTART;VALUE=DATE" not in mon
    wed = ev["ALEX-2026-11-25@running-plan"]                                # its own start, ~50 min
    assert (wed["DTSTART"], wed["DTEND"]) == ("20261125T171500", "20261125T180500")
    sat = ev["ALEX-2026-12-05@running-plan"]                                # Sat: no time, all-day
    assert sat["DTSTART;VALUE=DATE"] == "20261205" and sat["TRANSP"] == "TRANSPARENT"


def test_ics_double_day_keeps_its_uids_and_follows_on():
    def mutate(d):
        extra = copy.deepcopy(d["calendar"][2])
        extra.update(id="c_zz000001", note=None)
        d["calendar"].append(extra)                                          # a second session on Wed Nov 25
        d["settings"]["event_times"] = {k: None for k in ET.WEEKDAY_KEYS + ("pm",)} | {"wed": "06:00"}
    ev = vevents(ics_text(ws_of(mutate), STAMP))
    first, second = ev["ALEX-2026-11-25@running-plan"], ev["ALEX-2026-11-25-2@running-plan"]
    assert (first["DTSTART"], first["DTEND"]) == ("20261125T060000", "20261125T065000")
    assert (second["DTSTART"], second["DTEND"]) == ("20261125T065000", "20261125T074000")


def test_ics_own_start_before_the_default_pushes_the_default_session():
    """Review m8: the second session (default 06:30) starts when the first (own start 06:00, ~50 min) ends."""
    def mutate(d):
        extra = copy.deepcopy(d["calendar"][2])
        extra.update(id="c_zz000001", note=None)
        d["calendar"].append(extra)                                          # a second session on Wed Nov 25
        d["calendar"][2]["start"] = "06:00"                                  # c_q1w2e3: its own start
        d["settings"]["event_times"] = {k: None for k in ET.WEEKDAY_KEYS + ("pm",)} | {"wed": "06:30"}
    ev = vevents(ics_text(ws_of(mutate), STAMP))
    first, second = ev["ALEX-2026-11-25@running-plan"], ev["ALEX-2026-11-25-2@running-plan"]
    assert (first["DTSTART"], first["DTEND"]) == ("20261125T060000", "20261125T065000")
    assert (second["DTSTART"], second["DTEND"]) == ("20261125T065000", "20261125T074000")    # not 06:30: no overlap


def test_the_reference_ics_has_the_duration_in_every_session_title():
    import golden_lib as G
    lines = unfold((G.REFERENCE / "plan.ics").read_bytes().decode("utf-8"))
    summaries = [x for x in lines if x.startswith("SUMMARY:")]
    assert summaries and all(re.search(r" · ~(\d+ min|\d+ h( \d\d)?)$", s) for s in summaries)
    assert not any(x.startswith("DTSTART:") for x in lines)                  # the sample season sets no time: all-day


# ============================================================================= data: model, schema, store
def test_model_round_trip_and_omitted_when_null():
    data = wpd_data()
    assert "google_calendar" not in data and "event_times" not in data["settings"]
    plain = json.loads(M.dumps(M.load_workspace(data)))
    assert "google_calendar" not in plain and "event_times" not in plain["settings"]
    data["settings"]["event_times"] = {k: None for k in ET.WEEKDAY_KEYS + ("pm",)} | {"tue": "06:30"}
    data["calendar"][2]["start"] = "06:45"
    data["google_calendar"] = {"calendar_id": "abc@group.calendar.google.com", "name": "ALEX – runs",
                               "account": "a@example.com", "week_notes": True, "session_notes": False}
    ws = M.load_workspace(data)
    assert ws.settings.event_times.tue == "06:30" and ws.calendar[2].start == "06:45"
    assert ws.google_calendar.name == "ALEX – runs" and ws.google_calendar.last_sync is None
    out = json.loads(M.dumps(ws))
    assert out["google_calendar"] == data["google_calendar"] and list(out)[-1] == "google_calendar"
    assert "start" not in out["calendar"][0] and out["calendar"][2]["start"] == "06:45"
    assert M.dumps(M.load_workspace(out)) == M.dumps(ws)
    out["schema"] = M.SCHEMA_VERSION                                            # no migration of its own (D-W320)
    _ws, _canon, steps = M.parse_workspace(json.dumps(out))
    assert steps == [] and _ws.google_calendar.account == "a@example.com"


def test_schema_accepts_and_refuses():
    from alex import schema_check
    good = {"calendar_id": "x", "week_notes": True, "session_notes": False}
    assert schema_check.item_errors("google_calendar", good, "GoogleCalendar") == []
    assert schema_check.item_errors("google_calendar", {**good, "token": "t"}, "GoogleCalendar")      # nothing else
    assert schema_check.item_errors("google_calendar", {"calendar_id": "x"}, "GoogleCalendar")       # options required
    entry = M.to_dict(ws_of().calendar[2])
    for bad in ("6:30", "24:00", "06:60", "0630", ""):
        assert schema_check.item_errors("calendar", {**entry, "start": bad}, "CalendarEntry"), bad
    assert schema_check.item_errors("calendar", {**entry, "start": "23:59"}, "CalendarEntry") == []


def test_start_is_not_in_a_plan_day_fingerprint():
    assert "start" not in P.FINGERPRINT_FIELDS
    e = M.to_dict(ws_of().calendar[1])
    assert P.content_hash({**e, "start": "06:30"}) == P.content_hash(e)
    assert not hasattr(M.PlanDay(), "start")                                 # plans don't know mornings


def test_store_writes_and_removes_the_optional_singleton(tmp_path):
    from alex.store import ChangeOp, Patch, Store
    st = Store(tmp_path / "d")
    st.create(wpd_data())
    gc = {"name": "ALEX – runs", "week_notes": True, "session_notes": False}
    st.apply_change(ChangeOp("Google", [Patch(("google_calendar",), None, gc)]), origin="system")
    assert json.loads((tmp_path / "d" / "workspace.json").read_text(encoding="utf-8"))["google_calendar"] == gc
    st.apply_change(ChangeOp("Google off", [Patch(("google_calendar",), None, None)]), origin="system")
    assert "google_calendar" not in json.loads((tmp_path / "d" / "workspace.json").read_text(encoding="utf-8"))
    with pytest.raises(Exception):
        st.apply_change(ChangeOp("x", [Patch(("garmin_sync",), None, None)]), origin="system")


def test_a_share_file_never_carries_the_google_calendar():
    from alex import exchange
    assert "google_calendar" in exchange.PERSONAL_KEYS


# ============================================================================= data through the API
pytest.importorskip("fastapi")
pytest.importorskip("httpx")
AI = {"X-Alex-Client": "mcp; tests"}


def entry(env, eid):
    return env.get(f"/api/calendar/{eid}").json()


def resolved(env, eid):
    return next(e for e in env.get("/api/calendar", params={"resolved": "true"}).json() if e["id"] == eid)


def test_a_session_start_is_saved_display_only_and_checked(wpd_env):
    e = entry(wpd_env, "c_q1w2e3")
    h0 = resolved(wpd_env, "c_q1w2e3")["hash"]
    r = wpd_env.put("/api/calendar/c_q1w2e3", {**e, "start": "06:30"})
    assert r.status_code == 200, r.text
    assert entry(wpd_env, "c_q1w2e3")["start"] == "06:30"
    assert resolved(wpd_env, "c_q1w2e3")["hash"] == h0                       # never sent to Garmin
    for bad in ("6:30", "25:00", "morning"):
        r = wpd_env.put("/api/calendar/c_q1w2e3", {**e, "start": bad})
        assert r.status_code == 422, (bad, r.text)
    r = wpd_env.put("/api/calendar/c_q1w2e3", {**entry(wpd_env, "c_q1w2e3"), "start": None})
    assert r.status_code == 200 and "start" not in json.loads(wpd_env.file_bytes())["calendar"][2]


def test_start_travels_with_move_and_copy(wpd_env):
    e = entry(wpd_env, "c_q1w2e3")
    wpd_env.put("/api/calendar/c_q1w2e3", {**e, "start": "18:40", "slot": "pm"})
    r = wpd_env.post("/api/calendar/bulk", {"label": "m", "ops": [{"op": "move", "id": "c_q1w2e3", "move_days": 1}]})
    assert r.status_code == 200, r.text
    moved = entry(wpd_env, "c_q1w2e3")
    assert (moved["date"], moved["start"], moved["slot"]) == ("2026-11-26", "18:40", "pm")
    r = wpd_env.post("/api/calendar/bulk", {"label": "c", "ops": [{"op": "create", "entry": {**moved, "id": "",
                                                                                              "date": "2026-11-28"}}]})
    assert r.status_code == 200, r.text
    (copy_id,) = r.json()["created"]
    assert entry(wpd_env, copy_id)["start"] == "18:40"


def test_a_frozen_session_may_change_its_start_only(wpd_env):
    e = entry(wpd_env, "c_3k9x2m")
    assert e["frozen"]
    r = wpd_env.put("/api/calendar/c_3k9x2m", {**e, "start": "07:00"})
    assert r.status_code == 200, r.text
    assert entry(wpd_env, "c_3k9x2m")["start"] == "07:00"
    r = wpd_env.put("/api/calendar/c_3k9x2m", {**e, "start": "07:30", "km": 12})
    assert r.status_code == 409


def test_settings_event_times(wpd_env):
    s = wpd_env.get("/api/settings").json()
    assert s.get("event_times") is None
    times = {k: None for k in ET.WEEKDAY_KEYS + ("pm",)} | {"tue": "06:30", "pm": "18:00"}
    r = wpd_env.put("/api/settings", {**s, "event_times": times})
    assert r.status_code == 200, r.text
    assert json.loads(wpd_env.file_bytes())["settings"]["event_times"] == times
    r = wpd_env.put("/api/settings", {**s, "event_times": {**times, "wed": "7:00"}})
    assert r.status_code == 422, r.text
    r = wpd_env.put("/api/settings", {**s, "event_times": {k: None for k in times}})        # all empty: left out
    assert r.status_code == 200 and "event_times" not in json.loads(wpd_env.file_bytes())["settings"]
    # the .ics download follows the settings
    wpd_env.put("/api/settings", {**s, "event_times": times})
    ev = vevents(wpd_env.get("/api/export/ics").text)
    assert "DTSTART" not in ev["ALEX-2026-11-23@running-plan"]               # Monday: no time
    wpd_env.put("/api/settings", {**wpd_env.get("/api/settings").json(),
                                  "event_times": {**times, "mon": "05:50"}})
    ev = vevents(wpd_env.get("/api/export/ics").text)
    assert ev["ALEX-2026-11-23@running-plan"]["DTSTART"] == "20261123T055000"


def test_the_ai_batch_may_set_a_start(wpd_env):
    def batch(ops):
        p = wpd_env.post("/api/batch/preview", {"label": "b", "ops": ops, "strict": True}, headers=AI).json()
        return p
    p = batch([{"op": "edit_session", "id": "c_q1w2e3", "fields": {"start": "06:15"}},
               {"op": "add_session", "date": "2026-11-27", "workout": "wo_ga", "km": 8, "start": "12:00"}])
    assert p["refused"] == [], p["refused"]
    r = wpd_env.post("/api/batch/apply", {"preview_id": p["preview_id"]}, headers={**AI, "If-Match": p["etag"]})
    assert r.status_code == 200, r.text
    cal = {e["id"]: e for e in wpd_env.calendar()}
    assert cal["c_q1w2e3"]["start"] == "06:15"
    assert [e["start"] for e in cal.values() if e["date"] == "2026-11-27"] == ["12:00"]
    p = batch([{"op": "edit_session", "id": "c_q1w2e3", "fields": {"start": "6am"}}])
    assert p["refused"], p
