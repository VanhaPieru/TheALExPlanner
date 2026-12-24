// Calendar (home), WP9: the month view (default) and the week view on FullCalendar (vendored), sessions as chips that
// show their own name and km (D-W99: GET /api/calendar?resolved=true) coloured by type, a weekly totals column
// (km, time, sessions, quality sessions: GET /api/weeks, D-W92) with the week label typed by hand (D-W94), drag and
// drop (move; Ctrl-drag copies; a frozen session dropped on today or later is a catch-up move, D-W88), multi-select
// (Ctrl/Cmd-click, Shift-click a range) with bulk move, copy and delete, keyboard (arrows, Alt+arrows move,
// Ctrl+C / Ctrl+V, Delete, Esc), the day editor (day-editor.js), the "not on Garmin yet" dot (QoL-4) and issue badges.
// The library sidebar: a workout dragged onto a day opens the day editor on it; a plan dragged onto a date opens the
// apply dialog anchored there (WP10). Applied plans: highlight one, then shift or move it, update it from its plan
// (D-W185), save its edits back to the plan or remove it (plan-actions.js). Phases (WP11): the totals of each phase run in view, also in the week dialog
// and the week cell's tooltip (GET /api/weeks/phases). WP10c: a day may hold several sessions (D-W188), shown as
// several chips in the server's order (AM, any time, PM, D-W190) with a small AM / PM tag; paste and drop just add.
// The Tier B items come later. WP17 M8 (user-guide.md#multisport-and-race-day): the legs of a multisport session are
// one chip (the whole, then a line per leg): one drag, one selection, one tab stop; a click on a leg's line opens that
// leg.
// WP17 (sports/README.md#sizes-and-week-totals, #rules-for-every-sport): with two or more sports each chip has its
// sport's mark, the workouts library follows a sport switch and the week column and the phases count each sport on its
// own line.

import { h, render, loadScript } from "../components/dom.js";
import { t, language, enumLabel, fmtKm, fmtDate, fmtDateTime, fmtDuration, isoDate, parseDate } from "../i18n.js";
import * as api from "../api.js";
import { state, on, typeColor, typeByKey, workoutById, entryById, planById, cachedGet, issuesFor, refreshGarminPending, pickableWorkouts, enabledSports, multiSport, sportOf, sportInfo } from "../state.js";
import { applyChipColor, chipVars, legend } from "../components/chips.js";
import { libraryList } from "../components/library-list.js";
import { openDialog, confirmDialog, unsavedIn, toast } from "../components/dialog.js";
import { textInput, textArea } from "../components/inputs.js";
import { field } from "../components/fields.js";
import { openDayEditor, shortName, slotTag } from "./day-editor.js";
import { sizeText, chipName, hasPace, timedAlone, totalsInOwnUnit, ownTotal } from "../sports/index.js";
import { mountThisWeek } from "./this-week.js";
import { openApplyDialog, openShiftDialog, openSaveBackDialog, openUpdateFromPlanDialog, removeAppliedPlan, openFromCalendarDialog, finalRace } from "./plan-actions.js";
import { mountVolumeChart } from "./volume-chart.js";            // Tier B QoL-8: the season volume chart above the calendar
import { mountPrintButton } from "./print-plan.js";              // Tier B QoL-13: the "Print…" button under the calendar
import { findReplaceButton } from "./find-replace.js";            // Tier B: QoL-10
import { copyPlanButton } from "./copy-plan.js";                  // Tier B: QoL-12
import { marker as changeMarker } from "./pace-history.js";  // QoL-16: the marker of a dated change's first day
import { doneMark, dayDone, weekdayName, shiftText, doneTip, doneHeadline, activityTypeName, hoursMinutes, paceWithUnit, paceOf, clock } from "./done.js";   // QoL-18
import { activitySection } from "./planned-done.js";               // Fix pack 1: the popup of a run no session took
import { checkbox, numberInput } from "../components/inputs.js";
import { sportSwitch, sportMark, sportName, wording } from "./sports-common.js";
import { markMultiSport } from "./common.js";
import { calendarLegs, grouped, wholeName, aboutText, deleteQuestion } from "./legs.js";

export const FULLCALENDAR = "vendor/fullcalendar-6.1.20/index.global.min.js";
/** Route param view=week|month (e.g. #/calendar?date=2026-11-15&view=week). */
const VIEWS = { month: "dayGridMonth", week: "dayGridWeek" };
const viewOf = (route) => VIEWS[route.query.view] || VIEWS.month;

const todayIso = () => isoDate(new Date());
const addDays = (iso, n) => { const d = parseDate(iso); d.setDate(d.getDate() + n); return isoDate(d); };
const mondayOf = (iso) => { const d = parseDate(iso); d.setDate(d.getDate() - ((d.getDay() + 6) % 7)); return isoDate(d); };
// D-W108 amended (Nov 7, 2026): the same rule as the Sync count (garmin_sync.pending): on Garmin in this version,
// on this date and under this name. A session only moved to another date is "not on Garmin yet" too. One that was a leg
// when it was sent (`multi_hash`) isn't on Garmin as it is now.
const onGarmin = (r) => {
  const g = r.garmin, snap = g && g.pushed_snapshot;
  return !!(g && g.workout_id && r.hash && g.pushed_hash === r.hash && !g.multi_hash && snap && snap.date === r.date && snap.name === r.name);
};
const isTyping = (el) => !!el && (el.isContentEditable || ["INPUT", "TEXTAREA", "SELECT"].includes(el.tagName));
const undoToast = (message) => toast(message, { kind: "ok", action: { labelKey: "undo.undo", onClick: () => window.alex && window.alex.undo() } });

/** A session's km on the calendar: a frozen session keeps its snapshot's. */
function entryKm(e) {
  if (e.frozen && e.frozen_snapshot && e.frozen_snapshot.km !== null && e.frozen_snapshot.km !== undefined) return e.frozen_snapshot.km;
  return e.km;
}

// QoL-18 (Q6): the grey chips of other sports (a ride, a walk) are off until asked for; a per-viewer preference
const OTHER_KEY = "alex.calendar.showOther";
const readShowOther = () => { try { return localStorage.getItem(OTHER_KEY) === "1"; } catch (e) { return false; } };
const writeShowOther = (v) => { try { localStorage.setItem(OTHER_KEY, v ? "1" : "0"); } catch (e) { /* this session only */ } };

/** The days open now (closed when the calendar page goes away). */
const openDialogs = new Set();

/** Open the day editor and keep track of it; the editor's own result needs no handling (the workspace refreshes). */
function editDay(o) {
  const dlg = openDayEditor(o);
  openDialogs.add(dlg);
  const leave = () => { if (!unsavedIn(dlg.dialog)) dlg.close(null); };           // (else the router asks first)
  window.addEventListener("hashchange", leave);
  window.addEventListener("popstate", leave);
  dlg.then((res) => {
    window.removeEventListener("hashchange", leave);
    window.removeEventListener("popstate", leave);
    openDialogs.delete(dlg);
    if (res && res.open) { const e = entryById(res.open); if (e) editDay({ entry: e }); }      // WP17 M8: another leg
    else if (res && res.then) editDay({ then: res.then });                        // "+ Then…": the next leg
    else if (res && res.deleted) undoToast(t("calendar.deleted", { count: res.count || 1 }));
    else if (res && res.saved && res.add) editDay({ date: res.add });            // "+ Add session": a double (WP10c)
    else if (res && res.saved) toast(t("calendar.saved_day", { date: fmtDate(res.saved.date, "short") }), { kind: "ok" });
    else if (res && res.unfrozen) editDay({ entry: res.unfrozen });
  });
  return dlg;
}
export const openDayView = (entry) => editDay({ entry });

export async function mount(el, route) {
  const sidebar = h("aside", { class: "sidebar" });
  const calBox = h("div", { class: "calendar-box", id: "calendar" });
  const weekCol = h("div", { class: "week-col", "aria-label": t("calendar.week.column") });
  const wrap = h("div", { class: "cal-wrap" }, calBox, weekCol);
  const selBar = h("div", { class: "selbar", hidden: true, role: "toolbar", "aria-label": t("calendar.selection.label") });
  const legendBox = h("div");
  const instancesBox = h("div", { dataset: { role: "applied-plans" } });
  const phasesBox = h("div", { dataset: { role: "phases" } });
  const volumeBox = h("section", { class: "volume-panel", dataset: { role: "volume-chart" } });
  const printBox = h("div", { class: "cal-tools" });
  const thisWeekBox = h("div", { class: "this-week-box" });        // QoL-9 "This week" panel with the Garmin status (QoL-14)
  const frBtn = findReplaceButton();                               // Tier B buttons: they follow the read-only state
  const copyBtn = copyPlanButton();                                // after mount too (fix pack 2 m19)
  render(el, h("div", { class: "page" },
    sidebar,
    h("section", { class: "panel calendar-panel" }, thisWeekBox, volumeBox,
      h("div", { class: "tierb-tools", dataset: { role: "find-replace-tools" } }, frBtn), selBar, wrap, printBox, legendBox,
      h("p", { class: "small muted" }, t("calendar.help"), " ", t("quick_add.calendar_hint")),
      h("section", { class: "phases-panel" }, h("h2", null, t("calendar.phase.title")), phasesBox))));

  // ---------------------------------------------------------------- sidebar: workouts library, applied plans
  const workoutsList = libraryList({
    titleKey: "calendar.library.workouts", searchKey: "calendar.library.search", dragKind: "workout",
    onSelect: (id) => { location.hash = `#/workouts/${encodeURIComponent(id)}`; },
  });
  const plansList = libraryList({
    titleKey: "calendar.library.plans", searchKey: "calendar.library.search_plans", dragKind: "plan",
    onSelect: (id) => { location.hash = `#/plans/${encodeURIComponent(id)}`; },
  });
  // the applied plans (and the highlighted one's actions) first: they stay in view at 1920 × 1080 (wave 2b fix pack)
  const paletteSport = sportSwitch({ screen: "palette", onChange: () => drawSidebar() });      // WP17: two or more sports
  render(sidebar,
    h("div", { class: "panel" }, h("h2", null, t("calendar.library.applied")), instancesBox),
    h("div", { class: "panel" }, h("h2", null, t("calendar.library.workouts")), h("p", { class: "small muted" }, t("calendar.library.drag_hint")), paletteSport.el, workoutsList.el),
    h("div", { class: "panel", dataset: { role: "plan-library" } }, h("h2", null, t("calendar.library.plans")), h("p", { class: "small muted" }, t("calendar.library.plan_hint")), plansList.el,
      h("div", { class: "row tierb-plan-tools" }, copyBtn)));

  const instanceActions = (r) => {
    const live = !r.instance.removed && !state.readOnly;
    const b = (key, action, fn, kind) => h("button", { type: "button", class: ["btn", "small", kind], dataset: { action }, disabled: !live && action !== "save-back", onclick: fn }, t(key));
    const shift = r.instance.day_shift || 0;
    return h("div", { class: "instance-actions", dataset: { role: "instance-actions" } },
      h("p", { class: "small muted" }, t(r.final_race_date ? "calendar.instance.summary_race" : "calendar.instance.summary_start", {
        date: fmtDate(r.final_race_date || r.first_date || r.instance.anchor_date, "short"), shift: shift > 0 ? `+${shift}` : shift < 0 ? `−${-shift}` : "0",
        count: r.future_entries })),
      r.instance.removed ? h("p", { class: "small muted" }, t("calendar.instance.removed", { date: fmtDate(r.instance.removed, "short") })) : null,
      h("div", { class: "row tight" },
        b("calendar.instance.shift", "shift", () => openShiftDialog(r)),
        // D-W185: enabled when the plan has changes that aren't on the future days; the preview is a read, so a
        // read-only window may open it too
        h("button", { type: "button", class: "btn small", dataset: { action: "update-from-plan" }, disabled: r.instance.removed || !r.plan_changed,
          title: r.plan_changed ? null : t("calendar.instance.update_none"), onclick: () => openUpdateFromPlanDialog(r) }, t("calendar.instance.update")),
        b("calendar.instance.save_back", "save-back", () => openSaveBackDialog(r)),
        b("calendar.instance.remove", "remove", () => removeAppliedPlan(r), "danger"),
        h("a", { class: "btn small", href: `#/calendar?date=${cal ? isoDate(cal.getDate()) : ""}`, dataset: { action: "unhighlight" } }, t("calendar.instance.unhighlight"))));
  };
  const drawSidebar = async () => {
    paletteSport.refresh();
    markMultiSport(wrap);                                       // the week column needs taller weeks then
    const only = paletteSport.value();
    workoutsList.setItems(pickableWorkouts().filter((w) => !only || sportOf(w) === only).map((w) => ({ id: w.id, name: w.name, color: typeColor(w.type), tag: typeByKey(w.type) ? typeByKey(w.type).name : null })));
    plansList.setItems((state.ws.plans || []).filter((p) => !p.archived).map((p) => {
      const fr = finalRace(p);
      return { id: p.id, name: p.name, tag: t("plans.weeks_short", { count: p.weeks }), badge: p.draft ? t("plans.draft") : null,
        sub: fr ? t("calendar.library.plan_race", { weekday: enumLabel("weekday", fr.weekday) }) : t("calendar.library.plan_start") };
    }));
    try {
      const rows = await cachedGet("/api/calendar/instances");
      const shown = rows.filter((r) => !r.instance.removed || r.instance.id === highlight);
      render(instancesBox, shown.length ? h("ul", { class: "list small applied-list" }, shown.map((r) => h("li", { class: [r.instance.id === highlight && "sel"], dataset: { instance: r.instance.id } },
        h("a", { href: `#/calendar?instance=${encodeURIComponent(r.instance.id)}&date=${r.first_date || ""}`, "aria-current": r.instance.id === highlight ? "true" : null }, r.plan_name),
        " ", h("span", { class: "muted" }, r.final_race_date ? fmtDate(r.final_race_date, "short") : (r.first_date ? fmtDate(r.first_date, "short") : "")),
        r.instance.id === highlight ? instanceActions(r) : null))) : h("p", { class: "small muted" }, t("calendar.no_applied")));
    } catch (e) { e.handled = true; }
    const used = [...new Set((state.ws.workouts || []).map((w) => w.type))];
    render(legendBox, legend((state.ws.types || []).filter((tp) => used.includes(tp.key) || state.ws.types.some((x) => x.speed_type === tp.key && used.includes(x.key)))
      .map((tp) => ({ color: tp.color, label: tp.name }))),
    h("div", { class: "legend" }, multiSport() ? h("span", { class: "legend-sports", dataset: { multisport: "" } },
      enabledSports().map((k) => h("span", null, sportMark(k), " ", sportName(k)))) : null,
      h("span", null, "🔒 ", t("calendar.legend.frozen")),
      state.garminPending !== null ? h("span", null, h("span", { class: "dot-legend" }), t("calendar.legend.not_on_garmin")) : null,
    // QoL-18: what the chip marks mean, and the switch for the other sports (once activities have been read)
    state.garminStatus && state.garminStatus.last_activities_read ? [
      h("span", { dataset: { role: "marks-legend" } }, doneMark("done"), " ", doneMark("short"), " ", doneMark("long"), " ", doneMark("missed"), " ", t(wording("calendar.legend.marks"))),
      h("span", { class: "show-other", dataset: { role: "show-other" } }, checkbox({ checked: showOther, labelKey: "calendar.show_other", onChange: (v) => { showOther = v; writeShowOther(v); cal.refetchEvents(); } }).el)] : null));
  };

  // ---------------------------------------------------------------- data: sessions (resolved) and weeks
  await loadScript(FULLCALENDAR);
  const FC = window.FullCalendar;
  let highlight = route.query.instance || null;
  let resolved = new Map();            // id -> the session with {name, type, hash}
  let weeks = new Map();               // Monday -> /api/weeks row
  let showOther = readShowOther();     // QoL-18: grey chips of non-run activities
  let phases = [];                     // GET /api/weeks/phases: the phase runs in view (each whole, WP11)
  const selected = new Set();
  let lastClicked = null;
  let hoverDate = null;
  let clipboard = [];
  let chipLegs = new Map();            // a joined chip's id (its first leg) -> the ids of all its legs
  /** The sessions with all the legs of the joined ones, also those outside the weeks on screen. */
  const withLegs = (ids) => ids.flatMap((id) => {
    const legs = calendarLegs.legs(entryById(id));
    return legs.length ? legs.map((e) => e.id) : [id];
  });

  const events = (info, success, failure) => {
    const from = isoDate(info.start);
    const to = isoDate(info.end);
    Promise.all([
      api.get("/api/calendar", { query: { from, to, resolved: "true" } }),
      api.get("/api/weeks", { query: { from, to } }),
      api.get("/api/weeks/phases", { query: { from, to } }).catch((e) => { e.handled = true; return []; }),
      // QoL-18: the activities read from Garmin (the cache, no Garmin call): the extras and, if asked, the other sports
      api.get("/api/activities", { query: { from, to: addDays(to, -1) } }).catch((e) => { e.handled = true; return []; }),
    ]).then(([rows, wk, ph, acts]) => {
      resolved = new Map(rows.map((r) => [r.id, r]));
      weeks = new Map(wk.map((w) => [w.week_start, w]));
      phases = ph;
      drawPhases();
      // the server answers each day's sessions in their order (slot, then id: D-W190); `order` keeps it on the grid
      const titleOf = (r) => { const w = workoutById(r.workout); return chipName(shortName(r.name), r) || (w ? w.name : r.workout); };
      const propsOf = (r) => ({ km: entryKm(r), size: sizeText(r, 1, entryKm(r)), color: typeColor(r.type), frozen: !!r.frozen,
        instance: r.from_plan ? r.from_plan.instance : null, hash: r.hash, pushed: r.garmin ? r.garmin.pushed_hash : null, note: r.note || "",
        slot: r.slot || null, status: r.actual_status || null, actual: r.actual || null, sport: r.sport, pool: r.pool || null, date: r.date });
      const chips = grouped(rows.filter((r) => r.date < to), (r) => r.date);
      chipLegs = new Map(chips.filter((legs) => legs.length > 1).map((legs) => [legs[0].id, legs.map((r) => r.id)]));
      const sessions = chips.map((legs, i) => ({
        id: legs[0].id, start: legs[0].date, allDay: true, title: legs.length > 1 ? wholeName(legs) : titleOf(legs[0]),
        extendedProps: { ...propsOf(legs[0]), order: i,
          ...(legs.length > 1 ? { frozen: legs.every((r) => r.frozen), total: aboutText(legs[0].multi && legs[0].multi.seconds),
            legs: legs.map((r) => ({ id: r.id, title: titleOf(r), ...propsOf(r) })) } : {}) },
      }));
      // a run no session took (dashed chip) and, when shown, another sport (small grey chip): after the day's sessions
      const others = (acts || []).filter((a) => a.status === "extra" || (a.status === "other" && showOther)).map((a, i) => ({
        id: `act_${a.id}`, start: String(a.start_local || "").slice(0, 10), allDay: true, startEditable: false, durationEditable: false,
        title: activityTitle(a), extendedProps: { activity: a, order: 100000 + i },
      }));
      // a run that counts for a session of another day (a day late or early): its own day shows it too, naming that session
      const moved = (acts || []).map((a) => ({ a, day: String(a.start_local || "").slice(0, 10), entry: a.status === "linked" ? resolved.get(a.entry) || entryById(a.entry) : null }))
        .filter(({ day, entry }) => entry && entry.date !== day).map(({ a, day, entry }, i) => ({
          id: `act_${a.id}`, start: day, allDay: true, startEditable: false, durationEditable: false,
          title: t("done.moved_chip", { what: activityTitle(a), day: weekdayName(entry.date) }), extendedProps: { activity: a, movedFrom: entry, order: 50000 + i },
        }));
      success([...sessions, ...moved, ...others]);
    }).catch((e) => { e.handled = e.handled || e.kind === "network"; failure(e); });
  };

  /** A strength session and the like: an extra activity of one of the sports in use that records no distance. */
  const noDistance = (a) => !a.distance_m && !!a.sport;
  /** An activity's sport (rows name theirs once two are in use); null when it isn't one of those. */
  const activitySport = (a) => a.sport || (a.status === "other" || multiSport() ? null : enabledSports()[0]);
  /** What it did isn't told in km: it has none, or its sport counts another unit. */
  const byHeadline = (a) => noDistance(a) || (!!activitySport(a) && totalsInOwnUnit(sportInfo(activitySport(a))));
  /** An activity's pace, for a sport whose pace says something. */
  const activityPace = (a) => {
    const sport = activitySport(a);
    return !sport || hasPace(sportInfo(sport)) ? paceWithUnit(paceOf((a.distance_m || 0) / 1000, a.duration_s)) : "";
  };
  /** "Run · 6.2 km" for a run no session took, "Ride · 1:05" for another sport (or one without a distance). */
  const activityTitle = (a) => (a.status !== "other" && !noDistance(a) && byHeadline(a)
    ? t("done.other_chip", { type: activityTypeName(a.type), time: doneHeadline(a, activitySport(a)) })
    : a.status === "other" || noDistance(a)
    ? t("done.other_chip", { type: activityTypeName(a.type), time: noDistance(a) ? fmtDuration(a.duration_s) : hoursMinutes(a.duration_s) })
    : t("done.extra_chip", { type: activityTypeName(a.type), km: fmtKm((a.distance_m || 0) / 1000) }));
  const activityTip = (a) => [a.name, fmtDateTime(String(a.start_local || "").replace(" ", "T")),
    byHeadline(a) ? doneHeadline(a, activitySport(a)) : [fmtKm((a.distance_m || 0) / 1000, 2), activityPace(a)],
    a.status === "extra" ? t("done.extra_tip") : null].flat().filter(Boolean).join(" · ");
  /** What a run done on another day than its session was for: "a day late · for the session of Fri, Dec 18: GA 13 km …". */
  const movedTip = (a, entry) => {
    const w = workoutById(entry.workout);
    return [activityTip(a), shiftText(entry.actual && entry.actual.shift_days),
      t("done.moved_tip", { date: fmtDate(entry.date, "day"), name: [chipName(shortName(entry.name), entry) || (w ? w.name : entry.workout), sizeText(entry, 1, entryKm(entry))].filter(Boolean).join(" · ") })].filter(Boolean).join(" · ");
  };

  let view = viewOf(route);
  let flashWeek = null;                // a week the volume chart jumped to: its totals cell flashes once (QoL-8)
  const FLASH_MS = 1800;
  const volume = mountVolumeChart(volumeBox, { onSelect: (monday) => { flashWeek = { monday, at: Date.now() }; cal.gotoDate(parseDate(monday)); scheduleLayout(); } });
  mountPrintButton(printBox, { getView: () => ({ from: isoDate(cal.view.currentStart), to: addDays(isoDate(cal.view.currentEnd), -1), type: view === VIEWS.week ? "week" : "month" }) });
  const cal = new FC.Calendar(calBox, {
    initialView: view,
    initialDate: route.query.date || todayIso(),
    locale: language(),                            // QoL-17: day and month names come from Intl (fr-CA); texts below from t()
    firstDay: 1,                                   // weeks are Mon-Sun (D-W33): the totals column follows them
    height: "auto",
    fixedWeekCount: false,
    editable: !state.readOnly,
    eventStartEditable: !state.readOnly,
    eventDurationEditable: false,
    eventInteractive: true,
    droppable: !state.readOnly,
    dropAccept: ".lib-item",
    selectable: false,
    dayMaxEvents: false,
    headerToolbar: { left: "title", center: "", right: "prev,today,next dayGridMonth,dayGridWeek" },
    buttonText: { today: t("calendar.today"), month: t("calendar.view.month"), week: t("calendar.view.week") },
    buttonHints: { prev: t("calendar.prev"), next: t("calendar.next"), today: t("calendar.today") },
    events,
    eventOrder: "order",
    eventContent: (arg) => {
      const act = arg.event.extendedProps.activity;
      if (act) return { domNodes: [h("span", { class: "chip-text" }, act.sport ? [sportMark(act.sport), " "] : null, arg.event.title)] };
      const slot = slotTag(arg.event.extendedProps.slot);
      if (arg.event.extendedProps.legs) return { domNodes: joinedContent(arg.event, slot) };
      const mark = sportMark(arg.event.extendedProps.sport);
      const nodes = [h("span", { class: "chip-text" }, mark, mark ? " " : null, slot, slot ? " " : null, arg.event.title, " ", h("span", { class: "km" }, arg.event.extendedProps.size), doneMark(arg.event.extendedProps.status, dayDone(arg.event.extendedProps.date, arg.event.extendedProps.actual)))];
      if (view === VIEWS.week && arg.event.extendedProps.note) nodes.push(h("span", { class: "chip-note small" }, arg.event.extendedProps.note));
      return { domNodes: nodes };
    },
    eventClassNames: (arg) => arg.event.extendedProps.activity
      ? ["chip", "chip-activity", arg.event.extendedProps.movedFrom ? "moved" : arg.event.extendedProps.activity.status === "other" ? "other" : "extra"]
      : ["chip", arg.event.extendedProps.legs && "legs", arg.event.extendedProps.frozen && "frozen", arg.event.extendedProps.status === "missed" && "missed", highlight && arg.event.extendedProps.instance === highlight && "plan-hl"].filter(Boolean),
    eventDidMount: (arg) => {
      const act = arg.event.extendedProps.activity;
      if (act) {                                   // an extra or other activity: not a session (no selection, no drag)
        arg.el.dataset.activity = String(act.id);
        const from = arg.event.extendedProps.movedFrom;
        if (from) { arg.el.dataset.movedFrom = from.id; applyChipColor(arg.el, typeColor(from.type || (workoutById(from.workout) || {}).type)); }
        arg.el.title = from ? movedTip(act, from) : activityTip(act);
        arg.el.setAttribute("aria-label", `${fmtDate(arg.event.startStr)}: ${arg.el.title}`);
        return;
      }
      arg.el.dataset.entry = arg.event.id;
      if (arg.event.extendedProps.legs) {
        arg.el.dataset.multisport = "";
        arg.el.style.setProperty("--chip-bg", chipVars(arg.event.extendedProps.color)["--chip-bg"]);      // the bar: leg 1's
        arg.el.title = joinedTip(arg.event);
        arg.el.setAttribute("aria-label", `${fmtDate(arg.event.startStr)}: ${arg.el.title}`);
        decorateChip(arg.el);
        return;
      }
      applyChipColor(arg.el, arg.event.extendedProps.color);
      arg.el.title = `${multiSport() ? `${sportName(sportOf(arg.event.extendedProps))} · ` : ""}${arg.event.extendedProps.slot ? `${t(`slot.${arg.event.extendedProps.slot}`)} · ` : ""}${[arg.event.title, arg.event.extendedProps.size].filter(Boolean).join(" · ")}${arg.event.extendedProps.frozen ? ` · ${t("frozen.badge")}` : ""}${arg.event.extendedProps.note ? ` · ${arg.event.extendedProps.note}` : ""}${arg.event.extendedProps.status ? ` · ${doneTip(arg.event.extendedProps.status, arg.event.extendedProps.actual, arg.event.extendedProps.km, arg.event.extendedProps.size, hasPace(sportInfo(sportOf(arg.event.extendedProps))), sportOf(arg.event.extendedProps), arg.event.extendedProps)}` : ""}`;
      arg.el.setAttribute("aria-label", `${fmtDate(arg.event.startStr)}: ${arg.el.title}`);
      decorateChip(arg.el);
    },
    dayCellClassNames: (arg) => (isoDate(arg.date) < todayIso() ? ["past"] : []),
    dayCellDidMount: (arg) => { arg.el.addEventListener("mouseenter", () => { hoverDate = isoDate(arg.date); }); },
    datesSet: (arg) => { view = arg.view.type; volume.setRange(isoDate(arg.start), isoDate(arg.end)); scheduleLayout(); },
    eventsSet: () => scheduleLayout(),
    eventClick: (info) => {
      info.jsEvent.preventDefault();
      const from = info.event.extendedProps.movedFrom;       // done for another day's session: open that one (its Done section)
      if (from) { editDay({ entry: entryById(from.id) || from }); return; }
      if (info.event.extendedProps.activity) { openActivity(info.event.extendedProps.activity); return; }
      const id = info.event.id;
      const ev = info.jsEvent;
      if (ev.ctrlKey || ev.metaKey) { toggle(id); return; }
      if (ev.shiftKey && lastClicked) { rangeTo(id); return; }
      lastClicked = id;
      if (selected.size) clearSelection();
      const line = ev.target && ev.target.closest ? ev.target.closest("[data-leg]") : null;     // a leg of a joined chip
      const entry = entryById(line ? line.dataset.leg : id);
      if (entry) editDay({ entry });
    },
    dateClick: (info) => {
      if (state.readOnly) return;
      hoverDate = info.dateStr;
      if (selected.size) { clearSelection(); return; }
      editDay({ date: info.dateStr });
    },
    eventDrop: (info) => onEventDrop(info),
    drop: (info) => {
      const el = info.draggedEl;
      const id = el && el.dataset.dragId;
      if (!id || state.readOnly) return;
      if (el.dataset.dragKind === "plan") openApplyDialog(planById(id), { date: info.dateStr });
      else editDay({ date: info.dateStr, workout: id });
    },
  });
  // ---------------------------------------------------------------- WP17 M8: the chip of a multisport session
  /** The whole's name and time, then a line per leg with its type's dot and its sport's mark. */
  function joinedContent(event, slot) {
    const p = event.extendedProps;
    const nodes = [h("div", { class: "chip-whole" }, slot, slot ? " " : null, h("span", { class: "chip-name" }, event.title),
      p.total ? [" ", h("span", { class: "km" }, p.total)] : null),
    h("div", { class: "chip-lines" }, p.legs.map((leg) => h("div", { class: "chip-leg", dataset: { leg: leg.id }, style: { "--leg-color": chipVars(leg.color)["--chip-bg"] } },
      h("span", { class: "chip-dot", "aria-hidden": "true" }), sportMark(leg.sport), h("span", { class: "chip-leg-name" }, leg.title), " ",
      h("span", { class: "km" }, leg.size), doneMark(leg.status, dayDone(leg.date, leg.actual)))))];
    if (view === VIEWS.week) nodes.push(p.legs.filter((leg) => leg.note).map((leg) => h("span", { class: "chip-note small" }, leg.note)));
    return [h("div", { class: "chip-text chip-legs" }, nodes)];
  }
  function joinedTip(event) {
    const p = event.extendedProps;
    const legText = (leg) => [`${multiSport() ? `${sportName(sportOf(leg))}: ` : ""}${[leg.title, leg.size].filter(Boolean).join(" ")}`, leg.note,
      leg.status ? doneTip(leg.status, leg.actual, leg.km, leg.size, hasPace(sportInfo(sportOf(leg))), sportOf(leg), leg) : null].filter(Boolean).join(" · ");
    return [p.slot ? t(`slot.${p.slot}`) : null, [event.title, p.total].filter(Boolean).join(" "), p.frozen ? t("frozen.badge") : null,
      p.legs.map(legText).join(" → ")].filter(Boolean).join(" · ");
  }

  // ---------------------------------------------------------------- chips: selection, issues, "not on Garmin yet"
  function decorateChip(chip) {
    const id = chip.dataset.entry;
    const r = resolved.get(id);
    chip.classList.toggle("selected", selected.has(id));
    chip.setAttribute("aria-pressed", selected.has(id) ? "true" : "false");
    const problems = withLegs([id]).flatMap((leg) => issuesFor("calendar", leg));
    chip.classList.toggle("issue", problems.length > 0);
    // a joined chip has one dot for the whole (leg 1's `multi` says whether it is on Garmin); a session alone, its own
    const there = () => (chipLegs.has(id) && r.multi ? r.multi.on_garmin || r.multi.plan_only : r.plan_only || onGarmin(r));
    const pending = state.garminPending !== null && r && !r.frozen && r.date >= todayIso() && !there();
    chip.classList.toggle("dirty", !!pending);
    if (!chip.dataset.baseTitle) chip.dataset.baseTitle = chip.title;
    const extra = [pending ? t("calendar.legend.not_on_garmin") : null, problems.length ? problems[0].message : null].filter(Boolean);
    chip.title = [chip.dataset.baseTitle, ...extra].join(" · ");
  }
  const decorateAll = () => {
    calBox.querySelectorAll(".fc-event[data-entry]").forEach(decorateChip);
    drawSelBar();
    drawTotals();
    drawPaceMarkers();
  };
  // QoL-16: a small "pace" marker in the date header of the day a planned pace change starts; its tooltip lists the
  // change ("VO2max 4:25 → 4:20 /km").
  function drawPaceMarkers() {
    const p = state.ws && state.ws.profile;
    calBox.querySelectorAll("td.fc-daygrid-day[data-date]").forEach((td) => {
      const top = td.querySelector(".fc-daygrid-day-top");
      if (!top) return;
      const old = top.querySelector(".pace-marker");
      const { text, title } = changeMarker(p, td.dataset.date) || {};
      if (old && old.title === title && old.textContent === text) return;
      if (old) old.remove();
      if (title) top.appendChild(h("span", { class: "pace-marker", title, "aria-label": title, dataset: { role: "pace-marker" } }, text));
    });
  }

  function toggle(id) {
    if (selected.has(id)) selected.delete(id); else selected.add(id);
    lastClicked = id;
    decorateAll();
  }
  function rangeTo(id) {
    const inside = new Set([...chipLegs.values()].flatMap((legs) => legs.slice(1)));
    const ids = [...resolved.values()].sort((a, b) => (a.date === b.date ? 0 : a.date < b.date ? -1 : 1)).map((r) => r.id).filter((i) => !inside.has(i));
    const a = ids.indexOf(lastClicked);
    const b = ids.indexOf(id);
    if (a < 0 || b < 0) { toggle(id); return; }
    ids.slice(Math.min(a, b), Math.max(a, b) + 1).forEach((i) => selected.add(i));
    decorateAll();
  }
  function clearSelection() { selected.clear(); decorateAll(); }

  // ---------------------------------------------------------------- the selection bar
  const daysIn = numberInput({ value: 1, min: 1, max: 366, integer: true, allowEmpty: false, ariaKey: "calendar.selection.days" });
  const daysBox = h("span", { class: "sel-days", dataset: { issues: "" } }, daysIn.el, h("span", { class: "field-issues" }));
  function drawSelBar() {
    selBar.hidden = selected.size === 0;
    if (selected.size === 0) return;
    const btn = (key, fn, action, kind) => h("button", { type: "button", class: ["btn", "small", kind], dataset: { action }, onclick: fn }, t(key));
    const moveBy = (sign) => { if (daysIn.valid()) bulkMove([...selected], sign * daysIn.get()); else daysIn.focus(); };
    render(selBar,
      h("strong", { class: "sel-count" }, t("calendar.selection.count", { count: withLegs([...selected]).length })),
      h("label", { class: "small" }, t("calendar.selection.move_by")), daysBox,
      btn("calendar.selection.earlier", () => moveBy(-1), "earlier"),
      btn("calendar.selection.later", () => moveBy(1), "later"),
      btn("calendar.selection.copy", () => { copySelection(); }, "copy"),
      btn("calendar.selection.save_plan", () => saveRangeAsPlan(), "save-plan"),
      btn("calendar.selection.delete", () => bulkDelete([...selected]), "delete", "danger"),
      btn("calendar.selection.clear", clearSelection, "clear"));
  }

  // ---------------------------------------------------------------- phases (WP11)
  const phaseOf = (monday) => phases.find((r) => r.week_starts.includes(monday)) || null;
  /** The sports of a week's or a phase's sums that are in use, in the profile's order. */
  const sportRows = (r) => ((r && r.sports) || []).filter((x) => enabledSports().includes(x.sport));
  /** A sport's size: its distance (in its own unit when it has one), or its time. */
  const sportSize = (x, digits = 0) => (x.total && x.total.unit === "km" ? fmtKm(x.km, digits) : ownTotal(x.total) || fmtDuration(x.time_sec));
  const sportText = (x, digits) => `${sportName(x.sport)}: ${sportSize(x, digits)} · ${t("calendar.week.sessions", { count: x.workouts })}`;
  const inDistance = (x) => !!x.total && (x.total.unit === "km" || !!ownTotal(x.total));
  /** Whether weeks and phases are told sport by sport: two or more, or one whose total isn't the km. */
  const bySport = () => multiSport() || timedAlone();
  const phaseLine = (r) => (bySport()
    ? [t("calendar.phase.totals_any", { weeks: r.weeks, quality: r.quality }), ...sportRows(r).map((x) => sportText(x))].join("; ")
    : t(wording("calendar.phase.totals"), { km: fmtKm(r.km, 0), weeks: r.weeks, sessions: r.workouts, quality: r.quality })
      + (r.time_sec ? ` · ${fmtDuration(r.time_sec)}` : ""));
  const phaseTotals = (r) => (bySport()
    ? h("div", { class: "phase-totals", dataset: { multisport: "" } }, t("calendar.phase.totals_any", { weeks: r.weeks, quality: r.quality }),
      sportRows(r).map((x) => h("div", { class: "phase-sport", dataset: { sport: x.sport } }, sportMark(x.sport), " ",
        `${sportSize(x)} · ${t("calendar.week.sessions", { count: x.workouts })}`)))
    : h("div", { class: "phase-totals" }, phaseLine(r)));
  function drawPhases() {
    render(phasesBox, phases.length ? h("ul", { class: "small phase-list" }, phases.map((r) => h("li", { dataset: { phase: r.phase, from: r.from } },
      h("b", null, r.phase), " ", h("span", { class: "muted" }, `${fmtDate(r.from, "short")} – ${fmtDate(r.to, "short")}`),
      phaseTotals(r))))
      : h("p", { class: "small muted" }, t("calendar.phase.none")));
  }

  // ---------------------------------------------------------------- week totals column
  let layoutQueued = false;
  function scheduleLayout() {
    if (layoutQueued) return;
    layoutQueued = true;
    requestAnimationFrame(() => requestAnimationFrame(() => { layoutQueued = false; decorateAll(); }));
  }
  function weekIssues(monday) {
    const end = addDays(monday, 6);
    const out = (state.issues || []).filter((i) => i.where && ((i.where.kind === "calendar" && i.where.id && (() => {
      const e = entryById(i.where.id);
      return e && e.date >= monday && e.date <= end;
    })()) || (i.where.kind === "week" && i.where.id === monday)));
    return out;
  }
  /** QoL-18: "38.2 km done in 5 sessions (6.2 km of it extra)" for a week with activities read; "" otherwise. */
  function doneLine(wk) {
    if (!(wk.done_km > 0)) return "";
    return t("calendar.week.done_title", { km: fmtKm(wk.done_km, 1), sessions: wk.done_sessions || 0 }) + (wk.extra_km > 0 ? ` ${t(wording("calendar.week.extra_title"), { km: fmtKm(wk.extra_km, 1) })}` : "");
  }
  /** A week's column with two or more sports (sports/README.md#sizes-and-week-totals): one line per sport with sessions
   * or activities that week, its size
   *  (distance or time), how many, and what is done; then the total time when there is more than one line. */
  function weekBySport(wk) {
    const rows = sportRows(wk);
    if (!rows.length) return h("span", { class: "wk-sessions", dataset: { multisport: "" } }, t("calendar.week.sessions", { count: 0 }));
    const seconds = rows.reduce((n, x) => n + x.time_sec, 0);
    const quality = rows.reduce((n, x) => n + x.quality, 0);
    return [rows.map((x) => h("div", { class: "wk-sport", dataset: { multisport: "", sport: x.sport }, title: [sportText(x, 1), x.quality ? t("calendar.week.quality", { count: x.quality }) : null,
      inDistance(x) && x.time_sec ? fmtDuration(x.time_sec) : null].filter(Boolean).join(" · ") },
    h("div", { class: "wk-sport-line" }, sportMark(x.sport), h("b", { class: "wk-km" }, sportSize(x)),
      x.workouts ? h("span", { class: "wk-n" }, t("calendar.week.count", { count: x.workouts })) : null),
    x.done_total && x.done_sessions ? h("div", { class: "wk-done", dataset: { role: "week-done" } }, t("calendar.week.done", { km: x.total && x.total.unit === "km" ? fmtKm(x.done_km, 0) : ownTotal(x.done_total) || fmtDuration(x.done_time_sec) })) : null)),
    h("span", { class: "wk-time", dataset: { multisport: "" } }, [rows.length > 1 && seconds ? t("calendar.week.total_time", { time: fmtDuration(seconds) }) : null,
      quality ? t("calendar.week.quality", { count: quality }) : null].filter(Boolean).join(" · "))];
  }
  function drawTotals() {
    const rows = [...calBox.querySelectorAll(".fc-daygrid-body tbody tr")];
    const header = calBox.querySelector(".fc-col-header");
    const base = wrap.getBoundingClientRect();
    const cells = [];
    if (header) {
      const r = header.getBoundingClientRect();
      cells.push(h("div", { class: "week-cell head", style: { top: `${r.top - base.top}px`, height: `${r.height}px` } }, t("calendar.week.column")));
    }
    for (const tr of rows) {
      const td = tr.querySelector("td[data-date]");
      if (!td) continue;
      const monday = td.dataset.date;
      const wk = weeks.get(monday) || { km: 0, time_sec: 0, workouts: 0, quality: 0 };
      const r = tr.getBoundingClientRect();
      const problems = weekIssues(monday);
      const text = wk.label || wk.phase || "";
      const run = phaseOf(monday);
      const flashAge = flashWeek && flashWeek.monday === monday ? Date.now() - flashWeek.at : FLASH_MS;
      const flash = flashAge < FLASH_MS;                 // the cells are redrawn often: the animation carries on where it was
      cells.push(h("div", {
        class: ["week-cell", problems.length && "has-issues", flash && "flash"], tabindex: "0", role: "button", dataset: { week: monday },
        title: [t("calendar.week.edit"), run ? `${t("calendar.phase.week_of", { phase: run.phase, n: run.week_starts.indexOf(monday) + 1, weeks: run.weeks })}: ${phaseLine(run)}` : null, wk.note, doneLine(wk)].filter(Boolean).join("\n"),
        "aria-label": `${t("calendar.week.of", { date: fmtDate(monday, "short") })}: ${bySport() ? sportRows(wk).map((x) => sportText(x)).join(", ")
          : `${fmtKm(wk.km, 0)}${wk.done_km > 0 ? `, ${t("calendar.week.done", { km: fmtKm(wk.done_km, 0) })}` : ""}`}`,
        style: { top: `${r.top - base.top}px`, height: `${r.height}px`, animationDelay: flash ? `-${flashAge}ms` : null },
        onclick: () => editWeek(monday),
        onkeydown: (ev) => { if (ev.key === "Enter" || ev.key === " ") { ev.preventDefault(); editWeek(monday); } },
      },
      bySport() ? weekBySport(wk) : [
        h("b", { class: "wk-km" }, fmtKm(wk.km, 0)),
        wk.done_km > 0 ? h("span", { class: "wk-done", dataset: { role: "week-done" } }, t("calendar.week.done", { km: fmtKm(wk.done_km, 0) })) : null,
        h("span", { class: "wk-sessions" }, t("calendar.week.sessions", { count: wk.workouts }), " · ", t("calendar.week.quality", { count: wk.quality })),
        h("span", { class: "wk-time" }, wk.time_sec ? `${fmtDuration(wk.time_sec)}` : "")],
      text || wk.note ? h("div", { class: "wk-foot" },
        h("div", { class: "wk-line" },
          text ? h("span", { class: ["wk-label", wk.label && "typed"], title: text }, text) : null,
          wk.note ? h("span", { class: "wk-note-icon", title: wk.note, "aria-label": `${t("calendar.week.note_icon")}: ${wk.note}`, dataset: { role: "week-note-icon" } }, "\u{1F4DD}") : null),
        wk.note ? h("span", { class: "wk-note-text", dataset: { role: "week-note" } }, wk.note.split(/\r?\n/)[0]) : null) : null,
      problems.length ? h("span", { class: "badge warn wk-issues", title: problems.map((p) => p.message).join("\n") }, String(problems.length)) : null));
    }
    render(weekCol, cells);
    weekCol.style.height = `${calBox.offsetHeight}px`;
  }
  const ro = new ResizeObserver(() => scheduleLayout());
  ro.observe(calBox);

  /** The week's label, phase and note typed by hand (D-W94, QoL-19). Blank = back to the plan's. */
  async function editWeek(monday) {
    const wk = weeks.get(monday) || {};
    const typed = (state.ws.calendar_weeks || []).find((w) => w.week_start === monday) || {};
    const label = textInput({ value: typed.label || "", maxlength: 80, ariaKey: "calendar.week.label", placeholder: typed.label ? "" : (wk.label || "") });
    const phase = textInput({ value: typed.phase || "", maxlength: 80, ariaKey: "calendar.week.phase", placeholder: typed.phase ? "" : (wk.phase || "") });
    const note = textArea({ value: typed.note || "", rows: 3, maxlength: 500, ariaKey: "calendar.week.note", placeholder: typed.note ? "" : (wk.note || "") });
    const run = phaseOf(monday);
    const byType = Object.entries(wk.by_type_km || {}).filter(([, km]) => km).map(([k, km]) => h("li", null,
      h("span", { class: "swatch", style: { background: typeColor(k) } }), `${(typeByKey(k) || {}).name || k}: ${fmtKm(km)}`));
    const v = await openDialog({
      title: t("calendar.week.of", { date: fmtDate(monday) }),
      body: h("div", { class: "week-dialog" },
        bySport() ? h("ul", { class: "plain small week-sports", dataset: { multisport: "" } }, sportRows(wk).map((x) => h("li", { dataset: { sport: x.sport } }, sportMark(x.sport), " ",
          [sportText(x, 1), x.quality ? t("calendar.week.quality", { count: x.quality }) : null, x.done_sessions && x.done_total ? t("calendar.week.done", { km: x.total && x.total.unit === "km" ? fmtKm(x.done_km, 1) : fmtDuration(x.done_time_sec) }) : null].filter(Boolean).join(" · "))))
          : h("p", { class: "small" }, `${fmtKm(wk.km, 1)} · ${t("calendar.week.sessions", { count: wk.workouts || 0 })} · ${t("calendar.week.quality", { count: wk.quality || 0 })}${wk.time_sec ? ` · ${fmtDuration(wk.time_sec)}` : ""}`),
        !bySport() && wk.done_km > 0 ? h("p", { class: "small", dataset: { role: "week-done-line" } }, t("calendar.week.planned_done", { planned: fmtKm(wk.km, 1), done: fmtKm(wk.done_km, 1) }), wk.extra_km > 0 ? ` · ${t(wording("calendar.week.extra_title"), { km: fmtKm(wk.extra_km, 1) })}` : "") : null,
        byType.length ? h("ul", { class: "plain small by-type" }, byType) : null,
        run ? h("p", { class: "small", dataset: { role: "phase-run" } }, h("b", null, t("calendar.phase.week_of", { phase: run.phase, n: run.week_starts.indexOf(monday) + 1, weeks: run.weeks })), ": ", phaseLine(run)) : null,
        field({ labelKey: "calendar.week.label", control: label, path: "label", helpKey: "calendar.week.label_help" }),
        field({ labelKey: "calendar.week.phase", control: phase, path: "phase" }),
        field({ labelKey: "calendar.week.note", control: note, path: "note", helpKey: "calendar.week.note_help" }),
        h("p", { class: "small muted" }, t("calendar.week.typed_wins"))),
      actions: [{ labelKey: "common.cancel", value: null }, { labelKey: "common.save", value: "save", kind: "primary" }],
    });
    if (v !== "save") return;
    await api.put(`/api/weeks/${monday}`, { label: label.get(), phase: phase.get(), note: note.get() });
    cal.refetchEvents();
  }

  // ---------------------------------------------------------------- moving, copying, deleting
  const refusedToast = (res) => {
    if (res && res.refused && res.refused.length) toast(t("calendar.refused", { count: res.refused.length, first: res.refused[0].message }), { kind: "warn" });
  };

  async function bulkMove(ids, days, label) {
    const entries = withLegs(ids).map(entryById).filter(Boolean);
    if (!entries.length || !days) return;
    try {
      const res = await api.post("/api/calendar/bulk", { label: label || t("calendar.undo.move", { count: entries.length }), ops: entries.map((e) => ({ op: "move", id: e.id, move_days: days })) });
      refusedToast(res);
      if (res.updated.length) undoToast(t("calendar.moved", { count: res.updated.length }));
    } catch (e) { /* the shell shows the error (stale, locked: nothing moved) */ }
    cal.refetchEvents();
  }
  async function bulkCopy(entries, days) {
    if (!entries.length) return;
    try {
      const res = await api.post("/api/calendar/bulk", { label: t("calendar.undo.copy", { count: entries.length }),
        ops: entries.map((e) => ({ op: "create", entry: { ...e, id: "", date: addDays(e.date, days) } })) });
      undoToast(t("calendar.copied", { count: res.created.length }));
    } catch (e) { /* shown by the shell */ }
    cal.refetchEvents();
  }
  async function bulkDelete(ids) {
    const entries = withLegs(ids).map(entryById).filter(Boolean);
    if (!entries.length) return;
    const one = ids.length === 1 && entries.length > 1;                    // "Delete the brick (2 sessions)?"
    if (!(await confirmDialog({ ...(one ? { message: deleteQuestion(entries) } : { messageKey: "calendar.delete_confirm", params: { count: entries.length } }),
      confirmKey: "common.delete", danger: true }))) return;
    try {
      const res = await api.post("/api/calendar/bulk", { label: t("calendar.undo.delete", { count: entries.length }), ops: entries.map((e) => ({ op: "delete", id: e.id })) });
      refusedToast(res);
      if (res.deleted.length) undoToast(t("calendar.deleted", { count: res.deleted.length }));
    } catch (e) { /* shown by the shell */ }
    selected.clear();
    cal.refetchEvents();
  }
  function saveRangeAsPlan() {
    const dates = [...selected].map(entryById).filter(Boolean).map((e) => e.date).sort();
    if (dates.length) openFromCalendarDialog({ from: dates[0], to: dates[dates.length - 1] });
  }
  function copySelection(ids) {
    clipboard = withLegs(ids || [...selected]).map(entryById).filter(Boolean).map((e) => JSON.parse(JSON.stringify(e)));
    if (clipboard.length) toast(t("calendar.clipboard", { count: clipboard.length }), { kind: "info", timeout: 2500 });
  }
  async function paste() {
    if (!clipboard.length) return;
    const first = clipboard.map((e) => e.date).sort()[0];
    const target = hoverDate || todayIso();
    const days = Math.round((parseDate(target) - parseDate(first)) / 86400000);
    await bulkCopy(clipboard, days);
  }

  /** A drop: move, Ctrl-copy, or the catch-up move of a frozen session (D-W88). */
  async function onEventDrop(info) {
    const id = info.event.id;
    const entry = entryById(id);
    const newDate = info.event.startStr.slice(0, 10);
    const copy = !!(info.jsEvent && (info.jsEvent.ctrlKey || info.jsEvent.metaKey));
    if (!entry) { info.revert(); return; }
    const days = info.delta ? info.delta.days : 0;
    const group = selected.has(id) && selected.size > 1 ? withLegs([...selected]) : copy && chipLegs.has(id) ? withLegs([id]) : null;
    if (group) {                                   // (a copy of a joined chip is a copy of every leg, joined again)
      info.revert();
      if (copy) await bulkCopy(group.map(entryById).filter(Boolean), days); else await bulkMove(group, days);
      return;
    }
    if (copy) {
      info.revert();
      try {
        const e = await api.post("/api/calendar", { ...entry, id: "", date: newDate });
        undoToast(t("calendar.copied_to", { date: fmtDate(e.date, "short") }));
      } catch (err) { /* shown by the shell */ }
      cal.refetchEvents();
      return;
    }
    if (entry.frozen) {
      if (newDate < todayIso()) {
        info.revert();
        toast(t("calendar.frozen_stays"), { kind: "warn" });
        return;
      }
      const ok = await confirmDialog({ titleKey: "calendar.catch_up.title", messageKey: "calendar.catch_up.message", params: { date: fmtDate(newDate) }, confirmKey: "calendar.catch_up.confirm" });
      if (!ok) { info.revert(); return; }
      try {
        await api.post(`/api/calendar/${id}/catch-up`, { date: newDate });
        undoToast(t("calendar.catch_up.done", { date: fmtDate(newDate, "short") }));
      } catch (err) { info.revert(); }
      cal.refetchEvents();
      return;
    }
    try {
      await api.put(`/api/calendar/${id}`, { ...entry, date: newDate });
      undoToast(t("calendar.moved_to", { date: fmtDate(newDate, "short") }));
    } catch (err) { info.revert(); }
    cal.refetchEvents();
  }

  // --------------------------------------------------------- extra and other activities (QoL-18, planned-vs-done.md)
  /** A click on the dashed or grey chip: what the watch recorded and, for a run no session took, the sessions of that day
   * (and the day either side) it can be linked to: one undoable change. */
  async function openActivity(a) {
    const day = String(a.start_local || "").slice(0, 10);
    // Fix pack 2 m14: the day and the day either side as ISO days (a difference in ms is 25 h across the autumn clock change)
    const days = new Set([addDays(day, -1), day, addDays(day, 1)]);
    const near = a.status === "extra" ? (state.ws.calendar || []).filter((e) => days.has(e.date) && (!a.sport || sportOf(e) === a.sport))
      .sort((x, y) => (x.date === y.date ? 0 : x.date < y.date ? -1 : 1)) : [];
    const facts = [fmtDateTime(String(a.start_local || "").replace(" ", "T")),
      byHeadline(a) ? doneHeadline(a, activitySport(a)) : [fmtKm((a.distance_m || 0) / 1000, 2), clock(a.duration_s), activityPace(a)],
      a.avg_hr ? `${Math.round(a.avg_hr)} ${t("common.bpm")}` : null].flat().filter(Boolean).join(" · ");
    const list = near.length ? h("ul", { class: "plain link-list", dataset: { role: "link-sessions" } }, near.map((e) => {
      const w = workoutById(e.workout);
      return h("li", { dataset: { entry: e.id } }, h("span", { class: "grow" }, sportMark(e.sport), multiSport() ? " " : null, h("strong", null, fmtDate(e.date, "short")), " ", slotTag(e.slot), " ", [chipName(shortName(e.name), e) || (w ? w.name : e.workout), sizeText(e, 1, entryKm(e))].filter(Boolean).join(" · "),
        e.actual && e.actual.activity_id ? h("span", { class: "muted small" }, " · ", t(wording("done.link.has_other"))) : null),
      h("button", { type: "button", class: "btn small", dataset: { action: "link-to" }, disabled: state.readOnly, onclick: () => dlg.close(e.id) }, t("done.link.to_session")));
    })) : (a.status === "extra" ? h("p", { class: "small muted", dataset: { role: "no-sessions" } }, t("done.link.no_sessions")) : null);
    // Fix pack 1: a run no session took shows the Done section's view (headline, numbers, laps, chart, Fetch details); the
    // grey chip of another sport keeps its short summary (only the summary is kept for other sports)
    const full = a.status === "extra" ? activitySection(a, { fallback: facts }) : null;
    const summaryBlock = full ? full.el : [h("p", null, h("strong", null, a.name || activityTypeName(a.type))), h("p", { class: "small" }, facts)];
    const dlg = openDialog({
      title: activityTitle(a), wide: !!full,
      body: h("div", { dataset: { role: "activity-popover" } }, summaryBlock,
        h("p", { class: "small muted" }, t(wording(a.status === "extra" ? "done.extra_help" : "done.other_help"))), a.status === "extra" ? h("h3", null, t("done.link.sessions_title")) : null, list),
      actions: [{ labelKey: "common.close", value: null }],
    });
    const id = await dlg;
    if (full) full.destroy();
    if (!id) return;
    try {
      await api.put(`/api/calendar/${id}/actual`, { activity_id: a.id }, { expectIssues: true });
      undoToast(t(wording("done.link.done")));
    } catch (e) {
      if (e.issues && e.issues.length) { e.handled = true; toast(e.issues[0].message, { kind: "error" }); }
    }
    cal.refetchEvents();
  }

  // ---------------------------------------------------------------- keyboard
  const chipsInOrder = () => [...calBox.querySelectorAll(".fc-event[data-entry]")]
    .map((c) => ({ el: c, date: (resolved.get(c.dataset.entry) || {}).date || "" })).sort((a, b) => (a.date < b.date ? -1 : a.date > b.date ? 1 : 0));
  function onKey(ev) {
    if (document.querySelector("dialog[open]") || isTyping(ev.target)) return;
    const chip = ev.target && ev.target.closest ? ev.target.closest(".fc-event[data-entry]") : null;
    const focusedId = chip ? chip.dataset.entry : null;
    const ids = selected.size ? [...selected] : (focusedId ? [focusedId] : []);
    const mod = ev.ctrlKey || ev.metaKey;
    const k = ev.key;
    if (k === "Escape" && selected.size) { clearSelection(); return; }
    // QoL-11: Q opens a new session with the quick add line on the focused session's day, the day under the mouse, or today
    if (!mod && !ev.altKey && k.toLowerCase() === "q" && !state.readOnly) {
      ev.preventDefault();
      editDay({ date: (focusedId && (resolved.get(focusedId) || {}).date) || hoverDate || todayIso() });
      return;
    }
    if (state.readOnly && (k === "Delete" || (mod && k.toLowerCase() === "v") || ev.altKey)) return;
    if (k === "Delete" && ids.length) { ev.preventDefault(); bulkDelete(ids); return; }
    if (mod && k.toLowerCase() === "c" && ids.length) { ev.preventDefault(); copySelection(ids); return; }
    if (mod && k.toLowerCase() === "v" && clipboard.length) { ev.preventDefault(); paste(); return; }
    if (mod && k.toLowerCase() === "a" && chip) { ev.preventDefault(); chipsInOrder().forEach((c) => selected.add(c.el.dataset.entry)); decorateAll(); return; }
    const arrows = { ArrowLeft: -1, ArrowRight: 1, ArrowUp: -7, ArrowDown: 7 };
    if (arrows[k] === undefined || !ids.length) return;
    if (ev.altKey) {
      ev.preventDefault();
      const all = withLegs(ids);
      const live = all.map(entryById).filter((e) => e && !e.frozen);
      if (live.length === all.length) bulkMove(ids, arrows[k]);
      else toast(t("calendar.frozen_stays"), { kind: "warn" });
      return;
    }
    if (!chip || mod || ev.shiftKey) return;
    ev.preventDefault();
    const all = chipsInOrder();
    const i = all.findIndex((c) => c.el === chip);
    let next = null;
    if (Math.abs(arrows[k]) === 1) next = all[i + arrows[k]];
    else {
      const want = addDays(all[i].date, arrows[k]);
      next = (arrows[k] > 0 ? all.filter((c) => c.date >= want) : all.filter((c) => c.date <= want).reverse())[0];
    }
    if (next) next.el.focus();
  }
  document.addEventListener("keydown", onKey);

  // ---------------------------------------------------------------- start, refresh, route changes
  const openEntry = (id, fieldPath) => {
    const e = entryById(id);
    if (!e) return;
    cal.gotoDate(parseDate(e.date));
    editDay({ entry: e, focusPath: fieldPath });
  };
  const openWeek = (monday) => {
    cal.gotoDate(parseDate(monday));
    setTimeout(() => editWeek(monday), 400);
  };

  cal.render();
  new FC.Draggable(workoutsList.el, { itemSelector: ".lib-item", eventData: () => ({ create: false }) });
  new FC.Draggable(plansList.el, { itemSelector: ".lib-item", eventData: () => ({ create: false }) });
  await drawSidebar();
  if (state.garminPending === null) refreshGarminPending().then(() => { drawSidebar(); decorateAll(); }).catch(() => {});
  if (route.query.entry) openEntry(route.query.entry, route.query.field);
  else if (route.query.week) openWeek(route.query.week);

  const thisWeek = mountThisWeek(thisWeekBox, { openEntry: (entry) => editDay({ entry }), openDate: (date) => editDay({ date }) });
  const offs = [
    on("workspace", () => { cal.refetchEvents(); drawSidebar(); }),
    on("issues", () => decorateAll()),
    on("garmin", () => {
      drawSidebar(); decorateAll();
      cal.refetchEvents();             // QoL-18: a read changes the days a past session can be "missed" in (the server's call)
    }),
    on("readonly", (ro2) => {
      cal.setOption("editable", !ro2); cal.setOption("droppable", !ro2);
      frBtn.disabled = !!ro2; copyBtn.disabled = !!ro2;
    }),
  ];
  return {
    update(r) {
      highlight = r.query.instance || null;
      drawSidebar();
      if (viewOf(r) !== view) { view = viewOf(r); cal.changeView(view); }
      if (r.query.date) cal.gotoDate(parseDate(r.query.date));
      cal.refetchEvents();
      if (r.query.entry) openEntry(r.query.entry, r.query.field);
      else if (r.query.week) openWeek(r.query.week);
    },
    unmount() {
      offs.forEach((off) => off());
      volume.destroy();
      thisWeek.unmount();
      document.removeEventListener("keydown", onKey);
      ro.disconnect();
      [...openDialogs].forEach((d) => d.close(null));
      cal.destroy();
    },
  };
}
