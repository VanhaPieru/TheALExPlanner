"""Small sport-agnostic helpers shared by the engine and the sport modules (no I/O)."""
from __future__ import annotations

import math
import re
import unicodedata
from typing import Any, Optional

from alex.messages import msg as _m


def excel_round(x: float) -> int:
    """ROUND(x, 0) as Excel does it: half away from zero (Python's round() is half-to-even)."""
    return math.floor(abs(x) + 0.5) * (1 if x >= 0 else -1)


_MMSS = re.compile(r"\s*(\d+):(\d{1,2})(?:\.(\d))?\s*")


def parse_mmss(v: Optional[str]) -> Optional[float]:
    """"4:34" -> 274 seconds (minutes may exceed 59). None or "" -> None. Raises ValueError otherwise.
    QoL-15 (D-W251): a pace typed per mile is stored per km with tenths of a second, "6:10.3" -> 370.3 (a float);
    whole-second values stay ints, so every metric result is unchanged."""
    if v is None or v == "":
        return None
    m = _MMSS.fullmatch(str(v))
    if not m:
        raise ValueError(_m("util.expected_mmss", "expected mm:ss, got {value}", value=repr(v)))
    sec = int(m.group(1)) * 60 + int(m.group(2))
    return sec if m.group(3) is None or m.group(3) == "0" else sec + int(m.group(3)) / 10


def valid_rest(v: Any, none: bool = False) -> bool:
    """A rest between sets (WP17): m:ss above 0:00 or "lap"; ``none``: "none" as well (a line's own rest)."""
    if v == "lap" or (none and v == "none"):
        return True
    try:
        return bool(parse_mmss(v))
    except ValueError:
        return False


def rest_message(v: Any, none: bool = False, send_off: bool = False) -> str:
    """What a rest that isn't valid could be. ``send_off``: "@m:ss" as well, in a sport that has it."""
    if send_off:
        return _m("util.rest_or_send_off", "Rest must be m:ss above 0:00, \"lap\" or \"none\" (or @m:ss in a sport with "
                  "send-offs), got {value}", value=f'"{v}"')
    if none:
        return _m("strength.rest_value", "Rest must be m:ss above 0:00, \"lap\" or \"none\", got {value}", value=f'"{v}"')
    return _m("strength.workout_rest", "Rest must be m:ss above 0:00 or \"lap\", got {value}", value=f'"{v}"')


def one_line(text: Optional[str]) -> str:
    """``text`` with its line breaks and runs of spaces as one space."""
    return " ".join((text or "").split())


_HMM = re.compile(r"\s*(\d{1,2}):([0-5]\d)\s*")
HMM_MAX_SEC = 24 * 3600                 # the longest duration one may type (``typed_hmm``)


def parse_hmm(v: Optional[str]) -> Optional[int]:
    """A session's duration (WP17, D-W357): "1:15" (h:mm) -> 4500 seconds. None or "" -> None. Raises ValueError
    otherwise ("0:00" included: a duration is above zero). One above 24:00 is read (a file may hold it); what is typed or
    saved goes through ``typed_hmm``."""
    if v is None or v == "":
        return None
    m = _HMM.fullmatch(str(v))
    sec = int(m.group(1)) * 3600 + int(m.group(2)) * 60 if m else 0
    if not sec:
        raise ValueError(_m("util.expected_hmm", "expected a duration h:mm (such as 1:15), got {value}", value=repr(v)))
    return sec


def typed_hmm(v: Optional[str]) -> Optional[int]:
    """``parse_hmm`` of a duration someone gives: ValueError above 24:00 too."""
    sec = parse_hmm(v)
    if sec is not None and sec > HMM_MAX_SEC:
        raise ValueError(_m("util.duration_max", "a duration is at most 24:00 (h:mm), got {value}", value=str(v).strip()))
    return sec


def fmt_hours(sec: float) -> str:
    """A long duration as names and totals show it, whole minutes: "1h15", "2h", "45 min"."""
    minutes = excel_round(sec / 60)
    h, m = divmod(abs(minutes), 60)
    text = f"{h}h{m:02d}" if h and m else f"{h}h" if h else f"{m} min"
    return ("-" if minutes < 0 else "") + text


def fmt_mmss(sec: float) -> str:
    """274 -> "4:34" (rounded to whole seconds)."""
    sec = int(round(sec))
    return f"{sec // 60}:{sec % 60:02d}"


#: WP10c (D-W190): a session's or plan day's time of day. Absent (None) = any time.
SLOTS = ("am", "pm")


def slot_rank(slot: Optional[str]) -> int:
    """The order of the sessions of one day by their slot: am, any time (no slot), pm."""
    return 0 if slot == "am" else 2 if slot == "pm" else 1


def session_key(entry) -> tuple:
    """Sort key of calendar sessions: by date, then slot (am, any, pm), then id (a stable order; D-W190). The legs of a
    multisport session stay together, in their order: its id stands for theirs."""
    multi = getattr(entry, "multi", None)
    return (entry.date, slot_rank(getattr(entry, "slot", None)), *((multi.id, multi.leg) if multi else (entry.id, 0)))


def fold_name(text: Any) -> str:
    """A name as it is compared: lower case, no accents, every run of other characters one space ("Step-up" and
    "step up" are one name; "Fente à pied" -> "fente a pied")."""
    plain = unicodedata.normalize("NFKD", str(text or "")).encode("ascii", "ignore").decode("ascii")
    return " ".join(re.sub(r"[^a-z0-9]+", " ", plain.lower()).split())


def fmt_number(x: float) -> str:
    """A number as names show it: whole numbers without decimals ("5", "42.2")."""
    return str(int(round(x))) if abs(x - round(x)) < 1e-9 else f"{x:g}"
