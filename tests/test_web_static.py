"""WP5: the front end's static checks (no browser needed).

- every i18n key the front end uses exists in web/i18n/en.json (data-i18n* attributes in HTML, key literals in JS);
- no file of web/ the browser loads references an external URL (no CDN at runtime); the vendored library only holds
  the two inert URLs listed in web/vendor/README.md;
- the vendored files match the sha256 recorded in web/vendor/README.md, and their licence is there;
- files are UTF-8 without BOM; every navigation entry has its view module; the API serves the shell.
"""
import hashlib
import json
import re
from html.parser import HTMLParser
from pathlib import Path

import pytest

from js_tokens import tokens

ROOT = Path(__file__).resolve().parents[1]
WEB = ROOT / "web"
VENDOR = WEB / "vendor"
EN = json.loads((WEB / "i18n" / "en.json").read_text(encoding="utf-8"))
ATTRS = ("data-i18n", "data-i18n-placeholder", "data-i18n-aria", "data-i18n-title")
AREAS = ("app nav common undo lock errors frozen issues calendar day_editor params preview where_used impact sets "
         "workouts plans apply shift update sync garmin_account profile zones settings onboarding share welcome enum").split()
AREAS += "find_replace copy_plan volume print this_week garmin_status quick_add".split()   # Tier B (wave 3c)
AREAS += ["athletes"]                                       # QoL-23 (athletes, docs/architecture.md)
AREAS += ["units"]                                                                              # QoL-15 (imperial units)
AREAS += ["google"]                                                                             # QoL-21 (Google calendar, G4)
AREAS += ["strength"]                                                                           # WP17 (strength screens)
AREAS += ["bike"]                                                                               # WP17 (cycling screens)
AREAS += ["swim"]                                                                               # WP17 (swim screens)
AREAS += ["multisport"]                                                                         # WP17 M8 (joined sessions)
# literals shaped like a key that are paths in the saved profile
PROFILE_PATHS = {"bike.ftp", "bike.hr.lthr", "bike.hr.max", "bike.speed_kmh", "bike.zone_mode",
                 "swim.css", "swim.pool", "swim.zone_mode"}
KEY_LITERAL = re.compile(r"""["']((?:%s)(?:\.[a-z0-9_]+)+)["']""" % "|".join(AREAS))
VIEWS = ["calendar", "workouts", "sets", "plans", "profile", "sync", "settings"]
# The only URLs inside the vendored FullCalendar bundle: the SVG namespace and a docs link in its banner comment.
VENDOR_URLS = {"http://www.w3.org/2000/svg", "https://fullcalendar.io/docs/initialize-globals"}


def own_files(*suffixes):
    return sorted(p for p in WEB.rglob("*") if p.is_file() and p.suffix in suffixes and VENDOR not in p.parents)


def known(key):
    return key in EN or f"{key}.other" in EN


class _Attrs(HTMLParser):
    def __init__(self):
        super().__init__()
        self.keys, self.urls = set(), []

    def handle_starttag(self, tag, attrs):
        for name, value in attrs:
            if name in ATTRS:
                self.keys.add(value)
            if name in ("src", "href", "action", "poster", "data") and value:
                self.urls.append(value)


def test_the_front_end_exists():
    for name in ("index.html", "app.js", "api.js", "state.js", "styles.css", "i18n.js"):
        assert (WEB / name).is_file(), name
    assert (WEB / "components").is_dir() and (WEB / "views").is_dir()
    for view in VIEWS:
        assert (WEB / "views" / f"{view}.js").is_file(), view


def rel(path):
    return str(path.relative_to(WEB)).replace("\\", "/")


def test_html_uses_known_keys():
    pages = own_files(".html")
    assert pages
    bad = {}
    for page in pages:
        p = _Attrs()
        p.feed(page.read_text(encoding="utf-8"))
        missing = sorted(k for k in p.keys if not known(k))
        if missing:
            bad[rel(page)] = missing
    assert not bad, f"keys missing from en.json: {bad}"


def test_js_uses_known_keys():
    """Every string literal shaped like an i18n key (an area, then dotted lower_snake parts) must exist in en.json:
    t("...") calls, labelKey options, data-i18n values set from JS. Dynamic keys (template strings) are checked by
    the end-to-end test, which fails on a console warning about a missing key."""
    scripts = own_files(".js")
    assert len(scripts) > 20
    bad = {}
    for script in scripts:
        missing = sorted({k for k in KEY_LITERAL.findall(script.read_text(encoding="utf-8")) if not known(k)} - PROFILE_PATHS)
        if missing:
            bad[rel(script)] = missing
    assert not bad, f"keys missing from en.json: {bad}"


def test_dynamic_key_families_exist():
    """The keys built at run time from data (template strings in the JS)."""
    for mode in ("system", "light", "dark"):
        assert known(f"common.theme_{mode}")
    for change in ("edited", "changed", "moved", "added", "removed"):        # the update-from-plan dialog (D-W185)
        assert known(f"update.group.{change}") and known(f"update.summary.{change}")
    for view in VIEWS:
        assert known(f"nav.{view}")
    for origin in ("changed", "added", "removed", "local"):
        assert known(f"day_editor.origin.{origin}")
    for basis in ("max", "hrr", "lthr"):
        assert known(f"zones.basis_short.{basis}")
    for why in ("zone", "profile", "only_definition", "none"):
        assert known(f"zones.mode.from.{why}")
    for pace in ("easy", "mp", "hmp", "lt", "5k", "vo2"):
        assert known(f"profile.paces.{pace}")
    # WP19b: the Sync -> Garmin account tab (views/garmin-account.js)
    ga = "garmin_account"
    for preset in ("alex", "unscheduled", "created_before", "unused_since", "name", "source", "everything"):
        assert known(f"{ga}.filter.{preset}")
    for source in ("alex", "other", "garmin_managed"):
        assert known(f"{ga}.source.{source}")
    for col in ("name", "source", "created", "last", "next", "backup", "linked"):
        assert known(f"{ga}.col.{col}")
    for col in ("op", "name", "source", "created", "future", "past", "linked"):
        assert known(f"{ga}.delete.col.{col}")
    for action in ("delete", "skip"):
        assert known(f"{ga}.delete.row.{action}")
    for col in ("created", "reason", "workouts", "items", "file", "open", "name", "source", "dates", "now"):
        assert known(f"{ga}.restoring.col.{col}")
    for now in ("same_id", "same_content", "same_name", "same_name_unread", "no", "unknown"):
        assert known(f"{ga}.restoring.now.{now}")
    for op in ("create", "schedule", "keep"):
        assert known(f"{ga}.restoring.row.{op}")
    for why in ("garmin_managed", "same_content", "not_in_backup", "no_detail", "already_scheduled"):
        assert known(f"{ga}.restoring.reason.{why}")
    for when in ("future", "all", "none"):
        assert known(f"{ga}.restoring.reschedule_{when}")
    for reason in ("first", "daily", "before_delete", "manual", "auto"):
        assert known(f"{ga}.backup_reason.{reason}")
    for scope in ("all", "alex", "ids"):
        assert known(f"{ga}.backup_scope.{scope}")
    for stopped in ("rate_limited", "login_required", "error"):
        assert known(f"{ga}.stopped.{stopped}")
    for step in ("warmup", "interval", "recovery", "rest", "cooldown", "other"):
        assert known(f"{ga}.step.{step}")
    # Tier B (wave 3c): find and replace (views/find-replace.js), the volume chart (views/volume-chart.js)
    for reason in ("frozen", "past", "own_changes", "other_sport", "no_set", "cannot_build"):
        assert known(f"find_replace.reason.{reason}")
    for v in ("default", "on", "off"):
        assert known(f"find_replace.halfway.{v}")
    for plural in ("count_change", "count_unchanged", "skipped_frozen", "skipped_own", "skipped_other", "apply", "done",
                   "done_frozen"):
        assert f"find_replace.{plural}.one" in EN and f"find_replace.{plural}.other" in EN
    for kind in ("final", "tune_up", "race"):
        assert known(f"volume.race_{kind}")
    # QoL-21 (G4): the Google calendar panel and the Plan -> Google calendar tab (views/google-*.js)
    for kind in ("add", "change", "move", "edited", "remove"):
        assert known(f"google.kind.{kind}") and f"google.count.{kind}.one" in EN and f"google.count.{kind}.other" in EN
    for reason in ("new", "date", "time", "title", "duration", "steps", "other", "edited", "removed", "past", "duplicate"):
        assert known(f"google.reason.{reason}")
    for stopped in ("conflict", "rate_limited", "offline", "reconnect", "not_connected", "not_set_up", "error"):
        assert known(f"google.stopped.{stopped}")
    for kind in ("busy", "stale", "not_set_up", "not_connected", "reconnect", "no_store", "no_calendar", "calendar_gone",
                 "account_mismatch", "athlete", "offline", "rate_limited", "http", "export", "bad_client",
                 "folder_refused", "read_only"):
        assert known(f"google.err.{kind}")
    # QoL-22: Settings → AI access (views/settings.js)
    for mode in ("off", "read", "write"):
        assert known(f"settings.ai.mode_{mode}")
    for level in (2, 3):
        assert known(f"settings.ai.level_{level}")
    # QoL-11 and WP17: what quick add understood, and its suggestions (views/quick-add.js)
    for role in ("workout", "km", "duration", "main_set", "extra", "extra_changed", "removed", "slot"):
        assert known(f"quick_add.role.{role}")
    for kind in ("workout", "set", "main_kind", "shape", "km", "duration", "slot"):
        assert known(f"quick_add.kind.{kind}")


GOOGLE_LINK_HOSTS = {"https://console.cloud.google.com", "https://calendar.google.com"}
EXTERNAL = re.compile(r"""(?:https?:)?//[a-z0-9.-]+\.[a-z]{2,}""", re.I)


def test_no_external_url_in_web():
    # the whole text is searched, comments included: a URL even in a comment fails (there should be none anyway)
    bad = {}
    for path in own_files(".html", ".js", ".css", ".json"):
        text = path.read_text(encoding="utf-8")
        found = EXTERNAL.findall(text)
        if path.suffix == ".html":
            p = _Attrs()
            p.feed(text)
            found += [u for u in p.urls if re.match(r"^(?:[a-z]+:)?//", u, re.I)]
        # QoL-18 (planned-vs-done.md#screens): the day editor's "Open in Garmin Connect" link is the one external
        # address; a click only, never a request
        found = [u for u in found if not (rel(path) == "views/planned-done.js" and u == "https://connect.garmin.com")]
        # QoL-21 (G4): the Google setup guide's links (views/google-common.js LINKS): opened by a click in a new tab, never fetched
        found = [u for u in found if not (rel(path) == "views/google-common.js" and u in GOOGLE_LINK_HOSTS)]
        if found:
            bad[rel(path)] = found
    assert not bad, f"external URLs in web/: {bad}"


def test_vendored_files_hold_no_other_url_and_match_the_readme():
    readme = (VENDOR / "README.md").read_text(encoding="utf-8")
    files = sorted(p for p in VENDOR.rglob("*") if p.is_file() and p.name != "README.md")
    assert files, "FullCalendar is vendored"
    for p in files:
        raw = p.read_bytes()
        # A checkout with core.autocrlf (every git worktree on Windows) turns LF into CRLF, but the README records the
        # digests of the files as published (LF): hash the LF form (the raw bytes are accepted too).
        digest = hashlib.sha256(raw.replace(b"\r\n", b"\n")).hexdigest()
        raw_digest = hashlib.sha256(raw).hexdigest()
        assert digest in readme or raw_digest in readme, \
            f"{p.relative_to(VENDOR)}: sha256 {digest} not recorded in web/vendor/README.md"
        if p.suffix == ".js":
            urls = set(re.findall(r"https?://[^\s\"'<>)]+", p.read_text(encoding="utf-8")))
            assert urls <= VENDOR_URLS, urls - VENDOR_URLS
    fc = VENDOR / "fullcalendar-6.1.20"
    assert (fc / "LICENSE.md").read_text(encoding="utf-8").startswith("MIT License")
    assert (fc / "index.global.min.js").read_text(encoding="utf-8").lstrip("/*!\n").startswith("FullCalendar Standard Bundle v6.1.20")
    assert "6.1.20" in readme and "MIT" in readme
    loaders = [p for p in own_files(".js") if "fullcalendar-6.1.20/index.global.min.js" in p.read_text(encoding="utf-8")]
    assert loaders, "the calendar view loads the vendored bundle by its pinned path"


def test_utf8_without_bom():
    bad = []
    for path in own_files(".html", ".js", ".css", ".json", ".md"):
        raw = path.read_bytes()
        try:
            raw.decode("utf-8")
        except UnicodeDecodeError:
            bad.append(f"{rel(path)}: not UTF-8")
        if raw.startswith(b"\xef\xbb\xbf"):
            bad.append(f"{rel(path)}: starts with a BOM")
    assert not bad, bad


def test_navigation_matches_the_views():
    html = (WEB / "index.html").read_text(encoding="utf-8")
    assert re.findall(r'data-nav="([a-z]+)"', html) == VIEWS
    assert re.findall(r'href="#/([a-z]+)" data-nav', html) == VIEWS
    app = (WEB / "app.js").read_text(encoding="utf-8")
    assert 'export const VIEWS = ["calendar", "workouts", "sets", "plans", "profile", "sync", "settings"]' in app
    assert '<script type="module" src="app.js">' in html


def test_components_document_their_frozen_status():
    for p in sorted((WEB / "components").glob("*.js")):
        assert "Frozen after WP5" in p.read_text(encoding="utf-8")[:1500], f"{p.name} should say it is frozen"


def test_the_api_serves_the_shell_with_module_mime_types(env):
    r = env.get("/")
    assert r.status_code == 200 and '<script type="module" src="app.js">' in r.text
    for path in ("/app.js", "/api.js", "/components/dom.js", "/views/calendar.js",
                 "/vendor/fullcalendar-6.1.20/index.global.min.js"):
        res = env.get(path)
        assert res.status_code == 200, path
        assert res.headers["content-type"].split(";")[0] in ("text/javascript", "application/javascript"), path
    assert env.get("/styles.css").headers["content-type"].startswith("text/css")
    assert env.get("/i18n/en.json").json()["app.name"] == "The ALEX Planner"


# ----------------------------------------------------------------- QoL-15: no literal km left (language-and-units.md)
#: en.json values that may say km (or kilometres) themselves: the unit words, the metric rep unit and the texts about the
#: units setting. Every other value says it through a placeholder ({dist_unit}, {pace_unit}, or a formatted {km}).
KM_ALLOWED = {"common.km_unit", "common.km_value", "common.per_km", "enum.unit.km", "workouts.builder.pattern_help",
              "workouts.builder.km_hint"}
KM_WORD = re.compile(r"\bkm\b|kilomet|/km", re.I)


def test_no_literal_km_in_the_strings():
    """A string with a literal km would stay km for a runner in miles (docs/language-and-units.md#units)."""
    bad = sorted(k for k, v in EN.items()
                 if k not in KM_ALLOWED and not k.startswith(("settings.units.", "welcome.units.", "api."))
                 and KM_WORD.search(re.sub(r"\{[a-z0-9_]+\}", "", v)))
    assert not bad, f"strings with a literal km (use {{dist_unit}}, {{pace_unit}} or fmtKm): {bad}"


def test_no_km_suffix_or_number_left_in_the_views():
    """Distances and paces go through fmtKm / fmtDist / the inputs' distance and perDistance options, never a km suffix,
    fmtNumber on km, or a name-strip regex of their own (web/units.js stripDistance is the one)."""
    problems = []
    for p in own_files(".js"):
        rel = str(p.relative_to(WEB)).replace("\\", "/")
        text = p.read_text(encoding="utf-8")
        # a line marked "metric on purpose" keeps km in both modes (a set's recovery distance, like a rep)
        if any(re.search(r'suffixKey: "common\.(km_unit|per_km)"', ln) and "metric on purpose" not in ln
               for ln in text.splitlines()):
            problems.append(f"{rel}: a km suffix")
        if rel != "i18n.js" and re.search(r"fmtNumber\([^)]*\bkm\b", text):
            problems.append(f"{rel}: fmtNumber on km")
        if rel not in ("i18n.js", "units.js", "components/inputs.js", "views/units-switch.js") and \
                re.search(r't\("common\.(km_unit|per_km|km_value)"', text):
            problems.append(f"{rel}: the km unit word")
        if rel != "units.js" and re.search(r"/ · \[\\d\.,\]\+ km", text):
            problems.append(f"{rel}: a name-strip regex (use stripDistance)")
    assert not problems, problems


# ------------------------------------------------------------------------- en.json follows docs/language-and-units.md
# (from test_i18n_mock.py; its checks of the static mock went with the mock, D-W261)
I18N_KEY = re.compile(r"^[a-z0-9_]+(\.[a-z0-9_]+)+$")


def test_keys_follow_convention():
    bad = [k for k in EN if not I18N_KEY.match(k)]
    assert not bad, bad
    assert all(isinstance(v, str) and v for v in EN.values())


def test_no_key_is_leaf_and_prefix():
    clash = [k for k in EN if any(o.startswith(k + ".") for o in EN)]
    assert not clash, clash


def test_plural_pairs():
    for k in EN:
        if k.endswith(".one"):
            assert k[:-4] + ".other" in EN, k


def test_app_name_in_one_place():
    from alex import APP_NAME
    assert EN["app.name"] == APP_NAME


def test_no_slot_vocabulary_left():
    # Slots are gone (blocks instead)
    assert not [k for k in EN if k.startswith("enum.slot.") or k == "enum.step_type.slot" or "add_slot" in k]


# ----------------------------------------------------------------------------- fr.json follows en.json (QoL-17)
FR = json.loads((WEB / "i18n" / "fr.json").read_text(encoding="utf-8"))
PLACEHOLDER = re.compile(r"\{([a-z0-9_]+)\}")


def test_fr_has_exactly_the_keys_of_en():
    assert not sorted(set(EN) - set(FR)), "missing in fr.json"
    assert not sorted(set(FR) - set(EN)), "extra in fr.json"
    assert all(isinstance(v, str) and v.strip() for v in FR.values())


def test_fr_placeholders_match_en():
    bad = {k: (sorted(PLACEHOLDER.findall(EN[k])), sorted(PLACEHOLDER.findall(FR.get(k, ""))))
           for k in EN if sorted(PLACEHOLDER.findall(EN[k])) != sorted(PLACEHOLDER.findall(FR.get(k, "")))}
    assert not bad, bad


def test_fr_plural_sub_keys_are_valid():
    # French plural categories are one / other (the UI never counts in the "many" range of millions)
    for k in FR:
        if k.endswith(".one"):
            assert k[:-4] + ".other" in FR, k
        if k.endswith(".other"):
            assert k[:-6] + ".one" in FR or k[:-6] + ".one" not in EN, k
        if k.endswith(".one") or k.endswith(".other"):
            assert ("{count}" in FR[k]) == ("{count}" in EN[k]), k


def test_fr_keys_follow_convention_and_have_no_stray_markup():
    assert not [k for k in FR if not I18N_KEY.match(k)]
    assert not [k for k, v in FR.items() if re.search(r"</?[a-z]+[^>]*>", v)], "HTML in a French string"
    raw = (WEB / "i18n" / "fr.json").read_bytes()
    assert not raw.startswith(b"\xef\xbb\xbf"), "fr.json must be UTF-8 without BOM"
    assert "�" not in raw.decode("utf-8")


# ----------------------------------------------------------------------------- WP17: a screen names no sport
# What a screen does the running way (or any sport's way) is in web/sports/<sport>.js; the views and components ask it
# (docs/sports/README.md#in-the-browser). This guards it: outside web/sports/ (and in index.html) there is no sport's
# name, no running-only word of the vocabulary, no block kind of a sport's own, no path into a sport's part of the
# profile and no text key whose words are running's.
SPORT_NAMES = {"run", "bike", "swim", "strength", "triathlon", "running", "cycling", "swimming"}
#: (file, a piece of the line, word): what may say one of the words, and why
SPORT_ALLOWED = [
    ("units.js", 'key: "5k"', "5k"), ("units.js", 'key: "10k"', "10k"),   # the race-distance presets of a distance box
    *(("views/fitness.js", "", w) for w in ("5k", "10k", "3k", "mile")),  # the race predictor's distances
    # "strength" is also a session's strength-training note: a field of a day and an issue about one, not the sport
    ("views/day-editor.js", 'control: strengthSel, path: "strength"', "strength"),
    ("views/plans.js", "const DAY_FIELDS = [", "strength"),
    ("views/find-replace.js", 'c.field === "strength"', "strength"),
    ("components/issues.js", 'case "strength": return `#/settings', "strength"),
    # a share file's kind of row (the athlete's own exercises travel with the workouts that name them), not a block
    ("views/share-import.js", "const KIND_ORDER = [", "exercise"),
]
SPORT_PATH = re.compile(r"(?:^|\.)(?:run|bike|swim)\.(?!runs\b)")            # "run.zone_mode", `run.paces.${k}`


def _running_words():
    """The words of the running vocabulary no other kind of sport shares, from the module itself."""
    from alex.sports import get_sport
    run = get_sport("run")
    return {"Run", "Progression", *run.set_kinds(), *run.profile_pace_keys()}


def _own_block_kinds():
    from alex.sports import installed_sports
    return {kind for sport in installed_sports() for kind in sport.block_kinds()}


def _running_text_keys():
    """The texts that are running's: the keys web/sports/run.js gives the screens."""
    return set(KEY_LITERAL.findall((WEB / "sports" / "run.js").read_text(encoding="utf-8")))


def _sport_problems(source, words, keys):
    """(line number, what) for each place of a JavaScript source that knows a sport."""
    out, open_, toks = [], [], tokens(source)
    for i, tok in enumerate(toks):
        before = toks[i - 1].text if i else ""
        after = toks[i + 1].text if i + 1 < len(toks) else ""
        if tok.kind == "punct":
            if tok.text in "([{":
                open_.append(tok.text)
            elif tok.text in ")]}" and open_:
                open_.pop()
        elif tok.kind in ("string", "template"):
            if tok.text in words or tok.text in keys or SPORT_PATH.search(tok.text):
                out.append((tok.line, tok.text))
        elif tok.kind == "name" and tok.text in ("run", "bike", "swim"):
            # x.run, { run }, { a, run: ... }; a local variable of that name (a promise that runs) is none of these
            member = before in (".", "?.")
            in_braces = bool(open_) and open_[-1] == "{" and before in ("{", ",") and after in ("}", ",", ":", "=")
            if member or in_braces:
                out.append((tok.line, f"{before} {tok.text} {after}"))
    return out


def _allowed(name, line, word):
    return any(name == f and piece in line and word == w for f, piece, w in SPORT_ALLOWED)


def _guard(name, source):
    lines = source.splitlines()
    words = _running_words() | SPORT_NAMES | _own_block_kinds()
    return [f"{name}:{n}: {what}" for n, what in _sport_problems(source, words, _running_text_keys())
            if not _allowed(name, lines[n - 1], what)]


class _Html(HTMLParser):
    """The attribute values and the inline scripts of a page."""

    def __init__(self):
        super().__init__()
        self.values, self.code, self._script = [], [], False

    def handle_starttag(self, tag, attrs):
        self._script = tag == "script"
        self.values += [v for _, v in attrs if v]

    def handle_endtag(self, tag):
        self._script = False

    def handle_data(self, data):
        if self._script:
            self.code.append(data)


def _guard_html(name, text):
    page = _Html()
    page.feed(text)
    words = _running_words() | SPORT_NAMES | _own_block_kinds() | _running_text_keys()
    return [f"{name}: {v}" for v in page.values if v in words or SPORT_PATH.search(v)] + _guard(name, "\n".join(page.code))


def test_no_sport_name_outside_web_sports():
    found = []
    for path in own_files(".js"):
        if not rel(path).startswith("sports/"):
            found += _guard(rel(path), path.read_text(encoding="utf-8"))
    for path in own_files(".html"):
        found += _guard_html(rel(path), path.read_text(encoding="utf-8"))
    assert not found, f"a sport's own knowledge belongs in web/sports/: {found}"


@pytest.mark.parametrize("code", [
    "if (draft.sport === 'run') x();",
    'if (draft.sport === "strength") x();',
    'const y = sportOf(w) !== "strength" ? 1 : 0;',
    "if (s.sport === 'triathlon') x();",
    'switch (sp) { case "bike": break; }',
    'if (["run", "bike"].includes(sp)) x();',
    'if (b.kind === "exercise") x();',
    'const p = field({ path: "run.zone_mode" });',
    "const p = `run.paces.${k}`;",
    "const p = `${a}.run.paces`;",
    "const { run } = state.ws.profile;",
    "const { hr, run: mine } = profile;",
    "const c = { from, run };",
    "const c = { run: { paces } };",
    'const o = { "run": 1 };',
    'const c = p["run"];',
    "const c = p?.run?.paces;",
    't("workouts.builder.add_step");',
    't(many ? "workouts.types.help_any" : "workouts.types.help");',
    'if (s.kind === "Strides") x();',
    'const u = "a // b"; if (sp === "run") x();',
    'const g = "web/*"; if (sp === "run") x(); const e = "*/";',
    "const u = `see // here`; const k = p.run.paces;",
    "const u = `${x ? `a ${p.run.paces}` : ``}`;",
    'const r = /["\'/]/; if (sp === "run") x();',
])
def test_the_sport_guard_catches(code):
    """One line of a sport's knowledge in a view is found, whatever is around it."""
    view = (WEB / "views" / "workouts.js").read_text(encoding="utf-8")
    assert _guard("views/workouts.js", code), code
    assert len(_guard("views/workouts.js", view + "\n" + code + "\n")) == len(_guard("views/workouts.js", code))


@pytest.mark.parametrize("code", [
    'const a = 1; // the running way: "run", x.run.paces',
    '/* "Strides" and "run.paces" */ const b = 2;',
    "const run = chain.then(() => save()); chain = run.catch(() => {}); return run;",
    "f(a, run);",
    'const p = { strength: draft.strength, path: "strengths" };',
    't("workouts.builder.add_step_any"); t("calendar.week.runs");',
    "const half = a / b / c;",
])
def test_the_sport_guard_leaves_alone(code):
    assert _guard("views/workouts.js", code) == [], code


def test_the_sport_guard_reads_html_and_only_allows_the_named_lines():
    assert _guard_html("index.html", '<script>if (s === "run") x()</script>')
    assert _guard_html("index.html", '<button data-i18n="workouts.builder.add_step"></button>')
    assert _guard_html("index.html", '<p data-sport="strength"></p>')
    # the "+ strength" note's lines are allowed; the same word anywhere else in those files isn't
    note = 'field({ labelKey: "day_editor.strength", control: strengthSel, path: "strength" })'
    assert _guard("views/day-editor.js", note) == []
    assert _guard("views/day-editor.js", 'if (sportNow() === "strength") x();')
    for name, piece, _word in SPORT_ALLOWED:
        assert piece in (WEB / name).read_text(encoding="utf-8"), f"{name}: '{piece}' is gone: drop it from SPORT_ALLOWED"
    assert {"Strides", "Progression", "easy"} <= _running_words() and "exercise" in _own_block_kinds()
    assert {"workouts.builder.add_step", "workouts.types.help"} <= _running_text_keys()


def test_every_installed_sport_has_its_words():
    """The keys built from a sport's vocabulary (enumLabel, profile.paces.<key>) exist in en.json (fr.json has the same
    keys: test_fr_has_exactly_the_keys_of_en)."""
    from alex.sports import installed_sports

    def slug(token):                                   # web/i18n.js slug()
        return re.sub(r"[^a-z0-9]+", "_", str(token).lower().replace("%", "pct")).strip("_")

    missing = []
    for sport in installed_sports():
        families = {
            "sport": [sport.key], "step_type": sport.step_types(), "ends": sport.end_kinds(),
            "set_kind": sport.set_kinds(), "unit": sport.units(), "recovery_by": sport.recovery_params(),
            "zone_mode": sport.zone_modes(), "block_kind": ["step", "set", "repeat", *sport.block_kinds()],
        }
        missing += [f"enum.{name}.{slug(v)}" for name, values in families.items() for v in values
                    if not known(f"enum.{name}.{slug(v)}")]
        missing += [f"profile.paces.{k}" for k in sport.profile_pace_keys() if not known(f"profile.paces.{k}")]
    assert not missing, missing
