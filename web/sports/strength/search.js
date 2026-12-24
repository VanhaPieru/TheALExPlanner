// The exercise search box and the Garmin match chooser (sports/strength.md#typed-lines): My exercises first, then
// Garmin's list with its equipment; type, arrows, Enter.

import { h, render, debounce, uid } from "../../components/dom.js";
import { t, uiLanguage } from "../../i18n.js";
import * as api from "../../api.js";
import { NAME_MAX, catalogue, myExercises, sameName, fold, remember, garminInfo, equipmentText, equipmentName, muscleName } from "./data.js";

const LIMIT = 6;
/** Where a typed line's amounts or its note start. A number may be part of the name: "90/90 hip switch", "1 leg squat". */
const AMOUNTS = new RegExp("(?:^|\\s)(?:\\(|(?!1\\s+(?:legs?|arms?|jambes?|bras)\\b)\\d[\\d.,:]*\\s*(?:$|\\s|[x×]|-\\d|/\\s*(?:legs?|sides?|arms?|jambes?|c[oô]t[eé]|bras)"
  + "|(?:sets?|s[eé]ries?|reps?|s|sec|secs|seconds?|min|mins|minutes?|m|kg|lbs?)\\b)|amrap\\b)[\\s\\S]*$", "i");
/** The part of a typed line that names the exercise ("Step-up 3x8" -> "Step-up"). */
export const namePart = (text) => String(text || "").replace(AMOUNTS, "").trim();

const searchList = (params) => api.get("/api/exercise-catalogue/search", { query: { lang: uiLanguage(), ...params } })
  .then((res) => res.results || []).catch((e) => { e.handled = true; return []; });

/**
 * exerciseBox({value, placeholder, label, onPick(choice, text), onText(text)}) -> {el, input, close()}
 * choice = {id} (one of My exercises) | {entry} (from Garmin's list) | {name} (a new one). Enter on a highlighted choice
 * picks it; else onText gets what was typed. The list opens above the box, so the buttons under it can be clicked, and
 * closes once amounts are typed (the down arrow opens it again).
 */
export function exerciseBox(o) {
  const listId = uid("sx-list");
  const input = h("input", { type: "text", class: "sx-input", value: o.value || "", placeholder: o.placeholder, autocomplete: "off",
    maxlength: 200, role: "combobox", "aria-label": o.label, "aria-expanded": "false", "aria-controls": listId, "aria-autocomplete": "list" });
  const list = h("ul", { class: "sx-list", id: listId, role: "listbox", hidden: true });
  const rank = (x, want) => (fold(x.name) === want ? 0 : fold(x.name).startsWith(want) ? 1 : 2);
  let options = [];
  let active = -1;
  let found = [];                           // Garmin's results for `foundFor`
  let foundFor = null;
  let seq = 0;

  let asked = false;                        // opened with the arrow keys beside typed amounts
  const close = () => { list.hidden = true; active = -1; asked = false; input.setAttribute("aria-expanded", "false"); input.removeAttribute("aria-activedescendant"); };
  const pick = (i) => {
    const choice = options[i];
    const text = input.value;
    close();
    if (choice) o.onPick(choice.value, text);
  };
  const mark = () => {
    [...list.querySelectorAll("[role=option]")].forEach((li, i) => {
      li.classList.toggle("active", i === active);
      li.setAttribute("aria-selected", String(i === active));
      if (i === active) { input.setAttribute("aria-activedescendant", li.id); li.scrollIntoView({ block: "nearest" }); }
    });
    if (active < 0) input.removeAttribute("aria-activedescendant");
  };

  /** As tall as what is above the box can show. */
  const fit = () => {
    let top = 0;
    for (let el = input.parentElement; el; el = el.parentElement) {
      if (/auto|scroll/.test(getComputedStyle(el).overflowY)) { top = el.getBoundingClientRect().top - el.scrollTop; break; }
      if (el === document.documentElement) top = -window.scrollY;
    }
    list.style.maxHeight = `min(15rem, ${Math.max(96, Math.floor(input.getBoundingClientRect().top - top - 8))}px)`;
  };
  const draw = () => {
    const typed = namePart(input.value);
    if (!typed || document.activeElement !== input || (!asked && typed !== input.value.trim())) return close();
    const want = fold(typed);
    const mine = myExercises().filter((x) => fold(x.name).includes(want))
      .sort((a, b) => rank(a, want) - rank(b, want)).slice(0, LIMIT);
    const taken = new Set(myExercises().map((x) => fold(x.name)));
    const garmin = (foundFor === typed ? found : []).filter((e) => !taken.has(fold(e.name))).slice(0, LIMIT);
    options = [
      ...mine.map((x) => ({ group: "mine", value: { id: x.id }, label: x.name, meta: x.garmin ? "" : t("strength.text.no_match") })),
      ...garmin.map((e) => ({ group: "garmin", value: { entry: e }, label: e.name, meta: [e.general ? t("strength.match.general") : null, equipmentText(e)].filter(Boolean).join(" · ") })),
      ...(sameName(typed) || typed.length > NAME_MAX ? [] : [{ group: "new", value: { name: typed }, label: t("strength.search.new", { name: typed }), meta: "" }]),
    ];
    // Enter takes one of My exercises only by its whole name: another name that starts so is a new exercise
    active = typed === input.value.trim() && mine.length && fold(mine[0].name) === want ? 0 : -1;
    const items = [];
    let group = null;
    options.forEach((opt, i) => {
      if (opt.group !== group && opt.group !== "new") items.push(h("li", { class: "sx-group", role: "presentation" }, t(`strength.search.${opt.group}`)));
      group = opt.group;
      items.push(h("li", { role: "option", id: `${listId}-${i}`, class: `sx-option sx-${opt.group}`, onmousedown: (e) => { e.preventDefault(); pick(i); } },
        h("span", { class: "sx-label" }, opt.label), opt.meta ? h("span", { class: "sx-meta muted small" }, opt.meta) : null));
    });
    if (!catalogue().read) items.push(h("li", { class: "sx-group muted", role: "presentation" }, t("strength.search.not_read")));
    render(list, items);
    fit();
    list.hidden = false;
    input.setAttribute("aria-expanded", "true");
    list.scrollIntoView({ block: "nearest" });
    mark();
  };

  const lookUp = debounce(async () => {
    const typed = namePart(input.value);
    if (!catalogue().read || typed.length < 2) return;
    const mine = ++seq;
    const results = await searchList({ q: typed, limit: LIMIT * 2 });
    if (mine !== seq) return;
    found = results;
    foundFor = typed;
    if (!list.hidden) draw();
  }, 200);

  input.addEventListener("input", () => { asked = false; draw(); lookUp(); });
  input.addEventListener("blur", () => { seq++; close(); });
  input.addEventListener("keydown", (e) => {
    if ((e.key === "ArrowDown" || e.key === "ArrowUp") && (options.length || list.hidden)) {
      e.preventDefault();
      if (list.hidden) { asked = true; draw(); return; }
      const step = e.key === "ArrowDown" ? 1 : -1;
      active = (active + step + options.length + (active < 0 && step < 0 ? 1 : 0)) % options.length;
      mark();
    } else if (e.key === "Enter" && !e.isComposing) {
      e.preventDefault();
      e.stopPropagation();
      if (!list.hidden && active >= 0) pick(active);
      else if (input.value.trim()) { const text = input.value.trim(); seq++; close(); o.onText(text); }
    } else if (e.key === "Escape" && !list.hidden) {
      e.preventDefault();                   // the list closes, not the dialog
      e.stopPropagation();
      close();
    }
  });
  return { el: h("div", { class: "sx-combo" }, input, list), input, close };
}

/** The choice as an exercise: {name, garmin, info} of a Garmin entry. */
export function fromEntry(entry) {
  const garmin = { category: entry.category, key: entry.key ?? null };
  remember(garmin, entry);
  return { name: entry.name, garmin };
}

/**
 * matchChooser({name, garmin (the current match or null), onChoose(garmin | null), onClose()}) -> node
 * Garmin's list by name, muscle group and equipment; "Remove the match".
 */
export function matchChooser(o) {
  const cat = catalogue();
  if (!cat.read) {
    return h("div", { class: "sx-match" }, h("p", { class: "small muted" }, t("strength.search.not_read")),
      h("div", { class: "row tight" }, o.garmin ? h("button", { type: "button", class: "btn small", onclick: () => o.onChoose(null) }, t("strength.match.remove")) : null,
        h("button", { type: "button", class: "btn small", onclick: () => o.onClose() }, t("common.close"))));
  }
  const q = h("input", { type: "text", class: "sx-match-q", value: o.name || "", "aria-label": t("strength.match.search"), autocomplete: "off" });
  const picker = (keys, label, nameOfKey) => h("select", { "aria-label": label },
    h("option", { value: "" }, label), (keys || []).map((k) => [nameOfKey(k), k]).sort((a, b) => a[0].localeCompare(b[0], uiLanguage()))
      .map(([text, k]) => h("option", { value: k }, text)));
  const muscle = picker(cat.muscle_keys, t("strength.match.muscle"), muscleName);
  const equipment = picker(cat.equipment_keys, t("strength.match.equipment"), equipmentName);
  const results = h("ul", { class: "sx-results" });
  let seq = 0;
  const draw = async () => {
    const mine = ++seq;
    let got = await searchList({ q: q.value.trim(), muscle: muscle.value || undefined, equipment: equipment.value || undefined, limit: 30 });
    // the athlete's own name often says more than Garmin's: when nothing fits it, show what its last word finds
    if (!got.length && !muscle.value && !equipment.value && q.value === (o.name || "") && q.value.includes(" ")) {
      got = await searchList({ q: q.value.trim().split(/\s+/).pop(), limit: 30 });
    }
    if (mine !== seq) return;
    render(results, got.length ? got.map((e) => h("li", null, h("button", { type: "button", class: "sx-result", onclick: () => o.onChoose(fromEntry(e).garmin) },
      h("span", { class: "sx-label" }, e.name), h("span", { class: "sx-meta muted small" }, [e.general ? t("strength.match.general") : e.category_name, equipmentText(e)].filter(Boolean).join(" · ")))))
      : h("li", { class: "muted small" }, t("strength.match.nothing")));
  };
  const later = debounce(draw, 200);
  q.addEventListener("input", later);
  muscle.addEventListener("change", draw);
  equipment.addEventListener("change", draw);
  const el = h("div", { class: "sx-match", role: "group", "aria-label": t("strength.match.title", { name: o.name }) },
    h("div", { class: "sx-match-bar" }, q, muscle, equipment),
    results,
    h("div", { class: "row tight" }, o.garmin ? h("button", { type: "button", class: "btn small", dataset: { action: "remove-match" }, onclick: () => o.onChoose(null) }, t("strength.match.remove")) : null,
      h("button", { type: "button", class: "btn small", dataset: { action: "close-match" }, onclick: () => o.onClose() }, t("common.close"))));
  el.addEventListener("keydown", (e) => {
    if (e.key === "Escape") { e.preventDefault(); e.stopPropagation(); o.onClose(); }
    if (e.key === "Enter" && e.target === q) { e.preventDefault(); e.stopPropagation(); const first = results.querySelector("button"); if (first) first.click(); }
    else if (e.key === "Enter") e.stopPropagation();
  });
  draw();
  requestAnimationFrame(() => q.focus());
  return el;
}

/** "Garmin: Step-up · Dumbbell" + "change", or "no Garmin exercise" + "choose"; the chooser opens under it.
 *  matchLine({exercise() -> the exercise, onChoose(garmin | null) -> promise, open (the chooser from the start)}) -> node */
export function matchLine(o) {
  const box = h("div", { class: "sx-matchline" });
  let open = !!o.open;
  const draw = () => {
    const x = o.exercise();
    if (!x) return render(box);
    const info = garminInfo(x.garmin);
    const toggle = h("button", { type: "button", class: "linklike", dataset: { action: "change-match" }, "aria-expanded": String(open),
      onclick: () => { open = !open; draw(); } }, t(info ? "strength.match.change" : "strength.match.choose"));
    render(box,
      h("p", { class: "small" },
        info ? [h("span", { class: "muted" }, t("strength.match.garmin_label")), " ", h("span", { dataset: { role: "match-name" } }, info.name),
          equipmentText(info) ? h("span", { class: "muted" }, ` · ${equipmentText(info)}`) : null]
          : h("span", { class: "tag warn sx-none" }, t("strength.text.no_match")),
        x.suggested ? [" ", h("span", { class: "tag" }, t("strength.text.suggested"))] : null, " ", toggle),
      open ? matchChooser({ name: x.name, garmin: x.garmin,
        onClose: () => { open = false; draw(); box.querySelector("[data-action=change-match]").focus(); },
        onChoose: async (garmin) => { open = false; await o.onChoose(garmin); draw(); } }) : null);
  };
  draw();
  return box;
}
