"""QoL-21 G3 (docs/sync.md#comparing-and-applying, #life-of-the-calendar, #google-calendar): the Google calendar sync
through the API: preview, diff (Add / Move / Change / Edited in Google / Remove), apply one call at a time, the fixed
event ids, past days left alone, stale / busy / read-only / 412 / rate limits / offline, the account guard, a calendar
gone, the athlete switch and the AI refusal. The fake Google (``tests/fakes.py``) and the in-memory password store
only: never a real Google call, never the real Credential Manager."""
import datetime as dt
import hashlib
import urllib.parse

import pytest

pytest.importorskip("cryptography")
pytest.importorskip("keyring")
pytest.importorskip("requests")
pytest.importorskip("fastapi")

import fakes  # noqa: E402
from athlete_env import AthleteEnv  # noqa: E402

from alex import google_cal as GC  # noqa: E402
from alex import google_sync as GS  # noqa: E402

TZ = dt.timezone(dt.timedelta(hours=-5))
AI = {"X-Alex-Client": "mcp; tests"}
# the wpd fixture (conftest clock: Oct 22, 2026): every session is ahead
SESSIONS = ("c_3k9x2m", "c_7f3a9c01", "c_q1w2e3", "c_l0c4lb01", "c_z9y8x7")


def sid(session_id):
    return hashlib.sha1(f"session:{session_id}".encode()).hexdigest()


class GEnv:
    """Two athletes on one PC (AthleteEnv), the fake Google as the transport, Google set up and Alex connected."""

    def __init__(self, tmp_path, clock, monkeypatch, connect=True, calendar=True):
        GC.reset()
        GS.reset()
        self.fake = fakes.install_google()
        self.sleeps = []
        monkeypatch.setattr(GS, "_sleep", self.sleeps.append)
        monkeypatch.setattr(GS, "_tz", TZ)
        self.clock = clock
        self.e = AthleteEnv(tmp_path, clock)
        self.tmp = tmp_path
        r = self.e.post("/api/google/client", self.fake.client_file())
        assert r.status_code == 200, r.text
        if connect:
            self.connect()
        if calendar:
            r = self.e.post("/api/google/calendar", {"name": "ALEX – runs"})
            assert r.status_code == 200 and r.json()["created"], r.text
            self.cid = r.json()["calendar"]["id"]

    # ------------------------------------------------------------------ helpers
    def connect(self, account=None, lang=None):
        url = self.e.post("/api/google/connect", {}).json()["auth_url"]
        q = self.fake.authorize(url, account=account)
        headers = {"Accept-Language": lang} if lang else {}
        return self.e.get("/api/google/callback?" + urllib.parse.urlencode(q), headers=headers)

    def preview(self, status=200):
        r = self.e.post("/api/google/preview", {})
        assert r.status_code == status, r.text
        return r.json()

    def apply(self, p, status=200, env=None, **kw):
        r = (env or self.e).post("/api/google/apply", {"preview_id": p["preview_id"]}, **kw)
        assert r.status_code == status, r.text
        return r.json()

    def sync(self):
        return self.apply(self.preview())

    def entry(self, eid):
        return next(x for x in self.e.get("/api/calendar").json() if x["id"] == eid)

    def put_entry(self, eid, **fields):
        r = self.e.put(f"/api/calendar/{eid}", {**self.entry(eid), **fields})
        assert r.status_code == 200, r.text

    def ws(self):
        return self.e.get("/api/workspace").json()["workspace"]

    def gcal(self):
        return self.ws().get("google_calendar") or {}

    def events(self, deleted=False):
        return self.fake.events(self.cid, deleted=deleted)

    def calls(self, prefix="events."):
        return sum(v for k, v in self.fake.CALLS.items() if k.startswith(prefix))

    def kinds(self, p):
        return {(r["kind"], r["ref"]) for r in p["rows"]}


@pytest.fixture
def ge(tmp_path, clock, monkeypatch):
    env = GEnv(tmp_path, clock, monkeypatch)
    yield env
    GC.set_transport(None)
    GC.reset()
    GS.reset()


@pytest.fixture
def ge_bare(tmp_path, clock, monkeypatch):
    env = GEnv(tmp_path, clock, monkeypatch, connect=False, calendar=False)
    yield env
    GC.set_transport(None)
    GC.reset()
    GS.reset()


# ============================================================================= the routes' basics
def test_status_before_and_after_setup_never_calls_google(ge_bare):
    ge = ge_bare
    st = ge.e.get("/api/google/status").json()
    assert st["client"] is True and st["connected"] is False and st["calendar"] is None
    assert st["out_of_date"] is None and st["store_available"] is True and st["week_notes"] is True
    assert st["session_notes"] is False and st["athlete_id"] == ge.e.a.id
    r = ge.connect()
    assert r.status_code == 200 and "Connected to Google" in r.text
    st = ge.e.get("/api/google/status").json()
    assert st["connected"] is True and st["account"] == "runner@example.com"
    assert set(ge.fake.CALLS) == {"token"}                     # only the code exchange: status never calls Google
    assert ge.e.post("/api/google/preview", {}).json()["detail"]["google"] == "no_calendar"


def test_connect_uses_the_apps_own_port_and_the_callback_speaks_the_ui_language(ge_bare):
    ge = ge_bare
    url = ge.e.post("/api/google/connect", {}).json()["auth_url"]
    q = dict(urllib.parse.parse_qsl(urllib.parse.urlsplit(url).query))
    assert q["redirect_uri"] == "http://127.0.0.1:8000/api/google/callback"
    r = ge.connect(lang="fr-CA,fr;q=0.9")                     # UI language auto: the browser's
    assert r.status_code == 200 and "Connecté à Google" in r.text and 'lang="fr"' in r.text
    assert ge.e.put("/api/ui-language", {"language": "en"}).status_code == 200
    assert "Connected to Google" in ge.connect(lang="fr").text  # the setting wins over the browser
    assert ge.e.put("/api/ui-language", {"language": "fr"}).status_code == 200
    assert "Connecté à Google" in ge.connect().text
    r = ge.e.get("/api/google/callback?state=nope&code=x")
    assert r.status_code == 400


def test_a_bad_client_file_and_removing_it(ge_bare):
    ge = ge_bare
    r = ge.e.post("/api/google/client", {"web": {}})
    assert r.status_code == 422 and r.json()["detail"]["google"] == "bad_client"
    ge.connect()
    r = ge.e.delete("/api/google/client")
    assert r.status_code == 200 and r.json()["forgotten"] == [ge.e.a.id]
    assert r.json()["client"] is False and r.json()["connected"] is False
    r = ge.e.post("/api/google/connect", {})
    assert r.status_code == 409 and r.json()["detail"]["google"] == "not_set_up"


def test_disconnect_keeps_the_calendar(ge):
    ge.sync()
    r = ge.e.post("/api/google/disconnect", {})
    assert r.status_code == 200 and r.json()["revoked"] is True
    st = ge.e.get("/api/google/status").json()
    assert st["connected"] is False and st["calendar"]["id"] == ge.cid and len(ge.events()) == 5
    r = ge.e.post("/api/google/preview", {})
    assert r.status_code == 409 and r.json()["detail"]["google"] == "not_connected"


def test_create_rename_options_and_remove_the_calendar(ge):
    cal = ge.fake.calendars[ge.cid]
    assert cal["summary"] == "ALEX – runs" and cal["description"] == GS.CALENDAR_DESCRIPTION
    g = ge.gcal()
    assert g["calendar_id"] == ge.cid and g["account"] == "runner@example.com" and g["name"] == "ALEX – runs"
    assert ge.e.get("/api/changes").json()["can_undo"] is False          # a system change: no Ctrl+Z loses the id
    r = ge.e.post("/api/google/calendar", {"name": "  Runs   of Alex "})
    assert r.status_code == 200 and r.json()["created"] is False and r.json()["calendar"]["id"] == ge.cid
    assert cal["summary"] == "Runs of Alex" and ge.gcal()["name"] == "Runs of Alex"
    r = ge.e.put("/api/google/options", {"session_notes": True})
    assert r.status_code == 200 and r.json()["session_notes"] is True and r.json()["week_notes"] is True
    assert ge.gcal()["session_notes"] is True
    ge.sync()
    ge.fake.user_add(summary="Dinner", start={"date": "2026-11-26"}, end={"date": "2026-11-27"})
    n = dict(ge.fake.CALLS)
    r = ge.e.get("/api/google/calendar")                        # review m6: the remove confirm names the count
    assert r.status_code == 200 and r.json() == {"calendar": {"id": ge.cid, "name": "Runs of Alex",
                                                            "account": "runner@example.com"}, "events": 6}
    assert ge.fake.CALLS["events.list"] - n.get("events.list", 0) == 1 and len(ge.events()) == 6     # a read
    r = ge.e.delete("/api/google/calendar")
    assert r.status_code == 200 and r.json()["removed"] and not ge.fake.calendars
    g = ge.gcal()
    assert g.get("calendar_id") is None and g["name"] == "Runs of Alex" and g["session_notes"] is True
    r = ge.e.delete("/api/google/calendar")
    assert r.status_code == 409 and r.json()["detail"]["google"] == "no_calendar"


# ============================================================================= test 3: the first sync
def test_first_sync_adds_every_session_with_fixed_ids_and_properties(ge):
    r = ge.e.put("/api/settings", {**ge.e.get("/api/settings").json(), "event_times": {"wed": "06:30"}})
    assert r.status_code == 200, r.text
    p = ge.preview()
    assert p["counts"] == {"add": 5, "move": 0, "change": 0, "edited": 0, "remove": 0, "total": 5}
    assert p["range"] == {"from": "2026-10-22", "to": "2026-12-20"} and p["foreign"] == 0
    assert [r["date"] for r in p["rows"]] == sorted(r["date"] for r in p["rows"])
    assert {r["key"] for r in p["rows"]} == {sid(s) for s in SESSIONS}
    assert all(r["reason"] == "new" and r["what"] == "session" for r in p["rows"])
    wed = next(r for r in p["rows"] if r["ref"] == "c_q1w2e3")
    assert wed["time"] and wed["time"].startswith("06:30–")
    assert ge.calls() == ge.fake.CALLS["events.list"] == 2 and not ge.events()     # the preview only read
    res = ge.apply(p)
    assert res["counts"] == {"added": 5, "changed": 0, "removed": 0} and res["stopped"] is None
    evs = ge.events()
    assert set(evs) == {sid(s) for s in SESSIONS}
    ev = evs[sid("c_q1w2e3")]
    # as Google answers it (review m5): in the calendar's zone, transparency "opaque" left out
    assert ev["start"] == {"dateTime": "2026-11-25T06:30:00-05:00", "timeZone": "America/Toronto"}
    assert "transparency" not in ev and ev["kind"] == "calendar#event"
    assert ev["reminders"] == {"useDefault": False}
    props = ev["extendedProperties"]["private"]
    assert props["alex"] == "1" and props["alex_kind"] == "session" and props["alex_sid"] == "c_q1w2e3"
    assert props["alex_hash"] == GS.written_hash(ev)
    allday = evs[sid("c_z9y8x7")]
    assert allday["start"] == {"date": "2026-12-20"} and allday["end"] == {"date": "2026-12-21"}
    assert allday["transparency"] == "transparent"
    assert "Note:" not in evs[sid("c_7f3a9c01")]["description"]          # session notes off by default (Q4)
    g = ge.gcal()
    assert g["last_sync"] == "2026-10-22T09:30:00" and g["synced_hash"]
    assert ge.e.get("/api/google/status").json()["out_of_date"] is False
    p2 = ge.preview()
    assert p2["nothing_to_do"] and p2["rows"] == [] and p2["counts"]["total"] == 0


def test_week_note_events_and_the_session_notes_option(ge):
    r = ge.e.put("/api/weeks/2026-11-23", {"label": "10K 4", "phase": "Base", "note": "Away Wed-Fri"})
    assert r.status_code == 200, r.text
    p = ge.preview()
    week = [r for r in p["rows"] if r["what"] == "week"]
    assert [(w["kind"], w["ref"], w["date"]) for w in week] == [("add", "2026-11-23", "2026-11-23")]
    ge.apply(p)
    ev = ge.events()[hashlib.sha1(b"week:2026-11-23").hexdigest()]
    assert ev["start"] == {"date": "2026-11-23"} and ev["end"] == {"date": "2026-11-30"}
    assert ev["summary"] == "10K 4 · Away Wed-Fri" and ev["extendedProperties"]["private"]["alex_kind"] == "week"
    ge.e.put("/api/google/options", {"session_notes": True, "week_notes": False})
    assert ge.e.get("/api/google/status").json()["out_of_date"] is True
    p = ge.preview()
    assert ("remove", "2026-11-23") in ge.kinds(p)
    noted = {r["ref"] for r in p["rows"] if r["kind"] == "change"}
    assert noted == {"c_7f3a9c01", "c_l0c4lb01"}                       # the two sessions with a note
    ge.apply(p)
    assert "Note: Track" in ge.events()[sid("c_7f3a9c01")]["description"]
    assert ge.preview()["nothing_to_do"]


# ============================================================================= test 4: move, change, remove
def test_move_change_and_remove_in_the_plan_leave_no_duplicate(ge):
    ge.sync()
    ge.put_entry("c_q1w2e3", date="2026-11-27")
    ge.put_entry("c_7f3a9c01", km=13)
    assert ge.e.delete("/api/calendar/c_l0c4lb01").status_code == 200
    assert ge.e.get("/api/google/status").json()["out_of_date"] is True
    p = ge.preview()
    assert p["counts"]["total"] == 3
    rows = {r["ref"]: r for r in p["rows"]}
    mv = rows["c_q1w2e3"]
    assert mv["kind"] == "move" and mv["reason"] == "date" and mv["date"] == "2026-11-27"
    assert mv["before"]["date"] == "2026-11-25" and mv["key"] == sid("c_q1w2e3")
    ch = rows["c_7f3a9c01"]
    assert ch["kind"] == "change" and ch["reason"] in ("title", "duration", "steps") and "13 km" in ch["title"]
    assert "11 km" in ch["before"]["title"]
    rm = rows["c_l0c4lb01"]
    assert rm["kind"] == "remove" and rm["reason"] == "removed" and rm["date"] == "2026-12-05"
    res = ge.apply(p)
    assert res["counts"] == {"added": 0, "changed": 2, "removed": 1}
    evs = ge.events()
    assert set(evs) == {sid(s) for s in SESSIONS if s != "c_l0c4lb01"}           # one event per session
    assert evs[sid("c_q1w2e3")]["start"] == {"date": "2026-11-27"}
    assert ge.preview()["nothing_to_do"]
    assert ge.e.get("/api/google/status").json()["out_of_date"] is False


def test_a_time_change_is_a_change_with_its_reason(ge):
    ge.sync()
    ge.put_entry("c_q1w2e3", start="18:00")
    p = ge.preview()
    (r,) = p["rows"]
    assert (r["kind"], r["reason"], r["before"]["time"]) == ("change", "time", None) and r["time"].startswith("18:00")


def test_an_own_start_pushes_the_days_default_timed_session_on_google_too(ge):
    """Review m8: two sessions on Wed Nov 25, one with its own start 06:00, the other on the default 06:30: the
    second starts when the first ends (no overlap), and changing the own start moves it again."""
    r = ge.e.put("/api/settings", {**ge.e.get("/api/settings").json(), "event_times": {"wed": "06:30"}})
    assert r.status_code == 200, r.text
    ge.put_entry("c_7f3a9c01", date="2026-11-25")
    ge.put_entry("c_q1w2e3", start="06:00")
    ge.sync()
    evs = ge.events()
    own, pushed = evs[sid("c_q1w2e3")], evs[sid("c_7f3a9c01")]
    assert own["start"]["dateTime"] == "2026-11-25T06:00:00-05:00"
    assert pushed["start"]["dateTime"] == own["end"]["dateTime"] > "2026-11-25T06:30:00-05:00"
    ge.put_entry("c_q1w2e3", start="05:00")                     # now over before 06:30: back to the default
    p = ge.preview()
    rows = {r["ref"]: r for r in p["rows"]}
    assert rows["c_7f3a9c01"]["reason"] == "time" and rows["c_7f3a9c01"]["time"].startswith("06:30–")
    ge.apply(p)
    assert ge.events()[sid("c_7f3a9c01")]["start"]["dateTime"] == "2026-11-25T06:30:00-05:00"


# ============================================================================= test 5: edited / deleted in Google
def test_edited_and_deleted_in_google_are_put_back_and_foreign_events_are_left(ge):
    ge.sync()
    ge.fake.user_edit(sid("c_q1w2e3"), summary="Changed by hand")
    ge.fake.user_delete(sid("c_z9y8x7"))
    foreign = ge.fake.user_add(summary="Dinner", start={"date": "2026-11-26"}, end={"date": "2026-11-27"})
    p = ge.preview()
    assert ge.kinds(p) == {("edited", "c_q1w2e3"), ("add", "c_z9y8x7")} and p["foreign"] == 1
    ed = next(r for r in p["rows"] if r["kind"] == "edited")
    assert ed["reason"] == "edited" and ed["before"]["title"] == "Changed by hand"
    res = ge.apply(p)
    assert res["counts"] == {"added": 1, "changed": 1, "removed": 0}
    evs = ge.events()
    assert evs[sid("c_q1w2e3")]["summary"] != "Changed by hand"
    assert evs[sid("c_z9y8x7")]["status"] == "confirmed"
    assert evs[foreign["id"]] == foreign                                        # untouched
    p = ge.preview()
    assert p["nothing_to_do"] and p["foreign"] == 1


def test_the_app_lists_only_its_own_events_and_counts_the_others_on_one_page_of_the_range(ge):
    """Review m4: no unbounded list of foreign (maybe endlessly recurring) events: the app's own are filtered on
    alex=1, the others are counted within today → the last session, one page at most."""
    ge.sync()
    seen = []
    real = ge.fake.request

    def spy(method, url, params=None, **kw):
        if method == "GET" and url.endswith("/events"):
            seen.append(dict(params or {}))
        return real(method, url, params=params, **kw)
    ge.fake.request = spy
    for d in ("2026-11-26", "2026-11-27", "2026-11-28"):
        ge.fake.user_add(summary="Dinner", start={"date": d}, end={"date": d[:-2] + str(int(d[-2:]) + 1)})
    ge.fake.user_add(summary="Far ahead", start={"date": "2027-06-01"}, end={"date": "2027-06-02"})   # after the range
    ge.fake.page_size = 5                       # the range's first page: Nov 1, 23, 25 (the app's), 26, 27 (foreign)
    p = ge.preview()
    assert p["nothing_to_do"] and p["foreign"] == 2                           # one page (of 5 here): capped
    assert len(seen) == 2
    app, window = seen
    assert app["privateExtendedProperty"] == "alex=1" and "timeMin" not in app and "timeMax" not in app
    assert "privateExtendedProperty" not in window and window["singleEvents"] == "true"
    assert window["timeMin"] == "2026-10-22T00:00:00-05:00" and window["timeMax"] == "2026-12-21T00:00:00-05:00"
    ge.fake.page_size = 2500
    assert ge.preview()["foreign"] == 3                                       # "Far ahead" is past the range


# ============================================================================= test 6: remove, then undo
def test_remove_then_undo_reuses_the_cancelled_id(ge):
    ge.sync()
    assert ge.e.delete("/api/calendar/c_l0c4lb01").status_code == 200
    ge.sync()
    assert ge.events(deleted=True)[sid("c_l0c4lb01")]["status"] == "cancelled"
    assert ge.e.post("/api/undo").status_code == 200                           # the session is back
    p = ge.preview()
    assert ge.kinds(p) == {("add", "c_l0c4lb01")}
    before = dict(ge.fake.CALLS)
    res = ge.apply(p)
    assert res["counts"]["added"] == 1 and res["stopped"] is None
    assert ge.fake.CALLS["events.insert"] - before.get("events.insert", 0) == 1      # 409 ...
    assert ge.fake.CALLS["events.update"] - before.get("events.update", 0) == 1      # ... then back to confirmed
    assert ge.events()[sid("c_l0c4lb01")]["status"] == "confirmed"
    assert len(ge.events()) == 5 and ge.preview()["nothing_to_do"]


# ============================================================================= test 7: past days
def test_past_days_are_never_listed_or_touched(ge):
    ge.sync()
    past = {k: v["etag"] for k, v in ge.events().items() if k in (sid("c_3k9x2m"), sid("c_7f3a9c01"))}
    ge.clock.set(2026, 11, 24)                                  # Nov 1 and Nov 23 are history now
    ge.e.get("/api/workspace")                                  # the freeze pass
    ge.fake.user_edit(sid("c_7f3a9c01"), summary="Edited after the run")     # a past event edited: left alone
    p = ge.preview()
    assert p["nothing_to_do"] and p["range"]["from"] == "2026-11-24"
    assert ge.e.get("/api/google/status").json()["out_of_date"] is False    # a new day doesn't make it out of date
    ge.put_entry("c_q1w2e3", date="2026-11-20")                 # moved onto a past day: its future event goes
    p = ge.preview()
    assert [(r["kind"], r["ref"], r["reason"]) for r in p["rows"]] == [("remove", "c_q1w2e3", "past")]
    ge.apply(p)
    evs = ge.events(deleted=True)
    assert evs[sid("c_q1w2e3")]["status"] == "cancelled"
    assert evs[sid("c_3k9x2m")]["etag"] == past[sid("c_3k9x2m")]
    assert evs[sid("c_7f3a9c01")]["summary"] == "Edited after the run"
    touched = {path.rsplit("/", 1)[-1] for m, path in ge.fake.LOG if m in ("PUT", "DELETE", "POST")}
    assert not touched & set(past)


def sid_gen(session_id, g):
    return hashlib.sha1(f"session:{session_id}:{g}".encode()).hexdigest()


def test_a_frozen_session_caught_up_to_the_future_gets_a_new_event_and_history_stays(ge):
    """The past day's event is history (D-W322); the session gets a new event, an Add."""
    ge.sync()
    old = ge.events()[sid("c_3k9x2m")]
    assert old["start"] == {"date": "2026-11-01"}
    ge.clock.set(2026, 11, 24)                                  # Nov 1 is history: the session froze
    ge.e.get("/api/workspace")
    assert ge.entry("c_3k9x2m")["frozen"]
    r = ge.e.post("/api/calendar/c_3k9x2m/catch-up", {"date": "2026-11-28"})
    assert r.status_code == 200, r.text
    p = ge.preview()
    assert [(x["kind"], x["ref"], x["reason"], x["date"], x["key"]) for x in p["rows"]] == \
        [("add", "c_3k9x2m", "new", "2026-11-28", sid_gen("c_3k9x2m", 2))]
    n = len(ge.fake.LOG)
    res = ge.apply(p)
    assert res["counts"] == {"added": 1, "changed": 0, "removed": 0} and res["stopped"] is None
    assert [(m, path.rsplit("/", 1)[-1]) for m, path in ge.fake.LOG[n:] if m != "POST" or "events" in path] == \
        [("POST", "events")]                                    # one insert, no update of the past event
    evs = ge.events()
    assert evs[sid("c_3k9x2m")] == old                          # history: untouched, same etag
    new = evs[sid_gen("c_3k9x2m", 2)]
    assert new["start"] == {"date": "2026-11-28"} and new["extendedProperties"]["private"]["alex_sid"] == "c_3k9x2m"
    assert ge.preview()["nothing_to_do"]                        # the next check picks the same id: no duplicate
    ge.put_entry("c_3k9x2m", date="2026-11-29")                 # and the new event moves like any other
    p = ge.preview()
    assert [(x["kind"], x["key"]) for x in p["rows"]] == [("move", sid_gen("c_3k9x2m", 2))]
    ge.apply(p)
    assert ge.events()[sid("c_3k9x2m")] == old and ge.preview()["nothing_to_do"]


def test_an_app_event_dragged_into_the_past_in_google_stays_there_and_the_session_gets_a_new_one(ge):
    """Review R2: an event moved onto a past day in Google is history now; the plan's session gets a new event."""
    ge.sync()
    ge.clock.set(2026, 11, 24)
    ge.e.get("/api/workspace")
    dragged = ge.fake.user_edit(sid("c_q1w2e3"), start={"date": "2026-11-20"}, end={"date": "2026-11-21"})
    p = ge.preview()
    assert [(x["kind"], x["ref"], x["key"]) for x in p["rows"]] == [("add", "c_q1w2e3", sid_gen("c_q1w2e3", 2))]
    ge.apply(p)
    assert ge.events()[sid("c_q1w2e3")] == dragged
    assert ge.events()[sid_gen("c_q1w2e3", 2)]["start"] == {"date": "2026-11-25"}
    assert ge.preview()["nothing_to_do"]


def test_an_insert_409_never_overwrites_an_event_that_is_there(ge):
    """Review R2: the 409 path brings back only a cancelled event (If-Match); a live one stops the apply."""
    p = ge.preview()
    ge.fake.user_add(id=sid("c_q1w2e3"), summary="Made meanwhile", start={"date": "2026-11-25"},
                     end={"date": "2026-11-26"})
    res = ge.apply(p)
    assert res["stopped"] == "conflict" and res["message"] == GS.MSG_CONFLICT
    assert ge.events()[sid("c_q1w2e3")]["summary"] == "Made meanwhile"
    assert ge.fake.CALLS["events.update"] == 0


# ============================================================================= test 8: stale, busy, read-only, errors
def test_apply_is_refused_when_the_plan_changed_or_the_preview_was_used(ge):
    p = ge.preview()
    ge.put_entry("c_q1w2e3", km=9)
    n = ge.calls()
    r = ge.e.post("/api/google/apply", {"preview_id": p["preview_id"]})
    assert r.status_code == 409 and r.json()["detail"]["google"] == "stale" and ge.calls() == n
    p = ge.preview()
    ge.apply(p)
    r = ge.e.post("/api/google/apply", {"preview_id": p["preview_id"]})        # one use
    assert r.status_code == 409 and r.json()["detail"]["google"] == "stale"
    r = ge.e.post("/api/google/apply", {"preview_id": "gp_unknown"})
    assert r.status_code == 409


def test_a_preview_older_than_thirty_minutes_is_stale(ge, monkeypatch):
    p = ge.preview()
    GS._previews[p["preview_id"]].created -= GS.PREVIEW_TTL_S + 1
    r = ge.e.post("/api/google/apply", {"preview_id": p["preview_id"]})
    assert r.status_code == 409 and not ge.events()


def test_only_the_last_eight_previews_are_kept(ge):
    ids = [ge.preview()["preview_id"] for _ in range(GS.PREVIEWS_KEEP + 1)]
    assert ids[0] not in GS._previews and all(i in GS._previews for i in ids[1:])


def test_one_google_operation_at_a_time(ge):
    p = ge.preview()
    assert GS._busy.acquire(blocking=False)
    try:
        for r in (ge.e.post("/api/google/preview", {}), ge.e.post("/api/google/apply", {"preview_id": p["preview_id"]}),
                  ge.e.post("/api/google/calendar", {"name": "x"})):
            assert r.status_code == 409 and r.json()["detail"]["google"] == "busy"
    finally:
        GS._busy.release()
    ge.apply(p)                                                 # the preview is still good


def test_read_only_the_preview_works_and_the_apply_answers_423(ge, tmp_path, clock):
    other = AthleteEnv(tmp_path, clock, host="PC-B", session="s-B", cfg=ge.e.cfg)   # the lock is held by the first
    r = other.post("/api/google/preview", {})
    assert r.status_code == 200, r.text
    n = ge.calls()
    r = other.post("/api/google/apply", {"preview_id": r.json()["preview_id"]})
    assert r.status_code == 423, r.text
    assert ge.calls() == n and not ge.events()
    r = other.post("/api/google/calendar", {"name": "x", "new": True})
    assert r.status_code == 423 and len(ge.fake.calendars) == 1


def test_a_412_stops_and_a_new_check_completes_without_duplicates(ge):
    ge.sync()
    ge.put_entry("c_q1w2e3", km=9)
    ge.put_entry("c_7f3a9c01", km=13)
    assert ge.e.delete("/api/calendar/c_l0c4lb01").status_code == 200
    p = ge.preview()
    ge.fake.user_edit(sid("c_7f3a9c01"), summary="Edited meanwhile")          # the event changed since the check
    res = ge.apply(p)
    assert res["stopped"] == "conflict" and res["message"] == GS.MSG_CONFLICT
    assert res["counts"]["removed"] == 0 and res["last_sync"] is None
    g = ge.gcal()
    assert g["last_sync"] == "2026-10-22T09:30:00"                       # the first sync's: nothing recorded
    assert ge.e.get("/api/google/status").json()["out_of_date"] is True
    res = ge.sync()
    assert res["stopped"] is None
    assert set(ge.events()) == {sid(s) for s in SESSIONS if s != "c_l0c4lb01"}
    assert ge.preview()["nothing_to_do"]


def test_a_rate_limit_once_then_success(ge):
    p = ge.preview()
    ge.fake.fail_at("events.insert", 1, "429")
    res = ge.apply(p)
    assert res["stopped"] is None and res["counts"]["added"] == 5 and ge.sleeps == [2.0]
    assert len(ge.events()) == 5


@pytest.mark.parametrize("kind", ["429", "403rate"])
def test_a_rate_limit_twice_stops_and_a_rerun_completes(ge, kind):
    p = ge.preview()
    ge.fake.fail_at("events.insert", 2, kind)
    ge.fake.fail_at("events.insert", 3, kind)                    # the second insert and its one retry
    res = ge.apply(p)
    assert res["stopped"] == "rate_limited" and res["counts"]["added"] == 1 and res["errors"]
    assert ge.gcal().get("last_sync") is None and len(ge.events()) == 1
    res = ge.sync()
    assert res["stopped"] is None and res["counts"]["added"] == 4 and len(ge.events()) == 5
    assert ge.preview()["nothing_to_do"]


def test_offline_stops_and_says_so(ge):
    p = ge.preview()
    ge.fake.fail_at("events.insert", 3, "offline")
    res = ge.apply(p)
    assert res["stopped"] == "offline" and res["counts"]["added"] == 2
    assert res["message"] == GS.MSG_OFFLINE_PART and res["errors"] == [GS.MSG_OFFLINE_PART]     # review m2: 2 were sent
    assert "Nothing was changed" not in res["message"]
    ge.fake.fail_at("events.list", 1, "offline")
    r = ge.e.post("/api/google/preview", {})
    assert r.status_code == 503 and r.json()["detail"]["google"] == "offline"
    ge.sync()
    assert len(ge.events()) == 5 and ge.preview()["nothing_to_do"]
    ge.put_entry("c_q1w2e3", km=9)                              # offline at the first call: nothing was changed
    p = ge.preview()
    ge.fake.fail_at("events.update", 1, "offline")
    res = ge.apply(p)
    assert res["stopped"] == "offline" and res["message"] == GC.MSG_OFFLINE and res["counts"]["changed"] == 0


def test_a_revoked_login_stops_and_asks_to_connect_again(ge):
    p = ge.preview()
    GC.reset()                                                  # the access token is gone: the next call refreshes
    ge.fake.expire_refresh()
    res = ge.apply(p)
    assert res["stopped"] == "reconnect" and not ge.events()
    assert ge.e.get("/api/google/status").json()["connected"] is False


def test_progress_is_shared_and_idle_after(ge):
    seen = []
    real = GS._say

    def spy(step, done=None, total=None):
        real(step, done, total)
        seen.append(ge.e.get("/api/progress").json())
    GS._say = spy
    try:
        ge.sync()
    finally:
        GS._say = real
    steps = [s["step"] for s in seen]
    assert "Google calendar: 5 / 5" in steps and all(s["source"] == "google" and s["active"] for s in seen)
    assert ge.e.get("/api/progress").json() == {"active": False}
    assert ge.e.get("/api/garmin/progress").json() == {"active": False}


# ============================================================================= test 11: account guard, calendar gone, switch
def test_another_account_is_refused_before_any_call_then_a_new_calendar(ge):
    ge.sync()
    ge.e.post("/api/google/disconnect", {})
    assert ge.connect(account="other@example.com").status_code == 200
    st = ge.e.get("/api/google/status").json()
    assert st["account_mismatch"] is True and st["calendar"]["account"] == "runner@example.com"
    before = dict(ge.fake.CALLS)
    for r in (ge.e.post("/api/google/preview", {}), ge.e.post("/api/google/calendar", {"name": "x"}),
              ge.e.delete("/api/google/calendar")):
        assert r.status_code == 409 and r.json()["detail"]["google"] == "account_mismatch", r.text
        assert r.json()["detail"]["connected_account"] == "other@example.com"
    assert {k: v for k, v in ge.fake.CALLS.items() if not k.startswith("token")} == \
        {k: v for k, v in before.items() if not k.startswith("token")}               # nothing sent to the other one
    r = ge.e.post("/api/google/calendar", {"new": True})        # Use a new calendar in other@example.com
    assert r.status_code == 200 and r.json()["created"] and r.json()["calendar"]["account"] == "other@example.com"
    new_id = r.json()["calendar"]["id"]
    assert new_id != ge.cid and ge.fake.calendars[new_id]["summary"] == "ALEX – runs"
    assert len(ge.events()) == 5                                # the old calendar is left as it was
    p = ge.preview()
    assert p["counts"]["add"] == 5 and p["calendar"]["id"] == new_id


def test_a_restore_keeps_the_current_calendar_link(ge_bare):
    """Review m7: a backup older than *Create the calendar* used to bring back a plan without calendar_id, and the
    panel then offered to make a second shared calendar. The restore keeps the current google_calendar."""
    ge = ge_bare
    ge.connect()
    name = ge.e.state.store.backup("before the calendar")
    assert not ge.gcal().get("calendar_id")
    r = ge.e.post("/api/google/calendar", {"name": "ALEX – runs"})
    assert r.status_code == 200, r.text
    ge.cid = r.json()["calendar"]["id"]
    ge.sync()
    linked = ge.gcal()
    assert linked["calendar_id"] == ge.cid and linked["last_sync"]
    ge.put_entry("c_q1w2e3", km=9)                              # a plan change the restore does roll back
    r = ge.e.post(f"/api/backups/{name}/restore", {}, headers={"If-Match": ge.e.etag()})
    assert r.status_code == 200, r.text
    assert ge.gcal() == linked                                  # the link (and its last sync) stays
    assert ge.entry("c_q1w2e3")["km"] != 9
    st = ge.e.get("/api/google/status").json()
    assert st["calendar"]["id"] == ge.cid
    r = ge.e.post("/api/google/calendar", {"name": "ALEX – runs"})         # a rename, never a second calendar
    assert r.status_code == 200 and r.json()["created"] is False and len(ge.fake.calendars) == 1
    later = ge.e.state.store.backup("with the calendar")       # and a backup holding a link the plan no longer has
    assert ge.e.delete("/api/google/calendar").status_code == 200
    r = ge.e.post(f"/api/backups/{later}/restore", {}, headers={"If-Match": ge.e.etag()})
    assert r.status_code == 200 and ge.gcal().get("calendar_id") is None


def test_a_calendar_deleted_in_google_is_gone_and_can_be_created_again(ge):
    ge.sync()
    del ge.fake.calendars[ge.cid]
    r = ge.e.post("/api/google/preview", {})
    assert r.status_code == 409 and r.json()["detail"]["google"] == "calendar_gone"
    assert r.json()["detail"]["name"] == "ALEX – runs"
    r = ge.e.post("/api/google/calendar", {"name": "renamed"})
    assert r.status_code == 409 and r.json()["detail"]["google"] == "calendar_gone"
    r = ge.e.post("/api/google/calendar", {"new": True})
    assert r.status_code == 200 and r.json()["calendar"]["name"] == "ALEX – runs"
    g = ge.gcal()
    assert g["calendar_id"] == r.json()["calendar"]["id"] and g.get("last_sync") is None and g.get("synced_hash") is None
    assert ge.e.get("/api/google/status").json()["out_of_date"] is True
    assert ge.preview()["counts"]["add"] == 5


def test_an_athlete_switch_clears_the_previews_and_the_waiting_logins(ge):
    p = ge.preview()
    ge.e.post("/api/google/connect", {})
    assert GC._flows
    assert ge.e.switch(ge.e.b).status_code == 200
    assert not GS._previews and not GC._flows
    st = ge.e.get("/api/google/status").json()
    assert st["athlete_id"] == ge.e.b.id and st["connected"] is False and st["calendar"] is None
    r = ge.e.post("/api/google/preview", {})
    assert r.status_code == 409 and r.json()["detail"]["google"] == "no_calendar"
    assert ge.e.switch(ge.e.a).status_code == 200
    r = ge.e.post("/api/google/apply", {"preview_id": p["preview_id"]})
    assert r.status_code == 409 and r.json()["detail"]["google"] == "stale" and not ge.events()


def test_removing_an_athlete_with_forget_login_revokes_and_forgets_its_google_login(ge):
    """Review m1: forget_login used to forget only Garmin's login; the Google one stayed, valid at Google."""
    assert ge.e.switch(ge.e.b).status_code == 200
    assert ge.connect(account="jamie@example.com").status_code == 200
    token = GC.read_login(ge.e.cfg, ge.e.b.id).refresh_token
    assert ge.e.switch(ge.e.a).status_code == 200
    login_a = GC.read_login(ge.e.cfg, ge.e.a.id)
    r = ge.e.client.delete(f"/api/athletes/{ge.e.b.id}?forget_login=true")
    assert r.status_code == 200 and r.json()["forgot_login"] is True
    assert GC.read_login(ge.e.cfg, ge.e.b.id) is None and not GC.login_path(ge.e.cfg, ge.e.b.id).exists()
    assert ge.fake.revoked == [token] and ge.fake.refresh_tokens[token]["revoked"] is True
    assert GC.read_login(ge.e.cfg, ge.e.a.id) == login_a                         # the open athlete's login stays
    assert GC.has_client(ge.e.cfg)


# ============================================================================= test 12: AI
GOOGLE_ROUTES = [("GET", "/api/google/status"), ("POST", "/api/google/client"), ("DELETE", "/api/google/client"),
                 ("POST", "/api/google/connect"), ("GET", "/api/google/callback?state=x&code=y"),
                 ("POST", "/api/google/disconnect"), ("POST", "/api/google/calendar"),
                 ("DELETE", "/api/google/calendar"), ("PUT", "/api/google/options"), ("POST", "/api/google/preview"),
                 ("POST", "/api/google/apply"), ("GET", "/api/google/calendar")]       # review m6: the event count


@pytest.mark.parametrize("mode", ["write", "read"])
def test_every_google_route_answers_403_to_an_ai_client(ge, mode):
    ge.e.put("/api/ai-access", {"mode": mode})
    p = ge.preview()
    before = dict(ge.fake.CALLS)
    for method, path in GOOGLE_ROUTES:
        body = {"preview_id": p["preview_id"]} if path.endswith("apply") else {}
        r = ge.e.client.request(method, path, json=body if method != "GET" else None, headers=AI)
        assert r.status_code == 403 and r.json()["detail"]["ai_access"] == "refused", (method, path, r.text)
    assert dict(ge.fake.CALLS) == before and GC.has_client(ge.e.cfg) and not ge.events()
    assert ge.e.get("/api/progress", headers=AI).status_code == 200           # not a Google route


def test_an_ai_batch_may_set_a_start_and_the_calendar_follows_at_the_next_sync(ge):
    ge.sync()
    p = ge.e.post("/api/batch/preview", {"label": "b", "strict": True,
                                         "ops": [{"op": "edit_session", "id": "c_q1w2e3",
                                                  "fields": {"start": "07:15"}}]}, headers=AI).json()
    assert p["refused"] == [], p
    r = ge.e.post("/api/batch/apply", {"preview_id": p["preview_id"]}, headers={**AI, "If-Match": p["etag"]})
    assert r.status_code == 200, r.text
    assert ge.events()[sid("c_q1w2e3")]["start"] == {"date": "2026-11-25"}       # nothing sent by the batch
    ge.sync()
    assert ge.events()[sid("c_q1w2e3")]["start"] == {"dateTime": "2026-11-25T07:15:00-05:00",
                                                    "timeZone": "America/Toronto"}


# ============================================================================= review m5: a real zone across Nov 1
def test_a_sync_in_toronto_across_the_november_change_with_google_answering_in_its_own_zone(ge, monkeypatch):
    """Review m5: the event times in a real zone (America/Toronto) on both sides of the Nov 1, 2026 change, Google
    answering in the calendar's own zone (here Paris, whose change was Oct 25): the comparison sees no difference."""
    zoneinfo = pytest.importorskip("zoneinfo")
    try:
        toronto = zoneinfo.ZoneInfo("America/Toronto")
        zoneinfo.ZoneInfo("Europe/Paris")
    except zoneinfo.ZoneInfoNotFoundError:
        pytest.skip("no time zone database")
    monkeypatch.setattr(GS, "_tz", toronto)
    ge.fake.calendars[ge.cid]["timeZone"] = "Europe/Paris"
    r = ge.e.put("/api/settings", {**ge.e.get("/api/settings").json(), "event_times": {"sat": "06:30", "sun": "06:30"}})
    assert r.status_code == 200, r.text
    ge.put_entry("c_q1w2e3", date="2026-10-31")                 # Saturday, still summer time in Toronto
    p = ge.preview()
    rows = {r["ref"]: r for r in p["rows"]}
    assert rows["c_q1w2e3"]["time"].startswith("06:30–") and rows["c_3k9x2m"]["time"].startswith("06:30–")
    ge.apply(p)
    evs = ge.events()
    sat, sun = evs[sid("c_q1w2e3")], evs[sid("c_3k9x2m")]
    assert sat["start"]["timeZone"] == "Europe/Paris" and sat["start"]["dateTime"] == "2026-10-31T11:30:00+01:00"
    assert sun["start"]["dateTime"] == "2026-11-01T12:30:00+01:00"                  # 06:30 −05:00 = 11:30 UTC
    assert GS._norm_when(sat["start"]) == {"dateTime": "2026-10-31T10:30:00Z"}      # 06:30 −04:00
    assert ge.preview()["nothing_to_do"]                        # Google's way of writing them is no difference
    ge.put_entry("c_3k9x2m", start="07:00")
    (row,) = ge.preview()["rows"]
    assert (row["kind"], row["reason"]) == ("change", "time") and row["before"]["time"].startswith("06:30–")
    assert row["time"].startswith("07:00–") and row["before"]["date"] == "2026-11-01"


def test_a_sync_in_this_pcs_own_zone_across_the_november_change(ge, monkeypatch):
    """Review m5: the production path (no zone given: this PC's rules for each date) gives no false difference."""
    monkeypatch.setattr(GS, "_tz", None)
    r = ge.e.put("/api/settings", {**ge.e.get("/api/settings").json(), "event_times": {"sat": "06:30", "sun": "06:30"}})
    assert r.status_code == 200, r.text
    ge.put_entry("c_q1w2e3", date="2026-10-31")
    ge.sync()
    assert ge.preview()["nothing_to_do"]


# ============================================================================= pure parts
def test_the_comparison_ignores_how_google_writes_times_and_text():
    ours = {"summary": "GA · ~55 min", "description": "a\nb", "start": {"dateTime": "2026-11-25T06:30:00-05:00"},
            "end": {"dateTime": "2026-11-25T07:25:00-05:00"}, "transparency": "opaque"}
    google = {"summary": "GA · ~55 min", "description": "a  \r\nb\n", "start": {"dateTime": "2026-11-25T11:30:00Z",
                                                                               "timeZone": "America/Toronto"},
              "end": {"dateTime": "2026-11-25T06:25:00-06:00"}}
    assert GS.written_hash(ours) == GS.written_hash(google)
    assert GS.written_hash(ours) != GS.written_hash(dict(google, summary="GA · ~1 h"))
    assert GS.event_id("session", "c_1") == hashlib.sha1(b"session:c_1").hexdigest()
    assert set(GS.event_id("week", "2026-11-23")) <= set("0123456789abcdef")    # base32hex-safe


# ----------------------------------------------------------------------------- a calendar made without an answer
def test_a_calendar_whose_answer_was_lost_is_not_said_to_be_unmade(tmp_path, clock, monkeypatch):
    """Google made it and the answer never came: trying again would make a second one, so the message says to look first."""
    import requests
    ge = GEnv(tmp_path, clock, monkeypatch, calendar=False)
    real = ge.fake.request
    lost = [requests.exceptions.ReadTimeout("read timed out"),
            requests.exceptions.ConnectionError("('Connection aborted.', RemoteDisconnected('closed without response'))")]

    def request(method, url, **kw):
        r = real(method, url, **kw)
        if method == "POST" and url.endswith("/calendars") and lost:
            raise lost.pop()
        return r
    monkeypatch.setattr(ge.fake, "request", request, raising=False)
    for _ in range(2):
        r = ge.e.post("/api/google/calendar", {"name": "Runs"})
        assert r.status_code == 503 and r.json()["code"] == "google_sync.calendar_unsure", r.text
        assert "Nothing was changed" not in r.json()["error"] and "'Runs'" in r.json()["error"]
    ge.fake.fail_at("calendars.insert", 1, "offline")              # never reached Google: nothing was made
    r = ge.e.post("/api/google/calendar", {"name": "Runs"})
    assert r.status_code == 503 and r.json()["error"] == "Can't reach Google. Nothing was changed."
    assert len(ge.fake.calendars) == 2
