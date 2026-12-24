"""What a release needs, checked before GitHub publishes one (.github/workflows/release.yml, CONTRIBUTING.md#release).

    python dev/release.py v0.9.0                      # is this commit ready to be v0.9.0?
    python dev/release.py v0.9.0 --notes notes.txt     # and write its notes, from CHANGELOG.md

The tag is "v" and ``alex.__version__``, and CHANGELOG.md has that version first, with something in it: nothing is left
under "Unreleased". Standard library only.
"""
from __future__ import annotations

import argparse
import re
import sys
from pathlib import Path
from typing import List, Optional, Tuple

ROOT = Path(__file__).resolve().parents[1]
FILES = "https://github.com/VanhaPieru/TheALEXPlanner/blob"


def version_of(init_py: str) -> str:
    m = re.search(r'^__version__ = "([^"]+)"$', init_py, re.M)
    return m[1] if m else ""


def sections(changelog: str) -> List[Tuple[str, str]]:
    """(title, text) of each "## " part, in order."""
    parts = re.split(r"^## +(.+?) *$", changelog.replace("\r\n", "\n"), flags=re.M)[1:]
    return [(title, text.strip()) for title, text in zip(parts[::2], parts[1::2])]


def for_the_page(notes: str, tag: str) -> str:
    """The notes as GitHub's release page needs them: it shows every line break, and knows no link to a file."""
    joined = re.sub(r"(?<=\S)\n *(?![\s#|-])", " ", notes)
    return re.sub(r"\]\((?!https?:|#)([^)]+)\)", rf"]({FILES}/{tag}/\1)", joined)


def check(tag: str, version: str, changelog: str) -> Tuple[List[str], str]:
    """(what is wrong, the notes)"""
    wrong = []
    if not re.fullmatch(r"v\d{1,4}\.\d{1,4}\.\d{1,4}", tag):
        wrong.append(f"the tag {tag!r} isn't like v0.9.0")
    elif tag != f"v{version}":
        wrong.append(f"the tag is {tag}, but __version__ in alex/__init__.py is {version!r}")
    parts = [(title, text) for title, text in sections(changelog) if text or title != "Unreleased"]
    title, notes = parts[0] if parts else ("", "")
    if title == "Unreleased":
        wrong.append(f'CHANGELOG.md still has something under "Unreleased": move it under "{version}"')
    elif title != version:
        wrong.append(f"the first version in CHANGELOG.md is {title!r}, not {version}")
    elif not notes:
        wrong.append(f"CHANGELOG.md says nothing about {version}")
    return wrong, notes


def main(argv: Optional[List[str]] = None) -> int:
    ap = argparse.ArgumentParser(description="Check that this commit can be released under a tag.")
    ap.add_argument("tag", help="for example v0.9.0")
    ap.add_argument("--notes", type=Path, help="write the release's notes here")
    a = ap.parse_args(argv)
    wrong, notes = check(a.tag, version_of((ROOT / "alex" / "__init__.py").read_text(encoding="utf-8")),
                         (ROOT / "CHANGELOG.md").read_text(encoding="utf-8"))
    for line in wrong:
        print(f"Not ready: {line}", file=sys.stderr)
    if wrong:
        return 1
    if a.notes:
        a.notes.write_text(for_the_page(notes, a.tag) + "\n", encoding="utf-8")
    print(f"{a.tag} is ready.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
