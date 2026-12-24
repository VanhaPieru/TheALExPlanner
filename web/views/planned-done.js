// The Done section of the day editor (QoL-18, docs/planned-vs-done.md#screens, #the-record): what the watch recorded
// next to the plan, for one session. Everything is read from the server's record (GET
// /api/calendar/{id}/planned-vs-done: the plan as the watch had it, the linked activity, the steps aligned with the
// laps, the differences) and, for the chart, the series route; the browser computes no pace of a step and no target
// check. It never calls Garmin, but *Fetch details* and *Read activities*, which the person presses. WP17
// (planned-vs-done.md#strength): for a session of a sport without distance the numbers are time, sets and reps, with no
// distance, pace or chart of them. A sport whose targets are never a pace (planned-vs-done.md#bike) shows no pace row,
// lap pace or pace chart, and its power beside the plan's main range. Its steps and laps have their watts when the
// record gives them, and a column without a value isn't shown. A sport's own tables and the line its chart draws in
// place of the pace are in web/sports/ (`done`).
//
// Link, relink, unlink and "not done" are PUT / DELETE /api/calendar/{id}/actual: one undoable change each, allowed on a
// frozen day. Distances and paces show in the display units (QoL-15), the stored numbers are metric.
//
//   const done = doneSection(entry);  parent.append(done.el);  ...  done.destroy();
//   openLinkDialog(entry)             // *Change…*: pick the activity of the session from the cache (+-3 days)

import { h, render } from "../components/dom.js";
import { t, enumLabel, fmtKm, fmtDate, fmtDateTime, fmtPace, paceUnitLabel, isoDate, parseDate } from "../i18n.js";
import * as api from "../api.js";
import { state, on, sportOf, sportInfo, multiSport, enabledSports } from "../state.js";
import { measuresKm, hasPace, totalsInOwnUnit, sportUI } from "../sports/index.js";
import { wording } from "./sports-common.js";
import { openDialog, toast } from "../components/dialog.js";
import { perDist } from "../units.js";
import { doneMark, doneHeadline, MARKS, paceWithUnit, clock, shiftOn, activityTypeName } from "./done.js";
import { readActivities } from "./activities-read.js";

const GARMIN_ACTIVITY = "https://connect.garmin.com/modern/activity/";
const DASH = "—";
const sign = (v) => (v > 0 ? "+" : v < 0 ? "−" : "");
const esc = (s) => String(s).replace(/[&<>"]/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;" }[c]));
const addDays = (iso, n) => { const d = parseDate(iso); d.setDate(d.getDate() + n); return isoDate(d); };

const undoToast = (message) => toast(message, { kind: "ok", action: { labelKey: "undo.undo", onClick: () => window.alex && window.alex.undo() } });

// ----------------------------------------------------------------------------- the cells
/** A signed distance, time or pace difference; empty without a value. */
const signedKm = (m) => (m === null || m === undefined ? DASH : `${sign(m)}${fmtKm(Math.abs(m) / 1000, 2)}`);
const signedClock = (s) => (s === null || s === undefined ? DASH : `${sign(s)}${clock(Math.abs(s))}`);
const signedPace = (s) => (s === null || s === undefined ? DASH : `${sign(s)}${fmtPace(Math.abs(s))} ${paceUnitLabel()}`);

/** A step's target as the plan set it: "3:52-3:58 /km", "150-160 bpm" or a dash. */
function targetText(target) {
  if (!target) return DASH;
  if (target.low_rpm !== undefined) {              // a cadence beside the target, or alone
    const { low_rpm: low, high_rpm: high, ...first } = target;
    return [first.by === "none" ? null : targetText(first), `${low}–${high} ${t("done.steps.rpm")}`].filter(Boolean).join(" · ");
  }
  if (target.by === "pace") return `${fmtPace(target.low_s_per_km)}–${fmtPace(target.high_s_per_km)} ${paceUnitLabel()}`;
  if (target.by === "hr") return `${target.low_bpm}–${target.high_bpm} ${t("common.bpm")}`;
  if (target.by === "power") return t("zones.value.power", { low: target.low_w, high: target.high_w });
  if (target.by === "effort") return enumLabel("effort", target.word);
  return DASH;
}

/** How a sport with a unit of its own says a session's distances and paces (web/sports/ `done.own`); null for the others. */
function ownWords(sport, session) {
  const own = sport && totalsInOwnUnit(sportInfo(sport)) ? sportUI(sport).done.own : null;
  return own && { distance: (m) => own.distance(m, session), pace: (m, s) => own.pace(m, s, session),
    target: (x) => (x && x.by === "pace_per_100" ? own.target(x, session) : targetText(x)) };
}

/** How a planned step ends: "1 km", "2:50", "lap button", "open". */
function endText(end, own = null) {
  if (!end) return "";
  if (end.by === "distance") return own ? own.distance(end.m) : fmtKm(end.m / 1000, 2);
  if (end.by === "time") return clock(end.s);
  if (end.by === "send_off") return t("done.end.send_off", { time: clock(end.s) });
  if (end.by === "reps") return t("done.reps", { count: end.count });
  return t(`done.end.${end.by}`);
}

/** "3. Interval 2/4"; a sport may call its plain steps by its own word (web/sports/ words.plainStep). */
const stepLabel = (st, sport) => {
  const own = st.kind === "other" && sport ? sportUI(sport).words.plainStep : null;
  return `${st.i + 1}. ${own ? t(own) : enumLabel("done_step", st.kind)}${st.repeat ? ` ${st.repeat.n}/${st.repeat.of}` : ""}`;
};

/** The sport of a record: its session's, else the one given, else the only one in use (null: not known). */
const recordSport = (r, sport) => (r.session && r.session.sport) || sport || (multiSport() ? null : enabledSports()[0] || null);

/** Whether a record's paces are worth showing: its sport can have a pace target (or isn't known). */
const isPaced = (r, sport) => { const of = recordSport(r, sport); return !of || hasPace(sportInfo(of)); };

/** The plan's main power range ("220–235 W"): its first interval's, else its longest step's; "" without one. */
function mainPower(p) {
  const powered = (p.steps || []).filter((st) => st.target && st.target.by === "power");
  const length = (st) => (st.end && (st.end.s || st.end.m)) || 0;
  const main = powered.find((st) => st.kind === "interval") || powered.slice().sort((a, b) => length(b) - length(a))[0];
  return main ? targetText(main.target) : "";
}

/** The in-target cell: a check, or a cross with how far off ("+3 s/km": slower than the range); without paces the gap
 *  alone ("−8 W"). */
function targetMark(row, paced = true) {
  if (row.in_target === null || row.in_target === undefined) return h("span", { class: "muted" }, DASH);
  if (row.in_target) return h("span", { class: "in-target yes", title: t("done.in_target") }, MARKS.done);
  const off = row.off_by_s_per_km !== null && row.off_by_s_per_km !== undefined
    ? t("done.off_by_pace", { value: `${sign(row.off_by_s_per_km)}${Math.round(perDist(Math.abs(row.off_by_s_per_km)))}` })
    : row.off_by_bpm !== null && row.off_by_bpm !== undefined ? t("done.off_by_hr", { value: `${sign(row.off_by_bpm)}${Math.abs(row.off_by_bpm)}` })
      : row.off_by_w !== null && row.off_by_w !== undefined ? t("done.watts", { value: `${sign(row.off_by_w)}${Math.abs(row.off_by_w)}` }) : "";
  if (!paced && off) return h("span", { class: "in-target no", title: t("done.out_of_target") }, off);
  return h("span", { class: "in-target no", title: t("done.out_of_target") }, MARKS.missed, off ? ` ${off}` : "");
}

/** A record of a sport without distance (a session's sport, else the activity's): its numbers are time, sets and reps. One
 *  with a distance in a unit of its own says it in its headline, and isn't one of them once it has words for it. */
function isTimed(r, sport) {
  const d = r.done || {};
  const of = (r.session && r.session.sport) || sport;
  if (of && ownWords(of)) return false;                            // its distances are said in its own words
  if (of) return !measuresKm(sportInfo(of));
  const only = recordSport(r, sport);
  if (only && totalsInOwnUnit(sportInfo(only))) return !ownWords(only);
  return !d.distance_m && !!(d.sets || d.reps);
}

/** The hooks of the record's sport for a done session (web/sports/ `done`); {} when the sport isn't known. */
const doneUi = (r, sport) => { const of = recordSport(r, sport); return of ? sportUI(of).done : {}; };

/** Does one of these rows (steps or laps) have this value? */
const anyHas = (rows, k) => (rows || []).some((row) => row[k] !== null && row[k] !== undefined);

/** The numbers columns of a table without paces: the power and the heart rate that the activity recorded; the heart rate
 *  for a sport with words of its own. */
const recorded = (rows, own) => (own ? ["hr"] : [anyHas(rows, "avg_power_w") ? "power" : null, anyHas(rows, "avg_hr") ? "hr" : null].filter(Boolean));

/** What a step or a lap took: its time (a sport without distance), "1.00 km · 3:50" ("100 m · 1:45" in the sport's own
 *  words), or without paces the time first and the distance after it (under it in a narrow window), if there is one. */
function amountCell(m, timed, paced, own) {
  if (timed) return clock(m.duration_s);
  if (own) return `${own.distance(m.distance_m || 0)} · ${clock(m.duration_s)}`;
  if (paced) return `${fmtKm((m.distance_m || 0) / 1000, 2)} · ${clock(m.duration_s)}`;
  return [clock(m.duration_s), m.distance_m ? h("span", { class: "done-km" }, h("span", { class: "sep" }, " · "), fmtKm(m.distance_m / 1000, 2)) : null];
}

// ----------------------------------------------------------------------------- the chart: pace and heart rate over time
const W = 640, H = 170, ML = 46, MR = 46, MT = 8, MB = 22;

function quantile(sorted, q) { return sorted[Math.min(sorted.length - 1, Math.max(0, Math.round(q * (sorted.length - 1))))]; }

/** Segments of a polyline: a run of numbers, broken where a value is missing. */
function path(points) {
  let d = "", pen = false;
  for (const p of points) {
    if (p === null) { pen = false; continue; }
    d += `${pen ? "L" : "M"}${p[0].toFixed(1)} ${p[1].toFixed(1)}`;
    pen = true;
  }
  return d;
}

/** The chart as an SVG string: pace (left axis, faster is up) and heart rate (right axis) over the run's time, the
 * interval steps shaded; the step table is its text alternative. `own` ({channel, unit, ariaKey}): the sport's line in
 * place of the pace (higher is up). */
function chartSvg(series, record, paced, own = null) {
  const cols = series.columns;
  const tt = cols.t || [];
  if (tt.length < 2) return null;
  const every = series.every || 0;
  // a row is the average of `every` seconds: the sport's own line is drawn at their middle, up to the activity's end
  const total = own ? Math.min(tt[tt.length - 1] + every, (record.done || {}).elapsed_s || Infinity) || 1 : tt[tt.length - 1] || 1;
  const mid = (i) => (own ? Math.min(total, tt[i] + every / 2) : tt[i]);
  // the points of a line; the sport's own chart leaves a gap where nothing was recorded (a stop), not a slope across it
  const points = (vals, y) => vals.flatMap((v, i) => [own && i && tt[i] - tt[i - 1] > Math.max(45, 1.5 * every) ? [null] : [],
    [v === null || v === undefined ? null : [x(mid(i)), y(v)]]].flat());
  const speed = cols.speed || [];
  const pace = tt.map((_, i) => (paced && speed[i] && speed[i] > 0.8 ? 1000 / speed[i] : null));      // s per km; walking pauses leave a gap
  const hr = cols.hr || [];
  const havePace = pace.some((v) => v !== null);
  const haveHr = hr.some((v) => v !== null && v !== undefined);
  const line = (own && cols[own.channel]) || [];
  const haveLine = line.some((v) => v > 0);                                    // all at 0: nothing was measured
  if (!havePace && !haveHr && !haveLine) return null;
  const x = (s) => ML + (s / total) * (W - ML - MR);
  const plotH = H - MT - MB;
  let band = "";
  const stepRows = (record.steps || []).filter((r) => r.from !== "none" && r.duration_s);
  const kinds = new Map((((record.planned || {}).steps) || []).map((st) => [st.i, st.kind]));
  const mixed = new Set(stepRows.map((r) => kinds.get(r.i))).size > 1;
  if (mixed) {
    let at = 0;
    for (const r of stepRows) {
      const [from, to] = r.end_s !== undefined ? [Math.min(total, r.start_s), Math.min(total, r.end_s)] : [at, at + r.duration_s];
      if (kinds.get(r.i) === "interval") band += `<rect class="band" x="${x(from).toFixed(1)}" y="${MT}" width="${Math.max(1, x(to) - x(from)).toFixed(1)}" height="${plotH}"></rect>`;
      at += r.duration_s;
    }
  }
  let lines = "", labels = "";
  if (havePace) {
    const vals = pace.filter((v) => v !== null).sort((a, b) => a - b);
    const lo = quantile(vals, 0.03), hi = quantile(vals, 0.97);
    const span = Math.max(hi - lo, 10);
    const y = (p) => MT + ((Math.min(hi, Math.max(lo, p)) - lo) / span) * plotH;          // faster (smaller) at the top
    lines += `<path class="pace" d="${path(pace.map((p, i) => (p === null ? null : [x(tt[i]), y(p)])))}"></path>`;
    labels += `<text class="axis" x="${ML - 4}" y="${MT + 8}" text-anchor="end">${esc(fmtPace(lo))}</text><text class="axis" x="${ML - 4}" y="${H - MB}" text-anchor="end">${esc(fmtPace(hi))}</text>`;
  }
  if (haveLine) {
    const vals = line.filter((v) => v !== null && v !== undefined);
    const lo = Math.min(...vals), hi = Math.max(...vals), span = Math.max(hi - lo, 10);
    const y = (v) => MT + (1 - (v - lo) / span) * plotH;
    lines += `<path class="${own.channel}" d="${path(points(line, y))}"></path>`;
    labels += `<text class="axis" x="${ML - 4}" y="${MT + 8}" text-anchor="end">${Math.round(hi)} ${esc(own.unit)}</text><text class="axis" x="${ML - 4}" y="${H - MB}" text-anchor="end">${Math.round(lo)} ${esc(own.unit)}</text>`;
  }
  if (haveHr) {
    const vals = hr.filter((v) => v !== null && v !== undefined);
    const lo = Math.min(...vals), hi = Math.max(...vals), span = Math.max(hi - lo, 10);
    const y = (v) => MT + (1 - (v - lo) / span) * plotH;
    lines += `<path class="hr" d="${path(points(hr, y))}"></path>`;
    labels += `<text class="axis" x="${W - MR + 4}" y="${MT + 8}">${Math.round(hi)}</text><text class="axis" x="${W - MR + 4}" y="${H - MB}">${Math.round(lo)}</text>`;
  }
  labels += `<text class="axis" x="${ML}" y="${H - 6}">0:00</text><text class="axis" x="${W - MR}" y="${H - 6}" text-anchor="end">${esc(clock(total))}</text>`;
  const frame = `<rect class="frame" x="${ML}" y="${MT}" width="${W - ML - MR}" height="${plotH}"></rect>`;
  const aria = t(haveLine ? own.ariaKey : !paced ? "done.chart.aria_hr" : record.planned ? "done.chart.aria" : "done.chart.aria_run");        // a run with no plan has no steps to shade
  return `<svg viewBox="0 0 ${W} ${H}" role="img" aria-label="${esc(aria)}" preserveAspectRatio="xMidYMid meet">${frame}${band}${lines}${labels}</svg>`;
}

// ----------------------------------------------------------------------------- the building blocks
// Shared by the Done section of a session (doneSection) and the popup of a run no session took (activitySection, Fix pack 1).
// Each takes a record {done, planned?, steps, laps, alignment, differences?} (the server's: a session's or an activity's).

/** The comparison table. ``withPlan`` false (a run with no plan): only the Done column. */
function compareTable(r, withPlan = true, timed = false, paced = true, own = null) {
  const d = r.done, p = r.planned || {}, diff = r.differences || {};
  const planPace = d.avg_s_per_km !== null && diff.avg_s_per_km !== null && diff.avg_s_per_km !== undefined ? d.avg_s_per_km - diff.avg_s_per_km : null;
  const row = (key, planned, done, difference, labelKey) => h("tr", { dataset: { row: key } },
    h("th", { scope: "row" }, t(labelKey || `done.cmp.${key}`)),
    withPlan ? h("td", { class: "num" }, planned) : null, h("td", { class: "num" }, done), withPlan ? h("td", { class: "num" }, difference) : null);
  return h("table", { class: "done-compare small", dataset: { role: "compare" } },
    h("thead", null, h("tr", null, h("th", null),
      withPlan ? h("th", { scope: "col", class: "num" }, t("done.cmp.planned")) : null,
      h("th", { scope: "col", class: "num" }, t("done.cmp.done")),
      withPlan ? h("th", { scope: "col", class: "num" }, t("done.cmp.difference")) : null)),
    h("tbody", null, own ? [
      row("distance", p.distance_km ? own.distance(p.distance_km * 1000) : DASH, d.distance_m ? own.distance(d.distance_m) : DASH,
        diff.distance_m === null || diff.distance_m === undefined ? DASH : `${sign(diff.distance_m)}${own.distance(Math.abs(diff.distance_m))}`),
      row("time", p.duration_s_estimate ? clock(p.duration_s_estimate) : DASH, clock(d.duration_s), signedClock(diff.duration_s)),
      // the time over the distance, rests included: the plan's own times say nothing of the pace of a length
      row("pace", DASH, d.distance_m && d.duration_s ? own.pace(d.distance_m, d.duration_s) : DASH, DASH, "done.cmp.pace_run"),
      row("hr", DASH, d.avg_hr ? `${d.avg_hr} ${t("common.bpm")}` : DASH, DASH)] : timed ? [
      row("time", p.duration_s_estimate ? clock(p.duration_s_estimate) : DASH, clock(d.duration_s), signedClock(diff.duration_s)),
      d.sets ? row("sets", DASH, String(d.sets), DASH) : null,
      d.reps ? row("reps", plannedReps(p) ? String(plannedReps(p)) : DASH, String(d.reps), plannedReps(p) ? `${sign(d.reps - plannedReps(p))}${Math.abs(d.reps - plannedReps(p))}` : DASH) : null,
      row("hr", DASH, d.avg_hr ? `${d.avg_hr} ${t("common.bpm")}` : DASH, DASH)] : [
      row("distance", p.distance_km ? fmtKm(p.distance_km, 2) : DASH, fmtKm((d.distance_m || 0) / 1000, 2), signedKm(diff.distance_m)),
      row("time", p.duration_s_estimate ? clock(p.duration_s_estimate) : DASH, clock(d.duration_s), signedClock(diff.duration_s)),
      paced ? row("pace", planPace ? paceWithUnit(planPace) : DASH, paceWithUnit(d.avg_s_per_km) || DASH, signedPace(diff.avg_s_per_km), withPlan ? "done.cmp.pace" : "done.cmp.pace_run")
        : row("power", mainPower(p) || DASH, d.avg_power_w ? t("done.watts", { value: d.avg_power_w }) : DASH, DASH, withPlan ? null : "done.cmp.power_alone"),
      row("hr", DASH, d.avg_hr ? `${d.avg_hr} ${t("common.bpm")}` : DASH, DASH)]));
}

/** The reps the plan asked for in all (repeats unrolled by the server's steps); 0 when it counts none. */
const plannedReps = (p) => (p.steps || []).reduce((n, st) => n + (st.end && st.end.by === "reps" ? st.end.count || 0 : 0), 0);

const powerCell = (m) => h("td", { class: "num" }, m.avg_power_w !== null && m.avg_power_w !== undefined ? t("done.watts", { value: m.avg_power_w }) : DASH);

/** One sentence under a table with watts, when the sport has one (`done.powerHelp`). */
const powerNote = (r, rows, sport) => { const key = doneUi(r, sport).powerHelp; return key && anyHas(rows, "avg_power_w") ? h("p", { class: "small muted", dataset: { role: "power-help" } }, t(key)) : null; };

/** One lap per row: the laps listed on their own, or under the steps (a one-step plan's laps; laps run after the workout). */
function lapTable(r, timed = false, paced = true, own = null) {
  const withPace = !timed && paced;
  const cols = timed ? ["hr"] : paced ? ["pace", "hr"] : recorded(r.laps, own);
  return h("div", { class: "table-wrap" }, h("table", { class: "done-steps small", dataset: { role: "laps" } },
    h("thead", null, h("tr", null, ["lap", "done", ...cols].map((k) => h("th", { scope: "col", class: k === "lap" ? null : "num" }, t(`done.laps.${k}`))))),
    h("tbody", null, (r.laps || []).map((lap) => h("tr", null,
      h("th", { scope: "row" }, String(lap.i + 1)),
      h("td", { class: "num" }, amountCell(lap, timed, paced, own)),
      withPace ? h("td", { class: "num" }, paceWithUnit(lap.avg_s_per_km) || DASH) : null,
      cols.includes("power") ? powerCell(lap) : null,
      cols.includes("hr") ? h("td", { class: "num" }, lap.avg_hr ? String(lap.avg_hr) : DASH) : null)))));
}

/** The pace and heart-rate chart with its key (null without a series); a sport's own line in place of the pace. */
function chartBlock(series, r, paced = true, sport = null) {
  if (!series) return null;
  const own = doneUi(r, sport).chart || null;
  const svg = chartSvg(series, r, paced, own);
  if (!svg) return null;
  const box = h("div", { class: "done-chart", dataset: { role: "chart" } });
  box.innerHTML = svg;
  return h("div", null, box, h("p", { class: "small muted done-chart-key" },
    paced ? [h("span", { class: "key pace" }), t("done.chart.pace", { pace_unit: paceUnitLabel() }), " "] : null,
    own && svg.includes(`class="${own.channel}"`) ? [h("span", { class: `key ${own.channel}` }), t(own.keyKey), " "] : null,
    !own || svg.includes('class="hr"') ? [h("span", { class: "key hr" }), t("done.chart.hr")] : null, (own ? svg.includes('class="band"') : r.planned) ? [" ", h("span", { class: "key band" }), t("done.chart.steps")] : null));
}

/** The sport's own tables of a done session, null for the shared ones. */
const ownTable = (r, sport) => { const { table } = doneUi(r, sport); return table ? table(r) : null; };

/** The key of the sentence saying what isn't on this PC, with *Fetch details* beside it: a read of the summary alone
 *  (`key`), or for a sport with rows of its own a read made before they were kept (`done.rowsMissing`). Null: all there. */
const lacking = (r, sport, key) => { const own = r.lines ? null : doneUi(r, sport).rowsMissing; return own || (r.done.detail !== "full" ? wording(key) : null); };

/** What *Fetch details* asks of Garmin. */
const fetchHelp = (r, sport) => t(doneUi(r, sport).fetchHelp || wording("done.fetch_help"));

/** Training effect, cadence, ascent and weather (and a session's Garmin score) as one line of text. */
function factsText(d, withScore = true, timed = false, paced = true) {
  const facts = [];
  if (withScore && d.compliance_score !== null && d.compliance_score !== undefined) facts.push(t("done.fact.score", { value: d.compliance_score }));
  if (d.training_effect && d.training_effect.aerobic) facts.push(t("done.fact.effect", { value: d.training_effect.aerobic }));
  if (d.avg_cadence_spm && !timed && paced) facts.push(t("done.fact.cadence", { value: d.avg_cadence_spm }));
  if (d.elev_gain_m && !timed) facts.push(t("done.fact.elevation", { value: Math.round(d.elev_gain_m) }));
  const w = d.weather;
  if (w && w.temp_c !== null && w.temp_c !== undefined) {
    const cond = w.condition && String(w.condition).trim().toLowerCase() !== "unknown" ? ` ${String(w.condition).trim().toLowerCase()}` : "";   // never "5°C unknown"
    facts.push(t("done.fact.weather", { value: Math.round(w.temp_c), condition: cond }));
  }
  return facts.join(" · ");
}

/** The headline: name, start, extras (a session's shift, "by hand"), and the link to Garmin Connect. */
function headlineEl(d, extras = []) {
  return h("p", { class: "done-head", dataset: { role: "headline" } },
    h("strong", null, d.name || activityTypeName(d.type)), " · ", fmtDateTime(String(d.start_local || "").replace(" ", "T")),
    extras, " ",
    h("a", { href: `${GARMIN_ACTIVITY}${d.activity_id}`, target: "_blank", rel: "noopener noreferrer", dataset: { role: "open-garmin" } }, t("done.open_garmin")));
}

/** The pace / heart-rate series of a record's activity (null without full detail or a series); for a sport with a line of
 *  its own, that channel averaged over its own seconds, and the heart rate. */
async function loadSeries(r, sport) {
  const info = r.series;
  const own = doneUi(r, sport).chart;
  if (own && info && info.available && r.done && r.done.detail === "full") {
    const channels = [own.channel, "hr"].filter((k) => info.available.includes(k));
    if (!channels.length) return null;
    const step = channels.includes(own.channel) ? own.every : Math.max(1, Math.ceil(((info.samples || 0) * (info.interval_s || 1)) / 320));
    try { return await api.get(`/api/activities/${r.done.activity_id}/series`, { query: { channels: channels.join(","), every: step } }); } catch (e) { e.handled = true; return null; }
  }
  if (!(r.done && info && info.available && (info.available.includes("hr") || info.available.includes("speed")) && r.done.detail === "full")) return null;
  const every = Math.max(1, Math.ceil(((info.samples || 0) * (info.interval_s || 1)) / 320));
  try { return await api.get(`/api/activities/${r.done.activity_id}/series`, { query: { channels: "hr,speed", every } }); } catch (e) { e.handled = true; return null; }
}

// ----------------------------------------------------------------------------- change the link
/**
 * *Change…* / *Link…*: the runs of the cache within 3 days of the session (the manual link's limit), each with a Link
 * button. Resolves to true when a link was made.
 */
export async function openLinkDialog(entry) {
  let rows = [];
  try { rows = await api.get("/api/activities", { query: { from: addDays(entry.date, -3), to: addDays(entry.date, 3) } }); } catch (e) { e.handled = true; }
  // WP17: only the activities of the session's sport (rows name theirs once two sports are in use)
  rows = rows.filter((r) => r.status !== "other" && (!r.sport || r.sport === sportOf(entry)));
  const current = entry.actual && entry.actual.activity_id;
  const byId = new Map((state.ws.calendar || []).map((e) => [e.id, e]));
  const list = rows.length ? h("ul", { class: "plain link-list", dataset: { role: "link-list" } }, rows.map((r) => {
    const holder = r.entry && r.entry !== entry.id ? byId.get(r.entry) : null;
    return h("li", { dataset: { activity: String(r.id) } },
      h("span", { class: "grow" },
        h("strong", null, fmtDateTime(String(r.start_local || "").replace(" ", "T"))), " ", r.name || activityTypeName(r.type), " · ",
        (r.sport && !measuresKm(sportInfo(r.sport))) || totalsInOwnUnit(sportInfo(sportOf(entry))) ? doneHeadline(r, sportOf(entry), entry) : [fmtKm((r.distance_m || 0) / 1000, 2), " · ", clock(r.duration_s)],
        holder ? h("span", { class: "muted small" }, " · ", t("done.link.taken", { date: fmtDate(holder.date, "short") })) : null),
      r.id === current ? h("span", { class: "tag ok" }, t("done.link.current"))
        : h("button", { type: "button", class: "btn small", dataset: { action: "link-this" }, onclick: () => dlg.close(r.id) }, t(wording("done.link.pick"))));
  })) : h("p", { class: "muted", dataset: { role: "no-activities" } }, t(wording("done.link.none")));
  const dlg = openDialog({
    titleKey: wording("done.link.title"),
    body: h("div", null, h("p", { class: "small muted" }, t(wording("done.link.help"), { date: fmtDate(entry.date) })), list),
    actions: [{ labelKey: "common.cancel", value: null }],
  });
  const id = await dlg;
  if (!id) return false;
  try {
    await api.put(`/api/calendar/${entry.id}/actual`, { activity_id: id }, { expectIssues: true });
    undoToast(t(wording("done.link.done")));
    return true;
  } catch (e) {
    if (e.issues && e.issues.length) { e.handled = true; toast(e.issues[0].message, { kind: "error" }); }
    return false;
  }
}

// ----------------------------------------------------------------------------- an activity no session took
/**
 * The same view as a linked session's Done section, for a run no session took (the popup of a dashed "extra" chip): the
 * headline with *Open in Garmin Connect*, the done numbers (no Planned or Difference columns: there is no plan), the
 * training effect / cadence / ascent / weather line, the laps and the pace and heart-rate chart. Without the run's full
 * detail (older than 28 days, or forgotten) it shows the headline numbers and a *Fetch details* button. ``fallback`` is
 * the short summary shown while the record loads or when it can't be read.
 *
 *   const sec = activitySection(row, { fallback });  parent.append(sec.el);  ...  sec.destroy();
 */
export function activitySection(row, { fallback = null } = {}) {
  const el = h("section", { class: "done-section", dataset: { role: "activity-done", activity: String(row.id) } });
  let rec = null, series = null, failed = false, busy = false, gone = false, seq = 0;

  async function load() {
    const mine = ++seq;
    try {
      const r = await api.get(`/api/activities/${row.id}/record`);
      const s = await loadSeries(r, row.sport);
      if (gone || mine !== seq) return;
      rec = r; series = s; failed = false;
    } catch (e) {
      e.handled = true;
      if (gone || mine !== seq) return;
      failed = true;
    }
    draw();
  }

  async function fetchDetails() {
    if (busy) return;
    busy = true; draw();
    try { await api.post(`/api/activities/${row.id}/fetch`, undefined, { expectIssues: true }); toast(t(wording("done.fetched")), { kind: "ok" }); }
    catch (e) { e.handled = true; if (!(e.status === 423 && e.detail && e.detail.garmin)) toast(e.error || t("errors.unknown"), { kind: "error" }); }
    finally { busy = false; await load(); }
  }

  function draw() {
    if (gone) return;
    if (failed || !rec) { render(el, h("p", { class: "small", dataset: { role: failed ? "failed" : "loading" } }, fallback || (failed ? t("done.failed") : t("common.loading")))); return; }
    const r = rec, d = r.done;
    const timed = isTimed(r, row.sport);
    const paced = isPaced(r, row.sport);
    const own = ownWords(recordSport(r, row.sport), r.session);
    const facts = factsText(d, false, timed, paced);
    const lacks = lacking(r, row.sport, "done.no_detail_run");
    render(el,
      headlineEl(d, timed || own ? [" · ", h("strong", { dataset: { role: "done-summary" } }, doneHeadline(d, recordSport(r, row.sport), r.session))] : []),
      compareTable(r, false, timed, paced, own),
      facts ? h("p", { class: "small muted", dataset: { role: "facts" } }, facts) : null,
      lacks ? h("div", { class: "callout small", dataset: { role: "no-detail" } }, t(lacks), " ",
        h("button", { type: "button", class: "btn small", dataset: { action: "fetch" }, disabled: busy || state.readOnly, title: fetchHelp(r, row.sport), onclick: fetchDetails }, t("done.fetch"))) : null,
      ownTable(r, row.sport) || ((r.laps || []).length ? [h("h4", { class: "done-laps-title" }, t("done.laps.title")), lapTable(r, timed, paced, own), powerNote(r, r.laps, row.sport)] : null),
      timed ? null : chartBlock(series, r, paced, row.sport));
  }

  draw();
  load();
  return { el, reload: load, destroy() { gone = true; } };
}

// ----------------------------------------------------------------------------- the section
export function doneSection(entry) {
  const el = h("section", { class: "done-section", dataset: { role: "done", entry: entry.id } });
  let rec = null, series = null, failed = false, busy = false, gone = false;
  let seq = 0;

  const session = () => (state.ws.calendar || []).find((e) => e.id === entry.id) || entry;

  async function load() {
    const mine = ++seq;
    try {
      const r = await api.get(`/api/calendar/${entry.id}/planned-vs-done`);
      const s = await loadSeries(r, sportOf(session()));
      if (gone || mine !== seq) return;
      rec = r; series = s; failed = false;
    } catch (e) {
      e.handled = true;
      if (gone || mine !== seq) return;
      failed = true;
    }
    draw();
  }

  /** A write of the section: one undoable change, then the section reads again. */
  async function act(fn) {
    if (busy) return;
    busy = true; draw();
    try { await fn(); } catch (e) { e.handled = true; if (!(e.kind === "stale" || e.kind === "locked")) toast(e.error || t("errors.unknown"), { kind: "error" }); } finally { busy = false; await load(); }
  }

  const unlink = () => act(async () => { await api.del(`/api/calendar/${entry.id}/actual`); undoToast(t(wording("done.unlinked"))); });
  const notDone = () => act(async () => { await api.put(`/api/calendar/${entry.id}/actual`, { match: "none" }); undoToast(t("done.marked_not_done")); });
  const change = () => act(async () => { await openLinkDialog(session()); });
  const fetchDetails = (id) => act(async () => {
    try { await api.post(`/api/activities/${id}/fetch`, undefined, { expectIssues: true }); toast(t(wording("done.fetched")), { kind: "ok" }); }
    catch (e) { e.handled = true; if (!(e.status === 423 && e.detail && e.detail.garmin)) toast(e.error || t("errors.unknown"), { kind: "error" }); }
  });

  const btn = (action, labelKey, fn, o = {}) => h("button", { type: "button", class: ["btn", "small", o.kind], dataset: { action }, disabled: busy || state.readOnly || !!o.disabled, title: o.title || null, onclick: fn }, t(labelKey));

  // ------------------------------------------------------------ pieces
  function statusTag(r) {
    const s = r.session.status;
    if (r.session.match === "none") return h("span", { class: "tag mark-missed", dataset: { role: "status" } }, t("done.status.not_done"));
    if (!s) return h("span", { class: "tag", dataset: { role: "status" } }, t("done.status.open"));
    return h("span", { class: ["tag", `mark-${s}`], dataset: { role: "status" } }, doneMark(s), " ", t(`done.status.${s}`));
  }

  function stepTable(r, timed, paced, own) {
    const has = (k) => anyHas(r.steps, k);
    const keys = timed ? ["step", "done", "hr"] : paced ? ["step", "target", "done", "pace", "hr", "in_target", "score"]
      : ["step", "target", "done", ...recorded(r.steps, own), ...(has("in_target") ? ["in_target"] : []), ...(has("compliance_score") ? ["score"] : [])];
    const sport = sportOf(session());
    const planned = new Map((r.planned.steps || []).map((st) => [st.i, st]));
    const body = (r.steps || []).map((row) => {
      const st = planned.get(row.i) || { i: row.i, kind: "other", end: null, target: null };
      const ran = row.from !== "none";
      return h("tr", { dataset: { step: String(row.i), intime: row.in_target === null || row.in_target === undefined ? "" : row.in_target ? "yes" : "no" } },
        h("th", { scope: "row" }, stepLabel(st, sport), " ", h("span", { class: "muted" }, endText(st.end, own)),
          row.intensity_type && row.intensity_type !== st.kind ? h("span", { class: "tag small", title: t("done.steps.intensity") }, row.intensity_type) : null),
        timed ? null : h("td", null, own ? own.target(st.target) : targetText(st.target)),
        h("td", { class: "num" }, !ran ? t(wording("done.step_not_run")) : amountCell(row, timed, paced, own)),
        keys.includes("pace") ? h("td", { class: "num" }, ran ? paceWithUnit(row.avg_s_per_km) || DASH : DASH) : null,
        keys.includes("power") ? powerCell(row) : null,
        keys.includes("hr") ? h("td", { class: "num" }, ran && row.avg_hr ? String(row.avg_hr) : DASH) : null,
        keys.includes("in_target") ? h("td", null, ran ? targetMark(row, paced || !!own) : DASH) : null,
        !keys.includes("score") ? null : h("td", { class: "num" }, ran && row.compliance_score !== null && row.compliance_score !== undefined ? String(row.compliance_score) : DASH));
    });
    return h("div", { class: "table-wrap" }, h("table", { class: "done-steps small", dataset: { role: "steps" } },
      h("thead", null, h("tr", null, keys.map((k) =>
        h("th", { scope: "col", class: ["done", "pace", "power", "hr", "score"].includes(k) ? "num" : null, title: k === "score" ? t("done.steps.score_help") : null }, t(`done.steps.${k}`))))),
      h("tbody", null, body)));
  }

  function linked(r) {
    const d = r.done;
    const sport = sportOf(session());
    const shift = shiftOn(r.session.date, { activity_id: d.activity_id, shift_days: r.session.shift_days });
    const timed = isTimed(r, sportOf(session()));
    const paced = isPaced(r, sportOf(session()));
    const facts = factsText(d, true, timed, paced);
    const own = ownWords(sportOf(session()), session());
    const lacks = lacking(r, sport, "done.no_detail");
    return [
      headlineEl(d, [timed || own ? [" · ", h("strong", { dataset: { role: "done-summary" } }, doneHeadline(d, sportOf(session()), session()))] : null, shift ? [" · ", h("span", { class: "tag warn", dataset: { role: "shift" } }, shift)] : null,
        r.session.match === "manual" ? [" · ", h("span", { class: "tag" }, t("done.by_hand"))] : null]),
      compareTable(r, true, timed, paced, own),
      facts ? h("p", { class: "small muted", dataset: { role: "facts" } }, facts) : null,
      lacks ? h("p", { class: "callout small", dataset: { role: "no-detail" } }, t(lacks)) : null,
      // a one-step plan run with several laps (1 km auto-laps): the step row sums them and the laps are listed under it;
      // a structured run: the laps run outside the workout (a jog home, fix pack 2 m15) are listed under the steps
      ownTable(r, sport) || (r.alignment === "steps" && (r.steps || []).length ? [stepTable(r, timed, paced, own), powerNote(r, r.steps, sport), (r.laps || []).length ? [h("h4", { class: "done-laps-title" }, t("done.laps.title")), lapTable(r, timed, paced, own)] : null]
        : r.alignment === "laps_only" && (r.laps || []).length ? [h("p", { class: "small muted" }, t(wording("done.laps_only"))), lapTable(r, timed, paced, own), powerNote(r, r.laps, sport)] : null),
      timed ? null : chartBlock(series, r, paced, sport),
    ];
  }

  function buttons(r) {
    const d = r.done;
    const linkedNow = !!d;
    const notDoneNow = r.session.match === "none";
    return h("div", { class: "row tight done-actions" },
      linkedNow ? btn("change", "done.change", change) : btn("link", wording("done.link_button"), change),
      linkedNow ? btn("unlink", "done.unlink", unlink) : null,
      notDoneNow ? btn("clear", "done.clear_not_done", unlink) : (linkedNow ? btn("not-done", "done.not_done", notDone) : btn("not-done", "done.not_done", notDone)),
      linkedNow && lacking(r, sportOf(session()), "done.no_detail") ? btn("fetch", "done.fetch", () => fetchDetails(d.activity_id), { title: fetchHelp(r, sportOf(session())) }) : null,
      h("span", { class: "grow" }),
      btn("read", "activities.read", async () => { await readActivities(); await load(); }, { title: t(wording("done.read_help")) }));
  }

  // ------------------------------------------------------------ drawing
  function draw() {
    if (gone) return;
    if (failed || !rec) { render(el, h("h3", null, t("done.title")), h("p", { class: "small muted" }, failed ? t("done.failed") : t("common.loading"))); return; }
    const r = rec;
    render(el, h("div", { class: "done-title" }, h("h3", null, t("done.title")), statusTag(r)),
      r.done ? linked(r) : h("p", { class: "small muted", dataset: { role: "not-linked" } },
        r.session.status === "recorded_as_one" ? t("done.recorded_as_one_text")
          : t(wording(r.session.match === "none" ? "done.not_done_text" : r.session.status === "missed" ?"done.missed_text" : "done.open_text"))),
      buttons(r));
  }

  draw();
  load();
  const off = on("workspace", () => { if (!busy) load(); });
  return { el, reload: load, destroy() { gone = true; off(); } };
}
