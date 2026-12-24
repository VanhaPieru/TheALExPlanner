// Season volume chart (Tier B, QoL-8), above the calendar: one bar per Mon-Sun week, its height the week's km and its
// segments the km of each workout type (the calendar's type, in the type's own colour), the phase runs shaded behind
// the bars and named under them, race markers (a filled diamond for the final race, an outline for a tune-up or any
// other race) above them. A click on a bar jumps the calendar to that week; the weeks the calendar shows are
// underlined. It draws what GET /api/weeks and GET /api/weeks/phases already answer (no server change), fills the
// weeks with no session with zero, and keeps a text alternative: every bar is a button whose label gives the week's
// numbers, and a collapsed table lists the same rows. The races come from the workspace (the plan day's race flag of
// a session's plan, the plan instances' final race date, or a workout of the "race" type). WP17: with two or more sports
// a switch above the bars picks one of them (its km, a distance in its own unit, or its time) or the time of all sports.

import { h, render, debounce } from "../components/dom.js";
import { t, language, fmtKm, fmtDist, fmtDate, fmtDuration, fmtNumber, parseDate, isoDate } from "../i18n.js";
import { distFromKm } from "../units.js";
import * as api from "../api.js";
import { state, on, typeColor, typeByKey, workoutById, cachedGet, enabledSports, multiSport, sportOf, sportInfo } from "../state.js";
import { totalsInKm, totalsInOwnUnit } from "../sports/index.js";
import { sportSwitch, sportName } from "./sports-common.js";

const DAY = 86400000;
const addDays = (iso, n) => { const d = parseDate(iso); d.setDate(d.getDate() + n); return isoDate(d); };
export const mondayOf = (iso) => { const d = parseDate(iso); d.setDate(d.getDate() - ((d.getDay() + 6) % 7)); return isoDate(d); };
const weeksBetween = (a, b) => Math.round((parseDate(b) - parseDate(a)) / (7 * DAY));
const HIDE_KEY = "alex.volume.hidden";
const STEPS = [5, 10, 20, 25, 50, 100, 200, 250, 500, 1000, 2000, 2500, 5000, 10000];
const HOUR_STEPS = [0.25, 0.5, 1, 2, 4, 5, 10, 20];
const ALL_TIME = "time";                             // the switch's "time, all sports"

const store = {
  get() { try { return localStorage.getItem(HIDE_KEY) === "1"; } catch (e) { return false; } },
  set(v) { try { localStorage.setItem(HIDE_KEY, v ? "1" : "0"); } catch (e) { /* private window: not remembered */ } },
};

/**
 * The races on the calendar: Map date -> {kind: "final" | "tune_up" | "race", name}. A session is a race when its plan
 * day (in the library plan it came from) is marked final or tune-up, or when its workout is of the "race" type; a plan
 * instance's final race date counts too (the final race wins on a day that has several).
 */
export function raceDays(ws, instances = []) {
  const out = new Map();
  const days = planDayMap(ws);
  const put = (date, kind, name) => {
    const prev = out.get(date);
    if (!prev || (kind === "final" && prev.kind !== "final") || (prev.kind === "race" && kind === "tune_up")) out.set(date, { kind, name });
  };
  for (const e of ws.calendar || []) {
    const kind = raceKindOf(e, days);
    if (kind) { const w = workoutById(e.workout); put(e.date, kind, w ? w.name : e.workout); }
  }
  for (const r of instances || []) {
    if (r && r.final_race_date && r.instance && !r.instance.removed) put(r.final_race_date, "final", r.plan_name);
  }
  return out;
}

/** Plan id -> (plan day id -> plan day), to read the race flag of the day a session came from. */
export function planDayMap(ws) {
  return new Map((ws.plans || []).map((p) => [p.id, new Map((p.days || []).map((d) => [d.id, d]))]));
}

/** "final" | "tune_up" | "race" | null for one session: its plan day's flag, else its workout being of the race type. */
export function raceKindOf(e, days) {
  const fp = e.from_plan;
  const day = fp && days.has(fp.plan) ? days.get(fp.plan).get(fp.day) : null;
  if (day && day.race) return day.race;
  const w = workoutById(e.workout);
  return w && w.type === "race" ? "race" : null;
}

/** A nice axis step (5, 10, 20, 25, 50, ...) giving at most five gridlines for a peak week of `max` km. */
export function axisStep(max) {
  return STEPS.find((s) => max / s <= 5) || Math.ceil(max / 5);
}

const monthFmt = (opts) => new Intl.DateTimeFormat(language(), opts);

/** The weeks of the season: every Monday from the first to the last week with a session or a label. */
export function seasonWeeks(rows, runs) {
  if (!rows.length) return [];
  const byWeek = new Map(rows.map((r) => [r.week_start, r]));
  const first = rows.map((r) => r.week_start).sort()[0];
  const last = rows.map((r) => r.week_start).sort().slice(-1)[0];
  const runOf = new Map();
  (runs || []).forEach((span, i) => span.week_starts.forEach((w) => runOf.set(w, { span, index: i })));
  const out = [];
  for (let w = first; w <= last; w = addDays(w, 7)) {
    const r = byWeek.get(w) || {};
    const ph = runOf.get(w);
    out.push({
      week_start: w, km: r.km || 0, time_sec: r.time_sec || 0, workouts: r.workouts || 0, quality: r.quality || 0,
      done_km: r.done_km || 0, extra_km: r.extra_km || 0, done_time_sec: r.done_time_sec || 0, sports: r.sports || [],
      label: r.label || null, phase: r.phase || null, by_type_km: r.by_type_km || {},
      span: ph ? ph.span : null, runIndex: ph ? ph.index : -1,
    });
  }
  return out;
}

const typeOrder = (key) => {
  const i = ((state.ws && state.ws.types) || []).findIndex((x) => x.key === key);
  return i < 0 ? 1e6 : i;
};
const typeName = (key) => (typeByKey(key) || {}).name || key;

const byTypeOrder = (entries) => entries.filter(([, v]) => v > 0).sort((a, b) => typeOrder(a[0]) - typeOrder(b[0]));
const hours = (seconds) => (seconds || 0) / 3600;

/** A value of the chart as text: km, a duration (the value is then in hours), or a sport's own unit ("4800 m"). */
const fmtValue = (unit, v, digits = 0) => (unit === "km" ? fmtKm(v, digits) : unit === "h" ? fmtDuration(Math.round(v * 3600)) : `${Math.round(v)} ${unit}`);

/** The unit of a sport whose totals are a distance of its own, as the weeks' totals name it (metres before there is one);
 *  null for every other choice of the switch. */
export function ownUnit(weeks, mode) {
  if (!mode || mode === ALL_TIME || !totalsInOwnUnit(sportInfo(mode))) return null;
  const row = weeks.flatMap((w) => w.sports).find((x) => x.sport === mode && x.total);
  return row ? row.total.unit : "m";
}

/** What a week shows for the switch's choice ``mode`` (null: the only sport, by km as ever): {unit: "km" | "h" | ``own``,
 *  value, done, sessions, segs: [[type or sport, value]], kind: "type" | "sport"}. ``own``: the choice's ownUnit. */
export function shapeWeek(w, mode, own = null) {
  if (!mode) return { unit: "km", value: w.km, done: w.done_km, sessions: w.workouts, segs: byTypeOrder(Object.entries(w.by_type_km)), kind: "type" };
  const rows = w.sports.filter((x) => enabledSports().includes(x.sport) && (mode === ALL_TIME || x.sport === mode));
  const sum = (key) => rows.reduce((n, x) => n + (x[key] || 0), 0);
  if (own) {
    const total = (key) => rows.reduce((n, x) => n + ((x[key] && x[key].value) || 0), 0);
    return { unit: own, value: total("total"), done: total("done_total"), sessions: sum("workouts"),
      segs: total("total") > 0 ? [[mode, total("total")]] : [], kind: "sport" };
  }
  if (mode !== ALL_TIME && totalsInKm(sportInfo(mode))) {
    const types = Object.entries(w.by_type_km).filter(([k]) => sportOf(typeByKey(k) || {}) === mode);
    return { unit: "km", value: sum("km"), done: sum("done_km"), sessions: sum("workouts"), segs: byTypeOrder(types), kind: "type" };
  }
  return { unit: "h", value: hours(sum("time_sec")), done: hours(sum("done_time_sec")), sessions: sum("workouts"),
    segs: rows.filter((x) => x.time_sec > 0).map((x) => [x.sport, hours(x.time_sec)]), kind: "sport" };
}

/** The week's numbers as one sentence (bar label and tooltip). */
function weekText(w, v, races) {
  const parts = [t("calendar.week.of", { date: fmtDate(w.week_start, "short") }), fmtValue(v.unit, v.value), t("calendar.week.sessions", { count: v.sessions })];
  if (v.done > 0) parts.push(t("calendar.week.done", { km: fmtValue(v.unit, v.done) }));       // QoL-18
  if (w.phase || (w.span && w.span.phase)) parts.push(w.phase || w.span.phase);
  if (w.label && w.label !== w.phase) parts.push(w.label);
  if (v.segs.length) parts.push(v.segs.map(([k, n]) => `${v.kind === "type" ? typeName(k) : sportName(k)} ${fmtValue(v.unit, n)}`).join(", "));
  for (const r of races) parts.push(t(`volume.race_${r.kind}`, { name: r.name, date: fmtDate(r.date, "short") }));
  return parts.join(" · ");
}

/**
 * mountVolumeChart(box, {onSelect(monday)}) -> {setRange(from, to), refresh(), destroy()}.
 * `setRange` takes the calendar's visible dates (end exclusive): the weeks in view are underlined.
 */
export function mountVolumeChart(box, { onSelect } = {}) {
  let weeks = [];
  let races = new Map();
  let range = null;
  let hidden = store.get();
  let seq = 0;
  let destroyed = false;
  const readout = h("p", { class: "vol-readout small muted", dataset: { role: "readout" } });
  const body = h("div", { class: "vol-body" });
  const toggle = h("button", { type: "button", class: "btn small", dataset: { action: "toggle-volume" }, "aria-controls": "volume-body",
    onclick: () => { hidden = !hidden; store.set(hidden); draw(); } });
  body.id = "volume-body";
  const sw = sportSwitch({ screen: "volume", all: false, extra: () => [{ value: ALL_TIME, label: t("volume.time_all") }], onChange: () => draw() });
  /** The choice shown: null (one sport, by km), a sport, or the time of all of them. */
  const mode = () => {
    if (multiSport()) return sw.value();
    const only = enabledSports()[0];
    return only && !totalsInKm(sportInfo(only)) ? only : null;                  // a sport counted in time: by its time
  };
  render(box, h("div", { class: "vol-head" }, h("h2", null, t("volume.title")), sw.el, readout, toggle), body);
  box.classList.add("vol-chart");

  const defaultReadout = () => {
    if (!weeks.length) return t("volume.empty");
    const own = ownUnit(weeks, mode());
    const shaped = weeks.map((w) => ({ week: w, v: shapeWeek(w, mode(), own) }));
    const peak = shaped.reduce((a, x) => (x.v.value > a.v.value ? x : a), shaped[0]);
    const total = shaped.reduce((s, x) => s + x.v.value, 0);
    const unit = peak.v.unit;
    return t("volume.summary", { km: fmtValue(unit, total), count: weeks.length, peak: fmtValue(unit, peak.v.value), date: fmtDate(peak.week.week_start, "short") });
  };
  const setReadout = (text) => { readout.textContent = text || defaultReadout(); };

  const racesOfWeek = (monday) => {
    const end = addDays(monday, 6);
    return [...races].filter(([d]) => d >= monday && d <= end).map(([date, r]) => ({ date, ...r })).sort((a, b) => (a.date < b.date ? -1 : 1));
  };
  const inView = (monday) => !!range && addDays(monday, 6) >= range.from && monday < range.to;

  function markView() {
    body.querySelectorAll(".vol-bar").forEach((b) => {
      const on_ = inView(b.dataset.week);
      b.classList.toggle("in-view", on_);
    });
    body.querySelectorAll("tr[data-week]").forEach((r) => r.classList.toggle("in-view", inView(r.dataset.week)));
  }

  function draw() {
    toggle.textContent = t(hidden ? "volume.show" : "volume.hide");
    toggle.setAttribute("aria-expanded", hidden ? "false" : "true");
    body.hidden = hidden;
    box.classList.toggle("collapsed", hidden);
    sw.refresh();
    sw.el.hidden = sw.el.hidden || hidden;
    setReadout();
    if (hidden) return;
    if (!weeks.length) { render(body, h("p", { class: "small muted vol-empty" }, t("volume.empty"))); return; }
    const n = weeks.length;
    const chosen = mode();
    const own = ownUnit(weeks, chosen);
    const shaped = new Map(weeks.map((w) => [w.week_start, shapeWeek(w, chosen, own)]));
    const unit = shaped.get(weeks[0].week_start).unit;
    const say = (km, time, distance) => t(unit === "km" ? km : unit === "h" ? time : distance, { unit });
    const scale = (x) => (unit === "km" ? distFromKm(x) : x);                  // QoL-15: the axis in the display units
    const peak = Math.max(...[...shaped.values()].map((v) => scale(Math.max(v.value, v.done))), unit === "km" ? 1 : unit === "h" ? 0.5 : 100);   // QoL-18: a done week may be taller than planned
    const step = unit !== "h" ? axisStep(peak) : HOUR_STEPS.find((x) => peak / x <= 5) || Math.ceil(peak / 5);
    const top = Math.ceil(peak / step) * step;
    const lines = [];
    for (let v = 0; v <= top; v += step) lines.push(v);
    const today = mondayOf(isoDate(new Date()));
    const col = (i) => `${i + 1} / span 1`;

    const bars = weeks.map((w, i) => {
      const rs = racesOfWeek(w.week_start);
      const v = shaped.get(w.week_start);
      const text = weekText(w, v, rs);
      return h("button", {
        type: "button", class: ["vol-bar", w.runIndex >= 0 && `ph-${w.runIndex % 2}`, w.week_start === today && "is-today", rs.length && "has-race"],
        style: { gridColumn: col(i), gridRow: "2", "--r": String(scale(v.value) / top) },
        dataset: { week: w.week_start, km: String(Math.round(v.value * 10) / 10) },
        tabindex: i === 0 ? "0" : "-1", title: text,
        "aria-label": w.week_start === today ? `${text} · ${t("volume.this_week")}` : text,
        onclick: () => onSelect && onSelect(w.week_start),
        onmouseenter: () => setReadout(text), onfocus: () => setReadout(text),
        onmouseleave: () => setReadout(), onblur: () => setReadout(),
      }, h("span", { class: "vol-stack" }, v.value > 0 ? v.segs.map(([k, x]) => (v.kind === "type"
        ? h("span", { class: "vol-seg", dataset: { type: k }, style: { background: typeColor(k), flexGrow: String(x) } })
        : h("span", { class: "vol-seg by-sport", dataset: { sport: k }, style: { flexGrow: String(x) } }))) : null),
      // QoL-18: a marker at the km actually run (every run, linked or extra), on the weeks that have activities
      v.done > 0 ? h("span", { class: "vol-done", dataset: { done: String(Math.round(v.done * 10) / 10) }, style: { "--d": String(scale(v.done) / top) }, "aria-hidden": "true" }) : null);
    });
    const raceMarks = weeks.map((w, i) => racesOfWeek(w.week_start).map((r, j) => [r, i, j])).flat().map(([r, i]) => h("span", {
      class: ["vol-race", r.kind === "final" ? "final" : "other"], style: { gridColumn: col(i), gridRow: "1" },
      dataset: { race: r.kind, date: r.date }, title: t(`volume.race_${r.kind}`, { name: r.name, date: fmtDate(r.date, "short") }), "aria-hidden": "true" }));

    // month names under the bars (the year at the first week and at each January)
    const months = [];
    weeks.forEach((w, i) => {
      const d = parseDate(w.week_start);
      const prev = i ? parseDate(weeks[i - 1].week_start) : null;
      if (!prev || prev.getMonth() !== d.getMonth()) months.push({ i, d });
    });
    const monthLabels = months.map((m, k) => {
      const next = k + 1 < months.length ? months[k + 1].i : n;
      const withYear = k === 0 || m.d.getMonth() === 0;
      return h("span", { class: "vol-month", style: { gridColumn: `${m.i + 1} / ${next + 1}`, gridRow: "3" } },
        monthFmt(withYear ? { month: "short", year: "numeric" } : { month: "short" }).format(m.d));
    });
    // phase names (each run spans its weeks)
    const runs = [];
    weeks.forEach((w, i) => {
      if (w.runIndex < 0) return;
      const last = runs[runs.length - 1];
      if (last && last.runIndex === w.runIndex && last.end === i) last.end = i + 1; else runs.push({ runIndex: w.runIndex, span: w.span, start: i, end: i + 1 });
    });
    const phaseLabels = runs.map((r) => h("span", {
      class: ["vol-phase", `ph-${r.runIndex % 2}`], style: { gridColumn: `${r.start + 1} / ${r.end + 1}`, gridRow: "4" },
      dataset: { phase: r.span.phase }, title: [r.span.phase, `${fmtDate(r.span.from, "short")} – ${fmtDate(r.span.to, "short")}`,
        chosen ? null : fmtKm(r.span.km, 0)].filter(Boolean).join(" · "),
    }, r.span.phase));

    const gridLines = h("span", { class: "vol-lines", style: { gridColumn: "1 / -1", gridRow: "2" }, "aria-hidden": "true" },
      lines.map((v) => h("span", { class: ["vol-line", v === 0 && "base"], style: { bottom: `${(v / top) * 100}%` } })));
    const axisText = (v) => (unit !== "h" ? fmtNumber(v, 0) : `${fmtNumber(v, v % 1 ? (v % 0.5 ? 2 : 1) : 0)} h`);
    const axis = h("div", { class: "vol-axis", "aria-hidden": "true" }, lines.map((v) => h("span", { style: { bottom: `${(v / top) * 100}%` } }, axisText(v))));

    const grid = h("div", { class: "vol-grid", style: { gridTemplateColumns: `repeat(${n}, minmax(6px, 1fr))`, minWidth: `${n * 6}px` }, role: "group", "aria-label": say("volume.aria", "volume.aria_time", "volume.aria_own"),
      onkeydown: (ev) => {
        const all = [...grid.querySelectorAll(".vol-bar")];
        const i = all.indexOf(document.activeElement);
        if (i < 0) return;
        const next = { ArrowLeft: i - 1, ArrowRight: i + 1, Home: 0, End: all.length - 1 }[ev.key];
        if (next === undefined) return;
        ev.preventDefault();
        const to = all[Math.max(0, Math.min(all.length - 1, next))];
        all.forEach((b) => { b.tabIndex = b === to ? 0 : -1; });
        to.focus();
      } }, gridLines, raceMarks, bars, monthLabels, phaseLabels);

    const kind = shaped.get(weeks[0].week_start).kind;
    const used = [...new Set([...shaped.values()].flatMap((v) => v.segs.map(([k]) => k)))];
    const usedTypes = kind === "type" ? used.sort((a, b) => typeOrder(a) - typeOrder(b)) : [];
    const usedSports = kind === "sport" ? enabledSports().filter((k) => used.includes(k)) : [];
    const hasRace = races.size > 0;
    const hasDone = [...shaped.values()].some((v) => v.done > 0);
    const amount = (x) => (unit === "km" ? fmtDist(x, 1) : unit === "h" ? fmtDuration(Math.round(x * 3600)) : String(Math.round(x)));
    const table = h("details", { class: "vol-table", dataset: { role: "volume-table" } },
      h("summary", null, say("volume.table", "volume.table_time", "volume.table_own")),
      h("div", { class: "table-wrap" }, h("table", null,
        h("thead", null, h("tr", null, h("th", { scope: "col" }, t("volume.col.week")), h("th", { scope: "col", class: "num" }, say("volume.col.km", "volume.col.time", "volume.col.own")),
          hasDone ? h("th", { scope: "col", class: "num" }, say("volume.col.done", "volume.col.done_time", "volume.col.done_own")) : null,
          h("th", { scope: "col", class: "num" }, t("volume.col.sessions")), h("th", { scope: "col" }, t("volume.col.phase")), h("th", { scope: "col" }, t("volume.col.races")))),
        h("tbody", null, weeks.map((w) => h("tr", { dataset: { week: w.week_start } },
          h("th", { scope: "row" }, h("button", { type: "button", class: "link-btn", onclick: () => onSelect && onSelect(w.week_start) }, fmtDate(w.week_start, "short"))),
          h("td", { class: "num" }, amount(shaped.get(w.week_start).value)),
          hasDone ? h("td", { class: "num", dataset: { col: "done" } }, shaped.get(w.week_start).done > 0 ? amount(shaped.get(w.week_start).done) : "") : null,
          h("td", { class: "num" }, String(shaped.get(w.week_start).sessions)),
          h("td", null, [w.phase || (w.span && w.span.phase), w.label && w.label !== w.phase ? w.label : null].filter(Boolean).join(" · ")),
          h("td", null, racesOfWeek(w.week_start).map((r) => t(`volume.race_${r.kind}`, { name: r.name, date: fmtDate(r.date, "short") })).join("; "))))))));

    render(body,
      h("div", { class: "vol-plot" }, axis, h("div", { class: "vol-scroll" }, grid)),
      h("div", { class: "vol-legend legend small" },
        usedTypes.map((k) => h("span", null, h("span", { class: "swatch", style: { background: typeColor(k) } }), typeName(k))),
        usedSports.map((k) => h("span", null, h("span", { class: "swatch by-sport", dataset: { sport: k } }), sportName(k))),
        hasRace ? h("span", null, h("span", { class: "vol-race final key", "aria-hidden": "true" }), t("volume.legend_final")) : null,
        hasRace ? h("span", null, h("span", { class: "vol-race other key", "aria-hidden": "true" }), t("volume.legend_other")) : null,
        hasDone ? h("span", { dataset: { role: "done-key" } }, h("span", { class: "vol-done key", "aria-hidden": "true" }), say("volume.legend_done", "volume.legend_done_time", "volume.legend_done_own")) : null,
        h("span", { class: "muted" }, say("volume.legend_unit", "volume.legend_time", "volume.legend_own"))),
      table);
    markView();
  }

  async function load() {
    const mine = ++seq;
    try {
      const [rows, runs, inst] = await Promise.all([
        api.get("/api/weeks"),
        api.get("/api/weeks/phases").catch((e) => { e.handled = true; return []; }),
        cachedGet("/api/calendar/instances").catch((e) => { e.handled = true; return []; }),
      ]);
      if (destroyed || mine !== seq) return;
      weeks = seasonWeeks(rows, runs);
      races = raceDays(state.ws || {}, inst);
    } catch (e) {
      e.handled = true;
      if (destroyed || mine !== seq) return;
      weeks = [];
      races = new Map();
    }
    draw();
  }
  const reload = debounce(load, 250);
  const off = on("workspace", reload);
  draw();
  load();

  return {
    setRange(from, to) { range = { from, to }; markView(); },
    refresh: load,
    destroy() { destroyed = true; reload.cancel(); off(); },
  };
}
