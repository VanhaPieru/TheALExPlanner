// Share as a file (WP14, D-W201, D-W205): the dialog behind "Share…" on the open workout, set and plan and Settings →
// "Share several…". It asks the server for the bundle (POST /api/exchange/export, a read), lists what the file holds
// (the chosen items, then what they need, marked "added"), takes a file name and downloads the file in the browser.

import { h, render, debounce } from "../components/dom.js";
import { t } from "../i18n.js";
import * as api from "../api.js";
import { state } from "../state.js";
import { openDialog, toast } from "../components/dialog.js";
import { checkbox } from "../components/inputs.js";
import { KIND_ORDER } from "./share-import.js";

const EXPORT = "/api/exchange/export";
const SUFFIX = ".alex.json";
const BUNDLE_KEY = { plan: "plans", workout: "workouts", set: "sets", type: "types", zone: "zones" };

/** POST the export request; resolves {data, filename} (the server's Content-Disposition name), throws an ApiError. */
async function exportFile(body) {
  let res;
  try {
    res = await fetch(EXPORT, { method: "POST", headers: { "Content-Type": "application/json", Accept: "application/json" }, body: JSON.stringify(body), cache: "no-store" });
  } catch (e) {
    throw new api.ApiError(0, { error: "network" }, EXPORT);
  }
  let data = null;
  try { data = await res.json(); } catch (e) { data = null; }
  if (!res.ok) throw new api.ApiError(res.status, data && typeof data === "object" ? data : { error: res.statusText }, EXPORT);
  const m = /filename="([^"]+)"/.exec(res.headers.get("Content-Disposition") || "");
  return { data, filename: m ? m[1] : `share${SUFFIX}` };
}

/** A file name the user typed, made safe: no folder parts, no extension doubled, never empty. */
export function cleanFileName(text) {
  let s = String(text || "").replace(/[\\/:*?"<>|\x00-\x1f]/g, "_").trim();
  s = s.replace(/(\.alex)?\.json$/i, "").replace(/^\.+/, "").trim();
  return `${s || "share"}${SUFFIX}`;
}

const stem = (filename) => filename.replace(/\.alex\.json$/i, "").replace(/\.json$/i, "");

/** The browser saves `data` as `filename` (a Blob behind a link). */
export function downloadJson(data, filename) {
  const blob = new Blob([`${JSON.stringify(data, null, 2)}\n`], { type: "application/json" });
  const url = URL.createObjectURL(blob);
  const a = h("a", { href: url, download: filename, hidden: true });
  document.body.appendChild(a);
  a.click();
  a.remove();
  setTimeout(() => URL.revokeObjectURL(url), 2000);
}

/**
 * openShareDialog({plans: [ids], workouts: [ids], sets: [ids]}) shares exactly those (and what they need);
 * openShareDialog({pick: true}) adds checkboxes over the whole library (Settings → Share several…).
 */
export function openShareDialog(o = {}) {
  const pick = !!o.pick;
  const chosen = { plan: new Set(o.plans || []), workout: new Set(o.workouts || []), set: new Set(o.sets || []) };
  let showArchived = false;
  let current = null;                 // {data, filename} of the last answer
  let nameTouched = false;
  let seq = 0;
  let loading = false;

  const contents = h("div", { class: "share-contents", dataset: { role: "contents" } });
  const msg = h("div", { role: "alert" });
  const nameIn = h("input", { type: "text", value: "", spellcheck: "false", autocomplete: "off", dataset: { role: "file-name" }, "aria-label": t("share.file_name"),
    oninput: () => { nameTouched = true; } });
  const downloadBtn = h("button", { type: "button", class: "btn primary", disabled: true, dataset: { action: "download" }, onclick: () => download() }, t("share.download"));
  const cancelBtn = h("button", { type: "button", class: "btn", dataset: { action: "cancel" }, onclick: () => dlg.close(null) }, t("common.cancel"));

  const request = () => ({
    plans: [...chosen.plan], workouts: [...chosen.workout], sets: [...chosen.set], include_dependencies: true,
  });
  const nothing = () => !chosen.plan.size && !chosen.workout.size && !chosen.set.size;

  const refresh = async () => {
    const mine = ++seq;
    if (nothing()) {
      current = null; loading = false;
      render(contents, h("p", { class: "muted", dataset: { role: "nothing-chosen" } }, t("share.nothing_chosen")));
      render(msg);
      downloadBtn.disabled = true;
      return;
    }
    loading = true;
    downloadBtn.disabled = true;
    try {
      const r = await exportFile(request());
      if (mine !== seq) return;
      current = r;
      if (!nameTouched) nameIn.value = stem(r.filename);
      render(msg);
      drawContents();
      downloadBtn.disabled = false;
    } catch (e) {
      if (mine !== seq) return;
      current = null;
      render(msg, h("p", { class: "callout danger" }, e.kind === "network" ? t("errors.network") : (e.error || t("errors.unknown"))));
      render(contents);
    } finally {
      if (mine === seq) loading = false;
    }
  };
  const refreshSoon = debounce(refresh, 120);

  const itemName = (kind, x) => x.name || x.key || x.id;
  const itemId = (kind, x) => (kind === "zone" || kind === "type" ? x.key : x.id);
  function drawContents() {
    const data = current.data;
    const sections = KIND_ORDER.map((kind) => {
      const items = data[BUNDLE_KEY[kind]] || [];
      if (!items.length) return null;
      const mine = chosen[kind];
      const asked = items.filter((x) => mine && mine.has(itemId(kind, x)));
      const needed = items.filter((x) => !(mine && mine.has(itemId(kind, x))));
      const li = (x, dep) => h("li", { dataset: { kind, id: itemId(kind, x), dep: dep ? "1" : "0" } }, itemName(kind, x),
        dep ? [" ", h("span", { class: "tag", title: t("share.dependency_help") }, t("share.dependency"))] : null);
      const list = h("ul", { class: "share-list" }, asked.map((x) => li(x, false)), needed.map((x) => li(x, true)));
      const title = h("span", null, t(`share.kinds.${kind}`), " ", h("span", { class: "muted small" }, `(${items.length})`));
      // zones and workout types are only ever "added": a closed list keeps the dialog short
      return kind === "zone" || kind === "type"
        ? h("details", { class: "share-group", dataset: { kind } }, h("summary", null, title), list)
        : h("div", { class: "share-kind", dataset: { kind } }, h("h4", null, title), list);
    });
    render(contents, sections);
  }

  const download = () => {
    if (!current) return;
    const name = cleanFileName(nameIn.value);
    // a name the user typed is also the file's title (shown in the import preview), unless they kept the suggestion
    const data = nameTouched && nameIn.value.trim() ? { ...current.data, name: stem(name) } : current.data;
    downloadJson(data, name);
    toast(t("share.downloaded", { name }), { kind: "ok" });
    dlg.close(name);
  };

  // ------------------------------------------------------------------ the checkboxes ("Share several…")
  const chooser = () => {
    const ws = state.ws || {};
    const box = h("div", { class: "share-choose", dataset: { role: "choose" } });
    const byName = (a, b) => String(a.name).localeCompare(String(b.name));
    const draw = () => {
      const plans = (ws.plans || []).filter((p) => showArchived || !p.archived).slice().sort(byName);
      const section = (kind, list) => h("div", { class: "share-kind", dataset: { kind } },
        h("h4", null, t(`share.kinds.${kind}`), " ", h("span", { class: "muted small" }, `(${list.length})`)),
        list.length ? h("ul", { class: "share-checks" }, list.map((x) => {
          const cb = checkbox({ label: x.name, checked: chosen[kind].has(x.id), onChange: (v) => { if (v) chosen[kind].add(x.id); else chosen[kind].delete(x.id); refreshSoon(); } });
          cb.input.dataset.kind = kind;
          cb.input.dataset.id = x.id;
          return h("li", null, cb.el);
        })) : h("p", { class: "small muted" }, t("share.none_available")));
      const archived = checkbox({ labelKey: "share.show_archived", checked: showArchived, onChange: (v) => { showArchived = v; draw(); } });
      render(box, h("h3", null, t("share.choose")), section("plan", plans), archived.el,
        section("workout", (ws.workouts || []).slice().sort(byName)), section("set", (ws.sets || []).slice().sort(byName)));
    };
    draw();
    return box;
  };

  const fileRow = h("label", { class: "field share-filename" }, h("span", null, t("share.file_name")),
    h("span", { class: "with-suffix" }, nameIn, h("span", { class: "suffix" }, SUFFIX)));
  const right = h("div", { class: "share-right" }, h("h3", null, t("share.in_file")), msg, contents, fileRow);
  const body = h("div", { class: ["share-export", pick && "pick"], dataset: { role: "share-export" } },
    h("p", { class: "small muted" }, t("share.intro")),
    pick ? h("div", { class: "share-cols" }, chooser(), right) : right);

  const dlg = openDialog({
    titleKey: pick ? "share.title_several" : "share.title", wide: pick, body, actions: [],
    onOpen: (d) => { d.querySelector("footer").append(cancelBtn, downloadBtn); },
  });
  refresh();
  return dlg;
}
