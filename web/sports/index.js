// What a screen does differently per sport (WP17, docs/sports/README.md#in-the-browser). One file per sport in this
// folder (listed in modules.js), holding only what differs from the neutral defaults below; a sport without a file gets
// the defaults and its vocabulary (GET /api/sports: step types, end kinds, set kinds, units, session size, fill,
// halfway, repeat depth, its own block kinds). The screens call these; none of them names a sport
// (tests/test_web_static.py).
//
//   sportUI(key)          the sport's hooks: the defaults, then its own file's; .info = its vocabulary, .key
//   profileSport()        the sport whose paces the Profile and the welcome page edit
//   sizeOf / sizeText     a session's size: km, or a duration ("h:mm") for a sport sized by time
//   totalsInKm / totalsInOwnUnit / ownTotal   what a sport's weeks are told in: km, a distance in a unit of its own (the
//                         server's text: "4800 m"), else a time
//   ownBlockText / ownBlockControls   the plain text and fields of a block of a sport's own kind
//   loadSportData / sportData         a sport's own data (its lists), read once and again when the plan changes
//   mountPanels           a sport's own section of the Profile or the Settings
//
// A sport's file, by group. Everything is optional; the screens never ask which sport it is.
//
//   words: {name: i18n key}       its words where the shared text would say "step" or "repeat" (WORDS lists them)
//   newStep, newSet, ...          the values a new item starts with (NEUTRAL lists them); newSet(info, kind) gives
//                                 {kind, segment} or {kind, sets, segments}
//   setZoneValues                 true: the set builder's zone choices say what the profile makes of them
//   firstSetIsMain                the first set added to a new workout becomes its main set (and so names its type)
//   blocks: {                     its blocks, in the workout builder and the day editor alike
//     collapsed                   true: a block reads as its text, a click opens its fields, one open at a time
//     liveRows                    true: a row says something of the preview (at.preview()), so it is drawn again after
//                                 each answer
//     tidy(blocks)                after a block was removed or moved in the builder: put right what depends on the order
//     text(b, at)                 one line for any block, or null for the shared text
//     row(b, at)                  what a row shows instead of that line (a node; no kind tag then), or null
//     addAfter                    false: no "Add after"; a new block goes at the end, before a closing step
//     extras(blocks)              what a preview, a check or a save of these blocks sends beside them
//     commit(blocks) -> promise   a plan day's blocks, just before the plan takes the day (saves what they name and
//                                 don't have yet: the plan is saved later); every other save sends extras() along
//     saved(blocks, sent, stored) after a save: `blocks` (maybe edited since) take what the stored ones got of it
//     typing: {left(ed),          is something typed that the blocks don't have yet? It counts as unsaved
//              enter(ed) -> promise of bool   before a save: put it in the blocks; false: it says why not, and has the focus
//              forget(ed, id)}    another draft (no id), one line's values are reset (its id), or every line's (null)
//     dragInto(b, round)          may a block be dragged into that round? Set: blocks are dragged into and out of rounds
//     moved(b, round)             a block was dragged into `round` (null: out of one): drop what doesn't go there
//     editor(b, at, ed)           the fields of any block (a node), or null for the shared ones
//     newRepeat(ui)               the blocks a new repeat starts with (no ids)
//     add(ed, into)               the "+ ..." buttons: under the blocks, or inside the repeat `into`
//     fields(target, at, ed)      its own fields beside a step's (and a day's) or a set segment's: nodes. A segment has
//                                 at = {segment: its index, kind: the set's}; ed.patch(target, values) writes them
//   }
//   workout: {                    what belongs to the whole workout
//     keep: [names]               its own workout fields: kept by a save, a copy and the new workout template
//     fields(ed)                  their controls (nodes beside the type)
//     namePattern                 false (or a function of the workout saying so): the name is the name, no pattern to type
//     shown(workout)              false: the workout has no lines, so no list and no "+ ..." row
//     previewAt                   false: no "Preview at" size beside the builder's preview
//     examples: {file, labelKey}  a share file of example workouts, offered in the library while the sport has none
//   }
//   headline(row, session)        what a done session says in one line, for a sport whose sessions aren't told as km and pace:
//                                 row = a session's `actual`, an activity or a record's done block, with distance_km or
//                                 distance_m, duration_s, sets, reps; `session` is its session, when it is known.
//                                 Default: "24 min · 14 sets · 132 reps"
//   done: {                       a done session (views/planned-done.js):
//     own                         for a sport whose totals are in a unit of its own, how it says a done session:
//                                 {distance(metres, session), pace(metres, seconds, session), target(step's pace, session)}
//     table(record)               its own tables in place of the steps and laps (a node), or null for the shared ones. The
//                                 record's `lines` are the rows of the server's SportModule.done_rows (none without the
//                                 activity's details); with a table the shared sentence on laps isn't shown either
//     chart                       {channel, every, unit, keyKey, ariaKey}: the series channel its chart draws in place of
//                                 the pace, averaged over `every` seconds (its key's words say so), beside the heart rate.
//                                 The line has the channel's name as its class. null: pace and heart rate
//     powerHelp                   one sentence under a table that shows watts (i18n key)
//     rowsMissing                 the sentence, beside "Fetch details", when the record has no `lines`: they were never read
//                                 (i18n key). null: only a read of the summary alone is said
//     fetchHelp                   the help of "Fetch details" for a sport that asks Garmin for more (i18n key)
//   }
//   day: {phases,                 whether its days have the "+ strength" phase
//         fields(workout),        the size fields a session of this workout may have (["km"], ["duration"], []), or null
//                                 for the vocabulary's session_fields
//         replacesPhases,         its sessions take that note's place: while it is in use only a day that still has a
//                                 note keeps the picker
//         removable(b),           a workout's line a day may leave out (beside the sets and own kinds it already may)
//         frozen(snapshot)}       how a past day's lines show (a node), or null for the summary
//   preview: {step(s, res),       one more line under a step of the preview (text or a node), or null
//             list(res, steps)}   the whole list of the preview (a node), or null for the shared one
//   data: {load()}                -> a promise of its own data; sportData(key) gives it, "sport-data" says it changed
//   profile, settings: {titleKey, mount(el, ctx) -> stop()}   its own section on that page. The Profile's ctx:
//                                 {profile() (with what was just saved), save(change(p), {root, note}) -> promise of
//                                 bool (issues go to `root`, the impact line to `note`), history(key) -> the sport's
//                                 dated changes}
//     beside                      true: on its tab the Profile shows its section beside its zones
//   zones: {titleKey, mode(profile), newHr, newPower, newCss, newEffort, efforts}   the Profile's zones of this sport:
//                                 their title, what "Profile default" means (a sport whose zones aren't the paces of the
//                                 Profile needs one), the values a new definition starts with ({offset} from the CSS, an
//                                 effort's word) and the efforts offered
//   dated: {parts, words, theirs(change), groups(profile, change)}   the values a dated change may hold for this sport
//                                 (views/pace-history.js): the change's keys it owns, the i18n keys of its words, the
//                                 key of what another tab says of them, and [{titleKey, fields}]
//   paces: {keys, base, zoneMode} the sport whose paces the Profile edits
//
// at = where a block is: {sport, item (the workout), parent (the repeat it is in, or null), depth, preview() (the last
//      answer or null)}; for an editor also library (the day editor: the library's line, for placeholders; else null) and typed (the values typed here).
// ed = the editor it is in, the same in the builder and the day editor:
//      {day (true in the day editor), sport, ui, item, preview() (the last answer or null), onPreview(fn),
//       patch(block, {field: value}) (null clears; a day goes back to the library's), set({field: value}) (the workout's
//       own fields, builder only), add(blocks, into, {at: "start" | "end", before: id, open: false}) (one or several,
//       given their ids), blocks() (every block of what is edited, flat), close() (the open line), open(id) (a line's
//       fields), redraw(), typing() (what blocks.typing.left says may have changed)}

import { h } from "../components/dom.js";
import { t, has as hasKey, enumLabel, fmtKm, fmtDist, fmtDuration, fmtNumber } from "../i18n.js";
import { numberInput, paceInput, textInput } from "../components/inputs.js";
import { state, sportInfo, sportOf, defaultSport, enabledSports, multiSport, emit } from "../state.js";
import { defaultKm } from "../units.js";
import { SPORT_MODULES } from "./modules.js";

const MODULES = Object.fromEntries(SPORT_MODULES.map((m) => [m.key, m]));
/** The core's block kinds (every other kind is a sport's own). */
export const CORE_KINDS = ["step", "set", "repeat"];
const present = (v) => v !== null && v !== undefined && v !== "";

// ----------------------------------------------------------------------------- neutral defaults
const WORDS = {
  addStep: "workouts.builder.add_step_any",
  addStepIn: "workouts.builder.add_step_in_any",
  dayAddStep: "day_editor.add_step_any",
  stepKind: "workouts.builder.step_kind_any",
  refusedNest: "workouts.builder.refused_nest_any",
  noBlocks: "workouts.builder.no_blocks_any",
  defaultZone: "workouts.builder.default_zone_any",
  addRepeat: "workouts.builder.add_repeat",
  addInside: "workouts.builder.add_inside",
  repeatKind: "enum.block_kind.repeat",
  reps: "workouts.builder.reps",
  skipLast: "workouts.builder.skip_last_step",
  edited: "preview.edited_any",
  typesHelp: "workouts.types.help_any",
  resetTemplate: "workouts.template.reset_confirm_any",
  blocksHelp: "workouts.builder.blocks_help",
  patternHelp: "workouts.builder.pattern_help",   // under the name pattern (a sport never told in km says its own)
  frozenHelp: "day_editor.frozen_help",
  quickAddPlaceholder: null,             // quick add's own placeholder and help, both or neither: an example of the
  quickAddHelp: null,                    //   sport, "{name}" is the workout on screen
  quickAddExamples: false,               //   true: the server's examples take the help's place once it has answered
  plainStep: null,                       //   the Done table's word for a step of no particular kind (running's else)
  planOnly: "sync.dry_run.plan_only",    // the Sync page's line on the sessions that are never sent (counted string)
};

/** The step type a new step gets: the first one that neither opens nor closes a workout. */
const mainStepType = (info) => info.step_types.find((x) => x === "Interval")
  || info.step_types.find((x) => x !== info.closing_step_type) || info.step_types[0] || "";

/** The value a step needs when it starts ending this way (only filled where the step has none). */
const endValue = (end, info) => ({
  Distance: { km: defaultKm(1, 1) }, Time: { time: "5:00" }, "Lap button": measuresKm(info) ? { lap_km: defaultKm(0.2, 0.25) } : {},
  Fill: { share: 1 },
})[end] || {};

/** A "+ ..." button, as the add rows show them. */
export const addButton = (action, label, onclick, primary = false) => h("button", {
  type: "button", class: ["btn", "small", primary && "primary"], dataset: { action }, onclick }, label);

/** The shared "+ ..." buttons: what the vocabulary has (a step, a set, a repeat, the sport's own kinds). Inside a
 *  repeat a set is offered too where repeats go two deep (a set in a repeat is what the second level is for). */
function addButtons(ed, into) {
  const { ui, day } = ed;
  const { info, words } = ui;
  const addSet = (where) => {
    const sets = (state.ws.sets || []).filter((s) => sportOf(s) === ed.sport);
    const s = sets.find((x) => x.kind === ui.preferredSetKind) || sets[0];
    if (s) ed.add([{ kind: "set", set: s.id }], where);
    else ed.noSet();
  };
  if (into) {
    return [addButton("add-step-in", t(words.addStepIn), () => ed.add([{ kind: "step", ...ui.repeatStep(info) }], into)),
      info.set_kinds.length && info.max_repeat_depth > 1 ? addButton("add-set-in", t("workouts.builder.add_set_in"), () => addSet(into)) : null];
  }
  const step = info.step_types.length
    ? addButton("add-step", t(day ? words.dayAddStep : words.addStep), () => ed.add([{ kind: "step", ...ui.newStep(info) }])) : null;
  const set = info.set_kinds.length ? addButton("add-set", t(day ? "day_editor.add_set" : "workouts.builder.add_set"), () => addSet(), !day) : null;
  const own = Object.keys(info.block_kinds).map((kind) => addButton(`add-${kind}`,
    t("workouts.builder.add_block_kind", { kind: enumLabel("block_kind", kind) }), () => ed.add([ui.newBlock(kind, info.block_kinds[kind])])));
  if (day) return [set, step, ...own];
  return [step, set, addButton("add-repeat", t(words.addRepeat),
    () => ed.add([{ kind: "repeat", reps: 3, skip_last: false, blocks: ui.blocks.newRepeat(ui) }])), ...own];
}

const NEUTRAL = {
  words: WORDS,
  newStep(info) {
    const ends = info.end_kinds.find((x) => x !== "Fill") || "Time";
    return { type: mainStepType(info), ends, ...endValue(ends, info) };
  },
  repeatStep(info) {
    return info.end_kinds.includes("Time") ? { type: mainStepType(info), ends: "Time", time: "1:00" } : this.newStep(info);
  },
  endValue,
  progressType: null,
  preferredSetKind: null,
  patternHead: "{extras}",
  newSet(info) {
    return { kind: info.set_kinds[0] || "", segment: { reps: 4, length: 100, unit: info.units[0] || "m", recovery: null } };
  },
  recovery: (by) => ({ "% of rep": { pct: 50 }, Time: { time: "1:00" }, Distance: { km: 0.1 },
    "Lap button": { lap_km: defaultKm(0.05, 0.05) } })[by],
  segmentLength: 100,
  sampleLength: { m: 100, km: 5, mi: 3, min: 10, s: 30 },
  sampleReps: {},
  /** The size a new session starts with when its sport needs one. */
  sizeDefault: () => ({ km: defaultKm(10, 6), duration: "1:00" }),
  /** A size nobody typed that the workout doesn't fit: the one that does, read from the preview's refusal; null keeps
   *  the refusal. */
  sizeThatFits: (issues) => null,
  /** A new block of a sport's own kind: the fields it uses, with a starting value. */
  newBlock(kind, fields) {
    const out = { kind };
    if (fields.includes("reps")) out.reps = 10;
    if (fields.includes("time")) out.time = "1:00";
    return out;
  },
  blocks: {
    collapsed: false,
    liveRows: false,
    tidy: () => {},
    text: () => null,
    row: () => null,
    editor: () => null,
    newRepeat: (ui) => [{ kind: "step", ...ui.repeatStep(ui.info) }],
    add: addButtons,
    addAfter: true,
    extras: () => ({}),
    commit: null,
    dragInto: null,
    moved: () => {},
    saved: () => {},
    typing: { left: () => false, enter: async () => true, forget: () => {} },
    fields: () => [],
  },
  workout: { keep: [], fields: () => [], namePattern: true, shown: () => true, previewAt: true, examples: null },
  /** A done session without a distance (planned-vs-done.md#strength): "24 min · 14 sets · 132 reps". */
  headline: (a) => [a.duration_s ? fmtDuration(a.duration_s) : null, a.sets ? t("done.sets", { count: a.sets }) : null,
    a.reps ? t("done.reps", { count: a.reps }) : null].filter(Boolean).join(" · "),
  done: { own: null, table: () => null, chart: null, powerHelp: null, rowsMissing: null, fetchHelp: null },
  day: { phases: false, replacesPhases: false, fields: () => null, removable: () => false, frozen: () => null },
  preview: { step: () => null, list: () => null },
  zones: { titleKey: "zones.title", mode: null, newHr: { basis: "max", low: null, high: 75 }, newPower: { low: 56, high: 75 },
    newCss: { offset: 0 }, newEffort: "moderate",
    // the efforts the watch knows (alex/model.py Zone.effort), in the order they are offered
    efforts: ["recovery", "easy", "moderate", "hard", "very_hard", "all_out", "ascend", "descend"] },
  setZoneValues: false,
  firstSetIsMain: false,
  dated: null,
  data: null,
  profile: null,
  settings: null,
  paces: null,
};
const GROUPS = ["words", "blocks", "workout", "done", "day", "preview", "zones"];      // filled in member by member

/** The hooks of a sport (the default sport when none is given). */
export function sportUI(key) {
  const k = key || defaultSport();
  const own = MODULES[k] || {};
  const ui = { ...NEUTRAL, ...own, key: k, info: sportInfo(k) };
  for (const g of GROUPS) ui[g] = { ...NEUTRAL[g], ...own[g] };
  return ui;
}

/** The words of a text shared by every sport's items: the sport's own while the athlete uses one, else the neutral. */
export const sharedWords = () => (multiSport() ? WORDS : sportUI().words);

/** The words for the sessions that are never sent (words.planOnly): those of the one sport in use that has its own (the
 *  server only counts them), else the neutral ones. */
export function planOnlyWord() {
  const own = [...new Set(enabledSports().map((k) => sportUI(k).words.planOnly))].filter((k) => k !== WORDS.planOnly);
  return own.length === 1 ? own[0] : WORDS.planOnly;
}

/** The sport whose profile section the Profile page and the welcome page edit (its paces, race results and default
 *  zone mode), with its pace keys as the server lists them. */
export function profileSport() {
  const ui = sportUI((SPORT_MODULES.find((m) => m.paces) || SPORT_MODULES[0]).key);
  const listed = ui.info.profile_pace_keys;
  return {
    key: ui.key,
    basePace: ui.paces.base,
    zoneMode: ui.paces.zoneMode,
    zoneModes: ui.info.zone_modes,
    paceKeys: listed && listed.length ? listed : ui.paces.keys,
    /** The sport's own part of a profile (or of a dated profile change): {} when it has none. */
    of: (p) => (p && p[ui.key]) || {},
    /** The same, created on the object when missing (to write into it). */
    ensure(p) {
      p[ui.key] = p[ui.key] || { paces: {}, race_results: [], zone_mode: ui.paces.zoneMode };
      p[ui.key].paces = p[ui.key].paces || {};
      return p[ui.key];
    },
    /** A dated change's own part: {<sport>: {paces}}. */
    change: (paces) => ({ [ui.key]: { paces } }),
    /** An issue path inside the sport's part ("<sport>.paces.easy"). */
    path: (rest) => `${ui.key}.${rest}`,
  };
}

// ----------------------------------------------------------------------------- a sport's own data and pages
const loaded = new Map();                  // sport key -> what its data.load() gave last
let loads = 0;

/** What the sport's data.load() gave (undefined until it has answered). */
export const sportData = (key) => loaded.get(key || defaultSport());

/** Read the data of the sports in use (and of those a workout is still in), at the start and after each change of the
 *  plan. "sport-data" is sent for a sport whose data is new: an open screen draws itself again only then. A failed read
 *  keeps what was there. */
export async function loadSportData() {
  const mine = ++loads;
  const used = new Set([...enabledSports(), ...((state.ws || {}).workouts || []).map((w) => w.sport)]);
  await Promise.all(SPORT_MODULES.filter((m) => m.data && used.has(m.key)).map(async (m) => {
    let got;
    try { got = await m.data.load(); } catch (e) { e.handled = true; return; }
    if (mine !== loads || JSON.stringify(got) === JSON.stringify(loaded.get(m.key))) return;
    loaded.set(m.key, got);
    emit("sport-data", m.key);
  }));
}

/** The own sections of the sports in use on a page ("profile" or "settings"), drawn into `box`; ctx is what the page
 *  offers them (Settings: get() and save(change)). Returns {refresh() (the sports in use may have changed), stop()}. */
export function mountPanels(box, page, ctx = {}) {
  let shown = null;
  let stops = [];
  const stop = () => { stops.forEach((fn) => fn && fn()); stops = []; };
  const refresh = () => {
    const mine = SPORT_MODULES.filter((m) => m[page] && enabledSports().includes(m.key))
      .sort((a, b) => enabledSports().indexOf(a.key) - enabledSports().indexOf(b.key));
    const keys = mine.map((m) => m.key).join(" ");
    if (keys === shown) return;
    shown = keys;
    stop();
    box.textContent = "";
    for (const m of mine) {
      const body = h("div");
      box.appendChild(h("section", { class: "panel", dataset: { sportPanel: m.key, ...(multiSport() ? { multisport: "" } : {}) } },
        h("h2", null, m[page].titleKey ? t(m[page].titleKey) : enumLabel("sport", m.key)), body));
      stops.push(m[page].mount(body, ctx));
    }
  };
  refresh();
  return { refresh, stop };
}

// ----------------------------------------------------------------------------- the size of a session (D-W357)
/** Whether a block tree has a Fill step, at any depth. */
export const hasFill = (blocks) => (blocks || []).some((b) => (b.kind === "step" && b.ends === "Fill")
  || (b.kind === "repeat" && hasFill(b.blocks)));

/** What a session of this workout is sized by (the sport's day.fields, else its vocabulary): {km, duration} say which
 *  fields it may have, `required` whether it needs one of them (the server's rule: the workout's Fill has nothing to
 *  share otherwise). */
export function sizeOf(sport, workout) {
  const info = sportInfo(sport);
  const fields = sportUI(sport).day.fields(workout || null) || info.session_fields || [];
  const required = fields.length > 0 && (info.fill === "required" || (info.fill === "optional" && hasFill((workout || {}).blocks)));
  return { km: fields.includes("km"), duration: fields.includes("duration"), required };
}

/** Whether a sport counts distance at all (yes until its vocabulary has loaded). */
export const measuresKm = (info) => !info.sport || info.size_kinds.includes("distance");

/** Whether a sport's targets can be a pace: without one a done session has no pace to compare
 * (planned-vs-done.md#bike). */
export const hasPace = (info) => !info.sport || info.target_kinds.includes("Pace");

/** Whether a sport's week and range totals are in km: its usual size is a distance
 * (sports/README.md#sizes-and-week-totals: a ride's are hours). */
export const totalsInKm = (info) => !info.sport || info.size_kinds[0] === "distance";

/** Whether they are a distance in a unit of the sport's own (metres or yards of a pool): the server writes them. */
export const totalsInOwnUnit = (info) => !!info.measures_distance && !totalsInKm(info);

/** A week's or a phase's total in such a unit, as the server writes it ("4800 m"); null for one in km or in time. */
export const ownTotal = (total) => (total && total.unit !== "km" && total.unit !== "time" ? total.text : null);

/** The only sport in use has distances but doesn't total them in km: its totals take the per-sport form even alone. */
export const timedAlone = () => {
  const on = enabledSports();
  return on.length === 1 && !totalsInKm(sportInfo(on[0])) && (measuresKm(sportInfo(on[0])) || totalsInOwnUnit(sportInfo(on[0])));
};

/** A time total beside the distances of the sessions that have no time: "5h15", "1h15 + 40 km". */
export const timeAndKm = (seconds, km) => [seconds || !km ? fmtDuration(seconds) : null, km ? fmtKm(km, 0) : null].filter(Boolean).join(" + ");

/** Whether a km is worth showing: a sport that doesn't count distance has 0 km everywhere, and one with a unit of its own
 *  is never told in km. */
export const showsKm = (sport, km) => !totalsInOwnUnit(sportInfo(sport)) && (km > 0 || measuresKm(sportInfo(sport)));

/** Whether a sport's steps can have a target (one that sends none has no zone to pick either). */
export const hasTargets = (info) => info.target_kinds.some((k) => k !== "None");

/** "1:15" (h:mm) -> 4500 seconds; 0 when it isn't one. */
export function hmmSeconds(v) {
  const m = /^(\d{1,3}):([0-5]\d)$/.exec(String(v || ""));
  return m ? Number(m[1]) * 3600 + Number(m[2]) * 60 : 0;
}

/** A duration as names hold it (the server's {size}): "1h15", "2h", "45 min". */
function nameHours(sec) {
  const minutes = Math.round(sec / 60);
  const hh = Math.floor(minutes / 60);
  const mm = minutes % 60;
  return hh && mm ? `${hh}h${String(mm).padStart(2, "0")}` : hh ? `${hh}h` : `${mm} min`;
}

const byTime = (x) => !!x && present(x.duration) && !x.km;      // a frozen snapshot of one has km 0

/** The seconds of a session without a km: its duration, else the server's own estimate (`duration_s` of a resolved row,
 *  for a sport whose sessions need no size). */
const seconds = (x) => (present(x.duration) ? hmmSeconds(x.duration) : x.km ? 0 : x.duration_s || 0);

/** A session's or plan day's size with its unit: "10 km", or its duration. `km` overrides the stored km (a frozen
 *  day's snapshot). "" when it has none. */
export function sizeText(x, maxDigits = 1, km = x && x.km) {
  if (x && !km && seconds(x)) return fmtDuration(seconds(x));
  return fmtKm(km, maxDigits);
}

/** The same as a bare number for a table cell under a "km" / "mi" header (a duration keeps its unit). */
export function sizeCell(x, km = x && x.km) {
  if (x && !km && seconds(x)) return fmtDuration(seconds(x));
  return fmtDist(km);
}

/** A session's name beside which its size is shown: a time-sized one doesn't say it twice. */
export function chipName(name, x) {
  if (!byTime(x)) return name;
  const end = ` · ${nameHours(hmmSeconds(x.duration))}`;
  return name && name.endsWith(end) ? name.slice(0, -end.length) : name;
}

// ---------------------------------------------------------------------- a sport's own block kinds (sports/README.md)
export const isOwnKind = (kind) => !CORE_KINDS.includes(kind);

/** The fields of an own block, as words: "10 reps · 1:00 · Squat". */
export function ownBlockText(b) {
  return [
    present(b.reps) ? t("workouts.block.reps_n", { count: b.reps }) : null,
    present(b.time) ? b.time : null,
    present(b.km) ? fmtKm(b.km, 2) : null,
    present(b.share) ? fmtNumber(b.share, 2) : null,
    present(b.note) ? b.note : null,
  ].filter(Boolean).join(" · ") || enumLabel("block_kind", b.kind);
}

const FIELD_KEYS = { reps: "workouts.builder.reps", time: "workouts.builder.step_time", note: "workouts.builder.step_note",
  km: "workouts.builder.step_km" };

/** The controls of an own block's fields (the ones the vocabulary lists for its kind); onInput(field, value) as it is
 *  typed. */
export function ownBlockControls(b, fields, onInput) {
  return (fields || []).map((name) => {
    const key = FIELD_KEYS[name];
    const label = key ? t(key) : (hasKey(`params.${name}`) ? t(`params.${name}`) : name);
    const o = { value: b[name] ?? null, ariaLabel: label, onInput: (v) => { if (v !== undefined) onInput(name, v); } };
    const ctl = name === "reps" ? numberInput({ ...o, min: 1, max: 1000, integer: true })
      : name === "km" ? numberInput({ ...o, min: 0, step: 0.1, distance: true })
        : name === "time" ? paceInput(o)
          : textInput(o);
    ctl.input.dataset.blockField = name;
    return h("label", { class: "small inline-field" }, label, ctl.el);
  });
}
