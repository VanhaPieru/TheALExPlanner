// One rule for every screen that keeps a draft (day editor, workout, template, types, set, zone and plan): what was
// changed elsewhere meanwhile (Claude, a second window, an undo) is never replaced without a word.
//
// The window follows such a change by itself (app.js reads the workspace again and takes its new etag), so the server's
// "stale" refusal no longer protects it. A draft therefore remembers the stored object it started from:
//
//   const watch = storedWatch({read, fields, name});
//   watch.start(stored)      the draft starts from this one (null: a new one, nothing to compare)
//   watch.wrote(saved)       the draft was just saved as this one; the workspace may still hold the one before
//   watch.stored()           the stored object to build the next write on (what the draft doesn't hold comes from it)
//   watch.state()            "same" | "changed" | "gone", against the workspace as it is now
//   watch.show(unsaved)      on "workspace": the note above the draft (watch.el), when there is something to lose
//   await watch.ask()        right before writing: "write" (nothing changed, or "Keep mine"), "new" (it was deleted: save
//                            as a new one), "theirs" (take the stored one), null (back to editing: nothing is written)
//
// read() gives the stored object now, null when it is gone. fields(object) lists what the draft would write, and only
// that: [{key, label, value, text}]; links to Garmin, a frozen day's snapshot and the like are left out, so a push or the
// freeze is no change. `text` is the value in words (left out: only the label is said). A key "a.b" is a part of "a": when
// "a" itself was added or removed its parts aren't listed. `order: true`: the value is a list of ids, compared by their
// order alone. `choiceKey`: what the two answers mean, when it isn't the whole object that is replaced.

import { h, render } from "../components/dom.js";
import { t } from "../i18n.js";
import { openDialog } from "../components/dialog.js";

const MAX_ROWS = 8;
const MAX_TEXT = 80;

const isEmpty = (v) => v === null || v === undefined || v === "" || (typeof v === "object" && !Object.keys(v).length);
/** A value as text for comparing: keys in one order, empty ones left out. */
export const canon = (x) => JSON.stringify(x, (k, v) => (v && typeof v === "object" && !Array.isArray(v)
  ? Object.fromEntries(Object.keys(v).sort().filter((key) => !isEmpty(v[key])).map((key) => [key, v[key]])) : v));
export const same = (a, b) => (isEmpty(a) && isEmpty(b)) || canon(a) === canon(b);
const clone = (x) => (x ? JSON.parse(JSON.stringify(x)) : null);
const short = (s) => { const x = String(s); return x.length > MAX_TEXT ? `${x.slice(0, MAX_TEXT - 1)}…` : x; };

/** What differs between two objects told by `fields`: [{key, text}], one line of words each. */
export function differences(was, now, fields) {
  const [a, b] = [was, now].map((x) => new Map(fields(x).map((f) => [f.key, f])));
  const equal = (x, y) => {
    if (!x || !y) return false;
    if (!x.order) return same(x.value, y.value);
    const common = (p, q) => p.value.filter((id) => q.value.includes(id)).join("|");
    return common(x, y) === common(y, x);
  };
  const whole = (k) => !k.includes(".") || k.split(".").slice(0, -1).every((_, i, all) => {
    const up = all.slice(0, i + 1).join(".");
    return a.has(up) === b.has(up);
  });
  return [...new Set([...a.keys(), ...b.keys()])].filter((k) => whole(k) && !equal(a.get(k), b.get(k))).map((key) => {
    const [x, y] = [a.get(key), b.get(key)];
    const { label } = y || x;
    const [from, to] = [x, y].map((f) => (f && f.text ? short(f.text) : ""));
    if (!x) return { key, text: t(to ? "changed.row_added_as" : "changed.row_added", { label, now: to }) };
    if (!y) return { key, text: t("changed.row_removed", { label }) };
    // (the words can be the same for two values that aren't)
    return { key, text: from === to ? t("changed.row_other", { label }) : t("changed.row", { label, was: from || "—", now: to || "—" }) };
  });
}

export function storedWatch({ read, fields, name, choiceKey = "changed.choice" }) {
  let base = null;
  let before;                              // after wrote(): what the workspace held then, until it is read again
  const el = h("div", { class: "changed-under", hidden: true });
  const rows = (now) => (base && now ? differences(base, now, fields) : []);
  const state = () => {
    if (!base) return "same";
    const now = read();
    const differs = !now || rows(now).length > 0;
    if (before !== undefined) {
      if (differs && (now && before ? !differences(before, now, fields).length : !now === !before)) return "same";
      before = undefined;
    }
    return !now ? "gone" : differs ? "changed" : "same";
  };
  const start = (stored) => { base = clone(stored); before = undefined; show(false); };
  const wrote = (saved) => { const held = clone(read()); start(saved); before = held; };
  const list = (all) => h("ul", { class: "small", dataset: { role: "changed-rows" } }, all.slice(0, MAX_ROWS).map((r) => h("li", { dataset: { key: r.key } }, r.text)),
    all.length > MAX_ROWS ? h("li", null, t("changed.more", { count: all.length - MAX_ROWS })) : null);
  const show = (unsaved) => {
    const now = state();
    el.hidden = !unsaved || now === "same";
    render(el, el.hidden ? null : h("div", { class: "callout warn small", role: "status", dataset: { role: "changed-under" } },
      h("p", null, t(now === "gone" ? "changed.note_gone" : "changed.note")), now === "gone" ? null : list(rows(read()))));
  };
  const question = (gone, stored) => openDialog({
    titleKey: gone ? "changed.gone_title" : "changed.title",
    body: h("div", { dataset: { role: "changed-ask" } }, h("p", null, t(gone ? "changed.gone" : "changed.intro", { name: name() })),
      gone ? null : [list(rows(stored)), h("p", { class: "small" }, t(choiceKey))]),
    actions: [{ labelKey: "changed.back", value: "back" }, { labelKey: gone ? "changed.drop" : "changed.take", value: "theirs" },
      { labelKey: gone ? "changed.as_new" : "changed.mine", value: gone ? "new" : "write", kind: "primary" }],
    // (a second click or Enter meant for Save doesn't answer)
    onOpen: (dlg) => dlg.querySelector('[data-action="back"]').focus(),
  });
  const ask = async () => {
    for (;;) {
      const now = state();
      if (now === "same") return "write";
      const stored = clone(read());                          // what the question is about: a later change asks again
      const choice = await question(now === "gone", stored);
      if (choice === "write") { base = stored; show(false); }
      else return choice === "theirs" || choice === "new" ? choice : null;
    }
  };
  return { el, state, show, ask, start, wrote, base: () => clone(base), stored: () => clone(state() === "same" && before !== undefined ? base : read() || base) };
}
