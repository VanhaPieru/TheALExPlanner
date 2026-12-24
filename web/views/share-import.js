// Import a share file (WP14, D-W202, D-W203, D-W205): one dialog for the Workouts, Sets and Plans headers, Settings and
// the welcome page. Choose or drop a .alex.json (read in the browser), see the preview the server computes (rows with
// a Rename / Replace / Skip choice on each clash, the issues, every assumption, each plan's weeks at your paces), then
// Import: one undoable change, a toast with Undo, and the first imported item opens.
// The browser decides nothing: every decision change asks the server for a new preview (POST /api/exchange/import with
// apply: false, a read); Import sends the same body with apply: true. A file that needs a sport not in use yet (WP17:
// `sports_to_enable`) asks for it with a tick, and Import then sends `enable_sports` too.

import { h, render } from "../components/dom.js";
import { t, fmtKm, fmtDuration, fmtDate, enumLabel, uiLanguage } from "../i18n.js";
import * as api from "../api.js";
import { state, loadWorkspace, refreshChanges, refreshIssues, sportInfo } from "../state.js";
import { openDialog, toast } from "../components/dialog.js";
import { whereUsedText } from "./common.js";
import { sportName } from "./sports-common.js";
import { hasPace } from "../sports/index.js";

const IMPORT = "/api/exchange/import";
const MAX_BYTES = 5 * 1024 * 1024;
export const KIND_ORDER = ["plan", "workout", "set", "exercise", "type", "zone"];
const noun = (kind, count) => t(`share.noun.${kind}`, { count });
const cap = (s) => s.charAt(0).toUpperCase() + s.slice(1);
const rowKey = (r) => `${r.kind}:${r.id}`;
const msgOf = (e) => [e.error, ...(e.issues || []).map((i) => i.message).filter((m) => m && m !== e.error)].filter(Boolean).join(" · ") || t("errors.unknown");

// ----------------------------------------------------------------------------- reading a file
/** Read a chosen or dropped File as a share file's JSON: resolves {data} or {error} (a text to show). */
export function readShareFile(file) {
  return new Promise((resolve) => {
    if (file.size > MAX_BYTES) { resolve({ error: t("share.import.too_big", { name: file.name }) }); return; }
    const reader = new FileReader();
    reader.onerror = () => resolve({ error: t("share.import.read_failed", { name: file.name }) });
    reader.onload = () => {
      try {
        const data = JSON.parse(String(reader.result).replace(/^﻿/, ""));
        if (!data || typeof data !== "object" || Array.isArray(data)) { resolve({ error: t("share.import.not_object", { name: file.name }) }); return; }
        resolve({ data });
      } catch (e) {
        resolve({ error: t("share.import.bad_json", { name: file.name, message: e.message }) });
      }
    };
    reader.readAsText(file);
  });
}

// ----------------------------------------------------------------------------- after an import
/** The route that opens the first imported item, or null (zones and workout types only). */
export function routeOfFirst(first) {
  if (!first) return null;
  const base = { plan: "plans", workout: "workouts", set: "sets" }[first.kind];
  return base ? `#/${base}/${encodeURIComponent(first.id)}` : null;
}

/** The workspace is read again, the toast with Undo is shown and (navigate) the first imported item opens. */
export async function finishImport(res, { navigate = true } = {}) {
  await Promise.all([loadWorkspace(), refreshChanges(), refreshIssues()].map((p) => p.catch(() => {})));
  if (window.alex && window.alex.refreshUndo) window.alex.refreshUndo();
  if (!res || !res.items) { toast(t("share.imported_none"), { kind: "info" }); return; }
  toast(t("share.imported", { count: res.items }), { kind: "ok", action: { labelKey: "undo.undo", onClick: () => window.alex && window.alex.undo() } });
  const to = navigate ? routeOfFirst(res.first) : null;
  if (to) location.hash = to;
}

/**
 * Import a parsed file without the dialog when nothing needs a decision (no clash, no blocking problem): preview, then
 * apply. Otherwise the dialog opens on that file. Resolves to the import result, or null when the user cancelled.
 */
export async function importFile(file, o = {}) {
  let pre;
  try {
    pre = await api.post(IMPORT, { file, decisions: [], apply: false }, { expectIssues: true });
  } catch (e) {
    if (e.kind === "invalid") e.handled = true;
    throw e;
  }
  if (pre.blocking || (pre.sports_to_enable || []).length || (pre.rows || []).some((r) => r.status === "clash")) return openImportDialog({ ...o, file });
  const res = await api.post(IMPORT, { file, decisions: [], apply: true }, { expectIssues: true });
  await finishImport(res, o);
  return res;
}

// ----------------------------------------------------------------------------- the dialog
/** The examples a sport brings (web/sports/ workout.examples), through the import preview: nothing is added without
 *  its Import button. `o` as openImportDialog's. */
export async function importExamples({ file, labelKey }, o = {}) {
  const res = await fetch(file, { cache: "no-store" });
  if (!res.ok) { toast(t("errors.unknown"), { kind: "error" }); return null; }
  return openImportDialog({ ...o, file: await res.json(), title: t(labelKey).replace(/…$/, "") });
}

/**
 * openImportDialog({file (an already parsed share file: the file step is skipped), navigate = true, title})
 * -> Promise of the import result (what the server answered to apply), or null when it was cancelled.
 */
export function openImportDialog(o = {}) {
  const body = h("div", { class: "share-import", dataset: { role: "share-import" } });
  const msgBox = h("div", { role: "alert", dataset: { role: "import-message" } });
  const stage = h("div");
  let file = o.file || null;
  let fileName = "";
  let result = null;
  const decisions = new Map();       // "kind:id" -> {kind, id, action, new_id?}
  let seq = 0;
  let checking = false;
  let applying = false;
  let enable = false;                // the tick "use this sport too"
  const needed = () => (result && result.items && (result.sports_to_enable || []).length ? result.sports_to_enable : []);

  const importBtn = h("button", { type: "button", class: "btn primary", disabled: true, dataset: { action: "import" }, onclick: () => apply() }, t("share.import.button", { count: 0 }));
  const cancelBtn = h("button", { type: "button", class: "btn", dataset: { action: "cancel" }, onclick: () => dlg.close(null) }, t("common.cancel"));
  render(body, msgBox, stage);

  const say = (text, kind = "danger") => render(msgBox, text ? h("p", { class: ["callout", kind] }, text) : null);
  const decisionList = () => [...decisions.values()];

  const drawFooter = () => {
    const blocked = !!(result && result.blocking);
    const items = result ? result.items : 0;
    importBtn.disabled = !result || blocked || !items || checking || applying || state.readOnly || (needed().length > 0 && !enable);
    importBtn.textContent = applying || checking ? t("share.import.checking") : t("share.import.button", { count: items || 0 });
    importBtn.title = state.readOnly ? t("errors.locked") : blocked ? t("share.import.blocked", { count: result.blocking }) : (!items && result ? t("share.import.nothing") : needed().length && !enable ? t("share.sports.needed", { sports: needed().map(sportName).join(", ") }) : "");
  };

  // ------------------------------------------------------------------ step 1: the file
  const drawPicker = () => {
    result = null;
    enable = false;
    const input = h("input", { type: "file", accept: ".json,.alex.json,application/json", hidden: true, dataset: { role: "file-input" },
      onchange: () => { if (input.files && input.files[0]) take(input.files[0]); } });
    const zone = h("div", { class: "share-drop", tabindex: "0", dataset: { role: "drop-zone" },
      onclick: (ev) => { if (ev.target.closest("button")) return; input.click(); },
      onkeydown: (ev) => { if (ev.key === "Enter" || ev.key === " ") { ev.preventDefault(); input.click(); } },
      ondragover: (ev) => { ev.preventDefault(); zone.classList.add("over"); },
      ondragleave: () => zone.classList.remove("over"),
      ondrop: (ev) => {
        ev.preventDefault();
        zone.classList.remove("over");
        const f = ev.dataTransfer && ev.dataTransfer.files && ev.dataTransfer.files[0];
        if (f) take(f);
      } },
    h("p", { class: "share-drop-title" }, t("share.import.drop")),
    h("p", { class: "muted small" }, t("share.import.or")),
    h("p", null, h("button", { type: "button", class: "btn", dataset: { action: "choose-file" }, onclick: () => input.click() }, t("share.import.choose"))),
    h("p", { class: "small muted" }, t("share.import.accepts")),
    input);
    render(stage, zone);
    drawFooter();
  };

  async function take(f) {
    say(null);
    fileName = f.name;
    render(stage, h("p", { class: "muted" }, t("share.import.reading", { name: f.name })));
    const r = await readShareFile(f);
    if (r.error) { say(r.error); drawPicker(); return; }
    file = r.data;
    decisions.clear();
    await preview(true);
  }

  // ------------------------------------------------------------------ the preview (a read), again after every decision
  async function preview(first = false) {
    const mine = ++seq;
    checking = true;
    drawFooter();
    try {
      const r = await api.post(IMPORT, { file, decisions: decisionList(), apply: false }, { expectIssues: true });
      if (mine !== seq) return;
      result = r;
      say(null);
      drawPreview();
    } catch (e) {
      if (mine !== seq) return;
      if (e.kind === "invalid" || e.status === 413) e.handled = true;
      say(msgOf(e));
      if (first || !result) { file = null; drawPicker(); }
    } finally {
      if (mine === seq) { checking = false; drawFooter(); }
    }
  }

  const choose = (row, action, newId) => {
    const d = { kind: row.kind, id: row.id, action };
    if (action === "rename" && newId) d.new_id = newId;
    decisions.set(rowKey(row), d);
    preview();
  };

  // ------------------------------------------------------------------ drawing the preview
  const clashRow = (row) => {
    const name = `share-act-${row.kind}-${row.id}`;
    const action = row.action || "rename";
    const radio = (value) => h("label", { class: "check" },
      h("input", { type: "radio", name, value, checked: action === value, dataset: { choice: value }, onchange: () => choose(row, value, value === "rename" ? row.new_id : null) }),
      " ", t(`share.action.${value}`));
    const newId = h("input", { type: "text", value: row.new_id || "", spellcheck: "false", autocomplete: "off", "aria-label": t("share.action.new_id"), dataset: { role: "new-id" },
      onchange: (ev) => { const v = ev.target.value.trim(); if (v) choose(row, "rename", v); } });
    const used = row.used_by || {};
    const usedText = whereUsedText({ plans: used.plans, workouts: used.workouts, calendar_future: used.sessions });
    let detail;
    if (action === "rename") detail = h("label", { class: "small share-newid" }, t("share.action.new_id"), " ", newId, h("span", { class: "muted" }, " ", t("share.action.rename_help")));
    else if (action === "replace") detail = h("p", { class: "small", dataset: { role: "replace-effect" } }, used.sessions ? t("share.action.replace_sessions", { count: used.sessions }) : t("share.action.replace_unused"));
    else detail = h("p", { class: "small muted" }, t("share.action.skip_help"));
    return h("li", { class: "share-clash", dataset: { kind: row.kind, id: row.id, status: "clash", action } },
      h("div", { class: "row tight" }, h("b", null, row.name), h("span", { class: "tag warn" }, t("share.status.clash")),
        h("span", { class: "share-choices", role: "radiogroup", "aria-label": t("share.action.group", { name: row.name }) }, radio("rename"), radio("replace"), radio("skip"))),
      row.used_by && (used.sessions || (used.plans || []).length || (used.workouts || []).length) ? h("p", { class: "small muted" }, t("share.used_by", { used: usedText })) : null,
      detail,
      row.note && action !== "rename" ? h("p", { class: "small muted" }, row.note) : null);
  };

  const groupOf = (kind, status, rows) => {
    const n = rows.length;
    const list = h("ul", { class: "share-list" }, rows.map((r) => h("li", { dataset: { kind, id: r.id, status } }, r.name,
      r.note ? h("span", { class: "small muted" }, " · ", r.note) : null)));
    return h("details", { class: "share-group", dataset: { kind, status }, open: status === "add" && n <= 8 },
      h("summary", null, t(`share.group.${status}`, { count: n, noun: noun(kind, n) })), list);
  };

  const rowsSection = () => {
    const by = {};
    for (const r of result.rows || []) (by[r.kind] = by[r.kind] || []).push(r);
    const blocks = KIND_ORDER.filter((k) => by[k]).map((kind) => {
      const rows = by[kind];
      const clashes = rows.filter((r) => r.status === "clash");
      const groups = ["add", "same", "yours"].map((s) => [s, rows.filter((r) => r.status === s)]).filter(([, l]) => l.length);
      return h("div", { class: "share-kind", dataset: { kind } },
        h("h4", null, t(`share.kinds.${kind}`), " ", h("span", { class: "muted small" }, `(${rows.length})`)),
        clashes.length ? h("ul", { class: "share-clashes" }, clashes.map(clashRow)) : null,
        groups.map(([s, l]) => groupOf(kind, s, l)));
    });
    return h("section", { class: "share-section", dataset: { role: "rows" } }, h("h3", null, t("share.rows.title")), blocks);
  };

  const whereText = (iss) => {
    const w = iss.where || {};
    if (!w.kind || w.kind === "request") return "";
    const row = (result.rows || []).find((r) => r.kind === w.kind && (r.id === w.id || r.new_id === w.id));
    const kind = KIND_ORDER.includes(w.kind) ? cap(noun(w.kind, 1)) : enumLabel("kind", w.kind);
    return [kind, row ? row.name : w.id].filter(Boolean).join(" · ");
  };
  const issueItem = (iss) => h("li", { class: iss.blocking ? "field-issue" : null, dataset: { severity: iss.severity, blocking: String(!!iss.blocking) } },
    whereText(iss) ? h("b", null, whereText(iss), ": ") : null, iss.message);

  const issuesSection = () => {
    const all = result.issues || [];
    const blocking = all.filter((i) => i.blocking);
    const gaps = all.filter((i) => !i.blocking && i.profile_gap);
    const warnings = all.filter((i) => !i.blocking && !i.profile_gap);
    const sec = h("section", { class: "share-section", dataset: { role: "issues" } }, h("h3", null, t("share.issues.title")));
    if (!all.length) sec.append(h("p", { class: "small muted" }, t("share.issues.none")));
    if (blocking.length) {
      sec.append(h("div", { class: "callout danger", dataset: { role: "blocking" } }, h("p", null, h("b", null, t("share.issues.blocking"))),
        h("ul", { class: "share-list" }, blocking.map(issueItem)), h("p", { class: "small" }, t("share.import.blocked", { count: blocking.length }))));
    }
    if (warnings.length) sec.append(h("div", { class: "callout warn", dataset: { role: "warnings" } }, h("p", null, h("b", null, t("share.issues.warnings"))), h("ul", { class: "share-list" }, warnings.map(issueItem))));
    if (gaps.length) {
      sec.append(h("details", { class: "share-gaps", dataset: { role: "profile-gaps" } },
        h("summary", null, t("share.issues.profile", { count: gaps.length }), " "),
        h("p", { class: "small muted" }, t("share.issues.profile_help"), " ", h("a", { href: "#/profile", dataset: { role: "profile-link" }, onclick: () => dlg.close(null) }, t("share.issues.profile_link"))),
        h("ul", { class: "share-list small" }, gaps.map(issueItem))));
    }
    return sec;
  };

  const assumptionsSection = () => {
    const list = result.assumptions || [];
    if (!list.length) return null;
    return h("section", { class: "share-section", dataset: { role: "assumptions" } },
      h("h3", null, t("share.assumptions.title"), " ", h("span", { class: "muted small" }, `(${list.length})`)),
      h("p", { class: "small muted" }, t("share.assumptions.help")),
      h("ul", { class: "share-list" }, list.map((a) => h("li", { dataset: { kind: a.kind, id: a.id } },
        a.where ? [h("span", { class: "share-where" }, a.where), " · "] : null, h("b", null, a.name), " · ", a.text))));
  };

  /** A km to show: a session sized by time only has none. */
  const hasKm = (x) => x.km !== null && x.km !== undefined && (x.km > 0 || !x.duration_s);
  const dayRow = (d) => h("tr", { dataset: { day: d.weekday } },
    h("td", null, enumLabel("weekday", d.weekday)),
    h("td", null, d.issue ? h("span", { class: "field-warn" }, d.issue) : (d.name || "—"), d.race ? [" ", h("span", { class: ["tag", "race-tag", d.race === "final" && "race-final"] }, enumLabel("race_kind", d.race))] : null),
    h("td", { class: "num" }, hasKm(d) ? fmtKm(d.km) : ""),
    h("td", { class: "num" }, d.duration_s ? fmtDuration(d.duration_s) : ""));

  /** Whether the file's sessions run at paces: a file whose workouts are all of sports without them says "your values". */
  const paced = () => {
    const own = (file && file.workouts) || [];
    return !own.length || own.some((w) => hasPace(sportInfo(w.sport || file.sport)));
  };

  const previewSection = () => {
    const pv = result.preview || { workouts: [], plans: [] };
    if (!pv.plans.length && !pv.workouts.length) return null;
    const plans = pv.plans.map((p) => {
      const km = p.weeks.reduce((a, w) => a + (w.km || 0), 0);
      const sec = p.weeks.reduce((a, w) => a + (w.duration_s || 0), 0);
      return h("div", { class: "share-plan", dataset: { role: "plan-preview", plan: p.id } },
        h("h4", null, p.name, " ", h("span", { class: "muted small" }, !km && sec ? t("share.preview.plan_summary_time", { weeks: p.weeks.length, time: fmtDuration(sec) })
          : t("share.preview.plan_summary", { weeks: p.weeks.length, km: fmtKm(km, 0), time: sec ? fmtDuration(sec) : "—" }))),
        p.weeks.map((w) => h("details", { class: "share-week", dataset: { week: String(w.week) } },
          h("summary", null, h("span", { class: "wk" }, t("share.preview.week", { week: w.week })), h("span", { class: "num km", dataset: { role: "week-km" } }, hasKm(w) ? fmtKm(w.km) : ""),
            h("span", { class: "num muted" }, w.duration_s ? fmtDuration(w.duration_s) : "")),
          h("table", { class: "small share-days" }, h("tbody", null, w.days.map(dayRow))))));
    });
    const workouts = pv.workouts.length ? h("details", { class: "share-group", dataset: { role: "workouts-preview" } },
      h("summary", null, t(paced() ? "share.preview.workouts" : "share.preview.workouts_values"), " ", h("span", { class: "muted small" }, `(${pv.workouts.length})`)),
      h("table", { class: "small share-days" }, h("tbody", null, pv.workouts.map((w) => h("tr", null,
        h("td", null, w.name), h("td", null, w.issue ? h("span", { class: "field-warn" }, w.issue) : ""),
        h("td", { class: "num" }, hasKm(w) ? fmtKm(w.km) : ""), h("td", { class: "num" }, w.duration_s ? fmtDuration(w.duration_s) : "")))))) : null;
    return h("section", { class: "share-section", dataset: { role: "preview" } }, h("h3", null, t(paced() ? "share.preview.title" : "share.preview.title_values")),
      h("p", { class: "small muted" }, t(paced() ? "share.preview.help" : "share.preview.help_values")), plans, workouts);
  };

  const headSection = () => {
    const f = result.file || {};
    const c = f.counts || {};
    const counts = KIND_ORDER.slice().reverse().filter((k) => c[`${k}s`]).map((k) => `${c[`${k}s`]} ${noun(k, c[`${k}s`])}`);
    const made = [f.app_version ? t("share.import.made_by", { version: f.app_version }) : null, f.exported ? t("share.import.exported", { date: fmtDate(String(f.exported).slice(0, 10), "short") }) : null].filter(Boolean).join(" · ");
    return h("section", { class: "share-head", dataset: { role: "file-head" } },
      h("div", { class: "row" }, h("h3", { class: "share-title" }, f.name || fileName || t("share.import.title")),
        h("span", { style: { flex: "1" } }),
        h("button", { type: "button", class: "btn small", dataset: { action: "another-file" }, onclick: () => { file = null; decisions.clear(); say(null); drawPicker(); } }, t("share.import.another"))),
      f.description ? h("p", null, f.description) : null,
      h("p", { class: "small muted" }, [t("share.import.in_file"), ": ", counts.join(" · ") || "—", made ? ` · ${made}` : ""]));
  };

  /** The sport this file needs and isn't in use, with the tick that turns it on as part of the import. */
  const sportsSection = () => {
    if (!needed().length) return null;
    const names = needed().map(sportName).join(", ");
    const tick = h("input", { type: "checkbox", checked: enable, dataset: { role: "enable-sports" }, onchange: (ev) => { enable = ev.target.checked; drawFooter(); } });
    return h("div", { class: "callout warn", dataset: { role: "sports-needed" } }, h("p", null, t("share.sports.needed", { sports: names })),
      h("label", { class: "check" }, tick, " ", t("share.sports.enable", { sports: names })));
  };

  function drawPreview() {
    if (!result) return;
    render(stage, headSection(), !result.items && !result.blocking ? h("p", { class: "callout", dataset: { role: "nothing" } }, t("share.import.nothing")) : null,
      sportsSection(), issuesSection(), rowsSection(), assumptionsSection(), previewSection());
    drawFooter();
  }

  // ------------------------------------------------------------------ apply
  async function apply() {
    if (applying || !result || result.blocking) return;
    applying = true;
    drawFooter();
    try {
      const res = await api.post(IMPORT, { file, decisions: decisionList(), apply: true, ...(needed().length && enable ? { enable_sports: true, lang: uiLanguage() } : {}) }, { expectIssues: true });
      dlg.close(res || {});
    } catch (e) {
      if (e.kind === "invalid") { e.handled = true; say(t("share.import.failed", { message: msgOf(e) })); preview(); } else throw e;
    } finally {
      applying = false;
      drawFooter();
    }
  }

  const dlg = openDialog({
    titleKey: "share.import.title", wide: true, body, actions: [],
    onOpen: (d) => { d.querySelector("footer").append(cancelBtn, importBtn); },
  });
  const done = dlg.then(async (res) => {
    if (res && typeof res === "object") { await finishImport(res, o); return res; }
    return null;
  });
  if (file) preview(true); else drawPicker();
  done.dialog = dlg.dialog;
  done.close = dlg.close;
  return done;
}
