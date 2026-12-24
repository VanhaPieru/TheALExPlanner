// Find and replace in a range (Tier B, QoL-10; D-W233). A dialog opened from the calendar: where to look (a date
// range or one applied plan), which sessions to find (a workout, a set, a set at given reps and length), what to
// change (the workout, the set found, halfway, strength, time of day). The browser decides nothing: every row shown,
// before and after, comes from POST /api/preview/find-replace (a read), and the apply is POST /api/calendar/find-replace,
// ONE undoable change through the normal write path (If-Match, lock, validation). Days before today and frozen days
// are never changed; the preview says how many were left alone.

import { h, render, debounce } from "../components/dom.js";
import { t, fmtDate, fmtKm, isoDate, distUnitLabel } from "../i18n.js";
import * as api from "../api.js";
import { state, workoutById, setById, entryById, cachedGet, sportInfo, defaultSport, enabledSports, multiSport, sportOf, pickableWorkouts } from "../state.js";
import { openDialog, toast } from "../components/dialog.js";
import { selectInput, numberInput, checkbox, pctInput, textInput, durationInput } from "../components/inputs.js";
import { field } from "../components/fields.js";
import { slotTag } from "./day-editor.js";
import { sportUI, sizeText, totalsInKm } from "../sports/index.js";
import { sportName } from "./sports-common.js";
import { markMultiSport } from "./common.js";
import { stripDistance } from "../units.js";

const todayIso = () => isoDate(new Date());

/** The Garmin name as a row shows it: without the prefix and the km (the km has its own column; a " ½" stays). */
function displayName(name) {
  const prefix = (state.ws && state.ws.settings && state.ws.settings.garmin_prefix) || "";
  let n = String(name || "");
  if (prefix && n.startsWith(prefix)) n = n.slice(prefix.length);
  return stripDistance(n, true);
}

const workoutName = (id) => (workoutById(id) || {}).name || id;
const halfwayText = (v) => t(v === null || v === undefined ? "find_replace.halfway.default" : v ? "find_replace.halfway.on" : "find_replace.halfway.off");

/** One option change of a row ("Halfway: the workout's → off"); workout and set changes show in the names. */
function changeText(c) {
  const arrow = (a, b) => `${a} → ${b}`;
  if (c.field === "halfway") return `${t("find_replace.halfway_label")}: ${arrow(halfwayText(c.before), halfwayText(c.after))}`;
  if (c.field === "strength") return `${t("find_replace.strength")}: ${arrow(c.before || t("find_replace.none"), c.after || t("find_replace.none"))}`;
  if (c.field === "slot") return `${t("find_replace.slot")}: ${arrow(c.before ? t(`slot.${c.before}`) : t("slot.any"), c.after ? t(`slot.${c.after}`) : t("slot.any"))}`;
  return null;
}

/** A row's new size ("Time or distance: 1:00 h → 80 km"): a session holds one of the two. */
function sizeChange(r) {
  const to = { km: r.km, duration: r.duration };
  const changed = r.changes.filter((c) => c.field === "km" || c.field === "duration");
  if (!changed.length) return null;
  for (const c of changed) to[c.field] = c.after;
  return `${t("find_replace.size")}: ${sizeText({ km: r.km, duration: r.duration }) || "—"} → ${sizeText(to) || "—"}`;
}

/** The last date on the calendar (the default end of the range), else 16 weeks from today. */
function defaultEnd() {
  const dates = (state.ws.calendar || []).map((e) => e.date).filter((d) => d >= todayIso()).sort();
  if (dates.length) return dates[dates.length - 1];
  const d = new Date(); d.setDate(d.getDate() + 112);
  return isoDate(d);
}

/**
 * openFindReplaceDialog({from, to, instance}) -> Promise of the apply's result, or null when cancelled or nothing was
 * changed.
 */
export async function openFindReplaceDialog(o = {}) {
  let instances = [];
  try { instances = (await cachedGet("/api/calendar/instances")).filter((r) => !r.instance.removed); } catch (e) { e.handled = true; }
  const datesOf = (r) => {
    const ds = (state.ws.calendar || []).filter((e) => e.from_plan && e.from_plan.instance === r.instance.id).map((e) => e.date).sort();
    return ds.length ? [ds[0], ds[ds.length - 1]] : [r.first_date, r.first_date];
  };

  const unticked = new Set();          // rows the user unticked: they stay unticked across previews
  let last = null;                     // the last preview
  let gen = 0;
  let scope = o.instance ? "plan" : "dates";

  // ---------------------------------------------------------------- controls: where
  const scopeSel = selectInput({
    ariaKey: "find_replace.scope", value: scope,
    options: [{ value: "dates", label: t("find_replace.scope_dates") }, { value: "plan", label: t("find_replace.scope_plan"), disabled: !instances.length }],
    onChange: (v) => { scope = v; syncScope(); later(); },
  });
  const fromIn = textInput({ type: "date", value: o.from || todayIso(), ariaKey: "common.from", onChange: () => later() });
  const toIn = textInput({ type: "date", value: o.to || defaultEnd(), ariaKey: "common.to", onChange: () => later() });
  const planSel = selectInput({
    ariaKey: "find_replace.plan", value: o.instance || (instances[0] && instances[0].instance.id) || null,
    options: instances.map((r) => { const [a, b] = datesOf(r); return { value: r.instance.id, label: t("find_replace.plan_option", { plan: r.plan_name, from: fmtDate(a, "short"), to: fmtDate(b, "short") }) }; }),
    onChange: () => later(),
  });

  // ---------------------------------------------------------------- controls: find
  // with several sports, grouped by sport: two "Threshold" say nothing on their own
  const picks = (list) => {
    const order = enabledSports();
    const rank = (x) => (order.includes(sportOf(x)) ? order.indexOf(sportOf(x)) : order.length);
    return list.slice().sort((a, b) => (multiSport() ? rank(a) - rank(b) : 0) || a.name.localeCompare(b.name))
      .map((x) => ({ value: x.id, label: x.name, group: multiSport() ? sportName(sportOf(x)) : undefined }));
  };
  const workoutOpts = (list = state.ws.workouts || []) => picks(list);
  const setOpts = (list = state.ws.sets || []) => picks(list);
  const findWorkout = selectInput({ ariaKey: "find_replace.find_workout", options: workoutOpts(), allowEmpty: true, emptyKey: "find_replace.any", onChange: () => { syncControls(); later(); } });
  const findSet = selectInput({ ariaKey: "find_replace.find_set", options: setOpts(), allowEmpty: true, emptyKey: "find_replace.any", onChange: () => { syncControls(); later(); } });
  const findReps = numberInput({ integer: true, min: 1, max: 99, ariaKey: "find_replace.find_reps", onChange: () => later() });
  const findLength = numberInput({ min: 0.1, ariaKey: "find_replace.find_length", onChange: () => later() });

  // ---------------------------------------------------------------- controls: change
  const none = { emptyKey: "find_replace.no_change", allowEmpty: true };
  const chgWorkout = selectInput({ ariaKey: "find_replace.change_workout", options: workoutOpts(), ...none, onChange: () => { syncControls(); later(); } });
  const chgSet = selectInput({ ariaKey: "find_replace.change_set", options: setOpts(), ...none, onChange: () => { syncControls(); later(); } });
  const setChanged = () => { syncControls(); later(); };
  const chgSets = numberInput({ integer: true, min: 1, max: 20, ariaKey: "find_replace.change_sets", onChange: setChanged });
  const chgReps = numberInput({ integer: true, min: 1, max: 99, ariaKey: "find_replace.change_reps", onChange: setChanged });
  const chgLength = numberInput({ min: 0.1, ariaKey: "find_replace.change_length", onChange: setChanged });
  const unitOpts = (units) => (units.length ? units : ["m", "km", "mi", "min", "s"]).map((u) => ({ value: u, label: u }));
  const chgUnit = selectInput({ ariaKey: "find_replace.change_unit", options: unitOpts(sportInfo(defaultSport()).units), ...none, onChange: setChanged });
  // recovery % must be above 0 (the server's rule): 0 is a field error, never dropped (fix pack 2 m18)
  const chgRec = pctInput({ min: 1, ariaKey: "find_replace.change_rec", onChange: setChanged });
  const chgHalfway = selectInput({
    ariaKey: "find_replace.halfway_label", ...none, onChange: () => later(),
    options: [{ value: "default", label: t("find_replace.halfway.default") }, { value: "on", label: t("find_replace.halfway.on") }, { value: "off", label: t("find_replace.halfway.off") }],
  });
  const phases = (state.ws.strength_phases || []).filter((p) => p.key !== "note");
  const chgStrength = selectInput({
    ariaKey: "find_replace.strength", ...none, onChange: () => later(),
    options: [{ value: "", label: t("find_replace.none") }, ...phases.map((p) => ({ value: p.key, label: p.phase ? `${p.key} · ${p.phase}` : p.key }))],
  });
  const chgSlot = selectInput({
    ariaKey: "find_replace.slot", ...none, onChange: () => later(),
    options: [{ value: "am", label: t("slot.am_long") }, { value: "pm", label: t("slot.pm_long") }, { value: "none", label: t("find_replace.slot_none") }],
  });
  // a sport sized by time: a new time or a new distance, one of the two
  const timed = (info) => info.size_kinds.includes("time");
  const chgDuration = durationInput({ ariaKey: "day_editor.duration", onInput: (v) => { if (v) chgKm.set(null); later(); }, onChange: () => later() });
  const chgKm = numberInput({ min: 0.5, max: 300, step: 0.5, ariaKey: "day_editor.km", distance: true,
    onInput: (v) => { if (v) chgDuration.set(null); later(); }, onChange: () => later() });
  const resetOwn = checkbox({ labelKey: "find_replace.reset_own", onChange: () => later() });
  const resetBox = h("div", { hidden: true, dataset: { role: "reset-own" } }, resetOwn.el);

  const setControls = [chgSet, chgSets, chgReps, chgLength, chgUnit, chgRec];
  const given = (c) => c.get() != null;              // a number typed (0 counts); undefined = not a valid number
  const hasSetChange = () => !!(chgSet.get() || given(chgSets) || given(chgReps) || given(chgLength) || chgUnit.get() || given(chgRec));
  // fix pack 2 m18: a number out of range is a field error that blocks the preview and the apply; it used to be dropped,
  // which widened the find (reps 0 = any reps). An invalid number doesn't fire onChange, so it re-runs from here.
  const numbers = [findReps, findLength, chgSets, chgReps, chgLength, chgRec, chgDuration, chgKm];
  numbers.forEach((c) => c.input.addEventListener("change", () => { if (c.get() === undefined) later(); }));
  function syncScope() {                 // only the fields of the chosen scope show
    const dates = scope === "dates";
    fromField.hidden = !dates; toField.hidden = !dates; planField.hidden = dates;
  }
  /** With several sports in use, what a session can be changed to is what the found one's sport has: its workouts and
   *  sets, its units, and no set or halfway fields where it has neither (nothing found yet: what any of them has). */
  let changeSport;
  function syncSport() {
    if (!multiSport()) return;
    const found = (findWorkout.get() && workoutById(findWorkout.get())) || (findSet.get() && setById(findSet.get()));
    const sp = found ? sportOf(found) : null;
    if (sp === changeSport) return;
    changeSport = sp;
    const about = (sp ? [sp] : enabledSports()).map((k) => sportUI(k));
    const offer = (els, controls, on) => {
      els.forEach((el) => { el.hidden = !on; });
      if (!on) controls.forEach((c) => c.set(null));
    };
    offer(setParts, [findSet, findReps, findLength, ...setControls], about.some((ui) => ui.info.set_kinds.length));
    offer([halfwayField], [chgHalfway], about.some((ui) => ui.info.halfway));
    offer([strengthField], [chgStrength], about.some((ui) => ui.day.phases));
    offer([sizeRow], [chgDuration, chgKm], about.some((ui) => timed(ui.info)));
    chgUnit.setOptions(unitOpts((sp ? about[0].info : sportInfo(defaultSport())).units), chgUnit.get());
    const mine = (list) => (sp ? list.filter((x) => sportOf(x) === sp) : list);
    chgWorkout.setOptions(workoutOpts(mine(pickableWorkouts())), chgWorkout.get());
    chgSet.setOptions(setOpts(mine(state.ws.sets || [])), chgSet.get());
  }
  function syncControls() {
    syncSport();
    const hasSet = !!findSet.get();
    findReps.setDisabled(!hasSet); findLength.setDisabled(!hasSet);
    if (!hasSet) { findReps.set(null); findLength.set(null); }
    const wo = !!chgWorkout.get();
    setControls.forEach((c) => c.setDisabled(wo));
    chgWorkout.setDisabled(hasSetChange());
    resetBox.hidden = !wo;
  }

  // ---------------------------------------------------------------- the request
  function request() {
    const find = {};
    if (findWorkout.get()) find.workout = findWorkout.get();
    if (findSet.get()) find.set = findSet.get();
    if (findSet.get() && given(findReps)) find.reps = findReps.get();
    if (findSet.get() && given(findLength)) find.length = findLength.get();
    const change = {};
    if (chgWorkout.get()) change.workout = chgWorkout.get();
    else {
      if (chgSet.get()) change.set = chgSet.get();
      if (given(chgSets)) change.sets = chgSets.get();
      if (given(chgReps)) change.reps = chgReps.get();
      if (given(chgLength)) change.length = chgLength.get();
      if (chgUnit.get()) change.unit = chgUnit.get();
      if (given(chgRec)) change.recovery_pct = chgRec.get();
    }
    if (chgHalfway.get()) change.halfway = chgHalfway.get();
    const strength = chgStrength.get();
    if (strength !== null && strength !== undefined) change.strength = strength;
    if (chgSlot.get()) change.slot = chgSlot.get();
    if (chgDuration.get()) change.duration = chgDuration.get();
    else if (given(chgKm)) change.km = chgKm.get();
    const body = { find, change, reset_own: !!chgWorkout.get() && resetOwn.get() };
    if (scope === "plan") body.instance = planSel.get();
    else { body.from = fromIn.get(); body.to = toIn.get(); }
    let problem = null;
    const bad = numbers.filter((c) => !c.input.disabled && c.get() === undefined);
    bad.forEach((c) => c.valid());                     // the field says what is wrong
    if (bad.length) problem = "find_replace.bad_number";
    else if (!find.workout && !find.set) problem = "find_replace.need_find";
    else if (!Object.keys(change).length) problem = "find_replace.need_change";
    else if (scope === "plan" ? !body.instance : (!body.from || !body.to || body.to < body.from)) problem = "find_replace.need_where";
    return { body, problem };
  }

  // ---------------------------------------------------------------- the preview
  const box = h("div", { dataset: { role: "preview" }, "aria-live": "polite" });
  const applyBtn = h("button", { type: "button", class: "btn primary", dataset: { action: "apply" }, disabled: true, onclick: () => doApply() }, t("find_replace.apply", { count: 0 }));
  const ticked = () => (last ? last.rows.filter((r) => !unticked.has(r.id)).map((r) => r.id) : []);
  let waiting = true;                      // the preview on screen isn't (yet) the one of these choices: nothing to apply
  const refreshApply = () => {
    const n = ticked().length;
    applyBtn.disabled = n === 0 || waiting || state.readOnly;
    applyBtn.textContent = t("find_replace.apply", { count: n });
    const all = box.querySelector('input[data-role="all"]');
    if (all) { all.checked = last && n === last.rows.length; all.indeterminate = last && n > 0 && n < last.rows.length; }
  };

  const reasonText = (s) => t(`find_replace.reason.${s.reason}`, { message: s.message || "" });
  function draw(pv) {
    last = pv;
    waiting = false;
    const lines = [];
    lines.push(h("p", { dataset: { role: "summary" } },
      h("b", null, t("find_replace.count_change", { count: pv.rows.length })),
      pv.unchanged ? [" · ", t("find_replace.count_unchanged", { count: pv.unchanged })] : null));
    if (!pv.matched) lines.push(h("p", { class: "callout small", dataset: { role: "none-found" } }, t("find_replace.nothing")));
    const bySkip = (reason) => pv.skipped.filter((s) => s.reason === reason);
    const frozen = pv.skipped.filter((s) => s.reason === "frozen" || s.reason === "past");
    if (frozen.length) lines.push(h("p", { class: "callout small", dataset: { role: "frozen-skipped" } }, t("find_replace.skipped_frozen", { count: frozen.length })));
    const own = bySkip("own_changes");
    if (own.length) lines.push(h("p", { class: "callout small", dataset: { role: "own-skipped" } }, t("find_replace.skipped_own", { count: own.length })));
    const other = pv.skipped.filter((s) => !["frozen", "past", "own_changes"].includes(s.reason));
    if (other.length) {
      lines.push(h("details", { class: "small", dataset: { role: "other-skipped" }, open: other.length <= 5 },
        h("summary", null, t("find_replace.skipped_other", { count: other.length })),
        h("ul", { class: "plain" }, other.map((s) => h("li", { dataset: { id: s.id } }, `${fmtDate(s.date, "day")}: ${reasonText(s)}`)))));
    }
    if (pv.rows.length) {
      const allBox = h("input", { type: "checkbox", dataset: { role: "all" }, "aria-label": t("find_replace.tick_all"), checked: true,
        onchange: (ev) => { for (const r of pv.rows) { if (ev.target.checked) unticked.delete(r.id); else unticked.add(r.id); } drawRows(); refreshApply(); } });
      const rows = h("tbody");
      const drawRows = () => render(rows, pv.rows.map((r) => {
        const opts = [sizeChange(r), ...r.changes.map(changeText)].filter(Boolean);
        const cb = h("input", { type: "checkbox", checked: !unticked.has(r.id), "aria-label": t("find_replace.tick_row", { date: fmtDate(r.date, "short") }),
          onchange: (ev) => { if (ev.target.checked) unticked.delete(r.id); else unticked.add(r.id); refreshApply(); } });
        return h("tr", { dataset: { id: r.id, date: r.date } },
          h("td", null, cb),
          h("td", { class: "nowrap" }, fmtDate(r.date, "day"), " ", slotTag(r.slot)),
          h("td", null, h("span", { class: "fr-before" }, displayName(r.before) || workoutName(r.workout)), " → ", h("b", { class: "fr-after" }, displayName(r.after)),
            r.plan ? h("span", { class: "muted small" }, ` · ${r.plan}`) : null),
          h("td", { class: "num" }, r.km ? fmtKm(r.km) : sizeText(entryById(r.id) || r)),
          h("td", { class: "small" }, opts.length ? opts.map((x) => h("div", null, x)) : null));
      }));
      drawRows();
      lines.push(h("div", { class: "preview-table-box fr-table" }, h("table", { class: "table small", dataset: { role: "rows" } },
        h("thead", null, h("tr", null, h("th", null, allBox), h("th", null, t("apply.col.date")), h("th", null, t("find_replace.col_session")), h("th", null, enabledSports().some((k) => !totalsInKm(sportInfo(k))) ? t("find_replace.col_size") : distUnitLabel()), h("th", null, t("find_replace.col_options")))),
        rows)));
    }
    render(box, lines);
    refreshApply();
  }

  const run = async () => {
    const my = ++gen;
    waiting = true;
    const { body, problem } = request();
    if (problem) {
      last = null;
      render(box, h("p", { class: "muted small", dataset: { role: "hint" } }, t(problem)));
      refreshApply();
      return;
    }
    try {
      const pv = await api.post("/api/preview/find-replace", body, { expectIssues: true });
      if (my === gen) draw(pv);
    } catch (e) {
      if (my !== gen) return;
      e.handled = true;
      last = null;
      render(box, h("p", { class: "field-issue", role: "alert", dataset: { role: "error" } }, e.error || String(e)));
      refreshApply();
    }
  };
  const soon = debounce(run, 200);
  const later = () => { waiting = true; refreshApply(); soon(); };

  async function doApply() {
    const { body, problem } = request();
    if (problem || !last) return;
    applyBtn.disabled = true;
    try {
      const res = await api.post("/api/calendar/find-replace", { ...body, only: ticked() }, { expectIssues: true });
      done.close(res);
      const frozen = res.frozen_skipped;
      toast(t("find_replace.done", { count: res.changed.length }) + (frozen ? ` ${t("find_replace.done_frozen", { count: frozen })}` : ""),
        { kind: "ok", action: { labelKey: "undo.undo", onClick: () => window.alex && window.alex.undo() } });
    } catch (e) {
      if (e.kind === "invalid") {
        e.handled = true;
        render(box, h("p", { class: "field-issue", role: "alert" }, e.error));
      } else throw e;
    }
  }

  // ---------------------------------------------------------------- the dialog
  const fld = (labelKey, control, path) => field({ labelKey, control, path });
  const fromField = fld("common.from", fromIn, "from");
  const toField = fld("common.to", toIn, "to");
  const planField = fld("find_replace.plan", planSel, "instance");
  const findSetField = fld("find_replace.find_set", findSet, "find.set");
  const findSetNumbers = h("div", { class: "grid2" }, fld("find_replace.find_reps", findReps, "find.reps"), fld("find_replace.find_length", findLength, "find.length"));
  const chgSetField = fld("find_replace.change_set", chgSet, "change.set");
  const chgSetParts = [
    h("div", { class: "grid3" }, fld("find_replace.change_sets", chgSets, "change.sets"), fld("find_replace.change_reps", chgReps, "change.reps"), fld("find_replace.change_length", chgLength, "change.length")),
    h("div", { class: "grid2" }, fld("find_replace.change_unit", chgUnit, "change.unit"), fld("find_replace.change_rec", chgRec, "change.recovery_pct")),
    h("p", { class: "small muted" }, t("find_replace.set_help"))];
  const setParts = [findSetField, findSetNumbers, chgSetField, ...chgSetParts];
  const halfwayField = fld("find_replace.halfway_label", chgHalfway, "change.halfway");
  const strengthField = fld("find_replace.strength", chgStrength, "change.strength");
  const sizeRow = h("div", { class: "grid2", dataset: { role: "size" }, hidden: !enabledSports().some((k) => timed(sportInfo(k))) },
    fld("day_editor.duration", chgDuration, "change.duration"), fld("day_editor.km", chgKm, "change.km"));
  [chgWorkout, chgSet].forEach((c) => markMultiSport(c.el));                // only their sport's, once one is found
  const bodyEl = h("div", { class: "find-replace" },
    h("p", { class: "small muted" }, t("find_replace.help")),
    h("section", { dataset: { role: "where" } }, h("h3", null, t("find_replace.where")),
      h("div", { class: "grid3" }, fld("find_replace.scope", scopeSel, "scope"), fromField, toField, planField)),
    h("div", { class: "grid2 top fr-cols" },
      h("section", { dataset: { role: "find" } }, h("h3", null, t("find_replace.find")),
        h("div", { class: "grid2" }, fld("find_replace.find_workout", findWorkout, "find.workout"), findSetField),
        findSetNumbers),
      h("section", { dataset: { role: "change" } }, h("h3", null, t("find_replace.change")),
        h("div", { class: "grid2" }, fld("find_replace.change_workout", chgWorkout, "change.workout"), chgSetField),
        chgSetParts,
        sizeRow,
        h("div", { class: "grid3" }, halfwayField, strengthField, fld("find_replace.slot", chgSlot, "change.slot")),
        resetBox)),
    h("h3", null, t("find_replace.preview")), box);

  const done = openDialog({
    titleKey: "find_replace.title", wide: true, body: bodyEl, actions: [],
    onOpen: (dlg) => {
      render(dlg.querySelector("footer"),
        h("span", { class: "small muted" }, t("find_replace.undo_hint")), h("span", { style: { flex: "1" } }),
        h("button", { type: "button", class: "btn", dataset: { action: "cancel" }, onclick: () => done.close(null) }, t("common.cancel")), applyBtn);
    },
  });
  syncScope();
  syncControls();
  run();
  return done;
}

/** The calendar's button: opens the dialog (kept here so calendar.js only wires it). */
export function findReplaceButton(o = {}) {
  return h("button", { type: "button", class: "btn small", dataset: { action: "find-replace" }, disabled: !!state.readOnly,
    title: t("find_replace.button_hint"), onclick: () => openFindReplaceDialog(o) }, t("find_replace.button"));
}
