// App-wide state: the workspace as last read, the lock, the issues, the undo state, plus a tiny event bus.
// The browser keeps no copy of undo history and computes no workout (docs/architecture.md#the-parts): it re-reads from
// the API.
//
// Events (on(name, fn)): "workspace" (after any (re)load), "issues", "changes", "lock", "save" (saveState changed),
// "readonly" (boolean), "route", "sport-data" (a sport's key: its own data was read and is new, web/sports/index.js).

import * as api from "./api.js";
import { setUnits } from "./units.js";

export const state = {
  ws: null,               // the whole workspace document (GET /api/workspace)
  etag: null,
  readOnly: false,
  lock: null,             // GET /api/lock
  setup: null,            // GET /api/setup
  issues: [],             // GET /api/validate
  issueCounts: { errors: 0, warnings: 0 },
  changes: null,          // GET /api/changes
  saveState: "idle",      // idle | saving | saved | error
  savedAt: null,
  garminPending: null,    // QoL-4: GET /api/garmin/status pending_changes (null until WP12)
  garminStatus: null,     // QoL-14: the whole GET /api/garmin/status answer (read from the app's own files, never Garmin)
  loadError: null,
};

const subs = new Map();
export function on(name, fn) {
  if (!subs.has(name)) subs.set(name, new Set());
  subs.get(name).add(fn);
  return () => subs.get(name).delete(fn);
}
export function emit(name, data) {
  (subs.get(name) || []).forEach((fn) => {
    try { fn(data); } catch (e) { console.error(e); }
  });
}

// ----------------------------------------------------------------------------- loading
let cache = {};

export async function loadWorkspace() {
  const gen = api.writeGeneration();
  const r = await api.get("/api/workspace");
  // A write completed while this read was on its way: the read is older than it (D-W84). Don't adopt its document or
  // etag; that write's own refresh (refreshAfterWrite) reads again. The first load has nothing newer to keep.
  if (state.ws && api.writeGeneration() !== gen) return state.ws;
  state.ws = r.workspace;
  state.etag = r.etag;
  setUnits(state.ws && state.ws.settings && state.ws.settings.units);      // QoL-15: km or miles on screen
  api.setEtag(r.etag);
  cache = {};
  setReadOnly(!!r.read_only);
  state.loadError = null;
  if (sports.of !== sportsOf()) await loadSports();
  emit("workspace", state.ws);
  return state.ws;
}

// ----------------------------------------------------------------------------- sports (WP17)
// GET /api/sports: the vocabulary of every installed sport (step types, end kinds, set kinds, units, session size, ...),
// which ones the athlete uses (profile.sports) and the default one. Read once, then only when the profile's sports or the
// default sport changed (`of`): a second request after every save would hold back the redraw while someone types. No
// screen can be drawn without it, so the first read failing is a load error; a later one keeps what was read before.
let sports = { list: [], enabled: [], default: "", of: null };
const sportsOf = () => JSON.stringify([(state.ws.profile || {}).sports || null, (state.ws.settings || {}).default_sport || null]);

export function loadSports() {
  const of = sportsOf();
  return api.get("/api/sports").then((r) => { sports = { list: r.sports, enabled: r.enabled, default: r.default, of }; })
    .catch((e) => { e.handled = true; if (sports.of === null) throw e; });
}

/** The sport of a new item sent without one (the server's answer; before it, the workspace's own). */
export function defaultSport() {
  const ws = state.ws || {};
  return sports.default || (ws.settings && ws.settings.default_sport) || ((ws.workouts || [])[0] || {}).sport || "";
}

const NO_SPORT = { sport: "", units: [], set_kinds: [], speed_kinds: [], step_types: [], end_kinds: [], recovery_params: {},
  closing_step_type: "", target_kinds: [], profile_pace_keys: [], size_kinds: [], session_fields: [], fill: "none",
  halfway: false, max_repeat_depth: 1, block_kinds: {}, zone_modes: [], tools: false };
/** The vocabulary of a sport (the default sport when none is given); empty lists until it has loaded. */
export function sportInfo(key) {
  const k = key || defaultSport();
  return sports.list.find((s) => s.sport === k) || NO_SPORT;
}

/** The sports the athlete uses, in their order. With one, every screen is that sport's alone. */
export const enabledSports = () => sports.enabled;
export const multiSport = () => sports.enabled.length > 1;
/** The sport of a set, zone, type, workout, plan or session. */
export const sportOf = (item) => (item && item.sport) || defaultSport();
/** The workouts a session can be made of: those of the sports the athlete uses, and `keep` (the one it has). */
export function pickableWorkouts(keep) {
  const on_ = sports.enabled;
  return ((state.ws && state.ws.workouts) || []).filter((w) => !on_.length || on_.includes(w.sport) || w.id === keep);
}

/** Zones in display order with both definitions resolved (GET /api/zones), cached until the next change. */
export function zoneRows() {
  if (!cache.zones) cache.zones = api.get("/api/zones").catch((e) => { cache.zones = null; throw e; });
  return cache.zones;
}

/** Workout types in display order (GET /api/types), cached until the next change. */
export function typesOrdered() {
  if (!cache.types) cache.types = api.get("/api/types").catch((e) => { cache.types = null; throw e; });
  return cache.types;
}

/** Any GET, cached until the next change (e.g. /api/calendar/instances). */
export function cachedGet(path) {
  if (!cache[path]) cache[path] = api.get(path).catch((e) => { delete cache[path]; throw e; });
  return cache[path];
}

// ----------------------------------------------------------------------------- selectors
const byId = (list, key, value) => (list || []).find((x) => x[key] === value) || null;
export const workoutById = (id) => byId(state.ws && state.ws.workouts, "id", id);
export const setById = (id) => byId(state.ws && state.ws.sets, "id", id);
export const planById = (id) => byId(state.ws && state.ws.plans, "id", id);
export const typeByKey = (key) => byId(state.ws && state.ws.types, "key", key);
export const zoneByKey = (key) => byId(state.ws && state.ws.zones, "key", key);
export const entryById = (id) => byId(state.ws && state.ws.calendar, "id", id);

/** The colour of a workout type (user data), with a neutral fallback. */
export function typeColor(key) {
  const tp = typeByKey(key);
  return (tp && tp.color) || "#CCCCCC";
}

/** Issues about one object (kind + optional id), from the last /api/validate. */
export function issuesFor(kind, id) {
  return api.issuesAbout(state.issues, kind, id);
}

// ----------------------------------------------------------------------------- read-only, saving, refresh
export function setReadOnly(value) {
  if (state.readOnly === value) return;
  state.readOnly = value;
  document.documentElement.classList.toggle("read-only", value);
  emit("readonly", value);
}

function setSaveState(s) {
  state.saveState = s;
  if (s === "saved") state.savedAt = new Date();
  emit("save", s);
}

let refreshTimer = null;
let issuesTimer = null;

/** After a write (or undo/redo/reload): re-read the workspace soon, the undo state, and the issues (debounced). */
export function refreshAfterWrite({ issuesDelay = 600 } = {}) {
  cache = {};
  clearTimeout(refreshTimer);
  refreshTimer = setTimeout(() => {
    loadWorkspace().catch(() => {});
    refreshChanges().catch(() => {});
  }, 60);
  clearTimeout(issuesTimer);
  issuesTimer = setTimeout(() => refreshIssues().catch(() => {}), issuesDelay);
}

export async function refreshIssues() {
  const r = await api.get("/api/validate");
  state.issues = r.issues || [];
  state.issueCounts = { errors: r.errors || 0, warnings: r.warnings || 0 };
  emit("issues", state.issues);
  return state.issues;
}

export async function refreshChanges() {
  state.changes = await api.get("/api/changes");
  emit("changes", state.changes);
  return state.changes;
}

export async function refreshLock() {
  state.lock = await api.get("/api/lock");
  setReadOnly(!!state.lock.read_only);
  emit("lock", state.lock);
  return state.lock;
}

/** QoL-4 placeholder: the "not on Garmin yet" count, from GET /api/garmin/status once WP12 builds it. */
let garminAvailable = true;
export async function refreshGarminPending() {
  if (!garminAvailable) return null;
  try {
    const st = await api.get("/api/garmin/status");
    state.garminPending = st.pending_changes || 0;
    state.garminStatus = st;
  } catch (e) {
    e.handled = true;
    if (e.kind === "not_implemented" || e.kind === "not_found") garminAvailable = false;
    state.garminPending = null;
    state.garminStatus = null;
  }
  emit("garmin", state.garminPending);
  return state.garminPending;
}

api.on("busy", (n) => { if (n > 0) setSaveState("saving"); });
api.on("write", () => {
  setSaveState("saved");
  refreshAfterWrite();
  if (garminAvailable) refreshGarminPending();
});
api.on("error", (err) => {
  if (err.write) setSaveState("error");
  // 423 is the workspace lock, except a Garmin login locked with the athlete's password (QoL-23,
  // architecture.md#athletes-and-logins)
  if (err.kind === "locked" && !(err.detail && err.detail.garmin)) setReadOnly(true);
});
api.on("etag", (tag) => { state.etag = tag; });
