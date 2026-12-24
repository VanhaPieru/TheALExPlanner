// Plan actions shared by the Plans screen and the calendar (WP10): the apply dialog (anchor, day shift with the
// weekday mapping, conflicts and their decisions, all previewed by the server before anything is written), the
// applied-plan actions (day shift or move, remove, save back to the plan with a diff first, update from the plan with
// a preview first, D-W185) and "new plan from the calendar". The browser decides nothing about where a day lands: every number and date shown comes from
// POST /api/plans/{id}/preview-apply or POST /api/calendar/instances/{id}/preview-shift.
//
// WP10c (D-W188, D-W189): a day may hold several sessions, so a plan day landing on a date that already has a session
// is no longer a forced choice: the dialogs list those days ("occupied") with Add alongside (the default), Replace,
// Skip or Move, and send on_conflict "add". The final race day stays protected (a conflict to decide). Save back lists
// its rows with a tick each: edits (ticked), plan days no longer on the calendar and sessions added by hand (unticked).

import { h, render, debounce } from "../components/dom.js";
import { t, enumLabel, fmtKm, fmtDist, distUnitLabel, fmtDate, fmtNumber, isoDate, parseDate, fmtDuration } from "../i18n.js";
import * as api from "../api.js";
import { state, planById, workoutById, typeByKey, typeColor, multiSport } from "../state.js";
import { openDialog, confirmDialog, toast } from "../components/dialog.js";
import { textInput, selectInput, numberInput, checkbox } from "../components/inputs.js";
import { field, showIssues, clearIssues } from "../components/fields.js";
import { typeChip } from "../components/chips.js";
import { shortName } from "./day-editor.js";
import { sizeText, sizeCell, hmmSeconds } from "../sports/index.js";
import { sportMark } from "./sports-common.js";

export const WEEKDAYS = ["Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"];
const todayIso = () => isoDate(new Date());
const addDays = (iso, n) => { const d = parseDate(iso); d.setDate(d.getDate() + n); return isoDate(d); };
const weekdayOf = (iso) => WEEKDAYS[(parseDate(iso).getDay() + 6) % 7];
const mondayOf = (iso) => addDays(iso, -WEEKDAYS.indexOf(weekdayOf(iso)));
const daysBetween = (a, b) => Math.round((parseDate(b) - parseDate(a)) / 86400000);
const signed = (n) => (n > 0 ? `+${n}` : n < 0 ? `−${-n}` : "0");
const undoToast = (message) => toast(message, { kind: "ok", action: { labelKey: "undo.undo", onClick: () => window.alex && window.alex.undo() } });

/** The plan's final race day, or null. */
export const finalRace = (plan) => ((plan && plan.days) || []).find((d) => d.race === "final") || null;

/** "W3 Tue" */
export const planDayLabel = (week, weekday) => t("plans.day_short", { week, weekday: enumLabel("weekday", weekday) });

/** The weekday mapping as chips: "Sun → Sat". */
function mappingNode(mapping) {
  const pairs = WEEKDAYS.filter((wd) => mapping && mapping[wd]).map((wd) => [wd, mapping[wd]]);
  if (!pairs.length) return h("p", { class: "small muted", dataset: { role: "mapping" } }, t("apply.mapping_none"));
  return h("div", { class: "mapping", dataset: { role: "mapping" } }, pairs.map(([a, b]) =>
    h("span", { class: "tag", dataset: { from: a, to: b } }, `${enumLabel("weekday", a)} → ${enumLabel("weekday", b)}`)));
}

/** The −3…+3 day-shift slider with its value. */
function shiftSlider(value, onChange) {
  const out = h("output", { class: "shift-value", dataset: { role: "shift-value" } }, signed(value));
  const input = h("input", {
    type: "range", min: "-3", max: "3", step: "1", value: String(value), class: "shift-range", "aria-label": t("apply.day_shift"),
    dataset: { role: "day-shift" }, "aria-valuetext": signed(value),
    oninput: (ev) => { const v = Number(ev.target.value); out.textContent = signed(v); ev.target.setAttribute("aria-valuetext", signed(v)); onChange(v); },
  });
  const scale = h("div", { class: "shift-scale small muted", "aria-hidden": "true" }, [-3, -2, -1, 0, 1, 2, 3].map((n) => h("span", null, signed(n))));
  return { el: h("div", { class: "shift-slider" }, h("div", { class: "row tight" }, input, out), scale), input, set: (v) => { input.value = String(v); out.textContent = signed(v); } };
}

const CHOICE_KEYS = {
  add: "apply.choice.add", replace: "apply.choice.replace", skip: "apply.choice.skip", keep_original_day: "apply.choice.keep_original_day",
  move_to: "apply.choice.move_to", drop: "apply.choice.drop",
};
const KIND_KEYS = {
  existing_entry: "apply.conflict.existing", on_race_day: "apply.conflict.on_race_day", today_or_past: "apply.conflict.today_or_past",
  frozen: "apply.conflict.frozen",
};

/**
 * The conflicts list with one decision per conflict. `decisions` (Map key -> {action, date}) is edited in place;
 * `origin` (Map key -> choices) keeps the choices a day was first offered. A conflict that is still listed although it
 * has a decision didn't get settled by it: its choice is cleared and the row says why. A race-day decision that ran
 * into another conflict (keeping the shakeout on its Saturday where Friday's run now is: `after_decision`) can only be
 * settled by Move or Drop, never by a default (D-W172). `dayName(key)` names another plan day ("W18 Fri · GA 8 km").
 */
function conflictsNode(conflicts, decisions, origin, onChange, dayName = () => "") {
  if (!conflicts.length) return null;
  const rows = conflicts.map((c) => {
    if (!origin.has(c.key)) origin.set(c.key, c.choices);
    const dec = decisions.get(c.key);
    let choices = origin.get(c.key);
    if (c.after_decision) choices = choices.filter((ch) => ch === "move_to" || ch === "drop");
    const failed = dec ? dec.action : null;                   // listed although decided: the decision didn't settle it
    const value = dec && dec.action === "move_to" && choices.includes("move_to") ? "move_to" : null;   // keep the date to fix
    const dateIn = textInput({ type: "date", value: (dec && dec.date) || c.suggested_date || "", ariaKey: "apply.move_to_date",
      onChange: (v) => { if (v) { decisions.set(c.key, { action: "move_to", date: v }); onChange(); } } });
    dateIn.el.hidden = value !== "move_to";
    const sel = selectInput({
      ariaKey: "apply.decision", allowEmpty: true, emptyKey: "apply.choose", value,
      options: choices.map((ch) => ({ value: ch, label: ch === "move_to" && c.suggested_date ? t("apply.choice.move_to_date", { date: fmtDate(c.suggested_date, "day") }) : t(CHOICE_KEYS[ch]) })),
      onChange: (v) => {
        if (!v) decisions.delete(c.key);
        else if (v === "move_to") {
          const d = dateIn.get() || c.suggested_date;
          if (!d) { decisions.delete(c.key); dateIn.el.hidden = false; dateIn.focus(); return; }     // the date first
          decisions.set(c.key, { action: v, date: d });
        } else decisions.set(c.key, { action: v });
        onChange();
      },
    });
    const what = c.kind === "existing_entry" && !c.existing && c.clashes_with
      ? t("apply.conflict.plan_clash", { day: dayName(c.clashes_with) || c.clashes_with })
      : [t(KIND_KEYS[c.kind] || "apply.conflict.existing"), existingText(c)];
    return h("li", { class: "conflict", dataset: { key: c.key, kind: c.kind, after: c.after_decision ? "1" : "" } },
      h("div", null, h("b", null, planDayLabel(c.week, c.weekday)), " → ", fmtDate(c.date, "day"), " · ", what),
      failed ? h("p", { class: "small warn-text", dataset: { role: "decision-failed" } },
        t("apply.conflict.decision_failed", { choice: t(CHOICE_KEYS[failed]) }), c.after_decision ? [" ", t("apply.conflict.only_move_drop")] : null) : null,
      h("div", { class: "row tight" }, sel.el, dateIn.el));
  });
  return h("section", { class: "conflicts", dataset: { role: "conflicts" } },
    h("h3", null, t("apply.conflicts_title")), h("ul", { class: "plain" }, rows));
}

/** " “GA 8 km” +1 more": the session(s) already on a conflict's or an occupied row's date. */
function existingText(c) {
  if (!c.existing) return null;
  const name = (workoutById(c.existing.workout) || {}).name || c.existing.workout;
  const more = Math.max(0, (c.existing_ids || []).length - 1);
  return [" ", h("span", { class: "muted" }, t("apply.conflict.existing_name", { name, dist: sizeText(c.existing) }),
    more ? [" ", t("apply.more_sessions", { count: more })] : null)];
}

/**
 * WP10c (D-W189): the days that land on a date which already has a session and were settled (by the default "add
 * alongside" or a decision), each with its choice: Add alongside, Replace, Skip, Move to (a date). A change is a
 * decision for that day (`decisions`, edited in place); `onChange` previews again.
 */
function occupiedNode(rows, decisions, onChange) {
  if (!rows || !rows.length) return null;
  const items = rows.map((c) => {
    const choices = (c.choices || []).filter((ch) => ["add", "replace", "skip", "move_to"].includes(ch));
    const dec = decisions.get(c.key);
    const value = dec ? dec.action : c.action;
    const dateIn = textInput({ type: "date", value: (dec && dec.date) || c.suggested_date || "", ariaKey: "apply.move_to_date",
      onChange: (v) => { if (v) { decisions.set(c.key, { action: "move_to", date: v }); onChange(); } } });
    dateIn.el.hidden = value !== "move_to";
    const sel = selectInput({
      ariaKey: "apply.decision", value: choices.includes(value) ? value : null,
      options: choices.map((ch) => ({ value: ch, label: ch === "move_to" && c.suggested_date ? t("apply.choice.move_to_date", { date: fmtDate(c.suggested_date, "day") }) : t(CHOICE_KEYS[ch]) })),
      onChange: (v) => {
        if (v === "move_to") {
          const d = dateIn.get() || c.suggested_date;
          // no free day to suggest: the date is asked first, the decision is made once it is typed
          if (!d) { decisions.delete(c.key); dateIn.el.hidden = false; dateIn.focus(); return; }
          decisions.set(c.key, { action: v, date: d });
        } else decisions.set(c.key, { action: v });
        onChange();
      },
    });
    sel.el.dataset.role = "occupied-choice";
    return h("li", { class: "occupied", dataset: { key: c.key, action: value || "" } },
      h("div", null, h("b", null, planDayLabel(c.week, c.weekday)), " → ", fmtDate(c.date, "day"), " · ", t("apply.conflict.existing"), existingText(c)),
      h("div", { class: "row tight" }, sel.el, dateIn.el));
  });
  return h("section", { class: "occupied-days", dataset: { role: "occupied" } },
    h("h3", null, t("apply.occupied_title", { count: rows.length })),
    h("p", { class: "small muted" }, t("apply.occupied_help")), h("ul", { class: "plain" }, items));
}

const decisionList = (decisions) => [...decisions.entries()].map(([conflict, d]) => ({ conflict, action: d.action, ...(d.date ? { date: d.date } : {}) }));

/** A table of proposed entries (apply preview, shift preview). */
function entriesTable(rows, conflictKeys, o = {}) {
  const sorted = [...rows].sort((a, b) => (a.entry.date < b.entry.date ? -1 : a.entry.date > b.entry.date ? 1 : 0));
  return h("div", { class: "preview-table-box" }, h("table", { class: "table small preview-table", dataset: { role: "entries" } },
    h("thead", null, h("tr", null, h("th", null, t("apply.col.plan_day")), h("th", null, t("apply.col.date")), h("th", null, t("apply.col.workout")), h("th", null, sizeHeading()))),
    h("tbody", null, sorted.map((p) => {
      const e = p.entry;
      const fp = e.from_plan || {};
      const wo = workoutById(e.workout);
      return h("tr", { class: [p.fixed && "final", conflictKeys.has(fp.day) && "has-conflict", p.shifted && "shifted"], dataset: { day: fp.day || "", date: e.date } },
        h("td", null, planDayLabel(fp.week, p.plan_weekday || fp.weekday),
          p.race ? [" · ", h("span", { class: ["tag", p.race === "final" && "race-final"] }, enumLabel("race_kind", p.race))] : null,
          p.own_offset ? [" ", h("span", { class: "tag", title: t("shift.own_offset_help") }, t("shift.own_offset", { days: signed(p.own_offset) }))] : null),
        h("td", null, o.from && o.from.get(e.id) && o.from.get(e.id) !== e.date ? [fmtDate(o.from.get(e.id), "day"), " → "] : null, fmtDate(e.date, "day")),
        h("td", null, wo ? [sportMark(wo.sport), " "] : null, typeChip({ color: typeColor(wo ? wo.type : null), text: p.name ? shortName(p.name) : (wo ? wo.name : e.workout) }),
          e.slot ? [" ", h("span", { class: "tag slot-tag" }, t(`slot.${e.slot}`))] : null,
          p.replaces ? [" ", h("span", { class: "tag warn" }, t("apply.replaces"))] : null,
          p.alongside && p.alongside.length ? [" ", h("span", { class: "tag", dataset: { role: "alongside" } }, t("apply.alongside"))] : null),
        h("td", { class: "num" }, sizeCell(e)));
    }))));
}

/** The heading of a column of session sizes: the distance unit, or "Size" once several sports are in use. */
const sizeHeading = () => (multiSport() ? t("plans.col_size") : distUnitLabel());

// ============================================================================= apply a plan
/** A default anchor date: the plan's final race weekday (race) or the next Monday (start), far enough out. */
function defaultDate(plan, anchor) {
  const today = todayIso();
  if (anchor === "start") return addDays(mondayOf(today), 7);
  const fr = finalRace(plan);
  let d = addDays(today, (plan.weeks || 1) * 7);
  while (fr && weekdayOf(d) !== fr.weekday) d = addDays(d, 1);
  return d;
}

/**
 * openApplyDialog(plan, {date, anchor}) -> Promise of the ApplyResult, or null when cancelled. `date` is where the
 * plan was dropped on the calendar (the race date of a plan with a final race, else a date in week 1's week).
 */
export async function openApplyDialog(plan, o = {}) {
  if (!plan) return null;
  const fr = finalRace(plan);
  let anchor = o.anchor || (fr ? "race" : "start");
  if (!fr) anchor = "start";
  let date = o.date || defaultDate(plan, anchor);
  let shift = 0;
  let policy = "add";                       // WP10c: a day that already has a session gets the plan's day beside it
  const decisions = new Map();
  const origin = new Map();
  let last = null;
  let gen = 0;

  const dayById = new Map((plan.days || []).map((d) => [d.id, d]));
  const dayName = (key) => {
    const d = dayById.get(key);
    if (!d) return key;
    const wo = workoutById(d.workout);
    return `${planDayLabel(d.week, d.weekday)} · ${wo ? wo.name : d.workout} ${sizeText(d)}`;
  };
  const anchorSel = selectInput({
    ariaKey: "apply.anchor", value: anchor,
    options: [{ value: "race", label: t("apply.anchor_race"), disabled: !fr }, { value: "start", label: t("apply.anchor_start") }],
    onChange: (v) => { anchor = v; dateLabel(); decisions.clear(); origin.clear(); run(); },
  });
  const dateIn = textInput({ type: "date", value: date, ariaKey: "apply.date", onChange: (v) => { if (v) { date = v; decisions.clear(); origin.clear(); run(); } } });
  const slider = shiftSlider(0, (v) => { shift = v; decisions.clear(); origin.clear(); later(); });
  const policySel = selectInput({
    ariaKey: "apply.on_conflict", value: policy,
    options: [{ value: "add", label: t("apply.policy.add") }, { value: "replace", label: t("apply.policy.replace") },
      { value: "skip", label: t("apply.policy.skip") }, { value: "ask", label: t("apply.policy.ask") }],
    onChange: (v) => { policy = v; decisions.clear(); origin.clear(); run(); },
  });
  const occupiedBox = h("div");
  const noteBox = h("div", { class: "small", dataset: { role: "note" } });
  const mapBox = h("div");
  const summary = h("p", { class: "small", dataset: { role: "summary" } });
  const conflictBox = h("div");
  const tableBox = h("div");
  const errorBox = h("div", { class: "field-issues" });
  const applyBtn = h("button", { type: "button", class: "btn primary", dataset: { action: "apply" }, disabled: true, onclick: () => doApply() }, t("apply.apply_button", { count: 0 }));

  const dateField = field({ labelKey: anchor === "race" ? "apply.date_race" : "apply.date_start", control: dateIn, path: "anchor_date" });
  const dateLabel = () => { const l = dateField.querySelector("label"); if (l) l.textContent = t(anchor === "race" ? "apply.date_race" : "apply.date_start"); };
  const leftBox = h("div");
  const body = h("div", { class: "apply-dialog" },
    h("div", { class: "grid3" },
      field({ labelKey: "apply.anchor", control: anchorSel, path: "anchor" }),
      dateField,
      field({ labelKey: "apply.on_conflict", control: policySel, path: "on_conflict" })),
    fr ? h("p", { class: "small muted" }, t("apply.final_race_in_plan", { week: fr.week, weekday: enumLabel("weekday", fr.weekday) })) : h("p", { class: "small muted" }, t("apply.no_final_race")),
    h("div", { class: "field", dataset: { field: "day_shift" } }, h("label", { class: "small" }, t("apply.day_shift")), slider.el,
      h("p", { class: "small muted field-help" }, t("apply.day_shift_help"))),
    mapBox, noteBox, errorBox, summary, leftBox, conflictBox, occupiedBox, tableBox);

  const draw = (pv) => {
    last = pv;
    const fixed = pv.entries.find((p) => p.fixed);
    const notes = [];
    if (anchor === "race" && pv.anchor_shift_days && fr) {
      notes.push(t("apply.anchor_shift_note", { days: t("apply.days_signed", { count: Math.abs(pv.anchor_shift_days), sign: pv.anchor_shift_days > 0 ? "+" : "−" }), plan_weekday: enumLabel("weekday", fr.weekday), race_weekday: enumLabel("weekday", weekdayOf(date)) }));
    }
    if (anchor === "start" && pv.week1_monday) notes.push(t("apply.week1_note", { date: fmtDate(pv.week1_monday, "day") }));
    if (fixed) notes.push(`🏁 ${t("apply.race_fixed", { date: fmtDate(fixed.entry.date, "day") })} · ${t("apply.tune_ups_move")}`);
    render(noteBox, notes.map((n) => h("p", { class: "callout small" }, n)));
    render(mapBox, mappingNode(pv.weekday_mapping));
    // nothing exists yet before today: days that would land there are conflicts (ask) or left out (skip), counted once
    const created = pv.entries.length - pv.conflicts.length;
    const pastConflicts = pv.conflicts.filter((c) => c.kind === "today_or_past").length;
    const skipped = pv.skipped || [];
    const pastLeft = Math.max(0, Math.min(skipped.length, (pv.past_days_unchanged || 0) - pastConflicts));
    const before = (n) => (n ? [" ", t("apply.summary_before_today", { count: n })] : null);
    render(summary,
      h("b", null, t("apply.summary_created", { count: created })),
      " · ", t("apply.summary_conflicts", { count: pv.conflicts.length }), before(pastConflicts),
      pv.replaced ? [" · ", t("apply.summary_replaced", { count: pv.replaced })] : null,
      pv.added_alongside ? [" · ", t("apply.summary_alongside", { count: pv.added_alongside })] : null,
      skipped.length ? [" · ", t("apply.summary_skipped", { count: skipped.length }), before(pastLeft)] : null);
    render(leftBox, skipped.length ? h("details", { class: "small left-out", dataset: { role: "left-out" }, open: skipped.length <= 6 },
      h("summary", null, t("apply.left_out_title", { count: skipped.length })),
      h("ul", { class: "plain" }, skipped.map((k) => h("li", { dataset: { key: k } }, dayName(k))))) : null);
    render(conflictBox, conflictsNode(pv.conflicts, decisions, origin, () => run(), dayName));
    render(occupiedBox, occupiedNode(pv.occupied, decisions, () => run()));
    render(tableBox, entriesTable(pv.entries, new Set(pv.conflicts.map((c) => c.key))));
    if (plan.draft) notes.unshift(t("plans.builder.draft_cant_apply"));
    render(noteBox, notes.map((n) => h("p", { class: "callout small" }, n)));
    applyBtn.disabled = pv.conflicts.length > 0 || created <= 0 || state.readOnly || !!plan.draft;
    applyBtn.textContent = t("apply.apply_button", { count: Math.max(0, created) });
  };

  const run = async () => {
    const my = ++gen;
    applyBtn.disabled = true;                              // until the preview of these choices is on screen
    clearIssues(body);
    render(errorBox);
    if (!date) return;
    try {
      const pv = await api.post(`/api/plans/${encodeURIComponent(plan.id)}/preview-apply`,
        { anchor_date: date, anchor, day_shift: shift, on_conflict: policy, decisions: decisionList(decisions) }, { expectIssues: true });
      if (my === gen) draw(pv);
    } catch (e) {
      if (my !== gen) return;
      e.handled = true;
      render(errorBox, h("p", { class: "field-issue", role: "alert" }, e.error || String(e)));
    }
  };
  const soon = debounce(run, 150);
  const later = () => { applyBtn.disabled = true; soon(); };

  const doApply = async () => {
    applyBtn.disabled = true;
    try {
      const res = await api.post(`/api/plans/${encodeURIComponent(plan.id)}/apply`,
        { anchor_date: date, anchor, day_shift: shift, on_conflict: policy, decisions: decisionList(decisions) }, { expectIssues: true });
      done.close(res);
      const first = res.entries.map((e) => e.date).sort()[0];
      undoToast(t("apply.applied", { name: plan.name, count: res.entries.length }));
      if (o.navigate !== false) location.hash = `#/calendar?instance=${encodeURIComponent(res.instance.id)}&date=${first || date}`;
    } catch (e) {
      if (e.kind === "invalid" || e.status === 409) {
        e.handled = true;
        render(errorBox, h("p", { class: "field-issue", role: "alert" }, e.error));
        showIssues(body, e.issues || []);
        run();
      } else throw e;
    }
  };

  const done = openDialog({
    title: `${t("apply.title")}: ${plan.name}`, wide: true, body, actions: [],
    onOpen: (dlg) => {
      render(dlg.querySelector("footer"),
        h("span", { class: "small muted" }, t("apply.undo_hint")), h("span", { style: { flex: "1" } }),
        h("button", { type: "button", class: "btn", dataset: { action: "cancel" }, onclick: () => done.close(null) }, t("common.cancel")), applyBtn);
    },
  });
  run();
  return done;
}

// ============================================================================= applied plans: shift / move, remove
/** openShiftDialog(row) (an InstanceRow): day shift (final race fixed) or move the whole plan; future days only. */
export async function openShiftDialog(row) {
  const inst = row.instance;
  const hasFinal = !!row.final_race_date;
  let mode = "day_shift";
  let shift = inst.day_shift || 0;
  const raceAnchor = inst.anchor === "race";
  const fromDate = raceAnchor ? (row.final_race_date || inst.anchor_date) : mondayOf(inst.anchor_date);
  let target = fromDate;
  const decisions = new Map();
  const origin = new Map();
  let gen = 0;

  const modeSel = selectInput({ ariaKey: "shift.mode_label", value: mode, options: [
    { value: "day_shift", label: t(hasFinal ? "shift.mode.day_shift" : "shift.mode.day_shift_no_race") },
    { value: "move", label: t("shift.mode.move") }], onChange: (v) => { mode = v; decisions.clear(); origin.clear(); layout(); run(); } });
  const slider = shiftSlider(shift, (v) => { shift = v; decisions.clear(); origin.clear(); later(); });
  const dateIn = textInput({ type: "date", value: target, ariaKey: raceAnchor ? "shift.new_race_date" : "shift.new_start_date",
    onChange: (v) => { if (v) { target = v; decisions.clear(); origin.clear(); run(); } } });
  const shiftBox = h("div", { class: "field", dataset: { field: "day_shift" } }, h("label", { class: "small" }, t("shift.day_shift")), slider.el,
    h("p", { class: "small muted field-help" }, t("apply.day_shift_help")));
  const moveBox = field({ labelKey: raceAnchor ? "shift.new_race_date" : "shift.new_start_date", control: dateIn, path: "move_days",
    helpKey: raceAnchor ? "shift.move_help" : "shift.move_help_start" });
  const mapBox = h("div");
  const summary = h("p", { class: "small", dataset: { role: "summary" } });
  const conflictBox = h("div");
  const occupiedBox = h("div");
  const tableBox = h("div");
  const errorBox = h("div", { class: "field-issues" });
  const goBtn = h("button", { type: "button", class: "btn primary", dataset: { action: "shift" }, disabled: true, onclick: () => go() }, t("shift.apply_button", { count: 0 }));
  const layout = () => { shiftBox.hidden = mode !== "day_shift"; moveBox.hidden = mode !== "move"; };

  const req = () => {
    const out = { decisions: decisionList(decisions), on_conflict: "add" };      // WP10c: beside a session by default
    if (mode === "day_shift") out.day_shift = shift;
    else out.move_days = raceAnchor ? daysBetween(fromDate, target) : 7 * Math.round(daysBetween(fromDate, mondayOf(target)) / 7);
    return out;
  };
  const before = new Map();
  const byDay = new Map();
  for (const e of state.ws.calendar || []) if (e.from_plan && e.from_plan.instance === inst.id) { before.set(e.id, e.date); byDay.set(e.from_plan.day, e); }
  const dayName = (key) => {
    const e = byDay.get(key);
    if (!e) return key;
    const wo = workoutById(e.workout);
    return `${planDayLabel(e.from_plan.week, e.from_plan.weekday)} · ${wo ? wo.name : e.workout} ${sizeText(e)}`;
  };

  const run = async () => {
    const my = ++gen;
    goBtn.disabled = true;                              // until the preview of these choices is on screen
    render(errorBox);
    try {
      const pv = await api.post(`/api/calendar/instances/${encodeURIComponent(inst.id)}/preview-shift`, req(), { expectIssues: true });
      if (my !== gen) return;
      render(mapBox, mode === "day_shift" ? mappingNode(pv.weekday_mapping) : null);
      render(summary, h("b", null, t("shift.summary_future", { count: pv.future_days_move })), " · ", t("apply.summary_past", { count: pv.past_days_unchanged }),
        " · ", t("apply.summary_conflicts", { count: pv.conflicts.length }));
      render(conflictBox, conflictsNode(pv.conflicts, decisions, origin, () => run(), dayName));
      render(occupiedBox, occupiedNode(pv.occupied, decisions, () => run()));
      render(tableBox, pv.moves.length ? entriesTable(pv.moves, new Set(pv.conflicts.map((c) => c.key)), { from: before }) : h("p", { class: "small muted" }, t("shift.nothing_moves")));
      goBtn.disabled = pv.conflicts.length > 0 || state.readOnly;
      goBtn.textContent = t("shift.apply_button", { count: pv.future_days_move });
    } catch (e) {
      if (my !== gen) return;
      e.handled = true;
      render(errorBox, h("p", { class: "field-issue", role: "alert" }, e.error || String(e)));
    }
  };
  const soon = debounce(run, 150);
  const later = () => { goBtn.disabled = true; soon(); };
  const go = async () => {
    goBtn.disabled = true;
    try {
      const res = await api.post(`/api/calendar/instances/${encodeURIComponent(inst.id)}/shift`, req(), { expectIssues: true });
      done.close(res);
      undoToast(t("shift.done", { count: res.updated.length + res.deleted.length }));
    } catch (e) {
      if (e.kind === "invalid" || e.status === 409) { e.handled = true; render(errorBox, h("p", { class: "field-issue", role: "alert" }, e.error)); run(); } else throw e;
    }
  };
  const body = h("div", { class: "apply-dialog shift-dialog" },
    h("p", { class: "small muted" }, t("shift.current", { anchor: fmtDate(raceAnchor ? fromDate : inst.anchor_date, "day"), shift: signed(inst.day_shift || 0) })),
    h("div", { class: "grid2" }, field({ labelKey: "shift.mode_label", control: modeSel, path: "mode" })),
    shiftBox, moveBox, mapBox, h("p", { class: "small muted" }, t("shift.future_only")), errorBox, summary, conflictBox, occupiedBox, tableBox);
  layout();
  const done = openDialog({
    title: `${t("shift.title")}: ${row.plan_name}`, wide: true, body, actions: [],
    onOpen: (dlg) => {
      render(dlg.querySelector("footer"), h("span", { class: "small muted" }, t("shift.undo_hint")), h("span", { style: { flex: "1" } }),
        h("button", { type: "button", class: "btn", dataset: { action: "cancel" }, onclick: () => done.close(null) }, t("common.cancel")), goBtn);
    },
  });
  run();
  return done;
}

/** Remove a whole applied plan (its unfrozen days from today on; past days stay as history). */
export async function removeAppliedPlan(row) {
  const past = row.entries - row.future_entries;
  const ok = await confirmDialog({
    titleKey: "shift.remove_title", danger: true, confirmKey: "shift.remove_confirm_button",
    message: [t("shift.remove_message", { name: row.plan_name, count: row.future_entries }), past ? t("shift.remove_past", { count: past }) : ""].filter(Boolean).join(" "),
  });
  if (!ok) return null;
  const res = await api.del(`/api/calendar/instances/${encodeURIComponent(row.instance.id)}`);
  undoToast(t("shift.removed", { count: res.deleted.length }));
  return res;
}

// ============================================================================= save back to the plan
function fieldValue(k, v) {
  if (v === null || v === undefined || (Array.isArray(v) && !v.length) || (typeof v === "object" && !Array.isArray(v) && !Object.keys(v).length)) return "—";
  if (k === "workout") return (workoutById(v) || {}).name || v;
  if (k === "km") return fmtKm(v);
  if (k === "duration") return fmtDuration(hmmSeconds(v));
  if (k === "halfway") return v ? t("common.yes") : t("common.no");
  if (k === "overrides") return t("plans.save_back.n_changed", { count: Object.keys(v).length });
  if (k === "removed") return t("plans.save_back.n_removed", { count: v.length });
  if (k === "added") return t("plans.save_back.n_added", { count: v.length });
  if (k === "local_blocks") return t("plans.save_back.own_order");
  if (k === "sport") return enumLabel("sport", v);
  return String(v);
}

/**
 * openSaveBackDialog(row): the applied plan's calendar pushed back into the library plan, row by row (D-W175 amended by
 * WP10c, D-W193): edits to its sessions (ticked), plan days no longer on the calendar and sessions added by hand inside
 * the plan's weeks (unticked). Only the ticked rows are written; the rows come from the server (a read, D-W180).
 */
export async function openSaveBackDialog(row) {
  const inst = row.instance;
  const plan = planById(inst.plan);
  if (!plan) { toast(t("plans.save_back.no_plan"), { kind: "warn" }); return null; }
  const res = await api.post(`/api/plans/${encodeURIComponent(plan.id)}/preview-save-from-instance`, { instance: inst.id, mode: "overwrite" });
  const days = new Map((plan.days || []).map((d) => [d.id, d]));
  const items = res.diff.filter((x) => x.kind === "plan_day");
  const ticked = new Set(items.filter((x) => x.ticked).map((x) => x.key));
  const countBox = h("p", { class: "small", dataset: { role: "ticked-count" } });
  const drawCount = () => {
    countBox.textContent = t("plans.save_back.ticked", { count: ticked.size, total: items.length });
    for (const b of buttons) b.disabled = state.readOnly || !ticked.size;
  };
  const buttons = [];
  const tick = (d) => {
    const cb = checkbox({ ariaKey: "plans.save_back.include_label", checked: ticked.has(d.key), onChange: (v) => { if (v) ticked.add(d.key); else ticked.delete(d.key); drawCount(); } });
    cb.input.dataset.role = "include";
    cb.input.dataset.key = d.key;
    cb.input.setAttribute("aria-label", t("plans.save_back.include_label"));
    return cb.el;
  };
  const dayCell = (d) => {
    const day = days.get(d.key);
    const w = d.week ?? (day ? day.week : null);
    const wd = d.weekday || (day ? day.weekday : null);
    return [w ? planDayLabel(w, wd) : d.id, d.slot ? [" ", h("span", { class: "tag slot-tag" }, t(`slot.${d.slot}`))] : null];
  };
  const what = (d) => [sessionCell(null, d.workout, d.km, d.duration), d.date ? [" ", h("span", { class: "muted" }, fmtDate(d.date, "day"))] : null];
  const group = (change, rows) => {
    if (!rows.length) return null;
    const head = change === "changed"
      ? h("tr", null, h("th", null, t("plans.save_back.col.include")), h("th", null, t("plans.save_back.day")), h("th", null, t("plans.save_back.change")),
        h("th", null, t("plans.save_back.before")), h("th", null, t("plans.save_back.after")))
      : h("tr", null, h("th", null, t("plans.save_back.col.include")), h("th", null, t("plans.save_back.day")), h("th", null, t("apply.col.workout")),
        h("th", null, t("plans.save_back.change")));
    const body = rows.flatMap((d) => {
      if (change !== "changed") {
        return [h("tr", { dataset: { key: d.key, change } }, h("td", null, tick(d)), h("td", null, dayCell(d)), h("td", null, what(d)),
          h("td", null, change === "removed" ? t("plans.save_back.row.removed") : t("plans.save_back.row.added", { day: planDayLabel(d.week, d.weekday) })))];
      }
      const fields = Object.entries(d.fields || {});
      return fields.map(([k, [b, a]], i) => h("tr", { dataset: { key: d.key, change, day: d.key, field: k } },
        i === 0 ? h("td", { rowspan: String(fields.length) }, tick(d)) : null,
        i === 0 ? h("td", { rowspan: String(fields.length) }, dayCell(d)) : null,
        h("td", null, t(`plans.save_back.field.${k}`)), h("td", null, fieldValue(k, b)), h("td", null, fieldValue(k, a))));
    });
    return h("section", { class: "save-back-group", dataset: { role: "save-back-group", group: change } },
      h("h3", null, t(`plans.save_back.group.${change}`)),
      h("div", { class: "preview-table-box" }, h("table", { class: "table small", dataset: { role: "diff", group: change } }, h("thead", null, head), h("tbody", null, body))));
  };
  const nameIn = textInput({ value: t("plans.save_back.new_name", { name: plan.name }), ariaKey: "plans.save_back.name" });
  const errorBox = h("div", { class: "field-issues" });
  const body = h("div", { class: "save-back", dataset: { role: "save-back" } },
    h("p", { class: "small muted" }, t("plans.save_back.help")),
    items.length ? [group("changed", items.filter((d) => d.change === "changed")), group("removed", items.filter((d) => d.change === "removed")),
      group("added", items.filter((d) => d.change === "added")), countBox]
      : h("p", { class: "callout small", dataset: { role: "no-changes" } }, t("plans.save_back.none")),
    h("p", { class: "small muted" }, t("plans.save_back.scope")),
    items.length ? field({ labelKey: "plans.save_back.name", control: nameIn, path: "name", helpKey: "plans.save_back.name_help" }) : null,
    errorBox);
  const save = async (mode) => {
    try {
      const out = await api.post(`/api/plans/${encodeURIComponent(plan.id)}/save-from-instance`,
        { instance: inst.id, mode, name: mode === "new" ? nameIn.get() : undefined, confirm: true, include: [...ticked] }, { expectIssues: true });
      done.close(out);
      undoToast(t("plans.save_back.saved", { name: out.plan.name }));
    } catch (e) {
      if (e.kind === "invalid") { e.handled = true; render(errorBox, h("p", { class: "field-issue", role: "alert" }, e.error)); } else throw e;
    }
  };
  const done = openDialog({
    title: `${t("plans.save_back.title")}: ${plan.name}`, wide: true, body, actions: [],
    onOpen: (dlg) => {
      if (items.length) {
        buttons.push(h("button", { type: "button", class: "btn", dataset: { action: "save-new" }, onclick: () => save("new") }, t("plans.save_back.as_new")),
          h("button", { type: "button", class: "btn primary", dataset: { action: "overwrite" }, onclick: () => save("overwrite") }, t("plans.save_back.overwrite")));
      }
      render(dlg.querySelector("footer"), h("span", { style: { flex: "1" } }),
        h("button", { type: "button", class: "btn", dataset: { action: "cancel" }, onclick: () => done.close(null) }, t(items.length ? "common.cancel" : "common.close")),
        buttons);
      drawCount();
    },
  });
  return done;
}

// ============================================================================= update the calendar from the plan
const UPDATE_GROUPS = ["edited", "changed", "moved", "added", "removed"];

/** A session's chip and size for the update table ("—" when there is none). */
function sessionCell(name, workout, km, duration) {
  if (!workout) return "—";
  const wo = workoutById(workout);
  return [wo ? [sportMark(wo.sport), " "] : null, typeChip({ color: typeColor(wo ? wo.type : null), text: name ? shortName(name) : (wo ? wo.name : workout) }), " ", h("span", { class: "muted" }, sizeText({ km, duration }))];
}

/**
 * openUpdateFromPlanDialog(row) (an InstanceRow): what the library plan as it is now would change on the applied plan's
 * future days (D-W185), grouped: your edits (keep or take the plan's, keep by default), changed, moved, added, removed;
 * the conflicts as in the apply dialog; then *Update the calendar* as one undoable change. Everything shown comes
 * from POST /api/calendar/instances/{id}/preview-update-from-plan (a read: it works read-only, the button doesn't).
 */
export async function openUpdateFromPlanDialog(row) {
  const inst = row.instance;
  const plan = planById(inst.plan);
  if (!plan) { toast(t("update.no_plan"), { kind: "warn" }); return null; }
  let policy = "add";                       // WP10c (D-W189): beside a session already there, by default
  const take = new Set();
  const decisions = new Map();
  const origin = new Map();
  let gen = 0;
  const dayById = new Map((plan.days || []).map((d) => [d.id, d]));
  const dayName = (key) => {
    const d = dayById.get(key);
    if (!d) return key;
    const wo = workoutById(d.workout);
    return `${planDayLabel(d.week, d.weekday)} · ${wo ? wo.name : d.workout} ${sizeText(d)}`;
  };
  const policySel = selectInput({
    ariaKey: "update.policy", value: policy,
    options: [{ value: "add", label: t("apply.policy.add") }, { value: "replace", label: t("apply.policy.replace") },
      { value: "skip", label: t("apply.policy.skip") }, { value: "ask", label: t("apply.policy.ask") }],
    onChange: (v) => { policy = v; decisions.clear(); run(); },
  });
  const occupiedBox = h("div");
  const summary = h("div", { class: "small", dataset: { role: "summary" } });
  const errorBox = h("div", { class: "field-issues" });
  const conflictBox = h("div");
  const groupsBox = h("div", { class: "update-groups" });
  const goBtn = h("button", { type: "button", class: "btn primary", dataset: { action: "update" }, disabled: true, onclick: () => go() }, t("update.apply_button"));
  // the default for conflicts only matters once there are some (or once it was changed)
  const policyBox = h("div", { class: "grid3", hidden: true }, field({ labelKey: "update.policy", control: policySel, path: "on_conflict" }));

  const choiceCell = (r) => {
    if (!r.edited) return null;
    const sel = selectInput({
      ariaKey: "update.col.choice", value: take.has(r.key) ? "take" : "keep",
      options: r.change === "removed"
        ? [{ value: "keep", label: t("update.keep_session") }, { value: "take", label: t("update.remove_session") }]
        : [{ value: "keep", label: t("update.keep") }, { value: "take", label: t("update.take") }],
      onChange: (v) => { if (v === "take") take.add(r.key); else take.delete(r.key); run(); },
    });
    sel.el.dataset.role = "choice";
    return h("td", null, sel.el, r.base_unknown ? h("p", { class: "small muted", dataset: { role: "base-unknown" } }, t("update.base_unknown")) : null);
  };
  const dateCell = (r) => {
    const a = r.date_before, b = r.date_after;
    if (a && b && a !== b) return [fmtDate(a, "day"), " → ", h("b", null, fmtDate(b, "day"))];
    return (b || a) ? fmtDate(b || a, "day") : "—";
  };
  const planCell = (r) => {
    if (r.change === "removed") return h("span", { class: "muted" }, t(r.date_after === null && r.entry_id && dayById.has(r.key) ? "update.dropped" : "update.not_in_plan"));
    if (r.skipped) return h("span", { class: "muted" }, t("update.left_out"));
    const changes = Object.entries(r.fields || {}).map(([k, [b, a]]) => h("li", { dataset: { field: k } }, `${t(`plans.save_back.field.${k}`)}: ${fieldValue(k, b)} → ${fieldValue(k, a)}`));
    return [sessionCell(r.name_after, r.workout_after, r.km_after, r.duration_after), changes.length ? h("ul", { class: "plain small muted field-changes" }, changes) : null];
  };
  const table = (g, rows) => h("table", { class: "table small preview-table", dataset: { role: "update-rows", group: g } },
    h("thead", null, h("tr", null, h("th", null, t("apply.col.plan_day")), h("th", null, t("apply.col.date")),
      h("th", null, t("update.col.now")), h("th", null, t("update.col.plan")), g === "edited" ? h("th", null, t("update.col.choice")) : null)),
    h("tbody", null, rows.map((r) => h("tr", { class: [r.conflict && "has-conflict", r.take && "take"], dataset: { key: r.key, change: r.change } },
      h("td", null, planDayLabel(r.week || r.week_before, r.weekday || r.weekday_before),
        r.race ? [" · ", h("span", { class: ["tag", r.race === "final" && "race-final"] }, enumLabel("race_kind", r.race))] : null,
        r.own_offset ? [" ", h("span", { class: "tag", title: t("shift.own_offset_help") }, t("shift.own_offset", { days: signed(r.own_offset) }))] : null,
        r.conflict ? [" ", h("span", { class: "tag warn" }, t("update.conflict"))] : null),
      h("td", null, dateCell(r)),
      h("td", null, sessionCell(r.name_before, r.workout_before, r.km_before, r.duration_before)),
      h("td", null, planCell(r)),
      g === "edited" ? choiceCell(r) : null))));

  const draw = (pv) => {
    const c = pv.counts || {};
    const parts = UPDATE_GROUPS.filter((g) => c[g]).map((g) => t(`update.summary.${g}`, { count: c[g] }));
    if (pv.conflicts.length) parts.push(t("apply.summary_conflicts", { count: pv.conflicts.length }));
    const past = [t("apply.summary_past", { count: pv.past_days_unchanged }), pv.past_days_differ ? [" ", t("update.summary_past_differ", { count: pv.past_days_differ })] : null];
    render(summary,
      pv.up_to_date ? h("p", { class: "callout small", dataset: { role: "up-to-date" } }, t("update.up_to_date")) : h("p", null, h("b", null, parts.join(" · ")), " · ", past),
      pv.up_to_date && pv.past_days_unchanged ? h("p", { class: "muted" }, past) : null,
      pv.past_days_not_added ? h("p", { class: "muted" }, t("update.summary_not_added", { count: pv.past_days_not_added })) : null);
    render(errorBox, pv.error ? h("p", { class: "field-issue", role: "alert", dataset: { role: "update-error" } }, pv.error) : null);
    render(conflictBox, conflictsNode(pv.conflicts, decisions, origin, () => run(), dayName));
    render(occupiedBox, occupiedNode(pv.occupied, decisions, () => run()));
    render(groupsBox, UPDATE_GROUPS.map((g) => {
      const rows = pv.rows.filter((r) => (g === "edited" ? r.edited : !r.edited && r.change === g));
      if (!rows.length) return null;
      return h("section", { class: "update-group", dataset: { role: "update-group", group: g } },
        h("h3", null, t(`update.group.${g}`, { count: rows.length })),
        g === "edited" ? h("p", { class: "small muted" }, t("update.edited_help")) : null,
        h("div", { class: "preview-table-box" }, table(g, rows)));
    }));
    policyBox.hidden = !pv.conflicts.length && !(pv.occupied || []).length && policy === "add";
    goBtn.disabled = state.readOnly || !!pv.error || pv.conflicts.length > 0 || pv.up_to_date;
  };

  const run = async () => {
    const my = ++gen;
    goBtn.disabled = true;                              // until the preview of these choices is on screen
    try {
      const pv = await api.post(`/api/calendar/instances/${encodeURIComponent(inst.id)}/preview-update-from-plan`,
        { take_plan: [...take], on_conflict: policy, decisions: decisionList(decisions) }, { expectIssues: true });
      if (my === gen) draw(pv);
    } catch (e) {
      if (my !== gen) return;
      e.handled = true;
      render(errorBox, h("p", { class: "field-issue", role: "alert" }, e.error || String(e)));
    }
  };
  const go = async () => {
    goBtn.disabled = true;
    try {
      const res = await api.post(`/api/calendar/instances/${encodeURIComponent(inst.id)}/update-from-plan`,
        { take_plan: [...take], on_conflict: policy, decisions: decisionList(decisions) }, { expectIssues: true });
      done.close(res);
      undoToast(t("update.done", { name: plan.name, count: res.created.length + res.updated.length + res.deleted.length }));
    } catch (e) {
      if (e.kind === "invalid" || e.status === 409) { e.handled = true; render(errorBox, h("p", { class: "field-issue", role: "alert" }, e.error)); run(); } else throw e;
    }
  };
  const body = h("div", { class: "apply-dialog update-dialog", dataset: { role: "update-dialog" } },
    h("p", { class: "small muted" }, t("update.help")),
    state.readOnly ? h("p", { class: "callout small", dataset: { role: "read-only" } }, t("update.read_only")) : null,
    errorBox, summary, policyBox, conflictBox, occupiedBox, groupsBox,
    h("p", { class: "small muted" }, t("update.garmin_note")));
  const done = openDialog({
    title: `${t("update.title")}: ${row.plan_name}`, wide: true, body, actions: [],
    onOpen: (dlg) => {
      render(dlg.querySelector("footer"), h("span", { class: "small muted" }, t("update.undo_hint")), h("span", { style: { flex: "1" } }),
        h("button", { type: "button", class: "btn", dataset: { action: "cancel" }, onclick: () => done.close(null) }, t("common.cancel")), goBtn);
    },
  });
  run();
  return done;
}

// ============================================================================= a new plan from the calendar
/** openFromCalendarDialog({from, to}) -> the new plan, or null. Races are marked per session of the range. */
export async function openFromCalendarDialog(o = {}) {
  let from = o.from || mondayOf(todayIso());
  let to = o.to || addDays(from, 27);
  const races = new Map();          // date -> "final" | "tune_up"
  let gen = 0;
  const fromIn = textInput({ type: "date", value: from, ariaKey: "common.from", onChange: (v) => { if (v) { from = v; load(); } } });
  const toIn = textInput({ type: "date", value: to, ariaKey: "common.to", onChange: (v) => { if (v) { to = v; load(); } } });
  const nameIn = textInput({ value: o.name || "", ariaKey: "plans.from_calendar.name", placeholder: t("plans.from_calendar.name_placeholder") });
  const anchorSel = selectInput({ ariaKey: "plans.builder.anchor", value: null, allowEmpty: true, emptyKey: "plans.from_calendar.anchor_auto",
    options: [{ value: "race", label: enumLabel("anchor", "race") }, { value: "start", label: enumLabel("anchor", "start") }] });
  const listBox = h("div", { class: "preview-table-box" });
  const errorBox = h("div", { class: "field-issues" });
  const load = async () => {
    const my = ++gen;
    if (!from || !to || to < from) { render(listBox, h("p", { class: "small muted" }, t("plans.from_calendar.bad_range"))); return; }
    const rows = await api.get("/api/calendar", { query: { from, to, resolved: "true" } });
    if (my !== gen) return;
    for (const d of [...races.keys()]) if (d < from || d > to) races.delete(d);
    render(listBox, rows.length ? h("table", { class: "table small", dataset: { role: "range-sessions" } },
      h("thead", null, h("tr", null, h("th", null, t("apply.col.date")), h("th", null, t("apply.col.workout")), h("th", null, sizeHeading()), h("th", null, t("plans.from_calendar.race")))),
      h("tbody", null, rows.map((r) => {
        const sel = selectInput({ ariaKey: "plans.from_calendar.race", value: races.get(r.date) || null, allowEmpty: true, emptyKey: "day_editor.race_none",
          options: [{ value: "final", label: enumLabel("race_kind", "final") }, { value: "tune_up", label: enumLabel("race_kind", "tune_up") }],
          onChange: (v) => {
            if (v === "final") for (const [d, k] of [...races]) if (k === "final" && d !== r.date) { races.delete(d); const other = listBox.querySelector(`tr[data-date="${d}"] select`); if (other) other.value = "0"; }
            if (v) races.set(r.date, v); else races.delete(r.date);
          } });
        return h("tr", { dataset: { date: r.date } }, h("td", null, fmtDate(r.date, "day")),
          h("td", null, sportMark(r.sport), multiSport() ? " " : null, typeChip({ color: typeColor(r.type), text: shortName(r.name) || ((workoutById(r.workout) || {}).name || r.workout) })),
          h("td", { class: "num" }, sizeCell(r, r.frozen && r.frozen_snapshot ? r.frozen_snapshot.km : r.km)), h("td", null, sel.el));
      }))) : h("p", { class: "small muted" }, t("plans.from_calendar.empty")));
  };
  const body = h("div", { class: "from-calendar" },
    h("p", { class: "small muted" }, t("plans.from_calendar.help")),
    h("div", { class: "grid3" }, field({ labelKey: "common.from", control: fromIn, path: "from" }), field({ labelKey: "common.to", control: toIn, path: "to" }),
      field({ labelKey: "plans.builder.anchor", control: anchorSel, path: "anchor" })),
    field({ labelKey: "plans.from_calendar.name", control: nameIn, path: "name" }),
    h("p", { class: "small muted" }, t("plans.builder.races_help")),
    listBox, errorBox);
  const create = async () => {
    clearIssues(body);
    render(errorBox);
    try {
      const made = await api.post("/api/plans/from-calendar", { from, to, name: nameIn.get() || "", races: Object.fromEntries(races), ...(anchorSel.get() ? { anchor: anchorSel.get() } : {}) }, { expectIssues: true });
      done.close(made);
      undoToast(t("plans.from_calendar.created", { name: made.name, count: made.days.length }));
      location.hash = `#/plans/${encodeURIComponent(made.id)}`;
    } catch (e) {
      if (e.kind === "invalid") {
        e.handled = true;
        const left = showIssues(body, e.issues || []);
        render(errorBox, h("p", { class: "field-issue", role: "alert" }, e.error));
        return left;
      }
      throw e;
    }
    return null;
  };
  const done = openDialog({
    titleKey: "plans.from_calendar.title", wide: true, body, actions: [],
    onOpen: (dlg) => {
      render(dlg.querySelector("footer"), h("span", { style: { flex: "1" } }),
        h("button", { type: "button", class: "btn", dataset: { action: "cancel" }, onclick: () => done.close(null) }, t("common.cancel")),
        h("button", { type: "button", class: "btn primary", dataset: { action: "create" }, disabled: state.readOnly, onclick: () => create() }, t("plans.from_calendar.create")));
    },
  });
  load();
  return done;
}

// ============================================================================= a new plan
/** openNewPlanDialog() -> the created plan, or null: name, weeks, anchor; an empty grid to fill. */
export async function openNewPlanDialog(sport) {
  const nameIn = textInput({ value: "", ariaKey: "plans.builder.name", placeholder: t("plans.new.name_placeholder") });
  const weeksIn = numberInput({ value: 8, min: 1, max: 60, integer: true, ariaKey: "plans.new.weeks", allowEmpty: false });
  const body = h("div", null, field({ labelKey: "plans.builder.name", control: nameIn, path: "name" }),
    field({ labelKey: "plans.new.weeks", control: weeksIn, path: "weeks" }), h("p", { class: "small muted" }, t("plans.new.help")));
  const v = await openDialog({ titleKey: "plans.new.title", body, actions: [{ labelKey: "common.cancel", value: null }, { labelKey: "plans.new.create", value: "ok", kind: "primary" }] });
  if (v !== "ok") return null;
  const name = (nameIn.get() || "").trim() || t("plans.new.default_name");
  const weeks = Math.max(1, Math.min(60, Math.round(weeksIn.get() || 8)));
  return api.post("/api/plans", { id: "", name, sport, weeks, anchor: "start", days: [], week_labels: Array(weeks).fill(null) });
}
