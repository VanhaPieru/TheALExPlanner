// Copy last year's plan to a new race (Tier B, QoL-12; D-W234): a shortcut over the two features that already exist,
// "new plan from the calendar" (POST /api/plans/from-calendar) and the apply dialog (plan-actions.js openApplyDialog).
// Nothing about how a plan is created or applied is decided here (the applied-plan code is frozen, D-W199): the dialog
// only asks for the past block (a date range, or a phase or applied plan that fills it), the day of the race in that
// block and the new race date, makes the plan from the calendar, and opens the usual apply dialog on the new date.
// The copy is a library plan (the apply needs one); when the apply dialog is cancelled the copy is removed again.

import { h, render } from "../components/dom.js";
import { t, fmtDate, fmtKm, isoDate, parseDate } from "../i18n.js";
import * as api from "../api.js";
import { state, typeByKey, workoutById, cachedGet } from "../state.js";
import { openDialog, toast } from "../components/dialog.js";
import { textInput, selectInput } from "../components/inputs.js";
import { field, showIssues, clearIssues } from "../components/fields.js";
import { openApplyDialog } from "./plan-actions.js";
import { shortName } from "./day-editor.js";

const todayIso = () => isoDate(new Date());
const addDays = (iso, n) => { const d = parseDate(iso); d.setDate(d.getDate() + n); return isoDate(d); };

/** Whether a resolved session is a race day (its calendar type, or its workout's type, is "race"). */
const isRace = (r) => {
  const tp = typeByKey(r.type) || typeByKey((workoutById(r.workout) || {}).type);
  return !!tp && tp.key === "race";
};

/**
 * openCopyPlanDialog({from, to}) -> Promise of the ApplyResult when the copy was applied, else null.
 */
export async function openCopyPlanDialog(o = {}) {
  let from = o.from || "";
  let to = o.to || "";
  let raceDate = null;                 // the block's race day; null = no race day (start on a date)
  let newDate = "";
  let blockName = "";
  let rows = [];                       // the block's sessions
  let gen = 0;
  let touchedName = false;
  let touchedDate = false;

  // ---------------------------------------------------------------- where the block comes from
  let phases = [];
  let instances = [];
  try { phases = await api.get("/api/weeks/phases"); } catch (e) { e.handled = true; }
  try { instances = await cachedGet("/api/calendar/instances"); } catch (e) { e.handled = true; }
  const datesOf = (r) => {
    const ds = (state.ws.calendar || []).filter((e) => e.from_plan && e.from_plan.instance === r.instance.id).map((e) => e.date).sort();
    return ds.length ? { from: ds[0], to: ds[ds.length - 1] } : null;
  };
  const picks = [];
  for (const r of instances) {
    const span = datesOf(r);
    if (span) picks.push({ key: `plan:${r.instance.id}`, group: t("copy_plan.group_plans"), name: r.plan_name, race: r.final_race_date, ...span });
  }
  for (const p of phases) picks.push({ key: `phase:${p.from}`, group: t("copy_plan.group_phases"), name: p.phase, race: null, from: p.from, to: p.to });
  const label = (p) => t("copy_plan.pick_option", { name: p.name, from: fmtDate(p.from, "short"), to: fmtDate(p.to, "short") });
  const pickSel = selectInput({
    ariaKey: "copy_plan.pick", allowEmpty: true, emptyKey: "copy_plan.pick_custom", value: null,
    options: picks.map((p) => ({ value: p.key, label: label(p), group: p.group })),
    onChange: (key) => {
      const p = picks.find((x) => x.key === key);
      if (!p) return;
      from = p.from; to = p.to; blockName = p.name; fromIn.set(from); toIn.set(to);
      load(p.race);
    },
  });
  const fromIn = textInput({ type: "date", value: from, ariaKey: "common.from", onChange: (v) => { if (v) { from = v; blockName = ""; load(); } } });
  const toIn = textInput({ type: "date", value: to, ariaKey: "common.to", onChange: (v) => { if (v) { to = v; blockName = ""; load(); } } });

  // ---------------------------------------------------------------- the race day and the new date
  const raceSel = selectInput({
    ariaKey: "copy_plan.race_day", options: [], value: null,
    onChange: (v) => { raceDate = v || null; if (!touchedDate) newDate = suggestDate(); newIn.set(newDate); syncLabels(); },
  });
  const newIn = textInput({ type: "date", value: "", ariaKey: "copy_plan.new_date", onChange: (v) => { newDate = v || ""; touchedDate = true; refresh(); } });
  const nameIn = textInput({ value: "", ariaKey: "copy_plan.name", placeholder: t("copy_plan.name_placeholder"), onChange: () => { touchedName = true; refresh(); } });
  const dateField = field({ labelKey: "copy_plan.new_race", control: newIn, path: "new_date" });
  const relabel = () => { const l = dateField.querySelector("label"); if (l) l.textContent = t(raceDate ? "copy_plan.new_race" : "copy_plan.new_start"); };

  /** A year later, same weekday (52 weeks), and not in the past: from the race day, else from the block's first session
   *  (fix pack 2 m20: not the typed "from", which can be days before it, D-W235). */
  const suggestDate = () => {
    let d = addDays(raceDate || (rows.length ? rows[0].date : null) || from || todayIso(), 364);
    while (d <= todayIso()) d = addDays(d, 364);
    return d;
  };
  const defaultName = () => t("copy_plan.default_name", { block: blockName || (from ? t("copy_plan.block_of", { date: fmtDate(from, "short") }) : t("copy_plan.block")) });
  const info = h("p", { class: "small", dataset: { role: "block-info" } });
  const note = h("div", { class: "small" });
  const errorBox = h("div", { class: "field-issues" });
  const goBtn = h("button", { type: "button", class: "btn primary", dataset: { action: "copy" }, disabled: true, onclick: () => go() }, t("copy_plan.go"));
  const body = h("div", { class: "copy-plan" },
    h("p", { class: "small muted" }, t("copy_plan.help")),
    h("h3", null, t("copy_plan.step_block")),
    h("div", { class: "grid3" }, field({ labelKey: "copy_plan.pick", control: pickSel, path: "pick" }), field({ labelKey: "common.from", control: fromIn, path: "from" }), field({ labelKey: "common.to", control: toIn, path: "to" })),
    info,
    h("h3", null, t("copy_plan.step_race")),
    h("div", { class: "grid3" }, field({ labelKey: "copy_plan.race_day", control: raceSel, path: "race" }), dateField, field({ labelKey: "copy_plan.name", control: nameIn, path: "name" })),
    note, errorBox);

  function syncLabels() { relabel(); refresh(); }

  function refresh() {
    relabel();
    const okRange = !!from && !!to && to >= from;
    const ok = okRange && rows.length > 0 && !!newDate && !state.readOnly;
    goBtn.disabled = !ok;
    const notes = [];
    if (okRange && rows.length) {
      const races = rows.filter((r) => isRace(r) && r.date !== raceDate);
      if (raceDate && races.length) notes.push(t("copy_plan.tune_ups", { count: races.length }));
      if (raceDate && newDate && newDate < todayIso()) notes.push(t("copy_plan.past_date"));
    }
    render(note, notes.map((n) => h("p", { class: "callout small" }, n)));
    render(info, !okRange ? t("copy_plan.pick_block") : rows.length
      ? t("copy_plan.block_info", { count: rows.length, km: fmtKm(rows.reduce((a, r) => a + (Number((r.frozen && r.frozen_snapshot ? r.frozen_snapshot.km : r.km)) || 0), 0), 0), from: fmtDate(rows[0].date, "short"), to: fmtDate(rows[rows.length - 1].date, "short") })
      : t("copy_plan.empty"));
  }

  async function load(suggestedRace) {
    const my = ++gen;
    goBtn.disabled = true;                                 // until the sessions of these dates are read (refresh)
    if (!from || !to || to < from) { rows = []; raceSel.setOptions([], null); refresh(); return; }
    let got = [];
    try { got = await api.get("/api/calendar", { query: { from, to, resolved: "true" } }); } catch (e) { e.handled = true; }
    if (my !== gen) return;
    rows = got.slice().sort((a, b) => (a.date < b.date ? -1 : a.date > b.date ? 1 : 0));
    // the race day: the plan's own final race when it is in the block, else the last race session, else none
    const races = rows.filter(isRace);
    let pick = suggestedRace && rows.some((r) => r.date === suggestedRace) ? suggestedRace : (races.length ? races[races.length - 1].date : null);
    raceDate = pick;
    const seen = new Set();
    raceSel.setOptions([{ value: null, label: t("copy_plan.no_race") }, ...rows.filter((r) => !seen.has(r.date) && seen.add(r.date)).map((r) => ({
      value: r.date, label: `${fmtDate(r.date, "day")} · ${shortName(r.name) || (workoutById(r.workout) || {}).name || r.workout}${isRace(r) ? " 🏁" : ""}` }))], pick);
    if (!touchedDate) { newDate = suggestDate(); newIn.set(newDate); }
    if (!touchedName) nameIn.set(defaultName());
    refresh();
  }

  async function go() {
    clearIssues(body);
    render(errorBox);
    const name = nameIn.get() || defaultName();
    const races = {};
    if (raceDate) {
      races[raceDate] = "final";
      for (const r of rows) if (isRace(r) && r.date !== raceDate) races[r.date] = "tune_up";
    }
    goBtn.disabled = true;
    let plan;
    try {
      plan = await api.post("/api/plans/from-calendar", { from, to, name, races, anchor: raceDate ? "race" : "start" }, { expectIssues: true });
    } catch (e) {
      goBtn.disabled = false;
      if (e.kind === "invalid") {
        e.handled = true;
        showIssues(body, e.issues || []);
        render(errorBox, h("p", { class: "field-issue", role: "alert" }, e.error));
        return;
      }
      throw e;
    }
    dlg.close(plan);
    // the usual apply dialog (its preview, day shift, conflicts), on the new date
    const applied = await openApplyDialog(plan, { date: newDate, anchor: raceDate ? "race" : "start" });
    if (!applied) {                                    // cancelled: nothing was put on the calendar; drop the copy again
      try {
        await api.del(`/api/plans/${encodeURIComponent(plan.id)}`);
        toast(t("copy_plan.cancelled", { name: plan.name }), { kind: "info" });
      } catch (e) { e.handled = true; toast(t("copy_plan.kept", { name: plan.name }), { kind: "info" }); }
    }
  }

  const dlg = openDialog({
    titleKey: "copy_plan.title", wide: true, body, actions: [],
    onOpen: (d) => {
      render(d.querySelector("footer"),
        h("span", { class: "small muted" }, t("copy_plan.next_hint")), h("span", { style: { flex: "1" } }),
        h("button", { type: "button", class: "btn", dataset: { action: "cancel" }, onclick: () => dlg.close(null) }, t("common.cancel")), goBtn);
    },
  });
  nameIn.set("");
  refresh();
  if (from && to) load();
  return dlg;
}

/** The button of the plan screens (kept here so plans.js and calendar.js only wire it). */
export function copyPlanButton(o = {}) {
  return h("button", { type: "button", class: "btn small", dataset: { action: "copy-plan" }, disabled: !!state.readOnly,
    title: t("copy_plan.button_hint"), onclick: () => openCopyPlanDialog(o) }, t("copy_plan.button"));
}
