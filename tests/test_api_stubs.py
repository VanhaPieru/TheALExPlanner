"""The API contract (alex/api.py): imports, builds its OpenAPI document, covers every docs/architecture.md#the-api
endpoint, and the endpoints that are still stubs answer 501 with the usual error shape.

WPD made every endpoint a typed stub; WP4 replaced the core ones with real implementations (tests/test_api_*.py).
What is left in ``STUBS`` answers 501 naming its work package (none since WP18a built the Garmin pull; the Excel round
trip of WP13 was closed by D-W239 and its stubs removed with the legacy workbook import, D-W261), and
``test_implemented_handlers_are_not_stubs`` checks the others no longer raise ``NotImplementedYet``.
"""
import inspect
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

pytest.importorskip("fastapi")
pytest.importorskip("httpx")
from fastapi.routing import APIRoute  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

from alex import APP_NAME  # noqa: E402
from alex.api import NotImplementedYet, app  # noqa: E402

# docs/architecture.md#the-api, one (method, path) per row, path parameters as in the handlers
PLAN_S5 = [
    ("GET", "/api/workspace"),
    ("GET", "/api/profile"), ("PUT", "/api/profile"), ("GET", "/api/settings"), ("PUT", "/api/settings"),
    ("GET", "/api/zones"), ("POST", "/api/zones"), ("GET", "/api/zones/{key}"), ("PUT", "/api/zones/{key}"),
    ("DELETE", "/api/zones/{key}"),
    ("GET", "/api/types"), ("PUT", "/api/types"), ("GET", "/api/strength-phases"), ("PUT", "/api/strength-phases"),
    ("POST", "/api/profile/estimate"), ("GET", "/api/sports/{sport}"),
    ("POST", "/api/profile/pace-methods"), ("GET", "/api/garmin/estimates"),                  # WP6b (D-W167)
    ("GET", "/api/sets"), ("POST", "/api/sets"), ("GET", "/api/sets/{id}"), ("PUT", "/api/sets/{id}"),
    ("DELETE", "/api/sets/{id}"),
    ("GET", "/api/workouts"), ("POST", "/api/workouts"), ("GET", "/api/workouts/{id}"), ("PUT", "/api/workouts/{id}"),
    ("DELETE", "/api/workouts/{id}"),
    ("GET", "/api/plans"), ("POST", "/api/plans"), ("GET", "/api/plans/{id}"), ("PUT", "/api/plans/{id}"),
    ("DELETE", "/api/plans/{id}"),
    ("POST", "/api/plans/from-calendar"), ("POST", "/api/plans/{id}/preview-apply"), ("POST", "/api/plans/{id}/apply"),
    ("POST", "/api/plans/{id}/save-from-instance"),
    ("GET", "/api/calendar"), ("POST", "/api/calendar"), ("GET", "/api/calendar/{id}"), ("PUT", "/api/calendar/{id}"),
    ("DELETE", "/api/calendar/{id}"),
    ("POST", "/api/calendar/bulk"), ("POST", "/api/calendar/instances/{id}/shift"),
    ("DELETE", "/api/calendar/instances/{id}"),
    ("POST", "/api/preview/set"), ("POST", "/api/preview/workout"),
    ("GET", "/api/validate"), ("GET", "/api/weeks"),
    ("GET", "/api/export/ics"), ("GET", "/api/export/garmin.json"),
    ("POST", "/api/exchange/export"), ("POST", "/api/exchange/import"),
    ("GET", "/api/garmin/status"), ("POST", "/api/garmin/login"), ("POST", "/api/garmin/dry-run"),
    ("POST", "/api/garmin/push"), ("POST", "/api/garmin/prune"), ("POST", "/api/garmin/remove"),
    ("GET", "/api/backups"), ("POST", "/api/backups/{name}/restore"),
    ("POST", "/api/garmin/pull"), ("POST", "/api/garmin/pull/apply"),
    ("POST", "/api/garmin/library/refresh"), ("GET", "/api/garmin/library"),
    ("POST", "/api/garmin/backup"), ("GET", "/api/garmin/backups"), ("POST", "/api/garmin/backups/inspect"),
    ("POST", "/api/garmin/restore/dry-run"), ("POST", "/api/garmin/restore"),
    ("POST", "/api/garmin/delete/dry-run"), ("POST", "/api/garmin/delete"),
]
# Added by WPD (docs/DECISIONS.md D-W02..D-W04)
WPD_ADDED = [
    ("POST", "/api/workspace/reload"), ("GET", "/api/lock"), ("POST", "/api/lock/take-over"),
    ("GET", "/api/changes"), ("POST", "/api/undo"), ("POST", "/api/redo"),
    ("GET", "/api/where-used"), ("POST", "/api/impact"),
    ("GET", "/api/calendar/instances"), ("GET", "/api/calendar/instances/{id}"),
    ("POST", "/api/calendar/instances/{id}/preview-shift"),
]
# Added by workouts and sets v2: revert a day to its library workout, save a day as a new workout
V8_ADDED = [
    ("POST", "/api/calendar/{id}/revert-workout"), ("POST", "/api/calendar/{id}/save-as-workout"),
    ("POST", "/api/plans/{id}/save-day-as-workout"),
]
# Added by WP4 (docs/DECISIONS.md D-W50): the first-run setup
WP4_ADDED = [("GET", "/api/setup"), ("POST", "/api/setup/data-folder")]
#: Phase 1 fix pack (D-W68): archiving a plan that was applied (it can't be deleted while its history refers to it).
FIX1_ADDED = [("POST", "/api/plans/{id}/archive"), ("POST", "/api/plans/{id}/unarchive")]
#: Phase 1 fix pack 2 (D-W79): Unfreeze is its own action; a PUT never changes a day's freeze.
FIX2_ADDED = [("POST", "/api/calendar/{id}/unfreeze")]
#: WP9 (D-W88, D-W94): the catch-up move of a frozen session, a week label typed by hand.
WP9_ADDED = [("POST", "/api/calendar/{id}/catch-up"), ("PUT", "/api/weeks/{monday}")]
#: WP17 M1a: every installed sport and the enabled ones.
WP17_ADDED = [("GET", "/api/sports")]
#: WP6: a zone draft resolved without saving it (the editor's live strip).
WP6_ADDED = [("POST", "/api/zones/preview"), ("POST", "/api/setup/open-folder")]
#: WP8: the issues of an unsaved workout definition (the builder asks before saving).
WP8_ADDED = [("POST", "/api/preview/workout/check")]
#: WP12 follow-up: the live progress line of a running dry run / push / prune / remove.
WP12_ADDED = [("GET", "/api/garmin/progress")]
#: WP10 / WP11: the plan builder's cell names (D-W174) and the totals per phase run (D-W176).
WP10_ADDED = [("GET", "/api/plans/{id}/resolved"), ("GET", "/api/weeks/phases"),
              ("POST", "/api/plans/{id}/preview-save-from-instance")]
#: WP10 follow-up (D-W185): update an applied plan from its plan, previewed first.
UPDATE_ADDED = [("POST", "/api/calendar/instances/{id}/preview-update-from-plan"),
                ("POST", "/api/calendar/instances/{id}/update-from-plan")]
#: WP19b (D-W218): "select all filtered" and the step preview of one workout (the GET never calls Garmin; the POST
#: .../read does, wave 3b review fix pack).
WP19B_ADDED = [("GET", "/api/garmin/library/ids"), ("GET", "/api/garmin/library/{workout_id}"),
               ("POST", "/api/garmin/library/{workout_id}/read")]
#: Tier B QoL-11 (proposed D-W236): quick add, a typed shorthand read into the day editor's fields (a read: never writes).
QOL11_ADDED = [("POST", "/api/preview/quick-add")]
ALL = (PLAN_S5 + WPD_ADDED + V8_ADDED + WP4_ADDED + FIX1_ADDED + FIX2_ADDED + WP9_ADDED + WP17_ADDED + WP6_ADDED + WP8_ADDED
       + WP12_ADDED + WP10_ADDED + UPDATE_ADDED + WP19B_ADDED + QOL11_ADDED)
#: Tier B QoL-10 (D-W233): find and replace in a range, previewed first (a read), then one undoable write.
TIERB_FR_ADDED = [("POST", "/api/preview/find-replace"), ("POST", "/api/calendar/find-replace")]
ALL = ALL + TIERB_FR_ADDED
#: QoL-23 (docs/architecture.md#athletes-and-logins, D-W240…D-W249, D-W260): athletes, the switch, the Garmin password
#: and the account guard's escape hatch.
QOL23_ADDED = [("GET", "/api/athletes"), ("POST", "/api/athletes"), ("PUT", "/api/athletes/{athlete_id}"),
               ("DELETE", "/api/athletes/{athlete_id}"), ("POST", "/api/athletes/{athlete_id}/open"),
               ("POST", "/api/athletes/{athlete_id}/password"), ("POST", "/api/garmin/unlock"),
               ("POST", "/api/garmin/account/use-current")]
ALL = ALL + QOL23_ADDED
UNITS_ADDED = [("POST", "/api/settings/units")]           # QoL-15 (D-W258): the units switch, preview and apply
ALL = ALL + UNITS_ADDED
#: QoL-20 (D-W288): the new workout template, read, saved and reset per sport.
QOL20_ADDED = [("GET", "/api/workout-template"), ("PUT", "/api/workout-template/{sport}"),
               ("DELETE", "/api/workout-template/{sport}")]
ALL = ALL + QOL20_ADDED
#: QoL-22 (D-W272, D-W279, D-W278): the batch, Settings → AI access, the athlete's ai-conversion.md (read only).
QOL22_ADDED = [("POST", "/api/batch/preview"), ("POST", "/api/batch/apply"), ("GET", "/api/ai-access"),
               ("PUT", "/api/ai-access"), ("GET", "/api/ai-conversion"),
               ("GET", "/api/activities/ai")]          # the activity add-on (D-W280): what an AI may see
ALL = ALL + QOL22_ADDED
#: QoL-17: the screen language of this PC.
QOL17_ADDED = [("GET", "/api/ui-language"), ("PUT", "/api/ui-language")]
ALL = ALL + QOL17_ADDED
#: The update check (alex/updates.py).
ALL = ALL + [("GET", "/api/updates"), ("PUT", "/api/updates"), ("POST", "/api/updates/check")]
#: QoL-18 B2 (docs/planned-vs-done.md, D-W269): read the completed activities (a range, or a backfill batch),
#: Cancel it, and Forget activity details.
QOL18_B2_ADDED = [("POST", "/api/activities/read"), ("POST", "/api/activities/read/cancel"),
                  ("DELETE", "/api/activities/details")]
ALL = ALL + QOL18_B2_ADDED
#: QoL-18 B4 (planned-vs-done.md): the activity index, one activity and its series, the record of a session and of a
#: week, the user's own link / unlink / "not done", and one activity's detail fetch.
QOL18_B4_ADDED = [("GET", "/api/activities"), ("GET", "/api/activities/{id}"), ("GET", "/api/activities/{id}/series"),
                  ("POST", "/api/activities/{id}/fetch"), ("GET", "/api/planned-vs-done"),
                  ("GET", "/api/calendar/{id}/planned-vs-done"), ("PUT", "/api/calendar/{id}/actual"),
                  ("DELETE", "/api/calendar/{id}/actual")]
ALL = ALL + QOL18_B4_ADDED
#: Fix pack 1 (fix 12): one activity as the Done section shows it, for the popup of a run no session took.
FIXPACK1_ADDED = [("GET", "/api/activities/{id}/record")]
ALL = ALL + FIXPACK1_ADDED
#: QoL-21 G3 (docs/sync.md#google-calendar, D-W321, D-W329): the Google calendar, its login and sync, the
#: week / session notes options, and the progress line shared by Garmin and Google.
QOL21_ADDED = [("GET", "/api/google/status"), ("POST", "/api/google/client"), ("DELETE", "/api/google/client"),
               ("POST", "/api/google/connect"), ("GET", "/api/google/callback"), ("POST", "/api/google/disconnect"),
               ("POST", "/api/google/calendar"), ("DELETE", "/api/google/calendar"), ("PUT", "/api/google/options"),
               ("POST", "/api/google/preview"), ("POST", "/api/google/apply"), ("GET", "/api/progress"),
               ("GET", "/api/google/calendar")]                # review m6: the remove confirm's event count
ALL = ALL + QOL21_ADDED
#: The max HR log and race-time predictor (docs/planned-vs-done.md#fitness-tools, D-W340…D-W352): two reads, Use as max
#: HR, Add to recent races, and a run's max HR mark.
TOOLS_ADDED = [("GET", "/api/fitness/max-hr"), ("POST", "/api/fitness/predict"), ("POST", "/api/fitness/use-max-hr"),
               ("POST", "/api/fitness/add-race"), ("PUT", "/api/fitness/hr-marks/{activity_id}")]
ALL = ALL + TOOLS_ADDED
#: D-W373: an AI asks for a read of the recent activities (counts only).
ALL = ALL + [("POST", "/api/activities/ai/read")]
#: D-W380: Claude's push to Garmin (the check, the run, its state).
ALL = ALL + [("POST", "/api/ai-push/preview"), ("POST", "/api/ai-push/run"), ("GET", "/api/ai-push")]

#: WP17 M2a (docs/sports/strength.md#garmins-exercise-list, docs/user-guide.md#strength-bike-swim): My exercises, Paste
#: lines and the copy of Garmin's exercise list.
ALL = ALL + [("GET", "/api/exercises"), ("POST", "/api/exercises"), ("POST", "/api/exercises/paste"),
             ("GET", "/api/exercises/{id}"), ("PUT", "/api/exercises/{id}"), ("DELETE", "/api/exercises/{id}"),
             ("GET", "/api/exercise-catalogue"), ("POST", "/api/exercise-catalogue/read"),
             ("GET", "/api/exercise-catalogue/search"), ("GET", "/api/exercise-catalogue/suggest")]
ALL = ALL + [("POST", "/api/exercises/bulk")]                     # WP17 M2b: a plan day's new exercises at once
#: WP17 M3b (data-model.md#sessions-days-and-weeks): the "+ strength" texts turned into sessions, previewed first.
ALL = ALL + [("GET", "/api/strength-phases/conversion"), ("POST", "/api/strength-phases/convert")]
#: WP17 M6 (docs/sports/README.md#the-sport-module): a sport's typed lines.
ALL = ALL + [("POST", "/api/sports/{sport}/read-lines")]
ALL = ALL + [("POST", "/api/sports/{sport}/from-test")]           # WP17 M6: a value of the profile from a test's times
ALL = ALL + [("GET", "/api/garmin/profile-value")]                # WP17 M7: the cycling FTP Garmin has
ALL = ALL + [("PUT", "/api/calendar/multi"), ("DELETE", "/api/calendar/multi/{id}"),     # WP17 M8: multisport sessions
             ("POST", "/api/preview/multi"), ("POST", "/api/preview/race"), ("POST", "/api/plans/{id}/race-day")]

#: What is still a 501 stub, with the work package that builds it (the handler raises ``NotImplementedYet(wp)``).
STUBS = {}                  # WP18a built the last ones (POST /api/garmin/pull and /pull/apply)


def _walk(routes, out):
    for r in routes:
        if isinstance(r, APIRoute):
            for meth in r.methods:
                out[(meth, r.path)] = r
        elif hasattr(r, "original_router"):                  # an included APIRouter (newer FastAPI keeps it nested)
            _walk(r.original_router.routes, out)
        elif hasattr(r, "routes"):
            _walk(r.routes, out)


def _routes():
    out = {}
    _walk(app.routes, out)
    return out


@pytest.fixture(scope="module")
def client():
    import warnings
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")
        return TestClient(app, base_url="http://127.0.0.1:8000")          # the default app has no data folder: only stubs, validation and setup answer


def test_openapi_builds(client):
    r = client.get("/openapi.json")
    assert r.status_code == 200
    doc = r.json()
    assert doc["info"]["title"] == APP_NAME
    assert "Workspace" in doc["components"]["schemas"]
    assert client.get("/docs").status_code == 200


def test_the_routes_are_exactly_the_inventory():
    listed = set(ALL)
    assert len(listed) == len(ALL), "a route is listed twice"
    routes = {k for k in _routes() if k[1].startswith("/api/")}
    assert not listed - routes, f"listed but missing from alex/api.py: {sorted(listed - routes)}"
    assert not routes - listed, f"endpoints not in docs/architecture.md nor in the added lists: {sorted(routes - listed)}"
    assert set(STUBS) <= listed


def test_implemented_handlers_are_not_stubs():
    for key, route in _routes().items():
        if not key[1].startswith("/api/") or key in STUBS:
            continue
        assert "_todo(" not in inspect.getsource(route.endpoint), f"{key} is still a stub"


def test_stubs_answer_501_with_the_error_shape(client):
    for (method, path), wp in sorted(STUBS.items()):
        r = client.request(method, path, json={} if method == "POST" else None)
        assert r.status_code == 501, r.text
        out = r.json()
        assert out["error"] == "Not implemented" and out["issues"] == [] and out["detail"]["wp"] == wp


def test_the_pull_routes_are_built(client):
    """WP18a: no data folder answers like every workspace route (404 setup), never 501."""
    assert client.post("/api/garmin/pull", json={}).status_code == 404
    r = client.post("/api/garmin/pull/apply", json={"pull_id": "x", "decisions": []})
    assert r.status_code == 404 and r.json()["detail"] == {"setup": "data_folder"}
    schemas = client.get("/openapi.json").json()["components"]["schemas"]
    assert {"pull_id", "changes", "info", "counts", "nothing_found", "weeks"} <= set(schemas["PullResult"]["properties"])
    assert schemas["PullChange"]["properties"]["proposed"]["enum"] == ["move", "keep", "remove"]
    assert {"moved", "removed", "kept", "links", "change_id", "backup", "touched"} == set(
        schemas["PullApplyResult"]["properties"])


def test_ics_auto_export_is_a_setting_not_a_query():
    # D-W05 (decided): the auto-export is toggled with PUT /api/settings, never by a GET
    route = _routes()[("GET", "/api/export/ics")]
    assert "auto" not in inspect.signature(route.endpoint).parameters


def test_without_a_data_folder_the_workspace_endpoints_say_so(client):
    r = client.get("/api/workspace")
    assert r.status_code == 404 and r.json()["detail"] == {"setup": "data_folder"} and r.json()["issues"] == []
    # a valid v8 day format reaches the handler (and finds no workspace); v7 slot fields are refused (extra="forbid")
    day = {"workout": "wo_vo2", "km": 11,
           "overrides": {"b3": {"params": {"recovery_pct": 65}}}, "removed": ["b2"],
           "added": [{"after": "b1", "block": {"id": "d1", "kind": "set", "set": "set_str_4x100"}}]}
    assert client.post("/api/preview/workout", json=day).status_code == 404
    r = client.post("/api/preview/workout", json={"workout": "wo_vo2", "km": 11, "strides": "none"})
    assert r.status_code == 422


def test_race_kinds_and_anchors_in_the_contract(client):
    """D-W45/D-W46/D-W47: anchors are race | start ('end' is refused), races are final | tune_up, and the
    day-shift conflict is a day landing on the final race day."""
    r = client.post("/api/plans/plan_x/preview-apply", json={"anchor_date": "2026-12-20", "anchor": "end"})
    assert r.status_code == 422 and r.json()["issues"][0]["where"]["field"] == "body.anchor"
    r = client.post("/api/plans/from-calendar", json={"from": "2027-01-25", "to": "2027-04-25", "name": "x",
                                                      "races": {"2027-04-11": True}})
    assert r.status_code == 422
    schemas = client.get("/openapi.json").json()["components"]["schemas"]
    assert "on_race_day" in schemas["Conflict"]["properties"]["kind"]["enum"]
    assert {"race", "fixed"} <= set(schemas["ProposedEntry"]["properties"])


def test_zone_row_shows_both_definitions(client):
    props = client.get("/openapi.json").json()["components"]["schemas"]["ZoneRow"]["properties"]
    assert {"resolved", "hr", "pace", "sent_mode", "mode_from"} <= set(props)


def test_quick_add_in_the_contract(client):
    """QoL-11: the quick add answers a fill (or null), what was understood, issues, suggestions and the span a
    suggestion replaces; without a data folder it says so like every workspace read; the text is bounded."""
    schemas = client.get("/openapi.json").json()["components"]["schemas"]
    assert {"fill", "understood", "issues", "suggestions", "replace", "name", "examples"} <= set(
        schemas["QuickAddResponse"]["properties"])
    assert {"workout", "km", "duration", "overrides", "removed", "added", "slot"} == set(schemas["QuickAddFill"]["properties"])
    assert client.post("/api/preview/quick-add", json={"text": "GA 10"}).status_code == 404
    assert client.post("/api/preview/quick-add", json={"text": "x" * 201}).status_code == 422


def test_wp4_additions_to_the_models(client):
    """D-W50: WhereUsed lists the sets and types that use an item; ImportResult carries the import's warnings."""
    schemas = client.get("/openapi.json").json()["components"]["schemas"]
    assert {"sets", "types", "workouts", "plans", "calendar_future", "calendar_past", "calendar_on_garmin"} <= set(
        schemas["WhereUsed"]["properties"])
    assert "warnings" in schemas["ImportResult"]["properties"]
    assert {"app", "version", "needs_data_folder", "needs_workspace", "has_workspace"} <= set(schemas["SetupStatus"]["properties"])


def test_invalid_body_maps_to_issue_shape(client):
    r = client.post("/api/plans/plan_x/preview-apply", json={"anchor_date": "20/12/2026", "day_shift": 4})
    assert r.status_code == 422
    body = r.json()
    assert body["error"] == "Invalid request"
    fields = {i["where"]["field"] for i in body["issues"]}
    assert {"body.anchor_date", "body.day_shift"} <= fields
    assert all(i["severity"] == "error" for i in body["issues"])
