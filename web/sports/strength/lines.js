// A strength workout's lines, in the builder and the day editor alike (sports/strength.md#typed-lines,
// user-guide.md#strength-bike-swim): how a line reads, its fields when it is open, rounds, the "+ ..." row with the
// exercise box, and Paste lines. The typing itself (the add box, the paste panel, the keys of an open line) is
// web/sports/typed/, shared with the other sports whose lines are typed.

import { h } from "../../components/dom.js";
import { t, enumLabel, uiLanguage } from "../../i18n.js";
import * as api from "../../api.js";
import { numberInput, textInput, checkbox, selectInput, setLocalIssue } from "../../components/inputs.js";
import { toast } from "../../components/dialog.js";
import { addButton } from "../index.js";
import {
  KEY, UNITS, isNew, catalogue, exerciseOf, nameOf, exerciseFor, changeExercise, garminInfo, perSide,
  amountText, stepEnd, roundsText, lineRest, defaultRest, restValueText, parseRest,
} from "./data.js";
import { exerciseBox, matchLine, fromEntry, namePart } from "./search.js";
import { typedLines, lineField, focusSoon } from "../typed/lines.js";
import { typedOf, isCurrent, inTurn, watch } from "../typed/state.js";

const set = (v) => v !== null && v !== undefined && v !== "";

// what to focus once a redraw has made it (a day's list is drawn again only after its preview answers)
let wantLine = null;                        // the exercise id of a line that opens at its amounts
let wantMatch = null;                       // the exercise id of a line that opens at its match search

// ----------------------------------------------------------------------------- a line as it reads
const cell = (name, ...content) => h("span", { class: `sx-${name}` }, ...content);
/** A click on a row's "no Garmin exercise" opens the line at its match search (the click also opens a closed row). */
const toMatch = (b) => (e) => {
  const toggle = e.currentTarget.closest("[aria-expanded]");
  if (!toggle) return;
  if (toggle.getAttribute("aria-expanded") !== "true") { wantMatch = b.exercise; return; }
  e.stopPropagation();                                              // the line is open already: stay there
  const block = toggle.closest(".block");
  const q = block.querySelector(".sx-match-q");
  if (q) q.focus(); else block.querySelector("[data-action=change-match]").click();
};
/** The content of a collapsed row: name, sets x amount, load, rest and note, Garmin's exercise. */
export function row(b, at) {
  const inRound = !!at.parent;
  if (b.kind === "repeat") return h("span", { class: "sx-line sx-round" }, cell("name", roundsText(b)));
  if (b.kind === "step") {
    return h("span", { class: "sx-line sx-step" }, cell("name", enumLabel("step_type", b.type)), " ", cell("amount", stepEnd(b)), " ",
      cell("load"), cell("extra", b.note || ""), cell("garmin"));
  }
  if (b.kind !== "exercise") return null;
  const x = exerciseOf(b.exercise);
  const info = x ? garminInfo(x.garmin) : null;
  return h("span", { class: "sx-line" },
    cell("name", nameOf(b.exercise), isNew(b.exercise) ? [" ", h("span", { class: "tag sx-new" }, t("strength.text.new"))] : null), " ",
    cell("amount", amountText(b, inRound)), " ",
    cell("load", b.load || ""), " ",
    cell("extra", [lineRest(b, inRound), b.note].filter(Boolean).join(" · ")), " ",
    cell("garmin", info ? [info.name, x.suggested ? [" ", h("span", { class: "tag" }, t("strength.text.suggested"))] : null]
      : h("span", { class: "tag sx-nomatch", title: t("strength.match.fix"), onclick: toMatch(b) }, t("strength.text.no_match"))));
}

// ----------------------------------------------------------------------------- adding
/** A read line ({name | exercise, sets, length, unit, per_side, load, note}) as a block; a new exercise is made for a
 *  name that has none. */
function blockOf(line, others, inRound) {
  const id = line.exercise || exerciseFor(line.name, { garmin: line.garmin, perSide: !!line.per_side, suggested: true }, others);
  const x = exerciseOf(id) || {};
  const b = { kind: "exercise", exercise: id };
  if (!inRound && set(line.sets)) b.sets = line.sets;
  if (set(line.length)) { b.length = line.length; b.unit = line.unit || "reps"; }
  if (set(line.per_side) && !!line.per_side !== !!x.per_side) b.per_side = !!line.per_side;
  if (line.load) b.load = line.load;
  if (line.note) b.note = line.note;
  return b;
}

/** Read lines as blocks; a single one with a name only opens at its sets (`stay`: not when the athlete is on to something
 *  else). */
function blocksOf(lines, { ed, into, stay }) {
  const others = [...ed.blocks()];
  const blocks = [];
  for (const line of lines) blocks.push(blockOf(line, [...others, ...blocks], !!into));
  const bare = !stay && blocks.length === 1 && !set(lines[0].sets) && !set(lines[0].length) && !lines[0].load;
  if (bare) wantLine = blocks[0].exercise;
  return { blocks, open: bare };
}

const readLines = async (text) => (await api.post("/api/exercises/paste", { text, sport: KEY, lang: uiLanguage() }, { expectIssues: true })).lines.map(withGarmin);
/** A read line's Garmin exercise: the one of its name, if the list has it. */
const withGarmin = (l) => ({ ...l, garmin: l.suggestion ? fromEntry(l.suggestion).garmin : null });

/** A choice of the exercise box as a read line's name. */
const chosenLine = (choice) => {
  if (choice.id) return { exercise: choice.id };
  if (choice.entry) { const e = fromEntry(choice.entry); return { exercise: null, name: e.name, garmin: e.garmin }; }
  return { exercise: null, name: choice.name, garmin: null, made: true };
};
/** What was typed as lines, or null when it can't be read. `chosen` = the exercise picked for its name: the amounts are
 *  then read beside another word, so any name will do. */
async function readTyped(text, ed, chosen = null) {
  const read = async (words) => {
    const lines = await readLines(words);
    return lines.length && lines.every((l) => l.read) ? lines : null;
  };
  const name = namePart(text);
  const alone = name === text.trim();
  // a new name goes to the server too: it knows Garmin's exercise of that name
  if (!chosen || chosen.made) {
    const lines = await read(text);
    if (lines || !chosen) return lines;
  }
  if (alone) return [chosen];
  const lines = await read(`Exercise${text.trim().slice(name.length)}`);
  return lines && [{ ...lines[0], ...chosen }, ...lines.slice(1)];
}

/** A read line in the Paste lines panel, with Garmin's match for a new exercise. */
function pasteRow(l) {
  const x = l.exercise ? exerciseOf(l.exercise) : null;
  const info = x ? garminInfo(x.garmin) : null;
  let match;
  if (x) match = info ? [h("span", { class: "muted" }, info.name), x.suggested ? h("span", { class: "tag" }, t("strength.text.suggested")) : null]
    : h("span", { class: "tag warn sx-none" }, t("strength.text.no_match"));
  else if (l.candidates && l.candidates.length) {
    const list = l.suggestion && !l.candidates.some((c) => c.category === l.suggestion.category && c.key === l.suggestion.key)
      ? [l.suggestion, ...l.candidates] : l.candidates;
    const at = (c) => `${c.category}/${c.key || ""}`;
    // whatever is chosen here is a guess until the line is saved
    const mark = h("span", { class: "tag sx-guess", hidden: !l.garmin }, t("strength.text.suggested"));
    const pick = selectInput({
      ariaLabel: t("strength.paste.match_for", { name: l.name }), allowEmpty: true, emptyLabel: t("strength.text.no_match"),
      options: list.map((c) => ({ value: at(c), label: c.name })), value: l.garmin ? at(l.garmin) : null,
      onChange: (v) => { const c = list.find((y) => at(y) === v); l.garmin = c ? fromEntry(c).garmin : null; mark.hidden = !l.garmin; },
    });
    match = [pick.el, mark];
  } else match = h("span", { class: "tag warn sx-none" }, t("strength.text.no_match"));
  return [
    h("span", { class: "sx-name" }, x ? x.name : l.name, x || !l.read ? null : [" ", h("span", { class: "tag sx-new" }, t("strength.text.new"))]), " ",
    h("span", { class: "sx-amount" }, l.read ? amountText({ ...l, exercise: l.exercise }) : ""), " ",
    h("span", { class: "sx-load" }, [l.load, l.note].filter(Boolean).join(" · ")), " ",
    h("span", { class: "sx-garmin" }, l.read ? match : h("span", { class: "tag warn sx-none" }, t("workouts.typed.paste_unread")))];
}

/** In a round there are no sets, so "Step-up 10" and "Step-up 10/side" are ten reps. */
const prepare = (text, into) => (into ? text.replace(/(\s\d{1,3})(?=(?:\s*\/\s*\p{L}+|\s+(?:each|per|par)\s+\p{L}+)?\s*$)/u, "$1 reps") : text);

const typing = typedLines({
  words: {
    placeholder: "strength.add.placeholder", label: "strength.add.label", inRound: "strength.add.in_round",
    unread: "strength.add.unread", pasteHelp: "strength.paste.help",
  },
  action: "add-exercise",
  read: readLines,
  readBox: (text, ed, choice) => readTyped(text, ed, choice && chosenLine(choice)),
  blocks: blocksOf,
  prepare,
  box: exerciseBox,
  pasteRow,
  skip: "[role=combobox], .sx-match-q, .sx-match select",
});

// ----------------------------------------------------------------------------- the "+ ..." row
/** The "+ ..." row: the exercise box, then a round, a rest, a warm-up, a cool-down and Paste lines. */
export function add(ed, into) {
  const box = typing.addBox(ed, into);
  const rest = () => ({ kind: "step", type: "Rest", ends: "Time", time: "1:00" });
  if (into) {
    return [h("div", { class: "sx-add sx-add-round", dataset: { role: "sx-add-round" } }, box.el,
      addButton("add-rest-in", t("strength.add.rest"), () => ed.add([rest()], into, { open: false })))];
  }
  const has = (type) => [...ed.blocks()].some((b) => b.kind === "step" && b.type === type);
  const edge = (type, where) => () => { if (!has(type)) ed.add([{ kind: "step", type, ends: "Lap button" }], null, { at: where, open: false }); else toast(t("strength.add.already", { type: enumLabel("step_type", type) })); };
  const paste = typing.paste(ed, box);
  return [h("div", { class: "sx-add", dataset: { role: "sx-add" } }, box.el,
    h("div", { class: "row tight sx-add-buttons" },
      addButton("add-round", t("strength.add.round"), () => ed.add([{ kind: "repeat", reps: 3, skip_last: false, blocks: [rest()] }])),
      addButton("add-rest", t("strength.add.rest"), () => ed.add([rest()], null, { open: false })),
      addButton("add-warmup", t("strength.add.warmup"), edge("Warm-up", "start")),
      addButton("add-cooldown", t("strength.add.cooldown"), edge("Cool-down", "end")),
      paste.button),
    catalogue().read ? null : h("p", { class: "small muted", dataset: { role: "list-not-read" } }, t("strength.search.not_read")),
    paste.slot)];
}

// ----------------------------------------------------------------------------- an open line
/** A rest or a time: m:ss, seconds, "lap" or "none", as `takes(value)` allows; empty is what is inherited, shown as the
 *  placeholder. What it can't read stays in the field, which says what it takes (`helpKey`). */
export function restInput({ value, placeholder, onValue, label, takes = () => true, helpKey = "strength.rest.help" }) {
  const c = textInput({ value: value === "lap" ? t("strength.rest.lap") : value === "none" ? t("strength.rest.none") : value, ariaLabel: label || t("strength.line.rest"), placeholder, maxlength: 12 });
  c.get = () => { const v = parseRest(c.input.value); return v === undefined || !takes(v) ? undefined : v; };
  c.valid = (quiet) => {
    const good = c.get() !== undefined;
    if (good || !quiet) setLocalIssue(c.input, good ? null : t(helpKey));
    return good;
  };
  c.input.addEventListener("input", () => { if (c.valid(true)) onValue(c.get()); });
  c.input.addEventListener("blur", () => c.valid());
  c.input.title = t(helpKey);
  return c;
}

function lineEditor(b, at, ed) {
  const inRound = !!at.parent;
  const lib = at.library;                   // a day changing the workout's own line: its values are the placeholders
  const typed = at.typed;
  const x = () => exerciseOf(b.exercise) || {};
  const patch = (values) => {
    if (lib) for (const k of Object.keys(values)) if (values[k] === (lib[k] ?? null)) values[k] = null;
    ed.patch(b, values);
  };
  const ph = (k, fallback) => (lib && set(lib[k]) ? String(lib[k]) : fallback);

  const sets = inRound ? null : numberInput({ value: typed.sets, placeholder: ph("sets", "1"), min: 1, max: 99, integer: true, ariaKey: "strength.line.sets",
    onInput: (v) => { if (v !== undefined) patch({ sets: v }); } });
  const unit = selectInput({ ariaKey: "strength.line.unit", value: typed.unit || b.unit || "reps", options: UNITS.map((u) => ({ value: u, label: t(`strength.unit.${u}`) })),
    onChange: (v) => { if (set(b.length)) patch({ unit: v, length: b.length }); } });
  const length = numberInput({ value: typed.length, placeholder: ph("length", ""), min: 0.1, max: 10000, ariaKey: "strength.line.amount",
    onInput: (v) => { if (v !== undefined) patch({ length: v, unit: v === null ? null : unit.get() || "reps" }); } });
  const side = checkbox({ labelKey: "strength.line.per_side", checked: perSide(b), onChange: (v) => {
    const usual = !!(lib && set(lib.per_side) ? lib.per_side : x().per_side);
    ed.patch(b, { per_side: v === usual ? null : v });
  } });
  const load = textInput({ value: typed.load, ariaKey: "strength.line.load", placeholder: ph("load", t("strength.line.load_placeholder")), maxlength: 100,
    onInput: (v) => patch({ load: v }) });
  const inherited = lib && set(lib.rest) ? lib.rest : defaultRest(at.item);
  const rest = inRound ? null : restInput({ value: typed.rest, placeholder: restValueText(inherited), onValue: (v) => patch({ rest: v }) });
  const note = textInput({ value: typed.note, ariaKey: "strength.line.note", placeholder: ph("note", ""), maxlength: 200, onInput: (v) => patch({ note: v }) });

  // the exercise itself: a line of the workout being built, or one the day added (a day can't swap a workout's line)
  let exercise = null;
  let named = null;
  if (!lib) {
    named = nameBox(b, inRound, ed, (line) => {
      // the line stays as it is, with the new name and what was typed beside it
      if (sets && set(line.sets)) sets.set(line.sets);
      if (set(line.length)) { length.set(line.length); unit.set(line.unit || "reps"); }
      if (line.load) load.set(line.load);
      if (line.note) note.set(line.note);
      side.set(perSide(b));
      const next = matching(false);
      match.replaceWith(next);
      match = next;
    });
    exercise = lineField("strength.line.exercise", named.el, "sx-f-exercise");
  }

  const wanted = wantMatch === b.exercise;
  if (wanted) wantMatch = null;
  const matching = (open) => matchLine({
    exercise: () => exerciseOf(b.exercise),
    open,
    onChoose: async (garmin) => {
      const saved = !isNew(b.exercise);
      await changeExercise(b.exercise, { garmin });
      ed.patch(b, {});
      focusSoon(amounts[0].input);                        // back to the line's amounts: Enter goes on to the next
      if (saved) toast(t("strength.match.saved", { name: nameOf(b.exercise) }), { kind: "ok" });
    },
  });
  let match = matching(wanted);
  const amounts = [sets, length].filter(Boolean);
  amounts[0].input.dataset.autofocus = "";
  const el = h("div", { class: "block-edit sx-edit", dataset: { role: "line-editor" } },
    h("div", { class: "sx-fields" },
      exercise,
      sets ? lineField("strength.line.sets", sets, "sx-f-num") : null,
      lineField("strength.line.amount", length, "sx-f-num"),
      lineField("strength.line.unit", unit, "sx-f-unit"),
      h("div", { class: "sx-f-side" }, side.el)),
    h("div", { class: "sx-fields" },
      lineField("strength.line.load", load, "sx-f-load"),
      rest ? lineField("strength.line.rest", rest, "sx-f-rest") : null,
      lineField("strength.line.note", note, "sx-f-note")),
    match);
  if (sets) watch(ed, `${b.id}|sets`, sets);
  watch(ed, `${b.id}|amount`, length);
  if (rest) watch(ed, `${b.id}|rest`, rest);
  if (named) named.back();
  if (wantLine === b.exercise) { wantLine = null; focusSoon(amounts[0].input); }
  return typing.keys(el, b, at, ed);
}

/** The exercise of an open line: another name, typed and entered or left, is another exercise (the amounts typed beside it
 *  are the line's); Esc and an empty box go back to the one it has. `refresh(line)`: the name changed while the line stays
 *  open. -> {el, back() (what was typed before the line was drawn again)} */
function nameBox(b, inRound, ed, refresh) {
  const key = `${b.id}|name`;
  const fields = () => typedOf(ed).fields;
  let box = null;
  let message = null;
  const say = (text) => { message = text; setLocalIssue(box.input, text); };
  const entry = () => ({ text: box.input.value, input: box.input, show: () => say(message || t("strength.add.unread")), say, why: () => message,
    enter: () => rename(box.input.value, null, false), refresh: (line) => { box.input.value = nameOf(b.exercise); say(null); refresh(line); } });
  const reset = () => { box.input.value = nameOf(b.exercise); say(null); if (fields().delete(key)) ed.typing(); };
  const rename = (text, chosen, close) => {
    fields().set(key, entry());
    inTurn(ed, async (st) => {
      if (!fields().has(key) || fields().get(key).text !== text) return;       // taken back, or typed on
      const got = await typing.tryRead(ed, text, chosen);
      const f = isCurrent(ed, st) && fields().get(key);
      if (!f || f.text !== text) return;
      const now = [...ed.blocks()].find((x) => x.id === b.id);
      if (!now) { fields().delete(key); return; }
      if (!got.lines || got.lines.length > 1) { f.say(got.lines ? t("strength.add.unread") : got.message); return; }
      const [line] = got.lines;
      fields().delete(key);
      const id = line.exercise || exerciseFor(line.name, { garmin: line.garmin, perSide: !!line.per_side, suggested: !chosen || !!chosenLine(chosen).made }, [...ed.blocks()]);
      const { kind, exercise, ...amounts } = blockOf({ ...line, exercise: id }, [], inRound);
      ed.patch(now, { exercise: id, ...amounts });
      if (close && !st.quiet) { wantLine = id; ed.redraw(); } else if (f.input.isConnected) f.refresh(line); else ed.redraw();
    });
  };
  box = exerciseBox({ value: nameOf(b.exercise), label: t("strength.line.exercise"), onText: (text) => rename(text, null, true),
    onPick: (choice, text) => rename(text, choice, true) });
  const { input } = box;
  input.addEventListener("input", () => {
    if (message) say(null);
    if (input.value.trim() === nameOf(b.exercise)) fields().delete(key); else fields().set(key, entry());
    ed.typing();
  });
  input.addEventListener("blur", () => {
    const f = fields().get(key);
    if (document.activeElement === input || !f || f.input !== input) return;    // another window; nothing typed; drawn again
    if (!input.value.trim()) reset(); else if (!message) rename(input.value, null, false);
  });
  input.addEventListener("keydown", (e) => { if (e.key === "Escape" && !e.defaultPrevented) reset(); });
  return { el: box.el, back: () => {
    const f = fields().get(key);
    if (!f) return;
    input.value = f.text;
    const why = f.why && f.why();
    fields().set(key, entry());
    if (why) say(why);
  } };
}

/** A warm-up, rest or cool-down: how long (a time, or until the lap button) and a note. */
function stepEditor(b, at, ed) {
  const lib = at.library;
  const typed = at.typed;
  const timed = !lib || lib.ends === "Time";
  let time = null;
  if (timed) {
    // a day can't make a timed step of the workout's end at the lap button
    time = restInput({ value: lib ? typed.time : b.ends === "Time" ? b.time : null, label: t("strength.line.time"),
      placeholder: lib ? lib.time : t("strength.rest.lap"), helpKey: lib ? "strength.rest.help_time" : "strength.rest.help_lap",
      takes: (v) => v !== "none" && !(lib && v === "lap"),
      onValue: (v) => {
        if (lib) ed.patch(b, { time: v === lib.time ? null : v });
        else ed.patch(b, v && v !== "lap" ? { ends: "Time", time: v } : { ends: "Lap button", time: null });
      } });
    time.input.dataset.autofocus = "";
  }
  const note = textInput({ value: typed.note, ariaKey: "strength.line.note", placeholder: lib && lib.note ? lib.note : "", maxlength: 200,
    onInput: (v) => ed.patch(b, { note: lib && v === (lib.note ?? null) ? null : v }) });
  const el = h("div", { class: "block-edit sx-edit", dataset: { role: "step-editor" } }, h("div", { class: "sx-fields" },
    time ? lineField("strength.line.time", time, "sx-f-rest") : null, lineField("strength.line.note", note, "sx-f-note")));
  if (time) watch(ed, `${b.id}|time`, time);
  return typing.keys(el, b, at, ed);
}

/** A round: how many, and its own "+ ..." row. */
function roundEditor(b, at, ed) {
  const lib = at.library;
  const rounds = numberInput({ value: b.reps, min: 1, max: 100, integer: true, allowEmpty: false, ariaKey: "strength.words.rounds",
    onInput: (v) => ed.patch(b, { reps: lib && v === lib.reps ? null : v }) });
  const get = rounds.get;
  rounds.get = () => get() ?? undefined;                    // no number of rounds is nothing to save
  const skip = ed.day ? null : checkbox({ labelKey: "strength.words.skip_last", checked: !!b.skip_last, onChange: (v) => ed.patch(b, { skip_last: v }) });
  const el = h("div", { class: "block-edit sx-round-edit" }, h("div", { class: "row tight" }, lineField("strength.words.rounds", rounds, "sx-f-num"), skip && skip.el),
    add(ed, b));
  watch(ed, `${b.id}|rounds`, rounds);
  return el;
}

export function editor(b, at, ed) {
  if (b.kind === "exercise") return lineEditor(b, at, ed);
  if (b.kind === "step") return stepEditor(b, at, ed);
  return b.kind === "repeat" ? roundEditor(b, at, ed) : null;
}
