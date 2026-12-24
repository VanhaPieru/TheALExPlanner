// The library sidebar list (workouts, sets, plans) with search, colour chips and drag handles. Frozen after WP5.
//
// libraryList({items: [{id, name, color, tag, badge, sub, wrap (long tags move down)}], search = true, searchKey, handles (drag handles: items
// become draggable), dragKind ("workout" | "plan" | "set"), selected, onSelect(id), emptyKey, titleKey})
// -> {el, setItems(items), select(id), focusSearch()}.
//
// Dragging: each draggable item is <li class="lib-item" draggable="true" data-drag-kind data-drag-id>. A native drag
// carries "application/x-alex-item" = JSON {kind, id} (and the name as text/plain). The calendar (WP9) can use those
// attributes directly, or wrap the list with FullCalendar.Draggable({itemSelector: ".lib-item[draggable]"}).

import { h, render } from "./dom.js";
import { t } from "../i18n.js";
import { swatch } from "./chips.js";

export const DRAG_MIME = "application/x-alex-item";

const fold = (s) => String(s || "").normalize("NFD").replace(/[̀-ͯ]/g, "").toLowerCase();

export function libraryList(o = {}) {
  let items = o.items || [];
  let selected = o.selected ?? null;
  let needle = "";
  const ul = h("ul", { class: "list library-list", "aria-label": o.titleKey ? t(o.titleKey) : null });
  const search = o.search === false ? null : h("input", {
    type: "search", class: "library-search", placeholder: t(o.searchKey || "common.search"),
    "aria-label": t(o.searchKey || "common.search"),
    oninput: (ev) => { needle = fold(ev.target.value.trim()); draw(); },
  });
  const empty = h("p", { class: "small muted", hidden: true }, t(o.emptyKey || "common.nothing_found"));

  const draw = () => {
    const shown = items.filter((i) => !needle || fold(i.name).includes(needle) || fold(i.tag).includes(needle));
    empty.hidden = shown.length > 0;
    render(ul, shown.map((i) => {
      const btn = h("button", {
        type: "button", class: "item-name", "aria-current": i.id === selected ? "true" : null,
        onclick: () => { selected = i.id; draw(); if (o.onSelect) o.onSelect(i.id); },
      }, i.name, i.sub ? h("span", { class: "small muted sub" }, i.sub) : null);
      const li = h("li", {
        class: ["lib-item", i.id === selected && "sel"], dataset: { id: i.id, dragKind: o.dragKind || "item", dragId: i.id, ...(i.wrap ? { wrap: "" } : {}) },
        draggable: o.handles ? "true" : null,
      },
      o.handles ? h("span", { class: "handle", "aria-hidden": "true", title: t("common.drag_to_calendar") }, "⠿") : null,
      i.color ? swatch(i.color) : null,
      btn,
      i.badge ? h("span", { class: "tag" }, i.badge) : null,
      i.tag ? h("span", { class: "tag" }, i.tag) : null);
      if (o.handles) {
        li.addEventListener("dragstart", (ev) => {
          ev.dataTransfer.setData(DRAG_MIME, JSON.stringify({ kind: o.dragKind || "item", id: i.id }));
          ev.dataTransfer.setData("text/plain", i.name);
          ev.dataTransfer.effectAllowed = "copyMove";
        });
      }
      return li;
    }));
  };

  // Arrow keys move between items (the list is one Tab stop away from the search box).
  ul.addEventListener("keydown", (ev) => {
    if (ev.key !== "ArrowDown" && ev.key !== "ArrowUp") return;
    const btns = [...ul.querySelectorAll(".item-name")];
    const i = btns.indexOf(document.activeElement);
    if (i < 0) return;
    ev.preventDefault();
    const next = btns[Math.max(0, Math.min(btns.length - 1, i + (ev.key === "ArrowDown" ? 1 : -1)))];
    next.focus();
  });
  if (search) {
    search.addEventListener("keydown", (ev) => {
      if (ev.key === "ArrowDown") { const b = ul.querySelector(".item-name"); if (b) { ev.preventDefault(); b.focus(); } }
    });
  }

  draw();
  return {
    el: h("div", { class: "library" }, search, ul, empty),
    setItems(list) { items = list || []; draw(); },
    select(id) { selected = id; draw(); },
    focusSearch() { if (search) search.focus(); },
  };
}
