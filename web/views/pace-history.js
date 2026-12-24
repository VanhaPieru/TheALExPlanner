// QoL-16 (D-W282): the profile's dated changes as the screens show them: the Profile's planned and past changes and its
// change dialog (profile.js), the calendar's marker on the day a change starts (calendar.js). A change holds values of
// one or several sports, one change per date; each tab of the Profile shows and edits its own (the paces and the shared
// heart rates, then what a sport declares, web/sports/ `dated`).
// The rule itself is the server's (alex/profile.py profile_on: today's values with every change not applied yet dated
// on or before a day laid over them, oldest first); `valuesOn` mirrors it only to show the values in effect on a date
// (the dialog's placeholders, the "before" side of a row). Paces are stored per km and shown in the display unit.

import { t, isoDate, parseDate, paceUnitLabel } from "../i18n.js";
import { enabledSports } from "../state.js";
import { profileSport, sportUI } from "../sports/index.js";
import { paceInput, hrInput } from "../components/inputs.js";
import { paceDisplay } from "../units.js";

/** The profile's paces in display order (the list of the sport that has them, D-W165), as the Profile shows them. */
export const paceOrder = () => profileSport().paceKeys;
export const paceLabel = (k) => (paceOrder().includes(k) ? t(`profile.paces.${k}`) : k);
export const HR_KEYS = ["max", "rest", "lthr"];

export const addDays = (iso, n) => { const d = parseDate(iso); d.setDate(d.getDate() + n); return isoDate(d); };

/** The changes not folded yet (applied false), oldest first. */
export const pendingChanges = (p) => ((p && p.history) || []).filter((c) => !c.applied).sort((a, b) => (a.from < b.from ? -1 : a.from > b.from ? 1 : 0));
/** The folded changes (history), newest first. */
export const pastChanges = (p) => ((p && p.history) || []).filter((c) => c.applied).sort((a, b) => (a.from < b.from ? 1 : a.from > b.from ? -1 : 0));

// ----------------------------------------------------------------------------- values by their path ("hr.max")
const present = (v) => v !== null && v !== undefined;
const isMap = (v) => !!v && typeof v === "object" && !Array.isArray(v);
const META = ["from", "applied", "note", "sources"];         // a change's keys that are no value

export const getPath = (o, path) => path.split(".").reduce((x, k) => (isMap(x) ? x[k] : undefined), o);
export function setPath(o, path, v) {
  const keys = path.split(".");
  const last = keys.pop();
  const into = keys.reduce((x, k) => (x[k] = x[k] || {}), o);
  into[last] = v;
}
/** Lay the values of `from` over `into`, key by key; what is null sets nothing. */
export function mergeValues(into, from) {
  for (const [k, v] of Object.entries(from || {})) {
    if (!present(v)) continue;
    if (isMap(v)) into[k] = mergeValues(isMap(into[k]) ? into[k] : {}, v); else into[k] = v;
  }
  return into;
}
const anyValue = (v) => (isMap(v) ? Object.values(v).some(anyValue) : present(v));
const valuesOf = (c) => Object.fromEntries(Object.entries(c || {}).filter(([k]) => !META.includes(k)));

// ----------------------------------------------------------------------------- who owns what
const PACE_WORDS = {
  title: "profile.history.planned", help: "profile.history.help", none: "profile.history.none", add: "profile.history.add",
  dialogAdd: "profile.history.dialog_add", dialogEdit: "profile.history.dialog_edit", empty: "profile.history.empty",
  saved: "profile.history.saved", deleteTitle: "profile.history.delete_title", deleted: "profile.history.deleted",
  impactNone: "profile.history.impact_none",
};

/** The dated values of the sport with the paces: its paces and the shared heart rates. */
function paceTab() {
  const sp = profileSport();
  return {
    key: sp.key, parts: [sp.key, "hr"], words: PACE_WORDS,
    theirs: (c) => (Object.keys(sp.of(c).paces || {}).length ? "profile.history.also_paces" : "profile.history.also_hr"),
    groups(p, c) {
      const stored = sp.of(p).paces || {};
      const keys = [...paceOrder(), ...Object.keys({ ...stored, ...(sp.of(c).paces || {}) }).filter((k) => !paceOrder().includes(k))];
      return [
        { titleKey: "profile.history.paces", fields: keys.map((k) => ({
          path: sp.path(`paces.${k}`), part: `pace.${k}`, label: paceLabel(k), fmt: paceDisplay, unit: paceUnitLabel, invalid: "common.invalid_pace",
          control: (value, on) => paceInput({ value, perDistance: true, ariaLabel: paceLabel(k), ...on }),
        })) },
        { titleKey: "profile.history.hr", fields: HR_KEYS.map((k) => ({
          path: `hr.${k}`, part: `hr.${k}`, label: t(`profile.hr.${k}`), fmt: String, unit: () => t("common.bpm"), invalid: "common.invalid_number",
          control: (value, on) => hrInput({ value, ariaKey: `profile.hr.${k}`, ...on }),
        })) },
      ];
    },
  };
}

/** The tabs of the Profile that have dated values: the paces' sport, then each other sport in use that declares some. */
export function datedTabs() {
  const paces = profileSport().key;
  return enabledSports().map((k) => {
    if (k === paces) return paceTab();
    const { dated } = sportUI(k);
    return dated ? { key: k, ...dated } : null;
  }).filter(Boolean);
}
export const datedTab = (key) => datedTabs().find((x) => x.key === key) || null;

/** Whether a change holds a value of this tab. */
export const hasValues = (c, tab) => tab.parts.some((part) => anyValue((c || {})[part]));
/** The change without this tab's values and their sources. */
export function withoutTab(c, tab) {
  const out = Object.fromEntries(Object.entries(c).filter(([k]) => !tab.parts.includes(k)));
  const sources = Object.fromEntries(Object.entries(c.sources || {}).filter(([path]) => !tab.parts.includes(path.split(".")[0])));
  if (Object.keys(sources).length) out.sources = sources; else delete out.sources;
  return out;
}
export const hasAnyValue = (c) => anyValue(valuesOf(c));
/** What a tab's form says of the other sports' values a change holds: one line per tab that owns some. */
export const alsoLines = (c, tab, date) => datedTabs().filter((x) => x.key !== tab.key && hasValues(c, x)).map((x) => t(x.theirs(c), { date }));

/** The profile as it is on `date`: today's with the pending changes dated on or before it laid over it; `skip` = the
 *  date of a change to leave out (the one being edited). */
export function valuesOn(p, date, skip = null) {
  const out = JSON.parse(JSON.stringify(p || {}));
  for (const c of pendingChanges(p)) {
    if (c.from === skip || !date || c.from > date) continue;
    mergeValues(out, valuesOf(c));
  }
  return out;
}

/** What a change sets, tab by tab in the order of their fields: [{tab, path, part, label, before, after, fmt, unit}];
 *  `before` = the value in effect the day before (pending changes only), else undefined. */
export function changeParts(p, c, withBefore = true) {
  const prev = withBefore ? valuesOn(p, addDays(c.from, -1), c.from) : null;
  return datedTabs().flatMap((tab) => tab.groups(p, c).flatMap((g) => g.fields)
    .filter((f) => present(getPath(c, f.path)))
    .map((f) => ({ tab: tab.key, path: f.path, part: f.part, label: f.label, fmt: f.fmt, unit: f.unit, after: getPath(c, f.path), before: prev ? getPath(prev, f.path) : undefined })));
}

/** One part as text: "VO2max 4:25 → 4:20 /km", "Max HR 185 → 190 bpm" (no arrow without a before value). */
export function partText(x) {
  const before = present(x.before) && x.before !== "" && String(x.before) !== String(x.after) ? `${x.fmt(x.before)} → ` : "";
  return `${x.label} ${before}${x.fmt(x.after)} ${x.unit()}`;
}

/** The changes a day starts (pending ones), for the calendar marker. */
export const changesOn = (p, iso) => pendingChanges(p).filter((c) => c.from === iso && datedTabs().some((tab) => hasValues(c, tab)));

/** The calendar's marker of a day's changes: {text, title}, or null. A change of paces or shared heart rates keeps the
 *  marker "pace"; one of a sport's own values says the first of them ("FTP 265 W"). */
export function marker(p, iso) {
  const changes = p ? changesOn(p, iso) : [];
  if (!changes.length) return null;
  const paces = datedTabs().find((x) => x.key === profileSport().key);
  const paced = !!paces && changes.some((c) => hasValues(c, paces));
  const head = t(paced ? "calendar.pace_change.title" : "calendar.new_values.title");
  const title = changes.map((c) => [head, ...changeParts(p, c).map(partText), c.note || null].filter(Boolean).join("\n")).join("\n");
  const first = paced ? null : changeParts(p, changes[0], false)[0];
  return { text: paced ? t("calendar.pace_change.marker") : partText(first), title };
}
