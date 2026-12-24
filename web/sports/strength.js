// Strength on screen (WP17 M2b, docs/user-guide.md#strength-bike-swim): exercise lines that open in place, rounds,
// rests, a typed duration, My exercises with Garmin's matches. The parts are in strength/: data.js (the sport's data
// and the words of a line), search.js (the exercise box and the match chooser), lines.js (the builder's and the day
// editor's lines), preview.js (what the watch gets), done.js (a done session, set by set) and pages.js (Profile and
// Settings sections).

import { h } from "../components/dom.js";
import { t } from "../i18n.js";
import { durationInput } from "../components/inputs.js";
import { field } from "../components/fields.js";
import { KEY, load, extras, commit, saved, useStored, plainText, defaultRest, restValueText } from "./strength/data.js";
import { left, enter, forget, watch } from "./typed/state.js";
import { row, editor, add, restInput } from "./strength/lines.js";
import { list, frozen } from "./strength/preview.js";
import { profile, settings } from "./strength/pages.js";
import { table } from "./strength/done.js";

/** The whole workout's own fields: a typed duration (else the estimate) and the rest between sets of its lines. */
function workoutFields(ed) {
  const duration = durationInput({ value: ed.item.duration, ariaKey: "strength.workout.duration", onInput: (v) => ed.set({ duration: v }) });
  const rest = restInput({ value: ed.item.rest, label: t("strength.workout.rest"),
    placeholder: t("strength.workout.rest_default", { rest: restValueText(defaultRest(null)) }),
    takes: (v) => v !== "none", helpKey: "strength.rest.help_lap", onValue: (v) => ed.set({ rest: v }) });
  const estimate = h("p", { class: "small muted", dataset: { role: "estimate" } });
  ed.onPreview((res) => {
    const sec = res ? res.estimate_sec : null;
    duration.estimate(sec);
    const min = sec ? Math.max(1, Math.round(sec / 60)) : null;
    estimate.textContent = min ? t("strength.workout.estimate", { value: `${Math.floor(min / 60)}:${String(min % 60).padStart(2, "0")}` }) : "";
  });
  const length = field({ labelKey: "strength.workout.duration", control: duration, path: "duration" });
  length.append(estimate);
  const between = field({ labelKey: "strength.workout.rest", control: rest, path: "rest" });
  watch(ed, "workout|duration", duration);
  watch(ed, "workout|rest", rest);
  return [length, between];
}

/** A line dragged into a round has no sets and no rest of its own there; they are back when it is dragged out again
 *  before a save. */
const aside = new WeakMap();                // a line in a round -> {sets, rest} it had outside
function moved(b, round) {
  if (b.kind !== "exercise") return;
  if (!round) { Object.assign(b, aside.get(b)); aside.delete(b); return; }
  const { sets, rest } = b;
  const had = Object.fromEntries(Object.entries({ sets, rest }).filter(([, v]) => v !== null && v !== undefined));
  if (Object.keys(had).length) aside.set(b, had);
  delete b.sets;
  delete b.rest;
}

export const strength = {
  key: KEY,
  words: {
    stepKind: "enum.sport.strength",
    refusedNest: "strength.words.refused_nest",
    noBlocks: "strength.no_blocks",
    blocksHelp: "strength.blocks_help",
    addInside: "strength.words.add_inside",
    repeatKind: "strength.words.round",
    reps: "strength.words.rounds",
    skipLast: "strength.words.skip_last",
    frozenHelp: "strength.frozen_help",
    quickAddPlaceholder: "strength.quick_add.placeholder",
    quickAddHelp: "strength.quick_add.help",
  },
  blocks: {
    collapsed: true,
    addAfter: false,                        // a line goes at the end (before the cool-down), a round's line in the round
    text: (b, at) => plainText(b, !!(at && at.parent)),
    row,
    editor,
    newRepeat: () => [{ kind: "step", type: "Rest", ends: "Time", time: "1:00" }],
    add,
    extras,
    commit,
    saved,
    typing: { left, forget, enter: async (ed) => { const ok = await enter(ed); if (ok) useStored([...ed.blocks()]); return ok; } },
    // a round holds lines and rests; a line in it has no sets and no rest of its own
    dragInto: (b) => b.kind === "exercise" || (b.kind === "step" && b.type === "Rest"),
    moved,
  },
  workout: { keep: ["duration", "rest"], namePattern: false, previewAt: false, fields: workoutFields },
  day: { phases: false, replacesPhases: true, removable: () => true, frozen },
  done: { table, rowsMissing: "strength.done.not_read", fetchHelp: "strength.done.fetch_help" },
  preview: { list },
  data: { load },
  profile,
  settings,
};
