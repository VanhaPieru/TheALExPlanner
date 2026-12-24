"""How a rep's length is written, the same way in every sport with sets (run, bike): "1000 m", "20 min", "12s", and a
set of several lengths ("1200-800-800 m", "14+12 min"). Pure text (WP17 M5; it was ``alex/sports/run.py``'s)."""
from __future__ import annotations

from typing import Sequence, Tuple

from alex.model import Segment


def length_parts(length: float, unit: str, thousands: bool = False) -> Tuple[str, str]:
    """Rep length as (number text, unit text), as the workbook shows it: 1000 m, 13 km, 20 min, 12s, 75 sec, 2 min."""
    if unit == "s" and length >= 60 and length % 60 == 0:
        num, ut = length / 60, " min"
    elif unit == "s":
        num, ut = length, ("s" if length < 60 else " sec")
    else:
        num, ut = length, {"m": " m", "km": " km", "mi": " mi", "min": " min"}.get(unit, "")
    txt = f"{num:,.0f}" if thousands and float(num).is_integer() else f"{num:g}"
    return txt, ut


def joined_lengths(segments: Sequence[Segment]) -> str:
    """The reps and lengths of a set's segments as one text: times joined by "+", distances by "-", the unit once when
    they share it ("14+12 min", "1200-800-800 m")."""
    unit_texts = []
    joined = joined_units = ""
    for i, seg in enumerate(segments):
        reps = int(seg.reps or 0)
        num, ut = length_parts(float(seg.length), seg.unit)
        lab = (f"{reps}×" if reps > 1 else "") + num
        jn = "+" if seg.unit in ("min", "s") else "-"
        joined = lab if i == 0 else joined + jn + lab
        joined_units = lab + ut if i == 0 else joined_units + jn + lab + ut
        unit_texts.append(ut)
    same = all(u == unit_texts[0] for u in unit_texts)
    return joined + unit_texts[-1] if same else joined_units
