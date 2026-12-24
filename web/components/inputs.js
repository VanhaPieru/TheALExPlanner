// Form controls shared by every view: text, number, HR, pace m:ss, select, checkbox, unit picker. Frozen after WP5.
//
// Every factory returns a *control*:
//   { el,            the element to place (put it in field() from fields.js to get a label and an issue slot)
//     input,         the focusable element (label `for`, aria)
//     get(),         the current value, normalised (null when empty); undefined when the text can't be read
//     set(value),    replace the value (no change event)
//     valid(),       the local syntax check (pace typed as m:ss, number in range); shows its own message
//     setDisabled(b), focus() }
// Common options: id, value, disabled, readOnly (shown and focusable, not editable: read-only screens and the
// read-only lock mode), required, ariaLabel (text) or ariaKey (i18n key), placeholder or
// placeholderKey, onChange(value, control) (fired on "change": blur or Enter, never per keystroke),
// onInput(value, control) (every keystroke, for live previews).
//
// QoL-15 (imperial units, D-W251): numberInput({distance}) and paceInput({perDistance}) / numberInput({perDistance})
// take and give the stored metric values (km, a pace per km, seconds per km) and show and read them in the display
// units (web/units.js). An input whose text wasn't edited gives back exactly the value it was given (so opening and
// saving a 10 km session never turns it into 9.995 km). In metric they behave exactly as before.

import { h, uid } from "./dom.js";
import { t, uiLanguage, enumLabel, fmtNumber, distUnitLabel, paceUnitLabel } from "../i18n.js";
import { isImperial, distInputValue, kmFromDist, perDist, secPerKmFrom, roundTo, paceDisplay, paceFromTyped, MI_KM, RACES, raceOf, otherDistance, distUnit } from "../units.js";

function baseAttrs(o, extra = {}) {
  return {
    id: o.id || uid("in"),
    disabled: !!o.disabled,
    readOnly: !!o.readOnly,
    required: !!o.required,
    "aria-label": o.ariaKey ? t(o.ariaKey) : o.ariaLabel,
    placeholder: o.placeholderKey ? t(o.placeholderKey) : o.placeholder,
    ...extra,
  };
}

/** The control's own message (a syntax problem), shown in the field's issue slot when there is one (`data-issues`: a
 *  field without a path that has its own slot, inside a block's). */
export function setLocalIssue(input, message) {
  const field = input.closest("[data-issues], [data-field], .field");
  const slot = field && field.querySelector(".field-issues");
  if (message) { input.setAttribute("aria-invalid", "true"); input.dataset.refused = ""; } else { input.removeAttribute("aria-invalid"); delete input.dataset.refused; }
  if (!slot) { input.title = message || ""; return; }
  let el = slot.querySelector(".issue-local");
  if (!message) { if (el) el.remove(); return; }
  if (!el) { el = h("p", { class: "field-issue issue-local", role: "alert" }); slot.prepend(el); }
  el.textContent = message;
}

function control(el, input, get, set, valid, o) {
  const c = {
    el, input, get, set, valid,
    setDisabled(b) { input.disabled = !!b; },
    focus() { input.focus(); },
  };
  if (o.onChange) input.addEventListener("change", () => { if (c.valid()) o.onChange(c.get(), c); });
  if (o.onInput) input.addEventListener("input", () => { if (c.valid(true)) o.onInput(c.get(), c); });
  return c;
}

// ----------------------------------------------------------------------------- text
export function textInput(o = {}) {
  const input = h("input", baseAttrs(o, { type: o.type || "text", value: o.value ?? "", autocomplete: "off", maxlength: o.maxlength }));
  return control(input, input,
    () => { const v = input.value.trim(); return v === "" ? null : v; },
    (v) => { input.value = v ?? ""; },
    () => true, o);
}

export function textArea(o = {}) {
  const input = h("textarea", baseAttrs(o, { rows: o.rows || 2, maxlength: o.maxlength }));
  input.value = o.value ?? "";
  return control(input, input,
    () => { const v = input.value; return v.trim() === "" ? null : v; },
    (v) => { input.value = v ?? ""; },
    () => true, o);
}

// ----------------------------------------------------------------------------- numbers
/**
 * A decimal comma in a number box, typed or pasted, whatever the browser's language: a browser in English drops it from
 * a type="number" ("2,5" -> 25), so it goes in as a point. In English "1,000" can mean 1 or 1000: it is refused, never
 * guessed. In French a comma is always a decimal sign (thousands take a space).
 * -> the message about what the box holds then, or null. forget(): the box got another value.
 */
export function decimalComma(input) {
  // data-comma: the decimal sign in the box was a comma (on the element, for typedText)
  let extra = false;                      // and another one came after it
  input.addEventListener("beforeinput", (ev) => {
    const typed = ev.data ?? (ev.dataTransfer ? ev.dataTransfer.getData("text") : null);
    if (!typed) return;
    if (!typed.includes(",")) { if (typed.includes(".")) delete input.dataset.comma; return; }
    ev.preventDefault();
    const text = typed.replace(/\s/g, "");
    if (!/^[+-]?\d*,\d*$/.test(text)) { setLocalIssue(input, t("common.not_pasted", { text: typed.trim() })); return; }
    const before = input.value;
    input.dataset.comma = "";
    const put = text.replace(",", ".");
    document.execCommand("insertText", false, put);
    extra = before.includes(".") && input.value === before && put !== before;
  });
  input.addEventListener("input", (ev) => { if (!input.value.includes(".") || /^(delete|history)/.test(ev.inputType || "")) extra = false; });
  const issue = () => {
    const raw = input.value.trim();
    if (extra) return t("common.invalid_number");
    if (uiLanguage() === "fr" || !("comma" in input.dataset) || !/^[+-]?[1-9]\d{0,2}\.\d{3}$/.test(raw)) return null;
    return t("common.comma_two_ways", { text: raw.replace(".", ","), whole: raw.replace(".", ""), decimal: String(Number(raw)) });
  };
  issue.forget = () => { delete input.dataset.comma; extra = false; };
  return issue;
}

/** What is typed in a box, and the same put back in another one (a form drawn again), a comma still a comma. */
export const typedText = (input) => ("comma" in input.dataset ? input.value.replace(".", ",") : input.value);
export function putTyped(input, text) {
  const comma = input.type === "number" && text.includes(",");
  input.value = comma ? text.replace(",", ".") : text;
  if (comma) input.dataset.comma = ""; else delete input.dataset.comma;
}

/**
 * numberInput({value, min, max, step, integer, suffix (text) or suffixKey, allowEmpty = true,
 *              distance (QoL-15: value, min and max in km, shown and typed in km or mi, with the unit as suffix),
 *              perDistance (QoL-15: seconds per km, shown and typed per km or per mile, whole seconds)})
 * get() -> number | null (empty) | undefined (not a number / out of range; also a text the browser hides as "" because
 * it isn't one). A distance or per-distance input gives km
 * or seconds per km, whatever the display units.
 */
export function numberInput(o = {}) {
  // the display conversion: metric is the identity; in miles a distance shows to 2 decimals and reads back as km to
  // 3 decimals, seconds per km show as whole seconds per mile and read back to 0.1 s per km
  const conv = isImperial() && (o.distance || o.perDistance);
  const show = (v) => (v === null || v === undefined || v === "" ? "" : !conv ? v
    : o.distance ? distInputValue(v) : Math.round(perDist(v)));
  const store = (n) => (!conv ? n : o.distance ? kmFromDist(n) : secPerKmFrom(n));
  // a bound in the display unit is rounded inwards (Fix pack 2 m4): the minimum up, the maximum down, so a value that
  // passes the field check is never outside the km (or s per km) range the server checks (0.01 km is 0.01 mi, not 0)
  const inward = (x, up, places) => {
    const f = 10 ** places;
    return up ? Math.floor(x * f + 1e-9) / f : Math.ceil(x * f - 1e-9) / f;
  };
  const bound = (v, up) => (v === undefined || !conv ? v : o.distance
    ? inward(v / MI_KM, up, 2) : inward(perDist(v), up, 0));
  const min = bound(o.min, false);
  const max = bound(o.max, true);
  let given = o.value;                    // the value given (km / s per km): returned while the text is unchanged
  let shownText = String(show(o.value));
  const input = h("input", baseAttrs(o, {
    type: "number", inputmode: o.integer ? "numeric" : "decimal", min, max, step: o.step ?? (o.integer ? 1 : "any"),
    value: show(o.value), class: "num-input",
  }));
  const suffix = o.suffixKey ? t(o.suffixKey) : (o.suffix ?? (o.distance ? distUnitLabel() : undefined));
  const el = suffix ? h("span", { class: "with-suffix" }, input, h("span", { class: "suffix" }, suffix)) : input;
  const commaIssue = decimalComma(input);
  const read = () => {
    const raw = input.value.trim();
    if (raw === "") return input.validity.badInput ? undefined : null;
    if (commaIssue()) return undefined;
    const n = Number(raw);
    if (!Number.isFinite(n)) return undefined;
    if (o.integer && !Number.isInteger(n)) return undefined;
    if (min !== undefined && n < min) return undefined;
    if (max !== undefined && n > max) return undefined;
    if (conv && raw === shownText && given !== null && given !== undefined && given !== "") return given;
    return store(n);
  };
  const valid = (quiet) => {
    const v = read();
    let msg = null;
    if (v === undefined || (v === null && o.allowEmpty === false)) {
      msg = commaIssue() || ((min !== undefined && max !== undefined)
        ? t("common.invalid_number_range", { min: fmtNumber(min, 2), max: fmtNumber(max, 2) })
        : t("common.invalid_number"));
    }
    if (!quiet || !msg) setLocalIssue(input, msg);
    return !msg;
  };
  input.addEventListener("blur", () => valid());
  return control(el, input, read, (v) => { given = v; commaIssue.forget(); shownText = String(show(v)); input.value = show(v); setLocalIssue(input, null); }, valid, o);
}

/** Seconds per distance (a pace offset or tolerance): seconds per km, shown and typed per km or per mile (QoL-15). */
export function secondsPerDistInput(o = {}) {
  return numberInput({ suffix: "s", ...o, perDistance: true });
}

/** Heart rate in bpm (integer, 30-250 by default). */
export function hrInput(o = {}) {
  return numberInput({ min: 30, max: 250, integer: true, suffixKey: "common.bpm", ...o });
}

/** A percentage (e.g. a recovery % or an HR %): 0-200 by default, decimals allowed. */
export function pctInput(o = {}) {
  return numberInput({ min: 0, max: 200, suffix: "%", ...o });
}

// ----------------------------------------------------------------------------- pace / duration m:ss
/** Seconds -> "m:ss" (or "h:mm:ss" with hours). */
export function formatMmss(sec, hours = false) {
  if (sec === null || sec === undefined || !Number.isFinite(sec)) return "";
  const s = Math.round(sec);
  if (hours && s >= 3600) {
    return `${Math.floor(s / 3600)}:${String(Math.floor((s % 3600) / 60)).padStart(2, "0")}:${String(s % 60).padStart(2, "0")}`;
  }
  return `${Math.floor(s / 60)}:${String(s % 60).padStart(2, "0")}`;
}

/**
 * Read a typed pace or duration: "4:25", "4.25", "4,25", "425" -> 265 s; with hours "3:35:10".
 * Returns seconds, or null when the text can't be read.
 */
export function parseMmss(text, hours = false) {
  let s = String(text ?? "").trim().replace(/[.,]/g, ":").replace(/\s+/g, "");
  if (/^\d{3,4}$/.test(s)) s = `${s.slice(0, -2)}:${s.slice(-2)}`;
  let m = /^(\d{1,3}):([0-5]\d)$/.exec(s);
  if (m) return Number(m[1]) * 60 + Number(m[2]);
  if (hours) {
    m = /^(\d{1,2}):([0-5]\d):([0-5]\d)$/.exec(s);
    if (m) return Number(m[1]) * 3600 + Number(m[2]) * 60 + Number(m[3]);
  }
  return null;
}

/** "4:20-4:30" / "4:20–4:30" -> {low: "4:20", high: "4:30"} (low = the faster pace), else null. */
export function parsePaceRange(text) {
  const parts = String(text ?? "").trim().split(/\s*[-–—]\s*|\s+to\s+/);
  if (parts.length !== 2) return null;
  const a = parseMmss(parts[0]);
  const b = parseMmss(parts[1]);
  if (a === null || b === null) return null;
  return { low: formatMmss(Math.min(a, b)), high: formatMmss(Math.max(a, b)) };
}

/**
 * paceInput({value: "4:25", hours (allow h:mm:ss, race results), allowRange (also accept "4:20-4:30"),
 *            allowEmpty = true, suffix (text) or suffixKey, e.g. "common.per_km",
 *            perDistance (QoL-15: the value is a pace per km as stored, shown and typed per km or per mile, with the
 *            unit as suffix; a pace typed per mile is stored per km with tenths of a second)})
 * get() -> "m:ss" (normalised), {low, high} for a typed range, null when empty, undefined when unreadable.
 * Arrow up / down change it by 1 s (Shift: 10 s) in the unit shown.
 */
export function paceInput(o = {}) {
  const conv = !!o.perDistance && isImperial() && !o.hours;
  const showOne = (v) => (conv && typeof v === "string" ? paceDisplay(v) : v);
  const show = (v) => (v && typeof v === "object" ? `${showOne(v.low)}–${showOne(v.high)}` : (showOne(v) ?? ""));
  let given = o.value;                    // the stored value given: returned while the text is unchanged
  let shownText = String(show(o.value) ?? "");
  const input = h("input", baseAttrs(o, {
    type: "text", inputmode: o.allowRange ? "text" : "numeric", autocomplete: "off", spellcheck: "false",
    value: show(o.value), class: "pace-input", size: o.hours ? 8 : 6,
    placeholder: o.placeholderKey ? t(o.placeholderKey) : (o.placeholder ?? (o.hours ? "h:mm:ss" : "m:ss")),
  }));
  const suffix = o.suffixKey ? t(o.suffixKey) : (o.suffix ?? (o.perDistance ? paceUnitLabel() : undefined));
  const el = suffix ? h("span", { class: "with-suffix" }, input, h("span", { class: "suffix" }, suffix)) : input;
  const storeOne = (sec) => (conv ? paceFromTyped(sec) : formatMmss(sec, !!o.hours));
  const read = () => {
    const raw = input.value.trim();
    if (raw === "") return null;
    if (conv && raw === shownText && given !== null && given !== undefined && given !== "") return given;
    if (o.allowRange && /\d\s*[-–—]\s*\d|\sto\s/.test(raw)) {
      const r = parsePaceRange(raw);
      if (!r || !conv) return r || undefined;
      return { low: storeOne(parseMmss(r.low)), high: storeOne(parseMmss(r.high)) };
    }
    const sec = parseMmss(raw, !!o.hours);
    return sec === null ? undefined : storeOne(sec);
  };
  const valid = (quiet) => {
    const v = read();
    let msg = null;
    if (v === undefined) msg = t(o.hours ? "common.invalid_duration" : (o.allowRange ? "common.invalid_pace_range" : "common.invalid_pace"));
    else if (v === null && o.allowEmpty === false) msg = t("common.required");
    if (!quiet || !msg) setLocalIssue(input, msg);
    return !msg;
  };
  input.addEventListener("blur", () => {
    const v = read();
    if (typeof v === "string") input.value = show(v);      // normalise "425" -> "4:25"
    else if (v && typeof v === "object") input.value = show(v);
    valid();
  });
  input.addEventListener("keydown", (ev) => {
    if (ev.key !== "ArrowUp" && ev.key !== "ArrowDown") return;
    const sec = parseMmss(input.value, !!o.hours);
    if (sec === null) return;
    ev.preventDefault();
    const step = (ev.shiftKey ? 10 : 1) * (ev.key === "ArrowUp" ? 1 : -1);
    input.value = formatMmss(Math.max(0, sec + step), !!o.hours);
    input.dispatchEvent(new Event("input", { bubbles: true }));
  });
  return control(el, input, read, (v) => { given = v; shownText = String(show(v) ?? ""); input.value = show(v) ?? ""; setLocalIssue(input, null); }, valid, o);
}

// ----------------------------------------------------------------------------- select, checkbox
/**
 * selectInput({options: [{value, label, disabled, group}], value, allowEmpty, emptyLabel or emptyKey})
 * Values may be any JSON value (null, numbers, strings); get() returns the value given in `options`.
 * Options with a `group` label are put in <optgroup>s, in first-seen order.
 */
export function selectInput(o = {}) {
  const select = h("select", baseAttrs(o));
  let values = [];
  const fill = (options, value) => {
    select.textContent = "";
    values = [];
    const add = (parent, opt) => {
      values.push(opt.value);
      parent.appendChild(h("option", { value: String(values.length - 1), disabled: !!opt.disabled, title: opt.title }, opt.label));
    };
    if (o.allowEmpty) add(select, { value: null, label: o.emptyKey ? t(o.emptyKey) : (o.emptyLabel ?? "—") });
    const groups = new Map();
    for (const opt of options || []) {
      if (opt.group) {
        if (!groups.has(opt.group)) {
          const g = h("optgroup", { label: opt.group });
          groups.set(opt.group, g);
          select.appendChild(g);
        }
        add(groups.get(opt.group), opt);
      } else add(select, opt);
    }
    setValue(value);
  };
  const setValue = (v) => {
    const i = values.findIndex((x) => x === v || (x !== null && v !== null && typeof x === "object" && JSON.stringify(x) === JSON.stringify(v)));
    select.value = String(i >= 0 ? i : 0);
  };
  fill(o.options, o.value ?? null);
  const c = control(select, select, () => values[Number(select.value)] ?? null, setValue, () => true, o);
  /** Replace the options, keeping the value when it is still offered. */
  c.setOptions = (options, value) => fill(options, value === undefined ? c.get() : value);
  return c;
}

/** checkbox({labelKey or label, checked}) -> control whose get() is a boolean. */
export function checkbox(o = {}) {
  const input = h("input", { type: "checkbox", id: o.id || uid("cb"), checked: !!(o.checked ?? o.value), disabled: !!o.disabled });
  const el = h("label", { class: "check", for: input.id }, input, " ", o.labelKey ? t(o.labelKey) : (o.label ?? ""));
  return control(el, input, () => input.checked, (v) => { input.checked = !!v; }, () => true, o);
}

/** Segmented choice (radio group), e.g. HR / Pace: segmented({options: [{value, label}], value, ariaKey}). */
export function segmented(o = {}) {
  const name = uid("seg");
  const group = h("span", { class: "seg", role: "radiogroup", "aria-label": o.ariaKey ? t(o.ariaKey) : o.ariaLabel });
  const inputs = (o.options || []).map((opt) => {
    const input = h("input", { type: "radio", name, value: String(opt.value), checked: opt.value === o.value, disabled: !!o.disabled, class: "sr-only", id: uid("segopt") });
    group.appendChild(h("label", { for: input.id }, input, h("span", null, opt.label)));
    input._value = opt.value;
    return input;
  });
  const first = inputs.find((i) => i.checked) || inputs[0];
  const c = control(group, first || group,
    () => { const i = inputs.find((x) => x.checked); return i ? i._value : null; },
    (v) => inputs.forEach((i) => { i.checked = i._value === v; }),
    () => true, {});
  c.setDisabled = (b) => inputs.forEach((i) => { i.disabled = !!b; });
  if (o.onChange) inputs.forEach((i) => i.addEventListener("change", () => o.onChange(c.get(), c)));
  return c;
}

// ----------------------------------------------------------------------------- race distance (QoL-15, Q5)
/**
 * raceDistanceInput({value (km), ariaKey, allowEmpty, onChange(km)}): a dropdown of the standard races (web/units.js
 * RACES: 5K, 10K, half marathon, marathon, each its exact distance, shown by name in either units), then "Other…" with
 * a number and a km | mi picker. A stored distance that is no race reopens on Other…, in km when it has at most one
 * decimal, else in mi. get() -> km | null (nothing chosen) | undefined (Other… without a valid number); an untouched
 * Other… gives back exactly the km it was given.
 */
export function raceDistanceInput(o = {}) {
  const OTHER = "__other__";
  const given = o.value ?? null;
  const race = given !== null ? raceOf(given) : null;
  const start = given === null ? null : race ? race.key : OTHER;
  const other = given !== null && !race ? otherDistance(given) : { value: "", unit: distUnit() };
  const fire = () => { if (o.onChange && c.valid()) o.onChange(c.get(), c); };
  const sel = selectInput({
    ariaKey: o.ariaKey || "units.race.distance", allowEmpty: given === null || !!o.allowEmpty, emptyKey: "units.race.choose", value: start,
    options: [...RACES.map((r) => ({ value: r.key, label: t(`units.race.${r.key}`) })), { value: OTHER, label: t("units.race.other") }],
    onChange: () => { draw(); fire(); },
  });
  const num = numberInput({ min: 0.1, step: 0.1, value: other.value, ariaKey: "units.race.other_value", onChange: fire });
  const unit = selectInput({ ariaKey: "units.race.other_unit", value: other.unit, options: [{ value: "km", label: t("common.km_unit") }, { value: "mi", label: t("common.mi_unit") }], onChange: fire });
  const otherBox = h("span", { class: "row tight race-other", dataset: { role: "race-other" } }, num.el, unit.el);
  const el = h("span", { class: "row tight race-distance", dataset: { role: "race-distance" } }, sel.el, otherBox);
  const draw = () => { otherBox.hidden = sel.get() !== OTHER; };
  draw();
  const get = () => {
    const v = sel.get();
    if (v === null) return null;
    if (v !== OTHER) return RACES.find((r) => r.key === v).m / 1000;
    const n = num.get();
    if (n === null || n === undefined) return undefined;
    if (given !== null && !race && n === other.value && unit.get() === other.unit) return given;
    return unit.get() === "mi" ? roundTo(n * MI_KM, 3) : n;
  };
  const c = {
    el, input: sel.input, get,
    set() { /* rebuilt by the views on change */ },
    valid: () => sel.get() !== OTHER || num.valid(),
    setDisabled(b) { sel.setDisabled(b); num.setDisabled(b); unit.setDisabled(b); },
    focus() { sel.focus(); },
  };
  return c;
}

// ----------------------------------------------------------------------------- a session's duration h:mm (WP17)
/** The longest duration a session may be typed with: "25:00" is a slip for 25 minutes, not 25 hours. */
const MAX_DURATION_H = 24;

/** Read a typed duration as "h:mm": "1:15", "1h15", "1h", "45" or "45 min" (minutes). undefined when it can't be read
 *  (zero included: a duration is above zero; more than 24 h too), null when empty. */
export function parseDuration(text) {
  const s = String(text ?? "").trim().toLowerCase().replace(/\s+/g, "");
  if (!s) return null;
  let m = /^(\d{1,2})(?::|h)([0-5]\d)$/.exec(s);
  let minutes = m ? Number(m[1]) * 60 + Number(m[2]) : 0;
  if (!m) { m = /^(\d{1,2})h$/.exec(s); if (m) minutes = Number(m[1]) * 60; }
  if (!m) { m = /^(\d{1,4})(?:min)?$/.exec(s); if (m) minutes = Number(m[1]); }
  return minutes > 0 && minutes <= MAX_DURATION_H * 60 ? `${Math.floor(minutes / 60)}:${String(minutes % 60).padStart(2, "0")}` : undefined;
}

/** durationInput({value: "1:15", allowEmpty = true}) -> get() "h:mm", null when empty, undefined when unreadable. A stored
 *  value is given back as it is while its text is unchanged. estimate(seconds) shows what it is when left empty. */
export function durationInput(o = {}) {
  const input = h("input", baseAttrs(o, { type: "text", value: o.value ?? "", autocomplete: "off", maxlength: 8,
    placeholder: o.placeholder ?? "h:mm", class: "num-input" }));
  let given = o.value ?? null;
  const read = () => (given && input.value.trim() === given ? given : parseDuration(input.value));
  const valid = (quiet) => {
    const v = read();
    const msg = v === undefined || (v === null && o.allowEmpty === false) ? t("common.invalid_session_duration", { hours: MAX_DURATION_H }) : null;
    if (!quiet || !msg) setLocalIssue(input, msg);
    return !msg;
  };
  input.addEventListener("blur", () => valid());
  input.addEventListener("change", () => { const v = read(); if (v) input.value = v; });
  const c = control(input, input, read, (v) => { given = v ?? null; input.value = v ?? ""; setLocalIssue(input, null); }, valid, o);
  c.estimate = (sec) => {
    const min = Math.round((sec || 0) / 60);
    input.placeholder = min > 0 ? `${Math.floor(min / 60)}:${String(min % 60).padStart(2, "0")}` : (o.placeholder ?? "h:mm");
  };
  return c;
}

// ----------------------------------------------------------------------------- unit picker
/** The schema's `unit` enum (docs/schema/workspace.schema.json): lengths and durations of a rep. QoL-15 (D-W253) added
 *  "mi"; a rep length keeps the unit it was typed in, whatever the display units. */
export const UNITS = ["m", "km", "mi", "min", "s"];

/** unitPicker({value, units = UNITS, allowEmpty, emptyLabel / emptyKey}) -> select of enum.unit.* labels. */
export function unitPicker(o = {}) {
  return selectInput({
    ariaKey: "params.unit", ...o,
    options: (o.units || UNITS).map((u) => ({ value: u, label: enumLabel("unit", u) })),
  });
}
