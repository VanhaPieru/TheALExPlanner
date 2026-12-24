"""WP4: previews (set, workout/day), validate, weeks, and the exports (.ics, garmin.json), which for the sample season
equal tests/reference byte for byte (DTSTAMP and "generated" aside)."""
import copy
import datetime as dt
import json
import re

import pytest

pytest.importorskip("fastapi")
pytest.importorskip("httpx")

import golden_lib as G  # noqa: E402
from conftest import ROOT, SAMPLE_DAYS  # noqa: E402

DAY_KEYS = ("workout", "km", "overrides", "removed", "added", "local_blocks", "halfway")


def reference(name):
    return (G.REFERENCE / name).read_bytes()


def day_preview(env, **kw):
    r = env.post("/api/preview/workout", kw)
    return r


# ----------------------------------------------------------------------------- previews of sets
@pytest.mark.parametrize("set_id, params, name, km", [
    ("set_vo2_reps", {"reps": 5, "length": 1000}, "5×1000 m", 6.94),
    ("set_vo2_reps", {"reps": 5, "length": 1000, "recovery_pct": 65}, "5×1000 m (65% rec)", 6.68),
    ("set_tempo", {"reps": 3, "length": 10, "recovery_pct": 30}, "3×10 min (30% rec)", 6.08),
    ("set_hill_repeats", {"reps": 6, "length": 75}, "6×75 sec", 2.17),
    ("set_v_2x_1000_600_400", None, "2×(1000-600-400 m)", 5.36),
    ("set_strides", {"sets": 2, "reps": 5, "length": 100, "between_sets": "3:00"}, "2×5 strides", 2.38),
    ("set_strides", {"reps": 6, "length": 100}, "6 strides", 1.2),
    ("set_strides", {"sets": 2, "reps": 4, "length": 150, "recovery_km": 0.25, "between_sets": "4:00"}, "2×4×150 m strides", 3.71),
    ("set_strides", None, "4 strides", 0.8),                                          # the pattern's own defaults
    ("set_hill_sprints", {"reps": 6, "length": 10}, "6×10s hills", 0.58),
])
def test_preview_set_gives_todays_names_and_km(env, set_id, params, name, km):
    s = env.get(f"/api/sets/{set_id}").json()
    r = env.post("/api/preview/set", {"set": s, "params": params})
    assert r.status_code == 200
    out = r.json()
    assert out["name"] == name and out["km"] == pytest.approx(km, abs=0.01) and out["steps"]
    for step in out["steps"]:
        assert step["text"] and step["km"] > 0 and step["sec"] > 0 and step["norm"]["kind"] in ("step", "repeat")


def test_preview_set_steps_carry_the_exact_garmin_steps(env):
    s = env.get("/api/sets/set_vo2_reps").json()
    out = env.post("/api/preview/set", {"set": s, "params": {"reps": 5, "length": 1000}}).json()
    (rep,) = out["steps"]
    assert rep["text"] == "5 × [Interval 1.0 km @ 5:02-5:14/km, Jog 3:50] (none after the last)"
    norm = rep["norm"]
    assert (norm["kind"], norm["count"], norm["skip_last"]) == ("repeat", 5, True)
    assert norm["steps"][0] == {"kind": "step", "step_type": "interval", "end": "distance", "end_value": 1000.0,
                                "target": {"type": "pace", "low": 302.0, "high": 314.0}, "note": "1,000 m at 3K-5K pace",
                                "count": None, "skip_last": None, "steps": None, "exercise": None, "weight_kg": None,
                                "secondary": None}
    assert norm["steps"][1]["step_type"] == "recovery" and norm["steps"][1]["end_value"] == 230


def test_preview_an_unsaved_set_and_its_problems(env):
    draft = {**env.get("/api/sets/set_strides").json(), "id": "", "name": "", "pattern": False, "segments": [
        {"reps": 8, "length": 150, "unit": "m", "target": "stride", "note": None,
         "recovery": {"by": "Distance", "km": 0.15, "target": "jog", "note": None}}]}
    r = env.post("/api/preview/set", {"set": draft})
    assert r.status_code == 200 and r.json()["name"] and r.json()["km"] == pytest.approx(2.4)
    assert env.get("/api/sets/set_draft").status_code == 404                           # nothing was saved
    bad = {**draft, "segments": [{**draft["segments"][0], "target": "no_such_zone"}]}
    r = env.post("/api/preview/set", {"set": bad})
    assert r.status_code == 422 and r.json()["issues"][0]["where"]["kind"] == "set"
    pattern = env.get("/api/sets/set_vo2_reps").json()
    r = env.post("/api/preview/set", {"set": pattern})                                   # a pattern needs its length
    assert r.status_code == 422 and "Length" in r.json()["error"]
    r = env.post("/api/preview/set", {"set": env.get("/api/sets/set_v_2x_1000_600_400").json(), "params": {"reps": 3}})
    assert r.status_code == 422 and "pattern" in r.json()["error"]


# ----------------------------------------------------------------------------- previews of days
def test_every_calendar_day_previews_exactly_as_the_reference(env):
    """The preview of each day of the season equals the reference: the Garmin payload, the summary and the name."""
    payloads = json.loads(reference("workouts.json"))
    summaries = json.loads(reference("summaries.json"))
    for e in env.calendar():
        r = env.post("/api/preview/workout", {k: e[k] for k in DAY_KEYS} | {"date": e["date"]})
        assert r.status_code == 200, (e["date"], r.text)
        p = r.json()
        assert p["name"] in payloads, e["date"]
        assert p["garmin_payload"] == payloads[p["name"]], e["date"]
        assert p["summary"] == summaries[p["name"]] and p["hash"] and p["issues"] == []


def test_adding_strides_to_a_ga_day_renames_and_recolours_it(env):
    ga = next(w for w in env.ws()["workouts"] if w["id"] == "wo_ga")
    run = next(b for b in ga["blocks"] if b["type"] == "Run")
    plain = day_preview(env, workout="wo_ga", km=10).json()
    assert plain["name"] == "ALEX · GA · 10 km" and plain["extras"] == "" and plain["edited"] is False
    types = {t["key"]: t for t in env.get("/api/types").json()}
    with_strides = day_preview(env, workout="wo_ga", km=10, added=[
        {"after": run["id"], "block": {"id": "d1", "kind": "set", "set": "set_strides", "params": {"reps": 6, "length": 100}}}]).json()
    assert with_strides["name"] == "ALEX · GA + 6 strides · 10 km" and with_strides["extras"] == " + 6 strides"
    assert types[with_strides["type"]]["name"] == "GA + speed" and with_strides["type"] == types["general_aerobic"]["speed_type"]
    assert with_strides["edited"] is False                                                # set blocks don't make it "edited"
    # the day editor's block list: library rows, the added row, the fill resolved
    rows = {r["block"]["id"]: r for r in with_strides["blocks"]}
    assert rows["d1"]["origin"] == "added" and rows["d1"]["name"] == "6 strides" and rows["d1"]["km"] == pytest.approx(1.2)
    assert [r["origin"] for r in with_strides["blocks"] if r["block"]["id"] != "d1"] == ["library"] * 3
    assert with_strides["fills"] == [{"block_id": run["id"], "km": pytest.approx(10 - 1 - 1 - 1.2), "sec": pytest.approx(6.8 * 420)}]


def test_removing_a_vo2_days_strides_names_it_no_strides(env):
    vo2 = next(w for w in env.ws()["workouts"] if w["id"] == "wo_vo2")
    strides = next(b for b in vo2["blocks"] if b["set"] == "set_strides")
    main = next(b for b in vo2["blocks"] if b.get("main"))
    base = {"workout": "wo_vo2", "km": 13, "overrides": {main["id"]: {"params": {"reps": 5, "length": 1000}}}}
    full = day_preview(env, **base).json()
    assert full["name"] == "ALEX · VO2 5×1000 m · 13 km" and full["extras"] == ""
    cut = day_preview(env, **base, removed=[strides["id"]]).json()
    assert cut["name"] == "ALEX · VO2 5×1000 m (no strides) · 13 km"
    rows = {r["block"]["id"]: r for r in cut["blocks"]}
    assert rows[strides["id"]]["origin"] == "removed" and rows[strides["id"]]["km"] is None
    assert rows[main["id"]]["origin"] == "changed" and rows[main["id"]]["name"] == "5×1000 m"
    assert cut["edited"] is False and len(cut["steps"]) == len(full["steps"]) - 1


def test_a_step_override_or_own_order_marks_the_day_edited(env):
    ga = next(w for w in env.ws()["workouts"] if w["id"] == "wo_ga")
    wu = next(b for b in ga["blocks"] if b["type"] == "Warm-up")
    stepped = day_preview(env, workout="wo_ga", km=10, overrides={wu["id"]: {"km": 2}}).json()
    assert stepped["edited"] is True and stepped["name"] == "ALEX · GA (edited) · 10 km"
    assert stepped["blocks"][0]["origin"] == "changed" and stepped["blocks"][0]["km"] == 2
    own = day_preview(env, workout="wo_ga", km=10, local_blocks=ga["blocks"][::-1]).json()
    assert own["edited"] is True and {r["origin"] for r in own["blocks"]} == {"local"}
    assert [r["block"]["id"] for r in own["blocks"]] == [b["id"] for b in ga["blocks"][::-1]]


def test_fills_the_wu_cd_text_and_the_steps_add_up(env):
    p = day_preview(env, workout="wo_ga", km=10).json()
    assert p["wu_cd_text"] == "WU 1 km · CD 1 km"
    assert sum(f["km"] for f in p["fills"]) == pytest.approx(8)
    assert sum(s["km"] for s in p["steps"]) == pytest.approx(10)
    assert abs(sum(s["sec"] for s in p["steps"]) - p["est_duration_sec"]) <= len(p["steps"])
    assert p["halfway"] == "off" and p["summary"].count("→") == 2
    hw = day_preview(env, workout="wo_ga", km=10, halfway=True).json()
    assert hw["halfway"] in ("split1", "split2") and hw["name"].endswith(" ½") and len(hw["steps"]) == 4
    assert sum(s["km"] for s in hw["steps"]) == pytest.approx(10)
    prog = day_preview(env, workout="wo_prog", km=14).json()
    assert prog["halfway"] == "off" and "Progression" in prog["summary"]
    pg = day_preview(env, workout="wo_prog", km=14, halfway=True).json()
    assert pg["halfway"] == "prog" and any("progression" in i["message"] for i in pg["issues"])


def test_preview_an_unsaved_workout_definition(env):
    ga = env.get("/api/workouts/wo_ga").json()
    draft = {**ga, "id": "", "name": "Draft", "name_pattern": "Draft run{extras} · {km} km"}
    p = day_preview(env, definition=draft, km=12).json()
    assert p["name"] == "ALEX · Draft run · 12 km" and p["issues"] == []
    assert env.get("/api/workouts/wo_draft").status_code == 404
    # structure problems come back as issues pointing into the blocks (D-W13), with a 422
    fill = {"id": "b9", "kind": "step", "type": "Run", "ends": "Fill", "share": 1}
    nested = {**draft, "blocks": draft["blocks"] + [{"id": "b8", "kind": "repeat", "reps": 3, "blocks": [fill]}]}
    r = day_preview(env, definition=nested, km=12)
    assert r.status_code == 422 and any(i["where"]["kind"] == "workout" and "repeat" in i["message"] for i in r.json()["issues"])
    two_main = {**draft, "blocks": draft["blocks"] + [
        {"id": "b7", "kind": "set", "set": "set_tempo", "params": {"reps": 3, "length": 10}, "main": True},
        {"id": "b6", "kind": "set", "set": "set_tempo", "params": {"reps": 3, "length": 10}, "main": True}]}
    r = day_preview(env, definition=two_main, km=12)
    assert r.status_code == 422 and any("main" in i["message"] for i in r.json()["issues"])
    three_fills = {**draft, "blocks": draft["blocks"] + [{**fill, "id": "b10"}, {**fill, "id": "b11"}]}
    r = day_preview(env, definition=three_fills, km=12)
    assert r.status_code == 422 and any("two Fill" in i["message"] for i in r.json()["issues"])


def test_preview_day_errors(env):
    assert day_preview(env, workout="wo_nope", km=10).status_code == 404
    assert env.post("/api/preview/workout", {"km": 10}).status_code == 422
    r = day_preview(env, workout="wo_ga", km=2)                                           # the fill minimum
    assert r.status_code == 422 and "minimum" in r.json()["error"] and r.json()["issues"][0]["severity"] == "error"
    r = day_preview(env, workout="wo_ga", km=10, overrides={"b99": {"km": 2}})
    assert r.status_code == 422 and r.json()["issues"][0]["where"]["field"] == "overrides.b99"
    assert env.post("/api/preview/workout", {"workout": "wo_ga", "km": 10, "strides": "none"}).status_code == 422   # v7 slots


# ----------------------------------------------------------------------------- validate
def test_validate_is_clean_on_the_sample_season_and_reports_structured_issues(env):
    v = env.get("/api/validate").json()
    assert v == {"issues": [], "errors": 0, "warnings": 0}
    wo = env.get("/api/workouts/wo_ga").json()
    wo["blocks"].append({"id": "b9", "kind": "set", "set": "set_missing"})
    assert env.put("/api/workouts/wo_ga", wo).status_code == 200                           # rule errors don't block saving
    v = env.get("/api/validate").json()
    assert v["errors"] >= 1 and v["errors"] + v["warnings"] == len(v["issues"])
    first = next(i for i in v["issues"] if i["where"]["kind"] == "workout")
    assert first["severity"] == "error" and first["where"]["id"] == "wo_ga" and first["where"]["field"].startswith("blocks.b9")
    plan = env.get("/api/plans/plan_base").json()
    for d in plan["days"][:2]:
        d["race"] = "final"
    r = env.put("/api/plans/plan_base", plan)                     # a schema rule: refused on write (D-W70)
    assert r.status_code == 422 and r.json()["issues"][0]["where"] == {"kind": "plan", "id": "plan_base", "field": "days"}
    assert "at most 1" in r.json()["issues"][0]["message"]


# ----------------------------------------------------------------------------- weeks
def test_weeks_totals_labels_and_quality(env):
    weeks = env.get("/api/weeks").json()
    cal = env.calendar()
    assert sum(w["km"] for w in weeks) == pytest.approx(sum(e["km"] for e in cal))
    assert sum(w["workouts"] for w in weeks) == SAMPLE_DAYS == sum(1 for _ in cal)
    assert all(re.fullmatch(r"\d{4}-\d{2}-\d{2}", w["week_start"]) for w in weeks)
    import datetime as dt
    assert all(dt.date.fromisoformat(w["week_start"]).weekday() == 0 for w in weeks)            # Mon-Sun weeks
    assert all(w["per_sport"] == {"run": pytest.approx(w["km"])} for w in weeks if w["workouts"])
    assert all(sum(w["by_type_km"].values()) == pytest.approx(w["km"]) for w in weeks)
    assert all(w["time_sec"] > 0 for w in weeks if w["workouts"])
    labelled = [w for w in weeks if w["label"]]
    assert labelled and labelled[0]["label"] == "Base 1" and labelled[0]["phase"] == "Base"
    by_date = {}
    for e in cal:
        by_date.setdefault(dt.date.fromisoformat(e["date"]) - dt.timedelta(days=dt.date.fromisoformat(e["date"]).weekday()), []).append(e)
    vo2_week = next(d for d, es in sorted(by_date.items()) if any(e["workout"] == "wo_vo2" for e in es))
    easy_week = next(d for d, es in sorted(by_date.items()) if all(e["workout"] in ("wo_rec", "wo_ga", "wo_end") for e in es))
    q = {w["week_start"]: w["quality"] for w in weeks}
    assert q[vo2_week.isoformat()] >= 1 and q[easy_week.isoformat()] == 0
    # a range lists every week of it, empty ones too
    r = env.get("/api/weeks", params={"from": "2030-01-02", "to": "2030-01-20"}).json()
    assert [w["week_start"] for w in r] == ["2029-12-31", "2030-01-07", "2030-01-14"] and r[0]["km"] == 0 and r[0]["workouts"] == 0
    assert len(env.get("/api/weeks", params={"from": "2026-11-02", "to": "2026-11-08"}).json()) == 1


# ----------------------------------------------------------------------------- exports
def normalise_ics(b):
    return re.sub(rb"DTSTAMP:\d{8}T\d{6}Z", b"DTSTAMP:" + G.FIXED_DTSTAMP.encode(), b)


def test_the_ics_export_equals_the_reference(env):
    r = env.get("/api/export/ics")
    assert r.status_code == 200 and r.headers["content-type"].startswith("text/calendar")
    assert 'filename="plan.ics"' in r.headers["content-disposition"]
    assert normalise_ics(r.content) == reference("plan.ics")                               # CRLF kept, UTF-8


def test_the_garmin_json_export_equals_the_reference(env):
    r = env.get("/api/export/garmin.json")
    assert r.status_code == 200 and "garmin_workouts.json" in r.headers["content-disposition"]
    out = r.json()
    assert out.pop("generated") == "2026-10-22T09:30:00"
    meta = json.loads(reference("meta.json"))
    assert (out["plan"], out["prefix"]) == (meta["plan"], meta["prefix"])
    assert len(out["workouts"]) == meta["workouts"] and len(out["schedule"]) == meta["dates"]
    assert G._json(out["workouts"]) == reference("workouts.json")
    assert G._json(out["schedule"]) == reference("schedule.json")


def test_exports_follow_the_workspace_and_a_get_changes_nothing(env):
    before = env.file_bytes()
    env.get("/api/export/ics")
    env.get("/api/export/garmin.json")
    assert env.file_bytes() == before and env.get("/api/changes").json()["changes"] == []
    e = next(x for x in env.calendar() if not x["frozen"] and x["workout"] == "wo_ga")
    env.put(f"/api/calendar/{e['id']}", {**e, "km": e["km"] + 1})
    out = env.get("/api/export/garmin.json").json()
    assert {s["date"] for s in out["schedule"]} == {x["date"] for x in env.calendar()}
    assert any(f"· {e['km'] + 1:g} km" in n for n in out["workouts"])
    assert env.post("/api/undo").status_code == 200
    assert normalise_ics(env.get("/api/export/ics").content) == reference("plan.ics")


def test_an_export_of_a_broken_plan_is_refused_with_the_days(env):
    wo = env.get("/api/workouts/wo_ga").json()
    wo["blocks"].append({"id": "b9", "kind": "set", "set": "set_missing"})
    env.put("/api/workouts/wo_ga", wo)
    for path in ("/api/export/ics", "/api/export/garmin.json"):
        r = env.get(path)
        assert r.status_code == 422 and "can't be exported" in r.json()["error"]
        assert r.json()["issues"] and all(re.match(r"\d{4}-\d{2}-\d{2}: ", i["message"]) for i in r.json()["issues"])


def test_the_ics_auto_export_is_a_setting_and_writes_to_the_data_folder(env):
    target = env.folder / "exports" / "plan.ics"
    assert not target.exists()
    s = env.get("/api/settings").json()
    assert env.put("/api/settings", {**s, "ics_auto_export": True}).status_code == 200
    assert target.exists() and normalise_ics(target.read_bytes()) == reference("plan.ics")
    e = next(x for x in env.calendar() if not x["frozen"] and x["workout"] == "wo_ga")
    env.put(f"/api/calendar/{e['id']}", {**e, "km": e["km"] + 1, "note": "auto-export test"})
    assert b"auto-export test" in G.unfold(target.read_bytes())                                  # after every change
    assert not (env.folder / "workspace.json").read_bytes().startswith(b"\xef\xbb\xbf")
    off = env.put("/api/settings", {**env.get("/api/settings").json(), "ics_auto_export": False})
    assert off.status_code == 200
    stamp = target.read_bytes()
    env.put(f"/api/calendar/{e['id']}", {**e, "km": e["km"] + 1, "note": "after switching off"})
    assert target.read_bytes() == stamp and b"after switching off" not in stamp


# ----------------------------------------------------------------------------- .ics date range (D-W169)
def ics_dates(text):
    return re.findall(r"DTSTART;VALUE=DATE:(\d{8})", text)


def ics_events(text):
    return {m.group(1): re.sub(r"DTSTAMP:\S+", "", m.group(0))
            for m in re.finditer(r"BEGIN:VEVENT.*?DTSTART;VALUE=DATE:(\d{8}).*?END:VEVENT", text, re.S)}


def test_the_ics_can_be_limited_to_a_date_range(env):
    full = env.get("/api/export/ics").text
    dates = sorted({e["date"] for e in env.calendar()})
    lo, hi = dates[len(dates) // 3], dates[2 * len(dates) // 3]
    r = env.get(f"/api/export/ics?from={lo}&to={hi}")
    assert r.status_code == 200 and 'filename="plan.ics"' in r.headers["content-disposition"]
    want = [d.replace("-", "") for d in dates if lo <= d <= hi]
    assert sorted(set(ics_dates(r.text))) == want and want
    every, part = ics_events(full), ics_events(r.text)
    assert all(part[d] == every[d] for d in part)                       # same events as the whole file, same UIDs
    assert r.text.startswith("BEGIN:VCALENDAR") and r.text.endswith("END:VCALENDAR\r\n")
    assert sorted(set(ics_dates(env.get(f"/api/export/ics?from={hi}").text))) == [d.replace("-", "") for d in dates if d >= hi]
    assert sorted(set(ics_dates(env.get(f"/api/export/ics?to={lo}").text))) == [d.replace("-", "") for d in dates if d <= lo]
    assert ics_dates(env.get("/api/export/ics?from=1990-01-01&to=1990-12-31").text) == []


def test_a_bad_ics_range_is_refused(env):
    r = env.get("/api/export/ics?from=2026-12-01&to=2026-11-01")
    assert r.status_code == 422 and r.json()["issues"][0]["where"]["field"] == "to"
    assert env.get("/api/export/ics?from=12/01/2026").status_code == 422


def test_a_day_outside_the_ics_range_that_cant_be_built_does_not_block_it(env):
    e = next(x for x in sorted(env.calendar(), key=lambda x: x["date"], reverse=True) if not x["frozen"])
    wo = env.get(f"/api/workouts/{e['workout']}").json()
    wo["blocks"].append({"id": "b9", "kind": "set", "set": "set_missing"})
    env.put(f"/api/workouts/{e['workout']}", wo)
    assert env.get("/api/export/ics").status_code == 422
    first = min(x["date"] for x in env.calendar())
    used = {x["date"] for x in env.calendar() if x.get("workout") == e["workout"] and not x["frozen"]}
    before = min(used)
    ok = [d for d in sorted({x["date"] for x in env.calendar()}) if d < before]
    assert ok
    assert env.get(f"/api/export/ics?from={first}&to={ok[-1]}").status_code == 200


# ----------------------------------------------------------------------------- phase 1 fix pack (Oct 28, 2026): frozen days in the exports, whole weeks
D = dt.date.fromisoformat


def ics_event(text, date):
    """The VEVENT of one date in an .ics text (DTSTAMP removed)."""
    m = re.search(r"BEGIN:VEVENT\r\n((?:(?!END:VEVENT).)*DTSTART;VALUE=DATE:%s.*?)END:VEVENT" % date.replace("-", ""), text, re.S)
    return re.sub(r"DTSTAMP:\S+", "", m.group(1)) if m else None


def free_past_date(env, before="2026-10-21"):
    taken = {e["date"] for e in env.calendar()}
    d = D(before)
    while d.isoformat() in taken:
        d -= dt.timedelta(days=1)
    return d.isoformat()


def new_entry(env, date, workout="wo_ga", km=8, **kw):
    return {"id": "", "date": date, "sport": "run", "workout": workout, "km": km, "overrides": {}, "removed": [],
            "added": [], "local_blocks": None, "strength": None, "note": None, "halfway": None, "week": None,
            "phase": None, "from_plan": None, "garmin": None, "frozen": False, "custom_steps": None, "actual": None, **kw}


def lengthen_ga_warm_up(env, km=2.0):
    wo = env.get("/api/workouts/wo_ga").json()
    wo["blocks"][0]["km"] = km                                   # b1: Warm-up, Distance 1 km
    assert env.put("/api/workouts/wo_ga", wo).status_code == 200


def test_frozen_days_in_the_exports_follow_their_snapshot_not_the_library(env):
    env.clock.set(2026, 11, 20)
    env.get("/api/workspace")                                     # the freeze pass
    cal = env.calendar()
    frozen = [e for e in cal if e["frozen"]]
    ga = [e for e in frozen if e["workout"] == "wo_ga"]
    assert ga and all(e["frozen_snapshot"]["description"] is not None for e in ga)
    ics0 = env.get("/api/export/ics").text
    gj0 = env.get("/api/export/garmin.json").json()
    weeks0 = env.get("/api/weeks", params={"from": "2026-10-12", "to": "2026-11-15"}).json()
    # the reviewer's probe: a library edit (the name pattern and the description), plus a longer warm-up
    wo = env.get("/api/workouts/wo_ga").json()
    wo["name_pattern"] = wo["name_pattern"].replace("{km}", "{km} (new)")
    wo["description"] += " Edited."
    wo["blocks"][0]["km"] = 2.0
    assert env.put("/api/workouts/wo_ga", wo).status_code == 200
    ics1 = env.get("/api/export/ics").text
    gj1 = env.get("/api/export/garmin.json").json()
    for e in frozen:
        assert ics_event(ics1, e["date"]) == ics_event(ics0, e["date"]), e["date"]
    sched0 = {r["date"]: r["workout"] for r in gj0["schedule"]}
    sched1 = {r["date"]: r["workout"] for r in gj1["schedule"]}
    assert all(sched1[e["date"]] == sched0[e["date"]] == e["frozen_snapshot"]["name"] for e in frozen)
    assert all(sched1[e["date"]] in gj1["workouts"] for e in frozen)
    future = next(e for e in cal if not e["frozen"] and e["workout"] == "wo_ga" and e["date"] > "2026-11-20")
    assert "(new)" in sched1[future["date"]]                      # the future follows the library
    # weekly totals of the past weeks: time, quality and type from the snapshot (D-W69)
    weeks1 = env.get("/api/weeks", params={"from": "2026-10-12", "to": "2026-11-15"}).json()
    assert weeks1 == weeks0


def test_a_frozen_day_whose_workout_was_deleted_or_whose_name_clashes_stays_in_the_exports(env):
    # a workout used only by one past day (created on a past date: it freezes at once, item 4)
    wo = copy.deepcopy(env.get("/api/workouts/wo_ga").json())
    wo.update(id="", name="Once", name_pattern="Once{extras} · {km} km")
    assert env.post("/api/workouts", wo).status_code == 201
    past = free_past_date(env)
    r = env.post("/api/calendar", new_entry(env, past, workout="wo_once", km=7))
    assert r.status_code == 201 and r.json()["frozen"] and r.json()["frozen_snapshot"]["name"] == "ALEX · Once · 7 km"
    assert env.delete("/api/workouts/wo_once").status_code == 200      # frozen days never block a delete (D-W20)
    gj = env.get("/api/export/garmin.json").json()
    assert {"date": past, "workout": "ALEX · Once · 7 km"} in gj["schedule"] and "ALEX · Once · 7 km" in gj["workouts"]
    payload = gj["workouts"]["ALEX · Once · 7 km"]
    assert payload["workoutName"] == "ALEX · Once · 7 km" and payload["workoutSegments"][0]["workoutSteps"]
    ev = ics_event(env.get("/api/export/ics").text, past)
    assert ev and "SUMMARY:Once · 7 km" in ev
    # a past GA day, then the warm-up gets longer: future GA days keep the name with another workout (D-W11)
    past2 = free_past_date(env, past)
    assert env.post("/api/calendar", new_entry(env, past2, workout="wo_ga", km=8)).json()["frozen"]
    lengthen_ga_warm_up(env)
    gj = env.get("/api/export/garmin.json").json()
    name = "ALEX · GA · 8 km"
    assert {"date": past2, "workout": name} in gj["schedule"]
    assert gj["workouts"][name]["workoutSegments"][0]["workoutSteps"][0]["endConditionValue"] == 2000.0   # the future's
    assert "1 km" in ics_event(env.get("/api/export/ics").text, past2) or "1.0 km" in ics_event(env.get("/api/export/ics").text, past2)


def test_weeks_are_whole_even_from_the_middle_of_a_week(env):
    full = env.get("/api/weeks", params={"from": "2026-11-02", "to": "2026-11-15"}).json()
    mid = env.get("/api/weeks", params={"from": "2026-11-05", "to": "2026-11-10"}).json()
    assert [w["week_start"] for w in mid] == ["2026-11-02", "2026-11-09"]
    assert mid == full


# ----------------------------------------------------------------------------- pre-gate data pack (Nov 2, 2026): quality is a property of the type (D-W92)
def make_week(env, start="2028-03-06"):
    """Mon: GA, Tue: GA + strides (a speed variant), Wed: VO2 with its main set. Returns the week's start."""
    ws = env.ws()
    ga = next(w for w in ws["workouts"] if w["id"] == "wo_ga")
    vo2 = next(w for w in ws["workouts"] if w["id"] == "wo_vo2")
    run = next(b for b in ga["blocks"] if b["type"] == "Run")
    main = next(b for b in vo2["blocks"] if b.get("main"))
    d = dt.date.fromisoformat(start)
    day = lambda i: (d + dt.timedelta(days=i)).isoformat()
    bodies = [entry_body(day(0)),
              entry_body(day(1), added=[{"after": run["id"], "block": {"id": "d1", "kind": "set", "set": "set_strides"}}]),
              entry_body(day(2), workout="wo_vo2", km=13, overrides={main["id"]: {"params": {"reps": 5, "length": 1000}}})]
    for b in bodies:
        r = env.post("/api/calendar", b)
        assert r.status_code == 201, r.text
    return start


def week_quality(env, start):
    (w,) = [x for x in env.get("/api/weeks", params={"from": start, "to": start}).json() if x["week_start"] == start]
    return w["quality"]


def set_quality(env, **flags):
    types = env.get("/api/types").json()
    for t in types:
        if t["key"] in flags:
            t["quality"] = flags[t["key"]]
    assert env.put("/api/types", types).status_code == 200


def entry_body(date, workout="wo_ga", km=8, **kw):
    return {"id": "", "date": date, "sport": "run", "workout": workout, "km": km, "overrides": {}, "removed": [],
            "added": [], "local_blocks": None, "strength": None, "note": None, "halfway": None, "week": None,
            "phase": None, "from_plan": None, "garmin": None, "frozen": False, "custom_steps": None, "actual": None, **kw}


def test_the_weekly_quality_count_follows_the_types_quality(env):
    start = make_week(env)
    types = {t["key"]: t for t in env.get("/api/types").json()}
    assert types["general_aerobic"]["speed_type"] == "ga_speed" and types["ga_speed"]["quality"] is False
    assert week_quality(env, start) == 1                                  # the season's own list: VO2max yes, GA and GA + speed no
    set_quality(env, general_aerobic=True)                                # a speed variant takes its base type's value
    assert week_quality(env, start) == 3                                  # the GA day, the GA + strides day, the VO2 day
    set_quality(env, general_aerobic=False, vo2max=False)                 # a main set no longer makes a day "quality"
    assert week_quality(env, start) == 0
    set_quality(env, ga_speed=True)                                       # a variant's own flag is ignored: the base rules
    assert week_quality(env, start) == 0


def test_a_quality_type_without_a_main_set_counts(env):
    set_quality(env, general_aerobic=True)
    assert env.post("/api/calendar", entry_body("2028-04-04")).status_code == 201       # a plain GA run, no main set
    assert week_quality(env, "2028-04-03") == 1


def test_a_frozen_day_keeps_the_quality_it_froze_with(env):
    """The past day's snapshot says whether its type was a quality type; changing the type later doesn't change it."""
    vo2 = next(w for w in env.ws()["workouts"] if w["id"] == "wo_vo2")
    main = next(b for b in vo2["blocks"] if b.get("main"))
    body = entry_body("2025-03-04", workout="wo_vo2", km=13, overrides={main["id"]: {"params": {"reps": 5, "length": 1000}}})
    r = env.post("/api/calendar", body)                                   # a day put on a past date freezes at once
    assert r.status_code == 201 and r.json()["frozen"] and r.json()["frozen_snapshot"]["quality"] is True
    assert r.json()["frozen_snapshot"]["type"] == "vo2max"
    assert week_quality(env, "2025-03-03") == 1
    set_quality(env, vo2max=False)
    assert week_quality(env, "2025-03-03") == 1


def test_the_quality_list_lives_in_the_data_not_in_the_code(env):
    listed = {t["key"] for t in env.get("/api/types").json() if t["quality"]}
    assert {"vo2max", "long_run", "endurance"} <= listed and not {"general_aerobic", "ga_speed", "recovery", "recovery_speed"} & listed
    for f in (ROOT / "alex").rglob("*.py"):                               # D-W73: nothing personal ships
        text = f.read_text(encoding="utf-8").replace("get_lactate_threshold", "")   # the Garmin library call (WP6b), not a type key
        assert "lactate_threshold" not in text and "race_pace_speed" not in text, f.name
