"""The JSON Schema rules of ``workspace.json`` enforced on every write (Phase 1 fix pack, D-W70).

``jsonschema`` isn't a dependency of the app (only of the tests), so this module interprets the subset of JSON Schema
draft 2020-12 that ``docs/schema/workspace.schema.json`` uses: ``$ref`` (local), ``type``, ``const``, ``enum``,
``pattern``, ``minLength`` / ``maxLength``, ``minimum`` / ``maximum`` / ``exclusiveMinimum`` / ``exclusiveMaximum``,
``required``, ``properties``, ``additionalProperties``, ``propertyNames``, ``minProperties`` / ``maxProperties``,
``items``, ``minItems`` / ``maxItems``, ``uniqueItems``, ``contains`` / ``minContains`` / ``maxContains``, ``allOf``,
``anyOf``, ``oneOf``, ``not``, ``if`` / ``then`` / ``else``. The schema file stays the single source of the rules
(id patterns and lengths, block ids, numeric ranges, m:ss formats, enums): ``alex/store.py`` checks each item a
change writes against its definition and refuses the change (422 with issues) when it breaks one. A test checks that
this interpreter and ``jsonschema`` agree on the schema's own examples.

Pure apart from ``load_schema`` (reads the schema file once); ``WP14`` packaging ships ``docs/schema/``.
"""
from __future__ import annotations

import functools
import json
import re
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from alex.messages import msg as _m, text_of
from alex.util import parse_hmm, rest_message

SCHEMA_PATH = Path(__file__).resolve().parent.parent / "docs" / "schema" / "workspace.schema.json"

#: workspace.json top-level key -> the issue ``where.kind`` of its items.
KIND_OF = {"zones": "zone", "types": "type", "sets": "set", "workouts": "workout", "plans": "plan",
           "calendar": "calendar", "calendar_weeks": "week", "plan_instances": "instance", "strength_phases": "strength",
           "settings": "settings", "profile": "profile", "garmin_sync": "settings", "google_calendar": "settings",
           "exercises": "exercise"}

Error = Tuple[str, str]        # (path like "days.3.km", message)


@functools.lru_cache(maxsize=None)
def load_schema(path: Optional[str] = None) -> Dict[str, Any]:
    return json.loads(Path(path or SCHEMA_PATH).read_text(encoding="utf-8"))


def _same(a: Any, b: Any) -> bool:
    """JSON equality (``True`` is not ``1``)."""
    if isinstance(a, bool) or isinstance(b, bool):
        return isinstance(a, bool) and isinstance(b, bool) and a == b
    if isinstance(a, (int, float)) and isinstance(b, (int, float)):
        return a == b
    if type(a) != type(b):
        return False
    if isinstance(a, dict):
        return a.keys() == b.keys() and all(_same(a[k], b[k]) for k in a)
    if isinstance(a, list):
        return len(a) == len(b) and all(_same(x, y) for x, y in zip(a, b))
    return a == b


def _is(t: str, v: Any) -> bool:
    if t == "object":
        return isinstance(v, dict)
    if t == "array":
        return isinstance(v, list)
    if t == "string":
        return isinstance(v, str)
    if t == "boolean":
        return isinstance(v, bool)
    if t == "null":
        return v is None
    if isinstance(v, bool):
        return False
    if t == "integer":
        return isinstance(v, int) or (isinstance(v, float) and v.is_integer())
    if t == "number":
        return isinstance(v, (int, float))
    return False


def _show(v: Any) -> str:
    text = json.dumps(v, ensure_ascii=False)
    return text if len(text) <= 40 else text[:37] + "..."


def _join(path: str, key: Any) -> str:
    return f"{path}.{key}" if path else str(key)


class Checker:
    """Checks values against the definitions of one schema document."""

    def __init__(self, schema: Dict[str, Any]):
        self.root = schema
        self._patterns: Dict[str, Any] = {}

    def definition(self, name: str) -> Dict[str, Any]:
        return self.root if not name else self.root["$defs"][name]

    def _ref(self, ref: str) -> Any:
        if not ref.startswith("#"):
            raise ValueError(f"only local $ref are supported, got {ref}")
        node: Any = self.root
        for part in [p for p in ref[1:].split("/") if p]:
            node = node[part.replace("~1", "/").replace("~0", "~")]
        return node

    def _re(self, pattern: str) -> Any:
        if pattern not in self._patterns:
            self._patterns[pattern] = re.compile(pattern)
        return self._patterns[pattern]

    def _bad_form(self, s: Any, v: str) -> str:
        """Why a text breaks its pattern; a duration or a rest says its form in words."""
        if s is self.root.get("$defs", {}).get("HourMinutes"):
            try:
                parse_hmm(v or " ")                 # "" is "none" there, not in a file
            except ValueError as e:
                return text_of(e)
        if s["pattern"].startswith("^(lap|"):                # a rest: of a workout, or of a line ("none" too)
            return rest_message(v, none="|none|" in s["pattern"], send_off="@" in s["pattern"])
        return _m("schema.pattern", "{value} doesn't have the expected form ({pattern})", value=_show(v),
                  pattern=str(s['pattern']))

    def valid(self, s: Any, v: Any) -> bool:
        return not self.errors(s, v, "", stop=True)

    def errors(self, s: Any, v: Any, path: str = "", stop: bool = False) -> List[Error]:
        """Every rule of ``s`` that ``v`` breaks (``stop``: return at the first one)."""
        if s is True:
            return []
        if s is False:
            return [(path, _m("schema.not_allowed", "is not allowed here"))]
        out: List[Error] = []

        def bad(where: str, msg: str) -> bool:
            out.append((where, msg))
            return stop

        if "$ref" in s and self._extend(out, self.errors(self._ref(s["$ref"]), v, path, stop), stop):
            return out
        if "type" in s:
            types = s["type"] if isinstance(s["type"], list) else [s["type"]]
            if not any(_is(t, v) for t in types):
                bad(path, _m("schema.type", "must be {types}, got {value}", types=' or '.join(types), value=_show(v)))
                return out
        if "const" in s and not _same(v, s["const"]) and bad(path, _m("schema.const", "must be {expected}, got {value}",
                                                                     expected=_show(s['const']), value=_show(v))):
            return out
        if "enum" in s and not any(_same(v, e) for e in s["enum"]):
            allowed = ", ".join(_show(e) for e in s["enum"])
            if bad(path, _m("schema.enum", "must be one of {choices}, got {value}", choices=allowed, value=_show(v))):
                return out
        if isinstance(v, str):
            if "pattern" in s and not self._re(s["pattern"]).search(v):
                if bad(path, self._bad_form(s, v)):
                    return out
            if "minLength" in s and len(v) < s["minLength"]:
                if bad(path, _m("schema.min_length", "must have at least {min} character(s)", min=str(s['minLength']))):
                    return out
            if "maxLength" in s and len(v) > s["maxLength"]:
                if bad(path, _m("schema.max_length", "must have at most {max} characters (has {count})",
                                max=str(s['maxLength']), count=len(v))):
                    return out
        if isinstance(v, (int, float)) and not isinstance(v, bool):
            for key, ok in (("minimum", lambda a, b: a >= b), ("maximum", lambda a, b: a <= b),
                            ("exclusiveMinimum", lambda a, b: a > b), ("exclusiveMaximum", lambda a, b: a < b)):
                if key in s and not ok(v, s[key]):
                    lim, got = str(s[key]), _show(v)
                    text = {"minimum": lambda: _m("schema.minimum", "must be at least {limit}, got {value}", limit=lim,
                                                  value=got),
                            "maximum": lambda: _m("schema.maximum", "must be at most {limit}, got {value}", limit=lim,
                                                  value=got),
                            "exclusiveMinimum": lambda: _m("schema.above", "must be above {limit}, got {value}", limit=lim,
                                                           value=got),
                            "exclusiveMaximum": lambda: _m("schema.below", "must be below {limit}, got {value}", limit=lim,
                                                           value=got)}[key]()
                    if bad(path, text):
                        return out
        if isinstance(v, dict):
            for k in s.get("required", []):
                if k not in v and bad(_join(path, k), _m("schema.required", "is required")):
                    return out
            props = s.get("properties", {})
            for k, sub in props.items():
                if k in v and self._extend(out, self.errors(sub, v[k], _join(path, k), stop), stop):
                    return out
            if "additionalProperties" in s:
                extra = [k for k in v if k not in props]
                for k in extra:
                    if self._extend(out, self.errors(s["additionalProperties"], v[k], _join(path, k), stop), stop):
                        return out
            if "propertyNames" in s:
                for k in v:
                    errs = self.errors(s["propertyNames"], k, _join(path, k), True)
                    if errs and bad(_join(path, k), _m("schema.key_not_allowed", "the key {key} isn't allowed ({why})",
                                                       key=_show(k), why=errs[0][1])):
                        return out
            if "minProperties" in s and len(v) < s["minProperties"]:
                if bad(path, _m("schema.min_properties", "needs at least {min} key(s)", min=str(s['minProperties']))):
                    return out
            if "maxProperties" in s and len(v) > s["maxProperties"]:
                if bad(path, _m("schema.max_properties", "may have at most {max} key(s)", max=str(s['maxProperties']))):
                    return out
        if isinstance(v, list):
            if "items" in s:
                for i, x in enumerate(v):
                    if self._extend(out, self.errors(s["items"], x, _join(path, i), stop), stop):
                        return out
            if "minItems" in s and len(v) < s["minItems"] and bad(path, _m("schema.min_items", "needs at least {min} "
                                                                         "item(s)", min=str(s['minItems']))):
                return out
            if "maxItems" in s and len(v) > s["maxItems"] and bad(path, _m("schema.max_items", "may have at most {max} "
                                                                         "item(s)", max=str(s['maxItems']))):
                return out
            if s.get("uniqueItems"):
                seen = [json.dumps(x, sort_keys=True) for x in v]
                if len(set(seen)) != len(seen) and bad(path, _m("schema.unique_items", "has the same item twice")):
                    return out
            if "contains" in s:
                n = sum(1 for x in v if self.valid(s["contains"], x))
                lo, hi = s.get("minContains", 1), s.get("maxContains")
                if n < lo and bad(path, _m("schema.min_contains", "needs at least {min} matching item(s)", min=str(lo))):
                    return out
                if hi is not None and n > hi and bad(path, _m("schema.max_contains", "may have at most {max} such "
                                                              "item(s), has {count}", max=str(hi), count=n)):
                    return out
        for sub in s.get("allOf", []):
            if self._extend(out, self.errors(sub, v, path, stop), stop):
                return out
        if "anyOf" in s:
            branches = [self.errors(sub, v, path, False) for sub in s["anyOf"]]
            if all(branches):
                best = min(branches, key=len)
                if self._extend(out, best if len(best) == 1 else [(path, _m("schema.no_form", "matches none of the "
                                                                            "allowed forms"))], stop):
                    return out
        if "oneOf" in s:
            branches = [self.errors(sub, v, path, False) for sub in s["oneOf"]]
            n = sum(1 for b in branches if not b)
            if n != 1:
                msg = (_m("schema.no_form", "matches none of the allowed forms") if n == 0 else
                       _m("schema.many_forms", "matches more than one of the allowed forms"))
                best = min(branches, key=len) if n == 0 else []
                if self._extend(out, best if len(best) == 1 else [(path, msg)], stop):
                    return out
        if "not" in s and self.valid(s["not"], v) and bad(path, _m("schema.not_form", "has a form that isn't allowed here")):
            return out
        if "if" in s:
            branch = s.get("then") if self.valid(s["if"], v) else s.get("else")
            if branch is not None and self._extend(out, self.errors(branch, v, path, stop), stop):
                return out
        return out

    @staticmethod
    def _extend(out: List[Error], errs: List[Error], stop: bool) -> bool:
        out.extend(errs)
        return bool(errs) and stop


@functools.lru_cache(maxsize=None)
def _checker() -> Checker:
    return Checker(load_schema())


def item_errors(collection: str, item: Any, definition: str) -> List[Error]:
    """The schema rules ``item`` (a plain JSON value of the ``collection`` top-level key) breaks."""
    c = _checker()
    return c.errors(c.definition(definition), item, "")


def workspace_errors(data: Dict[str, Any]) -> List[Error]:
    c = _checker()
    return c.errors(c.root, data, "")


def as_issues(collection: str, item_id: Optional[str], errors: List[Error]) -> List[Dict[str, Any]]:
    """Errors -> architecture.md#the-api issues (``where.kind`` of the collection, ``where.field`` = the path inside the
    item)."""
    kind = KIND_OF.get(collection, "request")
    out = []
    for path, msg in errors:
        label = f"{collection}" + (f" '{item_id}'" if item_id else "") + (f": {path}" if path else "")
        text = _m("schema.issue", "{label} {message}", label=label, message=msg)
        out.append({"severity": "error", "where": {"kind": kind, "id": item_id, "field": path or None},
                    "message": text, **text.payload()})
    return out
