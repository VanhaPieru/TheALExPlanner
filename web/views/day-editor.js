// The day editor (WP9): a session's workout, km, the linked block list of that day, strength, halfway and note, with
// the engine's live preview beside it. Opened from the calendar (click a session or an empty day, drop a library
// workout on a day); WP10's plan builder reuses it for plan days through a `host` (no date, a race kind, and the
// host's own save, delete and "save as a new workout"; plan days and sessions have the same format, D-W28). A past
// (frozen) session opens read-only with its snapshot, an Unfreeze button and the fields a frozen session still lets
// you edit (note, strength: D-W20).
//
// Everything is a draft until Save: one PUT (or POST for a new session) is one undoable change. The preview is
// POST /api/preview/workout on the draft; the browser computes nothing. The block list is what that preview answers
// (`blocks`: library rows, the day's changes, added rows, removed rows greyed with Restore).
//
// A day's changes are stored as overrides (per library block id), `removed`, `added` and, once a block is dragged,
// `local_blocks` (the day's own copy of the list: "own order", D-W102).
//
// WP10c: a day may hold several sessions (doubles, D-W188). Each session or plan day has an optional time of day
// (`slot`: am / pm, D-W190) that orders them and is never sent to Garmin; "+ Add session" saves this one and opens a new
// one on the same date (the plan builder's host: "+ Add day to this cell").
//
// WP17 M8 (user-guide.md#multisport-and-race-day): a session joined with others shows them in a strip above the form,
// one at a time (web/views/legs.js). "+ Then…" saves it and opens a new one after it; another leg is saved before it is
// left; Name, Move, Separate and Join with each save first, then make one undoable change. The gaps and
// "send the other legs" are part of the draft. The result {open: id} or {then: id} asks the caller to open the editor
// again.
//
// QoL-11 (Tier B): the quick add line at the top (views/quick-add.js) fills the draft from a typed shorthand.
//
// QoL-21 (D-W320, D-W328): a session's own *Start* time beside the AM / PM select (the calendar event's start; empty =
// the default of Settings' event_times, shown as the placeholder). Display only, like the slot: never sent to Garmin.

import { h, render, append, debounce } from "../components/dom.js";
import { t, fmtDate, fmtKm, fmtDuration, enumLabel, isoDate } from "../i18n.js";
import * as api from "../api.js";
import { state, on, entryById, typeByKey, workoutById, setById, planById, zoneByKey, sportInfo, sportOf, defaultSport, enabledSports, multiSport, pickableWorkouts } from "../state.js";
import { openDialog, confirmDialog, guardClose, toast } from "../components/dialog.js";
import { previewPane } from "../components/preview-pane.js";
import { numberInput, textInput, textArea, selectInput, durationInput, typedText, putTyped, setLocalIssue } from "../components/inputs.js";
import { field, showIssues, clearIssues, focusField, stopAtRefused } from "../components/fields.js";
import { blockRow, updateRow, showSummary, blockName, makeSortable, makeTreeSortable, moveInTree, moveItem, originBadge, canNest } from "../components/block-list.js";
import { setPicker, patternDefaults } from "../components/set-picker.js";
import { typeChip } from "../components/chips.js";
import { quickAdd } from "./quick-add.js";
import { stripDistance } from "../units.js";
import { defaultAfter, markMultiSport, showRefusal, focusAfterRemoval } from "./common.js";
import { noSetNote } from "./sports-common.js";
import { importExamples } from "./share-import.js";
import { doneSection } from "./planned-done.js";               // QoL-18: the Done section (what the watch recorded)
import { sportUI, sizeOf, sizeText, measuresKm, isOwnKind, ownBlockControls } from "../sports/index.js";
import { nextSport } from "../sports/combos.js";
import { calendarLegs, legStrip, menuButton, joinOrder, canBeLeg, legSports, legsOn, wholeName, aboutText, deleteQuestion, normGap } from "./legs.js";
import { openRaceDay } from "./race-day.js";
import { storedWatch } from "./changed-elsewhere.js";

const LAST_LEG_SPORT = "alex.multisport.last_sport";      // what "+ Then…" falls back on after the last of the usual order
const lastLegSport = () => { try { return localStorage.getItem(LAST_LEG_SPORT); } catch (e) { return null; } };
const MAX_LEGS = 9;

const clone = (x) => (x === undefined ? undefined : JSON.parse(JSON.stringify(x)));
const newId = () => `d${Math.random().toString(36).slice(2, 7)}`;

/** The time-of-day choices (D-W190): any time (no slot), AM, PM. */
export const slotOptions = () => [{ value: null, label: t("slot.any") }, { value: "am", label: t("slot.am_long") }, { value: "pm", label: t("slot.pm_long") }];
/** The small AM / PM tag of a chip or a cell (nothing without a slot). */
export const slotTag = (slot) => (slot === "am" || slot === "pm" ? h("span", { class: ["tag", "slot-tag", `slot-${slot}`], dataset: { slot } }, t(`slot.${slot}`)) : null);
/** Slot order of a day's sessions: AM, any time, PM (then a stable order). */
export const slotRank = (slot) => (slot === "am" ? 0 : slot === "pm" ? 2 : 1);

/** QoL-21: a typed start ("6:30", "0630", "06:30") as "HH:MM"; null when empty; undefined when it isn't a time. */
export function normTime(v) {
  const s = String(v ?? "").trim();
  if (!s) return null;
  const m = /^(\d{1,2})(?::|h|\.)?(\d{2})$/i.exec(s);
  if (!m || +m[1] > 23 || +m[2] > 59) return undefined;
  return `${m[1].padStart(2, "0")}:${m[2]}`;
}
const WEEKDAY_KEYS = ["sun", "mon", "tue", "wed", "thu", "fri", "sat"];     // Date.getDay() order
/** QoL-21 (D-W325): the default event start of a session on `date` with `slot` (Settings' event_times), as the
 * Start input's placeholder shows it: "06:30 (Tue)", "18:00 (PM)" or "all day". */
export function defaultStartText(date, slot) {
  const times = (state.ws && state.ws.settings && state.ws.settings.event_times) || {};
  const key = slot === "pm" ? "pm" : date ? WEEKDAY_KEYS[new Date(`${date}T12:00:00`).getDay()] : null;
  const v = key ? times[key] : null;
  if (!v) return t("day_editor.start_all_day");
  return `${v} (${key === "pm" ? t("slot.pm") : enumLabel("weekday", key)})`;
}
/** The day editor's Start input (QoL-21): a short text box; a typed "6:30" becomes "06:30". */
function startInput(value, onChange) {
  const c = textInput({ value: value || null, ariaKey: "day_editor.start", maxlength: 5 });
  c.input.classList.add("start-input");
  c.input.inputMode = "numeric";
  c.input.addEventListener("change", () => {
    const n = normTime(c.input.value);
    if (n !== undefined) c.set(n);
    c.input.setCustomValidity(n === undefined ? t("day_editor.start_invalid") : "");
    if (onChange) onChange(c.value());
  });
  /** The value to save: "HH:MM", null, or the typed text when it isn't a time (the server refuses it, on this field). */
  c.value = () => { const n = normTime(c.input.value); return n === undefined ? c.input.value.trim() : n; };
  c.hint = (date, slot) => { c.input.placeholder = defaultStartText(date, slot); };
  return c;
}

/** The session's name as the calendar shows it: the engine's name without the Garmin prefix and the trailing km. */
export function shortName(name) {
  const prefix = (state.ws && state.ws.settings && state.ws.settings.garmin_prefix) || "";
  let n = String(name || "");
  if (prefix && n.startsWith(prefix)) n = n.slice(prefix.length);
  return stripDistance(n);
}

function findBlock(blocks, id) {
  for (const b of blocks || []) {
    if (b.id === id) return b;
    const hit = b.kind === "repeat" ? findBlock(b.blocks, id) : null;
    if (hit) return hit;
  }
  return null;
}

/** Remove the block with this id from a (nested) list; true when found. */
function dropBlock(blocks, id) {
  const i = blocks.findIndex((b) => b.id === id);
  if (i >= 0) { blocks.splice(i, 1); return true; }
  return blocks.some((b) => b.kind === "repeat" && b.blocks && dropBlock(b.blocks, id));
}

function applyPatch(target, patch) {
  for (const [k, v] of Object.entries(patch)) {
    if (v === null || v === undefined) delete target[k];
    else target[k] = v;
  }
}

/** The day's resolved root blocks from the preview rows, as a day-local copy (removed blocks left out). */
function localFromRows(rows) {
  const gone = new Set(rows.filter((r) => r.origin === "removed").map((r) => r.block.id));
  const strip = (b) => {
    const c = clone(b);
    if (c.kind === "repeat") c.blocks = (c.blocks || []).filter((x) => !gone.has(x.id)).map(strip);
    return c;
  };
  return rows.filter((r) => r.depth === 0 && r.origin !== "removed").map((r) => strip(r.block));
}

/** The preview rows as a tree: [{row, children: [node...]}] (a repeat's blocks are its children). */
function rowTree(rows) {
  const out = [];
  const open = [];                                        // the last node at each depth
  for (const row of rows) {
    const node = { row, children: [] };
    open.length = row.depth;
    if (row.depth === 0) out.push(node);
    else if (open[row.depth - 1]) open[row.depth - 1].children.push(node);
    open[row.depth] = node;
  }
  return out;
}

/** The workout picker's options: the sports in use, grouped by sport when there is more than one (`legs`: only those
 *  whose sessions can be joined). */
function workoutOptions(keep, legs = false) {
  const list = pickableWorkouts(keep).filter((w) => !legs || w.id === keep || canBeLeg(sportOf(w)));
  if (!multiSport()) return list.map((w) => ({ value: w.id, label: w.name }));
  const order = enabledSports();
  const rank = (w) => { const i = order.indexOf(sportOf(w)); return i < 0 ? order.length : i; };
  return list.slice().sort((a, b) => rank(a) - rank(b)).map((w) => ({ value: w.id, label: w.name, group: enumLabel("sport", sportOf(w)) }));
}

const cleanOverrides = (ov) => Object.fromEntries(Object.entries(ov || {}).filter(([, v]) => v && Object.keys(v).length));

/** A stored session (or plan day) as the editor's draft. */
const draftOf = (e) => ({
  workout: e.workout, km: e.km ?? null, duration: e.duration || null, overrides: clone(e.overrides) || {}, removed: clone(e.removed) || [],
  added: clone(e.added) || [], local_blocks: clone(e.local_blocks) || null, strength: e.strength || null,
  note: e.note || null, halfway: e.halfway === undefined ? null : e.halfway, date: e.date,
  race: e.race || null, slot: e.slot || null, start: e.start || null,
});

const slotText = (slot) => t(slot ? `slot.${slot}_long` : "slot.any");
/** What the editor writes of a session, a line each, for the question when it was changed elsewhere (changed-elsewhere.js):
 *  `day` = {entry, legs: [{id, workout, gap}] in their order ([] for a session on its own), sendRest}. */
const dayWatchFields = ({ entry: e, legs = [], sendRest }) => {
  const w = workoutById(e.workout);
  const nameOf = (id) => (workoutById(id) || {}).name || id;
  const halfway = e.halfway === null || e.halfway === undefined ? null : e.halfway;
  const changes = { overrides: cleanOverrides(e.overrides), removed: e.removed, added: e.added, local: e.local_blocks };
  return [
    { key: "workout", label: t("day_editor.workout"), value: e.workout, text: w ? w.name : e.workout },
    { key: "size", label: t(e.duration ? "day_editor.duration" : "day_editor.km"), value: [e.km ?? null, e.duration || null], text: sizeText(e) },
    { key: "date", label: t("day_editor.date"), value: e.date, text: e.date ? fmtDate(e.date) : "" },
    { key: "slot", label: t("day_editor.slot"), value: e.slot, text: slotText(e.slot) },
    { key: "start", label: t("day_editor.start"), value: e.start, text: e.start },
    { key: "race", label: t("day_editor.race"), value: e.race, text: e.race ? enumLabel("race_kind", e.race) : t("day_editor.race_none") },
    { key: "blocks", label: t("day_editor.blocks"), value: changes },
    { key: "phase", label: t("day_editor.strength"), value: e.strength, text: e.strength },
    { key: "halfway", label: t("day_editor.halfway"), value: halfway, text: halfway === null ? "" : t(halfway ? "common.yes" : "common.no") },
    { key: "note", label: t("day_editor.note"), value: e.note, text: e.note },
    ...legs.map((leg, i) => ({ key: `leg_${leg.id}`, label: `${nameOf(leg.workout)} (${t("changed.leg")})`, value: true, at: i })),
    { key: "order", label: t("changed.legs_order"), value: legs.map((leg) => leg.id), order: true },
    ...legs.slice(0, -1).map((leg, i) => ({ key: `leg_${leg.id}.gap`, label: t("multisport.gap", { n: i + 1 }), value: normGap(leg.gap) || null, text: leg.gap })),
    { key: "send_rest", label: t("multisport.send_rest"), value: !!sendRest, text: t(sendRest ? "common.yes" : "common.no") },
  ];
};
/** The session with what the whole holds, as the watch reads it; null when it is gone. */
const withLegs = (entry, legs) => (entry ? { entry, legs: legs.map((e) => ({ id: e.id, workout: e.workout, gap: (e.multi && e.multi.gap) || "" })),
  sendRest: !!(legs[0] && legs[0].multi && legs[0].multi.send_rest) } : null);
const goneToast = (name) => toast(t("changed.closed", { name }), { kind: "warn" });

/**
 * openDayEditor({entry (an existing session) | date + workout (a new one), sport (whose workouts a new one starts
 * with), focusPath})
 * -> Promise of the saved / deleted result: {saved: entry, add?} | {deleted: id} | {unfrozen: entry} | null (cancelled).
 * openDayEditor({then: id}) makes the session that comes after that one (WP17 M8; a plan host: with `host`), and saving
 * it joins the two. {open: id} / {then: id}: open the editor again, on that leg / after it.
 * `add` (WP10c): "+ Add session" was pressed: the caller opens a new session on that date (a plan host: `true`, a new
 * day in the same cell; shown only when the host has `addAnother`).
 *
 * Plan days (WP10): openDayEditor({entry: the plan day or null, workout, km, host}) where host = {title, context
 * (text shown under the fields), persist(fields) -> the saved day (throws an ApiError whose issues use the editor's
 * paths: "km", "blocks.b3.params.reps"), saveAs(savedDay, name) -> {workout}, remove() -> true when deleted}. The
 * date field is left out and a race kind (none / final / tune-up) is shown; `fields` holds the day's own fields
 * (workout, sport, km or duration, overrides, removed, added, local_blocks, strength, note, halfway, race).
 */
export function openDayEditor(o = {}) {
  const host = o.host || null;
  const existing = o.entry ? clone(o.entry) : null;
  if (!host && existing && (existing.frozen || state.readOnly)) return openFrozen(existing);
  // WP17 M8: where the joined sessions are read and written (the plan builder's host brings its own)
  const store = host ? host.legs : calendarLegs;
  const prior = !existing && o.then && store ? store.find(o.then) : null;
  let thenAfter = prior ? prior.id : null;                 // "+ Then…": the one this new session comes after
  const offered = pickableWorkouts().filter((w) => !prior || canBeLeg(sportOf(w)));
  const wanted = prior ? nextSport(sportOf(prior), legSports(), lastLegSport()) : o.sport || defaultSport();
  const first = offered.find((w) => sportOf(w) === wanted) || offered[0] || state.ws.workouts[0];
  const wo0 = workoutById(existing ? existing.workout : o.workout) || first;
  let current = existing;                                  // the stored session once it exists
  let written = null;                                      // what this editor saved (current also follows a change made elsewhere)
  const date0 = existing ? existing.date : prior ? prior.date : o.date;
  const draft = existing ? draftOf(existing) : {
    workout: wo0.id, km: null, duration: null, overrides: {}, removed: [], added: [], local_blocks: null, strength: null, note: null,
    halfway: null, date: date0, race: null, slot: (prior ? prior.slot : o.slot) || null, start: null,
  };
  let pending = true;                                      // re-render the block list when the next preview arrives

  // ---------------------------------------------------------------- the sport and the size (WP17)
  const sportNow = () => sportOf(workoutById(draft.workout));
  /** Which size fields the session has (km, duration) and whether it needs one. */
  const size = () => sizeOf(sportNow(), workoutById(draft.workout));
  /** The size as it is saved: only the fields its sport has, and only one of the two. */
  const sizeFields = () => {
    const s = size();
    if (s.km && typeof draft.km === "number") return { km: draft.km };
    return s.duration && draft.duration ? { duration: draft.duration } : {};
  };
  /** A typed size that can't be read, or the one the sport's sessions need that isn't there. */
  const sizeMissing = () => {
    const s = size();
    if ((s.km && draft.km === undefined) || (s.duration && draft.duration === undefined)) return true;
    return s.required && !(s.km && s.duration) && !Object.keys(sizeFields()).length;
  };
  /** What the sport of the workout has: a value typed for a sport that has the field stays in the draft (it is there again
   *  when the workout goes back to that sport) but is neither previewed nor saved while the sport hasn't got it. */
  const halfwayNow = () => (sportInfo(sportNow()).halfway ? draft.halfway : null);
  const phaseNow = () => (sportUI(sportNow()).day.phases ? draft.strength : null);
  const hadPhase = !!draft.strength;                        // the picker stays while this editor is open
  /** The field defaultSize filled, until something is typed there: another sport starts with its own. */
  let defaulted = null;
  // each sport's own size while the dialog is open (value and which box): a typed size is never carried to another
  // sport, and going back to one finds it again (what couldn't be read too)
  const sizes = new Map();
  let sizeSport = sportNow();
  let unread = null;                                       // the box texts to put back after a switch
  const switchSize = () => {
    const sport = sportNow();
    if (sport === sizeSport) return;
    sizes.set(sizeSport, { km: draft.km, duration: draft.duration, defaulted,
      kmText: draft.km === undefined ? typedText(kmIn.input) : null, durationText: draft.duration === undefined ? durationIn.input.value : null });
    const own = sizes.get(sport) || { km: null, duration: null, defaulted: null };
    draft.km = own.km; draft.duration = own.duration; defaulted = own.defaulted;
    unread = own;
    sizeSport = sport;
  };
  /** A session that needs a size and has none starts from the sport's, in its first kind of size. */
  const defaultSize = (km) => {
    const s = size();
    if (!s.required || Object.keys(sizeFields()).length) return;
    const d = sportUI(sportNow()).sizeDefault();
    const timed = s.duration && (!s.km || sportInfo(sportNow()).size_kinds[0] === "time");
    if (timed) draft.duration = d.duration; else draft.km = km ?? d.km;
    defaulted = timed ? "duration" : "km";
  };
  if (!existing) { if (typeof o.km === "number") draft.km = o.km; defaultSize(); }

  // ---------------------------------------------------------------- controls
  /** Is this session one of several joined (or about to be)? */
  const inLegs = () => !!thenAfter || !!(current && store && store.legs(store.find(current.id) || current).length);
  const workoutSel = selectInput({
    options: workoutOptions(draft.workout, inLegs()), value: draft.workout, ariaKey: "day_editor.workout",
    onChange: (v) => {
      if (v === draft.workout) return;
      forgetLines();
      draft.workout = v; draft.overrides = {}; draft.removed = []; draft.added = []; draft.local_blocks = null;
      sportChanged();
      refresh(true);
    },
  });
  markMultiSport(workoutSel.el);
  // with a km and a duration (a sport that takes either), typing one clears the other
  const kmOpts = { value: draft.km, min: 0.5, max: 300, step: 0.5, ariaKey: "day_editor.km", distance: true, allowEmpty: false,
    onInput: (v) => { draft.km = v; defaulted = null; if (size().duration && v !== null) { draft.duration = null; durationIn.set(null); } refresh(false); },
    onChange: (v) => { draft.km = v; refresh(false); } };
  const kmIn = numberInput(kmOpts);
  const durationOpts = { value: draft.duration, ariaKey: "day_editor.duration",
    onInput: (v) => { draft.duration = v; defaulted = null; if (size().km && v !== null) { draft.km = null; kmIn.set(null); } refresh(false); },
    onChange: (v) => { draft.duration = v; refresh(false); } };
  const durationIn = durationInput(durationOpts);
  const workoutField = field({ labelKey: "day_editor.workout", control: workoutSel, path: "workout" });
  const kmField = field({ labelKey: "day_editor.km", control: kmIn, path: "km" });
  const durationField = field({ labelKey: "day_editor.duration", control: durationIn, path: "duration" });
  /** The size fields shown say something readable (an unreadable text never reaches the draft, so they are asked), and
   *  there is a size where one is needed; else the field says so and takes the focus. */
  const badSizes = () => {
    const s = size();
    return [s.km ? kmIn : null, s.duration ? durationIn : null].filter((c) => c && !c.valid());
  };
  const sizeOk = () => {
    const bad = badSizes();
    if (bad.length) bad[0].focus();
    return !bad.length && !sizeMissing();
  };
  const sizeRow = h("div", { class: "grid2" }, workoutField, kmField);
  // a sport with both sizes: under the one left empty, what the other comes to ("~35 km", "~1h26")
  const aboutKm = h("p", { class: "small muted field-help", hidden: true, dataset: { role: "about-km" } });      // (hidden while empty:
  const aboutTime = h("p", { class: "small muted field-help", hidden: true, dataset: { role: "about-time" } });  //  it would take its space)
  kmField.appendChild(aboutKm);
  durationField.appendChild(aboutTime);
  const drawAbout = (res) => {
    const s = size();
    const both = s.km && s.duration;
    const total = (steps) => (steps || []).reduce((n, x) => n + (x.km || 0), 0);
    const km = both && res && draft.duration && !draft.km ? total(res.steps) : 0;
    const sec = both && res && draft.km && !draft.duration ? res.est_duration_sec : 0;
    aboutKm.textContent = km ? t("day_editor.about", { value: fmtKm(km, 0) }) : "";
    aboutTime.textContent = sec ? t("day_editor.about", { value: fmtDuration(sec) }) : "";
    aboutKm.hidden = !km;
    aboutTime.hidden = !sec;
    durationIn.estimate(both ? null : res && res.est_duration_sec);     // what the session lasts when none is typed
  };
  /** The size fields of the workout's sport beside the workout, its first kind of size first. */
  const drawSize = () => {
    const s = size();
    kmOpts.allowEmpty = !(s.required && !s.duration);
    durationOpts.allowEmpty = !(s.required && !s.km);
    const fields = [s.km ? kmField : null, s.duration ? durationField : null];
    if (sportInfo(sportNow()).size_kinds[0] === "time") fields.reverse();
    for (const f of [kmField, durationField]) if (!fields.includes(f)) f.remove();
    let before = workoutField;                             // (the workout's own field stays put: it may have the focus)
    for (const f of fields.filter(Boolean)) { if (before.nextSibling !== f) before.after(f); before = f; }
    sizeRow.className = s.km && s.duration ? "grid3 size-row" : "grid2";
  };
  const dateIn = textInput({ type: "date", value: draft.date, ariaKey: "day_editor.date", onChange: (v) => { draft.date = v; sayDate(); drawOthers(); drawStartHint(); refresh(false); } });
  const sayDate = () => setLocalIssue(dateIn.input, host || draft.date ? null : t("day_editor.date_needed"));
  /** A session needs its date: without one the save stops there. */
  const dateOk = () => {
    if (host || draft.date) return true;
    sayDate();
    dateIn.focus();
    return false;
  };
  const halfwayOptions = () => {
    const w = workoutById(draft.workout);
    return [{ value: null, label: t("day_editor.default_value", { value: w && w.halfway ? t("common.yes") : t("common.no") }) },
      { value: true, label: t("common.yes") }, { value: false, label: t("common.no") }];
  };
  const halfwaySel = selectInput({ options: halfwayOptions(), value: draft.halfway, ariaKey: "day_editor.halfway", onChange: (v) => { draft.halfway = v; refresh(false); } });
  const halfwayField = field({ labelKey: "day_editor.halfway", control: halfwaySel, path: "halfway" });
  const strengthSel = strengthSelect(draft.strength, (v) => { draft.strength = v; });
  const strengthField = field({ labelKey: "day_editor.strength", control: strengthSel, path: "strength" });
  const noteIn = textArea({ value: draft.note, ariaKey: "day_editor.note", rows: 2, onChange: (v) => { draft.note = v; } });
  const raceSel = host ? selectInput({ ariaKey: "day_editor.race", value: draft.race, onChange: (v) => { draft.race = v; },
    options: [{ value: null, label: t("day_editor.race_none") }, { value: "final", label: enumLabel("race_kind", "final") },
      { value: "tune_up", label: enumLabel("race_kind", "tune_up") }] }) : null;
  const afterSel = selectInput({ options: [], ariaKey: "day_editor.add_after" });
  const slotSel = selectInput({ options: slotOptions(), value: draft.slot, ariaKey: "day_editor.slot", onChange: (v) => { draft.slot = v; drawStartHint(); } });
  // QoL-21: a session's own calendar event start (plan days have none: a plan doesn't know the athlete's mornings)
  const startIn = host ? null : startInput(draft.start, (v) => { draft.start = v; });
  const drawStartHint = () => { if (startIn) startIn.hint(draft.date, draft.slot); };
  /** The other sessions of the date (a double day, D-W188), in the day's order. */
  const othersBox = h("div", { class: "others-box" });
  /** Drawn again when the date changes and when the workspace is read again (a session just saved by "+ Add session"). */
  const drawOthers = () => render(othersBox, othersNode());
  const othersNode = () => {
    if (host || !draft.date) return null;
    const legs = new Set(legItems().map((e) => e.id));
    const others = (state.ws.calendar || []).filter((e) => e.date === draft.date && (!existing || e.id !== existing.id) && !legs.has(e.id))
      .sort((a, b) => slotRank(a.slot) - slotRank(b.slot) || (a.id < b.id ? -1 : 1));
    if (!others.length) return null;
    const list = others.map((e) => `${e.slot ? `${t(`slot.${e.slot}`)} ` : ""}${(workoutById(e.workout) || {}).name || e.workout} ${sizeText(e)}`).join(", ");
    return h("p", { class: "small muted", dataset: { role: "also-on-day" } }, t("day_editor.also_on_day", { list }));
  };

  const pane = previewPane({ kind: "workout", typeLookup: (k) => typeByKey(k), sport: () => sportNow(), onIssues: (issues) => {
    // the time a new ride starts with is too short for this workout: take the shortest that fits instead of refusing
    const fit = defaulted === "duration" ? sportUI(sportNow()).sizeThatFits(issues) : null;
    if (fit && fit !== draft.duration) {
      const clean = asText() === baseline;                 // nobody typed it: still nothing to lose
      draft.duration = fit; durationIn.set(fit); if (clean) baseline = asText();
      refresh(false); return;
    }
    showIssues(form, issues);
    if (pane.last) shown = pane.last.blocks || [];
    drawAbout(pane.last);
    if (pending && pane.last) { pending = false; drawBlocks(); } else if (pane.last) updateRows();
    leaveRemoved();                                        // (a round left empty can't be built: its list stays as it was)
    watchers.forEach((fn) => fn(pane.last));
  } });
  const previewSize = () => { const s = size(); return s.km && !s.duration ? { km: draft.km ?? 0 } : sizeFields(); };
  /** The blocks this day holds itself (its own list, else the ones it adds). */
  const dayBlocks = () => draft.local_blocks || draft.added.map((a) => a.block);
  const req = () => ({ workout: draft.workout, ...previewSize(), date: draft.date || undefined, overrides: cleanOverrides(draft.overrides),
    removed: draft.removed, added: draft.added, local_blocks: draft.local_blocks, halfway: halfwayNow(), leg: inLegs() || undefined, ...sportUI(sportNow()).blocks.extras(dayBlocks()) });
  /** The lines are another workout's, or the library's again: what was typed in their fields goes with them. */
  const forgetLines = () => sportUI(sportNow()).blocks.typing.forget(ed, null);
  let quickBox = null;                                     // the quick add line, made further down
  const refresh = (structural) => {
    if (quickBox) quickBox.sync();                         // its example follows the workout's sport
    drawLegs();
    if (sizeMissing()) return;
    if (structural) { pending = true; pane.now(req()); } else pane.update(req());
  };

  // ---------------------------------------------------------------- the block list
  const blocksBox = h("div", { class: "day-blocks" });
  const linkedNote = h("p", { class: "callout small" });
  let shown = [];                                          // the rows of the last preview that could be built
  const rows = () => shown;

  const libBlock = (id) => findBlock((workoutById(draft.workout) || {}).blocks, id);
  const startLocal = () => {
    if (draft.local_blocks) return;
    draft.local_blocks = localFromRows(rows());
    draft.overrides = {}; draft.removed = []; draft.added = [];
  };
  const patchBlock = (row, patch) => {
    const id = row.block.id;
    if (draft.local_blocks) { const b = findBlock(draft.local_blocks, id); if (b) applyPatch(b, patch); }
    else if (row.origin === "added") {
      for (const a of draft.added) { const b = findBlock([a.block], id); if (b) { applyPatch(b, patch); break; } }
    } else {
      const ov = { ...(draft.overrides[id] || {}) };
      applyPatch(ov, patch);
      if (Object.keys(ov).length) draft.overrides[id] = ov; else delete draft.overrides[id];
      markChanged(id);
    }
    if (row.block.kind !== "set") patchShown(row, patch);
    refresh(false);
  };
  /** The row itself follows a change at once: its values (a cleared one is the library's again) and, where the sport has
   *  words of its own for it, its text. A set's line is the engine's, so it waits for the list's next redraw. */
  const patchShown = (row, patch) => {
    const id = row.block.id;
    const lib = draft.local_blocks || row.origin === "added" ? {} : libBlock(id) || {};
    const values = Object.fromEntries(Object.entries(patch).map(([k, v]) => [k, v ?? lib[k]]));
    const live = shown.find((r) => r.block.id === id);
    for (const r of new Set([row, live])) if (r) applyPatch(r.block, values);
    refreshText(row.block);
  };
  const refreshText = (b) => {
    const at = placeOf(b.id);
    const node = blocksBox.querySelector(`[data-block="${CSS.escape(b.id)}"] > .blockline .summary`);
    if (node && sportUI(at.sport).blocks.text(b, at)) showSummary(node, b, at);
  };
  /** Where a row is, as a sport's own words and editor get it (web/sports/index.js `at`). */
  const placeOf = (id) => {
    const open = [];
    for (const r of shown) {
      open.length = r.depth;
      if (r.block.id === id) return { ...summaryCtx(), item: workoutById(draft.workout), parent: open[r.depth - 1] || null, depth: r.depth };
      open[r.depth] = r.block;
    }
    return { ...summaryCtx(), item: workoutById(draft.workout), parent: null, depth: 0 };
  };
  /** Show "changed today" and "back to the library value" on a row at once (the list itself is redrawn on the next
   * structural change, so the field being typed in keeps its focus). */
  const markChanged = (id) => {
    const el = blocksBox.querySelector(`[data-block="${CSS.escape(id)}"]`);
    if (!el) return;
    const changed = !!draft.overrides[id];
    const line = el.querySelector(":scope > .blockline");
    el.classList.toggle("changed", changed);
    const badge = line.querySelector(".tag.origin-changed");
    if (changed && !badge) line.insertBefore(originBadge("changed"), line.querySelector(".actions"));
    if (!changed && badge) badge.remove();
    let actions = line.querySelector(".actions");
    const reset = line.querySelector(".reset-block");
    if (changed && !reset) {
      if (!actions) { actions = h("span", { class: "actions" }); line.appendChild(actions); }
      actions.prepend(resetButton(id));
    }
    if (!changed && reset) reset.remove();
  };
  const resetButton = (id) => h("button", { type: "button", class: "btn small reset-block", onclick: () => { delete draft.overrides[id]; sportUI(sportNow()).blocks.typing.forget(ed, id); refresh(true); } }, t("day_editor.reset_block"));
  const patchSet = (row, v) => {
    const lib = libBlock(row.block.id);
    const own = draft.local_blocks || row.origin === "added";
    if (own) return patchBlock(row, { set: v.set, params: v.params });
    patchBlock(row, { set: lib && lib.set === v.set ? null : v.set, params: v.params });
  };
  const removeBlock = (row) => {
    const id = row.block.id;
    const { blocks } = sportUI(sportNow());
    blocks.typing.forget(ed, id);
    if (blocks.collapsed) {
      const { parent } = placeOf(id);
      const beside = parent ? (parent.blocks || []).filter((b) => !draft.removed.includes(b.id)) : rootsNow();
      afterRemoval = { next: beside[beside.findIndex((b) => b.id === id) + 1], inside: parent };
    }
    if (draft.local_blocks) dropBlock(draft.local_blocks, id);
    else if (row.origin === "added") draft.added = draft.added.filter((a) => !findBlock([a.block], id));
    else { draft.removed = [...draft.removed, id]; delete draft.overrides[id]; }
    refresh(true);
  };
  /** The day's blocks in its own order, without the ones it leaves out (the top level). */
  const rootsNow = () => rows().filter((r) => r.depth === 0 && r.origin !== "removed").map((r) => r.block);
  /** Add blocks to this day (without ids: they get their own), one or several, where "Add after" points or at the end of
   *  the repeat `into` (`how`: {at: "start" | "end", before: id, open: false}). False when the sport doesn't let one go
   *  that deep. */
  const addBlocks = (blocks, into = null, how = {}) => {
    const depth = into ? placeOf(into.id).depth + 1 : 0;
    if (!blocks.every((b) => canNest(b, depth, sportInfo(sportNow()).max_repeat_depth))) return false;
    const withId = (b) => ({ id: newId(), ...b, ...(b.blocks ? { blocks: b.blocks.map(withId) } : {}) });
    const added = blocks.map(withId);
    if (!added.length) return true;
    const siblings = into ? (into.blocks || []).filter((b) => !draft.removed.includes(b.id)) : rootsNow();
    const before = how.before ? siblings.findIndex((b) => b.id === how.before) : -1;
    const ahead = before >= 0 ? siblings.slice(0, before) : siblings;     // the blocks the new ones go after
    if (into && !ahead.length) startLocal();               // nothing in it to be placed after: the day keeps its own list
    const own = into && [...(draft.local_blocks || []), ...draft.added.map((a) => a.block)].map((b) => findBlock([b], into.id)).find(Boolean);
    const last = () => (siblings.length ? siblings[siblings.length - 1].id : null);
    const after = into || before >= 0 ? (ahead.length ? ahead[ahead.length - 1].id : null)
      : how.at === "start" ? null : how.at === "end" ? last()
        : sportUI(sportNow()).blocks.addAfter ? afterSel.get() : defaultAfter(siblings, sportNow());
    if (own) {
      const at = how.before ? (own.blocks || []).findIndex((b) => b.id === how.before) : -1;
      own.blocks = [...(own.blocks || [])];
      own.blocks.splice(at >= 0 ? at : own.blocks.length, 0, ...added);
    } else if (draft.local_blocks) {
      const i = after ? draft.local_blocks.findIndex((b) => b.id === after) : -1;
      draft.local_blocks.splice(i + 1, 0, ...added);
    } else draft.added = [...draft.added, ...added.map((block) => ({ after: after || null, block }))];
    openId = added.length === 1 && added[0].kind !== "repeat" && how.open !== false ? added[0].id : null;
    refresh(true);
    return true;
  };

  // ---------------------------------------------------------------- what a sport's own file gets (web/sports/index.js `ed`)
  let afterRemoval = null;                                 // where the focus goes once the list is drawn without a removed line
  let openId = null;                                       // the open block, where a sport's blocks read as their text
  const watchers = [];                                     // onPreview functions of the block list
  const ed = {
    day: true,
    get sport() { return sportNow(); },
    get ui() { return sportUI(sportNow()); },
    get item() { return workoutById(draft.workout); },
    preview: () => pane.last,
    onPreview: (fn) => { watchers.push(fn); fn(pane.last); },
    patch: (b, values) => { const row = shown.find((r) => r.block.id === b.id); if (row) patchBlock(row, values); },     // a sport's own fields
    set: () => { throw new Error("a day has no workout fields of its own"); },
    add: (blocks, into, how) => addBlocks(blocks, into, how),
    blocks: () => [...rows().filter((r) => r.origin !== "removed").map((r) => r.block), ...dayBlocks()],
    close: () => { openId = null; drawBlocks(); },
    open: (id) => { openId = id; drawBlocks(); },
    redraw: () => drawBlocks(),
    typing: () => {},
    noSet: () => showNoSet(noSetNote({ sport: sportNow(), addExamples: (examples) => importExamples(examples, { navigate: false }) })),
  };
  const noSetBox = h("div", { hidden: true });             // (an empty box would still take its space)
  const showNoSet = (note) => { noSetBox.hidden = !note; render(noSetBox, note); };
  const noSetGone = () => { if ((state.ws.sets || []).some((s) => sportOf(s) === sportNow())) showNoSet(null); };
  /** Open a block's fields (closing the one that was open), or close it; the focus follows. */
  const toggle = (id) => {
    openId = openId === id ? null : id;
    drawBlocks();
    const el = blocksBox.querySelector(`[data-block="${CSS.escape(id)}"]`);
    const fields = openId && el && (el.querySelector(":scope > .blockline ~ * [data-autofocus]") || el.querySelector(":scope > .blockline ~ * :is(input, select, textarea)"));
    const to = fields || (el && el.querySelector(".row-toggle"));
    if (to) to.focus();
  };

  const stepControls = (row) => {
    const b = row.block;
    const ctl = [];
    const labelled = (labelKey, node) => h("label", { class: "small inline-field" }, t(labelKey), node);
    const num = (key, labelKey, o2 = {}) => {
      const c = numberInput({ value: b[key], min: 0, ariaKey: labelKey, ...o2, onChange: (v) => { if (v !== undefined) patchBlock(row, { [key]: v }); } });
      ctl.push(labelled(labelKey, c.el));
    };
    if (b.ends === "Distance") num("km", "day_editor.step_km", { step: 0.1, distance: true });
    else if (b.ends === "Lap button" && measuresKm(sportInfo(sportNow()))) num("lap_km", "day_editor.step_lap_km", { step: 0.1, distance: true });
    else if (b.ends === "Fill") num("share", "day_editor.step_share", { step: 0.1, min: 0.1 });
    else if (b.ends === "Time") {
      ctl.push(labelled("day_editor.step_time", textInput({ value: b.time, ariaKey: "day_editor.step_time", placeholder: "m:ss", onChange: (v) => patchBlock(row, { time: v }) }).el));
    }
    const listed = !!draft.local_blocks || row.origin === "added";
    ctl.push(...sportUI(sportNow()).blocks.fields(b, { ...placeOf(b.id), library: listed ? null : libBlock(b.id) }, ed));
    ctl.push(labelled("day_editor.step_note", textInput({ value: b.note, ariaKey: "day_editor.step_note", onChange: (v) => patchBlock(row, { note: v }) }).el));
    return h("div", { class: "row block-edit" }, ctl);
  };

  const setsNow = () => (state.ws.sets || []).filter((s) => sportOf(s) === sportNow());
  const editorFor = (row, at) => {
    const b = row.block;
    if (row.origin === "removed") return null;
    const listed = !!draft.local_blocks || row.origin === "added";          // the day's own block, not a change to the library's
    const own = sportUI(at.sport).blocks.editor(b, { ...at, library: listed ? null : libBlock(b.id), typed: listed ? b : draft.overrides[b.id] || {} }, ed);
    if (own) return own;
    if (isOwnKind(b.kind)) {
      return h("div", { class: "row block-edit" }, ownBlockControls(b, sportInfo(sportNow()).block_kinds[b.kind], (name, v) => patchBlock(row, { [name]: v })));
    }
    if (b.kind === "set") {
      const lib = libBlock(b.id);
      const ownList = draft.local_blocks || row.origin === "added";
      const typed = ownList ? b.params : (draft.overrides[b.id] || {}).params || null;
      const libSet = lib && !ownList ? lib : b;
      const ph = { ...patternDefaults(setById(libSet.set)), ...(libSet.params || {}) };
      return setPicker({
        sets: setsNow(), value: { set: b.set, params: typed }, placeholders: ownList ? undefined : ph, path: `blocks.${b.id}.`,
        onChange: (v) => patchSet(row, v), onInput: (v) => patchSet(row, v),
      }).el;
    }
    if (b.kind === "repeat") {
      return h("div", { class: "row block-edit" }, numberInput({ value: b.reps, min: 1, max: 100, integer: true, ariaKey: "day_editor.repeat_reps",
        onChange: (v) => { if (v) patchBlock(row, { reps: v }); } }).el);
    }
    return stepControls(row);
  };
  // what blockSummary needs to show names, not keys (zone, set), and a pattern's defaults (same as the workout builder)
  const summaryCtx = () => {
    const w = workoutById(draft.workout);
    const tp = w ? typeByKey(w.type) : null;
    return {
      targetName: (k) => (zoneByKey(k) || {}).name || k,
      setName: (id) => (setById(id) || {}).name || id,
      setDefaults: (id) => patternDefaults(setById(id)),
      typeDefaultZone: tp ? tp.default_zone : null,
      sport: sportNow(),
      preview: () => pane.last,
      // sized by time first and no km typed: the rows say their minutes rather than their km
      timed: sportInfo(sportNow()).size_kinds[0] === "time" && typeof draft.km !== "number",
    };
  };
  /** The rows after another preview of the same list: their text and size, without touching their fields. */
  const updateRows = () => {
    for (const row of shown) {
      const node = blocksBox.querySelector(`[data-block="${CSS.escape(row.block.id)}"]`);
      if (node) updateRow(node, row.block, { ...placeOf(row.block.id), km: row.km, sec: row.sec }, row.name);
    }
  };
  const rowNode = (row, extraChildren, parent = null) => {
    const b = row.block;
    const at = { ...summaryCtx(), item: workoutById(draft.workout), parent, depth: row.depth };
    const folds = sportUI(at.sport).blocks.collapsed && b.kind !== "repeat" && row.origin !== "removed";
    const actions = [];
    if (row.origin === "removed") {
      actions.push(h("button", { type: "button", class: "btn small", onclick: () => { draft.removed = draft.removed.filter((x) => x !== b.id); refresh(true); } }, t("day_editor.restore_block")));
    } else {
      if (row.origin === "changed") {
        actions.push(resetButton(b.id));
      }
      const ownList = !!draft.local_blocks || row.origin === "added";
      const canRemove = sportUI(at.sport).day.removable(b)
        || ((row.depth === 0 || isOwnKind(b.kind)) && (b.kind === "set" ? (!b.main || ownList) : ownList));
      if (canRemove) {
        actions.push(h("button", { type: "button", class: "btn small", "aria-label": t("day_editor.remove_block"), title: t("day_editor.remove_block"), onclick: () => removeBlock(row) }, "×"));
      }
    }
    return blockRow({
      block: b, origin: row.origin === "local" ? null : row.origin, name: row.name, km: row.km, sec: row.sec, ctx: at,
      handle: row.depth === 0 || (!!sportUI(at.sport).blocks.dragInto && row.origin !== "removed"), actions,
      ...(folds ? { open: openId === b.id, onToggle: () => toggle(b.id) } : {}),
      extra: folds && openId !== b.id ? null : editorFor(row, at), children: extraChildren || [], pathPrefix: "blocks.",
    });
  };

  const drawBlocks = () => {
    const tree = rowTree(rows());
    watchers.length = 0;
    const build = (n, parent = null) => rowNode(n.row, n.children.map((c) => build(c, n.row.block)), parent);
    const list = h("div", { class: "block-list day-block-list" }, tree.map((n) => build(n)));
    const ui = sportUI(sportNow());
    if (ui.blocks.dragInto) {
      // rows also go into and out of rounds; like any reorder, the day then keeps its own list
      const byId = (id) => rows().map((r) => r.block).find((b) => b.id === id);
      makeTreeSortable(list, {
        scope: blocksBox,
        accept: (id, roundId) => ui.blocks.dragInto(byId(id), byId(roundId)),
        onMove: (id, roundId, beforeId) => {
          if (!rows().length) return;
          startLocal();
          const moved = moveInTree(draft.local_blocks, id, roundId, beforeId);
          if (!moved) return;
          ui.blocks.moved(moved.block, moved.round);
          refresh(true);
        },
      });
    } else makeSortable(list, {
      onMove: (from, to) => {
        if (!rows().length) return;
        const roots = tree.map((n) => n.row);
        if (!draft.local_blocks) startLocal();
        const live = draft.local_blocks;
        const ids = roots.filter((r) => r.origin !== "removed").map((r) => r.block.id);
        const moved = moveItem(ids, ids.indexOf(roots[from].block.id), ids.indexOf(roots[to].block.id));
        const byId = new Map(live.map((b) => [b.id, b]));
        draft.local_blocks = moved.map((id) => byId.get(id)).filter(Boolean);
        refresh(true);
      },
    });
    const w = workoutById(draft.workout);
    const rootRows = tree.filter((n) => n.row.origin !== "removed").map((n) => n.row);
    afterSel.setOptions([{ value: null, label: t("day_editor.add_at_start") }, ...rootRows.map((r, i) => ({
      value: r.block.id, label: `${i + 1}. ${blockName(r.block, { sport: sportNow(), item: w, parent: null, depth: 0 }, r.name)}`,
    }))], defaultAfter(rootRows.map((r) => r.block), (workoutById(draft.workout) || {}).sport));
    linkedNote.textContent = draft.local_blocks ? t("day_editor.detached") : t("day_editor.linked", { name: w ? w.name : draft.workout });
    linkedNote.classList.toggle("warn", !!draft.local_blocks);
    render(blocksBox, list);
    leaveRemoved();
  };
  const leaveRemoved = () => {
    if (!afterRemoval) return;
    const { next, inside } = afterRemoval;
    afterRemoval = null;
    focusAfterRemoval(form, next, inside);
  };

  const afterLabel = h("label", { class: "small" }, t("day_editor.add_after"));
  const addRow = h("div", { class: "row add-row" }, afterLabel, afterSel.el);
  /** The "+ ..." buttons under the blocks, as the workout's sport offers them. */
  const drawAddRow = () => {
    afterLabel.hidden = afterSel.el.hidden = !sportUI(sportNow()).blocks.addAfter;
    while (afterSel.el.nextSibling) afterSel.el.nextSibling.remove();
    const workout = workoutById(draft.workout);
    const lined = !workout || sportUI(sportNow()).workout.shown(workout);      // open water has no lines
    const box = blocksBox.closest("fieldset");
    if (box) box.hidden = !lined;
    if (lined) append(addRow, [sportUI(sportNow()).blocks.add(ed, null)]);
    showNoSet(null);
  };
  /** The day's fields only some sports have. */
  const drawSportFields = () => {
    halfwayField.hidden = !sportInfo(sportNow()).halfway;
    strengthField.hidden = !phasePicker(sportNow(), hadPhase);
  };
  /** After the workout changed: what the screen offers is its sport's. */
  const sportChanged = () => {
    shown = [];                                            // the rows on screen are the workout's before it
    switchSize();                                          // another sport: its own size
    if (defaulted) draft[defaulted] = null;                // a new session's size nobody typed: this workout's own
    defaulted = null;
    defaultSize();
    kmIn.set(draft.km ?? null);
    durationIn.set(draft.duration ?? null);
    for (const [box, text] of unread ? [[kmIn, unread.kmText], [durationIn, unread.durationText]] : []) {
      if (typeof text === "string") { putTyped(box.input, text); box.valid(); }
    }
    unread = null;
    drawSize();
    drawAddRow();
    drawSportFields();
    halfwaySel.setOptions(halfwayOptions(), draft.halfway);
    openId = null;
  };

  // ---------------------------------------------------------------- QoL-11 quick add: fills the draft, never saves
  // (but for a line of several legs, WP17 M8 sports/multisport.md#actions-on-a-group: the draft holds one session, so
  // they are saved at once)
  const freshOne = !existing && !o.then;
  const quick = quickAdd({
    words: () => {
      const { quickAddPlaceholder, quickAddHelp } = sportUI(sportNow()).words;
      if (!quickAddPlaceholder) return null;
      const name = (workoutById(draft.workout) || {}).name || "";
      return { placeholder: t(quickAddPlaceholder, { name }), help: t(quickAddHelp, { name }), examples: sportUI(sportNow()).words.quickAddExamples };
    },
    context: () => ({ workout: draft.workout, km: size().km ? draft.km : null, duration: size().duration ? draft.duration : null, date: draft.date, halfway: halfwayNow() }),
    hasChanges: () => !!(draft.local_blocks || draft.removed.length || draft.added.length || Object.keys(cleanOverrides(draft.overrides)).length),
    typeLookup: (k) => typeByKey(k), shortName,
    // WP17 M8: a line of several legs makes new sessions, so only a new one takes it
    onLegs: freshOne && store ? (legs, res) => addLegs(legs, res) : null,
    formTyped: () => dirty(),
    onApply: (fill) => {
      forgetLines();
      draft.workout = fill.workout;
      switchSize();                                        // first: what the line says is for this sport
      if (typeof fill.km === "number" || fill.duration) defaulted = null;
      workoutSel.setOptions(workoutOptions(fill.workout, inLegs()), fill.workout);       // one of a sport not in use is offered too
      if (typeof fill.km === "number") { draft.km = fill.km; draft.duration = null; }
      else if (fill.duration) { draft.duration = fill.duration; draft.km = null; }
      draft.overrides = clone(fill.overrides) || {}; draft.removed = [...(fill.removed || [])];
      draft.added = clone(fill.added) || []; draft.local_blocks = null;
      if (fill.slot) { draft.slot = fill.slot; slotSel.set(fill.slot); }
      sportChanged();
      clearIssues(form);
      refresh(true);
    },
  });
  quickBox = quick;

  // ---------------------------------------------------------------- the session as stored, changed elsewhere or not
  const readStored = () => {
    if (!current) return null;
    const entry = store ? store.find(current.id) : current;
    return entry ? withLegs(entry, store ? store.legs(entry) : []) : null;
  };
  const nameNow = () => (workoutById(draft.workout) || {}).name || draft.workout;
  const watch = storedWatch({ read: readStored, fields: dayWatchFields, name: nameNow });

  // ---------------------------------------------------------------- the dialog
  // (WP17 M8: sent the way it is now. A leg sent on its own before it was joined isn't, nor one separated since)
  const sentAsIs = !!(existing && existing.garmin && !!existing.multi === !!existing.garmin.multi_hash);
  const garminTag = !host && sentAsIs ? h("span", { class: "tag" }, t("day_editor.on_garmin")) : null;
  const plan = !host && existing && existing.from_plan ? planById(existing.from_plan.plan) : null;
  const startField = startIn ? field({ labelKey: "day_editor.start", control: startIn, path: "start", helpKey: "day_editor.start_help" }) : null;
  // WP17 M8: the legs above the form. Nothing of it with one sport that can be a leg, unless this one is joined already
  // "Race day…" sits beside "+ Then…" on a new session of the calendar (a plan has its button in its own bar)
  const newOne = !host && freshOne;
  const strip = store && (legsOn() || inLegs()) ? legStrip({ onOpen: (i) => switchTo(i), onThen: () => thenNext(), menuItems: () => menuItems(), onGap: () => askPreview(),
    onRace: newOne && legsOn() ? () => raceDay() : null }) : null;
  const raceField = host ? field({ labelKey: "day_editor.race", control: raceSel, path: "race", helpKey: "day_editor.race_help" }) : null;
  const form = h("div", { class: "day-editor" },
    watch.el,
    quick.el,
    sizeRow,
    host ? h("div", { class: "grid2" }, raceField,
      host.context ? h("p", { class: "small muted" }, host.context) : null)
      : h("div", { class: "grid2" }, field({ labelKey: "day_editor.date", control: dateIn, path: "date" }),
        plan ? h("p", { class: "small muted" }, t("calendar.day.plan_value", { plan: plan.name, week: existing.from_plan.week, weekday: enumLabel("weekday", existing.from_plan.weekday) })) : null),
    h("div", { class: "grid2" }, field({ labelKey: "day_editor.slot", control: slotSel, path: "slot", helpKey: "day_editor.slot_help" }),
      startIn ? startField : othersBox),
    startIn ? othersBox : null,
    linkedNote,
    h("fieldset", { class: "day-blocks-box" }, h("legend", null, t("day_editor.blocks")), blocksBox,
      addRow,
      noSetBox,
      h("p", { class: "small muted" }, t("day_editor.reorder_warning")),
      h("div", { class: "row small" },
        h("button", { type: "button", class: "btn small", dataset: { action: "revert" }, onclick: () => {
          forgetLines();
          draft.overrides = {}; draft.removed = []; draft.added = []; draft.local_blocks = null; refresh(true);
        } }, t("day_editor.revert")),
        h("button", { type: "button", class: "btn small", dataset: { action: "save-as" }, onclick: () => once(saveAs)() }, t("day_editor.save_as_new")))),
    h("div", { class: "grid2" },
      strengthField,
      halfwayField),
    field({ labelKey: "day_editor.note", control: noteIn, path: "note", wide: true }));
  // QoL-18: the Done section under the editor (a session whose day has come, or one linked to a run)
  const doneSec = !host && wantsDone(existing) ? doneSection(existing) : null;
  const body = h("div", null, h("div", { class: "two-col" }, form, h("div", null, pane.el)), doneSec ? doneSec.el : null);

  /** The day's own fields (a plan day's, or what a session adds to its date and links). */
  const dayFields = () => ({ workout: draft.workout, sport: sportNow(), ...sizeFields(), overrides: cleanOverrides(draft.overrides), removed: draft.removed,
    added: draft.added, local_blocks: draft.local_blocks, strength: phaseNow(), note: draft.note, halfway: halfwayNow(), race: draft.race || null,
    slot: draft.slot || null });
  const buildEntry = () => {
    const { km, duration, ...base } = current ? clone(current) : { id: "" };
    // the session's sport follows its workout's
    return { ...base, sport: sportNow(), date: draft.date, workout: draft.workout, ...sizeFields(), overrides: cleanOverrides(draft.overrides), removed: draft.removed,
      added: draft.added, local_blocks: draft.local_blocks, strength: phaseNow(), note: draft.note, halfway: halfwayNow(), slot: draft.slot || null,
      start: startIn ? startIn.value() || null : base.start || null };
  };
  /** One save at a time: a second click while one runs does nothing (it would make a second session). */
  let busy = false;
  const once = (fn) => async () => {
    if (busy) return;
    busy = true;
    try { await fn(); } finally { busy = false; follow(); }
  };
  /** All that is saved, to tell what was changed while a save ran. */
  // (a time between two legs that can't be read keeps its text: it is something typed, to be refused at the save)
  const gapsText = () => (strip ? strip.gaps().map((v) => (normGap(v) === undefined ? `?${v}` : normGap(v))) : []);
  // (the legs as the strip shows them: joined or separated elsewhere is no change made here)
  const asText = () => JSON.stringify([dayFields(), noteIn.get(), draft.date, startIn && startIn.value(), gapsText().length ? [gapsText(), sendRest] : null]);
  let changedSince = false;
  let writing = false;                                     // WP17 M8: a save is on its way
  let baseline = null;                                     // asText() as it was opened or last saved
  /** Something here that a save would write: a new session made by "+ Then…", or a change. */
  // (a size that can't be read is typed too: it must not be left behind by a switch of leg or a close)
  const dirty = () => asText() !== baseline || sportUI(sportNow()).blocks.typing.left(ed) || badSizes().length > 0;
  const needsSave = () => !current || dirty();

  // ---------------------------------------------------------------- changed elsewhere meanwhile (changed-elsewhere.js)
  /** Show the session as it is stored now, in place of the draft. */
  const load = (day) => {
    forgetLines();
    current = day.entry;
    Object.assign(draft, draftOf(current));
    watch.start(day);
    sizes.clear(); unread = null; defaulted = null; sizeSport = sportNow();
    workoutSel.setOptions(workoutOptions(draft.workout, inLegs()), draft.workout);
    dateIn.set(draft.date); sayDate(); slotSel.set(draft.slot); strengthSel.set(draft.strength); noteIn.set(draft.note);
    if (startIn) startIn.set(draft.start);
    if (raceSel) raceSel.set(draft.race);
    if (strip) strip.forget();
    sendRest = shownRest = storedSendRest();
    sportChanged();
    clearIssues(form);
    drawOthers();
    drawStartHint();
    refresh(true);
    baseline = asText();
  };
  /** After the workspace was read again: a draft without changes follows it; else a note says what the save will ask. */
  const follow = () => {
    if (busy || writing || !done.dialog.open) return;      // (what is being saved asks by itself)
    const state_ = watch.state();
    if (dirty()) { watch.show(true); return; }
    if (state_ === "changed") load(watch.stored());
    else if (state_ === "gone") { goneToast(nameNow()); done.close(null); }
    else watch.show(false);
  };
  /** Right before a write: whether it may go on (what changed elsewhere asks), on the session as it is stored now. */
  const mayWrite = async () => {
    const answer = await watch.ask();
    if (answer === "theirs") {
      const day = readStored();
      if (day) load(day); else done.close(null);
    }
    if (answer !== "write" && answer !== "new") return false;
    if (answer === "new") { current = null; watch.start(null); if (host) host.renew(); drawLegs(); }
    if (current && store) current = watch.stored().entry;
    if (thenAfter && !store.find(thenAfter)) { thenAfter = null; drawLegs(); toast(t("changed.then_gone"), { kind: "warn" }); }
    return true;
  };
  /** After a save: close, or stay open and say so when something was typed or changed meanwhile. */
  const finish = (result) => {
    if (changedSince) toast(t("day_editor.saved_more"), { kind: "warn" }); else done.close(result);
  };
  /** Write the draft (create or update); returns the stored session, or null after showing the issues. */
  const persist = async () => {
    clearIssues(form);
    if (!dateOk() || !sizeOk()) return null;
    const { typing } = sportUI(sportNow()).blocks;
    if (!await typing.enter(ed)) return null;              // typed and not entered: read now; what can't be read stops the save
    if (stopAtRefused(form)) return null;
    if (!await mayWrite()) return null;
    const gaps = inLegs() && strip ? strip.gaps().map(normGap) : [];
    const badGap = gaps.indexOf(undefined);
    if (badGap >= 0) { strip.markGap(badGap, t("multisport.gap_invalid")); return null; }
    try {
      // what the day's lines name and isn't saved yet: a session takes it along in its own write (one undoable change);
      // a plan day's plan is saved later, so it is added now
      const { commit, extras, saved: settle } = sportUI(sportNow()).blocks;
      if (host && commit) await commit(dayBlocks());
      const extra = host ? {} : extras(dayBlocks());          // (no sport that can be a leg has any: the whole takes none)
      const sent = asText();
      const blocks = clone(dayBlocks());
      // a new leg, a transition or "send the others" changes the whole: one write of all the legs
      const whole = inLegs() && (!!thenAfter || JSON.stringify(gaps) !== JSON.stringify(storedGaps()) || sendRest !== storedSendRest());
      writing = true;                                      // the strip waits: a write reads the workspace again halfway
      let saved;
      try {
        saved = whole ? await writeWhole(gaps)
          : host ? await host.persist(dayFields())
            : current ? await api.put(`/api/calendar/${current.id}`, { ...buildEntry(), ...extra }, { expectIssues: true })
              : await api.post("/api/calendar", { ...buildEntry(), ...extra }, { expectIssues: true });
        current = written = saved;
        const day = readStored();                          // (the others as they are; a session saved alone isn't read again yet)
        watch.wrote({ ...(day || withLegs(saved, [])), entry: saved });
      } finally { writing = false; }
      changedSince = asText() !== sent || typing.left(ed);
      if (!changedSince) baseline = asText();
      // the draft takes the real ids, in case the editor stays open
      settle(dayBlocks(), blocks, saved.local_blocks || (saved.added || []).map((a) => a.block));
      drawLegs();
      return saved;
    } catch (e) {
      if (e && e.issues && e.issues.length) { e.handled = true; showIssues(form, e.issues, { summary: true }); return null; }
      showRefusal(e, form);                                // the draft stays
      return null;
    }
  };

  // ---------------------------------------------------------------- WP17 M8: the legs
  /** The legs in their order, this one among them ({id: ""} while "+ Then…" hasn't saved it); [] for a plain session. */
  const legItems = () => {
    if (!store) return [];
    if (thenAfter) {
      const before = store.find(thenAfter);
      if (before) {
        const legs = store.legs(before);
        const items = legs.length ? legs.slice() : [before];
        items.splice(items.findIndex((e) => e.id === before.id) + 1, 0, { id: "", sport: sportNow(), workout: draft.workout });
        return items;
      }
    }
    return current ? store.legs(store.find(current.id) || current) : [];
  };
  const openLeg = (e) => (thenAfter ? e.id === "" : !!current && e.id === current.id);
  const gapOf = (e) => (e.multi && e.multi.gap) || "";
  const storedGaps = () => legItems().slice(0, -1).map((e) => normGap(gapOf(e)));
  const storedSendRest = () => { const legs = legItems(); return !!(legs[0] && legs[0].multi && legs[0].multi.send_rest); };
  let sendRest = false;                                    // "send the other legs anyway" (leg 1's, part of the draft)
  let shownRest = false;                                   // as it was stored when last drawn
  const gapsNow = () => (strip ? strip.gaps().map(normGap) : []);
  /** This leg's fields as the whole's write takes them: what a save writes, without what belongs to the whole. */
  const legFields = () => {
    const { id, date, slot, start, multi, garmin, actual, frozen, frozen_snapshot: snapshot, from_plan: from, ...fields } = buildEntry();
    const size = sizeFields();
    return { ...fields, km: size.km ?? null, duration: size.duration ?? null };
  };
  /** The legs and what is the whole's, as the store's write and preview take them. */
  const wholeSpec = (gaps) => {
    const items = legItems();
    const spec = items.map((e, i) => ({ ...(e.id ? { id: e.id } : {}), ...(openLeg(e) ? { fields: host ? dayFields() : legFields() } : {}),
      gap: i < items.length - 1 ? gaps[i] || null : null }));
    const whole = { send_rest: sendRest };
    if (!host) Object.assign(whole, { date: draft.date, slot: draft.slot || null }, items[0] && openLeg(items[0]) ? { start: startIn.value() || null } : {});
    return { items, spec, whole };
  };
  /** Write all the legs (one change) and answer this one as it is stored. */
  const writeWhole = async (gaps) => {
    const { items, spec, whole } = wholeSpec(gaps);
    const saved = await store.write(spec, whole);
    const open = current ? saved.find((e) => e.id === current.id) : saved.find((e) => !items.some((x) => x.id === e.id));
    if (thenAfter) {
      try { localStorage.setItem(LAST_LEG_SPORT, sportNow()); } catch (e) { /* this session only */ }
      thenAfter = null;
    }
    return open;
  };

  /** Close so that the caller opens the editor again (on another leg, after one, or on this one read afresh). */
  const reopen = (result) => done.close(result);
  /** Save this leg if there is something to save, and read the workspace again; false when it can't be saved (the editor
   *  stays, with the message at its field) or when something was typed meanwhile. */
  const saveFirst = async () => {
    if (!needsSave()) return true;
    if (!await persist()) return false;
    if (changedSince) { toast(t("day_editor.saved_more"), { kind: "warn" }); return false; }
    await store.reload();
    return true;
  };
  /** A change of the whole from the menu: save this leg first, then the change, then this editor again. */
  const act = (change) => once(async () => {
    if (!await saveFirst()) return;
    try { await change(store.find(current.id)); } catch (e) {
      if (e && e.issues && e.issues.length) { e.handled = true; showIssues(form, e.issues, { summary: true }); return; }
      showRefusal(e, form);
      return;
    }
    reopen({ open: current.id });
  })();
  /** The legs as they are stored, in another order or as they are, with what changes of the whole. */
  const rewrite = (order, whole) => store.write(order.map((e, i) => ({ id: e.id, gap: i < order.length - 1 ? gapOf(order[i]) || null : null })), whole);
  const move = (by) => act(async (entry) => {
    const legs = store.legs(entry);
    const at = legs.findIndex((e) => e.id === entry.id);
    const order = legs.slice();
    [order[at], order[at + by]] = [order[at + by], order[at]];
    // a transition stays where it is: between the first and the second, whichever legs those are
    const gaps = legs.map(gapOf);
    await store.write(order.map((e, i) => ({ id: e.id, gap: i < order.length - 1 ? gaps[i] || null : null })), {});
  });
  const askWholeName = async () => {
    const legs = legItems();
    const input = textInput({ value: (legs[0] && legs[0].multi && legs[0].multi.name) || "", ariaKey: "multisport.name_label", maxlength: 60,
      placeholder: wholeName([{ ...legs[0], multi: null }, ...legs.slice(1)]) });
    input.input.addEventListener("keydown", (e) => { if (e.key === "Enter") { e.preventDefault(); dlg.close("ok"); } });
    const dlg = openDialog({ titleKey: "multisport.name_title", body: field({ labelKey: "multisport.name_label", control: input, helpKey: "multisport.name_help" }),
      actions: [{ labelKey: "common.cancel", value: null }, { labelKey: "common.save", value: "ok", kind: "primary" }] });
    input.input.focus();
    if (await dlg !== "ok") return;
    const name = String(input.input.value || "").trim() || null;
    await act(async (entry) => { await rewrite(store.legs(entry), { name }); });
  };
  const joinWith = (ids) => act(async (entry) => {
    const theirs = ids.map((id) => store.find(id)).filter(Boolean);
    const legs = store.legs(entry);
    const mine = legs.length ? legs : [entry];
    const order = joinOrder(mine, theirs);
    const joined = legs.length || theirs.some((e) => e.multi);
    const start = order.map((e) => e.start).find(Boolean);
    await rewrite(order, joined || !start ? {} : { start });
  });
  const menuItems = () => {
    if (!store) return [];
    const legs = legItems();
    const at = legs.findIndex(openLeg);
    const out = [];
    if (legs.length) {
      const transitions = !(legs[0].multi && legs[0].multi.transitions === false);
      out.push({ label: t("multisport.name_menu"), action: "legs-name", onClick: askWholeName },
        { label: t("multisport.move_left"), action: "legs-left", disabled: at <= 0, onClick: () => move(-1) },
        { label: t("multisport.move_right"), action: "legs-right", disabled: at >= legs.length - 1, onClick: () => move(1) },
        { label: t("multisport.transitions"), action: "legs-transitions", checked: transitions,
          onClick: () => act(async (entry) => { await rewrite(store.legs(entry), { transitions: !transitions }); }) },
        { label: t("multisport.separate"), action: "legs-separate", onClick: () => act((entry) => store.separate(entry)) });
    }
    // "Join with" another session of the day and time of day
    if (!thenAfter && legsOn() && canBeLeg(sportNow()) && legs.length < MAX_LEGS) {
      const here = current ? store.find(current.id) : host ? null : { id: "", date: draft.date, slot: draft.slot || null };
      for (const group of here ? store.others(here) : []) {
        const name = group.length > 1 ? wholeName(group)
          : `${(workoutById(group[0].workout) || {}).name || group[0].workout} ${sizeText(group[0])}`.trim();
        out.push({ label: t("multisport.join_with", { name }), action: "legs-join", onClick: () => joinWith(group.map((e) => e.id)) });
      }
    }
    return out;
  };
  /** The race day form over this new session; what was typed here stays when something was. */
  const raceDay = once(async () => {
    const saved = await openRaceDay({ date: draft.date || isoDate(new Date()), plan: null, title: t("multisport.race.title"),
      write: async (body) => { await api.put("/api/calendar/multi", body, { expectIssues: true }); await store.reload(); } });
    if (!saved) return;
    toast(t("multisport.race.added", { name: saved.name }), { kind: "ok" });
    if (!dirty()) done.close(null);
  });
  /** A quick-add line of several legs: the sessions, joined, in one change; a note typed here goes on the first. */
  const addLegs = (legs, answer) => once(async () => {
    clearIssues(form);
    const slot = legs.map((l) => l.slot).find(Boolean) || draft.slot || null;
    const spec = legs.map((l, i) => {
      const fields = { workout: l.workout, sport: l.sport, km: l.km, duration: l.duration, overrides: l.overrides, removed: l.removed, added: l.added,
        note: i ? null : noteIn.get(), ...(host ? { slot } : {}) };
      for (const key of Object.keys(fields)) if (fields[key] === null || fields[key] === undefined) delete fields[key];
      return { fields };
    });
    try {
      await store.write(spec, host ? {} : { date: draft.date, slot, start: (startIn && startIn.value()) || null });
    } catch (e) {
      if (e && e.issues && e.issues.length) { e.handled = true; showIssues(form, e.issues, { summary: true }); return; }
      showRefusal(e, form);
      return;
    }
    toast(t("quick_add.legs_added", { name: answer.name }), { kind: "ok" });
    done.close(null);
  })();
  const thenNext = once(async () => {
    if (await saveFirst()) reopen({ then: current.id });
  });
  const switchTo = (i) => once(async () => {
    const target = legItems()[i];
    if (!target || !await saveFirst()) return;
    reopen({ open: target.id });
  })();
  let preview = null;                                      // POST /api/preview/multi of the draft
  let previewSeq = 0;
  const askPreview = debounce(async () => {
    if (!inLegs() || !store.preview || sizeMissing()) return;
    const seq = ++previewSeq;
    const { spec, whole } = wholeSpec(gapsNow().map((g) => g || null));
    let res = null;
    try { res = await store.preview(spec, whole); } catch (e) { e.handled = true; }
    if (seq !== previewSeq) return;
    preview = res;
    drawLegs(false);
  }, 300);
  const sendRestBox = h("input", { type: "checkbox", dataset: { action: "send-rest" },
    onchange: (e) => { sendRest = e.target.checked; drawLegs(); } });
  /** With a leg that stays in the app (open water): what that means for Garmin, and the choice
   * (sports/multisport.md#data). */
  const drawLegNote = (legs) => {
    const stays = legs.map((e) => (preview && preview.legs.some((r) => r.entry === e.id && r.plan_only)) || !!(store.planOnly && e.id && store.planOnly(e)));
    if (stays.some(Boolean) && !stays.every(Boolean)) {
      sendRestBox.checked = sendRest;
      strip.note(h("div", { class: "callout small", dataset: { role: "open-water" } },
        h("p", null, t(sendRest ? "multisport.open_water_rest" : "multisport.open_water")),
        h("label", { class: "check" }, sendRestBox, " ", t("multisport.send_rest"))));
    } else strip.note(preview && preview.not_sent && !stays.some(Boolean) ? h("p", { class: "small muted", dataset: { role: "not-sent" } }, preview.not_sent) : null);
  };
  /** The strip as the draft and the data have it; `again` asks for the whole's time again. */
  const drawLegs = (again = true) => {
    if (!strip || writing) return;
    const items = legItems();
    if (sendRest === shownRest) sendRest = storedSendRest();             // not touched here: as it is stored now
    shownRest = storedSendRest();
    const open = items.find(openLeg);
    const rows = preview ? preview.legs : [];
    const text = (e) => {
      const mine = openLeg(e);
      const name = (workoutById(mine ? draft.workout : e.workout) || {}).name || e.workout;
      const size = mine ? sizeFields() : e;
      const row = rows.find((r) => (e.id ? r.entry === e.id : !items.some((x) => x.id === r.entry)));
      const words = size.km || size.duration ? sizeText(size) : row && row.seconds ? fmtDuration(row.seconds) : "";
      return [name, words].filter(Boolean).join(" · ");
    };
    const errors = (e) => { const row = rows.find((r) => r.entry === e.id); return row && row.error; };
    strip.draw({ current: open ? open.id : null, gaps: items.slice(0, -1).map(gapOf),
      legs: items.map((e) => ({ id: e.id, sport: openLeg(e) ? sportNow() : sportOf(e), text: text(e), error: errors(e) })) });
    const offerThen = legsOn() && canBeLeg(sportNow()) && items.length < MAX_LEGS && (!host || !!host.legs);
    const thenButton = strip.el.querySelector('[data-action="then"]');
    if (thenButton) thenButton.hidden = !offerThen;
    strip.el.hidden = !items.length && !offerThen && !menuItems().length;
    strip.total(items.length ? aboutText(preview ? preview.seconds : store.total && !thenAfter ? store.total(items) : 0) : "");
    if (items.length) drawLegNote(items); else strip.note(null);
    // a leg after the first has no start time and no race flag of its own (the whole's are on the first)
    const later = items.length > 0 && !openLeg(items[0]);
    if (startField) startField.hidden = later;
    if (raceField) raceField.hidden = later;
    dateIn.setDisabled(!!thenAfter);
    slotSel.setDisabled(!!thenAfter);
    if (again) askPreview();
  };
  const saveAs = async () => {
    if (!dateOk() || !sizeOk() || stopAtRefused(form)) return;          // the session is saved first: say what stops it before asking
    const name = await askName(workoutById(draft.workout));
    if (!name) return;
    const saved = await persist();
    if (!saved) return;
    if (changedSince) { finish(); return; }
    try {
      const res = host ? await host.saveAs(saved, name)
        : await api.post(`/api/calendar/${saved.id}/save-as-workout`, { name, relink: true }, { expectIssues: true });
      toast(t("day_editor.saved_as", { name: res.workout.name }), { kind: "ok" });
      done.close({ saved: res.entry || res.day || saved, savedAs: res.workout });
    } catch (e) {
      if (e && e.issues && e.issues.length) { e.handled = true; showIssues(form, e.issues, { summary: true }); return; }
      showRefusal(e, form);
    }
  };

  const title = host ? host.title : `${t(existing ? "day_editor.title" : "day_editor.title_new")}: ${fmtDate(date0)}`;
  const done = openDialog({
    title, wide: true, body, actions: [],
    onOpen: (dlg) => {
      const footer = dlg.querySelector("footer");
      const btn = (label, kind, fn, action) => h("button", { type: "button", class: ["btn", kind], dataset: { action }, onclick: fn }, label);
      // a leg: Delete is the open one, the small arrow beside it deletes them all
      const all = existing && legItems().length ? menuButton({ label: "▾", ariaLabel: t("multisport.delete_more"), action: "delete-more", up: true,
        items: () => [{ label: t("multisport.delete_all"), action: "delete-all", onClick: async () => {
          const legs = legItems();
          if (!(await confirmDialog({ message: deleteQuestion(legs), confirmKey: "common.delete", danger: true }))) return;
          busy = true;                                     // (gone by this window's own hand)
          try { await store.removeAll(store.find(existing.id)); } finally { busy = false; }
          done.close({ deleted: existing.id, count: legs.length });
        } }] }) : null;
      if (all) all.el.dataset.multisport = "";
      render(footer,
        existing ? btn(t("common.delete"), "danger", async () => {
          if (host) { if (await host.remove()) done.close({ deleted: existing.id }); return; }
          if (!(await confirmDialog({ messageKey: "day_editor.delete_confirm", confirmKey: "common.delete", danger: true }))) return;
          busy = true;
          try { await api.del(`/api/calendar/${existing.id}`); } finally { busy = false; }
          done.close({ deleted: existing.id });
        }, "delete") : null,
        all && all.el,
        h("span", { style: { flex: "1" } }),
        garminTag,
        // WP10c: another session on the same day (a double): this one is saved first, then a new one opens on its date
        !host || host.addAnother ? h("button", { type: "button", class: "btn", dataset: { action: "add-session" },
          title: t(host ? "day_editor.add_day_to_cell_help" : "day_editor.add_session_help"),
          onclick: once(async () => { const s = await persist(); if (s) finish({ saved: s, add: host ? true : draft.date }); }) },
        t(host ? "day_editor.add_day_to_cell" : "day_editor.add_session")) : null,
        btn(t("common.cancel"), "", () => done.close(written ? { saved: written } : null), "cancel"),
        btn(t("common.save"), "primary", once(async () => { const s = await persist(); if (s) finish({ saved: s }); }), "save"));
      const name = dlg.querySelector("header h2");
      if (name && state.garminPending !== null && sentAsIs) name.after(h("span", { class: "tag" }, t("day_editor.on_garmin")));
      guardClose(dlg, dirty, () => done.close(written ? { saved: written } : null));
    },
  });
  if (strip) body.prepend(strip.el);
  drawSize();
  drawAddRow();
  drawSportFields();
  drawOthers();
  drawStartHint();
  sendRest = shownRest = storedSendRest();
  drawLegs();
  baseline = asText();
  watch.start(readStored());
  const offs = [on("workspace", () => { follow(); drawOthers(); drawStartHint(); noSetGone(); drawLegs(); }),
    on("sport-data", (k) => { if (k === sportNow()) { shown.forEach((r) => refreshText(r.block)); refresh(false); } })];
  const offWs = () => offs.forEach((off) => off());
  done.then(() => { offWs(); if (doneSec) doneSec.destroy(); }, () => { offWs(); if (doneSec) doneSec.destroy(); });
  halfwaySel.setOptions(halfwayOptions(), draft.halfway);
  pane.now(req());
  if (o.focusPath) setTimeout(() => focusField(body, o.focusPath), 300);
  return done;
}

/** QoL-18: does this session get a Done section? Its day has come (today counts), or it already holds a link. */
const wantsDone = (entry) => !!entry && !!entry.id && (entry.date <= isoDate(new Date()) || !!entry.actual);

/** Does a day of `sport` offer the "+ strength" note? Not once a sport whose sessions take its place is in use, unless
 *  the day still has one (`has`: it stays readable and can be cleared). */
const phasePicker = (sport, has) => sportUI(sport).day.phases && (has || !enabledSports().some((k) => sportUI(k).day.replacesPhases));

function strengthSelect(value, onChange) {
  const phases = (state.ws.strength_phases || []).filter((p) => p.key !== "note");
  const opts = [{ value: null, label: "—" }, ...phases.map((p) => ({ value: p.key, label: p.phase ? `${p.key} · ${p.phase}` : p.key }))];
  if (value && !phases.some((p) => p.key === value)) opts.push({ value, label: value });
  return selectInput({ options: opts, value: value || null, ariaKey: "day_editor.strength", onChange });
}

/** "Save this day as a new workout…": asks for the name; null when cancelled. */
async function askName(wo) {
  const input = textInput({ value: "", ariaKey: "day_editor.new_workout_name", placeholder: wo ? wo.name : "" });
  const v = await openDialog({
    titleKey: "day_editor.save_as_new_title",
    body: h("div", null, h("p", { class: "small muted" }, t("day_editor.save_as_help")), field({ labelKey: "day_editor.new_workout_name", control: input })),
    actions: [{ labelKey: "common.cancel", value: null }, { labelKey: "common.save", value: "ok", kind: "primary" }],
  });
  return v === "ok" ? input.get() : null;
}

/** A past (frozen) session, or the read-only mode: the snapshot, details, Unfreeze, and the note and strength. */
function openFrozen(entry) {
  const snap = entry.frozen_snapshot;
  const w = workoutById(entry.workout);
  const tp = snap && snap.type ? typeByKey(snap.type) : (w ? typeByKey(w.type) : null);
  const plan = entry.from_plan ? planById(entry.from_plan.plan) : null;
  const strengthSel = strengthSelect(entry.strength || null, () => {});
  const noteIn = textArea({ value: entry.note, ariaKey: "day_editor.note", rows: 2 });
  const startIn = startInput(entry.start);                    // QoL-21: display only, a frozen day may change it like slot
  const slotSel = selectInput({ options: slotOptions(), value: entry.slot || null, ariaKey: "day_editor.slot",
    onChange: (v) => startIn.hint(entry.date, v) });
  startIn.hint(entry.date, entry.slot);
  const editable = !!entry.frozen && !state.readOnly;
  strengthSel.setDisabled(!editable); noteIn.setDisabled(!editable); slotSel.setDisabled(!editable); startIn.setDisabled(!editable);
  const ui = sportUI(sportOf(entry));
  const phases = !!entry.strength || phasePicker(sportOf(entry), false);
  // a session sized by time, or by its steps alone, shows what it lasted, typed or estimated
  const timed = !sizeOf(sportOf(entry), w).km
    || (!entry.duration && !(snap ? snap.km : entry.km) && !!((snap && snap.duration_s) || entry.duration_s));
  const size = timed ? { duration: entry.duration, duration_s: (snap && snap.duration_s) || entry.duration_s } : entry;
  const details = h("dl", { class: "details" },
    h("dt", null, t("day_editor.workout")), h("dd", null, tp ? typeChip({ color: tp.color, text: snap ? shortName(snap.name) : (w ? w.name : entry.workout) }) : (w ? w.name : entry.workout)),
    h("dt", null, t(entry.duration || timed ? "day_editor.duration" : "day_editor.km")), h("dd", null, sizeText(size, 1, timed ? null : snap ? snap.km : entry.km)),
    entry.halfway !== null && entry.halfway !== undefined ? [h("dt", null, t("day_editor.halfway")), h("dd", null, entry.halfway ? t("common.yes") : t("common.no"))] : null,
    entry.week || entry.phase ? [h("dt", null, t("calendar.day.week")), h("dd", null, [entry.phase, entry.week].filter(Boolean).join(" · "))] : null,
    plan ? [h("dt", null, t("calendar.day.plan")), h("dd", null, t("calendar.day.plan_value", { plan: plan.name, week: entry.from_plan.week, weekday: enumLabel("weekday", entry.from_plan.weekday) }))] : null);
  let right;
  if (entry.frozen && snap) {
    right = h("section", { class: "preview-pane" }, h("h3", null, t("frozen.badge")),
      h("div", { class: "preview" }, h("div", { class: "name" }, snap.name), ui.day.frozen(snap) || h("p", { class: "small" }, snap.summary || "")),
      h("p", { class: "small muted" }, t("frozen.snapshot_help")));
  } else {
    const pane = previewPane({ kind: "workout", typeLookup: (k) => typeByKey(k), sport: () => sportOf(entry) });
    pane.now({ workout: entry.workout, km: entry.km, duration: entry.duration || undefined, date: entry.date, overrides: entry.overrides || {}, removed: entry.removed || [],
      added: entry.added || [], local_blocks: entry.local_blocks, halfway: entry.halfway, leg: !!entry.multi || undefined });
    right = pane.el;
  }
  const doneSec = wantsDone(entry) ? doneSection(entry) : null;
  const columns = h("div", { class: "two-col day-editor frozen-editor" },
    h("div", null, entry.frozen ? h("p", { class: "callout small", dataset: { frozen: "1" } }, t("frozen.badge")) : null, details,
      phases ? field({ labelKey: "day_editor.strength", control: strengthSel, path: "strength" }) : null,
      field({ labelKey: "day_editor.slot", control: slotSel, path: "slot", helpKey: "day_editor.slot_help" }),
      entry.multi && entry.multi.leg > 1 && calendarLegs.legs(entry).length ? null
        : field({ labelKey: "day_editor.start", control: startIn, path: "start", helpKey: "day_editor.start_help" }),
      field({ labelKey: "day_editor.note", control: noteIn, path: "note", wide: true }),
      state.readOnly ? null : h("p", { class: "small muted" }, t(ui.words.frozenHelp))), right);
  const body = h("div", null, columns, doneSec ? doneSec.el : null);
  // changed elsewhere meanwhile (changed-elsewhere.js): of a past day, only what can be changed here
  const EDITED = ["note", "phase", "slot", "start"];
  const asShown = () => JSON.stringify([noteIn.get(), strengthSel.get(), slotSel.get(), startIn.value()]);
  let asOpened = asShown();
  const watch = storedWatch({ read: () => entryById(entry.id), fields: (e) => dayWatchFields({ entry: e }).filter((f) => EDITED.includes(f.key)),
    name: () => (w ? w.name : entry.workout) });
  watch.start(entry);
  columns.firstChild.prepend(watch.el);
  const load = (e) => {
    noteIn.set(e.note || null); strengthSel.set(e.strength || null); slotSel.set(e.slot || null); startIn.set(e.start || null); startIn.hint(e.date, e.slot);
    watch.start(e);
    asOpened = asShown();
  };
  /** Save the four fields on the session as it is stored now; null when what changed elsewhere stops it. */
  const saveFrozen = async () => {
    const answer = await watch.ask();
    if (answer === "theirs") { const e = entryById(entry.id); if (e) load(e); else done.close(null); }
    if (answer !== "write" && answer !== "new") return null;
    const stored = watch.stored();
    const typed = { note: noteIn.get(), strength: strengthSel.get(), slot: slotSel.get(), start: startIn.value() || null };
    return answer === "new" ? api.post("/api/calendar", { ...stored, id: "", garmin: null, multi: null, frozen: false, frozen_snapshot: null, ...typed })
      : api.put(`/api/calendar/${entry.id}`, { ...stored, ...typed });
  };
  // WP17 M8: the legs of a past multisport session, read only; what was changed here is saved before another is opened
  const legs = calendarLegs.legs(entry);
  if (legs.length) {
    const strip = legStrip({ readOnly: true, onOpen: async (i) => {
      if (editable && asShown() !== asOpened) { if (!await saveFrozen()) return; await calendarLegs.reload(); }
      done.close({ open: legs[i].id });
    } });
    strip.draw({ current: entry.id, gaps: legs.slice(0, -1).map((e) => e.multi.gap || ""), legs: legs.map((e) => ({ id: e.id, sport: sportOf(e),
      text: [(workoutById(e.workout) || {}).name || e.workout, sizeText(e)].filter(Boolean).join(" · ") })) });
    strip.total("");
    body.prepend(strip.el);
  }
  const done = openDialog({
    title: `${t("day_editor.title")}: ${fmtDate(entry.date)}`, wide: true, body, actions: [],
    onOpen: (dlg) => {
      const footer = dlg.querySelector("footer");
      render(footer,
        editable ? h("button", { type: "button", class: "btn", dataset: { action: "unfreeze" }, onclick: async () => {
          if (!(await confirmDialog({ messageKey: "frozen.unfreeze_confirm", confirmKey: "frozen.unfreeze" }))) return;
          const e = await api.post(`/api/calendar/${entry.id}/unfreeze`);
          done.close({ unfrozen: e });
        } }, t("frozen.unfreeze")) : null,
        h("span", { style: { flex: "1" } }),
        h("button", { type: "button", class: "btn", dataset: { action: "cancel" }, onclick: () => done.close(null) }, t("common.close")),
        editable ? h("button", { type: "button", class: "btn primary", dataset: { action: "save" }, onclick: async () => {
          const e = await saveFrozen();
          if (e) done.close({ saved: e });
        } }, t("common.save")) : null);
      guardClose(dlg, () => editable && asShown() !== asOpened, () => done.close(null));
    },
  });
  const off = on("workspace", () => {
    if (!editable) return;
    const changed = watch.state();
    if (asShown() !== asOpened) watch.show(true);
    else if (changed === "changed") load(entryById(entry.id));
    else if (changed === "gone") { goneToast(w ? w.name : entry.workout); done.close(null); }
  });
  const end = () => { off(); if (doneSec) doneSec.destroy(); };
  done.then(end, end);
  return done;
}
