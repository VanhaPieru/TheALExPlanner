// QoL-23 athletes (docs/user-guide.md#athletes-and-a-second-pc, D-W246): the header switcher [● Jamie ▾] with
// its menu, and the dialogs Add athlete…, Rename…, Manage athletes… (Open, Rename, Locate folder…, Garmin password…,
// Remove from the list…), plus the Garmin password prompt of a locked login (architecture.md#athletes-and-logins) and
// the login wording helpers used by Sync, the welcome steps and the status strip.
//
// The switch is POST /api/athletes/{id}/open, sent like any write (this window's etag in If-Match, api.js). The app's
// leave guard runs first (the plan builder's "Unsaved changes", D-W194); while a Garmin operation runs the other
// athletes are greyed. After the switch the page goes to #/calendar (or the welcome steps for a new empty athlete) and
// loads again from scratch, so no view keeps the other athlete's data; a toast says whose plan is open (sessionStorage).
// Nothing here writes a data folder: the server keeps the list in this PC's config.json.

import { h, render } from "../components/dom.js";
import { t } from "../i18n.js";
import * as api from "../api.js";
import { state, emit } from "../state.js";
import { openDialog, confirmDialog, toast } from "../components/dialog.js";

const SWITCHED = "alex.folder_switched";          // sessionStorage: the toast after the reload that follows a switch
export const COLORS = ["blue", "green", "orange", "purple", "red", "teal", "pink", "grey"];

const errText = (e) => [e.error, ...(e.issues || []).map((i) => i.message).filter((m) => m && m !== e.error)]
  .filter(Boolean).join(" · ") || t("errors.unknown");

// --------------------------------------------------------------------------- who is open
/** The open athlete ({id, name, color}) from GET /api/setup, or null (a folder that is no athlete's: Garmin is off). */
export function currentAthlete() {
  return (state.setup && state.setup.athlete) || null;
}

/** The welcome steps' progress key: one per athlete (architecture.md#athletes-and-logins), so a new athlete gets its
 * own welcome. */
export function welcomeKey() {
  const a = currentAthlete();
  return a ? `alex.welcome.${a.id}` : "alex.welcome";
}

export function dot(color, extra) {
  return h("span", { class: ["athlete-dot", extra], dataset: { color: COLORS.includes(color) ? color : "blue" }, "aria-hidden": "true" });
}

/** The message to show once after the reload that follows a switch (app.js), or null. */
export function takeSwitchedMessage() {
  try {
    const raw = sessionStorage.getItem(SWITCHED);
    if (raw === null) return null;
    sessionStorage.removeItem(SWITCHED);
    let v;
    try { v = JSON.parse(raw); } catch (e) { v = { name: raw }; }
    return t(v && v.other ? "athletes.switched_elsewhere" : "athletes.switched", { name: (v && v.name) || "" });
  } catch (e) {
    return null;            // storage blocked: the toast is only a convenience
  }
}

function rememberSwitch(name, other) {
  try { sessionStorage.setItem(SWITCHED, JSON.stringify({ name, other: !!other })); } catch (e) { /* no toast then */ }
}

/** Another window switched athletes (GET /api/lock's athlete_id changed, architecture.md#athletes-and-logins): reload
 * on the calendar. */
export function reloadForOtherWindow(name) {
  rememberSwitch(name || "", true);
  location.hash = "#/calendar";
  location.reload();
}

// --------------------------------------------------------------------------- Garmin login wording (architecture.md)
/** "saved (sam_t)", "saved, locked", "not logged in", "off" for GET /api/garmin/status. */
export function loginText(st) {
  if (!st) return "";
  const login = st.login || (st.tokens_present ? "saved" : "none");
  if (login === "saved") return st.account ? t("athletes.status.saved_account", { account: st.account }) : t("athletes.status.saved");
  if (login === "locked") return t("athletes.status.locked");
  if (login === "off") return t("athletes.status.off");
  return t("athletes.status.none");
}

export function loginOk(st) {
  return !!st && (st.login === "saved" || st.login === "locked" || (!st.login && st.tokens_present));
}

// --------------------------------------------------------------------------- the switch (architecture.md)
let leaveGuard = async () => true;
/** app.js hands in its leave guard (the open view's beforeLeave), run before a switch. */
export function setLeaveGuard(fn) { leaveGuard = fn; }

async function garminBusy() {
  try { return !!(await api.get("/api/garmin/progress")).active; } catch (e) { e.handled = true; return false; }
}

export async function switchTo(a, { welcome = false } = {}) {
  if (!(await leaveGuard())) return false;
  if (await garminBusy()) { toast(t("athletes.garmin_busy"), { kind: "warn" }); return false; }
  try {
    await api.post(`/api/athletes/${encodeURIComponent(a.id)}/open`, {}, { expectIssues: true });
  } catch (e) {
    if (e.kind === "stale" || e.kind === "changed_on_disk") throw e;             // the shell's "changed elsewhere"
    e.handled = true;
    const d = e.detail || {};
    const msg = d.athlete === "folder_missing" ? t("athletes.folder_missing", { name: a.name, path: d.path || a.data_folder || "" })
      : d.garmin === "busy" ? t("athletes.garmin_busy") : t("athletes.not_switched", { message: errText(e) });
    toast(msg, { kind: "error" });
    return false;
  }
  rememberSwitch(a.name, false);
  location.hash = welcome ? "#/welcome?step=1" : "#/calendar";
  location.reload();
  return true;
}

// --------------------------------------------------------------------------- the header switcher
export function mountAthleteMenu(box) {
  let open = false;
  let rows = null;
  let busy = false;
  const btn = h("button", { type: "button", class: "athlete-switch", "aria-haspopup": "menu", "aria-expanded": "false", dataset: { role: "athlete-switch" } });
  const pop = h("div", { class: "athlete-pop", role: "menu", hidden: true, dataset: { role: "athlete-menu" } });
  render(box, btn, pop);

  function drawButton() {
    const a = currentAthlete();
    const name = a ? a.name : t("athletes.none");
    btn.title = a ? t("athletes.button_help", { name: a.name }) : t("athletes.none_help");
    render(btn, dot(a && a.color), h("span", { class: "athlete-name", dataset: { role: "athlete-name" } }, name), h("span", { class: "athlete-caret", "aria-hidden": "true" }, "▾"));
    btn.setAttribute("aria-label", btn.title);
  }

  function note(r) {
    if (!r.exists) return t("athletes.note.missing");
    if (!r.current && r.lock && r.lock.state === "held") return t("athletes.note.open_on", { host: r.lock.host || "?" });
    if (r.garmin && r.garmin.login === "none") return t("athletes.note.no_login");
    return null;
  }

  function item(label, onclick, o = {}) {
    return h("button", { type: "button", role: "menuitem", class: ["athlete-item", o.cls], disabled: !!o.disabled, dataset: o.dataset || {}, title: o.title || null,
      onclick: () => { close(); onclick(); } }, label);
  }

  function drawMenu() {
    const a = currentAthlete();
    const list = rows ? rows.athletes : [];
    render(pop,
      rows === null ? h("p", { class: "small muted athlete-loading" }, t("common.loading")) : null,
      list.map((r) => h("button", {
        type: "button", role: "menuitemradio", "aria-checked": r.current ? "true" : "false", class: ["athlete-row", r.current && "current"],
        disabled: !r.current && (busy || !r.exists), title: busy && !r.current ? t("athletes.garmin_busy") : r.name, dataset: { athlete: r.id },
        onclick: () => { close(); if (!r.current) switchTo(r).catch(() => {}); },
      }, h("span", { class: "athlete-check", "aria-hidden": "true" }, r.current ? "✓" : ""), dot(r.color),
      h("span", { class: "athlete-row-text" }, h("span", { class: "athlete-row-name" }, r.name),
        busy && !r.current ? h("span", { class: "small muted" }, t("athletes.garmin_busy_short"))
          : note(r) ? h("span", { class: "small muted", dataset: { role: "athlete-note" } }, note(r)) : null))),
      h("hr"),
      item(t("athletes.menu.add"), () => openAddDialog(), { dataset: { action: "add-athlete" } }),
      a ? item(t("athletes.menu.rename", { name: a.name }), () => openRenameDialog(a), { dataset: { action: "rename-athlete" } }) : null,
      item(t("athletes.menu.manage"), () => openManageDialog(), { dataset: { action: "manage-athletes" } }));
  }

  async function refresh() {
    try { rows = await api.get("/api/athletes"); } catch (e) { e.handled = true; rows = { athletes: [] }; }
    busy = await garminBusy();
    if (open) drawMenu();
  }

  function onDoc(ev) { if (open && !box.contains(ev.target)) close(); }
  function onKey(ev) { if (open && ev.key === "Escape") { close(); btn.focus(); } }
  function close() {
    open = false;
    pop.hidden = true;
    btn.setAttribute("aria-expanded", "false");
  }
  btn.addEventListener("click", () => {
    if (open) { close(); return; }
    open = true;
    pop.hidden = false;
    btn.setAttribute("aria-expanded", "true");
    drawMenu();
    refresh().then(() => { const f = pop.querySelector("button:not([disabled])"); if (f && open) f.focus(); });
  });
  document.addEventListener("click", onDoc, true);
  document.addEventListener("keydown", onKey);
  drawButton();
  return { draw: drawButton, close };
}

// --------------------------------------------------------------------------- Add athlete…
/** A new folder next to the open one ("…\Documents\ALEX Planner data - Jamie"), or "" when there is none. */
function suggestNew(name) {
  const cur = String((state.setup && state.setup.data_folder) || "").replace(/[\\/]+$/, "");
  const sep = cur.includes("\\") ? "\\" : "/";
  const i = cur.lastIndexOf(sep);
  return i > 0 ? cur.slice(0, i + 1) + t("athletes.add.folder_name", { name: name || t("athletes.add.folder_someone") }) : "";
}

function colorPicker(value) {
  let chosen = value || "blue";
  const name = `athlete-color-${Math.random().toString(36).slice(2, 7)}`;
  const el = h("div", { class: "athlete-colors", role: "radiogroup", "aria-label": t("athletes.add.color") },
    COLORS.map((c) => h("label", { class: "athlete-color", title: t(`athletes.color.${c}`) },
      h("input", { type: "radio", name, value: c, checked: c === chosen, onchange: () => { chosen = c; } }),
      dot(c), h("span", { class: "sr-only" }, t(`athletes.color.${c}`)))));
  return { el, get: () => chosen };
}

/** The colour a new athlete starts with: the first one no athlete on this PC uses now (Fix pack 1), read fresh from the
 *  server (the setup status is loaded once, so it is stale after an add or a remove). */
async function firstFreeColor() {
  let list;
  try { list = (await api.get("/api/athletes")).athletes || []; } catch (e) { e.handled = true; list = (state.setup && state.setup.athletes) || []; }
  const used = new Set(list.map((x) => x.color));
  return COLORS.find((c) => !used.has(c)) || COLORS[list.length % COLORS.length];
}

export async function openAddDialog() {
  const startColor = await firstFreeColor();
  const name = h("input", { type: "text", maxlength: "40", autocomplete: "off", dataset: { role: "athlete-name-input" } });
  const path = h("input", { type: "text", spellcheck: "false", autocomplete: "off", dataset: { role: "athlete-path" } });
  const modeName = `athlete-mode-${Math.random().toString(36).slice(2, 7)}`;
  const mkNew = h("input", { type: "radio", name: modeName, value: "new", checked: true, dataset: { role: "mode-new" } });
  const mkOld = h("input", { type: "radio", name: modeName, value: "existing", dataset: { role: "mode-existing" } });
  const openNow = h("input", { type: "checkbox", checked: true, dataset: { role: "open-now" } });
  const colors = colorPicker(startColor);
  const msg = h("div", { role: "status" });
  let touched = false;
  let busy = false;
  const fill = () => { if (!touched && mkNew.checked) path.value = suggestNew(name.value.trim()); };
  name.addEventListener("input", fill);
  path.addEventListener("input", () => { touched = true; });
  mkNew.addEventListener("change", () => { touched = false; fill(); help.textContent = t("athletes.add.new_help"); });
  mkOld.addEventListener("change", () => { if (!touched) path.value = ""; help.textContent = t("athletes.add.existing_help"); path.focus(); });
  const help = h("p", { class: "small muted" }, t("athletes.add.new_help"));
  fill();

  async function submit() {
    if (busy) return;
    busy = true;
    render(msg);
    const n = name.value.trim();
    const body = { name: n, path: path.value.trim(), new_folder: mkNew.checked, color: colors.get(),
      workspace_name: mkNew.checked ? t("athletes.add.workspace_name", { name: n }) : null };
    let row;
    try {
      row = await api.post("/api/athletes", body, { expectIssues: true });
    } catch (e) {
      busy = false;
      e.handled = true;
      render(msg, h("p", { class: "callout danger" }, errText(e)));
      return;
    }
    dlg.close(true);
    if (openNow.checked) {
      if (!(await switchTo(row, { welcome: body.new_folder }))) toast(t("athletes.add.added", { name: row.name }), { kind: "ok" });
    } else toast(t("athletes.add.added", { name: row.name }), { kind: "ok" });
  }
  const dlg = openDialog({
    titleKey: "athletes.add.title", wide: true,
    body: h("form", { class: "athlete-form", onsubmit: (ev) => { ev.preventDefault(); submit(); } },
      h("label", { class: "field" }, h("span", null, t("athletes.add.name")), name),
      h("fieldset", { class: "athlete-where" }, h("legend", null, t("athletes.add.where")),
        h("label", { class: "check" }, mkNew, " ", t("athletes.add.new")),
        h("label", { class: "check" }, mkOld, " ", t("athletes.add.existing"))),
      h("label", { class: "field folder-path" }, h("span", null, t("athletes.add.path")), path),
      help,
      h("div", { class: "field" }, h("span", null, t("athletes.add.color")), colors.el),
      h("label", { class: "check" }, openNow, " ", t("athletes.add.open_now")),
      h("p", { class: "small muted" }, t("athletes.add.share_hint")),
      msg, h("button", { type: "submit", hidden: true })),
    actions: [{ labelKey: "common.cancel", value: null }],
    onOpen: (d) => {
      d.querySelector("footer").append(h("button", { type: "button", class: "btn primary", dataset: { action: "add-this" }, onclick: () => submit() }, t("athletes.add.submit")));
      name.focus();
    },
  });
  return dlg;
}

// --------------------------------------------------------------------------- Rename…
export function openRenameDialog(a, after) {
  const input = h("input", { type: "text", maxlength: "40", value: a.name, dataset: { role: "athlete-rename" } });
  const msg = h("div", { role: "status" });
  async function submit() {
    try {
      const row = await api.put(`/api/athletes/${encodeURIComponent(a.id)}`, { name: input.value.trim() }, { expectIssues: true });
      dlg.close(true);
      if (state.setup && state.setup.athlete && state.setup.athlete.id === row.id) {
        state.setup.athlete.name = row.name;
        emit("athlete", state.setup.athlete);
      }
      toast(t("athletes.renamed", { name: row.name }), { kind: "ok" });
      if (after) after(row);
    } catch (e) {
      e.handled = true;
      render(msg, h("p", { class: "callout danger" }, errText(e)));
    }
  }
  const dlg = openDialog({
    title: t("athletes.rename.title", { name: a.name }),
    body: h("form", { onsubmit: (ev) => { ev.preventDefault(); submit(); } },
      h("label", { class: "field" }, h("span", null, t("athletes.add.name")), input),
      h("p", { class: "small muted" }, t("athletes.rename.help")), msg, h("button", { type: "submit", hidden: true })),
    actions: [{ labelKey: "common.cancel", value: null }],
    onOpen: (d) => {
      d.querySelector("footer").append(h("button", { type: "button", class: "btn primary", dataset: { action: "rename-this" }, onclick: () => submit() }, t("athletes.rename.submit")));
      input.select();
    },
  });
  return dlg;
}

// --------------------------------------------------------------------------- Manage athletes…
function statusText(r) {
  if (!r.exists) return t("athletes.note.missing");
  if (r.current) return t("athletes.manage.open_here");
  if (r.lock && r.lock.state === "held") return t("athletes.note.open_on", { host: r.lock.host || "?" });
  return "—";
}

function loginCell(r) {
  const g = r.garmin || {};
  if (g.login === "none" || g.login === "off") return t("athletes.manage.login_none");
  const base = g.password ? t("athletes.manage.login_password") : t("athletes.manage.login_saved");
  return g.account ? `${base} (${g.account})` : base;
}

export function openManageDialog() {
  const box = h("div", { class: "athletes-manage" });
  const msg = h("div", { role: "status" });
  const say = (text, kind = "danger") => render(msg, text ? h("p", { class: ["callout", kind] }, text) : null);
  let rows = [];

  async function load() {
    try { rows = (await api.get("/api/athletes")).athletes; } catch (e) { e.handled = true; say(errText(e)); }
    draw();
  }
  const act = (action, label, fn, o = {}) => h("button", { type: "button", class: ["btn small", o.cls], disabled: !!o.disabled, title: o.title || null, dataset: { action }, onclick: fn }, label);
  function draw() {
    render(box, h("div", { class: "scroll-x" }, h("table", { class: "small athletes-table" },
      h("thead", null, h("tr", null, ["name", "folder", "login", "status", "actions"].map((c) => h("th", null, t(`athletes.manage.col.${c}`))))),
      h("tbody", null, rows.map((r) => h("tr", { dataset: { athlete: r.id, current: r.current ? "1" : "0" } },
        h("td", { class: "athlete-cell-name" }, dot(r.color), " ", r.name),
        h("td", { class: "path" }, r.data_folder),
        h("td", { dataset: { role: "login" } }, loginCell(r)),
        h("td", { dataset: { role: "status" } }, statusText(r)),
        h("td", { class: "athlete-actions" },
          act("open", t("athletes.manage.open"), () => { dlg.close(null); switchTo(r).catch(() => {}); }, { disabled: r.current || !r.exists }),
          act("rename", t("athletes.manage.rename"), () => openRenameDialog(r, load)),
          r.current ? null : act("locate", t("athletes.manage.locate"), () => locate(r)),
          r.garmin && (r.garmin.login === "saved" || r.garmin.login === "locked")
            ? act("password", t("athletes.manage.password"), () => openPasswordDialog(r, load)) : null,
          act("remove", t("athletes.manage.remove"), () => remove(r), { cls: "danger", disabled: r.current, title: r.current ? t("athletes.remove.open_one") : null }))))))));
  }

  async function locate(r) {
    const path = h("input", { type: "text", value: r.data_folder, spellcheck: "false", dataset: { role: "locate-path" } });
    const v = await openDialog({
      title: t("athletes.locate.title", { name: r.name }),
      body: h("div", null, h("p", { class: "small" }, t("athletes.locate.help", { name: r.name })), h("label", { class: "field folder-path" }, h("span", null, t("athletes.add.path")), path)),
      actions: [{ labelKey: "common.cancel", value: null }, { labelKey: "athletes.locate.submit", value: "ok", kind: "primary" }],
    });
    if (v !== "ok") return;
    const put = (anyway) => api.put(`/api/athletes/${encodeURIComponent(r.id)}`, { data_folder: path.value.trim(), use_anyway: anyway }, { expectIssues: true });
    try {
      try { await put(false); } catch (e) {
        if (!(e.detail && e.detail.athlete === "no_workspace")) throw e;
        e.handled = true;
        if (!(await confirmDialog({ title: t("athletes.locate.title", { name: r.name }), message: t("athletes.locate.no_plan"), confirmKey: "athletes.locate.anyway" }))) return;
        await put(true);
      }
      say(t("athletes.locate.done", { name: r.name }), "ok");
      await load();
    } catch (e) { e.handled = true; say(errText(e)); }
  }

  async function remove(r) {
    const forget = h("input", { type: "checkbox", checked: true, dataset: { role: "forget-login" } });
    const v = await openDialog({
      title: t("athletes.remove.title", { name: r.name }),
      body: h("div", null,
        h("p", null, t("athletes.remove.message", { name: r.name, path: r.data_folder })),
        h("label", { class: "check" }, forget, " ", t("athletes.remove.forget", { name: r.name }))),
      actions: [{ labelKey: "common.cancel", value: null }, { labelKey: "athletes.remove.confirm", value: "ok", kind: "danger primary" }],
    });
    if (v !== "ok") return;
    try {
      await api.del(`/api/athletes/${encodeURIComponent(r.id)}`, { query: { forget_login: forget.checked ? "true" : "false" } });
      say(t("athletes.remove.done", { name: r.name }), "ok");
      await load();
    } catch (e) { e.handled = true; say(errText(e)); }
  }

  const dlg = openDialog({
    titleKey: "athletes.manage.title", wide: true,
    body: h("div", { class: "athletes-manage-dialog" }, h("p", { class: "small muted" }, t("athletes.manage.help")), box, msg),
    actions: [{ labelKey: "common.close", value: null }],
    onOpen: (d) => {
      d.querySelector("footer").prepend(h("button", { type: "button", class: "btn", dataset: { action: "add-athlete" }, onclick: () => { dlg.close(null); openAddDialog(); } }, t("athletes.menu.add")));
    },
  });
  render(box, h("p", { class: "small muted" }, t("common.loading")));
  load();
  return dlg;
}

// --------------------------------------------------------------------------- Garmin password… (architecture.md)
export function openPasswordDialog(r, after) {
  const has = !!(r.garmin && r.garmin.password);
  const mode = { value: has ? "change" : "set" };
  const old = h("input", { type: "password", autocomplete: "current-password", dataset: { role: "pw-old" } });
  const neu = h("input", { type: "password", autocomplete: "new-password", dataset: { role: "pw-new" } });
  const again = h("input", { type: "password", autocomplete: "new-password", dataset: { role: "pw-again" } });
  const msg = h("div", { role: "status" });
  const fields = h("div");
  function draw() {
    const needOld = has;
    const needNew = mode.value !== "remove";
    render(fields,
      has ? h("div", { class: "row" },
        ["change", "remove"].map((m) => h("label", { class: "check" }, h("input", { type: "radio", name: "pw-mode", value: m, checked: mode.value === m, dataset: { role: `pw-${m}` }, onchange: () => { mode.value = m; draw(); } }), " ", t(`athletes.password.${m}`)))) : null,
      needOld ? h("label", { class: "field" }, h("span", null, t("athletes.password.old")), old) : null,
      needNew ? h("label", { class: "field" }, h("span", null, t("athletes.password.new")), neu) : null,
      needNew ? h("label", { class: "field" }, h("span", null, t("athletes.password.again")), again) : null);
  }
  async function submit() {
    render(msg);
    if (mode.value !== "remove" && (!neu.value || neu.value !== again.value)) {
      render(msg, h("p", { class: "callout warn" }, t(neu.value ? "athletes.password.mismatch" : "athletes.password.empty")));
      return;
    }
    const body = { old: has ? old.value : null, new: mode.value === "remove" ? null : neu.value };
    try {
      const res = await api.post(`/api/athletes/${encodeURIComponent(r.id)}/password`, body, { expectIssues: true });
      old.value = neu.value = again.value = "";
      dlg.close(true);
      toast(res.message || t("athletes.password.done"), { kind: "ok" });
      if (after) after();
    } catch (e) {
      e.handled = true;
      old.value = "";
      render(msg, h("p", { class: "callout danger" }, errText(e)));
    }
  }
  draw();
  const dlg = openDialog({
    title: t("athletes.password.title", { name: r.name }),
    body: h("form", { class: "athlete-form", onsubmit: (ev) => { ev.preventDefault(); submit(); } },
      h("p", { class: "small muted" }, t("athletes.password.help", { name: r.name })), fields, msg, h("button", { type: "submit", hidden: true })),
    actions: [{ labelKey: "common.cancel", value: null }],
    onOpen: (d) => d.querySelector("footer").append(h("button", { type: "button", class: "btn primary", dataset: { action: "password-save" }, onclick: () => submit() }, t("athletes.password.save"))),
  });
  return dlg;
}

// --------------------------------------------------------------------------- the password prompt of a locked login
let unlockOpen = null;
/** A Garmin action answered 423 (the athlete's login has a password, architecture.md#athletes-and-logins): ask for it
 * once for this run. Resolves true once unlocked. Three wrong tries, then the login dialog is the way back. */
export function openUnlockDialog() {
  if (unlockOpen) return unlockOpen;
  const a = currentAthlete();
  const name = a ? a.name : "";
  const pw = h("input", { type: "password", autocomplete: "current-password", dataset: { role: "unlock-password" } });
  const msg = h("div", { role: "status" });
  let relogin = false;
  unlockOpen = new Promise((resolve) => {
    async function submit() {
      try {
        await api.post("/api/garmin/unlock", { password: pw.value }, { expectIssues: true });
        pw.value = "";
        dlg.close("ok");
        toast(t("athletes.unlock.done"), { kind: "ok" });
        resolve(true);
      } catch (e) {
        e.handled = true;
        pw.value = "";
        const d = e.detail || {};
        if (d.garmin === "too_many_tries" || d.tries_left === 0) {
          relogin = true;
          render(msg, h("p", { class: "callout danger" }, t("athletes.unlock.too_many", { name })),
            h("button", { type: "button", class: "btn", dataset: { action: "login-instead" }, onclick: async () => {
              dlg.close(null);
              const mod = await import("./sync.js");
              mod.openGarminLoginDialog(() => {});
            } }, t("athletes.unlock.login_instead")));
        } else {
          render(msg, h("p", { class: "callout danger" }, d.garmin === "wrong_password"
            ? t("athletes.unlock.wrong", { name, count: d.tries_left || 0 }) : errText(e)));
          pw.focus();
        }
      }
    }
    const dlg = openDialog({
      title: t("athletes.unlock.title", { name }),
      body: h("form", { onsubmit: (ev) => { ev.preventDefault(); if (!relogin) submit(); } },
        h("p", { class: "small muted" }, t("athletes.unlock.help", { name })),
        h("label", { class: "field" }, h("span", null, t("athletes.unlock.password")), pw), msg, h("button", { type: "submit", hidden: true })),
      actions: [{ labelKey: "common.cancel", value: null }],
      onOpen: (d) => {
        d.querySelector("footer").append(h("button", { type: "button", class: "btn primary", dataset: { action: "unlock" }, onclick: () => { if (!relogin) submit(); } }, t("athletes.unlock.submit")));
        pw.focus();
      },
    });
    dlg.then((v) => { if (v !== "ok") resolve(false); unlockOpen = null; });
  });
  return unlockOpen;
}
