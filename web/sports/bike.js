// Cycling (WP17, docs/user-guide.md#strength-bike-swim): what a ride's screens do differently from the neutral defaults
// of index.js.

import { t } from "../i18n.js";
import { defaultKm } from "../units.js";
import { hrInput } from "../components/inputs.js";
import { mount, ftpFromTest } from "./bike/profile.js";
import { cadenceField, typing } from "./bike/cadence.js";

/** The zone a new set starts at, by its kind (the default zones of sports/bike.md#zones). */
const KIND_ZONE = { Tempo: "bike_tempo", "Sweet spot": "bike_sweet_spot", Threshold: "bike_threshold", VO2max: "bike_vo2max",
  Anaerobic: "bike_anaerobic", Sprints: "bike_sprint", Cadence: "bike_endurance", Test: "bike_threshold" };
const RECOVERY = "bike_recovery";
/** What a new set of each kind starts with: reps, length, unit and the recovery between them (none for a test). */
const STARTS = { Tempo: [3, 12, "min", "5:00"], "Sweet spot": [2, 20, "min", "5:00"], Threshold: [3, 10, "min", "5:00"],
  VO2max: [5, 4, "min", "4:00"], Anaerobic: [8, 1, "min", "3:00"], Sprints: [6, 10, "s", "5:00"],
  Cadence: [6, 1, "min", "2:00"], Test: [1, 20, "min", null] };

/** One value of a dated change (views/pace-history.js): where it is in the change, its name, its unit, its box and, for
 *  one left empty, what applies then (`unset(profile)`). */
const dated = (path, label, unit, control, unset) => ({ path, part: path, label, fmt: String, unit, invalid: "common.invalid_number", control, unset });
/** A bike heart rate left empty: the shared one. */
const shared = (key) => (p) => ((p.hr || {})[key] ? t("bike.hr.shared", { value: p.hr[key] }) : null);

/** The engine refused a time too short for the steps of the workout and said the shortest that fits ("1h21", "45 min"):
 *  that time as h:mm, else null. A ride's example workouts need more than the hour a new one starts with. */
function sizeThatFits(issues) {
  for (const issue of issues || []) {
    const inner = (issue.params || {}).message || issue;
    if (inner.code !== "engine.fill_short_units") continue;
    const need = /^(?:(\d+)h(\d\d)?|(\d+) min)$/.exec((inner.params || {}).need || "");
    if (!need) continue;
    const minutes = need[3] ? Number(need[3]) : Number(need[1]) * 60 + Number(need[2] || 0);
    return `${Math.floor(minutes / 60)}:${String(minutes % 60).padStart(2, "0")}`;
  }
  return null;
}

export const bike = {
  key: "bike",
  words: {
    quickAddPlaceholder: "bike.quick_add.placeholder",
    quickAddHelp: "bike.quick_add.help",
    quickAddExamples: true,               // the help follows with the rider's own examples, as running's does
    plainStep: "enum.step_type.ride",
    frozenHelp: "bike.frozen_help",       // a ride has no strength note to change
  },
  newStep: () => ({ type: "Ride", ends: "Time", time: "10:00" }),
  preferredSetKind: "Sweet spot",
  newSet(info, kind = "Sweet spot") {
    const zone = KIND_ZONE[kind] || "bike_sweet_spot";
    if (kind === "Over-unders") {
      const part = (length, target) => ({ reps: 1, length, unit: "min", target, note: null, recovery: null });
      return { kind, sets: 4, segments: [part(2, "bike_sweet_spot"), part(1, "bike_threshold")] };
    }
    const [reps, length, unit, rest] = STARTS[kind] || STARTS["Sweet spot"];
    return { kind, segment: { reps, length, unit, target: zone, recovery: rest ? { by: "Time", time: rest, target: RECOVERY, note: null } : null } };
  },
  firstSetIsMain: true,                        // the first set of a new ride is its main one, and names its type
  setZoneValues: true,
  sizeDefault: () => ({ km: defaultKm(30, 20), duration: "1:00" }),
  sizeThatFits,
  workout: { examples: { file: "examples/starter-bike.alex.json", labelKey: "bike.examples.add" } },
  blocks: {
    fields: (target, at, ed) => [cadenceField(ed, target, at.segment === undefined
      ? { key: target.id, path: `blocks.${target.id}.cadence`, from: (at.library && at.library.cadence) || null }
      : { key: target, path: `segments.${at.segment}.cadence`, open: at.kind === "Cadence" })],
    typing,
  },
  // the watts jump every second: the chart draws 30-second averages (docs/planned-vs-done.md#bike)
  done: {
    chart: { channel: "power", every: 30, unit: "W", keyKey: "bike.done.chart_power", ariaKey: "bike.done.chart_aria" },
    powerHelp: "bike.done.power_help",
  },
  zones: {
    titleKey: "bike.zones.title",
    /** What "Profile default" means for a ride's zone. */
    mode: (profile) => ((profile || {}).bike || {}).zone_mode || "power",
    newHr: { basis: "lthr", low: 69, high: 83 },
    newPower: { low: 56, high: 75 },
  },
  profile: { titleKey: "bike.profile.title", beside: true, mount },
  dated: {
    parts: ["bike"],
    words: {
      title: "bike.history.title", help: "bike.history.help", none: "bike.history.none", add: "bike.history.add",
      dialogAdd: "bike.history.dialog_add", dialogEdit: "bike.history.dialog_edit", empty: "bike.history.empty",
      saved: "bike.history.saved", deleteTitle: "bike.history.delete_title", deleted: "bike.history.deleted",
      impactNone: "bike.history.impact_none",
    },
    /** What another tab says of a date that has values of this one. */
    theirs: () => "bike.history.also",
    groups: () => [{ titleKey: "bike.history.values", fields: [
      dated("bike.ftp", t("bike.ftp.label"), () => "W", ftpFromTest),
      dated("bike.hr.max", t("bike.hr.max.label"), () => t("common.bpm"), (value, on) => hrInput({ value, min: 60, ariaKey: "bike.hr.max.label", ...on }), shared("max")),
      dated("bike.hr.lthr", t("bike.hr.lthr.label"), () => t("common.bpm"), (value, on) => hrInput({ value, min: 60, ariaKey: "bike.hr.lthr.label", ...on }), shared("lthr")),
    ] }],
  },
};
