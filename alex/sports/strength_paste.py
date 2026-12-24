"""*Paste lines* (WP17 M2a, docs/sports/strength.md#typed-lines): a text of exercise lines, written the way athletes
write them, read into lines. Pure: nothing is saved and no exercise is looked up here.

``name`` ``sets``x``amount`` (``sec``, ``s``, ``min``, ``m`` or m:ss; none = reps), "3 sets of 8" in words, ``/leg``
``/side`` ``/arm`` for per side, a trailing weight as the load, text in brackets as the note of the exercise it follows,
"A 2x15 + B 2x15" as two lines, "A, B, C 3x6/leg" as three lines with the same amounts, "2 sets" with no amount, "3 x max"
or "AMRAP" as sets until the lap button (the word as the note). A number may be part of a name ("90/90 hip switch"), but
not one that could be an amount. A line it can't read is one line with the whole text as its name, ``read`` false.
"""
from __future__ import annotations

import re
import unicodedata
from dataclasses import asdict, dataclass
from typing import Any, Dict, List, Optional, Sequence, Tuple

from alex.model import EXERCISE_NAME_MAX

MAX_LINES = 100
AMOUNT_MAX = 10000                      # more than this is no amount of reps, seconds or metres
NAME_WORDS_MAX = 7                      # longer than this is a sentence, not an exercise
NUMBER = r"\d+(?:[.,]\d+)?(?!:\d)"
CLOCK = r"\d{1,3}:[0-5]\d(?!\d)"          # "1:30", minutes and seconds
SETS_OF = r"(?:(?:sets?|s[eé]ries?)\s*(?:of\s+|de\s+|[x×]\s*)|[x×]\s*)"         # what is between the sets and the amount
UNIT = r"(?:secondes?|seconds?|secs?|minutes?|mins?|reps?|m|s)(?![a-zA-Z])"
UPTO = r"(?:\s*[-–]\s*(?P<upto>\d{1,3})(?![\d.,]*\s*(?:kg|lbs?)\b))?"       # "8-10"
PER_SIDE = (r"(?P<side>\s*(?:/\s*(?:legs?|sides?|arms?|jambes?|c[oô]t[eé]s?|bras)\b|"
            r"(?:(?:each|per|a|par)\s+(?:leg|side|arm|jambe|c[oô]t[eé]|bras))\b))?")
#: "3x8", "3 x 30 sec", "3 sets of 10", each maybe per side.
SETS_AMOUNT = re.compile(rf"(?<![\d.,])(?P<sets>\d{{1,2}})\s*{SETS_OF}"
                         rf"(?P<amount>{CLOCK}|{NUMBER})(?![\d.,]*\s*(?:kg|lbs?)\b){UPTO}\s*(?P<unit>{UNIT})?{PER_SIDE}", re.IGNORECASE)
#: "3 x max", "3 sets of AMRAP", or AMRAP alone: as many as possible, so no amount.
SETS_MAX = re.compile(rf"(?:(?<![\d.,])(?P<sets>\d{{1,2}})\s*{SETS_OF}(?P<word>(?:max(?:imum)?|amrap)(?:\s+(?:reps?|r[eé]p[eé]titions?))?)|"
                      rf"\b(?P<alone>amrap))(?![a-zA-Z]){PER_SIDE}", re.IGNORECASE)
SETS_ONLY = re.compile(rf"(?<![\d.,])(?P<sets>\d{{1,2}})\s*(?:sets?|s[eé]ries?)\b(?:\s+each\b)?{PER_SIDE}",
                       re.IGNORECASE)
AMOUNT_ONLY = re.compile(rf"(?<![\d.,:])(?:(?P<clock>{CLOCK})|(?P<amount>{NUMBER})\s*(?P<unit>{UNIT})){PER_SIDE}", re.IGNORECASE)
WEIGHT = re.compile(rf"(?<![\d.,]){NUMBER}\s*(?:kg|lbs?)\b", re.IGNORECASE)
LOAD_WORDS = re.compile(r"\b(?:bodyweight|body weight|backpack|(?:weighted )?vest|kettlebells?|kb|dumbbells?|db|"
                        r"barbell|bands?|poids du corps|sac [aà] dos|halt[eè]res?)(?![a-zA-Z])", re.IGNORECASE)
BULLET = re.compile(r"^\s*(?:[-•*·–]\s+|\d{1,2}[.)]\s+)")
BRACKETS = re.compile(r"[(\[]([^()\[\]]*)[)\]]")
HELD = re.compile("\x00([\ue000-\uf8ff])")              # a bracket's place while the line is split (no digit: not an amount)
#: A number in what is left as a name that could be an amount: alone, with a unit, or "4x6". "90/90", "3-way" and "1 leg"
#: are part of the name.
LOOSE_NUMBER = re.compile(rf"(?<!\S)(?!1\s+(?:legs?|arms?|jambes?|bras)\b)[(@#]*(?:\d[\d.,:]*(?:[-–]\d+)*(?:{UNIT}|kg|lbs?|%)?|\d+\s*[x×].*|"
                          rf"\d+(?:/\d+){{2,}}|\d+/\d+(?=\s*$)|\d+/\s*(?:legs?|sides?|arms?|jambes?|c[oô]t[eé]s?|bras))[,;.)]*(?!\S)", re.IGNORECASE)
PREFIX = re.compile(r"^([^:\d]{2,40}):\s+(?=\S)")
#: Words that only say which version of the exercise before them is meant ("+ bent knee", ", straight knee").
QUALIFIERS = frozenset("straight bent knee knees leg legs arm arms both single one seated standing lying side wide "
                       "narrow close grip".split())


@dataclass
class PastedLine:
    text: str                           # the line as pasted
    read: bool
    name: str
    sets: Optional[int] = None
    length: Optional[float] = None
    unit: Optional[str] = None
    per_side: Optional[bool] = None
    load: Optional[str] = None
    note: Optional[str] = None

    def as_dict(self) -> Dict[str, Any]:
        return asdict(self)


@dataclass
class _Amount:
    sets: Optional[int] = None
    length: Optional[float] = None
    unit: Optional[str] = None
    per_side: Optional[bool] = None


def _unit(text: Optional[str]) -> str:
    t = (text or "").lower()
    if t.startswith("s"):
        return "s"
    if t.startswith("min"):
        return "min"
    return "m" if t == "m" else "reps"


def _number(text: str) -> float:
    v = float(text.replace(",", "."))
    return int(v) if v.is_integer() else v


def _find_amount(segment: str) -> Optional[Tuple[_Amount, str, str]]:
    """``(amount, what is before it, what is after it)``, None when the segment has none."""
    m = (SETS_AMOUNT.search(segment) or SETS_MAX.search(segment) or SETS_ONLY.search(segment)
         or AMOUNT_ONLY.search(segment))
    if not m:
        return None
    g = m.groupdict()
    a = _Amount(sets=int(g["sets"]) if g.get("sets") else None, per_side=True if g.get("side") else None)
    clock = g.get("clock") or (g["amount"] if ":" in (g.get("amount") or "") else None)
    if clock:
        minutes, seconds = clock.split(":")
        a.length, a.unit = int(minutes) * 60 + int(seconds), "s"
    elif g.get("amount"):
        a.length, a.unit = _number(g["amount"]), _unit(g.get("unit"))
    after = segment[m.end():]
    if g.get("word") or g.get("alone"):
        after += f" · {g.get('word') or g['alone']}"
    if g.get("upto"):                                     # "3x8-10": the first number, the range as the note
        after += f" · {g['amount']}-{g['upto']} {a.unit}"
    if (a.sets is not None and a.sets < 1) or (a.length is not None and not 0 < a.length <= AMOUNT_MAX):
        return None
    if a.length is not None and (a.length % 1 if a.unit == "reps" else
                                 a.unit != "m" and a.length * (60 if a.unit == "min" else 1) < 1):
        return None                                       # not a count of reps, not a time
    return a, segment[:m.start()], after


def _clean(name: str) -> str:
    name = re.sub(r"\s+", " ", name).strip(" \t,;:.-–—@·")
    return re.sub(r"\s+(?:with|avec|at|à)$", "", name, flags=re.IGNORECASE).strip(" ,;:-–—@·")


def _qualifiers_only(name: str) -> bool:
    words = re.findall(r"[a-z]+", name.lower())
    return bool(words) and all(w in QUALIFIERS for w in words)


def _nameless(body: str) -> bool:
    """Whether a line starts with its amount ("3x12", "3x12 20 kg") or a qualifier ("straight knee 2x15"): no name yet."""
    found = _find_amount(re.split(r"(?<!\d),|,(?!\d)|\s\+\s", body)[0])
    if found is None:
        return False
    before, after = _clean(found[1]), LOAD_WORDS.sub(" ", WEIGHT.sub(" ", found[2].split("·")[0]))
    return _qualifiers_only(before) if before else not re.search(r"[^\W\d_]", after)


def _stem(name: str) -> str:
    """``name`` without its trailing qualifiers ("Calf raise straight knee" -> "Calf raise")."""
    words = name.split()
    while len(words) > 1 and words[-1].strip(",").lower() in QUALIFIERS:
        words.pop()
    return " ".join(words).strip(" ,")


def _trailing(text: str, loads: List[str], notes: List[str]) -> None:
    """What is left after (or beside) the amount: a load, else a note."""
    if "·" in text.strip(" ·"):                           # the app's own way of showing a line
        for piece in text.split("·"):
            _trailing(piece, loads, notes)
        return
    text = re.sub(r"^\s*(?:@|with\b|at\b|avec\b)\s*", "", text.strip(" ,;:.-–—·"), flags=re.IGNORECASE).strip()
    if not text:
        return
    weight, word = WEIGHT.search(text), LOAD_WORDS.search(text)
    if (weight or word) and len(text.split()) <= 4:
        loads.append(text)
    elif weight:
        loads.append(weight.group(0))
        rest = (text[:weight.start()] + text[weight.end():]).strip(" ,;")
        if rest:
            notes.append(rest)
    else:
        notes.append(text)


def _unread(text: str) -> PastedLine:
    return PastedLine(text=text, read=False, name=text)


def _held(text: str, brackets: Sequence[str]) -> Tuple[str, List[str]]:
    """A piece of a line without its brackets, and what they said."""
    said = [brackets[ord(c) - 0xE000] for c in HELD.findall(text)]
    return HELD.sub(" ", text).strip(), [b for b in said if b]


def _parse_part(part: str, brackets: Sequence[str]) -> Optional[List[Tuple[str, _Amount, List[str], List[str]]]]:
    """One side of a "+": ``[(name, amount, loads, notes)]``, None when it can't be read. A bracket is the note of the
    exercise it follows (of the last one, where several share the amount)."""
    out: List[Tuple[str, _Amount, List[str], List[str]]] = []
    pending: List[Tuple[str, List[str]]] = []             # names still waiting for their amount, with their notes
    segments: List[Tuple[str, List[str]]] = []
    for piece in re.split(r"(?<!\d),|,(?!\d)", part):
        seg, said = _held(piece, brackets)
        if segments and (not seg                          # "Squat 3x8, (slow)"
                         or (_find_amount(seg) is None and _qualifiers_only(_clean(seg)))    # "straight knee": the name before
                         or _qualifiers_only(_clean((_find_amount(seg) or (None, "", ""))[1]))):     # ", straight knee 3x12"
            segments[-1] = (segments[-1][0] + (", " + seg if seg else ""), segments[-1][1] + said)
        elif seg or said:
            segments.append((seg, said))
    for seg, said in segments:
        found = _find_amount(seg)
        if found is None:
            if out:                                       # after the amounts: a remark on the line before
                _trailing(seg, out[-1][2], out[-1][3])
                out[-1][3].extend(said)
            else:
                pending.append((seg, said))
            continue
        amount, before, after = found
        loads: List[str] = []
        notes: List[str] = []
        weight = WEIGHT.search(before)
        if weight:                                        # "Hip thrust 20 kg 3x8"
            loads.append(weight.group(0))
            before = before[:weight.start()] + before[weight.end():]
        name = _clean(before)
        names = [(_clean(p), theirs) for p, theirs in pending] + ([(name, [])] if name else [])
        pending = []
        if not names:
            if not out:                                   # "3x10 push-ups", "3 séries de 8 squats"
                thing, dot, rest = after.partition(" · ")
                names = [(re.sub(r"^(?:of|de|d['’])\s*(?=\w)", "", _clean(thing), flags=re.IGNORECASE), [])]
                after = dot + rest
            else:
                return None
        _trailing(after, loads, notes)
        for n, theirs in names:
            out.append((n, amount, list(loads), theirs + notes))
        out[-1][3].extend(said)
    if pending:                                           # no amount at all: names alone
        for seg, said in pending:
            loads, notes = [], list(said)
            weight = WEIGHT.search(seg)
            if weight:
                loads.append(weight.group(0))
                seg = seg[:weight.start()] + seg[weight.end():]
            out.append((_clean(seg), _Amount(), loads, notes))
    for name, _, _, _ in out:
        if (not name or not re.search(r"[^\W\d_]", name) or len(name.split()) > NAME_WORDS_MAX
                or len(name) > EXERCISE_NAME_MAX or LOOSE_NUMBER.search(name)):
            return None
    return out


def parse_line(text: str) -> List[PastedLine]:
    """One pasted line -> one line or several; one with ``read`` false when it can't be read."""
    original = text.replace("\x00", "").strip()
    body = BULLET.sub("", unicodedata.normalize("NFC", original))
    brackets: List[str] = []

    def hold(m: "re.Match[str]") -> str:
        brackets.append(m.group(1).strip())
        return f" \x00{chr(0xE000 + len(brackets) - 1)} "           # kept in its place: a note on what it follows
    body = BRACKETS.sub(hold, body).strip()
    prefix = None
    m = PREFIX.match(body)
    if m:                                                 # "From mid-January: ..." -> a note on each line
        prefix, body = m.group(1).strip(), body[m.end():]
        if _nameless(HELD.sub(" ", body)):
            prefix, body = None, f"{prefix} {body}"       # "Calf raise: 3x12": it is the name
    out: List[PastedLine] = []
    parts = [p for p in re.split(r"\s\+\s", body) if p.strip()]
    for i, part in enumerate(parts):
        items = _parse_part(part, brackets)
        if not items:
            return [_unread(original)]
        for name, a, loads, notes in items:
            if i and out and _qualifiers_only(name):      # "... straight knee 2x15 + bent knee 2x15"
                name = f"{_stem(out[-1].name)} {name}"
            out.append(PastedLine(text=original, read=True, name=name[:1].upper() + name[1:], sets=a.sets,
                                  length=a.length, unit=a.unit, per_side=a.per_side,
                                  load=" ".join(loads) or None, note=" · ".join(notes) or None))
    if not out:
        return [_unread(original)]
    for line in out:
        extra = [x for x in (prefix,) if x]
        line.note = " · ".join(extra + ([line.note] if line.note else [])) or None
    return out


def parse(text: str) -> List[PastedLine]:
    """Every non-empty line of ``text``."""
    out: List[PastedLine] = []
    for raw in (text or "").splitlines():
        if raw.strip():
            out += parse_line(raw)
        if len(out) >= MAX_LINES:
            break
    return out[:MAX_LINES]
