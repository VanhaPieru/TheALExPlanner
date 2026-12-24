"""The API's message codes (QoL-17, docs/language-and-units.md#api-messages): scan and sync.

    python dev/api_messages.py              # list problems and the codes missing from en.json / fr.json
    python dev/api_messages.py --write      # rewrite the api.* keys of en.json from the code (sorted, at the end)
    python dev/api_messages.py --write --fr more_fr.json ...   # also merge French api.* strings from those files

Every ``msg(...)`` / ``_m(...)`` call of ``alex/`` (``from alex.messages import msg as _m``) gives a code and its
English template as string literals; ``en.json`` holds ``api.<code>`` with that template, ``fr.json`` its translation.
``tests/test_api_messages.py`` uses :func:`scan` and fails on any problem it reports.
"""
from __future__ import annotations

import argparse
import ast
import json
import re
import sys
from pathlib import Path
from typing import Dict, List, Tuple

ROOT = Path(__file__).resolve().parents[1]
ALEX = ROOT / "alex"
I18N = ROOT / "web" / "i18n"
PLACEHOLDER = re.compile(r"\{([a-z0-9_]+)\}")
CODE_RE = re.compile(r"^[a-z][a-z0-9_]*(\.[a-z0-9_]+)+$")
NAMES = {"_m", "msg"}                    # the names msg() is imported under


def _is_msg_call(node: ast.Call, names: set) -> bool:
    f = node.func
    if isinstance(f, ast.Name) and f.id in names:
        return True
    return isinstance(f, ast.Attribute) and f.attr == "msg" and isinstance(f.value, ast.Name) and f.value.id == "messages"


def _imported_names(tree: ast.AST) -> set:
    """The local names ``alex.messages.msg`` is imported under in one module (``messages.msg`` is always seen)."""
    out = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom) and node.module in ("alex.messages", "messages") or (
                isinstance(node, ast.ImportFrom) and node.level and node.module == "messages"):
            for a in node.names:
                if a.name == "msg":
                    out.add(a.asname or a.name)
    return out


def scan(root: Path = ALEX) -> Tuple[Dict[str, str], Dict[str, List[str]], List[str]]:
    """``(templates, where, problems)``: code -> English template, code -> ["file:line"], and every rule broken."""
    templates: Dict[str, str] = {}
    where: Dict[str, List[str]] = {}
    problems: List[str] = []
    for path in sorted(root.rglob("*.py")):
        rel = path.relative_to(ROOT).as_posix()
        if rel == "alex/messages.py":
            continue
        tree = ast.parse(path.read_text(encoding="utf-8"))
        names = _imported_names(tree)
        for node in ast.walk(tree):
            if not (isinstance(node, ast.Call) and _is_msg_call(node, names)):
                continue
            loc = f"{rel}:{node.lineno}"
            args = node.args
            if len(args) != 2 or not all(isinstance(a, ast.Constant) and isinstance(a.value, str) for a in args):
                problems.append(f"{loc}: the code and the English template must be two string literals")
                continue
            code, template = args[0].value, args[1].value
            if not CODE_RE.match(code):
                problems.append(f"{loc}: bad code {code!r}")
            kw = {k.arg for k in node.keywords if k.arg}
            if not any(k.arg is None for k in node.keywords):
                missing = set(PLACEHOLDER.findall(template)) - kw
                if missing:
                    problems.append(f"{loc}: {code}: no value for {sorted(missing)}")
            if code in templates and templates[code] != template:
                problems.append(f"{loc}: {code} has another template at {where[code][0]}")
            templates.setdefault(code, template)
            where.setdefault(code, []).append(loc)
    for c in templates:
        if any(o.startswith(c + ".") for o in templates):
            problems.append(f"{c}: a code can't also be the start of another one ({where[c][0]})")
    return templates, where, problems


def _read(path: Path) -> Tuple[dict, str, int]:
    raw = path.read_bytes().decode("utf-8")
    first = raw.split("\n", 2)[1] if raw.count("\n") > 1 else '  "'
    indent = len(first) - len(first.lstrip(" "))
    return json.loads(raw), ("\r\n" if "\r\n" in raw else "\n"), indent or 2


def _write(path: Path, data: dict, eol: str, indent: int) -> None:
    text = json.dumps(data, indent=indent, ensure_ascii=False) + "\n"
    path.write_bytes(text.replace("\n", eol).encode("utf-8"))


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--write", action="store_true", help="rewrite the api.* keys of en.json (and merge --fr files)")
    ap.add_argument("--fr", nargs="*", default=[], help="JSON files of French api.* strings to merge into fr.json")
    a = ap.parse_args(argv)
    templates, _where, problems = scan()
    for p in problems:
        print("problem:", p)
    en, en_eol, en_ind = _read(I18N / "en.json")
    fr, fr_eol, fr_ind = _read(I18N / "fr.json")
    want = {f"api.{c}": t for c, t in sorted(templates.items())}
    extra_fr: Dict[str, str] = {}
    for f in a.fr:
        for k, v in json.loads(Path(f).read_text(encoding="utf-8")).items():
            extra_fr[k if k.startswith("api.") else f"api.{k}"] = v
    if a.write:
        en = {**{k: v for k, v in en.items() if not k.startswith("api.")}, **want}
        old_fr = {**{k: v for k, v in fr.items() if k.startswith("api.")}, **extra_fr}
        fr = {k: v for k, v in fr.items() if not k.startswith("api.")}
        fr.update({k: old_fr[k] for k in want if k in old_fr})
        _write(I18N / "en.json", en, en_eol, en_ind)
        _write(I18N / "fr.json", fr, fr_eol, fr_ind)
    missing_en = [k for k in want if en.get(k) != want[k]]
    missing_fr = [k for k in want if k not in fr]
    stale = [k for k in en if k.startswith("api.") and k not in want]
    print(f"{len(want)} codes; en.json differs on {len(missing_en)}, fr.json misses {len(missing_fr)}, "
          f"{len(stale)} api.* keys in en.json no code uses")
    for k in missing_fr[:50]:
        print("  no French:", k)
    return 1 if problems or missing_en or missing_fr or stale else 0


if __name__ == "__main__":
    sys.exit(main())
