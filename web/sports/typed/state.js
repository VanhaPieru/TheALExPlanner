// What is typed on a workout's lines and isn't in its blocks yet (web/sports/index.js blocks.typing), for any sport whose
// lines are typed: lines being read, the text of the add boxes, the Paste lines panel (both in lines.js here), values that
// can't be read. Each editor (`ed`) has its own.
// A redraw puts it back, Save reads it as Enter does or stops at it, and another draft starts without it.

import { typedText, putTyped } from "../../components/inputs.js";

const states = new WeakMap();               // ed -> what is typed there
/** {queue, reading (how many lines wait in it), quiet (a save is reading: no line opens, nothing takes the focus),
 *  boxes ("" or a round's id -> its add box), paste (the open panel), fields ("<block id>|<name>" -> {text, input,
 *  show() (say what is wrong), enter() (read it as Enter does, where that asks the server), refresh()})} */
export function typedOf(ed) {
  if (!states.has(ed)) states.set(ed, { queue: Promise.resolve(), reading: 0, quiet: false, boxes: new Map(), paste: null, fields: new Map() });
  return states.get(ed);
}

/** Do `task` after what was typed before it: lines typed faster than they are read stay in order. Dropped when the
 *  draft it was typed in is gone by then. */
export function inTurn(ed, task) {
  const st = typedOf(ed);
  st.reading++;
  st.queue = st.queue.then(() => (isCurrent(ed, st) ? task(st) : null))
    .catch((e) => console.error(e)).finally(() => { st.reading--; ed.typing(); });
  ed.typing();
}

/** Is `st` still what is typed in `ed`? Not once another draft took its place. */
export const isCurrent = (ed, st) => states.get(ed) === st;

const has = (ed) => { const ids = new Set([...ed.blocks()].map((b) => b.id)); return (id) => !id || id === "workout" || ids.has(id); };
const boxesOf = (ed) => { const there = has(ed); return [...typedOf(ed).boxes].filter(([id]) => there(id)).map(([, box]) => box); };
const fieldsOf = (ed) => { const there = has(ed); return [...typedOf(ed).fields].filter(([key]) => there(key.split("|")[0])); };

/** Is anything typed that the blocks don't have? */
export function left(ed) {
  const st = typedOf(ed);
  return st.reading > 0 || boxesOf(ed).some((box) => box.left()) || !!(st.paste && st.paste.left()) || fieldsOf(ed).length > 0;
}

/** Before a save: the boxes are read as Enter reads them, then the lines on their way are waited for. False when
 *  something is still there: it says what it is and has the focus. */
export async function enter(ed) {
  const st = typedOf(ed);
  st.quiet = true;
  try {
    for (const box of boxesOf(ed)) box.enter();
    for (const [, f] of fieldsOf(ed)) if (f.enter) f.enter();
    while (st.reading) await st.queue;
  } finally { st.quiet = false; }
  if (!isCurrent(ed, st)) return false;
  const box = boxesOf(ed).find((x) => x.left());
  if (box) { box.focus(); return false; }
  if (st.paste && st.paste.left()) { st.paste.stop(); return false; }
  for (const [key, f] of fieldsOf(ed)) {
    if (!f.input.isConnected) ed.open(key.split("|")[0]);            // its line was closed since
    const now = st.fields.get(key);
    if (!now) continue;
    now.show();
    now.input.focus();
    return false;
  }
  return true;
}

/** Forget what is typed: everything (another draft), a line's values (`id`), or every line's (null: the add box and the
 *  panel stay). */
export function forget(ed, id) {
  const st = typedOf(ed);
  if (id === undefined) { states.delete(ed); return; }
  for (const key of [...st.fields.keys()]) if (id === null || key.startsWith(`${id}|`)) st.fields.delete(key);
  if (id === null) for (const key of [...st.boxes.keys()]) if (key) st.boxes.delete(key);
}

/** Watch a control placed in its field: a value it can't read is kept, and is there again when the field is redrawn. */
export function watch(ed, key, control) {
  const st = typedOf(ed);
  const { input } = control;
  const entry = () => ({ text: typedText(input), input, show: () => control.valid(), enter: null, refresh: null });
  const look = () => {
    if (control.get() !== undefined) { if (st.fields.delete(key)) ed.typing(); return; }
    st.fields.set(key, entry());
    ed.typing();
  };
  input.addEventListener("input", look);
  const was = st.fields.get(key);
  // (what isn't a number at all leaves no text to put back)
  if (was && was.text) { putTyped(input, was.text); st.fields.set(key, entry()); control.valid(); } else st.fields.delete(key);
  return control;
}

/** Enter in a field whose value can't be read: it says so and stays open. */
export function refusesEnter(ed, input) {
  const f = [...typedOf(ed).fields.values()].find((x) => x.input === input);
  if (f) f.show();
  return !!f;
}
