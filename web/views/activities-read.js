// Reading the completed activities from Garmin (QoL-18, docs/planned-vs-done.md, D-W269, D-W292).
//
// Never on its own. At app start, when GET /api/garmin/status says `activities_read_due`, a non-blocking prompt under
// the app bar asks "Read activities from Garmin since <date>?" (Read · Not now). The same read starts from the button of
// the This week Garmin strip, the day editor's Done section and the Sync screen (activities-panel.js). A read runs in the background of the page: the
// prompt's place shows its progress (GET /api/garmin/progress, every second) with a Cancel; what was read is kept. The
// first read ever asks for a start date (default 28 days back). After a read the answer is said in words: added, linked,
// runs still without detail, and when it stopped early why (`stopped` + `message`).
//
// POST /api/activities/read goes through api.js like any write (it saves the links: one system change); a write waits
// for the one before it, so the Cancel is sent with a plain fetch: it must not queue behind the read it stops. A backfill
// (*Fetch details from…*, every older run left: it can take half an hour since Dec 2, 2026) is sent with a plain fetch
// too, beside the write queue, so the edits made meanwhile are saved at once instead of waiting for it; it needs no
// If-Match (its links are a system change written on the workspace as it is then), and the workspace is read again
// when it ends.
//
//   startActivityPrompt();                       // app.js, once, after the first screen is drawn
//   const res = await readActivities({ from, details });   // from: a day; details: "new" (default) | "backfill"
//   forgetDetails();                             // Sync screen: asks first

import { h, render } from "../components/dom.js";
import { t, fmtDate, isoDate, parseDate } from "../i18n.js";
import * as api from "../api.js";
import { state, refreshGarminPending, refreshAfterWrite } from "../state.js";
import { openDialog, confirmDialog, toast } from "../components/dialog.js";
import { textInput } from "../components/inputs.js";
import { field } from "../components/fields.js";
import { wording } from "./sports-common.js";

const addDays = (iso, n) => { const d = parseDate(iso); d.setDate(d.getDate() + n); return isoDate(d); };

let box = null;                  // the prompt / progress strip under the app bar (a sibling of #banners: banners redraw whole)
let running = false;
let promptDismissed = false;
const listeners = new Set();

/** Tell a view (the Sync screen's panel) that a read started or ended. */
export function onReadingChange(fn) { listeners.add(fn); return () => listeners.delete(fn); }
export const isReading = () => running;
const announce = () => listeners.forEach((fn) => { try { fn(running); } catch (e) { console.error(e); } });

function strip() {
  if (!box || !box.isConnected) {
    box = h("div", { class: "activity-read", dataset: { role: "activity-read" }, hidden: true });
    const banners = document.getElementById("banners");
    if (banners) banners.after(box); else document.body.prepend(box);
  }
  return box;
}

function show(kind, ...children) {
  const el = strip();
  el.hidden = false;
  render(el, h("div", { class: ["banner", kind], role: "status" }, ...children));
}
function hide() { if (box) { box.hidden = true; render(box); } }

// ----------------------------------------------------------------------------- the first read asks for a start date
async function askStart(initial) {
  const today = isoDate(new Date());
  const input = textInput({ type: "date", value: initial, ariaKey: "activities.first.date" });
  input.input.max = today;
  const v = await openDialog({
    titleKey: "activities.first.title",
    body: h("div", { dataset: { role: "first-read" } },
      h("p", null, t(wording("activities.first.help"))),
      field({ labelKey: "activities.first.date", control: input, path: "from" })),
    actions: [{ labelKey: "common.cancel", value: null }, { labelKey: "activities.read", value: "read", kind: "primary" }],
  });
  const day = input.get();
  return v === "read" && day && day <= today ? day : null;
}

// ----------------------------------------------------------------------------- the progress line
function progressStrip(label) {
  const line = h("span", { class: "msg", dataset: { role: "progress" } }, label);
  const cancel = h("button", { type: "button", class: "btn small", dataset: { action: "cancel-read" }, onclick: async () => {
    cancel.disabled = true;
    cancel.textContent = t("activities.cancelling");
    try { await fetch("/api/activities/read/cancel", { method: "POST", cache: "no-store" }); } catch (e) { /* the read ends on its own */ }
  } }, t("common.cancel"));
  show("info", line, cancel);
  const started = Date.now();
  const tick = async () => {
    const s = Math.round((Date.now() - started) / 1000);
    const time = `${Math.floor(s / 60)}:${String(s % 60).padStart(2, "0")}`;
    let p = null;
    try { p = await api.get("/api/garmin/progress"); } catch (e) { e.handled = true; }
    if (!line.isConnected) return;
    const step = p && p.active && p.step ? (p.total ? `${p.done}/${p.total} · ${p.step}` : p.step) : "";
    line.textContent = step ? `${label} ${step} · ${time}` : `${label} ${time}`;
  };
  tick();
  const id = setInterval(tick, 1000);
  return () => clearInterval(id);
}

// ----------------------------------------------------------------------------- a backfill, beside the write queue
const READ_PATH = "/api/activities/read";

async function postBeside(body) {
  let res;
  try {
    res = await fetch(READ_PATH, { method: "POST", cache: "no-store", headers: { "Content-Type": "application/json", Accept: "application/json" }, body: JSON.stringify(body) });
  } catch (e) {
    throw new api.ApiError(0, { error: t("errors.network") }, READ_PATH);
  }
  let data = null;
  try { data = await res.json(); } catch (e) { data = null; }
  if (res.ok) {
    refreshAfterWrite();                                   // its system change (links of the runs it listed), if any
    return data;
  }
  // a password-locked Garmin login: sent again through api.js, which answers the same 423 at once and lets the app shell
  // ask for the password, as for every other Garmin action
  if (res.status === 423 && data && data.detail && data.detail.garmin) return api.post(READ_PATH, body, { expectIssues: true });
  throw new api.ApiError(res.status, data && typeof data === "object" ? data : { error: res.statusText }, READ_PATH);
}

// ----------------------------------------------------------------------------- what happened, in words
/** The answer of a read as a sentence: {text, kind: "ok" | "warn"}. */
export function describeRead(res) {
  const parts = [];
  if (res.mode === "backfill") {
    parts.push(t(wording("activities.result.backfill"), { count: res.detail_fetched || 0 }));
    if (res.remaining) parts.push(t("activities.result.remaining", { count: res.remaining }));
  } else if (!res.added && !res.updated && !res.removed && !res.linked && !res.detail_fetched) {
    parts.push(t("activities.result.nothing", { date: fmtDate(res.from, "short") }));
  } else {
    parts.push(t("activities.result.read", { count: res.listed || 0, date: fmtDate(res.from, "short") }));
    if (res.added) parts.push(t("activities.result.added", { count: res.added }));
    if (res.linked) parts.push(t("activities.result.linked", { count: res.linked }));
    if (res.removed) parts.push(t("activities.result.removed", { count: res.removed }));
    const without = res.without_detail || res.remaining || 0;
    if (without) parts.push(t(wording("activities.result.without_detail"), { count: without }));
  }
  if (res.detail_failed) parts.push(t("activities.result.failed", { count: res.detail_failed }));
  let text = parts.join(" · ");
  if (res.list_lost) text = `${t("activities.result.list_lost", { date: fmtDate(res.from, "short") })}
${text}`;
  if (res.stopped) text += `\n${t(`activities.stopped.${res.stopped}`)}${res.message ? ` ${res.message}` : ""}`;
  return { text, kind: res.stopped || res.list_lost ? "warn" : "ok" };
}

// ----------------------------------------------------------------------------- reading
/**
 * Read the activities: from 3 days before the last read day (or `from`) to today. Resolves to the answer, or null when it
 * didn't run (cancelled start date, already reading, or an error already shown). `details: "backfill"` fetches the full
 * detail of every older run of the range that lacks it instead (D-W292; all in one run since Dec 2, 2026), with the same
 * progress line and Cancel.
 */
export async function readActivities({ from, details = "new" } = {}) {
  if (running) return null;
  if (state.readOnly) { toast(t("errors.locked"), { kind: "warn" }); return null; }
  let st = state.garminStatus;
  if (!st) { await refreshGarminPending(); st = state.garminStatus; }
  const body = { details };
  if (from) body.from = from;
  else if (st && !st.last_activities_read) {                 // the first read ever: ask where to start
    const day = await askStart((st && st.activities_read_from) || addDays(isoDate(new Date()), -28));
    if (!day) return null;
    body.from = day;
  }
  running = true; announce();
  const stop = progressStrip(t(details === "backfill" ? "activities.working_backfill" : "activities.working"));
  let res = null;
  try {
    res = details === "backfill" ? await postBeside(body) : await api.post(READ_PATH, body, { expectIssues: true });
  } catch (e) {
    e.handled = true;
    // a locked Garmin login (423 garmin) is asked for by the app shell; every other refusal is said here
    if (!(e.status === 423 && e.detail && e.detail.garmin)) toast([e.error, ...(e.issues || []).map((i) => i.message).filter((m) => m !== e.error)].filter(Boolean).join(" · ") || t("errors.unknown"), { kind: "error" });
  } finally {
    stop();
    running = false;
    hide();
    announce();
    refreshGarminPending().catch(() => {});
  }
  if (!res) return null;
  const said = describeRead(res);
  toast(said.text, { kind: said.kind, timeout: 12000 });
  return res;
}

/** Sync screen: *Forget activity details* (D-W263): the files of every run's laps, series and weather; links stay. */
export async function forgetDetails() {
  if (!(await confirmDialog({ titleKey: "activities.forget.title", messageKey: wording("activities.forget.message"), confirmKey: "activities.forget.confirm", danger: true }))) return null;
  try {
    const res = await api.del("/api/activities/details");
    toast(t("activities.forget.done", { count: res.deleted || 0 }), { kind: "ok" });
    return res;
  } catch (e) {
    e.handled = true;
    toast(e.error || t("errors.unknown"), { kind: "error" });
    return null;
  }
}

// ----------------------------------------------------------------------------- the start prompt (D-W269)
/** Called once at app start: when a read is due, a prompt that never blocks anything. */
export function startActivityPrompt() {
  const st = state.garminStatus;
  if (!st || !st.activities_read_due || state.readOnly || promptDismissed) return;
  show("info",
    h("span", { class: "msg", dataset: { role: "prompt-text" } }, t("activities.prompt", { date: fmtDate(st.activities_read_from, "long") })),
    h("button", { type: "button", class: "btn small primary", dataset: { action: "prompt-read" }, onclick: () => { promptDismissed = true; hide(); readActivities(); } }, t("activities.read")),
    h("button", { type: "button", class: "btn small", dataset: { action: "prompt-not-now" }, onclick: () => { promptDismissed = true; hide(); } }, t("activities.not_now")));
}
