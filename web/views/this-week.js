// "This week" panel on the home screen (QoL-9): today's workout with its full steps, the week's seven days, and the
// week's km: planned, and how much of that sits in days already past. Once activities have been read from Garmin
// (QoL-18) the line says "41.5 km planned · 12.3 km done" and the meter shows what was run (every run, linked or not),
// and a session's chip carries its status mark; before the first read there is no "done" here. Plus the Garmin status
// strip (QoL-14, views/garmin-status.js). WP17: a session that reads as lines (strength) runs them on in its row of the week; with
// two or more sports each session has its sport's mark and each sport without km its own total in the header. WP17 M8: the
// legs of a multisport session stand together, joined by arrows, with one "not on Garmin yet" dot; today's have one head.
//
// Data: GET /api/calendar?resolved=true and GET /api/weeks for Monday to Sunday of the week that holds today
// (weeks are Mon-Sun, D-W105), and POST /api/preview/workout (a read) for each of today's live sessions, the same
// request the day editor makes. The browser computes no workout; km and times come from the server's rows.
// The panel re-reads when the workspace changes (every write refreshes it, so an edit in the day editor shows at once)
// and when the date turns over. It never calls Garmin.
//
// const tw = mountThisWeek(box, { openEntry(entry), openDate(isoDate) });  ... tw.unmount();

import { h, render } from "../components/dom.js";
import { t, enumLabel, fmtKm, fmtDate, fmtDuration, isoDate, parseDate } from "../i18n.js";
import * as api from "../api.js";
import { state, on, typeColor, workoutById, entryById, sportOf, sportInfo, enabledSports, multiSport } from "../state.js";
import { typeChip } from "../components/chips.js";
import { stepsList } from "../components/preview-pane.js";
import { garminStatus } from "./garmin-status.js";
import { shortName, slotTag } from "./day-editor.js";
import { doneMark, dayDone, weekdayName, shiftText, activityTypeName, doneHeadline, doneTip } from "./done.js";                // QoL-18
import { sizeText, chipName, hasPace, measuresKm, totalsInKm, totalsInOwnUnit, timedAlone, ownTotal, hmmSeconds } from "../sports/index.js";
import { sportMark, sportName, wording, runOn } from "./sports-common.js";
import { grouped, wholeName, aboutText } from "./legs.js";

const COLLAPSED_KEY = "alex.thisWeek.collapsed";
const WEEKDAYS = ["mon", "tue", "wed", "thu", "fri", "sat", "sun"];

const addDays = (iso, n) => { const d = parseDate(iso); d.setDate(d.getDate() + n); return isoDate(d); };
const mondayOf = (iso) => { const d = parseDate(iso); d.setDate(d.getDate() - ((d.getDay() + 6) % 7)); return isoDate(d); };

/** A session's km as the calendar counts it: a frozen session keeps its snapshot's. */
function rowKm(r) {
  const s = r.frozen && r.frozen_snapshot;
  return s && s.km !== null && s.km !== undefined ? s.km : r.km;
}

/** Same rule as the calendar's dot and the Sync count: on Garmin in this version, on this date, under this name. */
function onGarmin(r) {
  const g = r.garmin, snap = g && g.pushed_snapshot;
  return !!(g && g.workout_id && r.hash && g.pushed_hash === r.hash && !g.multi_hash && snap && snap.date === r.date && snap.name === r.name);
}

function readCollapsed() {
  try { return localStorage.getItem(COLLAPSED_KEY) === "1"; } catch (e) { return false; }
}
function writeCollapsed(v) {
  try { localStorage.setItem(COLLAPSED_KEY, v ? "1" : "0"); } catch (e) { /* private window: this session only */ }
}

export function mountThisWeek(box, { openEntry, openDate, today = () => isoDate(new Date()) } = {}) {
  const status = garminStatus();
  let collapsed = readCollapsed();
  let last = null;                 // the data of the last read, redrawn when only the Garmin state changes
  let seq = 0;
  let timer = null;

  // ---------------------------------------------------------------- reading
  async function previewOf(r) {
    const e = entryById(r.id) || r;
    try {
      return await api.post("/api/preview/workout", {
        workout: e.workout, km: e.km, duration: e.duration || undefined, date: e.date, overrides: e.overrides || {}, removed: e.removed || [],
        added: e.added || [], local_blocks: e.local_blocks, halfway: e.halfway,
      }, { expectIssues: true });
    } catch (err) {
      err.handled = true;
      if (err.name === "AbortError") throw err;
      return { error: (err.issues && err.issues[0] && err.issues[0].message) || err.error || t("this_week.steps_failed") };
    }
  }

  async function read() {
    const mine = ++seq;
    const day = today();
    const monday = mondayOf(day);
    const sunday = addDays(monday, 6);
    try {
      const [rows, wk] = await Promise.all([
        api.get("/api/calendar", { query: { from: monday, to: sunday, resolved: "true" } }),
        api.get("/api/weeks", { query: { from: monday, to: sunday } }),
      ]);
      const todays = rows.filter((r) => r.date === day);
      const previews = await Promise.all(todays.map((r) => (r.frozen ? null : previewOf(r))));
      if (mine !== seq) return;
      last = { day, monday, rows, week: wk.find((w) => w.week_start === monday) || null, todays, previews, failed: false };
    } catch (e) {
      if (mine !== seq) return;
      e.handled = true;
      last = last && last.day === day ? { ...last, failed: true } : { day, monday, rows: [], week: null, todays: [], previews: [], failed: true };
    }
    draw();
  }

  /** Re-read soon: several events in a row (a write, then the workspace reload, then the Garmin count) make one read. */
  function refresh() {
    clearTimeout(timer);
    timer = setTimeout(() => { read(); }, 40);
  }

  // ---------------------------------------------------------------- drawing
  const garminKnown = () => state.garminPending !== null;

  /** A session's chip in its day's row. `leg`: one of a joined group, which shows the time of day and the Garmin dot once
   *  (`dot`: this chip carries it). */
  function sessionChip(r, { leg = false, dot = false } = {}) {
    const pending = leg ? dot : garminKnown() && !r.frozen && !r.plan_only && r.date >= last.day && !onGarmin(r);
    const w = workoutById(r.workout);
    const text = chipName(shortName(r.name), r) || (w ? w.name : r.workout);
    const e = entryById(r.id) || r;
    const size = sizeText(r, 1, rowKm(r));
    const status = r.actual_status || null;
    const chip = typeChip({
      color: typeColor(r.type), text, km: size, frozen: !!r.frozen, dirty: pending,
      title: [text, size, pending ? t("calendar.legend.not_on_garmin") : null, status ? doneTip(status, r.actual, rowKm(r), size, hasPace(sportInfo(sportOf(r))), sportOf(r), r) : null].filter(Boolean).join(" · "),
      onClick: () => openEntry && openEntry(e),
    });
    if (doneMark(status)) { chip.append(" ", doneMark(status, dayDone(r.date, r.actual))); if (status === "missed") chip.classList.add("missed"); }
    // a session that reads as lines: run on beside its chip, cut to the row, all of them in the tooltip and a click away.
    // Not for a leg: the legs of a multisport session are chips on one row (Today and the editor show what they hold)
    const lines = !leg && r.lines && r.lines.length ? r.lines : null;
    return h("span", { class: ["tw-session", lines && "with-lines"], dataset: { entry: r.id } }, sportMark(r.sport), leg ? null : slotTag(r.slot), chip,
      lines ? h("span", { class: "tw-lines small muted", dataset: { role: "lines" }, title: lines.join("\n"), onclick: () => openEntry && openEntry(e) }, runOn(lines)) : null);
  }

  /** Is the multisport session of these legs still to send? Leg 1's `multi` says it for the whole. */
  const wholePending = (legs) => !!(garminKnown() && legs.some((r) => !r.frozen) && legs[0].date >= last.day && legs[0].multi
    && !legs[0].multi.on_garmin && !legs[0].multi.plan_only);

  /** A day's sessions, the legs of a multisport session together. */
  const rowChips = (rows) => grouped(rows, (r) => r.date).map((legs) => {
    if (legs.length < 2) return sessionChip(legs[0]);
    const pending = wholePending(legs);
    return h("span", { class: "tw-multi", title: [wholeName(legs), aboutText(legs[0].multi && legs[0].multi.seconds)].filter(Boolean).join(" · "), dataset: { multisport: "", multi: legs[0].multi.id } },
      slotTag(legs[0].slot), legs.map((r, i) => [i ? h("span", { class: "leg-arrow", "aria-hidden": "true" }, "→") : null, sessionChip(r, { leg: true, dot: !i && pending })]));
  });

  /** What was done on this day for a session of another day (a run linked a day late or early): "Run · 13.2 km, planned
   *  Fri". From the whole calendar, as that session may be in the week before. A click opens it. */
  const movedChips = (date) => ((state.ws && state.ws.calendar) || []).filter((e) => dayDone(e.date, e.actual) === date).map((e) => {
    const a = e.actual, sport = sportOf(e), w = workoutById(e.workout);
    const type = a.type ? activityTypeName(a.type) : sportName(sport);
    const what = !a.distance_km ? t("done.other_chip", { type, time: fmtDuration(a.duration_s) })
      : totalsInOwnUnit(sportInfo(sport)) ? t("done.other_chip", { type, time: doneHeadline(a, sport, e) }) : t("done.extra_chip", { type, km: fmtKm(a.distance_km) });
    const chip = typeChip({
      color: typeColor(w && w.type), text: t("done.moved_chip", { what, day: weekdayName(e.date) }),
      title: [what, shiftText(a.shift_days), t("done.moved_tip", { date: fmtDate(e.date, "day"), name: chipName(shortName(e.name), e) || (w ? w.name : e.workout) })].join(" · "),
      onClick: () => openEntry && openEntry(e),
    });
    chip.classList.add("moved");
    return h("span", { class: "tw-session", dataset: { movedFrom: e.id } }, sportMark(sport), chip);
  });

  function dayRow(date, i) {
    const moved = movedChips(date);
    const rows = last.rows.filter((r) => r.date === date);
    const isToday = date === last.day;
    const past = date < last.day;
    const secondsOf = (r) => r.duration_s || hmmSeconds(r.duration);
    // km for a sport that counts them, and for a session that has no time to show instead
    const km = rows.reduce((s, r) => s + (inKm(r) || !secondsOf(r) ? rowKm(r) || 0 : 0), 0);
    // a sport without km, or one that counts hours: the time of its sessions
    const seconds = rows.reduce((s, r) => s + (!(inKm(r) && rowKm(r)) ? secondsOf(r) : 0), 0);
    return h("li", { class: ["tw-day", isToday && "today", past && "past", !rows.length && !moved.length && "rest"], dataset: { date, today: isToday ? "1" : null } },
      h("button", { type: "button", class: "tw-dname", disabled: state.readOnly || !openDate,
        title: t("this_week.add_on", { date: fmtDate(date, "day") }), onclick: () => openDate && openDate(date) },
      h("strong", null, enumLabel("weekday", WEEKDAYS[i])), " ", h("span", { class: "muted" }, fmtDate(date, "short"))),
      h("span", { class: "tw-chips" }, rows.length || moved.length ? [rowChips(rows), moved] : h("span", { class: "muted small" }, t("this_week.rest"))),
      h("span", { class: "tw-dkm small muted" }, [km ? fmtKm(km) : null, seconds && (multiSport() || timedAlone()) ? fmtDuration(seconds) : null].filter(Boolean).join(" · ")));
  }

  function todayBlock() {
    const { todays, previews } = last;
    if (!todays.length) {
      return h("div", { class: "tw-today-empty", dataset: { role: "today-empty" } },
        h("p", null, t("this_week.today_none")),
        openDate && !state.readOnly ? h("button", { type: "button", class: "btn small", dataset: { action: "add-today" }, onclick: () => openDate(last.day) }, t("this_week.add_today")) : null);
    }
    const article = (r, leg) => {
      const p = previews[todays.indexOf(r)];
      const w = workoutById(r.workout);
      const name = shortName(r.name) || (w ? w.name : r.workout);
      const pending = !leg && garminKnown() && !r.frozen && !r.plan_only && !onGarmin(r);
      const e = entryById(r.id) || r;
      let body;
      if (r.frozen) {
        const snap = r.frozen_snapshot || {};
        body = h("p", { class: "small" }, snap.summary || "", " ", h("span", { class: "muted" }, t("frozen.badge")));
      } else if (p && p.error) {
        body = h("p", { class: "field-issue small", dataset: { role: "steps-error" } }, t("this_week.steps_failed"), " ", p.error);
      } else {
        body = stepsList(p ? p.steps : [], sportOf(w), p);
      }
      return h("article", { class: "tw-workout", dataset: { entry: r.id } },
        h("div", { class: "tw-wo-head row tight" },
          sportMark(r.sport), leg ? null : slotTag(r.slot),
          h("strong", { class: "tw-wo-name" }, name),
          typeChip({ color: typeColor(r.type), text: sizeText(r, 1, rowKm(r)) }),
          p && p.est_duration_sec && !r.lines ? h("span", { class: "small muted" }, fmtDuration(p.est_duration_sec)) : null,
          pending ? h("span", { class: "tag warn small", dataset: { role: "not-on-garmin" } }, t("calendar.legend.not_on_garmin")) : null,
          h("button", { type: "button", class: "btn small tw-open", dataset: { action: "open-day" }, onclick: () => openEntry && openEntry(e) }, t("this_week.open_day"))),
        r.note ? h("p", { class: "small muted tw-note" }, r.note) : null,
        e.strength ? h("p", { class: "small muted" }, t("this_week.strength", { name: e.strength })) : null,
        body);
    };
    return h("div", null, grouped(todays, (r) => r.date).map((legs) => {
      if (legs.length < 2) return article(legs[0], false);
      return h("div", { class: "tw-multi-today", dataset: { multisport: "", multi: legs[0].multi.id } },
        h("div", { class: "tw-wo-head row tight" }, slotTag(legs[0].slot), h("strong", null, wholeName(legs)),
          h("span", { class: "small muted" }, aboutText(legs[0].multi && legs[0].multi.seconds)),
          wholePending(legs) ? h("span", { class: "tag warn small", dataset: { role: "not-on-garmin" } }, t("calendar.legend.not_on_garmin")) : null),
        legs.map((r) => article(r, true)));
    }));
  }

  /** Whether a session's km belong in the week's km line: its sport counts distance. */
  const inKm = (r) => totalsInKm(sportInfo(sportOf(r)));

  /** With several sports (or one that counts hours): each one that isn't in km, on its own in the header
   *  ("2 sessions · 50 min"; "2 sessions · 4800 m · 1500 m done" for a distance in its own unit). */
  function sportTotals(week) {
    if ((!multiSport() && !timedAlone()) || !week) return null;
    return (week.sports || []).filter((x) => enabledSports().includes(x.sport) && !totalsInKm(sportInfo(x.sport)) && (x.workouts || x.done_sessions))
      .map((x) => h("span", { class: "tw-sport small", dataset: { multisport: "", sport: x.sport }, title: sportName(x.sport) }, sportMark(x.sport), " ",
        [x.workouts ? t("calendar.week.sessions", { count: x.workouts }) : null, ownTotal(x.total) ? (x.workouts ? ownTotal(x.total) : null) : x.time_sec ? fmtDuration(x.time_sec) : null,
          !x.done_sessions ? null : ownTotal(x.done_total) ? t("calendar.week.done", { km: ownTotal(x.done_total) }) : t("this_week.sport_done", { count: x.done_sessions })].filter(Boolean).join(" · ")));
  }

  function draw() {
    if (!last) return;
    const { rows, week, monday } = last;
    const kmRows = rows.filter(inKm);
    const planned = kmRows.reduce((s, r) => s + (rowKm(r) || 0), 0);
    const inPast = kmRows.filter((r) => r.date < last.day).reduce((s, r) => s + (rowKm(r) || 0), 0);
    const sessions = multiSport() ? rows.filter((r) => measuresKm(sportInfo(sportOf(r))) && inKm(r)).length
      : timedAlone() ? 0 : rows.length;     // the km line's
    const label = week && (week.label || week.phase);
    // QoL-18: once activities were read, "done" (every run of the week, linked or not) replaces "in days already past"
    const doneMode = !!(week && (week.done_km > 0 || (state.garminStatus && state.garminStatus.last_activities_read)));
    const done = doneMode ? (week.done_km || 0) : 0;
    const shown = doneMode ? done : inPast;
    const share = planned > 0 ? Math.max(0, Math.min(100, Math.round((shown / planned) * 100))) : 0;
    const kmLine = doneMode
      ? (sessions ? t("this_week.km_done_line", { planned: fmtKm(planned), done: fmtKm(done) }) : (done > 0 ? t("this_week.done_only", { done: fmtKm(done) }) : t("this_week.nothing_planned")))
      : sessions
        ? t("this_week.km_line", { planned: fmtKm(planned), past: fmtKm(inPast) })
        : t("this_week.nothing_planned");
    const others = sportTotals(week);
    const quiet = !sessions && !done && others && others.length;                  // no km to speak of, but not an empty week
    render(box, h("section", { class: ["this-week", collapsed && "collapsed"], dataset: { role: "this-week" }, "aria-label": t("this_week.title") },
      h("header", { class: "tw-head" },
        h("h2", null, t("this_week.title"), " ", h("span", { class: "muted tw-range" }, `${fmtDate(monday, "short")} – ${fmtDate(addDays(monday, 6), "short")}`)),
        label ? h("span", { class: "tag tw-label", dataset: { role: "week-label" } }, label) : null,
        quiet ? null : h("span", { class: "tw-km", dataset: { role: "km" } }, kmLine),
        sessions && planned > 0
          ? h("span", { class: "tw-meter", role: "img", dataset: { role: "meter", share: String(share) },
            "aria-label": doneMode ? t("this_week.meter_done", { done: fmtKm(done), planned: fmtKm(planned) }) : t("this_week.meter", { past: fmtKm(inPast), planned: fmtKm(planned) }),
            title: t(wording(doneMode ? "this_week.done_help" : "this_week.past_help")) }, h("span", { style: { width: `${share}%` } }))
          : null,
        others,
        (sessions || quiet) && week && week.time_sec ? h("span", { class: "small muted" }, t("this_week.time", { value: fmtDuration(week.time_sec) })) : null,
        h("button", { type: "button", class: "btn small tw-toggle", dataset: { action: "toggle-this-week" }, "aria-expanded": collapsed ? "false" : "true",
          onclick: () => { collapsed = !collapsed; writeCollapsed(collapsed); draw(); } }, t(collapsed ? "this_week.show" : "this_week.hide"))),
      week && week.note ? h("p", { class: "tw-note", dataset: { role: "week-note" } }, h("b", null, t("this_week.note"), ": "), week.note) : null,
      status.el,
      last.failed ? h("p", { class: "small muted", dataset: { role: "week-failed" } }, t("this_week.failed")) : null,
      collapsed ? null : h("div", { class: "tw-body" },
        h("div", { class: "tw-today", dataset: { role: "today" } }, h("h3", null, t("this_week.today"), " ", h("span", { class: "muted" }, fmtDate(last.day, "day"))), todayBlock()),
        h("div", { class: "tw-week", dataset: { role: "week" } },
          h("h3", null, t("this_week.days")),
          h("ol", { class: "tw-days" }, WEEKDAYS.map((_, i) => dayRow(addDays(monday, i), i))),
          h("p", { class: "small muted" }, t(wording(doneMode ? "this_week.done_help" : "this_week.past_help")))))));
  }

  // ---------------------------------------------------------------- start
  const offs = [
    on("workspace", refresh),
    on("garmin", () => { draw(); refresh(); }),   // the dots follow the Sync count; a read changes which days can be "missed"
    on("readonly", () => draw()),
  ];
  const dayWatch = setInterval(() => { if (last && last.day !== today()) refresh(); }, 60000);
  refresh();
  return {
    refresh,
    unmount() {
      offs.forEach((off) => off());
      status.unmount();
      clearTimeout(timer);
      clearInterval(dayWatch);
      seq += 1;
    },
  };
}
