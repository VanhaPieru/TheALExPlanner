// Cycling's box on the Profile (docs/user-guide.md#strength-bike-swim): FTP (typed, or worked out from a test), the
// bike's own max HR and LTHR over the shared ones, the speed estimates use, what zones are sent as, and the dated
// changes. Every value saves at once through the page's own queue (ctx.save), like the rest of the Profile. The fields
// are built once and only their values follow the profile, so a field being typed in keeps its focus, and a value that
// couldn't be saved stays in its box with what is wrong.

import { h, render } from "../../components/dom.js";
import { t, has, fmtDate, isoDate } from "../../i18n.js";
import { state, on, issuesFor } from "../../state.js";
import { numberInput, selectInput, segmented, textInput, setLocalIssue } from "../../components/inputs.js";
import { field, showIssues } from "../../components/fields.js";
import { openDialog } from "../../components/dialog.js";
import { isImperial, roundTo, MI_KM } from "../../units.js";
import { garminFtp } from "./garmin-ftp.js";

export const FTP_LIMITS = { min: 50, max: 600 };
/** The share of the test's watts that is the FTP (sports/bike.md#data). */
export const TESTS = { test_20min: 0.95, ramp: 0.75, test_8min: 0.90 };

const present = (v) => v !== null && v !== undefined && v !== "";
const own = (p) => (p && p.bike) || {};

/** Set or (null) remove a bike value in the profile about to be saved; what is left empty goes with it. `bike: {}` is
 *  what clears the stored part (a PUT without `bike` keeps it). */
function put(p, key, value, sub = null) {
  p.bike = p.bike || {};
  const into = sub ? (p.bike[sub] = p.bike[sub] || {}) : p.bike;
  if (present(value)) into[key] = value; else delete into[key];
  if (sub && !Object.keys(into).length) delete p.bike[sub];
}

/** A value typed by hand no longer comes from a test (D-W167). */
function source(p, path, value) {
  const sources = { ...(p.sources || {}) };
  if (value) sources[path] = value; else delete sources[path];
  if (Object.keys(sources).length) p.sources = sources; else delete p.sources;
}

/** "From a test…": a method, the watts and a date (not after today). Resolves to {ftp, method, date} or null. */
async function fromTest() {
  const method = selectInput({ ariaKey: "bike.test.method", value: "test_20min", options: Object.keys(TESTS).map((k) => ({ value: k, label: t(`bike.ftp.method.${k}`) })), onChange: () => draw() });
  const watts = numberInput({ min: 50, max: 800, integer: true, suffix: "W", allowEmpty: false, ariaKey: "bike.test.watts", onInput: () => draw() });
  const today = isoDate(new Date());
  const date = textInput({ type: "date", value: today, ariaKey: "bike.test.date", onInput: () => setLocalIssue(date.input, null) });
  date.input.max = today;
  const out = h("p", { class: "callout small", "aria-live": "polite", dataset: { role: "test-result" } });
  const note = h("p", { class: "small muted" });
  const ftp = () => {
    const w = watts.get();
    const v = typeof w === "number" ? Math.round(w * TESTS[method.get()]) : null;
    return v !== null && v >= FTP_LIMITS.min && v <= FTP_LIMITS.max ? v : null;
  };
  const draw = () => {
    const v = ftp();
    const typed = typeof watts.get() === "number";
    out.textContent = v !== null ? t("bike.test.result", { value: v }) : typed ? t("bike.test.out_of_range", FTP_LIMITS) : t("bike.test.type_watts");
    note.textContent = t(`bike.test.about.${method.get()}`);
  };
  draw();
  let dlg = null;
  const use = () => {
    if (!watts.valid()) { watts.focus(); return; }
    if (ftp() === null) { watts.focus(); return; }
    if ((date.get() || "") > today) { setLocalIssue(date.input, t("bike.test.future")); date.input.focus(); return; }
    dlg.close({ ftp: ftp(), method: method.get(), date: date.get() || today });
  };
  const body = h("div", { dataset: { role: "from-test" } },
    field({ labelKey: "bike.test.method", control: method }),
    h("div", { class: "grid2" }, field({ labelKey: "bike.test.watts", control: watts }), field({ labelKey: "bike.test.date", control: date })),
    note, out);
  body.addEventListener("keydown", (ev) => { if (ev.key === "Enter" && ev.target.tagName === "INPUT") { ev.preventDefault(); use(); } });
  dlg = openDialog({
    titleKey: "bike.test.title", body, actions: [{ labelKey: "common.cancel", value: null }],
    onOpen: (d) => {
      d.querySelector("footer").append(h("button", { type: "button", class: "btn primary", dataset: { action: "use-test" }, onclick: use }, t("bike.test.use")));
      queueMicrotask(() => watts.focus());
    },
  });
  const got = await dlg;
  return got && typeof got === "object" ? got : null;
}

/** The dated dialog's FTP box with its "From a test…": the test fills the box, and that dialog has its own Save.
 *  `source()` says where the number in the box came from. */
export function ftpFromTest(value, on) {
  const box = numberInput({ value, ...FTP_LIMITS, integer: true, suffix: "W", ariaKey: "bike.ftp.label", ...on });
  let tested = null;
  const button = h("button", { type: "button", class: "btn small", dataset: { action: "from-test" }, onclick: async () => {
    const got = await fromTest();
    if (!got) return;
    tested = got;
    box.set(got.ftp);
    if (on.onChange) on.onChange(got.ftp);
  } }, t("bike.test.open"));
  return { ...box, el: h("span", { class: "row with-note" }, box.el, button),
    source: () => (tested && box.get() === tested.ftp ? { method: tested.method, date: tested.date } : null) };
}

export function mount(el, ctx) {
  const imperial = isImperial();
  const pending = new Map();                 // path -> {text, message, failed}: typed here and not saved

  const callout = h("div", { dataset: { role: "bike-none" } });
  const noteBox = h("div", { dataset: { role: "bike-impact" }, "aria-live": "polite" });
  const fields = [];

  /** Save one value; what couldn't be saved stays pending, in its box with why, over later redraws. */
  const keep = async (path, typed, write) => {
    let ok = false;
    let message = "";
    try { ok = await ctx.save(write, { root: el, note: noteBox }); } catch (e) {
      if (e.kind !== "network") throw e;
      e.handled = true;
      message = t("bike.not_saved_retry");
    }
    if (ok) { pending.delete(path); return; }
    const said = el.querySelector(`[data-field="${path}"] .field-issue:not(.issue-local)`);
    pending.set(path, { text: typed, message: message || (said ? said.textContent : ""), failed: true });
    draw();
  };

  /** One number with its place in the profile: saved on change; what can't be saved stays, with why. */
  const number = ({ path, o, value, write }) => {
    const ctl = numberInput({ ...o, ariaKey: `${path}.label` });
    ctl.input.addEventListener("input", () => {
      const failed = (pending.get(path) || {}).failed;
      if (ctl.get() === undefined || failed) pending.set(path, { text: ctl.input.value, failed }); else pending.delete(path);
    });
    const save = () => {
      if (!ctl.valid()) return;
      const v = ctl.get();
      pending.delete(path);
      return keep(path, ctl.input.value, (p) => write(p, v));
    };
    ctl.input.addEventListener("change", save);
    // a number that failed to save is tried again on leaving the box: typed the same, it makes no "change"
    ctl.input.addEventListener("blur", () => { if ((pending.get(path) || {}).failed) return save(); });
    fields.push({ path, ctl, value });
    return ctl;
  };

  const ftp = number({
    path: "bike.ftp", o: { ...FTP_LIMITS, integer: true, suffix: "W" }, value: (p) => own(p).ftp ?? null,
    write: (p, v) => { put(p, "ftp", v); source(p, "bike.ftp", null); },
  });
  const heart = (key) => number({
    path: `bike.hr.${key}`, o: { min: 60, max: 250, integer: true, suffixKey: "common.bpm" }, value: (p) => (own(p).hr || {})[key] ?? null,
    write: (p, v) => { put(p, key, v, "hr"); source(p, `bike.hr.${key}`, null); },
  });
  const max = heart("max");
  const lthr = heart("lthr");
  const shown = (kmh) => (kmh === null || kmh === undefined ? null : imperial ? roundTo(kmh / MI_KM, 1) : kmh);
  const speed = number({
    path: "bike.speed_kmh",
    o: { min: imperial ? 6.3 : 10, max: imperial ? 37.2 : 60, step: 0.1, suffix: t(imperial ? "bike.speed.mph" : "bike.speed.unit"),
      placeholder: String(shown(28)) },
    value: (p) => shown(own(p).speed_kmh),
    write: (p, v) => put(p, "speed_kmh", v === null ? null : roundTo(imperial ? v * MI_KM : v, 1)),
  });

  // the test's number is saved at once, as everything on this page, with how and when (one Ctrl+Z takes it back)
  const fromTestBtn = h("button", { type: "button", class: "btn small", dataset: { action: "from-test" }, onclick: async () => {
    const got = await fromTest();
    if (!got) return;
    pending.delete("bike.ftp");
    ftp.set(got.ftp);
    await keep("bike.ftp", String(got.ftp), (p) => { put(p, "ftp", got.ftp); source(p, "bike.ftp", { method: got.method, date: got.date }); });
  } }, t("bike.test.open"));
  const testedBox = h("div", { dataset: { role: "ftp-source" } });
  /** Where the saved FTP came from, "" when it was typed. */
  const ftpFrom = () => {
    const src = (ctx.profile().sources || {})["bike.ftp"];
    if (src && src.method === "garmin" && src.date) return t("bike.garmin.read_on", { date: fmtDate(src.date, "short") });
    return src && has(`bike.ftp.method.${src.method}`)
      ? [t(`bike.ftp.method.${src.method}`), src.date ? fmtDate(src.date, "short") : null].filter(Boolean).join(" · ") : "";
  };
  const drawTested = () => {
    const from = ftpFrom();
    render(testedBox, from ? h("p", { class: "small muted field-help" }, from) : null);
  };
  // Garmin's own FTP: saved as a test's is, with the day it was read (Garmin doesn't say from when it is)
  const garmin = garminFtp({
    mine: () => ({ ftp: own(ctx.profile()).ftp ?? null, from: ftpFrom() }),
    use: (value, date) => {
      pending.delete("bike.ftp");
      ftp.set(value);
      return keep("bike.ftp", String(value), (p) => { put(p, "ftp", value); source(p, "bike.ftp", { method: "garmin", date }); });
    },
  });

  // The highest heart rates of the rides (planned-vs-done.md#max-hr-log): it sets the bike's max only
  const maxLogBtn = h("button", { type: "button", class: "btn small", dataset: { action: "bike-max-hr-log" }, onclick: async () => {
    const saved = () => (own(ctx.profile()).hr || {}).max ?? null;
    const before = saved();
    await ctx.maxHrLog({ sport: "bike", words: "bike.maxhr.", setMax: (p, value) => put(p, "max", value, "hr") });
    if (saved() !== before) { pending.delete("bike.hr.max"); draw(); }
  } }, t("bike.maxhr.button"));

  const maxShared = h("span", { class: "small muted shared-hr", dataset: { role: "shared-max" } });
  const lthrShared = h("span", { class: "small muted shared-hr", dataset: { role: "shared-lthr" } });
  const lthrNote = h("p", { class: "small muted field-help", dataset: { role: "lthr-note" } });
  const modeBox = h("div", { dataset: { role: "send-as" } });
  const historyBox = h("div");
  let sendAs = null;                         // the "Send zones as" choice while it is on screen

  const beside = (ctl, extra) => ({ ...ctl, el: h("span", { class: "row with-note" }, ctl.el, extra) });
  render(el, callout, noteBox,
    h("div", { class: "bike-values" },
      field({ labelKey: "bike.ftp.label", path: "bike.ftp", control: beside(ftp, [fromTestBtn, garmin.button]) }), testedBox, garmin.box,
      field({ labelKey: "bike.hr.max.label", path: "bike.hr.max", control: beside(max, [maxShared, maxLogBtn]) }),
      field({ labelKey: "bike.hr.lthr.label", path: "bike.hr.lthr", control: beside(lthr, lthrShared) }), lthrNote,
      field({ labelKey: "bike.speed_kmh.label", path: "bike.speed_kmh", helpKey: "bike.speed.help", control: speed }),
      modeBox),
    historyBox);

  const drawModes = () => {
    const p = ctx.profile();
    const bike = own(p);
    const hr = { ...(p.hr || {}), ...(bike.hr || {}) };
    const withHr = present(hr.max) || present(hr.lthr);
    if (present(bike.ftp) && withHr) {
      // drawn once: only its value follows, so a focused choice keeps its focus
      if (sendAs && modeBox.contains(sendAs.el)) { sendAs.set(bike.zone_mode || "power"); return; }
      const seg = sendAs = segmented({
        ariaKey: "bike.zone_mode.label", value: bike.zone_mode || "power",
        options: ["power", "hr"].map((m) => ({ value: m, label: t(`enum.zone_mode.${m}`) })),
        onChange: (v) => ctx.save((x) => put(x, "zone_mode", v), { root: el, note: noteBox }),
      });
      render(modeBox, field({ labelKey: "bike.zone_mode.label", path: "bike.zone_mode", control: seg }));
    } else {
      const line = present(bike.ftp) ? "bike.zone_mode.power_only" : withHr ? "bike.zone_mode.hr_only" : null;
      render(modeBox, line ? h("p", { class: "small", dataset: { role: "sent-line" } }, t(line)) : null);
    }
  };

  const draw = () => {
    const p = ctx.profile();
    for (const { path, ctl, value } of fields) {
      if (document.activeElement === ctl.input || pending.has(path)) continue;
      ctl.set(value(p));
    }
    const shared = p.hr || {};
    const mine = own(p).hr || {};
    const sharedText = (key) => (!present(mine[key]) && present(shared[key]) ? t("bike.hr.shared", { value: shared[key] }) : "");
    maxShared.textContent = sharedText("max");
    lthrShared.textContent = sharedText("lthr");
    lthrNote.textContent = lthrShared.textContent ? t("bike.hr.usually_lower") : "";
    lthrNote.hidden = !lthrNote.textContent;
    drawTested();
    garmin.draw();
    drawModes();
    render(historyBox, ctx.history("bike"));
    // the profile's problems with the bike's values; "no bike zone has a target" heads the box
    const issues = issuesFor("profile").filter((i) => String((i.where || {}).field || "").startsWith("bike."));
    const none = issues.find((i) => i.code === "sport_bike.no_target_yet");
    render(callout, none ? h("p", { class: "callout warn small" }, none.message) : null);
    showIssues(el, issues.filter((i) => i !== none), { summary: true });
    for (const [path, typed] of pending) {
      const f = fields.find((x) => x.path === path);
      if (!f) continue;
      if (document.activeElement !== f.ctl.input) f.ctl.input.value = typed.text;
      if (typed.message) setLocalIssue(f.ctl.input, typed.message); else f.ctl.valid();
    }
  };
  draw();
  const offs = [on("workspace", () => { if (state.ws) draw(); }), on("issues", draw)];
  return () => offs.forEach((off) => off());
}
