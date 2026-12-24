// Set picker with params (Sets / Reps / Length / Unit / Recovery %), for workout blocks (WP8), day overrides (WP9),
// plan days (WP10) and the set builder's sample values (WP7). Frozen after WP5; WP7 added the per-use params of
// D-W96 (recovery_km, recovery_time, recovery_lap_km, between_sets) and `paramsFor(set)`, which shows only the one
// recovery param that matches the set's own recovery (D-W110).
//
// Params follow the data model (`Params`): every value is optional, a blank one means "the default" (the library
// block's value on a day, the pattern's default in the library). Pass those defaults as `placeholders` so the
// blank fields show what applies. Issues map through data-field="<path>params.<name>" (e.g. "blocks.b3.params.reps").

import { h } from "./dom.js";
import { t, enumLabel, fmtNumber } from "../i18n.js";
import { field } from "./fields.js";
import { sportInfo } from "../state.js";
import { numberInput, paceInput, selectInput, unitPicker } from "./inputs.js";
import { distInputValue } from "../units.js";

export const PARAM_NAMES = ["sets", "reps", "length", "unit", "recovery_pct", "recovery_km", "recovery_time", "recovery_lap_km", "between_sets"];

/** The params that mean something for this set: the common ones, the one recovery param of its own recovery kind
 *  (none when it has no recovery), and the rest between its sets. */
export function paramsFor(set) {
  const seg = (set && set.segments && set.segments[0]) || {};
  // recovery kind -> param name comes from the sport module (GET /api/sports/{sport}, loaded with the workspace)
  const rec = seg.recovery ? sportInfo(set && set.sport).recovery_params[seg.recovery.by] : null;
  return ["sets", "reps", "length", "unit", ...(rec ? [rec] : []), "between_sets"];
}

/** The defaults a pattern set gives its params (shown as placeholders): unit and recovery % of its first segment. */
export function patternDefaults(set) {
  const seg = (set && set.segments && set.segments[0]) || {};
  const out = {};
  if (set && set.sets && set.sets !== 1) out.sets = set.sets;
  if (seg.reps) out.reps = seg.reps;
  if (seg.length) out.length = seg.length;
  if (seg.unit) out.unit = seg.unit;
  const r = seg.recovery;
  if (r) {
    const has = (v) => v !== null && v !== undefined;
    if (r.by === "% of rep" && has(r.pct)) out.recovery_pct = r.pct;
    if (r.by === "Distance" && has(r.km)) out.recovery_km = r.km;
    if (r.by === "Time" && r.time) out.recovery_time = r.time;
    if (r.by === "Lap button" && has(r.lap_km)) out.recovery_lap_km = r.lap_km;
  }
  if (set && set.between_sets) out.between_sets = set.between_sets;
  return out;
}

/** A short description of a set from its definition: "2 × (1200 m + 800 m + 800 m)", "pattern". */
export function setSummary(set) {
  if (!set) return "";
  if (set.pattern) return t("sets.badge.pattern");
  const segs = (set.segments || []).map((s) => t("sets.summary.segment", {
    reps: s.reps ?? "–", length: s.length !== null && s.length !== undefined ? fmtNumber(s.length, 2) : "–", unit: enumLabel("unit", s.unit || "m"),
  }));
  const body = segs.join(" + ");
  return set.sets && set.sets > 1 ? t("sets.summary.sets", { sets: set.sets, body }) : body;
}

/**
 * paramsEditor({value: Params, placeholders: Params, path: "blocks.b3." (prefix of data-field), show: PARAM_NAMES,
 * onChange(params), onInput(params), disabled, sport (units come from its module)}) -> control {el, get(), set(params), setPlaceholders(p), valid()}.
 * get() returns only the values typed (null when none).
 */
export function paramsEditor(o = {}) {
  const show = o.show || PARAM_NAMES;
  const ph = (name) => {
    const v = (o.placeholders || {})[name];
    if (v === undefined || v === null) return "";
    if (name === "recovery_lap_km") return String(distInputValue(v));      // QoL-15: the lap estimate in km or mi
    // the recovery distance stays km in both modes, like the Sets editor (language-and-units.md#units, Fix pack 2 m3)
    return name === "unit" ? enumLabel("unit", v) : String(v);
  };
  const ctls = {};
  const fire = (cb) => () => { if (cb) cb(get()); };
  const make = {
    sets: () => numberInput({ min: 1, max: 50, integer: true, placeholder: ph("sets"), ariaKey: "params.sets" }),
    reps: () => numberInput({ min: 1, max: 200, integer: true, placeholder: ph("reps"), ariaKey: "params.reps" }),
    length: () => numberInput({ min: 0, max: 100000, placeholder: ph("length"), ariaKey: "params.length" }),
    unit: () => unitPicker({ units: sportInfo(o.sport).units.length ? sportInfo(o.sport).units : undefined, allowEmpty: true, emptyLabel: ph("unit") ? t("params.default", { value: ph("unit") }) : "—" }),
    recovery_pct: () => numberInput({ min: 0, max: 200, placeholder: ph("recovery_pct"), suffix: "%", ariaKey: "params.recovery_pct" }),
    recovery_km: () => numberInput({ min: 0, max: 100, placeholder: ph("recovery_km"), suffixKey: "common.km_unit", ariaKey: "params.recovery_km" }), // metric on purpose (m3)
    recovery_time: () => paceInput({ placeholder: ph("recovery_time") || "m:ss", ariaKey: "params.recovery_time" }),
    recovery_lap_km: () => numberInput({ min: 0, max: 100, placeholder: ph("recovery_lap_km"), distance: true, ariaKey: "params.recovery_lap_km" }),
    between_sets: () => paceInput({ placeholder: ph("between_sets") || "m:ss", ariaKey: "params.between_sets" }),
  };
  const fields = show.map((name) => {
    const c = make[name]();
    ctls[name] = c;
    c.input.addEventListener("change", fire(o.onChange));
    c.input.addEventListener("input", fire(o.onInput));
    if (o.disabled) c.setDisabled(true);
    return field({ labelKey: `params.${name}`, control: c, path: `${o.path || ""}params.${name}` });
  });
  let extras = {};            // typed values this editor doesn't show (another recovery kind): kept, never dropped
  const get = () => {
    const out = { ...extras };
    for (const [name, c] of Object.entries(ctls)) {
      const v = c.get();
      if (v !== null && v !== undefined) out[name] = v;
    }
    return Object.keys(out).length ? out : null;
  };
  const set = (p) => {
    extras = Object.fromEntries(Object.entries(p || {}).filter(([k, v]) => !(k in ctls) && v !== null && v !== undefined));
    for (const [name, c] of Object.entries(ctls)) c.set((p || {})[name] ?? null);
  };
  set(o.value);
  return {
    el: h("div", { class: "params-editor" }, fields),
    get, set,
    valid: () => Object.values(ctls).every((c) => c.valid()),
    setDisabled: (b) => Object.values(ctls).forEach((c) => c.setDisabled(b)),
    setPlaceholders(p) {
      o.placeholders = p || {};
      for (const [name, c] of Object.entries(ctls)) {
        if (name === "unit") c.input.options[0].textContent = ph("unit") ? t("params.default", { value: ph("unit") }) : "—";
        else c.input.placeholder = ph(name) || (name === "recovery_time" || name === "between_sets" ? "m:ss" : "");
      }
    },
    focus: () => { const first = Object.values(ctls)[0]; if (first) first.focus(); },
  };
}

/**
 * setPicker({sets (the library), value: {set, params}, kinds (only these set kinds), placeholders (Params shown in
 * blank fields; default: the chosen pattern's defaults), params: "pattern" (default: shown for pattern sets) |
 * "always" | "never", path (data-field prefix, e.g. "blocks.b3."), allowEmpty, onChange({set, params}), onInput,
 * disabled}) -> control {el, get() -> {set, params}, set(v), setSets(list), valid(), focus()}.
 */
export function setPicker(o = {}) {
  let sets = o.sets || [];
  const options = () => sets
    .filter((s) => !o.kinds || o.kinds.includes(s.kind))
    .map((s) => ({ value: s.id, group: enumLabel("set_kind", s.kind), label: s.pattern ? t("sets.option_pattern", { name: s.name }) : s.name }));
  const summary = h("span", { class: "small muted set-summary" });
  const paramsBox = h("div", { class: "set-params" });
  let params = null;
  const current = () => sets.find((s) => s.id === sel.get()) || null;
  const placeholders = () => o.placeholders || patternDefaults(current());
  const buildParams = (value) => {
    paramsBox.textContent = "";
    params = null;
    const s = current();
    const showParams = o.params === "always" || (o.params !== "never" && s && s.pattern);
    summary.textContent = s && !s.pattern ? setSummary(s) : "";
    if (!showParams) return;
    params = paramsEditor({
      value, sport: s && s.sport, placeholders: placeholders(), path: o.path, disabled: o.disabled, show: o.show || paramsFor(s),
      onChange: () => o.onChange && o.onChange(ctl.get()),
      onInput: () => o.onInput && o.onInput(ctl.get()),
    });
    paramsBox.appendChild(params.el);
  };
  const sel = selectInput({
    options: options(), value: o.value ? o.value.set : null, allowEmpty: !!o.allowEmpty, emptyKey: "sets.picker.choose",
    ariaKey: "sets.picker.label", disabled: o.disabled, id: o.id,
    onChange: () => { buildParams(null); if (o.onChange) o.onChange(ctl.get()); },
  });
  const el = h("div", { class: "set-picker", dataset: o.path ? { field: `${o.path}set` } : undefined },
    h("div", { class: "row" }, sel.el, summary), paramsBox, h("div", { class: "field-issues" }));
  const ctl = {
    el, input: sel.input,
    get: () => ({ set: sel.get(), params: params ? params.get() : null }),
    set(v) { sel.set(v ? v.set : null); buildParams(v ? v.params : null); },
    setSets(list) { sets = list || []; sel.setOptions(options()); buildParams(params ? params.get() : null); },
    setPlaceholders(p) { o.placeholders = p; if (params) params.setPlaceholders(placeholders()); },
    valid: () => !params || params.valid(),
    setDisabled(b) { sel.setDisabled(b); if (params) params.setDisabled(b); },
    focus: () => sel.focus(),
  };
  buildParams(o.value ? o.value.params : null);
  return ctl;
}
