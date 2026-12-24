// The strength screens' data (WP17 M2b): My exercises and the state of Garmin's list (GET /api/exercises and
// /api/exercise-catalogue), Garmin's names for the matches, the exercises typed but not saved yet, and the plain words of
// a line. The screens compute nothing about a session: its time, its steps and its warnings are the server's.

import { t, has, uiLanguage, enumLabel } from "../../i18n.js";
import * as api from "../../api.js";
import { state, enabledSports } from "../../state.js";
import { sportData, loadSportData } from "../index.js";

export const KEY = "strength";
export const UNITS = ["reps", "s", "min", "m"];
/** A new exercise's id until the server gives it one (POST/PUT /api/workouts `new_exercises`). */
export const NEW = "new:";

const data = () => sportData(KEY) || {};
export const rows = () => data().exercises || [];
export const catalogue = () => data().catalogue || { read: false };

let asked = false;
/** Once a page load: Garmin's list is read again when the copy is missing or old. Quiet when it can't be. */
function readCatalogueIfDue() {
  if (asked || !enabledSports().includes(KEY)) return;
  asked = true;
  api.post("/api/exercise-catalogue/read", { if_due: true }, { expectIssues: true })
    .then((res) => { if (res && res.read_now) loadSportData(); })
    .catch((e) => { e.handled = true; });
}

export async function load() {
  const [exercises, cat] = await Promise.all([
    api.get("/api/exercises", { query: { sport: KEY, lang: uiLanguage() } }),
    api.get("/api/exercise-catalogue"),
  ]);
  for (const x of exercises) if (x.garmin && x.garmin_info) remember(x.garmin, x.garmin_info);
  readCatalogueIfDue();
  return { exercises, catalogue: cat };
}

// ----------------------------------------------------------------------------- Garmin's names
const known = new Map();                    // "CATEGORY/KEY" -> {name, category_name, equipment}
const pair = (g) => `${g.category}/${g.key || ""}`;
export const keyWords = (key) => {
  const s = String(key || "").replace(/_/g, " ").trim().toLowerCase();
  return s ? s[0].toUpperCase() + s.slice(1) : "";
};
export function remember(garmin, info) {
  if (garmin && info && info.name) known.set(pair(garmin), { name: info.name, category_name: info.category_name, equipment: info.equipment || [] });
}
/** What to call a Garmin match: the name of the copy of the list, else its keys as words. */
export const garminInfo = (g) => (g ? known.get(pair(g)) || { name: keyWords(g.key || g.category), equipment: [] } : null);
export const equipmentName = (key) => (has(`strength.equipment.${key.toLowerCase()}`) ? t(`strength.equipment.${key.toLowerCase()}`) : keyWords(key));
export const muscleName = (key) => (has(`strength.muscle.${key.toLowerCase()}`) ? t(`strength.muscle.${key.toLowerCase()}`) : keyWords(key));
export const equipmentText = (info) => ((info && info.equipment) || []).map(equipmentName).join(", ");

// ----------------------------------------------------------------------------- exercises, saved and not
const pending = new Map();                  // "new:N" -> {id, name, sport, garmin, per_side, suggested}
let made = 0;

export const isNew = (id) => String(id || "").startsWith(NEW);
/** A name as it is compared (the server's fold_name): lower case, no accents, other characters as one space. */
export const fold = (name) => String(name || "").normalize("NFKD").replace(/[\u0300-\u036f]/g, "").toLowerCase()
  .replace(/[^a-z0-9]+/g, " ").trim();

const stored = () => ((state.ws || {}).exercises || []).filter((x) => x.sport === KEY);
export const myExercises = () => stored().slice().sort((a, b) => a.name.localeCompare(b.name, uiLanguage()));
export const exerciseOf = (id) => stored().find((x) => x.id === id) || pending.get(id) || null;
export const nameOf = (id) => (exerciseOf(id) || {}).name || id || "?";

export function* walk(blocks) {
  for (const b of blocks || []) {
    if (!b) continue;
    yield b;
    if (b.kind === "repeat") yield* walk(b.blocks);
  }
}

/** The longest name of an exercise (the server's EXERCISE_NAME_MAX). */
export const NAME_MAX = 80;

/** The exercise of this name: one of My exercises, else one already typed into these blocks. */
export function sameName(name, blocks = []) {
  const want = fold(name);
  if (!want) return null;
  return stored().find((x) => fold(x.name) === want)
    || [...walk(blocks)].map((b) => pending.get(b.exercise)).find((x) => x && fold(x.name) === want) || null;
}

/** The id of the exercise of this name, made (not saved) when there is none. */
export function exerciseFor(name, { garmin = null, perSide = false, suggested = false } = {}, blocks = []) {
  const have = sameName(name, blocks);
  if (have) return have.id;
  const id = `${NEW}${++made}`;
  pending.set(id, { id, name: String(name).replace(/\s+/g, " ").trim(), sport: KEY,
    ...(garmin ? { garmin: { category: garmin.category, key: garmin.key ?? null } } : {}),
    ...(perSide ? { per_side: true } : {}), suggested: !!(garmin && suggested) });
  return id;
}

/** An exercise as the API takes it. */
const body = (x) => ({ name: x.name, sport: KEY, ...(x.garmin ? { garmin: x.garmin } : {}), ...(x.per_side ? { per_side: true } : {}),
  ...(x.cue ? { cue: x.cue } : {}) });

const newIn = (blocks) => [...new Set([...walk(blocks)].map((b) => b.exercise).filter((id) => pending.has(id)))];

/** What a preview, a check or a save of these blocks sends beside them: the exercises that don't exist yet. */
export function extras(blocks) {
  const ids = newIn(blocks);
  return ids.length ? { new_exercises: ids.map((id) => ({ id, ...body(pending.get(id)) })) } : {};
}

/** An exercise typed here whose name My exercises has by now (another window, Claude, an import) is that one. */
export function useStored(blocks) {
  for (const b of walk(blocks)) {
    const have = pending.has(b.exercise) && sameName(pending.get(b.exercise).name);
    if (have) b.exercise = have.id;
  }
}

/** After a save: the new exercises of `sent` have real ids in `stored`; `blocks`, edited since, name them so too. */
export function saved(blocks, sent, stored) {
  const got = new Map([...walk(stored)].map((b) => [b.id, b.exercise]));
  const ids = new Map([...walk(sent)].filter((b) => isNew(b.exercise) && got.get(b.id)).map((b) => [b.exercise, got.get(b.id)]));
  for (const b of walk(blocks)) if (ids.has(b.exercise)) b.exercise = ids.get(b.exercise);
}

/** Save the new exercises of these blocks now, in one change, and put their real ids in (a plan day's: the plan that
 *  takes the day is saved later). */
export async function commit(blocks) {
  useStored(blocks);
  const missing = newIn(blocks).map((id) => ({ id, ...body(pending.get(id)) }));
  if (!missing.length) return;
  const { ids } = await api.post("/api/exercises/bulk", { sport: KEY, new_exercises: missing }, { expectIssues: true });
  for (const b of walk(blocks)) if (ids[b.exercise]) b.exercise = ids[b.exercise];
}

let changing = Promise.resolve();
/** Change an exercise: a new one in memory, a saved one at once (PUT). One change at a time, each made on the exercise as
 *  it is stored now: the plan on screen may not have the change before it yet, and would put it back. */
export async function changeExercise(id, changes) {
  const x = exerciseOf(id);
  if (!x) return null;
  if (isNew(id)) {
    Object.assign(x, changes, { suggested: false });
    if (!x.garmin) delete x.garmin;
    return x;
  }
  const run = changing.then(async () => {
    const now = (await api.get("/api/exercises", { query: { sport: KEY } })).find((e) => e.id === id) || x;
    const next = { name: now.name, sport: now.sport, garmin: now.garmin || null, per_side: now.per_side || null, cue: now.cue || null, ...changes };
    return api.put(`/api/exercises/${encodeURIComponent(id)}`, next);
  });
  changing = run.catch(() => {});
  return run;
}

// ----------------------------------------------------------------------------- rest
/** A typed rest: null (the default), "lap", "none" or "m:ss" ("90" is 1:30); undefined when it can't be read. */
export function parseRest(text) {
  const s = String(text ?? "").trim().toLowerCase();
  if (!s) return null;
  if (["lap", "tour", "bouton lap", t("strength.rest.lap").toLowerCase()].includes(s)) return "lap";
  if (["none", "no", "0", "0:00", "aucun", "non", t("strength.rest.none").toLowerCase()].includes(s)) return "none";
  const m = /^(?:(\d{1,3}):([0-5]\d)|(\d{1,4})\s*(?:s|sec)?)$/.exec(s);
  if (!m) return undefined;
  const sec = m[3] !== undefined ? Number(m[3]) : Number(m[1]) * 60 + Number(m[2]);
  if (!sec) return "none";
  return sec < 60000 ? `${Math.floor(sec / 60)}:${String(sec % 60).padStart(2, "0")}` : undefined;
}
export const restValueText = (v) => (v === "lap" || !v ? t("strength.rest.lap") : v === "none" ? t("strength.rest.none") : v);
/** The rest a line without its own gets. */
export const defaultRest = (workout) => (workout && workout.rest) || ((state.ws || {}).settings || {}).rest_between_sets || "lap";

// ----------------------------------------------------------------------------- a line in words
const set = (v) => v !== null && v !== undefined && v !== "";
export const perSide = (b) => (set(b.per_side) ? !!b.per_side : !!(exerciseOf(b.exercise) || {}).per_side);
const num = (v) => new Intl.NumberFormat(uiLanguage()).format(v);

/** "3 × 8 /side", "2 × 30 s", "10 reps", "2 sets", "until Lap". */
export function amountText(b, inRound = false) {
  const sets = !inRound && set(b.sets) ? Number(b.sets) : null;
  const side = perSide(b);
  if (set(b.length)) {
    const unit = b.unit || "reps";
    const many = sets > 1 || (sets === 1 && unit === "reps");
    const amount = unit === "reps" && !many ? t("strength.text.reps", { count: num(b.length) })
      : `${num(b.length)}${unit === "reps" ? "" : ` ${t(`strength.unit.${unit}`)}`}`;
    return `${many ? `${sets} × ` : ""}${amount}${side ? ` ${t("strength.text.per_side")}` : ""}`;
  }
  const what = sets ? t("strength.text.sets_only", { count: sets }) : t("strength.rest.lap");
  return side ? `${what} · ${t("strength.text.each_side")}` : what;
}

/** A warm-up, rest or cool-down: how long it lasts. */
export const stepEnd = (b) => (b.ends === "Time" ? b.time || "?" : t("strength.rest.lap"));
export const roundsText = (b) => [t("strength.text.rounds", { count: b.reps ?? 0 }), b.skip_last ? t("strength.text.skip_last") : null].filter(Boolean).join(" · ");
export const lineRest = (b, inRound) => (!inRound && set(b.rest) ? (b.rest === "none" ? t("strength.rest.none") : t("strength.text.rest", { rest: restValueText(b.rest) })) : null);

/** Any block of a strength workout on one line (null for another kind). */
export function plainText(b, inRound = false) {
  if (b.kind === "exercise") return [`${nameOf(b.exercise)} ${amountText(b, inRound)}`, b.load, lineRest(b, inRound), b.note].filter(Boolean).join(" · ");
  if (b.kind === "step") return [enumLabel("step_type", b.type), stepEnd(b), b.note].filter(Boolean).join(" · ");
  return b.kind === "repeat" ? roundsText(b) : null;
}
