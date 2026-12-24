"""Sport modules (docs/architecture.md#the-parts). The core never switches on a sport name; it looks the module up here.

``run`` (WP1), ``strength`` (WP17 M2a), ``bike`` (M5) and ``swim`` (M6).

*Installed* = the app has a module for it; *enabled* = the athlete uses it (``profile.sports``, D-W354). What an athlete
sees, what an activity can be linked to and what a write may create follow the enabled sports; reading what is already
in the file only needs the module.
"""
from __future__ import annotations

from typing import Any, Dict, List, Optional, Sequence

from alex.sports.base import DISTANCE, SportModule

_MODULES: Dict[str, SportModule] = {}
#: What ``profile.sports`` left out means (D-W354): every athlete from before it runs.
DEFAULT_SPORTS = ("run",)


def _load() -> None:
    if not _MODULES:
        from alex.sports.bike import BikeSport
        from alex.sports.run import RunSport
        from alex.sports.strength import StrengthSport
        from alex.sports.swim import SwimSport
        for m in (RunSport(), StrengthSport(), BikeSport(), SwimSport()):
            _MODULES[m.key] = m


def installed_sports() -> List[SportModule]:
    """Every installed sport module, in registration order."""
    _load()
    return list(_MODULES.values())


def enabled_keys(profile: Any) -> List[str]:
    """The keys of the athlete's enabled sports, in display order (``profile.sports``, D-W354); a key without a module is
    left out, and an athlete is never left without a sport."""
    _load()
    listed = [k for k in dict.fromkeys(getattr(profile, "sports", None) or ()) if k in _MODULES]
    return listed or list(DEFAULT_SPORTS)


def enabled_sports(profile: Any) -> List[SportModule]:
    """The modules of ``enabled_keys`` (validation runs each one's profile checks)."""
    return [get_sport(k) for k in enabled_keys(profile)]


def counts_km(key: str) -> bool:
    """Whether a sport's sessions count in the week's km (D-W358): the ones usually sized by a distance."""
    try:
        return get_sport(key).size_kind() == DISTANCE
    except KeyError:
        return False


def sport_for_activity(type_key: Optional[str], sports: Optional[Sequence[str]] = None) -> Optional[str]:
    """QoL-18, planned-vs-done.md#matching: the key of the first of ``sports`` (``enabled_keys``; None = the default
    sports) that accepts a completed Garmin activity of type ``type_key`` (``SportModule.garmin_activity_types``), or
    None: an "other" activity, never linked to a session. A run-only athlete's rides stay "other" (D-W356)."""
    _load()
    keys = DEFAULT_SPORTS if sports is None else sports
    return next((k for k in keys if k in _MODULES and _MODULES[k].accepts_activity(type_key)), None)


def get_sport(key: str) -> SportModule:
    """The module serving the ``sport`` field value ``key``. Raises KeyError for a sport without a module."""
    _load()
    try:
        return _MODULES[key]
    except KeyError:
        from alex.messages import msg as _m                    # QoL-17: a coded message (profile.zone_row shows it)
        raise KeyError(_m("sport.no_module", "no sport module for '{key}'", key=str(key))) from None
