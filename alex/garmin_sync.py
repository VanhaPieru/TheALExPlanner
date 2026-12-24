"""WP12: the app's Garmin sync (docs/sync.md#what-a-push-stores, D-W11, D-W20, D-W108).

The workspace twin of ``plan.py push / prune / remove`` (``alex/garmin.py``): the same Garmin calls, the same diff and the
same printout lines, with four differences, all decided:

- **Dry run first.** ``dry_run`` reads Garmin and computes the diff; nothing changes. ``execute`` runs exactly that dry
  run (its ``dry_run_id``), once, and only while the sessions it was computed from are unchanged (a fingerprint of the
  local side: range, names, versions, links). No confirmation prompt: the dry run is the confirmation.
- **Past and future (D-W11).** Identity of a linked Garmin workout is ``garmin.workout_id``: among Garmin workouts with
  the same name, the one the sessions are linked to wins (then the one whose ``[tag:version]`` matches, then the first,
  as ``plan.py``). A changed workout that also has calendar items before the range is **not updated in place**: a new
  version is uploaded, the future items are moved to it, and the old one stays with the past items (kept, like any
  workout with past entries). ``plan.py`` updates in place.
- **Frozen sessions are never pushed** (D-W20): push starts today at the earliest, frozen sessions only count as
  "used" (their snapshot names), like the past rows of the workbook did.
- **Links.** Push writes each pushed session's ``garmin`` link (workout id, calendar item id, pushed hash, time, the
  normalised steps) and ``garmin_sync.last_push`` in one system change (saved, not undoable). Links to workouts or
  calendar items that a push, prune or remove deleted are cleared.

Login (QoL-23, D-W242, D-W260): the open athlete's saved login only, passed in as ``tokens`` (``alex.garmin_login``:
``<config>/garmin/<athlete id>/garmin_login.enc``, encrypted; nothing here reads a global token folder); no athlete
open = Garmin off (409). The rare re-login goes through ``login`` (the password goes straight to python-garminconnect,
never logged or kept). ``reset`` forgets every in-memory Garmin thing at an athlete switch.
HTTP 429 is reported, never retried. Before the first Garmin-changing action into a data folder, a full read-only
backup of the Garmin account is taken (``alex.garmin_tools.backup``); a failed backup blocks the action. After that, a
push that changes Garmin takes one backup a day while "Back up Garmin first" is on (D-W148; the 30 newest are kept), and
with "Clean up past workouts" on it also deletes the plan workouts unused for the grace days (D-W149).

Garmin is called only from ``dry_run``, ``execute`` and ``login``; ``status`` never calls it.
"""
from __future__ import annotations

import contextlib
import copy
import datetime as dt
import hashlib
import json
import logging
import os
import re
import secrets
import threading
import time
from collections import Counter, OrderedDict, defaultdict
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Dict, Iterable, List, Optional, Set, Tuple

from alex import garmin as G
from alex import garmin_login as GL
from alex import garmin_shared
from alex import messages
from alex import model as M
from alex import multisport_garmin as MG               # WP17 M8: a multisport session is one Garmin workout
from alex.engine import Engine, EngineError, names_kept
from alex.messages import msg as _m        # QoL-17: coded messages (language-and-units.md#api-messages)
from alex.exports import ExportError, by_name_right, rendered_days, stops_the_rest
from alex.freeze import local_timestamp, plan_only, pushed_words
from alex.ops import OpsError, issue
from alex.util import session_key

TOKEN_FILE = "garmin_tokens.json"          # python-garminconnect 0.3.x token file inside the token folder
TOKENSTORE_ENV = GL.TOKENSTORE_ENV         # development and tests: one plain token folder (architecture.md)
UNLOCK_TRIES = 3                            # architecture.md: wrong Garmin passwords before only a new login helps
BACKUP_DIR = "garmin-backups"
BACKUP_MARKER = ".first-push-backup.json"   # in <data folder>/garmin-backups: the automatic backup was taken
BACKUP_KEEP = 30                            # D-W148: the newest garmin-backup-*.json files kept in garmin-backups
DEFAULT_GRACE_DAYS = 7                      # D-W149: settings.garmin_cleanup_grace_days when omitted
DRY_RUN_TTL_S = 30 * 60
SCAN_DAYS = 62                              # plan.py: the calendar scan runs to the last session + 62 days
ACTIONS = ("push", "prune", "remove")

_busy = threading.Lock()                    # one Garmin operation at a time
_clients: Dict[str, Any] = {}               # token folder -> logged-in client (saved tokens; no SSO login)
_pending_mfa: Dict[str, Any] = {}           # a login waiting for its MFA code, with its token folder (memory only)
_unlocked: Dict[str, str] = {}              # token folder -> the Garmin password typed in this run (memory only)
_tries: Dict[str, int] = {}                 # token folder -> wrong passwords typed in this run
_dry_runs: "OrderedDict[str, DryRun]" = OrderedDict()
_pulls: "OrderedDict[str, Any]" = OrderedDict()   # WP18a: the checks of alex.garmin_pull (the last 8, 30 minutes, one use)
_progress: Dict[str, Any] = {"active": False}  # what the running Garmin operation is doing (GET /api/garmin/progress)


def progress() -> Dict[str, Any]:
    """The running operation's step for the Sync view's live line; ``{"active": False}`` when idle."""
    return dict(_progress)


def _say(step: str, done: Optional[int] = None, total: Optional[int] = None) -> None:
    for k in ("step_code", "step_params"):                   # QoL-17: a plain step after a coded one has no code
        _progress.pop(k, None)
    _progress.update(active=True, done=done, total=total, **messages.field("step", step))


def backing_up(step: str) -> str:
    """The live line while a Garmin backup runs (``step`` is garmin_tools' own progress text, English)."""
    return _m("garmin_sync.step.backing_up", "Backing up your Garmin account: {step}", step=step.strip())


# ============================================================================= tokens, client, errors
def tokens_present(tokens: Optional[GL.Tokens]) -> bool:
    """Is there a saved login? Checks the file's existence only (no decryption, no Garmin call)."""
    if tokens is None:
        return False
    if tokens.encrypted:
        return GL.has_login(tokens)
    p = Path(tokens.folder)
    f = p if p.suffix.lower() == ".json" else p / TOKEN_FILE
    return f.is_file()


def login_state(tokens: Optional[GL.Tokens]) -> str:
    """``off`` (no athlete: Garmin is off), ``none`` (no saved login, or one that can't be opened), ``locked`` (saved
    behind a password not typed in this run) or ``saved``. Reads the file's header only."""
    if tokens is None:
        return "off"
    if not tokens.encrypted:
        return "saved" if tokens_present(tokens) else "none"
    mode = GL.file_mode(tokens)
    if mode is None or mode == "unreadable":
        return "none"
    if mode == "password" and tokens.key not in _unlocked:
        return "locked"
    return "saved"


def reset() -> None:
    """Forget every in-memory Garmin thing (an athlete switch, tests): the cached clients, a login waiting for its MFA
    code, the dry runs and the pulls (WP18a), the passwords typed in this run and their tries, the progress line."""
    _clients.clear()
    _pending_mfa.clear()
    _dry_runs.clear()
    _pulls.clear()
    _unlocked.clear()
    _tries.clear()
    _progress.clear()
    _progress["active"] = False


def _pause() -> None:
    time.sleep(G.PAUSE)


@contextlib.contextmanager
def _quiet():
    """The library logs a warning per login method Garmin refuses; keep it quiet."""
    log = logging.getLogger("garminconnect")
    previous = log.level
    log.setLevel(logging.ERROR)
    try:
        yield
    finally:
        log.setLevel(previous)


_kind = G.error_kind


def _short(e: BaseException) -> str:
    text = str(e).strip().splitlines()[0] if str(e).strip() else type(e).__name__
    return text[:300]


MSG_RATE_LIMITED = _m("garmin_sync.rate_limited",
                      "Garmin is refusing requests from this computer for now (too many requests, HTTP 429). "
                      "Wait an hour or two, then try again; the app doesn't retry by itself.")
MSG_LOGIN = _m("garmin_sync.login_required",
               "Not logged in to Garmin (no saved login, or it expired). Log in once; the app then remembers you.")
MSG_OFFLINE = _m("garmin_sync.offline", "Can't reach Garmin: check your internet connection, then try again. Nothing was "
                 "changed.")
MSG_BUSY = _m("garmin_sync.busy", "A Garmin operation is running: wait for it to finish.")
MSG_BUSY_OTHER = _m("garmin_sync.busy_other", "Another Garmin operation is running: wait for it to finish.")


def error(kind: str, message: Optional[str] = None, status: Optional[int] = None) -> OpsError:
    status = status or {"login_required": 401, "rate_limited": 429, "busy": 409, "stale": 409,
                        "not_installed": 503}.get(kind, 502)
    message = message or {"login_required": MSG_LOGIN, "rate_limited": MSG_RATE_LIMITED}.get(kind) or \
        _m("garmin_sync.error", "Garmin error")
    return OpsError(status, message, [issue("error", "request", None, None, message)], {"garmin": kind})


def _garmin_error(e: BaseException, doing: str) -> OpsError:
    """``doing`` is a phrase ("reading the activity"), a coded one (``_m("garmin_sync.doing.*", ...)``) shows in the
    UI's language."""
    kind = _kind(e)
    if kind == "login_required":
        _clients.clear()
        return error(kind)
    if kind == "rate_limited":
        return error(kind)
    if G.unreachable(e):
        return error("error", MSG_OFFLINE)
    return error("error", _m("garmin_sync.garmin_answered_error",
                             "Garmin answered with an error while {doing}: {why}. Nothing was changed.",
                             doing=doing, why=_short(G.reason(e))))


def _gc():
    try:
        import garminconnect as gc
    except ImportError:
        raise error("not_installed", _m("garmin_sync.not_installed", "The garminconnect library isn't installed: "
                                        "python -m pip install --upgrade garminconnect")) from None
    return gc


MSG_NO_ATHLETE = _m("garmin_sync.no_athlete",
                    "Garmin is off: no athlete is open (this folder isn't an athlete's on this PC). Open an athlete, or "
                    "add this folder as one (the athlete menu), to use Garmin.")


def _need(tokens: Optional[GL.Tokens]) -> GL.Tokens:
    if tokens is None:
        raise error("no_athlete", MSG_NO_ATHLETE, 409)
    return tokens


def _locked(tokens: GL.Tokens) -> OpsError:
    msg = _m("garmin_sync.locked", "{who}'s Garmin login has a password: type it once to use Garmin in this run.",
             who=tokens.who)
    return error("locked", msg, 423)


def _again(tokens: GL.Tokens) -> OpsError:
    return error("login_required", _m("garmin_sync.login_again",
                                      "Log in to Garmin again for {who}: the saved login can't be opened on this "
                                      "PC (another athlete's, a lost key or a changed password). It is not used.",
                                      who=tokens.who))


def _persist_text(tokens: GL.Tokens, text: str) -> None:
    """Encrypt and save a (refreshed) token text in the mode the file already has
    (architecture.md#athletes-and-logins)."""
    pw = _unlocked.get(tokens.key) if GL.file_mode(tokens) == "password" else None
    GL.write_text(tokens, text, password=pw, data_folders=tokens.data_folders)


def hook_persist(g: Any, tokens: GL.Tokens) -> None:
    """python-garminconnect saves a refreshed login through ``client._persist_tokens()`` (0.3.19), which writes only
    when it was given a file path, and the app never gives one. That method is replaced on this client object with
    one that encrypts and saves (tests/test_athletes_login.py fails if the library renames it)."""
    inner = getattr(g, "client", None)
    if inner is None or not tokens.encrypted:
        return

    def persist() -> None:                       # best effort, like the library's own
        try:
            dumps = getattr(inner, "dumps", None)
            if callable(dumps):
                _persist_text(tokens, dumps())
        except Exception:
            pass
    inner._persist_tokens = persist


def _save_account(g: Any, tokens: GL.Tokens) -> None:
    try:
        GL.write_account(tokens, getattr(g, "display_name", None), getattr(g, "full_name", None),
                         local_timestamp(dt.datetime.now()), tokens.data_folders)
    except Exception:                             # a convenience for the status line only
        pass


def client(tokens: Optional[GL.Tokens]):
    """A client logged in with the athlete's saved login (cached for the process, keyed by the token folder). Never
    logs in with a password. The encrypted login is handed to the library as text, never as a path, so neither its
    own file writing nor its ``GARMINTOKENS`` fallback applies."""
    tokens = _need(tokens)
    g = _clients.get(tokens.key)
    if g is not None:
        return g
    gc = _gc()
    if not tokens.encrypted:
        if not tokens_present(tokens):
            raise error("login_required")
        with _quiet():
            try:
                g = gc.Garmin()
                g.login(str(tokens.folder))
            except Exception as e:
                raise _garmin_error(e, _m("garmin_sync.doing.login_tokens", "logging in with the saved tokens")) \
                    from None
        _clients[tokens.key] = g
        return g
    try:
        text = GL.read_text(tokens, _unlocked.get(tokens.key))
    except GL.LoginError as e:
        if e.kind == "missing":
            raise error("login_required") from None
        if e.kind == "locked":
            raise _locked(tokens) from None
        if e.kind == "wrong_password":             # the password typed this run no longer opens it
            _unlocked.pop(tokens.key, None)
            raise _locked(tokens) from None
        raise _again(tokens) from None
    with _quiet():
        try:
            g = gc.Garmin()
            hook_persist(g, tokens)
            g.login(text)
        except Exception as e:
            raise _garmin_error(e, _m("garmin_sync.doing.login_saved", "logging in with the saved login")) from None
    _save_account(g, tokens)
    _clients[tokens.key] = g
    return g


def cli_client(tokens: Optional[GL.Tokens], ask: Optional[Callable[[str], str]] = None,
               say: Optional[Callable[[str], None]] = None):
    """The command lines' login (user-guide.md#command-line, architecture.md#athletes-and-logins): ``client``; a login
    locked with the athlete's password asks for it at the prompt (``ask``, e.g. ``getpass.getpass``), three tries.
    Raises ``OpsError`` like ``client``."""
    while True:
        try:
            return client(tokens)
        except OpsError as e:
            if e.detail.get("garmin") != "locked" or ask is None or tokens is None:
                raise
            pw = ask(f"{tokens.who}'s Garmin password: ")
            try:
                unlock(tokens, pw)
            except OpsError as e2:
                if e2.detail.get("garmin") != "wrong_password":
                    raise
                if say is not None:
                    say(e2.message)


def unlock(tokens: Optional[GL.Tokens], password: str) -> Dict[str, Any]:
    """architecture.md#athletes-and-logins: the athlete's Garmin password for this run (memory only, never written or
    logged). Three wrong tries, then only a new login (403)."""
    tokens = _need(tokens)
    if not tokens.encrypted or GL.file_mode(tokens) != "password":
        return _ok(_m("garmin_sync.unlock.no_password", "This Garmin login has no password."))
    left = UNLOCK_TRIES - _tries.get(tokens.key, 0)
    if left <= 0:
        msg = _m("garmin_sync.unlock.too_many_tries",
                 "Three wrong passwords: log in to Garmin again for {who} instead.", who=tokens.who)
        raise OpsError(403, msg, [issue("error", "request", None, "password", msg)],
                       {"garmin": "too_many_tries", "tries_left": 0})
    try:
        GL.read_text(tokens, password or "")
    except GL.LoginError as e:
        if e.kind != "wrong_password":
            raise _again(tokens) from None
        _tries[tokens.key] = _tries.get(tokens.key, 0) + 1
        left -= 1
        msg = _wrong_password(tokens)
        raise OpsError(403, msg, [issue("error", "request", None, "password", msg)],
                       {"garmin": "wrong_password", "tries_left": left}) from None
    _tries.pop(tokens.key, None)
    _unlocked[tokens.key] = password
    return _ok(_m("garmin_sync.unlock.done", "Unlocked for this run."))


def _ok(message: str, **kw: Any) -> Dict[str, Any]:
    """``{"ok": True, "message", ...}`` with the message's code and params (QoL-17)."""
    return {"ok": True, **kw, "message": message, **messages.payload(message)}


def _wrong_password(tokens: GL.Tokens) -> str:
    return _m("garmin_sync.wrong_password", "That password doesn't open {who}'s Garmin login.", who=tokens.who)


def _forbidden(message: str, kind: str, field_: Optional[str] = None) -> OpsError:
    return OpsError(403, message, [issue("error", "request", None, field_, message)], {"garmin": kind})


def change_password(tokens: GL.Tokens, old: Optional[str], new: Optional[str]) -> Dict[str, Any]:
    """architecture.md#athletes-and-logins, *Garmin password…*: set (``new``), change (``old`` + ``new``) or remove
    (``old`` only) the password of an athlete's saved login; the file is re-encrypted (removing puts a key back in the
    password store). No Garmin call.
    403 wrong password; 409 no saved login or a Garmin operation running. Passwords are never logged or returned."""
    if not GL.has_login(tokens):
        msg = _m("garmin_sync.password.no_login", "There is no saved Garmin login for {who} on this PC: log in first.",
                 who=tokens.who)
        raise OpsError(409, msg, [issue("error", "request", None, None, msg)], {"garmin": "no_login"})
    if not _busy.acquire(blocking=False):
        raise error("busy", MSG_BUSY)
    try:
        mode = GL.file_mode(tokens)
        try:
            if mode == "password":
                if not old:
                    raise _forbidden(_m("garmin_sync.password.type_current",
                                        "Type {who}'s current Garmin password first.", who=tokens.who),
                                     "wrong_password", "old")
                text = GL.read_text(tokens, old)
            else:
                text = GL.read_text(tokens)
        except GL.LoginError as e:
            if e.kind == "wrong_password":
                raise _forbidden(_wrong_password(tokens), "wrong_password", "old") from None
            raise _again(tokens) from None
        if not new and mode != "password":
            msg = _m("garmin_sync.password.type_new", "Type the new password.")
            raise OpsError(422, msg, [issue("error", "request", None, "new", msg)])
        try:
            GL.write_text(tokens, text, password=new or None, data_folders=tokens.data_folders)
        except GL.LoginError as e:
            why = messages.text_of(e)
            raise OpsError(422, why, [issue("error", "request", None, "new", why)], {"garmin": e.kind}) from None
        except GL.FolderRefused as e:
            why = messages.text_of(e)
            raise OpsError(422, why, [issue("error", "request", None, None, why)],
                           {"garmin": "folder_refused"}) from None
        _tries.pop(tokens.key, None)
        if new:
            _unlocked[tokens.key] = new
            return _ok(_m("garmin_sync.password.set", "{who}'s Garmin login now has this password.", who=tokens.who),
                       password=True)
        _unlocked.pop(tokens.key, None)
        return _ok(_m("garmin_sync.password.removed", "{who}'s Garmin login has no password any more.",
                      who=tokens.who), password=False)
    finally:
        _busy.release()


def account_mismatch(g: Any, recorded: Optional[str]) -> Optional[Dict[str, str]]:
    """D-W248: {recorded, current} when the logged-in Garmin account isn't the one the plan was sent to, else None
    (nothing recorded yet, or the client doesn't say its display name)."""
    current = getattr(g, "display_name", None)
    if recorded and current and current != recorded:
        return {"recorded": recorded, "current": current}
    return None


def check_account(g: Any, recorded: Optional[str], who: str = "this athlete") -> None:
    """D-W248: before any Garmin change, the logged-in account must be the one the plan was sent to (409)."""
    bad = account_mismatch(g, recorded)
    if bad:
        msg = _m("garmin_sync.account_mismatch",
                 "This plan was sent to Garmin account {recorded}; {who}'s login is {current}. Log in "
                 "again with the right account. Nothing was sent to Garmin.",
                 recorded=bad["recorded"], who=who, current=bad["current"])
        raise OpsError(409, msg, [issue("error", "request", None, None, msg)], {"garmin": "account_mismatch", **bad})


# ----------------------------------------------------------------------------- Garmin's own estimates (WP6b)
PREDICTION_KEYS = {"5k": "time5K", "10k": "time10K", "hm": "timeHalfMarathon", "m": "timeMarathon"}


def _day(v: Any) -> Optional[str]:
    return str(v)[:10] if v else None


def _first(x: Any) -> Dict[str, Any]:
    if isinstance(x, list):
        return x[0] if x and isinstance(x[0], dict) else {}
    return x if isinstance(x, dict) else {}


def lt_speed_to_sec_per_km(speed: Optional[float]) -> Optional[float]:
    """Garmin's lactate-threshold speed to seconds per km. Garmin answers it in tens of m/s (0.38 = 3.8 m/s) in the
    payloads seen so far; a value of 2 or more is taken as m/s. Confirmed on a real account (D-W167)."""
    if not speed or speed <= 0:
        return None
    mps = speed * 10.0 if speed < 2 else float(speed)
    return 1000.0 / mps


def read_estimates(today: dt.date, tokens: Optional[GL.Tokens]) -> Dict[str, Any]:
    """WP6b (D-W167): Garmin's current running estimates, read only: lactate threshold (pace and HR), race predictions
    (seconds) and VO2max, each with Garmin's date. One Garmin operation at a time; a part Garmin can't answer is left
    empty and named in ``notes``; login and 429 errors stop the read. Nothing is written anywhere."""
    _need(tokens)
    if not _busy.acquire(blocking=False):
        raise error("busy", MSG_BUSY_OTHER)
    out: Dict[str, Any] = {"read_on": today.isoformat(), "lt_sec_per_km": None, "lt_speed_raw": None, "lt_hr": None,
                           "lt_date": None, "predictions": {}, "predictions_date": None, "vo2max": None,
                           "vo2max_date": None, "notes": [], "notes_codes": []}
    try:
        _say(_m("garmin_sync.step.estimates", "Reading Garmin's estimates…"))
        g = client(tokens)

        def call(what: str, fn: Callable[[], Any]) -> Any:
            try:
                with _quiet():
                    return fn()
            except Exception as e:
                if _kind(e) != "error":
                    raise _garmin_error(e, _m("garmin_sync.doing.reading", "reading {what}", what=what)) from None
                note = _m("garmin_sync.estimates.no_answer", "Garmin didn't answer {what}: {why}", what=what,
                          why=_short(e))
                out["notes"].append(note)
                out["notes_codes"].append(note.payload())
                return None
            finally:
                _pause()

        lt = call(_m("garmin_sync.estimate.lt", "the lactate threshold"), lambda: g.get_lactate_threshold(latest=True))
        sh = (lt or {}).get("speed_and_heart_rate") or {}
        out["lt_speed_raw"] = sh.get("speed")
        out["lt_sec_per_km"] = lt_speed_to_sec_per_km(sh.get("speed"))
        out["lt_hr"] = sh.get("heartRate") or sh.get("hearRate")
        out["lt_date"] = _day(sh.get("calendarDate"))
        rp = _first(call(_m("garmin_sync.estimate.predictions", "the race predictions"), g.get_race_predictions))
        out["predictions"] = {k: rp[v] for k, v in PREDICTION_KEYS.items() if rp.get(v)}
        out["predictions_date"] = _day(rp.get("calendarDate"))
        mm = _first(call(_m("garmin_sync.estimate.vo2max", "the VO2max"), lambda: g.get_max_metrics(today.isoformat())))
        gen = mm.get("generic") or {}
        if not (gen.get("vo2MaxPreciseValue") or gen.get("vo2MaxValue")):
            ts = call(_m("garmin_sync.estimate.training_status", "the training status"),
                      lambda: g.get_training_status(today.isoformat())) or {}
            gen = ((ts.get("mostRecentVO2Max") or {}).get("generic")) or {}
        out["vo2max"] = gen.get("vo2MaxPreciseValue") or gen.get("vo2MaxValue")
        out["vo2max_date"] = _day(gen.get("calendarDate"))
        return out
    finally:
        _progress.clear()
        _progress["active"] = False
        _busy.release()


def read_profile_value(sport: Any, today: dt.date, tokens: Optional[GL.Tokens]) -> Dict[str, Any]:
    """One value of the profile as Garmin has it (``SportModule.garmin_value_call``;
    planned-vs-done.md#ftp-from-garmin): one read-only request, on a click. ``read_on`` is the day it was read: Garmin
    doesn't say from when it is. Nothing is written anywhere; the errors are ``read_estimates``' own."""
    method, args, what = sport.garmin_value_call()
    _need(tokens)
    if not _busy.acquire(blocking=False):
        raise error("busy", MSG_BUSY_OTHER)
    try:
        _say(_m("garmin_sync.step.profile_value", "Reading {what} from Garmin…", what=what))
        g = client(tokens)
        try:
            with _quiet():
                answer = getattr(g, method)(*args)
        except Exception as e:
            raise _garmin_error(e, _m("garmin_sync.doing.reading", "reading {what}", what=what)) from None
        got = sport.read_garmin_value(answer)
        return {"sport": sport.key, "read_on": today.isoformat(), **got, **messages.field("message", got["message"])}
    finally:
        _progress.clear()
        _progress["active"] = False
        _busy.release()


@contextlib.contextmanager
def _no_garmintokens():
    """python-garminconnect's ``login()`` without a token argument reads ``GARMINTOKENS`` and then writes there; the
    app never lets it (architecture.md#athletes-and-logins). Runs under ``_busy``, so no other Garmin call sees the
    variable missing."""
    saved = os.environ.pop("GARMINTOKENS", None)
    try:
        yield
    finally:
        if saved is not None:
            os.environ["GARMINTOKENS"] = saved


def _fail(message: str, **kw: Any) -> Dict[str, Any]:
    out = {"ok": False, "needs_mfa": False, "rate_limited": False, "message": message}
    out.update(kw)
    out.update(messages.payload(message))                  # QoL-17: the message's code and params
    return out


def login(tokens: Optional[GL.Tokens], email: str, password: str, mfa_code: Optional[str] = None,
          new_password: Optional[str] = None) -> Dict[str, Any]:
    """The rare re-login, into the open athlete's token folder (architecture.md#athletes-and-logins). The Garmin
    password goes straight to the library and is never logged, stored or returned. MFA: without a code, a login that
    needs one is kept waiting in memory (``needs_mfa``) with its token folder; the code then finishes that same login
    (``resume_login``), so the password isn't sent twice, and a code for another athlete's waiting login is refused.
    HTTP 429: say so, never retry. ``new_password``: the athlete's optional password for this login (the encrypted file
    is locked with it)."""
    tokens = _need(tokens)
    if tokens.encrypted:
        try:
            GL.check_folder(tokens.folder, tokens.data_folders)
        except GL.FolderRefused as e:
            why = messages.text_of(e)
            raise OpsError(422, why, [issue("error", "request", None, None, why)], {"garmin": "folder_refused"}) \
                from None
        if not new_password and not GL.store_available():
            msg = _m("garmin_sync.login.no_store",
                     "This PC has no password store, so {who}'s Garmin login needs a password of its own: "
                     "choose one in the login dialog.", who=tokens.who)
            raise OpsError(422, msg, [issue("error", "request", None, "new_password", msg)], {"garmin": "no_store"})
    if not _busy.acquire(blocking=False):
        raise error("busy", MSG_BUSY_OTHER)
    try:
        gc = _gc()
        key = (email or "").strip().lower()
        with _quiet(), _no_garmintokens():
            try:
                g = None
                pend = _pending_mfa.get(key)
                if mfa_code and pend is not None and pend.get("folder") != tokens.key:
                    _pending_mfa.clear()                   # the MFA trap: never into another athlete's folder
                    return _fail(_m("garmin_sync.login.code_other_athlete",
                                    "This code belongs to a login started for another athlete: log in again."))
                if mfa_code and pend is not None and time.monotonic() - pend["at"] < 15 * 60:
                    g = pend["client"]
                    g.resume_login({}, mfa_code.strip())
                else:
                    _pending_mfa.clear()
                    g = gc.Garmin(email=email.strip(), password=password, return_on_mfa=True)
                    res = g.login()
                    if isinstance(res, tuple) and res and res[0] == "needs_mfa":
                        if not mfa_code:
                            _pending_mfa[key] = {"client": g, "at": time.monotonic(), "folder": tokens.key}
                            return _fail(_m("garmin_sync.login.needs_code",
                                            "Garmin sent a code (email or app): enter it and log in again."),
                                         needs_mfa=True)
                        g.resume_login({}, mfa_code.strip())
                    else:
                        # With return_on_mfa the library returns before loading the profile when no code was needed:
                        # load it here, or the display name stays unknown and the account guard (D-W248) is off
                        # (fix pack 2 R1). resume_login loads it itself.
                        g._load_profile_and_settings()
                _pending_mfa.clear()
                if not tokens.encrypted:                  # a plain development folder: the library writes it
                    dump = getattr(getattr(g, "client", None), "dump", None)
                    if callable(dump):
                        Path(tokens.folder).mkdir(parents=True, exist_ok=True)
                        dump(str(tokens.folder))
            except Exception as e:
                kind = _kind(e)
                if kind == "rate_limited":
                    _pending_mfa.clear()
                    return _fail(MSG_RATE_LIMITED, rate_limited=True)
                if kind == "login_required":
                    msg = (_m("garmin_sync.login.code_refused", "The code wasn't accepted: check it and log in again.")
                           if mfa_code and key in _pending_mfa else
                           _m("garmin_sync.login.refused",
                              "Garmin refused the email, the password or the code. Check them and try again."))
                    return _fail(msg, needs_mfa=key in _pending_mfa)
                if G.unreachable(e):
                    return _fail(MSG_OFFLINE)
                return _fail(_m("garmin_sync.login.failed", "Couldn't log in to Garmin: {why}",
                                why=_short(G.reason(e))))
        _clients.clear()
        if tokens.encrypted:
            return _save_login(g, tokens, new_password)
        try:
            client(tokens)                                # check: the saved tokens work (no password involved)
        except OpsError as e:
            return _fail(e.message, rate_limited=e.detail.get("garmin") == "rate_limited")
        return _ok(_m("garmin_sync.login.tokens_saved", "Logged in. Tokens saved."), needs_mfa=False,
                   rate_limited=False)
    finally:
        _busy.release()


def _save_login(g: Any, tokens: GL.Tokens, new_password: Optional[str]) -> Dict[str, Any]:
    """A credential login completed: encrypt and save it (architecture.md#athletes-and-logins), check it opens again,
    keep the client for this run."""
    dumps = getattr(getattr(g, "client", None), "dumps", None)
    if not callable(dumps):
        return _fail(_m("garmin_sync.login.nothing_to_save",
                        "Logged in, but the Garmin library gave no login to save: nothing was saved."))
    try:
        text = dumps()
        GL.write_text(tokens, text, password=new_password or None, data_folders=tokens.data_folders)
        GL.read_text(tokens, new_password or None)            # check: the saved login opens (no Garmin call)
    except GL.LoginError as e:
        return _fail(messages.text_of(e))
    except GL.FolderRefused as e:
        return _fail(messages.text_of(e))
    _tries.pop(tokens.key, None)
    if new_password:
        _unlocked[tokens.key] = new_password
    else:
        _unlocked.pop(tokens.key, None)
    hook_persist(g, tokens)
    _save_account(g, tokens)
    _clients[tokens.key] = g
    return _ok(_m("garmin_sync.login.saved", "Logged in. {who}'s Garmin login is saved, encrypted, on this PC only.",
                  who=tokens.who), needs_mfa=False, rate_limited=False)


# ============================================================================= the local side (no Garmin)
@dataclass
class Local:
    """What the workspace wants on Garmin for a range (``plan.build`` of plan.py, from the sessions)."""
    start: dt.date
    end: Optional[dt.date]
    name: str
    prefix: str
    tag: str
    workouts: Dict[str, Tuple[Dict[str, Any], str]]          # name -> (payload, version), live sessions
    days: Dict[str, Any]                                      # entry id -> engine day (live sessions)
    sched: List[Tuple[dt.date, str, str]]                     # (date, name, entry id) in range, by date
    referenced: Set[str]                                      # every session's name, frozen ones included
    first: dt.date
    last: dt.date                                             # the last session's date (or start)
    linked: Dict[str, Counter] = field(default_factory=dict)          # name -> linked workout ids (live sessions)
    linked_frozen: Dict[str, Counter] = field(default_factory=dict)   # name -> linked workout ids (frozen sessions)
    entries: Dict[str, M.CalendarEntry] = field(default_factory=dict)
    # QoL-16 (D-W285): a name whose live sessions get two payloads across a pace change has one key per version. The
    # first version keeps the name as its key, the others are "name\x00version" (``label`` gives their Garmin name).
    # ``workouts``, ``days``, ``sched`` and ``linked`` are keyed by these keys; without a pace change, key == name.
    label: Dict[str, str] = field(default_factory=dict)              # key -> Garmin name (only the keys != name)
    keys: Dict[str, List[str]] = field(default_factory=dict)         # Garmin name -> its keys, in date order
    # WP17: live sessions that are left out (``SportModule.garmin_blocker``, ``stops_the_rest``): the rows of the ones in
    # range, and their names and links, so that what Garmin has for one of them is left alone
    left_out: List[Dict[str, Any]] = field(default_factory=list)
    left_names: Set[str] = field(default_factory=set)
    left_workouts: Set[int] = field(default_factory=set)
    left_items: Set[int] = field(default_factory=set)
    words: Dict[str, Dict[str, Any]] = field(default_factory=dict)   # entry id -> what its link keeps beside the steps
    # WP17: how many live sessions in range stay in the app (``freeze.plan_only``). For the rest they are as good as
    # deleted: what Garmin still has for one of them goes
    plan_only: int = 0
    # WP17 M8: a multisport session is one row of ``sched`` and one day of ``days`` (``multisport_garmin.Joined``), under the
    # id of the first leg sent: that id -> the ids of the legs sent. One that stays in the app is counted on its own
    legs: Dict[str, List[str]] = field(default_factory=dict)
    multi_plan_only: int = 0
    held: Dict[Any, Set[str]] = field(default_factory=dict)           # ``multisport_garmin.holders``
    left_links: Dict[str, List[M.GarminLink]] = field(default_factory=dict)   # a row of ``left_out`` -> what stays there
    theirs: Set[int] = field(default_factory=set)             # the workouts of another athlete with this Garmin account

    def still_linked(self, outside: bool = False) -> Set[int]:
        """The workouts the live sessions are linked to: one that changed since its push has its old version there until a
        push replaces it. ``outside``: of the sessions this push doesn't reach."""
        return {e.garmin.workout_id for e in self.entries.values() if e.garmin and not e.frozen
                and not (outside and self.in_range(dt.date.fromisoformat(e.date)))}

    def workouts_there(self, g: Any) -> Dict[str, List[int]]:
        """Garmin's plan workouts (name -> ids), without another athlete's (``garmin_shared``)."""
        found = G.garmin_plan_workouts(g, self.prefix)
        if not self.theirs:
            return found
        out = {n: [i for i in ids if i not in self.theirs] for n, ids in found.items()}
        return {n: ids for n, ids in out.items() if ids}

    def items_there(self, g: Any, first: dt.date, last: dt.date, plan_ids: Set[int]) -> List[Dict[str, Any]]:
        """Garmin's calendar items of the plan, without another athlete's."""
        return [it for it in G.garmin_calendar(g, first, last, plan_ids, self.prefix) if it["workoutId"] not in self.theirs]

    def in_range(self, date: dt.date) -> bool:
        return date >= self.start and (self.end is None or date <= self.end)

    def leave_out(self, e: M.CalendarEntry, name: str, reason: str, whole: Optional[MG.Whole] = None) -> None:
        """``e`` isn't part of this push (``whole``: nor are the other legs of its multisport session)."""
        date = dt.date.fromisoformat(e.date)
        self.left_names.add(name)
        self.left_links[e.id] = MG.links_kept(whole.legs if whole else [e], self.held)
        for g in self.left_links[e.id]:
            if g.sent_name:
                self.left_names.add(g.sent_name)
            self.left_workouts.add(g.workout_id)
            if g.calendar_item_id is not None:
                self.left_items.add(g.calendar_item_id)
        self.first, self.last = min(self.first, date), max(self.last, date)
        if self.in_range(date):
            self.left_out.append(left_out_row(e.date, name, e.id, reason, whole.ids if whole else None))

    def left_alone(self, name: Optional[str]) -> bool:
        """A name only sessions that are left out have."""
        return name in self.left_names and name not in self.keys

    def without_left_out(self, existing: Dict[str, List[int]]) -> Dict[str, List[int]]:
        """Garmin's plan workouts (name -> ids) less those of sessions that are left out: neither changed nor deleted. One
        that a session of this push is linked to as well stays in: that session needs it."""
        if not self.left_names:
            return existing
        alone = self._alone()
        out = {n: [i for i in ids if i not in alone] for n, ids in existing.items() if not self.left_alone(n)}
        return {n: ids for n, ids in out.items() if ids}

    def _alone(self) -> Set[int]:
        """The workouts only sessions that are left out are linked to."""
        return self.left_workouts - {i for c in self.linked.values() for i in c}

    def not_left_out(self, items: List[Dict[str, Any]], shared: Set[int]) -> List[Dict[str, Any]]:
        """Garmin's calendar items less those of sessions that are left out. ``shared``: their workouts that a session of
        this push uses too (``_plan_push``)."""
        if not self.left_names:
            return items
        alone = self._alone() - shared
        own = {d.link.calendar_item_id for d in self.days.values() if d.link}     # whatever its name
        return [it for it in items if it["id"] not in self.left_items and it["workoutId"] not in alone
                and (it["id"] in own or not self.left_alone(it.get("title")))]

    def left_out_rows(self, items: List[Dict[str, Any]], sent: Dict[int, str]) -> List[Dict[str, Any]]:
        """The rows of the sessions left out, by date. One that Garmin's calendar (``items``) still has as it was pushed
        says so: this push leaves it there. Not when it shares its Garmin workout with a session that changed since
        (``sent``: Garmin's workouts after this push -> version)."""
        out = []
        for r in sorted(self.left_out, key=lambda r: (r["date"], r["entry"])):
            for g in self.left_links.get(r["entry"], []):
                it = next((it for it in items if it["id"] == g.calendar_item_id or (
                    it["workoutId"] == g.workout_id and it["date"].isoformat() == r["date"])), None)
                if it is not None and sent.get(it["workoutId"], g.sent_version) == g.sent_version:
                    r = left_out_row(r["date"], r["name"], r["entry"], stays(r["message"], it.get("title") or r["name"],
                                                                             it["date"].isoformat()), r.get("legs"))
                    break
            out.append(r)
        return out

    def gname(self, key: str) -> str:
        """The Garmin workout name of a key."""
        return self.label.get(key, key)

    def versions_of(self, name: str) -> Optional[List[str]]:
        """The keys of a name that holds two versions or more (a pace change, D-W285); None otherwise."""
        ks = self.keys.get(name)
        return ks if ks and len(ks) > 1 else None

    def fingerprint(self, action: str, folder: Any, today: dt.date, opts: Dict[str, Any]) -> str:
        data = {"action": action, "folder": str(folder), "today": today.isoformat(), "opts": opts,
                "start": self.start.isoformat(), "end": self.end.isoformat() if self.end else None,
                "prefix": self.prefix, "tag": self.tag,
                "sched": [[d.isoformat(), n, i] for d, n, i in self.sched],
                "versions": {n: v for n, (_p, v) in sorted(self.workouts.items())},
                "referenced": sorted(self.referenced), "first": self.first.isoformat(),
                "linked": {n: sorted(c.items()) for n, c in sorted(self.linked.items())},
                "linked_frozen": {n: sorted(c.items()) for n, c in sorted(self.linked_frozen.items())},
                "links": sorted([i, _link_key(e.garmin)] for i, e in self.entries.items() if e.garmin)}
        if self.left_out:
            data["left_out"] = [[r["date"], r["name"], r["entry"]] for r in self.left_out]
        if self.legs:
            data["legs"] = sorted(self.legs.items())
        return hashlib.sha1(json.dumps(data, sort_keys=True, default=str).encode("utf-8")).hexdigest()


def _link_key(g: Optional[M.GarminLink]) -> Any:
    if g is None:
        return None
    return [g.workout_id, g.calendar_item_id, g.sent_version, g.pushed_snapshot.date if g.pushed_snapshot else None]


def build_local(ws: M.Workspace, start: dt.date, end: Optional[dt.date], known: Any = None) -> Local:
    """Every session rendered as for the exports (frozen ones from their snapshot); 422 when a live one can't be built
    or two live sessions of one pace period give two different workouts one name (plan.py's message). Across a pace
    change (QoL-16, D-W285) a name may hold two versions: each gets its own key (``Local.label``), so the push keeps
    one Garmin workout per version, both under that name, each scheduled on its own sessions. A session its sport can't
    send (``known``: Garmin's exercise list, ``SportModule.garmin_blocker``) is left out with the reason, and so are
    both problems above for a sport that never stops the others (``stops_the_rest``; which of two sessions of one name
    goes: ``engine.names_kept``). A multisport session is one workout, or is left out whole (``multisport_garmin``). One
    that stays in the app (``freeze.plan_only``) is only counted, never an error."""
    unbuilt: List[Tuple[M.CalendarEntry, str]] = []
    engine = Engine(ws)
    try:
        rendered = rendered_days(ws, engine, left_out=unbuilt)
    except ExportError as e:
        raise OpsError(422, _m("garmin_sync.cant_build",
                               "Some sessions can't be built, so nothing can be sent to Garmin: fix them first."),
                       [issue("error", "calendar", None, None, p) for p in e.problems]) from None
    s = ws.settings
    loc = Local(start=start, end=end, name=s.workspace_name, prefix=s.garmin_prefix, tag=s.garmin_tag, workouts={},
                days={}, sched=[], referenced=set(), first=start, last=start, held=MG.holders(ws.calendar))
    problems = []
    for e in ws.calendar:
        if not e.frozen and plan_only(e, engine.workouts):
            date = dt.date.fromisoformat(e.date)
            loc.plan_only += loc.in_range(date) and e.multi is None
            loc.last = max(loc.last, date)                   # Garmin's calendar is looked at that far too
    for e, reason in unbuilt:
        loc.entries[e.id] = e
        if e.multi is not None or plan_only(e, engine.workouts):
            continue
        loc.leave_out(e, session_name(ws, e), reason)
        loc.referenced |= loc.left_names
    loc.entries.update((r[0].entry.id, r[0].entry) for r in rendered)
    whole: Dict[str, MG.Whole] = {}                          # the stand-in of a multisport session that goes -> the session
    joined: List[Any] = []
    for w in MG.wholes(ws, {r[0].entry.id: r[:3] for r in rendered}, {e.id: why for e, why in unbuilt},
                       lambda e: plan_only(e, engine.workouts), lambda d: d.sport.garmin_blocker(d, known)):
        if all(e.frozen for e in w.legs):
            continue
        if w.stays:
            loc.multi_plan_only += loc.in_range(dt.date.fromisoformat(w.legs[0].date))
        elif w.why:
            loc.leave_out(w.legs[0], w.name, w.why, w)
            loc.referenced |= loc.left_names
        else:
            whole[w.sent[0]] = w
            joined.append((w.day, w.payload, w.version, False))
    rendered = sorted([r for r in rendered if r[3] or r[0].entry.multi is None] + joined,
                      key=lambda r: session_key(r[0].entry))
    days = [r for r in by_name_right(rendered) if not plan_only(r[0].entry, engine.workouts)]
    blocked = {d.entry.id: d.sport.garmin_blocker(d, known) for d, _p, _v, frozen in days if not frozen}
    period_version = names_kept((d, version) for d, _p, version, frozen in days     # (name, pace period) -> version
                                if not frozen and not blocked[d.entry.id])
    key_of: Dict[Tuple[str, str], str] = {}                  # (name, version) -> key
    for d, payload, version, frozen in days:
        e = d.entry
        # its workout on Garmin has another name: the whole's, or the one it was sent under (corrected after Unfreeze)
        renamed = bool(frozen and e.garmin and (e.garmin.multi_hash or e.corrected))
        sent_name = (e.garmin.sent_name if renamed else None) or d.name
        loc.referenced.add(sent_name)
        if blocked.get(e.id):                   # left out with its reason; the rest of the push goes on
            loc.leave_out(e, d.name, blocked[e.id])
            continue
        loc.first = min(loc.first, d.date)
        loc.last = max(loc.last, d.date)
        if frozen:
            if e.garmin and e.garmin.workout_id:
                loc.linked_frozen.setdefault(sent_name, Counter())[e.garmin.workout_id] += 1
            continue
        if period_version[(d.name, d.period)] != version:
            if not d.sport.stops_the_rest():
                w = whole.get(e.id)
                loc.leave_out(e if w is None else w.legs[0], d.name,
                              same_name(d.name, w is not None), w)
                continue
            problems.append(_m("garmin_sync.same_name",
                               "{date}: Two different workouts are both named '{name}'. Make the name patterns unique.",
                               date=str(d.date), name=d.name))
            continue
        key = key_of.get((d.name, version))
        if key is None:
            key = d.name if d.name not in loc.workouts else f"{d.name}\x00{version}"
            key_of[(d.name, version)] = key
            loc.keys.setdefault(d.name, []).append(key)
            if key != d.name:
                loc.label[key] = d.name
        loc.workouts[key] = (payload, version)
        loc.days[e.id] = d
        g = d.link
        if isinstance(d, MG.Joined):
            loc.legs[e.id] = whole[e.id].sent
            loc.words.update((x.entry.id, pushed_words(engine, x)) for x, _p, _v in d.parts)
        else:
            loc.words[e.id] = pushed_words(engine, d)
            if g and g.multi_hash:                    # a leg that left its multisport session has no workout of its own
                g = None
        if g and g.workout_id:
            loc.linked.setdefault(key, Counter())[g.workout_id] += 1
        if loc.in_range(d.date):
            loc.sched.append((d.date, key, e.id))
    if problems:
        raise OpsError(422, problems[0], [issue("error", "calendar", None, None, p) for p in problems])
    loc.sched.sort(key=lambda x: x[0])
    return loc


session_name = MG.session_name


def same_name(name: str, multi: bool = False) -> str:
    if multi:
        return _m("multisport.same_name", "Another session of this push is named '{name}' and isn't the same workout: give "
                  "this multisport session another name", name=name)
    return _m("garmin_sync.left_out.same_name", "Another session of this push is named '{name}' and isn't the same "
              "workout: save one of the two days as a new workout", name=name)


def stays(why: str, name: str, date: str) -> str:
    """Why a session is left out, and that what Garmin has of it isn't touched."""
    return _m("garmin_sync.left_out.stays", "{why}. Until then, '{name}' as it was sent before stays on Garmin on {date}",
              why=why, name=name, date=date)


def left_out_row(date: str, name: str, entry: str, reason: str, legs: Optional[List[str]] = None) -> Dict[str, Any]:
    """A session a push leaves out, as the dry run and ``pending`` list it (``legs``: of a multisport session, one row)."""
    return {"date": date, "name": name, "entry": entry, "message": reason, **messages.payload(reason),
            **({"legs": legs} if legs else {})}


def pending(ws: M.Workspace, today: dt.date, known: Any = None) -> Dict[str, Any]:
    """QoL-4 without calling Garmin: live sessions from today on that aren't on Garmin as they are now (no link, another
    version, another date or name than pushed); also the first and last dates that are. A session a push would leave out
    (``build_local``) isn't counted: ``left_out`` (only when there is one) lists those with the reason. One that stays in
    the app (``freeze.plan_only``) counts only while Garmin still has what was sent for it. A multisport session counts once."""
    engine = Engine(ws)
    count, first_ok, last_ok = 0, None, None
    left: List[Tuple[M.CalendarEntry, str, str, Optional[MG.Whole]]] = []        # session, name, why, its whole
    built: List[Tuple[Any, str]] = []
    legs: Dict[str, Any] = {}                                # the legs of multisport sessions: built, or why not
    failed: Dict[str, str] = {}
    held = MG.holders(ws.calendar)
    for e in sorted(ws.calendar, key=session_key):
        if e.frozen or e.date < today.isoformat():
            continue
        g = e.garmin
        if e.multi is None and plan_only(e, engine.workouts):
            count += bool(g and g.workout_id)
            continue
        try:
            day = engine.resolve_day(e)
            payload, version, _s = engine.payload(day)
        except EngineError as err:
            if e.multi is not None:
                failed[e.id] = messages.text_of(err)
            elif stops_the_rest(e):
                count += 1
            else:
                left.append((e, session_name(ws, e), messages.text_of(err), None))
            continue
        if e.multi is not None:
            legs[e.id] = (day, payload, version)
            continue
        blocker = day.sport.garmin_blocker(day, known)
        if blocker:
            left.append((e, day.name, blocker, None))
        else:
            built.append((day, version))
    whole: Dict[str, MG.Whole] = {}
    for w in MG.wholes(ws, legs, failed, lambda e: plan_only(e, engine.workouts),
                       lambda d: d.sport.garmin_blocker(d, known)) if legs or failed else ():
        if w.stays:
            count += any(e.garmin and e.garmin.workout_id for e in w.legs)
        elif w.stops:
            count += 1
        elif w.why:
            left.append((w.legs[0], w.name, w.why, w))
        else:
            whole[w.sent[0]] = w
            built.append((w.day, w.version))
    built.sort(key=lambda x: session_key(x[0].entry))
    names = names_kept(built)                                # as build_local
    sent: Dict[int, str] = {}                                # Garmin's workouts after a push -> version
    for day, version in built:
        e, g, w = day.entry, day.link, whole.get(day.entry.id)
        if names[(day.name, day.period)] != version and not day.sport.stops_the_rest():
            left.append((w.legs[0] if w else e, day.name, same_name(day.name, w is not None), w))
            continue
        if g and g.workout_id and g.sent_name == day.name:
            sent[g.workout_id] = version
        if MG.up_to_date(day, version, w):
            first_ok = e.date if first_ok is None or e.date < first_ok else first_ok
            last_ok = e.date if last_ok is None or e.date > last_ok else last_ok
        else:
            count += 1
    out: Dict[str, Any] = {"pending_changes": count, "next_on_garmin": first_ok, "on_garmin_until": last_ok}
    if left:
        rows = []
        for e, name, why, w in sorted(left, key=lambda x: (x[0].date, x[0].id)):
            for g in MG.links_kept(w.legs if w else [e], held):
                snap = g.pushed_snapshot
                if snap and snap.date and snap.date >= today.isoformat() and sent.get(g.workout_id, g.sent_version) == g.sent_version:
                    why = stays(why, g.sent_name or name, snap.date)     # Local.left_out_rows, from what the last push kept
                    break
            rows.append(left_out_row(e.date, name, e.id, why, w.ids if w else None))
        out["left_out"] = rows
    return out


def backup_on(s: M.Settings) -> bool:
    """D-W148: "Back up Garmin first" (omitted in the file = on)."""
    return s.garmin_backup_first is not False


def cleanup_on(s: M.Settings) -> bool:
    """D-W149: "Clean up past workouts" (omitted in the file = off)."""
    return bool(s.garmin_cleanup)


def grace_days(s: M.Settings) -> int:
    v = s.garmin_cleanup_grace_days
    return DEFAULT_GRACE_DAYS if v is None else int(v)


def _opts(ws: M.Workspace, action: str, future_only: bool) -> Dict[str, Any]:
    """What the dry run depends on besides the sessions: the range option and, for a push, the cleanup settings."""
    opts: Dict[str, Any] = {"future_only": bool(future_only)}
    if action == "push" and cleanup_on(ws.settings):
        opts["cleanup_grace_days"] = grace_days(ws.settings)
    return opts


def backup_marker(folder: Optional[Path]) -> Optional[Path]:
    return Path(folder) / BACKUP_DIR / BACKUP_MARKER if folder else None


def backup_needed(folder: Optional[Path]) -> bool:
    m = backup_marker(folder)
    return m is not None and not m.is_file()


def status(ws: M.Workspace, today: dt.date, folder: Optional[Path], tokens: Optional[GL.Tokens],
           known: Any = None) -> Dict[str, Any]:
    """No Garmin call: the workspace, the token file's header and the local ``account.json``
    (architecture.md#athletes-and-logins)."""
    gs = ws.garmin_sync
    state = login_state(tokens)
    out = {"tokens_present": state in ("saved", "locked"), "login": state,
           "account": GL.read_account(tokens) if state != "off" else None,
           "password": bool(tokens is not None and tokens.encrypted and GL.file_mode(tokens) == "password"),
           "password_store": GL.store_available() if tokens is not None and tokens.encrypted else True,
           "recorded_account": gs.account, "last_push": gs.last_push, "last_pull": gs.last_pull,
           "prefix": ws.settings.garmin_prefix, "backup_first": backup_needed(folder)}
    out.update(pending(ws, today, known))
    from alex import activities_read                       # QoL-18 B2: what the start prompt needs (no Garmin call)
    out.update(activities_read.status_fields(ws, today, folder, state in ("saved", "locked")))
    return out


def _backup_key(p: Path) -> Tuple[Any, ...]:
    """A backup file's place in time: the time in its name, the same-second number as a number (D-W226); a name
    outside the pattern by its modification time."""
    from alex import garmin_tools
    info = garmin_tools.backup_name_info(p.name)
    if info is not None:
        return info[0]
    try:
        return (dt.datetime.fromtimestamp(p.stat().st_mtime).strftime("%Y%m%d%H%M%S"), 0)
    except OSError:
        return ("", 0)


def _backup_kind(p: Path) -> str:
    """full / delete / selected / alex by the file's name (D-W226); a name without a kind (older files) is full."""
    from alex import garmin_tools
    info = garmin_tools.backup_name_info(p.name)
    return info[1] if info is not None else "full"


def _backup_data(p: Path) -> Dict[str, Any]:
    """A backup file's content ({} when unreadable)."""
    try:
        data = json.loads(p.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def _backup_meta(p: Path) -> Dict[str, Any]:
    """The ``meta`` of a backup file ({} when unreadable or absent: an older or a test file)."""
    meta = _backup_data(p).get("meta")
    return meta if isinstance(meta, dict) else {}


def _is_full_backup(p: Path) -> bool:
    """A backup of everything (scope all): by its name, and for a name without a kind (taken before D-W226) by its
    ``meta.scope``."""
    if _backup_kind(p) != "full":
        return False
    return (_backup_meta(p).get("scope") or "all") == "all"


def todays_backup(folder: Optional[Path], today: dt.date, ids: Iterable[int] = ()) -> Optional[Path]:
    """The newest FULL backup file in garmin-backups dated ``today`` (``garmin-backup-YYYYMMDD-HHMMSS[-N].json``,
    scope all), if any: a before-delete, selected or ALEX-only backup never stands for the day's backup (D-W148,
    D-W226), nor one most of whose reads failed, nor one that has a workout of ``ids`` without its content."""
    from alex import garmin_tools
    if not folder:
        return None

    def counts(p: Path) -> bool:
        data = _backup_data(p)
        return garmin_tools.is_good(data) and not set(ids) & set(garmin_tools.unread(data))
    found = [p for p in (Path(folder) / BACKUP_DIR).glob(f"garmin-backup-{today:%Y%m%d}-*.json")
             if p.is_file() and _is_full_backup(p) and counts(p)]
    return max(found, key=_backup_key) if found else None


def _first_backup_failed(folder: Path) -> bool:
    """The first-change backup the marker names is there, but most of its reads failed: it has to be taken again."""
    from alex import garmin_tools
    name = _marker_backup(folder)
    return bool(name) and not garmin_tools.is_good(_backup_data(Path(folder) / BACKUP_DIR / Path(name).name))


def backup_plan(ws: M.Workspace, folder: Optional[Path], today: dt.date, changes: bool,
                ids: Iterable[int] = ()) -> Tuple[bool, Optional[str], Optional[str]]:
    """D-W148: (take a backup?, why, today's file when it is skipped). The first change from a data folder is always
    backed up; after that "Back up Garmin first" decides, at most once per calendar day, unless today's lacks the content
    of a workout this action updates or deletes (``ids``). Nothing to change: none."""
    if not changes or not folder:
        return False, None, None
    if backup_needed(folder) or _first_backup_failed(folder):
        return True, "first", None
    if not backup_on(ws.settings):
        return False, "off", None
    have = todays_backup(folder, today, ids)
    if have is not None:
        return False, "already_today", have.name
    return True, "daily", None


# ============================================================================= dry run
@dataclass
class DryRun:
    id: str
    action: str
    created: float
    fingerprint: str
    opts: Dict[str, Any]
    start: dt.date
    end: Optional[dt.date]
    rows: List[Dict[str, Any]]
    counts: Dict[str, int]
    lines: List[str]
    backup_first: bool
    backup_reason: Optional[str] = None                                    # first | daily | already_today | off
    backup_existing: Optional[str] = None                                  # already_today: that file's name
    updates: List[Tuple[str, int]] = field(default_factory=list)
    uploads: List[Tuple[str, bool]] = field(default_factory=list)          # (name, is a D-W11 fork)
    unschedules: List[Dict[str, Any]] = field(default_factory=list)        # calendar items (+ "fork": name)
    schedules: List[Tuple[dt.date, str]] = field(default_factory=list)
    deletes: List[Tuple[str, int]] = field(default_factory=list)
    cleanup_ids: Set[int] = field(default_factory=set)                     # deletes that are past-workout cleanup
    chosen: Dict[str, int] = field(default_factory=dict)                   # name -> workout id (not forked)
    keep_items: Dict[Tuple[dt.date, str], List[int]] = field(default_factory=dict)
    to_link: int = 0
    backup_from: Optional[dt.date] = None                                  # cleanup: the backup's calendar reaches back here
    account_mismatch: Optional[Dict[str, str]] = None                      # D-W248: {recorded, current}
    shared_with: List[Dict[str, Any]] = field(default_factory=list)        # other athletes with this Garmin account

    def public(self) -> Dict[str, Any]:
        return {"dry_run_id": self.id, "action": self.action, "rows": self.rows, "counts": self.counts,
                "backup_first": self.backup_first, "backup_reason": self.backup_reason,
                "backup_existing": self.backup_existing, "lines": self.lines,
                "from": self.start.isoformat(), "to": self.end.isoformat() if self.end else None,
                "nothing_to_do": not self.has_work(), "account_mismatch": self.account_mismatch,
                "shared_with": self.shared_with}

    def touched(self) -> Dict[int, str]:
        """The workouts whose content goes: updated or deleted (id -> name)."""
        return {wid: name.split("\x00")[0] for name, wid in self.updates + self.deletes}

    def changes_garmin(self) -> bool:
        return bool(self.updates or self.uploads or self.unschedules or self.schedules or self.deletes)

    def has_work(self) -> bool:
        return self.changes_garmin() or bool(self.to_link)


def _line(*parts: Any) -> str:
    return " ".join(str(p) for p in parts)


def _version_reader(g, tag: str) -> Any:
    """workout id -> the version in its description (one read each); ``multisport``: those read that are multisport ones."""
    cache: Dict[int, Optional[str]] = {}
    multisport: Set[int] = set()

    def version_of(wid: int) -> Optional[str]:
        if wid not in cache:
            detail = g.get_workout_by_id(wid) or {}
            desc = detail.get("description") or ""
            if MG.is_multisport(detail):
                multisport.add(wid)
            m = re.search(r"\[" + re.escape(tag) + r":([0-9a-f]{8})\]", desc)
            cache[wid] = m.group(1) if m else None
            _pause()
        return cache[wid]
    version_of.multisport = multisport
    return version_of


def _choose(name: str, ids: List[int], loc: Local, version_of: Optional[Callable[[int], Optional[str]]]) -> int:
    """D-W11: the Garmin workout a name stands for. The one the live sessions are linked to; else (duplicates) the one
    whose version tag is the wanted one; else the one the frozen sessions are linked to; else the first (plan.py)."""
    if len(ids) == 1:
        return ids[0]
    for counter in (loc.linked.get(name),):
        if counter:
            best = max(ids, key=lambda i: (counter.get(i, 0), -ids.index(i)))
            if counter.get(best):
                return best
    if version_of is not None and name in loc.workouts:
        wanted = loc.workouts[name][1]
        for i in ids:
            if version_of(i) == wanted:
                return i
    counter = loc.linked_frozen.get(name)
    if counter:
        best = max(ids, key=lambda i: (counter.get(i, 0), -ids.index(i)))
        if counter.get(best):
            return best
    return ids[0]


def _choose_versions(ids: List[int], keys: List[str], loc: Local,
                     version_of: Callable[[int], Optional[str]]) -> Dict[str, Optional[int]]:
    """QoL-16 (D-W285): the Garmin workouts the versions of one name stand for, each workout for one version at most.
    First a workout that already holds the version (the one the version's sessions are linked to among several); then
    the workout the version's sessions are linked to (it is updated to this version); a version left without one is
    uploaded as a new workout with the same name."""
    out: Dict[str, Optional[int]] = {k: None for k in keys}
    free = list(ids)

    def best(k: str, cands: List[int]) -> int:
        linked = loc.linked.get(k) or Counter()
        return max(cands, key=lambda i: (linked.get(i, 0), -cands.index(i)))
    for k in keys:
        cands = [i for i in free if version_of(i) == loc.workouts[k][1]]
        if cands:
            out[k] = best(k, cands)
            free.remove(out[k])
    for k in keys:
        linked = loc.linked.get(k) or Counter()
        cands = [i for i in free if linked.get(i)]
        if out[k] is None and cands:
            out[k] = best(k, cands)
            free.remove(out[k])
    return out


def _plan_push(g, loc: Local, dr: DryRun, cutoff: Optional[dt.date] = None) -> None:
    """``cutoff`` (D-W149, "Clean up past workouts" on) = today - grace days: a plan workout with no calendar entry on or
    after it is deleted too. QoL-16 (D-W285): what follows is keyed by ``Local``'s keys (one per version of a name);
    ``existing`` stays keyed by Garmin name."""
    there = loc.workouts_there(g)
    existing = loc.without_left_out(there)
    needed = sorted({n for _, n, _ in loc.sched})
    version_of = _version_reader(g, loc.tag)
    chosen: Dict[str, Optional[int]] = {}
    for n, ids in existing.items():
        versions = loc.versions_of(n)
        if versions:
            chosen.update(_choose_versions(ids, versions, loc, version_of))
        else:
            chosen[n] = _choose(n, ids, loc, version_of if n in needed else None)
    # WP17: the workout of a session that is left out serves another one that needs the very same; it isn't changed
    shared: Set[int] = set()
    for n in needed:
        if chosen.get(n) is None:
            left = [i for i in there.get(loc.gname(n), []) if i not in existing.get(loc.gname(n), [])]
            chosen[n] = next((i for i in left if version_of(i) == loc.workouts[n][1]), None)
            shared |= {chosen[n]} - {None}
    # WP17 M8: a workout never turns from one sport's into a multisport one, nor back: the other kind is a new workout
    joined = {n for n in needed if MG.is_multisport(loc.workouts[n][0])}
    for n in needed:
        wid = chosen.get(n)
        if wid is not None and version_of(wid) != loc.workouts[n][1] and (n in joined) != (wid in version_of.multisport):
            chosen[n] = None
    to_upload, to_update, unchanged = [], [], []
    for name in needed:
        if chosen.get(name) is None:
            to_upload.append(name)
            continue
        (unchanged if version_of(chosen[name]) == loc.workouts[name][1] else to_update).append(name)

    last = max([d for d, _, _ in loc.sched] + [loc.start])
    scan_end = loc.end or (last + dt.timedelta(days=SCAN_DAYS))
    plan_ids = {i for ids in existing.values() for i in ids} | shared
    on_garmin = loc.items_there(g, loc.start, scan_end, plan_ids)
    items = loc.not_left_out(on_garmin, shared)
    hist_from = min(loc.first, cutoff) if cutoff else loc.first      # cleanup also wants the last use before the first session
    hist: List[Dict[str, Any]] = []
    if hist_from < loc.start:
        hist = loc.items_there(g, hist_from, loc.start - dt.timedelta(days=1), plan_ids)
    past_ids: Set[int] = {it["workoutId"] for it in hist if it["date"] >= loc.first}
    # D-W11: a changed workout that past calendar items use gets a new version for the future ones
    forks = [n for n in to_update if chosen[n] in past_ids]
    fork_old = {chosen[n]: n for n in forks}
    to_update = [n for n in to_update if n not in forks]
    for n in forks:
        chosen[n] = None
    uploads = sorted([(n, False) for n in to_upload] + [(n, True) for n in forks])

    id_to_name = {wid: n for n, wid in chosen.items() if wid is not None}
    want = Counter((d, n) for d, n, _ in loc.sched)
    to_unschedule, keep_items = [], defaultdict(list)
    for it in sorted(items, key=lambda x: x["date"]):
        name = id_to_name.get(it["workoutId"])
        key = (it["date"], name)
        if name and want[key] > 0:
            want[key] -= 1
            keep_items[key].append(it["id"])
        else:
            to_unschedule.append(dict(it, fork=fork_old.get(it["workoutId"])))
    to_schedule = sorted(k for k, n in want.items() for _ in range(n))

    orphans, kept = [], []
    for n, ids in existing.items():
        if n not in loc.referenced:
            (kept if ids[0] in past_ids else orphans).append((n, ids[0]))
            extra = ids[1:]
        else:
            mine = {chosen.get(k) for k in (loc.versions_of(n) or [n])}
            extra = [i for i in ids if i not in mine]
        orphans += [(n, i) for i in extra if i not in past_ids]
    # A push of some days leaves the others as they are: the old version of a session there stays until its day is pushed
    outside = loc.still_linked(outside=True)
    kept_other = [(n, i) for n, i in kept + orphans if i in outside]
    kept, orphans = [[(n, i) for n, i in x if i not in outside] for x in (kept, orphans)]

    cleanup: List[Tuple[str, int, Optional[dt.date]]] = []
    if cutoff is not None:
        far: List[Dict[str, Any]] = []
        far_to = loc.last + dt.timedelta(days=SCAN_DAYS)
        if far_to > scan_end:                                      # a range push: later calendar entries still count
            far = loc.items_there(g, scan_end + dt.timedelta(days=1), far_to, plan_ids)
        last_used: Dict[int, dt.date] = {}
        for it in hist + items + far:
            if it["workoutId"] not in last_used or it["date"] > last_used[it["workoutId"]]:
                last_used[it["workoutId"]] = it["date"]
        # never a workout this push schedules or keeps (nor one a live session still names), and never twice
        protected = {w for n, w in chosen.items() if w is not None and n in loc.workouts}
        taken = {i for _, i in orphans}
        cleanup = [(n, i, last_used.get(i)) for n, ids in sorted(existing.items()) for i in ids
                   if i not in protected | outside and i not in taken and (last_used.get(i) is None or last_used[i] < cutoff)]
        gone = {i for _, i, _d in cleanup}
        kept = [(n, i) for n, i in kept if i not in gone]
        dr.cleanup_ids = gone
        if cleanup:                                 # D-W148: the backup must hold the calendar entries these deletes take
            dr.backup_from = min([hist_from] + [u for _n, _i, u in cleanup if u])

    dr.updates = [(n, chosen[n]) for n in to_update]
    dr.uploads = uploads
    dr.unschedules = to_unschedule
    dr.schedules = to_schedule
    dr.deletes = orphans + [(n, i) for n, i, _d in cleanup]
    dr.chosen = {n: w for n, w in chosen.items() if w is not None}
    dr.keep_items = dict(keep_items)
    dr.to_link = _count_links(loc, dr)
    garmin_changed = _garmin_changed(loc, dr, items, to_unschedule)

    entry_of = defaultdict(list)
    first_of: Dict[str, dt.date] = {}
    for d, n, eid in loc.sched:
        entry_of[(d, n)].append(eid)
        first_of.setdefault(n, d)
    gn = loc.gname
    # QoL-16 (D-W285): a second version of a name after a pace change (same name, another Garmin workout)
    paced = [n for n, fork in uploads if not fork and n in loc.label]
    rows: List[Dict[str, Any]] = []
    for n, fork in uploads:
        if n in paced:
            rows.append({"op": "create", "name": gn(n), "reason": "pace_change", "date": first_of[n].isoformat()})
        else:
            rows.append({"op": "create", "name": gn(n), "reason": "fork" if fork else None})
    for n, wid in dr.updates:
        rows.append({"op": "update", "name": gn(n), "workout_id": wid})
    for it in to_unschedule:
        rows.append({"op": "unschedule", "name": it.get("title") or "", "date": it["date"].isoformat(),
                     "workout_id": it.get("workoutId"), "reason": "fork" if it.get("fork") else None})
    for d, n in to_schedule:
        ids_ = entry_of.get((d, n)) or [None]
        rows.append({"op": "schedule", "name": gn(n), "date": d.isoformat(), "entry": ids_[0],
                     **({"legs": loc.legs[ids_[0]]} if ids_[0] in loc.legs else {})})
    for n, wid in orphans:
        rows.append({"op": "delete", "name": n, "workout_id": wid})
    for n, wid, used in cleanup:
        rows.append({"op": "delete", "name": n, "workout_id": wid,               # cleanup_unused: date = scanned since
                     "date": (used or hist_from).isoformat(), "reason": "cleanup" if used else "cleanup_unused"})
    for n, wid in kept:
        rows.append({"op": "keep", "name": n, "workout_id": wid, "reason": "past_only"})
    for n, wid in kept_other:
        rows.append({"op": "keep", "name": n, "workout_id": wid, "reason": "other_day"})
    dr.rows = rows
    already = len(loc.sched) - len(to_schedule)
    dr.counts = {"create": len(uploads), "update": len(to_update), "unchanged": len(unchanged),
                 "schedule": len(to_schedule), "unschedule": len(to_unschedule), "already_right": already,
                 "delete": len(orphans) + len(cleanup), "kept": len(kept), "fork": len(forks), "link": dr.to_link}
    if cutoff is not None:
        dr.counts["cleanup"] = len(cleanup)
    if paced:
        dr.counts["pace_change"] = len(paced)
    if garmin_changed:
        dr.counts["garmin_changed"] = len(garmin_changed)
    left_out = loc.left_out_rows(on_garmin, {w: loc.workouts[n][1] for n, w in dr.chosen.items() if n in loc.workouts})
    if left_out:
        dr.rows += [dict(r, op="left_out", reason="not_sent") for r in left_out]
        dr.counts["left_out"] = len(left_out)
    if loc.plan_only:
        dr.counts["plan_only"] = loc.plan_only
    if loc.multi_plan_only:
        dr.counts["multi_plan_only"] = loc.multi_plan_only

    lines = [f"Plan '{loc.name}', calendar from {loc.start}{' to ' + str(loc.end) if loc.end else ''}:",
             f"  workouts: {len(to_upload)} new, {len(to_update)} changed, {len(unchanged)} unchanged"
             + (f", {len(forks)} changed with past entries (new version for the future)" if forks else ""),
             f"  calendar: {len(to_schedule)} to add, {len(to_unschedule)} to remove, {already} already right",
             f"  delete:   {len(orphans)} plan workouts no Calendar row uses"
             + (f" ({len(kept)} more kept because they have past calendar entries)" if kept else "")]
    lines += [_line("   + new     ", gn(n), *([f"(same name, the paces of a pace change: for the sessions from "
                                                f"{first_of[n]})"] if n in paced else []))
              for n in to_upload]
    lines += [_line("   + new     ", gn(n), "(new version for future days; past days keep theirs)") for n in forks]
    lines += [_line("   ~ changed ", gn(n)) for n in to_update]
    lines += [_line("   - remove  ", it["date"], it["title"]) for it in to_unschedule]
    lines += [_line("   + add     ", d, gn(n)) for d, n in to_schedule]
    lines += [_line("   x delete  ", n) for n, _ in orphans]
    lines += [_line("   . kept    ", n, "(a session outside these dates still has it)") for n, _ in kept_other]
    if cutoff is not None:
        lines.append(f"  cleanup:  {len(cleanup)} past plan workouts with no calendar entry since {cutoff}")
        lines += [_line("   x delete  ", n, f"(last used {used})" if used else f"(not on the calendar since {hist_from})")
                  for n, _i, used in cleanup]
    if garmin_changed:
        # review 8: not "puts them back": a run moved in from outside the push range is only taken off Garmin
        lines.append(f"  garmin:   {len(garmin_changed)} runs were moved or removed on Garmin since the last push: this "
                     "push undoes that on Garmin (Changes on Garmin takes them into the plan instead)")
    if left_out:
        lines.append(f"  left out: {len(left_out)} sessions that aren't sent to Garmin")
        lines += [_line("   . ", r["date"], r["name"] + ":", r["message"]) for r in left_out]
    if loc.plan_only:
        lines.append(f"  in the app: {loc.plan_only} sessions stay in the app (Garmin has no workout for them)")
    if loc.multi_plan_only:
        lines.append(f"  in the app: {loc.multi_plan_only} multisport sessions with a leg Garmin has no workout for")
    dr.lines = lines


def _garmin_changed(loc: Local, dr: DryRun, items: List[Dict[str, Any]], to_unschedule: List[Dict[str, Any]]) -> Set[str]:
    """WP18a, sync.md#push (D-W309): the live sessions whose run this push would put back after it was moved or removed
    on Garmin since the last push, from what the dry run already read (no extra Garmin call): an unschedule of the item
    a session links to, on another date than where it was pushed (moved), or a schedule for a session whose linked item
    isn't on Garmin any more while the session is still on its pushed date (removed)."""
    out: Set[str] = set()
    # review 3: a frozen missed run moved forward on Garmin counts too (this push takes it off Garmin)
    owner = {e.garmin.calendar_item_id: eid for eid, e in loc.entries.items()
             if (eid in loc.days or e.frozen) and e.garmin and e.garmin.calendar_item_id is not None}
    for it in to_unschedule:
        eid = owner.get(it["id"])
        snap = loc.entries[eid].garmin.pushed_snapshot if eid else None
        if eid and snap and snap.date and it["date"].isoformat() != snap.date:
            out.add(eid)
    on_garmin = {it["id"] for it in items}
    assigned = _assign_items(loc, dr.keep_items)
    for d, _name, eid in loc.sched:
        g = loc.entries[eid].garmin
        snap = g.pushed_snapshot if g else None
        if eid not in assigned and g and g.calendar_item_id is not None and g.calendar_item_id not in on_garmin \
                and snap and snap.date == d.isoformat():
            out.add(eid)
    return out


def _assign_items(loc: Local, keep_items: Dict[Tuple[dt.date, str], List[int]]) -> Dict[str, int]:
    """Which kept Garmin calendar item each session in range stands for: a session keeps its own item when it is
    still there, the others take the remaining items of their (date, name) in order. Sessions left out get a new
    schedule. Shared by the dry run's link count and the links the push writes, so both agree."""
    keep = {k: list(v) for k, v in keep_items.items()}
    by_key: Dict[Tuple[dt.date, str], List[str]] = defaultdict(list)
    for d, name, eid in loc.sched:
        by_key[(d, name)].append(eid)
    out: Dict[str, int] = {}
    for key, eids in by_key.items():
        items = keep.get(key) or []
        rest = []
        for eid in eids:
            g0 = loc.days[eid].link
            if g0 and g0.calendar_item_id in items:
                items.remove(g0.calendar_item_id)
                out[eid] = g0.calendar_item_id
            else:
                rest.append(eid)
        for eid in rest:
            if items:
                out[eid] = items.pop(0)
    return out


def _count_links(loc: Local, dr: DryRun) -> int:
    """Sessions in range whose link the push writes or changes (a session already right but never linked counts)."""
    n = 0
    assigned = _assign_items(loc, dr.keep_items)
    for d, name, eid in loc.sched:
        item = assigned.get(eid)
        if item is None:
            n += 1
            continue
        for g in (loc.entries[i].garmin for i in loc.legs.get(eid, [eid])):
            snap = g.pushed_snapshot if g else None
            if not (g and g.workout_id == dr.chosen.get(name) and g.calendar_item_id == item
                    and g.sent_version == loc.workouts[name][1] and snap and snap.date == d.isoformat()
                    and g.sent_name == loc.gname(name)):
                n += 1
                break
    return n


def _plan_prune(g, loc: Local, dr: DryRun) -> None:
    existing = loc.without_left_out(loc.workouts_there(g))
    version_of = _version_reader(g, loc.tag)
    unused = []
    for n, ids in existing.items():
        if n not in loc.referenced:
            unused += [(n, i) for i in ids]
        elif loc.versions_of(n):                     # QoL-16: one workout per version of the name is in use
            keep = set(_choose_versions(ids, loc.versions_of(n), loc, version_of).values())
            unused += [(n, i) for i in ids if i not in keep]
        else:
            keep = _choose(n, ids, loc, version_of)
            unused += [(n, i) for i in ids if i != keep]
    linked = loc.still_linked()                      # a session that changed: the next push replaces its workout, not this
    kept = sorted((n, i) for n, i in unused if i in linked)
    unused = [(n, i) for n, i in unused if i not in linked]
    dr.deletes = unused
    dr.rows = ([{"op": "delete", "name": n, "workout_id": i} for n, i in sorted(unused)]
               + [{"op": "keep", "name": n, "workout_id": i, "reason": "not_pushed"} for n, i in kept])
    dr.counts = {"delete": len(unused)}
    if not unused:
        dr.lines = [f'Every "{loc.prefix}" workout on Garmin is used by the Calendar. Nothing to prune.']
    else:
        dr.lines = [f"{len(unused)} plan workouts are not used by any Calendar row (older versions, duplicates, removed runs):"]
        dr.lines += [_line("   x", n) for n, _ in sorted(unused)]
    dr.lines += [_line("   . kept    ", n, "(a session that changed still has it; the next push replaces it)") for n, _ in kept]


def _plan_remove(g, loc: Local, dr: DryRun, future_only: bool) -> None:
    existing = loc.workouts_there(g)
    id_name = {i: n for n, ids in existing.items() for i in ids}
    if not future_only:
        ids = [(n, i) for n, lst in existing.items() for i in lst]
        dr.deletes = ids
        dr.rows = [{"op": "delete", "name": n, "workout_id": i} for n, i in ids]
        dr.counts = {"delete": len(ids)}
        dr.lines = [f'{len(ids)} workouts start with "{loc.prefix}".']
        return
    start = loc.start
    end = loc.end or (loc.last + dt.timedelta(days=SCAN_DAYS))
    plan_ids = set(id_name)
    items = loc.items_there(g, start, end, plan_ids)
    keep_ids: Set[int] = set()
    if loc.first < start:
        keep_ids |= {it["workoutId"] for it in loc.items_there(g, loc.first, start - dt.timedelta(days=1), plan_ids)}
    if loc.end:
        keep_ids |= {it["workoutId"] for it in loc.items_there(g, loc.end + dt.timedelta(days=1),
                                                               loc.last + dt.timedelta(days=SCAN_DAYS), plan_ids)}
    to_delete = [(id_name[i], i) for i in sorted(plan_ids - keep_ids, key=lambda x: id_name[x])]
    deleted = {i for _, i in to_delete}
    dr.unschedules = [it for it in items if it["workoutId"] not in deleted]   # deleting a workout removes its items
    dr.deletes = to_delete
    dr.rows = ([{"op": "unschedule", "name": it.get("title") or "", "date": it["date"].isoformat(),
                 "workout_id": it["workoutId"], "reason": "with_workout" if it["workoutId"] in deleted else None}
                for it in sorted(items, key=lambda x: x["date"])]
               + [{"op": "delete", "name": n, "workout_id": i} for n, i in to_delete])
    dr.counts = {"unschedule": len(items), "delete": len(to_delete), "kept": len(plan_ids) - len(to_delete)}
    dr.lines = [f"From {start}{' to ' + str(loc.end) if loc.end else ' on'}:",
                f"  {len(items)} plan calendar entries come off the calendar",
                f"  {len(to_delete)} plan workouts are deleted because nothing else uses them",
                f"  {len(plan_ids) - len(to_delete)} plan workouts are kept (they have calendar entries outside these dates)"]
    dr.lines += [_line("   x", n) for n, _ in to_delete]


def _range(today: dt.date, action: str, frm: Optional[str], to: Optional[str],
           future_only: bool) -> Tuple[dt.date, Optional[dt.date]]:
    try:
        start = dt.date.fromisoformat(frm) if frm else today
        end = dt.date.fromisoformat(to) if to else None
    except ValueError:
        msg = MSG_DATES
        raise OpsError(422, msg, [issue("error", "request", None, "from", msg)])
    if action in ("push", "remove") and (action == "push" or future_only) and start < today:
        msg = _m("garmin_sync.start_today", "Start today ({today}) or later: past sessions are frozen and never sent to "
                 "Garmin.", today=str(today))
        raise OpsError(422, msg, [issue("error", "request", None, "from", msg)])
    if end is not None and end < start:
        msg = end_before_start(end, start)
        raise OpsError(422, msg, [issue("error", "request", None, "to", msg)])
    return start, end


MSG_DATES = _m("garmin_sync.dates_format", "Dates are YYYY-MM-DD.")


def end_before_start(end: dt.date, start: dt.date) -> str:
    return _m("garmin_sync.end_before_start", "The end date {end} is before the start date {start}.", end=str(end),
              start=str(start))


def dry_run(ws: M.Workspace, today: dt.date, folder: Optional[Path], action: str = "push", frm: Optional[str] = None,
            to: Optional[str] = None, future_only: bool = True, only_pending: bool = False, *,
            tokens: Optional[GL.Tokens] = None, known: Any = None) -> Dict[str, Any]:
    """Read Garmin and compute what ``action`` would change; nothing changes. Returns the rows, counts, plan.py-style
    lines and the ``dry_run_id`` that ``execute`` needs. A login into another Garmin account than the one the plan was
    sent to shows at once (``account_mismatch``, D-W248); its execute is refused."""
    _need(tokens)
    if action not in ACTIONS:
        raise OpsError(422, _m("garmin_sync.unknown_action", "Unknown action '{action}'.", action=action))
    if only_pending:
        msg = _m("garmin_sync.only_pending",
                 "'Only days changed since the last push' isn't available yet: dry-run a date range instead.")
        raise OpsError(422, msg, [issue("error", "request", None, "only_pending", msg)])
    start, end = _range(today, action, frm, to, future_only)
    loc = build_local(ws, start, end, known)
    opts = _opts(ws, action, future_only)
    cutoff = today - dt.timedelta(days=grace_days(ws.settings)) if "cleanup_grace_days" in opts else None
    if not _busy.acquire(blocking=False):
        raise error("busy", MSG_BUSY_OTHER)
    try:
        _say(_m("garmin_sync.step.read_workouts_calendar", "Reading your Garmin workouts and calendar…"))
        g = client(tokens)
        dr = DryRun(id="", action=action, created=time.monotonic(), fingerprint=loc.fingerprint(action, folder, today, opts),
                    opts=opts, start=start, end=end, rows=[], counts={}, lines=[], backup_first=False)
        dr.account_mismatch = account_mismatch(g, ws.garmin_sync.account)
        shared = garmin_shared.others(tokens, getattr(g, "display_name", None) or GL.read_account(tokens), loc.prefix,
                                      [e.garmin.workout_id for e in ws.calendar if e.garmin])
        loc.theirs = {i for o in shared for i in o.workouts}
        dr.shared_with = [o.public() for o in shared]
        with _quiet():
            try:
                if action == "push":
                    _plan_push(g, loc, dr, cutoff)
                elif action == "prune":
                    _plan_prune(g, loc, dr)
                else:
                    _plan_remove(g, loc, dr, future_only)
            except OpsError:
                raise
            except Exception as e:
                raise _garmin_error(e, _m("garmin_sync.doing.read_workouts_calendar",
                                          "reading the workouts and calendar")) from None
        dr.lines[:0] = ["WARNING: " + o["message"] for o in dr.shared_with]
        if dr.account_mismatch:
            dr.lines.insert(0, f"ERROR: this plan was sent to Garmin account {dr.account_mismatch['recorded']}; "
                               f"{tokens.who}'s login is {dr.account_mismatch['current']}. Log in again with the "
                               "right account.")
        dr.backup_first, dr.backup_reason, dr.backup_existing = backup_plan(ws, folder, today, dr.changes_garmin(),
                                                                                   dr.touched())
        dr.id = hashlib.sha1((dr.fingerprint + json.dumps(dr.rows, sort_keys=True, default=str)
                              + secrets.token_hex(8)).encode("utf-8")).hexdigest()[:20]
        _dry_runs[dr.id] = dr
        while len(_dry_runs) > 8:
            _dry_runs.popitem(last=False)
        return dr.public()
    finally:
        _progress.clear()
        _progress["active"] = False
        _busy.release()


# ============================================================================= execute
class _Stop(Exception):
    pass


def take_dry_run(dry_run_id: str, action: str) -> DryRun:
    dr = _dry_runs.get(dry_run_id)
    if dr is None or dr.action != action or time.monotonic() - dr.created > DRY_RUN_TTL_S:
        raise error("stale", _m("garmin_sync.dry_run_unknown",
                                "Run the dry run again: this one is unknown, expired, already used, or for another "
                                "action."), 409)
    return dr


def execute(dry_run_id: str, action: str, ws: M.Workspace, today: dt.date, now: dt.datetime, folder: Optional[Path],
            check_writable: Callable[[], None],
            save: Callable[[str, Callable[[M.Workspace], List[Any]]], None], *,
            tokens: Optional[GL.Tokens] = None, known: Any = None) -> Dict[str, Any]:
    """Run exactly the dry run ``dry_run_id`` (one use). Refused (409, nothing sent to Garmin) when the sessions it was
    computed from changed since. ``check_writable`` raises when the workspace can't be written (lock, stale etag);
    ``save(label, build)`` writes the links as one system change: ``build(ws_now)`` makes the patches from the
    workspace as it is at that moment, so a change saved while Garmin was being called is neither refused nor lost.
    The first Garmin-changing action into a data folder takes a full backup first; a failed backup blocks it.
    D-W248: refused (409 ``account_mismatch``) when the login isn't the Garmin account the plan was sent to; the
    first push records that account in ``garmin_sync.account``."""
    _need(tokens)
    if not _busy.acquire(blocking=False):
        raise error("busy", MSG_BUSY_OTHER)
    try:
        dr = take_dry_run(dry_run_id, action)            # under the lock: a dry run can only run once
        loc = build_local(ws, dr.start, dr.end, known)
        opts = _opts(ws, action, dr.opts["future_only"])
        if opts != dr.opts or loc.fingerprint(action, folder, today, opts) != dr.fingerprint:
            _dry_runs.pop(dry_run_id, None)
            raise error("stale", _m("garmin_sync.dry_run_changed", "The sessions or the Garmin settings changed since "
                                    "this dry run: run the dry run again."), 409)
        check_writable()
        g = client(tokens)
        check_account(g, ws.garmin_sync.account, tokens.who)
        backup_file = None
        take, reason, existing = backup_plan(ws, folder, today, dr.changes_garmin(), dr.touched())
        partial = 0
        if take:                                         # failed: nothing changed, the dry run stays valid
            backup_file, partial = _backup(g, folder, loc.prefix, reason, dr.backup_from, dr.touched())
        _dry_runs.pop(dry_run_id, None)
        with _quiet():
            res = _run(g, dr, loc, ws, now, getattr(g, "display_name", None))
        if partial:
            res["errors"].insert(0, _m("garmin_sync.backup.partial",
                                       "Garmin couldn't give {count} workouts for the backup. None of them was changed, "
                                       "and the next push backs up again.", count=partial))
            res["errors_codes"] = messages.codes(res["errors"])
        res.update(backup_file=backup_file, backup_reason=reason, backup_existing=existing)
        build = res.pop("_build")
        _say(_m("garmin_sync.step.save_links", "Saving the Garmin links in your workspace…"))
        save(f"Garmin {action}", build)
        res["done"] = dict(res["done"])
        return res
    finally:
        _progress.clear()
        _progress["active"] = False
        _busy.release()


def _backup(g, folder: Path, prefix: str, reason: Optional[str], since: Optional[dt.date] = None,
            touched: Optional[Dict[int, str]] = None) -> Tuple[str, int]:
    """A full read-only backup into <data folder>/garmin-backups before the first change (``reason`` "first": writes the
    marker) or the first of the day (D-W148); then only the newest BACKUP_KEEP backups are kept, plus the one the
    marker names. ``since``: the calendar part reaches back at least to this date (cleanup deletes, D-W149).
    ``touched`` (id -> name): the workouts about to be updated or deleted; one the backup doesn't hold in full fails it.
    Returns the file, and how many workouts it lacks when that is too many to count as the first or the day's backup."""
    from alex import garmin_tools
    out = Path(folder) / BACKUP_DIR
    first = reason == "first"
    _say(_m("garmin_sync.step.backup_first", "Backing up your Garmin account first (once)…") if first else
         _m("garmin_sync.step.backup_daily", "Backing up your Garmin account first (once a day)…"))
    try:
        with _quiet():
            start = None
            if since is not None:
                start = min(since, dt.date.today() - dt.timedelta(days=365))
            path = Path(garmin_tools.backup(g, out, prefix=prefix, start=start, sleep=_pause,
                                            progress=lambda msg: _say(backing_up(msg))))
        data = _backup_data(path)
        lost = _not_held(data, touched or {})
        if lost:
            path.unlink(missing_ok=True)
            raise garmin_tools.BackupError(_m(
                "garmin_sync.backup.not_held",
                "Garmin couldn't give the content of {names}, which would be changed or deleted. Look at what will change "
                "again; if it goes on, delete that workout in Garmin Connect.", names=_names(lost)))
    except Exception as e:
        kind = _kind(e)
        if kind == "login_required":
            _clients.clear()
        why = {"rate_limited": MSG_RATE_LIMITED, "login_required": MSG_LOGIN}.get(kind) or (
            MSG_OFFLINE if G.unreachable(e) else
            messages.text_of(e) if e.args and isinstance(e.args[0], messages.Msg) else _short(e))
        when = (_m("garmin_sync.backup.when_first", "taken once, before the first change") if first else
                _m("garmin_sync.backup.when_daily", "taken once a day, before the changes"))
        raise error("backup_failed", _m("garmin_sync.backup.failed",
                                        "The automatic backup of your Garmin account ({when}) failed, so nothing was "
                                        "changed on Garmin: {why}", when=when, why=why)) from None
    partial = 0 if garmin_tools.is_good(data) else len(garmin_tools.unread(data))
    if first and not partial:
        marker = backup_marker(folder)
        marker.parent.mkdir(parents=True, exist_ok=True)
        marker.write_text(json.dumps({"backup": path.name, "taken": local_timestamp(dt.datetime.now())}, indent=1),
                          encoding="utf-8")
    _trim_backups(out, path, _marker_backup(folder))
    return str(path), partial


def _not_held(data: Dict[str, Any], touched: Dict[int, str]) -> List[str]:
    """The names of the ``touched`` workouts a new backup doesn't hold in full."""
    from alex import garmin_tools
    held = {w.get("id") for w in data.get("workouts") or []} - set(garmin_tools.unread(data))
    return [name for wid, name in touched.items() if "workouts" in data and wid not in held]


def _names(names: List[str]) -> str:
    return ", ".join(f"'{n}'" for n in names[:5]) + (f" (+{len(names) - 5})" if len(names) > 5 else "")


def _marker_backup(folder: Path) -> Optional[str]:
    """The file name of the backup taken before the first change (from the marker), if readable."""
    try:
        data = json.loads(backup_marker(folder).read_text(encoding="utf-8"))
        return data.get("backup") if isinstance(data, dict) else None
    except (OSError, ValueError):
        return None


def _trim_backups(out: Path, newest: Path, keep: Optional[str] = None) -> None:
    """D-W148 as amended by D-W226: the BACKUP_KEEP newest full backups (scope all) are kept, and apart from them the
    BACKUP_KEEP newest selected / ALEX-only backups (``-selected``, ``-alex``), so partial backups never push out the
    full ones; ``keep`` (the first-change backup the marker names) and every before-delete backup (``-delete``, or an
    older file whose ``meta.reason`` says so) are never trimmed. Files are ordered by the time in their name (the
    same-second number as a number), never by the name's text; nothing else in the folder is touched."""
    try:
        files = [p for p in out.glob("garmin-backup-*.json") if p.is_file() and p.name != keep and p != newest]
    except OSError:
        return

    def group_of(p: Path) -> Optional[str]:
        kind = _backup_kind(p)
        return None if kind == "delete" else ("full" if kind == "full" else "partial")
    groups: Dict[str, List[Path]] = {"full": [], "partial": []}
    for p in files:
        g = group_of(p)
        if g is not None:
            groups[g].append(p)
    for name, group in groups.items():
        group.sort(key=_backup_key)
        room = BACKUP_KEEP - (1 if group_of(Path(newest)) == name else 0)     # the new one counts in its group
        for p in group[:max(0, len(group) - room)]:
            if _backup_meta(p).get("reason") == "before delete":     # an older before-delete backup: kept
                continue
            try:
                p.unlink()
            except OSError:
                pass                            # a file in use: the next backup trims again


def _kept_back(dr: DryRun, loc: Local, missing: Set[Tuple[dt.date, str]]) -> Tuple[List[Dict[str, Any]], Set[int]]:
    """Of what the push would take off Garmin: the calendar items and the workouts that stay, because the session they
    were pushed for isn't there in its new version (``missing``: (date, name) not scheduled). That is the item the
    session is linked to, whatever its day; without one, what no other session is linked to on that day."""
    assigned = _assign_items(loc, dr.keep_items)
    owned = {e.garmin.calendar_item_id for e in loc.entries.values() if e.garmin}
    items: Dict[int, Dict[str, Any]] = {}
    workouts: Set[int] = set()
    for d, name, eid in loc.sched:
        if (d, name) not in missing or eid in assigned:
            continue
        links = [g for g in (loc.entries[i].garmin for i in loc.legs.get(eid, [eid])) if g]
        workouts |= {g.workout_id for g in links if g.workout_id}
        old = [it for it in dr.unschedules if any(it["id"] == g.calendar_item_id for g in links)] or \
            [it for it in dr.unschedules if it["date"] == d and it["id"] not in owned]
        items.update((it["id"], it) for it in old)
    gone = {n for _d, n in missing}
    items.update((it["id"], it) for it in dr.unschedules if it.get("fork") in gone)
    return sorted(items.values(), key=lambda it: it["date"]), workouts | {it["workoutId"] for it in items.values()}


def _run(g, dr: DryRun, loc: Local, ws: M.Workspace, now: dt.datetime, account: Optional[str] = None) -> Dict[str, Any]:
    done = Counter()
    errors: List[str] = []
    stopped: Optional[str] = None
    ids: Dict[str, int] = dict(dr.chosen)
    deleted: Set[int] = set()
    unscheduled: Set[int] = set()
    scheduled: Dict[Tuple[dt.date, str], List[Optional[int]]] = defaultdict(list)
    missing: Set[Tuple[dt.date, str]] = set()           # (date, name) whose new version isn't on Garmin's calendar
    updated: Set[str] = set()                           # workouts Garmin really has in their new version
    sport_of = {n: loc.days[eid].sport for _d, n, eid in loc.sched}
    total =len(dr.updates) + len(dr.uploads) + len(dr.unschedules) + len(dr.schedules) + len(dr.deletes)
    step = [0]

    def call(what: Tuple[str, str], fn, *args):
        """``what``: (the error's prefix, the live line), e.g. ("update X", "Update X"), both coded."""
        nonlocal stopped
        step[0] += 1
        _say(what[1], step[0], total)
        try:
            return True, fn(*args)
        except Exception as e:
            errors.append(_m("garmin_sync.call_failed", "{what}: {why}", what=what[0], why=_short(e)))
            kind = _kind(e)
            if kind in ("rate_limited", "login_required"):
                stopped = kind
                if kind == "login_required":
                    _clients.clear()
                raise _Stop() from None
            return False, None
        finally:
            _pause()

    def check(name: str, wid: int, answer: Any) -> None:
        """A workout that names exercises, as Garmin has it now: an exercise Garmin doesn't know is dropped without an
        error, so what it kept is read (from its answer to the upload when that is the whole workout, else back)."""
        nonlocal stopped
        sport = sport_of.get(name)
        if sport is None or not sport.uses_exercises():
            return
        what = _m("garmin_sync.op.check", "check {name}", name=loc.gname(name))
        if not (isinstance(answer, dict) and answer.get("workoutSegments")):
            _say(_m("garmin_sync.step.check", "Check {name}", name=loc.gname(name)), step[0], total)
            try:
                answer = g.get_workout_by_id(wid)
            except Exception as e:
                errors.append(_m("garmin_sync.call_failed", "{what}: {why}", what=what, why=_short(e)))
                kind = _kind(e)
                if kind in ("rate_limited", "login_required"):
                    stopped = kind
                    if kind == "login_required":
                        _clients.clear()
                    raise _Stop() from None
                return
            finally:
                _pause()
        for why in sport.garmin_lost(loc.workouts[name][0], answer or {}):
            errors.append(_m("garmin_sync.call_failed", "{what}: {why}", what=what, why=why))

    try:
        for name, wid in dr.updates:
            gn = loc.gname(name)
            ok, _ = call((_m("garmin_sync.op.update", "update {name}", name=gn),
                          _m("garmin_sync.step.update", "Update {name}", name=gn)),
                         g.update_workout, wid, loc.workouts[name][0])
            if ok:
                updated.add(name)
                done["updated"] += 1
                check(name, wid, None)
        for name, _fork in dr.uploads:
            gn = loc.gname(name)
            ok, r = call((_m("garmin_sync.op.upload", "upload {name}", name=gn),
                          _m("garmin_sync.step.upload", "Upload {name}", name=gn)),
                         g.upload_workout, loc.workouts[name][0])
            if ok and isinstance(r, dict) and r.get("workoutId"):
                ids[name] = r["workoutId"]
                done["created"] += 1
                check(name, r["workoutId"], r)
            elif ok:
                errors.append(_m("garmin_sync.call_failed", "{what}: {why}",
                                 what=_m("garmin_sync.op.upload", "upload {name}", name=gn),
                                 why=_m("garmin_sync.no_workout_id", "Garmin answered without a workout id")))
        # The new versions go on the calendar before the old ones leave it: a push that fails or stops in between leaves
        # a day with both, which the next push puts right, never an empty day.
        for d, name in dr.schedules:
            if name not in ids:
                missing.add((d, name))
                continue
            gn = loc.gname(name)
            ok, r = call((_m("garmin_sync.op.schedule", "schedule {date} {name}", date=str(d), name=gn),
                          _m("garmin_sync.step.schedule", "Schedule {date} {name}", date=str(d), name=gn)),
                         g.schedule_workout, ids[name], d.isoformat())
            if ok:
                scheduled[(d, name)].append(_item_id(r))
                done["scheduled"] += 1
            else:
                missing.add((d, name))
        kept, kept_workouts = _kept_back(dr, loc, missing)
        errors += [_m("garmin_sync.kept_old", "{date} still has the old version on Garmin ({name}), because the new one "
                      "isn't there yet. Push again to finish.", date=str(it["date"]), name=str(it.get("title")))
                   for it in kept]
        for it in dr.unschedules:
            if it in kept:
                continue
            ok, _ = call((_m("garmin_sync.op.unschedule", "unschedule {date} {name}", date=str(it["date"]),
                             name=str(it.get("title"))),
                          _m("garmin_sync.step.unschedule", "Unschedule {date} {name}", date=str(it["date"]),
                             name=str(it.get("title")))),
                         g.unschedule_workout, it["id"])
            if ok:
                unscheduled.add(it["id"])
                done["unscheduled"] += 1
        for name, wid in dr.deletes:
            if wid in kept_workouts:
                continue
            cleaning = wid in dr.cleanup_ids
            what = ((_m("garmin_sync.op.clean_up", "clean up {name}", name=name),
                     _m("garmin_sync.step.clean_up", "Clean up {name}", name=name)) if cleaning else
                    (_m("garmin_sync.op.delete", "delete {name}", name=name),
                     _m("garmin_sync.step.delete", "Delete {name}", name=name)))
            ok, _ = call(what, g.delete_workout, wid)
            if ok:
                deleted.add(wid)
                done["deleted"] += 1
                if cleaning:
                    done["cleaned"] += 1
        if scheduled:
            _say(_m("garmin_sync.step.read_back", "Reading back the new calendar entries…"))
            _fill_item_ids(g, loc, ids, scheduled, dr)
    except _Stop:
        pass
    except Exception as e:                               # a bug must not lose the links of what was done
        errors.append(_m("garmin_sync.stopped", "stopped: {why}", why=_short(e)))
        stopped = stopped or "error"

    stale = {n for n, _ in dr.updates} - updated         # failed or never reached: Garmin still has the old version
    stamp = local_timestamp(now)
    links = _new_links(dr, loc, ids, scheduled, stale, stamp)

    def build(ws_now: M.Workspace) -> List[Any]:         # run on the workspace as it is when the links are saved
        return _link_patches(dr, ws_now, links, deleted, unscheduled, done, stopped, stamp, account)

    return {"done": done, "errors": errors, "errors_codes": messages.codes(errors), "stopped": stopped, "_build": build}


def _item_id(r: Any) -> Optional[int]:
    if isinstance(r, dict):
        for k in ("workoutScheduleId", "calendarItemId", "id"):
            if isinstance(r.get(k), int):
                return r[k]
    return None


def _fill_item_ids(g, loc: Local, ids: Dict[str, int], scheduled, dr: DryRun) -> None:
    """The calendar item ids of the new schedules, read back from Garmin's calendar (one pass over their months)."""
    dates = [d for d, _ in scheduled]
    try:
        items = G.garmin_calendar(g, min(dates), max(dates), set(ids.values()), loc.prefix)
    except Exception:
        return                                          # links keep the id Garmin returned, or none
    known = {i for lst in dr.keep_items.values() for i in lst}
    for key, got in scheduled.items():
        d, name = key
        free = [it["id"] for it in items if it["date"] == d and it["workoutId"] == ids.get(name) and it["id"] not in known]
        for k in range(len(got)):
            if free:
                got[k] = free.pop(0)
                known.add(got[k])


def _new_links(dr: DryRun, loc: Local, ids: Dict[str, int], scheduled, stale: Set[str],
               stamp: str) -> Dict[str, M.GarminLink]:
    """The link each session in range gets from this push (D-W143, D-W145: only what Garmin really has). A session
    whose workout update failed or was never reached (``stale``) gets none: it keeps its old link and stays "not on
    Garmin yet", so the next dry run offers the update again."""
    new: Dict[str, M.GarminLink] = {}
    if dr.action != "push":
        return new
    assigned = _assign_items(loc, dr.keep_items)
    fresh = {k: list(v) for k, v in scheduled.items()}
    for d, name, eid in loc.sched:
        if name in stale or name not in ids:
            continue
        item = assigned.get(eid)
        if item is None:
            if not fresh.get((d, name)):
                continue                                  # its schedule failed or wasn't reached
            item = fresh[(d, name)].pop(0)
        for i in loc.legs.get(eid, [eid]):                    # every leg of a multisport session, or none
            new[i] = _link(loc, i, d, name, ids[name], item, stamp)
    return new


def _link_patches(dr: DryRun, ws: M.Workspace, new: Dict[str, M.GarminLink], deleted: Set[int],
                  unscheduled: Set[int], done: Counter, stopped: Optional[str], stamp: str,
                  account: Optional[str] = None) -> List[Any]:
    """Patches against ``ws``, the workspace as it is when they are saved (edits made during the push are kept: only
    the ``garmin`` field of each session and ``garmin_sync.last_push`` change; a session deleted meanwhile is
    skipped). The first push records the Garmin account's display name (``garmin_sync.account``, D-W248)."""
    from alex.store import Patch
    patches = []
    # WP17 M8: the calendar items that are a multisport session's now: a session that left it isn't on Garmin any more
    taken = {g.calendar_item_id for g in new.values() if g.multi_hash and g.calendar_item_id is not None}
    for e in ws.calendar:
        cur = e.garmin
        if e.id in new:
            link = new[e.id]
            if cur is not None and _same_link(cur, link):
                continue
            after = copy.deepcopy(e)
            after.garmin = link
            done["linked"] += 1
        elif cur is not None and (cur.workout_id in deleted or (cur.calendar_item_id is not None and not e.frozen
                                                               and cur.calendar_item_id in taken)
                                  or (cur.calendar_item_id is not None and cur.calendar_item_id in unscheduled)):
            after = copy.deepcopy(e)
            after.garmin = None
            done["unlinked"] += 1
        else:
            continue
        patches.append(Patch(("calendar", e.id), None, M.to_dict(after)))
    if dr.action == "push" and (stopped is None or sum(done.values())):
        gs = copy.deepcopy(ws.garmin_sync)
        gs.last_push = stamp
        if not gs.account and account:
            gs.account = account
        patches.append(Patch(("garmin_sync",), None, M.to_dict(gs)))
    return patches


def _link(loc: Local, eid: str, d: dt.date, name: str, wid: int, item: Optional[int], stamp: str) -> M.GarminLink:
    """The link of a session pushed. A leg of a multisport session keeps its own version, name and steps, as if it had been
    a session of its own, plus the version and the name of what was sent for the whole (sports/multisport.md#data)."""
    whole = next((x for i, x in loc.days.items() if eid in loc.legs.get(i, ())), None)
    payload, version = loc.workouts[name]
    if whole is None:
        day, own, multi = loc.days[eid], loc.gname(name), {}
    else:
        multi = {"multi_hash": version, "multi_name": loc.gname(name)}
        day, payload, version = next(p for p in whole.parts if p[0].entry.id == eid)
        own = day.name
    steps = day.sport.normalise_garmin_steps(payload)
    return M.GarminLink(workout_id=wid, calendar_item_id=item, pushed_hash=version, pushed_at=stamp,
                        pushed_snapshot=M.PushedSnapshot(date=d.isoformat(), name=own, steps=steps,
                                                         extras=day.sport.garmin_workout_extras(day) or None,
                                                         **loc.words[eid]), **multi)


def _same_link(a: M.GarminLink, b: M.GarminLink) -> bool:
    da, db = M.to_dict(a), M.to_dict(b)
    da.pop("pushed_at", None)
    db.pop("pushed_at", None)
    return da == db
