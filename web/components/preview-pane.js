// The preview pane: renders POST /api/preview/workout or /api/preview/set (name, type, fills, steps, issues).
// Frozen after WP5. The browser computes nothing: every value shown here comes from the engine
// (docs/architecture.md#the-parts).
//
// const pane = previewPane({kind: "workout", typeLookup, onIssues});
// pane.update({workout: "wo_vo2", km: 13, overrides, removed, added, local_blocks, halfway, date})  // debounced
// A day that can't be built answers 422 with issues (D-W54): the pane lists them and calls onIssues(issues) so the
// editor can show them at its fields (showIssues from fields.js).

import { h, render, debounce } from "./dom.js";
import { t, fmtKm, fmtDuration } from "../i18n.js";
import * as api from "../api.js";
import { typeChip } from "./chips.js";
import { issueList } from "./issues.js";
import { sportUI, showsKm } from "../sports/index.js";
import { sportInfo } from "../state.js";

const STEP_CLASS = { warmup: "wu", interval: "int", recovery: "rec", rest: "rec", cooldown: "cd", other: "int" };

function notesOf(norm) {
  if (!norm) return [];
  if (norm.kind === "repeat") return (norm.steps || []).flatMap(notesOf);
  return norm.note ? [norm.note] : [];
}

/** A step's km and time, the time first for what is sized by time. */
function meta(s, sport, timed) {
  const bits = [showsKm(sport, s.km) && (s.km > 0 || !s.sec) ? fmtKm(s.km) : null, fmtDuration(s.sec)].filter(Boolean);
  return (timed ? bits.reverse() : bits).join(" · ");
}

/** The steps list: one row per piece of the engine's summary (PreviewStep), repeats marked. `sport` (default: the default
 *  sport) and `res` (the whole preview answer) let the sport add a line under a step (web/sports/index.js preview.step). */
export function stepsList(steps, sport = undefined, res = null, timed = false) {
  const ui = sportUI(sport);
  const own = res && ui.preview.list(res, steps);
  if (own) return own;
  return h("ol", { class: "steps" }, (steps || []).map((s) => {
    const extra = ui.preview.step(s, res);
    const norm = s.norm || {};
    const cls = norm.kind === "repeat" ? "rep" : (STEP_CLASS[norm.step_type] || "");
    const notes = [...new Set(notesOf(norm))];
    return h("li", { class: cls },
      h("div", { class: "step-line" },
        h("span", { class: "step-text" }, s.text),
        // a step measured by time only (a sport without distance) has no km to show
        h("span", { class: "step-meta muted small" }, meta(s, sport, timed))),
      notes.length ? h("div", { class: "small muted step-notes" }, notes.join(" · ")) : null,
      extra ? h("div", { class: "small step-extra" }, extra) : null);
  }));
}

/**
 * previewPane({kind: "workout" | "set", titleKey (default preview.title), typeLookup(key) -> {name, color},
 * onIssues(issues, error), debounceMs = 250, emptyKey, sport() -> the item's sport (its words and its own lines)})
 * -> {el, update(body), now(body), clear(), last}
 */
export function previewPane(o = {}) {
  const kind = o.kind || "workout";
  const body = h("div", { class: "preview-body" }, o.emptyKey ? h("p", { class: "muted small" }, t(o.emptyKey)) : null);
  const el = h("section", { class: "preview-pane", "aria-live": "polite", "aria-busy": "false" },
    h("h3", null, t(o.titleKey || "preview.title")),
    h("div", { class: "preview" }, body),
    h("p", { class: "small muted" }, t("preview.computed_by_engine")));
  let seq = 0;
  let controller = null;
  const pane = { el, last: null };

  const show = (res, req = {}) => {
    pane.last = res;
    const sport = o.sport ? o.sport() : undefined;
    // a sport sized by time first, previewed without a km: minutes rather than km
    const timed = sportInfo(sport).size_kinds[0] === "time" && !req.km;
    const meta = [];
    if (kind === "workout") {
      const tp = o.typeLookup ? o.typeLookup(res.type) : null;
      if (tp) meta.push(typeChip({ color: tp.color, text: tp.name || res.type }));
      const bits = [];
      if (res.est_duration_sec) bits.push(t("preview.duration", { value: fmtDuration(res.est_duration_sec) }));
      if (res.fills && res.fills.length) bits.push(t("preview.fills_value", { value: res.fills.map((f) => (f.sec && (timed || !(f.km > 0)) ? fmtDuration(f.sec) : fmtKm(f.km))).join(" + ") }));
      meta.push(h("span", { class: "small muted" }, bits.join(" · ")));
    } else {
      const sec = (res.steps || []).reduce((n, s) => n + (s.sec || 0), 0);
      meta.push(h("span", { class: "small muted" }, t("preview.set_km", { value: timed && sec ? fmtDuration(sec) : fmtKm(res.km) })));
    }
    render(body,
      h("div", { class: "name" }, res.name),
      h("div", { class: "row preview-meta" }, meta),
      res.extras ? h("p", { class: "small muted" }, t("preview.extras", { extras: res.extras.trim() })) : null,
      res.edited ? h("p", { class: "small muted" }, t(sportUI(sport).words.edited)) : null,
      stepsList(res.steps, sport, res, timed),
      res.issues && res.issues.length ? issueList(res.issues, { compact: true }) : null);
    if (o.onIssues) o.onIssues(res.issues || [], null);
  };

  const fail = (err) => {
    pane.last = null;
    if (err.kind === "invalid" || err.kind === "conflict" || err.kind === "not_found") {
      err.handled = true;
      render(body, h("p", { class: "field-issue" }, t("preview.cannot_build")), issueList(err.issues.length ? err.issues : [{ severity: "error", where: {}, message: err.error }], { compact: true }));
      if (o.onIssues) o.onIssues(err.issues, err);
    } else {
      render(body, h("p", { class: "field-issue" }, t("preview.failed")));
    }
  };

  pane.now = async (req) => {
    pane.update.cancel();                                  // an older request still waiting must not follow this one
    const mine = ++seq;
    if (controller) controller.abort();
    controller = new AbortController();
    el.setAttribute("aria-busy", "true");
    el.classList.add("loading");
    try {
      const res = await api.post(kind === "set" ? "/api/preview/set" : "/api/preview/workout", req, { expectIssues: true, signal: controller.signal });
      if (mine === seq) show(res, req);
    } catch (err) {
      if (err && err.name === "AbortError") return;
      if (mine === seq) fail(err);
    } finally {
      if (mine === seq) { el.setAttribute("aria-busy", "false"); el.classList.remove("loading"); }
    }
  };
  pane.update = debounce(pane.now, o.debounceMs ?? 250);
  pane.clear = () => { seq++; pane.last = null; render(body, o.emptyKey ? h("p", { class: "muted small" }, t(o.emptyKey)) : null); };
  return pane;
}
