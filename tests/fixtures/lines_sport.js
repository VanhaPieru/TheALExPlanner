// A made-up sport's screens (WP17 M1b), served as web/sports/lines.js by tests/test_web_e2e_sport_hooks.py: it uses every
// hook of web/sports/index.js once, the way strength will (lines that open in place, rounds, several lines at once, a
// typed duration, its own data and pages). Its server half is LinesSport in that test file.

import { h } from "../components/dom.js";
import { t } from "../i18n.js";
import * as api from "../api.js";
import { on } from "../state.js";
import { numberInput, paceInput, textInput, durationInput } from "../components/inputs.js";
import { field } from "../components/fields.js";
import { addButton, sportData } from "./index.js";

const KEY = "fake";
const names = () => sportData(KEY) || [];
const line = (note, reps = 10) => ({ kind: "drill", reps, note });
const later = (value) => new Promise((resolve) => setTimeout(() => resolve(value), 30));

/** The search box of a line: a typed name is looked up (later, like a server's answer), a pick sets two fields at once. */
function nameBox(b, at, ed) {
  const hits = h("span", { dataset: { role: "hits" } });
  const box = textInput({ value: at.typed.note, placeholder: (at.library || {}).note, ariaLabel: "Line name", onInput: async (v) => {
    const found = (await later(names())).filter((n) => v && n.toLowerCase().includes(v.toLowerCase()));
    hits.replaceChildren(...found.map((n) => h("button", { type: "button", dataset: { pick: n }, onclick: () => {
      ed.patch(b, { note: n, reps: 15 });
      box.set(n);
      reps.set(15);
    } }, n)));
  } });
  const reps = numberInput({ value: at.typed.reps, placeholder: (at.library || {}).reps, min: 1, integer: true, ariaLabel: "Amount",
    onInput: (v) => ed.patch(b, { reps: v }) });
  // a day may change the amount, not the name
  return h("div", { class: "row block-edit", dataset: { role: "line-editor", inRound: String(!!at.parent) } }, ed.day ? null : [box.el, hits], reps.el);
}

export const lines = {
  key: KEY,
  words: { addRepeat: "test.add_round", repeatKind: "test.round", reps: "test.rounds", addInside: "test.in_round" },
  blocks: {
    collapsed: true,
    text(b, at) {
      if (b.kind === "repeat") return `${b.reps} rounds of ${at.item.name || "?"}`;
      if (b.kind !== "drill") return null;
      const known = names().includes(b.note) ? "" : " (new)";
      return `${b.note || "?"} ${at.parent ? "" : "3 x "}${b.reps ?? "?"}${known}`;
    },
    editor: (b, at, ed) => (b.kind === "drill" ? nameBox(b, at, ed) : null),
    newRepeat: () => [line("Squat"), line("Row", 8)],
    add: (ed, into) => [
      addButton("add-line", "+ Line", () => ed.add([line("Squat")], into)),
      into ? null : addButton("add-round", t(ed.ui.words.addRepeat), () => ed.add([{ kind: "repeat", reps: 3, skip_last: false, blocks: ed.ui.blocks.newRepeat(ed.ui) }])),
      into ? null : addButton("paste-lines", "Paste lines", () => ed.add([line("Press"), line("Plank", 30), line("Row")])),
    ],
  },
  workout: {
    keep: ["duration", "rest"],
    namePattern: false,
    fields(ed) {
      const duration = durationInput({ value: ed.item.duration, ariaLabel: "Length", onInput: (v) => ed.set({ duration: v }) });
      const rest = paceInput({ value: ed.item.rest, ariaLabel: "Rest", onInput: (v) => ed.set({ rest: v }) });
      ed.onPreview((res) => duration.estimate(res && res.est_duration_sec));
      return [field({ label: "Length", control: duration, path: "duration" }), field({ label: "Rest", control: rest, path: "rest" })];
    },
  },
  preview: { step: (s, res) => h("span", { dataset: { role: "mark" } }, `on the watch: ${res.name}`) },
  data: { load: async () => (await api.get("/api/zones")).filter((r) => r.zone.sport === KEY).map((r) => r.zone.name) },
  profile: {
    titleKey: "test.round",
    mount(el) {
      const draw = () => { el.textContent = `Names: ${names().join(", ")}`; };
      draw();
      return on("sport-data", draw);
    },
  },
  settings: {
    mount(el, page) {
      el.append(h("button", { type: "button", dataset: { action: "save-rest" }, onclick: () => page.save((x) => { x.rest_between_sets = "1:30"; }) },
        `Week from ${page.get().week_starts || "Mon"}`));
    },
  },
};
