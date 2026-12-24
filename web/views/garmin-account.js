// WP19b: the "Garmin account" tab of the Sync screen (docs/garmin-and-google.md#garmin-account-tools, D-W216…D-W225).
//
// - No Garmin call on page load: the table shows the library cache (GET /api/garmin/library); reading Garmin
//   is the "Read my Garmin account" button (POST /api/garmin/library/refresh).
// - Presets build the query; the selection is an explicit list of ids. "Select all filtered" asks the server
//   for every id of the filter (GET /api/garmin/library/ids), so it never depends on what is drawn; it, shift-click
//   ranges and invert never tick a Garmin-managed workout: those are listed only once "Show Garmin-managed workouts"
//   is on (or the source filter asks for them), ticked one by one, and go to the delete preview as
//   `include_garmin_managed`.
// - Delete and restore are a preview ("What will change on Garmin", D-W166: never "dry run" on screen) and a button
//   that says what it does ("Delete 23 workouts", "Restore 5 workouts"); over 10 deletes the typed phrase must match
//   exactly. While Garmin works, the progress line polls GET /api/garmin/progress like the Plan → Garmin tab.

import { h, render, debounce } from "../components/dom.js";
import { t, fmtDateTime, fmtNumber, fmtKm, fmtPace, paceUnitLabel, isoDate, parseDate, language } from "../i18n.js";
import * as api from "../api.js";
import { openDialog, toast } from "../components/dialog.js";

const PRESETS = ["alex", "unscheduled", "created_before", "unused_since", "name", "source", "everything"];
const SOURCES = ["alex", "other", "garmin_managed"];
const COLS = [                      // [key, sort (server name) or null]
  ["name", "name"], ["source", null], ["created", "created"], ["last", "last_scheduled"], ["next", "next_scheduled"],
  ["backup", null], ["linked", null]];
const RESCHEDULE = ["future", "all", "none"];
const STEP_CLASS = { warmup: "wu", interval: "int", recovery: "rec", rest: "rec", cooldown: "cd", other: "int" };
const MANAGED = "garmin_managed";

function plusDays(iso, n) {
  const d = parseDate(iso);
  d.setDate(d.getDate() + n);
  return isoDate(d);
}

/** "Nov 18, 2026" (no weekday: the table has many dates). */
function day(iso) {
  if (!iso) return "";
  return new Intl.DateTimeFormat(language(), { year: "numeric", month: "short", day: "numeric" }).format(parseDate(iso));
}

const baseName = (path) => String(path || "").split(/[\\/]/).pop();

function mmss(sec) {
  const s = Math.round(Number(sec) || 0);
  const hh = Math.floor(s / 3600);
  const mm = Math.floor((s % 3600) / 60);
  const ss = String(s % 60).padStart(2, "0");
  return hh ? `${hh}:${String(mm).padStart(2, "0")}:${ss}` : `${mm}:${ss}`;
}

const exerciseKey = (x) => `${x.category}|${x.key || ""}`;

/** A normalised step (NormStep, as push snapshots store them) in words: "Interval · 800 m · 3:40–3:50 /km", or for a step
 *  with an exercise (its name from ``names``) "Split squat · 10 reps · 20 kg". */
function stepParts(s, names) {
  const exercise = s.exercise ? names.get(exerciseKey(s.exercise)) || s.exercise.key || s.exercise.category : null;
  const parts = [exercise || t(`garmin_account.step.${STEP_CLASS[s.step_type] ? s.step_type : "other"}`)];
  if (s.end === "reps" && s.end_value != null) parts.push(t("done.reps", { count: s.end_value }));
  else if (s.end === "distance" && s.end_value != null) {
    parts.push(s.end_value >= 1000 ? fmtKm(s.end_value / 1000, 2)
      : t("garmin_account.step.metres", { value: fmtNumber(s.end_value, 0) }));
  } else if (s.end === "time" && s.end_value != null) parts.push(mmss(s.end_value));
  else if (s.end === "lap") parts.push(t("garmin_account.step.lap"));
  else parts.push(t("garmin_account.step.open"));
  const tg = s.target || {};
  if (tg.type === "pace" && tg.low != null) {
    const v = tg.high != null && tg.high !== tg.low ? `${fmtPace(tg.low)}–${fmtPace(tg.high)}` : fmtPace(tg.low);
    parts.push(`${v} ${paceUnitLabel()}`);
  } else if (tg.type === "hr" && tg.low != null) {
    parts.push(`${tg.high != null && tg.high !== tg.low ? `${tg.low}–${tg.high}` : tg.low} ${t("common.bpm")}`);
  }
  if (s.weight_kg) parts.push(`${fmtNumber(s.weight_kg, s.weight_kg % 1 ? 1 : 0)} kg`);
  return parts;
}

function stepsView(steps, names = new Map()) {
  return h("ol", { class: "steps ga-steps" }, (steps || []).map((s) => s.kind === "repeat"
    ? h("li", { class: "rep" },
      h("div", { class: "step-line" }, h("span", { class: "step-text" },
        t(s.skip_last ? "garmin_account.step.repeat_skip_last" : "garmin_account.step.repeat", { count: s.count || 0 }))),
      stepsView(s.steps || [], names))
    : h("li", { class: STEP_CLASS[s.step_type] || "" },
      h("div", { class: "step-line" }, h("span", { class: "step-text" }, stepParts(s, names).join(" · "))),
      s.note ? h("div", { class: "small muted step-notes" }, s.note) : null)));
}

const sourceTag = (source) => h("span", { class: ["tag", `src-${source}`], dataset: { source } },
  t(`garmin_account.source.${source}`));

/** What an API error means here (the WP12 kinds, D-W216): login, busy, 429, a stale preview, no data folder. */
function errorNotice(e) {
  const d = (e && e.detail) || {};
  if (d.setup === "data_folder") return { kind: "warn", text: e.error || t("garmin_account.no_folder") };
  if (d.garmin === "login_required") return { kind: "warn", text: e.error || t("garmin_account.login_needed"), login: true };
  if (d.garmin === "rate_limited") return { kind: "warn", text: t("sync.login.rate_limited") };
  if (d.garmin === "busy") return { kind: "warn", text: e.error || t("garmin_account.busy") };
  if (d.garmin === "stale") return { kind: "warn", text: t("garmin_account.stale"), stale: true };
  return { kind: "danger", text: (e && e.error) || t("errors.unknown") };
}

/** A notice line; a login error offers the login dialog, then `again()`. */
function noticeView(n, ctx, again) {
  return h("p", { class: ["callout", n.kind], dataset: { role: "notice" } }, n.text, " ",
    n.login && ctx.loginDialog ? h("button", { type: "button", class: "btn small", dataset: { role: "login" },
      onclick: () => ctx.loginDialog(() => again()) }, t("sync.login.button")) : null);
}

/** The progress line while Garmin works: what it's doing now (GET /api/garmin/progress, every second) and the time. */
function progressLine(box, text) {
  const line = h("p", { class: "small", dataset: { role: "progress" } }, "");
  render(box, h("div", { class: "ga-working" }, h("p", { class: "muted", dataset: { role: "working" } }, text), line));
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

/** After a delete or a restore: the workouts not done and the errors, each its own list under its own heading. */
function resultLists(notDone, notDoneKey, role, errors) {
  const errs = errors || [];
  return [
    notDone.length ? h("div", { class: "ga-result-list", dataset: { role } },
      h("h4", null, t(notDoneKey, { count: notDone.length })),
      h("ul", { class: "small" }, notDone.map((x) => h("li", null, x)))) : null,
    errs.length ? h("div", { class: "ga-result-list", dataset: { role: "errors" } },
      h("h4", null, t("garmin_account.result.errors", { count: errs.length })),
      h("ul", { class: "small sync-errors" }, errs.map((x) => h("li", null, x)))) : null];
}

/** A dialog that can't be closed while `isBusy()` (a Garmin run must finish: the close button hides, Esc is ignored). */
function guardedDialog(o, isBusy) {
  const dlg = openDialog(o);
  dlg.dialog.addEventListener("cancel", (ev) => {
    if (isBusy()) { ev.preventDefault(); ev.stopImmediatePropagation(); }
  }, { capture: true });
  dlg.setBusy = (on) => {
    const x = dlg.dialog.querySelector("header .close");
    if (x) x.hidden = !!on;
  };
  return dlg;
}

/**
 * mountAccount(el, {loginDialog(onSuccess)}) -> {unmount()}. `el` is the tab's pane on the Sync screen.
 */
export function mountAccount(el, ctx = {}) {
  const today = isoDate(new Date());
  const f = { preset: "everything", created_before: plusDays(today, -365), unused_since: plusDays(today, -182), q: "", source: "alex" };
  let sort = "name";
  let desc = false;
  let pageNo = 1;
  let pg = null;              // GET /api/garmin/library
  let loaded = false;
  let showManaged = false;
  const range = { from: plusDays(today, -365), to: plusDays(today, 365) };   // the calendar range a refresh reads (D-W217)
  const sel = new Map();      // id -> {id, source, future_scheduled, past_scheduled, linked_sessions}
  let anchor = null;          // the last ticked id (shift-click ranges)
  let busy = false;           // a Garmin operation started here is running
  let notice = null;          // {kind, text, login}
  let outcome = null;         // the last backup / refresh, a line
  let side = null;            // {id, name, data, error, loading}
  let shown = null;           // {key: the filter, ids: Set} the ids of the current filter (all pages)
  let alive = true;

  const topBox = h("div");
  const activityBox = h("div", { class: "ga-activity", "aria-live": "polite" });
  const filterBox = h("div");
  const hintBox = h("div");
  const toolBox = h("div");
  const tableBox = h("div", { class: "ga-table-box" });
  const sideBox = h("aside", { class: "panel ga-side", dataset: { role: "step-preview" }, hidden: true });
  const pagerBox = h("div");
  const barBox = h("div", { class: "ga-bar", dataset: { role: "selection-bar" } });
  const body = h("div", { class: "ga-body" }, h("div", { class: "ga-main" }, tableBox, pagerBox), sideBox);
  render(el, h("div", { class: "ga" },
    h("section", { class: "panel ga-top" }, topBox, activityBox),
    h("section", { class: "panel ga-lib" }, filterBox, hintBox, toolBox, body),
    barBox));

  function setBusy(on) {
    busy = on;
    drawTop(); drawBar();
    if (side) drawSide();
  }

  // --------------------------------------------------------------------------- the top: read, back up, restore
  function drawTop() {
    const head = pg && pg.refreshed_at
      ? t("garmin_account.read_at", { time: fmtDateTime(pg.refreshed_at), from: day(pg.calendar_from), to: day(pg.calendar_to) })
      : t("garmin_account.never_read");
    render(topBox,
      h("div", { class: "row ga-actions" },
        h("button", { type: "button", class: "btn primary", dataset: { role: "refresh" }, disabled: busy || !rangeOk(), onclick: refresh },
          t("garmin_account.refresh")),
        h("span", { class: "ga-range" },
          h("label", null, t("garmin_account.range.from"), " ",
            h("input", { type: "date", value: range.from, max: range.to, disabled: busy, dataset: { role: "range-from" },
              onchange: (ev) => { range.from = ev.target.value; drawTop(); } })),
          " ",
          h("label", null, t("garmin_account.range.to"), " ",
            h("input", { type: "date", value: range.to, min: range.from, disabled: busy, dataset: { role: "range-to" },
              onchange: (ev) => { range.to = ev.target.value; drawTop(); } })),
          rangeOk() ? null : h("span", { class: "small warn-text", dataset: { role: "range-error" } }, " ", t("garmin_account.range.bad"))),
        h("button", { type: "button", class: "btn", dataset: { role: "backup-all" }, disabled: busy, onclick: () => backup("all") },
          t("garmin_account.backup_all")),
        h("button", { type: "button", class: "btn", dataset: { role: "restore" }, disabled: busy, onclick: openRestore },
          t("garmin_account.restore"))),
      h("p", { class: "small muted", dataset: { role: "read-at" } }, head,
        pg && pg.refreshed_at ? ` ${t("garmin_account.counts", { count: pg.cached_total })}` : ""),
      h("p", { class: "small muted" }, t("garmin_account.no_call")));
  }

  function drawActivity() {
    if (busy) return;                     // the progress line is there
    const parts = [];
    if (notice) parts.push(noticeView(notice, ctx, () => { notice = null; drawActivity(); }));
    if (outcome) parts.push(h("p", { class: "callout", dataset: { role: "outcome" } }, outcome));
    render(activityBox, ...parts);
  }

  /** Both dates set, the end not before the start, at most 3 years apart (the server's limit, MAX_RANGE_DAYS). */
  function rangeOk() {
    if (!range.from || !range.to || range.to < range.from) return false;
    return (Date.parse(range.to) - Date.parse(range.from)) / 86400000 <= 3 * 365 + 1;
  }

  async function refresh() {
    if (busy || !rangeOk()) return;
    setBusy(true); notice = null; outcome = null;
    const stop = progressLine(activityBox, t("garmin_account.refresh_working"));
    try {
      const r = await api.post("/api/garmin/library/refresh", { calendar_from: range.from, calendar_to: range.to });
      const src = r.by_source || {};
      outcome = t("garmin_account.refresh_done", { count: r.workouts, items: fmtNumber(r.calendar_items, 0),
        alex: fmtNumber(src.alex || 0, 0), other: fmtNumber(src.other || 0, 0), managed: fmtNumber(src.garmin_managed || 0, 0) });
      sel.clear(); anchor = null; shown = null;
    } catch (e) {
      e.handled = true; notice = errorNotice(e);
    } finally {
      stop();
      if (alive) { setBusy(false); await load(); }
    }
  }

  async function backup(scope) {
    if (busy) return;
    const body = { scope };
    if (scope === "ids") body.ids = [...sel.keys()];
    setBusy(true); notice = null; outcome = null;
    const stop = progressLine(activityBox, t(scope === "ids" ? "garmin_account.backup_working_selected" : "garmin_account.backup_working"));
    try {
      const r = await api.post("/api/garmin/backup", body);
      const c = r.counts || {};
      outcome = t("garmin_account.backup_done", { file: r.file, count: c.workouts || 0, items: fmtNumber(c.calendar_items || 0, 0) });
      toast(t("garmin_account.backup_toast", { file: r.file }), { kind: "ok" });
    } catch (e) {
      e.handled = true; notice = errorNotice(e);
    } finally {
      stop();
      if (alive) { setBusy(false); await load(); }
    }
  }

  // --------------------------------------------------------------------------- presets
  function filterQuery() {
    const q = {};
    if (f.preset === "alex") q.source = "alex";
    else if (f.preset === "unscheduled") q.scheduled = "false";
    else if (f.preset === "created_before" && f.created_before) q.created_before = f.created_before;
    else if (f.preset === "unused_since" && f.unused_since) q.unused_since = f.unused_since;
    else if (f.preset === "name" && f.q.trim()) q.q = f.q.trim();
    else if (f.preset === "source") q.source = f.source;
    if (!showManaged) q.hide_garmin_managed = "true";   // off: Garmin-managed rows are not listed at all
    return q;
  }

  const reloadSoon = debounce(() => { pageNo = 1; load(); }, 250);
  function filterChanged() { pageNo = 1; anchor = null; drawFilters(); load(); }

  function presetInput() {
    if (f.preset === "created_before" || f.preset === "unused_since") {
      return h("label", { class: "ga-filter-input" }, h("span", { class: "sr-only" }, t(`garmin_account.filter.${f.preset}`)),
        h("input", { type: "date", value: f[f.preset], dataset: { role: "filter-date" },
          onchange: (ev) => { f[f.preset] = ev.target.value; pageNo = 1; load(); } }));
    }
    if (f.preset === "name") {
      return h("label", { class: "ga-filter-input" }, h("span", { class: "sr-only" }, t("garmin_account.filter.name")),
        h("input", { type: "search", value: f.q, placeholder: t("garmin_account.filter.name_placeholder"), dataset: { role: "filter-text" },
          oninput: (ev) => { f.q = ev.target.value; reloadSoon(); } }));
    }
    if (f.preset === "source") {
      return h("label", { class: "ga-filter-input" }, h("span", { class: "sr-only" }, t("garmin_account.filter.source")),
        h("select", { dataset: { role: "filter-source" }, onchange: (ev) => { f.source = ev.target.value; pageNo = 1; load(); } },
          SOURCES.map((s) => h("option", { value: s, selected: s === f.source }, t(`garmin_account.source.${s}`)))));
    }
    return null;
  }

  function drawFilters() {
    render(filterBox,
      h("div", { class: "row ga-filters" },
        h("span", { class: "seg ga-presets", role: "radiogroup", "aria-label": t("garmin_account.filter.label") },
          PRESETS.map((p) => {
            const id = `ga-preset-${p}`;
            return h("label", { for: id, dataset: { preset: p } },
              h("input", { type: "radio", name: "ga-preset", id, class: "sr-only", value: p, checked: f.preset === p,
                onchange: () => { f.preset = p; filterChanged(); } }),
              h("span", null, t(`garmin_account.filter.${p}`)));
          })),
        presetInput()));
    drawHint();
  }

  /** "Not scheduled" and "not used since" only see the cache's calendar range: say which
   * (sync.md#account-backup-delete-and-restore). */
  function drawHint() {
    const seeRange = f.preset === "unscheduled" || f.preset === "unused_since";
    render(hintBox, seeRange && pg && pg.calendar_from
      ? h("p", { class: "small muted", dataset: { role: "range-hint" } },
        t("garmin_account.filter.range_hint", { from: day(pg.calendar_from), to: day(pg.calendar_to) }))
      : null);
  }

  // --------------------------------------------------------------------------- the table
  let loadSeq = 0;
  async function load() {
    const mine = ++loadSeq;
    const fq = filterQuery();
    const query = { ...fq, sort, desc: desc ? "true" : undefined, page: pageNo };
    try {
      const res = await api.get("/api/garmin/library", { query });
      if (mine !== loadSeq || !alive) return;
      if (res.pages && pageNo > res.pages) { pageNo = res.pages; load(); return; }
      pg = res;
      await loadShown(fq, mine);
      if (mine !== loadSeq || !alive) return;
    } catch (e) {
      e.handled = true;
      if (mine !== loadSeq || !alive) return;
      pg = null; shown = null;
      notice = errorNotice(e);
    }
    loaded = true;
    drawAll();
  }

  /** The ids of the current filter (every page, Garmin-managed too when they are shown), so the bar can say how
   * many selected workouts the filter hides. One page: its rows; else GET /api/garmin/library/ids (the cache, no
   * Garmin call), once per filter until the cache changes (`shown = null`). */
  async function loadShown(fq, mine) {
    if (!pg || !pg.refreshed_at) { shown = null; return; }
    const key = JSON.stringify(fq);
    if ((pg.pages || 1) <= 1) { shown = { key, ids: new Set(rows().map((r) => r.id)) }; return; }
    if (shown && shown.key === key) return;
    try {
      const res = await api.get("/api/garmin/library/ids", { query: fq });
      if (mine !== loadSeq) return;
      shown = { key, ids: new Set([...(res.ids || []), ...(res.garmin_managed_ids || [])]) };
    } catch (e) {
      e.handled = true;
      if (mine === loadSeq) shown = null;   // the bar then says nothing about hidden ones
    }
  }

  const rows = () => (pg && pg.rows) || [];
  const canTick = (r) => r.source !== MANAGED || showManaged;

  function tick(r, on) {
    if (on) sel.set(r.id, { id: r.id, source: r.source, future_scheduled: r.future_scheduled || 0,
      past_scheduled: r.past_scheduled || 0, linked_sessions: r.linked_sessions || 0 });
    else sel.delete(r.id);
  }

  function onPick(ev, r) {
    const on = ev.target.checked;
    const list = rows();
    const at = list.findIndex((x) => x.id === r.id);
    const from = anchor === null ? -1 : list.findIndex((x) => x.id === anchor);
    if (ev.shiftKey && from >= 0 && at >= 0) {
      const [lo, hi] = from < at ? [from, at] : [at, from];
      // a range never ticks a Garmin-managed workout: only the one clicked, when it can be ticked
      list.slice(lo, hi + 1).forEach((x) => { if (x.source !== MANAGED || (x.id === r.id && canTick(x))) tick(x, on); });
    } else tick(r, on);
    anchor = r.id;
    drawTable(); drawBar();
  }

  function sortBy(key) {
    if (sort === key) desc = !desc;
    else { sort = key; desc = false; }
    pageNo = 1;
    load();
  }

  function drawTable() {
    if (!loaded) { render(tableBox, h("p", { class: "muted" }, t("common.loading"))); return; }
    if (!pg) { render(tableBox); return; }
    if (!pg.refreshed_at) {
      render(tableBox, h("p", { class: "callout", dataset: { role: "empty" } }, t("garmin_account.empty_cache")));
      return;
    }
    const list = rows();
    if (!list.length) { render(tableBox, h("p", { class: "muted", dataset: { role: "empty" } }, t("garmin_account.no_match"))); return; }
    const head = COLS.map(([key, s]) => {
      const label = t(`garmin_account.col.${key}`);
      if (!s) return h("th", { scope: "col", class: `c-${key}` }, label);
      const on = sort === s;
      return h("th", { scope: "col", class: `c-${key}`, "aria-sort": on ? (desc ? "descending" : "ascending") : "none" },
        h("button", { type: "button", class: "ga-sort", dataset: { sort: s }, onclick: () => sortBy(s) },
          label, h("span", { class: "ga-arrow", "aria-hidden": "true" }, on ? (desc ? " ▼" : " ▲") : "")));
    });
    render(tableBox, h("table", { class: "ga-table", dataset: { role: "library" } },
      h("thead", null, h("tr", null, h("th", { scope: "col", class: "c-pick" }, h("span", { class: "sr-only" }, t("garmin_account.col.pick"))), head)),
      h("tbody", null, list.map((r) => {
        const managed = r.source === MANAGED;
        const picked = sel.has(r.id);
        return h("tr", { class: [managed && "managed", picked && "picked"], dataset: { id: String(r.id), source: r.source } },
          h("td", { class: "c-pick" }, h("input", { type: "checkbox", checked: picked, disabled: !canTick(r), dataset: { role: "pick" },
            "aria-label": t("garmin_account.pick", { name: r.name }),
            title: managed && !showManaged ? t("garmin_account.managed_locked") : null,
            onclick: (ev) => onPick(ev, r) })),
          h("td", { class: "c-name" }, h("button", { type: "button", class: "ga-name", dataset: { role: "open" },
            onclick: () => openSide(r) }, r.name || `#${r.id}`)),
          h("td", { class: "c-source" }, sourceTag(r.source)),
          h("td", { class: "c-created" }, day(r.created && r.created.slice(0, 10))),
          h("td", { class: "c-last" }, day(r.last_scheduled)),
          h("td", { class: "c-next" }, day(r.next_scheduled)),
          h("td", { class: "c-backup" }, r.in_backup
            ? h("span", { class: "ga-yes", title: t("garmin_account.in_backup") }, "✓", h("span", { class: "sr-only" }, t("garmin_account.in_backup")))
            : ""),
          h("td", { class: "c-linked" }, r.linked_sessions ? fmtNumber(r.linked_sessions, 0) : ""));
      }))));
  }

  function drawTools() {
    if (!pg || !pg.refreshed_at) { render(toolBox); return; }
    render(toolBox, h("div", { class: "row ga-tools" },
      h("button", { type: "button", class: "btn small", dataset: { role: "select-all" }, disabled: !pg.total, onclick: selectAllFiltered },
        t("garmin_account.select_all", { count: pg.total })),
      h("button", { type: "button", class: "btn small", dataset: { role: "invert" }, disabled: !pg.total, onclick: invert }, t("garmin_account.invert")),
      h("button", { type: "button", class: "btn small", dataset: { role: "clear" }, disabled: !sel.size, onclick: () => { sel.clear(); anchor = null; drawAll(); } },
        t("garmin_account.clear")),
      h("label", { class: "check" }, h("input", { type: "checkbox", checked: showManaged, dataset: { role: "show-managed" },
        onchange: (ev) => {
          showManaged = ev.target.checked;
          if (!showManaged) for (const [id, v] of sel) if (v.source === MANAGED) sel.delete(id);
          pageNo = 1; anchor = null; shown = null;
          load();
        } }), " ", t("garmin_account.show_managed")),
      h("span", { class: "spacer" }),
      h("span", { class: "small muted", dataset: { role: "total" } },
        t("garmin_account.matching", { count: pg.total, all: fmtNumber(pg.cached_total, 0) }))));
  }

  function drawPager() {
    if (!pg || !pg.refreshed_at || (pg.pages || 1) <= 1) { render(pagerBox); return; }
    const go = (n) => { pageNo = n; anchor = null; load(); };
    render(pagerBox, h("div", { class: "row ga-pager" },
      h("button", { type: "button", class: "btn small", dataset: { role: "prev" }, disabled: pg.page <= 1, onclick: () => go(pg.page - 1) }, t("garmin_account.prev")),
      h("span", { class: "small", dataset: { role: "page" } }, t("garmin_account.page", { page: pg.page, pages: pg.pages })),
      h("button", { type: "button", class: "btn small", dataset: { role: "next" }, disabled: pg.page >= pg.pages, onclick: () => go(pg.page + 1) }, t("garmin_account.next"))));
  }

  async function filteredIds() {
    try {
      return await api.get("/api/garmin/library/ids", { query: filterQuery() });
    } catch (e) {
      e.handled = true; notice = errorNotice(e); drawActivity();
      return null;
    }
  }

  async function selectAllFiltered() {
    const res = await filteredIds();
    if (!res || !alive) return;
    res.rows.forEach((r) => tick(r, true));
    if (res.garmin_managed_ids && res.garmin_managed_ids.length) {
      toast(t("garmin_account.managed_left_out", { count: res.garmin_managed_ids.length }), { kind: "info" });
    }
    drawAll();
  }

  async function invert() {
    const res = await filteredIds();
    if (!res || !alive) return;
    res.rows.forEach((r) => tick(r, !sel.has(r.id)));
    anchor = null;
    drawAll();
  }

  // --------------------------------------------------------------------------- the selection bar
  function drawBar() {
    const v = [...sel.values()];
    const fut = v.filter((x) => x.future_scheduled > 0).length;
    const past = v.filter((x) => x.past_scheduled > 0).length;
    const linked = v.filter((x) => x.linked_sessions > 0).length;
    const hidden = shown ? v.filter((x) => !shown.ids.has(x.id)).length : 0;
    const bits = [t("garmin_account.bar.selected", { count: v.length })];
    if (fut) bits.push(t("garmin_account.bar.future", { count: fut }));
    if (past) bits.push(t("garmin_account.bar.past", { count: past }));
    if (linked) bits.push(t("garmin_account.bar.linked", { count: linked }));
    barBox.hidden = !pg || !pg.refreshed_at;
    render(barBox,
      h("span", { dataset: { role: "selection" } }, bits[0],
        hidden ? h("span", { class: "ga-hidden", dataset: { role: "not-shown" }, title: t("garmin_account.bar.not_shown_title") },
          ` ${t("garmin_account.bar.not_shown", { count: hidden })}`) : null,
        bits.length > 1 ? ` · ${bits.slice(1).join(" · ")}` : ""),
      h("span", { class: "row ga-bar-actions" },
        h("button", { type: "button", class: "btn", dataset: { role: "backup-selected" }, disabled: busy || !v.length,
          onclick: () => backup("ids") }, t("garmin_account.backup_selected")),
        h("button", { type: "button", class: "btn danger", dataset: { role: "delete-selected" }, disabled: busy || !v.length,
          onclick: openDelete }, t("garmin_account.delete_selected"))));
  }

  // --------------------------------------------------------------------------- the step preview (side panel)
  // GET /api/garmin/library/{id} never calls Garmin: it answers the steps of a backup (or of this session's memory),
  // or `steps: null` ("not read yet"). Only the panel's "Read from Garmin" button reads Garmin (one POST, a read for
  // the workspace in api.js).
  let sideSeq = 0;
  async function openSide(r) {
    side = { id: r.id, name: r.name };
    drawSide();
    revealSide();
    await fetchSide((id) => api.get(`/api/garmin/library/${id}`));
  }

  async function readSide() {
    if (!side || busy) return;
    await fetchSide((id) => api.post(`/api/garmin/library/${id}/read`, {}));
  }

  async function fetchSide(call) {
    const mine = ++sideSeq;
    Object.assign(side, { loading: true, data: side.data || null, error: null });
    drawSide();
    try {
      const d = await call(side.id);
      if (mine !== sideSeq || !side) return;
      side.data = d;
    } catch (e) {
      e.handled = true;
      if (mine !== sideSeq || !side) return;
      side.error = errorNotice(e);
    }
    side.loading = false;
    if (alive) drawSide();
  }

  /** Below 1100 px the panel sits above the table (CSS): bring it into view when it opens. */
  function revealSide() {
    if (getComputedStyle(sideBox).position === "sticky") return;
    const box = sideBox.getBoundingClientRect();
    if (box.top < 0 || box.top > window.innerHeight - 80) sideBox.scrollIntoView({ block: "start" });
  }

  function drawSide() {
    sideBox.hidden = !side;
    body.classList.toggle("with-side", !!side);
    if (!side) { render(sideBox); return; }
    const d = side.data;
    const notRead = d && d.steps == null;                     // absent or null: not read yet (no Garmin call so far)
    const from = d && !notRead ? (d.from === "backup" ? t("garmin_account.steps_from_backup", { file: d.backup_file || "" })
      : d.from === "garmin" ? t("garmin_account.steps_from_garmin") : "") : "";
    render(sideBox,
      h("div", { class: "ga-side-head" },
        h("h3", { dataset: { role: "step-name" } }, (d && d.name) || side.name || `#${side.id}`),
        h("button", { type: "button", class: "close", "aria-label": t("common.close"), dataset: { role: "close-side" },
          onclick: () => { side = null; sideSeq++; drawSide(); } }, "×")),
      side.loading ? h("p", { class: "muted small" }, t("garmin_account.steps_loading")) : null,
      side.error ? noticeView(side.error, ctx, readSide) : null,
      d ? h("p", { class: "row small ga-side-meta" }, sourceTag(d.source), from ? h("span", { class: "muted" }, from) : null) : null,
      d && d.description ? h("p", { class: "small" }, d.description) : null,
      notRead && !side.loading ? h("div", { class: "ga-not-read", dataset: { role: "steps-not-read" } },
        h("p", { class: "muted" }, t("garmin_account.steps_not_read")),
        h("button", { type: "button", class: "btn small", dataset: { role: "read-steps" }, disabled: busy, onclick: readSide },
          t("garmin_account.steps_read")),
        h("p", { class: "small muted" }, t("garmin_account.steps_read_help"))) : null,
      d && !notRead ? (d.steps.length ? h("div", { class: "preview" }, stepsView(d.steps, new Map((d.exercises || []).map((x) => [exerciseKey(x), x.name])))) : h("p", { class: "muted" }, t("garmin_account.no_steps"))) : null);
  }

  function drawAll() {
    if (!alive) return;
    drawTop(); drawActivity(); drawHint(); drawTools(); drawTable(); drawPager(); drawBar();
  }

  // --------------------------------------------------------------------------- delete (sync.md)
  function openDelete() {
    const v = [...sel.values()];
    const ids = v.filter((x) => x.source !== MANAGED).map((x) => x.id);
    const managed = v.filter((x) => x.source === MANAGED).map((x) => x.id);
    if (!ids.length && !managed.length) return;
    let running = false;
    let changed = false;
    let preview = null;
    const box = h("div", { class: "ga-flow", dataset: { role: "delete-flow" } });
    const foot = h("div", { class: "row ga-foot" });
    const dlg = guardedDialog({ titleKey: "garmin_account.delete.title", body: box, wide: true, actions: [],
      onOpen: (d) => d.querySelector("footer").append(foot) }, () => running);
    const closeBtn = (key = "common.cancel") => h("button", { type: "button", class: "btn", dataset: { action: "close" }, onclick: () => dlg.close(null) }, t(key));
    const setRunning = (on) => { running = on; dlg.setBusy(on); };
    dlg.then(() => { if (alive && changed) afterChange(); });

    async function look() {
      setRunning(true);
      render(foot);
      const stop = progressLine(box, t("garmin_account.delete.reading", { count: ids.length + managed.length }));
      try {
        preview = await api.post("/api/garmin/delete/dry-run", { ids, include_garmin_managed: managed });
        drawPreview();
      } catch (e) {
        e.handled = true;
        failed(errorNotice(e), look);
      } finally {
        stop();
        setRunning(false);
      }
    }

    function failed(n, again) {
      render(box, noticeView(n, ctx, again));
      render(foot, closeBtn("common.close"),
        h("button", { type: "button", class: "btn", dataset: { role: "again" }, onclick: again }, t("garmin_account.look_again")));
    }

    /** The preview; after a refused run: the notice on top (the preview stays valid) and what was typed. */
    function drawPreview(o = {}) {
      const p = preview;
      const delRows = p.rows.filter((r) => r.action === "delete");
      const phrase = p.confirm_phrase;
      const input = phrase ? h("input", { type: "text", id: "ga-confirm-phrase", autocomplete: "off", spellcheck: "false",
        value: o.typed || "", dataset: { role: "confirm-phrase" }, oninput: () => { run.disabled = !ready(); } }) : null;
      const ready = () => !p.nothing_to_do && (!phrase || (input && input.value === phrase));
      const run = h("button", { type: "button", class: "btn danger primary", dataset: { role: "run-delete" }, disabled: true, onclick: execute },
        t("garmin_account.delete.button", { count: p.to_delete }));
      run.disabled = !ready();
      const withCreated = p.rows.some((r) => r.created);           // Garmin's detail may not say: no empty column
      const NUM = ["future", "past", "linked"];
      const cols = ["op", "name", "source", withCreated && "created", ...NUM].filter(Boolean);
      const warn = [];
      if (p.future_scheduled) warn.push(h("li", { dataset: { role: "warn-future" } }, t("garmin_account.delete.future", { count: p.future_scheduled })));
      if (p.past_scheduled) warn.push(h("li", { dataset: { role: "warn-past" } }, t("garmin_account.delete.past", { count: p.past_scheduled })));
      if (p.linked_sessions) warn.push(h("li", { dataset: { role: "warn-linked" } }, t("garmin_account.delete.linked", { count: p.linked_sessions })));
      if (p.garmin_managed_deleted) warn.push(h("li", null, t("garmin_account.delete.managed", { count: p.garmin_managed_deleted })));
      render(box,
        o.notice ? noticeView(o.notice, ctx, () => drawPreview()) : null,
        h("h3", null, t("sync.dry_run.title")),
        h("p", { class: "row sync-chips" },
          p.to_delete ? h("span", { class: "tag op-delete" }, t("garmin_account.delete.chip", { count: p.to_delete })) : null,
          p.skipped ? h("span", { class: "tag" }, t("garmin_account.delete.chip_skip", { count: p.skipped })) : null),
        p.nothing_to_do ? h("p", { class: "callout" }, t("garmin_account.delete.nothing")) : null,
        warn.length ? h("ul", { class: "callout warn ga-warn", dataset: { role: "delete-warnings" } }, warn) : null,
        h("div", { class: "sync-table-wrap" }, h("table", { class: "sync-table ga-preview-table" },
          h("thead", null, h("tr", null, cols.map((k) =>
            h("th", { class: [`c-${k}`, NUM.includes(k) && "num"] }, t(`garmin_account.delete.col.${k}`))))),
          h("tbody", null, p.rows.map((r) => h("tr", { class: `op-${r.action}`, dataset: { action: r.action, id: String(r.id) } },
            h("td", null, h("span", { class: ["tag", r.action === "delete" ? "op-delete" : ""] }, t(`garmin_account.delete.row.${r.action}`))),
            h("td", null, r.name || `#${r.id}`, r.message ? h("div", { class: "small muted" }, r.message) : null),
            h("td", null, sourceTag(r.source)),
            withCreated ? h("td", null, day(r.created && r.created.slice(0, 10))) : null,
            h("td", { class: "num" }, r.future_scheduled ? fmtNumber(r.future_scheduled, 0) : ""),
            h("td", { class: "num" }, r.past_scheduled
              ? h("span", { class: "ga-past", title: t("garmin_account.delete.past_row") }, fmtNumber(r.past_scheduled, 0), " ⚠") : ""),
            h("td", { class: "num" }, r.linked_sessions ? fmtNumber(r.linked_sessions, 0) : "")))))),
        p.lines && p.lines.length ? h("details", { class: "small" }, h("summary", null, t("sync.dry_run.as_text")), h("pre", { class: "sync-lines" }, p.lines.join("\n"))) : null,
        delRows.length ? backupNote(p) : null,
        phrase ? h("div", { class: "field ga-phrase" },
          h("label", { for: "ga-confirm-phrase" }, t("garmin_account.confirm_phrase", { phrase })),
          input,
          o.phraseIssue ? h("p", { class: "field-issue", dataset: { role: "phrase-issue" } }, o.phraseIssue) : null) : null);
      render(foot, closeBtn(), run);
      if (input) input.focus(); else if (!run.disabled) run.focus();
      preview.phraseInput = input;
    }

    /** D-W219 (Nov 20): the before-delete backup. When the newest full backup already holds these workouts unchanged it
     * is copied from that file (no Garmin reads), unless "Read them from Garmin again" is ticked. */
    function backupNote(p) {
      if (!p.covered_by) return h("p", { class: "small callout", dataset: { role: "backup-note" } }, t("garmin_account.delete.backup_note"));
      return h("div", { class: "small callout", dataset: { role: "backup-note" } },
        h("p", null, t("garmin_account.delete.backup_covered", { file: p.covered_by.file, time: fmtDateTime(p.covered_by.created) })),
        h("label", { class: "check" }, h("input", { type: "checkbox", checked: !!p.readAgain, dataset: { role: "read-again" },
          onchange: (ev) => { p.readAgain = ev.target.checked; } }), " ", t("garmin_account.delete.read_again")));
    }

    async function execute() {
      const p = preview;
      const typed = p.phraseInput ? p.phraseInput.value : null;
      if (p.confirm_phrase && typed !== p.confirm_phrase) return;
      setRunning(true);
      render(foot);
      const stop = progressLine(box, t("garmin_account.delete.working", { count: p.to_delete }));
      try {
        const body = { dry_run_id: p.dry_run_id };
        if (p.confirm_phrase) body.confirm_phrase = typed;
        if (p.readAgain) body.read_again = true;
        const res = await api.post("/api/garmin/delete", body);
        changed = true;
        drawResult(res);
        toast(res.errors && res.errors.length ? t("garmin_account.delete.toast_errors", { count: res.done.deleted || 0 })
          : t("garmin_account.delete.toast", { count: res.done.deleted || 0 }), { kind: res.errors && res.errors.length ? "warn" : "ok" });
      } catch (e) {
        e.handled = true;
        if (e.detail && e.detail.confirm_phrase) drawPreview({ phraseIssue: e.error, typed });
        else {
          // nothing was deleted (login, busy, a failed backup: the preview stays valid), or the preview is gone
          const n = errorNotice(e);
          if (n.stale) { preview = null; failed(n, look); } else drawPreview({ notice: n, typed });
        }
      } finally {
        stop();
        setRunning(false);
      }
    }

    function drawResult(res) {
      const names = new Map(preview.rows.map((r) => [r.id, r.name]));
      const done = res.done || {};
      const nd = res.not_deleted || [];
      render(box, h("div", { class: "sync-outcome", dataset: { role: "delete-result" } },
        h("h3", null, res.errors && res.errors.length ? t("sync.done.with_errors", { count: res.errors.length }) : t("garmin_account.delete.done_title")),
        h("p", { dataset: { role: "deleted" } }, [t("sync.done.deleted", { count: done.deleted || 0 }),
          done.unlinked ? t("sync.done.unlinked", { count: done.unlinked }) : null].filter(Boolean).join(" · ")),
        done.unlinked ? h("p", { class: "small muted" }, t("garmin_account.delete.unlinked_help")) : null,
        res.backup_file ? h("p", { class: "callout", dataset: { role: "backup-file" } }, res.copied_from
          ? t("garmin_account.delete.backup_copied", { file: baseName(res.backup_file), from: res.copied_from })
          : t("garmin_account.delete.backup_saved", { file: baseName(res.backup_file) })) : null,
        res.stopped ? h("p", { class: "callout warn" }, t(`garmin_account.stopped.${res.stopped}`)) : null,
        resultLists(nd.map((id) => names.get(id) || `#${id}`), "garmin_account.delete.not_deleted", "not-deleted", res.errors)));
      render(foot, h("button", { type: "button", class: "btn primary", dataset: { action: "close" }, onclick: () => dlg.close(true) }, t("common.close")));
    }

    look();
  }

  /** After a delete or a restore: the cache followed on the server; the selection is gone with the workouts. */
  function afterChange() {
    sel.clear(); anchor = null; shown = null;
    if (side) { side = null; drawSide(); }
    load();
  }

  // --------------------------------------------------------------------------- restore (sync.md)
  function openRestore() {
    let running = false;
    let changed = false;
    const box = h("div", { class: "ga-flow", dataset: { role: "restore-flow" } });
    const foot = h("div", { class: "row ga-foot" });
    const dlg = guardedDialog({ titleKey: "garmin_account.restore_title", body: box, wide: true, actions: [],
      onOpen: (d) => d.querySelector("footer").append(foot) }, () => running);
    const setRunning = (on) => { running = on; dlg.setBusy(on); };
    const closeBtn = (key = "common.cancel") => h("button", { type: "button", class: "btn", dataset: { action: "close" }, onclick: () => dlg.close(null) }, t(key));
    dlg.then(() => { if (alive && changed) afterChange(); });
    let file = null;
    let page = null;                       // the inspected file
    const picked = new Set();
    let reschedule = "future";
    let preview = null;

    function failed(n, again, back) {
      render(box, noticeView(n, ctx, again));
      render(foot, closeBtn("common.close"),
        back ? h("button", { type: "button", class: "btn", dataset: { role: "back" }, onclick: back }, t("garmin_account.back")) : null,
        h("button", { type: "button", class: "btn", dataset: { role: "again" }, onclick: again }, t("garmin_account.look_again")));
    }

    // 1. the backup files
    async function listFiles() {
      render(box, h("p", { class: "muted" }, t("common.loading")));
      render(foot, closeBtn());
      let files;
      try {
        files = await api.get("/api/garmin/backups");
      } catch (e) {
        e.handled = true; failed(errorNotice(e), listFiles); return;
      }
      if (!files.length) { render(box, h("p", { class: "callout", dataset: { role: "no-backups" } }, t("garmin_account.restoring.no_files"))); return; }
      render(box,
        h("p", { class: "small muted" }, t("garmin_account.restoring.pick_file")),
        h("div", { class: "sync-table-wrap" }, h("table", { class: "sync-table ga-files", dataset: { role: "backup-files" } },
          h("thead", null, h("tr", null, ["created", "reason", "workouts", "items", "file", "open"].map((k) =>
            h("th", { class: [`c-${k}`, (k === "workouts" || k === "items") && "num"] }, k === "open" ? h("span", { class: "sr-only" }, t("garmin_account.restoring.col.open")) : t(`garmin_account.restoring.col.${k}`))))),
          h("tbody", null, files.map((b) => h("tr", { dataset: { file: b.file } },
            h("td", null, fmtDateTime(b.created)),
            h("td", null, t(`garmin_account.backup_reason.${b.reason ? b.reason.replace(/ /g, "_") : "auto"}`),
              b.scope && b.scope !== "all" ? h("span", { class: "small muted" }, ` · ${t(`garmin_account.backup_scope.${b.scope}`)}`) : null),
            h("td", { class: "num" }, fmtNumber(b.workouts, 0)),
            h("td", { class: "num" }, fmtNumber(b.calendar_items, 0)),
            h("td", { class: "small muted ga-file" }, b.file),
            h("td", null, h("button", { type: "button", class: "btn small", dataset: { role: "open-backup" },
              onclick: () => inspect(b.file) }, t("garmin_account.restoring.open")))))))));
    }

    // 2. the table from the file
    async function inspect(name) {
      file = name;
      render(box, h("p", { class: "muted" }, t("common.loading")));
      render(foot, closeBtn());
      try {
        page = await api.post("/api/garmin/backups/inspect", { file });
      } catch (e) {
        e.handled = true; failed(errorNotice(e), () => inspect(name), listFiles); return;
      }
      picked.clear();
      drawPick();
    }

    // The presets of the library that apply to a file (sync.md#account-backup-delete-and-restore), on the file's rows,
    // here in the browser: name, source, created before, scheduled on or after (and up to) a day of the file's
    // calendar, everything.
    const RF = { preset: "everything", q: "", source: "alex", created_before: plusDays(today, -365), from: today, to: "" };
    const R_PRESETS = ["name", "source", "created_before", "scheduled", "everything"];
    const pickFilterBox = h("div");
    const pickListBox = h("div");

    function matches(r) {
      if (RF.preset === "name") return !RF.q.trim() || String(r.name || "").toLowerCase().includes(RF.q.trim().toLowerCase());
      if (RF.preset === "source") return r.source === RF.source;
      if (RF.preset === "created_before") return !RF.created_before || (!!r.created && r.created.slice(0, 10) < RF.created_before);
      if (RF.preset === "scheduled") return (r.scheduled || []).some((d) => (!RF.from || d >= RF.from) && (!RF.to || d <= RF.to));
      return true;
    }
    const filtered = () => page.rows.filter(matches);

    function pickInput() {
      if (RF.preset === "created_before") {
        return h("label", { class: "ga-filter-input" }, h("span", { class: "sr-only" }, t("garmin_account.filter.created_before")),
          h("input", { type: "date", value: RF.created_before, dataset: { role: "restore-filter-date" },
            onchange: (ev) => { RF.created_before = ev.target.value; drawPickList(); } }));
      }
      if (RF.preset === "scheduled") {
        return h("span", { class: "row ga-filter-input ga-range" },
          h("label", null, h("span", { class: "sr-only" }, t("garmin_account.restoring.filter.scheduled_from")),
            h("input", { type: "date", value: RF.from, dataset: { role: "restore-filter-from" },
              onchange: (ev) => { RF.from = ev.target.value; drawPickList(); } })),
          h("span", { class: "small muted", "aria-hidden": "true" }, t("garmin_account.restoring.filter.scheduled_until")),
          h("label", null, h("span", { class: "sr-only" }, t("garmin_account.restoring.filter.scheduled_to")),
            h("input", { type: "date", value: RF.to, dataset: { role: "restore-filter-to" },
              onchange: (ev) => { RF.to = ev.target.value; drawPickList(); } })));
      }
      if (RF.preset === "name") {
        return h("label", { class: "ga-filter-input" }, h("span", { class: "sr-only" }, t("garmin_account.filter.name")),
          h("input", { type: "search", value: RF.q, placeholder: t("garmin_account.filter.name_placeholder"), dataset: { role: "restore-filter-text" },
            oninput: (ev) => { RF.q = ev.target.value; drawPickList(); } }));
      }
      if (RF.preset === "source") {
        return h("label", { class: "ga-filter-input" }, h("span", { class: "sr-only" }, t("garmin_account.filter.source")),
          h("select", { dataset: { role: "restore-filter-source" }, onchange: (ev) => { RF.source = ev.target.value; drawPickList(); } },
            SOURCES.map((s) => h("option", { value: s, selected: s === RF.source }, t(`garmin_account.source.${s}`)))));
      }
      return null;
    }

    function drawPickFilters() {
      render(pickFilterBox, h("div", { class: "row ga-filters" },
        h("span", { class: "seg ga-presets", role: "radiogroup", "aria-label": t("garmin_account.filter.label"), dataset: { role: "restore-presets" } },
          R_PRESETS.map((p) => {
            const id = `ga-rpreset-${p}`;
            return h("label", { for: id, dataset: { rpreset: p } },
              h("input", { type: "radio", name: "ga-rpreset", id, class: "sr-only", value: p, checked: RF.preset === p,
                onchange: () => { RF.preset = p; drawPickFilters(); drawPickList(); } }),
              h("span", null, t(p === "scheduled" ? "garmin_account.restoring.filter.scheduled" : `garmin_account.filter.${p}`)));
          })),
        pickInput()));
    }

    function drawPick() {
      render(box,
        h("p", { class: "small", dataset: { role: "restore-file" } }, t("garmin_account.restoring.file_line", {
          file: page.file, created: page.created ? fmtDateTime(page.created) : "—", count: page.total })),
        pickFilterBox, pickListBox,
        h("div", { class: "row ga-resched" }, h("span", { class: "small" }, t("garmin_account.restoring.reschedule")),
          h("span", { class: "seg", role: "radiogroup", "aria-label": t("garmin_account.restoring.reschedule") },
            RESCHEDULE.map((k) => {
              const id = `ga-resched-${k}`;
              return h("label", { for: id, dataset: { reschedule: k } },
                h("input", { type: "radio", name: "ga-resched", id, class: "sr-only", checked: reschedule === k, onchange: () => { reschedule = k; } }),
                h("span", null, t(`garmin_account.restoring.reschedule_${k}`)));
            }))),
        h("p", { class: "small muted" }, t("garmin_account.restoring.reschedule_help")));
      drawPickFilters();
      drawPickList();
    }

    /** The tools, the rows of the filter and the footer: "select all" and "not on Garmin" act on the filtered rows;
     * Garmin-managed rows and rows without steps can't be ticked. */
    function drawPickList() {
      const list = filtered();
      const can = list.filter((r) => r.restorable);
      const missing = can.filter((r) => r.in_account_now === "no");
      const listed = new Set(list.map((r) => r.id));
      const hidden = [...picked].filter((id) => !listed.has(id)).length;
      const redraw = () => drawPickList();
      const why = (r) => t(r.source === MANAGED ? "garmin_account.restoring.why_managed" : "garmin_account.restoring.why_no_steps");
      const nowTag = (r) => h("span", { class: ["tag", r.in_account_now === "no" ? "warn" : r.in_account_now.startsWith("same_") && r.in_account_now !== "same_name_unread" ? "ok" : ""] },
        t(`garmin_account.restoring.now.${r.in_account_now}`));
      const table = h("div", { class: "sync-table-wrap" }, h("table", { class: "sync-table ga-restore-table", dataset: { role: "restore-rows" } },
        h("thead", null, h("tr", null, ["pick", "name", "source", "created", "dates", "now"].map((k) =>
          h("th", { class: `c-${k}` }, k === "pick" ? h("span", { class: "sr-only" }, t("garmin_account.col.pick")) : t(`garmin_account.restoring.col.${k}`))))),
        h("tbody", null, list.map((r) => h("tr", { class: [!r.restorable && "managed"], dataset: { id: String(r.id), restorable: r.restorable ? "1" : "0" } },
          h("td", null, h("input", { type: "checkbox", checked: picked.has(r.id), disabled: !r.restorable, dataset: { role: "restore-pick" },
            "aria-label": t("garmin_account.pick", { name: r.name }), title: r.restorable ? null : why(r),
            onchange: (ev) => { if (ev.target.checked) picked.add(r.id); else picked.delete(r.id); redraw(); } })),
          h("td", null, r.name || `#${r.id}`, r.restorable ? null : h("div", { class: "small muted" }, why(r))),
          h("td", null, sourceTag(r.source)),
          h("td", null, day(r.created && r.created.slice(0, 10))),
          h("td", { class: "small" }, (r.scheduled || []).length
            ? t("garmin_account.restoring.dates", { count: r.scheduled.length, future: fmtNumber(r.future_scheduled, 0) }) : "—"),
          h("td", { class: "small" }, nowTag(r)))))));
      render(pickListBox,
        h("div", { class: "row ga-tools" },
          h("button", { type: "button", class: "btn small", dataset: { role: "restore-all" }, disabled: !can.length,
            onclick: () => { can.forEach((r) => picked.add(r.id)); redraw(); } }, t("garmin_account.restoring.select_all", { count: can.length })),
          h("button", { type: "button", class: "btn small", dataset: { role: "restore-missing" }, disabled: !missing.length,
            onclick: () => { can.forEach((r) => picked.delete(r.id)); missing.forEach((r) => picked.add(r.id)); redraw(); } },
          t("garmin_account.restoring.select_missing")),
          h("button", { type: "button", class: "btn small", dataset: { role: "restore-clear" }, disabled: !picked.size,
            onclick: () => { picked.clear(); redraw(); } }, t("garmin_account.clear")),
          h("span", { class: "spacer" }),
          h("span", { class: "small", dataset: { role: "restore-selection" } }, t("garmin_account.bar.selected", { count: picked.size }),
            hidden ? h("span", { class: "ga-hidden", dataset: { role: "restore-not-shown" }, title: t("garmin_account.bar.not_shown_title") },
              ` ${t("garmin_account.bar.not_shown", { count: hidden })}`) : null),
          h("span", { class: "small muted", dataset: { role: "restore-total" } },
            t("garmin_account.matching", { count: list.length, all: fmtNumber(page.rows.length, 0) }))),
        list.length ? table : h("p", { class: "muted", dataset: { role: "restore-empty" } }, t("garmin_account.no_match")));
      const go = h("button", { type: "button", class: "btn primary", dataset: { role: "restore-preview" }, disabled: !picked.size, onclick: look },
        t("garmin_account.restoring.look", { count: picked.size }));
      render(foot, closeBtn(), h("button", { type: "button", class: "btn", dataset: { role: "back" }, onclick: listFiles }, t("garmin_account.back")), go);
    }

    // 3. what will change on Garmin
    async function look() {
      setRunning(true);
      render(foot);
      const stop = progressLine(box, t("garmin_account.restoring.reading"));
      try {
        preview = await api.post("/api/garmin/restore/dry-run", { file, ids: [...picked], reschedule });
        drawPreview();
      } catch (e) {
        e.handled = true; failed(errorNotice(e), look, drawPick);
      } finally {
        stop();
        setRunning(false);
      }
    }

    function drawPreview(notice2) {
      const p = preview;
      const c = p.counts || {};
      const run = h("button", { type: "button", class: "btn primary", dataset: { role: "run-restore" }, disabled: p.nothing_to_do, onclick: execute },
        c.create || !c.schedule ? t("garmin_account.restoring.button", { count: c.create || 0 })
          : t("garmin_account.restoring.button_days", { count: c.schedule }));
      const order = { create: 0, schedule: 1, keep: 2 };
      // A row may carry a warning (`same_name`: uploaded although Garmin has a workout of that name with other steps);
      // an absent field is no warning.
      const warned = p.rows.filter((r) => r.warning);
      const sameName = warned.filter((r) => r.warning === "same_name").length;
      const otherWarn = warned.filter((r) => r.warning !== "same_name");
      const warnText = (r) => r.message || (r.warning === "same_name" ? t("garmin_account.restoring.warning.same_name") : String(r.warning));
      const showWhy = p.rows.some((r) => r.reason || r.warning);  // no reason on any row: no empty column
      render(box,
        notice2 ? noticeView(notice2, ctx, () => drawPreview()) : null,
        h("h3", null, t("sync.dry_run.title")),
        h("p", { class: "row sync-chips" },
          c.create ? h("span", { class: "tag op-create" }, t("garmin_account.restoring.chip_create", { count: c.create })) : null,
          c.schedule ? h("span", { class: "tag op-schedule" }, t("garmin_account.restoring.chip_schedule", { count: c.schedule })) : null,
          c.skip ? h("span", { class: "tag" }, t("garmin_account.restoring.chip_skip", { count: c.skip })) : null),
        p.nothing_to_do ? h("p", { class: "callout" }, t("garmin_account.restoring.nothing")) : null,
        warned.length ? h("ul", { class: "callout warn ga-warn", dataset: { role: "restore-warnings" } },
          sameName ? h("li", null, t("garmin_account.restoring.warn_same_name", { count: sameName })) : null,
          otherWarn.map((r) => h("li", null, `${r.name || `#${r.workout_id}`}: ${warnText(r)}`))) : null,
        h("div", { class: "sync-table-wrap" }, h("table", { class: "sync-table ga-restore-preview" },
          h("thead", null, h("tr", null, h("th", null, t("sync.col.op")), h("th", null, t("sync.col.date")), h("th", null, t("sync.col.workout")),
            showWhy ? h("th", null, t("sync.col.why")) : null)),
          h("tbody", null, p.rows.slice().sort((a, b) => order[a.op] - order[b.op]).map((r) => h("tr", {
            class: [`op-${r.op}`, r.warning && "ga-warned"], dataset: r.warning ? { op: r.op, warning: r.warning } : { op: r.op } },
            h("td", null, h("span", { class: `tag op-${r.op === "keep" ? "keep" : r.op}` }, t(`garmin_account.restoring.row.${r.op}`))),
            h("td", null, r.date ? day(r.date) : ""),
            h("td", null, r.name || `#${r.workout_id}`),
            showWhy ? h("td", { class: "small" },
              r.reason ? h("span", { class: "muted" }, t(`garmin_account.restoring.reason.${r.reason}`, { id: r.account_id ?? "" })) : null,
              r.warning ? h("div", { class: "ga-row-warn", dataset: { role: "row-warning" } }, "⚠ ", warnText(r)) : null) : null))))),
        p.lines && p.lines.length ? h("details", { class: "small" }, h("summary", null, t("sync.dry_run.as_text")), h("pre", { class: "sync-lines" }, p.lines.join("\n"))) : null,
        h("p", { class: "small muted" }, t("garmin_account.restoring.note")));
      render(foot, closeBtn(), h("button", { type: "button", class: "btn", dataset: { role: "back" }, onclick: drawPick }, t("garmin_account.back")), run);
      if (!run.disabled) run.focus();
    }

    async function execute() {
      setRunning(true);
      render(foot);
      const c = preview.counts || {};
      const stop = progressLine(box, c.create || !c.schedule ? t("garmin_account.restoring.working", { count: c.create || 0 })
        : t("garmin_account.restoring.chip_schedule", { count: c.schedule }));
      try {
        const res = await api.post("/api/garmin/restore", { dry_run_id: preview.dry_run_id });
        changed = true;
        drawResult(res);
        const made = res.done || {};
        toast(made.created || !made.scheduled ? t("garmin_account.restoring.toast", { count: made.created || 0 })
          : t("garmin_account.restoring.done_scheduled", { count: made.scheduled }), { kind: res.errors && res.errors.length ? "warn" : "ok" });
      } catch (e) {
        e.handled = true;
        const n = errorNotice(e);
        if (n.stale) failed(n, look, drawPick); else drawPreview(n);
      } finally {
        stop();
        setRunning(false);
      }
    }

    function drawResult(res) {
      const names = new Map(page.rows.map((r) => [r.id, r.name]));
      const done = res.done || {};
      const nr = res.not_restored || [];
      render(box, h("div", { class: "sync-outcome", dataset: { role: "restore-result" } },
        h("h3", null, res.errors && res.errors.length ? t("sync.done.with_errors", { count: res.errors.length }) : t("garmin_account.restoring.done_title")),
        h("p", { dataset: { role: "restored" } }, [t("garmin_account.restoring.done_created", { count: done.created || 0 }),
          t("garmin_account.restoring.done_scheduled", { count: done.scheduled || 0 })].join(" · ")),
        done.created ? h("p", { class: "small muted" }, t("garmin_account.restoring.done_help")) : null,
        res.stopped ? h("p", { class: "callout warn" }, t(`garmin_account.stopped.${res.stopped}`)) : null,
        resultLists(nr.map((id) => names.get(id) || `#${id}`), "garmin_account.restoring.not_restored", "not-restored", res.errors)));
      render(foot, h("button", { type: "button", class: "btn primary", dataset: { action: "close" }, onclick: () => dlg.close(true) }, t("common.close")));
    }

    listFiles();
  }

  // --------------------------------------------------------------------------- wiring
  drawFilters();
  drawAll();
  load();
  return {
    unmount() { alive = false; reloadSoon.cancel(); },
  };
}
