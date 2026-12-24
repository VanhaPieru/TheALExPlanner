// WP18a: the "Changes on Garmin" tab of the Sync screen (#/sync?tab=pull; docs/garmin-and-google.md#changes-on-garmin,
// D-W311).
//
// - No Garmin call on load: *Check Garmin for changes* reads Garmin (POST /api/garmin/pull, a read: it works in a
//   read-only window) for the From / To range (the defaults of D-W302, computed here from the plan's links).
// - One row per run moved or removed on Garmin, with a small choice (Move / Keep, Remove / Keep), the proposed one
//   chosen; *Take all from Garmin* / *Keep all as in my plan*; the weeks whose km change; the information lists
//   (past days, on Garmin twice, on Garmin only), collapsed.
// - *Apply N changes* (POST /api/garmin/pull/apply: backup first, one undoable change "Changes from Garmin (…)"),
//   *Cancel* forgets the check. Words on screen follow D-W166: no "dry run" and no "pull".

import { h, render } from "../components/dom.js";
import { t, fmtDate, fmtDateTime, fmtKm, fmtDuration, isoDate, parseDate } from "../i18n.js";
import * as api from "../api.js";
import { state, typeColor, refreshGarminPending, entryById, workoutById, sportOf, sportInfo } from "../state.js";
import { measuresKm, hmmSeconds, sizeText } from "../sports/index.js";
import { sportMark, wording } from "./sports-common.js";
import { toast } from "../components/dialog.js";
import { typeChip } from "../components/chips.js";
import { slotTag, shortName } from "./day-editor.js";
import { legsLine, calendarLegs } from "./legs.js";

function plusDays(iso, n) {
  const d = parseDate(iso);
  d.setDate(d.getDate() + n);
  return isoDate(d);
}

/** D-W302: from today − 7 days to the later of today + 4 weeks and the last date a live session is on Garmin. */
export function defaultRange(today, calendar) {
  let to = plusDays(today, 28);
  for (const e of calendar || []) {
    const g = e.garmin;
    const d = g && g.workout_id && !e.frozen ? ((g.pushed_snapshot && g.pushed_snapshot.date) || e.date) : null;
    if (d && d > to) to = d;
  }
  return { from: plusDays(today, -7), to };
}

const day = (iso) => (iso ? fmtDate(iso, "day") : "");

/** What an API error means here (the WP12 kinds). */
function errorNotice(e) {
  const kind = e && e.detail && e.detail.garmin;
  if (kind === "login_required") return { kind: "warn", text: e.error, login: true };
  if (kind === "locked") return { kind: "warn", text: e.error };            // the shell asks for the password
  if (kind === "account_mismatch") return { kind: "danger", text: e.error, login: true };
  if (kind === "rate_limited") return { kind: "warn", text: t("sync.login.rate_limited") };
  if (kind === "busy") return { kind: "warn", text: t("sync.pull.busy") };
  if (kind === "stale") return { kind: "warn", text: t("sync.pull.stale"), stale: true };
  return { kind: "danger", text: (e && e.error) || t("errors.unknown") };
}

/** The progress line while Garmin is read: what it's doing now (GET /api/garmin/progress, every second) and the time. */
function progressLine(box, text) {
  const line = h("p", { class: "small", dataset: { role: "progress" } }, "");
  render(box, h("div", null, h("p", { class: "muted", dataset: { role: "working" } }, text), line));
  const started = Date.now();
  const tick = async () => {
    const s = Math.round((Date.now() - started) / 1000);
    const clock = `${Math.floor(s / 60)}:${String(s % 60).padStart(2, "0")}`;
    let p = null;
    try { p = await api.get("/api/garmin/progress"); } catch (e) { e.handled = true; }
    if (!line.isConnected) return;
    const step = p && p.active && p.step ? (p.total ? `${p.done}/${p.total} · ${p.step}` : p.step) : "";
    line.textContent = step ? `${step} · ${clock}` : clock;
  };
  tick();
  const id = setInterval(tick, 1000);
  return () => clearInterval(id);
}

/** The label of a choice of a row: "Move to Thu Dec 3", "Keep on Tue Dec 1", "Remove from the plan", "Keep". */
function choiceLabel(c, action) {
  if (action === "move") return t("sync.pull.do.move", { date: day(c.garmin_date) });
  if (action === "remove") return t("sync.pull.do.remove");
  return c.kind === "moved" ? t("sync.pull.do.keep_on", { date: day(c.date) }) : t("sync.pull.do.keep");
}

/** The notes of a row in plain words (sync.md#changes-on-garmin), and what the chosen action leads to. */
function notesOf(c, action, p) {
  const n = c.notes || {};
  const out = [];
  if (c.kind === "moved") out.push(t(c.matched_by === "workout" ? "sync.pull.note.by_workout" : "sync.pull.note.by_item"));
  if (n.ambiguous) out.push(t(wording("sync.pull.note.ambiguous")));
  if (n.catch_up) out.push(t("sync.pull.note.catch_up", { date: day(c.date), to: day(c.garmin_date) }));
  if (n.final_race) out.push(t("sync.pull.note.final_race"));
  if (n.both_moved) out.push(t("sync.pull.note.both_moved", { date: day(c.pushed_date) }));
  if (n.past_target) out.push(t(wording("sync.pull.note.past_target")));
  if (n.joins && n.joins.length) out.push(t("sync.pull.note.joins", { names: n.joins.join(", ") }));
  if (n.activity) out.push(t(n.activity.state === "kept" ? wording("sync.pull.note.activity_kept") : wording("sync.pull.note.activity_dropped"), { date: day(n.activity.date) }));
  if (n.has_activity && c.kind === "removed") out.push(t(wording("sync.pull.note.has_activity")));
  if (n.pace_change) out.push(t(wording("sync.pull.note.pace_change"), { date: fmtDate(n.pace_change.from, "short") }));
  if (n.changed_here) out.push(t("sync.pull.note.changed_here"));
  if (n.legs_apart) out.push(t("sync.pull.note.legs_apart"));                // WP17 M8
  if (c.legs && action === "remove") {                                       // what goes; a leg never sent stays
    out.push(t("sync.pull.note.legs_go", { count: c.legs.length }));
    const first = entryById(c.entry);
    if (first && calendarLegs.legs(first).length > c.legs.length) out.push(t("sync.pull.note.legs_stay"));
  }
  if (c.kind === "removed" && !c.workout_deleted) out.push(t("sync.pull.note.not_found", { from: fmtDate(p.scanned_from || p.from, "short"), to: fmtDate(p.scanned_to, "short") }));
  if (action === "keep" && n.catch_up) out.push(t("sync.pull.note.keep_catch_up", { date: day(c.garmin_date) }));
  else if (action === "keep" && n.past_target) out.push(t("sync.pull.note.keep_past_target", { date: day(c.date), past: day(c.garmin_date) }));
  else if (action === "keep") out.push(t(c.kind === "moved" ? "sync.pull.note.keep_moved" : c.workout_deleted ? "sync.pull.note.keep_upload" : "sync.pull.note.keep_removed"));
  return out;
}

/** Monday of an ISO date (weeks are Mon-Sun for the totals, like /api/weeks). */
function mondayOf(iso) {
  const d = parseDate(iso);
  d.setDate(d.getDate() - ((d.getDay() + 6) % 7));
  return isoDate(d);
}

/**
 * mountPull(el, {loginDialog(onSuccess)}) -> {unmount()}. `el` is the tab's pane on the Sync screen.
 */
export function mountPull(el, ctx = {}) {
  const today = isoDate(new Date());
  const range = defaultRange(today, state.ws && state.ws.calendar);
  let pull = null;          // the last check (PullResult)
  let choice = {};          // key -> action
  let busy = false;
  let notice = null;        // {kind, text, login, stale}
  let outcome = null;       // the last apply (PullApplyResult)

  const formBox = h("div");
  const resultBox = h("div", { class: "pull-result", "aria-live": "polite" });
  render(el, h("section", { class: "panel pull", dataset: { role: "pull" } },
    h("h2", null, t("sync.pull.title")),
    h("p", { class: "small muted pull-help" }, t(wording("sync.pull.help"))),
    formBox, resultBox));

  const rangeOk = () => range.from && range.to && range.to >= range.from;

  function drawForm() {
    const date = (key, attrs) => h("input", Object.assign({ type: "date", value: range[key], disabled: busy,
      onchange: (ev) => { range[key] = ev.target.value; drawForm(); } }, attrs));
    render(formBox,
      h("div", { class: "row sync-form" },
        h("label", { class: "field" }, h("span", null, t("sync.range.from")), date("from", { max: range.to, dataset: { role: "pull-from" } })),
        h("label", { class: "field" }, h("span", null, t("sync.range.to")), date("to", { min: range.from, dataset: { role: "pull-to" } })),
        h("button", { type: "button", class: "btn primary", dataset: { role: "pull-check" }, disabled: busy || !rangeOk(), onclick: runCheck },
          t("sync.pull.check"))),
      rangeOk() ? null : h("p", { class: "callout warn" }, t("sync.ics.bad_range")));
  }

  async function runCheck() {
    busy = true; notice = null; outcome = null; drawForm();
    const stop = progressLine(resultBox, t("sync.pull.working"));
    try {
      pull = await api.post("/api/garmin/pull", { from: range.from, to: range.to });
      choice = Object.fromEntries(pull.changes.map((c) => [c.key, c.proposed]));
      await readDurations(pull.changes);
      refreshGarminPending();
    } catch (e) {
      e.handled = true; pull = null; notice = errorNotice(e);
    } finally {
      stop();
      busy = false; drawForm(); draw();
    }
  }

  let durations = new Map();          // entry -> seconds, the engine's, for changes of a session without distance
  async function readDurations(changes) {
    durations = new Map();
    if (!changes.some((c) => !c.km)) return;
    try {
      const rows = await api.get("/api/calendar", { query: { resolved: "true" } });
      durations = new Map(rows.filter((r) => r.duration_s).map((r) => [r.id, r.duration_s]));
    } catch (e) { e.handled = true; }
  }

  async function applyPull() {
    if (!pull) return;
    busy = true; notice = null; drawForm(); draw();
    const decisions = pull.changes.map((c) => ({ key: c.key, action: choice[c.key] || "keep" }));
    try {
      outcome = await api.post("/api/garmin/pull/apply", { pull_id: pull.pull_id, decisions });
      pull = null;
      toast(t("sync.pull.applied", { moved: outcome.moved, removed: outcome.removed }), { kind: "ok" });
    } catch (e) {
      e.handled = true; notice = errorNotice(e);
      if (notice.stale) pull = null;
    } finally {
      busy = false; drawForm(); draw();
      refreshGarminPending();
    }
  }

  function cancel() {
    pull = null; notice = null; choice = {};
    draw();
  }

  const applying = () => (pull ? pull.changes.filter((c) => (choice[c.key] || "keep") !== "keep").length : 0);

  // --------------------------------------------------------------------------- the result
  function draw() {
    const parts = [];
    if (notice) {
      parts.push(h("p", { class: ["callout", notice.kind], dataset: { role: "notice" } }, notice.text, " ",
        notice.login && ctx.loginDialog ? h("button", { type: "button", class: "btn small", dataset: { role: "login" },
          onclick: () => ctx.loginDialog(() => { notice = null; draw(); }) }, t("sync.login.button")) : null));
    }
    if (outcome) parts.push(outcomeView(outcome));
    if (pull) parts.push(pullView(pull));
    render(resultBox, ...parts);
  }

  function outcomeView(o) {
    return h("div", { class: "sync-outcome", dataset: { role: "pull-outcome" } },
      h("h3", null, t("sync.pull.done_title")),
      h("p", null, t("sync.pull.done", { moved: o.moved, removed: o.removed, kept: o.kept })),
      o.backup ? h("p", { class: "small muted" }, t("sync.pull.backup", { file: o.backup })) : null,
      h("p", { class: "small" }, t("sync.pull.undo_hint"), " ",
        h("a", { href: "#/sync", dataset: { role: "to-plan-tab" } }, t("sync.pull.to_plan"))));
  }

  function pullView(p) {
    const changes = p.changes || [];
    const c = p.counts || {};
    const n = applying();
    const ro = state.readOnly;
    return h("div", { class: "pull-view", dataset: { role: "pull-result" } },
      h("p", { class: "small muted", dataset: { role: "checked-at" } }, t("sync.pull.checked_at", { time: fmtDateTime(p.checked_at) })),
      p.nothing_found ? h("p", { class: "callout warn", dataset: { role: "nothing-found", reason: p.nothing_found.reason } },
        p.nothing_found.reason === "empty_months"
          ? t(wording("sync.pull.empty_months"), { months: (p.nothing_found.months || []).map((m) => fmtDate(`${m}-01`, "month")).join(", ") })
          : t(wording("sync.pull.nothing_found"), { count: p.nothing_found.count })) : null,
      changes.length ? changesView(p, changes)
        : h("p", { class: "callout ok", dataset: { role: "pull-nothing" } }, t("sync.pull.nothing", { from: fmtDate(p.from, "short"), to: fmtDate(p.to, "short") })),
      changes.length ? weeksView(p) : null,
      infoView(p),
      c.not_on_garmin ? h("p", { class: "small muted", dataset: { role: "not-on-garmin" } }, t(wording("sync.pull.not_on_garmin"), { count: c.not_on_garmin })) : null,
      h("div", { class: "row pull-bar" },
        changes.length ? h("button", { type: "button", class: "btn primary", dataset: { role: "pull-apply" }, disabled: busy || ro || !n, onclick: applyPull },
          n ? t("sync.pull.apply", { count: n }) : t("sync.pull.apply_nothing")) : null,
        h("button", { type: "button", class: "btn", dataset: { role: "pull-cancel" }, disabled: busy, onclick: cancel }, t("common.cancel")),
        ro ? h("span", { class: "small muted" }, t("sync.pull.read_only")) : null));
  }

  function changesView(p, changes) {
    const setAll = (fromGarmin) => {
      for (const ch of changes) choice[ch.key] = fromGarmin ? ch.choices.find((a) => a !== "keep") : "keep";
      draw();
    };
    return h("div", null,
      h("p", { class: "row pull-all" },
        h("button", { type: "button", class: "btn small", dataset: { role: "take-all" }, disabled: busy, onclick: () => setAll(true) }, t("sync.pull.take_all")),
        h("button", { type: "button", class: "btn small", dataset: { role: "keep-all" }, disabled: busy, onclick: () => setAll(false) }, t("sync.pull.keep_all"))),
      h("div", { class: "sync-table-wrap pull-table-wrap" }, h("table", { class: "sync-table pull-table" },
        h("thead", null, h("tr", null,
          h("th", null, t("sync.pull.col.session")), h("th", null, t("sync.pull.col.here")), h("th", null, t("sync.pull.col.garmin")),
          h("th", null, t("sync.pull.col.do")), h("th", null, t("sync.pull.col.notes")))),
        h("tbody", null, changes.map((ch) => rowView(p, ch))))));
  }

  /** A row's sessions: each leg's of a multisport session (one row for the whole, WP17 M8), else its one. */
  const rowSessions = (ch) => (ch.legs || [ch.entry]).map((id) => (id ? entryById(id) : null)).filter(Boolean);
  const sessionMark = (ch) => rowSessions(ch).map((e) => sportMark(e.sport));
  /** The whole as it is in the plan, a leg that was never sent too (a *Remove* row lists only what goes). */
  const wholeSessions = (ch) => {
    const first = entryById(ch.entry);
    const all = first ? calendarLegs.legs(first) : [];
    return all.length ? all : rowSessions(ch);
  };
  /** A change's size: its km, or for a session without distance its duration. A multisport session's legs say theirs. */
  function changeSize(ch) {
    if (ch.legs) return "";
    const e = entryById(ch.entry);
    if (ch.km || !e || measuresKm(sportInfo(sportOf(e)))) return fmtKm(ch.km);
    const seconds = hmmSeconds(e.duration || (workoutById(e.workout) || {}).duration) || durations.get(e.id);
    return seconds ? fmtDuration(seconds) : "";
  }

  function rowView(p, ch) {
    const action = choice[ch.key] || "keep";
    const sel = h("select", { "aria-label": t("sync.pull.col.do"), disabled: busy, dataset: { role: "pull-choice", key: ch.key },
      onchange: (ev) => { choice[ch.key] = ev.target.value; draw(); } },
    ch.choices.map((a) => h("option", { value: a, selected: a === action }, choiceLabel(ch, a))));
    const onGarmin = ch.kind === "moved" ? day(ch.garmin_date)
      : t(ch.workout_deleted ? "sync.pull.removed_with_workout" : "sync.pull.removed");
    return h("tr", { class: `pull-${ch.kind}`, dataset: { entry: ch.entry, kind: ch.kind } },
      h("td", null,
        h("div", { class: "pull-session" }, sessionMark(ch), typeChip({ color: typeColor(ch.type), text: (ch.legs ? ch.name : shortName(ch.name)) || "", km: changeSize(ch) }), " ", slotTag(ch.slot)),
        ch.legs ? h("div", { class: "small muted", dataset: { role: "legs", multisport: "" } }, legsLine(wholeSessions(ch), workoutById, sizeText)) : null,
        ch.plan ? h("div", { class: "small muted" }, ch.plan) : null),
      h("td", null, day(ch.date)),
      h("td", null, h("span", { class: ["tag", ch.kind === "moved" ? "op-update" : "op-delete"] }, t(`sync.pull.kind.${ch.kind}`)), " ", onGarmin),
      h("td", null, sel),
      h("td", { class: "small pull-notes" }, notesOf(ch, action, p).map((x) => h("div", null, x))));
  }

  /** "Week of Nov 30: 42 → 34 km": the weeks a chosen move or remove changes (km now from the server). */
  function weeksView(p) {
    const km = Object.fromEntries((p.weeks || []).map((w) => [w.week_start, w.km]));
    const after = { ...km };
    for (const ch of p.changes) {
      const a = choice[ch.key] || "keep";
      const k = Number(ch.km) || 0;
      if (a === "move") {
        const from = mondayOf(ch.date), to = mondayOf(ch.garmin_date);
        if (from === to) continue;
        after[from] = (after[from] || 0) - k;
        after[to] = (after[to] || 0) + k;
      } else if (a === "remove") {
        const w = mondayOf(ch.date);
        after[w] = (after[w] || 0) - k;
      }
    }
    const lines = Object.keys(after).sort().filter((w) => Math.abs((after[w] || 0) - (km[w] || 0)) > 1e-9)
      .map((w) => h("li", null, t("sync.pull.week_line", { date: fmtDate(w, "short"), before: fmtKm(km[w] || 0), after: fmtKm(Math.max(0, after[w])) })));
    if (!lines.length) return null;
    return h("div", { class: "pull-weeks", dataset: { role: "pull-weeks" } }, h("h4", null, t("sync.pull.weeks")), h("ul", { class: "small" }, lines));
  }

  function infoView(p) {
    const info = p.info || {};
    const list = (key, rows, text, note) => (rows && rows.length ? h("details", { class: "pull-info", dataset: { role: `pull-info-${key}` } },
      h("summary", null, t(`sync.pull.info.${key}`, { count: rows.length })),
      note ? h("p", { class: "small muted" }, note) : null,
      h("ul", { class: "small" }, rows.map((r) => h("li", null, text(r))))) : null);
    return h("div", { class: "pull-infos" },
      list("past", info.past, (r) => (r.kind === "moved"
        ? t("sync.pull.info.past_moved", { date: day(r.date), name: r.name, to: day(r.garmin_date) })
        : t("sync.pull.info.past_removed", { date: day(r.date), name: r.name })), t(wording("sync.pull.info.past_note"))),
      list("twice", info.twice, (r) => t("sync.pull.info.twice_row", { date: day(r.date), name: r.name })),
      list("garmin_only", info.garmin_only, (r) => t("sync.pull.info.garmin_only_row", { date: day(r.date), name: r.name })));
  }

  drawForm();
  draw();
  return { unmount() {} };
}
