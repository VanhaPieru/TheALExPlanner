"""QoL-19 (docs/data-model.md#sessions-days-and-weeks, D-W286, D-W287): week notes.

A note belongs to a Mon-Sun week and follows the week label rule: a note typed on the calendar (``calendar_weeks``)
wins, else the sessions' ``week_note`` (copied from ``plans[].week_notes`` on apply). Runs on the tracked fixture
workspace (``wpd_env``, the conftest clock: Oct 22, 2026); no Garmin. The reference output (a season without week notes) is
checked by ``test_golden_workspace.py``.
"""
import copy
import datetime as dt
import json

import pytest

from alex import ics as ICS
from alex import model as M
from alex import plans as P
from alex.exports import ics_text, ics_stamp, week_note_events
from alex.ops import week_texts_cheap

from conftest import wpd_data

NOTE = "Tune-up 10K Sat: no long run"
TINY = {"id": "", "name": "Notes plan", "sport": "run", "weeks": 3, "anchor": "start", "week_labels": ["A", "B", None],
        "week_notes": [None, NOTE, "Second\nline"],
        "days": [{"week": w, "weekday": wd, "workout": "wo_ga", "km": 8 + w} for w in (1, 2, 3) for wd in ("Tue", "Sun")]}


def ws_of(data=None):
    ws, _d, _s = M.parse_workspace(M.dumps(data or wpd_data()).encode("utf-8"))
    return ws


def mws(env):
    """The server's workspace as the model (what the exports read)."""
    return ws_of(env.ws())


def make(env, body=TINY, anchor_date="2028-01-03", **kw):
    pid = env.post("/api/plans", body)
    assert pid.status_code in (200, 201), pid.text
    pid = pid.json()["id"]
    r = env.post(f"/api/plans/{pid}/apply", {"anchor_date": anchor_date, "anchor": body["anchor"], **kw})
    assert r.status_code == 200, r.text
    return pid, r.json()["instance"]["id"]


def sessions(env, iid):
    return sorted((e for e in env.calendar() if e["from_plan"] and e["from_plan"]["instance"] == iid), key=lambda e: e["date"])


def week(env, monday):
    rows = env.get("/api/weeks", params={"from": monday, "to": monday}).json()
    return next(w for w in rows if w["week_start"] == monday)


# ----------------------------------------------------------------------------- typed on the calendar
def test_a_typed_note_is_written_read_cleared_and_undone(wpd_env):
    mon = "2027-03-01"                                                       # an empty week
    assert week(wpd_env, mon)["note"] is None
    r = wpd_env.put(f"/api/weeks/{mon}", {"note": "  Away Wed-Fri\nruns by feel  "})
    assert r.status_code == 200 and r.json()["note"] == "Away Wed-Fri\nruns by feel"      # trimmed, line break kept
    assert week(wpd_env, mon)["note"] == "Away Wed-Fri\nruns by feel"
    assert next(w for w in mws(wpd_env).calendar_weeks if w.week_start == mon).note == "Away Wed-Fri\nruns by feel"
    assert wpd_env.get("/api/changes").json()["undo_label"] == f"Edit the week of {mon}"
    # a body that leaves the note out (an older caller) keeps it; a null or blank clears it
    r = wpd_env.put(f"/api/weeks/{mon}", {"label": "Away"})
    assert r.json()["note"] == "Away Wed-Fri\nruns by feel" and r.json()["label"] == "Away"
    r = wpd_env.put(f"/api/weeks/{mon}", {"label": "Away", "note": None})
    assert r.json()["note"] is None and r.json()["label"] == "Away"
    wpd_env.put(f"/api/weeks/{mon}", {"label": "Away", "note": "again"})
    # label, phase and note all blank removes the row
    assert wpd_env.put(f"/api/weeks/{mon}", {"label": "", "phase": " ", "note": ""}).json()["note"] is None
    assert not any(w.week_start == mon for w in mws(wpd_env).calendar_weeks)
    # undo steps back through the writes
    assert wpd_env.post("/api/undo").status_code == 200
    assert week(wpd_env, mon)["note"] == "again"


def test_a_note_is_at_most_500_characters(wpd_env):
    mon = "2027-03-01"
    assert wpd_env.put(f"/api/weeks/{mon}", {"note": "x" * 500}).status_code == 200
    assert wpd_env.put(f"/api/weeks/{mon}", {"note": "x" * 501}).status_code == 422
    assert len(week(wpd_env, mon)["note"]) == 500
    # the validator says it too, for a file edited by hand (calendar week, plan week and session)
    data = wpd_data()
    data["calendar_weeks"].append({"week_start": "2027-03-01", "note": "y" * 501})
    data["plans"][0]["week_notes"] = [None, "z" * 501]
    data["calendar"][0]["week_note"] = "w" * 501
    from alex.validate import validate
    fields = {(i.where.kind, i.where.field) for i in validate(ws_of(data)) if i.severity == "error"}
    assert {("week", "note"), ("plan", "week_notes.1"), ("calendar", "week_note")} <= fields
    data["plans"][0]["week_notes"] = ["a", "b", "c", "d", "e", "f", "g"]
    assert any(i.where.field == "week_notes" and i.severity == "warning" for i in validate(ws_of(data)))


# ----------------------------------------------------------------------------- the plan's note travels like the label
def test_apply_copies_the_plans_week_notes_and_a_typed_note_wins_and_clears_back(wpd_env):
    pid, iid = make(wpd_env)
    s = sessions(wpd_env, iid)
    assert [e["week_note"] for e in s] == [None, None, NOTE, NOTE, "Second\nline", "Second\nline"]
    assert [e["week"] for e in s] == ["A", "A", "B", "B", None, None]                   # the label rule, side by side
    w2 = s[2]["date"]
    mon2 = (dt.date.fromisoformat(w2) - dt.timedelta(days=dt.date.fromisoformat(w2).weekday())).isoformat()
    assert week(wpd_env, mon2)["note"] == NOTE
    wpd_env.put(f"/api/weeks/{mon2}", {"note": "Mine instead"})
    assert week(wpd_env, mon2)["note"] == "Mine instead"                                # typed wins
    assert all(e["week_note"] == NOTE for e in sessions(wpd_env, iid)[2:4])             # the sessions keep the plan's
    wpd_env.put(f"/api/weeks/{mon2}", {"note": ""})                                     # clearing goes back to the plan's
    assert week(wpd_env, mon2)["note"] == NOTE


def test_a_day_shift_keeps_the_note_with_its_plan_week(wpd_env):
    pid, iid = make(wpd_env, day_shift=1)                                               # Sunday -> the next Monday
    s = sessions(wpd_env, iid)
    assert [e["week_note"] for e in s] == [None, None, NOTE, NOTE, "Second\nline", "Second\nline"]
    sun1 = dt.date.fromisoformat(s[1]["date"])                                          # plan week 1's Sunday, now Mon of week 2
    mon = sun1                                                                          # shifted: Mon Jan 10
    assert mon.weekday() == 0
    # calendar week 2 (starting there) holds week 2's Tuesday and Sunday-shifted-into-week-3: the note is week 2's own
    assert week(wpd_env, mon.isoformat())["note"] == NOTE


def test_update_from_plan_compares_the_note_and_fingerprints_without_notes_are_unchanged(wpd_env):
    plain = copy.deepcopy(TINY)
    plain.pop("week_notes")
    pid, iid = make(wpd_env, plain)
    assert all(e["week_note"] is None for e in sessions(wpd_env, iid))
    # a session without a note hashes as before QoL-19 (week_note absent from the fingerprint)
    plan = M.from_dict(M.Plan, wpd_env.get(f"/api/plans/{pid}").json())
    day = plan.days[0]
    old = P.FINGERPRINT_FIELDS[:-1]
    content = P.day_content(plan, day)
    import hashlib
    legacy = P._canon({k: content.get(k) for k in old})
    want = hashlib.sha1(json.dumps(legacy, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode()).hexdigest()[:16]
    assert P.day_hash(plan, day) == want
    inst = lambda: next(r for r in wpd_env.get("/api/calendar/instances").json() if r["instance"]["id"] == iid)
    assert inst()["plan_changed"] is False
    # the plan gains a note: the calendar's sessions are offered the change
    body = wpd_env.get(f"/api/plans/{pid}").json()
    body["week_notes"] = [NOTE]
    assert wpd_env.put(f"/api/plans/{pid}", body).status_code == 200
    assert inst()["plan_changed"] is True
    pv = wpd_env.post(f"/api/calendar/instances/{iid}/preview-update-from-plan", {}).json()
    assert pv["counts"]["changed"] == 2 and all(r["fields"] == {"week_note": [None, NOTE]} for r in pv["rows"])
    assert wpd_env.post(f"/api/calendar/instances/{iid}/update-from-plan", {}).status_code == 200
    assert [e["week_note"] for e in sessions(wpd_env, iid)] == [NOTE, NOTE, None, None, None, None]
    assert week(wpd_env, "2028-01-03")["note"] == NOTE


def test_plan_from_calendar_builds_week_notes_like_labels(wpd_env):
    pid, iid = make(wpd_env)
    s = sessions(wpd_env, iid)
    r = wpd_env.post("/api/plans/from-calendar", {"from": s[0]["date"], "to": s[-1]["date"], "name": "Notes again"})
    assert r.status_code == 201, r.text
    plan = r.json()
    assert plan["week_labels"] == ["A", "B", None] and plan["week_notes"] == [None, NOTE, "Second\nline"]
    # a calendar without notes gives a plan without the key (the file is the same as before)
    pid2, _ = make(wpd_env, {**TINY, "name": "Plain", "week_notes": None}, anchor_date="2029-01-01")
    r = wpd_env.post("/api/plans/from-calendar", {"from": "2029-01-01", "to": "2029-01-21", "name": "Plain again"})
    assert r.json().get("week_notes") is None


def test_the_pure_plan_from_calendar_keeps_the_first_note_of_a_week():
    es = [M.CalendarEntry(id="a", date="2027-03-01", sport="run", workout="wo_ga", km=5, week_note="One"),
          M.CalendarEntry(id="b", date="2027-03-03", sport="run", workout="wo_ga", km=5, week_note="Two"),
          M.CalendarEntry(id="c", date="2027-03-09", sport="run", workout="wo_ga", km=5)]
    out = P.plan_from_calendar(es, plan_id="p", name="P", sport="run")
    assert out.plan.week_notes == ["One", None]
    assert any("week note" in w for w in out.warnings)


def test_a_frozen_session_keeps_its_week_note_editable_and_the_rest_is_not(wpd_env):
    past = "c_3k9x2m"                                                                   # frozen, 2026-11-01
    f = wpd_env.get(f"/api/calendar/{past}").json()
    r = wpd_env.put(f"/api/calendar/{past}", {**f, "week_note": "Race week"})
    assert r.status_code == 200 and r.json()["week_note"] == "Race week" and r.json()["frozen"] is True
    assert wpd_env.put(f"/api/calendar/{past}", {**f, "week_note": "Race week", "km": f["km"] + 1}).status_code in (409, 422)


# ----------------------------------------------------------------------------- share files (D-W290)
def test_a_share_export_carries_plan_notes_never_calendar_notes(wpd_env):
    from alex import exchange as X
    pid, iid = make(wpd_env)
    wpd_env.put("/api/weeks/2027-03-01", {"note": "private"})
    out = X.export_bundle(mws(wpd_env), [], [], [pid], True, dt.datetime(2026, 10, 22, tzinfo=dt.timezone.utc))
    text = json.dumps(out)
    assert out["schema"] == 4 and out["plans"][0]["week_notes"] == [None, NOTE, "Second\nline"]
    assert "private" not in text and '"week_note"' not in text and "calendar" not in out


# ----------------------------------------------------------------------------- .ics
def test_week_summary_cuts_the_first_line():
    assert ICS.week_summary("M 16", NOTE) == "M 16 · " + NOTE
    assert ICS.week_summary(None, "Away\nsecond line") == "Week note: Away"
    long = ICS.week_summary("M 1", "x" * 80)
    assert long == "M 1 · " + "x" * 59 + "…"


def test_ics_text_escaping_treats_crlf_and_a_lone_cr_as_a_line_break():
    """Fix pack 2 m11: a CR in a week or session note (share file, API, AI) used to reach the .ics as a bare CR."""
    assert ICS.esc("a\r\nb\rc\nd") == "a\\nb\\nc\\nd"
    assert ICS.esc("x; y, z\\") == "x\\; y\\, z\\\\"


def test_week_and_session_notes_with_crlf_give_a_valid_ics():
    ws = ws_of()
    ws.calendar_weeks.append(M.CalendarWeek(week_start="2026-11-23", note="Week line 1\r\nline 2\rline 3"))
    e = next(x for x in sorted(ws.calendar, key=lambda x: x.date) if x.date >= "2026-10-22" and not x.frozen)
    e.note = "Day line 1\r\nline 2"
    text = ics_text(ws, ics_stamp(dt.datetime(2026, 10, 22, 9, 0, tzinfo=dt.timezone.utc)))
    assert "\r" not in text.replace("\r\n", "")                                      # no bare CR
    flat = text.replace("\r\n ", "")
    assert "Week line 1\\nline 2\\nline 3" in flat and "Day line 1\\nline 2" in flat


def ics_events(text):
    return [b for b in text.replace("\r\n ", "").split("BEGIN:VEVENT")[1:] if "-week-" in b]


def test_the_ics_has_one_all_day_event_across_each_week_that_has_a_note(wpd_env):
    ws = mws(wpd_env)
    stamp = ics_stamp(dt.datetime(2026, 10, 22, 9, 0, tzinfo=dt.timezone.utc))
    assert ics_events(ics_text(ws, stamp)) == []                                        # no notes: no new events
    tag = ws.settings.garmin_tag
    wpd_env.put("/api/weeks/2026-11-23", {"label": "10K 4", "phase": "Base", "note": "Hard, with a ; and , and\nline 2"})
    wpd_env.put("/api/weeks/2027-03-01", {"note": "x" * 120})
    text = ics_text(mws(wpd_env), stamp)
    a, b = ics_events(text)
    assert f"UID:{tag}-week-2026-11-23@running-plan" in a
    assert "DTSTART;VALUE=DATE:20261123" in a and "DTEND;VALUE=DATE:20261130" in a        # Monday to the next Monday
    assert "SUMMARY:10K 4 · Hard\\, with a \\; and \\, and" in a
    assert "DESCRIPTION:Hard\\, with a \\; and \\, and\\nline 2" in a
    assert "CATEGORIES:Note" in a and "TRANSP:TRANSPARENT" in a
    assert f"UID:{tag}-week-2027-03-01@running-plan" in b and "SUMMARY:Week note: " + "x" * 59 + "…" in b
    assert all(len(line.encode()) <= 75 for line in text.split("\r\n"))                # folded
    # the range download keeps a week that overlaps the range
    got = lambda lo, hi: [m for m in (x[0] for x in week_note_events(mws(wpd_env), lo, hi))]
    d = dt.date
    assert got(d(2026, 11, 29), d(2026, 11, 29)) == [d(2026, 11, 23)]                   # the Sunday of the week
    assert got(d(2026, 11, 30), d(2027, 2, 1)) == [] and got(None, d(2026, 12, 1)) == [d(2026, 11, 23)]
    r = wpd_env.get("/api/export/ics", params={"from": "2027-03-03", "to": "2027-03-04"})
    assert r.status_code == 200 and len(ics_events(r.text)) == 1


def test_a_plan_note_reaches_the_ics_through_the_sessions(wpd_env):
    pid, iid = make(wpd_env)
    got = week_note_events(mws(wpd_env))
    assert [(m.isoformat(), n) for m, _l, _p, n in got] == [("2028-01-10", NOTE), ("2028-01-17", "Second\nline")]
    assert got[0][1] == "B"                                                             # the label heads the title
    assert week_texts_cheap(mws(wpd_env))[dt.date(2028, 1, 10)]["note"] == NOTE
