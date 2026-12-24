// "Get from Garmin" beside the FTP (docs/planned-vs-done.md#ftp-from-garmin): one request on a click (GET
// /api/garmin/profile-value), Garmin's FTP beside the athlete's, and a second click to use it. Nothing is ever written to
// Garmin, and Garmin's zone limits aren't copied.

import { h, render } from "../../components/dom.js";
import { t } from "../../i18n.js";
import * as api from "../../api.js";
import { state } from "../../state.js";
import { toast } from "../../components/dialog.js";

/** `mine()`: {ftp, from}: the saved FTP and the words for where it came from ("" when typed). `use(value, readOn)` saves.
 *  Returns the button, the line under the box and `draw`, for when the profile changed. */
export function garminFtp({ mine, use }) {
  let answer = null;                         // what Garmin said, while its line is open
  let drawn = "";                            // what the line shows: redrawn only when it changes, so a button keeps its focus
  const box = h("div", { dataset: { role: "garmin-ftp" }, "aria-live": "polite", hidden: true });
  const button = h("button", { type: "button", class: "btn small", dataset: { action: "get-garmin-ftp" }, onclick: () => read() }, t("bike.garmin.get"));

  const close = () => { answer = null; draw(); button.focus(); };
  const read = async () => {
    button.disabled = true;
    button.textContent = t("profile.methods.reading");
    answer = null;
    draw();
    try { answer = await api.get("/api/garmin/profile-value", { query: { sport: "bike" } }); } catch (e) {
      e.handled = true;
      toast(e.error || t("errors.unknown"), { kind: "error" });
    }
    button.disabled = false;
    button.textContent = t("bike.garmin.get");
    draw();
  };

  const draw = () => {
    const { ftp, from } = mine();
    const now = answer ? JSON.stringify([answer, ftp, from]) : "";
    if (now === drawn) return;
    drawn = now;
    box.hidden = !answer;
    if (!answer) { render(box); return; }
    const { value } = answer;
    if (value === null) { render(box, h("p", { class: "callout small", dataset: { role: "garmin-none" } }, answer.message)); return; }
    if (value === ftp) { render(box, h("p", { class: "callout small", dataset: { role: "garmin-same" } }, t("bike.garmin.same", { value }))); return; }
    const yours = !ftp ? "" : from ? t("bike.garmin.yours_from", { value: ftp, from }) : t("bike.garmin.yours", { value: ftp });
    render(box, h("div", { class: "callout small", dataset: { role: "garmin-offer" } },
      h("p", null, h("b", null, t("bike.garmin.has", { value })), yours ? ` ${yours}` : ""),
      h("p", { class: "muted" }, t("bike.garmin.help")),
      h("p", { class: "row" },
        h("button", { type: "button", class: "btn primary small", dataset: { action: "use-garmin-ftp" }, disabled: !!state.readOnly,
          onclick: () => { const { read_on: day } = answer; close(); return use(value, day); } }, t("bike.garmin.use")),
        h("button", { type: "button", class: "btn small", dataset: { action: "keep-ftp" }, onclick: close }, t(ftp ? "bike.garmin.keep" : "common.close")))));
  };
  return { button, box, draw };
}
