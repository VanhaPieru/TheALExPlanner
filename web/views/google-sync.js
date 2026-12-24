// QoL-21 G4: the "Plan → Google calendar" tab of the Sync screen (#/sync?tab=google;
// docs/sync.md#comparing-and-applying, garmin-and-google.md#google-calendar, D-W321, D-W328). Shown only once a Google
// client is set up (Settings → Google calendar).
//
// - Nothing is read or sent on load except the status (no Google call). *Check what will change* reads the calendar
//   (POST /api/google/preview, a read: it works in a read-only window) and lists the events to Add / Change / Move /
//   put back (Edited in Google) / Remove, each with its reason and, for a move or a change, before → after; events not
//   made by the app are only counted. *Update Google calendar* (POST /api/google/apply) does exactly that preview, with
//   the shared progress line. A stop (rate limit, offline, login ended…) still answers 200 and says what was done.
// - The sync.md#life-of-the-calendar states (calendar gone, another Google account, login ended) come back as notices
// with their choices.

import { h, render } from "../components/dom.js";
import { t, fmtDate, fmtDateTime } from "../i18n.js";
import * as api from "../api.js";
import { state } from "../state.js";
import { toast } from "../components/dialog.js";
import { kindOf, errorText, noticeFor, noticeView, createNewCalendar, confirmCreateAgain } from "./google-common.js";
import { wording } from "./sports-common.js";

const KINDS = ["add", "change", "move", "edited", "remove"];
const TAG = { add: "op-create", change: "op-update", move: "op-update", edited: "op-edited", remove: "op-delete" };

/** "Tue Dec 8" / "all day" helpers for the before → after text. */
const day = (iso) => (iso ? fmtDate(iso, "day") : "");
const when = (time) => time || t("google.all_day");

/** The reason of a row in plain words (the codes of google_sync.diff). */
export function reasonText(r) {
  return t(`google.reason.${r.reason}`);
}

/** "Tue Dec 8 → Thu Dec 10", "06:30 → 18:00", "Old title → New title": what a move or a change did (nothing for the rest). */
export function beforeAfter(r) {
  const b = r.before;
  if (!b) return null;
  if (r.reason === "date") return `${day(b.date)} → ${day(r.date)}`;
  if (r.reason === "time") return `${when(b.time)} → ${when(r.time)}`;
  if (r.reason === "title") return `${b.title} → ${r.title}`;
  return null;
}

/**
 * mountGoogleSync(el) -> {unmount()}. `el` is the tab's pane on the Sync screen.
 */
export function mountGoogleSync(el) {
  let st = null;            // GET /api/google/status
  let pv = null;            // the last preview {result, fresh}
  let busy = false;
  let notice = null;        // {kind, text, actions}
  let outcome = null;       // the last apply
  let alive = true;

  const statusBox = h("div", { dataset: { role: "google-status" } });
  const resultBox = h("div", { class: "google-result", "aria-live": "polite" });
  render(el, h("section", { class: "panel google-sync", dataset: { role: "google-sync" } },
    h("h2", null, t("google.sync.title")),
    h("p", { class: "small muted" }, t(wording("google.sync.help"))),
    statusBox, resultBox));

  // --------------------------------------------------------------------------- status
  async function loadStatus() {
    try {
      st = await api.get("/api/google/status");
    } catch (e) {
      e.handled = true;
      st = null;
      if (alive) render(statusBox, h("p", { class: "callout warn" }, errorText(e)));
      return;
    }
    if (alive) drawStatus();
  }

  /** What stops a check: nothing set up for this plan yet (the words say where to go). */
  function blocker() {
    if (!st) return null;
    if (st.athlete_id === null) return t("google.err.athlete");
    if (!st.connected) return t("google.sync.need_connect");
    if (!st.calendar) return t("google.sync.need_calendar");
    return null;
  }

  function drawStatus() {
    const cal = st.calendar;
    const mismatch = st.account_mismatch && cal;
    const block = blocker();
    render(statusBox,
      h("dl", { class: "details" },
        h("dt", null, t("google.status.account")), h("dd", { dataset: { role: "account" } }, st.connected ? (st.account || "—") : t("google.status.not_connected")),
        h("dt", null, t("google.status.calendar")), h("dd", { dataset: { role: "calendar-line" } }, cal ? `“${cal.name}”` : t("google.status.no_calendar")),
        h("dt", null, t("google.status.last_sync")), h("dd", { dataset: { role: "last-sync" } },
          cal && cal.id ? (st.last_sync ? fmtDateTime(st.last_sync) : t("google.status.never")) : "—",
          cal && cal.id && st.out_of_date !== null ? [" ", h("span", { class: ["tag", st.out_of_date ? "op-edited" : "op-create"], dataset: { role: "out-of-date", state: st.out_of_date ? "yes" : "no" } },
            t(st.out_of_date ? "google.status.out_of_date" : "google.status.up_to_date"))] : null)),
      mismatch ? noticeView(noticeFor({ detail: { google: "account_mismatch", calendar_account: cal.account, connected_account: st.account } }, acts), { source: "status" }) : null,
      block && !mismatch ? h("p", { class: "callout warn", dataset: { role: "blocker" } }, block, " ", h("a", { class: "btn small", href: "#/settings", dataset: { role: "to-settings" } }, t("google.open_settings"))) : null,
      h("div", { class: "row sync-form" },
        h("button", { type: "button", class: "btn primary", dataset: { role: "google-check" }, disabled: busy || !!block || !!mismatch, onclick: runPreview },
          t("google.check_button"))),
      h("p", { class: "small muted" }, t("google.sync.no_call")));
  }

  // --------------------------------------------------------------------------- the acts the notices offer
  const acts = {
    connect: null,                                    // connecting lives in Settings (a link is shown instead)
    createAgain: async (name) => {
      if (!(await confirmCreateAgain(name))) return;
      busy = true; notice = null; draw(); drawStatus();
      try {
        const r = await createNewCalendar(name);
        pv = null;
        toast(t("google.calendar.created_again", { name: r.calendar.name }), { kind: "ok" });
        notice = { kind: "ok", text: t("google.calendar.share_again"), actions: [] };
      } catch (e) { e.handled = true; notice = noticeFor(e, acts); } finally {
        busy = false; draw(); loadStatus();
      }
    },
    useNew: null,
  };

  // --------------------------------------------------------------------------- the progress line
  /** What the Google operation is doing now (GET /api/progress, every second, source "google") and the time spent. */
  function working(text) {
    const line = h("p", { class: "small", dataset: { role: "progress" } }, "");
    render(resultBox, h("div", null, h("p", { class: "muted", dataset: { role: "working" } }, text), line));
    const started = Date.now();
    const tick = async () => {
      const s = Math.round((Date.now() - started) / 1000);
      const clock = `${Math.floor(s / 60)}:${String(s % 60).padStart(2, "0")}`;
      let p = null;
      try { p = await api.get("/api/progress"); } catch (e) { e.handled = true; }
      if (!line.isConnected) return;
      const step = p && p.active && p.source === "google" && p.step ? (p.total ? `${p.done}/${p.total} · ${p.step}` : p.step) : "";
      line.textContent = step ? `${step} · ${clock}` : clock;
    };
    tick();
    const id = setInterval(tick, 1000);
    return () => clearInterval(id);
  }

  // --------------------------------------------------------------------------- check, apply
  async function runPreview() {
    busy = true; notice = null; outcome = null; drawStatus();
    const stop = working(t("google.check.working"));
    try {
      pv = { result: await api.post("/api/google/preview", {}), fresh: true };
    } catch (e) {
      e.handled = true; pv = null; notice = noticeFor(e, acts);
    } finally {
      stop();
      busy = false; if (alive) { drawStatus(); draw(); }
    }
  }

  async function apply() {
    const r = pv && pv.result;
    if (!r || busy) return;
    busy = true; notice = null; drawStatus();
    const stop = working(t("google.apply.working"));
    try {
      outcome = await api.post("/api/google/apply", { preview_id: r.preview_id });
      pv = null;
      const c = outcome.counts || {};
      const trouble = outcome.stopped || (outcome.errors && outcome.errors.length);
      toast(trouble ? t("google.apply.stopped_toast") : t("google.applied", { added: c.added || 0, changed: c.changed || 0, removed: c.removed || 0 }),
        { kind: trouble ? "warn" : "ok" });
    } catch (e) {
      e.handled = true; notice = noticeFor(e, acts);
      if (["stale", "calendar_gone", "account_mismatch", "reconnect", "not_connected", "no_calendar"].includes(kindOf(e))) pv = null;
    } finally {
      stop();
      busy = false; if (alive) { drawStatus(); draw(); loadStatus(); }
    }
  }

  function cancel() {
    pv = null; notice = null;
    draw();
  }

  // --------------------------------------------------------------------------- the result
  function draw() {
    if (!alive) return;
    const parts = [];
    if (notice) parts.push(noticeView(notice));
    if (outcome) parts.push(outcomeView(outcome));
    if (pv) parts.push(previewView(pv));
    render(resultBox, ...parts);
  }

  function outcomeView(o) {
    const c = o.counts || {};
    const bad = o.stopped || (o.errors && o.errors.length);
    return h("div", { class: "sync-outcome", dataset: { role: "google-outcome", stopped: o.stopped || "" } },
      h("h3", null, t(bad ? "google.apply.done_with_problems" : "google.apply.done_title")),
      h("p", { dataset: { role: "outcome-counts" } }, t("google.applied", { added: c.added || 0, changed: c.changed || 0, removed: c.removed || 0 })),
      o.stopped ? h("p", { class: "callout warn", dataset: { role: "stopped" } }, t(`google.stopped.${o.stopped}`), " ", o.stopped === "conflict" ? t("google.stopped.check_again") : t("google.stopped.what_was_done")) : null,
      o.errors && o.errors.length ? h("ul", { class: "small sync-errors" }, o.errors.map((x) => h("li", null, x))) : null,
      o.stopped === "reconnect" || o.stopped === "not_connected" || o.stopped === "not_set_up"
        ? h("p", null, h("a", { class: "btn small", href: "#/settings", dataset: { role: "to-settings" } }, t("google.open_settings"))) : null);
  }

  function previewView(d) {
    const r = d.result;
    const c = r.counts || {};
    const stale = !d.fresh;
    const rows = r.rows || [];
    const total = c.total || 0;
    const ro = !!state.readOnly;
    const canRun = !stale && !r.nothing_to_do && !busy && !ro && total > 0;
    const chips = KINDS.filter((k) => c[k]).map((k) => h("span", { class: `tag ${TAG[k]}`, dataset: { role: `chip-${k}` } }, t(`google.count.${k}`, { count: c[k] })));
    const range = r.range && r.range.from
      ? t(r.range.to ? "google.range" : "google.range_open", { from: fmtDate(r.range.from), to: r.range.to ? fmtDate(r.range.to) : "" }) : null;
    return h("div", { class: "sync-dry google-preview", dataset: { role: "google-preview" } },
      h("h3", null, t("google.preview.title")),
      range ? h("p", { class: "small muted", dataset: { role: "range" } }, range) : null,
      r.nothing_to_do
        ? h("p", { class: "callout ok", dataset: { role: "nothing" } }, t("google.preview.nothing"))
        : h("p", { class: "row sync-chips" }, chips),
      r.foreign ? h("p", { class: "small muted", dataset: { role: "foreign" } }, t("google.foreign", { count: r.foreign })) : null,
      rows.length ? h("div", { class: "sync-table-wrap" }, h("table", { class: "sync-table google-table" },
        h("thead", null, h("tr", null, h("th", null, t("google.col.when")), h("th", null, t("google.col.event")), h("th", null, t("google.col.why")))),
        h("tbody", null, KINDS.flatMap((k) => {
          const mine = rows.filter((x) => x.kind === k);
          if (!mine.length) return [];
          return [
            h("tr", { class: "group-row", dataset: { group: k } },
              h("th", { colspan: 3 }, h("span", { class: `tag ${TAG[k]}` }, t(`google.kind.${k}`)), " ", h("span", { class: "small muted" }, t("google.group_count", { count: mine.length })))),
            ...mine.map(rowView),
          ];
        })))) : null,
      h("p", { class: "row pull-bar" },
        h("button", { type: "button", class: "btn primary", dataset: { role: "google-apply" }, disabled: !canRun, onclick: apply },
          total ? t("google.apply", { count: total }) : t("google.apply_nothing")),
        h("button", { type: "button", class: "btn", dataset: { role: "google-cancel" }, disabled: busy, onclick: cancel }, t("common.cancel")),
        h("span", { class: "small muted" }, ro ? t("google.read_only") : stale ? t("google.preview.stale") : (total ? t("google.apply_hint") : ""))));
  }

  function rowView(r) {
    const ba = beforeAfter(r);
    const date = r.what === "week" ? t("google.week_of", { date: fmtDate(r.date, "short") }) : day(r.date);
    return h("tr", { class: `google-${r.kind}`, dataset: { kind: r.kind, what: r.what, key: r.key } },
      h("td", { class: "google-when" }, h("div", null, date), h("div", { class: "small muted" }, r.what === "week" ? t("google.week_note") : when(r.time))),
      h("td", null, r.title),
      h("td", { class: "small google-why" }, h("div", { class: "muted" }, reasonText(r)), ba ? h("div", { dataset: { role: "before-after" } }, ba) : null));
  }

  // --------------------------------------------------------------------------- wiring
  const offWrite = api.on("write", (w) => {
    if (w && w.path === "/api/google/apply") return;       // our own apply (it records last_sync, never the plan)
    if (pv) { pv.fresh = false; draw(); }                   // any other edit: the check must be run again
    loadStatus();
  });
  loadStatus();
  draw();
  return { unmount() { alive = false; offWrite(); } };
}
