"""Heart-rate readings of a done activity (docs/planned-vs-done.md#max-hr-log): the rules of the max HR
log that are the same in every sport. Pure: no I/O, no clock, no workspace.

``alex/sports/run_fitness.py`` and ``alex/sports/bike_fitness.py`` add what is their own (what explains a sudden rise, a
reading that follows the steps, the words of a flag); ``alex/fitness.py`` joins the data. Everything works on the cache's
``series``: equal-length columns, ``t`` in seconds from the start and ``hr``; any value may be None. The constants are the
module-level names below (they were ``run_fitness``', WP17 M7).
"""
from __future__ import annotations

import math
from typing import Any, Callable, Dict, List, Optional, Sequence, Tuple

from alex.messages import msg as _m

HELD_PEAK_S = 5              # the held peak: the highest HR held this many seconds (D-W343)
MAX_SAMPLE_GAP_S = 10        # a sample counts until the next one, at most this long (review R4: Smart recording and
                             # the 10 000-point thinning of long runs leave 2-8 s gaps)
MIN_HELD_SAMPLES = 2         # a held window needs at least this many HR samples (one sparse sample is never "held")
SPARSE_GAP_S = 1.5           # a series whose median gap is above this is sparse: the index's own max is not compared
JUMP_BPM = 20                # jump: the peak comes after a rise of at least this many bpm ...
JUMP_WINDOW_S = 5            # ... in at most this many seconds
SHORT_GAP_BPM = 6            # short: raw max − held peak at least this many bpm (the peak lasted under 5 s)
ABOVE_BPM = 8                # above: the peak at least this many bpm above the profile max on an easy day
HARD_AVG_PCT = 0.88          # context "hard": average HR at least this share of the profile max
SHOW_PCT = 0.90              # rows below this share of the profile max are behind "Show all (N)"
CLOSE_BPM = 3                # "nothing comes close": no clean reading within this of the profile max
#: The held peak is offered only when no flag fired, or ``short``, or ``above`` (review m4: a first real max
#: test inside an easy activity is offered, its flag text says to check it; it never becomes the headline, which is clean).
OFFER_FLAGS = (None, "short", "above")
EVENT_RACE = "race"          # Garmin's event type of a race


# ============================================================================= small helpers
def num(v: Any) -> Optional[float]:
    return float(v) if isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(v) else None


def column(series: Optional[Dict[str, Any]], key: str) -> List[Optional[float]]:
    col = (series or {}).get(key) or []
    return [num(v) for v in col] if isinstance(col, list) else []


def has_hr_series(series: Optional[Dict[str, Any]]) -> bool:
    """The activity has a time series with heart rate (the max HR checks need it)."""
    t, hr = column(series, "t"), column(series, "hr")
    return bool(t) and any(v is not None for v in hr)


def samples(series: Optional[Dict[str, Any]], *keys: str) -> List[Tuple[float, ...]]:
    """Rows ``(t, key1, key2 …)`` where ``t`` and ``hr`` (if asked) are known, in time order."""
    t = column(series, "t")
    cols = [column(series, k) for k in keys]
    out = []
    for i, ti in enumerate(t):
        if ti is None:
            continue
        vals = tuple(c[i] if i < len(c) else None for c in cols)
        out.append((ti,) + vals)
    out.sort(key=lambda r: r[0])
    return out


# ============================================================================= the held peak (planned-vs-done.md)
def held_peak(series: Optional[Dict[str, Any]], seconds: float = HELD_PEAK_S) -> Optional[Dict[str, Any]]:
    """The highest heart rate held for ``seconds``: the max over the series of the lowest HR of each window of that
    length (each sample lasts until the next one, at most ``MAX_SAMPLE_GAP_S``, so 4-5 s sampling holds a plateau as
    1 s sampling does; a window holds at least ``MIN_HELD_SAMPLES`` samples; a missing HR breaks a window).
    ``{bpm, t}`` (``t`` = the window's start, s) or None without an HR series or a window that long."""
    rows = [(t, hr) for t, hr in samples(series, "hr")]
    if not rows:
        return None
    dur = []
    for i, (t, _hr) in enumerate(rows):
        gap = rows[i + 1][0] - t if i + 1 < len(rows) else 1.0
        dur.append(min(gap, MAX_SAMPLE_GAP_S) if gap > 0 else 1.0)
    best: Optional[Tuple[float, float]] = None
    n = len(rows)
    need = min(MIN_HELD_SAMPLES, max(1, math.ceil(seconds)))
    for i in range(n):
        lo, total, j = math.inf, 0.0, i
        while j < n and (total < seconds - 1e-9 or j - i < need):
            hr = rows[j][1]
            if hr is None:
                break
            lo = min(lo, hr)
            total += dur[j]
            j += 1
        if total >= seconds - 1e-9 and j - i >= need and (best is None or lo > best[0]):
            best = (lo, rows[i][0])
    return {"bpm": int(round(best[0])), "t": best[1]} if best else None


def median_gap(series: Optional[Dict[str, Any]]) -> Optional[float]:
    """The median time between two HR samples, s (None with fewer than two)."""
    t = [r[0] for r in samples(series, "hr") if r[1] is not None]
    gaps = sorted(b - a for a, b in zip(t, t[1:]) if b > a)
    return gaps[len(gaps) // 2] if gaps else None


def is_sparse(series: Optional[Dict[str, Any]]) -> bool:
    """The series is visibly sparser than 1 Hz (``SPARSE_GAP_S``): Smart recording, or a long run Garmin thinned."""
    g = median_gap(series)
    return g is not None and g > SPARSE_GAP_S


def raw_peak(series: Optional[Dict[str, Any]]) -> Optional[Dict[str, Any]]:
    """The highest HR sample of the series and its time: ``{bpm, t, i}`` (``i`` in the rows of ``samples``)."""
    rows = samples(series, "hr")
    best = None
    for i, (t, hr) in enumerate(rows):
        if hr is not None and (best is None or hr > best[0]):
            best = (hr, t, i)
    return {"bpm": int(round(best[0])), "t": best[1], "i": best[2]} if best else None


# ==================================================================== the checks every sport has (planned-vs-done.md)
def flag(code: str, text: Any) -> Dict[str, Any]:
    return {"code": code, "text": text}


def no_detail() -> Dict[str, Any]:
    return flag("no_detail", _m("fitness.flag_no_detail", "No detail: not checked"))


def jump(rows: List[Tuple[float, ...]], p: int, explained: Optional[Callable[[Tuple, Tuple], bool]] = None
         ) -> Optional[Dict[str, Any]]:
    """A rise of ``JUMP_BPM`` or more in ``JUMP_WINDOW_S`` up to the peak, row ``p`` of ``rows`` (``(t, hr, ...)``).
    ``explained(low row, peak row)``: whether the effort rose as much, which makes the rise a real one."""
    t_p, hr_p = rows[p][0], rows[p][1]
    best: Optional[Tuple[float, ...]] = None
    for k in range(p - 1, -1, -1):
        if t_p - rows[k][0] > JUMP_WINDOW_S:
            break
        if rows[k][1] is not None and (best is None or rows[k][1] < best[1]):
            best = rows[k]
    if best is None or hr_p - best[1] < JUMP_BPM or (explained is not None and explained(best, rows[p])):
        return None
    bpm, secs = int(round(hr_p - best[1])), max(1, int(round(t_p - best[0])))
    return flag("jump", _m("fitness.flag_jump", "Jumped {bpm} bpm in {seconds} s", bpm=bpm, seconds=secs))


def short(series: Optional[Dict[str, Any]], top: float) -> Optional[Dict[str, Any]]:
    """The highest reading ``top`` wasn't held. Review R4: on a sparse series the index's own max may be a sample the
    series no longer has (Garmin thins an activity longer than ~2 h 45 to 10 000 points): the held peak is then compared
    with the series' own highest sample only."""
    peak, held = raw_peak(series), held_peak(series)
    if peak and is_sparse(series):
        top = peak["bpm"]
    if held is None or top - held["bpm"] >= SHORT_GAP_BPM:
        return flag("short", _m("fitness.flag_short", "Peak held under {seconds} s", seconds=HELD_PEAK_S))
    return None


def far_above(bpm: Optional[float], profile_max: Optional[float], context: str) -> bool:
    """A value at least ``ABOVE_BPM`` above the max in use on an easy day; the words are the sport's."""
    return bool(bpm is not None and profile_max and context == "easy" and bpm >= profile_max + ABOVE_BPM)


# ====================================================== one activity's reading, and the headline (planned-vs-done.md)
def context_of(*, event_type: Optional[str], race_link: bool, quality: bool, avg_hr: Optional[float],
               profile_max: Optional[float]) -> str:
    """``race`` (Garmin's event type ``race``, or linked to a race session), ``hard`` (a quality session, or an
    average HR at least ``HARD_AVG_PCT`` of the profile max), else ``easy``."""
    if event_type == EVENT_RACE or race_link:
        return "race"
    if quality or (avg_hr is not None and profile_max and avg_hr >= HARD_AVG_PCT * profile_max):
        return "hard"
    return "easy"


def reading(series: Optional[Dict[str, Any]], max_hr: Optional[float], found: Optional[Dict[str, Any]],
            mark: Optional[str] = None) -> Dict[str, Any]:
    """One activity's row of the log: ``{max_hr, held_peak, detail, flag, flag_text, mark, clean, value}``. ``found`` is the
    first check that fired (``flag``), ``mark`` the user's ``real`` / ``spike``: see ``run_fitness.max_hr_reading``."""
    detail = has_hr_series(series)
    held = held_peak(series) if detail else None
    peak = raw_peak(series) if detail else None
    top = max((x for x in (num(max_hr), peak["bpm"] if peak else None) if x is not None), default=None)
    code = found["code"] if found else None
    if mark == "spike":
        clean, value = False, None
    elif mark == "real":
        clean = detail and held is not None
        value = held["bpm"] if clean else None
    else:
        clean = detail and held is not None and code is None
        value = held["bpm"] if detail and held is not None and code in OFFER_FLAGS else None
    return {"max_hr": int(round(top)) if top is not None else None, "held_peak": held["bpm"] if held else None,
            "detail": detail, "flag": code, "flag_text": found["text"] if found else None, "mark": mark,
            "clean": bool(clean), "value": value}


def headline(readings: Sequence[Dict[str, Any]], profile_max: Optional[float]) -> Dict[str, Any]:
    """The headline over the log's rows (each a ``max_hr_reading`` plus ``id`` and ``date``, newest first or any order):
    ``best`` = the clean row with the highest held peak (ties: the newest); ``unchecked`` = the highest raw max without
    detail when it is above ``best`` ("193 on Oct 2: no detail, not checked"); ``offer`` = ``best``'s held peak only when
    it is above the profile max (D-W344: never lower); ``close`` = False when no clean reading is within ``CLOSE_BPM`` of
    the profile max (the information line, no button); ``below_by`` = how far ``best`` is under it."""
    clean = [r for r in readings if r.get("clean") and r.get("held_peak") is not None]
    best = max(clean, key=lambda r: (r["held_peak"], r.get("date") or ""), default=None)
    no_detail = [r for r in readings if not r.get("detail") and r.get("max_hr") is not None]
    top_nd = max(no_detail, key=lambda r: (r["max_hr"], r.get("date") or ""), default=None)
    unchecked = top_nd if top_nd and (best is None or top_nd["max_hr"] > best["held_peak"]) else None
    pm = num(profile_max)
    offer = best["held_peak"] if best and (pm is None or best["held_peak"] > pm) else None
    close = bool(best and pm is not None and best["held_peak"] >= pm - CLOSE_BPM)
    return {"best": best, "unchecked": unchecked, "offer": offer, "close": close if pm is not None else None,
            "below_by": int(round(pm - best["held_peak"])) if best and pm is not None and best["held_peak"] < pm else None}
