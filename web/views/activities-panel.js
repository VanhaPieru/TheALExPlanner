// The "Activities from Garmin" panel (QoL-18, D-W269, D-W291, D-W292), on the Sync screen (Fix pack 1: it was in Settings):
// the last read, Read now, Read again from a day, Fetch details from a day, what is kept (no position) and Forget what
// was read. Reading never starts by itself: these buttons, the ones on the This week strip and in a day's Done section,
// and the prompt at start are the only ways. Only runs of the last 28 days get their full detail on a read; *Fetch
// details from...* brings every older one left from that day on, in one run with the read's progress and Cancel;
// its button says how many runs that is, and a confirm gives the time it takes.

import { h, render } from "../components/dom.js";
import { t, fmtDate, isoDate, parseDate } from "../i18n.js";
import * as api from "../api.js";
import { state, on, refreshGarminPending } from "../state.js";
import { textInput } from "../components/inputs.js";
import { field } from "../components/fields.js";
import { toast, confirmDialog } from "../components/dialog.js";
import { readActivities, forgetDetails, isReading, onReadingChange } from "./activities-read.js";
import { wording } from "./sports-common.js";

const addDays = (iso, n) => { const d = parseDate(iso); d.setDate(d.getDate() + n); return isoDate(d); };
const SECONDS_A_RUN = 6;        // five Garmin requests, each followed by the 0.5 s pause: the confirm's time estimate

/** Fills ``section`` (a ``<section class="panel">``) and returns {draw, unmount}. Reads GET /api/garmin/status through
 *  the shell's state (no Garmin call) and GET /api/activities (a local read). */
export function mountActivitiesPanel(section) {
  let actSeq = 0;
  let gone = false;
  const draw = async () => {
    const mine = ++actSeq;
    const st = state.garminStatus;
    let rows = [];
    try { rows = await api.get("/api/activities"); } catch (e) { e.handled = true; }
    if (mine !== actSeq || gone) return;
    const today = isoDate(new Date());
    const oldest = rows.filter((r) => r.status !== "other" && r.detail !== "full").map((r) => String(r.start_local || "").slice(0, 10)).filter(Boolean).sort()[0];
    const noLogin = !st || st.login === "none" || st.login === "off";
    const off = state.readOnly || isReading() || noLogin;
    const missing = (st && st.activities_without_detail) || 0;
    // Fix pack 2 R6: a read starts at the latest on the day after the last read day (the days after it were never read:
    // skipping them would mark their sessions missed); the server refuses a later day too
    const last = st && st.last_activities_read;
    const againMax = last && addDays(last, 1) < today ? addDays(last, 1) : today;
    const again = textInput({ type: "date", value: (st && st.activities_read_from) || last || today, ariaKey: "sync.activities.again_from" });
    again.input.max = againMax;
    const fetchFrom = textInput({ type: "date", value: oldest || today, ariaKey: "sync.activities.fetch_from" });
    fetchFrom.input.max = today;
    // the runs read so far that still lack their detail from a day on (the backfill also lists the range first, so a day
    // before what was read may find more)
    const leftFrom = (day) => rows.filter((r) => r.status !== "other" && r.detail !== "full" && String(r.start_local || "").slice(0, 10) >= day).length;
    const fetchLabel = () => { const n = leftFrom(fetchFrom.get() || today); return n ? t(wording("sync.activities.fetch_count"), { count: n }) : t("sync.activities.fetch_button"); };
    const go = (action, labelKey, fn, o = {}) => h("button", { type: "button", class: ["btn", o.kind], dataset: { action }, disabled: off && !o.always, title: noLogin && !o.always ? t("activities.needs_login") : null, onclick: fn }, t(labelKey));
    const readFrom = async (details, input) => {
      const day = input.get();
      if (!day) return;
      if (details === "new" && day > againMax) {
        toast(t("sync.activities.again_too_late", { date: fmtDate(againMax) }), { kind: "warn" });
        return;
      }
      const res = await readActivities({ from: day, details });
      if (res) draw();
    };
    const fetchAll = async () => {
      const day = fetchFrom.get();
      if (!day) return;
      const count = leftFrom(day);
      if (count && !(await confirmDialog({ titleKey: "sync.activities.fetch_confirm.title", messageKey: wording("sync.activities.fetch_confirm.message"),
        params: { count, date: fmtDate(day), minutes: Math.max(1, Math.round((count * SECONDS_A_RUN) / 60)) }, confirmKey: "sync.activities.fetch_button" }))) return;
      await readFrom("backfill", fetchFrom);
    };
    const fetchButton = go("fetch-details", "sync.activities.fetch_button", fetchAll);
    fetchButton.textContent = fetchLabel();
    const relabel = () => { fetchButton.textContent = fetchLabel(); };
    fetchFrom.input.addEventListener("input", relabel);
    fetchFrom.input.addEventListener("change", relabel);
    render(section,
      h("h2", null, t("sync.activities.title")),
      h("p", { class: "small muted" }, t(wording("sync.activities.help"))),
      h("p", { class: "small", dataset: { role: "no-position" } }, t("sync.activities.no_position")),
      h("p", { class: "small", dataset: { role: "last-read" } }, h("strong", null, `${t("sync.activities.last_read")}: `),
        st && st.last_activities_read ? t("sync.activities.read_to", { date: fmtDate(st.last_activities_read) }) : t("sync.activities.never")),
      h("div", { class: "row" }, go("read-now", "activities.read", () => readActivities().then(draw), { kind: "primary" })),
      field({ labelKey: "sync.activities.again_from", path: "activities_again", helpKey: wording("sync.activities.again_help"),
        control: { el: h("span", { class: "row tight act-date" }, again.el, go("read-again", "sync.activities.again_button", () => readFrom("new", again))), input: again.input, get: again.get, set: again.set, valid: () => true } }),
      field({ labelKey: "sync.activities.fetch_from", path: "activities_fetch", helpKey: wording("sync.activities.fetch_help"),
        control: { el: h("span", { class: "row tight act-date" }, fetchFrom.el, fetchButton), input: fetchFrom.input, get: fetchFrom.get, set: fetchFrom.set, valid: () => true } }),
      h("p", { class: "small", dataset: { role: "without-detail" } }, missing ? t(wording("sync.activities.without_detail"), { count: missing }) : t(wording("sync.activities.all_detail"))),
      h("h3", null, t("sync.activities.forget_title")),
      h("p", { class: "small muted" }, t(wording("sync.activities.forget_help"))),
      h("div", { class: "row" }, h("button", { type: "button", class: "btn danger", dataset: { action: "forget-details" }, disabled: state.readOnly || isReading(),
        onclick: async () => { if (await forgetDetails()) draw(); } }, t("activities.forget.button"))));
  };
  // the status (last read, runs without detail) is the shell's: read it fresh when the panel opens, and draw again when
  // it changes (the "garmin" event), a read starts or ends, or the window turns read-only
  const offs = [on("garmin", () => draw()), onReadingChange(() => draw()), on("readonly", () => draw())];
  draw();
  refreshGarminPending().catch(() => {});
  return { draw, unmount() { gone = true; offs.forEach((off) => off()); } };
}
