"""QoL-17: the API's message codes (docs/language-and-units.md#api-messages).

- static scan + registry: every ``msg(...)`` / ``_m(...)`` call of ``alex/`` names a literal code and English template;
  one template per code; every code has ``api.<code>`` in en.json (the same template) and fr.json (same placeholders);
  en.json holds no ``api.*`` key that no code uses (``dev/api_messages.py`` lists and syncs them);
- a coded message is the English text for everything that reads text, and carries its code through issues, error
  bodies, fields, lists and the warning header.
"""
import importlib.util
import json
import re
from pathlib import Path

import pytest

from alex import messages
from alex import model as M
from alex.messages import Msg, msg as _m

ROOT = Path(__file__).resolve().parents[1]
EN = json.loads((ROOT / "web" / "i18n" / "en.json").read_text(encoding="utf-8"))
FR = json.loads((ROOT / "web" / "i18n" / "fr.json").read_text(encoding="utf-8"))
PH = re.compile(r"\{([a-z0-9_]+)\}")


def _scanner():
    spec = importlib.util.spec_from_file_location("api_messages", ROOT / "dev" / "api_messages.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


SCAN = _scanner()
TEMPLATES, WHERE, PROBLEMS = SCAN.scan()


def test_every_call_names_a_literal_code_and_template():
    assert not PROBLEMS, "\n".join(PROBLEMS)
    assert len(TEMPLATES) > 100, "the scan found the API's codes"


def test_every_code_has_its_english_and_french_string():
    wrong_en = {c: (t, EN.get(f"api.{c}")) for c, t in TEMPLATES.items() if EN.get(f"api.{c}") != t}
    assert not wrong_en, f"en.json api.<code> must be the template (python dev/api_messages.py --write): {wrong_en}"
    no_fr = sorted(c for c in TEMPLATES if not FR.get(f"api.{c}", "").strip())
    assert not no_fr, f"no French string: {no_fr}"
    bad_ph = {c: (sorted(set(PH.findall(t))), sorted(set(PH.findall(FR[f'api.{c}'])))) for c, t in TEMPLATES.items()
              if sorted(set(PH.findall(t))) != sorted(set(PH.findall(FR[f"api.{c}"])))}
    assert not bad_ph, bad_ph


def test_no_string_without_a_code():
    unused = sorted(k for k in EN if k.startswith("api.") and k[4:] not in TEMPLATES)
    assert not unused, f"api.* strings no code uses: {unused}"


def test_french_strings_are_not_left_in_english():
    """A French string identical to the English one is allowed only when it has no word to translate."""
    cognates = {"plan", "type", "zone", "sport"}                       # the same word in French
    same = sorted(c for c, t in TEMPLATES.items() if FR.get(f"api.{c}") == t
                  and set(re.findall(r"[A-Za-z]{4,}", PH.sub("", t))) - cognates)
    assert not same, f"French strings still in English: {same}"


# ----------------------------------------------------------------------------- the message object
def test_a_message_is_its_english_text_and_keeps_its_code():
    m = _m("test.example", "no {kind} '{id}' at {km} km", kind="set", id="s_1", km=5.25)
    assert m == "no set 's_1' at 5.25 km" and isinstance(m, str)
    assert m.code == "test.example" and m.params == {"kind": "set", "id": "s_1", "km": 5.25}
    assert m.payload() == {"code": "test.example", "params": {"kind": "set", "id": "s_1", "km": 5.25}}
    assert messages.text_of(ValueError(m)).code == "test.example"
    import copy
    import pickle
    assert copy.deepcopy(m).code == "test.example" and pickle.loads(pickle.dumps(m)).params == m.params
    assert json.dumps({"m": m}) == json.dumps({"m": "no set 's_1' at 5.25 km"})


def test_a_nested_message_travels_as_code_params_and_text():
    inner = _m("test.inner", "Set '{name}'", name="Tempo")
    outer = _m("test.outer", "{label}: {message}", label=inner, message="free text")
    assert outer == "Set 'Tempo': free text"
    assert outer.payload()["params"]["label"] == {"code": "test.inner", "params": {"name": "Tempo"},
                                                  "text": "Set 'Tempo'"}


def test_issues_fields_lists_and_headers_carry_the_code():
    m = _m("test.example", "bad {x}", x=1)
    i = M.Issue(severity="error", message=m)
    assert (i.code, i.params) == ("test.example", {"x": 1})
    assert M.to_dict(i)["code"] == "test.example"
    assert "code" not in M.to_dict(M.Issue(message="plain"))
    from alex import ops
    assert ops.issue("error", "request", None, None, m)["code"] == "test.example"
    assert "code" not in ops.issue("error", "request", None, None, "plain")
    assert messages.field("reason", m) == {"reason": m, "reason_code": "test.example", "reason_params": {"x": 1}}
    assert messages.field("reason", "plain") == {"reason": "plain"}
    assert messages.codes([m, "plain"]) == [{"code": "test.example", "params": {"x": 1}}, None]
    h = messages.header(_m("test.warn", "export failed: {why}", why="disk é"))
    assert h["X-Alex-Warning"] == "export failed: disk ?" and json.loads(h["X-Alex-Warning-Code"])["code"] == "test.warn"


def test_error_bodies_carry_the_code(env):
    r = env.client.get("/api/settings", headers={"Host": "evil.example.com"})
    assert r.json()["code"] == "request.local_only" and r.json()["params"] == {}
    r = env.client.put("/api/ui-language", json={"language": "en", "no_such_field": 1})
    body = r.json()
    assert r.status_code == 422 and body["code"] == "request.invalid_request" and body["error"] == "Invalid request"
    assert any(i.get("code") == "request.extra_forbidden" for i in body["issues"]), body["issues"]
    assert body["issues"][0]["message"] == "Extra inputs are not permitted"


@pytest.mark.parametrize("code", ["request.missing", "request.greater_than_equal"])
def test_request_codes_are_in_the_strings(code):
    assert f"api.{code}" in EN and f"api.{code}" in FR
