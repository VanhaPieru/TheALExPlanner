// Small pieces of planned-vs-done (QoL-18, docs/planned-vs-done.md#screens) shared by the calendar, This week and the
// day editor: the status mark of a chip, its tooltip, and the formatting of what the watch recorded. Distances and paces
// go through fmtKm / fmtDist / fmtPace (QoL-15): the stored numbers are metric, the screen shows km or miles.

import { h } from "../components/dom.js";
import { t, enumLabel, fmtKm, fmtDist, fmtDate, fmtDuration, fmtPace, paceUnitLabel, isoDate, parseDate } from "../i18n.js";
import { sportInfo } from "../state.js";
import { sportUI, totalsInOwnUnit } from "../sports/index.js";
import { wording } from "./sports-common.js";

// The status of a session is the server's (`actual_status`, `session.status`): "missed" only for a past session inside
// the days actually read, or one you marked "not done"; null for a day not read yet. "recorded_as_one" is a leg with no link
// of a multisport session the watch recorded as one activity: no mark, only its words.

/** The mark at the end of a chip: colour and symbol (done ✓ green, short ↓ amber, long ↑ blue, missed ✕ muted red). */
export const MARKS = { done: "✓", short: "↓", long: "↑", missed: "✕" };
export const STATUSES = Object.keys(MARKS);

/** `day`: the day it was done on when that isn't the session's (dayDone), named beside the symbol: "✓ Sat". */
export function doneMark(status, day = null) {
  if (!MARKS[status]) return null;
  const on = day ? weekdayName(day) : "";
  return h("span", { class: ["chip-mark", `mark-${status}`], dataset: { status, doneOn: day || null },
    "aria-label": on ? t("done.status_on", { status: t(`done.status.${status}`), day: on }) : t(`done.status.${status}`) }, on ? `${MARKS[status]} ${on}` : MARKS[status]);
}

const WEEKDAYS = ["sun", "mon", "tue", "wed", "thu", "fri", "sat"];
/** "Sat" for an ISO date (a link is at most three days off, so the weekday is enough). */
export const weekdayName = (iso) => enumLabel("weekday", WEEKDAYS[parseDate(iso).getDay()]);

/** The day a session was done on when it isn't its own (a run linked a day late or early); null otherwise. */
export function dayDone(date, actual) {
  if (!date || !actual || !actual.activity_id || !actual.shift_days) return null;
  const d = parseDate(date);
  d.setDate(d.getDate() + actual.shift_days);
  return isoDate(d);
}

/** Seconds per km as "5:04 /km" (or "/mi") in the display units; "" without a value. */
export function paceWithUnit(secPerKm) {
  return secPerKm === null || secPerKm === undefined || !Number.isFinite(Number(secPerKm)) ? "" : `${fmtPace(secPerKm)} ${paceUnitLabel()}`;
}

/** Seconds as "51:12" or "1:03:21". */
export function clock(sec) {
  if (sec === null || sec === undefined || !Number.isFinite(Number(sec))) return "";
  const s = Math.round(Number(sec));
  const hh = Math.floor(s / 3600);
  const mm = Math.floor((s % 3600) / 60);
  const ss = s % 60;
  return hh ? `${hh}:${String(mm).padStart(2, "0")}:${String(ss).padStart(2, "0")}` : `${mm}:${String(ss).padStart(2, "0")}`;
}

/** Seconds as hours and minutes, "1:05" (the grey chips of other sports). */
export function hoursMinutes(sec) {
  const m = Math.round(Number(sec || 0) / 60);
  return `${Math.floor(m / 60)}:${String(m % 60).padStart(2, "0")}`;
}

/** Seconds per km of a distance in km and a time in seconds; null without both. */
export function paceOf(km, seconds) {
  return km && seconds ? seconds / km : null;
}

/** The name of an activity type ("running" -> "Run"); an unknown Garmin key is shown as it is, readable. */
export function activityTypeName(key) {
  const label = enumLabel("activity_type", key);
  return label === String(key) ? String(key || "").replace(/_/g, " ").replace(/^./, (c) => c.toUpperCase()) : label;
}

/** What a done activity that isn't told in km and pace says, in its sport's words (web/sports/ headline): "24 min ·
 *  14 sets · 132 reps". ``a`` is a session's headline, an activity row or a record's done block; ``session`` its session,
 *  when it is known. */
export const doneHeadline = (a, sport = a.sport, session = null) => sportUI(sport).headline(a, session);

/** "a day late" / "2 days early" for an auto or manual link made off the session's day (shift = activity day - session day). */
export function shiftText(shift) {
  if (!shift) return "";
  return t(shift > 0 ? "done.shift_late" : "done.shift_early", { count: Math.abs(shift) });
}

/** The same with the day it was done on: "a day late, on Sat, Dec 19". `date`: the session's day. */
export function shiftOn(date, actual) {
  const day = dayDone(date, actual);
  const shift = shiftText(actual && actual.shift_days);
  return shift && day ? t("done.shift_on", { shift, date: fmtDate(day, "day") }) : shift;
}

/**
 * The tooltip of a chip's mark: "Done: 13.2 of 13 km, 5:04 /km", or for a session without a distance "Done: 24 min of
 * 25 min, 14 sets · 132 reps". `actual` is the session's headline (km, seconds, shift), `plannedKm` the km the chip shows.
 * `paced` false: a sport whose pace says nothing (no pace target), so none is given. `sport`: the session's; one with a
 * distance in its own unit says its headline, in the unit of `session`.
 */
export function doneTip(status, actual, plannedKm, plannedText, paced = true, sport = null, session = null) {
  if (status === "missed") return t(actual && actual.match === "none" ? "done.tip.not_done" : wording("done.tip.missed"));
  if (status === "recorded_as_one") return t("done.tip.recorded_as_one");
  if (!actual || !MARKS[status]) return "";
  const shift = shiftOn(session && session.date, actual);
  if (sport && totalsInOwnUnit(sportInfo(sport))) return [t("done.tip.own", { status: t(`done.status.${status}`), done: doneHeadline(actual, sport, session) }), shift].filter(Boolean).join(" · ");
  const timed = !plannedKm && (!actual.distance_km || !paced);            // sized by time: no distance, no pace
  const pace = timed ? [actual.sets ? t("done.sets", { count: actual.sets }) : null, actual.reps ? t("done.reps", { count: actual.reps }) : null].filter(Boolean).join(" · ")
    : paced ? paceWithUnit(paceOf(actual.distance_km, actual.duration_s)) : "";
  const text = t(`done.tip.${status}`, { done: timed ? fmtDuration(actual.duration_s) : fmtDist(actual.distance_km), planned: plannedText || fmtKm(plannedKm), pace: pace ? `, ${pace}` : "" });
  return shift ? `${text} · ${shift}` : text;
}
