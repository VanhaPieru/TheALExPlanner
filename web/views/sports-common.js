// What the screens share about several sports (WP17, docs/sports/README.md#rules-for-every-sport): the switch above a
// library or a chart (All · <sport> · ..., remembered per screen), the question "which sport?" of a New button on All,
// the small mark of a session's sport, and the neutral wording of texts that are running's. An athlete who only runs
// sees none of it: the screens look as before, and nothing carries data-multisport.

import { h, render } from "../components/dom.js";
import { t, has, enumLabel } from "../i18n.js";
import { segmented } from "../components/inputs.js";
import { openDialog } from "../components/dialog.js";
import { enabledSports, multiSport, sportOf } from "../state.js";
import { profileSport, sportUI } from "../sports/index.js";
import { sportGlyph } from "../sports/marks.js";

export const sportName = (key) => enumLabel("sport", key);

/** Whether the only sport in use is the one the texts were first written for (running). */
export const onlyFirstSport = () => {
  const on = enabledSports();
  return !on.length || (on.length === 1 && on[0] === profileSport().key);
};

/** The key of a text that says "run": its neutral twin (`<key>_any`) once another sport is in use. */
export const wording = (key) => (!onlyFirstSport() && has(`${key}_any`) ? `${key}_any` : key);

/** The small mark of a sport beside a session, a workout or a row; null with one sport in use. */
export function sportMark(sport) {
  if (!multiSport()) return null;
  const key = sportOf({ sport });
  const name = sportName(key);
  const el = h("span", { class: "sport-mark", title: name, role: "img", "aria-label": name, dataset: { multisport: "", sport: key } });
  const glyph = sportGlyph(key);
  if (glyph) el.innerHTML = glyph;
  else el.textContent = name.slice(0, 1);
  return el;
}

/** A session's lines run on, for a place too small for one each: "A · B · 3 rounds (C · D) · E" (the engine writes a
 *  round as "3 rounds:" with its lines indented under it). */
export function runOn(lines) {
  const out = [];
  let round = null;
  const close = () => { if (round) out.push(`${round.head} (${round.inside.join(" · ")})`); round = null; };
  for (const line of lines) {
    if (round && /^\s/.test(line)) { round.inside.push(line.trim()); continue; }
    close();
    if (line.endsWith(":")) round = { head: line.slice(0, -1), inside: [] };
    else out.push(line);
  }
  close();
  return out.join(" · ");
}

/** "+ Add set" with no set of the sport yet: what to do about it. `makeSet` (none where leaving would lose the day),
 *  `addExamples(examples)` for a sport that brings some. */
export function noSetNote({ sport, makeSet = null, addExamples }) {
  const { examples } = sportUI(sport).workout;
  return h("div", { class: "callout small no-set", role: "status", dataset: { role: "no-set" } },
    h("p", null, t(makeSet ? "workouts.no_set.text" : "workouts.no_set.day", { sport: sportName(sport) })),
    h("div", { class: "row" },
      makeSet ? h("button", { type: "button", class: "btn small primary", dataset: { action: "make-set" }, onclick: makeSet }, t("workouts.no_set.make")) : null,
      examples ? h("button", { type: "button", class: "btn small", dataset: { action: "add-examples" }, onclick: () => addExamples(examples) }, t(examples.labelKey)) : null));
}

// ----------------------------------------------------------------------------- the switch
const STORE = (screen) => `alex.sport_switch.${screen}`;
const read = (screen) => { try { return localStorage.getItem(STORE(screen)) || null; } catch (e) { return null; } };
const write = (screen, v) => {
  try { if (v) localStorage.setItem(STORE(screen), v); else localStorage.removeItem(STORE(screen)); } catch (e) { /* this session only */ }
};

/**
 * A segmented switch "All · <sport> · ...": {el, value() (null = All), set(v), refresh()}. ``offered()`` lists the sports
 * it offers (default: those in use); with fewer than two it is hidden and reads as All. The choice is remembered per
 * ``screen``. ``onChange(value, previous)`` is called for a choice made on it. ``extra``: [{value, label}] after All (the
 * volume chart's "time, all sports"); ``all`` false: no All, the first sport is the default.
 */
export function sportSwitch({ screen, offered = enabledSports, ariaKey = "common.sport_switch", onChange, all = true, extra = () => [] }) {
  const el = h("div", { class: "sport-switch", dataset: { role: "sport-switch" }, hidden: true });
  let chosen = read(screen);
  let control = null;
  let drawn = "";
  const options = () => [...(all ? [{ value: "", label: t("common.sport_all") }] : []), ...offered().map((k) => ({ value: k, label: sportName(k) })), ...extra()];
  const shown = () => multiSport() && offered().length + extra().length > 1;
  const value = () => {
    if (!shown()) return null;
    if (chosen && options().some((o) => o.value === chosen)) return chosen;
    return all ? null : offered()[0] || null;
  };
  function refresh() {
    const show = shown();
    el.hidden = !show;
    if (!show) { delete el.dataset.multisport; render(el); control = null; drawn = ""; return; }
    el.dataset.multisport = "";
    const opts = options();
    const signature = JSON.stringify(opts);
    if (signature !== drawn) {
      drawn = signature;
      control = segmented({ ariaKey, options: opts, value: value() || "", onChange: (v) => { const was = value(); chosen = v || null; write(screen, chosen); if (onChange) onChange(value(), was); } });
      render(el, control.el);
    } else control.set(value() || "");
  }
  const set = (v) => { chosen = v || null; write(screen, chosen); refresh(); };
  refresh();
  return { el, value, set, refresh };
}

/** "Which sport?" of a New button on All: the sport picked, or null (cancelled). One sport to choose from: that one. */
export async function askSport(sports, titleKey = "common.which_sport") {
  if (sports.length < 2) return sports[0] || null;
  const buttons = sports.map((k) => h("button", { type: "button", class: "btn", dataset: { sport: k }, onclick: () => dlg.close(k) }, sportMark(k), " ", sportName(k)));
  const dlg = openDialog({ titleKey, body: h("div", { class: "which-sport", dataset: { role: "which-sport" } }, buttons), actions: [{ labelKey: "common.cancel", value: null }] });
  return dlg;
}
