"""The race days the app proposes (WP17 M8, docs/sports/multisport.md#race-days) and the brick of quick add
(sports/multisport.md#actions-on-a-group):
what names sports together, so that ``alex/race_day.py`` and ``alex/quick_add.py`` name none.

The distances are the usual ones and each can be typed over: races differ. The zones are starting values, never advice on
how to pace a race; a race without one, or a zone the athlete deleted, leaves the workout's own target.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Dict, Mapping, Optional, Tuple

#: The planned transitions a race starts with, m:ss.
T1, T2 = "3:00", "2:00"
#: What ``brick 1h + 5 km`` is made of, in order, and the words that start such a line (compared in lower case).
BRICK = ("bike", "run")
BRICK_WORDS = ("brick", "enchaînement", "enchainement")


@dataclass(frozen=True)
class Race:
    """One proposed race. ``legs``: (sport, metres) in order; ``gaps``: the transition after each leg but the last;
    ``zones``: sport -> the zone its leg starts with."""
    key: str
    name: str
    name_fr: str
    legs: Tuple[Tuple[str, int], ...]
    gaps: Tuple[str, ...]
    zones: Mapping[str, str] = field(default_factory=dict)

    def title(self, lang: str) -> str:
        return self.name_fr if lang == "fr" else self.name

    @property
    def sports(self) -> Tuple[str, ...]:
        return tuple(dict.fromkeys(sport for sport, _ in self.legs))


def _tri(key: str, name: str, name_fr: str, swim: int, bike: int, run: int, zones: Dict[str, str]) -> Race:
    return Race(key, name, name_fr, (("swim", swim), ("bike", bike), ("run", run)), (T1, T2), zones)


def _du(key: str, name: str, name_fr: str, first: int, bike: int, last: int) -> Race:
    return Race(key, name, name_fr, (("run", first), ("bike", bike), ("run", last)), (T1, T2), {"bike": "bike_sweet_spot"})


RACES: Tuple[Race, ...] = (
    _tri("tri_sprint", "Sprint triathlon", "Triathlon sprint", 750, 20000, 5000,
         {"swim": "swim_css", "bike": "bike_threshold"}),
    _tri("tri_olympic", "Olympic triathlon", "Triathlon olympique", 1500, 40000, 10000,
         {"swim": "swim_endurance", "bike": "bike_sweet_spot"}),
    _tri("tri_703", "70.3 (half)", "70.3 (demi)", 1900, 90000, 21100, {"swim": "swim_endurance", "bike": "bike_tempo"}),
    _tri("tri_full", "Full distance", "Longue distance", 3800, 180000, 42200,
         {"swim": "swim_easy", "bike": "bike_endurance"}),
    _du("du_sprint", "Sprint duathlon", "Duathlon sprint", 5000, 20000, 2500),
    _du("du_standard", "Duathlon", "Duathlon", 10000, 40000, 5000),
    Race("aquathlon", "Aquathlon", "Aquathlon", (("swim", 1000), ("run", 5000)), (T2,), {"swim": "swim_endurance"}),
)


def race_of(key: Optional[str]) -> Optional[Race]:
    return next((r for r in RACES if r.key == key), None)
