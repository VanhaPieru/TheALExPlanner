""".ics export of resolved days (docs/architecture.md#the-parts, WP1). Same file as ``plan.py export`` wrote before WP1.

Pure text building: the caller writes the file. ``PRODID`` and the UID scheme are kept from the first version
so calendar apps that subscribed to plan.ics update their events instead of duplicating them.
"""
from __future__ import annotations

import datetime as dt
from typing import Any, Dict, Iterable, Optional, Tuple

from alex.event_text import (SUMMARY_NOTE_MAX, day_event_times, event_description, event_title,  # noqa: F401
                             week_event_text, week_summary)
from alex.multisport import event_days

PRODID = "-//Running plan//plan.py//EN"
UID_DOMAIN = "running-plan"


def esc(s: str) -> str:
    """RFC 5545 TEXT escaping. CRLF and a lone CR count as a line break (fix pack 2 m11: a note from a share file, the
    API or the AI could hold one, and a bare CR is invalid in the file)."""
    s = s.replace("\r\n", "\n").replace("\r", "\n")
    return s.replace("\\", "\\\\").replace(";", "\\;").replace(",", "\\,").replace("\n", "\\n")


def fold(line: str) -> str:
    """RFC 5545 line folding at 75 octets (continuation lines start with a space)."""
    out, cur = [], b""
    for ch in line:
        b = ch.encode()
        if len(cur) + len(b) > (75 if not out else 74):
            out.append(cur.decode())
            cur = b""
        cur += b
    out.append(cur.decode())
    return "\r\n ".join(out)


def build_ics(calendar_name: str, tag: str, prefix: str, days: Iterable[Any],
              strength: Optional[Dict[str, Any]] = None, *, stamp: str,
              weeks: Iterable[Tuple[dt.date, Optional[str], Optional[str], str]] = (),
              event_times: Any = None) -> str:
    """One event per resolved day (``alex.engine.Day`` with ``summary`` set by ``Engine.payload``, or a frozen
    day rendered from its snapshot, ``alex.freeze.FrozenDay``).

    The day's entry gives note, strength and week. ``strength`` maps a strength key to its phase
    (``alex.model.StrengthPhase``); ``stamp`` is the DTSTAMP text (``20261028T101500Z``): pure, the caller reads the
    clock (Phase 1 fix pack).

    UIDs (WP10c, D-W191): the first event of a date keeps ``{tag}-{date}@running-plan``, the UID every earlier version
    gave the date's only event, so a calendar app that subscribed to the file updates it instead of duplicating it; the
    second, third... event of the same date (a double, in the order the caller passes them: slot, then id) get
    ``{tag}-{date}-2@…``, ``{tag}-{date}-3@…``.

    ``weeks`` (QoL-19, D-W287): ``(monday, label, phase, note)`` for each week that has a note, in date order: one more
    all-day event across the whole week (``DTEND`` the next Monday, exclusive) with the stable UID
    ``{tag}-week-{monday}@running-plan``, after the session events. None: the file is what it always was.

    QoL-21 (D-W324, D-W325): the title and description come from ``alex.event_text`` (shared with the Google calendar):
    the title ends with the engine's duration estimate (`` · ~55 min``). ``event_times`` (``settings.event_times``)
    makes an event timed (floating local ``DTSTART`` / ``DTEND``, ``TRANSP:OPAQUE``) when the session has a start time
    or its weekday / PM default has one; otherwise it stays all-day. UIDs stay date-based (D-W191).

    The legs of a multisport session are one event (WP17 M8): it counts once in its date's UIDs."""
    strength = strength or {}
    lines = ["BEGIN:VCALENDAR", "VERSION:2.0", f"PRODID:{PRODID}", "CALSCALE:GREGORIAN",
             "METHOD:PUBLISH", f"X-WR-CALNAME:{esc(calendar_name)}"]
    per_date: Dict[dt.date, int] = {}
    days = event_days(days)
    for day, when in zip(days, day_event_times(days, event_times)):
        sport = day.sport
        d = day.date
        n = per_date[d] = per_date.get(d, 0) + 1
        uid = f"{tag}-{d.isoformat()}" + (f"-{n}" if n > 1 else "")
        if when.all_day:
            span = [f"DTSTART;VALUE=DATE:{d:%Y%m%d}", f"DTEND;VALUE=DATE:{d + dt.timedelta(days=1):%Y%m%d}"]
        else:
            span = [f"DTSTART:{when.start:%Y%m%dT%H%M%S}", f"DTEND:{when.end:%Y%m%dT%H%M%S}"]
        lines += ["BEGIN:VEVENT", f"UID:{uid}@{UID_DOMAIN}", f"DTSTAMP:{stamp}", *span,
                  f"SUMMARY:{esc(event_title(day, prefix))}",
                  f"DESCRIPTION:{esc(event_description(day, strength, layout='ics', prefix=prefix))}",
                  f"CATEGORIES:{sport.ics_category()}", "TRANSP:" + ("TRANSPARENT" if when.all_day else "OPAQUE"),
                  "END:VEVENT"]
    for monday, label, phase, note in weeks:
        lines += ["BEGIN:VEVENT", f"UID:{tag}-week-{monday.isoformat()}@{UID_DOMAIN}", f"DTSTAMP:{stamp}",
                  f"DTSTART;VALUE=DATE:{monday:%Y%m%d}", f"DTEND;VALUE=DATE:{monday + dt.timedelta(days=7):%Y%m%d}",
                  f"SUMMARY:{esc(week_event_text(label, phase, note)[0])}",
                  f"DESCRIPTION:{esc(week_event_text(label, phase, note)[1])}",
                  "CATEGORIES:Note", "TRANSP:TRANSPARENT", "END:VEVENT"]
    lines.append("END:VCALENDAR")
    return "\r\n".join(fold(l) for l in lines) + "\r\n"
