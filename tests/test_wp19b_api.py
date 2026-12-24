"""WP19b: the Garmin account tab's API (alex/garmin_library.py through alex/api.py) against the fake Garmin only. No
login, no network: ALEX_GARMIN_TOKENSTORE points at a throw-away folder, and the data folders are temporary.

Covered (docs/sync.md#account-backup-delete-and-restore, without the browser): the data folder is required (not a plan);
the library cache (refresh, no Garmin call on page load, rows, filters / presets, paging, select all filtered,
in_backup); the step preview (from a backup without Garmin, else one read, kept in memory); manual backups and the
backup list with reasons; delete (only the preview's ids, a forged execute refused, the phrase over 10, used / expired
previews, the backup first and a failed backup blocking, a stop on the n-th delete clearing only those links,
Garmin-managed only when ticked, the busy lock); restore (inspect, skip same name + steps and Garmin-managed, round
trip); 429.
"""
import json
from pathlib import Path
import random
import sys
import warnings

import pytest

import fakes
from conftest import BASE_URL, Env

FakeGarmin = fakes.install()

from alex import garmin as G  # noqa: E402
from alex import garmin_library as GL  # noqa: E402
from alex import garmin_sync as GS  # noqa: E402
from alex import garmin_tools as GT  # noqa: E402

TODAY = "2026-10-22"                    # the conftest clock


@pytest.fixture(autouse=True)
def garmin(monkeypatch, tmp_path):
    fakes.install()
    FakeGarmin.reset()
    GS.reset()
    GL.reset()
    monkeypatch.setattr(G, "PAUSE", 0)
    monkeypatch.setattr(GT.time, "sleep", lambda s: None)
    tokens = tmp_path / "tokens"
    tokens.mkdir()
    (tokens / GS.TOKEN_FILE).write_text("{}", encoding="utf-8")
    monkeypatch.setenv(GS.TOKENSTORE_ENV, str(tokens))
    yield
    FakeGarmin.reset()
    GS.reset()
    GL.reset()


@pytest.fixture
def bare(tmp_path, clock):
    """A data folder without a workspace (no plan open)."""
    pytest.importorskip("fastapi")
    from fastapi.testclient import TestClient
    from alex.api import create_app
    from alex.appstate import AppState
    folder = tmp_path / "bare_data"
    folder.mkdir()
    state = AppState(cfg_dir=tmp_path / "cfg_bare", clock=clock, rng=random.Random(3), host="PC-B", session="s-b")
    state.open_folder(folder, remember=False)
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")
        client = TestClient(create_app(state), base_url=BASE_URL)
    yield Env(client, state, folder, clock, tmp_path)
    state.close()


@pytest.fixture
def nofolder(tmp_path, clock):
    from fastapi.testclient import TestClient
    from alex.api import create_app
    from alex.appstate import AppState
    state = AppState(cfg_dir=tmp_path / "cfg_none", clock=clock)
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")
        return TestClient(create_app(state), base_url=BASE_URL)


def steps(*kinds):
    return [{"type": "ExecutableStepDTO", "stepOrder": i + 1, "stepType": {"stepTypeKey": k},
             "endCondition": {"conditionTypeKey": "time"}, "endConditionValue": 60.0 * (i + 1),
             "targetType": {"workoutTargetTypeKey": "no.target"}} for i, k in enumerate(kinds)]


def add(name, kinds=("warmup", "interval", "cooldown"), extra=None, created=None):
    p = {"workoutName": name, "sportType": {"sportTypeKey": "running"},
         "workoutSegments": [{"segmentOrder": 1, "workoutSteps": steps(*kinds)}]}
    p.update(extra or {})
    wid = FakeGarmin().upload_workout(p)["workoutId"]
    if created:
        FakeGarmin.set_dates(wid, created, created)
    return wid


def sched(wid, date):
    FakeGarmin().schedule_workout(wid, date)


def no_garmin(monkeypatch):
    def boom(*a, **k):
        raise AssertionError("Garmin was called")
    for n in ("get_workouts", "get_workout_by_id", "get_scheduled_workouts", "delete_workout", "upload_workout"):
        monkeypatch.setattr(FakeGarmin, n, boom)


def ok(r, code=200):
    assert r.status_code == code, r.text
    return r.json()


def refresh(env, **body):
    return ok(env.post("/api/garmin/library/refresh", body))


def lib(env, **params):
    return ok(env.get("/api/garmin/library", params=params))


def delete_preview(env, ids, managed=()):
    return ok(env.post("/api/garmin/delete/dry-run", {"ids": ids, "include_garmin_managed": list(managed)}))


def delete(env, dry_run_id, phrase=None):
    body = {"dry_run_id": dry_run_id}
    if phrase is not None:
        body["confirm_phrase"] = phrase
    return env.post("/api/garmin/delete", body)


# ----------------------------------------------------------------------------- data folder required, not a plan
@pytest.mark.parametrize("method, path, body", [
    ("GET", "/api/garmin/library", None), ("GET", "/api/garmin/library/ids", None),
    ("GET", "/api/garmin/library/5", None), ("POST", "/api/garmin/library/5/read", {}),
    ("POST", "/api/garmin/library/refresh", {}),
    ("POST", "/api/garmin/backup", {}), ("GET", "/api/garmin/backups", None),
    ("POST", "/api/garmin/backups/inspect", {"file": "x.json"}),
    ("POST", "/api/garmin/delete/dry-run", {"ids": [1]}), ("POST", "/api/garmin/delete", {"dry_run_id": "x"}),
    ("POST", "/api/garmin/restore/dry-run", {"file": "x.json", "ids": [1]}),
    ("POST", "/api/garmin/restore", {"dry_run_id": "x"})])
def test_without_a_data_folder_the_account_tools_say_so(nofolder, method, path, body):
    r = nofolder.request(method, path, json=body)
    assert r.status_code == 409 and r.json()["detail"] == {"setup": "data_folder"}, r.text
    assert "data folder" in r.json()["error"]


# ----------------------------------------------------------------------------- the library cache
def test_no_garmin_call_on_page_load_and_an_empty_cache(bare, monkeypatch):
    no_garmin(monkeypatch)
    page = lib(bare)
    assert page["rows"] == [] and page["total"] == 0 and page["refreshed_at"] is None
    assert ok(bare.get("/api/garmin/library/ids"))["ids"] == []


def test_refresh_writes_the_cache_and_rows_have_dates_links_and_sources(bare, monkeypatch):
    a = add("ALEX · Tempo", created="2025-03-01T10:00:00.0")
    o = add("My run", created="2026-09-01 07:00:00")
    m = add("Coach day", extra={"trainingPlanId": 4})
    sched(a, "2026-10-01")
    sched(a, "2026-11-05")
    sched(a, "2027-12-30")                                  # outside today + 1 year
    sched(m, "2026-10-25")
    res = refresh(bare)
    assert res["workouts"] == 3 and res["calendar_items"] == 3
    assert res["by_source"] == {"alex": 1, "other": 1, "garmin_managed": 1}
    assert res["calendar_from"] == "2025-10-22" and res["calendar_to"] == "2027-10-22"
    f = bare.folder / "garmin-cache" / "library.json"
    data = json.loads(f.read_text(encoding="utf-8"))
    assert data["kind"] == "garmin-library-cache" and not f.read_bytes().startswith(b"\xef\xbb\xbf")
    assert not list(f.parent.glob("*.tmp"))
    no_garmin(monkeypatch)                                  # pages are answered from the cache
    page = lib(bare)
    rows = {r["name"]: r for r in page["rows"]}
    assert page["total"] == 3 and page["refreshed_at"] == "2026-10-22T09:30:00" and page["calendar_from"] == "2025-10-22"
    t = rows["ALEX · Tempo"]
    assert t["source"] == "alex" and t["created"] == "2025-03-01T10:00:00" and t["scheduled"] == ["2026-10-01", "2026-11-05"]
    assert t["last_scheduled"] == "2026-10-01" and t["next_scheduled"] == "2026-11-05"
    assert t["future_scheduled"] == 1 and t["past_scheduled"] == 1 and t["linked_sessions"] == 0 and t["in_backup"] is False
    assert rows["My run"]["created"] == "2026-09-01T07:00:00" and rows["My run"]["scheduled"] == []
    assert rows["Coach day"]["source"] == "garmin_managed"


def test_filters_presets_paging_and_select_all_filtered(bare):
    old = [add(f"ALEX · Old {i:03d}", created="2025-01-15T08:00:00.0") for i in range(230)]
    new = [add(f"New {i:03d}", created="2026-10-01T08:00:00.0") for i in range(20)]
    m = add("ALEX · Coach", extra={"atpPlanId": 1}, created="2025-01-01T08:00:00.0")
    for i in old[:5]:
        sched(i, "2026-03-01")
    sched(old[5], "2026-11-01")
    sched(new[0], "2026-10-10")
    refresh(bare)
    p1 = lib(bare)
    assert p1["total"] == 251 and len(p1["rows"]) == 200 and p1["pages"] == 2 and p1["page_size"] == 200
    assert len(lib(bare, page=2)["rows"]) == 51
    assert lib(bare, source="alex")["total"] == 230
    assert lib(bare, q="new 01")["total"] == 10                                         # case-insensitive
    assert lib(bare, scheduled="false")["total"] == 251 - 7
    assert lib(bare, created_before="2025-06-01")["total"] == 231
    assert lib(bare, used_after="2026-10-01")["total"] == 2                             # old[5], new[0]
    assert lib(bare, unused_since="2026-04-01")["total"] == 249
    assert lib(bare, unused_since="2026-04-01", source="other", q="new")["total"] == 19
    # today is Oct 22: New 000 (Oct 10) has no next date; rows without one come last, by name
    assert [r["name"] for r in lib(bare, sort="next_scheduled")["rows"][:2]] == ["ALEX · Old 005", "ALEX · Coach"]
    assert [r["name"] for r in lib(bare, sort="last_scheduled", desc="true")["rows"][:2]] == ["New 000", "ALEX · Old 000"]
    assert r_status(bare.get("/api/garmin/library", params={"created_before": "1/2/2025"})) == 422
    sel = ok(bare.get("/api/garmin/library/ids", params={"source": "alex"}))
    assert sel["ids"] == sorted(old) and sel["total"] == 230                             # across both pages
    sel = ok(bare.get("/api/garmin/library/ids", params={"q": "ALEX"}))
    assert m not in sel["ids"] and sel["garmin_managed_ids"] == [m]                     # select-all never ticks them
    sel = ok(bare.get("/api/garmin/library/ids", params={"q": "ALEX", "include_garmin_managed": "true"}))
    assert m in sel["ids"] and len(sel["rows"]) == 231 and sel["garmin_managed_ids"] == []
    assert next(r for r in sel["rows"] if r["id"] == old[5])["future_scheduled"] == 1
    # "Show Garmin-managed workouts" off: they are not listed at all, unless the source filter asks for them
    assert lib(bare, hide_garmin_managed="true")["total"] == 250
    assert m not in [r["id"] for r in lib(bare, hide_garmin_managed="true", page=2)["rows"]]
    assert lib(bare, hide_garmin_managed="true", source="garmin_managed")["total"] == 1
    sel = ok(bare.get("/api/garmin/library/ids", params={"q": "ALEX", "hide_garmin_managed": "true"}))
    assert sel["total"] == 230 and sel["garmin_managed_ids"] == []


def r_status(r):
    return r.status_code


def test_in_backup_follows_the_backup_folder(bare):
    a, b = add("A"), add("B")
    refresh(bare)
    assert not any(r["in_backup"] for r in lib(bare)["rows"])
    res = ok(bare.post("/api/garmin/backup", {"scope": "ids", "ids": [a]}))
    assert res["reason"] == "manual" and res["counts"]["workouts"] == 1 and res["file"].startswith("garmin-backup-")
    assert {r["id"]: r["in_backup"] for r in lib(bare)["rows"]} == {a: True, b: False}
    (bare.folder / "garmin-backups" / res["file"]).unlink()
    assert not any(r["in_backup"] for r in lib(bare)["rows"])


def test_step_preview_from_a_backup_without_garmin_then_from_garmin_once(bare, monkeypatch):
    a = add("ALEX · Intervals", ("warmup", "interval", "recovery", "cooldown"))
    b = add("Other", ("warmup",))
    refresh(bare)
    ok(bare.post("/api/garmin/backup", {"scope": "ids", "ids": [a]}))
    calls = []
    orig = FakeGarmin.get_workout_by_id

    def spy(self, i):
        calls.append(i)
        return orig(self, i)
    monkeypatch.setattr(FakeGarmin, "get_workout_by_id", spy)
    d = ok(bare.get(f"/api/garmin/library/{a}"))
    assert d["from"] == "backup" and d["backup_file"] and calls == []
    assert [s["step_type"] for s in d["steps"]] == ["warmup", "interval", "recovery", "cooldown"]
    st = d["steps"][1]
    assert (st["kind"], st["step_type"], st["end"], st["end_value"], st["target"]["type"]) == (
        "step", "interval", "time", 120, "none")
    d = ok(bare.get(f"/api/garmin/library/{b}"))                                   # no backup: never Garmin (GET)
    assert d["steps"] is None and d["from"] is None and calls == []
    d = ok(bare.post(f"/api/garmin/library/{b}/read", {}))                          # the POST reads it
    assert d["from"] == "garmin" and calls == [b] and d["source"] == "other"
    ok(bare.get(f"/api/garmin/library/{b}"))
    assert calls == [b]                                                             # kept in memory
    ok(bare.post(f"/api/garmin/library/{a}/read", {}))
    assert calls == [b, a]


def test_backups_list_reasons_and_inspect(bare):
    a, b = add("ALEX · A"), add("Mine")
    m = add("Coach", extra={"trainingPlanId": 1})
    sched(a, "2026-11-02")
    sched(a, "2026-09-02")
    ok(bare.post("/api/garmin/backup", {}))
    ok(bare.post("/api/garmin/backup", {"scope": "alex"}))
    rows = ok(bare.get("/api/garmin/backups"))
    assert [r["scope"] for r in rows] == ["alex", "all"] and {r["reason"] for r in rows} == {"manual"}
    assert rows[1]["workouts"] == 3 and rows[1]["calendar_items"] == 2 and rows[0]["workouts"] == 1
    # an automatic backup (no reason in the file): "first" when the marker names it, else none
    auto = GT.backup(FakeGarmin(), bare.folder / "garmin-backups", sleep=lambda: None)
    assert {r["file"]: r["reason"] for r in ok(bare.get("/api/garmin/backups"))}[auto.name] is None
    marker = bare.folder / "garmin-backups" / GS.BACKUP_MARKER
    marker.write_text(json.dumps({"backup": auto.name}), encoding="utf-8")
    listed = ok(bare.get("/api/garmin/backups"))
    assert {r["file"]: r["reason"] for r in listed}[auto.name] == "first" and len(listed) == 3
    # the account now: A deleted, Mine renamed copy with other steps
    FakeGarmin().delete_workout(a)
    refresh(bare)
    page = ok(bare.post("/api/garmin/backups/inspect", {"file": rows[1]["file"]}))
    now = {r["id"]: r for r in page["rows"]}
    assert now[a]["in_account_now"] == "no" and now[b]["in_account_now"] == "same_id"
    assert now[m]["restorable"] is False and now[a]["restorable"] is True
    assert now[a]["scheduled"] == ["2026-09-02", "2026-11-02"] and now[a]["next_scheduled"] == "2026-11-02"
    assert page["file"] == rows[1]["file"] and page["total"] == 3
    assert r_status(bare.post("/api/garmin/backups/inspect", {"file": "../x.json"})) == 422
    assert r_status(bare.post("/api/garmin/backups/inspect", {"file": "nope.json"})) == 404


def test_backup_folder_option_refuses_the_app_folder(bare):
    from alex.store import APP_DIR
    r = bare.post("/api/garmin/backup", {"folder": str(APP_DIR / "garmin-backups")})
    assert r.status_code == 422 and "app folder" in r.json()["error"]
    other = bare.tmp / "elsewhere"
    res = ok(bare.post("/api/garmin/backup", {"folder": str(other)}))
    assert res["path"].startswith(str(other)) and len(ok(bare.get("/api/garmin/backups",
                                                                 params={"folder": str(other)}))) == 1


# ----------------------------------------------------------------------------- delete
def test_delete_only_the_previewed_ids_after_a_backup_of_exactly_them(bare):
    a, b, keep = add("ALEX · A"), add("ALEX · B"), add("ALEX · Keep")
    sched(a, "2026-11-01")
    sched(a, "2026-10-01")
    sched(keep, "2026-11-01")
    refresh(bare)
    pv = delete_preview(bare, [a, b])
    assert pv["to_delete"] == 2 and pv["confirm_phrase"] is None and pv["future_scheduled"] == 1
    assert pv["past_scheduled"] == 1 and pv["linked_sessions"] == 0 and not pv["nothing_to_do"]
    assert {r["id"]: r["action"] for r in pv["rows"]} == {a: "delete", b: "delete"}
    # a forged execute (other ids in the body) is refused before anything happens
    assert r_status(bare.post("/api/garmin/delete", {"dry_run_id": pv["dry_run_id"], "ids": [keep]})) == 422
    res = ok(delete(bare, pv["dry_run_id"]))
    assert res["deleted"] == [a, b] and res["not_deleted"] == [] and res["done"] == {"deleted": 2, "unlinked": 0}
    assert res["backup_reason"] == "before delete" and res["stopped"] is None
    assert set(FakeGarmin.W) == {keep} and [v["workoutId"] for v in FakeGarmin.C.values()] == [keep]
    d = GT.load(res["backup_file"])
    assert sorted(w["id"] for w in d["workouts"]) == [a, b] and d["meta"]["reason"] == "before delete"
    assert sorted(c["date"] for c in d["calendar"]) == ["2026-10-01", "2026-11-01"]
    assert [r["id"] for r in lib(bare)["rows"]] == [keep]                        # the cache follows
    assert {r["file"]: r["reason"] for r in ok(bare.get("/api/garmin/backups"))}[
        res["backup_file"].split("\\")[-1].split("/")[-1]] == "before delete"
    r = delete(bare, pv["dry_run_id"])                                            # used
    assert r.status_code == 409 and r.json()["detail"]["garmin"] == "stale"
    assert r_status(delete(bare, "nope")) == 409


def test_an_expired_preview_is_refused(bare):
    a = add("A")
    pv = delete_preview(bare, [a])
    GL._runs[pv["dry_run_id"]].created -= GL.DRY_RUN_TTL_S + 1
    assert r_status(delete(bare, pv["dry_run_id"])) == 409 and a in FakeGarmin.W


def test_the_phrase_is_checked_server_side_over_ten(bare):
    ids = [add(f"ALEX · {i}") for i in range(11)]
    pv = delete_preview(bare, ids)
    assert pv["confirm_phrase"] == "DELETE 11"
    for phrase in (None, "", "DELETE 10", "delete 11"):
        r = delete(bare, pv["dry_run_id"], phrase)
        assert r.status_code == 422 and r.json()["detail"]["confirm_phrase"] == "DELETE 11", phrase
        assert r.json()["issues"][0]["where"]["field"] == "confirm_phrase"
    assert len(FakeGarmin.W) == 11 and not (bare.folder / "garmin-backups").exists()
    res = ok(delete(bare, pv["dry_run_id"], "DELETE 11"))                         # the preview stayed valid
    assert len(res["deleted"]) == 11 and FakeGarmin.W == {}


def test_garmin_managed_only_when_ticked_by_itself(bare):
    a = add("ALEX · A")
    m = add("Coach", extra={"trainingPlanId": 2})
    refresh(bare)
    pv = delete_preview(bare, [a, m])
    rows = {r["id"]: r for r in pv["rows"]}
    assert rows[m]["action"] == "skip" and rows[m]["reason"] == "garmin_managed" and pv["garmin_managed"] == 1
    ok(delete(bare, pv["dry_run_id"]))
    assert m in FakeGarmin.W and a not in FakeGarmin.W
    pv = delete_preview(bare, [], managed=[m])
    assert pv["to_delete"] == 1 and pv["garmin_managed_deleted"] == 1
    ok(delete(bare, pv["dry_run_id"]))
    assert m not in FakeGarmin.W


def test_a_failed_backup_blocks_the_delete_and_keeps_the_preview(bare):
    a, b = add("A"), add("B")
    pv = delete_preview(bare, [a, b])
    FakeGarmin.fail_at("get_scheduled_workouts", 1, "error")
    r = delete(bare, pv["dry_run_id"])
    assert r.status_code == 502 and "nothing was deleted" in r.json()["error"]
    assert set(FakeGarmin.W) == {a, b} and not list((bare.folder / "garmin-backups").glob("*.json"))
    FakeGarmin.fail_at("get_workouts", 1, "429")
    r = delete(bare, pv["dry_run_id"])
    assert r.status_code == 429 and r.json()["detail"]["garmin"] == "rate_limited" and set(FakeGarmin.W) == {a, b}
    assert ok(delete(bare, pv["dry_run_id"]))["deleted"] == [a, b]


def test_the_busy_lock_refuses_a_delete_while_a_push_runs(bare):
    a = add("A")
    pv = delete_preview(bare, [a])
    assert GS._busy.acquire(blocking=False)
    try:
        for r in (delete(bare, pv["dry_run_id"]), bare.post("/api/garmin/delete/dry-run", {"ids": [a]}),
                  bare.post("/api/garmin/library/refresh", {}), bare.post("/api/garmin/backup", {}),
                  bare.post("/api/garmin/restore", {"dry_run_id": "x"})):
            assert r.status_code == 409 and r.json()["detail"]["garmin"] == "busy", r.text
    finally:
        GS._busy.release()
    assert a in FakeGarmin.W
    ok(delete(bare, pv["dry_run_id"]))
    assert GS.progress() == {"active": False}


def test_429_on_refresh_and_on_the_preview(bare):
    add("A")
    FakeGarmin.fail_at("get_workouts", 1, "429")
    r = bare.post("/api/garmin/library/refresh", {})
    assert r.status_code == 429 and r.json()["detail"]["garmin"] == "rate_limited" and "Wait" in r.json()["error"]
    assert not (bare.folder / "garmin-cache" / "library.json").exists()
    FakeGarmin.fail_at("get_workout_by_id", 1, "429")
    assert r_status(bare.post("/api/garmin/delete/dry-run", {"ids": [101]})) == 429


def test_without_saved_tokens_the_account_tools_ask_for_a_login(bare, monkeypatch, tmp_path):
    monkeypatch.setenv(GS.TOKENSTORE_ENV, str(tmp_path / "no-tokens"))
    GS.reset()
    r = bare.post("/api/garmin/library/refresh", {})
    assert r.status_code == 401 and r.json()["detail"]["garmin"] == "login_required"


# ----------------------------------------------------------------------------- delete with a plan open (links)
def _push(env, to):
    d = ok(env.post("/api/garmin/dry-run", {"action": "push", "to": to}))
    ok(env.client.post("/api/garmin/push", json={"dry_run_id": d["dry_run_id"]}, headers={"If-Match": env.etag()}))


def test_a_stop_on_the_nth_delete_clears_only_the_links_of_what_was_deleted(env):
    _push(env, "2026-11-18")
    linked = {}
    for e in env.calendar():
        if e.get("garmin"):
            linked.setdefault(e["garmin"]["workout_id"], []).append(e["id"])
    ids = sorted(linked)[:4]
    assert len(ids) == 4
    refresh(env)
    page = {r["id"]: r for r in lib(env)["rows"]}
    assert all(page[i]["linked_sessions"] == len(linked[i]) for i in ids)
    pv = delete_preview(env, ids)
    assert pv["linked_sessions"] == sum(len(linked[i]) for i in ids)
    assert any("will show as not on Garmin" in ln for ln in pv["lines"])
    FakeGarmin.fail_at("delete_workout", 3, "429")
    res = ok(delete(env, pv["dry_run_id"]))
    assert res["deleted"] == ids[:2] and res["not_deleted"] == ids[2:] and res["stopped"] == "rate_limited"
    assert res["done"]["unlinked"] == len(linked[ids[0]]) + len(linked[ids[1]])
    now = {e["id"]: e.get("garmin") for e in env.calendar()}
    for wid, entries in linked.items():
        for eid in entries:
            assert (now[eid] is None) == (wid in ids[:2]), (wid, eid)
    labels = [ch["label"] for ch in ok(env.get("/api/changes"))["changes"]]
    assert labels.count("Garmin delete") == 1                                    # one system change
    st = ok(env.get("/api/garmin/status"))
    assert st["pending_changes"] >= sum(len(linked[i]) for i in ids[:2])


def test_delete_refused_while_the_plan_is_read_only(env, monkeypatch):
    a = add("Other")
    pv = delete_preview(env, [a])
    from alex.store import LockedError

    def locked(*a, **k):
        raise LockedError("open read-only", detail={})
    monkeypatch.setattr(env.state.store, "apply_change", locked)
    r = delete(env, pv["dry_run_id"])
    assert r.status_code == 423 and a in FakeGarmin.W


# ----------------------------------------------------------------------------- restore
def test_restore_round_trip_and_skips(bare):
    a = add("ALEX · Tempo", ("warmup", "interval", "cooldown"))
    b = add("Hills", ("warmup", "interval", "interval", "cooldown"))
    m = add("Coach", extra={"trainingPlanId": 5})
    s = add("Same")
    sched(a, "2026-10-01")
    sched(a, "2026-11-12")
    sched(b, "2026-12-24")
    refresh(bare)
    pv = delete_preview(bare, [a, b, m], managed=[m])
    res = ok(delete(bare, pv["dry_run_id"]))
    file = res["backup_file"]
    assert set(FakeGarmin.W) == {s}
    full = ok(bare.post("/api/garmin/backup", {}))                               # holds "Same" too
    page = ok(bare.post("/api/garmin/backups/inspect", {"file": file}))
    assert {r["id"]: r["in_account_now"] for r in page["rows"]} == {a: "no", b: "no", m: "no"}
    rp = ok(bare.post("/api/garmin/restore/dry-run", {"file": file, "ids": [a, b, m]}))
    assert rp["action"] == "restore" and rp["counts"]["create"] == 2 and rp["counts"]["schedule"] == 2
    assert rp["lines"][0] == "Restore 2 workouts, schedule 2 days:" and not rp["nothing_to_do"]
    assert {(r["op"], r.get("reason")) for r in rp["rows"] if r["workout_id"] == m} == {("keep", "garmin_managed")}
    done = ok(bare.post("/api/garmin/restore", {"dry_run_id": rp["dry_run_id"]}))
    assert done["done"] == {"created": 2, "scheduled": 2} and done["stopped"] is None
    new = {int(k): v for k, v in done["id_map"].items()}
    assert set(new) == {a, b} and FakeGarmin.W[new[a]]["workoutName"] == "ALEX · Tempo"
    assert sorted((v["workoutId"], v["date"]) for v in FakeGarmin.C.values()) == sorted(
        [(new[a], "2026-11-12"), (new[b], "2026-12-24")])
    assert {r["name"] for r in lib(bare)["rows"]} == {"Same", "ALEX · Tempo", "Hills"}   # the cache follows
    assert r_status(bare.post("/api/garmin/restore", {"dry_run_id": rp["dry_run_id"]})) == 409
    # restoring again: the same name and steps are on Garmin now
    again = ok(bare.post("/api/garmin/restore/dry-run", {"file": file, "ids": [a, b]}))
    assert again["nothing_to_do"] and {r.get("reason") for r in again["rows"]} == {"same_content", "already_scheduled"}
    assert {r["account_id"] for r in again["rows"] if r["reason"] == "same_content"} == {new[a], new[b]}
    # "all days" still has the past one the first restore left out
    past = ok(bare.post("/api/garmin/restore/dry-run", {"file": file, "ids": [a, b], "reschedule": "all"}))
    assert [(r["date"], r["workout_id"]) for r in past["rows"] if r["op"] == "schedule"] == [("2026-10-01", a)]
    # inspect a full backup: Same is there with its id
    page = ok(bare.post("/api/garmin/backups/inspect", {"file": full["file"]}))
    assert {r["name"]: r["in_account_now"] for r in page["rows"]}["Same"] == "same_id"


def test_restore_request_rules(bare):
    add("A")
    f = ok(bare.post("/api/garmin/backup", {}))["file"]
    assert r_status(bare.post("/api/garmin/restore/dry-run", {"file": f, "ids": []})) == 422
    assert r_status(bare.post("/api/garmin/restore/dry-run", {"file": f})) == 422
    assert r_status(bare.post("/api/garmin/restore/dry-run", {"file": f, "ids": [1], "filters": {}})) == 422
    assert r_status(bare.post("/api/garmin/restore/dry-run", {"file": "missing.json", "ids": [1]})) == 404
    bad = bare.folder / "garmin-backups" / "garmin-backup-bad.json"
    bad.write_text("{}", encoding="utf-8")
    assert r_status(bare.post("/api/garmin/restore/dry-run", {"file": bad.name, "ids": [1]})) == 422


def test_openapi_lists_the_account_models(bare):
    doc = ok(bare.get("/openapi.json"))
    schemas = doc["components"]["schemas"]
    assert {"linked_sessions", "last_scheduled", "next_scheduled"} <= set(schemas["LibraryRow"]["properties"])
    assert "include_garmin_managed" in schemas["DeleteDryRunRequest"]["properties"]
    assert {"future_scheduled", "linked_sessions"} <= set(schemas["DeleteDryRunResult"]["properties"])
    assert "filters" not in schemas["RestoreRequest"]["properties"]
    assert "in_account_now" in schemas["InspectRow"]["properties"]
    assert "reason" in schemas["BackupFileRow"]["properties"]
    for path in ("/api/garmin/library/ids", "/api/garmin/library/{workout_id}", "/api/garmin/delete"):
        for op in doc["paths"][path].values():
            assert op.get("summary"), path
    assert sys.modules["garminconnect"].Garmin is FakeGarmin


# ============================================================================= wave 3b review fix pack (Nov 19)
BS = chr(92)


def test_fix1_listing_only_marker_library_and_delete_preview_agree(bare, monkeypatch):
    m = add("Coach X", extra={"trainingPlanId": 9})
    orig = FakeGarmin.get_workout_by_id

    def detail_without_marker(self, i):
        d = dict(orig(self, i))
        d.pop("trainingPlanId", None)
        return d
    monkeypatch.setattr(FakeGarmin, "get_workout_by_id", detail_without_marker)
    refresh(bare)
    assert lib(bare)["rows"][0]["source"] == "garmin_managed"
    pv = delete_preview(bare, [m])
    assert [(r["source"], r["action"]) for r in pv["rows"]] == [("garmin_managed", "skip")] and pv["to_delete"] == 0
    ok(delete(bare, pv["dry_run_id"]))
    assert m in FakeGarmin.W


def test_fix1_a_detail_only_marker_found_by_the_preview_marks_the_cache(bare):
    m = add("Coach Z")
    refresh(bare)
    assert lib(bare)["rows"][0]["source"] == "other"
    FakeGarmin.set_managed(m)                         # the detail has it; the fake's listing too, but not the cache
    pv = delete_preview(bare, [m])
    assert pv["rows"][0]["source"] == "garmin_managed"
    assert lib(bare)["rows"][0]["source"] == "garmin_managed"


def test_fix2_calendar_only_marker_backup_inspect_and_restore_treat_it_as_managed(bare):
    m = add("Coach Y")
    FakeGarmin.nid[0] += 1
    sid = FakeGarmin.nid[0]
    FakeGarmin.C[sid] = {"id": sid, "workoutId": m, "date": "2026-11-02", "title": "Coach Y", "itemType": "workout",
                         "trainingPlanId": 3}
    refresh(bare)
    assert lib(bare)["rows"][0]["source"] == "garmin_managed"
    pv = delete_preview(bare, [], managed=[m])
    res = ok(delete(bare, pv["dry_run_id"]))
    data = GT.load(res["backup_file"])
    assert [w["tag"] for w in data["workouts"]] == ["garmin_managed"]
    name = res["backup_file"].replace("\\", "/").split("/")[-1]
    ins = ok(bare.post("/api/garmin/backups/inspect", {"file": name}))
    assert [(r["source"], r["restorable"]) for r in ins["rows"]] == [("garmin_managed", False)]
    rp = ok(bare.post("/api/garmin/restore/dry-run", {"file": name, "ids": [m]}))
    assert [(r["op"], r.get("reason")) for r in rp["rows"]] == [("keep", "garmin_managed")] and rp["nothing_to_do"]


def test_fix3_a_before_delete_backup_never_stands_for_the_push_daily_backup(bare):
    import datetime as dt
    from types import SimpleNamespace
    a = add("Other A")
    marker = GS.backup_marker(bare.folder)
    marker.parent.mkdir(parents=True, exist_ok=True)
    marker.write_text(json.dumps({"backup": "garmin-backup-20200101-000000.json"}), encoding="utf-8")
    pv = delete_preview(bare, [a])
    res = ok(delete(bare, pv["dry_run_id"]))
    assert res["backup_file"].endswith("-delete.json")
    b = add("Other B")
    sel = ok(bare.post("/api/garmin/backup", {"scope": "ids", "ids": [b]}))
    alex = ok(bare.post("/api/garmin/backup", {"scope": "alex"}))
    assert sel["file"].endswith("-selected.json") and alex["file"].endswith("-alex.json")
    today = dt.date.today()
    ws = SimpleNamespace(settings=SimpleNamespace(garmin_backup_first=None))
    assert GS.todays_backup(bare.folder, today) is None
    assert GS.backup_plan(ws, bare.folder, today, True) == (True, "daily", None)
    full = ok(bare.post("/api/garmin/backup", {}))
    assert GS.backup_plan(ws, bare.folder, today, True) == (False, "already_today", full["file"])
    rows = {r["file"]: (r["reason"], r["scope"]) for r in ok(bare.get("/api/garmin/backups"))}
    assert rows[res["backup_file"].replace("\\", "/").split("/")[-1]] == ("before delete", "ids")
    assert rows[sel["file"]] == ("manual", "ids") and rows[alex["file"]] == ("manual", "alex")


def test_fix4_a_second_restore_preview_of_the_folder_is_stale_after_a_restore(bare):
    a = add("ALEX · Tempo")
    res = ok(bare.post("/api/garmin/backup", {"scope": "all"}))
    FakeGarmin().delete_workout(a)
    p1 = ok(bare.post("/api/garmin/restore/dry-run", {"file": res["file"], "ids": [a]}))
    p2 = ok(bare.post("/api/garmin/restore/dry-run", {"file": res["file"], "ids": [a]}))
    ok(bare.post("/api/garmin/restore", {"dry_run_id": p1["dry_run_id"]}))
    r2 = bare.post("/api/garmin/restore", {"dry_run_id": p2["dry_run_id"]})
    assert r2.status_code == 409 and r2.json()["detail"]["garmin"] == "stale"
    assert [w["workoutName"] for w in FakeGarmin.W.values()] == ["ALEX · Tempo"]          # uploaded once


def test_fix4_delete_previews_sharing_ids_are_stale_after_a_delete(bare):
    a, b, c = add("Other A"), add("Other B"), add("Other C")
    p1 = delete_preview(bare, [a])
    p2 = delete_preview(bare, [a, b])
    p3 = delete_preview(bare, [c])
    ok(delete(bare, p1["dry_run_id"]))
    r2 = delete(bare, p2["dry_run_id"])
    assert r2.status_code == 409 and r2.json()["detail"]["garmin"] == "stale" and b in FakeGarmin.W
    assert ok(delete(bare, p3["dry_run_id"]))["deleted"] == [c]                         # no shared id: still valid


def test_fix5_a_previewed_id_gone_before_the_run_answers_409_stale(bare):
    a, b = add("Other A"), add("Other B")
    pv = delete_preview(bare, [a, b])
    FakeGarmin().delete_workout(b)
    r = delete(bare, pv["dry_run_id"])
    assert r.status_code == 409 and r.json()["detail"]["garmin"] == "stale", r.text
    assert "not on Garmin any more" in r.json()["error"] and "look" in r.json()["error"]
    assert a in FakeGarmin.W and not list((bare.folder / "garmin-backups").glob("*.json"))
    assert r_status(delete(bare, pv["dry_run_id"])) == 409                           # the preview is gone too


def test_fix6_backup_folder_prefixes_and_unc_into_the_app_folder_are_refused(bare):
    import os
    from alex.store import APP_DIR
    a = add("A")
    app = str(APP_DIR)
    tries = [app.upper() + os.sep + "sub", str(APP_DIR / "web" / ".." / "x")]
    if os.name == "nt":
        tries += [BS * 2 + "?" + BS + app + BS + "sub", BS * 2 + "." + BS + app + BS + "sub"]
        unc = BS * 2 + "localhost" + BS + app[0] + "$" + app[2:]
        if os.path.isdir(unc):
            tries += [unc + BS + "sub", BS * 2 + "?" + BS + "UNC" + BS + unc[2:] + BS + "sub"]
    for folder in tries:
        r = bare.post("/api/garmin/backup", {"scope": "ids", "ids": [a], "folder": folder})
        assert r.status_code == 422 and "app folder" in r.json()["error"], folder
    assert not (APP_DIR / "sub").exists() and not (APP_DIR / "x").exists()
    if os.name == "nt":                                      # a prefixed folder elsewhere works, written plainly
        other = bare.tmp / "elsewhere"
        res = ok(bare.post("/api/garmin/backup", {"folder": BS * 2 + "?" + BS + str(other)}))
        assert res["path"].startswith(os.path.realpath(str(other)))


def test_fix8_the_get_never_calls_garmin_and_the_post_reads_it(bare, monkeypatch):
    b = add("Other", ("warmup",))
    refresh(bare)
    calls = []
    orig = FakeGarmin.get_workout_by_id

    def spy(self, i):
        calls.append(i)
        return orig(self, i)
    monkeypatch.setattr(FakeGarmin, "get_workout_by_id", spy)
    d = ok(bare.get(f"/api/garmin/library/{b}", params={"fresh": "true"}))
    assert d["steps"] is None and d["from"] is None and d["name"] == "Other" and calls == []
    d = ok(bare.post(f"/api/garmin/library/{b}/read", {}))
    assert d["from"] == "garmin" and [s["step_type"] for s in d["steps"]] == ["warmup"] and calls == [b]
    assert ok(bare.get(f"/api/garmin/library/{b}"))["from"] == "garmin" and calls == [b]    # kept in memory


def test_fix11_restore_preview_warns_about_an_existing_name(bare):
    b = add("Hills", ("warmup", "interval", "cooldown"))
    f = ok(bare.post("/api/garmin/backup", {}))["file"]
    FakeGarmin().update_workout(b, {**FakeGarmin.W[b], "workoutSegments": [{"workoutSteps": steps("interval")}]})
    rp = ok(bare.post("/api/garmin/restore/dry-run", {"file": f, "ids": [b], "reschedule": "none"}))
    (row,) = rp["rows"]
    assert row["op"] == "create" and row["warning"] == "same_name"
    assert row["message"].startswith("Garmin already has a workout named Hills with other steps (")
    assert row["diff"] == "the workout: 3 steps in the backup, 1 on Garmin"
    assert "warning" in ok(bare.get("/openapi.json"))["components"]["schemas"]["RestoreRow"]["properties"]


def test_fix_nit_the_phrase_must_match_exactly(bare):
    ids = [add(f"Other {i}") for i in range(11)]
    pv = delete_preview(bare, ids)
    for phrase in (" DELETE 11", "DELETE 11 ", " DELETE 11 ", "DELETE  11"):
        assert r_status(delete(bare, pv["dry_run_id"], phrase)) == 422, phrase
    assert len(FakeGarmin.W) == 11


def test_fix_nit_request_sizes_are_capped(bare):
    many = list(range(1, 2002))
    assert r_status(bare.post("/api/garmin/delete/dry-run", {"ids": many})) == 422
    assert r_status(bare.post("/api/garmin/delete/dry-run", {"ids": many[:1500],
                                                             "include_garmin_managed": many[1500:]})) == 422
    assert r_status(bare.post("/api/garmin/backup", {"scope": "ids", "ids": many})) == 422
    assert r_status(bare.post("/api/garmin/restore/dry-run", {"file": "x.json", "ids": many})) == 422
    r = bare.post("/api/garmin/library/refresh", {"calendar_from": "2024-01-01", "calendar_to": "2027-06-01"})
    assert r.status_code == 422 and "3 years" in r.json()["error"]
    r = bare.post("/api/garmin/backup", {"calendar_from": "2024-01-01", "calendar_to": "2027-06-01"})
    assert r.status_code == 422 and "3 years" in r.json()["error"]
    assert FakeGarmin.CALLS == {} or sum(FakeGarmin.CALLS.values()) == 0                  # refused before Garmin


def test_inspect_says_unread_rather_than_other_steps_when_the_steps_are_not_known(bare):
    """Real-account test (Nov 20): a restored workout read as "same name, other steps" in the restore picker because
    its new copy's steps were never read; only the preview (which reads Garmin) said "same name and steps"."""
    a = add("ALEX · Endurance")
    ok(bare.post("/api/garmin/backup", {}))
    file = ok(bare.get("/api/garmin/backups"))[0]["file"]
    FakeGarmin().delete_workout(a)
    c = add("ALEX · Endurance")                                   # the restored copy: a new id, steps never read
    refresh(bare)
    now = lambda: {r["id"]: r for r in ok(bare.post("/api/garmin/backups/inspect", {"file": file}))["rows"]}[a]["in_account_now"]
    assert now() == "same_name_unread"
    ok(bare.post(f"/api/garmin/library/{c}/read", {}))           # the step preview read it: now known, the same
    assert now() == "same_content"
    FakeGarmin().update_workout(c, {**FakeGarmin.W[c], "workoutSegments": [{"workoutSteps": steps("interval")}]})
    refresh(bare)
    ok(bare.post(f"/api/garmin/library/{c}/read", {}))
    assert now() == "same_name"                                   # known and different


# ----------------------------------------------------------------------------- the backup before a delete (D-W219)
def _restorable(env, file, wid):
    page = ok(env.post("/api/garmin/backups/inspect", {"file": file}))
    return {r["id"]: r for r in page["rows"]}[wid]


def test_a_delete_covered_by_a_full_backup_copies_it_without_reading_garmin_again(bare):
    a, b = add("ALEX · A"), add("Mine")
    sched(a, "2026-11-02")
    sched(a, "2026-09-02")
    full = ok(bare.post("/api/garmin/backup", {}))["file"]
    ok(bare.post("/api/garmin/backup", {"scope": "ids", "ids": [b]}))   # a newer selected backup: never the cover
    pv = delete_preview(bare, [a])
    assert pv["covered_by"]["file"] == full
    FakeGarmin.CALLS.clear()
    res = ok(delete(bare, pv["dry_run_id"]))
    assert res["copied_from"] == full and res["deleted"] == [a]
    assert FakeGarmin.CALLS.get("get_workout_by_id", 0) == 0 and FakeGarmin.CALLS.get("get_scheduled_workouts", 0) == 0
    name = Path(res["backup_file"]).name
    assert name.endswith("-delete.json")
    data = GT.load(Path(res["backup_file"]))
    assert [w["id"] for w in data["workouts"]] == [a] and data["meta"]["copied_from"] == full
    assert data["meta"]["reason"] == "before delete" and data["meta"]["ids"] == [a]
    assert sorted(c["date"][:10] for c in data["calendar"]) == ["2026-09-02", "2026-11-02"]
    row = _restorable(bare, name, a)                                   # and it restores like any before-delete backup
    assert row["restorable"] is True and row["scheduled"] == ["2026-09-02", "2026-11-02"]


def test_read_again_reads_garmin_even_when_covered(bare):
    a = add("ALEX · A")
    ok(bare.post("/api/garmin/backup", {}))
    pv = delete_preview(bare, [a])
    assert pv["covered_by"] is not None
    FakeGarmin.CALLS.clear()
    res = ok(bare.post("/api/garmin/delete", {"dry_run_id": pv["dry_run_id"], "read_again": True}))
    assert res["copied_from"] is None and FakeGarmin.CALLS.get("get_workout_by_id", 0) >= 1
    assert "copied_from" not in GT.load(Path(res["backup_file"]))["meta"]


def test_no_cover_when_the_workout_or_its_calendar_changed_since_the_full_backup(bare):
    a, b, c = add("ALEX · A"), add("ALEX · B"), add("ALEX · C")
    sched(c, "2026-11-02")
    ok(bare.post("/api/garmin/backup", {}))
    FakeGarmin().update_workout(a, {**FakeGarmin.W[a], "workoutSegments": [{"workoutSteps": steps("interval")}]})
    FakeGarmin.set_dates(a, updated="2026-10-23T08:00:00.0")
    sched(b, "2026-12-01")                                             # a new day since the backup
    assert delete_preview(bare, [a])["covered_by"] is None
    assert delete_preview(bare, [b])["covered_by"] is None
    assert delete_preview(bare, [c])["covered_by"] is not None
    assert delete_preview(bare, [b, c])["covered_by"] is None           # all of them, or no cover
    d = add("ALEX · D")                                                # not in any full backup
    assert delete_preview(bare, [d])["covered_by"] is None
