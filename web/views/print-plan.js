// Printable plan (Tier B, QoL-13): a month, a week, an applied plan, a phase or any dates as a clean sheet through the
// browser's own print (no PDF library, nothing leaves the machine). The "Print…" button on the calendar opens a small
// dialog (what to print, A4 or Letter, landscape or portrait, with or without notes and totals); "Print" then builds
// the sheet from the server's own answers (GET /api/calendar?resolved=true and GET /api/weeks, so the names, km and
// weekly totals are the calendar's) in a hidden #print-sheet, sets the page size with an @page rule and calls
// window.print(). The print stylesheet (styles.css, @media print) shows only that sheet, in black on white whatever
// the theme. The weeks are whole Mon-Sun weeks; days outside the chosen dates are greyed (their sessions still show,
// so a week's total matches its row), and the header totals count only the chosen dates. WP17: a session that reads as
// lines (strength) prints them run on; with two or more sports each session has its sport's mark and the totals
// have one line per sport. WP17 M8 (user-guide.md#multisport-and-race-day): a multisport session prints its name, its
// time and a line per leg with the planned transitions between them; a race's legs also print their targets.

import { h, render } from "../components/dom.js";
import { t, language, fmtKm, fmtDate, fmtDuration, parseDate, isoDate } from "../i18n.js";
import * as api from "../api.js";
import { state, typeColor, typeByKey, workoutById, cachedGet, enabledSports, multiSport, sportOf, sportInfo } from "../state.js";
import { openDialog } from "../components/dialog.js";
import { selectInput, segmented, checkbox, textInput } from "../components/inputs.js";
import { field } from "../components/fields.js";
import { shortName, slotTag } from "./day-editor.js";
import { raceDays, planDayMap, raceKindOf, mondayOf } from "./volume-chart.js";
import { sizeText, chipName, totalsInKm, totalsInOwnUnit, ownTotal, timedAlone, timeAndKm, hmmSeconds } from "../sports/index.js";
import { sportMark, sportName, wording, runOn } from "./sports-common.js";
import { grouped, wholeName, aboutText } from "./legs.js";

const PREFS_KEY = "alex.print";
const SHEET_ID = "print-sheet";
const STYLE_ID = "print-page-style";
const addDays = (iso, n) => { const d = parseDate(iso); d.setDate(d.getDate() + n); return isoDate(d); };
const monthRange = (ym) => {
  const [y, m] = ym.split("-").map(Number);
  return { from: isoDate(new Date(y, m - 1, 1)), to: isoDate(new Date(y, m, 0)) };
};

/** Letter where it is the usual paper (US, Canada, Mexico...), else A4. */
const defaultPaper = () => (/-(US|CA|MX|PH|CL|CO|VE)\b/i.test((typeof navigator !== "undefined" && navigator.language) || "") ? "letter" : "a4");

function loadPrefs() {
  const fallback = { paper: defaultPaper(), orientation: "landscape", notes: true, totals: true };
  try {
    const saved = JSON.parse(localStorage.getItem(PREFS_KEY) || "{}");
    return { ...fallback, ...Object.fromEntries(Object.entries(saved).filter(([k]) => k in fallback)) };
  } catch (e) { return fallback; }
}
function savePrefs(p) { try { localStorage.setItem(PREFS_KEY, JSON.stringify(p)); } catch (e) { /* not remembered */ } }

/** A session's km as the calendar shows it: a frozen session keeps its snapshot's. */
function entryKm(e) {
  const s = e.frozen && e.frozen_snapshot;
  return s && s.km !== null && s.km !== undefined ? s.km : e.km;
}

/** A sport's size over a week: its distance (in its own unit when it has one), or its time. */
const sportSize = (x) => (totalsInKm(sportInfo(x.sport)) ? fmtKm(x.km, 0) : ownTotal(x.total) || fmtDuration(x.time_sec));
/** Whether totals are told sport by sport: two or more, or one whose total isn't the km. */
const bySport = () => multiSport() || timedAlone();

/** With several sports, a week's totals: one line per sport with sessions that week, then the time of all of them. */
function weekTotals(wk) {
  const rows = (wk.sports || []).filter((x) => enabledSports().includes(x.sport) && x.workouts);
  const seconds = rows.reduce((n, x) => n + x.time_sec, 0);
  return [rows.map((x) => h("span", { class: "ps-wsport", dataset: { multisport: "", sport: x.sport } }, sportMark(x.sport), " ",
    h("b", null, sportSize(x)), ` · ${t("calendar.week.count", { count: x.workouts })}`)),
  rows.length > 1 && seconds ? h("span", { class: "ps-wsmall" }, t("calendar.week.total_time", { time: fmtDuration(seconds) })) : null];
}

/** A sport's distance in its own unit over the chosen dates: only the weeks have it, so null (its time is given) unless
 *  all its sessions of those weeks are inside the dates. */
function ownDistance(sport, own, weeks) {
  if (!totalsInOwnUnit(sportInfo(sport))) return null;
  const totals = weeks.flatMap((w) => w.sports || []).filter((x) => x.sport === sport && x.workouts);
  if (!totals.length || !totals.every((x) => ownTotal(x.total)) || totals.reduce((n, x) => n + x.workouts, 0) !== own.length) return null;
  return `${Math.round(totals.reduce((n, x) => n + x.total.value, 0))} ${totals[0].total.unit}`;
}

/** With several sports, the header's totals of the chosen dates: "Run: 35 km, 3 sessions · Strength: 50 min, 2 sessions". */
function rangeTotals(rows, weeks) {
  return enabledSports().map((k) => {
    const own = rows.filter((r) => sportOf(r) === k);
    if (!own.length) return null;
    // a time-sized sport: the times of the sessions that have one, and the km of the others (only the server estimates)
    const timeOf = (r) => r.duration_s || hmmSeconds(r.duration);
    const size = totalsInKm(sportInfo(k)) ? fmtKm(own.reduce((n, r) => n + (entryKm(r) || 0), 0), 0)
      : ownDistance(k, own, weeks) || timeAndKm(own.reduce((n, r) => n + timeOf(r), 0), own.reduce((n, r) => n + (timeOf(r) ? 0 : entryKm(r) || 0), 0));
    return `${sportName(k)}: ${size}, ${t("calendar.week.sessions", { count: own.length })}`;
  }).filter(Boolean).join(" · ");
}

// ----------------------------------------------------------------------------- the sheet
const weekdayNames = () => {
  const f = new Intl.DateTimeFormat(language(), { weekday: "short" });
  return Array.from({ length: 7 }, (_, i) => f.format(parseDate(addDays("2026-11-02", i))));      // a Monday
};

/**
 * The printable sheet for the dates from..to (ISO, inclusive). `rows` are the sessions (resolved) and `weeks` the
 * week summaries of those whole weeks. Pure DOM building: it reads the workspace only for type names and races.
 * o: {title, subtitle, notes, totals, paper, orientation, instances, targets (session id -> the text of a race leg's)}
 */
export function buildSheet(from, to, rows, weeks, o) {
  const first = mondayOf(from);
  const last = addDays(mondayOf(to), 6);
  const byWeek = new Map(weeks.map((w) => [w.week_start, w]));
  const byDate = new Map();
  for (const r of rows) {
    if (r.date < first || r.date > last) continue;
    if (!byDate.has(r.date)) byDate.set(r.date, []);
    byDate.get(r.date).push(r);
  }
  const races = raceDays(state.ws || {}, o.instances || []);
  const planDays = planDayMap(state.ws || {});
  const inRange = rows.filter((r) => r.date >= from && r.date <= to);
  const km = inRange.reduce((s, r) => s + (entryKm(r) || 0), 0);
  const used = [...new Set(inRange.map((r) => r.type))].filter(Boolean);
  const monthShort = new Intl.DateTimeFormat(language(), { month: "short" });
  const targets = o.targets || new Map();

  const notesOf = (r) => (o.notes ? [r.note ? h("span", { class: "ps-note" }, r.note) : null, r.strength ? h("span", { class: "ps-note" }, `${t("print.strength")}: ${r.strength}`) : null] : []);
  const nameOf = (r) => { const w = workoutById(r.workout); return chipName(shortName(r.name), r) || (w ? w.name : r.workout); };
  /** A multisport session: the whole, then each leg with its expected time, and the transition after it. */
  const multiItem = (legs) => {
    const whole = legs[0].multi || {};
    const slot = slotTag(legs[0].slot);
    const isRace = legs.some((r) => !!raceKindOf(r, planDays));
    return h("li", { class: ["ps-session", "ps-multi", isRace && "race"], style: { "--c": typeColor(legs[0].type) }, dataset: { entry: legs[0].id, multisport: "" } },
      h("span", { class: "ps-name" }, slot ? `${slot} ` : "", wholeName(legs)), " ", h("span", { class: "ps-km" }, aboutText(whole.seconds)),
      h("ul", { class: "ps-legs" }, legs.map((r, i) => {
        const mark = sportMark(r.sport);
        const lines = r.lines && r.lines.length ? runOn(r.lines) : targets.get(r.id);
        const gap = r.multi && r.multi.gap;
        return [h("li", { class: "ps-leg", style: { "--c": typeColor(r.type) }, dataset: { entry: r.id } },
          mark, mark ? " " : null, h("span", { class: "ps-name" }, nameOf(r)), " ", h("span", { class: "ps-km" }, sizeText(r, 1, entryKm(r))),
          r.multi && r.multi.time ? ` · ${r.multi.time.replace(/^0:/, "")}` : null,
          lines ? h("div", { class: "ps-lines", dataset: { role: "lines" } }, lines) : null, notesOf(r)),
        gap && i < legs.length - 1 ? h("li", { class: "ps-gap" }, t("multisport.print_gap", { n: i + 1, time: gap })) : null];
      })));
  };

  const dayCell = (iso, firstOfSheet) => {
    const d = parseDate(iso);
    const out = iso < from || iso > to;
    const list = (byDate.get(iso) || []).slice().sort((a, b) => ((a.slot || "mm") < (b.slot || "mm") ? -1 : (a.slot || "mm") > (b.slot || "mm") ? 1 : 0));
    const race = races.get(iso);
    return h("td", { class: ["ps-day", out && "out", race && "has-race"], dataset: { date: iso } },
      h("span", { class: "ps-date" }, d.getDate() === 1 || firstOfSheet ? `${monthShort.format(d)} ${d.getDate()}` : String(d.getDate())),
      list.length ? h("ul", { class: "ps-sessions" }, grouped(list, (r) => r.slot || "").map((legs) => {
        if (legs.length > 1) return multiItem(legs);
        const r = legs[0];
        const w = workoutById(r.workout);
        const isRace = !!raceKindOf(r, planDays);
        const slot = slotTag(r.slot);
        const extra = notesOf(r);
        const mark = sportMark(r.sport);
        const lines = r.lines && r.lines.length ? h("div", { class: "ps-lines", dataset: { role: "lines" } }, runOn(r.lines)) : null;
        return h("li", { class: ["ps-session", isRace && "race"], style: { "--c": typeColor(r.type) }, dataset: { entry: r.id } },
          mark, mark ? " " : null, h("span", { class: "ps-name" }, slot ? `${slot} ` : "", chipName(shortName(r.name), r) || (w ? w.name : r.workout)),
          " ", h("span", { class: "ps-km" }, sizeText(r, 1, entryKm(r))), lines, extra);
      })) : null);
  };

  const names = weekdayNames();
  const body = [];
  for (let monday = first; monday <= last; monday = addDays(monday, 7)) {
    const wk = byWeek.get(monday) || { km: 0, time_sec: 0, workouts: 0 };
    const text = wk.label || wk.phase || "";
    body.push(h("tr", { class: "ps-week", dataset: { week: monday } },
      h("th", { scope: "row", class: "ps-weekhead" },
        h("span", { class: "ps-wdate" }, `${fmtDate(monday, "short")} – ${fmtDate(addDays(monday, 6), "short")}`),
        o.totals && bySport() ? weekTotals(wk) : null,
        o.totals && !bySport() ? h("span", { class: "ps-wkm" }, fmtKm(wk.km, 0)) : null,
        o.totals && !bySport() ? h("span", { class: "ps-wsmall" }, t("calendar.week.sessions", { count: wk.workouts || 0 }), wk.time_sec ? ` · ${fmtDuration(wk.time_sec)}` : "") : null,
        text ? h("span", { class: "ps-wlabel" }, text) : null,
        o.notes && wk.note ? h("span", { class: "ps-wnote" }, wk.note) : null),
      Array.from({ length: 7 }, (_, i) => dayCell(addDays(monday, i), monday === first && i === 0))));
  }

  const subtitle = [`${fmtDate(from)} – ${fmtDate(to)}`,
    !o.totals ? null : bySport() ? rangeTotals(inRange, weeks) : `${fmtKm(km, 0)} · ${t("calendar.week.sessions", { count: inRange.length })}`].filter(Boolean).join(" · ");
  return h("div", { id: SHEET_ID, class: "print-sheet", dataset: { paper: o.paper, orientation: o.orientation, from, to }, "aria-hidden": "true" },
    h("header", { class: "ps-head" },
      h("h1", null, o.title),
      h("p", { class: "ps-range" }, o.subtitle ? `${o.subtitle} · ${subtitle}` : subtitle)),
    h("table", { class: "ps-table" },
      h("thead", null, h("tr", null, h("th", { scope: "col", class: "ps-corner" }, t("print.week")), names.map((n) => h("th", { scope: "col" }, n)))),
      h("tbody", null, body)),
    h("footer", { class: "ps-foot" },
      multiSport() ? h("span", { class: "ps-legend", dataset: { multisport: "" } }, enabledSports().map((k) => h("span", null, sportMark(k), " ", sportName(k)))) : null,
      used.length ? h("span", { class: "ps-legend" }, used.map((k) => h("span", null, h("span", { class: "ps-sw", style: { "--c": typeColor(k) } }), (typeByKey(k) || {}).name || k))) : null,
      h("span", { class: "ps-printed" }, t("print.printed", { date: fmtDate(isoDate(new Date())) }))));
}

// ----------------------------------------------------------------------------- printing
export function clearSheet() {
  const old = document.getElementById(SHEET_ID);
  if (old) old.remove();
  const style = document.getElementById(STYLE_ID);
  if (style) style.remove();
  document.body.classList.remove("printing-sheet");
}

/** Put the sheet on the page, set the paper, and open the browser's print dialog. */
export function printSheet(sheet, paper, orientation) {
  clearSheet();
  document.head.appendChild(h("style", { id: STYLE_ID }, `@page { size: ${paper === "letter" ? "letter" : "A4"} ${orientation}; margin: 10mm; }`));
  document.body.appendChild(sheet);
  document.body.classList.add("printing-sheet");
  const done = () => { window.removeEventListener("afterprint", done); clearSheet(); };
  window.addEventListener("afterprint", done);
  window.addEventListener("hashchange", clearSheet, { once: true });
  window.print();
}

/** Fetch the whole weeks of from..to and build the sheet. */
export async function sheetFor(from, to, o) {
  const first = mondayOf(from);
  const last = addDays(mondayOf(to), 6);
  const [rows, weeks, instances] = await Promise.all([
    api.get("/api/calendar", { query: { from: first, to: last, resolved: "true" } }),
    api.get("/api/weeks", { query: { from: first, to: last } }),
    cachedGet("/api/calendar/instances").catch((e) => { e.handled = true; return []; }),
  ]);
  const shown = rows.filter((r) => r.date >= first && r.date <= last);
  return buildSheet(from, to, shown, weeks, { ...o, instances, targets: await raceTargets(shown) });
}

/** The targets of a multisport race's legs (a leg that reads as lines has them already): session id -> the steps' texts,
 *  as the engine writes them. */
async function raceTargets(rows) {
  const races = new Set(rows.filter((r) => r.multi && r.multi.race).map((r) => r.multi.id));
  const out = new Map();
  await Promise.all(rows.filter((r) => r.multi && races.has(r.multi.id) && !r.frozen && !(r.lines && r.lines.length)).map(async (r) => {
    try {
      const res = await api.post("/api/preview/workout", { workout: r.workout, km: r.km, duration: r.duration || undefined, date: r.date,
        overrides: r.overrides || {}, removed: r.removed || [], added: r.added || [], local_blocks: r.local_blocks, halfway: r.halfway }, { expectIssues: true });
      if (res.steps && res.steps.length) out.set(r.id, runOn(res.steps.map((s) => s.text)));
    } catch (e) { e.handled = true; }                      // a leg that can't be built prints without them
  }));
  return out;
}

// ----------------------------------------------------------------------------- the dialog
/**
 * openPrintDialog({getView}) -> Promise. `getView()` answers what the calendar shows now:
 * {from, to, type: "month" | "week"} (ISO dates, inclusive).
 */
export async function openPrintDialog({ getView }) {
  const view = getView();
  const prefs = loadPrefs();
  const [instances, runs] = await Promise.all([
    cachedGet("/api/calendar/instances").catch((e) => { e.handled = true; return []; }),
    api.get("/api/weeks/phases").catch((e) => { e.handled = true; return []; }),
  ]);
  const dateOf = (e) => e.date;
  const planRange = (id) => {
    const ds = (state.ws.calendar || []).filter((e) => e.from_plan && e.from_plan.instance === id).map(dateOf).sort();
    return ds.length ? { from: ds[0], to: ds[ds.length - 1] } : null;
  };
  const live = instances.filter((r) => !r.instance.removed);
  const viewLabel = view.type === "week" ? `${fmtDate(view.from, "short")} – ${fmtDate(view.to, "short")}` : fmtDate(view.from, "month");
  const options = [
    { value: "view", label: t(view.type === "week" ? "print.what.week" : "print.what.month", { range: viewLabel }) },
    { value: "month", label: t("print.what.other_month") },
    ...live.map((r) => {
      const rg = planRange(r.instance.id);
      return { value: `plan:${r.instance.id}`, label: `${r.plan_name}${rg ? ` (${fmtDate(rg.from, "short")} – ${fmtDate(rg.to, "short")})` : ""}`,
        group: t("print.what.plans"), disabled: !rg };
    }),
    ...runs.map((r, i) => ({ value: `phase:${i}`, label: `${r.phase} (${fmtDate(r.from, "short")} – ${fmtDate(r.to, "short")})`, group: t("print.what.phases") })),
    { value: "dates", label: t("print.what.dates") },
  ];
  const what = selectInput({ options, value: "view", ariaKey: "print.what_label", onChange: () => sync() });
  const month = textInput({ type: "month", value: view.from.slice(0, 7), ariaKey: "print.month", onChange: () => sync() });
  const from = textInput({ type: "date", value: view.from, ariaKey: "print.from", onChange: () => sync() });
  const to = textInput({ type: "date", value: view.to, ariaKey: "print.to", onChange: () => sync() });
  const paper = segmented({ options: [{ value: "a4", label: t("print.paper.a4") }, { value: "letter", label: t("print.paper.letter") }], value: prefs.paper, ariaKey: "print.paper_label" });
  const orientation = segmented({ options: [{ value: "landscape", label: t("print.landscape") }, { value: "portrait", label: t("print.portrait") }], value: prefs.orientation, ariaKey: "print.orientation" });
  const notes = checkbox({ labelKey: "print.notes", checked: prefs.notes });
  const totals = checkbox({ labelKey: wording("print.totals"), checked: prefs.totals });
  const monthRow = h("div", { dataset: { role: "month-row" } }, field({ labelKey: "print.month", control: month, path: "month" }));
  const datesRow = h("div", { class: "row", dataset: { role: "dates-row" } },
    field({ labelKey: "print.from", control: from, path: "from" }), field({ labelKey: "print.to", control: to, path: "to" }));
  const summary = h("p", { class: "small muted", dataset: { role: "print-summary" }, role: "status" });

  /** What the dialog would print now: {from, to, title, subtitle} or null. */
  const choice = () => {
    const v = what.get();
    if (v === "view") return { from: view.from, to: view.to, title: view.type === "week" ? t("print.title_week") : fmtDate(view.from, "month") };
    if (v === "month") {
      const ym = month.get();
      if (!/^\d{4}-\d{2}$/.test(ym || "")) return null;
      const rg = monthRange(ym);
      return { ...rg, title: fmtDate(rg.from, "month") };
    }
    if (v === "dates") {
      const a = from.get(), b = to.get();
      if (!a || !b || a > b) return null;
      return { from: a, to: b, title: t("print.title_dates") };
    }
    if (typeof v === "string" && v.startsWith("plan:")) {
      const r = live.find((x) => x.instance.id === v.slice(5));
      const rg = r && planRange(r.instance.id);
      return rg ? { ...rg, title: r.plan_name } : null;
    }
    if (typeof v === "string" && v.startsWith("phase:")) {
      const r = runs[Number(v.slice(6))];
      return r ? { from: r.from, to: r.to, title: r.phase } : null;
    }
    return null;
  };
  let dlgEl = null;
  function sync() {
    monthRow.hidden = what.get() !== "month";
    datesRow.hidden = what.get() !== "dates";
    const c = choice();
    const weeks = c ? Math.round((parseDate(addDays(mondayOf(c.to), 7)) - parseDate(mondayOf(c.from))) / (7 * 86400000)) : 0;
    summary.textContent = c ? t("print.summary", { from: fmtDate(c.from), to: fmtDate(c.to), count: weeks }) : t("print.invalid");
    summary.classList.toggle("warn-text", !c);
    const btn = dlgEl && dlgEl.querySelector('footer [data-action="print"]');
    if (btn) btn.disabled = !c;
  }

  const result = openDialog({
    titleKey: "print.title",
    body: h("div", { class: "print-dialog", dataset: { role: "print-dialog" } },
      h("p", { class: "small muted" }, t("print.help")),
      field({ labelKey: "print.what_label", control: what, path: "what" }), monthRow, datesRow,
      h("div", { class: "row" }, field({ labelKey: "print.paper_label", control: paper, path: "paper" }), field({ labelKey: "print.orientation", control: orientation, path: "orientation" })),
      h("div", { class: "row" }, notes.el, totals.el),
      summary),
    actions: [{ labelKey: "common.cancel", value: null }, { labelKey: "print.go", value: "print", kind: "primary" }],
    onOpen: (d) => { dlgEl = d; sync(); },
  });
  const v = await result;
  if (v !== "print") return false;
  const c = choice();
  if (!c) return false;
  const chosen = { paper: paper.get(), orientation: orientation.get(), notes: notes.get(), totals: totals.get() };
  savePrefs(chosen);
  const sheet = await sheetFor(c.from, c.to, { ...chosen, title: c.title, subtitle: "" });
  printSheet(sheet, chosen.paper, chosen.orientation);
  return true;
}

/**
 * mountPrintButton(box, {getView}) puts the "Print…" button in `box`. `getView()` -> {from, to, type} (the calendar's
 * month or week in view, ISO dates, inclusive).
 */
export function mountPrintButton(box, { getView }) {
  render(box, h("button", { type: "button", class: "btn small", dataset: { action: "print-plan" }, title: t("print.button_hint"), onclick: () => { openPrintDialog({ getView }).catch(() => { /* the shell shows an API error */ }); } }, t("print.button")));
}
