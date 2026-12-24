// What the watch gets of a strength session, from the engine's preview answer (sports/strength.md#typed-lines,
// garmin-format.md#strength): each line with Garmin's exercise, the reps or time, the rests and the notes;
// "no Garmin exercise" marked. And a past day's lines.

import { h } from "../../components/dom.js";
import { t, fmtDuration, fmtNumber, enumLabel } from "../../i18n.js";
import { mmss as clock } from "../../units.js";
import { garminInfo } from "./data.js";

export { clock };
const restText = (n) => (n.end === "time" && n.end_value ? t("strength.preview.rest", { time: clock(n.end_value) }) : t("strength.preview.rest_lap"));
const WORK = "interval";
const lowerFirst = (s) => s.charAt(0).toLocaleLowerCase() + s.slice(1);      // "Rest until Lap" after other words

/** How long one step lasts: "10 reps", "30 s", "until Lap". */
function endText(n) {
  if (n.end === "reps") return t("strength.text.reps", { count: fmtNumber(n.end_value) });
  if (n.end === "time") return n.end_value >= 60 ? clock(n.end_value) : `${fmtNumber(n.end_value)} ${t("strength.unit.s")}`;
  return t("strength.rest.lap");
}

const note = (text) => (text ? h("span", { class: "sx-note muted" }, `“${text}”`) : null);

/** One step of the watch's workout; `sets` when it is done more than once. */
function stepNode(n, extra = [], sets = 1) {
  if (n.kind !== "step") return null;
  if (n.step_type === "rest") return h("div", { class: "sx-watch muted" }, restText(n));
  if (n.step_type !== WORK) {
    return h("div", { class: "sx-watch" }, [enumLabel("step_type", n.step_type === "warmup" ? "Warm-up" : "Cool-down"), endText(n)].join(" · "), note(n.note));
  }
  const info = n.exercise ? garminInfo(n.exercise) : null;
  return h("div", { class: "sx-watch" },
    info ? h("span", { class: "sx-garmin-name" }, info.name) : h("span", { class: "tag warn sx-none" }, t("strength.text.no_match")),
    " ", h("span", { class: "sx-end" }, [sets > 1 ? `${sets} × ${endText(n)}` : endText(n), n.weight_kg ? `${fmtNumber(n.weight_kg, 2)} kg` : null, ...extra].filter(Boolean).join(" · ")),
    " ", note(n.note));
}

/** The steps inside a set or a round; two work steps "side 1", "side 2" read as one. */
function inner(steps) {
  const out = [];
  for (let i = 0; i < steps.length; i++) {
    const a = steps[i];
    const b = steps[i + 1];
    if (a.note && a.note.includes("side 1") && b && (b.note || "").includes("side 2")) {
      out.push(stepNode({ ...a, note: a.note.replace(/(^| · )side 1/, "") || null }, [t("strength.preview.each_side")]));
      i++;
    } else out.push(stepNode(a));
  }
  return out;
}

/** The preview's list: one entry per line of the summary. */
export function list(res, steps) {
  if (!steps || !steps.length) return h("p", { class: "muted small" }, t("strength.no_blocks"));
  return h("ol", { class: "steps sx-steps" }, steps.map((s) => {
    const n = s.norm || {};
    const work = (n.kind === "repeat" ? n.steps || [] : []).filter((x) => x.step_type === WORK);
    const rest = (n.steps || []).find((x) => x.step_type === "rest");
    const sided = work.length === 2 && (work[0].note || "").includes("side 1") && (work[1].note || "").includes("side 2");
    let body;
    let head = s.text;
    if (n.kind === "repeat" && (work.length === 1 || sided)) {
      // the sets of one line: one row ("3 × 8 reps", its rest) and the note
      const one = sided ? { ...work[0], note: work[0].note.replace(/(^| · )side 1/, "") || null } : work[0];
      body = stepNode(one, [sided ? t("strength.preview.each_side") : null, rest ? lowerFirst(restText(rest)) : null], n.count);
    } else if (n.kind === "repeat") {
      // a round is its own list of lines, so its first line only says how many
      const many = t("strength.text.rounds", { count: n.count });
      head = n.skip_last ? `${many} · ${t("strength.preview.no_last_rest")}` : many;
      body = inner(n.steps || []);
    } else if (n.note && n.note.includes("side 1")) {
      body = stepNode({ ...n, note: n.note.replace(/(^| · )side 1/, "") || null }, [t("strength.preview.each_side")]);
    } else body = stepNode(n);
    return h("li", { class: n.kind === "repeat" ? "rep" : n.step_type === "rest" ? "rec" : n.step_type === "warmup" ? "wu" : n.step_type === "cooldown" ? "cd" : "int" },
      h("div", { class: "step-line" }, h("span", { class: "step-text" }, head), h("span", { class: "step-meta muted small" }, s.sec ? fmtDuration(s.sec) : "")),
      h("div", { class: "small" }, body));
  }));
}

/** A past day's snapshot, one line per line (its summary joins them with arrows). */
export function frozen(snap) {
  // the lines the day kept (a round's are indented under it); else what its summary tells
  const lines = snap.lines || String(snap.summary || "").split(" → ").filter(Boolean);
  return lines.length ? h("ul", { class: "small sx-frozen" }, lines.map((x) => h("li", { class: /^\s/.test(x) && "sx-inside" }, x.trim()))) : null;
}
