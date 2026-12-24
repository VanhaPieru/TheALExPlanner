// The API's own messages in the UI language (QoL-17, docs/language-and-units.md#api-messages).
//
// The API sends every message a user may see with a stable code and params next to its English text:
//   error body   {error, code, params, issues, detail}
//   issue / row  {message, code, params, ...}
//   other field  {<name>, <name>_code, <name>_params}   (e.g. a result's "reason")
//   text list    {<name>: [text, ...], <name>_codes: [{code, params} | null, ...]}
//   header       X-Alex-Warning (English) + X-Alex-Warning-Code ({"code", "params"} as JSON)
// localize() is called by api.js on every JSON answer: it replaces those texts in place with `api.<code>` of the UI
// language (en.json / fr.json), params filled in, and keeps the English (non-enumerable, never sent back) so a
// language switch can redo it. A code the strings don't know keeps the English text; in English the API's own text is
// shown as sent (en.json holds the same templates, tests/test_api_messages.py). A param may itself be a message
// ({code, params, text}); a number is formatted for the language (no grouping, so a year stays 2026); a decimal
// number written as text ("5.2 km") gets the language's decimal sign.

import { has, t, uiLanguage, language } from "./i18n.js";

const EN = Symbol("english");               // the English text of a field, per object: {field: text}

/** The text of one coded message in the UI language; `english` when the code is unknown or the UI is in English. */
export function apiText(code, params, english) {
  const key = code && code.startsWith("enum.") ? code : `api.${code}`;       // a word the screens have already (a sport)
  if (!code || uiLanguage() === "en" || !has(key)) return english == null ? "" : String(english);
  const p = {};
  for (const [k, v] of Object.entries(params || {})) p[k] = param(v);
  return t(key, p);
}

function param(v) {
  if (v && typeof v === "object" && typeof v.code === "string") return apiText(v.code, v.params, v.text);
  if (typeof v === "number") {
    return new Intl.NumberFormat(language(), { maximumFractionDigits: 2, useGrouping: false }).format(v);
  }
  if (typeof v === "string") return decimals(v);
  return v == null ? "" : String(v);
}

const DECIMAL = /^(-?\d+)\.(\d+)(\s*(?:km|mi|m|s|h|min|%|bpm|\/km|\/mi)?)$/;

/** "5.2 km" -> "5,2 km" in French (only a lone decimal number, with or without a unit; paces and dates unchanged). */
function decimals(s) {
  const m = DECIMAL.exec(s);
  if (!m) return s;
  const sep = new Intl.NumberFormat(language()).formatToParts(1.5).find((x) => x.type === "decimal");
  return sep ? `${m[1]}${sep.value}${m[2]}${m[3]}` : s;
}

function english(o, field) {
  const saved = o[EN];
  if (saved && field in saved) return saved[field];
  if (!saved) Object.defineProperty(o, EN, { value: {}, enumerable: false });
  o[EN][field] = o[field];
  return o[field];
}

function translateField(o, field, code, params) {
  if (typeof o[field] !== "string" || typeof code !== "string") return;
  o[field] = apiText(code, params, english(o, field));
}

/** Replace the coded texts of an API answer (any depth) by the UI language's; returns `data`. */
export function localize(data) {
  walk(data, 0);
  return data;
}

function walk(o, depth) {
  if (!o || typeof o !== "object" || depth > 40) return;
  if (Array.isArray(o)) { for (const x of o) walk(x, depth + 1); return; }
  if (typeof o.code === "string" && o.params && typeof o.params === "object") {
    translateField(o, "message", o.code, o.params);
    translateField(o, "error", o.code, o.params);
  }
  for (const k of Object.keys(o)) {
    const v = o[k];
    if (typeof v === "string" && typeof o[`${k}_code`] === "string") translateField(o, k, o[`${k}_code`], o[`${k}_params`]);
    else if (Array.isArray(v) && Array.isArray(o[`${k}_codes`])) {
      const codes = o[`${k}_codes`];
      const saved = english(o, k);
      const en = Array.isArray(saved) ? saved.slice() : v.slice();
      if (!Array.isArray(saved)) o[EN][k] = en;
      o[k] = en.map((text, i) => (codes[i] && typeof text === "string" ? apiText(codes[i].code, codes[i].params, text) : text));
    } else if (v && typeof v === "object" && k !== "params" && !k.endsWith("_params") && !k.endsWith("_codes")) walk(v, depth + 1);
  }
}

/** The X-Alex-Warning header in the UI language (its X-Alex-Warning-Code holds {"code", "params"}). */
export function headerText(text, codeHeader) {
  if (!codeHeader) return text;
  try {
    const c = JSON.parse(codeHeader);
    return apiText(c.code, c.params, text);
  } catch (e) { return text; }
}
