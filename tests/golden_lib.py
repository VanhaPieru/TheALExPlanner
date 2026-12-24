"""The reference output: what the engine gives for a whole season, and how its bytes are written.

``tests/reference/`` is the output for the sample season (``fixtures/workspace_sample.json``), written by
``python dev/sample_season.py --reference``; tests/README.md says when that may be done. ``tests/golden/`` is the same for
the private season, on its owner's computer only: never written by anything here.

What changes at each run is made constant: DTSTAMP in plan.ics is ``FIXED_DTSTAMP``, and the export's "generated" is left out.
"""
import json
from pathlib import Path

TESTS = Path(__file__).resolve().parent
ROOT = TESTS.parent
REFERENCE = TESTS / "reference"
FIXED_DTSTAMP = "20000101T000000Z"
REFERENCE_FILES = ["check.txt", "meta.json", "plan.ics", "schedule.json", "summaries.json", "workouts.json"]


def _json(obj):
    return (json.dumps(obj, ensure_ascii=False, indent=1) + "\n").encode("utf-8")


def _text(s):
    return s.replace("\r\n", "\n").encode("utf-8")


def unfold(ics):
    """An .ics file with its long lines joined again (RFC 5545 folds them at 75 bytes)."""
    return ics.replace(b"\r\n ", b"")


def outputs(ws):
    """The reference files of a workspace (name -> bytes), through the engine only."""
    from alex.engine import Engine
    from alex.ics import build_ics
    eng = Engine(ws)
    days = sorted((eng.resolve_day(e) for e in ws.calendar), key=lambda d: d.date)
    workouts, sched, summaries, warnings = eng.build(days)
    s = ws.settings
    ics = build_ics(s.workspace_name, s.garmin_tag, s.garmin_prefix, days,
                    {p.key: p for p in ws.strength_phases}, stamp=FIXED_DTSTAMP)
    lines, week = [], None                      # `plan.py check`'s listing
    for w in warnings:
        lines.append(f"warning: {w}")
    for d in days:
        if d.entry.week != week:
            week = d.entry.week
            lines.append(f"\n{week or ''}")
        lines.append(f"  {d.date:%a %Y-%m-%d}  {d.name[len(s.garmin_prefix):]}")
        lines.append(f"      {d.summary}")
    lines.append(f"\nOK: {len(days)} runs, {len(workouts)} distinct Garmin workouts, {sum(d.km for d in days):.0f} km.")
    return {
        "workouts.json": _json({n: p for n, (p, v) in workouts.items()}),
        "schedule.json": _json([{"date": d.isoformat(), "workout": n} for d, n in sched]),
        "summaries.json": _json(summaries),
        "meta.json": _json({"plan": s.workspace_name, "prefix": s.garmin_prefix,
                              "workouts": len(workouts), "dates": len(sched)}),
        "plan.ics": ics.encode("utf-8"),
        "check.txt": _text("\n".join(lines) + "\n"),
    }
