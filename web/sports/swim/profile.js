// Swimming's box on the Profile (docs/user-guide.md#strength-bike-swim): the CSS (typed per 100 of the pool's unit, or
// worked out from a 400 and a 200), the pool, what zones are sent as, and the dated changes of the CSS. Every value
// saves at once through the page's own queue (ctx.save), like the rest of the Profile. The fields are built once and
// only their values follow the profile, so a field being typed in keeps its focus, and a value that couldn't be saved
// stays in its box with what is wrong. The pool isn't dated; changing metres and yards converts nothing, and says so
// before it is saved.

import { h, render, debounce, uid } from "../../components/dom.js";
import { t, fmtDate, isoDate } from "../../i18n.js";
import * as api from "../../api.js";
import { state, on, issuesFor, workoutById, sportOf } from "../../state.js";
import { numberInput, selectInput, segmented, textInput, setLocalIssue } from "../../components/inputs.js";
import { field, showIssues } from "../../components/fields.js";
import { confirmDialog } from "../../components/dialog.js";
import { KEY, PRESETS, POOL_LIMITS, profilePool, profileSwim, poolText, samePool, cssShown, cssStored, cssInRange, cssRange, cssSeconds,
  mmss } from "./data.js";

const present = (v) => v !== null && v !== undefined && v !== "";

/** Set or (null) remove a swim value in the profile about to be saved. `swim: {}` is what clears the stored part (a PUT
 *  without `swim` keeps it). */
function put(p, key, value) {
  p.swim = p.swim || {};
  if (present(value)) p.swim[key] = value; else delete p.swim[key];
}

/** A value typed by hand no longer comes from a test (D-W167). */
function source(p, path, value) {
  const sources = { ...(p.sources || {}) };
  if (value) sources[path] = value; else delete sources[path];
  if (Object.keys(sources).length) p.sources = sources; else delete p.sources;
}

/** The CSS box: what is typed is per 100 of the pool's unit; get() and set() are the stored value, per 100 m.
 *  `unit()` says the unit now. */
export function cssControl({ value = null, unit = () => profilePool().unit, ariaKey = "swim.css.label", onInput, onChange } = {}) {
  let given = value;
  let drawnIn = unit();
  const box = textInput({ value: given === null ? "" : cssShown(given, drawnIn), ariaKey, maxlength: 8, placeholder: "1:47" });
  const { input } = box;
  input.classList.add("num-input");
  const per = h("span", { class: "small muted", dataset: { role: "css-unit" } }, t("swim.css.per", { unit: drawnIn }));
  const get = () => {
    const text = input.value.trim();
    if (!text) return null;
    if (given !== null && text === cssShown(given, unit())) return given;       // untouched: no drift by converting
    const stored = cssStored(text, unit());
    return stored !== null && cssInRange(stored) ? stored : undefined;
  };
  const valid = (quiet) => {
    const good = get() !== undefined;
    if (good || !quiet) setLocalIssue(input, good ? null : t("swim.css.bad", { ...cssRange(unit()), unit: unit() }));
    return good;
  };
  const set = (v) => {
    given = v ?? null;
    drawnIn = unit();
    per.textContent = t("swim.css.per", { unit: drawnIn });
    input.value = given === null ? "" : cssShown(given, drawnIn);
    setLocalIssue(input, null);
  };
  input.addEventListener("input", () => { if (valid(true) && onInput) onInput(get()); });
  input.addEventListener("change", () => { if (valid() && onChange) onChange(get()); });
  input.addEventListener("blur", () => valid());
  return { el: h("span", { class: "row tight sw-css" }, input, per), input, get, set, valid, focus: () => input.focus(), setDisabled: (b) => { input.disabled = !!b; } };
}

/** "From a test": the times of a 400 and a 200 swum all out and the day; the server works the CSS out and nothing is saved
 *  until "Use this CSS". -> {el, button (opens it, in place)} */
function testBox(unit, onUse) {
  const today = isoDate(new Date());
  const time = (name) => textInput({ ariaLabel: `${name} ${unit()}`, placeholder: name === 400 ? "6:46" : "3:12", maxlength: 8 });
  const t400 = time(400);
  const t200 = time(200);
  const date = textInput({ type: "date", value: today, ariaKey: "swim.test.date" });
  date.input.max = today;
  const out = h("p", { class: "callout small", "aria-live": "polite", dataset: { role: "test-result" } });
  const use = h("button", { type: "button", class: "btn small primary", dataset: { action: "use-test" }, disabled: true }, t("swim.test.use"));
  const labels = [h("label", { class: "small inline-field" }), h("label", { class: "small inline-field" })];
  let got = null;                              // the server's answer for what is typed
  let seq = 0;
  const times = () => [t400, t200].map((c) => cssSeconds(c.input.value));
  const look = async () => {
    const mine = ++seq;
    const [a, b] = times();
    got = null;
    use.disabled = true;
    if (a === null || b === null) { out.textContent = t("swim.test.type_times"); return; }
    try {
      const res = await api.post(`/api/sports/${KEY}/from-test`, { times: [mmss(a), mmss(b)], pool: { length: 25, unit: unit() } }, { expectIssues: true });
      if (mine !== seq) return;
      got = res;
      use.disabled = false;
      out.textContent = t("swim.test.result", { value: res.shown, unit: res.unit });
    } catch (e) {
      if (mine !== seq) return;
      if (!(e instanceof api.ApiError)) throw e;
      e.handled = true;
      out.textContent = (e.issues && e.issues[0] && e.issues[0].message) || e.error || t("errors.unknown");
    }
  };
  const later = debounce(look, 250);
  for (const c of [t400, t200]) c.input.addEventListener("input", () => { got = null; use.disabled = true; later(); });
  const take = () => {
    if (!got) return;
    if ((date.get() || "") > today) { setLocalIssue(date.input, t("swim.test.future")); date.input.focus(); return; }
    onUse({ css: got.value, method: got.method, date: date.get() || today });
    el.hidden = true;
    button.setAttribute("aria-expanded", "false");
    for (const c of [t400, t200]) c.input.value = "";
  };
  use.addEventListener("click", take);
  date.input.addEventListener("input", () => setLocalIssue(date.input, null));
  const draw = () => [400, 200].forEach((n, i) => {
    const c = n === 400 ? t400 : t200;
    c.input.setAttribute("aria-label", `${n} ${unit()}`);
    c.input.classList.add("num-input");
    labels[i].replaceChildren(`${n} ${unit()}`, c.el);
  });
  const el = h("div", { class: "sw-test", hidden: true, id: uid("test"), dataset: { role: "from-test", issues: "" } },
    h("p", { class: "small muted" }, t("swim.test.help")),
    h("div", { class: "row sw-test-row" }, labels, h("label", { class: "small inline-field" }, t("swim.test.date"), date.el), use),
    out, h("div", { class: "field-issues" }));
  el.addEventListener("keydown", (ev) => {
    if (ev.key !== "Enter" || ev.target.tagName !== "INPUT") return;
    ev.preventDefault();
    ev.stopPropagation();
    later.cancel();
    look().then(take);
  });
  const button = h("button", { type: "button", class: "btn small", dataset: { action: "from-test" }, "aria-expanded": "false", "aria-controls": el.id,
    onclick: () => {
      el.hidden = !el.hidden;
      button.setAttribute("aria-expanded", String(!el.hidden));
      if (el.hidden) return;
      draw();
      out.textContent = t("swim.test.type_times");
      later.cancel();
      look();
      t400.input.focus();
    } }, t("swim.test.open"));
  return { el, button };
}

/** The dated dialog's CSS box with its "From a test": the test fills the box, and that dialog has its own Save.
 *  `source()` says where the number in the box came from. */
export function datedCss(value, onEvents) {
  const unit = () => profilePool().unit;
  const box = cssControl({ value, unit, ...onEvents });
  let tested = null;
  const test = testBox(unit, (got) => {
    tested = got;
    box.set(got.css);
    if (onEvents.onChange) onEvents.onChange(got.css);
  });
  return { ...box, el: h("div", null, h("span", { class: "row tight" }, box.el, test.button), test.el),
    source: () => (tested && box.get() === tested.css ? { method: tested.method, date: tested.date } : null) };
}

/** The swims a change of the pool's unit would read differently: the sessions to come (and, without any, the workouts) that
 *  are swum in the profile's pool. */
function readDifferently() {
  const ws = state.ws || {};
  const follows = (w) => !!w && sportOf(w) === KEY && !w.pool && !w.open_water;
  const today = isoDate(new Date());
  const sessions = (ws.calendar || []).filter((e) => e.date >= today && !e.frozen && follows(workoutById(e.workout))).length;
  const workouts = (ws.workouts || []).filter(follows).length;
  return sessions ? { key: "swim.pool.confirm_swims", count: sessions } : workouts ? { key: "swim.pool.confirm_workouts", count: workouts } : null;
}

export function mount(el, ctx) {
  const pending = new Map();                 // path -> {text, message, failed}: typed here and not saved

  const callout = h("div", { dataset: { role: "swim-none" } });
  const noteBox = h("div", { dataset: { role: "swim-impact" }, "aria-live": "polite" });
  const historyBox = h("div");
  const unit = () => profilePool(ctx.profile()).unit;

  /** Save; what couldn't be saved stays pending, in its box with why, over later redraws. */
  const keep = async (path, typed, write) => {
    let ok = false;
    let message = "";
    try { ok = await ctx.save(write, { root: el, note: noteBox }); } catch (e) {
      if (e.kind !== "network") throw e;
      e.handled = true;
      message = t("swim.not_saved_retry");
    }
    if (ok) { pending.delete(path); return true; }
    const said = el.querySelector(`[data-field="${path}"] .field-issue:not(.issue-local)`);
    pending.set(path, { text: typed, message: message || (said ? said.textContent : ""), failed: true });
    draw();
    return false;
  };

  // ------------------------------------------------------------------ the CSS
  const css = cssControl({ value: profileSwim(ctx.profile()).css ?? null, unit });
  css.input.addEventListener("input", () => {
    const failed = (pending.get("swim.css") || {}).failed;
    if (css.get() === undefined || failed) pending.set("swim.css", { text: css.input.value, failed }); else pending.delete("swim.css");
  });
  const saveCss = () => {
    if (!css.valid()) return;
    const v = css.get();
    pending.delete("swim.css");
    return keep("swim.css", css.input.value, (p) => { put(p, "css", v); source(p, "swim.css", null); });
  };
  css.input.addEventListener("change", saveCss);
  // a value that failed to save is tried again on leaving the box: typed the same, it makes no "change"
  css.input.addEventListener("blur", () => { if ((pending.get("swim.css") || {}).failed) return saveCss(); });
  // the test's value is saved at once, as everything on this page, with how and when (one Ctrl+Z takes it back)
  const test = testBox(unit, async (got) => {
    pending.delete("swim.css");
    css.set(got.css);
    await keep("swim.css", css.input.value, (p) => { put(p, "css", got.css); source(p, "swim.css", { method: got.method, date: got.date }); });
  });
  const testedBox = h("div", { dataset: { role: "css-source" } });
  const cssField = field({ labelKey: "swim.css.label", path: "swim.css", helpKey: "swim.css.help",
    control: { ...css, el: h("span", { class: "row with-note" }, css.el, test.button) } });

  // ------------------------------------------------------------------ the pool
  const options = [...PRESETS.map((p) => ({ value: poolText(p), label: poolText(p) })), { value: "other", label: t("swim.pool.other") }];
  const choiceOf = (pool) => { const hit = PRESETS.find((p) => samePool(p, pool)); return hit ? poolText(hit) : "other"; };
  const select = selectInput({ ariaKey: "swim.pool.label", value: choiceOf(profilePool(ctx.profile())), options });
  const length = numberInput({ value: profilePool(ctx.profile()).length, ...POOL_LIMITS, step: 0.01, allowEmpty: false, ariaKey: "swim.pool.length" });
  const lengthUnit = selectInput({ ariaKey: "swim.pool.unit", value: profilePool(ctx.profile()).unit, options: ["m", "yd"].map((u) => ({ value: u, label: u })) });
  const other = h("span", { class: "row tight sw-pool-other" }, length.el, lengthUnit.el);
  let choosingOther = false;                 // "Other" is chosen and the profile still has a usual pool

  const savePool = async (pool) => {
    const now = profilePool(ctx.profile());
    if (samePool(now, pool)) return;
    const changed = pool.unit !== now.unit ? readDifferently() : null;
    if (changed) {
      const name = t(`swim.pool.unit_${pool.unit}`);
      const message = `${t(changed.key, { count: changed.count, unit: name })} ${t("swim.pool.confirm_example", { unit: pool.unit })}`;
      if (!await confirmDialog({ titleKey: "swim.pool.confirm_title", message, confirmKey: "swim.pool.change" })) { choosingOther = false; draw(true); return; }
    }
    await keep("swim.pool", "", (p) => put(p, "pool", pool));
    draw(true);
  };
  select.input.addEventListener("change", () => {
    const v = select.get();
    choosingOther = v === "other";
    other.hidden = !choosingOther;
    if (choosingOther) { length.focus(); return; }
    savePool({ ...PRESETS.find((p) => poolText(p) === v) });
  });
  const saveOther = () => { if (length.valid() && typeof length.get() === "number") savePool({ length: length.get(), unit: lengthUnit.get() }); };
  length.input.addEventListener("change", saveOther);
  lengthUnit.input.addEventListener("change", saveOther);
  const poolField = field({ labelKey: "swim.pool.label", path: "swim.pool", helpKey: "swim.pool.help",
    control: { ...select, el: h("span", { class: "row tight" }, select.el, other) } });

  // ------------------------------------------------------------------ what zones are sent as
  const mode = segmented({ ariaKey: "swim.zone_mode.label", value: profileSwim(ctx.profile()).zone_mode || "css",
    options: ["css", "effort"].map((m) => ({ value: m, label: t(`enum.zone_mode.${m}`) })),
    onChange: (v) => keep("swim.zone_mode", "", (p) => put(p, "zone_mode", v)) });
  const modeField = field({ labelKey: "swim.zone_mode.label", path: "swim.zone_mode", control: mode });

  render(el, callout, noteBox, h("div", { class: "bike-values sw-values" }, cssField, test.el, testedBox, poolField, modeField), historyBox);

  /** `pool`: the pool's own boxes follow too (else they keep what is typed in them). */
  const draw = (pool = false) => {
    const p = ctx.profile();
    const swim = profileSwim(p);
    if (document.activeElement !== css.input && !pending.has("swim.css")) css.set(swim.css ?? null);
    if (pool || !el.querySelector(".sw-pool-other")?.contains(document.activeElement)) {
      const now = profilePool(p);
      if (!choosingOther) {
        select.set(choiceOf(now));
        other.hidden = choiceOf(now) !== "other";
      }
      length.set(now.length);
      lengthUnit.set(now.unit);
    }
    mode.set(swim.zone_mode || "css");
    const src = (p.sources || {})["swim.css"];
    render(testedBox, src && src.method === "css_test"
      ? h("p", { class: "small muted field-help" }, t("swim.css.tested", { date: src.date ? fmtDate(src.date, "short") : "" })) : null);
    render(historyBox, ctx.history(KEY));
    // the profile's problems with the swim's values; "no CSS yet" heads the box
    const issues = issuesFor("profile").filter((i) => String((i.where || {}).field || "").startsWith("swim."));
    const none = issues.find((i) => i.severity === "warning" && i.where.field === "swim.css" && !present(swim.css));
    render(callout, none ? h("p", { class: "callout warn small" }, none.message) : null);
    showIssues(el, issues.filter((i) => i !== none), { summary: true });
    const typed = pending.get("swim.css");
    if (typed) {
      if (document.activeElement !== css.input) css.input.value = typed.text;
      if (typed.message) setLocalIssue(css.input, typed.message); else css.valid();
    }
  };
  draw(true);
  const offs = [on("workspace", () => { if (state.ws) draw(); }), on("issues", () => draw())];
  return () => offs.forEach((off) => off());
}
