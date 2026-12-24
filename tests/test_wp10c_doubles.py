"""WP10c: doubles, the occupied-day choices, the time-of-day slot and save back row by row.

- D-W188: no limit on sessions per day, any sport (calendar writes, plan days, apply / shift / update, validation);
- D-W189: a plan day landing on a date that already has a session: add alongside (the dialogs' default), replace,
  skip or move; the final race day stays protected;
- D-W190: the optional ``slot`` (am / pm) orders a day's sessions, travels with apply / shift / copy / update / save
  back / plan from calendar, and never reaches Garmin (the hash doesn't change);
- D-W191: ``.ics`` UIDs: a day's first event keeps ``{tag}-{date}@…``, the next ones get ``-2``, ``-3``;
- D-W193: save back lists edits (ticked), deleted sessions and hand-added sessions (unticked); only ticked rows go.

Runs on the sample season (the conftest clock says Oct 22, 2026)."""
import copy
import datetime as dt
import re

import pytest

pytest.importorskip("fastapi")
pytest.importorskip("httpx")

import fakes  # noqa: E402

D = dt.date.fromisoformat
FREE = "2029-03-05"                         # a Monday far after every plan of the season


def session(env, date, km=8, workout="wo_ga", **extra):
    r = env.post("/api/calendar", {"date": date, "sport": "run", "workout": workout, "km": km, **extra})
    assert r.status_code == 201, r.text
    return r.json()


def on(env, date):
    return env.get("/api/calendar", params={"from": date, "to": date}).json()


def new_plan(env, days, weeks=2, anchor="start", name="Doubles"):
    body = {"id": "", "name": name, "sport": "run", "weeks": weeks, "anchor": anchor, "week_labels": [None] * weeks,
            "days": days}
    r = env.post("/api/plans", body)
    assert r.status_code == 201, r.text
    return r.json()


def apply(env, pid, anchor_date, anchor="start", **kw):
    return env.post(f"/api/plans/{pid}/apply", {"anchor_date": anchor_date, "anchor": anchor, **kw})


def preview(env, pid, anchor_date, anchor="start", **kw):
    r = env.post(f"/api/plans/{pid}/preview-apply", {"anchor_date": anchor_date, "anchor": anchor, **kw})
    assert r.status_code == 200, r.text
    return r.json()


def of(env, iid):
    return [e for e in env.calendar() if e["from_plan"] and e["from_plan"]["instance"] == iid]


# ----------------------------------------------------------------------------- calendar: doubles and slots
def test_two_sessions_on_one_day_create_move_copy_and_order_by_slot(env):
    a = session(env, FREE, slot="pm")
    b = session(env, FREE)                                         # any time
    c = session(env, FREE, km=5, slot="am")
    assert [e["id"] for e in on(env, FREE)] == [c["id"], b["id"], a["id"]]          # am, any, pm
    other = session(env, "2029-03-07")
    r = env.put(f"/api/calendar/{other['id']}", {**other, "date": FREE})                # a drag onto the double day
    assert r.status_code == 200 and len(on(env, FREE)) == 4
    r = env.post("/api/calendar/bulk", {"label": "copy", "ops": [{"op": "create", "entry": {**a, "id": "", "date": "2029-03-06"}},
                                                                 {"op": "create", "entry": {**c, "id": "", "date": "2029-03-06"}}]})
    assert r.status_code == 200 and [e["slot"] for e in on(env, "2029-03-06")] == ["am", "pm"]    # the slot travels
    weeks = env.get("/api/weeks", params={"from": FREE, "to": FREE}).json()
    assert weeks[0]["workouts"] == 6                                                    # every session counts
    assert env.get("/api/validate").json()["errors"] == 0


def test_the_slot_never_reaches_garmin(env):
    a = session(env, FREE)
    before = next(r for r in env.get("/api/calendar", params={"from": FREE, "to": FREE, "resolved": "true"}).json())
    env.put(f"/api/calendar/{a['id']}", {**a, "slot": "pm"})
    after = next(r for r in env.get("/api/calendar", params={"from": FREE, "to": FREE, "resolved": "true"}).json())
    assert after["slot"] == "pm" and after["hash"] == before["hash"] and after["name"] == before["name"]


def test_a_frozen_session_may_change_its_slot(env):
    f = next(e for e in env.calendar() if e["frozen"])
    r = env.put(f"/api/calendar/{f['id']}", {**f, "slot": "am"})
    assert r.status_code == 200 and r.json()["slot"] == "am" and r.json()["frozen"]


def test_ics_keeps_a_single_days_uid_and_gives_a_double_unique_ones(env):
    single = session(env, "2029-03-07")
    a = session(env, FREE, slot="am")
    b = session(env, FREE, slot="pm")
    text = env.get("/api/export/ics", params={"from": FREE, "to": "2029-03-07"}).text
    uids = re.findall(r"UID:(\S+)", text)
    tag = env.ws()["settings"]["garmin_tag"]
    assert uids == [f"{tag}-2029-03-05@running-plan", f"{tag}-2029-03-05-2@running-plan", f"{tag}-2029-03-07@running-plan"]
    assert len(set(uids)) == len(uids) and single and a and b


# ----------------------------------------------------------------------------- plans with doubles
def test_a_plan_with_two_days_on_one_cell_applies_as_two_sessions(env):
    p = new_plan(env, [{"week": 1, "weekday": "Tue", "workout": "wo_ga", "km": 10, "slot": "pm"},
                       {"week": 1, "weekday": "Tue", "workout": "wo_ga", "km": 5, "slot": "am"},
                       {"week": 2, "weekday": "Thu", "workout": "wo_ga", "km": 8}])
    assert env.get("/api/validate").json()["errors"] == 0
    r = apply(env, p["id"], FREE)
    assert r.status_code == 200, r.text
    tue = on(env, "2029-03-06")
    assert [(e["km"], e["slot"]) for e in tue] == [(5, "am"), (10, "pm")]
    names = env.get(f"/api/plans/{p['id']}/resolved").json()
    assert [n["day"] for n in names][:2] == [p["days"][1]["id"], p["days"][0]["id"]]       # the cell's days by slot


def test_apply_onto_an_occupied_day_add_replace_or_skip(env):
    p = new_plan(env, [{"week": 1, "weekday": "Tue", "workout": "wo_ga", "km": 10}])
    mine = session(env, "2029-03-06", km=6)
    pv = preview(env, p["id"], FREE)
    assert [(c["kind"], c["choices"][0], c["existing_ids"]) for c in pv["conflicts"]] == [("existing_entry", "add", [mine["id"]])]
    pv = preview(env, p["id"], FREE, on_conflict="add")                 # the dialogs' default
    assert pv["conflicts"] == [] and pv["added_alongside"] == 1
    assert [(o["action"], o["existing_ids"], o["lands"]) for o in pv["occupied"]] == [("add", [mine["id"]], "2029-03-06")]
    assert pv["entries"][0]["alongside"] == [mine["id"]]
    assert apply(env, p["id"], FREE, on_conflict="add").status_code == 200
    assert {e["id"] for e in on(env, "2029-03-06")} >= {mine["id"]} and len(on(env, "2029-03-06")) == 2
    env.post("/api/undo")
    assert apply(env, p["id"], FREE, on_conflict="replace").status_code == 200
    assert [e["km"] for e in on(env, "2029-03-06")] == [10]
    env.post("/api/undo")
    r = apply(env, p["id"], FREE, on_conflict="skip")
    assert r.status_code == 200 and [e["id"] for e in on(env, "2029-03-06")] == [mine["id"]]
    env.post("/api/undo")
    # a decision per day wins over the default
    r = apply(env, p["id"], FREE, on_conflict="skip", decisions=[{"conflict": p["days"][0]["id"], "action": "add"}])
    assert r.status_code == 200 and len(on(env, "2029-03-06")) == 2


def test_replace_takes_every_session_of_that_sport_on_the_date(env):
    p = new_plan(env, [{"week": 1, "weekday": "Tue", "workout": "wo_ga", "km": 10}])
    a, b = session(env, "2029-03-06", km=6, slot="am"), session(env, "2029-03-06", km=7, slot="pm")
    pv = preview(env, p["id"], FREE, on_conflict="replace")
    assert pv["replaced"] == 2 and pv["entries"][0]["replaces_all"] == [a["id"], b["id"]]
    assert apply(env, p["id"], FREE, on_conflict="replace").status_code == 200
    assert [e["km"] for e in on(env, "2029-03-06")] == [10]


def test_a_move_to_an_occupied_date_goes_beside_it_whatever_the_default(env):
    """WP10c review (finding 6): a move_to decision chose its date; when that date has a session too, the day is added
    beside it (never skipped or replacing there by the default of the other days), and the row keeps the first date."""
    p = new_plan(env, [{"week": 1, "weekday": "Tue", "workout": "wo_ga", "km": 10}])
    first, second = session(env, "2029-03-06", km=6), session(env, "2029-03-08", km=7)
    move = [{"conflict": p["days"][0]["id"], "action": "move_to", "date": "2029-03-08"}]
    for default in ("skip", "replace"):
        pv = preview(env, p["id"], FREE, on_conflict=default, decisions=move)
        assert pv["conflicts"] == [] and pv["skipped"] == [] and pv["replaced"] == 0
        row = pv["occupied"][0]
        assert (row["date"], row["action"], row["lands"], row["existing_ids"]) == ("2029-03-06", "move_to", "2029-03-08", [first["id"]])
        assert apply(env, p["id"], FREE, on_conflict=default, decisions=move).status_code == 200
        assert {e["id"] for e in on(env, "2029-03-08")} >= {second["id"]} and len(on(env, "2029-03-08")) == 2
        assert [e["id"] for e in on(env, "2029-03-06")] == [first["id"]]
        env.post("/api/undo")


def test_a_days_own_choice_stands_when_another_day_replaces_the_sessions_there(env):
    """WP10c review (finding 8): two plan days on one occupied date, one replaces, the other was told to skip: it is
    skipped and stays listed, instead of being placed silently once the sessions are gone."""
    p = new_plan(env, [{"week": 1, "weekday": "Tue", "workout": "wo_ga", "km": 10, "slot": "am"},
                       {"week": 1, "weekday": "Tue", "workout": "wo_ga", "km": 5, "slot": "pm"}])
    mine = session(env, "2029-03-06", km=6)
    a, b = p["days"][0]["id"], p["days"][1]["id"]
    decisions = [{"conflict": a, "action": "replace"}, {"conflict": b, "action": "skip"}]
    pv = preview(env, p["id"], FREE, on_conflict="add", decisions=decisions)
    assert pv["skipped"] == [b] and {o["key"]: o["action"] for o in pv["occupied"]} == {a: "replace", b: "skip"}
    assert apply(env, p["id"], FREE, on_conflict="add", decisions=decisions).status_code == 200
    assert [e["km"] for e in on(env, "2029-03-06")] == [10] and mine["id"] not in {e["id"] for e in on(env, "2029-03-06")}
    env.post("/api/undo")
    # without a choice of its own, the second day simply goes beside the first
    pv = preview(env, p["id"], FREE, on_conflict="add", decisions=decisions[:1])
    assert pv["skipped"] == [] and len(pv["entries"]) == 2


def test_shift_onto_an_occupied_day_adds_alongside_and_keeps_the_slot(env):
    p = new_plan(env, [{"week": 1, "weekday": "Tue", "workout": "wo_ga", "km": 10, "slot": "pm"},
                       {"week": 2, "weekday": "Thu", "workout": "wo_ga", "km": 8}])
    iid = apply(env, p["id"], FREE).json()["instance"]["id"]
    mine = session(env, "2029-03-07", km=6)                                   # where +1 puts the Tuesday
    r = env.post(f"/api/calendar/instances/{iid}/preview-shift", {"day_shift": 1})
    assert [c["kind"] for c in r.json()["conflicts"]] == ["existing_entry"] and "add" in r.json()["conflicts"][0]["choices"]
    r = env.post(f"/api/calendar/instances/{iid}/preview-shift", {"day_shift": 1, "on_conflict": "add"})
    assert r.json()["conflicts"] == [] and r.json()["occupied"][0]["action"] == "add"
    r = env.post(f"/api/calendar/instances/{iid}/shift", {"day_shift": 1, "on_conflict": "add"})
    assert r.status_code == 200, r.text
    day = on(env, "2029-03-07")
    assert len(day) == 2 and mine["id"] in {e["id"] for e in day}
    assert next(e for e in day if e["from_plan"])["slot"] == "pm"


def test_the_final_race_day_stays_protected_but_a_double_on_it_is_fine(env):
    p = new_plan(env, [{"week": 1, "weekday": "Sat", "workout": "wo_ga", "km": 5},
                       {"week": 2, "weekday": "Sun", "workout": "wo_ga", "km": 4, "slot": "am"},
                       {"week": 2, "weekday": "Sun", "workout": "wo_ga", "km": 21, "slot": "pm", "race": "final"},
                       {"week": 2, "weekday": "Sat", "workout": "wo_ga", "km": 6}], anchor="race")
    race = "2029-03-18"
    pv = preview(env, p["id"], race, anchor="race")
    assert pv["conflicts"] == [] and len([e for e in pv["entries"] if e["entry"]["date"] == race]) == 2
    pv = preview(env, p["id"], race, anchor="race", day_shift=1, on_conflict="add")      # Sat -> Sun = race day
    assert [(c["kind"], c["weekday"]) for c in pv["conflicts"]] == [("on_race_day", "Sat")]
    r = apply(env, p["id"], race, anchor="race", day_shift=1, on_conflict="add")
    assert r.status_code == 422                                                  # never settled by a default


def test_plan_from_calendar_keeps_a_double_day(env):
    session(env, FREE, km=5, slot="am")
    session(env, FREE, km=12, slot="pm")
    session(env, "2029-03-08", km=8)
    r = env.post("/api/plans/from-calendar", {"from": FREE, "to": "2029-03-11", "name": "From doubles", "races": {FREE: "tune_up"}})
    assert r.status_code == 201, r.text
    days = r.json()["days"]
    mon = [d for d in days if (d["week"], d["weekday"]) == (1, "Mon")]
    assert [(d["km"], d["slot"]) for d in mon] == [(5, "am"), (12, "pm")]
    assert [d.get("race") for d in mon] == [None, "tune_up"]                     # the longest session is the race


def test_update_from_plan_adds_a_second_day_to_a_cell(env):
    p = new_plan(env, [{"week": 1, "weekday": "Tue", "workout": "wo_ga", "km": 10},
                       {"week": 2, "weekday": "Thu", "workout": "wo_ga", "km": 8}])
    iid = apply(env, p["id"], FREE).json()["instance"]["id"]
    plan = env.get(f"/api/plans/{p['id']}").json()
    plan["days"].append({"week": 1, "weekday": "Tue", "workout": "wo_ga", "km": 4, "slot": "am"})
    assert env.put(f"/api/plans/{p['id']}", plan).status_code == 200
    pv = env.post(f"/api/calendar/instances/{iid}/preview-update-from-plan", {"on_conflict": "add"}).json()
    assert pv["counts"]["added"] == 1 and pv["conflicts"] == []
    r = env.post(f"/api/calendar/instances/{iid}/update-from-plan", {"on_conflict": "add"})
    assert r.status_code == 200, r.text
    assert [(e["km"], e["slot"]) for e in on(env, "2029-03-06")] == [(4, "am"), (10, None)]
    # a slot changed in the plan reaches the session like any other field
    plan = env.get(f"/api/plans/{p['id']}").json()
    next(d for d in plan["days"] if d["km"] == 10)["slot"] = "pm"
    env.put(f"/api/plans/{p['id']}", plan)
    pv = env.post(f"/api/calendar/instances/{iid}/preview-update-from-plan", {}).json()
    assert [r["fields"] for r in pv["rows"]] == [{"slot": [None, "pm"]}]


# ----------------------------------------------------------------------------- save back, row by row (D-W193)
def test_save_back_lists_edits_deleted_and_hand_added_sessions(env):
    p = new_plan(env, [{"week": 1, "weekday": "Tue", "workout": "wo_ga", "km": 10},
                       {"week": 1, "weekday": "Thu", "workout": "wo_ga", "km": 8},
                       {"week": 2, "weekday": "Tue", "workout": "wo_ga", "km": 9}])
    iid = apply(env, p["id"], FREE).json()["instance"]["id"]
    ss = {e["from_plan"]["day"]: e for e in of(env, iid)}
    tue, thu, tue2 = (d["id"] for d in p["days"])
    env.put(f"/api/calendar/{ss[tue]['id']}", {**ss[tue], "km": 11, "slot": "am"})          # an edit
    env.delete(f"/api/calendar/{ss[thu]['id']}")                                            # deleted
    hand = session(env, "2029-03-06", km=3, slot="pm")                                     # a double, by hand
    session(env, "2029-04-30", km=3)                                                       # outside the plan's weeks
    body = {"instance": iid, "mode": "overwrite"}
    rows = env.post(f"/api/plans/{p['id']}/preview-save-from-instance", body).json()["diff"]
    got = [(r["change"], r["key"], r["ticked"], r["week"], r["weekday"]) for r in rows]
    assert got == [("changed", tue, True, 1, "Tue"), ("removed", thu, False, 1, "Thu"),
                   ("added", hand["id"], False, 1, "Tue")]
    assert rows[0]["fields"] == {"km": [10, 11], "slot": [None, "am"]}
    # the default writes the edit only
    r = env.post(f"/api/plans/{p['id']}/save-from-instance", {**body, "confirm": True})
    assert r.status_code == 200 and len(r.json()["plan"]["days"]) == 3
    env.post("/api/undo")
    # every row ticked: the deleted day goes, the hand-added session becomes a plan day linked to it
    r = env.post(f"/api/plans/{p['id']}/save-from-instance", {**body, "confirm": True, "include": [tue, thu, hand["id"]]})
    assert r.status_code == 200, r.text
    days = r.json()["plan"]["days"]
    assert thu not in {d["id"] for d in days}
    added = next(d for d in days if d["id"] not in (tue, thu, tue2))
    assert (added["week"], added["weekday"], added["km"], added["slot"]) == (1, "Tue", 3, "pm")
    linked = env.get(f"/api/calendar/{hand['id']}").json()
    assert linked["from_plan"]["day"] == added["id"] and linked["from_plan"]["instance"] == iid
    assert [d["id"] for d in days if (d["week"], d["weekday"]) == (1, "Tue")] == [tue, added["id"]]
    # only the edit, unticked: nothing changes but what is ticked
    env.post("/api/undo")
    r = env.post(f"/api/plans/{p['id']}/save-from-instance", {**body, "confirm": True, "include": [thu]})
    days = r.json()["plan"]["days"]
    assert len(days) == 2 and next(d for d in days if d["id"] == tue)["km"] == 10


def test_save_back_as_a_new_plan_with_ticked_rows(env):
    p = new_plan(env, [{"week": 1, "weekday": "Tue", "workout": "wo_ga", "km": 10}])
    iid = apply(env, p["id"], FREE).json()["instance"]["id"]
    hand = session(env, "2029-03-08", km=3)
    r = env.post(f"/api/plans/{p['id']}/save-from-instance", {"instance": iid, "mode": "new", "name": "Doubles v2",
                                                              "confirm": True, "include": [hand["id"]]})
    assert r.status_code == 200, r.text
    assert len(r.json()["plan"]["days"]) == 2
    assert env.get(f"/api/calendar/{hand['id']}").json()["from_plan"] is None            # a new plan isn't applied


# ----------------------------------------------------------------------------- Garmin: a double day (fake account)
@pytest.fixture
def garmin_fake(monkeypatch, tmp_path):
    from alex import garmin as G
    from alex import garmin_sync as GS
    from alex import garmin_tools
    Fake = fakes.install()
    Fake.reset()
    GS.reset()
    monkeypatch.setattr(G, "PAUSE", 0)
    tokens = tmp_path / "tokens"
    tokens.mkdir()
    (tokens / GS.TOKEN_FILE).write_text("{}", encoding="utf-8")
    monkeypatch.setenv(GS.TOKENSTORE_ENV, str(tokens))

    def fake_backup(client, out_dir, *, prefix="ALEX · ", start=None, end=None, sleep=None, progress=None):
        out_dir.mkdir(parents=True, exist_ok=True)
        p = out_dir / "garmin-backup-20261022-093001.json"
        p.write_text("{}", encoding="utf-8")
        return p

    monkeypatch.setattr(garmin_tools, "backup", fake_backup)
    yield Fake
    Fake.reset()
    GS.reset()


def test_a_double_day_is_pushed_as_two_scheduled_workouts(env, garmin_fake):
    a = session(env, FREE, km=5, slot="am")
    b = session(env, FREE, km=12, slot="pm")
    c = session(env, FREE, km=12)                                   # the same workout twice on one day
    d = env.post("/api/garmin/dry-run", {"action": "push", "from": FREE, "to": FREE}).json()
    assert d["counts"]["schedule"] == 3 and d["counts"]["create"] == 2
    r = env.client.post("/api/garmin/push", json={"dry_run_id": d["dry_run_id"]}, headers={"If-Match": env.etag()})
    assert r.status_code == 200, r.text
    items = [v for v in garmin_fake.C.values() if v["date"][:10] == FREE]
    assert len(items) == 3
    links = {e["id"]: e["garmin"] for e in on(env, FREE)}
    assert all(links[x["id"]] for x in (a, b, c))
    assert len({links[x["id"]]["calendar_item_id"] for x in (a, b, c)}) == 3          # one item each
    again = env.post("/api/garmin/dry-run", {"action": "push", "from": FREE, "to": FREE}).json()
    assert again["counts"]["schedule"] == 0 and again["counts"]["unschedule"] == 0 and again["counts"]["already_right"] == 3
    # the slot doesn't change what Garmin has
    env.put(f"/api/calendar/{c['id']}", {**env.get(f"/api/calendar/{c['id']}").json(), "slot": "am"})
    again = env.post("/api/garmin/dry-run", {"action": "push", "from": FREE, "to": FREE}).json()
    assert again["counts"]["update"] == 0 and again["counts"]["schedule"] == 0 and copy
