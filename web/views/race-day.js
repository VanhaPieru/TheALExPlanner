// WP17 M8 (sports/multisport.md#race-days): "Race day…". Pick a race, see one row per leg with its distance, workout,
// target zone, time and the transitions, change them, save them all joined, on the calendar or in a plan. The server
// works the form out (POST /api/preview/race): after each change every row goes back with only what the athlete can
// choose, and the answer says the values, the times, what would be added to the library and the body that saves it.
// Nothing is computed here, and no sport is named.

import { h, render } from "../components/dom.js";
import { t, uiLanguage } from "../i18n.js";
import * as api from "../api.js";
import { openDialog, guardClose } from "../components/dialog.js";
import { textInput, numberInput, selectInput, checkbox } from "../components/inputs.js";
import { issueList } from "../components/issues.js";
import { sportMark, sportName } from "./sports-common.js";
import { legSports, normGap } from "./legs.js";

const START = "08:00";                  // the start a new race day on the calendar begins with (empty = all day)

/** Seconds as h:mm:ss, or m:ss under an hour. */
const clockText = (seconds) => {
  if (!seconds) return "";
  const s = Math.round(seconds);
  const two = (n) => String(n).padStart(2, "0");
  const m = Math.floor(s / 60) % 60;
  return s >= 3600 ? `${Math.floor(s / 3600)}:${two(m)}:${two(s % 60)}` : `${m}:${two(s % 60)}`;
};
/** What was typed as a time, as the server takes it ("h:mm:ss"): "28:00" is minutes and seconds. null when empty;
 *  anything else goes as typed, and the server says what is wrong. */
const timeSent = (text) => {
  const v = String(text || "").trim();
  if (!v) return null;
  const m = /^(\d{1,3}):([0-5]\d)$/.exec(v);
  return m ? `${Math.floor(+m[1] / 60)}:${String(+m[1] % 60).padStart(2, "0")}:${m[2]}` : v;
};
const timeShown = (value) => (value ? String(value).replace(/^0:0?/, "") : "");

/**
 * openRaceDay({date (ISO; null in a plan), plan: null | {hasFinal}, title, write(body, {mark}) -> Promise})
 * -> Promise<{name} | null>: what was saved, or null when closed. `write` sends the form's body: to the calendar
 * (PUT /api/calendar/multi) or into a plan (POST /api/plans/{id}/race-day, with `mark` "final" or "tune_up").
 */
export function openRaceDay(o) {
  const lang = uiLanguage();
  const form = { race: null, name: "", date: o.date, start: o.date ? START : "", sendRest: false, rows: null };
  let res = null;               // the last answer to what the form says now
  let seq = 0;
  let changed = false;          // something the athlete chose: closing asks
  let signature = null;         // the legs as they are built
  let rows = [];                // the built rows' controls
  let busy = false;
  let done = null;

  const request = () => ({ ...(form.race ? { race: form.race } : {}), lang,
    ...(o.plan ? {} : { date: form.date, ...(form.start ? { start: form.start } : {}) }),
    ...(form.name ? { name: form.name } : {}), ...(form.sendRest ? { send_rest: true } : {}), ...(form.rows ? { legs: form.rows } : {}) });
  /** A row as it is sent back: only what can be chosen. Left out = the race's own choice; null = none / the workout's. */
  const echo = (r, i, n) => ({ sport: r.sport, metres: r.metres, ...(r.open_water === null ? {} : { open_water: r.open_water }), workout: r.workout,
    ...(r.takes_target ? { target: r.target } : {}), ...(i < n - 1 ? { gap: r.gap } : {}), ...(r.time ? { time: r.time } : {}) });

  // ---------------------------------------------------------------- the fields above the rows
  const raceSel = selectInput({ ariaKey: "multisport.race.race", options: [], onChange: (v) => { form.race = v; form.rows = null; touch(); } });
  const nameIn = textInput({ ariaKey: "multisport.race.name", maxlength: 60, onChange: (v) => { form.name = v || ""; touch(); } });
  const dateIn = o.date ? textInput({ type: "date", ariaKey: "multisport.race.date", value: o.date,
    onChange: (v) => { if (v) { form.date = v; touch(); } } }) : null;
  const startIn = o.date ? textInput({ ariaKey: "multisport.race.start", value: START, maxlength: 5, placeholder: "hh:mm",
    onChange: (v) => { form.start = v || ""; touch(); } }) : null;
  const finalIn = o.plan ? checkbox({ labelKey: "multisport.race.final", checked: !o.plan.hasFinal, onChange: () => { changed = true; } }) : null;
  const labelled = (key, control, cls) => h("label", { class: ["rd-field", cls] }, h("span", null, t(key)), control.el);

  const listBox = h("div", { class: "rd-legs" });
  const addBox = h("div", { class: "rd-add" });
  const totalLine = h("p", { class: "rd-total", dataset: { role: "race-total" } });
  const addsLine = h("p", { class: "small", dataset: { role: "race-adds" } });
  const openWater = h("div", { class: "rd-water" });
  const messages = h("div", { class: "rd-issues", dataset: { role: "race-issues" } });
  const body = h("div", { class: "race-day", dataset: { multisport: "", role: "race-day" } },
    h("div", { class: "rd-head" }, labelled("multisport.race.race", raceSel, "rd-race"), labelled("multisport.race.name", nameIn, "rd-name"),
      dateIn ? labelled("multisport.race.date", dateIn) : null, startIn ? labelled("multisport.race.start", startIn, "rd-start") : null),
    listBox, addBox, totalLine,
    h("p", { class: "small muted" }, t("multisport.race.not_advice")),
    addsLine, openWater, finalIn ? finalIn.el : null, messages);

  // ---------------------------------------------------------------- one row per leg
  const set = (i, key, value) => {
    if (!form.rows || !form.rows[i]) return;
    if (value === undefined) delete form.rows[i][key]; else form.rows[i][key] = value;
    touch();
  };
  const targetOptions = (r) => (r.takes_target
    ? [{ value: null, label: r.own_target ? t("multisport.race.own_target", { name: r.own_target }) : t("multisport.race.no_target") },
      ...r.zones.map((z) => ({ value: z.key, label: z.name }))]
    : [{ value: null, label: t("multisport.race.kept_targets") }]);

  const buildRow = (r, i, n) => {
    const who = t("multisport.race.leg_n", { n: i + 1, sport: sportName(r.sport) });
    const aria = (key) => `${who}: ${t(key)}`;
    const inKm = r.unit === "km";
    const distance = numberInput({ ariaLabel: aria("multisport.race.distance"), distance: inKm, suffix: inKm ? undefined : r.unit,
      value: inKm ? r.metres / 1000 : r.metres, min: inKm ? 0.05 : 50, max: inKm ? 300 : 300000,
      onChange: (v) => { if (v !== null && v !== undefined) set(i, "metres", Math.round(inKm ? v * 1000 : v)); } });
    let water = null;
    if (r.open_water !== null) {
      const radio = (open, key) => {
        const input = h("input", { type: "radio", name: `rd-water-${i}`, dataset: { water: open ? "open" : "pool" },
          onchange: () => set(i, "open_water", open) });
        return { input, el: h("label", { class: "check small" }, input, " ", t(key)) };
      };
      water = { open: radio(true, "multisport.race.open_water"), pool: radio(false, "multisport.race.pool") };
    }
    const workout = selectInput({ ariaLabel: aria("multisport.race.workout"), options: [], onChange: (v) => set(i, "workout", v) });
    const target = selectInput({ ariaLabel: aria("multisport.race.target"), options: [], onChange: (v) => set(i, "target", v) });
    const value = h("span", { class: "rd-value small muted" });
    const time = textInput({ ariaLabel: aria("multisport.race.time"), value: timeShown(r.time), maxlength: 8,
      onChange: (v) => set(i, "time", timeSent(v) || undefined) });
    const remove = h("button", { type: "button", class: "btn small rd-remove", dataset: { action: "remove-leg" },
      title: t("multisport.race.remove", { n: i + 1 }), "aria-label": t("multisport.race.remove", { n: i + 1 }), disabled: n <= 2,
      onclick: () => { form.rows.splice(i, 1); touch(); } }, "×");
    const notes = h("div", { class: "rd-notes" });
    const gap = i < n - 1 ? textInput({ ariaLabel: t("multisport.gap", { n: i + 1 }), value: r.gap || "", maxlength: 5, placeholder: "m:ss",
      onChange: (v) => { const g = normGap(v); set(i, "gap", g === undefined ? v : g); } }) : null;
    const el = h("div", { class: "rd-leg", dataset: { leg: String(i + 1) } },
      h("div", { class: "rd-row" },
        h("div", { class: "rd-sport" }, h("div", { class: "rd-who" }, h("span", { class: "leg-n" }, String(i + 1)), " ", sportMark(r.sport), " ", sportName(r.sport)),
          water ? h("div", { class: "rd-radios" }, water.open.el, water.pool.el) : null),
        distance.el, workout.el, h("div", { class: "rd-target" }, target.el, value), time.el, remove),
      notes,
      gap ? h("div", { class: "rd-gap" }, h("span", { class: "small muted" }, `T${i + 1}`), gap.el) : null);
    return { el, distance, water, workout, target, value, time, notes, gap, inKm };
  };

  const idle = (control) => document.activeElement !== control.input;
  const updateRow = (row, r) => {
    if (idle(row.distance)) row.distance.set(row.inKm ? r.metres / 1000 : r.metres);
    if (row.water) { row.water.open.input.checked = r.open_water === true; row.water.pool.input.checked = r.open_water === false; }
    row.workout.setOptions(r.workouts.map((w) => ({ value: w.id, label: w.new ? t("multisport.race.new", { name: w.name }) : w.name })), r.workout);
    row.target.setOptions(targetOptions(r), r.takes_target ? r.target : null);
    row.target.setDisabled(!r.takes_target);
    row.value.textContent = r.value || "";
    if (idle(row.time)) row.time.set(timeShown(r.time));
    row.time.input.placeholder = clockText(r.estimate);
    if (row.gap && idle(row.gap)) row.gap.set(r.gap || "");
    // no zone picked and the workout has none: the time is a guess from a default, so invite a choice
    const hint = r.takes_target && !r.target && !r.own_target && !r.plan_only
      ? h("p", { class: "small warn-text", dataset: { role: "pick-zone" } }, t("multisport.race.pick_zone")) : null;
    render(row.notes, hint, r.issues.length ? issueList(r.issues, { compact: true }) : null);
  };

  const drawAdd = () => {
    const sports = legSports();
    const full = res.legs.length >= 9;
    const pick = selectInput({ ariaKey: "multisport.race.add_leg", allowEmpty: true, emptyKey: "multisport.race.add_leg",
      options: sports.map((s) => ({ value: s, label: sportName(s) })), value: null,
      onChange: (sport) => {
        if (!sport) return;
        // as long as that sport's last leg, else as in the first proposed race that has one
        const like = [...res.legs].reverse().find((r) => r.sport === sport) || res.races.flatMap((r) => r.legs).find((l) => l.sport === sport);
        form.rows.push({ sport, metres: like ? like.metres : 5000 });
        touch();
      } });
    pick.setDisabled(full);
    pick.input.dataset.action = "add-leg";
    render(addBox, pick.el);
  };

  const draw = () => {
    const races = res.races.map((r) => ({ value: r.key, disabled: r.missing.length > 0,
      label: r.missing.length ? t("multisport.race.missing", { race: r.name, sports: r.missing.map(sportName).join(", ") }) : r.name }));
    raceSel.setOptions(races, form.race);
    nameIn.input.placeholder = form.name ? "" : res.name || "";
    const next = JSON.stringify(res.legs.map((r) => [r.sport, r.open_water === null, r.unit]));
    if (next !== signature) {
      signature = next;
      rows = res.legs.map((r, i) => buildRow(r, i, res.legs.length));
      render(listBox, h("div", { class: "rd-row rd-titles small muted", "aria-hidden": "true" },
        ["leg", "distance", "workout", "target", "time"].map((k) => h("span", null, t(`multisport.race.col.${k}`)))),
      rows.map((r) => r.el));
      drawAdd();
    }
    res.legs.forEach((r, i) => updateRow(rows[i], r));
    render(totalLine, res.seconds ? [t("multisport.race.total", { time: clockText(res.seconds) }),
      res.ends ? `, ${t("multisport.race.ends", { time: res.ends })}` : ""].join("") : null);
    render(addsLine, res.adds.length ? t("multisport.race.adds", { names: res.adds.map((w) => w.name).join(", ") }) : null);
    const box = res.can_send_rest ? checkbox({ labelKey: "multisport.send_rest", checked: res.send_rest,
      onChange: (v) => { form.sendRest = v; touch(); } }) : null;
    const focused = openWater.contains(document.activeElement);
    render(openWater, res.plan_only || res.can_send_rest ? h("div", { class: "callout small", dataset: { role: "open-water" } },
      h("p", null, t(res.can_send_rest && res.send_rest ? "multisport.open_water_rest" : "multisport.open_water")), box ? box.el : null) : null);
    if (focused && box) box.input.focus();
    render(messages, res.issues.length ? issueList(res.issues, { compact: true }) : null);
  };

  /** Ask the server what the form gives now; resolves to that answer (null: refused, or a later change took over). */
  const refresh = async () => {
    const mine = ++seq;
    try {
      const out = await api.post("/api/preview/race", request(), { expectIssues: true });
      if (mine !== seq) return null;
      res = out;
      if (out.legs.length) { form.race = form.race || out.race; form.rows = out.legs.map((r, i) => echo(r, i, out.legs.length)); draw(); }
      return out;
    } catch (e) {
      e.handled = true;
      if (mine === seq) render(messages, e.issues && e.issues.length ? issueList(e.issues, { compact: true }) : h("p", { class: "field-issue" }, e.error || t("errors.unknown")));
      return null;
    }
  };
  const touch = () => { changed = true; refresh(); };

  // ---------------------------------------------------------------- the dialog
  const valid = () => rows.every((r) => r.distance.valid());
  const save = async () => {
    if (busy) return;
    busy = true;
    try {
      const out = valid() ? await refresh() : null;                   // fresh: what was just typed is in it
      if (!out || !out.valid) return;
      try {
        await o.write(out.body, { mark: o.plan ? (finalIn.get() ? "final" : "tune_up") : null });
      } catch (e) {
        e.handled = true;
        render(messages, e.issues && e.issues.length ? issueList(e.issues, { compact: true }) : h("p", { class: "field-issue" }, e.error || t("errors.unknown")));
        return;
      }
      changed = false;
      done.close({ name: out.name });
    } finally { busy = false; }
  };

  done = openDialog({ title: o.title, wide: true, body, actions: [],
    onOpen: (dlg) => {
      dlg.classList.add("race-dialog");
      dlg.querySelector("footer").append(                             // (Cancel doesn't ask)
        h("button", { type: "button", class: "btn", dataset: { action: "cancel" }, onclick: () => done.close(null) }, t("common.cancel")),
        h("button", { type: "button", class: "btn primary", dataset: { action: "add-race" }, onclick: save }, t("multisport.race.add")));
    } });
  guardClose(done.dialog, () => changed, () => done.close(null));

  // the races first; then the first one the athlete has the sports for
  refresh().then((out) => {
    if (!out) return;
    const first = out.races.find((r) => !r.missing.length) || out.races[0];
    form.race = first.key;
    refresh().then(() => raceSel.focus());
  });
  return done;
}
