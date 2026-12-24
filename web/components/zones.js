// Zone display and the picker of a step's target (docs/data-model.md#zones-and-types). Frozen after WP5 (renamed for
// D-W86: approved).
//
// The browser never resolves a zone: it shows the rows of GET /api/zones ({zone, resolved, hr, pace, sent_mode,
// mode_from, issues, where_used}), already in display order (by intensity, D-W49). These helpers only turn those
// resolved values into text, so the profile's zones table (WP6), the set builder (WP7), the workout builder (WP8)
// and the day editor (WP9) all show a zone the same way.

import { h, uid } from "./dom.js";
import { t, has, fmtNumber, enumLabel } from "../i18n.js";
import { sportInfo, sportOf } from "../state.js";
import { selectInput } from "./inputs.js";
import { paceDisplay, perDist, isImperial } from "../units.js";

/** Seconds per km as shown: per km as stored, or whole seconds per mile (QoL-15). */
const secs = (s) => (isImperial() ? Math.round(perDist(s)) : s);

/** A resolved value (ResolvedValue) as text: "4:20–4:30 /km", "HR ≤ 147", "HR 159–168", "220–235 W", "1:47 /100 m",
 *  "effort: easy", "no target". The server's texts are in the display units already (QoL-15: "7:00–7:15 /mi"). */
export function resolvedText(rv) {
  if (!rv || rv.kind === "None") return t("zones.value.none");
  if (rv.kind === "Pace") return t("zones.value.pace", { low: rv.low_text ?? "", high: rv.high_text ?? "" });
  if (rv.kind === "Power") return t("zones.value.power", { low: rv.low_text ?? fmtNumber(rv.low, 0), high: rv.high_text ?? fmtNumber(rv.high, 0) });
  if (rv.kind === "SwimPace") {
    const low = rv.low_text ?? "";
    const high = rv.high_text ?? low;
    if (low === high && low.includes("/100")) return low;        // the sport's text says its unit already
    return t("zones.value.per_100", { value: low === high ? low : `${low}–${high}`, unit: rv.unit || "m" });
  }
  if (rv.kind === "Effort") return t("zones.value.effort", { word: enumLabel("effort", rv.word) });
  if (rv.is_cap) return t("zones.value.hr_cap", { high: rv.high_text ?? fmtNumber(rv.high, 0) });
  return t("zones.value.hr_range", { low: rv.low_text ?? fmtNumber(rv.low, 0), high: rv.high_text ?? fmtNumber(rv.high, 0) });
}

function profilePaceLabel(key) {
  const k = `profile.paces.${key}`;
  return has(k) ? t(k) : key;
}

/** An HR definition as typed: "≤ 75% HRR", "86–91% max". */
export function hrDefText(spec) {
  if (!spec) return t("zones.value.absent");
  const basis = t(`zones.basis_short.${spec.basis || "max"}`);
  if (spec.low_pct === null || spec.low_pct === undefined) return t("zones.def.hr_cap", { high: fmtNumber(spec.high_pct), basis });
  return t("zones.def.hr_range", { low: fmtNumber(spec.low_pct), high: fmtNumber(spec.high_pct), basis });
}

/** A power definition as typed: "88–94% FTP". */
export function powerDefText(spec) {
  if (!spec) return t("zones.value.absent");
  return t("zones.def.power_range", { low: fmtNumber(spec.low_pct), high: fmtNumber(spec.high_pct) });
}

/** A pace from the CSS as typed: "CSS", "CSS +5 s", "CSS −3 s" (seconds per 100 of the pool's unit). */
export function cssDefText(spec) {
  if (!spec) return t("zones.value.absent");
  const s = spec.offset_s || 0;
  return s ? t("zones.def.css_offset", { offset: (s > 0 ? "+" : "−") + fmtNumber(Math.abs(s)) }) : t("zones.def.css");
}

function tolText(tol) {
  if (!tol) return "";
  if (tol.s !== null && tol.s !== undefined) return t("zones.def.secs", { value: fmtNumber(secs(tol.s)) });
  if (tol.pct !== null && tol.pct !== undefined) return t("zones.def.pct", { value: fmtNumber(tol.pct, 2) });
  return "";
}

/** A pace definition as typed: "LT ±10 s", "103% of LT ±1.5%", "4:25 −5 s / +0 s". */
export function paceDefText(spec) {
  if (!spec) return t("zones.value.absent");
  const c = spec.centre || {};
  let centre;
  if (c.pace) centre = paceDisplay(c.pace);
  else if (c.pct_of) centre = t("zones.def.centre_pct", { pct: fmtNumber(c.pct, 2), pace: profilePaceLabel(c.pct_of) });
  else if (c.from_profile && c.offset_s) {
    centre = t("zones.def.centre_offset", { pace: profilePaceLabel(c.from_profile), offset: (c.offset_s > 0 ? "+" : "−") + fmtNumber(Math.abs(secs(c.offset_s))) });
  } else centre = profilePaceLabel(c.from_profile || "");
  const f = tolText(spec.faster);
  const s = tolText(spec.slower);
  if (!f && !s) return centre;
  const tol = f === s ? t("zones.def.tol_sym", { value: f }) : t("zones.def.tol_asym", { faster: f || "0", slower: s || "0" });
  return `${centre} ${tol}`;
}

/** A % range typed the wrong way round (a file can hold one): nothing is sent for it, and no value is missing. */
const inverted = (spec) => !!spec && spec.low_pct !== null && spec.low_pct !== undefined && spec.low_pct > spec.high_pct;

/** The zone's watts, or why there are none. */
export const powerValueText = (row, missingKey) => (row.power ? resolvedText(row.power) : inverted(row.zone.power) ? t("zones.value.none") : t(missingKey));

/** The pace a zone's seconds from the CSS give, or why there is none. */
export const cssValueText = (row) => (row.css ? resolvedText(row.css) : t(row.zone.effort ? "zones.value.needs_css" : "zones.value.no_css"));

/** The definition the zone really sends, null when it sends nothing (`sent_mode` still names an inverted one). */
export const sentMode = (row) => (row.resolved && row.resolved.kind !== "None" ? row.sent_mode : null);

/** What the zone sends and why: "4:20–4:30 /km (profile default)", "HR 144–152 (no FTP: heart rate is sent)". */
export function sentText(row) {
  if (!row) return "";
  if (!sentMode(row) && inverted(row.zone[row.sent_mode])) return t("zones.value.none");
  // "profile_gap": the profile lacks what the chosen definition needs; say what is sent instead
  const why = row.mode_from === "profile_gap" ? t(`zones.gap.${["hr", "power", "effort"].includes(row.sent_mode) ? row.sent_mode : row.zone.css ? "no_css" : "none"}`)
    : t(`zones.mode.from.${row.mode_from || "none"}`);
  return t("zones.sent", { value: resolvedText(row.resolved), why });
}

const DEFINITIONS = {
  hr: (row) => (row.zone.hr ? t("zones.def.hr_line", { def: hrDefText(row.zone.hr), value: resolvedText(row.hr) }) : t("zones.def.hr_absent")),
  pace: (row) => (row.zone.pace ? t("zones.def.pace_line", { def: paceDefText(row.zone.pace), value: resolvedText(row.pace) }) : t("zones.def.pace_absent")),
  power: (row) => (row.zone.power ? t("zones.def.power_line", { def: powerDefText(row.zone.power), value: powerValueText(row, "zones.value.needs_ftp") }) : t("zones.def.power_absent")),
  css: (row) => (row.zone.css ? t("zones.def.pace_line", { def: cssDefText(row.zone.css), value: cssValueText(row) }) : t("zones.def.pace_absent")),
  effort: (row) => (row.zone.effort ? t("zones.def.effort_line", { word: enumLabel("effort", row.zone.effort) }) : t("zones.def.effort_absent")),
};

/** The definitions of the zone's sport resolved: "HR: ≤ 75% HRR = HR ≤ 147 · Pace: —". */
export function definitionsText(row) {
  if (!row) return "";
  const modes = sportInfo(sportOf(row.zone)).zone_modes || [];
  // with no FTP and the heart rate sent, the power line has nothing to say: the heart rate's alone
  const idle = (m) => m === "power" && row.sent_mode === "hr" && !row.power && !inverted(row.zone.power);
  return (modes.length ? modes : ["hr", "pace"]).filter((m) => !idle(m)).map((m) => DEFINITIONS[m](row)).join(" · ");
}

/** The option label of a zone in a picker: "VO2 pace · 4:20–4:30 /km". */
export function zoneOptionLabel(row) {
  return t("zones.option", { name: row.zone.name || row.zone.key, value: resolvedText(row.resolved) });
}

/**
 * targetPicker({rows (GET /api/zones), value, typeDefault (the zone key a run step without a target uses, or
 * undefined for no "type default" choice), allowNone = true, allowEmpty, emptyKey, onChange, disabled, ariaKey})
 *
 * Values follow the data model: a zone key; "none" = explicitly no target; null = the type's default zone
 * (only offered when `typeDefault` is given). Under the select a line shows the chosen zone resolved from the
 * profile: what is sent to Garmin and why, and both definitions.
 */
export function targetPicker(o = {}) {
  let rows = o.rows || [];
  let typeDefault = o.typeDefault;
  const detail = h("p", { class: "small muted zone-detail", id: uid("zone"), "aria-live": "polite" });
  const options = () => {
    const out = [];
    if (typeDefault !== undefined) {
      const d = rows.find((r) => r.zone.key === typeDefault);
      out.push({ value: null, label: t("workouts.builder.target_default", { zone: d ? (d.zone.name || d.zone.key) : t("zones.value.none") }) });
    }
    if (o.allowNone !== false) out.push({ value: "none", label: t("enum.target_ref.none") });
    for (const r of rows) out.push({ value: r.zone.key, label: zoneOptionLabel(r) });
    return out;
  };
  const sel = selectInput({
    ...o, options: options(), allowEmpty: !!o.allowEmpty, emptyKey: o.emptyKey,
    ariaKey: o.ariaKey || "sets.builder.target",
    onChange: (v, c) => { update(); if (o.onChange) o.onChange(v, ctl); },
  });
  const update = () => {
    const v = sel.get();
    const key = v === null && typeDefault !== undefined ? typeDefault : v;
    const row = rows.find((r) => r.zone.key === key);
    if (v === "none") detail.textContent = t("zones.nothing_sent");
    else if (!row) detail.textContent = "";
    else detail.textContent = `${sentText(row)} · ${definitionsText(row)}`;
  };
  sel.input.setAttribute("aria-describedby", detail.id);
  const el = h("div", { class: "target-picker" }, sel.el, detail);
  const ctl = {
    ...sel, el,
    set(v) { sel.set(v); update(); },
    /** New rows (after a profile change) or a new type default; keeps the value. */
    setRows(newRows, newTypeDefault) {
      rows = newRows || [];
      if (newTypeDefault !== undefined) typeDefault = newTypeDefault;
      sel.setOptions(options());
      update();
    },
  };
  update();
  return ctl;
}

/** A read-only zone cell: name, what is sent (and why), both definitions. */
export function zoneSummary(row) {
  if (!row) return h("span", { class: "muted" }, "—");
  return h("div", { class: "zone-summary" },
    h("b", null, row.zone.name || row.zone.key), " ",
    h("span", null, sentText(row)),
    h("div", { class: "small muted" }, definitionsText(row)));
}
