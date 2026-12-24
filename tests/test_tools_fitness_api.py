"""Max HR log and race-time predictor, the API (docs/planned-vs-done.md#fitness-tools; ``alex/fitness.py``, the
``/api/fitness/*`` routes, ``garmin_sync.hr_marks``).

Throw-away athlete folders from the tracked JSON fixture (tests/athlete_env.py), the fake Garmin installed and never
called (no login, no network), and fake runs written straight into the athlete's activity cache: 1 s series built by
tests/test_tools_fitness.py's ``series``. Today is Dec 22, 2026. The fixture's profile: max HR 185, LTHR 170, easy 6:00;
its race-anchored plan instance ``pi_01`` ends with the 10K race session ``c_z9y8x7`` on Dec 20.
"""
import json

import pytest

pytest.importorskip("fastapi")
pytest.importorskip("httpx")

import fakes  # noqa: E402
from athlete_env import AthleteEnv, tree  # noqa: E402
from test_tools_fitness import series  # noqa: E402

from alex import activities as A  # noqa: E402
from alex import activities_read as AR  # noqa: E402
from alex import fitness  # noqa: E402
from alex import garmin_sync as GS  # noqa: E402
from alex import model as M  # noqa: E402
from alex import schema_check  # noqa: E402
from alex.store import Patch  # noqa: E402

FakeGarmin = fakes.FakeGarmin
RACE, JUMP, TT, NODETAIL, EASY, RIDE, OLD = 5001, 5002, 5003, 5004, 5005, 5006, 5007
RACE_ENTRY = "c_z9y8x7"


# ============================================================================= fake runs
def finish_hr(warm_s, race_s, top):
    """HR at 140 during the warm-up, climbing from 170 to ``top`` over the race, held 30 s at the end."""
    def hr(i):
        if i <= warm_s:
            return 140
        k = i - warm_s
        if k >= race_s - 30:
            return top
        return 170 + (top - 170) * k // (race_s - 30)
    return hr


def race_series():
    """1.8 km warm-up at 3 m/s (600 s), then 10 km at 3.7 m/s (2702.7 s, a 45:03 10K), finishing at 188 held."""
    warm, race = 600, 2703
    return series(warm + race + 1, speed=lambda i: 3.0 if i <= warm else 10000 / 2702.7,
                  hr=finish_hr(warm, race, 188), cadence=176)


def jump_series():
    hr = lambda i: 125 if i < 300 else 199 if i < 330 else 135        # noqa: E731
    return series(2400, speed=2.9, hr=hr, cadence=166)


def tt_series():
    """15 min warm-up at 3 m/s, a 3K in 12:00 at 180, 10 min cool-down."""
    warm, eff = 900, 720
    return series(warm + eff + 601, speed=lambda i: 3000 / 720 if warm < i <= warm + eff else 3.0,
                  hr=lambda i: 180 if warm < i <= warm + eff else 140, cadence=178)


def easy_series():
    return series(2400, speed=2.8, hr=lambda i: 135 + i % 15, cadence=164)


def put_cache(folder, runs, read_at="2026-12-22T08:00:00"):
    """Write the index and the detail files of ``runs``: ``(id, day, type, s or None, extra summary, row overrides)``."""
    rows = []
    for aid, day, typ, s, summary, over in runs:
        hr = [v for v in (s or {}).get("hr", []) if v is not None]
        row = {"id": aid, "name": "Running", "type": typ, "start_local": f"{day}T07:00:00",
               "distance_m": (s["dist_m"][-1] if s else 5000.0), "duration_s": (s["t"][-1] if s else 1500.0),
               "moving_s": None, "avg_hr": round(sum(hr) / len(hr)) if hr else 150, "max_hr": max(hr) if hr else 160,
               "elev_gain_m": None, "detail": "full" if s else "none"}
        row.update(over)
        rows.append(row)
        if s is not None:
            rec = {"kind": A.ACTIVITY_KIND, "schema": A.SCHEMA, "id": aid, "fetched_at": read_at,
                   "summary": dict({"typeKey": typ, "eventTypeKey": "uncategorized", "maxHR": row["max_hr"]}, **summary),
                   "laps": [], "hr_zones": [], "weather": {}, "series": s, "garmin_sizes": {}}
            A.write_activity(folder, aid, rec)
    idx = A.merge_rows(A.new_index(read_at, "2025-10-01", "2026-12-22"), rows)
    A.write_index(folder, idx)


ALL_RUNS = [
    (RACE, "2026-12-20", "running", race_series(), {}, {}),
    (JUMP, "2026-12-15", "running", jump_series(), {}, {}),
    (TT, "2026-12-11", "running", tt_series(), {}, {}),
    (NODETAIL, "2026-10-02", "running", None, {}, {"max_hr": 191, "avg_hr": 150}),
    (EASY, "2026-12-18", "running", easy_series(), {}, {}),
    (RIDE, "2026-12-19", "cycling", series(600, hr=195), {}, {}),
    (OLD, "2025-11-01", "running", race_series(), {"eventTypeKey": "race"}, {}),
]


@pytest.fixture
def ae(tmp_path, clock):
    fakes.install()
    FakeGarmin.reset()
    GS.reset()
    AR.reset()
    fitness.reset()
    clock.set(2026, 12, 22)
    e = AthleteEnv(tmp_path, clock)
    put_cache(e.folder_a, ALL_RUNS)
    system(e, "test link", Patch(("calendar", RACE_ENTRY), None, dict(entry(e, RACE_ENTRY), actual={
        "activity_id": RACE, "match": "auto", "linked_at": "2026-12-20T12:00:00", "start_time": "2026-12-20T07:00:00",
        "type": "running", "distance_km": 12.0, "duration_s": 3203, "avg_hr": 170})))
    yield e
    e.close()
    GS.reset()
    AR.reset()
    fitness.reset()
    FakeGarmin.reset()


def system(ae, label, *patches):
    ae.state.store.apply_change({"label": label, "patches": list(patches)}, origin="system")


def ws(ae):
    return json.loads((ae.folder_a / "workspace.json").read_text(encoding="utf-8"))


def entry(ae, eid):
    return next(x for x in ws(ae)["calendar"] if x["id"] == eid)


def ok(r, code=200):
    assert r.status_code == code, r.text
    return r.json()


def err(r, code=422):
    assert r.status_code == code, r.text
    return r.json()


def write(ae, method, url, body):
    return getattr(ae, method)(url, body, headers={"If-Match": ae.etag()})


def undo(ae):
    """Ctrl+Z; returns the undone change's label."""
    return ok(ae.post("/api/undo", {}, headers={"If-Match": ae.etag()}))["change"]["label"]


def by_id(log):
    return {r["id"]: r for r in log["rows"]}


# ============================================================================= 6. reads
def test_the_max_hr_log_lists_runs_newest_first_with_their_readings(ae):
    log = ok(ae.get("/api/fitness/max-hr"))
    assert log["read"] and log["window"] == "12m" and log["since"] == "2025-12-22" and log["sport"] == "run"
    assert [r["id"] for r in log["rows"]] == [RACE, EASY, JUMP, TT, NODETAIL]       # no ride, nothing older than 12 months
    rows = by_id(log)
    race = rows[RACE]
    assert (race["context"], race["max_hr"], race["held_peak"], race["flag"], race["clean"], race["value"]) == (
        "race", 188, 188, None, True, 188)
    assert race["entry"] == RACE_ENTRY and race["name"] and race["can_use"] and race["shown"]
    jump = rows[JUMP]
    assert jump["flag"] == "jump" and jump["flag_text_code"] == "fitness.flag_jump" and not jump["clean"]
    assert jump["value"] is None and not jump["can_use"] and jump["flag_text"].startswith("Jumped")
    assert rows[NODETAIL]["flag"] == "no_detail" and not rows[NODETAIL]["detail"] and rows[NODETAIL]["max_hr"] == 191
    assert not rows[EASY]["shown"] and log["hidden"] == 1 and log["shown"] == 4           # below 90 % of 185
    assert rows[TT]["context"] == "easy" and rows[TT]["held_peak"] == 180 and not rows[TT]["can_use"]
    h = log["headline"]
    assert h["best"]["id"] == RACE and h["offer"] == 188 and h["close"] is True and h["unchecked"]["id"] == NODETAIL
    assert log["profile"] == {"max": 185, "source": None}
    assert log["offer"] == {"value": 188, "activity_id": RACE, "date": "2026-12-20",
                            "source": {"method": "max_hr_log", "date": "2026-12-20"},
                            "preset": {"from": "2026-12-22", "hr": {"max": 188},
                                       "sources": {"hr.max": {"method": "max_hr_log", "date": "2026-12-20"}}}}


def test_the_windows(ae):
    assert [r["id"] for r in ok(ae.get("/api/fitness/max-hr?window=8w"))["rows"]] == [RACE, EASY, JUMP, TT]
    assert [r["id"] for r in ok(ae.get("/api/fitness/max-hr?window=all"))["rows"]] == [RACE, EASY, JUMP, TT, NODETAIL,
                                                                                        OLD]
    err(ae.get("/api/fitness/max-hr?window=1y"))


def test_reads_write_nothing_and_never_call_garmin(ae):
    before = tree(ae.folder_a)
    calls = dict(FakeGarmin.CALLS), list(FakeGarmin.ACTIVITY_CALLS)
    for w in ("12m", "8w", "all"):
        ok(ae.get(f"/api/fitness/max-hr?window={w}"))
    ok(ae.post("/api/fitness/predict", {}))
    ok(ae.post("/api/fitness/predict", {"effort": {"distance_km": 5, "time": "22:30"}, "goal": {"distance_km": 10, "time": "44:00"}}))
    assert tree(ae.folder_a) == before
    assert (dict(FakeGarmin.CALLS), list(FakeGarmin.ACTIVITY_CALLS)) == calls
    assert not any(FakeGarmin.CALLS.values())


def test_an_athlete_switch_reads_the_new_folder(ae):
    assert ok(ae.get("/api/fitness/max-hr"))["rows"]
    ok(ae.switch(ae.b))
    log = ok(ae.get("/api/fitness/max-hr"))
    assert log["rows"] == [] and log["read"] is False and log["headline"]["best"] is None and log["offer"] is None
    p = ok(ae.post("/api/fitness/predict", {}))
    assert [e["kind"] for e in p["efforts"]] == ["typed", "typed"] and p["read"] is False      # B's typed races
    put_cache(ae.folder_b, [(9001, "2026-12-21", "running", race_series(), {"eventTypeKey": "race"}, {})])
    assert [r["id"] for r in ok(ae.get("/api/fitness/max-hr"))["rows"]] == [9001]


def test_the_predictor_finds_the_efforts_and_predicts(ae):
    p = ok(ae.post("/api/fitness/predict", {}))
    eff = {e["id"]: e for e in p["efforts"]}
    race = eff[f"{RACE}:race:10k"]
    assert race["time"] == "45:03" and race["date"] == "2026-12-20" and race["addable"] and race["entry"] == RACE_ENTRY
    tt = eff[f"{TT}:segment:3k"]
    assert tt["time"] == "12:00" and tt["avg_hr"] == 180 and not tt["addable"]
    assert "typed:0" in eff and "typed:1" in eff                         # the profile's races (typed 10K Aug 30, marathon)
    assert not any(e["activity_id"] in (JUMP, EASY, NODETAIL, RIDE, OLD) for e in p["efforts"])
    vdots = [e["vdot"] for e in p["efforts"]]
    assert vdots == sorted(vdots, reverse=True)
    assert p["default"] == f"{RACE}:race:10k" and p["used"] == [p["default"]]            # the race of the last 8 weeks
    t = p["table"]
    assert p["order"] == ["mile", "3k", "5k", "10k", "half", "marathon"] and set(t) == set(p["order"])
    assert t["10k"]["own"] and t["5k"]["low"] < t["5k"]["daniels"] < t["5k"]["high"]
    assert t["marathon"]["marathon_note"] is True and t["5k"]["s_per_km"] == round(t["5k"]["daniels"] / 5, 1)
    assert p["next_race"] is None                                        # Dec 20 is past


def test_the_predictor_takes_an_effort_a_typed_race_two_to_average_and_a_goal(ae):
    tt = ok(ae.post("/api/fitness/predict", {"effort": f"{TT}:segment:3k"}))
    assert tt["based_on"]["kind"] == "segment" and tt["table"]["3k"]["own"]
    seg = tt["table"]["5k"]
    race = ok(ae.post("/api/fitness/predict", {"effort": {"distance_km": 3, "time": "12:00", "date": "2026-12-11"}}))
    r5 = race["table"]["5k"]
    assert seg["daniels"] == r5["daniels"] and seg["high"] > r5["high"]        # a segment widens the range
    avg = ok(ae.post("/api/fitness/predict", {"average": [f"{TT}:segment:3k", f"{RACE}:race:10k"]}))
    assert avg["based_on"] is None and len(avg["used"]) == 2
    assert min(seg["daniels"], ok(ae.post("/api/fitness/predict", {}))["table"]["5k"]["daniels"]) \
        <= avg["table"]["5k"]["daniels"]
    g = ok(ae.post("/api/fitness/predict", {"goal": {"distance_km": 5, "time": "23:00"}}))["goal"]
    assert g["time"] == "23:00" and g["vdot"] == pytest.approx(42.3, abs=0.1) and g["times"]["3k"] == pytest.approx(802, abs=1)
    assert g["predicted"] is not None and g["gap_s"] == pytest.approx(g["predicted"] - 1380, abs=0.1)
    for body in ({"effort": "nope"}, {"average": [f"{TT}:segment:3k"]}, {"goal": {"time": "23:00"}},
                 {"effort": {"distance_km": 5, "time": "fast"}}):
        err(ae.post("/api/fitness/predict", body))


def test_the_next_final_race_is_the_goals_default_distance(ae, clock):
    clock.set(2026, 12, 1)
    p = ok(ae.post("/api/fitness/predict", {"goal": {"time": "44:00"}}))
    nr = p["next_race"]
    assert nr["date"] == "2026-12-20" and nr["entry"] == RACE_ENTRY and nr["distance_key"] == "10k"
    assert p["goal"]["distance_key"] == "10k" and p["goal"]["seconds"] == 2640


def test_the_predictor_leaves_out_a_race_nobody_can_have_run(ae):
    before = ok(ae.post("/api/fitness/predict", {}))
    prof = ws(ae)["profile"]
    n = len(prof["run"]["race_results"])
    prof["run"]["race_results"].append({"distance_km": 42.195, "time": "3:45", "date": "2026-12-21"})
    ok(write(ae, "put", "/api/profile", prof))
    after = ok(ae.post("/api/fitness/predict", {}))
    assert after["default"] == before["default"] and f"typed:{n}" not in [e["id"] for e in after["efforts"]]
    typo = {"distance_km": 42.195, "time": "3:45"}
    for body in ({"effort": typo}, {"goal": typo}):
        err(ae.post("/api/fitness/predict", body))


def test_one_leg_of_a_multisport_race_is_no_effort_of_the_predictor(ae):
    """The 5 km of a duathlon isn't a 5K; its heart rate still counts in the max HR log."""
    before = ok(ae.post("/api/fitness/predict", {}))
    e = {**entry(ae, RACE_ENTRY), "multi": {"id": "ms_duo", "leg": 1, "race": "du_standard"}}
    system(ae, "test leg", Patch(("calendar", RACE_ENTRY), None, e))
    after = ok(ae.post("/api/fitness/predict", {}))
    assert before["default"] == f"{RACE}:race:10k" and [x["id"] for x in before["efforts"] if x["activity_id"] == RACE]
    assert after["default"] != before["default"] and not [x for x in after["efforts"] if x["activity_id"] == RACE]
    assert [x["id"] for x in after["efforts"]] == [x["id"] for x in before["efforts"] if x["activity_id"] != RACE]
    assert by_id(ok(ae.get("/api/fitness/max-hr")))[RACE]["context"] == "race"


# ============================================================================= 7. writes
def test_use_as_max_hr_from_today_is_one_undoable_change(ae):
    cal = ws(ae)["calendar"]
    prof = ok(write(ae, "post", "/api/fitness/use-max-hr", {"activity_id": RACE}))
    assert prof["hr"]["max"] == 188 and prof["sources"]["hr.max"] == {"method": "max_hr_log", "date": "2026-12-20"}
    assert ws(ae)["profile"]["hr"]["max"] == 188
    assert ws(ae)["calendar"] == cal                                     # the frozen past (and the rest) untouched
    log = ok(ae.get("/api/fitness/max-hr"))
    assert log["profile"] == {"max": 188, "source": {"method": "max_hr_log", "date": "2026-12-20"}}
    assert log["offer"] is None and not by_id(log)[RACE]["can_use"]      # never the same or lower again
    err(write(ae, "post", "/api/fitness/use-max-hr", {"activity_id": RACE}))
    assert undo(ae) == "Max HR 188 from the max HR log"
    assert ws(ae)["profile"]["hr"]["max"] == 185 and "sources" not in ws(ae)["profile"]


def test_use_as_max_hr_from_a_date_builds_a_dated_change(ae):
    ok(write(ae, "post", "/api/fitness/use-max-hr", {"activity_id": RACE, "from": "2026-12-28"}))
    prof = ws(ae)["profile"]
    assert prof["hr"]["max"] == 185
    assert prof["history"] == [{"from": "2026-12-28", "hr": {"max": 188}, "applied": False,
                                "sources": {"hr.max": {"method": "max_hr_log", "date": "2026-12-20"}}}]
    assert undo(ae) == "Max HR 188 from 2026-12-28" and "history" not in ws(ae)["profile"]


def test_a_dated_max_merges_into_the_change_already_on_that_date(ae):
    p = ws(ae)["profile"]
    p["history"] = [{"from": "2027-01-04", "run": {"paces": {"easy": "5:55"}}, "applied": False}]
    ok(write(ae, "put", "/api/profile", p))
    ok(write(ae, "post", "/api/fitness/use-max-hr", {"activity_id": RACE, "from": "2027-01-04"}))
    (ch,) = ws(ae)["profile"]["history"]
    assert ch["run"] == {"paces": {"easy": "5:55"}} and ch["hr"] == {"max": 188}
    assert ch["sources"] == {"hr.max": {"method": "max_hr_log", "date": "2026-12-20"}}


def test_use_as_max_hr_is_refused_when_not_offered(ae):
    err(write(ae, "post", "/api/fitness/use-max-hr", {"activity_id": JUMP}))             # flagged
    err(write(ae, "post", "/api/fitness/use-max-hr", {"activity_id": TT}))               # 180: below 185
    err(write(ae, "post", "/api/fitness/use-max-hr", {"activity_id": NODETAIL}))         # no detail
    err(write(ae, "post", "/api/fitness/use-max-hr", {"activity_id": RIDE}), 404)         # not a run of the log
    err(write(ae, "post", "/api/fitness/use-max-hr", {"activity_id": RACE, "from": "2026-12-21"}))   # the past
    p = ws(ae)["profile"]
    p["history"] = [{"from": "2027-01-04", "hr": {"max": 190}, "applied": False}]
    ok(write(ae, "put", "/api/profile", p))
    err(write(ae, "post", "/api/fitness/use-max-hr", {"activity_id": RACE, "from": "2027-01-10"}))   # 190 in force then
    assert ws(ae)["profile"]["hr"]["max"] == 185


def test_add_to_recent_races(ae):
    before = ws(ae)["profile"]["run"]["race_results"]
    prof = ok(write(ae, "post", "/api/fitness/add-race", {"effort": f"{RACE}:race:10k"}))
    assert prof["run"]["race_results"] == before + [{"distance_km": 10.0, "time": "45:03", "date": "2026-12-20"}]
    eff = {e["id"]: e for e in ok(ae.post("/api/fitness/predict", {}))["efforts"]}
    assert f"{RACE}:race:10k" not in eff and eff["typed:2"]["time"] == "45:03"     # the typed race wins the dedupe now
    assert not eff["typed:2"]["addable"]
    err(write(ae, "post", "/api/fitness/add-race", {"effort": f"{RACE}:race:10k"}))
    err(write(ae, "post", "/api/fitness/add-race", {"effort": f"{TT}:segment:3k"}))       # a segment
    err(write(ae, "post", "/api/fitness/add-race", {"effort": "typed:0"}))                # typed: already a race result
    assert undo(ae) == "Add race 10 km on 2026-12-20"
    assert ws(ae)["profile"]["run"]["race_results"] == before


GPS_SHORT, GPS_LONG = 5011, 5012


def test_add_to_recent_races_stores_the_official_distance_and_the_finish_time(ae):
    """Review m9 (R1, R2 through the routes): a 10K the watch measured as 9.85 km in 40:00 and a 5K measured as
    5.10 km in 23:00 (both Garmin races) are a 10K in 40:00 and a 5K in 23:00, and Add to recent races stores that."""
    short = series(2401, speed=9850 / 2400, hr=176, cadence=178)
    long_ = series(1381, speed=5100 / 1380, hr=181, cadence=180)
    put_cache(ae.folder_a, ALL_RUNS + [(GPS_SHORT, "2026-12-05", "running", short, {"eventTypeKey": "race"}, {}),
                                       (GPS_LONG, "2026-11-28", "running", long_, {"eventTypeKey": "race"}, {})])
    fitness.reset()
    eff = {e["id"]: e for e in ok(ae.post("/api/fitness/predict", {}))["efforts"]}
    ten, five = eff[f"{GPS_SHORT}:race:10k"], eff[f"{GPS_LONG}:race:5k"]
    assert (ten["distance_km"], ten["time"], ten["whole"], ten["addable"]) == (10.0, "40:00", True, True)
    assert (five["distance_km"], five["time"], five["whole"]) == (5.0, "23:00", True)
    before = ws(ae)["profile"]["run"]["race_results"]
    ok(write(ae, "post", "/api/fitness/add-race", {"effort": f"{GPS_SHORT}:race:10k"}))
    ok(write(ae, "post", "/api/fitness/add-race", {"effort": f"{GPS_LONG}:race:5k"}))
    assert ws(ae)["profile"]["run"]["race_results"] == before + [
        {"distance_km": 10.0, "time": "40:00", "date": "2026-12-05"}, {"distance_km": 5.0, "time": "23:00", "date": "2026-11-28"}]


def test_with_no_recent_race_a_training_segment_is_not_the_default(ae):
    """Review m9 (R3 through the route): with only the 3K effort of a training run in the last 8 weeks, the default is
    the newest race (the typed 10K), not the segment; the segment stays in the list and can be picked."""
    put_cache(ae.folder_a, [r for r in ALL_RUNS if r[0] != RACE])
    fitness.reset()
    p = ok(ae.post("/api/fitness/predict", {}))
    ids = [e["id"] for e in p["efforts"]]
    assert f"{TT}:segment:3k" in ids and p["default"] is not None and p["default"].startswith("typed:")
    picked = ok(ae.post("/api/fitness/predict", {"effort": f"{TT}:segment:3k"}))
    assert picked["used"] == [f"{TT}:segment:3k"] and picked["table"]["5k"]["daniels"] > 0


# ============================================================================= 8. hr_marks
def test_a_mark_is_stored_undoable_and_changes_the_reading(ae):
    gs0 = ws(ae)["garmin_sync"]
    r = ok(write(ae, "put", f"/api/fitness/hr-marks/{JUMP}", {"mark": "real"}))
    assert r == {"activity_id": JUMP, "mark": "real", "hr_marks": {str(JUMP): "real"}}
    assert ws(ae)["garmin_sync"] == dict(gs0, hr_marks={str(JUMP): "real"})
    row = by_id(ok(ae.get("/api/fitness/max-hr")))[JUMP]
    assert row["mark"] == "real" and row["clean"] and row["value"] == 199 and row["flag"] == "jump"
    ok(write(ae, "put", f"/api/fitness/hr-marks/{RACE}", {"mark": "spike"}))
    log = ok(ae.get("/api/fitness/max-hr"))
    assert not by_id(log)[RACE]["clean"] and log["headline"]["best"]["id"] == JUMP and log["offer"]["value"] == 199
    assert undo(ae) == "Mark HR spike"
    assert ws(ae)["garmin_sync"]["hr_marks"] == {str(JUMP): "real"}
    ok(write(ae, "put", f"/api/fitness/hr-marks/{JUMP}", {"mark": None}))
    assert "hr_marks" not in ws(ae)["garmin_sync"]                      # empty: omitted (a file an older copy reads)
    assert undo(ae) == "Clear HR mark" and ws(ae)["garmin_sync"]["hr_marks"] == {str(JUMP): "real"}
    err(write(ae, "put", f"/api/fitness/hr-marks/{RIDE}", {"mark": "spike"}))            # not a run
    err(write(ae, "put", "/api/fitness/hr-marks/999", {"mark": "spike"}), 404)
    err(write(ae, "put", f"/api/fitness/hr-marks/{JUMP}", {"mark": "maybe"}))


def test_undoing_a_mark_keeps_what_a_read_recorded_since_and_a_link_keeps_the_marks(ae):
    ok(write(ae, "put", f"/api/fitness/hr-marks/{JUMP}", {"mark": "real"}))
    gs = M.to_dict(ae.state.store.workspace().garmin_sync)
    system(ae, "test read", Patch(("garmin_sync",), None, dict(gs, last_activities_read="2026-12-22")))
    undo(ae)
    assert ws(ae)["garmin_sync"]["last_activities_read"] == "2026-12-22" and "hr_marks" not in ws(ae)["garmin_sync"]
    ok(write(ae, "put", f"/api/fitness/hr-marks/{JUMP}", {"mark": "real"}))
    ok(ae.delete(f"/api/calendar/{RACE_ENTRY}/actual", headers={"If-Match": ae.etag()}))       # unlink: a link op
    assert ws(ae)["garmin_sync"]["activities_unlinked"] == [RACE]
    ok(write(ae, "put", f"/api/fitness/hr-marks/{TT}", {"mark": "spike"}))
    undo(ae)                                                             # the TT mark
    undo(ae)                                                             # the unlink: the marks stay as they are
    assert ws(ae)["garmin_sync"]["hr_marks"] == {str(JUMP): "real"} and "activities_unlinked" not in ws(ae)["garmin_sync"]


def test_undoing_an_unlink_keeps_marks_a_system_change_wrote_since(ae):
    """Review m8: the narrowed guard (``_link_sync_guard(cur, after, before)``) copies only the field a link op really
    changed. Here the two fields diverge: marks written by a system change between an unlink and its undo. The old
    guard copied every ``LINK_SYNC_FIELDS`` field from the undo's ``after`` and dropped those marks."""
    ok(ae.delete(f"/api/calendar/{RACE_ENTRY}/actual", headers={"If-Match": ae.etag()}))       # unlink: a link op
    gs = M.to_dict(ae.state.store.workspace().garmin_sync)
    assert gs["activities_unlinked"] == [RACE] and "hr_marks" not in gs
    system(ae, "test marks", Patch(("garmin_sync",), None, dict(gs, hr_marks={str(JUMP): "real"})))
    assert undo(ae) != "test marks"                                      # a system change is not on the undo stack
    after = ws(ae)["garmin_sync"]
    assert "activities_unlinked" not in after and after["hr_marks"] == {str(JUMP): "real"}
    ok(ae.post("/api/redo", {}, headers={"If-Match": ae.etag()}))        # the redo: the unlink again, the marks stay
    after = ws(ae)["garmin_sync"]
    assert after["activities_unlinked"] == [RACE] and after["hr_marks"] == {str(JUMP): "real"}


def test_marks_survive_forgetting_the_details(ae):
    ok(write(ae, "put", f"/api/fitness/hr-marks/{JUMP}", {"mark": "spike"}))
    ok(ae.delete("/api/activities/details"))
    assert ws(ae)["garmin_sync"]["hr_marks"] == {str(JUMP): "spike"}
    row = by_id(ok(ae.get("/api/fitness/max-hr")))[JUMP]
    assert row["mark"] == "spike" and not row["detail"] and row["flag"] == "above" and not row["clean"]


def test_marks_are_never_in_a_share_file(ae):
    ok(write(ae, "put", f"/api/fitness/hr-marks/{JUMP}", {"mark": "spike"}))
    share = ok(ae.post("/api/exchange/export", {"plans": ["plan_10k_4w"]}))
    text = json.dumps(share)
    assert "hr_marks" not in text and "garmin_sync" not in text and str(JUMP) not in text
    from alex import exchange
    assert "garmin_sync" in exchange.PERSONAL_KEYS                     # an import refuses it by name


def test_the_schema_takes_hr_marks_and_checks_them(ae):
    d = ws(ae)
    d["garmin_sync"]["hr_marks"] = {str(JUMP): "real", str(RACE): "spike"}
    assert schema_check.workspace_errors(d) == [] and d["schema"] == 9
    assert M.dump_workspace(M.load_workspace(json.loads(json.dumps(d)))) == d
    for bad in ({"abc": "real"}, {str(JUMP): "maybe"}, {}, {"0": "real"}):
        d["garmin_sync"]["hr_marks"] = bad
        assert schema_check.workspace_errors(d), bad
