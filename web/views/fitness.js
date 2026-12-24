// Max HR log and race-time predictor (docs/planned-vs-done.md#max-hr-log, #fitness-tools; D-W340..D-W352): two wide
// dialogs opened from Profile (Heart rate -> "Max HR seen…", Recent races -> "Predict race times…"). Both read data
// already in the app (the activity cache and the workspace: GET /api/fitness/max-hr, POST /api/fitness/predict) and
// compute nothing here: the answers come ready (times in seconds, flags as coded texts the API layer already
// translates). A value reaches the profile only by a click: "Use as max HR" (POST /api/fitness/use-max-hr from today,
// or from a date as a QoL-16 planned change), "Add to recent races" (POST /api/fitness/add-race), "Use for paces…" (the
// existing Compare pace methods, fed with the effort). The profile view passes what only it owns (the impact call, the
// change dialog, the pace methods dialog) as `ctx`.

import { h, render } from "../components/dom.js";
import { t, has, fmtDate, fmtKm, fmtNumber, paceUnitLabel, isoDate } from "../i18n.js";
import * as api from "../api.js";
import { state } from "../state.js";
import { paceText, isImperial } from "../units.js";
import { segmented, textInput, paceInput, raceDistanceInput } from "../components/inputs.js";
import { openDialog, toast } from "../components/dialog.js";
import { addDays } from "./pace-history.js";

const FLAGGED = ["jump", "short", "cadence", "early", "above"];
const ro = () => !!state.readOnly;

/** Seconds as "m:ss" or "h:mm:ss" (whole seconds). */
export function clock(sec) {
  if (sec === null || sec === undefined || !Number.isFinite(Number(sec))) return "";
  const s = Math.round(Number(sec));
  const hh = Math.floor(s / 3600);
  const mm = Math.floor((s % 3600) / 60);
  const ss = String(s % 60).padStart(2, "0");
  return hh ? `${hh}:${String(mm).padStart(2, "0")}:${ss}` : `${mm}:${ss}`;
}

/** The name of a distance: a race by its name (5K, half marathon…), "3K", "mile", else the distance in the display units. */
function distLabel(km, key) {
  if (["5k", "10k", "half", "marathon"].includes(key)) return t(`units.race.${key}`);
  if (key === "3k" || key === "mile") return t(`tools.predict.dist_${key}`);
  return fmtKm(km, 2);
}

/** An API error of a write or read of these dialogs, shown as a toast (the API's own text, already in the UI language). */
function refused(e) {
  if (e && e.kind === "invalid") { e.handled = true; toast(e.error, { kind: "error" }); return true; }
  return false;
}

function loadingBox() { return h("p", { class: "small muted" }, t("common.loading")); }

/** "Nothing read from Garmin yet" with the way to read: a link to Sync -> Garmin -> Logbook (closes the dialog). */
function logbookLink(close) {
  return h("a", { href: "#/sync?tab=logbook", dataset: { role: "logbook-link" }, onclick: () => close() }, t("sync.tab.logbook"));
}

// ============================================================================= Max HR seen
/** ctx: {profile(): the profile now, impactOf(profile): /api/impact answer or null, sport: whose activities}. A sport with
 *  a max of its own gives setMax(profile, value) and `words`: the key prefix of the texts it says its own way. */
export async function openMaxHr(ctx) {
  const words = (key) => (ctx.words && has(`${ctx.words}${key}`) ? `${ctx.words}${key}` : `tools.maxhr.${key}`);
  const say = (key, params) => t(words(key), params);
  let win = "12m";
  let sortBy = "date";
  let showAll = false;
  let data = null;
  const box = h("div", { dataset: { role: "maxhr" } }, loadingBox());
  let dlg = null;
  const close = () => dlg && dlg.close(true);

  const periodText = () => say(`period.${win}`);
  const load = async () => {
    try { data = await api.get("/api/fitness/max-hr", { query: { window: win, sport: ctx.sport }, expectIssues: true }); } catch (e) {
      if (!refused(e)) throw e;
      return;
    }
    draw();
  };

  const mark = async (row, value) => {
    try { await api.put(`/api/fitness/hr-marks/${row.id}`, { mark: value }, { expectIssues: true }); } catch (e) {
      if (!refused(e)) throw e;
      return;
    }
    await load();
  };

  /** The small confirm of "Use as max HR": the value, the impact line and Apply from today / from a date. */
  const confirmUse = async (id, value, date, name) => {
    const today = isoDate(new Date());
    let from = "today";
    const dateIn = textInput({ type: "date", value: addDays(today, 1), ariaKey: "profile.history.date" });
    dateIn.input.min = today;
    dateIn.el.hidden = true;
    const impact = h("p", { class: "small callout", dataset: { role: "use-impact" }, "aria-live": "polite" }, "…");
    const seg = segmented({
      ariaKey: "profile.history.apply_from", value: from,
      options: [{ value: "today", label: t("profile.history.apply_today") }, { value: "date", label: t("profile.history.apply_date") }],
      onChange: (v) => { from = v; dateIn.el.hidden = v !== "date"; showImpact(); },
    });
    const showImpact = async () => {
      if (from === "date") { render(impact, say("impact_date")); return; }
      const next = ctx.profile();
      if (ctx.setMax) ctx.setMax(next, value); else next.hr = { ...(next.hr || {}), max: value };
      const imp = await ctx.impactOf(next);
      if (from !== "today") return;
      render(impact, imp && imp.future_days ? say("impact", { future: imp.future_days, on_garmin: imp.on_garmin }) : say("impact_none"));
    };
    const body = h("div", { dataset: { role: "use-confirm" } },
      h("p", null, say("confirm_text", { bpm: value, date: fmtDate(date, "long"), name: name || "" })),
      h("p", { class: "row tight" }, h("span", { class: "small" }, t("profile.history.apply_from")), seg.el, dateIn.el),
      impact);
    const asking = openDialog({
      title: say("confirm_title", { bpm: value }), body,
      actions: [{ labelKey: "common.cancel", value: false }, { label: say("use"), value: true, kind: "primary" }],
    });
    showImpact();
    if (await asking !== true) return;
    // Review m5: both choices go through the route, so "never lower than the max in force on that date", the source
    // and the merge into a change already on that date are checked in one place; a date is a QoL-16 planned change.
    const when = from === "date" && dateIn.get() && dateIn.get() > today ? dateIn.get() : null;
    const body2 = { activity_id: id, ...(when ? { from: when } : {}), ...(ctx.sport ? { sport: ctx.sport } : {}) };
    try { await api.post("/api/fitness/use-max-hr", body2, { expectIssues: true }); } catch (e) {
      if (!refused(e)) throw e;
      return;
    }
    toast(when ? say("done_date", { bpm: value, date: fmtDate(when, "long") }) : say("done", { bpm: value }), { kind: "ok" });
    close();
  };

  const sourceText = (src) => {
    if (!src) return t("profile.methods.typed");
    if (src.method === "max_hr_log") return t("tools.maxhr.src_log", { date: src.date ? fmtDate(src.date, "short") : "" });
    return has(`profile.methods.${src.method}`) ? t(`profile.methods.${src.method}`) : String(src.method);
  };

  const headline = () => {
    const hl = data.headline || {};
    const best = hl.best;
    const prof = data.profile || {};
    const parts = [];
    if (!data.read) {
      parts.push(h("p", { class: "callout", dataset: { role: "not-read" } }, say("not_read"), " ", logbookLink(close)));
      return parts;
    }
    const profLine = prof.max ? say(prof.shared ? "profile_shared" : "profile_line", { bpm: prof.max, source: sourceText(prof.source) }) : say("profile_none");
    if (best) {
      parts.push(h("p", { class: "maxhr-headline", dataset: { role: "headline" } },
        h("b", null, say("headline", { period: periodText(), bpm: best.held_peak ?? best.max_hr })),
        " ", h("span", { class: "muted" }, `(${fmtDate(best.date, "short")}${best.name ? ` · ${best.name}` : ""})`),
        h("span", { class: "maxhr-profile muted", dataset: { role: "profile-value" } }, profLine)));
    } else {
      parts.push(h("p", { class: "maxhr-headline", dataset: { role: "headline" } }, say("headline_none", { period: periodText() }),
        h("span", { class: "maxhr-profile muted", dataset: { role: "profile-value" } }, profLine)));
    }
    if (hl.unchecked) {
      parts.push(h("p", { class: "small muted", dataset: { role: "unchecked" } }, t("tools.maxhr.unchecked", { bpm: hl.unchecked.max_hr, date: fmtDate(hl.unchecked.date, "short") }), " ",
        t("tools.maxhr.fetch_help"), " ", logbookLink(close)));
    }
    if (data.offer) {
      parts.push(h("p", { class: "row" },
        h("button", { type: "button", class: "btn primary small", dataset: { action: "use-max-hr" }, disabled: ro(),
          onclick: () => confirmUse(data.offer.activity_id, data.offer.value, data.offer.date, (best && best.name) || "") },
        say("use_value", { bpm: data.offer.value }))));
    } else if (best && prof.shared && best.held_peak < prof.max) {
      parts.push(h("p", { class: "small callout", dataset: { role: "shared-max" } }, say("shared_below", { shared: prof.max, bpm: best.held_peak })));
    } else if (best && hl.close === false) {
      parts.push(h("p", { class: "small muted callout", dataset: { role: "below" } },
        say("far_below", { bpm: best.held_peak ?? best.max_hr, below: hl.below_by ?? "", period: periodText() })));
    } else if (best) {
      parts.push(h("p", { class: "small muted", dataset: { role: "near" } }, say("near", { bpm: best.held_peak ?? best.max_hr })));
    }
    return parts;
  };

  const rowFlag = (r) => {
    if (r.flag === "no_detail") return h("span", { class: "muted" }, r.flag_text || t("tools.maxhr.no_detail"));
    if (r.mark === "real") return h("span", { class: "ok-text" }, t("tools.maxhr.marked_real"));
    if (r.mark === "spike") return h("span", { class: "warn-text" }, t("tools.maxhr.marked_spike"));
    if (r.flag) return h("span", { class: "warn-text", dataset: { flag: r.flag } }, r.flag_text || r.flag);
    return h("span", { class: "muted" }, r.detail ? "—" : "");
  };

  const rowActions = (r) => {
    const out = [];
    if (r.can_use) {
      out.push(h("button", { type: "button", class: "btn small", dataset: { action: "use-row" }, disabled: ro(), onclick: () => confirmUse(r.id, r.value, r.date, r.name) }, t("tools.maxhr.use_row")));
    }
    if (r.detail) {
      if (r.mark) out.push(h("button", { type: "button", class: "btn small", dataset: { action: "clear-mark" }, disabled: ro(), onclick: () => mark(r, null) }, t("tools.maxhr.mark_clear")));
      else if (FLAGGED.includes(r.flag)) out.push(h("button", { type: "button", class: "btn small", dataset: { action: "mark-real" }, disabled: ro(), onclick: () => mark(r, "real") }, t("tools.maxhr.mark_real")));
      else out.push(h("button", { type: "button", class: "btn small", dataset: { action: "mark-spike" }, disabled: ro(), onclick: () => mark(r, "spike") }, t("tools.maxhr.mark_spike")));
    }
    return out;
  };

  const table = () => {
    let rows = data.rows.filter((r) => showAll || r.shown);
    if (sortBy === "max") rows = [...rows].sort((a, b) => (b.max_hr || 0) - (a.max_hr || 0));
    if (!rows.length) return h("p", { class: "small muted", dataset: { role: "empty" } }, say("empty"));
    const sortBtn = (key, label) => h("button", { type: "button", class: ["linkish", sortBy === key && "on"], dataset: { sort: key }, "aria-pressed": sortBy === key ? "true" : "false",
      onclick: () => { sortBy = key; draw(); } }, label);
    return h("div", { class: "scroll-x" }, h("table", { class: "small maxhr-table", dataset: { role: "maxhr-table" } },
      h("thead", null, h("tr", null, h("th", null, sortBtn("date", t("tools.maxhr.col.date"))), h("th", null, t("tools.maxhr.col.session")), h("th", { class: "num" }, t("tools.maxhr.col.distance")),
        h("th", { class: "num" }, t("tools.maxhr.col.time")), h("th", { class: "num" }, sortBtn("max", t("tools.maxhr.col.max"))), h("th", { class: "num" }, t("tools.maxhr.col.held")),
        h("th", null, t("tools.maxhr.col.context")), h("th", null, t("tools.maxhr.col.flag")), h("th", null))),
      h("tbody", null, rows.map((r) => h("tr", { dataset: { activity: String(r.id), flag: r.flag || "", clean: r.clean ? "1" : "0" } },
        h("td", { class: "nowrap" }, fmtDate(r.date, "short")),
        h("td", { class: "maxhr-name", title: r.name || "" }, r.name || ""),
        h("td", { class: "num" }, fmtKm((r.distance_m || 0) / 1000, 1)),
        h("td", { class: "num" }, clock(r.duration_s)),
        h("td", { class: "num" }, r.max_hr ?? "—"),
        h("td", { class: "num" }, r.held_peak ?? "—"),
        h("td", null, t(`tools.maxhr.context.${r.context}`)),
        h("td", null, rowFlag(r)),
        h("td", { class: "maxhr-actions" }, rowActions(r)))))));
  };

  const draw = () => {
    const hidden = data.rows.filter((r) => !r.shown).length;
    const winSeg = segmented({
      ariaKey: "tools.maxhr.window", value: win,
      options: ["12m", "8w", "all"].map((v) => ({ value: v, label: t(`tools.maxhr.window_${v}`) })),
      onChange: (v) => { win = v; showAll = false; load(); },
    });
    render(box,
      h("div", { class: "row tools-bar" }, h("span", { class: "small" }, t("tools.maxhr.window")), winSeg.el),
      headline(),
      ctx.words ? null : h("details", { class: "small", dataset: { role: "howto" } }, h("summary", null, t("tools.maxhr.howto_title")),
        h("p", null, t("tools.maxhr.howto_1")), h("p", null, t("tools.maxhr.howto_2"))),
      data.read ? [table(),
        hidden ? h("p", { class: "row" }, h("button", { type: "button", class: "btn small", dataset: { action: "show-all-runs" }, onclick: () => { showAll = !showAll; draw(); } },
          showAll ? say("show_fewer") : say("show_all", { count: data.rows.length }))) : null] : null);
  };

  dlg = openDialog({ titleKey: words("title"), body: box, wide: true, actions: [{ labelKey: "common.close", value: true }], onOpen: (d) => d.classList.add("tools-dialog") });
  load();
  return dlg;
}

// ============================================================================= Predict race times
/** ctx: {compare(raceResults): the Compare pace methods dialog fed with these results; sport: whose races, the default
 *  sport's when left out}. */
export async function openPredict(ctx) {
  let data = null;
  let picked = null;                // effort ids ticked (null: the default); two = their average
  let typed = null;                 // {distance_km, time, date}: a time typed in "Try a time"
  let goal = null;                  // {distance_km?, time}
  let showAllEfforts = false;
  const box = h("div", { dataset: { role: "predict" } }, loadingBox());
  let dlg = null;
  const close = () => dlg && dlg.close(true);
  let addBtn = null; let pacesBtn = null;

  const request = () => {
    const body = ctx.sport ? { sport: ctx.sport } : {};
    if (typed) body.effort = typed;
    else if (picked && picked.length === 2) body.average = picked;
    else if (picked && picked.length === 1) body.effort = picked[0];
    if (goal) body.goal = goal;
    return body;
  };
  const load = async () => {
    try { data = await api.post("/api/fitness/predict", request(), { expectIssues: true }); } catch (e) {
      if (!refused(e)) throw e;
      if (goal) { goal = null; load(); }
      return;
    }
    if (picked === null) picked = (data.used || []).filter((id) => !String(id).startsWith("typed:body"));
    draw();
  };

  const usedEfforts = () => (data.used || []).map((id) => (data.efforts || []).find((e) => e.id === id) || (data.based_on && data.based_on.id === id ? data.based_on : null)).filter(Boolean);

  const effortName = (e) => {
    const d = distLabel(e.distance_km, e.distance_key);
    if (e.kind === "segment") return t("tools.predict.kind_segment", { dist: d });
    if (e.kind === "lap") return t("tools.predict.kind_lap", { dist: d });
    return t(`tools.predict.kind_${e.kind}`, { dist: d });
  };

  const effortRows = () => {
    const usedIds = new Set(data.used || []);
    let list = (data.efforts || []).filter((e) => usedIds.has(e.id) || !(["segment", "lap"].includes(e.kind) && (e.distance_key === (isImperial() ? "1k" : "mile"))));
    const all = list.length;
    const shownCount = 5;
    const more = all - shownCount;
    if (!showAllEfforts && more > 0) {
      const keep = list.slice(0, shownCount);
      list.filter((e) => usedIds.has(e.id) && !keep.includes(e)).forEach((e) => keep.push(e));
      list = keep;
    }
    const toggle = (e, on) => {
      let ids = (picked || []).filter((x) => x !== e.id);
      if (on) { ids = [...ids, e.id]; if (ids.length > 2) ids = ids.slice(-2); }
      picked = ids.length ? ids : null;
      typed = null;
      load();
    };
    const tbl = h("div", { class: "scroll-x" }, h("table", { class: "small predict-efforts", dataset: { role: "efforts" } },
      h("thead", null, h("tr", null, h("th", null), h("th", null, t("tools.predict.col.effort")), h("th", null, t("tools.predict.col.date")), h("th", { class: "num" }, t("tools.predict.col.time")),
        h("th", { class: "num" }, `${t("tools.predict.col.pace")} ${paceUnitLabel()}`), h("th", { class: "num" }, t("tools.predict.col.avg_hr")), h("th", { class: "num" }, t("tools.predict.col.vdot")))),
      h("tbody", null, list.map((e) => {
        const on = usedIds.has(e.id);
        const cb = h("input", { type: "checkbox", checked: on, "aria-label": t("tools.predict.use_effort", { name: effortName(e) }), dataset: { effort: e.id }, onchange: (ev) => toggle(e, ev.currentTarget.checked) });
        return h("tr", { dataset: { effort: e.id, kind: e.kind, used: on ? "1" : "0" }, class: on ? "picked" : null },
          h("td", null, cb), h("td", null, effortName(e), e.name && (e.kind === "segment" || e.kind === "lap") ? h("span", { class: "small muted" }, ` · ${e.name}`) : null),
          h("td", { class: "nowrap" }, e.date ? fmtDate(e.date, "short") : "—"), h("td", { class: "num" }, clock(e.seconds)),
          h("td", { class: "num" }, paceText(e.s_per_km)), h("td", { class: "num" }, e.avg_hr ?? "—"), h("td", { class: "num" }, fmtNumber(e.vdot, 1)));
      }))));
    return h("div", null, tbl, more > 0 ? h("p", { class: "row" }, h("button", { type: "button", class: "btn small", dataset: { action: "show-all-efforts" },
      onclick: () => { showAllEfforts = !showAllEfforts; draw(); } }, showAllEfforts ? t("tools.predict.show_fewer") : t("tools.predict.show_all", { count: all }))) : null);
  };
  
  const basedOn = () => {
    const used = usedEfforts();
    if (!used.length) return null;
    const text = used.length === 2
      ? t("tools.predict.based_on_two", { a: `${distLabel(used[0].distance_km, used[0].distance_key)} ${clock(used[0].seconds)}`, b: `${distLabel(used[1].distance_km, used[1].distance_key)} ${clock(used[1].seconds)}` })
      : t("tools.predict.based_on", { effort: effortName(used[0]), time: clock(used[0].seconds), date: used[0].date ? fmtDate(used[0].date, "long") : t("tools.predict.no_date"), vdot: fmtNumber(used[0].vdot, 1) });
    const today = isoDate(new Date());
    const old = used.find((e) => e.date && e.date < addDays(today, -56));
    const weeks = old ? Math.round((new Date(today) - new Date(old.date)) / (7 * 86400000)) : 0;
    const seg = used.some((e) => e.kind === "segment" || e.kind === "lap");
    return h("div", { dataset: { role: "based-on" } }, h("p", null, h("b", null, text)),
      old ? h("p", { class: "small muted" }, t("tools.predict.old", { weeks })) : null,
      seg ? h("p", { class: "small muted" }, t("tools.predict.segment_note")) : null);
  };

  const predictTable = () => {
    const tb = data.table;
    if (!tb) return null;
    const g = data.goal;
    const nxt = data.next_race;
    const anyNote = Object.values(tb).some((r) => r.marathon_note);
    const head = h("tr", null, h("th", null, t("tools.predict.col.distance")), h("th", { class: "num" }, t("tools.predict.col.predicted")), h("th", { class: "num" }, t("tools.predict.col.range")),
      h("th", { class: "num" }, `${t("tools.predict.col.pace")} ${paceUnitLabel()}`), h("th", { class: "num" }, t("tools.predict.col.riegel")), h("th", { class: "num" }, t("tools.predict.col.cameron")),
      g ? h("th", { class: "num", dataset: { col: "goal" } }, t("tools.predict.col.goal")) : null);
    const body = (data.order || Object.keys(tb)).map((key) => {
      const r = tb[key];
      const isNext = nxt && nxt.distance_key === key;
      return h("tr", { dataset: { distance: key }, class: [isNext && "next-race", r.own && "own"] },
        h("th", { scope: "row" }, distLabel(r.distance_km, key), r.marathon_note ? h("sup", null, "1") : null,
          isNext ? h("div", { class: "small muted", dataset: { role: "next-race" } }, t("tools.predict.next_race", { dist: distLabel(nxt.distance_km, key), date: fmtDate(nxt.date, "short") })) : null),
        h("td", { class: "num" }, h("b", null, clock(r.daniels)), r.own ? h("div", { class: "small muted" }, t("tools.predict.own")) : null),
        h("td", { class: "num muted" }, r.own ? "—" : `${clock(r.low)}–${clock(r.high)}`),
        h("td", { class: "num" }, paceText(r.s_per_km)),
        h("td", { class: "num muted" }, clock(r.riegel)), h("td", { class: "num muted" }, clock(r.cameron)),
        g ? h("td", { class: "num", dataset: { goal: key } }, g.times && g.times[key] !== undefined ? clock(g.times[key]) : "—") : null);
    });
    return h("div", null, h("div", { class: "scroll-x" }, h("table", { class: "small predict-table", dataset: { role: "predict-table" } }, h("thead", null, head), h("tbody", null, body))),
      anyNote ? h("p", { class: "small muted", dataset: { role: "marathon-note" } }, h("sup", null, "1"), " ", t("tools.predict.marathon_note")) : null);
  };

  const goalSection = () => {
    const nxt = data.next_race;
    const dist = raceDistanceInput({ value: goal && goal.distance_km ? goal.distance_km : (nxt ? nxt.distance_km : 5), ariaKey: "tools.predict.goal_distance" });
    const time = paceInput({ hours: true, value: goal ? goal.time : null, ariaKey: "tools.predict.goal_time", allowEmpty: true });
    const go = () => {
      const tm = time.get(); const d = dist.get();
      if (!tm || d === undefined) { toast(t("tools.predict.goal_need"), { kind: "warn" }); return; }
      goal = { distance_km: d || undefined, time: tm };
      load();
    };
    const g = data.goal;
    let line = null;
    if (g) {
      const d = distLabel(g.distance_km, g.distance_key);
      let gap = "";
      if (g.gap_s !== null && g.gap_s !== undefined) {
        const s = Math.abs(Math.round(g.gap_s));
        gap = s < 2 ? t("tools.predict.gap_same") : g.gap_s > 0 ? t("tools.predict.gap_faster", { time: clock(s) }) : t("tools.predict.gap_slower", { time: clock(s) });
      }
      line = h("p", { class: "callout small", dataset: { role: "goal-line" } }, t("tools.predict.goal_line", { time: g.time, dist: d, vdot: fmtNumber(g.vdot, 1) }), " ", gap);
    }
    return h("div", { class: "predict-goal", dataset: { role: "goal" } },
      h("h3", null, t("tools.predict.goal")),
      h("div", { class: "row tight" }, dist.el, time.el,
        h("button", { type: "button", class: "btn small", dataset: { action: "check-goal" }, onclick: go }, t("tools.predict.goal_check")),
        g ? h("button", { type: "button", class: "btn small", dataset: { action: "clear-goal" }, onclick: () => { goal = null; load(); } }, t("tools.predict.goal_clear")) : null),
      line);
  };

  const tryTime = () => {
    const dist = raceDistanceInput({ value: typed ? typed.distance_km : 5, ariaKey: "tools.predict.try_distance" });
    const time = paceInput({ hours: true, value: typed ? typed.time : null, ariaKey: "tools.predict.try_time", allowEmpty: true });
    const date = textInput({ type: "date", value: (typed && typed.date) || "", ariaKey: "tools.predict.try_date" });
    const go = () => {
      const tm = time.get(); const d = dist.get();
      if (!tm || !d) { toast(t("profile.races.need_both"), { kind: "warn" }); return; }
      typed = { distance_km: d, time: tm, ...(date.get() ? { date: date.get() } : {}) };
      load();
    };
    return h("details", { class: "small", dataset: { role: "try-time" }, open: !!typed }, h("summary", null, t("tools.predict.try_title")),
      h("div", { class: "row tight" }, dist.el, time.el, date.el,
        h("button", { type: "button", class: "btn small", dataset: { action: "try-time" }, onclick: go }, t("tools.predict.try_go")),
        typed ? h("button", { type: "button", class: "btn small", dataset: { action: "try-clear" }, onclick: () => { typed = null; picked = null; load(); } }, t("tools.predict.try_clear")) : null));
  };

  const addRace = async (e) => {
    try { await api.post("/api/fitness/add-race", { effort: e.id, ...(ctx.sport ? { sport: ctx.sport } : {}) }, { expectIssues: true }); } catch (err) {
      if (!refused(err)) throw err;
      return;
    }
    toast(t("tools.predict.added"), { kind: "ok" });
    picked = null; typed = null;
    await load();
  };

  const usePaces = () => {
    const used = usedEfforts();
    if (!used.length) return;
    close();
    ctx.compare(used.map((e) => ({ distance_km: e.distance_km, time: e.time || clock(e.seconds), date: e.date || null })));
  };

  const draw = () => {
    const used = usedEfforts();
    const efforts = data.efforts || [];
    const single = used.length === 1 ? used[0] : null;
    if (addBtn) {
      addBtn.disabled = ro() || !(single && single.addable);
      addBtn.hidden = !(single && single.addable);
      addBtn.onclick = () => addRace(single);
    }
    if (pacesBtn) pacesBtn.disabled = !used.length;
    if (!data.read && !efforts.length) {
      render(box, h("p", { class: "callout", dataset: { role: "not-read" } }, t("tools.predict.not_read"), " ", logbookLink(close)), tryTime());
      return;
    }
    render(box,
      !data.read ? h("p", { class: "small muted callout", dataset: { role: "not-read" } }, t("tools.predict.not_read"), " ", logbookLink(close)) : null,
      efforts.length || typed ? null : h("p", { class: "small muted", dataset: { role: "no-efforts" } }, t("tools.predict.none")),
      efforts.length && !data.table ? h("p", { class: "small muted callout", dataset: { role: "no-default" } }, t("tools.predict.no_default")) : null,
      basedOn(),
      predictTable(),
      goalSection(),
      efforts.length ? [h("h3", null, t("tools.predict.efforts")), h("p", { class: "small muted" }, t("tools.predict.efforts_help")), effortRows()] : null,
      tryTime());
  };

  dlg = openDialog({
    titleKey: "tools.predict.title", body: box, wide: true,
    actions: [{ labelKey: "common.close", value: true }],
    onOpen: (d) => {
      d.classList.add("tools-dialog");
      const foot = d.querySelector("footer");
      addBtn = h("button", { type: "button", class: "btn", dataset: { action: "add-to-races" }, hidden: true }, t("tools.predict.add"));
      pacesBtn = h("button", { type: "button", class: "btn primary", dataset: { action: "use-for-paces" }, disabled: true, onclick: () => usePaces() }, t("tools.predict.use_paces"));
      foot.prepend(addBtn);
      foot.append(pacesBtn);
    },
  });
  load();
  return dlg;
}
