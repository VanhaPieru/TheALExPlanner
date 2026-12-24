// A made-up sport told in metres (WP17 M6), served as web/sports/pool.js by tests/test_web_e2e_shared_lines.py: its lines
// are typed (web/sports/typed/), its zones are a pace from the CSS or an effort, some of its workouts stay in the app. Its
// server half is PoolLines in that test file.

import { h } from "../components/dom.js";
import { fmtDuration } from "../i18n.js";
import { numberInput } from "../components/inputs.js";
import { addButton } from "./index.js";
import { typedLines, readSportLines, lineField } from "./typed/lines.js";
import { left, enter, forget, watch } from "./typed/state.js";

const KEY = "fake";
const typing = typedLines({
  words: { placeholder: "test.line_placeholder", label: "test.line", inRound: "test.line_in", unread: "test.unread", pasteHelp: "test.paste_help" },
  read: (text, ed) => readSportLines(KEY, text, { pool: ed.item.pool }),
});

function editor(b, at, ed) {
  if (b.kind === "repeat") return h("div", { class: "block-edit" }, typing.addBox(ed, b).el);
  if (b.kind !== "swim") return null;
  const length = numberInput({ value: at.typed.length, placeholder: (at.library || {}).length, min: 1, refuseText: true, ariaLabel: "Length",
    onInput: (v) => { if (v !== undefined) ed.patch(b, { length: v }); } });
  length.input.dataset.autofocus = "";
  const el = h("div", { class: "block-edit", dataset: { role: "line-editor" } }, lineField("test.length", length, "sx-f-num"));
  watch(ed, `${b.id}|length`, length);
  return typing.keys(el, b, at, ed);
}

export const pool = {
  key: KEY,
  words: { planOnly: "test.plan_only" },
  blocks: {
    collapsed: true,
    text: (b) => (b.kind === "repeat" ? `${b.reps} rounds` : b.kind === "swim" ? `${b.reps > 1 ? `${b.reps} x ` : ""}${b.length} m ${b.target || ""}`.trim() : null),
    editor,
    typing: { left, enter, forget },
    newRepeat: () => [{ kind: "swim", length: 50 }],
    add(ed, into) {
      const box = typing.addBox(ed, into);
      if (into) return [box.el];
      const paste = typing.paste(ed, box);
      return [h("div", { class: "sx-add" }, box.el, h("div", { class: "row tight" },
        addButton("add-round", "+ Round", () => ed.add([{ kind: "repeat", reps: 3, skip_last: false, blocks: [{ kind: "swim", length: 50 }] }])), paste.button), paste.slot)];
    },
  },
  workout: { keep: ["pool", "open_water", "duration"], previewAt: false },
  day: { fields: (workout) => (workout && workout.open_water ? ["duration"] : []) },
  headline: (a) => [`${Math.round(a.distance_m ?? a.distance_km * 1000)} m`, fmtDuration(a.duration_s)].join(" · "),
  zones: { titleKey: "test.zones", mode: (p) => (p.swim || {}).zone_mode || "css" },
};
