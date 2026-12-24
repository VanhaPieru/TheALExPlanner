// Block list primitives shared by the workout builder (WP8), the day editor (WP9) and the plan builder (WP10).
// Frozen after WP5. The editors themselves (which fields a step shows, adding blocks) belong to those WPs; this
// module gives them the same look and the same reordering:
//   dragHandle()      the ⠿ button (drag with the mouse, or focus it and use ArrowUp / ArrowDown)
//   makeSortable()    reordering of a list's direct children by their handles (pointer + keyboard)
//   blockSummary()    a one-line description of a block from its data (no engine: no km or names are computed)
//   blockName()       a block in a few words, for the "Add after" lists
//   blockRow()        a block row in the mock's style (set / main / repeat / changed / added / removed)
//   originBadge()     "changed today", "added today", "removed today", "own order"
//   nestDepth(), canNest()  the shared no-nesting guard (D-W36; added by the Phase 1 fix pack, approved by the review):
//                     every editor asks it before putting a block inside a repeat, and the API refuses the same trees

import { h } from "./dom.js";
import { t, enumLabel, fmtKm, fmtNumber, fmtDuration } from "../i18n.js";
import { sportUI, showsKm, measuresKm, isOwnKind, ownBlockText } from "../sports/index.js";

/** The limit of a sport that says none (D-W36): one repeat level, nothing nested in it. A sport's own is its
 *  vocabulary's max_repeat_depth. */
export const MAX_REPEAT_DEPTH = 1;

/**
 * How deep repeat groups nest once a block list is built: a repeat adds a level, and so does a set block (its reps
 * become a repeat group), so a set inside a repeat is two levels. Same rule as alex/ops.py nest_depth().
 */
export function nestDepth(blocks) {
  let d = 0;
  for (const b of blocks || []) {
    if (b.kind === "repeat") d = Math.max(d, 1 + nestDepth(b.blocks));
    else if (b.kind === "set") d = Math.max(d, 1);
  }
  return d;
}

/**
 * May `block` go into a list at `depth` (0 = the top level, 1 = inside a repeat)? False for a repeat or a set inside
 * a repeat where the limit is 1 (D-W36: Garmin's web editor can't edit nested repeats). `maxDepth` = the sport's limit.
 */
export function canNest(block, depth = 0, maxDepth = MAX_REPEAT_DEPTH) {
  return depth + nestDepth([block]) <= maxDepth;
}

/** The drag handle: a real button, so it is reachable with Tab and moves with the arrow keys. */
export function dragHandle(o = {}) {
  return h("button", {
    type: "button", class: "handle", "aria-label": t(o.labelKey || "common.drag_handle"),
    title: t("common.drag_handle_help"), disabled: !!o.disabled,
  }, "⠿");
}

/**
 * makeSortable(list, {itemSelector = ".sortable-item", handleSelector = ".handle", onMove(from, to), disabled()})
 * Reorders the direct children of `list` matching itemSelector. `onMove(from, to)` gets the old index and the new
 * index of the moved item (in the order after the move); the caller updates its data and re-renders. The DOM is
 * not changed by this function. Returns {destroy()}.
 */
export function makeSortable(list, o = {}) {
  const itemSel = o.itemSelector || ".sortable-item";
  const handleSel = o.handleSelector || ".handle";
  const items = () => [...list.children].filter((c) => c.matches(itemSel));
  let drag = null;

  const clearMarks = () => items().forEach((i) => i.classList.remove("drop-before", "drop-after", "dragging"));
  const targetIndex = (y) => {
    const its = items();
    for (let i = 0; i < its.length; i++) {
      const r = its[i].getBoundingClientRect();
      if (y < r.top + r.height / 2) return i;
    }
    return its.length;
  };
  const onDown = (ev) => {
    const handle = ev.target.closest(handleSel);
    if (!handle || ev.button !== 0 || (o.disabled && o.disabled())) return;
    const item = handle.closest(itemSel);
    if (!item || item.parentElement !== list) return;
    ev.preventDefault();
    drag = { item, from: items().indexOf(item), pointer: ev.pointerId, handle };
    handle.setPointerCapture(ev.pointerId);
    item.classList.add("dragging");
  };
  const onMoveEv = (ev) => {
    if (!drag || ev.pointerId !== drag.pointer) return;
    const its = items();
    its.forEach((i) => i.classList.remove("drop-before", "drop-after"));
    const at = targetIndex(ev.clientY);
    if (at < its.length) its[at].classList.add("drop-before");
    else if (its.length) its[its.length - 1].classList.add("drop-after");
  };
  const onUp = (ev) => {
    if (!drag || ev.pointerId !== drag.pointer) return;
    const at = targetIndex(ev.clientY);
    const from = drag.from;
    const to = at > from ? at - 1 : at;
    try { drag.handle.releasePointerCapture(ev.pointerId); } catch (e) { /* already released */ }
    drag = null;
    clearMarks();
    if (to !== from && o.onMove) o.onMove(from, to);
  };
  const onKey = (ev) => {
    if (ev.key !== "ArrowUp" && ev.key !== "ArrowDown") return;
    const handle = ev.target.closest(handleSel);
    if (!handle || (o.disabled && o.disabled())) return;
    const item = handle.closest(itemSel);
    if (!item || item.parentElement !== list) return;
    const its = items();
    const from = its.indexOf(item);
    const to = from + (ev.key === "ArrowUp" ? -1 : 1);
    if (to < 0 || to >= its.length) return;
    ev.preventDefault();
    ev.stopPropagation();
    if (o.onMove) o.onMove(from, to);
    // the caller re-rendered: give the focus back to the moved item's handle
    requestAnimationFrame(() => {
      const moved = items()[to];
      const hnd = moved && moved.querySelector(handleSel);
      if (hnd) hnd.focus();
    });
  };
  list.addEventListener("pointerdown", onDown);
  list.addEventListener("pointermove", onMoveEv);
  list.addEventListener("pointerup", onUp);
  list.addEventListener("pointercancel", () => { drag = null; clearMarks(); });
  list.addEventListener("keydown", onKey);
  return {
    destroy() {
      list.removeEventListener("pointerdown", onDown);
      list.removeEventListener("pointermove", onMoveEv);
      list.removeEventListener("pointerup", onUp);
      list.removeEventListener("keydown", onKey);
    },
  };
}

/**
 * makeTreeSortable(root, {scope, accept(id, roundId) -> bool, onMove(id, roundId, beforeId)}): one sortable for a
 * whole block list whose rows also go into and out of its repeats (a sport says which: blocks.dragInto). `roundId` is
 * null for the top list, `beforeId` null for its end; rows are found by data-block, removed ones are passed over.
 * `scope` outlives a redraw of `root` and is where the moved row's handle gets the focus back. The arrow keys on a
 * handle step through the lists: down onto a repeat goes into it, down from its last row leaves it.
 */
export function makeTreeSortable(root, o) {
  const listsSel = ".group-body";
  const rowsOf = (list) => [...list.children].filter((c) => c.matches(".sortable-item") && !c.classList.contains("removed"));
  const roundOf = (list) => (list === root ? null : list.parentElement.dataset.block);
  const bodyOf = (row) => row.querySelector(":scope > .group-body");
  const takes = (row, item) => row !== item && !!bodyOf(row) && o.accept(item.dataset.block, row.dataset.block);
  let drag = null;

  const clearMarks = () => root.parentElement.querySelectorAll(".drop-before, .drop-after, .drop-here, .dragging")
    .forEach((el) => el.classList.remove("drop-before", "drop-after", "drop-here", "dragging"));
  /** Where the pointer is: {list, before (a row, or null for the end)}. */
  const target = (y) => {
    const within = (el) => { const r = el.getBoundingClientRect(); return y >= r.top && y <= r.bottom; };
    const round = rowsOf(root).find((row) => takes(row, drag.item) && within(bodyOf(row)));
    const list = round ? bodyOf(round) : root;
    const before = rowsOf(list).find((row) => { const r = row.getBoundingClientRect(); return y < r.top + r.height / 2; });
    return { list, before: before || null };
  };
  /** Say the move, unless the row stays where it is. */
  const move = (item, list, before) => {
    const its = rowsOf(item.parentElement);
    const next = its[its.indexOf(item) + 1] || null;
    if (before === item || (list === item.parentElement && before === next)) return false;
    o.onMove(item.dataset.block, roundOf(list), before ? before.dataset.block : null);
    return true;
  };
  /** The list was drawn again (at once, or after a preview): the moved row's handle gets the focus back. */
  const refocus = (id, old, tries = 40) => {
    const hnd = o.scope.querySelector(`[data-block="${CSS.escape(id)}"] > .blockline > .handle`);
    if (hnd && hnd !== old) hnd.focus();
    else if (tries) setTimeout(() => refocus(id, old, tries - 1), 50);
  };

  root.addEventListener("pointerdown", (ev) => {
    const handle = ev.target.closest(".handle");
    if (!handle || ev.button !== 0) return;
    const item = handle.closest(".sortable-item");
    if (!item || !root.contains(item)) return;
    ev.preventDefault();
    drag = { item, pointer: ev.pointerId, handle };
    handle.setPointerCapture(ev.pointerId);
    item.classList.add("dragging");
  });
  root.addEventListener("pointermove", (ev) => {
    if (!drag || ev.pointerId !== drag.pointer) return;
    clearMarks();
    drag.item.classList.add("dragging");
    const { list, before } = target(ev.clientY);
    if (before) before.classList.add("drop-before");
    else if (rowsOf(list).length) rowsOf(list).pop().classList.add("drop-after");
    if (list !== root) list.classList.add("drop-here");
  });
  root.addEventListener("pointerup", (ev) => {
    if (!drag || ev.pointerId !== drag.pointer) return;
    const { item, handle } = drag;
    const { list, before } = target(ev.clientY);
    try { handle.releasePointerCapture(ev.pointerId); } catch (e) { /* already released */ }
    drag = null;
    clearMarks();
    move(item, list, before);
  });
  root.addEventListener("pointercancel", () => { drag = null; clearMarks(); });
  root.addEventListener("keydown", (ev) => {
    if (ev.key !== "ArrowUp" && ev.key !== "ArrowDown") return;
    const handle = ev.target.closest(".handle");
    const item = handle && handle.closest(".sortable-item");
    if (!item || !root.contains(item)) return;
    ev.preventDefault();
    ev.stopPropagation();
    const up = ev.key === "ArrowUp";
    const list = item.parentElement;
    const its = rowsOf(list);
    const i = its.indexOf(item);
    const other = its[up ? i - 1 : i + 1];
    let to = null;                                          // [list, before]
    if (other && takes(other, item)) to = [bodyOf(other), up ? null : rowsOf(bodyOf(other))[0] || null];
    else if (other) to = [list, up ? other : its[i + 2] || null];
    else if (list !== root) {
      const round = list.parentElement;
      const top = rowsOf(root);
      to = [root, up ? round : top[top.indexOf(round) + 1] || null];
    }
    if (to && move(item, to[0], to[1])) refocus(item.dataset.block, handle);
  });
}

/** The data half of a tree move: the row `id` of `blocks` goes into `roundId` (null = the top), before `beforeId`
 *  (null = at the end). Returns {block, round} or null when it isn't there. */
export function moveInTree(blocks, id, roundId, beforeId) {
  const lists = [blocks, ...blocks.filter((b) => b.kind === "repeat").map((b) => (b.blocks = b.blocks || []))];
  const from = lists.find((l) => l.some((b) => b.id === id));
  const round = roundId ? blocks.find((b) => b.id === roundId) : null;
  if (!from || (roundId && !round)) return null;
  const [block] = from.splice(from.findIndex((b) => b.id === id), 1);
  const to = round ? (round.blocks = round.blocks || []) : blocks;
  const at = beforeId ? to.findIndex((b) => b.id === beforeId) : -1;
  to.splice(at >= 0 ? at : to.length, 0, block);
  return { block, round };
}

/** Move an array item (helper for onMove): returns a new array. */
export function moveItem(arr, from, to) {
  const out = arr.slice();
  const [x] = out.splice(from, 1);
  out.splice(to, 0, x);
  return out;
}

/** "changed today" / "added today" / "removed today" / "own order" (DayBlock.origin), nothing for "library". */
export function originBadge(origin) {
  if (!origin || origin === "library") return null;
  return h("span", { class: ["tag", `origin-${origin}`] }, t(`day_editor.origin.${origin}`));
}

function paramsText(p) {
  if (!p) return "";
  const parts = [];
  const len = p.length !== null && p.length !== undefined ? `${fmtNumber(p.length, 2)} ${enumLabel("unit", p.unit || "")}`.trim() : null;
  if (p.reps && len) parts.push(`${p.reps} × ${len}`);
  else if (p.reps) parts.push(`${p.reps} ×`);
  else if (len) parts.push(len);
  if (p.sets && p.sets > 1) parts.unshift(t("params.sets_text", { sets: p.sets }));
  if (p.recovery_pct !== null && p.recovery_pct !== undefined) parts.push(t("params.recovery_text", { pct: fmtNumber(p.recovery_pct) }));
  return parts.join(" · ");
}

/**
 * One line describing a block from its data. ctx: {targetName(key) -> name, setName(id) -> name,
 * setDefaults(id) -> Params (set-picker.js patternDefaults, for the unit of a length), typeDefaultZone: zone key the
 * type uses for steps without a target, km: the block's km that day (optional), sport: the workout's sport, and where
 * the block is, for a sport with its own words (web/sports/index.js `at`): item, parent, depth}.
 */
export function blockSummary(block, ctx = {}) {
  const ui = sportUI(ctx.sport);
  const own = ui.blocks.text(block, ctx);
  if (own) return own;
  const zone = (key) => (ctx.targetName ? ctx.targetName(key) : key) || key;
  if (block.kind === "set") {
    const name = ctx.setName ? ctx.setName(block.set) : block.set;
    // a length without its own unit is in the set's default unit (ctx.setDefaults: set id -> patternDefaults)
    const defaults = ctx.setDefaults ? ctx.setDefaults(block.set) || {} : {};
    const p = paramsText(block.params && !block.params.unit && defaults.unit ? { ...block.params, unit: defaults.unit } : block.params);
    return [name, p, block.main ? t("workouts.builder.main_flag") : null].filter(Boolean).join(" · ");
  }
  if (block.kind === "repeat") {
    return block.skip_last ? t("workouts.block.repeat_skip", { reps: block.reps ?? "?" }) : t("workouts.block.repeat", { reps: block.reps ?? "?" });
  }
  if (isOwnKind(block.kind)) return ownBlockText(block);
  let ends = enumLabel("ends", block.ends);
  if (block.ends === "Distance" && block.km !== null && block.km !== undefined) ends = fmtKm(block.km, 2);
  else if (block.ends === "Time" && block.time) ends = block.time;
  else if (block.ends === "Lap button" && measuresKm(ui.info)) ends = t("workouts.block.lap", { km: fmtKm(block.lap_km, 2) || "—" });
  else if (block.ends === "Fill") ends = rowAmount(ctx) ? t("workouts.block.fill_km", { km: rowAmount(ctx) }) : t("workouts.block.fill", { share: fmtNumber(block.share ?? 1, 2) });
  let target;
  if (block.target === "none") target = t("enum.target_ref.none");
  else if (block.target === null || block.target === undefined) {
    const dz = (ui.info.steps_without_zone || []).includes(block.type) ? null : ctx.typeDefaultZone;
    target = t("workouts.builder.target_default", { zone: dz ? zone(dz) : t("zones.value.none") });
  }
  else target = zone(block.target);
  if (block.progress_to) target = t("workouts.block.progress", { from: target, to: zone(block.progress_to) });
  const note = block.note ? t("workouts.block.note", { note: block.note }) : null;
  return [enumLabel("step_type", block.type), ends, target, note].filter(Boolean).join(" · ");
}

/** What a row's block comes to that day, as text: its km, or its time where the session is sized by time (`ctx.timed`,
 *  `ctx.sec`); "" when the row has none. */
export function rowAmount(ctx) {
  if (ctx.timed && ctx.sec) return fmtDuration(ctx.sec);
  return ctx.km !== undefined && ctx.km !== null && showsKm(ctx.sport, ctx.km) ? fmtKm(ctx.km) : "";
}

/** A block in a few words, for a list of places ("Add after"): a set's name, a step's type, a repeat's text. `name` = the
 *  engine's name of a set or of a sport's own block that day, when there is one. */
export function blockName(b, ctx = {}, name = null) {
  const own = sportUI(ctx.sport).blocks.text(b, ctx);
  if (own) return own;
  if (b.kind === "set") return name || (ctx.setName ? ctx.setName(b.set) : b.set);
  if (b.kind === "repeat") return t("workouts.block.repeat", { reps: b.reps ?? "?" });
  return isOwnKind(b.kind) ? name || ownBlockText(b) : enumLabel("step_type", b.type);
}

/** Show a block's line again in `node` (a row's .summary): the sport's own row, else the text. */
export function showSummary(node, block, ctx = {}) {
  node.replaceChildren(sportUI(ctx.sport).blocks.row(block, ctx) || blockSummary(block, ctx));
}

/**
 * blockRow({block, origin, name (resolved set name), km (that day), ctx (see blockSummary), handle (true = show
 * the drag handle), actions (nodes at the end), children (nodes inside a repeat), extra (node under the line),
 * open + onToggle (a row that reads as its text and opens on a click: the text is then a button)})
 * -> <div class="block sortable-item ..." data-block=id data-field="blocks.<id>">.
 */
/** A row's text: a set's resolved name, and the text of a sport's own block when its file has no words for it, are the
 *  engine's (`name`). */
const rowText = (b, ctx, name) => (name && (b.kind === "set" || (isOwnKind(b.kind) && !sportUI(ctx.sport).blocks.text(b, ctx)))
  ? [name, b.main ? t("workouts.builder.main_flag") : null].filter(Boolean).join(" · ")
  : blockSummary(b, ctx));

/** The size at the end of a row, or null. */
const amountNode = (b, ctx) => (b.kind !== "repeat" && rowAmount(ctx) ? h("span", { class: "km muted small" }, rowAmount(ctx)) : null);

/** A row's line again after another preview, its fields left as they are (a sport's own row draws itself, again where
 *  it says something of the preview). */
export function updateRow(node, b, ctx, name = null) {
  const line = node.querySelector(":scope > .blockline");
  const ui = sportUI(ctx.sport);
  const own = ui.blocks.row(b, ctx);
  if (own) {
    if (ui.blocks.liveRows) line.querySelector(":scope > .summary").replaceChildren(own);
    return;
  }
  const summary = line.querySelector(":scope > .summary");
  if (summary) summary.textContent = rowText(b, ctx, name);
  const old = line.querySelector(":scope > .km");
  const next = amountNode(b, ctx);
  if (old && next) old.textContent = next.textContent;
  else if (old) old.remove();
  else if (next) line.insertBefore(next, line.querySelector(":scope > .tag:not(.kind), :scope > .actions"));
}

export function blockRow(o) {
  const b = o.block;
  const ctx = { ...(o.ctx || {}), km: o.km, sec: o.sec };
  const ui = sportUI(ctx.sport);
  const own = ui.blocks.row(b, ctx);                                       // a sport's own row has no kind tag
  const summary = own || rowText(b, ctx, o.name);
  const kindText = b.kind === "step" ? t(ui.words.stepKind) : b.kind === "repeat" ? t(ui.words.repeatKind) : enumLabel("block_kind", b.kind);
  const cls = ["block", "sortable-item",
    b.kind === "set" && "set", b.kind === "set" && b.main && "main", b.kind === "repeat" && "group",
    o.origin && o.origin !== "library" && o.origin];
  return h("div", { class: cls, dataset: { block: b.id, field: `${o.pathPrefix ?? "blocks."}${b.id}` } },
    h("div", { class: "blockline" },
      o.handle ? dragHandle({ disabled: o.disabled }) : null,
      own ? null : h("span", { class: "kind tag" }, kindText),
      o.open === undefined ? h("span", { class: "summary" }, summary)
        : h("button", { type: "button", class: "summary row-toggle", "aria-expanded": String(!!o.open), onclick: o.onToggle }, summary),
      amountNode(b, ctx),
      originBadge(o.origin),
      o.actions ? h("span", { class: "actions" }, o.actions) : null),
    o.extra || null,
    b.kind === "repeat" ? h("div", { class: "group-body" }, o.children || []) : null,
    h("div", { class: "field-issues" }));
}
