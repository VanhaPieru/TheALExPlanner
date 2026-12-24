// Garmin status at a glance (QoL-14): one quiet line with the saved-login state, the last push, what isn't on Garmin
// yet and the next workout that is. It is drawn from what the app already holds: GET /api/garmin/status (read from the
// workspace file and the token folder's existence, never a Garmin call; state.js loads it with the workspace and after
// every write) and the links the last push saved on the sessions (state.ws.calendar[].garmin). It never logs in and
// never calls Garmin, on load or at any other time; the only ways to Garmin are the Sync screen it links to and, since
// QoL-18, the *Read activities* button, which does nothing until it is pressed (D-W269).
//
// const gs = garminStatus();  container.append(gs.el);  ...  gs.unmount();
// Hidden until the status has arrived, and for good when the server has no status route (the 501 of before WP12).

import { h, render } from "../components/dom.js";
import { t, fmtDate, fmtDateTime } from "../i18n.js";
import { state, on } from "../state.js";
import { loginText } from "./athletes-menu.js";
import { readActivities, onReadingChange, isReading } from "./activities-read.js";      // QoL-18

/** The sessions the last push put on Garmin for `date`: [{name}] from the pushed snapshots (no Garmin call). The name is
 *  the snapshot's own, with the distance it was pushed with (D-W231; fix pack 2 m16: not the session's current km). */
function pushedOn(date, prefix) {
  const out = [];
  for (const e of (state.ws && state.ws.calendar) || []) {
    const g = e.garmin;
    if (!g || !g.workout_id || !g.pushed_snapshot || g.pushed_snapshot.date !== date) continue;
    let name = String(g.pushed_snapshot.name || "");
    if (prefix && name.startsWith(prefix)) name = name.slice(prefix.length);
    out.push({ name, slot: e.slot || null });
  }
  const rank = (s) => (s === "am" ? 0 : s === "pm" ? 2 : 1);
  return out.sort((a, b) => rank(a.slot) - rank(b.slot));
}

export function garminStatus() {
  const el = h("section", { class: "garmin-status", hidden: true, dataset: { role: "garmin-status" }, "aria-label": t("garmin_status.title") });

  function item(role, label, value, cls, title) {
    return h("span", { class: ["gs-item", cls], dataset: { role }, title: title || null },
      h("span", { class: "gs-label" }, label), " ", h("strong", { class: "gs-value" }, value));
  }

  function draw() {
    const st = state.garminStatus;
    el.hidden = !st;
    if (!st) { render(el); return; }
    const prefix = (state.ws && state.ws.settings && state.ws.settings.garmin_prefix) || "";
    const pending = st.pending_changes || 0;
    const next = st.next_on_garmin
      ? [fmtDate(st.next_on_garmin, "day"), ...pushedOn(st.next_on_garmin, prefix).slice(0, 2).map((s) => s.name)].join(" · ")
      : t("garmin_status.nothing_next");
    render(el,
      // QoL-23, architecture.md#athletes-and-logins: the open athlete's login: "saved (display name)", "saved, locked",
      // "not logged in"
      item("login", t("garmin_status.login"), st.login ? loginText(st) : (st.tokens_present ? t("garmin_status.tokens_ok") : t("garmin_status.tokens_missing")),
        st.login === "saved" || (!st.login && st.tokens_present) ? "ok" : "warn", t("garmin_status.login_help")),
      item("last-push", t("garmin_status.last_push"), st.last_push ? fmtDateTime(st.last_push) : t("garmin_status.never_pushed"), st.last_push ? "" : "muted"),
      item("pending", t("garmin_status.pending"),
        pending ? t("garmin_status.pending_n", { count: pending }) : t("garmin_status.none"),
        pending ? "warn" : "ok"),
      // WP17: the sessions a push leaves out (only when there are some), with the reason of each
      (st.left_out || []).length ? item("left-out", t("garmin_status.left_out"), t("garmin_status.pending_n", { count: st.left_out.length }), "warn",
        st.left_out.map((x) => `${fmtDate(x.date, "day")} ${x.name}: ${x.message}`).join("\n")) : null,
      item("next", t("garmin_status.next"), next, st.next_on_garmin ? "" : "muted"),
      // QoL-18 (D-W269): when the activities were last read, and the button that reads them (never on its own)
      item("activities", t("garmin_status.activities"),
        st.last_activities_read ? t("garmin_status.read_to", { date: fmtDate(st.last_activities_read, "short") }) : t("garmin_status.never_read"),
        st.activities_read_due ? "warn" : (st.last_activities_read ? "ok" : "muted"), t("garmin_status.activities_help")),
      h("button", { type: "button", class: "btn small", dataset: { action: "read-activities" },
        disabled: state.readOnly || isReading() || st.login === "none" || st.login === "off",
        title: st.login === "none" || st.login === "off" ? t("activities.needs_login") : t("activities.read_help"),
        onclick: () => readActivities() }, t("activities.read")),
      h("a", { class: "gs-link small", href: "#/sync", dataset: { role: "open-sync" }, title: t("garmin_status.no_call") }, t("garmin_status.open_sync")));
  }

  const offs = [on("garmin", draw), onReadingChange(draw)];
  draw();
  return { el, draw, unmount: () => offs.forEach((off) => off()) };
}
