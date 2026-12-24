// Typing and pasting a workout's lines, for any sport that reads typed lines (WP17,
// docs/sports/README.md#the-sport-module): the add box under the lines and in a round, the Paste lines panel, and the
// keys of an open line. What is typed and not read yet is kept in state.js. The sport gives the reading, its words and
// what a read row becomes; the rest is the same for all.
// Keys: type, Enter adds and the box is ready for the next; in an open line Enter closes it, Esc too.
//
//   const lines = typedLines({
//     words: {placeholder, label, inRound, unread, pasteHelp, ...}   i18n keys over WORDS below (these five have no
//                                       neutral text: label and inRound name the box, unread says how to write a line)
//     action: "add-line"                the box's data-action ("add-line-in" inside a round)
//     read(text, ed)                    -> promise of rows [{text, read, ...}], one a line: what the panel lists. For a
//                                       sport of POST /api/sports/{sport}/read-lines: readSportLines
//     readBox(text, ed, chosen)         -> promise of what the box adds: rows, or null when they can't be read. Default: the
//                                       rows of read(). All or nothing: one row that isn't read keeps the text in the box
//     blocks(rows, {ed, into, stay})    -> {blocks (no ids), open (the line opens)}: what read rows become. `stay`: the
//                                       athlete is on to something else, so nothing should open. Default: the rows' blocks
//     why(row)                          what is wrong with a row that isn't read ("" = words.unread). Default: its messages
//     warn(row)                         what to say of a row that is read all the same ("" = nothing, the default): in the
//                                       panel, and under the box once its line is added, until dismissed
//     offer(row, ed)                    -> {label, run() -> promise of bool} | null: a button that could make the row
//                                       readable; the text is read again once it did. Default: add the row's `zone`
//     names(row)                        whether a read row only says what the rows under it are ("Main set:"). Default: it
//                                       has no blocks. It isn't counted, and stays in the panel above a row that isn't read
//     prepare(text, into)               the box's text before it is read. Default: as typed
//     box({placeholder, label, onText(text), onPick(choice, text)}) -> {el, input}   a text box of its own (suggestions).
//                                       Enter calls onText; a pick calls onPick, its choice goes to readBox as `chosen`
//     pasteRow(row)                     the content of a row of the panel. Default: its text, and what is wrong with it
//     skip                              a selector: controls of an open line whose Enter is their own
//   });
//   lines.addBox(ed, into)              -> {el, input}: the box, under the lines (into null) or in a round
//   lines.paste(ed, box)                -> {button, slot}: "Paste lines", and where its panel opens
//   lines.keys(el, b, at, ed)           -> el: Enter and Esc in the fields of the open line `b` (web/sports/index.js `at`)
//   lines.tryRead(ed, text, chosen)     -> promise of {lines, message, offer}: readBox and what stopped it (a line's own box)
//   lines.put(ed, into, rows, stay)     -> bool: add read rows; false when they can't go there
//
// Its class names (sx-...) are those of web/styles.css, where the first sport with typed lines put them.

import { h, render, debounce } from "../../components/dom.js";
import { t, uiLanguage } from "../../i18n.js";
import * as api from "../../api.js";
import { setLocalIssue } from "../../components/inputs.js";
import { toast } from "../../components/dialog.js";
import { addButton } from "../index.js";
import { typedOf, isCurrent, inTurn, refusesEnter } from "./state.js";

const WORDS = {
  failed: "workouts.typed.failed",
  editKept: "workouts.typed.edit_kept",
  dropKept: "workouts.typed.drop_kept",
  onlyNames: "workouts.typed.only_names",
  paste: "workouts.typed.paste",
  pasteLabel: "workouts.typed.paste_label",
  pastePlaceholder: "workouts.typed.paste_placeholder",
  pasteAdd: "workouts.typed.paste_add",
  pasteLeft: "workouts.typed.paste_left",
  pasteFailed: "workouts.typed.paste_failed",
  pasteRetry: "workouts.typed.paste_retry",
  pasteUnread: "workouts.typed.paste_unread",
  addedWith: "workouts.typed.added_with",
};
const MOST_WARNED = 3;                      // the last lines added with a warning, under the box

// what to focus once a redraw has made it (a day's list is drawn again only after its preview answers)
let wantBox = null;                         // the id of a round whose add box takes the focus
const addBoxes = new WeakMap();             // ed -> the input of its own add box
export const focusSoon = (el) => requestAnimationFrame(() => { if (el.isConnected) el.focus(); });

/** The rows of a text, read by the sport on the server (SportModule.read_lines); `pool`: the workout's own, if any. */
export const readSportLines = (sport, text, { pool = null } = {}) => api.post(`/api/sports/${sport}/read-lines`,
  { text, lang: uiLanguage(), ...(pool ? { pool } : {}) }, { expectIssues: true }).then((res) => res.lines);

/** A row names a zone the athlete could have (`zone`): the button that adds it. */
export function zoneOffer(row) {
  const { zone } = row;
  if (!zone) return null;
  return { label: t("workouts.typed.add_zone", { name: zone.name || zone.key }), run: async () => {
    try { await api.post("/api/zones", zone, { expectIssues: true }); return true; } catch (e) {
      if (!(e instanceof api.ApiError)) throw e;
      e.handled = true;
      toast(e.error || t("errors.unknown"), { kind: "error" });
      return false;
    }
  } };
}

/** A plain text box: Enter reads what is typed. */
function plainBox({ placeholder, label, onText }) {
  const input = h("input", { type: "text", class: "sx-input", placeholder, autocomplete: "off", maxlength: 200, "aria-label": label });
  input.addEventListener("keydown", (e) => {
    if (e.key !== "Enter" || e.isComposing) return;
    e.preventDefault();
    e.stopPropagation();
    if (input.value.trim()) onText(input.value.trim());
  });
  return { el: h("div", { class: "sx-combo" }, input), input };
}

/** A field of an open line, with a slot of its own for what it can't read. */
export const lineField = (labelKey, control, cls = "") => h("div", { class: `sx-f ${cls}`, dataset: { issues: "" } },
  h("label", { class: "small inline-field" }, t(labelKey), control.el || control), h("div", { class: "field-issues" }));

/** A new line goes before the rest that ends a round. */
const insideRound = (into) => {
  const last = into && (into.blocks || [])[into.blocks.length - 1];
  return last && last.kind === "step" ? { before: last.id } : {};
};

const offerButton = (offer, onclick) => h("button", { type: "button", class: "btn small", dataset: { action: "take-offer" }, onclick }, offer.label);

export function typedLines(spec) {
  const o = {
    action: "add-line",
    readBox: (text, ed) => o.read(text, ed),
    blocks: (rows) => ({ blocks: rows.flatMap((r) => r.blocks || []), open: false }),
    why: (row) => (row.messages || []).join(" "),
    warn: () => "",
    offer: zoneOffer,
    names: (row) => !!row.blocks && !row.blocks.length,
    prepare: (text) => text,
    box: plainBox,
    pasteRow: null,
    skip: null,
    ...spec,
  };
  const words = { ...WORDS, ...spec.words };

  /** The read rows that come with a warning: [{text, message}]. */
  const warnings = (rows) => rows.filter((r) => r.read !== false).map((r) => ({ text: r.text, message: o.warn(r) })).filter((w) => w.message);

  // --------------------------------------------------------------------------- adding
  function put(ed, into, rows, stay = false) {
    const { blocks, open } = o.blocks(rows, { ed, into, stay });
    if (into && !open && !stay) wantBox = into.id;
    return ed.add(blocks, into, { ...insideRound(into), open: !!open }) !== false;
  }

  async function tryRead(ed, text, chosen = null) {
    const refused = (message, offer = null) => ({ lines: null, message: message || t(words.unread), offer });
    try {
      const rows = await o.readBox(text, ed, chosen);
      if (!rows || !rows.length) return refused();
      const bad = rows.filter((r) => r.read === false);
      if (bad.length) return refused(bad.map(o.why).filter(Boolean).join(" "), bad.map((r) => o.offer(r, ed)).find(Boolean) || null);
      return rows.every(o.names) ? refused(t(words.onlyNames)) : { lines: rows, message: t(words.unread), offer: null };
    } catch (e) {
      if (!(e instanceof api.ApiError)) throw e;
      e.handled = true;
      toast(t(words.failed), { kind: "error" });
      return refused(t(words.failed));
    }
  }

  /** The box of the "+ ..." row. What it can't take comes back to it, or, when the next line is being typed by then, waits
   *  under it. */
  function addBox(ed, into) {
    const key = into ? into.id : "";
    const was = typedOf(ed).boxes.get(key);
    const kept = was ? was.kept : [];       // [{text, message, offer}] waiting under the box
    const waiting = h("div", { class: "sx-kept" });
    const warned = was ? was.warned : [];   // [{text, message}]: lines added, with something to know about them
    const notes = h("div", { class: "sx-warned", "aria-live": "polite" });
    let message = null;
    let offer = null;
    let box = null;
    const say = (text, more = null) => {
      message = text;
      setLocalIssue(box.input, text);
      if (more !== offer) { offer = more; drawKept(); }
    };
    const drawKept = () => render(waiting, offer ? h("p", { class: "small" }, offerButton(offer, takeOffer)) : null,
      kept.map((k) => h("p", { class: "small" }, h("span", { class: "field-issue" }, k.message), " ",
        h("button", { type: "button", class: "btn small", dataset: { action: "edit-kept" }, onclick: () => take(k) }, t(words.editKept, { text: k.text })), " ",
        h("button", { type: "button", class: "btn small", dataset: { action: "drop-kept" }, onclick: () => { kept.splice(kept.indexOf(k), 1); drawKept(); ed.typing(); box.input.focus(); } }, t(words.dropKept, { text: k.text })))));
    const drawNotes = () => render(notes, warned.map((w) => h("p", { class: "small sx-warn" }, h("span", null, t(words.addedWith, w)),
      h("button", { type: "button", class: "btn small", dataset: { action: "drop-warning" }, "aria-label": t("common.close"), title: t("common.close"),
        onclick: () => { warned.splice(warned.indexOf(w), 1); drawNotes(); box.input.focus(); } }, "×"))));
    /** What the offer adds is there: the text is read again (by the box of now: the list may have been drawn again). */
    const takeOffer = async (e) => {
      const text = box.input.value;
      e.currentTarget.disabled = true;
      const done = await offer.run();
      const now = typedOf(ed).boxes.get(key);
      if (!now) return;
      if (done && now.input.value === text) now.read(); else now.redraw();
    };
    /** A waiting line goes back into the box; what is in the box waits instead. */
    const take = (k) => {
      kept.splice(kept.indexOf(k), 1);
      if (box.input.value.trim()) kept.push({ text: box.input.value.trim(), message: message || t(words.unread), offer });
      box.input.value = k.text;
      say(k.message, k.offer);
      drawKept();
      box.input.focus();
    };
    const typed = (entered, chosen = null) => {
      const text = o.prepare(entered, into);
      box.input.value = "";
      say(null);
      inTurn(ed, async (st) => {
        const got = await tryRead(ed, text, chosen);
        if (!isCurrent(ed, st)) return;
        const round = into && [...ed.blocks()].find((b) => b.id === into.id);
        // the list, and this box in it, may have been drawn again; a round removed meanwhile leaves its line to the main one
        const now = (!into || round) && st.boxes.get(key) || st.boxes.get("");
        if (!got.lines || !put(ed, round || null, got.lines, st.quiet || !!now.input.value.trim())) now.giveBack(entered, got.message, got.offer);
        else ((!into || round) && st.boxes.get(key) || st.boxes.get("")).warn(warnings(got.lines));   // the box of after the redraw
      });
    };
    box = o.box({
      placeholder: t(into ? words.inRound : words.placeholder), label: t(into ? words.inRound : words.label),
      onText: (text) => typed(text),
      onPick: (choice, text) => typed(text, choice),
    });
    const { input } = box;
    input.dataset.action = into ? `${o.action}-in` : o.action;
    input.dataset.addBox = key;
    input.addEventListener("input", () => { if (message) say(null); ed.typing(); });
    const el = h("div", { class: "sx-addbox", dataset: { issues: "" } }, box.el, h("div", { class: "field-issues" }), waiting, notes);
    drawNotes();
    typedOf(ed).boxes.set(key, {
      input, kept, warned,
      warn: (said) => {
        if (!said.length) return;
        warned.push(...said.filter((w) => !warned.some((x) => x.text === w.text && x.message === w.message)));
        warned.splice(0, warned.length - MOST_WARNED);
        drawNotes();
      },
      said: () => ({ message, offer }),
      left: () => !!input.value.trim() || kept.length > 0,
      read: () => { if (input.value.trim()) typed(input.value.trim()); },
      redraw: () => drawKept(),
      enter: () => {
        const all = [...kept.splice(0).map((k) => k.text), input.value.trim()].filter(Boolean);
        drawKept();
        all.forEach((text) => typed(text));
      },
      giveBack: (text, why, more = null) => {
        if (input.value.trim()) { kept.push({ text, message: why, offer: more }); drawKept(); } else { input.value = text; say(why, more); }
      },
      focus: () => { if (!input.value.trim() && kept.length) take(kept[0]); else input.focus(); },
    });
    if (was) {
      input.value = was.input.value;
      const said = was.said();
      if (said.message) say(said.message, said.offer);
      drawKept();
      // drawn again while it was typed in: the cursor stays where it was
      if (document.activeElement === was.input) {
        const at = was.input.selectionStart;
        queueMicrotask(() => { if (input.isConnected) { input.focus(); input.setSelectionRange(at, at); } });
      }
    }
    if (!into) addBoxes.set(ed, input);
    else if (wantBox === into.id) { wantBox = null; focusSoon(input); }
    return { el, input };
  }

  // --------------------------------------------------------------------------- paste lines
  /** A row of the panel without a pasteRow: its text, and what is wrong with it. */
  const plainRow = (row, again, ed) => {
    const offer = row.read ? null : o.offer(row, ed);
    return [h("span", { class: "sx-name" }, row.text), row.read ? null : [" ", h("span", { class: "tag warn sx-none" }, o.why(row) || t(words.pasteUnread))],
      row.read && o.warn(row) ? h("span", { class: "small sx-warn" }, o.warn(row)) : null,
      offer ? [" ", offerButton(offer, async (e) => { e.currentTarget.disabled = true; await offer.run(); again(); })] : null];
  };

  /** The texts the panel keeps: the rows that aren't read, each under the row that says what it is. */
  function leftOver(rows) {
    const out = [];
    let name = null;
    for (const row of rows) {
      if (!row.read) { if (name) out.push(name); name = null; out.push(row.text); } else if (o.names(row)) name = row.text;
    }
    return out;
  }

  /** The panel, kept in what is typed here (state.js) while it is open: {el, focus(), left(), stop() (a save stops at it),
   *  onClose(added)}. Only Cancel drops a text. */
  function pastePanel(ed) {
    const area = h("textarea", { rows: 7, maxlength: 10000, "aria-label": t(words.pasteLabel), placeholder: t(words.pastePlaceholder) });
    const results = h("ul", { class: "sx-pasted" });
    const said = h("div", { class: "field-issues" });
    const panel = { onClose: () => {}, focus: () => area.focus(), left: () => !!area.value.trim() };
    const say = (key, ...more) => render(said, key ? h("p", { class: "field-issue", role: "alert" }, t(key), more) : null);
    panel.stop = () => { if (!said.firstChild) say(words.pasteLeft); panel.el.scrollIntoView({ block: "nearest" }); area.focus(); };
    let rows = [];
    let seq = 0;
    const good = () => rows.filter((r) => r.read);
    const ok = h("button", { type: "button", class: "btn small primary", dataset: { action: "paste-add" }, disabled: true, onclick: () => {
      const rest = leftOver(rows);
      const said = warnings(good());
      if (!put(ed, null, good(), rest.length > 0)) { panel.stop(); return; }
      const under = typedOf(ed).boxes.get("");    // the panel may close: the warnings of the lines added stay under the box
      if (under) under.warn(said);
      area.value = rest.join("\n");         // what can't be read stays, to be changed or deleted
      rows = [];
      if (rest.length) { look(); area.focus(); } else panel.onClose(true);
      ed.typing();
    } });
    const count = () => {
      const n = good().filter((r) => !o.names(r)).length;
      ok.textContent = t(words.pasteAdd, { count: n });
      ok.disabled = !n;
    };
    const look = async () => {
      const mine = ++seq;
      const text = area.value;
      if (!text.trim()) { rows = []; render(results); count(); return; }
      let got;
      try { got = await o.read(text, ed); } catch (e) {
        if (!(e instanceof api.ApiError)) throw e;
        e.handled = true;
        if (mine === seq) say(words.pasteFailed, " ", h("button", { type: "button", class: "btn small", dataset: { action: "paste-retry" }, onclick: () => { say(null); look(); } }, t(words.pasteRetry)));
        return;
      }
      if (mine !== seq) return;
      rows = got;
      render(results, rows.map((r) => h("li", { class: [!o.pasteRow && "plain", !r.read && "unread"] }, o.pasteRow ? o.pasteRow(r) : plainRow(r, look, ed))));
      count();
    };
    const read = debounce(look, 350);
    area.addEventListener("input", () => { ok.disabled = true; seq++; say(null); read(); ed.typing(); });
    count();
    panel.el = h("div", { class: "sx-paste", dataset: { role: "paste" } },
      h("p", { class: "small muted" }, t(words.pasteHelp)), area, said, results,
      h("div", { class: "row tight" }, ok, h("button", { type: "button", class: "btn small", dataset: { action: "paste-cancel" }, onclick: () => panel.onClose(false) }, t("common.cancel"))));
    panel.el.addEventListener("keydown", (e) => {
      if (e.key !== "Escape") return;
      e.preventDefault();
      e.stopPropagation();
      if (panel.left()) panel.stop(); else panel.onClose(false);
    });
    return panel;
  }

  function paste(ed, box) {
    const slot = h("div");                  // the panel opens here
    const show = (panel) => {
      typedOf(ed).paste = panel;
      button.setAttribute("aria-expanded", String(!!panel));
      render(slot, panel && panel.el);
      if (panel) panel.onClose = (added) => { show(null); ed.typing(); (added ? box.input : button).focus(); };
    };
    const button = addButton("paste-lines", t(words.paste), () => {
      const open = typedOf(ed).paste;
      if (!open) { const panel = pastePanel(ed); show(panel); panel.focus(); } else if (open.left()) open.stop(); else open.onClose(false);
    });
    show(typedOf(ed).paste);
    return { button, slot };
  }

  // --------------------------------------------------------------------------- an open line
  /** Enter and Esc in a line's fields close it: Enter goes to the add box, Esc back to the line. */
  function keys(el, b, at, ed) {
    el.addEventListener("keydown", (e) => {
      const field = e.target.matches("input, select") && !(o.skip && e.target.matches(o.skip));
      if (e.key === "Enter" && field) {
        e.preventDefault();
        e.stopPropagation();
        if (refusesEnter(ed, e.target)) return;
        if (at.parent) wantBox = at.parent.id;
        ed.close();
        const box = !at.parent && addBoxes.get(ed);
        if (box) box.focus();
      } else if (e.key === "Escape" && !e.defaultPrevented) {
        e.preventDefault();
        e.stopPropagation();
        const root = el.closest(".block-list");
        const host = root && root.parentElement;
        ed.close();
        const line = host && host.querySelector(`[data-block="${CSS.escape(b.id)}"] > .blockline .row-toggle`);
        if (line) line.focus();
      }
    });
    return el;
  }

  return { addBox, paste, keys, tryRead, put };
}
