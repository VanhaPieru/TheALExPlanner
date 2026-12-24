// Profile. WP6: the editable profile (heart rate, paces, race results, default zone mode; every change saves at once,
// D-W120), the pace estimate from a race (suggestions, accepted one by one), and the zones table with the zone editor
// (HR and pace definitions, per-zone mode, where-used, add / delete). The browser computes nothing: values shown come
// from GET /api/zones, the live strip of the editor from POST /api/zones/preview, the effect of a change from POST
// /api/impact (D-W120, D-W121).
// QoL-16 (D-W282..D-W284): under the paces, the planned pace changes (values that take effect from a date: add, edit,
// delete, each with its impact line) and the past ones (read-only, deletable). The boxes above stay "today" and write
// no record. The pace methods dialog applies from today, or from a date through the change dialog.
// WP17 (docs/sports/README.md#rules-for-every-sport): with one sport the page is that, plus the small *Sports* choice
// at the bottom. With two or more it has tabs, the open one remembered: *General* (heart rate, sports) and one per
// sport (the paces, dated changes, race results, its zones and its own section of web/sports/). A sport's section gets
// the page's own save queue and history (mountPanels' ctx); a dated change holds several sports' values and each tab
// shows and edits its own (pace-history.js).

import { h, render, debounce, once } from "../components/dom.js";
import { t, has, enumLabel, fmtNumber, fmtDate, isoDate, uiLanguage } from "../i18n.js";
import * as api from "../api.js";
import { state, on, issuesFor, zoneRows, defaultSport, sportInfo, sportOf, enabledSports, multiSport, cachedGet } from "../state.js";
import { hrInput, paceInput, numberInput, pctInput, textInput, selectInput, segmented, checkbox, parseMmss, formatMmss, raceDistanceInput } from "../components/inputs.js";
import { isImperial, parseStoredPace, storedPace, paceDisplay, perDist, secPerKmFrom, roundTo } from "../units.js";
import { field, formGrid, showIssues, clearIssues, focusField, redrawer, stopAtRefused } from "../components/fields.js";
import { hrDefText, paceDefText, powerDefText, cssDefText, sentText, resolvedText, powerValueText, cssValueText, sentMode } from "../components/zones.js";
import { issueList } from "../components/issues.js";
import { openDialog, confirmDialog, toast } from "../components/dialog.js";
import { whereUsedText, whereUsedDetails } from "./common.js";
import { findDuplicates, filterRows, isUnused, PACE_TOL_S, HR_TOL_BPM, POWER_TOL_W } from "./zone-xref.js";
import { openMaxHr, openPredict } from "./fitness.js";
import { paceOrder, paceLabel, addDays, pendingChanges, pastChanges, valuesOn, changeParts, partText, datedTabs, datedTab, hasValues,
  withoutTab, hasAnyValue, alsoLines, getPath, setPath, mergeValues } from "./pace-history.js";
import { profileSport, mountPanels, sportUI } from "../sports/index.js";
import { sportName, sportMark } from "./sports-common.js";
import { storedWatch, same } from "./changed-elsewhere.js";

const clone = (x) => JSON.parse(JSON.stringify(x));
const isNum = (v) => v !== null && v !== undefined;
/** D-W167: a value typed by hand no longer comes from a method; an empty sources map is left out. */
const dropSource = (p, path) => { if (p.sources) { delete p.sources[path]; if (!Object.keys(p.sources).length) delete p.sources; } };
let zoneShow = "all";           // the zones table's Show filter, kept while the app is open
const TAB_KEY = "alex.profile.tab";
const readTab = () => { try { return localStorage.getItem(TAB_KEY) || "general"; } catch (e) { return "general"; } };
const writeTab = (v) => { try { localStorage.setItem(TAB_KEY, v); } catch (e) { /* this session only */ } };
let garminEstimates = null;     // GET /api/garmin/estimates' answer, kept for this session (WP6b)

// ----------------------------------------------------------------------------- zone draft <-> API zone
// The pace centre is one choice: a profile pace (with an offset in s or %), or a custom pace (CUSTOM). The three stored
// forms stay as they are: from_profile (+ offset_s), pct_of + pct (the offset in % is pct - 100), or pace.
const CUSTOM = "__custom__";    // not a profile pace key (those are lower_snake words)
const round2 = (x) => Math.round(x * 100) / 100;

const ZONE_KEYS = ["key", "name", "sport", "mode", "hr", "pace", "assumed_pace", "power", "css", "effort"];

/** The editor's working copy of a zone (flat) from the API zone. */
function toDraft(z) {
  const power = z.power ? { low: z.power.low_pct ?? null, high: z.power.high_pct ?? null } : null;
  const rest = Object.fromEntries(Object.entries(z).filter(([k, v]) => !ZONE_KEYS.includes(k) && isNum(v)));
  const hr = z.hr ? { basis: z.hr.basis || "max", low: z.hr.low_pct ?? null, high: z.hr.high_pct ?? null } : null;
  let pace = null;
  if (z.pace) {
    const c = z.pace.centre || {};
    const tol = (x) => (x ? (isNum(x.s) ? { v: x.s, unit: "s" } : { v: x.pct ?? null, unit: "pct" }) : { v: null, unit: "s" });
    const faster = tol(z.pace.faster);
    const slower = tol(z.pace.slower);
    // `stored` keeps an exact stored % (e.g. 103.333 from a share file) for a zone saved without touching it
    const centre = c.pct_of ? { src: c.pct_of, unit: "pct", offset: round2((c.pct ?? 100) - 100), custom: "", stored: { src: c.pct_of, offset: round2((c.pct ?? 100) - 100), pct: c.pct } }
      : (c.from_profile ? { src: c.from_profile, unit: "s", offset: c.offset_s ?? 0, custom: "" }
        : { src: CUSTOM, unit: "s", offset: 0, custom: c.pace || "" });
    pace = { ...centre, faster, slower, linked: faster.v === slower.v && faster.unit === slower.unit };
  }
  const ap = z.assumed_pace;
  return {
    key: z.key || "", name: z.name || "", sport: z.sport || defaultSport(), mode: z.mode || null, hr, pace, power, rest,
    css: z.css ? { offset: z.css.offset_s ?? 0 } : null, effort: z.effort || null,
    assumed: typeof ap === "string" ? { src: CUSTOM, custom: ap, offset: 0 }
      : (ap ? { src: ap.from_profile || "", custom: "", offset: ap.offset_s ?? 0 } : { src: "", custom: "", offset: 0 }),
  };
}

/** The API zone from the draft; empty parts are left out. */
function fromDraft(d) {
  const tol = (x) => (isNum(x.v) ? (x.unit === "pct" ? { pct: x.v } : { s: x.v }) : null);
  const out = { ...d.rest, key: d.key || "", name: d.name || "", sport: d.sport || defaultSport() };     // what isn't edited is kept
  if (d.power) out.power = { low_pct: d.power.low, high_pct: d.power.high };
  if (d.css) out.css = { offset_s: d.css.offset };
  if (d.effort) out.effort = d.effort;
  if (d.hr) out.hr = { basis: d.hr.basis, low_pct: d.hr.low, high_pct: d.hr.high ?? 0 };
  if (d.pace) {
    const p = d.pace;
    const off = p.offset || 0;
    const centre = p.src === CUSTOM ? { pace: p.custom || null }
      : (!off ? { from_profile: p.src }
        : (p.unit === "pct" ? { pct_of: p.src, pct: p.stored && p.stored.src === p.src && p.stored.offset === off ? p.stored.pct : round2(100 + off) }
          : { from_profile: p.src, offset_s: off }));
    const slower = p.linked ? p.faster : p.slower;
    out.pace = { centre, faster: tol(p.faster), slower: tol(slower) };
  }
  if (d.mode) out.mode = d.mode;
  if (!d.pace) {
    const a = d.assumed;
    if (a.src === CUSTOM) { if (a.custom) out.assumed_pace = a.custom; }
    else if (a.src) out.assumed_pace = { from_profile: a.src, offset_s: a.offset || null };
  }
  return out;
}

/** What the editor writes of a zone, a line each, for the question when it was changed elsewhere (changed-elsewhere.js). */
function zoneFields(zone) {
  const z = fromDraft(toDraft(zone));                      // (an exact stored % and the like: as a save would write it)
  const part = (key, labelKey, value, text) => ({ key, label: t(labelKey), value, text: value ? text(value) : "" });
  const assumed = (a) => (typeof a === "string" ? a : paceDefText({ centre: a }));
  return [
    { key: "name", label: t("zones.col.name"), value: z.name, text: z.name },
    part("mode", "zones.mode.zone", z.mode, (v) => enumLabel("zone_mode", v)),
    part("hr", "zones.editor.hr_title", z.hr, hrDefText), part("pace", "zones.editor.pace_title", z.pace, paceDefText),
    part("power", "zones.editor.power_title", z.power, powerDefText), part("css", "zones.editor.css_title", z.css, cssDefText),
    part("effort", "zones.editor.effort_title", z.effort, (v) => enumLabel("effort", v)),
    part("assumed_pace", "zones.editor.assumed_pace", z.assumed_pace, assumed),
  ];
}

export async function mount(el, route) {
  const form = h("section", { class: "panel", id: "profile-form" });
  const zones = h("section", { class: "panel", id: "zones" });
  const editorBox = h("section", { class: "panel", id: "zone-editor", hidden: true });
  const noteBox = h("div", { dataset: { role: "impact-note" } });
  // the zones table takes the full width under the profile: its Used by column lists names (WP16 3a)
  const sportBox = h("div", { dataset: { role: "sport-panels" } });         // WP17: a sport's own section (web/sports/)
  const head = h("div", { class: "profile-head", dataset: { role: "profile-head" }, hidden: true });     // two or more sports
  const emptyBox = h("p", { class: "small muted", dataset: { role: "sport-nothing" }, hidden: true });
  const sportsBox = h("section", { class: "panel", id: "profile-sports" });
  const page = h("div", { class: "page single" }, head, form, noteBox, zones, editorBox, sportBox, emptyBox, sportsBox);
  render(el, page);
  // whatever is typed or picked in the zone editor is unsaved work, from the first key
  let zoneTyped = 0;              // counts them, to tell what came while a save was on its way
  for (const kind of ["input", "change"]) editorBox.addEventListener(kind, () => { if (draft) { zoneDirty = true; zoneTyped += 1; } });

  let rows = [];
  let zoneKey = route.query.zone || null;      // a zone key, "new" or null
  let draft = null;
  let drawnZone = null;
  let zoneDirty = false;          // something was changed in the zone editor: a re-read of the plan leaves it as it is
  let stripNow = null;            // the open editor's "resolves to", again
  let impactText = "";
  let tab = route.query.tab || readTab();

  // ------------------------------------------------------------------ the tabs (two or more sports)
  const tabs = () => ["general", ...enabledSports()];
  /** The open tab: null with one sport (the whole page). */
  const currentTab = () => (!multiSport() ? null : tabs().includes(tab) ? tab : "general");
  /** The sport whose zones the table shows and a new zone is of: the tab's, or null for all of them (one sport). */
  const zoneSport = () => { const now = currentTab(); return now === "general" ? null : now; };
  /** The tab a link asks for: ?tab=, a zone's sport, or the field of an issue. */
  const tabOfRoute = (r) => {
    if (r.query.tab) return r.query.tab;
    const z = r.query.zone && (state.ws.zones || []).find((x) => x.key === r.query.zone);
    if (z) return sportOf(z);
    const field_ = String(r.query.field || "");
    if (field_.startsWith("hr.")) return "general";
    const [first] = field_.split(".");
    return enabledSports().includes(first) ? first : null;
  };
  const choose = (r) => { const want = tabOfRoute(r); if (want) { tab = want; writeTab(want); } };
  const drawHead = () => {
    const now = currentTab();
    head.hidden = !now;
    if (!now) { render(head); return; }
    render(head,
      h("h1", null, t("profile.title")),
      h("p", { class: "small muted" }, t("common.autosave_help")),
      h("nav", { class: "tabs", role: "tablist", dataset: { multisport: "" } }, tabs().map((k) => h("a", {
        href: `#/profile?tab=${encodeURIComponent(k)}`, role: "tab", class: k === now ? "on" : null, "aria-selected": k === now ? "true" : "false",
        dataset: { tab: k },
      }, k === "general" ? t("profile.tab.general") : [sportMark(k), " ", sportName(k)]))));
  };
  /** Show what belongs to the open tab. */
  const applyTab = () => {
    const now = currentTab();
    const paces = !now || now === profileSport().key;
    if (now) page.dataset.tabbed = ""; else delete page.dataset.tabbed;        // no gap for what this tab leaves empty
    const zoned = !now || (now !== "general" && sportInfo(now).zone_modes.length > 0);
    form.hidden = !(paces || now === "general");
    zones.hidden = !zoned;
    if (!zoned) editorBox.hidden = true;
    let own = false;
    for (const s of sportBox.querySelectorAll("[data-sport-panel]")) { s.hidden = !!now && s.dataset.sportPanel !== now; own = own || !s.hidden; }
    sportsBox.hidden = !(!now || now === "general");
    emptyBox.hidden = !(now && now !== "general" && !paces && !zoned && !own);
    emptyBox.textContent = emptyBox.hidden ? "" : t("profile.tab.nothing", { sport: sportName(now) });
    // a sport whose section goes beside its zones: on its tab, or on the whole page when it is the only one
    const one = now || (enabledSports().length === 1 ? enabledSports()[0] : null);
    const side = one && one !== "general" && sportUI(one).profile;
    if (side && side.beside) page.dataset.beside = ""; else delete page.dataset.beside;
  };
  /** The profile's problems that belong to the form: a sport's section shows its own. */
  const formIssues = () => {
    const theirs = enabledSports().filter((k) => sportUI(k).profile);
    return issuesFor("profile").filter((i) => !theirs.includes(String((i.where || {}).field || "").split(".")[0]));
  };

  // ------------------------------------------------------------------ the sports in use
  let sportsSeq = 0;
  /** The sports the app has, each with a line on what it is; ticking one adds it (and, the first time, its default zones
   *  and types) in one change. The server refuses to switch off a sport with sessions from today on, and the last one. */
  const drawSports = async () => {
    const mine = ++sportsSeq;
    let list = [];
    try { list = (await cachedGet("/api/sports")).sports; } catch (e) { e.handled = true; }
    if (mine !== sportsSeq) return;
    const on_ = enabledSports();
    render(sportsBox,
      h("h2", null, t("profile.sports.title")),
      h("p", { class: "small muted" }, t("profile.sports.help")),
      h("ul", { class: "plain sport-choice", dataset: { role: "sport-choice" } }, list.map((info) => {
        const key = info.sport;
        const box = checkbox({ label: sportName(key), checked: on_.includes(key), disabled: !!state.readOnly, onChange: (v) => switchSport(key, v) });
        box.input.dataset.sport = key;
        return h("li", null, box.el, has(`profile.sports.about.${key}`) ? h("span", { class: "small muted" }, t(`profile.sports.about.${key}`)) : null);
      })));
  };
  const switchSport = async (key, wanted) => {
    const now = enabledSports();
    const sports = wanted ? [...now, key] : now.filter((k) => k !== key);
    try {
      await saveHistory((p) => { p.sports = sports; }, { lang: uiLanguage() });     // the names of what the sport brings
      toast(t(wanted ? "profile.sports.enabled" : "profile.sports.disabled", { sport: sportName(key) }),
        { kind: "ok", action: { labelKey: "undo.undo", onClick: () => window.alex && window.alex.undo() } });
    } catch (e) {
      e.handled = true;
      toast(e.error || t("errors.unknown"), { kind: "error" });
      drawSports();
    }
  };

  // ------------------------------------------------------------------ profile (autosave)
  /** Save a changed copy of the profile, saying first what it changes (QoL-6); issues land on their fields. */
  // One save at a time, each built on the server's answer to the previous one (D-W120 follow-up): state.ws only
  // follows after the refresh, so two quick edits would otherwise send the second with the first one's old value.
  let saved = null;
  let chain = Promise.resolve();
  // Fix pack 1: a race row saves on every change and the workspace re-read that follows used to rebuild the whole form from
  // the stored km, which flipped an "Other" distance equal to a standard race to that race and guessed the unit again
  // (16.09 km read back as 10 mi). A row edit remembers what it saved (rowSig); the re-read of exactly that profile
  // doesn't rebuild the form. Any other save clears it, and every redraw does.
  let rowSig = null;
  const sigOf = (v) => JSON.stringify(v, (k, x) => (x && typeof x === "object" && !Array.isArray(x) ? Object.fromEntries(Object.keys(x).sort().map((key) => [key, x[key]])) : x));
  const saveRow = (mutate) => saveProfile(mutate, { fromRow: true });
  /** o: {fromRow, root (where its issues show, else the form), note (where the impact line goes)} */
  let saving = 0;                          // saves on their way: the form isn't drawn again with the values before them
  const saveProfile = (mutate, o = {}) => {
    saving += 1;
    const run = api.untilSaved(chain.then(() => saveProfileNow(mutate, o)).finally(() => { saving -= 1; }));
    chain = run.catch(() => {});
    return run;
  };
  const saveProfileNow = async (mutate, { fromRow = false, root = form, note = noteBox }) => {
    rowSig = null;
    const next = clone(saved || state.ws.profile || {});
    next.hr = next.hr || {};
    if (enabledSports().includes(profileSport().key)) profileSport().ensure(next);
    const before = clone(next);
    mutate(next);
    clearIssues(root);
    let imp = null;
    try { imp = await api.post("/api/impact", { kind: "profile", after: next }, { expectIssues: true }); } catch (e) { if (e.kind === "invalid") e.handled = true; else throw e; }
    try {
      saved = await api.put("/api/profile", next, { expectIssues: true });
    } catch (e) {
      if (e.kind === "invalid") {
        e.handled = true;
        showIssues(root, e.issues || [], { summary: true });
        toast(t("profile.not_saved"), { kind: "error" });
        return false;
      }
      throw e;
    }
    impactText = imp && imp.future_days ? t("profile.impact_days", { future: imp.future_days, on_garmin: imp.on_garmin }) : "";
    const until = impactText ? untilText(before, next) : "";
    if (until) impactText = `${impactText} ${until}`;
    for (const older of page.querySelectorAll('[data-role="impact"]')) older.remove();       // one note at a time
    render(note, impactText ? h("p", { class: "callout small", dataset: { role: "impact" } }, impactText) : null);
    if (fromRow) rowSig = sigOf(saved);
    return true;
  };

  /** QoL-16: a value typed in the boxes changes today's value until a planned change sets it again: "Until Jan 4 (a
   *  planned change sets VO2max from Jan 5)." Empty when no planned change sets a value this edit changed. */
  const untilText = (a, b) => {
    const changed = new Set(datedTabs().flatMap((tab) => tab.groups(a, b).flatMap((g) => g.fields))
      .map((f) => f.path).filter((path) => getPath(a, path) !== getPath(b, path)));
    const today = isoDate(new Date());
    for (const c of pendingChanges(b)) {
      if (c.from <= today) continue;
      const hit = changeParts(b, c, false).filter((x) => changed.has(x.path));
      if (hit.length) return t("profile.history.until", { date: fmtDate(addDays(c.from, -1), "short"), what: hit.map((x) => x.label).join(", "), from: fmtDate(c.from, "short") });
    }
    return "";
  };

  // ------------------------------------------------------------------ pace history (QoL-16)
  /** A history write (add, edit, delete a change): one PUT in the save chain; the caller shows a refusal. */
  const saveHistory = (mutate, query) => {
    const run = chain.then(async () => {
      const next = clone(saved || state.ws.profile || {});
      mutate(next);
      saved = await api.put("/api/profile", next, { expectIssues: true, query });
      return saved;
    });
    chain = run.catch(() => {});
    return run;
  };
  const impactOf = async (profile) => {
    try { return await api.post("/api/impact", { kind: "profile", after: profile }, { expectIssues: true }); } catch (e) { e.handled = true; return null; }
  };
  /** The impact line of a dated change: "Affects 23 sessions from Jan 5 to Mar 1." (+ how many are on Garmin); the
   *  dates carry their year when it isn't this year. Editing a change, the line is what the edit changes (D-W284). */
  const changeImpactText = (imp, editing, tab) => {
    if (!imp) return "";
    if (!imp.future_days) return t(editing ? "profile.history.impact_unchanged" : tab.words.impactNone);
    const year = String(new Date().getFullYear());
    const day = (iso) => fmtDate(iso, String(iso).startsWith(year) ? "short" : "long");
    const line = t(editing ? "profile.history.impact_edit" : "profile.history.impact", { count: imp.future_days, from: day(imp.first_date), to: day(imp.last_date) });
    return imp.on_garmin ? `${line} ${t("profile.history.impact_garmin", { on_garmin: imp.on_garmin })}` : line;
  };

  /** The dated changes of one tab (pace-history.js): planned (add, edit, delete) and past (delete). */
  const historySection = (p, tab) => {
    const planned = pendingChanges(p).filter((c) => hasValues(c, tab));
    const past = pastChanges(p).filter((c) => hasValues(c, tab));
    const ro = !!state.readOnly;
    const row = (c, isPast) => h("li", { class: "history-row", dataset: { change: c.from, applied: isPast ? "1" : null } },
      h("span", { class: "history-text" },
        h("b", null, t("profile.history.from", { date: fmtDate(c.from) })),
        changeParts(p, c, !isPast).filter((x) => x.tab === tab.key).map((x) => [" · ", h("span", { class: "nowrap", dataset: { part: x.part } }, partText(x))]),
        c.note ? [" · ", h("i", { class: "history-note" }, c.note)] : null),
      h("span", { class: "history-actions row tight" },
        isPast ? null : h("button", { type: "button", class: "btn small", dataset: { action: "edit-change" }, disabled: ro, onclick: () => openChangeDialog(tab, c) }, t("common.edit")),
        h("button", { type: "button", class: "btn small danger", dataset: { action: "delete-change" }, disabled: ro, onclick: () => deleteChange(tab, c) }, t("common.delete"))));
    return h("div", { class: "pace-history", dataset: { role: "pace-history", field: "history" } },
      h("h3", null, t(tab.words.title)),
      h("p", { class: "small muted" }, t(tab.words.help)),
      planned.length ? h("ul", { class: "history-list", dataset: { role: "planned-changes" } }, planned.map((c) => row(c, false)))
        : h("p", { class: "small muted", dataset: { role: "no-changes" } }, t(tab.words.none)),
      h("div", { class: "row" }, h("button", { type: "button", class: "btn small", dataset: { action: "add-change" }, disabled: ro, onclick: () => openChangeDialog(tab, null) }, t(tab.words.add))),
      past.length ? h("details", { class: "history-past", dataset: { role: "past-changes" } },
        h("summary", null, t("profile.history.past", { count: past.length })),
        h("ul", { class: "history-list" }, past.map((c) => row(c, true)))) : null,
      h("div", { class: "field-issues" }));
  };

  /** The change dialog (add or edit a planned change) with one tab's fields. `preset` (the pace methods' "Apply from a
   *  date"): {from, values: {path: value}, sources} to start from. A date that already has a planned change merges into
   *  it (one change per date); other tabs' values of a change stay on their date. */
  const openChangeDialog = async (tab, existing, preset = null) => {
    const today = isoDate(new Date());
    const editing = existing ? existing.from : null;
    const start = existing ? clone(existing) : { from: today };
    if (preset) {
      start.from = preset.from || start.from;
      for (const [path, v] of Object.entries(preset.values || {})) setPath(start, path, v);
      start.sources = { ...(start.sources || {}), ...(preset.sources || {}) };
    }
    const cur = () => clone(saved || state.ws.profile || {});
    const impactBox = h("p", { class: "small callout", dataset: { role: "change-impact" }, "aria-live": "polite" }, "…");
    const msg = h("div", { dataset: { role: "change-msg" } });
    const mergeNote = h("p", { class: "small muted", dataset: { role: "change-merge" }, hidden: true }, t("profile.history.merge"));
    const alsoNote = h("div", { class: "small muted", dataset: { role: "change-also" } });
    const refresh = debounce(() => refreshImpact(), 250);
    const fromIn = textInput({ type: "date", value: start.from, ariaKey: "profile.history.date", onChange: () => { placeholders(); refresh(); }, onInput: () => { placeholders(); refresh(); } });
    fromIn.input.min = today;
    const groups = tab.groups(state.ws.profile || {}, start);
    const fields = groups.flatMap((g) => g.fields);
    const ctl = new Map();
    const shown = groups.map((g) => [h("h3", null, t(g.titleKey)), formGrid(3, g.fields.map((f) => {
      const c = f.control(getPath(start, f.path) ?? null, { onInput: refresh, onChange: refresh });
      ctl.set(f.path, c);
      return field({ label: f.label, path: `history.${f.path}`, control: c });
    }))]);
    const noteIn = textInput({ value: start.note || "", ariaKey: "profile.history.note", maxlength: 200 });
    const placeholders = () => {
      const on = valuesOn(cur(), fromIn.get() || today, editing);
      for (const f of fields) {
        const v = getPath(on, f.path);
        ctl.get(f.path).input.placeholder = isNum(v) && v !== "" ? String(f.fmt(v)) : (f.unset && f.unset(on)) || t("common.optional");
      }
      const d = fromIn.get();
      const at = d ? pendingChanges(cur()).find((c) => c.from === d) : null;
      mergeNote.hidden = !(at && d !== editing && hasValues(at, tab));
      render(alsoNote, at ? alsoLines(at, tab, fmtDate(d, "short")).map((line) => h("p", null, line)) : null);
    };
    /** The change typed in the dialog: {change} or {error, at (the control it is about)}. */
    const typed = () => {
      const from = fromIn.get();
      if (!from) return { error: t("profile.history.need_date"), at: fromIn };
      if (from < today) return { error: t("profile.history.past_date"), at: fromIn };
      const c = { from };
      for (const f of fields) {
        const v = ctl.get(f.path).get();
        if (v === undefined) return { error: t(f.invalid), at: ctl.get(f.path) };
        if (isNum(v) && v !== "") setPath(c, f.path, v);
      }
      // a value still as the method gave it keeps its source (D-W167); a retyped one is typed
      const sources = {};
      for (const [path, src] of Object.entries(start.sources || {})) {
        const now = getPath(c, path);
        if (now !== undefined && String(now) === String(getPath(start, path))) sources[path] = src;
      }
      for (const f of fields) {                              // one worked out in this dialog (a test) says so
        const src = ctl.get(f.path).source && ctl.get(f.path).source();
        if (src && getPath(c, f.path) !== undefined) sources[f.path] = src;
      }
      if (Object.keys(sources).length) c.sources = sources;
      const note = (noteIn.get() || "").trim();
      if (note) c.note = note;
      if (!hasValues(c, tab)) return { error: t(tab.words.empty) };
      return { change: c };
    };
    /** The profile's history with the typed change in (merged into a planned change on the same date). */
    const withChange = (p, c) => {
      const old = editing ? (p.history || []).find((x) => x.from === editing && !x.applied) : null;
      const others = (p.history || []).filter((x) => x !== old);
      let mine = c;
      const rest = old ? withoutTab(old, tab) : null;            // the other tabs' values of the change being edited
      if (rest && hasAnyValue(rest)) {
        if (c.from === editing) {
          mine = mergeValues(clone(rest), c);
          if (!c.note) delete mine.note;
        } else {
          others.push(rest);                                     // moved to another date: theirs stay where they were,
          if (c.note === old.note) { mine = { ...c }; delete mine.note; }          // and so does the note they shared
        }
      }
      const same = others.find((x) => x.from === mine.from && !x.applied);
      const merged = same ? mergeValues(clone(same), mine) : mine;
      return [...others.filter((x) => x !== same), merged].sort((a, b) => (a.from < b.from ? -1 : a.from > b.from ? 1 : 0));
    };
    const refreshImpact = async () => {
      const got = typed();
      if (got.error) { render(impactBox, got.error); return; }
      const next = cur();
      next.history = withChange(next, got.change);
      const imp = await impactOf(next);
      render(impactBox, changeImpactText(imp, !!editing, tab));
    };
    let busy = false;                                             // one save at a time
    const save = async (btn) => {
      if (busy) return;
      render(msg);
      const got = typed();
      if (got.error) {
        render(msg, h("p", { class: "callout warn" }, got.error));
        if (got.at) { got.at.valid(); got.at.focus(); }
        return;
      }
      busy = true;
      btn.disabled = true;
      try {
        await saveHistory((p) => { p.history = withChange(p, got.change); });
        dlg.close(true);
        toast(t(tab.words.saved, { date: fmtDate(got.change.from) }), { kind: "ok" });
      } catch (e) {
        btn.disabled = false;
        if (e.kind === "invalid") { e.handled = true; render(msg, h("p", { class: "callout danger" }, e.error)); } else throw e;
      } finally { busy = false; }
    };
    const body = h("div", { class: "change-form", dataset: { role: "change-form" } },
      field({ labelKey: "profile.history.date", path: "history.from", helpKey: "profile.history.date_help", control: fromIn }),
      mergeNote, alsoNote,
      shown,
      field({ labelKey: "profile.history.note", path: "history.note", control: noteIn }),
      impactBox, msg);
    const dlg = openDialog({
      titleKey: existing ? tab.words.dialogEdit : tab.words.dialogAdd, body,
      actions: [{ labelKey: "common.cancel", value: null }],
      onOpen: (d) => {
        d.classList.add("change-dialog");
        d.querySelector("footer").append(h("button", { type: "button", class: "btn primary", dataset: { action: "save-change" }, onclick: (ev) => save(ev.currentTarget) }, t("common.save")));
      },
    });
    placeholders();
    refreshImpact();
    return dlg;
  };

  /** Delete a tab's part of a change: the whole change when nothing else is in it. */
  const deleteChange = async (tab, c) => {
    const date = fmtDate(c.from);
    const rest = withoutTab(c, tab);
    const without = (list) => (hasAnyValue(rest) ? (list || []).map((x) => (x.from === c.from ? rest : x)) : (list || []).filter((x) => x.from !== c.from));
    let message;
    if (c.applied) message = t("profile.history.delete_past", { date });
    else {
      const next = clone(saved || state.ws.profile || {});
      next.history = without(next.history);
      const imp = await impactOf(next);
      message = imp && imp.future_days ? t("profile.history.delete_impact", { count: imp.future_days, date }) : t("profile.history.delete_none", { date });
    }
    message = [message, ...alsoLines(c, tab, fmtDate(c.from, "short"))].join(" ");
    if (!await confirmDialog({ titleKey: tab.words.deleteTitle, message, confirmKey: "common.delete", danger: true })) return;
    try {
      await saveHistory((p) => { p.history = without(p.history); });
      toast(t(tab.words.deleted, { date }), { kind: "ok" });
    } catch (e) {
      if (e.kind === "invalid") { e.handled = true; toast(e.error, { kind: "error" }); } else throw e;
    }
  };

  const redrawForm = redrawer(form, () => drawForm(), () => saving > 0);
  let raceAdd = null;                      // the boxes of the race being added: the same ones after a redraw
  const newRace = () => ({ dist: raceDistanceInput({ ariaKey: "profile.races.distance" }), time: paceInput({ hours: true, ariaKey: "profile.races.time" }),
    date: textInput({ type: "date", ariaKey: "profile.races.date" }), imperial: isImperial() });
  const hrField = (key, path, labelKey, ph) => field({
    labelKey, path, control: hrInput({ value: ((state.ws.profile || {}).hr || {})[key], placeholderKey: ph, onChange: (v) => saveProfile((p) => { p.hr[key] = v; dropSource(p, `hr.${key}`); }).then((ok) => { if (!ok) redrawForm(); }) }),
  });

  const drawForm = () => {
    rowSig = null;
    const p = state.ws.profile || {};
    const sp = profileSport();
    const mine = sp.of(p);
    const paces = mine.paces || {};
    const order = paceOrder();                     // every pace of the sport (an empty one is optional), then any other key
    const keys = [...order, ...Object.keys(paces).filter((k) => !order.includes(k))];
    const races = mine.race_results || [];
    if (!raceAdd || raceAdd.imperial !== isImperial()) raceAdd = newRace();
    const { dist: addDist, time: addTime, date: addDate } = raceAdd;
    const addRace = async () => {
      const d = addDist.get(); const tm = addTime.get();
      if (!d || !tm) { toast(t("profile.races.need_both"), { kind: "warn" }); return; }
      if (await saveProfile((x) => { sp.of(x).race_results = [...(sp.of(x).race_results || []), { distance_km: d, time: tm, date: addDate.get() || null }]; })) raceAdd = null;
    };
    // a row's race is found by what it holds: one before it may be gone by the time a click or an edit is saved
    const raceCtl = (r) => {
      let race = r;
      const find = (x) => (sp.of(x).race_results || []).findIndex((y) => same(y, race));
      const edit = async (key, v) => {
        let at = -1;
        const ok = await saveRow((x) => { at = find(x); if (at >= 0) sp.of(x).race_results[at][key] = v; });
        if (ok && at >= 0) race = clone(sp.of(saved || state.ws.profile).race_results[at]);
      };
      return {
        remove: once(() => saveProfile((x) => { const at = find(x); if (at >= 0) sp.of(x).race_results.splice(at, 1); })),
        d: raceDistanceInput({ value: r.distance_km, ariaKey: "profile.races.distance", onChange: (v) => { if (typeof v === "number") edit("distance_km", v); } }),
        tm: paceInput({ hours: true, value: r.time, ariaKey: "profile.races.time", allowEmpty: false, onChange: (v) => edit("time", v) }),
        dt: textInput({ type: "date", value: r.date || "", ariaKey: "profile.races.date", onChange: (v) => edit("date", v) }),
      };
    };
    const now = currentTab();
    const running = enabledSports().includes(sp.key);              // the paces, race results and tools are its sport's
    const heart = !now || now === "general" ? [
      h("h3", null, t("profile.hr.title")),
      formGrid(3, hrField("max", "hr.max", "profile.hr.max"), hrField("rest", "hr.rest", "profile.hr.rest"), hrField("lthr", "hr.lthr", "profile.hr.lthr", "common.optional")),
      running ? h("div", { class: "row" }, h("button", { type: "button", class: "btn small", dataset: { action: "max-hr-seen" }, onclick: () => maxHrLog({ sport: sp.key }) }, t("tools.maxhr.button"))) : null,
    ] : [];
    const own = !running || (now && now !== sp.key) ? [] : [
      h("h3", null, t("profile.paces.title")),
      formGrid(3, keys.map((k) => field({
        label: paceLabel(k), path: sp.path(`paces.${k}`),
        control: paceInput({ value: paces[k], perDistance: true, placeholderKey: k in paces ? undefined : "common.optional", onChange: (v) => saveProfile((x) => { if (v) sp.of(x).paces[k] = v; else delete sp.of(x).paces[k]; dropSource(x, sp.path(`paces.${k}`)); }) }),
      }))),
      h("div", { class: "row" }, h("button", { type: "button", class: "btn small", dataset: { action: "compare-paces" }, onclick: () => compare() }, t("profile.methods.button"))),
      historySection(p, datedTab(sp.key)),
      field({
        labelKey: "zones.mode.default", path: sp.path("zone_mode"), helpKey: "zones.mode.default_help",
        control: segmented({ ariaKey: "zones.mode.default", value: mine.zone_mode || sp.zoneMode, options: sp.zoneModes.map((m) => ({ value: m, label: enumLabel("zone_mode", m) })), onChange: (v) => saveProfile((x) => { sp.of(x).zone_mode = v; }) }),
      }),
      h("h3", null, t("profile.races.title")),
      races.length
        ? h("div", { class: "scroll-x" }, h("table", { class: "small", dataset: { field: sp.path("race_results") } },
          h("thead", null, h("tr", null, h("th", null, t("profile.races.distance")), h("th", null, t("profile.races.time")), h("th", null, t("profile.races.date")), h("th", null))),
          h("tbody", null, races.map((r, i) => {
            const c = raceCtl(r);
            return h("tr", { dataset: { field: sp.path(`race_results.${i}`), race: String(i) } }, h("td", null, c.d.el), h("td", null, c.tm.el), h("td", null, c.dt.el),
              h("td", null, h("button", { type: "button", class: "btn small danger", dataset: { action: "delete-race" }, "aria-label": t("profile.races.remove"), onclick: c.remove }, "×"), h("div", { class: "field-issues" })));
          }))))
        : h("p", { class: "small muted" }, t("profile.races.none")),
      h("div", { class: "row race-add", dataset: { role: "add-race" } }, addDist.el, addTime.el, addDate.el,
        h("button", { type: "button", class: "btn small", dataset: { action: "add-race" }, onclick: once(addRace) }, t("profile.races.add"))),
      h("div", { class: "row" }, h("button", { type: "button", class: "btn small", dataset: { action: "predict-races" }, onclick: () => predictRaces() }, t("tools.predict.button")))];
    render(form, now ? null : [h("h1", null, t("profile.title")), h("p", { class: "small muted" }, t("common.autosave_help"))], heart, own);
    showIssues(form, formIssues(), { summary: true });
  };

  // ------------------------------------------------------------------ pace methods side by side (WP6b, D-W167)
  // One row per pace (and LTHR), one column per method; pick a whole column or single cells, then Apply (one change).
  // Garmin is read only on "Get from Garmin"; its answer is kept for this session (garminEstimates).
  // Tools (docs/planned-vs-done.md#fitness-tools): the two dialogs of views/fitness.js, given what only this view owns
  // (D-W340..D-W352)
  const maxHrLog = (own) => openMaxHr({
    profile: () => clone(saved || state.ws.profile || {}),
    impactOf: (profile) => impactOf(profile),
    ...own,
  });
  const predictRaces = () => openPredict({ compare: (raceResults) => compare(raceResults), sport: profileSport().key });

  const compare = async (raceResults = null) => {
    const cur = clone(state.ws.profile || {});
    const curPaces = profileSport().of(cur).paces || {};
    const sources = cur.sources || {};
    const box = h("div", { dataset: { role: "pace-methods" } });
    const picks = {};                       // row key -> method key ("now" = keep)
    let methods = [];
    const rowsOf = () => [...paceOrder().map((k) => ({ key: k, path: profileSport().path(`paces.${k}`), label: paceLabel(k), now: curPaces[k] || null })),
      { key: "lthr", path: "hr.lthr", label: t("profile.hr.lthr"), now: (cur.hr || {}).lthr ?? null, hr: true }];
    const cellOf = (m, row) => (row.hr ? (isNum((m.hr || {}).lthr) ? { value: m.hr.lthr } : null) : (m.values || {})[row.key] || null);
    const load = async () => {
      try {
        const out = await api.post("/api/profile/pace-methods", raceResults ? { garmin: garminEstimates, race_results: raceResults } : { garmin: garminEstimates }, { expectIssues: true });
        methods = out.methods;
      } catch (e) { if (e.kind === "invalid") { e.handled = true; toast(e.error, { kind: "error" }); } else throw e; }
      draw();
    };
    const readGarmin = async (btn) => {
      btn.disabled = true; btn.textContent = t("profile.methods.reading");
      try { garminEstimates = await api.get("/api/garmin/estimates"); } catch (e) {
        e.handled = true;
        toast(e.error || t("errors.unknown"), { kind: "error" });
        btn.disabled = false; btn.textContent = t("profile.methods.get_garmin");
        return;
      }
      await load();
    };
    const draw = () => {
      const rows = rowsOf();
      const head = h("tr", null, h("th", null, t("profile.estimate.pace")), h("th", null, t("profile.methods.now")),
        methods.map((m) => h("th", { dataset: { method: m.key } },
          h("div", null, t(`profile.methods.${m.key}`)),
          m.date ? h("div", { class: "small muted" }, fmtDate(m.date)) : null,
          m.missing ? null : h("button", { type: "button", class: "btn small", dataset: { action: "use-column", method: m.key },
            onclick: () => { rows.forEach((r) => { if (cellOf(m, r)) picks[r.key] = m.key; }); draw(); } }, t("profile.methods.use_column")))));
      const cell = (row, key, text, note) => {
        const on = (picks[row.key] || "now") === key;
        return h("td", { class: ["pick", on && "picked"], dataset: { row: row.key, method: key } },
          h("button", { type: "button", class: "pick-btn", "aria-pressed": on ? "true" : "false", onclick: () => { picks[row.key] = key; draw(); } },
            h("b", null, text), note ? h("div", { class: "small muted" }, note) : null));
      };
      const src = (row) => sources[row.path];
      const body = rows.map((row) => h("tr", { dataset: { pace: row.key } }, h("th", { scope: "row" }, row.label),
        cell(row, "now", row.now ? (row.hr ? row.now : paceDisplay(row.now)) : "—", src(row) ? `${t(`profile.methods.${src(row).method}`)}${src(row).date ? ` · ${fmtDate(src(row).date)}` : ""}` : t("profile.methods.typed")),
        methods.map((m) => { const c = cellOf(m, row); return c ? cell(row, m.key, row.hr ? String(c.value) : paceDisplay(String(c.value)), c.note) : h("td", { class: "muted" }, "—"); })));
      const g = methods.find((m) => m.key === "garmin");
      const garminBtn = h("button", { type: "button", class: "btn small", dataset: { action: "get-garmin" }, onclick: (ev) => readGarmin(ev.currentTarget) },
        t(garminEstimates ? "profile.methods.refresh_garmin" : "profile.methods.get_garmin"));
      render(box,
        h("p", { class: "row" }, garminBtn, h("span", { class: "small muted" }, t("profile.methods.garmin_help"))),
        h("div", { class: "scroll-x" }, h("table", { class: "small pace-methods" }, h("thead", null, head), h("tbody", null, body))),
        h("ul", { class: "small muted" }, methods.map((m) => h("li", { dataset: { method: m.key } }, h("b", null, t(`profile.methods.${m.key}`)), ": ",
          m.missing || [m.based_on, m.note].filter(Boolean).join(" · ")))),
        garminEstimates && garminEstimates.notes && garminEstimates.notes.length ? h("p", { class: "callout warn small" }, garminEstimates.notes.join(" ")) : null,
        g && garminEstimates && isNum(garminEstimates.lt_speed_raw) ? h("p", { class: "small muted", dataset: { role: "lt-raw" } }, t("profile.methods.lt_raw", { raw: garminEstimates.lt_speed_raw })) : null);
    };
    await load();
    // QoL-16 (D-W284): Apply from today (the values go into the profile, as before) or from a date (a planned change,
    // through the change dialog and its impact line). The estimator itself never writes.
    let applyFrom = "today";
    const today = isoDate(new Date());
    const fromDate = textInput({ type: "date", value: addDays(today, 1), ariaKey: "profile.history.date" });
    fromDate.input.min = today;
    fromDate.el.hidden = true;
    const fromSeg = segmented({
      ariaKey: "profile.history.apply_from", value: applyFrom,
      options: [{ value: "today", label: t("profile.history.apply_today") }, { value: "date", label: t("profile.history.apply_date") }],
      onChange: (v) => { applyFrom = v; fromDate.el.hidden = v !== "date"; },
    });
    const choice = await openDialog({
      titleKey: "profile.methods.dialog", body: box, wide: true,
      actions: [{ labelKey: "common.cancel", value: false }, { labelKey: "profile.methods.apply", value: true, kind: "primary" }],
      onOpen: (d) => d.querySelector("footer").prepend(h("span", { class: "row tight apply-from", dataset: { role: "apply-from" } },
        h("span", { class: "small" }, t("profile.history.apply_from")), fromSeg.el, fromDate.el)),
    });
    if (choice !== true) return;
    const chosen = rowsOf().filter((r) => picks[r.key] && picks[r.key] !== "now");
    if (!chosen.length) return;
    if (applyFrom === "date") {
      const from = fromDate.get() && fromDate.get() >= today ? fromDate.get() : today;
      const preset = { from, values: {}, sources: {} };
      chosen.forEach((r) => {
        const m = methods.find((mm) => mm.key === picks[r.key]);
        preset.values[r.path] = cellOf(m, r).value;
        preset.sources[r.path] = { method: m.key, date: m.date || null };
      });
      const there = pendingChanges(saved || state.ws.profile || {}).find((c) => c.from === from) || null;
      await openChangeDialog(datedTab(profileSport().key), there, preset);
      return;
    }
    await saveProfile((x) => {
      x.sources = x.sources || {};
      chosen.forEach((r) => {
        const m = methods.find((mm) => mm.key === picks[r.key]);
        const c = cellOf(m, r);
        if (r.hr) x.hr.lthr = c.value; else profileSport().of(x).paces[r.key] = c.value;
        x.sources[r.path] = { method: m.key, date: m.date || null };
      });
    });
    redrawForm();
  };

  // ------------------------------------------------------------------ zones table
  const used = (wu) => !!wu && ((wu.workouts || []).length || (wu.plans || []).length || (wu.sets || []).length || (wu.types || []).length || wu.calendar_future);

  const drawZones = async () => {
    try { rows = await zoneRows(); } catch (e) { e.handled = true; rows = []; }
    const dupes = findDuplicates(rows);
    const nameOf = (key) => { const r = rows.find((x) => x.zone.key === key); return (r && (r.zone.name || r.zone.key)) || key; };
    const of = zoneSport();
    const mine = of ? rows.filter((r) => sportOf(r.zone) === of) : rows;
    const shown = filterRows(mine, zoneShow, dupes);
    // the columns are the definitions the sport on screen has (running: HR, pace, and the assumed pace)
    const ui = sportUI(of || enabledSports()[0]);
    const defs = ui.info.zone_modes.length ? ui.info.zone_modes : ["hr", "pace"];
    const short = defs.includes("power");                     // "W", "bpm" or "none", the reason on hover
    const brief = short || defs.includes("css");              // what is sent alone, the reason on hover
    const kind = short ? "_power" : brief ? "_css" : "";      // which of the help texts
    const defCell = {
      hr: (r) => (r.zone.hr ? [hrDefText(r.zone.hr), h("div", { class: "muted" }, resolvedText(r.hr))] : "—"),
      pace: (r) => (r.zone.pace ? [paceDefText(r.zone.pace), h("div", { class: "muted" }, resolvedText(r.pace))] : "—"),
      power: (r) => (r.zone.power ? [powerDefText(r.zone.power), h("div", { class: "muted" }, powerValueText(r, r.zone.hr ? "zones.value.needs_ftp" : "zones.value.no_ftp"))] : "—"),
      css: (r) => (r.zone.css ? [cssDefText(r.zone.css), h("div", { class: "muted" }, cssValueText(r))] : "—"),
      effort: (r) => (r.zone.effort ? enumLabel("effort", r.zone.effort) : "—"),
    };
    const columns = ["zones.col.name", ...defs.map((d) => `zones.col.${d}`), "zones.col.sent", ...(defs.includes("pace") ? ["zones.col.assumed"] : []), "zones.col.used"];
    const why1 = { pace: () => t("zones.dupe.pace", { s: Math.round(perDist(PACE_TOL_S)) }), hr: () => t("zones.dupe.hr", { bpm: HR_TOL_BPM }),
      power: () => t("zones.dupe.power", { w: POWER_TOL_W }), css: () => t("zones.dupe.css"), effort: () => t("zones.dupe.effort") };
    const show = segmented({
      ariaKey: "zones.show_label", value: zoneShow,
      options: ["all", "unused_first", "unused", "dupes"].map((v) => ({ value: v, label: t(`zones.show.${v}`) })),
      onChange: (v) => { zoneShow = v; drawZones(); },
    });
    show.el.dataset.role = "zone-show";
    const dupeTag = (r) => {
      const d = dupes[r.zone.key];
      if (!d) return null;
      const why = [...new Set(d.flatMap((x) => x.why))].map((k) => why1[k]()).join(", ");
      return h("div", { class: "small", dataset: { role: "dupe" }, title: t("zones.dupe.title", { why }) },
        h("span", { class: "tag dupe" }, t("zones.dupe.tag")), " ",
        d.map((x, i) => [i ? ", " : "", h("a", { href: `#/profile?zone=${encodeURIComponent(x.key)}`, dataset: { dupeOf: x.key } }, nameOf(x.key))]));
    };
    render(zones,
      h("div", { class: "row" }, h("h2", null, t(ui.zones.titleKey)),
        h("button", { type: "button", class: "btn small primary", dataset: { action: "new-zone" }, onclick: () => { location.hash = "#/profile?zone=new"; } }, t("zones.new"))),
      h("p", { class: "small muted" }, t(`zones.order_help${kind}`)),
      h("div", { class: "row zone-show" }, h("span", { class: "small muted" }, t("zones.show_label")), show.el,
        h("span", { class: "small muted", dataset: { role: "zone-count" } }, t("zones.show.count", { shown: shown.length, total: mine.length }))),
      zoneShow === "dupes" ? h("p", { class: "small muted" }, brief ? t(`zones.dupe.help${kind}`, { w: POWER_TOL_W, bpm: HR_TOL_BPM })
        : t("zones.dupe.help", { s: Math.round(perDist(PACE_TOL_S)), bpm: HR_TOL_BPM })) : null,
      shown.length ? null : h("p", { class: "small muted", dataset: { role: "zone-none" } }, t("zones.show.none")),
      h("div", { class: "scroll-x" }, h("table", { class: "small zones-table" },
        h("thead", null, h("tr", null, columns.map((k) => h("th", null, t(k))), h("th", null))),
        h("tbody", null, shown.map((r) => {
          const own = [...issuesFor("zone", r.zone.key), ...(r.issues || [])];
          const unused = isUnused(r.where_used);
          return h("tr", { class: zoneKey === r.zone.key ? "sel" : null, id: `zone-${r.zone.key}`, dataset: { zone: r.zone.key, unused: unused ? "1" : null } },
            h("td", { class: "zone-name" }, h("b", null, r.zone.name || r.zone.key),
              unused ? [" ", h("span", { class: "tag", dataset: { role: "unused" } }, t("zones.unused_tag"))] : null,
              dupeTag(r), own.length ? issueList(own, { compact: true }) : null),
            defs.map((d) => h("td", { dataset: { label: t(`zones.col.${d}`), def: d } }, defCell[d](r))),
            h("td", { dataset: { label: t("zones.col.sent"), sent: (brief ? sentMode(r) : r.sent_mode) || "none" }, title: brief ? sentText(r) : null },
              brief && !short ? resolvedText(r.resolved) : short ? t(`zones.sent_short.${sentMode(r) === "power" || sentMode(r) === "hr" ? r.sent_mode : "none"}`) : sentText(r)),
            defs.includes("pace") ? h("td", { class: "num", dataset: { label: t("zones.col.assumed") } }, (r.resolved && r.resolved.assumed_pace) || "—") : null,
            h("td", { class: "small zone-used", dataset: { label: t("zones.col.used") } }, whereUsedDetails(r.where_used)),
            h("td", { class: "zone-actions" }, h("button", { type: "button", class: "btn small", dataset: { action: "edit-zone" }, onclick: () => { location.hash = `#/profile?zone=${encodeURIComponent(r.zone.key)}`; } }, t("common.edit"))));
        })))));
    if (zoneKey && zoneKey !== "new") {
      const row = zones.querySelector(`[data-zone="${CSS.escape(zoneKey)}"]`);
      if (row && !draft) row.scrollIntoView({ block: "center" });
    }
  };

  // ------------------------------------------------------------------ zone editor
  const storedZone = () => (state.ws.zones || []).find((z) => z.key === zoneKey) || null;
  const watch = storedWatch({ read: storedZone, fields: zoneFields, name: () => draft.name || zoneKey });
  const closeEditor = () => { zoneDirty = false; location.hash = "#/profile"; };   // Cancel means it
  /** The open editor is of a zone on another tab (or the General tab is open): it closes. */
  const editorElsewhere = () => {
    const now = currentTab();
    return !!now && !!draft && draft.sport !== now;
  };

  let zoneMade = null;                                     // a new zone just saved, until the workspace has it
  const drawEditor = async () => {
    if (zoneMade && zoneKey === zoneMade && drawnZone === zoneKey && !storedZone()) return;
    zoneMade = null;
    if (!zoneKey) { draft = null; drawnZone = null; zoneDirty = false; editorBox.hidden = true; render(editorBox); return; }
    const stored = zoneKey === "new" ? null : storedZone();
    const kept = zoneDirty && !!draft && drawnZone === zoneKey;            // deleted elsewhere: what was typed stays
    if (zoneKey !== "new" && !stored && !kept) { editorBox.hidden = true; return; }
    if (drawnZone !== zoneKey) { watch.start(stored); draft = toDraft(stored || { sport: zoneSport() || defaultSport() }); drawnZone = zoneKey; zoneDirty = false; }
    editorBox.hidden = editorElsewhere() || currentTab() === "general";
    const row = rows.find((r) => r.zone.key === zoneKey);
    const strip = h("div", { class: "zone-strip", dataset: { role: "strip" }, "aria-live": "polite" });
    const watts = h("p", { class: "power-watts", dataset: { role: "watts" }, "aria-live": "polite" });
    const sportZones = sportUI(draft.sport).zones;
    // the definitions this zone's sport has, in its order (and any other the zone already holds)
    const modes = sportInfo(draft.sport).zone_modes;
    const order = modes.length ? [...modes] : ["hr", "pace"];
    for (const m of ["hr", "pace", "power", "css", "effort"]) if (draft[m] && !order.includes(m)) order.push(m);
    const lineOf = {
      hr: (r) => (draft.hr ? t("zones.def.hr_line", { def: hrDefText(r.zone.hr), value: resolvedText(r.hr) }) : t("zones.def.hr_absent")),
      pace: (r) => (draft.pace ? t("zones.def.pace_line", { def: paceDefText(r.zone.pace), value: resolvedText(r.pace) }) : t("zones.def.pace_absent")),
      power: (r) => (draft.power ? t("zones.def.power_line", { def: powerDefText(r.zone.power), value: powerValueText(r, "zones.value.needs_ftp") }) : t("zones.def.power_absent")),
      css: (r) => (draft.css ? t("zones.def.pace_line", { def: cssDefText(r.zone.css), value: cssValueText(r) }) : t("zones.def.pace_absent")),
      effort: (r) => (draft.effort ? t("zones.def.effort_line", { word: enumLabel("effort", r.zone.effort) }) : t("zones.def.effort_absent")),
    };
    /** For a sport that may send something else than what the profile asks for, "Profile default" says what goes. */
    const sayFollowed = async (r) => {
      if (!sportZones.mode) return;
      const plain = draft.mode ? await api.post("/api/zones/preview", { ...fromDraft(draft), mode: null }, { expectIssues: true }) : r;
      const sel = editorBox.querySelector("[data-field=mode] select");
      if (sel) sel.options[0].textContent = t("zones.mode.follow_profile", { mode: sentMode(plain) ? enumLabel("zone_mode", plain.sent_mode) : t("zones.mode.no_target") });
    };
    const refreshStrip = debounce(async () => {
      try {
        const r = await api.post("/api/zones/preview", fromDraft(draft), { expectIssues: true });
        render(strip, order.map((m) => h("div", null, lineOf[m](r))), h("div", { class: "small muted" }, sentText(r)));
        watts.textContent = r.power ? `→ ${resolvedText(r.power)}` : powerValueText(r, "zones.value.needs_ftp");
        await sayFollowed(r);
      } catch (e) { if (e.kind === "invalid") { e.handled = true; watts.textContent = ""; render(strip, h("div", { class: "small muted" }, e.error)); } else e.handled = true; }
    }, 200);
    const change = (fn) => (v) => { fn(v); refreshStrip(); };
    const redraw = () => { drawnZone = zoneKey; zoneDirty = true; drawEditor(); };
    stripNow = refreshStrip;

    const rank = (k) => { const i = paceOrder().indexOf(k); return i < 0 ? 99 : i; };
    const paceSport = profileSport();
    const ownPaces = () => paceSport.of(state.ws.profile).paces || {};
    // a zone of a sport without pace zones has no pace definition and no assumed pace (one it already has still shows)
    const pacing = !modes.length || modes.includes("pace") || !!draft.pace;
    const profileKeys = () => Object.keys(ownPaces()).sort((a, b) => rank(a) - rank(b));
    const profileOptions = () => profileKeys().map((k) => ({ value: k, label: paceLabel(k) }));
    /** The centre choices: the profile's paces (and the stored one, even if the profile has lost it), then Custom. */
    const centreOptions = (cur) => {
      const opts = profileOptions();
      if (cur && cur !== CUSTOM && !opts.some((o) => o.value === cur)) opts.push({ value: cur, label: paceLabel(cur) });
      return [...opts, { value: CUSTOM, label: t("zones.centre.custom") }];
    };
    /** Switching to Custom starts from the pace the profile choice gave, so nothing jumps. */
    const centreGuess = (p) => {
      const base = parseStoredPace(ownPaces()[p.src]);
      if (base === null) return "";
      const sec = p.unit === "pct" ? base * (100 + (p.offset || 0)) / 100 : base + (p.offset || 0);
      return isImperial() ? storedPace(sec) : formatMmss(sec);
    };

    // HR definition
    let hrBlock = h("div", { class: "def-empty" }, h("button", { type: "button", class: "btn small", dataset: { action: "add-hr" }, onclick: () => { draft.hr = { ...sportZones.newHr }; redraw(); } }, t("zones.editor.add_hr")));
    if (draft.hr) {
      hrBlock = h("fieldset", { class: "def-box", dataset: { block: "hr" } }, h("legend", null, t("zones.editor.hr_title")),
        formGrid(3,
          field({ labelKey: "zones.editor.basis", path: "hr.basis", control: selectInput({ ariaKey: "zones.editor.basis", value: draft.hr.basis, options: ["max", "hrr", "lthr"].map((b) => ({ value: b, label: t(`zones.basis.${b}`) })), onChange: change((v) => { draft.hr.basis = v; }) }) }),
          field({ labelKey: "zones.editor.low_pct", path: "hr.low_pct", control: pctInput({ value: draft.hr.low, onChange: change((v) => { draft.hr.low = v; }) }) }),
          field({ labelKey: "zones.editor.high_pct", path: "hr.high_pct", control: pctInput({ value: draft.hr.high, allowEmpty: false, onChange: change((v) => { draft.hr.high = v; }) }) })),
        h("div", { class: "def-actions" }, h("button", { type: "button", class: "btn small danger", dataset: { action: "remove-hr" }, onclick: () => { draft.hr = null; if (draft.mode === "hr") draft.mode = null; redraw(); } }, t("zones.editor.remove_definition"))));
    }

    // Pace definition (null for a sport without pace zones)
    let paceBlock = h("div", { class: "def-empty" }, h("button", { type: "button", class: "btn small", dataset: { action: "add-pace" }, onclick: () => {
      const keys = profileKeys();
      const src = keys.includes(paceSport.basePace) ? paceSport.basePace : (keys[0] || CUSTOM);
      draft.pace = { src, unit: "s", offset: 0, custom: "", faster: { v: 5, unit: "s" }, slower: { v: 5, unit: "s" }, linked: true };
      redraw();
    } }, t("zones.editor.add_pace")));
    if (!pacing) paceBlock = null;
    if (draft.pace) {
      const p = draft.pace;
      const srcSel = selectInput({
        ariaKey: "zones.editor.centre", value: p.src, options: centreOptions(p.src),
        onChange: (v) => { if (v === CUSTOM && p.src !== CUSTOM && !p.custom) p.custom = centreGuess(p); p.src = v; redraw(); refreshStrip(); },
      });
      const centreFields = [];
      if (p.src === CUSTOM) {
        // One box: a pace (the sides below apply) or a range, which sets the centre and both sides.
        const customIn = paceInput({
          allowRange: true, value: p.custom, perDistance: true, allowEmpty: false, ariaKey: "zones.centre.custom_pace", placeholder: "4:20 / 4:15–4:25",
          onChange: (v) => {
            if (v && typeof v === "object") {
              // QoL-15: a range typed per mile comes stored per km with tenths: keep them (to 0.1 s)
              const a = parseStoredPace(v.low); const b = parseStoredPace(v.high);
              const mid = isImperial() ? roundTo((a + b) / 2, 1) : Math.round((a + b) / 2);
              p.custom = isImperial() ? storedPace(mid) : formatMmss(mid);
              p.faster = { v: isImperial() ? roundTo(mid - a, 1) : mid - a, unit: "s" }; p.slower = { v: isImperial() ? roundTo(b - mid, 1) : b - mid, unit: "s" };
              p.linked = p.faster.v === p.slower.v; redraw();
            } else p.custom = v || "";
            refreshStrip();
          },
        });
        centreFields.push(field({ labelKey: "zones.centre.custom_pace", path: "pace.centre.pace", control: customIn }));
      } else {
        const offIn = numberInput({ value: p.offset, perDistance: p.unit === "s", ariaKey: "zones.centre.offset", onChange: change((v) => { p.offset = v ?? 0; }) });
        const unitSel = selectInput({
          ariaKey: "zones.editor.tol_unit", value: p.unit, options: [{ value: "s", label: t("zones.unit.s") }, { value: "pct", label: "%" }],
          onChange: (v) => {       // keep the same pace: +13 s on a 4:20 LT becomes +5 % (and back)
            const base = parseStoredPace(ownPaces()[p.src]);
            // without the base pace there is nothing to convert by: start the offset again rather than keep the number
            if (p.offset) p.offset = !base ? 0 : (v === "pct" ? round2(p.offset / base * 100) : Math.round(p.offset * base / 100));
            p.unit = v; redraw(); refreshStrip();
          },
        });
        centreFields.push(field({
          labelKey: "zones.centre.offset", path: p.unit === "pct" ? "pace.centre.pct" : "pace.centre.offset_s",
          control: { el: h("span", { class: "row tight" }, offIn.el, unitSel.el), input: offIn.input, get: offIn.get, set: offIn.set, valid: offIn.valid },
        }));
      }
      const tolFields = (side, path) => {
        const x = p[side];
        const num = numberInput({ min: 0, value: x.v, perDistance: x.unit === "s", ariaKey: `zones.editor.${side}`, onChange: change((v) => { x.v = v; if (p.linked && side === "faster") p.slower = { ...x }; }) });
        const unit = selectInput({ ariaKey: "zones.editor.tol_unit", value: x.unit, options: [{ value: "s", label: t("zones.unit.s") }, { value: "pct", label: "%" }], onChange: change((v) => { x.unit = v; if (isImperial() && isNum(x.v)) x.v = v === "s" ? secPerKmFrom(x.v) : Math.round(perDist(x.v)); if (p.linked && side === "faster") p.slower = { ...x }; if (isImperial()) redraw(); }) });
        return field({ labelKey: `zones.editor.${side}`, path, control: { el: h("span", { class: "row tight" }, num.el, unit.el), input: num.input, get: num.get, set: num.set, valid: num.valid } });
      };
      paceBlock = h("fieldset", { class: "def-box", dataset: { block: "pace" } }, h("legend", null, t("zones.editor.pace_title")),
        formGrid(3, field({ labelKey: "zones.editor.centre", path: p.src === CUSTOM ? "pace.centre" : (p.unit === "pct" && p.offset ? "pace.centre.pct_of" : "pace.centre.from_profile"), control: srcSel }), ...centreFields),
        formGrid(3, tolFields("faster", "pace.faster"), p.linked ? null : tolFields("slower", "pace.slower"),
          h("div", { class: "field" }, checkbox({ labelKey: "zones.editor.link_sides", checked: p.linked, onChange: (v) => { p.linked = v; if (v) p.slower = { ...p.faster }; redraw(); } }).el)),
        h("div", { class: "def-actions" }, h("button", { type: "button", class: "btn small danger", dataset: { action: "remove-pace" }, onclick: () => { draft.pace = null; if (draft.mode === "pace") draft.mode = null; redraw(); } }, t("zones.editor.remove_definition"))));
    }

    // Power definition: a range in % of the FTP, with the watts it gives beside
    let powerBlock = h("div", { class: "def-empty" }, h("button", { type: "button", class: "btn small", dataset: { action: "add-power" }, onclick: () => { draft.power = { ...sportZones.newPower }; redraw(); } }, t("zones.editor.add_power")));
    if (draft.power) {
      const pct = (side, labelKey) => field({ labelKey, path: `power.${side}_pct`, control: pctInput({ value: draft.power[side], min: 1, max: 300, allowEmpty: false, onChange: change((v) => { draft.power[side] = v; }), onInput: change((v) => { if (isNum(v)) draft.power[side] = v; }) }) });
      powerBlock = h("fieldset", { class: "def-box", dataset: { block: "power" } }, h("legend", null, t("zones.editor.power_title")),
        formGrid(3, pct("low", "zones.editor.power_low"), pct("high", "zones.editor.power_high"), h("div", { class: "field" }, watts)),
        h("div", { class: "def-actions" }, h("button", { type: "button", class: "btn small danger", dataset: { action: "remove-power" }, onclick: () => { draft.power = null; if (draft.mode === "power") draft.mode = null; redraw(); } }, t("zones.editor.remove_definition"))));
    }

    // Pace from the CSS: the seconds added to it; and an effort, one of the words the watch knows
    let cssBlock = h("div", { class: "def-empty" }, h("button", { type: "button", class: "btn small", dataset: { action: "add-css" }, onclick: () => { draft.css = { ...sportZones.newCss }; redraw(); } }, t("zones.editor.add_css")));
    if (draft.css) {
      const take = (v) => { if (isNum(v)) draft.css.offset = v; };
      cssBlock = h("fieldset", { class: "def-box", dataset: { block: "css" } }, h("legend", null, t("zones.editor.css_title")),
        formGrid(3, field({ labelKey: "zones.editor.css_offset", path: "css.offset_s", control: numberInput({ value: draft.css.offset, min: -60, max: 60, integer: true, allowEmpty: false, suffixKey: "zones.unit.s", ariaKey: "zones.editor.css_offset", onChange: change(take), onInput: change(take) }) })),
        h("div", { class: "def-actions" }, h("button", { type: "button", class: "btn small danger", dataset: { action: "remove-css" }, onclick: () => { draft.css = null; if (draft.mode === "css") draft.mode = null; redraw(); } }, t("zones.editor.remove_definition"))));
    }
    let effortBlock = h("div", { class: "def-empty" }, h("button", { type: "button", class: "btn small", dataset: { action: "add-effort" }, onclick: () => { draft.effort = sportZones.newEffort; redraw(); } }, t("zones.editor.add_effort")));
    if (draft.effort) {
      effortBlock = h("fieldset", { class: "def-box", dataset: { block: "effort" } }, h("legend", null, t("zones.editor.effort_title")),
        formGrid(3, field({ labelKey: "zones.editor.effort_word", path: "effort", control: selectInput({ ariaKey: "zones.editor.effort_word", value: draft.effort, options: sportZones.efforts.map((w) => ({ value: w, label: enumLabel("effort", w) })), onChange: change((v) => { draft.effort = v; }) }) })),
        h("div", { class: "def-actions" }, h("button", { type: "button", class: "btn small danger", dataset: { action: "remove-effort" }, onclick: () => { draft.effort = null; if (draft.mode === "effort") draft.mode = null; redraw(); } }, t("zones.editor.remove_definition"))));
    }

    // Mode and assumed pace
    const followed = sportZones.mode ? sportZones.mode(state.ws.profile) : paceSport.of(state.ws.profile).zone_mode || paceSport.zoneMode;
    const modeOpts = [{ value: null, label: t("zones.mode.follow_profile", { mode: enumLabel("zone_mode", followed) }) }];
    for (const m of order) if (draft[m]) modeOpts.push({ value: m, label: enumLabel("zone_mode", m) });
    let assumedField = null;
    if (!draft.pace && pacing) {
      // The same choice as the pace centre: a profile pace with an offset (s only: that is all an assumed pace stores),
      // or a custom pace; or none.
      const a = draft.assumed;
      const srcSel = selectInput({
        ariaKey: "zones.editor.assumed_pace", allowEmpty: true, emptyKey: "zones.editor.assumed_none", value: a.src || null, options: centreOptions(a.src),
        onChange: (v) => { a.src = v || ""; redraw(); refreshStrip(); },
      });
      const parts = [srcSel.el];
      if (a.src === CUSTOM) {
        parts.push(paceInput({ value: a.custom, perDistance: true, ariaKey: "zones.centre.custom_pace", onChange: change((v) => { a.custom = v || ""; }) }).el);
      } else if (a.src) {
        parts.push(numberInput({ value: a.offset || 0, perDistance: true, suffixKey: "zones.unit.s", ariaKey: "zones.centre.offset", onChange: change((v) => { a.offset = v ?? 0; }) }).el);
      }
      assumedField = field({ labelKey: "zones.editor.assumed_pace", path: "assumed_pace", helpKey: "zones.editor.assumed_pace_help", control: { el: h("span", { class: "row tight" }, ...parts), input: srcSel.input, get: srcSel.get, set: srcSel.set, valid: srcSel.valid } });
    }

    const nameCtl = textInput({ value: draft.name, ariaKey: "zones.col.name", onInput: (v) => { draft.name = v || ""; } });
    const saveBtn = h("button", { type: "button", class: "btn primary", dataset: { action: "save-zone" }, onclick: () => saveZone() }, t("common.save"));
    const delBtn = stored ? h("button", { type: "button", class: "btn danger", dataset: { action: "delete-zone" }, onclick: () => deleteZone() }, t("common.delete")) : null;
    render(editorBox,
      h("h2", null, zoneKey === "new" ? t("zones.editor.new_title") : t("zones.editor.title_named", { name: (stored || draft).name || zoneKey })),
      watch.el,
      h("div", { class: "form", dataset: { role: "zone-form" } },
        formGrid(2,
          field({ labelKey: "zones.col.name", path: "name", control: nameCtl }),
          field({ labelKey: "zones.mode.zone", path: "mode", control: selectInput({ ariaKey: "zones.mode.zone", value: draft.mode, options: modeOpts, onChange: change((v) => { draft.mode = v; }) }) })),
        h("p", { class: "small muted" }, t(modes.includes("power") ? "zones.editor.either_help" : modes.includes("css") ? "zones.editor.either_help_css" : "zones.editor.one_way_help")),
        order.map((m) => ({ hr: hrBlock, pace: paceBlock, power: powerBlock, css: cssBlock, effort: effortBlock })[m]), assumedField,
        h("h3", null, t("zones.editor.resolves")), strip,
        h("div", { class: "row" }, saveBtn, h("button", { type: "button", class: "btn", dataset: { action: "cancel-zone" }, onclick: closeEditor }, t("common.cancel")), delBtn)));
    if (stored) showIssues(editorBox, [...issuesFor("zone", stored.key), ...((row && row.issues) || [])], { summary: true });
    refreshStrip();
    editorBox.scrollIntoView({ block: "nearest" });
  };

  /** The editor again with the zone as stored, unless something was typed in it meanwhile. */
  const drawEditorAgain = redrawer(editorBox, () => { if (!zoneDirty) { drawnZone = null; drawEditor(); } });
  let zoneBusy = false;                                    // one save at a time
  const saveZone = async () => {
    if (zoneBusy) return;
    // something typed that can't be read never reached the draft: say so instead of saving without it
    if (stopAtRefused(editorBox)) return;
    zoneBusy = true;
    try { await writeZone(); } finally { zoneBusy = false; }
  };
  /** Whether the draft may be written over the stored zone; a change made elsewhere asks. The answer, or null. */
  const mayWrite = async () => {
    const mine = draft;
    const answer = zoneKey === "new" ? "write" : await watch.ask();
    if (draft !== mine) return null;
    if (answer === "theirs") { zoneDirty = false; drawnZone = null; if (storedZone()) await drawEditor(); else closeEditor(); }
    return answer === "write" || answer === "new" ? answer : null;
  };
  const writeZone = async () => {
    let answer = await mayWrite();
    if (!answer) return;
    const body = fromDraft(draft);
    if (!body.name) body.name = draft.name;
    clearIssues(editorBox);
    try {
      let imp = null;
      if (zoneKey !== "new" && answer !== "new") {
        try { imp = await api.post("/api/impact", { kind: "zone", id: zoneKey, after: body }, { expectIssues: true }); } catch (e) { if (e.kind === "invalid") e.handled = true; else throw e; }
      }
      if (answer !== "new") answer = await mayWrite();         // (the impact was asked meanwhile)
      if (!answer) return;
      const typed = zoneTyped;
      const saved = zoneKey === "new" || answer === "new"
        ? await api.post("/api/zones", { ...body, key: "" }, { expectIssues: true })
        : await api.put(`/api/zones/${encodeURIComponent(zoneKey)}`, body, { expectIssues: true });
      const msg = t("zones.editor.saved", { name: saved.zone.name || saved.zone.key });
      toast(imp && imp.future_days ? `${msg} ${t("profile.impact_days", { future: imp.future_days, on_garmin: imp.on_garmin })}` : msg, { kind: "ok" });
      // the editor stays as it is on screen, the box in use too; what was typed meanwhile is a change of the saved zone
      zoneDirty = zoneTyped !== typed;
      draft.key = saved.zone.key;
      if (zoneKey !== saved.zone.key) {
        zoneMade = zoneKey = drawnZone = saved.zone.key;
        location.hash = `#/profile?zone=${encodeURIComponent(saved.zone.key)}`;
      }
      watch.wrote(saved.zone);
      await drawZones();
    } catch (e) {
      if (e.kind === "invalid") { e.handled = true; showIssues(editorBox.querySelector("[data-role=zone-form]") || editorBox, e.issues || [], { summary: true }); if (!(e.issues || []).length) toast(e.error, { kind: "error" }); } else throw e;
    }
  };

  const deleteZone = async () => {
    const row = rows.find((r) => r.zone.key === zoneKey);
    if (!row) return;
    let wu = row.where_used;
    try { wu = await api.get("/api/where-used", { query: { kind: "zone", id: zoneKey } }); } catch (e) { e.handled = true; }
    if (used(wu)) {
      await openDialog({
        titleKey: "zones.delete.blocked_title",
        body: h("div", { dataset: { role: "blocked" } }, h("p", null, t("zones.delete.blocked", { name: row.zone.name || row.zone.key })), h("p", { class: "small" }, whereUsedText(wu))),
        actions: [{ labelKey: "common.close", value: true, kind: "primary" }],
      });
      return;
    }
    if (!await confirmDialog({ titleKey: "zones.delete.title", messageKey: "zones.delete.confirm", params: { name: row.zone.name || row.zone.key }, confirmKey: "common.delete", danger: true })) return;
    try {
      await api.del(`/api/zones/${encodeURIComponent(zoneKey)}`);
      toast(t("zones.deleted", { name: row.zone.name || row.zone.key }), { kind: "ok" });
      closeEditor();
    } catch (e) {
      if (e.kind === "in_use" || e.kind === "conflict") { e.handled = true; toast(t("zones.delete.blocked", { name: row.zone.name || row.zone.key }), { kind: "error" }); } else throw e;
    }
  };

  // ------------------------------------------------------------------ leaving a zone half edited
  const zoneUnsaved = () => zoneDirty && !!draft && !editorBox.hidden;
  let asking = null;                                       // one question, however many navigations ask meanwhile
  /** Asked before another screen, tab or zone takes the place of a zone typed and not saved. */
  const leaveOk = (r) => {
    if (!zoneUnsaved()) return true;
    if (r.view === "profile" && (r.query.zone || null) === zoneKey && (!multiSport() || (tabOfRoute(r) || tab) === draft.sport)) return true;
    if (!asking) {
      asking = confirmDialog({ titleKey: "common.confirm", messageKey: "zones.editor.discard_confirm", confirmKey: "zones.editor.discard" })
        .then((ok) => { asking = null; if (ok) { zoneDirty = false; drawnZone = null; draft = null; } return ok; });
    }
    return asking;
  };
  const onUnload = (ev) => { if (zoneUnsaved()) { ev.preventDefault(); ev.returnValue = ""; } };

  // ------------------------------------------------------------------ start
  choose(route);
  drawHead();
  drawForm();
  drawSports();
  await drawZones();
  await drawEditor();
  const offSaved = on("workspace", () => { saved = null; });       // before the sections' own listeners: they read it
  const panels = mountPanels(sportBox, "profile", {
    profile: () => clone(saved || state.ws.profile || {}),
    save: (mutate, o) => saveProfile(mutate, o),
    history: (key) => historySection(state.ws.profile || {}, datedTab(key)),
    maxHrLog,
  });
  applyTab();
  const focusAsked = (path) => { if (!focusField(form, path)) focusField(sportBox, path); };
  if (route.query.field) focusAsked(route.query.field);
  /** `keep`: the plan was read again; a zone being edited stays as it is on screen. */
  const refresh = async (keep = false) => {
    await drawZones();
    if (keep && zoneDirty && zoneKey && !editorBox.hidden && drawnZone === zoneKey) { watch.show(true); stripNow(); }
    else if (keep && zoneKey && drawnZone === zoneKey) drawEditorAgain();
    else { drawnZone = null; await drawEditor(); }
    applyTab();
  };
  window.addEventListener("beforeunload", onUnload);
  const offs = [
    offSaved,
    on("workspace", () => {
      saved = null;
      panels.refresh();
      const own = rowSig !== null && rowSig === sigOf((state.ws || {}).profile);   // the re-read of a race row's own edit
      drawHead();
      if (!own) redrawForm();
      drawSports();
      applyTab(); refresh(true);
    }),
    on("issues", () => { showIssues(form, formIssues(), { summary: true }); drawZones(); }),
  ];
  return {
    update(r) {
      route = r;
      const next = r.query.zone || null;
      if (zoneMade && next === zoneMade) { choose(r); drawZones().then(applyTab); return; }       // the zone just made: on screen already
      if (next !== zoneKey) { zoneKey = next; drawnZone = null; draft = null; }
      const was = currentTab();
      choose(r);
      const moved = currentTab() !== was;
      if (moved) { drawHead(); drawForm(); drawnZone = null; applyTab(); }
      if (moved) refresh(); else drawZones().then(drawEditor).then(applyTab);      // the same editor keeps what was typed
      if (r.query.field) focusAsked(r.query.field);
    },
    unsaved: zoneUnsaved,
    beforeLeave: leaveOk,
    unmount() { window.removeEventListener("beforeunload", onUnload); offs.forEach((off) => off()); panels.stop(); },
  };
}
