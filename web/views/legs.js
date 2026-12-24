// What the screens share about multisport sessions (WP17 M8, docs/user-guide.md#multisport-and-race-day): sessions of
// one day done one after the other, joined by the key `multi`; each leg stays a session of its own.
//
// Two rules. The ways to make or change one are there only with two or more enabled sports that can be a leg (`legsOn`).
// One that is already in the data always shows joined. Either way it is marked data-multisport, and a list without a
// `multi` looks as it did before.
//
// The writes of the calendar are `calendarLegs`; the plan builder has its own with the same names (web/views/plans.js),
// so the day editor works the same on both.

import { h, render } from "../components/dom.js";
import { t, fmtDuration } from "../i18n.js";
import * as api from "../api.js";
import { state, loadWorkspace, enabledSports, sportInfo, sportOf } from "../state.js";
import { kindKey, usualOrder } from "../sports/combos.js";
import { sportMark } from "./sports-common.js";

export const canBeLeg = (sport) => !!sportInfo(sport).can_be_leg;
/** The sports in use whose sessions can be joined. */
export const legSports = () => enabledSports().filter(canBeLeg);
export const legsOn = () => legSports().length >= 2;

/** The legs of the multisport session `id` among `list`, in their order. */
export const legsOf = (list, id) => (list || []).filter((e) => e.multi && e.multi.id === id).sort((a, b) => a.multi.leg - b.multi.leg);

/** `list` with the legs of each multisport session together: [[session], [leg 1, leg 2], ...], a group where its first
 *  session was. `place(x)` keeps apart what only shares an id (legs on different days draw apart). */
export function grouped(list, place = (x) => `${x.date}|${x.slot || ""}`) {
  const out = [];
  const byKey = new Map();
  for (const x of list) {
    const key = x.multi ? `${x.multi.id}|${place(x)}` : null;
    let group = key ? byKey.get(key) : null;
    if (!group) {
      group = [];
      out.push(group);
      if (key) byKey.set(key, group);
    }
    group.push(x);
  }
  for (const g of out) if (g.length > 1) g.sort((a, b) => a.multi.leg - b.multi.leg);
  return out;
}

/** The word for legs of these sessions: Brick, Triathlon .... */
export const kindWord = (legs) => t(kindKey(legs.map(sportOf)));
/** The name of the whole: the typed one, else the word for its sports. */
export const wholeName = (legs) => (legs[0].multi && legs[0].multi.name) || kindWord(legs);
/** "Brick: Endurance · 1h → GA · 5 km" from the legs' sessions (the lists of the Sync screen). */
export const legsLine = (legs, workoutById, sizeText) => (legs.length ? t("multisport.line", { name: wholeName(legs),
  legs: legs.map((e) => [(workoutById(e.workout) || {}).name || e.workout, sizeText(e)].filter(Boolean).join(" · ")).join(" → ") }) : "");
/** "~1h29", or "" when the time isn't known. */
export const aboutText = (seconds) => (seconds ? t("day_editor.about", { value: fmtDuration(seconds) }) : "");
/** "Delete the brick (2 sessions)?" */
export const deleteQuestion = (legs) => t("multisport.delete_confirm", { name: kindWord(legs).toLocaleLowerCase(), count: legs.length });

/** A transition as typed ("1:00", "90" seconds, "2m") in "m:ss"; null when empty or zero; undefined when it isn't one. */
export function normGap(value) {
  const s = String(value ?? "").trim();
  if (!s) return null;
  let sec = null;
  let m = /^(\d{1,2}):([0-5]\d)$/.exec(s);
  if (m) sec = +m[1] * 60 + +m[2];
  else if ((m = /^(\d{1,2})\s*(?:m|min)?$/i.exec(s))) sec = +m[1] * 60;
  if (sec === null || sec > 59 * 60 + 59) return undefined;
  return sec ? `${Math.floor(sec / 60)}:${String(sec % 60).padStart(2, "0")}` : null;
}

// ----------------------------------------------------------------------------- the calendar's sessions
export const calendarLegs = {
  /** The legs of the session's multisport session, itself included; none for a plain session. */
  legs: (entry) => {
    const legs = entry && entry.multi ? legsOf(state.ws.calendar, entry.multi.id) : [];
    return legs.length > 1 ? legs : [];
  },
  /** What "Join with" offers: each other session of the same day and time of day that can be a leg, a multisport
   *  session once. A leg doesn't offer another multisport session (two writes would be needed). */
  others: (entry) => {
    const same = (state.ws.calendar || []).filter((e) => e.date === entry.date && (e.slot || null) === (entry.slot || null)
      && e.id !== entry.id && !e.frozen && canBeLeg(sportOf(e)) && !(entry.multi && e.multi && e.multi.id === entry.multi.id));
    return grouped(same).filter((g) => g.every((e) => canBeLeg(sportOf(e))) && !(entry.multi && g[0].multi));
  },
  find: (id) => (state.ws.calendar || []).find((e) => e.id === id),
  /** The body of PUT /api/calendar/multi (and of its preview) for `spec`: the legs in their order, each {id} (a session
   *  there), {id, fields} or {fields} (a new one), with its `gap`. `whole`: date, slot, start, name, transitions,
   *  send_rest; what is left out stays as it is. */
  body: (spec, whole = {}) => {
    const there = spec.map((s) => calendarLegs.find(s.id)).filter(Boolean);
    const joined = there.find((e) => e.multi);
    return { ...(joined ? { id: joined.multi.id } : {}), date: there[0] && there[0].date,
      ...(there[0] && there[0].slot ? { slot: there[0].slot } : {}), ...whole,
      legs: spec.map((s) => ({ ...(s.id ? { entry: s.id } : {}), ...(s.fields ? { fields: s.fields } : {}), ...(s.gap === undefined ? {} : { gap: s.gap }) })) };
  },
  /** PUT /api/calendar/multi, one undoable change. Resolves to the legs once the workspace is read again. */
  write: async (spec, whole) => {
    const res = await api.put("/api/calendar/multi", calendarLegs.body(spec, whole), { expectIssues: true });
    await loadWorkspace();
    return res.legs;
  },
  preview: (spec, whole) => api.post("/api/preview/multi", calendarLegs.body(spec, whole), { expectIssues: true }),
  separate: async (entry) => { await api.del(`/api/calendar/multi/${entry.multi.id}?sessions=keep`); await loadWorkspace(); },
  removeAll: async (entry) => { await api.del(`/api/calendar/multi/${entry.multi.id}?sessions=delete`); await loadWorkspace(); },
  /** After a write of one leg alone: read again before the next screen draws. */
  reload: () => loadWorkspace(),
};

/** The order "Join with" puts two sets of sessions in: the usual one of their sports for two that weren't joined, else
 *  the ones that were stay as they are and the others come after. */
export function joinOrder(mine, theirs) {
  if (mine.length === 1 && theirs.length === 1) return usualOrder([...mine, ...theirs], sportOf);
  return mine.length > 1 ? [...mine, ...theirs] : [...theirs, ...mine];
}

// ----------------------------------------------------------------------------- a small menu under a button
/**
 * menuButton({label, ariaLabel, action, items() -> [{label, action, checked?, disabled?, onClick}], up}) -> {el, button}.
 * Arrows move, Esc closes the menu (not the dialog around it), a click elsewhere closes it.
 */
export function menuButton(o) {
  const button = h("button", { type: "button", class: ["btn", "small", "menu-button"], "aria-haspopup": "menu", "aria-expanded": "false",
    "aria-label": o.ariaLabel, title: o.ariaLabel, dataset: { action: o.action } }, o.label);
  const el = h("span", { class: ["menu-wrap", o.up && "up"] }, button);
  let menu = null;
  const outside = (ev) => { if (!el.contains(ev.target)) close(false); };
  const close = (focus) => {
    if (!menu) return;
    menu.remove();
    menu = null;
    button.setAttribute("aria-expanded", "false");
    document.removeEventListener("pointerdown", outside, true);
    if (focus) button.focus();
  };
  const open = () => {
    const items = o.items();
    if (!items.length) return;
    menu = h("div", { class: "menu", role: "menu" }, items.map((item) => h("button", {
      type: "button", role: item.checked === undefined ? "menuitem" : "menuitemcheckbox", disabled: !!item.disabled, tabindex: -1,
      "aria-checked": item.checked === undefined ? undefined : String(!!item.checked), dataset: { action: item.action },
      onclick: () => { close(true); item.onClick(); },
    }, item.checked === undefined ? null : h("span", { class: "menu-check", "aria-hidden": "true" }, item.checked ? "✓" : ""), item.label)));
    el.appendChild(menu);
    const around = el.closest("dialog") || document.body;
    if (menu.getBoundingClientRect().right > around.getBoundingClientRect().right - 8) menu.classList.add("flip");
    button.setAttribute("aria-expanded", "true");
    document.addEventListener("pointerdown", outside, true);
    const first = menu.querySelector("button:not(:disabled)");
    if (first) first.focus();
  };
  button.addEventListener("click", () => { if (menu) close(true); else open(); });
  el.addEventListener("keydown", (ev) => {
    if (!menu) return;
    if (ev.key === "Escape") { ev.preventDefault(); ev.stopPropagation(); close(true); return; }
    if (ev.key === "Tab") { close(true); return; }                 // the focus goes on from the button
    if (!["ArrowDown", "ArrowUp", "Home", "End"].includes(ev.key)) return;
    ev.preventDefault();
    ev.stopPropagation();
    const items = [...menu.querySelectorAll("button:not(:disabled)")];
    const at = items.indexOf(document.activeElement);
    const to = ev.key === "Home" ? 0 : ev.key === "End" ? items.length - 1 : (at + (ev.key === "ArrowDown" ? 1 : items.length - 1)) % items.length;
    if (items[to]) items[to].focus();
  });
  return { el, button };
}

// ----------------------------------------------------------------------------- the strip above the day editor
/**
 * legStrip({onOpen(i), onGap(), onThen, onRace, menuItems, readOnly}) -> {el, draw({legs, gaps, current}), total(text),
 * note(nodes), gaps() (the typed texts), forget(), markGap(i, message), lockGaps()}. `current`: the open leg's id.
 * `legs`: [{id, sport, text, error}] in their order ([] = a session on its own: only "+ Then…" and the menu);
 * `gaps`: the transition after each leg but the last. The strip is rebuilt only when the legs or their order change, so
 * a button doesn't move from under a click while a name or a size changes.
 */
export function legStrip(o) {
  const list = h("ol", { class: "legs-list" });
  const thenButton = o.onThen ? h("button", { type: "button", class: "btn small", title: t("multisport.then_help"), dataset: { action: "then" },
    onclick: o.onThen }, t("multisport.then")) : null;
  const raceButton = o.onRace ? h("button", { type: "button", class: "btn small", dataset: { action: "race-day" },
    onclick: o.onRace }, t("multisport.race.button")) : null;
  const total = h("span", { class: "legs-total muted", dataset: { role: "legs-total" } });
  const menu = o.menuItems ? menuButton({ label: "⋯", ariaLabel: t("multisport.more"), action: "legs-menu", items: o.menuItems }) : null;
  const note = h("div", { class: "legs-note" });
  const error = h("p", { class: "field-issue legs-error", role: "alert", hidden: true });
  const el = h("div", { class: "legs-strip", dataset: { multisport: "", role: "legs" } },
    h("div", { class: "legs-row" }, list, thenButton, raceButton, total, menu && menu.el), error, note);
  let signature = null;
  let stored = "";
  let was = { ids: [], gaps: [] };                         // the legs and their stored gaps, as last drawn
  const inputs = () => [...list.querySelectorAll(".leg-gap")];

  function draw({ legs, gaps = [], current = null }) {
    const next = JSON.stringify([legs.map((l) => [l.id, l.sport]), current, gaps]);
    el.classList.toggle("joined", legs.length > 0);
    list.hidden = total.hidden = !legs.length;
    if (menu) menu.el.hidden = !o.menuItems().length;
    if (next !== signature) {
      // what was typed in a gap and isn't stored yet stays, when the stored ones are the same
      const typed = stored === JSON.stringify(gaps) ? inputs().map((i) => i.value) : null;
      // (other stored ones, changed elsewhere: only what was typed here stays, after its own leg)
      const edited = new Map(typed ? [] : inputs().map((input, i) => [was.ids[i], input.value, was.gaps[i] || ""]).filter(([, now, old]) => now !== old));
      stored = JSON.stringify(gaps);
      was = { ids: legs.map((l) => l.id), gaps };
      signature = next;
      render(list, legs.map((leg, i) => [
        h("li", { class: "leg-item" },
          h("button", { type: "button", class: "leg", "aria-current": leg.id === current ? "true" : undefined,
            dataset: { leg: String(i + 1), entry: leg.id || "" }, onclick: () => { if (leg.id !== current) o.onOpen(i); } },
          h("span", { class: "leg-n" }, String(i + 1)), sportMark(leg.sport), h("span", { class: "leg-text" }))),
        i < legs.length - 1 ? h("li", { class: "leg-gap-item" }, o.readOnly
          ? h("span", { class: "small muted leg-gap-text" }, gaps[i] || "")
          : h("input", { type: "text", class: "leg-gap", value: gaps[i] || "", placeholder: "m:ss", maxlength: 5, inputmode: "numeric",
            "aria-label": t("multisport.gap", { n: i + 1 }), title: t("multisport.gap", { n: i + 1 }), dataset: { gap: String(i) },
            oninput: (ev) => { ev.target.removeAttribute("aria-invalid"); error.hidden = true; if (o.onGap) o.onGap(); },
            onchange: (ev) => { const n = normGap(ev.target.value); if (n !== undefined) ev.target.value = n || ""; } }),
        h("span", { class: "leg-arrow", "aria-hidden": "true" }, "→")) : null,
      ]));
      if (typed) inputs().forEach((input, i) => { if (typed[i] !== undefined) input.value = typed[i]; });
      else inputs().forEach((input, i) => { if (edited.has(legs[i].id)) input.value = edited.get(legs[i].id); });
    }
    [...list.querySelectorAll(".leg")].forEach((button, i) => {
      const leg = legs[i];
      button.querySelector(".leg-text").textContent = leg.text;
      button.title = leg.error ? `${leg.text}: ${leg.error}` : leg.text;
      button.classList.toggle("error", !!leg.error);
    });
  }

  return {
    el,
    draw,
    total: (text) => { total.textContent = text; },
    note: (...nodes) => { render(note, ...nodes); },
    gaps: () => inputs().map((i) => i.value),
    /** The next draw shows the stored gaps, whatever was typed. */
    forget: () => { signature = null; stored = ""; was = { ids: [], gaps: [] }; render(list); },
    markGap: (i, message) => {
      const input = inputs()[i];
      if (input) { input.setAttribute("aria-invalid", "true"); input.focus(); }
      error.textContent = message;
      error.hidden = false;
    },
    lockGaps: () => inputs().forEach((i) => { i.disabled = true; }),
  };
}

