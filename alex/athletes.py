"""QoL-23: athletes, several people in one app (docs/architecture.md#athletes-and-logins; D-W240, D-W241, D-W247,
D-W249).

The concept was first named *profile*; on screen, in the API and in ``config.json`` it is an **athlete** (Q1).
An athlete is a name for one data folder on this PC, plus that person's Garmin login on this PC (``alex.garmin_login``).
The list lives in the per-user ``config.json`` (``store.config_dir``), never in a data folder::

    {"athletes": [{"id": "a-3f9c0a1e", "name": "Jamie", "data_folder": "C:\\\\...\\\\ALEX Planner data",
                   "color": "blue", "added": "2026-11-24T09:12:00", "password": false}],
     "current_athlete": "a-3f9c0a1e"}

- ``id``: ``a-`` + 8 random hex characters, made once, never reused, never derived from the name (renaming changes
  nothing on disk); it names the Garmin token folder ``<config>/garmin/<id>/``, which is derived, never stored.
- ``name``: 1 to 40 characters, trimmed, unique on this PC (case-insensitive).
- ``data_folder``: absolute; refused inside the app folder or the config folder, and when it is the folder of another
  athlete or nested in / around one (their ``garmin-backups/`` would mix).
- The old keys ``data_folder`` and ``recent_data_folders`` are not read (the app was never released, D-W241); they are
  dropped at the next write.

Every function here reads or writes ``config.json`` only: adding, renaming, locating or removing an athlete never
touches a data folder (D-W247). ``AppState`` opens the folders; ``alex.garmin_login`` owns the token folders.
"""
from __future__ import annotations

import dataclasses
import datetime as dt
import json
import os
import random
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Dict, List, Optional, Union

from alex import messages
from alex.messages import msg as _m
from alex.store import APP_DIR, StoreError, check_config, config_dir, read_config, write_config

LIST_KEY = "athletes"
CURRENT_KEY = "current_athlete"
OLD_KEYS = ("data_folder", "recent_data_folders")     # never read (D-W241); dropped at the next write
GARMIN_DIR = "garmin"                                  # <config>/garmin/<athlete id>/: the Garmin login on this PC
NAME_MAX = 40
ID_RE = re.compile(r"^a-[0-9a-f]{8}$")
#: The colour dots (D-W246), the same hues as the type palette; the front end maps each name to its CSS colour.
COLORS = ("blue", "green", "orange", "purple", "red", "teal", "pink", "grey")
DEFAULT_NAME = "Me"


class AthleteError(StoreError):
    """A refused athlete operation; ``status`` is the HTTP answer (422 rules, 404 unknown id, 409 the open one)."""

    def __init__(self, message: str, status: int = 422, field: Optional[str] = None,
                 detail: Optional[Dict[str, Any]] = None):
        issues = [{"severity": "error", "where": {"kind": "request", "id": None, "field": field}, "message": message,
                   **messages.payload(message)}]
        super().__init__(message, detail=detail, issues=issues)
        self.status = status


@dataclass
class Athlete:
    id: str
    name: str
    data_folder: str
    color: str = "blue"
    added: str = ""
    password: bool = False

    @property
    def folder(self) -> Path:
        return Path(self.data_folder)

    def to_dict(self) -> Dict[str, Any]:
        return dataclasses.asdict(self)


@dataclass
class AthleteList:
    athletes: List[Athlete]
    current: Optional[str] = None
    unread: List[Any] = field(default_factory=list)     #: rows that can't be read: not listed, and kept in the file

    def get(self, athlete_id: Optional[str]) -> Optional[Athlete]:
        return next((a for a in self.athletes if a.id == athlete_id), None)

    def current_athlete(self) -> Optional[Athlete]:
        return self.get(self.current)


# ----------------------------------------------------------------------------- paths
def cfg_path(cfg_dir: Optional[Union[str, Path]] = None) -> Path:
    return Path(cfg_dir) if cfg_dir is not None else config_dir()


def token_folder(cfg_dir: Optional[Union[str, Path]], athlete_id: str) -> Path:
    """``<config>/garmin/<id>/``: derived from the id, never stored (D-W242)."""
    if not ID_RE.match(str(athlete_id or "")):
        raise AthleteError(_m("athletes.bad_id", "'{id}' isn't an athlete id", id=str(athlete_id)), 404)
    return cfg_path(cfg_dir) / GARMIN_DIR / athlete_id


def norm(folder: Union[str, Path]) -> str:
    """A folder as compared here: absolute, ``..`` resolved, case-folded on Windows."""
    return os.path.normcase(os.path.normpath(os.path.abspath(os.path.expanduser(str(folder)))))


def _inside(child: Union[str, Path], parent: Union[str, Path]) -> bool:
    """``child`` is ``parent`` or inside it (compared as text and through ``resolve``, so links count)."""
    for c, p in ((norm(child), norm(parent)), (_resolved(child), _resolved(parent))):
        if c == p or c.startswith(p.rstrip("\\/") + os.sep):
            return True
    return False


def _resolved(p: Union[str, Path]) -> str:
    try:
        return os.path.normcase(str(Path(os.path.expanduser(str(p))).resolve()))
    except OSError:
        return norm(p)


def same_folder(a: Union[str, Path], b: Union[str, Path]) -> bool:
    return norm(a) == norm(b) or _resolved(a) == _resolved(b)


# ----------------------------------------------------------------------------- read / write
def _row(x: Any) -> Optional[Athlete]:
    if not isinstance(x, dict):
        return None
    aid, name, folder = x.get("id"), x.get("name"), x.get("data_folder")
    if not (isinstance(aid, str) and ID_RE.match(aid) and isinstance(name, str) and name.strip()
            and isinstance(folder, str) and folder):
        return None
    color = x.get("color") if x.get("color") in COLORS else "blue"
    return Athlete(id=aid, name=name.strip()[:NAME_MAX], data_folder=folder, color=color,
                   added=str(x.get("added") or ""), password=bool(x.get("password")))


def load(cfg_dir: Optional[Union[str, Path]] = None) -> AthleteList:
    """The athletes of this PC (unreadable rows go to ``unread``). The old ``data_folder`` keys are not read (D-W241)."""
    data = read_config(cfg_path(cfg_dir))
    rows = data.get(LIST_KEY)
    out: List[Athlete] = []
    unread: List[Any] = []
    for x in rows if isinstance(rows, list) else []:
        a = _row(x)
        if a is None:
            unread.append(x)
        elif not any(o.id == a.id for o in out):
            out.append(a)
    cur = data.get(CURRENT_KEY)
    return AthleteList(out, cur if any(a.id == cur for a in out) else None, unread)


def save(lst: AthleteList, cfg_dir: Optional[Union[str, Path]] = None) -> None:
    """Write the list (other keys kept, the old folder keys dropped). Raises ``OSError`` when the file can't be written."""
    cfg = cfg_path(cfg_dir)
    data = read_config(cfg)
    for k in OLD_KEYS:
        data.pop(k, None)
    data[LIST_KEY] = [a.to_dict() for a in lst.athletes] + lst.unread
    data[CURRENT_KEY] = lst.current
    write_config(cfg, data)


# ----------------------------------------------------------------------------- rules
def new_id(lst: AthleteList, rng: Optional[random.Random] = None) -> str:
    rng = rng or random.SystemRandom()
    while True:
        aid = "a-" + "".join(rng.choice("0123456789abcdef") for _ in range(8))
        if lst.get(aid) is None:
            return aid


def check_name(name: Optional[str], lst: AthleteList, own_id: Optional[str] = None) -> str:
    text = " ".join(str(name or "").split())
    if not text:
        raise AthleteError(_m("athletes.name_needed", "give the athlete a name"), field="body.name")
    if len(text) > NAME_MAX:
        raise AthleteError(_m("athletes.name_too_long", "a name has at most {count} characters", count=NAME_MAX),
                           field="body.name")
    for a in lst.athletes:
        if a.id != own_id and a.name.casefold() == text.casefold():
            raise AthleteError(_m("athletes.name_taken", "there is already an athlete called '{name}' on this PC",
                                  name=a.name), field="body.name")
    return text


def first_free_color(lst: AthleteList) -> str:
    """The first colour no athlete on this PC uses (the eight again, from the start, once all are taken). Looks only at
    the athletes that exist now, not at how many were ever added."""
    used = {x.color for x in lst.athletes}
    return next((c for c in COLORS if c not in used), COLORS[len(lst.athletes) % len(COLORS)])


def check_color(color: Optional[str]) -> str:
    if color in (None, ""):
        return "blue"
    if color not in COLORS:
        raise AthleteError(_m("athletes.unknown_color", "unknown colour '{color}'", color=str(color)), field="body.color")
    return str(color)


def check_folder(folder: Union[str, Path], lst: AthleteList, cfg_dir: Optional[Union[str, Path]] = None,
                 own_id: Optional[str] = None) -> str:
    """The folder as stored (absolute, normalised), or 422: relative, inside the app or config folder, the folder of
    another athlete, or nested in / around one."""
    p = Path(os.path.expanduser(str(folder or "").strip()))
    if not str(folder or "").strip() or not p.is_absolute():
        raise AthleteError(_m("athletes.folder_not_absolute", "give the data folder as an absolute path"),
                           field="body.path")
    text = os.path.normpath(str(p))
    if _inside(text, APP_DIR):
        raise AthleteError(_m("athletes.folder_in_app", "choose a data folder outside the app folder (the app folder "
                              "holds no personal data)"), field="body.path")
    cfg = cfg_path(cfg_dir)
    if _inside(text, cfg) or _inside(cfg, text):
        raise AthleteError(_m("athletes.folder_in_config", "choose a data folder outside the app's settings folder"),
                           field="body.path")
    for a in lst.athletes:
        if a.id == own_id:
            continue
        if same_folder(text, a.data_folder):
            raise AthleteError(_m("athletes.folder_taken", "this is already {name}'s data folder", name=a.name),
                               field="body.path",
                               detail={"athlete": a.id})
        if _inside(text, a.data_folder) or _inside(a.data_folder, text):
            raise AthleteError(_m("athletes.folder_nested", "this folder is inside or around {name}'s data folder: "
                                  "each athlete needs a folder of their own", name=a.name), field="body.path")
    return text


def now_text(now: Optional[dt.datetime] = None) -> str:
    return (now or dt.datetime.now()).replace(microsecond=0).isoformat()


# ----------------------------------------------------------------------------- operations (config.json only)
def add(name: Optional[str], folder: Union[str, Path], *, color: Optional[str] = None,
        cfg_dir: Optional[Union[str, Path]] = None, now: Optional[dt.datetime] = None,
        rng: Optional[random.Random] = None, make_current: bool = False) -> Athlete:
    """``make_current``: the setup page, with no athlete open; it may begin a new list when ``config.json`` can't be read
    (the page says so, and the file is kept aside)."""
    if not make_current:
        check_config(cfg_path(cfg_dir))
    lst = load(cfg_dir)
    a = Athlete(id=new_id(lst, rng), name=check_name(name, lst), data_folder=check_folder(folder, lst, cfg_dir),
                color=check_color(color) if color else first_free_color(lst), added=now_text(now), password=False)
    lst.athletes.append(a)
    if make_current or lst.current is None:
        lst.current = a.id
    save(lst, cfg_dir)
    return a


def require(lst: AthleteList, athlete_id: str) -> Athlete:
    a = lst.get(athlete_id)
    if a is None:
        raise AthleteError(_m("athletes.unknown", "no athlete '{id}' on this PC", id=str(athlete_id)), 404)
    return a


def update(athlete_id: str, *, name: Optional[str] = None, color: Optional[str] = None,
           data_folder: Optional[str] = None, password: Optional[bool] = None,
           cfg_dir: Optional[Union[str, Path]] = None) -> Athlete:
    """Rename, recolour, locate (a moved folder) or record whether the Garmin login has a password."""
    check_config(cfg_path(cfg_dir))
    lst = load(cfg_dir)
    a = require(lst, athlete_id)
    if name is not None:
        a.name = check_name(name, lst, own_id=a.id)
    if color is not None:
        a.color = check_color(color)
    if data_folder is not None:
        a.data_folder = check_folder(data_folder, lst, cfg_dir, own_id=a.id)
    if password is not None:
        a.password = bool(password)
    save(lst, cfg_dir)
    return a


def remove(athlete_id: str, cfg_dir: Optional[Union[str, Path]] = None) -> Athlete:
    check_config(cfg_path(cfg_dir))
    lst = load(cfg_dir)
    a = require(lst, athlete_id)
    lst.athletes = [x for x in lst.athletes if x.id != athlete_id]
    if lst.current == athlete_id:
        lst.current = lst.athletes[0].id if lst.athletes else None
    save(lst, cfg_dir)
    return a


def set_current(athlete_id: str, cfg_dir: Optional[Union[str, Path]] = None) -> None:
    check_config(cfg_path(cfg_dir))
    lst = load(cfg_dir)
    require(lst, athlete_id)
    lst.current = athlete_id
    save(lst, cfg_dir)


def by_folder(folder: Union[str, Path], cfg_dir: Optional[Union[str, Path]] = None,
              lst: Optional[AthleteList] = None) -> Optional[Athlete]:
    lst = lst or load(cfg_dir)
    return next((a for a in lst.athletes if same_folder(a.data_folder, folder)), None)


def find(key: str, cfg_dir: Optional[Union[str, Path]] = None, lst: Optional[AthleteList] = None) -> Optional[Athlete]:
    """An athlete by id, else by name (case-insensitive): the CLIs' ``--athlete NAME|ID``."""
    lst = lst or load(cfg_dir)
    k = str(key or "").strip()
    return lst.get(k) or next((a for a in lst.athletes if a.name.casefold() == k.casefold()), None)


def tokens_for(a: Optional[Athlete], cfg_dir: Optional[Union[str, Path]] = None,
               lst: Optional[AthleteList] = None):
    """The one resolver of the Garmin login (the app and the CLIs): ``ALEX_GARMIN_TOKENSTORE`` when set (a plain
    development folder), else the athlete's ``<config>/garmin/<id>/`` (encrypted), else None: no athlete, Garmin is off.
    The old home token folder of the workbook tool is never used."""
    from alex import garmin_login as GL
    env = GL.env_tokens(a.id if a else None, a.name if a else "")
    if env is not None:
        return env
    if a is None:
        return None
    lst = lst or load(cfg_dir)
    folders = tuple(x.data_folder for x in lst.athletes) or (a.data_folder,)
    return GL.Tokens(token_folder(cfg_dir, a.id), a.id, a.name, True, folders)


def unique_name(base: str, lst: AthleteList) -> str:
    """``base``, or ``base 2``, ``base 3``… when taken (the setup page's default name)."""
    base = " ".join(str(base or "").split())[:NAME_MAX] or DEFAULT_NAME
    names = {a.name.casefold() for a in lst.athletes}
    if base.casefold() not in names:
        return base
    n = 2
    while f"{base} {n}".casefold() in names:
        n += 1
    return f"{base[:NAME_MAX - 4]} {n}"
