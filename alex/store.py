"""The workspace store (docs/architecture.md#the-parts, WP2): data folder, ``workspace.json`` load/save, backups,
migrations, the single ``apply_change(op)`` write path with undo/redo, and the lock-file primitives.

Designs: ``docs/architecture.md#one-write-path`` (D-W02, D-W19), ``docs/architecture.md#the-lock`` (D-W03),
``docs/architecture.md#frozen-past-days`` (D-W20). WP4 builds the API on top: endpoints, the lock heartbeat timer,
``If-Match`` -> 409, read-only -> 423, the reload banner.

Data folder (per user, chosen on first run, remembered outside the app folder)::

    <data folder>/workspace.json        the workspace (canonical JSON, UTF-8 without BOM)
    <data folder>/workspace.lock        who has it open (architecture.md#the-lock)
    <data folder>/backups/              workspace-YYYYMMDD-HHMMSS.json (the 50 most recent) + index.json (reasons)
    <data folder>/exports/              .ics, Garmin JSON, share files

Nothing else writes ``workspace.json``: every change is an op (whole-object before/after patches) applied by
``Store.apply_change``, which checks the lock, the etag and the file on disk, refuses edits of frozen days, checks
the structure, backs up when the policy says so, saves atomically and records the inverse op for undo.
"""
from __future__ import annotations

import copy
import dataclasses
import datetime as dt
import getpass
import hashlib
import json
import os
import re
import secrets
import socket
import sys
import tempfile
import threading
import time
from collections import deque
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Deque, Dict, Iterable, List, Optional, Sequence, Tuple, Union

from alex import APP_NAME, __version__
from alex import messages
from alex import model as M
from alex import schema_check
from alex.messages import msg as _m
from alex.profile import is_pace_change

WORKSPACE_FILE = "workspace.json"
LOCK_FILE = "workspace.lock"
BACKUP_DIR = "backups"
EXPORTS_DIR = "exports"
BACKUP_INDEX = "index.json"
MAX_BACKUPS = 50
BACKUP_INTERVAL = dt.timedelta(minutes=10)    # D-W19: at most one periodic backup per 10 minutes of editing
BULK_PATCHES = 20                             # D-W19: a bulk op over 20 patches is backed up first
UNDO_DEPTH = 50
LOG_DEPTH = 200
HEARTBEAT_EVERY = dt.timedelta(seconds=60)    # architecture.md#the-lock (the timer is WP4's)
STALE_AFTER = dt.timedelta(minutes=10)

#: Backup reasons (D-W19). Callers may pass any text; these are the ones the store uses itself.
REASON_PERIODIC = "periodic"
REASON_BULK = "bulk change"
REASON_MIGRATION = "schema migration"
REASON_BEFORE_RESTORE = "before restore"
REASON_IMPORT = "import"
REASON_APPLY_PLAN = "apply plan"

#: Calendar-entry fields a frozen day still allows (architecture.md#frozen-past-days; the time-of-day slot too, WP10c
#: D-W190: it orders the day's sessions and is never sent to Garmin), and fields only the system writes.
FROZEN_EDITABLE = ("note", "strength", "week", "phase", "slot", "start", "week_note")   # start: QoL-21, like slot
SYSTEM_FIELDS = ("garmin", "actual")
#: Top-level keys a restore keeps as they are now (QoL-21 review m7): the link to a calendar that exists on Google,
#: like the other system-owned state, is never rolled back by a backup.
KEPT_ON_RESTORE = ("google_calendar",)
FREEZE_FIELDS = ("frozen", "frozen_snapshot", "corrected")

ORIGINS = ("user", "import", "system")
#: QoL-22 (D-W276): who asked for a change; ``ai`` = a batch applied by the MCP server (X-Alex-Client). A label shown
#: in the change log ("Claude: …"), never a permission: ``origin`` stays ``user``, so every user rule applies.
ACTOR_APP = "app"
ACTOR_AI = "ai"
ACTORS = (ACTOR_APP, ACTOR_AI)

CONFIG_ENV = "ALEX_PLANNER_CONFIG_DIR"         # overrides where the per-user settings live (tests, portable use)
CONFIG_DIRNAME = "ALEX Planner"
CONFIG_FILE = "config.json"                  # the athletes of this PC (alex/athletes.py, QoL-23)
APP_DIR = Path(__file__).resolve().parent.parent

_BACKUP_NAME = re.compile(r"^workspace-(\d{8})-(\d{6})(?:-(\d+))?\.json$")


# ----------------------------------------------------------------------------- errors
class StoreError(Exception):
    """A refused store operation. ``status`` is the HTTP status the API answers with (WP4)."""
    status = 400

    def __init__(self, message: str, *, detail: Optional[Dict[str, Any]] = None,
                 issues: Optional[List[Dict[str, Any]]] = None):
        super().__init__(message)
        self.message = message
        self.detail = detail or {}
        self.issues = issues or []


class WorkspaceMissingError(StoreError):
    status = 404


class CorruptWorkspaceError(StoreError):
    """``workspace.json`` can't be used (unreadable JSON, wrong structure, unknown schema version). The file is
    left as it is; ``backup`` names the newest backup that can be read (None if there is none)."""
    status = 500

    def __init__(self, message: str, *, backup: Optional[str] = None, cause: Optional[str] = None):
        super().__init__(message, detail={"backup": backup, "cause": cause})
        self.backup = backup


class ChangeConflictError(StoreError):
    """409: stale ``If-Match`` etag, or the file changed on disk since it was loaded or saved."""
    status = 409


class FrozenEntryError(StoreError):
    status = 409


class PaceChangeTakenEffectError(StoreError):
    """409 (QoL-16, D-W284): an undo or redo of a profile change after the freeze pass folded a pace change into the
    profile (midnight passed while the app ran): putting the old profile back would undo the fold too."""
    status = 409


class LockedError(StoreError):
    """423: the workspace is open elsewhere (read-only here)."""
    status = 423


class InvalidChangeError(StoreError):
    """A structural error (unknown path, wrong shape): the change is refused."""
    status = 422


class NothingToUndoError(StoreError):
    status = 409


# ----------------------------------------------------------------------------- small file helpers
def atomic_write(path: Path, data: bytes, retries: int = 6) -> None:
    """Write ``data`` to ``path`` through a temp file in the same folder + ``os.replace`` (all or nothing).
    Retries briefly when Windows or a sync client holds the target open."""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix="." + path.name + ".", suffix=".tmp", dir=str(path.parent))
    try:
        with os.fdopen(fd, "wb") as f:
            f.write(data)
            f.flush()
            os.fsync(f.fileno())
        for attempt in range(retries):
            try:
                os.replace(tmp, str(path))
                return
            except PermissionError:
                if attempt == retries - 1:
                    raise
                time.sleep(0.05 * (attempt + 1))
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


def sha256_hex(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def etag_of(data: bytes, folder: Union[str, Path, None] = None) -> str:
    """architecture.md#the-lock: the first 16 hex characters of the sha256 of the saved file, preceded by its data
    folder (fix pack 2 R3): two athletes' identical plans (two new, empty ones) never share an etag, so a tab still
    showing one athlete can't write into the other's plan. Opaque to every client; ``folder`` None hashes the bytes
    alone."""
    if folder is None:
        return sha256_hex(data)[:16]
    key = os.path.normcase(os.path.abspath(str(folder))).encode("utf-8")
    return sha256_hex(key + b"\0" + data)[:16]


@dataclass(frozen=True)
class DiskState:
    """What the store last saw of ``workspace.json`` (architecture.md#changed-on-disk)."""
    size: int
    mtime_ns: int
    sha256: str


def disk_state(path: Path) -> Optional[DiskState]:
    try:
        st = os.stat(path)
        data = Path(path).read_bytes()
    except FileNotFoundError:
        return None
    return DiskState(size=st.st_size, mtime_ns=st.st_mtime_ns, sha256=sha256_hex(data))


def conflict_copies(folder: Path) -> List[str]:
    """OneDrive/Dropbox conflict copies next to ``workspace.json`` (``workspace-LAPTOP-X.json``,
    ``workspace (1).json`` …). Listed so the UI can warn once; the app never deletes them."""
    try:
        names = [p.name for p in Path(folder).iterdir() if p.is_file()]
    except FileNotFoundError:
        return []
    return sorted(n for n in names if n.lower().startswith("workspace") and n.lower().endswith(".json")
                  and n != WORKSPACE_FILE)


def _now_text(now: dt.datetime) -> str:
    return now.replace(microsecond=0, tzinfo=None).isoformat(timespec="seconds")


# ----------------------------------------------------------------------------- data folder selection
def config_dir(env: Optional[Dict[str, str]] = None, platform: Optional[str] = None,
               home: Optional[Path] = None) -> Path:
    """Where the per-user app settings live (outside the app folder, so the app folder stays shareable):
    Windows ``%APPDATA%/ALEX Planner``, macOS ``~/Library/Application Support/ALEX Planner``, else
    ``$XDG_CONFIG_HOME/alex-planner`` (``~/.config``). ``ALEX_PLANNER_CONFIG_DIR`` overrides it."""
    env = os.environ if env is None else env
    if env.get(CONFIG_ENV):
        return Path(env[CONFIG_ENV])
    platform = platform or sys.platform
    home = Path(home) if home is not None else Path.home()
    if platform.startswith("win"):
        base = Path(env["APPDATA"]) if env.get("APPDATA") else home / "AppData" / "Roaming"
        return base / CONFIG_DIRNAME
    if platform == "darwin":
        return home / "Library" / "Application Support" / CONFIG_DIRNAME
    base = Path(env["XDG_CONFIG_HOME"]) if env.get("XDG_CONFIG_HOME") else home / ".config"
    return base / "alex-planner"


#: What a ``config.json`` that can't be read stands for: no athletes, and AI access off (it may have been, and the next
#: file written keeps it so).
UNREADABLE_CONFIG = {"ai_access": "off"}


def _config(path: Path) -> Optional[Dict[str, Any]]:
    """The file's content; ``{}`` when there is none; None when it can't be read (damaged, or not what the app writes)."""
    try:
        data = json.loads(path.read_text(encoding="utf-8-sig"))
    except FileNotFoundError:
        return {}
    except ValueError:
        return None
    return data if isinstance(data, dict) and isinstance(data.get("athletes", []), list) else None


def read_config(cfg_dir: Optional[Path] = None) -> Dict[str, Any]:
    data = _config(Path(cfg_dir or config_dir()) / CONFIG_FILE)
    return dict(UNREADABLE_CONFIG) if data is None else data


def _keep_unreadable(path: Path) -> Path:
    """A copy of the damaged file next to it, once per version of it (named after its date). ``OSError`` if it can't."""
    when = dt.datetime.fromtimestamp(path.stat().st_mtime)
    copy_ = path.with_name(f"config-unreadable-{when:%Y-%m-%d-%H%M%S}.json")
    raw = path.read_bytes()
    if not copy_.exists() or copy_.read_bytes() != raw:
        atomic_write(copy_, raw)
    return copy_


def config_problem(cfg_dir: Optional[Path] = None) -> Optional[str]:
    """What to tell the user when ``config.json`` can't be read (a copy is then kept aside), else None."""
    path = Path(cfg_dir or config_dir()) / CONFIG_FILE
    if _config(path) is not None:
        return None
    try:
        kept = _keep_unreadable(path).name
    except OSError:
        kept = "-"
    return _m("store.config_unreadable", "this PC's settings file can't be read: {path}. Its athletes aren't listed and AI "
              "access is off. The plans aren't touched. A copy is kept beside it ({copy}). Close the app and repair the "
              "file, or start the app again and choose your plan's folder to begin a new list.", path=str(path), copy=kept)


def check_config(cfg_dir: Optional[Path] = None) -> None:
    """Refuse (409) a change of ``config.json`` while it can't be read: saving would erase the athletes list."""
    path = Path(cfg_dir or config_dir()) / CONFIG_FILE
    if _config(path) is None:
        raise ChangeConflictError(_m("store.config_not_changed", "nothing was saved: this PC's settings file can't be read "
                                     "({path}). Close the app and repair it, or start the app again and choose your "
                                     "plan's folder to begin a new list.", path=str(path)), detail={"config": "unreadable"})


def write_config(cfg_dir: Path, data: Dict[str, Any]) -> None:
    """Write ``config.json``. A damaged one is copied aside first (``OSError`` when it can't be, and nothing is written)."""
    path = Path(cfg_dir) / CONFIG_FILE
    if _config(path) is None:
        _keep_unreadable(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    atomic_write(path, (json.dumps(data, ensure_ascii=False, indent=1) + "\n").encode("utf-8"))


def _inside(child: Path, parent: Path) -> bool:
    try:
        child.resolve().relative_to(parent.resolve())
        return True
    except ValueError:
        return False


def prepare_data_folder(folder: Union[str, Path]) -> Path:
    """Create the data folder and its ``backups/`` and ``exports/`` sub-folders. Refuses a folder inside the app
    folder (the app folder is shared and replaced on upgrade; personal data never goes there)."""
    folder = Path(folder).expanduser()
    if not folder.is_absolute():
        raise StoreError(_m("store.folder_not_absolute", "the data folder must be an absolute path"))
    if _inside(folder, APP_DIR):
        raise StoreError(_m("store.folder_in_app", "choose a data folder outside the app folder (the app folder holds no "
                            "personal data)"))
    for p in (folder, folder / BACKUP_DIR, folder / EXPORTS_DIR):
        p.mkdir(parents=True, exist_ok=True)
    return folder


def same_folder(a: Union[str, Path], b: Union[str, Path]) -> bool:
    """Two spellings of one folder (case-insensitive on Windows; ``..`` and separators normalised)."""
    return os.path.normcase(os.path.normpath(str(a))) == os.path.normcase(os.path.normpath(str(b)))


# --------------------------------------------------------------------------- the lock file (architecture.md#the-lock)
@dataclass
class LockInfo:
    host: str = ""
    user: str = ""
    pid: int = 0
    session: str = ""
    app_version: str = ""
    opened_at: str = ""
    heartbeat_at: str = ""


@dataclass
class LockStatus:
    """``state``: "free" (no lock file), "ours" (same session), "stale" (old heartbeat, unreadable file, or same
    host with a dead process: ``silent`` then says it may be taken without asking), "held" (another live holder)."""
    state: str
    holder: Optional[LockInfo] = None
    silent: bool = False
    reason: str = ""


def _pid_alive(pid: int) -> bool:
    if pid <= 0:
        return False
    if sys.platform.startswith("win"):
        import ctypes
        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        handle = kernel32.OpenProcess(0x1000, False, int(pid))       # PROCESS_QUERY_LIMITED_INFORMATION
        if not handle:
            return ctypes.get_last_error() == 5                      # access denied: it exists
        try:
            code = ctypes.c_ulong()
            ok = kernel32.GetExitCodeProcess(handle, ctypes.byref(code))
            return bool(ok) and code.value == 259                    # STILL_ACTIVE
        finally:
            kernel32.CloseHandle(handle)
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    return True


def _user_name() -> str:
    try:
        return getpass.getuser()
    except Exception:            # no login name available (services, odd environments)
        return os.environ.get("USERNAME") or os.environ.get("USER") or ""


class WorkspaceLock:
    """``<data folder>/workspace.lock``: one PC at a time edits (QoL-3). Primitives only: WP4 runs the heartbeat
    every ``HEARTBEAT_EVERY``, asks the user before taking over a held or stale lock, and turns the app read-only."""

    def __init__(self, folder: Union[str, Path], *, session: Optional[str] = None, host: Optional[str] = None,
                 user: Optional[str] = None, pid: Optional[int] = None, app_version: str = __version__,
                 clock: Optional[Callable[[], dt.datetime]] = None,
                 pid_alive: Optional[Callable[[int], bool]] = None):
        self.path = Path(folder) / LOCK_FILE
        self.session = session or secrets.token_hex(4)
        self.host = host if host is not None else socket.gethostname()
        self.user = user if user is not None else _user_name()
        self.pid = pid if pid is not None else os.getpid()
        self.app_version = app_version
        self.clock = clock or dt.datetime.now
        self.pid_alive = pid_alive or _pid_alive
        self._opened_at: Optional[str] = None
        #: We wrote the lock, and no other holder has been seen since: when the file is missing, something else removed it.
        self.held = False

    def read(self) -> Optional[LockInfo]:
        """The lock file's content; None when there is no lock. Raises ``ValueError`` for an unreadable file."""
        try:
            raw = self.path.read_text(encoding="utf-8-sig")
        except FileNotFoundError:
            return None
        data = json.loads(raw)
        if not isinstance(data, dict):
            raise ValueError("lock file is not an object")
        known = {f.name for f in dataclasses.fields(LockInfo)}
        info = LockInfo(**{k: v for k, v in data.items() if k in known})
        info.pid = int(info.pid or 0)
        return info

    def status(self) -> LockStatus:
        try:
            info = self.read()
        except (ValueError, TypeError) as e:
            return LockStatus("stale", None, silent=False, reason=_m("store.lock_unreadable", "unreadable lock file ({why})",
                                                                     why=str(e)))
        if info is None:
            return LockStatus("free")
        if info.session == self.session:
            return LockStatus("ours", info)
        self.held = False
        if info.host == self.host and info.pid and not self.pid_alive(info.pid):
            return LockStatus("stale", info, silent=True, reason="process gone")
        try:
            beat = dt.datetime.fromisoformat(info.heartbeat_at)
        except (TypeError, ValueError):
            return LockStatus("stale", info, reason="no valid heartbeat")
        if self.clock() - beat > STALE_AFTER:
            return LockStatus("stale", info, reason="heartbeat older than 10 minutes")
        return LockStatus("held", info)

    def is_ours(self) -> bool:
        return self.status().state == "ours"

    def _write(self) -> LockInfo:
        now = _now_text(self.clock())
        if self._opened_at is None:
            self._opened_at = now
        info = LockInfo(host=self.host, user=self.user, pid=self.pid, session=self.session,
                        app_version=self.app_version, opened_at=self._opened_at, heartbeat_at=now)
        atomic_write(self.path, (json.dumps(dataclasses.asdict(info), ensure_ascii=False) + "\n").encode("utf-8"))
        self.held = True
        return info

    def acquire(self) -> LockStatus:
        """Take the lock when nobody holds it, it is ours, or it is stale with a dead process on this host.
        Otherwise nothing is written and the status says who holds it (the UI asks: read-only or take over)."""
        st = self.status()
        if st.state in ("free", "ours") or (st.state == "stale" and st.silent):
            return LockStatus("ours", self._write())
        return st

    def take_over(self) -> LockInfo:
        """Write our lock whoever holds it (after the user confirmed; WP4 reloads the file first). Read back once: if a
        heartbeat of the old holder landed right after our write (it checked just before we wrote), write again; the
        old holder's next heartbeat then sees the lock is no longer its own."""
        self._opened_at = None
        info = self._write()
        if not self.is_ours():
            info = self._write()
        return info

    def heartbeat(self) -> bool:
        """Refresh ``heartbeat_at`` if the lock is ours; False = taken over (the app turns read-only).

        Check, write, read back: a take-over that lands between the check and the write is seen by the read back
        (False) when its write came last, and by the taker's own read back (``take_over``) when ours came last. The
        residual window (two writes within milliseconds, or a take-over on another PC that a sync client delivers
        after our heartbeat) is covered by the store, not the lock: every save first checks that ``workspace.json``
        hasn't changed on disk (409), so the two PCs can't overwrite each other's saves (architecture.md#the-lock,
        D-W75)."""
        if not self.is_ours():
            return False
        self._write()
        return self.is_ours()

    def release(self) -> bool:
        """Remove the lock on a clean shutdown, only if it is ours."""
        self.held = False
        if not self.is_ours():
            return False
        try:
            self.path.unlink()
        except FileNotFoundError:
            pass
        self._opened_at = None
        return True


# ----------------------------------------------------------------------------- change ops (architecture.md)
@dataclass
class Patch:
    """``path`` = a top-level key, then the item's id for collections. ``before``/``after`` are whole objects;
    None before = create, None after = delete. ``before`` is filled in by ``apply_change``."""
    path: Tuple[str, ...]
    before: Any = None
    after: Any = None

    def to_dict(self) -> Dict[str, Any]:
        return {"path": list(self.path), "before": self.before, "after": self.after}


@dataclass
class ChangeOp:
    """``unfreeze``: the op is the explicit Unfreeze of a frozen day (``POST /api/calendar/{id}/unfreeze``). It is the
    only thing that lets a user patch clear ``frozen``; its undo, and a redo, put the freeze fields back through the
    same flag (D-W39, D-W79). ``link``: the op is the user's own link, unlink or "not done" of a session's completed
    activity (QoL-18, D-W266): it is the only user change that may write ``actual``, also on a frozen day."""
    label: str
    patches: List[Patch] = field(default_factory=list)
    unfreeze: bool = False
    link: bool = False

    @classmethod
    def from_any(cls, op: Union["ChangeOp", Dict[str, Any]]) -> "ChangeOp":
        if isinstance(op, ChangeOp):
            return op
        if not isinstance(op, dict) or not isinstance(op.get("patches"), list):
            raise InvalidChangeError("an op is {label, patches: [...]}")
        patches = []
        for p in op["patches"]:
            if isinstance(p, Patch):
                patches.append(p)
            elif isinstance(p, dict) and isinstance(p.get("path"), (list, tuple)):
                patches.append(Patch(tuple(str(x) for x in p["path"]), p.get("before"), p.get("after")))
            else:
                raise InvalidChangeError(f"bad patch {p!r}")
        return cls(str(op.get("label") or "Change"), patches, bool(op.get("unfreeze")), bool(op.get("link")))

    def inverse(self) -> "ChangeOp":
        """Same patches in reverse order with before and after swapped (and the same ``unfreeze`` flag: an inverse
        carrying the old ``frozen: false`` counts as an Unfreeze only when the recorded change was one)."""
        return ChangeOp(self.label, [Patch(p.path, p.after, p.before) for p in reversed(self.patches)], self.unfreeze,
                        self.link)

    def to_dict(self) -> Dict[str, Any]:
        out: Dict[str, Any] = {"label": self.label, "patches": [p.to_dict() for p in self.patches]}
        if self.unfreeze:
            out["unfreeze"] = True
        if self.link:
            out["link"] = True
        return out


@dataclass
class ChangeResult:
    etag: str
    change_id: Optional[str]                      # None = nothing changed (no-op: not saved, not recorded)
    issues: List[Dict[str, Any]] = field(default_factory=list)
    touched: List[List[str]] = field(default_factory=list)
    saved: bool = False
    backup: Optional[str] = None                  # the backup taken before this save, if any


@dataclass
class ChangeRecord:
    id: str
    at: str
    label: str
    origin: str
    op: ChangeOp
    inverse: ChangeOp
    undone: bool = False
    actor: str = "app"                            # QoL-22 (D-W276): "app" or "ai" (the MCP server's batch)
    garmin_writes: int = 0                        # WP18a review 4: the store's count of Garmin writes when it was made

    def row(self) -> Dict[str, Any]:
        return {"id": self.id, "time": self.at, "label": self.label, "origin": self.origin, "undone": self.undone,
                "touched": [list(p.path) for p in self.op.patches], "actor": self.actor}


@dataclass
class ChangeCheck:
    """``Store.check_change``: the workspace a change would give (canonical data and model) and the patches it would
    write (``before`` filled in, items in their canonical form; empty when nothing would change)."""
    data: Dict[str, Any]
    workspace: M.Workspace
    patches: List[Patch]


def _plain(x: Any) -> Any:
    """Model objects -> plain JSON values (a deep copy that is guaranteed JSON-serialisable)."""
    if dataclasses.is_dataclass(x) and not isinstance(x, type):
        x = M.to_dict(x)
    return json.loads(json.dumps(x, ensure_ascii=False))


def _locate(path: Sequence[str]) -> Tuple[str, Optional[str]]:
    if not path:
        raise InvalidChangeError("empty patch path")
    top = path[0]
    if top in M.SINGLETONS:
        if len(path) != 1:
            raise InvalidChangeError(f"'{top}' is replaced as a whole: path must be ['{top}']")
        return top, None
    if top in M.COLLECTIONS:
        if len(path) != 2 or not path[1]:
            raise InvalidChangeError(f"path must be ['{top}', <{M.COLLECTIONS[top][0]}>]")
        return top, str(path[1])
    raise InvalidChangeError(f"unknown path {list(path)}")


def get_item(data: Dict[str, Any], path: Sequence[str]) -> Any:
    top, key = _locate(path)
    if key is None:
        return data.get(top)
    kf = M.COLLECTIONS[top][0]
    return next((it for it in data.get(top) or [] if isinstance(it, dict) and it.get(kf) == key), None)


def set_item(data: Dict[str, Any], path: Sequence[str], value: Any) -> None:
    top, key = _locate(path)
    if key is None:
        if value is None and top in M.OPTIONAL_SINGLETONS:       # QoL-21: google_calendar may be left out
            data.pop(top, None)
            return
        if value is None:
            raise InvalidChangeError(f"'{top}' can't be deleted")
        data[top] = value
        return
    kf = M.COLLECTIONS[top][0]
    lst = data.setdefault(top, [])
    idx = next((i for i, it in enumerate(lst) if isinstance(it, dict) and it.get(kf) == key), None)
    if value is None:
        if idx is not None:
            del lst[idx]
        return
    if value.get(kf) != key:
        raise InvalidChangeError(f"{top}: the item's {kf} '{value.get(kf)}' doesn't match its path '{key}'")
    if idx is None:
        lst.append(value)
    else:
        lst[idx] = value


def compute_change(data: Dict[str, Any], op: ChangeOp, *, origin: str, today: Optional[dt.date],
                   record: bool = True, pushed_since: bool = False) -> Tuple[Dict[str, Any], Optional[M.Workspace],
                                                                             List[Patch]]:
    """The patch steps of one change on canonical workspace data, pure (no lock, etag, disk, backup or log): each
    item's structure and canonical form, the frozen guard of a user patch (architecture.md#frozen-past-days), the QoL-16
    profile rule of an undo, the schema's rules (D-W70), then the workspace's own structure. Returns the new canonical
    data, its model and the patches really applied (``before`` filled in); no patches (and the same data, model None)
    when nothing changes. ``Store`` writes through it; the batch (QoL-22) runs it on a working copy and
    ``Store.check_change`` previews with it. ``record`` False = an undo or redo. ``pushed_since`` (an undo or redo
    only): Garmin was pushed since the change was made, so a session it brings back (absent, then present again) comes
    back without its Garmin link: that push made Garmin match a plan without it, and the old link would claim a run
    Garmin no longer has (WP18a review 4). It counts as "not on Garmin yet" and the next push sends it again."""
    new = copy.deepcopy(data)
    done: List[Patch] = []
    problems: List[Dict[str, Any]] = []
    for p in op.patches:
        top, key = _locate(p.path)
        cur = get_item(new, p.path)
        after = None if p.after is None else _plain(p.after)
        if after is not None:
            if not isinstance(after, dict):
                raise InvalidChangeError(f"{list(p.path)}: expected an object")
            try:
                after = M.to_dict(M.item_from_dict(top, after))      # structure + canonical item form
            except ValueError as e:
                raise InvalidChangeError(f"{list(p.path)}: {e}") from None
            if pushed_since and not record and top == "calendar" and cur is None and after.get("garmin"):
                after = dict(after, garmin=None)
        # Undo / redo put back exactly what the change found when nothing touched the item since (its state is
        # the recorded one): that really reverts an Unfreeze or a day frozen on a past date (D-W71). Otherwise
        # (e.g. the day froze at midnight in between) the frozen rules apply as to any user patch.
        exact = not record and _plain(cur) == _plain(p.before)
        if origin == "user" and top == "profile" and not record and not exact:
            # QoL-16 (D-W284): only the fold changes the profile outside the undo history
            msg = (_m("store.pace_change_taken_effect", "this pace change has taken effect: delete it or type the old paces")
                   if _undoes_paces(cur, p.after) else
                   _m("store.new_values_taken_effect", "these new values have taken effect: delete them or type the old "
                      "ones"))
            raise PaceChangeTakenEffectError(msg, issues=[{"severity": "error", "where": {
                "kind": "profile", "id": None, "field": "history"}, "message": msg, **msg.payload()}])
        if origin == "user" and top == "calendar" and not exact:
            after = _frozen_guard(cur, after, key, today, op.unfreeze, op.link, record)
            if after is not None:
                after = M.to_dict(M.item_from_dict(top, after))
        if origin == "user" and top == "garmin_sync" and op.link and after is not None:
            # a link / unlink writes (and its undo / redo puts back) only ``activities_unlinked``: the account, the last
            # push and the last read day a system change wrote since stay as they are (D-W248)
            after = _link_sync_guard(cur, after, cur if p.before is None else _plain(p.before))
            after = M.to_dict(M.item_from_dict(top, after))
        if after == cur:
            continue
        if after is not None:                                         # the schema's rules (D-W70)
            errs = schema_check.item_errors(top, after, M.COLLECTIONS[top][1].SCHEMA_DEF if top in M.COLLECTIONS
                                            else M.SINGLETONS[top].SCHEMA_DEF)
            problems += schema_check.as_issues(top, key, errs)
        set_item(new, p.path, after)
        done.append(Patch(tuple(p.path), copy.deepcopy(cur), copy.deepcopy(after)))
    if problems:
        first = problems[0]["message"]
        more = _m("store.more", " (+{count} more)", count=len(problems) - 1) if len(problems) > 1 else ""
        raise InvalidChangeError(_m("store.breaks_rules", "the change breaks the workspace rules: {first}{more}",
                                    first=first, more=more), issues=problems)
    if not done:
        return data, None, []
    try:
        ws = M.load_workspace(new)
    except ValueError as e:
        raise InvalidChangeError(_m("store.breaks_structure", "the change breaks the workspace structure: {why}",
                                    why=messages.text_of(e))) from None
    out = M.canonical(M.dump_workspace(ws))
    if out == data:
        return data, None, []
    return out, ws, done


def _undoes_paces(cur: Any, after: Any) -> bool:
    """Whether the dated changes ``cur`` has applied and ``after`` (the profile an undo puts back) hasn't set a pace: the
    message's words (``is_pace_change``). True when there is none to tell."""
    def applied(p: Any) -> Dict[str, Any]:
        return {c.get("from"): c for c in (_plain(p) or {}).get("history") or [] if c.get("applied")}
    had, has = applied(cur), applied(after)
    taken = [c for k, c in had.items() if k not in has]
    return not taken or any(is_pace_change(M.from_dict(M.ProfileChange, c)) for c in taken)


def diff_op(before: Dict[str, Any], after: Dict[str, Any], label: str) -> ChangeOp:
    """One op turning workspace dict ``before`` into ``after`` (e.g. an import into an existing workspace)."""
    patches: List[Patch] = []
    for top in M.SINGLETONS:
        if before.get(top) != after.get(top):
            patches.append(Patch((top,), before.get(top), after.get(top)))
    for top, (kf, _) in M.COLLECTIONS.items():
        old = {it[kf]: it for it in before.get(top) or []}
        new = {it[kf]: it for it in after.get(top) or []}
        for k in sorted(set(old) | set(new)):
            if old.get(k) != new.get(k):
                patches.append(Patch((top, k), old.get(k), new.get(k)))
    return ChangeOp(label, patches)


def _past_freeze(after: Dict[str, Any], today: Optional[dt.date]) -> bool:
    """A user patch may write a frozen entry only for a date before today, with its snapshot (D-W71: a day created on
    or moved onto a past date freezes at once; the API computes the snapshot)."""
    if not after.get("frozen"):
        return False
    try:
        past = today is not None and dt.date.fromisoformat(str(after.get("date"))) < today
    except ValueError:
        past = False
    return bool(past and after.get("frozen") is True and after.get("frozen_snapshot"))


LINK_SYNC_FIELDS = ("activities_unlinked", "hr_marks")


def _link_sync_guard(cur: Optional[Dict[str, Any]], after: Dict[str, Any],
                     before: Optional[Dict[str, Any]]) -> Dict[str, Any]:
    """QoL-18 review: a link op's patch of ``garmin_sync`` (a singleton, replaced as a whole) changes only the
    ``LINK_SYNC_FIELDS`` it really changes (``before`` -> ``after``; ``before`` is the current value when the patch was
    built from it): ``activities_unlinked`` for a link, unlink or "not done", ``hr_marks`` for a max HR mark (D-W345).
    Every other field keeps its current value, so an undo or a redo never rolls back what a read, a push or the other
    kind of user change recorded in between."""
    changed = [k for k in LINK_SYNC_FIELDS if (before or {}).get(k) != after.get(k)]
    out = {k: v for k, v in (cur or {}).items() if k not in changed}
    out.update({k: after[k] for k in changed if after.get(k) is not None})
    return out


def _moved_actual(actual: Dict[str, Any], old_date: Any, new_date: Any) -> Optional[Dict[str, Any]]:
    """Fix pack 2 m13: the link of a session moved from ``old_date`` to ``new_date``. Its ``shift_days`` is counted again
    from the run's own day; a run more than 3 days from the new day (the manual-link limit, ``matching.MANUAL_SHIFT``,
    and the schema's ``shift_days`` range) is no link any more: None, the session is open and the run an extra. "Not
    done" and an unreadable date are kept as they are."""
    from alex.matching import MANUAL_SHIFT
    if not actual.get("activity_id") or actual.get("match") == "none":
        return actual
    try:
        old = dt.date.fromisoformat(str(old_date))
        new = dt.date.fromisoformat(str(new_date))
        start = actual.get("start_time")
        day = dt.date.fromisoformat(start[:10]) if isinstance(start, str) and len(start) >= 10 else             old + dt.timedelta(days=int(actual.get("shift_days") or 0))
    except (TypeError, ValueError):
        return actual
    shift = (day - new).days
    if abs(shift) > MANUAL_SHIFT:
        return None
    return dict(actual, shift_days=shift)


def _frozen_guard(cur: Optional[Dict[str, Any]], after: Optional[Dict[str, Any]],
                  entry_id: str, today: Optional[dt.date] = None, unfreeze: bool = False,
                  link: bool = False, record: bool = True) -> Optional[Dict[str, Any]]:
    """architecture.md#frozen-past-days for a user patch on one calendar entry. Returns the ``after`` to apply: system
    fields (``garmin``, ``actual``) and the freeze fields are kept as they are now, so an undo never resets them; the
    freeze changes a user makes are the explicit "Unfreeze" (``unfreeze``: the op is one; frozen -> false, snapshot
    dropped; a patch that merely carries ``frozen: false`` never unfreezes, D-W79) and freezing a day that is created
    on, or moved onto, a date before ``today`` (D-W71). It also says whether a past day is ``corrected`` (D-W535), whatever
    the patch says; an undo or redo (``record`` False) puts back what it was. Raises FrozenEntryError."""
    from alex.freeze import corrected

    def issue(msg: str) -> List[Dict[str, Any]]:
        return [{"severity": "error", "where": {"kind": "calendar", "id": entry_id, "field": None}, "message": msg,
                 **messages.payload(msg)}]

    if cur is None:
        if after is not None and (after.get("frozen") or after.get("frozen_snapshot")) and not _past_freeze(after, today):
            raise InvalidChangeError("a new calendar entry can only be frozen when it is dated before today, with its "
                                     "snapshot (the freeze pass and the calendar endpoints do that)")
        return {k: v for k, v in after.items() if k != "corrected"} if after and record else after
    if after is None:
        if cur.get("frozen"):
            msg = _m("store.frozen_delete", "past days are frozen: unfreeze the day before deleting it")
            raise FrozenEntryError(msg, issues=issue(msg))
        return None
    out = dict(after)
    if cur.get("frozen"):
        ignore = set(FROZEN_EDITABLE) | set(SYSTEM_FIELDS) | set(FREEZE_FIELDS)
        changed = sorted(k for k in set(cur) | set(after) if k not in ignore and cur.get(k) != after.get(k))
        # D-W88: the catch-up move is an Unfreeze that also moves the day, in one change (the explicit unfreeze op
        # whose result isn't frozen); every other write of a frozen day keeps the rule
        if changed and not (unfreeze and after.get("frozen") is False):
            msg = _m("store.frozen_edit", "past days are frozen: only {editable} can change (not {changed})",
                     editable=", ".join(FROZEN_EDITABLE), changed=", ".join(changed))
            raise FrozenEntryError(msg, issues=issue(msg))
        unfreeze = unfreeze and after.get("frozen") is False
    else:
        unfreeze = False
    for k in SYSTEM_FIELDS:
        if link and k == "actual":                  # the user's own link / unlink / "not done" (D-W266)
            if after.get("actual") is None:
                out.pop("actual", None)
            continue
        out[k] = cur.get(k)
    if after.get("sport") != cur.get("sport") and (cur.get("garmin") or {}).get("pushed_snapshot"):
        # another sport now: the size of what was sent says nothing of it any more (``freeze.sent_snapshot``)
        sent = {k: v for k, v in cur["garmin"]["pushed_snapshot"].items() if k not in ("duration_s", "est_km")}
        out["garmin"] = dict(cur["garmin"], pushed_snapshot=sent)
    if not link and after.get("date") != cur.get("date") and out.get("actual") is not None:
        moved = _moved_actual(out["actual"], cur.get("date"), after.get("date"))
        if moved is None:
            out.pop("actual", None)
        else:
            out["actual"] = moved
    if after.get("corrected") if not record and not cur.get("frozen") else corrected(cur, after, today):
        out["corrected"] = True
    else:
        out.pop("corrected", None)
    if not cur.get("frozen") and after.get("date") != cur.get("date") and _past_freeze(after, today):
        return out                                  # moved onto a past date: frozen at once, with its snapshot
    if unfreeze or not cur.get("frozen"):
        out["frozen"] = False
        out.pop("frozen_snapshot", None)
        if not unfreeze and cur.get("frozen_snapshot") is not None:      # not frozen but carries a snapshot: keep
            out["frozen_snapshot"] = cur["frozen_snapshot"]
    else:
        out["frozen"] = True
        if cur.get("frozen_snapshot") is not None:
            out["frozen_snapshot"] = cur["frozen_snapshot"]
        else:
            out.pop("frozen_snapshot", None)
    return out


# ----------------------------------------------------------------------------- backups
@dataclass
class BackupInfo:
    name: str
    created: str
    reason: str
    size: int


def _backup_sort_key(name: str) -> Tuple[str, str, int]:
    m = _BACKUP_NAME.match(name)
    return (m.group(1), m.group(2), int(m.group(3) or 1)) if m else ("", "", 0)


# ----------------------------------------------------------------------------- the store
Validator = Callable[[M.Workspace], List[Dict[str, Any]]]
Hook = Callable[["Store", ChangeResult], None]


class Store:
    """One data folder's workspace. Thread-safe (one in-process lock around every read-modify-write).

    ``lock``: a ``WorkspaceLock``; when given, every write first checks it is ours (else ``LockedError``, 423).
    ``validator``: rule checks run after each change (WP3's ``alex/validate.py``); they never block saving.
    ``hooks``: run after each saved change (e.g. the ``.ics`` auto-export); a failing hook adds a warning.
    ``clock``: local "now" (tests pass a fake one)."""

    def __init__(self, folder: Union[str, Path], *, lock: Optional[WorkspaceLock] = None,
                 validator: Optional[Validator] = None, hooks: Iterable[Hook] = (),
                 clock: Optional[Callable[[], dt.datetime]] = None):
        self.folder = Path(folder)
        self.path = self.folder / WORKSPACE_FILE
        self.backup_dir = self.folder / BACKUP_DIR
        self.lock = lock
        self.validator = validator
        self.hooks: List[Hook] = list(hooks)
        self.clock = clock or dt.datetime.now
        self._mutex = threading.RLock()
        self._data: Optional[Dict[str, Any]] = None
        self._ws: Optional[M.Workspace] = None
        self._etag = ""
        #: etags a client may still send in If-Match: the current one plus those it replaced by system changes only
        #: (the freeze pass after midnight must not answer the next user write with a false "changed elsewhere", D-W72)
        self._valid_etags: List[str] = []
        #: the profile the holder of such an etag has, when a system change (a pace change that took effect) replaced it
        self._profile_seen: Dict[str, Dict[str, Any]] = {}
        self._disk: Optional[DiskState] = None
        #: a file of an older schema loaded without our lock: the versions it went through, in memory only; the first save
        #: backs the file up and writes the new shape
        self._upgraded: List[int] = []
        self._undo: Deque[ChangeRecord] = deque(maxlen=UNDO_DEPTH)
        self._redo: Deque[ChangeRecord] = deque(maxlen=UNDO_DEPTH)
        self._log: Deque[ChangeRecord] = deque(maxlen=LOG_DEPTH)
        self._seq = 0
        self._garmin_writes = 0                    # WP18a review 4: Garmin changed by this session (note_garmin_write)
        #: Fix pack 2 (R8): the latest non-system write of this session (a change, or an undo / redo of one), who made it
        #: and a counter, so a window tells an undo of Claude's change from Claude's change (an undo adds no row, fix 7)
        self._last: Optional[Tuple[ChangeRecord, str, str]] = None
        self._events = 0
        self._last_backup_at: Optional[dt.datetime] = None
        latest = self.list_backups()
        if latest:
            try:
                self._last_backup_at = dt.datetime.fromisoformat(latest[0].created)
            except ValueError:
                pass

    @classmethod
    def open(cls, folder: Union[str, Path], **kw: Any) -> "Store":
        store = cls(folder, **kw)
        store.load()
        return store

    # ------------------------------------------------------------------ state
    @property
    def loaded(self) -> bool:
        return self._data is not None

    @property
    def etag(self) -> str:
        return self._etag

    def exists(self) -> bool:
        return self.path.exists()

    def workspace(self) -> M.Workspace:
        """A copy of the current workspace (edit it, then save through ``apply_change``)."""
        with self._mutex:
            self._require_loaded()
            return copy.deepcopy(self._ws)

    def data(self) -> Dict[str, Any]:
        """A copy of the current workspace as canonical plain JSON values."""
        with self._mutex:
            self._require_loaded()
            return copy.deepcopy(self._data)

    def _require_loaded(self) -> None:
        if self._data is None:
            raise StoreError(_m("store.not_loaded", "the workspace isn't loaded"))

    def _set_state(self, data: Dict[str, Any], ws: M.Workspace, raw: bytes, system: bool = False) -> None:
        was = self._data.get("profile") if system and self._data is not None else None
        self._data, self._ws, self._etag = data, ws, etag_of(raw, self.folder)
        if not system:
            self._profile_seen = {}
        elif was != data.get("profile"):
            self._profile_seen = {**{t: was for t in self._valid_etags}, **self._profile_seen}
        self._valid_etags = (self._valid_etags + [self._etag])[-20:] if system else [self._etag]
        self._disk = disk_state(self.path)
        self._upgraded = []

    def etag_matches(self, if_match: Optional[str]) -> bool:
        """``If-Match`` check: the current etag, or one that only system changes (freeze pass, push links) replaced
        since (D-W72). None (no header) matches."""
        if if_match is None:
            return True
        tag = re.sub(r'^(W/)?"?|"?$', "", if_match.strip())
        return tag in self._valid_etags

    def profile_seen(self, if_match: Optional[str]) -> Optional[Dict[str, Any]]:
        """The profile as the client of this ``If-Match`` knows it, when a system change has replaced it since; else
        None. A write of the whole profile takes that change over (``ops.profile_rebased``) instead of undoing it."""
        tag = re.sub(r'^(W/)?"?|"?$', "", (if_match or "").strip())
        return copy.deepcopy(self._profile_seen.get(tag))

    def hold(self) -> Any:
        """The store's lock, for a caller that reads, decides and writes with nothing in between (``with store.hold():``)."""
        return self._mutex

    def clear_history(self) -> None:
        with self._mutex:
            self._undo.clear()
            self._redo.clear()

    # ------------------------------------------------------------------ load / create / reload
    def load(self) -> M.Workspace:
        """Read ``workspace.json``. A file from an older schema is backed up, migrated and saved; when another PC holds
        the lock nothing is written (it goes on with the file as it is): the first save here does it. A file that
        can't be used is refused (``CorruptWorkspaceError``) and left untouched, as are the backups."""
        with self._mutex:
            if not self.path.exists():
                raise WorkspaceMissingError(_m("store.no_workspace", "no {file} in {folder}", file=WORKSPACE_FILE,
                                               folder=str(self.folder)))
            raw = self.path.read_bytes()
            try:
                ws, data, steps = M.parse_workspace(raw)
            except M.NewerSchemaError as e:          # D-W281: never point at an older backup (it would lose data)
                raise CorruptWorkspaceError(_m(
                    "store.newer_schema", "{file} was written by a newer version of {app} (schema {found}; this version "
                    "reads {reads}). Update the app on this PC to open it. The file was left as it is; restoring an "
                    "older backup over it would lose what the newer version saved.", file=WORKSPACE_FILE, app=APP_NAME,
                    found=str(e.found), reads=str(e.reads)), cause=str(e)) from None
            except (ValueError, UnicodeDecodeError) as e:
                good = self.latest_good_backup()
                where = (_m("store.good_backup", "the newest good backup is {path}; restore it from Settings → Backups",
                            path=f"{BACKUP_DIR}/{good}") if good else
                         _m("store.no_good_backup", "there is no readable backup"))
                raise CorruptWorkspaceError(_m("store.unreadable", "{file} can't be read ({why}). It was left as it is; "
                                               "{where}.", file=WORKSPACE_FILE, why=str(e), where=where),
                                            backup=good, cause=str(e)) from None
            ours = self.lock is None or self.lock.is_ours()
            if steps and ours:
                self._write_backup(raw, f"{REASON_MIGRATION} to schema {steps[-1]}")
                raw = M.dumps(data).encode("utf-8")
                atomic_write(self.path, raw)
            self._set_state(data, ws, raw)
            self._upgraded = [] if ours else steps
            self.clear_history()
            return copy.deepcopy(ws)

    def reload(self) -> M.Workspace:
        """``POST /api/workspace/reload``: read the file again (the other PC's last save wins); clears undo."""
        return self.load()

    def create(self, ws: Union[M.Workspace, Dict[str, Any]]) -> ChangeResult:
        """Write the first ``workspace.json`` of an empty data folder (the setup page's new workspace)."""
        with self._mutex:
            if self.path.exists():
                raise ChangeConflictError(_m("store.workspace_exists", "{file} already exists in {folder}",
                                             file=WORKSPACE_FILE, folder=str(self.folder)))
            self._check_lock()
            data = _plain(ws)
            try:
                wso = M.load_workspace(M.migrate(data)[0])
            except ValueError as e:
                raise InvalidChangeError(_m("store.not_valid", "not a valid workspace: {why}",
                                            why=messages.text_of(e))) from None
            data = M.canonical(M.dump_workspace(wso))
            errs = schema_check.workspace_errors(data)
            if errs:
                issues = schema_check.as_issues("workspace", None, errs)
                raise InvalidChangeError(_m("store.not_valid", "not a valid workspace: {why}", why=issues[0]["message"]),
                                         issues=issues)
            raw = M.dumps(data).encode("utf-8")
            for p in (self.folder, self.folder / BACKUP_DIR, self.folder / EXPORTS_DIR):
                p.mkdir(parents=True, exist_ok=True)
            atomic_write(self.path, raw)
            self._set_state(data, wso, raw)
            self.clear_history()
            return ChangeResult(etag=self._etag, change_id=None, saved=True)

    # ------------------------------------------------------------------ concurrency checks
    def lock_status(self) -> LockStatus:
        """The lock as it is now. A lock file of ours that disappeared (a clean-up, a sync client) is written again, as
        long as ``workspace.json`` is the one we know: nobody else has been there."""
        with self._mutex:
            st = self.lock.status()
            if st.state == "free" and self.lock.held and self.loaded and not self.changed_on_disk():
                st = self.lock.acquire()
            return st

    def _check_lock(self) -> None:
        if self.lock is None:
            return
        st = self.lock_status()
        if st.state != "ours":
            holder = dataclasses.asdict(st.holder) if st.holder else None
            raise LockedError(_m("store.locked", "the workspace is open read-only here (the lock is held elsewhere)"),
                              detail={"holder": holder, "lock": st.state})

    def changed_on_disk(self) -> bool:
        """True when ``workspace.json`` differs from what this store last loaded or saved (content, not just mtime)."""
        with self._mutex:
            if self._disk is None:
                return self.path.exists()
            try:
                st = os.stat(self.path)
            except FileNotFoundError:
                return True
            if st.st_size == self._disk.size and st.st_mtime_ns == self._disk.mtime_ns:
                return False
            cur = disk_state(self.path)
            if cur is None or cur.sha256 != self._disk.sha256:
                return True
            self._disk = cur                    # touched (e.g. by a sync client) but the same content
            return False

    def conflict_copies(self) -> List[str]:
        return conflict_copies(self.folder)

    def _check_writable(self, if_match: Optional[str]) -> None:
        self._require_loaded()
        self._check_lock()
        if not self.etag_matches(if_match):
            raise ChangeConflictError(_m("store.stale_etag", "the workspace changed since it was read (stale etag): reload"),
                                      detail={"etag": self._etag})
        if self.changed_on_disk():
            raise ChangeConflictError(_m("store.changed_on_disk", "the workspace changed on disk (another PC or a "
                                         "restore): reload"),
                                      detail={"changed_on_disk": True})

    # ------------------------------------------------------------------ the write path
    def apply_change(self, op: Union[ChangeOp, Dict[str, Any]], *, if_match: Optional[str] = None,
                     origin: str = "user", backup: Optional[str] = None, actor: str = ACTOR_APP) -> ChangeResult:
        """The only way the workspace changes (architecture.md#one-write-path). ``origin``: "user" (frozen rules,
        undoable), "import" (an import or restore-like replacement: undoable, no frozen rules), "system" (freeze pass,
        push links: saved and logged, not undoable). ``backup``: a reason to back up first (risky actions, D-W19).
        ``actor`` (QoL-22, D-W276): who asked, ``app`` or ``ai``; a label in the change log, never a permission."""
        if actor not in ACTORS:
            raise InvalidChangeError(f"unknown actor '{actor}'")
        with self._mutex:
            return self._apply(ChangeOp.from_any(op), origin=origin, if_match=if_match, backup=backup, record=True,
                               actor=actor)

    def apply_built(self, label: str, build: Callable[[M.Workspace], List[Patch]], *,
                    origin: str = "system") -> Optional[ChangeResult]:
        """A change whose patches are made from the workspace as it is now, under the store's lock, with no ``If-Match``
        (the push links, after minutes of Garmin calls: an edit saved meanwhile is kept, not refused). The lock (423)
        and a change on disk (409) still refuse it. None when ``build`` returns no patches."""
        with self._mutex:
            self._require_loaded()
            patches = build(copy.deepcopy(self._ws))
            if not patches:
                return None
            return self._apply(ChangeOp(label, list(patches)), origin=origin, if_match=None, backup=None, record=True)

    def check_change(self, op: Union[ChangeOp, Dict[str, Any]], *, origin: str = "user") -> "ChangeCheck":
        """QoL-22 (D-W273): what ``apply_change`` would write, without writing: the same patch steps (structure, the
        frozen guard, the schema's rules) on the workspace as it is now, but no lock or etag check (a preview is a
        read: it works in a read-only window), no backup, no disk write, no log. Raises what ``apply_change`` raises
        for those steps."""
        with self._mutex:
            self._require_loaded()
            if origin not in ORIGINS:
                raise InvalidChangeError(f"unknown origin '{origin}'")
            data, ws, done = compute_change(self._data, ChangeOp.from_any(op), origin=origin,
                                            today=self.clock().date())
            return ChangeCheck(data=data, workspace=ws if ws is not None else copy.deepcopy(self._ws), patches=done)

    def note_garmin_write(self) -> None:
        """WP18a review 4: a push, prune, remove or delete has just changed Garmin (whether or not it changed a link). An
        undo or redo that brings back a session made before it drops that session's Garmin link (``compute_change``)."""
        with self._mutex:
            self._garmin_writes += 1

    def _pushed_since(self, rec: ChangeRecord) -> bool:
        """Whether Garmin was changed (``note_garmin_write``) since ``rec`` was made."""
        return self._garmin_writes > rec.garmin_writes

    def _apply(self, op: ChangeOp, *, origin: str, if_match: Optional[str], backup: Optional[str],
               record: bool, actor: str = ACTOR_APP, redoing: Optional[ChangeRecord] = None) -> ChangeResult:
        """``redoing``: the logged change this write undoes or redoes (Fix pack 1): it is written and saved like any
        change, but adds no row to the log and no id of its own; its result carries the original change's id."""
        if origin not in ORIGINS:
            raise InvalidChangeError(f"unknown origin '{origin}'")
        self._check_writable(if_match)
        data, ws, done = compute_change(self._data, op, origin=origin, today=self.clock().date(), record=record,
                                        pushed_since=redoing is not None and self._pushed_since(redoing))
        if not done:
            return ChangeResult(etag=self._etag, change_id=None)
        issues = self._validate(ws)
        reason = backup or (REASON_BULK if len(done) > BULK_PATCHES else None)
        backup_name = self._before_save(reason)
        raw = M.dumps(data).encode("utf-8")
        atomic_write(self.path, raw)
        self._set_state(data, ws, raw, system=origin == "system")
        if redoing is not None:
            change_id = redoing.id
        else:
            self._seq += 1
            change_id = f"ch_{self._seq:04d}_{secrets.token_hex(3)}"
            applied = ChangeOp(op.label, done, op.unfreeze, op.link)
            rec = ChangeRecord(id=change_id, at=_now_text(self.clock()), label=op.label, origin=origin, op=applied,
                               inverse=applied.inverse(), actor=actor, garmin_writes=self._garmin_writes)
            self._log.append(rec)
            if record and origin != "system":
                self._undo.append(rec)
                self._redo.clear()
            if origin != "system":
                self._note(rec, "change", actor)
        result = ChangeResult(etag=self._etag, change_id=change_id, issues=issues,
                              touched=[list(p.path) for p in done], saved=True, backup=backup_name)
        for hook in self.hooks:
            try:
                hook(self, result)
            except Exception as e:          # a post-change hook (e.g. .ics export) never undoes a saved change
                text = _m("store.after_saving", "after saving: {why}", why=messages.text_of(e))
                result.issues.append({"severity": "warning", "where": {"kind": "settings", "id": None, "field": None},
                                      "message": text, **text.payload()})
        return result

    def _validate(self, ws: M.Workspace) -> List[Dict[str, Any]]:
        if self.validator is None:
            return []
        try:
            return [M.to_dict(i) if dataclasses.is_dataclass(i) else i for i in self.validator(ws)]
        except Exception as e:              # rule checks never block saving
            text = _m("store.validation_failed", "validation failed: {why}", why=str(e))
            return [{"severity": "warning", "where": {"kind": "settings", "id": None, "field": None},
                     "message": text, **text.payload()}]

    # ------------------------------------------------------------------ undo / redo / log
    def undo(self, *, if_match: Optional[str] = None, actor: str = ACTOR_APP) -> ChangeResult:
        """Apply the inverse of the last change through the same checks; it moves to the redo stack. ``actor``: who
        asked for the undo (``last_change``), not the change's own author."""
        with self._mutex:
            if not self._undo:
                raise NothingToUndoError(_m("store.nothing_to_undo", "nothing to undo"))
            rec = self._undo[-1]
            res = self._apply(rec.inverse, origin=rec.origin, if_match=if_match, backup=None, record=False,
                              actor=rec.actor, redoing=rec)
            self._undo.pop()
            rec.undone = True
            self._redo.append(rec)
            self._note(rec, "undo", actor)
            return res

    def redo(self, *, if_match: Optional[str] = None, actor: str = ACTOR_APP) -> ChangeResult:
        with self._mutex:
            if not self._redo:
                raise NothingToUndoError(_m("store.nothing_to_redo", "nothing to redo"))
            rec = self._redo[-1]
            res = self._apply(rec.op, origin=rec.origin, if_match=if_match, backup=None, record=False,
                              actor=rec.actor, redoing=rec)
            self._redo.pop()
            rec.undone = False
            self._undo.append(rec)
            self._note(rec, "redo", actor)
            return res

    def _note(self, rec: ChangeRecord, action: str, actor: str) -> None:
        self._events += 1
        self._last = (rec, action, actor if actor in ACTORS else ACTOR_APP)

    def last_change(self) -> Optional[Dict[str, Any]]:
        """Fix pack 2 (R8): the latest write of this session that isn't a system one: the change's row, plus
        ``action`` (change / undo / redo), ``action_by`` (who made that write: the change's author, or whoever undid or
        redid it) and ``event`` (a counter). None before the first one."""
        with self._mutex:
            if self._last is None:
                return None
            rec, action, actor = self._last
            return {**rec.row(), "action": action, "action_by": actor, "event": self._events}

    def next_undo_op(self) -> Optional[ChangeOp]:
        """The patches ``undo()`` would write next (a copy; None when there is nothing to undo): lets a caller refuse
        an undo before it runs (Fix pack 2, m6)."""
        with self._mutex:
            return copy.deepcopy(self._undo[-1].inverse) if self._undo else None

    def can_undo(self) -> bool:
        return bool(self._undo)

    def can_redo(self) -> bool:
        return bool(self._redo)

    def next_undo(self) -> Optional[Dict[str, Any]]:
        """The row (``ChangeRecord.row()``) of the change ``undo()`` would revert next; None when there is none (WP4)."""
        with self._mutex:
            return self._undo[-1].row() if self._undo else None

    def next_redo(self) -> Optional[Dict[str, Any]]:
        """The row of the change ``redo()`` would apply next; None when there is none (WP4)."""
        with self._mutex:
            return self._redo[-1].row() if self._redo else None

    def changes(self) -> List[Dict[str, Any]]:
        """``GET /api/changes``: this session's changes, oldest first."""
        with self._mutex:
            return [r.row() for r in self._log]

    # ------------------------------------------------------------------ backups (D-W19)
    def _index(self) -> Dict[str, Dict[str, Any]]:
        try:
            data = json.loads((self.backup_dir / BACKUP_INDEX).read_text(encoding="utf-8-sig"))
            return data if isinstance(data, dict) else {}
        except (FileNotFoundError, ValueError):
            return {}

    def list_backups(self) -> List[BackupInfo]:
        """Backups, newest first, with their reasons (Settings → Backups)."""
        try:
            files = [p for p in self.backup_dir.iterdir() if p.is_file() and _BACKUP_NAME.match(p.name)]
        except FileNotFoundError:
            return []
        index = self._index()
        out = []
        for p in sorted(files, key=lambda q: _backup_sort_key(q.name), reverse=True):
            meta = index.get(p.name) or {}
            m = _BACKUP_NAME.match(p.name)
            created = meta.get("created") or dt.datetime.strptime(m.group(1) + m.group(2), "%Y%m%d%H%M%S").isoformat()
            out.append(BackupInfo(name=p.name, created=created, reason=meta.get("reason") or "unknown",
                                  size=p.stat().st_size))
        return out

    def latest_good_backup(self) -> Optional[str]:
        """The newest backup that can be read and migrated (what a corrupted file should be restored from)."""
        for b in self.list_backups():
            try:
                M.parse_workspace((self.backup_dir / b.name).read_bytes())
                return b.name
            except (ValueError, UnicodeDecodeError, OSError):
                continue
        return None

    def _write_backup(self, raw: bytes, reason: str) -> str:
        now = self.clock()
        stem = f"workspace-{now:%Y%m%d-%H%M%S}"
        name, n = f"{stem}.json", 1
        self.backup_dir.mkdir(parents=True, exist_ok=True)
        while (self.backup_dir / name).exists():
            n += 1
            name = f"{stem}-{n}.json"
        atomic_write(self.backup_dir / name, raw)
        index = self._index()
        index[name] = {"reason": reason, "created": _now_text(now)}
        keep = sorted((n_ for n_ in os.listdir(self.backup_dir) if _BACKUP_NAME.match(n_)),
                      key=_backup_sort_key, reverse=True)
        for old in keep[MAX_BACKUPS:]:                 # retention: the 50 most recent are kept
            try:
                (self.backup_dir / old).unlink()
            except OSError:
                pass
            index.pop(old, None)
        index = {k: v for k, v in index.items() if k in keep[:MAX_BACKUPS]}
        atomic_write(self.backup_dir / BACKUP_INDEX,
                     (json.dumps(index, ensure_ascii=False, indent=1, sort_keys=True) + "\n").encode("utf-8"))
        self._last_backup_at = now
        return name

    def backup(self, reason: str) -> Optional[str]:
        """Back up the current file now (before a risky action). None when there is no file yet."""
        with self._mutex:
            if not self.path.exists():
                return None
            return self._write_backup(self.path.read_bytes(), reason)

    def _before_save(self, reason: Optional[str]) -> Optional[str]:
        if not self.path.exists():
            return None
        if self._upgraded:
            reason = f"{REASON_MIGRATION} to schema {self._upgraded[-1]}"
        if reason is None:
            due = self._last_backup_at is None or self.clock() - self._last_backup_at >= BACKUP_INTERVAL
            if not due:
                return None
            reason = REASON_PERIODIC
        return self._write_backup(self.path.read_bytes(), reason)

    def restore_backup(self, name: str) -> ChangeResult:
        """``POST /api/backups/{name}/restore``: the current file is backed up first ("before restore"), then the
        backup replaces it. Works on a corrupted workspace too. Clears undo/redo. ``KEPT_ON_RESTORE`` (the Google
        calendar link) stays as it is now: a backup older than *Create the calendar* must not make the app offer to
        create a second shared calendar (QoL-21 review m7)."""
        with self._mutex:
            self._check_lock()
            if not _BACKUP_NAME.match(name) or not (self.backup_dir / name).is_file():
                raise WorkspaceMissingError(_m("store.no_backup", "no backup named {name}", name=name))
            try:
                ws, data, _ = M.parse_workspace((self.backup_dir / name).read_bytes())
            except (ValueError, UnicodeDecodeError) as e:
                raise CorruptWorkspaceError(_m("store.backup_unreadable", "backup {name} can't be read ({why})", name=name,
                                               why=str(e)), cause=str(e)) from None
            if self._data is not None and any(k in self._data or k in data for k in KEPT_ON_RESTORE):
                for k in KEPT_ON_RESTORE:             # QoL-21 review m7: the current link wins, not the backup's
                    if k in self._data:
                        data[k] = copy.deepcopy(self._data[k])
                    else:
                        data.pop(k, None)
                ws = M.load_workspace(data)
            before = self.backup(REASON_BEFORE_RESTORE)
            raw = M.dumps(data).encode("utf-8")
            atomic_write(self.path, raw)
            self._set_state(data, ws, raw)
            self.clear_history()
            self._seq += 1
            return ChangeResult(etag=self._etag, change_id=f"ch_{self._seq:04d}_restore", saved=True, backup=before)
