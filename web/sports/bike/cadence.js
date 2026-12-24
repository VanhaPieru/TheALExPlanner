// A ride's cadence on a step or on a set's segment (docs/sports/bike.md#targets,
// docs/user-guide.md#strength-bike-swim): "+ Cadence" until there is one, then "Cadence [85] to [95] rpm". The item
// only ever takes a whole range (or nothing): while the boxes hold anything else, what is typed stays here, is put back
// after a redraw, counts as unsaved and stops a save (web/sports/index.js blocks.typing).

import { h } from "../../components/dom.js";
import { t } from "../../i18n.js";
import { setLocalIssue, decimalComma } from "../../components/inputs.js";

export const LIMITS = { min: 30, max: 200 };

const states = new WeakMap();               // ed -> Map(key -> {low, high (the text typed), show(), el})
const of = (ed) => { if (!states.has(ed)) states.set(ed, new Map()); return states.get(ed); };
const present = (v) => v !== null && v !== undefined;

const commas = new WeakMap();               // box -> its decimalComma
/** "85" -> 85; null when empty; undefined when it is no cadence. */
function read(input) {
  const raw = input.value.trim();
  if (raw === "") return input.validity.badInput ? undefined : null;
  if (commas.get(input)()) return undefined;
  const n = Number(raw);
  return Number.isInteger(n) && n >= LIMITS.min && n <= LIMITS.max ? n : undefined;
}

/** What stops these two boxes from being a range: [the box to show it at, the message], or null. */
function problem(low, high) {
  const a = read(low);
  const b = read(high);
  if (a === null && b === null) return null;
  const range = t("common.invalid_number_range", LIMITS);
  if (a === undefined) return [low, range];
  if (b === undefined) return [high, range];
  if (a === null || b === null) return [a === null ? low : high, t("bike.cadence.both")];
  return a > b ? [high, t("bike.cadence.order")] : null;
}

/** The control for `target` (a step block, or a set's segment). `key` names it in the editor's typed values: the block's
 *  id, or the segment itself. `path` is where the server's messages about it go; `open` shows the boxes at once.
 *  `from`: the library's cadence behind a plan day's or session's block: empty boxes mean that one, so there is no "×". */
export function cadenceField(ed, target, { key, path, open = false, from = null }) {
  const map = of(ed);
  const holder = h("span", { class: "cadence", dataset: { role: "cadence" } });
  const was = map.get(key);
  const value = target.cadence || null;

  const draw = (focus) => {
    const box = (which, text) => h("input", { type: "number", inputmode: "numeric", step: 1, min: LIMITS.min, max: LIMITS.max, class: "num-input",
      value: text ?? "", placeholder: from ? from[which] : null, "aria-label": t(`bike.cadence.${which}`), dataset: { cadence: which } });
    const state = map.get(key);
    const now = target.cadence || null;
    const low = box("low", state ? state.low : now && now.low);
    const high = box("high", state ? state.high : now && now.high);
    for (const input of [low, high]) commas.set(input, decimalComma(input));
    const wrap = h("span", { class: "cadence-field", dataset: { field: path } },
      h("span", { class: "small" }, t("bike.cadence.label")), low, h("span", { class: "small muted" }, t("bike.cadence.to")), high,
      h("span", { class: "suffix small muted" }, t("bike.cadence.rpm")),
      from ? null : h("button", { type: "button", class: "btn small", dataset: { action: "remove-cadence" }, "aria-label": t("bike.cadence.remove"), title: t("bike.cadence.remove") }, "×"),
      h("span", { class: "field-issues" }));
    const show = () => {
      const bad = problem(low, high);
      for (const input of [low, high]) setLocalIssue(input, null);
      if (bad) setLocalIssue(bad[0], bad[1]);
      return bad;
    };
    const look = () => {
      const bad = problem(low, high);
      if (bad) {
        map.set(key, { low: low.value, high: high.value, show, el: wrap });
        // while typing only an earlier message goes; a new one waits until the boxes are left
        for (const input of [low, high]) if (input !== bad[0]) setLocalIssue(input, null);
      } else {
        map.delete(key);
        show();
        const a = read(low);
        ed.patch(target, { cadence: a === null ? null : { low: a, high: read(high) } });
      }
      ed.typing();
    };
    for (const input of [low, high]) input.addEventListener("input", look);
    wrap.addEventListener("focusout", (ev) => { if (!wrap.contains(ev.relatedTarget) && wrap.isConnected) show(); });
    const remove = wrap.querySelector("button");
    if (remove) remove.addEventListener("click", () => {
      map.delete(key);
      low.value = high.value = "";
      ed.patch(target, { cadence: null });
      ed.typing();
      holder.textContent = "";
      holder.appendChild(add);
      add.focus();
    });
    holder.textContent = "";
    holder.appendChild(wrap);
    if (state) {
      state.show = show;
      state.el = wrap;
      queueMicrotask(show);                  // once the field is in its place
    }
    if (focus) low.focus();
  };

  const add = h("button", { type: "button", class: "btn small quiet", dataset: { action: "add-cadence" }, onclick: () => draw(true) }, t("bike.cadence.add"));
  if (open || was || (value && present(value.low))) draw(false);
  else holder.appendChild(add);
  return holder;
}

/** The blocks.typing hook. */
export const typing = {
  left: (ed) => of(ed).size > 0,
  async enter(ed) {
    for (const [key, state] of of(ed)) {
      if (!state.el.isConnected && typeof key === "string") ed.open(key);       // its line was closed since
      const now = of(ed).get(key);
      if (!now) continue;
      const bad = now.show();
      if (bad) { bad[0].focus(); return false; }
    }
    return true;
  },
  forget(ed, id) {
    if (id === undefined || id === null) states.delete(ed);
    else of(ed).delete(id);
  },
};
