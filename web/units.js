// Imperial units (QoL-15, docs/language-and-units.md#units, D-W250…D-W259): miles as a way of showing and typing.
//
// Everything stored or computed stays metric (km, paces in s per km): the API's numbers never change. This module is
// the only place the front end converts: fmtKm (i18n.js) and the input components (components/inputs.js) call it, so
// views pass km and get km back. The units are the workspace's settings.units, set by state.js on every load.
// One constant: 1 mi = 1.609344 km. Rep lengths are never converted (a set keeps the unit it was typed in, D-W252).
// The server's twin is alex/units.py. No imports: i18n.js imports this module.

export const MI_KM = 1.609344;

let system = "metric";

/** Set the display units ("metric" | "imperial"; anything else is metric). Called by state.js on every load. */
export function setUnits(units) { system = units === "imperial" ? "imperial" : "metric"; }

/** The display units: "metric" or "imperial". */
export function units() { return system; }

export function isImperial() { return system === "imperial"; }

/** The unit word of a distance: "km" or "mi". */
export function distUnit() { return isImperial() ? "mi" : "km"; }

/** A number rounded to `decimals` places (half up). */
export function roundTo(x, decimals = 0) {
  const f = 10 ** decimals;
  return Math.round(Number(x) * f + (x >= 0 ? 1e-9 : -1e-9)) / f;
}

// ----------------------------------------------------------------------------- distances
/** km -> the display unit (a number). */
export function distFromKm(km) { return isImperial() ? Number(km) / MI_KM : Number(km); }

/** A distance typed in the display unit -> km as stored (miles: km to 3 decimals, whole metres; D-W251). */
export function kmFromDist(value) { return isImperial() ? roundTo(Number(value) * MI_KM, 3) : Number(value); }

/** A distance in km as it goes in an input in the display unit: km as is, miles up to 2 decimals (10 km -> 6.21). */
export function distInputValue(km) {
  if (km === null || km === undefined || km === "") return "";
  return isImperial() ? roundTo(Number(km) / MI_KM, 2) : km;
}

/** The {dist} placeholder of names (D-W254): metric "{km} km" exactly; imperial miles to 2 decimals, zeros dropped. */
export function nameDist(km) {
  if (!isImperial()) return `${Math.abs(km - Math.round(km)) < 1e-9 ? Math.round(km) : Number(km)} km`;
  return `${roundTo(Number(km) / MI_KM, 2)} mi`;
}

/** A default distance for something new (a day, a step, a lap): `km` in kilometres, or `mi` miles in miles, so a
 *  new value is round in the unit the user reads (QoL-15). */
export function defaultKm(km, mi) { return isImperial() ? kmFromDist(mi) : km; }

// ----------------------------------------------------------------------------- paces and seconds per distance
/** Seconds per km -> seconds per display unit (a pace, an offset or a tolerance). */
export function perDist(secPerKm) { return isImperial() ? Number(secPerKm) * MI_KM : Number(secPerKm); }

/** Seconds per display unit -> seconds per km as stored (miles: to 0.1 s; D-W251). */
export function secPerKmFrom(secPerUnit) { return isImperial() ? roundTo(Number(secPerUnit) / MI_KM, 1) : Number(secPerUnit); }

/** Seconds -> "m:ss" (whole seconds). */
export function mmss(sec) {
  const s = Math.round(Number(sec));
  return `${Math.floor(s / 60)}:${String(s % 60).padStart(2, "0")}`;
}

/** A pace as stored ("6:10", "6:10.3": tenths when typed per mile) -> seconds per km, or null. */
export function parseStoredPace(text) {
  const m = /^\s*(\d+):([0-5]\d)(?:\.(\d))?\s*$/.exec(String(text ?? ""));
  if (!m) return null;
  return Number(m[1]) * 60 + Number(m[2]) + (m[3] ? Number(m[3]) / 10 : 0);
}

/** Seconds per km -> the stored text: "m:ss", with tenths only when there are some ("6:10.3"). */
export function storedPace(secPerKm) {
  const tenths = Math.round(Number(secPerKm) * 10);
  const whole = Math.floor(tenths / 10);
  const d = tenths % 10;
  const base = `${Math.floor(whole / 60)}:${String(whole % 60).padStart(2, "0")}`;
  return d ? `${base}.${d}` : base;
}

/** Seconds per km -> the pace in the display unit, whole seconds, no unit: "4:25" or "7:07". */
export function paceText(secPerKm) {
  if (secPerKm === null || secPerKm === undefined || !Number.isFinite(Number(secPerKm))) return "";
  return mmss(perDist(secPerKm));
}

/** A stored pace text (per km) -> the pace in the display unit ("6:10.3" -> "9:56" in miles; as is in km). */
export function paceDisplay(stored) {
  if (!isImperial()) return stored ?? "";
  const s = parseStoredPace(stored);
  return s === null ? (stored ?? "") : paceText(s);
}

/** A pace typed in the display unit (seconds per km or per mile) -> the stored text per km. */
export function paceFromTyped(secPerUnit) {
  return isImperial() ? storedPace(secPerKmFrom(secPerUnit)) : mmss(secPerUnit);
}

// ----------------------------------------------------------------------------- names
/** A Garmin name without its distance (" · 6.21 mi", " · 10 km") and what follows it (" ½"), or with what follows it
 *  when `keepRest` (find and replace shows the " ½"): the one helper of the calendar, the day editor, find and replace
 *  and the Garmin status (D-W254). */
export function stripDistance(name, keepRest = false) {
  return String(name ?? "").replace(/ · [\d.,]+ (?:km|mi)\b(.*)$/, keepRest ? "$1" : "");
}

// ----------------------------------------------------------------------------- race distances (Q5)
/** The standard races of the race-result Distance dropdown, exact metres (one line to add a race). Shown by name in
 *  both units; "Other…" types a number in km or mi. `key` is the i18n key's last segment (units.race.<key>). */
export const RACES = [
  { key: "5k", m: 5000 },
  { key: "10k", m: 10000 },
  { key: "half", m: 21097.5 },
  { key: "marathon", m: 42195 },
];

/** The standard race of a distance in km (within 1 m), or null. */
export function raceOf(km) {
  if (km === null || km === undefined) return null;
  return RACES.find((r) => Math.abs(r.m / 1000 - Number(km)) < 0.0015) || null;
}

/** How a race distance that matches no race reopens under "Other…": km when it has at most one decimal in km, else mi
 *  (10 mi, 15 km). Returns {value, unit}. */
export function otherDistance(km) {
  const k = Number(km);
  if (Math.abs(k * 10 - Math.round(k * 10)) < 1e-6) return { value: roundTo(k, 1), unit: "km" };
  return { value: roundTo(k / MI_KM, 2), unit: "mi" };
}
