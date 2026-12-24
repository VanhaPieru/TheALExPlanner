"""Imperial units (QoL-15, ``docs/language-and-units.md#units``, D-W250…D-W259): miles as a way of showing and typing.

Everything stored or computed stays metric: ``workspace.json`` (``km``, ``*_km``, paces as m:ss per km), the engine's
arithmetic, the API's numbers, Garmin's numbers and share files. This module only turns those numbers into the text the
server writes in the workspace's units (``settings.units``: step summaries, target texts, progression notes, the
``{dist}`` placeholder, messages), and turns values typed in miles back into the stored metric values.

One constant: 1 mi = 1.609344 km (the international mile). No yards, no feet, no speed. Rep lengths are never
converted (a set keeps the unit it was typed in, D-W252). Pure, no I/O. The front end's twin is ``web/units.js``.
"""
from __future__ import annotations

import math
from dataclasses import dataclass
from typing import Any, Optional

#: km in one international mile (exact).
MI_KM = 1.609344

METRIC_SYSTEM, IMPERIAL_SYSTEM = "metric", "imperial"
SYSTEMS = (METRIC_SYSTEM, IMPERIAL_SYSTEM)


def round_half_up(x: float, decimals: int = 0) -> float:
    """``x`` rounded half away from zero (as the front end's ``Math.round`` on positive values and Excel do)."""
    f = 10 ** decimals
    return math.floor(abs(x) * f + 0.5 + 1e-9) / f * (1 if x >= 0 else -1)


def trim(x: float, decimals: int) -> str:
    """``x`` to ``decimals`` places with trailing zeros dropped: 6.20 -> "6.2", 10.0 -> "10", 6.214 -> "6.21"."""
    s = f"{round_half_up(x, decimals):.{decimals}f}"
    if "." in s:
        s = s.rstrip("0").rstrip(".")
    return "0" if s in ("-0", "") else s


def km_from_mi(mi: float) -> float:
    """A distance typed in miles as stored: km to 3 decimals, whole metres (6.2 mi -> 9.978 km; D-W251)."""
    return round(mi * MI_KM, 3)


def mi_from_km(km: float) -> float:
    return km / MI_KM


def pace_sec_per_km(sec_per_mi: float) -> float:
    """A pace typed per mile as seconds per km, to 0.1 s (9:56 /mi -> 370.3 s/km; D-W251)."""
    return round(sec_per_mi / MI_KM, 1)


def fmt_pace_stored(sec_per_km: float) -> str:
    """A pace as stored in the file: "m:ss", with tenths only when the value has them ("6:10.3"; D-W251)."""
    tenths = int(round_half_up(sec_per_km * 10))
    whole, t = divmod(tenths, 10)
    base = f"{whole // 60}:{whole % 60:02d}"
    return base if t == 0 else f"{base}.{t}"


def fmt_mmss(sec: float) -> str:
    """Seconds -> "m:ss", whole seconds (``alex.util.fmt_mmss``, so a metric text is the one it always was)."""
    from alex.util import fmt_mmss as _f
    return _f(sec)


@dataclass(frozen=True)
class Units:
    """The workspace's display units. ``Units()`` is metric; ``units_of(settings)`` reads ``settings.units``."""
    system: str = METRIC_SYSTEM

    @property
    def imperial(self) -> bool:
        return self.system == IMPERIAL_SYSTEM

    @property
    def dist_unit(self) -> str:
        """The unit word of a distance: "km" or "mi"."""
        return "mi" if self.imperial else "km"

    @property
    def pace_unit(self) -> str:
        """The unit of a pace: "/km" or "/mi"."""
        return "/mi" if self.imperial else "/km"

    # ------------------------------------------------------------------ distances
    def dist_value(self, km: float) -> float:
        """A distance in km as a number in the display unit."""
        return km / MI_KM if self.imperial else km

    def dist(self, km: float, decimals: int = 1) -> str:
        """A distance with its unit, trailing zeros dropped: "6.2 mi", "10 km"."""
        return f"{trim(self.dist_value(km), decimals)} {self.dist_unit}"

    def dist_up(self, km: float, decimals: int = 2) -> str:
        """A minimum distance with its unit, rounded up so that typing it is enough ("use at least 3.11 mi")."""
        f = 10 ** decimals
        return f"{trim(math.ceil(self.dist_value(km) * f - 1e-6) / f, decimals)} {self.dist_unit}"

    def name_dist(self, km: float) -> str:
        """The ``{dist}`` placeholder of name patterns and descriptions (D-W254): metric exactly what ``{km} km`` gives;
        imperial miles to 2 decimals, trailing zeros dropped ("6.2 mi", "6.21 mi")."""
        if not self.imperial:
            from alex.util import fmt_number
            return f"{fmt_number(km)} km"
        return f"{trim(km / MI_KM, 2)} mi"

    def km_from(self, value: float) -> float:
        """A distance typed in the display unit, as stored (km; miles to 3 decimals of km)."""
        return km_from_mi(value) if self.imperial else value

    # ------------------------------------------------------------------ paces
    def per_dist(self, sec_per_km: float) -> float:
        """Seconds per km as seconds per display unit (a pace, an offset or a tolerance)."""
        return sec_per_km * MI_KM if self.imperial else sec_per_km

    def pace(self, sec_per_km: float) -> str:
        """A pace in the display unit, whole seconds, without the unit: "9:55"."""
        return fmt_mmss(self.per_dist(sec_per_km))

    def pace_text(self, sec_per_km: float) -> str:
        """A pace with its unit: "9:55/mi"."""
        return f"{self.pace(sec_per_km)}{self.pace_unit}"


METRIC = Units(METRIC_SYSTEM)
IMPERIAL = Units(IMPERIAL_SYSTEM)


def units_of(source: Any = None) -> Units:
    """The units of a workspace, its settings, or a ``settings.units`` value; metric for anything else."""
    if isinstance(source, Units):
        return source
    if source is not None and not isinstance(source, str):
        source = getattr(source, "settings", source)
        source = getattr(source, "units", None) if not isinstance(source, dict) else source.get("units")
    return IMPERIAL if source == IMPERIAL_SYSTEM else METRIC


def or_metric(units: Optional[Units]) -> Units:
    return units if units is not None else METRIC
