// Settings. WP6: the theme (a preference of this browser), the editable workspace settings (every change saves at once;
// changing the Garmin prefix or tag asks first and lists the safe switch-over steps, D-W122), the Athlete row (QoL-23,
// D-W246: "{name} · {folder}" with "Open folder" and "Manage athletes…"; another folder is added as an athlete, Q2), the
// keyboard shortcuts, the AI access and the backups with restore (D-W40) behind a confirmation. (The activities read from
// Garmin moved to the Sync screen, views/activities-panel.js; Settings keeps only the AI activity level.) QoL-21: the
// Google calendar panel (views/google-panel.js) sits under the settings form. WP17: with two or more sports, running's
// own settings (distances, paces, the HR cap) sit under its name at the end of the form, above the sports' own sections.

import { h, render } from "../components/dom.js";
import { t, enumLabel, fmtDate, fmtDateTime, fmtNumber, isoDate } from "../i18n.js";
import * as api from "../api.js";
import { secPerKmFrom } from "../units.js";
import { state, on, issuesFor, loadWorkspace, defaultSport, multiSport } from "../state.js";
import { textInput, numberInput, paceInput, selectInput, segmented, checkbox } from "../components/inputs.js";
import { field, formGrid, showIssues, clearIssues, focusField, redrawer } from "../components/fields.js";
import { openDialog, confirmDialog, toast } from "../components/dialog.js";
import { getTheme, setTheme, changeLanguage } from "../app.js";
import { openManageDialog, currentAthlete } from "./athletes-menu.js";
import { openShareDialog } from "./share-export.js";
import { openImportDialog } from "./share-import.js";
import { updatesSection } from "./updates.js";
import { unitsChoice, openUnitsSwitchDialog } from "./units-switch.js";        // QoL-15
import { mountPanels, profileSport } from "../sports/index.js";
import { sportName, wording } from "./sports-common.js";
import { mountGooglePanel } from "./google-panel.js";                          // QoL-21 (G4)

const clone = (x) => JSON.parse(JSON.stringify(x));

export async function mount(el, route) {
  const form = h("section", { class: "panel", id: "settings-form" });
  const prefs = h("section", { class: "panel" });
  const backups = h("section", { class: "panel", id: "backups" });
  const sharing = h("section", { class: "panel", id: "sharing" });
  const ai = h("section", { class: "panel", id: "ai-access" });
  const google = h("section", { class: "panel google-panel", id: "google-calendar", dataset: { role: "google-panel" } });   // QoL-21
  const sportBox = h("div", { dataset: { role: "sport-panels" } });         // WP17: a sport's own section (web/sports/)
  render(el, h("div", { class: "page single" }, prefs, form, sportBox, google, sharing, ai, backups));

  // QoL-17: the screen language of this PC (config.json, GET/PUT /api/ui-language): never part of the plan
  let langChoice = "auto";
  try { langChoice = (await api.get("/api/ui-language")).language; } catch (e) { e.handled = true; }
  render(prefs,
    h("h2", null, t("settings.appearance")),
    field({
      labelKey: "settings.language.label", path: "ui_language", helpKey: "settings.language.help",
      control: selectInput({
        ariaKey: "settings.language.label", value: langChoice,
        options: ["auto", "en", "fr"].map((l) => ({ value: l, label: t(`settings.language.${l}`) })),
        onChange: async (v) => { await chain; await changeLanguage(v); },        // a setting being saved lands before the screen is drawn again
      }),
    }),
    field({
      labelKey: "settings.theme", path: "theme",
      control: segmented({
        ariaKey: "settings.theme", value: getTheme(), onChange: (v) => setTheme(v),
        options: ["system", "light", "dark"].map((m) => ({ value: m, label: t(`common.theme_${m}`) })),
      }),
    }),
    updatesSection(),
    h("h3", null, t("settings.shortcuts.title")),
    h("table", { class: "small" }, h("tbody", null,
      [["Ctrl+Z", "settings.shortcuts.undo"], ["Ctrl+Y", "settings.shortcuts.redo"], ["Esc", "settings.shortcuts.close"]]
        .map(([k, key]) => h("tr", null, h("td", null, h("kbd", null, k)), h("td", null, t(key)))))));

  // WP14: share files in and out, and the first-run welcome steps (D-W205, D-W206)
  const sharingBtn = (action, key, fn, o = {}) => h("button", { type: "button", class: "btn", disabled: !!o.disabled, dataset: { action }, onclick: fn }, t(key));
  const drawSharing = () => render(sharing,
    h("h2", null, t("settings.share.title")),
    h("p", { class: "small muted" }, t("settings.share.help")),
    h("div", { class: "row" },
      sharingBtn("share-several", "share.several", () => openShareDialog({ pick: true })),
      sharingBtn("import-share", "share.import_button", () => openImportDialog(), { disabled: state.readOnly })),
    h("h3", null, t("settings.welcome.title")),
    h("p", { class: "small muted" }, t("settings.welcome.help")),
    h("div", { class: "row" }, sharingBtn("show-welcome", "settings.welcome.show", () => { location.hash = "#/welcome?step=1"; })));
  drawSharing();

  /** Save a changed copy of the settings; issues land on their fields (D-W60). */
  // One save at a time, each built on the server's answer to the previous one (D-W120 follow-up, like the sync screen):
  // state.ws only follows after the refresh, so two quick edits would otherwise send the second with the old first.
  let saved = null;
  let chain = Promise.resolve();
  let saving = 0;                          // saves on their way: the form isn't drawn again with the values before them
  const save = (mutate, o = {}) => {
    saving += 1;
    const run = api.untilSaved(chain.then(() => saveNow(mutate, o)).finally(() => { saving -= 1; }));
    chain = run.catch(() => {});
    return run;
  };
  const saveNow = async (mutate, { confirm } = {}) => {
    const next = clone(saved || state.ws.settings || {});
    mutate(next);
    if (confirm && !await confirmDialog({ titleKey: "settings.switch.title", messageKey: "settings.switch.steps", confirmKey: "settings.switch.confirm" })) { drawForm(); return false; }
    clearIssues(form);
    try {
      saved = await api.put("/api/settings", next, { expectIssues: true });
      return true;
    } catch (e) {
      if (e.kind === "invalid") {
        e.handled = true;
        showIssues(form, e.issues || [], { summary: true, strip: "settings." });
        toast(t("settings.not_saved"), { kind: "error" });
        return false;
      }
      throw e;
    }
  };

  const drawForm = () => {
    const s = state.ws.settings || {};
    const tol = s.default_pace_tolerance || {};
    const tolUnit = tol.s !== null && tol.s !== undefined ? "s" : "pct";
    const text = (key, path, labelKey, confirm) => field({ labelKey, path, control: textInput({ value: s[key], onChange: (v) => save((x) => { x[key] = v || ""; }, { confirm }) }) });
    const num = (key, path, labelKey, o = {}) => field({ labelKey, path, control: numberInput({ value: s[key], allowEmpty: false, min: 0, onChange: (v) => save((x) => { x[key] = v; }), ...o }) });
    const tolNum = numberInput({ value: tolUnit === "s" ? tol.s : tol.pct, min: 0, allowEmpty: false, perDistance: tolUnit === "s", ariaKey: "settings.default_tolerance" });
    const tolSel = selectInput({ ariaKey: "zones.editor.tol_unit", value: tolUnit, options: [{ value: "s", label: t("zones.unit.s") }, { value: "pct", label: "%" }] });
    // QoL-15: seconds are typed per km or per mile; a unit change keeps the number as typed
    const saveTol = () => {
      const unit = tolSel.get();
      let v = tolNum.get();
      if (v === null || v === undefined) return;
      if (unit !== tolUnit) { v = Number(tolNum.input.value); if (unit === "s") v = secPerKmFrom(v); }
      save((x) => { x.default_pace_tolerance = unit === "s" ? { s: v } : { pct: v }; });
    };
    tolNum.input.addEventListener("change", saveTol);
    tolSel.input.addEventListener("change", saveTol);
    const who = currentAthlete();
    const path = (state.setup && state.setup.data_folder) || "";
    const folder = textInput({ readOnly: true, value: who ? `${who.name} · ${path}` : path });
    const at = {
      name: text("workspace_name", "workspace_name", "settings.workspace_name"),
      prefix: text("garmin_prefix", "garmin_prefix", "settings.garmin_prefix", true),
      tag: text("garmin_tag", "garmin_tag", "settings.garmin_tag", true),
      fillRound: num("fill_round_km", "fill_round_km", "settings.fill_round", { min: 0.01, distance: true }),
      fillMin: num("fill_min_km", "fill_min_km", "settings.fill_min", { distance: true }),
      stage: num("progression_stage_km", "progression_stage_km", "settings.progression_stage", { min: 0.01, distance: true }),
      pace: field({ labelKey: "settings.default_pace", path: "default_pace", control: paceInput({ value: s.default_pace, allowEmpty: false, perDistance: true, onChange: (v) => save((x) => { x.default_pace = v; }) }) }),
      tolerance: field({ labelKey: "settings.default_tolerance", path: "default_pace_tolerance", control: { el: h("span", { class: "row tight" }, tolNum.el, tolSel.el), input: tolNum.input, get: tolNum.get, set: tolNum.set, valid: tolNum.valid } }),
      hrCap: num("hr_cap_floor_bpm", "hr_cap_floor_bpm", "settings.hr_cap_floor", { integer: true, suffixKey: "common.bpm", min: 30, max: 250 }),
      cleanup: field({ labelKey: "settings.garmin_cleanup_grace_days", path: "garmin_cleanup_grace_days", control: numberInput({ value: s.garmin_cleanup_grace_days ?? 7, allowEmpty: false, integer: true, min: 0, max: 30, onChange: (v) => save((x) => { x.garmin_cleanup_grace_days = v; }) }) }),
      weekStarts: field({ labelKey: "settings.week_starts", path: "week_starts", control: selectInput({ ariaKey: "settings.week_starts", value: s.week_starts || "Mon", options: ["Mon", "Sun"].map((d) => ({ value: d, label: enumLabel("weekday", d) })), onChange: (v) => save((x) => { x.week_starts = v; }) }) }),
      template: field({ labelKey: "settings.template.label", path: "new_workout", wide: true, helpKey: "settings.template.help",
        control: { el: h("span", { class: "row tight", dataset: { role: "template-line" } },
          h("span", { dataset: { role: "template-state" } }, t(((s.new_workout || {})[defaultSport()]) ? "settings.template.yours" : "settings.template.builtin")),
          h("a", { class: "btn small", href: "#/workouts/template", dataset: { action: "edit-template" } }, t("settings.template.edit"))),
          input: null, get: () => null, set() {}, valid: () => true } }),
      folder: field({ labelKey: who ? "athletes.settings.label" : "settings.data_folder", path: "data_folder", wide: true, control: { el: h("span", { class: "folder-field" },
        h("span", { class: "row tight grow" }, folder.el,
          h("button", { type: "button", class: "btn small", dataset: { action: "open-folder" }, onclick: () => api.post("/api/setup/open-folder", {}).catch((e) => { e.handled = true; toast(e.error || t("settings.open_failed"), { kind: "error" }); }) }, t("settings.open_folder")),
          h("button", { type: "button", class: "btn small", dataset: { action: "manage-athletes" }, onclick: () => openManageDialog() }, t("athletes.menu.manage"))),
        who ? null : h("span", { class: "small muted", dataset: { role: "no-athlete" } }, t("athletes.settings.no_athlete"))), input: folder.input, get: folder.get, set: folder.set, valid: folder.valid } }),
      ics: field({ labelKey: "sync.ics.auto", path: "ics_auto_export", control: checkbox({ checked: !!s.ics_auto_export, labelKey: "sync.ics.auto", onChange: (v) => save((x) => { x.ics_auto_export = v; }) }) }),
    };
    // one sport: one grid. Two or more: the settings of everything first, then running's own under its name
    const grid = () => (!multiSport() ? formGrid(3, at.name, at.prefix, at.tag, at.fillRound, at.fillMin, at.stage, at.pace, at.tolerance,
      at.hrCap, at.cleanup, at.weekStarts, at.template, at.folder, at.ics)
      : [formGrid(3, at.name, at.prefix, at.tag, at.cleanup, at.weekStarts, at.template, at.folder, at.ics),
        h("h3", { class: "settings-sport", dataset: { multisport: "" } }, sportName(profileSport().key)),
        formGrid(3, at.fillRound, at.fillMin, at.stage, at.pace, at.tolerance, at.hrCap)]);
    render(form,
      h("h2", null, t("settings.title")),
      h("p", { class: "small muted" }, t("common.autosave_help")),
      field({ labelKey: "settings.units.label", path: "units", helpKey: "settings.units.help",
        control: { el: unitsChoice(s.units || "metric", (u) => { if (u !== (s.units || "metric")) openUnitsSwitchDialog(u); }, { disabled: state.readOnly }), input: null, get: () => s.units, set() {}, valid: () => true } }),
      grid());
    showIssues(form, issuesFor("settings"), { summary: true });
  };

  // ------------------------------------------------------------------ AI access (QoL-22, docs/architecture.md)
  // The mode is this PC's (config.json, GET/PUT /api/ai-access); the activity level is the athlete's (settings).
  const copyButton = (text, action) => h("button", { type: "button", class: "btn small", dataset: { action }, onclick: async (ev) => {
    try { await navigator.clipboard.writeText(text); toast(t("settings.ai.copied"), { kind: "ok" }); ev.target.textContent = t("settings.ai.copied"); }
    catch (e) { toast(t("settings.ai.copy_failed"), { kind: "warn" }); }
  } }, t("settings.ai.copy"));
  const drawAi = async () => {
    let a = null;
    try { a = await api.get("/api/ai-access"); } catch (e) { e.handled = true; }
    if (!a) { render(ai); return; }
    const level = (state.ws.settings || {}).ai_activity_level === 3 ? 3 : 2;
    const modeLabel = (m) => t(`settings.ai.mode_${m}`);
    const desktop = JSON.stringify(a.desktop_config, null, 2);
    render(ai,
      h("h2", null, t("settings.ai.title")),
      h("p", { class: "small muted" }, t(wording("settings.ai.help"))),
      field({ labelKey: "settings.ai.mode", path: "ai_access", helpKey: "settings.ai.mode_help",
        control: segmented({ ariaKey: "settings.ai.mode", value: a.mode,
          options: ["off", "read", "write"].map((m) => ({ value: m, label: modeLabel(m) })),
          onChange: async (v) => {
            try { await api.put("/api/ai-access", { mode: v }, { ifMatch: false }); toast(t("settings.ai.saved", { mode: modeLabel(v) }), { kind: "ok" }); }
            finally { drawAi(); }
          } }) }),
      field({ labelKey: "settings.ai.push", path: "ai_push", helpKey: "settings.ai.push_help",      // D-W382: per PC, off by default
        control: checkbox({ checked: !!a.push, disabled: a.mode !== "write", labelKey: "settings.ai.push_label",
          onChange: async (v) => {
            try { await api.put("/api/ai-access", { push: v }, { ifMatch: false }); toast(t(v ? "settings.ai.push_on" : "settings.ai.push_off"), { kind: "ok" }); }
            finally { drawAi(); }
          } }) }),
      field({ labelKey: "settings.ai.level", path: "ai_activity_level", helpKey: "settings.ai.level_help",
        control: selectInput({ ariaKey: "settings.ai.level", value: level, disabled: state.readOnly,
          options: [2, 3].map((n) => ({ value: n, label: t(`settings.ai.level_${n}`) })),
          onChange: (v) => save((x) => { if (v === 3) x.ai_activity_level = 3; else delete x.ai_activity_level; }) }) }),
      h("p", { class: "small", dataset: { role: "ai-last" } }, h("strong", null, `${t("settings.ai.last")}: `),
        a.last_ai_change ? t("settings.ai.last_value", { label: a.last_ai_change.label, time: fmtDateTime(a.last_ai_change.at) }) : t("settings.ai.last_none")),
      h("h3", null, t("settings.ai.setup")),
      h("p", { class: "small muted" }, t("settings.ai.setup_help")),
      h("p", { class: "small" }, t("settings.ai.desktop")),
      h("div", { class: "row tight ai-snippet" }, h("pre", { class: "small grow", dataset: { role: "ai-desktop" } }, desktop), copyButton(desktop, "copy-desktop")),
      h("p", { class: "small" }, t("settings.ai.code")),
      h("div", { class: "row tight ai-snippet" }, h("pre", { class: "small grow", dataset: { role: "ai-code" } }, a.code_command), copyButton(a.code_command, "copy-code")));
  };
  drawAi();

  // ------------------------------------------------------------------ backups and restore (D-W40)
  const restore = async (b) => {
    const body = h("div", null, h("p", null, t("settings.restore.message", { when: fmtDateTime(b.created), reason: b.reason || "—" })), h("p", { class: "small muted" }, t("settings.restore.safe")));
    const ok = await openDialog({
      titleKey: "settings.restore.title", body,
      actions: [{ labelKey: "common.cancel", value: false }, { labelKey: "settings.restore.confirm", value: true, kind: "danger primary" }],
    });
    if (ok !== true) return;
    try {
      await api.post(`/api/backups/${encodeURIComponent(b.name)}/restore`, {});
      await loadWorkspace();
      toast(t("settings.restore.done", { when: fmtDateTime(b.created) }), { kind: "ok" });
    } catch (e) {
      if (e.kind === "not_found") { e.handled = true; toast(t("settings.restore.missing"), { kind: "error" }); } else throw e;
    }
  };

  const drawBackups = async () => {
    let rows = [];
    try { rows = await api.get("/api/backups"); } catch (e) { e.handled = true; }
    render(backups,
      h("h2", null, t("settings.backups")),
      h("p", { class: "small muted" }, t("settings.backups_help")),
      rows.length ? h("div", { class: "scroll-x" }, h("table", { class: "small" },
        h("thead", null, h("tr", null, h("th", null, t("settings.backups_col.created")), h("th", null, t("settings.backups_col.reason")), h("th", { class: "num" }, t("settings.backups_col.size")), h("th", null))),
        h("tbody", null, rows.slice(0, 50).map((b) => h("tr", { dataset: { backup: b.name } },
          h("td", null, fmtDateTime(b.created)), h("td", null, b.reason || "—"), h("td", { class: "num" }, t("settings.kb", { value: fmtNumber(b.size / 1024, 0) })),
          h("td", null, h("button", { type: "button", class: "btn small", dataset: { action: "restore" }, onclick: () => restore(b) }, t("settings.restore.button"))))))))
        : h("p", { class: "small muted" }, t("settings.no_backups")));
  };

  drawForm();
  const drawAgain = redrawer(form, drawForm, () => saving > 0);
  const googlePanel = mountGooglePanel(google, { save });
  const panels = mountPanels(sportBox, "settings", { get: () => saved || state.ws.settings || {}, save });
  await drawBackups();
  if (route.query.field) focusField(form, route.query.field);
  const offs = [
    on("workspace", () => { saved = null; drawAgain(); panels.refresh(); googlePanel.update(); drawBackups(); drawAi(); }), on("issues", () => showIssues(form, issuesFor("settings"), { summary: true })), on("readonly", () => { drawForm(); googlePanel.update(); drawSharing(); drawAi(); })];
  return {
    update(r) { if (r.query.field) focusField(form, r.query.field); },
    unmount() { offs.forEach((off) => off()); googlePanel.unmount(); panels.stop(); },
  };
}
