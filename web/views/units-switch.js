// The units setting (QoL-15, docs/language-and-units.md#units, D-W258): Settings → Units and the welcome page's choice.
//
// Choosing the other units on Settings opens a dialog with the preview of POST /api/settings/units (apply: false): how
// many future sessions get new Garmin text (and how many of them are on Garmin already), and two ticked options: round
// fill values in the new unit, and the name patterns ending in " · {km} km" rewritten to " · {dist}". "Switch" applies
// it (apply: true) as one undoable change. The welcome page asks for the units before the paces and switches without
// a dialog (a new workspace has nothing on Garmin), preselecting miles when the browser's region is the US.

import { h, render } from "../components/dom.js";
import { t, fmtKm } from "../i18n.js";
import * as api from "../api.js";
import { state, loadWorkspace } from "../state.js";
import { checkbox } from "../components/inputs.js";
import { openDialog, toast } from "../components/dialog.js";

export const UNITS = ["metric", "imperial"];

/** The units a new workspace is offered: miles when the browser's region is the US (Q6), else kilometres. */
export function suggestedUnits() {
  const langs = (navigator.languages && navigator.languages.length ? navigator.languages : [navigator.language || ""]);
  const first = String(langs[0] || "");
  let region = "";
  try { region = new Intl.Locale(first).maximize().region || ""; } catch (e) { region = (first.split("-")[1] || "").toUpperCase(); }
  return region === "US" ? "imperial" : "metric";
}

/** Two buttons, "Kilometres (km, min/km)" | "Miles (mi, min/mi)", with aria-pressed; onPick(units). */
export function unitsChoice(value, onPick, o = {}) {
  return h("div", { class: "seg units-choice", role: "group", "aria-label": t("settings.units.label"), dataset: { role: "units-choice" } },
    UNITS.map((u) => h("button", {
      type: "button", class: ["btn", value === u && "on"], "aria-pressed": value === u ? "true" : "false", disabled: !!o.disabled,
      dataset: { units: u }, onclick: () => onPick(u),
    }, t(`settings.units.${u}`))));
}

/** Switch without asking (the welcome page): round fill values and {dist} patterns, one undoable change. */
export async function applyUnits(units) {
  if (!state.ws || state.ws.settings.units === units) return false;
  await api.post("/api/settings/units", { units, apply: true, round_fills: true, rewrite_patterns: true });
  await loadWorkspace();
  return true;
}

/** Settings → Units: the preview dialog, then the switch. Resolves to true when switched. */
export async function openUnitsSwitchDialog(units) {
  const opts = { round_fills: true, rewrite_patterns: true };
  const call = (apply) => api.post("/api/settings/units", { units, apply, ...opts }, { expectIssues: true });
  let pre;
  try { pre = await call(false); } catch (e) { if (e.kind === "invalid") { e.handled = true; toast(e.error, { kind: "error" }); return false; } throw e; }
  const unitWord = (u) => t(u === "imperial" ? "common.mi_unit" : "common.km_unit");
  const countBox = h("p", { dataset: { role: "units-count" } });
  const drawCount = () => render(countBox, pre.future_days
    ? t("settings.units.dialog.sessions", { count: pre.future_days, on_garmin: pre.on_garmin })
    : t("settings.units.dialog.no_sessions"));
  const refresh = async () => {
    try { pre = await call(false); } catch (e) { e.handled = true; }
    drawCount();
  };
  const fillList = Object.entries(pre.fills || {}).map(([f, [a, b]]) => h("li", null,
    t(`settings.units.dialog.fill.${f}`, { before: fmtKm(a, 2), after: fmtKmIn(b, units) })));
  const fills = checkbox({ labelKey: units === "imperial" ? "settings.units.dialog.fills_mi" : "settings.units.dialog.fills_km", checked: true,
    onChange: (v) => { opts.round_fills = v; refresh(); } });
  fills.input.dataset.role = "units-fills";
  const pats = checkbox({ labelKey: units === "imperial" ? "settings.units.dialog.patterns_mi" : "settings.units.dialog.patterns_km", checked: true,
    onChange: (v) => { opts.rewrite_patterns = v; refresh(); } });
  pats.input.dataset.role = "units-patterns";
  const patterns = pre.patterns || [];
  drawCount();
  const body = h("div", { dataset: { role: "units-dialog" } },
    h("p", null, t("settings.units.dialog.intro", { unit: unitWord(units) })),
    countBox,
    fillList.length ? h("div", null, fills.el, h("ul", { class: "small muted" }, fillList)) : null,
    patterns.length ? h("div", null, pats.el, h("ul", { class: "small muted units-patterns" }, patterns.map((p) => h("li", null, h("b", null, p.name), ": ", h("code", null, p.before), " → ", h("code", null, p.after))))) : null,
    h("p", { class: "small muted" }, t("settings.units.dialog.undo")));
  const ok = await openDialog({
    titleKey: units === "imperial" ? "settings.units.dialog.title_mi" : "settings.units.dialog.title_km", body, wide: true,
    actions: [{ labelKey: "common.cancel", value: false }, { labelKey: "settings.units.dialog.switch", value: true, kind: "primary" }],
  });
  if (ok !== true) return false;
  try { await call(true); } catch (e) { if (e.kind === "invalid") { e.handled = true; toast(e.error, { kind: "error" }); return false; } throw e; }
  await loadWorkspace();
  toast(t(units === "imperial" ? "settings.units.switched_mi" : "settings.units.switched_km"), { kind: "ok", action: { labelKey: "undo.undo", onClick: () => window.alex && window.alex.undo() } });
  return true;
}

/** A km value as the target units will show it ("0.25 mi"), whatever the units shown now. */
function fmtKmIn(km, units) {
  const v = units === "imperial" ? km / 1.609344 : km;
  const n = Math.round(v * 100) / 100;
  return `${n} ${units === "imperial" ? t("common.mi_unit") : t("common.km_unit")}`;
}
