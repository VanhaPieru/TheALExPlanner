// QoL-21 G4: Settings → *Google calendar* (docs/sync.md#login, #events, #life-of-the-calendar,
// docs/garmin-and-google.md#google-calendar; D-W328, D-W329).
//
// One short panel. Not set up: one line and *Set up…* (the guided dialog: four steps in Google Cloud, then the downloaded
// client file, POST /api/google/client). Set up, not connected: *Connect to Google* (the consent page opens in a new tab,
// the status is polled for a few minutes). Connected: the account, the calendar (create / rename), how to share it (done
// in Google Calendar's own settings), the weekday start times (settings.event_times, saved through Settings' own save
// chain), *Week notes* / *Session notes*, *Disconnect*, *Remove the calendar from Google…*, *Forget the Google client…*.
// The sync.md#life-of-the-calendar states (the calendar is gone, another Google account, the login ended) show a notice
// with their choices.

import { h, render } from "../components/dom.js";
import { t, enumLabel, fmtDateTime } from "../i18n.js";
import * as api from "../api.js";
import { state } from "../state.js";
import { openDialog, confirmDialog, toast } from "../components/dialog.js";
import { normTime } from "./day-editor.js";
import { WEEKDAYS, LINKS, DEFAULT_CALENDAR_NAME, extLink, errorText, noticeFor, noticeView, openConsent, createNewCalendar, confirmCreateAgain } from "./google-common.js";
import { wording } from "./sports-common.js";

const POLL_MS = 2000;
const POLL_FOR_MS = 5 * 60 * 1000;      // the server keeps a login for 10 minutes (sync.md#login)

// --------------------------------------------------------------------------- the guided setup
/** Four short numbered steps in Google Cloud, then the downloaded client file (picked, or its text pasted).
 * `onDone()` runs once the app has kept the client. Resolves to true when it did. */
export function openSetupDialog(onDone) {
  const message = h("p", { class: "callout danger", dataset: { role: "setup-message" }, hidden: true });
  const file = h("input", { type: "file", accept: ".json,application/json", id: "google-client-file", dataset: { role: "client-file" } });
  const paste = h("textarea", { rows: 5, id: "google-client-text", dataset: { role: "client-text" }, spellcheck: false,
    "aria-label": t("google.setup.paste_label") });
  let dlg;
  async function send(text) {
    message.hidden = true;
    let body;
    try { body = JSON.parse(text); } catch (e) { body = null; }
    if (!body || typeof body !== "object" || Array.isArray(body)) {
      message.textContent = t("google.setup.not_json");
      message.hidden = false;
      return;
    }
    try {
      await api.post("/api/google/client", body, { expectIssues: true });
    } catch (e) {
      e.handled = true;
      message.textContent = errorText(e);
      message.hidden = false;
      return;
    }
    paste.value = "";
    dlg.close(true);
    toast(t("google.setup.saved"), { kind: "ok" });
    if (onDone) onDone();
  }
  file.addEventListener("change", async () => {
    const f = file.files && file.files[0];
    if (!f) return;
    let text = "";
    try { text = await f.text(); } catch (e) { text = ""; }
    file.value = "";
    send(text);
  });
  const step = (n, key, href, linkKey, noteKey) => h("li", { dataset: { step: String(n) } },
    t(key), href ? [" ", extLink(href, t(linkKey), { dataset: { role: `link-${n}` } })] : null,
    noteKey ? h("p", { class: "small muted", dataset: { role: `note-${n}` } }, t(noteKey)) : null);
  dlg = openDialog({
    titleKey: "google.setup.title",
    wide: true,
    body: h("div", { class: "google-setup" },
      h("p", { class: "small muted" }, t("google.setup.intro")),
      h("ol", { class: "google-steps" },
        step(1, "google.setup.s1", LINKS.project, "google.setup.s1_link", "google.setup.s1_note"),
        step(2, "google.setup.s2", LINKS.api, "google.setup.s2_link"),
        step(3, "google.setup.s3", LINKS.consent, "google.setup.s3_link", "google.setup.s3_note"),
        step(4, "google.setup.s4", LINKS.clients, "google.setup.s4_link", "google.setup.s4_note"),
        h("li", { dataset: { step: "5" } }, t("google.setup.s5"),
          h("div", { class: "field google-file" }, h("label", { for: file.id }, t("google.setup.choose")), file),
          h("details", { class: "small" },
            h("summary", null, t("google.setup.paste")),
            paste,
            h("p", null, h("button", { type: "button", class: "btn small", dataset: { role: "client-use-text" }, onclick: () => send(paste.value) }, t("google.setup.use_text")))))),
      message,
      h("p", { class: "small muted" }, t("google.setup.after"))),
    actions: [{ labelKey: "common.cancel", value: false }],
  });
  return dlg.then((v) => v === true);
}

// --------------------------------------------------------------------------- the panel
/**
 * mountGooglePanel(host, {save}) -> {refresh(), update(), unmount()}. `host` is the panel's <section>; `save(mutate)` is Settings' own
 * save chain (one save at a time, issues on their fields), used for settings.event_times.
 */
export function mountGooglePanel(host, { save }) {
  let st = null;              // GET /api/google/status
  let notice = null;          // {kind, text, actions}
  let waiting = null;         // {url, since}: the consent page was opened, the status is polled
  let timer = null;
  let busy = false;
  let justCreated = false;    // the share guide is open right after the calendar was made
  let nameDraft = null;       // the calendar name being typed
  let alive = true;

  const ro = () => !!state.readOnly;
  const stopPolling = () => { if (timer) { clearInterval(timer); timer = null; } waiting = null; };

  let writes = 0;             // bumped by every option change: a status read that started before it is out of date
  async function refresh() {
    const before = writes;
    try {
      const fresh = await api.get("/api/google/status");
      if (before !== writes) return st;
      st = fresh;
    } catch (e) {
      e.handled = true;
      st = null;
      notice = { kind: "danger", text: errorText(e), actions: [] };
    }
    if (alive) redraw();
    return st;
  }

  // A redraw that comes from a save (the workspace was reloaded) waits while a field of this panel has the focus, so
  // tabbing through the time boxes is never interrupted; it is drawn when the focus leaves the panel.
  let pending = false;
  let drawnKey = "";
  // what the panel shows, in one string: a refresh that changes none of it redraws nothing (a redraw replaces the fields,
  // and a click that lands while it happens is lost). The times are compared with what the boxes show now.
  const timeKeys = [...WEEKDAYS, "pm"];
  const stateTimes = () => { const c = (state.ws && state.ws.settings && state.ws.settings.event_times) || {}; return timeKeys.map((k) => c[k] || null); };
  const shownTimes = () => timeKeys.map((k) => { const el = host.querySelector(`[data-role="time-${k}"]`); return el ? (normTime(el.value) || null) : undefined; });
  const timesKey = () => { const shown = shownTimes(); return JSON.stringify(shown.includes(undefined) ? stateTimes() : shown); };
  const keyNow = () => {
    const s = st ? { ...st, out_of_date: undefined } : st;
    return JSON.stringify([s, ro(), !!notice, !!waiting, busy]);
  };
  const changed = () => keyNow() !== drawnKey || JSON.stringify(stateTimes()) !== timesKey();
  const redraw = () => {
    if (!changed()) return;                          // nothing this panel shows has changed: leave the fields alone
    const a = document.activeElement;
    if (a && host.contains(a) && (a.tagName === "INPUT" || a.tagName === "TEXTAREA")) { pending = true; return; }
    pending = false;
    draw();
  };
  host.addEventListener("focusout", () => setTimeout(() => { if (pending && alive && !host.contains(document.activeElement)) { pending = false; draw(); } }, 0));

  const fail = (e) => {
    e.handled = true;
    notice = noticeFor(e, acts);
    if (alive) draw();
  };

  // ----------------------------------------------------------------------- actions
  async function connect(hintAccount) {
    if (busy) return;
    busy = true; notice = null; draw();
    try {
      const r = await api.post("/api/google/connect", hintAccount ? { login_hint: hintAccount } : {});
      waiting = { url: r.auth_url, since: Date.now() };
      openConsent(r.auth_url);
      if (timer) clearInterval(timer);
      timer = setInterval(poll, POLL_MS);
    } catch (e) {
      fail(e);
    } finally {
      busy = false;
      if (alive) draw();
    }
  }

  async function poll() {
    if (!waiting) { stopPolling(); return; }
    if (Date.now() - waiting.since > POLL_FOR_MS) { stopPolling(); draw(); return; }
    let s = null;
    try { s = await api.get("/api/google/status"); } catch (e) { e.handled = true; return; }
    if (!alive || !waiting) return;
    if (s.connected) {
      st = s;
      stopPolling();
      toast(t("google.connected_as", { account: s.account || "" }), { kind: "ok" });
      draw();
    }
  }

  async function disconnect() {
    if (busy) return;
    busy = true; notice = null; draw();
    try {
      const r = await api.post("/api/google/disconnect", {});
      toast(t(r && r.revoked ? "google.disconnected_revoked" : "google.disconnected"), { kind: "ok" });
    } catch (e) { fail(e); } finally { busy = false; await refresh(); }
  }

  async function saveCalendar() {
    if (busy) return;
    const name = (nameDraft ?? (st.calendar ? st.calendar.name : DEFAULT_CALENDAR_NAME)).trim();
    busy = true; notice = null; draw();
    try {
      const r = await api.post("/api/google/calendar", { name: name || DEFAULT_CALENDAR_NAME }, { expectIssues: true });
      nameDraft = null;
      justCreated = !!r.created;
      toast(t(r.created ? "google.calendar.created" : "google.calendar.renamed", { name: r.calendar.name }), { kind: "ok" });
    } catch (e) { fail(e); } finally { busy = false; await refresh(); }
  }

  /** sync.md#life-of-the-calendar: a new calendar (the old one is gone from Google, or belongs to another account). */
  async function createAgain(name, otherAccount) {
    if (busy) return;
    if (otherAccount && !(await confirmDialog({ titleKey: "google.use_new_title", message: t("google.use_new_confirm", { account: otherAccount }), confirmKey: "google.use_new_ok" }))) return;
    if (!otherAccount && !(await confirmCreateAgain(name || (st && st.calendar ? st.calendar.name : "")))) return;
    busy = true; notice = null; draw();
    try {
      const r = await createNewCalendar(name || (st && st.calendar ? st.calendar.name : ""));
      nameDraft = null;
      justCreated = true;
      toast(t("google.calendar.created_again", { name: r.calendar.name }), { kind: "ok" });
    } catch (e) { fail(e); } finally { busy = false; await refresh(); }
  }

  async function removeCalendar() {
    if (!st.calendar) return;
    const name = st.calendar.name;
    if (busy) return;
    // sync.md#life-of-the-calendar (review m6): the confirm names how many events go. Reading them is one Google call;
    // without it (offline, the login ended…) the confirm still asks, without the number.
    let count = null;
    busy = true; draw();
    try {
      const info = await api.get("/api/google/calendar");
      if (info && typeof info.events === "number") count = info.events;
    } catch (e) { e.handled = true; } finally { busy = false; draw(); }
    const message = count === null ? t("google.remove.confirm", { name })
      : count === 0 ? t("google.remove.confirm_empty", { name }) : t("google.remove.confirm_count", { name, count });
    const ok = await confirmDialog({ titleKey: "google.remove.title", message, confirmKey: "google.remove.confirm_button", danger: true });
    if (!ok) return;
    busy = true; notice = null; draw();
    try {
      const r = await api.del("/api/google/calendar");
      toast(t(r && r.already_gone ? "google.remove.already_gone" : "google.remove.done", { name: (r && r.name) || name }), { kind: "ok" });
    } catch (e) { fail(e); } finally { busy = false; await refresh(); }
  }

  async function forgetClient() {
    const ok = await confirmDialog({ titleKey: "google.forget.title", message: t("google.forget.confirm"), confirmKey: "google.forget.confirm_button", danger: true });
    if (!ok) return;
    busy = true; notice = null; stopPolling(); draw();
    try {
      await api.del("/api/google/client");
      toast(t("google.forget.done"), { kind: "ok" });
    } catch (e) { fail(e); } finally { busy = false; await refresh(); }
  }

  async function setOption(key, value, input) {
    writes += 1;
    try {
      st = await api.put("/api/google/options", { [key]: value }, { expectIssues: true });
    } catch (e) {
      e.handled = true;
      input.checked = !value;
      toast(errorText(e), { kind: "error" });
    }
  }

  const acts = {
    connect,
    createAgain: (name) => createAgain(name),
    useNew: (account) => createAgain(st && st.calendar ? st.calendar.name : "", account),
    replaceClient: () => openSetupDialog(refresh),
  };

  // ----------------------------------------------------------------------- the weekday start times (sync.md#events)
  function timesView() {
    const cur = (state.ws && state.ws.settings && state.ws.settings.event_times) || {};
    const keys = [...WEEKDAYS, "pm"];
    const inputs = {};
    /** The times as typed; one that can't be read stays as it is stored. */
    const typedTimes = () => Object.fromEntries(keys.map((k) => [k, normTime(inputs[k].value)]));
    const cells = keys.map((k) => {
      const label = k === "pm" ? t("google.times.pm") : enumLabel("weekday", k);
      const input = h("input", { type: "text", class: "time-input", maxlength: 5, inputmode: "numeric", value: cur[k] || "",
        placeholder: "–", id: `google-time-${k}`, disabled: ro(), dataset: { role: `time-${k}` },
        onchange: () => {
          const n = normTime(input.value);
          input.setCustomValidity(n === undefined ? t("day_editor.start_invalid") : "");
          if (n === undefined) { input.reportValidity(); return; }
          input.value = n || "";
          const typed = typedTimes();
          save((x) => {
            const stored = x.event_times || {};
            x.event_times = Object.fromEntries(keys.map((k) => [k, (typed[k] === undefined ? stored[k] : typed[k]) || null]));
          });
        } });
      inputs[k] = input;
      return h("div", { class: ["field", "time-cell", k === "pm" && "time-pm"] }, h("label", { for: input.id }, label), input);
    });
    return h("div", { class: "google-times", dataset: { role: "times" } },
      h("h3", null, t("google.times.title")),
      h("p", { class: "small muted" }, t("google.times.help")),
      h("div", { class: "row google-time-row" }, cells));
  }

  function optionsView() {
    const box = (role, key, checked, labelKey, helpKey) => {
      const input = h("input", { type: "checkbox", checked, disabled: ro(), dataset: { role }, onchange: (ev) => setOption(key, ev.target.checked, ev.target) });
      return h("div", { class: "sync-option" },
        h("label", { class: "check" }, input, " ", t(labelKey)),
        h("p", { class: "small muted" }, t(helpKey)));
    };
    return h("div", { class: "google-options", dataset: { role: "options" } },
      h("h3", null, t("google.options.title")),
      box("week-notes", "week_notes", st.week_notes !== false, "google.options.week_notes", "google.options.week_notes_help"),
      box("session-notes", "session_notes", !!st.session_notes, "google.options.session_notes", "google.options.session_notes_help"));
  }

  // ----------------------------------------------------------------------- the calendar and its sharing
  function calendarView() {
    const cal = st.calendar;
    const name = h("input", { type: "text", id: "google-calendar-name", maxlength: 200, value: nameDraft ?? (cal ? cal.name : DEFAULT_CALENDAR_NAME),
      disabled: busy || ro(), dataset: { role: "calendar-name" },
      oninput: () => { nameDraft = name.value; go.disabled = !name.value.trim() || (!!cal && name.value.trim() === cal.name) || busy || ro(); },
      onkeydown: (ev) => { if (ev.key === "Enter" && !go.disabled) { ev.preventDefault(); saveCalendar(); } } });
    const go = h("button", { type: "button", class: "btn primary", dataset: { role: cal ? "rename-calendar" : "create-calendar" },
      disabled: busy || ro() || (!!cal && name.value.trim() === cal.name), onclick: saveCalendar }, t(cal ? "google.calendar.rename" : "google.calendar.create"));
    return h("div", { class: "google-calendar", dataset: { role: "calendar" } },
      h("div", { class: "row google-calendar-row" },
        h("div", { class: "field grow" }, h("label", { for: name.id }, t("google.calendar.name")), name), go),
      cal ? null : h("p", { class: "small muted" }, t("google.calendar.create_help")),
      cal ? shareView(cal) : null);
  }

  /** The scope can't change who sees the calendar: it is shared in Google Calendar's own settings (D-W317). */
  function shareView(cal) {
    return h("div", { class: "google-share", dataset: { role: "share" } },
      h("p", { class: "small" }, t("google.share.note")),
      h("details", { open: justCreated, dataset: { role: "share-how" } },
        h("summary", null, t("google.share.how_title")),
        h("p", { class: "small" }, t("google.share.how", { name: cal.name })),
        h("p", { class: "small" }, extLink(LINKS.calendar, t("google.share.open"), { dataset: { role: "open-google-calendar" } }))));
  }

  // ----------------------------------------------------------------------- the whole panel
  function draw() {
    if (!alive) return;
    drawnKey = keyNow();
    const head = h("h2", null, t("google.title"));
    if (!st) { render(host, head, noticeView(notice), notice ? null : h("p", { class: "small muted" }, t("common.loading"))); return; }
    const parts = [head];
    if (!st.client) {
      parts.push(h("p", { class: "small muted" }, t(wording("google.intro"))),
        noticeView(notice),
        h("p", null, h("button", { type: "button", class: "btn primary", dataset: { action: "google-setup" }, disabled: ro(), onclick: () => openSetupDialog(refresh) }, t("google.setup.button"))));
      render(host, ...parts);
      return;
    }
    // set up: the client file is kept on this PC
    const mismatch = !!st.account_mismatch && st.calendar;
    parts.push(noticeView(notice));
    if (mismatch) {
      parts.push(noticeView(noticeFor({ detail: { google: "account_mismatch", calendar_account: st.calendar.account, connected_account: st.account } }, acts), { source: "status" }));
    }
    if (!st.connected) {
      parts.push(
        h("p", { class: "small", dataset: { role: "not-connected" } }, st.calendar
          ? t("google.not_connected_calendar", { name: st.calendar.name, account: st.calendar.account || "" }) : t("google.not_connected")),
        st.store_available === false ? h("p", { class: "callout warn", dataset: { role: "no-store" } }, t("google.err.no_store")) : null,
        st.athlete_id === null ? h("p", { class: "callout warn", dataset: { role: "no-athlete" } }, t("google.err.athlete")) : null,
        h("div", { class: "row" },
          h("button", { type: "button", class: "btn primary", dataset: { action: "google-connect" }, disabled: busy || !!waiting || st.store_available === false || st.athlete_id === null,
            onclick: () => connect(st.calendar && st.calendar.account) }, t(st.calendar ? "google.connect_again" : "google.connect"))),
        waiting ? h("div", { class: "callout", dataset: { role: "waiting" } },
          h("p", null, t("google.waiting")),
          h("p", { class: "small row" }, extLink(waiting.url, t("google.waiting_link"), { dataset: { role: "consent-link" } }),
            h("button", { type: "button", class: "btn small", dataset: { role: "stop-waiting" }, onclick: () => { stopPolling(); draw(); } }, t("google.stop_waiting")))) : null);
    } else {
      parts.push(h("dl", { class: "details google-status", dataset: { role: "google-status" } },
        h("dt", null, t("google.status.account")), h("dd", { dataset: { role: "account" } }, st.account || "—"),
        h("dt", null, t("google.status.calendar")), h("dd", { dataset: { role: "calendar-line" } }, st.calendar ? `“${st.calendar.name}”` : t("google.status.no_calendar")),
        st.calendar ? h("dt", null, t("google.status.last_sync")) : null,
        st.calendar ? h("dd", { dataset: { role: "last-sync" } }, st.last_sync ? fmtDateTime(st.last_sync) : t("google.status.never")) : null),
        calendarView());
    }
    parts.push(timesView(), optionsView());
    // the rarely used actions, last and small
    const links = [];
    if (st.connected) links.push(h("button", { type: "button", class: "btn", dataset: { action: "google-disconnect" }, disabled: busy, onclick: disconnect }, t("google.disconnect")));
    if (st.connected && st.calendar) links.push(h("button", { type: "button", class: "btn danger", dataset: { action: "google-remove-calendar" }, disabled: busy || ro(), onclick: removeCalendar }, t("google.remove.button")));
    parts.push(
      links.length ? h("div", { class: "row google-actions" }, links) : null,
      h("p", { class: "small row google-minor" },
        h("button", { type: "button", class: "btn small", dataset: { action: "google-replace-client" }, disabled: ro(), onclick: () => openSetupDialog(refresh) }, t("google.client.replace")),
        h("button", { type: "button", class: "btn small", dataset: { action: "google-forget-client" }, disabled: busy || ro(), onclick: forgetClient }, t("google.client.forget"))));
    render(host, ...parts.filter(Boolean));
  }

  draw();
  refresh();
  return {
    refresh,
    update() { redraw(); },        // the plan was reloaded (a save): redraw what changed, no request (the status costs the server a plan render)
    unmount() { alive = false; stopPolling(); },
  };
}
