// Sets. WP7: the set library (filter by sport and kind, pattern / custom badge, where-used, duplicate, delete) and the
// set builder (kind, pattern or custom, segments, recovery, sets, rest between sets, name override, a live preview
// with sample values). Saving a set that is in use shows the impact first (D-W89 style, D-W112).
// The browser computes nothing: the preview is POST /api/preview/set, the impact POST /api/impact.
// A sport adds its own field to a segment (web/sports/ blocks.fields); what is typed there and isn't a value yet counts
// as unsaved and stops Save (blocks.typing), like any field here that can't be read.

import { h, render, once } from "../components/dom.js";
import { t, enumLabel, fmtNumber, fmtKm } from "../i18n.js";
import * as api from "../api.js";
import { state, on, setById, zoneByKey, workoutById, planById, issuesFor, sportInfo, defaultSport, enabledSports, sportOf, zoneRows } from "../state.js";
import { zoneOptionLabel } from "../components/zones.js";
import { libraryList } from "../components/library-list.js";
import { previewPane } from "../components/preview-pane.js";
import { paramsEditor, patternDefaults, paramsFor } from "../components/set-picker.js";
import { numberInput, paceInput, selectInput, textInput, checkbox, segmented, unitPicker } from "../components/inputs.js";
import { field, showIssues, clearIssues, focusField, redrawer, stopAtRefused } from "../components/fields.js";
import { openDialog, confirmDialog, toast } from "../components/dialog.js";
import { whereUsedText } from "./common.js";
import { sportSwitch, askSport } from "./sports-common.js";
import { openShareDialog } from "./share-export.js";
import { openImportDialog } from "./share-import.js";
import { sportUI, profileSport } from "../sports/index.js";
import { keptWorkout } from "./workouts.js";
import { storedWatch } from "./changed-elsewhere.js";

const clone = (x) => JSON.parse(JSON.stringify(x));
const isNum = (v) => v !== null && v !== undefined;

const SEGMENT_KEYS = ["reps", "length", "unit", "target", "note", "recovery"];

/** A set as the API takes it: null recovery keys left out; what a segment holds that isn't listed here is kept. */
export function cleanSet(d) {
  const seg = (s) => {
    const r = s.recovery;
    const rec = r ? Object.fromEntries(Object.entries(r).filter(([, v]) => v !== null && v !== undefined && v !== "")) : null;
    const own = Object.fromEntries(Object.entries(s).filter(([k, v]) => !SEGMENT_KEYS.includes(k) && isNum(v)));
    return { reps: s.reps ?? null, length: s.length ?? null, unit: s.unit || "m", target: s.target || null, note: s.note || null, recovery: rec, ...own };
  };
  return {
    id: d.id || "", name: d.name || "", sport: d.sport || defaultSport(), kind: d.kind, pattern: !!d.pattern, sets: d.sets || 1,
    skip_last_recovery: !!d.skip_last_recovery, between_sets: d.between_sets || null, name_override: d.name_override || null,
    segments: (d.segments || []).map(seg),
  };
}

/** What a set holds, a line each, for the question when it was changed elsewhere (changed-elsewhere.js). */
export function setFields(s) {
  const d = cleanSet(s);
  const zone = (key) => (key ? (zoneByKey(key) || {}).name || key : "");
  const yes = (v) => t(v ? "common.yes" : "common.no");
  const metric = ({ km: far }) => (isNum(far) ? `${fmtNumber(far, 2)} ${enumLabel("unit", "km")}` : null);     // as typed: a recovery distance keeps its unit
  const rec = (r) => (r ? [enumLabel("recovery_by", r.by), isNum(r.pct) ? `${fmtNumber(r.pct)}%` : null, r.time, metric(r),
    isNum(r.lap_km) ? fmtKm(r.lap_km, 2) : null, zone(r.target), r.note].filter(Boolean).join(", ") : "");
  const out = [
    { key: "name", label: t("sets.builder.name"), value: d.name, text: d.name },
    { key: "kind", label: t("sets.builder.kind"), value: d.kind, text: enumLabel("set_kind", d.kind) },
    { key: "pattern", label: t("sets.builder.structure"), value: d.pattern, text: t(d.pattern ? "sets.builder.pattern" : "sets.builder.custom") },
    { key: "sets", label: t("params.sets"), value: d.sets, text: fmtNumber(d.sets) },
    { key: "between_sets", label: t("sets.builder.between_sets"), value: d.between_sets, text: d.between_sets },
    { key: "skip_last_recovery", label: t("sets.builder.skip_last"), value: d.skip_last_recovery, text: yes(d.skip_last_recovery) },
    { key: "name_override", label: t("sets.builder.name_override"), value: d.name_override, text: d.name_override },
  ];
  d.segments.forEach((seg, i) => {
    const { reps, length, unit, target, note, recovery, ...own } = seg;
    const part = d.pattern ? "" : `${t("sets.builder.segment_n", { n: i + 1 })}, `;
    const add = (key, label, value, text) => { if (isNum(value)) out.push({ key: `segments.${i}.${key}`, label: part + label, value, text }); };
    add("reps", t("params.reps"), reps, fmtNumber(reps));
    add("length", t("params.length"), length, `${fmtNumber(length, 2)} ${unit}`);
    add("unit", t("params.unit"), unit, unit);
    add("target", t("sets.builder.target"), target, zone(target));
    add("note", t("sets.builder.watch_note"), note, note);
    add("recovery", t("sets.builder.recovery"), recovery, rec(recovery));
    if (Object.keys(own).length) out.push({ key: `segments.${i}.own`, label: part + t("changed.other"), value: own });
  });
  return out;
}

/** A new set of a sport: its kind, its number of sets and its segments are the sport's (web/sports/). */
function newDraft(sportKey, wanted = undefined) {
  const ui = sportUI(sportKey);
  const { kind, sets = 1, segment, segments } = ui.newSet(ui.info, wanted);
  return {
    id: "", name: "", sport: ui.key, kind: wanted || kind, pattern: false, sets, skip_last_recovery: true, between_sets: null, name_override: null,
    segments: (segments || [segment]).map((x) => ({ target: null, note: null, ...x })),
  };
}
/** Whether a new set still is what its kind starts with (nothing but, maybe, its name was typed). */
const untouched = (d) => {
  const shape = (x) => JSON.stringify({ ...cleanSet(x), name: "" });
  return shape(d) === shape(newDraft(d.sport, d.kind));
};

export async function mount(el, route) {
  let selected = route.id || null;       // a set id, "new", or null
  let draft = null;
  let dirty = false;
  let drawnFor = null;
  let asked = null;                      // the sport "New set" was just given, for the draft about to start
  let kind = null;
  let sampleValue = null;
  let sample = null;                     // the sample paramsEditor (patterns only)
  let rows = [];                         // GET /api/zones, for the sports whose zone choices show their values

  const hasSets = (k) => sportInfo(k).set_kinds.length > 0;
  const setSports = () => enabledSports().filter(hasSets);                    // WP17: only sports that have sets
  const sw = sportSwitch({ screen: "sets", offered: setSports, onChange: (v, was) => pickSport(v, was) });
  const kindSel = selectInput({ ariaKey: "sets.builder.kind", allowEmpty: true, emptyKey: "sets.library.all_kinds", options: [], onChange: (v) => { kind = v; drawList(); } });
  const list = libraryList({ titleKey: "sets.library.title", dragKind: "set", onSelect: (id) => { location.hash = `#/sets/${encodeURIComponent(id)}`; } });
  const btnNew = h("button", { type: "button", class: "btn small primary", dataset: { action: "new" }, onclick: () => openNew() }, t("sets.library.new"));
  const btnDup = h("button", { type: "button", class: "btn small", dataset: { action: "duplicate" }, onclick: once(() => duplicate()) }, t("common.duplicate"));
  const btnDel = h("button", { type: "button", class: "btn small danger", dataset: { action: "delete" }, onclick: () => remove() }, t("common.delete"));
  const btnImport = h("button", { type: "button", class: "btn small", dataset: { action: "import-share" }, disabled: state.readOnly, onclick: () => openImportDialog() }, t("share.import_button"));
  const main = h("section", { class: "panel" });
  const pane = previewPane({ kind: "set", titleKey: "sets.preview.title", sport: () => (draft || {}).sport });
  const sampleBox = h("div");
  const loadRows = async () => { try { rows = await zoneRows(); } catch (e) { e.handled = true; rows = []; } };
  const usedBox = h("p", { class: "small", dataset: { role: "where-used" } });
  render(el, h("div", { class: "page three" },
    h("aside", { class: "panel" }, h("h2", null, t("sets.library.title")), sw.el, h("div", { class: "row" }, kindSel.el), list.el,
      h("div", { class: "row lib-actions" }, btnNew, btnDup, btnDel), h("div", { class: "row lib-import" }, btnImport)),
    main,
    h("div", null, h("div", { class: "panel" }, sampleBox, pane.el), h("div", { class: "panel" }, h("h3", null, t("common.where_used")), usedBox))));

  // ------------------------------------------------------------------ library
  /** The sport of "New set" when none was asked for: the one the library shows, else the default one, else the first in
   *  use that has sets. */
  const newSetSport = () => [sw.value(), defaultSport(), ...enabledSports()].find((k) => k && hasSets(k)) || defaultSport();
  const discardOk = () => confirmDialog({ titleKey: "common.confirm", messageKey: "sets.builder.discard_confirm", confirmKey: "sets.builder.discard" });
  const startAgain = () => { clean(); drawnFor = null; return drawMain(); };
  /** "New set" of the library's sport (asked on All when several sports have sets); the same one already open stays. */
  const openNew = async () => {
    const want = sw.value() || await askSport(setSports());
    if (!want) return;
    asked = want;
    if (selected !== "new") { location.hash = "#/sets/new"; return; }
    if (!draft || draft.sport === want || (unsaved() && !await discardOk())) { asked = null; return; }
    await startAgain();
  };
  /** The library's sport switch: a new set that is open follows it (asked first when it was edited). */
  const pickSport = async (v, was) => {
    const follows = v && draft && selected === "new" && draft.sport !== v;
    if (follows && unsaved() && !await discardOk()) { sw.set(was); drawList(); return; }
    asked = follows ? v : null;
    drawList();
    if (follows) await startAgain();
  };
  const drawList = () => {
    sw.refresh();
    const sport = sw.value();
    // the sets of a sport that is switched off stay in the file, out of sight
    const sets = (state.ws.sets || []).filter((s) => !enabledSports().length || enabledSports().includes(sportOf(s)));
    const kinds = [...new Set(sets.filter((s) => !sport || sportOf(s) === sport).map((s) => s.kind))].sort();
    btnNew.disabled = !setSports().length;
    btnNew.title = setSports().length ? "" : t("sets.library.no_set_sport");
    kindSel.setOptions(kinds.map((k) => ({ value: k, label: enumLabel("set_kind", k) })), kinds.includes(kind) ? kind : null);
    if (!kinds.includes(kind)) kind = null;
    list.setItems(sets.filter((s) => (!sport || sportOf(s) === sport) && (!kind || s.kind === kind)).map((s) => ({
      id: s.id, name: s.name, tag: enumLabel("set_kind", s.kind), badge: t(s.pattern ? "sets.badge.pattern" : "sets.badge.custom"),
      wrap: sportOf(s) !== profileSport().key,                  // a ride's kind and badge are long
    })));
    const existing = !!setById(selected) && selected !== "new";
    btnDup.disabled = !existing;
    btnDel.disabled = !existing;
  };

  const usedBlocks = (wu) => !!wu && ((wu.workouts || []).length || (wu.plans || []).length || wu.calendar_future);

  /** The list of workouts and plans that use a set (names, not ids). */
  const usedList = (wu) => {
    const items = [
      ...(wu.workouts || []).map((id) => (workoutById(id) || {}).name || id),
      ...(wu.plans || []).map((id) => (planById(id) || {}).name || id),
    ];
    return h("div", null, h("p", { class: "small" }, whereUsedText(wu)), items.length ? h("ul", { class: "small", dataset: { role: "used-list" } }, items.map((n) => h("li", null, n))) : null);
  };

  const duplicate = async () => {
    const s = setById(selected);
    if (!s || (unsaved() && !await discardOk())) return;             // the copy is of the saved one
    const copy = cleanSet(s);
    copy.id = "";
    copy.name = t("sets.duplicate.name", { name: s.name });
    const made = await api.post("/api/sets", copy);
    dirty = false;
    location.hash = `#/sets/${encodeURIComponent(made.id)}`;
  };

  const remove = async () => {
    const s = setById(selected);
    if (!s) return;
    let wu = null;
    try { wu = await api.get("/api/where-used", { query: { kind: "set", id: s.id } }); } catch (e) { e.handled = true; }
    const blocked = (w) => openDialog({
      titleKey: "sets.delete.blocked_title", body: h("div", { dataset: { role: "blocked" } }, h("p", null, t("sets.delete.blocked", { name: s.name })), usedList(w)),
      actions: [{ labelKey: "common.close", value: true, kind: "primary" }],
    });
    if (usedBlocks(wu)) { await blocked(wu); return; }
    if (!await confirmDialog({ titleKey: "sets.delete.title", messageKey: "sets.delete.confirm", params: { name: s.name }, confirmKey: "common.delete", danger: true })) return;
    try {
      await api.del(`/api/sets/${encodeURIComponent(s.id)}`);
      dirty = false;
      location.hash = "#/sets";
    } catch (e) {
      if (e.kind === "in_use") { e.handled = true; await blocked((e.detail || {}).where_used || wu); } else throw e;
    }
  };

  // ------------------------------------------------------------------ preview
  const sampleDefaults = () => {
    const seg = (draft.segments || [])[0] || {};
    const ui = sportUI(draft.sport);
    const out = {};
    if (!isNum(seg.length)) out.length = ui.sampleLength[seg.unit] ?? ui.segmentLength;
    if (!isNum(seg.reps) && ui.sampleReps[seg.unit]) out.reps = ui.sampleReps[seg.unit];
    return out;
  };
  const preview = () => {
    if (!draft) { pane.clear(); return; }
    pane.update({ set: cleanSet(draft), params: sample ? sample.get() : null });
  };

  const touch = () => { dirty = true; bar(); preview(); };
  /** What a sport's own field gets of this builder (web/sports/index.js `ed`): a segment stands for a block. */
  const ed = {
    day: false,
    get sport() { return draft.sport; },
    get item() { return draft; },
    patch: (seg, values) => { for (const [k, v] of Object.entries(values)) { if (isNum(v)) seg[k] = v; else delete seg[k]; } touch(); },
    typing: () => bar(),
    open: () => {},
  };
  const typing = () => sportUI(draft.sport).blocks.typing;
  const unsaved = () => dirty || (!!draft && typing().left(ed));
  const clean = () => { dirty = false; if (draft) typing().forget(ed); };
  const watch = storedWatch({ read: () => setById(selected), fields: setFields, name: () => draft.name });
  const saveBtn = h("button", { type: "button", class: "btn primary", dataset: { action: "save" }, onclick: () => save() }, t("common.save"));
  const discardBtn = h("button", { type: "button", class: "btn", dataset: { action: "discard" }, onclick: () => { clean(); drawnFor = null; drawMain(); } }, t("sets.builder.discard"));
  const dirtyTag = h("span", { class: "tag warn", dataset: { role: "unsaved" } }, t("sets.builder.unsaved"));
  const bar = () => {
    const more = unsaved();
    saveBtn.disabled = !more;
    discardBtn.hidden = !more;
    dirtyTag.hidden = !more;
  };

  // ------------------------------------------------------------------ the form
  const zoneOptions = () => (state.ws.zones || []).filter((z) => sportOf(z) === sportOf(draft)).map((z) => {
    const row = sportUI(draft.sport).setZoneValues ? rows.find((r) => r.zone.key === z.key) : null;
    return { value: z.key, label: row ? zoneOptionLabel(row) : z.name };
  });
  const kindOptions = () => [...new Set([...sportInfo(draft.sport).set_kinds, ...(state.ws.sets || []).filter((s) => sportOf(s) === sportOf(draft)).map((s) => s.kind), draft.kind])]
    .map((k) => ({ value: k, label: enumLabel("set_kind", k) }));

  const num = (obj, key, o = {}) => numberInput({ value: obj[key], ...o, onInput: (v) => { obj[key] = v; touch(); } });
  const text = (obj, key, o = {}) => textInput({ value: obj[key], ...o, onInput: (v) => { obj[key] = v; touch(); } });
  const mmss = (obj, key, o = {}) => paceInput({ value: obj[key], ...o, onInput: (v) => { obj[key] = v; touch(); } });
  const zoneSel = (obj, key, ariaKey) => selectInput({ ariaKey, allowEmpty: true, emptyKey: "sets.builder.no_target", options: zoneOptions(), value: obj[key] ?? null, onChange: (v) => { obj[key] = v; touch(); } });

  const recoveryFields = (seg, i) => {
    const p = `segments.${i}.recovery`;
    const by = selectInput({
      ariaKey: "sets.builder.recovery_by", allowEmpty: true, emptyKey: "sets.builder.no_recovery",
      options: Object.keys(sportInfo(draft.sport).recovery_params).map((b) => ({ value: b, label: enumLabel("recovery_by", b) })), value: seg.recovery ? seg.recovery.by : null,
      onChange: (v) => {
        const prev = seg.recovery || {};
        seg.recovery = v ? { by: v, ...sportUI(draft.sport).recovery(v), target: prev.target || null, note: prev.note || null } : null;
        touch(); drawForm();
      },
    });
    const r = seg.recovery;
    const value = !r ? null
      : r.by === "% of rep" ? field({ labelKey: "params.recovery_pct", control: num(r, "pct", { min: 0, max: 200, suffix: "%", ariaKey: "params.recovery_pct" }), path: `${p}.pct` })
        : r.by === "Time" ? field({ labelKey: "params.recovery_time", control: mmss(r, "time", { ariaKey: "params.recovery_time" }), path: `${p}.time` })
          : r.by === "Distance" ? field({ labelKey: "params.recovery_km", control: num(r, "km", { min: 0, max: 100, suffixKey: "common.km_unit", ariaKey: "params.recovery_km" }), path: `${p}.km` }) // metric on purpose: a recovery distance keeps km, like a rep
            : field({ labelKey: "params.recovery_lap_km", control: num(r, "lap_km", { min: 0, max: 100, distance: true, ariaKey: "params.recovery_lap_km" }), path: `${p}.lap_km` });
    return h("div", { class: "grid3" },
      field({ labelKey: "sets.builder.recovery_by", control: by, path: p }),
      value,
      r ? field({ labelKey: "sets.builder.target", control: zoneSel(r, "target", "sets.builder.target"), path: `${p}.target` }) : null,
      r ? h("div", { class: "span3" }, field({ labelKey: "sets.builder.watch_note", control: text(r, "note", { ariaKey: "sets.builder.watch_note" }), path: `${p}.note` })) : null);
  };

  const segmentFields = (seg, i) => {
    const pat = draft.pattern;
    const ph = pat ? { placeholderKey: "sets.builder.from_use" } : {};
    const unit = unitPicker({ units: sportInfo(draft.sport).units.length ? sportInfo(draft.sport).units : undefined, value: seg.unit || "m", onChange: (v) => { seg.unit = v; touch(); } });
    const rm = !pat && draft.segments.length > 1
      ? h("button", { type: "button", class: "btn small", dataset: { action: "remove-segment" }, onclick: () => { typing().forget(ed, seg); draft.segments.splice(i, 1); touch(); drawForm(); } }, t("sets.builder.remove_segment")) : null;
    const own = sportUI(draft.sport).blocks.fields(seg, { segment: i, kind: draft.kind }, ed);
    return h("fieldset", { dataset: { segment: String(i) } },
      h("legend", null, pat ? t("sets.builder.segment_defaults") : t("sets.builder.segment_n", { n: i + 1 }), " ", rm),
      h("div", { class: "grid3" },
        field({ labelKey: "params.reps", control: num(seg, "reps", { min: 1, max: 200, integer: true, ariaKey: "params.reps", ...ph }), path: `segments.${i}.reps` }),
        field({ labelKey: "params.length", control: num(seg, "length", { min: 0, max: 100000, ariaKey: "params.length", ...ph }), path: `segments.${i}.length` }),
        field({ labelKey: "params.unit", control: unit, path: `segments.${i}.unit` }),
        field({ labelKey: "sets.builder.target", control: zoneSel(seg, "target", "sets.builder.target"), path: `segments.${i}.target` }),
        h("div", { class: "span2" }, field({ labelKey: "sets.builder.watch_note", control: text(seg, "note", { ariaKey: "sets.builder.watch_note" }), path: `segments.${i}.note` }))),
      own.length ? h("div", { class: "row segment-own" }, own) : null,
      h("h3", null, t("sets.builder.recovery")),
      recoveryFields(seg, i));
  };

  const drawSample = () => {
    const keep = sample ? sample.get() : sampleValue;
    sample = null;
    if (draft.pattern) {
      const show = paramsFor(cleanSet(draft));
      sample = paramsEditor({ show, sport: draft.sport, placeholders: patternDefaults(cleanSet(draft)), onInput: preview, onChange: preview });
      const base = { ...sampleDefaults(), ...(keep || {}) };
      sample.set(Object.fromEntries(Object.entries(base).filter(([k]) => show.includes(k))));
    }
    sampleValue = sample ? sample.get() : null;
    render(sampleBox, sample ? [h("p", { class: "small muted" }, t("sets.preview.sample_help")), sample.el] : h("p", { class: "small muted" }, t("sets.builder.sample_custom")));
  };

  let form = null;
  const drawForm = () => {
    const nameIn = text(draft, "name", { ariaKey: "sets.builder.name" });
    const kindIn = selectInput({
      ariaKey: "sets.builder.kind", options: kindOptions(), value: draft.kind,
      onChange: (v) => {
        // a new set nobody has touched yet becomes what the chosen kind starts with
        if (selected === "new" && !typing().left(ed) && untouched(draft)) draft = { ...newDraft(draft.sport, v), name: draft.name };
        else draft.kind = v;
        touch(); drawForm();
      },
    });
    const struct = segmented({
      ariaKey: "sets.builder.structure", value: draft.pattern ? "pattern" : "custom",
      options: [{ value: "pattern", label: t("sets.builder.pattern") }, { value: "custom", label: t("sets.builder.custom") }],
      onChange: (v) => {
        draft.pattern = v === "pattern";
        if (draft.pattern) draft.segments = draft.segments.slice(0, 1);
        else draft.segments.forEach((s) => { s.reps = s.reps ?? 1; s.length = s.length ?? sportUI(draft.sport).segmentLength; });
        touch(); drawForm();
      },
    });
    const setsIn = num(draft, "sets", { min: 1, max: 50, integer: true, ariaKey: "params.sets" });
    const betweenIn = mmss(draft, "between_sets", { ariaKey: "sets.builder.between_sets" });
    const skipIn = checkbox({ labelKey: "sets.builder.skip_last", checked: draft.skip_last_recovery, onChange: (v) => { draft.skip_last_recovery = v; touch(); } });
    const overrideIn = text(draft, "name_override", { ariaKey: "sets.builder.name_override", placeholderKey: "sets.builder.auto_name_blank" });
    form = h("div", { class: "set-form" },
      h("div", { class: "grid3" },
        field({ labelKey: "sets.builder.name", control: nameIn, path: "name" }),
        field({ labelKey: "sets.builder.kind", control: kindIn, path: "kind" }),
        field({ labelKey: "sets.builder.structure", control: struct, path: "pattern" })),
      draft.pattern ? h("p", { class: "small muted", dataset: { role: "defaults-help" } }, t("sets.builder.pattern_help")) : null,
      draft.segments.map(segmentFields),
      !draft.pattern ? h("p", { class: "small" }, h("button", { type: "button", class: "btn small", dataset: { action: "add-segment" }, onclick: () => {
        const last = draft.segments[draft.segments.length - 1] || {};
        draft.segments.push({ reps: 1, length: last.length ?? sportUI(draft.sport).segmentLength, unit: last.unit || "m", target: last.target || null, note: null, recovery: last.recovery ? clone(last.recovery) : null });
        touch(); drawForm();
      } }, t("sets.builder.add_segment"))) : null,
      h("fieldset", null, h("legend", null, t("sets.builder.sets_block")),
        h("div", { class: "grid3" },
          field({ labelKey: "params.sets", control: setsIn, path: "sets" }),
          field({ labelKey: "sets.builder.between_sets", control: betweenIn, path: "between_sets", helpKey: "sets.builder.rest_help" }),
          h("div", { class: "field" }, skipIn.el),
          h("div", { class: "span3" }, field({ labelKey: "sets.builder.name_override", control: overrideIn, path: "name_override" })))));
    render(formBox, form);
    drawSample();
    preview();
  };
  const formBox = h("div");

  // ------------------------------------------------------------------ saving
  const impactDialog = async (impact, wu) => {
    const body = h("div", { dataset: { role: "impact" } },
      h("p", null, impact.future_days
        ? t("sets.impact.changes", { future: impact.future_days, on_garmin: impact.on_garmin, renamed: impact.renamed })
        : t("sets.impact.none")),
      wu ? usedList(wu) : null,
      draft.pattern && !impact.future_days && !impact.renamed ? h("p", { class: "small muted" }, t("sets.impact.pattern_note")) : null);
    return openDialog({
      titleKey: "sets.impact.title", body,
      actions: [
        { labelKey: "common.cancel", value: "cancel" },
        { labelKey: "sets.impact.as_new", value: "new" },
        { labelKey: "sets.impact.confirm", value: "save", kind: "primary" },
      ],
    });
  };

  /** Whether the set may be written over the stored one; a change made elsewhere asks. */
  const mayWrite = async () => {
    const answer = await watch.ask();
    if (answer === "theirs") { clean(); drawnFor = null; drawMain(); }
    if (answer === "new") await write("again");
    return answer === "write";
  };
  /** asNew: true for a copy beside the stored one, "again" for one that was deleted elsewhere. */
  const write = async (asNew) => {
    if (!asNew && !await mayWrite()) return;
    clearIssues(form);
    const mine = draft;
    const mineName = draft.name;
    const body = cleanSet(draft);
    const sent = JSON.stringify(body);
    try {
      let saved;
      if (asNew || selected === "new") {
        body.id = "";
        if (asNew === true) body.name = t("sets.duplicate.name", { name: body.name });
        saved = await api.post("/api/sets", body, { expectIssues: true });
      } else {
        saved = await api.put(`/api/sets/${encodeURIComponent(selected)}`, body, { expectIssues: true });
      }
      if (draft !== mine) { toast(t("sets.builder.saved", { name: saved.name }), { kind: "ok" }); return; }       // another one was opened meanwhile
      // what was typed while the save was on its way stays, a change of the saved set
      const more = JSON.stringify(cleanSet(draft)) !== sent || typing().left(ed);
      toast(t(more ? "common.saved_more" : "sets.builder.saved", { name: saved.name }), { kind: more ? "warn" : "ok" });
      if (!more) clean();
      if (saved.id === selected) { watch.wrote(saved); if (!more) drawnFor = null; return; }
      if (more) {
        selected = drawnFor = draft.id = saved.id;
        if (asNew === true && draft.name === mineName) { draft.name = saved.name; drawForm(); }
        watch.wrote(saved);
      }
      location.hash = `#/sets/${encodeURIComponent(saved.id)}`;
    } catch (e) {
      if (e.kind === "invalid") {
        e.handled = true;
        const rest = showIssues(form, e.issues || [], { summary: true });
        if (rest && rest.length === (e.issues || []).length && !e.issues.length) toast(e.error, { kind: "error" });
      } else throw e;
    }
  };

  let busy = false;                                       // one save at a time
  const save = async () => {
    if (busy || !draft || !unsaved()) return;
    busy = true;
    try { await saveNow(); } finally { busy = false; }
  };
  const saveNow = async () => {
    // what can't be read never reached the draft: say so and stop rather than save without it
    if (!await typing().enter(ed)) return;
    if (stopAtRefused(formBox) || !dirty) return;
    if (!await mayWrite()) return;                         // before the impact, which speaks of what will be saved
    if (selected !== "new") {
      let impact = null;
      let wu = null;
      try {
        impact = await api.post("/api/impact", { kind: "set", id: selected, after: cleanSet(draft) }, { expectIssues: true });
        wu = await api.get("/api/where-used", { query: { kind: "set", id: selected } });
      } catch (e) { if (e.kind === "invalid") e.handled = true; else throw e; }
      if (impact && (impact.future_days || usedBlocks(wu))) {
        const choice = await impactDialog(impact, wu);
        if (choice === "new") return write(true);
        if (choice !== "save") return;
      }
    }
    return write(false);
  };

  // ------------------------------------------------------------------ main
  const drawMain = async () => {
    const stored = selected && selected !== "new" ? setById(selected) : null;
    if (selected === "new" && drawnFor !== "new") { clean(); draft = newDraft(asked || (setSports().includes(route.query.sport) ? route.query.sport : newSetSport())); asked = null; }
    else if (stored && drawnFor !== selected) { clean(); draft = clone(stored); }
    else if (!stored && selected !== "new") { clean(); draft = null; }
    if (drawnFor !== selected) watch.start(stored);
    drawnFor = draft ? selected : null;
    sampleValue = null;
    drawList();
    list.select(selected === "new" ? null : selected);
    if (!draft) {
      render(main, h("h1", null, t("sets.library.title")), h("p", { class: "muted" }, t(selected ? "sets.pick" : "sets.library.open_hint")));
      render(sampleBox); render(usedBox); pane.clear();
      return;
    }
    const held = keptWorkout();
    render(main,
      held && held.draft ? h("p", { class: "callout small", dataset: { role: "kept-workout" } }, t("workouts.no_set.kept"), " ",
        h("a", { href: `#/workouts/${encodeURIComponent(held.selected)}` }, t("workouts.no_set.back"))) : null,
      h("div", { class: "row" }, h("h1", null, selected === "new" ? t("sets.builder.new_title") : (stored ? stored.name : draft.name), " ",
        stored ? h("span", { class: "tag" }, t(stored.pattern ? "sets.badge.pattern" : "sets.badge.custom")) : null), dirtyTag, h("span", { style: { flex: "1" } }),
      stored ? h("button", { type: "button", class: "btn small", dataset: { action: "share" }, onclick: () => openShareDialog({ sets: [stored.id] }) }, t("share.button")) : null),
      watch.el, formBox,
      h("div", { class: "row" }, saveBtn, discardBtn));
    bar();
    drawForm();
    if (stored) showIssues(main, issuesFor("set", stored.id), { summary: true });
    if (stored) {
      try { render(usedBox, whereUsedText(await api.get("/api/where-used", { query: { kind: "set", id: stored.id } }))); } catch (e) { e.handled = true; render(usedBox); }
    } else render(usedBox, h("span", { class: "muted" }, t("where_used.unused")));
    if (route.query.field) focusField(main, route.query.field);
  };

  /** Leaving for another screen (or athlete, or closing) with something unsaved asks first; another set of this screen
   *  is update()'s own question. */
  let leaving = null;
  const leaveOk = (r) => {
    if ((r && r.view === "sets") || !unsaved()) return true;
    if (!leaving) leaving = discardOk().then((ok) => { leaving = null; if (ok) { clean(); drawnFor = null; drawMain(); } return ok; });
    return leaving;
  };
  /** After the plan was read again; a box in use is left first, and what is typed in it meanwhile stays. */
  const drawAgain = redrawer(main, () => { if (!unsaved()) { drawnFor = null; drawMain(); } });
  const onUnload = (ev) => { if (unsaved()) { ev.preventDefault(); ev.returnValue = ""; } };

  drawList();
  await loadRows();
  await drawMain();
  window.addEventListener("beforeunload", onUnload);
  const offs = [
    on("workspace", async () => { await loadRows(); drawList(); if (!unsaved()) drawAgain(); else watch.show(true); }),
    on("issues", () => { const s = setById(selected); if (s && !unsaved()) showIssues(main, issuesFor("set", s.id), { summary: true }); }),
  ];
  return {
    async update(r) {
      const next = r.id || null;
      // the same one again (a leave answered "stay", a link to one of its fields): the draft stays as typed
      if (next === selected && unsaved()) { route = r; if (r.query.field) focusField(main, r.query.field); return; }
      if (unsaved() && next !== selected) {
        const ok = await discardOk();
        if (!ok) { list.select(selected === "new" ? null : selected); location.hash = selected ? `#/sets/${encodeURIComponent(selected)}` : "#/sets"; return; }
        clean();
      }
      route = r; selected = next; drawnFor = null;
      drawMain();
    },
    unsaved,
    beforeLeave: leaveOk,
    unmount() { window.removeEventListener("beforeunload", onUnload); offs.forEach((off) => off()); },
  };
}
