// The app shell (WP5): navigation, the autosave indicator, undo / redo (QoL-2), the lock banner (QoL-3), the issues
// panel and badge (QoL-5), the "not on Garmin yet" count (QoL-4, filled by WP12), the theme, and the router.
//
// Views live in views/<name>.js and export mount(el, route) -> {update(route)?, unmount()?}. A route is
// "#/<view>/<id>?<query>", e.g. "#/workouts/wo_vo2", "#/profile?field=hr.rest".

import { loadStrings, t, applyI18n, fmtDateTime, resolveLanguage } from "./i18n.js";
import * as api from "./api.js";
import { localize } from "./api-messages.js";
import {
  state, on, loadWorkspace, refreshIssues, refreshChanges, refreshLock, refreshGarminPending,
} from "./state.js";
import { loadSportData } from "./sports/index.js";
import { h, render } from "./components/dom.js";
import { toast, openDialog, confirmDialog, leaveDialogs, unsavedIn } from "./components/dialog.js";
import { issueList } from "./components/issues.js";
import { banner } from "./components/banner.js";
import { startUpdateCheck, updateBanner } from "./views/updates.js";
import { startActivityPrompt } from "./views/activities-read.js";        // QoL-18 (D-W269): the start prompt, never a read by itself
import {
  takeSwitchedMessage, mountAthleteMenu, setLeaveGuard, currentAthlete, reloadForOtherWindow, openUnlockDialog,
} from "./views/athletes-menu.js";

export const VIEWS = ["calendar", "workouts", "sets", "plans", "profile", "sync", "settings"];
const EXTRA_ROUTES = ["welcome"];       // reachable by address, not in the navigation (first-run steps, WP14)
const $ = (id) => document.getElementById(id);

// ----------------------------------------------------------------------------- router
export function parseRoute(hash) {
  const raw = String(hash || "").replace(/^#\/?/, "");
  const [pathPart, queryPart = ""] = raw.split("?");
  const [view = "", ...rest] = pathPart.split("/").filter(Boolean);
  const query = {};
  for (const pair of queryPart.split("&").filter(Boolean)) {
    const [k, v = ""] = pair.split("=");
    query[decodeURIComponent(k)] = decodeURIComponent(v);
  }
  return { view: view || "calendar", id: rest.length ? decodeURIComponent(rest.join("/")) : null, query, hash: `#/${raw}` };
}

let current = { name: null, instance: null };
let navSeq = 0;
let athleteMenu = null;                 // QoL-23 menu, drawn again when the language changes
let shownHash = null;                   // the hash the current view shows (to go back to when leaving is cancelled)
let shownAt = 0;                        // when its history entry was first shown (stampEntry)
let restoring = false;                  // a cancelled leave is going back to the shown entry

/** Mark the current history entry with the time it was first shown, so a cancelled leave can tell Back from a new
 * navigation; returns that time. The URL doesn't change and no hashchange fires. */
function stampEntry() {
  try {
    const st = history.state;
    if (st && typeof st.alexAt === "number") return st.alexAt;
    const at = Date.now() + performance.now() / 1e6;
    history.replaceState({ ...(st || {}), alexAt: at }, "");
    return at;
  } catch (e) { return 0; }
}

/** Leaving was cancelled: go back to the entry that is shown without rewriting the history. Back (or Forward) landed
 * on an entry that already existed: step the other way; a link or a typed address made a new entry: step back. */
function stayOn(stay) {
  if (!stay || restoring || parseRoute(location.hash).hash === stay) return;
  restoring = true;
  const st = history.state;
  const older = st && typeof st.alexAt === "number" && st.alexAt < shownAt;
  if (older) history.forward(); else history.back();
  setTimeout(() => {
    restoring = false;
    if (parseRoute(location.hash).hash !== stay) location.replace(stay);     // the step didn't get there: last resort
  }, 400);
}

async function route(userNav = true) {
  const r = parseRoute(location.hash);
  if (!VIEWS.includes(r.view) && !EXTRA_ROUTES.includes(r.view)) { location.replace("#/calendar"); return; }
  if (current.name && r.hash !== shownHash) {                      // Back under a day editor with something typed
    const stay = shownHash;
    if (!(await leaveDialogs())) { stayOn(stay); return; }
    if (parseRoute(location.hash).hash !== r.hash) return;
  }
  // WP10c: a view with unsaved changes (the plan builder's draft) may ask before another screen replaces it
  // (another screen, or another item of the same screen: the view decides from the route it is given)
  if (current.name && current.instance && current.instance.beforeLeave && r.hash !== shownHash) {
    const stay = shownHash;
    if (!(await current.instance.beforeLeave(r))) { stayOn(stay); return; }
    if (parseRoute(location.hash).hash !== r.hash) return;          // navigated elsewhere meanwhile: that route runs
  }
  shownHash = r.hash;
  shownAt = stampEntry();
  document.querySelectorAll(".nav a[data-nav]").forEach((a) => {
    if (a.dataset.nav === r.view) a.setAttribute("aria-current", "page");
    else a.removeAttribute("aria-current");
  });
  drawTitle(r.view);
  if (current.name === r.view && current.instance && current.instance.update) {
    current.instance.update(r);
    return;
  }
  const mine = ++navSeq;
  if (current.instance && current.instance.unmount) {
    try { current.instance.unmount(); } catch (e) { console.error(e); }
  }
  current = { name: r.view, instance: null };
  const el = $("view");
  el.dataset.view = r.view;
  render(el, h("p", { class: "muted loading" }, t("common.loading")));
  try {
    const mod = await import(`./views/${r.view}.js`);
    if (mine !== navSeq) return;
    render(el);
    const inst = await mod.mount(el, r);
    if (mine !== navSeq) { if (inst && inst.unmount) inst.unmount(); return; }
    current.instance = inst || null;
    // a view may name itself while it opens (a kept workout comes back as #/workouts/new): that address is the shown one
    const named = parseRoute(location.hash);
    if (named.view === r.view) shownHash = named.hash;
    // move the focus to the new screen (screen readers), unless the view focused a field itself ("Go to")
    if (userNav && !el.contains(document.activeElement)) el.focus({ preventScroll: true });
  } catch (e) {
    console.error(e);
    if (mine === navSeq) render(el, h("div", { class: "panel" }, h("p", { class: "field-issue" }, t("errors.view_failed", { message: e.message || String(e) }))));
  }
}

/** The tab title says whose plan is open (QoL-23, user-guide.md#athletes-and-a-second-pc):
 * "Jamie · Calendar · The ALEX Planner". */
let titleView = "calendar";
function drawTitle(view) {
  if (view) titleView = view;
  const a = currentAthlete();
  document.title = `${a ? `${a.name} · ` : ""}${t(`nav.${titleView}`)} ·${t("app.name")}`;
}

/** QoL-23: the open view's leave guard (the plan builder's "Unsaved changes"), run before an athlete switch. */
async function confirmLeave() {
  if (current.instance && current.instance.beforeLeave) return !!(await current.instance.beforeLeave(parseRoute("#/calendar")));
  return true;
}

// ----------------------------------------------------------------------------- theme
const THEMES = ["system", "light", "dark"];
export function getTheme() {
  try { const v = localStorage.getItem("alex.theme"); return THEMES.includes(v) ? v : "system"; } catch (e) { return "system"; }
}
export function setTheme(mode) {
  try { localStorage.setItem("alex.theme", mode); } catch (e) { /* private window: this session only */ }
  if (mode === "system") document.documentElement.removeAttribute("data-theme");
  else document.documentElement.setAttribute("data-theme", mode);
  drawTheme();
  window.dispatchEvent(new CustomEvent("alex:theme", { detail: mode }));
}
function drawTheme() {
  const mode = getTheme();
  const btn = $("theme-btn");
  btn.textContent = t("common.theme_label", { mode: t(`common.theme_${mode}`) });
  btn.title = t("common.theme_help");
}

// ----------------------------------------------------------------------------- saved indicator, undo / redo
function drawSaveState() {
  const el = $("save-state");
  const s = state.saveState;
  el.className = `save-state ${s}`;
  el.textContent = s === "saving" ? t("common.saving") : s === "error" ? t("common.save_failed") : t("common.saved");
  el.title = s === "saved" && state.savedAt
    ? t("common.saved_at", { time: fmtDateTime(isoLocal(state.savedAt)) }) : t("common.autosave_help");
}
const isoLocal = (d) => {
  const p = (n) => String(n).padStart(2, "0");
  return `${d.getFullYear()}-${p(d.getMonth() + 1)}-${p(d.getDate())}T${p(d.getHours())}:${p(d.getMinutes())}:${p(d.getSeconds())}`;
};

function drawUndo() {
  const c = state.changes || {};
  const u = $("undo-btn");
  const r = $("redo-btn");
  // a view's own unsaved edits come first (the plan builder's draft): they are what Undo / Redo act on
  const v = current.instance;
  const vu = v && v.undoLabel ? v.undoLabel() : null;
  const vr = v && v.redoLabel ? v.redoLabel() : null;
  u.disabled = !vu && (!c.can_undo || state.readOnly);
  r.disabled = !vr && (!c.can_redo || state.readOnly);
  u.title = vu ? `${t("undo.undo_label", { label: vu })} (Ctrl+Z)` : c.can_undo ? `${t("undo.undo_label", { label: c.undo_label })} (Ctrl+Z)` : t("undo.nothing");
  r.title = vr ? `${t("undo.redo_label", { label: vr })} (Ctrl+Y)` : c.can_redo ? `${t("undo.redo_label", { label: c.redo_label })} (Ctrl+Y)` : t("undo.nothing_redo");
  u.setAttribute("aria-label", u.title);
  r.setAttribute("aria-label", r.title);
}

export async function undo() {
  if (current.instance && current.instance.undo && current.instance.undo()) { drawUndo(); return; }
  if (state.readOnly) { toast(t("errors.locked"), { kind: "warn" }); return; }
  if (!state.changes || !state.changes.can_undo) { toast(t("undo.nothing")); return; }
  try {
    const res = await api.post("/api/undo");
    toast(t("undo.undone", { label: res.change.label }), { kind: "ok", action: { labelKey: "undo.redo", onClick: redo } });
  } catch (e) { /* the shell's error handler shows it */ }
}

export async function redo() {
  if (current.instance && current.instance.redo && current.instance.redo()) { drawUndo(); return; }
  if (state.readOnly) { toast(t("errors.locked"), { kind: "warn" }); return; }
  if (!state.changes || !state.changes.can_redo) { toast(t("undo.nothing_redo")); return; }
  try {
    const res = await api.post("/api/redo");
    toast(t("undo.redone", { label: res.change.label }), { kind: "ok", action: { labelKey: "undo.undo", onClick: undo } });
  } catch (e) { /* the shell's error handler shows it */ }
}

function isTextEditing(el) {
  if (!el) return false;
  if (el.isContentEditable) return true;
  if (el.tagName === "TEXTAREA") return true;
  if (el.tagName === "INPUT") return !["checkbox", "radio", "button", "submit", "range", "color", "file"].includes(el.type);
  return false;
}

const savedIn = new WeakMap();           // open dialog -> the ids of the changes saved while it was open
api.on("write", (w) => {
  if (w.changeId) for (const d of document.querySelectorAll("dialog[open]")) savedIn.set(d, (savedIn.get(d) || new Set()).add(w.changeId));
});

/** Behind a dialog, only what was saved from it (a run unlinked in a past day): the last such change is stepped over. */
async function stepInDialog(dlg, step) {
  if (!savedIn.has(dlg)) return;
  const { changes } = await refreshChanges();
  const at = changes.findLastIndex((c) => !c.undone);
  const next = changes[step === undo ? at : at + 1];
  if (!next || !savedIn.get(dlg).has(next.id) || !dlg.open) return;
  if (unsavedIn(dlg)) toast(t("undo.unsaved_first"), { kind: "warn" }); else step();
}

/** Ctrl+Z and Ctrl+Y: never a saved change behind an open dialog or something unsaved on the screen (a draft with steps
 *  of its own takes them). The buttons at the top say what they undo and do it. */
function stepByKey(ev, step, own) {
  if (isTextEditing(document.activeElement)) return;
  ev.preventDefault();
  const dlg = [...document.querySelectorAll("dialog[open]")].pop();
  if (dlg) { stepInDialog(dlg, step).catch(() => {}); return; }
  const v = current.instance;
  if (v && v.unsaved && v.unsaved() && !(v[own] && v[own]())) { toast(t("undo.unsaved_first"), { kind: "warn" }); return; }
  step();
}

function onKey(ev) {
  const mod = ev.ctrlKey || ev.metaKey;
  if (mod && !ev.altKey) {
    const k = ev.key.toLowerCase();
    // In a text box, Ctrl+Z undoes the typing (the browser's own undo); elsewhere it undoes the last saved change.
    if (k === "z" && !ev.shiftKey) { stepByKey(ev, undo, "undoLabel"); return; }
    if (k === "y" || (k === "z" && ev.shiftKey)) { stepByKey(ev, redo, "redoLabel"); return; }
  }
  if (ev.key === "Escape" && !$("issues-panel").hidden && !document.querySelector("dialog[open]")) toggleIssues(false);
}

// ----------------------------------------------------------------------------- issues panel and badge
function drawIssues() {
  const { errors, warnings } = state.issueCounts;
  const n = errors + warnings;
  const badge = $("issues-badge");
  badge.hidden = n === 0;
  badge.textContent = String(n);
  badge.className = `badge ${errors ? "danger" : "warn"}`;
  const btn = $("issues-btn");
  btn.title = n ? t("issues.count", { errors, warnings }) : t("issues.none");
  btn.setAttribute("aria-label", `${t("nav.issues")}: ${btn.title}`);
  if (!$("issues-panel").hidden) drawIssuesPanel();
}

function drawIssuesPanel() {
  const { errors, warnings } = state.issueCounts;
  render($("issues-body"),
    h("p", { class: "small muted" }, state.issues.length ? t("issues.count", { errors, warnings }) : ""),
    issueList(state.issues, { onJump: () => toggleIssues(false) }));
}

function toggleIssues(open) {
  const panel = $("issues-panel");
  const show = open === undefined ? panel.hidden : open;
  panel.hidden = !show;
  $("issues-btn").setAttribute("aria-expanded", String(show));
  if (show) {
    drawIssuesPanel();
    refreshIssues().catch(() => {});
    const first = panel.querySelector("a, button");
    if (first) first.focus();
  } else if (panel.contains(document.activeElement)) $("issues-btn").focus();
}

// ----------------------------------------------------------------------------- lock and banners (QoL-3)
let wasMine = null;
const dismissed = new Set();

function drawBanners() {
  const box = $("banners");
  const lock = state.lock;
  const items = [];
  if (lock) {
    if (lock.read_only) {
      const host = lock.holder_host || "?";
      let message;
      if (lock.stale) message = t("lock.stale", { host, time: fmtDateTime(lock.holder_since) });
      else if (wasMine) message = t("lock.taken_over", { host, time: fmtDateTime(lock.heartbeat || lock.holder_since) });
      else message = `${t("lock.open_elsewhere", { host, time: fmtDateTime(lock.holder_since) })} ${t("lock.read_only_here")}`;
      items.push(banner({ id: "lock", kind: "warn", message, actions: [{ labelKey: "lock.take_over", onClick: takeOver, primary: true }] }));
    }
    if (lock.changed_on_disk) {
      items.push(banner({ id: "disk", kind: "danger", message: t("lock.changed_on_disk"), actions: [{ labelKey: "lock.reload", onClick: reloadFromDisk, primary: true }] }));
    }
    const copies = (lock.conflict_copies || []).filter((f) => !dismissed.has(f));
    if (copies.length) {
      items.push(banner({
        id: "copies", kind: "info", message: t("lock.conflict_copies", { count: copies.length, files: copies.join(", ") }),
        onDismiss: () => { copies.forEach((f) => dismissed.add(f)); drawBanners(); },
      }));
    }
  }
  const update = updateBanner();
  if (update) items.push(update);
  if (state.loadError) items.push(banner({ id: "load", kind: "danger", message: state.loadError }));
  render(box, items);
}

async function takeOver() {
  const lock = state.lock || {};
  const ok = await confirmDialog({ titleKey: "lock.take_over", message: t("lock.take_over_confirm", { host: lock.holder_host || "?" }), confirmKey: "lock.take_over" });
  if (!ok) return;
  try {
    await api.post("/api/lock/take-over", undefined, { ifMatch: false });
    wasMine = true;
    await Promise.all([loadWorkspace(), refreshLock(), refreshChanges(), refreshIssues()]);
    toast(t("lock.taken"), { kind: "ok" });
  } catch (e) { /* shown by the error handler */ }
}

async function reloadFromDisk() {
  try {
    await api.post("/api/workspace/reload", undefined, { ifMatch: false });
    await Promise.all([loadWorkspace(), refreshLock(), refreshChanges(), refreshIssues()]);
    toast(t("lock.reloaded"), { kind: "ok" });
  } catch (e) { /* shown by the error handler */ }
}

// ------------------------------------------------------------------ changes made by Claude (QoL-22, architecture.md)
// The AI writes through the same server (the MCP server's batch), so this window's etag goes stale. GET /api/lock says
// so (etag, last_change): the window then reloads its data quietly and shows "Claude: … · Undo" instead of the
// "changed elsewhere" dialog. Only for the AI's changes; another window of the user keeps the dialog.
// Fix pack 2 (R8): last_change is the latest write (a change, or an undo / redo of one: since fix 7 an undo adds no
// row), with `by` (the change's author) and `action_by` (who made that write). Only Claude's own writes are announced;
// the user undoing or redoing Claude's change in another window refreshes quietly, without a toast.
let writesBusy = 0;
let aiShown = null;                     // the last AI write (change id and event) this window has shown

const aiKey = (last) => `${last.id}:${last.event || 0}`;
const writtenBy = (last) => last.action_by || last.by;

async function quietRefresh() {
  await Promise.all([loadWorkspace(), refreshChanges(), refreshIssues(), refreshGarminPending()]).catch(() => {});
}

async function undoAiChange(last) {
  try {
    const ch = await refreshChanges();
    if (!ch.can_undo || ch.undo_label !== last.label) { toast(t("ai.undo_gone"), { kind: "warn" }); return; }
    const res = await api.post("/api/undo");
    toast(t("undo.undone", { label: res.change.label }), { kind: "ok", action: { labelKey: "undo.redo", onClick: redo } });
  } catch (e) { /* the shell's error handler shows it */ }
}

function showAiChange(last, message) {
  aiShown = aiKey(last);
  if (last.action === "undo") {          // Claude undid its own change (Ctrl+Y redoes it)
    toast(message || t("ai.undone", { label: last.label }), { kind: message ? "warn" : "info", timeout: 15000 });
    return;
  }
  toast(message || last.label, { kind: message ? "warn" : "info", timeout: 15000,
    action: { labelKey: "undo.undo", onClick: () => undoAiChange(last) } });
}

/** After GET /api/lock: a write on Claude's change this window hasn't loaded yet; a toast only for Claude's own. */
async function followAiChange() {
  const lock = state.lock || {};
  const last = lock.last_change;
  if (!last || (last.by !== "ai" && writtenBy(last) !== "ai") || !lock.etag || lock.etag === api.getEtag()
      || writesBusy > 0) return;
  await quietRefresh();
  if (writtenBy(last) === "ai" && aiShown !== aiKey(last)) showAiChange(last);
}

/** D-W388: Claude's push to Garmin ended since the last look: say so (no Undo: Garmin has none) and refresh the dots. */
async function followAiPush(before) {
  const push = (state.lock || {}).last_ai_push;
  if (!push || !before || (before.athlete_id || null) !== (state.lock.athlete_id || null)
      || (before.last_ai_push || {}).id === push.id) return;
  if (!writesBusy) await quietRefresh();
  toast(t(push.complete ? "ai.pushed" : "ai.pushed_partly", { added: push.added, removed: push.removed, deleted: push.deleted }),
    { kind: push.complete ? "info" : "warn", timeout: 15000, action: { labelKey: "ai.open_sync", onClick: () => { location.hash = "#/sync"; } } });
}

async function pollLock() {
  try {
    const before = state.lock;
    await refreshLock();
    if (before && before.mine && state.lock.read_only) wasMine = true;
    if (state.lock.mine) wasMine = false;
    await followAiChange();
    await followAiPush(before);
    // QoL-23, architecture.md#athletes-and-logins: another window switched athletes; this page shows the old one's
    // plan: load again
    const mine = currentAthlete();
    if ((state.lock.athlete_id || null) !== (mine ? mine.id : null)) {
      let name = "";
      try { name = ((await api.get("/api/setup")).athlete || {}).name || ""; } catch (e) { e.handled = true; }
      reloadForOtherWindow(name);
    }
  } catch (e) { e.handled = true; }
}

// ----------------------------------------------------------------------------- errors from any request
let staleOpen = false;
let lastNetworkToast = 0;

async function onApiError(err) {
  // QoL-23, architecture.md#athletes-and-logins: 423 from a Garmin action = the athlete's login has a password not
  // typed in this run (not the lock)
  if (err.status === 423 && err.detail && err.detail.garmin === "locked") { openUnlockDialog(); return; }
  // what was to be written is gone: this window is behind (an open draft then says so and can be saved as a new one)
  if (err.kind === "not_found" && (err.write || err.path === "/api/impact")) await quietRefresh();
  switch (err.kind) {
    case "stale": {
      if (staleOpen) return;
      // QoL-22: Claude changed the plan since this window read it: reload quietly, say the edit wasn't saved
      try { await refreshLock(); } catch (e) { e.handled = true; }
      const last = state.lock && state.lock.last_change;
      if (last && writtenBy(last) === "ai") {
        await quietRefresh();
        showAiChange(last, t(last.action === "undo" ? "ai.undone_meanwhile" : "ai.changed_meanwhile", { label: last.label }));
        return;
      }
      staleOpen = true;
      await openDialog({
        titleKey: "errors.stale_title", body: t("errors.changed_elsewhere"), dismissable: false,
        actions: [{ labelKey: "lock.reload", value: true, kind: "primary" }],
      });
      staleOpen = false;
      await Promise.all([loadWorkspace(), refreshChanges(), refreshIssues()]).catch(() => {});
      return;
    }
    case "changed_on_disk":
      await pollLock();
      toast(t("lock.changed_on_disk"), { kind: "error" });
      return;
    case "locked":
      await pollLock();
      if (!err.handled) toast(t("errors.locked"), { kind: "warn" });
      return;
    case "network":
      if (Date.now() - lastNetworkToast > 10000) { lastNetworkToast = Date.now(); toast(t("errors.network"), { kind: "error" }); }
      return;
    case "setup":
      location.assign("/setup");
      return;
    default:
      if (err.handled || err.expectIssues) return;
      if (err.kind === "not_implemented") { toast(t("errors.not_implemented"), { kind: "info" }); return; }
      toast([err.error, ...err.issues.map((i) => i.message).filter((m) => m !== err.error)].join(" · ") || t("errors.unknown"), { kind: "error" });
  }
}

// ----------------------------------------------------------------------------- language (QoL-17)
/** This PC's choice ("auto", "en", "fr": config.json, GET /api/ui-language) as the language to show. A plain fetch: the
 *  strings are not loaded yet, so the API client's error toasts must not run. English when the server can't say. */
async function chosenLanguage() {
  let choice = "auto";
  try {
    const r = await fetch("/api/ui-language", { cache: "no-store" });
    if (r.ok) choice = (await r.json()).language;
  } catch (e) { /* the page fails later with its own message */ }
  return resolveLanguage(choice);
}

/** Settings -> Language: save the choice for this PC and show it at once. Every screen is drawn from the strings, so the
 *  open view is mounted again (Settings saves each edit as it is made, and no other view is open while it is shown). */
export async function changeLanguage(choice) {
  await api.put("/api/ui-language", { language: choice }, { ifMatch: false });
  try { await loadWorkspace(); } catch (e) { e.handled = true; }          // the screen is drawn again from what the server holds now
  await loadStrings(resolveLanguage(choice));
  localize(state.issues);                                                  // the API's coded messages already held
  applyI18n(document);
  drawTheme(); drawSaveState(); drawUndo(); drawIssues(); drawBanners(); drawTitle();
  $("sync-badge").title = state.garminPending ? t("sync.pending", { count: state.garminPending }) : "";
  if (athleteMenu) athleteMenu.draw();
  if (current.instance && current.instance.unmount) { try { current.instance.unmount(); } catch (e) { console.error(e); } }
  current = { name: null, instance: null };
  shownHash = null;
  await route(false);
}

// ----------------------------------------------------------------------------- start
async function start() {
  await loadStrings(await chosenLanguage());
  applyI18n(document);
  drawTheme();
  drawSaveState();
  drawUndo();
  $("theme-btn").addEventListener("click", () => setTheme(THEMES[(THEMES.indexOf(getTheme()) + 1) % THEMES.length]));
  $("undo-btn").addEventListener("click", undo);
  $("redo-btn").addEventListener("click", redo);
  $("issues-btn").addEventListener("click", () => toggleIssues());
  $("issues-close").addEventListener("click", () => toggleIssues(false));
  document.addEventListener("keydown", onKey);
  api.on("error", onApiError);
  api.on("busy", (n) => { writesBusy = n; });
  // a write saved, but something after it failed (the .ics auto-export, D-W74): say so, at most once a minute
  let lastWarning = 0;
  api.on("warning", (text) => {
    if (Date.now() - lastWarning > 60000) { lastWarning = Date.now(); toast(text, { kind: "warn" }); }
  });
  on("save", drawSaveState);
  on("changes", drawUndo);
  on("readonly", () => { drawUndo(); });
  on("issues", drawIssues);
  on("lock", drawBanners);
  on("garmin", (n) => { const b = $("sync-badge"); b.hidden = !n; b.textContent = n ? String(n) : ""; b.title = n ? t("sync.pending", { count: n }) : ""; });

  try {
    state.setup = await api.get("/api/setup");
  } catch (e) { e.handled = true; }
  if (state.setup && (state.setup.needs_data_folder || state.setup.needs_workspace)) { location.replace("/setup"); return; }
  setLeaveGuard(confirmLeave);
  const menu = athleteMenu = mountAthleteMenu($("athlete-menu"));        // QoL-23: whose plan is on screen, and the switch
  on("athlete", () => { menu.draw(); drawTitle(); });
  try {
    await loadWorkspace();
  } catch (e) {
    e.handled = true;
    state.loadError = t("errors.load_failed", { message: e.error || e.message });
    drawBanners();
    render($("view"), h("div", { class: "panel" }, h("p", { class: "field-issue" }, state.loadError), h("p", null, h("a", { href: "/setup" }, t("errors.open_setup")))));
    return;
  }
  await loadSportData();                          // WP17: a sport's own lists, before a screen shows them
  on("workspace", () => { loadSportData(); });
  await Promise.all([pollLock(), refreshChanges().catch(() => {}), refreshIssues().catch(() => {}), refreshGarminPending()]);
  window.addEventListener("hashchange", () => route(true));
  await route(false);
  setInterval(pollLock, 30000);
  document.addEventListener("visibilitychange", () => { if (!document.hidden) pollLock(); });
  window.addEventListener("focus", () => pollLock());          // QoL-22: back from Claude, the AI's change shows at once
  const switched = takeSwitchedMessage();          // after an athlete switch (QoL-23, D-W243)
  if (switched) toast(switched, { kind: "ok" });
  startUpdateCheck(drawBanners);                   // "Version X is available", at most one look a day
  startActivityPrompt();                           // QoL-18: "Read activities from Garmin since <date>?" when one is due
  document.documentElement.dataset.ready = "1";
}

// For the end-to-end tests and the later views' debugging (local only).
window.alex = { api, state, t, undo, redo, route: parseRoute, refreshUndo: () => drawUndo(), pollLock };

start().catch((e) => {
  console.error(e);
  render($("view"), h("p", { class: "field-issue" }, String(e && e.message ? e.message : e)));
});
