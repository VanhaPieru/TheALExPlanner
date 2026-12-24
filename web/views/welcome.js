// The welcome page (WP14, D-W206, D-W207): shown once after the first-run data-folder step created a workspace, and
// reopened from Settings → "Show the welcome steps". Three steps, each skippable, then the calendar:
//   1. Start from: Examples (examples/starter.alex.json), a share file (the import dialog) or Empty (only the starter's
//      zones and workout types). All go through the share-file import (preview, then one undoable change). The old
//      workbook option went with the Excel import (D-W261).
//   2. Your paces: a race (distance and time) gives suggested paces, accepted one by one (Next takes the suggestion for
//      every pace still empty), plus max and rest HR (each says "Saved" once stored).
// QoL-15 (D-W258): step 1 first asks for the units (km or miles, miles preselected when the browser's region is the US);
// the choice is applied when step 1 is left (units-switch.js), so the paces step already reads in it.
// WP17: step 1 also asks which sports the athlete does (where more than one is installed), applied the same way; without
// running the paces step asks only for the heart rates.
//   3. Garmin: the login dialog of the Sync screen, or "Skip: plan without Garmin".
// The step reached is kept in localStorage (a convenience: every access is guarded); no workspace field.

import { h, render } from "../components/dom.js";
import { t, uiLanguage } from "../i18n.js";
import * as api from "../api.js";
import { state, cachedGet, enabledSports } from "../state.js";
import { paceInput, hrInput, raceDistanceInput, checkbox } from "../components/inputs.js";
import { sportName } from "./sports-common.js";
import { paceDisplay } from "../units.js";
import { unitsChoice, suggestedUnits, applyUnits } from "./units-switch.js";
import { importFile, openImportDialog } from "./share-import.js";
import { openGarminLoginDialog } from "./sync.js";
import { welcomeKey } from "./athletes-menu.js";
import { profileSport } from "../sports/index.js";

// QoL-23: the progress is kept per athlete (alex.welcome.<athlete id>), so a new athlete gets its own welcome steps
const KEY = welcomeKey();
const STEPS = ["start", "paces", "garmin"];
const clone = (x) => JSON.parse(JSON.stringify(x));
const msgOf = (e) => [e.error, ...(e.issues || []).map((i) => i.message).filter((m) => m && m !== e.error)].filter(Boolean).join(" · ") || t("errors.unknown");

function readProgress() {
  try { const v = JSON.parse(localStorage.getItem(KEY) || "null"); return v && typeof v === "object" ? v : {}; } catch (e) { return {}; }
}
function writeProgress(v) {
  try { localStorage.setItem(KEY, JSON.stringify(v)); } catch (e) { /* private window: the page still works */ }
}

/** The starter share file, or throws. */
async function fetchStarter() {
  const res = await fetch("examples/starter.alex.json", { cache: "no-store" });
  if (!res.ok) throw Object.assign(new Error(`HTTP ${res.status}`), { error: `examples/starter.alex.json: HTTP ${res.status}` });
  return res.json();
}

export async function mount(el, route) {
  const stored = readProgress();
  let step = Math.min(STEPS.length, Math.max(1, Number(route.query.step || (stored.done ? 1 : stored.step) || 1)));
  let busy = false;
  let garminOk = false;

  const heads = h("ol", { class: "welcome-steps", "aria-label": t("welcome.steps_label") });
  const msgBox = h("div", { role: "status", dataset: { role: "welcome-message" } });
  const stage = h("div", { class: "welcome-stage" });
  render(el, h("div", { class: "page single welcome" },
    h("section", { class: "panel" },
      h("div", { class: "row" }, h("h1", null, t("welcome.title")), h("span", { style: { flex: "1" } }),
        h("button", { type: "button", class: "btn small", dataset: { action: "skip-all" }, onclick: () => finish() }, t("welcome.skip_all"))),
      h("p", { class: "muted" }, t("welcome.intro")),
      state.readOnly ? h("p", { class: "callout warn" }, t("welcome.read_only")) : null,
      heads, msgBox, stage)));

  const say = (text, kind = "danger") => render(msgBox, text ? h("p", { class: ["callout", kind] }, text) : null);
  const remember = () => writeProgress({ step, units, ...(picked ? { sports: picked } : {}) });
  const finish = () => { writeProgress({ done: true }); location.hash = "#/calendar"; };
  // QoL-15: the units chosen on step 1 (kept with the progress), applied when step 1 is left
  // (reopened from Settings after the first run, it starts from the workspace's own units)
  const wsUnits = (state.ws.settings || {}).units === "imperial" ? "imperial" : "metric";
  let units = wsUnits === "imperial" || stored.done ? wsUnits : (stored.units || suggestedUnits());
  // WP17: the sports ticked on step 1 (null: none touched, the workspace's own), applied with the units
  let installed = [];
  let picked = Array.isArray(stored.sports) && !stored.done ? stored.sports : null;
  const sportsNow = () => picked || enabledSports();
  const ensureSports = async () => {
    if (!picked) return;
    const now = enabledSports();
    const wanted = [...now.filter((k) => picked.includes(k)), ...picked.filter((k) => !now.includes(k))];
    if (!wanted.length || wanted.join(" ") === now.join(" ")) return;
    try { savedProfile = await api.put("/api/profile", { ...clone(state.ws.profile || {}), sports: wanted }, { expectIssues: true, query: { lang: uiLanguage() } }); }
    catch (e) { e.handled = true; say(t("welcome.sports.failed", { message: msgOf(e) })); picked = null; }
  };
  const ensureUnits = async () => {
    if (state.readOnly) return;
    try { await applyUnits(units); } catch (e) { e.handled = true; say(t("welcome.units.failed", { message: msgOf(e) })); return; }
    await ensureSports();
  };
  const sportsBlock = () => (installed.length < 2 ? null : [
    h("h2", { class: "welcome-sports-head" }, t("welcome.sports.title")),
    h("p", { class: "small muted" }, t("welcome.sports.help")),
    h("div", { class: "row welcome-sports", dataset: { role: "welcome-sports" } }, installed.map((key) => {
      const on_ = sportsNow();
      const box = checkbox({ label: sportName(key), checked: on_.includes(key), disabled: busy || state.readOnly || (on_.length === 1 && on_[0] === key),
        onChange: (v) => { picked = installed.filter((k) => (k === key ? v : sportsNow().includes(k))); remember(); drawStart(); } });
      box.input.dataset.sport = key;
      return box.el;
    }))]);
  const goto = async (n) => {
    if (step === 1 && n !== 1) await ensureUnits();
    if (n > STEPS.length) { finish(); return; }
    step = Math.max(1, n);
    remember();
    say(null);
    draw();
  };

  const drawHeads = () => render(heads, STEPS.map((k, i) => h("li", { class: i + 1 === step ? "on" : null, "aria-current": i + 1 === step ? "step" : null, dataset: { step: String(i + 1) } },
    h("button", { type: "button", class: "welcome-step-btn", onclick: () => goto(i + 1) }, h("span", { class: "n" }, String(i + 1)), " ", t(`welcome.steps.${k}`)))));

  // ------------------------------------------------------------------ step 1: start from
  const run = async (fn) => {
    if (busy) return;
    busy = true;
    say(t("welcome.start.working"), "info");
    drawStart();
    try {
      await ensureUnits();
      const res = await fn();
      busy = false;
      if (res) goto(2); else { say(null); drawStart(); }
    } catch (e) {
      busy = false;
      if (e.kind === "invalid" || e.status === 413) e.handled = true;
      if (e.kind === "network") { say(null); } else say(t("welcome.start.failed", { message: msgOf(e) }));
      drawStart();
    }
  };
  const startExamples = () => run(async () => importFile(await fetchStarter(), { navigate: false }));
  const startEmpty = () => run(async () => {
    const s = await fetchStarter();
    return importFile({ format: s.format, schema: s.schema, sport: s.sport, name: t("welcome.start.empty_name"), zones: s.zones || [], types: s.types || [] }, { navigate: false });
  });
  const startFile = async () => {
    const res = await openImportDialog({ navigate: false });
    if (res) goto(2);
  };

  const card = (key, onclick) => h("button", { type: "button", class: "welcome-card", disabled: busy || state.readOnly, dataset: { start: key }, onclick },
    h("b", null, t(`welcome.start.${key}`)), h("span", { class: "small muted" }, t(`welcome.start.${key}_help`)));

  function drawStart() {
    render(stage,
      h("h2", null, t("welcome.units.title")),
      h("p", { class: "small muted" }, t("welcome.units.help")),
      unitsChoice(units, (u) => { units = u; remember(); drawStart(); }, { disabled: busy || state.readOnly }),
      sportsBlock(),
      h("h2", null, t("welcome.start.title")),
      h("p", { class: "small muted" }, t("welcome.start.help")),
      h("div", { class: "welcome-cards" }, card("examples", startExamples), card("file", startFile), card("empty", startEmpty)),
      h("div", { class: "row welcome-nav" }, h("button", { type: "button", class: "btn", dataset: { action: "next" }, onclick: () => goto(2) }, t("welcome.next"))));
  }

  // ------------------------------------------------------------------ step 2: your paces
  let savedProfile = null;
  let chain = Promise.resolve();
  let anySaved = false;
  let suggestion = null;         // POST /api/profile/estimate's answer, with the race that was asked
  const usedPaces = new Set();
  const paceOrder = () => profileSport().paceKeys;
  const paceLabel = (k) => (paceOrder().includes(k) ? t(`profile.paces.${k}`) : k);

  const saveProfile = (mutate) => {
    const next = chain.then(() => saveNow(mutate));
    chain = next.catch(() => {});
    return next;
  };
  const saveNow = async (mutate) => {
    const p = clone(savedProfile || state.ws.profile || {});
    p.hr = p.hr || {};
    const mine = profileSport().ensure(p);
    mine.race_results = mine.race_results || [];
    mutate(p);
    try {
      savedProfile = await api.put("/api/profile", p, { expectIssues: true });
      anySaved = true;
      say(null);
      return true;
    } catch (e) {
      if (e.kind === "invalid") { e.handled = true; say(t("welcome.paces.not_saved", { message: msgOf(e) })); return false; }
      throw e;
    }
  };
  const currentPaces = () => profileSport().of(savedProfile || state.ws.profile).paces || {};

  /** Save one suggested pace (and the race it came from, once) into the profile. */
  const usePaceQuiet = async (key, value) => {
    const asked = suggestion && suggestion.asked;
    const ok = await saveProfile((p) => {
      const mine = profileSport().of(p);
      mine.paces[key] = value;
      if (asked && !mine.race_results.some((r) => r.distance_km === asked.distance_km && r.time === asked.time)) mine.race_results.push({ distance_km: asked.distance_km, time: asked.time, date: null });
    });
    if (ok) usedPaces.add(key);
    return ok;
  };
  const usePace = async (key, value) => { if (await usePaceQuiet(key, value)) drawPaces(); };

  function drawPaces() {
    const profile = savedProfile || state.ws.profile || {};
    const hr = profile.hr || {};
    const dist = raceDistanceInput({ ariaKey: "welcome.paces.distance", value: suggestion ? suggestion.asked.distance_km : undefined });
    const time = paceInput({ hours: true, ariaKey: "welcome.paces.time", value: suggestion ? suggestion.asked.time : "" });
    const estimate = async () => {
      const d = dist.get(); const tm = time.get();
      if (!d || !tm || typeof tm !== "string") { say(t("welcome.paces.need_both"), "warn"); return; }
      try {
        const r = await api.post("/api/profile/estimate", { race_results: [{ distance_km: d, time: tm }] }, { expectIssues: true });
        suggestion = { ...r, asked: { distance_km: d, time: tm } };
        usedPaces.clear();
        say(null);
        drawPaces();
      } catch (e) {
        if (e.kind === "invalid") { e.handled = true; say(msgOf(e)); } else throw e;
      }
    };
    const maxHr = hrInput({ value: hr.max, ariaKey: "profile.hr.max", onChange: (v) => saveProfile((p) => { p.hr.max = v; }).then(drawIfFailed) });
    const restHr = hrInput({ value: hr.rest, ariaKey: "profile.hr.rest", onChange: (v) => saveProfile((p) => { p.hr.rest = v; }).then(drawIfFailed) });
    // Fix pack 1: like a pace, a heart rate says "Saved" once it is stored. Updated in place (a redraw would take the
    // focus away from the field being tabbed to), together with the Next / Skip button.
    const hrSlot = { max: h("span", { class: "hr-saved" }), rest: h("span", { class: "hr-saved" }) };
    const hrStored = (k) => { const v = ((savedProfile || state.ws.profile || {}).hr || {})[k]; return v !== null && v !== undefined; };
    const refreshSaved = () => {
      for (const k of ["max", "rest"]) render(hrSlot[k], hrStored(k) ? h("span", { class: "tag ok", dataset: { role: "saved" } }, t("welcome.paces.saved")) : null);
      drawNav();
    };
    const drawIfFailed = (ok) => { if (!ok) drawPaces(); else refreshSaved(); };
    // Next fills every pace still empty from the suggestion (paces already set are left alone), even without "Use"
    const suggestKeys = () => (suggestion ? Object.keys(suggestion.suggestions || {}).sort((a, b) => paceOrder().indexOf(a) - paceOrder().indexOf(b)) : []);
    const emptyKeys = () => suggestKeys().filter((k) => !currentPaces()[k]);
    const fillEmpty = async () => {
      if (state.readOnly) return true;
      for (const k of emptyKeys()) if (!(await usePaceQuiet(k, suggestion.suggestions[k]))) return false;
      return true;
    };
    const navBox = h("div", { class: "row welcome-nav" });
    const drawNav = () => render(navBox, anySaved || (!state.readOnly && emptyKeys().length)
      ? h("button", { type: "button", class: "btn primary", dataset: { action: "next" }, onclick: async () => { if (await fillEmpty()) goto(3); else drawPaces(); } }, t("welcome.next"))
      : h("button", { type: "button", class: "btn", dataset: { action: "skip" }, onclick: () => goto(3) }, t("welcome.paces.skip")));
    let table = null;
    if (suggestion) {
      const keys = suggestKeys();
      const cur = currentPaces();
      table = h("div", { class: "welcome-suggest", dataset: { role: "suggestions" } },
        h("p", { class: "small muted" }, t("welcome.paces.formula", { formula: suggestion.formula })),
        h("div", { class: "scroll-x" }, h("table", { class: "small" },
          h("thead", null, h("tr", null, h("th", null, t("profile.estimate.pace")), h("th", null, t("profile.estimate.current")), h("th", null, t("profile.estimate.suggested")), h("th", null))),
          h("tbody", null, keys.map((k) => h("tr", { dataset: { pace: k } },
            h("th", { scope: "row" }, paceLabel(k)), h("td", null, cur[k] ? paceDisplay(cur[k]) : "—"), h("td", null, h("b", null, paceDisplay(suggestion.suggestions[k]))),
            h("td", null, usedPaces.has(k) || cur[k] === suggestion.suggestions[k]
              ? h("span", { class: "tag ok", dataset: { role: "saved" } }, t("welcome.paces.saved"))
              : h("button", { type: "button", class: "btn small", disabled: state.readOnly, dataset: { action: "use-pace", pace: k }, onclick: () => usePace(k, suggestion.suggestions[k]) }, t("profile.estimate.use")))))))),
        h("p", null, h("button", { type: "button", class: "btn small", disabled: state.readOnly, dataset: { action: "use-all" },
          onclick: async () => { for (const k of keys) if (currentPaces()[k] !== suggestion.suggestions[k]) { if (!(await usePaceQuiet(k, suggestion.suggestions[k]))) break; } drawPaces(); } }, t("welcome.paces.use_all"))));
    }
    const paced = !sportsNow().length || sportsNow().includes(profileSport().key);           // paces are running's
    render(stage,
      h("h2", null, t(paced ? "welcome.paces.title" : "welcome.paces.hr")),
      paced ? [h("p", { class: "small muted" }, t("welcome.paces.help")),
        h("h3", null, t("welcome.paces.race")),
        h("div", { class: "row race-add", dataset: { role: "race" } }, h("label", { class: "small" }, t("welcome.paces.distance"), " ", dist.el), h("label", { class: "small" }, t("welcome.paces.time"), " ", time.el),
          h("button", { type: "button", class: "btn", dataset: { action: "suggest" }, onclick: estimate }, t("welcome.paces.suggest"))),
        table] : null,
      paced ? h("h3", null, t("welcome.paces.hr")) : null,
      h("div", { class: "row", dataset: { role: "hr" } }, h("label", { class: "small", dataset: { field: "hr.max" } }, t("profile.hr.max"), " ", maxHr.el, " ", hrSlot.max),
        h("label", { class: "small", dataset: { field: "hr.rest" } }, t("profile.hr.rest"), " ", restHr.el, " ", hrSlot.rest)),
      navBox);
    refreshSaved();
  }
  // ------------------------------------------------------------------ step 3: Garmin
  async function loadGarmin() {
    try { garminOk = !!(await api.get("/api/garmin/status")).tokens_present; } catch (e) { e.handled = true; garminOk = false; }
  }
  async function drawGarmin() {
    await loadGarmin();
    if (step !== 3) return;
    render(stage,
      h("h2", null, t("welcome.garmin.title")),
      h("p", { class: "small muted" }, t("welcome.garmin.help")),
      h("p", { dataset: { role: "garmin-status" } }, garminOk ? h("span", { class: "tag ok" }, t("welcome.garmin.connected")) : t("welcome.garmin.not_connected")),
      h("div", { class: "row welcome-nav" },
        h("button", { type: "button", class: "btn", disabled: state.readOnly, dataset: { action: "garmin-login" }, onclick: () => openGarminLoginDialog(() => { drawGarmin(); }) }, t("welcome.garmin.login")),
        garminOk
          ? h("button", { type: "button", class: "btn primary", dataset: { action: "finish" }, onclick: () => finish() }, t("welcome.garmin.finish"))
          : h("button", { type: "button", class: "btn", dataset: { action: "skip" }, onclick: () => finish() }, t("welcome.garmin.skip"))));
  }

  function draw() {
    drawHeads();
    if (step === 1) drawStart();
    else if (step === 2) drawPaces();
    else drawGarmin();
  }

  remember();
  draw();
  cachedGet("/api/sports").then((got) => { installed = got.sports.map((x) => x.sport); if (step === 1) drawStart(); }).catch((e) => { e.handled = true; });
  return {
    update(r) {
      const n = Number(r.query.step);
      if (n >= 1 && n <= STEPS.length && n !== step) goto(n);
    },
  };
}
