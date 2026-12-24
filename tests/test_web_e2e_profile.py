"""WP6 end-to-end tests of the profile, the zone editor and Settings in a real browser (Playwright + Chromium), against
the real API on a throw-away copy of the sample season. Skipped like tests/test_web_e2e.py when Playwright,
Chromium or uvicorn are missing.

Checked: editing the max HR updates the zones table; the pace methods table applies only the picked values when
ticked; adding a zone, using it, and delete blocked while in use (then allowed); restoring a backup from Settings
with its confirmation; settings autosave; no sideways scroll in the zone editor at 960 px; and the zone cross-reference (Used by opens
to linked names, the Show filter for unused zones, likely duplicates flagged).
Set ALEX_SCREENSHOTS=<folder> to save screenshots of the profile and the zone editor.
"""
import datetime as dt
import json
import os
import shutil
from pathlib import Path

import pytest

pytest.importorskip("playwright.sync_api", reason="Playwright is not installed (test-only)")
pytest.importorskip("uvicorn", reason="uvicorn is not installed")
from playwright.sync_api import expect  # noqa: E402

from test_web_e2e import Page, Server  # noqa: E402  (the browser fixture is conftest's, one per run)
from test_web_e2e_calendar import _PUMP, wait_for  # noqa: E402

NOW = dt.datetime(2026, 11, 4, 9, 30, 0)


@pytest.fixture
def server(tmp_path, template_folder):
    folder = tmp_path / "data"
    shutil.copytree(template_folder, folder)
    srv = Server(folder, tmp_path / "cfg", clock=lambda: NOW)
    yield srv
    srv.stop()


def open_page(browser, server, hash_, ready, width=1366, height=1500):
    p = Page(browser, server, width=width, height=height, now=NOW.isoformat())
    _PUMP[:] = [p]
    p.go(hash_)
    p.page.wait_for_selector(ready, timeout=15000)
    return p


def dialog(p):
    return p.page.locator("dialog.dialog[open]")


def shot(p, name):
    out = os.environ.get("ALEX_SCREENSHOTS")
    if out:
        Path(out).mkdir(parents=True, exist_ok=True)
        p.page.screenshot(path=str(Path(out) / name), full_page=True)


def zones_text(p):
    return p.page.locator(".zones-table tbody").inner_text()


def zone_keys(server):
    return {z["zone"]["key"]: z for z in server.call("GET", "/api/zones").json()}


# ----------------------------------------------------------------------------- the profile
def test_editing_max_hr_updates_the_zones_table(browser, server):
    p = open_page(browser, server, "#/profile", ".zones-table tbody tr")
    try:
        before = zones_text(p)
        old = server.call("GET", "/api/profile").json()["hr"]["max"]
        box = p.page.locator('[data-field="hr.max"] input')
        box.fill(str(old + 10))
        box.press("Tab")
        wait_for(lambda: server.call("GET", "/api/profile").json()["hr"]["max"] == old + 10, "the saved max HR")
        wait_for(lambda: zones_text(p) != before, "the zones table to follow the max HR")
        shot(p, "wp6-profile.png")
        assert p.errors == [], p.errors
    finally:
        p.close()


def test_a_bad_value_shows_its_issue_at_the_field(browser, server):
    p = open_page(browser, server, "#/profile", ".zones-table tbody tr")
    try:
        box = p.page.locator('[data-field="hr.max"] input')
        box.fill("20")                                              # below the control's range: its own message
        box.press("Tab")
        wait_for(lambda: p.page.locator('[data-field="hr.max"] .field-issue').count() > 0, "the issue at the max HR field")
        assert server.call("GET", "/api/profile").json()["hr"]["max"] != 20
    finally:
        p.close()


GARMIN_EST = ('{"read_on": "2026-11-04", "lt_sec_per_km": 262.0, "lt_speed_raw": 0.3817, "lt_hr": 171, "lt_date": "2026-10-28", '
              '"predictions": {"5k": 1230, "10k": 2560, "hm": 5700, "m": 12000}, "predictions_date": "2026-11-03", '
              '"vo2max": 53.0, "vo2max_date": "2026-11-02", "notes": []}')


def test_pace_methods_side_by_side_a_column_and_a_single_cell_are_applied(browser, server):
    """WP6b (D-W167): pick a whole column, override one cell from another column; only the picks change, each with
    its method and date; a pace typed afterwards drops its source."""
    prof = server.call("GET", "/api/profile").json()
    prof["run"]["race_results"] = [{"distance_km": 10, "time": "48:00", "date": "2026-10-01"}]
    assert server.call("PUT", "/api/profile", prof).status_code == 200
    before = server.call("GET", "/api/profile").json()
    p = open_page(browser, server, "#/profile", ".zones-table tbody tr")
    p.ctx.route("**/api/garmin/estimates", lambda r: r.fulfill(status=200, content_type="application/json", body=GARMIN_EST))
    try:
        p.page.locator('button[data-action="compare-paces"]').click()
        p.page.wait_for_selector("dialog.dialog[open] [data-role='pace-methods'] table")
        d = dialog(p)
        assert d.locator("tbody tr").count() == 10                                     # 9 paces + LTHR (D-W170)
        assert d.locator('th[data-method="garmin"] [data-action="use-column"]').count() == 0   # not read yet
        d.locator('[data-action="get-garmin"]').click()
        p.page.wait_for_selector('dialog.dialog[open] th[data-method="garmin"] [data-action="use-column"]')
        assert d.locator('tr[data-pace="lt"] td[data-method="garmin"]').inner_text().startswith("4:22")
        assert d.locator('tr[data-pace="lthr"] td[data-method="garmin"]').inner_text().startswith("171")
        d.locator('th[data-method="daniels_race"] [data-action="use-column"]').click()
        d.locator('tr[data-pace="lt"] td[data-method="garmin"] button').click()        # one cell from Garmin
        assert d.locator("td.picked").count() == 10
        shot(p, "wp6b-pace-methods.png")
        methods = {m["key"]: m for m in server.call("POST", "/api/profile/pace-methods", {}).json()["methods"]}
        d.locator("[data-action='true']").click()
        wait_for(lambda: server.call("GET", "/api/profile").json()["run"]["paces"]["lt"] == "4:22", "the applied paces")
        after = server.call("GET", "/api/profile").json()
        dan = methods["daniels_race"]["values"]
        assert {k: v for k, v in after["run"]["paces"].items() if k != "lt"} ==             {k: dan[k]["value"] for k in dan if k != "lt"}            # incl. the new 10k, 3k, mile
        assert after["hr"]["lthr"] == before["hr"]["lthr"]                            # Daniels has no LTHR: kept
        assert after["sources"]["run.paces.lt"] == {"method": "garmin", "date": "2026-10-28"}
        assert after["sources"]["run.paces.mp"] == {"method": "daniels_race", "date": "2026-10-01"}
        box = p.page.locator('[data-field="run.paces.lt"] input')
        box.fill("4:30")
        box.press("Tab")
        wait_for(lambda: "run.paces.lt" not in server.call("GET", "/api/profile").json().get("sources", {}), "the typed pace")
        assert p.errors == [], p.errors
    finally:
        p.close()


# ----------------------------------------------------------------------------- zones
def test_add_a_zone_use_it_and_delete_is_blocked_while_in_use(browser, server):
    p = open_page(browser, server, "#/profile", ".zones-table tbody tr")
    try:
        before = set(zone_keys(server))
        p.page.locator('button[data-action="new-zone"]').click()
        p.page.wait_for_selector('#zone-editor [data-role="zone-form"]')
        p.page.locator('#zone-editor [data-field="name"] input').fill("E2E zone")
        p.page.locator('button[data-action="add-hr"]').click()
        p.page.wait_for_selector('[data-block="hr"]')
        low = p.page.locator('[data-block="hr"] [data-field="hr.low_pct"] input')
        low.fill("60")
        low.press("Tab")
        high = p.page.locator('[data-block="hr"] [data-field="hr.high_pct"] input')
        high.fill("70")
        high.press("Tab")
        wait_for(lambda: "HR" in p.page.locator('[data-role="strip"]').inner_text(), "the live strip")
        shot(p, "wp6-zone-editor.png")
        p.page.locator('button[data-action="save-zone"]').click()
        key = wait_for(lambda: next(iter(set(zone_keys(server)) - before), None), "the new zone")
        made = zone_keys(server)[key]["zone"]
        assert made["name"] == "E2E zone" and made["hr"]["low_pct"] == 60 and made["hr"]["high_pct"] == 70
        wait_for(lambda: p.page.locator(f'tr[data-zone="{key}"]').count() == 1, "its row in the table")
        # use it: a type's default zone (from outside the page), then reload
        types = server.call("GET", "/api/types").json()
        original = types[0]["default_zone"]
        types[0]["default_zone"] = key
        assert server.call("PUT", "/api/types", types).status_code == 200
        p.page.reload()
        p.page.wait_for_selector(f'tr[data-zone="{key}"]')
        p.page.locator(f'tr[data-zone="{key}"] button[data-action="edit-zone"]').click()
        p.page.wait_for_selector('button[data-action="delete-zone"]')
        p.page.locator('button[data-action="delete-zone"]').click()
        p.page.wait_for_selector("dialog.dialog[open] [data-role='blocked']")
        dialog(p).locator("[data-action='true']").click()
        assert key in zone_keys(server)
        # unused again: the delete asks first, then goes through
        types[0]["default_zone"] = original
        assert server.call("PUT", "/api/types", types).status_code == 200
        p.page.reload()
        p.page.wait_for_selector('button[data-action="delete-zone"]')
        p.page.locator('button[data-action="delete-zone"]').click()
        p.page.wait_for_selector("dialog.dialog[open] [data-action='true']")
        dialog(p).locator("[data-action='true']").click()
        wait_for(lambda: key not in zone_keys(server), "the delete")
        assert p.errors == [], p.errors
    finally:
        p.close()


def pace_zone(server):
    """A zone with a pace definition and no HR definition (the imported zones have one or the other)."""
    return next(k for k, z in zone_keys(server).items() if z["zone"].get("pace") and not z["zone"].get("hr"))


def test_the_zone_editor_adds_an_hr_definition_and_chooses_the_mode(browser, server):
    key = pace_zone(server)
    p = open_page(browser, server, f"#/profile?zone={key}", '#zone-editor [data-block="pace"]')
    try:
        mode = p.page.locator('#zone-editor [data-field="mode"] select')
        assert mode.locator("option").count() == 2                          # profile default, Pace
        p.page.locator('button[data-action="add-hr"]').click()
        p.page.wait_for_selector('[data-block="hr"]')
        high = p.page.locator('[data-block="hr"] [data-field="hr.high_pct"] input')
        high.fill("80")
        high.press("Tab")
        mode = p.page.locator('#zone-editor [data-field="mode"] select')
        assert mode.locator("option").count() == 3                          # now HR too
        mode.select_option(label="HR")
        p.page.locator('button[data-action="save-zone"]').click()
        wait_for(lambda: zone_keys(server)[key]["zone"].get("mode") == "hr", "the zone's own mode")
        row = zone_keys(server)[key]
        assert row["zone"]["hr"]["high_pct"] == 80 and row["mode_from"] == "zone" and row["sent_mode"] == "hr"
        assert p.errors == [], p.errors
    finally:
        p.close()


def _centre(server, key):
    """The stored pace centre without its empty forms."""
    return {k: v for k, v in zone_keys(server)[key]["zone"]["pace"]["centre"].items() if v is not None}


def _selected_text(loc):
    return loc.evaluate("(s) => s.options[s.selectedIndex].text")


def test_the_pace_centre_is_one_choice_with_an_offset_in_s_or_pct_or_a_custom_range(browser, server):
    """The pace centre: a profile pace with an offset (s or %; the unit switch keeps the pace), or Custom, whose one box
    takes a pace or a range. The stored forms are unchanged: pct_of + pct, from_profile + offset_s, pace."""
    lt = server.call("GET", "/api/profile").json()["run"]["paces"]["lt"]
    m, s = lt.split(":")
    lt_s = int(m) * 60 + int(s)
    z = {"key": "lt_pct", "name": "LT +5%", "sport": "run",
         "pace": {"centre": {"pct_of": "lt", "pct": 105}, "faster": {"s": 5}, "slower": {"s": 5}}}
    assert server.call("POST", "/api/zones", z).status_code in (200, 201)
    p = open_page(browser, server, "#/profile?zone=lt_pct", '#zone-editor [data-block="pace"]')
    try:
        block = p.page.locator('#zone-editor [data-block="pace"]')
        src = block.locator("select").first
        assert "LT" in _selected_text(src) or "threshold" in _selected_text(src).lower()
        off = block.locator('[data-field="pace.centre.pct"] input')
        assert float(off.input_value()) == 5
        assert block.get_by_text("Type a range").count() == 0                     # the range lives in Custom now
        block.locator('[data-field="pace.centre.pct"] select').select_option(label="s")
        off = block.locator('[data-field="pace.centre.offset_s"] input')
        assert int(off.input_value()) == round(lt_s * 0.05)                       # the same pace, now in s
        p.page.locator('button[data-action="save-zone"]').click()
        wait_for(lambda: _centre(server, "lt_pct") == {"from_profile": "lt", "offset_s": round(lt_s * 0.05)}, "saved as LT + s")
        p.dom_quiet("#zone-editor")                                               # the editor redraws from the saved zone

        src = block.locator("select").first
        src.select_option(label="Custom pace")
        box = block.locator('[data-field="pace.centre.pace"] input')
        centre_s = lt_s + round(lt_s * 0.05)
        assert box.input_value() == f"{centre_s // 60}:{centre_s % 60:02d}"          # starts from the pace it gave
        box.fill("4:15–4:25")
        box.press("Tab")
        p.page.wait_for_timeout(200)
        p.page.locator('button[data-action="save-zone"]').click()
        wait_for(lambda: _centre(server, "lt_pct") == {"pace": "4:20"}, "saved as a custom pace")
        pace = zone_keys(server)["lt_pct"]["zone"]["pace"]
        assert pace["faster"]["s"] == 5 and pace["slower"]["s"] == 5
        assert p.errors == [], p.errors
    finally:
        p.close()


# ----------------------------------------------------------------------------- settings and backups
def test_settings_autosave_and_a_prefix_change_asks_first(browser, server):
    p = open_page(browser, server, "#/settings", "#settings-form")
    try:
        name = p.page.locator('[data-field="workspace_name"] input')
        name.fill("My plan")
        name.press("Tab")
        wait_for(lambda: server.call("GET", "/api/settings").json()["workspace_name"] == "My plan", "the saved name")
        old = server.call("GET", "/api/settings").json()["garmin_prefix"]
        prefix = p.page.locator('[data-field="garmin_prefix"] input')
        prefix.fill("TEST · ")
        prefix.press("Tab")
        p.page.wait_for_selector("dialog.dialog[open] [data-action='false']")
        dialog(p).locator("[data-action='false']").click()
        p.page.wait_for_timeout(300)
        assert server.call("GET", "/api/settings").json()["garmin_prefix"] == old
        assert p.errors == [], p.errors
    finally:
        p.close()


def _quick_edits(p, edits):
    """Set several inputs and fire their change events in one go (no round trip between): what two quick edits do."""
    p.page.evaluate("""(edits) => { for (const [sel, value] of edits) {
        const el = document.querySelector(sel); el.value = value; el.dispatchEvent(new Event("change", { bubbles: true })); } }""", edits)


def test_two_quick_settings_edits_both_stick(browser, server):
    p = open_page(browser, server, "#/settings", "#settings-form")
    try:
        _quick_edits(p, [('[data-field="workspace_name"] input', "Quick one"), ('[data-field="fill_round_km"] input', "0.5")])
        wait_for(lambda: (lambda s: s["workspace_name"] == "Quick one" and s["fill_round_km"] == 0.5)(server.call("GET", "/api/settings").json()), "both edits saved")
        p.go("#/settings")
        p.page.reload()
        p.page.wait_for_selector("#settings-form")
        s = server.call("GET", "/api/settings").json()
        assert s["workspace_name"] == "Quick one" and s["fill_round_km"] == 0.5
        expect(p.page.locator('[data-field="workspace_name"] input')).to_have_value("Quick one")
        assert p.errors == [], p.errors
    finally:
        p.close()


def test_two_quick_profile_edits_both_stick(browser, server):
    p = open_page(browser, server, "#/profile", "#profile-form")
    try:
        _quick_edits(p, [('[data-field="hr.max"] input', "191"), ('[data-field="hr.rest"] input', "47")])
        wait_for(lambda: (lambda h: h.get("max") == 191 and h.get("rest") == 47)(server.call("GET", "/api/profile").json().get("hr") or {}), "both edits saved")
        p.page.reload()
        p.page.wait_for_selector("#profile-form")
        hr = server.call("GET", "/api/profile").json()["hr"]
        assert hr["max"] == 191 and hr["rest"] == 47
        assert p.errors == [], p.errors
    finally:
        p.close()


def test_restore_a_backup_from_settings(browser, server):
    s = server.call("GET", "/api/settings").json()
    original = s["workspace_name"]
    assert server.call("PUT", "/api/settings", {**s, "workspace_name": "Changed"}).status_code == 200    # first save: a backup
    assert server.call("GET", "/api/backups").json()
    p = open_page(browser, server, "#/settings", "#backups tr[data-backup]")
    try:
        p.page.locator('#backups tr[data-backup] button[data-action="restore"]').first.click()
        p.page.wait_for_selector("dialog.dialog[open] [data-action='true']")
        dialog(p).locator("[data-action='false']").click()                  # cancel first: nothing changes
        p.page.wait_for_timeout(300)
        assert server.call("GET", "/api/settings").json()["workspace_name"] == "Changed"
        p.page.locator('#backups tr[data-backup] button[data-action="restore"]').first.click()
        p.page.wait_for_selector("dialog.dialog[open] [data-action='true']")
        dialog(p).locator("[data-action='true']").click()
        wait_for(lambda: server.call("GET", "/api/settings").json()["workspace_name"] == original, "the restore")
        wait_for(lambda: p.page.locator('[data-field="workspace_name"] input').input_value() == original, "the form to follow")
        assert p.errors == [], p.errors
    finally:
        p.close()


# ----------------------------------------------------------------------------- 960 px (half a screen; settings: imperial)
def test_the_zone_editor_has_no_sideways_scroll_at_960_px(browser, server):
    p = open_page(browser, server, f"#/profile?zone={pace_zone(server)}", '#zone-editor [data-block="pace"]',
                  width=960, height=900)
    try:
        p.page.wait_for_timeout(300)
        assert p.no_sideways_scroll(), "page scrolls sideways"
    finally:
        p.close()


def test_the_new_paces_are_offered_empty_and_can_be_typed(browser, server):
    """D-W170: 10K, 3K and mile show as optional empty fields until typed; a typed one is saved, then a zone can use
    it as its centre."""
    p = open_page(browser, server, "#/profile", ".zones-table tbody tr")
    try:
        for k in ("10k", "3k", "mile"):
            box = p.page.locator(f'[data-field="run.paces.{k}"] input')
            assert box.input_value() == "" and box.get_attribute("placeholder") == "optional"
        box = p.page.locator('[data-field="run.paces.3k"] input')
        box.fill("3:58")
        box.press("Tab")
        wait_for(lambda: server.call("GET", "/api/profile").json()["run"]["paces"].get("3k") == "3:58", "the 3k pace")
        z = {"key": "three_k", "name": "3K pace", "sport": "run",
             "pace": {"centre": {"from_profile": "3k"}, "faster": {"s": 5}, "slower": {"s": 5}}}
        assert server.call("POST", "/api/zones", z).status_code in (200, 201)
        row = next(r for r in server.call("GET", "/api/zones").json() if r["zone"]["key"] == "three_k")
        assert "3:53" in str(row) and "4:03" in str(row)
        assert p.errors == [], p.errors
    finally:
        p.close()


# ----------------------------------------------------------------------------- zone cross-reference
def test_used_by_opens_to_linked_names_and_says_how_a_workout_uses_the_zone(browser, server):
    rows = server.call("GET", "/api/zones").json()
    row = next(r for r in rows if r["where_used"]["workouts"] and r["where_used"]["types"])
    key, wu = row["zone"]["key"], row["where_used"]
    assert set(wu["workout_via"]) == set(wu["workouts"])
    p = open_page(browser, server, "#/profile", ".zones-table tbody tr")
    try:
        cell = p.page.locator(f'tr[data-zone="{key}"] [data-role="where-used"]')
        cell.locator("summary").click()
        wid = wu["workouts"][0]
        name = next(w["name"] for w in server.call("GET", "/api/workspace").json()["workspace"]["workouts"] if w["id"] == wid)
        item = cell.locator(f'[data-kind="workouts"] li[data-ref="{wid}"]')
        assert name in item.inner_text()
        expect(cell.locator('[data-kind="workouts"]')).to_contain_text("its type's default zone", use_inner_text=True)
        assert cell.locator('[data-kind="types"] li').count() == len(wu["types"])
        item.locator("a").click()
        wait_for(lambda: p.page.evaluate("location.hash") == f"#/workouts/{wid}", "the workout editor")
        assert p.errors == [], p.errors
    finally:
        p.close()


def test_unused_filter_and_likely_duplicates(browser, server):
    """A copy of a pace zone with a 2 s different tolerance: unused, flagged as a likely duplicate of the original;
    the same range typed as a custom pace is not (another source); 'Only unused' lists it, 'Likely duplicates' lists
    the copy and the original side by side; nothing is merged."""
    src_key = pace_zone(server)
    src = server.call("GET", "/api/zones").json()
    src = next(r for r in src if r["zone"]["key"] == src_key)["zone"]
    copy = {k: v for k, v in src.items() if k not in ("key", "name")}
    copy.update({"key": "e2e_copy", "name": "E2E copy"})
    faster = src["pace"].get("faster") or {}
    if "s" in faster:                       # 2 s/km wider on the fast end: still "the same" (within 5 s)
        copy["pace"] = {**src["pace"], "faster": {"s": faster["s"] + 2}}
    assert server.call("POST", "/api/zones", copy).status_code in (200, 201)
    # the same range from another source (a typed pace): not a duplicate, it won't follow the profile
    centre = src["pace"]["centre"]
    typed = server.call("GET", "/api/profile").json()["run"]["paces"][centre["from_profile"]]
    assert not centre.get("offset_s")
    custom = {**copy, "key": "e2e_typed", "name": "E2E typed", "pace": {**src["pace"], "centre": {"pace": typed}}}
    assert server.call("POST", "/api/zones", custom).status_code in (200, 201)
    rows = {r["zone"]["key"]: r for r in server.call("GET", "/api/zones").json()}
    assert rows["e2e_typed"]["pace"]["low"] == rows[src_key]["pace"]["low"]
    total = len(rows)
    p = open_page(browser, server, "#/profile", ".zones-table tbody tr")
    try:
        mine = p.page.locator('tr[data-zone="e2e_copy"]')
        assert mine.locator('[data-role="unused"]').count() == 1
        assert mine.locator(f'[data-role="dupe"] a[data-dupe-of="{src_key}"]').count() == 1
        assert p.page.locator('tr[data-zone="e2e_typed"] [data-role="dupe"]').count() == 0
        assert mine.locator('[data-dupe-of="e2e_typed"]').count() == 0
        seg = p.page.locator('[data-role="zone-show"]')
        seg.get_by_text("Only unused").click()
        wait_for(lambda: p.page.locator('.zones-table tbody tr').count() < total, "the unused filter")
        assert p.page.locator('.zones-table tbody tr:not([data-unused])').count() == 0
        assert mine.count() == 1
        seg.get_by_text("Unused first").click()
        wait_for(lambda: p.page.locator('.zones-table tbody tr').count() == total, "all rows back")
        expect(p.page.locator('.zones-table tbody tr').first).to_have_attribute("data-unused", "1")
        seg.get_by_text("Likely duplicates").click()
        wait_for(lambda: p.page.locator(f'.zones-table tbody tr[data-zone="{src_key}"]').count() == 1
                 and p.page.locator('.zones-table tbody tr').count() < total, "the duplicates filter")
        keys = p.page.locator('.zones-table tbody tr').evaluate_all("rs => rs.map(r => r.dataset.zone)")
        assert abs(keys.index("e2e_copy") - keys.index(src_key)) == 1, keys
        assert all(p.page.locator(f'tr[data-zone="{k}"] [data-role="dupe"]').count() == 1 for k in keys)
        shot(p, "zones-duplicates.png")
        assert {"e2e_copy", src_key} <= set(zone_keys(server))
        assert p.errors == [], p.errors
    finally:
        p.close()


def test_a_zone_saved_untouched_keeps_an_exact_pct_and_a_unit_switch_without_a_base_starts_again(browser, server):
    """WP16 3a: a stored 103.333 % (a share file, the API) is not rounded when the zone is saved without touching it;
    switching s <-> % on a profile pace the profile doesn't have resets the offset instead of keeping the number."""
    z = {"key": "odd_pct", "name": "Odd pct", "sport": "run",
         "pace": {"centre": {"pct_of": "lt", "pct": 103.333}, "faster": {"s": 5}, "slower": {"s": 5}}}
    assert server.call("POST", "/api/zones", z).status_code in (200, 201)
    p = open_page(browser, server, "#/profile?zone=odd_pct", '#zone-editor [data-block="pace"]')
    try:
        p.page.locator('#zone-editor [data-field="name"] input').fill("Odd pct renamed")
        p.page.locator('button[data-action="save-zone"]').click()
        wait_for(lambda: zone_keys(server)["odd_pct"]["zone"]["name"] == "Odd pct renamed", "the save")
        assert _centre(server, "odd_pct") == {"pct_of": "lt", "pct": 103.333}
        assert p.errors == [], p.errors
    finally:
        p.close()
    prof = server.call("GET", "/api/profile").json()
    missing = next((k for k in ("mile", "3k", "10k") if not prof["run"]["paces"].get(k)), None)
    if missing is None:
        return
    z = {"key": "no_base", "name": "No base", "sport": "run",
         "pace": {"centre": {"from_profile": missing, "offset_s": 13}, "faster": {"s": 5}, "slower": {"s": 5}}}
    server.call("POST", "/api/zones", z)
    p = open_page(browser, server, "#/profile?zone=no_base", '#zone-editor [data-block="pace"]')
    try:
        block = p.page.locator('#zone-editor [data-block="pace"]')
        block.locator('[data-field="pace.centre.offset_s"] select').select_option(label="%")
        off = block.locator('[data-field="pace.centre.pct"] input')
        wait_for(lambda: off.count() == 1, "the % offset")
        assert float(off.input_value() or 0) == 0
    finally:
        p.close()


def test_lt_plus_seconds_and_lt_plus_pct_can_be_likely_duplicates(browser, server):
    """WP16 3a: the editor shows a profile pace + s and + % as one choice, so the duplicate flag compares them."""
    lt = server.call("GET", "/api/profile").json()["run"]["paces"]["lt"]
    m, s = lt.split(":")
    lt_s = int(m) * 60 + int(s)
    a = {"key": "lt_plus_s", "name": "LT + s", "sport": "run",
         "pace": {"centre": {"from_profile": "lt", "offset_s": round(lt_s * 0.05)}, "faster": {"s": 5}, "slower": {"s": 5}}}
    b = {"key": "lt_plus_pct", "name": "LT + %", "sport": "run",
         "pace": {"centre": {"pct_of": "lt", "pct": 105}, "faster": {"s": 5}, "slower": {"s": 5}}}
    for z in (a, b):
        assert server.call("POST", "/api/zones", z).status_code in (200, 201)
    p = open_page(browser, server, "#/profile", ".zones-table tbody tr")
    try:
        assert p.page.locator('tr[data-zone="lt_plus_s"] [data-role="dupe"] a[data-dupe-of="lt_plus_pct"]').count() == 1
        assert p.errors == [], p.errors
    finally:
        p.close()


# ----------------------------------------------------------------------------- fix pack 1: race rows
def _seed_races(server, races):
    prof = server.call("GET", "/api/profile").json()
    prof["run"]["race_results"] = races
    etag = server.call("GET", "/api/workspace").json()["etag"]
    r = server.call("PUT", "/api/profile", prof, headers={"If-Match": etag})
    assert r.status_code == 200, r.text


@pytest.mark.parametrize("width", [1920, 960])
def test_race_other_unit_select_is_wide_enough_to_show_its_unit(browser, server, width):
    """Fix 4: the km / mi select of "Other..." had no minimum width, so only its arrow showed."""
    _seed_races(server, [{"distance_km": 15, "time": "1:10:00", "date": "2026-10-01"}])
    p = open_page(browser, server, "#/profile", "[data-field='run.race_results']", width=width)
    try:
        sel = p.page.locator("tr[data-race='0'] .race-other select")
        expect(sel).to_be_visible()
        text = sel.evaluate("s => s.options[s.selectedIndex].text")
        need = sel.evaluate("""(s, text) => { const c = document.createElement('canvas').getContext('2d');
            const cs = getComputedStyle(s); c.font = cs.font;
            return c.measureText(text).width + parseFloat(cs.paddingLeft) + parseFloat(cs.paddingRight) + 22; }""", text)
        box = sel.bounding_box()
        assert box["width"] >= need, (box["width"], need, text)
        assert p.errors == [], p.errors
    finally:
        p.close()


@pytest.mark.parametrize("width", [1920, 960])
def test_a_marathon_typed_in_hours_and_minutes_only_is_said_in_its_row(browser, server, width):
    """"3:45" is 3 min 45 s: kept as typed, with a word in the row; typed 3:45:00, the word goes."""
    _seed_races(server, [{"distance_km": 42.195, "time": "3:45", "date": "2026-10-01"}])
    p = open_page(browser, server, "#/profile", "[data-field='run.race_results']", width=width)
    try:
        said = p.page.locator("tr[data-race='0'] .field-warn")
        wait_for(lambda: said.count() == 1, "the warning in the race's row")
        assert "42.2 km in 3:45 can't be right" in said.inner_text() and "h:mm:ss" in said.inner_text()
        row = p.page.locator("tr[data-race='0']")
        shot(p, f"race-hours-{width}.png")
        assert row.bounding_box()["x"] + row.bounding_box()["width"] <= width
        tm = row.locator("td").nth(1).locator("input")
        assert tm.input_value() == "3:45"
        tm.fill("3:45:00")
        tm.press("Tab")
        wait_for(lambda: said.count() == 0, "the warning gone")
        assert p.errors == [], p.errors
    finally:
        p.close()


def _stored_race(p, i=0):
    return p.js(f"() => window.alex.state.ws.profile.run.race_results[{i}].distance_km")


@pytest.mark.parametrize("width", [1920, 960])
def test_a_race_row_is_not_rebuilt_from_its_own_edit(browser, server, width):
    """Fix 5: an Other distance equal to a standard race stays on Other, and 16.09 km typed in km stays km (it was
    redrawn from the stored km: 10K, and "10 mi"). The stored values are unchanged."""
    _seed_races(server, [{"distance_km": 15, "time": "1:10:00", "date": "2026-10-01"},
                         {"distance_km": 5, "time": "25:00", "date": "2026-09-01"}])
    p = open_page(browser, server, "#/profile", "[data-field='run.race_results']", width=width)
    try:
        row = p.page.locator("tr[data-race='0']")
        num, unit = row.locator(".race-other input"), row.locator(".race-other select")
        # 1. 10 km typed under Other: stored as 10, the row stays on Other (it used to flip to "10K")
        num.fill("10")
        num.press("Tab")
        p.eventually("() => window.alex.state.ws.profile.run.race_results[0].distance_km === 10")
        p.page.wait_for_timeout(700)                                     # the workspace re-read (60 ms) and any redraw
        assert _stored_race(p) == 10
        assert row.locator("td").first.locator("select").first.evaluate("s => s.options[s.selectedIndex].text") == "Other…"
        assert num.input_value() == "10" and unit.evaluate("s => s.options[s.selectedIndex].text") == "km"
        # 2. 16.09 typed in km, then the unit switched to mi and back to km: stays 16.09 km (it showed "10 mi")
        num.fill("16.09")
        num.press("Tab")
        p.eventually("() => window.alex.state.ws.profile.run.race_results[0].distance_km === 16.09")
        p.page.wait_for_timeout(700)
        assert num.input_value() == "16.09" and unit.evaluate("s => s.options[s.selectedIndex].text") == "km"
        unit.select_option(label="mi")                                   # 16.09 mi = 25.894 km
        p.eventually("() => window.alex.state.ws.profile.run.race_results[0].distance_km === 25.894")
        p.page.wait_for_timeout(700)
        assert unit.evaluate("s => s.options[s.selectedIndex].text") == "mi" and num.input_value() == "16.09"
        unit.select_option(label="km")
        p.eventually("() => window.alex.state.ws.profile.run.race_results[0].distance_km === 16.09")
        p.page.wait_for_timeout(700)
        assert unit.evaluate("s => s.options[s.selectedIndex].text") == "km" and num.input_value() == "16.09"
        # 3. editing the time of that row does not rebuild its distance either; the other row is untouched
        tm = row.locator("td").nth(1).locator("input")
        tm.fill("1:20:00")
        tm.press("Tab")
        p.eventually("() => window.alex.state.ws.profile.run.race_results[0].time === '1:20:00'")
        p.page.wait_for_timeout(700)
        assert unit.evaluate("s => s.options[s.selectedIndex].text") == "km" and num.input_value() == "16.09"
        assert _stored_race(p) == 16.09 and _stored_race(p, 1) == 5
        # the guess only matters on load: reopening the page reads 16.09 km as 10 mi, 15 km as 15 km (stored values unchanged)
        p.page.reload()
        p.page.wait_for_selector("[data-field='run.race_results']", timeout=15000)
        assert _stored_race(p) == 16.09 and _stored_race(p, 1) == 5
        assert p.errors == [], p.errors
    finally:
        p.close()


@pytest.mark.parametrize("width", [1920, 960])
def test_a_race_on_a_day_that_doesnt_exist_is_shown_on_its_row(browser, server, width):
    """Such a date comes from outside the app: the page opens, and a save says which race it is."""
    path = server.folder / "workspace.json"
    data = json.loads(path.read_text(encoding="utf-8"))
    data["profile"]["run"]["race_results"] = [{"distance_km": 10, "time": "48:00", "date": "2026-10-01"},
                                              {"distance_km": 5, "time": "24:00", "date": "2026-02-30"}]
    path.write_text(json.dumps(data), encoding="utf-8")
    assert server.call("POST", "/api/workspace/reload").status_code == 200
    p = open_page(browser, server, "#/profile", "[data-field='run.race_results']", width=width)
    try:
        p.page.locator("tr[data-race='0'] input[type=date]").fill("2026-10-02")
        row = p.page.locator("tr[data-race='1']")
        expect(row.locator(".field-issues")).to_contain_text("there is no such date as 2026-02-30")
        expect(p.page.locator("tr[data-race='0'] .field-issues")).to_be_empty()
        row.locator("input[type=date]").fill("2026-02-28")
        p.eventually("() => window.alex.state.ws.profile.run.race_results[1].date === '2026-02-28'")
        expect(row.locator(".field-issues")).to_be_empty()
    finally:
        p.close()
