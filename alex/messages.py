"""API message codes (QoL-17, ``docs/language-and-units.md#api-messages``).

Every message the API sends that a user may see on screen is built with :func:`msg`, imported as ``_m`` (many
modules already have a local ``msg``)::

    from alex.messages import msg as _m
    _m("ops.not_found", "no {kind} '{id}'", kind=kind, id=id_)

It returns a :class:`Msg`: the English text (a plain ``str`` for everything that only wants text: the CLI, the MCP
server and Claude, logs, the existing tests) that also carries a stable ``code`` and its ``params``. The API puts
``code`` and ``params`` next to the text (``{"error", "code", "params"}`` on an error body, ``{"message", "code",
"params"}`` on an issue or a result row); the front end shows ``api.<code>`` from ``web/i18n/<lang>.json`` with the
params and falls back to the English text when it doesn't know the code.

Rules (checked by ``tests/test_api_messages.py``, which reads every ``msg(...)`` call of ``alex/`` with ``ast``):

- the code and the English template are string literals at the call site (so a static scan finds every code the API can
  emit, and the English stays readable next to the code);
- one code has one template wherever it is used; ``web/i18n/en.json`` holds ``api.<code>`` with exactly that template
  and ``fr.json`` its translation with the same placeholders;
- placeholders are ``{name}`` (lower case, digits, ``_``), every one given as a keyword argument.

Params are JSON values: a number stays a number (the front end formats it for the language), anything else is text,
and a param may itself be a :class:`Msg` (a label such as "Set 'Tempo'", or the message of a caught error), sent as
``{"code", "params", "text"}`` and translated the same way. This module is pure (no I/O) so the engine may use it.
"""
from __future__ import annotations

import json
import re
from typing import Any, Dict, List, Optional

PLACEHOLDER = re.compile(r"\{([a-z0-9_]+)\}")
CODE_RE = re.compile(r"[a-z][a-z0-9_]*(\.[a-z0-9_]+)+")


class Msg(str):
    """English text with a ``code`` and ``params`` (see the module docstring). Behaves as the English ``str``."""

    code: str
    params: Dict[str, Any]

    def __new__(cls, text: str, code: str, params: Optional[Dict[str, Any]] = None) -> "Msg":
        obj = super().__new__(cls, text)
        obj.code = code
        obj.params = dict(params or {})
        return obj

    def __reduce__(self):                                        # copy / pickle keep the code
        return (Msg, (str(self), self.code, self.params))

    def payload(self) -> Dict[str, Any]:
        """``{"code", "params"}`` for a JSON body (params made JSON-ready, nested messages included)."""
        return {"code": self.code, "params": {k: _json(v) for k, v in self.params.items()}}


def _english(value: Any) -> str:
    if isinstance(value, bool):
        return str(value)
    if isinstance(value, float):
        return f"{value:g}" if abs(value) < 1e15 else str(value)
    return str(value)


def _json(value: Any) -> Any:
    if isinstance(value, Msg):
        return {**value.payload(), "text": str(value)}
    if isinstance(value, bool) or value is None:
        return value
    if isinstance(value, (int, float)):
        return value
    return str(value)


def fill(template: str, params: Dict[str, Any]) -> str:
    """``template`` with ``{name}`` replaced from ``params`` (a missing one is left as it is)."""
    return PLACEHOLDER.sub(lambda m: _english(params[m.group(1)]) if m.group(1) in params else m.group(0), template)


def msg(code: str, template: str, **params: Any) -> Msg:
    """The English message ``template`` filled from ``params``, carrying ``code`` and ``params``."""
    return Msg(fill(template, params), code, params)


def word(code: str, english: str) -> Msg:
    """A word the screens have a string of their own for ("enum.sport.run"), as a param of a message: the UI shows that
    string, everything else ``english``. No ``api.*`` string is needed."""
    return Msg(english, code)


def text_of(value: Any) -> str:
    """The message of an exception (or a value) without losing its code: ``str(e)`` makes a plain ``str`` of a
    :class:`Msg`, so use this where a caught error's message is passed on."""
    if isinstance(value, BaseException):
        if len(value.args) == 1 and isinstance(value.args[0], Msg):
            return value.args[0]
        return str(value)                                     # e.g. a KeyError keeps its quotes, as before
    return value if isinstance(value, str) else str(value)


def payload(text: Any) -> Dict[str, Any]:
    """``{"code", "params"}`` of a :class:`Msg`, ``{}`` for plain text (to spread into a JSON body)."""
    return text.payload() if isinstance(text, Msg) else {}


def with_code(body: Dict[str, Any], text_key: str = "message") -> Dict[str, Any]:
    """``body`` with the code and params of ``body[text_key]`` added when it is a :class:`Msg` (in place; returned).
    Only for ``message`` and ``error``; another field uses :func:`field`."""
    body.update(payload(body.get(text_key)))
    return body


def field(name: str, text: Any) -> Dict[str, Any]:
    """A coded text in a field other than ``message`` / ``error``: ``{name: text, name_code, name_params}`` (only
    ``{name: text}`` for plain text or None), to spread into a JSON object."""
    if isinstance(text, Msg):
        pl = text.payload()
        return {name: text, f"{name}_code": pl["code"], f"{name}_params": pl["params"]}
    return {name: text}


def codes(texts: Any) -> List[Optional[Dict[str, Any]]]:
    """The ``<name>_codes`` list beside a list of texts: ``{"code", "params"}`` per :class:`Msg`, None for plain text."""
    return [t.payload() if isinstance(t, Msg) else None for t in texts]


def header(text: Any) -> Dict[str, str]:
    """The ``X-Alex-Warning`` headers of a warning (ASCII only): the English, and ``X-Alex-Warning-Code`` as JSON."""
    out = {"X-Alex-Warning": str(text).encode("ascii", "replace").decode()}
    if isinstance(text, Msg):
        out["X-Alex-Warning-Code"] = json.dumps(text.payload(), ensure_ascii=True)
    return out
