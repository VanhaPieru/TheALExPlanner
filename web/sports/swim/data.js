// What the swim screens share (WP17 M6, docs/sports/swim.md): the words of a line, the pool and its unit, a CSS as
// it is typed (per 100 of the profile pool's unit) and stored (per 100 m), and the swim zones' values (GET /api/zones).
// The screens compute nothing about a session: its times, its paces and its totals are the server's preview.

import { t, has, fmtNumber } from "../../i18n.js";
import * as api from "../../api.js";
import { state } from "../../state.js";
import { mmss } from "../../units.js";
import { sportData } from "../index.js";

export const KEY = "swim";
export const YARD_M = 0.9144;
export const LINE_TYPES = ["Warm-up", "Swim", "Main", "Cool-down"];
export const STROKES = ["free", "back", "breast", "fly", "im", "mixed", "any"];
export const DRILLS = ["kick", "pull", "drill"];
export const EQUIPMENT = ["fins", "kickboard", "paddles", "pull_buoy", "snorkel"];
export const PRESETS = [{ length: 25, unit: "m" }, { length: 50, unit: "m" }, { length: 25, unit: "yd" }];
export const POOL_LIMITS = { min: 10, max: 100 };
export const CSS_LIMITS = { min: 50, max: 240 };              // seconds per 100 m
export const NO_POOL = { length: 25, unit: "m" };

const set = (v) => v !== null && v !== undefined && v !== "";
const num = (v) => fmtNumber(v, 2);

// ----------------------------------------------------------------------------- the pool
export const profileSwim = (p = (state.ws || {}).profile) => (p && p.swim) || {};
export const profilePool = (p) => profileSwim(p).pool || NO_POOL;
/** The pool a workout's lines are read in: its own, else the profile's. */
export const poolOf = (workout) => (workout && workout.pool) || profilePool();
export const poolText = (pool) => `${num(pool.length)} ${pool.unit}`;
export const samePool = (a, b) => !!a && !!b && Number(a.length) === Number(b.length) && a.unit === b.unit;
export const toMetres = (value, unit) => (unit === "yd" ? value * YARD_M : value);
export const fromMetres = (metres, unit) => (unit === "yd" ? metres / YARD_M : metres);
/** Zones of the sport with what the profile makes of them (the sport's data: GET /api/zones). */
export const zoneRows = () => (sportData(KEY) || {}).zones || [];
export async function load() {
  const rows = await api.get("/api/zones");
  return { zones: rows.filter((r) => r.zone.sport === KEY) };
}

// ----------------------------------------------------------------------------- m:ss and the CSS
export { mmss };
/** "1:47", "1:37.8", as a CSS is stored and typed (the server's tenths). */
export function tenths(sec) {
  const all = Math.round(sec * 10);
  const whole = Math.floor(all / 10);
  return `${Math.floor(whole / 60)}:${String(whole % 60).padStart(2, "0")}${all % 10 ? `.${all % 10}` : ""}`;
}
/** Seconds of "1:47" or "1:37.8"; null when it isn't one. */
export function cssSeconds(text) {
  const m = /^(\d{1,2}):([0-5]\d)(?:[.,](\d))?$/.exec(String(text ?? "").trim());
  return m ? Number(m[1]) * 60 + Number(m[2]) + (m[3] ? Number(m[3]) / 10 : 0) : null;
}
/** A stored CSS (per 100 m) as it reads per 100 of `unit`: "1:47" -> "1:37.8" in yards. */
export function cssShown(stored, unit) {
  const sec = cssSeconds(stored);
  return sec === null ? stored ?? "" : tenths(unit === "yd" ? sec * YARD_M : sec);
}
/** What a typed CSS per 100 of `unit` stores; null: not a time. */
export function cssStored(text, unit) {
  const sec = cssSeconds(text);
  return sec === null ? null : tenths(unit === "yd" ? Math.round((sec / YARD_M) * 10) / 10 : sec);
}
export const cssInRange = (stored) => { const s = cssSeconds(stored); return s !== null && s >= CSS_LIMITS.min && s <= CSS_LIMITS.max; };
/** The range a typed CSS may have, in the unit it is typed in. */
export const cssRange = (unit) => ({ min: cssShown(mmss(CSS_LIMITS.min), unit), max: cssShown(mmss(CSS_LIMITS.max), unit) });

// ----------------------------------------------------------------------------- the words of a line
export const typeName = (key) => t(`swim.type.${key.toLowerCase().replace("-", "_")}`);      // "Cool-down" -> cool_down
export const strokeName = (key) => t(`swim.stroke.${key}`);
export const drillName = (key) => t(`swim.drill.${key}`);
export const equipmentName = (key) => t(`swim.equipment.${key}`);
export const effortName = (word) => (has(`enum.effort.${word}`) ? t(`enum.effort.${word}`) : word);
/** A name in the middle of a line: "Easy" -> "easy", "CSS" and "VO2max" as they are (the server's `spoken`). */
export const spoken = (name) => (name.slice(1) === name.slice(1).toLowerCase() ? name.toLowerCase() : name);

/** A stored rest ("0:20", "@1:50", "lap", "none") as a line says it: "20 s", "on 1:50", "lap", "". */
export function restText(rest) {
  if (!set(rest) || rest === "none") return "";
  if (rest === "lap") return t("swim.text.lap");
  if (String(rest).startsWith("@")) return t("swim.text.send_off", { time: String(rest).slice(1) });
  const m = /^(\d+):([0-5]\d)$/.exec(rest);
  const sec = m ? Number(m[1]) * 60 + Number(m[2]) : null;
  return sec !== null && sec < 60 ? t("swim.text.seconds", { count: sec }) : rest;
}

/** "10×200", "4×30 s", "10 min", "until lap": how much a line swims (a distance has no unit, as it is typed). */
export function amountText(b) {
  const length = !set(b.length) ? t("swim.text.until_lap") : b.unit === "s" ? t("swim.text.seconds", { count: num(b.length) })
    : b.unit === "min" ? t("swim.text.minutes", { count: num(b.length) }) : num(b.length);
  return `${Number(b.reps) > 1 ? `${b.reps}×` : ""}${length}`;
}

/** The zone a line swims at: its own, else its type's default one; null for none. */
export function zoneKeyOf(b, at) {
  if (b.target === "none") return null;
  return b.target || (at && at.typeDefaultZone) || null;
}

/** A line without what follows it: "10×200 kick back CSS, fins". */
export function wordsText(b, at) {
  const zone = zoneKeyOf(b, at);
  const words = [amountText(b), b.drill && b.drill !== "none" ? spoken(drillName(b.drill)) : null,
    b.stroke && b.stroke !== "free" ? spoken(strokeName(b.stroke)) : null,
    zone ? spoken((at && at.targetName ? at.targetName(zone) : zone) || zone) : null];
  const out = words.filter(Boolean).join(" ");
  return b.equipment && b.equipment !== "none" ? `${out}, ${spoken(equipmentName(b.equipment))}` : out;
}

/** The rest between the reps as a line writes it: " / 20 s", " on 1:50"; "" without reps or rest. */
export function betweenText(b) {
  if (!(Number(b.reps) > 1) || !set(b.rest) || b.rest === "none") return "";
  if (String(b.rest).startsWith("@")) return ` ${restText(b.rest)}`;
  return ` / ${restText(b.rest)}`;
}

/** What follows a line (after its last rep): the stored value, else what the server makes of none
 * (sports/swim.md#rest).
 *  `row` is the preview's row of the line, which knows whether it ends the workout. */
export function afterOf(b, { inRound = false, row = null } = {}) {
  if (Number(b.reps) > 1) return b.after || (row && row.after) || (inRound ? b.rest || "lap" : "lap");
  return b.after || b.rest || (row && row.after) || (inRound ? "none" : "lap");
}

/** How long a rest step lasts: "20 s", "1:00", "lap button". */
export const stepEnd = (b) => (b.ends === "Time" ? restText(b.time) || b.time || "?" : t("swim.text.lap_button"));
export const roundsText = (b) => [t("swim.text.rounds", { count: b.reps ?? 0 })].filter(Boolean).join(" · ");

/** Any block of a swim on one line (null for another kind): the lists that name blocks ("Add after", a day's). */
export function plainText(b, at = null) {
  if (b.kind === "swim") {
    const type = b.type && b.type !== "Swim" ? `${typeName(b.type)} ` : "";
    const after = restText(afterOf(b, { inRound: !!(at && at.parent) }));
    return `${type}${wordsText(b, at)}${betweenText(b)}${after ? ` · ${after}` : ""}${b.note ? ` · ${b.note}` : ""}`;
  }
  if (b.kind === "step") return [t("swim.rest"), stepEnd(b), b.note].filter(Boolean).join(" · ");
  return b.kind === "repeat" ? roundsText(b) : null;
}

/** The preview's row of a block id, rounds' rows included. */
export function previewRow(res, id) {
  for (const r of (res && res.rows) || []) {
    if (r.id === id) return r;
    const inner = r.rows ? previewRow({ rows: r.rows }, id) : null;
    if (inner) return inner;
  }
  return null;
}

/** A copy without the empty keys (a block as the server read it has every field). */
export function clean(b) {
  const out = Object.fromEntries(Object.entries(b).filter(([, v]) => v !== null && v !== undefined));
  if (out.blocks) out.blocks = out.blocks.map(clean);
  return out;
}
