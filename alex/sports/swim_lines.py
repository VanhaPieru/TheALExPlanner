"""Swim lines as text (WP17 M6, docs/sports/swim.md#names-and-typed-lines): the words of a line, a line written as one
text ("8×25 kick, kickboard, on 0:40"), and the reader of what an athlete types or pastes, in English and French.

The reader never drops a word: what it can't place is named in a message and the whole line stays unread. ``@`` before a
time is a send-off, before a zone the target. A pace is never read (paces come from the zones), and a length written in
another unit than the pool's stops its line: nothing is converted. Words with two possible meanings are refused, with a
message that shows how to write each. Pure: nothing is saved, no I/O.
"""
from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass, field
from functools import lru_cache
from typing import Any, Dict, List, NamedTuple, Optional, Sequence, Tuple

from alex.messages import msg as _m
from alex.model import Block, CssSpec, Zone
from alex.util import fmt_mmss, one_line, parse_mmss

WARM_UP, SWIM, MAIN, COOL_DOWN = "Warm-up", "Swim", "Main", "Cool-down"
LINE_TYPES = (WARM_UP, SWIM, MAIN, COOL_DOWN)
STROKES = ("free", "back", "breast", "fly", "im", "mixed", "any")
DRILLS = ("kick", "pull", "drill")
EQUIPMENT = ("fins", "kickboard", "paddles", "pull_buoy", "snorkel")
EFFORTS = ("recovery", "easy", "moderate", "hard", "very_hard", "all_out", "ascend", "descend")
NONE = "none"
TIME_UNITS = {"s": 1, "min": 60}
#: Limits (sports/swim.md#data).
REPS_MAX, DISTANCE_MAX, TIME_MAX_MIN = 99, 10000, 180
OFFSET_MAX = 60                                  # a zone's seconds beside the CSS, either way
#: Words a line shows otherwise than by their key.
_SHOWN = {"im": "IM", "any": "choice", "pull_buoy": "pull buoy"}


# ============================================================================= rests
class Rest(NamedTuple):
    """What follows a swim: ``kind`` "none", "lap", "time" or "send_off" (``sec`` from one start to the next)."""
    kind: str
    sec: float = 0.0


NO_REST, LAP_REST = Rest("none"), Rest("lap")


def read_rest(value: Any) -> Rest:
    """``rest`` or ``after`` as it is stored: "0:20", "@1:50", "lap", "none". Raises ``ValueError``."""
    if value in ("lap", "none"):
        return Rest(value)
    text = str(value)
    try:
        sec = parse_mmss(text[1:] if text.startswith("@") else text)
    except ValueError:
        sec = None
    if not sec:
        raise ValueError(_m("sport_swim.rest_value", "a rest is m:ss above 0:00, @m:ss (a send-off), \"lap\" or \"none\", "
                            "got {value}", value=f'"{value}"'))
    return Rest("send_off" if text.startswith("@") else "time", sec)


def rest_value(rest: Rest) -> str:
    """The rest as it is stored."""
    if rest.kind in ("lap", "none"):
        return rest.kind
    return ("@" if rest.kind == "send_off" else "") + fmt_mmss(rest.sec)


def seconds_text(sec: float) -> str:
    """A rest as a line shows it: "20 s", "1:30"."""
    return f"{sec:g} s" if sec < 60 else fmt_mmss(sec)


# ============================================================================= a line's values and its text
@dataclass(frozen=True)
class LineValues:
    """A line with its defaults filled in. ``unit``: the pool's ("m", "yd") for a distance, "s" or "min" for a time, None
    without a length (until the lap button). ``zone``: the zone's key, its type's default one included."""
    type: str = SWIM
    reps: int = 1
    length: Optional[float] = None
    unit: Optional[str] = None
    stroke: str = "free"
    drill: Optional[str] = None
    equipment: Optional[str] = None
    zone: Optional[str] = None
    zone_name: Optional[str] = None
    rest: Optional[str] = None
    after: Optional[str] = None
    note: Optional[str] = None

    @property
    def is_distance(self) -> bool:
        return self.length is not None and self.unit not in TIME_UNITS


def number(x: float) -> str:
    """"200", "33.33": at most two decimals, none when whole."""
    return f"{x:.2f}".rstrip("0").rstrip(".")


def length_text(v: LineValues, with_unit: bool) -> str:
    if v.length is None:
        return "until lap"
    return number(v.length) + (f" {v.unit}" if with_unit or not v.is_distance else "")


def spoken(name: str) -> str:
    """A name in the middle of a line: "Easy" -> "easy", "CSS" and "VO2max" as they are."""
    return name.lower() if name[1:] == name[1:].lower() else name


def _word(key: str) -> str:
    return _SHOWN.get(key, key)


def _rest_text(rest: Rest) -> str:
    if rest.kind == "send_off":
        return "on " + fmt_mmss(rest.sec)
    return seconds_text(rest.sec) if rest.kind == "time" else rest.kind


def line_text(v: LineValues, with_unit: bool = True) -> str:
    """The line as one text (sports/swim.md#names-and-typed-lines): "10×200 m CSS / 20 s". Without ``with_unit`` a
    distance has no unit, as an athlete types it; the reader gives the same line back."""
    head = (f"{v.reps}×" if v.reps > 1 else "") + length_text(v, with_unit)
    words = [head, v.drill, _word(v.stroke) if v.stroke != "free" else None, spoken(v.zone_name) if v.zone_name else None]
    out = " ".join(w for w in words if w)
    if v.equipment:
        out += f", {_word(v.equipment)}"
    if v.rest and not (v.after and v.reps == 1):          # one swim has one rest: ``after`` is the one that is sent
        rest = read_rest(v.rest)
        out += ("," if rest.kind == "send_off" and v.equipment else "" if rest.kind == "send_off" else " /") + " " + _rest_text(rest)
    if v.after:
        out += f", then {_rest_text(read_rest(v.after))}"
    note = one_line(v.note)
    return out + (f" · {note}" if note else "")


# ============================================================================= what a value may be (the validator's too)
def _num(v: Any) -> bool:
    return isinstance(v, (int, float)) and not isinstance(v, bool)


def reps_problem(v: Any) -> Optional[str]:
    if v is None or (_num(v) and float(v).is_integer() and 1 <= v <= REPS_MAX):
        return None
    return _m("sport_swim.reps_value", "Reps must be a whole number from 1 to {max}", max=REPS_MAX)


def length_problem(length: Any, unit: Optional[str]) -> Optional[str]:
    """Why a line can't have this length, None when it can."""
    if length is None:
        return None
    if unit in TIME_UNITS:
        if _num(length) and 1 <= length * TIME_UNITS[unit] <= TIME_MAX_MIN * 60:
            return None
        return _m("sport_swim.time_value", "a time must be from 1 second to {max} minutes", max=TIME_MAX_MIN)
    if _num(length) and 0 < length <= DISTANCE_MAX and abs(length * 100 - round(length * 100)) < 1e-6:
        return None
    return _m("sport_swim.distance_value", "a distance must be above 0 and at most {max}, with at most 2 decimals",
              max=DISTANCE_MAX)


def send_off_problem(length: Any, *rests: Optional[Rest]) -> Optional[str]:
    """A send-off needs a swim whose end is known."""
    if length is None and any(r is not None and r.kind == "send_off" for r in rests):
        return _m("sport_swim.send_off_on_lap", "a swim until the lap button can't have a send-off: the time left isn't "
                  "known")
    return None


def round_in_round() -> str:
    return _m("sport_swim.round_in_round", "a round can't be inside a round")


# ============================================================================= the reader's words
# Everything is matched on ``_plain`` text: lower case, no accents, one character for one, so that a match gives the
# athlete's own words back. Only accents go: "²" or "⅛" stays what it is, so it is unread instead of a digit.
def _plain(text: str) -> str:
    out = []
    for c in text:
        base = unicodedata.normalize("NFD", c)[:1].lower()
        out.append({"×": "x", "*": "x", "−": "-", "–": "-", "—": "-", "’": "'", "′": "'", "″": '"', "“": '"',
                    "”": '"'}.get(c, base if len(base) == 1 else " "))
    return "".join(out)


_TYPES = {WARM_UP: ("wu", "w/u", "warm-up", "warm up", "warmup", "echauffement"),
          MAIN: ("main set", "main", "principal", "serie principale"),
          COOL_DOWN: ("cd", "c/d", "cool-down", "cool down", "cooldown", "retour au calme"),
          SWIM: ("swim", "nage")}
_STROKES = {"free": ("freestyle", "free", "crawl", "libre", "nage libre"),
            "back": ("backstroke", "back stroke", "back", "dos"),
            "breast": ("breaststroke", "breast stroke", "breast", "brasse"), "fly": ("butterfly", "fly", "papillon"),
            "im": ("individual medley", "im", "4 nages", "qni"), "mixed": ("mixed", "mixte"),
            "any": ("any stroke", "choice", "au choix")}
_DRILLS = {"kick": ("kick", "battements", "battement", "jambes"), "pull": ("pull", "bras"),
           "drill": ("drills", "drill", "educatifs", "educatif")}
_EQUIPMENT = {"fins": ("fins", "palmes"), "kickboard": ("kickboard", "kick board", "board", "planche"),
              "paddles": ("paddles", "plaquettes"),
              "pull_buoy": ("pull buoy", "pull-buoy", "pullbuoy", "buoy"), "snorkel": ("snorkel", "tuba")}
_EFFORTS = {"recovery": ("recovery", "recuperation"), "easy": ("easy", "facile"),
            "moderate": ("moderate", "modere", "moderee", "endurance"), "hard": ("hard", "fort"),
            "very_hard": ("very hard", "very fast", "tres fort", "tres rapide", "fast", "rapide"),
            "all_out": ("all out", "all-out", "a fond", "sprint")}
#: The names of the zones the reader proposes for an effort no zone has.
_EFFORT_NAMES = {"en": {"recovery": "Recovery", "easy": "Easy", "moderate": "Moderate", "hard": "Hard",
                        "very_hard": "Very hard", "all_out": "All out"},
                 "fr": {"recovery": "Récupération", "easy": "Facile", "moderate": "Modéré", "hard": "Fort",
                        "very_hard": "Très fort", "all_out": "À fond"}}

_END = r"(?![a-z0-9])"
_FRACTIONS = {"½": 1 / 2, "⅓": 1 / 3, "⅔": 2 / 3, "¼": 1 / 4, "¾": 3 / 4}
_FRACTION = "[" + "".join(_FRACTIONS) + "]"
_SEC_WORD = r"(?:secondes?|seconds?|secs?|s|\"|'')"
_MIN_WORD = r"(?:minutes?|mins?|mn|'(?!'))"
_TIME = (rf"(?:\d{{1,3}}:[0-5]\d(?![\d:])|:[0-5]\d(?!\d)|\d{{1,3}}\s*{_MIN_WORD}\s*[0-5]\d(?!\d)(?:\s*{_SEC_WORD}{_END})?"
         rf"|\d{{1,3}}[.,]\d{{1,2}}\s*{_MIN_WORD}{_END}|(?:\d{{1,3}}\s?)?{_FRACTION}\s*{_MIN_WORD}{_END}"
         rf"|\d{{1,3}}\s*(?:{_MIN_WORD}|{_SEC_WORD}){_END})")
_EASY_OR_REST = r"(?:recup(?:eration)?|recovery)"                 # an easy swim, or a pause
_REST_WORD = rf"(?:of\s+rest|rest|(?:de\s+)?(?:repos|{_EASY_OR_REST}))"
_REST_BEFORE = rf"(?:rest|repos|{_EASY_OR_REST}|ri|r)"
_LAP = r"(?:the\s+)?lap(?:\s+button)?"
#: What stands before a send-off: "@", "on", "départ à", "dép.:".
_ON = (rf"(?:@|(?:on(?:\s+the)?|every|toutes\s+les){_END}|dep(?:\.|art(?:\s+(?:aux|a|toutes\s+les))?)?(?![a-z]))"
       r"(?:\s*:(?!\d))?")


def _any(words: Sequence[str]) -> str:
    return "|".join(re.escape(w).replace(r"\ ", r"\s+") for w in sorted(words, key=len, reverse=True))


def _table(words: Dict[str, Tuple[str, ...]]) -> List[Tuple[re.Pattern, str]]:
    """The words of a table, the longest first: "pull buoy" before "pull"."""
    pairs = sorted(((w, key) for key, ws in words.items() for w in ws), key=lambda p: -len(p[0]))
    return [(re.compile(f"(?:{_any([w])}){_END}"), key) for w, key in pairs]


_TYPE_WORDS = _table(_TYPES)
_ANY_TYPE = _any([w for ws in _TYPES.values() for w in ws])
_PARTS = sorted([(p, name, key) for name, words in (("type", _TYPES), ("stroke", _STROKES), ("drill", _DRILLS),
                                                    ("equipment", _EQUIPMENT)) for p, key in _table(words)],
                key=lambda x: -len(x[0].pattern))
_EFFORT_WORDS = _table(_EFFORTS)
_HEADING = re.compile(rf"\s*({_ANY_TYPE})\s*(?::\s*)?")
_HEAD_TYPE = re.compile(rf"\s*({_ANY_TYPE})\s*[:\-]?\s+(?=[\d(])|\s*({_ANY_TYPE})\s*:\s*")
#: What a list has before its lines: "- ", "1) ", "2. ".
_BULLET = re.compile(r"\s*(?:[-–—•*]\s+|\d{1,2}\)\s*|\d{1,2}\.\s+)(?=\S)")
_REPS = re.compile(r"\s*(\d{1,4})\s*x\s*")
_LENGTH_LAP = re.compile(rf"(?:until\s+{_LAP}|jusqu'au\s+(?:bouton\s+)?lap|lap){_END}")
_ONE_TIME = re.compile(_TIME)
_UNIT = r"(?:metres?|meters?|m|yards?|yds?|ys?|verges?)"
_LENGTH = re.compile(rf"(\d{{1,2}}\s000(?!\d)|\d+(?:[.,]\d+|\s?{_FRACTION})?)\s*({_UNIT})?(?![a-z0-9:])")
_THOUSANDS = re.compile(r"[1-9]\d?,\d{3}")
#: Two numbers or one: "1.500", "4 100", "0,500", "100,50".
_TWO_NUMBERS = re.compile(r"\d+\.\d{3}(?!\d)|0,\d{3}(?!\d)|\d{1,2}\s(?!000)\d{3}(?!\d|\s*x)|\d+,\d+(?![\d:]|\s*x)")
_PACE = re.compile(r"@?\s*\d{1,2}:[0-5]\d(?:\.\d)?\s*(?:/|per|par|aux)\s*(?:100|50)\s*(?:yards?|yds?|m)?" + _END)
_SEND_OFF = re.compile(rf"{_ON}\s*({_TIME})")
_AFTER = re.compile(rf"(?:then|puis){_END}\s*(?:/\s*)?(?:(?P<off>{_ON})\s*(?P<at>{_TIME})|"
                    rf"(?:{_REST_BEFORE}\.?\s*[:=]?\s*)?(?P<rest>{_TIME})(?:\.?\s*{_REST_WORD}{_END})?|"
                    rf"(?:(?:rest|repos)\s+(?:until\s+|jusqu'au\s+(?:bouton\s+)?)?)?(?P<lap>{_LAP}){_END}|"
                    rf"(?P<none>none|no\s+rest|sans\s+repos){_END})(?=\s*(?:[,;.·/]|$))")      # not "then 5:00 easy"
_FIXED = re.compile(rf"/\s*(?P<a>{_TIME})(?:\.?\s*{_REST_WORD}{_END})?|(?P<b>{_TIME})\.?\s*{_REST_WORD}{_END}|"
                    rf"/?\s*{_REST_BEFORE}\.?\s*[:=]?\s*(?P<c>{_TIME})|/?\s*ri?\.?\s*[:=]?\s*(?P<d>\d{{1,3}}){_END}")
_LAP_REST = re.compile(rf"/\s*{_LAP}{_END}|(?:rest|repos)\s+(?:until\s+|jusqu'au\s+(?:bouton\s+)?)?{_LAP}{_END}|"
                       rf"{_LAP}\s+rest{_END}")
_NO_REST = re.compile(rf"/\s*none{_END}|no\s+rest{_END}|sans\s+repos{_END}")
#: The forms of a rest, in the order they are tried.
_RESTS = (_AFTER, _SEND_OFF, _FIXED, _LAP_REST, _NO_REST)
#: A swim or a pause: "recovery 200", "rest 1"; and "20 s récup" when it is all there is.
_UNCLEAR = re.compile(rf"/?\s*(?:rest|repos|{_EASY_OR_REST})\.?\s*[:=]?\s*(?!4\s+nages)\d+(?:\s*{_UNIT}{_END})?")
_UNCLEAR_TIME = re.compile(rf"(?P<time>{_TIME})\.?\s*(?:de\s+)?(?P<word>{_EASY_OR_REST}){_END}\.?")
_CSS = re.compile(rf"css\s*(?:([+-])\s*(?!{_TIME}\.?\s*{_REST_WORD}{_END}|\d+:)(\d{{1,3}})\s*(?:{_SEC_WORD})?)?{_END}")
_PLUS_REST = re.compile(rf"\+\s*(?:{_TIME}\.?\s*{_REST_WORD}|{_REST_BEFORE}\.?\s*[:=]?\s*{_TIME}|"
                        rf"{_REST_WORD}\s+{_LAP}){_END}")
#: A phrase that is a note, up to the next rest (its "then" too) or "@": "descend 1-4", "as 25 drill/25 swim", "progressif".
_PHRASE = re.compile(rf"(?:descend\w*|ascend\w*|build\w*|progressi\w*|as){_END}.*?(?=\s*,|\s*@|\s*(?<![a-z0-9])(?:"
                     rf"{_AFTER.pattern}|(?:(?:then|puis)\s+)?(?:{_SEND_OFF.pattern}|/\s*{_TIME}|"
                     rf"{_TIME}\.?\s*{_REST_WORD}|{_REST_BEFORE}\.?\s*[:=]?\s*\d|"
                     rf"/\s*(?:{_LAP}|none){_END}|(?:no\s+rest|sans\s+repos){_END}))|$)")
#: A phrase with lengths in it, which a "+" may go on: "as 25 drill + 25 swim".
_PARTED = re.compile(rf"(?<![a-z0-9])(?:as{_END}|(?:build\w*|progressi\w*)\s.*\d)")
_BRACKET = re.compile(r"\(([^()]*)\)|\[([^\[\]]*)\]")
#: Small words between two parts; one that leads to nothing is unread like any other.
_JOINER = re.compile(rf"w/|(?:with|avec|and|et|at|a|of|de|du|la|le){_END}|[@+&]|-(?=\s)")
_GAP = re.compile(r"[\s,;.]+")
_LEAD_GAP = re.compile(r"[\s,;.:]+")
_WORDS = re.compile(r"[^\s,;]+")
_ROUND = re.compile(r"\s*(\d{1,4})\s*(?:x|(?:rounds?|tours?)(?:\s+(?:of|de))?\s*:?)\s*\(")
_ROUND_WORDS = re.compile(r"\s*\d{1,4}\s*(?:rounds?|tours?)" + _END)
_NEXT_ITEM = re.compile(rf"\+\s*(?:(?:{_ANY_TYPE})\s*:?\s*)?(?:\d|until|rest|repos|{_EASY_OR_REST}\.?\s*[:=]?\s*\d)")
#: The next line of a round after a comma: "4x50 free, 100 easy".
_NEXT_IN_ROUND = re.compile(rf"[,;]\s+(?:\d{{1,2}}\s*x\s*\d|(\d+)\s*(?:{_UNIT})?"
                            rf"(?![a-z0-9:.,'\"]|\s*(?:{_SEC_WORD}|{_MIN_WORD}){_END}))")
#: A shorter length after a "+" isn't a swim, and a time that is one of the usual lengths may have been meant as one.
SHORTEST, USUAL = 15, 25
#: Up to here "2 min recovery" may have been meant as a rest.
LONGEST_REST = 5 * 60


def _seconds(text: str) -> int:
    """The seconds of a matched ``_TIME``."""
    t = re.sub(r"\s+", "", text)
    m = re.fullmatch(r"(\d*):(\d\d)", t)
    if m:
        return int(m.group(1) or 0) * 60 + int(m.group(2))
    m = re.fullmatch(rf"(\d+){_MIN_WORD}(\d\d)(?:{_SEC_WORD})?", t)
    if m:
        return int(m.group(1)) * 60 + int(m.group(2))
    m = re.fullmatch(rf"(\d+[.,]\d+){_MIN_WORD}", t)
    if m:                                                       # "2.5 min"
        return round(float(m.group(1).replace(",", ".")) * 60)
    m = re.fullmatch(rf"(\d*)({_FRACTION}){_MIN_WORD}", t)
    if m:                                                       # "1½ min"
        return round((int(m.group(1) or 0) + _FRACTIONS[m.group(2)]) * 60)
    n = int(re.match(r"\d+", t).group())
    return n * 60 if re.fullmatch(rf"\d+{_MIN_WORD}", t) else n


def _length(value: str) -> float:
    """The number of a matched ``_LENGTH``: "1 000", "1,500", "33⅓" (33.33), "33,33"."""
    if value[-1] in _FRACTIONS:
        return round(int(value[:-1]) + _FRACTIONS[value[-1]], 2)
    if re.search(r"\s", value) or _THOUSANDS.fullmatch(value):
        return int(re.sub(r"\D", "", value))
    return _whole(float(value.replace(",", ".")))


def _of_a_pool(value: float) -> bool:
    """Lengths of a pool that isn't a whole number long: 12.5, 33.33, 16.67, 133.33."""
    return any(abs(value * k - round(value * k / 25) * 25) < 0.11 for k in (2, 3))


# ============================================================================= the reader
class _Unread(Exception):
    """A line that isn't read: why, and a zone that would help."""

    def __init__(self, message: str, zone: Optional[Zone] = None):
        super().__init__(message)
        self.message, self.zone = message, zone


@dataclass
class _Line:
    """The parts of one line while it is read."""
    type: Optional[str] = None
    reps: int = 1
    length: Optional[float] = None
    unit: Optional[str] = None
    stroke: Optional[str] = None
    drill: Optional[str] = None
    equipment: Optional[str] = None
    target: Optional[str] = None
    twin: Optional[Tuple[str, str, str]] = None                # a word read as a zone that is a drill, a stroke... too
    rest: Optional[Rest] = None
    after: Optional[Rest] = None
    notes: List[str] = field(default_factory=list)


def _whole(x: float) -> float:
    return int(x) if float(x).is_integer() else x


# ---- words with two meanings: how to write each
def _rest_or_swim(words: str) -> _Unread:
    return _Unread(_m("sport_swim.rest_or_swim", "\"{words}\" can be a rest or a swim: write \"rest 0:30\" or \"200 easy\"",
                      words=words.strip()))


def _plus_time(words: str) -> _Unread:
    return _Unread(_m("sport_swim.plus_time", "\"{words}\" can be read in two ways: write \"/ 0:20\" for a rest, \"CSS+5\" "
                      "for a pace, or put the next line on a line of its own", words=words.strip()))


def _plus_line(words: str) -> _Unread:
    return _Unread(_m("sport_swim.plus_line", "\"{words}\" can be read in two ways: put the next line on a line of its own",
                      words=words.strip()))


class Reader:
    """Reads one text against the pool's unit and the swim zones of the workspace."""

    def __init__(self, zones: Sequence[Zone], pool_unit: str, lang: str = "en", taken: Sequence[str] = ()):
        self.zones, self.unit, self.lang = list(zones), pool_unit, lang
        self.taken = set(taken) | {z.key for z in zones}
        names = sorted(((" ".join(_plain(z.name).split()), z.key) for z in zones if z.name.strip()),
                       key=lambda p: -len(p[0]))
        # "CSS" isn't the name in "CSS+5"
        self.names = [(re.compile(f"(?:{_any([n])})(?![a-z0-9])(?!\\s*[+-]\\s*\\d)"), key) for n, key in names if n]
        self.warnings: List[str] = []                          # of the line being read, which is read all the same

    # ---- a whole text
    def read(self, text: str) -> List[Dict[str, Any]]:
        """One row per line of the text that isn't blank: ``{text, read, blocks, messages, zone}``. A row that is read may
        have ``messages`` too: what to look at in it."""
        rows: List[Dict[str, Any]] = []
        heading: Optional[str] = None
        for raw in text.splitlines():
            line = unicodedata.normalize("NFC", raw).strip()
            typed = "".join(c for c in line if unicodedata.category(c) != "Cf")       # a pasted invisible character
            if not typed.strip():
                continue
            row: Dict[str, Any] = {"text": line, "read": True, "blocks": [], "messages": [], "zone": None}
            rows.append(row)
            m = _BULLET.match(typed)
            typed = typed[m.end():] if m else typed
            m = _HEADING.fullmatch(_plain(typed))
            if m:
                heading = self._type(m.group(1))
                continue
            self.warnings = []
            try:
                row.update(blocks=self.line(typed, heading), messages=self.warnings)
            except _Unread as e:
                row.update(read=False, messages=[e.message], zone=e.zone)
        return rows

    @staticmethod
    def _type(word: str) -> str:
        return next(key for p, key in _TYPE_WORDS if p.fullmatch(word))

    # ---- one line of the text: one or more swim lines, rounds and rests, joined by "+"
    def line(self, text: str, heading: Optional[str] = None) -> List[Block]:
        m = _HEAD_TYPE.match(_plain(text))
        if m:
            named = self._type(m.group(1) or m.group(2))
            heading = heading if named == SWIM and heading else named
            text = text[m.end():]
        return [b for part in self._split(text, False) for b in self._item(part, heading, False)]

    def _shape(self, text: str) -> str:
        """``text`` as ``_plain`` gives it, without the signs that belong to a zone's name: "Z2 (aerobic)", "Easy+10"."""
        plain = _plain(text)
        for pattern, _ in self.names:
            plain = re.sub(rf"(?<![a-z0-9]){pattern.pattern}", lambda m: re.sub(r"[-+()\[\]·,;]", "_", m.group()), plain)
        return plain

    def _split(self, text: str, in_round: bool) -> List[str]:
        """``text`` at each "+" that starts another item (in a round at a comma too), outside brackets and before a note
        ("· ...")."""
        plain, out, depth, start = self._shape(text), [], 0, 0
        for i, c in enumerate(plain):
            if c in "([":
                depth += 1
            elif c in ")]":
                depth -= 1
            elif depth:
                continue
            elif c == "·":
                break
            elif (c == "+" and self._new_item(text, plain, start, i)) or (in_round and c in ",;"
                                                                          and self._new_in_round(plain, start, i)):
                out.append(text[start:i])
                start = i + 1
        return out + [text[start:]]

    @staticmethod
    def _new_in_round(plain: str, start: int, i: int) -> bool:
        m = _NEXT_IN_ROUND.match(plain, i)
        return bool(m) and not _PARTED.search(plain[start:i]) and (m.group(1) is None or (
            int(m.group(1)) > 0 and int(m.group(1)) % USUAL == 0))

    def _new_item(self, text: str, plain: str, start: int, i: int) -> bool:
        """Whether the "+" at ``i`` starts another item. Raises when it could mean two things."""
        before = plain[start:i]
        css = re.search(r"(?<![a-z0-9])css\s*$", before)
        if css:
            new = self._new_after_css(text, plain, start + css.start(), i)
            if new is not None:
                return new
        if not _NEXT_ITEM.match(plain, i):
            return False
        words = re.compile(r"\+\s*[^+,;/@()\[\]·]*").match(plain, i)
        said = text[i:words.end()]
        if _PLUS_REST.match(plain, i):
            reps = _ROUND.match(before) or _REPS.search(before)
            alone = re.match(r"\+\s*(?:rest|repos)", plain[i:]) and plain[words.end():words.end() + 1] == "+"
            if reps and int(reps.group(1)) > 1 and not alone and not self._has_rest(
                    before[before.rfind(")") + 1:] if _ROUND.match(before) else before):
                raise _plus_time(said)                         # after each one, or after the last?
            return True
        if _PARTED.search(before):
            raise _plus_line(before + said)
        m = re.compile(rf"\+\s*({_TIME})\s*(?=$|[,;+/@)])").match(plain, i)
        if m and not re.search(rf"\d\s*{_MIN_WORD}$", m.group(1)):
            raise _plus_time(said)
        m = re.compile(r"\+\s*(\d+)(?!\d)(?![\d.,:]*\s*[x:'\"])(?!\s*(?:s|m|sec|min|mn)[a-z]*" + _END + ")").match(plain, i)
        if m and int(m.group(1)) < SHORTEST:
            raise _plus_line(said)
        return True

    def _new_after_css(self, text: str, plain: str, css: int, i: int) -> Optional[bool]:
        """"CSS + n": False when it is the zone n seconds slower, True or None (as after any other word) when n starts
        another line."""
        m = re.compile(r"\+\s*(\d+)").match(plain, i)
        if not m:
            return None
        n, tail = int(m.group(1)), plain[m.end():]
        said = text[css:m.end()]
        apart = plain[i - 1].isspace() and plain[i + 1:i + 2].isspace()
        if re.match(rf"\s*x|[:.,]\d|\s?{_FRACTION}|\s*(?:{_UNIT}|{_MIN_WORD}){_END}", tail) or _PLUS_REST.match(plain, i):
            return None
        if re.match(rf"\s*{_SEC_WORD}{_END}", tail):
            if apart or n > OFFSET_MAX:
                raise _plus_time(said + text[m.end():m.end() + re.match(rf"\s*{_SEC_WORD}", tail).end()])
            return False
        if n > OFFSET_MAX:
            return True if n % USUAL == 0 else False
        if n % USUAL:
            return False
        rest = rf"\s*(?:$|[,;.]?\s*(?:/|{_ON}|{_TIME}|{_REST_BEFORE}\.?\s*[:=]?\s*\d|no\s+rest|sans\s+repos|·|\+|\)))"
        if re.match(rest, tail):
            if apart and not any(z.css is not None and z.css.offset_s == n for z in self.zones):
                raise _plus_line(said)
            return False
        if apart and re.match(r"\s*[a-z]", tail):
            return True
        if any(p.match(tail.lstrip()) for p, _ in _EFFORT_WORDS):
            return True
        raise _plus_line(said + tail)

    @staticmethod
    def _has_rest(plain: str) -> bool:
        return any(p.search(plain) for p in (_SEND_OFF, _FIXED, _LAP_REST, _NO_REST))

    def _item(self, text: str, heading: Optional[str], in_round: bool) -> List[Block]:
        plain = _plain(text)
        m = _ROUND.match(plain)
        if m:
            return [self._round(text, m, heading, in_round)]
        if _ROUND_WORDS.match(plain):
            raise _Unread(_m("sport_swim.round_form", "write a round on one line, with its lines in brackets: 3x(4x50 + 100 "
                             "easy) / 1:00"))
        m = _UNCLEAR_TIME.fullmatch(plain.strip())
        if m:
            if m.group("word") not in (" ".join(_plain(z.name).split()) for z in self.zones):
                raise _rest_or_swim(text)
            if _seconds(m.group("time")) <= LONGEST_REST:
                self.warnings.append(_m("sport_swim.swim_not_rest", "\"{words}\" is read as a swim: write \"rest 0:30\" for "
                                        "a rest", words=text.strip()))
            return [self._swim(text, heading)]
        rest = self._rest_alone(plain)
        return [rest if rest is not None else self._swim(text, heading)]

    def _rest_alone(self, plain: str) -> Optional[Block]:
        """"rest 1:00", "1:00 rest", "lap rest": a rest that is a block of its own."""
        plain = plain.strip()
        bracket = _BRACKET.fullmatch(plain)
        plain = (bracket.group(1) or bracket.group(2) or "").strip() if bracket else plain
        if self._name(plain, 0)[1] == len(plain):
            return None
        if _LAP_REST.fullmatch(plain):
            return Block(kind="step", type="Rest", ends="Lap button")
        m = _FIXED.fullmatch(plain)
        sec = self._fixed_seconds(m) if m else 0
        return Block(kind="step", type="Rest", ends="Time", time=fmt_mmss(sec)) if sec else None

    @staticmethod
    def _fixed_seconds(m: re.Match) -> int:
        """The seconds of a rest. "r15" is one; "r1" and "r200" aren't."""
        timed = m.group("a") or m.group("b") or m.group("c")
        if timed:
            return _seconds(timed)
        sec = int(m.group("d"))
        if sec < 5 or (sec >= 100 and sec % 50 == 0):
            raise _rest_or_swim(m.group())
        return sec

    def _round(self, text: str, m: re.Match, heading: Optional[str], in_round: bool) -> Block:
        if in_round:
            raise _Unread(round_in_round())
        reps = int(m.group(1))
        self._check(reps_problem(reps))
        plain, depth, end = self._shape(text), 1, m.end()
        while end < len(plain) and depth:
            depth += {"(": 1, ")": -1}.get(plain[end], 0)
            end += 1
        if depth:
            raise _Unread(_m("sport_swim.bracket_open", "the round's closing bracket is missing"))
        blocks = [b for part in self._split(text[m.end():end - 1], True) for b in self._item(part, heading, True)]
        out = Block(kind="repeat", reps=reps, blocks=blocks)
        tail = _plain(text[end:]).strip(" ,;")
        if tail:
            rest = self._rest_alone(tail) or (Block(kind="step", type="Rest", ends="Lap button")
                                              if re.fullmatch(rf"/\s*{_LAP}", tail) else None)
            if rest is None:
                raise _Unread(self._not_read([text[end:].strip(" ,;")]))
            blocks.append(rest)
            out.skip_last = True
        return out

    @staticmethod
    def _check(problem: Optional[str]) -> None:
        if problem:
            raise _Unread(problem)

    @staticmethod
    def _not_read(words: Sequence[str]) -> str:
        return _m("sport_swim.not_read", "not understood: {words}", words=", ".join(f'"{w}"' for w in words))

    # ---- one swim line
    def _swim(self, text: str, heading: Optional[str]) -> Block:
        got = _Line(type=heading)
        cut = self._shape(text).find("·")
        own_note = text[cut + 1:].strip() if cut >= 0 else ""
        text = text[:cut] if cut >= 0 else text
        said: List[Tuple[str, List[Tuple[str, Any]]]] = []     # brackets that say a rest, a drill or equipment
        for m in _BRACKET.finditer(self._shape(text)):
            inner = text[m.start() + 1:m.end() - 1].strip()
            parts = self._bracket(inner)
            if parts:
                said.append((m.group(), parts))
            elif inner:
                got.notes.append(inner)
            text = text[:m.start()] + " " * len(m.group()) + text[m.end():]
        plain = _plain(text)
        begin = self._lead(text, plain, got)
        pos = self._amount(plain, begin, got)
        if re.compile(r"(?<!\s)\+(?=[\s,;]|$)").match(plain, pos):      # "400+ easy": 400 or more
            raise _Unread(self._not_read([text[begin:pos + 1]]))
        unread = self._parts(text, plain, pos, got)
        for words, parts in said:
            for name, value in parts:
                if name in ("rest", "after") and getattr(got, name) not in (None, value):
                    unread.append(words)
                elif name in ("rest", "after"):
                    setattr(got, name, value)
                elif not self._set(name, value, got):
                    got.notes.append(_word(value))
        if unread:
            raise _Unread(self._not_read(unread))
        if got.twin:
            self.warnings.append(_m("sport_swim.word_is_zone", "\"{word}\" is read as your zone of that name",
                                    word=got.twin[2]))
        if got.reps == 1 and got.rest and got.after:
            raise _Unread(_m("sport_swim.two_rests", "a line without reps has one rest: \"400 easy / 1:00\""))
        self._check(send_off_problem(got.length, got.rest, got.after))
        if own_note:
            got.notes.append(own_note)
        return Block(kind="swim", type=got.type if got.type not in (None, SWIM) else None,
                     reps=got.reps if got.reps > 1 else None, length=got.length, unit=got.unit,
                     stroke=got.stroke if got.stroke != "free" else None, drill=got.drill, equipment=got.equipment,
                     target=got.target, rest=rest_value(got.rest) if got.rest else None,
                     after=rest_value(got.after) if got.after else None, note=" · ".join(n for n in got.notes if n) or None)

    def _bracket(self, inner: str) -> Optional[List[Tuple[str, Any]]]:
        """What brackets that hold only a rest, a drill or equipment say; None: they are a note."""
        plain, pos, out = _plain(inner), 0, []
        if not plain or self._name(plain, 0)[1] == len(plain):
            return None
        if _ONE_TIME.fullmatch(plain):
            self.warnings.append(_m("sport_swim.time_in_note", "\"({words})\" is only a note: write \"/ {words}\" for a "
                                    "rest, \"on {words}\" for a send-off", words=inner))
            return None
        if _UNCLEAR.fullmatch(plain):
            raise _rest_or_swim(inner)
        while pos < len(plain):
            gap = _GAP.match(plain, pos) or _JOINER.match(plain, pos)
            if gap:
                pos = gap.end()
                continue
            rest = self._rest_at(plain, pos)
            if rest is not None:
                out.append(rest[:2])
                pos = rest[2]
                continue
            hit = next(((name, key, m.end()) for p, name, key in _PARTS if name in ("drill", "equipment")
                        for m in [p.match(plain, pos)] if m), None)
            if hit is None:
                return None
            out.append(hit[:2])
            pos = hit[2]
        return out or None

    def _lead(self, text: str, plain: str, got: _Line) -> int:
        """Reads the words before the length ("easy 400", "IM 4x100"); returns where the length begins."""
        pos = 0
        while True:
            gap = _LEAD_GAP.match(plain, pos) if pos else re.compile(r"\s*").match(plain)
            pos = gap.end() if gap else pos
            four = re.compile(r"4\s+nages\s+\d").match(plain, pos)
            if not four and re.compile(rf"\d|{_FRACTION}|:\d|{_LENGTH_LAP.pattern}").match(plain, pos):
                timed = _ONE_TIME.match(plain, pos)
                if plain[:pos].strip() and timed and ":" in timed.group():       # "easy 1:00": a swim, or a rest?
                    raise _rest_or_swim(text[:timed.end()])
                return pos
            unclear = _UNCLEAR.match(plain, pos)
            if unclear and self._name(plain, pos)[1] < unclear.end():
                raise _rest_or_swim(text[pos:unclear.end()])
            end = None if pos >= len(plain) else self._zone(text, plain, pos, got) or self._word_at(plain, pos, got)
            if end is None:
                raise _Unread(_m("sport_swim.no_length", "a line starts with its length: 400, 10x200 or 10 min"))
            pos = end

    def _amount(self, plain: str, pos: int, got: _Line) -> int:
        """Reads "10x200" at ``pos``; returns where the rest of the line begins."""
        m = _REPS.match(plain, pos)
        if m:
            got.reps, pos = int(m.group(1)), m.end()
            self._check(reps_problem(got.reps))
        lap = _LENGTH_LAP.match(plain, pos)
        if lap:
            return lap.end()
        timed = _ONE_TIME.match(plain, pos)
        if timed:
            sec = _seconds(timed.group())
            got.length, got.unit = (sec // 60, "min") if sec and sec % 60 == 0 else (sec, "s")
            self._check(length_problem(got.length, got.unit))
            short = re.fullmatch(r"(\d+)\s*(?:s|')", timed.group())
            if short and int(short.group(1)) % USUAL == 0 and (timed.group()[-1] == "s" or got.reps > 1):
                self.warnings.append(_m("sport_swim.time_or_length", "\"{words}\" is read as a time: write {length} for a "
                                        "distance", words=timed.group(), length=short.group(1)))
            return timed.end()
        two = _TWO_NUMBERS.match(plain, pos)
        m = _LENGTH.match(plain, pos)
        thousands = two and _THOUSANDS.fullmatch(two.group())
        decimals = two and re.fullmatch(r"[1-9]\d*,\d+", two.group()) and _of_a_pool(float(two.group().replace(",", ".")))
        if two and not thousands and not decimals:
            raise _Unread(_m("sport_swim.two_numbers", "\"{words}\" can be read in two ways: write 1500, 33.33 or 4x100",
                             words=two.group()))
        if not m:
            raise _Unread(_m("sport_swim.no_length", "a line starts with its length: 400, 10x200 or 10 min"))
        got.length = _length(m.group(1))
        if m.group(1)[-1] in _FRACTIONS and not _of_a_pool(got.length):
            raise _Unread(self._not_read([m.group(1)]))
        self._check(length_problem(got.length, None))
        typed = m.group(2)
        if typed and ("yd" if typed[0] in "yv" else "m") != self.unit:
            raise _Unread(_m("sport_swim.pool_in_metres", "This workout's pool is in metres") if self.unit == "m" else
                          _m("sport_swim.pool_in_yards", "This workout's pool is in yards"))
        return m.end()

    def _parts(self, text: str, plain: str, pos: int, got: _Line) -> List[str]:
        """Everything after the length, in any order; gives back the words that say nothing the reader knows."""
        unread: List[str] = []
        waiting: List[str] = []                                # small words whose next part isn't there yet
        while True:
            gap = _GAP.match(plain, pos)
            pos = gap.end() if gap else pos
            if pos >= len(plain):
                break
            end = self._part(text, plain, pos, got)
            if end is not None:
                waiting = []
                pos = end
                continue
            m = _JOINER.match(plain, pos)
            if m:
                waiting.append(text[pos:m.end()])
                pos = m.end()
                continue
            m = _WORDS.match(plain, pos)
            unread += waiting + [text[pos:m.end()]]
            waiting = []
            pos = m.end()
        return unread + waiting

    def _part(self, text: str, plain: str, pos: int, got: _Line) -> Optional[int]:
        """Reads the part at ``pos`` into ``got``: where it ends, None when there is none (or the line has one already).
        The athlete's own zone names come first ("R1", "Rest 1"), unless a rest goes on after the name ("Rest 1:00")."""
        named = self._name(plain, pos)[1]
        pace = _PACE.match(plain, pos)
        if pace and pace.end() > named:
            raise _Unread(_m("sport_swim.pace_typed", "Paces come from your zones: use CSS-2 or make a zone"))
        if not named or any(m and m.end() > named for m in (p.match(plain, pos) for p in _RESTS)):
            found = self._rest_at(plain, pos)
            if found is not None:
                name, rest, end = found
                if getattr(got, name) is not None or (rest.kind in ("time", "send_off") and not rest.sec):
                    return None
                setattr(got, name, rest)
                return end
        unclear = _UNCLEAR.match(plain, pos)
        if unclear and unclear.end() > named:
            raise _rest_or_swim(text[pos:unclear.end()])
        end = self._zone(text, plain, pos, got) or self._word_at(plain, pos, got)
        if end is not None:
            return end
        m = _PHRASE.match(plain, pos)
        if m:
            self._phrase(text[pos:m.end()].strip(), got)
            return m.end()
        return None

    def _rest_at(self, plain: str, pos: int) -> Optional[Tuple[str, Rest, int]]:
        """The rest at ``pos``: the field it is for, its value and where it ends."""
        for pattern in _RESTS:
            m = pattern.match(plain, pos)
            if m:
                rest = (self._after(m) if pattern is _AFTER else
                        Rest("send_off", _seconds(m.group(1))) if pattern is _SEND_OFF else
                        Rest("time", self._fixed_seconds(m)) if pattern is _FIXED else
                        LAP_REST if pattern is _LAP_REST else NO_REST)
                return "after" if pattern is _AFTER else "rest", rest, m.end()
        return None

    @staticmethod
    def _after(m: re.Match) -> Rest:
        if m.group("lap"):
            return LAP_REST
        if m.group("none"):
            return NO_REST
        return Rest("send_off", _seconds(m.group("at"))) if m.group("off") else Rest("time", _seconds(m.group("rest")))

    def _word_at(self, plain: str, pos: int, got: _Line) -> Optional[int]:
        """A type, stroke, drill or piece of equipment."""
        for pattern, name, key in _PARTS:
            m = pattern.match(plain, pos)
            if m:
                return m.end() if self._set(name, key, got) else None
        return None

    @staticmethod
    def _set(name: str, key: str, got: _Line) -> bool:
        """A word's value; "swim" says nothing beside another type, a second piece of equipment goes in the note, any other
        second value is refused."""
        now = getattr(got, name)
        if name == "type":
            got.type = got.type if key == SWIM and got.type else key
        elif now is None:
            setattr(got, name, key)
        elif name == "equipment" and now != key:
            got.notes.append(f"+ {_word(key)}")
        return name in ("type", "equipment") or now in (None, key)

    @staticmethod
    def _phrase(phrase: str, got: _Line) -> None:
        """"as 25 drill/25 swim" is a note, and what it says of a drill is the line's."""
        got.notes.append(phrase)
        plain = _plain(phrase)
        if plain.startswith("as") and got.drill is None:
            got.drill = next((key for p, name, key in _PARTS if name == "drill" and re.search(rf"(?<![a-z]){p.pattern}", plain)),
                             None)

    # ---- zones
    def _name(self, plain: str, pos: int) -> Tuple[Optional[str], int]:
        """The zone whose name is at ``pos`` and where the name ends; (None, 0) without one."""
        for pattern, zone in self.names:
            m = pattern.match(plain, pos)
            if m:
                return zone, m.end()
        return None, 0

    def _zone(self, text: str, plain: str, pos: int, got: _Line) -> Optional[int]:
        """A zone's name, "CSS+5" or an effort word."""
        key, end = self._name(plain, pos)
        if key is None:
            m = _CSS.match(plain, pos)
            if m:
                end = m.end()
                sign = re.search(r"\s-\s+\d+\s*[a-z\"']", m.group())
                if sign:                                        # "CSS - 20 s"
                    raise _plus_time(text[pos:end])
                offset = int(m.group(2) or 0) * (-1 if m.group(1) == "-" else 1)
                key = next((z.key for z in self.zones if z.css is not None and z.css.offset_s == offset), None)
                if key is None:
                    raise self._no_css_zone(offset)
        if key is None:
            for pattern, effort in _EFFORT_WORDS:
                m = pattern.match(plain, pos)
                if m:
                    end, word = m.end(), text[pos:m.end()]
                    key = next((z.key for z in self.zones if z.effort == effort), None)
                    if key is None:
                        raise _Unread(_m("sport_swim.no_effort_zone", "no zone is \"{word}\"", word=word),
                                      self._new_zone(effort, _EFFORT_NAMES.get(self.lang, _EFFORT_NAMES["en"])[effort],
                                                     effort=effort))
                    break
        if key is None:
            return None
        twin = next(((name, k, text[pos:end]) for p, name, k in _PARTS for m in [p.match(plain, pos)]
                     if m and m.end() == end), None)
        if got.twin and (got.target != key or twin):            # the other word was the zone: this one is the drill
            self._set(*got.twin[:2], got)
            got.twin, got.target = None, None if got.target != key else key
        elif twin and got.target is None:                       # a zone called "Kick"
            got.twin = twin
        if got.target not in (None, key):
            return None
        got.target = key
        return end

    def _no_css_zone(self, offset: int) -> _Unread:
        if abs(offset) > OFFSET_MAX:
            return _Unread(_m("sport_swim.offset_range", "a zone is at most {max} s from CSS", max=OFFSET_MAX))
        name = f"CSS{offset:+d}" if offset else "CSS"
        message = (_m("sport_swim.no_zone_slower", "no zone is CSS + {seconds} s", seconds=offset) if offset > 0 else
                   _m("sport_swim.no_zone_faster", "no zone is CSS − {seconds} s", seconds=-offset) if offset else
                   _m("sport_swim.no_zone_css", "no zone is CSS"))
        key = "css" if not offset else f"css_{'plus' if offset > 0 else 'minus'}_{abs(offset)}"
        return _Unread(message, self._new_zone(key, name, css=CssSpec(offset_s=offset)))

    def _new_zone(self, key: str, name: str, **definition: Any) -> Zone:
        """A zone that would make the line readable, under a key nobody has."""
        base = key = f"swim_{key}"
        n = 2
        while key in self.taken:
            key, n = f"{base}_{n}", n + 1
        return Zone(key=key, name=name, sport="swim", **definition)


# ============================================================================= a zone's name in the app's own lines
#: Lines of every shape a zone's name may be written in: ``LineValues`` fields.
_SHAPES: Tuple[Dict[str, Any], ...] = (
    dict(), dict(reps=4), dict(rest="0:20"), dict(reps=4, rest="0:20"), dict(reps=4, rest="1:30"), dict(reps=4, rest="@1:50"),
    dict(reps=4, rest="lap"), dict(reps=4, rest="none"), dict(reps=4, after="1:00"), dict(reps=4, rest="0:20", after="@2:00"),
    dict(reps=4, stroke="back", drill="kick", equipment="fins", rest="0:20"), dict(equipment="fins", rest="@1:50"),
    dict(note="200 easy"), dict(unit="s"), dict(unit="min"), dict(reps=4, unit="s", rest="0:20"), dict(length=None))


@lru_cache(maxsize=512)
def name_reads_back(name: str) -> bool:
    """Whether every line the app writes with a zone of this name, in either pool, is read as that line again. One called
    "S" isn't: "400 s" is a time."""
    zone = Zone(key="zone", name=name, sport="swim", css=CssSpec(offset_s=OFFSET_MAX))
    for pool_unit in ("m", "yd"):
        reader = Reader([zone], pool_unit)
        for shape in _SHAPES:
            v = LineValues(**{"length": 30, "unit": pool_unit, "zone": zone.key, "zone_name": name, **shape})
            line = Block(kind="swim", reps=v.reps if v.reps > 1 else None, length=v.length, drill=v.drill,
                         unit=v.unit if v.unit in TIME_UNITS else None, stroke=v.stroke if v.stroke != "free" else None,
                         equipment=v.equipment, target=v.zone, rest=v.rest, after=v.after, note=v.note)
            for with_unit in (True, False):
                if [row["blocks"] for row in reader.read(line_text(v, with_unit))] != [[line]]:
                    return False
    return True
