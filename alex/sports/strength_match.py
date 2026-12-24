"""Matching an exercise name the athlete typed with Garmin's list (WP17 M2a,
docs/sports/strength.md#garmins-exercise-list). Pure.

Names are compared without case, accents or punctuation, and with a short list of synonyms. An equal name is the
suggested match; otherwise the five nearest are offered. Nothing is matched silently: the caller only suggests.
"""
from __future__ import annotations

import difflib
import heapq
from typing import Any, Dict, Iterable, List, Mapping, Optional, Sequence, Set, Tuple

from alex.util import fold_name as normalise

NEAREST = 5
MIN_SCORE = 0.35
#: What athletes write -> what Garmin's list says, both as ``normalise`` gives them.
SYNONYMS = (("rdl", "romanian deadlift"), ("glute bridge", "hip raise"), ("rear foot elevated", "back foot elevated"),
            ("bulgarian split squat", "back foot elevated split squat"))


def variants(name: str) -> List[str]:
    """``name`` normalised, and the same with each synonym replaced."""
    out = [normalise(name)]
    for said, meant in SYNONYMS:
        for v in list(out):
            new = f" {v} ".replace(f" {said} ", f" {meant} ").strip()
            if new not in out:
                out.append(new)
    return out


def _words(text: str) -> Set[str]:
    """The words of a normalised name, plurals cut ("raises" = "raise")."""
    return {w[:-1] if len(w) > 3 and w.endswith("s") else w for w in text.split()}


def _same(a: str, b: str) -> bool:
    squash = lambda t: "".join(sorted(_words(t)))                                   # noqa: E731
    return a.replace(" ", "") == b.replace(" ", "") or (squash(a) == squash(b) and len(_words(a)) == len(_words(b)))


def suggest(name: str, entries: Iterable[Mapping[str, Any]], keys: Sequence[str] = ("name", "name_en")
            ) -> Tuple[Optional[Dict[str, Any]], List[Dict[str, Any]]]:
    """``(exact, nearest)`` of ``entries`` (each with its names under ``keys``) for ``name``: ``exact`` is the entry one
    of whose names is the same, else None; ``nearest`` at most five, best first, ``exact`` at their head."""
    wanted = variants(name)
    if not wanted[0]:
        return None, []
    words = [_words(v) for v in wanted]
    exact: List[Tuple[int, int, Dict[str, Any]]] = []
    scored: List[Tuple[float, int, int, Dict[str, Any]]] = []
    top: List[float] = []                                    # the best scores so far: a name that can't beat them is left
    matcher = difflib.SequenceMatcher(autojunk=False)
    for n, entry in enumerate(entries):
        best = 0.0
        names = [normalise(entry.get(k)) for k in keys if entry.get(k)]
        for other in names:
            theirs = _words(other)
            matcher.set_seq2(other)
            for i, v in enumerate(wanted):
                if _same(v, other):
                    exact.append((i, n, dict(entry)))       # the words as typed before a synonym
                    best = 2.0
                    break
                common = len(words[i] & theirs)
                shared, weight = 0.5 * common / len(words[i]) + 0.2 * common / max(1, len(theirs)), 0.3
                if not common:                               # no word of it: a typing mistake ("Sqat"), or another name
                    weight = 0.6
                if len(top) == NEAREST and shared + weight < top[0]:
                    continue
                matcher.set_seq1(v)
                if not common and (matcher.real_quick_ratio() < 0.6 or matcher.quick_ratio() < 0.6):
                    continue
                best = max(best, shared + weight * matcher.ratio())
            if best >= 2.0:
                break
        if MIN_SCORE <= best < 2.0:
            scored.append((-best, len(names[0]) if names else 0, n, dict(entry)))
            (heapq.heappush if len(top) < NEAREST else heapq.heappushpop)(top, best)
    exact.sort(key=lambda x: (x[0], x[1]))
    scored.sort(key=lambda x: x[:3])
    head = exact[0][2] if exact else None
    out = [x[2] for x in exact] + [x[3] for x in scored]
    return head, out[:NEAREST]
