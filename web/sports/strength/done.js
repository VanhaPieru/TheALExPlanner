// A done strength session, set by set (docs/planned-vs-done.md#strength): one row per exercise line of the plan, its sets in
// the order they were done. Nothing is judged: 8 / 8 / 6 against 3 × 8 says it. The rows are the record's `lines`
// (alex/sports/strength_done.py); sets that don't fit the plan, or have none, are listed one by one.

import { h } from "../../components/dom.js";
import { t, fmtNumber } from "../../i18n.js";
import { clock } from "./preview.js";

const DASH = "—";
const kilos = (kg) => `${fmtNumber(kg, 2)} kg`;

/** What the plan asked for: "3 × 8 · 20 kg", "2 × 0:40", "8 reps". */
function planned(p) {
  const amount = p.reps ? (p.sets > 1 ? fmtNumber(p.reps) : t("done.reps", { count: p.reps }))
    : p.s ? clock(p.s) : p.m ? `${fmtNumber(p.m)} ${t("strength.unit.m")}` : null;
  const size = !amount ? t("done.sets", { count: p.sets }) : p.sets > 1 ? `${p.sets} × ${amount}` : amount;
  return [size, p.load].filter(Boolean).join(" · ");
}

const uncounted = (text) => h("span", { title: t("strength.done.not_counted") }, text);

/** The reps of each set, or the times of a timed one: "8 / 8 / 6"; "3 sets" when the watch counted none of them. */
function amounts(line) {
  const timed = !!(line.planned && line.planned.s);
  if (!line.sets.length) return t("done.step_not_run_any");
  if (!timed && !line.sets.some((s) => s.reps)) return uncounted(t("done.sets", { count: line.sets.length }));
  return line.sets.map((s, i) => [i ? " / " : null, timed ? (s.s ? clock(s.s) : DASH) : s.reps ? fmtNumber(s.reps) : uncounted(DASH)]);
}

/** The weight of the sets: once when it is the same, else set by set; "" without one. */
function load(line) {
  const kg = line.sets.map((s) => s.kg ?? null);
  if (kg.every((v) => v === null)) return "";
  return kg.every((v) => v === kg[0]) ? kilos(kg[0]) : `${kg.map((v) => (v === null ? DASH : fmtNumber(v, 2))).join(" / ")} kg`;
}

function lineTable(lines) {
  const loads = lines.map(load);
  const loaded = loads.some(Boolean);                                   // a column without a value isn't shown
  const col = (key, cls = null) => h("th", { scope: "col", class: cls }, t(key));
  return h("div", { class: "table-wrap" }, h("table", { class: "done-steps done-lines small", dataset: { role: "lines" } },
    h("thead", null, h("tr", null, col("strength.done.exercise"), col("done.cmp.planned"), col("done.cmp.done"),
      loaded ? col("strength.done.load", "load") : null, col("strength.done.sets", "num"))),
    h("tbody", null, lines.map((x, i) => h("tr", { dataset: { line: x.other ? "other" : String(x.i) } },
      h("th", { scope: "row" }, x.other ? t("strength.done.other") : x.name,
        !x.other && x.planned.per_side ? h("span", { class: "muted" }, `, ${t("strength.text.each_side")}`) : null),
      h("td", null, x.other ? "" : planned(x.planned)),
      h("td", null, amounts(x), loads[i] ? h("span", { class: "done-load" }, loads[i]) : null),     // under it in a narrow window
      loaded ? h("td", { class: "load" }, loads[i]) : null,
      h("td", { class: "num" }, x.other ? String(x.sets.length) : t("strength.done.of", { done: x.sets.length, planned: x.of })))))));
}

/** "Set 1 · 8 reps · 20 kg", or its time when the watch counted no reps. */
const setList = (lines) => h("ol", { class: "done-sets small", dataset: { role: "sets" } }, lines.map((x, i) => {
  const [s] = x.sets;
  return h("li", null, [t("strength.done.set", { n: i + 1 }), s.reps ? t("done.reps", { count: s.reps }) : s.s ? clock(s.s) : null, load(x)].filter(Boolean).join(" · "));
}));

/** The sets of a done session (web/sports/ `done.table`); null when they were never read. */
export function table(record) {
  const { lines } = record;
  if (!lines || !lines.length) return null;
  const alone = record.alignment === "sets_only";
  const small = (key, role) => h("p", { class: "small muted", dataset: { role } }, t(key));
  return h("div", { class: "done-strength" },
    !alone ? null : record.planned ? small("strength.done.sets_only", "sets-only") : h("h4", { class: "done-laps-title" }, t("strength.done.sets")),
    alone ? setList(lines) : lineTable(lines),
    lines.some((x) => x.load_unknown) ? small("strength.done.load_unknown", "load-unknown") : null);
}
