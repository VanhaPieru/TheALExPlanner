"""The references between the code and the documents: every one leads somewhere.

- every document (``docs/...``, any ``.md`` file) named in the code, the tests, the front end, the schemas or a public
  document exists, and so does the section named after ``#``;
- every decision number cited (``D-W72``, ``D-V3``) has exactly one row in docs/DECISIONS.md;
- nothing outside ``private/`` leads into that folder: the public copy doesn't have it.

The files read are git's, or every file of the folder when it is a copy without git (a ZIP, an export). ``private/``
itself is never read, so the tests pass with it and without it.
"""
import re
import subprocess
from collections import Counter
from functools import lru_cache
from pathlib import Path, PurePosixPath

import pytest

ROOT = Path(__file__).resolve().parents[1]
DECISIONS = "docs/DECISIONS.md"
SUFFIXES = {".py", ".js", ".css", ".html", ".json", ".md", ".txt", ".yml", ".yaml", ".toml", ".bat", ".command"}
SKIPPED = ("private/", "web/vendor/fullcalendar", "tests/golden/", "tests/fixtures/workspace_private.json")
SKIPPED_DIRS = {".git", ".venv", "venv", "private", "__pycache__", ".pytest_cache", ".claude", "node_modules"}
# Named on purpose, and not there: the user's own file in a data folder, a folder a decision removed (D-W261), and the
# licence's name inside a vendored package.
NOT_FILES = {"ai-conversion.md", "docs/mock", "LICENSE.md", "package/LICENSE.md"}

NAME = re.compile(r"(?<![\w./:<>*{}-])(?P<path>(?:\.\.?/)*(?:[\w-]+/)*[\w-]+\.md|docs/[\w./-]*\w)"
                  r"(?P<sections>(?:#[\w-]+(?:, #[\w-]+)*)?)")
NUMBER = re.compile(r"\bD-[WV]\d+\b")
ROW = re.compile(r"^\| (D-[WV]\d+) \|", re.M)
PRIVATE = re.compile(r"(?<![\w./-])(?:\.\./)*private/[\w-]")


@lru_cache(maxsize=None)
def files():
    """The text files of the project, as paths from its root: tracked ones and new ones git doesn't ignore."""
    names = None
    if (ROOT / ".git").exists():
        try:
            names = subprocess.run(["git", "ls-files", "-z", "--cached", "--others", "--exclude-standard"], cwd=ROOT,
                                   capture_output=True, check=True, timeout=60).stdout.decode("utf-8").split("\0")
        except (OSError, subprocess.SubprocessError):
            names = None
    if names is None:
        names = [p.relative_to(ROOT).as_posix() for p in ROOT.rglob("*")
                 if not SKIPPED_DIRS & set(p.relative_to(ROOT).parts)]
    me = Path(__file__).relative_to(ROOT).as_posix()
    return sorted({n for n in names if n and n != me and not n.startswith(SKIPPED)
                   and PurePosixPath(n).suffix in SUFFIXES and (ROOT / n).is_file()})


@lru_cache(maxsize=None)
def text(name):
    return (ROOT / name).read_text(encoding="utf-8")


def slug(heading):
    """GitHub's anchor of a heading."""
    return re.sub(r"[^\w\- ]", "", heading.strip().lower()).replace(" ", "-")


@lru_cache(maxsize=None)
def sections(name):
    """The anchors of a document's headings (not the ``#`` lines of its code blocks); a second one alike ends in -1."""
    body = re.sub(r"^(```|~~~).*?^\1", "", text(name), flags=re.M | re.S)
    seen, out = Counter(), set()
    for heading in re.findall(r"^#{1,6} +(.+?) *#*$", body, re.M):
        s = slug(heading)
        out.add(f"{s}-{seen[s]}" if seen[s] else s)
        seen[s] += 1
    return out


def found(path, source):
    """The file or folder a name leads to: from the file that names it, from the root, or from docs/ (the short form
    the comments use, ``sync.md#push``)."""
    for base in (PurePosixPath(source).parent, PurePosixPath("."), PurePosixPath("docs")):
        p = (ROOT / base / path).resolve()
        if p.exists() and (p == ROOT or ROOT in p.parents):
            return p.relative_to(ROOT).as_posix()
    return None


def line(name, at):
    return f"{name}:{text(name).count(chr(10), 0, at) + 1}"


def test_the_files_are_found():
    assert {"alex/api.py", "web/app.js", "docs/schema/workspace.schema.json", DECISIONS, "README.md"} <= set(files())


def test_every_document_and_section_named_exists():
    wrong, named = [], 0
    for name in files():
        for m in NAME.finditer(text(name)):
            path = m["path"].rstrip("/.")
            if path in NOT_FILES:
                continue
            named += 1
            target = found(path, name)
            if target is None:
                wrong.append(f"{line(name, m.start())}: {path} doesn't exist")
            elif m["sections"]:
                wrong += [f"{line(name, m.start())}: {path} has no section #{s}"
                          for s in re.findall(r"#([\w-]+)", m["sections"]) if s not in sections(target)]
        if name.endswith(".md"):
            wrong += [f"{line(name, m.start())}: no section #{m['section']} here"
                      for m in re.finditer(r"\]\(#(?P<section>[^)\s]+)\)", text(name))
                      if m["section"] not in sections(name)]
    assert named > 300, "the references aren't read any more"
    assert not wrong, "\n".join(wrong)


def test_every_decision_cited_has_one_row():
    rows = Counter(ROW.findall(text(DECISIONS)))
    assert rows and not [n for n, count in rows.items() if count > 1]
    unused = re.search(r"^## Unused numbers$.*?(?=^## |\Z)", text(DECISIONS), re.M | re.S)
    wrong = []
    for name in files():
        body = text(name)
        if name == DECISIONS and unused:                      # the numbers that were never given
            body = body.replace(unused[0], "")
            assert not set(NUMBER.findall(unused[0])) & set(rows)
        wrong += sorted({f"{name}: {n}" for n in NUMBER.findall(body) if n not in rows})
    assert not wrong, "\n".join(wrong)


def test_nothing_leads_into_the_private_folder():
    wrong = [line(name, m.start()) for name in files() for m in PRIVATE.finditer(text(name))]
    assert not wrong, "\n".join(wrong)


@pytest.mark.parametrize("heading,anchor", [("API messages", "api-messages"), ("Garmin's exercise list",
                         "garmins-exercise-list"), ("Rides (`\"sport\": \"bike\"`)", "rides-sport-bike")])
def test_slug_is_githubs(heading, anchor):
    assert slug(heading) == anchor
