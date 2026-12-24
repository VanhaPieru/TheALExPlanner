"""What a calendar event says and when it is: shared by the ``.ics`` export and the Google calendar sync (QoL-21,
docs/sync.md#events, D-W324, D-W325, D-W327).

Pure: no I/O and no clock. The days are the engine's resolved days (``alex.engine.Day`` after ``Engine.payload``,
which sets ``summary``, ``summary_parts`` and ``duration_s``) or frozen days rendered from their snapshot
(``alex.freeze.FrozenDay``, with its own ``duration_s``). The duration is always the engine's existing estimate
(``estimatedDurationInSecs``, the number the workout preview and the weekly time show); nothing here estimates.

Event words are not translated (Q6): ``+ strength``, ``Strength``, ``Week:``, ``~1 h 25`` read the same whatever the
UI language, so switching it never changes an event. Names, steps and notes are the user's own words, already in the
athlete's units (QoL-15).

Start times: a session's own ``start``; else the *PM sessions* time for a PM session and the weekday's time
for an AM or any-time one; a second session of a day under the same default starts when the one before it ends, and
a session with its own start at or before that default time pushes the day's default-timed sessions of its rule to
start when it ends (review m8); no time = an all-day event. Times are local to this PC: the ``.ics`` writes a floating local time, the Google event a
``dateTime`` with this PC's UTC offset for that date (``rfc3339``), so summer time is right on each side of a change.
"""
from __future__ import annotations

import datetime as dt
import re
from dataclasses import dataclass
from typing import Any, Dict, Iterable, List, Mapping, Optional, Sequence, Tuple

from alex.multisport import WholeDay, bare
from alex.multisport import title as whole_title
from alex.sports.base import TIME, SessionSize
from alex.util import parse_hmm

ROUND_MIN = 5                        # durations are rounded to 5 minutes
UNTIMED_MIN = 60                     # a timed event of a session without an estimate lasts 1 h
WEEKDAY_KEYS = ("mon", "tue", "wed", "thu", "fri", "sat", "sun")
PM_KEY = "pm"
TIME_RE = re.compile(r"^([01][0-9]|2[0-3]):[0-5][0-9]$")
SUMMARY_NOTE_MAX = 60                # QoL-19: the note's first line in a week event's title


# ----------------------------------------------------------------------------- duration and title
def estimated_duration_s(day: Any) -> float:
    """The engine's estimate of a day, in seconds: ``duration_s`` (set by ``Engine.payload`` on a ``Day``, the
    snapshot's on a ``FrozenDay``); 0 when there is none (only lap steps, or a day not built yet)."""
    v = getattr(day, "duration_s", None)
    return float(v) if v else 0.0


def rounded_minutes(seconds: Optional[float]) -> int:
    """The estimate rounded to 5 minutes (half up), at least 5 for any estimate; 0 = no estimate."""
    if not seconds or seconds <= 0:
        return 0
    return max(ROUND_MIN, int((seconds + ROUND_MIN * 30) // (ROUND_MIN * 60)) * ROUND_MIN)


def duration_text(minutes: int) -> str:
    """``~55 min``, ``~1 h``, ``~1 h 25``; empty for 0 (no estimate)."""
    if minutes <= 0:
        return ""
    if minutes < 60:
        return f"~{minutes} min"
    h, m = divmod(minutes, 60)
    return f"~{h} h" if m == 0 else f"~{h} h {m:02d}"


def event_title(day: Any, prefix: str) -> str:
    """A session event's title (D-W324): the name without the Garmin prefix, ``+ strength`` when the day has strength,
    then `` · ~55 min`` (no suffix without an estimate). ``Tempo 10 km · ~55 min``. A session sized by a time whose name
    says that time ("SST 2×20 min · 1h15") has no suffix either (BK-11). A multisport session has
    its own name, or its legs' ("Endurance · 1h + GA 5 · ~1 h 30"), and always the suffix."""
    if isinstance(day, WholeDay):
        name = whole_title(day.entry.multi, [bare(d.name, prefix) for d in day.parts])
        dur = duration_text(rounded_minutes(estimated_duration_s(day)))
        return f"{name} · {dur}" if dur else name
    name = bare(day.name, prefix)
    if getattr(day.entry, "strength", None):
        name += " + strength"
    dur = duration_text(rounded_minutes(estimated_duration_s(day)))
    return f"{name} · {dur}" if dur and not _name_says_duration(day, name) else name


def _name_says_duration(day: Any, name: str) -> bool:
    try:
        sec = parse_hmm(getattr(day.entry, "duration", None))
    except ValueError:
        return False
    return bool(sec) and day.sport.size_text(SessionSize(TIME, sec)) in name


# ----------------------------------------------------------------------------- description
def own_lines(day: Any) -> Optional[List[str]]:
    """The lines of a day whose sport reads one line per line (``SportModule.event_lines``), else None."""
    sport = getattr(day, "sport", None)
    return sport.event_lines(day) if sport is not None else None


def step_lines(day: Any) -> List[str]:
    """The day's steps one per line: the sport's own lines, else the engine's summary pieces (``summary_parts``). A
    frozen day uses the engine's day when its workout is unchanged, else its snapshot's one-line summary as one line
    (the summary text can't be split safely: a progression piece holds an arrow too)."""
    lines = own_lines(day)
    if lines is not None:
        return lines
    parts = getattr(day, "summary_parts", None)
    if parts is None and getattr(day, "day", None) is not None:
        parts = getattr(day.day, "summary_parts", None)
    if parts:
        return list(parts)
    return [day.summary] if getattr(day, "summary", None) else []


def strength_line(day: Any, strength: Optional[Mapping[str, Any]]) -> Optional[str]:
    """``Strength B (Foundation), after the run: ...`` (as the .ics always wrote it), None without strength.
    ``strength`` maps a strength key to its phase (``alex.model.StrengthPhase``)."""
    st_key = getattr(day.entry, "strength", None)
    if not st_key:
        return None
    ph = (strength or {}).get(st_key)
    phase = ph.phase if ph is not None else ""
    ex = (ph.exercises or "") if ph is not None else ""
    return f"Strength {st_key} ({phase}), after the {day.sport.activity_noun()}: " + ex.replace("\n", "; ")


def _whole_description(day: WholeDay, strength: Optional[Mapping[str, Any]], note: bool, layout: str,
                       prefix: str) -> str:
    """The text of a multisport session: one part per leg (its name, the time and distance given for it, then what the
    event of that session alone says), the planned transition between two of them, and the week once."""
    blocks: List[str] = []
    for i, d in enumerate(day.parts):
        multi = d.entry.multi
        head = [f"{i + 1}. {bare(d.name, prefix)}"]
        if multi.time:
            head.append(f"Time: {multi.time}")
        if multi.km is not None:
            head.append(f"Distance: {multi.km:g} km")
        blocks.append("\n".join([*head, event_description(d, strength, note=note, layout=layout, week=False)]).strip())
        if multi.gap and i < len(day.parts) - 1:
            blocks.append(f"Transition {multi.gap}")
    if getattr(day.entry, "week", None):
        blocks.append(f"Week: {day.entry.week}")
    return ("\n" if layout == "ics" else "\n\n").join(blocks)


def event_description(day: Any, strength: Optional[Mapping[str, Any]] = None, *, note: bool = True,
                      layout: str = "ics", week: bool = True, prefix: str = "") -> str:
    """A session event's description (plain text, ``\\n`` line ends).

    ``layout="ics"``: what plan.ics always held: the workout description, ``Steps: a → b → c``, ``Note: ...``,
    the strength line, ``Week: ...``, one per line.
    ``layout="google"``: the workout description, a blank line, the steps one per line, a blank line, then
    ``Note: ...`` (only with ``note``: the athlete's ``session_notes`` option), the strength line and ``Week: ...``.
    A sport with its own lines has them one per line in either layout, before the note
    (user-guide.md#strength-bike-swim).
    ``note`` False leaves the session note out of either layout, ``week`` False the week line. A multisport session has
    one part per leg (``_whole_description``), named without the Garmin ``prefix``."""
    if isinstance(day, WholeDay):
        return _whole_description(day, strength, note, layout, prefix)
    entry = day.entry
    text_note = getattr(entry, "note", None) if note else None
    week_label = getattr(entry, "week", None) if week else None
    tail = []
    if text_note:
        tail.append("Note: " + text_note)
    st = strength_line(day, strength)
    if st:
        tail.append(st)
    if week_label:
        tail.append(f"Week: {week_label}")
    lines = own_lines(day)
    if layout == "ics" and lines is not None:
        return "\n".join(([day.description.strip()] if day.description.strip() else []) + lines + tail)
    if layout == "ics":
        return "\n".join([day.description, "Steps: " + (day.summary or "")] + tail)
    if layout != "google":
        raise ValueError(f"unknown layout {layout!r}")
    blocks = [day.description.strip(), "\n".join(step_lines(day)), "\n".join(tail)]
    return "\n\n".join(b for b in blocks if b)


# ----------------------------------------------------------------------------- week-note events (QoL-19)
def week_summary(heading: Optional[str], note: str) -> str:
    """A week event's title: ``"M 16 · Tune-up 10K Sat: no long run"`` (the week's label, else its phase, then the
    note's first line cut at 60 characters), or ``"Week note: ..."`` for a week without either (QoL-19, D-W287)."""
    first = (note.strip().splitlines() or [""])[0].strip()
    if len(first) > SUMMARY_NOTE_MAX:
        first = first[:SUMMARY_NOTE_MAX - 1].rstrip() + "…"
    return f"{heading} · {first}" if heading else f"Week note: {first}"


def week_event_text(label: Optional[str], phase: Optional[str], note: str) -> Tuple[str, str]:
    """(title, description) of a week-note event, the same in the .ics and on Google."""
    return week_summary(label or phase, note), note


# ----------------------------------------------------------------------------- start times
@dataclass(frozen=True)
class EventTime:
    """When one session's event is: ``start`` / ``end`` local naive times, both None for an all-day event on
    ``date`` (the session's date; ``end`` may fall on the next day)."""
    date: dt.date
    start: Optional[dt.datetime] = None
    end: Optional[dt.datetime] = None

    @property
    def all_day(self) -> bool:
        return self.start is None


def valid_time(value: Any) -> bool:
    """A ``HH:MM`` 24-hour text (``06:30``, ``18:00``)."""
    return isinstance(value, str) and bool(TIME_RE.match(value))


def _clock(value: Any) -> Optional[dt.time]:
    if not valid_time(value):
        return None
    h, m = value.split(":")
    return dt.time(int(h), int(m))


def _setting(event_times: Any, key: str) -> Optional[str]:
    """One time of ``settings.event_times`` (the model object, a plain dict or None)."""
    if event_times is None:
        return None
    if isinstance(event_times, Mapping):
        return event_times.get(key)
    return getattr(event_times, key, None)


def default_rule(slot: Optional[str]) -> str:
    """Which default a session without its own start takes: ``pm`` for a PM session, else its weekday's."""
    return PM_KEY if slot == "pm" else "day"


def default_start(event_times: Any, date: dt.date, slot: Optional[str]) -> Optional[str]:
    """The default start (``HH:MM``) of a session on ``date`` with ``slot``, None when that time isn't set."""
    key = PM_KEY if slot == "pm" else WEEKDAY_KEYS[date.weekday()]
    v = _setting(event_times, key)
    return v if valid_time(v) else None


def event_minutes(duration_s: Optional[float]) -> int:
    """How long a timed event lasts: the rounded estimate, 1 h without one."""
    return rounded_minutes(duration_s) or UNTIMED_MIN


def event_times(sessions: Iterable[Tuple[dt.date, Optional[str], Optional[str], Optional[float]]],
                event_times_setting: Any) -> List[EventTime]:
    """The event time of each session, in the order given: ``(date, start, slot, duration_s)`` per session, each day's
    sessions in the day's order (slot, then id: ``alex.util.session_key``). ``event_times_setting`` is
    ``settings.event_times`` (None = no default times). See the module docstring for the rule."""
    out: List[EventTime] = []
    items = list(sessions)
    chain: Dict[Tuple[dt.date, str], dt.datetime] = {}          # (date, rule) -> where the last one of it ended
    # review m8: a session with its own start at or before its rule's default time pushes that day's default-timed
    # sessions of the same rule to start when it ends (the latest such end), whatever their order in the day
    pushed: Dict[Tuple[dt.date, str], dt.datetime] = {}
    for date, start, slot, duration_s in items:
        own = _clock(start)
        t = _clock(default_start(event_times_setting, date, slot)) if own is not None else None
        if own is not None and t is not None and own <= t:
            end = dt.datetime.combine(date, own) + dt.timedelta(minutes=event_minutes(duration_s))
            key = (date, default_rule(slot))
            pushed[key] = max(end, pushed.get(key, end))
    for date, start, slot, duration_s in items:
        minutes = event_minutes(duration_s)
        own = _clock(start)
        if own is not None:
            begin = dt.datetime.combine(date, own)
        else:
            rule = default_rule(slot)
            begin = chain.get((date, rule))
            if begin is None:
                t = _clock(default_start(event_times_setting, date, slot))
                begin = dt.datetime.combine(date, t) if t is not None else None
                if begin is not None and (date, rule) in pushed:
                    begin = max(begin, pushed[(date, rule)])
            if begin is not None:
                chain[(date, rule)] = begin + dt.timedelta(minutes=minutes)
        if begin is None:
            out.append(EventTime(date))
        else:
            out.append(EventTime(date, begin, begin + dt.timedelta(minutes=minutes)))
    return out


def day_event_times(days: Sequence[Any], event_times_setting: Any) -> List[EventTime]:
    """``event_times`` for resolved days (engine ``Day`` / ``FrozenDay``) given in the calendar's order."""
    return event_times(((d.date, getattr(d.entry, "start", None), getattr(d.entry, "slot", None),
                         estimated_duration_s(d)) for d in days), event_times_setting)


def utc_offset(local: dt.datetime, tz: Optional[dt.tzinfo] = None) -> dt.timedelta:
    """The UTC offset of a local time on its own date: ``tz`` when given (tests), else this PC's zone rules."""
    if tz is not None:
        return local.replace(tzinfo=tz).utcoffset() or dt.timedelta(0)
    return local.astimezone().utcoffset() or dt.timedelta(0)


def rfc3339(local: dt.datetime, tz: Optional[dt.tzinfo] = None) -> str:
    """``2026-12-08T06:30:00-05:00``: a local time with the UTC offset of its date (Google's ``dateTime``)."""
    off = utc_offset(local, tz)
    sign = "-" if off < dt.timedelta(0) else "+"
    mins = abs(int(off.total_seconds())) // 60
    return f"{local.replace(tzinfo=None).isoformat(timespec='seconds')}{sign}{mins // 60:02d}:{mins % 60:02d}"


def google_start_end(when: EventTime, tz: Optional[dt.tzinfo] = None) -> Tuple[Dict[str, str], Dict[str, str]]:
    """The Google event's ``start`` and ``end``: ``{"dateTime": ...}`` when timed, else ``{"date": ...}`` with
    the end the next day (exclusive)."""
    if when.all_day:
        return {"date": when.date.isoformat()}, {"date": (when.date + dt.timedelta(days=1)).isoformat()}
    return {"dateTime": rfc3339(when.start, tz)}, {"dateTime": rfc3339(when.end, tz)}
