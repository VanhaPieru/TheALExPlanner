// The swim lines of the workout builder and the day editor (docs/user-guide.md#strength-bike-swim): a line reads as its
// text, a click opens its fields (Type, Reps × length, Zone, Rest; More: stroke, drill, equipment, after the last,
// note), the box under the lines and in a round reads typed and pasted lines, "+ Round" and "+ Rest". A rest is the
// core's step of type Rest. A day changes a line's values as overrides: what it can't write, it can't clear (see
// patcher).

import { h, uid } from "../../components/dom.js";
import { t } from "../../i18n.js";
import { numberInput, selectInput, checkbox, textInput, setLocalIssue } from "../../components/inputs.js";
import { addButton } from "../index.js";
import { typedLines, readSportLines, lineField } from "../typed/lines.js";
import { left, enter, forget, watch } from "../typed/state.js";
import { KEY, LINE_TYPES, STROKES, DRILLS, EQUIPMENT, typeName, strokeName, drillName, equipmentName, effortName, poolOf, zoneRows,
  restText, wordsText, betweenText, afterOf, stepEnd, roundsText, zoneKeyOf, previewRow, mmss, clean } from "./data.js";

// ----------------------------------------------------------------------------- a row
const cell = (cls, ...children) => h("span", { class: `sw-${cls}` }, ...children);

/** The content of a collapsed row: the type (when it isn't Swim), the line, the pace when one is sent, what follows. */
export function row(b, at) {
  if (b.kind === "repeat") return h("span", { class: "sw-line sw-round" }, cell("text", roundsText(b)));
  if (b.kind === "step") {
    return h("span", { class: "sw-line sw-step" }, cell("type"), " ",
      cell("text", [`${t("swim.rest")} ${stepEnd(b)}`, b.note].filter(Boolean).join(" · ")), " ", cell("pace"), cell("after"));
  }
  if (b.kind !== "swim") return null;
  const pr = previewRow(at.preview && at.preview(), b.id);
  // the preview's pace is the line's only while the preview still has the line's zone
  const pace = pr && pr.pace && (pr.zone || null) === zoneKeyOf(b, at) ? pr.pace.text : "";
  // in a round the last rep usually rests like the others, which the line has said already
  const last = afterOf(b, { inRound: !!at.parent, row: pr });
  const after = Number(b.reps) > 1 && at.parent && last === b.rest ? "" : restText(last);
  return h("span", { class: "sw-line" },
    cell("type", b.type && b.type !== "Swim" ? typeName(b.type) : ""), " ",
    cell("text", `${wordsText(b, at)}${betweenText(b)}${b.note ? ` · ${b.note}` : ""}`), " ",
    cell("pace", pace), " ",
    cell("after", after));
}

// ----------------------------------------------------------------------------- adding
const lapRest = () => ({ kind: "step", type: "Rest", ends: "Lap button" });
const timedRest = () => ({ kind: "step", type: "Rest", ends: "Time", time: "1:00" });

/** The blocks of the workout (or the day) that are in no round, in order. */
function topBlocks(ed) {
  const all = [...ed.blocks()];
  const inner = new Set(all.flatMap((b) => (b.kind === "repeat" ? (b.blocks || []).map((c) => c.id) : [])));
  return all.filter((b) => !inner.has(b.id));
}

/** New blocks at the end of the workout: after a round comes the pause the reader doesn't add (sports/swim.md#data). */
function spaced(ed, blocks) {
  let prev = topBlocks(ed).at(-1);
  return blocks.flatMap((b) => {
    const out = prev && prev.kind === "repeat" && b.kind !== "step" ? [lapRest(), b] : [b];
    prev = b;
    return out;
  });
}

/** After a line was removed or moved: the pause after a round goes when the round ends the workout. */
export function tidy(blocks) {
  const [round, rest] = blocks.slice(-2);
  if (round && rest && round.kind === "repeat" && rest.kind === "step" && rest.ends === "Lap button" && !rest.note) blocks.pop();
}

const blocksOf = (rows) => rows.flatMap((r) => r.blocks || []).map(clean);
const spec = {
  words: { placeholder: "swim.box.placeholder", label: "swim.box.label", inRound: "swim.box.in_round", unread: "swim.box.unread",
    pasteHelp: "swim.box.paste_help" },
  read: (text, ed) => readSportLines(KEY, text, { pool: ed.item && ed.item.pool }),
  blocks: (rows, { ed, into }) => ({ blocks: into ? blocksOf(rows) : spaced(ed, blocksOf(rows)), open: false }),
  warn: (row) => (row.messages || []).join(" "),           // read, and yet maybe not as meant (sports/swim.md)
};
const typing = typedLines(spec);
/** The box of a round: a round can't be typed into a round. */
const roundTyping = typedLines({
  ...spec,
  readBox: async (text, ed) => (await spec.read(text, ed)).map((r) => ((r.blocks || []).some((b) => b.kind === "repeat")
    ? { ...r, read: false, messages: [t("swim.words.refused_nest")] } : r)),
});

export const blocksTyping = { left, enter, forget };

/** "+ Round": a round with its closing rest, and the cursor in its box. */
function addRound(ed) {
  const had = new Set([...ed.blocks()].map((b) => b.id));
  ed.add(spaced(ed, [{ kind: "repeat", reps: 3, skip_last: true, blocks: [timedRest()] }]), null, { open: false });
  const made = [...ed.blocks()].find((b) => b.kind === "repeat" && !had.has(b.id));
  if (made) requestAnimationFrame(() => { const el = document.querySelector(`[data-add-box="${CSS.escape(made.id)}"]`); if (el) el.focus(); });
}

/** The "+ ..." row: the box, then a round, a rest and Paste lines; in a round its box and a rest. */
export function add(ed, into) {
  if (into) {
    const box = roundTyping.addBox(ed, into);
    const last = (into.blocks || []).at(-1);
    return [h("div", { class: "sx-add sx-add-round", dataset: { role: "swim-add-round" } }, box.el,
      addButton("add-rest-in", t("swim.add.rest"), () => ed.add([timedRest()], into, { open: false, before: last && last.kind === "step" ? last.id : undefined })))];
  }
  const box = typing.addBox(ed, null);
  const paste = typing.paste(ed, box);
  return [h("div", { class: "sx-add", dataset: { role: "swim-add" } }, box.el,
    h("div", { class: "row tight sx-add-buttons" },
      addButton("add-round", t("swim.add.round"), () => addRound(ed)),
      addButton("add-rest", t("swim.add.rest"), () => ed.add([timedRest()], null, { open: false })),
      paste.button),
    paste.slot)];
}

// ----------------------------------------------------------------------------- an open line
/** What an empty value of a line means: what a day writes to say so over its workout's line. */
const DEFAULTS = { type: "Swim", reps: 1, stroke: "free", drill: "none", equipment: "none" };

/** Writes values of a line. In the builder a default is left out of the file; a day (`lib`: the workout's own line) writes
 *  what differs from the workout, and a value equal to it is the workout's again. */
function patcher(ed, b, lib) {
  return (values) => {
    const out = {};
    for (const [k, v] of Object.entries(values)) {
      if (!lib) out[k] = k in DEFAULTS && v === DEFAULTS[k] ? null : v;
      else {
        const want = v ?? DEFAULTS[k] ?? null;
        out[k] = want === (lib[k] ?? DEFAULTS[k] ?? null) ? null : want;
      }
    }
    ed.patch(b, out);
  };
}

/** A typed time, "20", "0:20" or "1:50", as it is stored ("m:ss"); null when empty, undefined when it isn't one. */
function readTime(text) {
  const s = String(text ?? "").trim().toLowerCase();
  if (!s) return null;
  const m = /^(?:(\d{1,3}):([0-5]\d)|(\d{1,4})\s*s?)$/.exec(s);
  if (!m) return undefined;
  const sec = m[3] !== undefined ? Number(m[3]) : Number(m[1]) * 60 + Number(m[2]);
  return sec > 0 ? mmss(sec) : undefined;
}

/** A box for a rest's time; `needed()` says whether one has to be typed now. */
function timeBox({ value, label, onValue, needed = () => true }) {
  const c = textInput({ value, ariaLabel: label, placeholder: "0:20", maxlength: 8 });
  c.input.classList.add("num-input");
  c.get = () => { const v = readTime(c.input.value); return v === null && needed() ? undefined : v; };
  c.valid = (quiet) => {
    const good = c.get() !== undefined;
    if (good || !quiet) setLocalIssue(c.input, good ? null : t("swim.line.time_bad"));
    return good;
  };
  c.input.addEventListener("input", () => { if (c.valid(true) && c.get() !== null) onValue(c.get()); });
  c.input.addEventListener("blur", () => c.valid());
  return c;
}

/** The box no longer counts: empty, without a message, and not a value waiting to be fixed. */
function dropTime(box) {
  setLocalIssue(box.input, null);
  box.input.dispatchEvent(new Event("input"));
}

const restMode = (v) => (v === "lap" || v === "none" ? v : String(v).startsWith("@") ? "send_off" : "time");
const restTime = (v) => (v === "lap" || v === "none" ? "" : String(v).replace(/^@/, ""));

/** The rest of a line: a time, a send-off, the lap button or none, with the time beside and what a send-off leaves. */
function restField(b, inRound, patch, ed) {
  const name = uid("rest");
  const several = () => Number(cur.reps || 1) > 1;
  const cur = { rest: b.rest, reps: b.reps };
  const value = () => cur.rest || (several() ? "lap" : inRound ? "none" : "lap");
  const kept = { time: "0:20", send_off: null };
  const hint = h("p", { class: "small muted sw-left", "aria-live": "polite" });
  const time = timeBox({ value: restTime(value()), label: t("swim.line.rest_time"), needed: () => mode() === "time" || mode() === "send_off",
    onValue: (v) => { if (mode() !== "time" && mode() !== "send_off") return; kept[mode()] = v; write(mode() === "send_off" ? `@${v}` : v); } });
  const radios = ["time", "send_off", "lap", "none"].map((m) => h("input", { type: "radio", name, value: m, checked: restMode(value()) === m }));
  const mode = () => radios.find((r) => r.checked)?.value || "lap";
  const write = (v) => { cur.rest = v; patch({ rest: v }); drawHint(); };
  /** The time one rep takes, by the last preview. */
  const swum = () => (previewRow(ed.preview(), b.id) || {}).sec;
  const drawHint = () => {
    const sec = swum();
    const off = mode() === "send_off" ? readTime(time.input.value) : null;
    const rest = off && sec ? Math.round(off.split(":").reduce((n, x) => n * 60 + Number(x), 0) - sec) : null;
    hint.textContent = rest !== null && rest >= 0 ? t("swim.line.send_off_left", { time: off, rest }) : "";
  };
  const show = () => {
    const timed = mode() === "time" || mode() === "send_off";
    time.input.disabled = !timed;
    time.input.hidden = !timed;
    drawHint();
  };
  for (const r of radios) {
    r.addEventListener("change", () => {
      const m = r.value;
      if (m === "time" || m === "send_off") {
        time.input.disabled = false;
        time.input.hidden = false;
        // a send-off starts a little after the swim is over, a whole number of 5 s
        time.input.value = kept[m] || mmss(Math.ceil(((swum() || 100) + 15) / 5) * 5);
        time.input.dispatchEvent(new Event("input"));
      } else {
        time.input.value = "";
        write(m);
        dropTime(time);
      }
      show();
    });
  }
  if (restMode(value()) === "time" || restMode(value()) === "send_off") kept[restMode(value())] = restTime(value());
  const el = h("div", { class: "sx-f sw-f-rest", dataset: { issues: "" } },
    h("span", { class: "small", id: `${name}-l` }, t("swim.line.rest")),
    h("div", { class: "sw-rest", role: "radiogroup", "aria-labelledby": `${name}-l` },
      radios.map((r) => h("label", { class: "check small" }, r, " ", t(`swim.line.rest_${r.value}`))), time.el),
    hint, h("div", { class: "field-issues" }));
  show();
  ed.onPreview(drawHint);
  return { el, time,
    /** The reps changed: what an unsaid rest means changed with them. */
    reps(n) {
      cur.reps = n;
      if (cur.rest) return;
      for (const r of radios) r.checked = restMode(value()) === r.value;
      show();
    } };
}

/** What follows the last rep: the lap button (as when unsaid), none, a rest or a send-off. */
function afterField(b, patch) {
  const given = b.after || "lap";
  const kinds = ["lap", "none", "time", ...(restMode(given) === "send_off" ? ["send_off"] : [])];
  const time = timeBox({ value: restTime(given), label: t("swim.line.after_time"), needed: () => sel.get() === "time" || sel.get() === "send_off",
    onValue: (v) => patch({ after: sel.get() === "send_off" ? `@${v}` : v }) });
  const sel = selectInput({ ariaKey: "swim.line.after", value: restMode(given), options: kinds.map((k) => ({ value: k, label: t(`swim.line.rest_${k}`) })),
    onChange: (v) => {
      const timed = v === "time" || v === "send_off";
      time.input.disabled = time.input.hidden = !timed;
      if (timed) {
        time.input.value = time.input.value || "0:30";
        time.input.dispatchEvent(new Event("input"));
      } else {
        time.input.value = "";
        patch({ after: v === "lap" ? null : v });
        dropTime(time);
      }
    } });
  time.input.disabled = time.input.hidden = !(restMode(given) === "time" || restMode(given) === "send_off");
  const el = h("div", { class: "sx-f sw-f-after", dataset: { issues: "" } },
    h("label", { class: "small inline-field" }, t("swim.line.after"), h("span", { class: "sw-after-pair" }, sel.el, time.el)),
    h("div", { class: "field-issues" }));
  return { el, time };
}

const moreOpen = new WeakMap();                // ed -> ids of the lines whose "More" was opened
const morePicked = (ed) => { if (!moreOpen.has(ed)) moreOpen.set(ed, new Set()); return moreOpen.get(ed); };

/** A select option's text: a zone with what it is worth ("CSS  1:47 /100 m", "Easy  easy"). */
function zoneLabel(r) {
  const by = r.sent_mode === "css" ? r.css && r.css.low_text : r.sent_mode === "effort" ? r.effort && effortName(r.effort.word || r.effort.low_text) : null;
  return by ? `${r.zone.name || r.zone.key}  ·  ${by}` : r.zone.name || r.zone.key;
}

function lineEditor(b, at, ed) {
  const lib = at.library;
  const inRound = !!at.parent;
  const patch = patcher(ed, b, lib);
  const unitNow = () => (cur.length === null || cur.length === undefined ? "lap" : cur.unit || pool.unit);
  const pool = poolOf(at.item);
  const cur = { length: b.length ?? null, unit: b.unit || null, reps: b.reps || 1 };

  const type = selectInput({ ariaKey: "swim.line.type", value: b.type || "Swim", options: LINE_TYPES.map((v) => ({ value: v, label: typeName(v) })),
    onChange: (v) => patch({ type: v }) });
  const reps = numberInput({ value: b.reps || 1, min: 1, max: 99, integer: true, allowEmpty: false, ariaKey: "swim.line.reps",
    onInput: (v) => { if (typeof v === "number") { cur.reps = v; patch({ reps: v }); rest.reps(v); showAfter(); } } });
  const length = numberInput({ value: b.length ?? null, min: 0.01, max: 10000, allowEmpty: false, ariaKey: "swim.line.length",
    onInput: (v) => { if (typeof v === "number") { cur.length = v; patch({ length: v }); } } });
  const lapOk = !lib || lib.length === null || lib.length === undefined;
  const distanceOk = !lib || !lib.unit;                          // a day can't take the workout's "min" away
  const unit = selectInput({ ariaKey: "swim.line.unit", value: unitNow(),
    options: [...(distanceOk ? [pool.unit] : []), "s", "min", ...(lapOk ? ["lap"] : [])]
      .map((u) => ({ value: u, label: u === "lap" ? t("swim.text.until_lap") : u === "s" ? t("swim.unit.s") : u === "min" ? t("swim.unit.min") : u })),
    onChange: (v) => {
      const was = unitNow();
      if (v === "lap") {
        cur.length = cur.unit = null;
        patch({ length: null, unit: null });
      } else {
        const kind = (u) => (u === "s" || u === "min" ? "time" : u === "lap" ? "lap" : "distance");
        // another kind of length starts with a usual one: 100, 30 s, 10 min
        if (kind(was) !== kind(v)) cur.length = v === "s" ? 30 : v === "min" ? 10 : 100;
        cur.unit = v === "s" || v === "min" ? v : null;
        patch({ unit: cur.unit, length: cur.length });
      }
      length.set(cur.length);
      showLength();
      length.input.dispatchEvent(new Event("input"));
    } });
  const showLength = () => { lengthField.hidden = unitNow() === "lap"; };

  const typeDefault = at.typeDefaultZone;
  const zones = zoneRows();
  const known = zones.some((r) => r.zone.key === b.target);
  const zone = selectInput({ ariaKey: "swim.line.zone", value: b.target === "none" && !typeDefault ? "" : b.target || "",
    options: [{ value: "", label: typeDefault ? t("swim.line.zone_default", { zone: at.targetName(typeDefault) }) : t("swim.line.zone_none") },
      ...zones.map((r) => ({ value: r.zone.key, label: zoneLabel(r) })),
      ...(b.target && b.target !== "none" && !known ? [{ value: b.target, label: at.targetName(b.target) }] : []),
      ...(typeDefault ? [{ value: "none", label: t("swim.line.zone_none") }] : [])],
    onChange: (v) => {
      if (!lib) ed.patch(b, { target: v || null });
      else {
        const want = v || (typeDefault ? null : "none");
        ed.patch(b, { target: want === (lib.target ?? (typeDefault ? null : "none")) ? null : want });
      }
    } });

  const rest = restField(b, inRound, patch, ed);
  const stroke = selectInput({ ariaKey: "swim.line.stroke", value: b.stroke || "free", options: STROKES.map((v) => ({ value: v, label: strokeName(v) })),
    onChange: (v) => patch({ stroke: v }) });
  const picked = (ariaKey, value, list, name, field) => selectInput({ ariaKey, value: value || "none",
    options: [{ value: "none", label: "—" }, ...list.map((v) => ({ value: v, label: name(v) }))], onChange: (v) => patch({ [field]: v }) });
  const drill = picked("swim.line.drill", b.drill, DRILLS, drillName, "drill");
  const gear = picked("swim.line.equipment", b.equipment, EQUIPMENT, equipmentName, "equipment");
  const after = afterField(b, patch);
  const note = textInput({ value: b.note, ariaKey: "swim.line.note", maxlength: 200, onInput: (v) => patch({ note: v }) });
  const showAfter = () => { after.el.hidden = !(Number(cur.reps) > 1); };

  const set = (b.stroke && b.stroke !== "free") || (b.drill && b.drill !== "none") || (b.equipment && b.equipment !== "none") || b.after || b.note;
  const more = h("div", { class: "sx-fields sw-more", id: uid("more") },
    lineField("swim.line.stroke", stroke, "sw-f-pick"), lineField("swim.line.drill", drill, "sw-f-pick"),
    lineField("swim.line.equipment", gear, "sw-f-pick"), after.el, lineField("swim.line.note", note, "sx-f-note"));
  more.hidden = !(set || morePicked(ed).has(b.id));
  const moreBtn = h("button", { type: "button", class: "btn small sw-more-btn", dataset: { action: "more" }, "aria-expanded": String(!more.hidden),
    "aria-controls": more.id, onclick: () => {
      more.hidden = !more.hidden;
      moreBtn.setAttribute("aria-expanded", String(!more.hidden));
      if (more.hidden) morePicked(ed).delete(b.id); else { morePicked(ed).add(b.id); stroke.input.focus(); }
    } }, t("swim.line.more"));

  const lengthField = lineField("swim.line.length", length, "sx-f-num");
  length.input.dataset.autofocus = "";
  const el = h("div", { class: "block-edit sx-edit sw-edit", dataset: { role: "line-editor" } },
    h("div", { class: "sx-fields" },
      lineField("swim.line.type", type, "sw-f-type"),
      lineField("swim.line.reps", reps, "sx-f-num"),
      h("span", { class: "sw-times", "aria-hidden": "true" }, "×"),
      lengthField,
      lineField("swim.line.unit", unit, "sw-f-unit"),
      lineField("swim.line.zone", zone, "sw-f-zone"),
      rest.el),
    h("div", null, moreBtn),
    more);
  showLength();
  showAfter();
  watch(ed, `${b.id}|reps`, reps);
  watch(ed, `${b.id}|length`, length);
  watch(ed, `${b.id}|rest`, rest.time);
  watch(ed, `${b.id}|after`, after.time);
  return typing.keys(el, b, at, ed);
}

/** A rest on its own: a time or the lap button, and a note. */
function stepEditor(b, at, ed) {
  const lib = at.library;
  let ends = b.ends;
  const time = timeBox({ value: b.ends === "Time" ? b.time : "", label: t("swim.line.rest_time"), needed: () => ends === "Time",
    onValue: (v) => {
      if (ends !== "Time") return;
      if (lib) ed.patch(b, { time: v === lib.time ? null : v, ends: lib.ends === "Time" ? null : "Time" });
      else ed.patch(b, { ends: "Time", time: v });
    } });
  const kind = selectInput({ ariaKey: "swim.line.rest", value: ends === "Time" ? "Time" : "Lap button",
    options: [{ value: "Time", label: t("swim.line.rest_time") }, { value: "Lap button", label: t("swim.line.rest_lap") }],
    onChange: (v) => {
      ends = v;
      time.input.disabled = time.input.hidden = v !== "Time";
      if (v === "Time") {
        time.input.value = time.input.value || (lib && lib.time) || "1:00";
        time.input.dispatchEvent(new Event("input"));
      } else {
        time.input.value = "";
        if (lib) ed.patch(b, { ends: lib.ends === v ? null : v, time: null });
        else ed.patch(b, { ends: v, time: null });
        dropTime(time);
      }
    } });
  time.input.disabled = time.input.hidden = ends !== "Time";
  time.input.dataset.autofocus = "";
  const note = textInput({ value: b.note, ariaKey: "swim.line.note", maxlength: 200,
    onInput: (v) => ed.patch(b, { note: lib && v === (lib.note ?? null) ? null : v }) });
  const el = h("div", { class: "block-edit sx-edit sw-edit", dataset: { role: "step-editor" } }, h("div", { class: "sx-fields" },
    lineField("swim.line.rest", kind, "sw-f-pick"),
    h("div", { class: "sx-f sx-f-num", dataset: { issues: "" } }, h("label", { class: "small inline-field" }, t("swim.line.rest_time"), time.el), h("div", { class: "field-issues" })),
    lineField("swim.line.note", note, "sx-f-note")));
  watch(ed, `${b.id}|time`, time);
  return typing.keys(el, b, at, ed);
}

/** A round: how many, the last rest, and its own "+ ..." row. */
function roundEditor(b, at, ed) {
  const lib = at.library;
  const rounds = numberInput({ value: b.reps, min: 1, max: 99, integer: true, allowEmpty: false, ariaKey: "swim.words.rounds",
    onInput: (v) => { if (typeof v === "number") ed.patch(b, { reps: lib && v === lib.reps ? null : v }); } });
  const skip = ed.day ? null : checkbox({ labelKey: "swim.words.skip_last", checked: !!b.skip_last, onChange: (v) => ed.patch(b, { skip_last: v }) });
  const el = h("div", { class: "block-edit sx-round-edit" }, h("div", { class: "row tight" }, lineField("swim.words.rounds", rounds, "sx-f-num"), skip && skip.el),
    add(ed, b));
  watch(ed, `${b.id}|rounds`, rounds);
  return el;
}

export function editor(b, at, ed) {
  if (b.kind === "swim") return lineEditor(b, at, ed);
  if (b.kind === "step") return stepEditor(b, at, ed);
  return b.kind === "repeat" ? roundEditor(b, at, ed) : null;
}

/** Lines and rests go into and out of rounds. */
export const dragInto = (b) => b.kind === "swim" || (b.kind === "step" && b.type === "Rest");