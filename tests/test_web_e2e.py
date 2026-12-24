"""WP5 end-to-end tests of the front end in a real browser (Playwright + Chromium), against the real API on a
throw-away copy of the sample season (never the user's data folder).

Skipped cleanly when Playwright, its Chromium or uvicorn is not installed (Playwright is a test-only dependency,
recorded in requirements-dev.txt, D-W78; uvicorn comes with requirements.txt). To run them:
    pip install --target <folder> playwright uvicorn ;  set PYTHONPATH=<folder>
    set PLAYWRIGHT_BROWSERS_PATH=<folder>\\browsers ;  python -m playwright install chromium --only-shell
Set ALEX_SCREENSHOTS=<folder> to also save a screenshot of every view in light and dark.

What is checked: the shell loads with no request leaving 127.0.0.1 and every view is reachable; an invalid edit
shows its issue next to the right field (both a saved rule issue and a refused 422 request); undo / redo with
Ctrl+Z / Ctrl+Y; a stale write (409) asks to reload; a write while another PC holds the lock (423) shows the
read-only banner with "Take over"; and the shared components' pure helpers (pace parsing, reordering).
"""
import datetime as dt
import inspect
import json
import os
import random
import re
import shutil
import socket
import threading
import time
import warnings
from pathlib import Path

import pytest

sync_api = pytest.importorskip("playwright.sync_api", reason="Playwright is not installed (test-only)")
uvicorn = pytest.importorskip("uvicorn", reason="uvicorn is not installed")
# Playwright's own ceiling for expect(...) is 5 s; the browser tests run twelve at a time on a PC that is doing other
# things, so give every auto-waiting check as long as an action gets. It only matters when something is really wrong.
expect = sync_api.expect
expect.set_options(timeout=20000)

VIEWS = {
    "calendar": ".calendar-box .fc-daygrid-day",
    "workouts/wo_vo2": ".block-list .block",
    "sets/set_vo2_reps": ".preview .name",
    "plans/plan_half_11w": ".planGrid",
    "profile": '[data-field="hr.max"] input',
    "sync": '[data-role="ics-download"]',
    "settings": '[data-field="workspace_name"] input',
}


#: Ports Chromium refuses to navigate to (net::ERR_UNSAFE_PORT), from its restricted-port list; a free port the
#: operating system hands out can be one of them (6697 did, one run in a few hundred).
_CHROME_UNSAFE_PORTS = frozenset((
    1, 7, 9, 11, 13, 15, 17, 19, 20, 21, 22, 23, 25, 37, 42, 43, 53, 69, 77, 79, 87, 95, 101, 102, 103, 104, 109, 110,
    111, 113, 115, 117, 119, 123, 135, 137, 139, 143, 161, 179, 389, 427, 465, 512, 513, 514, 515, 526, 530, 531, 532,
    540, 548, 554, 556, 563, 587, 601, 636, 989, 990, 993, 995, 1719, 1720, 1723, 2049, 3659, 4045, 4190, 5060, 5061,
    6000, 6566, 6665, 6666, 6667, 6668, 6669, 6679, 6697, 10080))


def _free_port():
    while True:
        with socket.socket() as s:
            s.bind(("127.0.0.1", 0))
            port = s.getsockname()[1]
        if port not in _CHROME_UNSAFE_PORTS:
            return port


class Server:
    def __init__(self, folder, cfg, clock=None):
        from alex.api import create_app
        from alex.appstate import AppState
        self.folder = folder
        self.state = AppState(cfg_dir=cfg, rng=random.Random(5), host="PC-E2E", session="s-e2e", clock=clock)
        self.state.open_folder(folder, remember=False)
        self.port = _free_port()
        self.base = f"http://127.0.0.1:{self.port}"
        with warnings.catch_warnings():
            warnings.simplefilter("ignore")
            app = create_app(self.state)
        self.server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=self.port, log_level="warning", access_log=False))
        self.thread = threading.Thread(target=self.server.run, daemon=True)
        self.thread.start()
        end = time.time() + 15
        while not self.server.started and time.time() < end:
            time.sleep(0.05)
        assert self.server.started, "the test server didn't start"

    def stop(self):
        self.server.should_exit = True
        self.thread.join(timeout=10)
        self.state.close()

    def call(self, method, path, body=None, headers=None):
        """A request from outside the page (another tab or tool), with the same JSON shape as the UI."""
        import httpx
        r = httpx.request(method, self.base + path, json=body, headers=headers or {}, timeout=20)
        return r


@pytest.fixture
def server(tmp_path, template_folder):
    folder = tmp_path / "data"
    shutil.copytree(template_folder, folder)
    srv = Server(folder, tmp_path / "cfg")
    yield srv
    srv.stop()


class Page:
    """A page on the app that records console problems and every request that leaves the test server."""

    def __init__(self, browser, server, scheme="light", width=1366, now=None, height=900, timezone=None, locale="en-US"):
        # review 10: English unless a test asks for another language, whatever the machine's own locale is
        self.ctx = browser.new_context(viewport={"width": width, "height": height}, color_scheme=scheme,
                                       **({"timezone_id": timezone} if timezone else {}),
                                       **({"locale": locale} if locale else {}))
        if now:
            self.ctx.clock.set_fixed_time(now)             # the browser's "today" follows the server's fake clock
        self.external, self.errors = [], []
        base = server.base

        def route(r):
            if r.request.url.startswith(base) or r.request.url.startswith("data:"):
                r.continue_()
            else:
                self.external.append(r.request.url)
                r.abort()
        self.ctx.route("**/*", route)
        self.page = self.ctx.new_page()
        self.page.on("pageerror", lambda e: self.errors.append(f"pageerror: {e}"))
        # "Failed to load resource" = an HTTP error the app handles (501 stubs, a 422 preview): not a script error
        self.page.on("console", lambda m: self.errors.append(f"{m.type}: {m.text}")
                     if m.type in ("error", "warning") and "Failed to load resource" not in m.text else None)
        try:
            self.page.goto(base + "/")
            self.page.wait_for_selector("html[data-ready='1']", timeout=20000)
        except BaseException:                       # a page that never got ready: don't leave its context open
            self.ctx.close()
            raise

    def go(self, hash_):
        self.page.evaluate("h => { location.hash = h; }", hash_)

    def js(self, script, arg=None):
        return self.page.evaluate(script, arg)

    def close(self):
        self.ctx.close()

    def keep_toasts(self):
        """Toasts leave after 5 s of the page's own clock; a test that clicks a toast's button (Undo) after a few
        server calls can lose it on a loaded machine. Call this before the action: the toasts of this page then stay
        until they are closed. (Only the timers that remove a toast are held back; nothing else changes.)"""
        self.js("""() => { if (window.__toastsKept) return; window.__toastsKept = true;
            const real = window.setTimeout.bind(window);
            window.setTimeout = (fn, ms, ...rest) =>
                (typeof fn === 'function' && (ms === 5000 || ms === 9000) && String(fn).includes('leaving')) ? 0 : real(fn, ms, ...rest); }""")

    def dom_quiet(self, selector, quiet_ms=400, timeout=20000):
        """Wait until nothing under ``selector`` has changed for ``quiet_ms`` of the page's own clock: a view that
        redraws itself a moment after a save (it re-reads the workspace first) has finished. Measured on the page, so a
        slow machine stretches the wait instead of cutting it short."""
        self.page.evaluate("""([sel, quiet, limit]) => new Promise((resolve, reject) => {
            const root = document.querySelector(sel);
            if (!root) { reject(new Error('no ' + sel)); return; }
            let timer = null;
            const done = () => { obs.disconnect(); clearTimeout(timer); clearTimeout(guard); resolve(true); };
            const arm = () => { clearTimeout(timer); timer = setTimeout(done, quiet); };
            const obs = new MutationObserver(arm);
            obs.observe(root, { subtree: true, childList: true, attributes: true, characterData: true });
            const guard = setTimeout(() => { obs.disconnect(); clearTimeout(timer); reject(new Error('never quiet: ' + sel)); }, limit);
            arm();
        })""", [selector, quiet_ms, timeout])

    def eventually(self, expression, timeout=20000):
        """Wait until a JavaScript expression is true (the page may still be laying out right after an action), and
        fail, with the expression, when it never is. Use it for a condition that has to hold once the page is drawn."""
        try:
            self.page.wait_for_function(expression, timeout=timeout)
        except sync_api.TimeoutError:
            raise AssertionError(f"never true within {timeout} ms: {expression}") from None
        return True

    def no_sideways_scroll(self, timeout=20000):
        """Wait until the page is no wider than its window; fails, with the widths, when it never is."""
        try:
            return self.eventually("document.documentElement.scrollWidth <= document.documentElement.clientWidth + 1", timeout)
        except AssertionError:
            raise AssertionError("sideways scroll: " + str(self.js(
                "[document.documentElement.scrollWidth, document.documentElement.clientWidth]"))) from None


def settled_box(locator, timeout=20000):
    """The element's bounding box once it is shown and its layout has stopped moving (two frames in a row the same).
    ``bounding_box()`` right after an action returns None, or a half-laid-out box, while the page is still drawing."""
    sync_api.expect(locator).to_be_visible(timeout=timeout)
    frames = "() => new Promise((r) => requestAnimationFrame(() => requestAnimationFrame(r)))"
    last = None
    for _ in range(100):
        b = locator.bounding_box()
        if b is not None and b == last:
            return b
        last = b
        locator.page.evaluate(frames)
    raise AssertionError(f"the element's box never settled: {last}")


@pytest.fixture
def page(browser, server):
    p = Page(browser, server)
    yield p
    p.close()


def test_the_page_helper_is_english_by_default(page):
    """Review 10: the browser follows the machine's locale otherwise (French on a French Windows), so English tests
    would break there; a French test passes locale="fr-CA" itself."""
    assert inspect.signature(Page.__init__).parameters["locale"].default == "en-US"
    assert page.page.evaluate("navigator.language") == "en-US"


# ----------------------------------------------------------------------------- loads offline, every view reachable
def test_loads_offline_and_every_view_is_reachable(browser, server):
    shots = os.environ.get("ALEX_SCREENSHOTS")
    for scheme in ("light", "dark"):
        p = Page(browser, server, scheme)
        try:
            nav = p.page.locator(".nav a[data-nav]")
            assert nav.count() == 7
            for view, selector in VIEWS.items():
                p.go(f"#/{view}")
                p.page.wait_for_selector(selector, timeout=15000)
                name = view.split("/")[0]
                expect(p.page.locator(f'.nav a[data-nav="{name}"]')).to_have_attribute("aria-current", "page")
                if shots:
                    p.page.wait_for_timeout(400)
                    p.page.screenshot(path=str(Path(shots) / f"e2e-{name}-{scheme}.png"), full_page=True)
            # clicking the navigation works too (keyboard: the links are plain links)
            p.page.click('.nav a[data-nav="workouts"]')
            p.page.wait_for_selector(".library-list")
            p.page.keyboard.press("Tab")
            assert p.external == [], f"requests left the local server: {p.external}"
            assert p.errors == [], p.errors
            assert p.js("getComputedStyle(document.body).backgroundColor") == ("rgb(17, 21, 27)" if scheme == "dark" else "rgb(246, 247, 249)")
        finally:
            p.close()


def test_calendar_shows_entries_with_type_colours(page, server):
    page.go("#/calendar?date=2026-11-15")
    page.page.wait_for_selector(".fc-event.chip")
    info = page.js("""() => [...document.querySelectorAll('.fc-event.chip')].map(e => ({
        bg: e.style.getPropertyValue('--chip-bg'), text: e.textContent }))""")
    assert info and all(i["bg"].startswith("#") for i in info)
    types = {t["color"].upper() for t in server.call("GET", "/api/types").json()}
    assert {i["bg"].upper() for i in info} <= types
    page.page.locator(".fc-event.chip").first.click()
    page.page.wait_for_selector("dialog.dialog .preview .name")
    page.page.keyboard.press("Escape")
    assert page.js("document.querySelector('dialog[open]') === null")


# ----------------------------------------------------------------------------- issues next to the right field
def test_an_invalid_edit_shows_its_issue_next_to_the_field(page, server):
    page.go("#/profile")
    page.page.wait_for_selector('[data-field="hr.rest"] input')
    assert page.page.locator('[data-field="hr.rest"] .field-issue').count() == 0
    # a value outside the schema's range is refused on write (D-W70): 422 with the issue at the field's path
    refused = page.js("""async () => {
        const p = await window.alex.api.get('/api/profile');
        p.hr.rest = 190;
        try { await window.alex.api.put('/api/profile', p, { expectIssues: true }); return null; }
        catch (e) { return { status: e.status, kind: e.kind, where: e.issues[0].where }; }
    }""")
    assert refused == {"status": 422, "kind": "invalid", "where": {"kind": "profile", "id": None, "field": "hr.rest"}}
    # a deliberately invalid edit that the schema allows: rest HR above max HR (saved, then flagged by validation)
    page.js("""async () => {
        const p = await window.alex.api.get('/api/profile');
        p.hr.rest = 150;
        p.hr.max = 140;
        await window.alex.api.put('/api/profile', p);
    }""")
    issue = page.page.locator('[data-field="hr.rest"] .field-issue', has_text="Rest HR (150) must be below max HR (140)")
    issue.wait_for(timeout=20000)
    assert page.page.locator('[data-field="hr.max"] .field-issue').count() == 0
    expect(page.page.locator('[data-field="hr.rest"] input')).to_have_attribute("aria-invalid", "true")
    badge = page.page.locator("#issues-badge")
    expect(badge).to_be_visible()
    expect(badge).to_have_attribute("class", re.compile("danger"))
    assert int(badge.inner_text()) >= 1
    # the issues panel lists it with "Go to", which lands on the field
    page.go("#/calendar")
    page.page.wait_for_selector(".fc-daygrid-day")
    page.page.click("#issues-btn")
    row = page.page.locator("#issues-panel li", has_text="Rest HR (150)")
    row.locator("a").click()
    page.page.wait_for_selector('[data-field="hr.rest"] .field-issue >> nth=0')
    page.page.wait_for_function("() => document.activeElement && document.activeElement.closest('[data-field]')?.dataset.field === 'hr.rest'", timeout=15000)
    expect(page.page.locator("#issues-panel")).to_be_hidden()


def test_a_refused_request_maps_its_issues_to_the_fields(page):
    """422 from the request model (where.kind "request", field "body.hr.max") lands on data-field "hr.max"."""
    out = page.js("""async () => {
        const { field, showIssues } = await import('/components/fields.js');
        const { hrInput } = await import('/components/inputs.js');
        const form = document.createElement('form');
        form.append(field({ label: 'Max', path: 'hr.max', control: hrInput({ value: 1 }) }),
                    field({ label: 'Rest', path: 'hr.rest', control: hrInput({ value: 1 }) }));
        document.body.append(form);
        const p = await window.alex.api.get('/api/profile');
        p.hr.max = 'abc';
        try { await window.alex.api.put('/api/profile', p, { expectIssues: true }); return 'saved?'; }
        catch (err) {
            const left = showIssues(form, err.issues);
            return { status: err.status, kind: err.kind, left: left.length,
                     max: form.querySelector('[data-field="hr.max"] .field-issue')?.textContent || null,
                     rest: form.querySelector('[data-field="hr.rest"] .field-issue')?.textContent || null };
        }
    }""")
    assert out["status"] == 422 and out["kind"] == "invalid" and out["left"] == 0
    assert out["max"] and out["rest"] is None
    page.page.wait_for_timeout(300)
    assert page.page.locator(".toast.error").count() == 0, "issues the view showed itself are not toasted again"


# ----------------------------------------------------------------------------- undo / redo
def test_undo_and_redo_with_the_keyboard(page, server):
    rest = lambda: server.call("GET", "/api/profile").json()["hr"]["rest"]    # noqa: E731
    before = rest()
    page.js("""async () => { const p = await window.alex.api.get('/api/profile'); p.hr.rest = 55; await window.alex.api.put('/api/profile', p); }""")
    page.page.wait_for_function("() => !document.getElementById('undo-btn').disabled", timeout=20000)
    assert "Edit profile" in page.page.locator("#undo-btn").get_attribute("title")
    expect(page.page.locator("#save-state")).to_have_text("Saved", use_inner_text=True)
    assert rest() == 55
    page.js("document.activeElement && document.activeElement.blur()")     # focus outside a text box
    page.page.keyboard.press("Control+z")
    page.page.wait_for_function("() => !document.getElementById('redo-btn').disabled", timeout=20000)
    assert rest() == before
    page.page.locator(".toast", has_text="Undone: Edit profile").wait_for(timeout=15000)
    page.page.keyboard.press("Control+y")
    page.page.wait_for_function("() => document.getElementById('redo-btn').disabled", timeout=20000)
    assert rest() == 55
    page.page.click("#undo-btn")
    page.page.wait_for_function("() => !document.getElementById('redo-btn').disabled", timeout=20000)
    assert rest() == before


def test_ctrl_z_in_a_text_box_is_left_to_the_browser(page, server):
    page.go("#/workouts")
    page.page.wait_for_selector(".library-search")
    page.page.click(".library-search")
    page.page.keyboard.type("vo")
    page.page.keyboard.press("Control+z")
    page.page.wait_for_timeout(300)
    assert page.page.locator(".toast").count() == 0       # no "Nothing to undo": the shell left it alone


# ----------------------------------------------------------------------------- 409 and 423
def test_a_stale_write_asks_to_reload(page, server):
    # another tab saves: the page's etag is now stale
    s = server.call("GET", "/api/settings").json()
    assert server.call("PUT", "/api/settings", {**s, "workspace_name": "Changed in another tab"}).status_code == 200
    page.js("""() => window.alex.api.get('/api/settings').then(s => window.alex.api.put('/api/settings', {...s, fill_min_km: 2})).catch(() => null)""")
    dlg = page.page.locator("dialog[open]")
    dlg.wait_for(timeout=20000)
    expect(dlg).to_contain_text("Someone else changed the workspace", use_inner_text=True)
    dlg.locator("button", has_text="Reload").click()
    page.page.wait_for_function("(name) => window.alex.state.ws && window.alex.state.ws.settings.workspace_name === name",
                                arg="Changed in another tab", timeout=20000)
    assert page.js("window.alex.api.getEtag()") == server.call("GET", "/api/workspace").json()["etag"]
    assert server.call("GET", "/api/settings").json()["fill_min_km"] != 2      # the stale write was refused


def test_a_lock_held_elsewhere_shows_the_read_only_banner_and_take_over(page, server):
    now = dt.datetime.now().replace(microsecond=0).isoformat()
    lock = {"host": "LAPTOP-X", "user": "someone", "pid": 4242, "session": "other-session", "app_version": "0.0.0",
            "opened_at": now, "heartbeat_at": now}
    (server.folder / "workspace.lock").write_text(json.dumps(lock), encoding="utf-8")
    page.js("""() => window.alex.api.get('/api/settings').then(s => window.alex.api.put('/api/settings', {...s, fill_min_km: 2})).catch(() => null)""")
    bar = page.page.locator('.banner[data-banner="lock"]')
    bar.wait_for(timeout=20000)
    expect(bar).to_contain_text("LAPTOP-X", use_inner_text=True)
    assert page.js("document.documentElement.classList.contains('read-only')")
    expect(page.page.locator("#undo-btn")).to_be_disabled()
    bar.locator("button", has_text="Take over").click()
    page.page.locator("dialog[open] button", has_text="Take over").click()
    bar.wait_for(state="detached", timeout=20000)
    assert not page.js("document.documentElement.classList.contains('read-only')")
    lock_now = json.loads((server.folder / "workspace.lock").read_text(encoding="utf-8"))
    assert lock_now["session"] == "s-e2e"
    page.js("""() => window.alex.api.get('/api/settings').then(s => window.alex.api.put('/api/settings', {...s, fill_min_km: 2}))""")
    assert server.call("GET", "/api/settings").json()["fill_min_km"] == 2


# ----------------------------------------------------------------------------- the shared components' helpers
def test_component_helpers_in_the_browser(page):
    out = page.js("""async () => {
        const inp = await import('/components/inputs.js');
        const bl = await import('/components/block-list.js');
        const ch = await import('/components/chips.js');
        const i18n = await import('/i18n.js');
        const moved = [];
        const list = document.createElement('div');
        for (const id of ['a', 'b', 'c']) {
            const row = document.createElement('div');
            row.className = 'sortable-item'; row.dataset.id = id;
            row.append(bl.dragHandle());
            list.append(row);
        }
        document.body.append(list);
        bl.makeSortable(list, { onMove: (f, t) => moved.push([f, t]) });
        list.querySelectorAll('.handle')[0].dispatchEvent(new KeyboardEvent('keydown', { key: 'ArrowDown', bubbles: true }));
        const pace = inp.paceInput({ value: '425' });
        document.body.append(pace.el);
        pace.input.dispatchEvent(new Event('blur'));
        return {
            parse: ['4:25', '425', '4.25', '4,25', '10:05', '4:65', 'abc'].map(s => inp.parseMmss(s)),
            hours: inp.parseMmss('3:35:10', true), range: inp.parsePaceRange('4:30-4:20'),
            fmt: inp.formatMmss(265), paceValue: pace.get(), paceText: pace.input.value,
            moved, moveItem: bl.moveItem(['a', 'b', 'c'], 0, 2),
            slug: [i18n.slug('% of rep'), i18n.slug('Warm-up'), i18n.slug('Lap button'), i18n.slug('VO2max')],
            enumLabel: i18n.enumLabel('recovery_by', '% of rep'),
            plural: [i18n.t('calendar.week.runs', { count: 1 }), i18n.t('calendar.week.runs', { count: 5 })],
            text: [ch.textOn('#C6EFCE'), ch.textOn('#1F3B70')],
        };
    }""")
    assert out["parse"] == [265, 265, 265, 265, 605, None, None]
    assert out["hours"] == 12910 and out["range"] == {"low": "4:20", "high": "4:30"} and out["fmt"] == "4:25"
    assert out["paceValue"] == "4:25" and out["paceText"] == "4:25"
    assert out["moved"] == [[0, 1]] and out["moveItem"] == ["b", "c", "a"]
    assert out["slug"] == ["pct_of_rep", "warm_up", "lap_button", "vo2max"] and out["enumLabel"] == "% of rep"
    assert out["plural"] == ["1 run", "5 runs"]
    assert out["text"] == ["#1c2430", "#ffffff"]


def test_target_and_set_pickers_show_resolved_values(page):
    out = page.js("""async () => {
        const z = await import('/components/zones.js');
        const sp = await import('/components/set-picker.js');
        const rows = await window.alex.api.get('/api/zones');
        const ws = window.alex.state.ws;
        const tp = z.targetPicker({ rows, value: 'vo2_pace', typeDefault: 'ga_cap' });
        document.body.append(tp.el);
        const vo2 = tp.el.querySelector('.zone-detail').textContent;
        tp.set(null);
        const def = tp.el.querySelector('.zone-detail').textContent;
        tp.set('none');
        const none = tp.el.querySelector('.zone-detail').textContent;
        const picker = sp.setPicker({ sets: ws.sets, value: { set: 'set_vo2_reps', params: { reps: 6, length: 800 } }, path: 'blocks.b3.' });
        document.body.append(picker.el);
        const fields = [picker.el, ...picker.el.querySelectorAll('[data-field]')].map(e => e.dataset.field);
        const custom = sp.setPicker({ sets: ws.sets, value: { set: 'set_v_2x_1000_600_400' } });
        return { vo2, def, none, value: picker.get(), fields, options: tp.input.options.length,
                 customParams: custom.el.querySelectorAll('.params-editor').length, customSummary: custom.el.querySelector('.set-summary').textContent };
    }""")
    assert "5:02–5:14 /km" in out["vo2"] and "profile default" in out["vo2"]
    assert "HR ≤ 162" in out["def"] and "own choice" in out["def"]
    assert "nothing is sent" in out["none"]
    assert out["value"] == {"set": "set_vo2_reps", "params": {"reps": 6, "length": 800}}
    assert "blocks.b3.set" in out["fields"] and "blocks.b3.params.reps" in out["fields"]
    assert out["customParams"] == 0 and "1,000 m" in out["customSummary"]


# ----------------------------------------------------------------------------- Phase 1 fix pack (WP16 review)
def test_two_quick_saves_from_one_tab_never_say_changed_elsewhere(page):
    """D-W77: writes from one window are serialised and each sends the newest etag (the reviewer's reproduction:
    two autosaves fired together answered 409 "stale")."""
    out = page.js("""async () => {
        const api = window.alex.api;
        const s = await api.get('/api/settings');
        const res = await Promise.allSettled([
            api.put('/api/settings', {...s, fill_round_km: 1.0}),
            api.put('/api/settings', {...s, fill_round_km: 1.0, workspace_name: s.workspace_name + ' x'}),
            api.put('/api/settings', {...s, fill_round_km: 1.0, workspace_name: s.workspace_name + ' y'}),
        ]);
        return { res: res.map(o => o.status === 'fulfilled' ? 'ok' : (o.reason.status + ' ' + o.reason.kind)),
                 name: (await api.get('/api/settings')).workspace_name };
    }""")
    assert out["res"] == ["ok", "ok", "ok"] and out["name"].endswith(" y")
    page.page.wait_for_timeout(300)
    assert page.page.locator("dialog[open]").count() == 0                    # no "changed elsewhere" prompt


def test_the_day_view_closes_when_the_page_changes(page):
    page.go("#/calendar?date=2026-11-15")
    page.page.wait_for_selector(".fc-event.chip")
    page.page.locator(".fc-event.chip").nth(3).click()
    page.page.wait_for_selector("dialog[open]")
    page.go("#/workouts")                                                    # a link or a typed hash
    page.page.wait_for_selector(".library-list")
    assert page.page.locator("dialog[open]").count() == 0
    page.go("#/calendar?date=2026-11-15")
    page.page.wait_for_selector(".fc-event.chip")
    page.page.locator(".fc-event.chip").nth(2).click()
    page.page.wait_for_selector("dialog[open]")
    page.page.go_back()                                                       # the browser's Back
    page.page.wait_for_function("() => !document.querySelector('dialog[open]')", timeout=15000)


def test_the_shared_no_nesting_guard(page):
    out = page.js("""async () => {
        const bl = await import('/components/block-list.js');
        const step = { id: 'b1', kind: 'step', type: 'Run', ends: 'Time', time: '1:00' };
        const set = { id: 'b2', kind: 'set', set: 'set_vo2_reps' };
        const rep = (...blocks) => ({ id: 'b3', kind: 'repeat', reps: 2, blocks });
        return [bl.canNest(step, 1), bl.canNest(set, 0), bl.canNest(set, 1), bl.canNest(rep(step), 0),
                bl.canNest(rep(step), 1), bl.canNest(rep(set), 0), bl.nestDepth([rep(rep(step))]), bl.MAX_REPEAT_DEPTH];
    }""")
    assert out == [True, True, False, True, False, False, 2, 1]


# ----------------------------------------------------------------------------- Phase 1 fix pack 2
def test_a_slow_workspace_read_that_lands_after_a_write_cant_bring_back_an_old_etag(page, server):
    """D-W84: the shell re-reads the workspace 60 ms after each write. A read answered by the server before the next
    write but delivered to the page after it used to put the older etag back, and the following write got a false
    "changed elsewhere" 409. Staged without any sleep: the page's fetch holds every GET /api/workspace answer (already
    answered by the server) behind a gate the test releases, in the order that used to break: read 1 (answered after
    write 1) is delivered after write 2 has completed."""
    out = page.js("""async () => {
        const api = window.alex.api, st = window.alex.state;
        const until = async (cond, what) => {                          // wait on a real condition, never on the clock
            for (let i = 0; i < 4000 && !cond(); i++) await new Promise((r) => setTimeout(r, 5));
            if (!cond()) throw new Error('timed out waiting for ' + what);
        };
        const held = [];                                              // GET /api/workspace answers held in the page
        let passThrough = false, delivered = 0;
        const realFetch = window.fetch;
        window.fetch = async (url, init) => {
            const res = await realFetch(url, init);                   // the server has answered: its etag is as of now
            if (passThrough || !String(url).startsWith('/api/workspace') || (init && init.method && init.method !== 'GET')) return res;
            let release;
            const gate = new Promise((r) => { release = r; });
            held.push({ release });
            await gate;                                               // delivered to the page only when the test says so
            delivered += 1;
            return res;
        };
        const s = await api.get('/api/settings');
        const log = [];
        try {
            await api.put('/api/settings', {...s, fill_round_km: 1.0});                      // write 1
            await until(() => held.length >= 1, 'the shell re-reading after write 1');       // read 1: answered, held
            await api.put('/api/settings', {...s, fill_round_km: 1.0, fill_min_km: 2.0});    // write 2 completes
            const etag2 = api.getEtag();
            held[0].release();                                                               // read 1 lands after write 2
            await until(() => delivered >= 1, 'read 1 delivered');
            await new Promise((r) => setTimeout(r, 0));                                      // its continuation has run
            const lateEtag = api.getEtag();
            await api.put('/api/settings', {...s, fill_round_km: 1.0, fill_min_km: 2.0, progression_stage_km: 4});  // write 3
            log.push('ok');
            log.push(lateEtag === etag2 ? 'etag kept' : 'etag brought back');
        } catch (e) { e.handled = true; log.push(e.status + ' ' + e.kind + ': ' + e.error); }
        passThrough = true;
        held.forEach((h) => h.release());                                                    // every held read lands
        await until(() => st.ws && st.ws.settings.progression_stage_km === 4 && api.getEtag() === st.etag
                          && delivered >= held.length, 'the shell to settle');
        window.fetch = realFetch;
        return { log, etag: api.getEtag(), stateEtag: st.etag, stage: st.ws.settings.progression_stage_km, gen: api.writeGeneration() };
    }""")
    assert out["log"] == ["ok", "etag kept"], out
    assert out["etag"] == out["stateEtag"] == server.call("GET", "/api/workspace").json()["etag"]
    assert out["stage"] == 4 and out["gen"] >= 3                # the shell's document is the latest one too
    assert page.page.locator("dialog[open]").count() == 0


def test_a_frozen_days_chip_keeps_the_type_colour_it_froze_with(page, server):
    """The chip of a frozen day takes its colour from the snapshot's type, like its name and km, not from the library
    workout's type today (D-W69)."""
    cal = server.call("GET", "/api/calendar").json()
    types = {t["key"]: t for t in server.call("GET", "/api/types").json()}
    e = next(x for x in cal if x["frozen"] and (x.get("frozen_snapshot") or {}).get("type") in types)
    was = types[e["frozen_snapshot"]["type"]]["color"].upper()
    wo = server.call("GET", f"/api/workouts/{e['workout']}").json()
    other = next(t for t in types.values() if t["color"].upper() != was and t["key"] != wo["type"])
    wo["type"] = other["key"]                                    # the library retypes the workout afterwards
    assert server.call("PUT", f"/api/workouts/{wo['id']}", wo).status_code == 200
    page.page.reload()
    page.page.wait_for_selector("html[data-ready='1']", timeout=20000)
    page.go(f"#/calendar?date={e['date']}")
    chip = page.page.locator(f".fc-daygrid-day[data-date='{e['date']}'] .fc-event.chip.frozen").first
    chip.wait_for()
    assert page.js("el => el.style.getPropertyValue('--chip-bg')", chip.element_handle()).upper() == was
    assert was != other["color"].upper()
