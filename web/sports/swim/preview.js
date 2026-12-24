// What the watch gets of a swim, from the engine's preview answer (user-guide.md#strength-bike-swim): each step with
// its length, pace or effort, stroke, drill and equipment, the rests as their own steps, rounds as lists, and the total
// in the pool's unit (never km). And a past day's lines, and a done swim in words.

import { h } from "../../components/dom.js";
import { t, fmtDuration, fmtNumber } from "../../i18n.js";
import { workoutById } from "../../state.js";
import { typeName, strokeName, drillName, equipmentName, effortName, restText, mmss, fromMetres, toMetres, profilePool } from "./data.js";

const STEP_CLASS = { "Warm-up": "wu", "Cool-down": "cd", Rest: "rec" };
const clock = (sec) => restText(mmss(sec));

/** "400 m", "10 min", "until lap". */
function lengthText(n) {
  if (n.end === "distance") return `${fmtNumber(n.value, 2)} ${n.unit}`;
  if (n.end === "time") return n.unit === "s" ? t("swim.text.seconds", { count: fmtNumber(n.value, 2) }) : t("swim.text.minutes", { count: fmtNumber(n.value, 2) });
  return t("swim.text.until_lap");
}

/** How long a rest step lasts: "20 s", "send-off 1:50", "lap button". */
function restEnd(n) {
  if (n.end === "time") return clock(n.value);
  if (n.end === "send_off") return t("swim.preview.send_off", { time: mmss(n.value) });
  return t("swim.text.lap_button");
}

const targetOf = (n) => (n.pace ? n.pace.text : n.effort ? effortName(n.effort) : "");

/** Stroke, drill, equipment and note of a swim, under its line. */
const extrasOf = (n) => [n.stroke && n.stroke !== "free" ? strokeName(n.stroke) : null, n.drill ? drillName(n.drill) : null,
  n.equipment ? equipmentName(n.equipment) : null, n.note].filter(Boolean).join(" · ");

function item(cls, main, meta, ...under) {
  return h("li", { class: cls },
    h("div", { class: "step-line" }, h("span", { class: "step-text" }, main), h("span", { class: "step-meta muted small" }, meta || "")),
    under);
}
const sub = (text) => (text ? h("div", { class: "small muted" }, text) : null);
const typeWord = (n) => (n.type && n.type !== "Swim" ? typeName(n.type) : "");

/** A repeat of one swim and its rest: one line of the workout. */
const isLine = (n) => n.steps.length === 2 && n.steps[0].kind === "step" && n.steps[0].type !== "Rest" && n.steps[1].type === "Rest";

function watchItem(n) {
  if (n.kind === "step") {
    if (n.type === "Rest") return item("rec", `${t("swim.rest")} ${restEnd(n)}`, "", sub(n.note));
    return item(STEP_CLASS[n.type] || "int", [typeWord(n), lengthText(n)].filter(Boolean).join(" "), targetOf(n), sub(extrasOf(n)));
  }
  if (isLine(n)) {
    const [swim, rest] = n.steps;
    const between = `${rest.end === "send_off" ? restEnd(rest) : t("swim.preview.rest", { rest: restEnd(rest) })}${n.skip_last ? ` ${t("swim.preview.not_last")}` : ""}`;
    return item("rep", [typeWord(swim), `${n.reps}× ${lengthText(swim)}`].filter(Boolean).join(" "), targetOf(swim),
      sub(between), sub(extrasOf(swim)));
  }
  return h("li", { class: "rep" },
    h("div", { class: "step-line" }, h("span", { class: "step-text" }, t("swim.text.rounds", { count: n.reps })),
      h("span", { class: "step-meta muted small" }, n.skip_last ? t("swim.preview.no_last_rest") : "")),
    h("ol", { class: "steps sw-inner" }, n.steps.map(watchItem)));
}

/** The preview's list ("On the watch"); null without one (the shared list then). */
export function list(res) {
  if (!res) return null;
  if (res.open_water) {
    return h("p", { class: "small muted", dataset: { role: "swim-open-water" } }, t("swim.preview.open_water"));
  }
  if (!res.watch) return null;
  if (!res.watch.length) return h("p", { class: "muted small" }, t("swim.no_blocks"));
  return h("div", { dataset: { role: "swim-watch" } },
    h("p", { class: "small muted sw-watch-head" }, t("swim.preview.title", { pool: res.pool ? res.pool.text : "" })),
    h("ol", { class: "steps sw-watch" }, res.watch.map(watchItem)),
    res.total ? h("p", { class: "sw-total", dataset: { role: "swim-total" } },
      t("swim.preview.total", { total: res.total.text, time: fmtDuration(res.estimate_sec) })) : null,
    res.has_css === false ? h("p", { class: "small muted", dataset: { role: "swim-no-css" } }, t("swim.preview.no_css")) : null);
}

/** A past day's snapshot: its lines, a round's indented under it. */
export function frozen(snap) {
  const lines = snap.lines || String(snap.summary || "").split(" → ").filter(Boolean);
  return lines.length ? h("ul", { class: "small sx-frozen" }, lines.map((x) => h("li", { class: /^\s/.test(x) && "sx-inside" }, x.trim()))) : null;
}

// ----------------------------------------------------------------------------- a done swim
/** The pool's unit of a session (a resolved row says its pool, "25 yd"), else its workout's pool, else the profile's. */
function unitOf(session) {
  const said = session && typeof session.pool === "string" ? session.pool.split(" ").pop() : null;
  if (said === "m" || said === "yd") return said;
  const workout = session && session.workout ? workoutById(session.workout) : null;
  return ((workout && workout.pool) || profilePool()).unit;
}

/** Metres done in the unit of the session's pool: "2600 m". */
export const distanceText = (metres, session) => {
  const unit = unitOf(session);
  return `${Math.round(fromMetres(metres, unit))} ${unit}`;
};

/** "2:05 /100 m": the time over the distance, rests included. */
export const paceText = (metres, seconds, session) => {
  const unit = unitOf(session);
  return `${mmss(seconds / (fromMetres(metres, unit) / 100))} /100 ${unit}`;
};

/** A planned step's pace, kept per 100 m: "1:47 /100 m". */
export function targetText(target, session) {
  const unit = unitOf(session);
  const [low, high] = [target.low_s_per_100m, target.high_s_per_100m].map((s) => mmss(toMetres(s, unit)));
  return `${low === high ? low : `${low}–${high}`} /100 ${unit}`;
}

/** "2600 m · 54 min · 2:05 /100 m" (planned-vs-done.md#swim). */
export function headline(a, session) {
  const metres = a.distance_m ?? (a.distance_km ? a.distance_km * 1000 : 0);
  const unit = unitOf(session);
  const done = Math.round(fromMetres(metres, unit));
  return [done ? `${done} ${unit}` : null, a.duration_s ? fmtDuration(a.duration_s) : null,
    done && a.duration_s ? paceText(metres, a.duration_s, session) : null].filter(Boolean).join(" · ");
}
