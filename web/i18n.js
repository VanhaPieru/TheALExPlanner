// User-visible strings and number/date formatting (docs/language-and-units.md#strings).
// Every string shown to the user goes through t(): keys live in web/i18n/en.json (the reference); another language
// file may miss keys, which then fall back to English. Data tokens ("% of rep", "Warm-up") are shown through
// enumLabel(), never directly. User data (workout, set, plan and zone names, notes) is never translated.

import { isImperial, distFromKm, paceText } from "./units.js";

let strings = {};
let fallback = {};
let lang = "en";          // the Intl locale ("en", "fr-CA")
let uiLang = "en";        // the UI language ("en", "fr")
let pluralRules = new Intl.PluralRules("en");
const warned = new Set();

/** The languages the UI is translated to (QoL-17), and the Intl locale each one formats dates and numbers with. */
export const LANGUAGES = ["en", "fr"];
const LOCALES = { en: "en", fr: "fr-CA" };

/** "auto" -> the browser's language ("fr*" -> French, else English); "en" / "fr" as chosen. */
export function resolveLanguage(choice, browser = (typeof navigator !== "undefined" ? navigator.language : "en")) {
  if (choice === "en" || choice === "fr") return choice;
  return String(browser || "en").toLowerCase().startsWith("fr") ? "fr" : "en";
}

/** Load en.json (the reference) and, for another language, its file over it. Called by app.js before anything renders. */
export async function loadStrings(language = "en") {
  const res = await fetch("i18n/en.json", { cache: "no-cache" });
  fallback = await res.json();
  strings = fallback;
  let code = LANGUAGES.includes(language) ? language : "en";
  if (code !== "en") {
    try {
      const r = await fetch(`i18n/${code}.json`, { cache: "no-cache" });
      if (r.ok) strings = { ...fallback, ...(await r.json()) };
      else code = "en";
    } catch (e) { code = "en"; }
  }
  uiLang = code;
  lang = LOCALES[code];
  pluralRules = new Intl.PluralRules(lang);
  document.documentElement.lang = code;
}

/** For tests and the key checker: replace the strings directly. */
export function setStrings(obj, language = "en") {
  strings = fallback = obj;
  uiLang = language;
  lang = LOCALES[language] || language;
  pluralRules = new Intl.PluralRules(lang);
}

/** The Intl locale in use ("en" or "fr-CA"): what the date and number formatters are given. */
export function language() { return lang; }
/** The UI language code ("en" or "fr"). */
export function uiLanguage() { return uiLang; }

/** True when the key (or its plural forms) exists. */
export function has(key) {
  return key in strings || `${key}.other` in strings;
}

/**
 * The string for `key`, with `{name}` placeholders replaced from `params`.
 * A counted string (`params.count`) picks `<key>.one` / `<key>.other` (Intl.PluralRules).
 * Numbers in params should already be formatted (fmtNumber) unless they are the count.
 */
export function t(key, params) {
  let s = strings[key];
  if (s === undefined && params && typeof params.count === "number") {
    s = strings[`${key}.${pluralRules.select(params.count)}`];
    if (s === undefined) s = strings[`${key}.other`];
  }
  if (s === undefined) {
    if (!warned.has(key)) { warned.add(key); console.warn(`i18n: missing key ${key}`); }
    return key;
  }
  if (!params && !s.includes("_unit}")) return s;
  return s.replace(/\{([a-z0-9_]+)\}/g, (m, k) => {
    if (!params || !(k in params)) return k in AUTO ? AUTO[k]() : m;
    const v = params[k];
    return k === "count" && typeof v === "number" ? fmtNumber(v) : String(v ?? "");
  });
}

/** QoL-15: placeholders every string may use without passing them, filled from the display units (web/units.js):
 *  {dist_unit} = "km" or "mi", {pace_unit} = "/km" or "/mi". A string never holds a unit the user can switch. */
const AUTO = {
  dist_unit: () => t(isImperial() ? "common.mi_unit" : "common.km_unit"),
  pace_unit: () => t(isImperial() ? "common.per_mi" : "common.per_km"),
};

/** Slug rule of language-and-units.md#strings: lowercase, % -> pct, other runs of non-alphanumerics -> _, trimmed. */
export function slug(token) {
  return String(token).toLowerCase().replace(/%/g, "pct").replace(/[^a-z0-9]+/g, "_").replace(/^_+|_+$/g, "");
}

/** Label of a stored token: `enum.<name>.<slug>`, else the token itself (never fails). */
export function enumLabel(name, token) {
  if (token === null || token === undefined || token === "") return "";
  const key = `enum.${name}.${slug(token)}`;
  return key in strings ? strings[key] : String(token);
}

/** Apply data-i18n, data-i18n-placeholder, data-i18n-aria and data-i18n-title under `root`. */
export function applyI18n(root = document) {
  root.querySelectorAll("[data-i18n]").forEach((el) => { el.textContent = t(el.dataset.i18n); });
  root.querySelectorAll("[data-i18n-placeholder]").forEach((el) => { el.placeholder = t(el.dataset.i18nPlaceholder); });
  root.querySelectorAll("[data-i18n-aria]").forEach((el) => { el.setAttribute("aria-label", t(el.dataset.i18nAria)); });
  root.querySelectorAll("[data-i18n-title]").forEach((el) => { el.title = t(el.dataset.i18nTitle); });
}

// ----------------------------------------------------------------------------- formatting (locale-aware)
export function fmtNumber(n, maxDigits = 1) {
  if (n === null || n === undefined || Number.isNaN(Number(n))) return "";
  return new Intl.NumberFormat(lang, { maximumFractionDigits: maxDigits }).format(Number(n));
}

/** A distance given in km, shown in the display units (QoL-15, web/units.js): "12.5 km" or "7.8 mi". */
export function fmtKm(km, maxDigits = 1) {
  if (km === null || km === undefined) return "";
  return isImperial() ? t("common.mi_value", { mi: fmtNumber(distFromKm(km), maxDigits) }) : t("common.km_value", { km: fmtNumber(km, maxDigits) });
}

/** A distance given in km as a bare number in the display units (table cells under a "km" / "mi" header). */
export function fmtDist(km, maxDigits = 1) {
  if (km === null || km === undefined) return "";
  return fmtNumber(distFromKm(km), maxDigits);
}

/** The unit word of a distance ("km" or "mi") and of a pace ("/km" or "/mi"), as labels and suffixes show them. */
export function distUnitLabel() { return t(isImperial() ? "common.mi_unit" : "common.km_unit"); }
export function paceUnitLabel() { return t(isImperial() ? "common.per_mi" : "common.per_km"); }

/** Seconds per km as a pace in the display units, without the unit ("4:25" or "7:07"). */
export function fmtPace(secPerKm) { return paceText(secPerKm); }

/** Seconds -> "55 min" or "1:10 h" (estimates). */
export function fmtDuration(sec) {
  if (sec === null || sec === undefined || Number.isNaN(Number(sec))) return "";
  const m = Math.round(Number(sec) / 60);
  if (m < 60) return t("common.duration_min", { value: fmtNumber(m, 0) });
  const h = Math.floor(m / 60);
  return t("common.duration_h", { value: `${h}:${String(m % 60).padStart(2, "0")}` });
}

/** A local ISO date ("2026-11-20") as a Date at local midnight (no UTC shift). */
export function parseDate(iso) {
  const [y, mo, d] = String(iso).slice(0, 10).split("-").map(Number);
  return new Date(y, mo - 1, d);
}

/** Local ISO date of a Date. */
export function isoDate(date) {
  const p = (n) => String(n).padStart(2, "0");
  return `${date.getFullYear()}-${p(date.getMonth() + 1)}-${p(date.getDate())}`;
}

/** "Wed, Nov 18, 2026" (style "long"), "Nov 18" ("short"), "Wed Nov 18" ("day"). */
export function fmtDate(iso, style = "long") {
  if (!iso) return "";
  const opts = style === "short" ? { month: "short", day: "numeric" }
    : style === "day" ? { weekday: "short", month: "short", day: "numeric" }
      : style === "month" ? { month: "long", year: "numeric" }
        : { weekday: "short", month: "short", day: "numeric", year: "numeric" };
  return new Intl.DateTimeFormat(lang, opts).format(parseDate(iso));
}

/** A local timestamp "2026-11-20T14:02:00" as "Nov 20, 14:02" (or "14:02" when it is today). */
export function fmtDateTime(isoLocal) {
  if (!isoLocal) return "";
  const [d, tm = "00:00:00"] = String(isoLocal).split("T");
  const [h, mi] = tm.split(":").map(Number);
  const date = parseDate(d);
  date.setHours(h, mi);
  const today = isoDate(new Date()) === d;
  const opts = today ? { hour: "2-digit", minute: "2-digit" } : { month: "short", day: "numeric", hour: "2-digit", minute: "2-digit" };
  return new Intl.DateTimeFormat(lang, opts).format(date);
}
