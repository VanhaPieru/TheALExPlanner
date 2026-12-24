// Swimming on screen (WP17 M6, docs/user-guide.md#strength-bike-swim): lines typed or edited in place, rounds, rests,
// the pool (or open water, which has no lines), the CSS on the Profile. The parts are in swim/: data.js (the words of a
// line, the pool, the CSS), lines.js (the builder's and the day editor's lines), preview.js (what the watch gets, a
// done swim) and profile.js (the Profile's box).

import { h } from "../components/dom.js";
import { t } from "../i18n.js";
import { numberInput, selectInput, durationInput } from "../components/inputs.js";
import { field } from "../components/fields.js";
import { confirmDialog } from "../components/dialog.js";
import { state } from "../state.js";
import { watch, forget } from "./typed/state.js";
import { KEY, PRESETS, POOL_LIMITS, profilePool, poolOf, poolText, samePool, toMetres, fromMetres, load, plainText, cssShown } from "./swim/data.js";
import { row, editor, add, tidy, dragInto, blocksTyping } from "./swim/lines.js";
import { list, frozen, headline, distanceText, paceText, targetText } from "./swim/preview.js";
import { mount, datedCss } from "./swim/profile.js";

const OPEN_TYPE = "swim_open_water";
const unitName = (unit) => t(`swim.pool.unit_${unit}`);
const startPool = new WeakMap();               // a draft -> its pool's unit when it was opened

/** How many lines a workout has, a round's counted by the lines in it. */
const linesIn = (blocks) => (blocks || []).reduce((n, b) => n + (b.kind === "repeat" ? linesIn(b.blocks) : b.kind === "swim" ? 1 : 0), 0);

/** Which choice of the Pool select a workout is: its own usual pool, another one, the profile's, or open water. */
function choiceOf(w) {
  if (w.open_water) return "open";
  if (!w.pool) return "mine";
  const usual = PRESETS.find((p) => samePool(p, w.pool));
  return usual ? poolText(usual) : "other";
}

/** The whole workout's own fields: the pool (or open water), and open water's duration. */
function workoutFields(ed) {
  const w = ed.item;
  if (!startPool.has(w)) startPool.set(w, poolOf(w).unit);
  const select = selectInput({ ariaKey: "swim.workout.pool", value: choiceOf(w), options: [
    { value: "mine", label: t("swim.workout.pool_mine", { pool: poolText(profilePool()) }) },
    ...PRESETS.map((p) => ({ value: poolText(p), label: poolText(p) })), { value: "other", label: t("swim.pool.other") },
    { value: "open", label: t("swim.workout.open_water") }] });
  const mine = w.pool || profilePool();
  const length = numberInput({ value: mine.length, ...POOL_LIMITS, step: 0.01, allowEmpty: false, ariaKey: "swim.pool.length",
    onInput: (v) => { if (typeof v === "number") ed.set({ pool: { length: v, unit: unit.get() } }); } });
  const unit = selectInput({ ariaKey: "swim.pool.unit", value: mine.unit, options: ["m", "yd"].map((u) => ({ value: u, label: u })),
    onChange: (v) => { const n = length.get(); if (typeof n === "number") ed.set({ pool: { length: n, unit: v } }); ed.redraw(); } });
  const other = h("span", { class: "row tight sw-pool-other", hidden: choiceOf(w) !== "other" }, length.el, unit.el);
  const note = h("p", { class: "small muted", role: "status", dataset: { role: "pool-note" } });

  const openWater = async () => {
    const lines = linesIn(ed.item.blocks);
    if ((ed.item.blocks || []).length && !await confirmDialog({ titleKey: "swim.workout.open_title",
      message: t("swim.workout.open_confirm", { count: lines }), confirmKey: "swim.workout.open_remove", danger: true })) return false;
    forget(ed);
    const type = (state.ws.types || []).some((x) => x.key === OPEN_TYPE && x.sport === KEY) ? OPEN_TYPE : ed.item.type;
    ed.set({ open_water: true, pool: null, blocks: [], type });
    return true;
  };
  select.input.addEventListener("change", async () => {
    const v = select.get();
    const wasOpen = !!ed.item.open_water;
    if (v === "open") {
      if (!await openWater()) { select.set(choiceOf(ed.item)); return; }
      ed.redrawForm();
      return;
    }
    const pool = v === "mine" ? null : v === "other" ? { ...poolOf(ed.item) } : { ...PRESETS.find((p) => poolText(p) === v) };
    ed.set({ pool, ...(wasOpen ? { open_water: null, duration: null } : {}) });
    if (wasOpen) { ed.redrawForm(); return; }
    other.hidden = v !== "other";
    if (v === "other") { length.set(pool.length); unit.set(pool.unit); length.focus(); }
    ed.redraw();                               // the rows and their units are the new pool's
  });
  // metres and yards convert nothing: the page says what the lines are read as now
  ed.onPreview((res) => {
    const now = poolOf(ed.item).unit;
    const total = res && res.total;
    const changed = !ed.item.open_water && now !== startPool.get(ed.item) && total && total.unit === now && total.value > 0;
    const there = now === "yd" ? "m" : "yd";
    note.textContent = changed ? t("swim.workout.lengths_now", { unit: unitName(now), total: total.text,
      other: `${Math.round(fromMetres(toMetres(total.value, now), there))} ${there}` }) : "";
    note.hidden = !changed;
  });
  const pool = field({ labelKey: "swim.workout.pool", path: "pool", control: { ...select, el: h("span", { class: "row tight" }, select.el, other) } });
  pool.append(note);
  if (!w.open_water) return [pool];

  const duration = durationInput({ value: w.duration, ariaKey: "swim.workout.duration", onInput: (v) => ed.set({ duration: v }) });
  const time = field({ labelKey: "swim.workout.duration", path: "duration", helpKey: "swim.workout.open_help", control: duration });
  watch(ed, "workout|duration", duration);
  return [pool, time];
}

export const swim = {
  key: KEY,
  words: {
    stepKind: "enum.step_type.rest",
    refusedNest: "swim.words.refused_nest",
    noBlocks: "swim.no_blocks",
    blocksHelp: "swim.blocks_help",
    patternHelp: "swim.pattern_help",
    addInside: "swim.words.add_inside",
    repeatKind: "swim.words.round",
    reps: "swim.words.rounds",
    skipLast: "swim.words.skip_last",
    frozenHelp: "swim.frozen_help",
    quickAddPlaceholder: "swim.quick_add.placeholder",
    quickAddHelp: "swim.quick_add.help",
    planOnly: "swim.plan_only",
    plainStep: "enum.sport.swim",
  },
  blocks: {
    collapsed: true,
    addAfter: false,                        // a line goes at the end, a round's line in the round
    liveRows: true,                         // a row says the preview's pace, so it is drawn again after each answer
    text: (b, at) => plainText(b, at),
    row,
    editor,
    newRepeat: () => [{ kind: "step", type: "Rest", ends: "Time", time: "1:00" }],
    add,
    tidy,
    typing: blocksTyping,
    dragInto,
  },
  workout: {
    keep: ["pool", "open_water", "duration"],
    fields: workoutFields,
    namePattern: (w) => !w.open_water,
    shown: (w) => !w.open_water,            // open water has no lines
    previewAt: false,
    examples: { file: "examples/starter-swim.alex.json", labelKey: "swim.examples.add" },
  },
  headline,
  done: { own: { distance: distanceText, pace: paceText, target: targetText } },
  day: {
    phases: false,
    fields: (workout) => (workout && workout.open_water ? ["duration"] : []),
    removable: (b) => b.kind === "swim" || b.kind === "step",
    frozen,
  },
  preview: { list },
  zones: {
    titleKey: "swim.zones.title",
    /** What "Profile default" means for a swim's zone. */
    mode: (profile) => ((profile || {}).swim || {}).zone_mode || "css",
    newCss: { offset: 0 },
  },
  profile: { titleKey: "swim.profile.title", beside: true, mount },
  dated: {
    parts: ["swim"],
    words: {
      title: "swim.history.title", help: "swim.history.help", none: "swim.history.none", add: "swim.history.add",
      dialogAdd: "swim.history.dialog_add", dialogEdit: "swim.history.dialog_edit", empty: "swim.history.empty",
      saved: "swim.history.saved", deleteTitle: "swim.history.delete_title", deleted: "swim.history.deleted",
      impactNone: "swim.history.impact_none",
    },
    /** What another tab says of a date that has values of this one. */
    theirs: () => "swim.history.also",
    groups: () => [{ titleKey: "swim.history.values", fields: [{
      path: "swim.css", part: "swim.css", label: t("swim.css.label"), fmt: (v) => cssShown(v, profilePool().unit),
      unit: () => t("swim.css.per", { unit: profilePool().unit }), invalid: "swim.history.bad_css", control: datedCss,
    }] }],
  },
  data: { load },
};
