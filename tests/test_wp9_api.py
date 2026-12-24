"""WP9: the server pieces of the editable calendar: the catch-up move of a frozen session (D-W88), week labels typed
by hand (D-W94) and the resolved names of the sessions (D-W99)."""
import pytest

pytest.importorskip("fastapi")
pytest.importorskip("httpx")


def frozen_entry(env):
    return next(e for e in env.calendar() if e["frozen"])


def future_entry(env, pred=lambda e: True):
    return next(e for e in env.calendar() if not e["frozen"] and e["date"] > "2026-10-22" and pred(e))


def monday_of(iso):
    import datetime as dt
    d = dt.date.fromisoformat(iso)
    return (d - dt.timedelta(days=d.weekday())).isoformat()


# ----------------------------------------------------------------------------- D-W88: the catch-up move
def test_catch_up_unfreezes_and_moves_in_one_undoable_change(env):
    before = env.file_bytes()
    f = frozen_entry(env)
    target = env.free_dates("2026-10-22")[0]                           # today (the fake clock says Oct 22) or later
    r = env.post(f"/api/calendar/{f['id']}/catch-up", {"date": target})
    assert r.status_code == 200, r.text
    e = r.json()
    assert e["date"] == target and e["frozen"] is False and e["frozen_snapshot"] is None and e["workout"] == f["workout"]
    assert env.get(f"/api/calendar/{f['id']}").json() == e
    log = env.get("/api/changes").json()
    assert len(log["changes"]) == 1 and "Move frozen workout" in log["changes"][0]["label"]    # ONE change
    assert env.post("/api/undo").status_code == 200
    back = env.get(f"/api/calendar/{f['id']}").json()
    assert back["date"] == f["date"] and back["frozen"] is True and back["frozen_snapshot"] == f["frozen_snapshot"]
    assert env.file_bytes() == before
    assert env.post("/api/redo").status_code == 200
    assert env.get(f"/api/calendar/{f['id']}").json()["date"] == target


def test_catch_up_onto_another_past_date_is_refused(env):
    f = frozen_entry(env)
    past = env.free_dates("2026-09-01")[0]
    assert past < "2026-10-22"
    r = env.post(f"/api/calendar/{f['id']}/catch-up", {"date": past})
    assert r.status_code == 409 and "today or later" in r.json()["error"]
    assert env.get(f"/api/calendar/{f['id']}").json() == f
    # a plain PUT of a frozen day onto a future date stays refused too: the catch-up move is its own action
    assert env.put(f"/api/calendar/{f['id']}", {**f, "date": env.free_dates("2026-12-01")[0]}).status_code == 409


def test_catch_up_needs_a_frozen_session_and_may_land_beside_another(env):
    live = future_entry(env)
    r = env.post(f"/api/calendar/{live['id']}/catch-up", {"date": env.free_dates("2027-02-01")[0]})
    assert r.status_code == 409 and "isn't frozen" in r.json()["error"]
    f = frozen_entry(env)
    r = env.post(f"/api/calendar/{f['id']}/catch-up", {"date": live["date"]})              # beside another session
    assert r.status_code == 200 and r.json()["date"] == live["date"] and not r.json()["frozen"]   # a double (D-W188)
    env.post("/api/undo")
    assert env.post("/api/calendar/c_nope/catch-up", {"date": "2027-02-01"}).status_code == 404
    assert env.post(f"/api/calendar/{f['id']}/catch-up", {"date": "soon"}).status_code == 422
    assert env.get(f"/api/calendar/{f['id']}").json() == f


def test_catch_up_onto_today_is_allowed(env):
    f = frozen_entry(env)
    today = "2026-10-22"
    for e in env.calendar():
        if e["date"] == today and e["sport"] == f["sport"]:                        # free today first
            assert env.delete(f"/api/calendar/{e['id']}").status_code == 200
    r = env.post(f"/api/calendar/{f['id']}/catch-up", {"date": today})
    assert r.status_code == 200 and r.json()["frozen"] is False


# ----------------------------------------------------------------------------- D-W94: week labels typed by hand
def test_a_week_label_is_written_and_wins_over_the_plan_phase(env):
    e = future_entry(env, lambda x: x.get("phase"))
    mon = monday_of(e["date"])
    wk = next(w for w in env.get("/api/weeks", params={"from": mon, "to": mon}).json())
    assert wk["phase"] == e["phase"]
    r = env.put(f"/api/weeks/{mon}", {"label": "Sick week", "phase": "Recovery"})
    assert r.status_code == 200
    assert r.json()["label"] == "Sick week" and r.json()["phase"] == "Recovery" and r.json()["week_start"] == mon
    again = env.get("/api/weeks", params={"from": mon, "to": mon}).json()[0]
    assert again["label"] == "Sick week" and again["phase"] == "Recovery"                # typed wins over the plan's
    assert {"week_start": mon, "label": "Sick week", "phase": "Recovery", "note": None} in env.ws()["calendar_weeks"]   # the API shows every key
    assert env.post("/api/undo").status_code == 200
    assert env.get("/api/weeks", params={"from": mon, "to": mon}).json()[0]["phase"] == e["phase"]


def test_a_blank_label_clears_it_and_both_blank_removes_the_row(env):
    mon = "2030-01-07"                                                  # an empty week: labels work there too
    assert env.put(f"/api/weeks/{mon}", {"label": "Vacation"}).status_code == 200
    w = env.get("/api/weeks", params={"from": mon, "to": mon}).json()[0]
    assert w["label"] == "Vacation" and w["workouts"] == 0
    assert env.put(f"/api/weeks/{mon}", {"label": "  ", "phase": "Base"}).json()["label"] is None
    assert [x for x in env.ws()["calendar_weeks"] if x["week_start"] == mon] == [{"week_start": mon, "label": None, "phase": "Base", "note": None}]
    assert env.put(f"/api/weeks/{mon}", {"label": "", "phase": None}).status_code == 200
    assert [x for x in env.ws()["calendar_weeks"] if x["week_start"] == mon] == []
    n = len(env.get("/api/changes").json()["changes"])
    assert env.put(f"/api/weeks/{mon}", {}).status_code == 200                    # nothing to clear: no change logged
    assert len(env.get("/api/changes").json()["changes"]) == n


def test_a_week_label_must_be_for_a_monday(env):
    assert env.put("/api/weeks/2030-01-08", {"label": "x"}).status_code == 422
    assert env.put("/api/weeks/2027-13-08", {"label": "x"}).status_code == 422
    assert env.put("/api/weeks/soon", {"label": "x"}).status_code == 422
    assert env.put("/api/weeks/2030-01-07", {"label": "x" * 81}).status_code == 422
    assert env.ws()["calendar_weeks"] == []


# ----------------------------------------------------------------------------- D-W99: resolved names
def test_resolved_calendar_adds_name_type_and_hash(env):
    plain = env.calendar(**{"from": "2026-11-01", "to": "2026-11-30"})
    rows = env.calendar(**{"from": "2026-11-01", "to": "2026-11-30", "resolved": "true"})
    assert [r["id"] for r in rows] == [p["id"] for p in plain]
    for r, p in zip(rows, plain):
        assert {k: v for k, v in r.items() if k not in ("name", "type", "hash", "actual_status")} == p       # additive only
        assert r["name"] and r["type"] and len(r["hash"]) >= 8
        assert "name" not in p
    types = {t["key"] for t in env.get("/api/types").json()}
    assert {r["type"] for r in rows} <= types
    sample = rows[0]
    prev = env.post("/api/preview/workout", {"workout": sample["workout"], "km": sample["km"], "date": sample["date"],
                                             "overrides": sample["overrides"], "removed": sample["removed"],
                                             "added": sample["added"], "local_blocks": sample["local_blocks"],
                                             "halfway": sample["halfway"]}).json()
    assert (sample["name"], sample["type"], sample["hash"]) == (prev["name"], prev["type"], prev["hash"])


def test_the_resolved_name_is_the_sessions_own(env):
    e = future_entry(env, lambda x: x["workout"] == "wo_ga" and not x["added"] and not x["removed"])
    ga = next(w for w in env.ws()["workouts"] if w["id"] == "wo_ga")
    run = next(b for b in ga["blocks"] if b["type"] == "Run")
    base = next(r for r in env.calendar(resolved="true") if r["id"] == e["id"])
    assert base["name"].endswith(" · GA · %s km" % ("%g" % e["km"]))
    added = [{"after": run["id"], "block": {"id": "d1", "kind": "set", "set": "set_strides",
                                           "params": {"reps": 6, "length": 100}}}]
    assert env.put(f"/api/calendar/{e['id']}", {**e, "added": added}).status_code == 200
    changed = next(x for x in env.calendar(resolved="true") if x["id"] == e["id"])
    assert " · GA + 6 strides · " in changed["name"] and changed["hash"] != base["hash"]
    types = {t["key"]: t for t in env.get("/api/types").json()}
    assert types[changed["type"]]["name"] == "GA + speed"                      # recoloured: the speed variant


def test_a_frozen_session_resolves_from_its_snapshot(env):
    f = frozen_entry(env)
    r = next(x for x in env.calendar(resolved="true") if x["id"] == f["id"])
    snap = f["frozen_snapshot"]
    assert r["name"] == snap["name"] and r["hash"] == snap["hash"] and r["type"] == snap["type"]
