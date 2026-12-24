"""QoL-11 quick add (Tier B): a day typed as shorthand, read into the day editor's fields, checked and previewed.

``POST /api/preview/quick-add`` calls :func:`parse`. The answer is a *fill* for the day editor (workout, total km, the
day's overrides / removed / added blocks, time of day), what was understood, the issues, the autocomplete suggestions
for the word at the cursor and the engine's name for the result. Nothing is ever written: the editor applies the fill
to its draft and the user saves it through the editor's own Save (same validation, lock, etag and undo).
The grammar is in ``docs/user-guide.md#quick-add``. In short::

    <workout or type> [<main-set shape>] <total km> [+ [count] <set> [shape]] [- <set>] [am|pm] [NN%]

    GA 10                    a workout (or a type with one workout) and the total km
    VO2 5x1000 13            the main set's shape: reps x length (the set's unit), sets x reps x length, 20min, 800m
    VO2 Ladder 14            a set of the main set's kind named: the main set becomes that set
    MP 13km 21               two distances: the one written with a unit (or the first, for a km set) is the main set's
    GA 10 + 6 strides        "+" adds a set (or changes the one the workout has): a count, or a shape with "+ 6x100 strides"
    VO2 13 - strides         "-" (or "no") leaves a set of the workout out that day
    VO2 6x800 13 80% pm      the main set's recovery %, the time of day

    brick 1h + 5 km          several sessions done one after the other (WP17 M8), for an athlete with two sports that can be
    css swim > ride 1h > GA 5    joined: "brick" is a ride then a run, "+" between them; ">" joins in any line

Rules that keep it honest: nothing is guessed silently. Every part read is listed (``understood``, with ``via`` when it
came from a type, a prefix or the editor's current value); an unknown word, an ambiguous name, a shape no set of the
main set's kind can give, a second total and the like are errors that block the fill; a shape far from the set's usual
length is a warning. Sets are never created: when nothing fits, the message says what to create.

QoL-15 (D-W257): in a workspace in miles a bare total is miles (``GA 6`` = 6 mi, stored as 9.656 km); an explicit unit
always wins in either mode (``GA 10k`` = 10 km, ``GA 6mi`` = 6 mi); the pills, suggestions and messages are in the
display unit; the fill is still km. Rep lengths keep their own unit (``5x1000``, ``2x1mi``).

Pure (CONTRIBUTING.md#house-rules): no I/O, no clock. Sport-agnostic: the units, the closing step type and the set names
come from the sport module; the only field the grammar fills directly is the session's ``km`` (the total distance).
"""
from __future__ import annotations

import copy
import difflib
import re
import unicodedata
from collections import Counter
from dataclasses import dataclass, field, replace
from typing import Any, Dict, Iterable, List, Optional, Sequence, Tuple

from alex import messages
from alex import model as M
from alex import multisport as MS
from alex.messages import msg as _m          # QoL-17: coded messages (language-and-units.md#api-messages)
from alex.engine import Engine, EngineError, pattern_defaults
from alex.sports import enabled_keys, get_sport
from alex.sports.base import labelled, sport_word
from alex.sports.races import BRICK, BRICK_WORDS
from alex.units import Units, km_from_mi, trim
from alex.util import session_key, typed_hmm

#: The bounds of the day editor's Total km field (web/views/day-editor.js).
KM_MIN, KM_MAX = 0.5, 300.0
MAX_TEXT = 200
MAX_SUGGESTIONS = 8
#: A typed length this many times shorter or longer than the set's usual one (same unit) is worth a warning.
FAR_RATIO = 5.0
#: Words for a unit, mapped to the canonical unit; only those the sport module offers (``units()``) are accepted.
UNIT_WORDS = {"m": "m", "km": "km", "k": "km", "kms": "km", "mi": "mi", "mile": "mi", "miles": "mi",
              "min": "min", "mins": "min", "minute": "min",
              "minutes": "min", "s": "s", "sec": "s", "secs": "s", "second": "s", "seconds": "s"}
#: The units a total can be typed in (anything else is a rep length or a time).
DISTANCE_WORDS = (None, "km", "mi")
SLOTS = {"am": "am", "pm": "pm"}
REMOVE_WORDS = ("no", "without")
#: Between two sessions of a multisport session.
NEXT_LEG = ">"
#: How many of a sport's last joined sessions say which workout a leg typed as a size alone is.
LAST_JOINED = 10

_NUM = r"\d+(?:[.,]\d+)?"
_UNIT = r"(?:km|kms|k|mins?|minutes?|miles?|mi|secs?|seconds?|s|m)"
_SIMPLE_SHAPE = re.compile(rf"^(?:(\d+)x)?(?:(\d+)x)?({_NUM})({_UNIT})?$")
_NUM_TOKEN = re.compile(rf"^({_NUM})({_UNIT})?$")
_PCT_TOKEN = re.compile(rf"^({_NUM})%$")
_HMM_TOKEN = re.compile(r"^(\d{1,2})(?::(\d{2})|h(\d{2})?)$", re.I)      # "1:15", "1h15", "2h": a duration, for a sport
#                                                                          sized by a time (WP17)
_HOURS = re.compile(r"(?<!\S)(\d{1,2})\s*h(?:(\s*)(\d{2})(\s*min)?)?(?=\s|$)", re.I)     # "2 h", "1 h 15", "2h30 min"


# ============================================================================= text helpers
def loose(text: str) -> str:
    """The key names are compared on: lower case, "×" read as "x", letters and digits only ("Easy + strides" ->
    "easystrides", "RP-SPEED" -> "rpspeed")."""
    return "".join(ch for ch in str(text or "").replace("×", "x").casefold() if ch.isalnum())


def initials(text: str) -> str:
    """"Long run" -> "lr", "Hill sprints 6×12 s" -> "hs" (words of two letters or more that start with a letter);
    "" for a one-word name (its prefix covers it)."""
    words = [w for w in re.findall(r"[^\W_]+", str(text or "").replace("×", "x").casefold())
             if len(w) >= 2 and w[0].isalpha()]
    return "".join(w[0] for w in words) if len(words) >= 2 else ""


def shape_key(text: str) -> str:
    """The key a set's shape is compared on: "6×800 m" and "6x800" -> "6x800", "2×(1200-800-800 m)" ->
    "2x(1200-800-800)", "5×3 min" -> "5x3min" (a trailing metre unit is the default and dropped)."""
    k = re.sub(r"\s+", "", str(text or "").replace("×", "x").replace("*", "x").casefold())
    return re.sub(r"(?<=[\d)])m(?![a-z])", "", k)


def _number(text: str) -> float:
    """"13" -> 13, "13,5" -> 13.5, "1,000" -> 1000 (a comma before exactly three digits groups thousands)."""
    if re.fullmatch(r"\d{1,3}(?:,\d{3})+", text):
        return float(text.replace(",", ""))
    return float(text.replace(",", "."))


def _g(x: float) -> str:
    return f"{x:g}"


def normalise(text: str) -> str:
    """The tail of an entry made easy to split into tokens: "5 x 1000 m" -> "5x1000m", "+6" -> "+ 6", "-strides" ->
    "- strides", "70 %" -> "70%". A "+" between two digits stays (a set named "14+12 min")."""
    s = str(text or "").replace("×", "x").replace("*", "x").replace("–", "-")
    s = re.sub(r"(?<=\d)\s*x\s*(?=[\d(])", "x", s, flags=re.I)
    s = re.sub(r"\(([^()]*)\)", lambda m: "(" + re.sub(r"\s+", "", m.group(1)) + ")", s)
    s = re.sub(rf"(?<=[\d)])\s+({_UNIT})(?![^\W_])", r"\1", s, flags=re.I)
    s = re.sub(r"(?<=\d)\s+%", "%", s)
    s = re.sub(r"(?<!\d)\+|\+(?!\d)", " + ", s)
    s = re.sub(r"(?:(?<=\s)|^)-(?=\S)", "- ", s)
    return s


# ============================================================================= tokens
@dataclass
class Shape:
    """A typed shape: ``sets`` x ``reps`` x ``length`` ``unit`` (None = not typed), or a ``named`` one that only an
    existing set can match ("2x(1200-800-800)")."""
    raw: str
    sets: Optional[int] = None
    reps: Optional[int] = None
    length: Optional[float] = None
    unit: Optional[str] = None
    named: bool = False
    count_only: bool = False        # "+ 6 strides": the count alone


@dataclass
class Tok:
    kind: str                       # word | num | shape | pct | plus | minus
    raw: str
    value: Any = None               # num: (float, unit or None); shape: Shape; pct: float


def _unit_of(word: Optional[str]) -> Optional[str]:
    return UNIT_WORDS.get(word.casefold()) if word else None


def _hmm(raw: str) -> Optional[str]:
    """A typed duration as the entry stores it ("1h15" -> "1:15", "2h" -> "2:00"); None when it isn't one."""
    m = _HMM_TOKEN.match(raw)
    return f"{m.group(1)}:{m.group(2) or m.group(3) or '00'}" if m else None


def join_hours(tail: str, main_length: bool = False) -> str:
    """The hours of a tail as one token, for a sport sized by a time: "2 h" -> "2h", "1 h 15" and "1h15min" -> "1h15".
    ``main_length``: the main set takes a length, so the minutes of "2h 20 min" are left for it."""
    def one(m: Any) -> str:
        if main_length and m.group(2) and m.group(4):
            return f"{m.group(1)}h {m.group(3)}min"
        return f"{m.group(1)}h{m.group(3) or ''}"
    return _HOURS.sub(one, tail)


def _minutes(value: float) -> str:
    """Whole minutes as h:mm: 90 -> "1:30"."""
    return f"{int(value) // 60}:{int(value) % 60:02d}"


def tokenize(tail: str) -> List[Tok]:
    out: List[Tok] = []
    for raw in normalise(tail).split():
        low = raw.casefold()
        if raw == "+":
            out.append(Tok("plus", raw))
        elif raw == "-":
            out.append(Tok("minus", raw))
        elif _PCT_TOKEN.match(low):
            out.append(Tok("pct", raw, _number(_PCT_TOKEN.match(low).group(1))))
        elif _NUM_TOKEN.match(low):
            m = _NUM_TOKEN.match(low)
            out.append(Tok("num", raw, (_number(m.group(1)), _unit_of(m.group(2)))))
        elif low[:1].isdigit() and re.search(r"[x(]", low):
            m = _SIMPLE_SHAPE.match(low)
            if m:
                a, b, length, unit = m.groups()
                sets, reps = (int(a), int(b)) if b else (None, int(a) if a else None)
                out.append(Tok("shape", raw, Shape(raw, sets, reps, _number(length), _unit_of(unit))))
            else:
                out.append(Tok("shape", raw, Shape(raw, named=True)))
        else:
            out.append(Tok("word", raw))
    return out


# ============================================================================= the workspace, indexed
@dataclass
class Index:
    ws: M.Workspace
    workouts: List[M.Workout]
    types: List[M.WorkoutType]
    sets: Dict[str, M.Set]
    usage: Counter                                    # workout id -> sessions
    zones: Dict[str, M.Zone]
    engine: Engine

    @classmethod
    def of(cls, ws: M.Workspace) -> "Index":
        return cls(ws, list(ws.workouts), list(ws.types), {s.id: s for s in ws.sets},
                   Counter(e.workout for e in ws.calendar), {z.key: z for z in ws.zones}, Engine(ws))

    def type_name(self, key: str) -> str:
        return next((t.name for t in self.types if t.key == key), key)

    def by_usage(self, workouts: Iterable[M.Workout]) -> List[M.Workout]:
        return sorted(workouts, key=lambda w: (-self.usage[w.id], w.name.casefold()))

    def sets_of(self, sport: str) -> List[M.Set]:
        return [s for s in self.sets.values() if s.sport == sport]

    def set_names(self, s: M.Set) -> List[str]:
        names = [s.name]
        if s.name_override:
            names.append(s.name_override)
        if not s.pattern and s.segments:
            try:
                names.append(get_sport(s.sport).set_auto_name(s, self.zones))
            except (KeyError, ValueError, TypeError):
                pass
        return names


def main_block(wo: M.Workout) -> Optional[M.Block]:
    return next((b for b in wo.blocks if b.kind == "set" and b.main), None)


def base_params(s: M.Set, params: Optional[M.Params]) -> Dict[str, Any]:
    """A pattern block's params as they apply: the set's defaults with the block's own values over them."""
    out = M.to_dict(pattern_defaults(s)) if s.pattern else {}
    out.update({k: v for k, v in M.to_dict(params or M.Params()).items() if v is not None})
    return out


def _effective(params: Dict[str, Any], s: M.Set, key: str) -> Any:
    if key in ("sets", "reps"):
        return params.get(key) or 1
    if key == "unit":
        return params.get("unit") or (s.segments[0].unit if s.segments else None)
    return params.get(key)


# ============================================================================= the parser
@dataclass
class Result:
    understood: List[Dict[str, Any]] = field(default_factory=list)
    issues: List[Dict[str, Any]] = field(default_factory=list)
    workout: Optional[M.Workout] = None
    head_span: Optional[Tuple[int, int]] = None
    head_candidates: List[M.Workout] = field(default_factory=list)
    km: Optional[float] = None
    km_typed: bool = False
    duration: Optional[str] = None      # h:mm, for a sport sized by a time (never with ``km``)
    duration_typed: bool = False
    main_typed: bool = False
    overrides: Dict[str, Dict[str, Any]] = field(default_factory=dict)
    removed: List[str] = field(default_factory=list)
    added: List[Dict[str, Any]] = field(default_factory=list)
    slot: Optional[str] = None

    def error(self, message: str) -> None:
        self.issues.append(_issue("error", message))

    def warn(self, message: str) -> None:
        self.issues.append(_issue("warning", message))

    @property
    def ok(self) -> bool:
        return self.workout is not None and not any(i["severity"] == "error" for i in self.issues)


def _issue(severity: str, message: str) -> Dict[str, Any]:
    return {"severity": severity, "where": {"kind": "request", "id": None, "field": "text"}, "message": message,
            **messages.payload(message)}


def _quote(text: str) -> str:
    return f"“{text}”"


def _names(items: Sequence[Any], n: int = 6) -> str:
    names = [getattr(x, "name", str(x)) for x in items]
    more = len(names) - n
    if more > 0:
        return _m("quick_add.names_more", "{names} and {more} more", names=", ".join(names[:n]), more=more)
    return ", ".join(names[:n])


def _workout_names(workouts: Sequence[M.Workout]) -> str:
    """``_names``, each with its sport when they are of several (two "Threshold" say nothing)."""
    if len({w.sport for w in workouts}) < 2:
        return _names(workouts)
    named = [_m("quick_add.name_of_sport", "{name} ({sport})", name=str(w.name),
                sport=sport_word(w.sport, get_sport(w.sport).label())) for w in workouts]
    out = named[0]
    for item in named[1:6]:
        out = _m("quick_add.names_join", "{names}, {name}", names=out, name=item)
    return out if len(named) <= 6 else _m("quick_add.names_more", "{names} and {more} more", names=out, more=len(named) - 6)


def _timed_only(workouts: List[M.Workout], tail: str) -> List[M.Workout]:
    """The workouts a typed time ("1h", "1:15") leaves: those of a sport whose sessions take one, when that says
    anything."""
    if not any(_hmm(word) for word in join_hours(tail).split()):
        return workouts
    timed = [w for w in workouts if "duration" in get_sport(w.sport).session_fields(w)]
    return timed or workouts


class Parser:
    def __init__(self, idx: Index, text: str, current_workout: Optional[str], current_km: Optional[float],
                 current_duration: Optional[str] = None):
        self.idx, self.text = idx, text
        self.current = next((w for w in idx.workouts if w.id == current_workout), None) if current_workout else None
        self.current_km, self.current_duration = current_km, current_duration
        self.r = Result()

    # ------------------------------------------------------------------ the head: workout or type
    def _match_head(self, key: str, exact: bool) -> Optional[Tuple[str, List[M.Workout], Optional[M.WorkoutType]]]:
        idx = self.idx
        if exact:
            ws = [w for w in idx.workouts if loose(w.name) == key]
            if ws:
                return "name", ws, None
            ts = [t for t in idx.types if key in (loose(t.name), loose(t.key))]
            if ts:
                return "type", [w for w in idx.workouts if any(w.type == t.key for t in ts)], ts[0]
            return None
        if len(key) < 2:
            return None
        ws = [w for w in idx.workouts if loose(w.name).startswith(key) or initials(w.name) == key]
        if ws:
            return "prefix", ws, None
        ts = [t for t in idx.types if loose(t.name).startswith(key) or initials(t.name) == key]
        if ts:
            return "type", [w for w in idx.workouts if any(w.type == t.key for t in ts)], ts[0]
        return None

    def head(self) -> int:
        """Reads the workout at the start; returns where the rest begins (0 when no workout was typed)."""
        chunks = [(m.start(), m.end()) for m in re.finditer(r"\S+", self.text)]
        r = self.r
        # the longest run of words naming a workout wins; at one length an exact name beats a prefix or initials, and a
        # prefix never ends on a number ("Race 10" is the workout Race and 10 km, never a workout "Race 10K")
        for i in range(len(chunks), 0, -1):
            for exact in (True, False):
                start, end = chunks[0][0], chunks[i - 1][1]
                seg = self.text[start:end]
                key = loose(seg)
                last = self.text[chunks[i - 1][0]:end]
                if not key or seg[:1] in "+-" or (not exact and not last[:1].isalpha()):
                    continue
                hit = self._match_head(key, exact)
                if hit is None:
                    continue
                via, workouts, tp = hit
                r.head_span = (start, end)
                if not workouts:
                    r.error(_m("quick_add.type_no_workout", "No workout has the type {type} yet: create one in Workouts, "
                               "or type a workout's name.", type=tp.name))
                    return end
                if len(workouts) > 1 and len({w.sport for w in workouts}) > 1:
                    workouts = _timed_only(workouts, self.text[end:])
                if len(workouts) > 1:
                    order = enabled_keys(self.idx.ws.profile)
                    r.head_candidates = sorted(self.idx.by_usage(workouts), key=lambda w: (
                        -self.idx.usage[w.id], w.name.casefold(), order.index(w.sport) if w.sport in order else len(order)))
                    if tp:
                        r.error(_m("quick_add.type_several", "The type {type} could be several workouts: {names}. "
                                   "Type the one you mean.", type=tp.name, names=_workout_names(r.head_candidates)))
                    else:
                        r.error(_m("quick_add.head_several", "“{text}” could be several workouts: {names}. "
                                   "Type the one you mean.", text=seg, names=_workout_names(r.head_candidates)))
                    return end
                r.workout = workouts[0]
                part = {"role": "workout", "text": r.workout.name, "source": seg, "via": None}
                if via == "type":
                    part["via"], part["detail"] = "type", tp.name
                elif via == "prefix":
                    part["via"] = "prefix"
                r.understood.append(part)
                return end
        if self.current is not None:
            r.workout = self.current
            r.understood.append({"role": "workout", "text": self.current.name, "source": "", "via": "current"})
        return 0

    # ------------------------------------------------------------------ sets named in the text
    def _sets_matching(self, key: str, exact: bool, sport: str) -> List[M.Set]:
        out = []
        for s in self.idx.sets_of(sport):
            names = self.idx.set_names(s)
            if exact:
                keys = {loose(n) for n in names} | {shape_key(n) for n in names}
                if key in keys:
                    out.append(s)
            elif any(loose(n).startswith(key) or initials(n) == key for n in names):
                out.append(s)
        return out

    def match_set(self, toks: List[Tok], i: int) -> Tuple[Optional[M.Set], int, str]:
        """The longest run of tokens from ``i`` naming a set: (set, next index, the text typed). An exact name may hold
        numbers ("Hill sprints 6×12 s", "2x(1200-800-800)"); a prefix or initials only words. Ambiguity is an error."""
        if i >= len(toks) or toks[i].kind not in ("word", "shape", "num"):
            return None, i, ""
        sport = self.r.workout.sport
        for exact in (True, False):
            for j in range(len(toks), i, -1):
                span = toks[i:j]
                if not exact and any(t.kind != "word" for t in span):
                    continue
                if span[0].kind == "num" and len(span) == 1:
                    continue                                 # a number alone is a distance, never a set's name
                if any(t.kind in ("plus", "minus", "pct") for t in span):
                    continue
                if any(t.kind == "word" and t.raw.casefold() in SLOTS for t in span):
                    continue
                raw = " ".join(t.raw for t in span)
                if exact:
                    found = self._sets_matching(loose(raw), True, sport) or (
                        self._sets_matching(shape_key(raw), True, sport) if len(span) == 1 else [])
                else:
                    key = loose(raw)
                    # a workout's or a type's own name is never read as the start of a set's name ("GA VO2 10")
                    taken = any(loose(w.name) == key for w in self.idx.workouts) or any(
                        key in (loose(t.name), loose(t.key)) for t in self.idx.types)
                    found = self._sets_matching(key, False, sport) if len(key) >= 2 and not taken else []
                if not found:
                    continue
                if len(found) > 1:
                    # the workout's own set wins a tie (its main set, or a set it already holds)
                    own = {b.set for b in self.r.workout.blocks if b.kind == "set"}
                    mine = [s for s in found if s.id in own]
                    if len(mine) == 1:
                        return mine[0], j, raw
                    self.r.error(_m("quick_add.set_several", "“{text}” could be several sets: {names}. Type more of the "
                                    "name.", text=raw, names=_names(found)))
                    return None, j, raw
                return found[0], j, raw
        return None, i, ""

    def _unknown(self, raw: str) -> None:
        key = loose(raw)
        idx = self.idx
        if any(loose(w.name) == key for w in idx.workouts) or any(key in (loose(t.name), loose(t.key)) for t in idx.types):
            self.r.error(_m("quick_add.second_workout", "“{text}” is a workout or a type: a session has one workout, "
                            "typed first.", text=raw))
            return
        pool = {loose(n): n for s in idx.sets_of(self.r.workout.sport) for n in idx.set_names(s)}
        close = difflib.get_close_matches(key, list(pool), n=3, cutoff=0.6)
        hint = _m("quick_add.did_you_mean", " Did you mean {names}?",
                  names=', '.join(_quote(pool[c]) for c in close)) if close else ""
        self.r.error(_m("quick_add.unknown_word", "“{text}” isn't a set of yours, a distance or a time of day (am, pm)."
                        "{hint}", text=raw, hint=hint))

    # ------------------------------------------------------------------ the tail
    def tail(self, start: int) -> None:
        r = self.r
        wo = r.workout
        sport = get_sport(wo.sport)
        sizes = sport.session_fields(wo)
        times: List[str] = []                                              # durations typed, as h:mm
        minutes: List[Shape] = []                                          # "90 min": a set's length or the duration
        units = tuple(sport.units())
        main = main_block(wo)
        main_set = self.idx.sets.get(main.set) if main is not None else None
        pattern = main_set is not None and bool(main_set.pattern)
        toks = tokenize(join_hours(self.text[start:], pattern) if "duration" in sizes else self.text[start:])
        named: List[Tuple[M.Set, Optional[Shape], str, bool]] = []      # (set, shape, typed text, after "+")
        removals: List[Tuple[M.Set, str]] = []
        shapes: List[Shape] = []
        distances: List[Tuple[float, bool, str, Optional[str]]] = []     # (value, typed with a unit, text, unit)
        du: Units = self.idx.engine.units                                  # QoL-15: a bare total is in the display unit
        pct: Optional[Tuple[float, str]] = None

        def shape_at(j: int) -> Optional[Shape]:
            if j < len(toks) and toks[j].kind == "shape":
                return toks[j].value
            if j < len(toks) and toks[j].kind == "num" and toks[j].value[1] not in DISTANCE_WORDS:
                v, u = toks[j].value
                return Shape(toks[j].raw, length=v, unit=u)
            return None

        i = 0
        while i < len(toks):
            t = toks[i]
            low = t.raw.casefold()
            if t.kind == "plus":
                j, count, shp = i + 1, None, None
                if j < len(toks) and toks[j].kind == "num" and toks[j].value[1] is None:
                    v = toks[j].value[0]
                    if v != int(v) or v < 1:
                        r.error(_m("quick_add.plus_count", "“{text}” after “+” must be a whole count, e.g. + 6 strides.",
                                   text=toks[j].raw))
                    count, j = Shape(toks[j].raw, reps=int(v), count_only=True), j + 1
                elif shape_at(j) is not None:
                    shp, j = shape_at(j), j + 1
                s, j2, raw = self.match_set(toks, j)
                if s is None:
                    if raw:                                 # ambiguous: already said
                        i = j2
                    elif j < len(toks) and toks[j].kind == "word":
                        self._unknown(toks[j].raw)
                        i = j + 1
                    else:
                        r.error(_m("quick_add.plus_needs_set", "“+” needs a set after it, e.g. + strides or + 6 strides."))
                        i = j
                    continue
                j = j2
                if count is None and shp is None and shape_at(j) is not None:
                    shp, j = shape_at(j), j + 1
                named.append((s, count or shp, raw, True))
                i = j
                continue
            if t.kind == "minus" or low in REMOVE_WORDS:
                s, j, raw = self.match_set(toks, i + 1)
                if s is None:
                    if raw:
                        i = j
                    elif i + 1 < len(toks) and toks[i + 1].kind == "word":
                        self._unknown(toks[i + 1].raw)
                        i += 2
                    else:
                        r.error(_m("quick_add.minus_needs_set", "“{text}” needs a set after it, e.g. - strides.",
                                   text=t.raw))
                        i += 1
                    continue
                removals.append((s, raw))
                i = j
                continue
            if t.kind == "word" and low in SLOTS:
                if r.slot and r.slot != SLOTS[low]:
                    r.error(_m("quick_add.two_slots", "Two times of day: type am or pm once."))
                r.slot = SLOTS[low]
                i += 1
                continue
            if t.kind == "pct":
                if pct is not None:
                    r.error(_m("quick_add.two_pct", "Two recovery % typed: type it once."))
                pct = (t.value, t.raw)
                i += 1
                continue
            if t.kind == "word" and "duration" in sizes and _hmm(t.raw):
                times.append(_hmm(t.raw))
                i += 1
                continue
            if t.kind in ("word", "shape"):
                s, j, raw = self.match_set(toks, i)
                if s is not None:
                    shp = shape_at(j)
                    if shp is not None:
                        j += 1
                    named.append((s, shp, raw, False))
                    i = j
                    continue
                if raw:                      # an ambiguous name: already reported
                    i = j
                    continue
                if t.kind == "shape":
                    if t.value.named:
                        r.error(_m("quick_add.not_a_set_name", "“{text}” isn't the name of one of your sets. Create it "
                                   "in Sets, then type its name, or type a shape like 5x1000.", text=t.raw))
                    else:
                        shapes.append(t.value)
                    i += 1
                    continue
                self._unknown(t.raw)
                i += 1
                continue
            if t.kind == "num":
                v, u = t.value
                if u in DISTANCE_WORDS:
                    distances.append((v, u is not None, t.raw, u))
                elif u == "min" and "duration" in sizes and float(v).is_integer():
                    minutes.append(Shape(t.raw, length=v, unit=u))
                else:
                    shapes.append(Shape(t.raw, length=v, unit=u))
                i += 1
                continue
            i += 1
        # "90 min" is the main set's length when it can take one and has no other shape, else the session's duration
        for shp in minutes:
            if times or (pattern and not shapes and not any(x[1] for x in named if not x[3])):
                shapes.append(shp)
            else:
                times.append(_minutes(shp.length))

        # ---- which named sets are the main set's, which are extras
        main_named: List[Tuple[M.Set, Optional[Shape], str]] = []
        extras: List[Tuple[M.Set, Optional[Shape], str]] = []
        for s, shp, raw, plus in named:
            if not plus and main_set is not None and s.kind == main_set.kind:
                main_named.append((s, shp, raw))
            else:
                extras.append((s, shp, raw))
        if len(main_named) > 1:
            r.error(_m("quick_add.two_main_sets", "Two main sets named ({names}): a workout has one.",
                       names=', '.join(_quote(x[2]) for x in main_named)))
        main_shapes = shapes + [shp for _, shp, _ in main_named if shp is not None]
        if len(main_shapes) > 1:
            r.error(_m("quick_add.two_shapes", "Two main-set shapes ({names}): type one.",
                       names=', '.join(_quote(x.raw) for x in main_shapes)))

        # ---- distances: the total, and the main set's length when two are typed
        main_len: Optional[Tuple[float, str, Optional[str]]] = None       # (length, text, unit typed or None)
        if len(distances) == 1:
            total = distances[0]
        elif len(distances) == 2:
            a, b = distances
            if a[1] != b[1]:
                main_len, total = ((a[0], a[2], a[3]), b) if a[1] else ((b[0], b[2], b[3]), a)
            elif (main_set is not None and main_set.pattern
                  and _effective(base_params(main_set, main.params), main_set, "unit") == du.dist_unit):
                main_len, total = (a[0], a[2], a[3]), b
            else:
                total = None
                r.error(_m("quick_add.two_distances", "Two distances (“{first}”, “{second}”): which is the total? Type "
                           "the total alone and the main set with its unit (e.g. 20min, 800m, 13km), or a count with "
                           "“+” (+ 6 strides).", first=a[2], second=b[2]))
            if main_len is not None and main_shapes:
                r.error(_m("quick_add.both_main", "Both “{first}” and “{second}” would be the main set: type one.",
                           first=main_len[1], second=main_shapes[0].raw))
                main_len = None
        elif len(distances) > 2:
            total = None
            r.error(_m("quick_add.too_many_distances", "Too many distances ({names}): type the total once.",
                       names=', '.join(_quote(d[2]) for d in distances)))
        else:
            total = None
        required = sport.mandatory_session_fields(wo)
        if total is not None and "km" not in sizes:
            r.error(_m("quick_add.no_distance", "“{text}”: {name} has no distance.", text=total[2], name=wo.name))
            if required and not times:
                r.error(self._type_size(wo, required))
        elif total is not None:
            unit = total[3] or du.dist_unit
            km = km_from_mi(total[0]) if unit == "mi" else total[0]
            if not KM_MIN - 1e-9 <= km <= KM_MAX + 1e-9:
                if du.imperial:
                    lo, hi = (trim(KM_MIN / 1.609344, 1), trim(KM_MAX / 1.609344, 0))
                    r.error(_m("quick_add.total_range_mi", "The total {total} {unit} is out of range ({lo} to {hi} mi).",
                               total=_g(total[0]), unit=unit, lo=str(lo), hi=str(hi)))
                else:
                    r.error(_m("quick_add.total_range_km", "The total {total} {unit} is out of range ({lo} to {hi} km).",
                               total=_g(total[0]), unit=unit, lo=_g(KM_MIN), hi=_g(KM_MAX)))
            r.km, r.km_typed = km, True
        elif not distances and not times:                      # nothing typed: the editor's own size
            # only for a workout of the same sport: a typed size is never carried to another one (the editor keeps each)
            same = self.current is None or self.current.sport == wo.sport
            if same and self.current_km is not None and "km" in sizes:
                r.km = self.current_km
            elif same and self.current_duration and "duration" in sizes:
                r.duration = self.current_duration
            elif required:
                r.error(self._type_size(wo, required))
        if len(times) > 1:
            r.error(_m("quick_add.two_durations", "Two durations typed: type it once."))
        elif times and r.km_typed:
            r.error(_m("engine.two_sizes", "give a duration or a distance, not both"))
        elif times:
            try:
                typed_hmm(times[0])
            except ValueError as e:
                r.error(messages.text_of(e))
            r.duration, r.duration_typed = times[0], True

        # ---- the main set
        shape = main_shapes[0] if main_shapes else None
        if main_len is not None and shape is None:
            shape = Shape(main_len[1], length=main_len[0], unit=main_len[2])
        swap = main_named[0] if main_named else None
        wants_main = shape is not None or swap is not None or pct is not None
        if wants_main and main is None:
            what = (shape.raw if shape else swap[2] if swap else pct[1]) if (shape or swap or pct) else ""
            hint = _m("quick_add.extras_hint", " For strides or hill sprints type them with “+”, e.g. + 6 strides.") \
                if shape is not None else ""
            r.error(_m("quick_add.no_main_set", "{name} has no main set, so “{text}” has nowhere to go. Pick a workout "
                       "with a main set, or add a set in the editor.{hint}", name=wo.name, text=what, hint=hint))
        elif wants_main and main_set is not None:
            r.main_typed = True
            self._main(main, main_set, swap, shape, pct, units)

        # ---- the other sets: added, changed, left out
        n_added = 0
        used_ids = {b.id for b in _all_blocks(wo.blocks)}
        for s, shp, raw in extras:
            n_added = self._extra(s, shp, raw, units, used_ids, n_added, sport)
        for s, raw in removals:
            self._remove(s, raw)
        if total is not None or not distances:
            if r.km is not None:
                r.understood.insert(1 if r.understood else 0, {
                    "role": "km", "text": _g(r.km), "source": total[2] if total else "",
                    "via": None if r.km_typed else "current"})
        if r.duration is not None:
            r.understood.insert(1 if r.understood else 0, {
                "role": "duration", "text": r.duration, "source": r.duration if r.duration_typed else "",
                "via": None if r.duration_typed else "current"})
        if r.slot:
            r.understood.append({"role": "slot", "text": r.slot, "source": r.slot, "via": None})

    @staticmethod
    def _type_size(wo: M.Workout, required: Sequence[str]) -> str:
        """What to type when the session lacks its size: the sport's own one (D-W357)."""
        if "duration" not in required:
            return _m("quick_add.type_total", "Type the total distance, e.g. {name} 10.", name=wo.name)
        if "km" not in required:
            return _m("quick_add.type_duration", "Type the duration (h:mm), e.g. {name} 1:00.", name=wo.name)
        return _m("quick_add.type_size", "Type the duration (h:mm) or the total distance, e.g. {name} 1:00 or {name} 40.",
                  name=wo.name)

    # ------------------------------------------------------------------ main set
    def _main(self, main: M.Block, main_set: M.Set, swap: Optional[Tuple[M.Set, Optional[Shape], str]],
              shape: Optional[Shape], pct: Optional[Tuple[float, str]], units: Tuple[str, ...]) -> None:
        r = self.r
        target_set = swap[0] if swap else main_set
        source = " ".join(x for x in ((swap[2] if swap else None), (shape.raw if shape else None),
                                      (pct[1] if pct else None)) if x)
        if shape is not None and shape.named:
            r.error(_m("quick_add.not_your_set", "“{text}” isn't one of your sets.", text=shape.raw))
            return
        if not target_set.pattern:
            if shape is not None:
                if swap is None:
                    found = self._fixed_or_pattern(main_set, shape, units)
                    if found is None:
                        return
                    target_set, shape = found
                elif shape_key(shape.raw) not in {shape_key(n) for n in self.idx.set_names(target_set)}:
                    r.error(_m("quick_add.fixed_no_shape", "{name} is a fixed set ({use}): it takes no shape. Leave "
                               "“{text}” out, or use a pattern set of the kind {kind}.", name=target_set.name,
                               use=str(self._use_name(target_set, None)), text=shape.raw, kind=target_set.kind))
                    return
                else:
                    shape = None
        if pct is not None and not target_set.pattern:
            r.error(_m("quick_add.fixed_no_pct", "{name} is a fixed set: its recovery can't be changed with “{text}”.",
                       name=target_set.name, text=pct[1]))
            return
        if target_set.pattern:
            seg = target_set.segments[0] if target_set.segments else None
            if pct is not None and (seg is None or seg.recovery is None or seg.recovery.by != "% of rep"):
                r.error(_m("quick_add.pct_not_pct", "{name}'s recovery isn't a % of the rep, so “{text}” doesn't apply.",
                           name=target_set.name, text=pct[1]))
                return
        same_set = target_set.id == main_set.id
        if target_set.pattern:
            base = base_params(main_set, main.params) if same_set else M.to_dict(pattern_defaults(target_set))
            params = self._shaped(target_set, base, shape, units)
            if params is None:
                return
            if pct is not None:
                params["recovery_pct"] = pct[0]
            if same_set:
                diff = {k: v for k, v in params.items() if v != _effective(base, target_set, k) and
                        not (k in ("sets", "reps") and v == 1 and base.get(k) is None)}
                if diff:
                    r.overrides[main.id] = {"params": diff}
            else:
                r.overrides[main.id] = {"set": target_set.id, "params": params}
            used = self._use_name(target_set, params)
        else:
            if not same_set:
                r.overrides[main.id] = {"set": target_set.id}
            used = self._use_name(target_set, None)
        if used is None:
            return
        r.understood.append({"role": "main_set", "text": used, "set": target_set.name, "source": source,
                             "via": None, "unchanged": main.id not in r.overrides})

    def _fixed_or_pattern(self, main_set: M.Set, shape: Shape, units: Tuple[str, ...]) -> Optional[Tuple[M.Set, Optional[Shape]]]:
        """A fixed main set and a typed shape: the set of the same kind that has that shape, else a pattern set of
        that kind (which takes any shape), else an error saying what to create."""
        r = self.r
        same_kind = [s for s in self.idx.sets_of(main_set.sport) if s.kind == main_set.kind]
        key = shape_key(shape.raw)
        fixed = [s for s in same_kind if not s.pattern and key in {shape_key(n) for n in self.idx.set_names(s)}]
        if not fixed and shape.unit is None:
            bare = re.sub(r"[a-z]+$", "", key)
            fixed = [s for s in same_kind if not s.pattern and bare in
                     {re.sub(r"[a-z]+$", "", shape_key(n)) for n in self.idx.set_names(s)}]
        if len(fixed) == 1:
            return fixed[0], None
        if len(fixed) > 1:
            r.error(_m("quick_add.shape_several_sets", "“{text}” could be several {kind} sets: {names}. Type the set's "
                       "name.", text=shape.raw, kind=main_set.kind, names=_names(fixed)))
            return None
        patterns = [s for s in same_kind if s.pattern]
        if len(patterns) == 1:
            return patterns[0], shape
        if len(patterns) > 1:
            r.error(_m("quick_add.shape_several_patterns", "“{text}” fits several {kind} patterns: {names}. Type the "
                       "pattern's name before the shape.", text=shape.raw, kind=main_set.kind, names=_names(patterns)))
            return None
        r.error(_m("quick_add.shape_none", "None of your {kind} sets gives “{text}”. Create it in Sets (or a {kind} "
                   "pattern, which takes any shape), then type it again.", kind=main_set.kind, text=shape.raw))
        return None

    def _shaped(self, s: M.Set, base: Dict[str, Any], shape: Optional[Shape], units: Tuple[str, ...]) -> Optional[Dict[str, Any]]:
        """The full params of pattern set ``s`` with a typed shape over ``base``; None after an error."""
        params = dict(base)
        if shape is None or shape.count_only:
            if shape is not None:
                params["reps"] = shape.reps
            if params.get("length") is None:
                self.r.error(_m("quick_add.needs_shape", "{name} has no usual length, so it needs a shape: e.g. 6x100 "
                                "(reps x length).", name=s.name))
                return None
            return params
        unit = shape.unit or _effective(base, s, "unit")
        if unit not in units:
            self.r.error(_m("quick_add.unit_one_of", "“{text}”: the unit must be one of {units}.", text=shape.raw,
                            units=', '.join(units)))
            return None
        if shape.length is None or shape.length <= 0:
            self.r.error(_m("quick_add.length_above_zero", "“{text}” needs a length above 0.", text=shape.raw))
            return None
        params.update(sets=shape.sets or 1, reps=shape.reps or 1, length=shape.length, unit=unit)
        usual, usual_unit = _effective(base, s, "length"), _effective(base, s, "unit")
        if usual and usual_unit == unit and not (usual / FAR_RATIO <= shape.length <= usual * FAR_RATIO):
            hint = (_m("quick_add.far_hint", " For {reps} sets of {length}, type {reps}x{length}x{usual}.",
                       reps=shape.reps, length=_g(shape.length), usual=_g(usual))
                    if shape.sets is None and shape.reps and shape.length < usual / FAR_RATIO and float(shape.length).is_integer()
                    else "")
            self.r.warn(_m("quick_add.far_from_usual", "“{text}” on {name}: {length} {unit} is far from its usual "
                           "{usual} {unit}. Check it is what you meant.{hint}", text=shape.raw, name=s.name,
                           length=_g(shape.length), unit=unit, usual=_g(usual), hint=hint))
        return params

    def _use_name(self, s: M.Set, params: Optional[Dict[str, Any]]) -> Optional[str]:
        sport = get_sport(s.sport)
        try:
            return self.idx.engine.set_use(s.id, M.from_dict(M.Params, params) if params else None, sport).name
        except (EngineError, ValueError) as e:
            self.r.error(_m("quick_add.set_error", "{name}: {error}", name=s.name,
                            error=str(e) if isinstance(e, KeyError) else messages.text_of(e)))
            return None

    # ------------------------------------------------------------------ the other sets
    def _extra(self, s: M.Set, shape: Optional[Shape], raw: str, units: Tuple[str, ...], used_ids: set, n: int,
               sport: Any) -> int:
        r, wo = self.r, self.r.workout
        if shape is not None and shape.named:
            r.error(_m("quick_add.not_your_set", "“{text}” isn't one of your sets.", text=shape.raw))
            return n
        if not s.pattern and shape is not None:
            r.error(_m("quick_add.fixed_no_count", "{name} is a fixed set ({use}): it takes no count or shape. Use a "
                       "{kind} pattern for “{text}”, or create that set in Sets.", name=s.name,
                       use=str(self._use_name(s, None)), kind=s.kind, text=shape.raw))
            return n
        top = [b for b in wo.blocks if b.kind == "set" and not b.main]
        have = next((b for b in top if b.set == s.id), None) or next(
            (b for b in top if (self.idx.sets.get(b.set) or M.Set()).kind == s.kind), None)
        source = f"+ {raw}" + (f" {shape.raw}" if shape is not None else "")
        if have is not None:
            have_set = self.idx.sets.get(have.set)
            if have.id in r.overrides or any(u.get("block") == have.id for u in r.understood):
                r.error(_m("quick_add.typed_twice", "“{text}” is typed twice.", text=raw))
                return n
            if have_set is not None and (have_set.id == s.id or shape is None):
                # the workout already holds this set (or one of its kind, and nothing about it was typed): keep it
                s = have_set
                if s.pattern:
                    base = base_params(s, have.params)
                    params = self._shaped(s, base, shape, units)
                    if params is None:
                        return n
                    diff = {k: v for k, v in params.items() if v != _effective(base, s, k) and
                            not (k in ("sets", "reps") and v == 1 and base.get(k) is None)}
                    if diff:
                        r.overrides[have.id] = {"params": diff}
                    used = self._use_name(s, params)
                else:
                    used = self._use_name(s, None)
            else:
                params = self._shaped(s, M.to_dict(pattern_defaults(s)), shape, units) if s.pattern else None
                if s.pattern and params is None:
                    return n
                r.overrides[have.id] = {"set": s.id, **({"params": params} if params is not None else {})}
                used = self._use_name(s, params)
            if used is not None:
                r.understood.append({"role": "extra", "text": used, "set": s.name, "source": source, "via": None,
                                     "unchanged": have.id not in r.overrides, "block": have.id})
            return n
        params = self._shaped(s, M.to_dict(pattern_defaults(s)), shape, units) if s.pattern else None
        if s.pattern and params is None:
            return n
        n += 1
        bid = f"d{n}"
        while bid in used_ids:
            n += 1
            bid = f"d{n}"
        used_ids.add(bid)
        block: Dict[str, Any] = {"id": bid, "kind": "set", "set": s.id}
        if params is not None:
            block["params"] = params
        r.added.append({"after": default_after(wo.blocks, sport.closing_step_type()), "block": block})
        used = self._use_name(s, params)
        if used is not None:
            r.understood.append({"role": "extra", "text": used, "set": s.name, "source": source, "via": None,
                                 "unchanged": False})
        return n

    def _remove(self, s: M.Set, raw: str) -> None:
        r, wo = self.r, self.r.workout
        top = [b for b in wo.blocks if b.kind == "set"]
        hit = next((b for b in top if b.set == s.id), None) or next(
            (b for b in top if (self.idx.sets.get(b.set) or M.Set()).kind == s.kind and not b.main), None)
        if hit is None:
            r.warn(_m("quick_add.nothing_to_remove", "{workout} has no {set} to leave out: “- {text}” changes nothing.",
                      workout=wo.name, set=s.name, text=raw))
            return
        if hit.main:
            r.error(_m("quick_add.remove_main", "{set} is {workout}'s main set: it can't be left out here. Pick another "
                       "workout.", set=s.name, workout=wo.name))
            return
        if hit.id in r.overrides:
            r.error(_m("quick_add.changed_and_removed", "“{text}” is both changed and left out: type one.", text=raw))
            return
        r.removed.append(hit.id)
        name = (self.idx.sets.get(hit.set) or s).name
        r.understood.append({"role": "removed", "text": name, "set": name, "source": f"- {raw}", "via": None,
                             "block": hit.id})


def _all_blocks(blocks: Sequence[M.Block]) -> Iterable[M.Block]:
    for b in blocks:
        yield b
        if b.kind == "repeat" and b.blocks:
            yield from _all_blocks(b.blocks)


def default_after(blocks: Sequence[M.Block], closing: Optional[str]) -> Optional[str]:
    """Where a block a day adds goes: after the last block before the closing steps (run: the cool-down), as the day
    editor's "Add after" proposes (web/views/common.js defaultAfter)."""
    i = len(blocks) - 1
    while i >= 0 and blocks[i].kind == "step" and closing and blocks[i].type == closing:
        i -= 1
    return blocks[i].id if i >= 0 else None


# ============================================================================= suggestions
def _token_span(text: str, cursor: int) -> Tuple[int, int]:
    start = cursor
    while start > 0 and not text[start - 1].isspace():
        start -= 1
    end = cursor
    while end < len(text) and not text[end].isspace():
        end += 1
    while start < end and text[start] in "+-":
        start += 1
    return start, end


def _total_text(km: float, units: Units) -> str:
    """A total as quick add shows and inserts it: km as "10", or in a workspace in miles the miles to 2 decimals
    ("6.2") when that reads back as the same km, else the km with its unit ("10k"), so a suggestion never changes
    the distance it repeats (QoL-15)."""
    if not units.imperial:
        return _g(km)
    mi = trim(km / 1.609344, 2)
    return mi if abs(km_from_mi(float(mi)) - km) < 1e-9 else f"{_g(km)}k"


def _history(idx: Index, wo: M.Workout) -> Tuple[Counter, Counter, Dict[str, str]]:
    """What this workout was used with on the calendar: total km (as "10", "9.656"), main-set shapes as typed (with
    their names)."""
    kms: Counter = Counter()
    shapes: Counter = Counter()
    labels: Dict[str, str] = {}
    main = main_block(wo)
    main_set = idx.sets.get(main.set) if main is not None else None
    for e in idx.ws.calendar:
        if e.workout != wo.id:
            continue
        if e.km:
            kms[_g(float(e.km))] += 1
        if main is None or main_set is None or e.local_blocks:
            continue
        ov = e.overrides.get(main.id)
        s, params = main_set, main.params
        if ov is not None and ov.set:
            s, params = idx.sets.get(ov.set), ov.params
            if s is None:
                continue
        elif ov is not None and ov.params is not None:
            merged = M.to_dict(main.params or M.Params())
            merged.update({k: v for k, v in M.to_dict(ov.params).items() if v is not None})
            params = M.from_dict(M.Params, merged)
        typed, label = _typed_shape(idx, s, main_set, params)
        if typed:
            shapes[typed] += 1
            labels[typed] = label
    return kms, shapes, labels


def _sport_of(wo: M.Workout) -> Any:
    try:
        return get_sport(wo.sport)
    except KeyError:                                         # no module: the workout can't be used, only listed
        return None


def _durations(idx: Index, wo: M.Workout) -> Counter:
    """The durations (h:mm) this workout's sessions have on the calendar; none for a sport sized by a distance."""
    sport = _sport_of(wo)
    if sport is None or "duration" not in sport.session_fields(wo):
        return Counter()
    return Counter(e.duration for e in idx.ws.calendar if e.workout == wo.id and e.duration)


def _example_size(idx: Index, wo: M.Workout, kms: Counter) -> Optional[str]:
    """The size an example types: the workout's most used one, else 10 or 1:00, whichever its sport asks for."""
    durations = _durations(idx, wo)
    if kms and (not durations or kms.most_common(1)[0][1] >= durations.most_common(1)[0][1]):
        return _total_text(float(kms.most_common(1)[0][0]), idx.engine.units)
    if durations:
        return durations.most_common(1)[0][0]
    sport = _sport_of(wo)
    required = sport.mandatory_session_fields(wo) if sport is not None else ("km",)
    return {"km": "10", "duration": "1:00"}[required[0]] if required else None


def _typed_shape(idx: Index, s: M.Set, main_set: M.Set, params: Optional[M.Params]) -> Tuple[Optional[str], str]:
    """How a main set use is typed in a quick add ("5x1000", "20min", "Ladder") and its name."""
    sport = get_sport(s.sport)
    try:
        use = idx.engine.set_use(s.id, params if s.pattern else None, sport)
    except (EngineError, ValueError):
        return None, ""
    if not s.pattern:
        return s.name, use.name
    c = use.choice
    if c is None:
        return None, ""
    default_unit = s.segments[0].unit if s.segments else None
    lead = (f"{c.sets}x" if c.sets > 1 else "") + (f"{c.reps}x" if c.reps > 1 or c.sets > 1 else "")
    unit = "" if lead and c.unit == default_unit else c.unit
    typed = f"{lead}{_g(c.length)}{unit}"
    rec = s.segments[0].recovery if s.segments else None
    if c.recovery_pct is not None and rec is not None and rec.pct is not None and c.recovery_pct != rec.pct:
        typed += f" {_g(c.recovery_pct)}%"
    if s.id != main_set.id:
        typed = f"{s.name} {typed}"
    return typed, use.name


def suggestions(idx: Index, p: Parser, text: str, cursor: int) -> Tuple[List[Dict[str, Any]], Dict[str, int]]:
    start, end = _token_span(text, cursor)
    typed = text[start:cursor]
    r = p.r
    before = text[:start].strip()
    out: List[Dict[str, Any]] = []
    in_head = (r.head_span is not None and cursor <= r.head_span[1]) or (
        r.head_span is None and (not before or (r.workout is None and not re.search(r"\d", before))))
    if in_head or r.workout is None:
        head_start = len(text) - len(text.lstrip())
        prefix = loose(text[head_start:cursor])
        seen: set = set()
        cands: List[Tuple[int, M.Workout, Optional[str]]] = []
        for w in idx.workouts:
            if not prefix or loose(w.name).startswith(prefix) or initials(w.name) == prefix or any(
                    loose(x).startswith(prefix) for x in w.name.split()):
                cands.append((0, w, None))
        for tp in idx.types:
            if prefix and (loose(tp.name).startswith(prefix) or loose(tp.key).startswith(prefix) or initials(tp.name) == prefix):
                cands += [(1, w, tp.name) for w in idx.workouts if w.type == tp.key]
        for rank, w, via in sorted(cands, key=lambda c: (c[0], -idx.usage[c[1].id], c[1].name.casefold())):
            if w.id in seen:
                continue
            seen.add(w.id)
            out.append({"kind": "workout", "label": w.name, "insert": w.name, "detail": idx.type_name(w.type),
                        "count": idx.usage[w.id], "via": via})
        return out[:MAX_SUGGESTIONS], {"start": head_start, "end": max(end, cursor)}
    wo = r.workout
    prev = text[:start].rstrip()
    after_plus = prev.endswith("+") or text[max(0, start - 1):start] == "+"
    after_minus = prev.endswith(" -") or prev == "-" or prev.casefold().endswith((" no", " without")) or text[max(0, start - 1):start] == "-"
    main = main_block(wo)
    main_set = idx.sets.get(main.set) if main is not None else None
    if after_plus or after_minus or (typed and not typed[:1].isdigit()):
        key = loose(typed)
        pool = idx.sets_of(wo.sport)
        if after_minus:
            own = {b.set for b in wo.blocks if b.kind == "set" and not b.main}
            pool = [s for s in pool if s.id in own]
        for s in pool:
            if key and not any(loose(n).startswith(key) or initials(n) == key for n in idx.set_names(s)):
                continue
            main_kind = main_set is not None and s.kind == main_set.kind
            if after_plus and main_kind:
                continue
            out.append({"kind": "set", "label": s.name, "insert": s.name, "detail": s.kind, "count": None,
                        "via": "main" if main_kind and not after_minus else None})
        out.sort(key=lambda x: (x["via"] != "main", x["label"].casefold()))
        if not after_plus and not after_minus:
            for word in SLOTS:
                if key and word.startswith(key):
                    out.append({"kind": "slot", "label": word, "insert": word, "detail": None, "count": None, "via": None})
        return out[:MAX_SUGGESTIONS], {"start": start, "end": end}
    kms, shapes, labels = _history(idx, wo)
    low = typed.casefold()
    if main is not None and not r.main_typed:
        for shp, cnt in shapes.most_common():
            if shp.casefold().startswith(low):
                out.append({"kind": "shape", "label": labels.get(shp, shp), "insert": shp, "detail": None, "count": cnt,
                            "via": None})
        out = out[:4]
    if not r.km_typed or (typed and typed[:1].isdigit()):
        for k, cnt in kms.most_common():         # label: the km (the screen shows it in its units); insert: as typed
            ins = _total_text(float(k), idx.engine.units)
            if ins.startswith(low):
                out.append({"kind": "km", "label": k, "insert": ins, "detail": None, "count": cnt, "via": None})
    if not r.duration_typed or (typed and typed[:1].isdigit()):
        for d, cnt in _durations(idx, wo).most_common():
            if d.startswith(low):
                out.append({"kind": "duration", "label": d, "insert": d, "detail": None, "count": cnt, "via": None})
    return out[:MAX_SUGGESTIONS], {"start": start, "end": end}


def examples(idx: Index) -> List[str]:
    """Two quick adds made of the user's own most used workouts (one without, one with a main set)."""
    out: List[str] = []
    plain = [w for w in idx.by_usage(idx.workouts) if main_block(w) is None]
    mains = [w for w in idx.by_usage(idx.workouts) if main_block(w) is not None]
    for pool, with_main in ((plain, False), (mains, True)):
        for w in pool[:1]:
            kms, shapes, _ = _history(idx, w)
            size = _example_size(idx, w, kms)
            shape = shapes.most_common(1)[0][0] if shapes else None
            if with_main and shape is None:
                ms = idx.sets.get(main_block(w).set)
                if ms is not None:
                    shape, _ = _typed_shape(idx, ms, ms, main_block(w).params)
            out.append(" ".join(x for x in (w.name, shape if with_main else None, size) if x))
    return out


# ============================================================================= several sessions in one line (WP17 M8)
@dataclass
class Part:
    """What was typed for one leg: ``text`` is ``line[start:start + len(text)]``; ``sport``: the one its place says."""
    text: str
    start: int
    sport: Optional[str] = None


def _joins(ws: M.Workspace) -> bool:
    """Whether the athlete can have a multisport session: without, "brick" and ">" are words like any other."""
    return sum(MS.can_be_leg(k) for k in enabled_keys(ws.profile)) >= MS.MIN_LEGS


def split_legs(idx: Index, text: str) -> Optional[List[Part]]:
    """The legs of a line, None for one session. A workout's or a type's own name comes first: with a workout called
    "Brick", "brick 10" is that workout."""
    if not _joins(idx.ws):
        return None
    first = re.match(r"\s*(\S+)", text)
    brick = (first is not None and unicodedata.normalize("NFC", first[1]).casefold() in BRICK_WORDS
             and set(BRICK) <= set(enabled_keys(idx.ws.profile)))
    if brick:
        p = Parser(idx, text.split(NEXT_LEG)[0], None, None)
        p.head()
        brick = p.r.head_span is None
    if not brick and NEXT_LEG not in text:
        return None
    if any(NEXT_LEG in w.name and loose(text).startswith(loose(w.name)) for w in idx.workouts):
        return None
    start = first.end() if brick else 0
    mark = NEXT_LEG if NEXT_LEG in text else "+"
    out: List[Part] = []
    for raw in text[start:].split(mark):
        out.append(Part(raw, start, BRICK[len(out) % len(BRICK)] if brick else None))
        start += len(raw) + len(mark)
    return out


def _size_alone(text: str) -> Optional[Tuple[str, str, str]]:
    """A leg typed as a size and nothing else, with or without am / pm: (the field it is, the size as typed, the text to
    read: whole minutes as h:mm, since "60 min" can only be how long the leg is here)."""
    words = normalise(join_hours(text)).split()
    size = [w for w in words if w.casefold() not in SLOTS]
    if len(size) != 1:
        return None
    raw, m = size[0], _NUM_TOKEN.match(size[0].casefold())
    if _hmm(raw):
        return "duration", raw, " ".join(words)
    if m is None:
        return None
    value, unit = _number(m.group(1)), _unit_of(m.group(2))
    if unit in DISTANCE_WORDS:
        return "km", raw, " ".join(words)
    if unit == "min" and value.is_integer():
        return "duration", raw, " ".join(_minutes(value) if w == raw else w for w in words)
    return None


def _usual(idx: Index, sport: str, size: str) -> Optional[Tuple[M.Workout, str]]:
    """The workout of a leg typed as a size: the one most used in the sport's last joined sessions, else its most used
    (among equals the simplest), with where it came from. A race's legs don't count: a race isn't a habit."""
    fits = {w.id: w for w in idx.workouts if w.sport == sport and size in get_sport(sport).session_fields(w)}
    legs = [x for whole in MS.legs_by_id(idx.ws.calendar).values() if not whole[0].multi.race
            for x in whole if x.workout in fits]
    last = [x.workout for x in sorted(legs, key=session_key, reverse=True)[:LAST_JOINED]]
    if last:
        return fits[Counter(last).most_common(1)[0][0]], "joined"
    best = min(fits.values(), key=lambda w: (-idx.usage[w.id], len(w.blocks), w.name.casefold()), default=None)
    return (best, "most_used") if best is not None else None


def _size_sport(idx: Index, size: str, before: Optional[str]) -> List[str]:
    """The sports a leg typed as a size can be, in a line that doesn't say: those that take it, but not the sport of the
    leg before."""
    return [k for k in enabled_keys(idx.ws.profile) if k != before and MS.can_be_leg(k)
            and any(w.sport == k and size in get_sport(k).session_fields(w) for w in idx.workouts)]


def _sport_name(key: str) -> str:
    return sport_word(key, get_sport(key).label())


def _read_part(idx: Index, part: Part, before: Optional[str]) -> Tuple[Index, "Parser"]:
    """One leg read by the parser of a single session, among its sport's workouts when its place says the sport.
    ``before``: the sport of the leg before."""
    sport = part.sport
    if sport is not None:
        idx = replace(idx, workouts=[w for w in idx.workouts if w.sport == sport],
                      types=[t for t in idx.types if t.sport == sport])
    p = Parser(idx, part.text, None, None)
    if not part.text.strip():
        p.r.error(_m("quick_add.leg_empty", "type a workout, or how long or how far it is"))
        return idx, p
    alone = _size_alone(part.text)
    if alone is not None:
        size, typed, text = alone
        could = [sport] if sport is not None else _size_sport(idx, size, before)
        if len(could) > 1:
            p.r.error(_m("quick_add.leg_which_sport", "“{text}” could be a leg of several sports: type the workout too",
                         text=typed))
            return idx, p
        usual = _usual(idx, could[0], size) if could else None
        if usual is None:
            p.r.error(_m("quick_add.leg_no_size", "no workout of yours takes “{text}” here: type a workout", text=typed)
                      if sport is None else
                      _m("quick_add.leg_no_size_sport", "no {sport} workout of yours takes “{text}”", text=typed,
                         sport=_sport_name(sport)))
            return idx, p
        p.r.workout = usual[0]
        p.r.understood.append({"role": "workout", "text": usual[0].name, "source": "", "via": usual[1]})
        p.text = text
        p.tail(0)
        return idx, p
    rest = p.head()
    if p.r.workout is not None and not p.r.issues:
        if MS.can_be_leg(p.r.workout.sport):
            p.tail(rest)
        else:
            p.r.error(_m("multisport.sport", "{sport} can't be part of a multisport session: separate it first",
                         sport=_sport_name(p.r.workout.sport)))
    elif p.r.workout is None and not p.r.issues:
        words = part.text.split()
        named = " ".join(words[:next((i for i, w in enumerate(words) if i and w[:1].isdigit()), len(words))])
        p.r.error(_m("quick_add.leg_unknown", "no workout called “{text}”", text=named) if sport is None else
                  _m("quick_add.leg_unknown_sport", "no {sport} workout called “{text}”", text=named,
                     sport=_sport_name(sport)))
    return idx, p


def _parse_legs(idx: Index, parts: List[Part], out: Dict[str, Any], cursor: int, date: Optional[str]) -> Dict[str, Any]:
    """The answer for a line of several legs: ``legs`` in place of ``fill`` (null while an error stands), every part and
    issue saying its leg."""
    legs: List[Dict[str, Any]] = []
    slots: List[str] = []
    before: Optional[str] = None
    if not MS.MIN_LEGS <= len(parts) <= MS.MAX_LEGS:
        out["issues"].append(_issue("error", _m(
            "multisport.count", "a multisport session has {min} to {max} legs, not {count}", min=MS.MIN_LEGS,
            max=MS.MAX_LEGS, count=len(parts)) if len(parts) > 1 else _m(
            "quick_add.one_leg", "Type what comes next, e.g. brick 1h + 5 km.")))
        parts = parts[:MS.MAX_LEGS]
    for n, part in enumerate(parts, 1):
        own, p = _read_part(idx, part, before)
        r = p.r
        before = r.workout.sport if r.workout is not None else None
        read = _built(idx.ws, r, date, None)
        out["understood"] += [{**x, "leg": n} for x in r.understood]
        for i in read["issues"]:
            text = labelled(_m("race.leg", "Leg {leg}", leg=n), _message(i))
            out["issues"].append({**i, "message": text, **messages.payload(text)})
        if r.slot:
            slots.append(r.slot)
        if read["fill"] is not None:
            legs.append({**read["fill"], "km": r.km, "duration": r.duration, "sport": r.workout.sport,
                         "name": MS.bare(read["name"], idx.ws.settings.garmin_prefix or ""), "type": read["type"],
                         "est_duration_sec": read["est_duration_sec"]})
        if part.start <= cursor <= part.start + len(part.text):
            p.text = part.text
            found, span = suggestions(own, p, part.text, cursor - part.start)
            out["suggestions"] = found
            out["replace"] = {k: v + part.start for k, v in span.items()}
    if len(set(slots)) > 1:
        out["issues"].append(_issue("error", _m("quick_add.two_slots", "Two times of day: type am or pm once.")))
    if len(legs) == len(parts) and not any(i["severity"] == "error" for i in out["issues"]):
        for leg in legs:
            leg["slot"] = slots[0] if slots else None
        out.update(legs=legs, name=" + ".join(x["name"] for x in legs),
                   est_duration_sec=sum(x["est_duration_sec"] for x in legs))
    return out


def _message(issue: Dict[str, Any]) -> str:
    """An issue's message, with its code when it has one."""
    text = issue["message"]
    return text if isinstance(text, messages.Msg) or "code" not in issue else messages.Msg(text, issue["code"], issue["params"])


# ============================================================================= the entry point
def _built(ws: M.Workspace, r: Result, date: Optional[str], halfway: Optional[bool]) -> Dict[str, Any]:
    """What was read for one session, built by the engine: its issues, and the fill with the day's name, type, size and
    time; ``fill`` is None while an error stands."""
    from alex import ops                                    # ops imports the engine; imported late to keep this light
    out: Dict[str, Any] = {"issues": r.issues, "fill": None}
    if not r.ok:                       # not sized either: ``tail`` reports a missing size
        return out
    fill = {"workout": r.workout.id, "km": r.km if r.km_typed else None,
            "duration": r.duration if r.duration_typed else None, "overrides": r.overrides,
            "removed": r.removed, "added": r.added, "slot": r.slot}
    try:
        pv = ops.preview_workout(
            ws, workout=r.workout.id, definition=None, date=date, km=r.km, duration=r.duration,
            overrides={k: M.from_dict(M.BlockOverride, v) for k, v in r.overrides.items()},
            removed=list(r.removed), added=[M.from_dict(M.AddedBlock, a) for a in r.added],
            local_blocks=None, halfway=halfway)
    except ops.OpsError as e:
        out["issues"] = r.issues + list(e.issues or [_issue("error", messages.text_of(e))])
    else:
        out["issues"] = r.issues + [i for i in pv["issues"] if i not in r.issues]
        out.update(fill=fill if not any(i["severity"] == "error" for i in out["issues"]) else None,
                   name=pv["name"], type=pv["type"], km=r.km, duration=r.duration,
                   est_duration_sec=pv["est_duration_sec"])
    return out


def parse(ws: M.Workspace, text: str, *, cursor: Optional[int] = None, workout: Optional[str] = None,
          km: Optional[float] = None, duration: Optional[str] = None, date: Optional[str] = None,
          halfway: Optional[bool] = None) -> Dict[str, Any]:
    """Read a quick add. ``workout``, ``km`` and ``duration`` are the editor's current values: used when the text doesn't
    give them (said so in ``understood``). Answers ``{text, fill, understood, issues, suggestions, replace, name, type, km,
    duration, est_duration_sec, legs, examples}``; ``fill`` is null while an error stands. A line of several sessions
    ("brick 1h + 5 km") has ``legs`` instead of ``fill``, and doesn't use the editor's values. Never writes anything."""
    text = str(text or "")[:MAX_TEXT]
    cursor = len(text) if cursor is None else max(0, min(int(cursor), len(text)))
    idx = Index.of(ws)
    p = Parser(idx, text, workout, km, duration)
    out: Dict[str, Any] = {"text": text, "fill": None, "understood": [], "issues": [], "suggestions": [],
                           "replace": {"start": cursor, "end": cursor}, "name": None, "type": None, "km": None,
                           "duration": None, "est_duration_sec": None, "legs": None, "examples": examples(idx)}
    parts = split_legs(idx, text)
    if parts is not None:
        return _parse_legs(idx, parts, out, cursor, date)
    if text.strip():
        rest = p.head()
        r = p.r
        if r.workout is not None and not r.issues:
            p.tail(rest)
        elif r.workout is None and not r.issues:
            first = text.split()[0]
            ex = out["examples"]
            eg = (_m("quick_add.examples_two", "“{first}” or “{second}”", first=ex[0], second=ex[1]) if len(ex) == 2
                  else (' or '.join(_quote(x) for x in ex) or 'GA 10'))
            r.error(_m("quick_add.unknown_head", "“{text}” isn't a workout or a type of yours. Start with one, e.g. "
                       "{examples}.", text=first, examples=eg))
        out["understood"] = r.understood
        out.update(_built(ws, r, date, halfway))
    out["suggestions"], out["replace"] = suggestions(idx, p, text, cursor)
    return out
