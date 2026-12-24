// Quick add (QoL-11, Tier B): one line at the top of the day editor where a day is typed as shorthand ("GA 10",
// "VO2 5x1000 13 + 6 strides"). The server reads it (POST /api/preview/quick-add: one grammar, in Python, tested there):
// what it understood, the issues, the engine's name for the result and suggestions for the word at the caret, taken
// from the user's own workouts, sets and past sessions. Enter fills the editor's draft (onApply); nothing is saved
// until the editor's own Save, so the same validation, lock, etag and undo apply. Errors block Enter and say why.
//
// Keyboard: type; ArrowDown / ArrowUp move through the suggestions; Enter takes the highlighted suggestion, or fills the
// editor when none is highlighted; Esc closes the suggestions, then clears the line (an empty line lets Esc close the
// dialog as usual); Tab leaves. The list is an ARIA combobox / listbox.

import { h, render, debounce, uid } from "../components/dom.js";
import { t, fmtKm, fmtDuration } from "../i18n.js";
import * as api from "../api.js";
import { issueList } from "../components/issues.js";
import { typeChip } from "../components/chips.js";
import { hmmSeconds } from "../sports/index.js";

/**
 * quickAdd({context() -> {workout, km, duration, date, halfway} (the editor's current values), hasChanges() -> true when the
 * draft has block changes that a fill replaces, typeLookup(key) -> {name, color}, shortName(name) -> the name without
 * the Garmin prefix, onApply(fill, result), words() -> {placeholder, help} of the session's sport, or null for the shared
 * texts and the server's examples, onLegs(legs, result) -> Promise<true when saved>, or null where a line of several
 * legs can't be taken (WP17 M8: they are new sessions), formTyped() -> true when the fields below hold something of the
 * athlete's, which such a line doesn't save}) -> {el, input, sync(), focus(), clear()}
 */
export function quickAdd(o) {
  const inputId = uid("qa");
  const listId = uid("qa-list");
  const helpId = uid("qa-help");
  const input = h("input", {
    id: inputId, type: "text", class: "quick-add-input", autocomplete: "off", spellcheck: "false", maxlength: 200,
    role: "combobox", "aria-autocomplete": "list", "aria-expanded": "false", "aria-controls": listId,
    "aria-describedby": helpId, placeholder: t("quick_add.placeholder"), dataset: { role: "quick-add" },
  });
  const list = h("ul", { id: listId, class: "quick-add-list", role: "listbox", "aria-label": t("quick_add.suggestions"), hidden: true });
  const help = h("p", { id: helpId, class: "small muted quick-add-help" }, t("quick_add.help_default"));
  const status = h("div", { class: "quick-add-status", "aria-live": "polite", dataset: { role: "quick-add-status" } });
  const el = h("div", { class: "quick-add", dataset: { role: "quick-add-box" } },
    h("label", { for: inputId, class: "quick-add-label" }, t("quick_add.label")),
    h("div", { class: "quick-add-combo" }, input, list),
    help, status);

  // a sport's own placeholder and help: its example instead of the server's, which are the most used workouts of all
  let own = null;
  const sync = () => {
    const next = (o.words && o.words()) || null;
    if (JSON.stringify(next) === JSON.stringify(own)) return;
    own = next;
    input.placeholder = own ? own.placeholder : t("quick_add.placeholder");
    help.textContent = own ? own.help : t("quick_add.help_default");
  };

  let res = null;            // the last answer, for res.text
  let active = -1;           // the highlighted suggestion
  let seq = 0;
  let controller = null;
  let pending = null;        // the request in flight (a Promise)

  const body = () => {
    const c = (o.context && o.context()) || {};
    return { text: input.value, cursor: input.selectionStart ?? input.value.length, workout: c.workout || null,
      km: typeof c.km === "number" ? c.km : null, ...(c.duration ? { duration: c.duration } : {}), date: c.date || null, halfway: c.halfway ?? null };
  };

  const ask = () => {
    const mine = ++seq;
    if (controller) controller.abort();
    controller = new AbortController();
    const req = body();
    pending = api.post("/api/preview/quick-add", req, { expectIssues: true, signal: controller.signal })
      .then((r) => { if (mine === seq) { res = r; draw(); } return r; })
      .catch((e) => {
        if (e && e.name === "AbortError") return null;
        if (e) e.handled = true;
        if (mine === seq) { res = null; render(status, h("p", { class: "field-issue" }, t("quick_add.failed"))); closeList(); }
        return null;
      });
    return pending;
  };
  const askSoon = debounce(ask, 150);

  // ---------------------------------------------------------------- what was understood
  const partNode = (p) => {
    const via = p.via === "type" ? t("quick_add.via.type", { type: p.detail || "" })
      : p.via === "prefix" ? t("quick_add.via.prefix", { text: p.source })
        : p.via === "current" ? t("quick_add.via.current")
          : p.via === "joined" ? t("quick_add.via.joined") : p.via === "most_used" ? t("quick_add.via.most_used") : null;
    const text = p.role === "km" ? fmtKm(Number(p.text)) : p.role === "duration" ? fmtDuration(hmmSeconds(p.text)) : p.role === "slot" ? t(`slot.${p.text}`) : p.text;
    const role = p.role === "extra" && p.block ? "extra_changed" : p.role;
    return h("li", { class: ["qa-part", `qa-${p.role}`, p.unchanged && "unchanged"], dataset: { part: p.role } },
      h("span", { class: "qa-role" }, t(`quick_add.role.${role}`)), " ",
      h("span", { class: "qa-text" }, text),
      p.set && p.set !== p.text && (p.role === "main_set" || p.role === "extra") ? h("span", { class: "muted" }, ` · ${p.set}`) : null,
      p.unchanged ? h("span", { class: "muted" }, ` (${t("quick_add.unchanged")})`) : null,
      via ? h("span", { class: "muted" }, ` (${via})`) : null);
  };

  const draw = () => {
    if ((!own || own.examples) && res && res.examples && res.examples.length) {
      help.textContent = t("quick_add.help", { examples: res.examples.map((x) => `“${x}”`).join(t("quick_add.or")) });
    }
    if (!res || !input.value.trim()) { render(status); drawList([]); return; }
    const errors = (res.issues || []).filter((i) => i.severity === "error");
    render(status,
      understood(),
      !errors.length ? (res.legs ? legsResult() : res.name ? result() : null) : null,
      res.issues && res.issues.length ? issueList(res.issues, { compact: true }) : null,
      res.fill && o.hasChanges && o.hasChanges() ? h("p", { class: "small warn-text", dataset: { role: "quick-add-replaces" } }, t("quick_add.replaces_changes")) : null,
      res.legs && o.onLegs && o.formTyped && o.formTyped() ? h("p", { class: "small warn-text", dataset: { role: "quick-add-replaces" } }, t("quick_add.legs_drops")) : null,
      h("p", { class: "small muted" }, nextStep(errors.length)));
    drawList(document.activeElement === input ? (res.suggestions || []) : []);
  };
  // WP17 M8: a line of several legs ("brick 1h + 5 km") says each part's leg: one list per leg
  const understood = () => {
    const parts = res.understood || [];
    if (!parts.length) return null;
    if (!parts.some((p) => p.leg)) return h("ul", { class: "qa-parts", dataset: { role: "quick-add-understood" } }, parts.map(partNode));
    return h("div", { dataset: { role: "quick-add-understood" } }, [...new Set(parts.map((p) => p.leg))].map((n) =>
      h("ul", { class: "qa-parts", dataset: { leg: String(n) } }, h("li", { class: "qa-leg" }, h("span", { class: "leg-n" }, String(n))),
        parts.filter((p) => p.leg === n).map(partNode))));
  };
  const nextStep = (errors) => {
    if (res.legs) return o.onLegs ? t("quick_add.enter_adds", { count: res.legs.length }) : t("quick_add.legs_new_only");
    return t(res.fill ? "quick_add.enter_fills" : errors ? "quick_add.blocked" : "quick_add.keep_typing");
  };
  const short = (name) => (o.shortName ? o.shortName(name) : name);
  /** The name as a chip in its type's colour, then the size and the time of one session. */
  const named = (x) => {
    const tp = x.type && o.typeLookup ? o.typeLookup(x.type) : null;
    const name = short(x.name);
    return [tp ? typeChip({ color: tp.color, text: name }) : h("strong", null, name), " ",
      h("span", { class: "muted small" }, [x.km ? fmtKm(x.km) : x.duration ? fmtDuration(hmmSeconds(x.duration)) : null,
        x.est_duration_sec && !x.duration ? t("preview.duration", { value: fmtDuration(x.est_duration_sec) }) : null].filter(Boolean).join(" · "))];
  };
  const result = () => h("p", { class: "qa-result", dataset: { role: "quick-add-result" } },
    h("span", { class: "muted" }, t("quick_add.gives")), " ", named(res));
  const legsResult = () => h("p", { class: "qa-result", dataset: { role: "quick-add-result" } },
    h("span", { class: "muted" }, t("quick_add.gives")), " ",
    res.legs.map((leg, i) => h("span", { class: "qa-result-leg" }, i ? h("span", { class: "muted" }, " + ") : null, named(leg))));

  // ---------------------------------------------------------------- suggestions
  const optionId = (i) => `${listId}-${i}`;
  const drawList = (items) => {
    active = -1;
    input.removeAttribute("aria-activedescendant");
    if (!items.length) { closeList(); return; }
    render(list, items.map((s, i) => h("li", {
      id: optionId(i), role: "option", class: "qa-option", "aria-selected": "false", dataset: { kind: s.kind, insert: s.insert },
      onmousedown: (ev) => { ev.preventDefault(); take(i, true); },
    },
    h("span", { class: "qa-label" }, s.kind === "km" ? fmtKm(Number(s.label)) : s.kind === "duration" ? fmtDuration(hmmSeconds(s.label)) : s.kind === "slot" ? t(`slot.${s.label}`) : s.label),
    h("span", { class: "qa-meta muted small" }, [
      t(`quick_add.kind.${s.via === "main" ? "main_kind" : s.kind}`),
      s.detail || null,
      s.via && s.kind === "workout" ? t("quick_add.via.type_short", { type: s.via }) : null,
      s.count ? t("quick_add.used", { count: s.count }) : null,
    ].filter(Boolean).join(" · ")))));
    list.hidden = false;
    input.setAttribute("aria-expanded", "true");
  };
  const closeList = () => {
    list.hidden = true;
    active = -1;
    input.setAttribute("aria-expanded", "false");
    input.removeAttribute("aria-activedescendant");
  };
  const highlight = (i) => {
    const items = [...list.children];
    if (!items.length) return;
    active = (i + items.length) % items.length;
    items.forEach((li, k) => { li.classList.toggle("active", k === active); li.setAttribute("aria-selected", k === active ? "true" : "false"); });
    input.setAttribute("aria-activedescendant", optionId(active));
    items[active].scrollIntoView({ block: "nearest" });
  };
  // `thenFill`: a mouse click. It always completes the word; it also fills the form like Enter does (Fix pack 1) only
  // when the clicked word is the last part of the line and no part of the fill came from the editor's current values
  // (Fix pack 2 R12: clicking "VO2" in a new session used to fill VO2 at the editor's 10 km and clear the line).
  // Otherwise the line stays for the user to keep typing. Enter on a highlighted row only completes the word (a second
  // Enter fills).
  const take = async (i, thenFill = false) => {
    const s = res && res.suggestions && res.suggestions[i];
    if (!s || !res || res.text !== input.value) return;
    const { start, end } = res.replace;
    const before = input.value.slice(0, start);
    const after = input.value.slice(end).replace(/^\s+/, "");
    input.value = `${before}${s.insert} ${after}`;
    const caret = before.length + s.insert.length + 1;
    input.setSelectionRange(caret, caret);
    closeList();
    const answer = ask();
    if (!thenFill || after) return;
    await answer;
    const fromCurrent = res && (res.understood || []).some((p) => p.via === "current");
    if (res && res.fill && !fromCurrent && res.text === input.value) await apply();
  };

  // ---------------------------------------------------------------- fill the editor
  const apply = async () => {
    if (!input.value.trim()) return;
    if (!res || res.text !== input.value) await ask();
    if (res && res.legs && o.onLegs) {
      closeList();
      await o.onLegs(res.legs, res);                        // saved at once; a refused save keeps the line
      return;
    }
    if (!res || !res.fill) { draw(); return; }
    const done = res;
    o.onApply(res.fill, res);
    input.value = "";
    res = null;
    closeList();
    const name = done.name ? short(done.name) : "";
    render(status, h("p", { class: "small qa-applied", dataset: { role: "quick-add-applied" } }, t("quick_add.applied", { name })));
  };

  input.addEventListener("input", () => { active = -1; askSoon(); });
  input.addEventListener("focus", () => { if (res && input.value.trim()) drawList(res.suggestions || []); });
  input.addEventListener("blur", () => setTimeout(() => { if (document.activeElement !== input) closeList(); }, 100));
  input.addEventListener("keydown", (ev) => {
    const open = !list.hidden;
    if (ev.key === "ArrowDown" || ev.key === "ArrowUp") {
      ev.preventDefault();
      if (!open) { if (res && res.text === input.value && (res.suggestions || []).length) drawList(res.suggestions); else return; }
      highlight(active < 0 ? (ev.key === "ArrowDown" ? 0 : list.children.length - 1) : active + (ev.key === "ArrowDown" ? 1 : -1));
    } else if (ev.key === "Enter") {
      ev.preventDefault();
      if (open && active >= 0) take(active);
      else { askSoon.cancel(); apply(); }
    } else if (ev.key === "Escape") {
      if (open) { ev.preventDefault(); ev.stopPropagation(); closeList(); return; }
      if (input.value) {
        ev.preventDefault(); ev.stopPropagation();
        input.value = ""; res = null; askSoon.cancel(); seq++; render(status);
      }
    } else if (ev.key === "Tab") closeList();
  });

  ask();                     // the examples for the help line (an empty text answers only them)
  sync();
  return { el, input, sync, focus: () => input.focus(), clear: () => { input.value = ""; res = null; render(status); closeList(); } };
}
