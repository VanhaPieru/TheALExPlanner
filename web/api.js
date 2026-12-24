// The only way the front end talks to the local API (docs/architecture.md#the-api, DECISIONS D-W03, D-W06, D-W13).
//
// - Every request is JSON. Errors come back as ApiError {status, kind, error, issues, detail} (the API's error shape).
// - Writes send `If-Match: <etag>` (the etag of the workspace this window last saw). A stale etag answers 409
//   (kind "stale"), a file changed on disk 409 (kind "changed_on_disk"), a lock held elsewhere 423 (kind "locked").
//   The app shell listens to those (reload prompt, read-only banner); views only handle their own field issues.
// - A successful write updates the etag from the `ETag` header and emits "write" (autosave indicator, undo state,
//   data refresh and the debounced issues refresh all hang off that event).
// - Writes are serialised (Phase 1 fix pack, D-W77; the review approved this change to a frozen file): each one waits
//   for the previous write of this window to finish, then sends the newest etag. Two quick saves from one tab (two
//   fields autosaved back to back) used to send the same If-Match and get a false "changed elsewhere" 409.
// - Stale reads are dropped (D-W84): every completed write bumps `writeGeneration()`; a read of the workspace that was
//   sent before the latest write completed doesn't set the etag (and state.js drops its document). Otherwise a slow
//   GET /api/workspace answered before a write but delivered after it put the older etag back, and the next write got
//   a false 409.
// - QoL-17 (language-and-units.md#api-messages; a change to this frozen file): every JSON answer
//   goes through localize() of api-messages.js, which shows the API's coded messages (error, issue and result texts)
//   in the UI language, and the X-Alex-Warning header is shown the same way (its X-Alex-Warning-Code). Three lines.
//
// Events (api.on(name, fn)): "busy" (number of writes in flight or queued), "write" ({method, path, changeId, etag,
// body}), "error" (ApiError, after the caller had a chance: see `expectIssues`), "etag" (new etag), "warning" (text of
// the server's X-Alex-Warning header, e.g. a failed .ics auto-export, D-W74).
//
// Tools (docs/planned-vs-done.md#fitness-tools, T3; a change to this frozen file): POST /api/fitness/predict only reads
// (the race-time predictor), so it is in READ_POSTS: no If-Match, no "Saving…", no refresh. One alternative in the regex.
// WP17 M2b: the same for reading Garmin's exercise list (a cache, not the workspace) and reading pasted lines.

import { localize, headerText } from "./api-messages.js";

const listeners = new Map();
let etag = null;
let writesInFlight = 0;
let writeChain = Promise.resolve();      // the last write of this window (queued writes wait for it)
let writeGen = 0;                        // bumped when a write of this window completes (D-W84)

/** How many writes of this window have completed: a read sent at generation n is stale once this is above n. */
export function writeGeneration() { return writeGen; }

export function on(name, fn) {
  if (!listeners.has(name)) listeners.set(name, new Set());
  listeners.get(name).add(fn);
  return () => listeners.get(name).delete(fn);
}

function emit(name, data) {
  (listeners.get(name) || []).forEach((fn) => {
    try { fn(data); } catch (e) { console.error(e); }
  });
}

export function getEtag() { return etag; }
export function setEtag(value) {
  const v = value ? String(value).replace(/^W\//, "").replace(/"/g, "") : null;
  if (v !== etag) { etag = v; emit("etag", etag); }
}

/** POST endpoints that only read (previews, impact, dry-runs): no If-Match, no "Saving…", no refresh. A Garmin backup
 * (WP19b) writes a file in garmin-backups/ but never the workspace, so it counts as a read here too; so do a restore
 * (it changes Garmin, never the workspace: a restored workout is linked at the next push) and reading one workout's
 * steps from Garmin (library/{id}/read). QoL-21: the Google preview, the client file, connect and disconnect never touch the
 * workspace either (calendar, options and apply do: they record a system change). A Garmin delete stays a write (it clears the open plan's links, D-W221). */
const READ_POSTS = /\/api\/(preview\/|impact$|profile\/(estimate|pace-methods)$|fitness\/predict$|zones\/preview$|exercise-catalogue\/read$|updates\/check$|exercises\/paste$|garmin\/(dry-run|pull$|backup$|backups\/inspect|restore\/dry-run$|restore$|delete\/dry-run$|library\/refresh$|library\/[^/]+\/read$)|google\/(preview|client|connect|disconnect)$|plans\/[^/]+\/preview-apply$|plans\/[^/]+\/preview-save-from-instance$|calendar\/instances\/[^/]+\/preview-(shift|update-from-plan)$|exchange\/export$|excel\/export$)/;

/** POST /api/exchange/import with `apply: false` is the import preview (a read); with `apply: true` it writes (D-W203). */
const IMPORT_PATH = /\/api\/exchange\/import$/;

export function isWrite(method, path, body) {
  if (method === "GET" || method === "HEAD") return false;
  const p = path.split("?")[0];
  if (method === "POST" && READ_POSTS.test(p)) return false;
  if (method === "POST" && IMPORT_PATH.test(p) && body && body.apply === false) return false;
  return true;
}

export class ApiError extends Error {
  constructor(status, body, path) {
    super((body && body.error) || `HTTP ${status}`);
    this.status = status;
    this.path = path;
    this.error = (body && body.error) || "";
    this.issues = (body && Array.isArray(body.issues)) ? body.issues : [];
    this.detail = (body && body.detail) || {};
    this.kind = classify(status, this.detail);
    this.handled = false;   // set by a view that showed the issues itself
  }
}

/** For forms that save at once, one save after the other: until `promise` (this save, those before it included) is over,
 *  the browser asks before the page is closed or reloaded, which would drop the ones still waiting. Returns it. */
let pendingSaves = 0;
export function untilSaved(promise) {
  pendingSaves += 1;
  const over = () => { pendingSaves -= 1; };
  promise.then(over, over);
  return promise;
}
window.addEventListener("beforeunload", (ev) => { if (pendingSaves) { ev.preventDefault(); ev.returnValue = ""; } });

/** What an error means for the UI. */
export function classify(status, detail = {}) {
  if (status === 0) return "network";
  if (status === 404) return detail.setup ? "setup" : "not_found";
  if (status === 409) {
    if (detail.changed_on_disk) return "changed_on_disk";
    if ("etag" in detail) return "stale";
    if (detail.where_used) return "in_use";
    return "conflict";            // frozen day, day taken, nothing to undo
  }
  if (status === 422) return "invalid";
  if (status === 423) return "locked";
  if (status === 501) return "not_implemented";
  if (status >= 500) return "server";
  return "invalid";
}

function withQuery(path, query) {
  if (!query) return path;
  const q = Object.entries(query).filter(([, v]) => v !== undefined && v !== null && v !== "");
  if (!q.length) return path;
  return path + (path.includes("?") ? "&" : "?") + q.map(([k, v]) => `${encodeURIComponent(k)}=${encodeURIComponent(v)}`).join("&");
}

/**
 * One request. Options:
 * - body: JSON-serialisable value
 * - query: {name: value} appended to the path
 * - ifMatch: false to skip the If-Match header on a write (e.g. reload, take-over)
 * - expectIssues: true when the caller displays err.issues itself (at the fields); the shell then doesn't toast it
 * - signal: AbortSignal
 * - text: true to return the body as text (downloads)
 */
export async function request(method, path, opts = {}) {
  const write = isWrite(method, path, opts.body);
  if (!write) return send(method, path, opts, false);
  writesInFlight += 1; emit("busy", writesInFlight);
  const run = writeChain.then(() => send(method, path, opts, true));
  writeChain = run.catch(() => {});      // a refused write doesn't hold up the next one
  try {
    return await run;
  } finally {
    writesInFlight -= 1; emit("busy", writesInFlight);
  }
}

async function send(method, path, opts, write) {
  const url = withQuery(path, opts.query);
  const headers = { Accept: "application/json" };
  if (opts.body !== undefined) headers["Content-Type"] = "application/json";
  if (write && opts.ifMatch !== false && etag) headers["If-Match"] = etag;     // the newest etag, read at send time
  const sentAt = writeGen;
  let res;
  try {
    res = await fetch(url, {
      method, headers, signal: opts.signal, cache: "no-store",
      body: opts.body !== undefined ? JSON.stringify(opts.body) : undefined,
    });
  } catch (e) {
    if (e && e.name === "AbortError") throw e;
    const err = new ApiError(0, { error: "network" }, path);
    report(err, opts);
    throw err;
  }
  const warning = res.headers.get("X-Alex-Warning");
  if (warning) emit("warning", headerText(warning, res.headers.get("X-Alex-Warning-Code")));
  let data = null;
  const type = res.headers.get("content-type") || "";
  if (opts.text) data = await res.text();
  else if (type.includes("json")) { try { data = await res.json(); } catch (e) { data = null; } }
  else data = await res.text();
  if (data && typeof data === "object") localize(data);
  if (!res.ok) {
    const err = new ApiError(res.status, data && typeof data === "object" ? data : { error: String(data || res.statusText) }, path);
    report(err, opts, write);
    throw err;
  }
  const stale = !write && sentAt !== writeGen;          // a read older than a write that completed since (D-W84)
  const newTag = res.headers.get("ETag");
  if (stale) { /* keep the newer etag */ }
  else if (newTag) setEtag(newTag);
  else if (data && typeof data === "object" && typeof data.etag === "string" && path.startsWith("/api/workspace")) setEtag(data.etag);
  if (write) {
    writeGen += 1;
    emit("write", { method, path, changeId: res.headers.get("X-Change-Id"), etag, body: data });
  }
  return data;
}

function report(err, opts, write) {
  err.write = !!write;
  err.expectIssues = !!opts.expectIssues;
  // Let the caller's catch run first (it may set err.handled); the shell then decides what is left to show.
  setTimeout(() => emit("error", err), 0);
}

export const get = (path, opts) => request("GET", path, opts);
export const post = (path, body, opts = {}) => request("POST", path, { ...opts, body });
export const put = (path, body, opts = {}) => request("PUT", path, { ...opts, body });
export const del = (path, opts) => request("DELETE", path, opts);

// ----------------------------------------------------------------------------- issues
/**
 * The form field an issue points at. Request issues (422 from the request model) say "body.hr.max";
 * workspace issues say "hr.rest" or "blocks.b3.params.reps" (D-W13, D-V01). Returns "" when there is none.
 */
export function issueField(issue) {
  const f = (issue && issue.where && issue.where.field) || "";
  if (issue && issue.where && issue.where.kind === "request") return f.replace(/^(body|query|path|header)(\.|$)/, "");
  return f;
}

/** Issues about one object: kind "profile" / "settings" (no id), or e.g. kind "workout" + id "wo_ga". */
export function issuesAbout(issues, kind, id) {
  return (issues || []).filter((i) => i.where && i.where.kind === kind && (id === undefined || (i.where.id || null) === (id || null)));
}
