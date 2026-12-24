"""Heart rates from a % of the max HR, of the reserve or of the LTHR (docs/data-model.md#zones-and-types), the same rule
in every sport with HR zones (run, bike). What a missing value means is the sport's to say: an error for a run, another
target for a ride.
Pure (WP17 M5; it was ``alex/sports/run.py``'s)."""
from __future__ import annotations

from alex.model import ProfileHr
from alex.util import excel_round

BASES = ("max", "hrr", "lthr")


def usable(basis: str, hr: ProfileHr) -> bool:
    """Whether ``hr`` has the values a zone on ``basis`` needs."""
    if basis == "max":
        return hr.max is not None
    if basis == "hrr":
        return hr.max is not None and hr.rest is not None
    return basis == "lthr" and hr.lthr is not None


def bpm(pct: float, basis: str, hr: ProfileHr) -> int:
    """``pct`` % of ``basis`` in whole bpm, rounded half away from zero as Excel does (``usable`` first)."""
    if basis == "max":
        return excel_round(pct / 100 * hr.max)
    if basis == "hrr":
        return excel_round(hr.rest + pct / 100 * (hr.max - hr.rest))
    return excel_round(pct / 100 * hr.lthr)
