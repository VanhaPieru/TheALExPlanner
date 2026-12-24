// Sync (WP12): Garmin status (no Garmin call), a dry run for a range (push / prune / remove) with its diff table, and
// the execute button for exactly that dry run (the server checks its dry_run_id and that nothing changed since);
// the rare re-login (email, password, MFA code; a 429 says to wait and never retries) and the calendar files.
// The "Garmin → Logbook" tab (#/sync?tab=logbook) holds the "Activities from Garmin" section (views/activities-panel.js).
// The "Changes on Garmin" tab (WP18a, #/sync?tab=pull) lives in views/garmin-pull.js and the "Garmin account" tab
// (WP19b, #/sync?tab=account) in views/garmin-account.js, each loaded the first time it is shown. A push dry run that
// would undo a move or a removal made on Garmin says so above its table (D-W309), with a link to Changes on Garmin.
// QoL-21 (G4): a fifth tab, "Plan → Google calendar" (#/sync?tab=google, views/google-sync.js), appears once a Google client
// is set up (GET /api/google/status, no Google call) and is loaded the first time it is shown.

import { h, render } from "../components/dom.js";
import { t, fmtDateTime, fmtDate, isoDate } from "../i18n.js";
import * as api from "../api.js";
import { state, on, refreshGarminPending, entryById, sportOf, workoutById } from "../state.js";
import { planOnlyWord, sizeText } from "../sports/index.js";
import { sportMark, wording } from "./sports-common.js";
import { legsLine } from "./legs.js";
import { openDialog, confirmDialog, toast } from "../components/dialog.js";
import { currentAthlete, loginText, openUnlockDialog } from "./athletes-menu.js";
import { mountActivitiesPanel } from "./activities-panel.js";

const OPS = ["left_out", "create", "update", "unschedule", "schedule", "delete", "keep"];
const ACTIONS = ["push", "prune", "remove", "remove_all"];

function plusDays(iso, n) {
  const [y, m, d] = iso.split("-").map(Number);
  return isoDate(new Date(y, m - 1, d + n));
}

// --------------------------------------------------------------------------- login
// The dialog stays open while Garmin answers (a login takes several seconds): a "Logging in…" line shows, errors
// and the MFA step appear in the same dialog, and it closes only on success. Also used by the welcome page
// (views/welcome.js): onSuccess(result) runs once Garmin accepted the login. QoL-23
// (architecture.md#athletes-and-logins): the dialog names the athlete whose login it saves (on this PC only,
// encrypted), and offers an optional password of the athlete's own for that saved login (required when the PC has no
// password store).
export function openGarminLoginDialog(onSuccess) {
  const who = currentAthlete();
  const name = who ? who.name : "";
  const noStore = !!(state.garminStatus && state.garminStatus.password_store === false);
  const email = h("input", { type: "email", id: "garmin-email", autocomplete: "username" });
  const password = h("input", { type: "password", id: "garmin-password", autocomplete: "current-password" });
  const code = h("input", { type: "text", id: "garmin-mfa", inputmode: "numeric", autocomplete: "one-time-code" });
  const lock = h("input", { type: "checkbox", id: "garmin-lock", checked: noStore, disabled: noStore, dataset: { role: "login-lock" } });
  const own = h("input", { type: "password", id: "garmin-own-pw", autocomplete: "new-password", dataset: { role: "login-own-password" } });
  const own2 = h("input", { type: "password", id: "garmin-own-pw2", autocomplete: "new-password", dataset: { role: "login-own-password-again" } });
  const lab = (input, key, params) => h("div", { class: "field" }, h("label", { for: input.id }, t(key, params)), input);
  const pwField = lab(password, "sync.login.password");
  const ownBox = h("div", { class: "login-own", hidden: !noStore }, lab(own, "athletes.login.own_password"), lab(own2, "athletes.password.again"));
  lock.addEventListener("change", () => { ownBox.hidden = !lock.checked; if (lock.checked) own.focus(); });
  const message = h("p", { class: "callout", dataset: { role: "login-message" }, hidden: true });
  const working = h("p", { class: "small muted", dataset: { role: "login-working" }, hidden: true }, t("sync.login.working"));
  const submitBtn = h("button", { type: "button", class: "btn primary", dataset: { action: "login" }, onclick: () => submit() }, t("sync.login.submit"));
  let busy = false;
  const setBusy = (on) => {
    busy = on;
    working.hidden = !on;
    [email, password, code, submitBtn].forEach((el) => { el.disabled = on; });
  };
  async function submit() {
    if (busy) return;
    if (lock.checked && (!own.value || own.value !== own2.value)) {
      message.textContent = t(own.value ? "athletes.password.mismatch" : "athletes.password.empty");
      message.className = "callout warn";
      message.hidden = false;
      own.focus();
      return;
    }
    setBusy(true);
    message.hidden = true;
    const body = { email: email.value.trim(), password: password.value, mfa_code: code.value.trim() || null,
      new_password: lock.checked ? own.value : null };
    password.value = "";
    let res;
    try {
      res = await api.post("/api/garmin/login", body);
    } catch (e) {
      e.handled = true;
      res = { ok: false, message: e.error || t("errors.unknown") };
    }
    body.password = "";
    body.new_password = null;
    setBusy(false);
    if (res.ok) {
      own.value = own2.value = "";
      dlg.close("login");
      refreshGarminPending();
      toast(res.message || t("sync.login.ok"), { kind: "ok" });
      if (onSuccess) onSuccess(res);
      return;
    }
    message.textContent = res.message || t("errors.unknown");
    message.className = `callout ${res.rate_limited ? "warn" : "danger"}`;
    message.hidden = false;
    pwField.hidden = !!res.needs_mfa;
    if (res.needs_mfa) code.value = "";
    (res.needs_mfa ? code : password).focus();
  }
  const dlg = openDialog({
    title: who ? t("athletes.login.title", { name }) : t("sync.login.title"),
    body: h("form", { class: "sync-login", onsubmit: (ev) => { ev.preventDefault(); submit(); } },
      who ? h("p", { class: "small", dataset: { role: "login-for" } }, t("athletes.login.for", { name })) : null,
      h("p", { class: "small muted" }, t("sync.login.help")),
      message,
      lab(email, "sync.login.email"),
      pwField,
      lab(code, "sync.login.mfa"),
      who ? h("div", { class: "field" }, h("label", { class: "check", for: lock.id }, lock, " ", t("athletes.login.lock", { name }))) : null,
      who && noStore ? h("p", { class: "small callout warn" }, t("athletes.login.no_store", { name })) : null,
      who ? ownBox : null,
      working,
      h("button", { type: "submit", hidden: true })),
    actions: [],
    onOpen: (d) => {
      d.querySelector("footer").append(
        h("button", { type: "button", class: "btn", dataset: { action: "null" }, onclick: () => dlg.close(null) }, t("common.cancel")),
        submitBtn);
      email.focus();
    },
  });
  return dlg;
}

export async function mount(el, route) {
  const today = isoDate(new Date());
  const form = { action: "push", from: today, to: plusDays(today, 27), all: false };
  let st = null;          // GET /api/garmin/status
  let dr = null;          // the last dry run {result, key}
  let busy = false;
  let notice = null;      // {kind, text, login}
  let outcome = null;     // the last execute result

  const ics = { from: today, to: plusDays(today, 27), all: false };     // D-W169: the .ics download's own range
  const icsBox = h("div");
  const statusBox = h("div");
  const formBox = h("div");
  const resultBox = h("div", { class: "sync-result" });
  const activitiesBox = h("section", { class: "panel", id: "activities", dataset: { role: "activities" } });   // Fix pack 1: from Settings
  const tabPlan = h("a", { href: "#/sync", role: "tab", dataset: { tab: "plan" } }, t("sync.tab.plan"));
  const tabLogbook = h("a", { href: "#/sync?tab=logbook", role: "tab", dataset: { tab: "logbook" } }, t("sync.tab.logbook"));
  const tabPull = h("a", { href: "#/sync?tab=pull", role: "tab", dataset: { tab: "pull" } }, t("sync.tab.pull"));
  const tabAccount = h("a", { href: "#/sync?tab=account", role: "tab", dataset: { tab: "account" } }, t("sync.tab.account"));
  const tabGoogle = h("a", { href: "#/sync?tab=google", role: "tab", dataset: { tab: "google" } }, t("sync.tab.google"));
  const planPane = h("div", { role: "tabpanel", dataset: { pane: "plan" } },
    h("div", { class: "grid2 top sync-top" },
      h("section", { class: "panel" }, h("h2", null, t("sync.status.title")), statusBox),
      h("section", { class: "panel" },
        h("h2", null, t("sync.ics.title")),
        icsBox,
        h("p", null, h("a", { class: "btn", href: "/api/export/garmin.json", download: "garmin_workouts.json" }, t("sync.json.download"))),
        h("p", { class: "small muted" }, state.ws.settings.ics_auto_export ? t("sync.ics.auto_on") : t("sync.ics.auto_off")))),
    h("section", { class: "panel sync-run" }, h("h2", null, t("sync.range.title")), formBox, resultBox));
  const logbookPane = h("div", { role: "tabpanel", dataset: { pane: "logbook" }, hidden: true }, activitiesBox);
  const pullPane = h("div", { role: "tabpanel", dataset: { pane: "pull" }, hidden: true });
  const accountPane = h("div", { role: "tabpanel", dataset: { pane: "account" }, hidden: true });
  const googlePane = h("div", { role: "tabpanel", dataset: { pane: "google" }, hidden: true });
  // QoL-21 (Q7): the Google tab exists only once a client is set up on this PC; the status is no Google call
  let googleOn = false;
  try { googleOn = !!(await api.get("/api/google/status")).client; } catch (e) { e.handled = true; }
  const tabsBar = h("div", { class: "tabs", role: "tablist" }, tabPlan, tabLogbook, tabPull, tabAccount, googleOn ? tabGoogle : null);
  const root = h("div", { class: "page single sync-view" }, tabsBar, planPane, logbookPane, pullPane, accountPane, googleOn ? googlePane : null);
  render(el, root);

  // --------------------------------------------------------------------------- the tabs (WP19b)
  let account = null;         // the Garmin account tab, mounted the first time it is shown
  let pull = null;            // the Changes on Garmin tab (WP18a), the same way
  let google = null;          // the Plan → Google calendar tab (QoL-21), the same way
  let shown = null;
  async function showTab(name) {
    if (name === shown) return;
    shown = name;
    const acc = name === "account";
    for (const [tab, pane, tabName] of [[tabPlan, planPane, "plan"], [tabLogbook, logbookPane, "logbook"], [tabPull, pullPane, "pull"], [tabAccount, accountPane, "account"], ...(googleOn ? [[tabGoogle, googlePane, "google"]] : [])]) {
      const on = name === tabName;
      tab.classList.toggle("on", on);
      tab.setAttribute("aria-selected", on ? "true" : "false");
      pane.hidden = !on;
    }
    root.classList.toggle("wide", acc || name === "pull" || name === "google");
    if (acc && !account) {
      const mod = await import("./garmin-account.js");
      if (!root.isConnected) return;
      account = mod.mountAccount(accountPane, { loginDialog: openGarminLoginDialog });
    }
    if (name === "pull" && !pull) {
      const mod = await import("./garmin-pull.js");
      if (!root.isConnected) return;
      pull = mod.mountPull(pullPane, { loginDialog: openGarminLoginDialog });
    }
    if (name === "google" && !google) {
      const mod = await import("./google-sync.js");
      if (!root.isConnected) return;
      google = mod.mountGoogleSync(googlePane);
    }
    if (name === "plan" && st) loadStatus();   // a delete on the account tab may have cleared links
  }
  const tabOf = (r) => { const q = r && r.query && r.query.tab; return q === "account" || q === "logbook" || q === "pull" || (q === "google" && googleOn) ? q : "plan"; };

  const formKey = () => JSON.stringify([form.action, form.from, form.all ? null : form.to]);
  const usesRange = () => form.action === "push" || form.action === "remove";
  const changed = () => drawResult();   // a form change: the dry run shown no longer matches (its key), say so at once

  // --------------------------------------------------------------------------- the .ics range (D-W169)
  function drawIcs() {
    const bad = !ics.all && ics.to && ics.from && ics.to < ics.from;
    const q = new URLSearchParams();
    if (ics.from) q.set("from", ics.from);
    if (!ics.all && ics.to) q.set("to", ics.to);
    const date = (key, attrs) => h("input", Object.assign({ type: "date", value: ics[key],
      onchange: (ev) => { ics[key] = ev.target.value; drawIcs(); } }, attrs));
    render(icsBox,
      h("div", { class: "row sync-form" },
        h("label", { class: "field" }, h("span", null, t("sync.range.from")), date("from", { dataset: { role: "ics-from" } })),
        h("label", { class: "field" }, h("span", null, t("sync.range.to")), date("to", { min: ics.from, disabled: ics.all, dataset: { role: "ics-to" } })),
        h("label", { class: "check" }, h("input", { type: "checkbox", checked: ics.all, dataset: { role: "ics-all" },
          onchange: (ev) => { ics.all = ev.target.checked; drawIcs(); } }), " ", t("sync.ics.no_end"))),
      bad ? h("p", { class: "callout warn" }, t("sync.ics.bad_range"))
        : h("p", null, h("a", { class: "btn", href: `/api/export/ics?${q}`, download: "plan.ics", dataset: { role: "ics-download" } },
          t("sync.ics.download"))));
  }

  // --------------------------------------------------------------------------- status
  async function loadStatus() {
    try {
      st = await api.get("/api/garmin/status");
    } catch (e) {
      e.handled = true;
      st = null;
      render(statusBox, h("p", { class: "callout warn" }, e.kind === "not_implemented" ? t("sync.not_yet") : (e.error || t("errors.unknown"))));
      return;
    }
    const pend = st.pending_changes || 0;
    render(statusBox,
      h("dl", { class: "details" },
        st.athlete_name ? h("dt", null, t("athletes.status.athlete")) : null,
        st.athlete_name ? h("dd", { dataset: { role: "athlete" } }, st.athlete_name) : null,
        h("dt", null, t("sync.status.login")),
        h("dd", { dataset: { role: "login-state", login: st.login || "" } }, loginText(st), " ",
          st.login === "off" ? null
            : h("button", { type: "button", class: "btn small", dataset: { role: "login" }, onclick: () => loginDialog() }, t("sync.login.button")),
          st.login === "locked" ? h("button", { type: "button", class: "btn small", dataset: { role: "unlock" }, onclick: () => openUnlockDialog().then((ok) => { if (ok) loadStatus(); }) }, t("athletes.unlock.button")) : null),
        h("dt", null, t("sync.status.last_push")), h("dd", { dataset: { role: "last-push" } }, st.last_push ? (st.last_push_by_ai ? t("sync.status.by_claude", { time: fmtDateTime(st.last_push) }) : fmtDateTime(st.last_push)) : "—"),
        h("dt", null, t("sync.status.last_pull")), h("dd", { dataset: { role: "last-pull" } }, st.last_pull ? fmtDateTime(st.last_pull) : "—"),
        h("dt", null, t("sync.status.pending")),
        h("dd", { dataset: { role: "pending" } }, pend ? t(pend === 1 ? "sync.pending.one" : "sync.pending.other", { count: pend }) : t("sync.status.all_on_garmin")),
        h("dt", null, t("sync.status.next_on_garmin")), h("dd", null, st.next_on_garmin ? fmtDate(st.next_on_garmin) : "—"),
        h("dt", null, t("sync.status.until")), h("dd", null, st.on_garmin_until ? fmtDate(st.on_garmin_until) : "—")),
      h("p", { class: "small muted" }, t("sync.status.no_call")));
  }

  // --------------------------------------------------------------------------- the form
  function drawForm() {
    const input = (key, attrs) => h("input", Object.assign({ type: "date", value: form[key], disabled: busy,
      onchange: (ev) => { form[key] = ev.target.value; changed(); } }, attrs));
    const action = h("select", { id: "sync-action", disabled: busy, onchange: (ev) => { form.action = ev.target.value; changed(); drawForm(); } },
      ACTIONS.map((a) => h("option", { value: a, selected: a === form.action }, t(`sync.action.${a}`))));
    render(formBox,
      h("div", { class: "row sync-form" },
        h("label", { class: "field" }, h("span", null, t("sync.action.label")), action),
        usesRange() ? h("label", { class: "field" }, h("span", null, t("sync.range.from")), input("from", { min: today, dataset: { role: "from" } })) : null,
        usesRange() ? h("label", { class: "field" }, h("span", null, t("sync.range.to")), input("to", { min: form.from, disabled: busy || form.all, dataset: { role: "to" } })) : null,
        usesRange() ? h("label", { class: "check" }, h("input", { type: "checkbox", checked: form.all, disabled: busy,
          onchange: (ev) => { form.all = ev.target.checked; changed(); drawForm(); } }), " ", t("sync.range.all")) : null,
        h("button", { type: "button", class: "btn primary", dataset: { role: "dry-run" }, disabled: busy, onclick: runDryRun }, t(`sync.start.${form.action}`))),
      h("p", { class: "small muted" }, t(`sync.action.help.${form.action}`)),
      form.action === "push" ? pushOptions() : null);
  }

  // D-W148, D-W149: the two remembered options of a push (workspace settings, saved as soon as they change)
  function pushOptions() {
    const s = state.ws.settings || {};
    const box = (role, key, checked, labelKey, helpKey, params) => h("div", { class: "sync-option" },
      h("label", { class: "check" }, h("input", { type: "checkbox", checked, disabled: busy || state.readOnly, dataset: { role },
        onchange: (ev) => saveOption(key, ev.target.checked, ev.target) }), " ", t(labelKey)),
      h("p", { class: "small muted" }, t(helpKey, params)));
    return h("div", { class: "sync-options" },
      box("backup-first", "garmin_backup_first", s.garmin_backup_first !== false, "sync.opt.backup_first", "sync.opt.backup_first_help"),
      box("cleanup", "garmin_cleanup", !!s.garmin_cleanup, "sync.opt.cleanup", "sync.opt.cleanup_help", { days: s.garmin_cleanup_grace_days ?? 7 }));
  }

  // One save at a time, each built from the settings as the previous one left them (two quick clicks must both stick).
  let optionSaves = Promise.resolve();
  let optionWrites = 0;         // how many are on their way: the boxes are ahead of what is stored
  let savedSettings = null;     // the server's answer to the last save (state.ws follows a moment later)
  function saveOption(key, value, input) {
    optionWrites += 1;
    const run = api.untilSaved(optionSaves.then(async () => {
      const next = JSON.parse(JSON.stringify(savedSettings || state.ws.settings || {}));
      next[key] = value;
      try {
        savedSettings = await api.put("/api/settings", next, { expectIssues: true });
      } catch (e) {
        if (e.kind !== "invalid") throw e;
        e.handled = true;
        input.checked = !value;
        toast(t("settings.not_saved"), { kind: "error" });
      }
    }).finally(() => { optionWrites -= 1; }));
    optionSaves = run.catch(() => { drawOptions(); });      // a refused save doesn't stop the ones after it
    return run;
  }
  /** The two boxes say what is stored (changed elsewhere, or a save refused). */
  function drawOptions() {
    const s = state.ws.settings || {};
    for (const [role, checked] of [["backup-first", s.garmin_backup_first !== false], ["cleanup", !!s.garmin_cleanup]]) {
      const box = formBox.querySelector(`[data-role="${role}"]`);
      if (box) box.checked = checked;
    }
  }

  // --------------------------------------------------------------------------- dry run, execute
  // While a Garmin call runs, show what it's doing now (GET /api/garmin/progress, every second) and the time spent.
  function working(text) {
    const line = h("p", { class: "small", dataset: { role: "progress" } }, "");
    render(resultBox, h("div", null, h("p", { class: "muted", dataset: { role: "working" } }, text), line));
    const started = Date.now();
    const tick = async () => {
      const s = Math.round((Date.now() - started) / 1000);
      const clock = `${Math.floor(s / 60)}:${String(s % 60).padStart(2, "0")}`;
      let p = null;
      try { p = await api.get("/api/garmin/progress"); } catch (e) { e.handled = true; }
      if (!line.isConnected) return;
      const step = p && p.active && p.step ? (p.total ? `${p.done}/${p.total} · ${p.step}` : p.step) : "";
      line.textContent = step ? `${step} · ${clock}` : clock;
    };
    tick();
    const id = setInterval(tick, 1000);
    return () => clearInterval(id);
  }

  async function runDryRun() {
    busy = true; notice = null; outcome = null; drawForm();
    const stop = working(t("sync.dry_run.working"));
    const action = form.action === "remove_all" ? "remove" : form.action;
    const body = { action, future_only: form.action !== "remove_all" };
    if (usesRange()) { body.from = form.from; if (!form.all && form.to) body.to = form.to; }
    try {
      dr = { result: await api.post("/api/garmin/dry-run", body), key: formKey(), fresh: true };
    } catch (e) {
      e.handled = true; dr = null; notice = errorNotice(e);
    } finally {
      stop();
      busy = false; drawForm(); drawResult();
    }
  }

  async function execute() {
    const r = dr && dr.result;
    if (!r) return;
    if (form.action === "remove_all") {        // the button names what it does; only "delete everything" asks again
      const ok = await confirmDialog({ titleKey: "sync.confirm.title", message: t("sync.confirm.remove_all", { count: (r.counts.delete || 0) }), danger: true, confirmKey: "sync.confirm.delete_all" });
      if (!ok) return;
    }
    busy = true; notice = null; drawForm();
    const stop = working(t(r.backup_first ? "sync.execute.working_backup" : "sync.execute.working"));
    try {
      outcome = await api.post(`/api/garmin/${r.action}`, { dry_run_id: r.dry_run_id });
      toast(outcome.errors && outcome.errors.length ? t("sync.done.with_errors", { count: outcome.errors.length }) : t("sync.done.ok"),
        { kind: outcome.errors && outcome.errors.length ? "warn" : "ok" });
      dr = null;
    } catch (e) {
      e.handled = true; notice = errorNotice(e);
      if (e.detail && e.detail.garmin === "stale") dr = null;
    } finally {
      stop();
      busy = false; drawForm(); drawResult();
      loadStatus();
      refreshGarminPending();
    }
  }

  function errorNotice(e) {
    const kind = e.detail && e.detail.garmin;
    if (kind === "login_required") return { kind: "warn", text: e.error, login: true };
    if (kind === "locked") return { kind: "warn", text: e.error };            // the shell asks for the password
    if (kind === "account_mismatch") return { kind: "danger", text: e.error, mismatch: true };
    if (kind === "rate_limited") return { kind: "warn", text: t("sync.login.rate_limited") };
    return { kind: "danger", text: e.error || t("errors.unknown") };
  }

  // --------------------------------------------------------------------------- the result
  function drawResult() {
    const parts = [];
    if (notice) {
      parts.push(h("p", { class: ["callout", notice.kind], dataset: { role: "notice" } }, notice.text, " ",
        notice.login ? h("button", { type: "button", class: "btn small", onclick: () => loginDialog() }, t("sync.login.button")) : null));
    }
    if (outcome) parts.push(outcomeView(outcome));
    if (dr) parts.push(dryRunView(dr));
    render(resultBox, ...parts);
  }

  function outcomeView(o) {
    const done = Object.assign({}, o.done || {});
    if (done.cleaned) done.deleted = (done.deleted || 0) - done.cleaned;       // shown on its own line
    const keys = ["created", "updated", "scheduled", "unscheduled", "deleted", "cleaned", "linked", "unlinked"].filter((k) => done[k]);
    return h("div", { class: "sync-outcome", dataset: { role: "outcome" } },
      h("h3", null, o.errors && o.errors.length ? t("sync.done.with_errors", { count: o.errors.length }) : t("sync.done.ok")),
      h("p", null, keys.length ? keys.map((k) => t(`sync.done.${k}`, { count: done[k] })).join(" · ") : t("sync.done.nothing")),
      o.stopped ? h("p", { class: "callout warn" }, t(`sync.stopped.${o.stopped}`)) : null,
      o.backup_file ? h("p", { class: "small" }, t("sync.backup.saved", { file: o.backup_file })) : null,
      o.backup_existing ? h("p", { class: "small" }, t("sync.backup.already", { file: o.backup_existing })) : null,
      o.errors && o.errors.length ? h("ul", { class: "small sync-errors" }, o.errors.map((x) => h("li", null, x))) : null);
  }

  /** Row -> the sports of its sessions (one, or each leg's of a multisport session: WP17 M8), else those of a
   *  session-bound row with the same Garmin name. */
  function rowSports(rows) {
    const of = (row) => {
      const sports = (row.legs || [row.entry]).map((id) => (id ? entryById(id) : null)).filter(Boolean).map(sportOf);
      return sports.length ? sports : null;
    };
    const byName = new Map(rows.filter(of).map((row) => [row.name, of(row)]));
    return new Map(rows.map((row) => [row, of(row) || byName.get(row.name) || null]));
  }

  function dryRunView(d) {
    const r = d.result;
    const stale = d.key !== formKey() || !d.fresh;
    const c = r.counts || {};
    const chips = [];
    for (const k of ["create", "update", "schedule", "unschedule", "delete"]) if (c[k]) chips.push(h("span", { class: `tag op-${k}` }, t(`sync.op.${k}`, { count: c[k] })));
    if (c.cleanup) chips.push(h("span", { class: "tag op-delete" }, t("sync.op.cleanup", { count: c.cleanup })));
    if (c.fork) chips.push(h("span", { class: "tag op-create" }, t("sync.op.fork", { count: c.fork })));
    if (c.pace_change) chips.push(h("span", { class: "tag op-create", dataset: { role: "pace-change" } }, t("sync.op.pace_change", { count: c.pace_change })));   // QoL-16
    if (c.left_out) chips.push(h("span", { class: "tag warn", dataset: { role: "left-out" } }, t("sync.op.left_out", { count: c.left_out })));     // WP17
    if (c.kept) chips.push(h("span", { class: "tag" }, t("sync.op.keep", { count: c.kept })));
    if (c.link) chips.push(h("span", { class: "tag" }, t("sync.op.link", { count: c.link })));
    const rows = r.rows || [];
    const showWhy = rows.some((x) => x.reason);          // no reason on any row: no empty column
    const sports = rowSports(rows);                      // WP17: each row's sport mark (two or more sports)
    const mm = r.account_mismatch;                       // QoL-23 D-W248: logged in with another Garmin account
    const canRun = !stale && !r.nothing_to_do && !busy && !state.readOnly && !mm;
    return h("div", { class: "sync-dry", dataset: { role: "dry-run-result" } },
      h("h3", null, t("sync.dry_run.title")),
      mm ? accountMismatch(mm) : null,
      (r.shared_with || []).map((o) => h("p", { class: "callout warn", dataset: { role: "shared-account" } }, o.message)),
      c.garmin_changed ? h("p", { class: "callout warn", dataset: { role: "garmin-changed" } },
        t(wording("sync.dry_run.garmin_changed"), { count: c.garmin_changed }), " ",
        h("a", { href: "#/sync?tab=pull", dataset: { role: "to-pull-tab" } }, t("sync.dry_run.check_pull_first"))) : null,
      h("p", { class: "small muted" }, r.from ? t(r.to ? "sync.range.shown" : "sync.range.shown_all", { from: fmtDate(r.from), to: r.to ? fmtDate(r.to) : "" }) : null),
      chips.length ? h("p", { class: "row sync-chips" }, chips) : h("p", null, t("sync.dry_run.nothing")),
      r.counts && r.action === "push" ? h("p", { class: "small muted" }, t("sync.dry_run.unchanged", { count: c.unchanged || 0, right: c.already_right || 0 })) : null,
      rows.length ? h("div", { class: "sync-table-wrap" }, h("table", { class: "sync-table" },
        h("thead", null, h("tr", null, h("th", null, t("sync.col.op")), h("th", null, t("sync.col.date")), h("th", null, t("sync.col.workout")), showWhy ? h("th", null, t("sync.col.why")) : null)),
        h("tbody", null, rows.slice().sort((a, b) => OPS.indexOf(a.op) - OPS.indexOf(b.op)).map((row) => h("tr", { class: `op-${row.op}`, dataset: { op: row.op } },
          h("td", null, h("span", { class: `tag op-${row.op}` }, t(`sync.row.${row.op}`))),
          h("td", null, row.date ? fmtDate(row.date, "day") : ""),
          h("td", null, sports.get(row) ? [sports.get(row).map(sportMark), " "] : null, row.name,
            row.legs ? h("div", { class: "small muted", dataset: { role: "legs", multisport: "" } }, legsLine(row.legs.map(entryById).filter(Boolean), workoutById, sizeText)) : null),
          showWhy ? h("td", { class: "small muted" }, row.reason ? t(`sync.reason.${row.reason}`) : "",
            row.op === "left_out" && row.message ? h("div", { dataset: { role: "left-out-why" } }, row.message) : null) : null))))) : null,
      r.lines && r.lines.length ? h("details", { class: "small" }, h("summary", null, t("sync.dry_run.as_text")), h("pre", { class: "sync-lines" }, r.lines.join("\n"))) : null,
      c.plan_only && r.action === "push" ? h("p", { class: "small muted", dataset: { role: "plan-only" } }, t(planOnlyWord(), { count: c.plan_only })) : null,
      c.multi_plan_only && r.action === "push" ? h("p", { class: "small muted", dataset: { role: "multi-plan-only", multisport: "" } },
        t("multisport.plan_only", { count: c.multi_plan_only })) : null,
      backupNote(r),
      h("p", { class: "row" },
        h("button", { type: "button", class: ["btn", r.action === "push" ? "primary" : "danger primary"], dataset: { role: "execute" }, disabled: !canRun, onclick: execute },
          executeLabel(r)),
        h("span", { class: "small muted" }, stale ? t("sync.dry_run.stale") : (r.nothing_to_do ? t("sync.dry_run.nothing") : t("sync.push_hint")))));
  }

  /** D-W248: the plan was sent to another Garmin account than this login's. Log in again, or (a real account change)
   * use this account from now on: one confirmation, the recorded name is cleared, the next push records the new one. */
  function accountMismatch(mm) {
    const name = (currentAthlete() || {}).name || "";
    const useIt = async () => {
      if (!(await confirmDialog({ titleKey: "athletes.guard.use_title", message: t("athletes.guard.use_confirm", { current: mm.current, recorded: mm.recorded }), confirmKey: "athletes.guard.use" }))) return;
      try {
        await api.post("/api/garmin/account/use-current", {});
        dr = null;
        notice = { kind: "info", text: t("athletes.guard.used", { current: mm.current }) };
        drawResult();
      } catch (e) { /* the shell shows it */ }
    };
    return h("div", { class: "callout danger", dataset: { role: "account-mismatch" } },
      h("p", null, t("athletes.guard.mismatch", { recorded: mm.recorded, name, current: mm.current })),
      h("p", { class: "row" },
        h("button", { type: "button", class: "btn small", onclick: () => loginDialog() }, t("sync.login.button")),
        h("button", { type: "button", class: "btn small", dataset: { action: "use-this-account" }, disabled: state.readOnly, onclick: useIt }, t("athletes.guard.use"))));
  }

  /** The confirm button says what it does, with the number of Garmin changes ("Send 12 changes to Garmin"). */
  function executeLabel(r) {
    const c = r.counts || {};
    const changes = ["create", "update", "schedule", "unschedule", "delete"].reduce((n, k) => n + (c[k] || 0), 0);
    const kind = r.action === "push" ? (changes ? "push" : "link") : r.action === "prune" ? "prune" : "remove";
    const count = kind === "prune" ? (c.delete || 0) : kind === "link" ? (c.link || 0) : changes;
    return t(`sync.confirm_button.${kind}.${count === 1 ? "one" : "other"}`, { count });
  }

  /** D-W148: will this push save a Garmin backup first, and why (or why not). */
  function backupNote(r) {
    if (!r.backup_reason) return null;
    const text = r.backup_reason === "first" ? t("sync.backup.first_note")
      : r.backup_reason === "daily" ? t("sync.backup.daily_note")
      : r.backup_reason === "already_today" ? t("sync.backup.today_note", { file: r.backup_existing })
      : t("sync.backup.off_note");
    return h("p", { class: ["small", r.backup_first ? "callout" : "muted"], dataset: { role: "backup-note", reason: r.backup_reason } }, text);
  }

  const loginDialog = () => openGarminLoginDialog(() => { notice = null; drawResult(); loadStatus(); });

  // --------------------------------------------------------------------------- wiring
  const offWrite = api.on("write", (w) => {
    if (w && w.path && w.path.startsWith("/api/garmin/")) return;
    if (dr) { dr.fresh = false; drawResult(); }        // any edit: the dry run must be run again
    loadStatus();
  });
  const offWorkspace = on("workspace", () => { savedSettings = null; if (!optionWrites) drawOptions(); });
  drawIcs();
  drawForm();
  drawResult();
  const activities = mountActivitiesPanel(activitiesBox);
  await showTab(tabOf(route));
  await loadStatus();
  return {
    update(r) { showTab(tabOf(r)); },
    unmount() { offWrite(); offWorkspace(); activities.unmount(); if (account) account.unmount(); if (pull) pull.unmount(); if (google) google.unmount(); },
  };
}
