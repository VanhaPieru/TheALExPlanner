"""The tokens of a JavaScript source, just enough for the static checks of web/ (tests/test_web_static.py): a comment is
told from a ``//`` inside a string, and a template string's ``${...}`` is read as code. Not a parser."""
import re
from typing import List, NamedTuple

NAME = re.compile(r"[A-Za-z_$][\w$]*")
NUMBER = re.compile(r"\d[\w.]*")
PUNCT = re.compile(r"===|!==|==|!=|=>|\?\.(?!\d)|\.\.\.|&&|\|\||\?\?|.", re.S)
# after one of these a "/" starts a regular expression, not a division
REGEX_AFTER = set("(,=:[!&|?{};+-*%<>~^") | {"===", "!==", "==", "!=", "=>", "&&", "||", "??", "..."}
REGEX_AFTER_WORD = {"return", "typeof", "case", "in", "of", "delete", "void", "throw", "new", "else", "do", "await", "yield"}


class Token(NamedTuple):
    kind: str                    # name, number, string, template (a piece of one between its ${...}), regex, punct
    text: str                    # a string without its quotes
    line: int


def tokens(source: str) -> List[Token]:
    out: List[Token] = []
    _read(source, 0, 1, out, False)
    return out


def _read(s: str, i: int, line: int, out: List[Token], nested: bool):
    """Read from ``i``; ``nested`` = inside a template's ${...}, up to its closing brace. Returns (position, line)."""
    depth = 0
    while i < len(s):
        c = s[i]
        if c == "\n":
            i, line = i + 1, line + 1
        elif c.isspace():
            i += 1
        elif s.startswith("//", i):
            i = s.find("\n", i) if "\n" in s[i:] else len(s)
        elif s.startswith("/*", i):
            end = s.find("*/", i + 2)
            end = len(s) if end < 0 else end + 2
            line += s.count("\n", i, end)
            i = end
        elif c in "\"'":
            end = i + 1
            while end < len(s) and s[end] not in (c, "\n"):
                end += 2 if s[end] == "\\" else 1
            out.append(Token("string", s[i + 1:end], line))
            i = end + 1
        elif c == "`":
            i, line = _template(s, i + 1, line, out)
        elif c == "/" and _starts_regex(out):
            end, in_class = i + 1, False
            while end < len(s) and s[end] != "\n" and (in_class or s[end] != "/"):
                in_class = s[end] == "[" or (in_class and s[end] != "]")
                end += 2 if s[end] == "\\" else 1
            out.append(Token("regex", s[i + 1:end], line))
            i = end + 1
        elif NAME.match(s, i) or NUMBER.match(s, i):
            m = NAME.match(s, i) or NUMBER.match(s, i)
            out.append(Token("name" if NAME.match(s, i) else "number", m.group(0), line))
            i = m.end()
        else:
            p = PUNCT.match(s, i).group(0)
            if nested and p == "}" and not depth:
                return i + 1, line
            depth += {"{": 1, "}": -1}.get(p, 0)
            out.append(Token("punct", p, line))
            i += len(p)
    return i, line


def _template(s, i, line, out):
    start = i
    while i < len(s) and s[i] != "`":
        if s.startswith("${", i):
            out.append(Token("template", s[start:i], line))
            line += s.count("\n", start, i)
            i, line = _read(s, i + 2, line, out, True)
            start = i
        else:
            i += 2 if s[i] == "\\" else 1
    out.append(Token("template", s[start:i], line))
    return i + 1, line + s.count("\n", start, i)


def _starts_regex(out):
    if not out:
        return True
    last = out[-1]
    return (last.kind == "punct" and last.text in REGEX_AFTER) or (last.kind == "name" and last.text in REGEX_AFTER_WORD)
