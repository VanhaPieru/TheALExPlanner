// Workouts. WP8: the workout library (filter by sport and type, search, duplicate, where-used, delete blocked while
// in use), the workout builder (ordered blocks: run steps, sets with params, repeat groups with no nesting; type with
// its default zone, name pattern, fill minimum, halfway, a main set), a live preview of the exact Garmin steps, the
// types editor, and the impact dialog when saving a workout that sessions use (D-W89).
// The browser computes nothing: the preview is POST /api/preview/workout, the impact POST /api/impact, the problems
// of a draft POST /api/preview/workout/check.
// QoL-20 (D-W288..D-W290): "New workout" starts from the draft GET /api/workout-template builds (the saved template,
// else the sport's built-in); the pinned entry "New workout template" (#/workouts/template) edits the template in this
// same builder (no name; Save template / Reset to built-in), and a workout's builder can become the template.

import { h, render, once } from "../components/dom.js";
import { t, enumLabel, fmtNumber, fmtKm, isoDate } from "../i18n.js";
import * as api from "../api.js";
import { state, on, typeByKey, typeColor, workoutById, setById, planById, zoneByKey, issuesFor, typesOrdered, zoneRows, sportInfo, defaultSport, enabledSports, sportOf } from "../state.js";
import { libraryList } from "../components/library-list.js";
import { blockRow, blockSummary, showSummary, blockName, makeSortable, makeTreeSortable, moveInTree, moveItem, canNest } from "../components/block-list.js";
import { previewPane } from "../components/preview-pane.js";
import { setPicker, patternDefaults } from "../components/set-picker.js";
import { targetPicker } from "../components/zones.js";
import { numberInput, paceInput, selectInput, textInput, checkbox, durationInput } from "../components/inputs.js";
import { defaultKm, isImperial } from "../units.js";
import { field, showIssues, clearIssues, focusField, redrawer, stopAtRefused } from "../components/fields.js";
import { typeChip, swatch } from "../components/chips.js";
import { openDialog, confirmDialog, toast } from "../components/dialog.js";
import { whereUsedText, defaultAfter, markMultiSport, showRefusal, focusAfterRemoval } from "./common.js";
import { openShareDialog } from "./share-export.js";
import { sportSwitch, askSport, noSetNote } from "./sports-common.js";
import { phaseConversion } from "./phase-conversion.js";
import { storedWatch, same } from "./changed-elsewhere.js";
import { openImportDialog, importExamples } from "./share-import.js";
import { issueList } from "../components/issues.js";
import { sportUI, profileSport, sharedWords, sizeOf, measuresKm, hasTargets, isOwnKind, ownBlockControls } from "../sports/index.js";

const clone = (x) => JSON.parse(JSON.stringify(x));
/** Whether this workout's name comes from a pattern (web/sports/ workout.namePattern: a flag, or per workout). */
const patterned = (ui, d) => (typeof ui.workout.namePattern === "function" ? ui.workout.namePattern(d) : ui.workout.namePattern);
const has = (v) => v !== null && v !== undefined;

/** A sport's own workout fields that have a value (web/sports/ workout.keep): {} for a sport without any. */
const keptFields = (sport, d) => Object.fromEntries(sportUI(sport).workout.keep.filter((k) => has(d[k]) && d[k] !== "").map((k) => [k, d[k]]));

/** The keys of a step or set block; what one holds beside them (a sport's own field) is kept as it is. */
const BLOCK_KEYS = ["id", "kind", "type", "ends", "km", "time", "lap_km", "share", "target", "progress_to", "note", "set", "params", "main", "reps", "skip_last", "blocks"];
const ownFields = (b) => Object.fromEntries(Object.entries(b).filter(([k, v]) => !BLOCK_KEYS.includes(k) && has(v)));

/** A workout as the API takes it: only the fields that apply to each block kind and each `ends`. */
export function cleanWorkout(d) {
  const ui = sportUI(d.sport);
  const block = (b) => {
    // a sport's own kind: every field it was given
    if (isOwnKind(b.kind)) return Object.fromEntries(Object.entries(b).filter(([, v]) => has(v) && v !== ""));
    if (b.kind === "set") {
      const params = b.params && Object.values(b.params).some(has) ? Object.fromEntries(Object.entries(b.params).filter(([, v]) => has(v))) : null;
      return { id: b.id, kind: "set", set: b.set, ...(params ? { params } : {}), ...(b.main ? { main: true } : {}), ...ownFields(b) };
    }
    if (b.kind === "repeat") return { id: b.id, kind: "repeat", reps: b.reps ?? 2, skip_last: !!b.skip_last, blocks: (b.blocks || []).map(block) };
    const out = { id: b.id, kind: "step", type: b.type, ends: b.ends };
    if (b.ends === "Distance") out.km = b.km ?? null;
    else if (b.ends === "Time") out.time = b.time ?? null;
    else if (b.ends === "Lap button") out.lap_km = b.lap_km ?? null;
    else out.share = b.share ?? 1;
    if (has(b.target)) out.target = b.target;
    if (b.type === ui.progressType && has(b.progress_to)) out.progress_to = b.progress_to;
    if (b.note) out.note = b.note;
    return { ...out, ...ownFields(b) };
  };
  return {
    id: d.id || "", name: d.name || "", sport: d.sport || defaultSport(), type: d.type || "",
    name_pattern: patterned(ui, d) ? d.name_pattern || "" : "",
    description: d.description || "", fill_min_km: has(d.fill_min_km) ? d.fill_min_km : null, halfway: !!d.halfway,
    blocks: (d.blocks || []).map(block), ...keptFields(ui.key, d),
  };
}

/** What a workout (or a template) holds, a line each, for the question when it was changed elsewhere
 *  (changed-elsewhere.js). A block is told by its line and, for a repeat, by the lines inside. */
export function workoutFields(w) {
  const d = cleanWorkout(w);
  const tp = typeByKey(d.type);
  const ctx = { targetName: (k) => (zoneByKey(k) || {}).name || k, setName: (id) => (setById(id) || {}).name || id,
    setDefaults: (id) => patternDefaults(setById(id)), typeDefaultZone: tp ? tp.default_zone : null, sport: d.sport, item: d };
  const line = (b, parent = null, depth = 0) => {
    const own = blockSummary(b, { ...ctx, parent, depth });
    return b.kind === "repeat" ? `${own} (${(b.blocks || []).map((x) => line(x, b, depth + 1)).join(", ")})` : own;
  };
  const kept = keptFields(d.sport, d);
  return [
    { key: "name", label: t("workouts.builder.name"), value: d.name, text: d.name },
    { key: "type", label: t("workouts.builder.type"), value: d.type, text: tp ? tp.name : d.type },
    { key: "name_pattern", label: t("workouts.builder.name_pattern"), value: d.name_pattern, text: d.name_pattern },
    { key: "description", label: t("workouts.builder.description"), value: d.description, text: d.description },
    { key: "fill_min_km", label: t("workouts.builder.fill_min"), value: d.fill_min_km, text: has(d.fill_min_km) ? fmtKm(d.fill_min_km, 2) : "" },
    { key: "halfway", label: t("workouts.builder.halfway_default"), value: d.halfway, text: t(d.halfway ? "common.yes" : "common.no") },
    ...(Object.keys(kept).length ? [{ key: "own", label: t("changed.other"), value: kept }] : []),
    ...d.blocks.map((b, i) => ({ key: `block_${b.id}`, label: t("changed.block", { n: i + 1 }), value: b, text: line(b) })),
    { key: "order", label: t("changed.blocks_order"), value: d.blocks.map((b) => b.id), order: true },
  ];
}

/** What a type holds, a line each (the same question). */
const typeFields = (types) => types.flatMap((tp) => {
  const nameOf = (key, list) => (key ? (list.find((x) => x.key === key) || {}).name || key : "");
  const part = (key, labelKey, value, text) => ({ key: `type_${tp.key}.${key}`, label: `${tp.name || tp.key}, ${t(labelKey)}`, value, text });
  return [
    { key: `type_${tp.key}`, label: tp.name || tp.key, value: true },
    part("name", "workouts.types.name", tp.name, tp.name),
    part("color", "workouts.types.color", String(tp.color || "").toUpperCase(), tp.color),
    part("default_zone", "workouts.types.default_zone", tp.default_zone, nameOf(tp.default_zone, state.ws.zones || [])),
    part("speed_type", "workouts.types.speed_type", tp.speed_type, nameOf(tp.speed_type, types)),
    part("quality", "workouts.types.quality", !!tp.quality, t(tp.quality ? "common.yes" : "common.no")),
    part("main_kinds", "workouts.types.main_kinds", tp.main_kinds, (tp.main_kinds || []).map((k) => enumLabel("set_kind", k)).join(", ")),
  ];
});

/** The types to save when the stored ones changed since the draft began: the ones changed here as they are here, the
 *  others as they are now (`was`: the stored ones the draft started from, `now`: the stored ones, `mine`: the draft). */
export function mergeTypes(was, now, mine) {
  const by = (list) => new Map(list.map((x) => [x.key, x]));
  const [a, b, m] = [was, now, mine].map(by);
  const kept = now.filter((x) => m.has(x.key) || !a.has(x.key)).map((x) => (m.has(x.key) && !same(m.get(x.key), a.get(x.key)) ? m.get(x.key) : x));
  return [...kept, ...mine.filter((x) => !b.has(x.key) && !(a.has(x.key) && same(x, a.get(x.key))))];
}

/** The name pattern of a copy: its leading literal word replaced by the new name (same rule as the server's D-W29). */
export function renamePattern(pattern, name) {
  const m = /^[^\s{]+/.exec(pattern || "");
  return m ? name + pattern.slice(m[0].length) : `${name} ${pattern || ""}`.trim();
}

/** A typed name in front of a template's pattern; one that starts with the main set's name gets a space ("Tuesday CSS 10×200"). */
const nameThen = (name, head) => (name && /^\{main\}/.test(head) ? `${name} ${head}` : `${name}${head}`);

/** A template as PUT /api/workout-template takes it: a workout without id, name and sport; no type = the most used one. */
export function cleanTemplate(d) {
  const { id, name, sport, ...rest } = cleanWorkout(d);
  return { ...rest, type: d.type || null };
}

/** A workout's name pattern without its leading literal word (the builder puts the typed name in front of a template's). */
export function patternBase(pattern) {
  const m = /^[^\s{]+/.exec(pattern || "");
  return m ? pattern.slice(m[0].length) : (pattern || "");
}

function* walk(blocks) {
  for (const b of blocks || []) {
    yield b;
    if (b.kind === "repeat") yield* walk(b.blocks);
  }
}

function nextBlockId(draft) {
  let n = 0;
  for (const b of walk(draft.blocks)) {
    const m = /^b(\d+)$/.exec(b.id || "");
    if (m) n = Math.max(n, Number(m[1]));
  }
  return `b${n + 1}`;
}

// A workout kept while a set is made for it ("+ Add set" with none of the sport): per athlete, in this browser, until
// the Workouts screen shows it again. Nothing typed is lost by going to Sets (or by a reload there).
const keptKey = () => `alex.kept_workout.${(state.setup && state.setup.athlete && state.setup.athlete.id) || ""}`;
export function keptWorkout() { try { return JSON.parse(localStorage.getItem(keptKey())); } catch (e) { return null; } }
function keepWorkout(v) {
  try { if (v) localStorage.setItem(keptKey(), JSON.stringify(v)); else localStorage.removeItem(keptKey()); return true; } catch (e) { return false; }
}

export async function mount(el, route) {
  let selected = route.id || null;         // a workout id, "new", or null
  let draft = null;
  let dirty = false;
  let saving = null;                       // the save that is running
  let adopted = null;                      // a new workout just saved while its draft changed: the draft goes on as this id
  let toTitle = false;                     // after a save the focus goes to the title of the saved workout
  let drawnFor = null;
  let shownFor = null;                     // the workout the block list last showed (its open line stays open)
  let asked = null;                        // the sport "New" was just given, for the draft about to start
  let typeFilter = null;
  let zones = [];                          // GET /api/zones rows
  let typeList = [];                       // GET /api/types (display order)
  let typeTouched = false;
  let patternAuto = false;
  let typesDraft = null;
  let typesDirty = false;
  let tplInfo = null;                      // GET /api/workout-template of the sport shown (QoL-20)
  let typesFrom = [];                      // the stored types the types draft started from
  let patternHead = "";                    // the name pattern a new workout's typed name goes in front of

  const sw = sportSwitch({ screen: "workouts", onChange: (v, was) => pickSport(v, was) });     // WP17: two or more sports
  const convert = phaseConversion();                                                          // WP17: notes -> sessions
  const typeSel = selectInput({ ariaKey: "workouts.library.type", allowEmpty: true, emptyKey: "workouts.library.all_types", options: [], onChange: (v) => { typeFilter = v; drawList(); } });
  const list = libraryList({
    titleKey: "workouts.library.title", dragKind: "workout",
    onSelect: (id) => { location.hash = `#/workouts/${encodeURIComponent(id)}`; },
  });
  const btnNew = h("button", { type: "button", class: "btn small primary", dataset: { action: "new" }, onclick: () => openFresh("new") }, t("workouts.library.new"));
  const btnDup = h("button", { type: "button", class: "btn small", dataset: { action: "duplicate" }, onclick: once(() => duplicate()) }, t("common.duplicate"));
  const btnDel = h("button", { type: "button", class: "btn small danger", dataset: { action: "delete" }, onclick: () => remove() }, t("common.delete"));
  const btnImport = h("button", { type: "button", class: "btn small", dataset: { action: "import-share" }, disabled: state.readOnly, onclick: () => openImportDialog() }, t("share.import_button"));
  const btnTpl = h("button", { type: "button", class: "item-name tpl-entry", dataset: { role: "template-entry" }, onclick: () => openFresh("template") },
    h("span", { class: "tpl-name" }, t("workouts.template.entry")), " ", h("span", { class: "tag", dataset: { role: "template-state" } }, t("workouts.template.builtin")));
  const pinned = h("div", { class: "lib-pinned", dataset: { role: "pinned" } }, btnTpl);
  const main = h("section", { class: "panel wo-builder" });
  const typesBox = h("section", { class: "panel wo-types", dataset: { role: "types" } });
  const examplesBox = h("div", { class: "lib-examples", dataset: { role: "examples" } });
  const aside = h("div");
  const pane = previewPane({ kind: "workout", typeLookup: (k) => typeByKey(k), sport: () => (draft || {}).sport,
    onIssues: (issues) => {
      // the time the preview starts with is too short for this workout: take the shortest that fits instead of refusing
      const fit = atDefaulted && draft ? sportUI(draft.sport).sizeThatFits(issues) : null;
      if (fit && fit !== atDuration.get()) { atDuration.set(fit); preview(); return; }
      showDraftIssues(issues); atDuration.estimate(pane.last && pane.last.est_duration_sec); watchers.forEach((fn) => fn(pane.last));
      updateRows();
    } });
  let atDefaulted = false;                 // "Preview at" still holds the time it started with
  // "Preview at": a km or a duration, as the workout's sport sizes its sessions (one of the two where it takes both)
  const atKm = numberInput({ value: defaultKm(10, 6), min: 0.5, max: 100, step: 0.5, ariaKey: "workouts.preview.at", distance: true,
    onInput: () => { atDefaulted = false; atDuration.set(null); preview(); }, onChange: () => preview() });
  const atDuration = durationInput({ ariaKey: "workouts.preview.at", onInput: () => { atDefaulted = false; atKm.set(null); preview(); }, onChange: () => preview() });
  const atFields = { km: field({ labelKey: "workouts.preview.at", control: atKm }), duration: field({ labelKey: "workouts.preview.at", control: atDuration }) };
  const previewPanel = h("div", { class: "panel" }, atFields.km, pane.el);
  const drawAt = () => {
    // with nothing open: the sport the library shows, or the only one in use
    const shown = draft ? draft.sport : sw.value() || (enabledSports().length === 1 ? enabledSports()[0] : null);
    const size = shown && !sportUI(shown).workout.previewAt ? {} : draft ? sizeOf(draft.sport, draft) : { km: true };
    // the sport's first kind of size first; with two, the second box says "or"
    const order = draft && sportInfo(draft.sport).size_kinds[0] === "time" ? ["duration", "km"] : ["km", "duration"];
    const two = order.every((k) => size[k]);
    for (const k of order) if (!size[k]) atFields[k].remove();
    let before = pane.el;                                  // moved only when out of place: a box typed in keeps its focus
    for (const k of order.filter((x) => size[x]).reverse()) {
      if (atFields[k].nextSibling !== before) previewPanel.insertBefore(atFields[k], before);
      atFields[k].querySelector("label").textContent = t(two && k === order[1] ? "workouts.preview.or" : "workouts.preview.at");
      before = atFields[k];
    }
  };
  /** The preview's size fields, or null while the workout needs one and none is typed. */
  const atSize = () => {
    const size = sizeOf(draft.sport, draft);
    const out = {};
    if (size.km && atKm.get()) out.km = atKm.get();
    if (size.duration && !out.km && atDuration.get()) out.duration = atDuration.get();
    return size.required && !out.km && !out.duration ? null : out;
  };
  /** Set the preview's size from a session (`next`, or none) when a workout is opened. */
  const resetAt = (next) => {
    const size = sizeOf(draft.sport, draft);
    const timed = size.duration && (!size.km || sportInfo(draft.sport).size_kinds[0] === "time");     // the sport's first size
    atKm.set(next ? next.km ?? null : size.km && !timed ? defaultKm(10, 6) : null);
    atDefaulted = !next && !!timed && !!(size.required || size.km);
    atDuration.set(next ? next.duration || null : atDefaulted ? sportUI(draft.sport).sizeDefault().duration : null);
    drawAt();
  };
  const usedBox = h("div", { class: "small", dataset: { role: "where-used" } });
  render(el, h("div", { class: "page three" },
    h("aside", { class: "panel" }, h("h2", null, t("workouts.library.title")), pinned, sw.el, convert.el, h("div", { class: "row" }, typeSel.el), list.el, examplesBox,
      h("div", { class: "row lib-actions" }, btnNew, btnDup, btnDel), h("div", { class: "row lib-import" }, btnImport)),
    h("div", null, main, typesBox),
    h("div", null,
      previewPanel,
      h("div", { class: "panel" }, h("h3", null, t("common.where_used")), usedBox))));

  const loadRefs = async () => {
    try { zones = await zoneRows(); } catch (e) { e.handled = true; zones = []; }
    try { typeList = await typesOrdered(); } catch (e) { e.handled = true; typeList = state.ws.types || []; }
  };

  // ------------------------------------------------------------------ library
  /** The sport of "New workout", its template and a new type: the one just asked for, else the one the library shows,
   *  else the default one. */
  const newSport = () => asked || sw.value() || defaultSport();
  const discardOk = () => confirmDialog({ titleKey: "common.confirm", messageKey: "workouts.builder.discard_confirm", confirmKey: "workouts.builder.discard" });
  /** Draw the open new workout or template again, for the sport chosen now. */
  const startAgain = () => { clean(); drawnFor = null; return drawMain(); };
  /** "New workout" / "New workout template" of the library's sport (asked on All when several are in use); the same one
   *  already open stays as it is. */
  const openFresh = async (which) => {
    const want = sw.value() || await askSport(enabledSports(), which === "template" ? "workouts.template.which_sport" : "common.which_sport");
    if (!want) return;
    asked = want;
    if (selected !== which) { location.hash = `#/workouts/${which}`; return; }
    if (!draft || draft.sport === want || (unsaved() && !await discardOk())) { asked = null; return; }
    await startAgain();
  };
  /** The library's sport switch: a new workout or template that is open follows it (asked first when it was edited). */
  const pickSport = async (v, was) => {
    const follows = v && draft && (selected === "new" || selected === "template") && draft.sport !== v;
    if (follows && unsaved() && !await discardOk()) { sw.set(was); drawList(); return; }
    asked = null;
    drawList();
    drawTypes();
    if (follows) await startAgain();
  };

  const drawList = () => {
    sw.refresh();
    const sport = sw.value();
    if (!draft) drawAt();
    convert.refresh(sport);
    // the workouts of a sport that is switched off stay in the file, out of sight
    const ws = (state.ws.workouts || []).filter((w) => !enabledSports().length || enabledSports().includes(sportOf(w)));
    const types = (typeList.length ? typeList : state.ws.types || []).filter((tp) => ws.some((w) => w.type === tp.key && (!sport || w.sport === sport)));
    typeSel.setOptions(types.map((tp) => ({ value: tp.key, label: tp.name })), types.some((tp) => tp.key === typeFilter) ? typeFilter : null);
    if (!types.some((tp) => tp.key === typeFilter)) typeFilter = null;
    list.setItems(ws.filter((w) => (!sport || w.sport === sport) && (!typeFilter || w.type === typeFilter)).map((w) => ({
      id: w.id, name: w.name, color: typeColor(w.type), tag: (typeByKey(w.type) || {}).name, wrap: sportOf(w) !== profileSport().key,
    })));
    const existing = !!workoutById(selected) && selected !== "new";
    pinned.classList.toggle("sel", selected === "template");
    if (selected === "template") btnTpl.setAttribute("aria-current", "true"); else btnTpl.removeAttribute("aria-current");
    const yours = !!((state.ws.settings || {}).new_workout || {})[newSport()];
    btnTpl.querySelector("[data-role=template-state]").textContent = t(yours ? "workouts.template.yours" : "workouts.template.builtin");
    btnDup.disabled = !existing;
    btnDel.disabled = !existing;
    drawExamples();
  };

  /** "Add the example ...": for each sport on screen that brings some (web/sports/ workout.examples) and has no
   *  workout yet. They come in through the normal import preview; nothing is added without its Import button. */
  const drawExamples = () => {
    const shown = sw.value() ? [sw.value()] : enabledSports();
    render(examplesBox, shown.map((k) => {
      const { examples } = sportUI(k).workout;
      if (!examples || (state.ws.workouts || []).some((w) => sportOf(w) === k)) return null;
      return h("button", { type: "button", class: "btn small", dataset: { action: "add-examples", sport: k }, disabled: state.readOnly, onclick: () => importExamples(examples) }, t(examples.labelKey));
    }));
  };

  // "+ Add set" with none: make one (the draft is kept), or bring the sport's examples in without leaving
  const noSetBox = h("div", { hidden: true });             // (an empty box would still take its space)
  const showNote = (note) => { noSetBox.hidden = !note; render(noSetBox, note); };
  const noSetGone = () => { if (draft && (state.ws.sets || []).some((s) => sportOf(s) === draft.sport)) showNote(null); };
  const makeSet = async () => {
    if (!await typing().enter(ed)) return;               // half typed and unreadable: it says so and stays
    const held = { selected, draft, typeTouched, patternAuto, patternHead, afterChoice, tplInfo, from: watch.base() };
    if (!keepWorkout(held)) { toast(t("errors.unknown"), { kind: "error" }); return; }
    clean();
    location.hash = `#/sets/new?sport=${encodeURIComponent(draft.sport)}`;
  };
  const showNoSet = () => showNote(noSetNote({ sport: draft.sport, makeSet, addExamples: (examples) => importExamples(examples, { navigate: false }) }));

  const usedList = (wu) => {
    const plans = (wu.plans || []).map((id) => (planById(id) || {}).name || id);
    return h("div", null, h("p", { class: "small" }, whereUsedText(wu)), plans.length ? h("ul", { class: "small", dataset: { role: "used-list" } }, plans.map((n) => h("li", null, n))) : null);
  };
  const inUse = (wu) => !!wu && ((wu.plans || []).length || wu.calendar_future);

  const duplicate = async () => {
    const w = workoutById(selected);
    if (!w || (unsaved() && !await discardOk())) return;             // the copy is of the saved one
    const copy = cleanWorkout(w);
    copy.id = "";
    copy.name = t("workouts.duplicate.name", { name: w.name });
    copy.name_pattern = renamePattern(w.name_pattern, copy.name);
    const made = await api.post("/api/workouts", copy);
    clean();
    location.hash = `#/workouts/${encodeURIComponent(made.id)}`;
  };

  const remove = async () => {
    const w = workoutById(selected);
    if (!w) return;
    let wu = null;
    try { wu = await api.get("/api/where-used", { query: { kind: "workout", id: w.id } }); } catch (e) { e.handled = true; }
    const blocked = (x) => openDialog({
      titleKey: "workouts.delete.blocked_title", body: h("div", { dataset: { role: "blocked" } }, h("p", null, t("workouts.delete.blocked", { name: w.name })), usedList(x)),
      actions: [{ labelKey: "common.close", value: true, kind: "primary" }],
    });
    if (inUse(wu)) { await blocked(wu); return; }
    if (!await confirmDialog({ titleKey: "workouts.delete.title", messageKey: "workouts.delete.confirm", params: { name: w.name }, confirmKey: "common.delete", danger: true })) return;
    try {
      await api.del(`/api/workouts/${encodeURIComponent(w.id)}`);
      clean();
      location.hash = "#/workouts";
    } catch (e) {
      if (e.kind === "in_use") { e.handled = true; await blocked((e.detail || {}).where_used || wu); } else throw e;
    }
  };

  // ------------------------------------------------------------------ preview and issues
  /** What a sport sends beside the blocks (exercises not saved yet, web/sports/ blocks.extras). */
  const extrasOf = () => sportUI(draft.sport).blocks.extras(draft.blocks);
  const preview = () => {
    if (!draft) { pane.clear(); return; }
    drawAt();
    showFill();
    const size = atSize() && { ...atSize(), ...extrasOf() };
    if (!size) { pane.clear(); return; }
    if (selected === "template") {
      // the template has no name: preview it under a sample name, and with the type a new workout would get
      const def = cleanWorkout(draft);
      const name = t("workouts.template.sample_name");
      pane.update({ definition: { ...def, id: "wo_draft", name, name_pattern: nameThen(name, def.name_pattern || ""), type: draft.type || (tplInfo && tplInfo.draft.type) || "" }, ...size });
      return;
    }
    pane.update({ definition: { ...cleanWorkout(draft), id: draft.id || "wo_draft" }, ...size });
  };
  const showDraftIssues = (issues) => {
    if (!draft || !formBox.isConnected) return;
    showIssues(main, (issues || []).filter((i) => i.where && i.where.kind === "workout"), { summary: true });
  };

  /** What a sport keeps of the text typed on its lines and not in the blocks yet (web/sports/ blocks.typing). */
  const typing = () => sportUI(draft.sport).blocks.typing;
  /** Something changed or typed isn't saved. */
  const unsaved = () => dirty || (!!draft && typing().left(ed));
  /** What is typed and changed here is given up, or saved. */
  const clean = () => { dirty = false; if (draft) typing().forget(ed); };
  /** The stored workout, or the sport's saved template ({template: null} while it is the built-in one). */
  const readStored = () => (selected === "template" ? draft && { template: (state.ws.settings.new_workout || {})[draft.sport] || null, sport: draft.sport } : workoutById(selected));
  const storedFields = (x) => (!("template" in x) ? workoutFields(x)
    : [{ key: "template", label: t("workouts.template.title"), value: !!x.template, text: t(x.template ? "workouts.template.yours" : "workouts.template.builtin") },
      ...(x.template ? workoutFields({ ...x.template, sport: x.sport }).filter((f) => f.key !== "name") : [])]);
  const watch = storedWatch({ read: readStored, fields: storedFields, name: () => (selected === "template" ? t("workouts.template.title") : draft.name) });
  /** Whether the draft may be written over the stored one; a change made elsewhere asks. */
  const mayWrite = async () => {
    if (selected === "new") return true;
    const mine = draft;
    const answer = await watch.ask();
    if (draft !== mine) return false;
    if (answer === "theirs") await startAgain();
    if (answer === "new") await write("again");
    return answer === "write";
  };
  const touch = () => { dirty = true; bar(); preview(); };
  const saveBtn = h("button", { type: "button", class: "btn primary", dataset: { action: "save" }, onclick: () => save() }, t("common.save"));
  const discardBtn = h("button", { type: "button", class: "btn", dataset: { action: "discard" }, onclick: () => { clean(); drawnFor = null; drawMain(); } }, t("workouts.builder.discard"));
  const dirtyTag = h("span", { class: "tag warn", dataset: { role: "unsaved" } }, t("workouts.builder.unsaved"));
  const bar = () => {
    const more = unsaved();
    saveBtn.disabled = !more;
    discardBtn.hidden = !more;
    dirtyTag.hidden = !more;
  };

  // ------------------------------------------------------------------ blocks
  const draftType = () => typeByKey(draft.type) || typeList.find((x) => x.key === draft.type) || null;
  const ctx = () => {
    const tp = draftType();
    return {
      targetName: (k) => (zoneByKey(k) || {}).name || k,
      setName: (id) => (setById(id) || {}).name || id,
      setDefaults: (id) => patternDefaults(setById(id)),
      typeDefaultZone: tp ? tp.default_zone : null,
      sport: draft.sport,
      preview: () => pane.last,
    };
  };
  const zonesOf = (sp) => zones.filter((r) => sportOf(r.zone) === sp);
  const zoneOptions = (sp) => zonesOf(sp).map((r) => ({ value: r.zone.key, label: r.zone.name || r.zone.key }));
  const setsOf = (sp) => (state.ws.sets || []).filter((s) => sportOf(s) === sp);
  /** Where a block is, as a sport's own words and editor get it (web/sports/index.js `at`). */
  const placeOf = (b) => {
    const find = (blocks, parent, depth) => {
      for (const x of blocks || []) {
        if (x === b) return { parent, depth };
        const hit = x.kind === "repeat" ? find(x.blocks, x, depth + 1) : null;
        if (hit) return hit;
      }
      return null;
    };
    return { ...ctx(), item: draft, ...(find(draft.blocks, null, 0) || { parent: null, depth: 0 }) };
  };
  const refreshSummary = (b, rowEl = blocksBox.querySelector(`[data-block="${CSS.escape(b.id)}"]`)) => {
    const node = rowEl && rowEl.querySelector(":scope > .blockline .summary");
    if (node) showSummary(node, b, placeOf(b));
  };

  const stepEditor = (b, rowEl) => {
    const upd = () => { touch(); refreshSummary(b, rowEl); };
    const labelled = (labelKey, node) => h("label", { class: "small inline-field" }, t(labelKey), node);
    const ui = sportUI(draft.sport);
    const progressing = !!ui.progressType && b.type === ui.progressType;
    const typeIn = selectInput({
      ariaKey: "workouts.builder.step_type", options: ui.info.step_types.map((x) => ({ value: x, label: enumLabel("step_type", x) })), value: b.type,
      onChange: (v) => {
        b.type = v;
        if (v === ui.progressType) { b.ends = "Fill"; b.share = b.share ?? 1; }
        touch(); drawBlocks();
      },
    });
    const endsIn = selectInput({
      ariaKey: "workouts.builder.step_ends", options: ui.info.end_kinds.map((x) => ({ value: x, label: enumLabel("ends", x) })), value: b.ends, disabled: progressing,
      onChange: (v) => {
        b.ends = v;
        for (const [k, x] of Object.entries(ui.endValue(v, ui.info))) if (!has(b[k]) || b[k] === "") b[k] = x;
        touch(); drawBlocks();
      },
    });
    const num = (key, labelKey, o = {}) => labelled(labelKey, numberInput({ value: b[key], min: 0, ariaKey: labelKey, ...o, onInput: (v) => { if (v !== undefined) { b[key] = v; upd(); } } }).el);
    const value = b.ends === "Distance" ? num("km", "workouts.builder.step_km", { step: 0.1, distance: true })
      : b.ends === "Lap button" ? measuresKm(ui.info) && num("lap_km", "workouts.builder.step_lap_km", { step: 0.1, distance: true })
        : b.ends === "Fill" ? num("share", "workouts.builder.step_share", { step: 0.1, min: 0.1 })
          : labelled("workouts.builder.step_time", paceInput({ value: b.time, ariaKey: "workouts.builder.step_time", allowEmpty: false, onInput: (v) => { if (v) { b.time = v; upd(); } } }).el);
    const tp = draftType();
    const targets = hasTargets(ui.info);              // a sport that sends no target has none to pick
    const target = targetPicker({
      rows: zonesOf(draft.sport), value: b.target ?? null, typeDefault: tp && !(ui.info.steps_without_zone || []).includes(b.type) ? (tp.default_zone ?? null) : null, ariaKey: "workouts.builder.step_target",
      onChange: (v) => { b.target = v; upd(); },
    });
    const progress = progressing
      ? labelled("workouts.builder.step_progress_to", selectInput({ ariaKey: "workouts.builder.step_progress_to", allowEmpty: true, emptyLabel: "—", options: zoneOptions(draft.sport), value: b.progress_to ?? null, onChange: (v) => { b.progress_to = v; upd(); } }).el)
      : null;
    const note = labelled("workouts.builder.step_note", textInput({ value: b.note, ariaKey: "workouts.builder.step_note", onInput: (v) => { b.note = v; upd(); } }).el);
    return h("div", { class: "row block-edit step-edit" }, labelled("workouts.builder.step_type", typeIn.el), labelled("workouts.builder.step_ends", endsIn.el), value,
      targets ? h("div", { class: "inline-field target-field" }, h("span", { class: "small" }, t("workouts.builder.step_target")), target.el) : null, progress,
      ui.blocks.fields(b, placeOf(b), ed), note);
  };

  const setMain = (b, on_) => {
    for (const x of walk(draft.blocks)) if (x.kind === "set") x.main = false;
    b.main = !!on_;
    proposeType();
    touch(); drawBlocks();
  };

  const setEditor = (b, rowEl) => {
    const picker = setPicker({
      sets: setsOf(draft.sport), value: { set: b.set, params: b.params || null }, path: `blocks.${b.id}.`,
      onChange: (v) => { b.set = v.set; b.params = v.params; proposeType(); touch(); refreshSummary(b, rowEl); },
      onInput: (v) => { b.set = v.set; b.params = v.params; touch(); refreshSummary(b, rowEl); },
    });
    const mainIn = checkbox({ labelKey: "workouts.builder.main_flag", checked: !!b.main, onChange: (v) => setMain(b, v) });
    mainIn.input.dataset.role = "main-flag";
    return h("div", { class: "block-edit set-edit" }, picker.el, h("div", { class: "main-flag" }, mainIn.el));
  };

  const repeatEditor = (b, rowEl) => {
    const upd = () => { touch(); refreshSummary(b, rowEl); };
    const ui = sportUI(draft.sport);
    const reps = numberInput({ value: b.reps, min: 1, max: 100, integer: true, ariaKey: ui.words.reps, onInput: (v) => { if (v) { b.reps = v; upd(); } } });
    const skip = checkbox({ labelKey: ui.words.skipLast, checked: !!b.skip_last, onChange: (v) => { b.skip_last = v; upd(); } });
    return h("div", { class: "row block-edit" },
      h("label", { class: "small inline-field" }, t(ui.words.reps), reps.el), skip.el, ui.blocks.add(ed, b));
  };

  /** A block of a sport's own kind: the fields the vocabulary lists for it. */
  const ownEditor = (b) => h("div", { class: "row block-edit" }, ownBlockControls(b, sportInfo(draft.sport).block_kinds[b.kind], (name, v) => ed.patch(b, { [name]: v })));

  // ------------------------------------------------------------------ what a sport's own file gets (web/sports/index.js `ed`)
  let watchers = [];                       // onPreview functions of the form's fields, then of the block list
  let formWatchers = 0;
  let openId = null;                       // the open block, where a sport's blocks read as their text
  const patchInto = (target, values) => {
    for (const [k, v] of Object.entries(values)) { if (has(v)) target[k] = v; else delete target[k]; }
  };
  const ed = {
    day: false,
    get sport() { return draft.sport; },
    get ui() { return sportUI(draft.sport); },
    get item() { return draft; },
    preview: () => pane.last,
    onPreview: (fn) => { watchers.push(fn); fn(pane.last); },
    patch: (b, values) => { patchInto(b, values); if (Object.keys(values).length) touch(); else preview(); refreshSummary(b); },  // {} = repaint: nothing to save
    set: (values) => { patchInto(draft, values); touch(); },
    add: (blocks, into, how) => addBlocks(blocks, into, how),
    blocks: () => walk(draft.blocks),
    close: () => { openId = null; drawBlocks(); },
    open: (id) => { openId = id; drawBlocks(); },
    redraw: () => drawBlocks(),
    redrawForm: () => drawForm(),
    typing: () => bar(),
    noSet: () => showNoSet(),
  };

  const removeBtn = (b, parent, inside) => h("button", {
    type: "button", class: "btn small", dataset: { action: "remove-block" }, "aria-label": t("workouts.builder.remove_block"), title: t("workouts.builder.remove_block"),
    onclick: () => {
      const i = parent.indexOf(b);
      if (i >= 0) parent.splice(i, 1);
      typing().forget(ed, b.id);
      sportUI(draft.sport).blocks.tidy(draft.blocks);
      proposeType(); touch(); drawBlocks();
      if (sportUI(draft.sport).blocks.collapsed) focusAfterRemoval(formBox, parent[i], inside);
    },
  }, "×");

  /** Open a block's fields (closing the one that was open), or close it; the focus follows. */
  const toggle = (b) => {
    openId = openId === b.id ? null : b.id;
    drawBlocks();
    const row = blocksBox.querySelector(`[data-block="${CSS.escape(b.id)}"]`);
    const fields = openId && row && (row.querySelector(":scope > .blockline ~ * [data-autofocus]") || row.querySelector(":scope > .blockline ~ * :is(input, select, textarea)"));
    const to = fields || (row && row.querySelector(".row-toggle"));
    if (to) to.focus();
  };
  const rowNode = (b, parent, inside = null, depth = 0) => {
    let node;
    const ui = sportUI(draft.sport);
    const at = { ...ctx(), item: draft, parent: inside, depth };
    const folds = ui.blocks.collapsed && b.kind !== "repeat";
    const children = b.kind === "repeat" ? (b.blocks || []).map((c) => rowNode(c, b.blocks, b, depth + 1)) : null;
    node = blockRow({
      block: b, ctx: at, handle: true, actions: [removeBtn(b, parent, inside)], children,
      extra: null, ...(folds ? { open: openId === b.id, onToggle: () => toggle(b) } : {}),
    });
    if (!folds || openId === b.id) {
      const extra = ui.blocks.editor(b, { ...at, library: null, typed: b }, ed)
        || (b.kind === "set" ? setEditor(b, node) : b.kind === "repeat" ? repeatEditor(b, node)
          : isOwnKind(b.kind) ? ownEditor(b) : stepEditor(b, node));
      node.querySelector(":scope > .blockline").after(extra);
    }
    if (b.kind === "repeat" && !ui.blocks.dragInto) {       // else one sortable for the whole list (drawBlocks)
      const body = node.querySelector(":scope > .group-body");
      makeSortable(body, { onMove: (from, to) => { b.blocks = moveItem(b.blocks, from, to); touch(); drawBlocks(); } });
    }
    return node;
  };

  const blocksBox = h("div", { class: "blocks-box", dataset: { field: "blocks" } });
  let afterChoice;                         // the "Add after" choice (undefined = after the last block)
  const afterSel = selectInput({ ariaKey: "workouts.builder.add_after", options: [], onChange: (v) => { afterChoice = v; } });
  const refusal = h("p", { class: "field-issue", role: "alert", hidden: true, dataset: { role: "nest-refusal" } });

  const drawBlocks = () => {
    watchers.length = formWatchers;
    const c = { ...ctx(), item: draft };
    const listEl = h("div", { class: "block-list wo-block-list" }, draft.blocks.map((b) => rowNode(b, draft.blocks)));
    const ui = sportUI(draft.sport);
    if (ui.blocks.dragInto) {
      const byId = (id) => [...walk(draft.blocks)].find((b) => b.id === id);
      makeTreeSortable(listEl, {
        scope: blocksBox,
        accept: (id, roundId) => ui.blocks.dragInto(byId(id), byId(roundId)),
        onMove: (id, roundId, beforeId) => {
          const moved = moveInTree(draft.blocks, id, roundId, beforeId);
          if (!moved) return;
          ui.blocks.moved(moved.block, moved.round);
          ui.blocks.tidy(draft.blocks);
          proposeType(); touch(); drawBlocks();
        },
      });
    } else makeSortable(listEl, { onMove: (from, to) => { draft.blocks = moveItem(draft.blocks, from, to); touch(); drawBlocks(); } });
    render(blocksBox, draft.blocks.length ? listEl : h("p", { class: "muted small" }, t(sportUI(draft.sport).words.noBlocks)), h("div", { class: "field-issues" }));
    const opts = [{ value: null, label: t("workouts.builder.add_at_start") }];
    const list = (blocks, num, depth, parent, inside) => (blocks || []).forEach((b, i) => {
      const n = num ? `${num}.${i + 1}` : `${i + 1}`;
      const short = blockName(b, { ...c, parent, depth });
      opts.push({ value: b.id, label: depth ? `${"   ".repeat(depth)}↳ ${n} ${short} (${t(sportUI(draft.sport).words.addInside, { name: inside })})` : `${n}. ${short}` });
      if (b.kind === "repeat") list(b.blocks, n, depth + 1, b, short);
    });
    list(draft.blocks, "", 0, null, "");
    const last = defaultAfter(draft.blocks, draft.sport);
    if (afterChoice === undefined || !opts.some((o) => o.value === afterChoice)) afterChoice = last;
    afterSel.setOptions(opts, afterChoice);
    refusal.hidden = true;
  };

  /** Where "Add after" points: {list, index, depth}. */
  const place = () => {
    const after = sportUI(draft.sport).blocks.addAfter ? afterSel.get() : defaultAfter(draft.blocks, draft.sport);
    if (!after) return { list: draft.blocks, index: 0, depth: 0 };
    const find = (blocks, depth) => {
      const i = blocks.findIndex((b) => b.id === after);
      if (i >= 0) return { list: blocks, index: i + 1, depth };
      for (const r of blocks) {
        const hit = r.kind === "repeat" ? find(r.blocks || [], depth + 1) : null;
        if (hit) return hit;
      }
      return null;
    };
    return find(draft.blocks, 0) || { list: draft.blocks, index: draft.blocks.length, depth: 0 };
  };
  /** Add blocks (without ids: they get the next ones), one or several, where "Add after" points or at the end of the
   *  repeat `into` (`how`: {at: "start" | "end", before: id, open: false}). False, with the reason shown, when the sport
   *  doesn't let one go that deep. */
  const addBlocks = (blocks, into = null, how = {}) => {
    const ui = sportUI(draft.sport);
    if (into) into.blocks = into.blocks || [];
    const where = into ? { list: into.blocks, index: into.blocks.length, depth: placeOf(into).depth + 1 }
      : how.at === "start" ? { list: draft.blocks, index: 0, depth: 0 } : how.at === "end" ? { list: draft.blocks, index: draft.blocks.length, depth: 0 } : place();
    const before = how.before ? where.list.findIndex((b) => b.id === how.before) : -1;
    if (before >= 0) where.index = before;
    if (!blocks.every((b) => canNest(b, where.depth, sportInfo(draft.sport).max_repeat_depth))) {
      refusal.textContent = t(ui.words.refusedNest);
      refusal.hidden = false;
      return false;
    }
    let n = Number(nextBlockId(draft).slice(1));
    const numbered = (b) => { const id = `b${n++}`; return { ...b, id, ...(b.blocks ? { blocks: b.blocks.map(numbered) } : {}) }; };
    const added = blocks.map(numbered);
    if (!added.length) return true;
    // the first set of a new ride is its main one (web/sports/ firstSetIsMain), so the type is proposed from it
    if (selected === "new" && ui.firstSetIsMain && added.length === 1 && added[0].kind === "set"
      && ![...walk(draft.blocks)].some((b) => b.kind === "set")) added[0].main = true;
    where.list.splice(where.index, 0, ...added);
    afterChoice = !into && where.depth === 0 ? added[added.length - 1].id : afterChoice;
    openId = added.length === 1 && added[0].kind !== "repeat" && how.open !== false ? added[0].id : null;
    proposeType();
    noSetGone();
    touch(); drawBlocks();
    return true;
  };

  // ------------------------------------------------------------------ type proposal
  const typeNote = h("div", { class: "small", dataset: { role: "type-note" } });
  let typeIn = null;
  const proposed = () => {
    const m = [...walk(draft.blocks)].find((b) => b.kind === "set" && b.main);
    const s = m ? setById(m.set) : null;
    if (!s) return null;
    return typeList.find((tp) => (tp.main_kinds || []).includes(s.kind) && tp.sport === draft.sport) || null;
  };
  const proposeType = () => {
    if (!draft || !typeNote) return;
    if (selected === "template") { render(typeNote); return; }
    const p = proposed();
    if (p && p.key !== draft.type && !typeTouched && selected === "new") {
      draft.type = p.key;
      if (typeIn) typeIn.set(p.key);
      drawTypeHelp();
    }
    render(typeNote, p && p.key !== draft.type
      ? [t("workouts.builder.type_proposal", { type: p.name }), " ", h("button", { type: "button", class: "btn small", dataset: { action: "use-type" }, onclick: () => { draft.type = p.key; typeTouched = true; if (typeIn) typeIn.set(p.key); drawTypeHelp(); proposeType(); touch(); drawBlocks(); } }, t("workouts.builder.use_type", { type: p.name }))]
      : null);
  };
  /** The rows that say something of the preview (web/sports/ blocks.liveRows), after an answer. */
  const updateRows = () => {
    if (!draft || !sportUI(draft.sport).blocks.liveRows) return;
    for (const b of walk(draft.blocks)) {
      const node = blocksBox.querySelector(`[data-block="${CSS.escape(b.id)}"]`);
      if (node && b.kind !== "repeat") showSummary(node.querySelector(":scope > .blockline .summary"), b, placeOf(b));
    }
  };
  const typeHelp = h("p", { class: "small muted", dataset: { role: "type-help" } });
  const drawTypeHelp = () => {
    const tp = draftType();
    const ui = sportUI(draft.sport);
    // the type is proposed from the main set's kind, so only a sport with sets says so
    render(typeHelp, ui.info.set_kinds.length ? t("workouts.builder.type_help") : null,
      tp && tp.default_zone && hasTargets(ui.info) ? [" ", t(ui.words.defaultZone, { zone: ctx().targetName(tp.default_zone) })] : null);
  };

  // ------------------------------------------------------------------ the form
  const formBox = h("div");
  let fillField = null;
  /** "Fill minimum (km)" counts only for a session sized by km: a sport sized by time first shows it with a value or a
   *  preview in km. */
  const showFill = () => {
    if (fillField) fillField.hidden = sportInfo(draft.sport).size_kinds[0] !== "distance" && !has(draft.fill_min_km) && !atKm.get();
  };
  const drawForm = () => {
    watchers = [];
    const nameIn = textInput({
      value: draft.name, ariaKey: "workouts.builder.name",
      onInput: (v) => {
        draft.name = v || "";
        if (patternAuto) { draft.name_pattern = nameThen(draft.name, patternHead); patternIn.set(draft.name_pattern); drawKmHint(); }
        touch();
      },
    });
    // a template's pattern goes right after the typed name, so its leading space (" {main}...") counts: read the raw text
    const patternIn = textInput({ value: draft.name_pattern, ariaKey: "workouts.builder.name_pattern", onInput: (v) => { draft.name_pattern = (selected === "template" ? patternIn.input.value : v) || ""; patternAuto = false; drawKmHint(); touch(); } });
    // QoL-15: in miles, a pattern that still says "{km}" puts kilometres in the Garmin name; {dist} follows the setting
    const kmHint = h("p", { class: "small units-km-hint", dataset: { role: "km-hint" } });
    const drawKmHint = () => { kmHint.hidden = !(isImperial() && /\{km\}/.test(draft.name_pattern || "")); kmHint.textContent = t("workouts.builder.km_hint"); };
    drawKmHint();
    const isTpl = selected === "template";
    typeIn = selectInput({
      ariaKey: "workouts.builder.type", allowEmpty: isTpl || !draft.type, emptyKey: isTpl ? "workouts.template.type_auto" : "workouts.builder.no_type",
      options: (typeList.length ? typeList : state.ws.types || []).filter((tp) => !draft.sport || tp.sport === draft.sport).map((tp) => ({ value: tp.key, label: tp.name })),
      value: draft.type || null,
      onChange: (v) => { draft.type = v; typeTouched = true; drawTypeHelp(); proposeType(); touch(); drawBlocks(); },
    });
    const fillIn = numberInput({
      value: draft.fill_min_km, min: 0, max: 100, step: 0.5, ariaKey: "workouts.builder.fill_min", distance: true,
      placeholder: t("workouts.fill_min_global", { dist: fmtKm(state.ws.settings.fill_min_km, 2) }),
      onInput: (v) => { if (v !== undefined) { draft.fill_min_km = v; touch(); } },
    });
    const halfIn = checkbox({ labelKey: "workouts.builder.halfway_default", checked: draft.halfway, onChange: (v) => { draft.halfway = v; touch(); } });
    const ui = sportUI(draft.sport);
    const info = ui.info;
    const own = ui.workout.fields(ed);
    formWatchers = watchers.length;
    const named = patterned(ui, draft);       // a name typed, or made from a pattern
    const lined = ui.workout.shown(draft);    // a workout with lines (a swim in open water has none)
    fillField = info.size_kinds.includes("distance") && info.fill !== "none"
      ? field({ labelKey: "workouts.builder.fill_min", control: fillIn, path: "fill_min_km", helpKey: "workouts.builder.fill_min_help" }) : null;
    showFill();
    const descIn = textInput({ value: draft.description, ariaKey: "workouts.builder.description", onInput: (v) => { draft.description = v || ""; touch(); } });
    render(formBox,
      // without a name pattern the few fields go on one row, the name wider (styles: wo-lines-head)
      h("div", { class: ["grid3", !named && "wo-lines-head", !named && isTpl && "no-name"] },
        isTpl ? null : field({ labelKey: "workouts.builder.name", control: nameIn, path: "name" }),
        field({ labelKey: "workouts.builder.type", control: typeIn, path: "type", helpKey: isTpl ? "workouts.template.type_help" : undefined }),
        own,
        fillField,
        named ? h("div", { class: "span2" }, field({ labelKey: "workouts.builder.name_pattern", control: patternIn, path: "name_pattern", helpKey: ui.words.patternHelp }), kmHint) : null,
        info.halfway ? h("div", { class: "field" }, halfIn.el) : null,
        h("div", { class: "span3" }, field({ labelKey: "workouts.builder.description", control: descIn, path: "description" }))),
      typeHelp, typeNote,
      lined ? [h("h2", null, t("workouts.builder.blocks")),
        h("p", { class: "small muted" }, t(ui.words.blocksHelp), info.set_kinds.length ? [" ", t("workouts.builder.main_flag_help")] : null),
        blocksBox,
        h("div", { class: "row add-row" },
          ui.blocks.addAfter ? h("label", { class: "small inline-field" }, t("workouts.builder.add_after"), afterSel.el) : null,
          ui.blocks.add(ed, null))] : null,
      noSetBox,
      refusal);
    showNote(null);
    drawTypeHelp();
    if (lined) drawBlocks(); else render(blocksBox);
    proposeType();
  };

  // ------------------------------------------------------------------ saving (D-W89, D-W98)
  const impactDialog = async (impact, wu) => {
    const c = ctx();
    const carried = impact.carried || [];
    const nameIn = textInput({ value: t("workouts.impact.new_name_default", { name: draft.name }), ariaKey: "workouts.impact.new_name" });
    const body = h("div", { dataset: { role: "impact" } },
      h("p", null, impact.future_days
        ? t("workouts.impact.changes", { future: impact.future_days, on_garmin: impact.on_garmin, renamed: impact.renamed })
        : t("workouts.impact.none")),
      (impact.by_plan || []).length || impact.by_hand
        ? h("ul", { class: "small", dataset: { role: "impact-groups" } },
          (impact.by_plan || []).map((p) => h("li", null, t("workouts.impact.by_plan", { name: p.name, days: p.days }))),
          impact.by_hand ? h("li", null, t("workouts.impact.by_hand", { count: impact.by_hand })) : null)
        : null,
      impact.edited ? h("p", { class: "small", dataset: { role: "impact-edited" } }, t("workouts.impact.edited", { count: impact.edited })) : null,
      impact.own_order ? h("p", { class: "small", dataset: { role: "impact-own-order" } }, t("workouts.impact.own_order", { count: impact.own_order })) : null,
      carried.length ? h("div", { dataset: { role: "impact-carried" } },
        h("h3", null, t("workouts.impact.carried_title")),
        h("p", { class: "small muted" }, t("workouts.impact.carried_help")),
        h("ul", { class: "small" }, carried.map((x) => h("li", null, x.kind === "plan_day"
          ? t("workouts.impact.carried_plan_day", { plan: (planById(x.plan) || {}).name || x.plan, week: x.week, weekday: x.weekday, block: blockSummary(x.block, c) })
          : t("workouts.impact.carried_session", { date: x.date, block: blockSummary(x.block, c) }))))) : null,
      usedList(wu),
      field({ labelKey: "workouts.impact.new_name", control: nameIn }));
    const choice = await openDialog({
      titleKey: "workouts.impact.title", body, wide: true,
      actions: [
        { labelKey: "common.cancel", value: "cancel" },
        { labelKey: "workouts.impact.as_new", value: "new" },
        { labelKey: "workouts.impact.apply", value: "save", kind: "primary" },
      ],
    });
    return { choice, name: nameIn.get() };
  };

  /** After a save: only what was sent is clean. True when more was changed or typed meanwhile: the draft goes on, unsaved. */
  const settle = (sent, now, stored) => {
    dirty = JSON.stringify(now) !== JSON.stringify(sent);
    sportUI(draft.sport).blocks.saved(draft.blocks, sent.blocks, stored);
    toTitle = !unsaved();
    return !toTitle;
  };
  const saidSaved = (more, name, text) => toast(more ? t("common.saved_more", { name }) : text, { kind: more ? "warn" : "ok" });

  /** asNew: true for a copy beside the stored one, "again" for one that was deleted elsewhere. */
  const write = async (asNew, newName) => {
    if (!asNew && !await mayWrite()) return;
    clearIssues(main);
    const mine = draft;
    const sent = cleanWorkout(draft);
    const body = { ...sent, ...extrasOf() };
    let saved;
    if (asNew || selected === "new") {
      body.id = "";
      if (asNew === true) {
        body.name = (newName || t("workouts.impact.new_name_default", { name: body.name })).trim();
        body.name_pattern = renamePattern(body.name_pattern, body.name);
      }
      saved = await api.post("/api/workouts", body, { expectIssues: true });
    } else {
      saved = await api.put(`/api/workouts/${encodeURIComponent(selected)}`, body, { expectIssues: true });
    }
    const more = draft === mine && settle(sent, cleanWorkout(draft), saved.blocks);
    saidSaved(more, saved.name, t("workouts.builder.saved", { name: saved.name }));
    if (draft !== mine) return;                          // another one was opened meanwhile
    if (saved.id === selected) watch.wrote(saved);
    if (saved.id !== selected) {
      if (more) {
        adopted = selected = drawnFor = shownFor = draft.id = saved.id;
        if (asNew) { draft.name = saved.name; draft.name_pattern = saved.name_pattern || ""; drawForm(); }
        watch.wrote(saved);
      }
      location.hash = `#/workouts/${encodeURIComponent(saved.id)}`;
    } else if (!more) drawnFor = null;
  };

  // ------------------------------------------------------------------ the new workout template (QoL-20)
  const saveTemplate = async () => {
    if (!await mayWrite()) return;
    clearIssues(main);
    const mine = draft;
    const sent = cleanTemplate(draft);
    const res = await api.put(`/api/workout-template/${encodeURIComponent(draft.sport)}`, { ...sent, ...extrasOf() }, { expectIssues: true });
    const more = draft === mine && settle(sent, cleanTemplate(draft), res.template.blocks);
    saidSaved(more, t("workouts.template.title"), t("workouts.template.saved"));
    if (draft !== mine) return;
    watch.wrote({ template: res.template, sport: draft.sport });
    tplInfo = res;
    if (more) return;
    drawnFor = null;
    await drawMain();
  };

  const resetTemplate = async () => {
    if (!await confirmDialog({ titleKey: "workouts.template.reset_title", messageKey: sportUI(draft.sport).words.resetTemplate, confirmKey: "workouts.template.reset", danger: true })) return;
    tplInfo = await api.del(`/api/workout-template/${encodeURIComponent(draft.sport)}`);
    clean();
    drawnFor = null;
    toast(t("workouts.template.reset_done"), { kind: "ok" });
    await drawMain();
  };

  /** "Use as new workout template" on a stored workout: what the builder shows becomes the template (asks first). */
  const useAsTemplate = async () => {
    if (!draft || !await typing().enter(ed) || stopAtRefused(formBox)) return;
    if (!await confirmDialog({ titleKey: "workouts.template.use_title", messageKey: "workouts.template.use_confirm", confirmKey: "workouts.template.use", params: { name: draft.name } })) return;
    const body = { ...cleanTemplate(draft), ...extrasOf() };
    body.name_pattern = patternBase(draft.name_pattern);
    try {
      await api.put(`/api/workout-template/${encodeURIComponent(draft.sport)}`, body, { expectIssues: true });
    } catch (e) {
      if (e.kind === "invalid") { e.handled = true; toast(`${t("workouts.template.use_failed")} ${e.error || ""}`.trim(), { kind: "error" }); return; }
      throw e;
    }
    clean();
    toast(t("workouts.template.use_done"), { kind: "ok" });
    location.hash = "#/workouts/template";
  };

  /** One save at a time: a second click while one runs is the same save. */
  const save = () => {
    if (!saving) saving = saveNow().catch((e) => showRefusal(e, main)).finally(() => { saving = null; bar(); });
    return saving;
  };
  const saveNow = async () => {
    if (!draft || !unsaved()) return;
    const mine = draft;
    // what is typed and not entered yet is part of what is saved; what can't be read stops the save and says so
    if (!await typing().enter(ed) || draft !== mine || stopAtRefused(formBox) || !dirty) return;
    if (selected === "template") return saveTemplate();
    if (!await mayWrite()) return;                         // before the impact, which speaks of what will be saved
    clearIssues(main);
    const body = { ...cleanWorkout(draft), ...extrasOf() };
    const checked = await api.post("/api/preview/workout/check", { ...body, id: draft.id || "wo_draft" }, { expectIssues: true });
    const errors = (checked.issues || []).filter((i) => i.severity === "error");
    if (errors.length) {
      showIssues(main, checked.issues, { summary: true });
      toast(t("workouts.builder.has_errors"), { kind: "error" });
      return;
    }
    if (selected !== "new") {
      let impact = null;
      let wu = null;
      try {
        impact = await api.post("/api/impact", { kind: "workout", id: selected, after: body }, { expectIssues: true });
        wu = await api.get("/api/where-used", { query: { kind: "workout", id: selected } });
      } catch (e) { if (e.kind === "invalid") e.handled = true; else throw e; }
      if (impact && (impact.future_days || inUse(wu))) {
        const { choice, name } = await impactDialog(impact, wu);
        if (choice === "new") return write(true, name);
        if (choice !== "save") return;
      }
    }
    return write(false);
  };

  // ------------------------------------------------------------------ types editor
  const KEYS = /[^a-z0-9]+/g;
  const newTypeKey = (name) => {
    const base = String(name || "type").toLowerCase().replace(KEYS, "_").replace(/^_+|_+$/g, "") || "type";
    let key = base;
    for (let i = 2; (typesDraft || []).some((x) => x.key === key); i++) key = `${base}_${i}`;
    return key;
  };
  const typesBar = () => { typesSave.disabled = !typesDirty; typesDiscard.hidden = !typesDirty; };
  const typesSave = h("button", { type: "button", class: "btn primary", dataset: { action: "save-types" }, onclick: () => saveTypes() }, t("workouts.types.save"));
  const typesDiscard = h("button", { type: "button", class: "btn", dataset: { action: "discard-types" }, onclick: () => { typesDirty = false; typesDraft = null; drawTypes(); } }, t("workouts.builder.discard"));
  const typesChanged = () => { typesDirty = true; typesBar(); };

  const typeCard = (tp) => {
    const nameIn = textInput({ value: tp.name, ariaKey: "workouts.types.name", onInput: (v) => { tp.name = v || ""; typesChanged(); } });
    const colorIn = h("input", { type: "color", value: /^#[0-9a-f]{6}$/i.test(tp.color || "") ? tp.color : "#cccccc", "aria-label": t("workouts.types.color"), class: "color-input",
      oninput: (ev) => { tp.color = ev.target.value.toUpperCase(); typesChanged(); } });
    const zoneIn = selectInput({ ariaKey: "workouts.types.default_zone", allowEmpty: true, emptyLabel: "—", options: zoneOptions(sportOf(tp)), value: tp.default_zone ?? null, onChange: (v) => { tp.default_zone = v; typesChanged(); } });
    const speedIn = selectInput({
      ariaKey: "workouts.types.speed_type", allowEmpty: true, emptyLabel: "—", value: tp.speed_type ?? null,
      options: typesDraft.filter((x) => x.key !== tp.key && x.sport === tp.sport).map((x) => ({ value: x.key, label: x.name })),
      onChange: (v) => { tp.speed_type = v; typesChanged(); },
    });
    const qualityIn = checkbox({ labelKey: "workouts.types.quality", checked: !!tp.quality, onChange: (v) => { tp.quality = v; typesChanged(); } });
    qualityIn.input.dataset.role = "quality";
    const info = sportInfo(tp.sport);
    const kinds = tp.main_kinds || [];
    const kindsBox = h("details", { class: "main-kinds" },
      h("summary", null, t("workouts.types.main_kinds_n", { count: kinds.length })),
      h("p", { class: "small muted" }, t("workouts.types.main_kinds_help")),
      h("div", { class: "kind-checks" }, sportInfo(tp.sport).set_kinds.map((k) => {
        const c = checkbox({ label: enumLabel("set_kind", k), checked: kinds.includes(k), onChange: (v) => {
          const set = new Set(tp.main_kinds || []);
          if (v) set.add(k); else set.delete(k);
          tp.main_kinds = sportInfo(tp.sport).set_kinds.filter((x) => set.has(x));
          if (!tp.main_kinds.length) delete tp.main_kinds;
          kindsBox.querySelector("summary").textContent = t("workouts.types.main_kinds_n", { count: (tp.main_kinds || []).length });
          typesChanged();
        } });
        return c.el;
      })));
    return h("fieldset", { class: "type-card", dataset: { type: tp.key, field: `types.${tp.key}` } },
      h("legend", null, swatch(tp.color), " ", tp.isNew ? null : h("span", { class: "small muted" }, t("workouts.types.key", { key: tp.key }))),
      h("div", { class: "row tight" }, nameIn.el, colorIn),
      h("div", { class: "grid2" },
        hasTargets(info) ? field({ labelKey: "workouts.types.default_zone", control: zoneIn }) : null,
        info.speed_kinds.length ? field({ labelKey: "workouts.types.speed_type", control: speedIn }) : null),
      // (a sport without speed sets has no speed variants to speak of)
      qualityIn.el, h("p", { class: "small muted" }, t(info.speed_kinds.length ? "workouts.types.quality_help" : "workouts.types.quality_help_plain")),
      info.set_kinds.length ? kindsBox : null,
      h("button", { type: "button", class: "btn small danger", dataset: { action: "remove-type" }, onclick: () => { typesDraft = typesDraft.filter((x) => x !== tp); typesChanged(); drawTypes(); } }, t("workouts.types.remove")),
      h("div", { class: "field-issues" }));
  };

  const drawTypes = () => {
    if (!typesDraft) {
      typesFrom = clone(state.ws.types || []);
      typesDraft = [...typeList.map((x) => typesFrom.find((y) => y.key === x.key)), ...typesFrom.filter((x) => !typeList.some((y) => y.key === x.key))]
        .filter(Boolean).map(clone);                       // (the stored ones, in the display order)
      typesWatch.start(typesFrom);
    }
    // the library's sport switch on one sport: that sport's types (a type asked for by the address is shown anyway);
    // the others stay in the draft, and Save writes them all
    const only = sw.value();
    const shownTypes = typesDraft.filter((x) => !only || sportOf(x) === only || x.key === route.query.type);
    const help = h("p", { class: "small muted", dataset: { role: "types-help" } }, t(sharedWords().typesHelp));
    markMultiSport(help);
    render(typesBox,
      h("h2", null, t("workouts.types.title")),
      help, typesWatch.el,
      h("div", { class: "type-grid" }, shownTypes.map(typeCard)),
      h("div", { class: "row" },
        h("button", { type: "button", class: "btn small", dataset: { action: "add-type" }, onclick: () => {
          const name = t("workouts.types.new_name");
          typesDraft.push({ key: newTypeKey(name), isNew: true, name, sport: newSport(), color: "#CCCCCC", quality: false, default_zone: null });
          typesChanged(); drawTypes();
        } }, t("workouts.types.add")),
        typesSave, typesDiscard));
    typesBar();
    if (route.query.type) focusField(typesBox, `types.${route.query.type}`);
  };

  /** After the plan was read again: what is typed in a box meanwhile stays, the box too. */
  const drawTypesAgain = redrawer(typesBox, () => { if (!typesDirty) { typesDraft = typesSaved && clone(typesSaved); typesSaved = null; drawTypes(); } });
  let typesSaved = null;                   // as just written, until the plan is read again
  const typesWatch = storedWatch({ read: () => state.ws.types || [], fields: typeFields, name: () => t("workouts.types.title"), choiceKey: "changed.choice_types" });
  const saveTypes = async () => {
    const answer = await typesWatch.ask();
    if (answer === "theirs") { typesDirty = false; typesDraft = null; drawTypes(); }
    if (answer !== "write") return;
    // a type added here gets its key from the name it ends up with (a saved type keeps its key for good)
    const renamed = {};
    const now = clone(typesWatch.stored());
    const taken = [...new Set([...typesDraft.filter((x) => !x.isNew), ...now].map((x) => x.key))];
    for (const x of typesDraft.filter((y) => y.isNew)) {
      const base = String(x.name || "type").toLowerCase().replace(KEYS, "_").replace(/^_+|_+$/g, "") || "type";
      let key = base;
      for (let i = 2; taken.includes(key); i++) key = `${base}_${i}`;
      taken.push(key);
      renamed[x.key] = key;
    }
    const mine = typesDraft.map(({ isNew, ...x }) => ({ ...x, key: renamed[x.key] || x.key, speed_type: renamed[x.speed_type] || x.speed_type, name: (x.name || "").trim() || x.key }));
    const sent = JSON.stringify(typesDraft);
    const body = same(now, typesFrom) ? mine : mergeTypes(typesFrom, now, mine);
    try {
      const stored = await api.put("/api/types", body, { expectIssues: true });
      typesWatch.wrote(stored);
      typesFrom = clone(stored);
      if (JSON.stringify(typesDraft) === sent) {
        typesDirty = false;
        typesSaved = body;
        drawTypesAgain();
      } else {                                             // typed while the save was on its way: a change of the saved types
        for (const x of typesDraft) {
          if (renamed[x.key]) { x.key = renamed[x.key]; delete x.isNew; }
          if (renamed[x.speed_type]) x.speed_type = renamed[x.speed_type];
        }
        if (body !== mine) { typesDraft = clone(mergeTypes(mine, stored, typesDraft)); drawTypes(); }
      }
      typesBar();
      saidSaved(typesDirty, t("workouts.types.title"), t("workouts.types.saved"));
    } catch (e) {
      if (e.kind === "in_use") {
        e.handled = true;
        const wu = (e.detail || {}).where_used || {};
        const removed = (typeList || []).filter((x) => !body.some((b) => b.key === x.key)).map((x) => x.name).join(", ");
        await openDialog({
          titleKey: "workouts.types.blocked_title",
          body: h("div", { dataset: { role: "blocked" } }, h("p", null, t("workouts.types.blocked", { name: removed })),
            h("ul", { class: "small" }, (wu.workouts || []).map((id) => h("li", null, (workoutById(id) || {}).name || id)))),
          actions: [{ labelKey: "common.close", value: true, kind: "primary" }],
        });
      } else if (e.kind === "invalid") {
        e.handled = true;
        toast(e.error, { kind: "error" });
      } else throw e;
    }
  };

  // ------------------------------------------------------------------ main
  const fetchTemplate = async () => {
    const sp = newSport();
    const shown = sw.value();
    tplInfo = await api.get("/api/workout-template", { query: { sport: sp } });
    if (sw.value() && sw.value() !== shown) return fetchTemplate();       // another sport was picked on the library's switch meanwhile
    return { sp, info: tplInfo };
  };

  /** "New workout": the draft the server builds from the template (else the built-in), with a real type and without
   *  the sets, zones and type that no longer exist (they are named in a toast). */
  const newDraft = ({ sp, info }) => {
    const d = info.draft;
    patternHead = d.name_pattern ?? sportUI(sp).patternHead;
    if ((info.left_out || []).length) toast(t("workouts.template.left_out", { items: info.left_out.map((x) => x.id).join(", ") }), { kind: "warn", timeout: 9000 });
    return {
      id: "", name: "", sport: sp, type: d.type || (typeList.find((tp) => tp.sport === sp) || {}).key || "", name_pattern: patternHead,
      description: d.description || "", fill_min_km: has(d.fill_min_km) ? d.fill_min_km : null, halfway: !!d.halfway, blocks: clone(d.blocks || []), ...keptFields(sp, d),
    };
  };

  /** The template editor's draft: the template as saved (type null = the most used one), no name. */
  const templateDraft = ({ sp, info }) => {
    const d = info.template;
    return {
      id: "", name: "", sport: sp, type: d.type || null, name_pattern: d.name_pattern ?? "",
      description: d.description || "", fill_min_km: has(d.fill_min_km) ? d.fill_min_km : null, halfway: !!d.halfway, blocks: clone(d.blocks || []), ...keptFields(sp, d),
    };
  };

  /** A sport whose lines are typed one after another: a new workout starts at its name, and Enter there goes on to
   * the first line. */
  const startTyping = () => {
    const name = formBox.querySelector("[data-field='name'] input");
    if (!name) return;
    name.addEventListener("keydown", (e) => {
      const box = e.key === "Enter" && formBox.querySelector('[data-add-box=""]');
      if (box) { e.preventDefault(); box.focus(); }
    });
    name.focus();
  };

  /** Another draft takes the place of this one, without what was typed on its lines. */
  const start = (next) => { clean(); draft = next; };
  const drawMain = async () => {
    const isTpl = selected === "template";
    const stored = selected && selected !== "new" && !isTpl ? workoutById(selected) : null;
    if (selected === "new" && drawnFor !== "new") {
      const got = await fetchTemplate();
      asked = null;
      if (selected !== "new") return;
      start(newDraft(got)); typeTouched = false; patternAuto = true; afterChoice = undefined;
    } else if (isTpl && drawnFor !== "template") {
      const got = await fetchTemplate();
      asked = null;
      if (selected !== "template") return;
      start(templateDraft(got)); typeTouched = true; patternAuto = false; afterChoice = undefined;
    } else if (stored && drawnFor !== selected) { start(clone(stored)); typeTouched = true; patternAuto = false; afterChoice = undefined; }
    else if (!stored && selected !== "new" && !isTpl && !(draft && drawnFor === selected && unsaved())) start(null);     // (deleted elsewhere: what was typed stays)
    if (drawnFor !== selected) watch.start(selected === "new" ? null : readStored());
    const fresh = drawnFor !== (draft ? selected : null);
    drawnFor = draft ? selected : null;
    drawList();
    list.select(selected === "new" || isTpl ? null : selected);
    if (!draft) {
      render(main, h("h1", null, t("workouts.library.title")), h("p", { class: "muted" }, t(selected ? "workouts.pick" : "workouts.library.open_hint")));
      render(usedBox); pane.clear();
      return;
    }
    if (fresh) {
      if (shownFor !== drawnFor) openId = null;
      shownFor = drawnFor;
      const today = isoDate(new Date());
      const next = stored ? (state.ws.calendar || []).find((e) => e.workout === stored.id && !e.frozen && e.date >= today && (e.km || e.duration)) : null;
      resetAt(next);
    }
    const tp = draftType();
    const at = document.activeElement;                   // (a save turns its button off, which leaves the focus nowhere)
    const land = toTitle && sportUI(draft.sport).blocks.collapsed && (!at || at === document.body || main.contains(at));
    toTitle = false;
    saveBtn.textContent = t(isTpl ? "workouts.template.save" : "common.save");
    render(main,
      h("div", { class: "row" }, h("h1", null, isTpl ? t("workouts.template.title") : selected === "new" ? t("workouts.builder.new_title") : stored ? stored.name : draft.name, " ",
        isTpl ? h("span", { class: "tag", dataset: { role: "template-state-title" } }, t(tplInfo && !tplInfo.builtin ? "workouts.template.yours" : "workouts.template.builtin")) : null,
        stored && tp ? typeChip({ color: tp.color, text: tp.name }) : null), dirtyTag, h("span", { style: { flex: "1" } }),
      stored ? h("button", { type: "button", class: "btn small", dataset: { action: "use-as-template" }, disabled: state.readOnly, onclick: () => useAsTemplate() }, t("workouts.template.use")) : null,
      stored ? h("button", { type: "button", class: "btn small", dataset: { action: "share" }, onclick: () => openShareDialog({ workouts: [stored.id] }) }, t("share.button")) : null),
      isTpl ? h("p", { class: "small muted", dataset: { role: "template-help" } }, t("workouts.template.help")) : null,
      isTpl && tplInfo && (tplInfo.issues || []).length ? h("div", { dataset: { role: "template-issues" } }, issueList(tplInfo.issues, { compact: true })) : null,
      watch.el, formBox,
      h("div", { class: "row save-row" }, saveBtn, discardBtn,
        isTpl ? h("button", { type: "button", class: "btn", dataset: { action: "reset-template" }, disabled: state.readOnly || !tplInfo || tplInfo.builtin, onclick: () => resetTemplate() }, t("workouts.template.reset")) : null));
    bar();
    drawForm();
    if (land) { const title = main.querySelector("h1"); title.tabIndex = -1; title.focus(); }
    if (fresh && selected === "new" && sportUI(draft.sport).blocks.collapsed) startTyping();
    preview();
    if (stored) showIssues(main, issuesFor("workout", stored.id), { summary: true });
    if (stored) {
      try { render(usedBox, usedList(await api.get("/api/where-used", { query: { kind: "workout", id: stored.id } }))); } catch (e) { e.handled = true; render(usedBox); }
    } else if (isTpl) render(usedBox, h("span", { class: "muted" }, t("workouts.template.used_help")));
    else render(usedBox, h("span", { class: "muted" }, t("where_used.unused")));
    if (route.query.field) focusField(main, route.query.field);
  };

  /** Leaving for another screen (or athlete, or closing) with something unsaved asks first; another workout of this
   *  screen is update()'s own question. */
  let leaving = null;
  const leaveOk = (r) => {
    if ((r && r.view === "workouts") || !(unsaved() || typesDirty)) return true;
    const ask = () => (unsaved() ? discardOk()
      : confirmDialog({ titleKey: "common.confirm", messageKey: "workouts.types.discard_confirm", confirmKey: "workouts.builder.discard" }));
    if (!leaving) leaving = ask().then((ok) => {
      leaving = null;
      if (ok) { clean(); typesDirty = false; drawnFor = null; drawMain(); }
      return ok;
    });
    return leaving;
  };
  /** After the plan was read again; a box in use is left first, and what is typed in it meanwhile stays. */
  const drawAgain = redrawer(main, () => { if (!unsaved()) { drawnFor = null; drawMain(); } });
  const onUnload = (ev) => { if (unsaved() || typesDirty) { ev.preventDefault(); ev.returnValue = ""; } };

  await loadRefs();
  // a workout kept while a set was made comes back as it was, still unsaved
  const held = keptWorkout();
  if (held && held.draft && (!selected || selected === held.selected)) {
    keepWorkout(null);
    ({ selected, draft, typeTouched, patternAuto, patternHead, afterChoice, tplInfo } = held);
    drawnFor = selected;
    dirty = true;
    watch.start(held.from || null);
    history.replaceState(history.state, "", `#/workouts/${encodeURIComponent(selected)}`);
  }
  drawList();
  await drawMain();
  if (held && held.selected === selected) { resetAt(null); preview(); watch.show(unsaved()); }
  drawTypes();
  window.addEventListener("beforeunload", onUnload);
  const offs = [
    on("workspace", async () => {
      await loadRefs();
      drawList();
      noSetGone();
      if (!unsaved()) drawAgain(); else watch.show(true);
      typesSaved = null;
      if (!typesDirty) drawTypesAgain(); else typesWatch.show(true);
    }),
    on("sport-data", (k) => { if (draft && draft.sport === k) { for (const b of walk(draft.blocks)) refreshSummary(b); preview(); } }),
    on("issues", () => { const w = workoutById(selected); if (w && !unsaved()) showIssues(main, issuesFor("workout", w.id), { summary: true }); }),
  ];
  return {
    async update(r) {
      const next = r.id || null;
      if (adopted && next === adopted) { adopted = null; route = r; return; }
      adopted = null;
      // the same one again (a leave answered "stay", a link to one of its fields): the draft stays as typed
      if (next === selected && unsaved()) { route = r; if (r.query.field) focusField(main, r.query.field); return; }
      if (unsaved() && next !== selected) {
        const ok = await discardOk();
        if (!ok) { list.select(selected === "new" || selected === "template" ? null : selected); location.hash = selected ? `#/workouts/${encodeURIComponent(selected)}` : "#/workouts"; return; }
        clean();
      }
      route = r; selected = next; drawnFor = null;
      drawMain();
      if (!typesDirty) drawTypes();
    },
    unsaved: () => unsaved() || typesDirty,
    beforeLeave: leaveOk,
    unmount() { window.removeEventListener("beforeunload", onUnload); offs.forEach((off) => off()); },
  };
}
