// Plans (WP10): the plan library (sport, length, anchor, final race, description, where applied; new, from the
// calendar, duplicate, archive / restore, delete) and the plan builder: a weeks × days grid (weeks are always Mon-Sun),
// each cell a day in the calendar's own format, edited with the calendar's day editor (day-editor.js with a plan
// host). Races (final, tune-up), copy / paste and drag of cells and weeks, insert / delete weeks, week labels and
// phases. A cell may hold several days (doubles, WP10c D-W188), stacked and ordered by slot (AM, any, PM, D-W190):
// a click selects one of them, "+ Add day" adds another, paste and drop add beside what is there. Edits go into a
// draft ("Unsaved changes"): Save writes it as one undoable change (PUT /api/plans/{id}), Discard changes drops it, and
// leaving the plan with unsaved changes asks first (D-W173 amended, D-W194). Saving a plan never changes a calendar by
// itself: where the plan is applied with future days, a bar under the toolbar offers "Update the calendar…" after a
// Save, with a preview first (D-W185); "Apply to calendar…" applies the saved plan anew.
// Cell names come from the engine (GET /api/plans/{id}/resolved, D-W174); the browser computes no workout. WP17: with two
// or more sports the library follows a sport switch (a plan counts for every sport its days hold), each day has its
// sport's mark and the week column has one line per sport. WP17 M8 (user-guide.md#multisport-and-race-day): the legs of
// a multisport session are one block of their cell (chips joined by arrows): selected, dragged, copied and deleted as
// one; the day editor joins, orders and separates them in the draft.

import { h, render, once } from "../components/dom.js";
import { t, enumLabel, fmtKm, fmtDate, fmtDuration, fmtNumber } from "../i18n.js";
import * as api from "../api.js";
import { state, on, loadWorkspace, planById, workoutById, typeColor, issuesFor, cachedGet, defaultSport, enabledSports, multiSport, sportOf, sportInfo } from "../state.js";
import { libraryList } from "../components/library-list.js";
import { typeChip } from "../components/chips.js";
import { textInput, textArea, selectInput, checkbox } from "../components/inputs.js";
import { field, showIssues, clearIssues, focusField } from "../components/fields.js";
import { openDialog, confirmDialog, unsavedIn, toast } from "../components/dialog.js";
import { openDayEditor, shortName, slotTag, slotRank } from "./day-editor.js";
import { openShareDialog } from "./share-export.js";
import { openImportDialog } from "./share-import.js";
import { WEEKDAYS, finalRace, planDayLabel, openApplyDialog, openFromCalendarDialog, openNewPlanDialog, openSaveBackDialog, openUpdateFromPlanDialog } from "./plan-actions.js";
import { copyPlanButton } from "./copy-plan.js";                  // Tier B: QoL-12
import { sizeText, sizeCell, chipName, totalsInKm, totalsInOwnUnit, timedAlone, timeAndKm, hmmSeconds } from "../sports/index.js";
import { sportSwitch, sportMark, sportName } from "./sports-common.js";
import { grouped, canBeLeg, deleteQuestion, legsOn } from "./legs.js";
import { openRaceDay } from "./race-day.js";
import { storedWatch } from "./changed-elsewhere.js";

const clone = (x) => JSON.parse(JSON.stringify(x));
/** A plan (or a day) as text for comparing: keys in one order, empty (null) keys left out, week labels as long as the
 * plan. So a day whose keys were written in another order, or a plan stored without its week labels, isn't "changed". */
const canon = (x) => {
  const c = x ? clone(x) : x;
  if (c && typeof c.weeks === "number" && Array.isArray(c.days)) pad(c);
  return JSON.stringify(c, (k, v) => (v && typeof v === "object" && !Array.isArray(v)
    ? Object.fromEntries(Object.keys(v).sort().filter((key) => v[key] !== null && v[key] !== undefined).map((key) => [key, v[key]])) : v));
};
/** What a plan holds, a line each, for the question when it was changed elsewhere (changed-elsewhere.js). */
function planFields(plan) {
  const p = clone(plan);
  pad(p);
  const { id, name, sport, anchor, phase, notes, draft, archived, weeks, days, week_labels: labels, week_phases: phases, week_notes: weekNotes, ...rest } = p;
  const yes = (v) => t(v ? "common.yes" : "common.no");
  const out = [
    { key: "name", label: t("plans.builder.name"), value: name, text: name },
    { key: "anchor", label: t("plans.builder.anchor"), value: anchor, text: enumLabel("anchor_short", anchor) },
    { key: "phase", label: t("plans.builder.phase"), value: phase, text: phase },
    { key: "notes", label: t("plans.builder.description"), value: notes, text: notes },
    { key: "draft", label: t("plans.draft"), value: !!draft, text: yes(draft) },
    { key: "archived", label: t("plans.archived"), value: !!archived, text: yes(archived) },
    { key: "weeks", label: t("plans.library.length"), value: weeks, text: t("plans.weeks_short", { count: weeks }) },
  ];
  for (const d of days || []) out.push({ key: `day_${d.id}`, label: planDayLabel(d.week, d.weekday), value: d, text: [(workoutById(d.workout) || {}).name || d.workout, sizeText(d)].filter(Boolean).join(" · ") });
  for (let i = 0; i < weeks; i++) {
    const own = [labels[i], (phases || [])[i], (weekNotes || [])[i]];
    if (own.some(Boolean)) out.push({ key: `week_${i + 1}`, label: t("changed.week", { n: i + 1 }), value: own, text: own.filter(Boolean).join(" · ") });
  }
  if (Object.keys(rest).length) out.push({ key: "rest", label: t("changed.other"), value: rest });
  return out;
}
const undoToast = (message) => toast(message, { kind: "ok", action: { labelKey: "undo.undo", onClick: () => window.alex && window.alex.undo() } });
const isTyping = (el) => !!el && (el.isContentEditable || ["INPUT", "TEXTAREA", "SELECT"].includes(el.tagName));
const DAY_FIELDS = ["workout", "km", "duration", "overrides", "removed", "added", "local_blocks", "strength", "note", "halfway", "race", "slot"];

/** The sport of a plan's day: its workout's, else the one it names, else the plan's. */
const daySport = (p, d) => { const w = workoutById(d.workout); return w ? sportOf(w) : (d.sport || sportOf(p)); };
/** The sports a plan holds, its own first, in the profile's order after that. */
function planSports(p) {
  const held = new Set([sportOf(p), ...(p.days || []).map((d) => daySport(p, d))]);
  return [...held].sort((a, b) => (a === sportOf(p) ? -1 : b === sportOf(p) ? 1 : enabledSports().indexOf(a) - enabledSports().indexOf(b)));
}

// ----------------------------------------------------------------------------- pure edits of a plan (no rules)
/** Week labels / phases as arrays as long as the plan. */
function pad(p) {
  p.week_labels = Array.from({ length: p.weeks }, (_, i) => (p.week_labels || [])[i] ?? null);
  if (p.week_phases) p.week_phases = Array.from({ length: p.weeks }, (_, i) => p.week_phases[i] ?? null);
  if (p.week_notes) p.week_notes = Array.from({ length: p.weeks }, (_, i) => p.week_notes[i] ?? null);      // QoL-19
}
/** Insert an empty week so that it becomes week `at` (1-based); the days from that week on move one week later. */
export function insertWeek(p, at) {
  pad(p);
  for (const d of p.days) if (d.week >= at) d.week += 1;
  p.weeks += 1;
  p.week_labels.splice(at - 1, 0, null);
  if (p.week_phases) p.week_phases.splice(at - 1, 0, null);
  if (p.week_notes) p.week_notes.splice(at - 1, 0, null);
}
/** Delete week `w` and its days; the later weeks move one week earlier. */
export function deleteWeek(p, w) {
  pad(p);
  p.days = p.days.filter((d) => d.week !== w);
  for (const d of p.days) if (d.week > w) d.week -= 1;
  p.weeks -= 1;
  p.week_labels.splice(w - 1, 1);
  if (p.week_phases) p.week_phases.splice(w - 1, 1);
  if (p.week_notes) { p.week_notes.splice(w - 1, 1); if (p.week_notes.every((x) => !x)) p.week_notes = null; }
}
/** A copy of a day for pasting: a new id from the server, never a second final race (D-W177). */
function copyOf(d, week, weekday) {
  const c = clone(d);
  c.id = ""; c.week = week; c.weekday = weekday;
  if (c.race === "final") delete c.race;
  return c;
}
const ALPHABET = "0123456789abcdefghijklmnopqrstuvwxyz";
/** A new plan-day id for the draft (`pd_` + 8 base-36, like the server's, D-W67): unique within the plan. */
function newDayId(p) {
  const used = new Set((p.days || []).map((d) => d.id));
  let id;
  do { id = `pd_${Array.from({ length: 8 }, () => ALPHABET[Math.floor(Math.random() * 36)]).join("")}`; } while (used.has(id));
  return id;
}
const newLegsId = () => `ms_${Array.from({ length: 8 }, () => ALPHABET[Math.floor(Math.random() * 36)]).join("")}`;
/** Copies of days: the ones that were joined are joined again, under an id of their own. */
function rejoin(copies) {
  const ids = new Map();
  for (const c of copies) if (c.multi) { if (!ids.has(c.multi.id)) ids.set(c.multi.id, newLegsId()); c.multi = { ...c.multi, id: ids.get(c.multi.id) }; }
  return copies;
}
/** What belongs to the whole of a multisport session: on its first leg only. */
const WHOLE_KEYS = ["name", "transitions", "send_rest", "race"];
/** Keep the legs true after an edit, as the server does (multisport.settle): numbered 1 to n, the whole's keys and the
 *  race flag on the first, no transition after the last, and one leg alone is a plain day. `before`: the draft before. */
function tidyLegs(p, before) {
  const groups = new Map();
  for (const d of p.days) if (d.multi) groups.set(d.multi.id, [...(groups.get(d.multi.id) || []), d]);
  for (const [id, legs] of groups) {
    legs.sort((a, b) => a.multi.leg - b.multi.leg);
    const head = legs.find((d) => d.multi.leg === 1) || (before.days || []).find((d) => d.multi && d.multi.id === id && d.multi.leg === 1) || legs[0];
    const whole = Object.fromEntries(WHOLE_KEYS.filter((k) => head.multi[k] !== undefined && head.multi[k] !== null).map((k) => [k, head.multi[k]]));
    const race = head.race || (legs.find((d) => d.race) || {}).race;
    if (legs.length < 2) { delete legs[0].multi; if (race) legs[0].race = race; continue; }
    legs.forEach((d, i) => {
      const { gap, time, km } = d.multi;
      d.multi = { id, leg: i + 1, ...(gap && i < legs.length - 1 ? { gap } : {}), ...(time ? { time } : {}), ...(km ? { km } : {}), ...(i ? {} : whole) };
      if (i) delete d.race; else if (race) d.race = race;
    });
  }
}
/** The day's fields as the plan stores them: what is empty is left out. */
const withoutEmpty = (fields) => Object.fromEntries(Object.entries(fields).filter(([, v]) => v !== null && v !== undefined
  && !(Array.isArray(v) && !v.length) && !(typeof v === "object" && !Array.isArray(v) && !Object.keys(v).length)));
/** A day of another sport than its plan says so; one that named the plan's own keeps naming it. */
const sportKey = (p, sport, prev) => (sport && (sport !== p.sport || (prev && prev.sport === p.sport)) ? { sport } : {});
/** Every day of the draft has an id, none twice (a copy starts without one). */
function giveIds(p) {
  const seen = new Set();
  for (const d of p.days || []) {
    if (!d.id || seen.has(d.id)) d.id = newDayId(p);
    seen.add(d.id);
  }
}
/** The anchor follows the final race: the first final race makes the plan race-anchored, removing it start-anchored. */
function fixAnchor(p, hadFinal) {
  const has = !!finalRace(p);
  if (has && !hadFinal) p.anchor = "race";
  if (!has && p.anchor === "race") p.anchor = "start";
}

export async function mount(el, route) {
  let selected = route.id || null;
  let showArchived = !!(planById(selected) || {}).archived;
  let current = null;                     // the selected plan: the draft the builder edits (WP10c)
  let saved = null;                       // the selected plan as the server last answered it
  let names = new Map();                  // day id -> {name, type, error}
  let applied = [];                       // InstanceRows of the selected plan
  let focus = { week: 1, weekday: "Mon", header: false, day: null };   // day: the selected day of a cell
  let clipboard = null;                   // {kind: "day", day} | {kind: "week", days}
  let pending = 0;
  let saving = false;                     // a Save is on its way (no second one)
  let hist = [];                          // the draft's earlier states: Undo steps back through the unsaved edits
  let redoStack = [];
  // the stored plan changed (elsewhere, an undo) while the draft had edits: said above the draft, asked at Save
  const watch = storedWatch({ read: () => planById(selected), fields: (p) => planFields(p), name: () => current.name });
  let leaving = null;                     // the "discard your changes?" prompt that is open (asked once)
  let focusedField = null;                // the route's ?field= already focused (finding 14)

  // ------------------------------------------------------------------ library
  const list = libraryList({ titleKey: "plans.library.title", dragKind: "plan", onSelect: (id) => { location.hash = `#/plans/${encodeURIComponent(id)}`; } });
  const archivedIn = checkbox({ labelKey: "plans.library.show_archived", checked: showArchived, onChange: (v) => { showArchived = v; drawList(); } });
  const btn = (key, action, fn, kind) => h("button", { type: "button", class: ["btn", "small", kind], dataset: { action }, onclick: fn }, t(key));
  const btnNew = btn("plans.library.new", "new", () => newPlan(), "primary");
  const btnFrom = btn("plans.library.from_calendar", "from-calendar", () => openFromCalendarDialog());
  const btnDup = btn("common.duplicate", "duplicate", once(() => duplicate()));
  const btnArchive = btn("plans.library.archive", "archive", once(() => archive()));
  const btnDel = btn("common.delete", "delete", () => remove(), "danger");
  const btnImport = btn("share.import_button", "import-share", () => openImportDialog());
  btnImport.disabled = state.readOnly;
  const copyBtn = copyPlanButton();
  const main = h("section", { class: "panel plan-builder" });
  const sw = sportSwitch({ screen: "plans", onChange: () => drawList() });
  render(el, h("div", { class: "page" },
    h("aside", { class: "panel" }, h("h2", null, t("plans.library.title")), sw.el, list.el, archivedIn.el,
      h("div", { class: "row lib-actions" }, btnNew, btnFrom, btnDup, btnArchive, btnDel), h("div", { class: "row lib-import" }, btnImport, copyBtn)),
    main));

  const appliedCount = (rows, id) => rows.filter((r) => r.instance.plan === id && !r.instance.removed).length;
  const drawList = async () => {
    let rows = [];
    try { rows = await cachedGet("/api/calendar/instances"); } catch (e) { e.handled = true; }
    sw.refresh();
    const only = sw.value();
    const plans = (state.ws.plans || []).filter((p) => (!!p.archived === showArchived || p.id === selected) && (!only || p.id === selected || planSports(p).includes(only)));
    list.setItems(plans.map((p) => {
      const fr = finalRace(p);
      const n = appliedCount(rows, p.id);
      return {
        id: p.id, name: p.name, tag: t("plans.weeks_short", { count: p.weeks }),
        badge: p.archived ? t("plans.archived") : p.draft ? t("plans.draft") : null,
        sub: [multiSport() ? planSports(p).map(sportName).join(" + ") : enumLabel("sport", p.sport), enumLabel("anchor_short", p.anchor), fr ? t("plans.library.final_short", { week: fr.week }) : null,
          n ? t("plans.library.applied_n", { count: n }) : null].filter(Boolean).join(" · "),
      };
    }));
    list.select(selected);
    const p = planById(selected);
    btnDup.disabled = !p; btnDel.disabled = !p || state.readOnly; btnArchive.disabled = !p || state.readOnly;
    btnArchive.textContent = t(p && p.archived ? "plans.library.unarchive" : "plans.library.archive");
    btnNew.disabled = state.readOnly; btnFrom.disabled = state.readOnly;
    btnImport.disabled = state.readOnly; copyBtn.disabled = state.readOnly;     // fix pack 2 m19: after mount too
  };

  const newPlan = async () => {
    const made = await openNewPlanDialog(sw.value() || defaultSport());
    if (made) location.hash = `#/plans/${encodeURIComponent(made.id)}`;
  };
  /** Library actions work on the saved plan: with unsaved changes they say so and do nothing. */
  const needsSaved = () => {
    if (!isDirty()) return false;
    toast(t("plans.builder.save_or_discard_first"), { kind: "warn" });
    return true;
  };
  const duplicate = async () => {
    const p = planById(selected);
    if (!p || needsSaved()) return;
    const copy = clone(p);
    copy.id = ""; copy.name = t("plans.duplicate_name", { name: p.name }); delete copy.archived;
    const made = await api.post("/api/plans", copy);
    undoToast(t("plans.duplicated", { name: made.name }));
    location.hash = `#/plans/${encodeURIComponent(made.id)}`;
  };
  const archive = async () => {
    const p = planById(selected);
    if (!p || needsSaved()) return;
    await api.post(`/api/plans/${encodeURIComponent(p.id)}/${p.archived ? "unarchive" : "archive"}`);
    undoToast(t(p.archived ? "plans.unarchived" : "plans.archived_done", { name: p.name }));
  };
  const remove = async () => {
    const p = planById(selected);
    if (!p) return;
    if (!(await confirmDialog({ titleKey: "plans.delete.title", messageKey: "plans.delete.confirm", params: { name: p.name }, confirmKey: "common.delete", danger: true }))) return;
    try {
      await api.del(`/api/plans/${encodeURIComponent(p.id)}`);
      current = null; saved = null; hist = []; redoStack = []; watch.start(null);     // its draft goes with it: no "discard?" prompt
      undoToast(t("plans.deleted", { name: p.name }));
      location.hash = "#/plans";
    } catch (e) {
      if (e.kind !== "in_use" && e.kind !== "conflict") throw e;       // (something changed elsewhere: the shell says so)
      e.handled = true;
      const v = await openDialog({ titleKey: "plans.delete.blocked_title", body: h("p", { dataset: { role: "blocked" } }, t("plans.delete.blocked", { name: p.name })),
        actions: [{ labelKey: "common.cancel", value: null }, { labelKey: "plans.library.archive", value: "archive", kind: "primary" }] });
      if (v === "archive" && !p.archived) { await api.post(`/api/plans/${encodeURIComponent(p.id)}/archive`); undoToast(t("plans.archived_done", { name: p.name })); }
    }
  };

  // ------------------------------------------------------------------ the draft: Save (one undoable change) / Discard
  // D-W173 amended by WP10c (D-W194): grid edits go into a draft ("Unsaved changes"); Save writes it with one PUT (one
  // undoable change), Discard changes goes back to the saved plan; leaving the plan with unsaved changes asks. The day
  // editor keeps its own Save, which writes into the draft.
  const issuesBox = h("div");
  const isDirty = () => !!(current && saved && canon(current) !== canon(saved));
  const syncUndo = () => { if (window.alex && window.alex.refreshUndo) window.alex.refreshUndo(); };
  const forget = () => { hist = []; redoStack = []; watch.start(saved); syncUndo(); };
  /** Apply `mutate(plan)` to the draft (nothing is written until Save); false from `mutate` = no change. */
  const edit = (mutate, o = {}) => {
    if (!current) return null;
    const next = clone(current);
    const hadFinal = !!finalRace(next);
    if (mutate(next) === false) return null;
    tidyLegs(next, current);
    fixAnchor(next, hadFinal);
    pad(next);
    giveIds(next);
    hist.push(current);
    if (hist.length > 100) hist.shift();
    redoStack = [];
    current = next;
    drawMain();
    syncUndo();
    if (o.toast) toast(o.toast, { kind: "info", timeout: 2500 });
    return current;
  };
  /** Save the draft: one PUT, one undoable change. Removing the final race of a plan applied from a race date asks
   * first (D-W177, at the moment it is written). Returns true when saved (or nothing to save). */
  const save = async (o = {}) => {
    if (!current || !isDirty()) return true;
    if (saving) return false;
    saving = true;
    try { return await saveNow(o); } finally { saving = false; }
  };
  const saveNow = async (o) => {
    const live = applied.filter((r) => !r.instance.removed && r.instance.anchor === "race");
    const lostFinal = !!finalRace(saved) && !finalRace(current) && live.length > 0;
    if (lostFinal && !(await confirmDialog({ titleKey: "plans.builder.final_removed_title", messageKey: "plans.builder.final_removed_confirm",
      params: { count: live.length }, confirmKey: "plans.builder.final_removed_ok" }))) return false;
    // the plan changed underneath (another window, an undo of a saved change): Save would write the draft over it
    const answer = await watch.ask();
    if (answer === "theirs") { takeStored(); return false; }
    if (answer !== "write" && answer !== "new") return false;
    pending += 1;
    try {
      clearIssues(main);
      const body = clone(current);
      const stored = planById(body.id);                // archived is not the draft's to change (Archive / Restore)
      if (stored && stored.archived) body.archived = stored.archived; else delete body.archived;
      const sent = canon(current);
      if (answer === "new") {                          // deleted elsewhere: a new plan of the same content
        const made = await api.post("/api/plans", { ...body, id: "" }, { expectIssues: true });
        current = null; saved = null; watch.start(null); hist = []; redoStack = []; syncUndo();
        if (!o.quiet) undoToast(t("plans.builder.saved", { name: made.name }));
        location.hash = `#/plans/${encodeURIComponent(made.id)}`;
        return false;                                  // (another plan is on screen: nothing goes on with this one)
      }
      const out = await api.put(`/api/plans/${encodeURIComponent(body.id)}`, body, { expectIssues: true });
      saved = clone(out);
      watch.wrote(out);
      // an edit made while the Save was on its way stays in the draft (still "Unsaved changes")
      if (current && canon(current) === sent) { current = clone(out); hist = []; redoStack = []; }
      syncUndo();
      drawMain();
      loadNames();
      loadApplied();
      if (lostFinal) undoToast(t("plans.builder.final_removed_done"));
      else if (!o.quiet) undoToast(t("plans.builder.saved", { name: out.name }));
      return true;
    } catch (e) {
      if (e.issues && e.issues.length) { e.handled = true; drawMain(); showIssues(main, e.issues, { summary: true }); return false; }
      if (e instanceof api.ApiError) { drawMain(); return false; }      // stale, locked…: the app shell says so
      throw e;
    } finally { pending -= 1; }
  };
  /** The stored plan in place of the draft (none left: it was deleted elsewhere). */
  const takeStored = () => {
    const stored = planById(selected);
    current = stored ? clone(stored) : null;
    saved = stored ? clone(stored) : null;
    forget();
    clearIssues(main);
    drawMain();
    loadNames();
    loadApplied();
  };
  const discard = () => {
    if (saved && !planById(selected)) { takeStored(); return; }
    if (!saved) return;
    current = clone(saved);
    forget();
    clearIssues(main);
    drawMain();
    toast(t("plans.builder.discarded"), { kind: "info", timeout: 2500 });
  };
  /** Leaving the plan (another plan, another screen, closing the tab) with unsaved changes asks first. */
  const okToLeave = () => {
    if (!isDirty()) return Promise.resolve(true);
    if (!leaving) {                                    // one prompt, however many navigations ask while it is open
      leaving = confirmDialog({ titleKey: "common.confirm", messageKey: "plans.builder.discard_confirm", confirmKey: "plans.builder.discard" })
        .then((ok) => {
          leaving = null;
          if (ok) { current = saved ? clone(saved) : null; forget(); drawMain(); }
          return ok;
        });
    }
    return leaving;
  };
  /** Text typed in a details field counts once the field is left: leave it, so the draft has it. */
  const commitTyping = () => { const a = document.activeElement; if (a && detailsBox.contains(a) && a.blur) a.blur(); };
  const onUnload = (ev) => { commitTyping(); if (isDirty()) { ev.preventDefault(); ev.returnValue = ""; } };
  /** Undo / Redo on the draft's own edits (the app's Undo button and Ctrl+Z come here first). */
  const stepDraft = (from, to, key) => {
    if (!current || !from.length) return false;
    to.push(current);
    current = from.pop();
    drawMain();
    toast(t(key), { kind: "info", timeout: 2000 });
    return true;
  };
  window.addEventListener("beforeunload", onUnload);
  // the engine's time of what a day holds, so that a day moved, copied or just edited still counts in its week
  const estimates = new Map();               // holds(day) -> seconds; 0 while asked or when it can't be built
  const holds = (d) => canon([d.workout, d.km ?? null, d.duration || null, d.overrides || {}, d.removed || [], d.added || [], d.local_blocks || null]);
  const estimate = (d) => {
    const key = holds(d);
    if (!estimates.has(key)) {
      estimates.set(key, 0);
      api.post("/api/preview/workout", { workout: d.workout, km: d.km ?? undefined, duration: d.duration || undefined, overrides: d.overrides || {},
        removed: d.removed || [], added: d.added || [], local_blocks: d.local_blocks || null }, { expectIssues: true })
        .then((r) => { estimates.set(key, r.est_duration_sec || 0); drawGrid(); })
        .catch((e) => { e.handled = true; });
    }
    return estimates.get(key);
  };
  const loadNames = async () => {
    if (!current) return;
    const id = current.id;
    try {
      const rows = await api.get(`/api/plans/${encodeURIComponent(id)}/resolved`);
      if (!current || current.id !== id) return;
      names = new Map(rows.map((r) => [r.day, r]));
      for (const d of (saved && saved.days) || []) { const r = names.get(d.id); if (r && r.duration_s) estimates.set(holds(d), r.duration_s); }
      drawGrid();
    } catch (e) { e.handled = true; }
  };
  /** A day whose draft differs from the saved plan (its engine name comes after Save). */
  const unsavedDay = (d) => {
    const s = saved && (saved.days || []).find((x) => x.id === d.id);
    return !s || canon(s) !== canon(d);
  };

  // ------------------------------------------------------------------ the day editor on a plan day (host)
  /** What one cell holds, in its order (AM, any time, PM, then the plan's order, D-W190): each day, or the legs of a
   *  multisport session together. */
  const cellItems = (w, wd) => {
    const all = (current.days || []).filter((d) => d.week === w && d.weekday === wd);
    return grouped(all.map((d, i) => [d, i]).sort((a, b) => slotRank(a[0].slot) - slotRank(b[0].slot) || a[1] - b[1]).map(([d]) => d),
      (d) => d.slot || "");
  };
  const cellDays = (w, wd) => cellItems(w, wd).flat();
  /** The day with the others it is joined with, in their order ([day] for a plain one). */
  const legsAround = (d) => cellItems(d.week, d.weekday).find((item) => item.some((x) => x.id === d.id)) || [d];
  /** Edit day `dayId` of a cell (null: a new day in that cell; undefined: the selected one). */
  const editDay = (w, wd, dayId, then) => {
    if (!current || state.readOnly) return;
    const days = cellDays(w, wd);
    const day = dayId === null ? null : (days.find((d) => d.id === (dayId === undefined ? focus.day : dayId)) || (dayId === undefined ? days[0] : null) || null);
    let id = day ? day.id : null;                          // a new day's once it is in the plan: a second save is of the same day
    const host = {
      title: `${current.name}: ${t("plans.builder.day_title", { week: w, weekday: enumLabel("weekday", wd) })}`,
      context: t("plans.builder.day_context"),
      addAnother: true,
      persist: async (fields) => {
        const { sport, ...own } = fields;
        const clean = withoutEmpty(own);
        let gone = !current;                                   // (the whole plan)
        edit((p) => {
          if (fields.race === "final") for (const d of p.days) if (d.race === "final" && d.id !== id) delete d.race;
          if (id) {
            const i = p.days.findIndex((d) => d.id === id);
            if (i < 0) { gone = true; return false; }
            const prev = p.days[i];
            // the legs of a multisport session stay joined, and share their time of day
            if (prev.multi) for (const d of p.days) if (d.multi && d.multi.id === prev.multi.id) { if (clean.slot) d.slot = clean.slot; else delete d.slot; }
            p.days[i] = { id, week: w, weekday: wd, ...sportKey(p, sport, prev), ...clean, ...(prev.multi ? { multi: prev.multi } : {}) };
          } else {
            id = newDayId(p);
            p.days.push({ id, week: w, weekday: wd, ...sportKey(p, sport, null), ...clean });
          }
          return true;
        });
        // the day was deleted in the meantime (an undo, a discard): say so in the editor, nothing is written
        if (gone) throw { issues: [{ severity: "error", where: { kind: "plan", id: selected, field: "" }, message: t("plans.builder.day_gone") }] };
        focus = { week: w, weekday: wd, header: false, day: id };
        return (current.days || []).find((d) => d.id === id) || null;
      },
      /** The day was deleted elsewhere: the next persist adds it as a new one. */
      renew: () => { id = null; },
      // WP17 M8: the legs around a plan day, joined and separated in the draft (the same names as views/legs.js
      // calendarLegs, which writes the calendar; each change here is one step of the draft's Undo)
      legs: {
        find: (dayId2) => ((current && current.days) || []).find((d) => d.id === dayId2),
        legs: (d) => { const item = legsAround((current.days || []).find((x) => x.id === d.id) || d); return item.length > 1 ? item : []; },
        others: (d) => cellItems(w, wd).filter((item) => !item.some((x) => x.id === d.id) && (item[0].slot || null) === (d.slot || null)
          && item.every((x) => canBeLeg(daySport(current, x))) && !(d.multi && item[0].multi)),
        write: async (spec, whole = {}) => {
          const made = [];
          edit((p) => {
            const byId = (x) => p.days.find((d) => d.id === x);
            const was = spec.map((s2) => s2.id && byId(s2.id)).filter(Boolean);
            const joined = was.find((d) => d.multi);
            const mid = joined ? joined.multi.id : newLegsId();
            const head = p.days.find((d) => d.multi && d.multi.id === mid && d.multi.leg === 1);
            const keys = { ...(head ? head.multi : {}), ...whole };
            // the open leg's own form says the time of day of all, and the race when it is the first
            const open = spec.find((s2) => s2.fields);
            const race = open && open === spec[0] ? open.fields.race : (head && head.race) || (was.find((d) => d.race) || {}).race;
            const slot = open ? open.fields.slot : (was[0] || {}).slot;
            for (const s2 of spec) {
              let d = s2.id && byId(s2.id);
              if (s2.id && !d) return false;
              if (s2.fields) {
                const { sport, ...own } = s2.fields;
                const next = { id: d ? d.id : newDayId(p), week: w, weekday: wd, ...sportKey(p, sport, d), ...withoutEmpty(own), ...(d && d.multi ? { multi: d.multi } : {}) };
                if (next.race === "final") for (const x of p.days) if (x.race === "final" && x.id !== next.id) delete x.race;
                if (d) p.days[p.days.indexOf(d)] = next; else { p.days.push(next); id = next.id; }
                d = next;
              }
              made.push({ d, gap: "gap" in s2 ? s2.gap : d.multi && d.multi.gap });
            }
            for (const d of p.days) if (d.multi && d.multi.id === mid && !made.some((m) => m.d === d)) delete d.multi;
            made.forEach(({ d, gap }, i) => {
              const old = d.multi || {};
              d.multi = { id: mid, leg: i + 1, ...(gap ? { gap } : {}), ...(old.time ? { time: old.time } : {}), ...(old.km ? { km: old.km } : {}),
                ...(i ? {} : Object.fromEntries(Object.entries({ name: keys.name, transitions: keys.transitions === false ? false : undefined,
                  send_rest: keys.send_rest || undefined, race: keys.race }).filter(([, v]) => v !== undefined && v !== null))) };
              if (slot) d.slot = slot; else delete d.slot;
              if (!i && race) d.race = race; else delete d.race;
            });
            return true;
          });
          focus = { week: w, weekday: wd, header: false, day: made[0] ? made[0].d.id : focus.day };
          drawGrid();
          return spec.map((_, i) => made[i] && (current.days || []).find((d) => d.id === made[i].d.id)).filter(Boolean);
        },
        separate: async (d) => {
          const ids = new Set(legsAround(d).map((x) => x.id));
          edit((p) => { for (const x of p.days) if (ids.has(x.id)) delete x.multi; });
        },
        removeAll: async (d) => {
          const ids = new Set(legsAround(d).map((x) => x.id));
          edit((p) => { p.days = p.days.filter((x) => !ids.has(x.id)); });
        },
        reload: async () => {},
        /** The whole's time as the engine told it for the saved plan; 0 while something of it isn't saved. */
        total: (legs) => { const r = names.get(legs[0].id); return r && r.multi && !legs.some(unsavedDay) ? r.multi.seconds : 0; },
        planOnly: (d) => !!(names.get(d.id) || {}).plan_only,
      },
      saveAs: async (savedDay, name) => {
        // the endpoint works on the saved plan: the draft is saved first (it holds this day)
        const wasDirty = isDirty();
        if (!(await save({ quiet: true }))) throw { issues: [{ severity: "error", where: { kind: "plan", id: selected, field: "" }, message: t("plans.builder.save_first") }] };
        if (wasDirty) toast(t("plans.builder.saved_for_workout"), { kind: "info", timeout: 3000 });
        const res = await api.post(`/api/plans/${encodeURIComponent(current.id)}/save-day-as-workout`, { day: savedDay.id, name, relink: true }, { expectIssues: true });
        if (res.plan) { saved = clone(res.plan); current = clone(res.plan); watch.wrote(res.plan); drawMain(); loadNames(); }
        return { workout: res.workout, day: res.plan ? res.plan.days.find((d) => d.id === savedDay.id) : savedDay };
      },
      remove: async () => { edit((p) => { p.days = p.days.filter((d) => d.id !== id); }); return true; },
    };
    const dlg = openDayEditor({ entry: day, sport: current.sport, host, ...(then ? { then } : {}) });
    const leave = () => { if (!unsavedIn(dlg.dialog)) dlg.close(null); };         // (else the router asks first)
    window.addEventListener("hashchange", leave);
    dlg.then((res) => {
      window.removeEventListener("hashchange", leave);
      if (res && res.add) { editDay(w, wd, null); return; }                 // "+ Add day to this cell" (a double)
      if (res && res.open) { editDay(w, wd, res.open); return; }            // another leg
      if (res && res.then) { editDay(w, wd, null, res.then); return; }      // "+ Then…": the next leg
      focusCell();
    });
  };

  // ------------------------------------------------------------------ cell and week actions
  const selDay = () => {
    if (!current || focus.header) return null;
    const days = cellDays(focus.week, focus.weekday);
    return days.find((d) => d.id === focus.day) || days[0] || null;
  };
  const copyDay = () => { const d = selDay(); if (d) { clipboard = { kind: "day", days: legsAround(d).map(clone) }; toast(t("plans.builder.copied_day", { day: planDayLabel(d.week, d.weekday) }), { kind: "info", timeout: 2500 }); drawBar(); } };
  const copyWeek = () => {
    const days = (current.days || []).filter((d) => d.week === focus.week).map(clone);
    clipboard = { kind: "week", days, week: focus.week };
    toast(t("plans.builder.copied_week", { week: focus.week, count: days.length }), { kind: "info", timeout: 2500 });
    drawBar();
  };
  /** Paste adds the copied day beside what the cell holds (WP10c: no more replacing; Discard if wrong). */
  const pasteDay = () => {
    if (!clipboard || clipboard.kind !== "day") return;
    const { week, weekday } = focus;
    let id = null;
    edit((p) => { for (const c of rejoin(clipboard.days.map((d) => copyOf(d, week, weekday)))) { c.id = newDayId(p); id = id || c.id; p.days.push(c); } },
      { toast: t("plans.builder.pasted_day", { day: planDayLabel(week, weekday) }) });
    focus.day = id;
    drawGrid();
  };
  const pasteWeek = () => {
    if (!clipboard || clipboard.kind !== "week") return;
    const w = focus.week;
    edit((p) => {
      p.days = p.days.filter((d) => d.week !== w);
      for (const c of rejoin(clipboard.days.map((d) => copyOf(d, w, d.weekday)))) { c.id = newDayId(p); p.days.push(c); }
    }, { toast: t("plans.builder.pasted_week", { week: w }) });
  };
  const deleteDay = async () => {
    const d = selDay();
    if (!d) return;
    const legs = legsAround(d);
    const ids = new Set(legs.map((x) => x.id));
    if (legs.length > 1) {
      if (!(await confirmDialog({ message: deleteQuestion(legs.map((x) => ({ ...x, sport: daySport(current, x) }))), confirmKey: "common.delete", danger: true }))) return;
    }
    edit((p) => { p.days = p.days.filter((x) => !ids.has(x.id)); }, { toast: t("plans.builder.day_deleted") });
    focus.day = null;
    drawGrid();
    focusCell();
  };
  const setRace = (kind) => {
    const day = selDay();
    if (!day) return;
    const d = legsAround(day)[0];                          // a race that is a multisport session is marked on its first leg
    edit((p) => {
      for (const x of p.days) {
        if (x.id === d.id) { if (x.race === kind) delete x.race; else x.race = kind; }
        else if (kind === "final" && x.race === "final") delete x.race;
      }
    });
  };
  /** Move (or copy) one day to another cell: it goes beside what the cell holds (WP10c: no more swapping, D-W177). */
  const moveDay = (from, to, copy) => {
    if (from.week === to.week && from.weekday === to.weekday && !copy) return;
    let id = from.day;
    edit((p) => {
      const src = p.days.find((d) => d.id === from.day) || p.days.find((d) => d.week === from.week && d.weekday === from.weekday);
      if (!src) return false;
      const ids = legsAround(src).map((x) => x.id);                    // the legs of a multisport session go together
      const legs = ids.map((x) => p.days.find((d) => d.id === x));
      if (copy) {
        id = null;
        for (const c of rejoin(legs.map((d) => copyOf(d, to.week, to.weekday)))) { c.id = newDayId(p); id = id || c.id; p.days.push(c); }
      } else {
        for (const d of legs) { d.week = to.week; d.weekday = to.weekday; }
        id = src.id;
      }
      return true;
    }, { toast: t(copy ? "plans.builder.copied_to" : "plans.builder.moved_to", { day: planDayLabel(to.week, to.weekday) }) });
    focus = { week: to.week, weekday: to.weekday, header: false, day: id };
    drawGrid();
    focusCell();
  };
  const insertAt = (at) => edit((p) => insertWeek(p, at), { toast: t("plans.builder.week_inserted", { week: at }) });
  const delWeek = async () => {
    const w = focus.week;
    if (current.weeks <= 1) { toast(t("plans.builder.last_week"), { kind: "warn" }); return; }
    const n = (current.days || []).filter((d) => d.week === w).length;
    if (n && !(await confirmDialog({ messageKey: "plans.builder.delete_week_confirm", params: { week: w, count: n }, confirmKey: "plans.builder.delete_week", danger: true }))) return;
    focus.week = Math.min(w, current.weeks - 1);
    edit((p) => deleteWeek(p, w), { toast: t("plans.builder.week_deleted", { week: w }) });
  };
  const editWeek = async () => {
    const w = focus.week;
    const labels = current.week_labels || [];
    const phases = current.week_phases || [];
    const label = textInput({ value: labels[w - 1] || "", maxlength: 80, ariaKey: "plans.builder.week_label" });
    const phase = textInput({ value: phases[w - 1] || "", maxlength: 80, ariaKey: "plans.builder.week_phase", placeholder: current.phase || "" });
    const note = textArea({ value: (current.week_notes || [])[w - 1] || "", rows: 3, maxlength: 500, ariaKey: "plans.builder.week_note" });
    const v = await openDialog({
      title: t("plans.builder.week_title", { week: w }),
      body: h("div", null, field({ labelKey: "plans.builder.week_label", control: label, path: "label", helpKey: "plans.builder.week_label_help" }),
        field({ labelKey: "plans.builder.week_phase", control: phase, path: "phase", helpKey: "plans.builder.week_phase_help" }),
        field({ labelKey: "plans.builder.week_note", control: note, path: "note", helpKey: "plans.builder.week_note_help" })),
      actions: [{ labelKey: "common.cancel", value: null }, { labelKey: "common.save", value: "save", kind: "primary" }],
    });
    if (v !== "save") return;
    edit((p) => {
      pad(p);
      p.week_labels[w - 1] = (label.get() || "").trim() || null;
      const ph = (phase.get() || "").trim() || null;
      if (ph !== null || p.week_phases) {
        if (!p.week_phases) p.week_phases = Array(p.weeks).fill(null);
        p.week_phases[w - 1] = ph;
        if (p.week_phases.every((x) => x === null)) p.week_phases = null;
      }
      const nt = (note.get() || "").trim() || null;                       // QoL-19: left out of the plan when no week has one
      if (nt !== null || p.week_notes) {
        if (!p.week_notes) p.week_notes = Array(p.weeks).fill(null);
        p.week_notes[w - 1] = nt;
        if (p.week_notes.every((x) => !x)) p.week_notes = null;
      }
    });
  };

  // ------------------------------------------------------------------ the grid
  const gridBox = h("div", { class: "scroll-x plan-grid-box" });
  const barBox = h("div", { class: "plan-bar", role: "toolbar", "aria-label": t("plans.builder.toolbar") });
  // the toolbar sticks just below the app's own sticky header, whatever its height (it wraps at ~960 px)
  const appbar = document.querySelector(".appbar");
  const stickBar = () => { barBox.style.top = `${appbar ? Math.round(appbar.getBoundingClientRect().height) : 0}px`; };
  const barRo = appbar ? new ResizeObserver(stickBar) : null;
  if (barRo) barRo.observe(appbar);
  stickBar();
  const issueOf = (d) => (state.issues || []).filter((i) => i.where && i.where.kind === "plan" && i.where.id === current.id
    && String(i.where.field || "").startsWith(`days.${d.id}`));
  const cellEl = (w, wd) => gridBox.querySelector(`[data-week="${w}"][data-weekday="${wd}"]`);
  const focusCell = () => {
    const target = focus.header ? gridBox.querySelector(`.wk-head[data-week="${focus.week}"]`) : cellEl(focus.week, focus.weekday);
    if (target) target.focus();
  };
  const select = (w, wd, header = false, day) => {
    const sameCell = !header && focus.week === w && focus.weekday === (wd || focus.weekday) && !focus.header;
    focus = { week: w, weekday: wd || focus.weekday, header, day: day !== undefined ? day : (sameCell ? focus.day : null) };
    gridBox.querySelectorAll("[tabindex='0']").forEach((x) => x.setAttribute("tabindex", "-1"));
    gridBox.querySelectorAll(".sel, .sel-week").forEach((x) => x.classList.remove("sel", "sel-week"));
    gridBox.querySelectorAll(".cell-day.sel-day").forEach((x) => { x.classList.remove("sel-day"); x.setAttribute("aria-selected", "false"); });
    const target = header ? gridBox.querySelector(`.wk-head[data-week="${w}"]`) : cellEl(w, wd);
    if (target) { target.setAttribute("tabindex", "0"); target.classList.add("sel"); target.focus(); }
    if (!header && target) {
      const d = selDay();
      const chip = d ? target.querySelector(`.cell-day[data-day="${CSS.escape(legsAround(d)[0].id)}"]`) : null;
      if (chip && target.querySelectorAll(".cell-day").length > 1) { chip.classList.add("sel-day"); chip.setAttribute("aria-selected", "true"); }
    }
    gridBox.querySelectorAll(`.wk-head[data-week="${w}"]`).forEach((x) => x.classList.add("sel-week"));
    drawBar();
  };

  const onCellKey = (ev, w, wd) => {
    if (isTyping(ev.target)) return;
    const mod = ev.ctrlKey || ev.metaKey;
    const k = ev.key;
    const ro = state.readOnly;
    if (k === "Enter" || k === " ") { ev.preventDefault(); if (focus.header) editWeek(); else editDay(w, wd); return; }
    if (mod && k.toLowerCase() === "s") { ev.preventDefault(); if (!ro) save(); return; }
    if (mod && k.toLowerCase() === "c") { ev.preventDefault(); if (focus.header) copyWeek(); else copyDay(); return; }
    if (mod && k.toLowerCase() === "v" && !ro) { ev.preventDefault(); if (focus.header || (clipboard && clipboard.kind === "week")) pasteWeek(); else pasteDay(); return; }
    if ((k === "Delete" || k === "Backspace") && !ro) { ev.preventDefault(); if (focus.header) delWeek(); else deleteDay(); return; }
    const dx = { ArrowLeft: -1, ArrowRight: 1 }[k] || 0;
    const dy = { ArrowUp: -1, ArrowDown: 1 }[k] || 0;
    if (!dx && !dy) return;
    ev.preventDefault();
    let ci = focus.header ? -1 : WEEKDAYS.indexOf(wd);
    let wk = w;
    if (ev.altKey && !focus.header && !ro) {
      const nci = ci + dx;
      const nwk = wk + dy;
      if (nci < 0 || nci > 6 || nwk < 1 || nwk > current.weeks) return;
      const d = selDay();
      if (d) moveDay({ week: w, weekday: wd, day: d.id }, { week: nwk, weekday: WEEKDAYS[nci] }, false);
      return;
    }
    // up / down go through the days of a cell first (a double), then to the next week
    if (dy && !focus.header) {
      const items = cellItems(w, wd);
      const i = items.findIndex((item) => item.some((d) => d.id === (selDay() || {}).id));
      if (i >= 0 && items[i + dy]) { select(w, wd, false, items[i + dy][0].id); return; }
    }
    ci = Math.max(-1, Math.min(6, ci + dx));
    wk = Math.max(1, Math.min(current.weeks, wk + dy));
    if (ci < 0) { select(wk, focus.weekday, true); return; }
    const items = cellItems(wk, WEEKDAYS[ci]);
    select(wk, WEEKDAYS[ci], false, dy < 0 && items.length ? items[items.length - 1][0].id : ((items[0] || [])[0] || {}).id || null);
  };

  const drawGrid = () => {
    if (!current) return;
    const p = current;
    const had = gridBox.contains(document.activeElement);
    const labels = p.week_labels || [];
    const phases = p.week_phases || [];
    const notes = p.week_notes || [];
    const weekKm = (w) => (p.days || []).filter((d) => d.week === w).reduce((s, d) => s + (d.km || 0), 0);
    /** A day's time, for a sport without km: the engine's once saved, else the duration typed for it. */
    const daySeconds = (d) => {
      const r = names.get(d.id);
      if (r && r.duration_s && !unsavedDay(d)) return r.duration_s;
      return hmmSeconds(d.duration || (workoutById(d.workout) || {}).duration) || estimate(d);
    };
    /** A week of a sport with a unit of its own: the days' totals as the engine wrote them ("4800 m"), and the time of
     *  the days that have none (not saved yet, or without lengths). */
    const ownWeek = (days) => {
      let sum = 0;
      let unit = "";
      const others = days.filter((d) => {
        const r = names.get(d.id);
        const m = r && r.total && !unsavedDay(d) ? /^([\d.]+) (\S+)$/.exec(r.total) : null;
        if (!m || !Number(m[1]) || (unit && m[2] !== unit)) return true;
        sum += Number(m[1]);
        unit = m[2];
        return false;
      });
      const time = others.reduce((n, d) => n + daySeconds(d), 0);
      return [unit ? `${Math.round(sum)} ${unit}` : null, time ? timeAndKm(time, 0) : null].filter(Boolean).join(" + ") || timeAndKm(0, 0);
    };
    /** The week column: its km, or with several sports one line per sport that week. */
    const weekTotal = (w) => {
      if (!multiSport() && !timedAlone()) return fmtKm(weekKm(w));
      const days = (p.days || []).filter((d) => d.week === w);
      return enabledSports().map((k) => {
        const own = days.filter((d) => daySport(p, d) === k);
        if (!own.length) return null;
        const size = totalsInKm(sportInfo(k)) ? fmtKm(own.reduce((n, d) => n + (d.km || 0), 0))
          : totalsInOwnUnit(sportInfo(k)) ? ownWeek(own)
          : timeAndKm(own.reduce((n, d) => n + daySeconds(d), 0), own.reduce((n, d) => n + (daySeconds(d) ? 0 : d.km || 0), 0));
        return h("div", { class: "wk-sport-line", dataset: { ...(multiSport() ? { multisport: "" } : {}), sport: k }, title: `${sportName(k)}: ${size}, ${t("calendar.week.sessions", { count: own.length })}` }, sportMark(k), " ",
          h("span", null, size.split(" + ").map((part, i) => [i ? " + " : null, h("span", { class: "nowrap" }, part)])));   // wraps at the "+" only
      });
    };
    const dragData = (ev) => { try { return JSON.parse(ev.dataTransfer.getData("application/x-alex-plan-day") || "null"); } catch (e) { return null; } };
    const dayText = (d) => {
      const r = names.get(d.id) || {};
      const wo = workoutById(d.workout);
      return r.name && !unsavedDay(d) ? chipName(shortName(r.name), d) : (wo ? wo.name : d.workout);
    };
    /** The chip of one day. */
    const dayChip = (d) => {
      const r = names.get(d.id) || {};
      const wo = workoutById(d.workout);
      const fresh = unsavedDay(d);
      const mark = sportMark(daySport(p, d));                  // inside the chip, as on the calendar
      return typeChip({ color: typeColor(r.type || (wo ? wo.type : null)), text: mark ? [mark, " ", dayText(d)] : dayText(d),
        km: sizeCell(!fresh ? { ...d, duration_s: r.duration_s } : totalsInKm(sportInfo(daySport(p, d))) ? d : { ...d, duration_s: daySeconds(d) }) });
    };
    const rows = Array.from({ length: p.weeks || 0 }, (_, k) => k + 1).map((w) => {
      const phase = phases[w - 1] ?? null;
      const head = h("div", {
        class: ["hd", "wk-head", focus.week === w && "sel-week", focus.header && focus.week === w && "sel"], role: "rowheader",
        tabindex: focus.header && focus.week === w ? "0" : "-1", dataset: { week: String(w), field: `weeks.${w}` },
        title: t("plans.builder.week_hint"),
        onclick: () => select(w, focus.weekday, true), ondblclick: () => { select(w, focus.weekday, true); editWeek(); },
        onkeydown: (ev) => onCellKey(ev, w, focus.weekday),
      }, h("b", null, t("plans.builder.week_n", { week: w })), labels[w - 1] ? h("div", { class: "small wk-label" }, labels[w - 1]) : null,
      phase ? h("div", { class: "small muted wk-phase" }, phase) : null,
      notes[w - 1] ? h("div", { class: "small wk-note", title: notes[w - 1], "aria-label": `${t("plans.builder.week_note")}: ${notes[w - 1]}`, dataset: { role: "week-note" } }, "\u{1F4DD}") : null);
      const cells = WEEKDAYS.map((wd) => {
        const items = cellItems(w, wd);
        const days = items.flat();
        const isSel = !focus.header && focus.week === w && focus.weekday === wd;
        const selId = isSel ? (selDay() || {}).id : null;
        const problems = days.flatMap(issueOf);
        const race = days.find((d) => d.race);
        const cell = h("div", {
          role: "gridcell", tabindex: isSel ? "0" : "-1",
          class: ["cell", isSel && "sel", race && "race", race && race.race === "final" && "final", problems.length && "issue", !days.length && "empty", items.length > 1 && "multi"],
          dataset: { week: String(w), weekday: wd, field: days[0] ? `days.${days[0].id}` : `cell.${w}.${wd}`, day: days[0] ? days[0].id : "", count: String(days.length) },
          "aria-label": `${planDayLabel(w, wd)}: ${items.length ? items.map((item, i) => `${items.length > 1 ? `${t("plans.builder.day_of_cell", { n: i + 1, count: items.length })}: ` : ""}${item.map((d) => `${multiSport() ? `${sportName(daySport(p, d))} ` : ""}${d.slot ? `${t(`slot.${d.slot}`)} ` : ""}${dayText(d)} ${sizeText(d)}`).join(" → ")}`).join(", ") : t("plans.builder.empty_cell")}`,
          title: problems.length ? problems.map((i) => i.message).join("\n") : null,
          onclick: (ev) => { const c = ev.target.closest(".cell-day"); select(w, wd, false, c ? c.dataset.day : null); },
          ondblclick: (ev) => {
            const c = ev.target.closest(".cell-day");
            const leg = ev.target.closest(".cell-leg");              // one leg of a joined block opens itself
            const dayId = leg ? leg.dataset.legDay : c ? c.dataset.day : undefined;
            select(w, wd, false, c ? dayId : null); editDay(w, wd, dayId);
          },
          onkeydown: (ev) => onCellKey(ev, w, wd),
          ondragover: (ev) => { if ([...ev.dataTransfer.types].includes("application/x-alex-plan-day")) { ev.preventDefault(); ev.dataTransfer.dropEffect = ev.ctrlKey || ev.metaKey ? "copy" : "move"; cell.classList.add("drop"); } },
          ondragleave: () => cell.classList.remove("drop"),
          ondrop: (ev) => { cell.classList.remove("drop"); const from = dragData(ev); if (!from) return; ev.preventDefault(); moveDay(from, { week: w, weekday: wd }, ev.ctrlKey || ev.metaKey); },
        }, items.map((legs) => {
          const d = legs[0];                                       // a day, or the first leg of the ones joined
          const joined = legs.length > 1;
          const fresh = legs.some(unsavedDay);
          const picked = legs.some((x) => x.id === selId);
          return h("div", {
            class: ["cell-day", joined && "cell-legs", items.length > 1 && picked && "sel-day", fresh && "unsaved"],
            dataset: { day: d.id, ...(d.id !== days[0].id ? { field: `days.${d.id}` } : {}), ...(joined ? { multisport: "" } : {}) },      // the cell itself is its first day's field
            "aria-selected": items.length > 1 ? String(picked) : null, title: fresh ? t("plans.builder.unsaved_cell") : null,
            draggable: !state.readOnly ? "true" : null,
            ondragstart: (ev) => { ev.stopPropagation(); ev.dataTransfer.setData("application/x-alex-plan-day", JSON.stringify({ week: w, weekday: wd, day: d.id })); ev.dataTransfer.effectAllowed = "copyMove"; },
          },
          slotTag(d.slot),
          joined ? legs.map((x, i) => [i ? h("span", { class: "leg-arrow", "aria-hidden": "true" }, "→") : null,
            h("span", { class: "cell-leg", dataset: { legDay: x.id, ...(i ? { field: `days.${x.id}` } : {}) } }, dayChip(x))]) : dayChip(d),
          d.race ? h("span", { class: ["tag", "race-tag", d.race === "final" && "race-final"] }, d.race === "final" ? `🏁 ${enumLabel("race_kind", "final")}` : enumLabel("race_kind", "tune_up")) : null,
          legs.map((x) => { const r = names.get(x.id) || {}; return r.error && !unsavedDay(x) ? h("span", { class: "badge warn", title: r.error }, "!") : null; }));
        }), h("div", { class: "field-issues" }));
        return cell;
      });
      return [head, cells, h("div", { class: "small wk-km", role: "cell" }, weekTotal(w))];
    });
    render(gridBox, h("div", { class: "planGrid", role: "grid", "aria-label": p.name, dataset: { role: "plan-grid", ...(multiSport() ? { multisport: "" } : {}) } },
      h("div", { class: "hd", role: "columnheader" }, t("plans.builder.week")),
      WEEKDAYS.map((wd) => h("div", { class: "hd", role: "columnheader" }, enumLabel("weekday", wd))),
      h("div", { class: "hd", role: "columnheader" }, t(multiSport() ? "plans.week_total" : "plans.week_km")),
      rows));
    if (had) focusCell();
  };

  /** WP17 M8: "Race day…" on the selected cell. It is written into the stored plan at once (it can bring workouts into
   *  the library), so a draft with changes is saved first, after asking. */
  const raceDay = async () => {
    if (!current || state.readOnly || focus.header) return;
    const { week, weekday } = focus;
    if (isDirty() && !(await confirmDialog({ titleKey: "multisport.race.title", messageKey: "multisport.race.save_first",
      confirmKey: "multisport.race.save_first_ok" }))) return;
    if (!(await save({ quiet: true }))) return;
    const id = current.id;
    const added = await openRaceDay({ date: null, plan: { hasFinal: !!finalRace(current) },
      title: `${current.name}: ${t("plans.builder.day_title", { week, weekday: enumLabel("weekday", weekday) })}`,
      write: async (body, { mark }) => {
        await api.post(`/api/plans/${encodeURIComponent(id)}/race-day`, { ...body, week, weekday, mark }, { expectIssues: true });
        await loadWorkspace();
      } });
    if (added) toast(t("multisport.race.added", { name: added.name }), { kind: "ok" });
  };

  const drawBar = () => {
    if (!current) { render(barBox); return; }
    const d = selDay();
    const ro = state.readOnly;
    const items = focus.header ? [] : cellItems(focus.week, focus.weekday);
    const b = (key, action, fn, o = {}) => h("button", { type: "button", class: ["btn", "small", o.kind], dataset: { action }, disabled: !!o.disabled || ro, "aria-pressed": o.pressed === undefined ? null : String(!!o.pressed), onclick: fn }, t(key));
    const n = items.length;
    render(barBox,
      h("div", { class: "row tight" },
        h("strong", { class: "small", dataset: { role: "selected" } }, focus.header ? t("plans.builder.week_n", { week: focus.week })
          : [planDayLabel(focus.week, focus.weekday), n > 1 && d ? ` (${t("plans.builder.day_of_cell", { n: items.findIndex((item) => item.some((x) => x.id === d.id)) + 1, count: n })})` : null]),
        b("plans.builder.edit_day", "edit-day", () => editDay(focus.week, focus.weekday), { disabled: focus.header }),
        b("plans.builder.add_day", "add-day", () => editDay(focus.week, focus.weekday, null), { disabled: focus.header }),
        b("plans.builder.copy_day", "copy-day", copyDay, { disabled: !d || focus.header }),
        b("plans.builder.paste_day", "paste-day", pasteDay, { disabled: !clipboard || clipboard.kind !== "day" || focus.header }),
        b("plans.builder.delete_day", "delete-day", deleteDay, { disabled: !d || focus.header, kind: "danger" }),
        b("plans.builder.mark_final_race", "final-race", () => setRace("final"), { disabled: !d || focus.header, pressed: d && d.race === "final" }),
        b("plans.builder.mark_tune_up", "tune-up", () => setRace("tune_up"), { disabled: !d || focus.header, pressed: d && d.race === "tune_up" }),
        legsOn() ? b("multisport.race.button", "race-day", raceDay, { disabled: focus.header }) : null),
      h("div", { class: "row tight" },
        h("strong", { class: "small" }, t("plans.builder.week_n", { week: focus.week })),
        b("plans.builder.week_label_button", "week-label", () => editWeek()),
        b("plans.builder.copy_week", "copy-week", copyWeek),
        b("plans.builder.paste_week", "paste-week", pasteWeek, { disabled: !clipboard || clipboard.kind !== "week" }),
        b("plans.builder.insert_before", "insert-before", () => insertAt(focus.week)),
        b("plans.builder.insert_after", "insert-after", () => { focus.week += 1; insertAt(focus.week); }),
        b("plans.builder.delete_week", "delete-week", () => delWeek(), { kind: "danger", disabled: current.weeks <= 1 })));
  };

  // ------------------------------------------------------------------ details and the page
  const detailsBox = h("div");
  const appliedBox = h("div", { dataset: { role: "applied" } });
  const drawApplied = () => {
    const rows = applied;
    render(appliedBox, rows.length ? h("ul", { class: "plain applied-list" }, rows.map((r) => h("li", { dataset: { instance: r.instance.id } },
      h("a", { href: `#/calendar?instance=${encodeURIComponent(r.instance.id)}&date=${r.first_date || r.instance.anchor_date}`, class: "applied" },
        t("plans.applied_value", { date: fmtDate(r.final_race_date || r.instance.anchor_date), count: r.entries })),
      r.instance.day_shift ? [" ", h("span", { class: "tag" }, t("plans.applied_shift", { shift: r.instance.day_shift > 0 ? `+${r.instance.day_shift}` : `−${-r.instance.day_shift}` }))] : null,
      r.instance.removed ? [" ", h("span", { class: "tag" }, t("plans.applied_removed", { date: fmtDate(r.instance.removed, "short") }))] : null,
      " ", h("button", { type: "button", class: "btn small", dataset: { action: "save-back" }, disabled: state.readOnly || isDirty(),
        title: isDirty() ? t("plans.builder.save_or_discard_first") : null, onclick: () => { if (!needsSaved()) openSaveBackDialog(r); } }, t("plans.save_back.button")))))
      : h("span", { class: "muted" }, t("plans.not_applied")));
  };
  // D-W185, D-W187: where the plan is applied and has changes that aren't on the calendar's future days, a bar under the
  // toolbar offers the update (never a dialog on every edit); it follows the saved plan, so it shows after a Save
  // (WP10c), never while there are unsaved changes; the preview is a read, so a read-only window opens it too
  const updateBox = h("div", { class: "plan-update-bars", dataset: { role: "update-bars" } });
  const drawUpdateBars = () => {
    const rows = current && !isDirty() ? applied.filter((r) => r.instance.plan === current.id && r.plan_changed && !r.instance.removed) : [];
    render(updateBox, rows.map((r) => h("div", { class: "callout plan-update-bar", role: "region", "aria-label": t("plans.update_bar.label"), dataset: { instance: r.instance.id } },
      h("span", null, t("plans.update_bar.text", { date: fmtDate(r.first_date || r.instance.anchor_date) })), " ",
      h("button", { type: "button", class: "btn small primary", dataset: { action: "update-from-plan" }, onclick: () => openUpdateFromPlanDialog(r) }, t("plans.update_bar.button")))));
  };
  const drawDetails = () => {
    const p = current;
    const fr = finalRace(p);
    const ro = state.readOnly;
    const nameIn = textInput({ value: p.name, ariaKey: "plans.builder.name", disabled: ro, onChange: (v) => { const n = (v || "").trim(); if (n && n !== current.name) edit((x) => { x.name = n; }); } });
    const anchorSel = selectInput({ ariaKey: "plans.builder.anchor", value: p.anchor, disabled: ro,
      options: [{ value: "race", label: enumLabel("anchor", "race"), disabled: !fr }, { value: "start", label: enumLabel("anchor", "start") }],
      onChange: (v) => { if (v !== current.anchor) edit((x) => { x.anchor = v; }); } });
    const phaseIn = textInput({ value: p.phase || "", maxlength: 80, ariaKey: "plans.builder.phase", disabled: ro, onChange: (v) => { const ph = (v || "").trim() || null; if (ph !== (current.phase || null)) edit((x) => { x.phase = ph; }); } });
    const notesIn = textArea({ value: p.notes || "", rows: 2, ariaKey: "plans.builder.description", disabled: ro, onChange: (v) => { const n = (v || "").trim() || null; if (n !== (current.notes || null)) edit((x) => { x.notes = n; }); } });
    const draftIn = checkbox({ labelKey: "plans.builder.draft", checked: !!p.draft, disabled: ro, onChange: (v) => edit((x) => { if (v) x.draft = true; else delete x.draft; }) });
    draftIn.input.dataset.role = "draft";
    render(detailsBox,
      h("div", { class: "grid3" },
        field({ labelKey: "plans.builder.name", control: nameIn, path: "name" }),
        field({ labelKey: "plans.builder.anchor", control: anchorSel, path: "anchor", helpKey: fr ? null : "plans.builder.anchor_start_only" }),
        field({ labelKey: "plans.builder.phase", control: phaseIn, path: "phase", helpKey: "plans.builder.phase_help" }),
        h("div", { class: "span2" }, field({ labelKey: "plans.builder.description", control: notesIn, path: "notes" })),
        h("div", { class: "field" }, draftIn.el, h("p", { class: "small muted" }, t("plans.builder.draft_help")))),
      h("dl", { class: "details" },
        h("dt", null, t("plans.library.sport")), h("dd", null, multiSport() ? planSports(p).map(sportName).join(" + ") : enumLabel("sport", p.sport)),
        h("dt", null, t("plans.library.length")), h("dd", null, t("plans.weeks_short", { count: p.weeks })),
        h("dt", null, t("apply.final_race")), h("dd", { dataset: { role: "final-race" } }, fr ? t("plans.final_race_value", { week: fr.week, weekday: enumLabel("weekday", fr.weekday) }) : t("plans.no_final_race")),
        h("dt", null, t("plans.library.applied")), h("dd", null, appliedBox)));
    drawApplied();
  };

  // The header's buttons are made once and kept: a click that starts on Save while a details field is being left (its
  // change redraws the page) still lands on the same button.
  const hbtn = (key, action, fn, kind) => h("button", { type: "button", class: ["btn", kind], dataset: { action }, onclick: fn }, t(key));
  const btnDiscard = hbtn("plans.builder.discard", "discard-plan", () => discard());
  const btnSave = hbtn("common.save", "save-plan", () => save(), "primary");
  const btnApply = hbtn("plans.builder.apply", "apply", () => openApplyDialog(saved));
  // Share… always shares the saved plan: with unsaved changes it says so first (needsSaved)
  const btnShare = hbtn("share.button", "share-plan", () => { if (needsSaved()) return; openShareDialog({ plans: [saved.id] }); });
  main.addEventListener("keydown", (ev) => {           // Ctrl+S anywhere in the builder (a details field too)
    if (!(ev.ctrlKey || ev.metaKey) || ev.altKey || ev.key.toLowerCase() !== "s" || ev.defaultPrevented) return;
    ev.preventDefault();
    commitTyping();
    if (!state.readOnly) save();
  });
  const drawMain = () => {
    const stored = planById(selected);
    if (!current || !selected || current.id !== selected) { current = stored ? clone(stored) : null; saved = stored ? clone(stored) : null; hist = []; redoStack = []; watch.start(stored); }
    if (!current) {
      render(main, h("h1", null, t("plans.library.title")), h("p", { class: "muted" }, t("plans.pick")),
        h("p", { class: "small muted" }, t("plans.library.help")));
      return;
    }
    if (focus.week > current.weeks) focus.week = Math.max(1, current.weeks);
    const ro = state.readOnly;
    const dirty = isDirty();
    const hadGrid = gridBox.contains(document.activeElement);
    btnDiscard.hidden = !dirty;
    btnSave.disabled = ro || !dirty;
    btnApply.disabled = ro || !!saved.draft || dirty;
    btnApply.title = dirty ? t("plans.builder.save_first") : saved.draft ? t("plans.builder.draft_cant_apply") : "";
    render(main,
      h("div", { class: "row plan-head" },
        h("h1", null, current.name), current.draft ? h("span", { class: "tag warn" }, t("plans.draft")) : null,
        (stored || current).archived ? h("span", { class: "tag" }, t("plans.archived")) : null,
        dirty ? h("span", { class: "tag warn", dataset: { role: "unsaved" } }, t("plans.builder.unsaved")) : null,
        h("span", { style: { flex: "1" } }),
        btnDiscard, btnSave, btnApply, btnShare),
      dirty ? h("p", { class: "small muted", dataset: { role: "draft-help" } }, t("plans.builder.draft_changes_help")) : null,
      watch.el,
      issuesBox, detailsBox,
      h("h2", null, t("plans.builder.grid_title")),
      h("p", { class: "small muted" }, t("plans.builder.cell_hint")),
      barBox, updateBox, gridBox,
      h("p", { class: "small muted" }, t("plans.builder.races_help")),
      h("p", { class: "small muted" }, t("plans.builder.versioning")));
    drawDetails();
    drawGrid();
    drawBar();
    drawUpdateBars();
    if (hadGrid) focusCell();
    if (!dirty) showIssues(main, issuesFor("plan", current.id).filter((i) => !String(i.where.field || "").startsWith("days.")), { summary: true });
    // a route's ?field= (an issue's "Go to") is focused once, not after every edit (that pulled focus out of the grid)
    const want = route.query.field ? `${current.id}|${route.query.field}` : null;
    if (want && want !== focusedField) {
      focusedField = want;
      const m = /^days\.([^.]+)/.exec(route.query.field);
      const day = m ? (current.days || []).find((d) => d.id === m[1]) : null;
      if (day) select(day.week, day.weekday, false, day.id);      // a double: the day the issue is about, not the cell's first
      focusField(main, route.query.field);
    }
  };

  const loadApplied = async () => {
    try { applied = (await cachedGet("/api/calendar/instances")).filter((r) => current && r.instance.plan === current.id); } catch (e) { e.handled = true; applied = []; }
    if (current) drawApplied();
    drawUpdateBars();
  };

  drawList();
  drawMain();
  loadNames();
  loadApplied();
  const offs = [
    on("workspace", () => {
      drawList();
      if (pending) return;
      const stored = planById(selected);
      if (isDirty()) {
        // the draft stays, but a plan that changed underneath (or is gone) is said so: Save asks before writing over it
        if (stored && canon(stored) !== canon(saved)) saved = clone(stored);
        watch.show(true);
        drawMain();
        loadApplied();
        return;
      }
      forget();
      if (stored && current && JSON.stringify(stored) === JSON.stringify(current)) { loadApplied(); return; }
      current = stored ? clone(stored) : null;
      saved = stored ? clone(stored) : null;
      watch.start(stored);
      drawMain();
      loadNames();
      loadApplied();
    }),
    on("issues", () => { if (current && !pending) drawGrid(); }),
    on("readonly", () => { drawList(); drawMain(); }),
  ];
  return {
    update(r) {                                       // the router asked beforeLeave first
      if (r.hash !== route.hash) focusedField = null;
      route = r;
      if ((r.id || null) !== selected) { selected = r.id || null; current = null; saved = null; forget(); names = new Map(); focus = { week: 1, weekday: "Mon", header: false, day: null }; }
      if (planById(selected) && planById(selected).archived) { showArchived = true; archivedIn.set(true); }
      drawList(); drawMain(); loadNames(); loadApplied();
    },
    /** The router asks before leaving the Plans screen (WP10c): unsaved changes ask first. */
    beforeLeave: (r) => (r && r.view === "plans" && (r.id || null) === selected ? true : okToLeave()),
    unsaved: isDirty,
    undo: () => stepDraft(hist, redoStack, "plans.builder.draft_undone"),
    redo: () => stepDraft(redoStack, hist, "plans.builder.draft_redone"),
    undoLabel: () => (hist.length ? t("plans.builder.draft_edit") : null),
    redoLabel: () => (redoStack.length ? t("plans.builder.draft_edit") : null),
    unmount() { offs.forEach((off) => off()); if (barRo) barRo.disconnect(); window.removeEventListener("beforeunload", onUnload); },
  };
}
